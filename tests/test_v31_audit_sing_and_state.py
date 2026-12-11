"""MikuDesktop v3.1 专项安全与状态机审计回归测试（全 Mock、零 GPU / 零外网依赖）：
1. local_sing_server.py：Host DNS Rebinding 防护、跨站 Origin/Sec-Fetch-Site 403、非 application/json 403、
   MIKU_SING_TOKEN / X-Miku-Token 校验、UNC audio_path 拒收、多后缀与加密/明文容器魔数校验、
   output_dir 白名单、DELETE /library 安全防护、pitch_shift="inf" 不 500、IPv6 地址族与回环绑定校验、
   队列上限 429、异常状态清理、Stage 3 空数组/NaN/5.1 下混保护与 FAISS 中文路径 8.3/ASCII 转换；
2. sing_cover_capture / sing_cover_store / sing_cover_engine：录音停启竞态、多后缀与魔数拦截、
   covers.json 删除保护与 Windows 大小写路径去重、track_id 穿越拦截、HTTP 有界读取、
   SingCoverManager 禁用重开不假死/不复活、异步停服与 check_health_async 默认 service_dir；
3. MusicCoordinator / SceneModeManager / CoverLibraryDialog / chat_panel_settings_logic：
   专注态点播翻唱退出专注不被秒掐、暂停翻唱不触发清唱且不被误踢回 normal、
   全屏/隐藏/静音停播防漏音、删曲前先停播、重复打开学歌弹窗不泄漏、后台异步解码与代次取消、
   口型包络融合、音量同步、_fallback_fetch_models 安全守卫及保存设置联动 asr_mgr.sync_local_service。
"""
from __future__ import annotations

from array import array
from datetime import datetime
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sing_cover_capture as cap_mod
from sing_cover_capture import (
    ENCRYPTED_AUDIO_MESSAGE,
    WasapiLoopbackRecorder,
    is_supported_plain_audio,
)
from sing_cover_store import SingCoverStore

_LOCAL_SING_ENV = os.environ.get("MIKU_LOCAL_SING_SERVER", "").strip()
LOCAL_SING_SERVER_PATH = Path(_LOCAL_SING_ENV) if _LOCAL_SING_ENV else None
HAS_QT = importlib.util.find_spec("PySide6") is not None
HAS_NUMPY = importlib.util.find_spec("numpy") is not None

if HAS_QT:
    from PySide6.QtCore import QEvent, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
    import chat_panel_settings_logic as settings_logic
    import main
    import sing_cover_engine as eng_mod
    from sing_cover_engine import (
        DEFAULT_LOCAL_SING_URL,
        SingCoverManager,
        _read_bounded_http,
        _resolve_local_sing_launch,
        submit_cover_job,
    )
    from sing_cover_ui import CoverLibraryDialog
    from qq_player_fixture import install_qq_fixtures


def _load_local_sing_server_module():
    if LOCAL_SING_SERVER_PATH is None or not LOCAL_SING_SERVER_PATH.is_file():
        return None
    spec = importlib.util.spec_from_file_location("local_sing_server_audit_mod", str(LOCAL_SING_SERVER_PATH))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_pcm16_wav(path: Path, samples: list[int], *, sample_rate: int = 16000, channels: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = array("h", samples)
    if sys.byteorder != "little":
        arr.byteswap()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(arr.tobytes())
    return path


def _make_demo_wav(path: Path, *, duration_sec: float = 1.2, sample_rate: int = 16000) -> Path:
    n = int(duration_sec * sample_rate)
    samples = []
    for i in range(n):
        t = i / float(sample_rate)
        kick = math.exp(-(t % 0.4) / 0.04) * math.sin(2.0 * math.pi * 80.0 * t) * 0.65
        vocal = (1.0 if (t % 0.5) < 0.35 else 0.0) * math.sin(2.0 * math.pi * 440.0 * t) * 0.30
        val = max(-0.98, min(0.98, kick + vocal))
        samples.append(int(val * 32767))
    return _write_pcm16_wav(path, samples, sample_rate=sample_rate, channels=1)


def _http_raw_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        hdrs = dict(headers or {})
        hdrs.setdefault("Host", f"127.0.0.1:{port}")
        if body:
            hdrs.setdefault("Content-Length", str(len(body)))
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        if body:
            conn.send(body)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            parsed = {"raw": raw.decode("utf-8", errors="replace")}
        return resp.status, parsed
    finally:
        conn.close()


@unittest.skipUnless(
    LOCAL_SING_SERVER_PATH is not None and LOCAL_SING_SERVER_PATH.is_file(),
    "local_sing_server.py not present (set MIKU_LOCAL_SING_SERVER)",
)
class LocalSingServerSecurityAndStabilityTests(unittest.TestCase):
    """覆盖 local_sing_server.py 安全前置守卫、路径/魔数防线、队列/异常稳定性与音频边界保护。"""

    @classmethod
    def setUpClass(cls):
        cls.srv_mod = _load_local_sing_server_module()
        assert cls.srv_mod is not None

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-audit-srv-", dir=Path(__file__).parent)
        )
        self.tmp_root = Path(self.temp)
        self.outputs_dir = self.tmp_root / "outputs"
        self.work_tmp = self.tmp_root / "tmp"
        self.allowed_extra = self.tmp_root / "allowed_covers"
        self.forbidden_dir = self.tmp_root / "forbidden_out"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.work_tmp.mkdir(parents=True, exist_ok=True)
        self.allowed_extra.mkdir(parents=True, exist_ok=True)
        self.forbidden_dir.mkdir(parents=True, exist_ok=True)

        self.enterContext(patch.object(self.srv_mod, "DEFAULT_OUTPUTS_DIR", self.outputs_dir))
        self.enterContext(patch.object(self.srv_mod, "TMP_ROOT", self.work_tmp))
        self.enterContext(patch.object(self.srv_mod, "LIBRARY_INDEX_PATH", self.outputs_dir / "library.json"))

        self.sample_wav = _write_pcm16_wav(self.tmp_root / "clean.wav", [1000] * 1600)

    def _start_test_server(self, *, token: str = "", allowed_dirs: str = ""):
        env_patch = {}
        if token:
            env_patch["MIKU_SING_TOKEN"] = token
        else:
            env_patch["MIKU_SING_TOKEN"] = ""
        env_patch["MIKU_SING_ALLOWED_OUTPUT_DIRS"] = allowed_dirs
        self.enterContext(patch.dict(os.environ, env_patch, clear=False))

        state = self.srv_mod.SingServiceState()
        shutdown_called = threading.Event()
        handler_cls = self.srv_mod.make_handler(state, shutdown_called.set)
        server = self.srv_mod._ReusableThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def _cleanup():
            state.shutdown()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

        self.addCleanup(_cleanup)
        return state, port, shutdown_called

    def test_http_guards_dns_rebinding_csrf_content_type_and_token(self):
        state, port, shutdown_ev = self._start_test_server(
            token="secret-tok-987",
            allowed_dirs=str(self.allowed_extra),
        )
        # 1. Host DNS Rebinding 全面拦截（403）
        for bad_host in ("evil.com:9882", "localhost.evil.com:9882", "127.0.0.1@evil.com", ""):
            code, _ = _http_raw_request(port, "GET", "/health", headers={"Host": bad_host})
            self.assertEqual(code, 403, msg=f"非法 Host 必须返回 403: {bad_host!r}")

        # 合法回环 Host (/health 无需令牌即可探测)
        for good_host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
            code, data = _http_raw_request(port, "GET", "/health", headers={"Host": good_host})
            self.assertEqual(code, 200, msg=f"合法回环 Host 应放行: {good_host!r}")
            self.assertTrue(data.get("ok"))

        # 2. 跨站 Origin 与 Sec-Fetch-Site 拦截（403）
        code, _ = _http_raw_request(port, "GET", "/health", headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "GET", "/health", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "GET", "/health", headers={"Sec-Fetch-Site": "none"})
        self.assertEqual(code, 200)
        code, _ = _http_raw_request(port, "GET", "/health", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(code, 200)

        # 3. POST /jobs/cover 与 POST /shutdown 拒绝非 application/json（防免预检 CSRF）
        bad_ct_headers = {"Content-Type": "text/plain", "X-Miku-Token": "secret-tok-987"}
        code, _ = _http_raw_request(port, "POST", "/jobs/cover", headers=bad_ct_headers, body=b"{}")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(
            port,
            "POST",
            "/shutdown",
            headers={"Content-Type": "application/x-www-form-urlencoded", "X-Miku-Token": "secret-tok-987"},
            body=b"a=1",
        )
        self.assertEqual(code, 403)
        self.assertFalse(shutdown_ev.is_set())

        # 4. MIKU_SING_TOKEN 校验：缺令牌或错误令牌返回 403，正确令牌放行
        code, _ = _http_raw_request(port, "GET", "/library")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "GET", "/library", headers={"X-Miku-Token": "wrong"})
        self.assertEqual(code, 403)
        code, data = _http_raw_request(port, "GET", "/library", headers={"X-Miku-Token": "secret-tok-987"})
        self.assertEqual(code, 200)
        self.assertTrue(data.get("ok"))

        code, _ = _http_raw_request(port, "DELETE", "/library/abc", headers={"X-Miku-Token": "wrong"})
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(
            port,
            "POST",
            "/shutdown",
            headers={"Content-Type": "application/json"},
            body=b"{}",
        )
        self.assertEqual(code, 403)
        self.assertFalse(shutdown_ev.is_set())

        # 5. output_dir 白名单校验 & pitch_shift="inf" 不 500
        good_headers = {"Content-Type": "application/json; charset=utf-8", "X-Miku-Token": "secret-tok-987"}
        bad_out_body = json.dumps({
            "audio_path": str(self.sample_wav),
            "output_dir": str(self.forbidden_dir),
            "pitch_shift": 0,
        }).encode("utf-8")
        code, _ = _http_raw_request(port, "POST", "/jobs/cover", headers=good_headers, body=bad_out_body)
        self.assertEqual(code, 400)

        with patch.object(state._executor, "submit") as mock_submit:
            inf_body = json.dumps({
                "audio_path": str(self.sample_wav),
                "output_dir": str(self.allowed_extra / "sub"),
                "pitch_shift": "inf",
                "title": "极值测试",
            }).encode("utf-8")
            code, resp = _http_raw_request(port, "POST", "/jobs/cover", headers=good_headers, body=inf_body)
            self.assertEqual(code, 202, msg=resp)
            job = state.get_job(resp["job_id"])
            self.assertEqual(job["pitch_shift"], 0)
            mock_submit.assert_called_once()

    def test_validate_plain_audio_unc_multisuffix_magic_and_size_limit(self):
        srv = self.srv_mod
        # 1. UNC 与设备路径在调用 is_file() 之前就被拦截
        with patch.object(Path, "is_file", side_effect=AssertionError("绝不能对 UNC 路径调用 is_file")):
            for bad in (r"\\10.0.0.1\share\song.wav", "//evil/share/song.wav", r"\\?\C:\song.wav", r"\\.\C:\song.wav", "relative.wav"):
                ok, err = srv.validate_plain_audio(bad)
                self.assertFalse(ok, msg=f"必须拦截: {bad}")
                self.assertTrue(err)

        # 2. 多后缀伪装（song.qmc0.mp3）拦截
        fake_multi = self.tmp_root / "song.qmc0.mp3"
        fake_multi.write_bytes(b"ID3" + b"\x00" * 32)
        ok, err = srv.validate_plain_audio(fake_multi)
        self.assertFalse(ok)
        self.assertIn("加密", err)

        # 3. 加密魔数伪装成 .mp3 / .wav 拦截
        ncm_disguised = self.tmp_root / "disguised.mp3"
        ncm_disguised.write_bytes(b"CTENFDAM\x00\x00\x00\x00\x00\x00\x00\x00")
        ok, err = srv.validate_plain_audio(ncm_disguised)
        self.assertFalse(ok)
        self.assertIn("加密", err)

        kgm_disguised = self.tmp_root / "kgm_fake.wav"
        kgm_disguised.write_bytes(b"KGM\x00" + b"\x00" * 20)
        ok, err = srv.validate_plain_audio(kgm_disguised)
        self.assertFalse(ok)

        # 4. 非明文音频容器魔数拦截，合法容器魔数放行
        garbage = self.tmp_root / "garbage.wav"
        garbage.write_bytes(b"NOT_AUDIO_HEADER_123456")
        ok, _ = srv.validate_plain_audio(garbage)
        self.assertFalse(ok)

        for fname, head in (
            ("ok.wav", b"RIFF\x24\x00\x00\x00WAVEfmt "),
            ("ok.flac", b"fLaC\x00\x00\x00\x22\x10\x00\x10\x00"),
            ("ok.ogg", b"OggS\x00\x02\x00\x00\x00\x00\x00\x00"),
            ("ok.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00\x00\x00"),
            ("ok_sync.mp3", b"\xff\xfb\x90\x00" + b"\x00" * 16),
            ("ok.m4a", b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00"),
        ):
            p = self.tmp_root / fname
            p.write_bytes(head)
            ok, err = srv.validate_plain_audio(p)
            self.assertTrue(ok, msg=f"合法音频魔数应放行 {fname}: {err}")

        # 5. 超 200 MB 大小上限拦截
        fake_stat = SimpleNamespace(st_size=srv.MAX_INPUT_AUDIO_BYTES + 1, st_mode=stat.S_IFREG)
        with patch.object(Path, "stat", return_value=fake_stat):
            ok, err = srv.validate_plain_audio(self.sample_wav)
            self.assertFalse(ok)
            self.assertIn("200 MB", err)

    def test_ipv6_address_family_loopback_bind_and_delete_library_safety(self):
        srv = self.srv_mod
        dummy_handler = srv.make_handler(srv.SingServiceState(), lambda: None)

        s6 = srv._ReusableThreadingHTTPServer(("::1", 0), dummy_handler, bind_and_activate=False)
        self.assertEqual(s6.address_family, socket.AF_INET6)
        s6.server_close()

        s4 = srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), dummy_handler, bind_and_activate=False)
        self.assertEqual(s4.address_family, socket.AF_INET)
        s4.server_close()

        with self.assertRaises(ValueError):
            srv.run_server("0.0.0.0", 9882)

        # DELETE /library/{id} 绝不删除 library.json、非 .wav 或白名单外文件
        state = srv.SingServiceState()
        self.addCleanup(state.shutdown)
        lib_json = self.outputs_dir / "library.json"
        lib_json.write_text("[]", encoding="utf-8")
        outside_wav = self.forbidden_dir / "outside.wav"
        outside_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVE")
        allowed_wav = self.outputs_dir / "ok_del.wav"
        allowed_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVE")
        state._library = [
            {"id": "bad1", "output_path": str(lib_json)},
            {"id": "bad2", "output_path": str(outside_wav)},
            {"id": "good1", "output_path": str(allowed_wav)},
        ]
        state.delete_library_item("bad1")
        state.delete_library_item("bad2")
        state.delete_library_item("good1")
        self.assertTrue(lib_json.exists(), "library.json 绝对不可被删除")
        self.assertTrue(outside_wav.exists(), "授权目录外文件不可被删除")
        self.assertFalse(allowed_wav.exists(), "授权目录内 .wav 应正常删除")

    def test_stale_tmp_cleanup_queue_limit_pruning_and_execute_job_failure_cleanup(self):
        srv = self.srv_mod
        stale = self.work_tmp / "job_deadbeef"
        stale.mkdir(parents=True, exist_ok=True)
        (stale / "leftover.tmp").write_text("x", encoding="utf-8")

        state = srv.SingServiceState()
        self.addCleanup(state.shutdown)
        self.assertFalse(stale.exists(), "启动时应自动清理历史遗留 tmp/job_*")

        # 排队上限（MAX_PENDING_JOBS）触发 QueueFullError
        with patch.object(state._executor, "submit"):
            for i in range(srv.MAX_PENDING_JOBS):
                state.submit_job(
                    audio_path=str(self.sample_wav),
                    title=f"song-{i}",
                    artist="",
                    pitch_shift=0,
                    output_dir="",
                )
            with self.assertRaises(srv.QueueFullError):
                state.submit_job(
                    audio_path=str(self.sample_wav),
                    title="overflow",
                    artist="",
                    pitch_shift=0,
                    output_dir="",
                )

        # _execute_job 早期异常（如 mkdir 失败）必须标记 failed 并释放 busy
        with patch.object(state._executor, "submit"):
            state._jobs.clear()
            submitted = state.submit_job(
                audio_path=str(self.sample_wav),
                title="mkdir-fail",
                artist="",
                pitch_shift=0,
                output_dir="",
            )
        jid = submitted["job_id"]
        with patch.object(Path, "mkdir", side_effect=OSError("disk readonly")):
            state._execute_job(jid)
        rec = state.get_job(jid)
        self.assertEqual(rec["status"], "failed")
        self.assertFalse(state.health_payload()["busy"])

        # _jobs 超过 MAX_RETAINED_JOBS 时自动裁剪最旧已完成记录
        state2 = srv.SingServiceState()
        self.addCleanup(state2.shutdown)
        for idx in range(srv.MAX_RETAINED_JOBS + 10):
            state2._jobs[f"done_{idx}"] = {
                "job_id": f"done_{idx}",
                "status": "done",
                "_created_at": float(idx),
            }
        with state2._lock:
            state2._prune_jobs_locked()
        self.assertLessEqual(len(state2._jobs), srv.MAX_RETAINED_JOBS)
        self.assertNotIn("done_0", state2._jobs)
        self.assertIn(f"done_{srv.MAX_RETAINED_JOBS + 9}", state2._jobs)

        # shutdown() 应把所有 queued 任务标记为 failed
        with patch.object(state._executor, "submit"):
            q_sub = state.submit_job(
                audio_path=str(self.sample_wav),
                title="queued-cancel",
                artist="",
                pitch_shift=0,
                output_dir="",
            )
        state.shutdown()
        self.assertEqual(state.get_job(q_sub["job_id"])["status"], "failed")

    def test_faiss_non_ascii_path_converted_to_ascii(self):
        srv = self.srv_mod
        cn_dir = self.tmp_root / "初音模型_中文目录"
        cn_dir.mkdir(parents=True, exist_ok=True)
        idx_file = cn_dir / "初音索引.index"
        idx_file.write_bytes(b"FAKE_FAISS_INDEX")
        ascii_path, cleanup_target = srv._prepare_faiss_index_path(idx_file, self.work_tmp)
        try:
            self.assertTrue(ascii_path.isascii(), msg=f"转换后的路径必须为纯 ASCII: {ascii_path}")
            self.assertTrue(Path(ascii_path).is_file())
        finally:
            if cleanup_target is not None:
                if cleanup_target.is_dir():
                    shutil.rmtree(cleanup_target, ignore_errors=True)
                elif cleanup_target.is_file():
                    cleanup_target.unlink(missing_ok=True)

    @unittest.skipUnless(HAS_NUMPY, "numpy not installed in venv")
    def test_audio_51_downmix_nan_sanitization_and_stage3_empty_guard(self):
        import numpy as np

        srv = self.srv_mod
        # 1. 5.1 声道下混：Center (ch2=1.0) 必须按 0.707 混入 L/R，同时清理 NaN/Inf
        arr51 = np.zeros((6, 32), dtype=np.float32)
        arr51[2, :] = 1.0  # Center 声道人声
        arr51[0, 0] = np.nan
        arr51[1, 1] = np.inf
        stereo = srv._downmix_to_stereo_2xn(arr51)
        self.assertEqual(stereo.shape, (2, 32))
        self.assertTrue(np.all(np.isfinite(stereo)))
        self.assertAlmostEqual(float(stereo[0, 5]), 0.70710678, places=4)
        self.assertAlmostEqual(float(stereo[1, 5]), 0.70710678, places=4)

        # 2. Stage 3 遇空数组安全报错、遇 NaN 音频安全清洗后输出有限数值
        if importlib.util.find_spec("soundfile") is not None and importlib.util.find_spec("scipy") is not None:
            import soundfile as sf

            empty_inst = self.tmp_root / "empty_inst.wav"
            sf.write(str(empty_inst), np.zeros((0, 2), dtype=np.float32), srv.TARGET_SR, subtype="FLOAT")
            with self.assertRaises(ValueError):
                srv._run_stage_mix({
                    "miku_vocals_path": str(empty_inst),
                    "vocals_path": str(empty_inst),
                    "instrumental_path": str(empty_inst),
                    "final_output_path": str(self.outputs_dir / "empty_out.wav"),
                })

            nan_inst = self.tmp_root / "nan_inst.wav"
            nan_voc = self.tmp_root / "nan_voc.wav"
            inst_arr = np.full((2400, 2), 0.1, dtype=np.float32)
            inst_arr[10, 0] = np.nan
            voc_arr = np.full((2400,), 0.1, dtype=np.float32)
            voc_arr[20] = np.inf
            sf.write(str(nan_inst), inst_arr, srv.TARGET_SR, subtype="FLOAT")
            sf.write(str(nan_voc), voc_arr, srv.TARGET_SR, subtype="FLOAT")
            out_wav = self.outputs_dir / "nan_clean_out.wav"
            res = srv._run_stage_mix({
                "miku_vocals_path": str(nan_voc),
                "vocals_path": str(nan_voc),
                "instrumental_path": str(nan_inst),
                "final_output_path": str(out_wav),
            })
            self.assertTrue(out_wav.is_file())
            self.assertTrue(math.isfinite(res["peak_db"]))
            self.assertTrue(math.isfinite(res["rms_db"]))


class SingCoverCaptureStoreEngineAuditTests(unittest.TestCase):
    """覆盖 sing_cover_capture 竞态与多后缀/魔数、sing_cover_store 防删保护。"""

    def test_capture_multisuffix_unc_magic_and_finally_race_guard(self):
        with tempfile.TemporaryDirectory(prefix="miku-audit-cap-", dir=Path(__file__).parent) as tmp:
            root = Path(tmp)
            # UNC / 设备路径拦截
            for bad in (r"\\server\share\a.wav", "//server/share/a.wav", r"\\?\C:\a.wav", "NUL.wav"):
                ok, _ = is_supported_plain_audio(bad)
                self.assertFalse(ok, msg=f"应拦截 UNC/设备路径: {bad}")

            # 多后缀伪装拦截
            ok, msg = is_supported_plain_audio(root / "song.qmc0.mp3")
            self.assertFalse(ok)
            self.assertEqual(msg, ENCRYPTED_AUDIO_MESSAGE)

            # 存在文件加密魔数拦截，但普通测试占位文件 b"fake" 保持兼容放行
            ncm_fake = root / "hidden.mp3"
            ncm_fake.write_bytes(b"CTENFDAM12345678")
            ok_ncm, msg_ncm = is_supported_plain_audio(ncm_fake)
            self.assertFalse(ok_ncm)
            self.assertEqual(msg_ncm, ENCRYPTED_AUDIO_MESSAGE)

            mock_plain = root / "unit_mock.mp3"
            mock_plain.write_bytes(b"fake")
            ok_mock, _ = is_supported_plain_audio(mock_plain)
            self.assertTrue(ok_mock)

            # _capture_loop finally 停启竞态保护：旧线程退出不得覆盖新录音 _recording=True
            rec = WasapiLoopbackRecorder(capture_dir=root / "cap")
            old_ev = threading.Event()
            new_ev = threading.Event()
            ready_ev = threading.Event()
            rec._stop_event = new_ev
            rec._recording = True
            rec._current_level = 0.75
            with patch.object(cap_mod._abm, "_ole32", None):
                rec._capture_loop(old_ev, ready_ev, {"ok": False, "error": ""}, root / "old.wav", 10.0)
            self.assertTrue(rec._recording, "旧线程退出绝不能覆盖新录音的 _recording 标记")
            self.assertAlmostEqual(rec._current_level, 0.75)

    def test_store_blocks_covers_json_deletion_and_case_insensitive_shared_source(self):
        with tempfile.TemporaryDirectory(prefix="miku-audit-store-", dir=Path(__file__).parent) as tmp:
            store = SingCoverStore(Path(tmp) / "data")
            wav1 = _write_pcm16_wav(store.root / "a.wav", [1000] * 400)
            wav2 = _write_pcm16_wav(store.root / "b.wav", [1000] * 400)
            shared_src = _write_pcm16_wav(store.root / "sources" / "Shared_Src.wav", [1000] * 400)
            store.add_track(title="占位", audio_path=wav1)

            # covers.json、目录、非音频后缀一律拒绝管理删除
            self.assertFalse(store._is_managed_path(store.meta_path))
            self.assertFalse(store._is_managed_path(store.root))
            txt_inside = store.root / "notes.txt"
            txt_inside.write_text("keep", encoding="utf-8")
            self.assertFalse(store._is_managed_path(txt_inside))
            self.assertTrue(store._is_managed_path(wav1))

            # Windows 大小写差异共用同一重练原音时，删一首绝不误删原音文件
            t1 = store.add_track(title="原调", audio_path=wav1, source_path=str(shared_src).upper())
            t2 = store.add_track(title="升调", audio_path=wav2, source_path=str(shared_src).lower())
            self.assertTrue(store.delete_track(t1.id, delete_files=True))
            self.assertTrue(shared_src.exists(), "Windows 大小写路径不同时不得误删共用重练原音")
            self.assertTrue(store.delete_track(t2.id, delete_files=True))
            self.assertFalse(shared_src.exists(), "全部引用移除后应正常清理托管原音")


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class SingEngineCoordinatorAndSettingsAuditTests(unittest.TestCase):
    """覆盖 SingCoverManager 竞态/安全、MusicCoordinator/SceneModeManager 状态机联调与设置页加固。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-audit-qt-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        install_qq_fixtures(self, main)
        args = SimpleNamespace(
            data_dir=Path(self.temp) / "data",
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_sing_cover_engine_track_id_traversal_bounded_read_poll_gen_and_health_sdir(self):
        mgr = SingCoverManager(
            data_dir=Path(self.temp) / "eng_data",
            service_dir=str(Path(self.temp) / "configured_svc"),
            enabled=True,
        )
        self.addCleanup(mgr.close)

        # 1. _resolve_local_sing_launch 拒绝 UNC / 设备路径
        self.assertIsNone(_resolve_local_sing_launch(r"\\evil\share\sing", app_dir=Path(self.temp)))
        self.assertIsNone(_resolve_local_sing_launch(r"\\?\C:\sing", app_dir=Path(self.temp)))

        # 2. _read_bounded_http 超限拦截与截断
        class _BigResp:
            def read(self, n=-1):
                return b"a" * (n if n > 0 else 100)

        with self.assertRaises(ValueError):
            _read_bounded_http(_BigResp(), 16)
        self.assertEqual(len(_read_bounded_http(_BigResp(), 16, truncate=True)), 16)

        # 3. _complete_active_job 拦截 track_id 穿越与非法 out_path（如 covers.json）
        cap_src = _write_pcm16_wav(mgr.capture_dir / "cap.wav", [1000] * 400)
        done_wav = _write_pcm16_wav(mgr.store.root / "out.wav", [1000] * 400)
        mgr.store.add_track(title="seed", audio_path=done_wav)

        failed_msgs = []
        finished_tracks = []
        mgr.job_failed.connect(failed_msgs.append)
        mgr.job_finished.connect(finished_tracks.append)

        # 恶意返回 covers.json 作为成品路径 -> 拒绝入库
        mgr._active_job = {
            "job_id": "j1",
            "title": "bad",
            "artist": "",
            "source_path": str(cap_src),
            "pitch_shift": 0,
            "from_capture": True,
            "base_url": DEFAULT_LOCAL_SING_URL,
        }
        mgr._complete_active_job({"output_path": str(mgr.store.meta_path), "track_id": "ok1"})
        self.assertEqual(len(failed_msgs), 1)
        self.assertEqual(len(finished_tracks), 0)

        # 恶意 track_id 路径穿越 -> 自动回退安全随机 ID，source 转存严格留在 sources/ 目录内
        mgr._active_job = {
            "job_id": "j2",
            "title": "safe",
            "artist": "",
            "source_path": str(cap_src),
            "pitch_shift": "inf",
            "from_capture": True,
            "base_url": DEFAULT_LOCAL_SING_URL,
        }
        mgr._complete_active_job({"output_path": str(done_wav), "track_id": "../../escape_evil"})
        self.assertEqual(len(finished_tracks), 1)
        tr = finished_tracks[0]
        self.assertRegex(tr.id, r"^[A-Za-z0-9_-]{1,64}$")
        self.assertEqual(tr.pitch_shift, 0)
        Path(tr.source_path).resolve().relative_to((mgr.store.root / "sources").resolve())

        # 4. 禁用后旧提交回调不得复活任务，禁用重开后旧轮询返回不假死
        mgr.enabled = False
        mgr._submit_seq = 5
        mgr._on_submit_bridge(5, True, "", {"job_id": "ghost"}, {
            "title": "ghost",
            "artist": "",
            "source_path": "",
            "pitch_shift": 0,
            "from_capture": False,
            "base_url": DEFAULT_LOCAL_SING_URL,
        })
        self.assertIsNone(mgr._active_job, "禁用态下旧提交回调绝不可复活任务")

        mgr.enabled = True
        mgr._poll_gen = 10
        mgr._polling_in_flight = True
        mgr._active_job = {
            "job_id": "new-job",
            "title": "new",
            "artist": "",
            "source_path": "",
            "pitch_shift": 0,
            "from_capture": False,
            "base_url": DEFAULT_LOCAL_SING_URL,
            "consecutive_errors": 0,
        }
        # 旧代次 poll_gen=9 到达：不得错误清零当前在途标志
        mgr._on_poll_bridge(9, "old-job", True, "", {"status": "separating", "progress": 20})
        self.assertTrue(mgr._polling_in_flight)

        # 若新任务在途标志为 False 且定时器未启动，旧代次返回可补触发轮询防假死
        mgr._polling_in_flight = False
        with patch.object(mgr, "_kick_poll") as mock_kick:
            mgr._on_poll_bridge(9, "old-job", True, "", {"status": "separating", "progress": 20})
            mock_kick.assert_called_once()

        # 5. check_health_async 传空 service_dir="" 时必须回落使用 self.service_dir
        called_sdir = []

        def fake_ready(*, base_url="", service_dir="", wait_timeout=15.0):
            called_sdir.append(service_dir)
            return True, "ok"

        got_cb = []
        with patch.object(mgr, "ensure_local_service_ready", side_effect=fake_ready):
            mgr.check_health_async(auto_spawn=True, callback=lambda ok, m: got_cb.append((ok, m)))
            deadline = time.monotonic() + 2.0
            while not got_cb and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(10)
        self.assertEqual(called_sdir, [str(Path(self.temp) / "configured_svc")])

        # 6. submit_cover_job 解析 pitch_shift="inf" 不抛出异常
        with patch.object(eng_mod, "_urlopen_local_aware") as mock_open:
            resp_obj = Mock()
            resp_obj.status = 202
            resp_obj.read.return_value = json.dumps({"ok": True, "job_id": "j-inf"}).encode("utf-8")
            resp_obj.__enter__ = lambda s: s
            resp_obj.__exit__ = lambda *_a: False
            mock_open.return_value = resp_obj
            ok_s, err_s, _ = submit_cover_job(DEFAULT_LOCAL_SING_URL, done_wav, pitch_shift="inf")
            self.assertTrue(ok_s, msg=err_s)
            sent_body = json.loads(mock_open.call_args.args[0].data.decode("utf-8"))
            self.assertEqual(sent_body["pitch_shift"], 0)

        # 7. 自托管拉起子进程自动注入 MIKU_SING_TOKEN 与 MIKU_SING_ALLOWED_OUTPUT_DIRS，禁用时异步停服
        svc_dir = Path(self.temp) / "fake_svc_spawn"
        svc_dir.mkdir(parents=True, exist_ok=True)
        (svc_dir / "local_sing_server.py").write_text("# mock\n", encoding="utf-8")
        fake_proc = Mock()
        fake_proc.poll.return_value = None
        captured_env = {}

        def fake_popen(cmd, **kw):
            captured_env.update(kw.get("env") or {})
            return fake_proc

        health_calls = iter([(False, "offline", {}), (True, "已连接 · GPU", {"ok": True})])
        with patch.object(eng_mod, "check_local_sing_health", side_effect=lambda *_a, **_kw: next(health_calls)), \
                patch.object(eng_mod.subprocess, "Popen", side_effect=fake_popen):
            ok_ready, _ = mgr.ensure_local_service_ready(
                base_url="http://127.0.0.1:19882",
                service_dir=str(svc_dir),
                wait_timeout=2.0,
            )
        self.assertTrue(ok_ready)
        self.assertTrue(captured_env.get("MIKU_SING_TOKEN"))
        self.assertEqual(captured_env.get("MIKU_SING_ALLOWED_OUTPUT_DIRS"), str(mgr.store.root.resolve()))
        self.assertEqual(mgr._token_for_url("http://127.0.0.1:19882"), captured_env["MIKU_SING_TOKEN"])

        with patch.object(mgr, "stop_owned_service_async") as mock_async_stop:
            mgr.configure(enabled=False)
            mock_async_stop.assert_called_once()

    def test_focus_mode_cover_play_paused_no_hum_visibility_pause_delete_and_dialog_cleanup(self):
        c = self.c
        c.store.settings["sing_local_enabled"] = True
        c.music.sync_sing_cover_settings()
        mgr = c.music.cover_manager
        wav_path = _make_demo_wav(mgr.store.root / "focus_cover.wav", duration_sec=1.5)
        track = mgr.store.add_track(title="千本樱", artist="Miku", audio_path=wav_path, duration_sec=1.5)

        # 1. 专注态点播翻唱：干净退出番茄钟进入 sing，不被 sync_mini_player 秒掐
        with patch.object(c.pet, "prepare_activity"):
            c.pomodoro.start()
            self.assertEqual(c.active_mode, "focus")
            started = c.music.play_local_cover(track)
        self.assertTrue(started)
        self.assertEqual(c.active_mode, "sing")
        self.assertEqual(c.pomodoro.phase, "idle")
        self.assertTrue(c.music.is_local_cover_playing())

        # 2. 融合口型包络测试：mock mouth=0.92 时 sound_level 显著反映口型且保留 beat_pulse
        t0 = c.music._cover_started_at
        with patch.object(c.music, "local_cover_mouth_level", return_value=0.92):
            lvl, _pulse = c.music.local_cover_audio_sample(t0 + 0.2)
            self.assertGreaterEqual(lvl, 0.90)

        # 3. sync_cover_volume 同步音量到播放器与小播放器
        fake_player = Mock()
        fake_player.is_playing.return_value = True
        orig_player = c.music._cover_player
        c.music._cover_player = fake_player
        c.music.sync_cover_volume(42)
        fake_player.set_volume.assert_called_with(42)
        c.music._cover_player = orig_player

        # 4. 暂停本地翻唱：has_paused_local_cover 为真，绝不触发内置清唱且 apply_action("normal") 不误踢回 normal
        c.music.stop_local_cover(keep_paused=True)
        self.assertFalse(c.music.is_local_cover_playing())
        self.assertTrue(c.music.has_paused_local_cover())
        self.assertTrue(c.music.is_local_cover_active())
        self.assertFalse(c.scene_manager.sync_singing_audio(), "暂停本地翻唱期间绝不可启动 spring-hum 清唱")
        c.music.apply_action("normal")
        self.assertEqual(c.active_mode, "sing", "本地翻唱暂停态不可被外部停播事件误踢回 normal")

        # 5. 全屏避让 / 暂时隐藏 / 安静陪伴暂停均停播正在播放的翻唱防漏音
        with patch.object(c.pet, "prepare_activity"):
            self.assertTrue(c.music.play_local_cover(track))
        with patch.object(c, "_is_fullscreen_blocked", return_value=True):
            c.scene_manager.update_visibility()
        self.assertFalse(c.music.is_local_cover_playing())
        self.assertTrue(c.music.has_paused_local_cover())

        with patch.object(c, "_is_fullscreen_blocked", return_value=False):
            c.scene_manager.update_visibility()
        with patch.object(c.pet, "prepare_activity"):
            self.assertTrue(c.music.play_local_cover(track))
        c.scene_manager.set_hidden(True)
        self.assertFalse(c.music.is_local_cover_playing())
        c.scene_manager.set_hidden(False)

        with patch.object(c.pet, "prepare_activity"):
            self.assertTrue(c.music.play_local_cover(track))
        c.scene_manager.toggle_pause()
        self.assertFalse(c.music.is_local_cover_playing())
        c.scene_manager.toggle_pause()

        # 6. 歌单弹窗删曲前先停播并清空暂停态
        with patch.object(c.pet, "prepare_activity"):
            self.assertTrue(c.music.play_local_cover(track))
        lib_dlg = c.music.open_cover_library_dialog()
        self.assertEqual(lib_dlg.track_list.count(), 1)
        lib_dlg.track_list.setCurrentRow(0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            lib_dlg.delete_btn.click()
        self.assertFalse(c.music.is_local_cover_playing())
        self.assertFalse(c.music.has_paused_local_cover())
        self.assertFalse(wav_path.exists())

        # 7. open_learn_cover_dialog 重复打开必须关闭旧弹窗防泄漏
        dlg1 = c.music.open_learn_cover_dialog()
        with patch.object(dlg1, "reject", wraps=dlg1.reject) as spy_reject:
            dlg2 = c.music.open_learn_cover_dialog()
            spy_reject.assert_called_once()
            self.assertIs(c.music._cover_learn_dialog, dlg2)
            self.assertIsNot(dlg1, dlg2)
        dlg2.close()

        # 8. 后台异步解码 + 代次取消测试
        wav_async = _make_demo_wav(mgr.store.root / "async_cover.wav", duration_sec=1.0)
        tr_async = mgr.store.add_track(title="异步曲", artist="Miku", audio_path=wav_async, duration_sec=1.0)
        with patch.object(c.pet, "prepare_activity"):
            self.assertTrue(c.music.play_local_cover(tr_async, async_decode=True))
        deadline = time.monotonic() + 3.0
        while not c.music.is_local_cover_playing() and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(15)
        self.assertTrue(c.music.is_local_cover_playing())
        c.music.stop_local_cover()

    def test_fallback_fetch_models_security_and_save_settings_syncs_local_asr(self):
        # 1. _fallback_fetch_models 拦截 dpapi: 密文
        ok, models, msg = settings_logic._fallback_fetch_models("https://api.example.com/v1", "dpapi:AAAA")
        self.assertFalse(ok)
        self.assertEqual(models, [])
        self.assertIn("加密密钥", msg)

        # 2. 拦截公网明文 http:// 发 Key
        ok, _, msg = settings_logic._fallback_fetch_models("http://api.example.com/v1", "sk-secret12345678")
        self.assertFalse(ok)
        self.assertIn("明文 http://", msg)

        # 3. 禁止 3xx 重定向（且异常文本脱敏绝不泄露密钥）
        secret_key = "sk-supersecretkey999999"
        opener_mock = Mock()
        opener_mock.open.side_effect = urllib.error.HTTPError(
            "https://api.example.com/v1/models", 302, "Found", {}, None
        )
        with patch.object(settings_logic.urllib.request, "build_opener", return_value=opener_mock) as mock_build:
            ok, _, msg = settings_logic._fallback_fetch_models("https://api.example.com/v1", secret_key)
            self.assertFalse(ok)
            self.assertIn("302", msg)
            self.assertNotIn(secret_key, msg)
            handlers = mock_build.call_args.args
            self.assertTrue(any(isinstance(h, settings_logic._NoRedirectHandler) for h in handlers))

        # 异常中包含密钥明文时必须脱敏
        opener_err = Mock()
        opener_err.open.side_effect = RuntimeError(f"boom Bearer {secret_key}")
        with patch.object(settings_logic.urllib.request, "build_opener", return_value=opener_err):
            ok, _, msg = settings_logic._fallback_fetch_models("https://api.example.com/v1", secret_key)
            self.assertFalse(ok)
            self.assertNotIn(secret_key, msg)

        # 本机回环自动免代理（传入 ProxyHandler({})）
        ok_resp = Mock()
        ok_resp.read.return_value = json.dumps({"data": [{"id": "qwen2.5:7b"}]}).encode("utf-8")
        ok_resp.__enter__ = lambda s: s
        ok_resp.__exit__ = lambda *_a: False
        local_opener = Mock()
        local_opener.open.return_value = ok_resp
        with patch.object(settings_logic.urllib.request, "build_opener", return_value=local_opener) as mock_build_local:
            ok, models, _ = settings_logic._fallback_fetch_models("http://127.0.0.1:11434/v1", "")
            self.assertTrue(ok)
            self.assertEqual(models, ["qwen2.5:7b"])
            handlers = mock_build_local.call_args.args
            proxy_handlers = [h for h in handlers if isinstance(h, settings_logic.urllib.request.ProxyHandler)]
            self.assertEqual(len(proxy_handlers), 1)
            self.assertEqual(proxy_handlers[0].proxies, {})

        # 4. save_settings_panel 保存时联动调用 asr_mgr.sync_local_service()
        fake_asr = Mock()
        self.c.asr_manager = fake_asr
        self.assertTrue(self.c.panel.save(refresh_connection=False))
        fake_asr.sync_local_service.assert_called_once()


if __name__ == "__main__":
    unittest.main()

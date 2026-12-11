"""MikuDesktop v3.2 Wave 3C（B10 本机初音翻唱 4 连升级）全面回归与真机 DSP 验证测试：
1. 服务端 local_sing_server.py：
   - 升级 1：POST /jobs/{id}/cancel 取消排队与运行中任务、杀死子进程树释放显存、不污染曲库索引 + 完整安全守卫；
   - 升级 2：Stage 1 24-bit FLAC 内容哈希茎干缓存命中跳过分离 + 目录级 LRU（2.0GB / 1.5GB）保护活跃项淘汰最旧项；
   - 升级 3：纯 NumPy 向量化 FFT-ACF / CMNDF-YIN 基频估算（140Hz 男声→+12、330Hz 女声→0、噪声→不可估，<100ms、0 显存）与 pitch_shift="auto"；
   - 升级 4：POST /library/{id}/remix 纯 CPU 版本化 _mix<rev>.wav、Windows 播放锁 PermissionError 容错、旧曲目 409 与越界参数 400 拦截；
2. 主程序侧：
   - sing_cover_store：旧 covers.json 100% 向后兼容 + 新元数据字段 + update_track_mix 原子落盘；
   - sing_cover_engine：cancel_cover_job / remix_cover_track / pitch_shift="auto" / SSRF & 路径穿越拦截 / SingCoverManager 信号联动；
   - sing_cover_ui：LearnCoverDialog 自动音高下拉 + 取消练歌 + 推荐重练角标 + 无滚轮守卫；CoverLibraryDialog 可折叠 0.1s 调音台微面板 + 取消 + 推荐重练；
   - mini_player：活动练歌任务进度条与一键取消按钮，非任务态严格保持 89px 原几何零破坏。
"""
from __future__ import annotations

from array import array
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sing_cover_store import CoverTrack, SingCoverStore

_LOCAL_SING_ENV = os.environ.get("MIKU_LOCAL_SING_SERVER", "").strip()
LOCAL_SING_SERVER_PATH = Path(_LOCAL_SING_ENV) if _LOCAL_SING_ENV else None
HAS_QT = importlib.util.find_spec("PySide6") is not None
HAS_NUMPY = importlib.util.find_spec("numpy") is not None
HAS_AUDIO_DSP = all(importlib.util.find_spec(m) is not None for m in ("numpy", "soundfile", "scipy"))

if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget
    from mini_player import MiniPlayer
    import sing_cover_engine as eng_mod
    from sing_cover_engine import (
        DEFAULT_LOCAL_SING_URL,
        SingCoverManager,
        cancel_cover_job,
        poll_cover_job,
        remix_cover_track,
        submit_cover_job,
    )
    from sing_cover_ui import CoverLibraryDialog, LearnCoverDialog


def _load_local_sing_server_module():
    if LOCAL_SING_SERVER_PATH is None or not LOCAL_SING_SERVER_PATH.is_file():
        return None
    spec = importlib.util.spec_from_file_location("local_sing_server_v2_test_mod", str(LOCAL_SING_SERVER_PATH))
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


def _http_raw_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8.0)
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


class _FakeHttpResponse:
    def __init__(self, payload: dict | list | str, status: int = 200):
        self.status = status
        if isinstance(payload, (dict, list)):
            self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        else:
            self._data = str(payload).encode("utf-8")

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            data = self._data
            self._data = b""
            return data
        chunk = self._data[:n]
        self._data = self._data[n:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


@unittest.skipUnless(
    LOCAL_SING_SERVER_PATH is not None and LOCAL_SING_SERVER_PATH.is_file(),
    "local_sing_server.py not present (set MIKU_LOCAL_SING_SERVER)",
)
class LocalSingServerV2UpgradeTests(unittest.TestCase):
    """覆盖 local_sing_server.py v3.2 四连升级：取消/显存释放、茎干缓存 LRU、纯 NumPy Auto Pitch、0.1s 实时混音。"""

    @classmethod
    def setUpClass(cls):
        cls.srv_mod = _load_local_sing_server_module()
        assert cls.srv_mod is not None

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-w3c-v2-srv-", dir=Path(__file__).parent)
        )
        self.tmp_root = Path(self.temp)
        self.outputs_dir = self.tmp_root / "outputs"
        self.work_tmp = self.tmp_root / "tmp"
        self.cache_root = self.tmp_root / "cache"
        self.stem_cache_dir = self.cache_root / "stems"
        self.conv_cache_dir = self.cache_root / "converted"
        for d in (self.outputs_dir, self.work_tmp, self.stem_cache_dir, self.conv_cache_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.enterContext(patch.object(self.srv_mod, "DEFAULT_OUTPUTS_DIR", self.outputs_dir))
        self.enterContext(patch.object(self.srv_mod, "TMP_ROOT", self.work_tmp))
        self.enterContext(patch.object(self.srv_mod, "CACHE_ROOT", self.cache_root))
        self.enterContext(patch.object(self.srv_mod, "STEM_CACHE_DIR", self.stem_cache_dir))
        self.enterContext(patch.object(self.srv_mod, "CONVERTED_CACHE_DIR", self.conv_cache_dir))
        self.enterContext(patch.object(self.srv_mod, "LIBRARY_INDEX_PATH", self.outputs_dir / "library.json"))

        self.sample_wav = _write_pcm16_wav(self.tmp_root / "sample.wav", [1500] * 1600)

    def _start_test_server(self, *, token: str = ""):
        self.enterContext(
            patch.dict(
                os.environ,
                {"MIKU_SING_TOKEN": token, "MIKU_SING_ALLOWED_OUTPUT_DIRS": ""},
                clear=False,
            )
        )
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
        return state, port

    def test_http_guards_on_cancel_and_remix_endpoints(self):
        state, port = self._start_test_server(token="tok-v32-sec")
        json_hdr = {"Content-Type": "application/json", "X-Miku-Token": "tok-v32-sec"}

        # 1. Host DNS rebinding / Origin / Sec-Fetch-Site / Content-Type / Token 全线拦截
        code, _ = _http_raw_request(port, "POST", "/jobs/abc123/cancel", headers={"Host": "evil.com:9882", **json_hdr}, body=b"{}")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "POST", "/jobs/abc123/cancel", headers={"Origin": "https://evil.test", **json_hdr}, body=b"{}")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "POST", "/jobs/abc123/cancel", headers={"Content-Type": "text/plain", "X-Miku-Token": "tok-v32-sec"}, body=b"{}")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "POST", "/jobs/abc123/cancel", headers={"Content-Type": "application/json"}, body=b"{}")
        self.assertEqual(code, 403)

        code, _ = _http_raw_request(port, "POST", "/library/cover_1/remix", headers={"Sec-Fetch-Site": "cross-site", **json_hdr}, body=b"{}")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "POST", "/library/cover_1/remix", headers={"Content-Type": "text/plain", "X-Miku-Token": "tok-v32-sec"}, body=b"{}")
        self.assertEqual(code, 403)
        code, _ = _http_raw_request(port, "POST", "/library/cover_1/remix", headers={"Content-Type": "application/json", "X-Miku-Token": "wrong"}, body=b"{}")
        self.assertEqual(code, 403)

        # 2. track_id 穿越拦截 + 越界/非法混音参数 400 拦截
        code, _ = _http_raw_request(port, "POST", "/library/..%2Fevil/remix", headers=json_hdr, body=b"{}")
        self.assertEqual(code, 400)
        for bad_body in (
            {"vocal_gain_db": 6.5, "inst_gain_db": 0.0, "reverb_wet": 0.12},
            {"vocal_gain_db": -6.1, "inst_gain_db": 0.0, "reverb_wet": 0.12},
            {"vocal_gain_db": 0.0, "inst_gain_db": 9.0, "reverb_wet": 0.12},
            {"vocal_gain_db": 0.0, "inst_gain_db": 0.0, "reverb_wet": 0.35},
            {"vocal_gain_db": 0.0, "inst_gain_db": 0.0, "reverb_wet": -0.05},
            {"vocal_gain_db": True, "inst_gain_db": 0.0, "reverb_wet": 0.12},
            {"vocal_gain_db": "NaN", "inst_gain_db": 0.0, "reverb_wet": 0.12},
        ):
            code, resp = _http_raw_request(
                port,
                "POST",
                "/library/cover_123/remix",
                headers=json_hdr,
                body=json.dumps(bad_body).encode("utf-8"),
            )
            self.assertEqual(code, 400, msg=f"越界混音参数必须拦截 400: {bad_body} -> {resp}")

    def test_cancel_queued_and_running_job_kills_real_subprocess_and_preserves_library(self):
        state, port = self._start_test_server(token="tok-cancel")
        hdrs = {"Content-Type": "application/json", "X-Miku-Token": "tok-cancel"}

        # 1. 取消排队中的任务：立刻标为 cancelled，执行器唤醒时直接跳过
        with patch.object(state._executor, "submit"):
            sub_q = state.submit_job(
                audio_path=str(self.sample_wav),
                title="排队被取消曲",
                artist="",
                pitch_shift=0,
                output_dir="",
            )
        qid = sub_q["job_id"]
        code, resp = _http_raw_request(port, "POST", f"/jobs/{qid}/cancel", headers=hdrs, body=b"{}")
        self.assertEqual(code, 200, msg=resp)
        self.assertEqual(resp["status"], "cancelled")
        self.assertTrue(resp["cancel_requested"])
        # 立即 GET /jobs/{id} 同样返回 cancelled
        code_g, resp_g = _http_raw_request(port, "GET", f"/jobs/{qid}", headers={"X-Miku-Token": "tok-cancel"})
        self.assertEqual(code_g, 200)
        self.assertEqual(resp_g["status"], "cancelled")
        # 若线程池随后调度 _execute_job，必须直接跳过，绝不写库
        with patch.object(state, "_run_worker_stage", side_effect=AssertionError("已取消任务绝不可启动 worker")):
            state._execute_job(qid)
        self.assertEqual(state.get_job(qid)["status"], "cancelled")
        self.assertEqual(state.list_library(), [])

        # 2. 取消正在运行的真实子进程：立刻杀死子进程树，状态稳健落为 cancelled
        with patch.object(state._executor, "submit"):
            sub_r = state.submit_job(
                audio_path=str(self.sample_wav),
                title="运行中被取消曲",
                artist="",
                pitch_shift=0,
                output_dir="",
            )
        rid = sub_r["job_id"]
        sleeper = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: sleeper.kill() if sleeper.poll() is None else None)
        with state._lock:
            rec = state._jobs[rid]
            rec["status"] = "converting"
            rec["progress"] = 55
            rec["stage_label"] = "初音音色转换中…"
            rec.active_proc = sleeper
            state._active_job_id = rid
            state._active_proc = sleeper

        code_c, resp_c = _http_raw_request(port, "POST", f"/jobs/{rid}/cancel", headers=hdrs, body=b"{}")
        self.assertEqual(code_c, 200, msg=resp_c)
        self.assertEqual(resp_c["status"], "cancelled")
        self.assertIsNotNone(sleeper.poll(), "运行中子进程必须在 cancel 返回前已被彻底终止释放显存")
        self.assertEqual(state.list_library(), [])

        # 3. 已完成任务取消返回 409，未知任务取消返回 404
        with state._lock:
            state._jobs["done_1"] = self.srv_mod.JobState({"job_id": "done_1", "status": "done"})
        code_409, _ = _http_raw_request(port, "POST", "/jobs/done_1/cancel", headers=hdrs, body=b"{}")
        self.assertEqual(code_409, 409)
        code_404, _ = _http_raw_request(port, "POST", "/jobs/nonexistent_99/cancel", headers=hdrs, body=b"{}")
        self.assertEqual(code_404, 404)

    def test_directory_lru_eviction_respects_budget_and_protects_active_hash(self):
        srv = self.srv_mod
        cache_dir = self.tmp_root / "lru_test"
        cache_dir.mkdir(parents=True, exist_ok=True)

        def _make_entry(name: str, size_bytes: int, last_acc: float) -> Path:
            d = cache_dir / name
            d.mkdir(parents=True, exist_ok=True)
            (d / "data.bin").write_bytes(b"x" * size_bytes)
            (d / "meta.json").write_text(json.dumps({"last_accessed": last_acc}), encoding="utf-8")
            return d

        d_active_old = _make_entry("aaaa1111bbbb", 1000, 100.0)
        d_evict_1 = _make_entry("cccc2222dddd", 1000, 200.0)
        d_keep_new = _make_entry("eeee3333ffff", 1000, 300.0)

        # 上限 2200 字节，保护最老的活跃项 aaaa1111bbbb -> 只能淘汰次旧的 cccc2222dddd
        evicted = srv._enforce_cache_lru(
            cache_dir,
            max_bytes=2200,
            incoming_bytes=0,
            protected_names={"aaaa1111bbbb"},
        )
        self.assertEqual(evicted, ["cccc2222dddd"])
        self.assertTrue(d_active_old.is_dir(), "绝不能淘汰正在使用的受保护缓存项")
        self.assertFalse(d_evict_1.exists(), "最久未访问的非保护项应被 LRU 淘汰")
        self.assertTrue(d_keep_new.is_dir())

    @unittest.skipUnless(HAS_NUMPY, "Requires numpy for pure-NumPy Auto Pitch verification")
    def test_auto_pitch_accuracy_speed_under_100ms_and_edge_cases(self):
        import numpy as np

        srv = self.srv_mod
        sr = 48000
        # 30 秒带泛音与停顿的合成人声
        t = np.arange(sr * 30, dtype=np.float32) / float(sr)
        gate = ((t % 1.8) < 1.2).astype(np.float32)

        # 预热 NumPy FFT 计划
        _ = srv.estimate_vocal_f0_and_pitch(np.sin(2.0 * np.pi * 220.0 * t[: sr * 2]).astype(np.float32), sr)

        # 1. 男声 140Hz -> 准确识别基频并推荐 +12 半音，耗时 < 100ms
        male_140 = gate * (
            0.55 * np.sin(2.0 * np.pi * 140.0 * t)
            + 0.30 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.15 * np.sin(2.0 * np.pi * 420.0 * t)
        )
        t0 = time.perf_counter()
        res_m = srv.estimate_vocal_f0_and_pitch(male_140, sr)
        dt_m_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(dt_m_ms, 100.0, msg=f"Auto Pitch 耗时超标: {dt_m_ms:.1f}ms")
        self.assertAlmostEqual(res_m["f0_median_hz"], 140.0, delta=2.0)
        self.assertEqual(res_m["recommended_pitch"], 12)
        self.assertGreater(res_m["f0_confidence"], 0.70)
        self.assertIn("+12", res_m["pitch_hint"])

        # 2. 女声 330Hz -> 准确识别并推荐原调 0 半音，耗时 < 100ms
        fem_330 = gate * (
            0.55 * np.sin(2.0 * np.pi * 330.0 * t)
            + 0.30 * np.sin(2.0 * np.pi * 660.0 * t)
            + 0.15 * np.sin(2.0 * np.pi * 990.0 * t)
        )
        t0 = time.perf_counter()
        res_f = srv.estimate_vocal_f0_and_pitch(fem_330, sr)
        dt_f_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(dt_f_ms, 100.0, msg=f"Auto Pitch 耗时超标: {dt_f_ms:.1f}ms")
        self.assertAlmostEqual(res_f["f0_median_hz"], 330.0, delta=2.0)
        self.assertEqual(res_f["recommended_pitch"], 0)
        self.assertGreater(res_f["f0_confidence"], 0.70)

        # 3. 纯白噪声与过短静音 -> 标记不可估（recommended_pitch=None），绝不瞎推
        rng = np.random.default_rng(2026)
        noise = rng.standard_normal(sr * 3).astype(np.float32) * 0.25
        res_n = srv.estimate_vocal_f0_and_pitch(noise, sr)
        self.assertIsNone(res_n["recommended_pitch"])
        self.assertEqual(res_n["f0_median_hz"], 0.0)

        short_clip = np.zeros(int(sr * 0.15), dtype=np.float32)
        res_s = srv.estimate_vocal_f0_and_pitch(short_clip, sr)
        self.assertIsNone(res_s["recommended_pitch"])

    @unittest.skipUnless(HAS_AUDIO_DSP, "Requires numpy/soundfile/scipy for FLAC stem cache & Auto Pitch pipeline test")
    def test_stem_cache_hit_skips_stage1_and_auto_pitch_resolves_before_stage2(self):
        import numpy as np
        import soundfile as sf

        srv = self.srv_mod
        sr = srv.TARGET_SR
        t = np.arange(int(sr * 1.5), dtype=np.float32) / float(sr)
        male_voc = (0.45 * np.sin(2.0 * np.pi * 140.0 * t) + 0.25 * np.sin(2.0 * np.pi * 280.0 * t)).astype(np.float32)
        inst_stereo = np.stack(
            [0.20 * np.sin(2.0 * np.pi * 110.0 * t), 0.20 * np.sin(2.0 * np.pi * 165.0 * t)],
            axis=1,
        ).astype(np.float32)
        src_song = self.tmp_root / "male_song_source.wav"
        sf.write(str(src_song), inst_stereo + male_voc[:, None] * 0.5, sr, subtype="PCM_16", format="WAV")

        state = srv.SingServiceState()
        self.addCleanup(state.shutdown)
        stage_calls: list[tuple[str, dict]] = []

        def fake_worker_stage(_job_id: str, stage: str, payload: dict, work_dir: Path) -> dict:
            stage_calls.append((stage, dict(payload)))
            if stage == "separate":
                v_wav = work_dir / "vocals.wav"
                i_wav = work_dir / "instrumental.wav"
                v_flac = work_dir / "vocals.flac"
                i_flac = work_dir / "instrumental.flac"
                sf.write(str(v_wav), male_voc, sr, subtype="FLOAT")
                sf.write(str(i_wav), inst_stereo, sr, subtype="FLOAT")
                srv._write_flac_24bit(v_flac, male_voc, sr)
                srv._write_flac_24bit(i_flac, inst_stereo, sr)
                f0_info = srv.estimate_vocal_f0_and_pitch(male_voc, sr)
                return {
                    "vocals_path": str(v_wav),
                    "instrumental_path": str(i_wav),
                    "vocals_flac_path": str(v_flac),
                    "instrumental_flac_path": str(i_flac),
                    "samples_48k": len(male_voc),
                    "duration_sec": 1.5,
                    **f0_info,
                }
            if stage == "convert":
                m_wav = work_dir / "miku_vocals.wav"
                m_flac = work_dir / "miku_vocals.flac"
                miku_pcm = (0.40 * np.sin(2.0 * np.pi * 330.0 * t)).astype(np.float32)
                sf.write(str(m_wav), miku_pcm, sr, subtype="FLOAT")
                srv._write_flac_24bit(m_flac, miku_pcm, sr)
                return {
                    "miku_vocals_path": str(m_wav),
                    "miku_vocals_flac_path": str(m_flac),
                }
            if stage == "mix":
                return srv._run_stage_mix({**payload, "emit_progress": False})
            raise AssertionError(f"unexpected stage: {stage}")

        with patch.object(state._executor, "submit"), \
                patch.object(state, "_run_worker_stage", side_effect=fake_worker_stage):
            # 第 1 次提交（pitch_shift="auto"）：执行 Stage 1 + 写 24-bit FLAC 缓存 + 自动采纳 +12 进入 Stage 2
            sub1 = state.submit_job(
                audio_path=str(src_song),
                title="男声测试曲",
                artist="原唱",
                pitch_shift="auto",
                output_dir="",
            )
            state._execute_job(sub1["job_id"])
            job1 = state.get_job(sub1["job_id"])
            self.assertEqual(job1["status"], "done", msg=job1.get("error"))
            self.assertFalse(job1["stem_cache_hit"])
            self.assertEqual(job1["recommended_pitch"], 12)
            self.assertEqual(job1["pitch_shift"], 12, "pitch_shift='auto' 必须在 Stage 2 前采纳推荐 +12")
            self.assertTrue(job1["can_remix"])

            convert_call_1 = [p for st, p in stage_calls if st == "convert"][0]
            self.assertEqual(convert_call_1["pitch_shift"], 12)

            stem_hash = srv._compute_file_sha256_prefix(src_song)
            stem_dir = self.stem_cache_dir / stem_hash
            self.assertEqual(sf.info(str(stem_dir / "vocals.flac")).subtype, "PCM_24")
            self.assertEqual(sf.info(str(stem_dir / "instrumental.flac")).subtype, "PCM_24")
            meta = json.loads((stem_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["recommended_pitch"], 12)
            self.assertAlmostEqual(meta["f0_median_hz"], 140.0, delta=2.0)

            conv_dir = self.conv_cache_dir / job1["track_id"]
            self.assertEqual(sf.info(str(conv_dir / "miku_vocals.flac")).subtype, "PCM_24")

            # 第 2 次提交同一首歌（改移调为 0 且换标题）：0 秒命中茎干缓存，绝不再跑 Stage 1！
            sub2 = state.submit_job(
                audio_path=str(src_song),
                title="男声测试曲（原调重练）",
                artist="原唱",
                pitch_shift=0,
                output_dir="",
            )
            state._execute_job(sub2["job_id"])
            job2 = state.get_job(sub2["job_id"])
            self.assertEqual(job2["status"], "done", msg=job2.get("error"))
            self.assertTrue(job2["stem_cache_hit"])
            self.assertEqual(job2["pitch_shift"], 0)
            self.assertEqual(job2["recommended_pitch"], 12)
            separate_calls = [st for st, _ in stage_calls if st == "separate"]
            self.assertEqual(len(separate_calls), 1, "第二次提交同曲必须 0 秒跳过 Stage 1 分离")

    @unittest.skipUnless(HAS_AUDIO_DSP, "Requires numpy/soundfile/scipy for real CPU remix verification")
    def test_realtime_remix_versioned_wav_windows_lock_resilience_and_legacy_409(self):
        import numpy as np
        import soundfile as sf

        srv = self.srv_mod
        state, port = self._start_test_server(token="tok-remix")
        hdrs = {"Content-Type": "application/json", "X-Miku-Token": "tok-remix"}
        sr = srv.TARGET_SR
        t = np.arange(int(sr * 1.0), dtype=np.float32) / float(sr)
        voc = (0.35 * np.sin(2.0 * np.pi * 330.0 * t)).astype(np.float32)
        inst = np.stack([0.25 * np.sin(2.0 * np.pi * 110.0 * t), 0.25 * np.sin(2.0 * np.pi * 165.0 * t)], axis=1).astype(np.float32)

        stem_hash = "0123456789abcdef01234567"
        stem_dir = self.stem_cache_dir / stem_hash
        stem_dir.mkdir(parents=True, exist_ok=True)
        srv._write_flac_24bit(stem_dir / "vocals.flac", voc, sr)
        srv._write_flac_24bit(stem_dir / "instrumental.flac", inst, sr)
        (stem_dir / "meta.json").write_text(json.dumps({"last_accessed": time.time()}), encoding="utf-8")

        tid = "cover_remix01"
        conv_dir = self.conv_cache_dir / tid
        conv_dir.mkdir(parents=True, exist_ok=True)
        srv._write_flac_24bit(conv_dir / "miku_vocals.flac", voc, sr)
        (conv_dir / "meta.json").write_text(
            json.dumps({"stem_hash": stem_hash, "last_accessed": time.time()}),
            encoding="utf-8",
        )

        init_wav = self.outputs_dir / "init_cover.wav"
        sf.write(str(init_wav), inst, sr, subtype="PCM_16", format="WAV")

        with state._lock:
            state._library = [
                {
                    "id": tid,
                    "track_id": tid,
                    "title": "混音测试曲",
                    "output_path": str(init_wav),
                    "stem_hash": stem_hash,
                    "mix_rev": 0,
                },
                {
                    "id": "cover_legacy01",
                    "track_id": "cover_legacy01",
                    "title": "老版本无缓存曲目",
                    "output_path": str(init_wav),
                    "mix_rev": 0,
                },
            ]
            state._save_library_locked()

        # 1. 第 1 次实时混音 -> 生成 <track_id>_mix1.wav 且极速纯 CPU 完成
        t0 = time.perf_counter()
        code1, r1 = _http_raw_request(
            port,
            "POST",
            f"/library/{tid}/remix",
            headers=hdrs,
            body=json.dumps({"vocal_gain_db": 3.5, "inst_gain_db": -2.0, "reverb_wet": 0.22}).encode("utf-8"),
        )
        dt1 = time.perf_counter() - t0
        self.assertEqual(code1, 200, msg=r1)
        self.assertEqual(r1["mix_rev"], 1)
        p1 = Path(r1["audio_path"])
        self.assertEqual(p1.name, f"{tid}_mix1.wav")
        self.assertTrue(p1.is_file())
        self.assertEqual(r1["remix_params"]["vocal_gain_db"], 3.5)
        self.assertEqual(r1["remix_params"]["inst_gain_db"], -2.0)
        self.assertAlmostEqual(r1["remix_params"]["reverb_wet"], 0.22, places=4)
        self.assertLess(dt1, 2.0)

        # 2. 模拟 Windows 正在播放 _mix1.wav 导致删除旧文件抛 PermissionError -> 不报错，稳健写出 _mix2.wav
        orig_unlink = Path.unlink

        def flaky_unlink(self_path: Path, *a, **kw):
            if self_path.name == f"{tid}_mix1.wav":
                raise PermissionError("file in use by audio player")
            return orig_unlink(self_path, *a, **kw)

        with patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink):
            code2, r2 = _http_raw_request(
                port,
                "POST",
                f"/library/{tid}/remix",
                headers=hdrs,
                body=json.dumps({"vocal_gain_db": -1.0, "inst_gain_db": 1.5, "reverb_wet": 0.0}).encode("utf-8"),
            )
        self.assertEqual(code2, 200, msg=r2)
        self.assertEqual(r2["mix_rev"], 2)
        p2 = Path(r2["audio_path"])
        self.assertEqual(p2.name, f"{tid}_mix2.wav")
        self.assertTrue(p2.is_file())
        self.assertTrue(p1.is_file(), "被播放锁占用的旧版文件删除失败时不应中断新混音")

        # 3. 锁释放后第 3 次混音自动清理历史旧版 _mix1/_mix2，保留 _mix3
        code3, r3 = _http_raw_request(
            port,
            "POST",
            f"/library/{tid}/remix",
            headers=hdrs,
            body=json.dumps({"vocal_gain_db": 0.0, "inst_gain_db": 0.0, "reverb_wet": 0.12}).encode("utf-8"),
        )
        self.assertEqual(code3, 200, msg=r3)
        self.assertEqual(r3["mix_rev"], 3)
        self.assertTrue(Path(r3["audio_path"]).is_file())
        self.assertFalse(p1.exists())
        self.assertFalse(p2.exists())

        # 4. 旧曲目无缓存返回 409 与清晰中文引导提示
        code_old, r_old = _http_raw_request(
            port,
            "POST",
            "/library/cover_legacy01/remix",
            headers=hdrs,
            body=json.dumps({"vocal_gain_db": 1.0, "inst_gain_db": 0.0, "reverb_wet": 0.12}).encode("utf-8"),
        )
        self.assertEqual(code_old, 409, msg=r_old)
        self.assertIn("未保留分离干声缓存", r_old.get("error", ""))


class SingCoverStoreV2Tests(unittest.TestCase):
    """零 Qt 依赖测试：covers.json 向后兼容加载与 update_track_mix 原子落盘。"""

    def test_legacy_covers_json_compat_and_update_track_mix(self):
        with tempfile.TemporaryDirectory(prefix="miku-w3c-v2-store-", dir=Path(__file__).parent) as tmp:
            data_dir = Path(tmp) / "data"
            covers_root = data_dir / "sing_covers"
            covers_root.mkdir(parents=True, exist_ok=True)
            wav_old = _write_pcm16_wav(covers_root / "legacy.wav", [1000] * 400)
            wav_mix1 = _write_pcm16_wav(covers_root / "old1_mix1.wav", [1200] * 400)

            # 模拟 v3.1 旧版 covers.json（不含任何 v3.2 新增字段）
            legacy_payload = {
                "version": 1,
                "tracks": [
                    {
                        "id": "old1",
                        "title": "旧版翻唱",
                        "artist": "Miku",
                        "audio_path": str(wav_old),
                        "source_path": "",
                        "pitch_shift": 0,
                        "duration_sec": 120.0,
                        "favorite": True,
                        "created_at": "2026-11-01T12:00:00",
                        "play_count": 3,
                    }
                ],
            }
            (covers_root / "covers.json").write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

            store = SingCoverStore(data_dir)
            tr = store.get_track("old1")
            self.assertIsNotNone(tr)
            self.assertEqual(tr.f0_median_hz, 0.0)
            self.assertIsNone(tr.recommended_pitch)
            self.assertEqual(tr.pitch_hint, "")
            self.assertEqual(tr.vocal_gain_db, 0.0)
            self.assertEqual(tr.inst_gain_db, 0.0)
            self.assertAlmostEqual(tr.reverb_wet, 0.12, places=4)
            self.assertFalse(tr.can_remix)
            self.assertEqual(tr.mix_rev, 0)

            # 原子更新混音元数据并验证持久化重读
            updated = store.update_track_mix(
                "old1",
                audio_path=wav_mix1,
                vocal_gain_db=2.5,
                inst_gain_db=-1.5,
                reverb_wet=0.20,
                mix_rev=1,
                can_remix=True,
                duration_sec=120.5,
            )
            self.assertIsNotNone(updated)
            self.assertEqual(updated.audio_path, str(wav_mix1))
            self.assertEqual(updated.mix_rev, 1)
            self.assertTrue(updated.can_remix)
            self.assertEqual(list(covers_root.glob("*.tmp")), [])

            store2 = SingCoverStore(data_dir)
            tr2 = store2.get_track("old1")
            self.assertEqual(tr2.vocal_gain_db, 2.5)
            self.assertEqual(tr2.inst_gain_db, -1.5)
            self.assertAlmostEqual(tr2.reverb_wet, 0.20, places=4)
            self.assertEqual(tr2.mix_rev, 1)
            self.assertTrue(tr2.can_remix)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop\\.venv for Qt UI & SingCoverManager tests")
class SingCoverEngineUiAndMiniPlayerV2Tests(unittest.TestCase):
    """主程序侧 4 连升级集成测试（Engine + LearnCoverDialog + CoverLibraryDialog + MiniPlayer）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-w3c-v2-qt-", dir=Path(__file__).parent)
        )
        self.tmp_root = Path(self.temp)

    def test_engine_pure_functions_cancel_remix_auto_pitch_and_ssrf_block(self):
        # 1. 非回环 SSRF 全面阻断（零网络调用）
        with patch.object(eng_mod, "_urlopen_local_aware") as mock_open:
            for bad_url in ("http://evil.com:9882", "http://192.168.1.5:9882"):
                ok_c, msg_c, _ = cancel_cover_job(bad_url, "job_1")
                self.assertFalse(ok_c)
                self.assertIn("回环", msg_c)
                ok_r, msg_r, _ = remix_cover_track(bad_url, "cover_1")
                self.assertFalse(ok_r)
                self.assertIn("回环", msg_r)
            # 路径穿越与越界参数在网络请求前直接拦截
            ok_bad_id, _, _ = remix_cover_track(DEFAULT_LOCAL_SING_URL, "../escape")
            self.assertFalse(ok_bad_id)
            ok_bad_gain, _, _ = remix_cover_track(DEFAULT_LOCAL_SING_URL, "cover_1", vocal_gain_db=9.0)
            self.assertFalse(ok_bad_gain)
            ok_bad_rev, _, _ = remix_cover_track(DEFAULT_LOCAL_SING_URL, "cover_1", reverb_wet=0.5)
            self.assertFalse(ok_bad_rev)
            mock_open.assert_not_called()

        # 2. submit_cover_job 支持 pitch_shift="auto"，cancel_cover_job & remix_cover_track 协议对齐
        src_wav = _write_pcm16_wav(self.tmp_root / "auto_in.wav", [1000] * 1600)
        mix_wav = _write_pcm16_wav(self.tmp_root / "cover_1_mix1.wav", [1000] * 1600)
        reqs = []

        def fake_open(req, *, timeout=None):
            reqs.append(req)
            if req.full_url.endswith("/jobs/cover"):
                return _FakeHttpResponse({"ok": True, "job_id": "j_auto", "status": "queued"}, 202)
            if req.full_url.endswith("/jobs/j_auto/cancel"):
                return _FakeHttpResponse({"ok": True, "job_id": "j_auto", "status": "cancelled", "message": "已取消练歌并释放显存"})
            if req.full_url.endswith("/jobs/j_auto"):
                return _FakeHttpResponse({
                    "ok": True,
                    "job_id": "j_auto",
                    "status": "converting",
                    "progress": 52,
                    "stage_label": "初音音色转换中…",
                    "recommended_pitch": 12,
                    "f0_median_hz": 141.5,
                    "pitch_hint": "原唱偏低(约 142Hz 男声)，推荐 +12 半音",
                    "stem_cache_hit": True,
                })
            if req.full_url.endswith("/library/cover_1/remix"):
                return _FakeHttpResponse({
                    "ok": True,
                    "track_id": "cover_1",
                    "audio_path": str(mix_wav),
                    "mix_rev": 1,
                    "remix_params": {"vocal_gain_db": 2.0, "inst_gain_db": -1.0, "reverb_wet": 0.18},
                })
            return _FakeHttpResponse({"ok": True})

        with patch.object(eng_mod, "_urlopen_local_aware", side_effect=fake_open):
            ok_s, err_s, _ = submit_cover_job(DEFAULT_LOCAL_SING_URL, src_wav, title="自动调音", pitch_shift="auto")
            self.assertTrue(ok_s, msg=err_s)
            self.assertEqual(json.loads(reqs[-1].data.decode("utf-8"))["pitch_shift"], "auto")

            ok_p, err_p, pdata = poll_cover_job(DEFAULT_LOCAL_SING_URL, "j_auto")
            self.assertTrue(ok_p, msg=err_p)
            self.assertEqual(pdata["recommended_pitch"], 12)
            self.assertAlmostEqual(pdata["f0_median_hz"], 141.5, places=1)
            self.assertTrue(pdata["stem_cache_hit"])

            ok_c, msg_c, cdata = cancel_cover_job(DEFAULT_LOCAL_SING_URL, "j_auto")
            self.assertTrue(ok_c, msg=msg_c)
            self.assertEqual(cdata["status"], "cancelled")

            ok_r, err_r, rdata = remix_cover_track(
                DEFAULT_LOCAL_SING_URL,
                "cover_1",
                vocal_gain_db=2.0,
                inst_gain_db=-1.0,
                reverb_wet=0.18,
            )
            self.assertTrue(ok_r, msg=err_r)
            self.assertEqual(rdata["mix_rev"], 1)
            self.assertEqual(rdata["audio_path"], str(mix_wav))

    def test_manager_cancel_active_job_and_remix_track_lifecycle(self):
        mgr = SingCoverManager(data_dir=self.tmp_root / "mgr_data", enabled=True)
        self.addCleanup(mgr.close)
        mgr.poll_interval_ms = 20

        # 1. cancel_active_job 调用后端并触发 job_cancelled 信号、释放 busy
        mgr._active_job = {
            "job_id": "job_running_1",
            "title": "练歌中",
            "artist": "",
            "source_path": "",
            "pitch_shift": "auto",
            "from_capture": False,
            "base_url": DEFAULT_LOCAL_SING_URL,
            "status": "converting",
            "progress": 50,
            "stage_label": "初音音色转换中…",
            "consecutive_errors": 0,
        }
        cancelled_msgs = []
        mgr.job_cancelled.connect(cancelled_msgs.append)
        with patch.object(
            eng_mod,
            "cancel_cover_job",
            return_value=(True, "已取消练歌并释放显存", {"status": "cancelled"}),
        ) as mock_cancel:
            ok, _ = mgr.cancel_active_job()
            self.assertTrue(ok)
            self.assertFalse(mgr.is_busy())
            deadline = time.monotonic() + 2.0
            while not cancelled_msgs and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(10)
        mock_cancel.assert_called_once()
        self.assertEqual(len(cancelled_msgs), 1)
        self.assertIn("取消", cancelled_msgs[0])

        # 2. remix_track 成功更新 store 并发射 remix_finished；失败发射 remix_failed
        init_wav = _write_pcm16_wav(mgr.store.root / "c1.wav", [1000] * 800)
        new_wav = _write_pcm16_wav(mgr.store.root / "c1_mix1.wav", [1500] * 800)
        mgr.store.add_track(title="混音曲", audio_path=init_wav, track_id="c1", can_remix=True)

        remixed = []
        remix_errs = []
        mgr.remix_finished.connect(remixed.append)
        mgr.remix_failed.connect(remix_errs.append)

        with patch.object(
            eng_mod,
            "remix_cover_track",
            return_value=(
                True,
                "",
                {
                    "audio_path": str(new_wav),
                    "mix_rev": 1,
                    "duration_sec": 1.2,
                    "remix_params": {"vocal_gain_db": 1.5, "inst_gain_db": -2.5, "reverb_wet": 0.20},
                },
            ),
        ):
            ok_rm, err_rm = mgr.remix_track("c1", vocal_gain_db=1.5, inst_gain_db=-2.5, reverb_wet=0.20)
            self.assertTrue(ok_rm, msg=err_rm)
            deadline = time.monotonic() + 2.0
            while not remixed and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(10)
        self.assertEqual(len(remixed), 1)
        self.assertEqual(remixed[0].mix_rev, 1)
        self.assertEqual(remixed[0].vocal_gain_db, 1.5)
        self.assertEqual(remixed[0].inst_gain_db, -2.5)
        self.assertAlmostEqual(remixed[0].reverb_wet, 0.20, places=4)
        self.assertEqual(mgr.store.get_track("c1").audio_path, str(new_wav.resolve()))

        with patch.object(
            eng_mod,
            "remix_cover_track",
            return_value=(False, "该旧曲目未保留分离干声缓存，请点击重练一次后即可实时微调混音", {}),
        ):
            ok_rm2, _ = mgr.remix_track("c1", vocal_gain_db=0.0, inst_gain_db=0.0, reverb_wet=0.12)
            self.assertTrue(ok_rm2)
            deadline = time.monotonic() + 2.0
            while not remix_errs and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(10)
        self.assertEqual(len(remix_errs), 1)
        self.assertIn("未保留分离干声缓存", remix_errs[0])

    def test_learn_and_library_dialogs_v2_ui_controls_and_no_wheel_guards(self):
        mgr = SingCoverManager(data_dir=self.tmp_root / "ui_v2_data", enabled=True)
        self.addCleanup(mgr.close)
        plain_wav = _write_pcm16_wav(self.tmp_root / "demo.wav", [2000] * 1600)

        # 1. LearnCoverDialog：Auto Pitch 下拉 + 无滚轮守卫 + 活动任务取消按钮 + 推荐移调角标
        dlg = LearnCoverDialog(
            capture_dir=mgr.capture_dir,
            initial_title="新曲测试",
            initial_source_path=str(plain_wav),
            initial_pitch="auto",
            cover_manager=mgr,
        )
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        self.assertEqual(dlg.pitch_combo.itemData(0), "auto")
        self.assertIn("自动估算原唱音高", dlg.pitch_combo.itemText(0))
        self.assertTrue(bool(dlg.pitch_combo.property("_miku_no_wheel_guarded")))
        self.assertTrue(bool(dlg.pitch_spin.property("_miku_no_wheel_guarded")))
        self.assertEqual(dlg.selected_pitch_shift(), "auto")

        # 活动练歌状态触发取消横幅显现，点「取消练歌」调用 cancel_active_job
        mgr.status_changed.emit("job_ui_1", 40, "初音音色转换中…")
        self.app.processEvents()
        self.assertFalse(dlg.active_job_banner.isHidden())
        with patch.object(mgr, "cancel_active_job", return_value=(True, "正在取消…")) as mock_cancel:
            dlg.cancel_job_btn.click()
            mock_cancel.assert_called_once()
        mgr.job_cancelled.emit("已取消练歌")
        self.app.processEvents()
        self.assertTrue(dlg.active_job_banner.isHidden())

        # 推荐移调角标与当前手动移调不同时显现，一键重练直接切换并提交
        dlg.pitch_female_btn.click()
        dlg.set_pitch_recommendation(12, pitch_hint="原唱偏低(约 140Hz 男声)，推荐 +12 半音")
        self.app.processEvents()
        self.assertFalse(dlg.recommend_banner.isHidden())
        self.assertIn("+12 半音", dlg.apply_recommend_btn.text())
        submitted = []
        dlg.cover_submitted.connect(submitted.append)
        dlg.apply_recommend_btn.click()
        self.assertEqual(len(submitted), 1)
        self.assertEqual(submitted[0]["pitch_shift"], 12)

        # 再次验证选择 "auto" 提交时 payload["pitch_shift"] == "auto"
        dlg_auto = LearnCoverDialog(
            capture_dir=mgr.capture_dir,
            initial_title="自动移调曲",
            initial_source_path=str(plain_wav),
            initial_pitch="auto",
        )
        self.addCleanup(dlg_auto.close)
        sub_auto = []
        dlg_auto.cover_submitted.connect(sub_auto.append)
        dlg_auto.submit_btn.click()
        self.assertEqual(len(sub_auto), 1)
        self.assertEqual(sub_auto[0]["pitch_shift"], "auto")

        # 2. CoverLibraryDialog：可折叠调音台微面板 + 3 滑块无滚轮守卫 + 推荐角标一键重练 + 取消练歌
        cov_wav = _write_pcm16_wav(mgr.store.root / "lib_v2.wav", [2000] * 1600)
        mgr.store.add_track(
            title="微调曲目",
            artist="Miku",
            audio_path=cov_wav,
            source_path=plain_wav,
            pitch_shift=0,
            recommended_pitch=12,
            pitch_hint="原唱偏低(约 142Hz 男声)，推荐 +12 半音",
            vocal_gain_db=1.0,
            inst_gain_db=-1.0,
            reverb_wet=0.15,
            can_remix=True,
            track_id="tr_v2",
        )
        lib = CoverLibraryDialog(mgr)
        self.addCleanup(lib.close)
        lib.show()
        self.app.processEvents()

        # 滑块全部挂载 install_no_wheel_guard
        for sl in (lib.vocal_gain_slider, lib.inst_gain_slider, lib.reverb_wet_slider):
            self.assertTrue(bool(sl.property("_miku_no_wheel_guarded")))

        # 默认折叠，点击「调音台微调 ▾」展开
        self.assertTrue(lib.remix_panel.isHidden())
        lib.remix_toggle_btn.click()
        self.app.processEvents()
        self.assertFalse(lib.remix_panel.isHidden())
        self.assertEqual(lib.vocal_gain_slider.value(), 10)
        self.assertEqual(lib.inst_gain_slider.value(), -10)
        self.assertEqual(lib.reverb_wet_slider.value(), 15)

        # 恢复默认：0.0 / 0.0 / 12%
        lib.remix_reset_btn.click()
        self.assertEqual(lib.vocal_gain_slider.value(), 0)
        self.assertEqual(lib.inst_gain_slider.value(), 0)
        self.assertEqual(lib.reverb_wet_slider.value(), 12)

        # 应用混音透传准确参数给 cover_manager.remix_track
        lib.vocal_gain_slider.setValue(25)   # +2.5 dB
        lib.inst_gain_slider.setValue(-15)   # -1.5 dB
        lib.reverb_wet_slider.setValue(20)   # 20% -> 0.20
        with patch.object(mgr, "remix_track", return_value=(True, "")) as mock_rm:
            lib.remix_apply_btn.click()
            mock_rm.assert_called_once_with(
                "tr_v2",
                vocal_gain_db=2.5,
                inst_gain_db=-1.5,
                reverb_wet=0.2,
            )

        # 推荐移调角标可见且点击一键重练带出 recommended_pitch=12
        self.assertFalse(lib.recommend_bar.isHidden())
        retrain_emitted = []
        lib.retrain_requested.connect(retrain_emitted.append)
        lib.recommend_retrain_btn.click()
        self.assertEqual(len(retrain_emitted), 1)
        self.assertEqual(retrain_emitted[0].pitch_shift, 12)

        # 回归：练歌完成后顶部进度/取消横幅自动收起不残留
        lib.on_job_status_changed("j_done", 80, "混音中…")
        self.assertFalse(lib.job_banner.isHidden())
        lib.on_job_finished(mgr.store.get_track("tr_v2"))
        self.assertTrue(lib.job_banner.isHidden())
        self.assertIn("已收入歌单", lib.status_label.text())

    def test_mini_player_cover_job_cancel_preserves_non_job_geometry(self):
        pet = QWidget()
        pet.setGeometry(260, 300, 260, 274)
        pet.show()
        self.addCleanup(pet.deleteLater)
        mp = MiniPlayer(pet)
        self.addCleanup(mp.hide)
        mp.present()
        self.app.processEvents()

        # 1. 默认非翻唱任务态：严格维持 89px 高度且进度取消条完全隐藏
        self.assertEqual(mp.height(), 89)
        self.assertFalse(mp._cover_job_bar.isVisible())
        self.assertFalse(mp.cover_job_cancel_btn.isVisible())

        # 2. 绑定 SingCoverManager 后，活动练歌任务显现进度条与一键取消按钮
        mgr = SingCoverManager(data_dir=self.tmp_root / "mp_data", enabled=True)
        self.addCleanup(mgr.close)
        mp.set_sing_cover_enabled(True)
        mp.bind_cover_manager(mgr)

        mgr.status_changed.emit("job_mp_1", 55, "初音音色转换中…")
        self.app.processEvents()
        self.assertTrue(mp._cover_job_bar.isVisible())
        self.assertTrue(mp.cover_job_cancel_btn.isVisible())
        self.assertEqual(mp.height(), 89 + MiniPlayer._JOB_BAR_EXTRA_HEIGHT)

        # 切换居家睡衣主题同样正常渲染无崩溃
        mp.set_theme("pajama")
        self.assertFalse(mp.grab().isNull())

        # 点击一键取消触发信号并调用 manager.cancel_active_job()
        cancel_signals = []
        mp.cancel_cover_job_requested.connect(lambda: cancel_signals.append(True))
        with patch.object(mgr, "cancel_active_job", return_value=(True, "正在取消…")) as mock_cancel:
            mp.cover_job_cancel_btn.click()
            mock_cancel.assert_called_once()
        self.assertEqual(len(cancel_signals), 1)

        # 收到 job_cancelled 后立即收起并严格恢复 89px 高度
        mgr.job_cancelled.emit("已取消练歌")
        self.app.processEvents()
        self.assertFalse(mp._cover_job_bar.isVisible())
        self.assertEqual(mp.height(), 89)

    def test_capture_submit_auto_pauses_external_player_and_staggers_voice(self):
        """回归：边听边学点击「录好了，开始练歌」时自动暂停正在播放的外部播放器，并错峰 220ms 播报提示语音防盖音。"""
        from types import SimpleNamespace
        from music_coordinator import MusicCoordinator

        class _FakeMonitor:
            playback_changed = SimpleNamespace(connect=lambda *_a, **_kw: None)
            track_changed = SimpleNamespace(connect=lambda *_a, **_kw: None)

            def __init__(self, _parent=None):
                self.state = "playing"
                self.track = SimpleNamespace(title="测试曲", source_app="QQMusic")

            def set_music_source(self, _m):
                pass

            def stop(self):
                pass

        class _FakeControls:
            def __init__(self, _parent=None):
                self.requests = []

            def request(self, action):
                self.requests.append(action)
                return True

            def set_music_source(self, _m):
                pass

            def close(self):
                pass

        class _FakePlaylist:
            finished = SimpleNamespace(connect=lambda *_a, **_kw: None)

            def __init__(self, _parent=None):
                pass

            def close(self):
                pass

        voice_calls = []
        status_texts = []
        ctrl = SimpleNamespace(
            closing=False,
            store=SimpleNamespace(
                root=self.tmp_root / "mc_pause_data",
                settings={"music_source": "all", "sing_local_enabled": True, "sing_local_url": DEFAULT_LOCAL_SING_URL},
            ),
            panel=SimpleNamespace(status=SimpleNamespace(setText=status_texts.append)),
            play_voice_event=lambda cat, **kw: voice_calls.append((cat, kw)),
        )
        mc = MusicCoordinator(
            ctrl,
            monitor_cls=_FakeMonitor,
            controls_cls=_FakeControls,
            playlist_cls=_FakePlaylist,
        )
        self.addCleanup(mc.shutdown)
        mgr = mc.ensure_cover_manager()
        wav_path = _write_pcm16_wav(self.tmp_root / "cap_pause.wav", [1500] * 1600)

        # 1) 边听边学录完提交（from_capture=True）且外部正在放歌 -> 立即 pause 外部播放器，并错峰播报不撞车
        with patch.object(mgr, "submit_cover_async", return_value=(True, "")):
            mc._submit_cover_payload({
                "audio_path": str(wav_path),
                "title": "测试曲",
                "pitch_shift": "auto",
                "from_capture": True,
            })
        self.assertEqual(mc.controls.requests, ["pause"])
        self.assertEqual(voice_calls, [])  # 刚发完 pause，等待 220ms 错峰
        QTest.qWait(300)
        self.assertEqual(len(voice_calls), 1)
        self.assertEqual(voice_calls[0][0], "sing_cover_start")

        # 2) 本地文件导入（from_capture=False）-> 不意外暂停播放器，立即播报
        mc.controls.requests.clear()
        voice_calls.clear()
        with patch.object(mgr, "submit_cover_async", return_value=(True, "")):
            mc._submit_cover_payload({
                "audio_path": str(wav_path),
                "title": "导入曲",
                "pitch_shift": 0,
                "from_capture": False,
            })
        self.assertEqual(mc.controls.requests, [])
        self.assertEqual(len(voice_calls), 1)
        self.assertEqual(voice_calls[0][0], "sing_cover_start")

    def test_context_menu_cover_library_shortcut_respects_sing_enabled_flag(self):
        """回归：未开启本机翻唱时右键菜单零露出（严格 12 项），开启后一级菜单直出「Miku 翻唱歌单…」随时可点开。"""
        import main
        from types import SimpleNamespace

        args = SimpleNamespace(data_dir=self.tmp_root / "menu_cov_data", offline=True, smoke_test=True, show_panel=False)
        with patch.object(main.native, "IS_WINDOWS", False):
            c = main.Controller(self.app, args)
            try:
                c.tick_timer.stop()
                c.pet.timer.stop()

                # 1) 默认关闭：一级菜单严格 10 非分隔项（花笺/周记/图鉴/日程归入花间时光），不含翻唱歌单/学唱入口
                non_sep_off = [a for a in c.menu.actions() if not a.isSeparator()]
                self.assertEqual(len(non_sep_off), 10)
                self.assertNotIn(c.cover_library_action, c.menu.actions())
                self.assertNotIn(c.cover_learn_action, c.mode_menu.actions())

                # 2) 开启本机翻唱后刷新菜单：一级菜单直出「Miku 翻唱歌单」，陪伴模式出现「边听边学新歌」
                c.store.settings["sing_local_enabled"] = True
                c.shell.sync_sing_cover_menu_visibility()
                self.assertIn(c.cover_library_action, c.menu.actions())
                self.assertEqual(c.cover_library_action.text(), "Miku 翻唱歌单")
                self.assertIn(c.cover_learn_action, c.mode_menu.actions())

                with patch.object(c.music, "open_cover_library_dialog") as mock_lib, \
                        patch.object(c.music, "open_learn_cover_dialog") as mock_learn:
                    c.cover_library_action.trigger()
                    c.cover_learn_action.trigger()
                    mock_lib.assert_called_once()
                    mock_learn.assert_called_once()

                # 3) 再次关闭：自动干净移回，恢复 12 项零露出
                c.store.settings["sing_local_enabled"] = False
                c.shell.sync_sing_cover_menu_visibility()
                self.assertNotIn(c.cover_library_action, c.menu.actions())
                self.assertNotIn(c.cover_learn_action, c.mode_menu.actions())
            finally:
                from PySide6.QtCore import QEvent
                c.shutdown()
                self.app.removeNativeEventFilter(c.hotkey)
                for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
                    if widget is not None:
                        widget.hide()
                        widget.deleteLater()
                c.deleteLater()
                self.app.processEvents()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_local_cover_finished_exits_sing_mode_without_starting_builtin_hum(self):
        """回归：本地翻唱自然播完后优雅退回 normal 模式，绝不留在唱歌态误触发 spring-hum 哼唱。"""
        from types import SimpleNamespace
        from music_coordinator import MusicCoordinator

        class _FakeMonitor:
            playback_changed = SimpleNamespace(connect=lambda *_a, **_kw: None)
            track_changed = SimpleNamespace(connect=lambda *_a, **_kw: None)

            def __init__(self, _parent=None):
                self.state = "paused"
                self.track = SimpleNamespace(title="", source_app="")

            def set_music_source(self, _m):
                pass

            def stop(self):
                pass

        class _FakeControls:
            def __init__(self, _parent=None):
                pass

            def set_music_source(self, _m):
                pass

            def close(self):
                pass

        class _FakePlaylist:
            finished = SimpleNamespace(connect=lambda *_a, **_kw: None)

            def __init__(self, _parent=None):
                pass

            def close(self):
                pass

        hum_stops = []
        mode_changes = []
        status_texts = []
        ctrl = SimpleNamespace(
            closing=False,
            active_mode="sing",
            store=SimpleNamespace(
                root=self.tmp_root / "mc_fin_data",
                settings={"music_source": "all", "sing_local_enabled": True, "sing_local_url": DEFAULT_LOCAL_SING_URL},
            ),
            scene_manager=SimpleNamespace(stop_singing_audio=lambda: hum_stops.append(True)),
            panel=SimpleNamespace(status=SimpleNamespace(setText=status_texts.append)),
            select_companion_mode=lambda m: (mode_changes.append(m), setattr(ctrl, "active_mode", m)),
        )
        mc = MusicCoordinator(
            ctrl,
            monitor_cls=_FakeMonitor,
            controls_cls=_FakeControls,
            playlist_cls=_FakePlaylist,
        )
        self.addCleanup(mc.shutdown)
        mc._cover_play_gen = 7
        mc._cover_playing = True
        mc._cover_track = SimpleNamespace(id="c7", title="千本樱")

        mc._on_local_cover_finished(7)
        self.assertFalse(mc.is_local_cover_active())
        self.assertEqual(hum_stops, [True])
        self.assertEqual(mode_changes, ["normal"])
        self.assertEqual(ctrl.active_mode, "normal")
        self.assertTrue(any("千本樱" in t for t in status_texts))


if __name__ == "__main__":
    unittest.main()

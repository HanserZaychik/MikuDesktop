"""MikuDesktop v3.1 Wave 3C 全面回归测试（全 Mock、零 GPU/零网络依赖）：
1. settings_store 昼夜光影与本机翻唱默认配置、归一化及零重型导入；
2. sing_cover_capture 静音裁切、全静音拦截、加密音频拦截、非 Windows 优雅降级与取消删盘；
3. sing_cover_store 增删改查、收藏置顶、原子写盘、托管路径安全删除与聊天点唱模糊匹配；
4. sing_cover_engine 回环绕代理、非回环 SSRF 拦截、HTTP 协议、异步轮询自动入库与气泡回调；
5. MusicCoordinator 惰性加载、本地翻唱播放 30fps 口型包络与 BeatAnalyzer 鼓点脉冲采样；
6. chat_actions / chat_delivery 具体歌名点唱提取、本地翻唱优先播放与无缝回落；
7. 设置页 daylight_lighting & sing_local_* 保存/回滚、MiniPlayer 默认 0 露出、450x580 零水平溢出 & 490x690 Tab 2 零垂直溢出；
8. LearnCoverDialog / CoverLibraryDialog UI 交互与加密文件拖入拦截。
"""
from __future__ import annotations

from array import array
from datetime import datetime
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chat_actions
import settings_store
import sing_cover_capture as cap_mod
from sing_cover_capture import (
    ENCRYPTED_AUDIO_MESSAGE,
    WasapiLoopbackRecorder,
    is_supported_plain_audio,
    trim_wav_silence,
)
from sing_cover_store import CoverTrack, SingCoverStore

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QScrollArea
    import main
    from mini_player import MiniPlayer
    import sing_cover_engine as eng_mod
    from sing_cover_engine import (
        DEFAULT_LOCAL_SING_URL,
        SingCoverManager,
        _resolve_local_sing_launch,
        check_local_sing_health,
        delete_remote_cover,
        fetch_remote_library,
        normalize_local_sing_url,
        poll_cover_job,
        submit_cover_job,
        try_shutdown_loopback_sing,
    )
    from sing_cover_ui import CoverLibraryDialog, LearnCoverDialog
    from qq_player_fixture import install_qq_fixtures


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


def _make_kick_and_vocal_wav(path: Path, *, duration_sec: float = 2.0, sample_rate: int = 16000) -> Path:
    """合成带清晰 80Hz 底鼓脉冲（每 0.45s 一拍）与人声中频段的测试 WAV。"""
    n = int(duration_sec * sample_rate)
    samples: list[int] = []
    for i in range(n):
        t = i / float(sample_rate)
        beat_phase = t % 0.45
        kick = math.exp(-beat_phase / 0.045) * math.sin(2.0 * math.pi * 75.0 * t) * 0.72
        # 中频模拟人声交替发声与换气停顿
        vocal_gate = 1.0 if ((t % 0.6) < 0.42) else 0.0
        vocal = vocal_gate * math.sin(2.0 * math.pi * 440.0 * t) * 0.30
        val = max(-0.98, min(0.98, kick + vocal))
        samples.append(int(val * 32767))
    return _write_pcm16_wav(path, samples, sample_rate=sample_rate, channels=1)


class _FakeHttpResponse:
    def __init__(self, payload: dict | list | str, status: int = 200):
        self.status = status
        if isinstance(payload, (dict, list)):
            self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        else:
            self._data = str(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class SingCoverCaptureAndStoreTests(unittest.TestCase):
    """零 Qt 依赖测试：配置规范、静音裁切、加密格式拦截、翻唱歌单持久化与聊天点唱提取。"""

    def test_settings_store_defaults_and_normalization_no_heavy_imports(self):
        self.assertIs(settings_store.DEFAULTS["daylight_lighting"], True)
        self.assertIs(settings_store.DEFAULTS["sing_local_enabled"], False)
        self.assertEqual(settings_store.DEFAULTS["sing_local_url"], "http://127.0.0.1:9882")
        self.assertEqual(settings_store.DEFAULTS["sing_local_service_dir"], "")

        with tempfile.TemporaryDirectory(prefix="miku-w3c-cfg-", dir=Path(__file__).parent) as tmp:
            store = settings_store.Store(tmp)
            self.assertTrue(store.settings["daylight_lighting"])
            self.assertFalse(store.settings["sing_local_enabled"])
            # 非法类型自动归回安全默认
            store.update({
                "daylight_lighting": "yes",
                "sing_local_enabled": 1,
                "sing_local_url": "   ",
                "sing_local_service_dir": "  " + ("a" * 1500),
            })
            self.assertIs(store.settings["daylight_lighting"], True)
            self.assertIs(store.settings["sing_local_enabled"], False)
            self.assertEqual(store.settings["sing_local_url"], "http://127.0.0.1:9882")
            self.assertEqual(len(store.settings["sing_local_service_dir"]), 1024)

    def test_plain_audio_whitelist_and_encrypted_format_rejection(self):
        for good in ("song.wav", "a.MP3", "b.m4a", "c.flac", "d.ogg", r"D:\音乐\晴天.FlAc"):
            ok, msg = is_supported_plain_audio(good)
            self.assertTrue(ok, msg=f"普通音频应放行: {good}")
            self.assertEqual(msg, "")

        for encrypted in (
            "track.qmc0",
            "track.qmc3",
            "track.qmcflac",
            "track.QMCFLAC",
            "track.mgg",
            "track.mgg1",
            "track.mflac",
            "track.mflac0",
            "track.ncm",
            "track.kgm",
        ):
            ok, msg = is_supported_plain_audio(encrypted)
            self.assertFalse(ok, msg=f"加密音频必须严格拒绝: {encrypted}")
            self.assertEqual(msg, ENCRYPTED_AUDIO_MESSAGE)

        for bad in ("", "notes.txt", "script.exe", None):
            ok, msg = is_supported_plain_audio(bad)
            self.assertFalse(ok)
            self.assertTrue(msg)

    def test_trim_wav_silence_trims_head_tail_and_rejects_full_silence(self):
        with tempfile.TemporaryDirectory(prefix="miku-w3c-trim-", dir=Path(__file__).parent) as tmp:
            root = Path(tmp)
            sr = 8000
            # 1.2s 头静音 + 1.0s 440Hz 正弦波 + 1.4s 尾静音 = 3.6s
            head = [0] * int(1.2 * sr)
            body = [int(14000 * math.sin(2.0 * math.pi * 440.0 * i / sr)) for i in range(int(1.0 * sr))]
            tail = [0] * int(1.4 * sr)
            src = _write_pcm16_wav(root / "raw.wav", head + body + tail, sample_rate=sr)
            dst = root / "trimmed.wav"

            ok, dur, err = trim_wav_silence(src, dst, threshold_rms=0.008, pad_sec=0.25)
            self.assertTrue(ok, msg=err)
            self.assertEqual(err, "")
            # 1.0s 有效音 + 0.25s 头缓冲 + 0.25s 尾缓冲 ≈ 1.5s
            self.assertGreaterEqual(dur, 1.40)
            self.assertLessEqual(dur, 1.62)
            self.assertTrue(dst.is_file())

            # 原地裁切（src == dst）同样安全不损坏
            ok2, dur2, err2 = trim_wav_silence(src, src, threshold_rms=0.008, pad_sec=0.25)
            self.assertTrue(ok2, msg=err2)
            self.assertAlmostEqual(dur2, dur, delta=0.05)

            # 全静音文件必须安全拦截并返回可读提示
            silent_wav = _write_pcm16_wav(root / "silent.wav", [0] * (sr * 2), sample_rate=sr)
            ok_s, dur_s, err_s = trim_wav_silence(silent_wav, root / "silent_out.wav")
            self.assertFalse(ok_s)
            self.assertEqual(dur_s, 0.0)
            self.assertIn("静音", err_s)

    def test_recorder_graceful_degrade_and_cancel_deletes_temp_file(self):
        with tempfile.TemporaryDirectory(prefix="miku-w3c-rec-", dir=Path(__file__).parent) as tmp:
            rec = WasapiLoopbackRecorder(capture_dir=Path(tmp) / "sing_capture_tmp")
            with patch.object(cap_mod.os, "name", "posix"):
                ok, err = rec.start()
                self.assertFalse(ok)
                self.assertIn("WASAPI", err)

            # 模拟已有临时文件时 cancel() 必须彻底删除
            fake_tmp = Path(tmp) / "sing_capture_tmp" / "leaked.wav"
            _write_pcm16_wav(fake_tmp, [0] * 100)
            rec._output_path = fake_tmp
            rec.cancel()
            self.assertFalse(fake_tmp.exists())

    def test_cover_store_crud_favorites_atomic_write_and_fuzzy_query(self):
        with tempfile.TemporaryDirectory(prefix="miku-w3c-store-", dir=Path(__file__).parent) as tmp:
            data_dir = Path(tmp) / "data"
            ext_dir = Path(tmp) / "external_music"
            ext_dir.mkdir(parents=True)
            ext_source = _write_pcm16_wav(ext_dir / "user_original.wav", [1000] * 400)

            store = SingCoverStore(data_dir)
            self.assertEqual(store.list_tracks(), [])
            # 未写入前不提前创建目录
            self.assertFalse(store.meta_path.exists())

            cov1 = _write_pcm16_wav(store.root / "c1.wav", [2000] * 400)
            cov2 = _write_pcm16_wav(store.root / "c2.wav", [2000] * 400)
            t1 = store.add_track(
                title="星辰大海",
                artist="黄霄雲",
                audio_path=cov1,
                source_path=ext_source,
                pitch_shift=15,  # 超范围应被钳制到 +12
                duration_sec=195.5,
                created_at="2026-12-01T10:00:00",
            )
            t2 = store.add_track(
                title="千本樱",
                artist="黒うさP",
                audio_path=cov2,
                pitch_shift=0,
                duration_sec=244.0,
                created_at="2026-12-02T10:00:00",
            )
            self.assertEqual(t1.pitch_shift, 12)
            # 原子写盘不残留 .tmp 文件
            self.assertEqual(list(store.root.glob("*.tmp")), [])

            # 默认最新在前，收藏 t1 后 t1 置顶
            self.assertEqual([t.id for t in store.list_tracks()], [t2.id, t1.id])
            store.toggle_favorite(t1.id)
            self.assertEqual([t.id for t in store.list_tracks(favorites_first=True)], [t1.id, t2.id])

            # 重命名与播放计数持久化
            renamed = store.rename_track(t2.id, "千本樱（初音版）")
            self.assertEqual(renamed.title, "千本樱（初音版）")
            store.record_play(t1.id)
            store2 = SingCoverStore(data_dir)
            self.assertEqual(store2.get_track(t1.id).play_count, 1)
            self.assertEqual(store2.get_track(t2.id).title, "千本樱（初音版）")

            # 模糊匹配（忽略《》书名号、空白、大小写、部分匹配）
            self.assertEqual(store2.find_by_query("《星辰大海》").id, t1.id)
            self.assertEqual(store2.find_by_query("  星辰  ").id, t1.id)
            self.assertEqual(store2.find_by_query("千本樱").id, t2.id)
            self.assertIsNone(store2.find_by_query("完全不存在的曲子XYZ"))

            # 删除曲目：清理 sing_covers 下的成品文件，但绝不删除用户外部目录的原文件！
            self.assertTrue(store2.delete_track(t1.id, delete_files=True))
            self.assertFalse(cov1.exists())
            self.assertTrue(ext_source.exists(), "严禁删除用户外部音乐目录里的原文件")

    def test_chat_actions_song_query_extraction_and_validation_compat(self):
        # 具体歌名提取
        self.assertEqual(chat_actions.extract_sing_song_query("唱那首《星辰》"), "星辰")
        self.assertEqual(chat_actions.extract_sing_song_query("唱一下起风了"), "起风了")
        self.assertEqual(chat_actions.extract_sing_song_query("帮我唱千本樱"), "千本樱")
        self.assertEqual(chat_actions.extract_sing_song_query("给我唱一首《世界第一公主殿下》吧"), "世界第一公主殿下")
        self.assertEqual(chat_actions.extract_sing_song_query("帮我唱《Lemon》给我听"), "Lemon")

        # 否定语境与泛指绝不误提取
        for non_song in (
            "不想听你唱《星辰》",
            "别唱千本樱",
            "不要唱起风了",
            "昨天听你唱过《星辰》",
            "有点想听你唱歌呀",
            "给我唱一首歌吧",
            "帮我唱首歌",
            "切换唱歌模式",
            "你唱的真好听",
        ):
            self.assertEqual(chat_actions.extract_sing_song_query(non_song), "", msg=f"不应误提歌名: {non_song}")

        # detect_fallback_action：泛指保持精确 {"type": "sing_mode"}，具体歌名附带 song_query
        self.assertEqual(chat_actions.detect_fallback_action("有点想听你唱歌呀"), {"type": "sing_mode"})
        self.assertEqual(
            chat_actions.detect_fallback_action("唱那首《星辰》"),
            {"type": "sing_mode", "song_query": "星辰"},
        )
        # validate_action_proposal 100% 兼容旧格式与新可选 song_query
        self.assertEqual(chat_actions.validate_action_proposal({"type": "sing_mode"}), {"type": "sing_mode"})
        self.assertEqual(chat_actions.validate_action_proposal({"type": "sing_mode", "song_query": ""}), {"type": "sing_mode"})
        self.assertEqual(
            chat_actions.validate_action_proposal({"type": "sing_mode", "song_query": "《星辰》"}),
            {"type": "sing_mode", "song_query": "星辰"},
        )


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class SingCoverEngineUiAndIntegrationTests(unittest.TestCase):
    """Qt 全链路集成测试（全 Mock，无 GPU/网络依赖）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-w3c-qt-", dir=Path(__file__).parent)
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
        # 隔离真实声卡输出，避免本机测试外放音频并保证确定性时间步进采样
        fake_player = SimpleNamespace(
            begin_stream=lambda volume=100: 1,
            enqueue_pcm=lambda *_a, **_kw: None,
            stop=lambda: None,
            close=lambda: None,
            set_volume=lambda _v: None,
            is_playing=lambda: False,
            playback_position_seconds=lambda: None,
            current_mouth_level=lambda: None,
        )
        self.c.music._cover_player = fake_player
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

    def test_engine_loopback_proxy_bypass_ssrf_block_and_http_protocol(self):
        # 1. 非回环 SSRF 全面拦截，绝不调用任何网络 IO
        with patch.object(eng_mod, "_urlopen_local_aware") as mock_open:
            for bad_url in ("http://example.com:9882", "http://192.168.1.9:9882", "https://8.8.8.8/api"):
                ok_h, msg_h, _ = check_local_sing_health(bad_url)
                self.assertFalse(ok_h)
                self.assertIn("回环", msg_h)
                ok_s, _, _ = submit_cover_job(bad_url, Path(self.temp) / "x.wav")
                self.assertFalse(ok_s)
                ok_p, _, _ = poll_cover_job(bad_url, "job-1")
                self.assertFalse(ok_p)
                ok_l, _, _ = fetch_remote_library(bad_url)
                self.assertFalse(ok_l)
                ok_d, _ = delete_remote_cover(bad_url, "cov-1")
                self.assertFalse(ok_d)
                self.assertFalse(try_shutdown_loopback_sing(bad_url))
            mock_open.assert_not_called()

        # 2. 回环 URL 自动通过 ProxyHandler({}) 绕过系统代理
        import voice_tts_http
        with patch.object(voice_tts_http.urllib.request, "build_opener") as mock_opener:
            opener_inst = Mock()
            opener_inst.open.return_value = _FakeHttpResponse({"ok": True, "gpu": "RTX 4070", "model": "so-vits-miku"})
            mock_opener.return_value = opener_inst
            ok, summary, data = check_local_sing_health("127.0.0.1:9882")
            self.assertTrue(ok, msg=summary)
            self.assertIn("RTX 4070", summary)
            self.assertIn("so-vits-miku", summary)
            mock_opener.assert_called_once()
            proxy_handler = mock_opener.call_args.args[0]
            self.assertEqual(proxy_handler.proxies, {})

        # 3. POST /jobs/cover（携带 pitch_shift）与拒绝加密文件
        src_wav = _write_pcm16_wav(Path(self.temp) / "input.wav", [1200] * 1600)
        captured_reqs = []

        def fake_urlopen(req, *, timeout=None):
            captured_reqs.append(req)
            if req.full_url.endswith("/jobs/cover"):
                return _FakeHttpResponse({"ok": True, "job_id": "job-42", "status": "queued"})
            if req.full_url.endswith("/library"):
                return _FakeHttpResponse({"tracks": [{"id": "c1", "title": "测试"}]})
            return _FakeHttpResponse({"ok": True})

        with patch.object(eng_mod, "_urlopen_local_aware", side_effect=fake_urlopen):
            ok_enc, msg_enc, _ = submit_cover_job(DEFAULT_LOCAL_SING_URL, Path(self.temp) / "bad.qmcflac")
            self.assertFalse(ok_enc)
            self.assertEqual(msg_enc, ENCRYPTED_AUDIO_MESSAGE)

            ok_sub, err_sub, resp_sub = submit_cover_job(
                DEFAULT_LOCAL_SING_URL,
                src_wav,
                title="星辰",
                artist="歌手",
                pitch_shift=12,
                output_dir=Path(self.temp) / "out",
            )
            self.assertTrue(ok_sub, msg=err_sub)
            self.assertEqual(resp_sub["job_id"], "job-42")
            posted = json.loads(captured_reqs[-1].data.decode("utf-8"))
            self.assertEqual(posted["pitch_shift"], 12)
            self.assertEqual(posted["title"], "星辰")
            self.assertEqual(posted["artist"], "歌手")

            ok_lib, _, items = fetch_remote_library(DEFAULT_LOCAL_SING_URL)
            self.assertTrue(ok_lib)
            self.assertEqual(len(items), 1)
            ok_del, _ = delete_remote_cover(DEFAULT_LOCAL_SING_URL, "c1")
            self.assertTrue(ok_del)
            self.assertTrue(try_shutdown_loopback_sing(DEFAULT_LOCAL_SING_URL))

        # 4. data/local_sing_dir.txt 兜底路径解析
        svc_dir = Path(self.temp) / "my_local_sing"
        svc_dir.mkdir(parents=True)
        (svc_dir / "local_sing_server.py").write_text("# mock server\n", encoding="utf-8")
        hint_dir = Path(self.temp) / "hint_data"
        hint_dir.mkdir(parents=True)
        (hint_dir / "local_sing_dir.txt").write_text(str(svc_dir), encoding="utf-8")
        resolved = _resolve_local_sing_launch("", app_dir=Path(self.temp), data_dir=hint_dir)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved[2], svc_dir.resolve())

    def test_engine_async_polling_pipeline_auto_stores_and_announces_bubble(self):
        c = self.c
        c.store.settings["sing_local_enabled"] = True
        c.music.sync_sing_cover_settings()
        mgr = c.music.cover_manager
        self.assertIsNotNone(mgr)
        mgr.poll_interval_ms = 20

        cap_src = _write_pcm16_wav(mgr.capture_dir / "rec_tmp.wav", [4000] * 1600)
        done_wav = _make_kick_and_vocal_wav(mgr.store.root / "star_cover.wav", duration_sec=1.2)

        poll_states = iter([
            {"job_id": "j-99", "status": "separating", "progress": 30, "stage_label": "人声分离中…"},
            {"job_id": "j-99", "status": "converting", "progress": 65, "stage_label": "初音音色转换中…"},
            {"job_id": "j-99", "status": "mixing", "progress": 90, "stage_label": "伴奏混音中…"},
            {
                "job_id": "j-99",
                "status": "done",
                "progress": 100,
                "stage_label": "练会啦♪",
                "output_path": str(done_wav),
                "duration_sec": 1.2,
            },
        ])
        statuses: list[tuple[str, int, str]] = []
        finished_tracks: list[CoverTrack] = []
        bubbles: list[str] = []

        mgr.status_changed.connect(lambda jid, pct, lbl: statuses.append((jid, pct, lbl)))
        mgr.job_finished.connect(finished_tracks.append)

        with patch.object(mgr, "ensure_local_service_ready", return_value=(True, "ok")), \
                patch.object(eng_mod, "submit_cover_job", return_value=(True, "", {"job_id": "j-99", "status": "queued"})), \
                patch.object(eng_mod, "poll_cover_job", side_effect=lambda *_a, **_kw: (True, "", next(poll_states))), \
                patch.object(c.music, "_show_egg_bubble", side_effect=lambda txt: bubbles.append(txt) or True):
            ok, err = mgr.submit_cover_async(
                cap_src,
                title="星辰",
                artist="Miku",
                pitch_shift=12,
                from_capture=True,
            )
            self.assertTrue(ok, msg=err)
            deadline = time.monotonic() + 4.0
            while not finished_tracks and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(15)

        self.assertEqual(len(finished_tracks), 1)
        track = finished_tracks[0]
        self.assertEqual(track.title, "星辰")
        self.assertEqual(track.pitch_shift, 12)
        self.assertEqual(len(mgr.store.list_tracks()), 1)
        # 临时录音文件已转存至 sources 目录，临时目录保持干净
        self.assertFalse(cap_src.exists())
        self.assertTrue(track.source_exists())
        # 气泡温柔播报
        self.assertEqual(len(bubbles), 1)
        self.assertIn("星辰", bubbles[0])
        self.assertIn("练会啦", bubbles[0])
        # 状态进度流转完整
        progresses = [pct for _, pct, _ in statuses]
        self.assertIn(30, progresses)
        self.assertIn(65, progresses)
        self.assertIn(90, progresses)
        self.assertEqual(progresses[-1], 100)

    def test_default_disabled_zero_exposure_and_enabled_mini_player_buttons(self):
        c = self.c
        # 默认配置：sing_local_enabled=False，cover_manager 严格未初始化（零开销）
        self.assertFalse(c.store.settings["sing_local_enabled"])
        self.assertIsNone(c.music.cover_manager)
        mp = c.mini_player
        mp.present()
        self.app.processEvents()
        self.assertFalse(mp.learn_btn.isVisible())
        self.assertFalse(mp.library_btn.isVisible())

        # 开启后两个快捷图标清晰露出且发出对应信号
        c.store.settings["sing_local_enabled"] = True
        c.music.sync_sing_cover_settings()
        self.app.processEvents()
        self.assertTrue(mp.learn_btn.isVisible())
        self.assertTrue(mp.library_btn.isVisible())
        self.assertIsNotNone(c.music.cover_manager)

        # 再次关闭立刻隐藏回 0 露出
        c.store.settings["sing_local_enabled"] = False
        c.music.sync_sing_cover_settings()
        self.app.processEvents()
        self.assertFalse(mp.learn_btn.isVisible())
        self.assertFalse(mp.library_btn.isVisible())

    def test_music_coordinator_local_cover_playback_audio_sample_and_mouth_envelope(self):
        c = self.c
        c.store.settings["sing_local_enabled"] = True
        c.music.sync_sing_cover_settings()
        mgr = c.music.cover_manager

        wav_path = _make_kick_and_vocal_wav(mgr.store.root / "beat_demo.wav", duration_sec=2.0, sample_rate=16000)
        track = mgr.store.add_track(
            title="千本樱",
            artist="Miku",
            audio_path=wav_path,
            duration_sec=2.0,
        )

        with patch.object(c.pet, "prepare_activity"):
            started = c.music.play_local_cover(track)
        self.assertTrue(started)
        self.assertTrue(c.music.is_local_cover_playing())
        self.assertEqual(c.active_mode, "sing")

        # 采样整段 2.0s 内的 30fps 口型包络与 BeatAnalyzer 鼓点脉冲
        t0 = c.music._cover_started_at
        levels = []
        pulses = []
        mouths = []
        for step in range(45):
            ts = t0 + step * 0.04
            lvl, pulse = c.music.local_cover_audio_sample(ts)
            if lvl is not None:
                levels.append(lvl)
            pulses.append(pulse)
            mouths.append(c.music.local_cover_mouth_level(ts))

        self.assertTrue(levels, "本地翻唱播放期间应持续输出有效 sound_level")
        self.assertGreater(max(levels), 0.25)
        self.assertGreater(max(pulses), 0.15, "BeatAnalyzer 应对底鼓脉冲产出明显 beat_pulse")
        self.assertGreater(max(mouths), 0.25, "应产出 30fps 真声波口型包络")

        # 迷你播放器已进入本地翻唱展示态
        self.assertEqual(c.mini_player._local_cover_title, "千本樱")
        self.assertEqual(c.mini_player.source_badge.text(), "初音翻唱")

        # 停止后立即归零/None
        c.music.stop_local_cover()
        self.assertFalse(c.music.is_local_cover_playing())
        self.assertEqual(c.music.local_cover_audio_sample(), (None, 0.0))
        self.assertEqual(c.music.local_cover_mouth_level(), 0.0)
        self.assertIsNone(c.mini_player._local_cover_title)

    def test_chat_delivery_prefers_local_cover_by_query_and_falls_back_cleanly(self):
        c = self.c
        c.store.settings["sing_local_enabled"] = True
        c.music.sync_sing_cover_settings()
        mgr = c.music.cover_manager
        wav_path = _make_kick_and_vocal_wav(mgr.store.root / "star_song.wav", duration_sec=1.5)
        mgr.store.add_track(title="星辰", artist="Miku", audio_path=wav_path, duration_sec=1.5)

        # 1) 命中歌单：优先播放本地翻唱，不触发默认 trigger_chat_sing_mode
        with patch.object(c.pet, "prepare_activity"), \
                patch.object(c, "trigger_chat_sing_mode") as fallback_sing:
            c.reply({
                "kind": "chat",
                "id": 201,
                "ok": True,
                "text": "好呀，这就唱《星辰》给你听♪",
                "parts": [{"type": "text", "text": "好呀，这就唱《星辰》给你听♪"}],
                "action_proposal": {"type": "sing_mode", "song_query": "星辰"},
            })
            self.assertTrue(c.music.is_local_cover_playing())
            self.assertEqual(c.music._cover_track.title, "星辰")
            fallback_sing.assert_not_called()

        c.music.stop_local_cover()
        with patch.object(c.pet, "prepare_activity"):
            c.set_mode("normal")

        # 2) 未命中歌单：无缝回落原有 trigger_chat_sing_mode()
        with patch.object(c, "trigger_chat_sing_mode") as fallback_sing:
            c.reply({
                "kind": "chat",
                "id": 202,
                "ok": True,
                "text": "这首我还没学过，先陪你打开音乐听吧♪",
                "parts": [{"type": "text", "text": "这首我还没学过，先陪你打开音乐听吧♪"}],
                "action_proposal": {"type": "sing_mode", "song_query": "未学过的曲目"},
            })
            self.assertFalse(c.music.is_local_cover_playing())
            fallback_sing.assert_called_once()

        # 3) 功能关闭态：即使歌单里有歌也不走本地翻唱，直接回落 trigger_chat_sing_mode()
        c.store.settings["sing_local_enabled"] = False
        c.music.sync_sing_cover_settings()
        with patch.object(c, "trigger_chat_sing_mode") as fallback_sing:
            c.reply({
                "kind": "chat",
                "id": 203,
                "ok": True,
                "text": "一起听歌吧♪",
                "parts": [{"type": "text", "text": "一起听歌吧♪"}],
                "action_proposal": {"type": "sing_mode", "song_query": "星辰"},
            })
            fallback_sing.assert_called_once()

    def test_settings_save_rollback_and_geometry_redlines_450x580_and_490x690(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # 默认态校验：daylight_lighting=True，sing_local_enabled=False 且下方区域折叠隐藏
        self.assertTrue(p.daylight_lighting.isChecked())
        self.assertFalse(p.sing_local_enabled.isChecked())
        self.assertTrue(p.sing_local_box.isHidden())
        self.assertFalse(p.has_unsaved_settings())

        # 修改 daylight_lighting 与 sing_local_* -> 脏检测生效 -> 保存成功并触发 pet.update() 与同步
        p.daylight_lighting.setChecked(False)
        p.sing_local_enabled.setChecked(True)
        self.app.processEvents()
        self.assertFalse(p.sing_local_box.isHidden())
        p.sing_local_url.setText("http://127.0.0.1:9888")
        p.sing_local_service_dir.setText(str(Path(self.temp) / "sing_svc"))
        self.assertTrue(p.has_unsaved_settings())

        with patch.object(c.pet, "update") as pet_update:
            self.assertTrue(p.save(refresh_connection=False))
            pet_update.assert_called()

        self.assertFalse(c.store.settings["daylight_lighting"])
        self.assertTrue(c.store.settings["sing_local_enabled"])
        self.assertEqual(c.store.settings["sing_local_url"], "http://127.0.0.1:9888")
        self.assertTrue(c.mini_player.learn_btn.isVisible() or not c.mini_player.learn_btn.isHidden())

        # 模拟写盘失败 -> 内存与 UI 控件完整回滚
        p.daylight_lighting.setChecked(True)
        p.sing_local_enabled.setChecked(False)
        p.sing_local_url.setText("http://127.0.0.1:9999")
        with patch.object(c, "save_settings_safe", side_effect=OSError("disk full")):
            self.assertFalse(p.save(refresh_connection=False))
        self.assertFalse(c.store.settings["daylight_lighting"])
        self.assertTrue(c.store.settings["sing_local_enabled"])
        self.assertEqual(c.store.settings["sing_local_url"], "http://127.0.0.1:9888")
        self.assertFalse(p.daylight_lighting.isChecked())
        self.assertTrue(p.sing_local_enabled.isChecked())
        self.assertEqual(p.sing_local_url.text(), "http://127.0.0.1:9888")

        # 几何红线 1：450x580 最小窗下全部 5 个设置页签零水平溢出（含 Tab 4 sing_local_enabled 展开态与关闭态）
        for sing_open in (True, False):
            p.sing_local_enabled.setChecked(sing_open)
            p.resize(450, 580)
            for idx in range(p.settings_tabs.count()):
                p.settings_tabs.setCurrentIndex(idx)
                self.app.processEvents()
                scroll = p.settings_tabs.widget(idx)
                self.assertIsInstance(scroll, QScrollArea)
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    msg=f"450x580 Tab {idx} (sing_open={sing_open}) 出现水平溢出",
                )

        # 几何红线 2：490x690 下 Tab 2（音乐白噪）严格零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(p.settings_tabs.widget(2).verticalScrollBar().maximum(), 0)

    def test_learn_cover_and_library_dialogs_ui_flows(self):
        mgr = SingCoverManager(data_dir=Path(self.temp) / "ui_data", enabled=True)
        self.addCleanup(mgr.close)

        # 1) LearnCoverDialog：音高快捷档 0 / +12、滚轮守卫、加密文件拖入拦截、普通文件正常提交
        dlg = LearnCoverDialog(capture_dir=mgr.capture_dir, initial_title="当前播放曲")
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        self.assertEqual(dlg.title_edit.text(), "当前播放曲")
        self.assertTrue(bool(dlg.pitch_spin.property("_miku_no_wheel_guarded")))

        dlg.pitch_male_btn.click()
        self.assertEqual(dlg.pitch_spin.value(), 12)
        dlg.pitch_female_btn.click()
        self.assertEqual(dlg.pitch_spin.value(), 0)

        # 拖入加密 .qmcflac -> 温和提示拦截
        enc_path = Path(self.temp) / "secret.qmcflac"
        enc_path.write_bytes(b"encrypted")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(enc_path))])
        drop_ev = QDropEvent(QPointF(20, 20), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        dlg.dropEvent(drop_ev)
        self.assertIn("不支持加密音频文件", dlg.hint_label.text())
        self.assertEqual(dlg.file_path_edit.text(), "")

        # 导入普通无加密 WAV 并提交
        plain_wav = _write_pcm16_wav(Path(self.temp) / "good_song.wav", [3000] * 1600)
        self.assertTrue(dlg.set_audio_file(plain_wav))
        submitted = []
        dlg.cover_submitted.connect(submitted.append)
        dlg.pitch_male_btn.click()
        dlg.submit_btn.click()
        self.assertEqual(len(submitted), 1)
        self.assertEqual(submitted[0]["title"], "当前播放曲")
        self.assertEqual(submitted[0]["pitch_shift"], 12)

        # 2) CoverLibraryDialog：进度条联动、歌单展示、播放信号与无水平滚动条
        cov_wav = _make_kick_and_vocal_wav(mgr.store.root / "lib_song.wav", duration_sec=1.0)
        mgr.store.add_track(title="测试翻唱", artist="Miku", audio_path=cov_wav, pitch_shift=12, duration_sec=65.0)
        lib = CoverLibraryDialog(mgr)
        self.addCleanup(lib.close)
        lib.show()
        self.app.processEvents()
        self.assertEqual(lib.track_list.count(), 1)
        self.assertEqual(lib.track_list.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertIn("+12 半音", lib.track_list.item(0).text())

        mgr.status_changed.emit("job-1", 45, "初音音色转换中…")
        self.app.processEvents()
        self.assertFalse(lib.job_banner.isHidden())
        self.assertEqual(lib.job_progress_bar.value(), 45)

        played = []
        lib.play_requested.connect(played.append)
        lib.play_btn.click()
        self.assertEqual(len(played), 1)
        self.assertEqual(played[0].title, "测试翻唱")


if __name__ == "__main__":
    unittest.main()

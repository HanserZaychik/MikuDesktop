"""R3-Wave 1B 专项回归测试：本机代理绕过、TOCTOU/JobObject/日志轮转/退避/令牌、异步播放、清唱接入、口型同步、日程语音与 SMTC 白名单。"""
from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from agenda import Reminder
from agenda_reminder import ReminderPopup
from chat_delivery import ReplyDelivery
from scene_mode_manager import SceneModeManager
from settings_store import Store
import voice_engine
from voice_engine import (
    VoiceManager,
    _LOCAL_LOG_MAX_BYTES,
    _MAX_CACHE_FILES,
    _WinJobObject,
    _rotate_local_log,
    _try_shutdown_loopback_tts,
    _urlopen_local_aware,
    check_local_tts_health,
    estimate_audio_duration,
    play_controller_voice,
    player_supports_async,
    synthesize_local_tts,
)


def _pump_until(app: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


class _LocalMockTTSServer:
    """真实回环 HTTP 测试服务端，用于验证绕过系统代理与健康检查特征校验。"""

    def __init__(self):
        self.health_payload: dict = {"ok": True, "gpu": "RTX 4070", "gpt_weights": "miku.ckpt"}
        self.shutdown_called = 0
        self.tts_requests: list[dict] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    raw = json.dumps(parent.health_payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                if self.path == "/tts":
                    parent.tts_requests.append(json.loads(body.decode("utf-8")))
                    wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav)))
                    self.end_headers()
                    self.wfile.write(wav)
                    return
                if self.path == "/shutdown":
                    parent.shutdown_called += 1
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format, *args):
                return

        return Handler


class _FakeControllerBase(QObject):
    """脱离 chat_panel/settings_widgets 的轻量真实 QObject 控制器替身，便于高隔离并发与信号测试。"""

    def __init__(self, root: Path, overrides: dict | None = None):
        super().__init__()
        self.store = Store(root)
        if overrides:
            self.store.settings.update(overrides)
        self.args = SimpleNamespace(smoke_test=False, offline=True)
        self.closing = False
        self.paused = False
        self.manual_hidden = False
        self.speech_suppressed = False
        self.fullscreen_suppressed = False
        self.locked_suppressed = False
        self.transition_kind = None
        self.transition_start = 0.0
        self.activity_played = 0.0
        self.activity_started = None
        self.focus_over_sleep = False
        self.focus_notice = ""
        self.focus_notice_in_sleep = False
        self._focus_state = ("idle", False, False)
        self.mode_epoch = 0
        self.discarded_request = 0
        self.player = None
        self.singing_audio = None
        self._last_voice_volume = self.store.settings.get("volume", 65)
        self.voice_until = 0.0
        self._voice_play_token = 0
        self._unsolicited_ok = True
        self.status_texts: list[str] = []
        self.panel = SimpleNamespace(
            status=SimpleNamespace(setText=lambda t: self.status_texts.append(str(t)), text=lambda: self.status_texts[-1] if self.status_texts else ""),
            redraw=lambda: None,
            isVisible=lambda: False,
            tabs=SimpleNamespace(currentIndex=lambda: 0),
        )
        self.tray = SimpleNamespace(showMessage=lambda *a, **kw: None)
        self.pomodoro = SimpleNamespace(phase="idle", paused=False, running=False, waiting=False, stop=lambda: None)
        self.ambient_sound = SimpleNamespace(sync=lambda *a, **kw: None)
        self.ambience = SimpleNamespace(effect=lambda: "")
        self.focus_mini_bar = None
        self.focus_dialog = None
        self.festival_play = SimpleNamespace(halloween=SimpleNamespace(phase="idle", cancel=lambda: None), can_play_halloween=lambda: True)
        self.music = SimpleNamespace(
            monitor=SimpleNamespace(state="absent"),
            sync=SimpleNamespace(paused_standby=False),
        )
        self._pet_visible = True
        self.bubble_calls: list[dict] = []
        self.pet = SimpleNamespace(
            isVisible=lambda: self._pet_visible,
            setVisible=lambda v: setattr(self, "_pet_visible", bool(v)),
            ambient_suppressed=False,
            prepare_activity=lambda: None,
            perform_action=lambda *a, **kw: None,
            set_pose=lambda *a, **kw: None,
            press=None,
            dragging=False,
            talk_until=0.0,
            timer=SimpleNamespace(),
            frame_scheduler=SimpleNamespace(boost=lambda *a, **kw: None),
            update=lambda: None,
            bubble=SimpleNamespace(
                say=self._bubble_say,
                show_sticker=lambda *a, **kw: None,
                hide=lambda: None,
            ),
        )
        self.feedback_action = None
        self.bridge = SimpleNamespace(
            prepare_voice=lambda *a, **kw: None,
            cancel_voice=lambda *a, **kw: None,
            presented=lambda *a, **kw: None,
            busy=False,
            pending=None,
        )
        self.scene_manager = SceneModeManager(self)
        self.voice_manager = VoiceManager(self, assets_dir=ROOT / "assets")
        self.saved_messages: list[tuple] = []
        self.spoken_replies: list[tuple[str, str]] = []
        self.sfx_calls: list[str] = []
        self.sfx_return = True

    def _bubble_say(self, text, seconds=None, animate_mouth=True):
        self.bubble_calls.append({"text": text, "seconds": seconds, "animate_mouth": animate_mouth})
        self.pet.talk_until = (time.monotonic() + 3.0) if animate_mouth else 0.0

    @property
    def active_mode(self):
        return self.scene_manager.active_mode

    @property
    def animation_paused(self):
        return self.scene_manager.animation_paused

    @property
    def chat_available(self):
        return self.scene_manager.chat_available

    def activity_elapsed(self, now=None):
        return self.scene_manager.activity_elapsed(now)

    def suspend_activity(self):
        return self.scene_manager.suspend_activity()

    def sync_mini_player(self):
        pass

    def sync_focus_mini_bar(self):
        self.scene_manager.sync_focus_mini_bar()

    def sync_focus_ambient(self):
        self.scene_manager.sync_focus_ambient()

    def sync_singing_audio(self):
        return self.scene_manager.sync_singing_audio()

    def sync_activity(self):
        return self.scene_manager.sync_activity()

    def _is_fullscreen_blocked(self):
        return self.fullscreen_suppressed

    def ensure_pet_above_taskbar(self, *, check_fullscreen=True):
        return False

    def unsolicited_allowed(self):
        return self._unsolicited_ok

    def voice_allowed(self):
        return (
            self.active_mode == "normal"
            and bool(self.store.settings.get("voice", False))
            and int(self.store.settings.get("volume", 65)) > 0
            and not self.paused
            and not self.manual_hidden
            and not self.speech_suppressed
        )

    def save_chat_message(self, role, text, source="chat", **kwargs):
        self.saved_messages.append((role, text, source, kwargs))
        return True

    def play_ui_sfx(self, kind):
        self.sfx_calls.append(kind)
        return self.sfx_return

    def play_voice_event(self, category, **kwargs):
        return self.voice_manager.play_event(category, **kwargs)

    def speak_chat_reply(self, text, *, source="chat"):
        self.spoken_replies.append((text, source))
        return self.voice_manager.speak_chat_reply(text, source=source)

    def play_voice(self, path, *, allow_in_focus=False, allow_in_sing=False, force_preview=False, volume=None):
        return play_controller_voice(
            self,
            path,
            allow_in_focus=allow_in_focus,
            allow_in_sing=allow_in_sing,
            force_preview=force_preview,
            volume=volume,
        )

    def stop_voice(self):
        self._voice_play_token += 1
        self.voice_until = 0.0
        self.voice_manager.stop()
        if self.player is not None:
            self.player.stop()


class LoopbackProxyAndHealthSignatureTests(unittest.TestCase):
    """验证 ENG-P0-1 本地回环绕过 Clash/V2Ray 系统代理与端口健康特征校验。"""

    def test_loopback_bypasses_system_proxy_while_external_keeps_default_opener(self):
        srv = _LocalMockTTSServer()
        self.addCleanup(srv.close)

        # 注入不可达的系统代理：若走默认代理会立刻 ConnectionRefused；回环必须绕过并直连成功
        bad_proxies = {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1"}
        with patch.object(urllib.request, "getproxies", return_value=bad_proxies):
            ok, summary, data = check_local_tts_health(srv.base_url, timeout=2.0)
            self.assertTrue(ok, msg=f"127.0.0.1 未绕过系统代理: {summary}")
            self.assertIn("RTX 4070", summary)
            self.assertEqual(data["gpu"], "RTX 4070")

            # localhost 同样必须绕过代理
            ok_lh, _, _ = check_local_tts_health(f"http://localhost:{srv.port}", timeout=2.0)
            self.assertTrue(ok_lh)

            # /tts 合成与 /shutdown 停服均走回环免代理
            audio, ext = synthesize_local_tts(srv.base_url, "早安呀", timeout=2.0)
            self.assertEqual(ext, ".wav")
            self.assertTrue(audio.startswith(b"RIFF"))
            self.assertEqual(len(srv.tts_requests), 1)
            self.assertTrue(_try_shutdown_loopback_tts(srv.base_url, timeout=2.0))
            self.assertEqual(srv.shutdown_called, 1)

        # 外网地址不走空 ProxyHandler，而是走默认 urllib.request.urlopen（此处通过拦截 _ORIG_URLOPEN 路径检验）
        with patch.object(urllib.request, "build_opener") as mock_build:
            req_ext = urllib.request.Request("https://api.fish.audio/v1/tts")
            with patch.object(voice_engine, "_ORIG_URLOPEN", urllib.request.urlopen), \
                 patch.object(urllib.request, "urlopen", return_value="ext_resp") as mock_open:
                res = _urlopen_local_aware(req_ext, timeout=1.0)
            self.assertEqual(res, "ext_resp")
            mock_open.assert_called_once()
            mock_build.assert_not_called()

    def test_health_check_rejects_unrelated_json_service_on_same_port(self):
        srv = _LocalMockTTSServer()
        self.addCleanup(srv.close)

        srv.health_payload = {"hello": "unrelated_service", "version": 1}
        ok, msg, _ = check_local_tts_health(srv.base_url, timeout=2.0)
        self.assertFalse(ok)
        self.assertIn("健康特征", msg)

        srv.health_payload = {"status": "loading", "error": "still warming weights"}
        ok2, msg2, _ = check_local_tts_health(srv.base_url, timeout=2.0)
        self.assertFalse(ok2)
        self.assertIn("未就绪", msg2)


class VoiceEngineConcurrencyHardeningTests(unittest.TestCase):
    """验证 TOCTOU 竞态、Windows JobObject、2MB 日志轮转/句柄零泄漏、退避熔断、并发令牌与缓存加锁。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-r3w1b-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fake_svc = self.root / "local_tts_svc"
        (self.fake_svc / ".venv" / "Scripts").mkdir(parents=True)
        (self.fake_svc / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
        (self.fake_svc / "local_tts_server.py").write_text("# mock", encoding="utf-8")

    def _make_mgr(self, overrides: dict | None = None):
        cfg = {
            "tts_mode": "local",
            "tts_local_url": "http://127.0.0.1:19881",
            "tts_local_service_dir": str(self.fake_svc),
            "volume": 70,
        }
        if overrides:
            cfg.update(overrides)
        ctrl = _FakeControllerBase(self.root / f"data_{time.monotonic_ns()}", overrides=cfg)
        self.addCleanup(ctrl.voice_manager.close)
        self.addCleanup(ctrl.deleteLater)
        return ctrl, ctrl.voice_manager

    def test_sync_local_service_toctou_race_blocks_spawn_after_mode_switch_or_close(self):
        ctrl, mgr = self._make_mgr()
        entered_probe = threading.Event()
        release_probe = threading.Event()
        spawn_calls = []

        def _slow_health(_url, timeout=1.0):
            entered_probe.set()
            release_probe.wait(timeout=3.0)
            return False, "未启动", {}

        with patch.object(voice_engine, "check_local_tts_health", side_effect=_slow_health), \
             patch.object(voice_engine.subprocess, "Popen", side_effect=lambda *a, **kw: spawn_calls.append(a)):
            self.assertTrue(mgr.sync_local_service(auto_start=True))
            self.assertTrue(entered_probe.wait(timeout=2.0))
            gen_during_probe = mgr._service_gen

            # 在 1.0s 无锁 HTTP 探测窗口内，用户立刻切回 off（或关闭）
            ctrl.store.settings["tts_mode"] = "off"
            mgr.sync_local_service(auto_start=True)
            self.assertGreater(mgr._service_gen, gen_during_probe)

            # 放行旧探测线程：重新加锁二次核验必须拦下 Popen，绝不启动孤儿进程
            release_probe.set()
            time.sleep(0.15)
            self.assertEqual(spawn_calls, [], "切离 local 后滞后的后台启动线程绝不应拉起子进程")

        # 同样验证 close() 竞态拦截
        ctrl2, mgr2 = self._make_mgr()
        entered2 = threading.Event()
        release2 = threading.Event()
        spawn_calls2 = []

        def _slow_health2(_url, timeout=1.0):
            entered2.set()
            release2.wait(timeout=3.0)
            return False, "未启动", {}

        with patch.object(voice_engine, "check_local_tts_health", side_effect=_slow_health2), \
             patch.object(voice_engine.subprocess, "Popen", side_effect=lambda *a, **kw: spawn_calls2.append(a)):
            t = threading.Thread(target=mgr2._spawn_local_service_if_needed, daemon=True)
            t.start()
            self.assertTrue(entered2.wait(timeout=2.0))
            mgr2.close()
            release2.set()
            t.join(timeout=2.0)
            self.assertEqual(spawn_calls2, [], "close() 后滞后的启动线程绝不应拉起子进程")

    @unittest.skipUnless(os.name == "nt", "Windows JobObject KILL_ON_JOB_CLOSE 实测")
    def test_windows_job_object_kills_child_process_on_close(self):
        job = _WinJobObject()
        self.assertTrue(job.active, "Windows 下应成功创建配置了 KILL_ON_JOB_CLOSE 的匿名 JobObject")
        py_exe = getattr(sys, "_base_executable", sys.executable)
        proc = subprocess.Popen(
            [py_exe, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self.assertTrue(job.assign_process(proc))
            self.assertIsNone(proc.poll())
            job.close()
            rc = proc.wait(timeout=2.5)
            self.assertIsNotNone(rc, "关闭 JobObject 句柄后子进程必须立即被 Windows 内核终结")
        finally:
            job.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    def test_local_log_rotation_over_2mb_and_zero_handle_leak(self):
        ctrl, mgr = self._make_mgr()
        log_path = mgr._local_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # 写入超过 2MB 日志触发自动轮转
        log_path.write_bytes(b"A" * (_LOCAL_LOG_MAX_BYTES + 1024))

        class _FakeProc:
            def __init__(self):
                self.returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

            def terminate(self):
                self.returncode = 0

            def kill(self):
                self.returncode = -9

        fake_proc = _FakeProc()
        with patch.object(voice_engine, "check_local_tts_health", return_value=(False, "未启动", {})), \
             patch.object(voice_engine.subprocess, "Popen", return_value=fake_proc):
            ok, _ = mgr._spawn_local_service_if_needed()
            self.assertTrue(ok)
            backup = log_path.with_name(log_path.name + ".1")
            self.assertTrue(backup.is_file(), "超过 2MB 应自动轮转为 .1 备份")
            self.assertEqual(backup.stat().st_size, _LOCAL_LOG_MAX_BYTES + 1024)
            self.assertEqual(log_path.stat().st_size, 0)
            old_fp = mgr._local_proc_log
            self.assertIsNotNone(old_fp)
            self.assertFalse(old_fp.closed)

            # 关闭服务后旧句柄必须关闭并置空
            with patch.object(voice_engine, "_try_shutdown_loopback_tts", return_value=True):
                mgr.stop_owned_local_service()
            self.assertTrue(old_fp.closed, "停止子进程后必须关闭日志句柄防泄漏")
            self.assertIsNone(mgr._local_proc_log)

        # 独立单测 _rotate_local_log 边界：小于阈值不轮转
        small = self.root / "small.log"
        small.write_bytes(b"small")
        self.assertFalse(_rotate_local_log(small, max_bytes=1024))
        self.assertFalse(small.with_name("small.log.1").exists())

    def test_spawn_failure_backoff_circuit_breaker_and_recovery(self):
        ctrl, mgr = self._make_mgr()
        popen_calls = [0]

        def _boom(*_a, **_kw):
            popen_calls[0] += 1
            raise OSError("cannot launch")

        with patch.object(voice_engine, "check_local_tts_health", return_value=(False, "未启动", {})), \
             patch.object(voice_engine.subprocess, "Popen", side_effect=_boom):
            ok1, msg1 = mgr._spawn_local_service_if_needed()
            self.assertFalse(ok1)
            self.assertIn("失败", msg1)
            self.assertEqual(popen_calls[0], 1)

            # 退避冷却期内不再盲目反复拉起
            ok2, msg2 = mgr._spawn_local_service_if_needed()
            self.assertFalse(ok2)
            self.assertIn("冷却", msg2)
            self.assertEqual(popen_calls[0], 1)

            # 显式测试可透传 ignore_backoff=True 绕过冷却重试
            ok3, _ = mgr._spawn_local_service_if_needed(ignore_backoff=True)
            self.assertFalse(ok3)
            self.assertEqual(popen_calls[0], 2)

        # 一旦健康检查恢复成功，退避状态自动清零
        with patch.object(voice_engine, "check_local_tts_health", return_value=(True, "已连接", {"ok": True})):
            ok_rec, _ = mgr._spawn_local_service_if_needed()
            self.assertTrue(ok_rec)
            self.assertEqual(mgr._spawn_fail_count, 0)
            self.assertEqual(mgr._spawn_backoff_until, 0.0)

    def test_concurrent_test_token_prevents_stale_callback_overwriting_newer_result(self):
        ctrl, mgr = self._make_mgr()
        results: list[tuple[bool, str]] = []
        mgr.test_finished.connect(lambda ok, msg: results.append((ok, msg)))

        first_started = threading.Event()
        release_first = threading.Event()

        def _health_side_effect(url, timeout=1.5):
            if "19001" in url:
                first_started.set()
                release_first.wait(timeout=3.0)
                return False, "OLD_STALE_RESULT", {}
            return True, "NEW_FRESH_RESULT", {"ok": True}

        with patch.object(voice_engine, "check_local_tts_health", side_effect=_health_side_effect):
            mgr.test_local_health_async("http://127.0.0.1:19001")
            self.assertTrue(first_started.wait(timeout=2.0))
            mgr.test_local_health_async("http://127.0.0.1:19002")
            self.assertTrue(_pump_until(self.app, lambda: len(results) == 1))
            self.assertEqual(results[0], (True, "NEW_FRESH_RESULT"))

            # 放行旧请求：迟到结果必须被 _test_token 静默吞掉，不覆盖也不再 emit
            release_first.set()
            time.sleep(0.12)
            self.app.processEvents()
            self.assertEqual(results, [(True, "NEW_FRESH_RESULT")])

    def test_concurrent_cache_prune_locked_and_tolerates_missing_files(self):
        ctrl, mgr = self._make_mgr()
        errors: list[Exception] = []

        def _writer(tid: int):
            try:
                for i in range(15):
                    mgr._write_cache_file(f"ID3-{tid}-{i}".encode("ascii"), ".mp3")
            except Exception as exc:
                errors.append(exc)

        def _deleter():
            try:
                for _ in range(20):
                    if mgr.cache_dir.is_dir():
                        for p in list(mgr.cache_dir.glob("*.mp3"))[:2]:
                            try:
                                p.unlink(missing_ok=True)
                            except OSError:
                                pass
                    time.sleep(0.002)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_writer, args=(k,)) for k in range(4)] + [threading.Thread(target=_deleter)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(errors, [], f"并发缓存清理出现异常: {errors}")
        remaining = list(mgr.cache_dir.glob("*.mp3"))
        self.assertLessEqual(len(remaining), _MAX_CACHE_FILES)

    def test_music_switch_50s_cooldown_65pct_volume_and_agenda_reminder_category(self):
        ctrl, mgr = self._make_mgr({"volume": 80, "voice_pack_enabled": True})
        played: list[tuple[str, int]] = []

        class _SyncPlayer:
            def play(self, path, volume):
                played.append((str(path), int(volume)))
                return True

            def duration_seconds(self):
                return 2.0

            def stop(self):
                pass

        ctrl.player = _SyncPlayer()
        ctrl.store.settings["active_mode"] = "sing"

        # 1) music_switch：按 0.65 倍率轻柔播放（80 * 0.65 = 52），且冷却为 50.0s
        self.assertTrue(mgr.play_event("music_switch", allow_in_sing=True, now=100.0))
        self.assertEqual(played[-1][1], 52)
        self.assertIn("music_switch", Path(played[-1][0]).name)
        self.assertFalse(mgr.play_event("music_switch", allow_in_sing=True, now=135.0))
        self.assertFalse(mgr.play_event("music_switch", allow_in_sing=True, now=149.9))
        self.assertTrue(mgr.play_event("music_switch", allow_in_sing=True, now=150.1))

        # 2) agenda_reminder：在 focus 模式下 allow_in_focus=True 可真实响起，且突破 1s 普通防抖
        ctrl.store.settings["active_mode"] = "normal"
        ctrl.pomodoro.phase = "focus"
        ctrl._focus_state = ("focus", False, False)
        self.assertEqual(ctrl.active_mode, "focus")
        self.assertTrue(mgr.play_event("agenda_reminder", allow_in_focus=True, now=150.4))
        self.assertTrue(Path(played[-1][0]).is_file())
        # 自身 15s 冷却拦截重复播报
        self.assertFalse(mgr.play_event("agenda_reminder", allow_in_focus=True, now=160.0))
        self.assertTrue(mgr.play_event("agenda_reminder", allow_in_focus=True, now=166.0))


class AsyncPlaybackSingingDeliveryAndAgendaTests(unittest.TestCase):
    """验证 ENG-P0-3 异步播放、唱歌清唱接入、番茄钟/日程错峰、ENG-P0-4 口型同步与 proactive 补接。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-r3w1b-ui-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _make_ctrl(self, overrides: dict | None = None):
        ctrl = _FakeControllerBase(self.root / f"c_{time.monotonic_ns()}", overrides=overrides)
        self.addCleanup(ctrl.voice_manager.close)
        self.addCleanup(ctrl.deleteLater)
        return ctrl

    def test_play_voice_async_nonblocking_token_and_legacy_fallback(self):
        ctrl = self._make_ctrl({"volume": 75})
        sample_file = self.root / "clip.mp3"
        sample_file.write_bytes(b"\x00" * 30_000)  # 估算 3.0s
        self.assertAlmostEqual(estimate_audio_duration(sample_file), 3.0, places=2)

        callbacks: list = []

        class _AsyncFakePlayer:
            def __init__(self):
                self.calls = []
                self.stopped = 0

            def play_async(self, path, volume, *, repeat=False, on_result=None):
                self.calls.append((str(path), int(volume)))
                callbacks.append(on_result)
                return True

            def stop(self):
                self.stopped += 1

        async_player = _AsyncFakePlayer()
        self.assertTrue(player_supports_async(async_player))
        self.assertFalse(player_supports_async(Mock()))

        ctrl.player = async_player
        fake_now = [100.0]
        dur1 = play_controller_voice(ctrl, sample_file, clock=lambda: fake_now[0])
        self.assertAlmostEqual(dur1, 3.0, places=2)
        self.assertAlmostEqual(ctrl.voice_until, 103.0, places=2)
        self.assertEqual(len(callbacks), 1)

        # 模拟后台 worker 线程回传真实时长 5.2s
        fake_now[0] = 100.2
        t = threading.Thread(target=lambda: callbacks[0](True, 5.2), daemon=True)
        t.start()
        t.join(timeout=2.0)
        self.assertTrue(_pump_until(self.app, lambda: abs(ctrl.voice_until - 105.4) < 0.01))

        # 发起第 2 条语音后，第 1 条若再有迟到失败回调，绝不能清零新语音的 voice_until 或覆盖状态栏
        fake_now[0] = 101.0
        dur2 = play_controller_voice(ctrl, sample_file, clock=lambda: fake_now[0])
        self.assertAlmostEqual(dur2, 3.0, places=2)
        self.assertAlmostEqual(ctrl.voice_until, 104.0, places=2)
        callbacks[0](False, 0.0)
        self.app.processEvents()
        self.assertAlmostEqual(ctrl.voice_until, 104.0, places=2)
        self.assertEqual(ctrl.status_texts, [])

        # 第 2 条真正失败回调：清零 voice_until 并在非静默场景写入状态提示
        callbacks[1](False, 0.0)
        self.app.processEvents()
        self.assertEqual(ctrl.voice_until, 0.0)
        self.assertTrue(any("暂时无法播放" in s for s in ctrl.status_texts))

        # 裸 Mock（仅实现同步 play()）无缝回退同步分支
        sync_mock = Mock()
        sync_mock.play.return_value = True
        sync_mock.duration_seconds.return_value = 4.5
        ctrl.player = sync_mock
        fake_now[0] = 200.0
        self.assertEqual(play_controller_voice(ctrl, sample_file, clock=lambda: fake_now[0]), 4.5)
        self.assertEqual(ctrl.voice_until, 204.5)
        sync_mock.play.assert_called_once()

    def test_singing_audio_lifecycle_yields_to_external_music_voice_and_visibility(self):
        ctrl = self._make_ctrl({"active_mode": "sing", "volume": 100})

        class _FakeSingingAudio:
            def __init__(self):
                self.started: list[tuple[int, float]] = []
                self.volumes: list[int] = []
                self.stops = 0

            def start(self, volume, elapsed=0.0):
                self.started.append((int(volume), float(elapsed)))
                return True

            def set_volume(self, volume):
                self.volumes.append(int(volume))
                return True

            def stop(self):
                self.stops += 1

        fake_hum = _FakeSingingAudio()
        ctrl.singing_audio = fake_hum

        # 1) 唱歌模式 + 无外部播放器放歌 + 无语音 -> 以 round(100*0.55) 夹紧上限 48 启动循环清唱
        ctrl.sync_activity()
        self.assertEqual(len(fake_hum.started), 1)
        self.assertEqual(fake_hum.started[-1][0], 48)

        # 2) 音量调整至 60 -> 同步 set_volume(33) 不重启
        ctrl.store.settings["volume"] = 60
        ctrl.sync_singing_audio()
        self.assertEqual(fake_hum.volumes, [33])
        self.assertEqual(len(fake_hum.started), 1)

        # 3) 外部音乐开始播放 -> 立刻 stop 让位
        ctrl.music.monitor.state = "playing"
        ctrl.sync_singing_audio()
        self.assertEqual(fake_hum.stops, 1)

        # 4) 外部进入 paused_standby -> 依然保持让位不叠音
        ctrl.music.monitor.state = "paused"
        ctrl.music.sync.paused_standby = True
        ctrl.sync_singing_audio()
        self.assertEqual(len(fake_hum.started), 1)

        # 5) 退出外部待机 -> 恢复轻声清唱
        ctrl.music.sync.paused_standby = False
        ctrl.sync_singing_audio()
        self.assertEqual(len(fake_hum.started), 2)

        # 6) Miku 开口说语音 -> play_voice 立即停止清唱防叠音
        ctrl.player = Mock(play=Mock(return_value=True), duration_seconds=Mock(return_value=2.0))
        ctrl.play_voice("dummy.mp3", allow_in_sing=True)
        self.assertEqual(fake_hum.stops, 2)

        # 语音尚未结束期间不恢复清唱
        ctrl.sync_singing_audio()
        self.assertEqual(len(fake_hum.started), 2)

        # 语音结束且恢复清唱后，暂停 / 隐藏 / 切出 sing 模式均立刻停止
        ctrl.voice_until = 0.0
        ctrl.sync_singing_audio()
        self.assertEqual(len(fake_hum.started), 3)

        ctrl.paused = True
        ctrl.sync_activity()
        self.assertEqual(fake_hum.stops, 3)

        ctrl.paused = False
        ctrl.sync_activity()
        self.assertEqual(len(fake_hum.started), 4)

        ctrl.store.settings["active_mode"] = "normal"
        ctrl.sync_activity()
        self.assertEqual(fake_hum.stops, 4)

    def test_external_track_switch_gap_never_leaks_builtin_hum(self):
        """回归：QQ 音乐等外部播放器切歌间隙（0..1.2s 未入 paused_standby、changing/stopped/absent）绝不漏播内置清唱。"""
        ctrl = self._make_ctrl({"active_mode": "sing", "volume": 80})

        class _FakeSingingAudio:
            def __init__(self):
                self.started = []
                self.stops = 0
                self.output = SimpleNamespace(buffer=None)

            def start(self, vol, elapsed):
                self.started.append((vol, elapsed))
                self.output.buffer = object()
                return True

            def set_volume(self, vol):
                return True

            def stop(self):
                self.output.buffer = None
                self.stops += 1

        fake_hum = _FakeSingingAudio()
        ctrl.singing_audio = fake_hum

        # 外部跟唱期间（sync.singing=True），即使切歌瞬间 monitor_state 闪切 paused/changing/stopped/absent 且 paused_standby=False，也绝不漏播
        ctrl.music.sync.singing = True
        ctrl.music.sync.paused_standby = False
        for transient in ("playing", "changing", "paused", "stopped", "absent", "opened"):
            ctrl.music.monitor.state = transient
            self.assertFalse(
                ctrl.sync_singing_audio(),
                f"外部音乐跟唱切歌间隙 state={transient!r} 不得漏播内置清唱",
            )
        self.assertEqual(fake_hum.started, [])

        # 非外部跟唱时，瞬时 changing/opened 状态同样不得启动清唱
        ctrl.music.sync.singing = False
        for transient in ("changing", "opened"):
            ctrl.music.monitor.state = transient
            self.assertFalse(ctrl.sync_singing_audio())
        self.assertEqual(fake_hum.started, [])

        # 确认无外部音乐（手动进唱歌模式）时正常轻声清唱
        ctrl.music.monitor.state = "absent"
        self.assertTrue(ctrl.sync_singing_audio())
        self.assertEqual(len(fake_hum.started), 1)

    def test_focus_notice_staggers_voice_140ms_when_chime_played(self):
        ctrl = self._make_ctrl({"volume": 70, "voice_pack_enabled": True})
        ctrl.pomodoro.phase = "focus"
        ctrl._focus_state = ("focus", False, False)
        ctrl.focus_notice = "这轮专注结束了，起来活动一下吧。"
        ctrl.sfx_return = True

        voice_events: list[tuple[str, dict]] = []
        ctrl.play_voice_event = lambda cat, **kw: voice_events.append((cat, kw)) or True

        ctrl.scene_manager.show_focus_notice()
        self.assertEqual(ctrl.sfx_calls, ["pomodoro_chime"])
        # 同毫秒不得立即撞车
        self.assertEqual(voice_events, [])
        # 经过 140ms 错峰后准时播报
        QTest.qWait(220)
        self.assertEqual(len(voice_events), 1)
        self.assertEqual(voice_events[0][0], "pomodoro_focus_done")
        self.assertTrue(voice_events[0][1].get("allow_in_focus"))

    def test_chat_delivery_mouth_sync_for_realtime_tts_and_proactive_wiring(self):
        # 1) 开启实时 TTS（即使旧 voice=False）：先传 animate_mouth=False，避免先空张嘴再二次张嘴
        ctrl = self._make_ctrl({"tts_mode": "local", "voice": False, "volume": 70})
        delivery = ReplyDelivery(ctrl)
        self.addCleanup(delivery.cancel)
        with patch.object(ctrl.voice_manager, "speak_chat_reply", return_value=True) as mock_vm_speak:
            delivery.start({"id": 1, "kind": "chat", "ok": True, "text": "欢迎回来，今天辛苦啦！"})
        self.assertEqual(len(ctrl.bubble_calls), 1)
        self.assertIs(ctrl.bubble_calls[-1]["animate_mouth"], False)
        self.assertEqual(ctrl.pet.talk_until, 0.0)
        self.assertEqual(ctrl.spoken_replies[-1], ("欢迎回来，今天辛苦啦！", "chat"))
        mock_vm_speak.assert_called_once()

        # 2) 包含代码块（实时 TTS 会跳过）时不抑制静音张嘴
        ctrl.bubble_calls.clear()
        with patch.object(ctrl.voice_manager, "speak_chat_reply", return_value=False):
            delivery.start({"id": 2, "kind": "chat", "ok": True, "text": "```python\nprint(1)\n```"})
        self.assertIs(ctrl.bubble_calls[-1]["animate_mouth"], True)

        # 3) 关闭实时 TTS（tts_mode="off"）：保持原有 animate_mouth=True 逻辑
        ctrl.store.settings["tts_mode"] = "off"
        ctrl.bubble_calls.clear()
        delivery.start({"id": 3, "kind": "chat", "ok": True, "text": "纯文字回复也自然动嘴哦"})
        self.assertIs(ctrl.bubble_calls[-1]["animate_mouth"], True)

        # 4) proactive 主动搭话补接 speak_chat_reply，严格遵守 unsolicited_allowed 门控
        ctrl.store.settings["tts_mode"] = "local"
        ctrl.spoken_replies.clear()
        ctrl.bubble_calls.clear()
        ctrl._unsolicited_ok = True
        with patch.object(ctrl.voice_manager, "speak_chat_reply", return_value=True):
            delivery.start({"id": 4, "kind": "proactive", "ok": True, "text": "忙了好久啦，起来伸个懒腰吧！"})
        self.assertEqual(ctrl.spoken_replies, [("忙了好久啦，起来伸个懒腰吧！", "proactive")])
        self.assertIs(ctrl.bubble_calls[-1]["animate_mouth"], False)

        # 勿扰/禁止主动搭话时严禁触发 proactive 语音
        ctrl.spoken_replies.clear()
        ctrl._unsolicited_ok = False
        with patch.object(ctrl.voice_manager, "speak_chat_reply", return_value=True):
            delivery.start({"id": 5, "kind": "proactive", "ok": True, "text": "不应打扰"})
        self.assertEqual(ctrl.spoken_replies, [])

    def test_agenda_reminder_triggers_bell_then_staggered_voice_after_150ms(self):
        ctrl = self._make_ctrl({"volume": 70, "voice_pack_enabled": True})
        voice_events: list[tuple[str, dict]] = []
        ctrl.play_voice_event = lambda cat, **kw: voice_events.append((cat, kw)) or True

        fake_pet = QWidget()
        fake_pet.controller = ctrl
        fake_pet.resize(200, 200)
        fake_pet.show()
        self.addCleanup(fake_pet.close)

        notice = Reminder("ev-r3", "event", "三点开会别忘啦", datetime(2026, 12, 7, 15, 0))
        popup = ReminderPopup(notice)
        self.addCleanup(popup.close)
        self.addCleanup(popup.deleteLater)

        popup.show_for_pet(fake_pet)
        self.assertEqual(ctrl.sfx_calls, ["agenda_bell"])
        self.assertEqual(voice_events, [], "日程语音应与铃声错峰 150ms 而非同毫秒播报")
        QTest.qWait(240)
        self.assertEqual(len(voice_events), 1)
        self.assertEqual(voice_events[0][0], "agenda_reminder")
        self.assertTrue(voice_events[0][1].get("allow_in_focus"))


class SmtcWhitelistAndArchitectureTests(unittest.TestCase):
    """验证两份 PS1 脚本 Get-MediaAppPriority 逐字节一致自包含、补全白名单、严格拦截浏览器/视频与 main.py 行数红线。"""

    def test_main_py_line_count_under_strict_budget(self):
        lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 1638, f"main.py 行数 {len(lines)} 超出 1638 严控红线")

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell 5.1 AST 与白名单实测")
    def test_ps1_get_media_app_priority_byte_identical_self_contained_and_whitelist_coverage(self):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        ps = r"""
$ErrorActionPreference = 'Stop'
$texts = @{}
foreach ($scriptName in @('watch_qq_music.ps1', 'control_qq_music.ps1')) {
    $tokens = $null
    $errors = $null
    $tree = [Management.Automation.Language.Parser]::ParseFile($scriptName, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw "parse error in $scriptName" }
    $fn = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-MediaAppPriority' }, $true)
    if ($null -eq $fn) { throw "missing Get-MediaAppPriority in $scriptName" }
    $texts[$scriptName] = $fn.Extent.Text
}
if ($texts['watch_qq_music.ps1'] -cne $texts['control_qq_music.ps1']) {
    throw 'Get-MediaAppPriority differs between watch_qq_music.ps1 and control_qq_music.ps1'
}

# 单独 dot-source Get-MediaAppPriority（验证完全自包含）
. ([scriptblock]::Create($texts['watch_qq_music.ps1']))

$allowed = @(
    'KuGou.KuGouMusic_abc123!App',
    'C:\Program Files\KuGouMusic\KuGouMusic.exe',
    'YouTube Music',
    'com.github.th-ch.youtube-music',
    'YouTube-Music-Desktop',
    'app.ytmdesktop.ytmdesktop',
    'ytmdesktop.exe',
    'AlgerMusicPlayer.exe',
    'com.alger.AlgerMusicPlayer-win',
    'MusicFreeDesktop.exe',
    'MusicFree-0.5.0',
    'BodianMusic.exe',
    'cn.kuwo.BodianMusic',
    'QianQianMusic.exe',
    'TTPlayer.exe',
    'com.luna.music',
    'com.luna.music-desktop',
    'Amazon.Music_zpdnekdrzrea0!App',
    'AmazonMobileLLC.AmazonMusic_zpdnekdrzrea0!App',
    'Tencent.QQMusic.Desktop',
    'SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify',
    'cloudmusic.exe'
)
foreach ($id in $allowed) {
    $pri = Get-MediaAppPriority $id
    if ($pri -ne 30) {
        throw "Expected priority 30 for allowed player '$id', got $pri"
    }
}

$blocked = @(
    '',
    '   ',
    'Chrome',
    'GoogleChrome.exe',
    'chrome-beta.exe',
    'MSEdge',
    'Microsoft.MicrosoftEdge.Stable_8wekyb3d8bbwe!App',
    'Mozilla.Firefox_n80bbvh6b1yt2!App',
    'bilibili.exe',
    'douyin.exe',
    'PotPlayerMini64.exe',
    'vlc.exe',
    'vlc-player.exe',
    'mpv.exe',
    'Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic',
    'C:\Tools\QQMusicMonitor.exe',
    'UnknownRandomApp.exe'
)
foreach ($id in $blocked) {
    $pri = Get-MediaAppPriority $id
    if ($pri -ne 0) {
        throw "Expected priority 0 for blocked app '$id', got $pri"
    }
}
"""
        proc = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps],
            cwd=str(ROOT / "tools"),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()

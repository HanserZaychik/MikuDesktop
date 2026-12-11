"""v3.1 Wave 1B 专项回归测试：voice_engine 与 desktop_connection 高内聚拆分、行数门禁、零 PySide6、Mock 穿透与冷启动洁净度。"""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    import desktop_connection
    from settings_store import Store
    import voice_engine

import api_http_sse
import api_protocol
import voice_local_supervisor
import voice_text_and_pack
import voice_tts_http


def _top_imported_modules(rel_path: str) -> set[str]:
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return mods


class _FakeHTTPResp:
    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/json"):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def close(self) -> None:
        self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class Wave1BArchitectureAndPurityTests(unittest.TestCase):
    """校验行数预算、目录平级布局、纯标准库零 PySide6 依赖与冷启动洁净度。"""

    def test_line_budgets_and_flat_root_layout(self):
        for rel in (
            "voice_text_and_pack.py",
            "voice_tts_http.py",
            "voice_local_supervisor.py",
            "api_protocol.py",
            "api_http_sse.py",
        ):
            self.assertTrue((ROOT / rel).is_file(), f"缺少平级拆分模块: {rel}")

        ve_lines = len((ROOT / "voice_engine.py").read_text(encoding="utf-8").splitlines())
        dc_lines = len((ROOT / "desktop_connection.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(ve_lines, 1000, f"voice_engine.py 当前 {ve_lines} 行，必须 < 1000 行")
        self.assertLess(dc_lines, 900, f"desktop_connection.py 当前 {dc_lines} 行，必须 < 900 行")

    def test_api_protocol_and_api_http_sse_have_zero_pyside6_dependency(self):
        # 1) AST 全文件静态校验：严禁出现任何 PySide6 / PyQt 导入
        for rel in ("api_protocol.py", "api_http_sse.py"):
            mods = _top_imported_modules(rel)
            qt_mods = {m for m in mods if m.lower().startswith(("pyside", "pyqt"))}
            self.assertEqual(qt_mods, set(), f"{rel} 不应包含任何 Qt 导入: {qt_mods}")

        # 2) 独立子进程运行时导入校验：sys.modules 中绝不出现任何 PySide6 模块
        probe = (
            "import json, sys\n"
            "import api_protocol, api_http_sse\n"
            "qt = [m for m in sys.modules if m.startswith('PySide6') or m.startswith('PyQt')]\n"
            "print(json.dumps({'qt': qt}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["qt"], [], f"导入 api_protocol/api_http_sse 不得拉入 PySide6: {payload['qt']}")

    def test_cold_boot_import_main_does_not_load_split_modules(self):
        split_mods = (
            "voice_engine",
            "voice_text_and_pack",
            "voice_tts_http",
            "voice_local_supervisor",
            "desktop_connection",
            "api_protocol",
            "api_http_sse",
        )
        probe = (
            "import json, sys, time\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "ms = (time.perf_counter() - t0) * 1000.0\n"
            f"targets = {split_mods!r}\n"
            "loaded = [m for m in targets if m in sys.modules]\n"
            "print(json.dumps({'ms': round(ms, 2), 'loaded': loaded}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(
            payload["loaded"],
            [],
            f"冷启动 import main 不应拉入拆分模块: {payload['loaded']}",
        )
        self.assertLess(payload["ms"], 520.0, f"import main 冷启动耗时退化: {payload['ms']}ms")


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Wave1BFacadeAndMockPenetrationTests(unittest.TestCase):
    """校验门面重导出符号完整与各类 monkeypatch/patch.object 透明穿透。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_voice_engine_facade_reexports_complete(self):
        required_voice_symbols = (
            "TTS_MODES",
            "LOCAL_MOODS",
            "TTS_API_PROVIDERS",
            "DEFAULT_LOCAL_TTS_URL",
            "DEFAULT_FISH_TTS_URL",
            "DEFAULT_FISH_TTS_MODEL",
            "DEFAULT_OPENAI_TTS_MODEL",
            "DEFAULT_OPENAI_TTS_VOICE",
            "PREVIEW_SAMPLE_TEXT",
            "_MAX_CACHE_FILES",
            "_LOCAL_LOG_MAX_BYTES",
            "_SPAWN_BACKOFF_STEPS",
            "_HEALTH_SIGNATURE_KEYS",
            "_CREATE_NO_WINDOW",
            "_ORIG_URLOPEN",
            "_WinJobObject",
            "_rotate_local_log",
            "_is_loopback_url",
            "_urlopen_local_aware",
            "_parse_loopback_host_port",
            "_resolve_local_tts_launch",
            "_build_clean_subprocess_env",
            "_try_shutdown_loopback_tts",
            "_sanitize_error",
            "_detect_audio_ext",
            "prepare_tts_text",
            "infer_mood_for_text",
            "greeting_category_for_hour",
            "normalize_local_tts_url",
            "normalize_api_tts_url",
            "check_local_tts_health",
            "synthesize_local_tts",
            "synthesize_api_tts",
            "player_supports_async",
            "estimate_audio_duration",
            "play_controller_voice",
            "enqueue_controller_voice_stream",
            "VoicePackCatalog",
            "VoiceManager",
            "subprocess",
            "urllib",
        )
        for name in required_voice_symbols:
            self.assertTrue(hasattr(voice_engine, name), f"voice_engine 缺少重导出符号: {name}")

        # 确认核心对象与子模块同源
        self.assertIs(voice_engine.VoicePackCatalog, voice_text_and_pack.VoicePackCatalog)
        self.assertIs(voice_engine._urlopen_local_aware, voice_tts_http._urlopen_local_aware)
        self.assertIs(voice_engine._WinJobObject, voice_local_supervisor._WinJobObject)
        self.assertIs(voice_engine._rotate_local_log, voice_local_supervisor._rotate_local_log)

    def test_desktop_connection_facade_reexports_complete(self):
        required_dc_symbols = (
            "ROOT",
            "MAX_RESPONSE_BYTES",
            "API_REQUEST_TIMEOUT",
            "API_DEFAULT_MAX_TOKENS",
            "API_REASONING_MAX_TOKENS",
            "API_PROBE_MAX_TOKENS",
            "API_PROBE_REASONING_MAX_TOKENS",
            "HISTORY_MAX_MESSAGES",
            "HISTORY_CHAR_BUDGET",
            "QUOTE_CHAR_BUDGET",
            "ALLOWED_VISION_MIMES",
            "MAX_VISION_IMAGES",
            "MAX_VISION_SINGLE_B64",
            "MAX_VISION_TOTAL_B64",
            "GESTURE_NAMES",
            "DEFAULT_API_SYSTEM_PROMPT",
            "GESTURE_PROMPT",
            "QUOTE_GUIDANCE",
            "_ResponseTooLargeError",
            "_RequestCancelledError",
            "_StreamProtocolError",
            "_ThinkStreamSplitter",
            "resolve_chat_completions_url",
            "resolve_models_url",
            "validate_api_config",
            "split_thinking_text",
            "_is_openai_o_series",
            "_is_reasoning_model",
            "_is_local_url",
            "_visible_stream_text",
            "_extract_gesture",
            "_split_reply_bubbles",
            "_sanitize_vision_images",
            "_merge_consecutive_roles",
            "_build_api_messages",
            "_ORIG_BUILD_OPENER",
            "_get_local_opener",
            "_open_url",
            "_force_close_response",
            "_read_bounded_bytes",
            "_is_non_json_sse_control",
            "fetch_available_models",
            "_read_sse_stream_ex",
            "_read_sse_stream",
            "execute_chat_http_request",
            "Bridge",
        )
        for name in required_dc_symbols:
            self.assertTrue(hasattr(desktop_connection, name), f"desktop_connection 缺少重导出符号: {name}")

        self.assertIs(desktop_connection.resolve_chat_completions_url, api_protocol.resolve_chat_completions_url)
        self.assertIs(desktop_connection._ThinkStreamSplitter, api_protocol._ThinkStreamSplitter)
        self.assertIs(desktop_connection._open_url, api_http_sse._open_url)
        self.assertIs(desktop_connection.fetch_available_models, api_http_sse.fetch_available_models)
        self.assertIs(desktop_connection.execute_chat_http_request, api_http_sse.execute_chat_http_request)

    def test_voice_engine_mock_penetration_urlopen_orig_health_and_synth(self):
        # 1) patch voice_engine._ORIG_URLOPEN + urllib.request.urlopen 穿透 voice_tts_http._urlopen_local_aware
        with patch.object(urllib.request, "build_opener") as mock_build:
            req = urllib.request.Request("http://127.0.0.1:9880/health")
            with patch.object(voice_engine, "_ORIG_URLOPEN", urllib.request.urlopen), \
                 patch.object(voice_engine.urllib.request, "urlopen", return_value="patched_resp") as mock_open:
                got = voice_tts_http._urlopen_local_aware(req, timeout=1.5)
            self.assertEqual(got, "patched_resp")
            mock_open.assert_called_once()
            mock_build.assert_not_called()

        # 2) patch voice_engine.check_local_tts_health & synthesize_local_tts 穿透 supervisor 与 VoiceManager
        with tempfile.TemporaryDirectory(prefix="miku-v31w1b-ve-") as tmp:
            root = Path(tmp)
            store = Store(root / "data")
            store.settings.update(tts_mode="local", volume=70, voice_pack_enabled=False)
            played: list[str] = []
            ctrl = SimpleNamespace(
                store=store,
                closing=False,
                paused=False,
                manual_hidden=False,
                speech_suppressed=False,
                active_mode="normal",
                unsolicited_allowed=lambda: True,
                play_voice=lambda p, **_kw: (played.append(p), 1.0)[1],
            )
            mgr = voice_engine.VoiceManager(ctrl, assets_dir=root / "assets")
            self.addCleanup(mgr.close)

            health_called = []
            with patch.object(
                voice_engine,
                "check_local_tts_health",
                side_effect=lambda u, **kw: (health_called.append(u), (True, "已连接 · Mock", {"ok": True}))[1],
            ):
                ok, msg = mgr.ensure_local_service_ready(base_url="http://127.0.0.1:19888", wait_timeout=1.0)
            self.assertTrue(ok, msg)
            self.assertEqual(health_called, ["http://127.0.0.1:19888"])

            synth_called = []
            with patch.object(
                voice_engine,
                "synthesize_local_tts",
                side_effect=lambda u, text, **kw: (synth_called.append(text), (b"RIFF\x10\x00\x00\x00WAVEfmt ", ".wav"))[1],
            ):
                self.assertTrue(mgr.speak_chat_reply("拆分后依然穿透正常呀！"))
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline and not played:
                    self.app.processEvents()
                    time.sleep(0.01)
            self.assertEqual(synth_called, ["拆分后依然穿透正常呀！"])
            self.assertEqual(len(played), 1)

    def test_desktop_connection_mock_penetration_open_url_timeout_and_root(self):
        # 1) patch desktop_connection._open_url 穿透 fetch_available_models
        models_body = json.dumps({"data": [{"id": "miku-pro"}, {"id": "miku-lite"}]}).encode("utf-8")
        seen_endpoints: list[str] = []

        def _fake_open_models(req, *, endpoint, timeout):
            seen_endpoints.append(endpoint)
            return _FakeHTTPResp(models_body)

        with patch.object(desktop_connection, "_open_url", side_effect=_fake_open_models):
            ok, models, _msg = desktop_connection.fetch_available_models("https://api.example.com/v1", "sk-test")
        self.assertTrue(ok)
        self.assertEqual(models, ["miku-lite", "miku-pro"])
        self.assertEqual(seen_endpoints, ["https://api.example.com/v1/models"])

        # 2) patch desktop_connection._open_url 与 API_REQUEST_TIMEOUT 穿透 Bridge._dispatch_api_request -> execute_chat_http_request
        with tempfile.TemporaryDirectory(prefix="miku-v31w1b-dc-") as tmp:
            root = Path(tmp)
            store = Store(root / "data")
            store.settings.update(
                chat_backend="api",
                api_base_url="https://api.example.com/v1",
                api_key="sk-test",
                api_model="miku-pro",
                api_stream=False,
            )
            bridge = desktop_connection.Bridge(store, offline=False)
            self.addCleanup(bridge.stop)

            seen_timeouts: list[float] = []
            reply_body = json.dumps(
                {"model": "miku-pro", "choices": [{"message": {"role": "assistant", "content": "穿透成功♪"}}]},
                ensure_ascii=False,
            ).encode("utf-8")

            def _fake_open_chat(req, *, endpoint, timeout):
                seen_timeouts.append(timeout)
                return _FakeHTTPResp(reply_body)

            got: list[dict] = []
            loop = QEventLoop()
            bridge.result.connect(lambda r: (got.append(r), loop.quit()))
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            timer.start(3000)
            with patch.object(desktop_connection, "_open_url", side_effect=_fake_open_chat), \
                 patch.object(desktop_connection, "API_REQUEST_TIMEOUT", 1.25):
                self.assertTrue(bridge.send("chat", "你好"))
                loop.exec()
            timer.stop()

            self.assertEqual(len(got), 1)
            self.assertTrue(got[0]["ok"], got[0])
            self.assertEqual(got[0]["text"], "穿透成功♪")
            self.assertEqual(seen_timeouts, [1.25])

            # 3) patch desktop_connection.ROOT 穿透 Bridge.start()
            fake_bot = root / "fake_bot"
            (fake_bot / ".venv" / "Scripts").mkdir(parents=True)
            (fake_bot / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
            (fake_bot / "miku_bot").mkdir()
            fake_root = root / "patched_root"
            fake_root.mkdir()
            store.settings["bot_root"] = str(fake_bot)
            captured_args = {}

            class _FakeQProcess:
                NotRunning = 0

                def __init__(self, _parent=None):
                    self.started = SimpleNamespace(connect=lambda cb: None)
                    self.readyReadStandardOutput = SimpleNamespace(connect=lambda cb: None)
                    self.readyReadStandardError = SimpleNamespace(connect=lambda cb: None)
                    self.finished = SimpleNamespace(connect=lambda cb: None)
                    self.errorOccurred = SimpleNamespace(connect=lambda cb: None)

                def state(self):
                    return 0

                def setProgram(self, p):
                    captured_args["program"] = p

                def setArguments(self, a):
                    captured_args["args"] = list(a)

                def setWorkingDirectory(self, d):
                    captured_args["cwd"] = d

                def setProcessEnvironment(self, _e):
                    pass

                def start(self):
                    pass

                def kill(self):
                    pass

            with patch.object(desktop_connection, "ROOT", fake_root), \
                 patch.object(desktop_connection, "QProcess", _FakeQProcess):
                bridge.process = None
                self.assertTrue(bridge.start())
                bridge.process = None
            self.assertEqual(captured_args.get("cwd"), str(fake_root))
            self.assertIn(str(fake_root / "bridge.py"), captured_args.get("args", []))


if __name__ == "__main__":
    unittest.main()

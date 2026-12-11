"""Wave 1A 底座加固单元测试：app_paths、settings_store、native、screen_edge、hotkeys。"""
import ast
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QByteArray, QRect
from PySide6.QtWidgets import QApplication

import app_paths
import hotkeys
import native
import screen_edge
import settings_store
from settings_store import DEFAULTS, MUSIC_SOURCES, Store, protect_secret, unprotect_secret


class AppPathsTests(unittest.TestCase):
    def test_resolve_data_dir_uses_preferred_when_writable(self):
        with tempfile.TemporaryDirectory() as tmp:
            preferred = Path(tmp) / "portable_data"
            actual, fell_back = app_paths.resolve_data_dir(preferred)
            self.assertEqual(actual, preferred)
            self.assertFalse(fell_back)
            self.assertTrue(preferred.is_dir())
            # 确认写删探针文件已被清理干净
            self.assertEqual(list(preferred.iterdir()), [])

    def test_resolve_data_dir_falls_back_to_localappdata(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_local = Path(tmp) / "fake_localappdata"
            readonly_target = Path(tmp) / "readonly_program_files" / "data"
            real_probe = app_paths._probe_writable_dir

            def selective_probe(path: Path) -> bool:
                if path == readonly_target:
                    return False
                return real_probe(path)

            with patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local)}), \
                    patch.object(app_paths, "_probe_writable_dir", side_effect=selective_probe):
                actual, fell_back = app_paths.resolve_data_dir(readonly_target)
                self.assertTrue(fell_back)
                self.assertEqual(actual, fake_local / "MikuDesktop" / "data")
                self.assertTrue(actual.is_dir())

    def test_resolve_data_dir_falls_back_to_tempdir_when_localappdata_unwritable(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_local = Path(tmp) / "bad_local"
            fake_temp = Path(tmp) / "fake_temp"
            fake_temp.mkdir()
            readonly_target = Path(tmp) / "bad_preferred"
            real_probe = app_paths._probe_writable_dir

            def selective_probe(path: Path) -> bool:
                if path in (readonly_target, fake_local / "MikuDesktop" / "data"):
                    return False
                return real_probe(path)

            with patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local)}), \
                    patch.object(app_paths.tempfile, "gettempdir", return_value=str(fake_temp)), \
                    patch.object(app_paths, "_probe_writable_dir", side_effect=selective_probe):
                actual, fell_back = app_paths.resolve_data_dir(readonly_target)
                self.assertTrue(fell_back)
                self.assertEqual(actual, fake_temp / "MikuDesktop" / "data")
                self.assertTrue(actual.is_dir())

    def test_write_startup_error_log_primary_fallback_and_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            fake_temp = Path(tmp) / "temp"
            fake_temp.mkdir()

            # 1. 首选路径正常写入
            written = app_paths.write_startup_error_log(root, "boom-1")
            self.assertEqual(written, root / "data" / "startup-error.log")
            self.assertEqual(written.read_text(encoding="utf-8"), "boom-1")

            # 2. 首选目录失败时回退到临时目录
            orig_write_text = Path.write_text

            def fail_primary(self_path, data, *args, **kwargs):
                if self_path == root / "data" / "startup-error.log":
                    raise PermissionError("read-only")
                return orig_write_text(self_path, data, *args, **kwargs)

            with patch.object(app_paths.tempfile, "gettempdir", return_value=str(fake_temp)), \
                    patch.object(Path, "write_text", autospec=True, side_effect=fail_primary):
                fallback = app_paths.write_startup_error_log(root, "boom-2")
                self.assertEqual(fallback, fake_temp / "MikuDesktop-startup-error.log")
                self.assertEqual(fallback.read_text(encoding="utf-8"), "boom-2")

            # 3. 全部不可写时返回 None 且绝不抛出异常
            with patch.object(app_paths.tempfile, "gettempdir", return_value=str(fake_temp)), \
                    patch.object(Path, "write_text", side_effect=PermissionError("all denied")):
                none_result = app_paths.write_startup_error_log(root, "boom-3")
                self.assertIsNone(none_result)


class SettingsStoreWave1Tests(unittest.TestCase):
    def test_new_defaults_and_type_validation(self):
        self.assertEqual(
            MUSIC_SOURCES,
            {"all": "全部主流播放器（SMTC 通用）", "qq": "仅 QQ 音乐"},
        )
        self.assertEqual(DEFAULTS["music_source"], "all")
        self.assertIs(DEFAULTS["ambient_keep_in_fullscreen"], True)
        self.assertIs(DEFAULTS["api_stream"], True)
        self.assertIs(DEFAULTS["onboarding_done"], False)

        with tempfile.TemporaryDirectory() as tmp:
            # 非法类型回退默认
            (Path(tmp) / "settings.json").write_text(
                json.dumps({
                    "music_source": "unknown_player",
                    "ambient_keep_in_fullscreen": "yes",
                    "api_stream": 1,
                    "onboarding_done": "true",
                }),
                encoding="utf-8",
            )
            store = Store(tmp)
            self.assertEqual(store.settings["music_source"], "all")
            self.assertIs(store.settings["ambient_keep_in_fullscreen"], True)
            self.assertIs(store.settings["api_stream"], True)
            self.assertIs(store.settings["onboarding_done"], False)

            # 合法值保留并持久化
            store.settings.update(
                music_source="qq",
                ambient_keep_in_fullscreen=False,
                api_stream=False,
                onboarding_done=True,
            )
            store.save_settings()
            reloaded = Store(tmp)
            self.assertEqual(reloaded.settings["music_source"], "qq")
            self.assertIs(reloaded.settings["ambient_keep_in_fullscreen"], False)
            self.assertIs(reloaded.settings["api_stream"], False)
            self.assertIs(reloaded.settings["onboarding_done"], True)

    def test_dpapi_secret_protection_and_store_transparent_encryption(self):
        secret = "sk-miku-测试密钥-2026!@#"
        self.assertEqual(protect_secret(""), "")
        self.assertEqual(unprotect_secret(""), "")
        self.assertEqual(unprotect_secret("sk-legacy-plain"), "sk-legacy-plain")
        self.assertEqual(unprotect_secret("dpapi:!!!invalid-b64!!!"), "dpapi:!!!invalid-b64!!!")

        if os.name == "nt":
            protected = protect_secret(secret)
            self.assertTrue(protected.startswith("dpapi:"))
            self.assertNotIn(secret, protected)
            # 幂等保护，避免二次加密
            self.assertEqual(protect_secret(protected), protected)
            self.assertEqual(unprotect_secret(protected), secret)

        # 非 Windows 下优雅降级返回原文
        with patch.object(settings_store, "_IS_WINDOWS", False):
            self.assertEqual(protect_secret(secret), secret)
            self.assertEqual(unprotect_secret("dpapi:abc"), "dpapi:abc")

        with tempfile.TemporaryDirectory() as tmp:
            # 1. 兼容旧明文 settings.json 无缝读取
            (Path(tmp) / "settings.json").write_text(
                json.dumps({"api_key": secret}),
                encoding="utf-8",
            )
            store = Store(tmp)
            self.assertEqual(store.settings["api_key"], secret)

            # 2. 保存后磁盘密文、内存保持明文不变
            store.save_settings()
            self.assertEqual(store.settings["api_key"], secret)
            raw_disk = json.loads((Path(tmp) / "settings.json").read_text(encoding="utf-8"))
            if os.name == "nt":
                self.assertTrue(raw_disk["api_key"].startswith("dpapi:"))
                self.assertNotIn(secret, raw_disk["api_key"])

            # 3. 再次加载自动解密回明文
            reloaded = Store(tmp)
            self.assertEqual(reloaded.settings["api_key"], secret)

            # 4. 空 api_key 落盘仍为空字符串
            reloaded.settings["api_key"] = ""
            reloaded.save_settings()
            raw_empty = json.loads((Path(tmp) / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(raw_empty["api_key"], "")

    def test_utf8_sig_bom_loading_for_settings_and_companion_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "settings.json").write_bytes(
                "\ufeff".encode("utf-8") + json.dumps({"size": 310, "music_source": "qq"}).encode("utf-8")
            )
            (root / "companion_state.json").write_bytes(
                "\ufeff".encode("utf-8") + json.dumps({"welcomed": True, "last_greeting_text": "早安呀"}).encode("utf-8")
            )
            store = Store(root)
            self.assertIsNone(store.recovered_corrupt_path)
            self.assertEqual(store.settings["size"], 310)
            self.assertEqual(store.settings["music_source"], "qq")
            self.assertEqual(store.companion_state.get("welcomed"), True)
            self.assertEqual(store.companion_state.get("last_greeting_text"), "早安呀")

    def test_corrupt_and_non_dict_settings_are_backed_up_without_overwriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. JSON 语法损坏
            (root / "settings.json").write_text("{not valid json", encoding="utf-8")
            store1 = Store(root)
            self.assertIsNotNone(store1.recovered_corrupt_path)
            self.assertTrue(store1.recovered_corrupt_path.is_file())
            self.assertRegex(
                store1.recovered_corrupt_path.name,
                r"^settings\.json\.corrupt\.\d{8}-\d{6}(\.\d+)?\.bak$",
            )
            self.assertEqual(store1.recovered_corrupt_path.read_text(encoding="utf-8"), "{not valid json")
            self.assertEqual(store1.settings["size"], DEFAULTS["size"])

            # 2. 合法 JSON 但根对象不是 dict，且同秒二次损坏不覆盖前一份备份
            (root / "settings.json").write_text("[1, 2, 3]", encoding="utf-8")
            store2 = Store(root)
            self.assertIsNotNone(store2.recovered_corrupt_path)
            self.assertNotEqual(store2.recovered_corrupt_path, store1.recovered_corrupt_path)
            self.assertEqual(store1.recovered_corrupt_path.read_text(encoding="utf-8"), "{not valid json")
            self.assertEqual(store2.recovered_corrupt_path.read_text(encoding="utf-8"), "[1, 2, 3]")

    def test_atomic_write_fsync_retries_permission_error_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root)
            real_replace = settings_store.os.replace
            attempts = {"count": 0}

            def flaky_replace(src, dst):
                attempts["count"] += 1
                if attempts["count"] <= 3:
                    raise PermissionError("locked by antivirus")
                return real_replace(src, dst)

            with patch.object(settings_store.os, "fsync", wraps=os.fsync) as mock_fsync, \
                    patch.object(settings_store.os, "replace", side_effect=flaky_replace), \
                    patch.object(settings_store.time, "sleep") as mock_sleep:
                store.write("settings.json", {"size": 300})
                self.assertEqual(attempts["count"], 4)
                self.assertEqual(mock_sleep.call_count, 3)
                mock_fsync.assert_called_once()
                self.assertEqual(json.loads((root / "settings.json").read_text("utf-8"))["size"], 300)
                self.assertEqual(list(root.glob("*.tmp")), [])

            # 超过 5 次重试后仍失败时抛出 PermissionError 并清理残留 .tmp
            with patch.object(settings_store.os, "replace", side_effect=PermissionError("permanently locked")), \
                    patch.object(settings_store.time, "sleep") as mock_sleep:
                with self.assertRaises(PermissionError):
                    store.write("settings.json", {"size": 320})
                self.assertEqual(mock_sleep.call_count, 5)
                self.assertEqual(list(root.glob("*.tmp")), [])


class NativeWave1Tests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows ctypes 签名验证")
    def test_ctypes_signatures_and_no_switch_desktop(self):
        required_user32 = (
            "GetLastInputInfo",
            "GetMonitorInfoW",
            "CloseDesktop",
            "GetUserObjectInformationW",
            "RegisterHotKey",
            "UnregisterHotKey",
            "GetWindowLongW",
            "IsZoomed",
            "GetForegroundWindow",
            "GetWindowRect",
            "GetClassNameW",
        )
        for name in required_user32:
            fn = getattr(native.user32, name)
            self.assertIsNotNone(fn.argtypes, msg=f"user32.{name} 缺少 argtypes")
            self.assertIsNotNone(fn.restype, msg=f"user32.{name} 缺少 restype")

        self.assertIsNotNone(native.kernel32.GetTickCount.argtypes)
        self.assertIsNotNone(native.kernel32.GetTickCount.restype)
        self.assertIsNotNone(native.dwmapi)
        self.assertIsNotNone(native.dwmapi.DwmGetWindowAttribute.argtypes)
        self.assertIsNotNone(native.dwmapi.DwmGetWindowAttribute.restype)
        # 确认整个 native.py 的 AST 中不再引用或调用 SwitchDesktop
        tree = ast.parse(Path(native.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "SwitchDesktop")
            elif isinstance(node, ast.Name):
                self.assertNotEqual(node.id, "SwitchDesktop")
        # 真实 Windows 桌面只读探测不应报错
        self.assertIsInstance(native.desktop_locked(), bool)

    def test_desktop_locked_readonly_open_and_uoi_name(self):
        closed = []
        opened_flags = []

        def make_api(handle, desktop_name, uoi_ok=True):
            def open_input(_flags, _inherit, access):
                opened_flags.append(access)
                return handle

            def get_uoi(h, index, buf_ptr, size, needed_ptr):
                self.assertEqual(h, handle)
                self.assertEqual(index, 2)
                if not uoi_ok:
                    return 0
                raw = ctypes.cast(buf_ptr, ctypes.POINTER(ctypes.c_wchar))
                for i, ch in enumerate(desktop_name + "\0"):
                    raw[i] = ch
                return 1

            return SimpleNamespace(
                OpenInputDesktop=open_input,
                GetUserObjectInformationW=get_uoi,
                CloseDesktop=lambda h: closed.append(h) or 1,
            )

        # 1. 打开桌面失败（锁屏/UAC）-> True
        api_denied = make_api(0, "")
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api_denied, create=True):
            self.assertTrue(native.desktop_locked())
            self.assertEqual(opened_flags[-1], 0x0001)

        # 2. 桌面名为 Default（大小写不敏感）-> False 且关闭句柄
        api_default = make_api(42, "Default")
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api_default, create=True):
            self.assertFalse(native.desktop_locked())
            self.assertEqual(closed[-1], 42)

        # 3. 桌面名为 Winlogon -> True 且关闭句柄
        api_lock = make_api(43, "Winlogon")
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api_lock, create=True):
            self.assertTrue(native.desktop_locked())
            self.assertEqual(closed[-1], 43)

        # 4. GetUserObjectInformationW 失败 -> True 且关闭句柄
        api_err = make_api(44, "Default", uoi_ok=False)
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api_err, create=True):
            self.assertTrue(native.desktop_locked())
            self.assertEqual(closed[-1], 44)

    def test_fullscreen_foreground_dwm_and_maximized_caption_filter(self):
        def make_mocks(*, dwm_hr=0, dwm_rect=(0, 0, 1920, 1080), win_rect=(0, 0, 1920, 1080),
                       mon_rect=(0, 0, 1920, 1080), zoomed=False, style=0):
            def fill_rect(ptr, coords):
                r = ptr._obj
                r.left, r.top, r.right, r.bottom = coords

            def dwm_get(hwnd, attr, ptr, size):
                self.assertEqual(attr, 9)
                if dwm_hr == 0:
                    fill_rect(ptr, dwm_rect)
                return dwm_hr

            def get_win_rect(hwnd, ptr):
                fill_rect(ptr, win_rect)
                return True

            def get_mon_info(mon, ptr):
                info = ptr._obj
                info.rcMonitor.left, info.rcMonitor.top, info.rcMonitor.right, info.rcMonitor.bottom = mon_rect
                info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom = mon_rect
                return True

            fake_user32 = SimpleNamespace(
                GetForegroundWindow=lambda: 2001,
                GetClassNameW=lambda h, buf, n: setattr(buf, "value", "Chrome_WidgetWin_1"),
                MonitorFromWindow=lambda h, f: 100,
                GetWindowRect=get_win_rect,
                GetMonitorInfoW=get_mon_info,
                IsZoomed=lambda h: zoomed,
                GetWindowLongW=lambda h, idx: style,
            )
            fake_dwmapi = SimpleNamespace(DwmGetWindowAttribute=dwm_get)
            return fake_user32, fake_dwmapi

        # 1. 真无边框全屏（无 WS_CAPTION）-> True
        u32, dwm = make_mocks(dwm_rect=(0, 0, 1920, 1080), zoomed=False, style=0x16000000)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            self.assertTrue(native.fullscreen_foreground())

        # 2. 自动隐藏任务栏下的常规最大化窗口（IsZoomed=True 且有 WS_CAPTION）-> False
        u32, dwm = make_mocks(dwm_rect=(0, 0, 1920, 1080), zoomed=True, style=0x16CF0000)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            self.assertFalse(native.fullscreen_foreground())

        # 3. 仅带 WS_BORDER (0x00800000) 的无边框全屏即使 IsZoomed=True 仍判为全屏 -> True
        u32, dwm = make_mocks(dwm_rect=(0, 0, 1920, 1080), zoomed=True, style=0x00800000)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            self.assertTrue(native.fullscreen_foreground())

        # 4. 带 WS_CAPTION 但标题栏推到屏幕外（伪全屏）-> True
        u32, dwm = make_mocks(dwm_rect=(0, -32, 1920, 1080), zoomed=True, style=0x16CF0000)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            self.assertTrue(native.fullscreen_foreground())

        # 5. DWM 返回失败时自动回退到 GetWindowRect
        u32, dwm = make_mocks(dwm_hr=-1, dwm_rect=(10, 10, 100, 100), win_rect=(0, 0, 1920, 1080), zoomed=False, style=0)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            self.assertTrue(native.fullscreen_foreground())

    def test_voice_player_thread_affinity_async_generation_and_timeout_cancellation(self):
        import native_audio

        decoded_events = []
        played_events = []
        decode_gate = threading.Event()
        decode_entered = threading.Event()
        block_decode_for = {"seconds": 0.0}
        sample_clip = native_audio.PcmClip(
            pcm=b"\x00\x00" * 320,
            sample_rate=16000,
            channels=1,
            sampwidth=2,
            duration=2.5,
            envelope=(0.0,) * 75,
        )

        def fake_decode(path, *, format_hint="", envelope_cache=None):
            name = str(path)
            decoded_events.append((threading.current_thread().ident, name))
            decode_entered.set()
            if block_decode_for["seconds"] > 0:
                time.sleep(block_decode_for["seconds"])
            decode_gate.wait(timeout=2.0)
            return sample_clip

        def fake_play_stream_from(self_backend, first_item, slots):
            gen = first_item.gen
            if self_backend._is_stale(gen):
                self_backend._notify_item_outcome(first_item, False, 0.0)
                return
            clip = self_backend._resolve_item_clip(first_item)
            if self_backend._is_stale(gen) or clip is None:
                self_backend._notify_item_outcome(first_item, False, 0.0)
                return
            with self_backend._lock:
                self_backend._duration = clip.duration
            played_events.append((threading.current_thread().ident, gen, str(first_item.payload)))
            self_backend._notify_item_outcome(first_item, True, clip.duration)

        decode_gate.set()

        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native_audio, "decode_audio_to_pcm", side_effect=fake_decode), \
                patch.object(native_audio.NativeAudioPlayer, "_play_stream_from", fake_play_stream_from):
            player = native.VoicePlayer(alias_prefix="test_v_")
            try:
                worker_tid = player._backend._thread.ident
                self.assertNotEqual(worker_tid, threading.current_thread().ident)
                # 兼容存根不再调用 MCI，直接返回 1
                self.assertEqual(player.command("status " + player.alias + " mode"), 1)

                # 1. play_async 零阻塞，在后台 worker 线程解码播放并回调 on_result(ok, duration)
                done = threading.Event()
                got = []
                queued = player.play_async("a.mp3", 80, on_result=lambda ok, dur: (got.append((ok, dur)), done.set()))
                self.assertTrue(queued)
                self.assertTrue(done.wait(timeout=1.5))
                self.assertEqual(got, [(True, 2.5)])
                self.assertAlmostEqual(player.duration_seconds(), 2.5, places=3)
                self.assertEqual(decoded_events[-1][0], worker_tid)
                self.assertEqual(played_events[-1][0], worker_tid)

                # 2. 排队期间新 play_async() 取代旧请求，丢弃过时项且仅播放最新项
                decoded_events.clear()
                played_events.clear()
                decode_gate.clear()
                decode_entered.clear()
                stale_cb = []
                fresh_cb = []
                fresh_done = threading.Event()

                player.play_async("first.mp3", 50, on_result=lambda ok, dur: stale_cb.append(("first", ok)))
                self.assertTrue(decode_entered.wait(timeout=1.0))
                player.play_async("second.mp3", 50, on_result=lambda ok, dur: stale_cb.append(("second", ok)))
                player.play_async("third.mp3", 70, on_result=lambda ok, dur: (fresh_cb.append((ok, dur)), fresh_done.set()))
                decode_gate.set()
                self.assertTrue(fresh_done.wait(timeout=1.5))
                self.assertEqual(stale_cb, [])
                self.assertEqual(fresh_cb, [(True, 2.5)])
                names = [name for _, name in decoded_events]
                self.assertFalse(any("second.mp3" in n for n in names))
                self.assertEqual([p[2] for p in played_events], ["third.mp3"])

                # 3. 同步 play() 超时返回 False 并递增代数丢弃幽灵发声
                decoded_events.clear()
                played_events.clear()
                decode_entered.clear()
                block_decode_for["seconds"] = 1.75
                t0 = time.monotonic()
                ok = player.play("slow.mp3", 60)
                elapsed = time.monotonic() - t0
                self.assertFalse(ok)
                self.assertLess(elapsed, 1.9)
                self.assertEqual(player.duration_seconds(), 0.0)
                block_decode_for["seconds"] = 0.0
                time.sleep(0.35)
                self.assertEqual(played_events, [])
            finally:
                decode_gate.set()
                player.close()


class ScreenEdgeWave1Tests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows screen_edge ctypes 缓存验证")
    def test_module_level_user32_and_monitor_info_cached(self):
        self.assertTrue(issubclass(screen_edge._MonitorInfoEx, ctypes.Structure))
        api1 = screen_edge._get_user32()
        api2 = screen_edge._get_user32()
        self.assertIs(api1, api2)
        self.assertIs(api1, screen_edge._USER32)
        for name in ("FindWindowExW", "MonitorFromWindow", "GetMonitorInfoW", "GetWindowRect", "IsWindowVisible"):
            fn = getattr(api1, name)
            self.assertIsNotNone(fn.argtypes, msg=f"screen_edge user32.{name} 缺少 argtypes")
            self.assertIsNotNone(fn.restype, msg=f"screen_edge user32.{name} 缺少 restype")

    def test_taskbar_rect_uses_cached_api(self):
        screen = SimpleNamespace(geometry=lambda: QRect(0, 0, 1920, 1080), name=lambda: r"\\.\DISPLAY1")
        calls = {"find": 0}

        def find_win(parent, after, cls, title):
            calls["find"] += 1
            if cls == "Shell_TrayWnd" and after is None:
                return 555
            return 0

        def get_mon_info(mon, ptr):
            info = ptr._obj
            info.monitor.left, info.monitor.top, info.monitor.right, info.monitor.bottom = 0, 0, 1920, 1080
            info.device = r"\\.\DISPLAY1"
            return 1

        def get_win_rect(hwnd, ptr):
            r = ptr._obj
            r.left, r.top, r.right, r.bottom = 0, 1032, 1920, 1080
            return 1

        fake_api = SimpleNamespace(
            FindWindowExW=find_win,
            MonitorFromWindow=lambda h, f: 1,
            IsWindowVisible=lambda h: 1,
            GetMonitorInfoW=get_mon_info,
            GetWindowRect=get_win_rect,
        )
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(screen_edge, "_get_user32", return_value=fake_api):
            rect = screen_edge.taskbar_rect(screen)
            self.assertEqual(rect, QRect(0, 1032, 1920, 48))


class HotkeysWave1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_native_event_filter_event_type_and_closed_guard(self):
        triggered = []
        fake_user32 = SimpleNamespace(
            RegisterHotKey=lambda hwnd, ident, mods, vk: 1,
            UnregisterHotKey=lambda hwnd, ident: 1,
        )
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", fake_user32, create=True):
            hk = hotkeys.HotkeyFilter()
            statuses = hk.reconfigure({"chat": ("Ctrl+Alt+M", lambda: triggered.append("chat"))})
            self.assertTrue(statuses["chat"][0])
            self.assertFalse(hk._closed)

            # 1. 非法 event_type 不解引用 message（传入非法地址也不会崩）
            self.assertEqual(hk.nativeEventFilter(b"xcb_generic_event_t", 0xDEADBEEF), (False, 0))
            self.assertEqual(hk.nativeEventFilter(QByteArray(b"other_msg"), 0xDEADBEEF), (False, 0))

            # 2. 合法 event_type（QByteArray / bytes 均支持）正常触发回调
            msg = wintypes.MSG()
            msg.message = 0x0312
            msg.wParam = hk.BASE_ID
            for ev_type in (QByteArray(b"windows_generic_MSG"), b"windows_dispatcher_MSG"):
                handled, res = hk.nativeEventFilter(ev_type, ctypes.addressof(msg))
                self.assertEqual((handled, res), (True, 0))
            self.app.processEvents()
            self.assertEqual(triggered, ["chat", "chat"])

            # 3. 投递后尚未执行即 close()，旧回调不会执行
            triggered.clear()
            handled, _ = hk.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
            self.assertTrue(handled)
            hk.close()
            self.assertTrue(hk._closed)
            self.app.processEvents()
            self.assertEqual(triggered, [])

            # 4. close() 之后永不投递 QTimer.singleShot（即便手工残留 _callbacks）
            hk._callbacks[hk.BASE_ID] = lambda: triggered.append("should_not_run")
            with patch.object(hotkeys.QTimer, "singleShot") as mock_shot:
                self.assertEqual(
                    hk.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg)),
                    (False, 0),
                )
                mock_shot.assert_not_called()

            # 5. reconfigure() 复位 _closed 为 False 并恢复工作
            hk.reconfigure({"chat": ("Ctrl+Alt+M", lambda: triggered.append("reconfigured"))})
            self.assertFalse(hk._closed)
            self.assertEqual(
                hk.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg)),
                (True, 0),
            )
            self.app.processEvents()
            self.assertEqual(triggered, ["reconfigured"])
            hk.close()


if __name__ == "__main__":
    unittest.main()

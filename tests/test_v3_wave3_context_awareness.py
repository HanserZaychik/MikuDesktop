"""MikuDesktop v3.0 Wave 3C 单元测试：隐私安全「场景知觉」与专注模式「键鼠节奏伴读」。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import context_awareness as ca
from context_awareness import (
    CONTEXT_AWARENESS_CONSENT_TEXT,
    CONTEXT_AWARENESS_CONSENT_TITLE,
    PROCESS_QUERY_LIMITED_INFORMATION,
    SCENE_LABELS,
    CompanionCue,
    ContextAwarenessMonitor,
    FocusTypingRhythmTracker,
    classify_process_name,
    poll_controller_context_and_companion,
    read_foreground_process_basename,
)
from agenda import Agenda
from desktop_state import ACTIVITY_SCENES, DesktopState, summary_text
from settings_store import DEFAULTS, Store

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QRect
    from PySide6.QtGui import QFont, QImage
    from PySide6.QtWidgets import QApplication, QMessageBox, QScrollArea
    import chat_panel
    from focus_performance import FocusPerformance
    import main
    from pet_skin_pipeline import PetSkinPipeline
    from rig import PuppetRenderer
    from settings_widgets import NoWheelEventFilter


FORBIDDEN_SENSITIVE_APIS = (
    "GetWindowTextW",
    "GetWindowTextA",
    "InternalGetWindowText",
    "SetWindowsHookEx",
    "WH_KEYBOARD_LL",
    "WH_MOUSE_LL",
    "GetAsyncKeyState",
)


def _rgba_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


class ContextAwarenessPrivacyAndCoreTests(unittest.TestCase):
    """隐私红线静态双审计、白名单映射、句柄释放与内存监测器状态机测试。"""

    def test_context_awareness_static_privacy_and_zero_sensitive_apis(self):
        src_path = ROOT / "context_awareness.py"
        src = src_path.read_text(encoding="utf-8")

        # 1) 全文正则强审计：严禁出现任何读标题/全局键鼠钩子/按键轮询敏感 API（含注释/字符串）
        for api in FORBIDDEN_SENSITIVE_APIS:
            self.assertIsNone(
                re.search(re.escape(api), src, flags=re.IGNORECASE),
                f"context_awareness.py 严禁出现敏感 API 标识: {api}",
            )

        # 2) AST 结构强审计：检查全部标识符、属性访问、字符串字面量与持久化模块
        tree = ast.parse(src)
        forbidden_lower = {name.lower() for name in FORBIDDEN_SENSITIVE_APIS}
        forbidden_io_modules = {"sqlite3", "shelve", "pickle"}
        forbidden_io_calls = {"open", "write_text", "write_bytes"}

        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id.lower(), forbidden_lower)
                self.assertNotIn(node.id, forbidden_io_calls)
            elif isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr.lower(), forbidden_lower)
                self.assertNotIn(node.attr, forbidden_io_calls)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                low = node.value.lower()
                for bad in forbidden_lower:
                    self.assertNotIn(bad, low, f"字符串常量不得引用敏感 API: {bad}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden_io_modules)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden_io_modules)

        # 3) 确认场景知觉采用只读 PROCESS_QUERY_LIMITED_INFORMATION (0x1000)
        self.assertEqual(PROCESS_QUERY_LIMITED_INFORMATION, 0x1000)

    def test_classify_process_name_whitelist_all_five_categories_and_rejects_unknown(self):
        self.assertEqual(
            SCENE_LABELS,
            {
                "coding": "写代码",
                "writing": "写文档或论文",
                "browsing": "浏览网页",
                "music": "听音乐",
                "creative": "创作与设计",
            },
        )
        cases = (
            ("Code.exe", "coding"),
            (r"C:\Program Files\Microsoft VS Code\Code.exe", "coding"),
            ("C:/Users/me/AppData/Local/Cursor/cursor.exe", "coding"),
            ("pycharm64.exe", "coding"),
            ("MATLAB.exe", "coding"),
            ("trae.exe", "coding"),
            ("WINWORD.EXE", "writing"),
            (r"D:\Tools\TeXstudio\texstudio.exe", "writing"),
            ("zotero.exe", "writing"),
            ("SumatraPDF.exe", "writing"),
            ("msedge.exe", "browsing"),
            ("CHROME.EXE", "browsing"),
            ("firefox.exe", "browsing"),
            ("QQMusic.exe", "music"),
            ("cloudmusic.exe", "music"),
            ("spotify.exe", "music"),
            ("Photoshop.exe", "creative"),
            ("blender.exe", "creative"),
            ("obs64.exe", "creative"),
            ("SOLIDWORKS.exe", "creative"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(classify_process_name(raw), expected)

        # 未知进程名、私密软件名、空串或非字符串一律归 ""，绝不透出原名
        for unknown in (
            "wechat.exe",
            "keepassxc.exe",
            "private_bank_client.exe",
            r"C:\Secret\tax_2026.exe",
            "",
            "   ",
            None,
            12345,
        ):
            with self.subTest(unknown=unknown):
                self.assertEqual(classify_process_name(unknown), "")

    def test_read_foreground_process_basename_uses_limited_query_and_always_closes_handle(self):
        # 非 Windows 直接返回空串
        with patch.object(ca, "_IS_WINDOWS", False):
            self.assertEqual(read_foreground_process_basename(), "")

        # 模拟 Windows 只读查询成功路径：验证 0x1000 权限、剥离路径、小写化并 CloseHandle
        fake_user32 = MagicMock()
        fake_kernel32 = MagicMock()
        fake_user32.GetForegroundWindow.return_value = 999

        def _set_pid(_hwnd, pid_ptr):
            pid_ptr._obj.value = 4321
            return 1

        def _write_path(_handle, _flags, buf, size_ptr):
            text = r"C:\Program Files\Microsoft VS Code\Code.exe"
            buf.value = text
            size_ptr._obj.value = len(text)
            return 1

        fake_user32.GetWindowThreadProcessId.side_effect = _set_pid
        fake_kernel32.OpenProcess.return_value = 777
        fake_kernel32.QueryFullProcessImageNameW.side_effect = _write_path

        with patch.object(ca, "_IS_WINDOWS", True), \
                patch.object(ca, "_user32", fake_user32), \
                patch.object(ca, "_kernel32", fake_kernel32):
            self.assertEqual(read_foreground_process_basename(own_pid=1000), "code.exe")
            fake_kernel32.OpenProcess.assert_called_once_with(0x1000, False, 4321)
            fake_kernel32.CloseHandle.assert_called_once_with(777)

            # 属于自身进程时直接跳过，不 OpenProcess
            fake_kernel32.reset_mock()
            self.assertEqual(read_foreground_process_basename(own_pid=4321), "")
            fake_kernel32.OpenProcess.assert_not_called()

            # QueryFullProcessImageNameW 抛异常时 finally 仍必须调用 CloseHandle
            fake_kernel32.reset_mock()
            fake_kernel32.OpenProcess.return_value = 888
            fake_kernel32.QueryFullProcessImageNameW.side_effect = OSError("access denied")
            self.assertEqual(read_foreground_process_basename(own_pid=1000), "")
            fake_kernel32.CloseHandle.assert_called_once_with(888)

    def test_context_awareness_monitor_smoothing_throttle_disabled_clear_and_in_memory(self):
        reads = []
        current_app = ["code.exe"]

        def fake_reader():
            reads.append(current_app[0])
            return current_app[0]

        monitor = ContextAwarenessMonitor(reader=fake_reader)

        # 默认未开启：绝不调用 reader，强制返回 ""
        self.assertEqual(monitor.poll(10.0, enabled=False), "")
        self.assertEqual(reads, [])
        self.assertEqual(monitor.current_scene(False), "")

        # 首次采样 t=10s -> 处于待确认状态（避免 Alt+Tab 瞬切噪声）
        self.assertEqual(monitor.poll(10.0, enabled=True), "")
        self.assertEqual(len(reads), 1)

        # 4s 内节流：不触发二次读取
        self.assertEqual(monitor.poll(12.0, enabled=True), "")
        self.assertEqual(len(reads), 1)

        # t=14s 第 2 次同类别确认切换 -> "coding"
        self.assertEqual(monitor.poll(14.0, enabled=True), "coding")
        self.assertEqual(monitor.current_scene(True), "coding")
        self.assertEqual(monitor.current_scene(False), "")

        # Alt+Tab 瞬切到浏览器一次，然后回到 VS Code -> 不抖动
        current_app[0] = "msedge.exe"
        self.assertEqual(monitor.poll(18.0, enabled=True), "coding")
        current_app[0] = "code.exe"
        self.assertEqual(monitor.poll(22.0, enabled=True), "coding")

        # 切到未知软件连续 2 次 -> 归 ""，且对象内部绝不保留原始 .exe 名称
        current_app[0] = "super_secret_app.exe"
        self.assertEqual(monitor.poll(26.0, enabled=True), "coding")
        self.assertEqual(monitor.poll(30.0, enabled=True), "")
        for val in monitor.__dict__.values():
            if isinstance(val, str):
                self.assertNotIn(".exe", val.lower())

        # 再次稳定到写文档，然后关闭开关 -> 立刻清空内部缓存
        current_app[0] = "winword.exe"
        monitor.poll(34.0, enabled=True)
        self.assertEqual(monitor.poll(38.0, enabled=True), "writing")
        self.assertEqual(monitor.poll(40.0, enabled=False), "")
        self.assertEqual(monitor.current_scene(True), "")

    def test_desktop_state_activity_scene_strict_whitelist(self):
        self.assertEqual(ACTIVITY_SCENES, SCENE_LABELS)
        with tempfile.TemporaryDirectory() as root:
            state = DesktopState()
            agenda = Agenda(root)
            wall = datetime(2026, 11, 20, 14, 0)

            for key, label in ACTIVITY_SCENES.items():
                snap = state.snapshot(10.0, wall, "normal", "paused", "", agenda, activity_scene=key)
                self.assertEqual(snap.get("activity_scene"), key)
                facts = json.loads(summary_text({"desktop": snap}))
                self.assertEqual(facts.get("当前专注场景"), label)

            # 非法字符串、原始 .exe 名、字典等在 snapshot 与 summary_text 两层均被彻底屏蔽
            for bad in ("code.exe", "秘密文档 - Word", "unknown_scene", "", {"exe": "chrome.exe"}, ["coding"]):
                snap = state.snapshot(10.0, wall, "normal", "paused", "", agenda, activity_scene=bad)
                self.assertNotIn("activity_scene", snap)
                injected = dict(snap, activity_scene=bad)
                rendered = summary_text({"desktop": injected})
                facts = json.loads(rendered) if rendered else {}
                self.assertNotIn("当前专注场景", facts)
                self.assertNotIn("code.exe", rendered)
                self.assertNotIn("秘密文档", rendered)

    def test_focus_typing_rhythm_tracker_lifecycle_pause_cooldown_and_reset(self):
        idle_val = [0.5]
        tracker = FocusTypingRhythmTracker(
            idle_reader=lambda: idle_val[0],
            rng=random.Random(7),
        )

        # 持续活跃输入（idle <= 3.5s）在 40–85s 内必触发首次 "nod" 呼应
        first_cue = None
        first_at = None
        for sec in range(0, 90):
            cue = tracker.poll(float(sec), in_focus=True, enabled=True)
            if cue is not None:
                first_cue = cue
                first_at = float(sec)
                break
        self.assertIsNotNone(first_cue)
        self.assertIsInstance(first_cue, CompanionCue)
        self.assertEqual(first_cue.kind, "nod")
        self.assertAlmostEqual(first_cue.duration, 1.2)
        self.assertGreaterEqual(first_at, 40.0)
        self.assertLessEqual(first_at, 85.0)

        # active_cue 在呼应时长内返回 progress ∈ [0, 1]，超时后返回 None
        mid = tracker.active_cue(first_at + 0.6)
        self.assertIsNotNone(mid)
        self.assertEqual(mid[0], "nod")
        self.assertAlmostEqual(mid[1], 0.5, places=3)
        self.assertIsNone(tracker.active_cue(first_at + 1.25))

        # 停顿 > 12s 必须将连续活跃时长归零重计
        t = first_at + 2.0
        for _ in range(25):
            tracker.poll(t, in_focus=True, enabled=True)
            t += 1.0
        self.assertGreaterEqual(tracker.active_streak, 20.0)
        idle_val[0] = 13.0
        tracker.poll(t, in_focus=True, enabled=True)
        self.assertEqual(tracker.active_streak, 0.0)

        # 恢复活跃输入后，冷却 >= 45s 过完并达阈值时交替触发 "page_turn" (1.8s)
        idle_val[0] = 0.3
        second_cue = None
        second_at = None
        for _ in range(100):
            t += 1.0
            cue = tracker.poll(t, in_focus=True, enabled=True)
            if cue is not None:
                second_cue = cue
                second_at = t
                break
        self.assertIsNotNone(second_cue)
        self.assertEqual(second_cue.kind, "page_turn")
        self.assertAlmostEqual(second_cue.duration, 1.8)
        self.assertGreaterEqual(second_at - first_at, 45.0)
        self.assertIsNotNone(tracker.active_cue(second_at + 0.9))

        # 退出专注或关闭开关时立即清空当前呼应与累计时长
        self.assertIsNone(tracker.poll(second_at + 1.0, in_focus=False, enabled=True))
        self.assertIsNone(tracker.active_cue(second_at + 1.0))
        self.assertEqual(tracker.active_streak, 0.0)

        # 验证短阈值下仍严格受 45s 冷却约束
        fast_tracker = FocusTypingRhythmTracker(
            idle_reader=lambda: 0.2,
            min_streak_seconds=5.0,
            max_streak_seconds=5.0,
            cooldown_seconds=45.0,
        )
        fires = []
        for sec in range(0, 60):
            c = fast_tracker.poll(float(sec), in_focus=True, enabled=True)
            if c is not None:
                fires.append((sec, c.kind))
        self.assertEqual(len(fires), 2)
        self.assertEqual(fires[0][1], "nod")
        self.assertEqual(fires[1][1], "page_turn")
        self.assertGreaterEqual(fires[1][0] - fires[0][0], 45)

        # enabled=False 立即清空
        self.assertIsNone(fast_tracker.poll(float(fires[1][0] + 0.5), in_focus=True, enabled=False))
        self.assertIsNone(fast_tracker.active_cue(float(fires[1][0] + 0.5)))

    def test_settings_store_defaults_and_validation(self):
        self.assertIs(DEFAULTS["context_awareness"], False)
        self.assertIs(DEFAULTS["focus_typing_companion"], True)

        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            self.assertIs(store.settings["context_awareness"], False)
            self.assertIs(store.settings["focus_typing_companion"], True)

            # 损坏的非布尔类型应安全回落默认值
            (Path(root) / "settings.json").write_text(
                json.dumps({"context_awareness": "yes", "focus_typing_companion": 123}),
                encoding="utf-8",
            )
            reloaded = Store(root)
            self.assertIs(reloaded.settings["context_awareness"], False)
            self.assertIs(reloaded.settings["focus_typing_companion"], True)

            # 正常布尔值可持久化往返
            reloaded.settings["context_awareness"] = True
            reloaded.settings["focus_typing_companion"] = False
            reloaded.save_settings()
            again = Store(root)
            self.assertIs(again.settings["context_awareness"], True)
            self.assertIs(again.settings["focus_typing_companion"], False)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class ContextAwarenessQtAndIntegrationTests(unittest.TestCase):
    """FocusPerformance 呼应渲染、PetSkinPipeline 零回归透传、权限弹窗 UI 与冷启动回归测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)
        cls.app.setFont(QFont("Microsoft YaHei UI", 10))
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w3c-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self._controllers = []

    def tearDown(self):
        for c in reversed(self._controllers):
            c.shutdown()
            for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
        self._controllers.clear()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def _make_controller(self):
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        c.tick_timer.stop()
        c.pet.timer.stop()
        self._controllers.append(c)
        return c

    def test_focus_performance_companion_cue_renders_nod_and_page_turn_and_invalidates_cache(self):
        study = FocusPerformance(self.assets, puppet=self.puppet)
        # t=1.0 时远离默认翻页周期（FIRST_TURN=4.3），书页静止
        base = study.render(512, 1.0, dpr=1.0, quant_px=0.45)
        nod_img = study.render(512, 1.0, dpr=1.0, quant_px=0.45, companion_cue=("nod", 0.5))
        self.assertIsNot(base, nod_img, "nod 呼应必须使静帧缓存失效")
        head_rect = QRect(160, 80, 200, 190)
        self.assertNotEqual(
            _rgba_bytes(base.copy(head_rect)),
            _rgba_bytes(nod_img.copy(head_rect)),
            "nod 呼应应产生柔和点头与微笑变化",
        )

        page_img = study.render(512, 1.0, dpr=1.0, quant_px=0.45, companion_cue=("page_turn", 0.5))
        self.assertIsNot(nod_img, page_img)
        book_rect = QRect(210, 290, 170, 90)
        self.assertNotEqual(
            _rgba_bytes(base.copy(book_rect)),
            _rgba_bytes(page_img.copy(book_rect)),
            "page_turn 呼应应触发书桌轻柔翻页",
        )

        # 休息态（on_break=True）不叠加伴读呼应
        study.clear_buffers()
        rest_base = study.render(512, 1.0, dpr=1.0, on_break=True)
        rest_cue = study.render(512, 1.0, dpr=1.0, on_break=True, companion_cue=("nod", 0.5))
        self.assertEqual(_rgba_bytes(rest_base), _rgba_bytes(rest_cue))

    def test_skin_pipeline_passes_companion_cue_only_when_active_with_typeerror_fallback(self):
        captured = []

        class _SpyStage:
            def render(self, size, elapsed, **kwargs):
                captured.append(dict(kwargs))
                return QImage(16, 16, QImage.Format_ARGB32_Premultiplied)

        class _LegacyStage:
            def render(self, size, elapsed, dpr=1.0, *, lamp_on=False, on_break=False, speaking=False):
                captured.append({"legacy": True, "speaking": speaking})
                return QImage(16, 16, QImage.Format_ARGB32_Premultiplied)

        cue_value = [None]
        fake_tracker = SimpleNamespace(active_cue=lambda _now: cue_value[0])
        fake_settings = {"focus_typing_companion": True}
        fake_controller = SimpleNamespace(
            transition_kind="",
            active_mode="focus",
            activity_elapsed=lambda _now: 1.0,
            local_now=lambda: SimpleNamespace(hour=14),
            pomodoro=SimpleNamespace(phase="focus", waiting=False),
            voice_until=0.0,
            store=SimpleNamespace(settings=fake_settings),
            focus_companion=fake_tracker,
        )
        stage_box = [_SpyStage()]
        fake_pet = SimpleNamespace(
            controller=fake_controller,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            width=lambda: 270,
            devicePixelRatioF=lambda: 1.0,
            prepare_activity=lambda: stage_box[0],
            focus_lamp=False,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=self.assets)

        # 1) 无呼应时绝不传入 companion_cue（确保与既有 spy 签名 100% 一致）
        pipeline.activity_frame(10.0)
        self.assertNotIn("companion_cue", captured[-1])

        # 2) 有活跃呼应时透传 companion_cue
        cue_value[0] = ("nod", 0.4)
        pipeline.activity_frame(10.0)
        self.assertEqual(captured[-1].get("companion_cue"), ("nod", 0.4))

        # 3) 开关关闭或休息态时不传 companion_cue
        fake_settings["focus_typing_companion"] = False
        pipeline.activity_frame(10.0)
        self.assertNotIn("companion_cue", captured[-1])

        fake_settings["focus_typing_companion"] = True
        fake_controller.pomodoro.phase = "short_break"
        pipeline.activity_frame(10.0)
        self.assertNotIn("companion_cue", captured[-1])

        # 4) 旧式 stage.render 不接收 companion_cue 时优雅降级
        fake_controller.pomodoro.phase = "focus"
        stage_box[0] = _LegacyStage()
        pipeline.activity_frame(10.0, quant_px=0.45)
        self.assertTrue(captured[-1].get("legacy"))

    def test_chat_panel_consent_dialog_cancel_confirm_sync_clear_and_450x580_layout(self):
        c = self._make_controller()
        p = c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(0)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        # 默认勾选状态：场景知觉默认关闭，键鼠伴读默认开启
        self.assertFalse(p.context_awareness.isChecked())
        self.assertTrue(p.focus_typing_companion.isChecked())
        self.assertFalse(p.has_unsaved_settings())
        self.assertIsInstance(getattr(p, "_miku_no_wheel_filter", None), NoWheelEventFilter)

        # 1) 真实 QMessageBox 路径审计（点击「取消」自动回退 False 且不标脏）
        recorded_boxes = []

        class _FakeMessageBox:
            Information = QMessageBox.Information
            AcceptRole = QMessageBox.AcceptRole
            RejectRole = QMessageBox.RejectRole
            next_action = "cancel"

            def __init__(self, parent=None):
                self.parent = parent
                self.title = ""
                self.text = ""
                self.buttons = []
                self.default_btn = None
                self._clicked = None
                recorded_boxes.append(self)

            def setIcon(self, _icon):
                pass

            def setWindowTitle(self, title):
                self.title = title

            def setText(self, text):
                self.text = text

            def addButton(self, label, role):
                btn = SimpleNamespace(label=label, role=role)
                self.buttons.append(btn)
                return btn

            def setDefaultButton(self, btn):
                self.default_btn = btn

            def exec(self):
                want = "确认开启" if self.next_action == "confirm" else "取消"
                self._clicked = next(b for b in self.buttons if b.label == want)
                return 0

            def clickedButton(self):
                return self._clicked

        with patch.object(chat_panel, "QMessageBox", _FakeMessageBox):
            _FakeMessageBox.next_action = "cancel"
            p.context_awareness.click()
            self.assertEqual(len(recorded_boxes), 1)
            box = recorded_boxes[-1]
            self.assertEqual(box.title, CONTEXT_AWARENESS_CONSENT_TITLE)
            self.assertEqual(box.text, CONTEXT_AWARENESS_CONSENT_TEXT)
            self.assertIn("不读取", box.text)
            self.assertIn("窗口标题", box.text)
            self.assertIn("白名单", box.text)
            self.assertIn("内存", box.text)
            self.assertEqual([b.label for b in box.buttons], ["确认开启", "取消"])
            self.assertEqual(box.default_btn.label, "取消")
            self.assertFalse(p.context_awareness.isChecked(), "点击取消必须自动回退为未勾选")
            self.assertFalse(p.has_unsaved_settings())

            # 点击「确认开启」才保持勾选并可落盘保存
            _FakeMessageBox.next_action = "confirm"
            p.context_awareness.click()
            self.assertEqual(len(recorded_boxes), 2)
            self.assertTrue(p.context_awareness.isChecked())
            self.assertTrue(p.has_unsaved_settings())
            self.assertTrue(p.save(refresh_connection=False))
            self.assertTrue(c.store.settings["context_awareness"])
            saved_disk = json.loads((Path(self.temp) / "settings.json").read_text(encoding="utf-8"))
            self.assertTrue(saved_disk["context_awareness"])

        # 2) sync_from_settings() 通过 blockSignals 同步，绝不误弹确认框
        with patch.object(p, "_confirm_context_awareness_permission", side_effect=AssertionError("不应弹窗")):
            p.sync_from_settings()
            self.assertTrue(p.context_awareness.isChecked())

        # 3) 关闭开关并保存时，立即清空内存中的场景缓存
        c.context_monitor = ContextAwarenessMonitor(reader=lambda: "code.exe")
        c.context_monitor.poll(10.0, enabled=True)
        self.assertEqual(c.context_monitor.poll(14.0, enabled=True), "coding")
        p.context_awareness.click()
        self.assertFalse(p.context_awareness.isChecked())
        self.assertTrue(p.save(refresh_connection=False))
        self.assertFalse(c.store.settings["context_awareness"])
        self.assertEqual(c.context_monitor.current_scene(True), "")

        # 4) 验证可注入确认回调（取消回退 + 确认开启两条路径）
        calls = []
        p._context_awareness_confirm_callback = lambda: (calls.append("deny"), False)[1]
        p.context_awareness.click()
        self.assertEqual(calls, ["deny"])
        self.assertFalse(p.context_awareness.isChecked())

        p._context_awareness_confirm_callback = lambda: (calls.append("allow"), True)[1]
        p.context_awareness.click()
        self.assertEqual(calls, ["deny", "allow"])
        self.assertTrue(p.context_awareness.isChecked())
        p._context_awareness_confirm_callback = None

        # 5) 450x580 最小窗宽下 Tab 0 零水平溢出，且两复选框完整落于视口内
        p.resize(450, 580)
        p.settings_tabs.setCurrentIndex(0)
        self.app.processEvents()
        tab0_scroll = p.settings_tabs.widget(0)
        self.assertIsInstance(tab0_scroll, QScrollArea)
        self.assertEqual(
            tab0_scroll.horizontalScrollBar().maximum(),
            0,
            "450x580 下 Tab 0 外观显示页不应出现水平滚动溢出",
        )
        vp_w = tab0_scroll.viewport().width()
        for name, cb in (
            ("context_awareness", p.context_awareness),
            ("focus_typing_companion", p.focus_typing_companion),
        ):
            self.assertLessEqual(
                cb.sizeHint().width(),
                vp_w,
                f"450x580 下 {name} 建议宽度 {cb.sizeHint().width()}px 不应超出视口宽 {vp_w}px",
            )

    def test_controller_desktop_snapshot_tick_main_line_limit_and_cold_boot_purity(self):
        # 1) main.py 行数门禁 < 1520、顶层零新增 context_awareness 导入、__init__ 无 3 参 singleShot
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        lines = main_src.splitlines()
        self.assertLess(len(lines), 1520, f"main.py 行数应严格 < 1520，当前 {len(lines)} 行")

        tree = ast.parse(main_src)
        top_mods = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        self.assertNotIn("context_awareness", top_mods)

        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Controller":
                init_fn = next(n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
                for sub in ast.walk(init_fn):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "singleShot"
                    ):
                        self.assertLessEqual(
                            len(sub.args),
                            2,
                            "Controller.__init__ 严禁新增 3 参数 QTimer.singleShot",
                        )

        # 2) 子进程冷导入 main：context_awareness 不得被拉入 sys.modules
        probe = (
            "import json, sys\n"
            "import main\n"
            "print(json.dumps({'leaked': 'context_awareness' in sys.modules}))\n"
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
        self.assertFalse(payload["leaked"], "冷导入 main 不应拉入 context_awareness")

        # 3) Controller.desktop_snapshot 与 poll_controller_context_and_companion 端到端闭环
        c = self._make_controller()
        self.assertIsNone(c.context_monitor)
        self.assertIsNone(c.focus_companion)

        # 默认关闭场景知觉：desktop_snapshot 不含 activity_scene
        c.context_monitor = ContextAwarenessMonitor(reader=lambda: "code.exe")
        c.context_monitor.poll(10.0, enabled=True)
        c.context_monitor.poll(14.0, enabled=True)
        snap_off = c.desktop_snapshot()
        self.assertNotIn("activity_scene", snap_off)

        # 开启后通过 tick 胶水采样并注入粗粒度场景键（绝不含 .exe）
        c.store.settings["context_awareness"] = True
        poll_controller_context_and_companion(c, 18.0)
        snap_on = c.desktop_snapshot()
        self.assertEqual(snap_on.get("activity_scene"), "coding")
        facts = json.loads(summary_text({"desktop": snap_on}))
        self.assertEqual(facts.get("当前专注场景"), "写代码")

        # 专注模式下驱动键鼠伴读触发视觉呼应并柔和刷新帧率调度
        c.pomodoro.start()
        self.assertEqual(c.active_mode, "focus")
        c.focus_companion = FocusTypingRhythmTracker(
            idle_reader=lambda: 0.2,
            min_streak_seconds=2.0,
            max_streak_seconds=2.0,
            cooldown_seconds=45.0,
        )
        c.pet.frame_scheduler.last_active_at = 0.0
        cue_hit = None
        for sec in (100.0, 101.0, 102.0, 103.0):
            _, cue = poll_controller_context_and_companion(c, sec)
            if cue is not None:
                cue_hit = cue
                break
        self.assertIsNotNone(cue_hit)
        self.assertEqual(cue_hit.kind, "nod")
        self.assertGreaterEqual(c.pet.frame_scheduler.last_active_at, 100.0)


if __name__ == "__main__":
    unittest.main()

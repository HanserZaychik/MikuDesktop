# -*- coding: utf-8 -*-
"""MikuDesktop v4.2 Phase 1 (P1-B) 专项单元测试：
1. 纯标准库核心模块 miku_core/dnd_policy.py（零 PySide6、DndSnapshot 与 6 个统一谓词、Mock 安全兼容）；
2. Win32 SHQueryUserNotificationState 枚举感知（2/3/4/7 命中，严禁误判 5/6）与异屏全屏「可见但静默」；
3. G1–G7 全盲区端到端堵漏：系统体感、自主动作/边缘探索/抱 Fufu、对话气泡/互动/底层语音防线、
   定时免打扰（开启/倒计时/到期自动恢复/取消/菜单零尾部省略号）及番茄钟专注期日程轻提醒无响铃。
"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_core.dnd_policy import (
    DndSnapshot,
    TEMP_DND_PRESET_MINUTES,
    build_dnd_snapshot,
    format_temp_dnd_label,
    is_agenda_silent_only,
    is_agenda_suppressed,
    is_audio_suppressed,
    is_autonomy_suppressed,
    is_bubble_suppressed,
    is_sensor_suppressed,
    temp_dnd_remaining_seconds,
)
import native
from system_sensors import (
    BatteryStatus,
    CpuLoadSampler,
    SystemSensorMonitor,
    poll_controller_system_sensors,
)
from miku_services import voice_text_and_pack

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QRect
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from desktop_shell import _PaperMenu
    from edge_autonomy import EdgeAutonomySchedule
    import main
    import screen_edge


def _collect_menu_actions_recursive(menu) -> list[tuple[str, str]]:
    """递归收集菜单及所有子菜单的 (菜单路径, 文本) 列表，用于核验全菜单零尾部省略号。"""
    collected: list[tuple[str, str]] = []
    title = str(menu.title() or "root")
    if title:
        collected.append(("menu_title", title))
    for act in menu.actions():
        if act.isSeparator():
            continue
        left = str(act.text() or "").split("\t", 1)[0]
        collected.append((title, left))
        sub = act.menu()
        if sub is not None:
            collected.extend(_collect_menu_actions_recursive(sub))
    return collected


class DndPolicyPureUnitTests(unittest.TestCase):
    """零 Qt 验证 miku_core/dnd_policy.py 纯标准库红线、谓词矩阵与定时辅助函数。"""

    def test_dnd_policy_zero_qt_zero_io_in_ast_and_subprocess(self):
        src = (ROOT / "miku_core" / "dnd_policy.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertNotIn(top, {"PySide6", "PyQt6", "PyQt5", "sqlite3", "shelve", "pickle"})
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                self.assertNotIn(top, {"PySide6", "PyQt6", "PyQt5", "sqlite3", "shelve", "pickle"})

        probe = (
            "import json, sys\n"
            "import miku_core.dnd_policy as dp\n"
            "bad = [m for m in sys.modules if m.startswith(('PySide6', 'PyQt', 'numpy'))]\n"
            "print(json.dumps({'bad': bad, 'presets': list(dp.TEMP_DND_PRESET_MINUTES)}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["bad"], [])
        self.assertEqual(payload["presets"], list(TEMP_DND_PRESET_MINUTES))

    def test_predicate_truth_matrix_across_all_dnd_dimensions(self):
        clean = DndSnapshot()
        self.assertFalse(is_bubble_suppressed(clean))
        self.assertFalse(is_audio_suppressed(clean))
        self.assertFalse(is_autonomy_suppressed(clean))
        self.assertFalse(is_sensor_suppressed(clean))
        self.assertFalse(is_agenda_suppressed(clean))
        self.assertFalse(is_agenda_silent_only(clean))

        # 六类核心防打扰态统一拦阻气泡、音频、自主动作、体感与日程
        for field in (
            "paused",
            "manual_hidden",
            "speech_suppressed",
            "meeting_dnd_active",
            "temp_dnd_active",
            "other_monitor_quiet_active",
        ):
            with self.subTest(field=field):
                snap = DndSnapshot(**{field: True})
                self.assertTrue(is_bubble_suppressed(snap))
                self.assertTrue(is_audio_suppressed(snap))
                self.assertTrue(is_autonomy_suppressed(snap))
                self.assertTrue(is_sensor_suppressed(snap))
                self.assertTrue(is_agenda_suppressed(snap))

        # 普通深夜时段：抑制自主动作与系统体感，但不强拦用户主动气泡、音频或定时日程
        quiet_snap = DndSnapshot(quiet_hour=True)
        self.assertFalse(is_bubble_suppressed(quiet_snap))
        self.assertFalse(is_audio_suppressed(quiet_snap))
        self.assertTrue(is_autonomy_suppressed(quiet_snap))
        self.assertTrue(is_sensor_suppressed(quiet_snap))
        self.assertFalse(is_agenda_suppressed(quiet_snap))

        # 番茄钟专注模式日程轻提醒谓词
        self.assertTrue(is_agenda_silent_only(DndSnapshot(active_mode="focus", focus_agenda_silent=True)))
        self.assertTrue(
            is_agenda_silent_only(DndSnapshot(active_mode="focus", focus_agenda_silent=True, focus_phase="focus"))
        )
        self.assertFalse(
            is_agenda_silent_only(DndSnapshot(active_mode="focus", focus_agenda_silent=False, focus_phase="focus"))
        )
        self.assertFalse(
            is_agenda_silent_only(DndSnapshot(active_mode="focus", focus_agenda_silent=True, focus_phase="short_break"))
        )
        self.assertFalse(
            is_agenda_silent_only(DndSnapshot(active_mode="normal", focus_agenda_silent=True))
        )

    def test_build_dnd_snapshot_mock_safety_and_temp_dnd_formatters(self):
        # 未配置的 MagicMock 不得把缺失布尔属性误判为 True
        bare_mock = MagicMock()
        snap_mock = build_dnd_snapshot(bare_mock)
        self.assertFalse(is_bubble_suppressed(snap_mock))
        self.assertFalse(is_audio_suppressed(snap_mock))
        self.assertFalse(is_autonomy_suppressed(snap_mock))
        self.assertFalse(is_sensor_suppressed(snap_mock))
        self.assertFalse(is_agenda_suppressed(snap_mock))

        # 定时免打扰剩余秒数与标签格式化
        self.assertEqual(temp_dnd_remaining_seconds(None, 100.0), 0.0)
        self.assertEqual(temp_dnd_remaining_seconds(0.0, 100.0), 0.0)
        self.assertEqual(temp_dnd_remaining_seconds(100.0, 100.0), 0.0)
        self.assertEqual(temp_dnd_remaining_seconds(95.0, 100.0), 0.0)
        self.assertAlmostEqual(temp_dnd_remaining_seconds(2620.0, 100.0), 2520.0, places=3)

        self.assertEqual(format_temp_dnd_label(0.0), "临时免打扰")
        self.assertEqual(format_temp_dnd_label(-10.0), "临时免打扰")
        self.assertEqual(format_temp_dnd_label(42 * 60), "临时免打扰（剩 42 分钟）")
        self.assertEqual(format_temp_dnd_label(15.0), "临时免打扰（剩 1 分钟）")
        self.assertEqual(format_temp_dnd_label(3600.0), "临时免打扰（剩 1 小时）")
        self.assertEqual(format_temp_dnd_label(90 * 60), "临时免打扰（剩 1 小时 30 分钟）")
        for sec in (0, 1, 60, 42 * 60, 3600, 7200):
            self.assertFalse(format_temp_dnd_label(sec).endswith("…"))

        # build_dnd_snapshot 严格尊重 fullscreen_other_monitor_quiet 开关
        stub = SimpleNamespace(
            other_monitor_fullscreen=True,
            store=SimpleNamespace(settings={"fullscreen_other_monitor_quiet": True, "focus_agenda_silent": True}),
            temp_dnd_until=1500.0,
            temp_dnd_active=True,
        )
        snap_on = build_dnd_snapshot(stub, now_mono=1000.0)
        self.assertTrue(snap_on.other_monitor_quiet_active)
        self.assertTrue(snap_on.temp_dnd_active)
        self.assertAlmostEqual(snap_on.temp_dnd_remaining_sec, 500.0, places=3)

        # 过期时间戳立即自动判定 temp_dnd_active=False（即使缓存位尚未清零）
        snap_expired = build_dnd_snapshot(stub, now_mono=1500.1)
        self.assertFalse(snap_expired.temp_dnd_active)
        self.assertEqual(snap_expired.temp_dnd_remaining_sec, 0.0)

        stub.store.settings["fullscreen_other_monitor_quiet"] = False
        snap_other_off = build_dnd_snapshot(stub, now_mono=1600.0)
        self.assertFalse(snap_other_off.other_monitor_quiet_active)


class NativeWin32NotificationAndFullscreenStateTests(unittest.TestCase):
    """验证 SHQueryUserNotificationState 全部 QUNS 枚举判定与同屏/异屏全屏状态区分。"""

    def test_query_user_notification_state_and_quns_mapping(self):
        # 非 Windows 安全返回 None / False
        with patch.object(native, "IS_WINDOWS", False):
            self.assertIsNone(native.query_user_notification_state())
            self.assertFalse(native.is_system_quiet_or_fullscreen_state())

        # 逐一覆盖 QUNS 枚举值：仅 2/3/4/7 为真，严禁误判 5/6/1
        expected = {
            native.QUNS_NOT_PRESENT: False,             # 1
            native.QUNS_BUSY: True,                     # 2
            native.QUNS_RUNNING_D3D_FULL_SCREEN: True,  # 3
            native.QUNS_PRESENTATION_MODE: True,        # 4
            native.QUNS_ACCEPTS_NOTIFICATIONS: False,   # 5（普通桌面，严禁误判）
            native.QUNS_APP: False,                     # 6（普通商店应用，严禁误判）
            native.QUNS_QUIET_TIME: True,               # 7（系统专注助手/勿扰时段）
        }
        for code, want_quiet in expected.items():
            with self.subTest(quns=code):
                def _fake_query(ptr, val=code):
                    ptr._obj.value = val
                    return 0

                fake_shell32 = SimpleNamespace(SHQueryUserNotificationState=_fake_query)
                with patch.object(native, "IS_WINDOWS", True), \
                        patch.object(native, "shell32", fake_shell32):
                    self.assertEqual(native.query_user_notification_state(), code)
                    self.assertIs(native.is_system_quiet_or_fullscreen_state(), want_quiet)

        # 非零 HRESULT 或调用异常均安全降级为 None / False
        err_shell32 = SimpleNamespace(SHQueryUserNotificationState=lambda _ptr: -2147467259)
        boom_shell32 = SimpleNamespace(
            SHQueryUserNotificationState=Mock(side_effect=OSError("shell32 error"))
        )
        with patch.object(native, "IS_WINDOWS", True):
            with patch.object(native, "shell32", err_shell32):
                self.assertIsNone(native.query_user_notification_state())
                self.assertFalse(native.is_system_quiet_or_fullscreen_state())
            with patch.object(native, "shell32", boom_shell32):
                self.assertIsNone(native.query_user_notification_state())
                self.assertFalse(native.is_system_quiet_or_fullscreen_state())

    def test_fullscreen_state_for_widget_distinguishes_same_other_and_system_quiet(self):
        fake_widget = SimpleNamespace(winId=lambda: 9999)

        def _make_user32(fg_mon: int, pet_mon: int):
            return SimpleNamespace(
                GetForegroundWindow=lambda: 1001,
                GetClassNameW=lambda _h, buf, _n: setattr(buf, "value", "Chrome_WidgetWin_1"),
                MonitorFromWindow=lambda h, _f: fg_mon if getattr(h, "value", h) == 1001 else pet_mon,
                GetWindowRect=lambda _h, _ptr: True,
                GetMonitorInfoW=lambda _m, _ptr: True,
            )

        def _make_shell32(quns_code: int):
            def _q(ptr):
                ptr._obj.value = quns_code
                return 0
            return SimpleNamespace(SHQueryUserNotificationState=_q)

        # 1) 异屏全屏（fg=200, pet=100）+ 普通通知态 5：不隐藏，但置位 other_monitor_fullscreen & should_quiet_only
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", _make_user32(200, 100)), \
                patch.object(native, "dwmapi", None), \
                patch.object(native, "shell32", _make_shell32(native.QUNS_ACCEPTS_NOTIFICATIONS)):
            st = native.fullscreen_state_for_widget(fake_widget, (), same_monitor_only=True)
            self.assertFalse(st.same_monitor_fullscreen)
            self.assertTrue(st.other_monitor_fullscreen)
            self.assertFalse(st.system_quiet)
            self.assertFalse(st.should_hide)
            self.assertTrue(st.should_quiet_only)

        # 2) 同屏全屏（fg=100, pet=100）：应隐藏桌宠
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", _make_user32(100, 100)), \
                patch.object(native, "dwmapi", None), \
                patch.object(native, "shell32", _make_shell32(native.QUNS_BUSY)):
            st_same = native.fullscreen_state_for_widget(fake_widget, (), same_monitor_only=True)
            self.assertTrue(st_same.same_monitor_fullscreen)
            self.assertFalse(st_same.other_monitor_fullscreen)
            self.assertTrue(st_same.should_hide)
            self.assertFalse(st_same.should_quiet_only)

        # 3) 无全屏窗口但系统处于专注助手 QUNS_QUIET_TIME=7：不隐藏，仅静默
        no_fs_u32 = SimpleNamespace(GetForegroundWindow=lambda: 0)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", no_fs_u32), \
                patch.object(native, "shell32", _make_shell32(native.QUNS_QUIET_TIME)):
            st_quiet = native.fullscreen_state_for_widget(fake_widget, (), same_monitor_only=True)
            self.assertFalse(st_quiet.same_monitor_fullscreen)
            self.assertFalse(st_quiet.other_monitor_fullscreen)
            self.assertTrue(st_quiet.system_quiet)
            self.assertFalse(st_quiet.should_hide)
            self.assertTrue(st_quiet.should_quiet_only)

        # 4) 普通桌面 QUNS_APP=6 且无全屏窗口：绝不误静默
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", no_fs_u32), \
                patch.object(native, "shell32", _make_shell32(native.QUNS_APP)):
            st_app = native.fullscreen_state_for_widget(fake_widget, (), same_monitor_only=True)
            self.assertFalse(st_app.should_hide)
            self.assertFalse(st_app.should_quiet_only)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class DndPolicyG1ToG7IntegrationTests(unittest.TestCase):
    """覆盖 G1–G7 全部防打扰盲区、异屏可见静默、定时免打扰全周期、菜单零省略号与专注轻提醒。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v42-dnd-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.now = datetime(2026, 12, 9, 14, 0)
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: self.now)
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        if hasattr(self.c, "_zorder_timer"):
            self.c._zorder_timer.stop()
        self.app.removeNativeEventFilter(self.c.hotkey)
        self.c.pet.show()
        self.app.processEvents()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        if hasattr(c, "_zorder_timer"):
            c._zorder_timer.stop()
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (
            c.pet.bubble,
            c.pet,
            c.panel,
            c.menu,
            c.action_picker,
            c.motion_preview,
            c.focus_dialog,
            getattr(c, "focus_ambient_popover", None),
        ):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    # ---- 1. 异屏全屏与系统专注态：保留桌宠可见但自动静默 ----

    def test_other_monitor_fullscreen_and_system_quiet_keep_pet_visible_but_silent(self):
        c = self.c
        c.store.settings["respect_fullscreen"] = True
        c.store.settings["fullscreen_same_monitor"] = True
        c.store.settings["fullscreen_other_monitor_quiet"] = True
        c.store.settings["voice"] = True
        c.store.settings["volume"] = 70

        # 模拟副屏全屏（桌宠所在屏未全屏）
        other_fs_state = native.FullscreenState(
            same_monitor_fullscreen=False,
            other_monitor_fullscreen=True,
            system_quiet=False,
            notification_state=native.QUNS_ACCEPTS_NOTIFICATIONS,
        )
        c.pet.bubble.say("正在闲聊", 10)
        self.assertTrue(c.pet.bubble.isVisible())
        with patch.object(c, "_is_fullscreen_blocked", return_value=False), \
                patch.object(c.shell, "fullscreen_state", return_value=other_fs_state):
            c.update_visibility()

        self.assertTrue(c.pet.isVisible(), "异屏全屏时必须保留桌宠可见不消失")
        self.assertFalse(c.speech_suppressed)
        self.assertTrue(c.other_monitor_fullscreen)
        self.assertFalse(c.pet.bubble.isVisible(), "刚进入异屏静默时应收起已有气泡")
        self.assertFalse(c.unsolicited_allowed())
        self.assertFalse(c.voice_manager.can_play_voice())
        self.assertFalse(c.play_ui_sfx("gift_ding"))
        self.assertIn("全屏/专注静默中", c.tray.toolTip())

        # 关闭 fullscreen_other_monitor_quiet 后，异屏全屏不再置位静默
        c.store.settings["fullscreen_other_monitor_quiet"] = False
        with patch.object(c, "_is_fullscreen_blocked", return_value=False), \
                patch.object(c.shell, "fullscreen_state", return_value=other_fs_state):
            c.update_visibility()
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.other_monitor_fullscreen)
        self.assertTrue(c.voice_manager.can_play_voice())

        # 重新开启并模拟系统专注助手 QUNS_QUIET_TIME=7 -> 同样保持可见并静默
        c.store.settings["fullscreen_other_monitor_quiet"] = True
        sys_quiet_state = native.FullscreenState(
            same_monitor_fullscreen=False,
            other_monitor_fullscreen=False,
            system_quiet=True,
            notification_state=native.QUNS_QUIET_TIME,
        )
        with patch.object(c, "_is_fullscreen_blocked", return_value=False), \
                patch.object(c.shell, "fullscreen_state", return_value=sys_quiet_state):
            c.update_visibility()
        self.assertTrue(c.pet.isVisible())
        self.assertTrue(c.other_monitor_fullscreen)
        self.assertTrue(c.system_quiet_active)
        self.assertFalse(c.voice_manager.can_play_voice())

        # 系统专注助手退出后自动恢复
        normal_state = native.FullscreenState(notification_state=native.QUNS_ACCEPTS_NOTIFICATIONS)
        with patch.object(c, "_is_fullscreen_blocked", return_value=False), \
                patch.object(c.shell, "fullscreen_state", return_value=normal_state):
            c.update_visibility()
        self.assertFalse(c.other_monitor_fullscreen)
        self.assertFalse(c.system_quiet_active)
        self.assertTrue(c.voice_manager.can_play_voice())

    # ---- 2. G1：系统体感在会议/定时免打扰/异屏全屏下严禁弹气泡和摇团扇 ----

    def test_g1_system_sensors_blocked_by_meeting_temp_dnd_and_other_monitor_quiet(self):
        c = self.c
        c.pet.bubble.hide()
        c.panel.hide()

        class _HotCpu:
            def sample(self):
                return 95.0

        def _reset_monitors():
            c.system_sensors = SystemSensorMonitor(
                battery_reader=lambda: BatteryStatus(True, False, 10),
                cpu_sampler=_HotCpu(),
            )
            c._last_sensor_poll = 0.0
            c._sensor_polled_once = False
            c.pet.cpu_fan_until = 0.0
            c.pet.bubble.hide()

        cases = (
            ("meeting_dnd", lambda: c.scene_manager.set_meeting_dnd_active(True, kind="meeting"),
             lambda: c.scene_manager.set_meeting_dnd_active(False)),
            ("temp_dnd", lambda: c.scene_manager.set_temp_dnd(30, now=100.0),
             lambda: c.scene_manager.set_temp_dnd(None, now=100.0)),
            ("other_monitor_quiet", lambda: setattr(c, "other_monitor_fullscreen", True),
             lambda: setattr(c, "other_monitor_fullscreen", False)),
        )
        for name, enter, leave in cases:
            with self.subTest(case=name):
                _reset_monitors()
                enter()
                try:
                    self.assertIsNone(poll_controller_system_sensors(c, 120.0))
                    self.assertFalse(c.pet.bubble.isVisible())
                    self.assertEqual(c.pet.cpu_fan_until, 0.0)
                finally:
                    leave()

        # 解除免打扰后恢复正常提醒
        _reset_monitors()
        alert = poll_controller_system_sensors(c, 300.0)
        self.assertIsNotNone(alert)
        self.assertEqual(alert.kind, "low_battery")
        self.assertTrue(c.pet.bubble.isVisible())

    # ---- 3. G2：自主动作/边缘停靠/抱 Fufu/睡衣动作全门控 + 简化 mock 兼容 ----

    def test_g2_autonomy_blocked_by_dnd_and_quiet_hour_with_mock_compat(self):
        c = self.c
        c.store.settings["roam"] = True
        c.store.settings["idle_gestures"] = True
        c.store.settings["proactive"] = True
        c.last_idle = 0.0

        # 正常白天应放行
        self.assertTrue(c.idle_stage_available())
        self.assertTrue(c.autonomy._edge_autonomy_available(1000.0))
        self.assertTrue(c.unsolicited_allowed())

        # 会议 DND / 定时免打扰 / 异屏静默 / 深夜 quiet_hour 全部严拦
        cases = (
            ("meeting_dnd", lambda: setattr(c, "meeting_dnd_active", True),
             lambda: setattr(c, "meeting_dnd_active", False)),
            ("temp_dnd", lambda: c.scene_manager.set_temp_dnd(30),
             lambda: c.scene_manager.set_temp_dnd(None)),
            ("other_monitor_quiet", lambda: setattr(c, "other_monitor_fullscreen", True),
             lambda: setattr(c, "other_monitor_fullscreen", False)),
            ("quiet_hour", lambda: setattr(self, "now", datetime(2026, 12, 9, 2, 30)),
             lambda: setattr(self, "now", datetime(2026, 12, 9, 14, 0))),
        )
        for label, enter, leave in cases:
            with self.subTest(case=label):
                enter()
                try:
                    now_ts = main.time.monotonic() + 10.0
                    self.assertFalse(c.idle_stage_available())
                    self.assertFalse(c.autonomy._edge_autonomy_available(now_ts))
                    self.assertFalse(c.unsolicited_allowed())

                    # 即便边缘排程已就绪，poll_edge_autonomy 也绝不触发滑行
                    rng = Mock()
                    rng.random.return_value = 0.01
                    rng.uniform.return_value = 4.0
                    rng.randint.return_value = 0
                    rng.choices.side_effect = lambda pool, weights, k=1: [pool[0]]
                    c.edge_schedule = EdgeAutonomySchedule(0.0, rng)
                    screen = self.app.primaryScreen().geometry()
                    bar = QRect(screen.x(), screen.bottom() - 39, screen.width(), 40)
                    with patch.object(screen_edge, "taskbar_rect", return_value=bar):
                        self.assertFalse(c.poll_edge_autonomy(now_ts))
                    self.assertIsNone(c.pet.edge_glide)

                    # 睡衣分支 poll_idle_choreography 同样不触发自主动作
                    c.set_skin("pajama", save=False, announce=False)
                    with patch.object(c.pet, "perform_action", return_value=True) as spy_act:
                        c.idle_schedule._next_check = 0.0
                        c.poll_idle_choreography(now_ts)
                        spy_act.assert_not_called()
                    c.set_skin("kimono", save=False, announce=False)
                finally:
                    leave()

        # 简化 mock controller 向后兼容验证
        from autonomy_scheduler import AutonomyScheduler
        simple_ctrl = SimpleNamespace(
            active_mode="normal",
            paused=False,
            manual_hidden=False,
            speech_suppressed=False,
            store=SimpleNamespace(settings={"idle_gestures": True}),
            ambience=SimpleNamespace(effect=lambda: "clear"),
            pet=SimpleNamespace(
                weather_visible=lambda: True,
                isVisible=lambda: True,
                atmosphere="clear",
            ),
        )
        self.assertTrue(AutonomyScheduler(simple_ctrl).idle_stage_available())

    # ---- 4. G3：聊天气泡、互动总结与 play_controller_voice 底层防线（保留试听/user_initiated 放行） ----

    def test_g3_chat_delivery_interactions_and_voice_last_line_defense(self):
        c = self.c
        c.store.settings["voice"] = True
        c.store.settings["volume"] = 75
        fake_player = Mock()
        fake_player.play.return_value = True
        fake_player.duration_seconds.return_value = 2.0
        c.player = fake_player

        sample_wav = Path(self.temp) / "voice_sample.wav"
        sample_wav.write_bytes(b"RIFF" + b"\x00" * 4096)

        # 开启定时免打扰：聊天记录依然写入面板，但绝不弹桌宠气泡也不播语音
        c.scene_manager.set_temp_dnd(30)
        c.pet.bubble.hide()
        with patch.object(c, "play_voice", wraps=c.play_voice) as spy_play:
            c.reply({"kind": "chat", "id": 91, "ok": True, "text": "收到啦，我安静陪着你。"})
            self.assertEqual(c.store.records[-1]["text"], "收到啦，我安静陪着你。")
            self.assertFalse(c.pet.bubble.isVisible(), "定时免打扰下不应弹出聊天气泡")
            c.reply({"kind": "voice", "id": 92, "ok": True, "audio_path": str(sample_wav)})
            spy_play.assert_not_called()

        # summarize_today / play_pet_action / give_ordinary_gift 均不弹气泡
        c.summarize_today()
        self.assertFalse(c.pet.bubble.isVisible())
        c.play_pet_action("nod")
        self.assertFalse(c.pet.bubble.isVisible())
        c.pet.comfort.kind = None
        c.shell.give_ordinary_gift("gift_candy")
        self.assertFalse(c.pet.bubble.isVisible())

        # play_controller_voice 底层防线：普通调用拦截，但 force_preview=True 与 user_initiated=True 放行！
        fake_player.play.reset_mock()
        now_ts = main.time.monotonic()
        blocked_dur = voice_text_and_pack.play_controller_voice(c, sample_wav, clock=lambda: now_ts)
        self.assertEqual(blocked_dur, 0.0)
        fake_player.play.assert_not_called()

        stream_blocked = voice_text_and_pack.enqueue_controller_voice_stream(c, sample_wav, clock=lambda: now_ts)
        self.assertFalse(stream_blocked)

        preview_dur = voice_text_and_pack.play_controller_voice(
            c, sample_wav, force_preview=True, clock=lambda: now_ts
        )
        self.assertGreater(preview_dur, 0.0)
        self.assertEqual(fake_player.play.call_count, 1)

        user_dur = voice_text_and_pack.play_controller_voice(
            c, sample_wav, user_initiated=True, clock=lambda: now_ts
        )
        self.assertGreater(user_dur, 0.0)
        self.assertEqual(fake_player.play.call_count, 2)

        c.scene_manager.set_temp_dnd(None)

    # ---- 5. G6：定时免打扰菜单零省略号、开启/倒计时刷新/到期自动恢复/取消 ----

    def test_g6_temp_dnd_menu_no_ellipsis_countdown_expiry_and_cancel(self):
        c = self.c

        # 1) 菜单结构完整与零尾部省略号审计（保持顶层 10 项/3 分隔线/<=405px 与 window_menu 末项契约）
        top_actions = c.menu.actions()
        self.assertEqual(len([a for a in top_actions if a.isSeparator()]), 3)
        self.assertEqual(len([a for a in top_actions if not a.isSeparator()]), 10)
        self.assertLessEqual(c.menu.sizeHint().height(), 405)
        self.assertIs(c.window_menu.actions()[-1], c.export_diag_action)
        self.assertIsInstance(c.temp_dnd_menu, _PaperMenu)

        dnd_item_texts = [a.text() for a in c.temp_dnd_menu.actions() if not a.isSeparator()]
        self.assertEqual(dnd_item_texts, ["30 分钟", "1 小时", "2 小时", "取消免打扰"])
        self.assertFalse(c.temp_dnd_cancel_action.isEnabled())
        for scope, text in _collect_menu_actions_recursive(c.menu):
            self.assertFalse(text.endswith("…"), f"菜单项禁止尾部省略号 ({scope}): {text!r}")

        # 2) 开启专注白噪音后启动 30 分钟定时免打扰：原音量不变，白噪音暂停，桌宠仍可见
        c.store.settings["volume"] = 68
        c.store.settings["focus_ambient"] = "rain"
        c.store.settings["focus_ambient_volume"] = 45
        c.pomodoro.start()
        c.sync_focus_ambient()
        self.assertEqual(c.ambient_sound.playing_kind, "rain")

        clock = [2000.0]
        with patch("scene_mode_manager.time.monotonic", side_effect=lambda: clock[0]), \
                patch("miku_core.dnd_policy.time.monotonic", side_effect=lambda: clock[0]):
            c.temp_dnd_actions[30].trigger()
            self.assertTrue(c.scene_manager.is_temp_dnd_active())
            self.assertTrue(c.pet.isVisible())
            self.assertEqual(c.ambient_sound.playing_kind, "")
            self.assertEqual(c.store.settings["volume"], 68)
            self.assertEqual(c.store.settings["focus_ambient_volume"], 45)
            self.assertEqual(c.temp_dnd_menu.title(), "临时免打扰（剩 30 分钟）")
            self.assertTrue(c.temp_dnd_actions[30].isChecked())
            self.assertTrue(c.temp_dnd_cancel_action.isEnabled())
            self.assertIn("临时免打扰（剩 30 分钟）", c.tray.toolTip())

            # 推进 18 分钟 -> 剩余 12 分钟，update_visibility 刷新倒计时标签
            clock[0] = 2000.0 + 18 * 60.0
            c.update_visibility()
            self.assertTrue(c.scene_manager.is_temp_dnd_active())
            self.assertEqual(c.temp_dnd_menu.title(), "临时免打扰（剩 12 分钟）")
            self.assertIn("临时免打扰（剩 12 分钟）", c.tray.toolTip())

            # 推进至 30 分钟到期 -> 自动恢复白噪音、菜单复位且取消项禁用
            clock[0] = 2000.0 + 30 * 60.0 + 1.0
            c.update_visibility()
            self.assertFalse(c.scene_manager.is_temp_dnd_active())
            self.assertEqual(c.temp_dnd_menu.title(), "临时免打扰")
            self.assertFalse(c.temp_dnd_cancel_action.isEnabled())
            self.assertFalse(c.temp_dnd_actions[30].isChecked())
            self.assertEqual(c.ambient_sound.playing_kind, "rain")
            self.assertNotIn("临时免打扰", c.tray.toolTip())

            # 再次开启 1 小时，然后点击「取消免打扰」提前无损恢复
            c.temp_dnd_actions[60].trigger()
            self.assertTrue(c.scene_manager.is_temp_dnd_active())
            self.assertEqual(c.temp_dnd_menu.title(), "临时免打扰（剩 1 小时）")
            self.assertEqual(c.ambient_sound.playing_kind, "")
            c.temp_dnd_cancel_action.trigger()
            self.assertFalse(c.scene_manager.is_temp_dnd_active())
            self.assertEqual(c.temp_dnd_menu.title(), "临时免打扰")
            self.assertEqual(c.ambient_sound.playing_kind, "rain")

    # ---- 6. G7：番茄钟专注期日程轻提醒（不响铃不播语音）与 DND 挂起 ----

    def test_g7_focus_agenda_silent_only_and_dnd_agenda_suppression(self):
        c = self.c
        c.store.settings["focus_agenda_silent"] = True
        c.pomodoro.start()
        self.assertEqual(c.active_mode, "focus")

        sfx_calls: list[str] = []
        voice_calls: list[tuple[str, dict]] = []
        c.agenda_windows.agenda.add(self.now, "写完实验记录")

        with patch.object(c, "play_ui_sfx", side_effect=lambda k: sfx_calls.append(k) or True), \
                patch.object(c, "play_voice_event", side_effect=lambda cat, **kw: voice_calls.append((cat, kw)) or True):
            c.agenda_windows.poll(False)
            QTest.qWait(200)

        self.assertIsNotNone(c.agenda_windows.popup)
        self.assertTrue(c.agenda_windows.popup.isVisible(), "专注期日程应展示轻提醒卡片")
        self.assertTrue(bool(c.agenda_windows.popup.property("miku_silent_focus")))
        self.assertEqual(sfx_calls, [], "专注期开启 focus_agenda_silent 时严禁播放 agenda_bell")
        self.assertEqual(voice_calls, [], "专注期开启 focus_agenda_silent 时严禁播放日程语音")

        # 关闭 focus_agenda_silent 后再次触发新日程 -> 正常响铃与播报语音
        c.agenda_windows.close_popup()
        c.agenda_windows.last_minute = None
        c.store.settings["focus_agenda_silent"] = False
        with patch.object(c, "play_ui_sfx", side_effect=lambda k: sfx_calls.append(k) or True), \
                patch.object(c, "play_voice_event", side_effect=lambda cat, **kw: voice_calls.append((cat, kw)) or True):
            c.agenda_windows.poll(False)
            QTest.qWait(220)
        self.assertIn("agenda_bell", sfx_calls)
        self.assertTrue(any(cat == "agenda_reminder" for cat, _kw in voice_calls))

        # 定时免打扰或异屏静默期间：即使传入 suppressed=False，agenda_windows.poll 也会自动挂起隐藏
        c.pomodoro.stop()
        c.scene_manager.set_temp_dnd(30, now=3000.0)
        with patch("miku_core.dnd_policy.time.monotonic", return_value=3010.0):
            c.agenda_windows.poll(False)
            self.assertFalse(c.agenda_windows.popup and c.agenda_windows.popup.isVisible())
        c.scene_manager.set_temp_dnd(None, now=3020.0)

        c.other_monitor_fullscreen = True
        c.agenda_windows.poll(False)
        self.assertFalse(c.agenda_windows.popup and c.agenda_windows.popup.isVisible())
        c.other_monitor_fullscreen = False
        c.agenda_windows.poll(False)
        self.assertTrue(c.agenda_windows.popup is not None and c.agenda_windows.popup.isVisible())


if __name__ == "__main__":
    unittest.main()

"""v3.0 Wave 2C 单元测试：纯 Windows 原生 API 系统体感 + Wave 2 设置页开关 + 主控接线与架构门禁。"""
from __future__ import annotations

import ast
import ctypes
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_bootstrap
from settings_store import DEFAULTS, Store
import system_sensors
from system_sensors import (
    BatteryStatus,
    CpuLoadSampler,
    SensorAlert,
    SystemSensorMonitor,
    poll_controller_system_sensors,
    read_battery_status,
    read_system_times,
)

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtWidgets import QApplication, QCheckBox, QScrollArea
    import main
    from settings_widgets import NoWheelEventFilter


class SystemSensorsPureTests(unittest.TestCase):
    """不依赖 Qt 的系统体感 AST 红线、原生冒烟、算法与状态机单元测试。"""

    def test_ast_zero_heavy_dependencies(self):
        src = (ROOT / "system_sensors.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        forbidden = {"psutil", "wmi", "win32api", "win32con", "win32gui", "pywin32", "pywintypes"}
        self.assertTrue(
            forbidden.isdisjoint(imported),
            f"system_sensors.py 禁止导入第三方重型依赖: {forbidden & imported}",
        )
        self.assertIn("ctypes", imported)

    def test_native_smoke_read_battery_and_cpu_sampler(self):
        battery = read_battery_status()
        self.assertIsInstance(battery, BatteryStatus)
        self.assertIsInstance(battery.has_battery, bool)
        self.assertIsInstance(battery.on_ac, bool)
        if battery.has_battery:
            self.assertIsInstance(battery.percent, int)
            self.assertGreaterEqual(battery.percent, 0)
            self.assertLessEqual(battery.percent, 100)
        else:
            self.assertIsNone(battery.percent)

        sampler = CpuLoadSampler()
        self.assertIsNone(sampler.sample())
        # 略微消耗一点时钟周期，确保第二次采样可返回合法区间数值或 None
        t_end = time.perf_counter() + 0.03
        acc = 0
        while time.perf_counter() < t_end:
            acc += 1
        second = sampler.sample()
        self.assertGreater(acc, 0)
        if second is not None:
            self.assertIsInstance(second, float)
            self.assertGreaterEqual(second, 0.0)
            self.assertLessEqual(second, 100.0)

    def test_read_battery_status_flags_and_fallbacks(self):
        # 1. 非 Windows 安全回退
        with patch.object(system_sensors, "_IS_WINDOWS", False):
            self.assertEqual(read_battery_status(), BatteryStatus(False, True, None))
            self.assertIsNone(read_system_times())

        # 2. 模拟 Win32 返回结构体不同标志位
        def _fake_kernel(ac: int, flag: int, pct: int, ok: int = 1):
            def _get_status(ptr):
                if not ok:
                    return 0
                st = ptr._obj
                st.ACLineStatus = ac
                st.BatteryFlag = flag
                st.BatteryLifePercent = pct
                return 1

            return SimpleNamespace(GetSystemPowerStatus=_get_status)

        with patch.object(system_sensors, "_IS_WINDOWS", True):
            # 笔记本未插电 12%
            with patch.object(system_sensors, "_kernel32", _fake_kernel(0, 2, 12)):
                self.assertEqual(read_battery_status(), BatteryStatus(True, False, 12))
            # 笔记本插电 88%
            with patch.object(system_sensors, "_kernel32", _fake_kernel(1, 8, 88)):
                self.assertEqual(read_battery_status(), BatteryStatus(True, True, 88))
            # 台式机无电池 (BatteryFlag & 128)
            with patch.object(system_sensors, "_kernel32", _fake_kernel(1, 128, 255)):
                self.assertEqual(read_battery_status(), BatteryStatus(False, True, None))
            # 未知电池标志 (BatteryFlag == 255)
            with patch.object(system_sensors, "_kernel32", _fake_kernel(1, 255, 50)):
                self.assertEqual(read_battery_status(), BatteryStatus(False, True, None))
            # API 调用失败
            with patch.object(system_sensors, "_kernel32", _fake_kernel(0, 2, 10, ok=0)):
                self.assertEqual(read_battery_status(), BatteryStatus(False, True, None))

    def test_cpu_load_sampler_delta_math_and_guards(self):
        # Windows kernel 已含 idle：total = d_kernel + d_user, busy = total - d_idle
        seq = iter([
            (1000, 2000, 1000),  # 首次 -> None
            (1020, 2050, 1050),  # d_idle=20, d_kernel=50, d_user=50 -> total=100, busy=80 -> 80.0%
            (1020, 2090, 1110),  # d_idle=0, d_kernel=40, d_user=60 -> 100.0%
            (1120, 2190, 1110),  # d_idle=100, d_kernel=100, d_user=0 -> 0.0%
            (1120, 2190, 1110),  # 零间隔 total=0 -> None
            (1100, 2180, 1110),  # 异常回绕 -> None
            (1250, 2280, 1110),  # d_idle=150 > total=100 -> 钳位 0.0%
        ])
        sampler = CpuLoadSampler(reader=lambda: next(seq))
        self.assertIsNone(sampler.sample())
        self.assertAlmostEqual(sampler.sample(), 80.0, places=4)
        self.assertAlmostEqual(sampler.sample(), 100.0, places=4)
        self.assertAlmostEqual(sampler.sample(), 0.0, places=4)
        self.assertIsNone(sampler.sample())
        self.assertIsNone(sampler.sample())
        self.assertAlmostEqual(sampler.sample(), 0.0, places=4)

    def test_low_battery_trigger_cooldown_reset_and_desktop_silence(self):
        state = {"battery": BatteryStatus(False, True, None)}
        monitor = SystemSensorMonitor(
            battery_reader=lambda: state["battery"],
            cpu_sampler=CpuLoadSampler(reader=lambda: None),
        )

        # 台式机无电池始终静默
        self.assertIsNone(monitor.poll(100.0))

        # 笔记本 16% 未插电不触发
        state["battery"] = BatteryStatus(True, False, 16)
        self.assertIsNone(monitor.poll(110.0))

        # 降至 15% 未插电立即触发，文案含电量百分比
        state["battery"] = BatteryStatus(True, False, 15)
        alert1 = monitor.poll(120.0)
        self.assertIsInstance(alert1, SensorAlert)
        self.assertEqual(alert1.kind, "low_battery")
        self.assertEqual(alert1.battery_percent, 15)
        self.assertIn("15%", alert1.text)

        # 持续低电未插电：即使超过 45 分钟冷却期也不重复打扰
        state["battery"] = BatteryStatus(True, False, 10)
        self.assertIsNone(monitor.poll(120.0 + 3000.0))

        # 在 suppressed=True 时插电复位，随后在冷却期内拔电仍被 45 分钟冷却保护拦截
        state["battery"] = BatteryStatus(True, True, 18)
        self.assertIsNone(monitor.poll(130.0, suppressed=True))
        self.assertFalse(monitor._battery_notified)
        state["battery"] = BatteryStatus(True, False, 14)
        self.assertIsNone(monitor.poll(120.0 + 2699.0))  # 未满 2700s

        # 满 45 分钟后再次触发，且轮换到下一句文案
        alert2 = monitor.poll(120.0 + 2700.0)
        self.assertIsNotNone(alert2)
        self.assertEqual(alert2.kind, "low_battery")
        self.assertIn("14%", alert2.text)
        self.assertNotEqual(alert1.text.replace("15%", "X"), alert2.text.replace("14%", "X"))

        # 回充到 >= 25%（即便在 suppressed=True 期间）正常复位，过冷却期后再低电可触发
        state["battery"] = BatteryStatus(True, False, 25)
        self.assertIsNone(monitor.poll(120.0 + 2800.0, suppressed=True))
        self.assertFalse(monitor._battery_notified)
        state["battery"] = BatteryStatus(True, False, 12)
        alert3 = monitor.poll(120.0 + 2700.0 + 2700.0)
        self.assertIsNotNone(alert3)
        self.assertEqual(alert3.kind, "low_battery")
        self.assertIn("12%", alert3.text)

    def test_cpu_high_sustain_glitch_reset_cooldown_and_disabled(self):
        usage_box = {"value": 90.0}

        class _StubCpuSampler:
            def sample(self):
                return usage_box["value"]

        monitor = SystemSensorMonitor(
            battery_reader=lambda: BatteryStatus(False, True, None),
            cpu_sampler=_StubCpuSampler(),
        )

        # 高负载开始于 t=100，持续 20s 尚未达标
        self.assertIsNone(monitor.poll(100.0))
        self.assertIsNone(monitor.poll(120.0))

        # 瞬时毛刺回落至 82.0（<= 82.0）必须重置连续计时
        usage_box["value"] = 82.0
        self.assertIsNone(monitor.poll(124.0))
        self.assertIsNone(monitor._cpu_high_since)

        # 重新飙高后，10s 不触发，25s 准确触发 cpu_hot + fan_seconds=11.0
        usage_box["value"] = 88.5
        self.assertIsNone(monitor.poll(130.0))
        self.assertIsNone(monitor.poll(154.0))
        alert1 = monitor.poll(155.0)
        self.assertIsInstance(alert1, SensorAlert)
        self.assertEqual(alert1.kind, "cpu_hot")
        self.assertAlmostEqual(alert1.fan_seconds, 11.0, places=2)
        self.assertAlmostEqual(alert1.cpu_percent, 88.5, places=1)

        # 20 分钟 (1200s) 冷却期内持续高负载不重复触发
        self.assertIsNone(monitor.poll(200.0))
        self.assertIsNone(monitor.poll(1300.0))
        self.assertIsNone(monitor.poll(1354.0))

        # 过冷却期且连续满 25s 后再次触发
        alert2 = monitor.poll(1355.0)
        self.assertIsNotNone(alert2)
        self.assertEqual(alert2.kind, "cpu_hot")

        # enabled=False 立即重置连续高负载计时并返回 None
        self.assertIsNone(monitor.poll(3000.0))
        self.assertEqual(monitor._cpu_high_since, 3000.0)
        self.assertIsNone(monitor.poll(3010.0, enabled=False))
        self.assertIsNone(monitor._cpu_high_since)
        self.assertIsNone(monitor.poll(3026.0, enabled=True))  # 刚重新计时，不触发

    def test_settings_store_window_sitting_and_system_sensors_persistence_and_validation(self):
        self.assertIs(DEFAULTS["window_sitting"], True)
        self.assertIs(DEFAULTS["system_sensors"], True)

        with tempfile.TemporaryDirectory(prefix="miku-w2c-store-", dir=Path(__file__).parent) as tmp:
            store = Store(tmp)
            self.assertIs(store.settings["window_sitting"], True)
            self.assertIs(store.settings["system_sensors"], True)

            store.settings["window_sitting"] = False
            store.settings["system_sensors"] = False
            store.save_settings()

            reloaded = Store(tmp)
            self.assertIs(reloaded.settings["window_sitting"], False)
            self.assertIs(reloaded.settings["system_sensors"], False)

            # 写入非法非布尔值时，必须干净回退默认值 True
            for bad_val in ("false", 0, 1, None, ["yes"]):
                (Path(tmp) / "settings.json").write_text(
                    json.dumps({"window_sitting": bad_val, "system_sensors": bad_val}),
                    encoding="utf-8",
                )
                checked = Store(tmp)
                self.assertIs(checked.settings["window_sitting"], True, f"非布尔 {bad_val!r} 应回退 True")
                self.assertIs(checked.settings["system_sensors"], True, f"非布尔 {bad_val!r} 应回退 True")


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Wave2CSensorsQtAndUiTests(unittest.TestCase):
    """覆盖控制器胶水防打扰、设置页双开关双向同步与 450x580 零溢出、主控行数与冷启动门禁。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-w2c-qt-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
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

    def test_controller_glue_throttle_fan_trigger_pajama_and_suppression(self):
        c = self.c
        pet = c.pet
        pet.bubble.hide()
        c.panel.hide()

        # 1. CPU 高负载触发：设置 pet.cpu_fan_until、boost 帧率并弹气泡
        cpu_box = {"val": 91.2}

        class _ConstCpu:
            def sample(self):
                return cpu_box["val"]

        c.system_sensors = SystemSensorMonitor(
            battery_reader=lambda: BatteryStatus(False, True, None),
            cpu_sampler=_ConstCpu(),
        )
        c._last_sensor_poll = 0.0
        c._sensor_polled_once = False

        # t=100 首次记录高负载起点；t=102 被 5 秒节流跳过
        self.assertIsNone(poll_controller_system_sensors(c, 100.0))
        self.assertEqual(c.system_sensors._cpu_high_since, 100.0)
        with patch.object(c.system_sensors, "poll", wraps=c.system_sensors.poll) as spy_poll:
            self.assertIsNone(poll_controller_system_sensors(c, 102.0))
            spy_poll.assert_not_called()

        # t=125 达到连续 25s -> 触发摇团扇 + 气泡 + 帧率 boost
        with patch.object(pet.frame_scheduler, "boost", wraps=pet.frame_scheduler.boost) as spy_boost, \
                patch.object(pet.bubble, "say", wraps=pet.bubble.say) as spy_say:
            alert = poll_controller_system_sensors(c, 125.0)
            self.assertIsNotNone(alert)
            self.assertEqual(alert.kind, "cpu_hot")
            self.assertGreaterEqual(pet.cpu_fan_until, 136.0)
            spy_boost.assert_called_once()
            spy_say.assert_called_once()
            self.assertEqual(spy_say.call_args.args[1], 6.5)

        # 2. 睡衣模式下触发 cpu_hot：同样弹气泡但不强切皮肤、不设置 cpu_fan_until
        pet.bubble.hide()
        pet.cpu_fan_until = 0.0
        self.assertEqual(c.set_skin("pajama", save=False, announce=False), "pajama")
        c.system_sensors = SystemSensorMonitor(
            battery_reader=lambda: BatteryStatus(False, True, None),
            cpu_sampler=_ConstCpu(),
        )
        c._last_sensor_poll = 0.0
        c._sensor_polled_once = False
        self.assertIsNone(poll_controller_system_sensors(c, 200.0))
        with patch.object(pet.bubble, "say", wraps=pet.bubble.say) as spy_say:
            alert_pj = poll_controller_system_sensors(c, 225.0)
            self.assertIsNotNone(alert_pj)
            self.assertEqual(alert_pj.kind, "cpu_hot")
            self.assertTrue(pet.is_pajama)
            self.assertEqual(pet.cpu_fan_until, 0.0)
            spy_say.assert_called_once()

        # 切回汉服测试防打扰矩阵
        c.set_skin("kimono", save=False, announce=False)
        pet.bubble.hide()

        def _fresh_low_bat_monitor():
            c.system_sensors = SystemSensorMonitor(
                battery_reader=lambda: BatteryStatus(True, False, 10),
                cpu_sampler=CpuLoadSampler(reader=lambda: None),
            )
            c._last_sensor_poll = 0.0
            c._sensor_polled_once = False

        # 全屏 / 暂停 / 隐藏 / 深夜勿扰 / 气泡显示中 / 面板可见 / 对话忙碌 / 拖拽中 / 专注模式 / 关闭开关 -> 全部严静默
        suppress_cases = [
            ("speech_suppressed", lambda: setattr(c, "speech_suppressed", True), lambda: setattr(c, "speech_suppressed", False)),
            ("paused", lambda: setattr(c, "paused", True), lambda: setattr(c, "paused", False)),
            ("manual_hidden", lambda: setattr(c, "manual_hidden", True), lambda: setattr(c, "manual_hidden", False)),
            ("quiet_hour", lambda: setattr(c, "local_now", lambda: datetime(2026, 11, 20, 2, 30)), lambda: setattr(c, "local_now", lambda: datetime(2026, 11, 20, 14, 0))),
            ("bubble_visible", lambda: pet.bubble.say("正在说话", 10), lambda: pet.bubble.hide()),
            ("panel_visible", lambda: c.panel.show(), lambda: c.panel.hide()),
            ("bridge_busy", lambda: setattr(c.bridge, "pending", {"id": 1, "kind": "chat"}), lambda: setattr(c.bridge, "pending", None)),
            ("dragging", lambda: setattr(pet, "dragging", True), lambda: setattr(pet, "dragging", False)),
            ("press", lambda: setattr(pet, "press", QPoint(5, 5)), lambda: setattr(pet, "press", None)),
            ("focus_mode", lambda: c.pomodoro.start(), lambda: c.pomodoro.stop()),
            ("disabled_setting", lambda: c.store.settings.__setitem__("system_sensors", False), lambda: c.store.settings.__setitem__("system_sensors", True)),
        ]
        for label, enter_fn, exit_fn in suppress_cases:
            with self.subTest(suppressed_by=label):
                _fresh_low_bat_monitor()
                enter_fn()
                try:
                    self.assertIsNone(poll_controller_system_sensors(c, 500.0))
                finally:
                    exit_fn()

        # 解除全部静默条件后，低电正常弹出气泡并置 pet.state = "idle"
        _fresh_low_bat_monitor()
        pet.state = "happy"
        with patch.object(pet.bubble, "say", wraps=pet.bubble.say) as spy_say:
            low_alert = poll_controller_system_sensors(c, 600.0)
            self.assertIsNotNone(low_alert)
            self.assertEqual(low_alert.kind, "low_battery")
            self.assertEqual(pet.state, "idle")
            spy_say.assert_called_once()

    def test_chat_panel_wave2_switches_sync_no_wheel_guard_and_zero_overflow_450x580(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(0)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        # 1. 存在且仅存在两个约定的新开关；绝无「闲时自主跳上窗口」与字体切换开关
        self.assertIsInstance(p.window_sitting, QCheckBox)
        self.assertIsInstance(p.system_sensors, QCheckBox)
        self.assertEqual(p.window_sitting.text(), "拖拽可吸附坐在活动窗口标题栏上")
        self.assertEqual(p.system_sensors.text(), "电脑低电量关心与 CPU 高负载摇扇提醒")
        self.assertIn("标题栏", p.window_sitting.text())
        self.assertTrue(bool(p.window_sitting.toolTip()))
        self.assertTrue(bool(p.system_sensors.toolTip()))

        all_checkbox_texts = [cb.text() for cb in p.findChildren(QCheckBox)]
        self.assertFalse(
            any("闲时自主跳上窗口" in txt or "自动跳上窗口" in txt for txt in all_checkbox_texts),
            f"绝不能添加闲时自主跳上窗口开关: {all_checkbox_texts}",
        )
        self.assertFalse(hasattr(p, "miku_font"))
        self.assertFalse(hasattr(p, "font_choice"))

        # 2. 滚轮防误改守卫覆盖整个设置面板
        self.assertIsInstance(getattr(p, "_miku_no_wheel_filter", None), NoWheelEventFilter)

        # 3. 450x580 最小窗零水平溢出（Tab 0 外观显示）
        tab0_scroll = p.settings_tabs.widget(0)
        self.assertIsInstance(tab0_scroll, QScrollArea)
        self.assertEqual(tab0_scroll.horizontalScrollBar().maximum(), 0)
        vp_w = tab0_scroll.viewport().width()
        for cb in (p.window_sitting, p.system_sensors):
            top_right = cb.mapTo(tab0_scroll.viewport(), QPoint(cb.width() - 1, 0))
            self.assertLessEqual(
                top_right.x(),
                vp_w,
                f"450x580 下复选框 {cb.text()} 右边界 {top_right.x()} 超出视口宽 {vp_w}",
            )

        # 同时核验 Tab 2 音乐白噪在 490x690 下仍零水平溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        tab2_scroll = p.settings_tabs.widget(2)
        self.assertIsInstance(tab2_scroll, QScrollArea)
        self.assertEqual(tab2_scroll.horizontalScrollBar().maximum(), 0)

        # 4. 双向同步 + 脏状态跟踪 + 保存持久化 + 关闭 system_sensors 清理 cpu_fan_until
        p.settings_tabs.setCurrentIndex(0)
        self.c.pet.cpu_fan_until = time.monotonic() + 30.0
        self.assertTrue(p.window_sitting.isChecked())
        self.assertTrue(p.system_sensors.isChecked())
        self.assertFalse(p.has_unsaved_settings())

        p.window_sitting.setChecked(False)
        self.assertTrue(p.has_unsaved_settings())
        p.system_sensors.setChecked(False)
        self.assertTrue(p.save(refresh_connection=False))
        self.assertFalse(p.has_unsaved_settings())
        self.assertIs(self.c.store.settings["window_sitting"], False)
        self.assertIs(self.c.store.settings["system_sensors"], False)
        self.assertEqual(self.c.pet.cpu_fan_until, 0.0)

        # 磁盘持久化校验
        disk_store = Store(self.temp)
        self.assertIs(disk_store.settings["window_sitting"], False)
        self.assertIs(disk_store.settings["system_sensors"], False)

        # sync_from_settings 反向同步回 UI
        self.c.store.settings["window_sitting"] = True
        self.c.store.settings["system_sensors"] = True
        p.sync_from_settings()
        self.assertTrue(p.window_sitting.isChecked())
        self.assertTrue(p.system_sensors.isChecked())
        self.assertFalse(p.has_unsaved_settings())

    def test_main_line_limit_pet_lifecycle_and_cold_boot_isolation(self):
        # 1. main.py 行数门禁 < 1505 且顶层不冷导入新模块
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        line_count = len(main_src.splitlines())
        self.assertLess(line_count, 1505, f"main.py 行数 {line_count} 超出 < 1505 红线")

        tree = ast.parse(main_src)
        top_mods = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        for forbidden in ("system_sensors", "window_sitting", "pet_physics"):
            self.assertNotIn(forbidden, top_mods)

        # 2. LAZY_EXPORTS 注册完整
        for sym_name, target in (
            ("SystemSensorMonitor", ("system_sensors", "SystemSensorMonitor")),
            ("poll_controller_system_sensors", ("system_sensors", "poll_controller_system_sensors")),
            ("WindowSitTarget", ("window_sitting", "WindowSitTarget")),
            ("ThrowArcState", ("pet_physics", "ThrowArcState")),
        ):
            self.assertEqual(app_bootstrap.LAZY_EXPORTS.get(sym_name), target)

        # 3. Pet 与 Controller 属性初始化与 reset_for_mode / hideEvent 清理
        c, pet = self.c, self.c.pet
        self.assertIsNone(c.system_sensors)
        self.assertEqual(c._last_sensor_poll, 0.0)
        self.assertIsNone(pet.throw_arc)
        self.assertEqual(pet.cpu_fan_until, 0.0)

        pet.throw_arc = object()
        pet.cpu_fan_until = 9999.0
        pet.reset_for_mode()
        self.assertIsNone(pet.throw_arc)
        self.assertEqual(pet.cpu_fan_until, 0.0)

        pet.show()
        pet.throw_arc = object()
        pet.cpu_fan_until = 9999.0
        pet.hide()
        self.app.processEvents()
        self.assertIsNone(pet.throw_arc)
        self.assertEqual(pet.cpu_fan_until, 0.0)

        # 4. 子进程冷启动 import main 绝不泄露加载 Wave 2 新模块
        probe = (
            "import json, sys\n"
            "import main\n"
            "leaked = [m for m in ('system_sensors', 'window_sitting', 'pet_physics') if m in sys.modules]\n"
            "print(json.dumps({'leaked': leaked}))\n"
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
        self.assertEqual(payload["leaked"], [], f"冷导入 main 泄露加载新模块: {payload['leaked']}")


if __name__ == "__main__":
    unittest.main()

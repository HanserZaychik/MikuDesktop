"""覆盖侧边自动回位机制、自主坐任务栏与自主去顶边荡秋千的单元测试与集成测试。"""
from datetime import datetime
import os
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from edge_autonomy import EdgeAutonomySchedule, plan_auto_edge, safe_return_position
import main
import screen_edge


class EdgeAutonomyPlannerTests(unittest.TestCase):
    @staticmethod
    def display(x, y, w, h, bar_h=48):
        geo = QRect(x, y, w, h)
        avail = QRect(x, y, w, h - bar_h)
        return SimpleNamespace(
            name=lambda: "DISPLAY1",
            geometry=lambda: geo,
            availableGeometry=lambda: avail,
            devicePixelRatio=lambda: 1.0,
        )

    def test_schedule_prefers_sit_and_swing_and_rotates_recent(self):
        schedule = EdgeAutonomySchedule(0.0, random.Random(39))
        counts = {"sit": 0, "swing": 0, "right": 0}
        for _ in range(180):
            choice = schedule.choose_kind(["sit", "swing", "right"])
            counts[choice] += 1
            schedule.remember(choice)
        self.assertGreater(counts["sit"], counts["right"])
        self.assertGreater(counts["swing"], counts["right"])

        # 手动放任务栏/秋千不自动跑走；手动或自动躲侧边均会定时自动回位。
        self.assertIsNone(schedule.stay_duration("sit", auto=False))
        self.assertIsNone(schedule.stay_duration("swing", auto=False))
        self.assertIsNotNone(schedule.stay_duration("left", auto=False))
        self.assertIsNotNone(schedule.stay_duration("right", auto=False))
        self.assertIsNotNone(schedule.stay_duration("sit", auto=True))
        self.assertIsNotNone(schedule.stay_duration("swing", auto=True))

    def test_plan_auto_edge_respects_taskbar_and_exposed_top_seam(self):
        screen = self.display(0, 0, 1440, 900)
        bar = QRect(0, 852, 1440, 48)
        schedule = EdgeAutonomySchedule(0.0, random.Random(7))

        sit_plan = plan_auto_edge(screen, [screen], QPoint(600, 500), 240, 254, bar, schedule, preferred_kind="sit")
        self.assertIsNotNone(sit_plan)
        self.assertEqual(sit_plan[0], "sit")
        self.assertEqual(sit_plan[1].y(), round(bar.top() - 5 - 240 * screen_edge.SEAT_Y / 512))

        swing_plan = plan_auto_edge(screen, [screen], QPoint(600, 500), 240, 254, bar, schedule, preferred_kind="swing")
        self.assertIsNotNone(swing_plan)
        self.assertEqual(swing_plan[0], "swing")
        self.assertEqual(swing_plan[1].y(), 0)

        # 上方完全拼接副屏时，不允许自动去顶边荡秋千
        above = self.display(0, -900, 1440, 900, bar_h=0)
        with patch.object(main.native, "IS_WINDOWS", True):
            blocked = plan_auto_edge(screen, [screen, above], QPoint(600, 500), 240, 254, bar, schedule, preferred_kind="swing")
            self.assertIsNone(blocked)

        # 无任务栏时，不触发自动坐任务栏
        self.assertIsNone(plan_auto_edge(screen, [screen], QPoint(600, 500), 240, 254, QRect(), schedule, preferred_kind="sit"))

    def test_safe_return_position_pulls_inward_from_side_edge(self):
        area = QRect(0, 0, 1280, 760)
        at_right = QPoint(area.right() - 240 + 1, 300)
        returned = safe_return_position(area, at_right, 240, 254, edge_kind="right")
        self.assertLessEqual(returned.x(), area.right() - 240 + 1 - 48)
        self.assertEqual(returned.y(), 300)


class EdgeAutonomyIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.enterContext(patch.object(main.native, "idle_seconds", return_value=0))
        self.clock = self.enterContext(patch.object(main.time, "monotonic", return_value=2000.0))
        temp = self.enterContext(tempfile.TemporaryDirectory())
        args = SimpleNamespace(data_dir=Path(temp), offline=True, smoke_test=True, show_panel=False)
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 26, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.c.engine.set_settings(proactive=False)
        self.c.pet.next_pose = self.c.pet.next_move = float("inf")
        self.c.idle_schedule = main.IdleGestureSchedule(2000.0, random.Random(1))
        self.c.idle_schedule._next_check = float("inf")
        self.c.fufu_schedule._next_check = float("inf")
        screen = self.app.primaryScreen().geometry()
        self.bar = QRect(screen.x(), screen.bottom() - 39, screen.width(), 40)
        self.enterContext(patch.object(screen_edge, "taskbar_rect", return_value=self.bar))
        self.addCleanup(self.dispose)

    def dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for w in (c.pet.bubble, c.pet, c.panel, c.menu):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def step_frames(self, seconds, dt=0.05):
        steps = max(1, int(round(seconds / dt)))
        for _ in range(steps):
            self.clock.return_value += dt
            self.c.pet.animate()

    def step_until(self, predicate, max_seconds=8.0, dt=0.05):
        steps = max(1, int(round(max_seconds / dt)))
        for _ in range(steps):
            if predicate():
                return True
            self.clock.return_value += dt
            self.c.pet.animate()
        return bool(predicate())

    def test_side_peek_auto_returns_to_desktop_after_stay_duration(self):
        pet = self.c.pet
        pet.show()
        self.app.processEvents()
        screen = self.app.primaryScreen().geometry()
        home = QPoint(screen.center().x(), screen.center().y())
        pet.move(home)
        pet.last_standing_pos = QPoint(home)

        # 模拟躲到右侧边
        self.assertTrue(pet.dock_at_release(QPoint(screen.right() - 1, home.y()), self.clock.return_value))
        self.assertEqual(pet.edge.kind, "right")
        self.assertIsNotNone(pet.edge.stay_seconds)
        pet.edge.stay_seconds = 3.0

        # 打开聊天面板期间不累加停留时间，不会在聊天时突然回位
        self.c.open_chat()
        self.step_frames(4.0)
        self.assertIsNotNone(pet.edge)
        self.assertEqual(pet.edge.rest_elapsed, 0.0)
        self.c.panel.hide()

        # 面板关闭后等待停留期满（open_chat 期间已渡过 PEEK_SECONDS），自动舒展并滑回桌面
        self.step_frames(3.05)  # 刚好触发 begin_edge_return，处于平滑回位途中
        self.assertIsNone(pet.edge)
        self.assertIsNotNone(pet.edge_glide)
        self.assertEqual(pet.edge_glide.mode, "return")
        self.step_frames(1.2)  # 完成回位滑行
        self.assertIsNone(pet.edge_glide)
        self.assertIsNone(pet.edge)
        self.assertLessEqual(pet.x(), self.app.primaryScreen().availableGeometry().right() - pet.width() + 1 - 48)

    def test_autonomous_sit_and_swing_roundtrip_and_respect_roam_toggle(self):
        c, pet = self.c, self.c.pet
        pet.show()
        self.app.processEvents()
        home = QPoint(pet.pos())
        pet.last_standing_pos = QPoint(home)

        # 关闭 roam 开关时绝不触发自主边缘互动
        c.store.settings["roam"] = False
        rng = Mock()
        rng.random.return_value = 0.05
        rng.uniform.return_value = 4.0
        rng.randint.return_value = 0
        rng.choices.side_effect = lambda pool, weights, k=1: [pool[0]]
        c.edge_schedule = EdgeAutonomySchedule(2000.0, rng)
        self.clock.return_value = 2100.0
        self.assertFalse(c.poll_edge_autonomy(self.clock.return_value))
        self.assertIsNone(pet.edge_glide)

        # 开启 roam：先自动坐任务栏，再自动荡秋千，均在停留期满后自动平滑回位
        c.store.settings["roam"] = True
        for kind in ("sit", "swing"):
            with self.subTest(kind=kind):
                c.edge_schedule = EdgeAutonomySchedule(self.clock.return_value, rng)
                self.clock.return_value += EdgeAutonomySchedule.FIRST_AFTER + 1.0
                with patch.object(c.edge_schedule, "choose_kind", return_value=kind):
                    self.assertTrue(c.poll_edge_autonomy(self.clock.return_value))
                self.assertIsNotNone(pet.edge_glide)
                self.assertEqual(pet.edge_glide.mode, "approach")
                self.assertEqual(pet.edge_glide.edge_kind, kind)
                # 滑行抵达边缘并进入坐姿/荡秋千
                self.assertTrue(self.step_until(lambda: pet.edge is not None, max_seconds=2.0))
                self.assertIsNone(pet.edge_glide)
                self.assertEqual(pet.edge.kind, kind)
                self.assertTrue(pet.edge.auto)
                self.assertEqual(pet.edge.stay_seconds, 4.0)
                if kind == "swing":
                    self.assertEqual(pet.y(), self.app.primaryScreen().geometry().top())
                else:
                    self.assertAlmostEqual(
                        pet.y(),
                        round(self.bar.top() - 5 - pet.width() * screen_edge.SEAT_Y / 512),
                        delta=1,
                    )
                # 停留期满自动进入回位滑行，最终精准回到初始站立位置
                self.assertTrue(self.step_until(
                    lambda: pet.edge is None and pet.edge_glide is not None and pet.edge_glide.mode == "return",
                    max_seconds=6.0,
                ))
                self.assertTrue(self.step_until(lambda: pet.edge_glide is None, max_seconds=2.0))
                self.assertIsNone(pet.edge)
                self.assertEqual(pet.pos(), home)

    def test_manual_sit_does_not_auto_leave(self):
        pet = self.c.pet
        pet.show()
        self.app.processEvents()
        self.assertTrue(pet.dock_at_release(QPoint(self.bar.center().x(), self.bar.top()), self.clock.return_value))
        self.assertEqual(pet.edge.kind, "sit")
        self.assertIsNone(pet.edge.stay_seconds)
        pet.edge.since -= 200.0
        self.step_frames(2.0)
        self.assertIsNotNone(pet.edge)
        self.assertEqual(pet.edge.kind, "sit")
        self.assertEqual(pet.edge.rest_elapsed, 0.0)


if __name__ == "__main__":
    unittest.main()

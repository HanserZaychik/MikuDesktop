"""v3.0 Wave 2B 桌面交互物理手感润色与多显示器跨屏漫步专项测试。

覆盖：
1. DragVelocityTracker：85ms 滑动窗口、停稳 >90ms 归零、限速封顶、低速死区与极短跨度防误抛；
2. ThrowArcState / create_throw_arc / step_pet_throw_arc：
   柔和抛物线运动、落地 0.22s 微回弹（3~9px）、向上轻抛弧线、单屏与不规则双屏严密钳位、
   水平撞墙衰减反弹、final_pos 合法性及落稳收口；
3. virtual_roam_span / clamp_point_to_screens / step_roam_cross_screen_y：
   单屏退化、双屏水平接壤跨屏漫步、高矮副屏 y 安全夹紧、上下分离屏与大间隙不跨黑区；
4. PetInputHandler 与 step_pet_daily_frame 端到端集成：
   轻放不误抛、快甩触发 throw_arc（和服与睡衣均支持）并持久化 final_pos、优先尊重 dock_at_release、
   60fps 帧调度与 cpu_fan_until 团扇驱动衔接。
"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    import autonomy_scheduler
    from autonomy_scheduler import AdaptiveFrameScheduler, step_pet_daily_frame
    import main
    import pet_input_handler
    from pet_physics import (
        BOUNCE_DURATION,
        MAX_ARC_DURATION,
        MAX_BOUNCE_AMP,
        MAX_DROP_PX,
        MAX_VX,
        MAX_VY,
        MIN_BOUNCE_AMP,
        MIN_VY,
        DragVelocityTracker,
        ThrowArcState,
        clamp_point_to_screens,
        create_throw_arc,
        step_pet_throw_arc,
        step_roam_cross_screen_y,
        virtual_roam_span,
    )


class _FakeScreen:
    """轻量模拟多显示器对象，仅暴露 availableGeometry / geometry / name。"""

    def __init__(self, rect: QRect, name: str = "FAKE"):
        self._rect = QRect(rect)
        self._name = name

    def availableGeometry(self) -> QRect:
        return QRect(self._rect)

    def geometry(self) -> QRect:
        return QRect(self._rect)

    def name(self) -> str:
        return self._name


def _rect_covered_by_screens(rect: QRect, screens: list[QRect]) -> bool:
    """校验桌宠矩形四角与中心是否全部落在有效屏幕联合区内（无黑区越界）。"""
    probe_points = (
        rect.topLeft(),
        rect.topRight(),
        rect.bottomLeft(),
        rect.bottomRight(),
        rect.center(),
    )
    return all(any(scr.contains(pt) for scr in screens) for pt in probe_points)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class DragVelocityTrackerTests(unittest.TestCase):
    def test_sliding_window_ignores_old_motion_and_measures_uniform_speed(self):
        tracker = DragVelocityTracker(window_sec=0.085)
        # 500ms 前的高速甩动不应污染最近 85ms 窗口的匀速移动
        tracker.push(QPoint(0, 0), 1.000)
        tracker.push(QPoint(500, 0), 1.020)
        # 最近 60ms 内匀速 200 px/s 向右、-120 px/s 向上
        tracker.push(QPoint(500, 300), 1.500)
        tracker.push(QPoint(504, 297), 1.520)
        tracker.push(QPoint(508, 295), 1.540)
        tracker.push(QPoint(512, 293), 1.560)
        vx, vy = tracker.release_velocity(1.570)
        self.assertAlmostEqual(vx, 200.0, delta=8.0)
        self.assertAlmostEqual(vy, -116.7, delta=15.0)

    def test_stale_release_after_90ms_returns_zero(self):
        tracker = DragVelocityTracker(window_sec=0.085)
        tracker.push(QPoint(100, 200), 2.000)
        tracker.push(QPoint(130, 200), 2.020)
        tracker.push(QPoint(160, 200), 2.040)
        # 停稳超过 90ms 后松手，绝不误抛
        self.assertEqual(tracker.release_velocity(2.135), (0.0, 0.0))
        # 若在 90ms 内松手则保留惯性
        vx, _ = tracker.release_velocity(2.055)
        self.assertGreater(vx, 300.0)

    def test_velocity_clamps_to_strict_bounds(self):
        tracker = DragVelocityTracker()
        # 向右上超高速猛甩
        tracker.push(QPoint(0, 500), 3.000)
        tracker.push(QPoint(300, 100), 3.020)
        tracker.push(QPoint(600, -300), 3.040)
        vx, vy = tracker.release_velocity(3.045)
        self.assertEqual(vx, MAX_VX)
        self.assertEqual(vy, MIN_VY)

        # 向左下超高速猛甩
        tracker.reset()
        tracker.push(QPoint(800, 0), 4.000)
        tracker.push(QPoint(400, 300), 4.020)
        tracker.push(QPoint(0, 600), 4.040)
        vx2, vy2 = tracker.release_velocity(4.045)
        self.assertEqual(vx2, -MAX_VX)
        self.assertEqual(vy2, MAX_VY)

    def test_deadzone_blocks_gentle_placement_and_allows_directional_flicks(self):
        tracker = DragVelocityTracker()
        # 缓慢精细摆放：vx=40, vy=20 -> hypot=44.7 < 95 -> 归零
        tracker.push(QPoint(100, 100), 5.000)
        tracker.push(QPoint(102, 101), 5.050)
        self.assertEqual(tracker.release_velocity(5.055), (0.0, 0.0))

        # 纯水平刚过 85 px/s 门限
        tracker.reset()
        tracker.push(QPoint(100, 100), 6.000)
        tracker.push(QPoint(109, 100), 6.100)
        # 窗口 85ms 锚点距离 100ms <= 120ms，速度 90 px/s >= 85
        vx, vy = tracker.release_velocity(6.105)
        self.assertAlmostEqual(vx, 90.0, delta=2.0)
        self.assertEqual(vy, 0.0)

        # 向上轻抛 vy = -110 <= -95 触发
        tracker.reset()
        tracker.push(QPoint(100, 300), 7.000)
        tracker.push(QPoint(100, 295), 7.045)
        vx_u, vy_u = tracker.release_velocity(7.050)
        self.assertEqual(vx_u, 0.0)
        self.assertLessEqual(vy_u, -95.0)

        # 极短瞬时连发事件（< 5ms 跨度）绝不误抛
        tracker.reset()
        tracker.push(QPoint(100, 100), 8.0000)
        tracker.push(QPoint(300, 100), 8.0005)
        self.assertEqual(tracker.release_velocity(8.0010), (0.0, 0.0))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class ThrowArcAndMultiScreenTests(unittest.TestCase):
    def test_parabolic_arc_then_damped_bounce_and_max_drop_guard(self):
        screen = QRect(0, 0, 1920, 1040)
        w, h = 270, 284
        # 从屏幕偏高处（y=120）水平快甩：自然微滑落不超过 MAX_DROP_PX，绝不从顶砸到底部
        arc = create_throw_arc(QPoint(400, 120), 300.0, 20.0, w, h, screens=[screen])
        self.assertIsInstance(arc, ThrowArcState)
        self.assertLessEqual(arc.floor_y - 120.0, MAX_DROP_PX + 1e-6)
        self.assertTrue(screen.contains(QRect(arc.final_pos.x(), arc.final_pos.y(), w, h)))

        phases = []
        arc_time = 0.0
        bounce_ys = []
        bounce_floor = None
        carry_nonzero = False
        dt = 1.0 / 60.0
        for _ in range(90):
            prev_phase = arc.phase
            pos = arc.step(dt, screens=[screen])
            self.assertTrue(
                screen.contains(QRect(pos.x(), pos.y(), w, h)),
                f"抛物帧 {pos} 超出单屏边界 {screen}",
            )
            phases.append(arc.phase)
            if prev_phase == "arc":
                arc_time += dt
                if arc.phase == "bounce":
                    bounce_floor = arc.bounce_floor_y
            if arc.phase == "bounce":
                bounce_ys.append(arc.y)
            if abs(arc.carry_vx) > 1.0 or abs(arc.carry_vy) > 1.0:
                carry_nonzero = True
            if arc.finished:
                break

        self.assertTrue(arc.finished)
        self.assertIn("arc", phases)
        self.assertIn("bounce", phases)
        self.assertEqual(phases[-1], "done")
        self.assertLessEqual(arc_time, MAX_ARC_DURATION + dt + 1e-6)
        self.assertLessEqual(arc.total_elapsed, MAX_ARC_DURATION + BOUNCE_DURATION + 0.04)
        self.assertTrue(carry_nonzero)
        # 微回弹振幅落在 [3, 9] px 内，且先轻微上弹再归零落稳
        self.assertGreaterEqual(arc.bounce_amp, MIN_BOUNCE_AMP)
        self.assertLessEqual(arc.bounce_amp, MAX_BOUNCE_AMP)
        self.assertIsNotNone(bounce_floor)
        max_up_bounce = bounce_floor - min(bounce_ys)
        self.assertGreaterEqual(max_up_bounce, MIN_BOUNCE_AMP - 0.8)
        self.assertLessEqual(max_up_bounce, MAX_BOUNCE_AMP + 0.5)
        self.assertAlmostEqual(arc.y, bounce_floor, delta=0.5)
        self.assertLessEqual(abs(arc.pos().x() - arc.final_pos.x()), 2)
        self.assertLessEqual(abs(arc.pos().y() - arc.final_pos.y()), 2)

    def test_upward_toss_rises_gently_then_lands_between_origin_and_floor(self):
        screen = QRect(0, 0, 1920, 1040)
        w, h = 270, 284
        origin = QPoint(600, 460)
        arc = create_throw_arc(origin, 140.0, -200.0, w, h, screens=[screen])

        min_y = origin.y()
        for _ in range(90):
            pos = arc.step(1.0 / 60.0, screens=[screen])
            min_y = min(min_y, pos.y())
            self.assertTrue(screen.contains(QRect(pos.x(), pos.y(), w, h)))
            if arc.finished:
                break

        self.assertTrue(arc.finished)
        # 先沿柔和弧线上升到原释放高度上方
        self.assertLess(min_y, origin.y() - 8)
        # 落稳在原释放高度与屏幕底边之间的温柔落点
        screen_bottom_y = screen.bottom() - h + 1
        self.assertGreaterEqual(arc.pos().y(), origin.y())
        self.assertLessEqual(arc.pos().y(), screen_bottom_y)
        self.assertTrue(screen.contains(QRect(arc.final_pos.x(), arc.final_pos.y(), w, h)))

    def test_wall_collision_clamps_and_rebounds_softly_without_leaving_screen(self):
        screen = QRect(0, 0, 1920, 1040)
        w, h = 270, 284
        # 紧贴右边界向右猛甩
        start_x = screen.right() - w + 1 - 12
        arc = create_throw_arc(QPoint(start_x, 500), 420.0, 0.0, w, h, screens=[screen])
        rebounded = False
        for _ in range(80):
            pos = arc.step(1.0 / 60.0, screens=[screen])
            self.assertTrue(screen.contains(QRect(pos.x(), pos.y(), w, h)))
            if arc.phase == "arc" and arc.vx < 0.0:
                rebounded = True
                self.assertGreaterEqual(arc.vx, -MAX_VX * 0.26)
            if arc.finished:
                break
        self.assertTrue(arc.finished)
        self.assertTrue(rebounded, "撞虚拟桌面右外边界时应触发柔和衰减反弹")
        self.assertTrue(screen.contains(QRect(arc.final_pos.x(), arc.final_pos.y(), w, h)))

    def test_irregular_dual_monitors_never_enter_dead_black_zone(self):
        # 主屏 1920x1040，右侧矮副屏 1280x720 顶部下沉 160px（bottom=879，顶部与底部均有不规则黑区）
        scr_left = QRect(0, 0, 1920, 1040)
        scr_right = QRect(1920, 160, 1280, 720)
        screens = [scr_left, scr_right]
        w, h = 270, 284

        # 场景 1：从左屏高处（y=40）向右猛甩跨屏，不得进入右屏上方 [1920..3199, 0..159] 黑区
        arc_top = create_throw_arc(QPoint(1620, 40), 420.0, -80.0, w, h, screens=screens)
        for _ in range(90):
            pos = arc_top.step(1.0 / 60.0, screens=screens)
            self.assertTrue(
                _rect_covered_by_screens(QRect(pos.x(), pos.y(), w, h), screens),
                f"高处跨屏帧 {pos} 落入黑区",
            )
            if arc_top.finished:
                break
        self.assertTrue(_rect_covered_by_screens(QRect(arc_top.final_pos.x(), arc_top.final_pos.y(), w, h), screens))

        # 场景 2：从左屏底边（y=756）向右猛甩跨屏，不得进入右屏下方 [1920..3199, 880..1039] 黑区
        arc_bot = create_throw_arc(QPoint(1620, 756), 420.0, 120.0, w, h, screens=screens)
        for _ in range(90):
            pos = arc_bot.step(1.0 / 60.0, screens=screens)
            self.assertTrue(
                _rect_covered_by_screens(QRect(pos.x(), pos.y(), w, h), screens),
                f"低处跨屏帧 {pos} 落入黑区",
            )
            if arc_bot.finished:
                break
        self.assertTrue(_rect_covered_by_screens(QRect(arc_bot.final_pos.x(), arc_bot.final_pos.y(), w, h), screens))

    def test_virtual_roam_span_single_adjacent_tall_short_and_separated_layouts(self):
        w, h = 270, 284
        scr_a = _FakeScreen(QRect(0, 0, 1920, 1040), "A")
        pet_rect = QRect(1500, 756, w, h)

        # 1) 单屏严格退化为当前屏幕可用区
        self.assertEqual(virtual_roam_span(pet_rect, [scr_a]), QRect(0, 0, 1920, 1040))

        # 2) 双屏水平接壤（0px 接缝与 <=8px 容差均合并）
        scr_b = _FakeScreen(QRect(1920, 0, 1920, 1040), "B")
        span_dual = virtual_roam_span(pet_rect, [scr_a, scr_b])
        self.assertEqual(span_dual.left(), 0)
        self.assertEqual(span_dual.right(), 3839)
        self.assertEqual(span_dual.top(), 0)
        self.assertEqual(span_dual.bottom(), 1039)

        scr_b_gap = _FakeScreen(QRect(1926, 0, 1280, 1040), "B_GAP6")
        span_gap6 = virtual_roam_span(pet_rect, [scr_a, scr_b_gap])
        self.assertEqual(span_gap6.right(), 1926 + 1280 - 1)

        # 3) 高矮副屏：垂直覆盖 >=50% 桌宠身高时允许合并，并能通过 step_roam_cross_screen_y 安全夹紧 y
        scr_short_ok = _FakeScreen(QRect(1920, 180, 1280, 760), "SHORT_OK")  # bottom=939, 与 [756..1039] 重叠 184px > 50%
        span_short = virtual_roam_span(pet_rect, [scr_a, scr_short_ok])
        self.assertEqual(span_short.left(), 0)
        self.assertEqual(span_short.right(), 1920 + 1280 - 1)
        safe_x, safe_y = step_roam_cross_screen_y(
            1840.0, 756.0, w, h, [scr_a, scr_short_ok], dt=0.016, target_x=2100.0,
        )
        self.assertTrue(
            _rect_covered_by_screens(
                QRect(round(safe_x), round(safe_y), w, h),
                [scr_a.availableGeometry(), scr_short_ok.availableGeometry()],
            ),
            f"高矮副屏跨缝位置 ({safe_x}, {safe_y}) 必须完全在可见工作区内",
        )
        self.assertLessEqual(round(safe_y) + h - 1, scr_short_ok.availableGeometry().bottom())

        # 4) 上下分离屏：绝不横向合并跨黑区
        scr_below = _FakeScreen(QRect(0, 1080, 1920, 1040), "BELOW")
        self.assertEqual(virtual_roam_span(pet_rect, [scr_a, scr_below]), QRect(0, 0, 1920, 1040))

        # 5) 水平存在大间隙（>8px）的分离屏：不跨黑区
        scr_far = _FakeScreen(QRect(2020, 0, 1280, 1040), "FAR")
        self.assertEqual(virtual_roam_span(pet_rect, [scr_a, scr_far]), QRect(0, 0, 1920, 1040))

        # 6) 矮副屏底部完全高于桌宠（无垂直覆盖）：不盲目合并进下方黑区
        scr_high_only = _FakeScreen(QRect(1920, 0, 1280, 600), "HIGH_ONLY")
        self.assertEqual(virtual_roam_span(pet_rect, [scr_a, scr_high_only]), QRect(0, 0, 1920, 1040))

        # 7) clamp_point_to_screens 对越界点返回 hit=True 且夹紧在屏幕内
        cx, cy, hit = clamp_point_to_screens(-100.0, 9999.0, w, h, [scr_a])
        self.assertTrue(hit)
        self.assertEqual((cx, cy), (0.0, float(1040 - h)))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Wave2BIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w2b-", dir=Path(__file__).parent)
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
        for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def _mouse_event(self, ev_type, global_pt: QPoint, btn, btns) -> QMouseEvent:
        local = self.c.pet.mapFromGlobal(global_pt)
        return QMouseEvent(ev_type, QPointF(local), QPointF(global_pt), btn, btns, Qt.NoModifier)

    def test_gentle_release_does_not_throw_and_keeps_exact_placement(self):
        pet = self.c.pet
        area = pet.area()
        start = QPoint(area.left() + 300, area.top() + 260)
        pet.move(start)
        pet.world_x = float(start.x())

        t = [100.0]
        with patch.object(pet_input_handler.time, "monotonic", side_effect=lambda: t[0]), \
                patch.object(pet, "dock_at_release", return_value=False):
            anchor = start + QPoint(pet.width() // 2, pet.height() // 2)
            pet.mousePressEvent(self._mouse_event(QEvent.MouseButtonPress, anchor, Qt.LeftButton, Qt.LeftButton))
            t[0] = 100.030
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(12, 4), Qt.NoButton, Qt.LeftButton))
            t[0] = 100.060
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(14, 5), Qt.NoButton, Qt.LeftButton))
            # 停稳超过 90ms 再松手
            t[0] = 100.200
            pet.mouseReleaseEvent(self._mouse_event(QEvent.MouseButtonRelease, anchor + QPoint(14, 5), Qt.LeftButton, Qt.NoButton))

        self.assertIsNone(pet.throw_arc)
        self.assertEqual(self.c.store.settings["position"], [pet.x(), pet.y()])

    def test_fast_flick_triggers_throw_arc_persists_final_pos_and_completes_cleanly(self):
        c, pet = self.c, self.c.pet
        area = pet.area()
        start = QPoint(area.left() + 220, area.top() + 220)
        pet.move(start)
        pet.world_x = float(start.x())
        pet.show()

        t = [200.0]
        with patch.object(pet_input_handler.time, "monotonic", side_effect=lambda: t[0]), \
                patch.object(pet, "dock_at_release", return_value=False):
            anchor = start + QPoint(pet.width() // 2, pet.height() // 2)
            pet.mousePressEvent(self._mouse_event(QEvent.MouseButtonPress, anchor, Qt.LeftButton, Qt.LeftButton))
            t[0] = 200.020
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(14, 0), Qt.NoButton, Qt.LeftButton))
            t[0] = 200.040
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(32, -4), Qt.NoButton, Qt.LeftButton))
            t[0] = 200.060
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(52, -8), Qt.NoButton, Qt.LeftButton))
            t[0] = 200.068
            pet.mouseReleaseEvent(self._mouse_event(QEvent.MouseButtonRelease, anchor + QPoint(52, -8), Qt.LeftButton, Qt.NoButton))

        self.assertIsNotNone(pet.throw_arc)
        predicted = QPoint(pet.throw_arc.final_pos)
        # 松手瞬间持久化预测安全落点，而非半空坐标
        self.assertEqual(c.store.settings["position"], [predicted.x(), predicted.y()])
        self.assertTrue(area.contains(QRect(predicted.x(), predicted.y(), pet.width(), pet.height())))

        # 抛物期间帧调度强制 60fps
        force_60, active = pet.frame_scheduler.compute_daily_activity(pet, pet.pose, 200.07)
        self.assertTrue(force_60)
        self.assertTrue(active)

        # 通过 step_pet_daily_frame 步进直至落地微回弹结束
        now = 200.068
        for _ in range(90):
            now += 1.0 / 60.0
            step_pet_daily_frame(pet, now, 1.0 / 60.0)
            self.assertTrue(area.contains(pet.geometry()))
            if pet.throw_arc is None:
                break

        self.assertIsNone(pet.throw_arc)
        self.assertEqual(pet.carry_velocity, QPointF())
        self.assertEqual(pet.velocity, 0.0)
        self.assertEqual(pet.last_standing_pos, pet.pos())
        self.assertEqual(pet.world_x, float(pet.x()))

    def test_fast_flick_respects_dock_at_release_priority(self):
        c, pet = self.c, self.c.pet
        area = pet.area()
        start = QPoint(area.left() + 260, area.top() + 260)
        pet.move(start)
        pet.world_x = float(start.x())

        t = [300.0]
        fake_edge = SimpleNamespace(kind="sit", target=QPoint(start.x() + 40, area.bottom() - pet.height() + 1))

        def fake_dock(_pointer, _now):
            pet.edge = fake_edge
            return True

        with patch.object(pet_input_handler.time, "monotonic", side_effect=lambda: t[0]), \
                patch.object(pet, "dock_at_release", side_effect=fake_dock) as spy_dock:
            anchor = start + QPoint(pet.width() // 2, pet.height() // 2)
            pet.mousePressEvent(self._mouse_event(QEvent.MouseButtonPress, anchor, Qt.LeftButton, Qt.LeftButton))
            t[0] = 300.020
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(24, 0), Qt.NoButton, Qt.LeftButton))
            t[0] = 300.040
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(54, 0), Qt.NoButton, Qt.LeftButton))
            t[0] = 300.048
            pet.mouseReleaseEvent(self._mouse_event(QEvent.MouseButtonRelease, anchor + QPoint(54, 0), Qt.LeftButton, Qt.NoButton))

        spy_dock.assert_called_once()
        self.assertIsNone(pet.throw_arc, "dock_at_release 成功时严禁覆盖触发 throw_arc")
        self.assertEqual(c.store.settings["position"], [fake_edge.target.x(), fake_edge.target.y()])
        pet.edge = None

    def test_mouse_press_and_cancel_touch_interrupt_active_throw_arc(self):
        pet = self.c.pet
        area = pet.area()
        pet.move(area.left() + 240, area.top() + 200)
        pet.throw_arc = create_throw_arc(pet.pos(), 280.0, -90.0, pet.width(), pet.height(), screens=[area])
        self.assertIsNotNone(pet.throw_arc)

        # 左键按住立刻中断抛物
        center = pet.geometry().center()
        pet.mousePressEvent(self._mouse_event(QEvent.MouseButtonPress, center, Qt.LeftButton, Qt.LeftButton))
        self.assertIsNone(pet.throw_arc)
        pet.cancel_touch()

        # cancel_touch 也必须清理活跃抛物
        pet.throw_arc = create_throw_arc(pet.pos(), -260.0, 0.0, pet.width(), pet.height(), screens=[area])
        pet.cancel_touch()
        self.assertIsNone(pet.throw_arc)

    def test_pajama_skin_supports_throw_arc(self):
        c, pet = self.c, self.c.pet
        c.set_skin("pajama", save=False, announce=False)
        area = pet.area()
        start = QPoint(area.left() + 260, area.top() + 220)
        pet.move(start)
        pet.world_x = float(start.x())

        t = [400.0]
        with patch.object(pet_input_handler.time, "monotonic", side_effect=lambda: t[0]):
            anchor = start + QPoint(pet.width() // 2, pet.height() // 2)
            pet.mousePressEvent(self._mouse_event(QEvent.MouseButtonPress, anchor, Qt.LeftButton, Qt.LeftButton))
            t[0] = 400.020
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(22, 0), Qt.NoButton, Qt.LeftButton))
            t[0] = 400.040
            pet.mouseMoveEvent(self._mouse_event(QEvent.MouseMove, anchor + QPoint(48, 0), Qt.NoButton, Qt.LeftButton))
            t[0] = 400.048
            pet.mouseReleaseEvent(self._mouse_event(QEvent.MouseButtonRelease, anchor + QPoint(48, 0), Qt.LeftButton, Qt.NoButton))

        self.assertIsNotNone(pet.throw_arc)
        self.assertTrue(step_pet_throw_arc(pet, 400.064, 1.0 / 60.0))

    def test_step_pet_daily_frame_cross_screen_roam_on_dual_monitors(self):
        c, pet = self.c, self.c.pet
        scr_a = _FakeScreen(QRect(0, 0, 1920, 1040), "A")
        scr_b = _FakeScreen(QRect(1920, 120, 1280, 820), "B")  # bottom=939
        w, h = pet.width(), pet.height()

        pet.move(1700, 750)
        pet.world_x = 1700.0
        pet.target_x = 2050.0
        pet.until = 0.0
        pet.next_pose = float("inf")
        pet.next_move = float("inf")
        pet.atmosphere = ""
        c.store.settings["roam"] = True
        c.last_idle = 0.0

        with patch.object(autonomy_scheduler.QApplication, "screens", return_value=[scr_a, scr_b]):
            now = 600.0
            for _ in range(180):
                now += 0.05
                step_pet_daily_frame(pet, now, 0.05)
                self.assertTrue(
                    _rect_covered_by_screens(
                        pet.geometry(),
                        [scr_a.availableGeometry(), scr_b.availableGeometry()],
                    ),
                    f"双屏跨屏漫步帧 {pet.geometry()} 不得落入高矮屏黑区",
                )
                if pet.x() >= 1960:
                    break

        self.assertGreaterEqual(pet.x(), 1960, "桌宠应能平滑跨越水平接壤双屏接缝进入副屏")
        self.assertLessEqual(pet.y() + h - 1, scr_b.availableGeometry().bottom())

    def test_step_pet_daily_frame_cpu_fan_until_drives_hand_fan(self):
        c, pet = self.c, self.c.pet
        c.set_skin("kimono", save=False, announce=False)
        pet.atmosphere = ""
        c.ambience.umbrella = 0.0
        pet.hand_fan.reset()
        pet.until = 0.0
        pet.next_pose = float("inf")
        pet.next_move = float("inf")
        pet.action_busy_until = 0.0
        pet.pending_action = "none"
        pet.comfort.kind = None

        now = 700.0
        pet.cpu_fan_until = now + 5.0
        for _ in range(12):
            now += 0.05
            step_pet_daily_frame(pet, now, 0.05)
        self.assertGreater(pet.hand_fan.lift, 0.0, "cpu_fan_until > now 时应驱动团扇抬起扇风")

        # 过期后自然收起团扇
        now = 710.0
        for _ in range(40):
            now += 0.05
            step_pet_daily_frame(pet, now, 0.05)
        self.assertEqual(pet.hand_fan.lift, 0.0, "cpu_fan_until 过期且非炎热天气时应自然收起团扇")


if __name__ == "__main__":
    unittest.main()

"""桌宠鼠标按压、拖拽、摸头连拍、抚摸检测、双击、触摸复位与 Windows 透明穿透分发。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import time

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from behavior import HeadStroke
import companion
import native
from pet_physics import DragVelocityTracker, create_throw_arc
import screen_edge


class PetInputHandler:
    """集中处理 Pet 的鼠标交互、摸头连拍与底层 WM_NCHITTEST 穿透判定。"""

    POUT_BUBBLE_COOLDOWN = 15.0
    SOOTHE_BUBBLE_COOLDOWN = 8.0

    def __init__(self, pet):
        self.pet = pet
        self._last_pout_bubble_at = float("-inf")
        self._last_soothe_bubble_at = float("-inf")
        self._velocity_tracker = DragVelocityTracker()
        self._press_pos = None
        self._press_time = None
        if not hasattr(pet, "throw_arc"):
            pet.throw_arc = None

    def _can_show_touch_bubble(self) -> bool:
        c = self.pet.controller
        return bool(
            not c.closing
            and c.active_mode == "normal"
            and not c.paused
            and not c.manual_hidden
            and not c.speech_suppressed
            and not (c.delivery is not None and c.delivery.active)
            and not (c.bridge is not None and c.bridge.busy)
        )

    def _maybe_say_touch_bubble(self, kind: str, now: float) -> bool:
        if not self._can_show_touch_bubble():
            return False
        if kind == "pout":
            if 0.0 <= now - self._last_pout_bubble_at < self.POUT_BUBBLE_COOLDOWN:
                return False
            line_fn = companion.headpat_pout_line
            fallback = "唔…别一直拍脑袋啦，双马尾要被摸乱掉咯！"
        else:
            if 0.0 <= now - self._last_soothe_bubble_at < self.SOOTHE_BUBBLE_COOLDOWN:
                return False
            line_fn = companion.headpat_soothe_line
            fallback = "好吧好吧…这么轻地顺毛，那就原谅你啦♪"
        line = ""
        if callable(line_fn):
            try:
                line = str(line_fn() or "").strip()
            except Exception:
                line = ""
        line = line or fallback
        self.pet.bubble.say(line, 4.5, animate_mouth=False)
        if kind == "pout":
            self._last_pout_bubble_at = now
        else:
            self._last_soothe_bubble_at = now
        return True

    def cancel_touch(self):
        pet = self.pet
        was_dragging = pet.dragging
        pet.head_stroke = None
        pet.cancel_head_taps()
        pet.touch_mood.reset()
        pet.press = None
        pet.pressed_head = False
        pet.dragging = False
        pet.drag_from_side_or_swing = False
        pet.last_drag_pos = None
        pet.carry_velocity = QPointF()
        pet.throw_arc = None
        self._press_pos = None
        self._press_time = None
        self._velocity_tracker.reset()
        if not pet.controller.closing:
            pet.keep_on_screen(reset_motion=was_dragging)

    def native_event(self, event_type, message):
        """处理 Windows WM_NCHITTEST 透明区域鼠标穿透；未拦截时返回 None 交由 QWidget 基类。"""
        pet = self.pet
        if native.IS_WINDOWS and bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            addr = int(message) if message is not None else 0
            if addr:
                msg = wintypes.MSG.from_address(addr)
                if msg.message == 0x0084:  # Let transparent parts pass mouse input through.
                    if pet.work_mode:
                        return True, -1
                    # Windows can query a point other than the current cursor.
                    # WM_NCHITTEST carries signed screen coordinates in physical pixels.
                    point = wintypes.POINT(
                        ctypes.c_short(msg.lParam & 0xFFFF).value,
                        ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value,
                    )
                    if native.user32.ScreenToClient(wintypes.HWND(msg.hWnd), ctypes.byref(point)):
                        raw_point = QPointF(point.x / pet.devicePixelRatioF(), point.y / pet.devicePixelRatioF())
                        local = pet.weather_contact(raw_point)
                        if (
                            not pet._hit_test(local.x(), local.y())
                            and not pet.controller.festival_play.at_stocking(raw_point)
                        ):
                            return True, -1
        return None

    def mouse_press(self, event):
        pet = self.pet
        now = time.monotonic()
        pet.frame_scheduler.note_activity(now)
        if event.button() == Qt.RightButton:
            pet.cancel_head_taps()
            pet.controller.menu.popup(event.globalPosition().toPoint())
        elif event.button() == Qt.LeftButton:
            if pet.throw_arc is not None:
                pet.throw_arc = None
                pet.carry_velocity = QPointF()
                pet.world_x = float(pet.x())
            self._velocity_tracker.reset()
            self._press_pos = QPoint(pet.pos())
            self._press_time = now
            if pet.edge_glide is not None:
                pet.cancel_edge_glide(snap_home=False)
                pet.world_x = float(pet.x())
            pet.head_tap_timer.stop()
            pet.press = event.globalPosition().toPoint()
            pet.drag_from_side_or_swing = pet.edge is not None and pet.edge.kind in ("left", "right", "swing")
            point = pet.edge_contact(event.position())
            pet.pressed_head = pet.controller.active_mode == "normal" and pet._head_hit(point.x(), point.y())
            pet.head_stroke = (
                HeadStroke(now)
                if pet.pressed_head and pet.touch_mood.level(now) > 0.02
                else None
            )
            if not pet.pressed_head:
                pet.cancel_head_taps()
            pet.drag_offset = (
                point.toPoint()
                if pet.edge is not None or pet.controller.ambience.umbrella
                else pet.press - pet.pos()
            )
            pet.dragging = False
            pet.target_x = None
            pet.velocity = 0.0  # A held pet stays under the pointer until release.

    def mouse_move(self, event):
        pet = self.pet
        if pet.press is not None and event.buttons() & Qt.LeftButton:
            now = time.monotonic()
            pet.frame_scheduler.note_activity(now)
            point = event.globalPosition().toPoint()
            if pet.head_stroke:
                delta = point - pet.press
                complete = pet.head_stroke.complete
                if pet.head_stroke.move(delta.x() / pet.width(), delta.y() / pet.width(), now):
                    if pet.head_stroke.complete and not complete:
                        if pet.receive_comfort("soothed"):
                            self._maybe_say_touch_bubble("soothe", now)
                            pet.controller.play_voice_event("headpat")
                    return
                pet.head_stroke = None
            if not pet.dragging and (point - pet.press).manhattanLength() > 5:
                pet.comfort.kind = None
                if pet.edge is not None:
                    if pet.edge.kind in ("left", "right"):
                        pet.peek_out = screen_edge.PeekUnfold(
                            pet.edge.kind,
                            screen_edge.rig_point(pet.width(), pet.drag_offset),
                            pet.edge.painted_age,
                            now,
                            play=pet.edge.play,
                        )
                        pet.peek_cache = screen_edge.PeekCache()
                        pet.edge = None
                        pet.rendered = QImage()
                    else:
                        pet.leave_edge(restore_standing=False)
                pet.interrupt_fufu(immediate=True)
                pet.throw_arc = None
                self._velocity_tracker.reset()
                pet.dragging = True
                pet.cancel_head_taps()
                if pet.controller.active_mode == "normal":
                    pet.touch_mood.begin_drag(now)
                pet.last_drag_pos = pet.pos()
                pet.pressed_head = False
                pet.pending_action = "none"
                pet.pending_action_manual = False
                pet.action_busy_until = 0.0
                pet.controller.interrupt_action_feedback()
                pet.frame_scheduler.boost(pet.timer, now)
            if pet.dragging:
                pet.move(point - pet.drag_offset)
                pet.world_x = float(pet.x())
                self._velocity_tracker.push(pet.pos(), now)

    def mouse_release(self, event):
        pet = self.pet
        if event.button() != Qt.LeftButton or pet.press is None:
            return
        try:
            now = time.monotonic()
            pet.frame_scheduler.note_activity(now)
            if pet.dragging:
                if pet.controller.active_mode == "normal":
                    if pet.touch_mood.held_pout(now) > 0.02:
                        pet.controller.desktop_state.note("held_pout", now)
                    pet.touch_mood.end_drag(now)
                docked = pet.dock_at_release(event.globalPosition().toPoint(), now)
                arc = None
                if not docked:
                    vx, vy = self._velocity_tracker.release_velocity(now)
                    disp = self._velocity_tracker.recent_displacement(now)
                    if (
                        pet.controller.active_mode == "normal"
                        and (vx != 0.0 or vy != 0.0)
                        and disp >= 20.0
                        and not pet.controller.paused
                        and not pet.controller.manual_hidden
                        and not pet.ambient_suppressed
                    ):
                        arc = create_throw_arc(
                            pet.pos(),
                            vx,
                            vy,
                            pet.width(),
                            pet.height(),
                            screens=None,
                        )
                        pet.throw_arc = arc
                        if pet.pos() != arc.pos():
                            pet.move(arc.pos())
                        pet.world_x = float(pet.x())
                        pet.target_x = None
                        pet.velocity = 0.0
                        pet.last_standing_pos = QPoint(arc.final_pos)
                        pet.frame_scheduler.boost(pet.timer, now)
                    else:
                        pet.throw_arc = None
                        pet.keep_on_screen(reset_motion=True)
                        pet.last_standing_pos = QPoint(pet.pos())
                else:
                    pet.throw_arc = None
                if docked and pet.edge is not None and (
                    pet.edge.kind in ("left", "right") or getattr(pet.edge, "target_hwnd", 0)
                ):
                    # 侧边探头与外部窗口标题栏坐姿均属临时附着位，不覆盖常规桌面站立落位。
                    pet.controller.store.settings["position"] = pet.saved_position()
                elif arc is not None:
                    pet.controller.store.settings["position"] = [arc.final_pos.x(), arc.final_pos.y()]
                else:
                    settled = pet.edge.target if docked else pet.pos()
                    pet.controller.store.settings["position"] = [settled.x(), settled.y()]
                pet.controller.save_settings_safe()
                pet.next_move = now + 45
            elif pet.head_stroke and pet.head_stroke.moved:
                pet.cancel_head_taps()
            elif (
                pet.controller.festival_play.at_stocking(event.position())
                and pet.controller.festival_play.at_stocking(pet.mapFromGlobal(pet.press))
            ):
                pet.controller.festival_play.fill_stocking()
            elif pet.pressed_head:
                # The release following MouseButtonDblClick is a real second tap.
                pet.pending_head_taps.append(now)
                if pet.touch_mood.recent_pats(now) + len(pet.pending_head_taps) >= 3:
                    pet.confirm_head_taps()
                else:
                    pet.head_tap_timer.start(QApplication.doubleClickInterval())
            elif pet.controller.active_mode == "normal":
                pet.state = "happy"
                action = "curious" if pet.edge is not None else pet.director.choose("touch", remember=False)
                pet.perform_action(action, manual=True, interrupt=pet.motion.fufu_active)
        finally:
            pet.press = None
            pet.pressed_head = False
            pet.dragging = False
            pet.drag_from_side_or_swing = False
            pet.head_stroke = None
            self._press_pos = None
            self._press_time = None
            self._velocity_tracker.reset()

    def cancel_head_taps(self):
        pet = self.pet
        pet.head_tap_timer.stop()
        pet.pending_head_taps.clear()
        pet.head_double = False

    def confirm_head_taps(self):
        pet = self.pet
        if pet.controller.active_mode != "normal":
            self.cancel_head_taps()
            return
        triggered_pout = False
        for stamp in pet.pending_head_taps:
            pet.touch_mood.pat(stamp)
            pet.controller.desktop_state.note("headpat", stamp)
            if pet.touch_mood.recent_pats(stamp) >= 3:
                pet.controller.desktop_state.note("pat_pout", stamp)
                triggered_pout = True
        self.cancel_head_taps()
        now = time.monotonic()
        if pet.touch_mood.level(now) > 0.02:
            pet.pending_action = "none"
            pet.pending_action_manual = False
            pet.controller.interrupt_action_feedback()
            pet.frame_scheduler.boost(pet.timer, now)
            if triggered_pout:
                self._maybe_say_touch_bubble("pout", now)
                pet.controller.play_voice_event("headpat_triple")
        elif pet.perform_action("headpat", manual=True, interrupt=True):
            pet.controller.interrupt_action_feedback()
            pet.controller.play_voice_event("headpat")

    def finish_head_taps(self):
        pet = self.pet
        if (
            pet.controller.closing
            or pet.controller.active_mode != "normal"
            or not pet.isVisible()
            or pet.press is not None
            or not pet.pending_head_taps
        ):
            self.cancel_head_taps()
        elif pet.head_double:
            self.cancel_head_taps()
            pet.controller.open_chat()
        else:
            self.confirm_head_taps()

    def mouse_double_click(self, event):
        pet = self.pet
        if event.button() == Qt.LeftButton:
            pet.mousePressEvent(event)
            if pet.controller.active_mode != "normal":
                if pet.controller.chat_available:
                    pet.press = None
                    pet.controller.open_chat()
                return
            if pet.pressed_head:
                pet.head_double = True
            else:
                pet.press = None
                pet.controller.open_chat()

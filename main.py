"""Miku Desktop — a quiet, proactive companion for the existing Miku bot."""
from collections import deque
from datetime import datetime
import math
from pathlib import Path
import random
import time

_REAL_DATETIME = datetime

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QCursor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from app_bootstrap import (
    LAZY_EXPORTS as _LAZY_EXPORTS,
    resolve_lazy_symbol as _resolve_lazy_symbol,
    run_app as _run_app,
    run_cli_main as _run_cli_main,
    shutdown_controller as _shutdown_controller,
)
import app_paths
from app_paths import app_root
from settings_store import AMBIENT_MODES, DEFAULTS, MODES, SKINS, Store

ROOT = app_root()
ASSETS = ROOT / "assets"
DEFAULT_BOT = DEFAULTS["bot_root"]
DEFAULT_SIZE = DEFAULTS["size"]
_PET_INPUT_EVENTS = frozenset((
    QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
    QEvent.KeyPress, QEvent.Wheel, QEvent.InputMethod, QEvent.TouchBegin,
))


def _sym(name: str):
    """按需加载惰性导出符号并缓存至模块全局表，完整兼容外部访问与 mock patch。"""
    return _resolve_lazy_symbol(globals(), __name__, name, _LAZY_EXPORTS)


class Pet(QWidget):
    """桌宠渲染窗口薄代理（Facade）：将边缘定位、输入交互、皮肤管线与帧率调度委托给高内聚子模块。"""

    def __init__(self, controller):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.controller = controller
        self.setWindowTitle("Miku · 桌面陪伴")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)

        self.base_renderer = _sym("PuppetRenderer")(ASSETS)
        self.renderer = self.base_renderer
        self.skin_key = "kimono"
        self.pajama_renderer = None
        self.pajama_action = None
        self.pajama_action_started = 0.0
        self.pajama_action_until = 0.0
        self.pajama_action_manual = False
        self.pajama_exit_action = None
        self.pajama_exit_started = 0.0
        self.pajama_exit_elapsed = 0.0
        self.pajama_recent = deque(maxlen=1)
        self.festival = ""
        self.focus_lamp = False
        self.activity_renderer = None
        self.sleep_gestures = None
        self.motion = _sym("MotionEngine")()
        self.pose = self.motion.update(0)
        self.rendered = QImage()
        self.velocity = 0.0
        self.world_x = 0.0
        self.edge = None
        self.edge_glide = None
        self.throw_arc = None
        self.last_standing_pos = None
        self.work_mode = False
        self._work_opacity = 1.0
        self.celebration_started = 0.0
        self.celebration_until = 0.0
        self.celebration_accent = "#d88a96"
        self.swing_stage = None
        self.peek_cache = _sym("screen_edge").PeekCache()
        self.peek_out = None
        self.talk_until = 0.0
        self.pending_action = "none"
        self.pending_action_manual = False
        self.auto_choreography = False
        self.pending_action_strength = 1.0
        self.action_busy_until = 0.0
        self.director = _sym("ActionDirector")()
        self.look_started = 0.0
        self.look_until = 0.0
        self.look_rest_until = 0.0
        self.previous_cursor = QCursor.pos()
        self.state, self.until = "idle", 0.0
        self.phase = 0.0
        self.atmosphere = ""
        self.hand_fan = _sym("FanMotion")()
        self.cpu_fan_until = 0.0
        self.press = None
        self.pressed_head = False
        self.touch_mood = _sym("TouchMood")()
        self.head_stroke = None
        self.comfort = _sym("ComfortReaction")()
        self.pending_head_taps = []
        self.head_double = False
        self.head_tap_timer = QTimer(self)
        self.head_tap_timer.setSingleShot(True)
        self.head_tap_timer.setTimerType(Qt.PreciseTimer)
        self.head_tap_timer.timeout.connect(self.finish_head_taps)
        self.dragging = False
        self.drag_from_side_or_swing = False
        self.carry_velocity = QPointF()
        self.last_drag_pos = None
        self.target_x = None
        now = time.monotonic()
        self.next_move = now + random.uniform(15, 30)
        self.last_frame = now
        self.next_pose = now + random.uniform(10, 20)
        self.ambient_suppressed = False

        scheduler_cls = _sym("AdaptiveFrameScheduler")
        self.frame_scheduler = scheduler_cls(now)
        self.edge_state = _sym("PetEdgeManager")(self, assets_dir=ASSETS)
        self.input_handler = _sym("PetInputHandler")(self)
        self.skin_pipeline = _sym("PetSkinPipeline")(self, assets_dir=ASSETS)

        self.bubble = _sym("Bubble")(self)
        self.set_size(controller.store.settings["size"])
        self.reset_position()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.animate)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.start(scheduler_cls.TIER_ACTIVE)

    # ---- 尺寸、工作模式与皮肤管线薄代理 ----

    def set_size(self, size):
        bottom = self.geometry().bottom() if self.isVisible() else None
        swing_x = self.x() + self.width() // 2 if self.edge and self.edge.kind == "swing" else None
        self.setFixedSize(size, size + 14)
        if swing_x is not None:
            self.move(swing_x - size // 2, self.y())
        elif bottom is not None:
            self.move(self.x(), bottom - self.height() + 1)
        self.keep_on_screen()

    def area(self):
        return self.edge_state.area()

    @property
    def is_pajama(self):
        return self.skin_key == "pajama" and self.pajama_renderer is not None

    def set_skin(self, skin_key):
        return self.skin_pipeline.set_skin(skin_key)

    def start_pajama_action(self, action_key, *, manual=False, duration=None):
        return self.skin_pipeline.start_pajama_action(action_key, manual=manual, duration=duration)

    def stop_pajama_action(self, *, immediate=False):
        return self.skin_pipeline.stop_pajama_action(immediate=immediate)

    def _hit_test(self, x, y):
        return self.skin_pipeline.hit_test(x, y)

    def _head_hit(self, x, y):
        return self.skin_pipeline.head_hit(x, y)

    def avatar_pixmap(self):
        return self.skin_pipeline.avatar_pixmap()

    def app_icon(self):
        return self.skin_pipeline.app_icon()

    def set_festival(self, key):
        return self.skin_pipeline.set_festival(key, costume_rig_fn=_sym("costume_rig"))

    def prepare_activity(self):
        return self.skin_pipeline.prepare_activity()

    def activity_frame(self, now, *, quant_px=0.0):
        if self.controller.player is not None:
            self._sync_audio_mouth(now)
        return self.skin_pipeline.activity_frame(now, quant_px=quant_px)

    def daily_frame(self, now, *, quant_px=0.0):
        if self.controller.player is not None:
            self._sync_audio_mouth(now)
        return self.skin_pipeline.daily_frame(now, quant_px=quant_px)

    def set_work_mode(self, enabled):
        """开启或关闭工作穿透模式：开启后全区域穿透点击，光标靠近时自动淡化。"""
        enabled = bool(enabled)
        if enabled == self.work_mode:
            return
        self.work_mode = enabled
        if enabled:
            self.cancel_touch()
        else:
            self._work_opacity = 1.0
            if self.windowOpacity() != 1.0:
                self.setWindowOpacity(1.0)
        self.update()

    def start_petal_celebration(self, duration=4.0, accent="#d88a96"):
        """启动约 4 秒轻柔花瓣雨庆祝叠层（用于每日花笺上上签）。"""
        now = time.monotonic()
        self.celebration_started = now
        self.celebration_until = now + max(0.5, float(duration))
        self.celebration_accent = str(accent or "#d88a96")
        self.frame_scheduler.boost(self.timer, now)
        self.update()

    def _update_work_fade(self, dt):
        if not self.work_mode:
            if self._work_opacity < 0.999:
                self._work_opacity = 1.0
                self.setWindowOpacity(1.0)
            return
        near = self.isVisible() and self.frameGeometry().adjusted(-20, -20, 20, 20).contains(QCursor.pos())
        target = 0.24 if near else 1.0
        step = min(1.0, max(0.0, dt) * 12.0)
        self._work_opacity += (target - self._work_opacity) * step
        if abs(self._work_opacity - target) < 0.015:
            self._work_opacity = target
        if abs(self.windowOpacity() - self._work_opacity) >= 0.01:
            self.setWindowOpacity(self._work_opacity)

    # ---- 边缘定位与滑行薄代理 ----

    def _close_swing_stage(self):
        self.edge_state.close_swing_stage()

    def saved_position(self):
        return self.edge_state.saved_position()

    def reset_position(self):
        saved = self.controller.store.settings.get("position")
        self.edge_state.reset_position()
        if isinstance(saved, list) and len(saved) == 2 and self.edge is None:
            area = self.area()
            # 防止上次停靠顶边秋千时进程异常退出残留天花板坐标，重启后自动平滑落回工作区安全站立位。
            if self.y() <= area.top() + 6 and area.height() > self.height() + 12:
                safe_y = max(area.top(), area.bottom() - self.height() + 1)
                self.move(self.x(), safe_y)
                self.world_x = float(self.x())
                self.last_standing_pos = QPoint(self.pos())
                self.keep_on_screen(reset_motion=True)

    def keep_on_screen(self, reset_motion=False):
        self.edge_state.keep_on_screen(reset_motion=reset_motion)

    def dock_at_release(self, pointer, now):
        return self.edge_state.dock_at_release(pointer, now)

    def begin_auto_edge(self, kind, target, screen_name, now):
        return self.edge_state.begin_auto_edge(kind, target, screen_name, now)

    def begin_edge_return(self, now):
        return self.edge_state.begin_edge_return(now)

    def _finish_edge_glide(self, now):
        self.edge_state.finish_edge_glide(now)

    def cancel_edge_glide(self, *, snap_home=False):
        self.edge_state.cancel_edge_glide(snap_home=snap_home)

    def leave_edge(self, *, restore_standing=True):
        self.edge_state.leave_edge(restore_standing=restore_standing)

    def edge_contact(self, point):
        return self.edge_state.edge_contact(point)

    def weather_contact(self, point):
        return self.edge_state.weather_contact(point)

    def weather_visible(self):
        return self.edge_state.weather_visible()

    def bubble_head_anchor(self):
        return self.edge_state.bubble_head_anchor()

    def draw_edge(self, now):
        if self.controller.player is not None:
            self._sync_audio_mouth(now)
        return self.edge_state.draw_edge(now)

    # ---- 姿态、动作与动画主循环 ----

    def set_pose(self, state, duration=5, *, gesture=True):
        if self.controller.active_mode != "normal":
            return
        previous = self.state
        self.state = state
        now = time.monotonic()
        self.until = now + duration
        self.target_x = None
        self.frame_scheduler.note_activity(now)
        if gesture and state != previous and self.controller.store.settings["idle_gestures"]:
            if state in ("happy", "thinking"):
                action = "greet" if state == "happy" and not self.director.recent else self.director.choose(state, remember=False)
                self.perform_action(action)
        self.update()

    def perform_action(self, action, manual=False, interrupt=False):
        if self.is_pajama and action in _sym("PAJAMA_ACTIONS"):
            if self.controller.active_mode != "normal" or self.dragging or self.ambient_suppressed or self.controller.manual_hidden:
                return False
            if not manual and not self.controller.store.settings["idle_gestures"]:
                return False
            return self.start_pajama_action(action, manual=manual)
        if self.controller.active_mode != "normal" or action not in _sym("ACTION_LABELS") or self.dragging or self.ambient_suppressed or self.controller.manual_hidden:
            return False
        caps = _sym("pet_capabilities")(self, assets_root=getattr(getattr(self, "skin_pipeline", None), "assets_dir", None))
        if (action == "hug_fufu" and not caps.supports_fufu) or (action in _sym("IDLE_CHOREOGRAPHY") and not caps.supports_idle_choreography):
            return False
        if self.is_pajama and self.pajama_action is not None:
            self.stop_pajama_action()
        if not manual and (not self.controller.store.settings["idle_gestures"] or self.atmosphere in _sym("SHELTER_WEATHER")):
            return False
        if self.edge is not None and not manual:
            return False
        if self.edge_glide is not None:
            if not manual:
                return False
            self.cancel_edge_glide(snap_home=False)
            self.keep_on_screen(reset_motion=True)
        now = time.monotonic()
        if not (manual and interrupt) and (
            self.comfort.kind or self.pending_action != "none" or now < self.action_busy_until
            or getattr(self.pose, "action_mix", 0) > 0.03
        ):
            return False
        if self.edge is not None and action not in ("headpat", "blink", "shy", "curious", "nod", "yawn", "greet"):
            self.leave_edge()
        if manual and interrupt:
            self.comfort.kind = None
            self.motion.update(0, action="none")
            self.state = "idle"
        self.pending_action, self.pending_action_manual = action, manual
        self.auto_choreography = not manual and action in _sym("IDLE_CHOREOGRAPHY")
        if self.auto_choreography:
            self.state = "idle"
        self.pending_action_strength = 2.0 if manual else 1.0
        if action == "hug_fufu":
            self.controller.fufu_schedule.started(now)
            self.state = "idle"
        if not self.director.recent or self.director.recent[-1] != action:
            self.director.remember(action)
        self.target_x = None
        self.action_busy_until = now + _sym("MotionEngine").ACTION_DURATIONS.get(action, 0.4) + 0.65
        self.until = max(self.until, self.action_busy_until)
        self.next_pose = max(self.next_pose, self.until + random.uniform(14, 28))
        self.frame_scheduler.note_activity(now)
        self.update()
        return True

    def interrupt_idle_choreography(self, *, immediate=False, force=False):
        if not force and not self.auto_choreography and (not immediate or self.motion.idle_choreography_active):
            return
        if self.auto_choreography or force:
            self.auto_choreography = False
            if self.pending_action in _sym("IDLE_CHOREOGRAPHY"):
                self.finish_action_tick()
                self.action_busy_until = self.until = 0.0
            elif force and self.motion.idle_choreography_active:
                self.action_busy_until = self.until = 0.0
        cleared = self.motion.cancel_idle_choreography(immediate=immediate)
        if cleared and immediate:
            self.pose = self.motion.pose
            self.rendered = QImage()

    def interrupt_fufu(self, *, immediate=False):
        queued = self.pending_action == "hug_fufu"
        interrupted = self.motion.cancel_fufu(immediate=immediate)
        if not queued and not interrupted:
            return
        if queued:
            self.pending_action = "none"
            self.pending_action_manual = False
            self.pending_action_strength = 1.0
        if self.pending_action == "none":
            self.action_busy_until = self.until = 0.0
        if self.controller.feedback_action == "hug_fufu":
            self.controller.interrupt_action_feedback()
        if immediate:
            self.pose = self.motion.pose
            self.rendered = QImage()
            self.update()

    def receive_comfort(self, kind):
        gift_names = _sym("GIFT_NAMES")
        if (self.controller.active_mode != "normal" or self.ambient_suppressed
                or self.controller.manual_hidden or self.dragging or self.comfort.kind in gift_names
                or (kind == "gift_rice" and not self.is_pajama)):
            return False
        now = time.monotonic()
        self.interrupt_idle_choreography()
        releasing = self.motion.fufu_active
        self.interrupt_fufu()
        if kind != "soothed":
            self.leave_edge()
        self.controller.interrupt_action_feedback()
        self.cancel_head_taps()
        self.touch_mood.reset()
        if self.is_pajama:
            return self.skin_pipeline.receive_pajama_comfort(kind, now)
        hands_busy = releasing or (kind in gift_names and (self.hand_fan.lift or self.controller.ambience.umbrella))
        self.comfort.begin(kind, now, wait_for_hands=bool(hands_busy))
        self.pending_action = "none"
        self.pending_action_manual = False
        self.target_x = None
        self.velocity = 0.0
        self.action_busy_until = self.until = now + self.comfort.duration
        self.state = "happy"
        self.controller.desktop_state.note(kind, now)
        self.frame_scheduler.boost(self.timer, now)
        self.update()
        return True

    def pointer_gaze(self, now):
        gaze = (0.0, 0.0)
        cursor_global = QCursor.pos()
        cursor_moved = (cursor_global - self.previous_cursor).manhattanLength() > 3
        self.previous_cursor = cursor_global
        if (self.controller.store.settings["gaze_follow"] and not self.controller.paused
                and self.controller.last_idle < 45 and not self.motion.fufu_active):
            cursor = self.mapFromGlobal(cursor_global)
            dx, dy = cursor.x() - self.width() / 2, cursor.y() - self.width() * 0.30
            if abs(dx) < 600 and abs(dy) < 450:
                if cursor_moved and now >= self.look_rest_until:
                    self.look_started = now
                    self.look_until = now + random.uniform(2.0, 3.4)
                    self.look_rest_until = self.look_until + random.uniform(3, 7)
                if now < self.look_until:
                    u_in = min(1.0, max(0.0, (now - self.look_started) / 0.14))
                    u_out = min(1.0, max(0.0, (self.look_until - now) / 0.55))
                    look_w = u_in * u_in * (3 - 2 * u_in) * u_out * u_out * (3 - 2 * u_out)
                    gaze = (math.tanh(dx / (self.width() * 0.65)) * look_w, max(-1, min(1, dy / 300)) * look_w)
        return gaze

    def update_gestures(self, dt, now, gaze, irritation, breeze):
        previous_lift = self.pose.fufu_lift
        action_allowed = self.pending_action_manual or self.controller.store.settings["idle_gestures"]
        if not action_allowed and self.pending_action != "none":
            self.action_busy_until = 0.0
        scale = self.width() / 300
        self.pose = self.motion.update(
            dt, locomotion_speed=self.velocity / scale,
            gaze=gaze, expression=self.state, dragging=self.dragging, irritation=irritation,
            breeze=breeze and not self.dragging and not self.motion.fufu_active,
            action=self.pending_action if action_allowed else "none",
            action_strength=self.pending_action_strength,
            carry_speed=self.carry_velocity.x() / scale, carry_speed_y=self.carry_velocity.y() / scale,
        )
        if previous_lift < 0.6 <= self.pose.fufu_lift and self.isVisible():
            self.controller.desktop_state.note("hug_fufu", now)
        self.pose = self.comfort.pose(
            self.pose, now,
            hands_busy=bool(self.motion.fufu_active or self.hand_fan.lift or self.controller.ambience.umbrella),
        )
        if self.head_stroke and self.head_stroke.moved and not self.head_stroke.complete:
            self.pose = _sym("follow_stroke")(self.pose, self.head_stroke.last_x)
        self._sync_audio_mouth(now)

    def _sync_audio_mouth(self, now=None):
        ts = time.monotonic() if now is None else now
        _sym("sync_pet_audio_mouth")(self, ts)
        self.skin_pipeline.sync_audio_mouth_shape(ts)

    def finish_action_tick(self):
        self.pending_action = "none"
        self.pending_action_manual = False
        self.pending_action_strength = 1.0
        if self.auto_choreography and not self.motion.idle_choreography_active:
            self.auto_choreography = False

    def animate(self):
        if not self.controller.closing:
            _sym("call_with_deferred_panel")(self.controller, self._animate_step)

    def _animate_step(self):
        now = time.monotonic()
        if self.controller.transition_kind:
            self.controller.advance_sleep_transition(now)
        dt_cap = 0.10 if self.timer.interval() >= self.frame_scheduler.TIER_IDLE else 0.05
        dt = max(0.0, min(dt_cap, now - self.last_frame))
        self.last_frame = now
        self._update_work_fade(dt)
        if now < self.celebration_until:
            self.frame_scheduler.note_activity(now)
        if self.controller.active_mode != "normal":
            interval = self.frame_scheduler.decide_activity_interval(self, now)
            self.frame_scheduler.apply(self.timer, interval)
            if self.isVisible():
                lamp_changed = (
                    self.controller.active_mode == "focus"
                    and self.focus_lamp != (self.controller.local_now().hour >= 19)
                )
                if not self.controller.animation_paused or self.rendered.isNull() or lamp_changed:
                    qpx = (
                        0.0
                        if (self.rendered.isNull() or lamp_changed)
                        else self.frame_scheduler.activity_quant_px(self, now, interval=interval)
                    )
                    previous = self.rendered
                    frame = self.activity_frame(now, quant_px=qpx) if qpx > 0.0 else self.activity_frame(now)
                    if frame is previous and not frame.isNull():
                        return
                    self.rendered = frame
                    self.update()
            return

        self.phase += dt
        self.atmosphere = self.controller.ambience.effect()
        self.controller.sync_term_inscription(active_effect=self.atmosphere)
        if self.auto_choreography and not self.controller.choreography_available(now):
            self.interrupt_idle_choreography()
        if self.edge is not None and self.edge_state.step_edge_dock(now, dt):
            return
        if self.edge_glide is not None and self.edge_state.step_edge_glide(now, dt):
            return
        _sym("step_pet_daily_frame")(self, now, dt)

    def reset_for_mode(self):
        self.auto_choreography = False
        now = time.monotonic()
        self.controller.idle_schedule.interact(now)
        self.controller.edge_schedule.interact(now)
        self.controller.ambience.umbrella = 0.0
        self.hand_fan.reset()
        self.throw_arc, self.cpu_fan_until = None, 0.0
        self.atmosphere = ""
        self.comfort.kind = None
        self.leave_edge()
        self.stop_pajama_action(immediate=True)
        _sym("release_skin_resources")(
            self,
            release_all=False,
            close_pajama=self.controller.active_mode not in ("normal", "sing"),
        )
        self.cancel_touch()
        self.pending_action, self.pending_action_manual = "none", False
        self.pending_action_strength = 1.0
        self.action_busy_until = self.talk_until = self.until = self.look_until = 0.0
        self.bubble.timer.stop()
        self.bubble.hide()
        self.state = "idle"
        self.target_x, self.velocity, self.world_x = None, 0.0, float(self.x())
        self.motion = _sym("MotionEngine")()
        self.pose = self.motion.pose
        self.last_frame = time.monotonic()
        self.next_pose = self.last_frame + random.uniform(10, 20)
        self.next_move = self.last_frame + random.uniform(15, 30)
        self.frame_scheduler.note_activity(self.last_frame)
        self.rendered = QImage()
        self.update()

    # ---- Qt 绘制、生命周期与输入交互薄代理 ----

    def paintEvent(self, event):
        expected_dpr = self.skin_pipeline.effective_render_dpr(self.width(), self.devicePixelRatioF())
        cur_dpr = self.rendered.devicePixelRatio() or 1.0
        if (
            self.rendered.isNull()
            or (abs(cur_dpr - expected_dpr) > 0.01 and abs(cur_dpr - self.devicePixelRatioF()) > 0.01)
            or round(self.rendered.width() / cur_dpr) != self.width()
        ):
            now = time.monotonic()
            if self.controller.active_mode != "normal":
                self.rendered = self.activity_frame(now)
            elif self.edge is not None or self.peek_out is not None:
                self.rendered = self.draw_edge(now)
            else:
                self.rendered = self.daily_frame(now)
        seated_scene = (
            self.edge is not None and self.edge.kind == "sit"
            and (self.atmosphere in _sym("TERM_NAMES") or self.atmosphere in _sym("screen_edge").SEATED_FLOWERS)
            and self.controller.active_mode == "normal" and not self.controller.paused and not self.ambient_suppressed
        )
        atmosphere = self.weather_visible() and (self.atmosphere or self.controller.ambience.umbrella)
        with QPainter(self) as p:
            if seated_scene or atmosphere:
                ambience = self.controller.ambience
                phase = ambience.scene_phase(self.atmosphere, self.phase)
                _sym("paint_weather_frame")(
                    p, self.width(), self.atmosphere, phase, self.pose,
                    0.0 if seated_scene else ambience.umbrella, self.rendered,
                )
            else:
                p.drawImage(QPointF(0, 0), self.rendered)
            self.controller.festival_play.draw_stocking(p)
            self.controller.shell.draw_celebration_petals(p, self)
            self.controller.shell.draw_work_mode_badge(p, self)

    def cancel_touch(self):
        self.input_handler.cancel_touch()

    def hideEvent(self, event):
        self.cancel_edge_glide(snap_home=True)
        self.stop_pajama_action(immediate=True)
        _sym("release_skin_resources")(self, release_all=False, close_pajama=True)
        self.peek_out = None
        self.throw_arc, self.cpu_fan_until = None, 0.0
        self.comfort.kind = None
        self.interrupt_fufu(immediate=True)
        self.interrupt_idle_choreography(immediate=True)
        now = time.monotonic()
        self.controller.idle_schedule.interact(now)
        self.controller.edge_schedule.interact(now)
        if self.pending_action != "none" and not self.pending_action_manual:
            self.finish_action_tick()
            self.action_busy_until = self.until = 0.0
        self.cancel_touch()
        if hasattr(self, "timer"):
            self.frame_scheduler.pause(self.timer)
        self.velocity = 0.0
        self.target_x = None
        self.controller.sync_activity()
        super().hideEvent(event)

    def event(self, event):
        if event.type() == QEvent.UngrabMouse and getattr(self, "press", None) is not None:
            self.cancel_touch()
        return super().event(event)

    def showEvent(self, event):
        if self.controller.closing:
            super().showEvent(event)
            return
        now = time.monotonic()
        self.last_frame = now
        self.world_x = float(self.x())
        if hasattr(self, "timer"):
            self.frame_scheduler.wake(self.timer, now)
        self.controller.sync_activity()
        self.controller.schedule_taskbar_zorder_check()
        super().showEvent(event)

    def nativeEvent(self, event_type, message):
        handled = self.input_handler.native_event(event_type, message)
        if handled is not None:
            return handled
        return super().nativeEvent(event_type, message)

    def place_bubble(self):
        if hasattr(self, "bubble") and self.bubble.isVisible():
            self.bubble.reposition()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.place_bubble()

    def mousePressEvent(self, event):
        self.input_handler.mouse_press(event)

    def mouseMoveEvent(self, event):
        self.input_handler.mouse_move(event)

    def mouseReleaseEvent(self, event):
        self.input_handler.mouse_release(event)

    def cancel_head_taps(self):
        self.input_handler.cancel_head_taps()

    def confirm_head_taps(self):
        self.input_handler.confirm_head_taps()

    def finish_head_taps(self):
        self.input_handler.finish_head_taps()

    def mouseDoubleClickEvent(self, event):
        self.input_handler.mouse_double_click(event)

    def closeEvent(self, event):
        event.ignore()
        self.controller.set_hidden(True)


class Controller(QObject):
    """桌面陪伴总协调器薄代理（Facade）：编排壳层、场景模式、音乐、皮肤、自主节律与对话交付。"""

    def __init__(self, app, args, local_now=None):
        super().__init__()
        from miku_core.controller_state import init_controller_runtime_state
        from miku_ui import lazy_panel as _lp

        init_controller_runtime_state(self)
        _lp.init_lazy_panel(self)
        self.app, self.args = app, args
        self.store = Store(args.data_dir)
        self.desktop_state = _sym("DesktopState")()
        self.local_now = local_now or datetime.now
        self.shell = _sym("DesktopShell")(self)
        self.scene_manager = _sym("SceneModeManager")(self)
        self.autonomy = _sym("AutonomyScheduler")(self)

        self.last_sleep_check = self.local_now()
        self.ambience = _sym("SeasonalAmbience")(self.store, self)
        self.ambience.update_calendar(self.last_sleep_check)
        boot = self.sleep_decision(self.last_sleep_check)
        if boot.mode == "sing":
            boot = _sym("SleepDecision")("normal", None, override_date=boot.override_date)
        self.save_sleep_decision(boot)
        self.transition_kind = "wake" if boot.transition == "wake" else None
        self.transition_start = time.monotonic()
        self.mode_epoch = self.discarded_request = 0
        self.activity_played, self.activity_started, self.closing = 0.0, None, False

        self.music = _sym("MusicCoordinator")(
            self,
            monitor_cls=_sym("QQMusicMonitor"),
            controls_cls=_sym("QQMusicControls"),
            playlist_cls=_sym("QQPlaylistLauncher"),
        )
        self.qq_sync, self.qq_monitor, self.qq_playlist = self.music.sync, self.music.monitor, self.music.playlist
        self.qq_timer, self.music_controls = self.music.timer, self.music.controls

        self.engine = _sym("BehaviorEngine")(_sym("behavior_settings")(self.store.settings))
        self.fufu_schedule = _sym("FufuEventSchedule")(time.monotonic())
        self.idle_schedule = _sym("IdleGestureSchedule")(time.monotonic())
        self.edge_schedule = _sym("EdgeAutonomySchedule")(time.monotonic())
        self.system_sensors = self.context_monitor = self.focus_companion = None
        self._last_sensor_poll = 0.0
        self.bridge = _sym("Bridge")(self.store, args.offline)
        self.bridge.desktop_snapshot = self.desktop_snapshot
        self.bridge.voice_allowed = self.voice_allowed
        self.paused = False

        self.pomodoro = _sym("Pomodoro")(self, clock=lambda: time.monotonic())
        for _pk in ("focus_minutes", "short_break_minutes", "long_break_minutes"):
            setattr(self.pomodoro, _pk, self.store.settings[_pk])
        self.focus_dialog, self._focus_state = None, ("idle", False, False)
        self.focus_notice, self.focus_over_sleep, self.focus_notice_in_sleep = "", False, False
        self.recent_focus_note, self.recent_focus_at = "", float("-inf")
        self.ambient_sound = _sym("AmbientSoundController")(self.store.root)
        self.ui_sfx = self.shell.create_ui_sfx()
        self.work_mode_toast = self.daily_lot_dialog = self.onboarding_dialog = None
        self.lot_store = _sym("DailyLotStore")(self.store.root)
        self.manual_hidden = self.fullscreen_suppressed = self.locked_suppressed = False
        self.last_idle = self.last_chat = 0.0
        self.last_event = self._last_chat_payload = None
        self.speech_suppressed = False
        self.player = self.singing_audio = None
        self._last_voice_volume = self.store.settings.get("volume", 65)
        self._watched_screens = []
        self.voice_origin = "chat"
        self.voice_until, self._voice_play_token = 0.0, 0
        self.delivery = _sym("ReplyDelivery")(self)
        self.voice_manager = _sym("VoiceManager")(self, assets_dir=ASSETS)
        _lp.wrap_background_callbacks(self)
        self.motion_preview = self.action_picker = self.feedback_action = None
        self.feedback_started_at = 0.0
        self.action_feedback_timer = QTimer(self)
        self.action_feedback_timer.setSingleShot(True)
        self.action_feedback_timer.timeout.connect(self.finish_action_feedback)

        from memory_journal import JournalTracker
        self.journal_tracker = JournalTracker(self)
        self.pet = Pet(self)
        self.mini_player = self.music.attach_pet(self.pet)
        self.focus_mini_bar = _sym("FocusMiniBar")(self.pet, self.pomodoro)
        self.focus_mini_bar.set_ambient_mode(self.store.settings["focus_ambient"])
        self.focus_mini_bar.open_dialog_requested.connect(self.focus)
        self.focus_mini_bar.toggle_ambient_requested.connect(self.scene_manager.toggle_focus_ambient_popover)
        self.term_inscription = _sym("TermInscription")(self.pet, avoid=(self.pet.bubble, self.mini_player, self.focus_mini_bar))
        self.term_inscription.set_term(self.ambience.today_term)
        self.festival_scene = _sym("FestivalScene")(
            self.pet, avoid=(self.pet.bubble, self.mini_player, self.focus_mini_bar, self.term_inscription)
        )
        self.festival_day = None
        self.agenda_windows = _sym("AgendaWindows")(self.store.root, self.local_now, self.pet)

        bench_mode = bool(getattr(args, "bench_first_frame", False))
        with _lp.defer_panel_access(self):
            app_icon = self.pet.app_icon()
            self.shell.build_menu_and_tray(app_icon)
            self.festival_play = _sym("FestivalInteractions")(self)
            self.set_skin(self.store.settings.get("skin", "auto"), save=False, announce=False)
            self.sync_festival(self.last_sleep_check)

            self.pomodoro.changed.connect(self.focus_changed)
            self.pomodoro.elapsed.connect(self.focus_elapsed)
            self.pomodoro.configured.connect(self.save_focus_settings)
            self.pomodoro.focus_completed.connect(self.record_focus_completion)
            self.bridge.result.connect(self.reply)
            self.bridge.voice_part.connect(self.delivery.voice_ready)
            self.bridge.busy_changed.connect(self._on_bridge_busy_changed)
            stream_delta = getattr(self.bridge, "stream_delta", None)
            if stream_delta is not None and hasattr(stream_delta, "connect"):
                stream_delta.connect(self.on_stream_delta)

            self.hotkey = _sym("HotkeyFilter")()
            self.apply_hotkeys()
            app.installNativeEventFilter(self.hotkey)
            app.installEventFilter(self)
            self._zorder_delays = []
            self._zorder_timer = QTimer(self)
            self._zorder_timer.setSingleShot(True)
            self._zorder_timer.timeout.connect(self._recheck_above_taskbar)
            self._taskbar_watcher = _sym("native").ForegroundTaskbarWatcher(self.schedule_taskbar_zorder_check)
            if not args.smoke_test and not bench_mode:
                self._taskbar_watcher.start()

            self.update_visibility()
            self.update_mode_controls()
            if self.transition_kind and not self.pet.isVisible():
                self.finish_sleep_transition()

            # 若检测到旧配置文件损坏并已自动备份恢复，在面板状态栏给出清晰中文提示
            corrupt_backup = getattr(self.store, "recovered_corrupt_path", None)
            if corrupt_backup:
                backup_name = Path(corrupt_backup).name
                self.panel.status.setText(f"检测到原配置文件损坏，已备份至 {backup_name} 并恢复默认设置。")

        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self.tick)
        self.tick_timer.start(1000)
        self.ambience.configure()
        app.aboutToQuit.connect(self.shutdown)
        for screen in app.screens():
            self.watch_screen(screen)
        app.screenAdded.connect(self.watch_screen)
        app.screenRemoved.connect(self.unwatch_screen)
        if not args.smoke_test and not bench_mode:
            QTimer.singleShot(450, self._warm_expression_assets)
            if self.active_mode == "normal":
                self.defer_normal(600, lambda: self.bridge.send("status"))
                self.defer_normal(1600, self.greeting)
        if not bench_mode:
            self.shell.schedule_onboarding_if_needed()
        if args.show_panel:
            self.open_panel()

    @property
    def panel(self):
        existing = self.__dict__.get("_panel")
        return existing if existing is not None else _sym("resolve_deferred_panel")(self, _sym)
    @panel.setter
    def panel(self, value):
        self._panel = value
    def _ensure_panel(self):
        return _sym("ensure_controller_panel")(self, _sym("Panel"))
    def _on_bridge_busy_changed(self, busy):
        _sym("on_bridge_busy_changed")(self, busy)

    def _warm_expression_assets(self):
        """首帧展示后静默预热二阶表情纹理，并按需拉起本机离线 TTS 服务。"""
        if not self.closing and hasattr(self, "pet") and getattr(self.pet, "base_renderer", None) is not None:
            self.pet.base_renderer.warm_expression_assets()
        if not self.closing and getattr(self, "voice_manager", None) is not None:
            self.voice_manager.sync_local_service()

    # ---- MusicCoordinator 兼容属性与薄代理 ----

    @property
    def qq_observing(self):
        return self.music.observing

    @qq_observing.setter
    def qq_observing(self, value):
        self.music.observing = bool(value)

    @property
    def mini_pause_until(self):
        return self.music.mini_pause_until

    @mini_pause_until.setter
    def mini_pause_until(self, value):
        self.music.mini_pause_until = value

    @property
    def mini_refresh_at(self):
        return self.music.mini_refresh_at

    @mini_refresh_at.setter
    def mini_refresh_at(self, value):
        self.music.mini_refresh_at = value

    @property
    def switch_from_focus_to_song(self):
        return self.music.switch_from_focus_to_song

    @switch_from_focus_to_song.setter
    def switch_from_focus_to_song(self, value):
        self.music.switch_from_focus_to_song = bool(value)

    def sync_qq_observer(self):
        self.music.sync_observer()

    def dismiss_qq_music(self):
        self.music.dismiss()

    def qq_playback_changed(self, status):
        self.music.on_playback_changed(status)

    def sync_mini_player(self):
        self.music.sync_mini_player()

    def poll_qq_music(self):
        self.music.poll()

    def apply_qq_action(self, action, detail=""):
        self.music.apply_action(action, detail)

    # ---- DesktopShell 薄代理 ----
    def apply_hotkeys(self): return self.shell.apply_hotkeys()
    def watch_screen(self, screen): self.shell.watch_screen(screen)
    def unwatch_screen(self, screen=None): self.shell.unwatch_screen(screen)
    def screen_geometry_changed(self, *_):
        if not self.closing: self.pet.keep_on_screen()
    def _is_fullscreen_blocked(self): return self.shell.is_fullscreen_blocked()
    def own_window_handles(self): return self.shell.own_window_handles()
    def _topmost_overlay_handles(self): return self.shell.topmost_overlay_handles()
    def ensure_pet_above_taskbar(self, *, check_fullscreen=True):
        return self.shell.ensure_pet_above_taskbar(check_fullscreen=check_fullscreen)
    def schedule_taskbar_zorder_check(self): self.shell.schedule_taskbar_zorder_check()
    def _recheck_above_taskbar(self): self.shell.recheck_above_taskbar()
    def maybe_open_onboarding(self): return self.shell.maybe_open_onboarding()

    # ---- SceneModeManager 薄代理 ----

    @property
    def active_mode(self):
        return self.scene_manager.active_mode

    @property
    def animation_paused(self):
        return self.scene_manager.animation_paused

    @property
    def chat_available(self):
        return self.scene_manager.chat_available

    def sleep_decision(self, wall):
        return self.scene_manager.sleep_decision(wall)

    def save_sleep_decision(self, decision):
        self.scene_manager.save_sleep_decision(decision)

    def check_sleep_schedule(self, now):
        self.scene_manager.check_sleep_schedule(now)

    def advance_sleep_transition(self, now):
        self.scene_manager.advance_sleep_transition(now)

    def finish_sleep_transition(self):
        self.scene_manager.finish_sleep_transition()

    def activity_elapsed(self, now=None):
        return self.scene_manager.activity_elapsed(now)

    def suspend_activity(self):
        self.scene_manager.suspend_activity()

    def sync_focus_mini_bar(self):
        self.scene_manager.sync_focus_mini_bar()

    def sync_focus_ambient(self):
        self.scene_manager.sync_focus_ambient()

    def sync_singing_audio(self):
        return self.scene_manager.sync_singing_audio()

    def sync_activity(self):
        self.scene_manager.sync_activity()

    def update_visibility(self):
        self.scene_manager.update_visibility()

    def update_mode_controls(self):
        self.scene_manager.update_mode_controls()

    def set_mode(self, mode):
        self.scene_manager.set_mode(mode)

    def select_companion_mode(self, mode):
        self.scene_manager.select_companion_mode(mode)

    def change_scene(self, decision, transition=None, elapsed=0.0):
        self.scene_manager.change_scene(decision, transition, elapsed)

    def reset_scene(self, previous_mode, was_asleep):
        self.scene_manager.reset_scene(previous_mode, was_asleep)

    def toggle_pause(self):
        self.scene_manager.toggle_pause()

    def focus(self):
        self.scene_manager.open_focus_dialog()

    def save_focus_settings(self, focus_minutes, short_break_minutes, long_break_minutes):
        self.scene_manager.save_focus_settings(focus_minutes, short_break_minutes, long_break_minutes)

    def set_focus_ambient(self, mode, volume):
        self.scene_manager.set_focus_ambient(mode, volume)

    def cycle_focus_ambient(self):
        self.scene_manager.cycle_focus_ambient()

    def record_focus_completion(self, minutes, label):
        self.scene_manager.record_focus_completion(minutes, label)

    def focus_changed(self):
        self.scene_manager.focus_changed()

    def focus_elapsed(self, phase):
        self.scene_manager.focus_elapsed(phase)

    def show_focus_notice(self):
        self.scene_manager.show_focus_notice()

    def set_hidden(self, hidden):
        self.scene_manager.set_hidden(hidden)

    # ---- 皮肤与自主节律薄代理 ----

    def _apply_resolved_skin(self, target_skin):
        return _sym("call_with_deferred_panel")(self, _sym("apply_resolved_skin"), self, target_skin)

    def sync_skin_schedule(self, wall=None):
        return _sym("sync_skin_schedule")(self, wall)

    def set_skin(self, skin_key, *, save=True, announce=True):
        return _sym("call_with_deferred_panel")(self, _sym("set_controller_skin"), self, skin_key, save=save, announce=announce)

    def _sync_action_picker(self):
        _sym("sync_action_picker_for_skin")(self)

    def wall_now(self):
        """统一获取本地时钟；若隔离测试替换了模块级 datetime，则优先尊重该测试时钟。"""
        return _sym("wall_now")(self.local_now, datetime, _REAL_DATETIME)

    def unsolicited_allowed(self):
        return self.autonomy.unsolicited_allowed()

    def conversation_busy(self, now):
        return self.autonomy.conversation_busy(now)

    def idle_stage_available(self):
        return self.autonomy.idle_stage_available()

    def ready_for_idle_art(self, now):
        return self.autonomy.ready_for_idle_art(now)

    def choreography_available(self, now):
        return self.autonomy.choreography_available(now)

    def poll_fufu(self, now):
        self.autonomy.poll_fufu(now)

    def poll_idle_choreography(self, now):
        self.autonomy.poll_idle_choreography(now)

    def poll_edge_autonomy(self, now):
        return self.autonomy.poll_edge_autonomy(now)

    # ---- 设置、工作模式、对话与低频弹窗按需挂载 ----

    def save_settings_safe(self):
        """安全写盘配置：捕获 OSError 避免磁盘锁或只读目录拖垮 GUI 主循环。"""
        try:
            self.store.save_settings()
            return True
        except OSError:
            if not getattr(self, "closing", False):
                target = _sym("peek_panel")(self) or getattr(self, "_panel_sink", None)
                if getattr(target, "status", None) is not None:
                    target.status.setText("配置保存失败，请检查数据目录写入权限或磁盘空间。")
            return False

    def sync_voice_volume(self, volume=None):
        """将当前聊天语音音量即时热同步到已创建的语音播放器。"""
        raw = self.store.settings.get("volume", 65) if volume is None else volume
        vol = max(0, min(100, int(raw)))
        self._last_voice_volume = vol
        if self.player is not None:
            set_vol = getattr(self.player, "set_volume", None)
            if callable(set_vol):
                set_vol(vol)
        music = getattr(self, "music", None)
        if callable(getattr(music, "sync_cover_volume", None)):
            music.sync_cover_volume(vol)
        if getattr(self, "singing_audio", None) is not None or self.active_mode == "sing":
            self.sync_singing_audio()

    def toggle_work_mode(self):
        self.shell.toggle_work_mode()

    def play_ui_sfx(self, kind):
        return self.shell.play_ui_sfx(kind)

    def pet_interaction(self):
        now = time.monotonic()
        self.fufu_schedule.interact(now)
        self.idle_schedule.interact(now)
        self.edge_schedule.interact(now)
        self.pet.frame_scheduler.note_activity(now)
        self.pet.interrupt_idle_choreography()
        self.pet.interrupt_fufu()

    def eventFilter(self, watched, event):
        if self.closing:
            return False
        if event.type() in _PET_INPUT_EVENTS and isinstance(watched, QWidget):
            self.pet_interaction()
        elif event.type() == QEvent.ApplicationDeactivate:
            self.schedule_taskbar_zorder_check()
        return False

    def defer_normal(self, delay, callback):
        epoch = self.mode_epoch

        def deliver():
            if not self.closing and self.active_mode == "normal" and self.mode_epoch == epoch:
                callback()

        try:
            QTimer.singleShot(delay, self, deliver)
        except TypeError:
            QTimer.singleShot(delay, deliver)

    def voice_allowed(self):
        return (
            self.active_mode == "normal" and self.store.settings["voice"] and self.store.settings["volume"] > 0
            and not self.paused and not self.manual_hidden and not self.speech_suppressed and not self.meeting_dnd_active
        )

    def desktop_snapshot(self):
        now = time.monotonic()
        wall = self.local_now()
        focus_note = self.recent_focus_note if now - self.recent_focus_at < 30 * 60 else ""
        lot_rec = self.lot_store.today_record(wall)
        lot_note = f"{lot_rec['lot'].flower}（{lot_rec['lot'].rank} · {lot_rec['lot'].language}）" if lot_rec else ""
        scene = ""
        if self.store.settings.get("context_awareness", False) and self.context_monitor is not None:
            scene = self.context_monitor.current_scene(True)
        kwargs = dict(
            weather=self.ambience.current_weather(),
            posture=self.pet.edge.kind if self.pet.edge else "standing",
            focus_note=focus_note, daily_lot=lot_note,
        )
        if scene:
            kwargs["activity_scene"] = scene
        source_app = getattr(getattr(self.qq_monitor, "track", None), "source_app", "")
        try:
            return self.desktop_state.snapshot(
                now, wall, self.active_mode, self.qq_monitor.state, self.qq_monitor.track.title,
                self.agenda_windows.agenda, music_source_app=source_app, **kwargs,
            )
        except TypeError:
            kwargs.pop("activity_scene", None)
            return self.desktop_state.snapshot(
                now, wall, self.active_mode, self.qq_monitor.state, self.qq_monitor.track.title,
                self.agenda_windows.agenda, **kwargs,
            )

    def greeting(self):
        mode = self.store.settings["startup_greeting"]
        if (
            self.closing or self.active_mode != "normal" or mode == "silent"
            or self.speech_suppressed or self.meeting_dnd_active or self.manual_hidden or self.paused or _sym("is_panel_visible")(self)
        ):
            return
        self.pet.perform_action("greet")
        wall = self.wall_now()
        if mode == "wave" or self.engine.is_quiet_hour(wall.hour):
            return
        extra = self.shell.startup_context(wall)
        prev_milestones = set(self.store.companion_state.get("celebrated_milestones") or ())
        startup_fn = _sym("startup_message")
        try:
            text, state = startup_fn(wall, self.store.companion_state, self.store.established, **extra)
        except TypeError:
            text, state = startup_fn(wall, self.store.companion_state, self.store.established)
        if text:
            self.pet.bubble.say(text, 7)
            self.store.companion_state = state
            try:
                self.store.write("companion_state.json", state)
            except OSError:
                pass
            new_milestones = set((state or {}).get("celebrated_milestones") or ())
            cat = "milestone" if (new_milestones - prev_milestones) else _sym("greeting_category_for_hour")(wall.hour)
            try:
                self.play_voice_event(cat, text=text, emotion="happy")
            except TypeError:
                self.play_voice_event(cat)

    def open_chat(self):
        if getattr(self, "closing", False) is True or not self.chat_available:
            return
        self.panel.tabs.setCurrentIndex(0)
        self.show_panel()
        self.panel.input.setFocus()
        self.panel.show_latest_chat()

    def open_panel(self):
        if getattr(self, "closing", False) is True:
            return
        if self.chat_available:
            self.open_chat()
        else:
            self.open_settings()

    def toggle_chat(self):
        if getattr(self, "closing", False) is True:
            return
        if self.chat_available:
            self.panel.hide() if _sym("is_panel_visible")(self) else self.open_chat()

    def open_settings(self):
        if getattr(self, "closing", False) is True:
            return
        self.panel.tabs.setCurrentIndex(1)
        self.show_panel()

    def show_panel(self):
        if getattr(self, "closing", False) is True:
            return
        self.pet_interaction()
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()

    def open_agenda(self):
        if self.closing:
            return
        self.agenda_windows.open_editor(_sym("panel_window_icon")(self))

    def open_daily_lot(self):
        self.shell.open_daily_lot()

    def on_daily_lot_drawn(self, record):
        self.shell.on_daily_lot_drawn(record)

    def on_daily_lot_journal(self, text, *, already_saved=False):
        if not already_saved:
            self.journal_tracker.add_note(text)
        panel = _sym("peek_panel")(self)
        target = panel or getattr(self, "_panel_sink", None)
        if target is not None and getattr(target, "status", None) is not None:
            target.status.setText("今日花笺已收进记忆手账♪")
        if panel is not None and panel.isVisible() and panel.tabs.currentIndex() == 2:
            panel.journal.refresh()

    def trigger_chat_sing_mode(self):
        if self.closing or self.active_mode != "normal" or self.music.sync.pending is not None:
            return False
        self.set_mode("sing")
        return True

    def execute_chat_action(self, proposal):
        return self.scene_manager.execute_chat_action(proposal)

    def open_motion_preview(self):
        self.shell.open_motion_preview(ASSETS)
        self.pet.skin_pipeline.sync_motion_preview()

    def open_action_picker(self):
        self.shell.open_action_picker()

    def action_status(self, text):
        self.scene_manager.action_status(text)

    def interrupt_action_feedback(self):
        self.scene_manager.interrupt_action_feedback()

    def finish_action_feedback(self):
        self.scene_manager.finish_action_feedback()

    def play_pet_action(self, action):
        return self.scene_manager.play_pet_action(action)

    def reset_pet(self):
        if self.closing:
            return
        self.store.settings.pop("position", None)
        self.set_hidden(False)
        self.pet.reset_position()
        self.save_settings_safe()

    # ---- 对话、流式打字机预览与语音 ----

    def _clear_stream_preview(self):
        panel = _sym("peek_panel")(self)
        clearer = getattr(panel, "clear_stream_preview", None) if panel is not None else None
        if callable(clearer):
            clearer()

    def on_stream_delta(self, payload):
        _sym("call_with_deferred_panel")(self, _sym("handle_stream_delta"), self, payload)

    def chat(self, text, *, archive_quote=None, already_saved=False, images=None):
        if not self.chat_available or self.bridge.busy:
            return False
        self.pet_interaction()
        self.last_chat = time.monotonic()
        quote = _sym("normalize_archive_quote")(archive_quote)
        clean_images = _sym("normalize_vision_images")(images)
        if not already_saved and not self.save_chat_message(
            "user", text, archive_quote=quote, images_count=len(clean_images),
        ):
            return False
        if not already_saved and not getattr(self.args, "smoke_test", False):
            self.shell.capture_chat_memory(text)
        self._last_chat_payload = {"text": text, "archive_quote": quote, "images": list(clean_images)}
        self.delivery.cancel()
        self._clear_stream_preview()
        self.interrupt_voice("user_barge_in")
        self.pet.bubble.hide()
        self.panel.redraw()
        self.panel.status.setText("Miku 正在认真听你说…")
        self.pet.set_pose("thinking", 2, gesture=False)
        send_kwargs = {}
        if quote:
            send_kwargs["archive_quote"] = quote
        if clean_images:
            send_kwargs["images"] = clean_images
        if send_kwargs:
            try:
                self.bridge.send("chat", text, **send_kwargs)
            except TypeError:
                send_kwargs.pop("images", None)
                self.bridge.send("chat", text, **send_kwargs) if send_kwargs else self.bridge.send("chat", text)
        else:
            self.bridge.send("chat", text)
        self.panel.track_quoted_turn(self.bridge.sequence, text, quote)
        return True

    def send_chat(self, text, *, archive_quote=None, already_saved=False, images=None):
        return self.chat(text, archive_quote=archive_quote, already_saved=already_saved, images=images)

    def cancel_chat(self):
        self.interrupt_voice("user_barge_in")
        return self.scene_manager.cancel_chat()

    def regenerate_last_reply(self):
        return self.scene_manager.regenerate_last_reply()

    def summarize_today(self):
        return self.scene_manager.summarize_today()

    def save_chat_message(self, role, text, source="chat", *, sticker=None, archive_quote=None,
                          thinking=None, offline=False, images_count=0):
        return _sym("call_with_deferred_panel")(
            self, _sym("save_controller_chat_message"), self, role, text, source, sticker=sticker,
            archive_quote=archive_quote, thinking=thinking, offline=offline, images_count=images_count,
        )

    def reply(self, result):
        _sym("call_with_deferred_panel")(self, _sym("handle_bridge_reply"), self, result)

    def request_voice(self, text, source):
        if (
            self.closing or self.active_mode != "normal" or self.bridge.busy
            or not self.store.settings["voice"] or self.paused or self.manual_hidden or self.speech_suppressed or self.meeting_dnd_active
        ):
            return
        if source == "proactive" and not self.unsolicited_allowed():
            return
        self.voice_origin = source
        self.bridge.send("voice", text)

    def sync_term_inscription(self, *, active_effect=None):
        term = self.ambience.display_term(active_effect=active_effect) if self.active_mode == "normal" else self.ambience.today_term
        self.term_inscription.set_term(term)

    def sync_festival(self, wall=None):
        day = (wall or self.local_now()).date()
        schedule = (day, self.store.settings["festivals"])
        if schedule != self.festival_day:
            today = _sym("festival_on")(day)
            key = today if schedule[1] else ""
            self.pet.set_festival(key)
            self.festival_scene.set_festival(key)
            self.festival_play.set_day(day, today)
            if self.motion_preview is not None:
                self.motion_preview.stage.set_festival(key)
            self.festival_day = schedule

    def tick(self):
        if not self.closing:
            _sym("call_with_deferred_panel")(self, self._tick_step)

    def _tick_step(self):
        now = time.monotonic()
        self.shell.recheck_auto_hide_taskbar(now)
        wall = self.local_now()
        self.ambience.update_calendar(wall)
        self.sync_term_inscription()
        self.sync_festival(wall)
        self.last_idle = _sym("native").idle_seconds()
        self.update_visibility()
        self.check_sleep_schedule(now)
        self.sync_skin_schedule(wall)
        self.agenda_windows.poll(self.speech_suppressed or self.meeting_dnd_active or self.paused or self.manual_hidden)
        if self.speech_suppressed:
            self.pet.bubble.hide()
            self.stop_voice()
        self.pomodoro.tick()
        self.show_focus_notice()
        self.sync_activity()
        self.festival_play.tick(wall)
        if self.festival_play.halloween.phase != "idle":
            self.idle_schedule.interact(now)
            self.edge_schedule.interact(now)
            self.pet.interrupt_idle_choreography()
            return
        self.autonomy.tick_proactive(now)
        self.poll_fufu(now)
        self.poll_idle_choreography(now)
        self.poll_edge_autonomy(now)
        _sym("poll_controller_system_sensors")(self, now)
        _sym("poll_controller_context_and_companion")(self, now)

    def play_voice_event(self, category: str, **kwargs) -> bool:
        vm = getattr(self, "voice_manager", None)
        return vm.play_event(category, **kwargs) if vm is not None else False

    def speak_chat_reply(self, text: str, *, source: str = "chat", emotion: str | None = None) -> bool:
        vm = getattr(self, "voice_manager", None)
        if vm is None:
            return False
        try:
            return vm.speak_chat_reply(text, source=source, emotion=emotion)
        except TypeError:
            return vm.speak_chat_reply(text, source=source)

    def play_voice(self, path, *, allow_in_focus=False, allow_in_sing=False, force_preview=False, volume=None):
        return _sym("call_with_deferred_panel")(
            self, _sym("play_controller_voice"), self, path, allow_in_focus=allow_in_focus, allow_in_sing=allow_in_sing,
            force_preview=force_preview, volume=volume,
            clock=time.monotonic, player_factory=lambda: _sym("native").VoicePlayer(),
        )

    def enqueue_voice_stream(self, path, *, stream_gen=None, volume=None):
        return _sym("call_with_deferred_panel")(
            self, _sym("enqueue_controller_voice_stream"), self, path, stream_gen=stream_gen, volume=volume,
            clock=time.monotonic, player_factory=lambda: _sym("native").VoicePlayer(),
        )

    def interrupt_voice(self, reason=""):
        vm = getattr(self, "voice_manager", None)
        if vm is not None and callable(getattr(vm, "interrupt_speech", None)):
            vm.interrupt_speech(reason)
        else:
            self.stop_voice()

    def stop_voice(self):
        self._voice_play_token += 1
        self.voice_until = 0.0
        if getattr(self, "voice_manager", None) is not None:
            self.voice_manager.stop()
        if self.bridge.pending and self.bridge.pending.get("prefetch_voice"):
            self.bridge.cancel_voice(self.bridge.pending["id"])
        if self.player:
            self.player.stop()
        self.delivery.discard_voice()

    def quit(self):
        self.app.exit(0)

    def shutdown(self):
        _shutdown_controller(self, _sym, QEvent.DeferredDelete)


def main():
    return _run_app(
        ROOT,
        Controller,
        _sym,
        qapp_cls=QApplication,
        qfont_cls=QFont,
        qtimer_cls=QTimer,
    )


def __getattr__(name: str):
    """兜底惰性导出 Panel/STYLE/Bridge 等全部既有模块符号，保持外部引用 100% 透明兼容。"""
    return _sym(name)


if __name__ == "__main__":
    _run_cli_main(ROOT, main, _sym)

"""统一时间出口、自主动作/漫步/搭话节律判断与 4 档动态自适应帧率调度器。"""
from __future__ import annotations

from datetime import datetime
import math
import random
import time

from PySide6.QtCore import QPointF, QRect
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from idle_events import autonomy_pace_profile, normalize_autonomy_pace
from miku_core.dnd_policy import (
    build_dnd_snapshot,
    is_autonomy_suppressed,
    is_bubble_suppressed,
)
from pet_physics import step_pet_throw_arc, step_roam_cross_screen_y, virtual_roam_span
import screen_edge
from seasonal import SHELTER_WEATHER
from seasonal_art import shelter_pose
from shelter_arm import release_weather_art
from skin_manifest import pet_capabilities

_REAL_DATETIME = datetime


def local_now() -> datetime:
    """统一本地时间入口。"""
    return datetime.now()


def wall_now(local_now_fn, current_datetime_cls=None, real_datetime_cls=None) -> datetime:
    """统一墙钟时间入口：优先兼容单元测试对 main.datetime 的临时替换。"""
    ref = _REAL_DATETIME if real_datetime_cls is None else real_datetime_cls
    if current_datetime_cls is not None and current_datetime_cls is not ref:
        return current_datetime_cls.now()
    return local_now_fn()


def monotonic_now() -> float:
    """统一单调时钟入口（通过模块属性调用，100% 兼容 patch time.monotonic）。"""
    return time.monotonic()


def sync_autonomy_pace(controller, now: float | None = None) -> str:
    """读取并归一化动作活跃度档位，同步到全部自主调度器。"""
    store = getattr(controller, "store", None)
    settings = getattr(store, "settings", None)
    raw_pace = settings.get("autonomy_pace", "balanced") if isinstance(settings, dict) else "balanced"
    pace = normalize_autonomy_pace(raw_pace)
    ts = monotonic_now() if now is None else now
    for attr in ("idle_schedule", "fufu_schedule", "edge_schedule"):
        sched = getattr(controller, attr, None)
        setter = getattr(sched, "set_pace", None) if sched is not None else None
        if callable(setter):
            setter(pace, ts)
    return pace


class AdaptiveFrameScheduler:
    """4 档动态自适应帧率调度器，兼顾交互丝滑与挂机 CPU 显著降耗。

    档位定义：
      - 档位 1 (0 ms / 停止)：隐藏、全屏避让、系统锁屏或退出 → 停止渲染定时器；
      - 档位 2 (16 ms / 60 fps)：拖拽、摸头、活跃动作/睡衣动画、走动/滑行、过渡、唱歌律动、气泡、眼动；
      - 档位 3 (33 ms / ~30 fps)：常规站立轻呼吸冷却期、专注/睡姿微动、天气粒子、近距光标感知；
      - 档位 4 (72 ms / ~14 fps)：纯静息待机（连续 >6s 无动作/近距交互/声音与过渡），大幅降低挂机 CPU。
    """

    TIER_PAUSED = 0
    TIER_ACTIVE = 16
    TIER_AMBIENT = 33
    TIER_IDLE = 72
    PAUSED_MODE_INTERVAL = 200

    IDLE_HOLD_SECONDS = 6.0
    IDLE_QUANT_PX = 0.45
    SLEEP_QUANT_PX = 0.65
    CURSOR_NEAR_MARGIN = 120
    _SLEEVE_CHANNELS = ("wrist_l", "wrist_r", "cloth_l", "cloth_r")
    _FOOT_CHANNELS = (
        "left_foot_x", "left_foot_y", "left_foot_angle",
        "right_foot_x", "right_foot_y", "right_foot_angle",
    )

    def __init__(self, now: float | None = None):
        ts = time.monotonic() if now is None else float(now)
        self.last_active_at = ts
        self.current_interval = self.TIER_ACTIVE
        self.current_tier = 2

    @classmethod
    def tier_for_interval(cls, interval: int) -> int:
        if interval <= 0:
            return 1
        if interval <= cls.TIER_ACTIVE:
            return 2
        if interval <= 45:
            return 3
        return 4

    def note_activity(self, now: float | None = None):
        """记录一次活跃交互或动作时刻，将静息计时重新归零。"""
        ts = time.monotonic() if now is None else float(now)
        self.last_active_at = ts

    def _sync_monotonic_origin(self, now: float):
        """若测试把单调时钟向后重置，同步校正基准时间避免出现负时长或误降档。"""
        if now < self.last_active_at:
            self.last_active_at = now

    def is_paused_state(self, pet) -> bool:
        """判断是否应进入档位 1（0 fps / 暂停渲染定时器）。"""
        c = pet.controller
        return bool(
            c.closing
            or not pet.isVisible()
            or c.manual_hidden
            or c.speech_suppressed
        )

    def is_cursor_near(self, pet) -> bool:
        """判断光标是否位于桌宠近距交互感知范围内。"""
        if not pet.isVisible():
            return False
        margin = self.CURSOR_NEAR_MARGIN
        return pet.frameGeometry().adjusted(-margin, -margin, margin, margin).contains(QCursor.pos())

    def _high_dpi_ok(self, pet) -> bool:
        return pet.width() * pet.devicePixelRatioF() <= 650

    def compute_daily_activity(
        self, pet, previous_pose, now: float, *,
        opening: float = 0.0, irritation: float = 0.0, had_pending: bool = False,
    ) -> tuple[bool, bool]:
        """评估日常站立帧的动作活跃度，返回 (must_60fps, is_active)。"""
        pose = pet.pose
        c = pet.controller
        force_60 = bool(
            pet.peek_out is not None
            or pet.pajama_action is not None
            or pet.pajama_exit_action is not None
            or pet.dragging
            or pet.press is not None
            or pet.throw_arc is not None
        )
        step_dt = max(0.016, min(0.25, float(pose.time) - float(previous_pose.time)))
        joint_change = sum(
            abs(a - b)
            for a, b in zip(
                pose.hair_left + pose.hair_right,
                previous_pose.hair_left + previous_pose.hair_right,
                strict=False,
            )
        )
        foot_change = (
            abs(pose.left_foot_x - previous_pose.left_foot_x)
            + abs(pose.left_foot_y - previous_pose.left_foot_y)
            + abs(pose.left_foot_angle - previous_pose.left_foot_angle)
            + abs(pose.right_foot_x - previous_pose.right_foot_x)
            + abs(pose.right_foot_y - previous_pose.right_foot_y)
            + abs(pose.right_foot_angle - previous_pose.right_foot_angle)
        )
        sleeve_change = (
            abs(pose.wrist_l - previous_pose.wrist_l)
            + abs(pose.wrist_r - previous_pose.wrist_r)
            + abs(pose.cloth_l - previous_pose.cloth_l)
            + abs(pose.cloth_r - previous_pose.cloth_r)
        )
        sleeve_offset = max(abs(pose.wrist_l), abs(pose.wrist_r), abs(pose.cloth_l), abs(pose.cloth_r))
        gaze_moving = (
            abs(pose.gaze_x - previous_pose.gaze_x) > max(0.02, 1.5 * step_dt)
            and max(abs(pose.gaze_x), abs(previous_pose.gaze_x)) > 0.10
        )
        # 呼吸微摆按 step_dt 归一化为角速率阈值，避免 14fps 大步长把纯静息呼吸误判为活跃动作
        active = bool(
            force_60
            or had_pending
            or pet.hand_fan.lift > 0.0
            or now < pet.cpu_fan_until
            or pet.motion.fufu_active
            or 0.02 < opening < 0.99
            or pose.action_mix > 0.015
            or pet.pending_action != "none"
            or pet.comfort.kind is not None
            or abs(pet.velocity) > 0.5
            or pose.walk_mix > 0.04
            or irritation > 0.01
            or now < max(pet.talk_until, c.voice_until)
            or pet.bubble.isVisible()
            or abs(pose.head_angle - previous_pose.head_angle) > max(0.035, 1.2 * step_dt)
            or joint_change > max(0.035, 1.2 * step_dt)
            or foot_change > 0.02
            or sleeve_change > 0.02
            or sleeve_offset > 0.03
            or abs(pose.look_yaw - previous_pose.look_yaw) > 0.003
            or gaze_moving
            or abs(pose.gesture_l) + abs(pose.gesture_r) > 0.03
        )
        return force_60, active

    def decide_daily_interval(
        self, pet, previous_pose, now: float, *,
        opening: float = 0.0, irritation: float = 0.0, had_pending: bool = False,
    ) -> int:
        """为 normal 日常站立状态决策 4 档动态刷新间隔。"""
        if self.is_paused_state(pet):
            return self.TIER_PAUSED
        self._sync_monotonic_origin(now)
        force_60, active = self.compute_daily_activity(
            pet, previous_pose, now, opening=opening, irritation=irritation, had_pending=had_pending,
        )
        if active:
            self.last_active_at = now
            if force_60 or self._high_dpi_ok(pet):
                return self.TIER_ACTIVE
            return self.TIER_AMBIENT
        # 自然眨眼瞬时抬升帧率保证眼睑丝滑，但不重置 last_active_at，睁眼后立刻回落 14fps 省电档
        if 0.02 < pet.pose.blink < 0.98:
            return self.TIER_ACTIVE if self._high_dpi_ok(pet) else self.TIER_AMBIENT

        # 非活跃帧：先检查是否存在近期活跃、天气粒子、注视光标、透明度过渡或近距悬停
        c = pet.controller
        work_fading = bool(pet.work_mode and 0.25 < pet._work_opacity < 0.99)
        weather_moving = bool(pet.weather_visible() and (pet.atmosphere or opening > 0.0))
        keep_ambient = (
            (now - self.last_active_at) < self.IDLE_HOLD_SECONDS
            or now < pet.look_until
            or pet.target_x is not None
            or bool(c.bridge.busy)
            or weather_moving
            or work_fading
            or self.is_cursor_near(pet)
        )
        return self.TIER_AMBIENT if keep_ambient else self.TIER_IDLE

    def decide_edge_interval(self, pet, edge, now: float, *, previous_pose=None, irritation: float = 0.0, flowers: bool = False) -> int:
        """为边缘停靠姿态（侧边探头 / 顶边秋千 / 坐任务栏）决策刷新间隔。"""
        if self.is_paused_state(pet):
            return self.TIER_PAUSED
        self._sync_monotonic_origin(now)
        if edge.kind in ("left", "right"):
            self.last_active_at = now
            return self.TIER_ACTIVE
        if edge.kind == "swing":
            self.last_active_at = now
            return self.TIER_ACTIVE if self._high_dpi_ok(pet) else self.TIER_AMBIENT

        # edge.kind == "sit"：坐任务栏支持交互高刷 (60fps)、常规轻呼吸 (30fps) 与长时间纯静息省电 (14fps)
        pose = pet.pose
        c = pet.controller
        interactive_sit = bool(
            pet.press is not None
            or pet.dragging
            or irritation > 0.01
            or pet.comfort.kind is not None
            or pet.pending_action != "none"
            or pose.action_mix > 0.015
            or edge.play > 0.02
        )
        if interactive_sit:
            self.last_active_at = now
            return self.TIER_ACTIVE if self._high_dpi_ok(pet) else self.TIER_AMBIENT
        active_sit = bool(
            now < max(pet.talk_until, c.voice_until)
            or pet.bubble.isVisible()
            or (previous_pose is not None and (
                abs(pose.look_yaw - previous_pose.look_yaw) > 0.003
                or (
                    abs(pose.gaze_x - previous_pose.gaze_x) > 0.03
                    and max(abs(pose.gaze_x), abs(previous_pose.gaze_x)) > 0.10
                )
            ))
        )
        if active_sit:
            self.last_active_at = now
            return self.TIER_AMBIENT
        if 0.02 < pose.blink < 0.98:
            return self.TIER_AMBIENT
        if (
            (now - self.last_active_at) < self.IDLE_HOLD_SECONDS
            or flowers
            or now < pet.look_until
            or bool(c.bridge.busy)
            or self.is_cursor_near(pet)
        ):
            return self.TIER_AMBIENT
        return self.TIER_IDLE

    def decide_activity_interval(self, pet, now: float) -> int:
        """为非 normal 模式（sing / focus / sleep / 睡眠过渡）决策 4 档动态刷新间隔。"""
        if self.is_paused_state(pet):
            return self.TIER_PAUSED
        self._sync_monotonic_origin(now)
        c = pet.controller
        if c.animation_paused:
            return self.PAUSED_MODE_INTERVAL
        if c.transition_kind:
            self.last_active_at = now
            return self.TIER_ACTIVE if self._high_dpi_ok(pet) else self.TIER_AMBIENT
        if c.active_mode == "sing":
            self.last_active_at = now
            return self.TIER_ACTIVE if self._high_dpi_ok(pet) else self.TIER_AMBIENT
        festival_play = c.festival_play
        inserted_at = festival_play.inserted_at if festival_play is not None else None
        if inserted_at is not None and not c.paused and festival_play.stocking_visible():
            from christmas_stocking import GIFT_SECONDS
            if 0.0 <= (now - inserted_at) < GIFT_SECONDS:
                self.last_active_at = now
                return self.TIER_ACTIVE if self._high_dpi_ok(pet) else self.TIER_AMBIENT
        # focus / sleep：刚切入或有气泡/交互/近距鼠标时走 33ms 轻呼吸；持续纯静息 >6s 降入 72ms 省电档
        active_overlay = bool(
            pet.press is not None
            or pet.dragging
            or pet.bubble.isVisible()
            or now < max(pet.talk_until, c.voice_until)
            or bool(c.bridge.busy)
        )
        if active_overlay:
            self.last_active_at = now
            return self.TIER_AMBIENT
        if (now - self.last_active_at) < self.IDLE_HOLD_SECONDS or self.is_cursor_near(pet):
            return self.TIER_AMBIENT
        return self.TIER_IDLE

    def daily_quant_px(
        self, pet, now: float, *, interval: int,
        opening: float = 0.0, irritation: float = 0.0, had_pending: bool = False,
    ) -> float:
        """日常站立纯静息（14fps 且无任何交互/动作/天气/气泡/花瓣雨）返回亚像素脏检阈值，否则 0。"""
        if interval != self.TIER_IDLE:
            return 0.0
        c = pet.controller
        if (
            not pet_capabilities(pet).supports_dirty_pose_skip
            or pet.peek_out is not None
            or pet.dragging
            or pet.press is not None
            or pet.throw_arc is not None
            or opening > 0.0
            or pet.hand_fan.lift > 0.0
            or now < pet.cpu_fan_until
            or irritation > 0.001
            or had_pending
            or pet.pending_action != "none"
            or pet.comfort.kind is not None
            or pet.motion.fufu_active
            or pet.motion.idle_choreography_active
            or pet.bubble.isVisible()
            or now < max(pet.talk_until, c.voice_until)
            or now < pet.celebration_until
            or (pet.work_mode and 0.25 < pet._work_opacity < 0.99)
            or (pet.weather_visible() and bool(pet.atmosphere))
            or pet.rendered.isNull()
        ):
            return 0.0
        dpr = pet.devicePixelRatioF()
        rendered_dpr = pet.rendered.devicePixelRatio()
        if abs(rendered_dpr - dpr) > 0.01 or round(pet.rendered.width() / rendered_dpr) != pet.width():
            return 0.0
        return self.IDLE_QUANT_PX

    def activity_quant_px(self, pet, now: float, *, interval: int) -> float:
        """睡眠/专注纯静息（14fps 且无过渡/交互/气泡/花瓣雨）返回亚像素脏检阈值，否则 0。"""
        if interval != self.TIER_IDLE:
            return 0.0
        c = pet.controller
        if (
            c.transition_kind
            or c.active_mode not in ("sleep", "focus")
            or c.animation_paused
            or pet.dragging
            or pet.press is not None
            or pet.bubble.isVisible()
            or now < max(pet.talk_until, c.voice_until)
            or now < pet.celebration_until
            or (pet.work_mode and 0.25 < pet._work_opacity < 0.99)
            or pet.rendered.isNull()
        ):
            return 0.0
        dpr = pet.devicePixelRatioF()
        rendered_dpr = pet.rendered.devicePixelRatio()
        if abs(rendered_dpr - dpr) > 0.01 or round(pet.rendered.width() / rendered_dpr) != pet.width():
            return 0.0
        return self.SLEEP_QUANT_PX if c.active_mode == "sleep" else self.IDLE_QUANT_PX

    def apply(self, timer, interval: int, *, start_if_stopped: bool = False) -> int:
        """将目标间隔增量应用到 QTimer，仅在状态或间隔实际变化时调用 setInterval/start/stop。"""
        target = int(interval)
        self.current_interval = target
        self.current_tier = self.tier_for_interval(target)
        if timer is None:
            return target
        if target <= 0:
            if timer.isActive():
                timer.stop()
            return 0
        if not timer.isActive():
            if start_if_stopped:
                timer.start(target)
            elif timer.interval() != target:
                timer.setInterval(target)
        elif timer.interval() != target:
            timer.setInterval(target)
        return target

    def boost(self, timer, now: float | None = None) -> int:
        """手动交互/过渡瞬间立即升频至档位 2 (16ms)。"""
        self.note_activity(now)
        if timer is not None and timer.interval() != self.TIER_ACTIVE:
            timer.setInterval(self.TIER_ACTIVE)
        self.current_interval = self.TIER_ACTIVE
        self.current_tier = 2
        return self.TIER_ACTIVE

    def wake(self, timer, now: float | None = None) -> int:
        """从隐藏/锁屏恢复显示时立刻重启定时器并归零静息计数。"""
        self.note_activity(now)
        return self.apply(timer, self.TIER_ACTIVE, start_if_stopped=True)

    def pause(self, timer) -> int:
        """隐藏/全屏/退出时立刻进入档位 1 停止定时器。"""
        return self.apply(timer, self.TIER_PAUSED)


class AutonomyScheduler:
    """承接自主动作、抱抱 Fufu、边缘自主探索、居家听雨暖心气泡与主动搭话节律判断。"""

    PAJAMA_WEATHER_BUBBLE_COOLDOWN = 45 * 60.0
    _PAJAMA_RAIN_WEATHER = frozenset(("drizzle", "rain", "downpour", "thunder", "hail"))
    _PAJAMA_SNOW_WEATHER = frozenset(("snow", "winter"))
    _PAJAMA_WEATHER_LINES = {
        "rain": (
            "窗外淅淅沥沥下雨啦，穿着睡衣窝在屋里听雨声最安心了♪",
            "外头飘着雨呢，不用急着出门，在屋里暖暖和和地听雨吧♪",
        ),
        "snow": (
            "窗外飘起小雪啦，裹着睡衣在暖屋里静静看雪好惬意呀♪",
            "外头下雪了呢，屋里暖烘烘的，正好穿着睡衣陪你慢慢忙♪",
        ),
    }

    def __init__(self, controller):
        self.controller = controller
        self._pajama_weather_seen: set[tuple[object, str]] = set()
        self._last_pajama_weather_bubble_at = float("-inf")
        self._pajama_weather_line_idx: dict[str, int] = {"rain": 0, "snow": 0}

    def unsolicited_allowed(self) -> bool:
        c = self.controller
        snap = build_dnd_snapshot(c)
        return (
            c.active_mode == "normal"
            and c.store.settings["proactive"]
            and not is_autonomy_suppressed(snap)
            and c.last_idle < 600
            and not c.panel.isVisible()
        )

    def conversation_busy(self, now: float) -> bool:
        c = self.controller
        return (
            c.bridge.busy
            or c.delivery.active
            or c.delivery.voice_timer.isActive()
            or now < c.voice_until
        )

    def idle_stage_available(self) -> bool:
        c = self.controller
        pet = c.pet
        # Weather can change between a network/calendar update and the next
        # animation frame. Draw only when both the live and displayed skies allow it.
        if is_autonomy_suppressed(build_dnd_snapshot(c)):
            return False
        return (
            pet.weather_visible()
            and c.store.settings["idle_gestures"]
            and not c.speech_suppressed
            and pet.isVisible()
            and c.ambience.effect() not in SHELTER_WEATHER
            and pet.atmosphere not in SHELTER_WEATHER
        )

    def ready_for_idle_art(self, now: float) -> bool:
        c = self.controller
        pet = c.pet
        return (
            not self.conversation_busy(now)
            and not pet.bubble.isVisible()
            and not c.menu.isVisible()
            and c.agenda_windows.popup is None
            and pet.press is None
            and not pet.dragging
            and pet.throw_arc is None
            and pet.edge_glide is None
            and not c.feedback_action
            and pet.touch_mood.level(now) < 0.02
            and pet.target_x is None
            and abs(pet.velocity) < 2
            and pet.pending_action == "none"
            and now >= pet.action_busy_until
            and pet.pose.action_mix < 0.03
            and not pet.motion.fufu_active
            and pet.comfort.kind is None
            and c.ambience.umbrella == 0.0
        )

    def _blocking_ui_visible(self) -> bool:
        c = self.controller
        return any(
            w is not None and w.isVisible()
            for w in (
                c.panel, c.menu, c.motion_preview, c.action_picker, c.focus_dialog,
                c.daily_lot_dialog, c.panel.archive_dialog, c.onboarding_dialog,
            )
        )

    def choreography_available(self, now: float) -> bool:
        c = self.controller
        pet = c.pet
        if (
            not self.idle_stage_available()
            or self.conversation_busy(now)
            or pet.bubble.isVisible()
            or pet.dragging
            or pet.press is not None
            or pet.throw_arc is not None
            or pet.comfort.kind
            or c.feedback_action
            or pet.motion.fufu_active
            or pet.hand_fan.lift
            or c.ambience.effect() == "heat"
            or c.festival_play.halloween.phase != "idle"
            or c.agenda_windows.windows()
        ):
            return False
        return not self._blocking_ui_visible()

    def _edge_autonomy_available(self, now: float) -> bool:
        """评估当前皮肤是否允许自主前往边缘停靠（解耦 weather_visible / supports_weather_props）。"""
        c = self.controller
        pet = c.pet
        caps = pet_capabilities(pet)
        if not caps.supports_edge_dock:
            return False
        if is_autonomy_suppressed(build_dnd_snapshot(c, now_mono=now)):
            return False
        sheltering = caps.supports_weather_props and (
            c.ambience.effect() in SHELTER_WEATHER or pet.atmosphere in SHELTER_WEATHER
        )
        if (
            c.active_mode != "normal"
            or c.paused
            or c.manual_hidden
            or c.speech_suppressed
            or pet.ambient_suppressed
            or not pet.isVisible()
            or not c.store.settings["idle_gestures"]
            or sheltering
            or (caps.supports_weather_props and c.ambience.effect() == "heat")
            or self.conversation_busy(now)
            or pet.bubble.isVisible()
            or pet.dragging
            or pet.press is not None
            or pet.throw_arc is not None
            or pet.comfort.kind
            or c.feedback_action
            or pet.motion.fufu_active
            or pet.hand_fan.lift
            or pet.pajama_action is not None
            or pet.pajama_exit_action is not None
            or c.festival_play.halloween.phase != "idle"
            or c.agenda_windows.windows()
        ):
            return False
        return not self._blocking_ui_visible()

    def poll_pajama_weather_bubble(self, now: float) -> bool:
        """居家睡衣态遇雨/雪天气时弹出克制温暖的室内听雨/观雪气泡并联动室内雨声语音（绝不撑伞）。"""
        c = self.controller
        pet = c.pet
        if not pet.is_pajama:
            return False
        if is_autonomy_suppressed(build_dnd_snapshot(c, now_mono=now)):
            return False
        if (
            c.closing
            or c.active_mode != "normal"
            or pet.ambient_suppressed
            or not pet.isVisible()
            or self.conversation_busy(now)
            or pet.bubble.isVisible()
            or pet.dragging
            or pet.press is not None
            or pet.throw_arc is not None
            or c.agenda_windows.popup is not None
            or c.festival_play.halloween.phase != "idle"
            or self._blocking_ui_visible()
        ):
            return False
        wall = c.wall_now()
        if c.engine.is_quiet_hour(wall.hour):
            return False

        raw_weather = str(pet.atmosphere or c.ambience.effect() or "").strip().lower()
        if raw_weather in self._PAJAMA_RAIN_WEATHER:
            weather_kind = "rain"
        elif raw_weather in self._PAJAMA_SNOW_WEATHER:
            weather_kind = "snow"
        else:
            return False

        dedupe_key = (wall.date(), weather_kind)
        if dedupe_key in self._pajama_weather_seen:
            return False
        if now >= self._last_pajama_weather_bubble_at and (
            now - self._last_pajama_weather_bubble_at
        ) < self.PAJAMA_WEATHER_BUBBLE_COOLDOWN:
            return False

        # 居家睡衣在室内听雨/观雪，绝不撑伞
        if c.ambience is not None:
            c.ambience.umbrella = 0.0
        lines = self._PAJAMA_WEATHER_LINES[weather_kind]
        idx = self._pajama_weather_line_idx.get(weather_kind, 0) % len(lines)
        self._pajama_weather_line_idx[weather_kind] = idx + 1
        line = lines[idx]

        self._pajama_weather_seen.add(dedupe_key)
        self._last_pajama_weather_bubble_at = now
        pet.bubble.say(line, 6.5)
        c.play_voice_event("weather_rain_indoor")
        return True

    def poll_fufu(self, now: float):
        c = self.controller
        pace = sync_autonomy_pace(c, now)
        if pace == "still":
            return
        if c.fufu_schedule.due(
            now,
            c.local_now().hour,
            available=pet_capabilities(c.pet).supports_fufu and self.idle_stage_available(),
            ready=self.ready_for_idle_art(now),
        ):
            c.pet.perform_action("hug_fufu")

    def poll_idle_choreography(self, now: float):
        c = self.controller
        pace = sync_autonomy_pace(c, now)
        if pace == "still":
            return
        suppressed = is_autonomy_suppressed(build_dnd_snapshot(c, now_mono=now))
        if c.pet.is_pajama:
            if not suppressed:
                self.poll_pajama_weather_bubble(now)
            available = (
                not suppressed
                and c.active_mode == "normal"
                and c.store.settings["idle_gestures"]
                and c.pet.isVisible()
                and c.pet.edge is None
                and c.pet.edge_glide is None
                and c.pet.peek_out is None
                and c.pet.pajama_action is None
                and not self._blocking_ui_visible()
            )
            ready = available and self.ready_for_idle_art(now)
            if c.idle_schedule.due(now, available=available, ready=ready):
                from pajama_skin import choose_pajama_action
                picked = choose_pajama_action(
                    c.pet.pajama_renderer.available_actions(),
                    hour=c.local_now().hour,
                    recent=c.pet.pajama_recent,
                )
                if picked and c.pet.perform_action(picked):
                    c.idle_schedule.started(now)
            return
        available = (
            not suppressed
            and pet_capabilities(c.pet).supports_idle_choreography
            and self.choreography_available(now)
        )
        if not available:
            c.pet.interrupt_idle_choreography()
        if c.idle_schedule.due(now, available=available, ready=available and self.ready_for_idle_art(now)):
            if c.pet.perform_action(c.pet.director.next_idle_choreography()):
                c.idle_schedule.started(now)

    def poll_edge_autonomy(self, now: float) -> bool:
        """在日常空闲且允许散步时，随机触发坐任务栏、顶边荡秋千（限支持秋千的皮肤）或短暂侧边探头。"""
        c = self.controller
        pace = sync_autonomy_pace(c, now)
        if pace == "still":
            return False
        pet = c.pet
        caps = pet_capabilities(pet)
        available = (
            c.store.settings["roam"]
            and c.last_idle <= 150
            and self._edge_autonomy_available(now)
            and pet.edge is None
            and pet.edge_glide is None
            and pet.peek_out is None
        )
        ready = available and self.ready_for_idle_art(now) and not pet.motion.idle_choreography_active
        if not c.edge_schedule.due(now, available=available, ready=ready):
            return False
        screen = QApplication.screenAt(pet.geometry().center()) or QApplication.primaryScreen()
        if screen is None:
            return False
        screens = QApplication.screens()
        bar = screen_edge.taskbar_rect(screen)
        from edge_autonomy import plan_auto_edge
        if caps.supports_edge_swing:
            plan = plan_auto_edge(
                screen, screens, pet.pos(), pet.width(), pet.height(), bar, c.edge_schedule,
            )
        else:
            candidates = {}
            sit_plan = plan_auto_edge(
                screen, screens, pet.pos(), pet.width(), pet.height(), bar, c.edge_schedule,
                preferred_kind="sit",
            )
            if sit_plan is not None:
                candidates[sit_plan[0]] = sit_plan[1]
            geo = screen.geometry()
            mid_x = pet.pos().x() + pet.width() / 2.0
            sides = ("left", "right") if (mid_x - geo.left()) <= (geo.right() - mid_x) else ("right", "left")
            for side in sides:
                peek_plan = plan_auto_edge(
                    screen, screens, pet.pos(), pet.width(), pet.height(), bar, c.edge_schedule,
                    preferred_kind=side,
                )
                if peek_plan is not None:
                    candidates[peek_plan[0]] = peek_plan[1]
                    break
            chosen = c.edge_schedule.choose_kind(list(candidates)) if candidates else None
            plan = (chosen, candidates[chosen]) if chosen in candidates else None
        if plan is None:
            return False
        kind, target = plan
        if kind == "swing" and not caps.supports_edge_swing:
            return False
        return pet.begin_auto_edge(kind, target, screen.name(), now)

    def tick_proactive(self, now: float):
        c = self.controller
        had_followup = bool(c.engine._pending_followup)
        snap = build_dnd_snapshot(c, now_mono=now)
        event = c.engine.tick(
            now=now,
            idle_seconds=c.last_idle,
            hour=c.wall_now().hour,
            paused=c.active_mode != "normal" or is_bubble_suppressed(snap),
            fullscreen=snap.speech_suppressed,
            chatting=(
                c.bridge.busy
                or c.panel.isVisible()
                or now - c.last_chat < 180
                or c.pet.pending_action == "hug_fufu"
                or c.pet.motion.fufu_active
            ),
        )
        if event and c.active_mode == "normal":
            if had_followup and not c.engine._pending_followup:
                if c.shell is not None:
                    c.shell.mark_followup_consumed()
            c.last_event = event
            if event.kind == "break":
                c.play_voice_event("break_reminder", unsolicited=True)
            c.bridge.send(
                "proactive",
                context={
                    "event": {"chat": "ambient", "break": "rest"}.get(event.kind, event.kind),
                    "idle_seconds": round(c.last_idle),
                    "situation": event.context,
                },
            )


def _roam_screens() -> list:
    """安全获取当前 Qt 屏幕列表，用于判断是否启用多显示器跨屏漫步。"""
    return list(QApplication.screens()) if QApplication.instance() is not None else []


def _pet_roam_area(pet, screens: list) -> QRect:
    """单屏或无屏时退化为 pet.area()；多显示器时按水平接壤规则返回虚拟漫步跨度。"""
    if len(screens) <= 1:
        return pet.area()
    return virtual_roam_span(pet.geometry(), screens)


def step_pet_daily_frame(pet, now: float, dt: float):
    """推进日常站立态漫步、拖拽惯性、睡衣动作生命周期、视线跟踪、摇扇/撑伞与 4 档帧率决策。"""
    c = pet.controller
    if getattr(pet, "throw_arc", None) is not None:
        if (
            pet.dragging
            or pet.press is not None
            or c.paused
            or pet.ambient_suppressed
            or c.manual_hidden
            or c.speech_suppressed
        ):
            pet.throw_arc = None
            pet.carry_velocity = QPointF()
            pet.velocity = 0.0
        elif step_pet_throw_arc(pet, now, dt):
            if pet.pajama_exit_action is not None and (
                not pet.is_pajama or now - pet.pajama_exit_started >= 0.30
            ):
                pet.pajama_exit_action = None
                pet.pajama_exit_started = 0.0
                pet.pajama_exit_elapsed = 0.0
            if pet.peek_out is not None and now - pet.peek_out.since >= screen_edge.UNFOLD_SECONDS:
                pet.peek_out = None
            irritation = pet.touch_mood.level(now)
            gaze = pet.pointer_gaze(now)
            pet.update_gestures(dt, now, gaze, irritation, False)
            pet.finish_action_tick()
            pet.place_bubble()
            pet.frame_scheduler.boost(pet.timer, now)
            if pet.isVisible():
                if pet.peek_out is not None:
                    pet.rendered = pet.draw_edge(now)
                else:
                    pet.rendered = pet.daily_frame(now)
                pet.update()
            return

    sheltering = pet.atmosphere in SHELTER_WEATHER and pet_capabilities(pet).supports_weather_props
    if sheltering:
        pet.target_x = None
        pet.velocity = 0.0
    if pet.pajama_action is not None:
        if (
            not pet.is_pajama or now >= pet.pajama_action_until or pet.dragging
            or pet.press is not None or c.paused
            or pet.ambient_suppressed or c.manual_hidden
            or (not pet.pajama_action_manual and (pet.bubble.isVisible() or c.panel.isVisible()))
        ):
            pet.stop_pajama_action(immediate=(not pet.is_pajama or pet.dragging or c.manual_hidden))
        else:
            pet.target_x = None
            pet.velocity = 0.0
    if pet.pajama_exit_action is not None:
        if not pet.is_pajama or pet.dragging or c.manual_hidden or now - pet.pajama_exit_started >= 0.30:
            pet.pajama_exit_action = None
            pet.pajama_exit_started = 0.0
            pet.pajama_exit_elapsed = 0.0

    irritation = pet.touch_mood.level(now)
    if pet.dragging and pet.touch_mood.held_pout(now) > 0.02:
        c.desktop_state.note("held_pout", now)
    blocked = (
        sheltering or pet.pajama_action is not None or pet.press is not None or pet.comfort.kind
        or irritation > 0.02 or c.paused or pet.ambient_suppressed or c.manual_hidden
        or c.panel.isVisible() or pet.bubble.isVisible()
        or c.conversation_busy(now) or c.last_idle > 150
        or is_autonomy_suppressed(build_dnd_snapshot(c, now_mono=now))
    )
    pace = normalize_autonomy_pace(c.store.settings.get("autonomy_pace", "balanced"))
    prof = autonomy_pace_profile(pace)
    autonomy_enabled = bool(prof["enabled"])
    interval_scale = float(prof["interval_scale"])
    if pet.press is not None or pet.dragging or blocked or not autonomy_enabled:
        pet.target_x = None
    if not pet.dragging and now > pet.until:
        if c.paused or pet.ambient_suppressed:
            pet.state = "sleepy"
        elif c.bridge.busy:
            pet.state = "thinking"
        elif c.last_idle > 150:
            pet.state = "sleepy"
        elif pet.target_x is not None:
            pet.state = "right" if pet.target_x > pet.world_x else "left"
        else:
            pet.state = "idle"
            if autonomy_enabled:
                if now >= pet.next_pose and not blocked:
                    if c.store.settings["idle_gestures"]:
                        pet.perform_action(
                            pet.director.choose("rest" if c.last_idle > 45 else "idle", remember=False)
                        )
                    pet.next_pose = now + random.uniform(18, 45) * interval_scale
                if now >= pet.next_move and now > pet.until and not blocked and c.store.settings["roam"]:
                    screens = _roam_screens()
                    area = _pet_roam_area(pet, screens)
                    margin = min(36, max(0, (area.width() - pet.width()) // 6))
                    left_bound = area.left() + margin
                    right_bound = max(left_bound, area.right() - pet.width() + 1 - margin)
                    pet.target_x = max(
                        left_bound, min(pet.x() + random.choice([-1, 1]) * random.randint(70, 220), right_bound)
                    )
                    pet.next_move = now + random.uniform(25, 65) * interval_scale

    desired = 0.0
    if pet.target_x is not None and not blocked and not pet.dragging and now > pet.until:
        delta = pet.target_x - pet.world_x
        desired = math.copysign(min(32.0, math.sqrt(2 * 80 * abs(delta))), delta)
    if pet.dragging or pet.press is not None:
        if pet.dragging:
            current = pet.pos()
            if pet.last_drag_pos is not None and dt > 1e-4:
                delta = current - pet.last_drag_pos
                instant = QPointF(
                    max(-260.0, min(260.0, delta.x() / dt)),
                    max(-260.0, min(260.0, delta.y() / dt)),
                )
                pet.carry_velocity += (instant - pet.carry_velocity) * min(1.0, dt * 14.0)
            pet.last_drag_pos = current
            pet.world_x = float(current.x())
        else:
            pet.carry_velocity = QPointF()
            pet.last_drag_pos = None
        pet.velocity = 0.0
    else:
        pet.carry_velocity = QPointF()
        pet.last_drag_pos = None
        pet.velocity += max(-80 * dt, min(80 * dt, desired - pet.velocity))
        new_x = pet.world_x + pet.velocity * dt
        if pet.target_x is not None and (
            (pet.target_x - pet.world_x) * (pet.target_x - new_x) <= 0 or abs(pet.target_x - new_x) < 0.2
        ):
            new_x = float(pet.target_x)
            pet.target_x = None
            pet.velocity = 0.0
            pet.state = "idle"
            pet.next_move = now + random.uniform(25, 65) * interval_scale
        screens = _roam_screens()
        if len(screens) > 1:
            span = virtual_roam_span(pet.geometry(), screens)
            clamped_x = max(float(span.left()), min(new_x, float(span.right() - pet.width() + 1)))
            safe_x, safe_y = step_roam_cross_screen_y(
                clamped_x,
                float(pet.y()),
                pet.width(),
                pet.height(),
                screens,
                dt=dt,
                target_x=pet.target_x,
            )
            pet.world_x = safe_x
            pet.move(round(pet.world_x), round(safe_y))
        else:
            area = pet.area()
            pet.world_x = max(float(area.left()), min(new_x, float(area.right() - pet.width() + 1)))
            pet.move(round(pet.world_x), pet.y())

    gaze = pet.pointer_gaze(now)
    if abs(pet.velocity) > 3:
        gaze = (pet.velocity / 45, gaze[1] * 0.3)
    previous_pose = pet.pose
    pet.update_gestures(
        dt, now, gaze, irritation,
        pet.weather_visible() and (pet.atmosphere == "wind" or pet.atmosphere.startswith("breeze_")),
    )
    if pet.peek_out is not None and now - pet.peek_out.since >= screen_edge.UNFOLD_SECONDS:
        pet.peek_out = None
    free_hand = (
        not pet.dragging and pet.weather_visible() and pet.pose.action_mix < 0.05
        and not pet.motion.fufu_active and pet.comfort.kind is None and irritation < 0.02
    )
    weather = c.ambience
    can_fan = pet_capabilities(pet).supports_hand_fan
    fan_free = (
        can_fan and free_hand and pet.press is None
        and pet.pending_action == "none" and now >= pet.action_busy_until
    )
    fanning_active = (
        can_fan
        and (pet.atmosphere == "heat" or now < pet.cpu_fan_until)
        and weather.umbrella == 0.0
    )
    pet.hand_fan.advance(dt, fanning_active, fan_free)
    opening = weather.umbrella_pose(pet.atmosphere, dt, free_hand and pet.hand_fan.lift == 0.0)
    if not opening and not pet.hand_fan.lift:
        release_weather_art(pet.renderer)
    pet.pose = shelter_pose(pet.pose, opening)
    had_pending = pet.pending_action != "none"
    pet.finish_action_tick()
    pet.place_bubble()

    target_interval = pet.frame_scheduler.decide_daily_interval(
        pet, previous_pose, now, opening=opening, irritation=irritation, had_pending=had_pending,
    )
    pet.frame_scheduler.apply(pet.timer, target_interval)
    if pet.isVisible():
        if pet.peek_out is not None:
            pet.rendered = pet.draw_edge(now)
            pet.place_bubble()
            if pet.motion.fufu_active:
                pet.repaint()
            else:
                pet.update()
        else:
            qpx = pet.frame_scheduler.daily_quant_px(
                pet, now, interval=target_interval, opening=opening,
                irritation=irritation, had_pending=had_pending,
            )
            previous_frame = pet.rendered
            frame = pet.daily_frame(now, quant_px=qpx) if qpx > 0.0 else pet.daily_frame(now)
            if frame is previous_frame and not frame.isNull():
                return
            pet.rendered = frame
            if pet.motion.fufu_active:
                pet.repaint()
            else:
                pet.update()

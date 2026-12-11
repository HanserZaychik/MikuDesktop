# -*- coding: utf-8 -*-
"""统一防打扰（DND）状态快照与分层门控谓词（纯标准库，严守零 PySide6 依赖）。

集中收敛桌面陪伴的 6 类防打扰状态（暂停/手动隐藏/同屏全屏或锁屏/会议与录屏免打扰/
定时免打扰/异屏全屏或系统专注静默）与深夜静默时段，对气泡、音频、自主动作、系统体感、
定时日程与番茄钟轻提醒提供单一真相源（Single Source of Truth）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import time
from typing import Any

from miku_core.runtime_log import log_exception_throttled

TEMP_DND_PRESET_MINUTES: tuple[int, ...] = (30, 60, 120)
_QUIET_REST_PHASES: frozenset[str] = frozenset(("short_break", "long_break"))


@dataclass(frozen=True)
class DndSnapshot:
    """控制器单时刻防打扰状态不可变快照。"""

    closing: bool = False
    active_mode: str = "normal"
    paused: bool = False
    manual_hidden: bool = False
    speech_suppressed: bool = False
    fullscreen_suppressed: bool = False
    locked_suppressed: bool = False
    meeting_dnd_active: bool = False
    temp_dnd_active: bool = False
    temp_dnd_remaining_sec: float = 0.0
    other_monitor_fullscreen: bool = False
    system_quiet_active: bool = False
    other_monitor_quiet_active: bool = False
    quiet_hour: bool = False
    focus_agenda_silent: bool = True
    focus_phase: str = ""


def _safe_bool_attr(obj: object, name: str, default: bool = False) -> bool:
    """安全读取布尔状态位，避免将未配置 Mock/MagicMock 对象误判为 True。"""
    if obj is None:
        return default
    val = getattr(obj, name, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return default


def _safe_str_attr(obj: object, name: str, default: str = "") -> str:
    if obj is None:
        return default
    val = getattr(obj, name, default)
    return val if isinstance(val, str) else default


def _safe_settings_dict(controller: object) -> dict[str, Any]:
    if controller is None:
        return {}
    store = getattr(controller, "store", None)
    if store is None:
        return {}
    settings = getattr(store, "settings", None)
    return settings if isinstance(settings, dict) else {}


def _safe_setting_bool(settings: dict[str, Any], key: str, default: bool) -> bool:
    val = settings.get(key, default)
    return val if isinstance(val, bool) else default


def temp_dnd_remaining_seconds(
    until_mono: float | int | None,
    now_mono: float | int | None = None,
) -> float:
    """计算定时免打扰剩余秒数（单调时钟）；未开启、非法值或已过期返回 0.0。"""
    if until_mono is None or isinstance(until_mono, bool):
        return 0.0
    try:
        until_val = float(until_mono)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(until_val) or until_val <= 0.0:
        return 0.0
    if now_mono is None:
        now_val = time.monotonic()
    elif isinstance(now_mono, bool):
        return 0.0
    else:
        try:
            now_val = float(now_mono)
        except (TypeError, ValueError):
            return 0.0
    if not math.isfinite(now_val):
        return 0.0
    return max(0.0, until_val - now_val)


def format_temp_dnd_label(remaining_sec: float | int) -> str:
    """将定时免打扰剩余秒数格式化为无省略号中文标签（如「临时免打扰（剩 42 分钟）」）。"""
    if isinstance(remaining_sec, bool):
        return "临时免打扰"
    try:
        sec = float(remaining_sec)
    except (TypeError, ValueError):
        return "临时免打扰"
    if not math.isfinite(sec) or sec <= 0.0:
        return "临时免打扰"
    mins = max(1, math.ceil(sec / 60.0))
    if mins < 60:
        return f"临时免打扰（剩 {mins} 分钟）"
    hours, rem = divmod(mins, 60)
    if rem == 0:
        return f"临时免打扰（剩 {hours} 小时）"
    return f"临时免打扰（剩 {hours} 小时 {rem} 分钟）"


def _resolve_local_hour(controller: object, now_local: datetime | None) -> int | None:
    if now_local is not None:
        hour_attr = getattr(now_local, "hour", None)
        if isinstance(hour_attr, int) and not isinstance(hour_attr, bool):
            return hour_attr % 24
    if controller is None:
        return None
    for fn_name in ("wall_now", "local_now"):
        fn = getattr(controller, fn_name, None)
        if not callable(fn):
            continue
        try:
            wall = fn()
        except Exception:
            continue
        hour_attr = getattr(wall, "hour", None)
        if isinstance(hour_attr, int) and not isinstance(hour_attr, bool):
            return hour_attr % 24
    return None


def _is_hour_in_quiet_window(hour: int, quiet_hours: object) -> bool:
    if not isinstance(quiet_hours, (list, tuple)) or len(quiet_hours) != 2:
        return False
    start, end = quiet_hours[0], quiet_hours[1]
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
    ):
        return False
    if not (0 <= start < 24 and 0 <= end < 24) or start == end:
        return False
    h = int(hour) % 24
    return (start <= h < end) if start < end else (h >= start or h < end)


def _resolve_quiet_hour(
    controller: object,
    settings: dict[str, Any],
    now_local: datetime | None,
) -> bool:
    hour = _resolve_local_hour(controller, now_local)
    if hour is None:
        return False
    engine = getattr(controller, "engine", None) if controller is not None else None
    is_quiet_fn = getattr(engine, "is_quiet_hour", None) if engine is not None else None
    if callable(is_quiet_fn):
        try:
            res = is_quiet_fn(hour)
            if isinstance(res, bool):
                return res
        except Exception as exc:
            log_exception_throttled(
                "dnd_policy",
                "is_quiet_hour",
                exc,
                context="防打扰引擎 is_quiet_hour 回调失败，回退静默时段窗口",
                interval=60.0,
            )
    return _is_hour_in_quiet_window(hour, settings.get("quiet_hours"))


def _resolve_temp_dnd(controller: object, now_mono: float | None) -> tuple[bool, float]:
    if controller is None:
        return False, 0.0
    until_raw = getattr(controller, "temp_dnd_until", None)
    if isinstance(until_raw, (int, float)) and not isinstance(until_raw, bool) and math.isfinite(until_raw) and until_raw > 0.0:
        rem = temp_dnd_remaining_seconds(until_raw, now_mono)
        return rem > 0.0, rem
    # 仅在未设置有效截止时间戳时，兼容简化测试 stub 直接置位 temp_dnd_active=True
    if _safe_bool_attr(controller, "temp_dnd_active", False):
        return True, 0.0
    return False, 0.0


def build_dnd_snapshot(
    controller: object,
    *,
    now_mono: float | None = None,
    now_local: datetime | None = None,
) -> DndSnapshot:
    """从控制器及其设置构建统一只读 DND 快照；对简化测试 stub 与 Mock 100% 兼容。"""
    if controller is None:
        return DndSnapshot()

    settings = _safe_settings_dict(controller)
    closing = _safe_bool_attr(controller, "closing", False)
    active_mode = _safe_str_attr(controller, "active_mode", "normal") or "normal"
    paused = _safe_bool_attr(controller, "paused", False)
    manual_hidden = _safe_bool_attr(controller, "manual_hidden", False)
    fullscreen_suppressed = _safe_bool_attr(controller, "fullscreen_suppressed", False)
    locked_suppressed = _safe_bool_attr(controller, "locked_suppressed", False)
    speech_suppressed = _safe_bool_attr(controller, "speech_suppressed", False)
    meeting_dnd_active = _safe_bool_attr(controller, "meeting_dnd_active", False)
    temp_dnd_active, temp_rem = _resolve_temp_dnd(controller, now_mono)

    other_monitor_fullscreen = _safe_bool_attr(controller, "other_monitor_fullscreen", False)
    system_quiet_active = _safe_bool_attr(controller, "system_quiet_active", False)
    other_quiet_pref = _safe_setting_bool(settings, "fullscreen_other_monitor_quiet", True)
    explicit_other_quiet = _safe_bool_attr(controller, "other_monitor_quiet_active", False)
    other_monitor_quiet_active = bool(
        explicit_other_quiet or (other_quiet_pref and (other_monitor_fullscreen or system_quiet_active))
    )

    quiet_hour = _resolve_quiet_hour(controller, settings, now_local)
    focus_agenda_silent = _safe_setting_bool(settings, "focus_agenda_silent", True)
    pomodoro = getattr(controller, "pomodoro", None)
    focus_phase = _safe_str_attr(pomodoro, "phase", "") if pomodoro is not None else ""

    return DndSnapshot(
        closing=closing,
        active_mode=active_mode,
        paused=paused,
        manual_hidden=manual_hidden,
        speech_suppressed=speech_suppressed,
        fullscreen_suppressed=fullscreen_suppressed,
        locked_suppressed=locked_suppressed,
        meeting_dnd_active=meeting_dnd_active,
        temp_dnd_active=temp_dnd_active,
        temp_dnd_remaining_sec=temp_rem,
        other_monitor_fullscreen=other_monitor_fullscreen,
        system_quiet_active=system_quiet_active,
        other_monitor_quiet_active=other_monitor_quiet_active,
        quiet_hour=quiet_hour,
        focus_agenda_silent=focus_agenda_silent,
        focus_phase=focus_phase,
    )


def _core_dnd_suppressed(snap: DndSnapshot) -> bool:
    return bool(
        snap.closing
        or snap.paused
        or snap.manual_hidden
        or snap.speech_suppressed
        or snap.meeting_dnd_active
        or snap.temp_dnd_active
        or snap.other_monitor_quiet_active
    )


def is_bubble_suppressed(snap: DndSnapshot) -> bool:
    """桌面气泡与非必要浮层提醒门控。"""
    return _core_dnd_suppressed(snap)


def is_focus_notice_suppressed(snap: DndSnapshot) -> bool:
    """用户主动开启的番茄钟倒计时结束通知门控（允许 paused 下仍发托盘通知，但会议/临时免打扰/全屏/隐藏时抑制）。"""
    return bool(
        snap.closing
        or snap.manual_hidden
        or snap.speech_suppressed
        or snap.meeting_dnd_active
        or snap.temp_dnd_active
        or snap.other_monitor_quiet_active
    )


def is_audio_suppressed(snap: DndSnapshot) -> bool:
    """一切主动语音、微音效与清唱门控。"""
    return _core_dnd_suppressed(snap)


def is_autonomy_suppressed(snap: DndSnapshot) -> bool:
    """自主动作、边缘停靠（坐任务栏/荡秋千/探头）、抱 Fufu 与花瓣风车门控（含深夜静默）。"""
    return bool(_core_dnd_suppressed(snap) or snap.quiet_hour)


def is_sensor_suppressed(snap: DndSnapshot) -> bool:
    """系统体感提醒（低电量与 CPU 高负载摇扇）门控（含深夜静默）。"""
    return bool(_core_dnd_suppressed(snap) or snap.quiet_hour)


def is_agenda_suppressed(snap: DndSnapshot) -> bool:
    """定时日程弹窗挂起门控（会议/定时免打扰/全屏/异屏静默/隐藏/暂停挂起，普通深夜不强拦）。"""
    return _core_dnd_suppressed(snap)


def is_agenda_silent_only(snap: DndSnapshot) -> bool:
    """番茄钟专注期且开启 focus_agenda_silent 时，定时日程仅显示轻提醒、绝不响铃或播报语音。"""
    if snap.closing or not snap.focus_agenda_silent:
        return False
    if snap.active_mode != "focus":
        return False
    return snap.focus_phase not in _QUIET_REST_PHASES


__all__ = (
    "TEMP_DND_PRESET_MINUTES",
    "DndSnapshot",
    "build_dnd_snapshot",
    "format_temp_dnd_label",
    "is_agenda_silent_only",
    "is_agenda_suppressed",
    "is_audio_suppressed",
    "is_autonomy_suppressed",
    "is_bubble_suppressed",
    "is_focus_notice_suppressed",
    "is_sensor_suppressed",
    "temp_dnd_remaining_seconds",
)

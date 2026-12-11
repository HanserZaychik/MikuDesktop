"""Decide the desktop pet's mode from local civil time and persisted sleep ownership."""
from dataclasses import dataclass
from datetime import date, datetime

from skin_manifest import resolve_skin_for_hour


@dataclass(frozen=True)
class SleepDecision:
    mode: str
    sleep_date: str | None
    transition: str | None = None
    override_date: str | None = None


def in_sleep_hours(now: datetime) -> bool:
    """The caller supplies the current local wall clock, including after resume."""
    return now.hour < 8


def in_pajama_hours(now: datetime) -> bool:
    """按皮肤清单时段判定当前时刻是否处于居家睡衣自动换装时段（默认 20:00–24:00）。"""
    return resolve_skin_for_hour(now.hour, "auto") == "pajama"


def resolve_scheduled_skin(now: datetime, skin_pref: object) -> str:
    """根据装扮偏好与本地时刻解析实际穿着皮肤（由 skin_manifest 清单驱动）。

    - 'auto': 按清单时段规则自动换装（默认 20:00–24:00 居家睡衣，11–2 月白天明制冬装，其余时段花间汉服）。
    - 手动指定皮肤或别名（如 'pajama' / 'winter_hanfu' / 'kimono' / 'hanfu'）：尊重用户指定装扮。
    """
    return resolve_skin_for_hour(now.hour, skin_pref)


def _has_sleep_date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def reconcile_sleep(now: datetime, active_mode: str, sleep_date: object, *, override_date: object = None) -> SleepDecision:
    """Return the stable mode and the one-time animation for this change.

    Persist mode and sleep_date together, even when the pet is hidden. A
    manually sleeping pet joins the overnight schedule without getting up
    again for the bedtime gesture. An explicit wake is honoured until the
    current sleep window ends. Daytime naps have no schedule owner.
    """
    if in_sleep_hours(now):
        today = now.date().isoformat()
        if active_mode != "sleep" and override_date == today:
            return SleepDecision(active_mode, None, override_date=today)
        transition = "bedtime" if active_mode != "sleep" else None
        return SleepDecision("sleep", today, transition)
    if active_mode == "sleep" and _has_sleep_date(sleep_date):
        return SleepDecision("normal", None, "wake")
    return SleepDecision(active_mode, None)

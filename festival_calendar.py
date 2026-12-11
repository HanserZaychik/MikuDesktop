"""Festivals observed throughout the user's local civil day."""
from datetime import date, datetime
from functools import lru_cache
import json


FESTIVAL_NAMES = {
    "new_year": "春节",
    "lantern_festival": "元宵节",
    "mid_autumn": "中秋节",
    "dragon_boat": "端午节",
    "halloween": "万圣节",
    "christmas": "圣诞节",
}
_FIXED_DATES = {(10, 31): "halloween", (12, 25): "christmas"}


@lru_cache(maxsize=1)
def _lunar_festivals():
    from app_paths import app_root
    path = app_root() / "assets" / "lunar-festivals.json"
    return json.loads(path.read_text(encoding="utf-8"))


def festival_on(wall: date | datetime) -> str:
    """Return the active festival key, or an empty string on an ordinary day."""
    day = wall.date() if isinstance(wall, datetime) else wall
    return _FIXED_DATES.get((day.month, day.day)) or _lunar_festivals().get(day.isoformat(), "")


def special_day_on(wall: date | datetime, *, assets_dir=None) -> str:
    """Return the active special-day key (e.g. 'miku_birthday'), or '' if none/not ready."""
    from miku_core.special_days import special_day_for_date

    spec = special_day_for_date(wall, assets_dir=assets_dir)
    return spec.key if spec is not None else ""

"""Offline solar-term instants converted to the user's local civil calendar."""
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json


# January's first crossing is 285° (小寒). Four established keys are also
# used by saved previews, the winter parasol, and seated spring blossoms.
TERM_NAMES = {
    "xiaohan": "小寒", "dahan": "大寒", "lichun": "立春", "yushui": "雨水",
    "jingzhe": "惊蛰", "petals": "春分", "qingming": "清明", "guyu": "谷雨",
    "lixia": "立夏", "xiaoman": "小满", "mangzhong": "芒种", "summer": "夏至",
    "xiaoshu": "小暑", "dashu": "大暑", "liqiu": "立秋", "chushu": "处暑",
    "bailu": "白露", "autumn": "秋分", "hanlu": "寒露", "shuangjiang": "霜降",
    "lidong": "立冬", "xiaoxue": "小雪", "daxue": "大雪", "winter": "冬至",
}

# The HKO civil almanac places these two near-midnight terms on the adjacent
# date. Keep the published UTC+8 observance and the astronomical instant for
# every other timezone; future UTC predictions can differ by a few minutes.
_HKO_DATES = {(1979,"dahan"): date(1979,1,21), (2084,"petals"): date(2084,3,19)}
_UTC_EIGHT = timedelta(hours=8)


@lru_cache(maxsize=1)
def _calendar():
    from app_paths import app_root
    path = app_root() / "assets" / "solar-terms-utc.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=6)
def _year(year):
    values = _calendar().get(str(year))
    if values is None:
        return ()
    return tuple((key, datetime.fromisoformat(f"{year}-{stamp}").replace(tzinfo=timezone.utc))
                 for key, stamp in zip(TERM_NAMES, values, strict=True))


def seasonal_effect(wall, within_days=0):
    """优先匹配当天节气；若指定 within_days > 0，仅向前查找过去 within_days 天内最近已交节的节气，绝不预告未来节气。"""
    if not _year(wall.year):
        return ""
    closest = None
    day = wall.date()
    for year in (wall.year-1, wall.year, wall.year+1):
        for key, instant in _year(year):
            # None intentionally asks Windows for the local offset on the event date.
            local = instant.astimezone(wall.tzinfo)
            observed = local.date()
            if local.utcoffset() == _UTC_EIGHT:
                observed = _HKO_DATES.get((year, key), observed)
            delta = (observed-day).days
            if delta == 0:
                return key
            if -within_days <= delta < 0:
                age = -delta
                if closest is None or age < closest[0]:
                    closest = (age, key)
    return closest[1] if closest else ""

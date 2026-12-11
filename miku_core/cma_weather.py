# -*- coding: utf-8 -*-
"""中国气象局国家地面气象观测站实时天气适配（纯标准库，零 PySide6，零 API Key）。

数据源：中国气象局官网官方实况接口（https://weather.cma.cn/api/weather/view?stationid=<id>），
每 10 分钟更新一次地面实测降水（雨量筒）、气温、风速与当日天气现象。
结合地面实测降水量（now.precipitation）与当日天气现象交叉判定，彻底消除全球数值预报模型
在阴天/盆地高湿环境下误报“毛毛雨”（如 0.03mm 数值噪声）的问题。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import time
from typing import Any

_STATIONS_CACHE: tuple[tuple[str, float, float], ...] | None = None

# 中国气象局官方天气现象码（GB/T 22164）
_CMA_RAIN_CODES = frozenset((3, 7, 8, 9, 10, 11, 12, 19, 21, 22, 23, 24, 25))
_CMA_THUNDER_CODES = frozenset((4,))
_CMA_HAIL_CODES = frozenset((5,))
_CMA_SNOW_CODES = frozenset((6, 13, 14, 15, 16, 17, 26, 27, 28))
_CMA_FOG_CODES = frozenset((18, 20, 29, 30, 31, 32, 49, 53, 54, 55, 56, 57, 58))


def _load_stations() -> tuple[tuple[str, float, float], ...]:
    global _STATIONS_CACHE
    if _STATIONS_CACHE is None:
        from miku_core.cma_stations_data import CMA_STATIONS_RAW

        parsed: list[tuple[str, float, float]] = []
        for entry in CMA_STATIONS_RAW.split("|"):
            if not entry:
                continue
            parts = entry.split(",")
            if len(parts) != 3:
                continue
            parsed.append((parts[0], float(parts[1]), float(parts[2])))
        _STATIONS_CACHE = tuple(parsed)
    return _STATIONS_CACHE


def find_nearest_cma_station(
    lat: float,
    lon: float,
    *,
    max_distance_km: float = 80.0,
) -> tuple[str, float] | None:
    """根据 WGS-84 经纬度查找最近的中国气象局地面观测站；海外或超出距离阈值返回 None。"""
    try:
        qlat = float(lat)
        qlon = float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(qlat) and math.isfinite(qlon)):
        return None
    # 中国及周边海域快速包围盒过滤（海外坐标 0 迭代立即返回 None）
    if not (2.0 <= qlat <= 56.0 and 72.0 <= qlon <= 137.0):
        return None
    cos_lat = math.cos(math.radians(qlat))
    best_id = ""
    best_d2 = float("inf")
    for sid, slat, slon in _load_stations():
        dy = (slat - qlat) * 111.0
        dx = (slon - qlon) * 111.0 * cos_lat
        d2 = dx * dx + dy * dy
        if d2 < best_d2:
            best_d2 = d2
            best_id = sid
    if not best_id:
        return None
    dist_km = math.sqrt(best_d2)
    if dist_km > float(max_distance_km):
        return None
    return best_id, round(dist_km, 2)


def _clean_metric(val) -> float | None:
    if isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    # 中国气象局缺测哨兵值通常为 9999 / 999999
    if not math.isfinite(num) or abs(num) >= 9000.0:
        return None
    return num


def _parse_cma_timestamp(raw_update: str, tz_offset_hours: float = 8.0) -> int | None:
    text = str(raw_update or "").strip()
    if not text:
        return None
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            naive = datetime.strptime(text, fmt)
            tz = timezone(timedelta(hours=float(tz_offset_hours)))
            return int(naive.replace(tzinfo=tz).timestamp())
        except ValueError:
            continue
    return None


def _parse_int_code(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def map_cma_to_wmo_code(
    *,
    cma_code: int | None,
    cma_text: str = "",
    precipitation: float | None = None,
    temperature: float | None = None,
) -> int:
    """将中国气象局实测降水量 + 当日天气现象码综合映射为标准 WMO 天气码。

    核心防误报规则：
    - 仅当国家站雨量筒实测降水量 precipitation > 0.0 mm 时，才输出雨/雪/毛毛雨/雷雨等降水码；
    - 当实测降水量 == 0.0 mm 时，即使当日预报文字写着“小雨/阵雨”，也严格降级为“阴天 (WMO 3)”，
      杜绝在室外干爽无雨时误报毛毛雨或无故撑伞。
    """
    text = str(cma_text or "").strip()
    is_hail_hint = (cma_code in _CMA_HAIL_CODES) or ("冰雹" in text)
    is_thunder_hint = (cma_code in _CMA_THUNDER_CODES) or ("雷" in text)
    is_snow_hint = (cma_code in _CMA_SNOW_CODES) or ("雪" in text)

    # 1) 地面实测正在降水（precipitation > 0）
    if precipitation is not None and precipitation > 0.0:
        if is_hail_hint:
            return 96
        if is_thunder_hint:
            return 95
        if is_snow_hint or (temperature is not None and temperature <= 0.5):
            return 73 if precipitation >= 1.0 else 71
        if precipitation >= 4.0:
            return 65  # 大雨 / downpour
        if precipitation >= 0.4:
            return 61  # 下雨 / rain
        return 51      # 毛毛雨 / drizzle（实测 0 < p < 0.4mm）

    # 2) 地面实测无降水（precipitation == 0.0 或缺测时保守不报降水）
    if cma_code == 0 or text == "晴":
        return 0
    if cma_code == 1 or "多云" in text:
        return 2
    if cma_code == 2 or text == "阴":
        return 3
    if cma_code in _CMA_FOG_CODES or any(k in text for k in ("雾", "霾", "沙", "尘")):
        return 45
    if (
        cma_code in _CMA_RAIN_CODES
        or cma_code in _CMA_THUNDER_CODES
        or cma_code in _CMA_HAIL_CODES
        or cma_code in _CMA_SNOW_CODES
        or any(k in text for k in ("雨", "雪", "雷", "雹"))
    ):
        # 预报含雨雪但实时站测得降水量 0.0mm -> 严格按阴天处理
        return 3
    return 2


def parse_cma_weather_view(
    payload: dict,
    *,
    now_ts: float | None = None,
    max_age: int = 90 * 60,
) -> dict | None:
    """解析 weather.cma.cn/api/weather/view JSON 响应，返回统一天气观测字典；无效或过期返回 None。"""
    if not isinstance(payload, dict) or int(payload.get("code", -1)) != 0:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    now_obj = data.get("now")
    if not isinstance(now_obj, dict):
        return None
    raw_loc = data.get("location")
    loc: dict[str, Any] = raw_loc if isinstance(raw_loc, dict) else {}
    tz_hours = _clean_metric(loc.get("timezone"))
    if tz_hours is None:
        tz_hours = 8.0

    observed = _parse_cma_timestamp(data.get("lastUpdate", ""), tz_offset_hours=tz_hours)
    ref_now = time.time() if now_ts is None else float(now_ts)
    if observed is None or not (-600 <= ref_now - observed <= max_age):
        return None

    temperature = _clean_metric(now_obj.get("temperature"))
    wind_speed = _clean_metric(now_obj.get("windSpeed"))
    if wind_speed is not None and wind_speed < 0.0:
        wind_speed = None
    precipitation = _clean_metric(now_obj.get("precipitation"))
    if precipitation is not None and precipitation < 0.0:
        precipitation = None
    humidity = _clean_metric(now_obj.get("humidity"))

    obs_local = datetime.fromtimestamp(observed, tz=timezone(timedelta(hours=tz_hours)))
    is_day = 1 if 6 <= obs_local.hour < 19 else 0

    raw_daily = data.get("daily")
    daily: list[Any] = raw_daily if isinstance(raw_daily, list) else []
    today_row = daily[0] if daily and isinstance(daily[0], dict) else {}
    obs_date_str = obs_local.strftime("%Y/%m/%d")
    for row in daily:
        if isinstance(row, dict) and str(row.get("date") or "").strip() == obs_date_str:
            today_row = row
            break

    if is_day == 1:
        cma_code = _parse_int_code(today_row.get("dayCode"))
        cma_text = str(today_row.get("dayText") or "").strip()
    else:
        cma_code = _parse_int_code(today_row.get("nightCode"))
        cma_text = str(today_row.get("nightText") or "").strip()

    wmo_code = map_cma_to_wmo_code(
        cma_code=cma_code,
        cma_text=cma_text,
        precipitation=precipitation,
        temperature=temperature,
    )
    return {
        "source": "cma",
        "station_id": str(loc.get("id") or "").strip(),
        "station_name": str(loc.get("name") or "").strip(),
        "code": wmo_code,
        "observed": observed,
        "temperature_2m": temperature,
        "is_day": is_day,
        "wind_speed_10m": wind_speed,
        "precipitation": precipitation,
        "humidity": humidity,
    }

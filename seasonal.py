"""Local solar terms and opt-in real-time weather (CMA official station + Open-Meteo fallback)."""
from datetime import datetime
import json
import math
import random
import re
import time

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, QUrlQuery, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from cn_cities_geo import lookup_city
from miku_core.cma_weather import find_nearest_cma_station, parse_cma_weather_view
from solar_terms import TERM_NAMES, seasonal_effect


UMBRELLA_OPEN_SECONDS = 1.06
UMBRELLA_CLOSE_SECONDS = .93


def umbrella_progress(current, opening, seconds):
    # Both directions share the drawing sequence, so a weather change can
    # reverse a partly raised umbrella from the currently visible pose.
    seconds = max(0., seconds)
    if opening:
        return min(1., current + seconds/UMBRELLA_OPEN_SECONDS)
    return max(0., current - seconds/UMBRELLA_CLOSE_SECONDS)


SHELTER_WEATHER = frozenset(("drizzle", "rain", "downpour", "thunder", "hail", "snow", "winter"))
HOT_SUN_CELSIUS = 35.
WIND_METRES_PER_SECOND = 10.
SEASON_BREEZES = ("breeze_winter", "breeze_spring", "breeze_summer", "breeze_autumn")
BREEZE_SECONDS = 12.
# Open-Meteo WMO interpretation codes (https://open-meteo.com/en/docs).
_WEATHER_BY_CODE = {
    code: effect
    for effect, codes in (
        ("cloudy", (2, 3)), ("fog", (45, 48)),
        ("drizzle", (51, 53, 55, 56, 57)), ("rain", (61, 63, 66, 80, 81)),
        ("downpour", (65, 67, 82)), ("snow", (71, 73, 75, 77, 85, 86)),
        ("thunder", (95, 97)), ("hail", (96, 99)),
    )
    for code in codes
}


def _measurement(value):
    if type(value) in (int, float) and math.isfinite(value):
        return value
    return None


def weather_effect(code, temperature=None, is_day=None, wind_speed=None):
    if code in (0, 1):
        degrees = _measurement(temperature)
        return "heat" if is_day == 1 and degrees is not None and degrees >= HOT_SUN_CELSIUS else ""
    if code in (2, 3):
        speed = _measurement(wind_speed)
        if speed is not None and speed >= WIND_METRES_PER_SECOND:
            return "wind"
    return _WEATHER_BY_CODE.get(code, "")


def coordinates(lat, lon, *, precision=2):
    lat, lon = float(lat), float(lon)
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("经纬度超出范围")
    return round(lat, precision), round(lon, precision)


_DISTRICT_SUFFIX = re.compile(r"(?:区|县|旗|镇|乡|街道|新区|开发区)$")


def _format_nominatim_place(row):
    """将 Nominatim 地理编码结果整理为简明、去重的中文地名。"""
    address = row.get("address") if isinstance(row.get("address"), dict) else {}
    parts = []
    primary = row.get("name")
    if isinstance(primary, str) and primary.strip():
        parts.append(primary.strip())
    for key in ("suburb", "city_district", "district", "county", "town", "city", "state_district", "municipality", "state", "province"):
        val = address.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    if not parts and isinstance(row.get("display_name"), str):
        parts = [seg.strip() for seg in row["display_name"].split(",")[:3] if seg.strip()]
    unique = list(dict.fromkeys(parts))
    return " · ".join(unique[:3])[:120]


def _pick_open_meteo_row(place, rows):
    """从 Open-Meteo 候选中挑出最佳匹配；若是细分中国区县且未精确命中则返回 None 交由高精度源兜底。"""
    if not rows:
        return None
    normalized = place.strip()
    if _DISTRICT_SUFFIX.search(normalized):
        # 例如「溧水区」「南京市溧水区」：仅当 Open-Meteo 确实命中对应区县名时采纳，
        # 否则回退到区县级覆盖更全的 Nominatim。
        tail = re.split(r"[\s,，·]+|(?<=[省市州盟])", normalized)[-1]
        for row in rows:
            name = str(row.get("name") or "")
            if tail and (name == tail or name == normalized):
                return row
        return None
    return rows[0]


def location_input(text):
    text = text.strip().replace("，", ",")
    if not text or len(text) > 100:
        raise ValueError("请填写城市名，或“纬度, 经度”。")
    if not re.search(r"[^\s.,+\-\d]", text):
        pair = re.split(r"\s*,\s*|\s+", text)
        if len(pair) != 2:
            raise ValueError("请按“纬度, 经度”填写，例如 35.01, 135.77。")
        return coordinates(*pair)
    return None


class SeasonalAmbience(QObject):
    status_changed = Signal(str)
    MAX_AGE = 90 * 60
    REFRESH = 15 * 60
    # 随机节气/微风氛围的触发间隔拉长至 30 分钟以上，保持克制不频繁打扰。
    TERM_VISIT_INTERVAL = (30 * 60., 45 * 60.)
    BREEZE_VISIT_INTERVAL = (35 * 60., 60 * 60.)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.manager = None
        self.reply = None
        self._pending_provider = "open_meteo"
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.CoarseTimer)
        self.timer.timeout.connect(self.refresh)
        self.request_limit = QTimer(self)
        self.request_limit.setSingleShot(True)
        self.request_limit.timeout.connect(self._abort_timed_out)
        self.place = ""
        self.point = None
        self.resolved = ""
        self.source = ""
        self.station_id = ""
        self.observed = 0
        self.code = -1
        self.temperature = None
        self.is_day = None
        self.wind_speed = None
        self.status = "实时天气已关闭。"
        self.season = ""
        self.nearby_term = ""
        self.breeze = ""
        self._next_visit = None
        self._visit_start = 0.
        self._visit_end = 0.
        self._visit_kind = ""
        self.day = None
        self.umbrella = 0.

    def update_calendar(self, wall):
        key = (wall.date(), wall.astimezone().utcoffset(), wall.utcoffset())
        if key != self.day:
            self.season = seasonal_effect(wall)
            self.nearby_term = seasonal_effect(wall, within_days=7)
            self.breeze = SEASON_BREEZES[(wall.month % 12)//3]
            self._next_visit = None
            self._visit_end = 0.
            self._visit_kind = ""
            self.day = key

    @property
    def today_term(self):
        return self.season if self.store.settings["seasonal"] else ""

    def display_term(self, *, active_effect=None, now=None):
        """返回此刻应配合展示的节气题字键名：节气当天常驻，其余日期仅在短时节气动画期间同屏亮起。"""
        if not self.store.settings["seasonal"]:
            return ""
        if self.season:
            return self.season
        if active_effect is not None:
            return active_effect if active_effect in TERM_NAMES else ""
        actual = self.current_weather()
        if actual not in ("", "clear", "mostly_clear", "cloudy"):
            return ""
        stamp = time.monotonic() if now is None else now
        if self._visit_kind in TERM_NAMES and stamp < self._visit_end:
            return self._visit_kind
        return ""

    def current_weather(self):
        if not self.place or not -600 <= time.time() - self.observed <= self.MAX_AGE:
            return ""
        return (weather_effect(self.code, self.temperature, self.is_day, self.wind_speed)
                or {0: "clear", 1: "mostly_clear"}.get(self.code, ""))

    def _seasonal_visit(self, now):
        if self._next_visit is None:
            interval = self.TERM_VISIT_INTERVAL if self.nearby_term else self.BREEZE_VISIT_INTERVAL
            self._next_visit = now + random.uniform(*interval)
        elif now >= self._next_visit:
            # 仅向前查找过去 7 天内已交节的节气，保留一部分机会给安静的四季微风。
            choose_term = bool(self.nearby_term) and random.random() < .75
            self._visit_kind = self.nearby_term if choose_term else self.breeze
            self._visit_start = now
            self._visit_end = now + (24. if choose_term else BREEZE_SECONDS)
            interval = self.TERM_VISIT_INTERVAL if self.nearby_term else self.BREEZE_VISIT_INTERVAL
            self._next_visit = self._visit_end + random.uniform(*interval)
        return self._visit_kind if now < self._visit_end else ""

    def scene_phase(self, kind, fallback):
        if kind in SEASON_BREEZES and kind == self.breeze and self._visit_end:
            return max(0., time.monotonic() - self._visit_start)
        return fallback

    def effect(self):
        actual = self.current_weather()
        if actual in ("clear", "mostly_clear"):
            actual = ""
        if not self.store.settings["seasonal"]:
            self._next_visit, self._visit_end, self._visit_kind = None, 0., ""
            return actual
        if actual not in ("", "cloudy"):
            self._next_visit, self._visit_end, self._visit_kind = None, 0., ""
            return "winter" if actual == "snow" and self.season == "winter" else actual
        if self.season:
            return self.season
        return self._seasonal_visit(time.monotonic()) or actual

    def umbrella_pose(self, condition, dt, hands_free):
        self.umbrella = (umbrella_progress(self.umbrella, condition in SHELTER_WEATHER, dt)
                         if hands_free else 0.)
        return self.umbrella

    def _status(self, message):
        self.status = message
        self.status_changed.emit(message)

    def close(self):
        self.timer.stop()
        self.request_limit.stop()
        reply, self.reply = self.reply, None
        if reply is not None:
            reply.abort()

    def configure(self):
        settings = self.store.settings
        place = settings["weather_place"].strip() if settings["local_weather"] else ""
        if place == self.place:
            if not place:
                self._status("请填写天气地点。" if settings["local_weather"] else "实时天气已关闭。")
            return
        self.close()
        self.place, self.point, self.resolved = place, None, ""
        self.source, self.station_id = "", ""
        self.code, self.observed = -1, 0
        self.temperature = self.is_day = self.wind_speed = None
        if not place:
            self._status("请填写天气地点。" if settings["local_weather"] else "实时天气已关闭。")
            return
        try:
            self.point = location_input(place)
        except ValueError as exc:
            self._status(str(exc))
            return
        if self.point is None:
            local_hit = lookup_city(place)
            if local_hit is not None:
                lat, lon, canonical = local_hit
                self.point = coordinates(lat, lon, precision=4)
                self.resolved = canonical
        try:
            cache = json.loads((self.store.root / "weather-cache.json").read_text("utf-8"))
            if cache["place"] == place:
                self.point = coordinates(*cache["point"], precision=4)
                self.resolved = str(cache["resolved"])[:120]
                self.source = str(cache.get("source") or "")
                self.station_id = str(cache.get("station_id") or "")
                self.code, self.observed = int(cache["code"]), int(cache["observed"])
                self.temperature = _measurement(cache.get("temperature_2m"))
                self.is_day = cache.get("is_day")
                self.wind_speed = _measurement(cache.get("wind_speed_10m"))
                remaining = self.observed + self.REFRESH - time.time()
                # Older installations cached only a WMO code. Keep that sky
                # available while fetching measurements needed for heat or wind.
                legacy_clear = self.code in (0, 1) and (
                    "temperature_2m" not in cache or "is_day" not in cache)
                legacy_clouds = self.code in (2, 3) and "wind_speed_10m" not in cache
                # 中国区县若仍为旧版 Open-Meteo 缓存，自动刷新切换至中国气象局地面站实时观测
                legacy_cn_source = (
                    self.source != "cma"
                    and find_nearest_cma_station(self.point[0], self.point[1]) is not None
                )
                if (
                    0 < remaining <= self.REFRESH
                    and not (legacy_clear or legacy_clouds or legacy_cn_source)
                ):
                    self._report()
                    self.timer.start(math.ceil(remaining * 1000))
                    return
        except (OSError, TypeError, ValueError, KeyError, OverflowError):
            pass
        self.refresh()

    def _abort_timed_out(self):
        if self.reply is not None:
            self.reply.abort()

    def refresh(self, *, fallback_geocode=False, force_open_meteo=False):
        if not self.place or self.reply is not None:
            return
        search = self.point is None
        provider = "open_meteo"
        if search and fallback_geocode:
            url = QUrl("https://nominatim.openstreetmap.org/search")
            params = {"q": self.place, "format": "jsonv2", "addressdetails": "1",
                      "accept-language": "zh-CN", "limit": "5"}
        elif search:
            url = QUrl("https://geocoding-api.open-meteo.com/v1/search")
            params = {"name": self.place, "count": "10", "language": "zh"}
        else:
            cma_hit = None if force_open_meteo else find_nearest_cma_station(self.point[0], self.point[1])
            if cma_hit is not None:
                provider = "cma"
                url = QUrl("https://weather.cma.cn/api/weather/view")
                params = {"stationid": cma_hit[0]}
            else:
                url = QUrl("https://api.open-meteo.com/v1/forecast")
                params = {"latitude": str(self.point[0]), "longitude": str(self.point[1]),
                          "current": "weather_code,temperature_2m,is_day,wind_speed_10m",
                          "temperature_unit": "celsius", "wind_speed_unit": "ms",
                          "timeformat": "unixtime", "forecast_days": "1"}
        query = QUrlQuery()
        for key, value in params.items():
            query.addQueryItem(key, value)
        url.setQuery(query)
        if self.manager is None:
            self.manager = QNetworkAccessManager(self)
        request = QNetworkRequest(url)
        if (search and fallback_geocode) or provider == "cma":
            request.setRawHeader(b"User-Agent", b"MikuDesktop/1.0 (local desktop weather lookup)")
        request.setTransferTimeout(8000)
        reply = self.manager.get(request)
        self.reply = reply
        self._pending_provider = provider
        self.request_limit.start(10000)
        reply.finished.connect(lambda: self._received(reply, search, fallback_geocode, provider))
        self._status("正在精细定位区县…" if (search and fallback_geocode) else "正在查询城市…" if search else "正在更新实时天气…")

    def _received(self, reply, search, fallback_geocode=False, provider=None):
        reply.deleteLater()
        if reply is not self.reply:
            return
        self.reply = None
        active_provider = self._pending_provider if provider is None else provider
        self._pending_provider = "open_meteo"
        self.request_limit.stop()
        try:
            if reply.error() != QNetworkReply.NoError or reply.bytesAvailable() > 262144:
                raise ValueError("天气服务暂时无法连接，十五分钟后重试。")
            payload = json.loads(bytes(reply.readAll()))
            if search and fallback_geocode:
                rows = payload if isinstance(payload, list) else []
                if not rows:
                    self._status("未找到该地点。请补充省市名称（如“南京市溧水区”），或填写经纬度。")
                    return
                row = rows[0]
                self.point = coordinates(row["lat"], row["lon"], precision=4)
                self.resolved = _format_nominatim_place(row) or self.place
                self.refresh()
                return
            if search:
                rows = payload.get("results", []) if isinstance(payload, dict) else []
                row = _pick_open_meteo_row(self.place, rows)
                if row is None:
                    # Open-Meteo 的 GeoNames 库缺少许多中国区县名（如溧水区），
                    # 自动切到区县覆盖完整的 Nominatim 兜底定位。
                    self.refresh(fallback_geocode=True)
                    return
                self.point = coordinates(row["latitude"], row["longitude"], precision=4)
                self.resolved = " · ".join(dict.fromkeys(str(row[k]) for k in ("name","admin1","country") if row.get(k)))
                self.refresh()
                return
            if active_provider == "cma":
                parsed_cma = parse_cma_weather_view(payload, max_age=self.MAX_AGE)
                if parsed_cma is None:
                    raise ValueError("中国气象局实况数据暂不可用")
                self.source = "cma"
                self.station_id = parsed_cma.get("station_id", "")
                self.observed = int(parsed_cma["observed"])
                self.code = int(parsed_cma["code"])
                self.temperature = parsed_cma.get("temperature_2m")
                self.is_day = parsed_cma.get("is_day")
                self.wind_speed = parsed_cma.get("wind_speed_10m")
            else:
                sample = payload["current"]
                stamp, code = int(sample["time"]), int(sample["weather_code"])
                if not -600 <= time.time()-stamp <= self.MAX_AGE:
                    raise ValueError("天气观测已过期，十五分钟后重试。")
                units = payload.get("current_units") or {}
                temperature = _measurement(sample.get("temperature_2m")) if units.get("temperature_2m", "°C") == "°C" else None
                speed = _measurement(sample.get("wind_speed_10m")) if units.get("wind_speed_10m", "m/s") == "m/s" else None
                self.source = "open_meteo"
                self.station_id = ""
                self.observed, self.code = stamp, code
                self.temperature, self.is_day = temperature, sample.get("is_day")
                self.wind_speed = speed
            try:
                self.store.write("weather-cache.json", {"place": self.place, "point": self.point,
                                 "resolved": self.resolved, "source": self.source,
                                 "station_id": self.station_id, "code": self.code,
                                 "observed": self.observed, "temperature_2m": self.temperature,
                                 "is_day": self.is_day, "wind_speed_10m": self.wind_speed})
            except OSError:
                pass
            self._report()
            self.timer.start(self.REFRESH * 1000)
        except (TypeError, KeyError, ValueError, IndexError, AttributeError, OverflowError) as exc:
            if not search and active_provider == "cma":
                # 中国气象局接口偶发波动时，无感自动回退至 Open-Meteo
                self.refresh(force_open_meteo=True)
                return
            message = str(exc)
            self._status(message if message.startswith("天气") else "天气数据暂不可用，十五分钟后重试。")
            self.timer.start(15 * 60 * 1000)

    def _report(self):
        labels = {"cloudy": "多云" if self.code == 2 else "阴天", "fog": "有雾", "wind": "大风",
                  "heat": "高温晴天", "drizzle": "毛毛雨", "rain": "阵雨" if self.code in (80, 81) else "下雨",
                  "downpour": "大雨", "thunder": "雷雨", "hail": "雷雨伴冰雹", "snow": "下雪"}
        effect = weather_effect(self.code, self.temperature, self.is_day, self.wind_speed)
        label = labels.get(effect, {0: "晴朗", 1: "晴间少云"}.get(self.code, "未知天气"))
        if self.temperature is not None:
            label += f" {self.temperature:g} °C"
        if effect == "wind":
            label += f" · 风速 {self.wind_speed:g} m/s"
        local_time = datetime.fromtimestamp(self.observed).strftime("%H:%M")
        source_tag = " · 中国气象局实况" if self.source == "cma" else ""
        self._status(f"{self.resolved or self.place} · {label} · {local_time}{source_tag}")

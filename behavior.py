"""Quiet, local-only proactive speech scheduling for the desktop companion.

The caller supplies monotonic time and the OS idle duration.  This module never
reads window titles, captures a screen, or performs network requests.  ``context``
is deliberately conservative: it is safe to pass to the Miku chat adapter.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections import deque
import math
import random
from typing import Any, Mapping, Literal

from miku_core.addressing import DEFAULT_USER_ADDRESS, apply_user_address, current_user_address, normalize_user_address


DEFAULT_SETTINGS = {
    "proactive": True,
    "proactive_return": True,
    "proactive_chat": True,
    "interval_min": 18.0,
    "interval_max": 35.0,
    "quiet_hours": (0, 8),
    "break_after_minutes": 50.0,
}

TOP_SONG_COOLDOWN_SECONDS = 3 * 3600.0
TOP_SONG_MENTION_COOLDOWN_SECONDS = 45 * 60.0
TOP_SONG_CHAT_CHANCE = 0.15


def behavior_settings(settings):
    return {k: settings.get(k, DEFAULT_SETTINGS[k]) for k in DEFAULT_SETTINGS}


@dataclass(frozen=True)
class Event:
    kind: Literal["greet", "return", "chat", "break"]
    context: str
    fallback: str


class TouchMood:
    """Short-lived local reactions, timed by the same monotonic clock as the mouse."""

    def __init__(self):
        self.taps = deque(maxlen=5)
        self.reset()

    def reset(self):
        self.taps.clear()
        self.held_since = None
        self.settle_from = 0.0
        self.settle_at = 0.0

    def recent_pats(self, now):
        while self.taps and now - self.taps[0] > 4.0:
            self.taps.popleft()
        return len(self.taps)

    def pat(self, now):
        self.recent_pats(now)
        self.taps.append(now)
        if len(self.taps) >= 3:
            # The third tap should already read as a reproach at desktop size.
            self._settle(now, min(1.0, .84 + .08 * (len(self.taps) - 3)))

    def begin_drag(self, now):
        self.held_since = now

    def held_pout(self, now):
        if self.held_since is None:
            return 0.0
        u = max(0.0, min(1.0, (now - self.held_since - 3.25) / 3.75))
        return 1 - (1-u)**4

    def end_drag(self, now):
        held = self.held_pout(now)
        if held > 0:
            self._settle(now, held)
        self.held_since = None

    def _settle(self, now, strength):
        self.settle_from = max(self.level(now), strength)
        self.settle_at = now + 1.7

    def level(self, now):
        u = max(0.0, min(1.0, (now - self.settle_at) / 4.8))
        return max(self.held_pout(now), self.settle_from * (1 - u * u * (3 - 2*u)))


class HeadStroke:
    """Recognise a gentle outward and return stroke, in fractions of the pet width."""

    def __init__(self, now):
        self.started = self.last_time = now
        self.last_x = self.turn = 0.
        self.direction = 0
        self.moved = self.complete = False

    def move(self, x, y, now):
        if self.complete:
            return True
        dt = max(.025, now - self.last_time)
        # Pulling out of the crown, moving vertically or flicking releases the
        # gesture to the usual drag, still using the original pointer offset.
        if abs(y) > .052 or abs(x) > .21 or abs(x-self.last_x) > .56 * dt + .012:
            return False
        self.last_x, self.last_time = x, now
        self.moved |= abs(x) >= .025
        if not self.direction and abs(x) >= .052:
            self.direction = 1 if x > 0 else -1
        if self.direction:
            progress = self.direction*x
            self.turn = max(self.turn, progress)
            self.complete = self.turn-progress >= .065 and now-self.started >= .47
        return True


class BehaviorEngine:
    """Call :meth:`tick` about once per second; at most one event is returned.

    Intervals and break duration are in minutes; a break duration of zero
    disables rest reminders.  ``quiet_hours=None`` or equal
    start/end hours disables quiet hours; a range such as ``(23, 8)`` wraps
    midnight.  ``proactive=False`` suppresses all unsolicited speech, including
    return greetings and break suggestions.  Startup greeting belongs to the UI.

    A test may supply ``rng=random.Random(seed)`` and any monotonic time origin.
    Settings changes take effect on the next tick without catch-up messages.
    """

    COOLDOWN_SECONDS = 300.0
    RETURN_IDLE_SECONDS = 180.0
    ABSENT_IDLE_SECONDS = 600.0
    TOP_SONG_COOLDOWN_SECONDS = TOP_SONG_COOLDOWN_SECONDS
    TOP_SONG_MENTION_COOLDOWN_SECONDS = TOP_SONG_MENTION_COOLDOWN_SECONDS
    TOP_SONG_CHAT_CHANCE = TOP_SONG_CHAT_CHANCE

    def __init__(
        self,
        settings: Mapping[str, Any] | None = None,
        rng=None,
        *,
        dynamic_greetings=None,
        address: str | None = None,
        top_song: str = "",
    ):
        self.rng = rng if rng is not None else random.Random()
        self.settings = dict(DEFAULT_SETTINGS)
        self._last_tick: float | None = None
        self._next_chat = math.inf
        self._last_event = -math.inf
        self._active_seconds = 0.0
        self._return_armed = False
        self._suppressed = False
        self._away = False
        self._settings_changed = False
        self._recent_fallbacks: deque[str] = deque(maxlen=10)
        self._recent_angles: deque[str] = deque(maxlen=6)
        self._dynamic_greetings = dynamic_greetings
        self._pending_followup: str = ""
        self._top_song: str = _clean_top_song(top_song)
        self._last_top_song_at = -math.inf
        self._mentioned_songs: dict[str, float] = {}
        self._user_address: str | None = normalize_user_address(address) if address is not None else None
        self.set_settings(settings or {})

    def set_top_song(self, title: str) -> None:
        """设置近期常听曲目名，供主动陪伴语境与离线兜底自然轻提及。"""
        self._top_song = _clean_top_song(title)

    def mark_song_mentioned(self, title: str, now: float) -> None:
        """记录某首曲目刚刚被提及的时间，45 分钟内避免在主动搭话中重复提及。"""
        clean = _clean_top_song(title)
        if not clean or not math.isfinite(now):
            return
        ts = float(now)
        key = clean.casefold()
        self._mentioned_songs[key] = ts
        cutoff = ts - self.TOP_SONG_MENTION_COOLDOWN_SECONDS
        stale = [k for k, v in self._mentioned_songs.items() if k != key and v <= cutoff]
        for k in stale:
            self._mentioned_songs.pop(k, None)

    def _is_song_recently_mentioned(self, title: str, now: float) -> bool:
        clean = _clean_top_song(title)
        if not clean:
            return False
        ts = self._mentioned_songs.get(clean.casefold())
        if ts is None:
            ts = self._mentioned_songs.get(clean)
        if ts is None or not math.isfinite(ts):
            return False
        elapsed = now - ts
        return 0.0 <= elapsed < self.TOP_SONG_MENTION_COOLDOWN_SECONDS

    def set_user_address(self, address: str | None) -> None:
        """设置引擎级用户称呼；传 None 回退至进程级默认称呼。"""
        self._user_address = normalize_user_address(address) if address is not None else None

    def set_dynamic_greetings(self, dynamic_greetings) -> None:
        """热更新周频动态问候池缓存；传 None 或空值即回退纯静态池。"""
        self._dynamic_greetings = dynamic_greetings

    def set_followup_line(self, line: str) -> None:
        """预留单次温和追问槽（如到期约定次日轻声追问），将在下次合适的主动陪伴事件中消费。"""
        self._pending_followup = _clean_followup_line(line)

    def consume_followup_line(self) -> str:
        """取出并清空当前待消费的追问短句。"""
        val = self._pending_followup
        self._pending_followup = ""
        return val

    def set_settings(self, settings: Mapping[str, Any] | None = None, **updates):
        """Update known settings, validating them before changing live state."""
        changes = dict(settings or {})
        changes.update(updates)
        unknown = changes.keys() - DEFAULT_SETTINGS.keys()
        if unknown:
            raise ValueError("Unknown behavior settings: " + ", ".join(sorted(unknown)))
        candidate = dict(self.settings)
        candidate.update(changes)
        for bool_key in ("proactive", "proactive_return", "proactive_chat"):
            candidate[bool_key] = bool(candidate[bool_key])
        for key in ("interval_min", "interval_max", "break_after_minutes"):
            value = float(candidate[key])
            minimum_ok = value >= 0 if key == "break_after_minutes" else value > 0
            if not math.isfinite(value) or not minimum_ok:
                raise ValueError(f"{key} must be a valid finite number of minutes")
            candidate[key] = value
        if candidate["interval_max"] < candidate["interval_min"]:
            candidate["interval_max"] = candidate["interval_min"]
        quiet = candidate["quiet_hours"]
        if quiet is not None:
            if len(quiet) != 2 or any(int(h) != h or not 0 <= h <= 23 for h in quiet):
                raise ValueError("quiet_hours must be None or two hours from 0 through 23")
            candidate["quiet_hours"] = tuple(int(h) for h in quiet)
        if candidate != self.settings:
            self._settings_changed = True
        self.settings = candidate

    def _first_delay(self):
        interval_min = float(self.settings["interval_min"])
        if interval_min < 8.0:
            min_sec = interval_min * 60.0
            low = max(45.0, min_sec * 0.25)
            high = max(90.0, min_sec * 0.45)
            return self.rng.uniform(low, max(low, high))
        return self.rng.uniform(180.0, 300.0)

    def _interval(self):
        return self.rng.uniform(
            self.settings["interval_min"] * 60,
            self.settings["interval_max"] * 60,
        )

    def is_quiet_hour(self, hour: int) -> bool:
        quiet = self.settings["quiet_hours"]
        if quiet is None or quiet[0] == quiet[1]:
            return False
        start, end = quiet
        hour = int(hour) % 24
        return start <= hour < end if start < end else hour >= start or hour < end

    def _emit(self, event: Event, now: float) -> Event:
        self._last_event = now
        self._next_chat = now + self._interval()
        return event

    def tick(
        self,
        now: float,
        idle_seconds: float,
        hour: int,
        paused: bool = False,
        fullscreen: bool = False,
        chatting: bool = False,
        *,
        weather: str = "",
        solar_term: str = "",
        just_finished_focus: bool = False,
        long_absence_days: int = 0,
        dynamic_greetings=None,
        followup_line: str = "",
        address: str | None = None,
        top_song: str = "",
    ) -> Event | None:
        """Return an eligible proactive event without accumulating a backlog.

        ``idle_seconds`` means time since OS keyboard/mouse input, not a claim
        that the user is working.  Invalid sensor readings suppress this tick.
        A long sampling gap (sleep/suspend) restarts the short settling period.
        """
        if not math.isfinite(now) or not math.isfinite(idle_seconds) or idle_seconds < 0:
            return None
        initial = self._last_tick is None
        elapsed = 0.0 if initial else now - self._last_tick
        discontinuity = not initial and (elapsed < 0 or elapsed > 120.0)
        self._last_tick = now
        if initial or discontinuity or self._settings_changed:
            self._next_chat = now + self._first_delay()
            self._active_seconds = 0.0
            self._return_armed = False
            self._away = False
            self._settings_changed = False
            elapsed = 0.0
            if discontinuity:
                self._last_event = now
                if elapsed < 0 and self._last_top_song_at > now:
                    self._last_top_song_at = -math.inf

        hard_suppression = (
            not self.settings["proactive"]
            or paused
            or fullscreen
            or chatting
            or self.is_quiet_hour(hour)
        )
        if hard_suppression:
            self._suppressed = True
            self._return_armed = False
            self._active_seconds = 0.0
            self._away = False
            return None
        if self._suppressed:
            self._suppressed = False
            self._next_chat = now + self._first_delay()
            self._active_seconds = 0.0
            elapsed = 0.0

        if idle_seconds >= self.RETURN_IDLE_SECONDS:
            self._return_armed = True
            self._active_seconds = 0.0
        elif idle_seconds < 60.0:
            self._active_seconds += max(0.0, elapsed)

        if idle_seconds >= self.ABSENT_IDLE_SECONDS:
            self._away = True
            return None
        if self._away:
            self._away = False
            self._next_chat = now + self._first_delay()

        returned = self._return_armed and idle_seconds < 5.0
        if returned:
            # Consume the edge even during cooldown: no delayed "welcome back".
            self._return_armed = False
            self._active_seconds = 0.0
        if now - self._last_event < self.COOLDOWN_SECONDS:
            return None
        active_dyn = self._dynamic_greetings if dynamic_greetings is None else dynamic_greetings
        eff_address = address if address is not None else self._user_address
        explicit_top_song = _clean_top_song(top_song)
        if returned:
            if not self.settings["proactive_return"]:
                return None
            explicit_fu = _clean_followup_line(followup_line)
            use_followup = explicit_fu or self.consume_followup_line()
            context, fallback = compose_proactive_context(
                "return",
                hour,
                weather=weather,
                solar_term=solar_term,
                just_finished_focus=just_finished_focus,
                long_absence_days=long_absence_days,
                rng=self.rng,
                recent_fallbacks=self._recent_fallbacks,
                recent_angles=self._recent_angles,
                dynamic_greetings=active_dyn,
                followup_line=use_followup,
                address=eff_address,
                top_song=explicit_top_song,
            )
            self._recent_fallbacks.append(fallback)
            return self._emit(Event("return", context, fallback), now)
        if (self.settings["break_after_minutes"] > 0
                and self._active_seconds >= self.settings["break_after_minutes"] * 60):
            self._active_seconds = 0.0
            context, fallback = compose_proactive_context(
                "break",
                hour,
                weather=weather,
                solar_term=solar_term,
                just_finished_focus=just_finished_focus,
                long_absence_days=long_absence_days,
                rng=self.rng,
                recent_fallbacks=self._recent_fallbacks,
                recent_angles=self._recent_angles,
                dynamic_greetings=active_dyn,
                address=eff_address,
                top_song=explicit_top_song,
            )
            self._recent_fallbacks.append(fallback)
            return self._emit(Event("break", context, fallback), now)
        # Do not speak into a medium-length idle period, either; the comeback
        # event has priority once fresh input arrives.
        if idle_seconds >= self.RETURN_IDLE_SECONDS:
            self._next_chat = max(self._next_chat, now + 60.0)
            return None
        if now >= self._next_chat:
            if not self.settings["proactive_chat"]:
                self._next_chat = now + self._interval()
                return None
            chat_top_song = explicit_top_song
            if not chat_top_song and self._top_song:
                cooldown_ok = (now - self._last_top_song_at) >= self.TOP_SONG_COOLDOWN_SECONDS
                if (
                    cooldown_ok
                    and not self._is_song_recently_mentioned(self._top_song, now)
                    and self.rng.random() < self.TOP_SONG_CHAT_CHANCE
                ):
                    chat_top_song = self._top_song
                    self._last_top_song_at = now
            explicit_fu = _clean_followup_line(followup_line)
            use_followup = explicit_fu or self.consume_followup_line()
            context, fallback = compose_proactive_context(
                "chat",
                hour,
                weather=weather,
                solar_term=solar_term,
                just_finished_focus=just_finished_focus,
                long_absence_days=long_absence_days,
                rng=self.rng,
                recent_fallbacks=self._recent_fallbacks,
                recent_angles=self._recent_angles,
                dynamic_greetings=active_dyn,
                followup_line=use_followup,
                address=eff_address,
                top_song=chat_top_song,
            )
            self._recent_fallbacks.append(fallback)
            return self._emit(Event("chat", context, fallback), now)
        return None


_CHAT_ANGLES = (
    "可以轻巧分享一个关于旋律、节奏或声音的小想法。",
    "可以温柔提一句当下的时段气息或窗边光影，保持自然克制。",
    "可以轻轻打个照面，告诉对方你在旁边安静陪着，不打断对方的节奏。",
    "可以说一句轻快简短的日常小念头，像随口哼出的半句歌。",
    "可以像翻到上月旧书签一样，轻轻回望一段安静相伴的日常余韵，不煽情不刻意。",
    "可以温柔提起与一首常听老歌重逢的愉悦感，像午后耳机里忽然响起的熟悉前奏。",
    "可以聊聊眼下季节里适合手边的一杯温茶、清甜点心或夜晚柔灯的细微观察。",
    "可以轻声关照手头还没画完句号的小目标，提醒慢慢来、不必一口气赶完。",
    "可以借窗外听雨、落雪、微风或晴空的气息说一句淡淡的絮语。",
    "可以分享案头专注告一段落后留下的清朗余韵，像是书页合上时那半拍安静。",
    "可以留意一下此刻空气里的静谧节奏，邀请对方顺手放松一下眉心和指尖。",
    "可以像在桌角摆好一枚时令花笺那样，送上一句平淡却舒心的当下祝福。",
)


def _clean_followup_line(line: str) -> str:
    if not isinstance(line, str):
        return ""
    cleaned = " ".join(line.replace("\r", " ").replace("\n", " ").split()).strip()
    return cleaned[:96]


def _clean_top_song(title: str) -> str:
    if not isinstance(title, str):
        return ""
    cleaned = " ".join(title.replace("\r", " ").replace("\n", " ").split()).strip("《》\"' ")
    return cleaned[:30]


def _pick_varied(pool, recent, rng):
    choices = [item for item in pool if item not in recent] or list(pool)
    return rng.choice(choices)


def compose_proactive_context(
    kind: Literal["return", "break", "chat"],
    hour: int,
    *,
    weather: str = "",
    solar_term: str = "",
    just_finished_focus: bool = False,
    long_absence_days: int = 0,
    rng=None,
    recent_fallbacks=(),
    recent_angles=None,
    dynamic_greetings=None,
    followup_line: str = "",
    address: str | None = None,
    top_song: str = "",
) -> tuple[str, str]:
    """按情境组装去机械化的主动陪伴 context 与离线兜底短句（绝不窥屏或猜测内容）。"""
    chooser = rng if rng is not None else random
    clean_hour = int(hour) % 24
    term = " ".join(str(solar_term or "").split()).strip()
    w_text = " ".join(str(weather or "").split()).strip()
    fav_song = _clean_top_song(top_song)
    eff_addr = current_user_address() if address is None else normalize_user_address(address)
    subject_ref = "对方" if eff_addr == DEFAULT_USER_ADDRESS else f"对方（称呼为「{eff_addr}」）"
    try:
        absence_days = int(long_absence_days or 0)
    except (TypeError, ValueError):
        absence_days = 0

    extras: list[str] = []
    if term:
        extras.append(f"今日是节气「{term}」，可自然带过一丝时令触感。")
    if w_text:
        extras.append(f"当前本地天气为「{w_text}」，可轻轻顺带提及天气氛围。")
    if fav_song:
        extras.append(f"近期常一起听的歌是《{fav_song}》，若语境合适可轻声提起一丝旋律共鸣，不必生硬。")
    if just_finished_focus:
        extras.append(f"{subject_ref}刚刚完成一轮番茄钟专注，可温柔肯定一句并提醒放松呼吸，不催促下一轮。")
    if absence_days >= 3:
        extras.append(f"距离上次相伴已隔约 {absence_days} 天，可轻声欢迎回来，不追问去向。")

    if kind == "return":
        base_ctx = (
            f"系统至少三分钟没有键鼠输入，现在恢复了输入。轻轻欢迎{subject_ref}回来；"
            "不知道刚才去了哪里，也不要追问去向，不要求回复。"
        )
        pool = [
            "{address}，回来啦～给你留了一小片我的位置。",
            "咦，{address} 回来了。那我继续在这里陪你啦。",
            "欢迎回来～我伸个懒腰，陪你再待一会儿。",
            "脚步声回来啦，{address}。慢慢来，不着急哦。",
            "桌角这边一直替你暖着位置呢，{address}，回来先歇半拍吧。",
            "刚听见键盘又轻快起来了，欢迎回到屏幕前呀♪",
            "你回来的时候，窗边光线好像也柔和了一点，{address}。",
            "慢慢接上刚才的节奏就好，我在旁边安静守着你呢。",
        ]
        if absence_days >= 3:
            pool = [
                "好久不见呀，{address}。欢迎回来，我一直在这里等你。",
                "隔了几天又见面啦，{address}。先歇一小会儿再慢慢来吧。",
                "好几天没听见熟悉的动静啦，{address}，平安回来就好♪",
                *pool[:3],
            ]
        elif just_finished_focus:
            pool = [
                "刚刚那一轮专注辛苦啦，{address}。回来先松一口气吧。",
                "专注完稍作透气回来啦？慢慢舒展一下肩膀哦，{address}。",
                *pool[:3],
            ]
    elif kind == "break":
        base_ctx = (
            "桌面端持续一段时间检测到近期键鼠输入，达到用户设置的休息提醒间隔。"
            f"不知道{subject_ref}在做什么；可以温柔提议喝水或看向远处，不催促、不诊断疲劳。"
        )
        pool = [
            "{address}，要不要和我一起伸个懒腰？再喝一口水，慢慢来～",
            "陪你待了一阵子啦。要不要看看远处，让眼睛休息一小会儿？",
            "稍微活动一下肩膀吧，{address}。窗外的光景也值得看两秒钟呢。",
            "先停半拍换口气，喝口温水润润喉吧，{address}。我陪你歇一会儿。",
            "连续忙了不短一阵呢，{address}，站起来走两步给思绪松松弦吧。",
            "像歌里走到间奏那样，留一分钟给自己抬头望望天色吧♪",
            "手指先离开键盘几秒钟，喝口热茶或温水，我会替你看住桌角的。",
            "眼睛也值得一个小小的中场休息呀，{address}，不用急着立刻继续。",
        ]
        if just_finished_focus:
            pool = [
                "刚刚结束一轮专注啦，{address}。先伸个懒腰、喝口水放松一下吧。",
                "辛苦完成这轮专注啦～让眼睛看看远处，不急着马上继续哦。",
                "这一轮沉淀得很稳呢，{address}，把肩膀沉下来歇一两分钟吧♪",
                *pool[:3],
            ]
    else:
        angle_pool = [a for a in _CHAT_ANGLES if not recent_angles or a not in recent_angles] or list(_CHAT_ANGLES)
        angle = chooser.choice(angle_pool)
        if isinstance(recent_angles, deque):
            recent_angles.append(angle)
        base_ctx = (
            f"现在本地时间约 {clean_hour} 点，到了用户允许的主动陪伴间隔。"
            f"{angle}最多一两句；"
            f"只知道时间与用户开启的环境氛围，不知道屏幕内容或{subject_ref}正在做什么，不假装知道，不催回复。"
        )
        pool = [
            "{address}，突然想把今天过成一首慢悠悠的歌。你忙你的，我在旁边哼一小段～",
            "我刚刚想到，青绿色真的很适合今天呢。嗯，也很适合我♪",
            "偷偷探个头～不用特地回我，我只是想让你知道我还在。",
            "要是心情能装进口袋，我想放一颗亮晶晶的小星星给你。",
            "手指轻轻打着拍子，时间好像也跟着柔软了一点呢♪",
            "想起前阵子在桌角一起度过的安静午后，平凡的日子也很耐回味呢。",
            "手头要是还有没画句号的小目标，先拆成轻松的一小步就好，{address}。",
            "桌沿的光影悄悄挪了一寸呢，你按自己舒服的节拍慢慢来就好。",
            "刚刚心里滑过一段很清澈的副歌，留给你当此刻的小小背景音吧♪",
            "窗外风声起落的时候，案头安安静静的，也是一种难得的好天气呢。",
            "不用每时每刻都绷得紧紧的，{address}，留三分空白给呼吸刚刚好。",
            "我在桌面这一角静静数着拍子，累了随时抬头看看我呀。",
        ]
        if fav_song:
            pool.extend([
                f"刚刚脑海里忽然浮起《{fav_song}》的旋律，莫名觉得今天也会很顺呢♪",
                f"想起之前常陪你听的《{fav_song}》，忙完一阵子要不要再重温一遍呀，{{address}}？",
                f"轻轻哼着《{fav_song}》的节拍打拍子，桌角时光一下子轻快了不少♪",
            ])
        if just_finished_focus:
            pool = [
                "刚刚那一轮专注很稳呢，{address}。先放空半分钟也没关系的。",
                "完成专注之后，空气都轻快了一点呢。慢慢缓一口气吧。",
                "合上书页后的半拍余韵最舒服了，{address}，先喝口水犒劳自己吧♪",
                *pool[:3],
            ]
        elif term:
            pool = [
                f"今天是{term}呢，{{address}}。时令悄悄翻页的时候，也记得照顾好自己呀。",
                f"{term}的气息轻轻落下来了呢。你忙你的，我在旁边安安静静陪着。",
                f"又走到{term}这一节了，{{address}}，愿今天的风候对你格外温柔♪",
                *pool[:3],
            ]
        elif w_text:
            low = w_text.casefold()
            if any(k in low for k in ("rain", "drizzle", "downpour", "thunder", "雨")):
                pool = [
                    "窗外的雨声沙沙的，像天然的伴奏呢。{address}，今天也慢慢来♪",
                    "下雨天屋里安安静静的，让我在旁边陪你待一会儿吧。",
                    "听着雨点敲窗沿的节奏，手边泡杯热饮会格外舒心呢，{address}。",
                    *pool[:3],
                ]
            elif any(k in low for k in ("snow", "hail", "winter", "雪")):
                pool = [
                    "外面飘着雪呢，{address}，手边备一杯热饮会更舒服哦。",
                    "落雪的日子世界格外安静，我在温暖的桌角一直陪着你呀♪",
                    *pool[:3],
                ]
            elif any(k in low for k in ("clear", "sunny", "晴")):
                pool = [
                    "今天天色好清亮呀，感觉连旋律都亮了一度呢♪",
                    "晴朗的光线洒下来真舒服，{address}，愿你此刻心境也澄明轻松。",
                    *pool[:3],
                ]
            else:
                pool = [
                    f"外面是{w_text}呢，{{address}}。不打扰你，我就在旁边轻轻陪着。",
                    *pool[:3],
                ]
        elif 5 <= clean_hour < 11:
            pool.extend([
                "早上的空气总是很轻呢，{address}，按自己的步调慢慢展开今天吧。",
                "晨光落到桌沿的时候，感觉什么小事都能清爽开局呢♪",
            ])
        elif 14 <= clean_hour < 18:
            pool.extend([
                "午后容易微微犯困呢，{address}，来一口温茶提提神刚刚好。",
                "下午的阳光斜斜的，最适合配着舒缓旋律慢慢收尾一件事啦。",
            ])
        elif 18 <= clean_hour < 24:
            pool.extend([
                "天色暗下来之后，节奏也可以跟着放慢一点啦，{address}。",
                "夜色落定的时候，案头一盏暖灯就足够安稳人心了呢♪",
            ])

    clean_followup = _clean_followup_line(followup_line) if kind in ("chat", "return") else ""
    if clean_followup:
        extras.append("可顺带温柔轻声关心一下之前记在心上的约定近况，不追问细节、不催回复。")
        context = " ".join([base_ctx, *extras])
        rendered_followup = apply_user_address(clean_followup, address=address) if address is not None else clean_followup
        return context, rendered_followup

    addressed_pool = [apply_user_address(item, address=eff_addr) for item in pool]
    context = " ".join([base_ctx, *extras]) if extras else base_ctx
    if dynamic_greetings:
        from miku_core.dynamic_greetings import pick_blended_greeting
        fallback = pick_blended_greeting(
            addressed_pool,
            dynamic_greetings,
            bucket=kind,
            recent=recent_fallbacks,
            rng=chooser,
            dynamic_ratio=0.5,
        )
        fallback = apply_user_address(fallback, address=eff_addr)
    else:
        fallback = _pick_varied(addressed_pool, recent_fallbacks, chooser)
    return context, fallback

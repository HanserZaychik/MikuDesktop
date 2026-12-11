"""Short-lived observations for the current chat turn. No system-wide activity log."""
import json

from festival_calendar import FESTIVAL_NAMES, festival_on
from miku_core.music_title import clean_music_title
from qq_music_sync import friendly_app_name
from solar_terms import TERM_NAMES, seasonal_effect


EVENT_NAMES = {
    "headpat": "被摸了头", "hug_fufu": "抱过 fufu", "held_pout": "被拎久了，有点气鼓鼓",
    "pat_pout": "连续被摸头后有点气鼓鼓", "wake": "刚睡醒",
    "soothed": "刚被轻轻顺毛哄好了",
    "gift_candy": "刚收下一颗糖，很开心",
    "gift_daifuku": "刚收下抹茶大福，很开心",
    "gift_leek": "刚收下小葱玩偶，很开心",
    "gift_rice": "刚收下一碗热乎乎的大米饭，吃得很开心",
    "gift_red_envelope": "春节刚收到压岁红包",
    "gift_mooncake": "中秋刚和对方分了月饼",
    "gift_zongzi": "端午刚收下粽子，闻到了粽叶的香味",
    "gift_tangyuan": "刚收到你在元宵节送她的一碗元宵",
    "gift_halloween_candy": "万圣节刚讨到一颗南瓜糖",
    "halloween_prank": "万圣节讨糖时玩了一次小恶作剧",
    "stocking_gift": "醒来时发现圣诞袜里有对方放的礼物",
    "focus_done": "刚陪对方完成了一轮专注读书",
    "daily_lot": "刚一起抽了今天的每日花笺",
}
RECENT_MINUTES = 15
MUSIC_MINUTES = 25
UPCOMING_MINUTES = 120
SONG_MENTION_COOLDOWN_SECONDS = 45 * 60.0
ACTIVE_SONG_FRESH_SECONDS = 12 * 60.0
MUSIC_TOPIC_KEYWORDS = (
    "歌", "听", "曲", "唱", "旋律", "播放", "单曲", "音乐",
    "专辑", "歌单", "副歌", "翻唱", "bgm", "song", "music",
)
WEATHER = {"clear": "晴朗", "mostly_clear": "晴间少云", "cloudy": "多云或阴天",
           "fog": "有雾", "wind": "大风", "heat": "高温晴天", "drizzle": "毛毛雨",
           "rain": "下雨", "downpour": "大雨", "thunder": "雷雨", "hail": "雷雨伴冰雹", "snow": "下雪"}
POSTURE = {"standing": "站着", "sit": "坐在任务栏边", "left": "从屏幕左边探头",
           "right": "从屏幕右边探头", "swing": "坐在屏幕顶边的秋千上轻轻摇晃"}
ACTIVITY_SCENES = {
    "coding": "写代码",
    "writing": "写文档或论文",
    "browsing": "浏览网页",
    "music": "听音乐",
    "creative": "创作与设计",
}


def _title(value):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value[:256]).split())[:80]


def normalize_song_key(title: object) -> str:
    """将曲名清洗并归一化为去书名号、去首尾引号与空格的小写匹配键。"""
    if not isinstance(title, str):
        return ""
    stripped = title.strip("《》\"' ")
    if not stripped:
        return ""
    cleaned = _title(clean_music_title(stripped))
    return cleaned.strip("《》\"' ").casefold()


def is_music_related_text(text: object) -> bool:
    """判断用户输入是否主动涉及音乐/曲目话题（含书名号或常见音乐关键词）。"""
    if not isinstance(text, str):
        return False
    cleaned = text.strip()
    if not cleaned:
        return False
    left = cleaned.find("《")
    right = cleaned.rfind("》")
    if left != -1 and right > left + 1 and cleaned[left + 1 : right].strip():
        return True
    low = cleaned.casefold()
    return any(kw in low for kw in MUSIC_TOPIC_KEYWORDS)


def calendar_note(wall):
    festival = FESTIVAL_NAMES.get(festival_on(wall))
    term = TERM_NAMES.get(seasonal_effect(wall))
    facts = []
    if festival:
        facts.append(f"节日为{festival}")
    if term:
        facts.append(f"节气为{term}")
    if not facts:
        return ""
    return "今日日历：" + "，".join(facts) + "。结合当前话题自然提起即可，无须每轮都问候。\n"


class DesktopState:
    def __init__(self):
        self.events = {}
        self.music = []
        self.active_title = ""
        self.active_source_app = ""
        self.active_since: float | None = None
        self.mentioned_songs: dict[str, float] = {}

    def note(self, event, now):
        if event in EVENT_NAMES:
            if event == "soothed" or event.startswith("gift_"):
                self.events.pop("held_pout", None)
                self.events.pop("pat_pout", None)
            self.events[event] = now

    def observe_music(self, state, title, now, source_app=""):
        source = (source_app or "").strip()[:256] if (state == "playing" and isinstance(source_app, str)) else ""
        title = _title(clean_music_title(title, source_app=source)) if (state == "playing" and isinstance(title, str)) else ""
        if not title:
            source = ""
        if title == self.active_title:
            if source or not title:
                self.active_source_app = source
            if not title:
                self.active_since = None
            return
        if self.active_title:
            old = self.active_title
            self.music = [(old, now)] + [(t, at) for t, at in self.music if t != old][:2]
        self.active_title = title
        self.active_source_app = source
        self.active_since = float(now) if title else None

    def note_song_mentioned(self, title: str, now: float) -> None:
        """记录指定曲目已在回复中提及，并清理超过双倍冷却窗口的过期条目。"""
        key = normalize_song_key(title)
        if not key:
            return
        now_f = float(now)
        self.mentioned_songs[key] = now_f
        expiry = SONG_MENTION_COOLDOWN_SECONDS * 2.0
        stale = [k for k, ts in self.mentioned_songs.items() if (now_f - ts) > expiry]
        for k in stale:
            self.mentioned_songs.pop(k, None)

    def note_reply_text(self, reply_text: str, now: float) -> list[str]:
        """扫描回复正文命中的当前/近期曲目并写入冷却表，返回命中的曲名列表。"""
        if not isinstance(reply_text, str) or not reply_text.strip():
            return []
        low_reply = reply_text.casefold()
        candidates: list[str] = []
        if self.active_title:
            candidates.append(self.active_title)
        for track_title, _at in self.music:
            if track_title and track_title not in candidates:
                candidates.append(track_title)
        matched: list[str] = []
        for track_title in candidates:
            raw_clean = _title(track_title)
            norm_key = normalize_song_key(track_title)
            hit = (len(raw_clean) >= 2 and raw_clean.casefold() in low_reply) or (
                len(norm_key) >= 2 and norm_key in low_reply
            )
            if hit:
                self.note_song_mentioned(track_title, now)
                matched.append(track_title)
        return matched

    def is_song_saturated(self, title: str, now: float, *, check_stale_active: bool = False) -> bool:
        """判断曲目是否处于刚提过冷却期，或（可选）已持续播放过久不再新鲜。"""
        key = normalize_song_key(title)
        if not key:
            return False
        now_f = float(now)
        last_at = self.mentioned_songs.get(key)
        if last_at is not None and 0.0 <= (now_f - last_at) < SONG_MENTION_COOLDOWN_SECONDS:
            return True
        if check_stale_active and self.active_title and self.active_since is not None:
            if title == self.active_title or key == normalize_song_key(self.active_title):
                if (now_f - self.active_since) >= ACTIVE_SONG_FRESH_SECONDS:
                    return True
        return False

    def snapshot(self, now, wall, mode, player_state, title, agenda, *, weather="", posture="",
                 focus_note="", daily_lot="", music_source_app="", activity_scene="", assets_dir=None):
        raw_src_for_clean = music_source_app.strip() if isinstance(music_source_app, str) else ""
        current = (
            _title(clean_music_title(title, source_app=raw_src_for_clean))
            if (player_state == "playing" and isinstance(title, str))
            else ""
        )
        music = [t for t, at in self.music if 0 <= now-at <= MUSIC_MINUTES*60 and t != current]
        recent = [{"event": key, "minutes_ago": int((now-at)//60)}
                  for key, at in sorted(self.events.items(), key=lambda pair: -pair[1])
                  if 0 <= now-at < RECENT_MINUTES*60]
        try:
            agenda_facts = agenda.desktop_facts(wall, UPCOMING_MINUTES, assets_dir=assets_dir)
        except TypeError:
            agenda_facts = agenda.desktop_facts(wall, UPCOMING_MINUTES)
        snap = {"mode": mode, "current_song": current, "recent_songs": music[:3],
                "weather": weather if weather in WEATHER else "",
                "posture": posture if mode == "normal" and posture in POSTURE else "",
                "recent_events": recent, **agenda_facts}
        raw_source = music_source_app.strip() if isinstance(music_source_app, str) else ""
        if not raw_source and current and current == self.active_title and self.active_source_app:
            raw_source = self.active_source_app
        if current and raw_source:
            player_name = _title(friendly_app_name(raw_source, default=""))[:32]
            if player_name:
                snap["music_source"] = player_name
        mentioned_recent: list[str] = []
        for song_name in ([current] if current else []) + music[:3]:
            if song_name and song_name not in mentioned_recent and self.is_song_saturated(song_name, now, check_stale_active=False):
                mentioned_recent.append(song_name)
        if mentioned_recent:
            snap["song_mentioned_recently"] = mentioned_recent
        if current and self.active_since is not None:
            if not self.active_title or normalize_song_key(current) == normalize_song_key(self.active_title):
                snap["current_song_age_sec"] = max(0, int(now - self.active_since))
        if focus_note:
            snap["recent_focus"] = _title(focus_note)
        if daily_lot:
            snap["today_lot"] = _title(daily_lot)
        if isinstance(activity_scene, str) and activity_scene in ACTIVITY_SCENES:
            snap["activity_scene"] = activity_scene
        return snap


def filter_desktop_music_context(
    desktop: dict,
    *,
    kind: str = "chat",
    user_text: str = "",
    recent_assistant_texts: tuple[str, ...] = (),
) -> tuple[dict, tuple[str, ...]]:
    """按轮次意图、历史回复与新鲜度门控过滤桌面曲目上下文，防止未切歌时反复复读。"""
    if not isinstance(desktop, dict):
        return {}, ()
    filtered = dict(desktop)
    saturated_keys: list[str] = []
    sat_set: set[str] = set()

    def _add_saturated(raw_name: object) -> None:
        key = normalize_song_key(raw_name)
        if key and key not in sat_set:
            sat_set.add(key)
            saturated_keys.append(key)

    raw_mentioned = desktop.get("song_mentioned_recently")
    if isinstance(raw_mentioned, (list, tuple, set)):
        for item in raw_mentioned:
            _add_saturated(item)

    assistant_lows = [
        txt.casefold()
        for txt in recent_assistant_texts
        if isinstance(txt, str) and txt.strip()
    ]

    def _appeared_in_recent_replies(song_title: str) -> bool:
        if not assistant_lows:
            return False
        raw_clean = _title(song_title)
        norm_key = normalize_song_key(song_title)
        if len(raw_clean) >= 2:
            raw_low = raw_clean.casefold()
            if any(raw_low in msg for msg in assistant_lows):
                return True
        if len(norm_key) >= 2 and any(norm_key in msg for msg in assistant_lows):
            return True
        return False

    current_song = desktop.get("current_song")
    if isinstance(current_song, str) and current_song.strip() and _appeared_in_recent_replies(current_song):
        _add_saturated(current_song)

    recent_songs = desktop.get("recent_songs")
    if isinstance(recent_songs, list):
        for item in recent_songs:
            if isinstance(item, str) and item.strip() and _appeared_in_recent_replies(item):
                _add_saturated(item)

    # 仅在用户主动聊天且内容涉及音乐话题时，完整保留当前曲目与最近播放列表
    if kind == "chat" and is_music_related_text(user_text):
        filtered.pop("song_mentioned_recently", None)
        filtered.pop("current_song_age_sec", None)
        return filtered, tuple(saturated_keys)

    raw_age = desktop.get("current_song_age_sec")
    age_sec = int(raw_age) if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool) else 0
    if isinstance(current_song, str) and current_song.strip():
        cur_key = normalize_song_key(current_song)
        if (cur_key and cur_key in sat_set) or age_sec >= int(ACTIVE_SONG_FRESH_SECONDS):
            filtered.pop("current_song", None)
            filtered.pop("music_source", None)
            filtered.pop("music_source_app", None)
            _add_saturated(current_song)

    if isinstance(recent_songs, list):
        filtered["recent_songs"] = [
            item for item in recent_songs
            if isinstance(item, str) and normalize_song_key(item) not in sat_set
        ]

    filtered.pop("song_mentioned_recently", None)
    filtered.pop("current_song_age_sec", None)
    return filtered, tuple(saturated_keys)


def summary_text(context):
    """Whitelist and bound the worker input before treating it as external factual data."""
    data = context.get("desktop") if isinstance(context, dict) else None
    if not isinstance(data, dict):
        return ""
    facts = {}
    if data.get("mode") in ("normal", "sing"):
        facts["陪伴模式"] = "唱歌" if data["mode"] == "sing" else "日常"
    for key, names, label in (("weather", WEATHER, "当地天气"), ("posture", POSTURE, "桌宠姿势")):
        value = data.get(key)
        if isinstance(value, str) and value in names:
            facts[label] = names[value]
    raw_current = data.get("current_song")
    current = _title(clean_music_title(raw_current)) if isinstance(raw_current, str) else ""
    if current:
        player_name = _title(data.get("music_source"))[:32]
        if not player_name and isinstance(data.get("music_source_app"), str):
            player_name = _title(friendly_app_name(data.get("music_source_app"), default=""))[:32]
        facts[f"{player_name}正在播放" if player_name else "正在播放"] = current
    tracks = data.get("recent_songs")
    if isinstance(tracks, list):
        names = list(dict.fromkeys(
            name for t in tracks[:3]
            if isinstance(t, str) and (name := _title(clean_music_title(t))) and name != current
        ))
        if names:
            facts["最近播放过"] = names
    for key, label in (("miku_birthday_today", "今天是Miku生日"), ("user_birthday_today", "今天是用户生日")):
        if type(data.get(key)) is bool:
            facts[label] = data[key]
    raw_special = data.get("special_day_today")
    if isinstance(raw_special, str) and raw_special.strip():
        from miku_core.special_days import get_special_day_spec
        spec = get_special_day_spec(raw_special)
        if spec is not None:
            facts["今日特别纪念日"] = spec.title
    minutes = data.get("next_event_minutes")
    if type(minutes) is int and 0 <= minutes <= UPCOMING_MINUTES:
        facts["最近一项日程距现在的分钟数"] = minutes
    elif "next_event_minutes" in data and minutes is None:
        facts["未来两小时有日程"] = False
    events = data.get("recent_events")
    if isinstance(events, list):
        labels = []
        for event in events[:len(EVENT_NAMES)]:
            if not isinstance(event, dict):
                continue
            key, age = event.get("event"), event.get("minutes_ago")
            if isinstance(key, str) and key in EVENT_NAMES and type(age) is int and 0 <= age < RECENT_MINUTES:
                labels.append([EVENT_NAMES[key], age])
        if labels:
            facts["近期互动及距现在的分钟数"] = labels
    recent_focus = _title(data.get("recent_focus"))
    if recent_focus:
        facts["近期专注情况"] = recent_focus
    today_lot = _title(data.get("today_lot"))
    if today_lot:
        facts["今日花笺"] = today_lot
    activity_scene = data.get("activity_scene")
    if isinstance(activity_scene, str) and activity_scene in ACTIVITY_SCENES:
        facts["当前专注场景"] = ACTIVITY_SCENES[activity_scene]
    return json.dumps(facts, ensure_ascii=False, separators=(",", ":")) if facts else ""

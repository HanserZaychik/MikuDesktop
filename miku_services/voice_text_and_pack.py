"""语音引擎基础层：常量、文本清洗、情绪推断、离线语音包目录索引与控制器播放胶水。"""
from __future__ import annotations

import inspect
import json
import math
from pathlib import Path
import random
import re
import stat
import time
from typing import Any

from miku_core.contracts import controller_settings
from miku_core.dnd_policy import build_dnd_snapshot, is_audio_suppressed
from miku_core.runtime_log import log_exception_throttled


TTS_MODES = {
    "off": "关闭实时 TTS",
    "local": "本机离线初音 TTS 服务",
    "api": "外部服务商 API",
}

LOCAL_MOODS = {
    "auto": "按场景自动匹配",
    "default": "清甜初音（推荐）",
    "pure": "清纯自然",
    "miku": "明亮元气",
    "lively": "活泼撒娇",
    "gentle": "温柔轻声",
}

EMOTION_MOOD_PRIORITY: dict[str, tuple[str, ...]] = {
    "happy": ("lively", "miku", "sweet", "default"),
    "gentle": ("gentle", "soft", "warm", "default"),
    "shy": ("sweet", "warm", "gentle", "soft", "default"),
    "curious": ("miku", "sweet", "lively", "default"),
    "surprised": ("lively", "miku", "sweet", "default"),
    "sulky": ("miku", "lively", "warm", "default"),
    "sleepy": ("soft", "gentle", "warm", "default"),
    "neutral": ("default", "pure", "warm"),
}

EMOTION_SPEED_FACTOR: dict[str, float] = {
    "happy": 1.04,
    "gentle": 0.95,
    "shy": 0.94,
    "curious": 1.02,
    "surprised": 1.05,
    "sulky": 0.97,
    "sleepy": 0.89,
    "neutral": 1.0,
}

_LEGACY_LOCAL_MOODS = frozenset({"default", "pure", "miku", "lively", "gentle"})
_VALID_LOCAL_MOOD_RE = re.compile(r"^[a-z0-9_-]{1,24}$")
_MOOD_FALLBACK_CHAINS: dict[str, tuple[str, ...]] = {
    "gentle": ("gentle", "soft", "warm", "default"),
    "lively": ("lively", "sweet", "miku", "default"),
    "miku": ("miku", "sweet", "lively", "default"),
    "pure": ("pure", "default", "warm", "soft"),
    "sweet": ("sweet", "warm", "lively", "default"),
    "warm": ("warm", "gentle", "soft", "default"),
    "soft": ("soft", "gentle", "warm", "default"),
    "default": ("default", "pure", "warm", "sweet"),
}

TTS_API_PROVIDERS = {
    "fish": "Fish Audio",
    "openai": "OpenAI 兼容 (/audio/speech)",
}

DEFAULT_LOCAL_TTS_URL = "http://127.0.0.1:9880"
DEFAULT_FISH_TTS_URL = "https://api.fish.audio/v1/tts"
DEFAULT_FISH_TTS_MODEL = "s2.1-pro"
DEFAULT_OPENAI_TTS_MODEL = "tts-1"
DEFAULT_OPENAI_TTS_VOICE = "alloy"
PREVIEW_SAMPLE_TEXT = "早安呀，我是初音未来！今天也会在桌面元气满满地陪着你哦！"

_GENTLE_WORDS = (
    "晚安",
    "辛苦",
    "累了",
    "歇一会儿",
    "早点休息",
    "抱抱",
    "没关系",
    "熬夜",
    "难过",
)
_GENTLE_EVENTS = ("night", "gentle", "rain", "battery", "letter", "rice")

_LIVELY_WORDS = (
    "哇",
    "好耶",
    "上上签",
    "大吉",
    "谢谢",
    "抹茶",
    "大福",
    "草莓",
    "小葱",
    "摸头",
    "哼哼",
    "嘻嘻",
    "里程碑",
    "纪念",
)
_LIVELY_EVENTS = (
    "lively",
    "gift",
    "great",
    "best",
    "triple",
    "milestone",
    "unlock",
    "birthday",
    "todo_done",
    "cover_ready",
)

_RE_CQ_CODE = re.compile(r"\[CQ:[^\]]*\]", re.IGNORECASE)
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://|www\.)[^)\s]+\)", re.IGNORECASE)
_RE_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'，。！？；：）】》]+", re.IGNORECASE)
_RE_MD_MARKERS = re.compile(r"\*\*|__|#+|`")
_RE_MUSIC_NOTES = re.compile(r"[♪♫♬]+")
_RE_MULTI_SPACE = re.compile(r"\s+")
_RE_HAS_SPEECH_CHAR = re.compile(r"[\u4e00-\u9fffA-Za-z]")
_RE_BEARER_TOKEN = re.compile(r"(?i)(Bearer\s+)\S+")
_RE_SK_TOKEN = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{12,}")
_RE_AIZA_TOKEN = re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{20,}")
_RE_DPAPI_TOKEN = re.compile(r"(?i)(?<![A-Za-z0-9_])dpapi:[A-Za-z0-9+/=]{12,}")
_SENTENCE_ENDINGS = "。！？!?；;"

_PREVIEW_PREFERRED_CATEGORIES = (
    "greeting_morning",
    "headpat",
    "gift_daifuku",
    "gift_rice",
    "pomodoro_focus_done",
    "greeting_afternoon",
    "greeting_evening",
    "daily_lot_great",
    "weekly_letter",
    "codex_unlock",
    "milestone",
)

_MAX_CACHE_FILES = 20

EVENT_HIGH_PRIORITY_CATEGORIES = frozenset((
    "headpat_triple",
    "milestone",
    "pomodoro_focus_done",
    "pomodoro_break_done",
    "agenda_reminder",
    "daily_lot_best",
    "codex_unlock",
    "focus_todo_done",
    "sing_cover_ready",
    "weekly_letter",
    "birthday_greeting",
))
TIER1_INSTANT_EVENT_CATEGORIES = frozenset((
    "headpat",
    "headpat_triple",
    "gift_candy",
    "gift_daifuku",
    "gift_leek",
    "gift_rice",
))


def is_tier1_instant_event(category: str) -> bool:
    """判断事件分类是否属于 Tier 1 瞬时交互类（摸头与投喂，优先 0ms 零延迟手感）。"""
    raw = str(category or "").strip()
    cat = EVENT_CATEGORY_ALIASES.get(raw, raw)
    return cat in TIER1_INSTANT_EVENT_CATEGORIES or cat.startswith("gift_")
EVENT_COOLDOWNS = {
    "headpat": 4.5,
    "headpat_triple": 6.0,
    "gift_candy": 3.0,
    "gift_daifuku": 3.0,
    "gift_leek": 3.0,
    "gift_rice": 3.0,
    "daily_lot_great": 3.0,
    "daily_lot_best": 3.0,
    "daily_lot_normal": 3.0,
    "music_switch": 50.0,
    "break_reminder": 60.0,
    "agenda_reminder": 15.0,
    "greeting_morning": 30.0,
    "greeting_afternoon": 30.0,
    "greeting_evening": 30.0,
    "greeting_night": 30.0,
    "pomodoro_focus_done": 5.0,
    "pomodoro_break_done": 5.0,
    "focus_todo_done": 10.0,
    "milestone": 5.0,
    "window_sit": 25.0,
    "low_battery": 300.0,
    "cpu_hot": 180.0,
    "weekly_letter": 30.0,
    "codex_unlock": 8.0,
    "sing_cover_start": 15.0,
    "sing_cover_ready": 15.0,
    "weather_rain_indoor": 300.0,
    "birthday_greeting": 300.0,
}
VOICE_EVENT_COOLDOWNS = EVENT_COOLDOWNS
EVENT_VOLUME_SCALE = {
    "music_switch": 0.65,
    "window_sit": 0.85,
    "weather_rain_indoor": 0.82,
    "low_battery": 0.90,
    "cpu_hot": 0.88,
    "gift_rice": 0.92,
}
EVENT_CATEGORY_ALIASES = {
    "rain_indoor": "weather_rain_indoor",
    "birthday": "birthday_greeting",
}
EVENT_CATEGORY_FALLBACKS = {
    "agenda_reminder": ("break_reminder", "pomodoro_focus_done", "greeting_morning"),
    "gift_rice": ("gift_daifuku", "gift_candy"),
    "daily_lot_best": ("daily_lot_great", "milestone"),
    "codex_unlock": ("milestone", "daily_lot_great"),
    "focus_todo_done": ("pomodoro_focus_done", "milestone"),
    "birthday_greeting": ("milestone", "greeting_morning"),
    "weekly_letter": ("milestone", "greeting_evening"),
    "sing_cover_ready": ("music_switch", "milestone"),
    "sing_cover_start": ("music_switch",),
    "weather_rain_indoor": ("greeting_evening", "greeting_night"),
    "window_sit": ("headpat", "greeting_afternoon"),
    "low_battery": ("break_reminder",),
    "cpu_hot": ("break_reminder",),
    "greet": ("greeting_morning", "greeting_afternoon"),
    "return": ("greeting_afternoon", "greeting_morning"),
    "pat": ("headpat",),
    "pout": ("headpat_triple", "headpat"),
    "soothe": ("headpat",),
    "gift": ("gift_daifuku", "gift_candy"),
    "focus": ("pomodoro_focus_done",),
    "break": ("break_reminder",),
    "lot": ("daily_lot_great",),
    "agenda": ("agenda_reminder", "break_reminder"),
    "song": ("music_switch",),
    "egg": ("music_switch", "milestone"),
    "vocaloid_egg": ("music_switch", "milestone"),
    "sleep": ("greeting_night",),
    "wake": ("greeting_morning",),
}

# 动态事件细粒度情绪与韵律映射：event_category -> (canonical_emotion, local_mood, api_speed)
EVENT_EMOTION_PROSODY: dict[str, tuple[str, str, float]] = {
    "greet": ("happy", "miku", 1.02),
    "greeting_morning": ("happy", "lively", 1.03),
    "greeting_afternoon": ("happy", "miku", 1.01),
    "greeting_evening": ("gentle", "warm", 0.96),
    "greeting_night": ("sleepy", "soft", 0.90),
    "birthday_greeting": ("happy", "lively", 1.04),
    "return": ("happy", "sweet", 1.01),
    "pat": ("shy", "sweet", 0.95),
    "headpat": ("shy", "sweet", 0.95),
    "headpat_triple": ("sulky", "lively", 1.02),
    "pout": ("sulky", "miku", 0.97),
    "soothe": ("gentle", "soft", 0.94),
    "gift": ("happy", "lively", 1.04),
    "gift_candy": ("happy", "lively", 1.04),
    "gift_daifuku": ("happy", "sweet", 1.03),
    "gift_leek": ("happy", "miku", 1.04),
    "gift_rice": ("gentle", "warm", 0.97),
    "focus": ("gentle", "default", 0.98),
    "pomodoro_focus_done": ("happy", "lively", 1.03),
    "focus_todo_done": ("happy", "lively", 1.04),
    "break": ("gentle", "soft", 0.95),
    "break_reminder": ("gentle", "soft", 0.95),
    "pomodoro_break_done": ("happy", "miku", 1.01),
    "lot": ("happy", "lively", 1.03),
    "daily_lot_great": ("happy", "lively", 1.04),
    "daily_lot_best": ("happy", "lively", 1.05),
    "daily_lot_normal": ("gentle", "default", 0.99),
    "agenda": ("curious", "miku", 1.01),
    "agenda_reminder": ("curious", "miku", 1.01),
    "song": ("happy", "miku", 1.02),
    "music_switch": ("happy", "miku", 1.02),
    "egg": ("happy", "sweet", 1.03),
    "vocaloid_egg": ("happy", "sweet", 1.03),
    "sing_cover_start": ("happy", "miku", 1.02),
    "sing_cover_ready": ("happy", "lively", 1.04),
    "sleep": ("sleepy", "soft", 0.89),
    "wake": ("gentle", "warm", 0.96),
    "cpu_hot": ("gentle", "warm", 0.96),
    "low_battery": ("gentle", "warm", 0.95),
    "weather_rain_indoor": ("gentle", "soft", 0.94),
    "window_sit": ("gentle", "warm", 0.97),
    "milestone": ("happy", "sweet", 1.02),
    "codex_unlock": ("happy", "lively", 1.04),
    "weekly_letter": ("gentle", "soft", 0.94),
}


def _sanitize_error(message: str, secret: str = "") -> str:
    """清理异常文本中的密钥明文、Bearer Token 及 sk-/AIza/dpapi 凭据，避免通过日志或界面泄露。"""
    text = str(message or "")
    key = (secret or "").strip()
    if key and key in text:
        text = text.replace(key, "***")
    text = _RE_BEARER_TOKEN.sub(r"\1***", text)
    text = _RE_SK_TOKEN.sub("sk-***", text)
    text = _RE_AIZA_TOKEN.sub("AIza***", text)
    text = _RE_DPAPI_TOKEN.sub("dpapi:***", text)
    return text.strip()


def _detect_audio_ext(data: bytes) -> str:
    """根据音频字节头判断扩展名：RIFF 为 .wav，其余默认 .mp3。"""
    if data[:4] == b"RIFF":
        return ".wav"
    return ".mp3"


def prepare_tts_text(text: str, *, max_chars: int = 180) -> str:
    """清洗待朗读文本：跳过代码块、去除 URL/Markdown/CQ/音符并按句末标点优雅截断。"""
    if not isinstance(text, str) or not text.strip():
        return ""
    if "```" in text:
        return ""

    cleaned = _RE_CQ_CODE.sub(" ", text)
    cleaned = _RE_MD_LINK.sub(r"\1", cleaned)
    cleaned = _RE_URL.sub(" ", cleaned)
    cleaned = _RE_MD_MARKERS.sub("", cleaned)
    cleaned = _RE_MUSIC_NOTES.sub("", cleaned)
    cleaned = _RE_MULTI_SPACE.sub(" ", cleaned).strip()

    if not cleaned:
        return ""

    if max_chars > 0 and len(cleaned) > max_chars:
        prefix = cleaned[:max_chars]
        cut_pos = -1
        for ch in _SENTENCE_ENDINGS:
            pos = prefix.rfind(ch)
            if pos > cut_pos:
                cut_pos = pos
        if cut_pos >= 0:
            cleaned = prefix[: cut_pos + 1].strip()
        else:
            cleaned = prefix.rstrip()

    if not _RE_HAS_SPEECH_CHAR.search(cleaned):
        return ""
    return cleaned


def infer_mood_for_text(text: str, *, hour: int | None = None, event: str = "") -> str:
    """根据时段、情绪关键词与事件名自动推断本机初音 TTS 情绪档位。"""
    if hour is not None:
        try:
            h = int(hour) % 24
            if h >= 23 or h < 6:
                return "gentle"
        except (TypeError, ValueError):
            pass

    content = text if isinstance(text, str) else ""
    ev = event.lower() if isinstance(event, str) else ""

    if any(tag in ev for tag in _GENTLE_EVENTS) or any(word in content for word in _GENTLE_WORDS):
        return "gentle"
    if any(tag in ev for tag in _LIVELY_EVENTS) or any(word in content for word in _LIVELY_WORDS):
        return "lively"
    return "default"


def extract_available_moods(health_data) -> tuple[str, ...]:
    """从本机 TTS /health 响应中安全提取合法音色标识符列表（保序去重）。"""
    if not isinstance(health_data, dict):
        return ()
    raw = health_data.get("moods")
    if isinstance(raw, dict):
        items = raw.keys()
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return ()
    seen: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        tok = item.strip().lower()
        if tok and _VALID_LOCAL_MOOD_RE.match(tok) and tok not in seen:
            seen.append(tok)
    return tuple(seen)


def _normalize_emotion_for_tts(emotion) -> str | None:
    if not isinstance(emotion, str) or not emotion.strip():
        return None
    low = emotion.strip().lower()
    if low in EMOTION_MOOD_PRIORITY:
        return low
    try:
        from miku_services.api_protocol import normalize_emotion
        return normalize_emotion(emotion)
    except Exception:
        return None


def _pick_from_available(candidates: tuple[str, ...], available: tuple[str, ...]) -> str:
    avail_set = set(available)
    for cand in candidates:
        if cand in avail_set:
            return cand
    if "default" in avail_set:
        return "default"
    return available[0] if available else "default"


def resolve_local_tts_mood(
    configured_mood: str,
    *,
    text: str = "",
    emotion: str | None = None,
    hour: int | None = None,
    event: str = "",
    available_moods=None,
) -> str:
    """结合用户设置、AI 规范情绪、文本/时段线索与本机 /health 实报音色列表动态协商最合适音色。"""
    avail: tuple[str, ...] = ()
    if isinstance(available_moods, (list, tuple, set, frozenset)):
        cleaned: list[str] = []
        for item in available_moods:
            if isinstance(item, str):
                tok = item.strip().lower()
                if tok and _VALID_LOCAL_MOOD_RE.match(tok) and tok not in cleaned:
                    cleaned.append(tok)
        avail = tuple(cleaned)

    cfg = str(configured_mood or "auto").strip().lower() or "auto"
    if cfg != "auto":
        if not avail:
            return cfg
        if cfg in avail:
            return cfg
        return _pick_from_available(_MOOD_FALLBACK_CHAINS.get(cfg, (cfg, "default")), avail)

    norm_emo = _normalize_emotion_for_tts(emotion)
    if norm_emo and norm_emo != "neutral":
        priority = EMOTION_MOOD_PRIORITY.get(norm_emo, ("default",))
        if avail:
            return _pick_from_available(priority, avail)
        for cand in priority:
            if cand in _LEGACY_LOCAL_MOODS:
                return cand
        return "default"

    inferred = infer_mood_for_text(text, hour=hour, event=event)
    if not avail:
        return inferred
    if inferred in avail:
        return inferred
    return _pick_from_available(_MOOD_FALLBACK_CHAINS.get(inferred, (inferred, "default")), avail)


def resolve_tts_speed(
    base_speed,
    *,
    emotion: str | None = None,
    min_speed: float = 0.65,
    max_speed: float = 1.35,
) -> float:
    """按 AI 规范情绪对基础语速施加轻微自然系数并夹紧保留 2 位小数。"""
    if isinstance(base_speed, bool):
        base = 0.98
    else:
        try:
            base = float(base_speed)
            if not math.isfinite(base):
                base = 0.98
        except (TypeError, ValueError):
            base = 0.98
    norm_emo = _normalize_emotion_for_tts(emotion) or "neutral"
    factor = EMOTION_SPEED_FACTOR.get(norm_emo, 1.0)
    return round(max(float(min_speed), min(float(max_speed), base * factor)), 2)


def build_tts_config_snapshot(
    settings: dict,
    *,
    tts_mode: str,
    source: str,
    eff_hour: int,
    emotion: str | None = None,
) -> dict:
    """主线程安全快照实时 TTS 配置，供后台合成线程与流式分句调度器无锁读取。"""
    try:
        local_speed = float(settings.get("tts_local_speed", 0.98))
    except (TypeError, ValueError):
        local_speed = 0.98
    return {
        "tts_mode": tts_mode,
        "source": str(source or "chat"),
        "eff_hour": int(eff_hour),
        "emotion": emotion,
        "local_url": str(settings.get("tts_local_url", DEFAULT_LOCAL_TTS_URL) or DEFAULT_LOCAL_TTS_URL),
        "local_service_dir": str(settings.get("tts_local_service_dir", "") or ""),
        "local_mood_cfg": str(settings.get("tts_local_mood", "auto") or "auto").strip().lower(),
        "local_speed": local_speed,
        "api_provider": str(settings.get("tts_api_provider", "fish") or "fish").strip().lower(),
        "api_url": str(settings.get("tts_api_url", "") or ""),
        "api_key": str(settings.get("tts_api_key", "") or ""),
        "api_model": str(settings.get("tts_api_model", "") or ""),
        "api_voice": str(settings.get("tts_api_voice", "") or ""),
    }


def resolve_event_prosody(
    category: str,
    *,
    emotion: str | None = None,
    text: str = "",
    hour: int | None = None,
    available_moods=None,
) -> tuple[str, str, float]:
    """解析事件对应的 (canonical_emotion, local_mood, api_speed)，显式 emotion 优先且跨整点键稳定。"""
    cat = EVENT_CATEGORY_ALIASES.get(str(category or "").strip(), str(category or "").strip())
    explicit = _normalize_emotion_for_tts(emotion)
    mapped = EVENT_EMOTION_PROSODY.get(cat)
    if explicit is not None:
        canonical = explicit
        if canonical == "neutral":
            local_mood = resolve_local_tts_mood(
                "default",
                text=text,
                emotion="neutral",
                hour=None,
                event=cat,
                available_moods=available_moods,
            )
        else:
            local_mood = resolve_local_tts_mood(
                "auto",
                text=text,
                emotion=canonical,
                hour=None,
                event=cat,
                available_moods=available_moods,
            )
        api_speed = resolve_tts_speed(1.0, emotion=canonical, min_speed=0.5, max_speed=2.0)
        return canonical, local_mood, api_speed
    if mapped is not None:
        canonical, preferred_mood, api_speed = mapped
        local_mood = resolve_local_tts_mood(
            preferred_mood,
            text=text,
            emotion=canonical,
            hour=None,
            event=cat,
            available_moods=available_moods,
        )
        return canonical, local_mood, float(api_speed)
    inferred_mood = resolve_local_tts_mood(
        "auto",
        text=text,
        emotion=None,
        hour=None,
        event=cat,
        available_moods=available_moods,
    )
    return "neutral", inferred_mood, 1.0


def build_event_tts_plan(
    settings: dict,
    *,
    category: str,
    clean_text: str,
    tts_mode: str,
    eff_hour: int,
    emotion: str | None = None,
    available_moods=None,
) -> dict:
    """构建动态事件 TTS 的统一合成参数快照与内容寻址标识键要素（跨整点稳定防缓存分裂）。"""
    from miku_services.voice_tts_http import (
        normalize_api_tts_url,
        normalize_local_tts_url,
        resolve_effective_tts_api_config,
    )

    canonical_emo, event_mood, api_speed = resolve_event_prosody(
        category,
        emotion=emotion,
        text=clean_text,
        hour=None,
        available_moods=available_moods,
    )
    snap = build_tts_config_snapshot(
        settings,
        tts_mode=tts_mode,
        source=f"event:{category}",
        eff_hour=eff_hour,
        emotion=canonical_emo,
    )
    if tts_mode == "local":
        cfg_mood = snap["local_mood_cfg"]
        eff_mood = (
            resolve_local_tts_mood(
                cfg_mood,
                text=clean_text,
                emotion=canonical_emo,
                hour=None,
                event=category,
                available_moods=available_moods,
            )
            if cfg_mood != "auto"
            else event_mood
        )
        eff_speed = resolve_tts_speed(snap["local_speed"], emotion=canonical_emo)
        snap["local_mood_cfg"] = eff_mood
        snap["event_speed_override"] = eff_speed
        endpoint_key = normalize_local_tts_url(snap["local_url"])
        voice_key = eff_mood
    else:
        resolved = resolve_effective_tts_api_config(settings)
        snap["api_provider"] = resolved["api_provider"]
        snap["api_url"] = resolved["api_url"]
        snap["api_key"] = resolved["api_key"]
        snap["api_model"] = resolved["api_model"]
        snap["api_voice"] = resolved["api_voice"]
        snap["reuse_chat_api"] = resolved["reuse_chat_api"]
        eff_speed = round(max(0.5, min(2.0, float(api_speed))), 2)
        snap["event_speed_override"] = eff_speed
        endpoint_key = normalize_api_tts_url(resolved["api_provider"], resolved["api_url"]) or resolved["api_provider"]
        voice_key = f"{resolved['api_provider']}:{resolved['api_model']}:{resolved['api_voice']}"
    return {
        "tts_mode": tts_mode,
        "endpoint_key": endpoint_key,
        "voice_key": voice_key,
        "emotion": canonical_emo,
        "speed": eff_speed,
        "cfg": snap,
    }


def _is_controller_closing(controller) -> bool:
    return bool(getattr(controller, "closing", False))


def _controller_active_mode(controller) -> str:
    return str(getattr(controller, "active_mode", "normal") or "normal")


def _voice_play_token(controller) -> int:
    return int(getattr(controller, "_voice_play_token", 0))


def _controller_play_voice_fn(controller):
    fn = getattr(controller, "play_voice", None)
    return fn if callable(fn) else None


def can_controller_play_voice(
    controller,
    settings: dict,
    *,
    closed: bool = False,
    allow_in_focus: bool = False,
    allow_in_sing: bool = False,
    unsolicited: bool = False,
    force_preview: bool = False,
) -> bool:
    """统一校验静音、勿扰、暂停、隐藏、活动模式与主动发言门控。"""
    if closed or _is_controller_closing(controller):
        return False
    try:
        volume = int(settings.get("volume", 65))
    except (TypeError, ValueError):
        volume = 65
    if volume <= 0:
        return False
    if force_preview:
        return True
    if is_audio_suppressed(build_dnd_snapshot(controller)):
        return False
    mode = _controller_active_mode(controller)
    if not (mode == "normal" or (mode == "focus" and allow_in_focus) or (mode == "sing" and allow_in_sing)):
        return False
    if unsolicited:
        unsolicited_fn = getattr(controller, "unsolicited_allowed", None)
        if callable(unsolicited_fn) and not unsolicited_fn():
            return False
    return True


def greeting_category_for_hour(hour: int) -> str:
    """按小时映射离线问候语音分类。"""
    h = int(hour) % 24
    if 5 <= h < 12:
        return "greeting_morning"
    if 12 <= h < 18:
        return "greeting_afternoon"
    if 18 <= h < 23:
        return "greeting_evening"
    return "greeting_night"


def player_supports_async(player) -> bool:
    """区分真实支持 play_async 的播放器与仅用于旧同步测试的裸 unittest.mock.Mock。"""
    if player is None:
        return False
    if callable(getattr(type(player), "play_async", None)):
        return True
    inst_dict = getattr(player, "__dict__", None)
    if isinstance(inst_dict, dict) and callable(inst_dict.get("play_async")):
        return True
    mock_methods = getattr(player, "_mock_methods", None)
    if mock_methods is not None and "play_async" in mock_methods:
        return True
    return False


def estimate_audio_duration(path) -> float:
    """按文件字节大小保守估算语音时长（秒），用于异步播放启动瞬间的乐观口型时钟。"""
    try:
        file_size = Path(path).stat().st_size
    except OSError:
        return 2.5
    if file_size <= 0:
        return 1.2
    return max(1.2, min(12.0, file_size / 10000.0))


def _stop_competing_singing_audio(controller) -> None:
    """开播语音前立即暂停轻声清唱，并温和避让正在播放的本地翻唱，防止叠音。"""
    scene_mgr = getattr(controller, "scene_manager", None)
    stop_hum = getattr(scene_mgr, "stop_singing_audio", None) if scene_mgr is not None else None
    if callable(stop_hum):
        stop_hum()
    elif getattr(controller, "singing_audio", None) is not None:
        controller.singing_audio.stop()

    music = getattr(controller, "music", None)
    is_cover_playing = getattr(music, "is_local_cover_playing", None) if music is not None else None
    stop_cover = getattr(music, "stop_local_cover", None) if music is not None else None
    if callable(is_cover_playing) and callable(stop_cover):
        try:
            if is_cover_playing() is True:
                stop_cover(keep_paused=True)
        except TypeError:
            try:
                stop_cover()
            except Exception as exc:
                log_exception_throttled(
                    "voice_text_and_pack",
                    "stop_cover_noarg",
                    exc,
                    context="语音开播前无参暂停本地翻唱失败",
                    interval=60.0,
                )
        except Exception as exc:
            log_exception_throttled(
                "voice_text_and_pack",
                "stop_cover",
                exc,
                context="语音开播前避让暂停本地翻唱失败",
                interval=60.0,
            )


def play_controller_voice(
    controller,
    path,
    *,
    allow_in_focus: bool = False,
    allow_in_sing: bool = False,
    force_preview: bool = False,
    user_initiated: bool = False,
    volume: int | None = None,
    clock=time.monotonic,
    player_factory=None,
) -> float:
    """统一的控制器语音播放入口：优先非阻塞 play_async + 单调令牌精确回写，向下兼容旧同步 .play()。"""
    mode = controller.active_mode
    allowed = (
        force_preview
        or mode == "normal"
        or (mode == "focus" and allow_in_focus)
        or (mode == "sing" and allow_in_sing)
    )
    if controller.closing or not allowed:
        return 0.0
    if not force_preview and not user_initiated:
        if is_audio_suppressed(build_dnd_snapshot(controller)):
            return 0.0
    vol = max(0, min(100, int(controller.store.settings.get("volume", 65) if volume is None else volume)))
    if vol <= 0:
        return 0.0

    _stop_competing_singing_audio(controller)

    if controller.player is None:
        if callable(player_factory):
            controller.player = player_factory()
        else:
            import native
            controller.player = native.VoicePlayer()
    player: Any = controller.player
    controller._last_voice_volume = vol
    token = _voice_play_token(controller) + 1
    controller._voice_play_token = token
    silent_fail = bool(allow_in_focus or allow_in_sing or force_preview)

    if player_supports_async(controller.player):
        est = estimate_audio_duration(path)
        controller.voice_until = clock() + est
        vm = getattr(controller, "voice_manager", None)
        if vm is not None and hasattr(vm, "_register_voice_play_meta"):
            vm._register_voice_play_meta(token, est, clock)

        def _on_result(ok: bool, dur: float) -> None:
            if vm is not None and hasattr(vm, "_emit_voice_play_done"):
                vm._emit_voice_play_done(token, bool(ok), float(dur or 0.0), silent_fail)
                return
            from PySide6.QtCore import QTimer

            def _apply_fallback():
                if controller.closing or token != controller._voice_play_token:
                    return
                if ok:
                    real_dur = float(dur or 0.0)
                    controller.voice_until = clock() + (real_dur if real_dur > 0 else est)
                else:
                    controller.voice_until = 0.0
                    if not silent_fail:
                        controller.panel.status.setText("文字已收到；Windows 暂时无法播放这条语音。")

            try:
                QTimer.singleShot(0, controller, _apply_fallback)
            except TypeError:
                QTimer.singleShot(0, _apply_fallback)

        try:
            enqueued = bool(player.play_async(path, vol, on_result=_on_result))
        except TypeError:
            enqueued = bool(player.play_async(path, vol))
        if enqueued:
            return est
        if token == controller._voice_play_token:
            controller.voice_until = 0.0
            if not silent_fail:
                controller.panel.status.setText("文字已收到；Windows 暂时无法播放这条语音。")
        return 0.0

    # 无 play_async 的旧版或同步测试替身：保持 100% 同步兼容
    play_sync = getattr(controller.player, "play", None)
    if not callable(play_sync):
        return 0.0
    if play_sync(path, vol):
        dur_fn = getattr(controller.player, "duration_seconds", None)
        raw_dur = dur_fn() if callable(dur_fn) else estimate_audio_duration(path)
        duration = float(raw_dur) if isinstance(raw_dur, (int, float)) else estimate_audio_duration(path)
        controller.voice_until = clock() + duration
        return duration
    controller.voice_until = 0.0
    if not silent_fail:
        controller.panel.status.setText("文字已收到；Windows 暂时无法播放这条语音。")
    return 0.0


def enqueue_controller_voice_stream(
    controller,
    path,
    *,
    stream_gen: int | None = None,
    user_initiated: bool = False,
    volume: int | None = None,
    clock=time.monotonic,
    player_factory=None,
) -> int | bool:
    """流式分句连播统一入队入口：优先走原生无间断队列 begin_stream/enqueue_file，旧播放器优雅回退 play_voice。"""
    if _is_controller_closing(controller) or _controller_active_mode(controller) != "normal":
        return False
    if not user_initiated and is_audio_suppressed(build_dnd_snapshot(controller)):
        return False
    settings = controller_settings(controller)
    raw_vol = settings.get("volume", 65) if volume is None else volume
    try:
        vol = max(0, min(100, int(raw_vol)))
    except (TypeError, ValueError):
        vol = 65
    if vol <= 0:
        return False

    _stop_competing_singing_audio(controller)

    if getattr(controller, "player", None) is None:
        if callable(player_factory):
            controller.player = player_factory()
        else:
            import native
            controller.player = native.VoicePlayer()

    player: Any = controller.player
    controller._last_voice_volume = vol

    from speech_pipeline import has_real_method

    if has_real_method(player, "enqueue_file"):
        eff_gen = stream_gen
        if eff_gen is None and has_real_method(player, "begin_stream"):
            try:
                eff_gen = player.begin_stream(volume=vol)
            except TypeError:
                eff_gen = player.begin_stream(vol)
            controller._voice_play_token = _voice_play_token(controller) + 1
        est = estimate_audio_duration(path)
        now_ts = float(clock())
        cur_until = float(getattr(controller, "voice_until", 0.0) or 0.0)
        controller.voice_until = max(cur_until, now_ts) + est
        try:
            ok = bool(player.enqueue_file(str(path), vol, gen=eff_gen))
        except TypeError:
            ok = bool(player.enqueue_file(str(path), vol))
        if not ok:
            return False
        if isinstance(eff_gen, int) and not isinstance(eff_gen, bool) and eff_gen > 0:
            return eff_gen
        return True

    play_fn = _controller_play_voice_fn(controller)
    if play_fn is not None:
        try:
            res = play_fn(str(path), volume=vol)
        except TypeError:
            res = play_fn(str(path))
        if isinstance(res, bool):
            return res
        if isinstance(res, (int, float)):
            return res > 0
        return True
    return bool(play_controller_voice(controller, path, volume=vol, clock=clock, player_factory=player_factory))


def dispatch_controller_play(
    controller,
    path: str,
    *,
    allow_in_focus: bool = False,
    allow_in_sing: bool = False,
    force_preview: bool = False,
    user_initiated: bool = False,
    volume: int | None = None,
) -> bool:
    """按控制器 play_voice 实际签名自适应转发参数，兼容旧版单参测试替身。"""
    play_fn = _controller_play_voice_fn(controller)
    if play_fn is None:
        return False
    kwargs: dict = {}
    try:
        sig = inspect.signature(play_fn)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_var_kw or "allow_in_focus" in params:
            kwargs["allow_in_focus"] = allow_in_focus
        if has_var_kw or "allow_in_sing" in params:
            kwargs["allow_in_sing"] = allow_in_sing
        if has_var_kw or "force_preview" in params:
            kwargs["force_preview"] = force_preview
        if user_initiated and (has_var_kw or "user_initiated" in params):
            kwargs["user_initiated"] = user_initiated
        if volume is not None and (has_var_kw or "volume" in params):
            kwargs["volume"] = int(volume)
    except (TypeError, ValueError):
        kwargs = {}

    res = play_fn(str(path), **kwargs)
    if isinstance(res, bool):
        return res
    if res is None:
        return True
    if isinstance(res, (int, float)):
        return res > 0
    return bool(res)


def prune_tts_cache(cache_dir: Path, *, max_files: int = _MAX_CACHE_FILES) -> None:
    """按 mtime 顺序淘汰超出上限的临时 TTS 音频缓存文件，容忍并发删除导致的 FileNotFoundError。"""
    try:
        candidates = list(cache_dir.iterdir())
    except OSError:
        return
    stamped: list[tuple[int, str, Path]] = []
    for p in candidates:
        if p.suffix.lower() not in (".wav", ".mp3"):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        stamped.append((st.st_mtime_ns, p.name, p))
    if len(stamped) <= max_files:
        return
    stamped.sort(key=lambda item: (item[0], item[1]))
    for _mtime, _name, stale in stamped[: len(stamped) - max_files]:
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            pass


class VoicePackCatalog:
    """离线内置语音包索引，自动过滤缺失文件并避免同分类连续重复抽取。"""

    def __init__(self, pack_dir: Path | str):
        self.pack_dir = Path(pack_dir)
        self._by_category: dict[str, list[dict]] = {}
        self._last_picked: dict[str, str] = {}
        self._last_any_id: str | None = None
        self._load()

    def _load(self) -> None:
        manifest_path = self.pack_dir / "manifest.json"
        if not manifest_path.is_file():
            return
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError):
            return

        records: list[tuple[str | None, dict]] = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    records.append((None, item))
        elif isinstance(raw, dict):
            clips = None
            for list_key in ("clips", "items", "entries"):
                if isinstance(raw.get(list_key), list):
                    clips = raw[list_key]
                    break
            if clips is not None:
                for item in clips:
                    if isinstance(item, dict):
                        records.append((None, item))
            else:
                raw_cats = raw.get("categories")
                source_map = raw_cats if isinstance(raw_cats, dict) else raw
                for cat_key, val in source_map.items():
                    if isinstance(val, list):
                        for item in val:
                            if isinstance(item, dict):
                                records.append((str(cat_key), item))

        for fallback_cat, item in records:
            category = str(item.get("category") or fallback_cat or "").strip()
            rel = item.get("file") or item.get("path") or item.get("filename") or item.get("rel_path")
            if not category or not isinstance(rel, str) or not rel.strip():
                continue
            candidate = Path(rel)
            abs_path = candidate if candidate.is_absolute() else (self.pack_dir / candidate)
            try:
                abs_path = abs_path.resolve()
            except OSError:
                continue
            if not abs_path.is_file():
                continue
            try:
                duration_s = float(item.get("duration_s", item.get("duration", 0.0)) or 0.0)
                if not math.isfinite(duration_s) or duration_s < 0:
                    duration_s = 0.0
            except (TypeError, ValueError):
                duration_s = 0.0
            clip_id = str(item.get("id") or abs_path.stem).strip() or abs_path.stem
            entry = {
                "id": clip_id,
                "category": category,
                "text": str(item.get("text") or ""),
                "duration_s": duration_s,
                "abs_path": abs_path,
            }
            self._by_category.setdefault(category, []).append(entry)

    def has_clips(self, category: str | None = None) -> bool:
        if category is None:
            return bool(self._by_category)
        return bool(self._by_category.get(category))

    def categories(self) -> tuple[str, ...]:
        return tuple(self._by_category.keys())

    def pick(self, category: str, *, rng=None) -> dict | None:
        items = self._by_category.get(category)
        if not items:
            return None
        candidates = items
        if len(items) >= 2:
            last_id = self._last_picked.get(category)
            if last_id is not None:
                filtered = [item for item in items if item["id"] != last_id]
                if filtered:
                    candidates = filtered
        chooser = rng if rng is not None else random
        picked = chooser.choice(candidates)
        self._last_picked[category] = picked["id"]
        return dict(picked)

    def pick_any(self, *, rng=None) -> dict | None:
        preferred: list[dict] = []
        for cat in _PREVIEW_PREFERRED_CATEGORIES:
            preferred.extend(self._by_category.get(cat, ()))
        pool = preferred
        if not pool:
            pool = [item for items in self._by_category.values() for item in items]
        if not pool:
            return None
        candidates = pool
        if len(pool) >= 2 and self._last_any_id is not None:
            filtered = [item for item in pool if item["id"] != self._last_any_id]
            if filtered:
                candidates = filtered
        chooser = rng if rng is not None else random
        picked = chooser.choice(candidates)
        self._last_any_id = picked["id"]
        return dict(picked)

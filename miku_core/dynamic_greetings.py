# -*- coding: utf-8 -*-
"""轻量周期 AI 脱敏动态问候池（纯标准库，严格零 PySide6 依赖）。

核心安全与体验约束：
- 支持 3 天轻量刷新周期，单次 LLM 调用产出 32–40 条（4 桶各 8–10 条），显著缓解长期陪伴复读；
- 仅向 OpenAI 兼容接口发送严格脱敏主题摘要（季节、近期节气、专注时长区间、歌风氛围、常听曲名与短主题标签），
  绝不发送聊天原文、手账原文、API Key、路径、URL、邮箱、手机号等隐私信息；
- 离线模式 / 非 api 后端 / 无 api_key / 缓存尚在 3 天有效期内 / 24 小时失败冷却期内严格零网络请求；
- 复用 local_service_utils 的禁 3xx 重定向、本机回环免代理与有界读取；
- 原子落盘 data/dynamic_greetings.json（单行 8–32 字、禁换行、禁 Markdown），
  缓存缺失或损坏时 100% 静默降级既有静态问候池。
"""
from __future__ import annotations

from datetime import date, datetime
import http.client
import json
import os
from pathlib import Path
import random
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from miku_core.local_service_utils import (
    is_loopback_url as _is_loopback_url,
    read_bounded,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled
from solar_terms import TERM_NAMES, seasonal_effect
from weekly_letter import (
    _extract_ai_text,
    _has_forbidden_scheme,
    _resolve_chat_endpoint,
    _sanitize_error_message,
    _strip_sensitive_fragments,
    extract_top_keywords,
    period_bounds,
)


CACHE_FILENAME = "dynamic_greetings.json"
CACHE_VERSION = 1
GREETING_BUCKETS: tuple[str, ...] = ("startup", "chat", "return", "break")
MIN_TOTAL_GREETINGS = 8
TARGET_MIN_GREETINGS = 32
MAX_TOTAL_GREETINGS = 40
MAX_LINES_PER_BUCKET = 10
MIN_LINE_CHARS = 8
MAX_LINE_CHARS = 32
REFRESH_CYCLE_DAYS = 3
REFRESH_CYCLE_SECONDS = REFRESH_CYCLE_DAYS * 24 * 3600
FAILURE_COOLDOWN_SECONDS = 24 * 3600
MAX_AI_RESPONSE_BYTES = 256 * 1024
_RE_SAFE_TOPIC_TAG = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9]{2,8}$")

_ORIG_URLOPEN = urllib.request.urlopen
_ORIG_BUILD_OPENER = urllib.request.build_opener

_SEASON_BY_MONTH: dict[int, str] = {
    12: "冬", 1: "冬", 2: "冬",
    3: "春", 4: "春", 5: "春",
    6: "夏", 7: "夏", 8: "夏",
    9: "秋", 10: "秋", 11: "秋",
}
_VALID_TERM_NAMES: frozenset[str] = frozenset(TERM_NAMES.values())

# 严格拦截任何 Markdown 语法与控制字符
_RE_MARKDOWN = re.compile(
    r"(?:```|~~~|`|\*\*|__|~~|\[[^\]]+\]\([^)]+\)|^\s{0,3}(?:#{1,6}\s|[-*+]\s|>\s|\d+\.\s))",
    re.MULTILINE,
)

# 纯本地歌风归纳规则（绝不透传原始私有曲名或路径）
_MUSIC_VIBE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("轻快电子与葱色旋律", ("miku", "初音", "vocaloid", "world is mine", "千本樱", "tell your world", "melt", "电音", "电子", "未来")),
    ("温柔抒情慢歌", ("夜", "月", "雨", "风", "星", "晚安", "温柔", "慢", "钢琴", "piano", "ballad", "acoustic")),
    ("清雅古风民乐", ("花", "雪", "梅", "竹", "春", "秋", "山", "水", "古风", "笛", "筝", "弦", "诗")),
    ("轻盈治愈纯音乐", ("lofi", "lo-fi", "bgm", "ost", "纯音乐", "轻音乐", "咖啡", "雨声", "study", "focus")),
)


def _coerce_now(now=None) -> datetime:
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day, 12, 0, 0)
    if isinstance(now, str) and now.strip():
        try:
            return datetime.fromisoformat(now.strip().replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    return datetime.now()


def _atomic_write_json(path: Path, payload: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _focus_band_label(focus_minutes: int) -> str:
    try:
        mins = max(0, int(focus_minutes or 0))
    except (TypeError, ValueError):
        mins = 0
    if mins <= 0:
        return "轻松随缘"
    if mins < 60:
        return "初试专注（不足1小时）"
    if mins < 180:
        return "稳步沉淀（1–3小时）"
    if mins < 600:
        return "沉心耕耘（3–10小时）"
    return "长久潜心（10小时以上）"


def _infer_music_vibe(songs=(), explicit_vibe: str = "") -> str:
    """将曲目或歌风提示归纳为无隐私风险的抽象歌风标签。"""
    raw_vibe = _strip_sensitive_fragments(str(explicit_vibe or ""))
    clean_vibe = "".join(ch for ch in raw_vibe if "\u4e00" <= ch <= "\u9fff")
    if 2 <= len(clean_vibe) <= 10:
        return clean_vibe

    joined_parts: list[str] = []
    for item in songs or ():
        if isinstance(item, dict):
            val = str(item.get("title") or item.get("genre") or "")
        elif isinstance(item, (list, tuple)) and item:
            val = str(item[0] or "")
        else:
            val = str(item or "")
        safe = _strip_sensitive_fragments(val)
        if safe:
            joined_parts.append(safe.casefold())
    if not joined_parts:
        return "清新舒缓日常"

    blob = " ".join(joined_parts)
    best_label = "清新舒缓日常"
    best_hits = 0
    for label, tokens in _MUSIC_VIBE_RULES:
        hits = sum(1 for tok in tokens if tok in blob)
        if hits > best_hits:
            best_hits = hits
            best_label = label
    return best_label


def _sanitize_term_label(solar_term: str, ref_wall: datetime) -> str:
    raw = _strip_sensitive_fragments(str(solar_term or "")).strip()
    if raw in _VALID_TERM_NAMES:
        return raw
    if raw in TERM_NAMES:
        return TERM_NAMES[raw]
    live = seasonal_effect(ref_wall, within_days=14)
    if live and live in TERM_NAMES:
        return TERM_NAMES[live]
    return ""


def _sanitize_keywords(keywords=(), fallback_texts=(), *, limit: int = 4) -> list[str]:
    """仅保留经脱敏清洗后的纯中文 2–4 字无敏高频主题词，绝不透传原句或敏感片段。"""
    cap = max(0, int(limit))
    if cap <= 0:
        return []
    out: list[str] = []
    for raw in keywords or ():
        cleaned = _strip_sensitive_fragments(str(raw or ""))
        if not cleaned:
            continue
        # 若整条被剥离后只剩碎片或原含明显代码/路径特征，再走分词白名单筛选
        only_cn = "".join(ch for ch in cleaned if "\u4e00" <= ch <= "\u9fff")
        if 2 <= len(only_cn) <= 4 and only_cn == cleaned.strip():
            extracted = extract_top_keywords([only_cn], limit=1)
            for kw in extracted:
                if kw not in out:
                    out.append(kw)
        else:
            for kw in extract_top_keywords([cleaned], limit=2):
                if kw not in out:
                    out.append(kw)
        if len(out) >= cap:
            return out[:cap]

    if len(out) < cap and fallback_texts:
        for kw in extract_top_keywords(fallback_texts, limit=cap):
            if kw not in out:
                out.append(kw)
            if len(out) >= cap:
                break
    return out[:cap]


def _sanitize_song_title(top_song: str) -> str:
    """脱敏清洗单个常听曲名：剥离路径/URL/密钥/PII 与 Markdown，绝不透传私密片段。"""
    raw = str(top_song or "").strip()
    if not raw or "\n" in raw or "\r" in raw:
        return ""
    if _RE_MARKDOWN.search(raw):
        return ""
    stripped = _strip_sensitive_fragments(raw)
    normalized = " ".join(raw.split())
    if not stripped or stripped != normalized:
        return ""
    clean = stripped.strip('"\'“”‘’「」《》 ')
    if not clean or len(clean) > 28:
        return ""
    return clean


def _sanitize_memory_topics(memory_topics=(), *, limit: int = 6) -> list[str]:
    """严格白名单清洗短主题标签（仅允许 2–8 字紧凑短标签，严禁透传任何用户原话或敏感片段）。"""
    cap = max(0, int(limit))
    if cap <= 0:
        return []
    out: list[str] = []
    for raw in memory_topics or ():
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text or len(text) > 10 or "\n" in text or "\r" in text:
            continue
        stripped = _strip_sensitive_fragments(text)
        if stripped != " ".join(text.split()):
            continue
        if not _RE_SAFE_TOPIC_TAG.match(stripped) or stripped.isdigit():
            continue
        if stripped not in out:
            out.append(stripped)
            if len(out) >= cap:
                break
    return out


def build_sanitized_greeting_context(
    *,
    now=None,
    solar_term: str = "",
    focus_minutes: int = 0,
    songs=(),
    music_vibe: str = "",
    keywords=(),
    raw_texts=(),
    top_song: str = "",
    memory_topics: tuple[str, ...] | list[str] = (),
) -> dict:
    """构造严格白名单脱敏主题摘要，供动态问候生成使用（绝不含聊天原文、手账原文或 API Key）。"""
    wall = _coerce_now(now)
    week_key, _, _ = period_bounds("week", wall)
    season = _SEASON_BY_MONTH.get(wall.month, "冬")
    safe_term = _sanitize_term_label(solar_term, wall)
    safe_vibe = _infer_music_vibe(songs=songs, explicit_vibe=music_vibe)
    safe_keywords = _sanitize_keywords(keywords, raw_texts, limit=4)
    safe_top_song = _sanitize_song_title(top_song)
    safe_topics = _sanitize_memory_topics(memory_topics, limit=6)
    return {
        "week_key": week_key,
        "season": season,
        "solar_term": safe_term or "无特定交节",
        "focus_band": _focus_band_label(focus_minutes),
        "music_vibe": safe_vibe,
        "keywords": safe_keywords,
        "top_song": safe_top_song,
        "memory_topics": safe_topics,
    }


def sanitize_greeting_line(line: str) -> str:
    """校验单条动态问候语：单行、无换行、无 Markdown、无敏感信息、严格 8–32 字。"""
    if not isinstance(line, str):
        return ""
    if "\n" in line or "\r" in line:
        return ""
    raw = line.strip()
    if not raw:
        return ""
    if _RE_MARKDOWN.search(raw):
        return ""
    if any(ord(ch) < 32 for ch in raw):
        return ""
    # 严禁残余 URL/路径/密钥/邮箱/手机号/用户名形态
    stripped = _strip_sensitive_fragments(raw)
    normalized_raw = " ".join(raw.split())
    if stripped != normalized_raw:
        return ""
    clean = stripped.strip('"\'“”‘’「」 ')
    if not (MIN_LINE_CHARS <= len(clean) <= MAX_LINE_CHARS):
        return ""
    return clean


def _validate_items_dict(raw_items) -> dict[str, list[str]]:
    """校验并规整 4 桶动态问候字典，全局去重且裁剪至 8–40 条（每桶最多 10 条）；不足 8 条返回空字典。"""
    if not isinstance(raw_items, dict):
        return {}
    buckets: dict[str, list[str]] = {k: [] for k in GREETING_BUCKETS}
    seen: set[str] = set()
    for bucket in GREETING_BUCKETS:
        seq = raw_items.get(bucket)
        if not isinstance(seq, (list, tuple)):
            continue
        for cand in seq:
            clean = sanitize_greeting_line(cand) if isinstance(cand, str) else ""
            if clean and clean not in seen:
                seen.add(clean)
                buckets[bucket].append(clean)
                if len(buckets[bucket]) >= MAX_LINES_PER_BUCKET:
                    break

    # 裁剪至最多 MAX_TOTAL_GREETINGS（40 条），轮询保留各桶均衡
    total = sum(len(v) for v in buckets.values())
    if total > MAX_TOTAL_GREETINGS:
        trimmed: dict[str, list[str]] = {k: [] for k in GREETING_BUCKETS}
        count = 0
        for idx in range(MAX_LINES_PER_BUCKET):
            for bucket in GREETING_BUCKETS:
                if count >= MAX_TOTAL_GREETINGS:
                    break
                if idx < len(buckets[bucket]):
                    trimmed[bucket].append(buckets[bucket][idx])
                    count += 1
        buckets = trimmed
        total = count

    if total < MIN_TOTAL_GREETINGS:
        return {}
    return buckets


def _parse_ai_greetings_json(raw_text: str) -> dict[str, list[str]]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    # 若模型外层包裹了 ```json ... ``` 仅解包 JSON 文本本身，逐条仍严禁 Markdown
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    parsed = None
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if 0 <= start < end:
            try:
                parsed = json.loads(text[start : end + 1])
            except ValueError:
                parsed = None
    if not isinstance(parsed, dict):
        return {}
    candidate = parsed.get("items") if isinstance(parsed.get("items"), dict) else parsed
    return _validate_items_dict(candidate)


def _read_raw_cache(cache_path: Path) -> dict:
    if not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def cache_file_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / CACHE_FILENAME


def _parse_iso_dt(raw: object) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _is_cache_fresh(raw_cache: dict, wall: datetime, *, max_age_seconds: int = REFRESH_CYCLE_SECONDS) -> bool:
    """判定缓存是否处于轻量刷新有效期内（优先按 generated_at 计算 3 天周期，缺时间戳时回退 ISO 周键）。"""
    gen_dt = _parse_iso_dt(raw_cache.get("generated_at"))
    if gen_dt is not None:
        delta = (wall - gen_dt).total_seconds()
        return 0.0 <= delta < float(max_age_seconds)
    cur_week, _, _ = period_bounds("week", wall)
    return str(raw_cache.get("week_key") or "").strip() == cur_week


def load_cached_greetings(
    data_dir: str | Path,
    *,
    now=None,
    require_current_week: bool = True,
) -> dict[str, list[str]]:
    """安全读取本地缓存的动态问候池；文件缺失、损坏或过期时静默返回空字典。"""
    raw = _read_raw_cache(cache_file_path(data_dir))
    if not raw or raw.get("version") != CACHE_VERSION:
        return {}
    week_key = str(raw.get("week_key") or "").strip()
    if not week_key:
        return {}
    if require_current_week:
        wall = _coerce_now(now)
        cur_week, _, _ = period_bounds("week", wall)
        gen_dt = _parse_iso_dt(raw.get("generated_at"))
        if gen_dt is not None:
            age_sec = (wall - gen_dt).total_seconds()
            if not (0.0 <= age_sec < 7 * 24 * 3600):
                return {}
            if week_key != cur_week and age_sec >= REFRESH_CYCLE_SECONDS:
                return {}
        elif week_key != cur_week:
            return {}
    return _validate_items_dict(raw.get("items"))


def is_in_failure_cooldown(raw_cache: dict, *, now=None) -> bool:
    if not isinstance(raw_cache, dict):
        return False
    failed_raw = str(raw_cache.get("last_failed_at") or "").strip()
    if not failed_raw:
        return False
    try:
        failed_dt = datetime.fromisoformat(failed_raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return False
    delta = (_coerce_now(now) - failed_dt).total_seconds()
    return 0.0 <= delta < FAILURE_COOLDOWN_SECONDS


def should_refresh_greetings(
    data_dir: str | Path,
    settings: dict | None,
    *,
    offline: bool = False,
    now=None,
) -> tuple[bool, str]:
    """严格判定是否允许发起周频 AI 生成；不符合任一条件均返回 (False, reason) 且保证零网络请求。"""
    cfg = settings if isinstance(settings, dict) else {}
    if offline or bool(cfg.get("offline", False)):
        return False, "offline"
    if cfg.get("dynamic_greetings_enabled") is False:
        return False, "disabled"
    backend = str(cfg.get("backend") or "").strip().lower()
    if backend != "api":
        return False, "non_api_backend"
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key or api_key.startswith("dpapi:"):
        return False, "missing_api_key"
    raw_url = str(cfg.get("api_base_url") or "").strip()
    if not raw_url or _has_forbidden_scheme(raw_url):
        return False, "invalid_api_url"
    endpoint = _resolve_chat_endpoint(raw_url)
    if not endpoint:
        return False, "invalid_api_url"
    scheme = urllib.parse.urlparse(endpoint).scheme.lower()
    if scheme == "http" and not _is_loopback_url(endpoint):
        return False, "insecure_http_with_key"

    wall = _coerce_now(now)
    raw_cache = _read_raw_cache(cache_file_path(data_dir))
    if raw_cache.get("version") == CACHE_VERSION:
        if _validate_items_dict(raw_cache.get("items")) and _is_cache_fresh(raw_cache, wall):
            return False, "cached_fresh"
        if is_in_failure_cooldown(raw_cache, now=wall):
            return False, "cooldown_24h"
    return True, "ready"


def _record_failure_cooldown(cache_path: Path, wall: datetime, existing_raw: dict) -> None:
    payload = {
        "version": CACHE_VERSION,
        "week_key": str(existing_raw.get("week_key") or "") if isinstance(existing_raw, dict) else "",
        "generated_at": str(existing_raw.get("generated_at") or "") if isinstance(existing_raw, dict) else "",
        "last_failed_at": wall.isoformat(timespec="seconds"),
        "items": _validate_items_dict(existing_raw.get("items")) if isinstance(existing_raw, dict) else {},
    }
    try:
        _atomic_write_json(cache_path, payload)
    except OSError:
        pass


def _open_http_local_aware(req: urllib.request.Request, *, timeout: float):
    return urlopen_local_aware(
        req,
        timeout=timeout,
        urllib_mod=urllib.request,
        orig_urlopen=_ORIG_URLOPEN,
        orig_build_opener=_ORIG_BUILD_OPENER,
        allow_dot_local=True,
    )


def refresh_dynamic_greetings(
    data_dir: str | Path,
    settings: dict | None,
    *,
    offline: bool = False,
    now=None,
    solar_term: str = "",
    focus_minutes: int = 0,
    songs=(),
    music_vibe: str = "",
    keywords=(),
    raw_texts=(),
    top_song: str = "",
    memory_topics: tuple[str, ...] | list[str] = (),
    timeout: float = 15.0,
) -> dict[str, list[str]]:
    """按 3 天轻量刷新周期生成或读取本地脱敏动态问候池（单次调用 32–40 条）；异常时零崩溃并静默降级。"""
    wall = _coerce_now(now)
    cpath = cache_file_path(data_dir)
    allowed, reason = should_refresh_greetings(data_dir, settings, offline=offline, now=wall)
    if not allowed:
        if reason in ("cached_fresh", "cached_this_week"):
            return load_cached_greetings(data_dir, now=wall, require_current_week=True)
        return {}

    cfg = settings if isinstance(settings, dict) else {}
    api_key = str(cfg.get("api_key") or "").strip()
    api_model = str(cfg.get("api_model") or "").strip() or "default"
    endpoint = _resolve_chat_endpoint(str(cfg.get("api_base_url") or "").strip())
    if not endpoint:
        return {}

    context_summary = build_sanitized_greeting_context(
        now=wall,
        solar_term=solar_term,
        focus_minutes=focus_minutes,
        songs=songs,
        music_vibe=music_vibe,
        keywords=keywords,
        raw_texts=raw_texts,
        top_song=top_song,
        memory_topics=memory_topics,
    )
    existing_raw = _read_raw_cache(cpath)

    system_prompt = (
        "你是初音未来（Miku），正在为桌面陪伴准备近几日的一批温柔日常短句。"
        "严格仅返回合法 JSON 对象，格式为 "
        '{"startup":[...],"chat":[...],"return":[...],"break":[...]}。'
        "四个数组合计 32 到 40 条（每组 8 到 10 条），句式与意象彼此错开、避免重复。"
        "每条 8 到 32 个简体中文字符，单行无换行，严禁 Markdown 符号、编号或网址。"
        "若摘要里提供了 top_song 或 memory_topics，仅在其中 2 到 3 条里极其自然轻柔地化用，"
        "风格轻快克制、自然真诚，不猜测屏幕内容，不催促回复。"
    )
    user_prompt = (
        "请基于以下脱敏后的时令、歌风与陪伴氛围摘要生成动态问候池 JSON：\n"
        + json.dumps(context_summary, ensure_ascii=False)
    )
    req_body = {
        "model": api_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.82,
        "max_tokens": 1500,
        "stream": False,
    }
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": "MikuDesktop/3.3",
        "Authorization": f"Bearer {api_key}",
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    resp = None
    try:
        resp = _open_http_local_aware(req, timeout=max(2.0, float(timeout)))
        raw_bytes = read_bounded(
            resp,
            MAX_AI_RESPONSE_BYTES,
            raise_on_overflow=True,
            err_cls=RuntimeError,
            label="动态问候 AI 响应",
        )
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff"))
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
    ) as exc:
        safe_reason = _sanitize_error_message(str(getattr(exc, "reason", exc)), api_key)
        log_exception_throttled(
            "dynamic_greetings",
            type(exc).__name__,
            safe_reason[:120],
            context="周频动态问候池生成失败，已进入 24 小时冷却并降级静态池",
        )
        _record_failure_cooldown(cpath, wall, existing_raw)
        return {}
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception as exc:
                log_exception_throttled(
                    "dynamic_greetings",
                    "resp_close",
                    exc,
                    context="关闭动态问候 HTTP 响应失败",
                    interval=60.0,
                )

    ai_text = _extract_ai_text(payload)
    items = _parse_ai_greetings_json(ai_text)
    if not items:
        _record_failure_cooldown(cpath, wall, existing_raw)
        return {}

    cache_payload = {
        "version": CACHE_VERSION,
        "week_key": context_summary["week_key"],
        "generated_at": wall.isoformat(timespec="seconds"),
        "last_failed_at": "",
        "items": items,
    }
    try:
        _atomic_write_json(cpath, cache_payload)
    except OSError:
        pass
    return items


def extract_bucket_lines(dynamic_greetings, bucket: str) -> list[str]:
    """从动态问候池（支持 dict / 完整缓存对象 / 列表）中提取指定桶的合法单行问候列表。"""
    if not dynamic_greetings:
        return []
    seq = None
    if isinstance(dynamic_greetings, dict):
        if isinstance(dynamic_greetings.get("items"), dict):
            seq = dynamic_greetings["items"].get(bucket)
        else:
            seq = dynamic_greetings.get(bucket)
    elif isinstance(dynamic_greetings, (list, tuple)):
        seq = dynamic_greetings
    if not isinstance(seq, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in seq:
        clean = sanitize_greeting_line(item) if isinstance(item, str) else ""
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def pick_blended_greeting(
    static_pool,
    dynamic_greetings=None,
    *,
    bucket: str = "",
    last_text: str = "",
    recent=(),
    rng=None,
    dynamic_ratio: float = 0.5,
) -> str:
    """将动态问候池与既有静态池 50/50 混合抽取并去重；动态池为空时零额外 RNG 消耗直走静态池。"""
    chooser = rng if rng is not None else random
    static_all = [str(s) for s in (static_pool or ()) if isinstance(s, str) and s]
    exclude: set[str] = set()
    if last_text:
        exclude.add(str(last_text))
    for item in recent or ():
        if item:
            exclude.add(str(item))

    dyn_all = extract_bucket_lines(dynamic_greetings, bucket) if bucket else (
        extract_bucket_lines(dynamic_greetings, "startup")
        if isinstance(dynamic_greetings, dict)
        else extract_bucket_lines(dynamic_greetings, "")
    )
    # 过滤掉与静态池完全相同的重复句
    static_set = set(static_all)
    dyn_unique = [d for d in dyn_all if d not in static_set]

    if not dyn_unique:
        pool = [s for s in static_all if s not in exclude] or static_all
        return chooser.choice(pool) if pool else ""

    static_fresh = [s for s in static_all if s not in exclude]
    dyn_fresh = [d for d in dyn_unique if d not in exclude]

    ratio = max(0.0, min(1.0, float(dynamic_ratio)))
    prefer_dynamic = chooser.random() < ratio

    if prefer_dynamic:
        if dyn_fresh:
            return chooser.choice(dyn_fresh)
        if static_fresh:
            return chooser.choice(static_fresh)
        return chooser.choice(dyn_unique)
    if static_fresh:
        return chooser.choice(static_fresh)
    if dyn_fresh:
        return chooser.choice(dyn_fresh)
    return chooser.choice(static_all or dyn_unique)

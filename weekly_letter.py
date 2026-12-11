"""「花间周记」宣纸小信核心引擎：周期聚合、纯本地中文关键词提取、离线/AI双模式生成与隐私脱敏。"""
from __future__ import annotations

import calendar
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import http.client
import json
import os
from pathlib import Path
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from desktop_memory import DesktopMemory
from miku_core.local_service_utils import (
    NoRedirectHandler as _NoRedirectHandler,
    is_local_url as _is_local_url,
    is_loopback_url as _is_loopback_url,
    read_bounded,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled

MAX_AI_RESPONSE_BYTES = 1024 * 1024

_ORIG_URLOPEN = urllib.request.urlopen
_ORIG_BUILD_OPENER = urllib.request.build_opener

_CN_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")
_CN_MONTHS = (
    "",
    "一月",
    "二月",
    "三月",
    "四月",
    "五月",
    "六月",
    "七月",
    "八月",
    "九月",
    "十月",
    "十一月",
    "十二月",
)
_SEASON_BY_MONTH = {
    12: "冬",
    1: "冬",
    2: "冬",
    3: "春",
    4: "春",
    5: "春",
    6: "夏",
    7: "夏",
    8: "夏",
    9: "秋",
    10: "秋",
    11: "秋",
}
_SEASON_OPENINGS = {
    "春": "春风拂过窗沿，桌角又添了几分新绿",
    "夏": "蝉声与微风漫过屏幕，夏日长昼正暖",
    "秋": "秋露微凉、天色澄明，风里悄悄沾了桂香",
    "冬": "冬日灯火温润，窗外清寒更显案前安稳",
}
_SEASON_CLOSINGS = {
    "春": "愿春风常伴你左右，忙完手头的事记得抬头看一眼窗外的天光。",
    "夏": "天热时别忘了给自己添一杯清凉温水，让眼睛和肩膀都松一口气。",
    "秋": "秋意渐深，早晚记得添衣；不必每刻都排满，留几分空隙给呼吸便很好。",
    "冬": "天寒夜长，案边放一杯热饮，早些歇息；我一直都在桌面这一角陪着你。",
}

# ---- 隐私与污染清洗规则 ----
_RE_FENCED_CODE = re.compile(r"```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)")
_RE_URL = re.compile(
    r"(?i)(?:https?|ftp|file)://[^\s<>\"'，。！？；：）】》]+|(?<![A-Za-z0-9_])www\.[a-z0-9.-]+\.[a-z]{2,}[^\s<>\"']*",
    re.I,
)
_RE_WIN_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z]:[\\/]|\\\\[A-Za-z0-9_.-]+\\)[^\r\n,，。！？；;\"'<>|]+"
)
_RE_POSIX_PATH = re.compile(
    r"(?<![A-Za-z0-9_])/(?:usr|etc|var|opt|home|root|tmp|bin|sbin|lib|dev|proc|sys|mnt|Users|Applications|System|Library|Volumes)(?:/[^\s\"'，。！？；：）】》]*)?"
    r"|(?<![A-Za-z0-9_])/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*"
)
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RE_JWT = re.compile(r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_RE_CN_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_RE_CN_IDCARD = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])")
_RE_IPV4 = re.compile(r"(?<!\d)(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}(?!\d)")
_RE_SECRET_TOKEN = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:"
    r"Bearer\s+[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）]+"
    r"|sk-[A-Za-z0-9_-]{6,}"
    r"|dpapi:[A-Za-z0-9+/=]{6,}"
    r"|gh[pousr]_[A-Za-z0-9]{10,}"
    r"|AIza[0-9A-Za-z_-]{10,}"
    r"|api[_-]?key\s*[:=]\s*[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）]+"
    r")"
)
_RE_PROCESS_OR_FILE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])[A-Za-z0-9_.-]+\.(?:exe|dll|bat|cmd|ps1|sh|msi|sys|py|pyc|json|sqlite3?|db|log|ini|cfg|env|docx?|xlsx?|pptx?|pdf|zip|rar|7z)(?![A-Za-z0-9_])"
)
_RE_LOT_HEADER = re.compile(r"【每日花笺[^】]*】")
_RE_EXPLICIT_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_RE_FORBIDDEN_COMPACT_SCHEME = re.compile(
    r"^(?:file|ftp|ftps|javascript|data|mailto|gopher|ws|wss|ssh|telnet|about):",
    re.I,
)
_RE_THINK_BLOCK = re.compile(r"<(?:think|thought)(?:\s[^>]*)?>[\s\S]*?</(?:think|thought)\s*>", re.I)
_RE_ORPHAN_THINK = re.compile(r"^[\s\S]*?</(?:think|thought)\s*>", re.I)
_RE_BEARER_HEADER = re.compile(r"(?i)(?<![A-Za-z0-9_])(Bearer\s+)[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）]+")
_RE_SK_SECRET = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{4,}")
_RE_DPAPI_SECRET = re.compile(r"(?i)(?<![A-Za-z0-9_])dpapi:[A-Za-z0-9+/=]{4,}")
_RE_AIZA_SECRET = re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{10,}")

# 中文关键词切分虚词边界与停用词表（零第三方分词依赖）
_RE_CN_SPLIT = re.compile(
    r"[^\u4e00-\u9fff]+"
    r"|(?:今天|昨天|前天|明天|后天|大后天|今晚|明晚|明早|今日|明日|上午|下午|中午|晚上|早上|清晨|傍晚|深夜|凌晨|半小时|一小时|半天|整天|最近|这周|本周|上周|下周|这个月|本月|上个月|下个月|每天|每周|每月|每次|平时|一直|刚才|刚刚|以后|以前|之前|之后|现在|目前|顺便|认真|反复|正在|已经|准备|打算|开始|完成|结束|排查|整理|打磨|复盘|真的|非常|特别|比较|稍微|有点|喜欢|喜爱|偏爱|讨厌|记得|记住|忘记|想要|希望|觉得|感觉)"
    r"|[的了是在我你他她它们也都就这那有没不和与及或把被让给到去来着过呢吧呀啊哦嗯吗嘛哈哇哟]+"
)
_STOP_WORDS = frozenset({
    "今天", "昨天", "前天", "明天", "后天", "大后天", "今晚", "明晚", "明早", "今日", "明日",
    "上午", "下午", "中午", "晚上", "早上", "清晨", "傍晚", "深夜", "凌晨", "半小时", "一小时", "半天", "整天",
    "最近", "这周", "本周", "上周", "下周", "这个月", "本月", "上个月", "下个月", "今年", "去年", "明年",
    "每天", "每周", "每月", "每次", "平时", "一直", "刚才", "刚刚", "以后", "以前", "之前", "之后", "现在", "目前",
    "时候", "时间", "地方", "事情", "东西", "问题", "大家", "自己", "别人", "人家", "这里", "那里",
    "一个", "两个", "一些", "很多", "一点", "一下", "一次", "一天", "一起", "一边", "一样", "一般",
    "什么", "怎么", "为什么", "哪里", "多少", "怎样", "如何", "是否",
    "可以", "可能", "应该", "需要", "必须", "想要", "希望", "觉得", "感觉", "认为", "以为", "知道", "发现",
    "喜欢", "喜爱", "偏爱", "讨厌", "习惯", "记得", "记住", "忘记", "约定", "约好", "说好", "计划", "打算", "准备", "决定", "开始", "完成", "结束",
    "因为", "所以", "如果", "假如", "虽然", "但是", "不过", "然而", "而且", "并且", "或者", "还是", "然后", "接着", "另外", "其实", "真的", "确实", "非常", "特别", "比较", "稍微", "有点", "已经", "正在", "终于", "仍然", "就是", "不是", "没有", "不要", "不能", "不会", "不想", "还没", "顺便", "认真", "反复", "排查", "整理", "打磨", "复盘",
    "桌面", "聊天", "手账", "记忆", "手记", "花笺", "每日花笺", "上上签", "初音", "初音未来", "未来", "陪伴", "单曲循环", "单曲", "听歌", "常听",
})
_EDGE_BAD_CHARS = frozenset("的了是在我你他她它也都就这那有没不和与把被让给到去来着过呢吧呀啊哦嗯吗嘛哈哇而且但又再还更才刚却已正将喝练做写看听想里中上下")


_SEASON_ORDER: tuple[str, ...] = ("春", "夏", "秋", "冬")
_DESK_TIER_NAMES: dict[int, str] = {
    1: "青瓷茶盏",
    2: "小葱笔筒",
    3: "桌面小多肉",
    4: "迷你黑胶唱机",
}


def normalize_period_kind(period_kind: str) -> str:
    """规范化信笺周期类型：支持 'week' / 'month' / 'annual'（兼容 'year' 别名）。"""
    token = str(period_kind or "").strip().lower()
    if token == "month":
        return "month"
    if token in ("annual", "year"):
        return "annual"
    return "week"


class WeeklyLetterAIError(RuntimeError):
    """AI 润色失败时抛出的已脱敏友好异常。"""


@dataclass(frozen=True)
class PeriodDigest:
    """单周期脱敏统计摘要，承载离线生成与 AI 润色的唯一事实来源。"""

    period_kind: str
    period_key: str
    start_day: date
    end_day: date
    companion_days: int = 0
    focus_sessions: int = 0
    focus_minutes: int = 0
    todos_done_count: int = 0
    todos_done_titles: tuple[str, ...] = ()
    agenda_events: tuple[str, ...] = ()
    top_songs: tuple[tuple[str, float], ...] = ()
    flowers: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    seasonal_days: tuple[tuple[str, int], ...] = ()
    desk_tier: int = 0
    vinyl_mastered: bool = False
    codex_unlocked: int = 0
    codex_total: int = 0
    favorite_focus_period: str = ""
    all_time_top_song: str = ""
    monthly_imprints: tuple[dict, ...] = ()

    @property
    def has_activity(self) -> bool:
        return bool(
            self.companion_days > 0
            or self.focus_sessions > 0
            or self.focus_minutes > 0
            or self.todos_done_count > 0
            or self.agenda_events
            or self.top_songs
            or self.flowers
            or self.keywords
            or self.codex_unlocked > 0
            or bool(self.monthly_imprints)
            or any(days > 0 for _, days in self.seasonal_days)
        )

    def to_summary_dict(self) -> dict:
        data = {
            "period_kind": self.period_kind,
            "period_key": self.period_key,
            "start_day": self.start_day.isoformat(),
            "end_day": self.end_day.isoformat(),
            "companion_days": int(self.companion_days),
            "focus_sessions": int(self.focus_sessions),
            "focus_minutes": int(self.focus_minutes),
            "todos_done_count": int(self.todos_done_count),
            "todos_done_titles": list(self.todos_done_titles[:5]),
            "agenda_events": list(self.agenda_events[:6]),
            "top_songs": [[title, round(float(sec), 1)] for title, sec in self.top_songs[:3]],
            "flowers": list(self.flowers[:8]),
            "keywords": list(self.keywords[:6]),
        }
        if self.favorite_focus_period:
            data["favorite_focus_period"] = str(self.favorite_focus_period)
        if self.all_time_top_song:
            data["all_time_top_song"] = str(self.all_time_top_song)
        if self.monthly_imprints:
            data["monthly_imprints"] = [dict(item) for item in self.monthly_imprints[:12]]
        if self.period_kind == "annual" or self.seasonal_days or self.desk_tier or self.codex_unlocked:
            data["seasonal_days"] = [[season, int(days)] for season, days in self.seasonal_days]
            data["desk_tier"] = max(0, int(self.desk_tier))
            data["vinyl_mastered"] = bool(self.vinyl_mastered)
            data["codex_unlocked"] = max(0, int(self.codex_unlocked))
            data["codex_total"] = max(0, int(self.codex_total))
        return data

    @classmethod
    def from_summary_dict(cls, data: dict, *, fallback_kind: str = "week", fallback_key: str = "") -> "PeriodDigest":
        raw = data if isinstance(data, dict) else {}
        kind = normalize_period_kind(raw.get("period_kind") or fallback_kind)
        key = str(raw.get("period_key") or fallback_key).strip()
        try:
            start_day = date.fromisoformat(str(raw.get("start_day") or "")[:10])
        except ValueError:
            _, start_day, _ = period_bounds(kind)
        try:
            end_day = date.fromisoformat(str(raw.get("end_day") or "")[:10])
        except ValueError:
            _, _, end_day = period_bounds(kind, start_day)
        if not key:
            key, start_day, end_day = period_bounds(kind, end_day)

        songs_raw = raw.get("top_songs") or []
        songs: list[tuple[str, float]] = []
        for item in songs_raw:
            if isinstance(item, (list, tuple)) and len(item) >= 1:
                title = str(item[0] or "").strip()
                try:
                    sec = float(item[1]) if len(item) >= 2 else 0.0
                except (TypeError, ValueError):
                    sec = 0.0
                if title:
                    songs.append((title, sec))
            elif isinstance(item, str) and item.strip():
                songs.append((item.strip(), 0.0))

        seasonal_raw = raw.get("seasonal_days")
        seasonal_pairs: list[tuple[str, int]] = []
        if isinstance(seasonal_raw, dict):
            for s in _SEASON_ORDER:
                if s in seasonal_raw:
                    try:
                        seasonal_pairs.append((s, max(0, int(seasonal_raw.get(s) or 0))))
                    except (TypeError, ValueError):
                        pass
        elif isinstance(seasonal_raw, (list, tuple)):
            for item in seasonal_raw:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    sname = str(item[0] or "").strip()
                    if sname in _SEASON_ORDER:
                        try:
                            seasonal_pairs.append((sname, max(0, int(item[1] or 0))))
                        except (TypeError, ValueError):
                            pass

        imprints_raw = raw.get("monthly_imprints") or ()
        clean_imprints: list[dict] = []
        if isinstance(imprints_raw, (list, tuple)):
            for item in imprints_raw[:12]:
                if isinstance(item, dict) and str(item.get("month_key") or "").strip():
                    clean_imprints.append({
                        "month_key": str(item.get("month_key") or "").strip()[:10],
                        "companion_days": max(0, int(item.get("companion_days") or 0)),
                        "focus_minutes": max(0, int(item.get("focus_minutes") or 0)),
                        "favorite_focus_period": str(item.get("favorite_focus_period") or "").strip()[:16],
                        "top_song": str(item.get("top_song") or "").strip()[:34],
                    })

        return cls(
            period_kind=kind,
            period_key=key,
            start_day=start_day,
            end_day=end_day,
            companion_days=max(0, int(raw.get("companion_days") or 0)),
            focus_sessions=max(0, int(raw.get("focus_sessions") or 0)),
            focus_minutes=max(0, int(raw.get("focus_minutes") or 0)),
            todos_done_count=max(0, int(raw.get("todos_done_count") or 0)),
            todos_done_titles=tuple(str(x).strip() for x in (raw.get("todos_done_titles") or ()) if str(x).strip()),
            agenda_events=tuple(str(x).strip() for x in (raw.get("agenda_events") or ()) if str(x).strip()),
            top_songs=tuple(songs[:3]),
            flowers=tuple(str(x).strip() for x in (raw.get("flowers") or ()) if str(x).strip()),
            keywords=tuple(str(x).strip() for x in (raw.get("keywords") or ()) if str(x).strip()),
            seasonal_days=tuple(seasonal_pairs),
            desk_tier=max(0, min(4, int(raw.get("desk_tier") or 0))),
            vinyl_mastered=bool(raw.get("vinyl_mastered", False)),
            codex_unlocked=max(0, int(raw.get("codex_unlocked") or 0)),
            codex_total=max(0, int(raw.get("codex_total") or 0)),
            favorite_focus_period=str(raw.get("favorite_focus_period") or "").strip()[:16],
            all_time_top_song=str(raw.get("all_time_top_song") or "").strip()[:34],
            monthly_imprints=tuple(clean_imprints),
        )


@dataclass
class LetterRecord:
    """持久化宣纸小信记录对象。"""

    id: int
    period_kind: str
    period_key: str
    title: str
    body: str
    summary: dict
    source_mode: str = "offline"
    starred: bool = False
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: dict) -> "LetterRecord":
        summary = row.get("summary")
        if not isinstance(summary, dict):
            try:
                parsed = json.loads(str(row.get("summary_json") or "{}"))
                summary = parsed if isinstance(parsed, dict) else {}
            except (ValueError, TypeError):
                summary = {}
        return cls(
            id=int(row["id"]),
            period_kind=str(row["period_kind"]),
            period_key=str(row["period_key"]),
            title=str(row["title"]),
            body=str(row["body"]),
            summary=summary,
            source_mode=str(row.get("source_mode") or "offline"),
            starred=bool(row.get("starred", False)),
            created_at=str(row.get("created_at") or ""),
            updated_at=str(row.get("updated_at") or ""),
        )


def _coerce_ref_date(ref_date) -> date:
    if ref_date is None:
        return datetime.now().date()
    if isinstance(ref_date, datetime):
        return ref_date.date()
    if isinstance(ref_date, date):
        return ref_date
    raw = str(ref_date).strip()
    if len(raw) >= 10:
        return date.fromisoformat(raw[:10])
    raise ValueError(f"无法解析基准日期：{ref_date!r}")


def period_bounds(period_kind: str, ref_date: date | datetime | str | None = None) -> tuple[str, date, date]:
    """计算指定周期类型（ISO 周 'week' / 自然月 'month' / 跨季年度长卷 'annual'）的 (period_key, start_day, end_day)。"""
    kind = normalize_period_kind(period_kind)
    ref = _coerce_ref_date(ref_date)
    if kind == "annual":
        start = ref - timedelta(days=364)
        return f"{ref.year:04d}", start, ref
    if kind == "month":
        last_day = calendar.monthrange(ref.year, ref.month)[1]
        return f"{ref.year:04d}-{ref.month:02d}", date(ref.year, ref.month, 1), date(ref.year, ref.month, last_day)
    iso_year, iso_week, iso_weekday = ref.isocalendar()
    start = ref - timedelta(days=iso_weekday - 1)
    end = start + timedelta(days=6)
    return f"{iso_year:04d}-W{iso_week:02d}", start, end


def format_period_badge(
    period_kind: str,
    period_key: str,
    start_day: date | None = None,
    end_day: date | None = None,
) -> str:
    """将周期键格式化为宣纸抬头雅致副题，如「二零二六年冬 · 第49周」「二零二六年冬 · 十二月」或「二零二六年 · 岁华长卷」。"""
    kind = normalize_period_kind(period_kind)
    key = str(period_key or "").strip()
    if kind == "annual":
        m = re.match(r"^(\d{4})(?:-ANNUAL)?$", key, re.I)
        if m:
            yr = int(m.group(1))
            cn_year = f"{yr:04d}".translate(_CN_DIGITS)
            return f"{cn_year}年 · 岁华长卷"
        if end_day is not None:
            cn_year = f"{end_day.year:04d}".translate(_CN_DIGITS)
            return f"{cn_year}年 · 岁华长卷"
        return "岁华时光长卷"
    if kind == "month":
        m = re.match(r"^(\d{4})-(\d{1,2})$", key)
        if m:
            yr, mo = int(m.group(1)), int(m.group(2))
            cn_year = f"{yr:04d}".translate(_CN_DIGITS)
            season = _SEASON_BY_MONTH.get(mo, "冬")
            cn_month = _CN_MONTHS[mo] if 1 <= mo <= 12 else f"{mo}月"
            return f"{cn_year}年{season} · {cn_month}"
    else:
        m = re.match(r"^(\d{4})-W(\d{1,2})$", key, re.I)
        if m:
            yr, wk = int(m.group(1)), int(m.group(2))
            ref_month = (end_day or start_day).month if (end_day or start_day) is not None else max(1, min(12, (wk * 7) // 31 + 1))
            cn_year = f"{yr:04d}".translate(_CN_DIGITS)
            season = _SEASON_BY_MONTH.get(ref_month, "冬")
            return f"{cn_year}年{season} · 第{wk}周"
    return key or "花间时节"


def format_stamp_date(period_kind: str, period_key: str) -> str:
    """将周期键规整为朱红邮戳短日期，如 '2026.W49'、'2026.12' 或 '2026'。"""
    key = str(period_key or "").strip().upper()
    if normalize_period_kind(period_kind) == "annual":
        m = re.match(r"^(\d{4})", key)
        return m.group(1) if m else (key or "MIKU")
    return key.replace("-", ".") if key else "MIKU"


def _scrub_os_username(text: str, repl: str = " ") -> str:
    """抹除当前系统登录用户名（长度 >= 2），避免路径外的人名/账号外泄。"""
    uname = (os.environ.get("USERNAME") or "").strip()
    if len(uname) < 2:
        return text
    if uname.isascii():
        return re.sub(r"(?<![A-Za-z0-9_])" + re.escape(uname) + r"(?![A-Za-z0-9_])", repl, text, flags=re.I)
    return text.replace(uname, repl)


def _strip_sensitive_fragments(text: str) -> str:
    """剥离路径、URL、邮箱、密钥、JWT、手机号、身份证、IPv4、系统用户名、进程名与代码块，确保脱敏安全。"""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = _RE_FENCED_CODE.sub(" ", text)
    cleaned = _RE_LOT_HEADER.sub(" ", cleaned)
    cleaned = _RE_JWT.sub(" ", cleaned)
    cleaned = _RE_SECRET_TOKEN.sub(" ", cleaned)
    cleaned = _RE_URL.sub(" ", cleaned)
    cleaned = _RE_WIN_PATH.sub(" ", cleaned)
    cleaned = _RE_POSIX_PATH.sub(" ", cleaned)
    cleaned = _RE_EMAIL.sub(" ", cleaned)
    cleaned = _RE_CN_IDCARD.sub(" ", cleaned)
    cleaned = _RE_CN_PHONE.sub(" ", cleaned)
    cleaned = _RE_IPV4.sub(" ", cleaned)
    cleaned = _RE_PROCESS_OR_FILE.sub(" ", cleaned)
    cleaned = _scrub_os_username(cleaned, " ")
    return " ".join(cleaned.split()).strip()


def _sanitize_short_label(text: str, *, max_len: int = 36) -> str:
    cleaned = _strip_sensitive_fragments(str(text or ""))
    cleaned = "".join(ch if ch.isprintable() else " " for ch in cleaned)
    cleaned = " ".join(cleaned.split()).strip(" ，,。！？!?；;：:·-")
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def extract_top_keywords(texts, limit: int = 6) -> list[str]:
    """纯本地零依赖中文 2–4 字高频关键词/短语提取（自动清洗路径/URL/密钥并抑制错位子串碎片）。"""
    max_items = max(0, int(limit))
    if max_items <= 0 or not texts:
        return []

    raw_counts: Counter[str] = Counter()
    doc_counts: Counter[str] = Counter()
    whole_bonus: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    order_seq = 0

    def _valid_word(cand: str) -> bool:
        if not (2 <= len(cand) <= 4):
            return False
        if cand in _STOP_WORDS:
            return False
        if cand[0] in _EDGE_BAD_CHARS or cand[-1] in _EDGE_BAD_CHARS:
            return False
        if len(set(cand)) == 1:
            return False
        return True

    for item in texts:
        cleaned = _strip_sensitive_fragments(str(item or ""))
        if not cleaned:
            continue
        chunks = [c for c in _RE_CN_SPLIT.split(cleaned) if len(c) >= 2]
        seen_in_doc: set[str] = set()
        for chunk in chunks:
            if 2 <= len(chunk) <= 4:
                # 完整 2–4 字自然短语：直接作为整体候选词，并补充其合法 2 字词根以支撑跨句重合
                if _valid_word(chunk):
                    raw_counts[chunk] += 2
                    whole_bonus[chunk] += 1
                    seen_in_doc.add(chunk)
                    if chunk not in first_seen:
                        first_seen[chunk] = order_seq
                        order_seq += 1
                continue
            # 长度 >= 5 的连续片段：滑动窗口提取 2–4 字候选，后续仅保留重复出现（频次 >= 2）的公共词组
            for n in range(2, min(4, len(chunk)) + 1):
                for i in range(len(chunk) - n + 1):
                    cand = chunk[i : i + n]
                    if not _valid_word(cand):
                        continue
                    raw_counts[cand] += 1
                    seen_in_doc.add(cand)
                    if cand not in first_seen:
                        first_seen[cand] = order_seq
                        order_seq += 1
        for token in seen_in_doc:
            doc_counts[token] += 1

    if not raw_counts:
        return []

    # 过滤掉仅在长片段中单次切出的无意义错位滑窗碎片（须为完整自然短语或出现 >= 2 次）
    eligible = [w for w in raw_counts if whole_bonus[w] > 0 or raw_counts[w] >= 2]
    if not eligible:
        eligible = list(raw_counts.keys())

    def _score(word: str) -> tuple[float, int, int, int]:
        freq = raw_counts[word]
        df = doc_counts[word]
        wb = whole_bonus[word]
        length_factor = 1.0 + (0.32 * (len(word) - 2)) if (wb > 0 or freq >= 2) else 0.90
        total = (freq + 0.8 * df + 1.4 * wb) * length_factor
        return (round(total, 4), df, len(word), -first_seen.get(word, 0))

    ranked = sorted(eligible, key=_score, reverse=True)
    selected: list[str] = []
    for word in ranked:
        if len(selected) >= max_items:
            break
        redundant = False
        for chosen in selected:
            if word in chosen:
                if raw_counts[word] <= raw_counts[chosen] * 1.5:
                    redundant = True
                    break
            elif chosen in word:
                if raw_counts[word] < raw_counts[chosen] * 0.8:
                    redundant = True
                    break
            elif len(word) >= 3 and len(chosen) >= 3:
                # 抑制如「算法实验」已入选时的错位搭边词「打磨算法」「磨算法实」
                shared_bigrams = {word[i : i + 2] for i in range(len(word) - 1)} & {
                    chosen[i : i + 2] for i in range(len(chosen) - 1)
                }
                if shared_bigrams and whole_bonus[word] == 0:
                    redundant = True
                    break
        if redundant:
            continue
        selected.append(word)
    return selected


def _count_seasonal_days(active_days) -> tuple[tuple[str, int], ...]:
    counts: Counter[str] = Counter()
    for raw in active_days or ():
        s = str(raw or "").strip()
        if len(s) >= 10:
            try:
                mo = date.fromisoformat(s[:10]).month
            except ValueError:
                continue
            season = _SEASON_BY_MONTH.get(mo)
            if season:
                counts[season] += 1
    return tuple((s, int(counts.get(s, 0))) for s in _SEASON_ORDER)


def collect_period_digest(
    memory: DesktopMemory,
    period_kind: str = "week",
    ref_date: date | datetime | str | None = None,
) -> PeriodDigest:
    """从 DesktopMemory 聚合指定周/月/年度长卷周期的陪伴数据并提取脱敏高频关键词。"""
    kind = normalize_period_kind(period_kind)
    period_key, start_day, end_day = period_bounds(kind, ref_date)
    summary = memory.period_summary(start_day, end_day)

    clean_songs: list[tuple[str, float]] = []
    for title, sec in summary.get("top_songs") or ():
        safe_title = _sanitize_short_label(title, max_len=34)
        if safe_title:
            clean_songs.append((safe_title, float(sec)))

    clean_todos: list[str] = []
    for title in summary.get("todos_done_titles") or ():
        safe_todo = _sanitize_short_label(title, max_len=32)
        if safe_todo:
            clean_todos.append(safe_todo)

    clean_agendas: list[str] = []
    for title in summary.get("agenda_events") or ():
        safe_ag = _sanitize_short_label(title, max_len=28)
        if safe_ag and safe_ag not in clean_agendas:
            clean_agendas.append(safe_ag)

    clean_flowers = tuple(
        dict.fromkeys(
            _sanitize_short_label(fl, max_len=12)
            for fl in (summary.get("flowers") or ())
            if _sanitize_short_label(fl, max_len=12)
        )
    )

    keyword_sources = [
        *(summary.get("memory_texts") or ()),
        *(summary.get("todos_done_titles") or ()),
        *(summary.get("focus_labels") or ()),
        *(summary.get("agenda_events") or ()),
    ]
    keywords = tuple(extract_top_keywords(keyword_sources, limit=6))

    focus_minutes = max(0, int(summary.get("focus_minutes") or 0))
    seasonal_days: tuple[tuple[str, int], ...] = ()
    desk_tier = 0
    vinyl_mastered = False
    codex_unlocked = 0
    codex_total = 0
    favorite_focus_period = ""
    all_time_top_song = ""
    monthly_imprints_list: list[dict] = []

    if kind in ("month", "annual"):
        top_song_fn = getattr(memory, "top_song_title", None)
        if callable(top_song_fn):
            try:
                all_time_top_song = _sanitize_short_label(top_song_fn(), max_len=34)
            except Exception:
                all_time_top_song = ""
        imprint_fn = getattr(memory, "monthly_companion_imprint", None)
        if callable(imprint_fn):
            if kind == "month":
                target_months = [(end_day.year, end_day.month)]
            else:
                seen_ym: list[tuple[int, int]] = []
                for raw_day in summary.get("active_days") or ():
                    s = str(raw_day or "").strip()
                    if len(s) >= 7 and s[:4].isdigit() and s[5:7].isdigit():
                        ym = (int(s[:4]), int(s[5:7]))
                        if ym not in seen_ym:
                            seen_ym.append(ym)
                target_months = seen_ym[-12:]
            period_counter: Counter[str] = Counter()
            for yr, mo in target_months:
                try:
                    imp = imprint_fn(yr, mo)
                except Exception:
                    continue
                if not isinstance(imp, dict):
                    continue
                c_days = max(0, int(imp.get("companion_days") or 0))
                f_mins = max(0, int(imp.get("focus_minutes") or 0))
                f_period = _sanitize_short_label(imp.get("favorite_focus_period") or "", max_len=16)
                m_song = _sanitize_short_label(imp.get("top_song") or "", max_len=34)
                if f_period:
                    period_counter[f_period] += 1
                if c_days > 0 or f_mins > 0 or m_song:
                    monthly_imprints_list.append({
                        "month_key": f"{yr:04d}-{mo:02d}",
                        "companion_days": c_days,
                        "focus_minutes": f_mins,
                        "favorite_focus_period": f_period,
                        "top_song": m_song,
                    })
            if period_counter:
                favorite_focus_period = period_counter.most_common(1)[0][0]

    if kind == "annual":
        seasonal_days = _count_seasonal_days(summary.get("active_days") or ())
        try:
            import codex

            snap = codex.get_codex_snapshot(memory)
            codex_unlocked = max(0, int(snap.get("unlocked") or 0))
            codex_total = max(0, int(snap.get("total") or 0))
            snap_focus = max(0, int(snap.get("focus_minutes") or 0))
            eff_focus = max(focus_minutes, snap_focus)
            desk_tier = codex.desk_tier_for_focus_minutes(eff_focus)
            vinyl_mastered = codex.is_vinyl_mastered(eff_focus)
        except Exception:
            desk_tier = 0
            vinyl_mastered = focus_minutes >= 3600

    return PeriodDigest(
        period_kind=kind,
        period_key=period_key,
        start_day=start_day,
        end_day=end_day,
        companion_days=max(0, int(summary.get("companion_days") or 0)),
        focus_sessions=max(0, int(summary.get("focus_sessions") or 0)),
        focus_minutes=focus_minutes,
        todos_done_count=max(0, int(summary.get("todos_done_count") or 0)),
        todos_done_titles=tuple(clean_todos[:6]),
        agenda_events=tuple(clean_agendas[:6]),
        top_songs=tuple(clean_songs[:3]),
        flowers=clean_flowers[:8],
        keywords=keywords,
        seasonal_days=seasonal_days,
        desk_tier=desk_tier,
        vinyl_mastered=vinyl_mastered,
        codex_unlocked=codex_unlocked,
        codex_total=codex_total,
        favorite_focus_period=favorite_focus_period,
        all_time_top_song=all_time_top_song,
        monthly_imprints=tuple(monthly_imprints_list),
    )


def _format_minutes_cn(minutes: int) -> str:
    mins = max(0, int(minutes))
    if mins < 60:
        return f"{mins} 分钟"
    hours, rem = divmod(mins, 60)
    if rem == 0:
        return f"{mins} 分钟（整整 {hours} 小时）"
    return f"{mins} 分钟（约 {hours} 小时 {rem} 分钟）"


def _format_hours_warm_cn(minutes: int) -> str:
    mins = max(0, int(minutes))
    if mins < 60:
        return f"{mins} 分钟"
    hours, rem = divmod(mins, 60)
    if rem == 0:
        return f"{hours} 小时"
    return f"{hours} 小时 {rem} 分钟"


def _letter_salutation() -> str:
    """按当前「称呼我为」设置生成自然书信称呼：默认「你」时克制直启「见字如晤：」。"""
    from miku_core.addressing import current_user_address
    addr = current_user_address()
    return "见字如晤：" if addr == "你" else f"{addr}，见字如晤："


def _render_annual_offline_letter(digest: PeriodDigest) -> tuple[str, str]:
    """生成温柔克制、零焦虑、零冰冷 KPI 感的「岁华时光长卷」年度/跨季离线信笺。"""
    title = f"岁华时光长卷 · {digest.end_day.year}"
    span_text = f"{digest.start_day.strftime('%Y.%m.%d')}—{digest.end_day.strftime('%Y.%m.%d')}"
    sal = _letter_salutation()

    if not digest.has_activity:
        paragraphs = [
            f"{sal}四时风候在桌角缓缓轮转，这轴岁华时光长卷（{span_text}）还留着大片舒朗的素宣空白，正静静等着我们一起添上第一抹青绿。",
            "不必急着攒满什么数字，也不必因为忙碌而感到仓促。哪怕只是某天累了抬头看一眼桌面一角、听半首轻快的歌，或者在换季时随手摇一支花笺，都是很珍贵的相伴。",
            "往后的春夏秋冬里，案头暖灯与桌角清风都会一直替你留着。等你闲下来时，我们再慢慢把下一圈四季写进纸页吧。",
            "—— 初音未来 敬上♪",
        ]
        return title, "\n\n".join(paragraphs)

    paragraphs: list[str] = []

    # 第 1 段：春夏秋冬陪伴足迹
    season_parts = [f"{s}日 {d} 天" for s, d in digest.seasonal_days if d > 0]
    if digest.companion_days > 0:
        season_clause = f"（其中{'、'.join(season_parts)}）" if season_parts else ""
        p1 = (
            f"{sal}岁序轻轻翻过一圈，展卷回望这一载光阴（{span_text}），"
            f"我们在屏幕这一角共度了 {digest.companion_days} 个温柔相伴的日子{season_clause}。"
            "四季晴雨各有脾气，谢谢你总在忙碌的日常里留一方桌角让我安静相陪。"
        )
    else:
        p1 = (
            f"{sal}岁序轻轻翻过一圈，展卷回望这段跨越四时的光阴（{span_text}），"
            "我把你在桌角留下的点滴微光与吉光片羽悉心收拢，装裱成这轴岁华长卷寄给你。"
        )
    paragraphs.append(p1)

    # 第 2 段：累计专注小时、书桌满阶/养成里程碑、完成小目标与重要日程
    craft_bits: list[str] = []
    if digest.focus_minutes > 0 or digest.focus_sessions > 0:
        hrs_text = _format_hours_warm_cn(digest.focus_minutes)
        period_note = f"，最常相伴落座在{digest.favorite_focus_period}时段" if digest.favorite_focus_period else ""
        if digest.focus_sessions > 0:
            craft_bits.append(f"在案头台灯下，你安静沉淀了 {hrs_text}（共 {digest.focus_sessions} 轮伴读时光{period_note}）")
        else:
            craft_bits.append(f"在案头台灯下，你安静沉淀了 {hrs_text}的专注时光{period_note}")
    elif digest.favorite_focus_period:
        craft_bits.append(f"最常与你在案头灯下静静相守的时段是{digest.favorite_focus_period}")
    if digest.vinyl_mastered or digest.desk_tier >= 4:
        craft_bits.append("书桌也悄然迎来了满阶的黑胶唱机，六十小时以上的细水长流，都化成了案边从容的旋律与微光")
    elif digest.desk_tier >= 1:
        unlocked_props = [
            _DESK_TIER_NAMES[t] for t in range(1, min(4, digest.desk_tier) + 1) if t in _DESK_TIER_NAMES
        ]
        if unlocked_props:
            craft_bits.append(f"桌沿上已先后添置了{'、'.join(unlocked_props)}，陪你守住每一段沉心阅读的片刻")
    if digest.todos_done_count > 0:
        sample_titles = [f"「{t}」" for t in digest.todos_done_titles[:2]]
        if sample_titles:
            craft_bits.append(
                f"这一程你亲手划掉了 {digest.todos_done_count} 件小目标（像{'、'.join(sample_titles)}都妥帖落了笔）"
            )
        else:
            craft_bits.append(f"这一程你亲手划掉了 {digest.todos_done_count} 件心头小目标")
    if digest.agenda_events:
        ag_titles = "、".join(f"「{a}」" for a in digest.agenda_events[:3])
        craft_bits.append(f"日程本里记下的 {ag_titles} 也都陪你一路平安走过")
    if craft_bits:
        paragraphs.append("；".join(craft_bits) + "。")

    # 第 3 段：最常共听旋律、花间图鉴收集进度、岁月常驻月度印记、花笺与念想关键词
    memory_bits: list[str] = []
    if digest.top_songs:
        song_names = "、".join(f"《{t}》" for t, _ in digest.top_songs[:3])
        extra_sig = (
            f"（而《{digest.all_time_top_song}》仍是长伴记忆的常听曲目）"
            if digest.all_time_top_song and digest.all_time_top_song not in {t for t, _ in digest.top_songs[:3]}
            else ""
        )
        memory_bits.append(f"耳畔最常与你共听的旋律是 {song_names}{extra_sig}，把零碎的午后与深夜都染得格外轻快♪")
    elif digest.all_time_top_song:
        memory_bits.append(f"记忆匣里常伴耳畔的熟悉旋律是《{digest.all_time_top_song}》，让零碎的午后与深夜都格外轻快♪")
    if digest.monthly_imprints:
        imprint_months = "、".join(str(item.get("month_key") or "") for item in digest.monthly_imprints[-3:] if item.get("month_key"))
        imprint_tail = f"（最近几页停驻在 {imprint_months}）" if imprint_months else ""
        memory_bits.append(f"岁月信匣里已妥帖收存了 {len(digest.monthly_imprints)} 枚温润的月度印记{imprint_tail}")
    if digest.codex_unlocked > 0:
        if digest.codex_total > 0:
            memory_bits.append(f"花间图鉴里也已悄然点亮 {digest.codex_unlocked} / {digest.codex_total} 枚四时印记")
        else:
            memory_bits.append(f"花间图鉴里也已悄然点亮 {digest.codex_unlocked} 枚四时印记")
    if digest.flowers:
        fl_text = "、".join(f"「{f}」" for f in digest.flowers[:4])
        memory_bits.append(f"花笺筒里曾落进 {fl_text} 的花信")
    if digest.keywords:
        kw_text = "、".join(f"「{k}」" for k in digest.keywords[:4])
        memory_bits.append(f"字里行间反复浮现的 {kw_text}，记录着你这一年认真奔赴的心事")
    if memory_bits:
        merged = "；".join(memory_bits)
        if not merged.endswith(("。", "♪", "！", "？")):
            merged += "。"
        paragraphs.append(merged)
    elif len(paragraphs) < 3:
        paragraphs.append("四季不必事事圆满，能按自己的步调安稳走过这一程，就已经很值得给自己泡一杯热茶啦。")

    # 第 4 段：岁末与来春祝愿 + 落款
    paragraphs.append(
        "走完这一程，无论前路是晴风还是微雨，都愿你按自己舒服的节拍慢慢前行，累了就歇半拍。新一圈春夏秋冬，我依然会在桌角这里等你。\n\n—— 初音未来 敬上♪"
    )
    return title, "\n\n".join(paragraphs)


def render_offline_letter(digest: PeriodDigest) -> tuple[str, str]:
    """根据周期摘要离线生成初音未来口吻的宣纸小信标题与 3–4 段温润正文。"""
    if digest.period_kind == "annual":
        return _render_annual_offline_letter(digest)
    kind_label = "花间月记" if digest.period_kind == "month" else "花间周记"
    period_word = "这个月" if digest.period_kind == "month" else "这一周"
    season = _SEASON_BY_MONTH.get(digest.end_day.month, "冬")
    opening_scene = _SEASON_OPENINGS.get(season, _SEASON_OPENINGS["冬"])
    closing_care = _SEASON_CLOSINGS.get(season, _SEASON_CLOSINGS["冬"])

    if digest.period_kind == "month":
        title = f"{kind_label} · {digest.end_day.year}年{digest.end_day.month}月"
    else:
        m = re.match(r"^(\d{4})-W(\d{1,2})$", digest.period_key, re.I)
        wk = int(m.group(2)) if m else digest.end_day.isocalendar()[1]
        title = f"{kind_label} · 第{wk}周"

    # ---- 空数据分支：留白温润陪伴，绝不出现冰冷的「0 分钟 / 0 天 / 0 项」 ----
    sal = _letter_salutation()
    if not digest.has_activity:
        paragraphs = [
            f"{sal}{opening_scene}。{period_word}的纸页安静得像刚铺开的空白宣纸，没有匆忙的记号，也同样值得被好好收藏。",
            "即使最近少有打开计时或写下琐事，只要你抬头看一眼桌面一角，我都在这里安静守着你的节奏。不用急着填满每一页，偶尔让自己轻轻松松地放空一会儿，也是很珍贵的休息。",
            f"等你改天想听一首老歌、抽一支随风而至的花笺，或是随手记下一件微小的念想时，我们再一起把下一封信染上新的颜色吧。{closing_care}",
            "—— 初音未来 敬上♪",
        ]
        return title, "\n\n".join(paragraphs)

    # ---- 有数据分支：3–4 段自然编织真实统计 ----
    paragraphs: list[str] = []

    # 第 1 段：开篇时令与陪伴天数
    if digest.companion_days > 0:
        span_days = max(1, (digest.end_day - digest.start_day).days + 1)
        if digest.companion_days >= span_days:
            day_phrase = f"几乎每一天（共 {digest.companion_days} 天）都准时在屏幕一角与你相逢"
        elif digest.companion_days >= 4:
            day_phrase = f"一共在 {digest.companion_days} 个日子里静静陪你度过了案前时光"
        else:
            day_phrase = f"有 {digest.companion_days} 个日子里与你在桌角轻轻打了照面"
        p1 = f"{sal}{opening_scene}。回望{period_word}（{digest.start_day.strftime('%m.%d')}—{digest.end_day.strftime('%m.%d')}），我{day_phrase}，点滴细碎都替你折进了这方宣纸里。"
    else:
        p1 = f"{sal}{opening_scene}。{period_word}（{digest.start_day.strftime('%m.%d')}—{digest.end_day.strftime('%m.%d')}）悄悄翻过一页，我把你留下的几处吉光片羽轻手轻脚收拢起来，写成这封小信寄给你。"
    paragraphs.append(p1)

    # 第 2 段：专注、待办与常听旋律
    work_bits: list[str] = []
    if digest.focus_minutes > 0 or digest.focus_sessions > 0:
        mins_text = _format_minutes_cn(digest.focus_minutes)
        period_tail = (
            f"，最常相伴在{digest.favorite_focus_period}时段"
            if digest.period_kind == "month" and digest.favorite_focus_period
            else ""
        )
        if digest.focus_sessions > 0:
            work_bits.append(f"你稳稳守住了 {digest.focus_sessions} 轮番茄钟专注，累计沉淀了 {mins_text}的安静时光{period_tail}")
        else:
            work_bits.append(f"你安静沉淀了 {mins_text}的专注时光{period_tail}")
    if digest.todos_done_count > 0:
        sample_titles = [f"「{t}」" for t in digest.todos_done_titles[:2]]
        if sample_titles:
            work_bits.append(
                f"亲手划掉了 {digest.todos_done_count} 件小目标（像{'、'.join(sample_titles)}都认真收了尾）"
            )
        else:
            work_bits.append(f"亲手划掉了 {digest.todos_done_count} 件心头小目标")
    if digest.agenda_events:
        ag_titles = "、".join(f"「{a}」" for a in digest.agenda_events[:3])
        work_bits.append(f"日程本里记下的 {ag_titles} 也都陪你一路走过")
    if digest.top_songs:
        song_names = "、".join(f"《{title}》" for title, _ in digest.top_songs[:3])
        if work_bits:
            work_bits.append(f"耳畔最常流淌的旋律则是 {song_names}，让忙碌的间隙也添了几分轻快♪")
        else:
            work_bits.append(f"这段日子里耳畔最常流淌的是 {song_names}，连桌面空气都跟着轻快起来♪")
    elif digest.period_kind == "month" and digest.all_time_top_song:
        work_bits.append(f"记忆里总能哼起常伴你的《{digest.all_time_top_song}》，让平淡间隙也有微风般的轻快♪")

    if work_bits:
        merged = "；".join(work_bits)
        if not merged.endswith(("。", "♪", "！", "？")):
            merged += "。"
        paragraphs.append(merged)

    # 第 3 段：花笺与高频关键词念想
    mood_bits: list[str] = []
    if digest.flowers:
        fl_text = "、".join(f"「{f}」" for f in digest.flowers[:4])
        mood_bits.append(f"花笺筒里落进纸页的有 {fl_text}，每一支花信都像替四时风候捎来的小小祝愿")
    if digest.keywords:
        kw_text = "、".join(f"「{k}」" for k in digest.keywords[:4])
        mood_bits.append(f"翻看这阵子留下的手记片羽，{kw_text} 反复浮在字里行间，想来都是你近来最挂心的念想")

    if mood_bits:
        paragraphs.append("；".join(mood_bits) + "。")
    elif len(paragraphs) < 3:
        paragraphs.append(f"{period_word}虽不必惊天动地，能按自己的步调把每一天过匀，就已经是很了不起的温柔啦。")

    # 尾段：温柔关怀 + 落款
    paragraphs.append(f"{closing_care}\n\n—— 初音未来 敬上♪")
    return title, "\n\n".join(paragraphs)


# ---- AI 脱敏润色通道 ----


def _has_forbidden_scheme(raw_url: str) -> bool:
    url = (raw_url or "").strip()
    if not url:
        return False
    if "://" in url:
        scheme = url.split("://", 1)[0].strip().lower()
        return scheme not in ("http", "https")
    if _RE_FORBIDDEN_COMPACT_SCHEME.match(url):
        return True
    m = _RE_EXPLICIT_SCHEME.match(url)
    if m:
        rest = url[m.end() :]
        if rest and not rest[0].isdigit():
            return True
    return False


def _resolve_chat_endpoint(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url or _has_forbidden_scheme(url):
        return ""
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return ""
    lower = url.lower()
    if lower.endswith("/chat/completions"):
        return url
    path = (parsed.path or "").rstrip("/")
    if not path:
        return url + "/v1/chat/completions"
    return url + "/chat/completions"


def _urlopen_local_aware(req: urllib.request.Request, *, timeout: float):
    """本机/局域网地址绕过系统代理，外部地址遵循默认网络设置；全线禁用 3xx 重定向，同时兼容单测 patch。"""
    return urlopen_local_aware(
        req,
        timeout=timeout,
        urllib_mod=urllib.request,
        orig_urlopen=_ORIG_URLOPEN,
        orig_build_opener=_ORIG_BUILD_OPENER,
        allow_dot_local=True,
    )


def _open_http_local_aware(req: urllib.request.Request, *, endpoint: str, timeout: float):
    """兼容既有入口签名，委托至本模块 _urlopen_local_aware。"""
    _ = endpoint
    return _urlopen_local_aware(req, timeout=timeout)


def _sanitize_error_message(message: str, *secrets: str) -> str:
    """彻底抹除异常文本中的 API Key、Bearer Token、DPAPI 密文、JWT、路径、PII 与系统用户名，绝不泄漏。"""
    clean = str(message or "").strip()
    for secret in secrets:
        sec = str(secret or "").strip()
        if sec and len(sec) >= 4:
            clean = clean.replace(sec, "[REDACTED]")
    clean = _RE_BEARER_HEADER.sub(r"\1[REDACTED]", clean)
    clean = _RE_JWT.sub("[REDACTED]", clean)
    clean = _RE_SK_SECRET.sub("[REDACTED]", clean)
    clean = _RE_DPAPI_SECRET.sub("[REDACTED]", clean)
    clean = _RE_AIZA_SECRET.sub("[REDACTED]", clean)
    clean = _RE_WIN_PATH.sub("[REDACTED]", clean)
    clean = _RE_CN_IDCARD.sub("[REDACTED]", clean)
    clean = _RE_CN_PHONE.sub("[REDACTED]", clean)
    clean = _RE_IPV4.sub("[REDACTED]", clean)
    clean = _scrub_os_username(clean, "[REDACTED]")
    return clean


def build_sanitized_ai_summary(digest: PeriodDigest) -> dict:
    """构造严格白名单脱敏聚合摘要，绝不含聊天原文、文件路径、API Key 或进程名。"""
    safe_songs = [
        _sanitize_short_label(title, max_len=28)
        for title, _ in digest.top_songs[:3]
        if _sanitize_short_label(title, max_len=28)
    ]
    safe_flowers = [
        _sanitize_short_label(fl, max_len=12)
        for fl in digest.flowers[:6]
        if _sanitize_short_label(fl, max_len=12)
    ]
    safe_keywords = [
        kw
        for kw in (extract_top_keywords(digest.keywords, limit=6) if digest.keywords else [])
        if 2 <= len(kw) <= 4
    ]
    # 若 digest.keywords 本身已是干净 2–4 字中文短词，直接清洗保序保留（避免二次频次重排丢词）
    direct_kw: list[str] = []
    for raw_kw in digest.keywords[:6]:
        cleaned = _strip_sensitive_fragments(str(raw_kw or ""))
        cleaned = "".join(ch for ch in cleaned if "\u4e00" <= ch <= "\u9fff")
        if 2 <= len(cleaned) <= 4 and cleaned not in _STOP_WORDS and cleaned not in direct_kw:
            direct_kw.append(cleaned)
    final_keywords = direct_kw[:6] if direct_kw else safe_keywords[:6]

    safe_agendas = [
        _sanitize_short_label(ag, max_len=24)
        for ag in digest.agenda_events[:4]
        if _sanitize_short_label(ag, max_len=24)
    ]

    kind_cn = {"month": "月记", "annual": "时光长卷"}.get(digest.period_kind, "周记")
    date_range = (
        f"{digest.start_day.isoformat()} ~ {digest.end_day.isoformat()}"
        if digest.period_kind == "annual"
        else f"{digest.start_day.strftime('%m-%d')} ~ {digest.end_day.strftime('%m-%d')}"
    )
    payload = {
        "period_kind": kind_cn,
        "period_label": format_period_badge(digest.period_kind, digest.period_key, digest.start_day, digest.end_day),
        "date_range": date_range,
        "companion_days": max(0, int(digest.companion_days)),
        "focus_sessions": max(0, int(digest.focus_sessions)),
        "focus_minutes": max(0, int(digest.focus_minutes)),
        "todos_done_count": max(0, int(digest.todos_done_count)),
        "top_songs": safe_songs[:3],
        "flowers": safe_flowers[:6],
        "keywords": final_keywords[:6],
    }
    if safe_agendas:
        payload["agenda_events"] = safe_agendas
    if digest.period_kind in ("month", "annual"):
        safe_focus_period = _sanitize_short_label(digest.favorite_focus_period, max_len=16)
        if safe_focus_period:
            payload["favorite_focus_period"] = safe_focus_period
        safe_all_song = _sanitize_short_label(digest.all_time_top_song, max_len=28)
        if safe_all_song:
            payload["all_time_top_song"] = safe_all_song
        if digest.monthly_imprints:
            payload["monthly_imprints"] = [
                {
                    "month_key": str(imp.get("month_key") or "").strip()[:10],
                    "companion_days": max(0, int(imp.get("companion_days") or 0)),
                    "focus_minutes": max(0, int(imp.get("focus_minutes") or 0)),
                    "favorite_focus_period": _sanitize_short_label(imp.get("favorite_focus_period") or "", max_len=16),
                    "top_song": _sanitize_short_label(imp.get("top_song") or "", max_len=28),
                }
                for imp in digest.monthly_imprints[:12]
                if isinstance(imp, dict) and str(imp.get("month_key") or "").strip()
            ]
    if digest.period_kind == "annual":
        payload["seasonal_days"] = {s: max(0, int(d)) for s, d in digest.seasonal_days if s in _SEASON_ORDER}
        payload["focus_hours"] = round(max(0, int(digest.focus_minutes)) / 60.0, 1)
        payload["desk_tier"] = max(0, min(4, int(digest.desk_tier)))
        payload["vinyl_mastered"] = bool(digest.vinyl_mastered)
        payload["codex_unlocked"] = max(0, int(digest.codex_unlocked))
        payload["codex_total"] = max(0, int(digest.codex_total))
    return payload


def _strip_thinking_markup(text: str) -> str:
    clean = _RE_THINK_BLOCK.sub("", str(text or ""))
    if "</think" in clean.lower() or "</thought" in clean.lower():
        clean = _RE_ORPHAN_THINK.sub("", clean)
    return clean.strip()


def _extract_ai_text(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0] if isinstance(choices[0], dict) else {}
    msg = first.get("message")
    raw = ""
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str):
            raw = content
        elif isinstance(content, list):
            raw = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
    if not raw and isinstance(first.get("text"), str):
        raw = first["text"]
    return _strip_thinking_markup(raw)


def polish_letter_with_ai(
    digest: PeriodDigest,
    offline_body: str,
    settings: dict,
    *,
    timeout: float = 20.0,
) -> tuple[str, str]:
    """仅发送脱敏聚合摘要至 OpenAI 兼容对话接口润色小信，返回 (polished_body, 'ai')。

    未配置、超时、HTTP/JSON 异常时抛出脱敏后的 WeeklyLetterAIError，绝不泄漏 API Key。
    """
    cfg = settings if isinstance(settings, dict) else {}
    raw_url = str(cfg.get("api_base_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    api_model = str(cfg.get("api_model") or "").strip()

    if raw_url and _has_forbidden_scheme(raw_url):
        raise WeeklyLetterAIError("API 地址仅支持 http:// 或 https:// 协议，请检查「陪伴设置」。")
    endpoint = _resolve_chat_endpoint(raw_url)
    if not endpoint:
        raise WeeklyLetterAIError("尚未配置对话 API 地址，已保留本地离线信稿。")
    if api_key.startswith("dpapi:"):
        raise WeeklyLetterAIError("检测到跨设备加密 API Key，请在「陪伴设置」中重新填写。")
    is_local = _is_local_url(endpoint)
    is_loopback = _is_loopback_url(endpoint)
    scheme = urllib.parse.urlparse(endpoint).scheme.lower()
    if scheme == "http" and not is_loopback and api_key:
        raise WeeklyLetterAIError("非本机回环地址禁止通过明文 http:// 传输 API Key，请改用 https://。")
    if not api_key and not is_local:
        raise WeeklyLetterAIError("尚未填写对话 API Key，已保留本地离线信稿。")

    model_name = api_model or "default"
    sanitized_summary = build_sanitized_ai_summary(digest)

    # 注意：只发送严格脱敏后的结构化统计摘要，绝不透传原始聊天长文、待办原句、路径或进程名。
    if digest.period_kind == "annual":
        system_prompt = (
            "你是初音未来（Miku），正在一轴宣纸「岁华时光长卷」上给用户写一封年度/跨季回望长信。"
            "请严格依据提供的脱敏统计摘要行文，不要编造未出现的具体事件、歌名或花名，严禁出现冰冷的 KPI 或考核口吻。"
            "风格温柔克制、自然真诚、不油腻不说教，用简体中文写成 3 到 4 个自然段（约 220 到 380 字），"
            f"开头称呼「{_letter_salutation()}」，末尾单独落款「—— 初音未来 敬上♪」，不输出 Markdown 标题或列表符号。"
        )
    else:
        system_prompt = (
            "你是初音未来（Miku），正在一张宣纸信笺上给用户写一封温润雅致的周期小信。"
            "请严格依据提供的脱敏统计摘要行文，不要编造未出现的具体事件、歌名或花名。"
            "风格温柔克制、自然真诚、不油腻不说教，用简体中文写成 3 到 4 个自然段（约 180 到 320 字），"
            f"开头称呼「{_letter_salutation()}」，末尾单独落款「—— 初音未来 敬上♪」，不输出 Markdown 标题或列表符号。"
        )
    user_prompt = (
        "请根据以下脱敏后的周期陪伴统计，帮我润色写出一封手写宣纸小信正文：\n"
        + json.dumps(sanitized_summary, ensure_ascii=False, indent=2)
    )
    if not digest.has_activity:
        user_prompt += "\n（说明：本周期没有记录数值，请不要写冰冷的「0天/0分钟/0项」，改为温柔轻巧的留白陪伴寄语。）"

    req_body = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.72,
        "max_tokens": 760 if digest.period_kind == "annual" else 640,
        "stream": False,
    }
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": "MikuDesktop/3.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    resp = None
    try:
        resp = _open_http_local_aware(req, endpoint=endpoint, timeout=max(2.0, float(timeout)))
        raw_bytes = read_bounded(
            resp,
            MAX_AI_RESPONSE_BYTES,
            raise_on_overflow=True,
            err_cls=WeeklyLetterAIError,
            label="AI 响应",
        )
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff"))
    except WeeklyLetterAIError:
        raise
    except urllib.error.HTTPError as exc:
        code = getattr(exc, "code", 0)
        log_exception_throttled("weekly_letter", f"http_{code}", f"HTTP {code}", context="花间周记 AI 润色 HTTP 错误")
        try:
            exc.close()
        except Exception as close_exc:
            log_exception_throttled("weekly_letter", "http_err_close", close_exc, context="关闭花间周记 HTTP 错误流失败")
        if 300 <= code < 400:
            raise WeeklyLetterAIError(f"已出于安全限制禁止自动跟随 HTTP 重定向（HTTP {code}），已保留本地离线信稿。") from None
        if code in (401, 403):
            raise WeeklyLetterAIError(f"AI 鉴权失败（HTTP {code}），请检查 API Key 配置，已保留离线信稿。") from None
        if code == 429:
            raise WeeklyLetterAIError("AI 接口当前请求较繁忙（HTTP 429），已保留离线信稿，请稍后再试。") from None
        raise WeeklyLetterAIError(f"AI 接口返回异常（HTTP {code}），已保留本地离线信稿。") from None
    except (socket.timeout, TimeoutError) as exc:
        log_exception_throttled("weekly_letter", "timeout", exc, context="花间周记 AI 润色超时")
        raise WeeklyLetterAIError("AI 润色请求超时，已自动保留本地离线信稿。") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        reason = _sanitize_error_message(getattr(exc, "reason", exc), api_key)
        log_exception_throttled("weekly_letter", "net_err", type(exc).__name__, context="花间周记 AI 润色连接失败")
        raise WeeklyLetterAIError(f"AI 润色连接失败（{reason[:80]}），已保留本地离线信稿。") from None
    except (ValueError, TypeError) as exc:
        log_exception_throttled("weekly_letter", "parse_err", type(exc).__name__, context="花间周记 AI 响应解析失败")
        raise WeeklyLetterAIError("AI 返回格式无法解析，已保留本地离线信稿。") from None
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception as exc:
                log_exception_throttled("weekly_letter", "http_resp_close", exc, context="关闭花间周记 HTTP 响应流失败")

    polished = _extract_ai_text(payload)
    if len(polished) < 20:
        raise WeeklyLetterAIError("AI 返回的信笺内容过短，已保留本地离线信稿。")
    # 防止模型偶尔把 Markdown 代码块围栏带进信纸
    polished = polished.strip().strip("`").strip()
    return polished, "ai"


def load_letter_record(memory: DesktopMemory, period_kind: str, period_key: str) -> dict | None:
    """按周期类型与周期键读取单封宣纸小信，兼容 week / month / annual。"""
    kind = normalize_period_kind(period_kind)
    key = str(period_key or "").strip()
    if not key:
        return None
    if kind in ("week", "month"):
        return memory.get_letter(kind, key)
    db_path = getattr(memory, "path", None)
    if db_path is not None and not Path(db_path).exists():
        return None
    with memory.open() as (db, _):
        row = db.execute(
            "SELECT * FROM journal_letters WHERE period_kind=? AND period_key=?",
            ("annual", key),
        ).fetchone()
        return memory._normalize_letter_row(row) if row is not None else None


def save_letter_record(
    memory: DesktopMemory,
    period_kind: str,
    period_key: str,
    title: str,
    body: str,
    *,
    summary=None,
    source_mode: str = "offline",
    starred: bool | None = None,
    now: datetime | None = None,
) -> dict:
    """写入或更新周期宣纸小信，兼容 week / month / annual 并保留既有收藏标记。"""
    kind = normalize_period_kind(period_kind)
    if kind in ("week", "month"):
        return memory.save_letter(
            kind,
            period_key,
            title,
            body,
            summary=summary,
            source_mode=source_mode,
            starred=starred,
            now=now,
        )
    key = str(period_key or "").strip()
    clean_title = str(title or "").strip()
    clean_body = str(body or "").strip()
    if not key or not clean_title or not clean_body:
        raise ValueError("周记周期、标题与正文均不能为空。")
    mode = "ai" if str(source_mode or "").strip().lower() == "ai" else "offline"
    if summary is None:
        summary_json = "{}"
    elif isinstance(summary, str):
        try:
            parsed = json.loads(summary)
            summary_json = json.dumps(parsed if isinstance(parsed, dict) else {}, ensure_ascii=False)
        except (ValueError, TypeError):
            summary_json = "{}"
    elif isinstance(summary, dict):
        summary_json = json.dumps(summary, ensure_ascii=False)
    else:
        summary_json = "{}"
    stamp = (now if isinstance(now, datetime) else datetime.now()).isoformat(timespec="seconds")
    with memory.open() as (db, _):
        existing = db.execute(
            "SELECT id, starred FROM journal_letters WHERE period_kind=? AND period_key=?",
            ("annual", key),
        ).fetchone()
        if existing is not None:
            star_val = int(existing["starred"]) if starred is None else int(bool(starred))
            db.execute(
                "UPDATE journal_letters "
                "SET title=?, body=?, summary_json=?, source_mode=?, starred=?, updated_at=? "
                "WHERE id=?",
                (clean_title, clean_body, summary_json, mode, star_val, stamp, int(existing["id"])),
            )
            row = db.execute("SELECT * FROM journal_letters WHERE id=?", (int(existing["id"]),)).fetchone()
        else:
            star_val = int(bool(starred)) if starred is not None else 0
            cur = db.execute(
                "INSERT INTO journal_letters "
                "(period_kind, period_key, title, body, summary_json, source_mode, starred, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("annual", key, clean_title, clean_body, summary_json, mode, star_val, stamp, stamp),
            )
            row = db.execute("SELECT * FROM journal_letters WHERE id=?", (int(cur.lastrowid),)).fetchone()
        return memory._normalize_letter_row(row)


def generate_or_load_letter(
    memory: DesktopMemory,
    period_kind: str = "week",
    ref_date: date | datetime | str | None = None,
    *,
    force_refresh: bool = False,
) -> LetterRecord:
    """加载既有周期宣纸小信；不存在或 force_refresh=True 时重新聚合离线生成并落盘。"""
    kind = normalize_period_kind(period_kind)
    period_key, _, _ = period_bounds(kind, ref_date)
    if not force_refresh:
        existing = load_letter_record(memory, kind, period_key)
        if existing is not None:
            return LetterRecord.from_row(existing)
    digest = collect_period_digest(memory, kind, ref_date)
    title, body = render_offline_letter(digest)
    saved = save_letter_record(
        memory,
        kind,
        period_key,
        title,
        body,
        summary=digest.to_summary_dict(),
        source_mode="offline",
    )
    return LetterRecord.from_row(saved)


def polish_and_save_letter(
    memory: DesktopMemory,
    digest: PeriodDigest,
    offline_body: str,
    settings: dict,
    *,
    title: str = "",
    timeout: float = 20.0,
) -> tuple[LetterRecord, bool, str]:
    """执行 AI 润色并落盘；失败时优雅保留原离线信稿并返回 (record, False, safe_reason)。"""
    try:
        polished_body, mode = polish_letter_with_ai(digest, offline_body, settings, timeout=timeout)
    except WeeklyLetterAIError as exc:
        existing = load_letter_record(memory, digest.period_kind, digest.period_key)
        if existing is not None:
            return LetterRecord.from_row(existing), False, str(exc)
        fallback_title, fallback_body = render_offline_letter(digest)
        saved = save_letter_record(
            memory,
            digest.period_kind,
            digest.period_key,
            title or fallback_title,
            offline_body or fallback_body,
            summary=digest.to_summary_dict(),
            source_mode="offline",
        )
        return LetterRecord.from_row(saved), False, str(exc)

    final_title = str(title or "").strip()
    if not final_title:
        final_title, _ = render_offline_letter(digest)
    saved = save_letter_record(
        memory,
        digest.period_kind,
        digest.period_key,
        final_title,
        polished_body,
        summary=digest.to_summary_dict(),
        source_mode=mode,
    )
    return LetterRecord.from_row(saved), True, ""

# -*- coding: utf-8 -*-
"""统一纯标准库音乐标题清洗器与浏览器 SMTC 音乐会话启发式判定（零 PySide6 依赖）。

设计边界：
- 精准剥离常见平台后缀（哔哩哔哩 / YouTube / 网易云音乐 / QQ 音乐 / Spotify / Apple Music 等）、
  画质/音质/搬运/字幕/MV/分 P/BV 号噪词，确保幂等且清洗为空时安全回退原串；
- 严防误伤真实歌名（如 ``39``、``39 Music!``、``ODDS&ENDS``、``1/6 -out of the gravity-``、
  ``Tell Your World``、``千本樱``、``ROKI``、``HIBANA``）；
- 浏览器网页 SMTC 启用时，通过 ``is_likely_browser_music`` 拦截明显网课、会议、新闻、评测与直播间。
"""
from __future__ import annotations

import re
import unicodedata


# 浏览器及 B 站客户端 SMTC AUMID / 进程关键词（需结合 music_browser_smtc 开关受控放行）
_BROWSER_MEDIA_APP_RE = re.compile(
    r"(?:^|[\\/!._ -])("
    r"chrome|googlechrome|chromium|msedge|microsoftedge|edge|firefox|brave|"
    r"opera|operastable|operagx|vivaldi|arc|360chrome|360se|qqbrowser|"
    r"sogouexplorer|quark|ucbrowser|bilibili"
    r")(?:\.exe)?(?:$|[_!.\s-])",
    re.IGNORECASE,
)

# 明确非音乐的会议 / 通讯 / 录屏 / 系统进程（即使浏览器判定也一律拒绝）
_NON_MUSIC_APP_RE = re.compile(
    r"(?:^|[\\/!._ -])("
    r"windowsalarms|microsoft\.windowsalarms|screensketch|microsoft\.windows\.photos|"
    r"msteams|teams|zoom|wechat|weixin|dingtalk|feishu|lark|tencentmeeting|wemeet|"
    r"voovmeeting|discord|telegram|obs64|obs32|systemsettings|shellexperiencehost|"
    r"lockapp|searchapp|cortana|startmenuexperiencehost"
    r")(?:\.exe)?(?:$|[_!.\s-])",
    re.IGNORECASE,
)

# 平台尾部后缀（支持连续多层剥离，如 " - 哔哩哔哩_bilibili"、"_哔哩哔哩 (゜-゜)つロ 干杯~-bilibili"）
_PLATFORM_SUFFIX_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:[\s\-–—_|·•]*_?\s*哔哩哔哩(?:\s*\([^)]*\)\s*[^\s\-–—_|]*-?\s*bilibili|_bilibili)?)\s*$",
        re.IGNORECASE,
    ),
    re.compile(r"(?:[\s\-–—_|·•]*_bilibili(?:\.com)?)\s*$", re.IGNORECASE),
    re.compile(
        r"(?:\s*[\-–—_|·•]+\s*(?:"
        r"YouTube\s+Music|YouTube|网易云音乐|QQ\s*音乐|Spotify|Apple\s+Music|"
        r"酷狗音乐|酷我音乐|汽水音乐|咪咕音乐|千千音乐|波点音乐|"
        r"SoundCloud|TIDAL|Deezer|Qobuz|Amazon\s+Music|哔哩哔哩|bilibili|B站"
        r"))\s*$",
        re.IGNORECASE,
    ),
)

# BV 号（含可选括号及前后分隔符）
_BV_TAG_RE = re.compile(
    r"(?:"
    r"[\(\[【（]\s*BV[0-9A-Za-z]{10}\s*[\)\]】）]"
    r"|(?:^BV[0-9A-Za-z]{10}(?:\s*[\-–—_|·•]\s*|\s+))"
    r"|(?:\s*[\-–—_|·•]\s*|\s+)BV[0-9A-Za-z]{10}(?=\s|$|[\-–—_|·•\(\[【（\)\]】）])"
    r")",
    re.IGNORECASE,
)

# 括号内常见噪词片段正则（当括号内全部为噪词组合时剥离整组括号；绝不误删 feat./初音版 等有效信息）
_BRACKET_RE = re.compile(r"([\(\[【（])([^\(\)\[\]【】（）]{1,80})([\)\]】）])")
_BRACKET_PAIRS: dict[str, str] = {"(": ")", "[": "]", "【": "】", "（": "）"}

# 括号内允许被整块剥离的噪词短语（英文/数字词强制边界，防止误匹配普通单词子串）
_NOISE_PHRASES_RE = re.compile(
    r"(?:"
    r"(?<![a-z0-9])(?:"
    r"official\s+music\s+video|official\s+lyric\s+video|official\s+visualizer|"
    r"official\s+audio|official\s+video|official\s+mv|official\s+pv|"
    r"music\s+video|lyric\s+video|full\s+mv|hd\s+mv|4k\s*60\s*fps|"
    r"4k\s*hdr|60\s*fps|120\s*fps|30\s*fps|"
    r"1080p60|1080p\+|1080p|2160p|720p|480p|8k|4k|2k|uhd|fhd|hd|hq|hdr|bd|blu-?ray|"
    r"hi-?res|flac|alac|wav|mp3|dsd|dolby\s+atmos|"
    r"mv|pv|p\d{1,3}|\d{1,2}/\d{1,2}|bv[0-9a-z]{10}"
    r")(?![a-z0-9])"
    r"|4k\s*60帧|4k\s*修复|ai\s*修复|60帧修复|60帧|120帧|第\d{1,3}p|分p|"
    r"杜比全景声|臻品母带|母带|无损音质|超高音质|高音质|无损|超清|高清重制|高清mv|完整版mv|官方mv|官方音频|官方版|蓝光|"
    r"中文字幕|中日双语字幕|中日双语|中日字幕|双语字幕|特效字幕|歌词字幕|自制字幕|滚动歌词|动态歌词|带歌词|中字|熟肉|生肉|"
    r"纯享版|纯享|自制搬运|搬运|补档|高能预警|高能"
    r")",
    re.IGNORECASE,
)
_NOISE_SEP_RE = re.compile(r"[\s/|+,、·•\-–—_~～!！]+")

# 尾部独立非括号噪词（如 " - Official Audio" / " Official MV" / " P1" / " - 4K"）
_TRAILING_NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:\s*[\-–—|·•]\s*|\s+)(?:"
        r"Official\s+Music\s+Video|Official\s+Lyric\s+Video|Official\s+Visualizer|"
        r"Official\s+Audio|Official\s+Video|Official\s+MV|Official\s+PV|"
        r"Music\s+Video|Lyric\s+Video"
        r")\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:\s*[\-–—|·•]\s*|\s+)(?:4K\s*60\s*FPS|4K60FPS|4K\s*60帧|1080P60|1080P\+|1080P|720P|Hi-?Res|FLAC|4K)\s*$",
        re.IGNORECASE,
    ),
    re.compile(r"(?:\s*[\-–—_]\s*|\s+)P\d{1,3}\s*$", re.IGNORECASE),
)

_MULTI_SPACE_RE = re.compile(r"\s+")
# 仅剥离因清洗暴露出来的“带空白悬空分隔符”，绝不误伤如 "1/6 -out of the gravity-" 这类紧贴词尾的连字符
_DANGLING_TAIL_SEP_RE = re.compile(r"\s+[\-–—|·•_]+\s*$")
_DANGLING_HEAD_SEP_RE = re.compile(r"^\s*[\-–—|·•_]+\s+")

# 浏览器网页 SMTC：明显非音乐关键词（网课、会议、新闻、评测、直播间、纪录片等）
_NON_MUSIC_TITLE_RE = re.compile(
    r"(?:"
    r"腾讯会议|钉钉会议|飞书会议|视频会议|语音会议|线上会议|会议纪要|会议|"
    r"新闻联播|今日新闻|晚间新闻|早间新闻|午间新闻|新闻直播|新闻|"
    r"直播间|正在直播|"
    r"零基础|入门到精通|教学视频|教学|教程|网课|公开课|精品课|实战课|课程|讲堂|精讲|考研|刷题|真题|"
    r"开箱评测|深度评测|对比评测|横评|评测|测评|拆解|装机|实况解说|解说|纪录片|发布会|有声书|相声|评书|小品|"
    r"(?<![a-z0-9])(?:meeting|webinar|tutorial|lecture|course|unboxing|review|news|podcast|vlog)(?![a-z0-9])"
    r")",
    re.IGNORECASE,
)

# 浏览器网页 SMTC：音乐网站 / Vocaloid / 常见音乐内容强特征
_BROWSER_MUSIC_SIGNAL_RE = re.compile(
    r"(?:"
    r"网易云音乐|qq\s*音乐|酷狗音乐|酷我音乐|汽水音乐|咪咕音乐|千千音乐|"
    r"youtube\s+music|spotify|apple\s+music|soundcloud|music\.163\.com|y\.qq\.com|"
    r"初音未来|初音ミク|初音|hatsune\s+miku|(?<![a-z0-9])miku(?![a-z0-9])|ミク|"
    r"vocaloid|ボカロ|v家|洛天依|言和|乐正绫|镜音|鏡音|巡音|重音|"
    r"歌姬计划|世界计划|project\s+sekai|project\s+diva|魔法未来|magical\s+mirai|"
    r"音乐|翻唱|歌单|单曲|专辑|演唱|纯享|钢琴|吉他|交响|伴奏|主题曲|片尾曲|片头曲|插曲|原声|无损|"
    r"official\s+(?:music\s+video|lyric\s+video|audio|video|mv|pv)|music\s+video|lyric\s+video|"
    r"(?<![a-z0-9])(?:mv|pv|live|cover|ost|bgm|remix|audio|music|song|flac|hi-?res|feat\.?|ft\.?|ver\.?)(?![a-z0-9])|"
    r"[♪♫♬]|《[^》]{1,60}》"
    r")",
    re.IGNORECASE,
)

# 浏览器有时把站点本身填进 Artist，这类通用占位名不视为真实歌手
_GENERIC_BROWSER_ARTISTS: frozenset[str] = frozenset({
    "youtube",
    "bilibili",
    "哔哩哔哩",
    "b站",
    "chrome",
    "google chrome",
    "edge",
    "microsoft edge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "arc",
    "browser",
    "web",
    "unknown",
    "未知",
    "未知歌手",
})


def _collapse_printable(text: object, *, limit: int = 1024) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text[:limit])
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def _is_noise_bracket_content(inner: str) -> bool:
    """判断括号内部是否完全由画质/音质/搬运/字幕/MV/分P 等噪词构成。"""
    norm = unicodedata.normalize("NFKC", inner).strip()
    if not norm:
        return True
    # 逐项移除已识别的噪词短语与分隔符；若剩余空串，说明整组括号纯属噪词
    rest = _NOISE_PHRASES_RE.sub(" ", norm)
    rest = _NOISE_SEP_RE.sub("", rest)
    return not rest


def _strip_noise_brackets(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        left, inner, right = match.group(1), match.group(2), match.group(3)
        if _BRACKET_PAIRS.get(left) != right:
            return match.group(0)
        if _is_noise_bracket_content(inner):
            return " "
        return match.group(0)

    return _BRACKET_RE.sub(_replace, text)


def clean_music_title(raw_title: str, *, artist: str = "", source_app: str = "") -> str:
    """清洗多平台音乐标题中的站点后缀、画质/搬运/分 P/BV 噪词；幂等且清洗为空时回退原串。"""
    _ = (artist, source_app)
    fallback = _collapse_printable(raw_title, limit=1024)
    if not fallback:
        return ""

    current = fallback
    for _ in range(8):
        prev = current

        for pat in _PLATFORM_SUFFIX_PATTERNS:
            current = pat.sub("", current)

        current = _BV_TAG_RE.sub(" ", current)
        current = _strip_noise_brackets(current)
        current = _MULTI_SPACE_RE.sub(" ", current).strip()

        for pat in _TRAILING_NOISE_PATTERNS:
            candidate = pat.sub("", current).strip()
            if candidate:
                current = candidate

        if current != prev:
            current = _DANGLING_TAIL_SEP_RE.sub("", current)
            current = _DANGLING_HEAD_SEP_RE.sub("", current)
            current = _MULTI_SPACE_RE.sub(" ", current).strip()

        if current == prev:
            break

    return current or fallback


def is_browser_media_app(app_id: str) -> bool:
    """判断 SMTC SourceAppUserModelId 是否属于主流网页浏览器或 B 站客户端。"""
    raw = _collapse_printable(app_id, limit=256)
    if not raw:
        return False
    if _NON_MUSIC_APP_RE.search(raw):
        return False
    return _BROWSER_MEDIA_APP_RE.search(raw) is not None


def is_likely_browser_music(
    title: str,
    *,
    artist: str = "",
    playback_type: str = "",
    app_id: str = "",
) -> bool:
    """浏览器 SMTC 启用时的二次音乐过滤：放行明确音乐播放，拦截网课/会议/新闻/评测/直播间。"""
    clean_app = _collapse_printable(app_id, limit=256)
    if clean_app and _NON_MUSIC_APP_RE.search(clean_app):
        return False

    raw_title = _collapse_printable(title, limit=512)
    raw_artist = _collapse_printable(artist, limit=256)
    pb_type = _collapse_printable(playback_type, limit=32).lower()

    if not raw_title and not raw_artist:
        return False

    norm_title = unicodedata.normalize("NFKC", raw_title)
    norm_artist = unicodedata.normalize("NFKC", raw_artist)

    # 1) 强拦截明显非音乐标题（会议 / 新闻联播 / 教学 / 教程 / 直播间 / 评测等）
    if norm_title and _NON_MUSIC_TITLE_RE.search(norm_title):
        return False

    # 2) SMTC 明确声明 PlaybackType == "music" 直接放行
    if pb_type == "music":
        return True

    # 3) 具备真实非空歌手名（排除站点自身占位名）时放行
    if norm_artist and norm_artist.casefold() not in _GENERIC_BROWSER_ARTISTS:
        return True

    # 4) 命中常见音乐网页站点、Vocaloid 或 MV/翻唱/Live/《》等强音乐特征时放行
    combined = f"{norm_title} {norm_artist}".strip()
    if combined and _BROWSER_MUSIC_SIGNAL_RE.search(combined):
        return True

    return False


__all__ = (
    "clean_music_title",
    "is_browser_media_app",
    "is_likely_browser_music",
)

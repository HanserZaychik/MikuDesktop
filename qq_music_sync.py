"""Decide when the pet follows active media playback (SMTC / QQ Music), without sending player commands."""
import re


# 25+ 主流播放器 / 浏览器 SMTC 来源映射表：(是否要求词边界, 关键词元组, 友好展示名)。
# 高区分度长关键词优先匹配，短词使用词边界匹配以防子串误伤。
_FRIENDLY_APP_RULES = (
    (False, ("qqmusic",), "QQ 音乐"),
    (False, ("neteasecloudmusic", "cloudmusic", "163music"), "网易云音乐"),
    (False, ("kugou", "kgmusic"), "酷狗音乐"),
    (False, ("kwmusic", "kuwo"), "酷我音乐"),
    (False, ("sodamusic", "qishui", "lunamusic", "com.luna.music"), "汽水音乐"),
    (False, ("migumusic",), "咪咕音乐"),
    (False, ("qianqian", "ttplayer"), "千千音乐"),
    (False, ("bodian",), "波点音乐"),
    (False, ("spotify",), "Spotify"),
    (False, ("applemusic", "itunes"), "Apple Music"),
    (False, ("potplayer",), "PotPlayer"),
    (False, ("foobar2000", "foobar"), "foobar2000"),
    (False, ("musicbee",), "MusicBee"),
    (True, ("aimp",), "AIMP"),
    (True, ("vlc",), "VLC"),
    (True, ("mpv",), "mpv"),
    (False, ("yesplaymusic",), "YesPlayMusic"),
    (False, ("lx-music", "lxmusic", "luoxue"), "洛雪音乐"),
    (False, ("listen1",), "Listen 1"),
    (False, ("algermusic",), "AlgerMusic"),
    (False, ("musicfree",), "MusicFree"),
    (False, ("hyplayer",), "HyPlayer"),
    (False, ("saltplayer",), "椒盐音乐"),
    (False, ("feeluown",), "FeelUOwn"),
    (False, ("youtubemusic", "youtube-music", "youtube music", "ytmusic", "ytmdesktop", "th-ch.youtube"), "YouTube Music"),
    (False, ("amazonmusic", "amazon.music"), "Amazon Music"),
    (False, ("soundcloud",), "SoundCloud"),
    (False, ("deezer",), "Deezer"),
    (False, ("qobuz",), "Qobuz"),
    (False, ("plexamp",), "Plexamp"),
    (False, ("dopamine",), "Dopamine"),
    (False, ("strawberry",), "Strawberry"),
    (False, ("clementine",), "Clementine"),
    (False, ("winamp",), "Winamp"),
    (False, ("cider",), "Cider"),
    (False, ("feishin",), "Feishin"),
    (False, ("harmonoid",), "Harmonoid"),
    (False, ("mediamonkey",), "MediaMonkey"),
    (False, ("audirvana",), "Audirvana"),
    (True, ("tidal",), "TIDAL"),
    (True, ("kodi",), "Kodi"),
    (True, ("roon",), "Roon"),
    (False, ("bilibili",), "哔哩哔哩"),
    (False, ("ximalaya",), "喜马拉雅"),
    (False, ("douyin",), "抖音"),
    (False, ("zunemusic", "microsoft.media.player", "mediaplayer", "wmplayer"), "Windows 媒体播放器"),
    (False, ("360chrome", "360se"), "360 浏览器"),
    (False, ("qqbrowser",), "QQ 浏览器"),
    (False, ("sogouexplorer",), "搜狗浏览器"),
    (False, ("quark",), "夸克浏览器"),
    (False, ("ucbrowser",), "UC 浏览器"),
    (False, ("msedge", "microsoftedge"), "Edge 浏览器"),
    (True, ("edge",), "Edge 浏览器"),
    (False, ("googlechrome", "chromium"), "Chrome 浏览器"),
    (True, ("chrome",), "Chrome 浏览器"),
    (False, ("firefox",), "Firefox 浏览器"),
    (True, ("brave",), "Brave 浏览器"),
    (False, ("operastable", "operagx"), "Opera 浏览器"),
    (True, ("opera",), "Opera 浏览器"),
    (False, ("vivaldi",), "Vivaldi 浏览器"),
    (True, ("arc",), "Arc 浏览器"),
    (False, ("discord",), "Discord"),
    (False, ("telegram",), "Telegram"),
    (True, ("wechat",), "微信"),
)

_GENERIC_AUMID_ENTRIES = frozenset((
    "app", "appid", "application", "main", "entry", "default", "client",
    "desktop", "player", "music", "win32", "runtime", "launcher", "start",
))
_GENERIC_AUMID_PREFIXES = frozenset((
    "com", "org", "net", "io", "cn", "app", "squirrel", "electron",
    "github", "inc", "corp", "ltd", "microsoft", "windows", "desktop",
    "win", "win32", "win64", "x64", "x86",
))
_HEX_OR_GUID_RE = re.compile(r"^(?:[0-9a-f]{8,}|\{[0-9a-f-]{16,}\}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", re.I)
_PKG_HASH_SUFFIX_RE = re.compile(r"_[a-z0-9]{8,20}$", re.I)
_DOT_HASH_SUFFIX_RE = re.compile(r"\.[0-9a-f]{8,}$", re.I)


def _clean_unknown_app_name(raw: str) -> str:
    """将未知 SMTC AUMID 或可执行文件路径清洗为简短可读名称。"""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in raw).strip().strip('"').strip("'")
    if not cleaned:
        return ""
    candidate = cleaned
    if "!" in cleaned:
        pkg, entry = cleaned.split("!", 1)
        entry_part = re.sub(r"\.exe$", "", entry.strip().rsplit("\\", 1)[-1].rsplit("/", 1)[-1], flags=re.I)
        entry_leaf = entry_part.rsplit(".", 1)[-1].strip()
        if (
            len(entry_leaf) >= 2
            and entry_leaf.lower() not in _GENERIC_AUMID_ENTRIES
            and not _HEX_OR_GUID_RE.match(entry_leaf)
        ):
            candidate = entry_leaf
        else:
            candidate = pkg.strip()
    if "\\" in candidate or "/" in candidate:
        candidate = re.split(r"[\\/]+", candidate.rstrip("\\/"))[-1]
    candidate = re.sub(r"\.(?:exe|app)$", "", candidate, flags=re.I)
    candidate = _PKG_HASH_SUFFIX_RE.sub("", candidate)
    candidate = _DOT_HASH_SUFFIX_RE.sub("", candidate)
    if "." in candidate:
        parts = [
            p.strip()
            for p in candidate.split(".")
            if p.strip() and not _HEX_OR_GUID_RE.match(p.strip())
        ]
        meaningful = [p for p in parts if p.lower() not in _GENERIC_AUMID_PREFIXES]
        if meaningful:
            candidate = meaningful[-1]
        elif parts:
            candidate = parts[-1]
    candidate = _PKG_HASH_SUFFIX_RE.sub("", candidate)
    candidate = re.sub(r"_+", " ", candidate)
    candidate = " ".join(candidate.split()).strip(" -._")
    if not candidate or _HEX_OR_GUID_RE.match(candidate) or not any(ch.isalnum() for ch in candidate):
        return ""
    return candidate[:24]


def friendly_app_name(source_app: str, *, default: str = "") -> str:
    """将 SMTC 原始 AUMID / 可执行文件名映射为简洁易懂的播放器名称（纯标准库，零 Qt 依赖）。"""
    if not isinstance(source_app, str):
        return default
    raw = source_app.strip()
    if not raw:
        return default
    lower = raw.lower()
    for need_boundary, tokens, label in _FRIENDLY_APP_RULES:
        for token in tokens:
            if not need_boundary:
                if token in lower:
                    return label
            else:
                if re.search(rf"(?:^|[\\/!._ -]){re.escape(token)}(?:\d*(?:\.exe)?)?(?:$|[\\/!._ -])", lower):
                    return label
    cleaned = _clean_unknown_app_name(raw)
    return cleaned or default


class QQMusicSync:
    PAUSE_SECONDS = 1.2
    PAUSE_STANDBY_SECONDS = 8.0
    SESSION_GONE_SECONDS = 3.5
    REQUEST_SECONDS = 35.
    CONFIRM_SECONDS = 10.

    def __init__(self, *, pause_grace_seconds=None):
        self.pause_grace_seconds = (
            self.PAUSE_SECONDS
            if pause_grace_seconds is None
            else max(self.PAUSE_SECONDS, float(pause_grace_seconds))
        )
        self.pending = None
        self.singing = False
        self._sequence = 0
        self._clicked = False
        self._deadline = 0.
        self._status = "unknown"
        self._quiet_since = None
        self._dismissed = False
        self._last_now = 0.

    def request(self, now):
        """Start an explicit playlist request. Repeated clicks share its token."""
        if self.pending is None:
            self._sequence += 1
            self.pending = self._sequence
            self._deadline = now + self.REQUEST_SECONDS
            self._clicked = False
        self._last_now = now
        return self.pending

    def playlist_result(self, token, ok, now, *, allow_follow):
        """The UI helper acknowledges the click separately from actual playback."""
        if token != self.pending or self.pending is None:
            return None
        self._last_now = now
        if now >= self._deadline:
            return self._request_failed("timeout")
        if not ok:
            return self._request_failed("failed")
        if not self._clicked:
            self._clicked = True
            self._deadline = now + self.CONFIRM_SECONDS
        return self.poll(now, allow_follow=allow_follow)

    def dismiss(self, now=None):
        """User/scheduler takes the pet away. Keep QQ's current queue untouched."""
        if now is None:
            now = self._last_now
        self._last_now = now
        if self.singing or self.pending is not None or self._status == "playing":
            self._dismissed = True
            # A click already sent to QQ could still complete after cancellation.
            # Give the current pause a fresh grace period before following again.
            if self._quiet_since is not None and self.pending is not None:
                self._quiet_since = now
        self.pending = None
        self.singing = False

    def _request_failed(self, action):
        self.pending = None
        if self._status == "playing":
            # A previous queue may still be playing even if playlist navigation
            # failed. It must not transform the pet on the following timer tick.
            self._dismissed = True
        return action

    def _quiet_deadline(self):
        if self._quiet_since is None:
            return None
        if self._status == "absent":
            delay = self.SESSION_GONE_SECONDS
        elif self._status == "paused" and self.singing:
            delay = self.pause_grace_seconds
        else:
            delay = self.PAUSE_SECONDS
        return self._quiet_since + delay

    def _standby_deadline(self):
        if (
            self._quiet_since is None
            or not self.singing
            or self._status != "paused"
            or self.pause_grace_seconds <= self.PAUSE_SECONDS
        ):
            return None
        return self._quiet_since + self.PAUSE_SECONDS

    def _settled(self, now):
        deadline = self._quiet_deadline()
        return deadline is not None and now >= deadline

    @property
    def paused_standby(self) -> bool:
        """是否处于短暂停已确认、但仍在柔缓待机宽限期内的唱歌待机态。"""
        if not self.singing or self._status != "paused" or self._quiet_since is None:
            return False
        if self.pause_grace_seconds <= self.PAUSE_SECONDS:
            return False
        return (
            self._quiet_since + self.PAUSE_SECONDS <= self._last_now
            < self._quiet_since + self.pause_grace_seconds
        )

    @property
    def soft_pause(self) -> bool:
        """paused_standby 的别名，便于外部状态观测。"""
        return self.paused_standby

    @property
    def next_deadline(self):
        """Monotonic deadline for a one-shot timer; None while waiting only for events."""
        if self.pending is not None:
            return self._deadline
        if self.singing or self._dismissed:
            standby = self._standby_deadline()
            if standby is not None and self._last_now < standby:
                return standby
            deadline = self._quiet_deadline()
            if deadline is not None and self._last_now < deadline:
                return deadline
        return None

    def observe(self, status, now, *, allow_follow):
        """Receive only QQ Music's status. Track title changes are irrelevant."""
        if status != self._status:
            if self._settled(now):
                # The pause may have elapsed while the UI thread was asleep.
                self._dismissed = False
            quiet = status in ("paused", "stopped", "absent")
            if not quiet:
                self._quiet_since = None
            elif self._quiet_since is None or (status == "absent") != (self._status == "absent"):
                self._quiet_since = now
            self._status = status
        return self.poll(now, allow_follow=allow_follow)

    def poll(self, now, *, allow_follow):
        self._last_now = now
        if self.pending is not None:
            if now >= self._deadline:
                return self._request_failed("timeout")
            if self._clicked and self._status == "playing":
                self.pending = None
                self.singing = True
                self._dismissed = False
                return "manual_sing"
            return None

        if self._settled(now):
            self._dismissed = False
            if self.singing:
                self.singing = False
                return "normal"
        elif self._status == "playing" and not self.singing:
            if not allow_follow:
                self._dismissed = True
            elif not self._dismissed:
                self.singing = True
                return "follow_sing"
        # Opened, changing, and unreadable sessions aren't proof of a pause.
        return None

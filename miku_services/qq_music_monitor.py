"""Observe Windows SMTC media sessions (all mainstream players or QQ Music only) without csc.exe."""
from dataclasses import dataclass, field
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time

from PySide6.QtCore import QObject, QProcess, QTimer, Qt, Signal

from miku_core.music_title import clean_music_title, is_browser_media_app, is_likely_browser_music
from miku_core.win_com_utils import (
    CLSCTX_ALL as _CLSCTX_ALL,
    GUID as _GUID,
    S_OK as _S_OK,
    com_method as _com_method,
    com_mta_scope,
    com_query as _com_query,
    com_release as _com_release,
    load_ole32,
    make_guid as _make_guid,
)
from qq_music_sync import friendly_app_name as friendly_app_name


_STATES = frozenset(("playing", "paused", "stopped", "opened", "changing", "absent", "unknown"))
_CONTROL_ACTIONS = frozenset(("play", "pause", "previous", "next", "refresh"))
_MUSIC_SOURCES = frozenset(("all", "qq"))
_TRANSPORT_CAPS = frozenset(("play", "pause", "previous", "next"))
_PIPE_BUF_MAX_BYTES = 1024 * 1024

# 仅保留主流专用音乐播放器的 SMTC AUMID 关键词 -> Windows 进程名映射（彻底屏蔽浏览器与视频播放器）。
_APP_PROCESS_HINTS = (
    ("qqmusic", ("qqmusic",)),
    ("cloudmusic", ("cloudmusic", "neteasecloudmusic")),
    ("neteasecloudmusic", ("cloudmusic", "neteasecloudmusic")),
    ("163music", ("cloudmusic", "neteasecloudmusic")),
    ("kugou", ("kugou", "kgmusic")),
    ("kgmusic", ("kugou", "kgmusic")),
    ("kwmusic", ("kwmusic",)),
    ("kuwo", ("kwmusic", "kuwomusic")),
    ("kuwomusic", ("kwmusic", "kuwomusic")),
    ("sodamusic", ("sodamusic", "qishui")),
    ("qishui", ("sodamusic", "qishui")),
    ("lunamusic", ("sodamusic",)),
    ("migumusic", ("migumusic",)),
    ("qianqian", ("qianqian",)),
    ("bodian", ("bodian",)),
    ("spotify", ("spotify",)),
    ("spotifyab", ("spotify",)),
    ("spotifymusic", ("spotify",)),
    ("applemusic", ("applemusic",)),
    ("applemusicwin", ("applemusic",)),
    ("itunes", ("itunes",)),
    ("youtubemusic", ("youtube music", "youtubemusic")),
    ("youtube-music", ("youtube music", "youtubemusic")),
    ("ytmusic", ("ytmusic", "youtube music")),
    ("amazonmusic", ("amazon music", "amazonmusic")),
    ("soundcloud", ("soundcloud",)),
    ("deezer", ("deezer",)),
    ("qobuz", ("qobuz",)),
    ("tidal", ("tidal",)),
    ("plexamp", ("plexamp",)),
    ("roon", ("roon",)),
    ("yesplaymusic", ("yesplaymusic",)),
    ("lx-music", ("lx-music-desktop", "lx-music")),
    ("lx-music-desktop", ("lx-music-desktop", "lx-music")),
    ("lxmusic", ("lx-music-desktop", "lx-music")),
    ("luoxue", ("lx-music-desktop", "lx-music")),
    ("foobar2000", ("foobar2000",)),
    ("foobar", ("foobar2000",)),
    ("aimp", ("aimp",)),
    ("musicbee", ("musicbee",)),
    ("listen1", ("listen1",)),
    ("algermusic", ("algermusic",)),
    ("musicfree", ("musicfree",)),
    ("hyplayer", ("hyplayer",)),
    ("saltplayer", ("saltplayer",)),
    ("feeluown", ("feeluown",)),
    ("dopamine", ("dopamine",)),
    ("strawberry", ("strawberry",)),
    ("clementine", ("clementine",)),
    ("winamp", ("winamp",)),
    ("cider", ("cider",)),
    ("feishin", ("feishin",)),
    ("harmonoid", ("harmonoid",)),
    ("mediamonkey", ("mediamonkey",)),
    ("audirvana", ("audirvana",)),
)

# 浏览器与 B 站客户端进程映射（仅在 allow_browser=True 且非 qq 模式下启用）
_BROWSER_PROCESS_HINTS = (
    ("googlechrome", ("chrome",)),
    ("chromium", ("chrome", "chromium")),
    ("chrome", ("chrome",)),
    ("microsoftedge", ("msedge",)),
    ("msedge", ("msedge",)),
    ("edge", ("msedge",)),
    ("firefox", ("firefox",)),
    ("brave", ("brave",)),
    ("operagx", ("opera",)),
    ("operastable", ("opera",)),
    ("opera", ("opera",)),
    ("vivaldi", ("vivaldi",)),
    ("arc", ("arc",)),
    ("360chrome", ("360chrome",)),
    ("360se", ("360se",)),
    ("qqbrowser", ("qqbrowser",)),
    ("sogouexplorer", ("sogouexplorer",)),
    ("quark", ("quark",)),
    ("ucbrowser", ("ucbrowser",)),
    ("bilibili", ("bilibili",)),
)

_MUSIC_PLAYER_RE = re.compile(
    r"(?:^|[\\/!._ -])("
    r"qqmusic|cloudmusic|neteasecloudmusic|163music|kugou|kugoumusic|kgmusic|kwmusic|kuwo|kuwomusic|"
    r"sodamusic|qishui|lunamusic|com\.luna\.music|migumusic|qianqian|qianqianmusic|ttplayer|bodian|bodianmusic|"
    r"spotify|spotifyab|spotifymusic|applemusic|applemusicwin|appleinc\.applemusic|itunes|"
    r"youtubemusic|youtube-music|youtube music|ytmusic|ytmdesktop|amazonmusic|amazon\.music|"
    r"soundcloud|deezer|qobuz|tidal|plexamp|roon|"
    r"yesplaymusic|lx-music|lx-music-desktop|lxmusic|luoxue|listen1|algermusic|algermusicplayer|"
    r"musicfree|musicfreedesktop|hyplayer|saltplayer|feeluown|foobar2000|foobar|aimp\d*|musicbee|"
    r"dopamine|strawberry|clementine|winamp|cider|feishin|harmonoid|mediamonkey|audirvana"
    r")(?:\.exe)?(?:$|[_!.\s-])",
    re.IGNORECASE,
)


def is_supported_music_app(source_app: str, *, allow_browser: bool = False) -> bool:
    """判断 SMTC 来源是否属于主流纯音乐播放器白名单（可选放行受控浏览器/B 站音乐会话）。"""
    raw = (source_app or "").strip()
    if not raw:
        return False
    if _MUSIC_PLAYER_RE.search(raw):
        return True
    return bool(allow_browser and is_browser_media_app(raw))


def normalize_music_source(mode) -> str:
    """将音乐联动来源规范为 'all'（主流音乐播放器 SMTC）或 'qq'（仅 QQ 音乐）。"""
    text = str(mode or "").strip().lower()
    return text if text in _MUSIC_SOURCES else "all"


def process_names_from_app_id(
    source_app: str = "",
    source_mode: str = "all",
    *,
    allow_browser: bool = False,
) -> set[str]:
    """根据 SMTC 的 SourceAppUserModelId 与来源模式推导目标音乐播放器进程名集合（不含 .exe，小写）。"""
    mode = normalize_music_source(source_mode)
    if mode == "qq":
        return {"qqmusic"}
    raw = (source_app or "").strip()
    if not raw or not is_supported_music_app(raw, allow_browser=allow_browser):
        return set()
    lower = raw.lower()
    names: set[str] = set()
    hints = _APP_PROCESS_HINTS + (_BROWSER_PROCESS_HINTS if allow_browser else ())
    for token, procs in hints:
        if re.search(rf"(?:^|[\\/!._ -]){re.escape(token)}(?:\d*(?:\.exe)?)?(?:$|[_!.\s-])", lower):
            names.update(procs)
    # 仅对通过白名单的音乐播放器补充可执行文件 stem
    exe_match = re.search(r"([^\\/!]+)\.exe(?:$|[^a-z0-9_])", lower)
    if exe_match:
        stem = exe_match.group(1).strip()
        if stem:
            names.add(stem)
    return names


# ---------------------------------------------------------------------------
# Pure ctypes Windows Core Audio (WASAPI) helpers — zero C# / csc.exe usage.
# ---------------------------------------------------------------------------

_CLSID_MMDeviceEnumerator = _make_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = _make_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioSessionManager2 = _make_guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
_IID_IAudioSessionControl2 = _make_guid("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
_IID_ISimpleAudioVolume = _make_guid("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")
_IID_IAudioMeterInformation = _make_guid("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")

_TH32CS_SNAPPROCESS = 0x00000002


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_kernel32 = None
_ole32 = load_ole32()
if os.name == "nt":
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        _kernel32.Process32FirstW.restype = wintypes.BOOL
        _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        _kernel32.Process32NextW.restype = wintypes.BOOL
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL
        _kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    except OSError:
        _kernel32 = None


def _find_session_pids(process_names: set[str]) -> set[int]:
    """枚举当前登录会话中匹配进程名集合（不含 .exe，小写）的 PID。"""
    if os.name != "nt" or _kernel32 is None or not process_names:
        return set()
    my_sid = wintypes.DWORD(0)
    if not _kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(my_sid)):
        return set()
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    invalid = wintypes.HANDLE(-1).value
    if not snap or snap == invalid:
        return set()
    pids: set[int] = set()
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            exe = entry.szExeFile.lower()
            stem = exe[:-4] if exe.endswith(".exe") else exe
            if stem in process_names:
                sid = wintypes.DWORD(0)
                if _kernel32.ProcessIdToSessionId(entry.th32ProcessID, ctypes.byref(sid)) and sid.value == my_sid.value:
                    pids.add(int(entry.th32ProcessID))
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snap)
    return pids


def _collect_matching_audio_sessions(pids: set[int]) -> list[ctypes.c_void_p]:
    """收集当前所有活跃输出设备上属于目标 PID 的单进程音频会话（调用方负责 Release）。"""
    if os.name != "nt" or _ole32 is None or not pids:
        return []
    enum_ptr = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(
        ctypes.byref(_CLSID_MMDeviceEnumerator),
        None,
        _CLSCTX_ALL,
        ctypes.byref(_IID_IMMDeviceEnumerator),
        ctypes.byref(enum_ptr),
    )
    if hr != _S_OK or not enum_ptr.value:
        return []
    col_ptr = ctypes.c_void_p()
    active: list[ctypes.c_void_p] = []
    idle: list[ctypes.c_void_p] = []
    try:
        hr = _com_method(
            enum_ptr, 3, ctypes.c_long, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)
        )(enum_ptr, 0, 1, ctypes.byref(col_ptr))
        if hr != _S_OK or not col_ptr.value:
            return []
        dev_count = wintypes.UINT(0)
        if _com_method(col_ptr, 3, ctypes.c_long, ctypes.POINTER(wintypes.UINT))(col_ptr, ctypes.byref(dev_count)) != _S_OK:
            return []
        for i in range(dev_count.value):
            dev_ptr = ctypes.c_void_p()
            mgr_ptr = ctypes.c_void_p()
            senum_ptr = ctypes.c_void_p()
            try:
                if _com_method(col_ptr, 4, ctypes.c_long, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(
                    col_ptr, i, ctypes.byref(dev_ptr)
                ) != _S_OK or not dev_ptr.value:
                    continue
                if _com_method(
                    dev_ptr, 3, ctypes.c_long, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(dev_ptr, ctypes.byref(_IID_IAudioSessionManager2), _CLSCTX_ALL, None, ctypes.byref(mgr_ptr)) != _S_OK or not mgr_ptr.value:
                    continue
                if _com_method(mgr_ptr, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                    mgr_ptr, ctypes.byref(senum_ptr)
                ) != _S_OK or not senum_ptr.value:
                    continue
                scnt = ctypes.c_int(0)
                if _com_method(senum_ptr, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(senum_ptr, ctypes.byref(scnt)) != _S_OK:
                    continue
                for j in range(scnt.value):
                    s_ptr = ctypes.c_void_p()
                    c2_ptr = None
                    try:
                        if _com_method(senum_ptr, 4, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                            senum_ptr, j, ctypes.byref(s_ptr)
                        ) != _S_OK or not s_ptr.value:
                            continue
                        c2_ptr = _com_query(s_ptr, _IID_IAudioSessionControl2)
                        if c2_ptr is None:
                            continue
                        pid = wintypes.DWORD(0)
                        # 仅允许 S_OK (0) 单进程会话，跳过共享多进程系统会话（如 0x0889000D）。
                        if _com_method(c2_ptr, 14, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))(c2_ptr, ctypes.byref(pid)) != _S_OK:
                            continue
                        if int(pid.value) not in pids:
                            continue
                        st = ctypes.c_int(-1)
                        if _com_method(c2_ptr, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(c2_ptr, ctypes.byref(st)) != _S_OK:
                            continue
                        if st.value not in (0, 1):
                            continue
                        target_list = active if st.value == 1 else idle
                        target_list.append(s_ptr)
                        s_ptr = ctypes.c_void_p()  # 转移所有权给调用方
                    finally:
                        _com_release(c2_ptr)
                        _com_release(s_ptr)
            finally:
                _com_release(senum_ptr)
                _com_release(mgr_ptr)
                _com_release(dev_ptr)
        chosen = active if active else idle
        retained = list(chosen)
        chosen.clear()
        return retained
    finally:
        for item in active:
            _com_release(item)
        for item in idle:
            _com_release(item)
        _com_release(col_ptr)
        _com_release(enum_ptr)


def access_audio_session_volume(source_app: str = "", source_mode: str = "all", requested: int = -1) -> int | None:
    """使用纯 ctypes WASAPI COM 读写目标播放器应用独立音量（0..100），无法唯一确定时返回 None。"""
    if os.name != "nt" or _ole32 is None:
        return None
    if requested < -1 or requested > 100:
        return None
    proc_names = process_names_from_app_id(source_app, source_mode)
    if not proc_names:
        return None
    pids = _find_session_pids(proc_names)
    if not pids:
        return None
    with com_mta_scope(_ole32) as (com_ok, _hr_init):
        if not com_ok:
            return None
        sessions = []
        fader = None
        try:
            sessions = _collect_matching_audio_sessions(pids)
            if len(sessions) != 1:
                return None
            fader = _com_query(sessions[0], _IID_ISimpleAudioVolume)
            if fader is None:
                return None
            if requested >= 0:
                hr = _com_method(fader, 3, ctypes.c_long, ctypes.c_float, ctypes.c_void_p)(
                    fader, ctypes.c_float(requested / 100.0), None
                )
                if hr != _S_OK:
                    return None
            level = ctypes.c_float(-1.0)
            if _com_method(fader, 4, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(fader, ctypes.byref(level)) != _S_OK:
                return None
            if not math.isfinite(level.value):
                return None
            return max(0, min(100, int(math.floor(level.value * 100.0 + 0.5))))
        except Exception:
            return None
        finally:
            _com_release(fader)
            for item in sessions:
                _com_release(item)


class _CoreAudioPeakSampler:
    """后台线程内持有的纯 ctypes WASAPI 音频峰值采样器，零 csc.exe。"""

    def __init__(self):
        self._sessions: list[ctypes.c_void_p] = []
        self._next_scan = 0.0
        self._target_key = ("", "")
        self._target_allow_browser = False

    def read(self, source_app: str, source_mode: str, *, allow_browser: bool = False) -> float | None:
        if os.name != "nt" or _ole32 is None:
            return None
        now = time.monotonic()
        key = (source_app or "", normalize_music_source(source_mode))
        allow_flag = bool(allow_browser)
        if key != self._target_key or allow_flag != self._target_allow_browser or now >= self._next_scan:
            self.clear()
            self._target_key = key
            self._target_allow_browser = allow_flag
            self._next_scan = now + 1.8
            proc_names = process_names_from_app_id(key[0], key[1], allow_browser=allow_flag)
            pids = _find_session_pids(proc_names) if proc_names else set()
            if pids:
                self._sessions = _collect_matching_audio_sessions(pids)
        if not self._sessions:
            return None
        highest = -1.0
        for session in self._sessions:
            c2 = fader = meter = None
            try:
                c2 = _com_query(session, _IID_IAudioSessionControl2)
                fader = _com_query(session, _IID_ISimpleAudioVolume)
                meter = _com_query(session, _IID_IAudioMeterInformation)
                if c2 is None or fader is None or meter is None:
                    self._next_scan = 0.0
                    continue
                st = ctypes.c_int(2)
                if _com_method(c2, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(c2, ctypes.byref(st)) != _S_OK or st.value == 2:
                    self._next_scan = 0.0
                    continue
                muted = wintypes.BOOL(False)
                vol = ctypes.c_float(0.0)
                peak = ctypes.c_float(0.0)
                if _com_method(fader, 6, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(fader, ctypes.byref(muted)) != _S_OK:
                    self._next_scan = 0.0
                    continue
                if _com_method(fader, 4, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(fader, ctypes.byref(vol)) != _S_OK:
                    self._next_scan = 0.0
                    continue
                if _com_method(meter, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(meter, ctypes.byref(peak)) != _S_OK:
                    self._next_scan = 0.0
                    continue
                val = 0.0 if (st.value != 1 or muted.value or vol.value <= 0.0) else float(peak.value)
                if math.isfinite(val) and 0.0 <= val <= 1.0:
                    highest = max(highest, val)
            except Exception:
                self._next_scan = 0.0
                continue
            finally:
                _com_release(meter)
                _com_release(fader)
                _com_release(c2)
        return highest if highest >= 0.0 else None

    def clear(self):
        for item in self._sessions:
            _com_release(item)
        self._sessions.clear()
        self._next_scan = 0.0


@dataclass(frozen=True)
class TrackInfo:
    title: str = ""
    position: float | None = None
    duration: float | None = None
    rate: float = 1.0
    sampled_at: float = field(default_factory=lambda: time.monotonic())
    source_app: str = ""
    artist: str = ""
    playback_type: str = ""
    raw_title: str = ""

    def position_at(self, now=None):
        if self.position is None:
            return None
        if now is None:
            now = time.monotonic()
        position = max(0., self.position + max(0., now - self.sampled_at) * self.rate)
        return min(self.duration, position) if self.duration is not None else position


def _nonnegative(value):
    if type(value) in (int, float) and 0 <= value <= 1e14 and math.isfinite(value):
        return float(value)
    return None


class _PipeProcess(QObject):
    """标准 Win32 匿名管道子进程适配器（兼容 QProcess 最小接口）。

    Windows PowerShell 5.1 的 [Console]::In.ReadLine() 无法读取 Qt QProcess
    的 Overlapped 命名管道，使用 subprocess.Popen 标准 Win32 匿名管道即可实现
    单进程双向实时命令控制与状态流式输出。
    """

    readyReadStandardOutput = Signal()
    finished = Signal(int, object)
    errorOccurred = Signal(object)
    _chunk_ready = Signal(int)
    _reader_done = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._stdin_lock = threading.Lock()
        self._proc = None
        self._thread = None
        self._gen = 0
        self._buf = bytearray()
        self._finished_emitted = True
        self._chunk_ready.connect(self._on_chunk, Qt.ConnectionType.QueuedConnection)
        self._reader_done.connect(self._on_reader_done, Qt.ConnectionType.QueuedConnection)

    def _close_stdin(self, proc):
        if proc is None:
            return
        with self._stdin_lock:
            stdin = getattr(proc, "stdin", None)
            if stdin is not None:
                try:
                    stdin.close()
                except (OSError, ValueError, RuntimeError):
                    pass

    def setStandardErrorFile(self, *_args, **_kwargs):
        pass

    def state(self):
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            return QProcess.ProcessState.Running
        return QProcess.ProcessState.NotRunning

    def start(self, program, arguments):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._gen += 1
            gen = self._gen
            self._buf.clear()
            self._finished_emitted = False
        try:
            proc = subprocess.Popen(
                [str(program), *[str(a) for a in arguments]],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            with self._lock:
                self._finished_emitted = True
            self.errorOccurred.emit(QProcess.ProcessError.FailedToStart)
            return
        reader = threading.Thread(
            target=self._read_loop,
            args=(gen, proc),
            name="MikuMusicPipeReader",
            daemon=True,
        )
        with self._lock:
            self._proc = proc
            self._thread = reader
        reader.start()

    def _read_loop(self, gen, proc):
        try:
            stdout = proc.stdout
            if stdout is not None:
                with stdout:
                    while True:
                        chunk = stdout.read1(4096) if hasattr(stdout, "read1") else stdout.readline()
                        if not chunk:
                            break
                        with self._lock:
                            if gen != self._gen:
                                break
                            self._buf.extend(chunk)
                            if len(self._buf) > _PIPE_BUF_MAX_BYTES:
                                overflow = len(self._buf) - _PIPE_BUF_MAX_BYTES
                                nl = self._buf.find(b"\n", overflow)
                                if nl >= 0:
                                    del self._buf[: nl + 1]
                                else:
                                    del self._buf[:overflow]
                        try:
                            self._chunk_ready.emit(gen)
                        except RuntimeError:
                            return
        except (OSError, ValueError):
            pass
        finally:
            self._close_stdin(proc)
            code = proc.wait()
            try:
                self._reader_done.emit(gen, int(code))
            except RuntimeError:
                pass

    def _on_chunk(self, gen):
        with self._lock:
            if gen != self._gen:
                return
            has_data = bool(self._buf)
        if has_data:
            self.readyReadStandardOutput.emit()

    def _on_reader_done(self, gen, code):
        with self._lock:
            if gen != self._gen:
                return
            has_data = bool(self._buf)
            already = self._finished_emitted
            if not already:
                self._finished_emitted = True
                self._proc = None
        if has_data:
            self.readyReadStandardOutput.emit()
        if not already:
            self.finished.emit(code, QProcess.ExitStatus.NormalExit)

    def canReadLine(self):
        with self._lock:
            return b"\n" in self._buf

    def readLine(self):
        with self._lock:
            idx = self._buf.find(b"\n")
            if idx < 0:
                return b""
            line = bytes(self._buf[: idx + 1])
            del self._buf[: idx + 1]
            return line

    def write(self, data):
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return -1
        raw = bytes(data)
        with self._stdin_lock:
            stdin = getattr(proc, "stdin", None)
            if stdin is None or getattr(stdin, "closed", False) or proc.poll() is not None:
                return -1
            try:
                stdin.write(raw)
                stdin.flush()
                return len(raw)
            except (OSError, ValueError, RuntimeError):
                return -1

    def closeWriteChannel(self):
        with self._lock:
            proc = self._proc
        self._close_stdin(proc)

    def kill(self):
        with self._lock:
            proc = self._proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
            except (OSError, ValueError, RuntimeError):
                pass
            self._close_stdin(proc)

    def waitForFinished(self, msecs=30000):
        with self._lock:
            proc = self._proc
            reader = self._thread
            gen = self._gen
        if proc is None and (reader is None or not reader.is_alive()):
            self._drain_if_finished(gen)
            return True
        timeout = None if msecs < 0 else (msecs / 1000.0)
        deadline = None if timeout is None else (time.monotonic() + timeout)
        if proc is not None:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return False
        if reader is not None and reader.is_alive():
            rem = None if deadline is None else max(0.05, deadline - time.monotonic())
            reader.join(timeout=rem)
            if reader.is_alive():
                return False
        self._drain_if_finished(gen)
        return True

    def _drain_if_finished(self, gen):
        with self._lock:
            if gen != self._gen:
                return
            has_data = bool(self._buf)
            already = self._finished_emitted
            code = self._proc.returncode if self._proc is not None and self._proc.returncode is not None else 0
            if not already:
                self._finished_emitted = True
                self._proc = None
        if has_data:
            self.readyReadStandardOutput.emit()
        if not already:
            self.finished.emit(int(code), QProcess.ExitStatus.NormalExit)


class QQMusicMonitor(QObject):
    """单一常驻 SMTC 监测与双向控制会话（支持全平台播放器与仅 QQ 音乐，零 csc.exe）。"""

    playback_changed = Signal(str)
    track_changed = Signal(object)
    control_reply = Signal(object)
    _peak_sampled = Signal(int, object)

    def __init__(self, parent=None, source_mode="all", *, allow_browser: bool = False):
        super().__init__(parent)
        self.source_mode = normalize_music_source(source_mode)
        self.allow_browser = bool(allow_browser)
        self.state = "unknown"
        self.track = TrackInfo(rate=0.)
        self._source_point = None
        self._point_title = ""
        self._title_at = float("-inf")
        self._browser_filtered = False
        self._peak_at = None
        self._peak_start = self._peak_target = 0.
        self._wanted = False
        self._retry_ms = 1500
        self._ctrl_seq = 0
        self._process = _PipeProcess(self)
        self._process.setStandardErrorFile(QProcess.nullDevice())
        self._process.readyReadStandardOutput.connect(self._read_state)
        self._process.finished.connect(self._disconnected)
        self._process.errorOccurred.connect(self._process_error)
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._process.kill)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._launch)

        # Python 侧纯 ctypes WASAPI Peak 采样线程（仅 start() 后在 playing 态按需唤醒）
        self._peak_lock = threading.Lock()
        self._peak_active = False
        self._peak_source_app = ""
        self._peak_source_mode = self.source_mode
        self._peak_allow_browser = self.allow_browser
        self._peak_wake: threading.Event | None = None
        self._peak_stop: threading.Event | None = None
        self._peak_thread = None
        self._peak_sampled.connect(self._on_native_peak, Qt.ConnectionType.QueuedConnection)

    def set_music_source(self, mode):
        """设置音乐联动来源：'all'（全部主流 SMTC 播放器）或 'qq'（仅 QQ 音乐），支持运行期热切换。"""
        normalized = normalize_music_source(mode)
        changed = normalized != self.source_mode
        self.source_mode = normalized
        with self._peak_lock:
            self._peak_source_mode = normalized
        if changed and self.is_running():
            try:
                self._process.write(f"source {normalized}\n".encode("ascii"))
            except (OSError, ValueError, RuntimeError):
                pass
        if normalized == "qq" and is_browser_media_app(self.track.source_app):
            self._browser_filtered = False
            self._set_state("absent")
        return normalized

    def set_allow_browser(self, enabled: bool) -> bool:
        """热切换是否允许监听浏览器/B 站网页音乐 SMTC 会话（默认关闭）。"""
        flag = bool(enabled)
        changed = flag != self.allow_browser
        self.allow_browser = flag
        with self._peak_lock:
            self._peak_allow_browser = flag
        if changed and self.is_running():
            try:
                self._process.write(f"browser {1 if flag else 0}\n".encode("ascii"))
            except (OSError, ValueError, RuntimeError):
                pass
        if not flag and (self._browser_filtered or is_browser_media_app(self.track.source_app)):
            self._browser_filtered = False
            self._set_state("absent")
        return flag

    def is_running(self):
        return self._wanted and self._process.state() == QProcess.ProcessState.Running

    def send_control_command(self, command: str):
        """复用常驻 watch_qq_music.ps1 进程发送 SMTC 控制命令，消除第二个 PowerShell 进程。"""
        if command not in _CONTROL_ACTIONS or not self.is_running():
            return None
        self._ctrl_seq += 1
        seq = self._ctrl_seq
        payload = f"cmd {seq} {command}\n".encode("ascii")
        try:
            written = self._process.write(payload)
        except (OSError, ValueError, RuntimeError):
            return None
        if written <= 0:
            return None
        return seq

    def start(self):
        if self._wanted or os.name != "nt":
            return
        self._wanted = True
        self._ensure_peak_thread()
        self._launch()

    def _ensure_peak_thread(self):
        if os.name != "nt" or _ole32 is None:
            return
        with self._peak_lock:
            if (
                self._peak_thread is not None
                and self._peak_thread.is_alive()
                and self._peak_stop is not None
                and not self._peak_stop.is_set()
            ):
                return
            stop_event = threading.Event()
            wake_event = threading.Event()
            self._peak_stop = stop_event
            self._peak_wake = wake_event
            thread = threading.Thread(
                target=self._peak_loop,
                args=(stop_event, wake_event),
                name="MikuAudioPeakSampler",
                daemon=True,
            )
            self._peak_thread = thread
        thread.start()

    def _sync_peak_worker(self):
        with self._peak_lock:
            self._peak_active = self._wanted and self.state == "playing"
            self._peak_source_app = self.track.source_app
            self._peak_source_mode = self.source_mode
            self._peak_allow_browser = self.allow_browser
            wake = self._peak_wake
            active = self._peak_active
        if active and wake is not None:
            wake.set()

    def _peak_loop(self, stop_event: threading.Event, wake_event: threading.Event):
        with com_mta_scope(_ole32) as (com_ok, _hr_init):
            if not com_ok:
                return
            sampler = _CoreAudioPeakSampler()
            try:
                while not stop_event.is_set():
                    with self._peak_lock:
                        active = self._peak_active
                        source_app = self._peak_source_app
                        source_mode = self._peak_source_mode
                        allow_browser = self._peak_allow_browser
                    if not active:
                        sampler.clear()
                        wake_event.clear()
                        if stop_event.is_set():
                            break
                        wake_event.wait(timeout=0.5)
                        continue
                    if allow_browser:
                        try:
                            peak = sampler.read(source_app, source_mode, allow_browser=True)
                        except TypeError:
                            peak = sampler.read(source_app, source_mode)
                    else:
                        peak = sampler.read(source_app, source_mode)
                    if peak is not None and not stop_event.is_set():
                        units = max(0, min(1000, int(round(peak * 1000))))
                        stamp_ms = int(time.time() * 1000)
                        try:
                            self._peak_sampled.emit(units, stamp_ms)
                        except RuntimeError:
                            return
                    stop_event.wait(timeout=0.04)
            finally:
                sampler.clear()

    def _on_native_peak(self, units, stamp_ms):
        if self._wanted and self.state == "playing":
            self._accept_peak(f"peak {units} {stamp_ms}")

    def _launch(self):
        if not self._wanted or self._process.state() != QProcess.ProcessState.NotRunning:
            return
        from app_paths import app_root
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        helper = app_root() / "tools" / "watch_qq_music.ps1"
        args = [
            "-NoLogo", "-NoProfile", "-MTA", "-NonInteractive", "-WindowStyle", "Hidden",
            "-ExecutionPolicy", "RemoteSigned", "-File", str(helper),
            "-OwnerProcessId", str(os.getpid()),
            "-IncludeTrack",
            "-SourceMode", self.source_mode,
            "-AcceptCommands",
        ]
        if self.allow_browser and self.source_mode != "qq":
            args.append("-AllowBrowser")
        self._process.start(str(powershell), args)
        # WinRT registration may briefly hang after an audio-service restart.
        self._watchdog.start(16000)

    def _set_state(self, value, track=None):
        changed = value != self.state
        self.state = value
        if value != "playing":
            self._peak_at = None
        old = self.track
        if value in ("unknown", "absent", "changing", "stopped"):
            track = TrackInfo(rate=0.)
            self._title_at = float("-inf")
            if value != "changing":
                self._source_point = None
                self._point_title = ""
        elif changed and track is None and value != "playing":
            now = time.monotonic()
            track = TrackInfo(
                old.title,
                old.position_at(now),
                old.duration,
                0.,
                now,
                old.source_app,
                old.artist,
                old.playback_type,
                old.raw_title,
            )
        if track is not None:
            # A frozen or unknown timeline needs no redraw on duplicate heartbeats.
            stable = (old.title == track.title and old.position == track.position
                      and old.duration == track.duration and old.rate == track.rate
                      and old.source_app == track.source_app
                      and old.artist == track.artist
                      and old.playback_type == track.playback_type
                      and (not track.rate or track.position is None))
            if not stable:
                self.track = track
                self.track_changed.emit(track)
        self._sync_peak_worker()
        if changed:
            self.playback_changed.emit(value)

    def sound_level(self, now=None):
        """Smoothed media session level, or None when the score should drive the pose."""
        if self.state in ("paused", "stopped", "changing"):
            return 0.
        if self.state != "playing" or self._peak_at is None:
            return None
        now = time.monotonic() if now is None else now
        age = max(0., now - self._peak_at)
        if age > .50:
            return None
        tau = .038 if self._peak_target > self._peak_start else .110
        return self._peak_target + (self._peak_start - self._peak_target) * math.exp(-age / tau)

    def _accept_peak(self, value):
        _, units, stamp = value.split()
        units, stamp = int(units), int(stamp)
        if self.state != "playing" or not 0 <= units <= 1000 or not 0 < stamp <= 10**14:
            return False
        age = time.time() - stamp / 1000.
        if not -.5 <= age <= .50:
            return False
        sampled = time.monotonic() - max(0., age)
        if self._peak_at is not None and sampled < self._peak_at - .002:
            return False
        self._peak_start = self.sound_level(sampled) or 0.
        # A small dead zone closes the mouth on the noise floor. Compress the
        # linear meter scale gently to preserve articulation on quiet records.
        self._peak_target = math.sqrt(max(0., (units - 4) / 996.))
        self._peak_at = sampled
        return True

    def _accept_control_reply(self, value):
        payload = json.loads(value[5:])
        if not isinstance(payload, dict):
            return False
        seq = payload.get("seq")
        ok = payload.get("ok")
        caps = payload.get("capabilities")
        source_app = payload.get("source_app", "")
        if type(seq) is not int or seq <= 0 or type(ok) is not bool:
            return False
        if not isinstance(caps, list) or not set(caps) <= _TRANSPORT_CAPS:
            return False
        if not isinstance(source_app, str):
            return False
        self.control_reply.emit({
            "seq": seq,
            "ok": ok,
            "capabilities": list(caps),
            "source_app": source_app[:256],
        })
        return True

    def _accept_line(self, line):
        try:
            value = line.decode("utf-8").strip()
            if value.startswith("peak "):
                return self._accept_peak(value)
            if value.startswith("ctrl "):
                return self._accept_control_reply(value)
            if value in _STATES:
                if value in ("absent", "stopped", "unknown"):
                    self._browser_filtered = False
                elif self._browser_filtered:
                    return True
                self._set_state(value)
                return True
            if not value.startswith("{"):
                return False
            data = json.loads(value)
            state = data["state"]
            if not isinstance(state, str) or state not in _STATES:
                return False
            raw_title_in = data.get("title")
            if raw_title_in is not None and not isinstance(raw_title_in, str):
                return False
            artist_in = data.get("artist", "")
            if artist_in is None:
                artist_in = ""
            elif not isinstance(artist_in, str):
                return False
            else:
                artist_in = " ".join(artist_in[:512].split())
            pb_type_in = data.get("playback_type", "")
            if pb_type_in is None:
                pb_type_in = ""
            elif not isinstance(pb_type_in, str):
                return False
            else:
                pb_type_in = pb_type_in.strip().lower()[:32]
            source_app = data.get("source_app", "")
            if source_app is None:
                source_app = ""
            elif not isinstance(source_app, str):
                return False
            else:
                source_app = source_app.strip()[:256]
            duration = _nonnegative(data.get("duration")) or None
            position = _nonnegative(data.get("position"))
            rate = _nonnegative(data.get("rate")) if state == "playing" else 0.
            rate = 1. if rate is None else rate
            now = time.monotonic()
            stamp = _nonnegative(data.get("observed_ms"))
            age = min(16., max(0., time.time() - stamp / 1000.)) if stamp is not None else 0.
            sampled_at = now - age
            title_received = raw_title_in is not None
            if title_received:
                raw_title = " ".join(raw_title_in[:1024].split())
                title = clean_music_title(raw_title, artist=artist_in, source_app=source_app)
                artist = artist_in
                playback_type = pb_type_in
                self._title_at = now
            else:
                keep_prev = now - self._title_at < 3 and self.track.duration == duration
                raw_title = self.track.raw_title if keep_prev else ""
                title = self.track.title if keep_prev else ""
                artist = artist_in or (self.track.artist if keep_prev else "")
                playback_type = pb_type_in or (self.track.playback_type if keep_prev else "")

            # 受控浏览器 SMTC 二次音乐过滤：未开启或非音乐内容（网课/新闻/会议/直播间）立即拦截静默
            is_browser = is_browser_media_app(source_app) and not is_supported_music_app(source_app, allow_browser=False)
            if is_browser:
                if not self.allow_browser or self.source_mode == "qq":
                    self._browser_filtered = True
                    self._set_state("absent")
                    return True
                if state in ("playing", "paused", "opened") and not is_likely_browser_music(
                    raw_title or title,
                    artist=artist,
                    playback_type=playback_type,
                    app_id=source_app,
                ):
                    self._browser_filtered = True
                    self._set_state("absent")
                    return True
            self._browser_filtered = False

            anchor = _nonnegative(data.get("timeline_ms"))
            if anchor is not None and position is not None:
                point = (anchor, position, duration)
                if point == self._source_point and title and title != self._point_title:
                    # Metadata arrived before player replaced the previous song's timeline.
                    position = duration = None
                else:
                    if point == self._source_point and self.track.title == title and self.track.position is not None:
                        # A repeated anchor spans a pause/resume on some clients.
                        # Continue from our frozen clock, excluding time spent paused.
                        position = self.track.position_at(sampled_at)
                    elif stamp is not None:
                        position += max(0., (stamp - anchor) / 1000.) * rate
                    if title and title_received:
                        self._source_point, self._point_title = point, title
            track = TrackInfo(
                title,
                position,
                duration,
                rate,
                sampled_at,
                source_app,
                artist,
                playback_type,
                raw_title,
            )
            self._set_state(state, track)
            return True
        except (UnicodeError, ValueError, TypeError, KeyError, RecursionError):
            return False

    def _read_state(self):
        while self._process.canReadLine():
            line = bytes(self._process.readLine())
            if self._wanted and len(line) <= 16384 and self._accept_line(line):
                if line.startswith(b"peak ") or line.startswith(b"ctrl "):
                    continue  # The media heartbeat owns the watchdog independently.
                self._watchdog.start(16000)
                self._retry_ms = 1500

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._disconnected()

    def _disconnected(self, *_):
        self._watchdog.stop()
        self._set_state("unknown")
        self.control_reply.emit({"disconnected": True})
        if self._wanted and not self._retry.isActive():
            self._retry.start(self._retry_ms)
            self._retry_ms = min(30000, self._retry_ms * 2)

    def stop(self):
        self._wanted = False
        self._retry.stop()
        self._watchdog.stop()
        with self._peak_lock:
            self._peak_active = False
            stop_ev, self._peak_stop = self._peak_stop, None
            wake_ev, self._peak_wake = self._peak_wake, None
            thread, self._peak_thread = self._peak_thread, None
        if stop_ev is not None:
            stop_ev.set()
        if wake_ev is not None:
            wake_ev.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.3)
        if self._process.state() != QProcess.ProcessState.NotRunning:
            try:
                self._process.write(b"quit\n")
                self._process.closeWriteChannel()
            except (OSError, ValueError, RuntimeError):
                pass
            if not self._process.waitForFinished(200):
                self._process.kill()
                self._process.waitForFinished(550)
        self._set_state("unknown")
        self.control_reply.emit({"disconnected": True})

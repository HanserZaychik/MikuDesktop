"""可选隐私安全「场景知觉」（默认关闭）与专注模式轻度「键鼠节奏伴读」。

隐私与安全边界：
1. 场景知觉仅使用只读 Windows 进程映像路径查询接口（GetForegroundWindow /
   GetWindowThreadProcessId / OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) /
   QueryFullProcessImageNameW / CloseHandle），仅提取小写文件名并查白名单映射为
   5 类粗粒度场景，绝不读取窗口标题、网页地址、文档内容或键盘按键明文。
2. 非白名单进程一律映射为空串，原始进程名绝不传出本模块、绝不落盘、绝不上传；
   当前场景分类仅暂存于内存，关闭功能后立即清空。
3. 专注模式键鼠节奏伴读仅读取只读系统空闲时长（native.idle_seconds，底层为
   GetLastInputInfo），只统计用户是否处于活跃操作节奏，绝不监听或记录任何按键内容。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import math
import os
import random

from miku_core.contracts import controller_settings

_IS_WINDOWS = os.name == "nt"
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

SCENE_LABELS: dict[str, str] = {
    "coding": "写代码",
    "writing": "写文档或论文",
    "browsing": "浏览网页",
    "music": "听音乐",
    "creative": "创作与设计",
}

_SCENE_PROCESS_GROUPS: dict[str, tuple[str, ...]] = {
    "coding": (
        "code.exe",
        "cursor.exe",
        "windsurf.exe",
        "devenv.exe",
        "pycharm64.exe",
        "idea64.exe",
        "clion64.exe",
        "goland64.exe",
        "webstorm64.exe",
        "rider64.exe",
        "sublime_text.exe",
        "notepad++.exe",
        "nvim.exe",
        "windowsterminal.exe",
        "matlab.exe",
        "rstudio.exe",
        "trae.exe",
    ),
    "writing": (
        "winword.exe",
        "wps.exe",
        "texstudio.exe",
        "texworks.exe",
        "lyx.exe",
        "obsidian.exe",
        "typora.exe",
        "notion.exe",
        "zotero.exe",
        "cajviewer.exe",
        "acrobat.exe",
        "sumatrapdf.exe",
        "foxitpdfreader.exe",
        "onenote.exe",
        "excel.exe",
        "powerpnt.exe",
    ),
    "browsing": (
        "msedge.exe",
        "chrome.exe",
        "firefox.exe",
        "brave.exe",
        "arc.exe",
        "opera.exe",
        "vivaldi.exe",
        "360chrome.exe",
    ),
    "music": (
        "qqmusic.exe",
        "cloudmusic.exe",
        "kugou.exe",
        "spotify.exe",
        "foobar2000.exe",
        "musicbee.exe",
        "applemusic.exe",
    ),
    "creative": (
        "photoshop.exe",
        "illustrator.exe",
        "blender.exe",
        "figma.exe",
        "clipstudiopaint.exe",
        "sai2.exe",
        "davinciresolve.exe",
        "premiere.exe",
        "afterfx.exe",
        "audition.exe",
        "obs64.exe",
        "autocad.exe",
        "acad.exe",
        "solidworks.exe",
    ),
}

PROCESS_SCENE_WHITELIST: dict[str, str] = {
    exe: scene
    for scene, exes in _SCENE_PROCESS_GROUPS.items()
    for exe in exes
}

CONTEXT_AWARENESS_CONSENT_TITLE = "开启「场景知觉」隐私与权限说明"
CONTEXT_AWARENESS_CONSENT_TEXT = (
    "开启「场景知觉」后，Miku 会在本地温和识别你当前的大致场景，让聊天陪伴更贴合当下状态。\n\n"
    "隐私承诺与边界：\n"
    "• 仅在本地按前台进程文件名白名单做粗粒度分类"
    "（写代码 / 写文档或论文 / 浏览网页 / 听音乐 / 创作与设计）；\n"
    "• 绝不读取任何窗口标题、网页链接、文档正文或键盘按键明文；\n"
    "• 非白名单软件一律忽略，具体软件名绝不传出、绝不落盘、绝不上传；\n"
    "• 分类结果仅保存在内存中，关闭开关或退出程序后立即清空。\n\n"
    "确认要开启「场景知觉」吗？"
)

_user32 = None
_kernel32 = None
if _IS_WINDOWS:
    try:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _user32.GetForegroundWindow.argtypes = []
        _user32.GetForegroundWindow.restype = wintypes.HWND
        _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _kernel32.OpenProcess.restype = wintypes.HANDLE
        _kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL
    except (OSError, AttributeError):
        _user32 = None
        _kernel32 = None


def _extract_basename(name: str) -> str:
    if not isinstance(name, str):
        return ""
    cleaned = name.strip()
    if not cleaned:
        return ""
    base = os.path.basename(cleaned.replace("\\", "/"))
    return base.strip().lower()


def classify_process_name(name: str) -> str:
    """仅根据白名单将进程文件名映射为粗粒度场景键；未知进程或非法输入一律返回空串。"""
    base = _extract_basename(name)
    if not base:
        return ""
    scene = PROCESS_SCENE_WHITELIST.get(base, "")
    return scene if scene in SCENE_LABELS else ""


def read_foreground_process_basename(*, own_pid: int | None = None) -> str:
    """纯 ctypes 只读查询前台窗口进程文件名（小写 basename）；自身进程、非 Windows 或失败返回空串。"""
    if not _IS_WINDOWS or _user32 is None or _kernel32 is None:
        return ""
    try:
        hwnd = _user32.GetForegroundWindow()
    except OSError:
        return ""
    if not hwnd:
        return ""
    pid = wintypes.DWORD(0)
    try:
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    except OSError:
        return ""
    target_pid = int(pid.value)
    if target_pid <= 0:
        return ""
    self_pid = os.getpid() if own_pid is None else int(own_pid)
    if target_pid == self_pid:
        return ""
    try:
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, target_pid)
    except OSError:
        return ""
    if not handle:
        return ""
    try:
        buf_len = 1024
        buf = ctypes.create_unicode_buffer(buf_len)
        size = wintypes.DWORD(buf_len)
        ok = _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        if not ok or size.value <= 0:
            return ""
        raw_path = buf.value[: int(size.value)]
        return _extract_basename(raw_path)
    except OSError:
        return ""
    finally:
        try:
            _kernel32.CloseHandle(handle)
        except OSError:
            pass


def _default_idle_seconds() -> float:
    """通过 native.idle_seconds（底层只读 GetLastInputInfo）查询系统空闲秒数。"""
    import native

    return float(native.idle_seconds())


class ContextAwarenessMonitor:
    """纯内存场景知觉监测器：4 秒节流采样 + 稳定平滑，关闭即刻清空缓存，绝不落盘。"""

    POLL_INTERVAL = 4.0
    CONFIRM_SAMPLES = 2
    CONFIRM_SECONDS = 4.0

    def __init__(
        self,
        *,
        reader=None,
        poll_interval: float = POLL_INTERVAL,
        confirm_samples: int = CONFIRM_SAMPLES,
        confirm_seconds: float = CONFIRM_SECONDS,
    ):
        self._reader = reader if reader is not None else read_foreground_process_basename
        self.poll_interval = max(0.1, float(poll_interval))
        self.confirm_samples = max(1, int(confirm_samples))
        self.confirm_seconds = max(0.0, float(confirm_seconds))
        self._scene: str = ""
        self._pending_scene: str | None = None
        self._pending_since: float | None = None
        self._pending_count: int = 0
        self._last_poll_at: float | None = None

    def clear(self) -> None:
        """清空全部内存态场景缓存与防抖计数。"""
        self._scene = ""
        self._pending_scene = None
        self._pending_since = None
        self._pending_count = 0
        self._last_poll_at = None

    reset = clear

    def poll(self, now: float, *, enabled: bool) -> str:
        """按 4 秒节流采样并平滑更新粗粒度场景键；未开启时立即清空缓存并返回空串。"""
        if not enabled:
            self.clear()
            return ""
        ts = float(now)
        if self._last_poll_at is not None:
            if ts < self._last_poll_at:
                self._last_poll_at = None
                self._pending_scene = None
                self._pending_since = None
                self._pending_count = 0
            elif (ts - self._last_poll_at) < self.poll_interval:
                return self._scene
        self._last_poll_at = ts

        try:
            raw_name = self._reader()
        except Exception:
            raw_name = ""
        # 立即映射为粗分类并丢弃原始进程名，绝不在对象内保留任何进程名
        candidate = classify_process_name(raw_name if isinstance(raw_name, str) else "")
        if candidate == self._scene:
            self._pending_scene = None
            self._pending_since = None
            self._pending_count = 0
            return self._scene

        if candidate != self._pending_scene:
            self._pending_scene = candidate
            self._pending_since = ts
            self._pending_count = 1
        else:
            self._pending_count += 1

        elapsed = (ts - self._pending_since) if self._pending_since is not None else 0.0
        if self._pending_count >= self.confirm_samples or elapsed >= self.confirm_seconds:
            self._scene = candidate
            self._pending_scene = None
            self._pending_since = None
            self._pending_count = 0
        return self._scene

    def current_scene(self, enabled: bool) -> str:
        """返回当前已确认的粗粒度场景键；未开启时强制返回空串。"""
        if not enabled:
            return ""
        return self._scene if self._scene in SCENE_LABELS else ""


@dataclass(frozen=True)
class CompanionCue:
    """专注模式键鼠节奏伴读触发的一次极克制视觉呼应。"""

    kind: str  # "nod" | "page_turn"
    started_at: float
    duration: float


class FocusTypingRhythmTracker:
    """专注模式轻度键鼠节奏伴读状态机：仅统计只读空闲间隔，绝不监听按键内容。"""

    ACTIVE_IDLE_THRESHOLD = 3.5
    PAUSE_RESET_SECONDS = 12.0
    MIN_STREAK_SECONDS = 40.0
    MAX_STREAK_SECONDS = 85.0
    COOLDOWN_SECONDS = 45.0
    NOD_DURATION = 1.2
    PAGE_TURN_DURATION = 1.8

    def __init__(
        self,
        *,
        idle_reader=None,
        rng=None,
        active_idle_threshold: float = ACTIVE_IDLE_THRESHOLD,
        pause_reset_seconds: float = PAUSE_RESET_SECONDS,
        min_streak_seconds: float = MIN_STREAK_SECONDS,
        max_streak_seconds: float = MAX_STREAK_SECONDS,
        cooldown_seconds: float = COOLDOWN_SECONDS,
        sample_interval: float = 0.85,
    ):
        self._idle_reader = idle_reader if idle_reader is not None else _default_idle_seconds
        self._rng = rng if rng is not None else random.Random()
        self.active_idle_threshold = max(0.1, float(active_idle_threshold))
        self.pause_reset_seconds = max(self.active_idle_threshold, float(pause_reset_seconds))
        self.min_streak_seconds = max(1.0, float(min_streak_seconds))
        self.max_streak_seconds = max(self.min_streak_seconds, float(max_streak_seconds))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.sample_interval = max(0.0, float(sample_interval))

        self._active_streak: float = 0.0
        self._last_sample_at: float | None = None
        self._pause_since: float | None = None
        self._current_cue: CompanionCue | None = None
        self._last_cue_at: float = float("-inf")
        self._cue_index: int = 0
        self._target_streak: float = self._next_target_streak()

    def _next_target_streak(self) -> float:
        if self.max_streak_seconds <= self.min_streak_seconds:
            return self.min_streak_seconds
        return float(self._rng.uniform(self.min_streak_seconds, self.max_streak_seconds))

    @property
    def active_streak(self) -> float:
        return self._active_streak

    def reset(self) -> None:
        """立即清空累计活跃时长与当前呼应状态。"""
        self._active_streak = 0.0
        self._last_sample_at = None
        self._pause_since = None
        self._current_cue = None
        self._last_cue_at = float("-inf")
        self._target_streak = self._next_target_streak()

    def active_cue(self, now: float) -> tuple[str, float] | None:
        """若存在进行中的伴读视觉呼应，返回 (kind, progress ∈ [0, 1])，否则返回 None。"""
        cue = self._current_cue
        if cue is None:
            return None
        ts = float(now)
        if cue.duration <= 0.0:
            self._current_cue = None
            return None
        elapsed = ts - cue.started_at
        if elapsed < 0.0:
            return None
        if elapsed >= cue.duration:
            self._current_cue = None
            return None
        progress = max(0.0, min(1.0, elapsed / cue.duration))
        return (cue.kind, progress)

    def poll(
        self,
        now: float,
        *,
        in_focus: bool,
        enabled: bool = True,
        idle_seconds: float | None = None,
    ) -> CompanionCue | None:
        """每秒采样系统空闲时长，连续活跃达到 40–85s 且过冷却时触发一次点头或翻页呼应。"""
        if not in_focus or not enabled:
            self.reset()
            return None
        ts = float(now)
        if self._last_sample_at is not None:
            if ts < self._last_sample_at:
                self._last_sample_at = ts
                self._pause_since = None
                return None
            dt = ts - self._last_sample_at
            if dt < self.sample_interval:
                return None
        else:
            dt = 0.0
        self._last_sample_at = ts

        if idle_seconds is None:
            try:
                raw_idle = self._idle_reader()
            except Exception:
                return None
        else:
            raw_idle = idle_seconds
        try:
            idle = float(raw_idle)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(idle) or idle < 0.0:
            return None

        if dt > self.pause_reset_seconds:
            self._active_streak = 0.0
            self._pause_since = None
            dt = 0.0

        if idle <= self.active_idle_threshold:
            self._pause_since = None
            if dt > 0.0:
                self._active_streak += dt
        elif idle > self.pause_reset_seconds:
            self._active_streak = 0.0
            self._pause_since = None
        else:
            if self._pause_since is None:
                self._pause_since = ts
            elif (ts - self._pause_since) > self.pause_reset_seconds:
                self._active_streak = 0.0
                self._pause_since = None

        if self.active_cue(ts) is not None:
            return None
        if self._active_streak < self._target_streak:
            return None
        if (ts - self._last_cue_at) < self.cooldown_seconds:
            return None

        kind = "nod" if (self._cue_index % 2 == 0) else "page_turn"
        self._cue_index += 1
        duration = self.PAGE_TURN_DURATION if kind == "page_turn" else self.NOD_DURATION
        cue = CompanionCue(kind=kind, started_at=ts, duration=duration)
        self._current_cue = cue
        self._last_cue_at = ts
        self._active_streak = 0.0
        self._target_streak = self._next_target_streak()
        return cue


def poll_controller_meeting_dnd(controller, now: float) -> bool:
    """驱动会议 / 录屏自动免打扰状态机并无损同步控制器独立正交状态位 meeting_dnd_active。"""
    if controller.closing:
        return False
    settings = controller_settings(controller)
    enabled = bool(settings.get("meeting_auto_dnd", False))
    include_im = bool(settings.get("meeting_dnd_include_im", True))

    monitor = controller.meeting_dnd_monitor
    if enabled:
        if monitor is None:
            from miku_core.meeting_dnd import MeetingDndMonitor

            monitor = MeetingDndMonitor()
            controller.meeting_dnd_monitor = monitor
        active = bool(monitor.poll(float(now), enabled=True, include_im=include_im))
        kind = str(monitor.kind or "")
    else:
        if monitor is not None:
            monitor.reset()
        active = False
        kind = ""

    scene_mgr = controller.scene_manager
    if scene_mgr is not None:
        scene_mgr.set_meeting_dnd_active(active, kind=kind)
    else:
        prev = bool(controller.meeting_dnd_active)
        controller.meeting_dnd_active = active
        controller.meeting_dnd_kind = kind if active else ""
        if prev != active:
            if active:
                controller.stop_voice()
                pet = controller.pet
                if pet is not None and pet.bubble is not None:
                    pet.bubble.hide()
            controller.sync_focus_ambient()
            controller.sync_singing_audio()
            controller.update_mode_controls()
    return active


def poll_controller_context_and_companion(controller, now: float) -> tuple[str, CompanionCue | None]:
    """Controller.tick() 统一轻量胶水：驱动会议免打扰、可选场景知觉与专注模式键鼠节奏伴读。"""
    if controller.closing:
        return "", None
    ts = float(now)
    settings = controller_settings(controller)

    if bool(settings.get("meeting_auto_dnd", False)) or controller.meeting_dnd_active:
        poll_controller_meeting_dnd(controller, ts)
    meeting_dnd_active = bool(controller.meeting_dnd_active)

    context_enabled = bool(settings.get("context_awareness", False)) and not meeting_dnd_active
    monitor = controller.context_monitor
    if context_enabled:
        if monitor is None:
            monitor = ContextAwarenessMonitor()
            controller.context_monitor = monitor
        scene = monitor.poll(ts, enabled=True)
    else:
        if monitor is not None:
            monitor.poll(ts, enabled=False)
        scene = ""

    companion_enabled = bool(settings.get("focus_typing_companion", True))
    active_mode = controller.active_mode
    pomodoro = controller.pomodoro
    pomodoro_phase = pomodoro.phase if pomodoro is not None else "idle"
    pomodoro_waiting = bool(pomodoro.waiting) if pomodoro is not None else False
    pomodoro_paused = bool(pomodoro.paused) if pomodoro is not None else False
    suppressed = bool(
        controller.paused
        or controller.manual_hidden
        or controller.speech_suppressed
        or controller.animation_paused
        or meeting_dnd_active
    )
    in_active_focus = (
        active_mode == "focus"
        and pomodoro_phase == "focus"
        and not pomodoro_waiting
        and not pomodoro_paused
        and not suppressed
    )

    tracker = controller.focus_companion
    prev_in_focus = bool(controller._companion_in_focus)
    controller._companion_in_focus = in_active_focus

    cue = None
    if in_active_focus and companion_enabled:
        if tracker is None:
            tracker = FocusTypingRhythmTracker()
            controller.focus_companion = tracker
        cue = tracker.poll(ts, in_focus=True, enabled=True)
    else:
        if tracker is not None:
            tracker.reset()

    pet = controller.pet
    if pet is not None and (cue is not None or prev_in_focus != in_active_focus):
        scheduler = pet.frame_scheduler
        if scheduler is not None:
            scheduler.note_activity(ts)
            if cue is not None:
                scheduler.apply(pet.timer, scheduler.TIER_AMBIENT)
        if cue is not None:
            pet.update()

    return scene, cue

# -*- coding: utf-8 -*-
"""纯内存「会议 / 录屏自动免打扰」识别与 5 秒离开迟滞状态机（零 PySide6、零标题读取、零磁盘 I/O）。

隐私与安全边界：
- 仅依据本地只读运行进程名白名单做匹配，绝不读取窗口标题、屏幕内容、录音流或键盘输入；
- 对常驻办公 IM（钉钉/飞书/Teams/企业微信等）默认仅在 Windows 只读麦克风占用键标示占麦时生效，
  避免全天后台挂机误静音；
- 全部状态仅保存在内存中，绝不落盘、绝不上传任何进程名。
"""
from __future__ import annotations

from dataclasses import dataclass
import os


MEETING_DND_CONSENT_TITLE = "开启「会议 / 录屏自动免打扰」隐私说明"
MEETING_DND_CONSENT_TEXT = (
    "开启「会议 / 录屏自动免打扰」后，当你使用腾讯会议、Zoom、OBS 等会议或录屏软件时，"
    "Miku 会自动暂闭语音、音效、翻唱与专注白噪音，并隐藏气泡与主动搭话，防止录屏串音或开会打扰。\n\n"
    "隐私承诺与边界：\n"
    "• 仅在本地按进程可执行文件名白名单进行匹配，物理零窗口标题读取；\n"
    "• 常驻办公 IM（钉钉/飞书/Teams/企微）默认仅在系统只读麦克风状态显示占麦时触发，绝不采集音频；\n"
    "• 仅暂存于内存，绝不写盘、绝不记录或上传任何软件列表；\n"
    "• 会议或录屏结束满 5 秒后自动退出免打扰，按原音量无损恢复。\n\n"
    "确认要开启「会议 / 录屏自动免打扰」吗？"
)

# 第一级强信号：纯会议与纯录屏软件白名单（进程存在即命中）
MEETING_STRONG_PROCESSES: frozenset[str] = frozenset((
    "wemeetapp.exe",
    "voovmeeting.exe",
    "zoom.exe",
    "classin.exe",
))

RECORDING_STRONG_PROCESSES: frozenset[str] = frozenset((
    "obs64.exe",
    "obs32.exe",
    "bandicam.exe",
    "bdcam.exe",
    "camrecorder.exe",
    "evcapture.exe",
    "ocam.exe",
    "screenrec.exe",
    "xsplit.core.exe",
))

STRONG_MEETING_RECORDING_PROCESSES: frozenset[str] = (
    MEETING_STRONG_PROCESSES | RECORDING_STRONG_PROCESSES
)

# 第二级常驻办公 IM 白名单（仅在 include_im=True 且系统只读麦克风占用命中时触发）
IM_MEETING_PROCESSES: frozenset[str] = frozenset((
    "dingtalk.exe",
    "feishu.exe",
    "lark.exe",
    "ms-teams.exe",
    "teams.exe",
    "wxwork.exe",
))

EXIT_HYSTERESIS_SECONDS = 5.0


@dataclass(frozen=True)
class MeetingDndDecision:
    """单次白名单评估的粗粒度结果（不包含任何非白名单或原始进程名）。"""

    hit: bool
    kind: str = ""  # "meeting" | "recording" | "im_mic" | ""


def _normalize_proc_names(raw_names) -> frozenset[str]:
    if not raw_names:
        return frozenset()
    out: set[str] = set()
    for item in raw_names:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned:
            continue
        base = os.path.basename(cleaned.replace("\\", "/")).strip().lower()
        if base:
            out.add(base)
    return frozenset(out)


def evaluate_meeting_dnd_snapshot(
    running_procs,
    mic_procs=(),
    *,
    include_im: bool = True,
) -> MeetingDndDecision:
    """基于进程名快照与只读占麦快照执行分级白名单匹配。"""
    running = _normalize_proc_names(running_procs)
    if not running:
        return MeetingDndDecision(False, "")
    if running & RECORDING_STRONG_PROCESSES:
        return MeetingDndDecision(True, "recording")
    if running & MEETING_STRONG_PROCESSES:
        return MeetingDndDecision(True, "meeting")
    if include_im:
        im_running = running & IM_MEETING_PROCESSES
        if im_running:
            mic_active = _normalize_proc_names(mic_procs)
            if im_running & mic_active:
                return MeetingDndDecision(True, "im_mic")
    return MeetingDndDecision(False, "")


def _default_running_processes() -> frozenset[str]:
    import native

    return native.running_process_names()


def _default_mic_processes() -> frozenset[str]:
    import native

    return native.microphone_active_process_names()


class MeetingDndMonitor:
    """会议 / 录屏自动免打扰纯内存状态机（含 5.0 秒离开迟滞防抖，支持依赖注入离线测试）。"""

    EXIT_HYSTERESIS_SECONDS = EXIT_HYSTERESIS_SECONDS

    def __init__(
        self,
        *,
        process_reader=None,
        mic_reader=None,
        exit_hysteresis: float = EXIT_HYSTERESIS_SECONDS,
    ):
        self._process_reader = process_reader if process_reader is not None else _default_running_processes
        self._mic_reader = mic_reader if mic_reader is not None else _default_mic_processes
        self.exit_hysteresis = max(0.0, float(exit_hysteresis))
        self._active: bool = False
        self._kind: str = ""
        self._absent_since: float | None = None

    @property
    def active(self) -> bool:
        return self._active

    @property
    def kind(self) -> str:
        return self._kind if self._active else ""

    def reset(self) -> None:
        """立即重置状态机为非免打扰态。"""
        self._active = False
        self._kind = ""
        self._absent_since = None

    clear = reset

    def poll(self, now: float, *, enabled: bool, include_im: bool = True) -> bool:
        """采样并推进状态机，返回当前是否处于会议/录屏自动免打扰状态。"""
        if not enabled:
            self.reset()
            return False

        ts = float(now)
        try:
            running_raw = self._process_reader()
        except Exception:
            running_raw = ()
        running = _normalize_proc_names(running_raw)

        # 第一级强信号直接命中，无需查询系统麦克风注册表
        if running & RECORDING_STRONG_PROCESSES:
            decision = MeetingDndDecision(True, "recording")
        elif running & MEETING_STRONG_PROCESSES:
            decision = MeetingDndDecision(True, "meeting")
        elif include_im and (running & IM_MEETING_PROCESSES):
            try:
                mic_raw = self._mic_reader()
            except Exception:
                mic_raw = ()
            decision = evaluate_meeting_dnd_snapshot(running, mic_raw, include_im=True)
        else:
            decision = MeetingDndDecision(False, "")

        if decision.hit:
            self._active = True
            self._kind = decision.kind
            self._absent_since = None
            return True

        if not self._active:
            self._kind = ""
            self._absent_since = None
            return False

        # 目标进程离开后保留 5.0 秒迟滞，防止切窗/重连期间短促抖动恢复声音
        if self._absent_since is None or ts < self._absent_since:
            self._absent_since = ts
            return True

        if (ts - self._absent_since) >= self.exit_hysteresis:
            self._active = False
            self._kind = ""
            self._absent_since = None
            return False
        return True

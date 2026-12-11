"""纯 Windows 原生 API 系统体感监测（低电量关心与 CPU 持续高负载摇小团扇提醒）。

零第三方重型依赖（严禁导入 psutil / wmi / pywin32），完全基于 Python 标准库 ctypes
调用 kernel32.GetSystemPowerStatus 与 kernel32.GetSystemTimes。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os

from miku_core.contracts import controller_settings
from miku_core.dnd_policy import build_dnd_snapshot, is_sensor_suppressed
from miku_core.runtime_log import log_exception_throttled
from skin_manifest import pet_capabilities

_IS_WINDOWS = os.name == "nt"

SENSOR_POLL_INTERVAL = 5.0
LOW_BATTERY_BUBBLE_SECONDS = 6.5
CPU_HOT_BUBBLE_SECONDS = 6.5

LOW_BATTERY_LINES = (
    "电量只剩 {percent}% 啦，记得插上电源线，别让电脑突然睡着哦♪",
    "悄悄看了一眼电量，只有 {percent}% 了呢……先插上充电器歇口气吧。",
    "只剩 {percent}% 的电量啦，快给电脑充充电，我还想多陪你一会儿呢♪",
)

CPU_HOT_LINES = (
    "电脑好像跑得呼呼响、有点发烫了呢……我拿小团扇帮你扇扇风降降温吧♪",
    "CPU 正在全力奔跑呀，感觉键盘都要变暖手宝了，呼——扇点凉风给你♪",
    "电脑忙得热乎乎的呢，先让我拿小团扇帮它透透气，你也顺便歇一下眼睛吧♪",
)

CPU_HOT_PAJAMA_LINES = (
    "电脑好像跑得呼呼响、有点发热了呢……先喝口温水，让它也喘口气歇一会儿吧♪",
    "CPU 正在全力奔跑呀，键盘都暖烘烘的了，趁这会儿伸个懒腰、歇一下眼睛吧♪",
    "电脑忙得热乎乎的呢，先别太累着啦，陪我喝口水缓一缓再继续吧♪",
)


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


_kernel32 = None
if _IS_WINDOWS:
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(_SYSTEM_POWER_STATUS)]
        _kernel32.GetSystemPowerStatus.restype = wintypes.BOOL
        _kernel32.GetSystemTimes.argtypes = [
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        _kernel32.GetSystemTimes.restype = wintypes.BOOL
    except (OSError, AttributeError):
        _kernel32 = None


@dataclass(frozen=True)
class BatteryStatus:
    """本机电池状态快照。"""

    has_battery: bool
    on_ac: bool
    percent: int | None


@dataclass(frozen=True)
class SensorAlert:
    """系统体感触发的一次提醒事件。"""

    kind: str
    text: str
    fan_seconds: float = 0.0
    battery_percent: int | None = None
    cpu_percent: float | None = None


def _filetime_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def read_battery_status() -> BatteryStatus:
    """读取 Windows 电源与电池状态；非 Windows 或调用失败时安全返回无电池外接供电。"""
    if not _IS_WINDOWS or _kernel32 is None:
        return BatteryStatus(False, True, None)
    status = _SYSTEM_POWER_STATUS()
    try:
        ok = _kernel32.GetSystemPowerStatus(ctypes.byref(status))
    except OSError:
        return BatteryStatus(False, True, None)
    if not ok:
        return BatteryStatus(False, True, None)
    flag = int(status.BatteryFlag)
    raw_pct = int(status.BatteryLifePercent)
    has_battery = (not bool(flag & 128)) and flag != 255 and 0 <= raw_pct <= 100
    on_ac = int(status.ACLineStatus) == 1
    return BatteryStatus(
        has_battery=has_battery,
        on_ac=on_ac,
        percent=raw_pct if has_battery else None,
    )


def read_system_times() -> tuple[int, int, int] | None:
    """读取 Windows 系统累计 (idle, kernel, user) 100ns 时间计数；失败返回 None。"""
    if not _IS_WINDOWS or _kernel32 is None:
        return None
    idle_ft = _FILETIME()
    kernel_ft = _FILETIME()
    user_ft = _FILETIME()
    try:
        ok = _kernel32.GetSystemTimes(
            ctypes.byref(idle_ft),
            ctypes.byref(kernel_ft),
            ctypes.byref(user_ft),
        )
    except OSError:
        return None
    if not ok:
        return None
    return (
        _filetime_to_int(idle_ft),
        _filetime_to_int(kernel_ft),
        _filetime_to_int(user_ft),
    )


class CpuLoadSampler:
    """基于 kernel32.GetSystemTimes 前后两次差值计算全局 CPU 占用百分比。"""

    def __init__(self, reader=None):
        self._reader = reader if reader is not None else read_system_times
        self._prev: tuple[int, int, int] | None = None

    def reset(self) -> None:
        self._prev = None

    def sample(self) -> float | None:
        try:
            current = self._reader()
        except Exception:
            return None
        if current is None or len(current) != 3:
            return None
        idle, kernel, user = int(current[0]), int(current[1]), int(current[2])
        if self._prev is None:
            self._prev = (idle, kernel, user)
            return None
        prev_idle, prev_kernel, prev_user = self._prev
        self._prev = (idle, kernel, user)
        d_idle = idle - prev_idle
        d_kernel = kernel - prev_kernel
        d_user = user - prev_user
        if d_idle < 0 or d_kernel < 0 or d_user < 0:
            return None
        # Windows 的 kernel 时间已包含 idle 时间，因此总时间为 d_kernel + d_user
        total = d_kernel + d_user
        if total <= 0:
            return None
        busy = max(0, total - d_idle)
        return max(0.0, min(100.0, (busy / total) * 100.0))


class SystemSensorMonitor:
    """纯状态机体感监测器：管理低电复位/冷却与 CPU 持续高负载防抖/冷却。"""

    def __init__(
        self,
        *,
        battery_reader=None,
        cpu_sampler: CpuLoadSampler | None = None,
        low_battery_threshold: int = 15,
        battery_reset_threshold: int = 25,
        low_battery_cooldown: float = 2700.0,
        cpu_high_threshold: float = 82.0,
        cpu_sustain_seconds: float = 25.0,
        cpu_cooldown: float = 1200.0,
        cpu_fan_duration: float = 11.0,
    ):
        self._battery_reader = battery_reader if battery_reader is not None else read_battery_status
        self._cpu_sampler = cpu_sampler if cpu_sampler is not None else CpuLoadSampler()
        self.low_battery_threshold = int(low_battery_threshold)
        self.battery_reset_threshold = int(battery_reset_threshold)
        self.low_battery_cooldown = float(low_battery_cooldown)
        self.cpu_high_threshold = float(cpu_high_threshold)
        self.cpu_sustain_seconds = float(cpu_sustain_seconds)
        self.cpu_cooldown = float(cpu_cooldown)
        self.cpu_fan_duration = float(cpu_fan_duration)

        self._battery_notified = False
        self._last_battery_alert_at = float("-inf")
        self._battery_msg_idx = 0
        self._cpu_high_since: float | None = None
        self._last_cpu_alert_at = float("-inf")
        self._cpu_msg_idx = 0

        self.last_battery: BatteryStatus | None = None
        self.last_cpu_percent: float | None = None

    def _next_low_battery_text(self, percent: int) -> str:
        line = LOW_BATTERY_LINES[self._battery_msg_idx % len(LOW_BATTERY_LINES)]
        self._battery_msg_idx += 1
        return line.format(percent=percent)

    def _next_cpu_hot_text(self) -> str:
        line = CPU_HOT_LINES[self._cpu_msg_idx % len(CPU_HOT_LINES)]
        self._cpu_msg_idx += 1
        return line

    def _pajama_cpu_hot_text(self) -> str:
        idx = max(0, self._cpu_msg_idx - 1)
        return CPU_HOT_PAJAMA_LINES[idx % len(CPU_HOT_PAJAMA_LINES)]

    def poll(self, now: float, *, enabled: bool = True, suppressed: bool = False) -> SensorAlert | None:
        ts = float(now)
        if not enabled:
            self._cpu_high_since = None
            return None

        # 始终读取电池状态，确保即便当前暂时静默，插电或充回 >=25% 也能正确复位低电标记
        try:
            battery = self._battery_reader()
        except Exception:
            battery = BatteryStatus(False, True, None)
        self.last_battery = battery
        if (
            not battery.has_battery
            or battery.on_ac
            or (battery.percent is not None and battery.percent >= self.battery_reset_threshold)
        ):
            self._battery_notified = False

        if suppressed:
            return None

        # 1. 低电量未插电温柔关心
        if (
            battery.has_battery
            and not battery.on_ac
            and battery.percent is not None
            and battery.percent <= self.low_battery_threshold
            and not self._battery_notified
            and (ts - self._last_battery_alert_at) >= self.low_battery_cooldown
        ):
            self._battery_notified = True
            self._last_battery_alert_at = ts
            return SensorAlert(
                kind="low_battery",
                text=self._next_low_battery_text(battery.percent),
                fan_seconds=0.0,
                battery_percent=battery.percent,
            )

        # 2. CPU 持续高负载摇小团扇降温吐槽
        usage = self._cpu_sampler.sample()
        self.last_cpu_percent = usage
        if usage is None:
            return None
        if usage > self.cpu_high_threshold:
            if self._cpu_high_since is None or ts < self._cpu_high_since:
                self._cpu_high_since = ts
            elif (ts - self._cpu_high_since) >= self.cpu_sustain_seconds:
                if (ts - self._last_cpu_alert_at) >= self.cpu_cooldown:
                    self._last_cpu_alert_at = ts
                    self._cpu_high_since = None
                    return SensorAlert(
                        kind="cpu_hot",
                        text=self._next_cpu_hot_text(),
                        fan_seconds=self.cpu_fan_duration,
                        cpu_percent=round(usage, 1),
                    )
        else:
            self._cpu_high_since = None
        return None


def _is_widget_visible(widget) -> bool:
    if widget is None:
        return False
    checker = getattr(widget, "isVisible", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            return False
    return False


def _controller_sensor_suppressed(controller, now: float) -> bool:
    if controller.closing:
        return True
    if controller.active_mode != "normal":
        return True
    if is_sensor_suppressed(build_dnd_snapshot(controller, now_mono=now)):
        return True

    bridge = getattr(controller, "bridge", None)
    if bridge is not None and bridge.busy:
        return True

    conv_fn = getattr(controller, "conversation_busy", None)
    if callable(conv_fn) and conv_fn(now):
        return True

    panel = getattr(controller, "panel", None)
    if _is_widget_visible(panel):
        return True

    for dlg in (
        getattr(controller, "menu", None),
        getattr(controller, "motion_preview", None),
        getattr(controller, "action_picker", None),
        getattr(controller, "focus_dialog", None),
        getattr(controller, "daily_lot_dialog", None),
        panel.archive_dialog if panel is not None else None,
        getattr(controller, "onboarding_dialog", None),
    ):
        if _is_widget_visible(dlg):
            return True

    pet = controller.pet
    if pet is None:
        return True
    if pet.dragging or pet.press is not None:
        return True
    if _is_widget_visible(pet.bubble):
        return True
    return False


def _trigger_sensor_voice(controller, category: str, *, text: str = "") -> None:
    """触发体感提醒语音（低电量 / CPU 过热），自动兼容单参 stub 并遵守静音/勿扰/冷却门控。"""
    play_ev = getattr(controller, "play_voice_event", None)
    if not callable(play_ev):
        return
    try:
        play_ev(category, unsolicited=True, text=(text or None), emotion="gentle")
    except TypeError:
        try:
            play_ev(category)
        except Exception as exc:
            log_exception_throttled("system_sensors", "play_voice_fallback", exc, context="系统体感播报语音回退失败")
    except Exception as exc:
        log_exception_throttled("system_sensors", "play_voice", exc, context="系统体感播报语音失败")


def poll_controller_system_sensors(controller, now: float) -> SensorAlert | None:
    """控制器 tick() 轻量接线：每 5 秒轮询一次系统体感并执行无打扰气泡/摇团扇响应。"""
    if controller.closing:
        return None
    ts = float(now)
    last_poll = getattr(controller, "_last_sensor_poll", 0.0)
    has_polled = bool(getattr(controller, "_sensor_polled_once", False)) or (
        isinstance(last_poll, (int, float)) and last_poll > 0.0
    )
    if has_polled and isinstance(last_poll, (int, float)) and 0.0 <= (ts - last_poll) < SENSOR_POLL_INTERVAL:
        return None
    controller._last_sensor_poll = ts
    controller._sensor_polled_once = True

    monitor = getattr(controller, "system_sensors", None)
    if monitor is None:
        monitor = SystemSensorMonitor()
        controller.system_sensors = monitor

    settings = controller_settings(controller)
    enabled = bool(settings.get("system_sensors", True))
    suppressed = _controller_sensor_suppressed(controller, ts)
    alert = monitor.poll(ts, enabled=enabled, suppressed=suppressed)
    if alert is None:
        return None

    pet = controller.pet
    if pet is None:
        return alert
    bubble = pet.bubble
    if alert.kind == "low_battery":
        if bubble is not None:
            bubble.say(alert.text, LOW_BATTERY_BUBBLE_SECONDS)
        pet.state = "idle"
        _trigger_sensor_voice(controller, "low_battery", text=alert.text)
    elif alert.kind == "cpu_hot":
        ambience = getattr(controller, "ambience", None)
        umbrella = float(ambience.umbrella or 0.0) if ambience is not None else 0.0
        weather_visible = bool(pet.weather_visible())
        is_pajama = bool(pet.is_pajama)
        caps = pet_capabilities(pet)
        can_fan = (not is_pajama) and bool(caps.supports_hand_fan)
        if can_fan:
            if weather_visible and umbrella <= 0.0:
                current_until = float(pet.cpu_fan_until or 0.0)
                pet.cpu_fan_until = max(current_until, ts + float(alert.fan_seconds))
                scheduler = pet.frame_scheduler
                if scheduler is not None:
                    scheduler.boost(pet.timer, ts)
            if bubble is not None:
                bubble.say(alert.text, CPU_HOT_BUBBLE_SECONDS)
            _trigger_sensor_voice(controller, "cpu_hot", text=alert.text)
        else:
            # 睡衣或不支持团扇皮肤：绝不提“摇扇/团扇”也不触发团扇动画，改为居家温柔关心 + 温和表情 + 轻柔提示音
            pajama_text = monitor._pajama_cpu_hot_text()
            alert = SensorAlert(
                kind=alert.kind,
                text=pajama_text,
                fan_seconds=0.0,
                battery_percent=alert.battery_percent,
                cpu_percent=alert.cpu_percent,
            )
            pipeline = pet.skin_pipeline
            if pipeline is not None:
                try:
                    pipeline.set_ai_emotion("gentle", duration=4.5, intensity=0.8)
                except Exception as exc:
                    log_exception_throttled("system_sensors", "set_emotion", exc, context="系统体感触发情绪表现失败")
            else:
                pet.state = "idle"
            play_sfx = getattr(controller, "play_ui_sfx", None)
            if callable(play_sfx):
                try:
                    play_sfx("agenda_bell")
                except Exception as exc:
                    log_exception_throttled("system_sensors", "play_sfx", exc, context="系统体感播放微音效失败")
            if bubble is not None:
                bubble.say(pajama_text, CPU_HOT_BUBBLE_SECONDS)
            _trigger_sensor_voice(controller, "cpu_hot", text=pajama_text)
    return alert

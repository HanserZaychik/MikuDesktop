"""Windows 全局快捷键解析、注册、按住说话单键松手监测与冲突状态汇报。"""
import ctypes
from ctypes import wintypes
import time

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QTimer

from miku_core.runtime_log import log_exception_throttled
import native


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIER_MAP = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "meta": MOD_WIN,
}

_SPECIAL_KEYS = {
    **{f"f{i}": 0x70 + i - 1 for i in range(1, 13)},
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "home": 0x24,
    "end": 0x23,
    "insert": 0x2D,
    "delete": 0x2E,
}

_CANONICAL_MODS = (("Ctrl", MOD_CONTROL), ("Alt", MOD_ALT), ("Shift", MOD_SHIFT), ("Win", MOD_WIN))
VK_ESCAPE = 0x1B
PTT_POLL_INTERVAL_MS = 30
PTT_MAX_HOLD_SECONDS = 30.0


def _read_async_key_state(vk: int) -> int:
    """读取单个虚拟键当前状态（仅用于已注册 PTT 按键松手与 Esc 取消检测）。"""
    if not native.IS_WINDOWS:
        return 0
    user32 = getattr(native, "user32", None)
    fn = getattr(user32, "GetAsyncKeyState", None) if user32 is not None else None
    if fn is None:
        return 0
    try:
        if hasattr(fn, "argtypes") and not fn.argtypes:
            fn.argtypes = [ctypes.c_int]
            fn.restype = ctypes.c_short
    except Exception as exc:
        log_exception_throttled("hotkeys", "ctypes_signature", exc, context="配置 GetAsyncKeyState 签名失败")
    try:
        return int(fn(int(vk)))
    except Exception:
        return 0


class PttHotkeyWatcher(QObject):
    """按住说话（PTT）单键松手监测器：仅在 RegisterHotKey 按下后以 30ms 定时器轮询单个虚拟键与 Esc。"""

    def __init__(
        self,
        vk: int | None = None,
        *,
        on_press=None,
        on_release=None,
        on_cancel=None,
        poll_ms: int = PTT_POLL_INTERVAL_MS,
        max_hold_seconds: float = PTT_MAX_HOLD_SECONDS,
        clock=time.monotonic,
        key_state_fn=None,
        parent=None,
    ):
        super().__init__(parent)
        self._vk = int(vk) if vk is not None else None
        self._on_press = on_press
        self._on_release = on_release
        self._on_cancel = on_cancel
        self._poll_ms = max(10, int(poll_ms))
        self._max_hold_seconds = max(1.0, float(max_hold_seconds))
        self._clock = clock
        self._key_state_fn = key_state_fn
        self._active = False
        self._started_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(self._poll_ms)
        self._timer.timeout.connect(self.poll)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def vk(self) -> int | None:
        return self._vk

    def _is_key_down(self, vk: int) -> bool:
        reader = self._key_state_fn if callable(self._key_state_fn) else _read_async_key_state
        try:
            return (int(reader(int(vk))) & 0x8000) != 0
        except Exception:
            return False

    def trigger_press(self) -> bool:
        """由 WM_HOTKEY 触发按下瞬间；若回调返回 False（如未配置 ASR），立即复位不启动轮询。"""
        if self._active or self._vk is None:
            return False
        self._active = True
        self._started_at = float(self._clock())
        started = True
        if callable(self._on_press):
            try:
                res = self._on_press()
                if res is False:
                    started = False
            except Exception:
                started = False
        if not started:
            self._active = False
            return False
        self._timer.start(self._poll_ms)
        return True

    def poll(self) -> None:
        """仅检查 Esc 取消、30 秒安全上限以及当前已注册 PTT 虚拟键松开状态。"""
        if not self._active:
            self._timer.stop()
            return
        if self._is_key_down(VK_ESCAPE):
            self.cancel()
            return
        if (float(self._clock()) - self._started_at) >= self._max_hold_seconds:
            self.release()
            return
        if self._vk is None or not self._is_key_down(self._vk):
            self.release()

    def release(self) -> bool:
        if not self._active:
            return False
        self._active = False
        self._timer.stop()
        if callable(self._on_release):
            try:
                self._on_release()
            except Exception as exc:
                log_exception_throttled("hotkeys", "on_release", exc, context="热键释放回调异常")
        return True

    def cancel(self) -> bool:
        if not self._active:
            return False
        self._active = False
        self._timer.stop()
        if callable(self._on_cancel):
            try:
                self._on_cancel()
            except Exception as exc:
                log_exception_throttled("hotkeys", "on_cancel", exc, context="热键取消回调异常")
        elif callable(self._on_release):
            try:
                self._on_release()
            except Exception as exc:
                log_exception_throttled("hotkeys", "on_cancel_release", exc, context="热键取消回退释放回调异常")
        return True

    def stop(self) -> None:
        """静默停止轮询；若处于激活态则触发取消回调以释放录音设备。"""
        if self._active:
            self.cancel()
        else:
            self._timer.stop()


def parse_hotkey(spec):
    """解析快捷键字符串（如 'Ctrl+Alt+M'）为 (modifiers, vk, canonical_text)。

    空字符串表示禁用快捷键，返回 None；格式非法时抛出 ValueError。
    """
    if not isinstance(spec, str):
        raise ValueError("快捷键格式无效。")
    raw = spec.strip()
    if not raw:
        return None
    tokens = [part.strip() for part in raw.split("+") if part.strip()]
    if not tokens:
        return None
    modifiers = 0
    key_token = None
    for token in tokens:
        lower = token.lower()
        if lower in _MODIFIER_MAP:
            modifiers |= _MODIFIER_MAP[lower]
        elif key_token is None:
            key_token = token
        else:
            raise ValueError(f"快捷键不能包含多个主键：{spec}")
    if key_token is None:
        raise ValueError("请指定快捷键的主按键（如 M、P 或 F8）。")
    lower_key = key_token.lower()
    if len(key_token) == 1 and key_token.isascii() and key_token.isalnum():
        vk = ord(key_token.upper())
        key_label = key_token.upper()
    elif lower_key in _SPECIAL_KEYS:
        vk = _SPECIAL_KEYS[lower_key]
        key_label = lower_key.upper() if lower_key.startswith("f") else key_token.capitalize()
    else:
        raise ValueError(f"不支持的按键：{key_token}（支持 A-Z、0-9、F1-F12）。")
    if modifiers == 0 and not lower_key.startswith("f"):
        raise ValueError("全局快捷键需至少包含 Ctrl、Alt、Shift 或 Win 修饰键。")
    parts = [name for name, flag in _CANONICAL_MODS if modifiers & flag]
    parts.append(key_label)
    return modifiers, vk, "+".join(parts)


class HotkeyFilter(QAbstractNativeEventFilter):
    """支持多组可配置全局快捷键，并向设置页暴露注册成功/冲突状态。"""

    BASE_ID = 0x4D49
    _VALID_EVENT_TYPES = (b"windows_generic_MSG", b"windows_dispatcher_MSG")

    def __init__(self, callback=None, bindings=None):
        super().__init__()
        self._callbacks = {}
        self._registered_ids = {}
        self.ptt_watchers = {}
        self.statuses = {}
        self.registered = False
        self._closed = False
        self._gen = 0
        if bindings is None and callback is not None:
            bindings = {"chat": ("Ctrl+Alt+M", callback)}
        if bindings:
            self.reconfigure(bindings)

    @property
    def ptt_watcher(self):
        return self.ptt_watchers.get("ptt")

    @staticmethod
    def _unpack_binding(entry):
        """解析普通 (spec, cb) 绑定或 PTT (spec, on_press, on_release[, on_cancel]) / dict 绑定。"""
        if not isinstance(entry, (tuple, list)) or len(entry) < 2:
            raise ValueError("快捷键绑定配置无效。")
        spec = entry[0]
        second = entry[1]
        if isinstance(second, dict):
            return spec, None, {
                "on_press": second.get("on_press"),
                "on_release": second.get("on_release"),
                "on_cancel": second.get("on_cancel"),
            }
        if len(entry) >= 3:
            return spec, None, {
                "on_press": second,
                "on_release": entry[2],
                "on_cancel": entry[3] if len(entry) >= 4 else None,
            }
        return spec, second, None

    def reconfigure(self, bindings):
        """重新注册全部快捷键（支持普通热键与 PTT 按住说话热键），返回 {name: (ok, message)} 映射。"""
        self.close()
        self._closed = False
        self._callbacks.clear()
        self.ptt_watchers.clear()
        self.statuses.clear()
        any_ok = False
        seen_combos = set()
        for offset, (name, entry) in enumerate(bindings.items()):
            spec, callback, ptt_hooks = self._unpack_binding(entry)
            ident = self.BASE_ID + offset
            try:
                parsed = parse_hotkey(spec)
            except ValueError as exc:
                self.statuses[name] = (False, str(exc))
                continue
            if parsed is None:
                self.statuses[name] = (True, "已关闭")
                continue
            modifiers, vk, canonical = parsed
            combo = (modifiers, vk)
            if combo in seen_combos:
                self.statuses[name] = (False, f"快捷键 {canonical} 与另一项重复")
                continue
            seen_combos.add(combo)
            if ptt_hooks is not None:
                watcher = PttHotkeyWatcher(
                    vk,
                    on_press=ptt_hooks["on_press"],
                    on_release=ptt_hooks["on_release"],
                    on_cancel=ptt_hooks["on_cancel"],
                )
                effective_cb = watcher.trigger_press
            else:
                watcher = None
                effective_cb = callback
            if not native.IS_WINDOWS:
                self._callbacks[ident] = effective_cb
                if watcher is not None:
                    self.ptt_watchers[name] = watcher
                self.statuses[name] = (True, f"{canonical}（已配置）")
                continue
            ok = bool(native.user32.RegisterHotKey(None, ident, modifiers | MOD_NOREPEAT, vk))
            if ok:
                self._registered_ids[name] = ident
                self._callbacks[ident] = effective_cb
                if watcher is not None:
                    self.ptt_watchers[name] = watcher
                self.statuses[name] = (True, f"{canonical} 已生效")
                any_ok = True
            else:
                if watcher is not None:
                    watcher.stop()
                self.statuses[name] = (False, f"{canonical} 已被其他程序占用")
        self.registered = any_ok
        return dict(self.statuses)

    def nativeEventFilter(self, event_type, message):
        if self._closed or not native.IS_WINDOWS or not self._callbacks:
            return False, 0
        try:
            raw_type = bytes(event_type)
        except TypeError:
            return False, 0
        if raw_type not in self._VALID_EVENT_TYPES:
            return False, 0
        try:
            addr = int(message)
        except (TypeError, ValueError):
            return False, 0
        if not addr:
            return False, 0
        msg = wintypes.MSG.from_address(addr)
        if msg.message == 0x0312:
            callback = self._callbacks.get(int(msg.wParam))
            if callback is not None and not self._closed:
                expected_gen = self._gen
                QTimer.singleShot(
                    0,
                    lambda cb=callback, gen=expected_gen: None if (self._closed or self._gen != gen) else cb(),
                )
                return True, 0
        return False, 0

    def close(self):
        self._closed = True
        self._gen += 1
        for watcher in list(self.ptt_watchers.values()):
            watcher.stop()
        self.ptt_watchers.clear()
        if native.IS_WINDOWS:
            for ident in self._registered_ids.values():
                native.user32.UnregisterHotKey(None, ident)
        self._registered_ids.clear()
        self._callbacks.clear()
        self.registered = False

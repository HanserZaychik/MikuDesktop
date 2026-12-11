"""Small, read-only Windows presence signals. Never reads screen/window text."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os

from miku_core.runtime_log import log_exception_throttled

IS_WINDOWS = os.name == "nt"
_GW_HWNDPREV = 3
_HWND_TOP = 0
_HWND_TOPMOST = -1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000
_MAXIMIZED_BOUND_MARGIN = 16
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_MAX_PATH = 260
_MIC_NONPACKAGED_SUBKEY = (
    r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged"
)
_TASKBAR_CLASSES = frozenset(("Shell_TrayWnd", "Shell_SecondaryTrayWnd"))
_POPUP_MENU_CLASS = "#32768"

# Windows SHQueryUserNotificationState 枚举常量（仅匹配 2/3/4/7 为全屏或专注勿扰，绝不误判 5/6）
QUNS_NOT_PRESENT = 1
QUNS_BUSY = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4
QUNS_ACCEPTS_NOTIFICATIONS = 5
QUNS_APP = 6
QUNS_QUIET_TIME = 7
_QUIET_OR_FULLSCREEN_QUNS = frozenset((
    QUNS_BUSY,
    QUNS_RUNNING_D3D_FULL_SCREEN,
    QUNS_PRESENTATION_MODE,
    QUNS_QUIET_TIME,
))
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNPROCESS = 0x0002
_ZORDER_WATCH_EVENTS = (
    (0x0003, 0x0003),  # EVENT_SYSTEM_FOREGROUND（窗口切换 / 回到桌面 / 点击任务栏）
    (0x0007, 0x0007),  # EVENT_SYSTEM_MENUPOPUPEND（右键菜单关闭）
    (0x0016, 0x0017),  # EVENT_SYSTEM_MINIMIZESTART / MINIMIZEEND（最小化 / 还原窗口）
)


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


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
        ("szExeFile", wintypes.WCHAR * _MAX_PATH),
    ]


user32 = None
kernel32 = None
dwmapi = None
shell32 = None

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:
        dwmapi = None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    except OSError:
        shell32 = None
    _WINEVENTPROC = ctypes.WINFUNCTYPE(
        None,
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.HWND,
        wintypes.LONG,
        wintypes.LONG,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetTopWindow.argtypes = [wintypes.HWND]
    user32.GetTopWindow.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetWinEventHook.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HMODULE,
        _WINEVENTPROC,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    user32.SetWinEventHook.restype = wintypes.HANDLE
    user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
    user32.UnhookWinEvent.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL
    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL
    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    user32.GetLastInputInfo.restype = wintypes.BOOL
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ScreenToClient.restype = wintypes.BOOL
    kernel32.GetTickCount.argtypes = []
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    kernel32.GetShortPathNameW.restype = wintypes.DWORD
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    if dwmapi is not None:
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    if shell32 is not None and hasattr(shell32, "SHQueryUserNotificationState"):
        shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
        shell32.SHQueryUserNotificationState.restype = ctypes.c_long


def idle_seconds():
    if not IS_WINDOWS:
        return 0.0
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def running_process_names() -> frozenset[str]:
    """纯内存枚举当前运行进程的小写可执行文件名集合（仅读 Toolhelp32 快照，绝不读窗口标题、绝不落盘）。"""
    if not IS_WINDOWS or kernel32 is None:
        return frozenset()
    try:
        snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    except OSError:
        return frozenset()
    if not snap or snap == _INVALID_HANDLE_VALUE or snap == -1:
        return frozenset()
    names: set[str] = set()
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            raw = entry.szExeFile
            if raw:
                base = os.path.basename(str(raw).replace("\\", "/")).strip().lower()
                if base:
                    names.add(base)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    except OSError:
        pass
    finally:
        try:
            kernel32.CloseHandle(snap)
        except OSError:
            pass
    return frozenset(names)


def microphone_active_process_names() -> frozenset[str]:
    """只读查询 Windows 麦克风权限存储中当前占麦（LastUsedTimeStop == 0）的非打包应用小写进程名集合。"""
    if not IS_WINDOWS:
        return frozenset()
    try:
        import winreg
    except ImportError:
        return frozenset()
    active: set[str] = set()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MIC_NONPACKAGED_SUBKEY, 0, winreg.KEY_READ) as root_key:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root_key, idx)
                except OSError:
                    break
                idx += 1
                try:
                    with winreg.OpenKey(root_key, sub_name, 0, winreg.KEY_READ) as app_key:
                        stop_val, _ = winreg.QueryValueEx(app_key, "LastUsedTimeStop")
                        if int(stop_val) != 0:
                            continue
                        try:
                            start_val, _ = winreg.QueryValueEx(app_key, "LastUsedTimeStart")
                            if int(start_val) <= 0:
                                continue
                        except OSError:
                            pass
                except (OSError, TypeError, ValueError):
                    continue
                normalized = str(sub_name).replace("#", "/").replace("\\", "/")
                base = os.path.basename(normalized).strip().lower()
                if base:
                    active.add(base)
    except OSError:
        return frozenset()
    return frozenset(active)


def desktop_locked():
    """以纯只读方式探测输入桌面是否处于锁屏/安全桌面，避免 SwitchDesktop 写副作用。"""
    if not IS_WINDOWS:
        return False
    desktop = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not desktop:
        return True
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        ok = user32.GetUserObjectInformationW(
            desktop,
            _UOI_NAME,
            ctypes.byref(buf),
            ctypes.sizeof(buf),
            ctypes.byref(needed),
        )
        if not ok:
            return True
        return buf.value.casefold() != "default"
    finally:
        user32.CloseDesktop(desktop)


def _window_visible_rect(hwnd, rect):
    """优先使用 DWMWA_EXTENDED_FRAME_BOUNDS 获取不含隐形边框的窗口外框，失败回退 GetWindowRect。"""
    if dwmapi is not None:
        try:
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd,
                _DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if hr == 0:
                return True
        except Exception as exc:
            log_exception_throttled("native", "dwm_frame_bounds", exc, context="查询 DWM 窗口边框失败")
    return bool(user32.GetWindowRect(hwnd, ctypes.byref(rect)))


@dataclass(frozen=True)
class FullscreenState:
    """区分当前屏全屏（需隐藏桌宠）与异屏全屏/系统专注演示态（可见但静默）的只读快照。"""

    same_monitor_fullscreen: bool = False
    other_monitor_fullscreen: bool = False
    system_quiet: bool = False
    notification_state: int | None = None

    @property
    def should_hide(self) -> bool:
        return self.same_monitor_fullscreen

    @property
    def should_quiet_only(self) -> bool:
        return (not self.same_monitor_fullscreen) and (
            self.other_monitor_fullscreen or self.system_quiet
        )


def query_user_notification_state() -> int | None:
    """纯只读查询 Windows shell32.SHQueryUserNotificationState；非 Windows 或异常返回 None。"""
    if not IS_WINDOWS or shell32 is None:
        return None
    fn = getattr(shell32, "SHQueryUserNotificationState", None)
    if fn is None:
        return None
    state = ctypes.c_int(0)
    try:
        hr = fn(ctypes.byref(state))
    except Exception:
        return None
    try:
        if int(hr) != 0:
            return None
        return int(state.value)
    except (TypeError, ValueError):
        return None


def is_system_quiet_or_fullscreen_state(state: int | None = None) -> bool:
    """识别系统通知态中的全屏/演示/专注勿扰（仅 QUNS 2/3/4/7；严禁误判 5/6）。"""
    val = query_user_notification_state() if state is None else state
    if val is None or isinstance(val, bool):
        return False
    try:
        code = int(val)
    except (TypeError, ValueError):
        return False
    return code in _QUIET_OR_FULLSCREEN_QUNS


def fullscreen_foreground(own_handles=(), *, pet_handle=None, same_monitor_only=False):
    """检测前台窗口是否占满显示器。

    当 ``same_monitor_only=True`` 且提供 ``pet_handle`` 时，仅在前台全屏窗口与桌宠
    位于同一台显示器上时返回 True，避免副屏看视频/开会时把主屏桌宠一并藏起来。
    """
    if not IS_WINDOWS:
        return False
    hwnd = user32.GetForegroundWindow()
    if not hwnd or hwnd in own_handles:
        return False
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    rect = wintypes.RECT()
    monitor = _MONITORINFO()
    monitor.cbSize = ctypes.sizeof(monitor)
    handle = user32.MonitorFromWindow(hwnd, 2)
    if same_monitor_only and pet_handle:
        pet_monitor = user32.MonitorFromWindow(wintypes.HWND(int(pet_handle)), 2)
        if pet_monitor and handle and pet_monitor != handle:
            return False
    if not _window_visible_rect(hwnd, rect) or not user32.GetMonitorInfoW(handle, ctypes.byref(monitor)):
        return False
    m = monitor.rcMonitor
    if not (rect.left <= m.left and rect.top <= m.top and rect.right >= m.right and rect.bottom >= m.bottom):
        return False
    # 排除带标题栏的常规最大化窗口（例如开启“自动隐藏任务栏”时贴满显示器但并非真全屏）
    is_zoomed_fn = getattr(user32, "IsZoomed", None)
    get_style_fn = getattr(user32, "GetWindowLongW", None)
    if is_zoomed_fn is not None and get_style_fn is not None:
        if is_zoomed_fn(hwnd):
            style = int(get_style_fn(hwnd, _GWL_STYLE))
            if (style & _WS_CAPTION) == _WS_CAPTION:
                within_normal_maximized = (
                    rect.left >= m.left - _MAXIMIZED_BOUND_MARGIN
                    and rect.top >= m.top - _MAXIMIZED_BOUND_MARGIN
                    and rect.right <= m.right + _MAXIMIZED_BOUND_MARGIN
                    and rect.bottom <= m.bottom + _MAXIMIZED_BOUND_MARGIN
                )
                if within_normal_maximized:
                    return False
    return True


def fullscreen_state_for_widget(
    widget,
    own_handles=(),
    *,
    same_monitor_only: bool = True,
    include_system_state: bool = True,
) -> FullscreenState:
    """区分桌宠所在屏全屏（需避让隐藏）vs 异屏全屏/系统专注演示态（保留可见但静默）。"""
    pet_handle: int | None = None
    if isinstance(widget, int) and not isinstance(widget, bool):
        pet_handle = widget
    elif widget is not None:
        win_id_fn = getattr(widget, "winId", None)
        if callable(win_id_fn):
            try:
                pet_handle = int(win_id_fn())
            except Exception:
                pet_handle = None

    kwarg_supported = True
    try:
        same_fs = bool(fullscreen_foreground(
            own_handles,
            pet_handle=pet_handle,
            same_monitor_only=same_monitor_only,
        ))
    except TypeError:
        kwarg_supported = False
        same_fs = bool(fullscreen_foreground(own_handles))

    other_fs = False
    if same_monitor_only and not same_fs and kwarg_supported:
        try:
            any_fs = bool(fullscreen_foreground(
                own_handles,
                pet_handle=pet_handle,
                same_monitor_only=False,
            ))
            other_fs = any_fs
        except TypeError:
            other_fs = False

    notif_state: int | None = None
    system_quiet = False
    if include_system_state:
        notif_state = query_user_notification_state()
        system_quiet = is_system_quiet_or_fullscreen_state(notif_state)

    return FullscreenState(
        same_monitor_fullscreen=same_fs,
        other_monitor_fullscreen=other_fs,
        system_quiet=system_quiet,
        notification_state=notif_state,
    )


def _rects_intersect(a, b):
    return a.left < b.right and a.right > b.left and a.top < b.bottom and a.bottom > b.top


def is_window_below_taskbar(hwnd, *, require_overlap=True):
    """检查同屏可见任务栏当前是否排在目标窗口 Z-order 之上。

    若上方存在活跃的经典右键菜单（#32768），返回 False 以避免遮挡系统弹出菜单。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    target = wintypes.HWND(int(hwnd))
    target_monitor = user32.MonitorFromWindow(target, 2)
    target_rect = wintypes.RECT()
    if require_overlap and not user32.GetWindowRect(target, ctypes.byref(target_rect)):
        return False
    cls = ctypes.create_unicode_buffer(128)
    bar_rect = wintypes.RECT()
    found_taskbar = False
    seen = set()
    cur = user32.GetWindow(target, _GW_HWNDPREV)
    for _ in range(512):
        if not cur:
            break
        key = int(cur) if isinstance(cur, int) else (cur.value if hasattr(cur, "value") else cur)
        if not key or key in seen:
            break
        seen.add(key)
        if user32.IsWindowVisible(cur):
            cls.value = ""
            user32.GetClassNameW(cur, cls, 128)
            name = cls.value
            if name == _POPUP_MENU_CLASS:
                return False
            if name in _TASKBAR_CLASSES:
                bar_monitor = user32.MonitorFromWindow(cur, 2)
                same_monitor = not target_monitor or not bar_monitor or bar_monitor == target_monitor
                if same_monitor:
                    if not require_overlap:
                        found_taskbar = True
                    elif user32.GetWindowRect(cur, ctypes.byref(bar_rect)) and _rects_intersect(target_rect, bar_rect):
                        found_taskbar = True
        cur = user32.GetWindow(cur, _GW_HWNDPREV)
    return found_taskbar


def raise_above_taskbar(hwnd, overlay_handles=(), *, require_overlap=True):
    """仅当任务栏跑到了桌宠 Z-order 上方时，以不抢焦点方式将桌宠及其可见浮层重新置顶。"""
    if not IS_WINDOWS or not hwnd:
        return False
    if not is_window_below_taskbar(hwnd, require_overlap=require_overlap):
        return False
    flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
    topmost = wintypes.HWND(_HWND_TOPMOST)
    top = wintypes.HWND(_HWND_TOP)
    seen = set()
    for handle in (hwnd, *overlay_handles):
        if not handle:
            continue
        raw = int(handle)
        if raw in seen:
            continue
        seen.add(raw)
        win = wintypes.HWND(raw)
        user32.SetWindowPos(win, topmost, 0, 0, 0, 0, flags)
        user32.SetWindowPos(win, top, 0, 0, 0, 0, flags)
    return True


def is_window_below_target(hwnd, target_hwnd):
    """检查目标窗口当前是否排在桌宠窗口 Z-order 之上；若上方存在活跃右键菜单则返回 False。"""
    if not IS_WINDOWS or not hwnd or not target_hwnd:
        return False
    pet_raw = int(hwnd)
    target_raw = int(target_hwnd)
    if pet_raw == target_raw:
        return False
    cls = ctypes.create_unicode_buffer(128)
    seen = {pet_raw}
    found_target = False
    cur = user32.GetWindow(wintypes.HWND(pet_raw), _GW_HWNDPREV)
    for _ in range(512):
        if not cur:
            break
        key = int(cur) if isinstance(cur, int) else (cur.value if hasattr(cur, "value") else cur)
        if not key or key in seen:
            break
        seen.add(key)
        if user32.IsWindowVisible(cur):
            cls.value = ""
            user32.GetClassNameW(cur, cls, 128)
            if cls.value == _POPUP_MENU_CLASS:
                return False
            if key == target_raw:
                found_target = True
        cur = user32.GetWindow(cur, _GW_HWNDPREV)
    return found_target


def raise_above_window(hwnd, target_hwnd, overlay_handles=(), *, force=False):
    """在坐窗口期间以不抢焦点方式维持桌宠及其浮层位于宿主窗口之上。"""
    if not IS_WINDOWS or not hwnd:
        return False
    if not force:
        if not target_hwnd or not is_window_below_target(hwnd, target_hwnd):
            return False
    else:
        # 强制初始置顶前仍避让活跃的经典右键菜单，防止遮挡系统菜单。
        pet_raw = int(hwnd)
        cls = ctypes.create_unicode_buffer(128)
        seen = {pet_raw}
        cur = user32.GetWindow(wintypes.HWND(pet_raw), _GW_HWNDPREV)
        for _ in range(128):
            if not cur:
                break
            key = int(cur) if isinstance(cur, int) else (cur.value if hasattr(cur, "value") else cur)
            if not key or key in seen:
                break
            seen.add(key)
            if user32.IsWindowVisible(cur):
                cls.value = ""
                user32.GetClassNameW(cur, cls, 128)
                if cls.value == _POPUP_MENU_CLASS:
                    return False
            cur = user32.GetWindow(cur, _GW_HWNDPREV)
    flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
    topmost = wintypes.HWND(_HWND_TOPMOST)
    top = wintypes.HWND(_HWND_TOP)
    seen = set()
    for handle in (hwnd, *overlay_handles):
        if not handle:
            continue
        raw = int(handle)
        if raw in seen:
            continue
        seen.add(raw)
        win = wintypes.HWND(raw)
        user32.SetWindowPos(win, topmost, 0, 0, 0, 0, flags)
        user32.SetWindowPos(win, top, 0, 0, 0, 0, flags)
    return True


class ForegroundTaskbarWatcher:
    """监听外部窗口切换、最小化与菜单关闭事件，及时维护坐任务栏时的置顶层级。"""

    def __init__(self, callback):
        self._user_callback = callback
        self._callback = None
        self._hooks = []

    def start(self):
        if not IS_WINDOWS or self._hooks:
            return False
        flags = _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS

        def _on_event(*_args):
            try:
                self._user_callback()
            except Exception as exc:
                log_exception_throttled("native", "winevent_callback", exc, context="WinEvent 窗口监听回调异常")

        self._callback = _WINEVENTPROC(_on_event)
        for low, high in _ZORDER_WATCH_EVENTS:
            hook = user32.SetWinEventHook(low, high, None, self._callback, 0, 0, flags)
            if hook:
                self._hooks.append(hook)
        if not self._hooks:
            self._callback = None
            return False
        return True

    def stop(self):
        hooks, self._hooks = self._hooks, []
        if IS_WINDOWS:
            for hook in hooks:
                try:
                    user32.UnhookWinEvent(hook)
                except Exception as exc:
                    log_exception_throttled("native", "unhook_winevent", exc, context="注销 WinEvent 钩子失败")
        self._callback = None


class VoicePlayer:
    """由 native_audio.NativeAudioPlayer（纯 ctypes waveOut 流式引擎）驱动的语音/音效播放器。

    彻底摆脱 Windows MCI（mciSendStringW）的特殊路径、单实例混音与无口型同步缺陷，
    保持既有 play / play_async / stop / set_volume / duration_seconds / close 兼容契约，
    并暴露流式续播与 30fps 真实声波口型查询接口。
    """

    def __init__(self, alias_prefix="miku_voice_"):
        from native_audio import NativeAudioPlayer

        self.alias = f"{alias_prefix}{os.getpid()}_{id(self) & 0xFFFF:x}"
        self._backend = NativeAudioPlayer(name=alias_prefix, enabled=IS_WINDOWS)

    def command(self, command, *, timeout=0.6):
        """历史 MCI 调试接口兼容存根（v3.0 起已全面迁至 NativeAudioPlayer，不再调用 mciSendStringW）。"""
        return 1

    def begin_stream(self, volume=65):
        return self._backend.begin_stream(volume=volume)

    def enqueue_file(self, path, volume=65, *, gen=None, on_started=None, on_finished=None):
        return self._backend.enqueue_file(
            path,
            volume=volume,
            gen=gen,
            on_started=on_started,
            on_finished=on_finished,
        )

    def enqueue_pcm(self, clip, volume=65, *, gen=None, on_started=None, on_finished=None):
        return self._backend.enqueue_pcm(
            clip,
            volume=volume,
            gen=gen,
            on_started=on_started,
            on_finished=on_finished,
        )

    def stop(self):
        self._backend.stop()

    def duration_seconds(self):
        return self._backend.duration_seconds()

    def is_playing(self):
        return self._backend.is_playing()

    def playback_position_seconds(self):
        return self._backend.playback_position_seconds()

    def current_mouth_level(self):
        return self._backend.current_mouth_level()

    def current_mouth_shape(self):
        return self._backend.current_mouth_shape()

    def set_volume(self, volume):
        self._backend.set_volume(volume)

    def play_async(self, path, volume=65, *, repeat=False, on_result=None):
        """零阻塞异步播放接口；若排队或解码期间发生新的 play/stop，过时请求会被自动丢弃。

        ``on_result``（可选）在 worker 线程以 ``on_result(ok: bool, duration: float)`` 签名回调。
        """
        return self._backend.play_async(path, volume=volume, repeat=repeat, on_result=on_result)

    def play(self, path, volume=65, *, repeat=False):
        return self._backend.play(path, volume=volume, repeat=repeat)

    def close(self):
        self._backend.close()

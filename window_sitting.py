"""活动窗口标题栏坐姿（Window Sitting）探测、多屏混合 DPI 换算、遮挡判定与轻量事件监听。

隐私红线：本模块严禁采集任何窗口标题文本，仅基于窗口句柄、窗口类名、样式位、
进程 PID、DWM 几何外框与 Z-order 关系完成安全筛选与坐标跟随。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os

from PySide6.QtCore import QPoint, QRect

from miku_core.runtime_log import log_exception_throttled
import native
import screen_edge


DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

GWL_STYLE = -16
GWL_EXSTYLE = -20

GW_HWNDNEXT = 2
GW_HWNDPREV = 3

WS_CHILD = 0x40000000
WS_CAPTION = 0x00C00000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000

MONITOR_DEFAULTTONEAREST = 2

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MOVESIZEEND = 0x000B
EVENT_SYSTEM_MINIMIZESTART = 0x0016
EVENT_OBJECT_DESTROY = 0x8001
EVENT_OBJECT_LOCATIONCHANGE = 0x800B

OBJID_WINDOW = 0
CHILDID_SELF = 0

WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002

MIN_WINDOW_WIDTH_FLOOR = 180
MIN_WINDOW_HEIGHT = 80
MIN_BORDERLESS_HEIGHT = 160
MAX_ZORDER_WALK = 512

EXCLUDED_WINDOW_CLASSES = frozenset((
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "Windows.UI.Core.CoreWindow",
    "ApplicationFrameInputSinkWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "#32768",
    "Shell_InputSwitchTopLevelWindow",
    "Xaml_WindowedPopupClass",
    "EdgeUiInputTopWndClass",
))

# 不构成真实视觉遮挡的透明壳/桌面底层窗口类（普通应用、弹窗与任务栏均计入遮挡）
_NON_OCCLUDING_CLASSES = frozenset((
    "Progman",
    "WorkerW",
    "Windows.UI.Core.CoreWindow",
    "ApplicationFrameInputSinkWindow",
    "EdgeUiInputTopWndClass",
))

_WINDOW_WATCH_EVENTS = (
    (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND),
    (EVENT_SYSTEM_MOVESIZEEND, EVENT_SYSTEM_MOVESIZEEND),
    (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZESTART),
    (EVENT_OBJECT_DESTROY, EVENT_OBJECT_DESTROY),
    (EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE),
)


class _MonitorInfoEx(ctypes.Structure):
    """MONITORINFOEXW 结构体，用于在多显示器混合 DPI 场景下按设备名精确换算逻辑坐标。"""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("monitor", wintypes.RECT),
        ("work", wintypes.RECT),
        ("flags", wintypes.DWORD),
        ("device", wintypes.WCHAR * 32),
    ]


_WINEVENTPROC = (
    ctypes.WINFUNCTYPE(
        None,
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.HWND,
        wintypes.LONG,
        wintypes.LONG,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    if os.name == "nt"
    else None
)


@dataclass
class WindowSitTarget:
    """可停靠坐姿的外部窗口目标（逻辑桌面坐标系）。"""

    hwnd: int
    rect: QRect
    screen_name: str


def _normalize_hwnd(value) -> int:
    if not value:
        return 0
    if isinstance(value, int):
        return value
    raw = getattr(value, "value", None)
    if raw is None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0
    return int(raw)


def _rect_tuple(rect) -> tuple[int, int, int, int]:
    """兼容 ctypes RECT、QRect 及四元组 (left, top, right, bottom)。"""
    if isinstance(rect, QRect):
        return (rect.left(), rect.top(), rect.left() + rect.width(), rect.top() + rect.height())
    if isinstance(rect, tuple) and len(rect) == 4:
        return (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def physical_rect_to_logical(phys_rect, mon_rect, screen_geo: QRect) -> QRect:
    """将 Windows 物理外框按所在显示器的相对比例换算为 Qt 逻辑 QRect。

    直接复用 screen_edge.taskbar_rect 验证过的相对比例映射公式，兼容副屏负原点与分数 DPI。
    """
    pl, pt, pr, pb = _rect_tuple(phys_rect)
    ml, mt, mr, mb = _rect_tuple(mon_rect)
    xscale = screen_geo.width() / max(1, mr - ml)
    yscale = screen_geo.height() / max(1, mb - mt)
    left = screen_geo.x() + round((pl - ml) * xscale)
    top = screen_geo.y() + round((pt - mt) * yscale)
    width = max(0, round((pr - pl) * xscale))
    height = max(0, round((pb - pt) * yscale))
    return QRect(int(left), int(top), int(width), int(height))


def _default_reach(pet_size: int) -> int:
    return min(28, max(16, round(pet_size * 0.09)))


def _match_screen_by_device(device_name: str, screens):
    if not screens:
        return None
    target = str(device_name or "").casefold()
    if target:
        for screen in screens:
            name = str(getattr(screen, "name", lambda: "")() or "").casefold()
            if name == target:
                return screen
        # 容错兼容简写设备名（例如测试 mock 的 "DISPLAY1" 对应 "\\\\.\\DISPLAY1"）
        for screen in screens:
            name = str(getattr(screen, "name", lambda: "")() or "").casefold()
            if name and (name.endswith(target) or target.endswith(name)):
                return screen
        if all(not str(getattr(s, "name", lambda: "")() or "") for s in screens):
            return screens[0]
        return None
    return screens[0]


def _get_window_class_name(user32, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    try:
        user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    except Exception:
        return ""
    return buf.value


def _get_window_pid(user32, hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    try:
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    except Exception:
        return 0
    return int(pid.value)


def _is_window_cloaked(dwmapi, hwnd: int) -> bool:
    if dwmapi is None:
        return False
    cloaked = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and int(cloaked.value) != 0
    except Exception:
        return False


def _get_window_physical_rect(user32, dwmapi, hwnd: int) -> wintypes.RECT | None:
    rect = wintypes.RECT()
    if dwmapi is not None:
        try:
            hr = dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
                return rect
        except Exception as exc:
            log_exception_throttled("window_sitting", "dwm_window_rect", exc, context="查询 DWM 窗口边框矩形失败")
    try:
        if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            if rect.right > rect.left and rect.bottom > rect.top:
                return rect
    except Exception as exc:
        log_exception_throttled("window_sitting", "get_window_rect", exc, context="查询 Win32 窗口矩形失败")
    return None


def _get_monitor_info_ex(user32, hwnd: int) -> _MonitorInfoEx | None:
    try:
        monitor = user32.MonitorFromWindow(wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return None
        info = _MonitorInfoEx()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        return info
    except Exception:
        return None


def _covers_full_rect(rect, container) -> bool:
    rl, rt, rr, rb = _rect_tuple(rect)
    cl, ct, cr, cb = _rect_tuple(container)
    return rl <= cl and rt <= ct and rr >= cr and rb >= cb


def _get_window_logical_rect(user32, dwmapi, hwnd: int, screens) -> tuple[QRect, str, _MonitorInfoEx, wintypes.RECT] | None:
    phys = _get_window_physical_rect(user32, dwmapi, hwnd)
    if phys is None:
        return None
    info = _get_monitor_info_ex(user32, hwnd)
    if info is None:
        return None
    screen = _match_screen_by_device(info.device, screens)
    if screen is None:
        return None
    logical = physical_rect_to_logical(phys, info.monitor, screen.geometry())
    if logical.isEmpty():
        return None
    return logical, str(getattr(screen, "name", lambda: "")() or ""), info, phys


def is_eligible_window(
    hwnd: int,
    own_pid: int | None,
    excluded_hwnds=(),
    *,
    pet_size: int = 240,
    screens=None,
) -> bool:
    """判定指定顶层窗口是否允许作为桌宠标题栏坐姿宿主（绝不读取任何窗口标题）。"""
    if not native.IS_WINDOWS or native.user32 is None:
        return False
    hwnd_int = _normalize_hwnd(hwnd)
    if hwnd_int == 0:
        return False
    excluded = {_normalize_hwnd(h) for h in (excluded_hwnds or ())}
    if hwnd_int in excluded:
        return False

    user32 = native.user32
    dwmapi = native.dwmapi
    win = wintypes.HWND(hwnd_int)

    try:
        if not user32.IsWindow(win) or not user32.IsWindowVisible(win) or user32.IsIconic(win):
            return False
    except Exception:
        return False

    if _is_window_cloaked(dwmapi, hwnd_int):
        return False

    own = os.getpid() if own_pid is None else int(own_pid)
    if own and _get_window_pid(user32, hwnd_int) == own:
        return False

    cls_name = _get_window_class_name(user32, hwnd_int)
    if cls_name in EXCLUDED_WINDOW_CLASSES:
        return False

    try:
        style = int(user32.GetWindowLongW(win, GWL_STYLE)) & 0xFFFFFFFF
        ex_style = int(user32.GetWindowLongW(win, GWL_EXSTYLE)) & 0xFFFFFFFF
    except Exception:
        return False

    if style & WS_CHILD:
        return False
    if ex_style & WS_EX_TRANSPARENT:
        return False
    if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
        return False

    phys = _get_window_physical_rect(user32, dwmapi, hwnd_int)
    if phys is None:
        return False
    info = _get_monitor_info_ex(user32, hwnd_int)
    if info is None:
        return False
    # 排除占满所在显示器完整几何矩形的全屏窗口（视频/游戏/PPT 等）
    if _covers_full_rect(phys, info.monitor):
        return False

    width = int(phys.right - phys.left)
    height = int(phys.bottom - phys.top)
    if screens:
        screen = _match_screen_by_device(info.device, screens)
        if screen is not None:
            logical = physical_rect_to_logical(phys, info.monitor, screen.geometry())
            width, height = logical.width(), logical.height()

    min_width = max(MIN_WINDOW_WIDTH_FLOOR, round(pet_size * 0.7))
    if width < min_width or height < MIN_WINDOW_HEIGHT:
        return False
    if (style & WS_CAPTION) != WS_CAPTION and height < MIN_BORDERLESS_HEIGHT:
        return False
    return True


def query_window_sit_rect(hwnd: int, screens) -> tuple[QRect, str] | None:
    """实时查询宿主窗口当前逻辑 QRect 与所在显示器名；销毁/隐藏/最小化/Cloaked/全屏返回 None。"""
    if not native.IS_WINDOWS or native.user32 is None:
        return None
    hwnd_int = _normalize_hwnd(hwnd)
    if hwnd_int == 0 or not screens:
        return None

    user32 = native.user32
    dwmapi = native.dwmapi
    win = wintypes.HWND(hwnd_int)

    try:
        if not user32.IsWindow(win) or not user32.IsWindowVisible(win) or user32.IsIconic(win):
            return None
    except Exception:
        return None

    if _is_window_cloaked(dwmapi, hwnd_int):
        return None

    resolved = _get_window_logical_rect(user32, dwmapi, hwnd_int, screens)
    if resolved is None:
        return None
    logical, screen_name, info, phys = resolved
    if _covers_full_rect(phys, info.monitor):
        return None
    return logical, screen_name


def sit_spot_rect(win_rect: QRect, sit_pos: QPoint, pet_size: int) -> QRect:
    """计算桌宠坐在窗口顶边时的逻辑接触区，用于判定是否被前层窗口遮挡。"""
    spot_w = max(36, round(pet_size * 0.34))
    spot_h = min(24, max(8, win_rect.height()))
    center_x = sit_pos.x() + pet_size // 2
    width = min(spot_w, max(1, win_rect.width()))
    left = max(win_rect.left(), min(center_x - width // 2, win_rect.right() - width + 1))
    return QRect(int(left), int(win_rect.top()), int(width), int(spot_h))


def is_rect_occluded_by(spot_rect: QRect, occluder_rect: QRect) -> bool:
    """判断单个前层窗口逻辑矩形是否遮挡坐点中心或至少一半接触面积。"""
    if spot_rect.isEmpty() or occluder_rect.isEmpty():
        return False
    if occluder_rect.contains(spot_rect.center()):
        return True
    inter = spot_rect.intersected(occluder_rect)
    if inter.isEmpty():
        return False
    spot_area = max(1, spot_rect.width() * spot_rect.height())
    return inter.width() * inter.height() * 2 >= spot_area


def is_sit_spot_occluded(
    hwnd: int,
    spot_rect_logical: QRect,
    screens,
    *,
    own_pid: int | None = None,
    excluded_hwnds=(),
) -> bool:
    """沿 Z-order (GW_HWNDPREV) 检查目标窗口顶边坐点是否被更靠前的不透明窗口遮挡。"""
    if not native.IS_WINDOWS or native.user32 is None:
        return False
    hwnd_int = _normalize_hwnd(hwnd)
    if hwnd_int == 0 or spot_rect_logical is None or spot_rect_logical.isEmpty() or not screens:
        return False

    user32 = native.user32
    dwmapi = native.dwmapi
    own = os.getpid() if own_pid is None else int(own_pid)
    excluded = {_normalize_hwnd(h) for h in (excluded_hwnds or ())}
    seen = {hwnd_int}

    try:
        cur = user32.GetWindow(wintypes.HWND(hwnd_int), GW_HWNDPREV)
    except Exception:
        return False

    for _ in range(MAX_ZORDER_WALK):
        key = _normalize_hwnd(cur)
        if not key or key in seen:
            break
        seen.add(key)
        if key not in excluded:
            win = wintypes.HWND(key)
            try:
                visible = bool(user32.IsWindowVisible(win)) and not bool(user32.IsIconic(win))
            except Exception:
                visible = False
            if visible and not _is_window_cloaked(dwmapi, key):
                if not (own and _get_window_pid(user32, key) == own):
                    cls_name = _get_window_class_name(user32, key)
                    if cls_name not in _NON_OCCLUDING_CLASSES:
                        try:
                            ex_style = int(user32.GetWindowLongW(win, GWL_EXSTYLE)) & 0xFFFFFFFF
                        except Exception:
                            ex_style = 0
                        if not (ex_style & WS_EX_TRANSPARENT):
                            resolved = _get_window_logical_rect(user32, dwmapi, key, screens)
                            if resolved is not None and is_rect_occluded_by(spot_rect_logical, resolved[0]):
                                return True
        try:
            cur = user32.GetWindow(wintypes.HWND(key), GW_HWNDPREV)
        except Exception:
            break
    return False


def compute_window_sit_position(
    win_rect: QRect,
    offset_x: int,
    pet_size: int,
    screen_geo: QRect,
) -> tuple[QPoint, int] | None:
    """根据宿主窗口逻辑矩形、相对横偏移与屏幕区域计算坐姿坐标与夹紧后的偏移。

    复用 screen_edge.SEAT_Y (390.0) 对齐臀部与窗口顶边；当窗口缩窄或顶边过高导致
    桌宠头部大部出屏时返回 None 以触发优雅跳回。
    """
    if win_rect is None or win_rect.isEmpty() or screen_geo is None or screen_geo.isEmpty():
        return None
    if pet_size <= 0:
        return None
    if win_rect.width() < pet_size * 0.6 or win_rect.height() < 40:
        return None

    y = round(win_rect.top() - 5 - pet_size * screen_edge.SEAT_Y / 512)
    if y < screen_geo.top() - round(pet_size * 0.45):
        return None
    if win_rect.top() > screen_geo.bottom() - 20:
        return None

    vis_left = max(win_rect.left(), screen_geo.left())
    vis_right = min(win_rect.right(), screen_geo.right())
    if vis_right - vis_left + 1 < pet_size * 0.5:
        return None

    half = pet_size // 2
    edge_inset = max(16, min(pet_size // 4, win_rect.width() // 4))
    win_min_x = win_rect.left() + edge_inset - half
    win_max_x = win_rect.right() - edge_inset - half
    scr_min_x = screen_geo.left()
    scr_max_x = max(scr_min_x, screen_geo.right() - pet_size + 1)

    low_x = max(win_min_x, scr_min_x)
    high_x = min(win_max_x, scr_max_x)
    if low_x > high_x:
        center_low = max(vis_left + 16, scr_min_x + half)
        center_high = min(vis_right - 16, scr_max_x + half)
        if center_low > center_high:
            return None
        low_x = center_low - half
        high_x = center_high - half

    raw_x = win_rect.left() + int(offset_x)
    clamped_x = max(low_x, min(raw_x, high_x))
    return QPoint(int(clamped_x), int(y)), int(clamped_x - win_rect.left())


def _coerce_candidate(item) -> WindowSitTarget | None:
    if isinstance(item, WindowSitTarget):
        return item
    if hasattr(item, "hwnd") and hasattr(item, "rect") and hasattr(item, "screen_name"):
        return WindowSitTarget(int(item.hwnd), QRect(item.rect), str(item.screen_name))
    if isinstance(item, tuple) and len(item) == 3:
        return WindowSitTarget(int(item[0]), QRect(item[1]), str(item[2]))
    return None


def match_window_sit_zone(
    candidates,
    pointer: QPoint,
    pet_pos: QPoint,
    pet_size: int,
    screens,
    *,
    reach: int | None = None,
    foreground_hwnd: int | None = None,
    is_occluded=None,
) -> WindowSitTarget | None:
    """纯逻辑顶边吸附带匹配（无 Win32 硬件依赖），供线上枚举与单元测试共用。

    candidates 需按 Z-order 从前到后（top-to-bottom）排列。
    """
    if not candidates or not screens or pet_size <= 0:
        return None
    band = _default_reach(pet_size) if reach is None else max(1, int(reach))
    foot_y = pet_pos.y() + 5 + pet_size * 489 / 512
    pointer_y = pointer.y()
    center_x = pet_pos.x() + pet_size / 2
    min_width = max(MIN_WINDOW_WIDTH_FLOOR, round(pet_size * 0.7))

    ordered: list[WindowSitTarget] = []
    for raw in candidates:
        cand = _coerce_candidate(raw)
        if cand is not None and cand.hwnd and not cand.rect.isEmpty():
            ordered.append(cand)
    if not ordered:
        return None

    screen_by_name = {
        str(getattr(s, "name", lambda: "")() or "").casefold(): s
        for s in screens
    }

    def _resolve_screen(cand: WindowSitTarget):
        key = cand.screen_name.casefold()
        if key and key in screen_by_name:
            return screen_by_name[key]
        center = cand.rect.center()
        for s in screens:
            if s.geometry().contains(center):
                return s
        return screens[0] if len(screens) == 1 else None

    fg_int = _normalize_hwnd(foreground_hwnd)
    matched_fg: WindowSitTarget | None = None
    best: tuple[float, int, WindowSitTarget] | None = None

    for idx, cand in enumerate(ordered):
        rect = cand.rect
        if rect.width() < min_width or rect.height() < MIN_WINDOW_HEIGHT:
            continue
        screen = _resolve_screen(cand)
        if screen is None:
            continue
        geo = screen.geometry()
        # 纯逻辑防御：排除完整覆盖屏幕几何的全屏候选
        if _covers_full_rect(rect, geo):
            continue
        if not (rect.left() + 16 <= center_x <= rect.right() - 16):
            continue
        dist = min(abs(pointer_y - rect.top()), abs(foot_y - rect.top()))
        if dist > band:
            continue

        computed = compute_window_sit_position(rect, pet_pos.x() - rect.left(), pet_size, geo)
        if computed is None:
            continue
        sit_pos, _ = computed
        spot = sit_spot_rect(rect, sit_pos, pet_size)

        # 先检查 Z-order 中位于该候选之前的所有候选窗口是否遮挡该顶边坐点
        occluded = any(
            prev.hwnd != cand.hwnd and is_rect_occluded_by(spot, prev.rect)
            for prev in ordered[:idx]
        )
        if not occluded and callable(is_occluded):
            occluded = bool(is_occluded(cand.hwnd, spot))
        if occluded:
            continue

        if fg_int and cand.hwnd == fg_int:
            matched_fg = cand
            break
        key_rank = (float(dist), idx)
        if best is None or key_rank < (best[0], best[1]):
            best = (float(dist), idx, cand)

    if matched_fg is not None:
        return matched_fg
    return best[2] if best is not None else None


def find_sit_target_at(
    pointer: QPoint,
    pet_pos: QPoint,
    pet_size: int,
    screens,
    *,
    own_pid: int | None = None,
    excluded_hwnds=(),
    reach: int | None = None,
) -> WindowSitTarget | None:
    """在拖拽释放点探测可坐的活动窗口标题栏目标（优先前台窗口，再按 Z-order 择优）。"""
    if not native.IS_WINDOWS or native.user32 is None or not screens or pet_size <= 0:
        return None

    user32 = native.user32
    dwmapi = native.dwmapi
    own = os.getpid() if own_pid is None else int(own_pid)
    excluded = tuple(_normalize_hwnd(h) for h in (excluded_hwnds or ()) if _normalize_hwnd(h))

    def _occluded_check(hwnd_val: int, spot: QRect) -> bool:
        return is_sit_spot_occluded(hwnd_val, spot, screens, own_pid=own, excluded_hwnds=excluded)

    # 1. 快速路径：优先检测当前前台窗口，绝大多数日常拖拽无需枚举整个 Z-order
    fg_hwnd = 0
    try:
        fg_hwnd = _normalize_hwnd(user32.GetForegroundWindow())
    except Exception:
        fg_hwnd = 0

    if fg_hwnd and is_eligible_window(fg_hwnd, own, excluded, pet_size=pet_size, screens=screens):
        queried = query_window_sit_rect(fg_hwnd, screens)
        if queried is not None:
            fg_target = WindowSitTarget(fg_hwnd, queried[0], queried[1])
            hit = match_window_sit_zone(
                (fg_target,),
                pointer,
                pet_pos,
                pet_size,
                screens,
                reach=reach,
                foreground_hwnd=fg_hwnd,
                is_occluded=_occluded_check,
            )
            if hit is not None:
                return hit

    # 2. 按 Z-order（GetTopWindow + GW_HWNDNEXT）从前到后收集候选并匹配最贴近顶边
    candidates: list[WindowSitTarget] = []
    seen: set[int] = set()
    try:
        cur = user32.GetTopWindow(None)
    except Exception:
        cur = 0

    for _ in range(MAX_ZORDER_WALK):
        key = _normalize_hwnd(cur)
        if not key or key in seen:
            break
        seen.add(key)
        if is_eligible_window(key, own, excluded, pet_size=pet_size, screens=screens):
            resolved = _get_window_logical_rect(user32, dwmapi, key, screens)
            if resolved is not None and not _covers_full_rect(resolved[3], resolved[2].monitor):
                candidates.append(WindowSitTarget(key, resolved[0], resolved[1]))
        try:
            cur = user32.GetWindow(wintypes.HWND(key), GW_HWNDNEXT)
        except Exception:
            break

    if not candidates:
        return None
    return match_window_sit_zone(
        candidates,
        pointer,
        pet_pos,
        pet_size,
        screens,
        reach=reach,
        foreground_hwnd=fg_hwnd,
        is_occluded=_occluded_check,
    )


class WindowSitWatcher:
    """基于 SetWinEventHook 的轻量窗口坐姿事件监听，无注入 DLL、可幂等启停防泄漏。"""

    def __init__(self, callback, target_hwnd: int = 0):
        self._user_callback = callback
        self._target_hwnd = _normalize_hwnd(target_hwnd)
        self._callback = None
        self._hooks: list = []

    @property
    def active(self) -> bool:
        return bool(self._hooks)

    @property
    def target_hwnd(self) -> int:
        return self._target_hwnd

    def set_target(self, hwnd: int):
        self._target_hwnd = _normalize_hwnd(hwnd)

    def _should_dispatch(self, event: int, hwnd: int, id_object: int, id_child: int) -> bool:
        if id_object != OBJID_WINDOW or id_child != CHILDID_SELF:
            return False
        if event in (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_MOVESIZEEND):
            return True
        if self._target_hwnd == 0:
            return True
        return _normalize_hwnd(hwnd) == self._target_hwnd

    def _dispatch(self, event: int, hwnd: int):
        cb = self._user_callback
        if cb is None:
            return
        try:
            cb(int(event), _normalize_hwnd(hwnd))
        except TypeError:
            try:
                cb()
            except Exception as exc:
                log_exception_throttled("window_sitting", "watcher_cb_fallback", exc, context="窗口坐姿监听无参回调异常")
        except Exception as exc:
            log_exception_throttled("window_sitting", "watcher_cb", exc, context="窗口坐姿监听回调异常")

    def start(self, target_hwnd: int | None = None) -> bool:
        if target_hwnd is not None:
            self._target_hwnd = _normalize_hwnd(target_hwnd)
        if not native.IS_WINDOWS or native.user32 is None:
            return False
        if self._hooks:
            return True
        flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS

        def _on_event(_hook, event, hwnd, id_object, id_child, _thread, _time):
            if self._should_dispatch(int(event), _normalize_hwnd(hwnd), int(id_object), int(id_child)):
                self._dispatch(int(event), _normalize_hwnd(hwnd))

        self._callback = _WINEVENTPROC(_on_event) if _WINEVENTPROC is not None else _on_event
        for low, high in _WINDOW_WATCH_EVENTS:
            try:
                hook = native.user32.SetWinEventHook(low, high, None, self._callback, 0, 0, flags)
            except Exception:
                hook = None
            if hook:
                self._hooks.append(hook)
        if not self._hooks:
            self._callback = None
            return False
        return True

    def stop(self):
        hooks, self._hooks = self._hooks, []
        if native.IS_WINDOWS and native.user32 is not None:
            for hook in hooks:
                try:
                    native.user32.UnhookWinEvent(hook)
                except Exception as exc:
                    log_exception_throttled("window_sitting", "unhook_winevent", exc, context="注销窗口坐姿 WinEvent 钩子失败")
        self._callback = None

    def __del__(self):
        try:
            self.stop()
        except (OSError, RuntimeError, AttributeError, TypeError):
            pass

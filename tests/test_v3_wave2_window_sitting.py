"""MikuDesktop v3.0 Wave 2A：活动窗口标题栏坐姿（Window Sitting）安全、逻辑与集成测试。"""
import ast
import ctypes
from ctypes import wintypes
from datetime import datetime
import os
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from edge_autonomy import EdgeAutonomySchedule, EdgeGlide
import main
import native
from pet_edge_state import ParabolicEdgeGlide
import screen_edge
import window_sitting as ws


def _make_screen(name: str, x: int, y: int, w: int, h: int, dpr: float = 1.0, bar_h: int = 0):
    geo = QRect(x, y, w, h)
    avail = QRect(x, y, w, h - bar_h)
    return SimpleNamespace(
        name=lambda: name,
        geometry=lambda: geo,
        availableGeometry=lambda: avail,
        devicePixelRatio=lambda: dpr,
    )


def _make_fake_win32(windows: dict[int, dict], monitors: dict[int, tuple[tuple[int, int, int, int], str]], *,
                     zorder: list[int] | None = None, foreground: int = 0):
    """构造可精确控制窗口属性、DWM 矩形、显示器与 Z-order 的纯内存 Win32 替身。"""
    order = list(zorder) if zorder is not None else list(windows.keys())
    set_pos_calls: list[tuple[int, int, int]] = []
    hook_calls: list[tuple[int, int]] = []
    unhook_calls: list[int] = []

    def _raw(h):
        if not h:
            return 0
        if isinstance(h, int):
            return h
        return int(getattr(h, "value", 0) or 0)

    def _fill_rect(ptr, coords):
        r = ptr._obj
        r.left, r.top, r.right, r.bottom = coords

    def is_window(h):
        return 1 if _raw(h) in windows else 0

    def is_visible(h):
        info = windows.get(_raw(h))
        return 1 if (info and info.get("visible", True)) else 0

    def is_iconic(h):
        info = windows.get(_raw(h))
        return 1 if (info and info.get("iconic", False)) else 0

    def get_class(h, buf, _n):
        info = windows.get(_raw(h))
        name = info.get("cls", "ApplicationWindow") if info else ""
        buf.value = name
        return len(name)

    def get_pid(h, pid_ptr):
        info = windows.get(_raw(h))
        pid_ptr._obj.value = int(info.get("pid", 9999)) if info else 0
        return 1

    def get_long(h, idx):
        info = windows.get(_raw(h))
        if not info:
            return 0
        if idx == ws.GWL_STYLE:
            return int(info.get("style", ws.WS_CAPTION))
        if idx == ws.GWL_EXSTYLE:
            return int(info.get("ex_style", 0))
        return 0

    def get_win_rect(h, rect_ptr):
        info = windows.get(_raw(h))
        if not info or "rect" not in info:
            return 0
        _fill_rect(rect_ptr, info["rect"])
        return 1

    def monitor_from_win(h, _flags):
        info = windows.get(_raw(h))
        return int(info.get("monitor", 1)) if info else 0

    def get_mon_info(mon, info_ptr):
        entry = monitors.get(_raw(mon))
        if not entry:
            return 0
        coords, device = entry
        obj = info_ptr._obj
        obj.monitor.left, obj.monitor.top, obj.monitor.right, obj.monitor.bottom = coords
        obj.work.left, obj.work.top, obj.work.right, obj.work.bottom = coords
        obj.device = device
        return 1

    def get_top_window(_parent):
        return order[0] if order else 0

    def get_window(h, cmd):
        key = _raw(h)
        if key not in order:
            return 0
        idx = order.index(key)
        if cmd == ws.GW_HWNDNEXT:
            return order[idx + 1] if idx + 1 < len(order) else 0
        if cmd == ws.GW_HWNDPREV:
            return order[idx - 1] if idx - 1 >= 0 else 0
        return 0

    def set_window_pos(h, insert_after, _x, _y, _cx, _cy, flags):
        set_pos_calls.append((_raw(h), _raw(insert_after), int(flags)))
        return 1

    def set_win_event_hook(low, high, _hmod, _cb, _pid, _tid, _flags):
        hook_calls.append((int(low), int(high)))
        return 7000 + len(hook_calls)

    def unhook_win_event(handle):
        unhook_calls.append(_raw(handle))
        return 1

    def dwm_get_attr(h, attr, ptr, _size):
        info = windows.get(_raw(h))
        if not info:
            return -1
        if attr == ws.DWMWA_CLOAKED:
            ptr._obj.value = int(info.get("cloaked", 0))
            return 0
        if attr == ws.DWMWA_EXTENDED_FRAME_BOUNDS:
            coords = info.get("dwm_rect", info.get("rect"))
            if coords is None:
                return -1
            _fill_rect(ptr, coords)
            return 0
        return -1

    fake_user32 = SimpleNamespace(
        IsWindow=is_window,
        IsWindowVisible=is_visible,
        IsIconic=is_iconic,
        GetClassNameW=get_class,
        GetWindowThreadProcessId=get_pid,
        GetWindowLongW=get_long,
        GetWindowRect=get_win_rect,
        MonitorFromWindow=monitor_from_win,
        GetMonitorInfoW=get_mon_info,
        GetForegroundWindow=lambda: foreground,
        GetTopWindow=get_top_window,
        GetWindow=get_window,
        SetWindowPos=set_window_pos,
        SetWinEventHook=set_win_event_hook,
        UnhookWinEvent=unhook_win_event,
        set_pos_calls=set_pos_calls,
        hook_calls=hook_calls,
        unhook_calls=unhook_calls,
    )
    fake_dwmapi = SimpleNamespace(DwmGetWindowAttribute=dwm_get_attr)
    return fake_user32, fake_dwmapi


class PrivacyAndCompatibilityTests(unittest.TestCase):
    def test_ast_zero_window_title_and_zero_windows_hook_in_window_sitting(self):
        forbidden = {
            "GetWindowTextW",
            "GetWindowTextA",
            "InternalGetWindowText",
            "SetWindowsHookEx",
            "SetWindowsHookExW",
            "SetWindowsHookExA",
        }
        source = Path(ws.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, forbidden)
            elif isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, forbidden)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for bad in forbidden:
                    self.assertNotIn(bad, node.value)
        for bad in forbidden:
            self.assertNotIn(bad, source)

    def test_edge_dock_backward_compatibility(self):
        # 位置参数与关键字调用均与历史签名 100% 兼容，新增字段带安全默认值
        d1 = screen_edge.EdgeDock("sit", "DISPLAY1", QPoint(10, 20), QPoint(30, 40), 100.0)
        self.assertEqual(d1.target_hwnd, 0)
        self.assertEqual(d1.window_offset_x, 0)
        self.assertIsNone(d1.window_rect)

        d2 = screen_edge.EdgeDock(
            "sit", "DISPLAY1", QPoint(10, 20), QPoint(30, 40), 100.0,
            auto=False, return_pos=QPoint(50, 60), stay_seconds=None,
            target_hwnd=12345, window_offset_x=88, window_rect=QRect(100, 200, 600, 400),
        )
        self.assertEqual(d2.target_hwnd, 12345)
        self.assertEqual(d2.window_offset_x, 88)
        self.assertEqual(d2.window_rect, QRect(100, 200, 600, 400))


class WindowSittingPureLogicTests(unittest.TestCase):
    def test_mixed_dpi_negative_origin_coordinate_conversion(self):
        # 左副屏：物理 (-1920, 0, 0, 1080) @ 150% DPI -> 逻辑 (-1920, 0, 1280, 720)
        left_screen = _make_screen(r"\\.\DISPLAY2", -1920, 0, 1280, 720, 1.5)
        # 主屏：物理 (0, 0, 2560, 1440) @ 125% DPI -> 逻辑 (0, 0, 2048, 1152)
        main_screen = _make_screen(r"\\.\DISPLAY1", 0, 0, 2048, 1152, 1.25)

        phys_on_left = (-1620, 300, -420, 900)  # 宽 1200px, 高 600px -> 逻辑宽 800, 高 400
        logical_left = ws.physical_rect_to_logical(phys_on_left, (-1920, 0, 0, 1080), left_screen.geometry())
        self.assertEqual(logical_left, QRect(-1720, 200, 800, 400))

        phys_on_main = (500, 375, 1750, 1125)  # 125% DPI -> 逻辑 (400, 300, 1000, 600)
        logical_main = ws.physical_rect_to_logical(phys_on_main, (0, 0, 2560, 1440), main_screen.geometry())
        self.assertEqual(logical_main, QRect(400, 300, 1000, 600))

    def test_compute_window_sit_position_alignment_clamping_and_bounds(self):
        screen_geo = QRect(0, 0, 1920, 1080)
        win = QRect(300, 260, 700, 500)
        pet_size = 240
        expected_y = round(win.top() - 5 - pet_size * screen_edge.SEAT_Y / 512)

        res = ws.compute_window_sit_position(win, 220, pet_size, screen_geo)
        self.assertIsNotNone(res)
        pos, offset = res
        self.assertEqual(pos, QPoint(520, expected_y))
        self.assertEqual(offset, 220)

        # 窗口缩窄后，原先较大的偏移会被平滑夹紧在顶边有效范围内
        narrow = QRect(300, 260, 220, 500)
        res_narrow = ws.compute_window_sit_position(narrow, 500, pet_size, screen_geo)
        self.assertIsNotNone(res_narrow)
        pos_n, offset_n = res_narrow
        self.assertEqual(pos_n.y(), expected_y)
        self.assertEqual(pos_n.x(), narrow.left() + offset_n)
        self.assertTrue(narrow.left() + 16 <= pos_n.x() + pet_size // 2 <= narrow.right() - 16)

        # 窗口顶边移出屏幕上方导致头部大部出屏 -> 返回 None 触发跳回
        too_high = QRect(300, 30, 700, 500)
        self.assertIsNone(ws.compute_window_sit_position(too_high, 200, pet_size, screen_geo))

        # 窗口宽度缩至 < pet_size * 0.6 -> 返回 None 触发跳回
        too_narrow = QRect(300, 260, 120, 500)
        self.assertIsNone(ws.compute_window_sit_position(too_narrow, 20, pet_size, screen_geo))

    def test_match_window_sit_zone_pointer_and_foot_triggers_zorder_and_exclusions(self):
        screen = _make_screen("DISPLAY1", 0, 0, 1920, 1080)
        pet_size = 240
        win_front = ws.WindowSitTarget(101, QRect(200, 260, 600, 420), "DISPLAY1")
        win_back = ws.WindowSitTarget(102, QRect(250, 320, 700, 480), "DISPLAY1")
        win_small = ws.WindowSitTarget(103, QRect(900, 300, 140, 200), "DISPLAY1")
        win_fullscreen = ws.WindowSitTarget(104, QRect(0, 0, 1920, 1080), "DISPLAY1")

        # 1. 鼠标 y 落入顶边吸附带命中
        pet_pos_ptr = QPoint(380, 120)
        hit = ws.match_window_sit_zone([win_front], QPoint(500, 266), pet_pos_ptr, pet_size, [screen])
        self.assertEqual(hit, win_front)

        # 2. 抓着头部拖放：鼠标远在上方，但脚底 foot_y 落入顶边吸附带同样命中
        foot_offset = round(5 + pet_size * 489 / 512)
        pet_pos_foot = QPoint(380, 260 - foot_offset + 4)
        hit_foot = ws.match_window_sit_zone([win_front], QPoint(500, 80), pet_pos_foot, pet_size, [screen])
        self.assertEqual(hit_foot, win_front)

        # 3. 水平中心在窗口顶边外侧不吸附
        out_x_pet = QPoint(50, 260 - foot_offset)
        self.assertIsNone(ws.match_window_sit_zone([win_front], QPoint(170, 260), out_x_pet, pet_size, [screen]))

        # 4. 过小窗口与全屏窗口排除
        self.assertIsNone(ws.match_window_sit_zone([win_small], QPoint(960, 300), QPoint(840, 120), pet_size, [screen]))
        self.assertIsNone(ws.match_window_sit_zone([win_fullscreen], QPoint(500, 2), QPoint(380, 0), pet_size, [screen]))

        # 5. Z-order 遮挡：win_back 在 (450, 320) 处被前层 win_front 盖住 -> 拒绝穿透吸附
        self.assertIsNone(
            ws.match_window_sit_zone([win_front, win_back], QPoint(450, 322), QPoint(330, 140), pet_size, [screen])
        )
        # 6. win_back 右侧露出段 (860, 320) 未被 win_front 覆盖 -> 正常命中 win_back
        hit_exposed = ws.match_window_sit_zone(
            [win_front, win_back], QPoint(860, 322), QPoint(740, 140), pet_size, [screen],
        )
        self.assertEqual(hit_exposed, win_back)


class WindowSittingWin32MockTests(unittest.TestCase):
    def test_is_eligible_window_filters_all_invalid_windows(self):
        screen = _make_screen(r"\\.\DISPLAY1", 0, 0, 1920, 1080)
        monitors = {1: ((0, 0, 1920, 1080), r"\\.\DISPLAY1")}
        own_pid = 4242
        windows = {
            1: {"cls": "Notepad", "pid": 1001, "rect": (200, 240, 900, 760)},
            2: {"cls": "Notepad", "pid": 1001, "rect": (200, 240, 900, 760), "visible": False},
            3: {"cls": "Notepad", "pid": 1001, "rect": (200, 240, 900, 760), "iconic": True},
            4: {"cls": "Notepad", "pid": 1001, "rect": (200, 240, 900, 760), "cloaked": 1},
            5: {"cls": "Qt6QWindowIcon", "pid": own_pid, "rect": (200, 240, 900, 760)},
            6: {"cls": "Shell_TrayWnd", "pid": 500, "rect": (0, 1032, 1920, 1080)},
            7: {"cls": "Progman", "pid": 500, "rect": (100, 100, 900, 700)},
            8: {"cls": "WorkerW", "pid": 500, "rect": (100, 100, 900, 700)},
            9: {"cls": "Windows.UI.Core.CoreWindow", "pid": 500, "rect": (100, 200, 900, 700)},
            10: {"cls": "ApplicationFrameInputSinkWindow", "pid": 500, "rect": (100, 200, 900, 700)},
            11: {"cls": "TopLevelWindowForOverflowXamlIsland", "pid": 500, "rect": (100, 200, 900, 700)},
            12: {"cls": "ToolPalette", "pid": 1001, "rect": (200, 240, 700, 600), "ex_style": ws.WS_EX_TOOLWINDOW},
            13: {
                "cls": "ToolApp", "pid": 1001, "rect": (200, 240, 700, 600),
                "ex_style": ws.WS_EX_TOOLWINDOW | ws.WS_EX_APPWINDOW,
            },
            14: {"cls": "Toast", "pid": 1001, "rect": (200, 240, 600, 360), "style": 0},  # 无 caption 且过矮
            15: {"cls": "Game", "pid": 1001, "rect": (0, 0, 1920, 1080)},  # 全屏
            16: {"cls": "Tiny", "pid": 1001, "rect": (200, 240, 350, 500)},  # 过窄 < 180
            17: {"cls": "Flat", "pid": 1001, "rect": (200, 240, 700, 300)},  # 过矮 < 80
        }
        u32, dwm = _make_fake_win32(windows, monitors)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            self.assertFalse(ws.is_eligible_window(0, own_pid, screens=[screen]))
            self.assertTrue(ws.is_eligible_window(1, own_pid, screens=[screen]))
            self.assertFalse(ws.is_eligible_window(1, own_pid, excluded_hwnds=(1,), screens=[screen]))
            for bad_hwnd in (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17):
                self.assertFalse(ws.is_eligible_window(bad_hwnd, own_pid, screens=[screen]), msg=f"hwnd={bad_hwnd}")
            # 带 WS_EX_APPWINDOW 的工具窗允许吸附
            self.assertTrue(ws.is_eligible_window(13, own_pid, screens=[screen]))

    def test_find_sit_target_at_prefers_foreground_and_respects_occlusion_and_mixed_dpi(self):
        left = _make_screen(r"\\.\DISPLAY2", -1920, 0, 1280, 720, 1.5)
        right = _make_screen(r"\\.\DISPLAY1", 0, 0, 1920, 1080, 1.0)
        monitors = {
            1: ((0, 0, 1920, 1080), r"\\.\DISPLAY1"),
            2: ((-1920, 0, 0, 1080), r"\\.\DISPLAY2"),
        }
        own_pid = 8888
        windows = {
            # 自身进程透明浮层排在最前面 -> 绝不应算遮挡
            10: {"cls": "Qt6QWindowToolSaveBits", "pid": own_pid, "rect": (300, 200, 900, 600), "monitor": 1},
            # 透明鼠标穿透覆盖层排在前面 -> 绝不应算遮挡
            11: {
                "cls": "Overlay", "pid": 2001, "rect": (300, 200, 900, 600),
                "ex_style": ws.WS_EX_TRANSPARENT, "monitor": 1,
            },
            # 主屏正常前台窗口
            20: {"cls": "Chrome_WidgetWin_1", "pid": 2002, "rect": (320, 260, 1120, 860), "monitor": 1},
            # 副屏 150% DPI 窗口：物理 (-1500, 360, -300, 960) -> 逻辑 (-1640, 240, 800, 400)
            30: {"cls": "Code", "pid": 2003, "rect": (-1500, 360, -300, 960), "monitor": 2},
        }
        u32, dwm = _make_fake_win32(windows, monitors, zorder=[10, 11, 20, 30], foreground=20)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True), \
                patch.object(native, "dwmapi", dwm, create=True):
            # 主屏前台窗口命中（忽略自身进程与透明穿透覆盖层）
            hit = ws.find_sit_target_at(QPoint(600, 264), QPoint(480, 100), 240, [left, right], own_pid=own_pid)
            self.assertIsNotNone(hit)
            self.assertEqual(hit.hwnd, 20)
            self.assertEqual(hit.rect, QRect(320, 260, 800, 600))
            self.assertEqual(hit.screen_name, r"\\.\DISPLAY1")

            # 副屏混合 DPI 窗口通过 Z-order 准确命中并换算逻辑坐标
            hit_left = ws.find_sit_target_at(QPoint(-1240, 242), QPoint(-1360, 80), 240, [left, right], own_pid=own_pid)
            self.assertIsNotNone(hit_left)
            self.assertEqual(hit_left.hwnd, 30)
            self.assertEqual(hit_left.rect, QRect(-1640, 240, 800, 400))
            self.assertEqual(hit_left.screen_name, r"\\.\DISPLAY2")

        # 加入不透明遮挡窗 15 压在 20 上方 -> 判定遮挡返回 None
        windows[15] = {"cls": "OpaquePopup", "pid": 3001, "rect": (450, 220, 750, 420), "monitor": 1}
        u32_occ, dwm_occ = _make_fake_win32(windows, monitors, zorder=[10, 15, 20, 30], foreground=20)
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32_occ, create=True), \
                patch.object(native, "dwmapi", dwm_occ, create=True):
            self.assertTrue(
                ws.is_sit_spot_occluded(20, QRect(560, 260, 80, 24), [left, right], own_pid=own_pid)
            )
            self.assertIsNone(
                ws.find_sit_target_at(QPoint(600, 264), QPoint(480, 100), 240, [left, right], own_pid=own_pid)
            )

    def test_window_sit_watcher_registers_filters_and_unhooks_cleanly(self):
        u32, _ = _make_fake_win32({}, {})
        events = []
        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "user32", u32, create=True):
            watcher = ws.WindowSitWatcher(lambda ev, h: events.append((ev, h)), target_hwnd=555)
            self.assertTrue(watcher.start())
            self.assertTrue(watcher.active)
            registered = {low for low, _ in u32.hook_calls}
            self.assertEqual(registered, {
                ws.EVENT_SYSTEM_FOREGROUND,
                ws.EVENT_SYSTEM_MOVESIZEEND,
                ws.EVENT_SYSTEM_MINIMIZESTART,
                ws.EVENT_OBJECT_DESTROY,
                ws.EVENT_OBJECT_LOCATIONCHANGE,
            })
            # 过滤子控件噪声与无关窗口的高频 LOCATIONCHANGE
            self.assertFalse(watcher._should_dispatch(ws.EVENT_OBJECT_LOCATIONCHANGE, 555, 1, 0))
            self.assertFalse(watcher._should_dispatch(ws.EVENT_OBJECT_LOCATIONCHANGE, 999, 0, 0))
            self.assertTrue(watcher._should_dispatch(ws.EVENT_OBJECT_LOCATIONCHANGE, 555, 0, 0))
            self.assertTrue(watcher._should_dispatch(ws.EVENT_SYSTEM_FOREGROUND, 999, 0, 0))
            self.assertTrue(watcher._should_dispatch(ws.EVENT_OBJECT_DESTROY, 555, 0, 0))

            # 幂等 stop 清理全部 hook
            watcher.stop()
            self.assertFalse(watcher.active)
            self.assertEqual(len(u32.unhook_calls), len(u32.hook_calls))
            watcher.stop()
            self.assertEqual(len(u32.unhook_calls), len(u32.hook_calls))

    def test_native_raise_above_window_noactivate_and_yields_to_popup_menu(self):
        monitors = {1: ((0, 0, 1920, 1080), r"\\.\DISPLAY1")}
        windows = {
            500: {"cls": "Chrome_WidgetWin_1", "pid": 2001, "rect": (200, 200, 1000, 800)},
            100: {"cls": "Qt6QWindowToolSaveBits", "pid": 9999, "rect": (400, 40, 640, 294)},
            101: {"cls": "Qt6QWindowToolSaveBits", "pid": 9999, "rect": (420, 10, 620, 80)},
        }
        # 宿主 500 跑到桌宠 100 上方 -> is_window_below_target 为 True，并使用 SWP_NOACTIVATE 置顶
        u32, _ = _make_fake_win32(windows, monitors, zorder=[500, 100, 101])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", u32, create=True):
            self.assertTrue(native.is_window_below_target(100, 500))
            self.assertTrue(native.raise_above_window(100, 500, overlay_handles=(101,)))
            self.assertTrue(u32.set_pos_calls)
            for _hwnd, _after, flags in u32.set_pos_calls:
                self.assertTrue(flags & native._SWP_NOACTIVATE)
                self.assertTrue(flags & native._SWP_NOMOVE)
                self.assertTrue(flags & native._SWP_NOSIZE)

        # 上方存在活跃右键菜单 (#32768) -> 不抢占层级，避免遮挡系统菜单
        windows[600] = {"cls": "#32768", "pid": 500, "rect": (400, 100, 560, 260)}
        u32_menu, _ = _make_fake_win32(windows, monitors, zorder=[600, 500, 100])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", u32_menu, create=True):
            self.assertFalse(native.is_window_below_target(100, 500))
            self.assertFalse(native.raise_above_window(100, 500, force=True))
            self.assertEqual(u32_menu.set_pos_calls, [])


class WindowSittingIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.enterContext(patch.object(main.native, "idle_seconds", return_value=0))
        self.clock = self.enterContext(patch.object(main.time, "monotonic", return_value=3000.0))
        temp = self.enterContext(tempfile.TemporaryDirectory())
        args = SimpleNamespace(data_dir=Path(temp), offline=True, smoke_test=True, show_panel=False)
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 26, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.c.engine.set_settings(proactive=False)
        self.c.pet.next_pose = self.c.pet.next_move = float("inf")
        self.c.idle_schedule = main.IdleGestureSchedule(3000.0, random.Random(1))
        self.c.idle_schedule._next_check = float("inf")
        self.c.fufu_schedule._next_check = float("inf")
        self.primary = self.app.primaryScreen()
        self.screen_geo = self.primary.geometry()
        self.screen_name = self.primary.name()
        self.addCleanup(self.dispose)

    def dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for w in (c.pet.bubble, c.pet, c.panel, c.menu):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def step_frames(self, seconds: float, dt: float = 0.05):
        steps = max(1, int(round(seconds / dt)))
        for _ in range(steps):
            self.clock.return_value += dt
            self.c.pet.animate()

    def test_drag_dock_follow_move_resize_keep_zorder_and_saved_position(self):
        pet = self.c.pet
        pet.show()
        self.app.processEvents()
        home = QPoint(self.screen_geo.left() + 100, self.screen_geo.bottom() - pet.height() + 1)
        pet.move(home)
        pet.last_standing_pos = QPoint(home)

        host_hwnd = 7777
        host_rect = QRect(self.screen_geo.left() + 160, self.screen_geo.top() + 250, 520, 320)
        target = ws.WindowSitTarget(host_hwnd, QRect(host_rect), self.screen_name)
        pet.move(host_rect.left() + 120, host_rect.top() - 150)

        with patch.object(screen_edge, "taskbar_rect", return_value=QRect()), \
                patch.object(ws, "find_sit_target_at", return_value=target), \
                patch.object(ws, "query_window_sit_rect", side_effect=lambda h, s: (QRect(host_rect), self.screen_name)), \
                patch.object(ws, "is_sit_spot_occluded", return_value=False), \
                patch.object(native, "raise_above_window", return_value=True) as mock_raise:
            docked = pet.dock_at_release(QPoint(host_rect.left() + 240, host_rect.top() + 2), self.clock.return_value)
            self.assertTrue(docked)
            self.assertIsNotNone(pet.edge)
            self.assertEqual(pet.edge.kind, "sit")
            self.assertEqual(pet.edge.target_hwnd, host_hwnd)
            self.assertFalse(pet.edge.auto)
            self.assertIsNone(pet.edge.stay_seconds)
            self.assertEqual(pet.edge.window_rect, host_rect)
            mock_raise.assert_called()

            # saved_position 绝不持久化临时窗口坐标，始终返回站立落位
            self.assertEqual(pet.saved_position(), [home.x(), home.y()])

            # 完成落座动画
            self.step_frames(0.60)
            expected_y = round(host_rect.top() - 5 - pet.width() * screen_edge.SEAT_Y / 512)
            self.assertEqual(pet.pos().y(), expected_y)
            settled_x = pet.pos().x()

            # 1. 宿主窗口移动 -> 桌宠同步跟随移动
            host_rect.translate(75, 40)
            self.step_frames(0.15)
            self.assertEqual(pet.pos(), QPoint(settled_x + 75, expected_y + 40))

            # 2. 宿主窗口缩窄 -> 横坐标自动夹紧并回写 window_offset_x
            host_rect.setWidth(max(180, round(pet.width() * 0.85)))
            self.step_frames(0.15)
            self.assertEqual(pet.pos().y(), expected_y + 40)
            self.assertTrue(host_rect.left() + 16 <= pet.pos().x() + pet.width() // 2 <= host_rect.right() - 16)
            self.assertEqual(pet.edge.window_offset_x, pet.pos().x() - host_rect.left())

            # 3. 置顶定期维护（不抢焦点接口被周期触发）
            before_calls = mock_raise.call_count
            self.step_frames(0.35)
            self.assertGreater(mock_raise.call_count, before_calls)

            # 4. leave_edge 清理窗口状态并回到安全站立位
            pet.leave_edge(restore_standing=True)
            self.assertIsNone(pet.edge)
            self.assertEqual(pet.pos(), home)

    def test_keep_on_screen_updates_window_sit_and_saved_position_fallback(self):
        pet = self.c.pet
        pet.show()
        self.app.processEvents()
        home = QPoint(self.screen_geo.left() + 120, self.screen_geo.bottom() - pet.height() + 1)
        pet.move(home)
        pet.last_standing_pos = QPoint(home)

        host_hwnd = 7890
        host_rect = QRect(self.screen_geo.left() + 180, self.screen_geo.top() + 260, 520, 320)
        alive = {"v": True}
        with patch.object(screen_edge, "taskbar_rect", return_value=QRect()), \
                patch.object(ws, "find_sit_target_at", return_value=ws.WindowSitTarget(host_hwnd, host_rect, self.screen_name)), \
                patch.object(ws, "query_window_sit_rect", side_effect=lambda h, s: (QRect(host_rect), self.screen_name) if alive["v"] else None), \
                patch.object(ws, "is_sit_spot_occluded", return_value=False):
            pet.move(host_rect.left() + 100, host_rect.top() - 140)
            self.assertTrue(pet.dock_at_release(QPoint(host_rect.left() + 220, host_rect.top()), self.clock.return_value))
            self.assertIsNotNone(pet.edge)

            # 即使 last_standing_pos 为空，saved_position 仍使用 return_pos 而不写悬空窗口坐标
            pet.last_standing_pos = None
            self.assertEqual(pet.saved_position(), [home.x(), home.y()])

            # 窗口有效时 keep_on_screen 更新坐姿对齐（如尺寸变化或屏幕事件）
            host_rect.translate(30, 20)
            pet.keep_on_screen()
            self.assertIsNotNone(pet.edge)
            expected_y = round(host_rect.top() - 5 - pet.width() * screen_edge.SEAT_Y / 512)
            self.assertEqual(pet.pos().y(), expected_y)

            # 窗口关闭后 keep_on_screen 优雅释放回桌面安全站立位并清理 watcher
            alive["v"] = False
            pet.keep_on_screen()
            self.assertIsNone(pet.edge)
            self.assertIsNone(pet.edge_state._window_watcher)
            self.assertEqual(pet.pos(), home)

    def test_graceful_parabolic_jump_to_taskbar_and_fallback_to_standing(self):
        pet = self.c.pet
        pet.show()
        self.app.processEvents()
        home = QPoint(self.screen_geo.left() + 90, self.screen_geo.bottom() - pet.height() + 1)
        pet.move(home)
        pet.last_standing_pos = QPoint(home)

        host_hwnd = 8801
        host_rect = QRect(self.screen_geo.left() + 180, self.screen_geo.top() + 240, 500, 320)
        bar = QRect(self.screen_geo.x(), self.screen_geo.bottom() - 39, self.screen_geo.width(), 40)

        # 场景 A：同屏底部任务栏可见 + 窗口关闭/最小化 -> 抛物线优雅跳到任务栏坐姿
        state = {"alive": True, "occluded": False}
        with patch.object(screen_edge, "taskbar_rect", return_value=bar), \
                patch.object(ws, "find_sit_target_at", return_value=ws.WindowSitTarget(host_hwnd, host_rect, self.screen_name)), \
                patch.object(ws, "query_window_sit_rect", side_effect=lambda h, s: (QRect(host_rect), self.screen_name) if state["alive"] else None), \
                patch.object(ws, "is_sit_spot_occluded", side_effect=lambda *a, **kw: state["occluded"]):
            pet.move(host_rect.left() + 80, host_rect.top() - 140)
            self.assertTrue(pet.dock_at_release(QPoint(host_rect.left() + 200, host_rect.top()), self.clock.return_value))
            self.step_frames(0.55)

            # 窗口关闭/最小化（query 返回 None）
            state["alive"] = False
            self.step_frames(0.10)
            self.assertIsNone(pet.edge)
            self.assertIsInstance(pet.edge_glide, ParabolicEdgeGlide)
            self.assertIsInstance(pet.edge_glide, EdgeGlide)
            self.assertGreater(pet.edge_glide.arc_height, 0.0)
            # 验证抛物线中点确实向上微抬（y 小于线性插值）
            mid_t = pet.edge_glide.since + pet.edge_glide.duration * 0.5
            linear_y = round((pet.edge_glide.origin.y() + pet.edge_glide.target.y()) * 0.5)
            self.assertLess(pet.edge_glide.at(mid_t).y(), linear_y - 10)

            # 滑行完成后稳稳坐在底部任务栏（target_hwnd == 0, auto == False）
            self.step_frames(1.2)
            self.assertIsNone(pet.edge_glide)
            self.assertIsNotNone(pet.edge)
            self.assertEqual(pet.edge.kind, "sit")
            self.assertEqual(pet.edge.target_hwnd, 0)
            self.assertFalse(pet.edge.auto)
            pet.leave_edge()

        # 场景 B：无任务栏时，依次验证被遮挡 / 顶边出屏 / 设置关闭 均抛物线落回桌面站立位 home
        for reason in ("occluded", "offscreen_top", "setting_disabled"):
            with self.subTest(reason=reason):
                self.c.store.settings["window_sitting"] = True
                pet.move(home)
                pet.last_standing_pos = QPoint(home)
                cur_rect = QRect(host_rect)
                occ_flag = {"v": False}
                with patch.object(screen_edge, "taskbar_rect", return_value=QRect()), \
                        patch.object(ws, "find_sit_target_at", return_value=ws.WindowSitTarget(host_hwnd, cur_rect, self.screen_name)), \
                        patch.object(ws, "query_window_sit_rect", side_effect=lambda h, s: (QRect(cur_rect), self.screen_name)), \
                        patch.object(ws, "is_sit_spot_occluded", side_effect=lambda *a, **kw: occ_flag["v"]):
                    pet.move(cur_rect.left() + 80, cur_rect.top() - 140)
                    self.assertTrue(pet.dock_at_release(QPoint(cur_rect.left() + 200, cur_rect.top()), self.clock.return_value))
                    self.step_frames(0.55)
                    self.assertIsNotNone(pet.edge)

                    if reason == "occluded":
                        occ_flag["v"] = True
                    elif reason == "offscreen_top":
                        cur_rect.moveTop(self.screen_geo.top() + 5)
                    elif reason == "setting_disabled":
                        self.c.store.settings["window_sitting"] = False

                    self.step_frames(0.25)
                    self.assertIsNone(pet.edge)
                    self.assertIsInstance(pet.edge_glide, ParabolicEdgeGlide)
                    self.assertEqual(pet.edge_glide.mode, "return")

                    self.step_frames(1.2)
                    self.assertIsNone(pet.edge_glide)
                    self.assertIsNone(pet.edge)
                    self.assertEqual(pet.pos(), home)

    def test_disabled_setting_never_docks_and_idle_autonomy_never_jumps_on_windows(self):
        c, pet = self.c, self.c.pet
        pet.show()
        self.app.processEvents()
        host_rect = QRect(self.screen_geo.left() + 180, self.screen_geo.top() + 240, 500, 320)
        target = ws.WindowSitTarget(9901, host_rect, self.screen_name)

        # 1. window_sitting=False 时拖拽绝不吸附
        c.store.settings["window_sitting"] = False
        with patch.object(screen_edge, "taskbar_rect", return_value=QRect()), \
                patch.object(ws, "find_sit_target_at", return_value=target) as mock_find:
            pet.move(host_rect.left() + 80, host_rect.top() - 140)
            self.assertFalse(pet.dock_at_release(QPoint(host_rect.left() + 200, host_rect.top()), self.clock.return_value))
            self.assertIsNone(pet.edge)
            mock_find.assert_not_called()

        # 2. 开启 window_sitting=True 且开启 roam，闲时自主调度绝不自动跳上窗口
        c.store.settings["window_sitting"] = True
        c.store.settings["roam"] = True
        rng = Mock()
        rng.random.return_value = 0.01
        rng.uniform.return_value = 4.0
        rng.randint.return_value = 0
        rng.choices.side_effect = lambda pool, weights, k=1: [pool[0]]
        c.edge_schedule = EdgeAutonomySchedule(self.clock.return_value, rng)
        self.clock.return_value += EdgeAutonomySchedule.FIRST_AFTER + 5.0
        with patch.object(screen_edge, "taskbar_rect", return_value=QRect()), \
                patch.object(ws, "find_sit_target_at", return_value=target) as mock_find:
            c.poll_edge_autonomy(self.clock.return_value)
            mock_find.assert_not_called()
            if pet.edge is not None:
                self.assertEqual(pet.edge.target_hwnd, 0)
            if pet.edge_glide is not None:
                self.step_frames(1.5)
                if pet.edge is not None:
                    self.assertEqual(pet.edge.target_hwnd, 0)


if __name__ == "__main__":
    unittest.main()

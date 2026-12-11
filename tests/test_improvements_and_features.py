"""覆盖核心改进项与四大新功能（工作穿透、番茄钟补全、聊天轻指令卡片、每日花笺）的单元测试。"""
import asyncio
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from ambient_sound import ensure_ambient_wav, resolve_ambient_kind
from bridge import Bridge
from chat_actions import detect_sing_intent, extract_action_proposal, validate_action_proposal
from chat_history import ChatHistory
from daily_lot import DailyLotStore, format_journal_entry, pick_lot
from daily_lot_ui import DailyLotDialog
from desktop_memory import DesktopMemory
from desktop_state import DesktopState, summary_text
from hotkeys import HotkeyFilter, parse_hotkey
import main
import native
from test_bridge import MockBackend
from test_desktop_memory import AVAILABLE as MEMORY_AVAILABLE, BOT


class HotkeyTests(unittest.TestCase):
    def test_parse_hotkey_valid_and_invalid(self):
        mods, vk, canonical = parse_hotkey("ctrl + alt + m")
        self.assertEqual((vk, canonical), (ord("M"), "Ctrl+Alt+M"))
        self.assertTrue(mods > 0)
        self.assertIsNone(parse_hotkey("   "))
        _, f8_vk, f8_label = parse_hotkey("f8")
        self.assertEqual((f8_vk, f8_label), (0x77, "F8"))
        for bad in ("M", "Ctrl+Alt", "Ctrl+UnknownKey", "Ctrl+A+B"):
            with self.assertRaises(ValueError):
                parse_hotkey(bad)

    def test_duplicate_hotkey_reports_conflict(self):
        with patch.object(native, "IS_WINDOWS", False):
            hk = HotkeyFilter()
            statuses = hk.reconfigure({
                "chat": ("Ctrl+Alt+M", lambda: None),
                "work": ("alt+ctrl+m", lambda: None),
            })
            self.assertTrue(statuses["chat"][0])
            self.assertFalse(statuses["work"][0])
            self.assertIn("重复", statuses["work"][1])


class MultiMonitorFullscreenTests(unittest.TestCase):
    def test_same_monitor_only_ignores_fullscreen_on_other_display(self):
        fake_user32 = SimpleNamespace(
            GetForegroundWindow=lambda: 1001,
            GetClassNameW=lambda hwnd, buf, n: setattr(buf, "value", "Chrome_WidgetWin_1"),
            MonitorFromWindow=lambda hwnd, flags: 200 if getattr(hwnd, "value", hwnd) == 1001 else 100,
            GetWindowRect=lambda hwnd, rect_ptr: True,
            GetMonitorInfoW=lambda mon, info_ptr: True,
        )
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", fake_user32, create=True):
            # 前台全屏在显示器 200，桌宠在显示器 100：开启同屏模式时不应隐藏
            self.assertFalse(native.fullscreen_foreground((), pet_handle=9999, same_monitor_only=True))
            # 关闭同屏限制时应判为全屏
            self.assertTrue(native.fullscreen_foreground((), pet_handle=9999, same_monitor_only=False))

    def test_taskbar_zorder_detection_and_raise_respects_overlap_and_menus(self):
        # 模拟 Z-order 链：越靠前越在屏幕上层
        rects = {
            10: (800, 820, 1040, 1074),   # 坐任务栏的桌宠（与任务栏重叠）
            11: (800, 400, 1040, 654),    # 屏幕中部的桌宠（与任务栏不重叠）
            20: (0, 1032, 1920, 1080),    # 同屏主任务栏 Shell_TrayWnd
            21: (1920, 1032, 3840, 1080), # 副屏任务栏 Shell_SecondaryTrayWnd
            30: (900, 900, 1100, 1040),   # 经典右键菜单 #32768
        }
        classes = {20: "Shell_TrayWnd", 21: "Shell_SecondaryTrayWnd", 30: "#32768"}
        monitors = {10: 1, 11: 1, 20: 1, 21: 2, 30: 1}

        def make_user32(order):
            calls = []

            def hwnd_int(h):
                return h if isinstance(h, int) else (h.value or 0)

            def get_window(h, cmd):
                raw = hwnd_int(h)
                if cmd != native._GW_HWNDPREV or raw not in order:
                    return 0
                idx = order.index(raw)
                return order[idx - 1] if idx > 0 else 0

            def get_rect(h, rect_ptr):
                raw = hwnd_int(h)
                if raw not in rects:
                    return False
                l, t, r, b = rects[raw]
                rect = rect_ptr._obj
                rect.left, rect.top, rect.right, rect.bottom = l, t, r, b
                return True

            def set_window_pos(h, insert_after, x, y, cx, cy, flags):
                calls.append((hwnd_int(h), hwnd_int(insert_after), flags))
                return True

            api = SimpleNamespace(
                GetWindow=get_window,
                IsWindowVisible=lambda h: True,
                GetClassNameW=lambda h, buf, n: setattr(buf, "value", classes.get(hwnd_int(h), "")),
                MonitorFromWindow=lambda h, flags: monitors.get(hwnd_int(h), 0),
                GetWindowRect=get_rect,
                SetWindowPos=set_window_pos,
            )
            return api, calls

        # 1. 任务栏跑到了坐任务栏桌宠上方：应触发不抢焦点置顶，并按顺序保活浮层
        api, calls = make_user32([20, 10])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api, create=True):
            self.assertTrue(native.is_window_below_taskbar(10, require_overlap=True))
            self.assertTrue(native.raise_above_taskbar(10, overlay_handles=(99,)))
            raised_hwnds = [row[0] for row in calls]
            self.assertEqual(raised_hwnds, [10, 10, 99, 99])
            for _, _, flags in calls:
                self.assertTrue(flags & native._SWP_NOACTIVATE)

        # 2. 桌宠已经在任务栏上方：只读返回 False，零 SetWindowPos 调用（无闪烁）
        api, calls = make_user32([10, 20])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api, create=True):
            self.assertFalse(native.is_window_below_taskbar(10, require_overlap=False))
            self.assertFalse(native.raise_above_taskbar(10, require_overlap=False))
            self.assertEqual(calls, [])

        # 3. 任务栏最上方打开着系统右键菜单 #32768：绝不把桌宠插到菜单前面
        api, calls = make_user32([30, 20, 10])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api, create=True):
            self.assertFalse(native.is_window_below_taskbar(10, require_overlap=False))
            self.assertFalse(native.raise_above_taskbar(10, require_overlap=False))
            self.assertEqual(calls, [])

        # 4. 异屏任务栏在上方、或屏幕中部桌宠未与任务栏重叠：require_overlap=True 时不重排
        api_other, calls_other = make_user32([21, 10])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api_other, create=True):
            self.assertFalse(native.raise_above_taskbar(10, require_overlap=False))
            self.assertEqual(calls_other, [])
        api_mid, calls_mid = make_user32([20, 11])
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", api_mid, create=True):
            self.assertFalse(native.raise_above_taskbar(11, require_overlap=True))
            self.assertEqual(calls_mid, [])
            self.assertTrue(native.raise_above_taskbar(11, require_overlap=False))


class ChatActionsTests(unittest.TestCase):
    def test_extract_and_validate_whitelist(self):
        raw = '好的，我已经帮你准备好啦♪\n<miku_action>{"type":"agenda_add","when":"2026-11-21 20:00","text":"团队周会"}</miku_action>'
        cleaned, proposal = extract_action_proposal(raw)
        self.assertNotIn("miku_action", cleaned)
        self.assertEqual(proposal, {"type": "agenda_add", "when": "2026-11-21 20:00", "text": "团队周会"})

        # 非白名单命令与非法参数全部拒绝，但仍清洗标记不泄露正文。
        bad_raw = '不行哦\n<miku_action>{"type":"shell","cmd":"calc"}</miku_action>'
        cleaned_bad, prop_bad = extract_action_proposal(bad_raw)
        self.assertEqual(cleaned_bad.strip(), "不行哦")
        self.assertIsNone(prop_bad)

        self.assertIsNone(validate_action_proposal({"type": "focus_start", "minutes": 999}))
        self.assertIsNone(validate_action_proposal({"type": "focus_start", "minutes": True}))
        self.assertEqual(
            validate_action_proposal({"type": "focus_start", "minutes": 30, "label": "  写论文  "}),
            {"type": "focus_start", "minutes": 30, "label": "写论文"},
        )

    def test_bridge_emits_action_proposal_for_chat_only_never_proactive(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = MockBackend()
            backend.reply = '明晚八点我来提醒你♪\n<miku_action>{"type":"agenda_add","when":"2026-11-21 20:00","text":"开组会"}</miku_action>'
            bridge = Bridge(BOT, Path(tmp), backend=backend, local_now=lambda: datetime(2026, 11, 20, 15, 0))
            res_chat = asyncio.run(bridge.handle({"id": 1, "kind": "chat", "text": "明晚八点提醒我开组会"}))
            self.assertTrue(res_chat["ok"])
            self.assertNotIn("miku_action", res_chat["text"])
            self.assertEqual(res_chat["action_proposal"]["type"], "agenda_add")

            res_pro = asyncio.run(bridge.handle({"id": 2, "kind": "proactive", "context": {"event": "ambient"}}))
            self.assertTrue(res_pro["ok"])
            self.assertNotIn("action_proposal", res_pro)
            self.assertNotIn("miku_action", res_pro["text"])
            asyncio.run(bridge.close())

    def test_bridge_imports_without_pyside6(self):
        # 模拟 Miku_bot 独立虚拟环境（未安装 PySide6），确保 bridge 及其协议依赖零 Qt 引用。
        root = Path(__file__).resolve().parents[1]
        script = (
            "import sys\n"
            "class BlockQt:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'PySide6' or name.startswith('PySide6.'):\n"
            "            raise ModuleNotFoundError('No module named PySide6')\n"
            "sys.meta_path.insert(0, BlockQt())\n"
            "import bridge, chat_actions\n"
            "assert hasattr(bridge, 'Bridge') and hasattr(chat_actions, 'extract_action_proposal')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_bridge_worker_status_in_bot_venv(self):
        bot_python = BOT / ".venv" / "Scripts" / "python.exe"
        if not bot_python.is_file() or not (BOT / "miku_bot").is_dir():
            self.skipTest("需要本地 Miku_bot 独立虚拟环境")
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="miku-worker-") as tmp:
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
            proc = subprocess.run(
                [str(bot_python), "-u", str(root / "bridge.py"), "--worker",
                 "--bot-root", str(BOT), "--data-dir", tmp],
                input='{"id":1,"kind":"status"}\n',
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            lines = [line for line in proc.stdout.splitlines() if line.strip()]
            self.assertTrue(lines, msg=proc.stderr)
            payload = json.loads(lines[0])
            self.assertTrue(payload.get("ok"), msg=payload)
            self.assertTrue(payload.get("configured"), msg=payload)

    def test_sing_mode_intent_and_bridge_wiring(self):
        for phrase in (
            "我想听歌",
            "有点想听你唱歌呀",
            "给我唱首歌吧",
            "Miku 唱首歌给我听",
            "帮我放首歌吧",
            "切到唱歌模式",
            "来一首吧",
            "陪我听歌吧",
            "昨天听了一首歌，现在再给我唱一首吧",
        ):
            self.assertTrue(detect_sing_intent(phrase), msg=f"应识别点唱意图：{phrase}")

        for phrase in (
            "我不想听歌",
            "先别唱了，陪我聊聊天",
            "退出唱歌模式",
            "昨天听了一首歌超好听",
            "上次听你唱的那首歌叫什么来着",
            "你平时喜欢听歌吗？",
            "你会唱歌吗？",
            "明晚八点提醒我开会",
        ):
            self.assertFalse(detect_sing_intent(phrase), msg=f"不应误触发唱歌模式：{phrase}")

        with tempfile.TemporaryDirectory() as tmp:
            backend = MockBackend()
            bridge = Bridge(BOT, Path(tmp), backend=backend, local_now=lambda: datetime(2026, 11, 20, 18, 0))

            # 1. 模型显式输出 sing_mode 标签
            backend.reply = '好呀，我这就去拿麦克风♪\n<miku_action>{"type":"sing_mode"}</miku_action>'
            res_tag = asyncio.run(bridge.handle({"id": 1, "kind": "chat", "text": "今天好累，来点音乐吧"}))
            self.assertTrue(res_tag["ok"])
            self.assertNotIn("miku_action", res_tag["text"])
            self.assertEqual(res_tag.get("action_proposal"), {"type": "sing_mode"})

            # 2. 模型漏吐标签时，由中文意图兜底补全
            backend.reply = "好呀，这就给你唱一首♪"
            res_fallback = asyncio.run(bridge.handle({"id": 2, "kind": "chat", "text": "我想听你唱歌"}))
            self.assertTrue(res_fallback["ok"])
            self.assertEqual(res_fallback.get("action_proposal"), {"type": "sing_mode"})

            # 3. 已在唱歌模式时不重复触发
            res_already = asyncio.run(bridge.handle({
                "id": 3, "kind": "chat", "text": "我想听歌",
                "context": {"desktop": {"mode": "sing"}},
            }))
            self.assertTrue(res_already["ok"])
            self.assertNotIn("action_proposal", res_already)

            # 4. 主动搭话永不触发 sing_mode
            backend.reply = '要听歌吗？\n<miku_action>{"type":"sing_mode"}</miku_action>'
            res_pro = asyncio.run(bridge.handle({"id": 4, "kind": "proactive", "context": {"event": "ambient"}}))
            self.assertTrue(res_pro["ok"])
            self.assertNotIn("action_proposal", res_pro)
            asyncio.run(bridge.close())


class AmbientSoundAndDailyLotTests(unittest.TestCase):
    def test_ambient_wav_generation_and_weather_resolution(self):
        self.assertEqual(resolve_ambient_kind("auto_weather", "rain"), "rain")
        self.assertEqual(resolve_ambient_kind("auto_weather", "wind"), "wind")
        self.assertEqual(resolve_ambient_kind("auto_weather", "clear"), "study")
        self.assertEqual(resolve_ambient_kind("off", "rain"), "")
        with tempfile.TemporaryDirectory() as tmp:
            for kind in ("rain", "wind", "study"):
                path = ensure_ambient_wav(Path(tmp), kind)
                self.assertTrue(path.is_file())
                with wave.open(str(path), "rb") as wav:
                    self.assertEqual(wav.getnchannels(), 1)
                    self.assertEqual(wav.getframerate(), 16000)
                    self.assertGreater(wav.getnframes(), 400000)

    def test_daily_lot_persists_once_per_day_and_formats_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DailyLotStore(Path(tmp))
            day1 = datetime(2026, 11, 20, 15, 0)
            day2 = datetime(2026, 11, 21, 9, 0)
            self.assertIsNone(store.today_record(day1))
            rec1, created1 = store.draw_today(day1, weather="clear")
            self.assertTrue(created1)
            rec1_again, created_again = store.draw_today(day1, weather="rain")
            self.assertFalse(created_again)
            self.assertEqual(rec1["lot"].id, rec1_again["lot"].id)
            rec2, created2 = store.draw_today(day2, weather="rain")
            self.assertTrue(created2)
            self.assertEqual(rec2["day"], "2026-11-21")
            text = format_journal_entry(rec1)
            self.assertIn(rec1["lot"].flower, text)
            self.assertTrue(store.mark_saved_to_journal(day1))
            self.assertTrue(store.today_record(day1)["saved_to_journal"])

            # 确认冬季选签可正常执行
            winter_lot = pick_lot(datetime(2026, 12, 22, 10, 0), weather="snow")
            self.assertTrue(winter_lot.flower)


class ArchiveIndexTests(unittest.TestCase):
    def test_index_is_built_for_legacy_db_and_accelerates_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "conversation_archive.sqlite3"
            # 构造一个没有 messages_index 的老版归档库
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("CREATE TABLE messages (seq INTEGER PRIMARY KEY, record TEXT NOT NULL)")
                rows = [
                    {"role": "user", "text": "在溧水区喝一杯热拿铁", "time": "2026-11-18T10:00:00"},
                    {"role": "assistant", "text": "暖手又暖心♪", "time": "2026-11-19T14:00:00"},
                    {"role": "user", "text": "明天再去溧水区散步", "time": "2026-11-20T09:00:00"},
                ]
                for row in rows:
                    db.execute("INSERT INTO messages(record) VALUES (?)", (json.dumps(row),))

            history = ChatHistory(root)
            with closing(sqlite3.connect(db_path)) as db:
                cnt = db.execute("SELECT COUNT(*) FROM messages_index").fetchone()[0]
                self.assertEqual(cnt, 3)

            hits = history.search_messages("溧水区", start_date="2026-11-19", end_date="2026-11-20")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0][0], 3)


class DesktopIntegrationFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-feat-", dir=Path(__file__).parent)
        self.native_patch = patch.object(main.native, "IS_WINDOWS", False)
        self.native_patch.start()
        args = SimpleNamespace(data_dir=Path(self.temp.name), offline=True, smoke_test=True, show_panel=False)
        self.controller = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 15, 0))
        self.controller.tick_timer.stop()
        self.controller.pet.timer.stop()

    def tearDown(self):
        c = self.controller
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.native_patch.stop()
        self.temp.cleanup()

    def test_ordinary_chat_failure_enables_retry_without_duplicate_records(self):
        c = self.controller
        c.panel.show()
        c.panel.input.setText("今天风好舒服")
        c.panel.send()
        self.assertEqual(c.panel.input.text(), "")
        self.assertEqual(len(c.store.records), 1)
        req_id = c.bridge.sequence
        c.bridge.complete({"id": req_id, "kind": "chat", "ok": False, "error": "网络超时"})
        self.assertTrue(c.panel.retry_quote_button.isVisible())
        c.panel.retry_quote_button.click()
        # 重试复用已保存的用户消息，不重复落盘
        self.assertEqual(len(c.store.records), 1)
        self.assertTrue(c.bridge.busy)

    def test_work_mode_fades_when_cursor_near_and_restores_on_exit(self):
        c = self.controller
        pet = c.pet
        pet.show()
        self.app.processEvents()
        c.toggle_work_mode()
        self.assertTrue(pet.work_mode)
        self.assertTrue(c.work_action.isChecked())
        center = pet.frameGeometry().center()
        with patch.object(main.QCursor, "pos", return_value=center):
            for _ in range(25):
                pet._update_work_fade(0.05)
        self.assertLess(pet.windowOpacity(), 0.35)
        far = QPoint(center.x() + 900, center.y() + 900)
        with patch.object(main.QCursor, "pos", return_value=far):
            for _ in range(25):
                pet._update_work_fade(0.05)
        self.assertGreater(pet.windowOpacity(), 0.95)
        c.toggle_work_mode()
        self.assertFalse(pet.work_mode)
        self.assertEqual(pet.windowOpacity(), 1.0)

    def test_focus_persistence_mini_bar_and_chat_action_confirmation(self):
        c = self.controller
        # 通过聊天轻指令确认开启番茄钟
        shown = c.panel.show_action_proposal({"type": "focus_start", "minutes": 35, "label": "读论文"})
        self.assertTrue(shown)
        self.assertEqual(c.active_mode, "normal")  # 未确认前绝不自动执行
        c.panel.action_card.confirm_button.click()
        self.assertEqual(c.active_mode, "focus")
        self.assertEqual(c.pomodoro.focus_minutes, 35)
        self.assertEqual(c.pomodoro.task_label, "读论文")
        self.assertEqual(main.Store(c.store.root).settings["focus_minutes"], 35)
        self.assertTrue(c.focus_mini_bar.isVisible())
        self.assertIn("读论文", c.focus_mini_bar.task_label.text())

        # 通过聊天轻指令确认添加日程
        c.pomodoro.stop()
        c.panel.show_action_proposal({"type": "agenda_add", "when": "2026-11-21 20:30", "text": "交周报"})
        self.assertEqual(len(c.agenda_windows.agenda.events), 0)
        c.panel.action_card.confirm_button.click()
        self.assertEqual(len(c.agenda_windows.agenda.events), 1)
        self.assertEqual(c.agenda_windows.agenda.events[0].text, "交周报")

    def test_daily_lot_dialog_and_desktop_state_integration(self):
        c = self.controller
        c.open_daily_lot()
        dlg = c.daily_lot_dialog
        self.assertIsInstance(dlg, DailyLotDialog)
        self.assertTrue(dlg.isVisible())
        dlg.finish_draw()
        self.assertIsNotNone(dlg.current_record)
        snap = c.desktop_snapshot()
        self.assertIn("today_lot", snap)
        self.assertIn(dlg.current_record["lot"].flower, summary_text({"desktop": snap}))

    def test_swing_shutdown_saves_standing_position_instead_of_top_edge(self):
        c = self.controller
        pet = c.pet
        home = QPoint(pet.pos())
        pet.last_standing_pos = QPoint(home)
        pet.edge = main.screen_edge.EdgeDock("swing", pet.screen().name(), home, QPoint(home.x(), 0), time.monotonic())
        pet.move(home.x(), 0)
        saved = pet.saved_position()
        self.assertEqual(saved, [home.x(), home.y()])

    @unittest.skipUnless(MEMORY_AVAILABLE, "需要本地 Miku_bot MemoryIndex")
    def test_focus_completion_records_into_journal_memory(self):
        c = self.controller
        c.store.settings["bot_root"] = str(BOT)
        c.record_focus_completion(25, "系统复习")
        c.journal_tracker.stop()
        mem = DesktopMemory(c.store.root, BOT)
        rounds, mins = mem.focus_stats()
        self.assertEqual((rounds, mins), (1, 25))
        snap = c.desktop_snapshot()
        self.assertIn("25 分钟", summary_text({"desktop": snap}))

    def test_chat_sing_mode_auto_triggers_without_confirmation_card(self):
        c = self.controller
        with patch.object(c, "set_mode") as mock_set_mode:
            c.reply({
                "kind": "chat",
                "id": 91,
                "ok": True,
                "text": "好呀，我这就给你唱一首♪",
                "parts": [{"type": "text", "text": "好呀，我这就给你唱一首♪"}],
                "action_proposal": {"type": "sing_mode"},
            })
            self.assertFalse(c.panel.action_card.isVisible())
            mock_set_mode.assert_called_once_with("sing")

        # 若已在唱歌模式，不再重复切换
        c.store.settings["active_mode"] = "sing"
        with patch.object(c, "set_mode") as mock_set_mode:
            c.reply({
                "kind": "chat",
                "id": 92,
                "ok": True,
                "text": "正在唱给你听呢♪",
                "parts": [{"type": "text", "text": "正在唱给你听呢♪"}],
                "action_proposal": {"type": "sing_mode"},
            })
            mock_set_mode.assert_not_called()

    def test_sit_on_taskbar_rechecks_zorder_and_preserves_bubble_overlay(self):
        c = self.controller
        pet = c.pet
        pet.show()
        pet.bubble.say("坐任务栏看风景♪")
        self.app.processEvents()
        pet.edge = main.screen_edge.EdgeDock("sit", pet.screen().name(), pet.pos(), pet.pos(), time.monotonic())

        with patch.object(main.native, "raise_above_taskbar", return_value=True) as mock_raise:
            self.assertTrue(c.ensure_pet_above_taskbar())
            mock_raise.assert_called_once()
            args, kwargs = mock_raise.call_args
            self.assertEqual(args[0], int(pet.winId()))
            self.assertIn(int(pet.bubble.winId()), args[1])
            self.assertFalse(kwargs["require_overlap"])

        # 退出坐任务栏后，默认要求有重叠才重排
        pet.edge = None
        with patch.object(main.native, "raise_above_taskbar", return_value=False) as mock_raise:
            c.ensure_pet_above_taskbar()
            self.assertTrue(mock_raise.call_args.kwargs["require_overlap"])

        # 全屏屏蔽时不强行置顶
        with patch.object(c, "_is_fullscreen_blocked", return_value=True), \
                patch.object(main.native, "raise_above_taskbar") as mock_raise:
            self.assertFalse(c.ensure_pet_above_taskbar())
            mock_raise.assert_not_called()


if __name__ == "__main__":
    unittest.main()

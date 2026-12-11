"""MikuDesktop v3.0 Wave 3B 单元测试：专注待办闭环（FocusTodoStore / FocusTodoSection / FocusDialog / SceneModeManager）与记忆手账青竹色调月度专注热力图。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer
    from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
    from PySide6.QtWidgets import QApplication, QToolTip

    from desktop_memory import DesktopMemory
    from focus_heatmap import (
        DayFocusCell,
        FocusHeatmapWidget,
        HEATMAP_LEVEL_COLORS,
        focus_level_for_minutes,
        query_month_focus_heatmap,
    )
    from focus_timer import FocusDialog, Pomodoro
    from focus_todo import (
        FocusTodoSection,
        FocusTodoStore,
        MAX_DAILY_TODOS,
        MAX_TODO_LEN,
        TodoItem,
    )
    import main
    from memory_journal import JournalPage, JournalTracker
    from qq_music_monitor import QQMusicMonitor
    from scene_mode_manager import SceneModeManager


def _make_wheel_event(widget, delta_y: int = -120) -> QWheelEvent:
    center = QPointF(max(1, widget.width() // 2), max(1, widget.height() // 2))
    gpos = QPointF(widget.mapToGlobal(center.toPoint()))
    return QWheelEvent(
        center,
        gpos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )


class FocusTodoStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w3b-store-", dir=Path(__file__).parent)
        )
        self.root = Path(self.temp)
        self.store = FocusTodoStore(self.root)

    def test_crud_trim_truncate_limit_and_cross_day_isolation(self):
        day1 = date(2026, 11, 20)
        day2 = date(2026, 11, 21)

        with self.assertRaises(ValueError):
            self.store.add_item(day1, "   \t\n  ")

        long_raw = "  写完   论文实验   " + "甲" * 60
        first = self.store.add_item(day1, long_raw)
        self.assertIsInstance(first, TodoItem)
        self.assertEqual(first.day, "2026-11-20")
        self.assertFalse(first.done)
        self.assertEqual(first.completed_at, "")
        self.assertEqual(len(first.text), MAX_TODO_LEN)
        self.assertTrue(first.text.startswith("写完 论文实验 "))

        for idx in range(2, MAX_DAILY_TODOS + 1):
            self.store.add_item(day1, f"任务 {idx}")
        self.assertEqual(len(self.store.list_for_day(day1)), MAX_DAILY_TODOS)

        with self.assertRaisesRegex(ValueError, "今日待办最多保留 5 项，先专注完成眼前的吧♪"):
            self.store.add_item(day1, "超出上限的第 6 项")

        # 跨日完全隔离，次日可独立新增
        next_day_item = self.store.add_item(day2, "次日待办")
        self.assertEqual(next_day_item.day, "2026-11-21")
        self.assertEqual(len(self.store.list_for_day(day2)), 1)

        # 勾选与取消勾选正确维护 completed_at
        done_item = self.store.set_done(first.id, True, now_iso="2026-11-20T15:30:00")
        self.assertIsNotNone(done_item)
        self.assertTrue(done_item.done)
        self.assertEqual(done_item.completed_at, "2026-11-20T15:30:00")

        undone_item = self.store.set_done(first.id, False)
        self.assertIsNotNone(undone_item)
        self.assertFalse(undone_item.done)
        self.assertEqual(undone_item.completed_at, "")
        self.assertIsNone(self.store.set_done(999999, True))

        # 统计计数与删除
        self.store.set_done(first.id, True, now_iso="2026-11-20T16:00:00")
        self.store.set_done(next_day_item.id, True, now_iso="2026-11-21T09:10:00")
        self.assertEqual(self.store.today_summary(day1), (1, 5))
        self.assertEqual(self.store.today_summary("2026-11-22"), (0, 0))
        self.assertEqual(
            self.store.day_counts(day1, day2),
            {"2026-11-20": (1, 5), "2026-11-21": (1, 1)},
        )

        self.assertTrue(self.store.delete_item(first.id))
        self.assertFalse(self.store.delete_item(first.id))
        self.assertEqual(self.store.today_summary(day1), (0, 4))

        # 校验 WAL 模式与共享表索引
        with closing(sqlite3.connect(self.store.path)) as conn:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            self.assertIn("journal_todos_day", indexes)


class FocusHeatmapQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w3b-hm-", dir=Path(__file__).parent)
        )
        self.root = Path(self.temp)
        self.db_path = self.root / "desktop_memory.sqlite3"

    def test_focus_level_for_minutes_boundaries(self):
        cases = (
            (-10, 0),
            (0, 0),
            (1, 1),
            (24, 1),
            (25, 2),
            (59, 2),
            (60, 3),
            (119, 3),
            (120, 4),
            (360, 4),
        )
        for mins, expected in cases:
            with self.subTest(minutes=mins):
                self.assertEqual(focus_level_for_minutes(mins), expected)
        self.assertEqual(
            HEATMAP_LEVEL_COLORS,
            ("#EDF3EF", "#C9E7DC", "#8CCDB8", "#4AA389", "#1E6B58"),
        )

    def test_query_month_heatmap_missing_db_legacy_db_and_combined_data(self):
        # 1) 数据库不存在 -> 空字典
        self.assertEqual(query_month_focus_heatmap(self.db_path, 2026, 11), {})

        # 2) 老库只有 journal_focus，无 journal_todos 表 -> 优雅返回专注聚合且 todos_done=0
        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE journal_focus (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        day TEXT NOT NULL,
                        minutes INTEGER NOT NULL,
                        label TEXT NOT NULL DEFAULT ''
                    );
                    INSERT INTO journal_focus(day, minutes, label) VALUES
                        ('2026-11-05', 25, '阅读'),
                        ('2026-11-05', 35, '推导'),
                        ('2026-11-18', 130, '写代码'),
                        ('2026-10-31', 50, '上月'),
                        ('2026-12-01', 40, '下月');
                    """
                )
        legacy_cells = query_month_focus_heatmap(self.db_path, 2026, 11)
        self.assertEqual(set(legacy_cells.keys()), {"2026-11-05", "2026-11-18"})
        self.assertEqual(legacy_cells["2026-11-05"], DayFocusCell(date(2026, 11, 5), 60, 2, 0))
        self.assertEqual(legacy_cells["2026-11-18"], DayFocusCell(date(2026, 11, 18), 130, 1, 0))

        # 3) 引入 journal_todos 后同步聚合（包含仅有已完成待办但无番茄钟的日期）
        todo_store = FocusTodoStore(self.root)
        t1 = todo_store.add_item("2026-11-05", "完成实验一")
        t2 = todo_store.add_item("2026-11-05", "整理图表")
        t3 = todo_store.add_item("2026-11-09", "核对参考文献")
        todo_store.set_done(t1.id, True)
        todo_store.set_done(t3.id, True)
        # t2 未完成不计入 todos_done
        self.assertFalse(t2.done)

        combined = query_month_focus_heatmap(self.db_path, 2026, 11)
        self.assertEqual(set(combined.keys()), {"2026-11-05", "2026-11-09", "2026-11-18"})
        self.assertEqual(combined["2026-11-05"], DayFocusCell(date(2026, 11, 5), 60, 2, 1))
        self.assertEqual(combined["2026-11-09"], DayFocusCell(date(2026, 11, 9), 0, 0, 1))
        self.assertEqual(combined["2026-11-18"], DayFocusCell(date(2026, 11, 18), 130, 1, 0))


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class Wave3BFocusTodoAndHeatmapUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w3b-ui-", dir=Path(__file__).parent)
        )
        self.root = Path(self.temp)

    def test_focus_dialog_todo_backward_compat_memory_and_persistent_modes(self):
        # 1) 向后兼容：不传 todo_store 时使用内存临时模式仍可完整交互
        clock_mem = Pomodoro(clock=lambda: 100.0)
        dlg_mem = FocusDialog(clock_mem)
        self.addCleanup(dlg_mem.close)
        dlg_mem.present()
        self.app.processEvents()

        completed_mem: list[str] = []
        dlg_mem.todo_completed.connect(completed_mem.append)
        dlg_mem.todo_section.input.setText("内存预览待办")
        # 在待办输入框敲回车仅添加待办，不得误启动番茄钟
        enter_ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier)
        self.app.sendEvent(dlg_mem.todo_section.input, enter_ev)
        self.app.processEvents()
        self.assertEqual(clock_mem.phase, "idle")
        self.assertEqual(len(dlg_mem.todo_section.items()), 1)
        self.assertEqual(dlg_mem.todo_section.progress_badge.text(), "已完成 0/1")

        cb = dlg_mem.todo_section.checkboxes()[0]
        cb.setChecked(True)
        self.app.processEvents()
        self.assertEqual(completed_mem, ["内存预览待办"])
        self.assertEqual(dlg_mem.todo_section.progress_badge.text(), "已完成 1/1")
        self.assertTrue(bool(cb.property("done")))
        self.assertTrue(cb.font().strikeOut())
        self.assertIn("line-through", dlg_mem.todo_section.styleSheet())
        self.assertIn("#7e978d", dlg_mem.todo_section.styleSheet())
        self.assertIn(":/miku_ui/check_white.png", dlg_mem.todo_section.styleSheet())

        # 取消勾选绝不重复发射 todo_completed
        cb.setChecked(False)
        self.app.processEvents()
        self.assertEqual(completed_mem, ["内存预览待办"])
        self.assertFalse(cb.font().strikeOut())

        # 2) 传入真实 FocusTodoStore 持久化 + 满 5 项禁用 + 150% DPI 紧凑高度 + 滚轮防误改
        store = FocusTodoStore(self.root)
        today = date(2026, 11, 20)
        clock = Pomodoro(clock=lambda: 200.0)
        dlg = FocusDialog(clock, todo_store=store, day_provider=lambda: today)
        self.addCleanup(dlg.close)
        dlg.present()
        self.app.processEvents()

        completed: list[str] = []
        dlg.todo_completed.connect(completed.append)
        for idx in range(1, MAX_DAILY_TODOS + 1):
            dlg.todo_section.input.setText(f"第{idx}项专注小目标：" + "深入学习信号检测算法与多目标跟踪仿真细节"[:36])
            dlg.todo_section.add_button.click()
        self.app.processEvents()

        self.assertEqual(len(store.list_for_day(today)), MAX_DAILY_TODOS)
        self.assertFalse(dlg.todo_section.input.isEnabled())
        self.assertFalse(dlg.todo_section.add_button.isEnabled())
        self.assertFalse(dlg.todo_section.limit_hint.isHidden())
        self.assertEqual(dlg.todo_section.progress_badge.text(), "已完成 0/5")

        # 150% HiDPI 1080p 逻辑工作区约 672px，满 5 条长待办时弹窗仍紧凑可见且不被长文本撑爆宽度
        self.assertLessEqual(dlg.height(), 655, msg=f"FocusDialog 满 5 项高度过高: {dlg.height()}px")
        self.assertLessEqual(dlg.width(), 440, msg=f"FocusDialog 被长待办撑宽: {dlg.width()}px")

        # 勾选第 1 项持久化并触发信号
        dlg.todo_section.checkboxes()[0].setChecked(True)
        self.app.processEvents()
        self.assertEqual(len(completed), 1)
        self.assertEqual(store.today_summary(today), (1, 5))

        # 滚轮防误改守卫完整生效
        orig_focus = dlg.focus_minutes.value()
        ev = _make_wheel_event(dlg.focus_minutes, -120)
        self.app.sendEvent(dlg.focus_minutes, ev)
        self.assertFalse(ev.isAccepted())
        self.assertEqual(dlg.focus_minutes.value(), orig_focus)

        # 删除一项后恢复新增能力
        del_btns = [b for b in dlg.todo_section.findChildren(type(dlg.todo_section.add_button)) if b.objectName() == "focusTodoDeleteBtn"]
        self.assertEqual(len(del_btns), 5)
        del_btns[-1].click()
        self.app.processEvents()
        self.assertTrue(dlg.todo_section.input.isEnabled())
        self.assertTrue(dlg.todo_section.add_button.isEnabled())
        self.assertEqual(len(store.list_for_day(today)), 4)

    def test_scene_mode_manager_todo_completed_feedback_and_focus_note(self):
        # 构造可控轻量 controller 验证日常态欢呼、专注态桌面轻提示、手账刷新与专注完成小结
        fake_day = [date(2026, 11, 20)]
        sfx_calls: list[str] = []
        bubble_calls: list[tuple[str, float]] = []
        toast_calls: list[tuple[str, int]] = []
        action_calls: list[tuple[str, bool]] = []
        boost_calls: list[object] = []
        journal_refreshes: list[bool] = []

        journal_stub = SimpleNamespace(refresh=lambda: journal_refreshes.append(True))
        tabs_stub = SimpleNamespace(currentWidget=lambda: journal_stub)
        status_stub = SimpleNamespace(text_val="", setText=lambda t: setattr(status_stub, "text_val", t))
        panel_stub = SimpleNamespace(
            status=status_stub,
            journal=journal_stub,
            tabs=tabs_stub,
            isVisible=lambda: True,
        )
        pet_stub = SimpleNamespace(
            isVisible=lambda: True,
            perform_action=lambda name, manual=False: action_calls.append((name, manual)),
            bubble=SimpleNamespace(say=lambda msg, sec: bubble_calls.append((msg, sec))),
            frame_scheduler=SimpleNamespace(boost=lambda timer: boost_calls.append(timer)),
            timer=object(),
            update=MagicMock(),
        )
        shell_stub = SimpleNamespace(
            show_desktop_toast=lambda msg, duration_ms=3600: toast_calls.append((msg, duration_ms))
        )
        controller = SimpleNamespace(
            closing=False,
            paused=False,
            manual_hidden=False,
            speech_suppressed=False,
            active_mode="normal",
            store=SimpleNamespace(root=self.root, settings={"focus_ambient": "off", "focus_ambient_volume": 35}),
            pomodoro=Pomodoro(clock=lambda: 100.0),
            focus_dialog=None,
            set_focus_ambient=MagicMock(),
            local_now=lambda: datetime(fake_day[0].year, fake_day[0].month, fake_day[0].day, 15, 0),
            play_ui_sfx=lambda kind: sfx_calls.append(kind),
            panel=panel_stub,
            pet=pet_stub,
            shell=shell_stub,
            desktop_state=SimpleNamespace(note=MagicMock()),
            journal_tracker=SimpleNamespace(record_focus=MagicMock()),
            recent_focus_at=0.0,
            recent_focus_note="",
        )
        mgr = SceneModeManager(controller)

        # 打开专注弹窗并添加勾选待办（日常态 -> 音效 + 开心小跳 + 气泡 + 刷新手账）
        mgr.open_focus_dialog()
        self.assertIsNotNone(controller.focus_dialog)
        self.addCleanup(controller.focus_dialog.close)
        controller.focus_dialog.todo_section.input.setText("看完雷达检测第三章")
        controller.focus_dialog.todo_section.add_button.click()
        controller.focus_dialog.todo_section.checkboxes()[0].setChecked(True)
        self.app.processEvents()

        self.assertEqual(sfx_calls, ["gift_ding"])
        self.assertEqual(action_calls, [("hop", True)])
        self.assertEqual(len(bubble_calls), 1)
        self.assertIn("看完雷达检测第三章", bubble_calls[0][0])
        self.assertIn("拍手欢呼", bubble_calls[0][0])
        self.assertEqual(len(journal_refreshes), 1)
        self.assertEqual(toast_calls, [])

        # 切到专注态 -> 音效 + 刷新帧率 + 温和桌面轻提示（不弹日常气泡）
        controller.active_mode = "focus"
        mgr.on_focus_todo_completed("整理仿真曲线数据")
        self.assertEqual(sfx_calls, ["gift_ding", "gift_ding"])
        self.assertEqual(len(boost_calls), 1)
        pet_stub.update.assert_called_once()
        self.assertEqual(len(toast_calls), 1)
        self.assertIn("整理仿真曲线数据", toast_calls[0][0])
        self.assertEqual(toast_calls[0][1], 3600)
        self.assertEqual(len(bubble_calls), 1)

        # 专注完成小结融合「今日已完成 N 项小目标」
        mgr.record_focus_completion(25, "读论文")
        self.assertIn("刚完成了 25 分钟专注读书（读论文）", controller.recent_focus_note)
        self.assertIn("今日已完成 1 项小目标", controller.recent_focus_note)

        # 跨日重开弹窗自动刷新为次日空待办
        fake_day[0] = date(2026, 11, 21)
        mgr.open_focus_dialog()
        self.assertEqual(controller.focus_dialog.todo_section.items(), [])

    def test_focus_heatmap_widget_rendering_month_switch_tooltip_and_width(self):
        today = date(2026, 11, 20)
        widget = FocusHeatmapWidget(today_provider=lambda: today)
        self.addCleanup(widget.close)
        widget.resize(410, widget.sizeHint().height())
        widget.show()
        self.app.processEvents()

        cells = {
            "2026-11-02": DayFocusCell(date(2026, 11, 2), 15, 1, 1),
            "2026-11-10": DayFocusCell(date(2026, 11, 10), 45, 2, 2),
            "2026-11-15": DayFocusCell(date(2026, 11, 15), 90, 3, 1),
            "2026-11-20": DayFocusCell(date(2026, 11, 20), 150, 5, 3),
        }
        widget.set_month_data(2026, 11, cells)
        self.app.processEvents()

        self.assertEqual(widget.title_label.text(), "2026年11月 专注热力图")
        self.assertEqual(widget.summary_label.text(), "累计 300 分钟 · 7 项待办")
        self.assertLessEqual(widget.sizeHint().height(), 128, msg=f"热力图高度超出 128px: {widget.sizeHint().height()}")
        self.assertLessEqual(widget.minimumSizeHint().width(), 410)

        # Tooltip 格式化断言
        self.assertEqual(
            widget.cell_tooltip_for("2026-11-20"),
            "2026-11-20 · 专注 150 分钟（5 轮）· 完成 3 项待办",
        )
        self.assertEqual(
            widget.cell_tooltip_for("2026-11-03"),
            "2026-11-03 · 暂无专注记录",
        )

        # 实际渲染像素检查：画布存在多阶黛竹青色块像素
        img = widget.grid.grab().toImage()
        found_colors = set()
        target_colors = {c.lower() for c in HEATMAP_LEVEL_COLORS}
        for y in range(img.height()):
            for x in range(img.width()):
                name = img.pixelColor(x, y).name().lower()
                if name in target_colors:
                    found_colors.add(name)
        self.assertGreaterEqual(len(found_colors), 4, msg=f"热力图画布实际渲染色阶不足: {found_colors}")

        # 鼠标悬停到指定单元格动态调用 QToolTip.showText
        target_rect = next(r for r, d in widget.grid._cell_rects if d == "2026-11-20")
        center = target_rect.center()
        with patch.object(QToolTip, "showText") as show_tip:
            ev = QMouseEvent(
                QEvent.MouseMove,
                center,
                QPointF(widget.grid.mapToGlobal(center.toPoint())),
                Qt.NoButton,
                Qt.NoButton,
                Qt.NoModifier,
            )
            self.app.sendEvent(widget.grid, ev)
            show_tip.assert_called_once()
            self.assertIn("2026-11-20 · 专注 150 分钟（5 轮）· 完成 3 项待办", show_tip.call_args[0][1])

        # 月份切换含跨年边界
        switched: list[tuple[int, int]] = []
        widget.month_changed.connect(lambda y, m: switched.append((y, m)))
        widget.next_button.click()
        widget.next_button.click()
        self.assertEqual(switched, [(2026, 12), (2027, 1)])
        self.assertEqual(widget.title_label.text(), "2027年1月 专注热力图")
        widget.prev_button.click()
        self.assertEqual(switched[-1], (2026, 12))

    def _wait_for(self, tracker, condition, timeout=5.0):
        self.app.processEvents()
        if condition():
            return
        deadline = time.monotonic() + timeout
        loop = QEventLoop()
        wakeup = QTimer()
        wakeup.setSingleShot(True)
        wakeup.timeout.connect(loop.quit)
        tracker.finished.connect(loop.quit)
        try:
            while not condition():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                wakeup.start(min(15, max(1, int(remaining * 1000))))
                loop.exec()
                self.app.processEvents()
        finally:
            wakeup.stop()
            try:
                tracker.finished.disconnect(loop.quit)
            except (RuntimeError, TypeError):
                pass
        self.assertTrue(condition())

    def test_memory_journal_integrates_heatmap_weekly_letter_and_450px_layout(self):
        weekly_opened: list[bool] = []
        controller = main.QObject()
        controller.store = SimpleNamespace(root=self.root, settings={"bot_root": ""})
        controller.local_now = lambda: datetime(2026, 11, 20, 14, 0)
        controller.app = self.app
        controller.qq_monitor = QQMusicMonitor(controller)
        controller.shell = SimpleNamespace(open_weekly_letter=lambda: weekly_opened.append(True))

        tracker = JournalTracker(controller)
        self.addCleanup(tracker.stop)

        mem = DesktopMemory(self.root, "")
        mem.add("我喜欢在冬日书桌旁听雨声学习。")
        mem.record_focus(date(2026, 11, 20), 50, "读论文")
        mem.record_focus(date(2026, 10, 18), 75, "写代码")
        todo_store = FocusTodoStore(self.root)
        item = todo_store.add_item(date(2026, 11, 20), "完成热力图验证")
        todo_store.set_done(item.id, True)

        page = JournalPage(tracker)
        self.addCleanup(page.close)
        page.resize(420, 490)  # 对应 450x580 最小主面板内页可用尺寸
        page.show()
        self._wait_for(tracker, lambda: "50 分钟" in page.focus_heatmap.summary_label.text() and page.entries.count() == 1)

        # 封面右上角「花间周记」按钮安全触发 shell.open_weekly_letter；无此方法时静默不报错
        self.assertEqual(page.weekly_letter_button.text(), "花间周记")
        page.weekly_letter_button.click()
        self.assertEqual(weekly_opened, [True])
        controller.shell = None
        page.weekly_letter_button.click()  # 静默跳过不抛异常

        # 确认 450px 最小宽零水平溢出，且列表与详情区均保持清晰高度可用
        self.assertLessEqual(page.focus_heatmap.width(), page.width())
        self.assertEqual(page.entries.horizontalScrollBar().maximum(), 0)
        self.assertGreaterEqual(page.entries.height(), 70)
        self.assertGreaterEqual(page.detail.height(), 50)

        # 点击热力图上月按钮经 tracker.request 异步加载 2026年10月 专注数据，且不清空当前手账列表
        page.focus_heatmap.prev_button.click()
        self._wait_for(tracker, lambda: "75 分钟" in page.focus_heatmap.summary_label.text())
        self.assertEqual(page.focus_heatmap.title_label.text(), "2026年10月 专注热力图")
        self.assertEqual(page.entries.count(), 1)


if __name__ == "__main__":
    unittest.main()

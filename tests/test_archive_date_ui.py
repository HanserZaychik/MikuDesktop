"""Exercise date filtering through the archive dialog with a disposable transcript."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QDate, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableView

from chat_archive import ChatArchiveDialog
from chat_history import ChatHistory


class ArchiveDateDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        messages = [
            ("2026-11-14T23:59:59", "能帮我挑一首歌吗"),
            ("2026-11-15T00:00:00", "当然，从这首开始吧"),
            ("2026-11-16T08:25:00", "这首歌好听"),
            ("2026-11-16T23:59:59", "晚安，明天聊"),
            ("2026-11-17T00:00:00", "昨天的歌叫什么名字"),
        ]
        rows = [{"role": "user" if i % 2 == 0 else "assistant", "text": text, "time": stamp}
                for i, (stamp, text) in enumerate(messages)]
        (root / "conversation.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        self.window = ChatArchiveDialog(ChatHistory(root))
        self.addCleanup(self.window.close)
        self.window.show()
        self.app.processEvents()
        self.assertIs(self.window.pages.currentWidget(), self.window.archive_page)

    def wait_until(self, predicate):
        deadline = time.monotonic() + 4
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(15)
        self.assertTrue(predicate(), self.window.search_status.text())

    def result_ids(self):
        results = self.window.results
        return [results.item(i).data(Qt.UserRole) for i in range(results.count())]

    def wait_for_results(self, expected):
        w = self.window
        self.wait_until(lambda: w.pages.currentWidget() is w.results_page
                        and self.result_ids() == expected)

    def test_date_only_result_opens_context_across_dates_and_returns_to_selection(self):
        w = self.window
        w.end_date_edit.setDate(QDate(2026, 11, 16))
        self.wait_for_results([4, 3, 2, 1])
        w.start_date_edit.setDate(QDate(2026, 11, 15))
        self.wait_for_results([4, 3, 2])
        hit = w.results.item(2)
        self.assertIn("当然，从这首开始吧", hit.text())
        QTest.mouseClick(w.results.viewport(), Qt.LeftButton, pos=w.results.visualItemRect(hit).center())
        self.wait_until(lambda: w.pages.currentWidget() is w.context_page)
        context = w.context_view.toPlainText()
        self.assertLess(context.index("能帮我挑一首歌吗"), context.index("当然，从这首开始吧"))
        self.assertLess(context.index("当然，从这首开始吧"), context.index("昨天的歌叫什么名字"))
        doc = w.context_view.document()
        target = doc.find("当然，从这首开始吧")
        neighbor = doc.find("能帮我挑一首歌吗")
        self.assertNotEqual(target.charFormat().background(), neighbor.charFormat().background())
        self.assertTrue(w.context_view.viewport().rect().intersects(w.context_view.cursorRect(target)))
        QTest.mouseClick(w.back_to_results, Qt.LeftButton)
        self.wait_for_results([4, 3, 2])
        self.assertEqual(w.results.currentItem().data(Qt.UserRole), 2)
        self.assertEqual(w.start_date_edit.date(), QDate(2026, 11, 15))
        self.assertEqual(w.end_date_edit.date(), QDate(2026, 11, 16))

    def test_keyword_and_dates_can_be_changed_independently(self):
        w = self.window
        day = QDate(2026, 11, 16)
        w.start_date_edit.setDate(day)
        self.wait_for_results([5, 4, 3])
        w.end_date_edit.setDate(day)
        self.wait_for_results([4, 3])
        w.search_input.setText("歌")
        self.wait_for_results([3])
        w.search_input.clear()
        self.wait_for_results([4, 3])
        w.search_input.setText("歌")
        self.wait_for_results([3])
        QTest.mouseClick(w.clear_dates_button, Qt.LeftButton)
        self.wait_for_results([5, 3, 1])
        self.assertEqual(w.search_input.text(), "歌")
        w.search_input.clear()
        self.wait_until(lambda: w.pages.currentWidget() is w.archive_page)

    def test_reversed_dates_explain_problem_and_recover_when_corrected(self):
        w = self.window
        w.start_date_edit.setDate(QDate(2026, 11, 17))
        self.wait_for_results([5])
        w.end_date_edit.setDate(QDate(2026, 11, 16))
        self.wait_until(lambda: not self.result_ids() and w.search_status.isVisible()
                        and "开始" in w.search_status.text() and "结束" in w.search_status.text())
        w.start_date_edit.setDate(QDate(2026, 11, 16))
        self.wait_for_results([4, 3])
        QTest.mouseClick(w.clear_dates_button, Qt.LeftButton)
        self.wait_until(lambda: w.pages.currentWidget() is w.archive_page)

    def test_clicking_the_already_selected_day_in_calendar_sets_an_open_bound(self):
        w = self.window
        edit = w.start_date_edit
        self.assertFalse(edit.date().isValid())
        edit.menu().popup(edit.mapToGlobal(edit.rect().bottomLeft()))
        self.wait_until(edit.calendar.isVisible)
        selected_day = edit.calendar.selectedDate()
        grid = edit.calendar.findChild(QTableView)
        cell = grid.visualRect(grid.currentIndex())
        self.assertTrue(cell.isValid())
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, pos=cell.center())
        self.wait_until(lambda: edit.date() == selected_day and not edit.menu().isVisible())
        self.assertFalse(w.end_date_edit.date().isValid())
        self.wait_until(lambda: w.pages.currentWidget() is w.results_page
                        and (w.results.count() or "没有聊天记录" in w.search_status.text()))

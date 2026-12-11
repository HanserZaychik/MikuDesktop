"""Exercise archive search and context navigation with a real local transcript."""
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from chat_archive import ChatArchiveDialog
from chat_history import ChatHistory


class ArchiveSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def open_dialog(self, messages):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rows = [{"role": "assistant" if seq % 2 else "user", "text": text,
                 "time": f"2026-11-19T12:{seq // 60:02}:{seq % 60:02}"}
                for seq, text in enumerate(messages, 1)]
        (root / "conversation.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")
        self.history = ChatHistory(root)
        self.window = ChatArchiveDialog(self.history)
        self.addCleanup(self.window.close)
        self.window.show()
        self.app.processEvents()

    def wait_until(self, predicate):
        deadline = time.monotonic() + 4
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(15)
        self.assertTrue(predicate(), "The archive did not reach the expected UI state")

    def enter_query(self, text, *, submit=True):
        edit = self.window.search_input
        edit.setFocus()
        edit.selectAll()
        QTest.keyClick(edit, Qt.Key_Backspace)
        if text:
            commit = QInputMethodEvent()
            commit.setCommitString(text)
            self.app.sendEvent(edit, commit)
        if submit:
            QTest.keyClick(edit, Qt.Key_Return)

    def result_ids(self):
        results = self.window.results
        return [results.item(i).data(Qt.UserRole) for i in range(results.count())]

    def open_hit(self, seq, *, keyboard=False):
        w = self.window
        result = w.results.item(self.result_ids().index(seq))
        w.results.scrollToItem(result)
        if keyboard:
            w.results.setFocus()
            w.results.setCurrentItem(result)
            QTest.keyClick(w.results, Qt.Key_Return)
        else:
            QTest.mouseClick(w.results.viewport(), Qt.LeftButton,
                             pos=w.results.visualItemRect(result).center())
        self.wait_until(lambda: w.pages.currentWidget() is w.context_page)

    def test_literal_repeated_sentence_opens_exact_context_across_archive_boundary(self):
        text = "🎵" + "前文\n" * 80 + " 茶%_🌸 <b>见面</b>。"
        messages = [f"【第{n}条】" for n in range(1, 81)]
        messages[12] = messages[49] = text  # #50 is the last archived message.
        messages[66] = "茶XY🌸"
        self.open_dialog(messages)
        w = self.window
        self.enter_query("茶%_🌸", submit=False)
        self.wait_until(lambda: self.result_ids() == [50, 13])
        self.open_hit(50)
        self.wait_until(lambda: "【第51条】" in w.context_view.toPlainText())
        context = w.context_view.toPlainText()
        self.assertIn("茶%_🌸 <b>见面</b>", context)
        self.assertLess(context.index("【第45条】"), context.index(text))
        self.assertLess(context.index(text), context.index("【第55条】"))
        self.assertNotIn("【第44条】", context)
        self.assertNotIn("【第56条】", context)
        selection = w.context_view.extraSelections()
        self.assertTrue(any("茶%_🌸" in s.cursor.selectedText() for s in selection))
        self.assertTrue(w.context_view.viewport().rect().intersects(w.context_view.cursorRect(selection[0].cursor)))
        self.assertTrue(w.context_view.isReadOnly())
        QTest.mouseClick(w.context_older, Qt.LeftButton)
        self.wait_until(lambda: "【第44条】" in w.context_view.toPlainText())
        QTest.mouseClick(w.context_newer, Qt.LeftButton)
        self.wait_until(lambda: "【第56条】" in w.context_view.toPlainText())
        QTest.mouseClick(w.back_to_results, Qt.LeftButton)
        self.assertEqual(w.search_input.text(), "茶%_🌸")
        self.assertEqual(self.result_ids(), [50, 13])
        self.open_hit(13, keyboard=True)
        self.wait_until(lambda: "【第12条】" in w.context_view.toPlainText())
        self.assertNotIn("【第51条】", w.context_view.toPlainText())

    def test_more_results_remember_position_and_search_recent_messages(self):
        self.open_dialog([f"散步 #{n:03}" for n in range(1, 87)])
        w = self.window
        self.enter_query("散步")
        self.wait_until(lambda: w.results.count() > 0)
        self.assertEqual(self.result_ids()[0], 86)  # The newest live message.
        while 1 not in self.result_ids():
            prior = self.result_ids()[-1]
            self.assertTrue(w.more_results.isVisible() and w.more_results.isEnabled())
            QTest.mouseClick(w.more_results, Qt.LeftButton)
            self.wait_until(lambda: self.result_ids()[-1] < prior)
        self.assertEqual(self.result_ids(), list(range(86, 0, -1)))
        result = w.results.item(w.results.count()-1)
        w.results.scrollToItem(result)
        self.app.processEvents()
        scroll = w.results.verticalScrollBar()
        before = scroll.value()
        self.open_hit(1)
        self.wait_until(lambda: "散步 #002" in w.context_view.toPlainText())
        self.assertFalse(w.context_older.isEnabled() and w.context_older.isVisible())
        QTest.mouseClick(w.back_to_results, Qt.LeftButton)
        self.wait_until(lambda: w.pages.currentWidget() is w.results_page)
        self.assertEqual(scroll.value(), before)
        self.assertEqual(self.result_ids()[-1], 1)

    def test_replace_a_failed_search_and_clear_to_restore_archive(self):
        self.open_dialog([f"FOO 进度 {n}" for n in range(1, 43)] + ["最新的消息"])
        w = self.window
        original = w.transcript.toPlainText()
        with patch.object(self.history, "search_messages", side_effect=OSError("test")):
            self.enter_query("故障")
            self.wait_until(lambda: any(s in w.search_status.text() for s in ("失败", "无法", "重试")))
        self.enter_query("foo")
        self.wait_until(lambda: len(self.result_ids()) > 1)
        self.enter_query("从未出现", submit=False)
        self.enter_query("最新的消息", submit=False)
        self.wait_until(lambda: self.result_ids() == [43])
        self.enter_query("完全没有这个词")
        self.wait_until(lambda: w.pages.currentWidget() is w.results_page and not self.result_ids()
                        and any(s in w.search_status.text() for s in ("无匹配", "未找到", "没有", "未搜")))
        self.enter_query("", submit=False)
        self.wait_until(lambda: w.pages.currentWidget() is w.archive_page)
        self.assertEqual(w.transcript.toPlainText(), original)

    def test_late_search_reply_never_replaces_the_new_keyword(self):
        self.open_dialog(["旧话题", "新话题"])
        query = self.history.search_messages
        started = {word: Event() for word in ("旧", "新")}
        release = {word: Event() for word in started}

        def hold(keyword, *args, **kwargs):
            started[keyword].set()
            release[keyword].wait(3)
            return query(keyword, *args, **kwargs)

        with patch.object(self.history, "search_messages", side_effect=hold):
            try:
                self.enter_query("旧")
                self.wait_until(started["旧"].is_set)
                self.enter_query("新")
                release["旧"].set()
                self.wait_until(started["新"].is_set)
                QTest.qWait(60)
                self.assertNotIn(1, self.result_ids())
                release["新"].set()
                self.wait_until(lambda: self.result_ids() == [2])
            finally:
                for gate in release.values():
                    gate.set()

    def test_editing_query_stops_the_previous_scan_and_finds_the_new_keyword(self):
        self.open_dialog(["旧话题", "新话题"])
        original = self.history.search_messages
        started, stopping = Event(), Event()

        def search(keyword, **args):
            if keyword == "旧":
                started.set()
                deadline = time.monotonic()+3
                while not args["cancelled"]() and time.monotonic() < deadline:
                    time.sleep(.005)
                if args["cancelled"]():
                    stopping.set()
            return original(keyword, **args)

        with patch.object(self.history, "search_messages", side_effect=search):
            self.enter_query("旧")
            self.wait_until(started.is_set)
            self.enter_query("新")
            self.wait_until(lambda: self.result_ids() == [2])
            self.assertTrue(stopping.is_set())

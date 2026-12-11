from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from chat_archive import ChatArchiveDialog
from chat_history import ChatHistory
from chat_quote import build_archive_quote, normalize_archive_quote, quote_summary


class QuoteTests(unittest.TestCase):
    def test_bounded_context_retains_a_deep_match_and_only_selected_data(self):
        rows = [(seq, {"role": "user", "text": str(seq) * 800, "sticker": "some-file.png",
                       "archive_quote": {"target": 123}, "time": "2026-11-19T13:13:00"})
                for seq in range(1, 10)]
        selected = {"role": "assistant", "text": "前" * 2400 + "🍵<b>茶</b>" + "后" * 1000}
        rows[4] = (5, selected)
        quote = build_archive_quote(rows + [(5, selected)], 5, "🍵<b>茶</b>")
        self.assertEqual([m["seq"] for m in quote["messages"]], [3, 4, 5, 6, 7])
        for msg in quote["messages"]:
            self.assertEqual(msg.keys(), {"seq", "text", "time", "role"})
            self.assertLessEqual(len(msg["text"]), 1600 if msg["seq"] == 5 else 400)
        self.assertIn("🍵<b>茶</b>", quote["messages"][2]["text"])
        self.assertEqual(normalize_archive_quote(quote), quote)
        self.assertTrue(quote_summary(quote).startswith("引用 Miku"))
        self.assertIsNone(normalize_archive_quote({"target": 99, "messages": quote["messages"]}))


class ArchiveContinueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rows = [{"role": "user" if seq % 2 else "assistant", "text": f"消息 {seq}",
                 "time": "2026-11-19T15:00:00"} for seq in range(1, 43)]
        rows[6]["text"] = rows[8]["text"] = "在这里见面"
        rows[9].update(text="[表情] 挥手", sticker="unavailable.gif")
        (root / "conversation.json").write_text(json.dumps(rows), encoding="utf8")
        original = ChatHistory(root)
        with closing(sqlite3.connect(original.archive_path)) as db:
            db.execute("DELETE FROM messages WHERE seq=4")
            db.commit()
        self.history = ChatHistory(root)
        self.ui = ChatArchiveDialog(self.history)
        self.addCleanup(self.ui.close)
        self.quotes = []
        self.ui.continue_requested.connect(self.quotes.append)
        self.ui.show()
        self.app.processEvents()

    def click_link(self, browser, seq):
        href = f"miku-continue:{seq}"
        doc = browser.document()
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.charFormat().anchorHref() == href:
                    cursor = QTextCursor(doc)
                    cursor.setPosition(frag.position() + 1)
                    browser.setTextCursor(cursor)
                    browser.ensureCursorVisible()
                    point = browser.cursorRect(cursor).center()
                    self.assertEqual(browser.anchorAt(point), href)
                    QTest.mouseClick(browser.viewport(), Qt.LeftButton, pos=point)
                    return
                it += 1
            block = block.next()
        self.fail(f"missing archive link {seq}")

    def test_ordinary_page_uses_persistent_seq_and_includes_sticker_labels(self):
        self.click_link(self.ui.transcript, 9)
        quote, = self.quotes
        self.assertEqual(quote["target"], 9)
        self.assertEqual([m["seq"] for m in quote["messages"]], [7, 8, 9, 10, 11])
        self.assertEqual(quote["messages"][3]["text"], "[表情] 挥手")
        self.assertNotIn("sticker", quote["messages"][3])

    def test_date_and_text_result_and_adjacent_line_are_quoteable(self):
        w = self.ui
        w.start_date_edit.setDate(QDate(2026, 11, 19))
        w.search_input.setText("见面")
        w.search_input.returnPressed.emit()
        for _ in range(100):
            if w.results.count() == 2:
                break
            QTest.qWait(15)
        self.assertEqual(w.results.count(), 2)
        w.results.itemActivated.emit(w.results.item(0))
        w.context_older.click()
        QTest.mouseClick(w.continue_button, Qt.LeftButton)
        self.assertEqual(self.quotes[-1]["target"], 9)
        self.assertEqual(len(self.quotes[-1]["messages"]), 5)
        self.click_link(w.context_view, 10)
        self.assertEqual(self.quotes[-1]["target"], 10)
        with patch.object(self.history, "context_messages", side_effect=OSError()):
            QTest.mouseClick(w.continue_button, Qt.LeftButton)
        self.assertTrue(w.context_status.isVisible())
        self.assertEqual(len(self.quotes), 2)

if __name__ == "__main__":
    unittest.main()

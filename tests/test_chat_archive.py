import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QEvent, QUrl
from PySide6.QtGui import QColor, QImage, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from chat_archive import ChatArchiveDialog
from chat_history import ChatHistory


class History:
    def __init__(self, count):
        self.rows = []
        for _ in range(count):
            self.add()

    def add(self):
        self.rows.append({"text": f"消息[{len(self.rows) + 1}]", "role": "user",
                          "time": "2026-11-19T20:15:43"})

    @property
    def archive_count(self):
        return len(self.rows)

    def indexed_archive_page(self, offset, limit):
        end = len(self.rows) - offset
        start = max(0, end - limit)
        return list(enumerate(self.rows[start:end], start=start + 1))


class ArchiveDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, count):
        history = History(count)
        window = ChatArchiveDialog(history)
        self.addCleanup(window.close)
        window.show()
        self.app.processEvents()
        return history, window

    def test_pages_are_chronological_and_stable_while_more_arrive(self):
        history, window = self.dialog(65)
        text = window.transcript.toPlainText()
        self.assertLess(text.index("消息[36]"), text.index("消息[65]"))
        self.assertNotIn("消息[35]", text)
        self.assertFalse(window.newer.isEnabled())
        scroll = window.transcript.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 0)
        self.assertEqual(scroll.value(), scroll.maximum())
        window.older.click()
        self.assertEqual(window.range_label.text(), "6–35 / 65 条")
        history.add()
        window.older.click()
        self.assertFalse(window.older.isEnabled())
        self.assertNotIn("消息[6]", window.transcript.toPlainText())
        window.newer.click()
        self.assertIn("消息[6]", window.transcript.toPlainText())
        window.refresh()
        self.assertIn("消息[66]", window.transcript.toPlainText())
        self.assertNotIn("消息[36]", window.transcript.toPlainText())

    def test_empty_and_mixed_markup_are_read_only(self):
        history, window = self.dialog(0)
        self.assertIn("还没有归档", window.transcript.toPlainText())
        self.assertFalse(window.newer.isEnabled())
        self.assertFalse(window.older.isEnabled())
        self.assertTrue(window.transcript.isReadOnly())
        history.add()
        history.rows += [{"role": "assistant", "source": "proactive",
                          "text": "<img src='x'> & 好\n第二行"}]
        window.refresh()
        text = window.transcript.toPlainText()
        self.assertIn("2026-11-19 20:15:43", text)
        self.assertIn("Miku · 主动找你", text)
        self.assertIn("<img src='x'> & 好\n第二行", text)

    def test_saved_stickers_render_in_archive_and_animate_in_search_context(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / "chat_stickers"
        folder.mkdir()
        png = QImage(4, 4, QImage.Format_RGB32)
        png.fill(QColor("#65a785"))
        sample = root / "art.png"
        self.assertTrue(png.save(str(sample)))
        png_name = hashlib.sha256(sample.read_bytes()).hexdigest() + ".png"
        sample.rename(folder / png_name)
        # Two frames, red and blue, 180 ms each. No external artwork or decoder dependency.
        gif = base64.b64decode("R0lGODlhBAAEAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQAEgAAACw"
                               "AAAAABAAEAAAICQABCBxIsCCAgAAh+QQBEgABACwAAAAABAAEAIEAAP8AAAAAAAAAAAAICQABCBxIsCCAgAA7")
        gif_name = hashlib.sha256(gif).hexdigest() + ".gif"
        (folder / gif_name).write_bytes(gif)
        rows = [{"role": "assistant", "text": "[表情] 好耶", "sticker": png_name},
                {"role": "assistant", "text": "[表情] 挥手", "sticker": gif_name}]
        rows.extend({"role": "user", "text": str(n)} for n in range(31))
        (root / "conversation.json").write_text(json.dumps(rows), encoding="utf8")
        window = ChatArchiveDialog(ChatHistory(root))
        def dispose():
            window.close()
            window.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.addCleanup(dispose)
        window.show()
        self.app.processEvents()

        def color(browser, name):
            resource = browser.document().resource(QTextDocument.ImageResource, QUrl("miku-sticker:" + name))
            self.assertIsInstance(resource, QImage)
            return resource.pixelColor(0, 0).name()

        self.assertEqual(color(window.transcript, png_name), "#65a785")
        window.search_input.setText("挥手")
        window.search_input.returnPressed.emit()
        for _ in range(100):
            if window.results.count():
                break
            QTest.qWait(15)
        self.assertEqual(window.results.count(), 1)
        window.results.itemActivated.emit(window.results.item(0))
        self.assertIn("[表情] 挥手", window.context_view.toPlainText())
        self.assertEqual(color(window.context_view, png_name), "#65a785")
        colors = set()
        for _ in range(60):
            colors.add(color(window.context_view, gif_name))
            if len(colors) == 2:
                break
            QTest.qWait(20)
        self.assertEqual(colors, {"#ff0000", "#0000ff"})

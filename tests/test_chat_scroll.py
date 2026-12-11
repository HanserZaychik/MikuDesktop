"""Check the visible Qt transcript after opening, reflow, and message rollover."""
import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

import main


def row(index):
    return {"role": "user" if index % 2 else "assistant",
            "text": f"第 {index} 条消息。\n" + "用于验证换行后的滚动位置。" * 15}


class ChatScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.controller = Mock()
        self.controller.active_mode = "normal"
        self.controller.store.settings = dict(main.DEFAULTS)
        self.controller.store.records = [row(i) for i in range(30)]
        self.controller.store.chat_history.archive_count = 0
        self.controller.store.chat_history.warning = None
        self.controller.ambience.status = "实时天气已关闭。"
        self.panel = self.controller.panel = main.Panel(self.controller)
        self.controller.show_panel = self.panel.show
        self.browser = self.panel.transcript
        self.bar = self.browser.verticalScrollBar()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.panel.hide()
        self.panel.deleteLater()
        self.app.processEvents()

    def open(self):
        main.Controller.open_chat(self.controller)
        self.app.processEvents()
        self.app.processEvents()
        self.assertGreater(self.bar.maximum(), 500)
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_open_reopen_and_return_from_settings_show_latest_after_layout(self):
        self.open()
        self.bar.setValue(0)
        self.panel.close()
        self.open()
        self.bar.setValue(self.bar.maximum() // 3)
        self.panel.tabs.setCurrentIndex(1)
        self.panel.resize(475, 580)
        self.panel.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.bar.setValue(0)
        self.open()
        self.panel.resize(725, 630)
        self.app.processEvents()
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_new_message_follows_bottom_or_preserves_older_visible_message(self):
        self.open()
        self.controller.store.records = [row(i) for i in range(1, 31)]
        self.controller.store.chat_history.archive_count += 1
        self.panel.redraw()
        self.app.processEvents()
        self.assertEqual(self.bar.value(), self.bar.maximum())
        document = self.browser.document()
        block = document.findBlockByNumber(2 + 2*12)
        self.bar.setValue(round(document.documentLayout().blockBoundingRect(block).top()) + 8)
        before = self.browser.cursorForPosition(QPoint(15, 4))
        visible = (before.block().text(), self.browser.cursorRect(before).y())
        self.controller.store.records = [row(i) for i in range(2, 32)]
        self.controller.store.chat_history.archive_count += 1
        self.panel.redraw()
        self.app.processEvents()
        after = self.browser.cursorForPosition(QPoint(15, 4))
        self.assertEqual((after.block().text(), self.browser.cursorRect(after).y()), visible)
        self.assertLess(self.bar.value(), self.bar.maximum())

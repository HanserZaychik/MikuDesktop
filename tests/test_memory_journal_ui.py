from datetime import datetime
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QObject, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox, QPlainTextEdit

from desktop_memory import DesktopMemory
from memory_journal import JournalPage, JournalTracker
from qq_music_monitor import QQMusicMonitor, TrackInfo


class JournalWindowTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.controller = QObject()
        # 使用内置纯标准库 LocalMemoryIndex（bot_root=""），不依赖外部 Miku_bot 目录
        self.controller.store = SimpleNamespace(root=Path(self.temp.name), settings={"bot_root": ""})
        self.controller.local_now = lambda: datetime(2026, 8, 31, 14)
        self.controller.app = self.app
        self.controller.qq_monitor = QQMusicMonitor(self.controller)
        self.tracker = JournalTracker(self.controller)
        self.addCleanup(self.tracker.stop)
        self.store = DesktopMemory(self.temp.name, "")
        self.store.remember("我最喜欢柠檬汽水。", self.controller.local_now())
        self.page = JournalPage(self.tracker)
        self.page.resize(440, 470)
        self.page.show()
        self.addCleanup(self.page.close)
        self.wait(lambda: self.page.current())

    def wait(self, condition, timeout=5.0):
        """事件驱动条件等待：优先由 tracker.finished 唤醒，避免固定长步长盲等。"""
        self.app.processEvents()
        if condition():
            return
        deadline = time.monotonic() + timeout
        loop = QEventLoop()
        wakeup = QTimer()
        wakeup.setSingleShot(True)
        wakeup.timeout.connect(loop.quit)
        self.tracker.finished.connect(loop.quit)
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
                self.tracker.finished.disconnect(loop.quit)
            except (RuntimeError, TypeError):
                pass
        self.assertTrue(condition())

    def test_ui_edit_pin_delete_search_add_and_audible_time_only(self):
        self.page.pin.click()
        self.wait(lambda: self.page.current() and self.page.current()["pinned"])

        def save(text):
            dlg = self.app.activeModalWidget()
            self.assertIsInstance(dlg, QDialog)
            dlg.findChild(QPlainTextEdit).setPlainText(text)
            dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()

        QTimer.singleShot(0, lambda: save("我现在更喜欢酸梅汤。"))
        self.page.edit.click()
        self.wait(lambda: "酸梅汤" in self.page.detail.toPlainText())
        self.page.search.setText("柠檬")
        self.wait(lambda: self.page.entries.count() == 0)
        self.page.search.clear()
        self.wait(lambda: self.page.entries.count() == 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.page.remove.click()
        self.wait(lambda: self.page.entries.count() == 0)
        QTimer.singleShot(0, lambda: save("下周给小花浇水。"))
        self.page.add_button.click()
        self.wait(lambda: "小花" in self.page.detail.toPlainText())
        monitor = self.controller.qq_monitor
        monitor._set_state("playing", TrackInfo("春风", 3, 150))
        self.tracker.sampled -= 8
        monitor._set_state("paused", TrackInfo("春风", 11, 150, 0))
        self.tracker.sampled -= 12
        self.tracker.sample()
        self.page.refresh()
        self.wait(lambda: "春风" in self.page.stats.text())
        first, days, (song, seconds) = self.store.page()[0]
        self.assertEqual((first, days, song), ("2026-08-31", 1, "春风"))
        self.assertTrue(7.9 < seconds < 10)

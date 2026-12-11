"""Exercise real menu actions, the clock tick, reminder buttons and persistence together."""
from datetime import datetime, timedelta
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate, QTime
from PySide6.QtWidgets import QApplication

from agenda import Agenda
import main


class AgendaIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.now = datetime(2027, 8, 30, 23, 58, 45)
        args = SimpleNamespace(data_dir=self.profile, offline=True, smoke_test=True, show_panel=False)
        self.ctrl = main.Controller(self.app, args, local_now=lambda: self.now)
        self.ctrl.tick_timer.stop()
        self.ctrl.pet.timer.stop()
        self.windows = self.ctrl.agenda_windows

    def tearDown(self):
        self.ctrl.shutdown()
        self.app.removeNativeEventFilter(self.ctrl.hotkey)
        for widget in (self.ctrl.pet.bubble, self.ctrl.pet, self.ctrl.menu, self.ctrl.panel):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.ctrl.deleteLater()
        self.app.processEvents()

    def test_menu_schedule_and_both_birthdays_during_sleep(self):
        self.ctrl.agenda_action.trigger()
        editor = self.windows.editor
        when = self.now + timedelta(minutes=3)
        editor.date.setDate(QDate(when.year, when.month, when.day))
        editor.time.setTime(QTime(when.hour, when.minute))
        editor.text.setPlainText("去接人")
        editor.save_event.click()
        editor.tabs.setCurrentIndex(1)
        editor.month.setCurrentIndex(editor.month.findData(8))
        editor.day.setCurrentIndex(editor.day.findData(31))
        editor.save_birth.click()
        editor.preview_miku.click()
        self.assertIsNotNone(self.windows.preview)
        self.assertIsNone(self.windows.popup)
        editor.hide()

        self.now = when
        self.ctrl.tick()
        self.assertEqual(self.ctrl.active_mode, "sleep")
        self.assertIsNone(self.windows.preview)
        seen = []
        while self.windows.popup is not None and len(seen) < 4:
            self.assertTrue(self.windows.popup.isVisible())
            seen.append(self.windows.notice.kind)
            if self.windows.notice.kind == "event":
                self.assertEqual(self.windows.notice.text, "去接人")
            self.windows.popup.confirm.click()
        self.assertCountEqual(seen, ["user_birthday", "miku_birthday", "event"])
        self.assertEqual(self.ctrl.active_mode, "sleep")
        self.assertFalse(Agenda(self.profile).due(when))

    def test_lock_and_fullscreen_defer_until_visible_and_failed_confirm_retries(self):
        self.windows.agenda.add(self.now, "门口取件")
        for name in ("desktop_locked", "fullscreen_foreground"):
            with patch.object(main.native, name, return_value=True):
                self.ctrl.tick()
                self.assertFalse(self.windows.popup and self.windows.popup.isVisible())
            self.ctrl.tick()
            self.assertTrue(self.windows.popup.isVisible())
        popup = self.windows.popup
        with patch.object(self.windows.agenda, "acknowledge", side_effect=OSError()):
            popup.confirm.click()
        self.assertIs(self.windows.popup, popup)
        self.assertTrue(popup.isVisible())
        self.assertTrue(Agenda(self.profile).due(self.now))
        popup.confirm.click()
        self.assertIsNone(self.windows.popup)
        self.assertFalse(Agenda(self.profile).due(self.now))

    def test_rescheduled_card_and_preview_cannot_acknowledge_new_due_item(self):
        self.now = datetime(2027, 9, 1, 12, 30)
        entry = self.windows.agenda.add(self.now, "校对文件")
        self.ctrl.tick()
        original = self.windows.popup
        self.windows.show_preview("user_birthday")
        self.windows.preview.confirm.click()
        self.assertIs(self.windows.popup, original)
        later = self.now + timedelta(minutes=2)
        self.windows.agenda.update(entry.id, later, "交付文件")
        self.windows.refresh_due()
        self.assertIsNone(self.windows.popup)
        self.now = later
        self.ctrl.tick()
        original.acknowledged.emit()
        self.assertEqual(self.windows.notice.text, "交付文件")
        self.windows.shutdown()
        self.assertEqual(Agenda(self.profile).due(later)[0].text, "交付文件")

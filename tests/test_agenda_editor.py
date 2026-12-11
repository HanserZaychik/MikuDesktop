"""Exercise the agenda and birthday actions against the actual local store."""
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from agenda import Agenda
from agenda_editor import AgendaEditor


class AgendaEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Agenda(Path(self.temp.name))
        self.wall = datetime(2026, 11, 19, 16, 28, 51)
        self.editor = AgendaEditor(self.store, lambda: self.wall)
        self.editor.show()
        self.changes = []
        self.editor.changed.connect(lambda: self.changes.append(True))

    def tearDown(self):
        self.editor.close()
        self.editor.deleteLater()
        self.app.processEvents()

    def test_current_minute_edit_acknowledge_filter_and_confirm_deletion(self):
        window = self.editor
        window._set_time(self.wall)
        window.text.setPlainText("  准备明天的汇报\n带上笔记本  ")
        window.save_event.click()
        self.assertEqual(len(self.changes), 1)
        event = self.store.events[0]
        self.assertEqual(event.text, "准备明天的汇报\n带上笔记本")
        self.assertEqual(window.list.count(), 1)
        window.list.setCurrentRow(0)
        window.edit_button.click()
        self.assertEqual(window.text.toPlainText(), event.text)
        window.text.setPlainText("改到小会议室")
        window.save_event.click()
        self.assertEqual(self.store.events[0].id, event.id)
        self.assertEqual(self.store.events[0].text, "改到小会议室")
        self.store.acknowledge(self.store.due(self.wall)[0].key)
        window.refresh()
        self.assertEqual(window.list.count(), 0)
        window.list_filter.setCurrentIndex(1)
        window.list.setCurrentRow(0)
        self.assertTrue(window.remove_button.isEnabled())

        def choose_delete():
            box = self.app.activeModalWidget()
            self.assertIsInstance(box, QMessageBox)
            next(button for button in box.buttons() if button.text() == "删除").click()

        QTimer.singleShot(0, choose_delete)
        window.remove_button.click()
        self.assertEqual(list(self.store.events), [])
        self.assertEqual(len(self.changes), 3)

    def test_birthday_month_lengths_persistence_and_independent_previews(self):
        window = self.editor
        previews = []
        window.preview_requested.connect(previews.append)
        window.preview_event.click()
        window.tabs.setCurrentIndex(1)
        window.preview_user.click()
        window.preview_miku.click()
        self.assertEqual(previews, ["event", "user_birthday", "miku_birthday"])
        self.assertFalse(self.changes)
        window.month.setCurrentIndex(window.month.findData(1))
        window.day.setCurrentIndex(window.day.findData(31))
        window.month.setCurrentIndex(window.month.findData(2))
        self.assertEqual(window.day.currentData(), 0)
        self.assertEqual(window.day.findData(30), -1)
        window.save_birth.click()
        self.assertIsNone(self.store.birthday)
        window.day.setCurrentIndex(window.day.findData(29))
        window.save_birth.click()
        self.assertEqual(Agenda(Path(self.temp.name)).birthday, (2, 29))
        self.assertIn("平年", window.birthday_status.text())
        window.clear_birth.click()
        self.assertEqual(window.month.currentData(), 0)
        self.assertIsNone(self.store.birthday)
        self.assertEqual(len(self.changes), 2)

    def test_background_refresh_preserves_unsaved_drafts(self):
        window = self.editor
        window.text.setPlainText("还没填完的内容")
        window.month.setCurrentIndex(window.month.findData(8))
        window.day.setCurrentIndex(window.day.findData(31))
        self.store.add(self.wall, "刚刚到点的日程")
        self.store.acknowledge(self.store.due(self.wall)[0].key)
        window.refresh()
        self.assertEqual(window.text.toPlainText(), "还没填完的内容")
        self.assertEqual((window.month.currentData(), window.day.currentData()), (8, 31))

    def test_editing_a_past_confirmed_event_keeps_it_in_history(self):
        event = self.store.add(self.wall.replace(day=18), "饭后散步")
        self.store.acknowledge(event.key)
        window = self.editor
        window.list_filter.setCurrentIndex(1)
        window.list.setCurrentRow(0)
        window.edit_button.click()
        window.text.setPlainText("饭后去湖边散步")
        window.save_event.click()
        self.assertEqual(self.store.events[0].text, "饭后去湖边散步")
        self.assertTrue(self.store.events[0].acknowledged)
        self.assertEqual(window.list_filter.currentIndex(), 1)

    def test_reopening_an_empty_form_updates_its_expired_time(self):
        window = self.editor
        window.hide()
        self.wall = self.wall.replace(day=20, hour=7, minute=0)
        window.show()
        self.assertGreater(window._time_value(), self.wall)

    def test_unsaved_fields_are_retained_on_validation_and_io_failure(self):
        window = self.editor
        window.text.setPlainText("一个很长的标题" * 135)
        window._set_time(self.wall.replace(minute=27))
        window.save_event.click()
        self.assertIn("时间", window.status.text())
        window._set_time(self.wall)
        with patch.object(self.store, "add", side_effect=OSError("simulated failure")):
            window.save_event.click()
        self.assertIn("失败", window.status.text())
        self.assertTrue(window.text.toPlainText())
        self.assertFalse(self.changes)
        self.assertEqual(list(self.store.events), [])


if __name__ == "__main__":
    unittest.main()

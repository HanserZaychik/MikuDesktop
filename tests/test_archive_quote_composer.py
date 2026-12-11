"""Archive selections stay local and editable until a user sends the desktop draft."""
from datetime import datetime
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import main
from chat_quote import TARGET_TEXT_LIMIT
from qq_player_fixture import install_qq_fixtures


class ArchiveQuoteComposerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        install_qq_fixtures(self, main)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = SimpleNamespace(data_dir=self.root, offline=True, show_panel=False, smoke_test=True)
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 19, 12))
        self.addCleanup(self.dispose)
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.p = self.c.panel
        self.c.open_chat()
        self.quote = {"target": 2, "messages": [
            {"seq": 1, "role": "user", "time": "2026-11-09T20:00:00", "text": "在下雨。"},
            {"seq": 2, "role": "assistant", "time": "2026-11-09T20:01:00", "text": "晚一点再看星星。"},
            {"seq": 3, "role": "user", "time": "2026-11-09T20:02:00", "text": "好呀。"},
        ]}

    def dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_archive_to_draft_to_durable_turn_with_only_edited_excerpt(self):
        history = self.c.store.chat_history
        for row in self.quote["messages"]:
            history.append({k: v for k, v in row.items() if k != "seq"})
        original = history.context_messages(2)
        p = self.p
        p.input.setText("后来雨停了吗？")
        p.open_chat_archive()
        archive = p.archive_dialog
        archive.search_input.setText("星星")
        archive.search_input.returnPressed.emit()
        for _ in range(100):
            if archive.results.count():
                break
            QTest.qWait(10)
        self.assertEqual(archive.results.count(), 1)
        archive.results.itemActivated.emit(archive.results.item(0))
        QTest.mouseClick(archive.continue_button, Qt.LeftButton)
        self.assertFalse(archive.isVisible())
        self.assertEqual(p.input.text(), "后来雨停了吗？")
        self.assertEqual(p.quote_card.quote, self.quote)
        self.assertIn("晚一点再看星星。", p.quote_card.preview.toPlainText())
        self.assertIsNone(self.c.bridge.pending)
        QTest.mouseClick(p.quote_card.edit_button, Qt.LeftButton)
        editor = p.quote_card.editor
        editor.rows[0][1].setChecked(False)
        target = editor.rows[1][2]
        target.setPlainText("")
        self.assertFalse(editor.save_button.isEnabled())
        target.setPlainText("星" * (TARGET_TEXT_LIMIT + 1))
        self.assertFalse(editor.save_button.isEnabled())
        target.setPlainText("看星星 <星图> 🎵")
        QTest.mouseClick(editor.save_button, Qt.LeftButton)
        excerpt = p.quote_card.quote
        self.assertEqual([r["seq"] for r in excerpt["messages"]], [2, 3])
        self.assertIn("<星图>", p.quote_card.preview.toPlainText())
        self.assertIsNone(self.c.bridge.pending)
        self.assertEqual(history.context_messages(2), original)
        QTest.mouseClick(p.send_button, Qt.LeftButton)
        self.assertEqual(self.c.bridge.pending["text"], "后来雨停了吗？")
        self.assertEqual(self.c.bridge.pending["archive_quote"], excerpt)
        self.assertIsNone(p.quote_card.quote)
        self.assertEqual(p.input.text(), "")
        restored = main.Store(self.root).records
        self.assertEqual(len(restored), 4)
        self.assertEqual(restored[-1]["archive_quote"], excerpt)
        self.assertIn("引用 2026-11-09 · Miku：看星星 <星图>", p.transcript.toPlainText())
        for i in range(30):
            self.c.store.append("assistant", f"接下来的消息 {i + 1}")
        p.open_chat_archive()
        self.assertEqual(len(self.c.store.records), 30)
        self.assertEqual(history.archive_count, 4)
        self.assertEqual(history.archive_page()[-1]["archive_quote"], excerpt)
        self.assertIn("引用 2026-11-09 · Miku：看星星 <星图>", archive.transcript.toPlainText())

    def test_clear_cancel_and_local_save_failure_keep_the_companion_draft(self):
        p = self.p
        p.stage_archive_quote(self.quote)
        p.send()
        self.assertFalse(self.c.bridge.busy)
        p.input.setText("下一句")
        p.quote_card.edit()
        editor = p.quote_card.editor
        editor.rows[1][2].setPlainText("这次不保存")
        editor.reject()
        self.assertEqual(p.quote_card.quote, self.quote)
        with patch.object(self.c.store.chat_history, "append", side_effect=OSError("test")):
            p.send()
        self.assertFalse(self.c.bridge.busy)
        self.assertEqual((p.input.text(), p.quote_card.quote), ("下一句", self.quote))
        QTest.mouseClick(p.quote_card.remove_button, Qt.LeftButton)
        self.assertFalse(p.quote_card.isVisible())
        p.send()
        self.assertEqual(self.c.bridge.pending["text"], "下一句")
        self.assertNotIn("archive_quote", self.c.bridge.pending)
        self.assertNotIn("archive_quote", self.c.store.records[-1])

    def test_failure_retry_keeps_newer_draft_and_does_not_duplicate_the_message(self):
        p = self.p
        p.stage_archive_quote(self.quote)
        p.input.setText("只发这一条")
        p.send()
        first = self.c.bridge.pending.copy()
        alternative = dict(self.quote, target=3)
        p.stage_archive_quote(alternative)
        p.input.setText("另一条草稿")
        self.c.bridge.timeout()
        self.assertTrue(p.retry_quote_button.isVisible())
        QTest.mouseClick(p.retry_quote_button, Qt.LeftButton)
        second = self.c.bridge.pending
        self.assertGreater(second["id"], first["id"])
        self.assertEqual((second["text"], second["archive_quote"]), (first["text"], first["archive_quote"]))
        self.assertEqual(len(self.c.store.records), 1)
        self.assertEqual((p.input.text(), p.quote_card.quote["target"]), ("另一条草稿", 3))
        self.c.bridge.complete({"ok": True, "text": "当然记得", "kind": "chat"})
        self.assertFalse(p.retry_quote_button.isVisible())

    def test_mode_change_preserves_unsent_draft_and_interrupted_turn(self):
        p = self.p
        p.stage_archive_quote(self.quote)
        p.input.setText("等她醒来再问")
        with patch.object(self.c.pet, "prepare_activity"):
            self.c.set_mode("sleep")
            p.send()
            self.assertIsNone(self.c.bridge.pending)
            self.c.set_mode("normal")
            self.c.open_chat()
            self.assertEqual((p.input.text(), p.quote_card.quote), ("等她醒来再问", self.quote))
            p.send()
            self.c.set_mode("sleep")
            self.assertFalse(self.c.bridge.busy)
            self.c.set_mode("normal")
            self.c.open_chat()
            self.assertTrue(p.retry_quote_button.isVisible())
            p.retry_quote_button.click()
            self.assertEqual(self.c.bridge.pending["archive_quote"], self.quote)
            self.assertEqual(len(self.c.store.records), 1)

    def test_archive_selection_during_sleep_explains_where_the_draft_is_saved(self):
        p = self.p
        p.open_chat_archive()
        with patch.object(self.c.pet, "prepare_activity"):
            self.c.set_mode("sleep")
            p.archive_dialog.continue_requested.emit(self.quote)
            self.assertEqual(p.quote_card.quote, self.quote)
            self.assertTrue(p.archive_dialog.isVisible())
            self.assertIn("引用已暂存", p.archive_dialog.archive_status.text())
            self.assertIsNone(self.c.bridge.pending)
            p.archive_dialog.close()
            self.c.set_mode("normal")
            self.c.open_chat()
            self.assertTrue(p.quote_card.isVisible())

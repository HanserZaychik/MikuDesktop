"""Exercise the daily sleep interval with real Qt actions and independent wall/playback clocks."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

import main
from qq_player_fixture import install_qq_fixtures
from sleep_transition import BEDTIME_SECONDS, WAKE_SECONDS


class SleepScheduleUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.profile = self.enterContext(tempfile.TemporaryDirectory())
        (Path(self.profile) / "settings.json").write_text(json.dumps({
            "voice": False, "proactive": False, "roam": False, "quiet_hours": None,
        }), encoding="utf8")
        self.wall = datetime(2026, 12, 31, 23, 59, 40)
        self.uptime = 100.
        self.live = set()
        self.clock = self.enterContext(patch.object(main, "datetime", wraps=datetime))
        self.clock.now.side_effect = lambda: self.wall
        self.enterContext(patch.object(main.time, "monotonic", side_effect=lambda: self.uptime))
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.monitor, self.playlist = install_qq_fixtures(self, main)

    def launch(self):
        ctrl = main.Controller(self.app, SimpleNamespace(data_dir=self.profile, offline=True,
                                                         smoke_test=True, show_panel=False),
                               local_now=lambda: self.wall)
        ctrl.tick_timer.stop()
        ctrl.pet.timer.stop()
        self.live.add(ctrl)
        self.addCleanup(self.close, ctrl)
        return ctrl

    def close(self, ctrl):
        if ctrl not in self.live:
            return
        self.live.remove(ctrl)
        ctrl.shutdown()
        self.app.removeNativeEventFilter(ctrl.hotkey)
        for widget in (ctrl.pet.bubble, ctrl.pet, ctrl.menu, ctrl.panel):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        ctrl.deleteLater()
        self.app.processEvents()

    def advance(self, ctrl, seconds):
        self.wall += timedelta(seconds=seconds)
        self.uptime += seconds
        ctrl.tick()
        ctrl.pet.animate()

    def test_music_observer_sleeps_resumes_and_accepts_manual_song_request(self):
        ctrl = self.launch()
        ctrl.args.smoke_test = False  # use the fixture observer without starting a real player
        ctrl.sync_qq_observer()
        self.monitor.start.assert_called_once()
        self.advance(ctrl, 20)
        self.monitor.stop.assert_called_once()
        self.advance(ctrl, 15)
        self.assertFalse(ctrl.qq_observing)
        ctrl.set_mode("sing")
        self.assertTrue(ctrl.qq_observing)
        self.playlist.finished.emit(False, "测试")
        self.assertFalse(ctrl.qq_observing)
        self.assertEqual(self.monitor.stop.call_count, 2)
        self.wall = datetime(2027, 1, 1, 8)
        ctrl.tick()
        self.assertFalse(ctrl.qq_observing)
        self.advance(ctrl, WAKE_SECONDS+.1)
        self.assertTrue(ctrl.qq_observing)
        self.assertEqual(self.monitor.start.call_count, 3)

    def test_midnight_puts_the_singer_to_bed_and_manual_wake_lasts_for_one_night(self):
        ctrl = self.launch()
        ctrl.mode_actions["sing"].trigger()
        self.playlist.finished.emit(True, "")
        self.monitor.report("playing")
        self.assertTrue(ctrl.mode_actions["sing"].isChecked())
        self.playlist.start.assert_called_once()
        self.advance(ctrl, 20)
        self.assertEqual(ctrl.active_mode, "sleep")
        self.assertFalse(ctrl.chat_action.isEnabled())
        self.assertFalse(ctrl.picker_action.isEnabled())
        ctrl.mode_actions["normal"].trigger()
        self.advance(ctrl, 60)
        self.assertEqual(ctrl.active_mode, "normal")
        self.assertTrue(ctrl.chat_action.isEnabled())
        self.playlist.start.assert_called_once()
        self.advance(ctrl, 8*3600)
        self.advance(ctrl, 16*3600)
        self.assertEqual(ctrl.active_mode, "sleep")
        self.assertTrue(ctrl.mode_actions["sleep"].isChecked())
        self.assertFalse(ctrl.pet.rendered.isNull())

    def test_manually_returning_to_bed_rejoins_morning_wakeup(self):
        self.wall = datetime(2027, 1, 1, 6)
        ctrl = self.launch()
        self.monitor.report("playing")
        self.assertEqual(ctrl.active_mode, "sleep")
        self.playlist.start.assert_not_called()
        ctrl.mode_actions["sing"].trigger()
        self.assertEqual(ctrl.active_mode, "sleep")
        self.assertIsNone(ctrl.store.settings["sleep_override_date"])
        self.playlist.finished.emit(True, "")
        self.advance(ctrl, 60)
        self.assertEqual(ctrl.active_mode, "sing")
        self.assertEqual(ctrl.store.settings["sleep_override_date"], "2027-01-01")
        ctrl.mode_actions["sleep"].trigger()
        self.advance(ctrl, 60)
        self.assertEqual(ctrl.active_mode, "sleep")
        self.assertEqual(ctrl.store.settings["sleep_date"], "2027-01-01")
        self.advance(ctrl, 2*3600-120-.25)
        self.advance(ctrl, .25)
        self.assertEqual(ctrl.transition_kind, "wake")
        self.advance(ctrl, WAKE_SECONDS+.02)
        self.assertEqual(ctrl.active_mode, "normal")

    def test_rubs_before_midnight_and_stretches_at_eight_before_chatting(self):
        ctrl = self.launch()
        midnight = datetime(2027, 1, 1)
        lead = (midnight-self.wall).total_seconds()-BEDTIME_SECONDS
        self.advance(ctrl, lead-.25)
        self.assertIsNone(ctrl.transition_kind)
        self.assertTrue(ctrl.chat_action.isEnabled())
        self.advance(ctrl, .30)
        self.assertEqual(ctrl.transition_kind, "bedtime")
        self.assertFalse(ctrl.chat_action.isEnabled())
        first = ctrl.pet.rendered.copy()
        self.advance(ctrl, BEDTIME_SECONDS*.52)
        self.assertEqual(ctrl.transition_kind, "bedtime")
        self.assertNotEqual(ctrl.pet.rendered, first)
        self.advance(ctrl, (midnight-self.wall).total_seconds())
        self.assertIsNone(ctrl.transition_kind)
        self.assertEqual(ctrl.active_mode, "sleep")
        self.assertEqual(ctrl.store.settings["sleep_date"], "2027-01-01")
        self.advance(ctrl, 8*3600-.1)
        self.assertIsNone(ctrl.transition_kind)
        self.advance(ctrl, .1)
        self.assertEqual(ctrl.transition_kind, "wake")
        self.assertFalse(ctrl.chat_action.isEnabled())
        ctrl.open_chat()
        self.assertFalse(ctrl.panel.isVisible())
        self.advance(ctrl, WAKE_SECONDS*.55)
        self.assertEqual(ctrl.transition_kind, "wake")
        self.advance(ctrl, WAKE_SECONDS*.45+.03)
        self.assertIsNone(ctrl.transition_kind)
        self.assertEqual(ctrl.active_mode, "normal")
        self.assertTrue(ctrl.chat_action.isEnabled())
        self.assertEqual(ctrl.desktop_snapshot()["recent_events"], [{"event": "wake", "minutes_ago": 0}])

    def test_inflight_reply_and_draft_at_bedtime(self):
        ctrl = self.launch()
        ctrl.open_chat()
        ctrl.chat("测试")
        request = ctrl.bridge.pending["id"]
        ctrl.panel.input.setText("没发的草稿")
        self.assertTrue(ctrl.bridge.busy)
        self.advance(ctrl, 20)
        self.assertFalse(ctrl.bridge.busy)
        ctrl.reply({"id": request, "kind": "chat", "ok": True, "text": "过期回复"})
        self.assertFalse(ctrl.panel.isVisible())
        self.assertFalse(ctrl.pet.bubble.isVisible())
        self.assertEqual(ctrl.panel.input.text(), "没发的草稿")
        self.assertEqual([r["text"] for r in ctrl.store.records], ["测试"])

    def test_night_launch_and_reopen_after_eight_clear_scheduled_sleep(self):
        self.wall = datetime(2027, 1, 1, 2, 14)
        settings_path = Path(self.profile) / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf8"))
        settings["active_mode"] = "sing"
        settings_path.write_text(json.dumps(settings), encoding="utf8")
        ctrl = self.launch()
        self.assertEqual(ctrl.active_mode, "sleep")
        self.assertIsNone(ctrl.transition_kind)
        self.assertFalse(ctrl.chat_action.isEnabled())
        self.assertTrue(ctrl.mode_actions["sleep"].isChecked())
        self.playlist.start.assert_not_called()
        # A real shutdown followed by a fresh Controller reads the persisted
        # mode and night ownership, with no callback from the old process.
        self.close(ctrl)
        self.wall = datetime(2027, 1, 2, 9, 14)
        reopened = self.launch()
        self.advance(reopened, 15)
        self.assertEqual(reopened.active_mode, "normal")
        self.assertTrue(reopened.mode_actions["normal"].isChecked())
        self.assertTrue(reopened.chat_action.isEnabled())
        reopened.mode_actions["sleep"].trigger()
        self.advance(reopened, 1800)
        self.assertEqual(reopened.active_mode, "sleep")
        self.assertTrue(reopened.mode_actions["sleep"].isChecked())

    def test_lock_and_quiet_mode_do_not_delay_the_wall_clock_schedule(self):
        ctrl = self.launch()
        ctrl.toggle_pause()
        with patch.object(main.native, "desktop_locked", return_value=True):
            self.advance(ctrl, 20)
            self.assertFalse(ctrl.pet.isVisible())
            self.assertEqual(ctrl.active_mode, "sleep")
            self.assertTrue(ctrl.paused)
            self.advance(ctrl, 8 * 3600)
            self.assertFalse(ctrl.pet.isVisible())
            self.assertEqual(ctrl.active_mode, "normal")
        ctrl.toggle_pause()
        self.advance(ctrl, 15)
        self.assertTrue(ctrl.pet.isVisible())
        self.assertTrue(ctrl.chat_action.isEnabled())
        self.playlist.start.assert_not_called()

    def test_resuming_after_an_entire_skipped_night_preserves_daily_mode(self):
        ctrl = self.launch()
        # During suspend the Qt timers never see the two boundaries.
        self.advance(ctrl, 9*3600)
        self.assertEqual(ctrl.active_mode, "normal")
        self.assertIsNone(ctrl.transition_kind)
        self.assertIsNone(ctrl.store.settings["sleep_date"])
        self.assertTrue(ctrl.chat_action.isEnabled())


if __name__ == "__main__":
    unittest.main()

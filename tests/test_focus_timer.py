import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication
from focus_timer import FocusDialog, Pomodoro


class FocusTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.now = 100.
        self.clock = Pomodoro(clock=lambda: self.now)

    def test_open_configure_close_and_reopen_running_dialog(self):
        dialog = FocusDialog(self.clock)
        self.addCleanup(dialog.close)
        dialog.present()
        self.assertEqual(self.clock.phase, "idle")
        dialog.focus_minutes.setValue(42)
        self.assertEqual(dialog.time_label.text(), "42:00")
        dialog.primary.click()
        self.assertEqual(self.clock.remaining_seconds, 42*60)
        dialog.close()
        self.now += 82
        dialog.present()
        self.assertEqual(dialog.time_label.text(), "40:38")
        self.assertTrue(self.clock.running)
        dialog.stop_button.click()
        self.assertTrue(dialog.focus_minutes.isVisible())
        self.assertFalse(self.clock.running)

    def test_pause_resume_preserves_subsecond_deadline_and_stop_resets(self):
        timer = self.clock
        timer.start()
        self.now += 1498.6
        self.assertTrue(timer.pause())
        self.assertTrue(timer.paused)
        self.now += 5000
        self.assertEqual(timer.remaining_seconds, 2)
        self.assertFalse(timer.pause())
        timer.resume()
        self.now += 1.41
        timer.tick()
        self.assertEqual(timer.completed_focus, 1)
        self.assertTrue(timer.waiting)
        timer.stop()
        self.assertEqual((timer.phase,timer.completed_focus),("idle",0))

    def test_next_round_minutes_edit_keeps_completed_rounds_and_original_deadline(self):
        dialog = FocusDialog(self.clock)
        self.addCleanup(dialog.close)
        dialog.present()
        dialog.focus_minutes.setValue(1)
        dialog.primary.click()
        self.now += 60
        self.clock.tick()
        dialog.primary.click()
        self.assertEqual(self.clock.phase, "short_break")
        self.assertFalse(self.clock.start(focus_minutes=17))
        self.assertEqual(self.clock.remaining_seconds, 300)
        self.now += 300
        self.clock.tick()
        self.assertTrue(dialog.focus_minutes.isVisible())
        self.assertFalse(dialog.short_break_minutes.isVisible())
        dialog.focus_minutes.setValue(17)
        self.assertEqual(dialog.time_label.text(), "17:00")
        dialog.primary.click()
        self.assertEqual((self.clock.remaining_seconds,self.clock.completed_focus,self.clock.round_number),
                         (17*60,1,2))

    def test_standby_completes_just_one_phase_and_four_rounds_unlock_long_break(self):
        timer = self.clock
        results = []
        timer.elapsed.connect(results.append)
        timer.configure(focus_minutes=2, short_break_minutes=1, long_break_minutes=6)
        timer.start()
        for i in range(1,5):
            self.assertEqual(timer.round_number,i)
            self.now += 90000
            timer.tick()
            timer.tick()
            self.assertTrue(timer.waiting)
            self.assertFalse(timer.running)
            self.assertEqual(timer.remaining_seconds,0)
            self.assertEqual(results.count("focus"),i)
            self.assertEqual(timer.next_phase,"long_break" if i == 4 else "short_break")
            timer.start()
            self.assertEqual(timer.remaining_seconds,360 if i == 4 else 60)
            self.now += timer.remaining_seconds
            timer.tick()
            self.assertTrue(timer.waiting)
            timer.start()
        self.assertEqual(timer.phase,"focus")
        self.assertEqual(timer.round_number,5)

    def test_skipping_a_focus_period_does_not_credit_an_unfinished_round(self):
        timer = self.clock
        self.assertFalse(timer.skip())
        timer.start()
        timer.pause()
        timer.skip()
        self.assertEqual(timer.phase,"short_break")
        self.assertTrue(timer.running)
        self.assertEqual(timer.completed_focus,0)
        timer.skip()
        self.assertTrue(timer.waiting)
        self.assertFalse(timer.running)
        self.assertFalse(timer.skip())
        timer.start(focus_minutes=7)
        self.assertEqual(timer.phase,"focus")
        self.assertEqual(timer.remaining_seconds, 7*60)
        self.assertEqual(timer.round_number,1)

    def test_ending_short_or_long_rest_early_waits_for_an_explicit_duration_and_start(self):
        for rounds, expected_break in ((1, "short_break"), (4, "long_break")):
            with self.subTest(phase=expected_break):
                timer = Pomodoro(clock=lambda: self.now)
                dialog = FocusDialog(timer)
                self.addCleanup(dialog.close)
                dialog.present()
                dialog.focus_minutes.setValue(1)
                dialog.primary.click()
                for i in range(1, rounds+1):
                    self.now += 60
                    timer.tick()
                    dialog.primary.click()
                    if i < rounds:
                        self.now += timer.remaining_seconds
                        timer.tick()
                        dialog.primary.click()
                self.assertEqual(timer.phase, expected_break)
                if rounds == 4:
                    dialog.primary.click()
                    self.assertTrue(timer.paused)
                notifications = []
                timer.elapsed.connect(notifications.append)
                self.assertEqual(dialog.skip_button.text(), "提前结束休息")
                dialog.skip_button.click()
                self.assertTrue(timer.waiting)
                self.assertEqual(timer.remaining_seconds, 0)
                self.assertFalse(timer.running)
                self.assertTrue(dialog.focus_minutes.isVisible())
                self.assertFalse(dialog.skip_button.isVisible())
                self.assertEqual(dialog.primary.text(), "开始下一轮专注")
                self.assertEqual(timer.completed_focus, rounds)
                dialog.focus_minutes.setValue(13)
                dialog.close()
                self.now += 2400
                dialog.present()
                self.assertEqual(dialog.time_label.text(), "13:00")
                self.assertTrue(timer.waiting)
                self.assertEqual(notifications, [])
                dialog.primary.click()
                self.assertEqual((timer.phase, timer.remaining_seconds, timer.round_number), ("focus", 780, rounds+1))
                self.assertEqual(timer.completed_focus, rounds)

    def test_late_skip_click_does_not_start_another_phase_or_double_notify(self):
        timer = self.clock
        notifications = []
        timer.elapsed.connect(notifications.append)
        timer.start(focus_minutes=1)
        self.now += 60
        self.assertFalse(timer.skip())
        self.assertTrue(timer.waiting)
        self.assertEqual(timer.completed_focus, 1)
        timer.start()
        self.now += 300
        self.assertFalse(timer.skip())
        timer.tick()
        self.assertTrue(timer.waiting)
        self.assertFalse(timer.running)
        self.assertEqual(notifications, ["focus", "short_break"])
        self.assertTrue(timer.start(focus_minutes=19))
        self.assertEqual(timer.remaining_seconds, 19*60)

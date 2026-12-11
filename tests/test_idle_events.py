"""Exercise the full idle wait, actual Qt inputs and action selection."""
from datetime import datetime
import os
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from companion import ActionDirector, IDLE_CHOREOGRAPHY
from idle_events import IdleGestureSchedule
import main
from qq_player_fixture import install_qq_fixtures


class IdleTimingTests(unittest.TestCase):
    def test_one_draw_per_opportunity_and_minimum_time_after_a_success(self):
        rng = Mock()
        rng.uniform.return_value = 68
        rng.random.side_effect = [.50, .49, .20]
        plan = IdleGestureSchedule(0, rng)
        for t in (0, 30, 74.999, 75, 75.01, 120, 142.99):
            self.assertFalse(plan.due(t, available=True))
        self.assertEqual(rng.random.call_count, 1)
        self.assertTrue(plan.due(143, available=True))
        plan.started(143)
        for t in (175, 240, 292.99):
            self.assertFalse(plan.due(t, available=True))
        self.assertTrue(plan.due(293, available=True))
        self.assertEqual(rng.random.call_count, 3)

    def test_suspend_and_unavailable_time_do_not_generate_catch_up_gestures(self):
        rng = Mock()
        rng.uniform.return_value = 80
        rng.random.return_value = .1
        plan = IdleGestureSchedule(0, rng)
        self.assertFalse(plan.due(650, available=True))
        self.assertFalse(plan.due(720, available=False))
        self.assertFalse(plan.due(794.99, available=True))
        self.assertTrue(plan.due(795, available=True))
        rng.random.assert_called_once()

    def test_short_everyday_gestures_keep_the_last_two_long_choices_in_memory(self):
        director = ActionDirector(random.Random(39))
        recent = []
        for _ in range(60):
            action = director.next_idle_choreography()
            self.assertNotIn(action, recent[-2:])
            recent.append(action)
            director.remember(action)
            for short in ("greet", "stretch", "nod", "bow"):
                director.remember(short)
        self.assertEqual(set(recent), set(IDLE_CHOREOGRAPHY))


class DesktopIdleIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.enterContext(patch.object(main.native, "idle_seconds", return_value=0))
        self.clock = self.enterContext(patch.object(main.time, "monotonic", return_value=1000.))
        self.monitor, _ = install_qq_fixtures(self, main)
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.c = main.Controller(self.app, SimpleNamespace(data_dir=Path(directory), offline=True,
                                 smoke_test=True, show_panel=False), local_now=lambda: datetime(2026, 5, 19, 13))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.c.engine.set_settings(proactive=False)
        self.c.pet.next_pose = self.c.pet.next_move = float("inf")
        self.rng = Mock()
        self.rng.random.return_value = .1
        self.rng.uniform.return_value = 70
        self.c.idle_schedule = IdleGestureSchedule(1000, self.rng)
        self.addCleanup(self.dispose)

    def dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def tick(self, t):
        self.clock.return_value = 1000.+t
        self.c.tick()

    def test_local_input_restarts_wait_and_a_real_head_touch_interrupts_ongoing_art(self):
        c, pet = self.c, self.c.pet
        self.tick(68)
        c.open_chat()
        QTest.keyClicks(c.panel.input, "m")
        c.panel.hide()
        self.tick(142.99)
        self.rng.random.assert_not_called()
        self.tick(143)
        self.assertIn(pet.pending_action, IDLE_CHOREOGRAPHY)
        self.assertTrue(pet.auto_choreography)
        for _ in range(18):
            self.clock.return_value += .033
            pet.animate()
        self.assertTrue(pet.motion.idle_choreography_active)
        self.assertFalse(pet.rendered.isNull())
        self.assertFalse(pet.bubble.isVisible())
        self.assertEqual(c.store.records, [])
        head = QPoint(pet.width()//2, pet.width()//3)
        QTest.mouseClick(pet, Qt.LeftButton, pos=head)
        self.assertFalse(pet.motion.idle_choreography_active)
        self.assertFalse(pet.auto_choreography)
        pet.finish_head_taps()
        self.assertEqual(pet.pending_action, "headpat")

    def test_a_pending_gesture_never_reappears_when_the_pet_is_unhidden(self):
        c, pet = self.c, self.c.pet
        self.tick(75)
        self.assertIn(pet.pending_action, IDLE_CHOREOGRAPHY)
        c.set_hidden(True)
        c.set_hidden(False)
        self.assertEqual(pet.pending_action, "none")
        pet.animate()
        self.assertFalse(pet.motion.idle_choreography_active)
        # Also exercise the original short-gesture queue across hide/show.
        self.assertTrue(pet.perform_action("greet"))
        c.set_hidden(True)
        c.set_hidden(False)
        self.assertEqual(pet.pending_action, "none")

    def test_lock_midway_through_a_pinwheel_does_not_show_it_on_unlock(self):
        c, pet = self.c, self.c.pet
        with patch.object(pet.director, "next_idle_choreography", return_value="blow_pinwheel"):
            self.tick(75)
        for _ in range(44):
            self.clock.return_value += .033
            pet.animate()
        self.assertGreater(pet.pose.idle_visibility, .5)
        with patch.object(main.native, "desktop_locked", return_value=True):
            c.tick()
            self.assertFalse(pet.isVisible())
        self.assertEqual(pet.pose.idle_visibility, 0)
        self.assertTrue(pet.rendered.isNull())
        c.tick()
        self.clock.return_value += .033
        pet.animate()
        self.assertTrue(pet.isVisible())
        self.assertEqual(pet.pose.idle_visibility, 0)

    def test_conversation_gaps_stop_walking_and_prevent_random_actions(self):
        c, pet = self.c, self.c.pet
        c.delivery.parts = [{"type": "text", "text": "下一句"}]
        c.delivery.index = 0
        self.assertTrue(c.delivery.active)
        self.assertFalse(c.delivery.timer.isActive())
        self.assertFalse(pet.bubble.isVisible())
        pet.next_pose = pet.next_move = 0
        pet.target_x = pet.world_x-100
        self.tick(75)
        pet.animate()
        self.assertIsNone(pet.target_x)
        self.assertEqual(list(pet.director.recent), [])
        self.rng.random.assert_not_called()
        c.delivery.cancel()
        self.tick(149.99)
        self.rng.random.assert_not_called()
        self.tick(150)
        self.assertIn(pet.pending_action, IDLE_CHOREOGRAPHY)

    def test_daytime_cuddle_wins_a_shared_opportunity(self):
        c = self.c
        self.tick(60)
        with patch.object(c.fufu_schedule, "due", return_value=True):
            self.tick(75)
        self.assertEqual(c.pet.pending_action, "hug_fufu")
        self.rng.random.assert_not_called()

    def test_closing_down_other_modes_and_weather_releases_the_idle_art(self):
        c, pet = self.c, self.c.pet
        self.tick(75)
        pet.animate()
        c.ambience.season = "rain"
        self.tick(76)
        self.assertFalse(pet.auto_choreography)
        self.assertFalse(pet.motion.idle_choreography_active)
        c.ambience.season = ""
        for blocked in ("sleep", "focus", "song"):
            with self.subTest(mode=blocked):
                if blocked == "sleep":
                    c.set_mode("sleep")
                elif blocked == "focus":
                    c.pomodoro.start()
                else:
                    self.monitor.report("playing")
                self.clock.return_value += 80
                c.tick()
                self.assertNotIn(pet.pending_action, IDLE_CHOREOGRAPHY)
                self.assertFalse(c.choreography_available(self.clock.return_value))
                if blocked == "focus":
                    c.pomodoro.stop()
                else:
                    c.set_mode("normal")
        self.assertEqual(self.rng.random.call_count, 1)

    def test_new_buttons_drive_desktop_and_preview_with_auto_gestures_off(self):
        c, pet = self.c, self.c.pet
        c.store.settings["idle_gestures"] = False
        c.open_action_picker()
        picker_buttons = {b.text(): b for b in c.action_picker.findChildren(QPushButton)}
        c.open_motion_preview()
        buttons = {b.text(): b for b in c.motion_preview.findChildren(QPushButton)}
        c.motion_preview.stage.timer.stop()
        for key, label in IDLE_CHOREOGRAPHY.items():
            with self.subTest(action=key):
                QTest.mouseClick(picker_buttons[label], Qt.LeftButton)
                self.assertEqual(pet.pending_action, key)
                self.clock.return_value += .04
                pet.animate()
                self.assertTrue(pet.motion.idle_choreography_active)
                self.assertFalse(pet.auto_choreography)
                QTest.mouseClick(buttons[label], Qt.LeftButton)
                self.assertEqual(c.motion_preview.stage.action, key)

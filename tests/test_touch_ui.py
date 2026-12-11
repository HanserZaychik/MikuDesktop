"""Real Qt mouse sequences for local petting, carrying and double-click chat."""
import importlib.util
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import main


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's Qt virtual environment")
class TouchMouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.original_interval = cls.app.doubleClickInterval()
        cls.app.setDoubleClickInterval(100)

    @classmethod
    def tearDownClass(cls):
        cls.app.setDoubleClickInterval(cls.original_interval)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-touch-test-", dir=Path(__file__).parent)
        self.native_patch = patch.object(main.native, "IS_WINDOWS", False)
        self.native_patch.start()
        self.controller = main.Controller(self.app, SimpleNamespace(
            data_dir=Path(self.temp.name), offline=True, smoke_test=True, show_panel=False),
            local_now=lambda: main.datetime(2026, 11, 19, 12))
        c, pet = self.controller, self.controller.pet
        c.tick_timer.stop()
        pet.timer.stop()
        c.store.settings.update(roam=False, gaze_follow=False, idle_gestures=False,
                                proactive=False, voice=False)
        pet.next_pose = pet.next_move = float("inf")
        pet.rendered = pet.renderer.render(pet.width(), pet.pose, pet.devicePixelRatioF())
        self.head = QPoint(pet.width() // 2, round(pet.width()*.27))
        self.body = QPoint(pet.width() // 2, round(pet.width()*.60))
        self.action_patch = patch.object(pet, "perform_action", wraps=pet.perform_action)
        self.actions = self.action_patch.start()
        self.network_patch = patch.object(c.bridge, "send", return_value=False)
        self.network = self.network_patch.start()

    def tearDown(self):
        c = self.controller
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.action_patch.stop()
        self.network_patch.stop()
        self.native_patch.stop()
        self.temp.cleanup()
        self.network.assert_not_called()

    def action_names(self):
        return [call.args[0] for call in self.actions.call_args_list]

    def move_pressed_mouse(self, global_point):
        # QTest.mouseMove does not carry a reliable pressed-button mask on all
        # offscreen plugins. Send the actual Qt event through normal dispatch.
        pet = self.controller.pet
        event = QMouseEvent(QEvent.MouseMove, QPointF(pet.mapFromGlobal(global_point)),
                            QPointF(global_point), Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(pet, event)

    def advance_pet(self):
        pet = self.controller.pet
        pet.last_frame = time.monotonic()-.02
        pet.animate()

    def test_single_head_click_waits_for_double_click_window_then_plays_once(self):
        pet = self.controller.pet
        QTest.mouseClick(pet, Qt.LeftButton, pos=self.head)
        self.assertEqual(self.action_names(), [])
        QTest.qWait(self.app.doubleClickInterval() // 2)
        self.assertEqual(self.action_names(), [])
        QTest.qWait(self.app.doubleClickInterval()+30)
        self.assertEqual(self.action_names(), ["headpat"])
        self.assertEqual(pet.pending_action, "headpat")
        self.assertEqual([event["event"] for event in self.controller.desktop_snapshot()["recent_events"]], ["headpat"])
        with patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
            self.advance_pet()
            self.advance_pet()
            pulses = [call.kwargs.get("action") for call in update.call_args_list]
            self.assertEqual(pulses.count("headpat"), 1)
        QTest.qWait(self.app.doubleClickInterval()+30)
        self.assertEqual(self.action_names(), ["headpat"])

    def test_body_click_keeps_its_immediate_local_touch_response(self):
        pet = self.controller.pet
        with patch.object(pet.director, "choose", return_value="shy"):
            QTest.mouseClick(pet, Qt.LeftButton, pos=self.body)
        self.assertEqual(self.action_names(), ["shy"])
        self.assertEqual(pet.pending_action, "shy")
        QTest.qWait(self.app.doubleClickInterval()+30)
        self.assertEqual(self.action_names(), ["shy"])

    def test_drag_started_on_head_only_carries_and_release_reaches_motion(self):
        c, pet = self.controller, self.controller.pet
        start_position = QPoint(pet.pos())
        start_cursor = pet.mapToGlobal(self.head)
        QTest.mousePress(pet, Qt.LeftButton, pos=self.head)
        self.move_pressed_mouse(start_cursor+QPoint(30, 12))
        self.assertTrue(pet.dragging)
        self.assertNotEqual(pet.pos(), start_position)
        with patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
            self.advance_pet()
            self.assertTrue(update.call_args.kwargs["dragging"])
            self.assertEqual(update.call_args.kwargs["locomotion_speed"], 0)
            self.assertGreater(update.call_args.kwargs["carry_speed_y"], 0)
            self.move_pressed_mouse(start_cursor+QPoint(45, 12))
            self.advance_pet()
            self.assertGreater(update.call_args.kwargs["carry_speed"], 0)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
            self.assertFalse(pet.dragging)
            self.assertIsNone(pet.press)
            self.advance_pet()
            self.assertFalse(update.call_args.kwargs["dragging"])
            self.assertEqual(update.call_args.kwargs["carry_speed"], 0)
            self.assertEqual(update.call_args.kwargs["carry_speed_y"], 0)
            self.assertEqual(pet.velocity, 0)
            self.assertEqual(pet.world_x, float(pet.x()))
        QTest.qWait(self.app.doubleClickInterval()+30)
        self.assertEqual(self.action_names(), [])
        self.assertFalse(c.panel.isVisible())

    def test_small_pointer_jitter_is_still_one_head_click(self):
        pet = self.controller.pet
        cursor = pet.mapToGlobal(self.head)
        QTest.mousePress(pet, Qt.LeftButton, pos=self.head)
        self.move_pressed_mouse(cursor+QPoint(2, 2))  # Manhattan distance 4 < 5.
        self.assertFalse(pet.dragging)
        QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head+QPoint(2, 2))
        QTest.qWait(self.app.doubleClickInterval()+30)
        self.assertEqual(self.action_names(), ["headpat"])

    def test_head_double_click_opens_chat_and_cancels_deferred_headpat(self):
        c, pet = self.controller, self.controller.pet
        with patch.object(c, "open_chat", wraps=c.open_chat) as open_chat:
            # Qt delivers press/release, then double-click/release. Include the
            # final release so it cannot accidentally schedule a second pat.
            QTest.mouseClick(pet, Qt.LeftButton, pos=self.head)
            QTest.qWait(self.app.doubleClickInterval() // 4)
            QTest.mouseDClick(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
            open_chat.assert_not_called()
            QTest.qWait(self.app.doubleClickInterval()+30)
            open_chat.assert_called_once()
        self.assertTrue(c.panel.isVisible())
        self.assertEqual(self.action_names(), [])
        self.assertIsNone(pet.press)
        self.assertFalse(pet.dragging)

    def test_rapid_third_head_tap_turns_double_click_into_protest(self):
        c, pet = self.controller, self.controller.pet
        with patch.object(c, "open_chat") as chat:
            QTest.mouseClick(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseDClick(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseClick(pet, Qt.LeftButton, pos=self.head)
            self.assertGreaterEqual(pet.touch_mood.level(time.monotonic()), .7)
            QTest.mouseDClick(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
            QTest.qWait(self.app.doubleClickInterval()+30)
            self.assertGreaterEqual(pet.touch_mood.level(time.monotonic()), .87)
            self.assertEqual(len(pet.touch_mood.taps), 4)
            self.assertEqual(self.action_names(), [])
            chat.assert_not_called()

    def test_three_separate_headpats_protest_and_body_double_click_still_opens(self):
        c, pet = self.controller, self.controller.pet
        for _ in range(3):
            QTest.mouseClick(pet, Qt.LeftButton, pos=self.head)
            QTest.qWait(self.app.doubleClickInterval()+30)
        self.assertEqual(self.action_names(), ["headpat", "headpat"])
        self.assertGreaterEqual(pet.touch_mood.level(time.monotonic()), .7)
        self.assertIn("pat_pout", [event["event"] for event in c.desktop_snapshot()["recent_events"]])
        with patch.object(c, "open_chat") as chat:
            QTest.mouseDClick(pet, Qt.LeftButton, pos=self.body)
            chat.assert_called_once()

    def test_stationary_carry_grows_angry_then_settles_after_release(self):
        pet = self.controller.pet
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            QTest.mousePress(pet, Qt.LeftButton, pos=self.head)
            clock.return_value = 110
            self.assertEqual(pet.touch_mood.level(110), 0)
            self.move_pressed_mouse(pet.mapToGlobal(self.head)+QPoint(12, 0))
            with patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
                for now, minimum, maximum in [(113.25, 0, 0), (113.65, .2, .5), (117., 1., 1.)]:
                    clock.return_value = now
                    self.advance_pet()
                    self.assertTrue(update.call_args.kwargs["dragging"])
                    self.assertTrue(minimum <= update.call_args.kwargs["irritation"] <= maximum)
                QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
                self.assertEqual(pet.touch_mood.level(117.), 1.)
                self.assertEqual(self.controller.desktop_snapshot()["recent_events"], [{"event": "held_pout", "minutes_ago": 0}])
                self.assertTrue(0 < pet.touch_mood.level(122) < 1.)
                self.assertEqual(pet.touch_mood.level(123.5), 0.)
        self.assertEqual(len(pet.touch_mood.taps), 0)

    def test_hidden_or_lost_grab_cancels_gestures_and_pending_chat(self):
        c, pet = self.controller, self.controller.pet
        with patch.object(c, "open_chat") as chat:
            QTest.mouseClick(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseDClick(pet, Qt.LeftButton, pos=self.head)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
            pet.hide()
            QTest.qWait(self.app.doubleClickInterval()+30)
            chat.assert_not_called()
        pet.show()
        QTest.mousePress(pet, Qt.LeftButton, pos=self.body)
        self.move_pressed_mouse(pet.mapToGlobal(self.body)+QPoint(12, 0))
        self.assertTrue(pet.dragging)
        QApplication.sendEvent(pet, QEvent(QEvent.UngrabMouse))
        self.assertFalse(pet.dragging)
        self.assertIsNone(pet.touch_mood.held_since)
        self.assertEqual(pet.touch_mood.level(time.monotonic()+8), 0)

    def test_gentle_return_stroke_soothes_without_moving_or_adding_a_tap(self):
        c, pet = self.controller, self.controller.pet
        origin = pet.pos()
        with patch.object(main.time, "monotonic", return_value=700.) as clock:
            for t in (699., 699.3, 699.6):
                pet.touch_mood.pat(t)
            anchor = pet.mapToGlobal(self.head)
            QTest.mousePress(pet, Qt.LeftButton, pos=self.head)
            for dx in (5, 12, 20, 25, 19, 12, 4, -3):
                clock.return_value += .12
                self.move_pressed_mouse(anchor + QPoint(dx, 1))
            self.assertFalse(pet.dragging)
            self.assertEqual(pet.pos(), origin)
            self.assertEqual(pet.touch_mood.level(clock.return_value), 0)
            self.assertEqual(pet.comfort.kind, "soothed")
            QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)
            self.assertFalse(pet.head_tap_timer.isActive())
            self.assertEqual(len(pet.touch_mood.taps), 0)
            self.assertEqual(c.desktop_snapshot()["recent_events"][0]["event"], "soothed")
            clock.return_value += 1.4
            self.advance_pet()
            self.assertLess(pet.pose.head_angle, -4.4)
            self.assertGreater(pet.pose.touch_smile, .8)

    def test_an_angry_pet_can_still_be_picked_up_with_a_quick_head_drag(self):
        pet = self.controller.pet
        now = time.monotonic()
        for t in (now-.8, now-.5, now-.1):
            pet.touch_mood.pat(t)
        anchor = pet.mapToGlobal(self.head)
        QTest.mousePress(pet, Qt.LeftButton, pos=self.head)
        self.move_pressed_mouse(anchor+QPoint(38, 4))
        self.assertTrue(pet.dragging)
        self.assertIsNone(pet.comfort.kind)
        QTest.mouseRelease(pet, Qt.LeftButton, pos=self.head)

    def test_each_menu_gift_reaches_real_rig_and_never_marks_a_daytime_fufu_hug(self):
        c, pet = self.controller, self.controller.pet
        frames = []
        with patch.object(main.time, "monotonic", return_value=1200.) as clock:
            for action, kind in zip(c.gift_menu.actions(), main.GIFTS, strict=True):
                now = clock.return_value
                for t in (now-1, now-.6, now-.1):
                    pet.touch_mood.pat(t)
                action.trigger()
                self.assertEqual(pet.comfort.kind, kind)
                self.assertEqual(pet.touch_mood.level(now), 0)
                clock.return_value += 2.85
                self.advance_pet()
                self.assertGreater(pet.pose.fufu_lift, .95)
                self.assertGreater(pet.pose.touch_smile, .8)
                frames.append(pet.rendered.copy())
                events = [event["event"] for event in c.desktop_snapshot()["recent_events"]]
                self.assertIn(kind, events)
                self.assertNotIn("hug_fufu", events)
                clock.return_value += 4.
                self.advance_pet()
                self.assertIsNone(pet.comfort.kind)
            self.assertTrue(all(a != b for a, b in zip(frames, frames[1:])))
        c.set_mode("sleep")
        self.assertFalse(c.gift_menu.isEnabled())
        self.assertFalse(pet.receive_comfort("gift_candy"))

if __name__ == "__main__":
    unittest.main()

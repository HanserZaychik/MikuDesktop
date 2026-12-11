"""Scheduling boundaries, absence and suppression checks (no real time sleeps)."""
import math
import random
import unittest

from behavior import BehaviorEngine, TouchMood


class TouchMoodTests(unittest.TestCase):
    def test_third_tap_holds_a_visible_reaction_before_softening(self):
        mood = TouchMood()
        for stamp in (0, .8, 1.6):
            mood.pat(stamp)
        peak = mood.level(1.6)
        self.assertGreaterEqual(peak, .80)
        self.assertEqual(mood.level(2.5), peak)
        self.assertLess(mood.level(4.5), peak)
        self.assertGreater(mood.level(6.0), 0)
        self.assertEqual(mood.level(8.2), 0)

    def test_pat_window_expires_and_anger_extends_without_latching(self):
        mood = TouchMood()
        for stamp in (1, 3, 5.1):
            mood.pat(stamp)
        self.assertEqual(mood.level(5.1), 0)
        for stamp in (6, 6.5, 7):
            mood.pat(stamp)
        self.assertEqual(mood.level(7), 1)
        self.assertGreater(mood.level(9), 0)
        self.assertGreater(mood.level(11), 0)
        self.assertEqual(mood.level(13.5), 0)
        mood.pat(14)
        self.assertEqual(mood.level(14), 0)

    def test_release_updates_even_without_an_animation_frame(self):
        mood = TouchMood()
        mood.begin_drag(2)
        mood.end_drag(3)
        self.assertEqual(mood.level(3), 0)
        mood.begin_drag(5)
        self.assertEqual(mood.level(8.25), 0)
        mood.end_drag(12)
        self.assertEqual(mood.level(12), 1)
        self.assertTrue(0 < mood.level(16) < mood.level(15) < 1)
        mood.reset()
        self.assertEqual(mood.level(13), 0)


class BehaviorTests(unittest.TestCase):
    def engine(self, **settings):
        values = {"quiet_hours": None, "interval_min": 18, "interval_max": 18}
        values.update(settings)
        return BehaviorEngine(values, rng=random.Random(7))

    def advance(self, engine, start, end, **kwargs):
        events = []
        for now in range(start, end + 1):
            event = engine.tick(now, 0, 12, **kwargs)
            if event:
                events.append((now, event))
        return events

    def test_first_chat_waits_3_to_5_minutes_then_uses_interval(self):
        engine = self.engine()
        events = self.advance(engine, 0, 1500)
        self.assertEqual([event.kind for _, event in events], ["chat", "chat"])
        self.assertTrue(180 <= events[0][0] <= 300)
        self.assertEqual(events[1][0] - events[0][0], 1080)

    def test_return_requires_observed_absence_and_edge_is_consumed(self):
        engine = self.engine()
        self.assertIsNone(engine.tick(0, 0, 12))
        self.assertIsNone(engine.tick(1, 200, 12))
        event = engine.tick(2, 0, 12)
        self.assertEqual(event.kind, "return")
        self.assertIsNone(engine.tick(3, 200, 12))
        self.assertIsNone(engine.tick(4, 0, 12))
        # Waiting does not emit a stale return.
        events = self.advance(engine, 5, 310)
        self.assertFalse(events)

    def test_long_absence_is_silent_then_returns_once(self):
        engine = self.engine()
        for now in range(0, 900):
            self.assertIsNone(engine.tick(now, 1000 + now, 12))
        self.assertEqual(engine.tick(900, 0, 12).kind, "return")
        self.assertIsNone(engine.tick(901, 0, 12))

    def test_midnight_wrapping_and_end_exclusive_quiet_hours(self):
        engine = self.engine(quiet_hours=(23, 8))
        for hour in (23, 0, 5, 7):
            self.assertTrue(engine.is_quiet_hour(hour))
        for hour in (8, 12, 22):
            self.assertFalse(engine.is_quiet_hour(hour))
        engine.set_settings(quiet_hours=(8, 8))
        self.assertFalse(any(engine.is_quiet_hour(h) for h in range(24)))

    def test_all_hard_suppressions_cancel_backlogs(self):
        for flag in ("paused", "fullscreen", "chatting"):
            with self.subTest(flag=flag):
                engine = self.engine(break_after_minutes=1)
                for now in range(700):
                    self.assertIsNone(engine.tick(now, 0, 12, **{flag: True}))
                self.assertIsNone(engine.tick(700, 0, 12))
                # No queued chat, return or break appears as soon as focus ends.
                self.assertIsNone(engine.tick(701, 0, 12))

    def test_disabling_proactive_suppresses_every_event_kind(self):
        engine = self.engine(proactive=False, break_after_minutes=1)
        for now in range(1000):
            idle = 200 if now % 2 else 0
            self.assertIsNone(engine.tick(now, idle, 12))
        engine.set_settings(proactive=True)
        self.assertIsNone(engine.tick(1000, 0, 12))

    def test_break_counts_presence_and_resets_after_absence(self):
        engine = self.engine(break_after_minutes=2)
        self.assertFalse(self.advance(engine, 0, 100))
        engine.tick(101, 200, 12)
        self.assertEqual(engine.tick(102, 0, 12).kind, "return")
        events = self.advance(engine, 103, 404)
        self.assertEqual([(n, e.kind) for n, e in events], [(402, "break")])

    def test_zero_break_duration_disables_reminders(self):
        engine = self.engine(break_after_minutes=0)
        events = self.advance(engine, 0, 7200)
        self.assertTrue(events)
        self.assertTrue(all(event.kind == "chat" for _, event in events))
        engine.set_settings(break_after_minutes=50)
        self.assertIsNone(engine.tick(7201, 0, 12))

    def test_sleep_resume_and_clock_rollback_do_not_count_as_work(self):
        engine = self.engine(break_after_minutes=1)
        engine.tick(0, 0, 12)
        self.assertIsNone(engine.tick(10000, 0, 12))
        self.assertIsNone(engine.tick(1, 0, 12))
        self.assertEqual(engine._active_seconds, 0)
        self.assertIsNone(engine.tick(2, 0, 12))

    def test_invalid_sensor_readings_and_invalid_settings(self):
        engine = self.engine()
        for now, idle in ((math.nan, 0), (0, math.nan), (0, -1)):
            self.assertIsNone(engine.tick(now, idle, 12))
        for changes in ({"interval_min": 0}, {"interval_max": math.inf},
                        {"quiet_hours": (24, 8)}, {"unknown": True}):
            with self.assertRaises(ValueError):
                engine.set_settings(changes)


if __name__ == "__main__":
    unittest.main()

"""Greeting continuity and weighted repertoire behavior, without a GUI or cloud."""
from datetime import datetime, timedelta
import random
import unittest

from companion import ACTION_LABELS, ActionDirector, startup_message
from motion import MotionEngine


class CompanionTests(unittest.TestCase):
    def test_first_visit_is_once_and_established_user_gets_no_introduction(self):
        now = datetime(2026, 11, 17, 14)
        first, state = startup_message(now, {}, rng=random.Random(3))
        self.assertIn("你好", first)
        following, _ = startup_message(now+timedelta(days=1), state, rng=random.Random(3))
        established, _ = startup_message(now, {}, established=True, rng=random.Random(3))
        self.assertNotEqual(first, following)
        self.assertNotEqual(first, established)
        for text in (first, following, established):
            self.assertNotIn("搬到", text)
            self.assertNotIn("桌面", text)

    def test_restart_cooldown_preserves_state_and_later_greeting_does_not_repeat(self):
        now = datetime(2026, 11, 17, 14)
        first, state = startup_message(now, {}, established=True, rng=random.Random(4))
        quiet, unchanged = startup_message(now+timedelta(minutes=29), state, True)
        self.assertIsNone(quiet)
        self.assertEqual(unchanged, state)
        next_text, next_state = startup_message(now+timedelta(minutes=31), state, True, random.Random(4))
        self.assertNotEqual(next_text, first)
        self.assertNotEqual(next_state["last_greeting_at"], state["last_greeting_at"])
        self.assertEqual(state["last_greeting_text"], first)

    def test_invalid_greeting_timestamp_recovers_and_clock_rollback_stays_quiet(self):
        now = datetime(2026, 11, 17, 14)
        for value in (None, "not a timestamp", [], 123):
            with self.subTest(value=value):
                text, state = startup_message(now, {"last_greeting_at": value}, True)
                self.assertTrue(text)
                self.assertEqual(state["last_greeting_at"], now.isoformat(timespec="seconds"))
        text, _ = startup_message(now, {"last_greeting_at": (now+timedelta(hours=1)).isoformat()}, True)
        self.assertIsNone(text)

    def test_recent_actions_are_not_repeated_and_context_limits_the_pool(self):
        for context, pool in ActionDirector.POOLS.items():
            director = ActionDirector(random.Random(7))
            for _ in range(100):
                recent = list(director.recent)
                action = director.choose(context)
                self.assertIn(action, pool)
                self.assertNotIn(action, recent)
        self.assertEqual(set(ACTION_LABELS), set(MotionEngine.ACTION_DURATIONS) | {"blink"})

    def test_unplayed_selection_does_not_pollute_recent_actions(self):
        director = ActionDirector(random.Random(3))
        director.remember("greet")
        action = director.choose("touch", remember=False)
        self.assertEqual(list(director.recent), ["greet"])
        director.remember(action)
        self.assertEqual(list(director.recent), ["greet", action])


if __name__ == "__main__":
    unittest.main()

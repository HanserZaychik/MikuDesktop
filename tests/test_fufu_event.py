import unittest
from unittest.mock import Mock

from fufu_event import FufuEventSchedule


class FufuEventTests(unittest.TestCase):
    def setUp(self):
        self.rng = Mock()
        self.rng.uniform.return_value = 300
        self.rng.random.return_value = 0
        self.schedule = FufuEventSchedule(0, self.rng)

    def poll(self, now, *, hour=12, available=True, ready=True):
        return self.schedule.due(now, hour, available=available, ready=ready)

    def test_first_after_direct_interaction_and_once_per_opportunity(self):
        self.rng.random.side_effect = [.35, .34]
        for now in range(400):
            self.assertFalse(self.poll(now))
        self.schedule.interact(400)
        for now in range(400, 880):
            self.assertFalse(self.poll(now))
        self.rng.random.assert_not_called()
        self.assertFalse(self.poll(880))
        for now in range(880, 1180):
            self.assertFalse(self.poll(now))
        self.assertTrue(self.poll(1180))
        self.assertFalse(self.poll(1180))
        self.assertEqual(self.rng.random.call_count, 2)
        self.rng.uniform.assert_called_with(240, 360)

    def test_frequent_ambient_gestures_leave_the_interaction_clock_alone(self):
        for now in range(480):
            self.assertFalse(self.poll(now, ready=now % 20 < 10))
        for now in range(480, 496):
            self.assertFalse(self.poll(now, ready=False))
        self.rng.random.assert_not_called()
        self.assertTrue(self.poll(496))
        self.rng.random.assert_called_once()

    def test_a_missed_window_does_not_draw_on_release(self):
        for now in range(511):
            self.assertFalse(self.poll(now, ready=False))
        self.assertFalse(self.poll(511))
        self.rng.random.assert_not_called()
        for now in range(512, 810):
            self.assertFalse(self.poll(now))
        self.assertTrue(self.poll(810))

    def test_confirmed_start_keeps_its_cooldown_across_touches(self):
        for now in range(480):
            self.assertFalse(self.poll(now))
        self.assertTrue(self.poll(480))
        self.schedule.started(480)
        for now in range(481, 2280):
            if now == 700:
                self.schedule.interact(now)
            self.assertFalse(self.poll(now))
        self.assertTrue(self.poll(2280))
        self.assertEqual(self.rng.random.call_count, 2)

    def test_night_and_suppressed_desktop_do_not_accumulate_opportunities(self):
        for now in range(600):
            self.assertFalse(self.poll(now, hour=23, available=False))
        for now in range(600, 1200):
            self.assertFalse(self.poll(now, hour=7))
        for now in range(1200, 1679):
            self.assertFalse(self.poll(now, hour=8))
        self.rng.random.assert_not_called()
        self.assertTrue(self.poll(1679, hour=8))

    def test_suspend_and_backwards_clock_preserve_sensible_deadlines(self):
        for now in range(480):
            self.assertFalse(self.poll(now))
        self.assertFalse(self.poll(3000))
        for now in range(3001, 3480):
            self.assertFalse(self.poll(now))
        self.assertTrue(self.poll(3480))
        self.schedule.started(3480)
        self.assertFalse(self.poll(10))
        for now in range(11, 1810):
            self.assertFalse(self.poll(now))
        self.assertTrue(self.poll(1810))

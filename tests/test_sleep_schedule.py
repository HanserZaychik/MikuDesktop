import unittest
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sleep_schedule import (
    SleepDecision,
    in_pajama_hours,
    in_sleep_hours,
    reconcile_sleep,
    resolve_scheduled_skin,
)


class SleepScheduleTests(unittest.TestCase):
    @staticmethod
    def step(when, state):
        return reconcile_sleep(datetime.fromisoformat(when), state.mode, state.sleep_date,
                               override_date=state.override_date)

    def test_wall_clock_boundaries_and_one_transition_per_change(self):
        state = SleepDecision("sing", None)
        for when, expected in (
            ("2026-12-31T23:59:59.999999", state),
            ("2027-01-01T00:00:00", SleepDecision("sleep", "2027-01-01", "bedtime")),
            ("2027-01-01T00:00:00.001", SleepDecision("sleep", "2027-01-01")),
            ("2027-01-01T07:59:59.999999", SleepDecision("sleep", "2027-01-01")),
            ("2027-01-01T08:00:00", SleepDecision("normal", None, "wake")),
            ("2027-01-01T08:00:00.001", SleepDecision("normal", None)),
        ):
            with self.subTest(time=when):
                state = self.step(when, state)
                self.assertEqual(state, expected)

    def test_existing_sleep_and_daytime_nap(self):
        manual = SleepDecision("sleep", None)
        self.assertEqual(self.step("2026-11-20T18:00", manual), manual)
        overnight = self.step("2026-11-21T03:00", manual)
        self.assertEqual(overnight, SleepDecision("sleep", "2026-11-21"))
        self.assertEqual(self.step("2026-11-21T09:00", overnight), SleepDecision("normal", None, "wake"))

    def test_overnight_launch_relaunch_and_multiday_resume(self):
        night = "2026-11-20T03:42"
        self.assertTrue(in_sleep_hours(datetime.fromisoformat(night)))
        initial = self.step(night, SleepDecision("normal", None))
        self.assertEqual(initial, SleepDecision("sleep", "2026-11-20", "bedtime"))
        self.assertEqual(self.step(night, initial), SleepDecision("sleep", "2026-11-20"))
        resumed = self.step("2026-11-23T07:23", initial)
        self.assertEqual(resumed, SleepDecision("sleep", "2026-11-23"))
        self.assertEqual(self.step("2026-11-26T09:00", resumed), SleepDecision("normal", None, "wake"))
        # If the entire night passed with the app suspended while awake, skip
        # both obsolete transitions instead of showing sleep in the daytime.
        self.assertEqual(self.step("2026-11-26T09:00", SleepDecision("sing", None)), SleepDecision("sing", None))

    def test_clock_changes_follow_local_hour_without_replaying_inside_same_window(self):
        state = SleepDecision("sleep", "2026-11-20")
        self.assertEqual(self.step("2026-11-20T01:30", state), state)
        daytime = self.step("2026-11-20T09:30", state)
        self.assertEqual(daytime.transition, "wake")
        reentered = self.step("2026-11-20T07:50", daytime)
        self.assertEqual(reentered.transition, "bedtime")
        self.assertEqual(self.step("2026-11-20T07:45", reentered), state)

    def test_corrupt_or_obsolete_ownership_does_not_interrupt_daytime_modes(self):
        day = datetime(2026, 11, 20, 12)
        self.assertFalse(in_sleep_hours(day))
        for bad_id in (True, {}, None, "yesterday", "2026-02-30", "20261119"):
            with self.subTest(value=bad_id):
                self.assertEqual(reconcile_sleep(day, "sleep", bad_id), SleepDecision("sleep", None))
        self.assertEqual(reconcile_sleep(day, "sing", "2026-11-19"), SleepDecision("sing", None))

    def test_manual_wake_survives_relaunch_then_expires_at_eight_or_next_night(self):
        today = "2026-11-20"
        for mode in ("sing", "normal"):
            awake = SleepDecision(mode, None, override_date=today)
            with self.subTest(mode=mode):
                self.assertEqual(self.step(today+"T04:12", awake), awake)
                self.assertEqual(self.step(today+"T07:59:59.999999", awake), awake)
                self.assertEqual(self.step(today+"T08:00", awake), SleepDecision(mode, None))
                self.assertEqual(self.step("2026-11-21T01:00", awake),
                                 SleepDecision("sleep", "2026-11-21", "bedtime"))

    def test_back_to_bed_resets_a_manual_wake_and_allows_scheduled_morning_stretch(self):
        today = "2026-11-20"
        back_in_bed = SleepDecision("sleep", None, override_date=today)
        sleeping = self.step(today+"T05:00", back_in_bed)
        self.assertEqual(sleeping, SleepDecision("sleep", today))
        self.assertEqual(self.step(today+"T08:00", sleeping), SleepDecision("normal", None, "wake"))

    def test_pajama_hours_and_scheduled_skin_resolution(self):
        for when, expect_pajama in (
            ("2026-12-03T00:00:00", False),
            ("2026-12-03T07:59:59", False),
            ("2026-12-03T08:00:00", False),
            ("2026-12-03T19:59:59", False),
            ("2026-12-03T20:00:00", True),
            ("2026-12-03T22:30:00", True),
            ("2026-12-03T23:59:59", True),
        ):
            dt = datetime.fromisoformat(when)
            self.assertEqual(in_pajama_hours(dt), expect_pajama, msg=when)
            self.assertEqual(resolve_scheduled_skin(dt, "auto"), "pajama" if expect_pajama else "kimono", msg=when)
            self.assertEqual(resolve_scheduled_skin(dt, "kimono"), "kimono")
            self.assertEqual(resolve_scheduled_skin(dt, "pajama"), "pajama")


if __name__ == "__main__":
    unittest.main()

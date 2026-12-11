from datetime import datetime, timedelta
import json
import tempfile
import unittest

from agenda import Agenda
from desktop_state import DesktopState, summary_text


class DesktopStateTests(unittest.TestCase):
    def test_weather_and_dock_are_local_facts_with_closed_vocabularies(self):
        with tempfile.TemporaryDirectory() as root:
            state = DesktopState()
            snap = state.snapshot(2., datetime(2026, 9, 8), "normal", "paused", "", Agenda(root),
                                  weather="drizzle", posture="sit")
            facts = json.loads(summary_text({"desktop":snap}))
            self.assertEqual(facts["当地天气"], "毛毛雨")
            self.assertEqual(facts["桌宠姿势"], "坐在任务栏边")
            snap.update(weather={"place":"private"}, posture="unknown")
            facts = json.loads(summary_text({"desktop":snap}))
            self.assertNotIn("当地天气", facts)
            self.assertNotIn("桌宠姿势", facts)

    def test_chat_sees_the_top_swing_only_while_the_pet_is_on_it(self):
        with tempfile.TemporaryDirectory() as root:
            state = DesktopState()
            agenda = Agenda(root)
            wall = datetime(2026, 11, 20, 12)
            for mode, posture, expected in (
                ("normal", "swing", "坐在屏幕顶边的秋千上轻轻摇晃"),
                ("normal", "standing", "站着"), ("sleep", "swing", None),
            ):
                with self.subTest(mode=mode, posture=posture):
                    snap = state.snapshot(0., wall, mode, "paused", "", agenda, posture=posture)
                    self.assertEqual(json.loads(summary_text({"desktop": snap})).get("桌宠姿势"), expected)

    def test_snapshot_is_read_only_bounded_and_uses_real_calendar(self):
        now = datetime(2026, 2, 28, 23, 30)
        with tempfile.TemporaryDirectory() as directory:
            agenda = Agenda(directory)
            agenda.set_birthday(2, 29)
            agenda.add(now + timedelta(minutes=42), "never share this event title")
            old = agenda.path.read_bytes()
            state = DesktopState()
            state.note("headpat", 950)
            state.note("wake", 1)
            state.observe_music("playing", "第一首", 60)
            state.observe_music("paused", "第一首", 140)
            state.observe_music("paused", "只选中未播放", 270)
            state.observe_music("playing", "第二首", 999)
            snap = state.snapshot(1000, now, "sing", "playing", "第二首", agenda)
            self.assertEqual(snap["next_event_minutes"], 42)
            self.assertTrue(snap["user_birthday_today"])
            self.assertEqual(snap["recent_songs"], ["第一首"])
            self.assertEqual(snap["recent_events"], [{"event": "headpat", "minutes_ago": 0}])
            self.assertNotIn("never share", summary_text({"desktop": snap}))
            self.assertEqual(agenda.path.read_bytes(), old)
            later = state.snapshot(9000, datetime(2026, 8, 31), "normal", "absent", "", agenda)
            self.assertTrue(later["miku_birthday_today"])
            self.assertIsNone(later["next_event_minutes"])
            self.assertEqual(later["recent_songs"], [])

    def test_worker_only_accepts_known_fields_and_bounds_track_titles(self):
        payload = {"desktop": {"mode": "normal", "recent_songs": ["a\n" + "b"*1000]*5,
                               "current_song": {}, "secret": "excluded",
                               "recent_events": [{"event": [], "minutes_ago": 1}],
                               "next_event_minutes": True}}
        facts = json.loads(summary_text(payload))
        self.assertEqual(set(facts), {"陪伴模式", "最近播放过"})
        self.assertEqual(len(facts["最近播放过"][0]), 80)
        self.assertNotIn("\n", facts["最近播放过"][0])

    def test_successful_comfort_resolves_the_pout_in_chat(self):
        for event in ("soothed", "gift_candy", "gift_daifuku", "gift_leek"):
            with self.subTest(event=event), tempfile.TemporaryDirectory() as root:
                state = DesktopState()
                for previous in ("headpat", "pat_pout", "held_pout"):
                    state.note(previous, 30)
                state.note(event, 32)
                facts = state.snapshot(45, datetime(2026, 11, 19), "normal", "paused", "", Agenda(root))
                self.assertEqual([item["event"] for item in facts["recent_events"]], [event, "headpat"])
                self.assertNotIn("气鼓鼓", summary_text({"desktop": facts}))

    def test_receiving_lantern_festival_bowl_is_visible_to_chat(self):
        state = DesktopState()
        state.note("gift_tangyuan", 80)
        with tempfile.TemporaryDirectory() as root:
            snapshot = state.snapshot(90, datetime(2026, 3, 3), "normal", "paused", "", Agenda(root))
        self.assertIn("一碗元宵", summary_text({"desktop": snapshot}))

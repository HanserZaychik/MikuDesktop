import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agenda import Agenda


class AgendaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.agenda = Agenda(self.root)
        self.when = datetime(2027, 4, 5, 17, 30)

    def test_sort_coincident_deadlines_and_restart_until_acknowledged(self):
        late = self.agenda.add(self.when + timedelta(minutes=1), "稍后")
        a = self.agenda.add(self.when, "  去开会  ")
        b = self.agenda.add(self.when, "喝水")
        self.assertEqual([a, b, late], self.agenda.events)
        self.assertFalse(self.agenda.due(self.when - timedelta(microseconds=1)))
        due = self.agenda.due(self.when)
        self.assertEqual([r.text for r in due], ["去开会", "喝水"])
        self.assertTrue(all(r.kind == "event" and r.when == self.when for r in due))
        next_day = self.when + timedelta(days=1)
        reopened = Agenda(self.root)
        self.assertEqual([r.key for r in reopened.due(next_day)], [a.key, b.key, late.key])
        self.assertTrue(reopened.acknowledge(a.key))
        self.assertFalse(reopened.acknowledge(a.key))
        self.assertEqual([r.key for r in Agenda(self.root).due(next_day)], [b.key, late.key])

    def test_edit_and_delete_while_notification_visible(self):
        original = self.agenda.add(self.when, "散步")
        old_key = self.agenda.due(self.when)[0].key
        later = self.when + timedelta(hours=1)
        new = self.agenda.update(original.id, later, "遛狗")
        self.assertEqual(new.id, original.id)
        self.assertFalse(self.agenda.acknowledge(old_key))
        self.assertEqual(self.agenda.due(self.when), [])
        self.assertEqual([r.text for r in self.agenda.due(later)], ["遛狗"])
        self.assertTrue(self.agenda.acknowledge(new.key))
        edited = self.agenda.update(new.id, later, "遛小狗")
        self.assertTrue(edited.acknowledged)
        rescheduled = self.agenda.update(edited.id, self.when, "再遛一次")
        self.assertFalse(rescheduled.acknowledged)
        self.assertTrue(self.agenda.remove(edited.id))
        self.assertFalse(self.agenda.remove(edited.id))
        self.assertFalse(self.agenda.acknowledge(rescheduled.key))
        self.assertEqual(Agenda(self.root).events, [])

    def test_two_birthdays_on_august_31_are_independent_and_annual(self):
        self.agenda.set_birthday(8, 31)
        midnight = datetime(2027, 8, 31)
        self.assertFalse(self.agenda.due(midnight - timedelta(microseconds=1)))
        user, miku = self.agenda.due(midnight + timedelta(hours=15))
        self.assertEqual([user.kind, miku.kind], ["user_birthday", "miku_birthday"])
        self.assertEqual(user.when, midnight)
        self.assertTrue(self.agenda.acknowledge(user.key))
        self.assertEqual(Agenda(self.root).due(midnight), [miku])
        self.agenda.clear_birthday()
        self.agenda.set_birthday(8, 31)
        self.assertEqual(self.agenda.due(midnight), [miku])
        self.assertTrue(self.agenda.acknowledge(miku.key))
        self.assertFalse(self.agenda.acknowledge(miku.key))
        self.assertFalse(Agenda(self.root).due(midnight))
        self.assertEqual(len(self.agenda.due(midnight.replace(year=2028))), 2)

    def test_setting_or_correcting_birthday_applies_immediately_and_cannot_ack_stale_date(self):
        self.assertIsNone(self.agenda.birthday)
        self.agenda.set_birthday(4, 5)
        old = self.agenda.due(self.when)[0]
        self.agenda.set_birthday(4, 6)
        self.assertFalse(self.agenda.due(self.when))
        self.assertFalse(self.agenda.acknowledge(old.key))
        self.assertEqual(Agenda(self.root).birthday, (4, 6))
        self.assertEqual(len(self.agenda.due(self.when + timedelta(days=1))), 1)
        self.assertFalse(self.agenda.due(self.when + timedelta(days=2)))
        self.agenda.clear_birthday()
        self.assertIsNone(Agenda(self.root).birthday)
        self.assertEqual(self.agenda.due(datetime(2027, 8, 31))[0].kind, "miku_birthday")

    def test_leap_date_birthdays_celebrated_on_last_day_of_february(self):
        self.agenda.set_birthday(2, 29)
        self.assertEqual(self.agenda.birthday, (2, 29))
        for year, day in ((2027, 28), (2028, 29)):
            with self.subTest(year=year):
                birthday = datetime(year, 2, day, 12)
                self.assertFalse(self.agenda.due(birthday - timedelta(days=1)))
                self.assertEqual([r.kind for r in self.agenda.due(birthday)], ["user_birthday"])
                self.assertFalse(self.agenda.due(birthday + timedelta(days=1)))

    def test_validation_and_minute_precision(self):
        for month, day in ((13, 3), (4, 31), (True, 2), (1, 0)):
            with self.assertRaises(ValueError):
                self.agenda.set_birthday(month, day)
        for text in (" ", None):
            with self.assertRaises(ValueError):
                self.agenda.add(self.when, text)
        with self.assertRaises(ValueError):
            self.agenda.add(self.when.replace(tzinfo=timezone.utc), "时区")
        with self.assertRaises(ValueError):
            self.agenda.update("not-an-event", self.when, "修改")
        created = self.agenda.add(self.when.replace(second=51, microsecond=3), "提醒")
        self.assertEqual(created.when, self.when)

    def test_failed_disk_write_does_not_ack_or_replace_data(self):
        event = self.agenda.add(self.when, "带上钥匙")
        data = self.agenda.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                self.agenda.acknowledge(event.key)
            with self.assertRaises(OSError):
                self.agenda.set_birthday(3, 9)
        self.assertEqual(self.agenda.path.read_bytes(), data)
        self.assertEqual(list(self.root.iterdir()), [self.agenda.path])
        self.assertIsNone(self.agenda.birthday)
        self.assertEqual([r.key for r in self.agenda.due(self.when)], [event.key])
        self.assertTrue(self.agenda.acknowledge(event.key))

    def test_damaged_or_newer_format_is_preserved(self):
        self.agenda.add(self.when, "喝水")
        old = json.loads(self.agenda.path.read_text("utf-8"))
        for bad in ('{"truncated":', json.dumps(dict(old, version=2)), json.dumps(dict(old, events=[{}]))):
            with self.subTest(data=bad):
                self.agenda.path.write_text(bad, encoding="utf-8")
                reopened = Agenda(self.root)
                self.assertTrue(reopened.load_error)
                with self.assertRaises(OSError):
                    reopened.add(self.when, "新事件")
                self.assertEqual(self.agenda.path.read_text("utf-8"), bad)


if __name__ == "__main__":
    unittest.main()

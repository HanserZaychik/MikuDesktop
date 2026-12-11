from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from chat_history import ChatHistory


class ArchiveDateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def seed(self, rows):
        path = self.root / "conversation.json"
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return ChatHistory(self.root)

    @staticmethod
    def row(stamp, text="今天唱什么？"):
        return {"role": "user", "text": text, "time": stamp}

    def test_calendar_bounds_are_inclusive_and_work_independently(self):
        first, last = date(2024, 2, 29), date(2024, 3, 1)
        rows = [self.row(stamp) for stamp in (
            "2024-02-28T23:59:59.999999", "2024-02-29T00:00:00",
            "2024-02-29T12:00:00", "2024-03-01T23:59:59.999999", "2024-03-02T00:00:00",
        )]
        history = self.seed(rows)
        self.assertEqual(history.search_messages("", start_date=first, end_date=last),
                         [(4, rows[3]), (3, rows[2]), (2, rows[1])])
        self.assertEqual(history.search_messages("  ", start_date=last), [(5, rows[4]), (4, rows[3])])
        self.assertEqual(history.search_messages("", end_date=first), [(3, rows[2]), (2, rows[1]), (1, rows[0])])
        self.assertEqual(history.search_messages("", start_date=last, end_date=last), [(4, rows[3])])
        with self.assertRaises(ValueError):
            history.search_messages("", start_date=last, end_date=first)

    def test_keyword_with_dates_pages_across_recent_cut_and_keeps_original_context(self):
        day = date(2026, 11, 9)
        rows = [self.row("2026-11-12T17:00:00", "这天也提到了 Miku🌸.*") for _ in range(65)]
        for seq in (3, 35, 36, 60):
            rows[seq - 1] = self.row("2026-11-09T17:00:00", "想听 Miku🌸.*")
        rows[46] = self.row("2026-11-09T17:00:00", "想听 Miku🌸！")
        history = self.seed(rows)
        self.assertEqual(history.archive_count, 35)
        options = {"start_date": day, "end_date": day, "limit": 2}
        query = " mIKu🌸.* "
        first = history.search_messages(query, **options)
        self.assertEqual(first, [(60, rows[59]), (36, rows[35])])
        history.append(rows[35])
        second = history.search_messages(query, before=first[-1][0], **options)
        self.assertEqual(second, [(35, rows[34]), (3, rows[2])])
        self.assertEqual(history.search_messages(query, before=second[-1][0], **options), [])
        self.assertEqual(history.context_messages(35, radius=2), list(enumerate(rows[32:37], 33)))

    def test_malformed_or_missing_times_remain_searchable_by_keyword_only(self):
        day = date(2026, 11, 9)
        rows = [
            {"role": "user", "text": "散步"}, self.row(None, "散步"), self.row(9, "散步"),
            self.row("2026-11-09T99:99:99", "散步"), self.row("2026-02-30", "散步"),
            self.row("2026-11-09T17:00:00", "散步"),
        ]
        history = self.seed(rows)
        for stored_in in ("legacy", "sqlite"):
            with self.subTest(stored_in=stored_in):
                self.assertEqual(history.search_messages("散步", start_date=day, end_date=day), [(6, rows[5])])
                self.assertEqual(history.search_messages("散步"), list(reversed(list(enumerate(rows, 1)))))
                if stored_in == "legacy":
                    self.assertFalse(history.archive_path.exists())
                    history.append(self.row("2026-12-01T17:00:00", "下次见"))
                    history = ChatHistory(self.root)

    def test_offset_timestamp_uses_the_same_local_day_as_naive_desktop_timestamps(self):
        local_time = datetime(2026, 11, 9, 0, 5)
        day = local_time.date()
        # Use an offset on the other side of midnight whatever the test machine's local zone is.
        variants = [local_time.astimezone(timezone(timedelta(hours=h))) for h in (-12, 14)]
        different_day = next(stamp for stamp in variants if stamp.date() != day)
        rows = [self.row(local_time.isoformat()), self.row(different_day.isoformat())]
        history = self.seed(rows)
        self.assertEqual(history.search_messages("", start_date=day, end_date=day), [(2, rows[1]), (1, rows[0])])
        self.assertEqual(history.search_messages("", start_date=different_day.date(), end_date=different_day.date()), [])


if __name__ == "__main__":
    unittest.main()

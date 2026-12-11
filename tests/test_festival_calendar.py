from collections import Counter
from datetime import date, datetime, timedelta, timezone
import unittest

from festival_calendar import FESTIVAL_NAMES, festival_on


class FestivalCalendarTests(unittest.TestCase):
    def test_all_six_dates_and_both_edges_of_the_local_day(self):
        days = {"new_year": "2026-02-17", "lantern_festival": "2026-03-03",
                "dragon_boat": "2026-06-19", "mid_autumn": "2026-09-25",
                "halloween": "2026-10-31", "christmas": "2026-12-25"}
        self.assertEqual(set(days), set(FESTIVAL_NAMES))
        for key, iso in days.items():
            day = date.fromisoformat(iso)
            for offset in (-8, 0, 8):
                midnight = datetime(day.year, day.month, day.day, tzinfo=timezone(timedelta(hours=offset)))
                with self.subTest(key=key, zone=offset):
                    self.assertEqual(festival_on(midnight - timedelta(microseconds=1)), "")
                    self.assertEqual(festival_on(midnight), key)
                    self.assertEqual(festival_on(midnight + timedelta(days=1, microseconds=-1)), key)
                    self.assertEqual(festival_on(midnight + timedelta(days=1)), "")

    def test_intercalary_fifth_and_eighth_months_do_not_repeat_holidays(self):
        self.assertEqual(festival_on(date(1990,5,28)), "dragon_boat")
        self.assertEqual(festival_on(date(1990,6,27)), "")    # Intercalary May 5.
        self.assertEqual(festival_on(date(1995,9,9)), "mid_autumn")
        self.assertEqual(festival_on(date(1995,10,9)), "")   # Intercalary August 15.

    def test_all_published_years_have_six_single_day_celebrations(self):
        begin = date(1970,1,1)
        for year in range(1970,2101):
            end = date(year+1,1,1)
            keys = Counter(festival_on(begin+timedelta(days=i)) for i in range((end-begin).days))
            del keys[""]
            self.assertEqual(keys, Counter(FESTIVAL_NAMES.keys()), year)
            new_year = next(begin + timedelta(days=i) for i in range(60)
                            if festival_on(begin + timedelta(days=i)) == "new_year")
            self.assertEqual(festival_on(new_year + timedelta(days=14)), "lantern_festival")
            begin = end
        self.assertEqual(festival_on(date(1970,2,6)), "new_year")
        self.assertEqual(festival_on(date(2100,9,18)), "mid_autumn")
        self.assertEqual(festival_on(date(2101,2,9)), "")
        self.assertEqual(festival_on(date(2101,12,25)), "christmas")

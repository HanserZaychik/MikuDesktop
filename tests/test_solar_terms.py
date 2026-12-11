from datetime import datetime, timedelta, timezone
import unittest

from solar_terms import TERM_NAMES, seasonal_effect


class SolarTermDatesTests(unittest.TestCase):
    east = timezone(timedelta(hours=8))

    def test_all_2026_dates_follow_the_published_hong_kong_civil_calendar(self):
        # Hong Kong Observatory, Gregorian-Lunar Calendar Conversion Table 2026.
        days = (5,20,4,18,5,20,5,20,5,21,5,21,7,23,7,23,7,23,8,23,7,22,7,22)
        for index, (key,day) in enumerate(zip(TERM_NAMES, days, strict=True)):
            wall = datetime(2026, index//2+1, day, tzinfo=self.east)
            with self.subTest(term=key):
                self.assertEqual(seasonal_effect(wall), key)
                self.assertEqual(seasonal_effect(wall.replace(hour=23,minute=59)), key)

    def test_new_terms_convert_across_midnight_and_include_published_boundary_dates(self):
        west = timezone(timedelta(hours=-8))
        events = ((2026,11,21,west,"xiaoxue"), (2026,11,21,self.east,""),
                  (2026,4,4,timezone.utc,"qingming"), (2026,4,5,self.east,"qingming"),
                  (1979,1,21,self.east,"dahan"), (2084,3,19,self.east,"petals"),
                  (1969,11,22,self.east,""), (2101,11,22,self.east,""))
        for year,month,day,zone,expected in events:
            with self.subTest(year=year,month=month,day=day,zone=zone):
                self.assertEqual(seasonal_effect(datetime(year,month,day,tzinfo=zone)), expected)

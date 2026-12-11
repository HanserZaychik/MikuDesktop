"""Check the same date and lettering used in the live pet and the settings preview."""
from datetime import datetime, timezone, timedelta
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

import main
from qq_player_fixture import install_qq_fixtures
from solar_terms import TERM_NAMES


class SeasonalCalendarUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        profile = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        install_qq_fixtures(self, main)
        self.wall = datetime(2026,11,21,12,tzinfo=timezone(timedelta(hours=8)))
        args = SimpleNamespace(data_dir=Path(profile), offline=True, smoke_test=True, show_panel=False)
        self.c = main.Controller(self.app, args, local_now=lambda: self.wall)
        self.c.pet.timer.stop()
        self.c.tick_timer.stop()
        self.addCleanup(self.dispose)

    def dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for window in (c.pet.bubble,c.panel,c.pet,c.menu):
            if window is not None:
                window.hide()
                window.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def test_local_day_changes_even_under_rain_and_in_sleep(self):
        c = self.c
        title = c.term_inscription
        self.assertFalse(title.isVisible())
        self.wall += timedelta(days=1)
        c.ambience.place, c.ambience.observed, c.ambience.code = "test", time.time(), 63
        c.tick()
        self.assertEqual(c.ambience.effect(), "rain")
        self.assertTrue(title.isVisible())
        self.assertEqual(title.accessibleName(), "小雪")
        c.set_mode("sleep")
        self.assertTrue(title.isVisible())
        c.set_hidden(True)
        self.assertFalse(title.isVisible())
        c.set_hidden(False)
        self.assertTrue(title.isVisible())
        c.panel.seasonal.setChecked(False)
        c.panel.save()
        self.assertFalse(title.isVisible())
        c.panel.seasonal.setChecked(True)
        c.panel.save()
        self.assertTrue(title.isVisible())
        self.wall += timedelta(days=1)
        c.tick()
        self.assertFalse(title.isVisible())

    def test_all_preview_choices_show_their_scene_without_changing_the_live_date(self):
        c = self.c
        p = c.panel
        for key, name in TERM_NAMES.items():
            with self.subTest(term=name):
                index = p.weather_choice.findData(key)
                self.assertGreaterEqual(index,0)
                p.weather_choice.setCurrentIndex(index)
                p.weather_preview.click()
                demo = p.season_demo
                demo.timer.stop()
                demo.start = time.monotonic()-2.4
                demo.advance()
                self.assertEqual(demo.kind,key)
                self.assertIn(name, demo.windowTitle())
                self.assertGreater(demo.width(), demo.ACTOR_WIDTH)
                self.assertFalse(demo.grab().isNull())
                self.assertFalse(c.term_inscription.isVisible())
        p.weather_choice.setCurrentIndex(p.weather_choice.findData("rain"))
        p.weather_preview.click()
        self.assertEqual(p.season_demo.width(),p.season_demo.ACTOR_WIDTH)

    def test_passing_term_visit_shows_inscription_together_and_never_previews_future_term(self):
        c = self.c
        title = c.term_inscription
        # 2026-11-25 处于小雪（11/22）之后 3 天：偶现短时节气动画时应同步显示「小雪」题字牌
        self.wall = datetime(2026, 11, 25, 14, tzinfo=timezone(timedelta(hours=8)))
        c.ambience.update_calendar(self.wall)
        self.assertEqual(c.ambience.today_term, "")
        self.assertEqual(c.ambience.nearby_term, "xiaoxue")
        with patch("seasonal.time.monotonic") as clock, \
                patch("seasonal.random.random", return_value=0.1), \
                patch("seasonal.random.uniform", side_effect=lambda lo, hi: lo):
            clock.return_value = 5000.
            c.pet.animate()
            self.assertEqual(c.pet.atmosphere, "")
            self.assertFalse(title.isVisible())

            # 满 30 分钟后触发 24 秒「小雪」动画，题字牌同帧显示
            clock.return_value = 5000. + c.ambience.TERM_VISIT_INTERVAL[0]
            c.pet.animate()
            self.assertEqual(c.pet.atmosphere, "xiaoxue")
            self.assertTrue(title.isVisible())
            self.assertEqual(title.accessibleName(), "小雪")

            # 24 秒结束后，动画与题字牌同帧收起
            clock.return_value += 24.
            c.pet.animate()
            self.assertEqual(c.pet.atmosphere, "")
            self.assertFalse(title.isVisible())

        # 2026-11-30 距小雪已 8 天、距大雪还有 7 天：只向前查找，不再提前预告大雪
        self.wall = datetime(2026, 11, 30, 22, tzinfo=timezone(timedelta(hours=8)))
        c.ambience.update_calendar(self.wall)
        self.assertEqual(c.ambience.nearby_term, "")

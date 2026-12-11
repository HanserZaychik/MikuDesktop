"""Exercise the live costume, floating decorations and independent settings preview."""
from datetime import datetime, timedelta
import gc
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import weakref

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import main
from festival_calendar import FESTIVAL_NAMES
from christmas_stocking import stocking_bounds
from comfort import FESTIVAL_GIFTS, GIFTS
from qq_player_fixture import install_qq_fixtures


class FestivalUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.monitor, self.launcher = install_qq_fixtures(self, main)

    def start(self, wall):
        self.wall = wall
        args = SimpleNamespace(data_dir=self.profile, offline=True, smoke_test=True, show_panel=False)
        c = main.Controller(self.app, args, local_now=lambda: self.wall)
        c.tick_timer.stop()
        c.pet.timer.stop()
        self.addCleanup(self.dispose, c)
        return c

    def dispose(self, c):
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for window in (c.pet.bubble, c.panel, c.pet, c.menu):
            if window is not None:
                window.hide()
                window.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def test_tick_crosses_both_midnights_and_keeps_the_same_days_renderer(self):
        c = self.start(datetime(2026, 9, 24, 23, 59, 59))
        pet, scene = c.pet, c.festival_scene
        self.assertIs(pet.renderer, pet.base_renderer)
        self.assertFalse(scene.isVisible())
        self.wall += timedelta(seconds=1)
        c.tick()
        self.assertEqual(pet.festival, "mid_autumn")
        self.assertEqual(scene.accessibleName(), "中秋节")
        self.assertTrue(scene.isVisible())
        self.assertIsNot(pet.renderer, pet.base_renderer)
        festive = pet.renderer
        with patch.object(main, "costume_rig", wraps=main.costume_rig) as build:
            for hour in (1, 8, 20, 23):
                self.wall = self.wall.replace(hour=hour)
                c.tick()
                self.assertIs(pet.renderer, festive)
            build.assert_not_called()
        c.set_hidden(True)
        self.assertFalse(scene.isVisible())
        c.set_hidden(False)
        self.assertTrue(scene.isVisible())
        self.wall = datetime(2026, 9, 26)
        c.tick()
        self.assertEqual(pet.festival, "")
        self.assertIs(pet.renderer, pet.base_renderer)
        self.assertFalse(scene.isVisible())

    def test_settings_switch_restores_default_clothes_and_remembers_preference(self):
        c = self.start(datetime(2026, 2, 17, 14))
        panel = c.panel
        self.assertTrue(panel.festivals.isChecked())
        self.assertEqual(c.pet.festival, "new_year")
        panel.festivals.setChecked(False)
        panel.save()
        self.assertIs(c.pet.renderer, getattr(c.pet, "skin_base_renderer", None) or c.pet.base_renderer)
        self.assertFalse(c.festival_scene.isVisible())
        self.assertFalse(main.Store(self.profile).settings["festivals"])
        self.wall = datetime(2026, 6, 19, 11)
        c.tick()
        self.assertEqual(c.pet.festival, "")
        panel.seasonal.setChecked(False)
        panel.festivals.setChecked(True)
        panel.save()
        self.assertTrue(main.Store(self.profile).settings["festivals"])
        self.assertEqual(c.pet.festival, "dragon_boat")
        self.assertEqual(c.festival_scene.accessibleName(), "端午节")
        self.assertTrue(c.festival_scene.isVisible())

    def test_festival_previews_draw_distinct_costumes_without_changing_live_christmas(self):
        c = self.start(datetime(2026, 12, 25, 12))
        panel = c.panel
        live_renderer = c.pet.renderer
        frames = []
        for key, name in FESTIVAL_NAMES.items():
            with self.subTest(festival=name):
                index = panel.festival_choice.findData(key)
                self.assertGreaterEqual(index, 0)
                panel.festival_choice.setCurrentIndex(index)
                panel.festival_preview.click()
                preview = panel.season_demo
                preview.timer.stop()
                self.assertTrue(preview.isVisible())
                self.assertIn(name, preview.windowTitle())
                self.assertEqual(preview.kind, key)
                pose = c.pet.motion.pose
                frame = preview.renderer.render(192, pose)
                self.assertNotEqual(frame, preview.base_renderer.render(192, pose))
                self.assertNotIn(frame, frames)
                frames.append(frame)
                self.assertGreater(preview.width(), preview.ACTOR_WIDTH)
                self.assertFalse(preview.grab().isNull())
                previous = weakref.ref(preview.renderer)
                panel.festival_preview.click()
                self.assertIs(preview.renderer, previous())
                preview.hide()
                self.assertFalse(preview.timer.isActive())
                self.assertIs(preview.renderer, preview.base_renderer)
                gc.collect()
                self.assertIsNone(previous(), "closing the preview retained the festival rig")
                self.assertIs(c.pet.renderer, live_renderer)
                self.assertEqual(c.pet.festival, "christmas")
                self.assertEqual(c.festival_scene.accessibleName(), "圣诞节")
        panel.weather_choice.setCurrentIndex(panel.weather_choice.findData("rain"))
        panel.weather_preview.click()
        self.assertIs(panel.season_demo.renderer, panel.season_demo.base_renderer)
        self.assertEqual(panel.season_demo.width(), panel.season_demo.ACTOR_WIDTH)

    def test_six_festival_gifts_only_appear_inside_the_existing_gift_menu_on_the_day(self):
        c = self.start(datetime(2026, 2, 16, 13))
        play = c.festival_play
        root_actions = list(c.menu.actions())
        ordinary = list(GIFTS.values())
        self.assertIsNone(play.action)
        self.assertIn(c.gift_menu.menuAction(), root_actions)
        self.assertEqual([a.text() for a in c.gift_menu.actions()], ordinary)
        c.store.settings["festivals"] = False
        for key, label, month, day in (
            ("new_year", "红包", 2, 17), ("lantern_festival", "元宵", 3, 3),
            ("dragon_boat", "粽子", 6, 19), ("mid_autumn", "月饼", 9, 25),
            ("halloween", "南瓜糖", 10, 31), ("christmas", "圣诞礼物", 12, 25)
        ):
            with self.subTest(key=key):
                self.wall = datetime(2026, month, day, 13)
                c.menu.aboutToShow.emit()
                self.assertEqual(c.pet.festival, "")
                self.assertEqual(c.menu.actions(), root_actions)
                self.assertEqual([a.text() for a in c.gift_menu.actions()], ordinary + [label])
                self.assertEqual(c.gift_menu.actions()[-1], play.action)
                self.assertTrue(c.gift_menu.isEnabled())
                self.assertTrue(all(a.isEnabled() for a in c.gift_menu.actions()[:-1]))
                if key == "christmas":
                    self.assertFalse(play.action.isEnabled())
                else:
                    self.assertTrue(play.action.isEnabled())
                    play.action.trigger()
                    gift = FESTIVAL_GIFTS.get(key, "gift_halloween_candy")
                    self.assertEqual(c.pet.comfort.kind, gift)
                    if key == "halloween":
                        self.assertEqual(play.halloween.phase, "idle")
                if key == "lantern_festival":
                    self.assertIn("这碗元宵", c.pet.bubble.label.text())
                original_day = self.wall.date()
                c.pet.comfort.kind = None
                self.wall += timedelta(days=1)
                self.assertFalse(play.activate(original_day, key))
                self.assertIsNone(c.pet.comfort.kind)
                self.assertIsNone(play.action)
                self.assertEqual(c.menu.actions(), root_actions)
                self.assertEqual([a.text() for a in c.gift_menu.actions()], ordinary)

    def test_open_gift_menu_refreshes_if_date_changes_while_root_menu_is_open(self):
        from comfort import PAJAMA_GIFTS

        c = self.start(datetime(2026, 3, 2, 23, 59, 59))
        c.menu.aboutToShow.emit()
        self.wall += timedelta(seconds=1)
        c.gift_menu.aboutToShow.emit()
        self.assertEqual(c.gift_menu.actions()[-1].text(), "元宵")
        self.wall += timedelta(days=1)
        c.gift_menu.aboutToShow.emit()
        expected = list(PAJAMA_GIFTS.values()) if c.pet.is_pajama else list(GIFTS.values())
        self.assertEqual([a.text() for a in c.gift_menu.actions()], expected)

    def test_sleeping_stocking_accepts_one_click_persists_then_thanks_once(self):
        c = self.start(datetime(2026, 12, 25, 3))
        play = c.festival_play
        c.menu.aboutToShow.emit()
        self.assertTrue(play.action.isEnabled())
        self.assertTrue(c.gift_menu.isEnabled())
        self.assertFalse(any(a.isEnabled() for a in c.gift_menu.actions()[:-1]))
        point = stocking_bounds(c.pet.width()).center().toPoint()
        self.assertTrue(play.at_stocking(point))
        QTest.mouseClick(c.pet, Qt.LeftButton, pos=point)
        self.assertTrue(play.stocking_filled())
        self.assertFalse(play.action.isEnabled())
        self.assertEqual(play.action.text(), "圣诞礼物")
        self.assertFalse(play.fill_stocking())
        c.set_hidden(True)
        reopened = self.start(self.wall)
        play = reopened.festival_play
        self.assertTrue(play.stocking_filled())
        self.assertIsNone(play.inserted_at)
        self.wall = datetime(2026, 12, 26, 12)
        reopened.set_mode("normal")
        reopened.sync_festival()
        self.assertIsNone(play.action)
        with patch.object(reopened.pet.bubble, "say") as say:
            play.tick(self.wall)
            play.tick(self.wall)
            say.assert_called_once()
        state = json.loads((self.profile/"festival_visits.json").read_text("utf-8"))
        self.assertEqual(state, {"stocking":"2026-12-25","thanked":"2026-12-25"})

    def test_sleeping_christmas_accepts_a_gift_from_the_submenu_without_waking(self):
        c = self.start(datetime(2026, 12, 25, 2))
        c.menu.aboutToShow.emit()
        c.gift_menu.aboutToShow.emit()
        self.assertEqual([a.text() for a in c.gift_menu.actions() if a.isEnabled()], ["圣诞礼物"])
        c.gift_menu.actions()[-1].trigger()
        self.assertTrue(c.festival_play.stocking_filled())
        self.assertEqual(c.active_mode, "sleep")
        self.assertFalse(any(a.isEnabled() for a in c.gift_menu.actions()))

    def test_halloween_auto_timeout_pranks_and_submenu_gives_candy_directly(self):
        c = self.start(datetime(2026, 10, 31, 13))
        play, visit = c.festival_play, c.festival_play.halloween
        tick = [100.]
        visit.clock = lambda: tick[0]
        play.tick(self.wall)
        tick[0] += 41
        play.tick(self.wall)
        self.assertEqual(visit.phase, "asking")
        tick[0] += 33
        play.tick(self.wall)
        self.assertEqual(visit.phase, "prank")
        self.assertTrue(visit.windows())
        self.assertEqual(play.record["halloween"], "2026-10-31")
        tick[0] += 9
        play.tick(self.wall)
        self.assertEqual(visit.phase, "idle")
        play.refresh_menu()
        play.action.trigger()
        self.assertEqual(c.pet.comfort.kind, "gift_halloween_candy")
        self.assertEqual(visit.phase, "idle")
        c.pet.comfort.kind = None
        tick[0] += 60
        play.tick(self.wall)
        self.assertEqual(visit.phase, "idle")

    def test_offering_candy_while_miku_asks_answers_once_and_closes_the_prompt(self):
        c = self.start(datetime(2026, 10, 31, 13))
        play, visit = c.festival_play, c.festival_play.halloween
        with patch.object(visit, "clock", return_value=100.) as clock:
            play.tick(self.wall)
            clock.return_value += 41
            play.tick(self.wall)
            self.assertEqual(visit.phase, "asking")
            with patch.object(c.pet, "receive_comfort", wraps=c.pet.receive_comfort) as give:
                play.action.trigger()
                give.assert_called_once_with("gift_halloween_candy")
        self.assertFalse(visit.windows())
        self.assertEqual(play.record["halloween"], "2026-10-31")
        self.assertFalse(visit.answer(False))
        self.assertEqual(visit.phase, "idle")

    def test_date_change_keeps_manual_sleep_and_qq_singing_alive(self):
        c = self.start(datetime(2026, 10, 30, 12))
        c.set_mode("sleep")
        self.wall = datetime(2026, 10, 31, 12)
        c.tick()
        self.assertEqual(c.active_mode, "sleep")
        self.assertEqual(c.pet.festival, "halloween")
        self.assertFalse(c.pet.activity_frame(time.monotonic()).isNull())
        c.set_mode("normal")
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "sing")
        self.assertTrue(c.chat_available)
        self.wall = datetime(2026, 11, 1, 12)
        c.tick()
        self.assertEqual(c.active_mode, "sing")
        self.assertEqual(c.pet.festival, "")
        self.assertFalse(c.pet.activity_frame(time.monotonic()).isNull())
        self.assertEqual(self.monitor.state, "playing")
        self.launcher.start.assert_not_called()

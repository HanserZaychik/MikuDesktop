import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from mini_player import MiniPlayer, _position
from qq_music_monitor import TrackInfo


class MiniPlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.pet = QWidget()
        self.pet.setGeometry(250, 300, 260, 274)
        self.pet.show()
        self.player = MiniPlayer(self.pet)
        self.player.present()
        self.app.processEvents()

    def tearDown(self):
        self.player.hide()
        self.pet.hide()
        self.pet.deleteLater()
        self.app.processEvents()

    def test_title_progress_and_track_replacement(self):
        text = "初音ミク・" * 10 + "🌸"
        self.player.set_track(TrackInfo(text, 74, 205, 0))
        self.assertEqual(self.player.title.toolTip(), text)
        self.assertNotEqual(self.player.title.text(), text)
        self.assertIn("…", self.player.title.text())
        self.assertEqual(self.player.time_label.text(), "1:14 / 3:25")
        self.assertAlmostEqual(self.player.progress.fraction, 74/205)
        self.player.set_track(TrackInfo("另一首歌", 0, None, 0))
        self.assertEqual(self.player.title.text(), "另一首歌")
        self.assertEqual(self.player.time_label.text(), "0:00 / –:––")
        self.assertIsNone(self.player.progress.fraction)
        self.player.set_track(TrackInfo())
        self.assertIn("获取", self.player.title.text())
        self.assertEqual(self.player.time_label.text(), "–:–– / –:––")

    def test_transport_uses_reported_state_and_capabilities(self):
        actions = []
        self.player.command_requested.connect(actions.append)
        self.player.set_playback_state("playing")
        self.player.set_controls({"previous", "pause"})
        for button in (self.player.previous, self.player.toggle, self.player.next):
            button.click()
        self.assertEqual(actions, ["previous", "pause"])
        self.player.set_playback_state("paused")
        self.player.toggle.click()
        self.player.set_controls({"next", "play"})
        self.player.toggle.click()
        self.player.next.click()
        self.assertEqual(actions, ["previous", "pause", "play", "next"])
        self.player.set_playback_state("absent")
        self.assertFalse(self.player.next.isEnabled())
        self.assertTrue(self.player.windowFlags() & Qt.WindowDoesNotAcceptFocus)

    def test_record_rotates_only_during_playback_and_resumes_at_same_angle(self):
        record = self.player.record
        with patch("mini_player.time.monotonic", return_value=100.) as clock:
            self.player.set_playback_state("playing")
            start = record.grab().toImage()
            clock.return_value += .375
            spinning = record.grab().toImage()
            self.assertNotEqual(spinning, start)
            self.player.set_track(TrackInfo("下一首", 0, 180, 1, clock.return_value))
            self.player.set_playback_state("playing")
            self.assertEqual(record.grab().toImage(), spinning)
            self.player.set_playback_state("paused")
            clock.return_value += 19.25
            self.assertEqual(record.grab().toImage(), spinning)
            self.player.set_playback_state("playing")
            self.assertEqual(record.grab().toImage(), spinning)
            clock.return_value += .375
            self.assertNotEqual(record.grab().toImage(), spinning)

    def test_hidden_record_resumes_without_counting_hidden_time(self):
        record = self.player.record
        with patch("mini_player.time.monotonic", return_value=50.) as clock:
            self.player.set_playback_state("playing")
            clock.return_value += .75
            before_hide = record.grab().toImage()
            self.player.hide()
            self.assertFalse(any(timer.isActive() for timer in record.findChildren(QTimer)))
            clock.return_value += 11.375
            self.player.present()
            self.assertEqual(record.grab().toImage(), before_hide)
            clock.return_value += .375
            self.assertNotEqual(record.grab().toImage(), before_hide)

    def test_volume_setter_is_silent_and_drag_only_commits_once(self):
        values = []
        self.player.volume_requested.connect(values.append)
        self.player.set_controls({"volume"})
        self.assertFalse(self.player.volume.isEnabled())
        self.player.set_volume(36)
        self.assertTrue(self.player.volume.isEnabled())
        volume = self.player.volume
        self.assertEqual(values, [])
        QTest.mousePress(volume, Qt.LeftButton, pos=QPoint(12,11))
        QTest.mouseMove(volume, QPoint(41,11))
        self.player.set_volume(33)
        self.assertGreater(volume.sliderPosition(), 50)
        self.assertFalse(values)
        QTest.mouseRelease(volume, Qt.LeftButton, pos=QPoint(58,11))
        self.assertEqual(len(values), 1)
        self.assertGreater(values[0], 82)
        self.player.set_volume(None)
        self.assertFalse(volume.isEnabled())
        self.assertEqual(len(values), 1)

    def test_follows_pet_and_stops_clock_when_hidden(self):
        previous = self.player.pos()
        self.pet.move(self.pet.pos()+QPoint(36, 25))
        self.app.processEvents()
        self.assertNotEqual(self.player.pos(), previous)
        self.assertLess(self.player.geometry().bottom(), self.pet.geometry().top()+8)
        self.assertTrue(self.player.timer.isActive())
        self.player.hide()
        self.assertFalse(self.player.timer.isActive())

    def test_monitor_origin_and_top_edge_avoid_the_face(self):
        screen = QRect(-1280, -50, 1280, 720)
        size = QSize(248, 89)
        for pet in (QRect(-1080, 330, 270, 284), QRect(-1280, -50, 270, 284),
                    QRect(-270, -50, 270, 284)):
            card = QRect(_position(screen, pet, size), size)
            self.assertTrue(screen.contains(card))
            self.assertFalse(card.intersects(QRect(pet.center().x()-50, pet.y()+15, 100, 99)))

    def test_pajama_theme_matches_position_and_updates_visuals(self):
        self.player.set_track(TrackInfo("居家睡衣主题曲", 45, 180, 0))
        self.player.set_playback_state("playing")
        pos_hanfu = self.player.pos()
        size_hanfu = self.player.size()
        img_hanfu = self.player.grab().toImage()

        self.player.set_theme("pajama")
        self.app.processEvents()
        self.assertEqual(self.player.theme_key, "pajama")
        self.assertEqual(self.player.record.theme_key, "pajama")
        self.assertEqual(self.player.progress.theme_key, "pajama")
        self.assertEqual(self.player.pos(), pos_hanfu)
        self.assertEqual(self.player.size(), size_hanfu)
        self.assertNotEqual(self.player.grab().toImage(), img_hanfu)

        self.player.set_theme("kimono")
        self.app.processEvents()
        self.assertEqual(self.player.theme_key, "kimono")

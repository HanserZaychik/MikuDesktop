"""The carry preview exercises production motion without moving desktop windows."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from companion import ACTION_LABELS
from motion_preview import MotionPreview


class TouchPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.window = MotionPreview(Path(__file__).resolve().parents[1] / "assets")
        self.window.show()
        self.app.processEvents()
        self.window.stage.timer.stop()
        self.buttons = {b.text(): b for b in self.window.findChildren(QPushButton)}

    def tearDown(self):
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def test_carry_button_runs_lift_reverse_hover_and_landing_at_a_fixed_position(self):
        stage = self.window.stage
        original_engine = stage.motion
        original_position = stage.position
        original_window_position = self.window.pos()
        labels, inputs, mixes, cuddles = [], [], [], []
        stage.action_changed.connect(labels.append)
        stage.last_time = 10000
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()), \
                patch.object(stage.motion, "update", wraps=stage.motion.update) as update:
            clock.return_value = 10000
            QTest.mouseClick(self.buttons["拎起与放下"], Qt.LeftButton)
            self.assertEqual(self.window.mode.currentData(), "carry")
            for frame in range(int(stage.CARRY_DURATION*60)):
                clock.return_value = 10000+(frame+1)/60
                stage.advance()
                inputs.append(update.call_args.kwargs.copy())
                mixes.append(stage.pose.carry_mix)
                cuddles.append(stage.pose.cuddle)
                self.assertEqual(stage.position, original_position)
                self.assertEqual(self.window.pos(), original_window_position)
        self.assertIs(stage.motion, original_engine)
        self.assertEqual(labels, [cue[-1] for cue in stage.CARRY_CUES])
        self.assertTrue(all(item["locomotion_speed"] == 0 for item in inputs))
        self.assertGreater(max(item["carry_speed"] for item in inputs), 60)
        self.assertLess(min(item["carry_speed"] for item in inputs), -60)
        self.assertLess(min(item["carry_speed_y"] for item in inputs), -10)
        self.assertGreater(max(item["carry_speed_y"] for item in inputs), 20)
        self.assertTrue(all(item["dragging"] for item in inputs[:int(8.0*60)]))
        self.assertTrue(all(not item["dragging"] for item in inputs[int(8.2*60):]))
        self.assertTrue(all(item["carry_speed"] == item["carry_speed_y"] == 0
                            for item in inputs if not item["dragging"]))
        self.assertGreater(mixes[4*60], .95, "A motionless hover must still look held")
        self.assertGreater(cuddles[60], .9)
        self.assertEqual(inputs[2*60]["irritation"], 0)
        self.assertGreater(inputs[int(7.5*60)]["irritation"], .9)
        self.assertLess(cuddles[int(7.5*60)], .05)
        self.assertGreater(inputs[9*60]["irritation"], .9, "A long hold must leave a pout after release")
        self.assertEqual(inputs[-1]["irritation"], 0)
        self.assertLess(mixes[-1], .01, "The preview never finished putting her down")

    def test_action_button_leaves_carry_mode_and_releases_before_playing(self):
        stage = self.window.stage
        stage.last_time = 10000
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()):
            clock.return_value = 10000
            QTest.mouseClick(self.buttons["拎起与放下"], Qt.LeftButton)
            for frame in range(90):
                clock.return_value = 10000+(frame+1)/60
                stage.advance()
            self.assertGreater(stage.pose.carry_mix, .9)
            previous_carry_time = stage.carry_time
            with patch.object(stage.motion, "update", wraps=stage.motion.update) as update:
                QTest.mouseClick(self.buttons[ACTION_LABELS["headpat"]], Qt.LeftButton)
                self.assertEqual(self.window.mode.currentData(), "idle")
                for frame in range(2):
                    clock.return_value += 1/60
                    stage.advance()
                advanced = [call for call in update.call_args_list if call.args[0] > 0]
                self.assertEqual([call.kwargs["action"] for call in advanced], ["headpat", "none"])
                self.assertTrue(all(not call.kwargs["dragging"] for call in advanced))
                self.assertTrue(all(call.kwargs["carry_speed"] == call.kwargs["carry_speed_y"] == 0
                                    for call in advanced))
            self.assertEqual(stage.carry_time, previous_carry_time)

    def test_touch_demo_triggers_pat_protest_then_held_struggle_and_recovery(self):
        stage = self.window.stage
        labels = []
        stage.action_changed.connect(labels.append)
        button = self.buttons["连续摸头与久拎"]
        stage.last_time = 10000
        levels = {}
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()):
            clock.return_value = 10000
            QTest.mouseClick(button, Qt.LeftButton)
            self.assertEqual(self.window.mode.currentData(), "touch")
            for frame in range(1, int(stage.TOUCH_DURATION * 30)):
                clock.return_value = 10000 + frame / 30
                stage.advance()
                if frame % 15 == 0:
                    levels[frame / 30] = stage.pose.irritation, stage.pose.carry_mix, stage.pose.cuddle
            self.assertEqual(labels, [cue[-1] for cue in stage.TOUCH_CUES])
            self.assertEqual(levels[1][0], 0)
            self.assertGreater(levels[2.5][0], .60)
            self.assertLess(levels[9.5][0], .05)
            self.assertLess(levels[12][0], .05)
            self.assertGreater(levels[12][1], .9)
            self.assertGreater(levels[12][2], .9)
            self.assertGreater(levels[16][0], .45)
            self.assertGreater(levels[18][0], .94)
            self.assertLess(levels[18][2], .05)
            self.assertGreater(levels[19.5][0], .8)
            self.assertLess(levels[19.5][1], .1)
            self.assertLess(levels[25][0], .05)
            QTest.mouseClick(button, Qt.LeftButton)
            self.assertEqual(stage.touch_time, 0)
            clock.return_value += 1 / 30
            stage.advance()
            self.assertEqual(labels[-1], stage.TOUCH_CUES[0][-1])

    def test_hiding_carry_preview_pauses_sequence_and_resume_does_not_skip_phases(self):
        stage = self.window.stage
        QTest.mouseClick(self.buttons["拎起与放下"], Qt.LeftButton)
        stage.timer.start()
        QTest.qWait(100)
        self.window.hide()
        before = stage.carry_time
        self.assertFalse(stage.timer.isActive())
        QTest.qWait(150)
        self.assertEqual(stage.carry_time, before)
        self.window.present()
        QTest.qWait(90)
        self.assertGreater(stage.carry_time, before)
        self.assertLess(stage.carry_time-before, .20)
        self.assertTrue(stage.timer.isActive())


if __name__ == "__main__":
    unittest.main()

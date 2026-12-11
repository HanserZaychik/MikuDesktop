"""Cross-mode regressions for the desktop puppet, real eye artwork, and output size."""
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from activity_art import ActivityRenderer, LOOP_SECONDS, SLEEP_SECONDS
from motion import Pose
from rig import PuppetRenderer


class ActivityArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.puppet = PuppetRenderer(ROOT / "assets")
        cls.art = ActivityRenderer(ROOT / "assets", puppet=cls.puppet)

    def test_switching_preserves_daily_art_and_reuses_each_prepared_scene(self):
        sing = self.art.prepare("sing")
        sleep = self.art.prepare("sleep")
        self.assertIs(sing.puppet, self.puppet)
        self.assertIs(sleep.head, self.puppet.parts["head_closed"])
        self.assertIs(self.art.prepare("sing"), sing)
        self.assertIs(self.art.prepare("sleep"), sleep)
        with self.assertRaises(ValueError):
            self.art.prepare("normal")

    def test_both_irises_are_occluded_through_the_blink(self):
        # Draw in the native head texture's coordinate system. Inspect only
        # iris-coloured source pixels, well inside each eye's animated bounds.
        puppet = self.art.prepare("sing").puppet
        head = puppet.parts["head_open"]
        box = puppet.box("head_open")
        samples = []
        for bounds, opened, *_ in puppet.eyes:
            origin = (round(bounds[0]*head.width()), round(bounds[1]*head.height()))
            eye = []
            for y in range(8, opened.height()-8):
                for x in range(13, opened.width()-13):
                    r,g,b,_ = opened.pixelColor(x, y).getRgb()
                    if g > b+30 and r < g+10:
                        eye.append((origin[0]+x, origin[1]+y))
            self.assertGreater(len(eye), 150)
            samples.append(eye)

        counts = [[], []]
        for closure in (0., .25, .5, .75, 1.):
            face = QImage(head.size(), QImage.Format_ARGB32_Premultiplied)
            face.fill(Qt.transparent)
            p = QPainter(face)
            p.scale(head.width()/box.width(), head.height()/box.height())
            p.translate(-box.topLeft())
            puppet._head(p, Pose(blink=closure), False)
            p.end()
            for eye, remaining in zip(samples, counts):
                iris = 0
                for x, y in eye:
                    r,g,b,_ = face.pixelColor(x, y).getRgb()
                    iris += g > b+30 and r < g+10
                remaining.append(iris)
        for remaining in counts:
            self.assertEqual(remaining, sorted(remaining, reverse=True))
            self.assertLess(remaining[-1], remaining[0]*.04)
            self.assertGreater(remaining[0], remaining[2])
            self.assertGreater(remaining[2], remaining[-1])

    def test_both_complete_loops_render_on_transparent_fractional_dpi_canvas(self):
        for mode, duration in (("sleep", SLEEP_SECONDS), ("sing", LOOP_SECONDS)):
            with self.subTest(mode=mode):
                first = self.art.render(mode, 160, 0., 1.5)
                self.assertEqual(first, self.art.render(mode, 160, duration, 1.5))
                self.assertEqual(first.size().toTuple(), (240, 261))
                self.assertEqual(first.devicePixelRatio(), 1.5)
                for x, y in ((0,0), (239,0), (0,260), (239,260)):
                    self.assertEqual(first.pixelColor(x,y).alpha(), 0)


if __name__ == "__main__":
    unittest.main()

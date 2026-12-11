"""Sample the active eye texture at the same landmarks as the drawn character."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtWidgets import QApplication
    from motion import Pose
    from rig import PuppetRenderer


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's Qt virtual environment")
class SulkyEyeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.renderer = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")
        cls.head_box = cls.renderer.box("head_open")

    def frame(self, level, blink=0):
        return self.renderer.render(512, Pose(irritation=level, blink=blink), dpr=2)

    def rgb(self, image, x, y):
        # Map the native head art into this stationary, high-DPI desktop frame.
        px = round(2*(self.head_box.x() + x*self.head_box.width()/403))
        py = round(2*(5 + self.head_box.y() + y*self.head_box.height()/388))
        return image.pixelColor(px, py).getRgb()[:3]

    def lash_height(self, frame, x):
        for y in range(234, 275):
            r,g,b = self.rgb(frame,x,y)
            if r < 165 and g < 100 and b < 125 and r > g:
                return y
        self.fail(f"No upper lash at x={x}")

    def test_third_pat_furrows_both_eyes_and_full_pout_keeps_a_rounded_lid(self):
        neutral, third, full = [self.frame(strength) for strength in (0, .84, 1)]
        def height(frame, x):
            return sum(self.lash_height(frame, x+i) for i in range(-2, 3))/5
        for outer, inner in ((131,161), (278,246)):
            neutral_tilt, third_tilt, full_tilt = [
                height(frame, inner) - height(frame, outer) for frame in (neutral, third, full)
            ]
            self.assertGreater(third_tilt - neutral_tilt, 5.5)
            self.assertTrue(2 < third_tilt <= full_tilt < 9)
            # The upper lash bows above its chord instead of cutting straight
            # across the iris when she reaches maximum irritation.
            chord = (height(full, inner) + height(full, outer)) / 2
            self.assertGreater(chord - height(full, (outer+inner)//2), 1)

    def test_synchronized_blinks_have_one_moving_lash_above_each_iris(self):
        for x in (152,252):
            iris_counts = []
            for closure in (0,.45,.75,1):
                frame = self.frame(1, closure)
                iris = 0
                for u in range(x-9,x+10):
                    for v in range(240,284):
                        r,g,b = self.rgb(frame,u,v)
                        iris += g>b+30 and b<182 and (g>r+6 or r>195 and g>170)
                iris_counts.append(iris)
                if closure in (.45,.75):
                    # Two separate lashes would leave a second dark band across
                    # the exposed iris as the moving lid approached the old one.
                    ink = []
                    for y in range(237,284):
                        r,g,b = self.rgb(frame,x,y)
                        if r<150 and g<100 and b<120 and r>g:
                            ink.append(y)
                    self.assertTrue(ink)
                    self.assertFalse(any(b-a>3 for a,b in zip(ink,ink[1:])))
            self.assertGreater(iris_counts[0],iris_counts[1])
            self.assertGreater(iris_counts[1],iris_counts[2])
            self.assertEqual(iris_counts[-1],0)

    def test_onset_preserves_neutral_eyes_before_the_furrow_builds(self):
        neutral = self.frame(0)
        distances = []
        for strength in (.002,.10,.84):
            frame = self.frame(strength)
            total = sum(abs(a-b) for x in range(116,295,2) for y in range(212,284,2)
                        for a,b in zip(self.rgb(neutral,x,y),self.rgb(frame,x,y)))
            distances.append(total)
        self.assertLess(distances[0], distances[1]*.1)
        self.assertLess(distances[1], distances[2]*.25)

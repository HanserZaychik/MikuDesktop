import importlib.util
import math
import os
from pathlib import Path
from random import Random
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from behavior import TouchMood
    from motion import MotionEngine
    from rig import PuppetRenderer


@unittest.skipUnless(HAS_QT, "Requires the desktop pet's Qt environment")
class CuddleEyeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(ROOT / "assets")
        cls.box = cls.rig.box("head_open")

    def native_head(self, pose):
        # Stabilise the moving head for pixel measurements, while the production
        # painter still receives the actual drag, blink, gaze and irritation.
        frame = QImage(403, 388, QImage.Format_ARGB32_Premultiplied)
        frame.fill(Qt.transparent)
        p = QPainter(frame)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.scale(403/self.box.width(), 388/self.box.height())
        p.translate(-self.box.x(), -self.box.y())
        inverse, ok = self.rig._head_transform(pose).inverted()
        self.assertTrue(ok)
        p.setWorldTransform(inverse, True)
        self.rig._head(p, pose, False)
        p.end()
        return frame

    @staticmethod
    def distance_to_line(x, y, tip_x, tip_y, dx, dy):
        # Include the two round ends in the uniform-width stroke measurement.
        t = max(0., min(1., ((x-tip_x)*dx+(y-tip_y)*dy)/(dx*dx+dy*dy)))
        return math.hypot(x-tip_x-t*dx, y-tip_y-t*dy)

    def assert_clean_fold(self, pose):
        self.assertTrue(pose.cuddle_eyes)
        frame = self.native_head(pose)
        self.assertEqual(self.iris_pixels(frame), 0)
        for tip, y0, sign in ((169.5,264,-1), (236.5,263,1)):
            for offset in range(37):
                x = int(tip+sign*offset)
                for y in range(243,284):
                    distance = min(self.distance_to_line(x+.5,y+.5,tip,y0,sign*dx,dy)
                                   for dx,dy in ((40,-20), (35,16)))
                    color = frame.pixelColor(x,y).getRgb()[:3]
                    if distance > 5.8:
                        # The underlying portrait has no lashes or iris around
                        # either arm, including when the native blink is shut.
                        self.assertGreater(min(color), 163, (x,y,distance,color))
                        self.assertGreater(color[0], 207, (x,y,distance,color))
            def bands(offset):
                x = int(tip+sign*offset)
                runs = []
                for y in range(240,284):
                    r,g,b,_ = frame.pixelColor(x,y).getRgb()
                    if r<171 and g<125 and b<130:
                        if runs and runs[-1][-1] == y-1:
                            runs[-1].append(y)
                        else:
                            runs.append([y])
                return runs
            self.assertEqual(len(bands(2)), 1)
            for offset in (13,18,24,29):
                upper, lower = bands(offset)
                self.assertLess(abs(sum(upper)/len(upper)-(y0-.5*offset)), 2.5)
                self.assertLess(abs(sum(lower)/len(lower)-(y0+.46*offset)), 2.5)
            # Both arms taper and the lower arm ends a little sooner; the
            # brush also lightens towards the temple rather than using one ink.
            belly = bands(22)
            self.assertLess(len(bands(38)[0]), len(belly[0]))
            self.assertLess(len(bands(33)[1]), len(belly[1]))
            self.assertEqual(len(bands(38)), 1)
            def red_at_upper_midline(offset):
                ys = bands(offset)[0]
                return frame.pixelColor(int(tip+sign*offset), ys[len(ys)//2]).red()
            self.assertGreater(red_at_upper_midline(34)-red_at_upper_midline(13), 14)

    def test_pickup_blink_hold_and_last_pre_pout_frame_use_the_same_painted_fold(self):
        engine, mood = MotionEngine(Random(23)), TouchMood()
        for i in range(3):
            engine.update(1/60, action="blink" if i == 0 else "none")
        mood.begin_drag(0)
        held = [engine.update(1/60, dragging=True, gaze=(.6,-.4), carry_speed=140,
                              irritation=mood.level(i/60)) for i in range(1,250)]
        switch = next(i for i,pose in enumerate(held) if not pose.cuddle_eyes)
        self.assertGreater(held[1].blink, .9)
        self.assertGreater(held[switch-1].irritation, .1)
        for i in (0,1,12,40,95,switch-1):
            with self.subTest(frame=i):
                self.assert_clean_fold(held[i])
        # The ordinary blink can still be shut on the first angry frame. The
        # pickup drawing must already be gone before its native irises reopen.
        active = self.native_head(held[switch-1])
        inactive = self.native_head(held[switch])
        for x,y in ((148,254),(148,273),(258,253),(258,272)):
            self.assertGreater(sum(abs(a-b) for a,b in zip(active.pixelColor(x,y).getRgb(),
                                                            inactive.pixelColor(x,y).getRgb())), 80)
        self.assertGreater(max(self.iris_pixels(self.native_head(p)) for p in held[switch:switch+12]),100)
        self.assertTrue(all(not pose.cuddle_eyes for pose in held[switch:]))

    @staticmethod
    def iris_pixels(frame):
        count = 0
        for x in (*range(142,160), *range(245,263)):
            for y in range(240,282):
                r,g,b,_ = frame.pixelColor(x,y).getRgb()
                count += g>b+30 and b<182 and (g>r+6 or r>195 and g>170)
        return count

    def test_short_release_restores_the_native_eyes_on_the_first_display_frame(self):
        engine = MotionEngine(Random(16))
        for _ in range(35):
            held = engine.update(1/60, dragging=True)
        self.assert_clean_fold(held)
        released = engine.update(0, dragging=False)
        self.assertFalse(released.cuddle_eyes)
        self.assertGreater(released.cuddle, .9)
        self.assertGreater(self.iris_pixels(self.native_head(released)), 100)

    def test_outer_strokes_are_distinct_and_join_next_to_the_nose_at_desktop_size(self):
        pose = MotionEngine(Random(5)).update(0, dragging=True)
        self.assertTrue(pose.cuddle_eyes)
        for size in (160,270):
            frame = self.rig.render(size,pose)
            def bands(native_x):
                x = round(size*(self.box.x()+native_x*self.box.width()/403)/512)
                def y(v):
                    return round(5+size*(self.box.y()+v*self.box.height()/388)/512)
                runs = []
                for py in range(y(237),y(286)):
                    r,g,b,_ = frame.pixelColor(x,py).getRgb()
                    if r<178 and g<144 and b<153 and r>g+10:
                        if runs and runs[-1][-1] == py-1:
                            runs[-1].append(py)
                        else:
                            runs.append([py])
                return runs
            for outside, inside in ((145,166), (261,240)):
                outer, inner = bands(outside), bands(inside)
                with self.subTest(size=size, outer=outside):
                    self.assertEqual(len(outer), 2)
                    self.assertGreater(outer[1][0]-outer[0][-1], size/65)
                    self.assertEqual(len(inner), 1)
                    self.assertLess(outer[0][-1], inner[0][0])
                    self.assertGreater(outer[1][0], inner[0][-1])

"""The seated legs must stay joined to the petticoat throughout both swings."""
import math
import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from motion import Pose
from rig import PuppetRenderer
import screen_edge as edge


def alpha_plane(width, dpr, draw):
    image = QImage(round(width*dpr), round((width+14)*dpr), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
    p.translate(0, 5)
    p.scale(width/512, width/512)
    draw(p)
    p.end()
    return bytes(image.constBits())[3::4]


class SeatedLegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.renderer = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")

    def test_ankle_ribbon_and_shoe_keep_the_original_pixels(self):
        rig = self.renderer
        for side in ("left", "right"):
            original = rig.parts[side+"_foot"]
            padded, _ = edge._seated_shin(rig, side)
            extra = padded.height()-original.height()
            y = round(original.height()*.22)
            self.assertEqual(original.copy(0, y, original.width(), original.height()-y),
                             padded.copy(0, extra+y, padded.width(), original.height()-y))

    def test_knees_stay_covered_and_each_shin_runs_to_its_shoe(self):
        rig = self.renderer
        def skip(*_):
            pass
        high_alpha = bytes(int(value >= 200) for value in range(256))
        times = [frame / 30 for frame in range(16)] + [frame / 15 for frame in range(8, 65)]
        for size, dpr in ((180, 1.), (270, 1.5), (445, 2.)):
            width = round(size*dpr)
            for t in times:
                pose = Pose(bob=2*math.sin(5*t), breath=math.cos(3*t))
                with patch.object(edge, "_sitting_leg", skip), patch.object(rig, "_head", skip), patch.object(rig, "_hair", skip):
                    gown = alpha_plane(size, dpr, lambda p: edge._sit(rig, p, pose, t, False))
                amplitude = edge._ease(t/edge.SETTLE_SECONDS)
                for side, sign in (("left", -1), ("right", 1)):
                    phase = .25*math.sin(t*1.2) if sign == -1 else 2.14
                    def draw_leg(p):
                        p.translate(0, pose.bob*.4)
                        edge._sitting_leg(rig, p, side, sign, math.sin(t*3.35+phase), amplitude)
                    pixels = alpha_plane(size, dpr, draw_leg).translate(high_alpha)
                    rows = []
                    for y in range(int(width*.64), len(pixels)//width):
                        row = pixels[y*width:(y+1)*width]
                        left = row.find(b"\x01")
                        if left >= 0:
                            rows.append((y, left, row.rfind(b"\x01")))
                    with self.subTest(size=size, dpr=dpr, t=t, side=side):
                        self.assertGreater(len(rows), .12*width)
                        for y, left, right in rows:
                            if y-rows[0][0] > max(1, round(4*width/512)):
                                break
                            # The entire cut edge is UNDER opaque kimono at every
                            # angle, including the previously exposed outer corner.
                            for x in range(left, right+1):
                                if pixels[y*width+x]:
                                    self.assertGreaterEqual(gown[y*width+x], 220)
                        for (y, left, right), (next_y, l2, r2) in zip(rows, rows[1:]):
                            self.assertEqual(next_y, y+1)
                            self.assertLessEqual(max(left,l2), min(right,r2))

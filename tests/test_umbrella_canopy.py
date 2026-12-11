"""Check the painted canopy and its shaft against their common centreline."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from motion import Pose
from seasonal_art import _paper, _umbrella, grip_point, shelter_pose


class UmbrellaCanopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_painted_rim_ribs_print_and_drops_are_pixel_mirrors(self):
        paper = _paper()
        self.assertEqual(paper, paper.flipped(Qt.Horizontal))
        # Both outer panels and their paired jade pendants contain artwork.
        for x in (-191,191):
            self.assertGreater(paper.pixelColor(round(paper.width()/2+x*3),222).alpha(),160)

    def test_deployed_outline_and_pole_share_one_axis_at_every_scale(self):
        for size,dpr in ((180,1.),(300,1.5),(445,2.)):
            unit = size*dpr/512
            widths = {}
            for opening in (.2,.5,.67,.80,.92,1.):
                with self.subTest(size=size,dpr=dpr,opening=opening):
                    pose = shelter_pose(Pose(time=3.35,breath=.8),opening)
                    axis = grip_point(pose,opening).x()*unit
                    image = QImage(round(size*dpr),round(size*dpr),QImage.Format_ARGB32_Premultiplied)
                    image.fill(Qt.transparent)
                    p = QPainter(image)
                    p.setRenderHint(QPainter.Antialiasing)
                    p.scale(unit,unit)
                    _umbrella(p,pose,opening)
                    p.end()
                    alpha = bytes(image.constBits())[3::4]
                    lut = bytes(int(a > 24*opening) for a in range(256))
                    binary = alpha.translate(lut)
                    width = image.width()
                    extents = []
                    # The bundled paper reaches farther down the pole than
                    # the deployed canopy does. Sample down to the bare shaft.
                    for y in range(0,round(unit*(grip_point(pose,opening).y()-32))):
                        row = binary[y*width:(y+1)*width]
                        x0,x1 = row.find(b"\x01"),row.rfind(b"\x01")
                        if x0 < 0:
                            continue
                        self.assertGreater(y,0)
                        self.assertGreater(x0,0)
                        self.assertLess(x1,width-1)
                        extents.append((x0,x1))
                    left = min(x0 for x0,x1 in extents)
                    right = max(x1 for x0,x1 in extents)
                    self.assertAlmostEqual((left+right+1)/2,axis,delta=1.1)
                    widths[opening] = (right-left+1)/unit
                    # This row lies below the paper. A narrow pole continues
                    # vertically down from the apex into the curled hand.
                    lshaft,rshaft = extents[-1]
                    self.assertAlmostEqual((lshaft+rshaft+1)/2,axis,delta=1.)
                    self.assertLess((rshaft-lshaft+1)/unit,8)
            self.assertLess(max(widths[.2],widths[.5],widths[.67]),widths[1.]*.32)
            self.assertLess(widths[.67],widths[.80])
            self.assertLess(widths[.80],widths[.92])
            self.assertGreater(widths[1.],388)

import json
import math
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QPointF, QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from sleep_performance import SLEEP_SECONDS, SleepPerformance


class SleepPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.scene = SleepPerformance(ROOT/"assets")

    def test_uses_the_original_closed_eye_atlas_cel_with_a_rigid_head(self):
        cfg = json.loads((ROOT/"assets"/"rig.json").read_text(encoding="utf8"))
        atlas = QImage(str(ROOT/"assets"/cfg["image"]))
        raw = atlas.copy(*cfg["parts"]["head_closed"]["source"])
        self.assertEqual(raw.convertToFormat(self.scene.head.format()), self.scene.head)
        span = None
        for t in (0, 2.4, 5.3, 7.9, 10.5, 14):
            m = self.scene._head_matrix(self.scene._motion(t))
            a, b, c = (m.map(QPointF(x,y)) for x,y in ((143,276),(263,276),(203,276+math.sqrt(3)*60)))
            lengths = [math.hypot(v.x()-u.x(), v.y()-u.y()) for u,v in ((a,b),(a,c),(b,c))]
            self.assertAlmostEqual(max(lengths),min(lengths),places=7)
            if span is None:
                span = lengths[0]
            self.assertAlmostEqual(span,lengths[0],places=7)

    def test_quilt_plush_and_sleeve_move_while_the_bed_stays_put(self):
        size = 420
        a,b = (self.scene.render(size,t) for t in (1.,3.1))
        scale = size*.92/1536
        def delta(x,y,w,h):
            area = QRect(round(.04*size+x*scale),round(size*.97+5+(y-1024)*scale),
                         round(w*scale),round(h*scale))
            crops = (a.copy(area), b.copy(area))
            l,r = (bytes(crop.constBits()) for crop in crops)
            return sum(abs(i-j)>6 for i,j in zip(l,r))/len(l)
        for fixed in ((117,207,46,37),(76,797,18,47),(1300,812,56,45),(1083,953,34,25)):
            with self.subTest(frame=fixed):
                self.assertEqual(delta(*fixed),0)
        for moving in ((449,463,121,90),(474,583,104,61),(804,535,199,121),(855,282,130,70)):
            with self.subTest(fabric=moving):
                self.assertGreater(delta(*moving),.025)

    def test_plush_ear_stays_in_front_of_the_head_as_she_nuzzles_it(self):
        size = 700
        scale = size*.92/1536
        for t in (0,3,7.4,9.4,12.1):
            x, y = 398, 366
            # The interior embroidery is rose. The original head under that
            # point is aqua hair, so a broken draw order is directly visible.
            image = self.scene.render(size,t)
            px,py = round(size*.04+x*scale),round(size*.97+5+(y-1024)*scale)
            colors = [image.pixelColor(i,j) for i in range(px-1,px+2) for j in range(py-1,py+2)]
            self.assertGreater(sum(c.red()-c.green() for c in colors)/len(colors), 18)

    def test_loop_and_transparent_bounds_at_fractional_dpi(self):
        a,b = (self.scene.render(180,t,1.5) for t in (0,SLEEP_SECONDS))
        self.assertEqual(a,b)
        self.assertEqual(a.devicePixelRatio(),1.5)
        self.assertEqual(a.size().toTuple(),(270,291))
        for x,y in ((0,0),(269,0),(0,290),(269,290)):
            self.assertEqual(a.pixelColor(x,y).alpha(),0)

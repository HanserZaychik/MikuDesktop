import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from christmas_stocking import GIFT_SECONDS, paint_stocking, stocking_bounds, stocking_hit
from sleep_performance import bed_transform


class StockingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def frame(self, size, dpr, *, filled=False, age=None):
        frame = QImage(round(size*dpr), round((size+14)*dpr), QImage.Format_ARGB32_Premultiplied)
        frame.setDevicePixelRatio(dpr)
        frame.fill(Qt.transparent)
        with QPainter(frame) as p:
            paint_stocking(p, size, 1., filled=filled, gift_age=age)
        return frame

    def test_clickable_at_the_bed_foot_on_all_pet_sizes(self):
        for size in (160, 270, 440):
            with self.subTest(size=size):
                box = stocking_bounds(size)
                self.assertTrue(stocking_hit(size, box.center()))
                self.assertFalse(stocking_hit(size, bed_transform(size).map(QPointF(548, 327))))
                self.assertFalse(stocking_hit(size, QPointF(size-1, size+12)))
                self.assertGreater(box.left(), size*.70)
                self.assertLess(box.bottom(), size+14)
                # The fixed loop remains on the rail across resolutions.
                self.assertTrue(box.contains(bed_transform(size).map(QPointF(1420, 581))))

    def test_entering_parcel_settles_and_remains_after_reopening(self):
        empty = self.frame(270, 1.)
        self.assertEqual(empty, self.frame(270, 1., filled=True, age=0.))
        falling = self.frame(270, 1., filled=True, age=.35)
        landing = self.frame(270, 1., filled=True, age=1.)
        full = self.frame(270, 1., filled=True)
        for a, b in ((empty, falling), (falling, landing), (landing, full), (empty, full)):
            self.assertNotEqual(a, b)
        self.assertEqual(full, self.frame(270, 1., filled=True, age=GIFT_SECONDS))
        self.assertEqual(full, self.frame(270, 1., filled=True, age=60.))

    def test_dropping_a_parcel_never_overlays_the_face_or_fufu(self):
        for size, dpr in ((160, 1.), (270, 1.5), (440, 2.)):
            for age in (None, .3, .8, 1.4):
                with self.subTest(size=size, age=age):
                    frame = self.frame(size, dpr, filled=True, age=age)
                    check = frame.copy(QRect(0, 0, round(size*dpr*.64), frame.height()))
                    blank = QImage(check.size(), check.format())
                    blank.setDevicePixelRatio(dpr)
                    blank.fill(Qt.transparent)
                    self.assertEqual(blank, check)

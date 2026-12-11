import os
from pathlib import Path
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from festival_costume import costume_rig
from focus_performance import FIRST_TURN, FocusPerformance, _page_drawing
from rig import PuppetRenderer


class FocusPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = Path(__file__).resolve().parents[1]/"assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.study = FocusPerformance(cls.assets,cls.puppet)

    def test_study_and_lamp_preserve_canvas_and_transparent_corners(self):
        for size, ratio in ((160,1.), (270,1.5), (440,2.)):
            for lamp in (False,True):
                frame = self.study.render(size,3,ratio,lamp_on=lamp)
                self.assertEqual(frame.size().toTuple(),(round(size*ratio),round((size+14)*ratio)))
                self.assertEqual(frame.devicePixelRatio(),ratio)
                for x in (0,frame.width()-1):
                    for y in (0,frame.height()-1):
                        self.assertEqual(frame.pixelColor(x,y).alpha(),0)
        day = self.study.render(512,1.)
        night = self.study.render(512,1.,lamp_on=True)
        # Amber light extends into previously clear air by the brass shade.
        self.assertEqual(day.pixelColor(30,322).alpha(),0)
        self.assertGreater(night.pixelColor(30,322).alpha(),10)
        self.assertNotEqual(day.pixelColor(84,365),night.pixelColor(84,365))

    def test_page_and_turning_wrist_move_together_and_rest_lifts_the_head(self):
        still = self.study.render(512,FIRST_TURN)
        turning = self.study.render(512,FIRST_TURN+.58)
        rest = self.study.render(512,FIRST_TURN+.58,on_break=True)
        for region in (QRect(252,338,74,31),QRect(337,330,27,18)):
            self.assertNotEqual(turning.copy(region),still.copy(region))
            resting_crops = rest.copy(region), still.copy(region)
            left,right = (bytes(crop.constBits()) for crop in resting_crops)
            self.assertLessEqual(max(abs(a-b) for a,b in zip(left,right)),3)
        self.assertNotEqual(rest.copy(QRect(180,134,150,71)),turning.copy(QRect(180,134,150,71)))

    def test_festival_dye_changes_sleeves_and_preserves_book_and_hand(self):
        festive = FocusPerformance(self.assets,costume_rig(self.puppet,"new_year"))
        for source_x,source_y in ((780,750),(1300,750)):
            x,y = round(source_x*.75),round(source_y*.75)
            self.assertEqual(self.study.reader.pixelColor(x,y),festive.reader.pixelColor(x,y))
        self.assertNotEqual(self.study.reader.pixelColor(810,438),festive.reader.pixelColor(810,438))
        ordinary = _page_drawing(self.study.directory, "", 27)
        holiday = _page_drawing(self.study.directory, "new_year", 27)
        for xy in ((225,231),(285,153)):  # lifted paper face and pinching knuckle
            self.assertEqual(ordinary.pixelColor(*xy),holiday.pixelColor(*xy))
        self.assertNotEqual(ordinary.pixelColor(395,161),holiday.pixelColor(395,161))

    def test_open_spread_and_both_faces_of_the_turn_are_unprinted(self):
        # These rectangles used to contain dense colored embroidery on the
        # open spread. Their only contrast now comes from the grain of paper.
        for x, y, w, h in ((285,570,225,64),(621,589,249,49)):
            colors = [self.study.reader.pixelColor(i,j) for i in range(x,x+w,3) for j in range(y,y+h,3)]
            self.assertTrue(all(c.red() > c.green() > c.blue() for c in colors))
            self.assertLess(max(c.green() for c in colors)-min(c.green() for c in colors),22)
        # These two locations follow opposite sides of the lifted page in the
        # real production exposures. Both must remain normally lit plain paper.
        for frame, center in ((27,(222,230)),(39,(196,244))):
            cel = _page_drawing(self.study.directory, "", frame)
            x,y = center
            colors = [cel.pixelColor(i,j) for i in range(x-5,x+6) for j in range(y-4,y+5)]
            self.assertTrue(all(c.alpha()>245 and c.red()>=c.green()>=c.blue() for c in colors))
            self.assertGreater(min(c.green() for c in colors),195)

    def test_fingertips_carry_the_corner_across_the_spine_before_returning(self):
        # Sample skin inside the grasp, on alternate sides of the book's x=256 spine.
        samples = ((12,(411,163)),(27,(285,153)),(39,(200,185)),(51,(320,216)))
        for i,(frame, point) in enumerate(samples):
            drawing=_page_drawing(self.study.directory,"",frame)
            skin=drawing.pixelColor(*point)
            self.assertGreater(skin.alpha(),245)
            self.assertGreater(skin.red()-skin.green(),20)
            other=samples[(i+2)%len(samples)][0]
            uncovered=_page_drawing(self.study.directory,"",other).pixelColor(*point)
            self.assertNotEqual(skin,uncovered)


if __name__ == "__main__":
    unittest.main()

import os
from pathlib import Path
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")

from PySide6.QtCore import QPointF, QRect
from PySide6.QtWidgets import QApplication

from motion import Pose
from swing_art import (SWING_PERIOD, SwingPerformance, _frame, swing_head_anchor,
                       swing_rider_contact)


class SwingArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        cls.assets=Path(__file__).resolve().parents[1]/"assets"
        cls.swing=SwingPerformance(cls.assets)

    def frame(self, fraction):
        return _frame(SWING_PERIOD*fraction,self.swing.registration)

    def test_edges_stay_clear_and_fixed_brackets_remain_at_each_scale(self):
        for size,dpr in ((160,1.),(270,1.5),(440,2.)):
            start=self.swing.render(size,0.,dpr)
            self.assertEqual(start.size().toTuple(),(round(size*dpr),round((size+14)*dpr)))
            self.assertEqual(start.devicePixelRatio(),dpr)
            for part in (.75,1.,1.25,1.5):
                drawn=self.swing.render(size,part*SWING_PERIOD,dpr)
                self.assertEqual(drawn.copy(0,0,drawn.width(),1),start.copy(0,0,start.width(),1))
                top=[x for x in range(drawn.width()) if drawn.pixelColor(x,0).alpha()>20]
                self.assertTrue(any(x<drawn.width()/2 for x in top))
                self.assertTrue(any(x>drawn.width()/2 for x in top))
                for x in (0,drawn.width()-1):
                    self.assertTrue(all(drawn.pixelColor(x,y).alpha()==0 for y in range(drawn.height())))
                self.assertTrue(all(drawn.pixelColor(x,drawn.height()-1).alpha()==0 for x in range(drawn.width())))

    def test_both_ends_rise_and_painted_pose_itself_changes_in_perspective(self):
        far,mid,near=[self.frame(p) for p in (.75,1.,1.25)]
        self.assertGreater(mid.seat_y,max(far.seat_y,near.seat_y)+25)
        self.assertLess(near.scale/far.scale,1.28)
        self.assertGreater(near.scale,far.scale)
        # These displacements are measured on the drawing before perspective.
        self.assertGreater(far.marks["chin"][1]-near.marks["chin"][1],55)
        self.assertGreater(mid.marks["left-toe"][1]-far.marks["left-toe"][1],72)
        self.assertGreater(mid.marks["left-toe"][1]-near.marks["left-toe"][1],45)
        for frame in (far,mid,near):
            self.assertLess(abs((frame.mark("left-knot").x()+frame.mark("right-knot").x())/2.-256),7)
        # The full body contains an opaque hem hiding both feet at the rear,
        # and an opaque sage-colored sole facing the viewer at the front.
        front=self.swing.render(512,1.25*SWING_PERIOD)
        foot=near.project(QPointF(341.,581.)).toPoint()
        sole=front.pixelColor(foot)
        self.assertGreater(sole.alpha(),245)
        self.assertGreater(sole.green(),sole.red()-5)

    def test_actual_grips_shoes_and_face_are_touchable_throughout_the_arc(self):
        for part in (.72,.82,.95,1.,1.15,1.25):
            frame=self.frame(part)
            img=self.swing.render(512,part*SWING_PERIOD)
            crown=swing_head_anchor(512,part*SWING_PERIOD)
            hit=swing_rider_contact(512,part*SWING_PERIOD,crown)
            self.assertAlmostEqual(hit.x(),256.,delta=15)
            self.assertAlmostEqual(hit.y(),15.,delta=1.5)
            for sign in ("left","right"):
                grip=frame.mark(sign+"-grip").toPoint()
                self.assertGreater(img.pixelColor(grip).alpha(),230)
                colors=[img.pixelColor(grip.x()+i,grip.y()+j) for i in range(-4,5) for j in range(-4,5)]
                self.assertTrue(any(c.red()>c.green()+9 and c.red()>177 for c in colors))
                toe=frame.mark(sign+"-toe")
                self.assertGreater(swing_rider_contact(512,part*SWING_PERIOD,toe).y(),475)

    def test_hair_sleeves_and_foot_timing_differ_between_passes_at_same_depth(self):
        a,b=(self.swing.render(512,t*SWING_PERIOD) for t in (1.,1.5))
        self.assertNotEqual(a.copy(QRect(75,225,94,138)),b.copy(QRect(75,225,94,138)))
        self.assertNotEqual(a.copy(QRect(196,390,118,85)),b.copy(QRect(196,390,118,85)))

    def test_painted_blink_mouth_and_pout_have_separate_live_cels(self):
        t=SWING_PERIOD
        frame=self.frame(1.)
        plain=self.swing.render(512,t)
        closed=self.swing.render(512,t,pose=Pose(blink=1.))
        talk=self.swing.render(512,t,pose=Pose(mouth_open=.8),speaking=True)
        pout=self.swing.render(512,t,pose=Pose(irritation=.8))
        changed=lambda a,b: a.copy(QRect(174,133,164,119))!=b.copy(QRect(174,133,164,119))
        self.assertTrue(changed(plain,closed))
        self.assertTrue(changed(plain,talk))
        self.assertTrue(changed(plain,pout))
        self.assertEqual(closed.copy(QRect(80,305,350,107)),plain.copy(QRect(80,305,350,107)))
        self.assertEqual(frame.marks["eyes"][1]<frame.marks["mouth"][1],True)

    def test_festival_dyes_registered_robe_but_preserves_face_and_wood(self):
        other=SwingPerformance(self.assets,SimpleNamespace(festival_key="new_year"))
        for t in (.75*SWING_PERIOD,1.07*SWING_PERIOD):
            base=self.swing.render(512,t)
            red=other.render(512,t)
            frame=_frame(t,other.registration)
            silk=frame.project(QPointF(298.,469.)).toPoint()
            self.assertNotEqual(base.pixelColor(silk),red.pixelColor(silk))
            mouth=frame.mark("mouth-bottom").toPoint()
            self.assertEqual(base.pixelColor(mouth),red.pixelColor(mouth))
            wood=frame.project(QPointF(228.,597.)).toPoint()
            self.assertEqual(base.pixelColor(wood),red.pixelColor(wood))

    def test_decoder_cache_is_bounded_after_a_whole_cycle(self):
        for t in range(32):
            self.swing.render(180,SWING_PERIOD*(1+t/32))
        self.assertLessEqual(len(self.swing.cache),12)


if __name__=="__main__":
    unittest.main()

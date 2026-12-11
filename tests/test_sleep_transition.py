"""Original face identity, knuckle registration, reaching height and endpoint frames."""
import math
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication
from festival_costume import costume_rig
from rig import PuppetRenderer
from sleep_transition import BEDTIME_SECONDS, WAKE_SECONDS, SleepTransition, _bedtime, _wake


class SleepTransitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(ROOT/"assets")
        cls.scene = SleepTransition(cls.rig)

    def test_knuckles_follow_the_closed_eyelid_during_two_rubs(self):
        positions = []
        for t in (2.2, 2.4, 2.6, 2.9, 3.1, 3.3):
            pose, arms, curl, rub, phase = _bedtime(t)
            self.assertAlmostEqual(curl, 1.)
            self.assertEqual(pose.blink, 1.)
            eye = self.rig._head_transform(pose).map(QPointF(225,176))
            target = eye + QPointF(2.7*math.sin(phase)*rub,1.65*math.cos(phase)*rub)
            mapping = self.scene._arm_mapping(0, arms[0], target, 1., 0.)
            knuckle = QPointF(*mapping((159-84)/411,(467-275)/513))
            self.assertLess((knuckle-target).manhattanLength(), .01)
            positions.append(knuckle.x()-eye.x())
        self.assertGreater(max(positions)-min(positions), 4.)

    def test_festival_print_stays_on_moving_cloth_and_preserves_both_kinds_of_hand(self):
        festive = SleepTransition(costume_rig(self.rig, "new_year"))
        self.assertNotEqual(festive.body, self.scene.body)
        self.assertEqual(festive.eyes, self.scene.eyes)
        for i, (original, changed) in enumerate(zip(self.scene.arms, festive.arms)):
            x = 300 if i == 1 else 110
            self.assertEqual(changed.pixelColor(x, 177), original.pixelColor(x, 177))
            self.assertNotEqual(changed.pixelColor(200, 195), original.pixelColor(200, 195))
        for kind in ("bedtime", "wake"):
            self.assertNotEqual(festive.render(kind, 270, 2.5), self.scene.render(kind, 270, 2.5))

    def test_waking_hands_extend_up_and_out_past_both_temples(self):
        pose, angles, *_ = _wake(2.3)
        self.assertGreater(pose.mouth_open, .32)
        hands = []
        for side, lift in enumerate(angles):
            source_x = 1118 if side else 136
            start = 759 if side else 84
            u,v = (source_x-start)/411, (462-275)/513
            mapping = self.scene._arm_mapping(side,lift,QPointF(),0.,1.)
            hands.append(mapping(u,v))
        self.assertGreater(hands[1][0]-hands[0][0], 225)
        self.assertLess(max(y for _,y in hands), 141)

    def test_slow_lids_start_and_end_in_the_native_cels_and_occlude_both_irises(self):
        texture = self.scene.eyes
        for x,w in ((108,71),(228,65)):
            for level,key in ((0,"head_open"),(35,"head_closed")):
                tile = texture.copy((level%6)*190+x-105,(level//6)*77+4,w,67)
                original = self.rig.parts[key].copy(x,222,w,67)
                self.assertEqual(tile,original)
            counts=[]
            for level in (0,7,14,21,28,35):
                tile = texture.copy((level%6)*190+x-105,(level//6)*77+14,w,52)
                count=0
                for y in range(tile.height()):
                    for px in range(12,w-12):
                        r,g,b,_ = tile.pixelColor(px,y).getRgb()
                        count += g>b+30 and r<g+10
                counts.append(count)
            self.assertEqual(counts,sorted(counts,reverse=True))
            self.assertGreater(counts[0],250)
            self.assertLess(counts[-1],counts[0]*.04)

    def test_finite_gestures_settle_on_a_transparent_high_dpi_canvas(self):
        for kind, duration in (("bedtime", BEDTIME_SECONDS), ("wake", WAKE_SECONDS)):
            initial, last = (self.scene.render(kind,200,t,1.5) for t in (0.,duration))
            self.assertEqual(last,self.scene.render(kind,200,duration+20,1.5))
            self.assertNotEqual(initial,self.scene.render(kind,200,2.35,1.5))
            self.assertEqual(last.size().toTuple(),(300,321))
            self.assertEqual(last.devicePixelRatio(),1.5)
            for x,y in ((0,0),(0,320),(299,0),(299,320)):
                self.assertEqual(last.pixelColor(x,y).alpha(),0)

if __name__ == "__main__":
    unittest.main()

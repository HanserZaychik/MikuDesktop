from math import dist
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

from idle_choreography import SKIRT_MARKS, Scene
from idle_exposures import exposure
from motion import Pose
from rig import PuppetRenderer
from skirt_step import at, sample
from skirt_step_cloth import garment_point
from skirt_turn_art import _head_mount, _upper, paint, render_cel


class PivotStepTests(TestCase):
    def test_turn_preserves_the_width_of_the_collar_and_the_length_of_the_front_panel(self):
        poses = [at(i/60) for i in range(251)]
        poses.extend(sample(key,0,u) for key in range(1,9) for u in (.2,.5,.8))
        for d in poses:
            def span(a,b):
                return dist(garment_point(d,*a),garment_point(d,*b)) / dist(a,b)
            for y,half_width in ((237,49),(255,13),(278,17),(336,32),(401,42)):
                self.assertAlmostEqual(span((256-half_width,y),(256+half_width,y)),1.,places=4)
            self.assertGreater(span((256,255),(256,432)),.97)
            self.assertLess(span((256,255),(256,432)),1.03)

    def test_pivot_uses_the_standing_face_at_its_original_proportions(self):
        app = QApplication.instance() or QApplication([])
        rig = PuppetRenderer(Path(__file__).resolve().parents[1]/"assets")
        # Compare the actual eye, cheek and fringe pixels in a common head
        # coordinate system. Include the blink and a retreat in mid-turn.
        poses = [at(t) for t in (0.,.92,1.56,1.68,2.06,2.39,2.43,2.92,3.36,4.16)]
        poses += [sample(5,0,t) for t in (.15,.50,.85)]
        for d in poses:
            actual = QImage(512,512,QImage.Format_ARGB32_Premultiplied)
            actual.fill(Qt.transparent)
            reference = actual.copy()
            mount = _head_mount(_upper(d))
            # The source ink is slightly translucent; remove the independently
            # moving ponytails behind it when comparing the face layer itself.
            with patch.object(rig,"_hair"), QPainter(actual) as painter:
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                painter.translate(-mount.dx(),-mount.dy())
                paint(painter,rig,d)
            with QPainter(reference) as painter:
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                rig._head(painter,Pose(blink=d.eyelid),False)
            self.assertEqual(actual.copy(204,145,102,48),reference.copy(204,145,102,48))

    def test_one_forefoot_is_planted_and_a_grounded_shoe_does_not_slide(self):
        last = at(0.)
        for tick in range(1,round(SKIRT_MARKS[-1]*240)+1):
            now = at(tick/240)
            self.assertEqual(max(now.left.y,now.right.y),0.)
            for before,after in ((last.left,now.left),(last.right,now.right)):
                if before.y==after.y==0.:
                    self.assertEqual(before.x,after.x)
            last = now
        self.assertGreater(at(2.).left.x,20.)
        self.assertLess(at(2.).left.y,-12.)
        self.assertEqual(at(2.).right.x,20.)
        self.assertEqual(at(SKIRT_MARKS[-1]),at(0.))

    def test_exposure_time_matches_the_continuous_choreography_in_both_directions(self):
        for i in range(1,416):
            t = i/100
            a,b,u = exposure(Scene.SKIRT,t)
            self.assertAlmostEqual(sample(a,b,u).weight,at(t).weight,places=8)
            self.assertAlmostEqual(sample(b,a,1.-u).left.y,at(t).left.y,places=8)

    def test_return_drawings_start_in_pose_and_land_at_rest(self):
        for key in range(1,len(SKIRT_MARKS)-1):
            for release in (0.,.14,.33,.52,.71,.91,1.):
                out = sample(key,0,release)
                self.assertEqual(max(out.left.y,out.right.y),0.)
                if release == 1.:
                    self.assertEqual(out,at(0.))

    def test_lining_is_concealed_at_rest_and_rolls_into_view_during_the_turn(self):
        app = QApplication.instance() or QApplication([])
        rig = PuppetRenderer(Path(__file__).resolve().parents[1]/"assets")
        for key in (0,5):
            image = render_cel(rig,key,key,0.).convertToFormat(QImage.Format_RGBA8888_Premultiplied)
            with patch("skirt_turn_art._paint_lining"):
                bare = render_cel(rig,key,key,0.).convertToFormat(image.format())
            if key == 0:
                self.assertEqual(image,bare)
            else:
                # Distinguish actual ink exposed at the hem from changes in
                # fully transparent pixels or soft antialiasing at a seam.
                first,second = bytes(image.constBits()),bytes(bare.constBits())
                changed = sum(abs(first[i]-second[i])>18 for i in range(4*512*380,len(first),4))
                self.assertGreater(changed,600)

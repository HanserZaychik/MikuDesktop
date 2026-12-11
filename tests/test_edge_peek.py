"""Continuous edge transforms, hit registration and independent facial animation."""
from dataclasses import replace
import os
from pathlib import Path
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF
from PySide6.QtWidgets import QApplication

import screen_edge as edge
from motion import Pose
from rig import PuppetRenderer


class PeekTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(Path(__file__).resolve().parents[1]/"assets")

    def test_grab_stays_registered_during_entry_and_unfolds_on_the_pointer(self):
        for side in ("left", "right"):
            for size in (220, 270, 425):
                anchor = QPointF(248, 150)
                for entered in (.0, .18, .44, 1.62):
                    local = edge.local_point(size, edge.peek_transform(side, entered).map(anchor))
                    recovered = edge.rig_point(size, edge.standing_point(side, entered, size, local))
                    self.assertLess((recovered-anchor).manhattanLength(), 1.e-8)
                    out = edge.PeekUnfold(side, anchor, entered, 10.)
                    for fraction in (0., .25, .75, 1.):
                        mix, matrix = out.frame(fraction*edge.UNFOLD_SECONDS)
                        self.assertLess((matrix.map(anchor)-anchor).manhattanLength(), 1.e-8)
                    self.assertEqual(mix, 0.)
                    self.assertTrue(matrix.isIdentity())

    def test_window_and_portrait_ease_together_and_finish_at_rest(self):
        for side, sign in (("left", 1), ("right", -1)):
            d = edge.EdgeDock(side, "display", QPoint(-90*sign, 15), QPoint(0, 15), 8.)
            centers = []
            for frame in range(44):
                age = frame*.016
                pivot = edge.peek_transform(side, age).map(QPointF(256, 170))
                centers.append(d.at(8+age).x()+pivot.x()*270/512)
            steps = [abs(b-a) for a, b in zip(centers, centers[1:])]
            self.assertLess(max(steps), 4.)
            self.assertEqual(d.at(8+edge.PEEK_SECONDS), d.target)
            self.assertLess(steps[0], 1.)
            self.assertLess(steps[-1], 1.)

    def test_hide_and_second_look_move_the_visible_head_and_keep_its_hit_registration(self):
        size = 270
        face = QPointF(256, 122)
        for side, inward in (("left", 1), ("right", -1)):
            apex, second = 5.45, 6.87
            def at(age):
                play = edge.play_pulse(age)
                local = edge.local_point(size, edge.peek_transform(side, age, play).map(face))
                inverse = edge.standing_point(side, age, size, local, play)
                self.assertLess((edge.rig_point(size, inverse)-face).manhattanLength(), .01)
                return local.x()*inward
            self.assertGreater(at(second)-at(apex), 20.)
            self.assertEqual(edge.play_pulse(3.), 0.)

    def test_cached_clothing_keeps_live_face_and_dpi_correct_alpha(self):
        pose = Pose()
        c = edge.PeekCache()
        for dpr in (1., 1.5, 2.):
            for side in ("left", "right"):
                first = edge.render_edge(self.rig, 270, pose, dpr, side, 1.5, cache=c)
                same = c.back.cacheKey()
                shut = edge.render_edge(self.rig, 270, replace(pose, blink=1.), dpr, side, 1.51, cache=c)
                self.assertEqual(c.back.cacheKey(), same)
                self.assertNotEqual(first, shut)
                self.assertEqual(shut.devicePixelRatio(), dpr)
                self.assertEqual(shut.width(), round(270*dpr))
                clear_x = 267 if side == "left" else 2
                self.assertFalse(self.rig.hit_test(shut, clear_x, 48))
                side_points = range(1, 82, 3) if side == "left" else range(189, 268, 3)
                self.assertTrue(any(self.rig.hit_test(shut, x, y) for x in side_points for y in range(24, 164, 4)))

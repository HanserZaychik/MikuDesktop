from dataclasses import replace
import os
from pathlib import Path
import random
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QImage
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from zipfile import ZipFile

from idle_choreography import DURATIONS, SCENES, Scene, pinwheel_angle
from idle_exposures import STEPS, SHEETS, exposure, pairs_for
import painted_idle
from motion import MotionEngine
from rig import PuppetRenderer


def advance(engine, seconds, fps=60, **inputs):
    for _ in range(round(seconds*fps)):
        engine.update(1./fps, **inputs)
    return engine.pose


def start(name):
    engine = MotionEngine(random.Random(39))
    engine.update(0., action=name)
    return engine


class DaytimeChoreographyTests(unittest.TestCase):
    def test_interrupted_entry_and_exit_only_travel_back_towards_rest(self):
        for scene,sheet in SHEETS.items():
            for elapsed in (sheet[1][0]*.7, (sheet[-2][0]+sheet[-1][0])*.5):
                distances = []
                for r in (0., .10, .25, .50, .75, 1.):
                    a,b,t = exposure(scene,elapsed,r)
                    distances.append(t if not a else 1.-t)
                self.assertEqual(distances,sorted(distances,reverse=True))
                self.assertEqual(distances[-1],0.)

    def test_same_landmarks_at_different_refresh_rates_and_complete_exit(self):
        for name, duration in DURATIONS.items():
            with self.subTest(name=name):
                slow, fast = start(name), start(name)
                self.assertTrue(slow.idle_choreography_active)
                a, b = advance(slow, 2., 30), advance(fast, 2., 120)
                self.assertEqual(a, b)
                self.assertEqual(a.idle_scene, SCENES[name])
                self.assertGreater(a.idle_visibility, .98)
                self.assertGreater(max(abs(a.gesture_l), abs(a.gesture_r)), 2.)
                done = advance(slow, duration-2.+.8)
                self.assertFalse(slow.idle_choreography_active)
                self.assertEqual((done.idle_scene,done.idle_visibility,done.skirt_raise), (0,0.,0.))

    def test_cancel_before_first_frame_does_not_start_it_or_steal_another_action(self):
        engine = start("catch_petal")
        self.assertTrue(engine.cancel_idle_choreography())
        self.assertFalse(engine.cancel_idle_choreography())
        self.assertEqual(advance(engine, .5).idle_scene, Scene.NONE)
        engine.update(0., action="nod")
        self.assertFalse(engine.cancel_idle_choreography())
        self.assertGreater(advance(engine, .48).action_mix,.55)

    def test_current_sleeves_and_prop_blend_away_once_when_interrupted(self):
        for name in DURATIONS:
            with self.subTest(name=name):
                engine = start(name)
                peak = advance(engine,2.)
                engine.update(0., action="greet")
                self.assertTrue(engine.cancel_idle_choreography())
                self.assertFalse(engine.idle_choreography_active)
                self.assertFalse(engine.cancel_idle_choreography())
                first = engine.update(1/120)
                self.assertLess(abs(peak.gesture_r-first.gesture_r), .6)
                self.assertGreater(first.idle_visibility, .98)
                middle = advance(engine,.18)
                self.assertGreater(middle.idle_visibility,.25)
                self.assertLess(middle.idle_visibility,.75)
                later = advance(engine,.27)
                self.assertEqual(later.idle_scene, Scene.NONE)
                self.assertGreater(later.action_mix,.45)

    def test_pickup_and_direct_action_replacement_remove_the_prop(self):
        engine = start("blow_pinwheel")
        advance(engine,1.7)
        first = engine.update(1/60, dragging=True)
        self.assertFalse(engine.idle_choreography_active)
        self.assertGreater(first.idle_visibility,.8)
        self.assertEqual(advance(engine,.5,dragging=True).idle_visibility,0.)
        engine = start("catch_petal")
        advance(engine,1.7)
        engine.update(1/60,action="skirt_turn")
        self.assertEqual(advance(engine,.18).idle_scene, Scene.PETAL)
        self.assertEqual(advance(engine,.28).idle_scene, Scene.SKIRT)

    def test_hiding_clears_even_an_outgoing_prop_in_the_current_frame(self):
        for fade_first in (True,False):
            with self.subTest(fade_first=fade_first):
                engine = start("blow_pinwheel")
                advance(engine,2.)
                if fade_first:
                    engine.cancel_idle_choreography()
                    advance(engine,.10)
                self.assertEqual(engine.pose.idle_scene,Scene.PINWHEEL)
                self.assertTrue(engine.cancel_idle_choreography(immediate=True))
                self.assertEqual(engine.pose.idle_visibility,0.)
                self.assertEqual(engine.pose.idle_scene,Scene.NONE)
                self.assertFalse(engine.cancel_idle_choreography(immediate=True))

    def test_pinwheel_turns_in_one_direction_then_coasts_after_each_breath(self):
        angle = [pinwheel_angle(t/100.) for t in range(581)]
        self.assertTrue(all(b >= a for a,b in zip(angle,angle[1:])))
        def speed(t):
            return angle[t+1] - angle[t]
        self.assertGreater(speed(188),6.*speed(145))
        self.assertLess(speed(260),.60*speed(191))
        self.assertGreater(speed(330),2.*speed(278))
        self.assertLess(speed(490),.18*speed(331))


class DaytimeChoreographyRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.renderer = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")

    def test_every_normal_and_interrupted_pose_has_registered_painted_exposures(self):
        for name,scene in SCENES.items():
            with self.subTest(name=name):
                path = self.renderer.directory / "idle-painted" / name
                with ZipFile(path/"drawings.zip") as book:
                    files = set(book.namelist())
                for a,b in pairs_for(scene):
                    for key in (a,b):
                        self.assertIn(f"key-{key}.webp", files)
                    self.assertTrue(all(f"{a}-{b}/{i:02}.webp" in files for i in range(1,STEPS)))
                for mark,key in SHEETS[scene][1:-1]:
                    sample = replace(start(name).pose,idle_scene=scene,idle_visibility=1.,idle_elapsed=mark)
                    with patch.object(self.renderer,"_body",side_effect=AssertionError("fallback body")):
                        image = self.renderer.render(270,sample,1.5)
                    self.assertFalse(image.isNull())
                    _,a,b,t = painted_idle._sample(self.renderer,sample)
                    self.assertEqual(painted_idle._drawing(path,a,b,t).cacheKey(),
                                     painted_idle._cel(path,key,key,0).cacheKey())
                    eyes = painted_idle._registration(path)["points"][key]["eye"]
                    self.assertTrue(self.renderer.head_hit(270,sample,eyes[0]*270/512,5+eyes[1]*270/512))
                    a,b,t = exposure(scene,mark,.999)
                    self.assertEqual(painted_idle._drawing(path,a,b,t).cacheKey(),
                                     painted_idle._cel(path,0,0,0).cacheKey())

    def test_painted_actions_are_visibly_distinct_from_the_default_model_at_desktop_size(self):
        for name, time in (("catch_petal",2.5), ("tap_rhythm",2.20), ("skirt_turn",2.5), ("blow_pinwheel",3.35)):
            with self.subTest(name=name):
                pose = advance(start(name), time)
                cleared = replace(pose, idle_scene=0, idle_visibility=0., skirt_raise=0., skirt_sweep=0.)
                def pixels(sample):
                    image = self.renderer.render(270,sample).convertToFormat(QImage.Format_RGBA8888)
                    return bytes(image.constBits())
                first, second = pixels(pose), pixels(cleared)
                count = sum(first[i:i+4]!=second[i:i+4] for i in range(0,len(first),4))
                self.assertGreater(count, 42 if name in ("catch_petal","tap_rhythm") else 350)

    def test_single_exposure_cannot_swap_the_whole_doll_at_the_midpoint(self):
        # Previous whole-character optical flow changed the source drawing at
        # 12 -> 13, replacing the face, sleeves and shoes on a single frame.
        for name,scene in SCENES.items():
            path = self.renderer.directory/"idle-painted"/name
            for a,b in pairs_for(scene):
                with self.subTest(action=name,edge=(a,b)):
                    samples = []
                    for step in (STEPS//2, STEPS//2+1):
                        image = painted_idle._cel(path,a,b,step).scaled(96,96,Qt.IgnoreAspectRatio,Qt.SmoothTransformation)
                        samples.append(bytes(image.convertToFormat(QImage.Format_RGBA8888_Premultiplied).constBits()))
                    left,right = samples
                    changed = sum(any(abs(left[j+k]-right[j+k])>25 for k in range(4))
                                  for j in range(0,len(left),4))
                    self.assertLess(changed,96*96*.13)

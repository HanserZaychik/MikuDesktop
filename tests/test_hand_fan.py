"""The fanning wrist has a painted downstroke and yields to other actions."""
import os
import json
import math
from pathlib import Path
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from hand_fan import FanMotion, fan_cel, render_fanning
from motion import Pose
from rig import PuppetRenderer
from seasonal_preview import SeasonPreview
from shelter_arm import _Costume, _body_matrix, _costume_matrix, render_painted_sleeve, render_sheltered


class HandFanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(Path(__file__).resolve().parents[1]/"assets")

    def test_stowed_props_release_their_own_textures_without_clearing_a_live_preview(self):
        rig = self.rig
        preview = PuppetRenderer(rig.directory)
        pose, motion = Pose(), FanMotion(lift=1., stroke_time=.2)
        painted = render_fanning(rig,270,pose,motion)
        render_sheltered(preview,270,pose,1.)
        fan = rig._weather_paintings
        preview_book = preview._weather_paintings
        render_sheltered(rig,270,pose,1.)
        self.assertTrue(fan.released.is_set())
        self.assertFalse(preview_book.released.is_set())
        umbrella = rig._weather_paintings
        self.assertGreater(umbrella.master.cache_info().currsize,0)
        render_sheltered(rig,270,pose,0.)
        self.assertEqual(umbrella.master.cache_info().currsize,0)
        self.assertIsNone(rig._shelter_costume)
        self.assertEqual(painted,render_fanning(rig,270,pose,motion))
        render_sheltered(rig,270,pose,0.)
        render_sheltered(preview,270,pose,0.)

    def test_stowing_finishes_the_current_return_and_reverses_a_partial_lift(self):
        motion = FanMotion()
        motion.advance(.41,True)
        self.assertGreater(motion.lift,0.)
        motion.advance(.15,False)
        self.assertAlmostEqual(motion.lift,.41/motion.RAISE-.15/motion.LOWER)
        motion.advance(2.,True)
        self.assertEqual(motion.lift,1.)
        motion.preview_at(motion.RAISE+.75*motion.TOWARD,12.)
        self.assertGreater(motion.swing,.8)
        motion.advance(.4, False)
        self.assertEqual(motion.lift,1.)
        self.assertGreater(motion.stroke_time,motion.TOWARD)
        motion.advance(.85,False)
        self.assertTrue(0. < motion.lift < 1.)
        self.assertEqual(motion.stroke_time,0.)
        motion.advance(.9,False)
        self.assertEqual(motion.lift,0.)
        motion.preview_at(2.4,12.)
        motion.advance(.01,True,hands_free=False)
        self.assertEqual((motion.lift,motion.stroke_time),(0.,0.))

    def test_return_uses_distinct_art_and_wrist_and_sleeve_follow_the_fan(self):
        motion = FanMotion(lift=1.)
        directory = self.rig.directory
        motion.stroke_time = motion.TOWARD*.5
        forward = fan_cel(motion,directory)
        motion.stroke_time = motion.TOWARD+motion.AWAY*.5
        backward = fan_cel(motion,directory)
        self.assertNotEqual(forward.file,backward.file)
        pose = Pose(time=1.)
        extreme = []
        for clock in (0.,motion.TOWARD):
            motion.stroke_time = clock
            extreme.append(render_fanning(self.rig,512,pose,motion))
        # The loose sleeve below her shoulder changes on the stroke. A
        # separate animated fan disk over a frozen arm would leave it still.
        cuff = QRect(300,297,84,65)
        self.assertNotEqual(extreme[0].copy(cuff),extreme[1].copy(cuff))
        # Complete return, the low-pose rest, and the next start are registered.
        motion.stroke_time = motion.TOWARD+motion.AWAY+.02
        self.assertEqual(render_fanning(self.rig,512,pose,motion),extreme[0])
        motion.reset()
        self.assertEqual(render_fanning(self.rig,512,pose,motion),self.rig.render(512,pose))

    def test_sixty_hz_fan_and_grip_travel_and_atlas_bounds(self):
        directory = self.rig.directory / 'fan-cels'
        backing = QImage(str(directory.parent / 'sleeve-underpainting.png'))
        atlas = QImage(str(directory.parent / 'sleep-sleeves.png'))
        self.assertEqual(backing,atlas.copy(709,167,411,513))
        sheet = json.loads((directory / 'rig.json').read_text(encoding='utf8'))
        images = {}
        for name, seconds in [('stroke',FanMotion.TOWARD),('return',FanMotion.AWAY)]:
            rows = sheet[name]
            centres = []
            palms = []
            exposures = set()
            for i in range(round(seconds*60)+1):
                t = seconds*i/round(seconds*60)
                motion = FanMotion(lift=1.,stroke_time=t if name=='stroke' else FanMotion.TOWARD+t)
                cel = fan_cel(motion,self.rig.directory)
                # The turn and the wrap use the same actual painted endpoints.
                phase = motion.swing if name=='stroke' else 1.-motion.swing
                row = min(rows,key=lambda r:abs(r['phase']-phase))
                self.assertEqual(cel.file,row['file'])
                if cel.source is not None:
                    if cel.file not in images:
                        images[cel.file] = QImage(str(directory/cel.file)).rect()
                    self.assertTrue(images[cel.file].contains(cel.source.toAlignedRect()))
                    self.assertIsNotNone(cel.front)
                centres.append(row['fan_center']); palms.append(row['palm'])
                exposures.add((cel.file,tuple(row.get('source',()))))
            # At the 300px display size these limits are about 3px of travel
            # for the fan and 2.4px for the fingers. The original holds jumped
            # 9–12px at this same size on a single timer tick.
            self.assertLess(max(math.dist(a,b) for a,b in zip(centres,centres[1:])),5.2)
            self.assertLess(max(math.dist(a,b) for a,b in zip(palms,palms[1:])),4.1)
            self.assertGreaterEqual(len(exposures),round(seconds*55))

    def test_heat_preview_draws_and_stows_the_fan_even_after_a_delayed_tick(self):
        preview = SeasonPreview(self.rig.directory,None)
        preview.present("heat","高温晴天")
        self.addCleanup(preview.close)
        preview.timer.stop()
        first, second = [], []
        for elapsed, frames in ((.5,first),(1.4,second),(1.9,second),(11.9,first)):
            preview.start = time.monotonic()-elapsed
            preview.advance()
            self.assertEqual(preview.opening,0.)
            frames.append((preview.hand_fan.lift,preview.grab().toImage()))
        self.assertTrue(0. < first[0][0] < 1.)
        self.assertEqual(first[-1][0],0.)
        self.assertEqual([entry[0] for entry in second],[1.,1.])
        self.assertNotEqual(second[0][1],second[1][1])

    def test_fan_pigment_occludes_both_ear_tassels_on_the_outward_and_return_strokes(self):
        rig = self.rig
        directory = rig.directory / "fan-cels"
        costume = _Costume(rig)

        def rgb_difference(a,b):
            return max(abs(x-y) for x,y in zip(a[:3],b[:3]))

        # Inside the two vertical hanging strands. These are character pixels
        # on a 512px widget, including its five-pixel top offset.
        tassels = (QRect(331,207,8,48),QRect(345,192,12,45))
        for pose in (Pose(),Pose(breath=.65,head_angle=2.,look_yaw=.12)):
            head = QImage(512,526,QImage.Format_ARGB32_Premultiplied)
            head.fill(Qt.transparent)
            with QPainter(head) as p:
                p.setRenderHints(QPainter.Antialiasing|QPainter.SmoothPixmapTransform)
                p.translate(0.,5.)
                p.setWorldTransform(_body_matrix(pose),True)
                rig._head(p,pose,False)
            for clock in (.29,.35,.69,.78):
                with self.subTest(turn=pose.head_angle,stroke=clock):
                    motion = FanMotion(lift=1.,stroke_time=clock)
                    cel = fan_cel(motion,rig.directory)
                    actual = render_fanning(rig,512,pose,motion)
                    behind = render_painted_sleeve(rig,512,pose,cel,directory)
                    pigments = QImage(head.size(),head.format())
                    pigments.fill(Qt.transparent)
                    with QPainter(pigments) as p:
                        p.setRenderHints(QPainter.Antialiasing|QPainter.SmoothPixmapTransform)
                        p.translate(0.,5.)
                        p.setWorldTransform(_costume_matrix(pose),True)
                        costume.draw(p,cel,directory)
                    witnesses = 0
                    for box in tassels:
                        for y in range(box.top(),box.bottom()+1):
                            for x in range(box.left(),box.right()+1):
                                jewel = head.pixelColor(x,y).getRgb()
                                silk = pigments.pixelColor(x,y).getRgb()
                                under = behind.pixelColor(x,y).getRgb()
                                # Strongly occupied, contrasting real pigments.
                                # Exclude cool blue hair and antialiased edges.
                                if (min(jewel[3],silk[3])<248 or jewel[0]<jewel[2]-2
                                        or rgb_difference(jewel,under)>5 or rgb_difference(silk,under)<32):
                                    continue
                                witnesses += 1
                                self.assertLessEqual(rgb_difference(actual.pixelColor(x,y).getRgb(),silk),4)
                    self.assertGreaterEqual(witnesses,6)
                    # The foreground correction only lifts the prop; the arm,
                    # draping sleeve and body keep their original composition.
                    robe = QRect(274,282,128,89)
                    self.assertEqual(actual.copy(robe),behind.copy(robe))

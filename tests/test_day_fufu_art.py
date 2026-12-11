"""Pixel and motion regressions for the daytime plush and its kimono sleeves."""
import math
import random
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter

from motion import MotionEngine, Pose
from rig import PuppetRenderer


class DayFufuArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")

    def test_wrist_turn_can_be_rebuilt_from_the_shipped_hand_paintings(self):
        import json
        folder = self.renderer.directory / "day-hug"
        registration = json.loads((folder/"registration.json").read_text("utf-8"))
        for side in ("l","r"):
            source = registration["cradle_hands"][side]
            hand = QImage(str(folder/source["file"]))
            self.assertEqual(hand.size().toTuple(), tuple(source["size"]))
            self.assertTrue(hand.hasAlphaChannel())
            self.assertGreater(hand.pixelColor(*source["palm"]).alpha(), 190)

    def test_both_embroidered_eyes_remain_visible_inside_the_hug(self):
        for lift, nuzzle in ((0., 0.), (1., 0.), (1., .5), (1., 1.)):
            with self.subTest(lift=lift, nuzzle=nuzzle):
                pose = Pose(fufu_show=1, fufu_grip=1, fufu_lift=lift, fufu_nuzzle=nuzzle)
                image = self.renderer.render(512, pose)
                art = self.renderer._fufu_art
                part,t,_ = art.sample(pose)
                for name in ("eye_l","eye_r"):
                    a,b = art.anchors[part][name],art.anchors[part+1][name]
                    x = round(a[0]+(b[0]-a[0])*t)
                    y = 5+round(a[1]+(b[1]-a[1])*t)
                    # Subpixel registration can put the center between two
                    # threads. At least one opaque dark stitch must survive.
                    hits = [image.pixelColor(px,py) for px in range(x-2,x+3) for py in range(y-2,y+3)]
                    self.assertTrue(any(c.alpha()==255 and c.red()<147 and c.green()<105
                                        and c.blue()<105 for c in hits),(name,x,y))

    def test_full_hug_preserves_mikus_eyes_at_default_size(self):
        # Both bunny ears should settle beside/below Miku's face. Compare the
        # entire eye strip so a tilted tip crossing even one iris is detected.
        engine = MotionEngine(random.Random(146))
        for tick in range(180):
            pose = engine.update(1/30, action="hug_fufu" if tick == 0 else "none")
            if tick not in (43, 81, 121, 144, 153):
                continue
            baseline = self.renderer.render(270, replace(pose, fufu_show=0., fufu_grip=0.,
                                                         fufu_lift=0., fufu_nuzzle=0.))
            image = self.renderer.render(270, pose)
            self.assertEqual(baseline.copy(107, 84, 58, 23), image.copy(107, 84, 58, 23))

    def test_bending_sleeves_do_not_spill_outside_the_pet_during_lift_or_release(self):
        # A projective quad through a folded elbow can send a triangle far
        # outside the sprite at an intermediate angle, filling the desktop.
        engine = MotionEngine(random.Random(51))
        for tick in range(552):
            pose = engine.update(1/60, action="hug_fufu" if tick == 0 else "none")
            if tick % 11:
                continue
            with self.subTest(tick=tick):
                image = self.renderer.render(270, pose)
                alpha = bytes(image.constBits())[3::4]
                width = image.width()
                for edge in (alpha[:width*3], alpha[-width*3:], alpha[::width], alpha[width-1::width]):
                    self.assertFalse(any(edge))

    def test_transition_renders_one_body_even_at_the_old_crossfade_threshold(self):
        with patch.object(self.renderer, "_render_frame", wraps=self.renderer._render_frame) as render:
            self.renderer.render(270, Pose(fufu_grip=.07))
            self.assertEqual(render.call_count, 1)

    def test_replay_in_either_direction_meets_the_same_hand_drawn_endpoints(self):
        from painted_day_hug import _exposure
        from zipfile import ZipFile
        self.renderer.render(270,Pose(fufu_grip=1.,fufu_show=1.))
        art = self.renderer._fufu_art
        previous = None
        for pair, count in zip(art.pairs, art.pair_steps):
            with ZipFile(art.folder/(pair+".zip")) as book:
                self.assertEqual(set(book.namelist()),{f"{i:02d}.webp" for i in range(count+1)})
            first = _exposure(art.folder,pair,0)
            if previous is not None:
                self.assertEqual(previous, first, pair)
            previous = _exposure(art.folder,pair,count)

    def test_edge_on_palms_stay_opaque_during_the_wrist_turn(self):
        import json
        from painted_day_hug import _exposure
        from PySide6.QtCore import QPoint
        self.renderer.render(270,Pose(fufu_grip=1.,fufu_show=1.))
        art = self.renderer._fufu_art
        rows = json.loads((art.folder/"registration.json").read_text("utf-8"))["frames"]
        a,b = (next(row["anchors"] for row in rows if row["name"]==name) for name in ("rest","turn"))
        # The actual solid palm should still be visible after turning over in
        # depth. A dissolving sleeve can also cover this point with opaque mint.
        for t in (.5,1.):
            steps = art.pair_steps[art.pairs.index("rest-gather")]
            cel = _exposure(art.folder,"rest-gather",round(steps*t/2))
            for side in ("l","r"):
                key = "palm_"+side
                pt = QPointF(*(v+(w-v)*t for v,w in zip(a[key],b[key])))
                x,y = ((pt-art.rect.topLeft())*art.density).toPoint().toTuple()
                pixels = [cel.pixelColor(QPoint(x+dx,y+dy)) for dx in range(-4,5) for dy in range(-4,5)]
                self.assertTrue(any(c.alpha()>230 and c.red()>175 and c.red()>c.green()+8
                                    and c.green()>c.blue()+6 for c in pixels),(t,side,x,y))

    def test_dense_pair_sampling_and_lookahead_cross_the_boundary_in_both_directions(self):
        from painted_day_hug import PaintedDayHug
        from unittest.mock import Mock
        art = object.__new__(PaintedDayHug)
        art.folder = Path("day-hug")
        art.pairs = ("lift-hold", "hold-nuzzle")
        art.pair_steps = (48, 56)
        art.offsets = (0, 48, 104)
        art._lookahead = None
        art._last_phase = None
        art._read_job = None
        with patch("painted_day_hug._phase", return_value=1.5):
            self.assertEqual(art.sample(Pose()), (1,.5,28))
        with patch("painted_day_hug._mip") as read, patch("painted_day_hug._reader") as worker:
            def run_now(fn):
                fn()
                return Mock(done=lambda: True)
            worker.submit.side_effect = run_now
            art._read_ahead(0,46,2)
            self.assertEqual([c.args[1:3] for c in read.call_args_list[:3]],
                             [("lift-hold",47),("hold-nuzzle",0),("hold-nuzzle",1)])
            art._read_ahead(1,5,2)
            read.reset_mock()
            art._read_ahead(1,1,2)
            self.assertEqual([c.args[1:3] for c in read.call_args_list[:3]],
                             [("hold-nuzzle",0),("lift-hold",47),("lift-hold",46)])

    def test_front_fringe_and_tassels_occlude_the_rabbit_ears(self):
        engine = MotionEngine(random.Random(146))
        for tick in range(163):
            pose = engine.update(1/30, action="hug_fufu" if tick == 18 else "none")
        pose = replace(pose, body_angle=0, bob=0)
        actual = self.renderer.render(512, pose)
        art = self.renderer._fufu_art
        layers = []
        for draw in (lambda p: self.renderer._head(p, pose, False),
                     lambda p: art.draw_foreground(p,pose)):
            layer = QImage(actual.size(), QImage.Format_ARGB32_Premultiplied)
            layer.fill(Qt.transparent)
            p = QPainter(layer)
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(0, 5)
            draw(p)
            p.end()
            layers.append(layer)
        head, toy = layers
        hits = 0
        for y in range(185, 273, 2):
            for x in range(227, 377, 2):
                strand = head.pixelColor(x, y)
                if strand.alpha() >= 248 and toy.pixelColor(x, y).alpha() >= 200:
                    # The finely inked tassels contain fractional coverage.
                    # The underlayer may contribute at most its uncovered share.
                    rgb = actual.pixelColor(x, y).getRgb()[:3]
                    for received, foreground in zip(rgb, strand.getRgb()[:3]):
                        self.assertLessEqual(abs(received-foreground), 257-strand.alpha(), (x, y))
                    hits += 1
        self.assertGreater(hits, 20)

    def test_garment_shadow_is_visible_exclusively_on_the_garment(self):
        import json
        from painted_day_hug import _exposure
        pose = Pose(fufu_show=1, fufu_grip=1, fufu_lift=1)
        self.renderer.render(270, pose)
        art = self.renderer._fufu_art
        rows = json.loads((art.folder/"registration.json").read_text("utf-8"))["frames"]
        hold = next(row for row in rows if row["name"]=="hold")
        raw = QImage(str(art.folder/hold["file"]))
        count = art.pair_steps[art.pairs.index("lift-hold")]
        exposure = _exposure(art.folder,"lift-hold",count)
        original,garment = (QImage(exposure.size(),QImage.Format_ARGB32_Premultiplied) for _ in range(2))
        for target,rect,img in ((original,QRectF(*hold["rect"]),raw),
                                (garment,self.renderer.box("body"),art.body)):
            target.fill(Qt.transparent)
            with QPainter(target) as p:
                p.setRenderHint(QPainter.SmoothPixmapTransform)
                p.scale(art.density,art.density)
                p.translate(-art.rect.topLeft())
                p.drawImage(rect,img)
        hits = 0
        for y in range(2,exposure.height()-2,2):
            for x in range(2,exposure.width()-2,2):
                alpha = exposure.pixelColor(x,y).alpha()
                if not 10 <= alpha <= 70:
                    continue
                # Exclude filtering differences directly on the artwork's edge.
                if any(original.pixelColor(x+dx,y+dy).alpha() for dx in (-2,0,2) for dy in (-2,0,2)):
                    continue
                self.assertGreater(garment.pixelColor(x,y).alpha(),0,(x,y))
                hits += 1
        self.assertGreater(hits,100)


class SharedGiftArmReachTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")
        # Gifts still use the earlier independent two-bone arm rig.
        from day_fufu_art import DayFufuArt
        cls.art = DayFufuArt(r.directory,r.parts["body"],r.parts["head_open"],r.box("head_open"))

    def motion_frames(self, interrupt_frame=None):
        engine = MotionEngine(random.Random(146))
        stop = 312 if interrupt_frame is None else interrupt_frame + 30
        for frame in range(stop):
            if frame == interrupt_frame:
                self.assertTrue(engine.cancel_fufu())
            pose = engine.update(1/30, action="hug_fufu" if frame == 18 else "none")
            toy = self.art._toy_transform(pose)
            yield frame, pose, self.art.arms._joints(pose, toy)

    def assert_reach(self, interrupt_frame):
        old = None
        for frame, pose, arms in self.motion_frames(interrupt_frame):
            center = (arms[0].shoulder.x() + arms[1].shoulder.x()) / 2
            self.assertLessEqual(arms[0].wrist.x(), arms[1].wrist.x() + 1,
                                 ("wrists crossing", interrupt_frame, frame))
            for side, arm in enumerate(arms):
                info = (interrupt_frame, frame, side)
                upper = arm.elbow - arm.shoulder
                lower = arm.wrist - arm.elbow
                # Apparent length can shorten as a joint turns into the page.
                # Its physical segment stays the same length at pickup, at
                # the cheek, during release and while either wrist is hidden.
                self.assertAlmostEqual(math.hypot(upper.x(), upper.y(), arm.elbow_z-arm.shoulder_z),
                                       36., delta=.12, msg=info)
                self.assertAlmostEqual(math.hypot(lower.x(), lower.y(), arm.wrist_z-arm.elbow_z),
                                       33., delta=.12, msg=info)
                reach = arm.wrist - arm.shoulder
                self.assertLessEqual(math.hypot(reach.x(), reach.y()), 69.1, info)
                if pose.fufu_show <= .20:
                    past_midline = (arm.wrist.x() - center) * (1 if side == 0 else -1)
                    self.assertLessEqual(past_midline, 3., info)
                if old:
                    releasing = interrupt_frame is not None and frame >= interrupt_frame
                    for joint, speed_limit in (("wrist", 10. if releasing else 7.),
                                               ("elbow", 8. if releasing else 6.)):
                        delta = getattr(arm, joint) - getattr(old[side], joint)
                        self.assertLessEqual(math.hypot(delta.x(), delta.y()), speed_limit,
                                             (joint, *info))
            old = arms

    def test_reach_and_speed_through_the_full_export(self):
        self.assert_reach(None)

    def test_reach_and_speed_after_interrupting_different_stages(self):
        for frame in (41, 59, 70, 102, 162, 183, 240, 249, 271):
            with self.subTest(interrupted_at=frame):
                self.assert_reach(frame)

    def test_palm_pads_stay_on_plush_fabric_when_supporting_its_weight(self):
        for frame, pose, arms in self.motion_frames():
            if frame not in (73, 102, 156, 162, 181):
                continue
            to_texel, valid = self.art._toy_transform(pose).inverted()
            self.assertTrue(valid)
            for side, arm in enumerate(arms):
                contact = to_texel.map(arm.pad).toPoint()
                info = (frame, side, contact)
                self.assertTrue(self.art.toy.image.rect().contains(contact), info)
                self.assertGreater(self.art.toy.image.pixelColor(contact).alpha(), 200, info)
                # Her two hands meet opposite lower flanks, below the face.
                self.assertGreater(contact.y(), 325, info)
                self.assertLess((contact.x()-256)*(1 if side == 0 else -1), 0., info)

    def test_forearm_print_keeps_its_scale_when_emerging_from_the_sleeve(self):
        class MeasureDraw(QPainter):
            def drawImage(self, rect, image, *source):
                transform = self.deviceTransform()
                sample = source[0] if source else image.rect()
                self.along = (math.hypot(transform.m11(), transform.m12()) * rect.width()
                              * image.width() / sample.width() / 640)
                self.across = (math.hypot(transform.m21(), transform.m22()) * rect.height()
                               * image.height() / sample.height() / 256)

        # Sample the actual image draw call, including its mip size, dest rect
        # and painter transform. A viewport clip may uncover more flowers;
        # it must not stretch a flower like a rubber strip to reach the wrist.
        canvas = QImage(4, 4, QImage.Format_ARGB32_Premultiplied)
        painter = MeasureDraw(canvas)
        checked = 0
        try:
            for frame, pose, arms in self.motion_frames():
                for side, arm in enumerate(arms):
                    painter.along = None
                    self.art.arms._forearm(painter, arm, side)
                    if painter.along is None:
                        continue
                    info = (frame, side)
                    axis = arm.wrist - arm.elbow
                    projected = math.hypot(axis.x(), axis.y())
                    # The source's elbow and cuff landmarks are 519 texels apart.
                    self.assertAlmostEqual(painter.along*519., projected, delta=.15, msg=info)
                    self.assertLessEqual(painter.along*519., 33.15, info)
                    self.assertGreaterEqual(painter.across, .040, info)
                    self.assertLessEqual(painter.across, .135, info)
                    checked += 1
        finally:
            painter.end()
        self.assertGreater(checked, 350)

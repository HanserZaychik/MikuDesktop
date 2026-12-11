"""Head touch geometry and local expressions, checked against rendered pixels."""
from dataclasses import replace
import importlib.util
import math
import os
from pathlib import Path
import random
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    from motion import MotionEngine, Pose
    from rig import PuppetRenderer

    class HeadOnlyRenderer(PuppetRenderer):
        # Keep the production head and painter transforms. Hair/body silhouette
        # must not make a transparent point in the foreground head count as hit.
        def _hair(self, *args):
            pass

        def _body(self, *args):
            pass

        def _foot(self, *args):
            pass


def rgba_bytes(image):
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class TouchRigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = PuppetRenderer(ROOT / "assets")
        cls.head = HeadOnlyRenderer(ROOT / "assets")

    def test_head_hit_matches_rendered_head_across_scale_and_combined_transforms(self):
        tilted = replace(Pose(), head_angle=11, head_x=3.2, head_y=-4.0,
                         body_angle=-3.0, bob=2.4, turn=.75)
        opposite = replace(Pose(), head_angle=-9, head_x=-2.7, head_y=3.0,
                           body_angle=3.2, bob=-3.4, turn=-.70)
        suspended = replace(tilted, body_angle=-7.5, carry_mix=1, bob=-4.8)
        cases = ((160, 1, Pose(), 0), (270, 2, tilted, .45),
                 (440, 1, opposite, -.45), (160, 2, tilted, -.4), (270, 2, suspended, 0),
                 (440, 2, replace(tilted, irritation=1.0), 0),
                 (270, 1, replace(tilted, look_yaw=.94), .3),
                 (440, 2, replace(opposite, look_yaw=-.94), -.4))
        for size, dpr, pose, offset in cases:
            with self.subTest(size=size, dpr=dpr, offset=offset):
                image = self.head.render(size, pose, dpr=dpr, offset_x=offset)
                hits = misses = 0
                for y in range(3, size+11, 7):
                    for x in range(3, size-3, 7):
                        # A 4px-wide neighborhood excludes raster antialiasing
                        # boundaries from this geometry/texture-alpha comparison.
                        alpha = [image.pixelColor(round((x+dx)*dpr), round((y+dy)*dpr)).alpha()
                                 for dy in (-2, 0, 2) for dx in (-2, 0, 2)]
                        if min(alpha) >= 224:
                            self.assertTrue(self.renderer.head_hit(size, pose, x, y, offset_x=offset),
                                            f"Missed opaque head at {(x, y)}")
                            hits += 1
                        elif max(alpha) == 0:
                            self.assertFalse(self.renderer.head_hit(size, pose, x, y, offset_x=offset),
                                             f"Hit transparent head region at {(x, y)}")
                            misses += 1
                self.assertGreater(hits, 12)
                self.assertGreater(misses, 100)

    def test_head_hit_does_not_treat_visible_body_or_empty_canvas_as_head(self):
        for size in (160, 270, 440):
            with self.subTest(size=size):
                image = self.renderer.render(size, Pose())
                x, y = size*.5, size*.60
                self.assertTrue(self.renderer.hit_test(image, x, y), "Body test point left the illustration")
                self.assertFalse(self.renderer.head_hit(size, Pose(), x, y))
                for x, y in ((0, 0), (size-1, 0), (size-1, size+13),
                             (-.1, 0), (0, -.1), (size, 0), (0, size+14)):
                    self.assertFalse(self.renderer.head_hit(size, Pose(), x, y), (x, y))

    def test_subpixel_offset_translates_head_hit_without_changing_its_shape(self):
        size, pose, offset = 270, replace(Pose(), head_angle=6, body_angle=-2), .45
        moved_edges = 0
        for y in range(10, 155, 3):
            for x_index in range(0, size*2):
                x = x_index*.5+.125
                shifted = self.renderer.head_hit(size, pose, x, y, offset_x=offset)
                translated_query = self.renderer.head_hit(size, pose, x-offset, y)
                self.assertEqual(shifted, translated_query)
                moved_edges += shifted != self.renderer.head_hit(size, pose, x, y)
        self.assertGreater(moved_edges, 15, "The subpixel world offset was ignored by head hit testing")

    def test_carry_swing_stays_inside_the_frame_through_reversal_and_release(self):
        motion = MotionEngine(random.Random(18))
        for speed, held, frames in ((260, True, 75), (-260, True, 90), (0, False, 45)):
            for frame in range(frames):
                pose = motion.update(1/60, dragging=held, carry_speed=speed)
                if frame % 10 == 0:
                    image = self.renderer.render(270, pose)
                    for x in (0, image.width()-1):
                        edge = max(image.pixelColor(x, y).alpha() for y in range(image.height()))
                        self.assertLess(edge, 16, (speed, held, frame, x))

    def test_touch_smile_and_surprise_each_change_mouth_without_mouth_open_input(self):
        size = 270
        box = self.renderer.box("head_open")
        u, v, w, h = self.renderer.mouth_bounds
        scale = size/512
        x = math.floor((box.x()+u*box.width())*scale)-2
        y = math.floor((box.y()+v*box.height())*scale+5)-2
        width = math.ceil(w*box.width()*scale)+4
        height = math.ceil(h*box.height()*scale)+4
        neutral = self.renderer.render(size, Pose())
        baseline = rgba_bytes(neutral.copy(x, y, width, height))
        expressions = {}
        for channel in ("touch_smile", "surprise"):
            with self.subTest(channel=channel):
                pose = replace(Pose(), **{channel: 1.0})
                self.assertEqual(pose.mouth_open, 0)
                image = self.renderer.render(size, pose, speaking=False)
                actual = rgba_bytes(image.copy(x, y, width, height))
                changed = sum(a != b for a, b in zip(baseline, actual))
                mean_difference = sum(abs(a-b) for a, b in zip(baseline, actual))/len(baseline)
                self.assertGreater(changed, 20, f"{channel} did not visibly affect the mouth")
                self.assertGreater(mean_difference, .35)
                expressions[channel] = actual
        self.assertGreater(sum(a != b for a, b in zip(expressions["touch_smile"], expressions["surprise"])),
                           20, "Contented petting and surprise produced the same mouth")

    def mouth_image(self, pose, speaking=False):
        rig = self.renderer
        head = rig.parts["head_open"]
        u, v, _, _ = rig.mouth_bounds
        box = QRectF(-u*head.width(), -v*head.height(), head.width(), head.height())
        frame = rig.mouth_neutral.copy()
        p = QPainter(frame)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        rig._paint_mouth(p, box, pose, speaking, pose.irritation)
        p.end()
        return frame

    def test_edible_gifts_keep_visible_jaw_travel_through_a_full_smile(self):
        from comfort import ComfortReaction
        reaction = ComfortReaction()
        def lower_lip(frame):
            return max(y for y in range(24, 48) for x in range(29, 43)
                       if frame.pixelColor(x,y).red()-frame.pixelColor(x,y).green() > 45)
        for kind in ("gift_candy", "gift_daifuku", "gift_leek"):
            reaction.begin(kind, 0.)
            poses = [reaction.pose(Pose(), t) for t in (2.60, 2.98, 3.35)]
            self.assertTrue(all(p.touch_smile > .85 for p in poses))
            lips = [self.mouth_image(p) for p in poses]
            if kind == "gift_leek":
                self.assertTrue(all(p.tasting == 0 for p in poses))
                self.assertEqual(lips[1], lips[2])
            else:
                opened, sealed, again = map(lower_lip, lips)
                self.assertGreater(opened-sealed, 3)
                self.assertGreater(again-sealed, 3)

    def test_half_blink_clears_both_original_upper_lashes_above_the_moving_lid(self):
        r = self.renderer
        def bands(blink):
            head = r.parts["head_open"].copy()
            painter = QPainter(head)
            r._paint_face(painter, QRectF(head.rect()), Pose(blink=blink, gaze_x=.18), False)
            painter.end()
            return [sum(max(head.pixelColor(x,y).getRgb()[:3]) < 145
                        for x in range(cx-3,cx+4) for y in range(229,239)) for cx in (151, 253)]
        self.assertGreater(min(bands(0.)), 10)
        for blink in (.4, .65, .9, 1.):
            self.assertEqual(bands(blink), [0, 0])

    def test_short_pickup_has_its_own_lips_and_releases_to_neutral(self):
        engine = MotionEngine(random.Random(17))
        neutral = rgba_bytes(self.mouth_image(engine.pose))
        for _ in range(90):
            held = engine.update(1/120, dragging=True)
        pickup = rgba_bytes(self.mouth_image(held))
        pat = rgba_bytes(self.mouth_image(Pose(touch_smile=1)))
        self.assertGreater(sum(abs(a-b) for a, b in zip(pickup, pat)), 15000)
        self.assertGreater(sum(abs(a-b) for a, b in zip(pickup, neutral)), 12000)
        # Touch and pickup smiles meet at neutral; their contours never stack.
        handover = rgba_bytes(self.mouth_image(Pose(touch_smile=1, cuddle=.5)))
        self.assertEqual(handover, neutral)
        for _ in range(120):
            landed = engine.update(1/120)
        self.assertEqual(rgba_bytes(self.mouth_image(landed)), neutral)
        angry = Pose(irritation=1)
        self.assertEqual(rgba_bytes(self.mouth_image(angry)),
                         rgba_bytes(self.mouth_image(replace(angry, cuddle=1, touch_smile=1))))

    def test_speaking_while_held_opens_the_same_pink_mouth(self):
        def painted_span(frame):
            pixels = [(x, y) for y in range(20, 52) for x in range(14, 59)
                      if frame.pixelColor(x, y).red()-frame.pixelColor(x, y).green() > 49]
            return max(x for x, y in pixels)-min(x for x, y in pixels), max(y for x, y in pixels)-min(y for x, y in pixels)

        pose = Pose(cuddle=1, touch_smile=1)
        resting = self.mouth_image(pose)
        quiet = self.mouth_image(replace(pose, time=3*math.pi/27), speaking=True)
        voiced = self.mouth_image(replace(pose, time=math.pi/27), speaking=True)
        self.assertEqual(rgba_bytes(quiet), rgba_bytes(resting))
        w, h = painted_span(resting)
        spoken_w, spoken_h = painted_span(voiced)
        self.assertAlmostEqual(spoken_w, w, delta=2)
        self.assertGreater(spoken_h, h+3)

    def test_puff_uses_both_lower_cheeks_and_keeps_the_fringe_and_chin(self):
        size = 160
        box = self.renderer.box("head_open")
        def region(image, u, v, width, height):
            scale = size / 512
            return rgba_bytes(image.copy(math.floor((box.x()+u*box.width())*scale),
                                         math.floor(5+(box.y()+v*box.height())*scale),
                                         math.ceil(width*box.width()*scale),
                                         math.ceil(height*box.height()*scale)))
        base = replace(Pose(), blink=.68, gaze_x=-.45)
        neutral, mild, full = (self.renderer.render(size, replace(base, irritation=a)) for a in (0, .4, 1))
        for bounds in ((.275, .756, .10, .071), (.630, .756, .10, .071), self.renderer.mouth_bounds):
            with self.subTest(region=bounds):
                samples = [region(frame, *bounds) for frame in (neutral, mild, full)]
                change = [sum(abs(a-b) for a,b in zip(samples[0], frame)) for frame in samples[1:]]
                self.assertGreater(change[0], 20)
                self.assertGreater(change[1], change[0])
        for bounds in ((.38, .32, .23, .12), (.492, .866, .034, .027)):
            with self.subTest(protected_region=bounds):
                self.assertEqual(region(neutral, *bounds), region(full, *bounds))

    def test_puff_moves_real_skin_outward_and_keeps_the_tip_of_the_chin_fixed(self):
        box = self.renderer.box("head_open")
        def skin_contour(frame, y):
            row = round(2*(5+box.y()+y*box.height()/388))
            span = []
            for u in range(98, 311):
                x = round(2*(box.x()+u*box.width()/403))
                red, green, blue, _ = frame.pixelColor(x, row).getRgb()
                if red > 203 and red-green > 10 and green > blue:
                    span.append(u)
            return min(span), max(span)
        frames = [self.renderer.render(512, replace(Pose(), irritation=a), dpr=2) for a in (0, .4, 1)]
        initial, mid, full = (skin_contour(frame, 310) for frame in frames)
        self.assertTrue(initial[0] > mid[0] > full[0] and initial[1] < mid[1] < full[1])
        self.assertLess(full[0], initial[0]-7)
        self.assertGreater(full[1], initial[1]+7)
        self.assertGreater(initial[0]-full[0], full[1]-initial[1]+1)
        self.assertEqual(skin_contour(frames[0], 334), skin_contour(frames[-1], 334))

    def test_full_pout_presses_the_lips_into_one_short_tilted_line(self):
        size, dpr = 512, 3
        image = self.renderer.render(size, replace(Pose(), irritation=1), dpr=dpr)
        box = self.renderer.box("head_open")
        u, v, width, height = self.renderer.mouth_bounds
        top = (5+box.y()+box.height()*v)*dpr
        lip_height = box.height()*height*dpr
        line = []
        for portion in (.43, .46, .49, .52, .55, .58, .61, .64, .67):
            x = round((box.x()+box.width()*(u+portion*width))*dpr)
            rows = []
            for y in range(round(top+.35*lip_height), round(top+.76*lip_height)):
                ink = image.pixelColor(x, y)
                if ink.green() < 157 and ink.red()-ink.green() > 40:
                    rows.append(y)
            self.assertTrue(rows)
            line.append((sum(rows)/len(rows)-top)/lip_height)
        self.assertGreater(line[0]-line[-1], .035)
        for i, centre in enumerate(line):
            straight = line[0] + (line[-1]-line[0])*i/(len(line)-1)
            self.assertLess(abs(centre-straight), .028, "Lip seal must not form two smiling arcs")

    def test_pout_stays_separate_from_startle_and_can_speak(self):
        base = replace(Pose(), irritation=1.0)
        angry = rgba_bytes(self.renderer.render(270, base))
        other_mouths = replace(base, surprise=1.0, touch_smile=1.0, mouth_open=.55)
        self.assertEqual(angry, rgba_bytes(self.renderer.render(270, other_mouths)))
        speaking = rgba_bytes(self.renderer.render(270, base, speaking=True))
        self.assertGreater(sum(a != b for a,b in zip(angry, speaking)), 20)

if __name__ == "__main__":
    unittest.main()

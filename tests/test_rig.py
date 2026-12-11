"""Rendered-pixel checks for the layered Qt puppet; no network or bot imports."""
from dataclasses import replace
import importlib.util
import math
import os
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage
    from motion import MotionEngine, Pose
    from rig import PuppetRenderer


def rgba_bytes(image):
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


def _rgba_buf(image):
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits()), converted.width(), converted.height(), converted.bytesPerLine()


def _diff_byte_count(a: bytes, b: bytes, stride: int) -> int:
    if a == b:
        return 0
    mv_a, mv_b = memoryview(a), memoryview(b)
    diff = 0
    for off in range(0, len(a), stride):
        sa, sb = mv_a[off : off + stride], mv_b[off : off + stride]
        if sa != sb:
            diff += sum(x != y for x, y in zip(sa, sb))
    return diff


def _max_and_mean_diff(a: bytes, b: bytes, stride: int) -> tuple[int, float]:
    if a == b:
        return 0, 0.0
    mv_a, mv_b = memoryview(a), memoryview(b)
    max_d = 0
    total_d = 0
    for off in range(0, len(a), stride):
        sa, sb = mv_a[off : off + stride], mv_b[off : off + stride]
        if sa != sb:
            for x, y in zip(sa, sb):
                d = x - y if x >= y else y - x
                if d:
                    total_d += d
                    if d > max_d:
                        max_d = d
    return max_d, total_d / len(a)


def _noop(*_args, **_kwargs):
    return None


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class RigRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = PuppetRenderer(ROOT / "assets")

    def test_reaching_for_fufu_preserves_the_resting_kimono_at_both_endpoints(self):
        # Fufu uses separated kimono sleeves. Entering or leaving that drawing
        # while the main rig is breathing must not cause a one-frame jump.
        pose = Pose(breath=.91, sleeve_left=.8, head_angle=3)
        for dpr in (1., 1.5):
            base_img = self.renderer.render(270, pose, dpr)
            end_img = self.renderer.render(270, replace(pose, fufu_grip=.0001), dpr)
            baseline = bytes(base_img.constBits())
            endpoint = bytes(end_img.constBits())
            max_diff, _ = _max_and_mean_diff(baseline, endpoint, base_img.bytesPerLine())
            self.assertLessEqual(max_diff, 1)
        holding = replace(pose, fufu_show=1., fufu_lift=1., fufu_grip=1.)
        plain = self.renderer.render(270, pose)
        dressed = self.renderer.render(270, holding)
        self.assertEqual(dressed.copy(0, 0, 270, 94), plain.copy(0, 0, 270, 94))
        self.assertNotEqual(dressed.copy(110, 124, 54, 60), plain.copy(110, 124, 54, 60))

    def test_sizes_and_dpr_preserve_visible_transparent_silhouette(self):
        for size, dpr in ((160, 1.0), (270, 1.0), (270, 1.5), (270, 2.0), (440, 2.0)):
            with self.subTest(size=size, dpr=dpr):
                image = self.renderer.render(size, Pose(), dpr=dpr)
                self.assertEqual(image.width(), round(size*dpr))
                self.assertEqual(image.height(), round((size+14)*dpr))
                self.assertEqual(image.devicePixelRatio(), dpr)
                alpha = rgba_bytes(image)[3::4]
                solid = sum(a >= 16 for a in alpha)
                self.assertGreater(solid, len(alpha)*.05, "Puppet vanished or assets were not loaded")
                self.assertLess(solid, len(alpha)*.9, "Transparent canvas was replaced by a solid rectangle")
                for x, y in ((0, 0), (image.width()-1, 0), (0, image.height()-1), (image.width()-1, image.height()-1)):
                    self.assertEqual(image.pixelColor(x, y).alpha(), 0)

    def test_each_motion_channel_changes_visible_pixels(self):
        base_img = self.renderer.render(270, Pose())
        baseline = rgba_bytes(base_img)
        stride = base_img.width() * 4
        variants = {
            "blink": (replace(Pose(), blink=1), False),
            "gaze": (replace(Pose(), gaze_x=.9, gaze_y=-.7), False),
            "head": (replace(Pose(), head_angle=4, head_x=1.2), False),
            "left_hair": (replace(Pose(), hair_left=(7, 4, 2, 1)), False),
            "right_hair": (replace(Pose(), hair_right=(-7, -4, -2, -1)), False),
            "breath": (replace(Pose(), breath=1), False),
            "sleeves": (replace(Pose(), sleeve_left=8, sleeve_right=-8), False),
            "feet": (replace(Pose(), left_foot_x=6, right_foot_y=-4), False),
            "speaking": (replace(Pose(), time=.1), True),
            "turn": (replace(Pose(), turn=.78), False),
            "gesture": (replace(Pose(), gesture_l=-5, gesture_r=6), False),
            "mouth_action": (replace(Pose(), mouth_open=.5), False),
            "wrist": (replace(Pose(), gesture_r=12, wrist_r=9), False),
            "cloth_lag": (replace(Pose(), cloth_l=-4.5, cloth_r=4.5), False),
        }
        for name, (pose, speaking) in variants.items():
            with self.subTest(channel=name):
                rendered = rgba_bytes(self.renderer.render(270, pose, speaking=speaking))
                changed = _diff_byte_count(baseline, rendered, stride)
                self.assertGreater(changed, 30, f"{name} has no visible output")

    def test_hit_test_uses_rendered_alpha_at_actual_dpr(self):
        pose = replace(Pose(), head_angle=5, body_angle=-2.5, hair_left=(8, 2, 0, 0), blink=.7)
        for dpr in (1.0, 1.5, 2.0):
            image = self.renderer.render(270, pose, dpr=dpr)
            buf, _, _, bpl = _rgba_buf(image)
            saw_hit = saw_miss = False
            for y in range(0, 284, 9):
                py = int(y * dpr)
                row_off = py * bpl
                for x in range(0, 270, 9):
                    px = int(x * dpr)
                    expected = buf[row_off + px * 4 + 3] >= 16
                    actual = self.renderer.hit_test(image, x, y)
                    self.assertEqual(actual, expected, (dpr, x, y))
                    saw_hit |= actual
                    saw_miss |= not actual
            self.assertTrue(saw_hit and saw_miss)

    def test_hit_test_rejects_negative_subpixel_and_outside_points(self):
        image = QImage(8, 8, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(10, 100, 90, 255))
        for dpr in (1.0, 2.0):
            image.setDevicePixelRatio(dpr)
            for x, y in ((-.01, 0), (0, -.01), (-1, -1), (8/dpr, 0), (0, 8/dpr)):
                self.assertFalse(self.renderer.hit_test(image, x, y), (dpr, x, y))
        self.assertFalse(self.renderer.hit_test(QImage(), 0, 0))

    def test_subpixel_world_offset_updates_cached_edge_hit_regions(self):
        pose = replace(Pose(), head_angle=3, body_angle=-1.5, hair_right=(-4, -2, 0, 0))
        for dpr in (1.0, 2.0):
            baseline = self.renderer.render(270, pose, dpr=dpr)
            original_alpha = rgba_bytes(baseline)[3::4]
            for offset in (-.45, .45):
                with self.subTest(dpr=dpr, offset=offset):
                    shifted = self.renderer.render(270, pose, dpr=dpr, offset_x=offset)
                    shifted_alpha = rgba_bytes(shifted)[3::4]
                    changed_edges = [i for i, (a, b) in enumerate(zip(original_alpha, shifted_alpha))
                                     if (a >= 16) != (b >= 16)]
                    self.assertGreater(len(changed_edges), 20, "Subpixel translation did not move the visible edges")
                    self.assertEqual(self.renderer.last_image.cacheKey(), shifted.cacheKey())
                    for index in changed_edges[::max(1, len(changed_edges)//100)]:
                        x, y = (index % shifted.width())/dpr, (index//shifted.width())/dpr
                        self.assertEqual(self.renderer.hit_test(self.renderer.last_image, x, y),
                                         shifted_alpha[index] >= 16)

    def test_stance_feet_cancel_body_bob_without_ground_sliding(self):
        grounded = Pose()
        body_raised = replace(grounded, bob=-2, left_foot_y=2, right_foot_y=2, walk_mix=1)
        with patch.multiple(self.renderer, _hair=_noop, _body=_noop, _head=_noop):
            baseline = rgba_bytes(self.renderer.render(300, grounded))
            raised = rgba_bytes(self.renderer.render(300, body_raised))
        self.assertEqual(baseline, raised, "Foot offsets are relative to body; stance must cancel body bob")

    def test_companion_actions_are_visible_and_do_not_clip_the_canvas(self):
        """Exercise real action trajectories, including their largest gesture phases."""
        actions = ("greet", "nod", "stretch", "curious", "sway", "bow", "hop", "yawn", "shy", "tiptoe")
        max_sample = max(
            round(MotionEngine.ACTION_DURATIONS[name] * 0.76 * 120) for name in actions
        )
        # 所有对照组使用完全相同的 seed=38 与输入，预计算 1 份对照轨迹与按帧缓存图像
        control = MotionEngine(random.Random(38))
        for _ in range(120):
            control.update(1 / 120)
        control_poses = [control.update(1 / 120) for _ in range(max_sample + 1)]
        expected_cache = {}
        stride = 270 * 4

        for action, strength in ((name, level) for name in actions for level in (1, 2)):
            with self.subTest(action=action, strength=strength):
                engine = MotionEngine(random.Random(38))
                for _ in range(120):
                    engine.update(1 / 120)
                duration = engine.ACTION_DURATIONS[action]
                samples = {round(duration * fraction * 120) for fraction in (.22, .5, .76)}
                maximum_changed = 0
                for frame in range(max(samples) + 1):
                    pose = engine.update(1 / 120, action=action if frame == 0 else "none",
                                         action_strength=strength)
                    if frame not in samples:
                        continue
                    image = self.renderer.render(270, pose)
                    actual = rgba_bytes(image)
                    expected = expected_cache.get(frame)
                    if expected is None:
                        expected = rgba_bytes(self.renderer.render(270, control_poses[frame]))
                        expected_cache[frame] = expected
                    maximum_changed = max(maximum_changed, _diff_byte_count(actual, expected, stride))
                    width = image.width()
                    alpha = actual[3::4]
                    edge = alpha[:width] + alpha[-width:] + alpha[::width] + alpha[width - 1::width]
                    self.assertLess(max(edge), 16, f"{action} cuts off opaque artwork at frame {frame}")
                self.assertGreater(maximum_changed, 200, f"{action} has no visible action-specific movement")

    def test_strong_sleeve_gesture_visibly_lifts_hand_and_keeps_torso_anchored(self):
        with patch.multiple(self.renderer, _hair=_noop, _foot=_noop, _head=_noop):
            neutral = self.renderer.render(270, Pose())
            raised = self.renderer.render(270, replace(Pose(), gesture_r=14.5))

        def hand_y(image):
            # Isolate the pink hand, excluding the ivory robe and yellow flowers.
            buf, _, _, bpl = _rgba_buf(image)
            points = []
            for y in range(95, 185):
                row = y * bpl
                for x in range(180, 230):
                    off = row + x * 4
                    red, green, blue, alpha = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
                    if alpha > 180 and red > 170 and green > 120 and red - green > 18 and 5 < green - blue < 30:
                        points.append(y)
            self.assertGreater(len(points), 50, "The raised hand must remain visible")
            return sum(points) / len(points)

        self.assertGreater(hand_y(neutral) - hand_y(raised), 12,
                           "A strong greeting must lift the hand visibly at actual 270px pet size")
        for region in ((125, 111, 145, 126), (125, 136, 145, 146), (90, 241, 180, 250)):
            x0, y0, x1, y1 = region
            a, b = (image.copy(x0, y0, x1 - x0, y1 - y0) for image in (neutral, raised))
            before, after = bytes(a.constBits()), bytes(b.constBits())
            # More shoulder mesh columns slightly change antialiasing. Compare
            # premultiplied colour, so invisible RGB at the hem is irrelevant.
            _, mean_difference = _max_and_mean_diff(before, after, a.bytesPerLine())
            self.assertLess(mean_difference, 3,
                            "A sleeve gesture moved the collar, central obi or skirt hem")

    def test_tiny_action_onset_does_not_switch_mesh_or_flash_the_robe(self):
        baseline = self.renderer.render(270, Pose())
        before = bytes(baseline.constBits())
        stride = baseline.bytesPerLine()
        for gesture in (-1e-7, 1e-7):
            image = self.renderer.render(270, replace(Pose(), gesture_r=gesture))
            max_diff, mean_diff = _max_and_mean_diff(before, bytes(image.constBits()), stride)
            self.assertLessEqual(max_diff, 8, "An infinitesimal gesture switched the mesh raster")
            self.assertLess(mean_diff, .035)

    def test_wrist_and_trailing_cloth_move_distinct_regions(self):
        held = replace(Pose(), gesture_r=14.5)
        with patch.multiple(self.renderer, _hair=_noop, _foot=_noop, _head=_noop):
            images = {name: self.renderer.render(270, pose) for name, pose in (
                ("wrist_down", replace(held, wrist_r=9)),
                ("wrist_up", replace(held, wrist_r=-9)),
                ("cloth_left", replace(held, cloth_r=-4.5)),
                ("cloth_right", replace(held, cloth_r=4.5)))}

        def hand_y(image):
            buf, _, _, bpl = _rgba_buf(image)
            points = []
            for y in range(95, 160):
                row = y * bpl
                for x in range(180, 230):
                    off = row + x * 4
                    red, green, blue, alpha = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
                    if alpha > 180 and red > 170 and green > 120 and red - green > 18 and 5 < green - blue < 30:
                        points.append(y)
            self.assertGreater(len(points), 50)
            return sum(points) / len(points)

        self.assertGreater(hand_y(images["wrist_down"]) - hand_y(images["wrist_up"]), 1.5,
                           "Wrist motion must visibly move the hand while the arm is held")
        self.assertLess(abs(hand_y(images["cloth_left"]) - hand_y(images["cloth_right"])), .2,
                        "Trailing cloth must not drag the wrist along with it")
        for a, b in (("wrist_down", "wrist_up"), ("cloth_left", "cloth_right")):
            self.assertEqual(rgba_bytes(images[a].copy(0, 0, 150, 284)),
                             rgba_bytes(images[b].copy(0, 0, 150, 284)),
                             "A local right-side motion changed the torso or opposite sleeve")
        cloth_pixels = [rgba_bytes(images[name].copy(175, 165, 55, 65))
                        for name in ("cloth_left", "cloth_right")]
        self.assertGreater(_diff_byte_count(cloth_pixels[0], cloth_pixels[1], 55 * 4), 100,
                           "The delayed sleeve tip has no visible motion")

    def test_hop_lifts_both_visible_feet_with_the_body(self):
        engine = MotionEngine(random.Random(38))
        control = MotionEngine(random.Random(38))
        for _ in range(120):
            engine.update(1 / 120)
            control.update(1 / 120)
        greatest_lift = -1
        apex = None
        for frame in range(round(engine.ACTION_DURATIONS["hop"] * 120)):
            pose = engine.update(1 / 120, action="hop" if frame == 0 else "none")
            neutral = control.update(1 / 120)
            lift = neutral.bob - pose.bob
            if lift > greatest_lift:
                greatest_lift, apex = lift, (pose, neutral)
        self.assertGreater(greatest_lift, 2, "The hop must have an airborne phase")
        with patch.multiple(self.renderer, _hair=_noop, _body=_noop, _head=_noop):
            airborne, grounded = [self.renderer.render(300, pose) for pose in apex]
        air_alpha = rgba_bytes(airborne)[3::4]
        gnd_alpha = rgba_bytes(grounded)[3::4]
        w, h = airborne.width(), airborne.height()
        for left, right in ((0, 150), (150, 300)):
            def sole(alpha_buf):
                for y in range(h - 1, -1, -1):
                    if max(alpha_buf[y * w + left : y * w + right]) >= 128:
                        return y
                raise AssertionError("No foot pixels found")
            self.assertGreaterEqual(sole(gnd_alpha) - sole(air_alpha), 2,
                                    "A foot stayed on the ground while the body hopped")

    def test_blink_only_changes_eye_regions_and_keeps_visible_iris_opaque(self):
        neutral = self.renderer.render(512, Pose())
        half = self.renderer.render(512, replace(Pose(), blink=.5))
        before, w, h, bpl = _rgba_buf(neutral)
        after, _, _, _ = _rgba_buf(half)
        box = self.renderer.box("head_open")
        regions = []
        for eye in self.renderer.eyes:
            u, v, ew, eh = eye[0]
            regions.append((box.x() + u * box.width(), 5 + box.y() + v * box.height(), ew * box.width(), eh * box.height()))
        changed = 0
        mv_b, mv_a = memoryview(before), memoryview(after)
        for y in range(h):
            row = y * bpl
            if mv_b[row : row + w * 4] == mv_a[row : row + w * 4]:
                continue
            for x in range(w):
                off = row + x * 4
                if before[off : off + 4] == after[off : off + 4]:
                    continue
                changed += 1
                self.assertTrue(any(left - 2 <= x <= left + width + 2 and top - 2 <= y <= top + height + 2
                                    for left, top, width, height in regions), (x, y))
        self.assertGreater(changed, 200)
        for left, top, width, height in regions:
            # The registered tiles now include the brow and the full upper
            # lash. Sample the exposed gold of the iris below the half-shut lid.
            x, y = round(left + width * .5), round(top + height * .69)
            a, b = neutral.pixelColor(x, y), half.pixelColor(x, y)
            self.assertLessEqual(max(abs(i - j) for i, j in zip(a.getRgb(), b.getRgb())), 8,
                                 "Visible iris should keep its colour, not fade through a second lid")

    def test_closed_eyes_remove_iris_colour_instead_of_leaving_gray_ghosts(self):
        box = self.renderer.box("head_open")
        counts = []
        for closure in (0, .5, 1):
            image = self.renderer.render(512, replace(Pose(), blink=closure))
            buf, _, _, bpl = _rgba_buf(image)
            green = 0
            for eye in self.renderer.eyes:
                u, v, w, h = eye[0]
                y0 = round(5 + box.y() + (v + h * .18) * box.height())
                y1 = round(5 + box.y() + (v + h * .84) * box.height())
                x0 = round(box.x() + (u + w * .22) * box.width())
                x1 = round(box.x() + (u + w * .78) * box.width())
                for y in range(y0, y1):
                    row = y * bpl
                    for x in range(x0, x1):
                        off = row + x * 4
                        r, g, b = buf[off], buf[off + 1], buf[off + 2]
                        if g > r + 15 and g > b + 10:
                            green += 1
            counts.append(green)
        self.assertGreater(counts[0], 50)
        self.assertGreater(counts[0], counts[1])
        self.assertGreater(counts[1], counts[2])
        self.assertLess(counts[2], 5)

    def test_glancing_displaces_the_fringe_and_smile_further_than_the_temples(self):
        renderer = self.renderer
        center = renderer.render(270, Pose())
        c_buf, _, _, c_bpl = _rgba_buf(center)
        box = renderer.box("head_open")

        def patch_shift(t_buf, t_bpl, u, v):
            x = round((box.x() + u * box.width()) * 270 / 512)
            y = round(5 + (box.y() + v * box.height()) * 270 / 512)
            patch = []
            for j in range(y - 3, y + 4):
                row = j * c_bpl
                for i in range(x - 4, x + 5):
                    off = row + i * 4
                    patch.append((i, j, c_buf[off], c_buf[off + 1], c_buf[off + 2], c_buf[off + 3]))

            def difference(dx):
                total = 0
                for i, j, r, g, b, a in patch:
                    off = j * t_bpl + (i + dx) * 4
                    total += (abs(r - t_buf[off]) + abs(g - t_buf[off + 1])
                              + abs(b - t_buf[off + 2]) + abs(a - t_buf[off + 3]))
                return total

            return min(range(-15, 16), key=difference)

        for yaw in (-1, 1):
            turned = renderer.render(270, Pose(look_yaw=yaw))
            t_buf, _, _, t_bpl = _rgba_buf(turned)
            smile, fringe = (yaw * patch_shift(t_buf, t_bpl, .50, v) for v in (.781, .43))
            flowers = [yaw * patch_shift(t_buf, t_bpl, u, .415) for u in (.15, .846)]
            self.assertGreater(min(smile, fringe), max(flowers) + 2)
            self.assertGreater(yaw * (flowers[0] - flowers[1]), 2)
        self.assertEqual(renderer.render(270, Pose()), center)

    def test_hair_attachment_uses_rotating_neck_pivot_and_turn(self):
        renderer = self.renderer
        roots_captured = {}
        orig_warp = renderer._warp

        def capture_warp(painter, image, mapping, columns=1, rows=18):
            for name in ("left_hair", "right_hair"):
                if image is renderer.parts[name]:
                    pivot = renderer.config["parts"][name]["pivot"][0]
                    roots_captured[name] = {u: mapping(u, 0) for u in (0, pivot, 1)}
            return orig_warp(painter, image, mapping, columns, rows)

        head = renderer.box("head_open")
        pivot_x, pivot_y = head.center().x(), head.bottom() - 16
        with patch.object(renderer, "_warp", side_effect=capture_warp):
            for turn, angle, yaw in ((-.78, -10, 0), (.78, 10, 0), (.13, 2, .9), (-.13, -2, -.9)):
                pose = replace(Pose(), turn=turn, head_angle=angle, head_x=1.1, head_y=-.7, look_yaw=yaw)
                renderer.render(270, pose)
                for name, roots in roots_captured.items():
                    box = renderer.box(name)
                    root_x = box.x() + box.width() * renderer.config["parts"][name]["pivot"][0]
                    root_offset = head.width() * renderer._look_offset((root_x - head.x()) / head.width(),
                                                                       (box.y() - head.y()) / head.height(), yaw)
                    for u, actual in roots.items():
                        x = (box.x() + u * box.width() + root_offset - pivot_x) * (1 - .055 * abs(turn))
                        y = box.y() - pivot_y
                        a = math.radians(angle)
                        expected = (pivot_x + x * math.cos(a) - y * math.sin(a) + pose.head_x * 512 / 300 + turn * 4,
                                    pivot_y + x * math.sin(a) + y * math.cos(a) + pose.head_y * 512 / 300)
                        self.assertAlmostEqual(actual[0], expected[0], places=5)
                        self.assertAlmostEqual(actual[1], expected[1], places=5)

    def test_long_simulation_and_stalls_render_without_invalid_geometry(self):
        engine = MotionEngine(random.Random(8))
        for index in range(360):
            pose = engine.update(.016 if index % 31 else 100,
                locomotion_speed=32 if index < 160 else -32 if index < 250 else 0,
                gaze=(math.sin(index * .08), math.cos(index * .06)),
                expression=("idle", "happy", "thinking", "sleepy")[(index // 90) % 4],
                dragging=270 <= index < 300)
            if index % 30 == 0:
                image = self.renderer.render(160, pose)
                self.assertFalse(image.isNull())
                self.assertGreaterEqual(max(rgba_bytes(image)[3::4]), 16)

    def test_signed_arm_rig_distinguishes_outward_lift_and_inward_tuck(self):
        with patch.multiple(self.renderer, _hair=_noop, _foot=_noop, _head=_noop):
            neutral = self.renderer.render(270, Pose())
            lifted = self.renderer.render(270, replace(Pose(), gesture_r=12.0))
            tucked = self.renderer.render(270, replace(Pose(), gesture_r=-8.5))

        def right_hand_centroid(image):
            buf, _, _, bpl = _rgba_buf(image)
            xs, ys = [], []
            for y in range(95, 195):
                row = y * bpl
                for x in range(165, 240):
                    off = row + x * 4
                    red, green, blue, alpha = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
                    if alpha > 180 and red > 170 and green > 120 and red - green > 18 and 5 < green - blue < 30:
                        xs.append(x)
                        ys.append(y)
            self.assertGreater(len(xs), 45)
            return sum(xs) / len(xs), sum(ys) / len(ys)

        nx, ny = right_hand_centroid(neutral)
        lx, ly = right_hand_centroid(lifted)
        tx, ty = right_hand_centroid(tucked)
        self.assertLess(ly, ny - 8.0, "Outward positive gesture_r must lift the right hand")
        self.assertLess(tx, nx - 3.5, "Inward negative gesture_r must tuck the right hand toward the body")
        self.assertGreater(lx - tx, 4.0, "Positive and negative gestures must not collapse via abs()")


if __name__ == "__main__":
    unittest.main()

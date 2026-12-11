"""Meaningful motion invariants, using deterministic RNG and no real sleeps."""
from dataclasses import fields
import math
import random
import unittest

from motion import MotionEngine, Pose

_POSE_FIELD_NAMES = tuple(f.name for f in fields(Pose))


class AlwaysDoubleRandom:
    def uniform(self, low, high):
        return (low + high) / 2

    def random(self):
        return 0.0


class MotionTests(unittest.TestCase):
    NEW_ACTIONS = ("curious", "sway", "bow", "hop", "yawn", "shy", "tiptoe")
    def engine(self, seed=2):
        return MotionEngine(random.Random(seed))

    def run_for(self, engine, seconds, fps=60, **inputs):
        pose = engine.pose
        for _ in range(round(seconds * fps)):
            pose = engine.update(1 / fps, **inputs)
        return pose

    def assert_pose_close(self, left, right, places=9):
        tol = 0.5 * (10 ** (-places))
        for name in _POSE_FIELD_NAMES:
            a, b = getattr(left, name), getattr(right, name)
            if isinstance(a, tuple):
                for av, bv in zip(a, b):
                    if abs(av - bv) >= tol:
                        self.assertAlmostEqual(av, bv, places=places, msg=name)
            else:
                if abs(a - b) >= tol:
                    self.assertAlmostEqual(a, b, places=places, msg=name)

    def test_same_motion_at_30_60_and_144_fps(self):
        poses = []
        for fps in (30, 60, 144):
            poses.append(self.run_for(self.engine(), 8, fps,
                                     locomotion_speed=44, gaze=(.7, -.4), expression="happy"))
        self.assert_pose_close(poses[0], poses[1])
        self.assert_pose_close(poses[0], poses[2])

    def test_blinks_and_double_blinks_have_frame_independent_timing(self):
        slow = MotionEngine(AlwaysDoubleRandom())
        fast = MotionEngine(AlwaysDoubleRandom())
        beginnings = []
        previous = 0.0
        for _ in range(8 * 30):
            a = slow.update(1 / 30)
            for _ in range(4):
                b = fast.update(1 / 120)
            self.assertAlmostEqual(a.blink, b.blink, places=10)
            if a.blink > .05 and previous <= .05:
                beginnings.append(a.time)
            previous = a.blink
        self.assertEqual(len(beginnings), 2)
        self.assertTrue(4.25 <= beginnings[0] <= 4.32)
        self.assertTrue(.35 < beginnings[1] - beginnings[0] < .5)

    def test_long_pause_and_invalid_inputs_stay_bounded(self):
        engine = self.engine()
        pose = engine.update(3600, locomotion_speed=1e12, gaze=(math.inf, -99), dragging=True)
        self.assertLessEqual(pose.time, .25000001)
        for field in fields(pose):
            value = getattr(pose, field.name)
            for scalar in value if isinstance(value, tuple) else (value,):
                self.assertTrue(math.isfinite(scalar), field.name)
                self.assertLess(abs(scalar), 40, field.name)
        before = pose
        for dt in (math.nan, -2, "bad"):
            pose = engine.update(dt, locomotion_speed=math.nan, gaze=None)
            self.assert_pose_close(before, pose)

    def test_gait_uses_distance_and_planted_foot_cancels_screen_motion(self):
        engine = self.engine()
        pose = self.run_for(engine, 3, locomotion_speed=48)
        self.assertGreater(pose.walk_mix, .999)
        self.assertAlmostEqual(pose.walk_phase, .5, places=8)
        for _ in range(120):
            pose = engine.update(1 / 120, locomotion_speed=48)
            if .1 < pose.walk_phase < .2:
                before = pose
                after = engine.update(1 / 120, locomotion_speed=48)
                self.assertAlmostEqual(after.left_foot_x - before.left_foot_x, -48 / 120, places=6)
                self.assertAlmostEqual(after.left_foot_y + after.bob, 0, places=6)
                break
        else:
            self.fail("Gait never reached its grounded phase")
        phase = after.walk_phase
        stopped = self.run_for(engine, 2)
        self.assertAlmostEqual(stopped.walk_phase, phase, places=10)
        self.assertLess(stopped.walk_mix, 1e-5)
        self.assertLess(abs(stopped.left_foot_x) + abs(stopped.right_foot_y), 1e-3)

    def test_reversal_sleep_and_wake_are_smooth(self):
        engine = self.engine()
        before = self.run_for(engine, 1, locomotion_speed=45)
        reversal = engine.update(1 / 120, locomotion_speed=-45)
        self.assertLess(abs(reversal.body_angle - before.body_angle), .3)
        self.assertLess(abs(reversal.left_foot_x - before.left_foot_x), 1.0)
        closing = engine.update(1 / 120, expression="sleepy")
        self.assertLess(closing.blink, .08)
        asleep = self.run_for(engine, 2, expression="sleepy")
        self.assertGreater(asleep.blink, .93)
        waking = engine.update(1 / 120, expression="idle")
        self.assertLess(abs(waking.blink - asleep.blink), .08)

    def test_hair_has_inertia_and_settles_without_idle_thrash(self):
        engine = self.engine()
        moving = self.run_for(engine, .5, locomotion_speed=65, gaze=(1, -.3), dragging=False)
        self.assertGreater(max(abs(x) for x in moving.hair_left), .2)
        self.assertNotEqual(moving.hair_left, moving.hair_right)
        settled = self.run_for(engine, 12)
        self.assertLess(max(abs(x) for x in settled.hair_left + settled.hair_right), .35)
        self.assertLess(abs(settled.body_angle), .01)
        self.assertLess(abs(settled.sleeve_left) + abs(settled.sleeve_right), .02)

    def test_breeze_moves_hair_and_sleeves_then_settles(self):
        engine = self.engine()
        windy = self.run_for(engine, 1.5, breeze=True)
        self.assertGreater(sum(windy.hair_left), 3.)
        self.assertGreater(sum(windy.hair_right), 3.)
        self.assertGreater(windy.sleeve_left, .1)
        self.assertGreater(windy.sleeve_right, .1)
        self.assertEqual(windy.walk_mix, 0.)
        first_calm = engine.update(1/120)
        self.assertLess(abs(windy.hair_left[0] - first_calm.hair_left[0]), .15)
        calm = self.run_for(engine, 5.)
        self.assertLess(max(abs(a) for a in calm.hair_left + calm.hair_right), .35)

    def test_stop_lands_swing_foot_without_sliding_support_then_replants(self):
        engine = self.engine()
        self.run_for(engine, 2, locomotion_speed=48)
        for _ in range(120):
            pose = engine.update(1 / 120, locomotion_speed=48)
            if .14 < pose.walk_phase < .18:
                break
        support_x = pose.left_foot_x
        self.assertLess(pose.right_foot_y + pose.bob * pose.walk_mix, -2)
        samples = [pose]
        for frame in range(150):
            pose = engine.update(1 / 120)
            samples.append(pose)
            for side in ("left", "right"):
                lift = getattr(pose, side + "_foot_y") + pose.bob * pose.walk_mix
                self.assertLessEqual(lift, 1e-8, "A foot must never penetrate the ground")
            if frame < 12:
                self.assertAlmostEqual(pose.left_foot_x, support_x, places=10)
                self.assertAlmostEqual(pose.left_foot_y + pose.bob * pose.walk_mix, 0, places=8)
        self.assertTrue(any(p.left_foot_y + p.bob * p.walk_mix < -.5 for p in samples[20:]))
        self.assertAlmostEqual(pose.left_foot_x, 0, places=8)
        self.assertAlmostEqual(pose.right_foot_x, 0, places=8)
        for before, after in zip(samples, samples[1:]):
            self.assertLess(abs(after.left_foot_x - before.left_foot_x), 1.0)
            self.assertLess(abs(after.right_foot_x - before.right_foot_x), 1.0)

    def test_turn_and_reversal_are_continuous_then_return_to_neutral(self):
        engine = self.engine()
        pose = self.run_for(engine, 1.5, locomotion_speed=40)
        self.assertGreater(pose.turn, .7)
        turns = [pose.turn]
        for _ in range(120):
            next_pose = engine.update(1 / 120, locomotion_speed=-40)
            self.assertLess(abs(next_pose.turn - pose.turn), .06)
            self.assertLess(abs(next_pose.left_foot_x - pose.left_foot_x), 1.5)
            self.assertLess(abs(next_pose.right_foot_x - pose.right_foot_x), 1.5)
            pose = next_pose
            turns.append(pose.turn)
        self.assertLess(pose.turn, -.7)
        self.assertTrue(any(abs(turn) < .05 for turn in turns))
        resting = self.run_for(engine, 2)
        self.assertLess(abs(resting.turn), .001)

    def test_stop_restart_actions_and_neutral_gaze_match_at_different_fps(self):
        results = []
        for fps in (30, 60, 144):
            engine = self.engine(12)
            engine.update(0, action="greet")
            poses = []
            for seconds, speed in ((1, 40), (1/6, 0), (1, -40), (1, 0)):
                poses.append(self.run_for(engine, seconds, fps, locomotion_speed=speed))
            results.append(poses)
        for sample_index in range(4):
            self.assert_pose_close(results[0][sample_index], results[1][sample_index])
            self.assert_pose_close(results[0][sample_index], results[2][sample_index])

    def test_action_pulse_survives_zero_dt_and_held_name_does_not_repeat(self):
        engine = self.engine()
        engine.update(0, action="greet")
        engine.update(1/240, action="none")
        engine.update(1/240, action="none")
        active = self.run_for(engine, .5)
        self.assertGreater(active.gesture_r, 3)
        # A held name triggers once, then expires even while still held.
        engine.update(0, action="greet")
        expired = self.run_for(engine, 5, action="greet")
        self.assertLess(abs(expired.gesture_l) + abs(expired.gesture_r), .001)
        self.assertLess(expired.mouth_open, .001)
        engine.update(0, action="none")
        engine.update(0, action="greet")
        replayed = self.run_for(engine, .5, action="greet")
        self.assertGreater(replayed.gesture_r, 3)
        blink = self.engine()
        blink.update(0, action="blink")
        forced = blink.update(.05, action="none")
        self.assertGreater(forced.blink, .3)

    def test_nod_and_stretch_have_finite_subtle_envelopes(self):
        baseline = self.engine()
        plain = self.run_for(baseline, .65)
        normal = self.run_for(baseline, 5)
        for action in ("nod", "stretch"):
            with self.subTest(action=action):
                active = self.engine()
                active.update(0, action=action)
                middle = self.run_for(active, .65)
                if action == "nod":
                    self.assertGreater(middle.head_y - plain.head_y, .5)
                else:
                    self.assertLess(middle.gesture_l, -3)
                    self.assertGreater(middle.gesture_r, 3)
                    self.assertLess(middle.bob - plain.bob, -.5)
                ended = self.run_for(active, 5)
                self.assertAlmostEqual(ended.head_y, normal.head_y, places=5)
                self.assertLess(abs(ended.gesture_l) + abs(ended.gesture_r), .001)
                self.assertLess(ended.mouth_open, .001)

    def test_eyes_acquire_a_new_target_before_the_head_turns_and_both_return(self):
        for fps in (30, 60, 120):
            with self.subTest(fps=fps):
                engine = self.engine()
                def look(x, seconds):
                    for _ in range(round(fps*seconds)):
                        pose = engine.update(1/fps, gaze=(x, 0))
                    return pose
                first = look(1, .10)
                self.assertGreater(first.look_eyes, .35)
                self.assertLess(first.look_yaw, .06)
                held = look(1, .90)
                self.assertGreater(held.look_yaw, .95)
                reversed_gaze = look(-1, .20)
                self.assertLess(reversed_gaze.look_eyes, -.6)
                self.assertGreater(reversed_gaze.look_yaw, .55)
                look(-1, .80)
                centered = look(0, 2.)
                self.assertLess(abs(centered.look_yaw), .001)
                self.assertLess(abs(centered.look_eyes), .001)

    def test_idle_eye_saccades_are_tiny_and_yield_to_deliberate_gaze(self):
        engine = self.engine(11)
        gazes = []
        for _ in range(12 * 60):
            pose = engine.update(1 / 60)
            gazes.append((pose.gaze_x, pose.gaze_y))
        self.assertGreater(max(abs(x) for x, _ in gazes), .01)
        self.assertLess(max(abs(x) for x, _ in gazes), .07)
        self.assertLess(max(abs(y) for _, y in gazes), .035)
        directed = self.run_for(engine, 2, gaze=(.8, -.6))
        self.assertAlmostEqual(directed.gaze_x, .8, places=5)
        self.assertAlmostEqual(directed.gaze_y, -.6, places=5)

    def test_new_actions_keep_the_same_trajectory_at_30_60_and_144_fps(self):
        for action in self.NEW_ACTIONS:
            with self.subTest(action=action):
                trajectories = []
                for fps in (30, 60, 144):
                    engine = self.engine(18)
                    engine.update(0, action=action)
                    trajectories.append([self.run_for(engine, .5, fps) for _ in range(12)])
                for index in range(12):
                    self.assert_pose_close(trajectories[0][index], trajectories[1][index])
                    self.assert_pose_close(trajectories[0][index], trajectories[2][index])

    def test_new_actions_are_finite_bounded_and_do_not_repeat_when_held(self):
        # 对照组与 action 无关，仅预计算 1 次末态，100% 等价于每次重跑
        baseline = self.engine(5)
        for _ in range(8 * 120):
            normal = baseline.update(1 / 120)
        for action in self.NEW_ACTIONS:
            with self.subTest(action=action):
                engine = self.engine(5)
                previous = engine.pose
                active_samples = 0
                max_head = max_body = 0.0
                min_lf = min_rf = 0.0
                max_dhead = max_dbob = max_dlf = max_dmouth = 0.0
                mix_ok = True
                for _ in range(8 * 120):
                    pose = engine.update(1 / 120, action=action)
                    if pose.action_mix > .3:
                        active_samples += 1
                    if not (0 <= pose.action_mix <= 1):
                        mix_ok = False
                    ha = abs(pose.head_angle)
                    if ha > max_head:
                        max_head = ha
                    ba = abs(pose.body_angle)
                    if ba > max_body:
                        max_body = ba
                    if pose.left_foot_y < min_lf:
                        min_lf = pose.left_foot_y
                    if pose.right_foot_y < min_rf:
                        min_rf = pose.right_foot_y
                    dh = abs(pose.head_angle - previous.head_angle)
                    if dh > max_dhead:
                        max_dhead = dh
                    db = abs(pose.bob - previous.bob)
                    if db > max_dbob:
                        max_dbob = db
                    dlf = abs(pose.left_foot_y - previous.left_foot_y)
                    if dlf > max_dlf:
                        max_dlf = dlf
                    dm = abs(pose.mouth_open - previous.mouth_open)
                    if dm > max_dmouth:
                        max_dmouth = dm
                    previous = pose
                self.assertTrue(mix_ok)
                self.assertLess(max_head, 7)
                self.assertLess(max_body, 3)
                self.assertGreaterEqual(min_lf, -5.01)
                self.assertGreaterEqual(min_rf, -5.01)
                self.assertLess(max_dhead, .3)
                self.assertLess(max_dbob, .4)
                self.assertLess(max_dlf, .35)
                self.assertLess(max_dmouth, .04)
                self.assertGreater(active_samples, 70)
                self.assertLess(pose.action_mix, .0001)
                # Hair pendulums retain tiny physical tails after the authored
                # action finishes; below 0.0001 degree/pixel is visually at rest.
                self.assert_pose_close(pose, normal, places=4)

    def test_each_new_action_has_a_readable_distinct_physical_signature(self):
        baseline = self.engine(21)
        base_trace = [baseline.update(1 / 120) for _ in range(4 * 120)]
        traces = {}
        for action in self.NEW_ACTIONS:
            engine = self.engine(21)
            engine.update(0, action=action)
            traces[action] = [(engine.update(1 / 120), normal) for normal in base_trace]
        curious = traces["curious"]
        self.assertLess(min(p.gaze_x-b.gaze_x for p, b in curious), -.25)
        self.assertGreater(max(p.gaze_x-b.gaze_x for p, b in curious), .25)
        sway = traces["sway"]
        self.assertLess(min(p.body_angle-b.body_angle for p, b in sway), -.6)
        self.assertGreater(max(p.body_angle-b.body_angle for p, b in sway), .6)
        self.assertGreater(max(p.head_y-b.head_y for p, b in traces["bow"]), 2.5)
        self.assertTrue(any(p.mouth_open > .5 and p.blink > .75 for p, _ in traces["yawn"]))
        self.assertTrue(any(p.head_angle-b.head_angle < -3 and p.gaze_y-b.gaze_y > .1
                            for p, b in traces["shy"]))
        self.assertTrue(any(p.left_foot_angle > 3 and p.right_foot_angle < -3
                            and p.bob-b.bob < -1.5 for p, b in traces["tiptoe"]))
        hop = traces["hop"]
        self.assertGreater(max(p.bob-b.bob for p, b in hop[:45]), .35, "Hop needs a visible preparation")
        airborne = [(p, b) for p, b in hop if p.left_foot_y < -2]
        self.assertTrue(airborne)
        for pose, normal in airborne:
            self.assertAlmostEqual(pose.left_foot_y, pose.right_foot_y, places=8)
            self.assertEqual(pose.left_foot_x, 0)
            self.assertEqual(pose.right_foot_x, 0)
            self.assertLess(pose.bob-normal.bob, -1.5)

    def test_replacing_an_action_and_triggering_during_walk_remain_continuous(self):
        engine = self.engine()
        engine.update(0, action="yawn")
        previous = self.run_for(engine, 1.5)
        next_pose = engine.update(1/120, action="hop")
        self.assertLess(abs(next_pose.mouth_open-previous.mouth_open), .04)
        self.assertLess(abs(next_pose.head_angle-previous.head_angle), .3)
        walking = self.engine()
        self.run_for(walking, 2, locomotion_speed=48)
        walking.update(0, action="hop")
        action_poses = [walking.update(1/120, locomotion_speed=48) for _ in range(180)]
        self.assertTrue(all(abs(p.turn) <= 1 for p in action_poses))
        self.assertLess(max(abs(p.left_foot_angle) for p in action_poses), 18)
        self.assertLess(max(abs(p.right_foot_angle) for p in action_poses), 18)
        self.assertLess(max(p.action_mix for p in action_poses), 1.00001)

    def test_strength_is_captured_with_short_frame_pulse_and_replaced_per_action(self):
        captured, constant, control = self.engine(10), self.engine(10), self.engine(10)
        captured.update(0, action="greet", action_strength=2)
        constant.update(0, action="greet", action_strength=2)
        for _ in range(144):
            a = captured.update(1/144, action_strength=.5)
            b = constant.update(1/144, action_strength=2)
            control.update(1/144)
            self.assert_pose_close(a, b)
        self.assertGreater(a.gesture_r, 10)
        captured.update(0, action="nod", action_strength=.5)
        maximum_dip = 0
        for _ in range(3*120):
            pose = captured.update(1/120, action_strength=2)
            plain = control.update(1/120)
            maximum_dip = max(maximum_dip, pose.head_y-plain.head_y)
        self.assertTrue(.7 < maximum_dip < 1.1, "Replacement must use its own captured strength")

    def test_strong_explicit_actions_are_clearly_larger_but_bounded(self):
        control = self.engine(9)
        control_trace = [control.update(1 / 120) for _ in range(5 * 120)]
        peaks = {}
        for action in ("greet", "nod", "hop"):
            normal, strong = self.engine(9), self.engine(9)
            normal.update(0, action=action)
            strong.update(0, action=action, action_strength=2)
            values = {"normal": 0.0, "strong": 0.0}
            channel = {"greet": "gesture_r", "nod": "head_y", "hop": "left_foot_y"}[action]
            previous = strong.pose
            max_dhy = max_dbob = 0.0
            min_lfy = 0.0
            for plain in control_trace:
                a, b = normal.update(1 / 120), strong.update(1 / 120)
                pv = getattr(plain, channel)
                da = abs(getattr(a, channel) - pv)
                db = abs(getattr(b, channel) - pv)
                if da > values["normal"]:
                    values["normal"] = da
                if db > values["strong"]:
                    values["strong"] = db
                dhy = abs(b.head_y - previous.head_y)
                if dhy > max_dhy:
                    max_dhy = dhy
                dbb = abs(b.bob - previous.bob)
                if dbb > max_dbob:
                    max_dbob = dbb
                if action == "hop":
                    if abs(b.left_foot_y - b.right_foot_y) >= 0.5e-9:
                        self.assertAlmostEqual(b.left_foot_y, b.right_foot_y, places=9)
                    if b.left_foot_y < min_lfy:
                        min_lfy = b.left_foot_y
                    if b.left_foot_y < -7:
                        self.assertLess(abs((b.bob - plain.bob) - b.left_foot_y), .2)
                previous = b
            self.assertLess(max_dhy, .5)
            self.assertLess(max_dbob, .7)
            if action == "hop":
                self.assertGreaterEqual(min_lfy, -9)
            peaks[action] = values
        self.assertTrue(13 < peaks["greet"]["strong"] <= 16)
        self.assertGreater(peaks["greet"]["strong"], 1.9*peaks["greet"]["normal"])
        self.assertTrue(4.0 < peaks["nod"]["strong"] < 6.8)
        self.assertGreater(peaks["nod"]["strong"], 2.0*peaks["nod"]["normal"])
        self.assertTrue(7.5 < peaks["hop"]["strong"] <= 9)

    def test_strong_actions_and_replacements_are_frame_rate_independent(self):
        trajectories = []
        for fps in (30, 60, 144):
            engine = self.engine(7)
            samples = []
            for action in ("greet", "nod", "hop", "yawn"):
                engine.update(0, action=action, action_strength=2)
                samples.extend(self.run_for(engine, .5, fps) for _ in range(3))
            trajectories.append(samples)
        for index in range(len(trajectories[0])):
            self.assert_pose_close(trajectories[0][index], trajectories[1][index])
            self.assert_pose_close(trajectories[0][index], trajectories[2][index])

    def test_strength_does_not_scale_ambient_motion_and_invalid_values_are_bounded(self):
        ordinary, strong_setting = self.engine(3), self.engine(3)
        for _ in range(4*60):
            normal = ordinary.update(1/60, locomotion_speed=32, gaze=(.6, -.2), expression="happy")
            unchanged = strong_setting.update(1/60, locomotion_speed=32, gaze=(.6, -.2),
                                              expression="happy", action_strength=2)
            self.assert_pose_close(normal, unchanged)
        for provided, expected in ((1e9, 2), (math.nan, 1), (-10, .5)):
            with self.subTest(strength=provided):
                bounded, reference = self.engine(8), self.engine(8)
                bounded.update(0, action="nod", action_strength=provided)
                reference.update(0, action="nod", action_strength=expected)
                self.assert_pose_close(self.run_for(bounded, .75), self.run_for(reference, .75))

    def test_explicit_blink_responds_immediately_when_open_and_recovers_from_yawn(self):
        open_eyes = self.engine()
        open_eyes.update(0, action="blink", action_strength=2)
        quick = [open_eyes.update(1/120) for _ in range(48)]
        self.assertGreater(max(p.blink for p in quick[:12]), .8)
        self.assertGreater(max(p.blink for p in quick), .99)
        self.assertLess(quick[-1].blink, .01)

        yawning = self.engine()
        yawning.update(0, action="yawn", action_strength=2)
        previous = self.run_for(yawning, 1.5)
        self.assertGreater(previous.blink, .9)
        self.assertGreater(previous.mouth_open, .7)
        yawning.update(0, action="blink", action_strength=2)
        poses = []
        for _ in range(150):
            pose = yawning.update(1/120)
            self.assertLess(abs(pose.blink-previous.blink), .13)
            self.assertLess(abs(pose.mouth_open-previous.mouth_open), .05)
            poses.append(pose)
            previous = pose
        self.assertLess(min(p.blink for p in poses[36:50]), .01)
        self.assertGreater(max(p.blink for p in poses[62:72]), .99)
        self.assertLess(poses[-1].blink, .01)
        self.assertLess(poses[-1].mouth_open, .01)
        self.assertLess(abs(poses[-1].gesture_r), .01)
        self.assertLess(poses[-1].action_mix, .01)

    def test_default_blink_keeps_natural_cycle_but_strong_blink_is_not_swallowed(self):
        default, control, explicit = (MotionEngine(AlwaysDoubleRandom()) for _ in range(3))
        for engine in (default, control, explicit):
            pose = self.run_for(engine, 4.3)
            self.assertGreater(pose.blink, .3)
        default.update(0, action="blink")
        explicit.update(0, action="blink", action_strength=2)
        samples = []
        for _ in range(150):
            self.assert_pose_close(default.update(1/120), control.update(1/120))
            samples.append(explicit.update(1/120))
        self.assertLess(min(p.blink for p in samples[36:50]), .01)
        self.assertGreater(max(p.blink for p in samples[62:72]), .99)
        self.assertLess(samples[-1].action_mix, .01)

    def test_explicit_blink_from_yawn_is_frame_rate_independent(self):
        trajectories = []
        for fps in (30, 60, 144):
            engine = self.engine(16)
            engine.update(0, action="yawn", action_strength=2)
            self.run_for(engine, 1.5, fps)
            engine.update(0, action="blink", action_strength=2)
            trajectories.append([self.run_for(engine, 1/6, fps) for _ in range(9)])
        for index in range(9):
            self.assert_pose_close(trajectories[0][index], trajectories[1][index])
            self.assert_pose_close(trajectories[0][index], trajectories[2][index])

    def test_greet_holds_arm_for_two_wrist_waves_then_sleeve_settles(self):
        engine = self.engine()
        engine.update(0, action="greet", action_strength=2)
        poses = [engine.update(1/120) for _ in range(4*120)]
        held = [p.gesture_r for p in poses if .8 < p.time < 1.45]
        self.assertGreater(min(held), 14)
        self.assertLess(max(held)-min(held), .6, "The shoulder holds; the wrist does the waving")
        wrist = [p.wrist_r for p in poses]
        positive = [i for i in range(1, len(poses)-1)
                    if wrist[i] > 2 and wrist[i] > wrist[i-1] and wrist[i] >= wrist[i+1]]
        negative = [i for i in range(1, len(poses)-1)
                    if wrist[i] < -2 and wrist[i] < wrist[i-1] and wrist[i] <= wrist[i+1]]
        self.assertEqual(len(positive), 2)
        self.assertEqual(len(negative), 2)
        self.assertGreater(max(map(abs, wrist)), 7)
        self.assertLessEqual(max(map(abs, wrist)), 9)
        self.assertGreater(max(abs(p.cloth_r) for p in poses), .3)
        self.assertGreater(max(abs(p.cloth_r) for p in poses if 2.2 < p.time < 2.7), .1)
        self.assertLess(abs(poses[-1].wrist_r)+abs(poses[-1].cloth_r), .01)

    def test_foot_contacts_have_smooth_velocity_and_grounded_foot_does_not_slide(self):
        engine = self.engine()
        self.run_for(engine, 3, locomotion_speed=48)
        poses = [engine.update(1/120, locomotion_speed=48) for _ in range(120)]
        contacts = 0
        for side, phase_offset in (("left", 0), ("right", .5)):
            phases = [(p.walk_phase+phase_offset) % 1 for p in poses]
            xs = [getattr(p, side+"_foot_x") for p in poses]
            ys = [getattr(p, side+"_foot_y")+p.bob*p.walk_mix for p in poses]
            for i in range(2, len(poses)):
                takeoff = phases[i-1] < .5 <= phases[i]
                touchdown = phases[i] < phases[i-1]
                if takeoff or touchdown:
                    before_vx, after_vx = (xs[i-1]-xs[i-2])*120, (xs[i]-xs[i-1])*120
                    after_vy = (ys[i]-ys[i-1])*120
                    self.assertLess(abs(after_vx-before_vx), 5)
                    self.assertLess(abs(after_vy), 3)
                    contacts += 1
                if .10 < phases[i-1] < phases[i] < .40:
                    self.assertAlmostEqual(xs[i]-xs[i-1]+48/120, 0, places=6)
                    self.assertAlmostEqual(ys[i], 0, places=6)
            peak_angle = max(abs(getattr(p, side+"_foot_angle")) for p in poses)
            self.assertTrue(5.5 < peak_angle < 12.0)
        self.assertGreaterEqual(contacts, 4)

    def test_replacement_retains_velocity_and_avoids_target_acceleration_spike(self):
        engine = self.engine()
        engine.update(0, action="yawn", action_strength=2)
        history = [engine.update(1/120).gesture_r for _ in range(180)]
        engine.update(0, action="greet", action_strength=2)
        after = [engine.update(1/120).gesture_r for _ in range(30)]
        self.assertLess(abs(after[0]-history[-1]), .01)
        samples = history[-3:]+after
        velocities = [(b-a)*120 for a, b in zip(samples, samples[1:])]
        accelerations = [(b-a)*120 for a, b in zip(velocities, velocities[1:])]
        jerks = [(b-a)*120 for a, b in zip(accelerations, accelerations[1:])]
        self.assertLess(max(map(abs, accelerations)), 1000)
        self.assertLess(max(map(abs, jerks)), 30000)
        settled = self.run_for(engine, 5)
        self.assertLess(abs(settled.gesture_r)+abs(settled.wrist_r)+abs(settled.cloth_r), .01)

    def test_hair_motion_propagates_root_to_tip_and_responds_to_vertical_hop(self):
        engine = self.engine()
        poses = [engine.update(1/120, locomotion_speed=65) for _ in range(168)]
        peak_times = [min(poses, key=lambda p: p.hair_left[index]).time for index in range(4)]
        self.assertTrue(all(b-a > .15 for a, b in zip(peak_times, peak_times[1:])))
        self.assertGreater(max(abs(p.hair_left[-1]) for p in poses), .5)
        settled = self.run_for(engine, 12)
        self.assertLess(max(abs(v) for v in settled.hair_left+settled.hair_right), .35)
        hopping, control = self.engine(), self.engine()
        hopping.update(0, action="hop", action_strength=2)
        response = []
        for _ in range(3*120):
            pose, normal = hopping.update(1/120), control.update(1/120)
            response.append((pose.hair_left[0]-normal.hair_left[0],
                             pose.hair_right[0]-normal.hair_right[0],
                             pose.hair_left[-1]-normal.hair_left[-1]))
        peak = max(response, key=lambda row: abs(row[0]))
        self.assertGreater(abs(peak[0]), .3)
        self.assertLess(peak[0]*peak[1], 0, "Vertical acceleration splays the two tails oppositely")
        self.assertGreater(max(abs(row[2]) for row in response), .03)

    def test_coordinated_gait_sleeves_and_carry_inertia(self):
        engine = self.engine()
        self.run_for(engine, 2.5, locomotion_speed=32)
        poses = [engine.update(1/120, locomotion_speed=32) for _ in range(120)]
        # 左右振袖在步行时同向随惯性飘摆，绝不对称反向鼓胀
        co_sway = [p.sleeve_left*p.sleeve_right for p in poses
                   if abs(p.sleeve_left) > .8 and abs(p.sleeve_right) > .8]
        self.assertTrue(co_sway and all(v > 0 for v in co_sway))
        # 正面小碎步下双脚中心始终保持合理横向间距，绝不左右交叉重叠
        scale = 512 / 300
        min_gap = min((283.5 + p.right_foot_x*scale) - (229.5 + p.left_foot_x*scale) for p in poses)
        self.assertGreater(min_gap, 35.0)
        # 鼠标拎起水平拖动时，身体与双马尾产生顺应风阻的滞后摆动
        carried = self.engine()
        pose_carry = self.run_for(carried, .6, dragging=True, carry_speed=120)
        self.assertLess(pose_carry.body_angle, -1.2)
        self.assertLess(pose_carry.hair_left[0] + pose_carry.hair_right[0], -2.0)


if __name__ == "__main__":
    unittest.main()

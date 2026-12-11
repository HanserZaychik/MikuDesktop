"""Touch timing, carry priority and release continuity without Qt or sleeps."""
from dataclasses import fields
import math
import random
import unittest

from behavior import TouchMood
from motion import MotionEngine


class TouchMotionTests(unittest.TestCase):
    def engine(self):
        return MotionEngine(random.Random(17))

    def advance(self, engine, seconds, fps=120, **inputs):
        return [engine.update(1/fps, **inputs) for _ in range(round(seconds*fps))]

    def test_pickup_nuzzles_until_the_actual_drag_mood_turns_sulky(self):
        for speed in (0, 240):
            with self.subTest(carry_speed=speed):
                engine, mood = self.engine(), TouchMood()
                mood.begin_drag(0)
                poses = [engine.update(1/120, dragging=True, carry_speed=speed,
                                       irritation=mood.level(i/120)) for i in range(1, 721)]
                self.assertTrue(0 < poses[0].cuddle < .1)
                self.assertGreater(poses[29].cuddle, .9)
                self.assertTrue(all(p.cuddle > .98 and p.touch_smile > .98 for p in poses[48:390]))
                self.assertTrue(all(p.cuddle_eyes for p in poses[:426]))
                self.assertTrue(all(not p.cuddle_eyes for p in poses[432:]))
                self.assertTrue(all(p.mouth_open == p.surprise == 0 for p in poses))
                self.assertLess(max(abs(b.cuddle-a.cuddle) for a, b in zip(poses, poses[1:])), .08)
                self.assertTrue(.35 < poses[425].cuddle < .8)
                self.assertTrue(all(b.cuddle <= a.cuddle for a, b in zip(poses[390:], poses[391:])))
                self.assertLess(poses[-1].cuddle, .001)
                self.assertGreater(poses[-1].irritation, .65)

    def test_pickup_eyes_switch_on_the_display_frame_even_without_a_physics_step(self):
        engine = self.engine()
        self.assertTrue(engine.update(0, dragging=True).cuddle_eyes)
        self.assertFalse(engine.update(0).cuddle_eyes)
        self.assertFalse(engine.update(0, dragging=True, irritation=.2).cuddle_eyes)
        self.assertFalse(engine.update(0, dragging=True).cuddle_eyes)
        self.assertFalse(engine.update(0).cuddle_eyes)
        self.assertTrue(engine.update(1/240, dragging=True).cuddle_eyes)
        self.assertFalse(engine.update(0, dragging=True, irritation=.3).cuddle_eyes)
        self.assertFalse(engine.update(0, dragging=True, irritation=.29).cuddle_eyes)

    def test_short_release_relaxes_the_squeeze_and_a_quick_regrab_picks_up_the_blend(self):
        engine = self.engine()
        held = self.advance(engine, .55, dragging=True)[-1]
        released = self.advance(engine, .1)
        self.assertTrue(.25 < released[-1].cuddle < .65)
        regrab = self.advance(engine, .6, dragging=True)
        self.assertLess(abs(regrab[0].cuddle-released[-1].cuddle), .08)
        self.assertGreater(regrab[-1].cuddle, .99)
        landed = self.advance(engine, .8)
        self.assertLess(abs(landed[0].cuddle-regrab[-1].cuddle), .08)
        self.assertEqual(landed[-1].cuddle, 0)
        self.assertLess(landed[-1].touch_smile, .001)
        self.assertTrue(all(p.irritation == p.huff == 0 for p in [held]+released+regrab+landed))

    def test_angry_pat_or_regrabbing_an_annoyed_pet_cannot_flash_a_smile(self):
        engine, mood = self.engine(), TouchMood()
        for t in (-1.2, -.6, 0):
            mood.pat(t)
        mood.begin_drag(0)
        held = [engine.update(1/120, dragging=True, irritation=mood.level(i/120)) for i in range(1, 49)]
        self.assertTrue(all(p.cuddle == p.touch_smile == 0 for p in held))
        self.assertTrue(all(not p.cuddle_eyes for p in held))
        self.assertGreater(held[-1].irritation, .7)

        engine, mood = self.engine(), TouchMood()
        mood.begin_drag(0)
        for i in range(1, 901):
            engine.update(1/120, dragging=True, irritation=mood.level(i/120))
        mood.end_drag(7.5)
        self.advance(engine, .25, irritation=mood.level(7.75))
        mood.begin_drag(7.75)
        regrab = [engine.update(1/120, dragging=True, irritation=mood.level(7.75+i/120))
                  for i in range(1, 121)]
        self.assertLess(max(p.cuddle+p.touch_smile for p in regrab), .001)
        self.assertTrue(all(not p.cuddle_eyes for p in regrab))
        self.assertGreater(min(p.irritation for p in regrab), .8)

    def test_third_pat_faces_the_hand_braces_then_turns_and_glares_back(self):
        engine = self.engine()
        self.advance(engine, .8, action="headpat", action_strength=2)
        before = engine.pose
        mood = TouchMood()
        for tap in (-1.4, -.7, 0):
            mood.pat(tap)
        pouting = [engine.update(1/120, irritation=mood.level(frame/120)) for frame in range(1, 841)]
        self.assertLess(abs(pouting[0].head_angle-before.head_angle), .4)
        glare, averted, sidelong = (pouting[frame-1] for frame in (48, 132, 222))
        self.assertLess(abs(glare.turn), .08)
        self.assertTrue(-.31 < glare.gaze_y < -.21, "The first glance should lift gently")
        self.assertLess(glare.blink, .15, "Pleasure from the previous pat must release the eyelids")
        self.assertGreater(glare.gesture_l, 9)
        self.assertLess(glare.gesture_r, -8)
        self.assertLess(glare.wrist_l, averted.wrist_l-2)
        self.assertGreater(glare.head_y-averted.head_y, 4)
        self.assertGreater(averted.turn, .40)
        self.assertGreater(averted.head_angle, 4)
        self.assertGreater(averted.gaze_x, .5)
        self.assertGreater(sidelong.turn, .28)
        self.assertTrue(-.34 < sidelong.gaze_x < -.16, "Peek back without swinging to a hard stare")
        self.assertGreater(sidelong.irritation, .55)
        self.assertTrue(all(p.walk_mix == 0 and p.left_foot_y == p.right_foot_y == 0 for p in pouting))
        self.assertLess(pouting[-1].irritation, .01)
        self.assertLess(abs(pouting[-1].head_angle), 1)

    def test_held_pet_kicks_once_then_tucks_her_feet_and_lands_still_pouting(self):
        engine = self.engine()
        mood = TouchMood()
        mood.begin_drag(0)
        held = [engine.update(1/120, dragging=True, irritation=mood.level(frame/120)) for frame in range(1, 961)]
        wind_up, kick = (held[round(t*120)-1] for t in (4.12, 4.45))
        self.assertGreater(kick.left_foot_y-wind_up.left_foot_y, 4)
        self.assertLess(kick.left_foot_x-wind_up.left_foot_x, -4)
        self.assertTrue(11 < kick.left_foot_angle-wind_up.left_foot_angle < 15)
        self.assertLess(abs(kick.right_foot_y-wind_up.right_foot_y), 1)
        for pose in held[840:]:
            self.assertLess(pose.left_foot_y, 1)
            self.assertLess(pose.right_foot_y, 2)
            self.assertGreater(pose.left_foot_x-pose.right_foot_x, 2.4)
            self.assertLess(pose.left_foot_angle, 0)
            self.assertGreater(pose.right_foot_angle, 0)
            self.assertGreater(pose.gesture_l, 9)
            self.assertLess(pose.gesture_r, -8)
        self.assertTrue(all(p.walk_mix == p.walk_phase == 0 for p in held))
        mood.end_drag(8)
        after = [engine.update(1/120, irritation=mood.level(8+frame/120)) for frame in range(1, 121)]
        self.assertLess(abs(after[0].left_foot_y-held[-1].left_foot_y), .4)
        self.assertGreater(after[-1].irritation, .75)
        self.assertTrue(after[-1].left_foot_y == after[-1].right_foot_y == 0)

    def test_huff_is_one_short_directed_exhale_and_a_brief_pickup_never_emits_it(self):
        def check_single(trace):
            visible = [i for i, p in enumerate(trace) if p.huff]
            self.assertTrue(visible)
            self.assertEqual(visible, list(range(visible[0], visible[-1]+1)))
            self.assertAlmostEqual(len(visible)/120, .74, delta=.02)
            self.assertGreater(abs(trace[visible[-1]].huff), .96)
            return visible[0]/120

        engine = self.engine()
        first = self.advance(engine, 8, irritation=.84, gaze=(.8, 0))
        self.assertLess(check_single(first), .4)
        self.assertTrue(all(p.huff <= 0 for p in first))
        self.advance(engine, 4)
        second = self.advance(engine, 2, irritation=.84, gaze=(-.8, 0))
        self.assertLess(check_single(second), .4)
        self.assertTrue(all(p.huff >= 0 for p in second))

        for seconds in (2.4, 10):
            engine, mood = self.engine(), TouchMood()
            mood.begin_drag(0)
            held = [engine.update(1/120, dragging=True, irritation=mood.level(i/120))
                    for i in range(1, round(seconds*120)+1)]
            mood.end_drag(seconds)
            released = [engine.update(1/120, irritation=mood.level(seconds+i/120))
                        for i in range(1, 481)]
            if seconds < 3:
                self.assertTrue(all(p.huff == 0 for p in held+released))
            else:
                self.assertTrue(4.0 < check_single(held+released) < 4.5)

    def assert_pose_close(self, a, b):
        for field in fields(a):
            left, right = getattr(a, field.name), getattr(b, field.name)
            values = zip(left, right) if isinstance(left, tuple) else ((left, right),)
            for x, y in values:
                self.assertAlmostEqual(x, y, places=9, msg=field.name)

    def test_headpat_short_pulse_relaxes_then_returns_without_retrigger(self):
        engine, control = self.engine(), self.engine()
        engine.update(0, action="headpat", action_strength=2)
        engine.update(1/240, action="none")
        control.update(1/240)
        traces = []
        previous = engine.pose
        for _ in range(6*120):
            pose, plain = engine.update(1/120), control.update(1/120)
            traces.append((pose, plain))
            self.assertLess(abs(pose.head_y-previous.head_y), .18)
            self.assertLess(abs(pose.blink-previous.blink), .20)
            previous = pose
        touched = [(p, c) for p, c in traces if .8 < p.time < 1.5]
        self.assertTrue(all(p.cuddle == 0 for p, _ in traces))
        self.assertTrue(8.5 < max(p.head_y-c.head_y for p, c in touched) < 10)
        self.assertTrue(6.5 < max(abs(p.head_angle-c.head_angle) for p, c in touched) < 9)
        self.assertTrue(8 < max(abs(p.gesture_l) for p, _ in touched) < 12)
        self.assertTrue(any(p.blink > .75 and p.touch_smile > .9 for p, _ in touched))
        returning = [(p, c) for p, c in traces if 2.2 < p.time < 2.65]
        self.assertGreater(max(p.head_angle-c.head_angle for p, c in returning), 3)
        self.assertLess(traces[-1][0].touch_smile, 1e-6)
        self.assertAlmostEqual(traces[-1][0].head_y, traces[-1][1].head_y, places=5)
        held = self.engine()
        ended = self.advance(held, 7, action="headpat")[-1]
        self.assertLess(ended.action_mix+ended.touch_smile, 1e-6)

    def test_touch_carry_reversal_and_landing_are_frame_rate_independent(self):
        trajectories = []
        for fps in (30, 60, 144):
            engine = self.engine()
            engine.update(0, action="headpat", action_strength=2)
            samples = [self.advance(engine, .5, fps)[-1] for _ in range(2)]
            for inputs in (
                dict(dragging=True, carry_speed=140, carry_speed_y=-80, locomotion_speed=48),
                dict(dragging=True, carry_speed=-140, carry_speed_y=60, expression="sleepy"),
                dict(dragging=True, carry_speed=0),
                dict(locomotion_speed=48), dict(locomotion_speed=48), dict(),
            ):
                samples.append(self.advance(engine, .5, fps, **inputs)[-1])
            trajectories.append(samples)
        for a, b, c in zip(*trajectories):
            self.assert_pose_close(a, b)
            self.assert_pose_close(a, c)

    def test_pickup_overrides_sleep_yawn_and_pending_actions_without_replay(self):
        engine, control = self.engine(), self.engine()
        engine.update(0, action="yawn", action_strength=2)
        before = self.advance(engine, 1.5, expression="sleepy")[-1]
        self.advance(control, 1.5, expression="sleepy")
        self.assertGreater(before.blink, .95)
        engine.update(0, action="greet", action_strength=2)
        carried = self.advance(engine, 2, dragging=True, locomotion_speed=60,
                               expression="sleepy", action="headpat")
        ordinary_carry = self.advance(control, 2, dragging=True, locomotion_speed=60,
                                      expression="sleepy", action="headpat")
        self.assertTrue(all(p.walk_phase == before.walk_phase for p in carried))
        self.assertLess(carried[59].blink, .08)
        self.assertLess(carried[59].mouth_open, .01)
        self.assertTrue(all(p.surprise == 0 for p in carried))
        self.assertGreater(carried[59].cuddle, .98)
        self.assertGreater(carried[-1].touch_smile, .98)
        # The visible carry arms remain; neither the interrupted yawn nor the
        # pending greet/headpat contributes to their pose.
        self.assertAlmostEqual(carried[-1].gesture_l, ordinary_carry[-1].gesture_l, places=5)
        self.assertAlmostEqual(carried[-1].gesture_r, ordinary_carry[-1].gesture_r, places=5)
        released = self.advance(engine, 4)
        normal_release = self.advance(control, 4)
        self.assertLess(max(abs(p.gesture_r-q.gesture_r) for p, q in zip(released, normal_release)), .001)
        self.assertLess(released[-1].action_mix+released[-1].touch_smile, .001)

    def test_carried_feet_stop_gait_then_hang_without_grounded_corrective_steps(self):
        engine = self.engine()
        before = self.advance(engine, 2.1, locomotion_speed=48)[-1]
        carried = self.advance(engine, 2, dragging=True, locomotion_speed=-48, carry_speed=100)
        previous = before
        for pose in carried:
            self.assertEqual(pose.walk_phase, before.walk_phase)
            for side in ("left", "right"):
                self.assertLess(abs(getattr(pose, side+"_foot_x")-getattr(previous, side+"_foot_x")), .65)
                self.assertLessEqual(getattr(pose, side+"_foot_y")+pose.bob*pose.walk_mix, 3.501)
            previous = pose
        for pose in carried[-60:]:
            for side in ("left", "right"):
                below_hem = getattr(pose, side+"_foot_y")+pose.bob*pose.walk_mix-pose.bob
                self.assertTrue(7.0 < below_hem < 10.0)
        self.assertLess(abs(carried[-1].left_foot_x-carried[-1].right_foot_x), .001)
        self.assertLess(max(p.left_foot_y for p in carried[-60:])-min(p.left_foot_y for p in carried[-60:]), .002)

    def test_release_lands_continuously_before_walking_and_settles_when_still(self):
        engine = self.engine()
        held = self.advance(engine, 2, dragging=True)[-1]
        released = self.advance(engine, 2, locomotion_speed=48)
        self.assertTrue(all(p.walk_phase == held.walk_phase for p in released[:48]))
        self.assertGreater(released[84].walk_mix, .7)
        previous = held
        for index, pose in enumerate(released):
            for side in ("left", "right"):
                height = getattr(pose, side+"_foot_y")+pose.bob*pose.walk_mix
                old = getattr(previous, side+"_foot_y")+previous.bob*previous.walk_mix
                if index >= 54:
                    self.assertLessEqual(height, 1e-9, "Feet must regain the floor before walking")
                else:
                    self.assertLessEqual(height, old+1e-9, "Dangling feet approach contact monotonically")
                # Landing is much slower than the normal 48 px/s swing phase
                # that resumes afterward (up to about .65 px per fixed step).
                self.assertLess(abs(height-old), .20 if index < 54 else .70)
            previous = pose
        still = self.engine()
        self.advance(still, 2, dragging=True)
        landing = self.advance(still, 3)
        self.assertLess(landing[-1].carry_mix+landing[-1].action_mix, 1e-6)
        self.assertLess(abs(landing[-1].left_foot_y)+abs(landing[-1].right_foot_y), 1e-6)

    def test_drag_direction_has_bounded_follow_and_natural_blinks_resume(self):
        engine = self.engine()
        right = self.advance(engine, .75, dragging=True, carry_speed=140)[-1]
        self.assertLess(right.body_angle, -2)
        self.assertLess(sum(right.hair_left[:2])+sum(right.hair_right[:2]), -5)
        reversed_poses = self.advance(engine, 1, dragging=True, carry_speed=-140)
        self.assertLess(abs(reversed_poses[0].body_angle-right.body_angle), .12)
        self.assertGreater(reversed_poses[-1].body_angle, 2)
        self.assertGreater(sum(reversed_poses[-1].hair_left[:2])+sum(reversed_poses[-1].hair_right[:2]), 5)
        calm = self.advance(engine, 8, dragging=True)
        self.assertTrue(any(p.blink > .9 for p in calm), "A long carry must still allow natural blinking")
        self.assertTrue(-6 < calm[-1].head_angle < -2.8)
        self.assertLess(max(abs(v) for v in calm[-1].hair_left+calm[-1].hair_right), 2)

    def test_extreme_carry_samples_remain_finite_and_bounded(self):
        for speed in (1e12, -1e12, math.inf, math.nan, None):
            engine = self.engine()
            for _ in range(12):
                pose = engine.update(10, dragging=True, carry_speed=speed, carry_speed_y=speed,
                                     action="headpat")
                for field in fields(pose):
                    value = getattr(pose, field.name)
                    for scalar in value if isinstance(value, tuple) else (value,):
                        self.assertTrue(math.isfinite(scalar), field.name)
                        self.assertLess(abs(scalar), 30, field.name)
                self.assertTrue(0 <= pose.carry_mix <= 1)
                self.assertTrue(0 <= pose.touch_smile <= 1)
                self.assertTrue(0 <= pose.surprise <= 1)
                self.assertTrue(0 <= pose.cuddle <= 1)

    def test_stationary_carry_has_visible_dangle_and_release_has_one_soft_rebound(self):
        engine, control = self.engine(), self.engine()
        held = self.advance(engine, 4, dragging=True)
        self.advance(control, 4)
        quiet = held[240:]
        self.assertGreater(max(p.body_angle for p in quiet)-min(p.body_angle for p in quiet), 1.2)
        for pose in quiet:
            self.assertTrue(7 < pose.left_foot_y-pose.bob < 10)
            self.assertTrue(7 < pose.right_foot_y-pose.bob < 10)
            self.assertTrue(7 < pose.left_foot_angle < 11)
            self.assertTrue(-11 < pose.right_foot_angle < -7)
            self.assertTrue(7 < pose.gesture_l < 9)
            self.assertTrue(-6 < pose.gesture_r < -4)
        released, plain = self.advance(engine, 3), self.advance(control, 3)
        deformation = [p.bob-q.bob for p, q in zip(released, plain)]
        self.assertTrue(1.2 < max(deformation) < 2.2, "The landing needs a readable compression")
        self.assertTrue(-1.0 < min(deformation[54:120]) < -.4, "One rebound follows compression")
        self.assertLess(max(abs(b.bob-a.bob) for a, b in zip([held[-1]]+released, released)), .25)
        self.assertLess(abs(deformation[-1]), 1e-5)
        self.assertLess(abs(released[-1].body_angle-plain[-1].body_angle), .001)

    def test_vertical_pickup_and_abrupt_stop_change_dangle_without_snapping(self):
        engine = self.engine()
        self.advance(engine, 2, dragging=True)
        traces = []
        previous = engine.pose
        for velocity in (-160, 0, 160, 0):
            samples = self.advance(engine, .75, dragging=True, carry_speed_y=velocity)
            for pose in samples:
                self.assertAlmostEqual(pose.left_foot_y, pose.right_foot_y, places=9)
                self.assertTrue(1.4 < pose.left_foot_y < 6.1)
                self.assertLess(abs(pose.left_foot_y-previous.left_foot_y)*120, 12)
                self.assertLess(abs(pose.head_y-previous.head_y), .15)
                previous = pose
            traces.append(samples)
        self.assertGreater(max(p.left_foot_y for p in traces[0]), 5.0)
        self.assertLess(min(p.left_foot_y for p in traces[2]), 2.0)
        settled = self.advance(engine, 3, dragging=True)[-1]
        self.assertAlmostEqual(settled.left_foot_y, 3.5, places=5)


if __name__ == "__main__":
    unittest.main()

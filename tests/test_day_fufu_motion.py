import random
import unittest

from companion import ACTION_LABELS, ActionDirector
from motion import MotionEngine


def toy(pose):
    return pose.fufu_show, pose.fufu_lift, pose.fufu_nuzzle, pose.fufu_grip


def advance(engine, seconds, fps=60):
    for _ in range(round(seconds*fps)):
        engine.update(1/fps)
    return engine.pose


class DaytimeFufuMotionTests(unittest.TestCase):
    def start(self):
        engine = MotionEngine(random.Random(17))
        engine.update(0, action="hug_fufu")
        return engine

    def test_reach_lift_nuzzle_lower_and_put_away_in_order(self):
        engine = self.start()
        reach = advance(engine, 1)
        self.assertGreater(reach.fufu_show, 0)
        self.assertLess(reach.fufu_lift, .10)
        self.assertGreater(reach.gaze_y, .25)
        held = advance(engine, 1.75)
        self.assertEqual(toy(held), (1., 1., 0., 1.))
        snuggle = advance(engine, 1.65)
        self.assertEqual(toy(snuggle), (1., 1., 1., 1.))
        self.assertGreater(snuggle.head_angle, 4)
        self.assertGreater(snuggle.blink, .98)
        self.assertGreater(snuggle.touch_smile, .6)
        lowering = advance(engine, 3.1)
        self.assertEqual(lowering.fufu_nuzzle, 0.)
        self.assertLess(lowering.fufu_lift, .6)
        self.assertGreater(lowering.fufu_show, .95)
        self.assertEqual(toy(advance(engine, 1.65)), (0.,)*4)
        self.assertFalse(engine.fufu_active)
        self.assertIn("hug_fufu", ACTION_LABELS)
        self.assertFalse(any("hug_fufu" in pool for pool in ActionDirector.POOLS.values()))

    def test_soft_interruption_allows_another_action_and_finishes_in_640ms(self):
        engine = self.start()
        nested = advance(engine, 4.5)
        self.assertTrue(engine.cancel_fufu())
        self.assertEqual(toy(engine.pose), toy(nested))
        engine.update(0, action="nod")
        leaving = advance(engine, .3)
        self.assertGreater(leaving.fufu_show, 0)
        self.assertEqual(leaving.fufu_press, 0.)
        self.assertLess(leaving.fufu_nuzzle, .6)
        self.assertGreater(leaving.action_mix, .3)
        self.assertFalse(engine.cancel_fufu())  # The new action keeps its own lock.
        self.assertEqual(toy(advance(engine, .35)), (0.,)*4)
        self.assertFalse(engine.fufu_active)

    def test_cradling_wrists_and_approaching_cheek_travel_in_one_movement(self):
        engine = self.start()
        pose = advance(engine, 1.8)
        # These three channels drive the painted poses once the toy is out.
        # Check the entire moving handoff, including the former stop near 3 s.
        progress = pose.fufu_lift + pose.fufu_settle + pose.fufu_nuzzle
        for _ in range(21):
            pose = advance(engine, .1)
            following = pose.fufu_lift + pose.fufu_settle + pose.fufu_nuzzle
            self.assertGreater(following-progress, .05, pose.time)
            self.assertLess(following-progress, .18, pose.time)
            progress = following

    def test_neck_follows_the_wrists_before_the_eyes_close_at_contact(self):
        engine = self.start()
        held = advance(engine, 2.65)
        leaning = advance(engine, .55)
        self.assertLess(held.fufu_settle, leaning.fufu_settle)
        self.assertGreater(leaning.head_angle-held.head_angle, 1.)
        self.assertLess(leaning.blink, .15)
        touching = advance(engine, .9)
        self.assertGreater(touching.fufu_nuzzle, .95)
        self.assertGreater(touching.head_angle-leaning.head_angle, 2.5)
        self.assertGreater(touching.blink, .98)

    def test_right_hand_reaches_before_the_toy_emerges_and_left_palm_takes_its_weight(self):
        engine = self.start()
        approaching = advance(engine, .43)
        self.assertGreater(approaching.fufu_grip, .12)
        self.assertGreater(approaching.fufu_support, 0.)
        self.assertLess(approaching.fufu_support, approaching.fufu_grip)
        self.assertEqual(approaching.fufu_show, 0.)
        emerging = advance(engine, .62)
        self.assertGreater(emerging.fufu_show, .35)
        self.assertGreater(emerging.fufu_grip, .98)
        self.assertGreater(emerging.fufu_support, .85)
        settled = advance(engine, .76)
        self.assertEqual(settled.fufu_support, 1.)
        self.assertEqual(settled.fufu_show, 1.)
        hidden_again = advance(engine, 6.42)
        self.assertEqual(hidden_again.fufu_show, 0.)
        self.assertEqual(hidden_again.fufu_lift, 0.)
        self.assertGreater(hidden_again.fufu_grip, .8)

    def test_interrupted_empty_hands_return_without_waiting_to_unload_a_toy(self):
        engine = self.start()
        reaching = advance(engine, .42)
        self.assertEqual(reaching.fufu_show, 0.)
        self.assertTrue(engine.cancel_fufu())
        self.assertEqual(engine.pose.fufu_grip, reaching.fufu_grip)
        self.assertLess(advance(engine, .15).fufu_grip, reaching.fufu_grip * .6)
        self.assertEqual(toy(advance(engine, .23)), (0.,)*4)

    def test_ears_lag_independently_as_the_filling_compresses_and_recovers(self):
        engine = self.start()
        lifting = advance(engine, 1.53)
        self.assertLess(lifting.fufu_ear_l, -.5)
        self.assertGreater(lifting.fufu_ear_r, .5)
        first_contact = advance(engine, 3.16)
        self.assertGreater(first_contact.fufu_press, .98)
        after_contact = advance(engine, .11)
        self.assertLess(after_contact.fufu_press, first_contact.fufu_press)
        self.assertLess(after_contact.fufu_ear_l, first_contact.fufu_ear_l)
        rebound = advance(engine, .23)
        self.assertLess(rebound.fufu_press, .5)
        settled = advance(engine, .3)
        self.assertGreater(settled.fufu_press, rebound.fufu_press)
        self.assertGreater(settled.fufu_ear_l, after_contact.fufu_ear_l)
        self.assertGreater(settled.fufu_ear_r, 0)

    def test_manual_replay_sets_down_the_visible_toy_before_reaching_again(self):
        engine = self.start()
        advance(engine, 4.5)
        first_replay_frame = engine.update(1/60, action="hug_fufu")
        self.assertGreater(first_replay_frame.fufu_show, .99)
        self.assertGreater(first_replay_frame.fufu_nuzzle, .99)
        self.assertGreater(first_replay_frame.fufu_press, .7)
        fresh = advance(engine, .8)
        self.assertEqual(fresh.fufu_show, 0.)
        self.assertEqual(fresh.fufu_press, 0.)
        self.assertTrue(engine.fufu_active)
        self.assertEqual(toy(advance(engine, 2.7)), (1., 1., 0., 1.))

    def test_even_a_subframe_drag_immediately_removes_the_toy(self):
        engine = self.start()
        advance(engine, 3.6)
        self.assertEqual(toy(engine.update(.001, dragging=True)), (0.,)*4)
        self.assertFalse(engine.fufu_active)
        self.assertEqual(toy(advance(engine, 1.25)), (0.,)*4)
        pending = self.start()
        self.assertTrue(pending.cancel_fufu(immediate=True))
        self.assertEqual(toy(advance(pending, 3.5)), (0.,)*4)

    def test_manual_and_automatic_holds_stay_aligned_at_different_frame_rates(self):
        snapshots = []
        for fps, strength in ((30, 1.), (60, 2.), (144, 1.)):
            engine = MotionEngine(random.Random(17))
            engine.update(0, action="hug_fufu", action_strength=strength)
            snapshots.append(advance(engine, 4.5, fps))
        for pose in snapshots[1:]:
            for value in ("fufu_show", "fufu_lift", "fufu_nuzzle", "fufu_grip",
                          "fufu_press", "fufu_ear_l", "fufu_ear_r", "fufu_support",
                          "head_angle", "head_x", "head_y", "blink"):
                self.assertAlmostEqual(getattr(snapshots[0], value), getattr(pose, value), places=7)

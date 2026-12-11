"""Regression tests for native face identity, sung mouth, and the score-driven poses."""
from dataclasses import replace
import os
from pathlib import Path
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from motion import Pose
from sing_audio import BEAT_SECONDS, LOOP_SECONDS
from song_performance import SongPerformance, performance_pose


class SongPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.song = SongPerformance(Path(__file__).resolve().parents[1] / "assets")

    def test_paint_preserves_the_callers_transform_for_daily_and_singing_poses(self):
        for pose in (Pose(),Pose(mouth_open=.45),performance_pose(2.5*BEAT_SECONDS)):
            canvas = QImage(270,284,QImage.Format_ARGB32_Premultiplied)
            painter = QPainter(canvas)
            painter.save()
            painter.translate(14,7)
            painter.scale(.49,.49)
            before = painter.worldTransform()
            self.song.puppet.paint(painter,pose)
            after = painter.worldTransform()
            painter.restore()
            painter.end()
            with self.subTest(pose=pose):
                self.assertEqual(before,after)

    def test_daily_head_matches_song_at_rest_on_a_vowel_and_with_closed_eyes(self):
        # 2x matches the performance's sampling density. Test ink across both
        # eyes and the entire mouth; hair behind translucent face pixels can
        # round the premultiplied channels one level differently.
        face = (QRect(202*2,147*2,102*2,59*2),QRect(229*2,185*2,43*2,29*2))
        for beat in (0,2.55,7.79,18.5,30.3):
            t = beat*BEAT_SECONDS
            expected = self.song.puppet.render(512,performance_pose(t),2)
            actual = self.song.render(512,t,2)
            with self.subTest(beat=beat):
                for region in face:
                    crops = (expected.copy(region), actual.copy(region))
                    left, right = (bytes(crop.constBits()) for crop in crops)
                    self.assertLessEqual(max(abs(x-y) for x,y in zip(left,right)),1)

    def test_narrow_vowels_preserve_chin_and_blush_pixels(self):
        # All changed pixels must stay inside the actual lip area, including on
        # the narrow 'u'. Moving the old whole talk rectangle left two dark
        # copies of the jaw immediately beneath the small rounded mouth.
        native = self.song.puppet.render(512,Pose(),2)
        mouth = QRect(242*2,194*2,33*2,21*2)
        cheeks_and_chin = QRect(229*2,186*2,54*2,40*2)
        for beat in (.8,1.55,2.55,3.70):
            pose = performance_pose(beat*BEAT_SECONDS)
            lips = self.song.puppet.render(512,Pose(mouth_open=pose.mouth_open,
                                                sung_vowel_width=pose.sung_vowel_width),2)
            changed = [(x,y) for y in range(cheeks_and_chin.top(),cheeks_and_chin.bottom()+1)
                       for x in range(cheeks_and_chin.left(),cheeks_and_chin.right()+1)
                       if native.pixel(x,y) != lips.pixel(x,y)]
            with self.subTest(beat=beat):
                self.assertTrue(changed)
                self.assertTrue(all(mouth.contains(x,y) for x,y in changed))
                if beat == .8:
                    for y in range(210*2,218*2):
                        for x in range(242*2,275*2):
                            self.assertGreater(lips.pixelColor(x,y).red(),160)

    def test_strong_hand_accent_and_intimate_cadence_with_stationary_shoes_and_stand(self):
        peak, close = (performance_pose(t*BEAT_SECONDS) for t in (18.5,30.3))
        self.assertGreater(peak.gesture_r,20)
        self.assertLess(close.gesture_r,-5)
        self.assertGreater(peak.body_angle-close.body_angle,2.5)
        self.assertGreater(close.head_y-peak.head_y,1.5)
        a,b = (self.song.render(512,t*BEAT_SECONDS) for t in (18.5,30.3))
        for patch in (QRect(226,485,9,7),QRect(278,485,9,7),QRect(91,490,7,3)):
            self.assertEqual(a.copy(patch),b.copy(patch))
        self.assertNotEqual(a.copy(QRect(350,235,50,42)),b.copy(QRect(350,235,50,42)))

    def test_audio_drives_articulation_and_sway_even_during_a_score_rest(self):
        # The opening of the local loop is a score rest, while QQ can
        # already be halfway through another song at this same instant.
        quiet = performance_pose(0, sound_level=0.)
        mid = performance_pose(0, sound_level=.35)
        loud = performance_pose(0, sound_level=.90)
        self.assertEqual(quiet.mouth_open, 0.)
        self.assertLess(mid.mouth_open, loud.mouth_open)
        self.assertGreater(loud.mouth_open, .70)
        self.assertGreater(abs(loud.body_angle), 3 * abs(quiet.body_angle))
        self.assertNotEqual(self.song.render(200, 0, sound_level=0.),
                            self.song.render(200, 0, sound_level=.90))
        self.assertEqual(performance_pose(0, None), performance_pose(0))

    def test_both_lids_attain_complete_closure_and_all_channels_loop(self):
        pose = performance_pose(7.59*BEAT_SECONDS+.10)
        self.assertEqual(pose.blink,1.)
        self.assertEqual(performance_pose(0),performance_pose(LOOP_SECONDS))
        self.assertEqual(self.song.render(240,0,1.25),self.song.render(240,LOOP_SECONDS,1.25))
        before = replace(performance_pose(LOOP_SECONDS-.0001),time=0.)
        after = performance_pose(.0001)
        for key in ("body_angle","head_y","head_angle","gesture_l","gesture_r","wrist_r","cloth_l"):
            self.assertAlmostEqual(getattr(before,key),getattr(after,key),delta=.004)

    def test_sway_zero_crossing_has_no_step_discontinuity_and_dynamic_smoother_kills_jitter(self):
        """回归：sway 过零无跳变，且实时高抖动音量/鼓点下口型保快响应、头部/躯干/手臂帧间抖动大幅抑制。"""
        from activity_art import DynamicSongPerformance

        # 1) sway 过零处（t ≈ 4 * BEAT_SECONDS）在 beat_pulse=1.0 下 body_angle 必须连续无符号硬跳
        zero_t = 4.0 * BEAT_SECONDS
        p_before = performance_pose(zero_t - 0.002, sound_level=0.7, beat_pulse=1.0)
        p_after = performance_pose(zero_t + 0.002, sound_level=0.7, beat_pulse=1.0)
        self.assertLess(abs(p_after.body_angle - p_before.body_angle), 0.06)

        # 2) 模拟 60fps 真实高频波动音量（音节/军鼓 10Hz 跳动 0.15 <-> 0.95）+ 0ms 鼓点阶跃脉冲
        dyn = DynamicSongPerformance(Path(__file__).resolve().parents[1] / "assets", puppet=self.song.puppet)
        raw_poses = []
        smooth_poses = []
        for idx in range(180):
            t = 18.0 * BEAT_SECONDS + idx / 60.0
            lvl = 0.92 if (idx // 3) % 2 == 0 else 0.18
            bp = 1.0 if idx % 18 == 0 else (0.35 if idx % 18 == 1 else 0.0)
            raw_poses.append(performance_pose(t, sound_level=lvl, beat_pulse=bp))
            sm_pose, _, _, _ = dyn.sample_smoothed_pose(t, sound_level=lvl, beat_pulse=bp)
            smooth_poses.append(sm_pose)

        def max_step(seq, attr):
            return max(abs(getattr(seq[i], attr) - getattr(seq[i - 1], attr)) for i in range(15, len(seq)))

        # 口型必须继续紧跟高频音频包络（不因身体防抖变迟钝）
        smooth_mouth_span = max(p.mouth_open for p in smooth_poses[15:]) - min(p.mouth_open for p in smooth_poses[15:])
        self.assertGreater(smooth_mouth_span, 0.55)

        # 头部/躯干/右手臂帧间最大抖动角速度必须较原始未滤波降低 > 70%
        for attr in ("gesture_r", "head_angle", "head_y", "body_angle"):
            raw_j = max_step(raw_poses, attr)
            sm_j = max_step(smooth_poses, attr)
            self.assertLess(
                sm_j,
                raw_j * 0.30,
                f"{attr} 帧间最大跳变未充分收敛: raw={raw_j:.4f}, smooth={sm_j:.4f}",
            )

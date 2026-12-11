"""v4.0 Phase 1 (P1-C) 综合单元测试：
1. 汉服 2D 骨骼多列发丝网格 (3x22)、边缘 C1 tanh 软收束、3 级平滑 Mipmap 与双马尾阻尼/软限幅物理；
2. 睡衣 24fps clip 提前打断 0.35x 退场相位推进、大构图差非对称 S 曲线、55ms 冷启预热、动态脸心保护框与唱歌骨骼回退轻量 Pose；
3. 5 处光影/准元音口型/6 通道微表情断联补齐（screen_edge / hand_fan / focus_performance / song_performance / activity_art / pet_skin_pipeline）；
4. render_effects 背光侧 4%–6% 冷暖互补微层次（0px 透明渗漏 + 脸心零污染）；
5. tools/optimize_release_assets.py 离线 Alpha Edge Decontamination（PIL + QImage 双验证）。
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from activity_art import ActivityRenderer, DynamicSongPerformance
from focus_performance import FIRST_TURN, FocusPerformance, _focus_face_guard_rect, _reading
from hand_fan import FanMotion, render_fanning
from motion import AI_EMOTION_PROFILES, MotionEngine, Pose, _Spring
import optimize_release_assets as opt_assets
from pajama_skin import (
    PajamaSkinRenderer,
    _CLIP_EXIT_PHASE_SPEED,
    _CLIP_PREWARM_WINDOW,
    _LARGE_LAYOUT_DIFF_ACTIONS,
)
from pet_skin_pipeline import PetSkinPipeline
from render_effects import apply_directional_rim_light, daylight_profile_for_time
from rig import PuppetRenderer
import screen_edge
from sing_audio import BEAT_SECONDS
from song_performance import SongPerformance, performance_pose


def _rgba_buf(image: QImage) -> tuple[bytes, int, int, int]:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _diff_bytes(a: bytes, b: bytes) -> int:
    return sum(x != y for x, y in zip(a, b))


def _count_transparent_leaks(orig: QImage, lit: QImage) -> int:
    b0, w, h, bpl0 = _rgba_buf(orig)
    b1, w1, h1, bpl1 = _rgba_buf(lit)
    assert (w, h) == (w1, h1)
    leaks = 0
    for y in range(h):
        a0 = b0[y * bpl0 + 3 : y * bpl0 + w * 4 : 4]
        a1 = b1[y * bpl1 + 3 : y * bpl1 + w * 4 : 4]
        if a0 != a1:
            for v0, v1 in zip(a0, a1):
                if v0 == 0 and v1 > 0:
                    leaks += 1
    return leaks


def _max_rgb_diff_in_rect(base: QImage, lit: QImage, rect: QRect, *, min_alpha: int = 200) -> tuple[int, int]:
    b0, w, h, bpl0 = _rgba_buf(base)
    b1, _, _, bpl1 = _rgba_buf(lit)
    x0, y0 = max(0, rect.left()), max(0, rect.top())
    x1, y1 = min(w, rect.right() + 1), min(h, rect.bottom() + 1)
    max_d = 0
    cnt = 0
    for y in range(y0, y1):
        r0 = y * bpl0
        r1 = y * bpl1
        for x in range(x0, x1):
            o0 = r0 + x * 4
            o1 = r1 + x * 4
            if b0[o0 + 3] >= min_alpha:
                cnt += 1
                d = max(
                    abs(b1[o1] - b0[o0]),
                    abs(b1[o1 + 1] - b0[o0 + 1]),
                    abs(b1[o1 + 2] - b0[o0 + 2]),
                )
                if d > max_d:
                    max_d = d
    return max_d, cnt


def _edge_opaque_count(img: QImage) -> tuple[int, int]:
    buf, w, h, bpl = _rgba_buf(img)
    left = sum(1 for y in range(h) if buf[y * bpl + 3] > 16)
    right = sum(1 for y in range(h) if buf[y * bpl + (w - 1) * 4 + 3] > 16)
    return left, right


class HanfuPhysicsAndRigTests(unittest.TestCase):
    """验证双马尾 4 节阻尼阶梯、_Spring 软限幅、多列发丝网格 (3x22)、C1 tanh 软收束与平滑 Mipmap。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.rig = PuppetRenderer(cls.assets)

    def test_twintail_damping_ladder_and_soft_limit_rebound_without_breach(self):
        eng = MotionEngine(random.Random(42))
        self.assertEqual(
            [(s.frequency, s.damping) for s in eng._hair_l],
            [(7.8, 0.82), (6.8, 0.72), (5.8, 0.62), (5.0, 0.54)],
        )
        # 阻尼从根到梢严格递减，呈现轻盈二次余震
        l_damps = [s.damping for s in eng._hair_l]
        r_damps = [s.damping for s in eng._hair_r]
        self.assertTrue(all(a > b for a, b in zip(l_damps, l_damps[1:])))
        self.assertTrue(all(a > b for a, b in zip(r_damps, r_damps[1:])))

        # 1) _Spring.limit：85% 软区内施加渐进软阻尼；撞击硬上限时绝不越界且有温和反向柔缓冲（不再 v == 0 刹死）
        soft_sp = _Spring(value=16.5, frequency=6.0, damping=0.6)
        soft_sp.v = 20.0
        soft_sp.limit(18.0)
        self.assertLess(soft_sp.v, 20.0, "85% 软限幅区内向外速度应被渐进软阻尼削减")
        self.assertGreater(soft_sp.v, 0.0)
        self.assertEqual(soft_sp.x, 16.5)

        hard_sp = _Spring(value=19.5, frequency=6.0, damping=0.6)
        hard_sp.v = 30.0
        hard_sp.limit(18.0)
        self.assertEqual(hard_sp.x, 18.0, "必须严格守住硬上限绝不越界")
        self.assertLess(hard_sp.v, 0.0, "越界时应施加温和反向柔缓冲而非粗暴 v=0 刹死")
        self.assertGreater(hard_sp.v, -30.0)

        # 2) 真实猛烈拖拽急停：末节双马尾产生自然二次余震（过零微回摆），全程永不越界 ±18° 并平滑收敛
        for _ in range(36):
            p = eng.update(1.0 / 60.0, dragging=True, carry_speed=260.0)
            for v in p.hair_left + p.hair_right:
                self.assertLessEqual(abs(v), 18.0 + 1e-9)
        stop_traces = [eng.update(1.0 / 60.0, dragging=True, carry_speed=0.0) for _ in range(180)]
        tips = [p.hair_left[-1] for p in stop_traces]
        self.assertTrue(all(abs(v) <= 18.0 + 1e-9 for v in tips))
        # 末节出现轻微反向过冲余震（存在异号值）
        self.assertTrue(min(tips) < -0.15 and max(tips) > 0.15, f"急停后发梢应呈现自然微回弹余震: min={min(tips):.2f}, max={max(tips):.2f}")
        settled = [eng.update(1.0 / 60.0, dragging=False, carry_speed=0.0) for _ in range(300)][-1]
        self.assertLess(max(abs(v) for v in settled.hair_left + settled.hair_right), 0.35)

    def test_rig_hair_uses_3x22_mesh_smooth_tanh_edge_and_3tier_mipmap(self):
        # 1) 验证 _hair 调用 _warp 使用 columns=3, rows=22
        hair_meshes = []
        orig_warp = self.rig._warp

        def spy_warp(painter, image, mapping, columns=1, rows=18):
            if image is self.rig.parts["left_hair"] or image is self.rig.parts["right_hair"]:
                hair_meshes.append((columns, rows))
            return orig_warp(painter, image, mapping, columns, rows)

        extreme_pose = Pose(
            carry_mix=1.0,
            body_angle=-12.0,
            head_angle=-8.0,
            hair_left=(-18.0, -18.0, -18.0, -18.0),
            hair_right=(18.0, 18.0, 18.0, 18.0),
        )
        with patch.object(self.rig, "_warp", side_effect=spy_warp):
            img = self.rig.render(270, extreme_pose, dpr=1.0)
        self.assertEqual(hair_meshes, [(3, 22), (3, 22)])
        self.assertFalse(img.isNull())
        self.assertGreater(max(_rgba_buf(img)[0][3::4]), 200)
        left_clip, right_clip = _edge_opaque_count(img)
        self.assertEqual((left_clip, right_clip), (0, 0), f"极端甩尾应经 tanh 软收束零侧边硬裁: {(left_clip, right_clip)}")

        # 2) 验证 3 级 Mipmap 平滑阶梯：270@1.5x (405px) 命中半尺寸，306@1.5x (459px) 命中 3/4 中间级，512@1.0x 直出原图
        fresh = PuppetRenderer(self.assets)
        half_hits = []
        mid_hits = []
        orig_half = fresh._body_mip_for
        orig_mid = fresh._body_mid_mip_for

        def spy_half(im):
            out = orig_half(im)
            half_hits.append(out.size().toTuple())
            return out

        def spy_mid(im):
            out = orig_mid(im)
            mid_hits.append(out.size().toTuple())
            return out

        with patch.object(fresh, "_body_mip_for", side_effect=spy_half), \
                patch.object(fresh, "_body_mid_mip_for", side_effect=spy_mid):
            fresh.render(270, Pose(), dpr=1.5)  # 405px -> 0.5x mip
            fresh.render(306, Pose(), dpr=1.5)  # 459px -> 0.75x mid mip (平滑经过旧 460px 跳变点)
            fresh.render(512, Pose(), dpr=1.0)  # 512px -> 原图
        self.assertEqual(len(half_hits), 1)
        self.assertEqual(len(mid_hits), 1)
        self.assertGreater(mid_hits[0][0], half_hits[0][0])
        self.assertLess(mid_hits[0][0], fresh.parts["body"].width())
        fresh.clear_buffers()
        self.assertEqual(fresh._body_mid_mips, {})


class PajamaSmoothTransitionAndGuardTests(unittest.TestCase):
    """验证睡衣提前打断 0.35x 退场推进、大构图差非对称 S 曲线、55ms 预热、动态脸心保护框与唱歌骨骼回退 Pose。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.pajama = PajamaSkinRenderer(cls.assets)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "pajama", None) is not None:
            cls.pajama.close_clips()

    def test_exit_action_advances_clip_phase_at_035x_and_no_freeze(self):
        r = self.pajama
        pose = Pose()
        seen_phases: list[float] = []
        orig_vcf = r.video_clip_frame

        def spy_vcf(action_key, elapsed, **kwargs):
            seen_phases.append(float(elapsed))
            return orig_vcf(action_key, elapsed, **kwargs)

        with patch.object(r, "video_clip_frame", side_effect=spy_vcf):
            im1 = r.render_daily(
                240, pose, dpr=1.0, active_action=None,
                exit_action="mv_baseball", exit_progress=0.10, exit_elapsed=1.0,
            )
            im2 = r.render_daily(
                240, pose, dpr=1.0, active_action=None,
                exit_action="mv_baseball", exit_progress=0.90, exit_elapsed=1.0,
            )
        self.assertEqual(len(seen_phases), 2)
        self.assertNotAlmostEqual(seen_phases[0], seen_phases[1], places=4)
        self.assertAlmostEqual(
            seen_phases[1] - seen_phases[0],
            (0.90 - 0.10) * 0.30 * _CLIP_EXIT_PHASE_SPEED,
            places=6,
        )
        self.assertFalse(im1.isNull())
        self.assertFalse(im2.isNull())
        self.assertNotEqual(im1, im2)

    def test_asymmetric_s_curve_weights_and_55ms_prewarm_window(self):
        self.assertAlmostEqual(_CLIP_PREWARM_WINDOW, 0.055, places=4)
        for act in ("mv_gaming", "mv_dj", "mv_pet_cat", "mv_eating"):
            self.assertIn(act, _LARGE_LAYOUT_DIFF_ACTIONS)

        # 中点 wb=0.5：对称混合为 (0.5, 0.5)，非对称 S 曲线将两者独有区重影压至 < 0.20
        wa_sym, wb_sym = PajamaSkinRenderer._silhouette_blend_weights(0.5, asymmetric=False)
        wa_asy, wb_asy = PajamaSkinRenderer._silhouette_blend_weights(0.5, asymmetric=True)
        self.assertAlmostEqual(wa_sym, 0.5)
        self.assertAlmostEqual(wb_sym, 0.5)
        self.assertLess(wa_asy, 0.22)
        self.assertLess(wb_asy, 0.22)
        self.assertEqual(PajamaSkinRenderer._silhouette_blend_weights(0.0, asymmetric=True), (1.0, 0.0))
        self.assertEqual(PajamaSkinRenderer._silhouette_blend_weights(1.0, asymmetric=True), (0.0, 1.0))

    def test_dynamic_face_guard_rect_tracks_head_and_bob(self):
        r_zero = PajamaSkinRenderer._face_guard_rect(512, 0.0, pose=Pose())
        r_moved = PajamaSkinRenderer._face_guard_rect(
            512, 0.0, pose=Pose(head_x=6.0, head_y=-4.0, bob=-5.0),
        )
        self.assertGreater(r_moved.center().x(), r_zero.center().x() + 8.0)
        self.assertLess(r_moved.center().y(), r_zero.center().y() - 12.0)

    def test_singing_missing_clip_fallback_constructs_real_pose_not_none(self):
        r = self.pajama
        captured_poses: list = []
        orig_render_sing = r.rig.render_singing

        def spy_render_sing(size, pose, elapsed, **kwargs):
            captured_poses.append(pose)
            return orig_render_sing(size, pose, elapsed, **kwargs)

        with patch.object(r, "has_video_clip", return_value=False), \
                patch.object(r, "_has_handdrawn_sequence", return_value=False), \
                patch.object(r.rig, "has_singing_rig", return_value=True), \
                patch.object(r.rig, "render_singing", side_effect=spy_render_sing):
            img = r.render_singing(240, 1.35, dpr=1.0, sound_level=0.72, beat_pulse=0.4, action_key="mv_singing")

        self.assertFalse(img.isNull())
        self.assertEqual(len(captured_poses), 1)
        p = captured_poses[0]
        self.assertIsNotNone(p, "唱歌缺失 clip 回退骨骼路径严禁传递 pose=None")
        self.assertIsInstance(p, Pose)
        self.assertGreater(p.mouth_open, 0.1)
        self.assertNotEqual(p.breath, 0.0)


class FiveLinkagesAndAmbientShadeTests(unittest.TestCase):
    """验证 5 处光影/口型/微表情断联补齐与 render_effects 背光侧 4%-6% 互补层次。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.kimono = PuppetRenderer(cls.assets)
        cls.focus = FocusPerformance(cls.assets, puppet=cls.kimono)
        cls.song = SongPerformance(cls.assets, puppet=cls.kimono)
        cls.dyn_song = DynamicSongPerformance(cls.assets, puppet=cls.kimono)
        cls.art = ActivityRenderer(cls.assets, puppet=cls.kimono)

    def test_focus_performance_mouth_width_emotions_dynamic_guard_and_work_buffers(self):
        dusk = daylight_profile_for_time(18.5)
        self.focus.clear_buffers()

        # 1) 准元音口型宽窄 (0.78 圆唇 vs 1.16 扁唇) 在专注模式下生效且穿透缓存
        im_round = self.focus.render(
            512, 1.0, 1.0, speaking=True, mouth_open=0.80, mouth_width=0.78, quant_px=0.55,
        )
        im_wide = self.focus.render(
            512, 1.0, 1.0, speaking=True, mouth_open=0.80, mouth_width=1.16, quant_px=0.55,
        )
        self.assertIsNot(im_round, im_wide)
        mouth_rect = QRect(225, 185, 62, 48)
        self.assertGreater(
            _diff_bytes(_rgba_buf(im_round.copy(mouth_rect))[0], _rgba_buf(im_wide.copy(mouth_rect))[0]),
            40,
            "专注模式 mouth_width=0.78 vs 1.16 应在嘴部产生明显像素差异",
        )

        # 2) 6 通道 AI 微表情在专注模式下生效，且叠加昼夜光影时脸心无脏染
        shy = AI_EMOTION_PROFILES["shy"]
        emo = {k: shy[k] for k in ("blush", "smile", "brow", "eye_soft", "pout", "surprise")}
        im_plain = self.focus.render(512, 1.0, 1.0, quant_px=0.55)
        im_shy = self.focus.render(512, 1.0, 1.0, emotion_channels=emo, quant_px=0.55)
        self.assertIsNot(im_plain, im_shy)
        cheek_rect = QRect(185, 165, 142, 62)
        self.assertGreater(
            _diff_bytes(_rgba_buf(im_plain.copy(cheek_rect))[0], _rgba_buf(im_shy.copy(cheek_rect))[0]),
            60,
            "专注模式 6 通道微表情（shy 腮红/眉眼）应清晰生效",
        )

        im_shy_lit = self.focus.render(512, 1.0, 1.0, emotion_channels=emo, lighting_profile=dusk)
        max_face_diff, cnt = _max_rgb_diff_in_rect(im_shy, im_shy_lit, QRect(210, 155, 92, 62))
        self.assertGreater(cnt, 2500)
        self.assertLessEqual(max_face_diff, 2, f"专注模式叠加傍晚光影后脸心染脏: max_diff={max_face_diff}")

        # 3) 动态 face_guard_rect 随点头/休息移动，离屏工作缓冲复用并可 clear_buffers 释放
        p_read, _ = _reading(1.0, False)
        p_nod, _ = _reading(1.0, False, companion_cue=("nod", 0.5))
        p_rest, _ = _reading(1.0, True)
        g_read = _focus_face_guard_rect(p_read)
        g_nod = _focus_face_guard_rect(p_nod)
        g_rest = _focus_face_guard_rect(p_rest)
        self.assertGreater(g_nod.y(), g_read.y())
        self.assertLess(g_rest.y(), g_read.y())

        self.assertGreater(len(self.focus._work_buffers), 0)
        self.focus.clear_buffers()
        self.assertEqual(len(self.focus._work_buffers), 0)

    def test_song_performance_and_activity_art_live_mouth_width_and_char_buffer_reuse(self):
        t = 2.55 * BEAT_SECONDS
        dusk = daylight_profile_for_time(18.5)

        # 未传 mouth_width 保持原有 singing_viseme 回退
        p_default = performance_pose(t, sound_level=0.80)
        p_round = performance_pose(t, sound_level=0.80, mouth_width=0.76)
        p_wide = performance_pose(t, sound_level=0.80, mouth_width=1.18)
        self.assertAlmostEqual(p_round.mouth_width, 0.76, places=4)
        self.assertAlmostEqual(p_round.sung_vowel_width, 0.76, places=4)
        self.assertAlmostEqual(p_wide.mouth_width, 1.18, places=4)
        self.assertAlmostEqual(p_wide.sung_vowel_width, 1.18, places=4)
        self.assertNotAlmostEqual(p_round.sung_vowel_width, p_wide.sung_vowel_width, places=2)
        self.assertEqual(p_default.mouth_width, 1.0)

        # 渲染像素对比 + 离屏 char_img 缓冲复用
        self.song.clear_buffers()
        self.assertIsNone(self.song._char_buf)
        im_r = self.song.render(512, t, 1.0, sound_level=0.85, lighting_profile=dusk, mouth_width=0.76)
        buf_id_1 = id(self.song._char_buf)
        im_w = self.song.render(512, t, 1.0, sound_level=0.85, lighting_profile=dusk, mouth_width=1.18)
        self.assertEqual(id(self.song._char_buf), buf_id_1, "SongPerformance 应复用 char_img 离屏缓冲")
        mouth_rect = QRect(235, 185, 48, 36)
        self.assertGreater(
            _diff_bytes(_rgba_buf(im_r.copy(mouth_rect))[0], _rgba_buf(im_w.copy(mouth_rect))[0]),
            30,
            "唱歌模式真实 mouth_width=0.76 vs 1.18 应在嘴部产生清晰差异",
        )
        self.song.clear_buffers()
        self.assertIsNone(self.song._char_buf)

        # DynamicSongPerformance & ActivityRenderer 透传生效
        im_dyn_r = self.art.render("sing", 256, t, 1.0, sound_level=0.85, intensity_tier="chorus", mouth_width=0.76)
        im_dyn_w = self.art.render("sing", 256, t, 1.0, sound_level=0.85, intensity_tier="chorus", mouth_width=1.18)
        self.assertNotEqual(im_dyn_r, im_dyn_w)

    def test_screen_edge_and_hand_fan_lighting_zero_leak_and_pipeline_wiring(self):
        pose = Pose()
        dusk = daylight_profile_for_time(18.5)
        night = daylight_profile_for_time(23.5)

        # 1) screen_edge.render_edge (sit / left / right) 支持 lighting_profile 且零透明背景渗漏
        for kind in ("sit", "left", "right"):
            with self.subTest(edge_kind=kind):
                cache = screen_edge.PeekCache()
                base = screen_edge.render_edge(self.kimono, 270, pose, 1.0, kind, 1.2, cache=cache)
                lit = screen_edge.render_edge(
                    self.kimono, 270, pose, 1.0, kind, 1.2, cache=cache, lighting_profile=dusk,
                )
                self.assertFalse(lit.isNull())
                self.assertNotEqual(base, lit, f"screen_edge({kind}) 传入傍晚光影应产生清晰边光变化")
                self.assertEqual(_count_transparent_leaks(base, lit), 0, f"screen_edge({kind}) 不得有背景渗漏")

        # 2) hand_fan.render_fanning 支持 lighting_profile 且零背景渗漏
        fm = FanMotion(lift=1.0, stroke_time=0.25)
        with patch.object(self.kimono, "_contact_shadow", lambda *_a, **_k: None):
            fan_base = render_fanning(self.kimono, 270, pose, fm, dpr=1.0)
            fan_lit = render_fanning(self.kimono, 270, pose, fm, dpr=1.0, lighting_profile=night)
        self.assertFalse(fan_lit.isNull())
        self.assertNotEqual(fan_base, fan_lit)
        self.assertEqual(_count_transparent_leaks(fan_base, fan_lit), 0, "摇团扇叠加光影不得有背景渗漏")

        # 3) PetSkinPipeline 透传检查：focus(mouth_width + emotion_channels)、sing(翻唱 mouth_width)、daily(hand_fan lighting)
        captured_focus = {}
        captured_sing = {}
        captured_fan = {}
        dummy = QImage(32, 32, QImage.Format_ARGB32_Premultiplied)
        dummy.fill(Qt.transparent)

        def fake_focus_render(sz, el, **kw):
            captured_focus.update(kw)
            return dummy

        def fake_sing_render(sz, el, **kw):
            captured_sing.update(kw)
            return dummy

        fake_player = SimpleNamespace(is_playing=lambda: True, current_mouth_shape=lambda: (0.72, 0.80))
        fake_music = SimpleNamespace(
            local_cover_audio_sample=lambda _now=None: (0.78, 0.45),
            is_local_cover_playing=lambda: True,
            local_cover_mouth_shape=lambda _now=None: (0.78, 1.14),
        )
        ctrl = SimpleNamespace(
            store=SimpleNamespace(settings={"daylight_lighting": True, "sing_stage_fx": False}),
            local_now=lambda: datetime(2026, 6, 1, 18, 30),
            active_mode="focus",
            transition_kind="",
            activity_elapsed=lambda _now: 2.0,
            voice_until=100.0,
            pomodoro=SimpleNamespace(phase="focus", waiting=False),
            player=fake_player,
            music=fake_music,
            ambience=SimpleNamespace(umbrella=0.0),
            closing=False,
            animation_paused=False,
            qq_monitor=None,
            focus_desk_tier=0,
            focus_companion=None,
        )
        shy_pose = Pose(
            mouth_open=0.72,
            mouth_width=0.80,
            mouth_from_audio=True,
            emotion_blush=0.86,
            emotion_smile=0.42,
        )
        fake_pet = SimpleNamespace(
            controller=ctrl,
            is_pajama=False,
            renderer=self.kimono,
            comfort=SimpleNamespace(renderer=lambda r: r),
            hand_fan=FanMotion(lift=1.0, stroke_time=0.2),
            weather_visible=lambda: True,
            width=lambda: 270,
            x=lambda: 0.0,
            world_x=0.0,
            phase=0.5,
            pose=shy_pose,
            devicePixelRatioF=lambda: 1.0,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            motion=None,
            isVisible=lambda: True,
            prepare_activity=lambda: SimpleNamespace(render=fake_focus_render),
        )
        pipe = PetSkinPipeline(fake_pet, assets_dir=self.assets)

        pipe.activity_frame(10.0)
        self.assertIn("mouth_width", captured_focus)
        self.assertAlmostEqual(captured_focus["mouth_width"], 0.80, places=2)
        self.assertIn("emotion_channels", captured_focus)
        self.assertAlmostEqual(captured_focus["emotion_channels"]["blush"], 0.86, places=2)

        # 切换到 sing 且暂停语音 player，验证本地翻唱 mouth_width=1.14 被提取并透传
        fake_player.is_playing = lambda: False
        ctrl.active_mode = "sing"
        fake_pet.prepare_activity = lambda: SimpleNamespace(render=fake_sing_render)
        pipe.activity_frame(11.0)
        self.assertIn("mouth_width", captured_sing)
        self.assertAlmostEqual(captured_sing["mouth_width"], 1.14, places=2)

        # 摇团扇分支透传 lighting_profile
        import hand_fan as hand_fan_mod
        def fake_fan_render(*args, **kw):
            captured_fan.update(kw)
            return dummy
        with patch.object(hand_fan_mod, "render_fanning", side_effect=fake_fan_render):
            pipe.daily_frame(12.0)
        self.assertIn("lighting_profile", captured_fan)
        self.assertIsNotNone(captured_fan["lighting_profile"])
        self.assertEqual(captured_fan["lighting_profile"].period, "dusk")

    def test_render_effects_backlit_ambient_shade_zero_leak_and_face_purity(self):
        # 构造一张带有清晰不透明实心矩形的合成人物，左右两侧各有大面积不透明色块
        src = QImage(256, 256, QImage.Format_ARGB32_Premultiplied)
        src.fill(Qt.transparent)
        with QPainter(src) as p:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(225, 222, 218, 255))
            p.drawRoundedRect(QRectF(48, 28, 160, 200), 20, 20)

        face_guard = QRectF(0.32, 0.22, 0.36, 0.28)
        face_core = QRect(94, 68, 68, 48)
        dusk = daylight_profile_for_time(18.5)   # 右侧来光 -> 左侧背光微紫蓝暗面
        dawn = daylight_profile_for_time(7.0)    # 左上来光 -> 右下背光微冷蓝青暗面
        night = daylight_profile_for_time(23.5)  # 左上来光 -> 右下背光微靛蓝暗面

        work = {}
        for label, prof, dark_pt in (
            ("dusk", dusk, (62, 165)),
            ("dawn", dawn, (192, 175)),
            ("night", night, (192, 175)),
        ):
            with self.subTest(period=label):
                lit = apply_directional_rim_light(src, prof, face_guard_rect=face_guard, work_buffers=work)
                # 1) 零透明背景渗漏
                self.assertEqual(_count_transparent_leaks(src, lit), 0)
                # 2) 脸心零染脏
                max_d, cnt = _max_rgb_diff_in_rect(src, lit, face_core)
                self.assertGreater(cnt, 2000)
                self.assertLessEqual(max_d, 2, f"{label} 背光暗面误染脸心: max_d={max_d}")
                # 3) 背光侧实心区域确实有克制的冷暖暗面过渡（略压暗且偏冷蓝 B >= R）
                c0 = src.pixelColor(*dark_pt)
                c1 = lit.pixelColor(*dark_pt)
                lum0 = 0.299 * c0.red() + 0.587 * c0.green() + 0.114 * c0.blue()
                lum1 = 0.299 * c1.red() + 0.587 * c1.green() + 0.114 * c1.blue()
                self.assertLess(lum1, lum0 - 1.5, f"{label} 背光侧应产生克制暗面层次: {lum0:.1f} -> {lum1:.1f}")
                self.assertGreater(lum0 - lum1, 1.5)
                self.assertLess(lum0 - lum1, 18.0, f"{label} 背光暗面过重失克制: Δlum={lum0 - lum1:.1f}")
                self.assertGreater(c1.blue() - c1.red(), c0.blue() - c0.red())


class AlphaEdgeDecontaminationTests(unittest.TestCase):
    """验证 tools/optimize_release_assets.py 的 decontaminate_alpha_edges 清除 alpha=0 残留与半透白边且保护不透明主体。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_decontaminate_alpha_edges_qimage_cleans_zero_and_fringe_preserves_body(self):
        # 合成 32x32 RGBA8888 测试图：
        # - 全图透明背景刻意填充浅白抠图残留 (255, 255, 255, 0)
        # - 主体内部 x∈[10..21], y∈[10..21] 为深葱青不透明色 (30, 120, 115, 255)
        # - 半透白边环（紧邻主体外 1px）为 (245, 245, 245, 48)
        w, h = 32, 32
        raw = bytearray(w * h * 4)
        for y in range(h):
            for x in range(w):
                off = (y * w + x) * 4
                if 10 <= x <= 21 and 10 <= y <= 21:
                    raw[off : off + 4] = bytes((30, 120, 115, 255))
                elif 9 <= x <= 22 and 9 <= y <= 22:
                    raw[off : off + 4] = bytes((245, 245, 245, 48))
                else:
                    raw[off : off + 4] = bytes((255, 255, 255, 0))
        src = QImage(bytes(raw), w, h, w * 4, QImage.Format_RGBA8888).copy()

        cleaned = opt_assets.decontaminate_alpha_edges(src, max_alpha_for_defringe=96)
        self.assertEqual(cleaned.size().toTuple(), (w, h))
        cbuf, _, _, cbpl = _rgba_buf(cleaned)

        def px(x: int, y: int) -> tuple[int, int, int, int]:
            o = y * cbpl + x * 4
            return (cbuf[o], cbuf[o + 1], cbuf[o + 2], cbuf[o + 3])

        # 1) 不透明主体像素 100% 比特级原样保留
        for y in range(10, 22):
            for x in range(10, 22):
                self.assertEqual(px(x, y), (30, 120, 115, 255), f"主体像素 ({x},{y}) 不得被改动")

        # 2) 半透白边环 (alpha=48)：alpha 绝对不变，亮度显著向内邻深色收敛（摆脱 245 白丝边）
        for x, y in ((9, 15), (22, 15), (15, 9), (15, 22)):
            r, g, b, a = px(x, y)
            self.assertEqual(a, 48)
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            self.assertLess(luma, 160.0, f"半透白边 ({x},{y}) 未收敛: rgb={(r, g, b)} luma={luma:.1f}")
            self.assertGreater(g, r + 15, f"半透外缘应向内邻葱青色收敛: rgb={(r, g, b)}")

        # 3) 2px 内 alpha==0 像素：填充为最近邻不透明深葱青色，彻底消除白边与黑边插值污染
        for x, y in ((8, 15), (23, 15), (15, 8), (15, 23)):
            r, g, b, a = px(x, y)
            self.assertEqual(a, 0)
            self.assertEqual((r, g, b), (30, 120, 115), f"2px 内透明外缘 ({x},{y}) 应填为内邻不透明色")

        # 4) 2px 外远离主体的 alpha==0 像素：清除 (255,255,255,0) 亮色残留 -> (0, 0, 0, 0)
        self.assertEqual(px(0, 0), (0, 0, 0, 0))
        self.assertEqual(px(31, 31), (0, 0, 0, 0))

    def test_decontaminate_alpha_edges_pillow_path_and_webp_roundtrip(self):
        pillow_py = opt_assets.find_pillow_python()
        if pillow_py is None:
            self.skipTest("当前环境未找到带 Pillow 的 Python")
        probe = r"""
import io, json, sys
sys.path.insert(0, %r)
from PIL import Image
import optimize_release_assets as opt

w, h = 40, 40
im = Image.new("RGBA", (w, h), (255, 255, 255, 0))
px = im.load()
for y in range(12, 28):
    for x in range(12, 28):
        px[x, y] = (36, 118, 112, 255)
for y in range(11, 29):
    for x in range(11, 29):
        if px[x, y][3] == 0:
            px[x, y] = (248, 248, 248, 52)

out = opt.decontaminate_alpha_edges(im, max_alpha_for_defringe=96)
opx = out.load()

# 检查主体原样保留
for y in range(12, 28):
    for x in range(12, 28):
        assert opx[x, y] == (36, 118, 112, 255), f"body changed at {(x, y)}: {opx[x, y]}"

# 检查半透白边收敛且 alpha=52 不变
fringe = opx[11, 20]
assert fringe[3] == 52, fringe
luma = 0.299 * fringe[0] + 0.587 * fringe[1] + 0.114 * fringe[2]
assert luma < 160.0, f"fringe still bright: {fringe}"

# 检查 2px 内 alpha=0 延色为内邻不透明色，2px 外归零
near_zero = opx[10, 20]
far_zero = opx[0, 0]
assert near_zero == (36, 118, 112, 0), f"near_zero={near_zero}"
assert far_zero == (0, 0, 0, 0), f"far_zero={far_zero}"

# 检查 _reencode_webp_with_size(defringe=True) 完整跑通并保持尺寸
buf = io.BytesIO()
im.save(buf, format="WEBP", lossless=True)
re_bytes, sz = opt._reencode_webp_with_size(buf.getvalue(), quality=90, defringe=True)
assert sz == (w, h), sz
decoded = Image.open(io.BytesIO(re_bytes)).convert("RGBA")
d_fringe = decoded.getpixel((11, 20))
d_luma = 0.299 * d_fringe[0] + 0.587 * d_fringe[1] + 0.114 * d_fringe[2]
assert d_luma < 170.0, f"webp reencoded fringe bright: {d_fringe}"
print(json.dumps({"ok": True, "fringe": fringe, "near_zero": near_zero, "d_fringe": d_fringe}))
""" % (str(TOOLS_DIR),)
        proc = subprocess.run(
            [str(pillow_py), "-B", "-c", probe],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, f"Pillow 子进程校验失败:\nSTDOUT={proc.stdout}\nSTDERR={proc.stderr}")
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()

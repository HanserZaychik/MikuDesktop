"""v3.1 Wave 2C 单元测试：面部微表情 6 通道正交状态机、汉服/睡衣双皮肤微表情渲染、声波口型正交叠加与睡衣静音段假张嘴 Bug 回归。"""
from __future__ import annotations

from dataclasses import fields, replace
import importlib.util
import math
import os
from pathlib import Path
import random
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from motion import AI_EMOTION_PROFILES, MotionEngine, Pose, normalize_ai_emotion

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from pajama_rig import PajamaPuppetRig
    from pet_skin_pipeline import PetSkinPipeline
    from rig import PuppetRenderer, pose_visual_signature


def _rgba_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


def _diff_bytes(a: bytes, b: bytes) -> int:
    return sum(x != y for x, y in zip(a, b))


def _mean_abs_diff(a: bytes, b: bytes) -> float:
    if not a:
        return 0.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def _pose_from_profile(name: str, **overrides) -> Pose:
    prof = AI_EMOTION_PROFILES[name]
    data = {
        "emotion_blush": prof["blush"],
        "emotion_smile": prof["smile"],
        "emotion_brow": prof["brow"],
        "emotion_eye_soft": prof["eye_soft"],
        "emotion_pout": prof["pout"],
        "emotion_surprise": prof["surprise"],
    }
    data.update(overrides)
    return Pose(**data)


class MotionEngineMicroExpressionTests(unittest.TestCase):
    """验证 MotionEngine 8 态微表情独立包络、说话续期、交互让步、平滑切态与零偏差兼容性。"""

    def test_pose_defaults_and_zero_deviation_without_ai_emotion(self):
        default_pose = Pose()
        for ch in (
            "emotion_blush",
            "emotion_smile",
            "emotion_brow",
            "emotion_eye_soft",
            "emotion_pout",
            "emotion_surprise",
        ):
            self.assertEqual(getattr(default_pose, ch), 0.0)

        eng_a = MotionEngine(random.Random(7))
        eng_b = MotionEngine(random.Random(7))
        self.assertFalse(eng_a.ai_emotion_active)
        self.assertEqual(eng_a.set_ai_emotion(None), "neutral")
        self.assertEqual(eng_a.set_ai_emotion(""), "neutral")
        self.assertEqual(eng_a.set_ai_emotion("not_an_emotion"), "neutral")
        self.assertFalse(eng_a.ai_emotion_active)

        all_fields = tuple(f.name for f in fields(Pose))
        for step in range(180):
            pa = eng_a.update(1.0 / 60.0, locomotion_speed=24.0 if step < 60 else 0.0, gaze=(0.4, -0.2))
            pb = eng_b.update(1.0 / 60.0, locomotion_speed=24.0 if step < 60 else 0.0, gaze=(0.4, -0.2))
            for fname in all_fields:
                self.assertEqual(getattr(pa, fname), getattr(pb, fname), f"step={step} field={fname}")

    def test_all_eight_profiles_envelope_fade_in_hold_and_fade_out(self):
        expected_keys = ("neutral", "happy", "gentle", "shy", "curious", "surprised", "sulky", "sleepy")
        self.assertEqual(set(AI_EMOTION_PROFILES.keys()), set(expected_keys))
        self.assertEqual(normalize_ai_emotion("  Shy "), "shy")
        self.assertEqual(normalize_ai_emotion(None), "neutral")

        # 1) 验证 happy 的 0.35s 缓入 -> 2.0s 保持 -> 0.85s 缓出包络
        eng = MotionEngine(random.Random(11))
        self.assertEqual(eng.set_ai_emotion("happy", duration=2.0, intensity=1.0), "happy")
        self.assertTrue(eng.ai_emotion_active)

        # 缓入中点 t ~ 0.175s：约 50% 峰值
        for _ in range(21):  # 21 / 120 = 0.175s
            p_mid_in = eng.update(1.0 / 120.0)
        self.assertAlmostEqual(p_mid_in.emotion_smile, 0.88 * 0.5, delta=0.04)
        self.assertAlmostEqual(p_mid_in.emotion_blush, 0.28 * 0.5, delta=0.02)

        # 缓入结束进入持续期 t = 0.45s：达到精确峰值
        for _ in range(33):  # +0.275s -> t=0.45s
            p_hold = eng.update(1.0 / 120.0)
        self.assertAlmostEqual(p_hold.emotion_smile, 0.88, places=4)
        self.assertAlmostEqual(p_hold.emotion_blush, 0.28, places=4)
        self.assertAlmostEqual(p_hold.emotion_brow, 0.30, places=4)
        self.assertAlmostEqual(p_hold.emotion_eye_soft, 0.58, places=4)
        self.assertEqual(p_hold.emotion_pout, 0.0)
        self.assertEqual(p_hold.emotion_surprise, 0.0)
        self.assertTrue(eng.ai_emotion_active)

        # 持续期尾段 t = 2.30s (< 0.35 + 2.0 = 2.35s)：保持满值
        for _ in range(round((2.30 - 0.45) * 120)):
            p_hold_end = eng.update(1.0 / 120.0)
        self.assertAlmostEqual(p_hold_end.emotion_smile, 0.88, places=4)

        # 缓出中点 t = 2.35 + 0.425 = 2.775s：约 50% 峰值
        for _ in range(round((2.775 - 2.30) * 120)):
            p_mid_out = eng.update(1.0 / 120.0)
        self.assertAlmostEqual(p_mid_out.emotion_smile, 0.88 * 0.5, delta=0.04)
        self.assertTrue(eng.ai_emotion_active)

        # 缓出完全结束 t = 3.30s (> 0.35 + 2.0 + 0.85 = 3.20s)：全部归零且 ai_emotion_active == False
        for _ in range(round((3.30 - 2.775) * 120)):
            p_done = eng.update(1.0 / 120.0)
        self.assertEqual(p_done.emotion_smile, 0.0)
        self.assertEqual(p_done.emotion_blush, 0.0)
        self.assertEqual(p_done.emotion_brow, 0.0)
        self.assertEqual(p_done.emotion_eye_soft, 0.0)
        self.assertFalse(eng.ai_emotion_active)

        # 2) 验证所有非中性 7 态达到预期通道峰值与头部微姿态（尤其 curious 歪头约 +4.2°）
        for key in ("happy", "gentle", "shy", "curious", "surprised", "sulky", "sleepy"):
            with self.subTest(emotion=key):
                e = MotionEngine(random.Random(3))
                self.assertEqual(e.set_ai_emotion(key, duration=2.0), key)
                for _ in range(60):  # 1.0s
                    p = e.update(1.0 / 60.0)
                prof = AI_EMOTION_PROFILES[key]
                self.assertAlmostEqual(p.emotion_blush, prof["blush"], places=4)
                self.assertAlmostEqual(p.emotion_smile, prof["smile"], places=4)
                self.assertAlmostEqual(p.emotion_brow, prof["brow"], places=4)
                self.assertAlmostEqual(p.emotion_eye_soft, prof["eye_soft"], places=4)
                self.assertAlmostEqual(p.emotion_pout, prof["pout"], places=4)
                self.assertAlmostEqual(p.emotion_surprise, prof["surprise"], places=4)
                if key == "curious":
                    self.assertTrue(3.6 <= p.head_angle <= 4.8, f"curious 歪头角异常: {p.head_angle}")

        # 3) duration 夹紧在 [1.0, 8.0]s
        short_e = MotionEngine(random.Random(5))
        short_e.set_ai_emotion("shy", duration=0.1)
        for _ in range(round(1.20 * 60)):
            p_short = short_e.update(1.0 / 60.0)
        self.assertGreater(p_short.emotion_blush, 0.80, "duration < 1.0s 应被夹紧至至少 1.0s")

        # 4) 30/60/144fps 帧率无关性
        samples = []
        for fps in (30, 60, 144):
            e_fps = MotionEngine(random.Random(19))
            e_fps.set_ai_emotion("sulky", duration=1.5)
            for _ in range(round(1.0 * fps)):
                p_fps = e_fps.update(1.0 / fps)
            samples.append((p_fps.emotion_blush, p_fps.emotion_brow, p_fps.emotion_pout, p_fps.head_angle))
        for other in samples[1:]:
            for a, b in zip(samples[0], other):
                self.assertAlmostEqual(a, b, places=6)

    def test_speaking_auto_renews_emotion_with_tail_before_fade_out(self):
        for mode in ("speaking_flag", "mouth_open_signal"):
            with self.subTest(mode=mode):
                eng = MotionEngine(random.Random(13))
                eng.set_ai_emotion("gentle", duration=1.0)  # 原定 0.35 + 1.0 = 1.35s 开始缓出
                # 连续说话 2.8s：情绪必须全程维持满峰值，绝不半路掉没
                for _ in range(round(2.8 * 60)):
                    p = eng.update(
                        1.0 / 60.0,
                        speaking=(mode == "speaking_flag"),
                        mouth_open=(0.45 if mode == "mouth_open_signal" else 0.0),
                    )
                self.assertAlmostEqual(p.emotion_smile, 0.56, places=3)
                self.assertTrue(eng.ai_emotion_active)

                # 停止说话后 0.9s（仍在 1.2s 尾韵内）：仍应稳定维持峰值
                for _ in range(round(0.9 * 60)):
                    p_tail = eng.update(1.0 / 60.0, speaking=False, mouth_open=0.0)
                self.assertAlmostEqual(p_tail.emotion_smile, 0.56, places=3)

                # 停止说话后 2.3s（> 1.2s 尾韵 + 0.85s 缓出）：完全淡回 0 且关闭活跃标记
                for _ in range(round(1.4 * 60)):
                    p_end = eng.update(1.0 / 60.0, speaking=False, mouth_open=0.0)
                self.assertEqual(p_end.emotion_smile, 0.0)
                self.assertFalse(eng.ai_emotion_active)

    def test_strong_interactions_yield_micro_expressions_and_recover(self):
        # 1) 拖拽拎起 (carry_mix / cuddle) 让步至 0
        eng = MotionEngine(random.Random(21))
        eng.set_ai_emotion("shy", duration=6.0)
        for _ in range(36):
            p_before = eng.update(1.0 / 60.0)
        self.assertAlmostEqual(p_before.emotion_blush, 0.86, places=3)

        for _ in range(45):
            p_drag = eng.update(1.0 / 60.0, dragging=True)
        self.assertLess(p_drag.emotion_blush, 0.02, "拎起拖拽时微表情应自动让步归零")

        # 放下后情绪仍在持效期内，平滑恢复
        for _ in range(60):
            p_recover = eng.update(1.0 / 60.0, dragging=False)
        self.assertGreater(p_recover.emotion_blush, 0.70, "放下后微表情应平滑恢复")

        # 2) 生气 irritation / 吃零食 tasting / 惊吓 surprise / 摸头 headpat 让步
        for label, kw in (
            ("irritation", {"irritation": 0.9}),
            ("tasting", {"tasting": 0.9}),
            ("surprise", {"surprise": 0.9}),
        ):
            with self.subTest(interaction=label):
                e = MotionEngine(random.Random(22))
                e.set_ai_emotion("happy", duration=5.0)
                for _ in range(36):
                    e.update(1.0 / 60.0)
                for _ in range(36):
                    p_y = e.update(1.0 / 60.0, **kw)
                self.assertLess(p_y.emotion_smile, 0.02, f"{label} 活跃时微表情应让步归零")

        e_pat = MotionEngine(random.Random(23))
        e_pat.set_ai_emotion("sulky", duration=5.0)
        for _ in range(36):
            p_s = e_pat.update(1.0 / 60.0)
        self.assertAlmostEqual(p_s.emotion_pout, 0.82, places=3)
        e_pat.update(0.0, action="headpat")
        min_pout = 1.0
        for _ in range(72):
            p_pat = e_pat.update(1.0 / 60.0)
            min_pout = min(min_pout, p_pat.emotion_pout)
        self.assertLess(min_pout, 0.30, "摸头 headpat 期间微表情应明显让步")

    def test_switching_between_emotions_is_silky_smooth_without_single_frame_jump(self):
        eng = MotionEngine(random.Random(29))
        eng.set_ai_emotion("curious", duration=4.0)
        for _ in range(45):
            prev = eng.update(1.0 / 60.0)
        self.assertAlmostEqual(prev.emotion_brow, 0.55, places=3)

        # 直接从 curious 切换到 shy：检查每一帧跳变极小且最终平稳抵达 shy
        eng.set_ai_emotion("shy", duration=4.0)
        max_step_brow = 0.0
        max_step_blush = 0.0
        cur = prev
        for _ in range(30):  # 0.5s
            nxt = eng.update(1.0 / 60.0)
            max_step_brow = max(max_step_brow, abs(nxt.emotion_brow - cur.emotion_brow))
            max_step_blush = max(max_step_blush, abs(nxt.emotion_blush - cur.emotion_blush))
            cur = nxt
        self.assertLess(max_step_brow, 0.08, f"切换情绪眉毛出现硬切跳变: {max_step_brow}")
        self.assertLess(max_step_blush, 0.09, f"切换情绪腮红出现硬切跳变: {max_step_blush}")
        self.assertAlmostEqual(cur.emotion_blush, 0.86, places=3)
        self.assertAlmostEqual(cur.emotion_brow, -0.28, places=3)

        # 切换到 neutral 时平滑缓出（不单帧归零）
        eng.set_ai_emotion("neutral")
        first_after = eng.update(1.0 / 60.0)
        self.assertGreater(first_after.emotion_blush, 0.80, "切回 neutral 不应单帧硬切归零")
        for _ in range(60):
            done = eng.update(1.0 / 60.0)
        self.assertEqual(done.emotion_blush, 0.0)
        self.assertFalse(eng.ai_emotion_active)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class KimonoMicroExpressionRenderTests(unittest.TestCase):
    """验证汉服渲染管线脏帧签名、6 通道像素可见性、刘海遮挡与 30fps 真口型零重影正交叠加。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.rig = PuppetRenderer(cls.assets)
        cls.box = cls.rig.box("head_open")

    def _head_subrect(self, x0: float, y0: float, x1: float, y1: float) -> QRect:
        """将 403x388 原画 head 坐标换算为 512px 画布（含顶部 y+5 偏移）下的像素矩形。"""
        b = self.box
        px0 = math.floor(b.x() + x0 * b.width() / 403.0)
        py0 = math.floor(5.0 + b.y() + y0 * b.height() / 388.0)
        px1 = math.ceil(b.x() + x1 * b.width() / 403.0)
        py1 = math.ceil(5.0 + b.y() + y1 * b.height() / 388.0)
        return QRect(px0, py0, max(1, px1 - px0), max(1, py1 - py0))

    def test_pose_visual_signature_detects_all_six_emotion_channels_and_invalidates_cache(self):
        base = Pose()
        base_sig = pose_visual_signature(270, base, dpr=1.0, quant_px=0.45)
        for field_name, val in (
            ("emotion_blush", 0.45),
            ("emotion_smile", 0.55),
            ("emotion_brow", 0.50),
            ("emotion_brow", -0.50),
            ("emotion_eye_soft", 0.50),
            ("emotion_pout", 0.60),
            ("emotion_surprise", 0.65),
        ):
            with self.subTest(channel=field_name, value=val):
                modified = replace(base, **{field_name: val})
                sig = pose_visual_signature(270, modified, dpr=1.0, quant_px=0.45)
                self.assertNotEqual(sig, base_sig)

        # Tier 4 脏帧缓存验证：不同微表情必须穿透缓存返回新帧，相同微表情可命中缓存
        self.rig.clear_buffers()
        f_neutral = self.rig.render(270, Pose(), dpr=1.0, quant_px=0.45)
        f_shy = self.rig.render(270, _pose_from_profile("shy"), dpr=1.0, quant_px=0.45)
        f_shy_again = self.rig.render(270, _pose_from_profile("shy"), dpr=1.0, quant_px=0.45)
        self.assertIsNot(f_neutral, f_shy)
        self.assertIs(f_shy, f_shy_again)

    def test_kimono_micro_expressions_render_distinct_regions_respect_bangs_and_bottom_alpha(self):
        neutral = self.rig.render(512, Pose(), dpr=1.0)
        cheek_rect = self._head_subrect(108, 280, 296, 314)
        brow_rect = self._head_subrect(134, 203, 274, 232)
        eye_rect = self._head_subrect(112, 236, 290, 290)
        mouth_rect = self._head_subrect(164, 274, 240, 332)

        # 1) shy 淡红晕在双颊清晰可见
        shy_img = self.rig.render(512, _pose_from_profile("shy"), dpr=1.0)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(cheek_rect)), _rgba_bytes(shy_img.copy(cheek_rect))), 80)

        # 2) curious 扬眉与 sulky 轻蹙眉均在眉区产生清晰差异，且绝不穿透中心青绿刘海
        curious_img = self.rig.render(512, _pose_from_profile("curious"), dpr=1.0)
        sulky_img = self.rig.render(512, _pose_from_profile("sulky"), dpr=1.0)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(brow_rect)), _rgba_bytes(curious_img.copy(brow_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(brow_rect)), _rgba_bytes(sulky_img.copy(brow_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(curious_img.copy(brow_rect)), _rgba_bytes(sulky_img.copy(brow_rect))), 30)
        # 中心刘海区 (x=185..218, y=204..216) 在 brow_skin 外，必须严格 0 穿透！
        bangs_rect = self._head_subrect(188, 205, 216, 215)
        self.assertEqual(
            _rgba_bytes(neutral.copy(bangs_rect)),
            _rgba_bytes(curious_img.copy(bangs_rect)),
            "汉服扬眉穿透了前层青绿刘海",
        )
        self.assertEqual(
            _rgba_bytes(neutral.copy(bangs_rect)),
            _rgba_bytes(sulky_img.copy(bangs_rect)),
            "汉服蹙眉穿透了前层青绿刘海",
        )

        # 3) eye_soft 与 surprise 在睁眼时明显可见，闭眼 blink=1.0 时自动隐退不漂浮
        left_eye_rect = self._head_subrect(112, 236, 168, 285)
        right_eye_rect = self._head_subrect(242, 236, 290, 285)
        upper_eye_band = self._head_subrect(112, 236, 290, 272)
        happy_img = self.rig.render(512, _pose_from_profile("happy"), dpr=1.0)
        surp_img = self.rig.render(512, _pose_from_profile("surprised"), dpr=1.0)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(left_eye_rect)), _rgba_bytes(happy_img.copy(left_eye_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(right_eye_rect)), _rgba_bytes(happy_img.copy(right_eye_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(upper_eye_band)), _rgba_bytes(surp_img.copy(upper_eye_band))), 60)
        blink_plain = self.rig.render(512, Pose(blink=1.0), dpr=1.0)
        blink_soft = self.rig.render(512, Pose(blink=1.0, emotion_eye_soft=0.72), dpr=1.0)
        blink_surp = self.rig.render(512, Pose(blink=1.0, emotion_surprise=0.85, emotion_eye_soft=0.72), dpr=1.0)
        self.assertEqual(
            _rgba_bytes(blink_plain),
            _rgba_bytes(blink_soft),
            "完全闭眼时 emotion_eye_soft 必须整帧完全隐退",
        )
        for er in (left_eye_rect, right_eye_rect, upper_eye_band):
            self.assertEqual(
                _rgba_bytes(blink_plain.copy(er)),
                _rgba_bytes(blink_surp.copy(er)),
                "完全闭眼时眼部微表情必须隐退不漂浮",
            )

        # 4) 嘴部三态（happy 微笑 / sulky 轻嘟嘴 / surprised 轻讶唇）均明显区别于中立且彼此区分
        m_neutral = _rgba_bytes(neutral.copy(mouth_rect))
        m_happy = _rgba_bytes(happy_img.copy(mouth_rect))
        m_sulky = _rgba_bytes(sulky_img.copy(mouth_rect))
        m_surp = _rgba_bytes(surp_img.copy(mouth_rect))
        for label, m_buf in (("happy", m_happy), ("sulky", m_sulky), ("surprised", m_surp)):
            self.assertGreater(_diff_bytes(m_neutral, m_buf), 30, f"汉服 {label} 嘴部未产生可见微表情")
        self.assertGreater(_diff_bytes(m_happy, m_sulky), 30)
        self.assertGreater(_diff_bytes(m_sulky, m_surp), 30)

        # 5) 护栏检查：全部 8 态情绪渲染后画布最底 3 行严格全透明
        for emo_name in AI_EMOTION_PROFILES:
            img = self.rig.render(270, _pose_from_profile(emo_name), dpr=1.0)
            rgba = img.convertToFormat(QImage.Format_RGBA8888)
            buf = bytes(rgba.constBits())
            w, h, bpl = rgba.width(), rgba.height(), rgba.bytesPerLine()
            for y in range(h - 3, h):
                row_alpha = buf[y * bpl + 3 : y * bpl + w * 4 : 4]
                self.assertEqual(max(row_alpha), 0, f"汉服情绪 {emo_name} 触及底边第 y={y} 行")

    def test_kimono_mouth_micro_expression_yields_to_real_audio_mouth_while_keeping_brows_and_blush(self):
        mouth_rect = self._head_subrect(164, 274, 240, 332)
        mouth_lip_rect = self._head_subrect(176, 286, 228, 322)
        cheek_rect = self._head_subrect(108, 280, 296, 314)
        brow_rect = self._head_subrect(134, 203, 274, 232)

        pure_open = self.rig.render(512, Pose(mouth_open=0.80, mouth_from_audio=True), dpr=1.0, speaking=True)
        # 仅叠加嘴部 3 通道（无腮红）时，整个嘴部包围框也与纯 30fps 真口型 100% 字节一致
        mouth_only_open = self.rig.render(
            512,
            Pose(mouth_open=0.80, mouth_from_audio=True, emotion_smile=0.88, emotion_pout=0.82, emotion_surprise=0.85),
            dpr=1.0,
            speaking=True,
        )
        self.assertEqual(
            _rgba_bytes(pure_open.copy(mouth_rect)),
            _rgba_bytes(mouth_only_open.copy(mouth_rect)),
            "汉服在 mouth_open=0.80 时嘴部情绪通道必须彻底退让（零双嘴鬼影）",
        )

        for emo in ("happy", "sulky", "surprised"):
            with self.subTest(emotion=emo):
                talking_emo = self.rig.render(
                    512,
                    _pose_from_profile(emo, mouth_open=0.80, mouth_from_audio=True),
                    dpr=1.0,
                    speaking=True,
                )
                # 开口发声时：嘴唇核心区与纯 30fps 真口型像素 100% 一致（零双嘴鬼影！）
                self.assertEqual(
                    _rgba_bytes(pure_open.copy(mouth_lip_rect)),
                    _rgba_bytes(talking_emo.copy(mouth_lip_rect)),
                    f"汉服 {emo} 在 mouth_open=0.80 发声时嘴唇核心区存在双嘴重影",
                )
                # 而腮红与眉毛全程保持清晰可见！
                self.assertGreater(
                    _diff_bytes(_rgba_bytes(pure_open.copy(cheek_rect)), _rgba_bytes(talking_emo.copy(cheek_rect))),
                    20,
                    f"汉服 {emo} 开口说话时腮红不应消隐",
                )
                self.assertGreater(
                    _diff_bytes(_rgba_bytes(pure_open.copy(brow_rect)), _rgba_bytes(talking_emo.copy(brow_rect))),
                    20,
                    f"汉服 {emo} 开口说话时眉毛不应消隐",
                )

                # 换气停顿 mouth_open=0.0 时，嘴部情绪自然浮现！
                pause_plain = self.rig.render(
                    512, Pose(mouth_open=0.0, mouth_from_audio=True), dpr=1.0, speaking=True,
                )
                pause_emo = self.rig.render(
                    512,
                    _pose_from_profile(emo, mouth_open=0.0, mouth_from_audio=True),
                    dpr=1.0,
                    speaking=True,
                )
                self.assertGreater(
                    _diff_bytes(_rgba_bytes(pause_plain.copy(mouth_lip_rect)), _rgba_bytes(pause_emo.copy(mouth_lip_rect))),
                    30,
                    f"汉服 {emo} 换气停顿 mouth_open=0.0 时应恢复嘴部微表情",
                )


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class PajamaMicroExpressionAndLipsyncBugfixTests(unittest.TestCase):
    """验证睡衣骨骼真实音频静音段假张嘴 Bug 修复 + 6 通道微表情与真口型正交叠加。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.rig = PajamaPuppetRig(cls.assets / "skins" / "pajama" / "rig")
        cls.box = cls.rig.box("head_open")

    def _head_subrect(self, x0: float, y0: float, x1: float, y1: float) -> QRect:
        """将 186x244 睡衣 head 原画坐标换算为 512px 画布（含 y+5 偏移）下的像素矩形。"""
        b = self.box
        px0 = math.floor(b.x() + x0 * b.width() / 186.0)
        py0 = math.floor(5.0 + b.y() + y0 * b.height() / 244.0)
        px1 = math.ceil(b.x() + x1 * b.width() / 186.0)
        py1 = math.ceil(5.0 + b.y() + y1 * b.height() / 244.0)
        return QRect(px0, py0, max(1, px1 - px0), max(1, py1 - py0))

    def test_pajama_audio_silence_stays_strictly_closed_while_legacy_sine_fallback_preserved(self):
        """专项回归（pajama_rig.py:1423）：mouth_from_audio=True 且 mouth_open=0.0 在正弦波峰也必须严格闭嘴。"""
        t_peak = math.pi / 27.0  # 传统正弦韵律波峰（syllable=1.0）
        mouth_rect = self._head_subrect(70, 194, 116, 228)

        silent = self.rig.render_daily(512, Pose(time=t_peak, mouth_open=0.0, mouth_from_audio=False), dpr=1.0, speaking=False)
        audio_closed = self.rig.render_daily(512, Pose(time=t_peak, mouth_open=0.0, mouth_from_audio=True), dpr=1.0, speaking=True)
        audio_open = self.rig.render_daily(512, Pose(time=t_peak, mouth_open=0.82, mouth_from_audio=True), dpr=1.0, speaking=True)
        legacy_sine = self.rig.render_daily(512, Pose(time=t_peak, mouth_open=0.0, mouth_from_audio=False), dpr=1.0, speaking=True)

        self.assertEqual(
            _rgba_bytes(silent.copy(mouth_rect)),
            _rgba_bytes(audio_closed.copy(mouth_rect)),
            "睡衣骨骼在 speaking=True, mouth_from_audio=True, mouth_open=0.0 时必须真闭嘴，严禁正弦假张嘴！",
        )
        self.assertGreater(
            _diff_bytes(_rgba_bytes(audio_closed.copy(mouth_rect)), _rgba_bytes(audio_open.copy(mouth_rect))),
            40,
            "睡衣骨骼在 mouth_from_audio=True, mouth_open=0.82 时应正常张嘴",
        )
        self.assertGreater(
            _diff_bytes(_rgba_bytes(silent.copy(mouth_rect)), _rgba_bytes(legacy_sine.copy(mouth_rect))),
            40,
            "睡衣骨骼在 mouth_from_audio=False 时应保留传统正弦兜底口型",
        )

    def test_pajama_six_channel_micro_expressions_and_orthogonal_lipsync(self):
        neutral = self.rig.render_daily(512, Pose(), dpr=1.0)
        cheek_rect = self._head_subrect(28, 184, 158, 214)
        brow_rect = self._head_subrect(46, 138, 140, 158)
        eye_rect = self._head_subrect(32, 156, 154, 198)
        mouth_rect = self._head_subrect(70, 194, 116, 228)
        center_bangs_rect = self._head_subrect(82, 140, 102, 150)

        shy_img = self.rig.render_daily(512, _pose_from_profile("shy"), dpr=1.0)
        sulky_img = self.rig.render_daily(512, _pose_from_profile("sulky"), dpr=1.0)
        happy_img = self.rig.render_daily(512, _pose_from_profile("happy"), dpr=1.0)
        curious_img = self.rig.render_daily(512, _pose_from_profile("curious"), dpr=1.0)
        surp_img = self.rig.render_daily(512, _pose_from_profile("surprised"), dpr=1.0)

        # 1) shy 腮红、sulky 嘟嘴、happy 微笑+柔眼、curious 扬眉、surprised 惊觉均产出清晰像素差异
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(cheek_rect)), _rgba_bytes(shy_img.copy(cheek_rect))), 60)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(mouth_rect)), _rgba_bytes(sulky_img.copy(mouth_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(mouth_rect)), _rgba_bytes(happy_img.copy(mouth_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(eye_rect)), _rgba_bytes(happy_img.copy(eye_rect))), 40)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(brow_rect)), _rgba_bytes(curious_img.copy(brow_rect))), 20)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(mouth_rect)), _rgba_bytes(surp_img.copy(mouth_rect))), 30)
        self.assertGreater(_diff_bytes(_rgba_bytes(neutral.copy(eye_rect)), _rgba_bytes(surp_img.copy(eye_rect))), 30)

        # 睡衣扬眉/蹙眉严格尊重刘海剪裁，绝不穿透中心青绿刘海
        self.assertEqual(
            _rgba_bytes(neutral.copy(center_bangs_rect)),
            _rgba_bytes(curious_img.copy(center_bangs_rect)),
            "睡衣扬眉穿透了中心青绿刘海",
        )
        self.assertEqual(
            _rgba_bytes(neutral.copy(center_bangs_rect)),
            _rgba_bytes(sulky_img.copy(center_bangs_rect)),
            "睡衣蹙眉穿透了中心青绿刘海",
        )

        # 2) 睡衣真口型正交叠加：发声张嘴 mouth_open=0.80 时嘴部情绪退让（零双嘴重影），腮红与眉毛全程保留
        mouth_lip_rect = self._head_subrect(80, 202, 106, 222)
        pure_open = self.rig.render_daily(512, Pose(mouth_open=0.80, mouth_from_audio=True), dpr=1.0, speaking=True)
        mouth_only_open = self.rig.render_daily(
            512,
            Pose(mouth_open=0.80, mouth_from_audio=True, emotion_smile=0.88, emotion_pout=0.82, emotion_surprise=0.85),
            dpr=1.0,
            speaking=True,
        )
        self.assertEqual(
            _rgba_bytes(pure_open.copy(mouth_rect)),
            _rgba_bytes(mouth_only_open.copy(mouth_rect)),
            "睡衣在 mouth_open=0.80 时嘴部情绪通道必须彻底退让（零双嘴重影）",
        )
        for emo in ("happy", "sulky", "surprised"):
            with self.subTest(pajama_talking_emotion=emo):
                talk_emo = self.rig.render_daily(
                    512,
                    _pose_from_profile(emo, mouth_open=0.80, mouth_from_audio=True),
                    dpr=1.0,
                    speaking=True,
                )
                self.assertEqual(
                    _rgba_bytes(pure_open.copy(mouth_lip_rect)),
                    _rgba_bytes(talk_emo.copy(mouth_lip_rect)),
                    f"睡衣 {emo} 发声张嘴时嘴唇核心区存在双嘴重影",
                )
                self.assertGreater(
                    _diff_bytes(_rgba_bytes(pure_open.copy(brow_rect)), _rgba_bytes(talk_emo.copy(brow_rect))),
                    15,
                    f"睡衣 {emo} 发声张嘴时眉毛不应消隐",
                )
                self.assertGreater(
                    _diff_bytes(_rgba_bytes(pure_open.copy(cheek_rect)), _rgba_bytes(talk_emo.copy(cheek_rect))),
                    15,
                    f"睡衣 {emo} 发声张嘴时腮红不应消隐",
                )


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class PetSkinPipelineEmotionAndBudgetTests(unittest.TestCase):
    """验证 PetSkinPipeline.set_ai_emotion 转发、高帧率唤醒与 main.py <= 1500 行门禁。"""

    def test_skin_pipeline_set_ai_emotion_delegates_and_wakes_frame_rate(self):
        motion = MotionEngine(random.Random(31))
        scheduler = SimpleNamespace(boost=MagicMock(), note_activity=MagicMock())
        timer = object()
        refresh_mock = MagicMock()
        update_mock = MagicMock()
        fake_pet = SimpleNamespace(
            motion=motion,
            frame_scheduler=scheduler,
            timer=timer,
            _refresh_frame_rate=refresh_mock,
            update=update_mock,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=ROOT / "assets")
        self.assertFalse(pipeline.ai_emotion_active)

        resolved = pipeline.set_ai_emotion("curious", duration=3.5, intensity=0.9)
        self.assertEqual(resolved, "curious")
        self.assertTrue(pipeline.ai_emotion_active)
        self.assertTrue(motion.ai_emotion_active)
        scheduler.boost.assert_called_once()
        refresh_mock.assert_called_once()
        update_mock.assert_called_once()

        # 推进 0.5s 后确认 MotionEngine 产出对应 curious 通道
        for _ in range(30):
            pose = motion.update(1.0 / 60.0)
        self.assertAlmostEqual(pose.emotion_brow, 0.55 * 0.9, places=3)

        # 未知情绪安全回退 neutral 并平滑缓出
        self.assertEqual(pipeline.set_ai_emotion("unknown_mood"), "neutral")
        for _ in range(60):
            pose_end = motion.update(1.0 / 60.0)
        self.assertEqual(pose_end.emotion_brow, 0.0)
        self.assertFalse(pipeline.ai_emotion_active)

    def test_main_py_line_count_stays_within_1500_lines(self):
        lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 1500, f"main.py 行数超标: {len(lines)} > 1500")


if __name__ == "__main__":
    unittest.main()

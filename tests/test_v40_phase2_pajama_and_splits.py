"""MikuDesktop v4.0 Phase 2 (P2-B) 专项单元测试：
1. PajamaFocusPerformance（desk_tier=0..4、lamp_on 暖台灯、speaking/mouth_width/emotion_channels、companion_cue、quant_px、零背景渗漏）；
2. PajamaSleepTransition（1.8s 睡衣犯困入睡 / 1.4s 醒来过渡 / 0.45s 月影柔光幕布）与 PajamaNapPerformance（Q 版窝枕小憩、缺失优雅回退、呼吸/Zzz、夜月光影）；
3. PetSkinPipeline 睡衣进专注不闪回汉服 FocusPerformance、睡衣入睡不实例化汉服 SleepTransition、pajama_sleep_style 切换、0.35s 换肤柔光过渡；
4. system_sensors 睡衣 cpu_hot 温柔提醒不含“摇扇/团扇”且汉服保留原摇扇体验；
5. 双巨石拆解行数门禁（pajama_skin.py < 1200、tools/build_release.py < 1200）及全符号向后兼容。
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from miku_render.focus_desk_props import PROP_RECTS
from miku_render.pajama_focus import PajamaFocusPerformance
from miku_render.pajama_sleep import (
    PAJAMA_BEDTIME_SECONDS,
    PAJAMA_SLEEP_CURTAIN_SECONDS,
    PAJAMA_WAKE_SECONDS,
    PajamaNapPerformance,
    PajamaSleepTransition,
    draw_moon_curtain_blend,
)
from motion import AI_EMOTION_PROFILES, Pose
import pajama_skin
from pajama_skin import PajamaSkinRenderer
from pet_skin_pipeline import PetSkinPipeline, SKIN_SWITCH_GLOW_SECONDS, apply_resolved_skin
from render_effects import capture_contact_shadows, daylight_profile_for_time
from rig import PuppetRenderer
from system_sensors import (
    BatteryStatus,
    CPU_HOT_PAJAMA_LINES,
    SystemSensorMonitor,
    poll_controller_system_sensors,
)


def _rgba_buf(image: QImage) -> tuple[bytes, int, int, int]:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _diff_bytes(a: bytes, b: bytes) -> int:
    return sum(x != y for x, y in zip(a, b))


def _count_transparent_leaks(orig: QImage, modified: QImage) -> int:
    b0, w, h, bpl0 = _rgba_buf(orig)
    b1, w1, h1, bpl1 = _rgba_buf(modified)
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


class PajamaFocusPerformanceTests(unittest.TestCase):
    """验证 PajamaFocusPerformance 书桌摆件、暖台灯、口型/微表情、伴读节奏、quant_px 缓存与零背景渗漏。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.pajama = PajamaSkinRenderer(cls.assets)
        cls.focus = PajamaFocusPerformance(cls.assets, pajama_rig=cls.pajama.rig)

    @classmethod
    def tearDownClass(cls):
        cls.focus.clear_buffers()
        cls.pajama.close_clips()

    def test_desk_tiers_lamp_on_and_zero_transparent_leak(self):
        self.focus.clear_buffers()
        # 1) desk_tier=0..4 逐级解锁摆件，每个安全矩形区域均出现明显新增像素且无角点渗漏
        prev = self.focus.render(512, 1.0, dpr=1.0, desk_tier=0)
        self.assertFalse(prev.isNull())
        for cx, cy in ((2, 2), (509, 2), (2, 523), (509, 523)):
            self.assertEqual(prev.pixelColor(cx, cy).alpha(), 0)

        for tier in (1, 2, 3, 4):
            cur = self.focus.render(512, 1.0, dpr=1.0, desk_tier=tier)
            self.assertFalse(cur.isNull())
            pr = PROP_RECTS[tier]
            crop = QRect(int(pr.x()), int(pr.y()) + 5, int(pr.width()), int(pr.height()))
            diff = _diff_bytes(_rgba_buf(prev.copy(crop))[0], _rgba_buf(cur.copy(crop))[0])
            self.assertGreater(diff, 40, f"desk_tier={tier} 摆件未在安全区生效")
            prev = cur

        # 2) lamp_on=True 叠加 Screen 暖台灯光与灯罩外溢暖晕，四角与光晕椭圆外严格零透明渗漏
        base_hi = self.focus.render(340, 1.0, dpr=1.5, lamp_on=False, desk_tier=4)
        lamp_hi = self.focus.render(340, 1.0, dpr=1.5, lamp_on=True, desk_tier=4)
        self.assertFalse(lamp_hi.isNull())
        self.assertNotEqual(base_hi, lamp_hi)
        for cx, cy in ((2, 2), (lamp_hi.width() - 3, 2), (2, lamp_hi.height() - 3), (lamp_hi.width() - 3, lamp_hi.height() - 3)):
            self.assertEqual(lamp_hi.pixelColor(cx, cy).alpha(), 0)
        # 灯罩椭圆区域 (69, 311, rx=74, ry=53) 外严禁向透明背景渗漏
        scale_hi = (340.0 / 512.0) * 1.5
        outside_leaks = 0
        for y in range(0, lamp_hi.height(), 2):
            for x in range(0, lamp_hi.width(), 2):
                if base_hi.pixelColor(x, y).alpha() == 0 and lamp_hi.pixelColor(x, y).alpha() > 0:
                    lx = x / scale_hi
                    ly = (y / scale_hi) - 5.0
                    if ((lx - 69.0) / 78.0) ** 2 + ((ly - 311.0) / 57.0) ** 2 > 1.0:
                        outside_leaks += 1
        self.assertEqual(outside_leaks, 0, "lamp_on=True 不得在灯罩光晕椭圆外向透明背景渗漏")

    def test_speaking_mouth_width_emotions_companion_cue_break_and_quant_cache(self):
        self.focus.clear_buffers()
        night = daylight_profile_for_time(23.5)

        # 1) mouth_width (0.78 圆唇 vs 1.16 扁唇) 穿透缓存并在嘴部产生明显差异
        im_round = self.focus.render(
            512, 1.0, 1.0, speaking=True, mouth_open=0.80, mouth_width=0.78, quant_px=0.55,
        )
        im_wide = self.focus.render(
            512, 1.0, 1.0, speaking=True, mouth_open=0.80, mouth_width=1.16, quant_px=0.55,
        )
        self.assertIsNot(im_round, im_wide)
        mouth_rect = QRect(220, 195, 72, 48)
        self.assertGreater(
            _diff_bytes(_rgba_buf(im_round.copy(mouth_rect))[0], _rgba_buf(im_wide.copy(mouth_rect))[0]),
            30,
            "睡衣专注模式 mouth_width=0.78 vs 1.16 应在嘴部产生明显差异",
        )

        # 2) 6 通道 AI 微表情生效，叠加深夜光影后脸心无脏染且零背景渗漏
        shy = AI_EMOTION_PROFILES["shy"]
        emo = {k: shy[k] for k in ("blush", "smile", "brow", "eye_soft", "pout", "surprise")}
        im_plain = self.focus.render(512, 1.0, 1.0, quant_px=0.55)
        im_shy = self.focus.render(512, 1.0, 1.0, emotion_channels=emo, quant_px=0.55)
        self.assertIsNot(im_plain, im_shy)
        face_rect = QRect(185, 145, 142, 95)
        self.assertGreater(
            _diff_bytes(_rgba_buf(im_plain.copy(face_rect))[0], _rgba_buf(im_shy.copy(face_rect))[0]),
            60,
            "睡衣专注模式 6 通道微表情应清晰生效",
        )
        im_lit = self.focus.render(512, 1.0, 1.0, emotion_channels=emo, lighting_profile=night)
        with capture_contact_shadows():
            im_shy_nosh = self.focus.render(512, 1.0, 1.0, emotion_channels=emo, lighting_profile=None)
            im_lit_nosh = self.focus.render(512, 1.0, 1.0, emotion_channels=emo, lighting_profile=night)
        self.assertEqual(_count_transparent_leaks(im_shy_nosh, im_lit_nosh), 0, "睡衣专注叠加夜月光影不得渗漏透明背景")
        max_face_diff, cnt = _max_rgb_diff_in_rect(im_shy, im_lit, QRect(212, 165, 88, 56))
        self.assertGreater(cnt, 2000)
        self.assertLessEqual(max_face_diff, 3, f"睡衣专注叠加夜月光影误染脸心: max_diff={max_face_diff}")

        # 3) companion_cue (nod / page_turn) 与 on_break 均产生有效动态差异
        im_nod = self.focus.render(512, 1.0, 1.0, companion_cue=("nod", 0.5))
        im_turn = self.focus.render(512, 1.0, 1.0, companion_cue=("page_turn", 0.5))
        im_break = self.focus.render(512, 1.0, 1.0, on_break=True)
        self.assertNotEqual(im_plain, im_nod)
        self.assertNotEqual(im_plain, im_turn)
        self.assertNotEqual(im_plain, im_break)

        # 4) quant_px 静息帧缓存命中与 clear_buffers 回收
        self.focus.clear_buffers()
        f1 = self.focus.render(270, 1.000, 1.0, quant_px=0.8)
        f2 = self.focus.render(270, 1.001, 1.0, quant_px=0.8)
        self.assertIs(f1, f2, "极小时间步长下 quant_px 应命中静息帧缓存")
        f3 = self.focus.render(270, 1.001, 1.0, lamp_on=True, quant_px=0.8)
        self.assertIsNot(f1, f3, "切换 lamp_on 必须刷新静息帧缓存")
        self.focus.clear_buffers()
        self.assertEqual(self.focus._work_buffers, {})
        self.assertTrue(self.focus._last_image.isNull())


class PajamaSleepTransitionAndNapTests(unittest.TestCase):
    """验证 PajamaSleepTransition (1.8s/1.4s) 与 PajamaNapPerformance（窝枕小憩/回退/呼吸/光影）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.pajama = PajamaSkinRenderer(cls.assets)
        cls.trans = PajamaSleepTransition(cls.pajama.rig)
        cls.nap = PajamaNapPerformance(cls.assets)

    @classmethod
    def tearDownClass(cls):
        cls.trans.clear_buffers()
        cls.nap.clear_buffers()
        cls.pajama.close_clips()

    def test_pajama_sleep_transition_bedtime_and_wake_timings(self):
        self.assertAlmostEqual(PAJAMA_BEDTIME_SECONDS, 1.8, places=4)
        self.assertAlmostEqual(PAJAMA_WAKE_SECONDS, 1.4, places=4)
        self.assertAlmostEqual(PAJAMA_SLEEP_CURTAIN_SECONDS, 0.45, places=4)

        night = daylight_profile_for_time(23.5)
        bed_frames = [
            self.trans.render("bedtime", 270, t, dpr=1.0, lighting_profile=night)
            for t in (0.05, 0.72, 1.25, 1.75)
        ]
        for im in bed_frames:
            self.assertFalse(im.isNull())
            self.assertEqual(im.pixelColor(2, 2).alpha(), 0)
            self.assertEqual(im.pixelColor(267, 2).alpha(), 0)
        self.assertNotEqual(bed_frames[0], bed_frames[1])
        self.assertNotEqual(bed_frames[1], bed_frames[2])
        self.assertNotEqual(bed_frames[2], bed_frames[3])

        # 确认无光影与有夜月光影对比零背景渗漏（剥离随光照偏移的接地影后校验纯角色轮廓）
        with capture_contact_shadows():
            bed_plain = self.trans.render("bedtime", 270, 0.40, dpr=1.0, lighting_profile=None)
            bed_lit = self.trans.render("bedtime", 270, 0.40, dpr=1.0, lighting_profile=night)
        self.assertEqual(_count_transparent_leaks(bed_plain, bed_lit), 0)

        wake_frames = [
            self.trans.render("wake", 270, t, dpr=1.5)
            for t in (0.05, 0.65, 1.35)
        ]
        for im in wake_frames:
            self.assertFalse(im.isNull())
            self.assertEqual(im.pixelColor(2, 2).alpha(), 0)
        self.assertNotEqual(wake_frames[0], wake_frames[1])
        self.assertNotEqual(wake_frames[1], wake_frames[2])

        with self.assertRaises(ValueError):
            self.trans.render("invalid_kind", 270, 0.5)

        # 月影柔光幕布边界零拷贝与中点零角点渗漏
        self.assertIs(draw_moon_curtain_blend(bed_frames[0], wake_frames[0], 0.0), bed_frames[0])
        self.assertIs(draw_moon_curtain_blend(bed_frames[0], wake_frames[0], 1.0), wake_frames[0])
        mid = draw_moon_curtain_blend(bed_frames[-1], wake_frames[0], 0.5)
        self.assertFalse(mid.isNull())
        self.assertEqual(mid.pixelColor(2, 2).alpha(), 0)
        self.assertEqual(mid.pixelColor(267, 2).alpha(), 0)

    def test_pajama_nap_performance_availability_breathing_lighting_and_fallback(self):
        # 1) 真实资产可用；缺失或损坏资产返回 False
        self.assertTrue(PajamaNapPerformance.is_available(self.assets))
        with tempfile.TemporaryDirectory(prefix="miku_nap_missing_") as td:
            empty_assets = Path(td)
            self.assertFalse(PajamaNapPerformance.is_available(empty_assets))
            with self.assertRaises(ValueError):
                PajamaNapPerformance(empty_assets)
            bad = empty_assets / "skins" / "pajama" / "sleep_nap.webp"
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.write_bytes(b"")
            self.assertFalse(PajamaNapPerformance.is_available(empty_assets))

        # 2) 呼吸微起伏 + Zzz 漂浮在多时刻产生平滑帧差异，四角严格透明
        night = daylight_profile_for_time(23.5)
        self.nap.clear_buffers()
        f0 = self.nap.render(340, 0.0, dpr=1.5)
        f1 = self.nap.render(340, 1.2, dpr=1.5)
        f2 = self.nap.render(340, 2.6, dpr=1.5)
        for im in (f0, f1, f2):
            self.assertFalse(im.isNull())
            self.assertEqual(im.pixelColor(2, 2).alpha(), 0)
            self.assertEqual(im.pixelColor(im.width() - 3, 2).alpha(), 0)
        self.assertNotEqual(f0, f1)
        self.assertNotEqual(f1, f2)

        # 3) 夜月方向微光生效、避开脸心且零背景渗漏
        plain_512 = self.nap.render(512, 1.0, dpr=1.0, lighting_profile=None)
        lit_512 = self.nap.render(512, 1.0, dpr=1.0, lighting_profile=night)
        self.assertNotEqual(plain_512, lit_512)
        with capture_contact_shadows():
            plain_nosh = self.nap.render(512, 1.0, dpr=1.0, lighting_profile=None)
            lit_nosh = self.nap.render(512, 1.0, dpr=1.0, lighting_profile=night)
        self.assertEqual(_count_transparent_leaks(plain_nosh, lit_nosh), 0, "小憩叠加夜月光影不得渗漏背景")
        max_face_diff, cnt = _max_rgb_diff_in_rect(plain_512, lit_512, QRect(180, 255, 76, 54))
        self.assertGreater(cnt, 1500)
        self.assertLessEqual(max_face_diff, 3, f"窝枕小憩夜月光影误染睡颜: max_diff={max_face_diff}")

        # 4) quant_px 缓存命中与 clear_buffers 清理
        self.nap.clear_buffers()
        c1 = self.nap.render(270, 1.000, dpr=1.0, quant_px=0.8)
        c2 = self.nap.render(270, 1.002, dpr=1.0, quant_px=0.8)
        self.assertIs(c1, c2)
        self.nap.clear_buffers()
        self.assertTrue(self.nap._last_image.isNull())


class PipelineIntegrationAndSensorsTests(unittest.TestCase):
    """验证 PetSkinPipeline 睡衣分支、0.35s 换肤柔光与 system_sensors 过热零穿帮。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.kimono = PuppetRenderer(cls.assets)
        cls.pajama = PajamaSkinRenderer(cls.assets)

    @classmethod
    def tearDownClass(cls):
        cls.pajama.close_clips()

    def _make_stub_pet(self, *, is_pajama: bool, active_mode: str = "normal", settings: dict | None = None):
        prepare_spy = MagicMock(side_effect=AssertionError("睡衣专属分支不应回退调用汉服 prepare_activity"))
        ctrl = SimpleNamespace(
            store=SimpleNamespace(settings=dict(settings or {"daylight_lighting": True, "pajama_sleep_style": "q_nap"})),
            local_now=lambda: datetime(2026, 12, 1, 22, 30),
            active_mode=active_mode,
            transition_kind="",
            transition_start=0.0,
            activity_elapsed=lambda now: max(0.0, float(now) - 10.0),
            voice_until=0.0,
            pomodoro=SimpleNamespace(phase="focus", waiting=False),
            player=None,
            music=None,
            ambience=SimpleNamespace(umbrella=0.0),
            closing=False,
            animation_paused=False,
            qq_monitor=None,
            focus_desk_tier=2,
            focus_companion=None,
        )
        pet = SimpleNamespace(
            controller=ctrl,
            skin_key="pajama" if is_pajama else "kimono",
            is_pajama=is_pajama,
            renderer=self.kimono,
            base_renderer=self.kimono,
            pajama_renderer=self.pajama if is_pajama else None,
            comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=lambda: None),
            hand_fan=SimpleNamespace(lift=0.0, reset=lambda: None),
            weather_visible=lambda: True,
            width=lambda: 270,
            x=lambda: 0.0,
            world_x=0.0,
            phase=0.4,
            pose=Pose(),
            devicePixelRatioF=lambda: 1.0,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            motion=None,
            isVisible=lambda: True,
            pajama_action=None,
            pajama_action_started=0.0,
            pajama_action_until=0.0,
            pajama_exit_action=None,
            pajama_exit_started=0.0,
            pajama_exit_elapsed=0.0,
            dragging=False,
            carry_velocity=SimpleNamespace(x=lambda: 0.0),
            velocity=0.0,
            state="idle",
            sleep_gestures=None,
            activity_renderer=None,
            focus_lamp=False,
            frame_scheduler=SimpleNamespace(boost=MagicMock(), note_activity=MagicMock()),
            timer=object(),
            rendered=QImage(),
            update=MagicMock(),
            stop_pajama_action=MagicMock(),
            leave_edge=MagicMock(),
            interrupt_fufu=MagicMock(),
            interrupt_idle_choreography=MagicMock(),
            prepare_activity=prepare_spy,
        )
        return pet, ctrl, prepare_spy

    def test_pajama_focus_does_not_call_hanfu_focus_performance(self):
        pet, _, prepare_spy = self._make_stub_pet(is_pajama=True, active_mode="focus")
        pipe = PetSkinPipeline(pet, assets_dir=self.assets)
        frame = pipe.activity_frame(12.5)
        self.assertFalse(frame.isNull())
        self.assertIsInstance(pipe._pajama_focus_stage, PajamaFocusPerformance)
        prepare_spy.assert_not_called()

    def test_pajama_sleep_transition_uses_pajama_transition_not_hanfu(self):
        pet, ctrl, prepare_spy = self._make_stub_pet(is_pajama=True, active_mode="sleep")
        ctrl.transition_kind = "bedtime"
        ctrl.transition_start = 100.0
        pipe = PetSkinPipeline(pet, assets_dir=self.assets)

        with patch("sleep_transition.SleepTransition", side_effect=AssertionError("不应实例化汉服 SleepTransition")):
            # 1.8s 内：前期犯困骨骼 -> 末 0.45s 月影柔光幕布 -> 1.8s 后无缝切入 Q 版小憩
            f_early = pipe.activity_frame(100.8)
            f_curtain = pipe.activity_frame(101.6)
            f_after = pipe.activity_frame(102.5)
            self.assertFalse(f_early.isNull())
            self.assertFalse(f_curtain.isNull())
            self.assertFalse(f_after.isNull())
            self.assertIsNone(pet.sleep_gestures)
            self.assertIsInstance(pipe._pajama_sleep_transition, PajamaSleepTransition)
            self.assertIsInstance(pipe._pajama_nap_stage, PajamaNapPerformance)

            # 醒来过渡 1.4s 内同样绝不实例化汉服 SleepTransition
            ctrl.transition_kind = "wake"
            ctrl.transition_start = 200.0
            f_wake_curtain = pipe.activity_frame(200.2)
            f_wake_open = pipe.activity_frame(200.9)
            self.assertFalse(f_wake_curtain.isNull())
            self.assertFalse(f_wake_open.isNull())
        prepare_spy.assert_not_called()

    def test_pajama_sleep_style_switch_and_missing_nap_fallback(self):
        dummy_bed_img = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
        dummy_bed_img.fill(Qt.transparent)
        fallback_stage = SimpleNamespace(render=MagicMock(return_value=dummy_bed_img))

        pet, ctrl, _ = self._make_stub_pet(is_pajama=True, active_mode="sleep")
        pet.prepare_activity = MagicMock(return_value=fallback_stage)
        pipe = PetSkinPipeline(pet, assets_dir=self.assets)

        # 1) 默认 q_nap 且资产存在 -> 走 PajamaNapPerformance，不调用汉服床铺
        img_nap = pipe.activity_frame(12.0)
        self.assertFalse(img_nap.isNull())
        self.assertIsInstance(pipe._pajama_nap_stage, PajamaNapPerformance)
        pet.prepare_activity.assert_not_called()

        # 2) 用户切换为 illustration_bed -> 优雅回退至现有 SleepPerformance
        ctrl.store.settings["pajama_sleep_style"] = "illustration_bed"
        img_bed = pipe.activity_frame(13.0)
        self.assertIs(img_bed, dummy_bed_img)
        self.assertEqual(pet.prepare_activity.call_count, 1)

        # 3) q_nap 但 sleep_nap.webp 缺失 -> 同样优雅回退绝不报错
        ctrl.store.settings["pajama_sleep_style"] = "q_nap"
        with patch.object(PajamaNapPerformance, "is_available", return_value=False):
            img_fb = pipe.activity_frame(14.0)
            self.assertIs(img_fb, dummy_bed_img)
            self.assertEqual(pet.prepare_activity.call_count, 2)

    def test_skin_switch_035s_soft_glow_transition_and_zero_leak(self):
        self.assertAlmostEqual(SKIN_SWITCH_GLOW_SECONDS, 0.35, places=4)
        pet, _, _ = self._make_stub_pet(is_pajama=True, active_mode="normal")
        pipe = PetSkinPipeline(pet, assets_dir=self.assets)

        # 无过渡时直出原图
        base = pipe.daily_frame(50.0)
        self.assertFalse(base.isNull())

        # 触发 0.35s 换肤柔光
        pipe.trigger_skin_glow("pajama", now=60.0)
        mid_glow = pipe.daily_frame(60.175)
        after_glow = pipe.daily_frame(60.40)

        self.assertNotEqual(base, mid_glow, "换肤 0.35s 中段应叠加可见柔光过渡")
        self.assertEqual(_count_transparent_leaks(base, mid_glow), 0, "换肤柔光不得向透明背景渗漏")
        self.assertIsNone(pipe.skin_glow_progress(60.40), "0.35s 后换肤柔光应自动结束零残留")
        self.assertEqual(_diff_bytes(_rgba_buf(base)[0], _rgba_buf(after_glow)[0]), 0)

        # 通过 apply_resolved_skin 切换皮肤自动触发柔光
        pet.skin_pipeline = pipe
        pet.skin_key = "kimono"
        pet.set_skin = MagicMock(side_effect=lambda target: (setattr(pet, "skin_key", target) or target))
        ctrl = SimpleNamespace(
            pet=pet,
            panel=SimpleNamespace(set_avatar_pixmap=MagicMock()),
            action_picker=None,
            active_mode="normal",
        )
        pet.avatar_pixmap = MagicMock(return_value=None)
        apply_resolved_skin(ctrl, "pajama")
        self.assertIsNotNone(pipe._skin_glow_started)
        self.assertEqual(pipe._skin_glow_target, "pajama")

    def test_system_sensors_pajama_cpu_hot_no_fan_text_and_gentle_response(self):
        class _ConstCpu:
            def sample(self):
                return 92.0

        def _make_ctrl(is_pajama: bool):
            bubble = SimpleNamespace(say=MagicMock(), isVisible=lambda: False)
            pipeline = SimpleNamespace(set_ai_emotion=MagicMock())
            pet = SimpleNamespace(
                skin_key="pajama" if is_pajama else "kimono",
                is_pajama=is_pajama,
                pajama_renderer=object() if is_pajama else None,
                dragging=False,
                press=None,
                bubble=bubble,
                cpu_fan_until=0.0,
                state="happy",
                weather_visible=lambda: True,
                frame_scheduler=SimpleNamespace(boost=MagicMock()),
                timer=object(),
                skin_pipeline=pipeline,
            )
            ctrl = SimpleNamespace(
                closing=False,
                active_mode="normal",
                paused=False,
                manual_hidden=False,
                speech_suppressed=False,
                store=SimpleNamespace(settings={"system_sensors": True}),
                local_now=lambda: datetime(2026, 12, 1, 21, 0),
                ambience=SimpleNamespace(umbrella=0.0),
                pet=pet,
                play_ui_sfx=MagicMock(),
                system_sensors=SystemSensorMonitor(
                    battery_reader=lambda: BatteryStatus(False, True, None),
                    cpu_sampler=_ConstCpu(),
                ),
            )
            return ctrl, pet, bubble, pipeline

        # 1) 睡衣模式：不含“摇扇/团扇/扇风”，cpu_fan_until=0，温和表情 + 柔和提示音
        ctrl_pj, pet_pj, bubble_pj, pipe_pj = _make_ctrl(is_pajama=True)
        self.assertIsNone(poll_controller_system_sensors(ctrl_pj, 100.0))
        alert_pj = poll_controller_system_sensors(ctrl_pj, 130.0)
        self.assertIsNotNone(alert_pj)
        self.assertEqual(alert_pj.kind, "cpu_hot")
        self.assertEqual(alert_pj.fan_seconds, 0.0)
        self.assertEqual(pet_pj.cpu_fan_until, 0.0)
        self.assertIn(alert_pj.text, CPU_HOT_PAJAMA_LINES)
        for forbidden in ("摇扇", "团扇", "扇扇风", "扇点凉风"):
            self.assertNotIn(forbidden, alert_pj.text)
        bubble_pj.say.assert_called_once()
        self.assertEqual(bubble_pj.say.call_args.args[0], alert_pj.text)
        pipe_pj.set_ai_emotion.assert_called_once()
        self.assertEqual(pipe_pj.set_ai_emotion.call_args.args[0], "gentle")
        ctrl_pj.play_ui_sfx.assert_called_once_with("agenda_bell")

        # 2) 汉服模式：完整保留原摇扇体验
        ctrl_hf, pet_hf, bubble_hf, _ = _make_ctrl(is_pajama=False)
        self.assertIsNone(poll_controller_system_sensors(ctrl_hf, 100.0))
        alert_hf = poll_controller_system_sensors(ctrl_hf, 130.0)
        self.assertIsNotNone(alert_hf)
        self.assertEqual(alert_hf.kind, "cpu_hot")
        self.assertGreater(alert_hf.fan_seconds, 0.0)
        self.assertGreater(pet_hf.cpu_fan_until, 130.0)
        bubble_hf.say.assert_called_once()


class ModuleSplitsLineBudgetAndCompatTests(unittest.TestCase):
    """验证 pajama_skin.py 与 tools/build_release.py 行数门禁 (< 1200) 及 100% 向后兼容重导出。"""

    def test_line_budgets_strictly_under_1200(self):
        pajama_lines = len((ROOT / "pajama_skin.py").read_text(encoding="utf-8").splitlines())
        build_lines = len((ROOT / "tools" / "build_release.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(pajama_lines, 1200, f"pajama_skin.py 行数超限: {pajama_lines} >= 1200")
        self.assertLess(build_lines, 1200, f"tools/build_release.py 行数超限: {build_lines} >= 1200")

    def test_pajama_skin_and_build_release_reexports_and_hiddenimports(self):
        # 1) pajama_skin 全符号向后兼容
        for sym in (
            "PAJAMA_ACTIONS",
            "PAJAMA_ACTION_LABELS",
            "PAJAMA_MUSIC_ACTIONS",
            "SKINS",
            "PajamaSkinRenderer",
            "is_pajama_skin_available",
            "choose_pajama_action",
            "_CLIP_CALIBRATION",
            "_CLIP_PREWARM_WINDOW",
            "_CLIP_EXIT_PHASE_SPEED",
            "_LARGE_LAYOUT_DIFF_ACTIONS",
        ):
            self.assertTrue(hasattr(pajama_skin, sym), f"pajama_skin 缺少重导出符号: {sym}")

        # 2) tools/build_release.py 兼容顶层 import 与包路径 import
        import build_release
        from tools import build_release as pkg_build_release

        for mod in (build_release, pkg_build_release):
            for sym in (
                "VERSION",
                "OUT_ZIP",
                "CORE_ZIP",
                "DIST_APP_DIR",
                "BUILTIN_FONT_FILES",
                "REDUNDANT_INTERNAL_FILES",
                "OFFLINE_BAKE_MODULES",
                "EXCLUDED_MODULES",
                "RUNTIME_TOOLS",
                "STORE_EXTS",
                "PRIVACY_FORBIDDEN_PATTERNS",
                "build_privacy_patterns",
                "run_privacy_audit",
                "is_orphan_asset",
                "is_pajama_clips_addon_asset",
                "is_festival_idle_addon_asset",
                "is_core_excluded_asset",
                "collect_project_modules",
                "prune_internal_dlls",
                "write_sha256sums",
                "generate_file_manifest",
                "build_incremental_patch",
                "create_release_zip",
                "create_core_zip",
                "create_addon_zips",
                "markdown_to_pretty_html",
                "_sha256_file",
                "_strip_core_addons_in_place",
                "_verify_builtin_fonts_in_dist",
                "_verify_voice_pack_in_dist",
                "_resolve_smoke_pajama_clip",
            ):
                self.assertTrue(hasattr(mod, sym), f"build_release 缺少重导出符号: {sym}")

        # 3) 新拆分运行时渲染模块均已纳入 PyInstaller hiddenimports，且 sleep_nap.webp 不被孤儿/Core 过滤误删
        mods = build_release.collect_project_modules()
        for new_mod in (
            "miku_render.pajama_clips",
            "miku_render.pajama_focus",
            "miku_render.pajama_sleep",
        ):
            self.assertIn(new_mod, mods, f"collect_project_modules 漏收新渲染模块: {new_mod}")
        self.assertFalse(build_release.is_orphan_asset("skins/pajama/sleep_nap.webp"))
        self.assertFalse(build_release.is_core_excluded_asset("assets/skins/pajama/sleep_nap.webp"))


if __name__ == "__main__":
    unittest.main()

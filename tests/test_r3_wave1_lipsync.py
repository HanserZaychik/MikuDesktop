"""R3-Wave 1C 单元测试：全场景口型闭环、和服鼓腮网格缝修复、投喂防叠嘴与微音效错峰。"""
from __future__ import annotations

from dataclasses import replace
import math
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QObject, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from activity_art import ActivityRenderer
import desktop_shell
from desktop_shell import DesktopShell
from focus_performance import FocusPerformance
from motion import Pose
from pajama_skin import PajamaSkinRenderer
from pet_skin_pipeline import PetSkinPipeline
from rig import PuppetRenderer
from swing_art import SWING_PERIOD, SwingPerformance


def _rgba_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


class FocusAndActivityLipsyncTests(unittest.TestCase):
    """专注书桌说话闭嘴修复、缓存失效策略与 ActivityRenderer / PetSkinPipeline 透传测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)

    def test_focus_performance_speaking_opens_mouth_and_bypasses_static_cache(self):
        study = FocusPerformance(self.assets, puppet=self.puppet)
        # 选取自然语流包络波峰时刻（13.5 * t = pi/2 -> syllable=1.0）与波谷时刻（3*pi/2 -> syllable=0.0）
        t_peak = math.pi / 27.0
        t_valley = 3.0 * math.pi / 27.0
        mouth_region = QRect(185, 165, 140, 85)

        silent = study.render(512, t_peak, dpr=1.0, quant_px=0.45)
        talking_peak = study.render(512, t_peak, dpr=1.0, quant_px=0.45, speaking=True)
        self.assertIsNot(silent, talking_peak, "从静默切到说话态必须立即使缓存失效重绘")
        self.assertNotEqual(
            _rgba_bytes(silent.copy(mouth_region)),
            _rgba_bytes(talking_peak.copy(mouth_region)),
            "专注书桌说话波峰时刻嘴部区域应相对静默态明显变化",
        )

        # 说话期间连续推进到波谷，不得误命中上一帧缓存，且嘴部应自然回敛
        talking_valley = study.render(512, t_valley, dpr=1.0, quant_px=0.45, speaking=True)
        self.assertIsNot(talking_peak, talking_valley)
        self.assertNotEqual(
            _rgba_bytes(talking_peak.copy(mouth_region)),
            _rgba_bytes(talking_valley.copy(mouth_region)),
            "专注书桌说话波峰与波谷口型应呈现自然开合变化",
        )

        # 休息态（on_break=True）同样响应 speaking=True
        study.clear_buffers()
        break_silent = study.render(512, t_peak, dpr=1.0, on_break=True, speaking=False)
        break_talk = study.render(512, t_peak, dpr=1.0, on_break=True, speaking=True)
        self.assertNotEqual(_rgba_bytes(break_silent), _rgba_bytes(break_talk))

    def test_activity_renderer_and_skin_pipeline_forward_speaking_to_focus(self):
        art = ActivityRenderer(self.assets, puppet=self.puppet)
        stage = art.prepare("focus")
        with patch.object(stage, "render", wraps=stage.render) as spy_render:
            art.render("focus", 256, 1.0, 1.0, lamp_on=True, on_break=False, speaking=True)
            spy_render.assert_called_once_with(
                256, 1.0, 1.0, lamp_on=True, on_break=False, speaking=True,
            )

        # PetSkinPipeline.activity_frame 在 voice_until 生效或气泡说话可见时应透传 speaking=True
        captured = []

        class _FakeFocusStage:
            def render(self, size, elapsed, **kwargs):
                captured.append((size, elapsed, dict(kwargs)))
                return QImage(16, 16, QImage.Format_ARGB32_Premultiplied)

        fake_stage = _FakeFocusStage()
        fake_controller = SimpleNamespace(
            transition_kind="",
            active_mode="focus",
            activity_elapsed=lambda now: 2.5,
            local_now=lambda: SimpleNamespace(hour=20),
            pomodoro=SimpleNamespace(phase="focus", waiting=False),
            voice_until=15.0,
        )
        fake_pet = SimpleNamespace(
            controller=fake_controller,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            width=lambda: 270,
            devicePixelRatioF=lambda: 1.5,
            prepare_activity=lambda: fake_stage,
            focus_lamp=False,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=self.assets)

        pipeline.activity_frame(10.0, quant_px=0.45)
        self.assertTrue(captured[-1][2]["speaking"])
        self.assertEqual(captured[-1][2]["quant_px"], 0.45)

        fake_controller.voice_until = 0.0
        pipeline.activity_frame(10.0, quant_px=0.45)
        self.assertFalse(captured[-1][2]["speaking"])

        fake_pet.talk_until = 12.0
        fake_pet.bubble = SimpleNamespace(isVisible=lambda: True)
        pipeline.activity_frame(10.0)
        self.assertTrue(captured[-1][2]["speaking"])


class SwingAndPajamaLipsyncTests(unittest.TestCase):
    """荡秋千韵律开口与居家睡衣基础帧口型选择修复测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.swing = SwingPerformance(cls.assets)
        cls.pajama = PajamaSkinRenderer(cls.assets)

    def test_swing_speaking_opens_and_closes_rhythmically_when_pose_mouth_open_is_zero(self):
        # 找同一秋千帧附近的语流波峰与波谷时刻，Pose.mouth_open 保持默认 0.0
        base_cycle = round(SWING_PERIOD * 13.5 / (2.0 * math.pi)) * (2.0 * math.pi) / 13.5
        t_peak = base_cycle + math.pi / 27.0
        t_valley = base_cycle + 3.0 * math.pi / 27.0
        face_rect = QRect(174, 133, 164, 119)

        plain_peak = self.swing.render(512, t_peak, pose=Pose(), speaking=False)
        talk_peak = self.swing.render(512, t_peak, pose=Pose(), speaking=True)
        self.assertNotEqual(
            _rgba_bytes(plain_peak.copy(face_rect)),
            _rgba_bytes(talk_peak.copy(face_rect)),
            "荡秋千期间 Pose.mouth_open==0 且 speaking=True 在语流波峰应张嘴",
        )

        # pose=None 同样有效
        talk_peak_none_pose = self.swing.render(512, t_peak, pose=None, speaking=True)
        self.assertNotEqual(
            _rgba_bytes(plain_peak.copy(face_rect)),
            _rgba_bytes(talk_peak_none_pose.copy(face_rect)),
        )

        # 波谷时刻自然闭口，与静默态一致
        plain_valley = self.swing.render(512, t_valley, pose=Pose(), speaking=False)
        talk_valley = self.swing.render(512, t_valley, pose=Pose(), speaking=True)
        self.assertEqual(
            _rgba_bytes(plain_valley.copy(face_rect)),
            _rgba_bytes(talk_valley.copy(face_rect)),
            "荡秋千语流波谷时刻应自然闭口形成韵律开合",
        )

        # 鼓腮（pout）时不应强行叠加说话张嘴图层
        pout_silent = self.swing.render(512, t_peak, pose=Pose(irritation=0.8), speaking=False)
        pout_talk = self.swing.render(512, t_peak, pose=Pose(irritation=0.8), speaking=True)
        self.assertEqual(_rgba_bytes(pout_silent), _rgba_bytes(pout_talk))

    def test_pajama_choose_base_frame_fixes_mouth_open_and_rhythmic_speech(self):
        p = self.pajama
        t_peak = math.pi / 27.0
        t_valley = 3.0 * math.pi / 27.0

        # 1) 显式 mouth_open > 0.16（修复原 getattr(pose, "mouth", 0.0) 拼写 bug），即使在波谷也选 idle_talk
        self.assertIs(
            p._choose_base_frame(Pose(time=t_valley, mouth_open=0.4), speaking=True, state="idle"),
            p.base_frames["idle_talk"],
        )

        # 2) mouth_open == 0 时依赖自然语流包络在 idle_talk 与 idle_open 之间开合
        self.assertIs(
            p._choose_base_frame(Pose(time=t_peak, mouth_open=0.0), speaking=True, state="idle"),
            p.base_frames["idle_talk"],
        )
        self.assertIs(
            p._choose_base_frame(Pose(time=t_valley, mouth_open=0.0), speaking=True, state="idle"),
            p.base_frames["idle_open"],
        )

        # 3) touch_smile 优先级最高，始终返回 idle_happy
        self.assertIs(
            p._choose_base_frame(Pose(time=t_peak, touch_smile=0.6), speaking=True, state="idle"),
            p.base_frames["idle_happy"],
        )

        # 4) state == "happy" 且非 touch_smile：静默时为 idle_happy，说话时可见在 idle_talk / idle_happy 间张合
        self.assertIs(
            p._choose_base_frame(Pose(time=t_peak), speaking=False, state="happy"),
            p.base_frames["idle_happy"],
        )
        self.assertIs(
            p._choose_base_frame(Pose(time=t_peak), speaking=True, state="happy"),
            p.base_frames["idle_talk"],
        )
        self.assertIs(
            p._choose_base_frame(Pose(time=t_valley), speaking=True, state="happy"),
            p.base_frames["idle_happy"],
        )

        # 5) 静默眨眼仍正常返回 idle_blink
        self.assertIs(
            p._choose_base_frame(Pose(blink=0.8), speaking=False, state="idle"),
            p.base_frames["idle_blink"],
        )


class RigPuffSeamAndTastingOverlapTests(unittest.TestCase):
    """和服鼓腮三角网格缝修复与投喂咀嚼+说话防双嘴叠层测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(ROOT / "assets")

    def _mouth_image(self, pose: Pose, speaking: bool = False) -> QImage:
        rig = self.rig
        head = rig.parts["head_open"]
        u, v, _, _ = rig.mouth_bounds
        box = QRectF(-u * head.width(), -v * head.height(), head.width(), head.height())
        frame = rig.mouth_neutral.copy()
        with QPainter(frame) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            rig._paint_mouth(p, box, pose, speaking, pose.irritation)
        return frame

    def test_puffed_head_disables_antialiasing_during_warp_and_restores_for_cheek_glow(self):
        rig = self.rig
        head = rig.parts["head_open"]
        canvas = QImage(head.size(), QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)

        warp_aa_states = []
        orig_warp = rig._warp

        def _spy_warp(p, artwork, mapping, columns=5, rows=6):
            warp_aa_states.append(bool(p.testRenderHint(QPainter.Antialiasing)))
            return orig_warp(p, artwork, mapping, columns=columns, rows=rows)

        with QPainter(canvas) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            with patch.object(rig, "_warp", side_effect=_spy_warp):
                rig._puffed_head(p, QRectF(head.rect()), 1.0)
            after_aa = bool(p.testRenderHint(QPainter.Antialiasing))

        self.assertEqual(len(warp_aa_states), len(rig.pout_cheeks))
        self.assertTrue(all(aa is False for aa in warp_aa_states), "鼓腮网格 _warp 期间必须关闭 Antialiasing")
        self.assertTrue(after_aa, "_puffed_head 返回后必须恢复原有 Antialiasing 状态")

    def test_speaking_suppresses_tasting_double_mouth_and_recovers_on_pause(self):
        t_peak = math.pi / 27.0
        t_valley = 3.0 * math.pi / 27.0

        # 1) 开口说话波峰（mouth_level ~ 0.73）：tasting 叠层应完全衰减抑制，画面与纯说话口型一致（无双嘴抽搐）
        clean_talk = self._mouth_image(Pose(time=t_peak, touch_smile=0.9, tasting=0.0), speaking=True)
        tasting_talk = self._mouth_image(Pose(time=t_peak, touch_smile=0.9, tasting=1.0), speaking=True)
        self.assertEqual(
            _rgba_bytes(clean_talk),
            _rgba_bytes(tasting_talk),
            "说话张嘴波峰期间应抑制 tasting 咀嚼叠层，杜绝双嘴叠画抽搐",
        )

        # 2) 停口间隙（波谷 mouth_level == 0.0）：tasting 咀嚼叠层自然恢复
        clean_pause = self._mouth_image(Pose(time=t_valley, touch_smile=0.9, tasting=0.0), speaking=True)
        tasting_pause = self._mouth_image(Pose(time=t_valley, touch_smile=0.9, tasting=1.0), speaking=True)
        self.assertNotEqual(
            _rgba_bytes(clean_pause),
            _rgba_bytes(tasting_pause),
            "说话停口间隙应自然恢复咀嚼表现",
        )

        # 3) 不说话时 tasting 行为保持完全一致
        silent_chew = self._mouth_image(Pose(time=t_peak, touch_smile=0.9, mouth_open=0.3, tasting=1.0), speaking=False)
        silent_no_chew = self._mouth_image(Pose(time=t_peak, touch_smile=0.9, mouth_open=0.3, tasting=0.0), speaking=False)
        self.assertNotEqual(_rgba_bytes(silent_chew), _rgba_bytes(silent_no_chew))


class SfxVoiceStaggerTests(unittest.TestCase):
    """微音效与语音事件错峰（140ms）防同毫秒撞车及关闭安全边界测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_shell(self, *, sfx_result: bool):
        voice_calls: list[str] = []
        sfx_calls: list[str] = []

        class _FakeController(QObject):
            def __init__(self):
                super().__init__()
                self.closing = False
                self.active_mode = "normal"
                self.paused = False
                self.manual_hidden = False
                self.speech_suppressed = False
                self.delivery = SimpleNamespace(active=False)
                self.bridge = SimpleNamespace(busy=False)
                self.desktop_state = SimpleNamespace(note=MagicMock())
                self.pet = SimpleNamespace(
                    receive_comfort=MagicMock(return_value=True),
                    perform_action=MagicMock(),
                    start_petal_celebration=MagicMock(),
                    bubble=SimpleNamespace(say=MagicMock()),
                )

            def play_ui_sfx(self, kind):
                sfx_calls.append(kind)
                return sfx_result

            def play_voice_event(self, cat):
                voice_calls.append(cat)
                return True

        controller = _FakeController()
        self.addCleanup(controller.deleteLater)
        return DesktopShell(controller), controller, sfx_calls, voice_calls

    def test_give_ordinary_gift_staggers_voice_140ms_when_sfx_plays_and_respects_closing(self):
        shell, controller, sfx_calls, voice_calls = self._make_shell(sfx_result=True)
        scheduled: list[tuple[int, object]] = []

        def _capture_single_shot(delay, *args):
            cb = args[-1]
            scheduled.append((delay, cb))

        with patch.object(desktop_shell.QTimer, "singleShot", side_effect=_capture_single_shot):
            ok = shell.give_ordinary_gift("gift_candy")
        self.assertTrue(ok)
        self.assertEqual(sfx_calls, ["gift_ding"])
        self.assertEqual(voice_calls, [], "播放微音效后语音不应在同毫秒同步撞车触发")
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][0], 140)

        # 正常到期触发
        scheduled[0][1]()
        self.assertEqual(voice_calls, ["gift_candy"])

        # 若到期前应用已进入 closing，则静默放弃触发
        controller.closing = True
        scheduled[0][1]()
        self.assertEqual(voice_calls, ["gift_candy"])

    def test_give_ordinary_gift_plays_voice_immediately_when_sfx_not_played(self):
        shell, _, sfx_calls, voice_calls = self._make_shell(sfx_result=False)
        with patch.object(desktop_shell.QTimer, "singleShot") as spy_timer:
            ok = shell.give_ordinary_gift("gift_daifuku")
        self.assertTrue(ok)
        self.assertEqual(sfx_calls, ["gift_ding"])
        self.assertEqual(voice_calls, ["gift_daifuku"])
        spy_timer.assert_not_called()

    def test_daily_lot_great_staggers_voice_140ms_while_normal_lot_plays_immediately(self):
        shell, _, sfx_calls, voice_calls = self._make_shell(sfx_result=True)
        scheduled: list[tuple[int, object]] = []

        def _capture_single_shot(delay, *args):
            scheduled.append((delay, args[-1]))

        great_lot = SimpleNamespace(flower="山茶", rank="上上签", language="春风得意", accent="#d88a96")
        normal_lot = SimpleNamespace(flower="铃兰", rank="中吉", language="平安顺遂", accent="#7ba99a")

        with patch.object(desktop_shell.QTimer, "singleShot", side_effect=_capture_single_shot):
            shell.on_daily_lot_drawn({"lot": great_lot})
            self.assertEqual(sfx_calls, ["lot_great"])
            self.assertEqual(voice_calls, [], "上上签播星铃微音效后，语音应延后 140ms 错峰播放")
            self.assertEqual(len(scheduled), 1)
            self.assertEqual(scheduled[0][0], 140)
            scheduled[0][1]()
            self.assertEqual(voice_calls, ["daily_lot_great"])

            # 普通签不触发 lot_great 微音效，直接同步播报
            shell.on_daily_lot_drawn({"lot": normal_lot})
            self.assertEqual(voice_calls, ["daily_lot_great", "daily_lot_normal"])
            self.assertEqual(len(scheduled), 1)

    def test_real_qt_timer_fires_staggered_voice_event(self):
        shell, _, _, voice_calls = self._make_shell(sfx_result=True)
        self.assertTrue(shell.give_ordinary_gift("gift_leek"))
        self.assertEqual(voice_calls, [])
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and not voice_calls:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertEqual(voice_calls, ["gift_leek"])


if __name__ == "__main__":
    unittest.main()

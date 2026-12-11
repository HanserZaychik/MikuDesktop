"""MikuDesktop v3.2 Wave 3 (W3-A) 专项测试：
- B7-1：睡衣皮肤能力解锁 + supports_edge_swing 隔离汉服秋千 + 窗顶坐姿语音联动
- B7-2：零重绘睡衣膝铰链坐姿/晃脚与定制缩入侧边探头渲染、坐沿对齐与点击命中
- B7-3：边缘自主调度解耦 + 睡衣室内听雨/观雪暖心气泡去重、45min 冷却与不撑伞
- B8-1：9 套切片脚底 488.0±1.0px 实测对齐、0.18s smoothstep 交叉淡化与单层接触影、精修工具安全校验、唱歌 3 档调速契约
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for p in (str(ROOT), str(TOOLS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from edge_autonomy import EdgeAutonomySchedule
import main
from motion import Pose
import pajama_skin
from pajama_skin import PAJAMA_ACTIONS, PajamaSkinRenderer
import refine_pajama_clips as rpc
from render_effects import capture_contact_shadows, daylight_profile_for_time
import screen_edge
import skin_manifest as sm
from skin_manifest import SkinCapabilities, get_skin_capabilities, get_skin_spec
import window_sitting as ws


def _rgba_data(img: QImage) -> tuple[bytes, int, int, int]:
    rgba = img if img.format() == QImage.Format_RGBA8888 else img.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _max_alpha_in_rect(img: QImage, x0: int, y0: int, x1: int, y1: int) -> int:
    buf, w, h, bpl = _rgba_data(img)
    cx0, cy0 = max(0, x0), max(0, y0)
    cx1, cy1 = min(w, x1), min(h, y1)
    best = 0
    for y in range(cy0, cy1):
        row = buf[y * bpl + cx0 * 4 + 3 : y * bpl + cx1 * 4 + 3 : 4]
        if row:
            m = max(row)
            if m > best:
                best = m
    return best


class Wave3ManifestAndRefinerPureTests(unittest.TestCase):
    """能力开关隔离、清单同步与精修工具像素保护单元测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_supports_edge_swing_and_pajama_capabilities_manifest_parity(self):
        raw = json.loads((ROOT / "assets" / "skin_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(raw, sm._FALLBACK_MANIFEST_DATA, "磁盘 skin_manifest.json 必须与内置兜底表严格同步")

        # 默认 SkinCapabilities 向后兼容旧调用：supports_edge_swing 默认 True
        self.assertTrue(SkinCapabilities().supports_edge_swing)

        kimono_caps = get_skin_capabilities("kimono")
        pajama_caps = get_skin_capabilities("pajama")
        self.assertTrue(kimono_caps.supports_edge_dock)
        self.assertTrue(kimono_caps.supports_edge_swing)
        self.assertTrue(kimono_caps.supports_window_sitting)
        self.assertTrue(kimono_caps.supports_weather_props)

        self.assertTrue(pajama_caps.supports_edge_dock)
        self.assertTrue(pajama_caps.supports_window_sitting)
        self.assertFalse(pajama_caps.supports_edge_swing)
        self.assertFalse(pajama_caps.supports_weather_props)
        self.assertFalse(pajama_caps.supports_hand_fan)
        self.assertFalse(pajama_caps.supports_fufu)

    def test_refine_frame_preserves_alpha_and_untouched_edge_pixels(self):
        """校验 tools/refine_pajama_clips.py 仅作用于 alpha > 128 实心区，alpha <= 128 逐像素原样保留。"""
        img = QImage(64, 64, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        # 中心实心区 (alpha=255)，周边一圈抗锯齿半透明区 (alpha=96)，四角透明 (alpha=0)
        for y in range(10, 54):
            for x in range(10, 54):
                if 16 <= x < 48 and 16 <= y < 48:
                    img.setPixelColor(x, y, QColor(170, 180, 195, 255))
                else:
                    img.setPixelColor(x, y, QColor(120, 130, 140, 96))

        plan = rpc.compute_refinement_plan(
            {"lum": 182.0, "r": 170.0, "g": 180.0, "b": 195.0, "rb": -25.0, "sharp": 42.0},
            {"lum": 201.0, "r": 195.0, "g": 203.0, "b": 207.0, "rb": -12.0, "sharp": 18.6},
        )
        refined = rpc.refine_frame_image(img, plan)
        self.assertEqual(refined.size(), img.size())

        # 所有 alpha <= 128 的像素 (R, G, B, A) 必须 100% 一致
        for y in range(64):
            for x in range(64):
                c0 = img.pixelColor(x, y)
                c1 = refined.pixelColor(x, y)
                self.assertEqual(c1.alpha(), c0.alpha(), f"({x},{y}) Alpha 通道被改动")
                if c0.alpha() <= 128:
                    self.assertEqual(c1, c0, f"半透明/透明边缘 ({x},{y}) alpha={c0.alpha()} 不应被改动")

        # 实心中心应平滑提亮且色温略微暖化 (R 提升高于 B)
        c_mid0 = img.pixelColor(32, 32)
        c_mid1 = refined.pixelColor(32, 32)
        self.assertGreater(c_mid1.red(), c_mid0.red())
        self.assertGreater(c_mid1.green(), c_mid0.green())
        self.assertGreater(c_mid1.red() - c_mid1.blue(), c_mid0.red() - c_mid0.blue())


class Wave3PajamaEdgeAndSmoothRenderTests(unittest.TestCase):
    """睡衣零重绘坐姿/探头、9 切片脚底 488±1px 实测、0.18s 交叉淡化、单层影与唱歌 3 档契约测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.renderer = PajamaSkinRenderer(cls.assets)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "renderer", None) is not None:
            cls.renderer.close_clips()

    def setUp(self):
        self.renderer.reset_music_action()

    def test_pajama_render_edge_sit_knees_dangle_and_side_peek_alignment(self):
        r = self.renderer
        pose = Pose()
        dusk = daylight_profile_for_time(18.5)

        # 1) 窗顶/任务栏坐姿：非空、四角透明、坐沿 SEAT_Y=390 实心相连无断层、悬空小脚随 age/play 真实摆动
        sit_a = r.render_edge(512, pose, 1.0, "sit", 0.60, speaking=False, play=0.0, lighting_profile=dusk)
        sit_b = r.render_edge(512, pose, 1.0, "sit", 1.15, speaking=True, play=0.65, lighting_profile=dusk)
        self.assertFalse(sit_a.isNull())
        self.assertFalse(sit_b.isNull())
        self.assertNotEqual(sit_a, sit_b)
        for im in (sit_a, sit_b):
            self.assertEqual(im.pixelColor(2, 2).alpha(), 0)
            self.assertEqual(im.pixelColor(509, 2).alpha(), 0)
            # 膝铰链与衣摆交界区 (y = 385..410, 加 5px 顶边距为 390..415) 每行均须有实心腿/衣像素，绝不脱节断层
            for y in range(385, 420, 2):
                self.assertGreater(
                    _max_alpha_in_rect(im, 190, y + 5, 322, y + 6), 180,
                    f"睡衣坐姿膝铰链处 y={y} 出现脱节透明缝隙",
                )
            # 坐沿 SEAT_Y=390 以下存在清晰小脚像素 (y = 395..470)
            self.assertGreater(_max_alpha_in_rect(im, 190, 405, 325, 475), 200)
            # 脚底下方不存在站立大接触影 (y = 485..505)
            self.assertEqual(_max_alpha_in_rect(im, 150, 490, 362, 512), 0)

        # 验证小脚区域在相邻时刻确有动态变化
        feet_rect = QRect(185, 400, 145, 75)
        self.assertNotEqual(sit_a.copy(feet_rect), sit_b.copy(feet_rect))

        # 2) 左右侧边探头：定制缩入 (-248) 保证小半张脸优雅探出、紧贴屏边无空隙，且逆映射 head_hit 精准命中
        for side in ("left", "right"):
            peek_img = r.render_edge(270, pose, 1.5, side, 1.2, speaking=False, play=0.0, lighting_profile=dusk)
            self.assertFalse(peek_img.isNull())
            # 屏边处有实心像素（不露缝）
            edge_x0, edge_x1 = (0, 6) if side == "left" else (peek_img.width() - 6, peek_img.width())
            self.assertGreater(
                _max_alpha_in_rect(peek_img, edge_x0, 80, edge_x1, int(peek_img.height() * 0.72)),
                150,
                f"睡衣 {side} 侧边探头与屏边之间存在空隙",
            )
            # 查找可见探出区中的实心脸部像素，并校验 screen_edge.standing_point(..., PAJAMA_PEEK_INSET) -> head_hit 命中
            found_head = None
            for yy in range(35, 200, 5):
                for xx in range(0, 270, 4):
                    if r.hit_test(peek_img, xx, yy):
                        standing = screen_edge.standing_point(
                            side, 1.2, 270, QPointF(xx, yy), 0.0, peek_inset=screen_edge.PAJAMA_PEEK_INSET,
                        )
                        if r.head_hit(270, pose, standing.x(), standing.y()):
                            found_head = QPoint(xx, yy)
                            break
                if found_head is not None:
                    break
            self.assertIsNotNone(found_head, f"睡衣 {side} 侧边探头未能命中任何可点击脸部像素")
            if side == "left":
                self.assertLess(found_head.x(), int(270 * 0.35))
            else:
                self.assertGreater(found_head.x(), int(270 * 0.65))

            # 展开过渡 PeekUnfold 渲染非空
            unfold = screen_edge.PeekUnfold(side, QPointF(256.0, 170.0), 1.2, 10.0)
            unfold_img = r.render_edge(270, pose, 1.5, side, 0.12, unfolding=unfold, lighting_profile=dusk)
            self.assertFalse(unfold_img.isNull())

    def test_all_nine_clips_foot_anchor_converged_to_488_plus_minus_1px(self):
        """实测校验 9 套 24fps 切片渲染后的脚底中位 Y 坐标全部收敛至 488.0 ± 1.0px。"""
        r = self.renderer
        self.assertEqual(len(PAJAMA_ACTIONS), 9)
        spec = get_skin_spec("pajama")
        for act_key in sorted(PAJAMA_ACTIONS.keys()):
            self.assertIn(act_key, spec.actions)
            info = r.video_clip_info(act_key)
            self.assertIsNotNone(info, f"{act_key} 缺少 clip.zip")
            n = info["frames"]
            fps = info["fps"]
            # 采样 21 帧计算实际渲染到 512px 画布（去接触影）的脚底 Y 中位数
            ren_foots = []
            for i in range(21):
                idx = int(i * (n - 1) / 20)
                clip_frame = r.video_clip_frame(act_key, idx / fps + 0.001, loop=False, target_px=512)
                self.assertFalse(clip_frame.isNull())
                cp = r._clip_render_params(act_key, tx=0.0)
                cp["shadow"] = False
                ren = r._draw_canvas(512, 1.0, clip_frame, **cp, lighting_profile=None)
                m = rpc.measure_image_metrics(ren, y_offset=5, sample_step=4)
                ren_foots.append(m["foot_y"])
            ren_foots.sort()
            med_foot = ren_foots[len(ren_foots) // 2]
            self.assertGreaterEqual(
                med_foot, 487.0,
                f"{act_key} 脚底偏高悬空: median={med_foot:.1f}px (期望 488.0 ± 1.0px)",
            )
            self.assertLessEqual(
                med_foot, 489.0,
                f"{act_key} 脚底偏低裁切: median={med_foot:.1f}px (期望 488.0 ± 1.0px)",
            )

    def test_018s_smoothstep_crossfade_interpolation_and_single_layer_shadow(self):
        """验证 0.18s 进场与退场交叉淡化像素平滑插值、实心区不发虚，且接地接触影严格仅绘制 1 次。"""
        r = self.renderer
        pose = Pose()
        act = "mv_gaming"

        # 预热首帧避免首帧冷加载干扰
        _ = r.video_clip_frame(act, 0.09, loop=True, target_px=320)

        pure_rig = r.render_daily(270, pose, dpr=1.0, phase=1.0)
        pure_clip = r.render_daily(
            270, pose, dpr=1.0, phase=1.0,
            active_action=act, action_elapsed=0.25, action_remaining=7.5,
        )
        # 进场中点 (t = 0.09s -> smoothstep = 0.5)
        with capture_contact_shadows() as enter_shadows:
            _ = r.render_daily(
                270, pose, dpr=1.0, phase=1.0,
                active_action=act, action_elapsed=0.09, action_remaining=7.7,
            )
        self.assertEqual(len(enter_shadows), 1, f"进场交叉淡化接地影应仅绘制 1 次，实际={len(enter_shadows)}")

        mid_enter = r.render_daily(
            270, pose, dpr=1.0, phase=1.0,
            active_action=act, action_elapsed=0.09, action_remaining=7.7,
        )
        self.assertNotEqual(mid_enter, pure_rig)
        self.assertNotEqual(mid_enter, pure_clip)

        # 退场中点（自然退场 remaining=0.09s 与中断退场 exit_progress=0.5）均严格单层接触影且平滑过渡
        with capture_contact_shadows() as nat_exit_shadows:
            _ = r.render_daily(
                270, pose, dpr=1.0, phase=1.0,
                active_action=act, action_elapsed=7.70, action_remaining=0.09,
            )
        self.assertEqual(len(nat_exit_shadows), 1, "自然退场交叉淡化接地影应仅绘制 1 次")

        with capture_contact_shadows() as int_exit_shadows:
            _ = r.render_daily(
                270, pose, dpr=1.0, phase=1.0,
                active_action=None, exit_action=act, exit_progress=0.5, exit_elapsed=1.2,
            )
        self.assertEqual(len(int_exit_shadows), 1, "中断退场交叉淡化接地影应仅绘制 1 次")

        # 校验交叉淡化期间阴影带 Alpha 未叠黑（不超过单层骨骼影或切片影最大值 + 3）
        rig_shadow_a = _max_alpha_in_rect(pure_rig, 115, 256, 155, 268)
        clip_shadow_a = _max_alpha_in_rect(pure_clip, 115, 256, 155, 268)
        mid_shadow_a = _max_alpha_in_rect(mid_enter, 115, 256, 155, 268)
        self.assertGreater(mid_shadow_a, 20)
        self.assertLessEqual(
            mid_shadow_a, max(rig_shadow_a, clip_shadow_a) + 3,
            f"交叉淡化阴影出现双层叠黑: mid={mid_shadow_a} vs rig={rig_shadow_a}, clip={clip_shadow_a}",
        )

        # 校验重叠实心中心区域在 t=0.09s 时仍为高不透明度（CompositionMode_Plus 无发虚鬼影）
        mid_center_a = _max_alpha_in_rect(mid_enter, 120, 130, 150, 175)
        self.assertGreaterEqual(mid_center_a, 250, f"交叉淡化中点主体不应半透发虚: alpha={mid_center_a}")

        # 验证像素平滑单调插值：分别对比 t=0.045 / 0.09 / 0.135 与 pure_rig 的平均差异单调递增
        def _mean_abs_diff(a: QImage, b: QImage) -> float:
            ba, w, h, bpla = _rgba_data(a)
            bb, _, _, bplb = _rgba_data(b)
            tot = 0
            cnt = 0
            for y in range(20, h - 10, 4):
                for x in range(40, w - 40, 4):
                    oa = y * bpla + x * 4
                    ob = y * bplb + x * 4
                    tot += abs(ba[oa] - bb[ob]) + abs(ba[oa + 1] - bb[ob + 1]) + abs(ba[oa + 2] - bb[ob + 2])
                    cnt += 3
            return tot / max(1, cnt)

        f_25 = r.render_daily(270, pose, dpr=1.0, active_action=act, action_elapsed=0.045, action_remaining=7.75)
        f_50 = r.render_daily(270, pose, dpr=1.0, active_action=act, action_elapsed=0.090, action_remaining=7.70)
        f_75 = r.render_daily(270, pose, dpr=1.0, active_action=act, action_elapsed=0.135, action_remaining=7.66)
        d25 = _mean_abs_diff(pure_rig, f_25)
        d50 = _mean_abs_diff(pure_rig, f_50)
        d75 = _mean_abs_diff(pure_rig, f_75)
        self.assertLess(d25, d50)
        self.assertLess(d50, d75)

    def test_render_singing_three_tier_speed_and_chorus_dj_ballad_singing_crossfade(self):
        """验证 W3-B 预留的 render_singing 3 档调速 (0.80x / 1.0x / 1.18x) 与 chorus->dj / ballad->singing 平滑切换。"""
        # 1) 3 档精准速率比：同一音强下 ballad(0.80x) < groovy(1.00x) < chorus(1.18x)
        def _measure_phase_delta(tier: str) -> float:
            rr = PajamaSkinRenderer(self.assets)
            try:
                rr.pick_music_action(action_key="mv_singing")
                rr._smooth_sound = 0.6
                rr.render_singing(240, 0.0, dpr=1.0, sound_level=0.6, action_key="mv_singing", intensity_tier=tier, intensity=0.5)
                p0 = rr._sing_clip_phase
                for step in range(1, 31):
                    rr.render_singing(
                        240, step * 0.05, dpr=1.0, sound_level=0.6, action_key="mv_singing",
                        intensity_tier=tier, intensity=0.5,
                    )
                return rr._sing_clip_phase - p0
            finally:
                rr.close_clips()

        dp_ballad = _measure_phase_delta("ballad")
        dp_groovy = _measure_phase_delta("groovy")
        dp_chorus = _measure_phase_delta("chorus")
        self.assertAlmostEqual(dp_ballad / dp_groovy, 0.80, places=2)
        self.assertAlmostEqual(dp_chorus / dp_groovy, 1.18, places=2)

        # 2) 持续高能 chorus 自动平滑交叉淡化切入 mv_dj；回柔 ballad 平滑切回 mv_singing，且全程相位单调不倒放
        r = self.renderer
        r.pick_music_action(action_key="mv_singing")
        phases = []
        t = 0.0
        for _ in range(44):  # 2.2s 持续高能 chorus
            t += 0.05
            im = r.render_singing(240, t, dpr=1.0, sound_level=0.85, beat_pulse=0.4, intensity_tier="chorus", intensity=0.9)
            self.assertFalse(im.isNull())
            phases.append(r._sing_clip_phase)
        self.assertEqual(r._sing_visual_action, "mv_dj", "持续高能 chorus 应切入 mv_dj 律动")
        self.assertEqual(r.current_music_action(), "mv_singing", "曲目锁定主动作不应被破坏")

        for _ in range(34):  # 1.7s 持续抒情 ballad
            t += 0.05
            im = r.render_singing(240, t, dpr=1.0, sound_level=0.25, beat_pulse=0.0, intensity_tier="ballad", intensity=0.2)
            self.assertFalse(im.isNull())
            phases.append(r._sing_clip_phase)
        self.assertEqual(r._sing_visual_action, "mv_singing", "回柔 ballad 应切回 mv_singing")

        backwards = [i for i in range(1, len(phases)) if phases[i] < phases[i - 1] - 1e-9]
        self.assertEqual(backwards, [], f"3 档切换期间相位出现倒放: {backwards[:5]}")


class Wave3PajamaEdgeAndWeatherIntegrationTests(unittest.TestCase):
    """端到端集成测试：睡衣窗顶坐姿+语音、任务栏/侧边自主调度、秋千严格隔离、雨天听雨气泡去重与不撑伞。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.enterContext(patch.object(main.native, "idle_seconds", return_value=0))
        self.clock = self.enterContext(patch.object(main.time, "monotonic", return_value=4000.0))
        self.wall = [datetime(2026, 12, 8, 21, 0, 0)]
        temp = self.enterContext(tempfile.TemporaryDirectory(prefix="miku-v32-w3a-"))
        args = SimpleNamespace(data_dir=Path(temp), offline=True, smoke_test=True, show_panel=False)
        self.c = main.Controller(self.app, args, local_now=lambda: self.wall[0])
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.c.engine.set_settings(proactive=False)
        self.c.pet.next_pose = self.c.pet.next_move = float("inf")
        self.c.idle_schedule._next_check = float("inf")
        self.c.fufu_schedule._next_check = float("inf")
        self.primary = self.app.primaryScreen()
        self.screen_geo = self.primary.geometry()
        self.screen_name = self.primary.name()
        self.bar = QRect(self.screen_geo.x(), self.screen_geo.bottom() - 39, self.screen_geo.width(), 40)
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for w in (c.pet.bubble, c.pet, c.panel, c.menu):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def test_pajama_window_sitting_stops_action_triggers_voice_and_blocks_swing(self):
        c, pet = self.c, self.c.pet
        pet.show()
        self.app.processEvents()
        self.assertTrue(pet.is_pajama, "21:00 应默认穿着居家睡衣")

        # 1) 睡衣严格隔离汉服秋千：拖拽顶边与 begin_auto_edge("swing") 均必须拒绝
        top_ptr = QPoint(self.screen_geo.center().x(), self.screen_geo.top() + 1)
        pet.move(self.screen_geo.center().x() - pet.width() // 2, self.screen_geo.top() + 2)
        with patch.object(screen_edge, "taskbar_rect", return_value=self.bar), \
                patch.object(ws, "find_sit_target_at", return_value=None):
            self.assertFalse(pet.dock_at_release(top_ptr, self.clock.return_value))
            self.assertIsNone(pet.edge)
        self.assertFalse(pet.begin_auto_edge("swing", QPoint(200, 0), self.screen_name, self.clock.return_value))
        self.assertIsNone(pet.edge_glide)

        # 2) 先播 24fps 动作，再拖拽吸附到活动窗口标题栏 -> 立即停止 24fps 动作、落座渲染、联动 window_sit 语音且节流
        self.assertTrue(pet.start_pajama_action("mv_gaming", manual=True))
        self.assertEqual(pet.pajama_action, "mv_gaming")

        host_hwnd = 43210
        host_rect = QRect(self.screen_geo.left() + 160, self.screen_geo.top() + 240, 520, 340)
        target = ws.WindowSitTarget(host_hwnd, QRect(host_rect), self.screen_name)
        pet.move(host_rect.left() + 100, host_rect.top() - 140)
        with patch.object(screen_edge, "taskbar_rect", return_value=QRect()), \
                patch.object(ws, "find_sit_target_at", return_value=target), \
                patch.object(ws, "query_window_sit_rect", return_value=(QRect(host_rect), self.screen_name)), \
                patch.object(ws, "is_sit_spot_occluded", return_value=False), \
                patch.object(c, "play_voice_event", return_value=True) as mock_voice:
            docked = pet.dock_at_release(QPoint(host_rect.left() + 220, host_rect.top() + 2), self.clock.return_value)
            self.assertTrue(docked)
            self.assertIsNone(pet.pajama_action, "停靠窗顶前应立即停止睡衣 24fps 动作")
            self.assertIsNone(pet.pajama_exit_action)
            self.assertEqual(pet.edge.kind, "sit")
            self.assertEqual(pet.edge.target_hwnd, host_hwnd)
            mock_voice.assert_called_once_with("window_sit")

            # 推进几帧完成落座并验证 draw_edge 使用睡衣坐姿渲染非空帧
            for _ in range(12):
                self.clock.return_value += 0.05
                pet.animate()
            self.assertFalse(pet.rendered.isNull())
            expected_y = round(host_rect.top() - 5 - pet.width() * screen_edge.SEAT_Y / 512)
            self.assertEqual(pet.pos().y(), expected_y)

            # 坐姿期间抑制 24fps 自动动作调度
            c.idle_schedule._next_check = 0.0
            c.poll_idle_choreography(self.clock.return_value)
            self.assertIsNone(pet.pajama_action)

            # 冷却期内重复吸附窗顶不重复触发 window_sit 语音
            pet.leave_edge(restore_standing=False)
            self.clock.return_value += 2.0
            self.assertTrue(pet.dock_at_release(QPoint(host_rect.left() + 220, host_rect.top() + 2), self.clock.return_value))
            self.assertEqual(mock_voice.call_count, 1)

            # 超过节流间隔后再次吸附窗顶恢复触发
            pet.leave_edge(restore_standing=False)
            self.clock.return_value += 15.0
            self.assertTrue(pet.dock_at_release(QPoint(host_rect.left() + 220, host_rect.top() + 2), self.clock.return_value))
            self.assertEqual(mock_voice.call_count, 2)
            pet.leave_edge(restore_standing=True)

    def test_pajama_edge_autonomy_in_rain_skips_swing_and_indoor_weather_bubble_dedupe(self):
        c, pet = self.c, self.c.pet
        pet.show()
        self.app.processEvents()
        self.assertTrue(pet.is_pajama)

        # 1) 雨天条件下：睡衣室内听雨气泡弹出、绝不撑伞、联动 weather_rain_indoor、按 (date, weather_kind) 去重 + 45min 冷却
        pet.atmosphere = "rain"
        with patch.object(c.ambience, "effect", return_value="rain"), \
                patch.object(c, "play_voice_event", return_value=True) as mock_voice:
            ok1 = c.autonomy.poll_pajama_weather_bubble(self.clock.return_value)
            self.assertTrue(ok1)
            self.assertTrue(pet.bubble.isVisible())
            self.assertIn("雨", pet.bubble.label.text())
            self.assertEqual(c.ambience.umbrella, 0.0, "睡衣室内听雨绝不应撑伞")
            mock_voice.assert_called_once_with("weather_rain_indoor")

            # 同日同天气（rain / drizzle 同属 rain 族）即使气泡消失且过了 50 分钟也不重复
            pet.bubble.hide()
            self.clock.return_value += 50 * 60.0
            pet.atmosphere = "drizzle"
            self.assertFalse(c.autonomy.poll_pajama_weather_bubble(self.clock.return_value))

            # 同日切为下雪：若仍在 45 分钟冷却内被拦截
            self.clock.return_value -= 40 * 60.0  # 仅距上次 10 分钟
            pet.atmosphere = "snow"
            self.assertFalse(c.autonomy.poll_pajama_weather_bubble(self.clock.return_value))

            # 满 45 分钟冷却后，同日首次观雪正常触发
            self.clock.return_value += 46 * 60.0
            self.assertTrue(c.autonomy.poll_pajama_weather_bubble(self.clock.return_value))
            self.assertIn("雪", pet.bubble.label.text())
            self.assertEqual(mock_voice.call_count, 2)

            # 次日满冷却后雨天可再次触发
            pet.bubble.hide()
            self.wall[0] = self.wall[0] + timedelta(days=1)
            self.clock.return_value += 50 * 60.0
            pet.atmosphere = "rain"
            self.assertTrue(c.autonomy.poll_pajama_weather_bubble(self.clock.return_value))
            self.assertEqual(mock_voice.call_count, 3)

        # 2) 雨天条件下：睡衣依然允许自主边缘探索（坐任务栏/侧边探头），跳过秋千，且滑行过程不被雨天打断
        pet.bubble.hide()
        pet.atmosphere = "rain"
        c.store.settings["roam"] = True
        rng = Mock()
        rng.random.return_value = 0.01
        rng.uniform.return_value = 5.0
        rng.randint.return_value = 0
        seen_candidates = []

        def _pick(pool, weights, k=1):
            seen_candidates.append(list(pool))
            return [pool[0]]

        rng.choices.side_effect = _pick
        c.edge_schedule = EdgeAutonomySchedule(self.clock.return_value, rng)
        self.clock.return_value += EdgeAutonomySchedule.FIRST_AFTER + 2.0

        with patch.object(screen_edge, "taskbar_rect", return_value=self.bar), \
                patch.object(c.ambience, "effect", return_value="rain"):
            started = c.poll_edge_autonomy(self.clock.return_value)
            self.assertTrue(started, "睡衣态即使在雨天也应支持自主坐任务栏/侧边探头")
            self.assertTrue(seen_candidates)
            for pool in seen_candidates:
                self.assertNotIn("swing", pool, f"睡衣自主边缘候选绝不应包含汉服秋千: {pool}")
            self.assertIsNotNone(pet.edge_glide)
            self.assertNotEqual(pet.edge_glide.edge_kind, "swing")

            # 雨天滑行推进直至停靠，绝不因 sheltering_now 被取消
            for _ in range(30):
                self.clock.return_value += 0.05
                pet.animate()
                if pet.edge is not None:
                    break
            self.assertIsNotNone(pet.edge, "雨天不应中断睡衣边缘滑行")
            self.assertIn(pet.edge.kind, ("sit", "left", "right"))
            self.assertEqual(c.ambience.umbrella, 0.0)


if __name__ == "__main__":
    unittest.main()

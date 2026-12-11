"""v3.1 Wave 3A 专项单测：四时段非滤镜感昼夜光影、零背景渗漏、脸心零污染、动态接触影、场景让位与性能缓存。"""
from __future__ import annotations

from datetime import datetime
import importlib.util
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

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRect, QRectF, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from focus_performance import FocusPerformance
    from motion import Pose
    from pajama_skin import PajamaSkinRenderer
    from pet_skin_pipeline import PetSkinPipeline
    from render_effects import (
        DaylightProfile,
        apply_directional_rim_light,
        capture_contact_shadows,
        daylight_profile_for_time,
    )
    from rig import PuppetRenderer
    from sleep_performance import SLEEP_SECONDS, SleepPerformance


def _rgba_buf(image: QImage) -> tuple[bytes, int, int, int]:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _max_alpha_in_rect(image: QImage, x0: int, y0: int, x1: int, y1: int) -> int:
    buf, w, h, bpl = _rgba_buf(image)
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


def _count_transparent_leaks(orig: QImage, lit: QImage) -> int:
    """精确统计原图 alpha == 0 的全部像素中，叠加光影后 alpha > 0 的渗漏像素数。"""
    b0, w, h, bpl0 = _rgba_buf(orig)
    b1, w1, h1, bpl1 = _rgba_buf(lit)
    assert (w, h) == (w1, h1), f"尺寸不一致: {(w, h)} vs {(w1, h1)}"
    leaks = 0
    for y in range(h):
        a0 = b0[y * bpl0 + 3 : y * bpl0 + w * 4 : 4]
        a1 = b1[y * bpl1 + 3 : y * bpl1 + w * 4 : 4]
        if a0 != a1:
            for v0, v1 in zip(a0, a1):
                if v0 == 0 and v1 > 0:
                    leaks += 1
    return leaks


def _max_rgb_diff_in_rect(base: QImage, lit: QImage, rect: QRect, *, min_alpha: int = 220) -> tuple[int, int]:
    """返回指定实心区域内最大单通道 RGB 差值与参与统计的实心像素数。"""
    b0, w, h, bpl0 = _rgba_buf(base)
    b1, _, _, bpl1 = _rgba_buf(lit)
    x0, y0 = max(0, rect.left()), max(0, rect.top())
    x1, y1 = min(w, rect.right() + 1), min(h, rect.bottom() + 1)
    max_diff = 0
    count = 0
    for y in range(y0, y1):
        r0 = y * bpl0
        r1 = y * bpl1
        for x in range(x0, x1):
            o0 = r0 + x * 4
            o1 = r1 + x * 4
            if b0[o0 + 3] >= min_alpha:
                count += 1
                d = max(
                    abs(b1[o1] - b0[o0]),
                    abs(b1[o1 + 1] - b0[o0 + 1]),
                    abs(b1[o1 + 2] - b0[o0 + 2]),
                )
                if d > max_diff:
                    max_diff = d
    return max_diff, count


def _side_edge_delta_stats(base: QImage, lit: QImage, y0: int, y1: int, band_px: int = 4) -> dict[str, tuple[float, float, float, float]]:
    """沿主体左右外轮廓内侧 band_px 像素带，测量相对原图的 (ΔR, ΔG, ΔB, ΔLum) 均值。"""
    b0, w, h, bpl0 = _rgba_buf(base)
    b1, _, _, bpl1 = _rgba_buf(lit)
    left_sum = [0.0, 0.0, 0.0, 0.0]
    right_sum = [0.0, 0.0, 0.0, 0.0]
    left_cnt = 0
    right_cnt = 0
    for y in range(max(0, y0), min(h, y1)):
        r0 = y * bpl0
        r1 = y * bpl1
        alphas = b0[r0 + 3 : r0 + w * 4 : 4]
        lx = -1
        for x, a in enumerate(alphas):
            if a >= 200:
                lx = x
                break
        if lx < 0:
            continue
        rx = -1
        for x in range(w - 1, lx, -1):
            if alphas[x] >= 200:
                rx = x
                break
        if rx - lx < band_px * 3:
            continue
        for x in range(lx, min(w, lx + band_px)):
            o0 = r0 + x * 4
            o1 = r1 + x * 4
            if b0[o0 + 3] >= 200:
                dr = b1[o1] - b0[o0]
                dg = b1[o1 + 1] - b0[o0 + 1]
                db = b1[o1 + 2] - b0[o0 + 2]
                left_sum[0] += dr
                left_sum[1] += dg
                left_sum[2] += db
                left_sum[3] += 0.299 * dr + 0.587 * dg + 0.114 * db
                left_cnt += 1
        for x in range(max(0, rx - band_px + 1), rx + 1):
            o0 = r0 + x * 4
            o1 = r1 + x * 4
            if b0[o0 + 3] >= 200:
                dr = b1[o1] - b0[o0]
                dg = b1[o1 + 1] - b0[o0 + 1]
                db = b1[o1 + 2] - b0[o0 + 2]
                right_sum[0] += dr
                right_sum[1] += dg
                right_sum[2] += db
                right_sum[3] += 0.299 * dr + 0.587 * dg + 0.114 * db
                right_cnt += 1
    assert left_cnt > 20 and right_cnt > 20, f"轮廓采样点不足: left={left_cnt}, right={right_cnt}"
    return {
        "left": tuple(v / left_cnt for v in left_sum),
        "right": tuple(v / right_cnt for v in right_sum),
    }


def _whole_image_mean_lum_diff(base: QImage, lit: QImage) -> float:
    b0, w, h, bpl0 = _rgba_buf(base)
    b1, _, _, bpl1 = _rgba_buf(lit)
    total = 0.0
    cnt = 0
    for y in range(0, h, 2):
        r0 = y * bpl0
        r1 = y * bpl1
        for x in range(0, w, 2):
            o0 = r0 + x * 4
            o1 = r1 + x * 4
            if b0[o0 + 3] >= 200:
                dl = (
                    0.299 * (b1[o1] - b0[o0])
                    + 0.587 * (b1[o1 + 1] - b0[o0 + 1])
                    + 0.114 * (b1[o1 + 2] - b0[o0 + 2])
                )
                total += abs(dl)
                cnt += 1
    return total / max(1, cnt)


def _noop(*_args, **_kwargs):
    return None


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class DaylightProfileCurveTests(unittest.TestCase):
    """验证 10 分钟分桶、四时段锚点方向/色温、60 分钟 smoothstep 连续插值、关闭态与台灯让位。"""

    def test_ten_minute_bucketing_and_input_formats(self):
        p0 = daylight_profile_for_time(datetime(2026, 6, 1, 7, 0))
        p9 = daylight_profile_for_time(datetime(2026, 6, 1, 7, 9))
        p10 = daylight_profile_for_time(datetime(2026, 6, 1, 7, 10))
        p_float = daylight_profile_for_time(18.5)
        p_dt = daylight_profile_for_time(datetime(2026, 6, 1, 18, 34))

        self.assertEqual(p0.bucket, 42)
        self.assertEqual(p0, p9)
        self.assertEqual(p0.cache_key(), p9.cache_key())
        self.assertEqual(p10.bucket, 43)
        self.assertNotEqual(p0.cache_key(), p10.cache_key())
        self.assertEqual(p_float.bucket, 111)
        self.assertEqual(p_float, p_dt)
        self.assertEqual(daylight_profile_for_time(SimpleNamespace(hour=14)).period, "day")
        self.assertIsInstance(daylight_profile_for_time(None), DaylightProfile)

    def test_four_period_anchors_direction_color_and_restraint(self):
        dawn = daylight_profile_for_time(7.0)
        day = daylight_profile_for_time(13.0)
        dusk = daylight_profile_for_time(18.5)
        night = daylight_profile_for_time(23.5)

        self.assertEqual(dawn.period, "dawn")
        self.assertEqual(day.period, "day")
        self.assertEqual(dusk.period, "dusk")
        self.assertEqual(night.period, "night")

        # 方向性校验：清晨/深夜左上入射、午后顶光、傍晚高侧柔和暖夕阳（v4.2 D6-A 不再低斜横劈）
        self.assertLess(dawn.rim_dir_x, -0.70)
        self.assertLess(day.rim_dir_y, -0.90)
        self.assertGreater(dusk.rim_dir_x, 0.35)
        self.assertLess(dusk.rim_dir_y, -0.80)
        self.assertLess(night.rim_dir_x, -0.65)

        # 色温校验：清晨暖香槟桃金 / 午后清透象牙 / 傍晚暖琥珀金 / 深夜月华淡青
        self.assertGreater(dawn.rim_color[0], dawn.rim_color[2] + 50)
        self.assertGreaterEqual(min(day.rim_color), 240)
        self.assertGreater(dusk.rim_color[0], dusk.rim_color[2] + 100)
        self.assertGreater(night.rim_color[2], night.rim_color[0] + 40)

        # 影向物理一致：迎光反侧略微偏斜，午后居中紧凑，傍晚柔暖微左偏
        self.assertGreater(dawn.shadow_offset_x, 0.08)
        self.assertLess(abs(day.shadow_offset_x), 0.05)
        self.assertLess(dusk.shadow_offset_x, -0.05)
        self.assertGreater(dusk.shadow_scale_x, 1.03)
        self.assertGreater(night.shadow_offset_x, 0.06)
        self.assertGreater(night.night_ambient_glow, 0.0)
        self.assertLessEqual(night.night_ambient_glow, 0.10)

        # 全天 144 个 10 分钟分桶均保持克制范围 [0.10, 0.34] 与单位方向向量
        for b in range(144):
            prof = daylight_profile_for_time((b * 10) / 60.0)
            self.assertTrue(prof.enabled)
            self.assertGreaterEqual(prof.rim_opacity, 0.10)
            self.assertLessEqual(prof.rim_opacity, 0.34)
            self.assertAlmostEqual(math.hypot(prof.rim_dir_x, prof.rim_dir_y), 1.0, places=4)
            self.assertGreaterEqual(prof.shadow_opacity_mul, 0.88)
            self.assertLessEqual(prof.shadow_opacity_mul, 1.08)

    def test_sixty_minute_smoothstep_has_no_hourly_jumps_including_midnight(self):
        profiles = [daylight_profile_for_time((b * 10) / 60.0) for b in range(144)]
        for i in range(144):
            a = profiles[i]
            b = profiles[(i + 1) % 144]
            self.assertLess(abs(a.rim_opacity - b.rim_opacity), 0.06, f"分桶 {i}->{i+1} 不透明度突跳")
            self.assertLess(abs(a.shadow_offset_x - b.shadow_offset_x), 0.08, f"分桶 {i}->{i+1} 影心突跳")
            max_c = max(abs(x - y) for x, y in zip(a.rim_color, b.rim_color))
            # 60 分钟三次 smoothstep 中点单步最大斜率 = 0.2407 * Δcolor（116 * 0.2407 ≈ 28），远小于整点阶跃 116
            self.assertLessEqual(max_c, 30, f"分桶 {i}->{i+1} 色温突跳: {a.rim_color} -> {b.rim_color}")

        # 验证交界点（05:00 / 09:00 / 17:00 / 20:00）确实处于平滑过渡中段而非阶跃
        for boundary_h, prev_h, next_h in (
            (5.0, 4.0, 6.0),
            (9.0, 8.0, 10.0),
            (17.0, 16.0, 18.0),
            (20.0, 19.0, 21.0),
        ):
            p_prev = daylight_profile_for_time(prev_h)
            p_mid = daylight_profile_for_time(boundary_h)
            p_next = daylight_profile_for_time(next_h)
            lo_op = min(p_prev.rim_opacity, p_next.rim_opacity)
            hi_op = max(p_prev.rim_opacity, p_next.rim_opacity)
            if hi_op - lo_op > 0.02:
                self.assertGreater(p_mid.rim_opacity, lo_op + 0.005)
                self.assertLess(p_mid.rim_opacity, hi_op - 0.005)

    def test_disabled_profile_and_evening_lamp_yield(self):
        off_a = daylight_profile_for_time(18.5, enabled=False)
        off_b = daylight_profile_for_time(23.5, enabled=False)
        self.assertFalse(off_a.enabled)
        self.assertEqual(off_a.rim_opacity, 0.0)
        self.assertEqual(off_a.shadow_offset_x, 0.0)
        self.assertEqual(off_a.shadow_scale_x, 1.0)
        self.assertEqual(off_a.shadow_rgb, (26, 44, 40))
        self.assertEqual(off_a.shadow_opacity_mul, 1.0)
        self.assertEqual(off_a.cache_key(), off_b.cache_key())

        # 晚间台灯开启：自动停用冷月光，切为克制暖金侧光与暖褐影
        night_cool = daylight_profile_for_time(22.5, enabled=True, lamp_active=False)
        night_lamp = daylight_profile_for_time(22.5, enabled=True, lamp_active=True)
        self.assertGreater(night_cool.rim_color[2], night_cool.rim_color[0])  # 冷月光偏青蓝
        self.assertGreater(night_lamp.rim_color[0], night_lamp.rim_color[2] + 60)  # 台灯暖金偏暖
        self.assertLessEqual(night_lamp.rim_opacity, 0.14)
        self.assertEqual(night_lamp.night_ambient_glow, 0.0)
        self.assertGreater(night_lamp.shadow_rgb[0], night_lamp.shadow_rgb[2])
        self.assertNotEqual(night_cool.cache_key(), night_lamp.cache_key())


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class DaylightPixelRedlineTests(unittest.TestCase):
    """像素级量化验收：0px 透明渗漏、脸心 RGB 差 <= 2、四时段方向/色温可测且克制、底 3 行全透明、阴影核心 (35,120)。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.kimono = PuppetRenderer(cls.assets)
        cls.pajama = PajamaSkinRenderer(cls.assets)
        cls.profiles = {
            "dawn": daylight_profile_for_time(7.0),
            "day": daylight_profile_for_time(13.0),
            "dusk": daylight_profile_for_time(18.5),
            "night": daylight_profile_for_time(23.5),
        }

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "pajama", None) is not None:
            cls.pajama.close_clips()

    def test_zero_transparent_background_leakage_both_skins_and_hidpi(self):
        pose = Pose()
        work_bufs: dict = {}
        # 1) 直接在纯无阴影角色画布上测试 apply_directional_rim_light：原图 alpha == 0 处严格 0px 渗漏
        for size, dpr in ((270, 1.5), (512, 1.0)):
            with patch.object(self.kimono, "_contact_shadow", _noop):
                kimono_pure = self.kimono.render(size, pose, dpr=dpr, lighting_profile=None)
            with capture_contact_shadows():
                pajama_pure = self.pajama.rig.render_daily(size, pose, dpr=dpr)
            for skin_name, pure in (("kimono", kimono_pure), ("pajama", pajama_pure)):
                for period, prof in self.profiles.items():
                    with self.subTest(skin=skin_name, period=period, size=size, dpr=dpr):
                        lit = apply_directional_rim_light(pure, prof, work_buffers=work_bufs)
                        leaks = _count_transparent_leaks(pure, lit)
                        self.assertEqual(
                            leaks, 0,
                            f"{skin_name} {period} ({size}@{dpr}x) 透明背景渗漏 {leaks}px！",
                        )

        # 2) 完整渲染含接触影的四时段汉服与睡衣（含 24fps clip.zip），四角与顶边严格全透明
        for period, prof in self.profiles.items():
            for img_label, img in (
                ("kimono_hidpi", self.kimono.render(270, pose, dpr=1.5, lighting_profile=prof)),
                ("pajama_rig_hidpi", self.pajama.render_daily(270, pose, dpr=1.5, lighting_profile=prof)),
                (
                    "pajama_clip_hidpi",
                    self.pajama.render_daily(
                        270, pose, dpr=1.5, active_action="mv_pet_cat",
                        action_elapsed=0.60, action_remaining=6.5, lighting_profile=prof,
                    ),
                ),
            ):
                with self.subTest(period=period, target=img_label):
                    self.assertFalse(img.isNull())
                    for cx, cy in ((0, 0), (img.width() - 1, 0), (0, img.height() - 1), (img.width() - 1, img.height() - 1)):
                        self.assertEqual(img.pixelColor(cx, cy).alpha(), 0)

    def test_face_center_purity_zero_filter_veil_for_hanfu_and_pajama(self):
        pose = Pose()
        kimono_base = self.kimono.render(512, pose, dpr=1.0, lighting_profile=None)
        pajama_base = self.pajama.render_daily(512, pose, dpr=1.0, lighting_profile=None)
        # 512px 画布中眼/鼻/双颊/嘴核心实心区
        kimono_face = QRect(204, 150, 104, 72)
        pajama_face = QRect(212, 162, 88, 72)

        for period, prof in self.profiles.items():
            with self.subTest(skin="kimono", period=period):
                lit = self.kimono.render(512, pose, dpr=1.0, lighting_profile=prof)
                max_diff, cnt = _max_rgb_diff_in_rect(kimono_base, lit, kimono_face)
                self.assertGreater(cnt, 4000)
                self.assertLessEqual(max_diff, 2, f"汉服 {period} 脸部中心发生滤镜污染: max_rgb_diff={max_diff}")
                self.assertLess(_whole_image_mean_lum_diff(kimono_base, lit), 4.0, f"汉服 {period} 整体发亮过爆")

            with self.subTest(skin="pajama", period=period):
                lit = self.pajama.render_daily(512, pose, dpr=1.0, lighting_profile=prof)
                max_diff, cnt = _max_rgb_diff_in_rect(pajama_base, lit, pajama_face)
                self.assertGreater(cnt, 3500)
                self.assertLessEqual(max_diff, 2, f"睡衣 {period} 脸部中心发生滤镜污染: max_rgb_diff={max_diff}")
                self.assertLess(_whole_image_mean_lum_diff(pajama_base, lit), 4.0, f"睡衣 {period} 整体发亮过爆")

    def test_directional_rim_light_matches_light_side_and_color_temperature(self):
        pose = Pose()
        kimono_base = self.kimono.render(512, pose, dpr=1.0, lighting_profile=None)
        pajama_base = self.pajama.render_daily(512, pose, dpr=1.0, lighting_profile=None)

        for skin_name, render_fn, base_img in (
            ("kimono", lambda p: self.kimono.render(512, pose, dpr=1.0, lighting_profile=p), kimono_base),
            ("pajama", lambda p: self.pajama.render_daily(512, pose, dpr=1.0, lighting_profile=p), pajama_base),
        ):
            rendered = {k: render_fn(v) for k, v in self.profiles.items()}
            # 四时段成对均存在真实细腻视觉差异
            keys = ("dawn", "day", "dusk", "night")
            for i in range(len(keys)):
                for j in range(i + 1, len(keys)):
                    self.assertNotEqual(rendered[keys[i]], rendered[keys[j]], f"{skin_name} {keys[i]} vs {keys[j]} 无差异")

            # 清晨左上光：左侧轮廓提亮高于右侧，且暖金偏暖 (ΔR >= ΔB)
            dawn_st = _side_edge_delta_stats(base_img, rendered["dawn"], 90, 420)
            self.assertGreater(dawn_st["left"][3], 1.5, f"{skin_name} 清晨左边缘微光过弱: {dawn_st}")
            self.assertGreater(dawn_st["left"][3], dawn_st["right"][3] + 1.2, f"{skin_name} 清晨方向错误: {dawn_st}")
            self.assertGreaterEqual(dawn_st["left"][0], dawn_st["left"][2])

            # 傍晚高侧暖夕阳（v4.2 D6-A 柔光护墨线）：右侧轮廓提亮高于左侧，且暖琥珀金 (ΔR > ΔB)
            dusk_st = _side_edge_delta_stats(base_img, rendered["dusk"], 90, 420)
            self.assertGreater(dusk_st["right"][3], 0.85, f"{skin_name} 傍晚右边缘微光过弱: {dusk_st}")
            self.assertGreater(dusk_st["right"][3], dusk_st["left"][3] + 1.5, f"{skin_name} 傍晚方向错误: {dusk_st}")
            self.assertGreater(dusk_st["right"][0], dusk_st["right"][2] + 0.5)

            # 深夜左上月光（v4.2 收紧泛光与拖尾）：左侧轮廓提亮高于右侧，且相对清晨暖光明显偏冷青
            night_st = _side_edge_delta_stats(base_img, rendered["night"], 90, 420)
            self.assertGreater(night_st["left"][3], 1.5, f"{skin_name} 深夜左边缘月光过弱: {night_st}")
            self.assertGreater(night_st["left"][3], night_st["right"][3] + 1.2, f"{skin_name} 深夜方向错误: {night_st}")
            self.assertGreater(
                night_st["left"][2] - night_st["left"][0],
                dawn_st["left"][2] - dawn_st["left"][0] + 1.5,
                f"{skin_name} 深夜月光未较清晨暖光偏冷青: night={night_st['left']}, dawn={dawn_st['left']}",
            )

            # 午后顶光最克制：整体变化小于傍晚，最大化保留原画通透度
            day_lum = _whole_image_mean_lum_diff(base_img, rendered["day"])
            dusk_lum = _whole_image_mean_lum_diff(base_img, rendered["dusk"])
            self.assertLess(day_lum, dusk_lum)

    def test_contact_shadow_core_alpha_bottom_three_rows_and_dynamic_shift(self):
        pose = Pose()
        # 1) 四时段下最底 3 行严格全透明（汉服与睡衣在 270@1x / 270@1.5x / 512@1x 全覆盖）
        for period, prof in self.profiles.items():
            for size, dpr in ((270, 1.0), (270, 1.5), (512, 1.0)):
                for label, img in (
                    ("kimono", self.kimono.render(size, pose, dpr=dpr, lighting_profile=prof)),
                    ("pajama", self.pajama.render_daily(size, pose, dpr=dpr, lighting_profile=prof)),
                ):
                    with self.subTest(skin=label, period=period, size=size, dpr=dpr):
                        buf, w, h, bpl = _rgba_buf(img)
                        for y in range(h - 3, h):
                            row_a = buf[y * bpl + 3 : y * bpl + w * 4 : 4]
                            self.assertEqual(max(row_a), 0, f"{label} {period} ({size}@{dpr}x) 阴影触及底边第 y={y} 行")

        # 2) 纯阴影核验：贴地核心 Alpha 严格落在 (35, 120)，拎起 strictly == 0，且傍晚左偏暖褐、深夜右偏深靛
        with patch.multiple(self.kimono, _foot=_noop, _hair=_noop, _body=_noop, _head=_noop):
            sh_dawn = self.kimono.render(512, pose, dpr=1.0, lighting_profile=self.profiles["dawn"])
            sh_dusk = self.kimono.render(512, pose, dpr=1.0, lighting_profile=self.profiles["dusk"])
            sh_night = self.kimono.render(512, pose, dpr=1.0, lighting_profile=self.profiles["night"])
            sh_lifted = self.kimono.render(512, Pose(carry_mix=1.0), dpr=1.0, lighting_profile=self.profiles["dusk"])

        for name, sh in (("dawn", sh_dawn), ("dusk", sh_dusk), ("night", sh_night)):
            core_a = _max_alpha_in_rect(sh, 210, 480, 302, 496)
            self.assertGreater(core_a, 35, f"汉服 {name} 接触影过弱: {core_a}")
            self.assertLess(core_a, 120, f"汉服 {name} 接触影过黑: {core_a}")
        self.assertEqual(_max_alpha_in_rect(sh_lifted, 0, 440, 512, 526), 0)

        # 傍晚右侧斜阳 -> 影心左偏；清晨/深夜左侧来光 -> 影心右偏
        dusk_left = _max_alpha_in_rect(sh_dusk, 170, 484, 210, 492)
        night_left = _max_alpha_in_rect(sh_night, 170, 484, 210, 492)
        dusk_right = _max_alpha_in_rect(sh_dusk, 305, 484, 345, 492)
        night_right = _max_alpha_in_rect(sh_night, 305, 484, 345, 492)
        self.assertGreater(dusk_left, night_left)
        self.assertGreater(night_right, dusk_right)

        # 傍晚暖褐影 (R > B)，深夜深靛影 (B > R)
        c_dusk = sh_dusk.pixelColor(248, 488)
        c_night = sh_night.pixelColor(262, 488)
        self.assertGreater(c_dusk.red(), c_dusk.blue())
        self.assertGreater(c_night.blue(), c_night.red())


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class SceneIntegrationAndPerfTests(unittest.TestCase):
    """验证 FocusPerformance 台灯让位、SleepPerformance 柔和月光、PetSkinPipeline 透传与 Wave3C 钩子及性能缓存。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.kimono = PuppetRenderer(cls.assets)
        cls.pajama = PajamaSkinRenderer(cls.assets)
        cls.focus = FocusPerformance(cls.assets, puppet=cls.kimono)
        cls.sleep = SleepPerformance(cls.assets, puppet=cls.kimono)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "pajama", None) is not None:
            cls.pajama.close_clips()

    def test_focus_lamp_yields_cold_moonlight_and_sleep_preserves_calm_face_and_cache(self):
        night = daylight_profile_for_time(22.5)
        dawn = daylight_profile_for_time(7.0)

        # 1) 晚间书桌开启台灯：自动让位停用冷月光，脸部保持暖润 (R - B >= 14)，四角全透明
        self.focus.clear_buffers()
        f_lamp = self.focus.render(512, 1.0, 1.0, lamp_on=True, quant_px=0.55, lighting_profile=night)
        f_lamp_cached = self.focus.render(512, 1.0, 1.0, lamp_on=True, quant_px=0.55, lighting_profile=night)
        f_lamp_day = self.focus.render(512, 1.0, 1.0, lamp_on=False, quant_px=0.55, lighting_profile=dawn)
        self.assertIs(f_lamp, f_lamp_cached, "Focus 同分桶静息帧应命中缓存")
        self.assertIsNot(f_lamp, f_lamp_day)
        # 检验脸部暖色调与阴影暖褐
        rs = gs = bs = cnt = 0
        for y in range(145, 225):
            for x in range(200, 312):
                c = f_lamp.pixelColor(x, y)
                if c.alpha() >= 200:
                    rs += c.red()
                    gs += c.green()
                    bs += c.blue()
                    cnt += 1
        self.assertGreater(cnt, 2000)
        self.assertGreaterEqual((rs - bs) / cnt, 14.0, "晚间台灯下昼夜光影未向暖金台灯让位")
        self.assertGreaterEqual(f_lamp.pixelColor(256, 488).red(), f_lamp.pixelColor(256, 488).blue())
        for cx, cy in ((0, 0), (f_lamp.width() - 1, 0), (0, f_lamp.height() - 1), (f_lamp.width() - 1, f_lamp.height() - 1)):
            self.assertEqual(f_lamp.pixelColor(cx, cy).alpha(), 0)

        # 2) 睡眠模式：缓存键含 lighting_profile，且保持周期闭合与四角全透明
        self.sleep.clear_buffers()
        s_a = self.sleep.render(220, 0.0, 1.5, quant_px=0.65, lighting_profile=night)
        s_b = self.sleep.render(220, 0.0, 1.5, quant_px=0.65, lighting_profile=night)
        s_c = self.sleep.render(220, 0.0, 1.5, quant_px=0.65, lighting_profile=dawn)
        self.assertIs(s_a, s_b, "Sleep 同分桶静息帧应命中缓存")
        self.assertIsNot(s_a, s_c, "Sleep 切换昼夜分桶必须失效重绘")
        self.assertEqual(
            self.sleep.render(180, 0.0, 1.5, lighting_profile=night),
            self.sleep.render(180, SLEEP_SECONDS, 1.5, lighting_profile=night),
        )
        for cx, cy in ((0, 0), (s_a.width() - 1, 0), (0, s_a.height() - 1), (s_a.width() - 1, s_a.height() - 1)):
            self.assertEqual(s_a.pixelColor(cx, cy).alpha(), 0)

    def test_pipeline_resolves_lighting_falls_back_on_legacy_mock_and_supports_wave3c_cover_hook(self):
        settings = {"daylight_lighting": True, "music_beat_reactive": True}
        clock = [datetime(2026, 6, 1, 18, 30)]
        music = SimpleNamespace(local_cover_audio_sample=MagicMock(return_value=(0.76, 0.92)))
        controller = SimpleNamespace(
            store=SimpleNamespace(settings=settings),
            local_now=lambda: clock[0],
            active_mode="normal",
            transition_kind="",
            voice_until=0.0,
            ambience=SimpleNamespace(umbrella=0.0),
            closing=False,
            animation_paused=False,
            qq_monitor=None,
            music=music,
        )
        legacy_renderer = MagicMock()
        dummy_img = QImage(16, 16, QImage.Format_ARGB32_Premultiplied)
        dummy_img.fill(Qt.transparent)
        # 模拟不接受 lighting_profile 的旧版 Mock renderer
        legacy_renderer.render = MagicMock(side_effect=lambda sz, pose, dpr, speaking, ox: dummy_img)
        fake_pet = SimpleNamespace(
            controller=controller,
            is_pajama=False,
            renderer=legacy_renderer,
            comfort=SimpleNamespace(renderer=lambda r: r),
            hand_fan=SimpleNamespace(lift=0.0),
            weather_visible=lambda: False,
            width=lambda: 270,
            x=lambda: 0.0,
            world_x=0.0,
            pose=Pose(),
            devicePixelRatioF=lambda: 1.5,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            motion=None,
            isVisible=lambda: True,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=self.assets)

        prof_on = pipeline._resolve_lighting_profile()
        self.assertEqual(prof_on.period, "dusk")
        self.assertTrue(prof_on.enabled)

        settings["daylight_lighting"] = False
        prof_off = pipeline._resolve_lighting_profile()
        self.assertFalse(prof_off.enabled)
        self.assertEqual(prof_off.rim_opacity, 0.0)

        # 旧版不接 lighting_profile kwargs 的 Mock 渲染器平滑兼容不报错
        settings["daylight_lighting"] = True
        out = pipeline.daily_frame(1.0, quant_px=0.45)
        self.assertIs(out, dummy_img)

        # Wave 3C 预留 6 行钩子：优先消费 music.local_cover_audio_sample 并停用 WASAPI Loopback
        fake_meter = SimpleNamespace(running=True, available=True, stop=MagicMock())
        pipeline._beat_meter = fake_meter
        lv, bt = pipeline._sample_sing_audio(12.5)
        self.assertAlmostEqual(lv, 0.76, places=4)
        self.assertAlmostEqual(bt, 0.92, places=4)
        fake_meter.stop.assert_called_once()
        music.local_cover_audio_sample.assert_called_once_with(12.5)

    def test_rim_light_performance_and_bucket_cache_hits_and_main_budget(self):
        pose = Pose()
        dusk_a = daylight_profile_for_time(datetime(2026, 6, 1, 18, 30))
        dusk_same = daylight_profile_for_time(datetime(2026, 6, 1, 18, 38))
        dusk_next = daylight_profile_for_time(datetime(2026, 6, 1, 18, 40))

        # 1) 汉服脏帧缓存：同 10 分钟分桶 100% 命中，切分桶必失效重绘
        self.kimono.clear_buffers()
        f1 = self.kimono.render(270, pose, dpr=1.5, quant_px=0.45, lighting_profile=dusk_a)
        f2 = self.kimono.render(270, pose, dpr=1.5, quant_px=0.45, lighting_profile=dusk_same)
        f3 = self.kimono.render(270, pose, dpr=1.5, quant_px=0.45, lighting_profile=dusk_next)
        self.assertIs(f1, f2, "汉服同 10 分钟分桶静息帧应 100% 命中缓存")
        self.assertIsNot(f2, f3, "汉服跨 10 分钟分桶应失效并重绘")

        # 2) 睡衣 24fps 动画包画布缓存：同分桶命中，跨时段失效重绘
        self.pajama._last_canvas_key = None
        c1 = self.pajama.render_daily(
            270, pose, dpr=1.5, active_action="mv_pet_cat",
            action_elapsed=0.60, action_remaining=6.5, lighting_profile=dusk_a,
        )
        c2 = self.pajama.render_daily(
            270, pose, dpr=1.5, active_action="mv_pet_cat",
            action_elapsed=0.60, action_remaining=6.5, lighting_profile=dusk_same,
        )
        c3 = self.pajama.render_daily(
            270, pose, dpr=1.5, active_action="mv_pet_cat",
            action_elapsed=0.60, action_remaining=6.5, lighting_profile=daylight_profile_for_time(23.5),
        )
        self.assertIs(c1, c2, "睡衣 clip 同分桶复帧应 0.00ms 命中画布缓存")
        self.assertIsNot(c2, c3, "睡衣 clip 切换昼夜时段应失效重绘")

        # 3) 性能基准：150% HiDPI 单帧 apply_directional_rim_light 耗时严格 < 10ms
        with patch.object(self.kimono, "_contact_shadow", _noop):
            pure_hidpi = self.kimono.render(270, pose, dpr=1.5, lighting_profile=None)
        work_bufs: dict = {}
        apply_directional_rim_light(pure_hidpi, dusk_a, work_buffers=work_bufs)  # 预热缓冲
        rounds = 30
        t0 = time.perf_counter()
        for _ in range(rounds):
            apply_directional_rim_light(pure_hidpi, dusk_a, work_buffers=work_bufs)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / rounds
        self.assertLess(avg_ms, 10.0, f"apply_directional_rim_light 单帧耗时超标: {avg_ms:.2f}ms")

        # 4) main.py 行数守卫不受影响
        lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 1500, f"main.py 行数超标: {len(lines)} > 1500")


if __name__ == "__main__":
    unittest.main()

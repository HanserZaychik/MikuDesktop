# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 2-C 专项单元测试：
1. 书桌 4 阶摆件比例校准（60h 黑胶唱机面积严格 > 茶盏/笔筒/多肉）、黑胶盘面活态对齐与零 brass_lamp 孤儿引用；
2. 左侧台灯 (69, 311) 统一暖边缘光 + 向右拉伸接触投影 + 昼夜自适应光影，严格 SourceAtop 零透明渗漏；
3. 冬装专注书桌 1.8s 翻页彻底去闪变（上衣/毛领/琵琶袖 0 像素闪回春装，书页平滑翻动）+ draw_neck_collar_ao 钩子；
4. 居家睡衣伏案夜读（reader_pajama.webp 前景双袖/黑猫口袋、armless=True 零垂手露边、翻页弧效、Screen + 灯罩双层 SourceOver 暖光晕及缺图优雅回退）。
"""
from __future__ import annotations

from copy import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from focus_performance import FIRST_TURN, FocusPerformance
from miku_render import focus_desk_props
from miku_render.pajama_focus import PajamaFocusPerformance
from pajama_skin import PajamaSkinRenderer
from render_effects import daylight_profile_for_time
from rig import PuppetRenderer


def _rgba_buf(image: QImage) -> tuple[bytes, int, int, int]:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _diff_bytes(a: bytes, b: bytes) -> int:
    return sum(x != y for x, y in zip(a, b, strict=False))


def _count_transparent_leaks(orig: QImage, modified: QImage) -> int:
    b0, w, h, bpl0 = _rgba_buf(orig)
    b1, w1, h1, bpl1 = _rgba_buf(modified)
    assert (w, h) == (w1, h1)
    leaks = 0
    for y in range(h):
        a0 = b0[y * bpl0 + 3 : y * bpl0 + w * 4 : 4]
        a1 = b1[y * bpl1 + 3 : y * bpl1 + w * 4 : 4]
        if a0 != a1:
            for v0, v1 in zip(a0, a1, strict=False):
                if v0 == 0 and v1 > 0:
                    leaks += 1
    return leaks


def _count_opaque_pixels(image: QImage, *, alpha_threshold: int = 20) -> int:
    buf, w, h, bpl = _rgba_buf(image)
    total = 0
    for y in range(h):
        row_a = buf[y * bpl + 3 : y * bpl + w * 4 : 4]
        total += sum(1 for a in row_a if a > alpha_threshold)
    return total


def _mean_luma_in_rect(image: QImage, rect: QRect) -> float:
    buf, w, h, bpl = _rgba_buf(image)
    x0, y0 = max(0, rect.left()), max(0, rect.top())
    x1, y1 = min(w, rect.right() + 1), min(h, rect.bottom() + 1)
    acc = 0.0
    cnt = 0
    for y in range(y0, y1):
        row = y * bpl
        for x in range(x0, x1):
            off = row + x * 4
            if buf[off + 3] > 32:
                acc += 0.299 * buf[off] + 0.587 * buf[off + 1] + 0.114 * buf[off + 2]
                cnt += 1
    return acc / max(1, cnt)


class DeskPropsScaleAndLampLightingTests(unittest.TestCase):
    """验证 4 阶书桌摆件比例校准、黑胶旋转盘面坐标对齐、左侧台灯投影右移与 SourceAtop 零外溢。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.study = FocusPerformance(cls.assets, cls.puppet)

    def setUp(self):
        focus_desk_props.clear_cache()
        self.study.clear_buffers()

    def test_vinyl_area_strictly_larger_than_teacup_pen_and_succulent_and_no_brass_lamp(self):
        # 1) 确认孤儿资产 brass_lamp.webp 已删除且源码零引用
        self.assertFalse((self.assets / "focus-study" / "props" / "brass_lamp.webp").exists())
        for rel in ("miku_render/focus_desk_props.py", "focus_performance.py", "miku_render/pajama_focus.py"):
            self.assertNotIn("brass_lamp", (ROOT / rel).read_text(encoding="utf-8"))

        # 2) 实测 4 枚摆件在 512×512 逻辑画布上的实际非透明渲染像素面积
        areas: dict[str, int] = {}
        for tier, key in focus_desk_props.TIER_TO_PROP_KEY.items():
            art = focus_desk_props._load_prop_artwork(key)
            self.assertIsNotNone(art, f"缺少摆件水彩资产: {key}")
            rect = focus_desk_props.PROP_RECTS[tier]
            dst = focus_desk_props._prop_draw_rect(rect, art)
            canvas = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.transparent)
            with QPainter(canvas) as p:
                p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                p.drawImage(dst, art)
            areas[key] = _count_opaque_pixels(canvas, alpha_threshold=20)

        self.assertGreater(areas["vinyl_player"], areas["tea_cup"] * 2.5, f"黑胶面积应远大于茶盏: {areas}")
        self.assertGreater(areas["vinyl_player"], areas["pen_holder"] * 2.0, f"黑胶面积应远大于笔筒: {areas}")
        self.assertGreater(areas["vinyl_player"], areas["succulent"] * 2.5, f"黑胶面积应远大于多肉: {areas}")

        # 3) 黑胶盘面旋转高光中心精准落于新 PROP_RECTS[4] 内部，且不侵入书本或相邻多肉
        disc_rect, origin = focus_desk_props._vinyl_disc_geometry()
        vinyl_rect = focus_desk_props.PROP_RECTS[4]
        self.assertTrue(vinyl_rect.contains(origin), f"黑胶圆心 {origin} 越出 {vinyl_rect}")
        self.assertTrue(vinyl_rect.contains(disc_rect.center()))
        self.assertFalse(vinyl_rect.intersects(focus_desk_props.PROP_RECTS[3]))

    def test_lamp_on_shifts_prop_shadows_rightward_and_zero_transparent_leak(self):
        # 1) 开灯前后透明摆件层缓存键严格隔离
        layer_off = focus_desk_props.get_focus_desk_props_layer(4, 1.0, lamp_on=False)
        layer_on = focus_desk_props.get_focus_desk_props_layer(4, 1.0, lamp_on=True)
        dusk = daylight_profile_for_time(18.5)
        layer_dusk = focus_desk_props.get_focus_desk_props_layer(4, 1.0, lamp_on=False, lighting_profile=dusk)
        self.assertIsNotNone(layer_off)
        self.assertIsNotNone(layer_on)
        self.assertIsNotNone(layer_dusk)
        img_off, strip_rect = layer_off
        img_on, _ = layer_on
        img_dusk, _ = layer_dusk
        self.assertNotEqual(img_off, img_on)
        self.assertNotEqual(img_off, img_dusk)

        # 2) 每枚摆件的底部接触投影在 lamp_on=True 时加权质心严格向右偏移
        for tier, key in focus_desk_props.TIER_TO_PROP_KEY.items():
            sc = focus_desk_props._PROP_SHADOW_CLIPS[tier]
            x0 = max(0, int(sc.left() - strip_rect.left()))
            y0 = max(0, int(sc.top() - strip_rect.top()))
            x1 = min(img_off.width(), int(sc.right() - strip_rect.left()))
            y1 = min(img_off.height(), int(sc.bottom() - strip_rect.top()))

            def _shadow_centroid_x(im: QImage) -> float:
                tot = 0.0
                wx = 0.0
                for yy in range(y0, y1):
                    for xx in range(x0, x1):
                        a = im.pixelColor(xx, yy).alpha()
                        if a > 3:
                            tot += a
                            wx += a * (xx + strip_rect.left())
                return wx / max(1.0, tot)

            c_off = _shadow_centroid_x(img_off)
            c_on = _shadow_centroid_x(img_on)
            self.assertGreater(
                c_on,
                c_off + 0.15,
                f"{key} 开灯后投影质心未向右偏移: off={c_off:.2f}, on={c_on:.2f}",
            )

        # 3) _shade_prop_image 在 lamp_on=True / 昼夜模式下均严格 SourceAtop 零透明渗漏，且左侧受光亮于右侧背光
        for tier, key in focus_desk_props.TIER_TO_PROP_KEY.items():
            art = focus_desk_props._load_prop_artwork(key)
            rect = focus_desk_props.PROP_RECTS[tier]
            dst = focus_desk_props._prop_draw_rect(rect, art)
            base_scaled = QImage(
                max(8, int(round(dst.width() * 2.0))),
                max(8, int(round(dst.height() * 2.0))),
                QImage.Format_ARGB32_Premultiplied,
            )
            base_scaled.fill(Qt.transparent)
            with QPainter(base_scaled) as bp:
                bp.setRenderHint(QPainter.SmoothPixmapTransform, True)
                bp.drawImage(QRectF(0.0, 0.0, float(base_scaled.width()), float(base_scaled.height())), art)

            lit_lamp = focus_desk_props._shade_prop_image(art, rect, 2.0, lamp_on=True)
            lit_night = focus_desk_props._shade_prop_image(
                art, rect, 2.0, lamp_on=False, lighting_profile=daylight_profile_for_time(23.5)
            )
            ref_size = lit_lamp.size()
            ref_img = QImage(ref_size, QImage.Format_ARGB32_Premultiplied)
            ref_img.fill(Qt.transparent)
            with QPainter(ref_img) as rp:
                rp.setRenderHint(QPainter.SmoothPixmapTransform, True)
                rp.drawImage(QRectF(0.0, 0.0, float(ref_size.width()), float(ref_size.height())), art)

            self.assertEqual(_count_transparent_leaks(ref_img, lit_lamp), 0, f"{key} 开灯边缘光渗漏透明背景")
            self.assertEqual(_count_transparent_leaks(ref_img, lit_night), 0, f"{key} 深夜边缘光渗漏透明背景")

            half_w = ref_size.width() // 2
            left_delta = _mean_luma_in_rect(lit_lamp, QRect(0, 0, half_w, ref_size.height())) - _mean_luma_in_rect(
                ref_img, QRect(0, 0, half_w, ref_size.height())
            )
            right_delta = _mean_luma_in_rect(
                lit_lamp, QRect(half_w, 0, ref_size.width() - half_w, ref_size.height())
            ) - _mean_luma_in_rect(ref_img, QRect(half_w, 0, ref_size.width() - half_w, ref_size.height()))
            self.assertGreater(left_delta, right_delta + 1.5, f"{key} 左侧受光增量应明显高于右侧背光压暗")

        # 4) 开灯摆件层叠绘于书桌桌面之上严格零溢漏出透明空气
        desk_only = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        desk_only.fill(Qt.transparent)
        with QPainter(desk_only) as dp:
            self.study._table(dp)
        desk_with_lamp_props = desk_only.copy()
        with QPainter(desk_with_lamp_props) as dp:
            focus_desk_props.paint_focus_desk_props(dp, 4, scale=1.0, lamp_on=True)
        self.assertEqual(_count_transparent_leaks(desk_only, desk_with_lamp_props), 0, "开灯摆件与投影不得溢漏到桌面外透明区")


class WinterFocusPageTurnAndNeckAoTests(unittest.TestCase):
    """验证明制冬装 1.8s 翻页彻底去闪变、书页平滑翻动及 draw_neck_collar_ao 钩子。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.base_puppet = PuppetRenderer(cls.assets)
        cls.winter_reader = QImage(str(cls.assets / "skins" / "winter_hanfu" / "reader_winter.webp"))
        cls.winter_acc = QImage(str(cls.assets / "skins" / "winter_hanfu" / "head_accessory.webp"))

    def test_winter_page_turn_zero_spring_garment_flash_and_book_turns(self):
        winter_puppet = copy(self.base_puppet)
        winter_puppet.parts = dict(self.base_puppet.parts, head_accessory=self.winter_acc)
        winter_puppet.reader_image = self.winter_reader
        winter_study = FocusPerformance(self.assets, puppet=winter_puppet)
        self.addCleanup(winter_study.clear_buffers)

        # 直接实测 _book_and_arms(page=0.0) 与多个翻页中段帧（page=0.22, 0.42, 0.56）的逐像素差异
        def _render_book_layer(page_val: float) -> QImage:
            canvas = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.transparent)
            with QPainter(canvas) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                winter_study._book_and_arms(p, page_val)
            return canvas

        still = _render_book_layer(0.0)
        # 上衣安全检测区：领口+冰蓝比甲（y∈[205..305]）+ 左右奶黄琵琶袖（y∈[255..310]，严格高于书页上沿）
        garment_zones = (
            ("collar_and_waistcoat", QRect(190, 205, 132, 100)),
            ("left_winter_sleeve", QRect(114, 255, 68, 55)),
            ("right_winter_sleeve", QRect(330, 255, 68, 55)),
        )
        book_spread = QRect(188, 326, 150, 44)

        for page_val in (0.22, 0.42, 0.56):
            mid = _render_book_layer(page_val)
            for label, rect in garment_zones:
                diff = _diff_bytes(_rgba_buf(still.copy(rect))[0], _rgba_buf(mid.copy(rect))[0])
                self.assertEqual(diff, 0, f"page={page_val} 冬装 {label} 出现春装闪变像素 diff={diff}")
            book_diff = _diff_bytes(_rgba_buf(still.copy(book_spread))[0], _rgba_buf(mid.copy(book_spread))[0])
            self.assertGreater(book_diff, 400, f"page={page_val} 书页区域未产生平滑翻页动效")

        # 完整 render() 端到端校验（白天 + 开灯 + 4 阶摆件，确保中段翻页无任何春装闪回且四角透明）
        full_mid_day = winter_study.render(512, FIRST_TURN + 0.72, desk_tier=4, lamp_on=False)
        full_mid_night = winter_study.render(512, FIRST_TURN + 0.72, desk_tier=4, lamp_on=True)
        for im in (full_mid_day, full_mid_night):
            self.assertFalse(im.isNull())
            for x in (0, im.width() - 1):
                for y in (0, im.height() - 1):
                    self.assertEqual(im.pixelColor(x, y).alpha(), 0)
        self.assertNotEqual(full_mid_day, full_mid_night)

    def test_draw_neck_collar_ao_hook_called_between_book_and_head(self):
        events: list[str] = []
        puppet = copy(self.base_puppet)
        orig_head = puppet._head

        def _spy_ao(painter, pose):
            self.assertIsInstance(painter, QPainter)
            self.assertIsNotNone(pose)
            events.append("neck_ao")

        def _spy_head(painter, pose, speaking):
            events.append("head")
            return orig_head(painter, pose, speaking)

        puppet.draw_neck_collar_ao = _spy_ao
        puppet._head = _spy_head
        study = FocusPerformance(self.assets, puppet=puppet)
        self.addCleanup(study.clear_buffers)

        orig_book = study._book_and_arms

        def _spy_book(painter, page):
            events.append("book")
            return orig_book(painter, page)

        study._book_and_arms = _spy_book
        events.clear()
        im = study.render(256, 1.0, desk_tier=2)
        self.assertFalse(im.isNull())
        self.assertEqual(events, ["book", "neck_ao", "head"])


class PajamaFocusReaderAndLampScreenTests(unittest.TestCase):
    """验证居家睡衣伏案夜读前景层（reader_pajama.webp）、armless=True、Screen 台灯光晕与缺图优雅回退。"""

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

    def setUp(self):
        self.focus.clear_buffers()

    def test_pajama_reader_foreground_sleeves_armless_and_page_turn_arc(self):
        # 1) 真实 reader_pajama.webp 已加载
        self.assertIsNotNone(self.focus._reader_pajama)
        self.assertFalse(self.focus._reader_pajama.isNull())

        # 2) 验证启用 reader_pajama 时走 armless=True，不调用含垂手双臂的 _paint_edge_sit
        armless_flags: list[bool] = []
        orig_paint_body = self.focus.pajama_rig._paint_body

        def _spy_body(p, pose, **kwargs):
            armless_flags.append(bool(kwargs.get("armless", False)))
            return orig_paint_body(p, pose, **kwargs)

        with (
            patch.object(self.focus.pajama_rig, "_paint_body", side_effect=_spy_body),
            patch.object(
                self.focus.pajama_rig,
                "_paint_edge_sit",
                side_effect=AssertionError("有 reader_pajama.webp 时不应调用含垂手双臂的 _paint_edge_sit"),
            ),
        ):
            with_reader = self.focus.render(512, 1.0, desk_tier=4)
            with_break = self.focus.render(512, 2.0, on_break=True, desk_tier=4)

        self.assertEqual(armless_flags, [True, True])
        self.assertFalse(with_reader.isNull())
        self.assertFalse(with_break.isNull())

        # 3) 对比无前景图回退帧：伏案左/右睡衣袖口与摊开日记本区域显著不同，且无垂手露边
        saved = self.focus._reader_pajama
        try:
            self.focus._reader_pajama = None
            fallback = self.focus.render(512, 1.0, desk_tier=4)
        finally:
            self.focus._reader_pajama = saved

        left_sleeve_zone = QRect(140, 275 + 5, 58, 65)
        right_sleeve_zone = QRect(314, 275 + 5, 58, 65)
        self.assertGreater(
            _diff_bytes(_rgba_buf(with_reader.copy(left_sleeve_zone))[0], _rgba_buf(fallback.copy(left_sleeve_zone))[0]),
            600,
            "睡衣伏案前景左袖未生效",
        )
        self.assertGreater(
            _diff_bytes(_rgba_buf(with_reader.copy(right_sleeve_zone))[0], _rgba_buf(fallback.copy(right_sleeve_zone))[0]),
            600,
            "睡衣伏案前景右袖未生效",
        )

        # 4) 翻页脉冲期间在摊开日记本中央书页区生成柔和翻页弧光效
        turning = self.focus.render(512, 1.0, desk_tier=4, companion_cue=("page_turn", 0.45))
        diary_spread = QRect(190, 315 + 5, 132, 60)
        self.assertGreater(
            _diff_bytes(_rgba_buf(with_reader.copy(diary_spread))[0], _rgba_buf(turning.copy(diary_spread))[0]),
            250,
            "睡衣伏案模式翻页脉冲未在日记本区域绘出翻页弧效",
        )

    def test_pajama_night_lamp_screen_glow_and_lampshade_air_halo(self):
        day = self.focus.render(512, 1.0, dpr=1.0, lamp_on=False, desk_tier=4)
        night = self.focus.render(512, 1.0, dpr=1.0, lamp_on=True, desk_tier=4)

        # 1) 四角严格保持全透明
        for im in (day, night):
            for x in (0, im.width() - 1):
                for y in (0, im.height() - 1):
                    self.assertEqual(im.pixelColor(x, y).alpha(), 0)

        # 2) 与 FocusPerformance 一致：左侧黄铜灯罩旁 (30, 322) 在开灯后出现柔和外溢暖光晕
        self.assertEqual(day.pixelColor(30, 322).alpha(), 0)
        self.assertGreater(night.pixelColor(30, 322).alpha(), 10)

        # 3) 灯罩外溢光晕椭圆 (69, 311) 之外的全部透明空气区严格零渗漏
        b0, w, h, bpl0 = _rgba_buf(day)
        b1, _, _, bpl1 = _rgba_buf(night)
        outside_leaks = 0
        for y in range(h):
            r0 = y * bpl0
            r1 = y * bpl1
            ly = float(y) - 5.0
            for x in range(w):
                if b0[r0 + x * 4 + 3] == 0 and b1[r1 + x * 4 + 3] > 0:
                    lx = float(x)
                    if ((lx - 69.0) / 76.0) ** 2 + ((ly - 311.0) / 55.0) ** 2 > 1.05:
                        outside_leaks += 1
        self.assertEqual(outside_leaks, 0, "灯罩光晕椭圆之外不得出现任何透明背景渗漏")

        # 4) Screen 光晕与灯罩暖光显著提亮黄铜灯罩本体并注入暖琥珀色温（仅统计灯罩实体不透明像素）
        shade_rect = QRect(58, 298 + 5, 24, 20)
        b_day, _, _, bpl_day = _rgba_buf(day)
        b_night, _, _, bpl_night = _rgba_buf(night)
        day_sum, night_sum, day_warm, night_warm, cnt = 0.0, 0.0, 0.0, 0.0, 0
        for yy in range(shade_rect.top(), shade_rect.bottom() + 1):
            for xx in range(shade_rect.left(), shade_rect.right() + 1):
                o0 = yy * bpl_day + xx * 4
                o1 = yy * bpl_night + xx * 4
                if b_day[o0 + 3] > 200:
                    day_sum += 0.299 * b_day[o0] + 0.587 * b_day[o0 + 1] + 0.114 * b_day[o0 + 2]
                    night_sum += 0.299 * b_night[o1] + 0.587 * b_night[o1 + 1] + 0.114 * b_night[o1 + 2]
                    day_warm += float(b_day[o0] - b_day[o0 + 2])
                    night_warm += float(b_night[o1] - b_night[o1 + 2])
                    cnt += 1
        self.assertGreater(cnt, 100)
        self.assertGreater(
            night_sum / cnt,
            day_sum / cnt + 5.0,
            "开灯后黄铜灯罩本体亮度应被 Screen+暖光明显提亮而非压灰",
        )
        self.assertGreater(
            night_warm / cnt,
            day_warm / cnt + 25.0,
            "开灯后黄铜灯罩应呈现明显暖琥珀色温增量",
        )

    def test_pajama_missing_reader_asset_degrades_gracefully(self):
        with tempfile.TemporaryDirectory(prefix="miku_pajama_noreader_") as td:
            fake_assets = Path(td)
            (fake_assets / "focus-study").mkdir(parents=True)
            for name in ("desk.webp", "chair.webp"):
                (fake_assets / "focus-study" / name).write_bytes((self.assets / "focus-study" / name).read_bytes())
            stage = PajamaFocusPerformance(fake_assets, pajama_rig=self.pajama.rig)
            self.addCleanup(stage.clear_buffers)
            self.assertIsNone(stage._reader_pajama)
            frame = stage.render(270, 1.2, dpr=1.0, lamp_on=True, desk_tier=2)
            self.assertFalse(frame.isNull())
            self.assertEqual(frame.pixelColor(2, 2).alpha(), 0)
            self.assertEqual(frame.pixelColor(frame.width() - 3, 2).alpha(), 0)


if __name__ == "__main__":
    unittest.main()

"""R3-Wave 3C 场景光影与质感单元测试：专注暖金台灯、书桌/睡床接地投影、节气宣纸云底与节日丝绸染色。"""
from __future__ import annotations

import os
from pathlib import Path
import random
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from festival_costume import _FABRIC, costume_rig, shade_fabric
from focus_performance import FocusPerformance
from rig import PuppetRenderer
from sleep_performance import SLEEP_SECONDS, SleepPerformance, bed_transform
from solar_inscription import PIGMENTS, _HEIGHT, _WIDTH, _ink_image, _wash, inscription_size


def _region_rgb_stats(image: QImage, rect: QRect, *, min_alpha: int = 200) -> tuple[float, float, float, float]:
    """统计给定矩形内不透明像素的均色 (R, G, B) 与 Rec.601 亮度。"""
    rs = gs = bs = count = 0
    for y in range(rect.top(), rect.bottom() + 1):
        for x in range(rect.left(), rect.right() + 1):
            c = image.pixelColor(x, y)
            if c.alpha() >= min_alpha:
                rs += c.red()
                gs += c.green()
                bs += c.blue()
                count += 1
    if count == 0:
        raise AssertionError(f"区域 {rect} 内没有满足 alpha >= {min_alpha} 的像素")
    r, g, b = rs / count, gs / count, bs / count
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return r, g, b, lum


class FocusLampAndShadowTests(unittest.TestCase):
    """专注书桌晚间暖金台灯光影与书桌/椅脚接地投影测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.study = FocusPerformance(cls.assets, puppet=cls.puppet)

    def test_evening_lamp_is_warm_and_gently_dimmed_without_gray_blue_face(self):
        day = self.study.render(512, 1.0, 1.0, lamp_on=False)
        night = self.study.render(512, 1.0, 1.0, lamp_on=True)

        face_rect = QRect(200, 145, 112, 80)
        book_rect = QRect(190, 315, 130, 55)
        full_rect = QRect(0, 0, 512, 526)

        dr_f, _, db_f, dlum_f = _region_rgb_stats(day, face_rect)
        nr_f, _, nb_f, nlum_f = _region_rgb_stats(night, face_rect)
        dr_a, _, db_a, dlum_a = _region_rgb_stats(day, full_rect)
        nr_a, _, nb_a, nlum_a = _region_rgb_stats(night, full_rect)
        dr_b, _, db_b, _ = _region_rgb_stats(day, book_rect)
        nr_b, _, nb_b, nlum_b = _region_rgb_stats(night, book_rect)

        # 整体亮度较白天温和下降约 6~18（告别旧版 -33.3 暴跌停电感）
        lum_drop_all = dlum_a - nlum_a
        self.assertGreaterEqual(lum_drop_all, 6.0, f"晚间整图亮度降幅过小: {lum_drop_all:.2f}")
        self.assertLessEqual(lum_drop_all, 18.0, f"晚间整图亮度降幅过大: {lum_drop_all:.2f}")

        # 人脸不再发冷蓝灰：亮度温和保持且红蓝差偏暖
        lum_drop_face = dlum_f - nlum_f
        self.assertLessEqual(lum_drop_face, 18.0, f"晚间人脸压暗过多: {lum_drop_face:.2f}")
        self.assertGreater(nr_f - nb_f, dr_f - db_f, "晚间台灯下人脸应较白天更偏暖润")
        self.assertGreaterEqual(nr_f - nb_f, 14.0, f"晚间人脸红蓝差偏冷: {nr_f - nb_f:.2f}")

        # 整图与书页红蓝差明显偏暖，书页保持明亮通透
        self.assertGreater(nr_a - nb_a, dr_a - db_a + 3.0)
        self.assertGreater(nr_b - nb_b, dr_b - db_b + 12.0)
        self.assertGreater(nlum_b, 200.0)

        # 高分屏下 Screen 暖光层不得向透明四角渗漏
        for size, dpr in ((160, 1.0), (270, 1.5), (440, 2.0)):
            frame = self.study.render(size, 1.0, dpr, lamp_on=True)
            for x in (0, frame.width() - 1):
                for y in (0, frame.height() - 1):
                    self.assertEqual(frame.pixelColor(x, y).alpha(), 0)

    def test_desk_and_legs_have_soft_grounded_contact_shadow(self):
        day = self.study.render(512, 1.0, 1.0, lamp_on=False)
        night = self.study.render(512, 1.0, 1.0, lamp_on=True)

        # 书桌底影中心下方空白处（y=488）与左右桌腿底端正下方（x=38/472, y=487）应存在柔和半透明投影
        for label, frame in (("day", day), ("night", night)):
            center_shadow = frame.pixelColor(256, 488)
            left_leg_shadow = frame.pixelColor(38, 487)
            right_leg_shadow = frame.pixelColor(472, 487)
            for name, color in (
                ("center", center_shadow),
                ("left_leg", left_leg_shadow),
                ("right_leg", right_leg_shadow),
            ):
                self.assertGreater(color.alpha(), 8, f"{label} {name} 缺少接地投影")
                self.assertLess(color.alpha(), 145, f"{label} {name} 接地投影过硬过重")
            # 画布最底行与最外边缘保持透明，不裁切不脏边
            self.assertEqual(frame.pixelColor(256, frame.height() - 1).alpha(), 0)

        # 晚间暖灯下接地投影应启用 warm_tint（偏暖木褐而非青蓝）
        night_shadow = night.pixelColor(256, 488)
        self.assertGreaterEqual(night_shadow.red(), night_shadow.blue())


class SleepBedContactShadowTests(unittest.TestCase):
    """午夜睡眠小床接地投影与边界完整性测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.scene = SleepPerformance(ROOT / "assets")

    def test_bed_and_visible_legs_cast_soft_contact_shadow_with_clean_bounds(self):
        frame = self.scene.render(512, 1.0, 1.0)
        view = bed_transform(512)

        # 检验床底前景与三根可见床腿尖端正下方存在柔和半透明接地影
        probe_points = (
            ("front_under_bed", QPointF(760.0, 948.0)),
            ("left_front_leg", QPointF(88.0, 862.0)),
            ("right_front_leg", QPointF(1223.0, 1029.0)),
            ("right_back_leg", QPointF(1458.0, 810.0)),
        )
        for name, plate_pt in probe_points:
            mapped = view.map(plate_pt)
            color = frame.pixelColor(round(mapped.x()), round(mapped.y()))
            self.assertGreater(color.alpha(), 6, f"睡床 {name} 缺少接地投影")
            self.assertLess(color.alpha(), 160, f"睡床 {name} 接地投影过重")

        # 分数 DPI 与整周期循环保持四角全透明且首尾帧严格一致
        loop_a = self.scene.render(180, 0.0, 1.5)
        loop_b = self.scene.render(180, SLEEP_SECONDS, 1.5)
        self.assertEqual(loop_a, loop_b)
        for x in (0, loop_a.width() - 1):
            for y in (0, loop_a.height() - 1):
                self.assertEqual(loop_a.pixelColor(x, y).alpha(), 0)


class SolarInscriptionWashTests(unittest.TestCase):
    """节气竖排题字宣纸水墨云底防梳齿条纹与尺寸比例测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_inscription_size_scales_with_gentle_020_ratio_and_bounds(self):
        self.assertEqual(inscription_size(100).width(), 35)
        self.assertEqual(inscription_size(270).width(), 54)
        self.assertEqual(inscription_size(500).width(), 72)

    def test_rice_paper_wash_has_no_2px_comb_stripes_on_dark_background(self):
        # 单独渲染 _wash 并在深底 #161B22 上进行水平扫描，验证彻底根除旧版 2px 周期竖线梳齿
        wash_2x = QImage(_WIDTH * 2, _HEIGHT * 2, QImage.Format_ARGB32_Premultiplied)
        wash_2x.fill(Qt.transparent)
        with QPainter(wash_2x) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.scale(2.0, 2.0)
            _wash(p, random.Random("jingzhe"), PIGMENTS["jingzhe"][1])

        wash_1x = wash_2x.scaled(_WIDTH, _HEIGHT, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        # 四角全透明
        for x in (0, _WIDTH - 1):
            for y in (0, _HEIGHT - 1):
                self.assertEqual(wash_1x.pixelColor(x, y).alpha(), 0)

        comb_amplitudes = []
        center_lums = []
        for y in range(25, 118):
            row = []
            for x in range(8, _WIDTH - 8):
                c = wash_1x.pixelColor(x, y)
                a = c.alpha() / 255.0
                r = c.red() * a + 22.0 * (1.0 - a)
                g = c.green() * a + 27.0 * (1.0 - a)
                b = c.blue() * a + 34.0 * (1.0 - a)
                row.append(0.299 * r + 0.587 * g + 0.114 * b)
            # 2px 交替周期分量（旧版 range(3, 64, 2) 竖线会在此产生显著高频振荡）
            amp = abs(sum(v * (1.0 if i % 2 == 0 else -1.0) for i, v in enumerate(row))) / len(row)
            comb_amplitudes.append(amp)
            center_lums.append(row[len(row) // 2])

        self.assertLess(sum(comb_amplitudes) / len(comb_amplitudes), 0.6)
        self.assertLess(max(comb_amplitudes), 1.5)
        # 中心宣纸底托在深色背景下仍保持足够浅亮以衬托深色书法字
        self.assertGreater(sum(center_lums) / len(center_lums), 180.0)

        # 完整渲染的题字在深/浅底均保持四角全透明
        for key in ("lichun", "jingzhe", "bailu", "daxue"):
            ink = _ink_image(key, 120)
            for x in (0, ink.width() - 1):
                for y in (0, ink.height() - 1):
                    self.assertEqual(ink.pixelColor(x, y).alpha(), 0)


class FestivalCostumeShadingTests(unittest.TestCase):
    """节日衣染色通透度、高光层次、色相辨识与 Alpha 精确保护测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)

    def test_shade_fabric_preserves_alpha_unmasked_pixels_and_luminous_highlights(self):
        # 构造一张含明暗渐变、丝绸高光区与半透明边缘的合成布料样片
        src = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
        src.fill(Qt.transparent)
        with QPainter(src) as p:
            p.setPen(Qt.NoPen)
            # 暗部褶皱、中间调、亮部高光、边缘半透明
            p.fillRect(4, 4, 18, 56, QColor(128, 146, 142, 255))
            p.fillRect(22, 4, 18, 56, QColor(196, 206, 200, 255))
            p.fillRect(40, 4, 16, 56, QColor(244, 246, 240, 255))
            p.fillRect(56, 4, 6, 56, QColor(210, 218, 212, 120))

        # 1) 无 mask 路径：Alpha 严格保留，且高光明显比 100% 纯 Multiply 更通透
        dyed_ny = shade_fabric(src, "new_year")
        for x in (0, 10, 30, 48, 58, 63):
            self.assertEqual(dyed_ny.pixelColor(x, 32).alpha(), src.pixelColor(x, 32).alpha())

        # 纯 100% Multiply 理论红通道上限为 244 * (206/255) ≈ 197；新算法应透出更清亮丝绸高光
        hi = dyed_ny.pixelColor(48, 32)
        shadow = dyed_ny.pixelColor(10, 32)
        self.assertGreater(hi.red(), 205, f"高光通道被过度压暗: {hi.getRgb()}")
        self.assertGreater(hi.red() - shadow.red(), 80, "高光与暗部褶皱缺乏立体反差")
        self.assertGreater(hi.red() - hi.blue(), 45, "春节红衣应保持清晰鲜明红色色相")

        # 2) 带 mask 路径：mask=0 处逐像素比特不变，mask=255 处正确染色且保留 Alpha
        mask = QImage(64, 64, QImage.Format_Grayscale8)
        mask.fill(0)
        with QPainter(mask) as mp:
            mp.fillRect(0, 0, 32, 64, Qt.white)
        masked_dyed = shade_fabric(src, "new_year", mask)
        self.assertEqual(masked_dyed.pixelColor(48, 32), src.pixelColor(48, 32))
        self.assertEqual(masked_dyed.pixelColor(58, 32), src.pixelColor(58, 32))
        self.assertNotEqual(masked_dyed.pixelColor(28, 32), src.pixelColor(28, 32))

        # 3) 六种节日色在真实书桌袖口上均清晰可辨且符合各自色相方向
        sleeve_rect = QRect(150, 260, 70, 60)
        signatures = {}
        for key in _FABRIC:
            study = FocusPerformance(self.assets, costume_rig(self.puppet, key))
            day_frame = study.render(512, 1.0, 1.0, lamp_on=False)
            r, g, b, lum = _region_rgb_stats(day_frame, sleeve_rect)
            signatures[key] = (r, g, b, lum)
            # 告别发黑发泥（旧版春节袖口仅 ~124）
            self.assertGreater(lum, 132.0, f"{key} 染色后偏暗沉: lum={lum:.1f}")

        self.assertGreater(signatures["new_year"][0] - signatures["new_year"][2], 60.0)
        self.assertGreater(signatures["dragon_boat"][1], signatures["dragon_boat"][0] + 10.0)
        self.assertGreater(signatures["christmas"][1], signatures["christmas"][0] + 10.0)
        self.assertGreater(signatures["mid_autumn"][2], signatures["mid_autumn"][1] + 5.0)
        self.assertGreater(signatures["halloween"][0], signatures["halloween"][1] + 10.0)


if __name__ == "__main__":
    unittest.main()

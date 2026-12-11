"""MikuDesktop v4.0 Phase 3 (P3-A) 专项单元测试：
1. 书桌 4 摆件水彩精修 WebP 加载 + 缺图矢量回退 + hidden_props 自由陈列 + 茶烟/黑胶转动音符/四季多肉活态微动效与零透明溢漏；
2. FocusPerformance 支持 puppet.reader_image 与 puppet.parts['head_accessory'] 冬装联动（150% HiDPI 实渲校验）；
3. 图鉴 28 枚水彩徽章加载 + 缺图矢量回退 + 4 卷 80 枚/4×4 网格严格不变 + 60h 黑胶满阶与 record_special_day_stamp 钩子；
4. 共享宣纸底纹 rice_paper_tile.webp 在 codex_ui / daily_lot_ui / weekly_letter_ui 实绘生效与缺图安全降级；
5. weekly_letter 年度时光长卷（period='annual'/'year'）四季聚合、脱敏 AI 摘要、离线信笺与 WeeklyLetterDialog 三周期 440px–500px 零溢出。
"""
from __future__ import annotations

from copy import copy
from datetime import date, datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFontMetrics, QImage, QPainter
from PySide6.QtWidgets import QApplication

import codex
from codex import (
    ALL_ENTRIES,
    CATALOG_BY_VOLUME,
    GLIMMER_ENTRIES,
    VOLUME_ENCOUNTER,
    VOLUME_GLIMMER,
    VOLUME_LOT,
    VOLUME_TERM,
    get_codex_snapshot,
    is_vinyl_mastered,
    record_glimmer_unlock,
    record_lot_draw,
    record_special_day_stamp,
)
import codex_ui
from codex_ui import CodexDialog, _CodexTile
from daily_lot import LOT_POOL
import daily_lot_ui
from daily_lot_ui import DailyLotDialog
from desktop_memory import DesktopMemory
from focus_performance import FocusPerformance
import miku_fonts
from miku_render import focus_desk_props
from miku_render.pajama_focus import PajamaFocusPerformance
from pajama_skin import PajamaSkinRenderer
from rig import PuppetRenderer
import weekly_letter
from weekly_letter import (
    build_sanitized_ai_summary,
    collect_period_digest,
    format_period_badge,
    format_stamp_date,
    generate_or_load_letter,
    period_bounds,
    render_offline_letter,
)
import weekly_letter_ui
from weekly_letter_ui import WeeklyLetterDialog


EXPECTED_28_CODEX_BADGES: tuple[str, ...] = (
    # 卷二 4 主节气
    "petals",
    "summer",
    "autumn",
    "winter",
    # 卷三 8 枚矢量礼遇
    "christmas",
    "gift_rice",
    "milestone_7",
    "milestone_30",
    "milestone_100",
    "milestone_365",
    "focus_first",
    "focus_10",
    # 卷四 16 枚日常微光
    "glimmer_streak_3",
    "glimmer_streak_7",
    "glimmer_days_21",
    "glimmer_music_10",
    "glimmer_music_50",
    "glimmer_music_100",
    "glimmer_cover_1",
    "glimmer_cover_5",
    "glimmer_cover_10",
    "glimmer_focus_5h",
    "glimmer_focus_15h",
    "glimmer_focus_30h",
    "glimmer_focus_night",
    "glimmer_todo_10",
    "glimmer_letter_first",
    "glimmer_lot_best",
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


class FocusDeskPropsAndWinterLinkTests(unittest.TestCase):
    """验证书桌 4 摆件水彩加载/矢量兜底/自由陈列/活态微动效，以及 FocusPerformance 冬装联动。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.study = FocusPerformance(cls.assets, cls.puppet)
        cls.pajama = PajamaSkinRenderer(cls.assets)
        cls.pajama_focus = PajamaFocusPerformance(cls.assets, pajama_rig=cls.pajama.rig)

    @classmethod
    def tearDownClass(cls):
        cls.study.clear_buffers()
        cls.pajama_focus.clear_buffers()
        cls.pajama.close_clips()

    def setUp(self):
        focus_desk_props.clear_cache()
        self.study.clear_buffers()
        self.pajama_focus.clear_buffers()

    def test_four_props_webp_loading_vector_fallback_and_hidden_props(self):
        self.assertEqual(
            focus_desk_props.DESK_PROP_KEYS,
            ("tea_cup", "pen_holder", "succulent", "vinyl_player"),
        )
        self.assertEqual(
            focus_desk_props.DESK_PROP_LABELS,
            {
                "tea_cup": "青瓷茶盏",
                "pen_holder": "青瓷笔筒",
                "succulent": "桌面多肉",
                "vinyl_player": "黑胶唱机",
            },
        )

        # 1) 4 枚水彩 WebP 全部成功加载
        for key in focus_desk_props.DESK_PROP_KEYS:
            art = focus_desk_props._load_prop_artwork(key)
            self.assertIsNotNone(art, f"书桌摆件水彩资产未加载: {key}")
            self.assertFalse(art.isNull())
            self.assertGreater(art.width(), 16)
            self.assertGreater(art.height(), 16)

        layer_webp = focus_desk_props.get_focus_desk_props_layer(4, 1.0)
        self.assertIsNotNone(layer_webp)
        img_webp = layer_webp[0].copy()

        # 2) 模拟目录缺失 -> 无缝回退至原矢量函数，每档安全区均有清晰绘出且与 WebP 存在像素区分
        with tempfile.TemporaryDirectory(prefix="miku-missing-props-") as td:
            focus_desk_props.clear_cache()
            with patch.object(focus_desk_props, "_props_assets_dir", return_value=Path(td)):
                for key in focus_desk_props.DESK_PROP_KEYS:
                    self.assertIsNone(focus_desk_props._load_prop_artwork(key))
                layer_vec = focus_desk_props.get_focus_desk_props_layer(4, 1.0)
                self.assertIsNotNone(layer_vec)
                img_vec = layer_vec[0].copy()
        focus_desk_props.clear_cache()

        self.assertNotEqual(img_webp, img_vec, "WebP 精修层与缺图矢量兜底层应当视觉有别")
        off_x = int(focus_desk_props.PROP_LAYER_RECT.left())
        off_y = int(focus_desk_props.PROP_LAYER_RECT.top())
        for tier in (1, 2, 3, 4):
            pr = focus_desk_props.PROP_RECTS[tier]
            local_crop = QRect(int(pr.left()) - off_x, int(pr.top()) - off_y, int(pr.width()), int(pr.height()))
            for label, src_img in (("webp", img_webp), ("vector", img_vec)):
                sub = src_img.copy(local_crop)
                buf, _, _, _ = _rgba_buf(sub)
                non_empty = sum(1 for a in buf[3::4] if a > 20)
                self.assertGreater(non_empty, 40, f"{label} tier={tier} 有效像素不足")

        # 3) hidden_props 自由陈列隐藏生效 + 缓存键严格隔离
        base_t0 = self.study.render(512, 0.0, desk_tier=0)
        all_hidden = self.study.render(
            512,
            0.0,
            desk_tier=4,
            hidden_props=list(focus_desk_props.DESK_PROP_KEYS),
        )
        self.assertEqual(base_t0, all_hidden, "全部摆件隐藏时应与 desk_tier=0 逐像素一致")
        self.assertIsNone(
            focus_desk_props.get_focus_desk_props_layer(4, 1.0, hidden_props=focus_desk_props.DESK_PROP_KEYS)
        )

        partial = self.study.render(512, 0.0, desk_tier=4, hidden_props={"tea_cup", "vinyl_player"})
        for hidden_tier in (1, 4):
            pr = focus_desk_props.PROP_RECTS[hidden_tier]
            qrect = QRect(int(pr.left()), int(pr.top()) + 5, int(pr.width()), int(pr.height()))
            self.assertEqual(partial.copy(qrect), base_t0.copy(qrect), f"隐藏 tier={hidden_tier} 后区域仍残留像素")
        for shown_tier in (2, 3):
            pr = focus_desk_props.PROP_RECTS[shown_tier]
            qrect = QRect(int(pr.left()), int(pr.top()) + 5, int(pr.width()), int(pr.height()))
            self.assertNotEqual(partial.copy(qrect), base_t0.copy(qrect), f"未隐藏 tier={shown_tier} 未绘出")

        # quant_px 缓存也严格区分 hidden_props
        q_full = self.study.render(512, 1.0, quant_px=0.55, desk_tier=4, hidden_props=None)
        q_hide = self.study.render(512, 1.0, quant_px=0.55, desk_tier=4, hidden_props={"tea_cup"})
        self.assertIsNot(q_full, q_hide)
        self.assertNotEqual(q_full, q_hide)

    def test_living_micro_animations_tea_vinyl_seasons_and_zero_leak(self):
        # 1) 静息无动态时 paint_desk_props_living_overlay 严格零开销返回 False
        blank = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        blank.fill(Qt.transparent)
        with QPainter(blank) as p:
            self.assertFalse(
                focus_desk_props.paint_desk_props_living_overlay(
                    p, 4, elapsed=0.0, music_active=False, season=""
                )
            )
            self.assertFalse(
                focus_desk_props.paint_desk_props_living_overlay(
                    p, 0, elapsed=2.0, music_active=True, season="spring"
                )
            )
        self.assertEqual(sum(_rgba_buf(blank)[0]), 0)

        # 2) 茶烟随时间柔和变化 + 隐藏茶盏自动关闭 + 同帧零透明溢漏
        base_07 = self.study.render(512, 0.7, desk_tier=0)
        tea_a = self.study.render(512, 0.7, desk_tier=1)
        tea_b = self.study.render(512, 2.3, desk_tier=1)
        tea_hidden = self.study.render(512, 0.7, desk_tier=1, hidden_props={"tea_cup"})
        steam_rect = QRect(66, 355 + 5, 15, 19)
        self.assertNotEqual(tea_a.copy(steam_rect), tea_b.copy(steam_rect), "茶盏热气随 elapsed 应有动态变化")
        self.assertEqual(tea_hidden.copy(steam_rect), base_07.copy(steam_rect), "隐藏茶盏后应同步隐藏茶烟")
        self.assertEqual(_count_transparent_leaks(base_07, tea_a), 0, "茶盏活态微动效不得渗漏透明背景")

        # 3) 黑胶随歌转动 + 飘起小音符（music_active=True vs False + 时间帧变化 + 同帧零透明溢漏）
        base_12 = self.study.render(512, 1.2, desk_tier=0)
        vinyl_idle = self.study.render(512, 1.2, desk_tier=4, music_active=False)
        vinyl_play_a = self.study.render(512, 1.2, desk_tier=4, music_active=True)
        vinyl_play_b = self.study.render(512, 2.1, desk_tier=4, music_active=True)
        vinyl_zone = QRect(368, 354 + 5, 44, 41)
        self.assertNotEqual(vinyl_idle.copy(vinyl_zone), vinyl_play_a.copy(vinyl_zone), "music_active=True 应激活黑胶转动与音符")
        self.assertNotEqual(vinyl_play_a.copy(vinyl_zone), vinyl_play_b.copy(vinyl_zone), "黑胶高光与音符随时间应平滑移动")
        self.assertEqual(_count_transparent_leaks(base_12, vinyl_play_a), 0, "黑胶活态微动效不得渗漏透明背景")

        # 4) 多肉四季点缀两两有别且严格落于 PROP_RECTS[3] 内
        succ_rect = QRect(458, 372 + 5, 26, 22)
        plain_succ = self.study.render(512, 0.0, desk_tier=3, season="").copy(succ_rect)
        season_crops = {}
        for season in ("spring", "summer", "autumn", "winter"):
            full_s = self.study.render(512, 0.0, desk_tier=3, season=season)
            self.assertEqual(_count_transparent_leaks(self.study.render(512, 0.0, desk_tier=0), full_s), 0)
            crop = full_s.copy(succ_rect)
            self.assertNotEqual(crop, plain_succ, f"多肉季节点缀 {season} 未生效")
            season_crops[season] = crop
        seasons = list(season_crops.keys())
        for i in range(len(seasons)):
            for j in range(i + 1, len(seasons)):
                self.assertNotEqual(
                    season_crops[seasons[i]],
                    season_crops[seasons[j]],
                    f"多肉季节 {seasons[i]} 与 {seasons[j]} 点缀未区分",
                )

        # 5) PajamaFocusPerformance 同样透传活态微动效与自由陈列，150% HiDPI 零透明溢漏
        pj_base = self.pajama_focus.render(340, 1.2, dpr=1.5, desk_tier=0)
        pj_live = self.pajama_focus.render(
            340,
            1.2,
            dpr=1.5,
            desk_tier=4,
            music_active=True,
            season="spring",
        )
        pj_hidden = self.pajama_focus.render(
            340,
            1.2,
            dpr=1.5,
            desk_tier=4,
            music_active=True,
            season="spring",
            hidden_props={"vinyl_player", "tea_cup"},
        )
        self.assertEqual(_count_transparent_leaks(pj_base, pj_live), 0)
        self.assertNotEqual(pj_live, pj_hidden)

    def test_focus_performance_winter_reader_image_and_head_accessory_hidpi(self):
        reader_path = self.assets / "skins" / "winter_hanfu" / "reader_winter.webp"
        acc_path = self.assets / "skins" / "winter_hanfu" / "head_accessory.webp"
        self.assertTrue(reader_path.is_file(), f"缺少冬装阅读资产: {reader_path}")
        self.assertTrue(acc_path.is_file(), f"缺少冬装头饰资产: {acc_path}")

        reader_img = QImage(str(reader_path))
        acc_img = QImage(str(acc_path))
        self.assertFalse(reader_img.isNull())
        self.assertFalse(acc_img.isNull())

        winter_puppet = copy(self.puppet)
        winter_puppet.parts = dict(self.puppet.parts, head_accessory=acc_img)
        winter_puppet.reader_image = reader_img
        winter_study = FocusPerformance(self.assets, puppet=winter_puppet)
        self.addCleanup(winter_study.clear_buffers)

        # 150% HiDPI 实渲：同时校验阅读态、休息态与开台灯态
        for on_break, lamp_on in ((False, False), (True, False), (False, True)):
            with self.subTest(on_break=on_break, lamp_on=lamp_on):
                base_hi = self.study.render(270, 1.4, dpr=1.5, on_break=on_break, lamp_on=lamp_on)
                win_hi = winter_study.render(270, 1.4, dpr=1.5, on_break=on_break, lamp_on=lamp_on)
                self.assertEqual(win_hi.size(), base_hi.size())
                self.assertEqual(win_hi.devicePixelRatio(), 1.5)
                # 四角保持严格透明
                for x in (0, win_hi.width() - 1):
                    for y in (0, win_hi.height() - 1):
                        self.assertEqual(win_hi.pixelColor(x, y).alpha(), 0)
                # 头部区域与袖口衣身区域均出现明确冬装联动差异
                sx = win_hi.width() / 512.0
                sy = win_hi.height() / 526.0
                head_zone = QRect(int(120 * sx), int(25 * sy), int(272 * sx), int(210 * sy))
                sleeve_zone = QRect(int(112 * sx), int(210 * sy), int(288 * sx), int(160 * sy))
                self.assertGreater(
                    _diff_bytes(_rgba_buf(base_hi.copy(head_zone))[0], _rgba_buf(win_hi.copy(head_zone))[0]),
                    200,
                    "冬装 head_accessory 未沿头部变换叠绘生效",
                )
                self.assertGreater(
                    _diff_bytes(_rgba_buf(base_hi.copy(sleeve_zone))[0], _rgba_buf(win_hi.copy(sleeve_zone))[0]),
                    500,
                    "冬装 reader_image 未替换默认阅读衣身袖口",
                )

        # quant_px 缓存校验：仅替换 reader_image 或仅挂载 head_accessory 均立即刷新缓存
        dyn_puppet = copy(self.puppet)
        dyn_puppet.parts = dict(self.puppet.parts)
        dyn_study = FocusPerformance(self.assets, puppet=dyn_puppet)
        self.addCleanup(dyn_study.clear_buffers)

        f_plain = dyn_study.render(270, 1.0, dpr=1.5, quant_px=0.55)
        dyn_puppet.reader_image = reader_img
        f_reader = dyn_study.render(270, 1.0, dpr=1.5, quant_px=0.55)
        self.assertIsNot(f_plain, f_reader)
        self.assertNotEqual(f_plain, f_reader)

        dyn_puppet.parts["head_accessory"] = acc_img
        f_both = dyn_study.render(270, 1.0, dpr=1.5, quant_px=0.55)
        self.assertIsNot(f_reader, f_both)
        self.assertNotEqual(f_reader, f_both)

        # 若 puppet._head 未原生处理 head_accessory（如兼容旧 rig / 自定义桩），FocusPerformance 兜底沿同变换叠绘
        with patch.object(dyn_study, "_puppet_head_handles_accessory", return_value=False):
            acc_canvas = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
            acc_canvas.fill(Qt.transparent)
            with QPainter(acc_canvas) as ap:
                from motion import Pose
                dyn_study._paint_head_accessory(ap, Pose(head_y=4.0, look_yaw=0.03))
            non_empty = sum(1 for a in _rgba_buf(acc_canvas)[0][3::4] if a > 20)
            self.assertGreater(non_empty, 400, "FocusPerformance 兜底头饰叠绘应沿头部变换画出有效像素")


class CodexArtBadgesAndHonorsTests(unittest.TestCase):
    """验证 28 枚图鉴水彩徽章、缺图回退、80 枚/4 卷网格红线、60h 黑胶满阶与纪念戳钩子。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v40p3-codex-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = DesktopMemory(self.root, "")
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)
        codex_ui.clear_codex_art_cache()

    def test_28_watercolor_badges_loaded_fallback_and_strict_80_grid_with_zero_qt_core(self):
        # 1) 严格保持 4 卷 80 枚与卷四 16 枚红线
        self.assertEqual(len(ALL_ENTRIES), 80)
        self.assertEqual(len(GLIMMER_ENTRIES), 16)
        self.assertEqual(len(CATALOG_BY_VOLUME), 4)

        # codex.py 严格零 PySide6 导入
        probe = (
            "import sys\n"
            "class BlockQt:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'PySide6' or name.startswith('PySide6.'):\n"
            "            raise ModuleNotFoundError('PySide6 blocked')\n"
            "sys.meta_path.insert(0, BlockQt())\n"
            "import codex\n"
            "assert len(codex.ALL_ENTRIES) == 80\n"
            "assert codex.is_vinyl_mastered(3600) is True\n"
            "assert codex.is_vinyl_mastered(3599) is False\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

        # 2) 全部 28 枚水彩徽章存在且均可生成点亮态与宣纸淡影未解锁态
        self.assertEqual(len(EXPECTED_28_CODEX_BADGES), 28)
        entry_by_icon = {e.icon_key: e for e in ALL_ENTRIES}
        for key in EXPECTED_28_CODEX_BADGES:
            self.assertIn(key, entry_by_icon, f"缺少对应 icon_key 条目: {key}")
            img = codex_ui._load_codex_badge_image(key)
            self.assertIsNotNone(img, f"未加载水彩徽章: {key}.webp")
            self.assertFalse(img.isNull())
            sealed = codex_ui._load_sealed_badge_image(key)
            self.assertIsNotNone(sealed)
            self.assertFalse(sealed.isNull())

        # 3) 验证点亮态与未解锁态在有 WebP 与缺图矢量回退下均可正常绘制且视觉区分明显
        sample_entry = entry_by_icon["glimmer_focus_5h"]

        def _render_emblem(unlocked: bool) -> QImage:
            im = QImage(72, 72, QImage.Format_ARGB32_Premultiplied)
            im.fill(Qt.transparent)
            with QPainter(im) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                if unlocked:
                    codex_ui._draw_entry_emblem(p, 36.0, 36.0, 24.0, sample_entry)
                else:
                    codex_ui._draw_sealed_entry_emblem(p, 36.0, 36.0, 24.0, sample_entry)
            return im

        on_webp = _render_emblem(True)
        off_webp = _render_emblem(False)
        self.assertNotEqual(on_webp, off_webp)

        with tempfile.TemporaryDirectory(prefix="miku-missing-codex-") as td:
            codex_ui.clear_codex_art_cache()
            with patch.object(codex_ui, "_codex_assets_dir", return_value=Path(td)):
                on_vec = _render_emblem(True)
                off_vec = _render_emblem(False)
        codex_ui.clear_codex_art_cache()

        self.assertNotEqual(on_webp, on_vec, "有水彩徽章时应优先绘水彩而非旧矢量")
        self.assertNotEqual(off_webp, off_vec, "未解锁态有水彩徽章时应绘制宣纸淡影剪影")
        self.assertGreater(sum(1 for a in _rgba_buf(on_vec)[0][3::4] if a > 20), 200)
        self.assertGreater(sum(1 for a in _rgba_buf(off_vec)[0][3::4] if a > 20), 200)

    def test_vinyl_mastered_special_day_stamp_and_codex_dialog_honors(self):
        # 1) 60h 黑胶满阶判定边界
        for mins, expected in ((-1, False), (0, False), (1800, False), (3599, False), (3600, True), (5000, True)):
            self.assertEqual(is_vinyl_mastered(mins), expected)

        # 2) 未满 60h 且无纪念戳：snapshot 返回空 special_day_stamps、vinyl_mastered=False、total=80
        snap0 = get_codex_snapshot(self.memory)
        self.assertEqual(snap0["total"], 80)
        self.assertEqual(snap0["unlocked"], 0)
        self.assertEqual(snap0["focus_desk_tier"], 0)
        self.assertFalse(snap0["vinyl_mastered"])
        self.assertEqual(snap0["special_day_stamps"], [])

        # 3) 记录 39 Day 纪念戳：100% 幂等且绝不污染 80 枚计数
        self.assertTrue(record_special_day_stamp(self.memory, "miku_day_39", "39 Day 纪念戳", day="2026-03-09"))
        self.assertFalse(record_special_day_stamp(self.memory, "miku_day_39", "39 Day 纪念戳", day="2026-03-09"))
        self.assertTrue(record_special_day_stamp(self.memory, "miku_day_39", "39 Day 纪念戳", day="2027-03-09"))

        snap_stamp = get_codex_snapshot(self.memory)
        self.assertEqual(snap_stamp["total"], 80)
        self.assertEqual(snap_stamp["unlocked"], 0, "纪念戳绝不得污染 80 枚图鉴计数")
        self.assertEqual(len(snap_stamp["special_day_stamps"]), 1)
        st = snap_stamp["special_day_stamps"][0]
        self.assertEqual(st["key"], "miku_day_39")
        self.assertEqual(st["title"], "39 Day 纪念戳")
        self.assertEqual(st["first_day"], "2026-03-09")
        self.assertEqual(st["last_day"], "2027-03-09")
        self.assertEqual(st["count"], 2)

        # 4) CodexDialog 在未满 60h 时不展示黑胶满阶印记（零焦虑）
        dlg = CodexDialog(self.root, memory=self.memory, auto_backfill=False, initial_volume=VOLUME_GLIMMER)
        self.addCleanup(dlg.close)
        dlg.present(volume=VOLUME_GLIMMER)
        self.app.processEvents()
        self.assertFalse(dlg.vinyl_master_badge.isVisible(), "未满 60h 时绝不显示黑胶满阶催促印记")
        self.assertEqual(len(dlg.tiles), 16)

        # 5) 累计专注满 3600 分钟 -> 卷四顶部展示「60h · 案头黑胶已满阶」，4×4 网格不变且零溢出
        for idx in range(60):
            self.memory.record_focus(date(2026, 5, 1), 60, f"专注{idx + 1}")
        dlg.reload(run_backfill=False)
        self.app.processEvents()

        self.assertTrue(dlg.vinyl_master_badge.isVisible())
        self.assertIn("60h", dlg.vinyl_master_badge.text())
        self.assertIn("黑胶", dlg.vinyl_master_badge.text())
        self.assertEqual(len(dlg.tiles), 16)
        for width, height in ((540, 620), (500, 560)):
            dlg.resize(width, height)
            self.app.processEvents()
            self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)
            btn_right = dlg.annual_scroll_button.mapTo(dlg, QPoint(dlg.annual_scroll_button.width(), 0)).x()
            self.assertLess(btn_right, dlg.close_button.mapTo(dlg, QPoint(0, 0)).x())

        # 6) 底栏「时光长卷」入口信号正常触发
        hits: list[bool] = []
        dlg.annual_letter_requested.connect(lambda: hits.append(True))
        dlg.annual_scroll_button.click()
        self.app.processEvents()
        self.assertEqual(hits, [True])


class RicePaperTextureTests(unittest.TestCase):
    """验证共享冷压宣纸底纹在 codex_ui / daily_lot_ui / weekly_letter_ui 实绘生效且缺图安全降级。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v40p3-paper-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)
        codex_ui.clear_codex_art_cache()
        daily_lot_ui._load_rice_paper_tile.cache_clear()
        weekly_letter_ui._load_rice_paper_tile.cache_clear()

    def test_rice_paper_texture_renders_and_degrades_safely_in_all_three_dialogs(self):
        # 1) 三模块均可加载 256×256 宣纸纹理
        for mod in (codex_ui, daily_lot_ui, weekly_letter_ui):
            tile = mod._load_rice_paper_tile()
            self.assertIsNotNone(tile, f"{mod.__name__} 未加载 rice_paper_tile.webp")
            self.assertEqual((tile.width(), tile.height()), (256, 256))

        missing_path = self.root / "missing_rice_paper.webp"

        # 2) daily_lot_ui._LotCanvas 有纹 vs 缺纹降级
        lot_dlg = DailyLotDialog(self.root, lambda: datetime(2026, 4, 5, 10, 0))
        self.addCleanup(lot_dlg.close)
        lot_dlg.canvas.set_record(
            {"day": "2026-04-05", "lot": LOT_POOL[0], "term": "清明", "weather": "clear", "saved_to_journal": False}
        )
        lot_dlg.show()
        self.app.processEvents()
        lot_with = lot_dlg.canvas.grab().toImage()

        daily_lot_ui._load_rice_paper_tile.cache_clear()
        with patch.object(daily_lot_ui, "_rice_paper_tile_path", return_value=missing_path):
            self.assertIsNone(daily_lot_ui._load_rice_paper_tile())
            lot_without = lot_dlg.canvas.grab().toImage()
        daily_lot_ui._load_rice_paper_tile.cache_clear()
        self.assertFalse(lot_without.isNull())
        self.assertNotEqual(lot_with, lot_without, "daily_lot_ui 宣纸底纹未真实叠绘")

        # 3) codex_ui 卡片与详情笺 有纹 vs 缺纹降级
        mem = DesktopMemory(self.root, "")
        record_lot_draw(mem, LOT_POOL[0], day="2026-04-05")
        c_dlg = CodexDialog(self.root, memory=mem, auto_backfill=False)
        self.addCleanup(c_dlg.close)
        c_dlg.present()
        self.app.processEvents()
        codex_with = c_dlg.detail_panel.grab().toImage()
        tile_with = c_dlg.tiles[0].grab().toImage()

        codex_ui.clear_codex_art_cache()
        with patch.object(codex_ui, "_rice_paper_tile_path", return_value=missing_path):
            self.assertIsNone(codex_ui._load_rice_paper_tile())
            codex_without = c_dlg.detail_panel.grab().toImage()
            tile_without = c_dlg.tiles[0].grab().toImage()
        codex_ui.clear_codex_art_cache()
        self.assertFalse(codex_without.isNull())
        self.assertNotEqual(codex_with, codex_without, "codex_ui 详情笺宣纸底纹未真实叠绘")
        self.assertNotEqual(tile_with, tile_without, "codex_ui 卡片宣纸底纹未真实叠绘")

        # 4) weekly_letter_ui.LetterPaperCanvas 有纹 vs 缺纹降级
        w_dlg = WeeklyLetterDialog(mem, local_now=lambda: datetime(2026, 12, 3, 20, 0))
        self.addCleanup(w_dlg.close)
        self.addCleanup(w_dlg.shutdown)
        w_dlg.present("week")
        self.app.processEvents()
        letter_with = w_dlg.canvas.grab().toImage()

        weekly_letter_ui._load_rice_paper_tile.cache_clear()
        with patch.object(weekly_letter_ui, "_rice_paper_tile_path", return_value=missing_path):
            self.assertIsNone(weekly_letter_ui._load_rice_paper_tile())
            letter_without = w_dlg.canvas.grab().toImage()
        weekly_letter_ui._load_rice_paper_tile.cache_clear()
        self.assertFalse(letter_without.isNull())
        self.assertNotEqual(letter_with, letter_without, "weekly_letter_ui 宣纸底纹未真实叠绘")


class AnnualTimeScrollTests(unittest.TestCase):
    """验证年度/跨季时光长卷（period='annual'/'year'）聚合、离线信笺、脱敏 AI 摘要与 UI 三周期零溢出。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v40p3-annual-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = DesktopMemory(self.root, "")
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)

    def test_annual_bounds_empty_and_rich_aggregation_sanitization_and_persistence(self):
        # 1) period_bounds 支持 annual 与 year 别名（365 天闭区间）
        k1, s1, e1 = period_bounds("annual", date(2026, 12, 20))
        k2, s2, e2 = period_bounds("year", date(2026, 12, 20))
        self.assertEqual((k1, s1, e1), (k2, s2, e2))
        self.assertEqual(k1, "2026")
        self.assertEqual((e1 - s1).days, 364)
        self.assertEqual(format_period_badge("annual", k1, s1, e1), "二零二六年 · 岁华长卷")
        self.assertEqual(format_stamp_date("annual", k1), "2026")

        # 2) 空数据分支：温柔留白、零冰冷 KPI 数值
        empty_digest = collect_period_digest(self.memory, "annual", date(2026, 12, 20))
        self.assertFalse(empty_digest.has_activity)
        e_title, e_body = render_offline_letter(empty_digest)
        self.assertIn("岁华时光长卷", e_title)
        self.assertIn("初音未来", e_body)
        for cold in ("0 天", "0天", "0 分钟", "0分钟", "0 小时", "0 项", "0 件", "KPI", "达标率"):
            self.assertNotIn(cold, e_body)

        # 3) 注入春夏秋冬陪伴、60h 专注满阶、歌曲、待办、日程、图鉴与花笺
        for d in (
            date(2026, 1, 15),
            date(2026, 2, 10),
            date(2026, 4, 5),
            date(2026, 5, 1),
            date(2026, 7, 12),
            date(2026, 10, 8),
            date(2026, 11, 20),
            date(2026, 12, 10),
        ):
            self.memory.record_activity(d, {"Tell Your World": 240.0, "Melt": 120.0})

        for idx in range(60):
            self.memory.record_focus(date(2026, 1 + (idx % 12), 10), 60, "算法研究")

        with self.memory.open() as (db, _):
            db.execute(
                "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, 1, ?)",
                ("2026-06-15", "整理论文图表", "2026-06-15T18:00:00"),
            )
            db.execute(
                "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, 1, ?)",
                ("2026-10-12", "完成实验复盘", "2026-10-12T20:00:00"),
            )

        (self.root / "agenda.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "events": [
                        {"id": "ev1", "when": "2026-06-20 14:00", "text": "毕业论文答辩"},
                        {"id": "ev2", "when": "2026-09-25 19:00", "text": "中秋赏月"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        record_lot_draw(self.memory, LOT_POOL[0], day="2026-04-05")
        record_glimmer_unlock(self.memory, "glimmer_focus_30h", day="2026-08-01", now=datetime(2026, 8, 1, 12, 0))
        self.memory.remember_lot("2026-04-05", "【每日花笺 · 2026-04-05】早樱（上上签 · 初逢）：春风拂枝。")

        digest = collect_period_digest(self.memory, "annual", date(2026, 12, 20))
        self.assertTrue(digest.has_activity)
        self.assertEqual(digest.period_kind, "annual")
        self.assertEqual(digest.focus_minutes, 3600)
        self.assertEqual(digest.desk_tier, 4)
        self.assertTrue(digest.vinyl_mastered)
        self.assertEqual(digest.codex_unlocked, 2)
        self.assertEqual(digest.codex_total, 80)
        seasonal_map = dict(digest.seasonal_days)
        for season_cn in ("春", "夏", "秋", "冬"):
            self.assertGreater(seasonal_map.get(season_cn, 0), 0, f"{season_cn}季陪伴天数应 > 0")

        title, body = render_offline_letter(digest)
        self.assertIn("岁华时光长卷", title)
        self.assertIn("黑胶唱机", body)
        self.assertIn("60 小时", body)
        self.assertIn("Tell Your World", body)
        self.assertIn("2 / 80", body)
        self.assertIn("毕业论文答辩", body)
        self.assertNotIn("KPI", body)

        # 脱敏 AI 摘要严格白名单，绝不含原始待办句与路径/密钥
        sanitized = build_sanitized_ai_summary(digest)
        self.assertEqual(sanitized["period_kind"], "时光长卷")
        self.assertTrue(sanitized["vinyl_mastered"])
        self.assertEqual(sanitized["desk_tier"], 4)
        self.assertEqual(sanitized["codex_unlocked"], 2)
        self.assertEqual(sanitized["codex_total"], 80)
        self.assertNotIn("todos_done_titles", sanitized)

        # 持久化读写保留 period_kind='annual' 与星标收藏
        rec1 = generate_or_load_letter(self.memory, "annual", date(2026, 12, 20))
        self.assertEqual(rec1.period_kind, "annual")
        self.assertEqual(rec1.period_key, "2026")
        self.assertTrue(self.memory.set_letter_starred(rec1.id, True))

        rec2 = generate_or_load_letter(self.memory, "annual", date(2026, 12, 20), force_refresh=False)
        self.assertEqual(rec2.id, rec1.id)
        self.assertTrue(rec2.starred)
        self.assertEqual(rec2.period_kind, "annual")

        rec3 = generate_or_load_letter(self.memory, "annual", date(2026, 12, 20), force_refresh=True)
        self.assertEqual(rec3.id, rec1.id)
        self.assertTrue(rec3.starred)
        self.assertEqual(rec3.period_kind, "annual")

    def test_weekly_letter_dialog_three_period_switch_and_zero_overflow_440_to_500(self):
        self.memory.record_activity(date(2026, 4, 10), {"Tell Your World": 300.0})
        self.memory.record_activity(date(2026, 12, 3), {"Tell Your World": 180.0})
        self.memory.record_focus(date(2026, 12, 3), 120, "写作")

        dlg = WeeklyLetterDialog(
            self.memory,
            local_now=lambda: datetime(2026, 12, 3, 20, 0),
        )
        self.addCleanup(dlg.close)
        self.addCleanup(dlg.shutdown)
        dlg.present("week")
        self.app.processEvents()

        # 依次验证 440px / 460px / 500px 宽度下顶栏 3 周期切换 + 收藏按钮单行零重叠、零溢出、零截断
        for width in (440, 460, 500):
            with self.subTest(width=width):
                dlg.resize(width, 600)
                self.app.processEvents()
                self.assertEqual(dlg.canvas.body_view.horizontalScrollBar().maximum(), 0)
                top_btns = (dlg.week_btn, dlg.month_btn, dlg.annual_btn, dlg.star_btn)
                prev_right = -1
                y_centers = set()
                for btn in top_btns:
                    fm = QFontMetrics(btn.font())
                    self.assertGreaterEqual(btn.width(), fm.horizontalAdvance(btn.text()) + 12)
                    top_left = btn.mapTo(dlg, QPoint(0, 0))
                    self.assertGreater(top_left.x(), prev_right, f"width={width} 顶栏按钮水平重叠: {btn.text()}")
                    self.assertLessEqual(top_left.x() + btn.width(), dlg.width() - 8, f"width={width} 按钮右溢出: {btn.text()}")
                    prev_right = top_left.x() + btn.width()
                    y_centers.add(top_left.y() + btn.height() // 2)
                self.assertEqual(len(y_centers), 1, f"width={width} 顶栏按钮未处于同一水平行")

        # 点击「时光长卷」切换至年度周期，再切回月记、周记，并验证往期下拉可回看 [卷]
        dlg.annual_btn.click()
        self.app.processEvents()
        self.assertTrue(dlg.annual_btn.isChecked())
        self.assertFalse(dlg.week_btn.isChecked())
        self.assertFalse(dlg.month_btn.isChecked())
        self.assertEqual(dlg.current_record.period_kind, "annual")
        self.assertIn("岁华时光长卷", dlg.canvas.title_label.text())
        self.assertIn("岁华长卷", dlg.canvas.period_label.text())
        self.assertTrue(any("[卷]" in dlg.history_combo.itemText(i) for i in range(dlg.history_combo.count())))

        dlg.month_btn.click()
        self.app.processEvents()
        self.assertEqual(dlg.current_record.period_kind, "month")
        self.assertTrue(dlg.month_btn.isChecked())

        # 从往期下拉选回 [卷] 年度长卷
        annual_idx = next(
            i for i in range(dlg.history_combo.count()) if dlg.history_combo.itemData(i)[0] == "annual"
        )
        dlg.history_combo.setCurrentIndex(annual_idx)
        self.app.processEvents()
        self.assertEqual(dlg.current_record.period_kind, "annual")
        self.assertTrue(dlg.annual_btn.isChecked())


if __name__ == "__main__":
    unittest.main()

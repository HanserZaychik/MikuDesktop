# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 2-B 专项单元测试：
覆盖明制冬装全部非站姿衍生场景接通与发布资产保护：
1. screen_edge.py：冬装 taskbar-seat 腿鞋接通（含任务栏坐/标题栏坐/书桌桌下）、缓存隔离、缺图回退与 _sit/_peek 领口 AO；
2. shelter_arm.py：D3=B 冬装奶米毛边 17 帧撑伞接通、严禁对原生伞袖调用 weather_fabric、bare_body_right.webp 与 fan-cels 隔离；
3. hug_arms.py & gift_art.py：冬装送礼原生折袖（不染冰蓝）、bare_body.webp 无袖体、去藕灰 #b4aebc 内衬与春/节日装兼容；
4. sleep_transition.py：冬装 1233×1584 sleep_sleeves.webp 原生毛边琵琶袖接通（不走春装蒙版染色）与春/节日装兼容；
5. sleep_performance.py：床上纯净闭眼头 head_closed_sleep.webp 绘制、保留 self.head 契约及缺失优雅回退；
6. tools/build_release.py：head_closed_sleep.webp、skins/winter_hanfu/**、reader_pajama.webp、sleep_nap.webp 防误删与 Core/Full 保护。
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import build_release
from comfort import ComfortReaction
from festival_costume import costume_rig, variant_rig
from focus_performance import FocusPerformance
from gift_art import GiftArt
import hand_fan
from hug_arms import HugArms
from motion import Pose
from rig import PuppetRenderer
import screen_edge
from seasonal_art import shelter_pose
import shelter_arm
from sleep_performance import SleepPerformance
from sleep_transition import BEDTIME_SECONDS, WAKE_SECONDS, SleepTransition

ASSETS = ROOT / "assets"
WINTER_DIR = ASSETS / "skins" / "winter_hanfu"


def _make_winter_rig(base: PuppetRenderer, *, asset_dir: Path = WINTER_DIR, attach_assets_dir: bool = True):
    """按 P2-A 跨模块契约构造明制冬装骨骼，同时支持显式或隐式 skin_assets_dir 测试。"""
    rig = variant_rig(
        base,
        "winter_hanfu",
        asset_dir=asset_dir,
        overrides={
            "body": "body.webp",
            "left_foot": "left_foot.webp",
            "right_foot": "right_foot.webp",
            "head_accessory": "head_accessory.webp",
            "reader_image": "reader_winter.webp",
        },
        fabric_dye_hex="#a9c5d1",
    )
    if attach_assets_dir:
        rig.skin_assets_dir = asset_dir
    return rig


def _diff_count(img_a: QImage, img_b: QImage, rect: QRect | None = None) -> int:
    a = img_a.copy(rect) if rect is not None else img_a
    b = img_b.copy(rect) if rect is not None else img_b
    a = a.convertToFormat(QImage.Format_RGBA8888)
    b = b.convertToFormat(QImage.Format_RGBA8888)
    return sum(1 for x, y in zip(bytes(a.constBits()), bytes(b.constBits())) if x != y)


class ScreenEdgeWinterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.spring = PuppetRenderer(ASSETS)
        cls.winter = _make_winter_rig(cls.spring)

    def test_winter_taskbar_seat_legs_isolated_cache_and_fallback(self):
        screen_edge._foot_drawings.cache_clear()
        for name in ("sit-left", "sit-right", "dangling"):
            spring_atlas = screen_edge._foot_drawings(ASSETS, name, None)
            winter_atlas = screen_edge._foot_drawings(ASSETS, name, WINTER_DIR)
            expected_winter = QImage(str(WINTER_DIR / "taskbar-seat" / f"{name}.webp")).convertToFormat(
                QImage.Format_ARGB32_Premultiplied
            )
            self.assertEqual(winter_atlas, expected_winter, f"冬装坐姿图集未直读原生文件: {name}")
            self.assertNotEqual(winter_atlas, spring_atlas, f"冬装与春装坐姿图集不应相同: {name}")
            # 再次取春装，验证缓存键含皮肤路径绝不互串
            self.assertEqual(screen_edge._foot_drawings(ASSETS, name, None), spring_atlas)

        # 任务栏坐姿与专注书桌桌下腿鞋均真实生效（春冬腿鞋区域存在显著差异）
        pose = Pose()
        sit_spring = screen_edge.render_edge(self.spring, 512, pose, 1.0, "sit", 1.2)
        sit_winter = screen_edge.render_edge(self.winter, 512, pose, 1.0, "sit", 1.2)
        # 腿鞋区域（y=385..510）必须差异显著
        self.assertGreater(_diff_count(sit_spring, sit_winter, QRect(180, 385, 152, 120)), 500)

        # 专注书桌桌下腿鞋复用 _sitting_leg，同样自动接通冬装白袜雪地靴
        focus_spring = FocusPerformance(ASSETS, self.spring).render(512, 1.5, 1.0)
        focus_winter = FocusPerformance(ASSETS, self.winter).render(512, 1.5, 1.0)
        self.assertGreater(_diff_count(focus_spring, focus_winter, QRect(180, 410, 152, 95)), 200)

        # 缺失 taskbar-seat 时优雅回退默认 assets/taskbar-seat/
        with tempfile.TemporaryDirectory(prefix="miku_seat_fb_") as td:
            empty_skin = Path(td) / "winter_empty"
            empty_skin.mkdir(parents=True, exist_ok=True)
            fallback_atlas = screen_edge._foot_drawings(ASSETS, "dangling", empty_skin)
            self.assertEqual(fallback_atlas, screen_edge._foot_drawings(ASSETS, "dangling", None))

    def test_sit_and_peek_invoke_draw_neck_collar_ao_between_body_and_head(self):
        for kind in ("sit", "left", "right"):
            with self.subTest(kind=kind):
                rig = _make_winter_rig(self.spring)
                order: list[str] = []
                orig_body = rig._body
                orig_head = rig._head

                def _spy_body(p, pose, *args, **kwargs):
                    order.append("body")
                    return orig_body(p, pose, *args, **kwargs)

                def _spy_ao(p, pose):
                    order.append("ao")

                def _spy_head(p, pose, speaking):
                    order.append("head")
                    return orig_head(p, pose, speaking)

                rig._body = _spy_body
                rig.draw_neck_collar_ao = _spy_ao
                rig._head = _spy_head

                img = screen_edge.render_edge(rig, 256, Pose(), 1.0, kind, 0.8)
                self.assertFalse(img.isNull())
                self.assertEqual(order, ["body", "ao", "head"])

        # 真实（不 mock）draw_neck_collar_ao 下，冬装坐姿与左右探头四角透明且与春装存在显著视觉差异
        for kind in ("sit", "left", "right"):
            with self.subTest(real_ao_kind=kind):
                w_img = screen_edge.render_edge(self.winter, 256, Pose(head_y=1.5), 1.0, kind, 0.9)
                s_img = screen_edge.render_edge(self.spring, 256, Pose(head_y=1.5), 1.0, kind, 0.9)
                self.assertFalse(w_img.isNull())
                self.assertEqual(w_img.pixelColor(0, 0).alpha(), 0)
                self.assertEqual(w_img.pixelColor(w_img.width() - 1, 0).alpha(), 0)
                self.assertNotEqual(w_img, s_img)


class ShelterArmWinterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.spring = PuppetRenderer(ASSETS)

    def test_winter_umbrella_uses_native_17_frames_without_weather_fabric_dye(self):
        winter = _make_winter_rig(self.spring)
        shelter_arm.release_weather_art(winter)

        with patch("festival_costume.weather_fabric", side_effect=AssertionError("冬装原生伞袖绝不能调用 weather_fabric 染色")):
            for opening in (0.04, 0.14, 0.35, 0.62, 0.85, 1.0):
                pose = shelter_pose(Pose(time=0.5), opening)
                img = shelter_arm.render_sheltered(winter, 270, pose, opening, dpr=1.5)
                self.assertFalse(img.isNull())
                self.assertEqual(img.pixelColor(0, 0).alpha(), 0)

        paintings = getattr(winter, "_weather_paintings", None)
        self.assertIsNotNone(paintings)
        self.assertEqual(paintings.directory.resolve(), (WINTER_DIR / "umbrella-cels").resolve())
        self.assertEqual(paintings.festival_key, "")

        # _Costume 必须直接使用冬装 bare_body_right.webp（零右肩误切）
        costume = getattr(winter, "_shelter_costume", None)
        self.assertIsNotNone(costume)
        expected_bare_right = QImage(str(WINTER_DIR / "bare_body_right.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.assertEqual(costume.rig.parts["body"], expected_bare_right)

        # 冬装撑伞结果应与春装撑伞及新年节日撑伞均有显著差异
        pose_hold = shelter_pose(Pose(time=0.5), 1.0)
        img_spring = shelter_arm.render_sheltered(self.spring, 512, pose_hold, 1.0)
        img_winter = shelter_arm.render_sheltered(winter, 512, pose_hold, 1.0)
        self.assertGreater(_diff_count(img_spring, img_winter, QRect(275, 220, 110, 150)), 500)

        # 确认冬装原生伞袖不会干扰 fan-cels 团扇路径
        motion = hand_fan.FanMotion(lift=1.0, stroke_time=0.2)
        fan_img = hand_fan.render_fanning(winter, 256, Pose(), motion, dpr=1.0)
        self.assertFalse(fan_img.isNull())
        self.assertEqual(winter._weather_paintings.directory.resolve(), (ASSETS / "fan-cels").resolve())

    def test_festival_overlay_on_winter_still_uses_festival_umbrella_dye(self):
        winter = _make_winter_rig(self.spring)
        fest_on_winter = costume_rig(winter, "new_year")
        pose = shelter_pose(Pose(time=0.5), 1.0)
        img = shelter_arm.render_sheltered(fest_on_winter, 256, pose, 1.0)
        self.assertFalse(img.isNull())
        self.assertEqual(fest_on_winter._weather_paintings.directory.resolve(), (ASSETS / "umbrella-cels").resolve())
        self.assertEqual(fest_on_winter._weather_paintings.festival_key, "new_year")


class GiftArtAndHugArmsWinterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.spring = PuppetRenderer(ASSETS)

    def test_winter_gift_art_uses_native_folded_sleeve_and_bare_body_without_ice_blue_dye(self):
        winter = _make_winter_rig(self.spring)
        expected_bare = QImage(str(WINTER_DIR / "bare_body.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )

        with patch("festival_costume.shade_fabric", side_effect=AssertionError("冬装原生折袖绝不能调用 shade_fabric 染冰蓝")):
            art = GiftArt(winter, "gift_daifuku")

        self.assertTrue(art.arms.has_native_fold)
        self.assertEqual(art.arms.back, expected_bare)

        # 验证原生折袖中心色为奶米色（R/G 高于 B），而非冰蓝染色
        center = art.arms.fold.pixelColor(320, 128)
        self.assertGreater(center.alpha(), 200)
        self.assertGreaterEqual(center.red(), center.blue() + 5)

        # 验证后袖手部内衬无春装紫藕灰 #b4aebc（180,174,188：B > R+4）穿帮
        for right, sleeve in enumerate(art.arms.sleeves):
            # 在手腕内衬区域采样
            probe_x = (1254 - 220 if right else 220) - sleeve.bounds.x()
            probe_y = 465 - sleeve.bounds.y()
            c = sleeve.cloth.pixelColor(probe_x, probe_y)
            if c.alpha() > 120:
                self.assertGreaterEqual(c.red(), c.blue(), f"冬装后袖内衬疑似残留藕灰穿帮: {c.getRgb()}")

        # 完整送礼动画（举起/贴近/咬）渲染正常且四角透明
        reaction = ComfortReaction()
        for kind in ("gift_daifuku", "gift_red_envelope", "gift_leek"):
            reaction.begin(kind, 0.0)
            actor = reaction.renderer(winter)
            for t in (1.2, 2.65, 3.3):
                pose = reaction.pose(Pose(time=t), t)
                frame = actor.render(270, pose, dpr=1.0)
                self.assertFalse(frame.isNull())
                self.assertEqual(frame.pixelColor(0, 0).alpha(), 0)

    def test_hug_arms_direct_fallback_bare_body_and_festival_compat(self):
        winter = _make_winter_rig(self.spring)
        # HugArms 即使未显式传 bare_body，也能按 skin_assets_dir 兜底加载 bare_body.webp
        arms = HugArms(ASSETS, winter.parts["body"], skin_assets_dir=WINTER_DIR)
        expected_bare = QImage(str(WINTER_DIR / "bare_body.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.assertEqual(arms.back, expected_bare)
        self.assertTrue(arms.has_native_fold)

        # 春装与 6 大节日装保持原样兼容（节日装仍触发 shade_fabric）
        spring_gift = GiftArt(self.spring, "gift_daifuku")
        self.assertFalse(spring_gift.arms.has_native_fold)

        fest = costume_rig(self.spring, "new_year")
        fest_gift = GiftArt(fest, "gift_red_envelope")
        self.assertFalse(fest_gift.arms.has_native_fold)
        self.assertNotEqual(fest_gift.arms.fold, spring_gift.arms.fold)

        # 冬装叠加节日装同样走节日装染色而非套用冬装奶米折袖
        fest_winter = costume_rig(winter, "new_year")
        fest_winter_gift = GiftArt(fest_winter, "gift_red_envelope")
        self.assertFalse(fest_winter_gift.arms.has_native_fold)


class SleepTransitionAndPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.spring = PuppetRenderer(ASSETS)

    def test_winter_sleep_transition_uses_native_atlas_without_festival_dye(self):
        winter = _make_winter_rig(self.spring)
        expected_atlas = QImage(str(WINTER_DIR / "sleep_sleeves.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        with patch("sleep_transition._festival_sleeve", side_effect=AssertionError("冬装入睡过渡绝不能调用春装 _festival_sleeve")):
            trans = SleepTransition(winter)

        self.assertEqual(trans.body, expected_atlas.copy(0, 0, 1154, 1071))
        for i in range(3):
            self.assertEqual(trans.arms[i], expected_atlas.copy(411 * i, 1071, 411, 513))

        spring_trans = SleepTransition(self.spring)
        for kind, t in (("bedtime", 2.4), ("bedtime", BEDTIME_SECONDS), ("wake", 2.2), ("wake", WAKE_SECONDS)):
            w_img = trans.render(kind, 256, t, dpr=1.0)
            s_img = spring_trans.render(kind, 256, t, dpr=1.0)
            self.assertFalse(w_img.isNull())
            self.assertEqual(w_img.pixelColor(0, 0).alpha(), 0)
            self.assertNotEqual(w_img, s_img)

        # 6 大节日装（含冬装叠加节日装）仍走原有节日袖逻辑
        fest_trans = SleepTransition(costume_rig(winter, "new_year"))
        self.assertNotEqual(fest_trans.body, trans.body)
        self.assertNotEqual(fest_trans.arms[0], trans.arms[0])

    def test_sleep_performance_uses_pure_sleep_head_and_keeps_head_contract(self):
        perf = SleepPerformance(ASSETS, puppet=self.spring)
        # 严格兼容既有 test_activity_art.py:29 契约
        self.assertIs(perf.head, self.spring.parts["head_closed"])

        expected_pure = QImage(str(ASSETS / "head_closed_sleep.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.assertEqual(perf.sleep_head, expected_pure)
        self.assertNotEqual(perf.sleep_head, perf.head)

        # 渲染输出真正使用了纯净睡眠头（与缺该文件回退原 head_closed 时存在像素差异）
        with tempfile.TemporaryDirectory(prefix="miku_sleep_fb_") as td:
            tmp_assets = Path(td)
            for fname in ("sleep-bed.png", "rig.json"):
                shutil.copy2(ASSETS / fname, tmp_assets / fname)
            perf_fallback = SleepPerformance(tmp_assets, puppet=self.spring)
            self.assertIs(perf_fallback.sleep_head, perf_fallback.head)

            img_pure = perf.render(420, 2.0, dpr=1.0)
            img_old = perf_fallback.render(420, 2.0, dpr=1.0)
            self.assertNotEqual(img_pure, img_old)


class BuildReleaseWinterAssetProtectionTests(unittest.TestCase):
    def test_winter_and_v41_assets_protected_in_full_and_core_builds(self):
        must_protect: list[str] = [
            "head_closed_sleep.webp",
            "skins/pajama/reader_pajama.webp",
            "skins/pajama/sleep_nap.webp",
        ]
        # 扫描真实仓库 assets/skins/winter_hanfu/** 全部文件（含 taskbar-seat/*.webp 与 umbrella-cels/*）
        winter_files = sorted(
            fp.relative_to(ASSETS).as_posix()
            for fp in WINTER_DIR.rglob("*")
            if fp.is_file()
        )
        self.assertGreaterEqual(len(winter_files), 25)
        self.assertIn("skins/winter_hanfu/taskbar-seat/dangling.webp", winter_files)
        self.assertIn("skins/winter_hanfu/taskbar-seat/sit-left.webp", winter_files)
        self.assertIn("skins/winter_hanfu/taskbar-seat/sit-right.webp", winter_files)
        self.assertIn("skins/winter_hanfu/umbrella-cels/rig.json", winter_files)
        self.assertIn("skins/winter_hanfu/umbrella-cels/hold.webp", winter_files)
        self.assertIn("skins/winter_hanfu/bare_body.webp", winter_files)
        self.assertIn("skins/winter_hanfu/bare_body_right.webp", winter_files)
        self.assertIn("skins/winter_hanfu/hug_folded_sleeve.webp", winter_files)
        self.assertIn("skins/winter_hanfu/sleep_sleeves.webp", winter_files)
        # 暂隔离的冬装秋千实验资产不得留在运行时 assets/ 目录中
        self.assertNotIn("skins/winter_hanfu/swing-cels.zip", winter_files)
        self.assertNotIn("skins/winter_hanfu/swing_seat_body.webp", winter_files)
        must_protect.extend(winter_files)

        for rel in must_protect:
            with self.subTest(rel=rel):
                self.assertFalse(build_release.is_orphan_asset(rel), f"is_orphan_asset 误删核心资产: {rel}")
                self.assertFalse(build_release.is_orphan_asset(f"assets/{rel}"), f"is_orphan_asset 误删核心资产: assets/{rel}")
                self.assertFalse(build_release.is_core_excluded_asset(rel), f"Core 版误剥离核心资产: {rel}")
                self.assertFalse(build_release.is_core_excluded_asset(f"assets/{rel}"), f"Core 版误剥离核心资产: assets/{rel}")

        # 实测 _copy_assets_filtered 完整拷贝上述关键资产并过滤隔离的实验性冬装秋千包
        with tempfile.TemporaryDirectory(prefix="miku_copy_v41_") as td:
            src = Path(td) / "src_assets"
            dst = Path(td) / "dst_assets"
            sample_rels = (
                "head_closed_sleep.webp",
                "skins/pajama/reader_pajama.webp",
                "skins/pajama/sleep_nap.webp",
                "skins/winter_hanfu/taskbar-seat/dangling.webp",
                "skins/winter_hanfu/umbrella-cels/rig.json",
                "skins/winter_hanfu/umbrella-cels/hold.webp",
                "skins/winter_hanfu/bare_body.webp",
                "skins/winter_hanfu/bare_body_right.webp",
                "skins/winter_hanfu/hug_folded_sleeve.webp",
                "skins/winter_hanfu/sleep_sleeves.webp",
            )
            for rel in sample_rels:
                fp = src / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(b"DATA")
            # 同时混入真实孤儿文件与暂隔离的实验性冬装秋千资产，验证均被过滤不进便携包
            for isolated in (
                "skins/pajama/actions/dj/00.webp",
                "skins/winter_hanfu/swing-cels.zip",
                "skins/winter_hanfu/swing_seat_body.webp",
            ):
                iso_fp = src / isolated
                iso_fp.parent.mkdir(parents=True, exist_ok=True)
                iso_fp.write_bytes(b"ISOLATED")

            skipped_n, _ = build_release._copy_assets_filtered(src, dst)
            self.assertEqual(skipped_n, 3)
            for rel in sample_rels:
                self.assertTrue((dst / rel).is_file(), f"_copy_assets_filtered 漏复制核心资产: {rel}")
            self.assertFalse((dst / "skins/pajama/actions/dj/00.webp").exists())
            self.assertFalse((dst / "skins/winter_hanfu/swing-cels.zip").exists())
            self.assertFalse((dst / "skins/winter_hanfu/swing_seat_body.webp").exists())


class TestWinterSwingDisabledAndIsolated(unittest.TestCase):
    """验证明制冬装荡秋千当前处于禁用态，且与本体运行目录及便携包彻底隔离。"""

    def test_winter_swing_disabled_and_excluded_from_portable_builds(self):
        from skin_manifest import get_skin_capabilities, get_skin_spec

        caps = get_skin_capabilities("winter_hanfu", assets_root=ASSETS)
        spec = get_skin_spec("winter_hanfu", assets_root=ASSETS)
        self.assertFalse(caps.supports_edge_swing)
        self.assertNotIn("swing_archive", spec.optional_files)
        self.assertNotIn("swing_seat_body", spec.optional_files)
        self.assertFalse((WINTER_DIR / "swing-cels.zip").exists())
        self.assertFalse((WINTER_DIR / "swing_seat_body.webp").exists())
        self.assertTrue(build_release.is_orphan_asset("skins/winter_hanfu/swing-cels.zip"))
        self.assertTrue(build_release.is_orphan_asset("assets/skins/winter_hanfu/swing-cels.zip"))
        self.assertTrue(build_release.is_orphan_asset("skins/winter_hanfu/swing_seat_body.webp"))


if __name__ == "__main__":
    unittest.main()

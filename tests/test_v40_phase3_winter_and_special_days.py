# -*- coding: utf-8 -*-
"""MikuDesktop v4.0 Phase 3 (P3-B) 专项单元测试：
1. 原创自设明制冬装初音：puppet_variant 多部件骨骼复用、150% HiDPI 完整渲染、头饰叠加零遮眼嘴、
   春/冬切换 0 帧缓存串图、布料染色冰青同步及缺素材安全回退；
2. skin_manifest.json Schema v2 解析、is_skin_available 探针、换季调度（11–2 月白天明制冬装 /
   20:00–24:00 居家睡衣 / 3–10 月白天花间汉服 / month=None 兼容历史行为）；
3. pet_skin_pipeline 换季切换与节日叠加修复（冬装叠加节日并退出后仍回归冬装而非掉回春装）；
4. miku_core/special_days.py 零 PySide6 与 3 月 9 日（39 Day）7 处静默扩展位点（无素材 100% 静默零占位、
   放入 mock manifest.json 后零改代码自动激活）及全文件原创词条合规扫描。
"""
from __future__ import annotations

import ast
from datetime import date, datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from agenda import ANNUAL_SPECIAL_DAYS, MIKU_BIRTHDAY, Agenda
from desktop_state import DesktopState, summary_text
from festival_calendar import FESTIVAL_NAMES, festival_on, special_day_on
import festival_costume as fc
from festival_costume import costume_rig, shade_fabric, variant_rig
from festival_interactions import FestivalInteractions
from miku_core import special_days as sd
from miku_core.special_days import (
    SPECIAL_DAYS,
    SpecialDaySpec,
    is_special_day_ready,
    list_active_special_days,
    special_day_for_date,
)
from miku_core.vocaloid_eggs import VocaloidEggRecognizer
from miku_render.vocaloid_fx import apply_vocaloid_overlays, special_day_fx_key
from motion import Pose
from pet_skin_pipeline import PetSkinPipeline, sync_skin_schedule
from rig import PuppetRenderer
from scene_mode_manager import SceneModeManager
import skin_manifest as sm
from skin_manifest import (
    clear_skin_manifest_cache,
    get_skin_spec,
    is_skin_available,
    load_skin_manifest,
    normalize_skin_pref,
    resolve_skin_for_hour,
)


def _rgba_bytes(image: QImage) -> tuple[bytes, int, int, int]:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _diff_region(img_a: QImage, img_b: QImage, rect: QRect) -> int:
    ba = _rgba_bytes(img_a.copy(rect))[0]
    bb = _rgba_bytes(img_b.copy(rect))[0]
    return sum(1 for x, y in zip(ba, bb) if x != y)


class WinterVariantRigAndRenderTests(unittest.TestCase):
    """验证明制冬装 puppet_variant 骨骼加载、150% HiDPI 渲染、头饰叠绘、缓存隔离、布料染色与回退。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.winter_dir = cls.assets / "skins" / "winter_hanfu"
        cls.base_rig = PuppetRenderer(cls.assets)

    def test_variant_rig_loads_real_winter_hanfu_and_renders_hidpi_cleanly(self):
        winter = variant_rig(
            self.base_rig,
            "winter_hanfu",
            asset_dir=self.winter_dir,
            overrides={
                "body": "body.webp",
                "left_foot": "left_foot.webp",
                "right_foot": "right_foot.webp",
                "head_accessory": "head_accessory.webp",
                "reader_image": "reader_winter.webp",
            },
            fabric_dye_hex="#a9c5d1",
        )
        self.assertIsNot(winter, self.base_rig)
        self.assertEqual(winter.skin_variant_key, "winter_hanfu")
        self.assertEqual(winter.fabric_dye_hex, "#a9c5d1")
        self.assertEqual(getattr(winter, "festival_key", ""), "")

        # 基础骨骼绝不被污染
        self.assertNotIn("head_accessory", self.base_rig.parts)
        self.assertIsNone(getattr(self.base_rig, "reader_image", None))

        # 全部件格式与跨工人契约属性校验（v4.1：提供整张纯净 head_open.webp 时直接替换并移除旧 head_accessory）
        for slot in ("body", "left_foot", "right_foot", "head_open", "left_hair", "right_hair"):
            self.assertIn(slot, winter.parts)
            img = winter.parts[slot]
            self.assertFalse(img.isNull())
            self.assertEqual(img.format(), QImage.Format_ARGB32_Premultiplied)
            self.assertIsNot(img, self.base_rig.parts.get(slot))
        self.assertNotIn("head_accessory", winter.parts)
        self.assertIsNotNone(winter.reader_image)
        self.assertFalse(winter.reader_image.isNull())
        self.assertEqual(winter.reader_image.format(), QImage.Format_ARGB32_Premultiplied)
        self.assertEqual(winter.reader_image.size().toTuple(), (1152, 768))

        # 150% HiDPI 完整渲染（含平视与转头 look_yaw 路径）
        pose_neutral = Pose()
        pose_yaw = Pose(look_yaw=0.45, head_angle=3.0)
        for pose in (pose_neutral, pose_yaw):
            frame_w = winter.render(270, pose, dpr=1.5, quant_px=0.55)
            frame_s = self.base_rig.render(270, pose, dpr=1.5, quant_px=0.55)
            self.assertFalse(frame_w.isNull())
            self.assertEqual(frame_w.devicePixelRatio(), 1.5)
            self.assertEqual(frame_w.size().toTuple(), (round(270 * 1.5), round(284 * 1.5)))
            # 四角透明像素严格 alpha == 0
            for cx, cy in (
                (0, 0),
                (frame_w.width() - 1, 0),
                (0, frame_w.height() - 1),
                (frame_w.width() - 1, frame_w.height() - 1),
            ):
                self.assertEqual(frame_w.pixelColor(cx, cy).alpha(), 0)
            self.assertNotEqual(frame_w, frame_s)

        # 验证纯冬装头饰替换在鬓角与头顶发夹区产生清晰可见变化，且缺失 head_open.webp 时保留旧 head_accessory 兜底
        fallback_winter = variant_rig(
            self.base_rig,
            "winter_hanfu",
            asset_dir=self.winter_dir,
            overrides={"body": "body.webp", "head_open": "__absent__.webp", "head_accessory": "head_accessory.webp"},
            fabric_dye_hex="#a9c5d1",
        )
        self.assertIn("head_accessory", fallback_winter.parts)
        f_pure = winter.render(512, pose_neutral, dpr=1.0)
        f_spring = self.base_rig.render(512, pose_neutral, dpr=1.0)
        # 鬓角发饰与顶部原黑粉发夹区应存在显著差异
        self.assertGreater(_diff_region(f_pure, f_spring, QRect(129, 30, 254, 210)), 500)

        # 缓存键纳入 skin_variant_key：同姿态下春装↔冬装切换 0 帧串图
        fresh_spring = PuppetRenderer(self.assets)
        fresh_winter = variant_rig(
            fresh_spring,
            "winter_hanfu",
            asset_dir=self.winter_dir,
            fabric_dye_hex="#a9c5d1",
        )
        cached_s = fresh_spring.render(270, pose_neutral, dpr=1.5, quant_px=0.65)
        cached_w = fresh_winter.render(270, pose_neutral, dpr=1.5, quant_px=0.65)
        self.assertNotEqual(cached_s, cached_w)
        # 若手工篡改 skin_variant_key 模拟同实例切变体，必须失效重绘而非复用旧帧
        fresh_winter.skin_variant_key = "winter_hanfu_v2"
        cached_w2 = fresh_winter.render(270, pose_neutral, dpr=1.5, quant_px=0.65)
        self.assertIsNot(cached_w2, cached_w)

        # 跨工人契约验证：FocusPerformance 自动读取 winter.reader_image 与 head_accessory
        from focus_performance import FocusPerformance
        study_winter = FocusPerformance(self.assets, winter)
        study_spring = FocusPerformance(self.assets, self.base_rig)
        fw_desk = study_winter.render(270, 1.0, dpr=1.5)
        fs_desk = study_spring.render(270, 1.0, dpr=1.5)
        self.assertFalse(fw_desk.isNull())
        self.assertEqual(fw_desk.pixelColor(0, 0).alpha(), 0)
        self.assertNotEqual(fw_desk, fs_desk)

    def test_variant_rig_missing_or_corrupt_body_falls_back_safely_and_shade_fabric_supports_hex(self):
        with tempfile.TemporaryDirectory(prefix="miku-winter-miss-") as tmp:
            empty_dir = Path(tmp) / "missing_winter"
            self.assertIs(
                variant_rig(self.base_rig, "winter_hanfu", asset_dir=empty_dir, fabric_dye_hex="#a9c5d1"),
                self.base_rig,
            )
            # 损坏 body.webp 同样安全回退原骨骼
            empty_dir.mkdir(parents=True, exist_ok=True)
            (empty_dir / "body.webp").write_bytes(b"NOT_A_VALID_WEBP")
            self.assertIs(
                variant_rig(self.base_rig, "winter_hanfu", asset_dir=empty_dir, fabric_dye_hex="#a9c5d1"),
                self.base_rig,
            )

        # _FABRIC 严格保持 6 大传统节日，不污染 painted_idle_festival._COSTUMES
        self.assertEqual(len(fc._FABRIC), 6)

        # shade_fabric 支持 winter_hanfu 键与直接 #RRGGBB 冰青色值，且输出严格一致
        swatch = QImage(32, 32, QImage.Format_ARGB32_Premultiplied)
        swatch.fill(Qt.transparent)
        with QPainter(swatch) as p:
            p.fillRect(4, 4, 24, 24, QColor(225, 232, 228, 255))
        dyed_by_key = shade_fabric(swatch, "winter_hanfu")
        dyed_by_hex = shade_fabric(swatch, "#a9c5d1")
        self.assertEqual(dyed_by_key, dyed_by_hex)
        self.assertNotEqual(dyed_by_key, swatch)
        # 冰青调应呈现蓝绿高于红，透明边保持 alpha == 0
        center = dyed_by_key.pixelColor(16, 16)
        self.assertGreater(center.blue(), center.red() + 10)
        self.assertEqual(dyed_by_key.pixelColor(0, 0).alpha(), 0)
        # 非法键原样返回
        self.assertIs(shade_fabric(swatch, "unknown_key_xyz"), swatch)


class SkinManifestV2AndSeasonalScheduleTests(unittest.TestCase):
    """验证 skin_manifest.json Schema v2、明制冬装元数据、可用性探针与换季调度。"""

    def tearDown(self):
        clear_skin_manifest_cache()

    def test_schema_v2_winter_hanfu_metadata_and_availability(self):
        manifest_path = ROOT / "assets" / "skin_manifest.json"
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema_version"], 2)
        self.assertEqual(raw, sm._FALLBACK_MANIFEST_DATA)

        manifest = load_skin_manifest(ROOT / "assets")
        self.assertEqual(manifest.schema_version, 2)
        self.assertIn("winter_hanfu", manifest.skins)

        winter = get_skin_spec("winter_hanfu", assets_root=ROOT / "assets")
        kimono = get_skin_spec("kimono", assets_root=ROOT / "assets")
        self.assertEqual(winter.display_name, "明制冬装")
        self.assertEqual(winter.short_label, "明制冬装")
        self.assertEqual(winter.aliases, ("winter", "winter_ming"))
        self.assertEqual(winter.renderer_kind, "puppet_variant")
        self.assertEqual(winter.asset_root, "skins/winter_hanfu")
        self.assertEqual(winter.required_files, ("body.webp",))
        for req_opt_key in ("head_open", "left_hair", "right_hair", "left_foot", "right_foot", "reader_image"):
            self.assertIn(req_opt_key, winter.optional_files)
        self.assertEqual(winter.fabric_dye_hex, "#a9c5d1")
        self.assertEqual(winter.ui_theme_key, "kimono")
        self.assertIsNone(winter.schedule_hours)
        self.assertEqual(winter.schedule_months, (11, 12, 1, 2))
        self.assertEqual(winter.schedule_priority, 5)
        self.assertTrue(winter.capabilities.supports_edge_dock)
        self.assertTrue(winter.capabilities.supports_weather_props)
        self.assertTrue(winter.capabilities.supports_festival_costume)
        self.assertFalse(winter.capabilities.supports_edge_swing)
        self.assertFalse(winter.capabilities.supports_idle_choreography)
        self.assertFalse(winter.capabilities.supports_hand_fan)
        self.assertFalse(winter.capabilities.supports_fufu)
        self.assertEqual(winter.gift_catalog, kimono.gift_catalog)
        self.assertEqual(winter.gift_reaction, kimono.gift_reaction)
        self.assertEqual(winter.action_picker, kimono.action_picker)
        self.assertEqual(winter.chat_switch_gesture, kimono.chat_switch_gesture)

        # 别名解析与资产探针
        self.assertEqual(normalize_skin_pref("winter", assets_root=ROOT / "assets"), "winter_hanfu")
        self.assertEqual(normalize_skin_pref("winter_ming", assets_root=ROOT / "assets"), "winter_hanfu")
        self.assertTrue(is_skin_available("winter_hanfu", ROOT / "assets"))
        self.assertTrue(is_skin_available("kimono", ROOT / "assets"))
        self.assertTrue(is_skin_available("pajama", ROOT / "assets"))

        with tempfile.TemporaryDirectory(prefix="miku-avail-") as tmp:
            empty_assets = Path(tmp)
            self.assertTrue(is_skin_available("kimono", empty_assets))
            self.assertFalse(is_skin_available("winter_hanfu", empty_assets))
            self.assertFalse(is_skin_available("pajama", empty_assets))

    def test_resolve_skin_for_hour_seasonal_and_legacy_compat(self):
        assets = ROOT / "assets"
        # 1) 冬季白天（11/12/1/2 月）-> 明制冬装
        for m in (11, 12, 1, 2):
            self.assertEqual(resolve_skin_for_hour(14, "auto", month=m, assets_dir=assets), "winter_hanfu")
            self.assertEqual(resolve_skin_for_hour(9, month=m, assets_dir=assets), "winter_hanfu")
            # 20:00–24:00 睡衣优先级 10 高于冬装优先级 5
            self.assertEqual(resolve_skin_for_hour(21, "auto", month=m, assets_dir=assets), "pajama")

        # 2) 春夏秋白天（3–10 月）-> 花间汉服；夜间仍穿睡衣
        for m in (3, 5, 7, 10):
            self.assertEqual(resolve_skin_for_hour(14, "auto", month=m, assets_dir=assets), "kimono")
            self.assertEqual(resolve_skin_for_hour(22, "auto", month=m, assets_dir=assets), "pajama")

        # 3) 缺冬装素材时冬季白天自动静默回退花间汉服
        with tempfile.TemporaryDirectory(prefix="miku-winter-fb-") as tmp:
            self.assertEqual(resolve_skin_for_hour(14, "auto", month=12, assets_dir=Path(tmp)), "kimono")

        # 4) 兼容旧调用（month=None）：昼间默认返回 kimono，夜间返回 pajama
        self.assertEqual(resolve_skin_for_hour(14, "auto", assets_root=assets), "kimono")
        self.assertEqual(resolve_skin_for_hour(21, "auto", assets_root=assets), "pajama")


class PipelineWinterAndFestivalOverlayTests(unittest.TestCase):
    """验证 PetSkinPipeline 冬装热切换、换季调度与节日叠加退出不掉回春装。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.base_rig = PuppetRenderer(cls.assets)

    def _make_stub_pet(self, *, assets_dir: Path | None = None):
        ctrl = SimpleNamespace(
            store=SimpleNamespace(settings={"skin": "auto", "daylight_lighting": False}),
            local_now=lambda: datetime(2026, 12, 15, 14, 0),
            active_mode="normal",
            closing=False,
            feedback_action=None,
            ambience=SimpleNamespace(umbrella=0.0),
            interrupt_action_feedback=MagicMock(),
        )
        pet = SimpleNamespace(
            controller=ctrl,
            skin_key="kimono",
            is_pajama=False,
            pajama_renderer=None,
            base_renderer=self.base_rig,
            renderer=self.base_rig,
            festival="",
            comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=MagicMock()),
            activity_renderer=object(),
            sleep_gestures=object(),
            peek_cache=None,
            edge=None,
            edge_glide=None,
            hand_fan=SimpleNamespace(lift=0.0, reset=MagicMock()),
            frame_scheduler=SimpleNamespace(boost=MagicMock(), note_activity=MagicMock()),
            timer=object(),
            rendered=QImage(),
            isVisible=lambda: True,
            stop_pajama_action=MagicMock(),
            leave_edge=MagicMock(),
            interrupt_fufu=MagicMock(),
            interrupt_idle_choreography=MagicMock(),
            _close_swing_stage=MagicMock(),
            update=MagicMock(),
        )
        pipe = PetSkinPipeline(pet, assets_dir=assets_dir or self.assets)
        pet.skin_pipeline = pipe
        pet.set_skin = pipe.set_skin
        ctrl.pet = pet
        ctrl._apply_resolved_skin = lambda target: pet.set_skin(target)
        return pet, ctrl, pipe

    def test_winter_festival_overlay_exits_back_to_winter_hanfu_not_spring(self):
        pet, ctrl, pipe = self._make_stub_pet()

        # 1) 切至明制冬装：保留原始春装 base_renderer，skin_base_renderer 与 renderer 指向冬装变体
        actual = pipe.set_skin("winter_hanfu")
        self.assertEqual(actual, "winter_hanfu")
        self.assertEqual(pet.skin_key, "winter_hanfu")
        self.assertIs(pet.base_renderer, self.base_rig)
        winter_rig = pet.skin_base_renderer
        self.assertIsNot(winter_rig, self.base_rig)
        self.assertIs(pet.renderer, winter_rig)
        self.assertEqual(winter_rig.skin_variant_key, "winter_hanfu")

        # 2) 冬装状态下叠加春节节日装（v4.1 D4=A：节日优先但基于春装底板干净隔离，零冬装头饰/蓝靴混搭）
        pipe.set_festival("new_year")
        self.assertEqual(pet.festival, "new_year")
        self.assertIsNot(pet.renderer, winter_rig)
        self.assertEqual(getattr(pet.renderer, "festival_key", ""), "new_year")
        self.assertEqual(getattr(pet.renderer, "skin_variant_key", ""), "")
        self.assertNotIn("head_accessory", pet.renderer.parts)

        # 3) 退出节日装：必须还原为 winter_hanfu（pet.skin_base_renderer），绝不误掉回春装 pet.base_renderer！
        pipe.set_festival("")
        self.assertEqual(pet.festival, "")
        self.assertIs(pet.renderer, winter_rig)
        self.assertIsNot(pet.renderer, pet.base_renderer)
        self.assertEqual(pet.skin_key, "winter_hanfu")

        # 4) 切回春装花间汉服 -> 恢复原 base_renderer
        self.assertEqual(pipe.set_skin("kimono"), "kimono")
        self.assertIs(pet.skin_base_renderer, self.base_rig)
        self.assertIs(pet.renderer, self.base_rig)

        # 5) sync_skin_schedule 换季自动切换：冬季白天 -> winter_hanfu；夏季白天 -> kimono
        self.assertEqual(sync_skin_schedule(ctrl, wall=datetime(2026, 12, 15, 14, 0)), "winter_hanfu")
        self.assertIs(pet.renderer, pet.skin_base_renderer)
        self.assertEqual(sync_skin_schedule(ctrl, wall=datetime(2026, 7, 15, 14, 0)), "kimono")
        self.assertIs(pet.renderer, self.base_rig)

    def test_set_skin_missing_winter_assets_falls_back_to_kimono(self):
        with tempfile.TemporaryDirectory(prefix="miku-pipe-fb-") as tmp:
            pet, _, pipe = self._make_stub_pet(assets_dir=Path(tmp))
            self.assertEqual(pipe.set_skin("winter_hanfu"), "kimono")
            self.assertEqual(pet.skin_key, "kimono")
            self.assertIs(pet.renderer, self.base_rig)


class SpecialDaysAndSevenHooksTests(unittest.TestCase):
    """验证 miku_core/special_days.py 零 PySide6 及 39 Day 7 处挂点的静默与自动激活契约。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_special_days_module_has_zero_pyside6_dependency(self):
        src = (ROOT / "miku_core" / "special_days.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("PySide6", imported)
        self.assertNotIn("PyQt6", imported)

        # 纯净子进程验证零 Qt 副作用
        code = (
            "import sys; import miku_core.special_days; "
            "qt = [m for m in sys.modules if m == 'PySide6' or m.startswith('PySide6.')]; "
            "assert not qt, f'unexpected Qt: {qt}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_birthday_active_and_39_day_silent_without_assets_then_activates_with_manifest(self):
        day_bday = datetime(2026, 8, 31, 12, 0)
        day_39 = datetime(2026, 3, 9, 12, 0)

        # 基础注册表核验
        self.assertEqual(MIKU_BIRTHDAY, (8, 31))
        self.assertEqual(ANNUAL_SPECIAL_DAYS["miku_birthday"], (8, 31))
        self.assertEqual(ANNUAL_SPECIAL_DAYS["miku_39_day"], (3, 9))
        self.assertEqual({s.key for s in SPECIAL_DAYS}, {"miku_birthday", "miku_39_day"})
        for spec in SPECIAL_DAYS:
            self.assertIsInstance(spec, SpecialDaySpec)

        # 1) 默认仓库资产目录（无 39_day 素材）：8.31 激活，3.9 100% 静默零占位
        self.assertTrue(is_special_day_ready("miku_birthday"))
        self.assertFalse(is_special_day_ready("miku_39_day"))
        self.assertEqual([s.key for s in list_active_special_days()], ["miku_birthday"])
        self.assertEqual(special_day_for_date(day_bday).key, "miku_birthday")
        self.assertIsNone(special_day_for_date(day_39))

        with tempfile.TemporaryDirectory(prefix="miku-39-test-") as tmp:
            tmp_root = Path(tmp)
            agenda = Agenda(tmp_root / "data")
            (tmp_root / "data").mkdir(parents=True, exist_ok=True)
            mock_assets = tmp_root / "assets"
            mock_assets.mkdir(parents=True, exist_ok=True)

            # ---- 全部 7 处挂点在 3.9 无素材时 100% 静默零占位 ----
            # Hook 1: agenda.py
            facts_bday = agenda.desktop_facts(day_bday, 120, assets_dir=mock_assets)
            self.assertTrue(facts_bday["miku_birthday_today"])
            self.assertEqual(facts_bday["special_day_today"], "miku_birthday")
            facts_39_silent = agenda.desktop_facts(day_39, 120, assets_dir=mock_assets)
            self.assertFalse(facts_39_silent["miku_birthday_today"])
            self.assertEqual(facts_39_silent["special_day_today"], "")

            # Hook 2: festival_calendar.py（绝不污染 6 大传统节）
            self.assertEqual(len(FESTIVAL_NAMES), 6)
            self.assertEqual(festival_on(day_39), "")
            self.assertEqual(special_day_on(day_bday, assets_dir=mock_assets), "miku_birthday")
            self.assertEqual(special_day_on(day_39, assets_dir=mock_assets), "")

            # Hook 3: festival_interactions.py
            fi = object.__new__(FestivalInteractions)
            fi.c = SimpleNamespace(local_now=lambda: day_39)
            fi.pet = SimpleNamespace(skin_pipeline=SimpleNamespace(assets_dir=mock_assets))
            fi.special_day_key = ""
            self.assertEqual(fi.sync_special_day(day_39), "")
            self.assertFalse(fi.is_special_day_active())

            # Hook 4: miku_render/vocaloid_fx.py（未激活零拷贝）
            self.assertEqual(special_day_fx_key(day_bday, assets_dir=mock_assets), "birthday")
            self.assertEqual(special_day_fx_key(day_39, assets_dir=mock_assets), "")
            blank = QImage(160, 174, QImage.Format_ARGB32_Premultiplied)
            blank.fill(Qt.transparent)
            self.assertIs(apply_vocaloid_overlays(blank, phase=1.0, special_day_fx=""), blank)

            # Hook 5: scene_mode_manager.py
            voice_calls: list[tuple[str, dict]] = []
            wall_ref = [day_39]
            ctrl = SimpleNamespace(
                closing=False,
                transition_kind=None,
                paused=False,
                manual_hidden=False,
                speech_suppressed=False,
                meeting_dnd_active=False,
                active_mode="normal",
                pet=SimpleNamespace(isVisible=lambda: True, skin_pipeline=SimpleNamespace(assets_dir=mock_assets)),
                local_now=lambda: wall_ref[0],
                play_voice_event=lambda cat, **kw: (voice_calls.append((cat, kw)), True)[1],
            )
            mgr = SceneModeManager(ctrl)
            self.assertFalse(mgr.maybe_play_special_day_greeting())
            self.assertEqual(voice_calls, [])

            # Hook 6: miku_core/vocaloid_eggs.py（无专属词时无缝走原逻辑）
            egg = VocaloidEggRecognizer()
            m_plain = egg.match("39 Music!", now=100.0, day_iso="2026-03-09", special_day_key="")
            self.assertIsNotNone(m_plain)
            self.assertIn(m_plain.line, m_plain.song.lines)

            # Hook 7: desktop_state.py（无素材时不向聊天上下文透传 39 Day）
            ds = DesktopState()
            snap_silent = ds.snapshot(10.0, day_39, "normal", "absent", "", agenda, assets_dir=mock_assets)
            self.assertEqual(snap_silent.get("special_day_today", ""), "")
            text_silent = summary_text({"desktop": snap_silent})
            self.assertNotIn("39 Day", text_silent)
            self.assertNotIn("今日特别纪念日", text_silent)

            # ---- 放齐 mock special-days/39_day/manifest.json 后：全部 7 处挂点零改代码自动激活 ----
            manifest_39 = mock_assets / "special-days" / "39_day" / "manifest.json"
            manifest_39.parent.mkdir(parents=True, exist_ok=True)
            manifest_39.write_text('{"version": 1, "key": "miku_39_day"}', encoding="utf-8")

            self.assertTrue(is_special_day_ready("miku_39_day", assets_dir=mock_assets))
            self.assertEqual(
                [s.key for s in list_active_special_days(assets_dir=mock_assets)],
                ["miku_birthday", "miku_39_day"],
            )
            self.assertEqual(special_day_for_date(day_39, assets_dir=mock_assets).key, "miku_39_day")

            # Hook 1
            facts_39_on = agenda.desktop_facts(day_39, 120, assets_dir=mock_assets)
            self.assertEqual(facts_39_on["special_day_today"], "miku_39_day")

            # Hook 2（仍绝不污染 festival_on）
            self.assertEqual(festival_on(day_39), "")
            self.assertEqual(special_day_on(day_39, assets_dir=mock_assets), "miku_39_day")

            # Hook 3
            self.assertEqual(fi.sync_special_day(day_39), "miku_39_day")
            self.assertTrue(fi.is_special_day_active("miku_39_day"))

            # Hook 4
            fx_k = special_day_fx_key(day_39, assets_dir=mock_assets)
            self.assertEqual(fx_k, "miku_39_day")
            drawn = apply_vocaloid_overlays(blank, phase=1.0, special_day_fx=fx_k)
            self.assertIsNot(drawn, blank)
            self.assertNotEqual(bytes(drawn.constBits()), bytes(blank.constBits()))

            # Hook 5（当日播放一次且自动去重）
            self.assertTrue(mgr.maybe_play_special_day_greeting())
            self.assertEqual(len(voice_calls), 1)
            self.assertEqual(voice_calls[0][0], "miku_39_day_greeting")
            self.assertFalse(mgr.maybe_play_special_day_greeting())

            # Hook 6（预留专属纪念日台词位生效，未配置专属词的曲目无缝回落）
            egg_39 = VocaloidEggRecognizer(
                special_day_lines={"miku_39_day": {"39_music": ("39 Day 快乐！谢谢你一直陪着我听歌♪",)}}
            )
            hit_39 = egg_39.match("39 Music!", now=200.0, day_iso="2026-03-09", special_day_key="miku_39_day")
            self.assertIsNotNone(hit_39)
            self.assertEqual(hit_39.line, "39 Day 快乐！谢谢你一直陪着我听歌♪")
            hit_other = egg_39.match("千本樱", now=3000.0, day_iso="2026-03-09", special_day_key="miku_39_day")
            self.assertIsNotNone(hit_other)
            self.assertIn(hit_other.line, hit_other.song.lines)

            # Hook 7
            snap_on = ds.snapshot(20.0, day_39, "normal", "absent", "", agenda, assets_dir=mock_assets)
            self.assertEqual(snap_on["special_day_today"], "miku_39_day")
            parsed = json.loads(summary_text({"desktop": snap_on}))
            self.assertEqual(parsed.get("今日特别纪念日"), "39 Day")

    def test_winter_hanfu_files_contain_zero_forbidden_official_wording(self):
        # 动态拼接校验词，确保本测试文件自身同样零字面出现
        forbidden = (
            "snow" + " " + "miku",
            "雪" + "未" + "来",
            "公" + "式" + "服",
        )
        targets = (
            ROOT / "assets" / "skin_manifest.json",
            ROOT / "skin_manifest.py",
            ROOT / "festival_costume.py",
            ROOT / "rig.py",
            ROOT / "pet_skin_pipeline.py",
            ROOT / "miku_core" / "special_days.py",
            ROOT / "tests" / "test_v40_phase3_winter_and_special_days.py",
        )
        for fp in targets:
            text = fp.read_text(encoding="utf-8").casefold()
            for token in forbidden:
                self.assertNotIn(token, text, f"{fp.name} 严禁包含非原创字样: {token!r}")


if __name__ == "__main__":
    unittest.main()

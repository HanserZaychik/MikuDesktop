# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 2-A 专项单元测试：
1. 明制冬装 skin_manifest.json 与内置兜底表双同步（能力开关精准收敛 + optional_files 全量登记）；
2. 纯净冬装 head_open/left_hair/right_hair 替换、无 head_accessory 重影、旧头饰向后兼容兜底、
   skin_assets_dir 契约与 bare_garment 无袖躯干优先直读及轻量缓存；
3. rig.PuppetRenderer.draw_neck_collar_ao 下颌-白毛领动态接触 AO（低头加深/抬头压暗颈柱/透明背景 0px 渗灰）；
4. D4=A 节日装干净隔离（costume_rig + PetSkinPipeline.set_skin/set_festival + supports_festival_costume=False 守卫）；
5. 3 处能力开关盲区补齐（hand_fan 触发与渲染守卫、action_picker 过滤、perform_action 拦阻）及 MotionPreview 冬装同步。
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from autonomy_scheduler import step_pet_daily_frame
from companion import ACTION_LABELS, IDLE_CHOREOGRAPHY
import festival_costume as fc
from festival_costume import bare_garment, costume_rig, variant_rig
from hand_fan import FanMotion
import main
from motion import Pose
from motion_preview import MotionPreview, PreviewStage
from pet_skin_pipeline import (
    PetSkinPipeline,
    action_picker_payload_for_skin,
    is_motion_action_allowed_for_pet,
)
from rig import PuppetRenderer
import skin_manifest as sm
from skin_manifest import (
    clear_skin_manifest_cache,
    get_skin_capabilities,
    get_skin_spec,
    load_skin_manifest,
)


def _luma(c: QColor) -> float:
    return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()


class WinterManifestV41Tests(unittest.TestCase):
    """验证 v4.1 明制冬装能力收敛、optional_files 双同步与主文件行数红线。"""

    def tearDown(self):
        clear_skin_manifest_cache()

    def test_manifest_json_and_fallback_parity_and_winter_capabilities(self):
        manifest_path = ROOT / "assets" / "skin_manifest.json"
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(raw, sm._FALLBACK_MANIFEST_DATA)

        manifest = load_skin_manifest(ROOT / "assets")
        self.assertEqual(manifest.schema_version, 2)
        winter = get_skin_spec("winter_hanfu", assets_root=ROOT / "assets")
        caps = get_skin_capabilities("winter_hanfu", assets_root=ROOT / "assets")

        # 保留能力
        self.assertTrue(caps.supports_edge_dock)
        self.assertTrue(caps.supports_window_sitting)
        self.assertTrue(caps.supports_weather_props)
        self.assertTrue(caps.supports_festival_costume)
        self.assertTrue(caps.supports_dirty_pose_skip)
        # 精准收敛关闭的 4 项春装穿帮 / 暂隔离能力
        self.assertFalse(caps.supports_edge_swing)
        self.assertFalse(caps.supports_idle_choreography)
        self.assertFalse(caps.supports_hand_fan)
        self.assertFalse(caps.supports_fufu)

        # optional_files 完整声明并逐一在磁盘就绪
        expected_opt = {
            "head_open": "head_open.webp",
            "left_hair": "left_hair.webp",
            "right_hair": "right_hair.webp",
            "left_foot": "left_foot.webp",
            "right_foot": "right_foot.webp",
            "bare_body": "bare_body.webp",
            "bare_body_right": "bare_body_right.webp",
            "hug_folded_sleeve": "hug_folded_sleeve.webp",
            "sleep_sleeves": "sleep_sleeves.webp",
            "head_accessory": "head_accessory.webp",
            "reader_image": "reader_winter.webp",
        }
        self.assertEqual(winter.optional_files, expected_opt)
        winter_dir = ROOT / "assets" / "skins" / "winter_hanfu"
        for rel in expected_opt.values():
            fp = winter_dir / rel
            self.assertTrue(fp.is_file() and fp.stat().st_size > 0, f"缺少冬装资产: {fp}")

    def test_main_py_line_budget_and_zero_forbidden_wording(self):
        main_lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(main_lines), 1490, f"main.py 超出 1490 行硬红线: {len(main_lines)}")

        forbidden = (
            "snow" + " " + "miku",
            "雪" + "未" + "来",
            "公" + "式" + "服",
        )
        for rel in (
            "assets/skin_manifest.json",
            "skin_manifest.py",
            "festival_costume.py",
            "rig.py",
            "pet_skin_pipeline.py",
            "autonomy_scheduler.py",
            "motion_preview.py",
            "tests/test_v41_phase2_winter_core_and_gates.py",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8").casefold()
            for token in forbidden:
                self.assertNotIn(token, text, f"{rel} 不应包含禁用词条: {token!r}")


class WinterVariantBareGarmentAndAOTests(unittest.TestCase):
    """验证纯净头/双马尾替换、向后兼容兜底、bare_garment 与下颌-毛领动态 AO。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.winter_dir = cls.assets / "skins" / "winter_hanfu"
        cls.base_rig = PuppetRenderer(cls.assets)
        cls.base_rig.warm_expression_assets()
        cls.winter_rig = variant_rig(
            cls.base_rig,
            "winter_hanfu",
            asset_dir=cls.winter_dir,
            fabric_dye_hex="#a9c5d1",
        )

    def test_variant_rig_replaces_head_and_twintails_without_head_accessory_ghosting(self):
        w = self.winter_rig
        self.assertIsNot(w, self.base_rig)
        self.assertEqual(w.skin_variant_key, "winter_hanfu")
        self.assertEqual(w.skin_assets_dir, self.winter_dir)
        self.assertEqual(getattr(w, "festival_key", ""), "")

        # 成功加载 head_open.webp 时必须移除 head_accessory，避免双层重影
        self.assertNotIn("head_accessory", w.parts)
        for slot in ("body", "head_open", "left_hair", "right_hair", "left_foot", "right_foot"):
            self.assertIn(slot, w.parts)
            img = w.parts[slot]
            self.assertFalse(img.isNull())
            self.assertEqual(img.format(), QImage.Format_ARGB32_Premultiplied)
            self.assertIsNot(img, self.base_rig.parts[slot])
            self.assertEqual(img.size(), self.base_rig.parts[slot].size())

        # 基础骨骼未被污染
        self.assertNotIn("head_accessory", self.base_rig.parts)
        self.assertIsNone(getattr(self.base_rig, "skin_assets_dir", None))

        # 眨眼、转头与气鼓鼓均正常渲染，且气鼓鼓 pout_base 基于冬装 head_open 重建而非沿用春装头
        self.assertIsNot(w.pout_base, self.base_rig.pout_base)
        for pose in (
            Pose(),
            Pose(blink=0.5),
            Pose(blink=1.0),
            Pose(look_yaw=0.45, head_angle=3.0),
            Pose(irritation=0.85),
        ):
            frame = w.render(270, pose, dpr=1.5, quant_px=0.45)
            self.assertFalse(frame.isNull())
            self.assertEqual(frame.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(frame.pixelColor(frame.width() - 1, frame.height() - 1).alpha(), 0)

    def test_variant_rig_head_accessory_fallback_when_head_open_absent(self):
        with tempfile.TemporaryDirectory(prefix="miku-v41-acc-fb-") as tmp:
            tmp_dir = Path(tmp)
            shutil.copy2(self.winter_dir / "body.webp", tmp_dir / "body.webp")
            shutil.copy2(self.winter_dir / "head_accessory.webp", tmp_dir / "head_accessory.webp")
            legacy = variant_rig(self.base_rig, "winter_hanfu", asset_dir=tmp_dir)
            self.assertIs(legacy.parts["head_open"], self.base_rig.parts["head_open"])
            self.assertIn("head_accessory", legacy.parts)
            self.assertFalse(legacy.parts["head_accessory"].isNull())

    def test_bare_garment_prefers_winter_assets_with_cache_and_safe_copy(self):
        fc._load_bare_garment_cached.cache_clear()
        full_img = bare_garment(self.winter_rig)
        right_kw = bare_garment(self.winter_rig, right_only=True)
        right_pos = bare_garment(self.winter_rig, True)

        expected_full = QImage(str(self.winter_dir / "bare_body.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        expected_right = QImage(str(self.winter_dir / "bare_body_right.webp")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.assertEqual(full_img.format(), QImage.Format_ARGB32_Premultiplied)
        self.assertEqual(right_kw.format(), QImage.Format_ARGB32_Premultiplied)
        self.assertEqual(full_img, expected_full)
        self.assertEqual(right_kw, expected_right)
        self.assertEqual(right_pos, expected_right)
        self.assertNotEqual(full_img, right_kw)

        # 验证轻量缓存命中且外部涂改返回图不会污染缓存
        info_before = fc._load_bare_garment_cached.cache_info()
        self.assertGreaterEqual(info_before.hits, 1)
        full_img.setPixelColor(577, 100, QColor(255, 0, 0, 255))
        full_again = bare_garment(self.winter_rig)
        self.assertEqual(full_again, expected_full)

        # 无 skin_assets_dir 的基础春装骨骼回落旧 _sleeveless_mask 管线
        spring_bare = bare_garment(self.base_rig)
        self.assertEqual(spring_bare.size(), self.base_rig.parts["body"].size())
        self.assertEqual(spring_bare.format(), QImage.Format_ARGB32_Premultiplied)

    def test_draw_neck_collar_ao_zero_bleed_and_dynamic_pose_response(self):
        # 1) 纯透明画布上调用 draw_neck_collar_ao 必须保持 0px 渗灰
        empty = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        empty.fill(Qt.transparent)
        with QPainter(empty) as p:
            self.winter_rig.draw_neck_collar_ao(p, Pose(head_y=2.5, head_angle=4.0))
        self.assertEqual(sum(1 for b in bytes(empty.constBits()) if b != 0), 0)

        # 2) 在冬装 body 上对比：无 AO / 中性 / 低头 / 抬头
        def _body_with_ao(rig_obj, pose, *, apply_ao=True):
            canvas = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.transparent)
            with QPainter(canvas) as p:
                rig_obj._body(p, pose)
                if apply_ao:
                    rig_obj.draw_neck_collar_ao(p, pose)
            return canvas

        c_plain = _body_with_ao(self.winter_rig, Pose(), apply_ao=False)
        c_neutral = _body_with_ao(self.winter_rig, Pose(), apply_ao=True)
        c_nod = _body_with_ao(self.winter_rig, Pose(head_y=3.0), apply_ao=True)
        c_lift = _body_with_ao(self.winter_rig, Pose(head_y=-3.0), apply_ao=True)

        # 透明区域（画布左上及身侧外部）0 渗漏
        for img in (c_neutral, c_nod, c_lift):
            self.assertEqual(img.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(img.pixelColor(120, 219).alpha(), 0)
            self.assertEqual(img.pixelColor(392, 219).alpha(), 0)

        # 毛领正中 (256, 220)：中性比无 AO 更暗且呈冷灰蓝，低头更深，抬头变淡
        p_plain = c_plain.pixelColor(256, 220)
        p_neutral = c_neutral.pixelColor(256, 220)
        p_nod = c_nod.pixelColor(256, 220)
        p_lift = c_lift.pixelColor(256, 220)
        self.assertLess(_luma(p_neutral), _luma(p_plain) - 20.0)
        self.assertGreaterEqual(p_neutral.blue(), p_neutral.red())
        self.assertLess(_luma(p_nod), _luma(p_neutral) - 3.0)
        self.assertGreater(_luma(p_lift), _luma(p_neutral) + 15.0)

        # 上颈柱 (256, 207)：抬头时压暗幅度大于中性
        self.assertLess(_luma(c_lift.pixelColor(256, 207)), _luma(c_neutral.pixelColor(256, 207)) - 10.0)

        # 3) 春装与节日装下 draw_neck_collar_ao 严格空操作
        s_plain = _body_with_ao(self.base_rig, Pose(), apply_ao=False)
        s_ao = _body_with_ao(self.base_rig, Pose(), apply_ao=True)
        self.assertEqual(s_plain, s_ao)

        fest = costume_rig(self.winter_rig, "christmas")
        f_plain = _body_with_ao(fest, Pose(), apply_ao=False)
        f_ao = _body_with_ao(fest, Pose(), apply_ao=True)
        self.assertEqual(f_plain, f_ao)


class FestivalIsolationAndGatesTests(unittest.TestCase):
    """验证 D4=A 节日隔离、3 处能力盲区补齐与 MotionPreview 冬装同步。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.winter_dir = cls.assets / "skins" / "winter_hanfu"
        cls.base_rig = PuppetRenderer(cls.assets)
        cls.winter_rig = variant_rig(
            cls.base_rig,
            "winter_hanfu",
            asset_dir=cls.winter_dir,
            fabric_dye_hex="#a9c5d1",
        )

    def tearDown(self):
        clear_skin_manifest_cache()

    def _make_stub_pet(self, *, assets_dir: Path | None = None):
        ctrl = SimpleNamespace(
            store=SimpleNamespace(settings={"skin": "auto", "daylight_lighting": False}),
            local_now=lambda: datetime(2026, 12, 15, 14, 0),
            active_mode="normal",
            closing=False,
            feedback_action=None,
            ambience=SimpleNamespace(umbrella=0.0),
            interrupt_action_feedback=MagicMock(),
            voice_until=0.0,
            player=None,
            motion_preview=None,
        )
        pet = SimpleNamespace(
            controller=ctrl,
            skin_key="kimono",
            is_pajama=False,
            pajama_renderer=None,
            base_renderer=self.base_rig,
            skin_base_renderer=self.base_rig,
            renderer=self.base_rig,
            festival="",
            pose=Pose(),
            phase=0.0,
            state="idle",
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=MagicMock()),
            activity_renderer=object(),
            sleep_gestures=object(),
            peek_cache=None,
            edge=None,
            edge_glide=None,
            hand_fan=FanMotion(),
            frame_scheduler=SimpleNamespace(boost=MagicMock(), note_activity=MagicMock()),
            timer=object(),
            rendered=QImage(),
            width=lambda: 270,
            x=lambda: 0,
            world_x=0.0,
            devicePixelRatioF=lambda: 1.5,
            weather_visible=lambda: True,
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
        return pet, ctrl, pipe

    def test_d4a_costume_rig_and_pipeline_isolate_festival_from_winter_hanfu(self):
        # 1) 直接调用 costume_rig(winter_rig, "christmas") 彻底剥离冬装头/发/靴
        xmas = costume_rig(self.winter_rig, "christmas")
        self.assertEqual(xmas.festival_key, "christmas")
        self.assertEqual(getattr(xmas, "skin_variant_key", ""), "")
        self.assertIsNone(getattr(xmas, "skin_assets_dir", None))
        self.assertEqual(getattr(xmas, "fabric_dye_hex", ""), "")
        self.assertIsNone(getattr(xmas, "reader_image", None))
        self.assertNotIn("head_accessory", xmas.parts)
        for slot in ("head_open", "left_hair", "right_hair", "left_foot", "right_foot"):
            self.assertIs(xmas.parts[slot], self.base_rig.parts[slot], f"节日装不得残留冬装部件: {slot}")

        # 2) PetSkinPipeline: 冬装 -> 叠加春节 -> 退出春节回归冬装
        pet, _, pipe = self._make_stub_pet()
        self.assertEqual(pipe.set_skin("winter_hanfu"), "winter_hanfu")
        winter_ref = pet.skin_base_renderer
        self.assertEqual(winter_ref.skin_variant_key, "winter_hanfu")

        pipe.set_festival("new_year")
        self.assertEqual(pet.festival, "new_year")
        self.assertEqual(getattr(pet.renderer, "festival_key", ""), "new_year")
        self.assertEqual(getattr(pet.renderer, "skin_variant_key", ""), "")
        self.assertIsNone(getattr(pet.renderer, "skin_assets_dir", None))
        self.assertIs(pet.renderer.parts["head_open"], self.base_rig.parts["head_open"])
        self.assertIs(pet.renderer.parts["left_foot"], self.base_rig.parts["left_foot"])

        pipe.set_festival("")
        self.assertEqual(pet.festival, "")
        self.assertIs(pet.renderer, winter_ref)
        self.assertEqual(pet.renderer.skin_variant_key, "winter_hanfu")

        # 3) 节日已激活时从春装切换至冬装：skin_base_renderer 记住冬装，renderer 保持干净节日装
        pipe.set_skin("kimono")
        pipe.set_festival("christmas")
        pipe.set_skin("winter_hanfu")
        self.assertEqual(pet.skin_base_renderer.skin_variant_key, "winter_hanfu")
        self.assertEqual(getattr(pet.renderer, "festival_key", ""), "christmas")
        self.assertEqual(getattr(pet.renderer, "skin_variant_key", ""), "")

    def test_supports_festival_costume_false_preserves_skin_base_renderer(self):
        custom_manifest = json.loads(json.dumps(sm._FALLBACK_MANIFEST_DATA))
        for item in custom_manifest["skins"]:
            if item["key"] == "winter_hanfu":
                item["capabilities"]["supports_festival_costume"] = False
        with tempfile.TemporaryDirectory(prefix="miku-v41-nofest-") as tmp:
            tmp_assets = Path(tmp)
            (tmp_assets / "skin_manifest.json").write_text(
                json.dumps(custom_manifest, ensure_ascii=False), encoding="utf-8"
            )
            dst_winter = tmp_assets / "skins" / "winter_hanfu"
            dst_winter.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.winter_dir / "body.webp", dst_winter / "body.webp")

            pet, _, pipe = self._make_stub_pet(assets_dir=tmp_assets)
            self.assertEqual(pipe.set_skin("winter_hanfu"), "winter_hanfu")
            winter_ref = pet.skin_base_renderer
            pipe.set_festival("new_year")
            self.assertIs(pet.renderer, winter_ref)
            self.assertEqual(getattr(pet.renderer, "festival_key", ""), "")

            # 即使节日前已激活，切入 supports_festival_costume=False 皮肤也不覆盖服装
            pipe.set_skin("kimono")
            self.assertEqual(getattr(pet.renderer, "festival_key", ""), "new_year")
            pipe.set_skin("winter_hanfu")
            self.assertIs(pet.renderer, pet.skin_base_renderer)
            self.assertEqual(getattr(pet.renderer, "festival_key", ""), "")

    def test_hand_fan_blind_spots_guarded_in_scheduler_and_daily_frame(self):
        # 1) daily_frame 在冬装下即使 hand_fan.lift > 0 也绝不调用 render_fanning
        pet, _, pipe = self._make_stub_pet()
        pipe.set_skin("winter_hanfu")
        pet.hand_fan.lift = 1.0
        with patch("hand_fan.render_fanning", side_effect=AssertionError("冬装禁止渲染摇团扇")):
            frame = pipe.daily_frame(10.0)
            self.assertFalse(frame.isNull())

        # 2) autonomy_scheduler.step_pet_daily_frame 在冬装炎热下绝不抬起团扇；春装炎热下正常抬起
        def _run_tick(skin_key: str) -> float:
            now = 100.0
            fan = FanMotion()
            ambience = SimpleNamespace(
                umbrella=0.0,
                umbrella_pose=lambda atm, dt, free: 0.0,
            )
            ctrl = SimpleNamespace(
                active_mode="normal",
                closing=False,
                paused=False,
                manual_hidden=False,
                ambience=ambience,
                store=SimpleNamespace(settings={"roam": False, "idle_gestures": False}),
                panel=SimpleNamespace(isVisible=lambda: False),
                bridge=SimpleNamespace(busy=False),
                last_idle=0.0,
                conversation_busy=lambda t: False,
                local_now=lambda: datetime(2026, 12, 15, 14, 0),
                update_visibility=MagicMock(),
            )
            stub_pet = SimpleNamespace(
                controller=ctrl,
                skin_key=skin_key,
                is_pajama=False,
                pajama_action=None,
                pajama_exit_action=None,
                renderer=self.winter_rig if skin_key == "winter_hanfu" else self.base_rig,
                last_frame=now - 0.1,
                dragging=False,
                ambient_suppressed=False,
                work_mode=False,
                _update_work_fade=MagicMock(),
                edge=None,
                edge_glide=None,
                peek_out=None,
                touch_mood=SimpleNamespace(level=lambda t: 0.0, held_pout=lambda t: 0.0),
                throw_arc=None,
                carry_velocity=QPoint(0, 0),
                last_drag_pos=None,
                velocity=0.0,
                target_x=None,
                world_x=100.0,
                x=lambda: 100,
                y=lambda: 100,
                width=lambda: 270,
                height=lambda: 284,
                area=lambda: QRect(0, 0, 1920, 1040),
                geometry=lambda: QRect(100, 100, 270, 284),
                move=MagicMock(),
                next_move=now + 60.0,
                until=now + 60.0,
                next_pose=now + 60.0,
                state="idle",
                phase=0.0,
                pose=Pose(),
                bubble=SimpleNamespace(isVisible=lambda: False),
                pointer_gaze=lambda t: (0.0, 0.0),
                update_gestures=MagicMock(),
                weather_visible=lambda: True,
                atmosphere="heat",
                motion=SimpleNamespace(fufu_active=False),
                comfort=SimpleNamespace(kind=None),
                press=None,
                pending_action="none",
                action_busy_until=0.0,
                cpu_fan_until=now + 30.0,
                hand_fan=fan,
                finish_action_tick=MagicMock(),
                place_bubble=MagicMock(),
                frame_scheduler=SimpleNamespace(
                    decide_daily_interval=lambda *a, **kw: 16,
                    apply=MagicMock(),
                    daily_quant_px=lambda *a, **kw: 0.0,
                ),
                timer=object(),
                isVisible=lambda: False,
                rendered=QImage(),
                celebration_until=0.0,
            )
            step_pet_daily_frame(stub_pet, now, 0.1)
            return fan.lift

        self.assertEqual(_run_tick("winter_hanfu"), 0.0)
        self.assertGreater(_run_tick("kimono"), 0.0)

    def test_action_picker_and_perform_action_filter_unsupported_winter_actions(self):
        with tempfile.TemporaryDirectory(prefix="miku-v41-ctrl-") as tmp:
            with patch.object(main.native, "IS_WINDOWS", False):
                args = SimpleNamespace(
                    data_dir=Path(tmp),
                    offline=True,
                    smoke_test=True,
                    show_panel=False,
                )
                c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 15, 14, 0))
                c.tick_timer.stop()
                c.pet.timer.stop()
                try:
                    self.assertEqual(c.pet.skin_key, "winter_hanfu")
                    # 1) action_picker_payload_for_skin 在冬装下剔除 hug_fufu 与四幕编舞
                    w_actions, w_preview, w_hint = action_picker_payload_for_skin(c)
                    self.assertTrue(w_preview)
                    self.assertIsNone(w_hint)
                    self.assertNotIn("hug_fufu", w_actions)
                    for choreo in IDLE_CHOREOGRAPHY:
                        self.assertNotIn(choreo, w_actions)
                    self.assertIn("greet", w_actions)
                    self.assertIn("headpat", w_actions)
                    self.assertEqual(len(w_actions), len(ACTION_LABELS) - 1 - len(IDLE_CHOREOGRAPHY))

                    # 2) Pet.perform_action 在冬装下硬拦阻 hug_fufu 与四幕编舞，常规动作放行
                    self.assertFalse(is_motion_action_allowed_for_pet(c.pet, "hug_fufu"))
                    self.assertFalse(c.pet.perform_action("hug_fufu", manual=True, interrupt=True))
                    for choreo in IDLE_CHOREOGRAPHY:
                        self.assertFalse(is_motion_action_allowed_for_pet(c.pet, choreo))
                        self.assertFalse(c.pet.perform_action(choreo, manual=True, interrupt=True))
                    self.assertEqual(c.pet.pending_action, "none")
                    self.assertTrue(c.pet.perform_action("greet", manual=True, interrupt=True))

                    # 3) 打开动作预览自动跟随冬装皮肤
                    c.open_motion_preview()
                    self.assertIsNotNone(c.motion_preview)
                    self.assertEqual(
                        getattr(c.motion_preview.stage.renderer, "skin_variant_key", ""),
                        "winter_hanfu",
                    )

                    # 4) 切回春装花间汉服：动作菜单、perform_action 与已打开的预览窗同步恢复
                    c.set_skin("kimono", save=False, announce=False)
                    self.assertEqual(c.pet.skin_key, "kimono")
                    k_actions, _, _ = action_picker_payload_for_skin(c)
                    self.assertEqual(k_actions, ACTION_LABELS)
                    self.assertTrue(c.pet.perform_action("hug_fufu", manual=True, interrupt=True))
                    self.assertTrue(c.pet.perform_action("catch_petal", manual=True, interrupt=True))
                    self.assertEqual(
                        getattr(c.motion_preview.stage.renderer, "skin_variant_key", ""),
                        "",
                    )
                finally:
                    c.shutdown()
                    self.app.removeNativeEventFilter(c.hotkey)
                    for w in (c.pet.bubble, c.pet, c.menu, c.action_picker, c.motion_preview):
                        if w is not None:
                            w.hide()
                            w.deleteLater()
                    if c.__dict__.get("_panel") is not None:
                        c._panel.hide()
                        c._panel.deleteLater()
                    c.deleteLater()
                    self.app.processEvents()
                    self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_motion_preview_accepts_optional_renderer_and_keeps_single_arg_compat(self):
        # 1) 单参调用 100% 向后兼容
        legacy_win = MotionPreview(self.assets)
        self.addCleanup(legacy_win.deleteLater)
        self.assertEqual(getattr(legacy_win.stage.renderer, "skin_variant_key", ""), "")

        # 2) 传入冬装 renderer 直接预览冬装且隔离帧缓冲
        winter_win = MotionPreview(self.assets, renderer=self.winter_rig)
        self.addCleanup(winter_win.deleteLater)
        self.assertIsNot(winter_win.stage.renderer, self.winter_rig)
        self.assertEqual(winter_win.stage.renderer.skin_variant_key, "winter_hanfu")
        self.assertIs(winter_win.stage.renderer.parts["head_open"], self.winter_rig.parts["head_open"])
        winter_win.stage.set_festival("christmas")
        self.assertEqual(getattr(winter_win.stage.renderer, "festival_key", ""), "christmas")
        self.assertEqual(getattr(winter_win.stage.renderer, "skin_variant_key", ""), "")
        winter_win.stage.set_festival("")
        self.assertEqual(winter_win.stage.renderer.skin_variant_key, "winter_hanfu")

        # 3) PreviewStage.set_base_renderer 支持运行期切回春装
        stage = PreviewStage(self.assets, renderer=self.winter_rig)
        self.addCleanup(stage.deleteLater)
        self.assertEqual(stage.renderer.skin_variant_key, "winter_hanfu")
        stage.set_base_renderer(self.base_rig)
        self.assertEqual(getattr(stage.renderer, "skin_variant_key", ""), "")


if __name__ == "__main__":
    unittest.main()

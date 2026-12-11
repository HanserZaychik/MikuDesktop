"""MikuDesktop v3.1 波次 1C：声明式皮肤清单、全仓硬编码收口与 450px hotkey_info 三行无孤字回归测试。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for p in (str(ROOT), str(TOOLS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import app_bootstrap
import build_release
from comfort import GIFT_NAMES, GIFTS, PAJAMA_GIFTS
from settings_store import SKINS, Store
import skin_manifest as sm
from skin_manifest import (
    SkinActionSpec,
    SkinCapabilities,
    SkinManifest,
    SkinSpec,
    build_skins_dict,
    clear_skin_manifest_cache,
    get_skin_capabilities,
    get_skin_spec,
    is_gift_allowed_for_skin,
    load_skin_manifest,
    normalize_skin_pref,
    pet_capabilities,
    pet_skin_key,
    resolve_skin_for_hour,
    skin_gift_catalog,
    skin_ui_theme_key,
)
from sleep_schedule import in_pajama_hours, resolve_scheduled_skin

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QRect, Qt
    from PySide6.QtGui import QTextDocument, QTextOption
    from PySide6.QtWidgets import QApplication, QScrollArea, QWidget
    from focus_mini_bar import FocusMiniBar
    from focus_timer import Pomodoro
    import main
    from mini_player import MiniPlayer
    import pajama_skin
    from pet_skin_pipeline import action_picker_payload_for_skin


class SkinManifestPureTests(unittest.TestCase):
    """不依赖 Qt 的皮肤清单数据完整性、自定义皮肤扩展、跨午夜调度、兜底与架构门禁测试。"""

    def tearDown(self):
        clear_skin_manifest_cache()

    def test_builtin_manifest_json_validity_orphan_guard_and_parity(self):
        manifest_file = ROOT / "assets" / "skin_manifest.json"
        self.assertTrue(manifest_file.is_file(), "缺少 assets/skin_manifest.json")

        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema_version"], 2)
        self.assertEqual(raw["default_skin"], "kimono")
        self.assertEqual(raw, sm._FALLBACK_MANIFEST_DATA, "磁盘 JSON 与内置兜底表必须逐项一致")

        # 打包发布脚本绝不能误判 skin_manifest.json 为孤儿资产
        self.assertFalse(build_release.is_orphan_asset("skin_manifest.json"))
        self.assertFalse(build_release.is_orphan_asset("assets/skin_manifest.json"))

        manifest = load_skin_manifest(ROOT / "assets")
        self.assertIsInstance(manifest, SkinManifest)
        self.assertEqual(manifest.source_path, manifest_file.resolve())
        self.assertEqual(manifest.auto_mode.key, "auto")
        self.assertEqual(manifest.auto_mode.short_label, "按时段自动换装")
        self.assertEqual(manifest.auto_mode.announce_hint, "11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣")

        # 验证 SKINS 字典文案（含“汉服”，不含“和服”）
        skins_dict = build_skins_dict(assets_root=ROOT / "assets")
        self.assertEqual(skins_dict, SKINS)
        self.assertIn("汉服", skins_dict["kimono"])
        self.assertTrue(all("和服" not in label for label in skins_dict.values()))

        # 验证 kimono 与 pajama 两套内置皮肤核心规格与能力集
        kimono = get_skin_spec("kimono")
        self.assertIsInstance(kimono, SkinSpec)
        self.assertEqual(kimono.display_name, "花间汉服")
        self.assertEqual(kimono.aliases, ("hanfu",))
        self.assertEqual(kimono.renderer_kind, "puppet_rig")
        self.assertEqual(kimono.ui_theme_key, "kimono")
        self.assertIsNone(kimono.schedule_hours)
        self.assertEqual(kimono.chat_switch_gesture, "hop")
        self.assertEqual(kimono.action_picker, {"source": "motion_engine", "show_preview": True, "hint": None})
        for field_name in sm._CAPABILITY_KEYS:
            self.assertTrue(getattr(kimono.capabilities, field_name), f"kimono.{field_name} 应为 True")

        pajama = get_skin_spec("pajama")
        self.assertEqual(pajama.display_name, "居家睡衣（MV 联动）")
        self.assertEqual(pajama.short_label, "居家睡衣")
        self.assertEqual(pajama.renderer_kind, "clip_skin")
        self.assertEqual(pajama.asset_root, "skins/pajama")
        self.assertEqual(pajama.required_base_frames, ("idle_open", "idle_blink", "idle_talk", "idle_happy"))
        self.assertEqual(pajama.ui_theme_key, "pajama")
        self.assertEqual(pajama.schedule_hours, (20, 24))
        self.assertEqual(pajama.schedule_priority, 10)
        self.assertEqual(pajama.music_actions, ("mv_singing", "mv_dj"))
        self.assertEqual(pajama.gift_catalog, {"gift_rice": "大米饭"})
        self.assertEqual(pajama.gift_reaction["mode"], "clip_action")
        self.assertEqual(pajama.gift_reaction["eat_action"], "mv_eating")
        self.assertEqual(pajama.gift_reaction["non_eat_gifts"], ("gift_leek", "gift_red_envelope"))
        pajama_enabled_caps = {"supports_edge_dock", "supports_window_sitting"}
        for field_name in sm._CAPABILITY_KEYS:
            if field_name in pajama_enabled_caps:
                self.assertTrue(getattr(pajama.capabilities, field_name), f"pajama.{field_name} 应为 True")
            else:
                self.assertFalse(getattr(pajama.capabilities, field_name), f"pajama.{field_name} 应为 False")
        self.assertEqual(len(pajama.actions), 9)
        for act_spec in pajama.actions.values():
            self.assertIsInstance(act_spec, SkinActionSpec)
            self.assertEqual(len(act_spec.calibration), 3)

        # comfort 常量与清单一致
        self.assertEqual(GIFTS, skin_gift_catalog("kimono"))
        self.assertEqual(PAJAMA_GIFTS, skin_gift_catalog("pajama"))
        for k, v in {**GIFTS, **PAJAMA_GIFTS}.items():
            self.assertEqual(GIFT_NAMES[k], v)

        # 礼物允许检查
        self.assertTrue(is_gift_allowed_for_skin("kimono", "gift_candy"))
        self.assertFalse(is_gift_allowed_for_skin("kimono", "gift_rice"))
        self.assertTrue(is_gift_allowed_for_skin("pajama", "gift_rice"))
        self.assertFalse(is_gift_allowed_for_skin("pajama", "gift_candy"))
        self.assertTrue(is_gift_allowed_for_skin("pajama", "gift_red_envelope"))
        self.assertTrue(is_gift_allowed_for_skin("kimono", "gift_mooncake"))

    def test_custom_third_skin_extension_without_code_changes(self):
        custom_data = json.loads(json.dumps(sm._FALLBACK_MANIFEST_DATA))
        custom_data["skins"].append(
            {
                "key": "summer_yukata",
                "display_name": "夏夜花火浴衣",
                "short_label": "夏夜浴衣",
                "aliases": ["yukata"],
                "renderer_kind": "clip_skin",
                "asset_root": "skins/summer_yukata",
                "required_base_frames": ["idle_open"],
                "ui_theme_key": "pajama",
                "schedule_hours": [12, 16],
                "schedule_priority": 20,
                "capabilities": {
                    "supports_edge_dock": False,
                    "supports_window_sitting": True,
                    "supports_weather_props": False,
                    "supports_hand_fan": True,
                    "supports_fufu": False,
                    "supports_idle_choreography": False,
                    "supports_festival_costume": False,
                    "supports_dirty_pose_skip": False,
                },
                "gift_catalog": {"gift_candy": "草莓糖"},
                "gift_reaction": {
                    "mode": "clip_action",
                    "eat_action": "mv_shaved_ice",
                    "non_eat_gifts": ["gift_leek"],
                },
                "action_picker": {
                    "source": "skin_actions",
                    "show_preview": False,
                    "hint": "夏夜专属动作",
                },
                "music_actions": ["mv_fireworks"],
                "actions": {
                    "mv_fireworks": {
                        "label": "看烟花",
                        "folder": "fireworks",
                        "fps": 4.0,
                        "duration": 6.5,
                        "weight": 5,
                        "calibration": [1.0, -2.0, 1.0],
                    }
                },
            }
        )

        with tempfile.TemporaryDirectory(prefix="miku-manifest-ext-") as tmp:
            assets_tmp = Path(tmp)
            (assets_tmp / "skin_manifest.json").write_text(
                json.dumps(custom_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            # 1) 时段自动解析自动驱动第三套皮肤
            self.assertEqual(resolve_skin_for_hour(11, "auto", assets_root=assets_tmp), "kimono")
            self.assertEqual(resolve_skin_for_hour(12, "auto", assets_root=assets_tmp), "summer_yukata")
            self.assertEqual(resolve_skin_for_hour(15, "auto", assets_root=assets_tmp), "summer_yukata")
            self.assertEqual(resolve_skin_for_hour(16, "auto", assets_root=assets_tmp), "kimono")
            self.assertEqual(resolve_skin_for_hour(21, "auto", assets_root=assets_tmp), "pajama")
            self.assertEqual(resolve_skin_for_hour(14, "yukata", assets_root=assets_tmp), "summer_yukata")

            # 2) 别名归一化、SKINS 字典与能力开关自动生效
            self.assertEqual(normalize_skin_pref("yukata", assets_root=assets_tmp), "summer_yukata")
            self.assertEqual(normalize_skin_pref("hanfu", assets_root=assets_tmp), "kimono")
            self.assertEqual(normalize_skin_pref("no_such_skin", assets_root=assets_tmp), "auto")
            skins_map = build_skins_dict(assets_root=assets_tmp)
            self.assertIn("summer_yukata", skins_map)
            self.assertEqual(skins_map["summer_yukata"], "夏夜花火浴衣")

            caps = get_skin_capabilities("summer_yukata", assets_root=assets_tmp)
            self.assertIsInstance(caps, SkinCapabilities)
            self.assertTrue(caps.supports_window_sitting)
            self.assertTrue(caps.supports_hand_fan)
            self.assertFalse(caps.supports_edge_dock)
            self.assertFalse(caps.supports_weather_props)

            # 3) 礼物目录与主题键自动生效
            self.assertEqual(skin_gift_catalog("summer_yukata", assets_root=assets_tmp), {"gift_candy": "草莓糖"})
            self.assertTrue(is_gift_allowed_for_skin("summer_yukata", "gift_candy", assets_root=assets_tmp))
            self.assertFalse(is_gift_allowed_for_skin("summer_yukata", "gift_rice", assets_root=assets_tmp))
            self.assertEqual(skin_ui_theme_key("summer_yukata", assets_root=assets_tmp), "pajama")
            stub = SimpleNamespace(skin_key="summer_yukata")
            self.assertEqual(pet_skin_key(stub, assets_root=assets_tmp), "summer_yukata")
            self.assertTrue(pet_capabilities(stub, assets_root=assets_tmp).supports_window_sitting)
            self.assertEqual(skin_ui_theme_key(stub, assets_root=assets_tmp), "pajama")

    def test_missing_or_corrupt_manifest_fallback_and_cross_midnight_schedule(self):
        # 1) 缺失文件安全回退至内置兜底表
        with tempfile.TemporaryDirectory(prefix="miku-manifest-missing-") as tmp:
            missing_dir = Path(tmp) / "no_assets"
            manifest = load_skin_manifest(missing_dir)
            self.assertIsNone(manifest.source_path)
            self.assertEqual(manifest.default_skin, "kimono")
            self.assertEqual(resolve_skin_for_hour(22, "auto", assets_root=missing_dir), "pajama")
            self.assertEqual(resolve_skin_for_hour(10, "auto", assets_root=missing_dir), "kimono")

        # 2) 损坏 JSON 安全回退至内置兜底表
        with tempfile.TemporaryDirectory(prefix="miku-manifest-corrupt-") as tmp:
            corrupt_dir = Path(tmp)
            (corrupt_dir / "skin_manifest.json").write_text("{broken json!!!", encoding="utf-8")
            manifest = load_skin_manifest(corrupt_dir)
            self.assertIsNone(manifest.source_path)
            self.assertEqual(set(manifest.skins.keys()), {"kimono", "winter_hanfu", "pajama"})

        # 3) 跨午夜时段 [22, 6] 精确判定
        midnight_data = json.loads(json.dumps(sm._FALLBACK_MANIFEST_DATA))
        for skin in midnight_data["skins"]:
            if skin["key"] == "pajama":
                skin["schedule_hours"] = [22, 6]
        with tempfile.TemporaryDirectory(prefix="miku-manifest-midnight-") as tmp:
            mid_dir = Path(tmp)
            (mid_dir / "skin_manifest.json").write_text(
                json.dumps(midnight_data, ensure_ascii=False), encoding="utf-8"
            )
            for h in (22, 23, 0, 1, 5):
                self.assertEqual(resolve_skin_for_hour(h, "auto", assets_root=mid_dir), "pajama", msg=f"hour={h}")
            for h in (6, 7, 12, 20, 21):
                self.assertEqual(resolve_skin_for_hour(h, "auto", assets_root=mid_dir), "kimono", msg=f"hour={h}")

    def test_simplenamespace_stubs_and_sleep_schedule_compatibility(self):
        self.assertEqual(pet_skin_key(None), "kimono")
        self.assertEqual(pet_skin_key(SimpleNamespace()), "kimono")
        self.assertEqual(pet_skin_key(SimpleNamespace(is_pajama=False)), "kimono")
        self.assertEqual(pet_skin_key(SimpleNamespace(is_pajama=True)), "pajama")
        self.assertEqual(pet_skin_key(SimpleNamespace(skin_key="pajama")), "pajama")
        self.assertEqual(pet_skin_key(SimpleNamespace(skin_key="hanfu")), "kimono")
        self.assertEqual(pet_skin_key(SimpleNamespace(skin_key="kimono", is_pajama=True)), "pajama")
        # 真实 Pet 缺少 pajama_renderer 时回退 kimono
        self.assertEqual(
            pet_skin_key(SimpleNamespace(skin_key="pajama", is_pajama=False, pajama_renderer=None)),
            "kimono",
        )
        self.assertFalse(pet_capabilities(SimpleNamespace(is_pajama=True)).supports_hand_fan)
        self.assertTrue(pet_capabilities(SimpleNamespace(is_pajama=False)).supports_hand_fan)
        self.assertEqual(skin_ui_theme_key(SimpleNamespace(is_pajama=True)), "pajama")
        self.assertEqual(skin_ui_theme_key(SimpleNamespace(skin_key="pajama")), "pajama")
        self.assertEqual(skin_ui_theme_key(None), "kimono")

        # sleep_schedule 100% 保持 20:00–24:00 行为
        self.assertFalse(in_pajama_hours(datetime(2026, 12, 3, 19, 59)))
        self.assertTrue(in_pajama_hours(datetime(2026, 12, 3, 20, 0)))
        self.assertTrue(in_pajama_hours(datetime(2026, 12, 3, 23, 59)))
        self.assertFalse(in_pajama_hours(datetime(2026, 12, 4, 0, 0)))
        self.assertEqual(resolve_scheduled_skin(datetime(2026, 12, 3, 21, 0), "hanfu"), "kimono")

    def test_ast_isolation_lazy_exports_line_limit_and_cold_import_budget(self):
        def _imported_roots(rel_path: str, *, top_only: bool = True) -> set[str]:
            tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
            nodes = tree.body if top_only else list(ast.walk(tree))
            mods: set[str] = set()
            for node in nodes:
                if isinstance(node, ast.Import):
                    mods.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods.add(node.module.split(".")[0])
            return mods

        # 1) skin_manifest.py 绝对零 PySide6 与 pajama_skin 依赖
        sm_imports = _imported_roots("skin_manifest.py", top_only=False)
        self.assertNotIn("PySide6", sm_imports)
        self.assertNotIn("pajama_skin", sm_imports)

        # 2) main.py 行数强门禁 <= 1500 且关键模块顶层未导入 pajama_skin
        main_lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(main_lines), 1500, f"main.py 超出 1500 行门禁: {len(main_lines)}")
        for mod_rel in ("main.py", "autonomy_scheduler.py", "pet_skin_pipeline.py", "scene_mode_manager.py"):
            self.assertNotIn(
                "pajama_skin",
                _imported_roots(mod_rel, top_only=True),
                f"{mod_rel} 顶层不应冷导入 pajama_skin",
            )

        # 3) app_bootstrap.LAZY_EXPORTS 注册常用符号
        for sym_name in ("load_skin_manifest", "get_skin_spec", "pet_capabilities"):
            self.assertEqual(app_bootstrap.LAZY_EXPORTS.get(sym_name), ("skin_manifest", sym_name))

        # 4) 独立子进程冷导入 import main < 300ms 且未拉入 pajama_skin
        probe = (
            "import json, sys, time\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "ms = (time.perf_counter() - t0) * 1000.0\n"
            "print(json.dumps({'ms': round(ms, 2), 'pajama': 'pajama_skin' in sys.modules}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertFalse(payload["pajama"], "冷导入 main 不应拉入 pajama_skin")
        self.assertLess(payload["ms"], 300.0, f"独立子进程 import main 超出 300ms 门禁: {payload['ms']}ms")


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class SkinManifestQtAndHotkeyLayoutTests(unittest.TestCase):
    """覆盖 pajama_skin 常量派生、浮层主题回退、快捷键 450px 三行无孤字与皮肤管线集成。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v31-w1c-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 3, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_pajama_skin_constants_derived_from_manifest_exactly(self):
        spec = get_skin_spec("pajama")
        self.assertEqual(set(pajama_skin.PAJAMA_ACTIONS.keys()), set(spec.actions.keys()))
        self.assertEqual(set(pajama_skin._CLIP_CALIBRATION.keys()), set(spec.actions.keys()))
        self.assertEqual(pajama_skin.PAJAMA_MUSIC_ACTIONS, spec.music_actions)
        for key, act in spec.actions.items():
            self.assertEqual(pajama_skin.PAJAMA_ACTIONS[key]["label"], act.label)
            self.assertEqual(pajama_skin.PAJAMA_ACTIONS[key]["folder"], act.folder)
            self.assertEqual(pajama_skin.PAJAMA_ACTIONS[key]["fps"], act.fps)
            self.assertEqual(pajama_skin.PAJAMA_ACTIONS[key]["duration"], act.duration)
            self.assertEqual(pajama_skin.PAJAMA_ACTIONS[key]["weight"], act.weight)
            self.assertEqual(pajama_skin.PAJAMA_ACTION_LABELS[key], act.label)
            self.assertEqual(pajama_skin._CLIP_CALIBRATION[key], act.calibration)

    def test_hotkey_info_450px_three_clean_lines_without_orphan_characters(self):
        c = self.c
        p = c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(3)
        p.resize(450, 580)
        p.show()
        c.apply_hotkeys()
        self.app.processEvents()

        # 1) 显式三行结构：聊天 / 穿透 / 语音
        text = p.hotkey_info.text()
        lines = text.splitlines()
        self.assertEqual(len(lines), 3, f"hotkey_info 应为显式三行，实际={text!r}")
        self.assertTrue(lines[0].startswith("聊天："))
        self.assertTrue(lines[1].startswith("穿透："))
        self.assertTrue(lines[2].startswith("语音："))
        self.assertNotIn(" · 穿透：", text)
        self.assertNotIn(" · 语音：", text)

        # 2) 在 450px 最小窗实际可用宽度下排版：恰好 3 个视觉行且任意视觉行均无 1~2 字孤字落单
        hk = p.hotkey_info
        hk.ensurePolished()
        margins = hk.contentsMargins()
        avail_w = max(40, hk.width() - margins.left() - margins.right() - hk.frameWidth() * 2 - max(0, hk.margin()) * 2)
        doc = QTextDocument()
        doc.setDefaultFont(hk.font())
        doc.setDocumentMargin(0.0)
        opt = doc.defaultTextOption()
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(opt)
        doc.setPlainText(text)
        doc.setTextWidth(float(avail_w))
        # 触发 QTextDocument 惰性排版计算，随后逐段读取真实视觉折行结果
        _ = doc.size()

        visual_lines = []
        block = doc.begin()
        while block.isValid():
            layout = block.layout()
            for idx in range(layout.lineCount()):
                line = layout.lineAt(idx)
                visual_lines.append(block.text()[line.textStart() : line.textStart() + line.textLength()])
            block = block.next()

        self.assertEqual(len(visual_lines), 3, f"450px 下不应折成 >3 行产生孤字: {visual_lines!r}")
        for vline in visual_lines:
            self.assertGreaterEqual(len(vline.strip()), 6, f"发现落单短孤行: {vline!r}")

        # 3) 高度完整容纳三行且 Tab 3 零横向溢出
        needed_h = hk.heightForWidth(max(80, hk.width()))
        self.assertGreaterEqual(hk.height(), needed_h)
        tab3_scroll = p.settings_tabs.widget(3)
        self.assertIsInstance(tab3_scroll, QScrollArea)
        self.assertEqual(tab3_scroll.horizontalScrollBar().maximum(), 0)

    def test_theme_fallback_and_scene_skin_action_integration(self):
        c = self.c

        # 1) FocusMiniBar 与 MiniPlayer 均兼容轻量桩与未知主题优雅回退 kimono
        pomodoro = Pomodoro(clock=lambda: 100.0)
        stub_pet = QWidget()
        stub_pet.skin_key = "unknown_future_skin"
        stub_pet.setFixedSize(240, 254)
        self.addCleanup(stub_pet.close)

        bar = FocusMiniBar(stub_pet, pomodoro)
        self.addCleanup(bar.close)
        self.assertEqual(bar.theme_key, "kimono")
        bar.set_theme("pajama")
        self.assertEqual(bar.theme_key, "pajama")
        bar.set_theme("nonexistent_theme")
        self.assertEqual(bar.theme_key, "kimono")

        mp = MiniPlayer(stub_pet)
        self.addCleanup(mp.close)
        mp.set_theme("pajama")
        self.assertEqual(mp.theme_key, "pajama")
        mp.set_theme("nonexistent_theme")
        self.assertEqual(mp.theme_key, "kimono")

        # 2) scene_mode_manager 轻指令 change_skin：别名生效、非法皮肤拒绝
        self.assertFalse(c.execute_chat_action({"type": "change_skin", "skin": "totally_invalid"}))
        self.assertTrue(c.execute_chat_action({"type": "change_skin", "skin": "pajama"}))
        self.assertEqual(c.pet.skin_key, "pajama")
        self.assertTrue(c.execute_chat_action({"type": "change_skin", "skin": "hanfu"}))
        self.assertEqual(c.pet.skin_key, "kimono")

        # 3) action_picker_payload_for_skin 按清单驱动
        actions_k, preview_k, hint_k = action_picker_payload_for_skin(c)
        self.assertTrue(preview_k)
        self.assertIsNone(hint_k)
        self.assertGreater(len(actions_k), 10)

        c.set_skin("pajama", save=False, announce=False)
        actions_p, preview_p, hint_p = action_picker_payload_for_skin(c)
        self.assertFalse(preview_p)
        self.assertIn("居家睡衣", hint_p or "")
        self.assertEqual(len(actions_p), 9)


if __name__ == "__main__":
    unittest.main()

"""MikuDesktop v3.2 Wave 1C 回归测试：
1. render_common 彻底打破 rig / shelter_arm / painted_day_hug / seasonal_art 4 模块循环依赖（含函数内延迟导入，SCC 环数 = 0）；
2. pajama_fallback_props JSON 数据外置 + miku_render/pajama_props 子包拆分与 9 套动作渲染验证；
3. chat_panel_settings_logic 拆入 miku_ui/settings 后的门面符号一致性与 Mock 穿透校验。
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication, QMessageBox


def _extract_all_imports(file_path: Path) -> set[str]:
    """提取模块内所有 import / from-import（含函数/方法内延迟导入）。"""
    tree = ast.parse(file_path.read_text(encoding="utf-8-sig"), filename=str(file_path))
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            targets.add(node.module)
    return targets


def _count_cyclic_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan 强连通分量算法，返回所有环状 SCC（节点数 > 1 或存在自环）。"""
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cyclic: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index
        indices[node] = index
        lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)

        for nxt in graph.get(node, ()):
            if nxt not in graph:
                continue
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])

        if lowlink[node] == indices[node]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == node:
                    break
            if len(comp) > 1 or node in graph.get(node, ()):
                cyclic.append(sorted(comp))

    for n in sorted(graph):
        if n not in indices:
            strongconnect(n)
    return cyclic


def _has_non_empty_pixels(image: QImage) -> bool:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    buf = bytes(rgba.constBits())
    return any(buf[3::4])


class V32Wave1AstAndJsonTests(unittest.TestCase):
    def test_render_five_module_dag_has_zero_scc_cycles(self):
        """AST 全量扫描（含函数内延迟导入）：5 模块渲染图强连通环数必须为 0。"""
        module_files = {
            "miku_render.render_common": ROOT / "miku_render" / "render_common.py",
            "painted_day_hug": ROOT / "painted_day_hug.py",
            "seasonal_art": ROOT / "seasonal_art.py",
            "shelter_arm": ROOT / "shelter_arm.py",
            "rig": ROOT / "rig.py",
        }
        nodes = set(module_files.keys())
        graph: dict[str, set[str]] = {}
        for mod, path in module_files.items():
            self.assertTrue(path.is_file(), f"缺少模块文件: {path}")
            imported = _extract_all_imports(path)
            edges: set[str] = set()
            for target in imported:
                if target in nodes:
                    edges.add(target)
                elif target.split(".")[0] in nodes:
                    edges.add(target.split(".")[0])
            graph[mod] = edges

        cycles = _count_cyclic_sccs(graph)
        self.assertEqual(cycles, [], f"渲染 5 模块之间仍存在循环依赖 SCC: {cycles}, graph={graph}")

        # 精确验证目标单向 DAG 边关系：render_common <- (painted_day_hug, seasonal_art, shelter_arm) <- rig
        self.assertEqual(graph["miku_render.render_common"], set())
        self.assertEqual(graph["painted_day_hug"], {"miku_render.render_common"})
        self.assertEqual(graph["seasonal_art"], {"miku_render.render_common"})
        self.assertEqual(graph["shelter_arm"], {"miku_render.render_common"})
        self.assertEqual(graph["rig"], {"miku_render.render_common", "painted_day_hug"})

    def test_subpackage_inits_are_empty_imports_and_settings_dag_acyclic(self):
        """子包 __init__.py 保持空导入，且 miku_ui.settings 内部无循环依赖。"""
        for init_path in (
            ROOT / "miku_render" / "pajama_props" / "__init__.py",
            ROOT / "miku_ui" / "settings" / "__init__.py",
        ):
            self.assertTrue(init_path.is_file(), f"缺少子包 __init__.py: {init_path}")
            self.assertEqual(_extract_all_imports(init_path), set(), f"{init_path} 不得包含任何导入")

        settings_files = {
            "miku_ui.settings.presets": ROOT / "miku_ui" / "settings" / "presets.py",
            "miku_ui.settings.ai_logic": ROOT / "miku_ui" / "settings" / "ai_logic.py",
            "miku_ui.settings.voice_asr_sing_logic": ROOT / "miku_ui" / "settings" / "voice_asr_sing_logic.py",
            "miku_ui.settings.persistence": ROOT / "miku_ui" / "settings" / "persistence.py",
        }
        nodes = set(settings_files.keys())
        graph = {
            mod: (_extract_all_imports(path) & nodes)
            for mod, path in settings_files.items()
        }
        self.assertEqual(_count_cyclic_sccs(graph), [], f"miku_ui.settings 存在循环依赖: {graph}")

    def test_fallback_props_json_schema_and_facade_line_budgets(self):
        """验证 fallback_props.json 结构完整合法，且两个根目录门面均已瘦身到位。"""
        json_path = ROOT / "assets" / "skins" / "pajama" / "rig" / "fallback_props.json"
        self.assertTrue(json_path.is_file())
        data = json.loads(json_path.read_text(encoding="utf-8"))

        self.assertEqual(len(data["dj_deck_rect"]), 4)
        expected_cels = {"boxing", "dj", "singing", "eating", "tambourine", "maracas", "baseball", "pet_cat"}
        expected_springs = expected_cels | {"gaming"}
        self.assertEqual(set(data["cels"].keys()), expected_cels)
        self.assertEqual(set(data["springs"].keys()), expected_springs)
        for group, channels in data["springs"].items():
            self.assertGreater(len(channels), 0, f"springs.{group} 不能为空")
            for ch_name, spec in channels.items():
                self.assertIn("value", spec, f"springs.{group}.{ch_name} 缺少 value")
                self.assertGreater(float(spec["freq"]), 0.0)
                self.assertGreater(float(spec["damp"]), 0.0)

        pajama_facade_lines = (ROOT / "pajama_fallback_props.py").read_text(encoding="utf-8").splitlines()
        settings_facade_lines = (ROOT / "chat_panel_settings_logic.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(pajama_facade_lines), 80, f"pajama_fallback_props.py 应为紧凑门面，实际 {len(pajama_facade_lines)} 行")
        self.assertLessEqual(len(settings_facade_lines), 150, f"chat_panel_settings_logic.py 应为紧凑门面，实际 {len(settings_facade_lines)} 行")


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class V32Wave1RuntimeAndCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_render_common_anchors_and_cache_sync(self):
        """校验 render_common 下沉后的共享语义与缓存/锚点完整保留。"""
        from miku_render import render_common
        from motion import Pose
        import painted_day_hug
        import rig
        import seasonal_art
        import shelter_arm

        pose = Pose(carry_mix=0.4, body_angle=5.0, bob=-2.0, breath=0.3, turn=0.2)
        self.assertEqual(rig.PuppetRenderer._body_pivot_y(pose), render_common.body_pivot_y(pose))
        self.assertEqual(shelter_arm._body_matrix(pose), render_common.body_matrix(pose))
        self.assertEqual(shelter_arm._costume_matrix(pose), render_common.costume_matrix(pose))
        self.assertIs(shelter_arm._SLEEVE_TILE, render_common.SLEEVE_TILE)
        self.assertIs(shelter_arm._underpainting, render_common.load_sleeve_underpainting)
        self.assertIs(shelter_arm._resolve_image_path, render_common.resolve_image_path)
        self.assertIs(seasonal_art.paint_bamboo_grip, render_common.paint_bamboo_grip)

        # 保活锚点
        for attr in ("clear_cache", "_phase", "_mip", "_reader"):
            self.assertTrue(hasattr(painted_day_hug, attr), f"painted_day_hug 缺少保活锚点: {attr}")
        self.assertTrue(callable(shelter_arm.clear_cache))

        # 缓存同步清理验证
        shelter_arm.cel_at(0.5, ROOT / "assets")
        self.assertGreater(render_common.load_umbrella_drawings.cache_info().currsize, 0)
        self.assertGreater(shelter_arm._drawings.cache_info().currsize, 0)
        shelter_arm.clear_cache()
        self.assertEqual(render_common.load_umbrella_drawings.cache_info().currsize, 0)
        self.assertEqual(shelter_arm._drawings.cache_info().currsize, 0)

    def test_pajama_fallback_props_init_make_and_render_all_actions(self):
        """验证 pajama_fallback_props 全部 8 个 init_*、9 个 make_* 与 9 个 render_* 正常输出非空 QImage。"""
        from motion import Pose
        import pajama_fallback_props as pfp
        from pajama_rig import PajamaPuppetRig, _ScalarSpring

        self.assertEqual(pfp.DJ_DECK_RECT, QRectF(93.0, 335.0, 326.0, 70.0))

        rig_dir = ROOT / "assets" / "skins" / "pajama" / "rig"
        rig = PajamaPuppetRig(rig_dir)
        pose = Pose()

        # 8 组 init_*_cels
        boxing = pfp.init_boxing_arm_cels(rig)
        self.assertEqual((len(boxing["left"]), len(boxing["right"])), (6, 6))
        dj = pfp.init_dj_arm_cels(rig)
        self.assertIn("left", dj)
        self.assertEqual(len(dj["right"]), 6)
        singing = pfp.init_singing_arm_cels(rig)
        self.assertIn("mic", singing)
        self.assertEqual(len(singing["right"]), 5)
        eating = pfp.init_eating_arm_cels(rig)
        self.assertIn("bowl", eating)
        self.assertEqual(len(eating["chops"]), 5)
        tamb = pfp.init_tambourine_cels(rig)
        self.assertEqual((len(tamb["left"]), len(tamb["right"])), (3, 3))
        mara = pfp.init_maracas_cels(rig)
        self.assertEqual((len(mara["left"]), len(mara["right"])), (3, 3))
        bat = pfp.init_baseball_cels(rig)
        self.assertEqual(len(bat), 6)
        cat = pfp.init_pet_cat_cels(rig)
        self.assertIn("hug_open", cat)
        self.assertIn("hug_happy", cat)
        self.assertEqual(len(cat["pets"]), 4)

        # 9 组 make_*_springs
        for make_name in (
            "make_boxing_springs",
            "make_gaming_springs",
            "make_dj_springs",
            "make_singing_springs",
            "make_eating_springs",
            "make_tambourine_springs",
            "make_maracas_springs",
            "make_baseball_springs",
            "make_pet_cat_springs",
        ):
            springs = getattr(pfp, make_name)()
            self.assertGreater(len(springs), 0, make_name)
            for sp in springs.values():
                self.assertIsInstance(sp, _ScalarSpring)

        # 9 组 render_* 均渲染出有效非空透明 QImage
        for render_name in (
            "render_boxing",
            "render_gaming",
            "render_dj",
            "render_singing",
            "render_eating",
            "render_tambourine",
            "render_maracas",
            "render_baseball",
            "render_pet_cat",
        ):
            with self.subTest(action=render_name):
                img = getattr(pfp, render_name)(rig, 256, pose, 1.25, dpr=1.0, remaining=5.0)
                self.assertIsInstance(img, QImage)
                self.assertFalse(img.isNull(), f"{render_name} 返回空图")
                self.assertTrue(_has_non_empty_pixels(img), f"{render_name} 全透明无绘制内容")
                self.assertEqual(img.convertToFormat(QImage.Format_ARGB32).pixelColor(2, 2).alpha(), 0)

    def test_settings_logic_facade_exports_and_mock_penetration(self):
        """验证 chat_panel_settings_logic 拆解后门面符号 100% 同一且 Mock 穿透全部生效。"""
        import chat_panel
        import chat_panel_settings_logic as settings_logic
        from miku_ui.settings import ai_logic, persistence, presets, voice_asr_sing_logic

        # 1) 身份一致性锚点
        self.assertIs(chat_panel.API_PROVIDER_PRESETS, settings_logic.API_PROVIDER_PRESETS)
        self.assertIs(settings_logic.API_PROVIDER_PRESETS, presets.API_PROVIDER_PRESETS)
        self.assertIs(chat_panel.PERSONA_PRESETS, settings_logic.PERSONA_PRESETS)
        self.assertIs(settings_logic.PERSONA_PRESETS, presets.PERSONA_PRESETS)
        self.assertIs(settings_logic.TTS_MODES, presets.TTS_MODES)
        self.assertIs(settings_logic._NoRedirectHandler, ai_logic._NoRedirectHandler)
        self.assertIs(settings_logic._fallback_fetch_models, ai_logic._fallback_fetch_models)
        self.assertIs(settings_logic.sync_from_settings, persistence.sync_from_settings)
        self.assertIs(settings_logic.save_settings_panel, persistence.save_settings_panel)
        self.assertIs(settings_logic.on_tts_local_health_clicked, voice_asr_sing_logic.on_tts_local_health_clicked)

        # 2) patch.object(settings_logic.urllib.request, "build_opener", ...) 穿透 _fallback_fetch_models
        ok_resp = Mock()
        ok_resp.read.return_value = json.dumps({"data": [{"id": "deepseek-chat"}]}).encode("utf-8")
        ok_resp.__enter__ = lambda s: s
        ok_resp.__exit__ = lambda *_a: False
        fake_opener = Mock()
        fake_opener.open.return_value = ok_resp
        with patch.object(settings_logic.urllib.request, "build_opener", return_value=fake_opener) as mock_build:
            ok, models, _ = settings_logic._fallback_fetch_models("https://api.deepseek.com/v1", "sk-test12345678")
            self.assertTrue(ok)
            self.assertEqual(models, ["deepseek-chat"])
            self.assertTrue(any(isinstance(h, settings_logic._NoRedirectHandler) for h in mock_build.call_args.args))

        # 3) patch.object(chat_panel, "QMessageBox", ...) 穿透 persistence.confirm_context_awareness_permission
        called = []

        class _StubMsgBox:
            Information = QMessageBox.Information
            AcceptRole = QMessageBox.AcceptRole
            RejectRole = QMessageBox.RejectRole

            def __init__(self, parent=None):
                self.buttons = []
                called.append(parent)

            def setIcon(self, _icon):
                pass

            def setWindowTitle(self, _title):
                pass

            def setText(self, _text):
                pass

            def addButton(self, label, role):
                btn = SimpleNamespace(label=label, role=role)
                self.buttons.append(btn)
                return btn

            def setDefaultButton(self, _btn):
                pass

            def exec(self):
                self._clicked = next(b for b in self.buttons if b.label == "确认开启")
                return 0

            def clickedButton(self):
                return self._clicked

        dummy_panel = SimpleNamespace()
        with patch.object(chat_panel, "QMessageBox", _StubMsgBox):
            self.assertTrue(settings_logic.confirm_context_awareness_permission(dummy_panel))
        self.assertEqual(called, [dummy_panel])


if __name__ == "__main__":
    unittest.main()

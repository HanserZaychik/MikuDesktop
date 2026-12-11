# -*- coding: utf-8 -*-
"""v4.2 Phase 2 工程债清仓与三大巨石拆解专项门禁测试。"""
from __future__ import annotations

import ast
import importlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load_check_quality():
    spec = importlib.util.spec_from_file_location("miku_check_quality_p2", ROOT / "tools" / "check_quality.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class V42Phase2DebtAndSplitsTests(unittest.TestCase):
    """锁定 v4.2 Phase 2 清仓红线：AST 静默异常门禁、getattr 压降、三大巨石拆分与零反向依赖。"""

    def test_silent_except_ast_gate_passes_repo_and_blocks_regression(self):
        cq = _load_check_quality()
        res = cq.check_silent_excepts(ROOT)
        self.assertTrue(res["ok"], f"静默异常防回退门禁未通过: {res}")
        self.assertEqual(res["violations"], [])
        self.assertLessEqual(res["total"], 15)
        self.assertGreaterEqual(res["allowed_count"], 1)

        # 负向校验：新增未记录日志的宽泛 except Exception: pass 必须立即被 AST 门禁拦截
        with tempfile.TemporaryDirectory(prefix="miku-v42-silent-neg-") as tmp:
            fake = Path(tmp)
            (fake / "miku_core").mkdir()
            (fake / "miku_core" / "runtime_log.py").write_text(
                "def ok():\n    try:\n        pass\n    except Exception:\n        pass\n",
                encoding="utf-8",
            )
            self.assertTrue(cq.check_silent_excepts(fake)["ok"])

            (fake / "demo_bad.py").write_text(
                "def bad():\n    try:\n        return 1\n    except Exception:\n        pass\n",
                encoding="utf-8",
            )
            bad_res = cq.check_silent_excepts(fake)
            self.assertFalse(bad_res["ok"], "非白名单宽泛 except Exception: pass 必须拦截")
            self.assertEqual(len(bad_res["violations"]), 1)
            self.assertEqual(bad_res["violations"][0]["file"], "demo_bad.py")

            # 窄异常收窄（如 except OSError: pass）允许通过
            (fake / "demo_bad.py").write_text(
                "def narrow():\n    try:\n        return 1\n    except OSError:\n        pass\n",
                encoding="utf-8",
            )
            self.assertTrue(cq.check_silent_excepts(fake)["ok"])

    def test_repo_getattr_budget_under_850_and_zero_reverse_pajama_rig_imports(self):
        cq = _load_check_quality()
        prod_files = cq._iter_production_py_files(ROOT)
        getattr_total = 0
        for py in prod_files:
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
                    getattr_total += 1
        self.assertLessEqual(getattr_total, 850, f"全仓生产源码 getattr 数量反弹至 {getattr_total}（红线 <= 850）")

        # miku_render/ 物理零反向导入根目录 pajama_rig
        reverse_hits: list[str] = []
        for py in sorted((ROOT / "miku_render").rglob("*.py")):
            if "__pycache__" in py.parts:
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "pajama_rig":
                    reverse_hits.append(f"{py.relative_to(ROOT).as_posix()}:{node.lineno}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "pajama_rig":
                            reverse_hits.append(f"{py.relative_to(ROOT).as_posix()}:{node.lineno}")
        self.assertEqual(reverse_hits, [], f"miku_render/ 仍存在根目录 pajama_rig 反向依赖: {reverse_hits}")

    def test_top3_monoliths_split_line_budgets_and_pajama_rig_identity_shim(self):
        pajama_shim_lines = (ROOT / "pajama_rig.py").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(pajama_shim_lines), 5, "pajama_rig.py 应保持标准 5 行同对象 shim")
        self.assertLess(len((ROOT / "miku_render" / "pajama_rig.py").read_text(encoding="utf-8").splitlines()), 900)
        self.assertLess(len((ROOT / "scene_mode_manager.py").read_text(encoding="utf-8").splitlines()), 850)
        self.assertLess(len((ROOT / "pet_skin_pipeline.py").read_text(encoding="utf-8").splitlines()), 850)
        self.assertLess(len((ROOT / "desktop_shell.py").read_text(encoding="utf-8").splitlines()), 1100)

        root_mod = importlib.import_module("pajama_rig")
        pkg_mod = importlib.import_module("miku_render.pajama_rig")
        self.assertIs(root_mod, pkg_mod, "根目录 pajama_rig 与 miku_render.pajama_rig 必须指向同一模块对象")
        self.assertTrue(hasattr(root_mod, "PajamaPuppetRig"))

        # 验证拆分后公共符号与 Mixin 入口均完备
        sm_mod = importlib.import_module("scene_mode_manager")
        for attr in ("set_temp_dnd", "sync_focus_ambient", "execute_chat_action", "summarize_today", "show_focus_notice"):
            self.assertTrue(hasattr(sm_mod.SceneModeManager, attr), f"SceneModeManager 缺少 {attr}")

        psp_mod = importlib.import_module("pet_skin_pipeline")
        for sym in ("PetSkinPipeline", "effective_render_dpr", "release_skin_resources", "set_controller_skin"):
            self.assertTrue(hasattr(psp_mod, sym), f"pet_skin_pipeline 缺少兼容导出 {sym}")


if __name__ == "__main__":
    unittest.main()

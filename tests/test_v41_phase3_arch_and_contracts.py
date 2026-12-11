# -*- coding: utf-8 -*-
"""v4.1 Phase 3-B 架构拆分、类型契约激活、向后兼容 mock 穿透与全仓 getattr 收敛门禁测试。"""
from __future__ import annotations

import array
import ast
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
SKIP_PARTS = frozenset({".venv", "build", "dist", "__pycache__", "tests", ".git", "tools"})

TOP5_HOTSPOT_BASELINES: dict[str, int] = {
    "scene_mode_manager.py": 159,
    "music_coordinator.py": 144,
    "pet_skin_pipeline.py": 195,
    "desktop_shell.py": 112,
    "rig.py": 127,
}
REPO_PROD_GETATTR_BASELINE = 1926


def _line_count(rel_path: str) -> int:
    return len((REPO_ROOT / rel_path).read_text(encoding="utf-8").splitlines())


def _count_getattr_calls(path: Path) -> int:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path))
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
    )


def _iter_prod_py_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(REPO_ROOT.rglob("*.py")):
        rel_parts = path.relative_to(REPO_ROOT).parts
        if any(part in SKIP_PARTS for part in rel_parts):
            continue
        files.append(path)
    return files


def _collect_imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


class TestMonolithSplitsAndBoundaries(unittest.TestCase):
    """验证 5 大巨石行数预算、6 个新子模块存在性与 Tier A 零 PySide6 隔离。"""

    def test_five_monoliths_under_line_budgets(self) -> None:
        budgets = {
            "codex_ui.py": 1300,
            "codex.py": 1250,
            "ambient_sound.py": 1150,
            "miku_services/sing_cover_engine.py": 1280,
            "pajama_rig.py": 1700,
        }
        for rel_path, limit in budgets.items():
            actual = _line_count(rel_path)
            self.assertLess(
                actual,
                limit,
                f"{rel_path} 行数 {actual} 未低于目标上限 {limit}",
            )

    def test_six_extracted_submodules_exist_and_total_over_2500_lines(self) -> None:
        submodules = {
            "miku_ui/codex_emblems.py": 400,
            "miku_core/codex_catalog.py": 400,
            "miku_audio/ambient_synth.py": 350,
            "miku_services/sing_cover_http.py": 350,
            "miku_render/pajama_springs.py": 150,
            "miku_render/pajama_expressions.py": 250,
        }
        total = 0
        for rel_path, min_lines in submodules.items():
            full = REPO_ROOT / rel_path
            self.assertTrue(full.is_file(), f"拆分产物缺失: {rel_path}")
            lines = _line_count(rel_path)
            self.assertGreaterEqual(lines, min_lines, f"{rel_path} 行数过少: {lines} < {min_lines}")
            total += lines
        self.assertGreater(total, 2500, f"6 个拆分高内聚子模块总行数应 > 2500，实际 {total}")

    def test_tier_a_new_modules_zero_qt_ast_and_subprocess(self) -> None:
        tier_a_files = (
            "miku_core/codex_catalog.py",
            "miku_audio/ambient_synth.py",
            "miku_core/contracts.py",
            "miku_core/controller_state.py",
        )
        for rel_path in tier_a_files:
            mods = _collect_imported_modules(REPO_ROOT / rel_path)
            qt_mods = {m for m in mods if m.startswith(("PySide6", "PyQt"))}
            self.assertEqual(qt_mods, set(), f"{rel_path} 禁止导入 Qt 模块，发现: {qt_mods}")

        probe = (
            "import sys, miku_core.codex_catalog, miku_audio.ambient_synth, miku_core.contracts; "
            "qt = [m for m in sys.modules if m.startswith(('PySide6', 'PyQt'))]; "
            "assert not qt, f'unexpected Qt modules loaded: {qt}'; "
            "print('OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Tier A 独立进程导入校验失败:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("OK", proc.stdout)


class TestReexportsAndMockPenetration(unittest.TestCase):
    """验证拆分后 100% 符号向后兼容与单测 patch mock 穿透。"""

    def test_codex_catalog_reexports(self) -> None:
        import codex
        from miku_core import codex_catalog

        for sym in (
            "ALL_ENTRIES",
            "CATALOG_BY_VOLUME",
            "VOLUME_TITLES",
            "VOLUME_TAB_LABELS",
            "VOLUMES",
            "_build_term_entries",
            "_build_encounter_entries",
            "_build_glimmer_entries",
        ):
            self.assertTrue(hasattr(codex, sym), f"codex 缺少向后兼容导出符号: {sym}")
        self.assertIs(codex._build_term_entries, codex_catalog._build_term_entries)
        self.assertIs(codex._build_encounter_entries, codex_catalog._build_encounter_entries)
        self.assertIs(codex._build_glimmer_entries, codex_catalog._build_glimmer_entries)
        self.assertEqual(len(codex.ALL_ENTRIES), 80)

    def test_codex_ui_emblems_reexports(self) -> None:
        import codex_ui
        from miku_ui import codex_emblems

        for sym in (
            "VERMILION_SEAL_COLOR",
            "_draw_badge_in_circle",
            "_draw_sealed_medallion",
            "_draw_flower_emblem",
            "_draw_term_fallback_emblem",
            "_draw_encounter_vector_emblem",
            "_draw_glimmer_vector_emblem",
        ):
            self.assertIs(
                getattr(codex_ui, sym),
                getattr(codex_emblems, sym),
                f"codex_ui.{sym} 应与 miku_ui.codex_emblems.{sym} 保持同源导出",
            )

    def test_ambient_sound_mock_penetration(self) -> None:
        import ambient_sound
        from miku_audio import ambient_synth

        calls: list[str] = []

        def fake_synth(kind: str, cancel_event=None):
            calls.append(kind)
            return array.array("h", [0] * 32)

        with tempfile.TemporaryDirectory(prefix="miku-phase3-amb-") as tmp_dir:
            root = Path(tmp_dir)
            with patch.object(ambient_sound, "_synthesize_samples", side_effect=fake_synth):
                out1 = ambient_sound.ensure_ambient_wav(root, "rain")
                self.assertIsNotNone(out1)
                assert out1 is not None
                self.assertTrue(out1.is_file())
                out2 = ambient_synth.ensure_ambient_wav(root, "fireplace")
                self.assertIsNotNone(out2)
                assert out2 is not None
                self.assertTrue(out2.is_file())

        self.assertEqual(calls, ["rain", "fireplace"])

    def test_sing_cover_http_mock_penetration(self) -> None:
        from miku_services import sing_cover_engine, sing_cover_http

        for sym in (
            "check_local_sing_health",
            "submit_cover_job",
            "poll_cover_job",
            "cancel_cover_job",
            "fetch_remote_library",
            "remix_cover_track",
            "delete_remote_cover",
            "try_shutdown_loopback_sing",
            "_urlopen_local_aware",
        ):
            self.assertTrue(hasattr(sing_cover_engine, sym), f"sing_cover_engine 缺少导出: {sym}")

        seen_urls: list[str] = []

        class _FakeResp:
            status = 200

            def __init__(self, payload: bytes) -> None:
                self._buf = io.BytesIO(payload)

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        def fake_urlopen(req, timeout=5.0):
            url = getattr(req, "full_url", str(req))
            seen_urls.append(url)
            body = json.dumps({"status": "ok", "model_loaded": True, "engine": "mock-svc"}).encode("utf-8")
            return _FakeResp(body)

        with patch.object(sing_cover_engine, "_urlopen_local_aware", side_effect=fake_urlopen):
            ok1, _msg1, _data1 = sing_cover_engine.check_local_sing_health("http://127.0.0.1:19882")
            self.assertTrue(ok1)
            ok2, _msg2, _data2 = sing_cover_http.check_local_sing_health("http://127.0.0.1:19882")
            self.assertTrue(ok2)

        self.assertEqual(len(seen_urls), 2)
        self.assertTrue(all(u.endswith("/health") for u in seen_urls))

    def test_pajama_rig_springs_and_expressions_reexports(self) -> None:
        import pajama_rig
        from miku_render import pajama_expressions, pajama_springs

        for sym in ("_periodic_hermite", "_LazyPropsMap", "_ScalarSpring", "_ChainSpring"):
            self.assertIs(getattr(pajama_rig, sym), getattr(pajama_springs, sym))

        keys = ((0.0, 1.0), (0.5, 2.0), (1.0, 1.0))
        self.assertAlmostEqual(pajama_rig._periodic_hermite(0.0, 1.0, keys), 1.0, places=5)
        self.assertAlmostEqual(pajama_rig._periodic_hermite(0.5, 1.0, keys), 2.0, places=5)
        spring = pajama_rig._ScalarSpring(value=0.0)
        val = spring.step(1.0, 0.05)
        self.assertGreater(val, 0.0)
        self.assertTrue(callable(pajama_expressions.paint_face))


class TestContractsActivationAndGetattrConvergence(unittest.TestCase):
    """验证 ControllerProtocol 生产激活、controller_settings 契约及 AST 实测 getattr 收敛。"""

    def test_contracts_production_references_at_least_five_files(self) -> None:
        referencing_files: list[str] = []
        for path in _iter_prod_py_files():
            rel = path.relative_to(REPO_ROOT).as_posix()
            if rel == "miku_core/contracts.py":
                continue
            mods = _collect_imported_modules(path)
            if "miku_core.contracts" in mods:
                referencing_files.append(rel)

        self.assertGreaterEqual(
            len(referencing_files),
            5,
            f"miku_core.contracts 生产引用文件不足 5 个，当前 ({len(referencing_files)}): {referencing_files}",
        )
        for required in (
            "scene_mode_manager.py",
            "music_coordinator.py",
            "pet_skin_pipeline.py",
            "desktop_shell.py",
        ):
            self.assertIn(required, referencing_files)

    def test_controller_settings_and_settings_dict_contract(self) -> None:
        from miku_core.contracts import controller_settings

        self.assertEqual(controller_settings(None), {})
        self.assertEqual(controller_settings(SimpleNamespace()), {})
        self.assertEqual(controller_settings(SimpleNamespace(store=None)), {})
        self.assertEqual(controller_settings(SimpleNamespace(store=SimpleNamespace(settings="invalid"))), {})

        backing = {"skin": "kimono", "volume": 65}
        ctrl = SimpleNamespace(store=SimpleNamespace(settings=backing))
        self.assertIs(controller_settings(ctrl), backing)

        state_src = (REPO_ROOT / "miku_core" / "controller_state.py").read_text(encoding="utf-8")
        contracts_src = (REPO_ROOT / "miku_core" / "contracts.py").read_text(encoding="utf-8")
        self.assertIn("class SettingsDict", state_src)
        self.assertIn("SettingsDict as SettingsDict", contracts_src)

    def test_top5_and_repo_getattr_ast_convergence(self) -> None:
        hotspot_counts = {
            rel: _count_getattr_calls(REPO_ROOT / rel)
            for rel in TOP5_HOTSPOT_BASELINES
        }
        baseline_top5 = sum(TOP5_HOTSPOT_BASELINES.values())
        current_top5 = sum(hotspot_counts.values())
        top5_reduction = baseline_top5 - current_top5

        self.assertGreaterEqual(
            top5_reduction,
            350,
            f"Top 5 热点文件 getattr 削减不足 350 次（基线 {baseline_top5} -> 当前 {current_top5}，净降 {top5_reduction}，明细 {hotspot_counts}）",
        )
        self.assertLessEqual(
            hotspot_counts["rig.py"],
            10,
            f"rig.py 热路径 getattr 应 <= 10，实际 {hotspot_counts['rig.py']}",
        )

        repo_total = sum(_count_getattr_calls(p) for p in _iter_prod_py_files())
        repo_reduction = REPO_PROD_GETATTR_BASELINE - repo_total
        self.assertGreaterEqual(
            repo_reduction,
            350,
            f"全仓生产代码 getattr 净削减不足 350 次（基线 {REPO_PROD_GETATTR_BASELINE} -> 当前 {repo_total}，净降 {repo_reduction}）",
        )


if __name__ == "__main__":
    unittest.main()

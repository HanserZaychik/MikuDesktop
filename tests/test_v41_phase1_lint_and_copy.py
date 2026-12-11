# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 1-C 专项单元测试：
1. tools/check_quality.py 全仓 5 子包隐私盲区封堵、build/lint_venv 隔离复用 .venv 零污染、
   --strict-external 终结假绿、Tier A 0 容忍与 Tier B 存量基线零新增实测；
2. settings_store.py 新增 tts_event_local_sla_ms / tts_event_api_sla_ms / tts_event_warmup_enabled
   契约默认值、边界归一化与冷启动零重型顶层导入；
3. 6 处明制冬装文案补齐（skin_manifest / settings_store / api_protocol / offline_companion / sleep_schedule）；
4. 450×580 最小窗宽与 150% DPI 下设置页全部下拉框 0 处「…」截断、全部 CheckBox 0 水平溢出、
   全部按钮/下拉选项 0 尾部省略号，且详细说明完整写入 toolTip()。
"""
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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_services import api_protocol
import offline_companion
from settings_store import CHAT_BACKENDS, DEFAULTS, SKINS, Store
import skin_manifest as sm
import sleep_schedule

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QPushButton,
        QScrollArea,
        QStyle,
        QStyleOptionComboBox,
    )
    import main
    from miku_ui.settings import presets as settings_presets


def _load_check_quality():
    spec = importlib.util.spec_from_file_location("miku_v41_check_quality", str(ROOT / "tools" / "check_quality.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class IsolatedLintGateAndPrivacyCoverageTests(unittest.TestCase):
    """验证隔离 build/lint_venv 硬门禁、5 子包隐私全覆盖与反例拦截。"""

    def test_production_file_scan_covers_all_five_subpackages_and_catches_ui_render_gwt(self):
        cq = _load_check_quality()
        self.assertEqual(
            cq.PRODUCTION_SUBPACKAGES,
            ("miku_core", "miku_audio", "miku_render", "miku_ui", "miku_services"),
        )
        prod_files = cq._iter_production_py_files(ROOT)
        rels = {p.relative_to(ROOT).as_posix() for p in prod_files}
        self.assertGreaterEqual(len(prod_files), 198, f"生产源码扫描数异常偏少: {len(prod_files)}")
        for pkg in ("miku_core/", "miku_audio/", "miku_render/", "miku_ui/", "miku_services/"):
            self.assertTrue(any(r.startswith(pkg) for r in rels), f"漏扫子包: {pkg}")

        # 反例：在原本被遗漏的 miku_ui/ 与 miku_render/ 植入 GetWindowTextW，必须精确捕获
        with tempfile.TemporaryDirectory(prefix="miku-v41-gwt-") as tmp:
            fake = Path(tmp)
            (fake / "miku_ui").mkdir()
            (fake / "miku_render").mkdir()
            (fake / "miku_ui" / "spy_ui.py").write_text("def leak(u):\n    return u.GetWindowTextW(1)\n", encoding="utf-8")
            (fake / "miku_render" / "spy_render.py").write_text("fn = getattr(u, 'GetWindowTextW')\n", encoding="utf-8")
            res = cq.check_privacy_redlines(fake)
            self.assertFalse(res["ok"])
            violated_files = {v["file"] for v in res["get_window_text_violations"]}
            self.assertEqual(violated_files, {"miku_ui/spy_ui.py", "miku_render/spy_render.py"})

    def test_strict_external_rejects_missing_tools_no_fake_green(self):
        cq = _load_check_quality()
        with tempfile.TemporaryDirectory(prefix="miku-v41-strict-") as tmp:
            fake = Path(tmp)
            for rel, _op, _budget in cq.LINE_BUDGET_SPECS:
                target = fake / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("x = 1\n", encoding="utf-8")
            (fake / "miku_core").mkdir()
            (fake / "miku_core" / "ok.py").write_text("x: int = 1\n", encoding="utf-8")
            (fake / "miku_audio").mkdir()
            (fake / "miku_audio" / "ok.py").write_text("x: int = 1\n", encoding="utf-8")

            with patch.object(cq, "_resolve_external_tool", return_value=None):
                non_strict = cq.run_quality_checks(
                    fake,
                    skip_cold_boot=True,
                    run_ruff=True,
                    run_pyright=True,
                    strict_external=False,
                )
                self.assertTrue(non_strict["ok"])

                strict_rep = cq.run_quality_checks(
                    fake,
                    skip_cold_boot=True,
                    run_ruff=True,
                    run_pyright=True,
                    strict_external=True,
                )
                self.assertFalse(strict_rep["ok"], "--strict-external 下缺失工具严禁假绿")
                self.assertFalse(strict_rep["external_tools"]["ruff_tier_a"]["ok"])
                self.assertFalse(strict_rep["external_tools"]["basedpyright_tier_a"]["ok"])

    def test_lint_venv_isolation_pth_baselines_and_real_venv_purity(self):
        cq = _load_check_quality()
        lint_venv = ROOT / "build" / "lint_venv"
        ruff_exe = lint_venv / "Scripts" / "ruff.exe"
        bp_exe = lint_venv / "Scripts" / "basedpyright.exe"
        pth_file = lint_venv / "Lib" / "site-packages" / "_miku_project_deps.pth"

        self.assertTrue(ruff_exe.is_file(), f"缺少隔离 ruff: {ruff_exe}")
        self.assertTrue(bp_exe.is_file(), f"缺少隔离 basedpyright: {bp_exe}")
        self.assertTrue(pth_file.is_file(), f"缺少零污染复用 .pth: {pth_file}")
        self.assertEqual(
            Path(pth_file.read_text(encoding="utf-8").strip()).resolve(),
            (ROOT / ".venv" / "Lib" / "site-packages").resolve(),
        )
        self.assertEqual(Path(cq._resolve_external_tool("ruff", ROOT)).resolve(), ruff_exe.resolve())
        self.assertEqual(Path(cq._resolve_external_tool("basedpyright", ROOT)).resolve(), bp_exe.resolve())

        # .venv 绝对零污染：严禁出现 ruff / basedpyright
        venv_site = ROOT / ".venv" / "Lib" / "site-packages"
        installed_names = {p.name.lower() for p in venv_site.iterdir()} if venv_site.is_dir() else set()
        for forbidden in ("ruff", "basedpyright", "pyright"):
            self.assertFalse(
                any(n == forbidden or n.startswith(f"{forbidden}-") for n in installed_names),
                f".venv 被污染，发现禁止包: {forbidden}",
            )

        # v4.2 起全部 5 个领域子包均已 0 Error 晋升 Tier A，旧 Tier B 基线文件已清零退场
        for pkg in ("miku_core", "miku_audio", "miku_services", "miku_ui", "miku_render"):
            self.assertIn(pkg, cq.TIER_A_TARGETS, f"{pkg} 应已晋升至 Tier A 0 容忍硬门禁")
        self.assertEqual(cq.TIER_B_TARGETS, ())
        self.assertFalse((ROOT / ".basedpyright" / "ruff_tier_b_baseline.json").exists(), "Ruff Tier B 基线应已清零移除")
        self.assertFalse((ROOT / ".basedpyright" / "baseline.json").exists(), "Basedpyright Tier B 基线应已清零移除")

    def test_real_tools_catch_synthetic_tier_a_errors_and_tier_b_new_ruff_violations(self):
        cq = _load_check_quality()
        ruff_exe = ROOT / "build" / "lint_venv" / "Scripts" / "ruff.exe"
        bp_exe = ROOT / "build" / "lint_venv" / "Scripts" / "basedpyright.exe"
        lint_py = ROOT / "build" / "lint_venv" / "Scripts" / "python.exe"

        with tempfile.TemporaryDirectory(prefix="miku-v41-neg-lint-") as tmp:
            fake = Path(tmp)
            (fake / "pyproject.toml").write_text((ROOT / "pyproject.toml").read_text(encoding="utf-8"), encoding="utf-8")
            (fake / "miku_core").mkdir()
            bad_core = fake / "miku_core" / "broken.py"
            bad_core.write_text("x: int = 'wrong_type'\ny = undefined_symbol_xyz\n", encoding="utf-8")

            r_ruff = subprocess.run([str(ruff_exe), "check", str(bad_core)], cwd=str(fake), capture_output=True, text=True, timeout=30)
            self.assertNotEqual(r_ruff.returncode, 0, "ruff 应拦截未定义符号 F821")

            r_bp = subprocess.run(
                [str(bp_exe), "--pythonpath", str(lint_py), str(bad_core)],
                cwd=str(fake),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(r_bp.returncode, 0, "basedpyright 应拦截类型不匹配错误")

            # Tier B ruff 基线零新增验证
            (fake / "miku_services").mkdir()
            mod = fake / "miku_services" / "sample.py"
            mod.write_text("import os\nx = 1\n", encoding="utf-8")
            (fake / ".basedpyright").mkdir()
            (fake / ".basedpyright" / "ruff_tier_b_baseline.json").write_text(
                json.dumps({"schema_version": 1, "tier": "B", "counts": {"miku_services/sample.py:F401": 1}}),
                encoding="utf-8",
            )
            with patch.object(cq, "_resolve_external_tool", return_value=str(ruff_exe)), \
                    patch.object(cq, "TIER_B_TARGETS", ("miku_services",)):
                ok_res = cq._run_ruff_tier_b(fake, enabled=True, strict=True)
                self.assertTrue(ok_res["ok"], f"存量基线内应放行: {ok_res}")

                mod.write_text("import os\nimport sys\nx = 1\n", encoding="utf-8")
                fail_res = cq._run_ruff_tier_b(fake, enabled=True, strict=True)
                self.assertFalse(fail_res["ok"], "新增存量外 F401 必须立即拦阻")
                self.assertTrue(fail_res["new_violations"])

    def test_cli_with_external_strict_passes_and_cold_boot_under_budget(self):
        res = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "tools" / "check_quality.py"),
                "--with-external",
                "--strict-external",
                "--json",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(res.returncode, 0, f"门禁失败:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])
        self.assertLess(payload["checks"]["cold_boot"]["elapsed_ms"], 300.0)
        self.assertGreaterEqual(payload["checks"]["privacy_redlines"]["scanned_production_files"], 198)
        for key in ("ruff_tier_a", "basedpyright_tier_a"):
            self.assertTrue(payload["external_tools"][key]["ran"], f"{key} 未真实执行")
            self.assertTrue(payload["external_tools"][key]["ok"], f"{key} 未通过: {payload['external_tools'][key]}")
        for key in ("ruff_tier_b", "basedpyright_tier_b"):
            self.assertTrue(payload["external_tools"][key]["ok"], f"{key} 未通过: {payload['external_tools'][key]}")


class SettingsContractAndWinterCopyTests(unittest.TestCase):
    """验证 Phase 1-B 新增默认键归一化、冷启动红线与 6 处明制冬装文案一致性。"""

    def test_tts_event_sla_and_warmup_settings_contract_and_cold_import_purity(self):
        self.assertEqual(DEFAULTS["tts_event_local_sla_ms"], 2200)
        self.assertEqual(DEFAULTS["tts_event_api_sla_ms"], 1800)
        self.assertTrue(DEFAULTS["tts_event_warmup_enabled"])

        with tempfile.TemporaryDirectory(prefix="miku-v41-settings-") as tmp:
            store = Store(Path(tmp))
            self.assertEqual(store.settings["tts_event_local_sla_ms"], 2200)
            self.assertEqual(store.settings["tts_event_api_sla_ms"], 1800)
            self.assertTrue(store.settings["tts_event_warmup_enabled"])

            # 边界钳制与非法类型回退
            store.update(
                {
                    "tts_event_local_sla_ms": 100,
                    "tts_event_api_sla_ms": 99999,
                    "tts_event_warmup_enabled": False,
                },
                save=True,
            )
            reloaded = Store(Path(tmp))
            self.assertEqual(reloaded.settings["tts_event_local_sla_ms"], 450)
            self.assertEqual(reloaded.settings["tts_event_api_sla_ms"], 6000)
            self.assertFalse(reloaded.settings["tts_event_warmup_enabled"])

            reloaded.update(
                {
                    "tts_event_local_sla_ms": True,
                    "tts_event_api_sla_ms": "not-an-int",
                    "tts_event_warmup_enabled": "yes",
                }
            )
            self.assertEqual(reloaded.settings["tts_event_local_sla_ms"], 2200)
            self.assertEqual(reloaded.settings["tts_event_api_sla_ms"], 1800)
            self.assertTrue(reloaded.settings["tts_event_warmup_enabled"])

        # settings_store.py 顶层不得恢复重量级导入
        tree = ast.parse((ROOT / "settings_store.py").read_text(encoding="utf-8"))
        top_mods: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        for heavy in ("ctypes", "json", "skin_manifest", "PySide6", "chat_history", "shutil"):
            self.assertNotIn(heavy, top_mods, f"settings_store.py 顶层恢复了重量级导入: {heavy}")

    def test_six_winter_hanfu_copy_fixes_and_no_english_skin_key_leak(self):
        # 1 & 2: skin_manifest.json 与 skin_manifest.py
        raw_manifest = json.loads((ROOT / "assets" / "skin_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_manifest, sm._FALLBACK_MANIFEST_DATA)
        manifest = sm.load_skin_manifest(ROOT / "assets")
        self.assertEqual(manifest.auto_mode.label, "按时段自动（冬装/睡衣）")
        self.assertEqual(
            manifest.auto_mode.announce_hint,
            "11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣",
        )
        self.assertEqual(sm.SkinAutoMode().label, "按时段自动（冬装/睡衣）")
        self.assertEqual(
            sm.SkinAutoMode().announce_hint,
            "11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣",
        )

        # 3: settings_store.py SKINS 与 CHAT_BACKENDS
        self.assertEqual(SKINS["auto"], "按时段自动（冬装/睡衣）")
        self.assertEqual(sm.build_skins_dict(assets_root=ROOT / "assets"), SKINS)
        self.assertEqual(CHAT_BACKENDS["auto"], "自动（优先 API / 离线）")
        self.assertEqual(CHAT_BACKENDS["api"], "通用对话 API（推荐）")

        # 4: miku_services/api_protocol.py _SKIN_LABELS 不再向 LLM 泄露英文 winter_hanfu
        self.assertEqual(api_protocol._SKIN_LABELS.get("winter_hanfu"), "明制冬装")
        ctx_desktop = api_protocol._format_desktop_context(
            {"desktop": {"skin": "winter_hanfu", "mode": "normal"}},
            datetime(2026, 12, 9, 14, 0),
            {},
        )
        self.assertIn("明制冬装", ctx_desktop)
        self.assertNotIn("winter_hanfu", ctx_desktop)
        ctx_settings = api_protocol._format_desktop_context(
            {},
            datetime(2026, 12, 9, 14, 0),
            {"skin": "winter_hanfu"},
        )
        self.assertIn("明制冬装", ctx_settings)
        self.assertNotIn("winter_hanfu", ctx_settings)

        # 5: offline_companion.py skin_auto 回复池首条覆盖明制冬装/花间汉服/居家睡衣
        skin_auto_first = offline_companion._ACTION_REPLY_POOLS["skin_auto"][0]
        self.assertIn("明制冬装", skin_auto_first)
        self.assertIn("花间汉服", skin_auto_first)
        self.assertIn("居家睡衣", skin_auto_first)

        # 6: sleep_schedule.py 文档注释同步明制冬装
        doc = sleep_schedule.resolve_scheduled_skin.__doc__ or ""
        self.assertIn("明制冬装", doc)
        self.assertIn("居家睡衣", doc)
        self.assertIn("花间汉服", doc)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Settings450pxZeroTruncationTests(unittest.TestCase):
    """实测 450×580 最小窗宽与 150% DPI 下设置页 0 截断、0 溢出与 0 尾部省略号。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v41-ui450-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 9, 14, 0))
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

    def _assert_container_zero_truncation(self, root_widget, *, label: str, max_checkbox_width: int = 321):
        for cb in root_widget.findChildren(QComboBox):
            if not cb.isVisible():
                continue
            orig_idx = cb.currentIndex()
            try:
                for idx in range(cb.count()):
                    model = cb.model()
                    item = model.item(idx) if hasattr(model, "item") else None
                    if item is not None and not item.isEnabled():
                        continue
                    cb.setCurrentIndex(idx)
                    self.app.processEvents()
                    full_text = cb.currentText()
                    self.assertFalse(
                        full_text.endswith("…"),
                        f"{label} 下拉选项禁止尾部省略号: {full_text!r}",
                    )
                    elided = cb.elided_text() if hasattr(cb, "elided_text") else full_text
                    self.assertEqual(
                        elided,
                        full_text,
                        f"{label} 下拉框 {cb.accessibleName() or cb.objectName()} 发生截断: {full_text!r} -> {elided!r}",
                    )
                    opt = QStyleOptionComboBox()
                    cb.initStyleOption(opt)
                    edit_rect = cb.style().subControlRect(QStyle.CC_ComboBox, opt, QStyle.SC_ComboBoxEditField, cb)
                    self.assertLessEqual(
                        cb.fontMetrics().horizontalAdvance(full_text),
                        edit_rect.width(),
                        f"{label} 下拉文本宽超编辑区: {full_text!r}",
                    )
            finally:
                cb.setCurrentIndex(orig_idx)

        for chk in root_widget.findChildren(QCheckBox):
            if not chk.isVisible():
                continue
            sh_w = chk.sizeHint().width()
            self.assertLessEqual(
                sh_w,
                chk.width(),
                f"{label} CheckBox 溢出实际宽度: {chk.text()!r} (sizeHint={sh_w} > width={chk.width()})",
            )
            self.assertLessEqual(
                sh_w,
                max_checkbox_width,
                f"{label} CheckBox 超过 321px 上限: {chk.text()!r} (sizeHint={sh_w})",
            )

        for btn in root_widget.findChildren(QPushButton):
            self.assertFalse(
                btn.text().endswith("…"),
                f"{label} 按钮禁止尾部省略号: {btn.text()!r}",
            )

    def test_450x580_all_combos_checkboxes_buttons_and_tooltips_clean(self):
        self.assertEqual(settings_presets.ASR_MODES["api"], "外部语音识别 API")
        self.assertEqual(settings_presets.ASR_MODES["local"], "本机离线 ASR（推荐）")

        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        # 展开所有条件子容器确保全量控件在 450px 下受检
        p.memory_embedding_enabled.setChecked(True)
        p.sing_local_enabled.setChecked(True)
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        self.app.processEvents()

        # 1) 常用精简视图
        p.set_settings_view_mode("simple", persist=False)
        self.app.processEvents()
        self.assertEqual(p.simple_settings_view.scroll_area.horizontalScrollBar().maximum(), 0)
        self._assert_container_zero_truncation(p.simple_settings_view, label="SimpleView@450x580")

        # 2) 全部 5 个高级设置页签（Tab 4 分别验证 local 与 api 两个动态子容器）
        p.set_settings_view_mode("advanced", persist=False)
        for tidx in range(p.settings_tabs.count()):
            p.settings_tabs.setCurrentIndex(tidx)
            self.app.processEvents()
            scroll = p.settings_tabs.widget(tidx)
            self.assertIsInstance(scroll, QScrollArea)
            modes = ("local", "api") if tidx == 4 else ("default",)
            for mode in modes:
                if tidx == 4:
                    p.tts_mode.setCurrentIndex(p.tts_mode.findData(mode))
                    self.app.processEvents()
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    f"450x580 Tab {tidx} ({mode}) 出现水平滚动条溢出",
                )
                self._assert_container_zero_truncation(scroll, label=f"Tab{tidx}({mode})@450x580")

        # 3) 关键精炼控件 tooltip 完整保留原说明
        self.assertIn("明制冬装", p.skin_choice.toolTip())
        self.assertIn("明制冬装", p.simple_settings_view.skin_choice.toolTip())
        self.assertIn("OpenAI", p.chat_backend.toolTip())
        self.assertIn("SenseVoice", p.asr_mode.toolTip())
        for chk in (
            p.daylight_lighting,
            p.context_awareness,
            p.focus_typing_companion,
            p.memory_embedding_enabled,
            p.tts_event_dynamic_local,
        ):
            self.assertTrue(bool(chk.toolTip().strip()), f"精炼 CheckBox 缺少 toolTip: {chk.text()!r}")

    def test_150_percent_dpi_subprocess_450x580_zero_truncation(self):
        probe = (
            "import os, tempfile\n"
            "from datetime import datetime\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "from unittest.mock import patch\n"
            "from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QPushButton, QScrollArea\n"
            "import main\n"
            "app = QApplication([])\n"
            "app.setStyle('Fusion')\n"
            "app.setStyleSheet(main.STYLE)\n"
            "with tempfile.TemporaryDirectory() as tmp:\n"
            "    with patch.object(main.native, 'IS_WINDOWS', False):\n"
            "        args = SimpleNamespace(data_dir=Path(tmp), offline=True, smoke_test=True, show_panel=False)\n"
            "        c = main.Controller(app, args, local_now=lambda: datetime(2026, 12, 9, 14, 0))\n"
            "        c.tick_timer.stop(); c.pet.timer.stop()\n"
            "        p = c.panel\n"
            "        p.tabs.setCurrentIndex(1)\n"
            "        p.resize(450, 580)\n"
            "        p.show(); app.processEvents()\n"
            "        p.memory_embedding_enabled.setChecked(True)\n"
            "        p.sing_local_enabled.setChecked(True)\n"
            "        issues = []\n"
            "        def scan(root, tag):\n"
            "            for cb in root.findChildren(QComboBox):\n"
            "                if not cb.isVisible(): continue\n"
            "                orig = cb.currentIndex()\n"
            "                for i in range(cb.count()):\n"
            "                    item = cb.model().item(i) if hasattr(cb.model(), 'item') else None\n"
            "                    if item is not None and not item.isEnabled(): continue\n"
            "                    cb.setCurrentIndex(i); app.processEvents()\n"
            "                    ft = cb.currentText()\n"
            "                    el = cb.elided_text() if hasattr(cb, 'elided_text') else ft\n"
            "                    if el != ft or ft.endswith('…'):\n"
            "                        issues.append(f'{tag}:combo:{ft}->{el}')\n"
            "                cb.setCurrentIndex(orig)\n"
            "            for chk in root.findChildren(QCheckBox):\n"
            "                if not chk.isVisible(): continue\n"
            "                if chk.sizeHint().width() > min(321, chk.width()):\n"
            "                    issues.append(f'{tag}:chk:{chk.text()}:{chk.sizeHint().width()}/{chk.width()}')\n"
            "            for btn in root.findChildren(QPushButton):\n"
            "                if btn.text().endswith('…'):\n"
            "                    issues.append(f'{tag}:btn:{btn.text()}')\n"
            "        p.set_settings_view_mode('simple', persist=False); app.processEvents()\n"
            "        scan(p.simple_settings_view, 'simple')\n"
            "        p.set_settings_view_mode('advanced', persist=False)\n"
            "        for tidx in range(p.settings_tabs.count()):\n"
            "            p.settings_tabs.setCurrentIndex(tidx); app.processEvents()\n"
            "            scroll = p.settings_tabs.widget(tidx)\n"
            "            if scroll.horizontalScrollBar().maximum() != 0:\n"
            "                issues.append(f'tab{tidx}:hscroll')\n"
            "            for tm in (('local', 'api') if tidx == 4 else ('default',)):\n"
            "                if tidx == 4:\n"
            "                    p.tts_mode.setCurrentIndex(p.tts_mode.findData(tm)); app.processEvents()\n"
            "                scan(scroll, f'tab{tidx}_{tm}')\n"
            "        c.shutdown()\n"
            "        assert p.devicePixelRatioF() >= 1.5, p.devicePixelRatioF()\n"
            "        assert not issues, issues\n"
            "        print('DPI_150_OK')\n"
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["QT_SCALE_FACTOR"] = "1.5"
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"150% DPI 检查失败:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        self.assertIn("DPI_150_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()

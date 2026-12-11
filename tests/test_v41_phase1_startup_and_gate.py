# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 1-A 专项测试：
1. 纯 QSS 模块 miku_ui/app_qss.py 零重依赖隔离、re-export 兼容与零 pt/小数 px 规范；
2. miku_ui/shell_tray.py 隐藏窗不强刷 .winId()（WA_WState_Created 保护）与不触发懒面板物化；
3. 真·懒构建 Panel + Controller.__init__ 显式 init_controller_runtime_state + 末态无损回放；
4. 首帧后 80ms 延迟字体/QSS 挂载、80ms 内提前开面板同步兜底、--show-panel/--smoke-test 同步路径；
5. --bench-first-frame 首帧埋点、real_env_smoke.py first_frame_ms 指标拆分与静态红线门禁。
"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_bootstrap
from miku_core.controller_state import CONTROLLER_RUNTIME_STATE_FIELDS
import real_env_smoke

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtWidgets import QApplication, QWidget
    import chat_panel
    import chat_panel_style
    import main
    import miku_ui.app_qss as app_qss
    import miku_ui.lazy_panel as lazy_panel
    import miku_ui.shell_tray as shell_tray


class PureQssAndStaticGateTests(unittest.TestCase):
    """验证 miku_ui/app_qss.py 拆分、冷导入干净度、行数红线与 app_bootstrap 顶层纯度。"""

    def test_lazy_exports_points_style_to_pure_app_qss_and_avoids_import_avalanche(self):
        self.assertEqual(app_bootstrap.LAZY_EXPORTS.get("STYLE"), ("miku_ui.app_qss", "STYLE"))

        probe = (
            "import json, os, sys, time\n"
            "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "import_ms = round((time.perf_counter() - t0) * 1000.0, 2)\n"
            "t1 = time.perf_counter()\n"
            "style = main.STYLE\n"
            "style_ms = round((time.perf_counter() - t1) * 1000.0, 2)\n"
            "forbidden = [m for m in ('chat_panel', 'chat_panel_style', 'chat_stickers', 'chat_history', 'memory_journal', 'urllib.request') if m in sys.modules]\n"
            "print(json.dumps({'import_ms': import_ms, 'style_ms': style_ms, 'has_lxgw': 'LXGW Neo XiHei' in style, 'forbidden': forbidden}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["forbidden"], [], f"访问 main.STYLE 不得拉起非首帧重模块: {payload['forbidden']}")
        self.assertTrue(payload["has_lxgw"])

    def test_qss_no_pt_no_fractional_px_and_reexports_match(self):
        pt_re = re.compile(r"font-size\s*:\s*\d+(?:\.\d+)?pt\b", re.IGNORECASE)
        frac_re = re.compile(r"font-size\s*:\s*\d+\.\d+px\b", re.IGNORECASE)
        for rel in ("miku_ui/app_qss.py", "chat_panel_style.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(pt_re.search(src), f"{rel} 严禁出现 pt 字号")
            self.assertIsNone(frac_re.search(src), f"{rel} 严禁出现小数 px 字号")
        if HAS_QT:
            self.assertIs(chat_panel_style.STYLE, app_qss.STYLE)
            self.assertIs(chat_panel.STYLE, app_qss.STYLE)
            self.assertIn("LXGW Neo XiHei", app_qss.STYLE)

    def test_line_budgets_and_bootstrap_top_level_purity(self):
        main_lines = len((ROOT / "main.py").read_text(encoding="utf-8").splitlines())
        panel_lines = len((ROOT / "chat_panel.py").read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(main_lines, 1490, f"main.py 行数超标: {main_lines} > 1490")
        self.assertLess(panel_lines, 1300, f"chat_panel.py 行数超标: {panel_lines} >= 1300")

        tree = ast.parse((ROOT / "app_bootstrap.py").read_text(encoding="utf-8"))
        top_mods: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        self.assertEqual(top_mods, {"importlib", "pathlib", "sys"})

    def test_real_env_smoke_first_frame_metric_parser_priority(self):
        with tempfile.TemporaryDirectory(prefix="miku_v41_ff_parse_") as td:
            summary = Path(td) / "smoke_summary.json"
            summary.write_text(json.dumps({"ok": True, "first_frame_ms": 512.34}), encoding="utf-8")

            # 1) parsed_json 优先
            self.assertEqual(
                real_env_smoke._parse_first_frame_metric(
                    "[METRIC] first_frame_ms=999.00\n",
                    parsed_json={"first_frame_ms": 421.5},
                    summary_path=summary,
                ),
                421.5,
            )
            # 2) 其次 [METRIC] 行
            self.assertEqual(
                real_env_smoke._parse_first_frame_metric(
                    "boot log\n[METRIC] first_frame_ms=638.25\n",
                    parsed_json={"ok": True},
                    summary_path=summary,
                ),
                638.25,
            )
            # 3) 最后回退 smoke_summary.json
            self.assertEqual(
                real_env_smoke._parse_first_frame_metric("", parsed_json=None, summary_path=summary),
                512.34,
            )


@unittest.skipUnless(HAS_QT, "Requires PySide6")
class LazyPanelHiddenWinIdAndDeferredThemeTests(unittest.TestCase):
    """验证隐藏窗不强刷 HWND、真·懒面板全链路静默零物化与末态回放、及延迟字体/QSS 时序。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _make_controller(self, temp_dir: Path, *, smoke_test: bool = False, show_panel: bool = False):
        args = SimpleNamespace(
            data_dir=temp_dir,
            offline=True,
            smoke_test=smoke_test,
            show_panel=show_panel,
            bench_first_frame=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        c.tick_timer.stop()
        c.pet.timer.stop()

        def _cleanup():
            c.shutdown()
            self.app.removeNativeEventFilter(c.hotkey)
            for w in (c.pet.bubble, c.pet, lazy_panel.peek_panel(c), c.menu, c.action_picker, c.motion_preview):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(_cleanup)
        return c

    def test_collect_own_window_handles_skips_uncreated_hidden_widgets(self):
        hidden_uncreated = QWidget()
        self.addCleanup(hidden_uncreated.deleteLater)
        self.assertFalse(hidden_uncreated.isVisible())
        self.assertFalse(hidden_uncreated.testAttribute(Qt.WA_WState_Created))

        visible_win = QWidget()
        visible_win.resize(40, 40)
        visible_win.show()
        self.addCleanup(visible_win.close)
        self.addCleanup(visible_win.deleteLater)
        self.app.processEvents()
        self.assertTrue(visible_win.isVisible())

        hidden_created = QWidget()
        created_hwnd = int(hidden_created.winId())
        self.addCleanup(hidden_created.deleteLater)
        self.assertFalse(hidden_created.isVisible())
        self.assertTrue(hidden_created.testAttribute(Qt.WA_WState_Created))

        fake_controller = SimpleNamespace(
            _panel=None,
            pet=SimpleNamespace(winId=visible_win.winId, isVisible=visible_win.isVisible, testAttribute=visible_win.testAttribute, bubble=hidden_uncreated),
            menu=hidden_created,
            mini_player=hidden_uncreated,
            focus_mini_bar=None,
            scene_manager=None,
            term_inscription=hidden_uncreated,
            festival_scene=hidden_uncreated,
            festival_play=SimpleNamespace(halloween=SimpleNamespace(windows=lambda: ())),
            agenda_windows=SimpleNamespace(windows=lambda: ()),
            motion_preview=None,
            action_picker=None,
            focus_dialog=None,
            daily_lot_dialog=None,
        )
        fake_shell = SimpleNamespace(
            controller=fake_controller,
            weekly_letter_dialog=None,
            codex_dialog=None,
            work_mode_toast=None,
        )

        handles = shell_tray.collect_own_window_handles(fake_shell)
        # 隐藏且未创建原生句柄的控件绝不能被强刷出 HWND
        self.assertFalse(
            hidden_uncreated.testAttribute(Qt.WA_WState_Created),
            "collect_own_window_handles 不得对隐藏未创建句柄窗口调用 winId()",
        )
        self.assertIn(int(visible_win.winId()), handles)
        self.assertIn(created_hwnd, handles)
        self.assertEqual(len(handles), 2)

    def test_lazy_panel_stays_unmaterialized_during_silent_ops_and_replays_state_on_first_access(self):
        with tempfile.TemporaryDirectory(prefix="miku_v41_lazy_") as td, \
                patch.object(main.native, "IS_WINDOWS", False):
            c = self._make_controller(Path(td), smoke_test=False, show_panel=False)

            # 1) 17 个运行期状态字段已在 Controller.__init__ 显式初始化
            for field_name in CONTROLLER_RUNTIME_STATE_FIELDS:
                self.assertTrue(hasattr(c, field_name), f"缺少显式初始化字段: {field_name}")

            # 2) 冷启动后 Panel 未物化，且所有后台/静默操作均不触发物化
            self.assertIsNone(c._panel)
            self.assertIsNone(lazy_panel.peek_panel(c))

            c.set_skin("kimono", save=False, announce=False)
            c.apply_hotkeys()
            c.update_visibility()
            c.update_mode_controls()
            c.own_window_handles()
            c.reply({"id": 1, "kind": "status", "ok": True, "text": "未配置对话 API · 离线陪伴中"})
            c._on_bridge_busy_changed(False)
            c.pet.animate()
            c.tick()
            c.greeting()
            c.set_mode("sleep")
            c.toggle_work_mode()
            c.toggle_work_mode()
            self.assertIsNone(c._panel, "静默后台操作期间不应意外物化 Panel")
            self.assertFalse(lazy_panel.is_panel_visible(c))

            # 3) 外部/测试首次直接访问 c.panel -> 透明物化真实 Panel 并无损回放全部末态
            p = c.panel
            self.assertIsInstance(p, chat_panel.Panel)
            self.assertIs(c._panel, p)
            self.assertIn("聊天：", p.hotkey_info.text())
            self.assertFalse(p.tabs.isTabEnabled(0))  # 睡眠模式下聊天 Tab 禁用态已准确回放
            self.assertFalse(p.input.isEnabled())
            self.assertIn("工作穿透", p.status.text())
            self.assertEqual(p.contextMenuPolicy(), Qt.CustomContextMenu)
            self.assertFalse(p.goto_ai_settings_button.isHidden())

            # 4) setter 兼容测试注入
            sentinel_panel = Mock()
            c.panel = sentinel_panel
            self.assertIs(c.panel, sentinel_panel)
            c.panel = p

    def test_shutdown_without_materializing_panel_returns_none_safely(self):
        with tempfile.TemporaryDirectory(prefix="miku_v41_shut_") as td, \
                patch.object(main.native, "IS_WINDOWS", False):
            c = self._make_controller(Path(td), smoke_test=True, show_panel=False)
            self.assertIsNone(c._panel)
            c.shutdown()
            self.assertIsNone(c._panel)
            self.assertIsNone(c.panel)

    def test_deferred_ui_theme_triggers_on_80ms_and_syncs_immediately_on_early_panel_open(self):
        class _FakeTimer:
            scheduled: list[tuple[int, object]] = []

            @classmethod
            def singleShot(cls, delay, fn):
                cls.scheduled.append((int(delay), fn))

        # 场景 A：默认静默启动 -> 首帧前不安装字体/QSS；80ms 内提前打开面板则同步安装且后续定时回调幂等
        _FakeTimer.scheduled.clear()
        calls: list[str] = []

        class _FakeApp:
            def __init__(self, _argv):
                self.aboutToQuit = SimpleNamespace(connect=lambda _fn: None)

            def setApplicationName(self, _n): pass
            def setQuitOnLastWindowClosed(self, _v): pass
            def setStyle(self, _s): pass
            def setStyleSheet(self, _s): calls.append("setStyleSheet")
            def exec(self): return 0

        created_controllers = []

        class _FakeController:
            def __init__(self, app, args):
                self.app = app
                self.args = args
                self.closing = False
                self.pet = None
                self._panel = None
                created_controllers.append(self)

            def quit(self): pass

        def _fake_probe(controller, _t0, on_ready, _qtimer):
            controller._trigger_ff = lambda: on_ready(123.4)
            return SimpleNamespace(ensure_painted_and_finish=lambda: on_ready(123.4))

        def _fake_sym(name: str):
            mapping = {
                "_resolve_data_dir": lambda p: (p, False),
                "STYLE": "QWidget { font-size: 13px; }",
                "install_app_ui_font": lambda _a: calls.append("install_app_ui_font"),
                "acquire_single_instance": lambda *_a, **_kw: (None, False),
                "bind_single_instance_handler": lambda *_a, **_kw: None,
                "attach_first_frame_probe": _fake_probe,
                "peek_panel": lambda c: c._panel,
            }
            return mapping[name]

        from miku_core import runtime_log as _rt_log
        self.addCleanup(_rt_log.shutdown_runtime_logging)

        with tempfile.TemporaryDirectory(prefix="miku_v41_defer_") as td:
            rc = app_bootstrap.run_app(
                ROOT,
                _FakeController,
                _fake_sym,
                qapp_cls=_FakeApp,
                qfont_cls=object,
                qtimer_cls=_FakeTimer,
                argv=["--offline", "--data-dir", td],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, [], "静默启动首帧前不得同步安装 QSS 与字体")
            ctrl = created_controllers[-1]
            # 模拟首帧绘制完成 -> 调度 80ms 延迟回调
            ctrl._trigger_ff()
            delays = [d for d, _ in _FakeTimer.scheduled]
            self.assertIn(80, delays, "首帧完成后应调度 80ms 延迟主题/字体激活")
            # 模拟用户在 80ms 内提前打开面板：_ensure_panel 同步补齐字体与 QSS
            lazy_panel.ensure_app_ui_theme_for_controller(ctrl)
            self.assertEqual(calls, ["setStyleSheet", "install_app_ui_font"])
            # 后续 80ms 与保底定时器触发时必须幂等，不重复安装
            for _d, fn in _FakeTimer.scheduled:
                fn()
            self.assertEqual(calls, ["setStyleSheet", "install_app_ui_font"])

        # 场景 B：--show-panel 或 --smoke-test 必须在 Controller 实例化之前同步安装字体与 QSS
        for flag in ("--show-panel", "--smoke-test"):
            calls.clear()
            _FakeTimer.scheduled.clear()
            order: list[str] = []

            class _OrderController(_FakeController):
                def __init__(self, app, args):
                    order.append("Controller.__init__")
                    super().__init__(app, args)

            def _order_sym(name: str):
                if name == "install_app_ui_font":
                    return lambda _a: order.append("install_app_ui_font")
                return _fake_sym(name)

            with tempfile.TemporaryDirectory(prefix="miku_v41_sync_") as td:
                app_bootstrap.run_app(
                    ROOT,
                    _OrderController,
                    _order_sym,
                    qapp_cls=_FakeApp,
                    qfont_cls=object,
                    qtimer_cls=_FakeTimer,
                    argv=["--offline", flag, "--data-dir", td],
                )
            self.assertEqual(order, ["install_app_ui_font", "Controller.__init__"], f"{flag} 必须同步先装字体")

    def test_cli_bench_first_frame_subprocess_outputs_metric_and_exits_cleanly(self):
        with tempfile.TemporaryDirectory(prefix="miku_v41_bench_sub_") as td:
            env = os.environ.copy()
            env["QT_QPA_PLATFORM"] = "offscreen"
            res = subprocess.run(
                [sys.executable, "-B", str(ROOT / "main.py"), "--bench-first-frame", "--offline", "--data-dir", td],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
            self.assertIn("[METRIC] first_frame_ms=", res.stdout)
            parsed = real_env_smoke._parse_smoke_json_stdout(res.stdout)
            self.assertIsNotNone(parsed, msg=f"缺少 JSON 基准输出: {res.stdout}")
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["bench"], "first_frame")
            self.assertGreater(float(parsed["first_frame_ms"]), 0.0)
            self.assertFalse(parsed["panel_materialized"])
            self.assertTrue(parsed["ui_theme_deferred"])
            self.assertTrue(parsed["first_frame_rendered"])


if __name__ == "__main__":
    unittest.main()

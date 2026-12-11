"""Wave 4B 架构解耦、4 档动态自适应帧率、全屏白噪音解耦、流式预览与全量缓存回收测试。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtWidgets import QApplication
    import autonomy_scheduler
    from autonomy_scheduler import AdaptiveFrameScheduler
    import desktop_shell
    import main
    from motion import Pose
    import painted_day_hug
    import painted_idle
    import painted_idle_festival
    import pet_edge_state
    import pet_input_handler
    import pet_skin_pipeline
    from pet_skin_pipeline import release_skin_resources
    import scene_mode_manager
    import shelter_arm


_SIX_MODULES = (
    "desktop_shell",
    "pet_edge_state",
    "pet_input_handler",
    "pet_skin_pipeline",
    "scene_mode_manager",
    "autonomy_scheduler",
)

_LAZY_UI_MODULES = frozenset((
    "agenda_editor",
    "motion_preview",
    "seasonal_preview",
    "daily_lot_ui",
    "memory_journal",
    "onboarding_dialog",
))


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class Wave4ArchitectureAndFpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="miku-wave4b-", dir=Path(__file__).parent))
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self._controllers = []

    def tearDown(self):
        for c in reversed(self._controllers):
            c.shutdown()
            for w in (
                c.pet.bubble, c.pet, c.panel, c.menu,
                c.action_picker, c.motion_preview, getattr(c, "onboarding_dialog", None),
            ):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
        self._controllers.clear()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def _make_controller(self, *, data_dir=None, offline=True, smoke_test=True, local_now=None):
        args = SimpleNamespace(
            data_dir=Path(data_dir or self.temp),
            offline=offline,
            smoke_test=smoke_test,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=local_now or (lambda: datetime(2026, 11, 20, 14, 0)))
        c.tick_timer.stop()
        c.pet.timer.stop()
        self._controllers.append(c)
        return c

    # ---- 1. 架构解耦、无循环导入、体积瘦身与低频 UI 惰性导入 ----

    def test_six_modules_zero_circular_imports_slim_main_and_public_exports(self):
        root = main.ROOT
        main_src = (root / "main.py").read_text(encoding="utf-8")
        main_lines = main_src.splitlines()
        self.assertLess(len(main_lines), 1650, f"main.py 应大幅瘦身（原 3085 行），当前 {len(main_lines)} 行")

        # 6 个拆分子模块均可独立导入，且 AST 中绝不反向导入 main（零循环导入）
        for mod_name in _SIX_MODULES:
            mod = importlib.import_module(mod_name)
            self.assertIsNotNone(mod)
            tree = ast.parse((root / f"{mod_name}.py").read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            self.assertNotIn("main", imported, f"{mod_name}.py 不得导入 main 引发循环依赖")

        # main.py 顶层不得静态导入低频重型 UI 模块或 FocusDialog
        main_tree = ast.parse(main_src)
        top_imports = set()
        top_from_names = set()
        for node in main_tree.body:
            if isinstance(node, ast.Import):
                top_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_imports.add(node.module.split(".")[0])
                top_from_names.update(alias.name for alias in node.names)
        self.assertTrue(
            _LAZY_UI_MODULES.isdisjoint(top_imports),
            f"main.py 顶层不应导入低频 UI 模块：{_LAZY_UI_MODULES & top_imports}",
        )
        self.assertNotIn("FocusDialog", top_from_names)

        # 校验全部既有公开导出符号 100% 完整
        for sym in (
            "Pet", "Controller", "Store", "STYLE", "ROOT", "ASSETS",
            "DEFAULT_BOT", "DEFAULT_SIZE", "local_now", "wall_now",
            "_FALLBACK_SCREEN_RECT", "_resolve_data_dir", "_write_startup_error_log",
            "_instance_socket_name", "DEFAULTS", "MODES", "SKINS", "AMBIENT_MODES",
            "AdaptiveFrameScheduler", "release_skin_resources", "costume_rig",
            "paint_weather_frame", "WAKE_SECONDS", "BEDTIME_SECONDS",
        ):
            self.assertTrue(hasattr(main, sym), f"main 缺失兼容导出符号: {sym}")

        # 校验 Facade 组合实例挂载清晰
        c = self._make_controller()
        self.assertIsInstance(c.shell, desktop_shell.DesktopShell)
        self.assertIsInstance(c.scene_manager, scene_mode_manager.SceneModeManager)
        self.assertIsInstance(c.autonomy, autonomy_scheduler.AutonomyScheduler)
        self.assertIsInstance(c.pet.frame_scheduler, AdaptiveFrameScheduler)
        self.assertIsInstance(c.pet.edge_state, pet_edge_state.PetEdgeManager)
        self.assertIsInstance(c.pet.input_handler, pet_input_handler.PetInputHandler)
        self.assertIsInstance(c.pet.skin_pipeline, pet_skin_pipeline.PetSkinPipeline)

    # ---- 2. 4 档动态自适应帧率调度（隐藏 0 / 交互 16ms / 常规 33ms / 纯静息 72ms） ----

    def test_adaptive_frame_scheduler_four_tiers_and_no_redundant_set_interval(self):
        c = self._make_controller()
        pet = c.pet
        sched = pet.frame_scheduler
        c.store.settings.update(roam=False, gaze_follow=False, idle_gestures=False)
        pet.until = pet.next_move = pet.next_pose = float("inf")
        pet.atmosphere = ""
        pet.bubble.hide()
        c.panel.hide()
        pet.show()
        pet.timer.start(16)
        base = Pose()
        pet.pose = base
        far_cursor = QPoint(-5000, -5000)

        with patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(pet.motion, "update", return_value=base), \
                patch.object(main.QCursor, "pos", return_value=far_cursor), \
                patch.object(autonomy_scheduler.QCursor, "pos", return_value=far_cursor), \
                patch.object(main.time, "monotonic") as clock:
            # 档位 2（60fps / 16ms）：交互/拖拽/气泡活跃期间保持 16ms
            clock.return_value = 2000.0
            pet.last_frame = 2000.0
            pet.dragging = True
            pet.animate()
            self.assertEqual(pet.timer.interval(), 16)
            self.assertEqual(sched.current_tier, 2)

            # 档位 3（~30fps / 33ms）：停止交互刚进入常规轻呼吸（< 6 秒冷却期）
            pet.dragging = False
            clock.return_value = 2001.0
            pet.animate()
            self.assertEqual(pet.timer.interval(), 33)
            self.assertEqual(sched.current_tier, 3)

            # 档位 4（~14fps / 72ms）：纯静息连续 > 6 秒、无气泡、无天气、光标远离 → 降频省电
            clock.return_value = 2007.5
            pet.animate()
            self.assertGreaterEqual(pet.timer.interval(), 66)
            self.assertLessEqual(pet.timer.interval(), 80)
            self.assertEqual(pet.timer.interval(), AdaptiveFrameScheduler.TIER_IDLE)
            self.assertEqual(sched.current_tier, 4)

            # 相同档位连续帧不得无意义重复调用 timer.setInterval
            with patch.object(pet.timer, "setInterval", wraps=pet.timer.setInterval) as spy_set:
                clock.return_value = 2007.6
                pet.animate()
                spy_set.assert_not_called()

            # 对话气泡活跃或光标靠近瞬间重新抬升帧率
            pet.talk_until = 2012.0
            clock.return_value = 2008.0
            pet.animate()
            self.assertEqual(pet.timer.interval(), 16)
            self.assertEqual(sched.current_tier, 2)
            pet.talk_until = 0.0

            # 档位 1（0fps / 暂停）：隐藏或全屏避让停止 timer，恢复显示后立即重启
            c.set_hidden(True)
            self.assertFalse(pet.timer.isActive())
            self.assertEqual(sched.current_interval, 0)
            self.assertEqual(sched.current_tier, 1)

            c.set_hidden(False)
            self.assertTrue(pet.timer.isActive())
            self.assertEqual(pet.timer.interval(), 16)
            self.assertEqual(sched.current_tier, 2)

            # 全屏避让隐藏进入档位 1，退出全屏立即唤醒
            with patch.object(main.native, "fullscreen_foreground", return_value=True), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.update_visibility()
                self.assertFalse(pet.timer.isActive())
                self.assertEqual(sched.current_tier, 1)
            with patch.object(main.native, "fullscreen_foreground", return_value=False), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.update_visibility()
                self.assertTrue(pet.timer.isActive())
                self.assertEqual(pet.timer.interval(), 16)

    def test_adaptive_scheduler_activity_modes_focus_sleep_and_sing(self):
        c = self._make_controller()
        pet = c.pet
        pet.show()
        pet.timer.start(16)
        far_cursor = QPoint(-5000, -5000)

        with patch.object(autonomy_scheduler.QCursor, "pos", return_value=far_cursor), \
                patch.object(pet, "activity_frame", return_value=main.QImage()), \
                patch.object(main.time, "monotonic") as clock:
            # 专注模式刚进入走 33ms 轻呼吸，连续纯静息 >6s 降至 72ms
            clock.return_value = 3000.0
            c.pomodoro.start()
            self.assertEqual(c.active_mode, "focus")
            pet.last_frame = 3000.0
            clock.return_value = 3001.0
            pet.animate()
            self.assertEqual(pet.timer.interval(), 33)

            clock.return_value = 3008.0
            pet.animate()
            self.assertEqual(pet.timer.interval(), AdaptiveFrameScheduler.TIER_IDLE)

            # 唱歌模式保持 16ms 高刷律动
            c.pomodoro.stop()
            c.select_companion_mode("sing")
            clock.return_value = 3010.0
            pet.animate()
            self.assertEqual(pet.timer.interval(), 16)

    # ---- 3. 白噪音全屏解耦 ----

    def test_ambient_keep_in_fullscreen_true_and_false(self):
        c = self._make_controller()
        c.pet.show()
        c.pomodoro.start()
        c.store.settings["focus_ambient"] = "rain"
        c.store.settings["focus_ambient_volume"] = 45

        with patch.object(c.ambient_sound, "sync") as mock_sync:
            # 1) ambient_keep_in_fullscreen=True：全屏避让隐藏桌宠时，白噪音仍持续播放
            c.store.settings["ambient_keep_in_fullscreen"] = True
            with patch.object(main.native, "fullscreen_foreground", return_value=True), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.update_visibility()
                self.assertFalse(c.pet.isVisible())
                self.assertTrue(c.speech_suppressed)
                self.assertTrue(c.fullscreen_suppressed)
                self.assertFalse(c.locked_suppressed)
                self.assertGreaterEqual(mock_sync.call_count, 1)
                self.assertIs(mock_sync.call_args.args[0], True)
                self.assertEqual(mock_sync.call_args.args[1], "rain")

            # 2) ambient_keep_in_fullscreen=False：全屏避让时自动静音
            mock_sync.reset_mock()
            c.store.settings["ambient_keep_in_fullscreen"] = False
            with patch.object(main.native, "fullscreen_foreground", return_value=True), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.update_visibility()
                self.assertFalse(c.pet.isVisible())
                self.assertIs(mock_sync.call_args.args[0], False)

            # 3) 系统锁屏即使 keep=True 也应静音
            mock_sync.reset_mock()
            c.store.settings["ambient_keep_in_fullscreen"] = True
            with patch.object(main.native, "fullscreen_foreground", return_value=False), \
                    patch.object(main.native, "desktop_locked", return_value=True):
                c.update_visibility()
                self.assertTrue(c.locked_suppressed)
                self.assertIs(mock_sync.call_args.args[0], False)

            # 4) 手动隐藏或切 off 正常关闭
            mock_sync.reset_mock()
            with patch.object(main.native, "fullscreen_foreground", return_value=False), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.update_visibility()
                self.assertIs(mock_sync.call_args.args[0], True)
                c.set_hidden(True)
                self.assertIs(mock_sync.call_args.args[0], False)

    # ---- 4. bridge.stream_delta 串联与收口清理 ----

    def test_bridge_stream_delta_forwards_to_panel_and_clears_on_reply_or_cancel(self):
        c = self._make_controller()
        updater = Mock()
        clearer = Mock()
        c.panel.update_stream_preview = updater
        c.panel.clear_stream_preview = clearer

        # 正常流式分片转发
        c.bridge.stream_delta.emit({
            "type": "stream_delta",
            "id": 10,
            "kind": "chat",
            "delta": "早安",
            "text": "早安，Master",
        })
        updater.assert_called_once_with("早安，Master")

        # 过期请求分片被丢弃
        updater.reset_mock()
        c.discarded_request = 10
        c.bridge.stream_delta.emit({
            "type": "stream_delta",
            "id": 10,
            "kind": "chat",
            "delta": "过期",
            "text": "过期分片",
        })
        updater.assert_not_called()

        # 收到最终回复时调用 clear_stream_preview（delivery.redraw 亦可能幂等再次清空）
        c.reply({"id": 11, "kind": "chat", "ok": True, "text": "早安，Master♪"})
        self.assertGreaterEqual(clearer.call_count, 1)

        # 收到错误回复时也调用 clear_stream_preview
        clearer.reset_mock()
        c.reply({"id": 12, "kind": "chat", "ok": False, "error": "timeout"})
        self.assertGreaterEqual(clearer.call_count, 1)

        # 切模式取消进行中请求时同样清理流式预览（Bridge.busy 为 pending 非空只读属性）
        clearer.reset_mock()
        with patch.object(c.bridge, "cancel"):
            c.bridge.pending = {"id": 13, "kind": "chat"}
            c.bridge.sequence = 13
            self.assertTrue(c.bridge.busy)
            c.select_companion_mode("sleep")
            self.assertGreaterEqual(clearer.call_count, 1)
            c.bridge.pending = None

    # ---- 5. 全量渲染缓存统一回收 ----

    def test_release_skin_resources_clears_all_renderer_caches(self):
        c = self._make_controller()
        pet = c.pet
        fake_pajama = Mock()
        pet.pajama_renderer = fake_pajama

        with patch.object(shelter_arm, "clear_cache", wraps=shelter_arm.clear_cache) as shelter_clear, \
                patch.object(painted_day_hug, "clear_cache", wraps=painted_day_hug.clear_cache) as hug_clear, \
                patch.object(painted_idle, "close_archives", wraps=painted_idle.close_archives) as idle_close, \
                patch.object(painted_idle_festival, "clear_cache", wraps=painted_idle_festival.clear_cache) as fest_clear, \
                patch.object(pet.renderer, "clear_buffers", wraps=pet.renderer.clear_buffers) as rig_clear:
            summary = release_skin_resources(pet, release_all=True)

        fake_pajama.close_clips.assert_called_once()
        shelter_clear.assert_called_once()
        hug_clear.assert_called_once()
        idle_close.assert_called_once()
        fest_clear.assert_called_once()
        rig_clear.assert_called_once()
        self.assertTrue(summary["pajama_clips"])
        self.assertTrue(summary["shelter_arm"])
        self.assertTrue(summary["painted_day_hug"])
        self.assertTrue(summary["painted_idle_festival"])
        self.assertGreaterEqual(summary["rig_buffers"], 1)

    # ---- 6. 损坏配置恢复提示与首次轻向导惰性挂载 ----

    def test_corrupt_settings_shows_recovery_notice_in_panel_status(self):
        corrupt_dir = Path(self.temp) / "corrupt_profile"
        corrupt_dir.mkdir(parents=True, exist_ok=True)
        (corrupt_dir / "settings.json").write_text("{broken json!!!", encoding="utf-8")

        c = self._make_controller(data_dir=corrupt_dir)
        self.assertIsNotNone(c.store.recovered_corrupt_path)
        self.assertIn("损坏", c.panel.status.text())
        self.assertIn("默认", c.panel.status.text())

    def test_onboarding_lazy_schedule_respects_flags_and_missing_module(self):
        # smoke_test=True / offline=True 时绝不安排首启向导
        c_offline = self._make_controller(offline=True, smoke_test=False)
        self.assertFalse(c_offline.shell.should_schedule_onboarding())

        # 满足条件（全新目录 + 非离线 + 非烟雾 + 未完成向导）时应通过 singleShot(800, ...) 延迟挂载
        fresh_dir = Path(self.temp) / "fresh_onboarding"
        fresh_dir.mkdir(parents=True, exist_ok=True)
        scheduled = []
        with patch.object(main.QTimer, "singleShot", side_effect=lambda delay, cb: scheduled.append((delay, cb))), \
                patch.object(desktop_shell.QTimer, "singleShot", side_effect=lambda delay, cb: scheduled.append((delay, cb))):
            c_fresh = self._make_controller(data_dir=fresh_dir, offline=False, smoke_test=False)
        self.assertTrue(c_fresh.shell.should_schedule_onboarding())
        self.assertTrue(any(delay == 800 for delay, _ in scheduled), f"应安排 800ms 延迟轻向导，实际: {scheduled}")

        # 当 onboarding_dialog 模块缺失时静默跳过，绝不抛出异常
        with patch.dict(sys.modules, {"onboarding_dialog": None}):
            self.assertIsNone(c_fresh.maybe_open_onboarding())


if __name__ == "__main__":
    unittest.main()

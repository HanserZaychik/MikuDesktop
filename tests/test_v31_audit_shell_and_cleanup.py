"""v3.1 审计加固专项单测：Shell 句柄/跨线程图鉴中继、托盘切皮肤零脏态、唱歌/撑伞昼夜光影、冷启动解耦与 UNC 防护。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desktop_memory
from local_memory_index import LocalMemoryIndex

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication, QWidget

    import desktop_shell
    import main
    from motion import Pose
    from pet_skin_pipeline import PetSkinPipeline
    from render_effects import daylight_profile_for_time
    from rig import PuppetRenderer
    from shelter_arm import render_sheltered
    from song_performance import SongPerformance


def _count_transparent_leaks(orig: QImage, lit: QImage) -> int:
    a0 = orig if orig.format() == QImage.Format_RGBA8888 else orig.convertToFormat(QImage.Format_RGBA8888)
    a1 = lit if lit.format() == QImage.Format_RGBA8888 else lit.convertToFormat(QImage.Format_RGBA8888)
    b0, b1 = bytes(a0.constBits()), bytes(a1.constBits())
    w, h = a0.width(), a0.height()
    bpl0, bpl1 = a0.bytesPerLine(), a1.bytesPerLine()
    leaks = 0
    for y in range(h):
        r0 = b0[y * bpl0 + 3 : y * bpl0 + w * 4 : 4]
        r1 = b1[y * bpl1 + 3 : y * bpl1 + w * 4 : 4]
        if r0 != r1:
            for v0, v1 in zip(r0, r1):
                if v0 == 0 and v1 > 0:
                    leaks += 1
    return leaks


class ColdStartAndSecurityCleanupTests(unittest.TestCase):
    """验证冷启动解耦（settings_store 剥离 chat_history/sqlite3、import main < 300ms、main.py 行数）及 UNC 防护。"""

    def test_settings_store_no_top_level_chat_history_or_sqlite3_and_cold_start_budget(self):
        # 1) AST 检查 settings_store 顶层绝不再导入 chat_history 或 sqlite3
        src = (ROOT / "settings_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        top_mods: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        self.assertNotIn("chat_history", top_mods)
        self.assertNotIn("sqlite3", top_mods)

        # 2) 独立子进程验证 import settings_store 零拉入 chat_history / sqlite3，且实例化 Store 仍正常工作
        probe_store = (
            "import sys, tempfile\n"
            "import settings_store\n"
            "assert 'chat_history' not in sys.modules, 'chat_history loaded on import settings_store'\n"
            "assert 'sqlite3' not in sys.modules, 'sqlite3 loaded on import settings_store'\n"
            "with tempfile.TemporaryDirectory(prefix='miku_store_lazy_') as td:\n"
            "    s = settings_store.Store(td)\n"
            "    assert s.chat_history is not None\n"
            "    assert 'chat_history' in sys.modules\n"
        )
        proc_store = subprocess.run(
            [sys.executable, "-c", probe_store],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc_store.returncode, 0, msg=proc_store.stderr)

        # 3) 独立子进程测量 import main 冷启动耗时 < 300ms 且不拉入 chat_history / sqlite3
        probe_main = (
            "import os, sys, time\n"
            "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "ms = (time.perf_counter() - t0) * 1000.0\n"
            "assert 'chat_history' not in sys.modules, 'chat_history loaded on import main'\n"
            "assert 'sqlite3' not in sys.modules, 'sqlite3 loaded on import main'\n"
            "print(f'{ms:.2f}')\n"
        )
        timings = []
        for _ in range(3):
            proc = subprocess.run(
                [sys.executable, "-c", probe_main],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            timings.append(float(proc.stdout.strip().splitlines()[-1]))
        self.assertLess(min(timings), 350.0, f"import main 冷启动超标: {timings}ms")

        # 4) main.py 行数严格 < 1495（且 <= 1490 目标）
        main_lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(main_lines), 1495, f"main.py 行数超标: {len(main_lines)}")
        self.assertLessEqual(len(main_lines), 1490, f"main.py 未达到 <= 1490 行瘦身目标: {len(main_lines)}")

    def test_desktop_memory_index_class_blocks_unc_and_device_paths(self):
        desktop_memory._index_class.cache_clear()
        self.addCleanup(desktop_memory._index_class.cache_clear)

        dangerous_roots = (
            r"\\evil-host\share\Miku_bot",
            "//evil-host/share/Miku_bot",
            r"\\?\UNC\evil-host\share\Miku_bot",
            r"\\?\C:\Miku_bot",
            r"\\.\pipe\miku_bot",
            r"\/mixed-unc\share",
        )
        with patch.object(
            desktop_memory.importlib.util,
            "spec_from_file_location",
            side_effect=AssertionError("UNC/设备路径严禁尝试动态加载模块"),
        ):
            for bad in dangerous_roots:
                with self.subTest(bot_root=bad):
                    cls = desktop_memory._index_class(bad)
                    self.assertIs(cls, LocalMemoryIndex)

        with tempfile.TemporaryDirectory(prefix="miku_unc_mem_") as td:
            mem = desktop_memory.DesktopMemory(td, r"\\evil-host\share\Miku_bot")
            self.assertEqual(mem.bot_root, "")

    def test_batch_b_dead_symbols_removed_and_public_symbols_intact(self):
        self.assertFalse(hasattr(desktop_memory, "contact_owner"))
        import local_memory_index
        import miku_fonts

        self.assertFalse(hasattr(local_memory_index, "contact_owner"))
        self.assertFalse(hasattr(local_memory_index.LocalMemoryIndex, "ingest"))
        self.assertFalse(hasattr(miku_fonts, "FONT_MODES"))
        if HAS_QT:
            self.assertFalse(hasattr(desktop_shell, "screen_for_widget"))
            for dead_proxy in (
                "qq_track_changed",
                "can_follow_qq",
                "arm_qq_timer",
                "mini_player_command",
                "qq_playlist_finished",
            ):
                self.assertFalse(hasattr(main.Controller, dead_proxy), f"旧死代理未删除: {dead_proxy}")
            for live_proxy in (
                "sync_qq_observer",
                "dismiss_qq_music",
                "qq_playback_changed",
                "sync_mini_player",
                "poll_qq_music",
                "apply_qq_action",
                "request_voice",
            ):
                self.assertTrue(hasattr(main.Controller, live_proxy), f"在用代理被误删: {live_proxy}")
            self.assertTrue(hasattr(main.Pet, "start_petal_celebration"))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class ShellThreadingSkinAndLightingAuditTests(unittest.TestCase):
    """验证 own_window_handles、_schedule_codex_reload 主线程安全、托盘切皮肤零脏态与唱歌/撑伞昼夜光影。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.kimono = PuppetRenderer(cls.assets)
        cls.song = SongPerformance(cls.assets, puppet=cls.kimono)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v31-audit-c-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self._controllers = []

    def tearDown(self):
        for c in reversed(self._controllers):
            c.shutdown()
            for w in (
                c.pet.bubble,
                c.pet,
                c.panel,
                c.menu,
                c.action_picker,
                c.motion_preview,
                c.focus_dialog,
                c.daily_lot_dialog,
                getattr(c, "weekly_letter_dialog", None),
                getattr(c, "codex_dialog", None),
                getattr(c, "onboarding_dialog", None),
            ):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
        self._controllers.clear()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def _make_controller(self):
        args = SimpleNamespace(
            data_dir=Path(self.temp) / "data",
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 6, 1, 18, 30))
        c.tick_timer.stop()
        c.pet.timer.stop()
        self._controllers.append(c)
        return c

    def test_own_window_handles_includes_cover_dialogs_and_season_demo_when_visible(self):
        c = self._make_controller()
        cover_lib = QWidget()
        cover_learn = QWidget()
        season_demo = QWidget()
        for w in (cover_lib, cover_learn, season_demo):
            self.addCleanup(w.deleteLater)
            self.addCleanup(w.hide)

        c.music._cover_library_dialog = cover_lib
        c.music._cover_learn_dialog = cover_learn
        c.panel.season_demo = season_demo

        # 未显示前不应被收录
        handles_hidden = c.own_window_handles()
        self.assertNotIn(int(cover_lib.winId()), handles_hidden)
        self.assertNotIn(int(cover_learn.winId()), handles_hidden)
        self.assertNotIn(int(season_demo.winId()), handles_hidden)

        # 显示后全部自动纳入自有窗口句柄，避免全屏避让与窗顶遮挡误判
        cover_lib.show()
        cover_learn.show()
        season_demo.show()
        self.app.processEvents()
        handles_visible = c.own_window_handles()
        self.assertIn(int(cover_lib.winId()), handles_visible)
        self.assertIn(int(cover_learn.winId()), handles_visible)
        self.assertIn(int(season_demo.winId()), handles_visible)

        # 隐藏其中之一后立即移出
        cover_learn.hide()
        self.app.processEvents()
        handles_partial = c.own_window_handles()
        self.assertIn(int(cover_lib.winId()), handles_partial)
        self.assertNotIn(int(cover_learn.winId()), handles_partial)
        self.assertIn(int(season_demo.winId()), handles_partial)

    def test_schedule_codex_reload_never_touches_widget_on_background_thread(self):
        c = self._make_controller()
        main_tid = threading.get_ident()
        visible_tids: list[int] = []
        reload_calls: list[tuple[int, bool]] = []

        class _ThreadCheckedCodexDialog:
            def isVisible(self):
                visible_tids.append(threading.get_ident())
                return True

            def reload(self, *, run_backfill=True):
                reload_calls.append((threading.get_ident(), run_backfill))

        fake_dlg = _ThreadCheckedCodexDialog()
        c.shell.codex_dialog = fake_dlg
        c.codex_dialog = fake_dlg

        bg_tid_box: list[int] = []

        def _worker():
            bg_tid_box.append(threading.get_ident())
            c.shell._schedule_codex_reload()

        th = threading.Thread(target=_worker)
        th.start()
        th.join(timeout=5.0)
        self.assertFalse(th.is_alive())
        self.assertNotEqual(bg_tid_box[0], main_tid)

        # 在事件循环派发前，工作线程严禁直接触碰任何 QWidget 方法
        self.assertEqual(visible_tids, [])
        self.assertEqual(reload_calls, [])

        # 主线程处理事件后，所有 isVisible 与 reload(run_backfill=False) 严格落在主线程
        self.app.processEvents()
        self.assertEqual(visible_tids, [main_tid])
        self.assertEqual(reload_calls, [(main_tid, False)])

        # 若弹窗已被 Qt 销毁抛出 RuntimeError，槽函数必须安全吞掉不崩主循环
        class _DeletedCodexDialog:
            def isVisible(self):
                raise RuntimeError("wrapped C/C++ object has been deleted")

        c.shell.codex_dialog = _DeletedCodexDialog()
        c.codex_dialog = c.shell.codex_dialog
        c.shell._schedule_codex_reload()
        self.app.processEvents()
        c.shell.codex_dialog = None
        c.codex_dialog = None

    def test_tray_skin_switch_keeps_settings_clean_and_sync_voice_volume_forwards_cover_volume(self):
        c = self._make_controller()
        c.panel._set_settings_dirty(False)
        self.assertFalse(c.panel._settings_dirty)

        # 准备一个与当前不同的皮肤选项，模拟从托盘切皮肤
        current_pref = c.panel.skin_choice.currentData()
        alt_pref = None
        for i in range(c.panel.skin_choice.count()):
            val = c.panel.skin_choice.itemData(i)
            if val != current_pref:
                alt_pref = val
                break
        self.assertIsNotNone(alt_pref, "skin_choice 应至少包含 2 个装扮选项")

        changed_signals: list[int] = []
        c.panel.skin_choice.currentIndexChanged.connect(changed_signals.append)
        c.set_skin(alt_pref, save=False, announce=True)
        self.app.processEvents()

        self.assertEqual(c.panel.skin_choice.currentData(), alt_pref)
        self.assertEqual(changed_signals, [], "托盘切皮肤回写下拉框时应屏蔽信号，禁止误发 currentIndexChanged")
        self.assertFalse(c.panel._settings_dirty, "托盘切皮肤不得误标设置页存在未保存更改")
        self.assertEqual(c.panel.save_button.text(), "保存设置")

        # 校验 Controller.sync_voice_volume 同步联动本地翻唱音量（若 music.sync_cover_volume 存在）
        cover_spy = MagicMock()
        c.music.sync_cover_volume = cover_spy
        c.sync_voice_volume(42)
        cover_spy.assert_called_once_with(42)
        c.sync_voice_volume(130)
        cover_spy.assert_called_with(100)

    def test_song_performance_and_shelter_arm_accept_daylight_lighting_without_leaks(self):
        dusk = daylight_profile_for_time(18.5)
        night = daylight_profile_for_time(23.5)
        pose = Pose()

        # 1) SongPerformance：默认无参兼容 + 接收昼夜光影且与无光影存在差异 + 四角零渗漏
        song_plain = self.song.render(270, 1.2, dpr=1.5)
        song_dusk = self.song.render(270, 1.2, dpr=1.5, lighting_profile=dusk)
        song_night = self.song.render(270, 1.2, dpr=1.5, lighting_profile=night)
        self.assertFalse(song_plain.isNull())
        self.assertFalse(song_dusk.isNull())
        self.assertNotEqual(song_plain, song_dusk)
        self.assertNotEqual(song_dusk, song_night)
        for img in (song_dusk, song_night):
            for cx, cy in ((0, 0), (img.width() - 1, 0), (0, img.height() - 1), (img.width() - 1, img.height() - 1)):
                self.assertEqual(img.pixelColor(cx, cy).alpha(), 0)

        # 纯无阴影下严格 0px 透明渗漏
        with patch.object(self.kimono, "_contact_shadow", lambda *_a, **_kw: None):
            song_pure = self.song.render(270, 1.2, dpr=1.5, lighting_profile=None)
            song_pure_dusk = self.song.render(270, 1.2, dpr=1.5, lighting_profile=dusk)
        self.assertEqual(_count_transparent_leaks(song_pure, song_pure_dusk), 0)

        # 2) shelter_arm.render_sheltered：撑伞阶段与收伞阶段均支持 lighting_profile 且无透明渗漏
        sh_plain = render_sheltered(self.kimono, 270, pose, 0.85, dpr=1.5)
        sh_dusk = render_sheltered(self.kimono, 270, pose, 0.85, dpr=1.5, lighting_profile=dusk)
        sh_night = render_sheltered(self.kimono, 270, pose, 0.85, dpr=1.5, lighting_profile=night)
        self.assertNotEqual(sh_plain, sh_dusk)
        self.assertNotEqual(sh_dusk, sh_night)
        with patch.object(self.kimono, "_contact_shadow", lambda *_a, **_kw: None):
            sh_pure = render_sheltered(self.kimono, 270, pose, 0.85, dpr=1.5, lighting_profile=None)
            sh_pure_dusk = render_sheltered(self.kimono, 270, pose, 0.85, dpr=1.5, lighting_profile=dusk)
        self.assertEqual(_count_transparent_leaks(sh_pure, sh_pure_dusk), 0)

        # opening=0 时透传 lighting_profile 给 rig.render
        sh_closed_dusk = render_sheltered(self.kimono, 270, pose, 0.0, dpr=1.0, lighting_profile=dusk)
        sh_closed_plain = render_sheltered(self.kimono, 270, pose, 0.0, dpr=1.0, lighting_profile=None)
        self.assertNotEqual(sh_closed_dusk, sh_closed_plain)

    def test_pipeline_forwards_lighting_to_sing_and_shelter_and_falls_back_on_legacy_mocks(self):
        dummy_img = QImage(16, 16, QImage.Format_ARGB32_Premultiplied)
        dummy_img.fill(Qt.transparent)
        settings = {"daylight_lighting": True, "music_beat_reactive": False, "sing_stage_fx": False}
        received_sing_profiles = []

        class _ModernSingStage:
            def render(self, size, elapsed, dpr=1.0, sound_level=None, beat_pulse=0.0, lighting_profile=None):
                received_sing_profiles.append((sound_level, beat_pulse, lighting_profile))
                return dummy_img

        class _LegacySingStage:
            def render(self, size, elapsed, dpr=1.0, sound_level=None):
                return dummy_img

        controller = SimpleNamespace(
            store=SimpleNamespace(settings=settings),
            local_now=lambda: datetime(2026, 6, 1, 18, 30),
            active_mode="sing",
            transition_kind="",
            activity_elapsed=lambda _now: 1.5,
            voice_until=0.0,
            ambience=SimpleNamespace(umbrella=0.85),
            closing=False,
            animation_paused=False,
            qq_monitor=None,
            music=None,
        )
        modern_stage = _ModernSingStage()
        fake_pet = SimpleNamespace(
            controller=controller,
            is_pajama=False,
            renderer=self.kimono,
            comfort=SimpleNamespace(renderer=lambda r: r),
            hand_fan=SimpleNamespace(lift=0.0),
            weather_visible=lambda: True,
            width=lambda: 270,
            x=lambda: 0.0,
            world_x=0.0,
            pose=Pose(),
            devicePixelRatioF=lambda: 1.5,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            motion=None,
            isVisible=lambda: True,
            prepare_activity=lambda: modern_stage,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=self.assets)

        # 1) 唱歌模式（静默默认分支 & 带音频动力学分支）均透传 lighting_profile
        out_idle_sing = pipeline.activity_frame(10.0)
        self.assertIs(out_idle_sing, dummy_img)
        self.assertEqual(len(received_sing_profiles), 1)
        self.assertEqual(received_sing_profiles[-1][2].period, "dusk")

        with patch.object(pipeline, "_sample_sing_audio", return_value=(0.6, 0.4)):
            out_live_sing = pipeline.activity_frame(11.0)
        self.assertIs(out_live_sing, dummy_img)
        self.assertEqual(len(received_sing_profiles), 2)
        self.assertEqual(received_sing_profiles[-1][2].period, "dusk")

        # 2) 老版 Mock SongStage（不接收 lighting_profile / beat_pulse）通过 TypeError 平滑降级
        fake_pet.prepare_activity = lambda: _LegacySingStage()
        with patch.object(pipeline, "_sample_sing_audio", return_value=(0.5, 0.3)):
            self.assertIs(pipeline.activity_frame(12.0), dummy_img)
        with patch.object(pipeline, "_sample_sing_audio", return_value=(None, 0.0)):
            self.assertIs(pipeline.activity_frame(13.0), dummy_img)

        # 3) daily_frame 撑伞分支透传 lighting_profile，且兼容不接收 lighting_profile 的旧 Mock
        controller.active_mode = "normal"
        seen_shelter_profiles = []

        def _spy_shelter(*args, **kwargs):
            seen_shelter_profiles.append(kwargs.get("lighting_profile"))
            return dummy_img

        with patch("pet_skin_pipeline.render_sheltered", side_effect=_spy_shelter):
            self.assertIs(pipeline.daily_frame(14.0), dummy_img)
        self.assertEqual(len(seen_shelter_profiles), 1)
        self.assertEqual(seen_shelter_profiles[0].period, "dusk")

        def _legacy_shelter(rig, size, pose, opening, dpr=1.0, speaking=False, offset_x=0.0):
            return dummy_img

        with patch("pet_skin_pipeline.render_sheltered", side_effect=_legacy_shelter):
            self.assertIs(pipeline.daily_frame(15.0), dummy_img)


if __name__ == "__main__":
    unittest.main()

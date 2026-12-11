"""Preview uses the production rig and stops spending CPU when dismissed."""
import os
from pathlib import Path
import random
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from companion import ACTION_LABELS
from motion import MotionEngine
from motion_preview import MotionPreview
from rig import PuppetRenderer


def _diff_byte_count(observed: bytes, expected: bytes, stride: int) -> int:
    """精确统计两个等长图像缓冲区的不同字节数，按行跳过相同区域加速比对。"""
    if observed == expected:
        return 0
    if stride <= 0:
        stride = 4096
    diff = 0
    mv_obs = memoryview(observed)
    mv_exp = memoryview(expected)
    for offset in range(0, len(observed), stride):
        a = mv_obs[offset : offset + stride]
        b = mv_exp[offset : offset + stride]
        if a != b:
            diff += sum(x != y for x, y in zip(a, b))
    return diff


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = Path(__file__).resolve().parents[1] / "assets"
        cls.shared_renderer = PuppetRenderer(cls.assets)

    def setUp(self):
        with patch("motion_preview.PuppetRenderer", return_value=self.shared_renderer):
            self.window = MotionPreview(self.assets)

    def tearDown(self):
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def test_hide_stops_frames_and_show_resumes_without_time_jump(self):
        self.window.show()
        QTest.qWait(50)
        stage = self.window.stage
        self.assertTrue(stage.timer.isActive())
        self.assertIsNotNone(stage.image)
        self.window.close()
        self.assertFalse(stage.timer.isActive())
        before = stage.motion.time
        QTest.qWait(45)
        self.assertEqual(stage.motion.time, before)
        self.window.show()
        QTest.qWait(45)
        self.assertTrue(stage.timer.isActive())
        self.assertLess(stage.motion.time - before, 0.3)

    def test_selected_action_is_forwarded_once_to_production_motion(self):
        stage = self.window.stage
        stage.set_mode("idle")
        stage.last_time = 10000
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.motion, "update", wraps=stage.motion.update) as update, \
                patch.object(stage.renderer, "render", return_value=QImage()):
            clock.return_value = 10000
            stage.trigger("greet")
            clock.return_value = 10000.016
            stage.advance()
            clock.return_value = 10000.032
            stage.advance()
            advanced = [c for c in update.call_args_list if c.args[0] > 0]
            self.assertEqual([c.kwargs["action"] for c in advanced], ["greet", "none"])
        self.window.mode.setCurrentIndex(1)
        self.assertEqual(stage.mode, "walk")
        self.window.mode.setCurrentIndex(2)
        self.assertEqual(stage.mode, "sleepy")

    def test_present_restores_minimized_window_and_recovers_offscreen_position(self):
        self.window.show()
        QTest.qWait(20)
        self.window.move(20000, -20000)
        self.window.showMinimized()
        QTest.qWait(20)
        self.assertTrue(self.window.isMinimized())
        screen = QApplication.primaryScreen()
        self.window.present(screen)
        QTest.qWait(25)
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(screen.availableGeometry().contains(self.window.frameGeometry()),
                        f"Window {self.window.frameGeometry()} escaped {screen.availableGeometry()}")
        self.assertTrue(self.window.stage.timer.isActive())

    def test_every_real_action_button_changes_pixels_beyond_matched_idle_motion(self):
        self.window.show()
        self.window.mode.setCurrentIndex(0)
        QTest.qWait(15)
        stage = self.window.stage
        stage.timer.stop()
        buttons = {button.text(): button for button in self.window.findChildren(QPushButton)}
        size = min(350, stage.height() - 20)
        dpr = stage.devicePixelRatioF()
        sample_frames = (6, 12, 18, 24)
        sample_set = set(sample_frames)

        # 预计算 1 份对照待机轨迹与采样帧字节，避免对每个动作重复渲染相同的 4 张对照图
        idle = MotionEngine(random.Random(711))
        idle.update(0)
        neutral_bytes = {}
        neutral_stride = 0
        for frame in range(1, 25):
            idle_pose = idle.update(1 / 60, gaze=(0, 0), expression="idle")
            if frame in sample_set:
                neutral = stage.renderer.render(size, idle_pose, dpr)
                neutral_bytes[frame] = bytes(neutral.constBits())
                neutral_stride = neutral.bytesPerLine()

        real_render = stage.renderer.render
        skip_render = [False]

        def maybe_render(*args, **kwargs):
            if skip_render[0]:
                return QImage()
            return real_render(*args, **kwargs)

        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", side_effect=maybe_render):
            for action, label in ACTION_LABELS.items():
                with self.subTest(action=action):
                    # Identical random and elapsed-time inputs make natural
                    # breathing and blinks an invalid explanation for a pass.
                    stage.motion = MotionEngine(random.Random(711))
                    stage.pose = stage.motion.update(0)
                    stage.action = "none"
                    stage.gaze = (0, 0)
                    stage.velocity = 0
                    stage.last_time = 10000
                    clock.return_value = 10000
                    QTest.mouseClick(buttons[label], Qt.LeftButton)
                    self.assertEqual(stage.action, action)
                    pixel_changes = []
                    for frame in range(1, 25):
                        clock.return_value = 10000 + frame / 60
                        skip_render[0] = frame not in sample_set
                        stage.advance()
                        if frame in sample_set:
                            observed = bytes(stage.image.constBits())
                            expected = neutral_bytes[frame]
                            self.assertEqual(len(observed), len(expected))
                            pixel_changes.append(_diff_byte_count(observed, expected, neutral_stride))
                    self.assertGreater(max(pixel_changes), 80,
                                       f"{action} updated its label without visibly changing the puppet")
                    self.assertEqual(stage.action, "none")

    def test_reclicking_same_button_before_idle_frame_restarts_requested_action(self):
        self.window.show()
        self.window.mode.setCurrentIndex(0)
        QTest.qWait(15)
        stage = self.window.stage
        stage.timer.stop()
        stage.motion = MotionEngine(random.Random(711))
        stage.pose = stage.motion.update(0)
        stage.last_time = 10000
        greet = next(button for button in self.window.findChildren(QPushButton)
                     if button.text() == ACTION_LABELS["greet"])
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()):
            clock.return_value = 10000
            QTest.mouseClick(greet, Qt.LeftButton)
            clock.return_value = 10000.016
            stage.advance()
            first_started = stage.motion._action_start
            # No neutral frame has been sent between these two real clicks.
            QTest.mouseClick(greet, Qt.LeftButton)
            clock.return_value = 10000.032
            stage.advance()
            self.assertEqual(stage.motion._action_name, "greet")
            self.assertGreater(stage.motion._action_start, first_started)

    def test_explicit_quit_exits_with_preview_open_and_runs_cleanup(self):
        # Use a separate event loop so Quit cannot terminate the test runner.
        script = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from types import SimpleNamespace
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication
            import main
            app = QApplication([])
            app.setQuitOnLastWindowClosed(False)
            with TemporaryDirectory() as folder:
                args = SimpleNamespace(offline=True, smoke_test=True,
                                       show_panel=False, data_dir=Path(folder))
                controller = main.Controller(app, args, local_now=lambda: main.datetime(2026, 11, 19, 12))
                controller.open_motion_preview()
                quit_action = next(a for a in controller.menu.actions() if a.text() == "退出 Miku")
                QTimer.singleShot(25, quit_action.trigger)
                QTimer.singleShot(2500, lambda: app.exit(9))
                result = app.exec()
                assert result == 0, "Explicit Quit was vetoed by a hidden window"
                assert not controller.pet.timer.isActive()
                assert not controller.motion_preview.stage.timer.isActive()
                assert not controller.tick_timer.isActive()
        ''')
        result = subprocess.run([sys.executable, "-B", "-c", script],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))

    def test_showcase_plays_the_complete_catalog_without_skipping_active_actions(self):
        stage = self.window.stage
        played = []
        stage.action_changed.connect(played.append)
        stage.last_time = 0
        stage.set_mode("showcase")
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()):
            deadline = sum(MotionEngine.ACTION_DURATIONS.get(a, 0.4) + 1.5 for a in ACTION_LABELS) + 3.0
            for frame in range(round(deadline * 30)):
                clock.return_value = (frame + 1) / 30
                stage.advance()
                if len(played) > len(ACTION_LABELS):
                    break
        self.assertEqual(played[:len(ACTION_LABELS)], list(ACTION_LABELS.values()))
        self.assertGreater(len(played), len(ACTION_LABELS))

    def test_flow_demo_blends_walking_and_actions_without_resetting_the_engine(self):
        stage = self.window.stage
        stage.resize(600, 420)
        stage.set_mode("flow")
        stage.last_time = 10000
        original_motion = stage.motion
        actions, displacements = [], []
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()), \
                patch.object(stage.motion, "update", wraps=stage.motion.update) as update:
            for frame in range(21 * 60):
                before = stage.position
                clock.return_value = 10000 + (frame + 1) / 60
                stage.advance()
                call = update.call_args
                action = call.kwargs["action"]
                if action != "none":
                    actions.append(action)
                distance = stage.position - before
                displacements.append(distance)
                self.assertLessEqual(abs(distance), 32 / 60 + 1e-8)
                self.assertAlmostEqual(call.kwargs["locomotion_speed"] * (350 / 300) * call.args[0],
                                       distance, places=8)
        self.assertEqual(actions, ["greet", "greet", "nod", "stretch", "curious", "hop"])
        self.assertIs(stage.motion, original_motion)
        self.assertGreater(max(displacements), 0.5)
        self.assertLess(min(displacements), -0.5)
        self.assertAlmostEqual(stage.motion.time, 21, places=7)

    def test_narrow_preview_stops_locomotion_instead_of_sliding_in_place(self):
        stage = self.window.stage
        stage.resize(300, 340)
        stage.set_mode("walk")
        stage.velocity = 32
        stage.last_time = 10000
        with patch("motion_preview.time.monotonic") as clock, \
                patch.object(stage.renderer, "render", return_value=QImage()), \
                patch.object(stage.motion, "update", wraps=stage.motion.update) as update:
            for frame in range(60):
                clock.return_value = 10000 + (frame + 1) / 60
                stage.advance()
                self.assertEqual(update.call_args.kwargs["locomotion_speed"], 0)
        self.assertEqual(stage.velocity, 0)
        self.assertEqual(stage.pose.walk_mix, 0)
        self.assertEqual(stage.pose.walk_phase, 0)


if __name__ == "__main__":
    unittest.main()

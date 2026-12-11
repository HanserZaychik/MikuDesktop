"""Wave 1B 生命周期、容错写盘、跨状态机、边缘定位、睡衣资源释放与多屏空屏回归测试。"""
import ctypes
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import main
    import screen_edge


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class Wave1MainLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="miku-wave1-", dir=Path(__file__).parent))
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_shutdown_cleans_native_filter_timers_pajama_clips_and_nulls_dialogs(self):
        c = self.c
        c.focus()
        c.open_daily_lot()
        c.pet.bubble.say("测试气泡", 10)
        self.assertTrue(c.pet.bubble.timer.isActive())
        self.assertIsNotNone(c.focus_mini_bar)
        self.assertIsNotNone(c.focus_dialog)
        self.assertIsNotNone(c.daily_lot_dialog)

        fake_pajama = Mock()
        c.pet.pajama_renderer = fake_pajama

        with patch.object(self.app, "removeNativeEventFilter", wraps=self.app.removeNativeEventFilter) as rm_filter:
            c.shutdown()
            rm_filter.assert_called_once_with(c.hotkey)

        self.assertTrue(c.closing)
        self.assertFalse(c.pet.bubble.timer.isActive())
        self.assertFalse(c.pet.bubble.isVisible())
        fake_pajama.close_clips.assert_called_once()
        self.assertIsNone(c.focus_mini_bar)
        self.assertIsNone(c.focus_dialog)
        self.assertIsNone(c.daily_lot_dialog)

        # 重复 shutdown 幂等，且弹窗置空后调用同步/句柄方法绝不崩溃
        c.shutdown()
        c.sync_focus_mini_bar()
        c.set_focus_ambient("rain", 40)
        handles = c.own_window_handles()
        self.assertIsInstance(handles, tuple)

    def test_closing_guards_block_async_entries(self):
        c = self.c
        deferred_callbacks = []
        with patch.object(main.QTimer, "singleShot", side_effect=lambda _d, cb: deferred_callbacks.append(cb)):
            fired = []
            c.defer_normal(100, lambda: fired.append("ran"))

        c.shutdown()

        # 所有异步回调入口在 closing=True 时均应安静跳过
        c.toggle_work_mode()
        self.assertFalse(c.pet.work_mode)
        c.toggle_chat()
        c.open_panel()
        c.open_chat()
        c.open_settings()
        self.assertFalse(c.panel.isVisible())
        c.watch_screen(None)
        c.screen_geometry_changed()
        c.tick()
        c.pet.animate()
        for cb in deferred_callbacks:
            cb()
        self.assertEqual(fired, [])

    def test_native_event_validates_event_type_before_reading_msg(self):
        import shiboken6
        from PySide6.QtCore import QByteArray

        pet = self.c.pet
        with patch.object(main.native, "IS_WINDOWS", True), \
                patch.object(main.wintypes.MSG, "from_address") as from_addr, \
                patch.object(main.QWidget, "nativeEvent", return_value=(False, 0)):
            # 非 Windows MSG 事件类型与空 VoidPtr 绝不能解引用，且 VoidPtr 不触发 bool() 异常
            self.assertEqual(pet.nativeEvent(QByteArray(b"xcb_generic_event_t"), shiboken6.VoidPtr(123456)), (False, 0))
            self.assertEqual(pet.nativeEvent(QByteArray(b"windows_generic_MSG"), shiboken6.VoidPtr(0)), (False, 0))
            from_addr.assert_not_called()

            # 合法 windows_dispatcher_MSG + 非空 VoidPtr 可安全通过校验并读取 MSG（不触碰 bool(VoidPtr)）
            msg = main.wintypes.MSG()
            msg.message = 0x0001
            from_addr.return_value = msg
            self.assertEqual(
                pet.nativeEvent(QByteArray(b"windows_dispatcher_MSG"), shiboken6.VoidPtr(ctypes.addressof(msg))),
                (False, 0),
            )
            from_addr.assert_called_once_with(ctypes.addressof(msg))

    def test_save_settings_safe_and_mouse_release_finally_reset_drag_state(self):
        c, pet = self.c, self.c.pet
        with patch.object(c.store, "save_settings", side_effect=PermissionError("read-only")):
            self.assertFalse(c.save_settings_safe())
            self.assertIn("保存失败", c.panel.status.text())

        # 模拟拖拽松手时底层写盘或内部异常，finally 必须仍将拖拽状态完全复位
        pet.press = QPoint(100, 100)
        pet.pressed_head = True
        pet.dragging = True
        pet.drag_from_side_or_swing = True
        pet.head_stroke = object()
        ev = QMouseEvent(
            QEvent.MouseButtonRelease,
            QPointF(10, 10),
            QPointF(200, 200),
            Qt.LeftButton,
            Qt.NoButton,
            Qt.NoModifier,
        )
        with patch.object(c, "save_settings_safe", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                pet.mouseReleaseEvent(ev)
        self.assertIsNone(pet.press)
        self.assertFalse(pet.pressed_head)
        self.assertFalse(pet.dragging)
        self.assertFalse(pet.drag_from_side_or_swing)
        self.assertIsNone(pet.head_stroke)

    def test_data_dir_resolution_socket_name_and_error_log_fallback(self):
        # 不同 data_dir 拥有独立单实例锁名；同一路径归一化后锁名一致
        dir_a = Path(self.temp) / "profile_a"
        dir_b = Path(self.temp) / "profile_b"
        dir_a.mkdir()
        dir_b.mkdir()
        self.assertNotEqual(main._instance_socket_name(dir_a), main._instance_socket_name(dir_b))
        self.assertEqual(
            main._instance_socket_name(dir_a),
            main._instance_socket_name(dir_a / "."),
        )

        # 可写目录原样返回
        resolved, fell_back = main._resolve_data_dir(dir_a)
        self.assertEqual(resolved, dir_a)
        self.assertFalse(fell_back)

        # 不可写目录回退至用户可写目录，不抛异常
        with patch.object(main.app_paths, "resolve_data_dir", None, create=True):
            real_write_text = Path.write_text
            def fail_target(self_path, *a, **kw):
                if str(dir_a) in str(self_path):
                    raise PermissionError("readonly")
                return real_write_text(self_path, *a, **kw)
            with patch.object(Path, "write_text", fail_target):
                fb_path, fb_flag = main._resolve_data_dir(dir_a)
                self.assertTrue(fb_flag)
                self.assertNotEqual(fb_path, dir_a)

        # 启动错误日志在安装目录只读时自动回退到临时目录
        unwritable_root = Path(self.temp) / "readonly_root"
        with patch.object(main.app_paths, "write_startup_error_log", None, create=True):
            real_write_text = Path.write_text
            def fail_root(self_path, *a, **kw):
                if str(unwritable_root) in str(self_path):
                    raise PermissionError("readonly")
                return real_write_text(self_path, *a, **kw)
            with patch.object(Path, "write_text", fail_root):
                written = main._write_startup_error_log(unwritable_root, "trace-body")
                self.assertIsNotNone(written)
                self.assertTrue(written.is_file())
                self.assertIn("trace-body", written.read_text(encoding="utf-8"))
                written.unlink(missing_ok=True)

    def test_focus_over_sleep_notice_and_manual_normal_do_not_hijack_next_morning(self):
        c = self.c
        c.local_now = lambda: datetime(2026, 11, 20, 1, 10)
        with patch.object(main.time, "monotonic", return_value=100.0) as clock, \
                patch.object(c.tray, "showMessage") as notice:
            c.tick()
            self.assertEqual(c.active_mode, "sleep")
            c.focus()
            c.focus_dialog.focus_minutes.setValue(2)
            c.focus_dialog.primary.click()
            self.assertEqual(c.active_mode, "focus")
            self.assertTrue(c.focus_over_sleep)

            # 2 分钟后计时结束，回床并送达通知后清理已完成番茄钟
            clock.return_value += 120.0
            c.tick()
            notice.assert_called_once()
            self.assertEqual(c.active_mode, "sleep")
            self.assertEqual(c.pomodoro.phase, "idle")

            # 次日 08:01 起床后正常进入 normal，不被残留专注状态劫持
            c.local_now = lambda: datetime(2026, 11, 20, 8, 1)
            clock.return_value += 7 * 3600
            c.tick()
            if c.transition_kind == "wake":
                clock.return_value += main.WAKE_SECONDS + 1.0
                c.tick()
            self.assertEqual(c.active_mode, "normal")

        # 睡眠态下若存在后台番茄钟，用户显式点回「日常陪伴」应同步停表并进入 normal
        c.local_now = lambda: datetime(2026, 11, 20, 23, 55)
        c.set_mode("sleep")
        c.pomodoro.start()
        self.assertEqual(c.active_mode, "focus")
        c.local_now = lambda: datetime(2026, 11, 21, 0, 1)
        c.tick()
        self.assertEqual(c.active_mode, "sleep")
        self.assertTrue(c.pomodoro.running)
        c.set_mode("normal")
        self.assertEqual(c.pomodoro.phase, "idle")
        self.assertEqual(c.active_mode, "normal")

    def test_leave_edge_restores_standing_position_and_side_peek_preserves_saved_position(self):
        c, pet = self.c, self.c.pet
        area = pet.area()
        standing = QPoint(area.left() + 260, area.bottom() - pet.height() + 1)
        pet.move(standing)
        pet.last_standing_pos = QPoint(standing)
        c.store.settings["position"] = [standing.x(), standing.y()]

        # 1. 从顶边秋千切入专注/睡觉/睡衣时，必须离开天花板回到合理站立工作区
        for action in (
            lambda: c.set_mode("sleep"),
            lambda: c.pomodoro.start(),
            lambda: c.set_skin("pajama", save=False, announce=False),
        ):
            c.set_skin("kimono", save=False, announce=False)
            c.pomodoro.stop()
            c.set_mode("normal")
            pet.move(standing)
            pet.last_standing_pos = QPoint(standing)
            pet.edge = screen_edge.EdgeDock(
                "swing", pet.screen().name(), standing, QPoint(standing.x(), area.top()),
                time.monotonic(), return_pos=QPoint(standing),
            )
            pet.move(standing.x(), area.top())
            action()
            self.assertIsNone(pet.edge)
            self.assertGreater(pet.y(), area.top() + 8)
            self.assertTrue(area.contains(pet.geometry()))

        # 2. 拖到右侧边探头松手时，settings["position"] 保持常规站立位而非贴边坐标
        c.set_skin("kimono", save=False, announce=False)
        c.pomodoro.stop()
        c.set_mode("normal")
        pet.move(standing)
        pet.last_standing_pos = QPoint(standing)
        c.store.settings["position"] = [standing.x(), standing.y()]
        screen = self.app.primaryScreen().geometry()
        right_edge = QPoint(screen.right() - 1, standing.y() + 40)
        QTest.mousePress(pet, Qt.LeftButton, pos=QPoint(pet.width() // 2, pet.width() // 4))
        for ev_type, btn, btns in (
            (QEvent.MouseMove, Qt.NoButton, Qt.LeftButton),
            (QEvent.MouseButtonRelease, Qt.LeftButton, Qt.NoButton),
        ):
            self.app.sendEvent(
                pet,
                QMouseEvent(ev_type, QPointF(pet.mapFromGlobal(right_edge)), QPointF(right_edge), btn, btns, Qt.NoModifier),
            )
        self.assertIsNotNone(pet.edge)
        self.assertEqual(pet.edge.kind, "right")
        self.assertEqual(c.store.settings["position"], [standing.x(), standing.y()])

    def test_cancel_touch_recovers_offscreen_pet_back_on_screen(self):
        pet = self.c.pet
        area = pet.area()
        pet.press = QPoint(10, 10)
        pet.dragging = True
        pet.move(area.right() + 500, area.bottom() + 500)
        pet.cancel_touch()
        self.assertFalse(pet.dragging)
        self.assertIsNone(pet.press)
        self.assertTrue(area.contains(pet.geometry()))

    def test_pajama_comfort_triggers_happy_feedback_and_skin_or_hide_releases_clips(self):
        c, pet = self.c, self.c.pet
        self.assertEqual(c.set_skin("pajama", save=False, announce=False), "pajama")
        self.assertTrue(pet.is_pajama)

        # 先开启一个旧动作，确认递礼物会打断旧动作并触发开心反馈且渲染有效帧
        self.assertTrue(pet.start_pajama_action("mv_gaming", manual=True))
        self.assertTrue(pet.receive_comfort("gift_candy"))
        self.assertEqual(pet.state, "happy")
        self.assertEqual(pet.comfort.kind, "gift_candy")
        self.assertEqual(pet.pajama_action, "mv_eating")
        frame = pet.daily_frame(time.monotonic() + 0.2)
        self.assertFalse(frame.isNull())

        # 非食物礼物（小葱玩偶）和安抚同样触发开心反馈且不陷入黑洞
        pet.comfort.kind = None
        self.assertTrue(pet.receive_comfort("gift_leek"))
        self.assertEqual(pet.state, "happy")
        self.assertEqual(pet.pending_action, "hop")
        self.assertIsNone(pet.pajama_action)
        self.assertFalse(pet.daily_frame(time.monotonic() + 0.2).isNull())

        pet.comfort.kind = None
        self.assertTrue(pet.receive_comfort("soothed"))
        self.assertEqual(pet.state, "happy")
        self.assertEqual(pet.pending_action, "nod")

        # 隐藏桌宠或切回花间汉服时，应及时释放 pajama_renderer 的流式动画包资源
        with patch.object(pet.pajama_renderer, "close_clips", wraps=pet.pajama_renderer.close_clips) as close_clips:
            pet.show()
            c.set_hidden(True)
            self.assertGreaterEqual(close_clips.call_count, 1)
            close_clips.reset_mock()
            c.set_hidden(False)
            c.set_skin("kimono", save=False, announce=False)
            close_clips.assert_called_once()

    def test_missing_screens_fallback_safely_volume_hot_sync_and_dead_audio_removed(self):
        c, pet = self.c, self.c.pet
        self.assertFalse(hasattr(c, "audio"))

        # 拔插显示器导致全部屏幕返回 None 时，核心几何与 tick 均不抛出 AttributeError
        pet.edge = screen_edge.EdgeDock("sit", "GONE", pet.pos(), pet.pos(), time.monotonic() - 10.0)
        with patch.object(main.QApplication, "screenAt", return_value=None), \
                patch.object(main.QApplication, "primaryScreen", return_value=None), \
                patch.object(main.QApplication, "screens", return_value=[]), \
                patch.object(pet, "screen", return_value=None):
            self.assertEqual(pet.area(), main._FALLBACK_SCREEN_RECT)
            c.tick()
            pet.reset_position()
            self.assertTrue(main._FALLBACK_SCREEN_RECT.contains(pet.geometry()))

        # swing_contact_x 返回 None 时 dock_at_release 安全返回 False
        with patch.object(screen_edge, "release_zone", return_value="swing"), \
                patch.object(screen_edge, "swing_contact_x", return_value=None):
            self.assertFalse(pet.dock_at_release(QPoint(100, 0), time.monotonic()))

        # 设置热更新音量时同步更新活跃 player 音量
        mock_player = Mock()
        c.player = mock_player
        c.panel.volume.setValue(33)
        self.assertTrue(c.panel.save(refresh_connection=False))
        mock_player.set_volume.assert_called_once_with(33)

        mock_player.reset_mock()
        c.sync_voice_volume(78)
        mock_player.set_volume.assert_called_once_with(78)


if __name__ == "__main__":
    unittest.main()

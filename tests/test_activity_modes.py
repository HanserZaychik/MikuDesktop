"""Drive manual activity selection, positioning and exclusive playback through Qt."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QTransform
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import main
    import memory_journal
    from qq_music_monitor import TrackInfo
    from qq_player_fixture import install_qq_fixtures


@unittest.skipUnless(HAS_QT, "Run with the desktop Qt environment")
class ActivityModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        # 仅在类级加载一次只读静态图集模板；每个用例仍创建独立 PuppetRenderer 实例并重建全部可变状态
        cls._orig_rig_init = main.PuppetRenderer.__init__
        cls._rig_assets_dir = main.ASSETS.resolve()
        cls._rig_template = main.PuppetRenderer(main.ASSETS)

    @classmethod
    def _fast_rig_init(cls, rig_self, directory):
        if Path(directory).resolve() != cls._rig_assets_dir:
            cls._orig_rig_init(rig_self, directory)
            return
        tpl = cls._rig_template
        rig_self.__dict__.update(tpl.__dict__)
        rig_self.parts = dict(tpl.parts)
        rig_self._boxes = dict(tpl._boxes)
        rig_self.eyes = list(tpl.eyes)
        if "cuddle_skin" in tpl.__dict__:
            rig_self.cuddle_skin = list(tpl.__dict__["cuddle_skin"])
        if "pout_cheeks" in tpl.__dict__:
            rig_self.pout_cheeks = list(tpl.__dict__["pout_cheeks"])
        rig_self._meshes = {}
        rig_self._body_geometry = {}
        rig_self._scratch_pool = {}
        rig_self._fufu_art = None
        rig_self._head_key = None
        rig_self._head_matrix = QTransform()
        rig_self.last_image = QImage()
        rig_self._last_render_sig = None

    def setUp(self):
        self.data = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.data.cleanup)
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.enterContext(
            patch.object(
                main.PuppetRenderer,
                "__init__",
                lambda rig_self, directory: self._fast_rig_init(rig_self, directory),
            )
        )
        self.enterContext(patch("settings_store.os.fsync"))
        # 本测试集不测记忆手账落盘，跳过每个用例 dispose 中阻塞 ~150ms 的后台 SQLite 初始化与刷盘
        self.enterContext(patch.object(memory_journal.JournalTracker, "_flush", lambda _self: None))
        self.monitor, self.playlist = install_qq_fixtures(self, main)
        self.render = Mock(side_effect=self.frame)
        def prepare(mode):
            return SimpleNamespace(render=lambda size, elapsed, dpr, **options: self.render(mode, size, elapsed, dpr))
        fake_art = SimpleNamespace(ActivityRenderer=lambda _, puppet: SimpleNamespace(prepare=prepare))
        # 仅替换并恢复 activity_art 单项，避免 patch.dict(sys.modules) 驱逐 main 惰性导入的 chat_panel 导致 Qt RCC 资源指针悬垂崩溃
        sentinel = object()
        prev_activity_art = sys.modules.get("activity_art", sentinel)
        sys.modules["activity_art"] = fake_art
        def _restore_activity_art():
            if prev_activity_art is sentinel:
                sys.modules.pop("activity_art", None)
            else:
                sys.modules["activity_art"] = prev_activity_art
        self.addCleanup(_restore_activity_art)

    @staticmethod
    def frame(mode, size, elapsed, dpr):
        frame = QImage(round(size*dpr), round((size+14)*dpr), QImage.Format_ARGB32_Premultiplied)
        frame.setDevicePixelRatio(dpr)
        frame.fill(QColor("pink" if mode == "sing" else "navy"))
        return frame

    def controller(self, smoke=True):
        c = main.Controller(self.app, SimpleNamespace(data_dir=self.data.name, offline=True,
                            smoke_test=smoke, show_panel=False), local_now=lambda: main.datetime(2026, 11, 19, 12))
        c.tick_timer.stop()
        c.pet.timer.stop()
        self.addCleanup(self.dispose, c)
        return c

    def start_singing(self, c):
        c.mode_actions["sing"].trigger()
        self.playlist.finished.emit(True, "")
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "sing")

    def dispose(self, c):
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for window in (c.pet.bubble, c.pet, c.panel, c.menu, c.motion_preview, c.action_picker):
            if window is not None:
                window.hide()
                window.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def test_pet_singing_frame_consumes_the_current_qq_peak(self):
        from song_performance import SongPerformance
        c = self.controller()
        # 本测试校验裸 SongPerformance 音频峰值像素直通，关闭 v4.2 汉服唱歌常驻轻音符叠加
        c.store.settings["sing_stage_fx"] = False
        self.start_singing(c)
        stage = SongPerformance(main.ROOT / "assets", puppet=c.pet.renderer)
        with patch.object(c.pet, "prepare_activity", return_value=stage), patch.object(c, "activity_elapsed", return_value=0.):
            images = []
            expected_lighting = c.pet.skin_pipeline._resolve_lighting_profile()
            for peak in (None, 0., .92):
                self.monitor.peak = peak
                frame = c.pet.activity_frame(10.)
                self.assertEqual(
                    frame,
                    stage.render(
                        c.pet.width(),
                        0.,
                        c.pet.devicePixelRatioF(),
                        sound_level=peak,
                        lighting_profile=expected_lighting,
                    ),
                )
                images.append(frame)
        self.assertNotEqual(images[1], images[2])

    def test_heat_fan_yields_to_rain_manual_gestures_and_activity_modes(self):
        import time
        c = self.controller()
        pet = c.pet
        c.set_skin("kimono", save=False, announce=False)
        pet.next_move = pet.next_pose = float("inf")

        def animate(frames):
            for _ in range(frames):
                pet.last_frame = time.monotonic()-.05
                pet.animate()
                self.assertFalse(pet.hand_fan.lift and c.ambience.umbrella)

        with patch.object(pet, "daily_frame", return_value=QImage()):
            c.ambience.season = "heat"
            animate(31)
            self.assertEqual(pet.hand_fan.lift,1.)
            c.ambience.season = "rain"
            animate(1)
            self.assertGreater(pet.hand_fan.lift,0.)
            animate(60)
            self.assertEqual(c.ambience.umbrella,1.)
            c.ambience.season = "heat"
            animate(1)
            self.assertGreater(c.ambience.umbrella,0.)
            animate(46)
            self.assertEqual(pet.hand_fan.lift,1.)
            self.assertTrue(pet.perform_action("hug_fufu",manual=True,interrupt=True))
            animate(1)
            self.assertEqual(pet.hand_fan.lift,0.)
            self.start_singing(c)
            animate(1)
            self.assertEqual(pet.hand_fan.lift,0.)
            c.set_mode("sleep")
            animate(1)
            self.assertEqual(pet.hand_fan.lift,0.)

    def test_shared_menu_modes_roundtrip_legacy_or_invalid_settings(self):
        path = Path(self.data.name) / "settings.json"
        for invalid in ({}, {"active_mode": []}, {"active_mode": "dance"}):
            path.write_text(json.dumps(invalid))
            self.assertEqual(main.Store(self.data.name).settings["active_mode"], "normal")
        c = self.controller()
        self.assertIs(c.tray.contextMenu(), c.menu)
        self.assertIn(c.mode_menu.menuAction(), c.menu.actions())
        for mode in ("sleep", "sing", "normal", "sleep"):
            if mode == "sing":
                self.start_singing(c)
            else:
                c.mode_actions[mode].trigger()
            self.assertEqual(c.active_mode, mode)
            self.assertEqual([key for key, action in c.mode_actions.items() if action.isChecked()], [mode])
            if mode != "sing":
                self.assertEqual(main.Store(self.data.name).settings["active_mode"], mode)
        another = self.controller()
        self.assertTrue(another.mode_actions["sleep"].isChecked())
        self.assertFalse(another.chat_action.isEnabled())
        another.pet.animate()
        self.assertEqual(self.render.call_args.args[0], "sleep")

    def test_exclusive_mode_stops_inflight_and_does_not_replay_queued_startup_or_voice(self):
        delayed = []
        with patch.object(main.QTimer, "singleShot", side_effect=lambda *args: delayed.append(args[-1])):
            c = self.controller(smoke=False)
            c.store.settings.update(voice=True, proactive=True, quiet_hours=None)
            c.reply({"kind": "chat", "ok": True, "text": "切换前收到的文字"})
            c.chat("正在等下一条")
            old_id = c.bridge.pending["id"]
            c.player = Mock()
            c.pet.perform_action("greet", manual=True, interrupt=True)
            c.pet.pending_head_taps.append(100.)
            c.pet.head_tap_timer.start(500)
            c.set_mode("sleep")
            self.assertFalse(c.bridge.busy)
            c.player.stop.assert_called_once()
            self.assertFalse(c.pet.head_tap_timer.isActive())
            self.assertFalse(c.pet.pending_head_taps)
            self.assertEqual(c.pet.pending_action, "none")
            self.assertFalse(c.pet.bubble.isVisible())
            records = list(c.store.records)
            c.panel.input.setText("继续保留草稿")
            c.panel.send()
            self.assertEqual(c.panel.input.text(), "继续保留草稿")
            c.chat("旧快捷键")
            c.open_chat()
            self.assertFalse(c.panel.isVisible())
            c.open_settings()
            self.assertTrue(c.panel.isVisible())
            self.assertEqual(c.panel.tabs.currentIndex(), 1)
            self.assertFalse(c.panel.tabs.isTabEnabled(0))
            c.panel.check_connection()
            c.open_action_picker()
            self.assertIsNone(c.action_picker)
            self.assertFalse(c.play_pet_action("greet"))
            c.reply({"id": old_id, "kind": "chat", "ok": True, "text": "迟到的消息"})
            c.reply({"kind": "voice", "ok": True, "audio_path": "late.mp3"})
            c.greeting()
            self.assertEqual(c.store.records, records)
            self.assertFalse(c.pet.bubble.isVisible())
            self.assertFalse(c.unsolicited_allowed())
            self.assertFalse(c.bridge.busy)
            c.panel.hide()
            c.set_mode("normal")
            c.reply({"id": old_id, "kind": "chat", "ok": True, "text": "旧模式的消息"})
            for callback in delayed:
                callback()
            self.assertFalse(c.bridge.busy)
            self.assertEqual(c.store.records, records)
            c.player.play.assert_not_called()
            c.open_chat()
            self.assertTrue(c.panel.tabs.isTabEnabled(0))
            c.panel.send()
            self.assertEqual(c.bridge.pending["kind"], "chat")

    def test_chat_survives_qq_start_and_pause_including_later_bubbles(self):
        c = self.controller()
        c.open_chat()
        c.panel.input.setText("和你边听边聊")
        c.panel.send()
        ident = c.bridge.pending["id"]
        c.panel.input.setText("下一句的草稿")
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "sing")
        self.assertEqual(c.bridge.pending["id"], ident)
        self.assertTrue(c.panel.isVisible())
        self.assertEqual(c.panel.input.text(), "下一句的草稿")
        c.bridge.complete({"id": ident, "kind": "chat", "ok": True, "text": "好",
                           "parts": [{"type": "text", "text": "好呀"},
                                     {"type": "text", "text": "我们接着聊", "delay_ms": 50}]})
        self.assertEqual(c.store.records[-1]["text"], "好呀")
        self.assertFalse(c.pet.bubble.isVisible())
        self.assertFalse(c.play_pet_action("greet"))
        c.select_companion_mode("normal")
        QTest.qWait(100)
        self.assertEqual(c.store.records[-1]["text"], "我们接着聊")
        self.assertEqual(c.panel.input.text(), "下一句的草稿")
        self.playlist.start.assert_not_called()

    def test_drag_only_moves_special_art_without_pet_reactions(self):
        c = self.controller()
        pet = c.pet
        self.start_singing(c)
        pet.animate()
        self.assertEqual(pet.rendered.pixelColor(0, 0), QColor("pink"))
        hand = QPoint(125, 80)
        with patch.object(pet, "perform_action", wraps=pet.perform_action) as action:
            QTest.mouseClick(pet, Qt.LeftButton, pos=hand)
            QTest.mouseDClick(pet, Qt.LeftButton, pos=hand)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=hand)
            QTest.mousePress(pet, Qt.LeftButton, pos=hand)
            start = pet.pos()
            pointer = pet.mapToGlobal(hand) - QPoint(34, 22)
            drag = QMouseEvent(QEvent.MouseMove, QPointF(pet.mapFromGlobal(pointer)), QPointF(pointer),
                               Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            self.app.sendEvent(pet, drag)
            self.assertTrue(pet.dragging)
            self.assertIsNone(pet.touch_mood.held_since)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=hand)
            self.assertNotEqual(start, pet.pos())
            self.assertEqual(c.store.settings["position"], [pet.x(), pet.y()])
            self.assertFalse(pet.pending_head_taps)
            self.assertTrue(c.panel.isVisible())  # Double-click opened chat without interrupting QQ.
            action.assert_not_called()
        pet.next_move = pet.next_pose = -1
        pet.animate()
        self.assertIsNone(pet.target_x)
        c.set_mode("sleep")
        pet.set_size(320)
        pet.animate()
        self.assertEqual(pet.rendered.pixelColor(0, 0), QColor("navy"))
        self.assertEqual(self.render.call_args.args[:2], ("sleep", 320))

    def test_speech_volume_is_saved_without_restarting_qq_music(self):
        c = self.controller()
        self.start_singing(c)
        c.open_settings()
        c.panel.volume.setValue(27)
        c.panel.save()
        self.playlist.start.assert_called_once()
        self.assertEqual(c.active_mode, "sing")
        self.assertEqual(main.Store(self.data.name).settings["volume"], 27)

    def test_external_queue_changes_drive_animation_without_a_playlist_command(self):
        c = self.controller()
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            self.monitor.report("playing")
            self.assertEqual(c.active_mode, "sing")
            self.assertTrue(c.chat_action.isEnabled())
            epoch = c.mode_epoch
            for status, at in (("changing", 101.), ("playing", 101.4),
                               ("paused", 102.), ("playing", 102.6),
                               ("absent", 103.), ("playing", 104.)):
                clock.return_value = at
                self.monitor.report(status)
                self.assertEqual(c.mode_epoch, epoch)
            self.assertEqual(c.activity_elapsed(), 4.)
            self.monitor.report("unknown")
            clock.return_value += 5.
            c.poll_qq_music()
            self.assertEqual(c.active_mode, "sing")
            self.monitor.report("paused")
            clock.return_value += 1.3
            c.poll_qq_music()
            self.assertEqual(c.active_mode, "normal")
            self.assertTrue(c.chat_action.isEnabled())
            self.monitor.report("playing")
            self.assertEqual(c.active_mode, "sing")
            self.playlist.start.assert_not_called()

    def test_explicit_command_waits_for_both_signals_and_normal_selection_cancels_it(self):
        c = self.controller()
        c.mode_actions["sing"].trigger()
        c.mode_actions["sing"].trigger()
        self.playlist.start.assert_called_once()
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "normal")
        c.mode_actions["normal"].trigger()
        self.playlist.finished.emit(True, "")
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "normal")
        self.assertTrue(c.mode_actions["normal"].isChecked())
        self.assertTrue(c.chat_action.isEnabled())
        c.mode_actions["sing"].trigger()
        self.playlist.finished.emit(True, "")
        self.assertEqual(c.active_mode, "sing")
        self.assertEqual(self.playlist.start.call_count, 2)

    def test_failed_click_and_unconfirmed_play_keep_the_old_mode(self):
        c = self.controller()
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            c.mode_actions["sleep"].trigger()
            c.mode_actions["sing"].trigger()
            self.playlist.finished.emit(False, "找不到 Miku 歌单")
            self.assertTrue(c.mode_actions["sleep"].isChecked())
            self.assertEqual(c.active_mode, "sleep")
            c.mode_actions["sing"].trigger()
            self.playlist.finished.emit(True, "")
            self.monitor.report("opened")
            clock.return_value += 15
            c.poll_qq_music()
            self.assertEqual(c.active_mode, "sleep")
            self.assertFalse(c.chat_action.isEnabled())
            c.poll_qq_music()
            self.assertEqual(self.playlist.start.call_count, 2)

    def test_restart_does_not_replay_a_stale_persisted_singing_mode(self):
        path = Path(self.data.name) / "settings.json"
        path.write_text(json.dumps({"active_mode":"sing"}), encoding="utf-8")
        c = self.controller()
        self.assertEqual(c.active_mode, "normal")
        self.monitor.report("paused")
        self.assertEqual(c.active_mode, "normal")
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "sing")
        self.playlist.start.assert_not_called()

    def test_mini_player_readout_and_transport_preserve_queue_and_animation(self):
        c = self.controller()
        self.monitor.report("playing")
        mini = c.mini_player
        self.assertTrue(mini.isVisible())
        controls = c.music_controls
        controls.capabilities_changed.emit({"previous", "next", "pause", "volume"})
        controls.volume_changed.emit(40)
        controls.set_volume.assert_not_called()
        self.monitor.report_track(TrackInfo("初音未来", 68., 213., 1.))
        self.assertIn("初音未来", mini.title.text())
        self.assertIn("1:08", mini.time_label.text())
        epoch = c.mode_epoch
        for action, button in (("previous", mini.previous), ("next", mini.next)):
            QTest.mouseClick(button, Qt.LeftButton)
            controls.request.assert_called_with(action)
        QTest.mouseClick(mini.volume, Qt.LeftButton, pos=QPoint(8, 10))
        controls.set_volume.assert_called_once()
        self.monitor.report_track(TrackInfo("下一首", 1., 205.))
        self.assertIn("下一首", mini.title.text())
        self.assertEqual(c.mode_epoch, epoch)
        self.playlist.start.assert_not_called()

    def test_mini_pause_resumes_same_queue_or_expires_and_explicit_sleep_wins(self):
        c = self.controller()
        mini = c.mini_player
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            self.monitor.report("playing")
            c.music_controls.capabilities_changed.emit({"play", "pause"})
            QTest.mouseClick(mini.toggle, Qt.LeftButton)
            c.music_controls.request.assert_called_with("pause")
            self.monitor.report("paused")
            clock.return_value += 2
            c.poll_qq_music()
            self.assertEqual(c.active_mode, "normal")
            self.assertTrue(mini.isVisible())
            QTest.mouseClick(mini.toggle, Qt.LeftButton)
            c.music_controls.request.assert_called_with("play")
            self.monitor.report("playing")
            self.assertEqual(c.active_mode, "sing")
            self.playlist.start.assert_not_called()
            QTest.mouseClick(mini.toggle, Qt.LeftButton)
            self.monitor.report("paused")
            clock.return_value += 13
            c.poll_qq_music()
            self.assertFalse(mini.isVisible())
            self.monitor.report("playing")
            QTest.mouseClick(mini.toggle, Qt.LeftButton)
            c.set_mode("sleep")
            self.assertFalse(mini.isVisible())

    def test_external_pause_and_hidden_desktop_do_not_leave_mini_player_behind(self):
        c = self.controller()
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            self.monitor.report("playing")
            c.set_hidden(True)
            self.assertFalse(c.mini_player.isVisible())
            c.set_hidden(False)
            self.assertTrue(c.mini_player.isVisible())
            with patch.object(main.native, "desktop_locked", return_value=True):
                c.tick()
                self.assertFalse(c.mini_player.isVisible())
            c.tick()
            self.assertTrue(c.mini_player.isVisible())
            self.monitor.report("paused")
            clock.return_value += 2
            c.poll_qq_music()
            self.assertFalse(c.mini_player.isVisible())
            c.music_controls.request.assert_not_called()

    def test_rendered_weather_and_record_during_play_track_change_and_pause(self):
        from seasonal_art import paint_ambience
        from song_performance import SongPerformance

        c = self.controller()
        pet, mini = c.pet, c.mini_player
        stage = SongPerformance(main.ROOT / "assets", puppet=pet.renderer)
        for weather in ("rain", "snow"):
            with self.subTest(weather=weather):
                c.ambience.season = weather
                with patch.object(pet, "prepare_activity", return_value=stage), \
                     patch.object(main.time, "monotonic", return_value=pet.last_frame) as clock:
                    def advance(seconds):
                        for _ in range(round(seconds*30)):
                            clock.return_value += 1/30
                            pet.animate()

                    advance(1.4)
                    weather_frame = pet.grab().toImage()
                    self.assertEqual(c.ambience.umbrella, 1.)
                    self.assertFalse(mini.isVisible())
                    self.monitor.report_track(TrackInfo("第一首", 24, 180, 1.,clock.return_value))
                    self.monitor.report("playing")
                    advance(.1)
                    self.assertTrue(mini.isVisible())
                    self.assertEqual(c.ambience.umbrella, 0.)
                    singing = pet.grab().toImage().convertToFormat(pet.rendered.format())
                    self.assertEqual(singing, pet.rendered)
                    self.assertNotEqual(singing, weather_frame)
                    disc = mini.record.grab().toImage()
                    clock.return_value += .375
                    self.assertNotEqual(mini.record.grab().toImage(), disc)
                    epoch = c.mode_epoch
                    self.monitor.report_track(TrackInfo("第二首", 3, 200, 1.,clock.return_value))
                    self.assertEqual(c.mode_epoch, epoch)
                    self.assertEqual(c.active_mode, "sing")
                    self.assertEqual(mini.title.toolTip(), "第二首")
                    self.assertAlmostEqual(mini.progress.fraction, 3/200)

                    c.music_controls.capabilities_changed.emit({"play","pause"})
                    QTest.mouseClick(mini.toggle, Qt.LeftButton)
                    self.monitor.report("paused")
                    stopped = mini.record.grab().toImage()
                    clock.return_value += 1.3
                    c.poll_qq_music()
                    advance(1.4)
                    self.assertEqual(c.active_mode, "normal")
                    self.assertTrue(mini.isVisible())  # The user can still resume the queue.
                    self.assertEqual(c.ambience.umbrella, 1.)
                    self.assertEqual(mini.record.grab().toImage(), stopped)
                    # Compare the actual ink of the deployed paper and pole
                    # with the player window, including fractional DPI.
                    umbrella = pet.rendered.copy()
                    umbrella.fill(Qt.transparent)
                    with QPainter(umbrella) as painter:
                        paint_ambience(painter,pet.width(),"",pet.phase,pet.pose,1.,True)
                    dpr = umbrella.devicePixelRatio()
                    area = pet.screen().availableGeometry()
                    for x,y in ((area.center().x()-pet.width()//2,area.center().y()),
                                (area.left(),area.top()),(area.right()-pet.width()+1,area.top())):
                        pet.move(x,y)
                        mini.reposition()
                        self.assertTrue(area.contains(mini.frameGeometry()))
                        overlap = pet.frameGeometry().intersected(mini.frameGeometry()).translated(-pet.pos())
                        if not overlap.isEmpty():
                            physical = QRectF(overlap.x()*dpr, overlap.y()*dpr,
                                              overlap.width()*dpr, overlap.height()*dpr)
                            box = physical.toAlignedRect().intersected(umbrella.rect())
                            for y in range(box.top(),box.bottom()+1):
                                for x in range(box.left(),box.right()+1):
                                    self.assertEqual(umbrella.pixelColor(x,y).alpha(),0)
                    clock.return_value += 12.
                    c.sync_mini_player()
                    self.assertFalse(mini.isVisible())
                    self.assertEqual(c.ambience.umbrella, 1.)

    def test_music_follows_playback_behind_the_desk_without_restarting_either(self):
        c = self.controller()
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            c.focus_action.trigger()
            c.focus_dialog.primary.click()
            epoch = c.mode_epoch
            self.monitor.report("playing")
            self.monitor.report_track(TrackInfo("下一首", 1., 180.))
            self.assertEqual((c.active_mode, c.mode_epoch), ("focus", epoch))
            self.assertFalse(c.mini_player.isVisible())
            c.pomodoro.stop()
            self.assertEqual(c.active_mode, "sing")
            self.assertTrue(c.mini_player.isVisible())
            c.focus_dialog.primary.click()
            epoch = c.mode_epoch
            self.monitor.report("paused")
            clock.return_value += 2.
            c.poll_qq_music()
            self.assertEqual((c.active_mode, c.mode_epoch), ("focus", epoch))
            c.pomodoro.stop()
            self.assertEqual(c.active_mode, "normal")
            self.playlist.start.assert_not_called()
            c.music_controls.request.assert_not_called()

    def test_earlier_playlist_acknowledgement_cannot_dismiss_a_new_focus(self):
        c = self.controller()
        c.mode_actions["sing"].trigger()
        c.focus_action.trigger()
        c.focus_dialog.primary.click()
        self.playlist.finished.emit(True, "")
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "focus")
        c.focus_dialog.stop_button.click()
        self.assertEqual(c.active_mode, "sing")
        self.playlist.start.assert_called_once()

    def test_overnight_timer_waits_for_morning_before_notifying(self):
        c = self.controller()
        with patch.object(main.time, "monotonic", return_value=100.) as clock, \
                patch.object(c.tray, "showMessage") as notice:
            c.local_now = lambda: main.datetime(2026, 11, 19, 23, 58)
            c.tick()
            c.focus_action.trigger()
            c.focus_dialog.focus_minutes.setValue(3)
            c.focus_dialog.primary.click()
            c.focus_dialog.close()
            clock.return_value += 180.
            c.local_now = lambda: main.datetime(2026, 11, 20, 0, 1)
            c.tick()
            self.assertEqual(c.active_mode, "sleep")
            self.assertTrue(c.pomodoro.waiting)
            self.assertTrue(c.focus_notice)
            notice.assert_not_called()
            clock.return_value += 8*3600
            c.local_now = lambda: main.datetime(2026, 11, 20, 8, 1)
            c.tick()
            self.assertEqual(c.transition_kind, "wake")
            self.assertFalse(c.chat_available)
            clock.return_value += main.WAKE_SECONDS+1
            c.tick()
            c.tick()
            self.assertEqual(c.active_mode, "focus")
            notice.assert_called_once()

    def test_explicit_round_from_bed_returns_to_sleep_at_its_deadline(self):
        c = self.controller()
        c.local_now = lambda: main.datetime(2026, 11, 20, 1, 10)
        with patch.object(main.time, "monotonic", return_value=100.) as clock, \
                patch.object(c.tray, "showMessage") as notice:
            c.tick()
            self.assertEqual(c.active_mode, "sleep")
            c.focus_action.trigger()
            c.focus_dialog.focus_minutes.setValue(2)
            c.focus_dialog.primary.click()
            self.assertEqual(c.active_mode, "focus")
            self.assertEqual(c.store.settings["active_mode"], "sleep")
            self.assertEqual(c.store.settings["sleep_date"], "2026-11-20")
            self.assertIsNone(c.store.settings["sleep_override_date"])
            clock.return_value += 120.
            with patch.object(main.native, "desktop_locked", return_value=True):
                c.tick()
                self.assertEqual(c.active_mode, "sleep")
                self.assertTrue(c.pomodoro.waiting)
                notice.assert_not_called()
            c.tick()
            c.tick()
            notice.assert_called_once()
            self.assertEqual(c.active_mode, "sleep")
            self.assertEqual(c.store.settings["sleep_date"], "2026-11-20")

    def test_study_started_during_a_daytime_nap_yields_at_midnight(self):
        c = self.controller()
        c.local_now = lambda: main.datetime(2026, 11, 19, 23, 55)
        c.set_mode("sleep")
        c.focus_action.trigger()
        c.focus_dialog.primary.click()
        self.assertEqual(c.active_mode, "focus")
        c.local_now = lambda: main.datetime(2026, 11, 20, 0, 1)
        c.tick()
        self.assertEqual(c.active_mode, "sleep")
        self.assertTrue(c.pomodoro.running)

    def test_pause_hide_focus_and_lock_freeze_only_the_pets_animation(self):
        c = self.controller()
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            self.start_singing(c)
            clock.return_value = 102.
            c.toggle_pause()
            c.set_hidden(True)
            c.toggle_pause()
            clock.return_value = 110.
            self.assertEqual(c.activity_elapsed(), 2.)
            c.set_hidden(False)
            self.assertEqual(c.activity_elapsed(), 2.)
            clock.return_value = 112.
            with patch.object(main.native, "desktop_locked", return_value=True):
                c.tick()
                self.assertFalse(c.pet.isVisible())
                c.set_hidden(False)
                self.assertFalse(c.pet.isVisible())
            clock.return_value = 120.
            c.tick()
            self.assertEqual(c.activity_elapsed(), 4.)
            c.focus()
            self.assertFalse(c.pet.bubble.isVisible())
            self.assertEqual(c.active_mode, "sing")
            c.focus_dialog.primary.click()
            self.assertEqual(c.active_mode, "focus")
            clock.return_value += 10.
            c.tick()
            self.assertEqual(c.active_mode, "focus")
            c.focus_dialog.stop_button.click()
            self.assertEqual(c.active_mode, "sing")
            c.set_mode("sleep")
            self.assertEqual(c.activity_elapsed(), 0.)
            c.tick()
            self.playlist.start.assert_called_once()
            c.set_mode("normal")
            self.assertFalse(c.paused)

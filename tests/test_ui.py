"""UI integration checks with real Qt widgets and no external API traffic."""
import importlib.util
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QTransform
    from PySide6.QtWidgets import QApplication, QPushButton
    from PySide6.QtTest import QTest
    import chat_history
    import memory_journal
    from motion import Pose
    import main


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class UIIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        # 校验全局样式表可无错加载一次后即刻恢复空样式，避免 38 次无头 Panel 构造反复触发 Qt QSS 全树重排（省 ~3.4s）且不污染复用进程池中的后续测试
        cls._prev_stylesheet = cls.app.styleSheet()
        cls.app.setStyleSheet(main.STYLE)
        cls.app.setStyleSheet("")
        # 仅在类级加载一次只读静态图集模板；每个用例仍创建独立 PuppetRenderer 实例并重建全部可变状态
        cls._orig_rig_init = main.PuppetRenderer.__init__
        cls._rig_assets_dir = main.ASSETS.resolve()
        cls._rig_template = main.PuppetRenderer(main.ASSETS)

    @classmethod
    def tearDownClass(cls):
        cls.app.setStyleSheet(cls._prev_stylesheet)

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
        rig_self.last_image = main.QImage()
        rig_self._last_render_sig = None

    def setUp(self):
        # Keep all test writes within this deliverable, never in the real bot.
        self.temp = tempfile.TemporaryDirectory(prefix="miku-ui-test-", dir=Path(__file__).parent)
        self.native_patch = patch.object(main.native, "IS_WINDOWS", False)
        self.native_patch.start()
        self.rig_patch = patch.object(
            main.PuppetRenderer,
            "__init__",
            lambda rig_self, directory: self._fast_rig_init(rig_self, directory),
        )
        self.rig_patch.start()
        self.fsync_patch = patch("settings_store.os.fsync")
        self.fsync_patch.start()
        # 本测试集不测记忆手账落盘，跳过每个用例 tearDown 中阻塞 ~150ms 的后台 SQLite 初始化与刷盘
        self.journal_patch = patch.object(memory_journal.JournalTracker, "_flush", lambda _self: None)
        self.journal_patch.start()
        args = SimpleNamespace(data_dir=Path(self.temp.name), offline=True,
                               smoke_test=True, show_panel=False)
        self.controller = main.Controller(self.app, args, local_now=lambda: datetime(2026, 5, 19, 12))
        self.controller.tick_timer.stop()
        self.controller.pet.timer.stop()

    def tearDown(self):
        c = self.controller
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        windows = [c.pet.bubble, c.pet, c.panel, c.menu]
        for name in ("action_picker", "motion_preview"):
            window = getattr(c, name, None)
            if window is not None:
                windows.append(window)
        for widget in windows:
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.journal_patch.stop()
        self.fsync_patch.stop()
        self.rig_patch.stop()
        self.native_patch.stop()
        self.temp.cleanup()

    def _open_action_picker_button(self, action):
        # Activate the real top-level menu entry, then exercise an ordinary
        # button instead of relying on a nested native popup being visible.
        entries = self.controller.menu.actions()
        entry = next(item for item in entries if item.text() == "来个小动作")
        self.assertIsNone(entry.menu())
        entry.trigger()
        picker = self.controller.action_picker
        self.assertIsNotNone(picker)
        self.assertTrue(picker.isVisible())
        self.app.processEvents()
        return next(button for button in picker.findChildren(QPushButton)
                    if button.text() == main.ACTION_LABELS[action])

    def test_save_settings_with_disabled_break_and_quiet_hours(self):
        c = self.controller
        c.panel.break_time.setValue(0)
        c.panel.quiet.setChecked(False)
        c.panel.save()
        self.assertEqual(c.engine.settings["break_after_minutes"], 0)
        self.assertIsNone(c.engine.settings["quiet_hours"])
        self.assertEqual(c.store.settings["break_after_minutes"], 0)

    def test_confirmed_focus_duration_runs_with_dialog_closed_and_preserves_quiet(self):
        c = self.controller
        with patch.object(main.time, "monotonic", return_value=100.) as clock, \
                patch.object(c.tray, "showMessage") as notice:
            for previously_quiet in (False, True):
                with self.subTest(previously_quiet=previously_quiet):
                    if previously_quiet:
                        c.pause_action.trigger()
                    c.focus_action.trigger()
                    self.assertTrue(c.focus_dialog.isVisible())
                    self.assertEqual(c.active_mode, "normal")
                    c.focus_dialog.focus_minutes.setValue(7)
                    c.focus_dialog.primary.click()
                    c.focus_dialog.close()
                    self.assertEqual(c.active_mode, "focus")
                    self.assertEqual(c.pomodoro.remaining_seconds, 420)
                    clock.return_value += 419
                    c.tick()
                    self.assertEqual(c.pomodoro.remaining_seconds, 1)
                    notice.reset_mock()
                    clock.return_value += 1
                    c.tick()
                    c.tick()
                    self.assertTrue(c.pomodoro.waiting)
                    notice.assert_called_once()
                    c.focus_action.trigger()
                    c.focus_dialog.stop_button.click()
                    c.focus_dialog.close()
                    self.assertEqual(c.active_mode, "normal")
                    self.assertEqual(c.paused, previously_quiet)
                    self.assertEqual(c.pause_action.isChecked(), previously_quiet)

    def test_rain_waits_for_the_whole_manual_hug_including_its_soft_release(self):
        c, pet = self.controller, self.controller.pet
        c.ambience.season = "rain"
        now = pet.last_frame
        with patch.object(main.time, "monotonic", return_value=now) as clock, \
                patch.object(pet, "daily_frame", return_value=main.QImage()):
            def frame(dt=.02):
                clock.return_value += dt
                pet.animate()

            frame()
            self.assertGreater(c.ambience.umbrella,0)
            self.assertTrue(pet.perform_action("hug_fufu", manual=True, interrupt=True))
            for _ in range(5):
                frame()
                self.assertTrue(pet.motion.fufu_active)
                self.assertEqual(c.ambience.umbrella,0.)
            self.assertLess(pet.pose.fufu_grip,.01)
            for _ in range(25):
                frame(.05)
            self.assertGreater(pet.pose.fufu_grip,.8)
            pet.interrupt_fufu()
            self.assertTrue(pet.motion.fufu_active)
            nearly_released = False
            for _ in range(40):
                frame()
                if not pet.motion.fufu_active:
                    break
                self.assertEqual(c.ambience.umbrella,0.)
                nearly_released |= pet.pose.fufu_grip < .01 and pet.pose.action_mix < .05
            self.assertTrue(nearly_released)
            self.assertFalse(pet.motion.fufu_active)
            frame()
            self.assertGreater(c.ambience.umbrella,0.)

    def test_gift_waits_for_the_releasing_plush_and_a_manual_replay_owns_the_hands(self):
        c, pet = self.controller, self.controller.pet
        c.ambience.season = "snow"
        with patch.object(main.time,"monotonic",return_value=pet.last_frame) as clock, \
                patch.object(pet, "daily_frame", return_value=main.QImage()):
            self.assertTrue(c.play_pet_action("hug_fufu"))
            for _ in range(28):
                clock.return_value += .05
                pet.animate()
            self.assertGreater(pet.pose.fufu_show,.4)
            c.gift_menu.actions()[0].trigger()
            self.assertTrue(pet.comfort.waiting_for_hands)
            for _ in range(20):
                clock.return_value += .05
                pet.animate()
                self.assertEqual(c.ambience.umbrella,0.)
                if not pet.motion.fufu_active:
                    break
                self.assertTrue(pet.comfort.waiting_for_hands)
                self.assertIs(pet.comfort.renderer(pet.renderer),pet.renderer)
            self.assertFalse(pet.motion.fufu_active)
            self.assertFalse(pet.comfort.waiting_for_hands)
            clock.return_value += 1.
            pet.animate()
            self.assertEqual(pet.comfort.kind,"gift_candy")
            self.assertGreater(pet.pose.fufu_show,.7)
            self.assertIsNot(pet.comfort.renderer(pet.renderer),pet.renderer)
            self.assertTrue(c.play_pet_action("hug_fufu"))
            clock.return_value += .02
            pet.animate()
            self.assertIsNone(pet.comfort.kind)
            self.assertTrue(pet.motion.fufu_active)
            self.assertIs(pet.comfort.renderer(pet.renderer),pet.renderer)
            self.assertEqual(c.ambience.umbrella,0.)

    def test_unavailable_sky_or_edge_restarts_the_idle_wait_without_drawing(self):
        c, pet = self.controller, self.controller.pet
        now = main.time.monotonic()
        for sky,shown,unfold in (("rain","",False),("snow","",False),("","rain",False),("","",True)):
            with self.subTest(sky=sky,shown=shown,unfold=unfold):
                rng = Mock()
                rng.random.return_value = .10
                rng.uniform.return_value = 300.
                c.fufu_schedule = main.FufuEventSchedule(now,rng)
                c.ambience.season = pet.atmosphere = ""
                pet.peek_out = None
                for elapsed in range(60,480,60):
                    c.poll_fufu(now+elapsed)
                c.ambience.season,pet.atmosphere = sky,shown
                pet.peek_out = object() if unfold else None
                c.poll_fufu(now+480)
                c.ambience.season = pet.atmosphere = ""
                pet.peek_out = None
                c.poll_fufu(now+481)
                rng.random.assert_not_called()
                rng.uniform.assert_not_called()
                self.assertEqual(pet.pending_action,"none")

    def test_short_hand_conflict_keeps_the_current_fufu_draw_available(self):
        c, pet = self.controller, self.controller.pet
        now = main.time.monotonic()
        for item in ("gift_candy","hug_fufu","lowering_umbrella"):
            with self.subTest(item=item), patch.object(main.time,"monotonic",return_value=now) as clock:
                rng = Mock()
                rng.random.return_value = .10
                rng.uniform.return_value = 300.
                c.fufu_schedule = main.FufuEventSchedule(now,rng)
                for elapsed in range(60,480,60):
                    c.poll_fufu(now+elapsed)
                if item == "gift_candy":
                    clock.return_value = now+474.
                    self.assertTrue(pet.receive_comfort(item))
                    self.assertLess(pet.action_busy_until,now+480)
                elif item == "hug_fufu":
                    pet.pose = pet.motion.update(.02,action=item)
                    self.assertTrue(pet.motion.fufu_active)
                else:
                    c.ambience.umbrella = .2
                self.assertLess(pet.pose.action_mix,.03)
                clock.return_value = now+480.
                c.poll_fufu(clock.return_value)
                rng.random.assert_not_called()
                rng.uniform.assert_not_called()
                self.assertEqual(pet.pending_action,"none")
                # The gift's last frame, an interrupted preparation, or the
                # last bit of umbrella fabric clears before the next tick.
                pet.pose = pet.comfort.pose(pet.pose,clock.return_value)
                pet.interrupt_fufu(immediate=True)
                c.ambience.umbrella_pose("",.05,False)
                clock.return_value += 1.
                c.poll_fufu(clock.return_value)
                rng.random.assert_called_once_with()
                self.assertEqual(pet.pending_action,"hug_fufu")
                pet.interrupt_fufu(immediate=True)

    def test_focus_pause_preserves_reading_pose_and_real_lamp_changes_at_nineteen(self):
        c = self.controller
        with patch.object(main.time, "monotonic", return_value=100.) as clock:
            c.local_now = lambda: datetime(2026, 11, 19, 18, 59, 59)
            c.focus_action.trigger()
            c.focus_dialog.primary.click()
            clock.return_value += 11
            c.focus_dialog.primary.click()
            self.assertTrue(c.pomodoro.paused)
            c.pet.animate()
            before = c.pet.rendered
            self.assertFalse(before.isNull())
            self.assertFalse(c.pet.focus_lamp)
            remaining = c.pomodoro.remaining_seconds
            c.local_now = lambda: datetime(2026, 11, 19, 19)
            clock.return_value += 22
            c.pet.animate()
            self.assertTrue(c.pet.focus_lamp)
            self.assertNotEqual(before, c.pet.rendered)
            c.tick()
            self.assertEqual(c.pomodoro.remaining_seconds, remaining)
            c.focus_dialog.primary.click()
            self.assertTrue(c.pomodoro.running)
            c.mode_actions["normal"].trigger()
            self.assertEqual(c.pomodoro.phase, "idle")
            self.assertEqual(c.active_mode, "normal")

    def test_fufu_event_waits_for_direct_interaction_while_the_pc_is_in_use(self):
        c = self.controller
        start = 10000.
        rng = Mock()
        rng.random.return_value = .10
        rng.uniform.return_value = 300
        c.fufu_schedule = main.FufuEventSchedule(start, rng)
        c.engine.set_settings(proactive=False)
        with patch.object(main.time, "monotonic", return_value=start) as clock, \
                patch.object(main.native, "idle_seconds", return_value=1), \
                patch.object(c.bridge, "send") as send:
            c.open_chat()
            for elapsed in range(60, 421, 60):
                clock.return_value = start + elapsed
                c.tick()
            QTest.keyClicks(c.panel.input, "m")
            for elapsed in range(480, 900, 60):
                clock.return_value = start + elapsed
                c.tick()
                self.assertNotEqual(c.pet.pending_action, "hug_fufu")
            clock.return_value = start + 900
            c.tick()
            self.assertEqual(c.pet.pending_action, "hug_fufu")
            self.assertFalse(c.pet.pending_action_manual)
            self.assertEqual(c.desktop_snapshot()["recent_events"], [])
            with patch.object(c.pet.renderer, "render", return_value=c.pet.rendered):
                for _ in range(50):
                    clock.return_value += .05
                    c.pet.animate()
            self.assertEqual(c.desktop_snapshot()["recent_events"], [{"event": "hug_fufu", "minutes_ago": 0}])
            self.assertFalse(c.pet.bubble.isVisible())
            self.assertEqual(c.store.records, [])
            send.assert_not_called()
            rng.random.assert_called_once()

    def test_fufu_hands_control_back_on_touch_drag_and_mode_changes(self):
        c, pet = self.controller, self.controller.pet
        with patch.object(main.time, "monotonic", return_value=1000.), \
                patch.object(pet, "prepare_activity"):
            c.open_action_picker()
            action = next(button for button in c.action_picker.findChildren(QPushButton)
                          if button.text() == main.ACTION_LABELS["hug_fufu"])
            QTest.mouseClick(action, Qt.LeftButton)
            self.assertEqual(pet.pending_action, "hug_fufu")
            def reach_hold():
                pet.motion.update(.04, action=pet.pending_action)
                pet.pending_action = "none"
                for _ in range(85):
                    pet.pose = pet.motion.update(.05)
                self.assertGreater(pet.pose.fufu_nuzzle, .85)
            reach_hold()
            center = QPoint(pet.width() // 2, pet.height() * 3 // 5)
            QTest.mouseClick(pet, Qt.LeftButton, pos=center)
            self.assertNotIn(pet.pending_action, ("none", "hug_fufu"))
            self.assertIsNone(c.feedback_action)
            for _ in range(20):
                pet.pose = pet.motion.update(.05)
            self.assertEqual(pet.pose.fufu_show, 0)
            self.assertTrue(c.play_pet_action("hug_fufu"))
            reach_hold()
            QTest.mousePress(pet, Qt.LeftButton, pos=center)
            QTest.mouseMove(pet, center + QPoint(30, 8))
            self.assertTrue(pet.dragging)
            self.assertEqual(pet.pose.fufu_show, 0)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=center)
            self.assertTrue(c.play_pet_action("hug_fufu"))
            c.set_mode("sleep")
            self.assertFalse(pet.motion.fufu_active)
            self.assertEqual(pet.pending_action, "none")

    def test_greeting_memory_survives_reload_and_quick_restart_stays_silent(self):
        c = self.controller
        c.store.settings.update(startup_greeting="natural", voice=True)
        c.engine.set_settings(quiet_hours=None)
        now = datetime(2026, 11, 17, 14, 0)
        with patch.object(main, "datetime") as clock, \
                patch.object(c.pet.bubble, "say") as say, \
                patch.object(c.pet, "perform_action") as action, \
                patch.object(c.bridge, "send") as send, \
                patch.object(c, "play_voice") as play:
            clock.now.return_value = now
            c.greeting()
            say.assert_called_once()
            play.assert_called_once()
            text = say.call_args.args[0]
            self.assertLess(len(text), 40)
            restored = main.Store(c.store.root)
            self.assertEqual(restored.companion_state["last_greeting_text"], text)
            self.assertEqual(restored.companion_state["last_greeting_at"], now.isoformat(timespec="seconds"))
            self.assertEqual(restored.records, [])

            # Use newly loaded state, as a second launch would, instead of the
            # original in-memory dictionary that could mask a persistence bug.
            c.store = restored
            c.store.settings.update(startup_greeting="natural", voice=True)
            clock.now.return_value = now + timedelta(minutes=5)
            say.reset_mock()
            action.reset_mock()
            play.reset_mock()
            c.greeting()
            say.assert_not_called()
            action.assert_called_once_with("greet")
            send.assert_not_called()
            play.assert_not_called()

    def test_startup_modes_and_quiet_states_do_not_emit_unwanted_greetings(self):
        c = self.controller
        cases = (
            ("wave", 14, False, False, False, False, True),
            ("silent", 14, False, False, False, False, False),
            ("natural", 1, False, False, False, False, True),
            ("natural", 14, True, False, False, False, False),
            ("natural", 14, False, True, False, False, False),
            ("natural", 14, False, False, True, False, False),
            ("natural", 14, False, False, False, True, False),
        )
        c.engine.set_settings(quiet_hours=(0, 8))
        for mode, hour, paused, hidden, suppressed, panel_open, waves in cases:
            with self.subTest(mode=mode, hour=hour, paused=paused, hidden=hidden,
                              suppressed=suppressed, panel_open=panel_open):
                c.store.settings["startup_greeting"] = mode
                c.paused, c.manual_hidden, c.speech_suppressed = paused, hidden, suppressed
                c.panel.setVisible(panel_open)
                with patch.object(main, "datetime") as clock, \
                        patch.object(c.pet.bubble, "say") as say, \
                        patch.object(c.pet, "perform_action") as action, \
                        patch.object(c.bridge, "send") as send:
                    clock.now.return_value = datetime(2026, 11, 17, hour)
                    c.greeting()
                    say.assert_not_called()
                    send.assert_not_called()
                    self.assertEqual(action.call_count, int(waves))
                    self.assertFalse((c.store.root / "companion_state.json").exists())
        c.panel.hide()

    def test_startup_mode_setting_roundtrips_and_invalid_saved_value_recovers(self):
        c = self.controller
        for mode in ("silent", "wave", "natural"):
            with self.subTest(mode=mode):
                c.panel.startup_greeting.setCurrentIndex(c.panel.startup_greeting.findData(mode))
                c.panel.save()
                self.assertEqual(c.store.settings["startup_greeting"], mode)
                self.assertEqual(main.Store(c.store.root).settings["startup_greeting"], mode)
        c.store.settings["startup_greeting"] = {"unexpected": "value"}
        c.store.save_settings()
        self.assertEqual(main.Store(c.store.root).settings["startup_greeting"], "natural")

    def test_manual_action_menu_still_works_when_automatic_gestures_are_disabled(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(idle_gestures=False, gaze_follow=False, roam=False)
        pet.next_move = pet.next_pose = float("inf")
        pet.last_frame = 10000
        self.assertFalse(pet.perform_action("bow"))
        with patch.object(main.time, "monotonic") as clock, \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
            clock.return_value = 10000
            bow = self._open_action_picker_button("bow")
            QTest.mouseClick(bow, Qt.LeftButton)
            self.assertEqual(pet.pending_action, "bow")
            clock.return_value = 10000.02
            pet.animate()
            self.assertEqual(update.call_args.kwargs["action"], "bow")
            clock.return_value = 10000.04
            pet.animate()
            self.assertEqual(update.call_args.kwargs["action"], "none")
            self.assertEqual(list(pet.director.recent), ["bow"])

    def test_rapid_pet_click_cannot_restart_gesture_during_its_faint_first_frame(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(roam=False, gaze_follow=False)
        pet.next_move = pet.next_pose = float("inf")
        pet.last_frame = 10000
        point = QPoint(pet.width() // 2, pet.height() * 3 // 5)  # Kimono, outside the head.
        with patch.object(main.time, "monotonic") as clock, \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(pet.director, "choose", side_effect=["greet", "nod"]), \
                patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
            clock.return_value = 10000
            QTest.mouseClick(pet, Qt.LeftButton, pos=point)
            self.assertEqual(pet.pending_action, "greet")
            clock.return_value = 10000.016
            pet.animate()
            self.assertEqual(pet.pending_action, "none")
            self.assertLess(pet.pose.action_mix, .03)
            clock.return_value = 10000.02
            QTest.mouseClick(pet, Qt.LeftButton, pos=point)
            self.assertEqual(pet.pending_action, "none")
            clock.return_value = 10000.032
            pet.animate()
            self.assertEqual([call.kwargs["action"] for call in update.call_args_list], ["greet", "none"])
            self.assertEqual(list(pet.director.recent), ["greet"])

    def test_explicit_action_menu_replaces_pending_or_playing_automatic_gesture(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(roam=False, gaze_follow=False)
        pet.next_move = pet.next_pose = float("inf")
        with patch.object(main.time, "monotonic") as clock, \
                patch.object(main.native, "desktop_locked", return_value=False), \
                patch.object(main.native, "fullscreen_foreground", return_value=False), \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(c.bridge, "send") as send:
            for phase in ("pending", "playing"):
                with self.subTest(phase=phase):
                    clock.return_value = 10000
                    pet.motion = main.MotionEngine()
                    pet.pose = pet.motion.update(0)
                    pet.pending_action = "none"
                    pet.pending_action_manual = False
                    pet.action_busy_until = 0
                    pet.state = "sleepy"
                    self.assertTrue(pet.perform_action("yawn"))
                    if phase == "playing":
                        for frame in range(16):
                            pet.pose = pet.motion.update(.05, action="yawn" if frame == 0 else "none")
                        pet.pending_action = "none"
                        self.assertGreater(pet.pose.action_mix, .5)
                    clock.return_value = 10000.8
                    pet.last_frame = clock.return_value
                    with patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
                        hop = self._open_action_picker_button("hop")
                        QTest.mouseClick(hop, Qt.LeftButton)
                        pet.timer.stop()
                        self.assertEqual(pet.pending_action, "hop")
                        self.assertTrue(pet.pending_action_manual)
                        self.assertEqual(pet.state, "idle")
                        clock.return_value = 10000.816
                        pet.animate()
                        clock.return_value = 10000.832
                        pet.animate()
                        delivered = [call.kwargs.get("action") for call in update.call_args_list]
                        # A zero-dt re-arm is allowed; the requested action must
                        # still reach physics exactly once, never be discarded.
                        self.assertEqual(delivered.count("hop"), 1)
                        self.assertEqual(pet.pending_action, "none")
                        self.assertEqual(pet.state, "idle")
            send.assert_not_called()
            self.assertEqual(c.store.records, [])

    def test_explicit_action_request_respects_live_lock_and_fullscreen(self):
        c, pet = self.controller, self.controller.pet
        hop = self._open_action_picker_button("hop")
        with patch.object(c.bridge, "send") as send:
            for locked, fullscreen in ((True, False), (False, True)):
                with self.subTest(locked=locked, fullscreen=fullscreen), \
                        patch.object(main.native, "desktop_locked", return_value=locked), \
                        patch.object(main.native, "fullscreen_foreground", return_value=fullscreen):
                    pet.pending_action = "none"
                    pet.action_busy_until = 0
                    pet.pose = Pose()
                    c.speech_suppressed = False  # A fresh native check is needed.
                    QTest.mouseClick(hop, Qt.LeftButton)
                    self.assertEqual(pet.pending_action, "none")
            send.assert_not_called()

    def test_hidden_action_waits_for_actual_animation_before_reporting_completion(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(roam=False, gaze_follow=False, idle_gestures=False)
        nod = self._open_action_picker_button("nod")
        with patch.dict(main.MotionEngine.ACTION_DURATIONS, {"nod": 0.25}), \
                patch.object(main.native, "desktop_locked", return_value=False), \
                patch.object(main.native, "fullscreen_foreground", return_value=False), \
                patch.object(pet.renderer, "render", return_value=main.QImage()):
            QTest.mouseClick(nod, Qt.LeftButton)
            self.assertEqual(pet.pending_action, "nod")
            before = pet.motion.time
            c.set_hidden(True)
            self.assertFalse(pet.timer.isActive())
            # Let the real completion QTimer expire while no animation frame
            # can run. Wall-clock time alone must not claim this action played.
            wait_ms = round(1000*(main.MotionEngine.ACTION_DURATIONS["nod"]+.7))+250
            QTest.qWait(wait_ms)
            self.assertEqual(pet.motion.time, before)
            self.assertEqual(pet.pending_action, "nod")
            self.assertIn("已暂停", c.action_picker.status.text())
            self.assertNotIn("已完成", c.action_picker.status.text())
            self.assertTrue(c.action_feedback_timer.isActive())

            c.set_hidden(False)
            QTest.qWait(100)
            self.assertEqual(pet.pending_action, "none")
            self.assertGreater(pet.motion.time, before)
            self.assertNotIn("已完成", c.action_picker.status.text())
            # The running Qt frame timer now drives the actual motion to its
            # finish; the low-frequency feedback timer should then catch up.
            for _ in range(50):
                if c.feedback_action is None:
                    break
                QTest.qWait(100)
            self.assertIsNone(c.feedback_action)
            self.assertGreaterEqual(pet.motion.time-before,
                                    main.MotionEngine.ACTION_DURATIONS["nod"]+.7)
            self.assertIn("已完成", c.action_picker.status.text())
            self.assertEqual(c.panel.status.text(), c.action_picker.status.text())
            self.assertFalse(c.action_feedback_timer.isActive())
            pet.timer.stop()

    def test_offline_request_returns_to_ready_and_keeps_user_message(self):
        c = self.controller
        c.chat("桌面连接暂时不可用也要保留这句话")
        self.assertTrue(c.bridge.busy)
        self.assertFalse(c.bridge.send("chat", "不能重入"))
        QTest.qWait(90)
        self.assertFalse(c.bridge.busy)
        self.assertTrue(c.panel.send_button.isEnabled())
        self.assertEqual(len(c.store.records), 1)
        self.assertIn("连接", c.panel.status.text())

    def test_user_chat_cancels_proactive_and_ignores_its_late_callback(self):
        c = self.controller
        callbacks, delivered = [], []
        c.bridge.result.connect(delivered.append)
        with patch.object(main.QTimer, "singleShot", side_effect=lambda *args: callbacks.append(args[-1])):
            self.assertTrue(c.bridge.send("proactive", context={"event": "ambient"}))
            old_id = c.bridge.pending["id"]
            self.assertTrue(c.panel.send_button.isEnabled())
            c.panel.input.setText("先听我说这一句")
            c.panel.send()
            current_id = c.bridge.pending["id"]
            self.assertNotEqual(current_id, old_id)
            self.assertEqual(c.bridge.pending["kind"], "chat")
            self.assertFalse(c.panel.send_button.isEnabled())
            self.assertEqual(len(callbacks), 2)
            callbacks[0]()  # Original offline proactive completion arrives late.
            self.assertTrue(c.bridge.busy)
            self.assertEqual(c.bridge.pending["id"], current_id)
            self.assertEqual(delivered, [])
            callbacks[1]()
            self.assertFalse(c.bridge.busy)
            self.assertEqual(len(delivered), 1)
            self.assertEqual(delivered[0]["id"], current_id)
            self.assertEqual(delivered[0]["kind"], "chat")
            self.assertTrue(c.panel.send_button.isEnabled())
            self.assertEqual(c.store.records[-1]["text"], "先听我说这一句")

    def test_long_reply_has_bounded_bubble_and_unabridged_transcript(self):
        c = self.controller
        text = "这是需要完整保留的长回复。" * 70 + "最后一句也没有丢失。"
        c.reply({"kind": "chat", "ok": True, "text": text})
        self.assertLessEqual(len(c.pet.bubble.label.text()), 160)
        self.assertLess(len(c.pet.bubble.label.text()), len(text))
        self.assertEqual(c.store.records[-1]["text"], text)
        self.assertIn(text, c.panel.transcript.toPlainText())

    def _prepare_locomotion(self, target=700.0):
        c, pet = self.controller, self.controller.pet
        c.paused = False
        c.manual_hidden = False
        c.last_idle = 0
        c.panel.hide()
        pet.bubble.hide()
        pet.ambient_suppressed = False
        pet.dragging = False
        pet.move(100, 100)
        pet.world_x = 100.0
        pet.velocity = 32.0
        pet.target_x = target
        pet.until = 0.0
        pet.next_move = pet.next_pose = float("inf")
        pet.last_frame = 10000.0
        return pet

    def test_float_locomotion_covers_32_pixels_per_second_at_different_fps(self):
        pet = self.controller.pet
        results = []
        with patch.object(pet, "area", return_value=QRect(0, 0, 2000, 1000)), \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(main.time, "monotonic") as clock:
            for fps in (30, 60, 144):
                self._prepare_locomotion()
                for frame in range(fps):
                    clock.return_value = 10000.0 + (frame + 1) / fps
                    pet.animate()
                results.append(pet.world_x)
                self.assertAlmostEqual(pet.velocity, 32.0, places=8)
                self.assertEqual(pet.x(), 132)
        for position in results:
            self.assertAlmostEqual(position, 132.0, places=7)

    def test_walk_eases_to_target_without_overshoot_and_pause_decelerates(self):
        c, pet = self.controller, self.controller.pet
        with patch.object(pet, "area", return_value=QRect(0, 0, 2000, 1000)), \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(main.time, "monotonic") as clock:
            self._prepare_locomotion(target=125.0)
            speeds, positions = [], []
            for frame in range(120):
                clock.return_value = 10000.0 + (frame + 1) / 60
                pet.animate()
                speeds.append(pet.velocity)
                positions.append(pet.world_x)
            self.assertEqual(pet.world_x, 125.0)
            self.assertEqual(pet.velocity, 0.0)
            self.assertTrue(all(a <= b <= 125.0 for a, b in zip(positions, positions[1:])))
            self.assertGreater(sum(0 < value < 32 for value in speeds), 3)
            self._prepare_locomotion()
            c.paused = True
            clock.return_value = 10000.0 + 1 / 60
            pet.animate()
            self.assertIsNone(pet.target_x)
            self.assertTrue(0 < pet.velocity < 32)
            for frame in range(1, 40):
                clock.return_value = 10000.0 + (frame + 1) / 60
                pet.animate()
            self.assertEqual(pet.velocity, 0.0)
            self.assertLessEqual(pet.world_x - 100.0, 6.5)

    def test_explicit_action_preserves_subpixel_position_then_brakes_walking_smoothly(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(gaze_follow=False, idle_gestures=False)
        with patch.object(pet, "area", return_value=QRect(0, 0, 2000, 1000)), \
                patch.object(main.native, "desktop_locked", return_value=False), \
                patch.object(main.native, "fullscreen_foreground", return_value=False), \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(main.time, "monotonic") as clock:
            clock.return_value = 10000
            self._prepare_locomotion()
            pet.world_x = 100.375
            bow = self._open_action_picker_button("bow")
            QTest.mouseClick(bow, Qt.LeftButton)
            self.assertEqual(pet.pending_action, "bow")
            self.assertEqual(pet.world_x, 100.375)
            self.assertEqual(pet.velocity, 32.0)
            self.assertIsNone(pet.target_x)
            clock.return_value = 10000 + 1/60
            pet.animate()
            self.assertTrue(0 < pet.velocity < 32)
            self.assertGreater(pet.world_x, 100.375)
            for frame in range(2, 61):
                clock.return_value = 10000 + frame/60
                pet.animate()
            self.assertEqual(pet.velocity, 0)
            self.assertTrue(5 < pet.world_x-100.375 < 6.5)

            # Real boundary correction still synchronizes the window and the
            # motion origin; only an already valid position keeps its fraction.
            pet.move(-5, 100)
            pet.world_x, pet.velocity, pet.target_x = -5.25, 12.0, 500
            pet.keep_on_screen()
            self.assertEqual((pet.x(), pet.world_x, pet.velocity), (0, 0.0, 0.0))
            self.assertIsNone(pet.target_x)

    def test_mouse_hold_stops_translation_and_gait_without_restoring_old_velocity(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(gaze_follow=False, idle_gestures=False, roam=False)
        with patch.object(pet, "area", return_value=QRect(0, 0, 2000, 1000)), \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(pet.motion, "update", wraps=pet.motion.update) as update, \
                patch.object(main.time, "monotonic") as clock:
            clock.return_value = 10000
            self._prepare_locomotion()
            pet.world_x = 100.375
            point = QPoint(pet.width() // 2, pet.height() * 3 // 5)
            QTest.mousePress(pet, Qt.LeftButton, pos=point)
            self.assertEqual(pet.velocity, 0)
            for frame in range(1, 25):
                clock.return_value = 10000 + frame/60
                pet.animate()
            self.assertEqual(pet.world_x, 100.375)
            self.assertTrue(all(call.kwargs["locomotion_speed"] == 0 for call in update.call_args_list))
            QTest.mouseRelease(pet, Qt.LeftButton, pos=point)
            self.assertNotEqual(pet.pending_action, "none")
            clock.return_value = 10000 + 25/60
            pet.animate()
            self.assertEqual(pet.world_x, 100.375)
            self.assertEqual(pet.velocity, 0)
            self.assertEqual(update.call_args.kwargs["locomotion_speed"], 0)

    def test_wrist_and_sleeve_tails_keep_fast_frames_until_settled(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(roam=False, gaze_follow=False)
        pet.until = pet.next_move = pet.next_pose = float("inf")
        pet.last_frame = 10000
        base = Pose()
        with patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(main.time, "monotonic") as clock:
            clock.return_value = 10000
            for channel in ("wrist_l", "wrist_r", "cloth_l", "cloth_r"):
                with self.subTest(channel=channel):
                    tail = SimpleNamespace(**{name: getattr(base, name) for name in base.__dataclass_fields__})
                    setattr(tail, channel, .06)
                    pet.pose = base
                    pet.timer.setInterval(33)
                    with patch.object(pet.motion, "update", return_value=tail):
                        clock.return_value += .016
                        pet.animate()
                        self.assertEqual(pet.timer.interval(), 16)
                    with patch.object(pet.motion, "update", return_value=base):
                        clock.return_value += .016
                        pet.animate()
                        self.assertEqual(pet.timer.interval(), 16)
                        clock.return_value += .016
                        pet.animate()
                        self.assertEqual(pet.timer.interval(), 33)

    def test_fanning_keeps_fast_frames_when_the_body_is_still(self):
        c, pet = self.controller, self.controller.pet
        c.store.settings.update(roam=False, gaze_follow=False)
        pet.until = pet.next_move = pet.next_pose = float("inf")
        pet.action_busy_until = pet.last_frame = 0.
        pet.pending_action = "none"
        pet.pose = Pose()
        with patch.object(c.ambience, "effect", return_value="heat"), \
                patch.object(pet.motion, "update", return_value=Pose()), \
                patch.object(pet, "daily_frame", return_value=main.QImage()):
            pet.timer.setInterval(33)
            pet.animate()
            self.assertGreater(pet.hand_fan.lift, 0.)
            self.assertEqual(pet.timer.interval(), 16)

    def test_cuddle_frame_reaches_the_visible_widget_before_the_next_tick(self):
        pet = self.controller.pet
        self.app.processEvents()
        self.assertTrue(pet.perform_action("hug_fufu", manual=True))
        with patch.object(main.time, "monotonic", return_value=pet.last_frame + .025), \
                patch.object(pet, "paintEvent", wraps=pet.paintEvent) as paint:
            pet.animate()
            self.assertTrue(pet.motion.fufu_active)
            paint.assert_called_once()
            self.assertFalse(pet.rendered.isNull())

    def test_renderer_timer_stops_when_hidden_and_restarts_on_show(self):
        c, pet = self.controller, self.controller.pet
        pet.timer.start(16)
        self.assertTrue(pet.timer.isActive())
        with patch.object(pet.renderer, "render", return_value=main.QImage()) as render:
            c.set_hidden(True)
            self.assertFalse(pet.timer.isActive())
            QTest.qWait(70)
            render.assert_not_called()
            c.set_hidden(False)
            self.assertTrue(pet.timer.isActive())
            with patch.object(main.native, "fullscreen_foreground", return_value=True), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.tick()
                self.assertFalse(pet.timer.isActive())
                self.assertFalse(pet.isVisible())
            with patch.object(main.native, "fullscreen_foreground", return_value=False), \
                    patch.object(main.native, "desktop_locked", return_value=False):
                c.tick()
                self.assertTrue(pet.timer.isActive())
                self.assertTrue(pet.isVisible())
        pet.timer.stop()

    def test_saved_motion_toggles_block_queued_idle_gestures_and_cursor_attention(self):
        c, pet = self.controller, self.controller.pet
        pet.state = "idle"
        pet.set_pose("happy")
        self.assertEqual(pet.pending_action, "greet")
        c.panel.gaze_follow.setChecked(False)
        c.panel.idle_gestures.setChecked(False)
        c.panel.roam.setChecked(False)
        c.panel.save()
        restored = main.Store(c.store.root)
        self.assertFalse(restored.settings["gaze_follow"])
        self.assertFalse(restored.settings["idle_gestures"])
        c.panel.hide()
        pet.bubble.hide()
        pet.state = "idle"
        pet.until = 0
        pet.next_pose = 0  # Exercise automatic pose selection after toggles saved.
        pet.next_move = float("inf")
        pet.look_until = pet.look_rest_until = 0
        pet.previous_cursor = main.QPoint(0, 0)
        pet.last_frame = 10000
        cursor = pet.mapToGlobal(main.QPoint(pet.width() // 2 + 100, 100))
        with patch.object(main.time, "monotonic", return_value=10000.02), \
                patch.object(main.QCursor, "pos", return_value=cursor), \
                patch.object(pet.renderer, "render", return_value=main.QImage()), \
                patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
            pet.animate()
        self.assertEqual(update.call_args.kwargs["action"], "none")
        self.assertEqual(update.call_args.kwargs["gaze"], (0.0, 0.0))
        self.assertEqual(pet.look_until, 0)

    def test_state_action_is_delivered_once_and_landing_keeps_active_frame_rate(self):
        c, pet = self.controller, self.controller.pet
        c.panel.hide()
        pet.bubble.hide()
        c.store.settings["roam"] = False
        c.store.settings["gaze_follow"] = False
        pet.velocity = 0
        pet.target_x = None
        pet.next_pose = pet.next_move = float("inf")
        pet.last_frame = 10000
        pet.state = "idle"
        with patch.object(main.time, "monotonic") as clock, \
                patch.object(pet.renderer, "render", return_value=main.QImage()):
            clock.return_value = 10000
            pet.set_pose("happy", duration=5)
            with patch.object(pet.motion, "update", wraps=pet.motion.update) as update:
                clock.return_value = 10000.004  # Less than one 120Hz physics step.
                pet.animate()
                clock.return_value = 10000.016
                pet.animate()
                self.assertEqual([call.kwargs["action"] for call in update.call_args_list], ["greet", "none"])
                self.assertEqual(pet.pending_action, "none")
            pet.pose = Pose(walk_mix=.01)
            landing = replace(pet.pose, left_foot_x=.5, left_foot_y=-.4)
            pet.timer.setInterval(33)
            with patch.object(pet.motion, "update", return_value=landing):
                clock.return_value = 10000.032
                pet.animate()
            self.assertEqual(pet.timer.interval(), 16)
            with patch.object(pet.motion, "update", return_value=landing):
                clock.return_value = 10000.048
                pet.animate()
            self.assertEqual(pet.timer.interval(), 33)

    def test_hide_while_voice_in_flight_does_not_play_late_audio(self):
        c = self.controller
        c.store.settings["voice"] = True
        c.set_hidden(True)
        with patch.object(c, "play_voice") as play:
            c.reply({"kind": "voice", "ok": True, "audio_path": "unused.mp3"})
            play.assert_not_called()

    def test_disabling_proactive_suppresses_already_pending_reply(self):
        c = self.controller
        c.store.settings["proactive"] = False
        c.store.settings["voice"] = True
        c.engine.set_settings(proactive=False)
        with patch.object(c.pet.bubble, "say") as say, patch.object(c.bridge, "send") as send:
            c.reply({"kind": "proactive", "ok": True, "text": "一个较晚到达的主动消息"})
            QTest.qWait(80)
            say.assert_not_called()
            send.assert_not_called()

    def test_transcript_treats_model_html_as_literal_text(self):
        c = self.controller
        text = '<img src="https://example.invalid/track"> <b>literal</b>'
        c.store.append("assistant", text)
        c.panel.redraw()
        self.assertIn(text, c.panel.transcript.toPlainText())

    def test_recent_messages_and_archive_button_share_one_history(self):
        c = self.controller

        def _fast_sqlite(conn, *, readonly=False):
            if not readonly:
                conn.execute("PRAGMA synchronous=OFF")

        with patch.object(chat_history, "_configure_sqlite", _fast_sqlite):
            for i in range(31):
                c.store.append("user", f"【消息 {i}】")
            c.panel.redraw()
            c.open_chat()
            c.panel.archive_button.click()
            archive = c.panel.archive_dialog
            self.assertTrue(archive.isVisible())
            self.assertNotIn("【消息 0】", c.panel.transcript.toPlainText())
            self.assertIn("【消息 30】", c.panel.transcript.toPlainText())
            self.assertIn("【消息 0】", archive.transcript.toPlainText())
            self.assertNotIn("【消息 1】", archive.transcript.toPlainText())
            archive.close()
            c.reply({"kind": "chat", "ok": True, "text": "新回复"})
            c.panel.archive_button.click()
            self.assertIn("【消息 1】", archive.transcript.toPlainText())
            self.assertIn("新回复", c.panel.transcript.toPlainText())
            self.assertEqual(len(c.store.records), 30)

    def test_failed_transcript_write_keeps_draft_for_retry(self):
        c = self.controller
        c.panel.input.setText("等存好再发")
        with patch.object(c.store.chat_history, "append", side_effect=OSError), patch.object(c.bridge, "send") as send:
            c.panel.send()
        self.assertEqual(c.panel.input.text(), "等存好再发")
        send.assert_not_called()
        self.assertIn("写入失败", c.panel.chat_hint.text())

    def test_store_recovers_from_valid_json_with_wrong_types(self):
        root = Path(self.temp.name) / "malformed-store"
        root.mkdir()
        settings = {
            "size": "not a number", "volume": None, "interval_min": {},
            "interval_max": -50, "break_after_minutes": -10,
            "proactive": "false", "voice": [True], "quiet_hours": [0, 99],
            "position": ["left", "bottom"], "bot_root": 1234,
        }
        (root / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        (root / "conversation.json").write_text(
            json.dumps([None, 3, "invalid", {"text": 9}, {"role": "user", "text": "保留正常记录"}]),
            encoding="utf-8",
        )
        store = main.Store(root)
        main.BehaviorEngine(main.behavior_settings(store.settings))
        self.assertEqual(store.settings["size"], main.DEFAULTS["size"])
        self.assertEqual(store.settings["bot_root"], main.DEFAULTS["bot_root"])
        self.assertEqual(store.settings["break_after_minutes"], 0)
        self.assertNotIn("position", store.settings)
        self.assertIsInstance(store.settings["voice"], bool)
        self.assertEqual(store.records, [{"role": "user", "text": "保留正常记录"}])
        (root / "settings.json").write_text("[]", encoding="utf-8")
        (root / "conversation.json").write_text("{}", encoding="utf-8")
        recovered = main.Store(root)
        self.assertEqual(recovered.settings, main.DEFAULTS)
        self.assertEqual(recovered.records, [])

    def test_proactive_reply_and_audio_are_silent_after_quiet_or_away_transition(self):
        c = self.controller
        c.store.settings["voice"] = True
        c.voice_origin = "proactive"
        for state in ("quiet", "away"):
            with self.subTest(state=state):
                c.last_idle = 900 if state == "away" else 0
                c.engine.set_settings(quiet_hours=(0, 8) if state == "quiet" else None)
                with patch.object(main, "datetime") as clock, \
                        patch.object(c.pet.bubble, "say") as say, \
                        patch.object(c.bridge, "send") as send, \
                        patch.object(c, "play_voice") as play:
                    clock.now.return_value.hour = 1
                    clock.now.return_value.isoformat.return_value = "2026-11-07T01:00:00"
                    c.reply({"kind": "proactive", "ok": True, "text": "迟到的主动回复"})
                    c.reply({"kind": "voice", "ok": True, "audio_path": "unused.mp3"})
                    QTest.qWait(80)
                    say.assert_not_called()
                    send.assert_not_called()
                    play.assert_not_called()


    def test_check_connection_validates_settings_and_probes_new_path_without_chat(self):
        c = self.controller
        p = c.panel
        p.local_weather.setChecked(True)
        p.weather_place.setText("")
        with patch.object(c.bridge, "send", return_value=True) as send:
            p.reconnect_button.click()
            send.assert_not_called()
            p.local_weather.setChecked(False)
            p.bot_path.setText(str(c.store.root / "other-bot"))
            p.reconnect_button.click()
            send.assert_called_once_with("probe")
        with patch.object(c.bridge, "pending", {"kind": "probe"}):
            p.busy(True)
            self.assertFalse(p.reconnect_button.isEnabled())
            self.assertEqual(p.send_button.text(), "发送")
        p.busy(False)
        self.assertTrue(p.reconnect_button.isEnabled())
        records = list(c.store.records)
        with patch.object(c.delivery, "start") as delivery:
            c.reply({"kind": "probe", "ok": True, "model": "test-model"})
            self.assertIn("test-model", p.status.text())
            c.reply({"kind": "probe", "ok": False, "error": "测试连接失败"})
            self.assertEqual(p.status.text(), "测试连接失败")
            delivery.assert_not_called()
            self.assertEqual(c.store.records, records)


if __name__ == "__main__":
    unittest.main()


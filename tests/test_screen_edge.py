import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import main
import screen_edge as edge


class ScreenGeometryTests(unittest.TestCase):
    @staticmethod
    def display(x, y, w, h, ratio=1):
        return SimpleNamespace(geometry=lambda: QRect(x, y, w, h), devicePixelRatio=lambda: ratio)

    def test_partial_stacked_mixed_dpi_seam_top_taskbar_and_corners(self):
        lower = self.display(-400, 0, 1200, 800, 1.5)
        above = self.display(-800, -900, 880, 720, 1.25)
        top_bar = QRect(-400, 0, 1200, 48)
        near = QPoint(220, -90)
        with patch.object(main.native, "IS_WINDOWS", True):
            self.assertFalse(edge.exposed_top(lower, [above, lower], 10))
            self.assertTrue(edge.exposed_top(lower, [above, lower], 400))
            def zone(x, y):
                return edge.release_zone(lower, [above, lower], QPoint(x, y), near, 270, top_bar)
            self.assertIsNone(zone(10, 0))
            self.assertIsNone(zone(10, 48))
            self.assertEqual(zone(400, 1), "swing")
            self.assertEqual(zone(400, 48), "swing")
            self.assertIsNone(zone(400, 160))
            self.assertEqual(zone(lower.geometry().right(), 1), "right")
            self.assertEqual(zone(lower.geometry().left(), 1), "left")
            for x in (-650, 1000):
                pos = edge.dock_target("swing", lower.geometry(), lower.geometry(), QPoint(x, 3), 270, top_bar)
                frame = QRect(pos.x(), pos.y(), 270, 284)
                self.assertEqual(pos.y(), top_bar.bottom()+1)
                self.assertTrue(lower.geometry().contains(frame))
                self.assertFalse(frame.intersects(top_bar))
        small = self.display(0, 0, 300, 240)
        self.assertIsNone(edge.release_zone(small, [small], QPoint(135, 0), QPoint(0, -80), 270, QRect()))
        lower = self.display(0, 0, 960, 720)
        shelf = self.display(70, -700, 895, 700)
        # The pointer fits this 70px shelf, but the rider's clamped hanger
        # would wind up under the adjacent monitor. Don't briefly attach.
        self.assertIsNone(edge.release_zone(lower, [lower, shelf], QPoint(45, 1), QPoint(-90, -80), 270, QRect()))

    def test_grabbed_torso_can_use_its_crown_unless_detaching_or_crossing_a_seam(self):
        screen = self.display(0, 0, 1200, 800)
        above = self.display(0, -900, 600, 900)
        displays = [screen, above]
        def zone(pointer_x, center_x, crown_y, *, detached=False, bar=QRect()):
            size = 270
            top = crown_y - 5 - round(size*8/512)
            return edge.release_zone(screen, displays, QPoint(pointer_x, top+150),
                                     QPoint(center_x-size//2, top), size, bar, pointer_only=detached)
        self.assertEqual(zone(540, 640, 10), "swing")
        self.assertIsNone(zone(640, 540, 10))
        self.assertIsNone(zone(540, 640, 10, detached=True))
        self.assertIsNone(zone(740, 740, 22))
        self.assertEqual(zone(740, 740, 52, bar=QRect(0, 0, 1200, 45)), "swing")

    def test_negative_origin_mixed_dpi_seam_and_lower_taskbar(self):
        left = self.display(-1920, 0, 1280, 720, 1.5)
        right = self.display(0, 0, 1536, 864)
        with patch.object(main.native, "IS_WINDOWS", True):
            self.assertFalse(edge.exposed_side(left, [left, right], "right", 200))
            self.assertTrue(edge.exposed_side(left, [left, right], "left", 200))
            self.assertTrue(edge.exposed_side(left, [left, right], "right", 699))
        screen = right.geometry()
        bar = QRect(0, 816, 1536, 48)
        pointer, pos = QPoint(640, 810), QPoint(510, 630)
        self.assertEqual(edge.release_zone(right, [right], pointer, pos, 270, bar), "sit")
        self.assertIsNone(edge.release_zone(right, [right], pointer, pos, 270, QRect()))
        self.assertIsNone(edge.release_zone(right, [right], QPoint(640, 510), QPoint(510, 370), 270, bar))
        # The screen can also be approached with the feet, holding the head.
        pos = QPoint(510, 555)
        self.assertEqual(edge.release_zone(right, [right], QPoint(645, 620), pos, 270, bar), "sit")
        for kind, pointer in (("left", QPoint(2, 350)), ("right", QPoint(1534, 350))):
            self.assertEqual(edge.release_zone(right, [right], pointer, pos, 270, bar), kind)
            self.assertTrue(screen.contains(edge.dock_target(kind, screen, screen, pos, 270, bar)))


class EdgeMouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.ctrl = main.Controller(self.app, SimpleNamespace(data_dir=Path(temp), offline=True,
                                      smoke_test=True, show_panel=False),
                                    local_now=lambda: main.datetime(2026, 5, 19, 12))
        self.pet = self.ctrl.pet
        self.ctrl.tick_timer.stop()
        self.pet.timer.stop()
        self.screen = self.app.primaryScreen().geometry()
        self.bar = QRect(self.screen.x(), self.screen.bottom()-39, self.screen.width(), 40)
        self.enterContext(patch.object(edge, "taskbar_rect", return_value=self.bar))
        self.addCleanup(self.dispose)

    def dispose(self):
        self.ctrl.shutdown()
        self.app.removeNativeEventFilter(self.ctrl.hotkey)
        for w in (self.pet.bubble, self.pet, self.ctrl.panel, self.ctrl.menu):
            if w is not None:
                w.hide()
                w.deleteLater()
        self.ctrl.deleteLater()
        self.app.processEvents()

    def drag(self, local, destination):
        pet = self.pet
        QTest.mousePress(pet, Qt.LeftButton, pos=local)
        for event, button, buttons in ((QEvent.MouseMove, Qt.NoButton, Qt.LeftButton),
                                       (QEvent.MouseButtonRelease, Qt.LeftButton, Qt.NoButton)):
            self.app.sendEvent(pet, QMouseEvent(event, QPointF(pet.mapFromGlobal(destination)),
                                                QPointF(destination), button, buttons, Qt.NoModifier))

    def settle(self):
        self.pet.edge.since = time.monotonic()-1.4
        self.pet.animate()

    def grab_swing_face(self, min_standing_y=0):
        pet = self.pet
        anchor = pet.bubble_head_anchor()
        for y in range(max(1, anchor.y()), min(pet.height(), anchor.y()+pet.width()//2), 4):
            for x in range(max(1, anchor.x()-pet.width()//4), min(pet.width(), anchor.x()+pet.width()//4), 4):
                point = QPoint(x, y)
                if pet.renderer.hit_test(pet.rendered, x, y):
                    standing = pet.edge_contact(point)
                    if standing.y() >= min_standing_y and pet.renderer.head_hit(pet.width(), pet.pose, standing.x(), standing.y()):
                        return point
        self.fail("No opaque and draggable head pixel in the swing")

    def test_holding_waist_rest_crown_on_ledge_then_drag_down_without_resticking(self):
        pet = self.pet
        grip = QPoint(pet.width()//2+20, round(.60*pet.width()))
        destination = QPoint(self.screen.center().x(), self.screen.top()+grip.y()-8)
        self.assertGreater(destination.y(), self.screen.top()+90)
        self.drag(grip, destination)
        self.assertEqual(pet.edge.kind, "swing")
        self.assertEqual(pet.x()+pet.width()//2, destination.x()-20)
        self.settle()
        contact = self.grab_swing_face(min_standing_y=55)
        standing = pet.edge_contact(contact).toPoint()
        destination = QPoint(self.screen.center().x()+50, self.screen.top()+standing.y()+3)
        self.drag(contact, destination)
        self.assertIsNone(pet.edge)
        self.assertEqual(pet.y(), self.screen.top()+3)

    def test_drag_to_swing_at_top_then_carry_back_and_dock_on_other_edges(self):
        c, pet = self.ctrl, self.pet
        top = QPoint(self.screen.center().x(), self.screen.top()+1)
        home = self.screen.center()
        for target, expected in ((home, None), (QPoint(self.screen.left(), home.y()), "left"),
                                 (QPoint(self.screen.right(), home.y()), "right"),
                                 (QPoint(self.bar.center().x(), self.bar.top()), "sit")):
            pet.reset_position()
            self.drag(QPoint(pet.width()//2, pet.width()//4), top)
            self.assertEqual(pet.edge.kind, "swing")
            self.assertEqual(pet.y(), self.screen.top())
            self.assertTrue(self.screen.contains(pet.geometry()))
            self.assertIsNone(pet.target_x)
            self.settle()
            self.assertFalse(pet.rendered.isNull())
            self.assertEqual(c.store.settings["position"], [pet.x(), pet.y()])
            grab = self.grab_swing_face()
            normal = pet.edge_contact(grab).toPoint()
            self.drag(grab, target)
            self.assertEqual(pet.edge.kind if pet.edge else None, expected)
            self.assertIsNone(pet.peek_out)
            self.assertIsNone(pet.swing_stage)
            if expected is None:
                self.assertEqual(pet.mapToGlobal(normal), target)

    def test_swing_freezes_and_resizes_releases_for_other_modes_and_gifts(self):
        c, pet = self.ctrl, self.pet
        top = QPoint(self.screen.center().x(), self.screen.top()+1)
        def attach():
            pet.reset_position()
            self.drag(QPoint(pet.width()//2, pet.width()//4), top)
            self.assertEqual(pet.edge.kind, "swing")
            self.settle()
        attach()
        dock = pet.edge
        center = pet.x()+pet.width()//2
        pet.set_size(320)
        self.assertIs(pet.edge, dock)
        self.assertEqual(pet.x()+pet.width()//2, center)
        self.assertEqual(pet.y(), self.screen.top())
        with patch.object(main.time, "monotonic", return_value=time.monotonic()) as clock:
            for i in range(8):
                clock.return_value += .033
                pet.animate()
            age = dock.painted_age
            c.toggle_pause()
            c.ambience.season = "rain"
            clock.return_value += 70
            pet.animate()
            self.assertEqual(dock.painted_age, age)
            self.assertFalse(pet.weather_visible())
            self.assertEqual(c.ambience.umbrella, 0.)
            c.toggle_pause()
            with patch.object(main.native, "desktop_locked", return_value=True):
                c.tick()
                clock.return_value += 80
                pet.animate()
                self.assertEqual(dock.painted_age, age)
                self.assertFalse(pet.isVisible())
            c.tick()
            clock.return_value += .03
            pet.animate()
            self.assertGreater(dock.painted_age, age)
        c.pomodoro.start()
        self.assertEqual(c.active_mode, "focus")
        self.assertIsNone(pet.edge)
        self.assertIsNone(pet.swing_stage)
        self.assertFalse(pet.dock_at_release(top, time.monotonic()))
        c.pomodoro.stop()
        attach()
        self.assertTrue(pet.receive_comfort("gift_candy"))
        self.assertIsNone(pet.edge)
        self.assertIsNone(pet.swing_stage)

    def test_swing_rider_accepts_headpat_and_chat_then_yields_to_qq_playback(self):
        c, pet = self.ctrl, self.pet
        top = QPoint(self.screen.center().x(), self.screen.top())
        self.drag(QPoint(pet.width()//2, pet.width()//4), top)
        self.settle()
        dock = pet.edge
        head = self.grab_swing_face(min_standing_y=50)
        with patch.object(main.time, "monotonic", return_value=time.monotonic()) as clock:
            QTest.mouseClick(pet, Qt.LeftButton, pos=head)
            pet.finish_head_taps()
            for _ in range(30):
                clock.return_value += .033
                pet.animate()
            self.assertIs(pet.edge, dock)
            self.assertGreater(pet.pose.touch_smile, .45)
        c.open_chat()
        self.assertTrue(c.panel.isVisible())
        self.assertIs(pet.edge, dock)
        c.qq_playback_changed("playing")
        self.assertEqual(c.active_mode, "sing")
        self.assertIsNone(pet.edge)
        self.assertIsNone(pet.swing_stage)
        self.assertFalse(pet.dock_at_release(top, time.monotonic()))
        c.set_mode("sleep")
        self.assertFalse(pet.dock_at_release(top, time.monotonic()))

    def test_both_sides_retain_one_hit_target_and_drag_out(self):
        pet = self.pet
        normal_head = QPoint(pet.width()//2, round(pet.width()*.28))
        for side, x in (("left", self.screen.left()+1), ("right", self.screen.right()-1)):
            self.drag(normal_head, QPoint(x, self.screen.center().y()))
            self.assertEqual(pet.edge.kind, side)
            self.settle()
            self.assertEqual(pet.pos(), pet.edge.target)
            # Find an actual opaque face pixel in the visible sliver, as Windows
            # would for WM_NCHITTEST, rather than dragging its transparent padding.
            points = (QPoint(xx, yy) for yy in range(35, pet.height()//2, 5)
                      for xx in range(0, pet.width(), 4))
            contact = next(pt for pt in points if pet.renderer.hit_test(pet.rendered, pt.x(), pt.y())
                           and (lambda u: pet.renderer.head_hit(pet.width(), pet.pose, u.x(), u.y()))(pet.edge_contact(pt)))
            self.assertTrue(contact.x() < pet.width()*.35 if side == "left" else contact.x() > pet.width()*.65)
            pet.bubble.say("这里")
            self.assertAlmostEqual(pet.bubble.x()+pet.bubble._tail_x, pet.x()+pet.bubble_head_anchor().x(), delta=1)
            pet.bubble.hide()
            self.drag(contact, self.screen.center())
            self.assertIsNone(pet.edge)
            self.assertTrue(self.screen.contains(pet.geometry()))

    def test_sit_legs_move_and_sleep_recovers_onscreen_geometry(self):
        pet = self.pet
        self.drag(QPoint(pet.width()//2, pet.width()//4), QPoint(self.bar.center().x(), self.bar.top()))
        self.assertEqual(pet.edge.kind, "sit")
        self.settle()
        ledge = self.bar.top()-pet.y()
        self.assertAlmostEqual(ledge, 5+pet.width()*edge.SEAT_Y/512, delta=1)
        shoe_pixels = QRect(pet.width()//3, ledge+3, pet.width()//3, 52)
        frame = pet.rendered.copy(shoe_pixels)
        self.assertTrue(any(frame.pixelColor(x, y).alpha()>128 for y in range(frame.height())
                            for x in range(0, frame.width(), 3)))
        pet.edge.since -= .85
        pet.animate()
        self.assertNotEqual(pet.rendered.copy(shoe_pixels), frame)
        self.ctrl.set_mode("sleep")
        self.assertIsNone(pet.edge)
        self.assertTrue(self.screen.contains(pet.geometry()))

    def test_headpat_and_slow_return_stroke_both_finish_on_the_ledge(self):
        pet = self.pet
        head = QPoint(pet.width()//2, pet.width()//4)
        self.drag(head, QPoint(self.bar.center().x(), self.bar.top()))
        self.settle()
        dock, origin = pet.edge, pet.pos()
        with patch.object(main.time, "monotonic", return_value=time.monotonic()) as clock:
            QTest.mouseClick(pet, Qt.LeftButton, pos=head)
            pet.finish_head_taps()
            for _ in range(32):
                clock.return_value += .033
                pet.animate()
            self.assertGreater(pet.pose.touch_smile, .45)
            for when in (-.8, -.5, -.2):
                pet.touch_mood.pat(clock.return_value+when)
            QTest.mousePress(pet, Qt.LeftButton, pos=head)
            for shift in (5, 12, 20, 25, 19, 12, 4, -3):
                clock.return_value += .12
                local = head+QPoint(shift, 1)
                self.app.sendEvent(pet, QMouseEvent(QEvent.MouseMove, QPointF(local),
                    QPointF(pet.mapToGlobal(local)), Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
            QTest.mouseRelease(pet, Qt.LeftButton, pos=head)
            self.assertEqual(pet.comfort.kind, "soothed")
            clock.return_value += 1.45
            pet.animate()
            self.assertGreater(pet.pose.touch_smile, .8)
            self.assertLess(pet.pose.head_angle, -3.)
            self.assertIs(pet.edge, dock)
            self.assertEqual(pet.pos(), origin)

    def test_seated_cursor_takes_priority_then_the_blossoms_get_her_attention(self):
        pet = self.pet
        self.drag(QPoint(pet.width()//2, pet.width()//4), QPoint(self.bar.center().x(), self.bar.top()))
        self.settle()
        dock = pet.edge
        cursor = pet.mapToGlobal(QPoint(pet.width(), pet.width()//4))
        pet.previous_cursor = cursor-QPoint(24, 0)
        with patch.object(main.QCursor, "pos", return_value=cursor), \
                patch.object(self.ctrl.ambience, "effect", return_value="petals"), \
                patch.object(pet.motion, "update", wraps=pet.motion.update) as update, \
                patch.object(main.time, "monotonic", return_value=time.monotonic()) as clock:
            pet.animate()
            clock.return_value += .35
            pet.animate()
            self.assertGreater(update.call_args.kwargs["gaze"][0], .4)
            clock.return_value = pet.look_until+1.
            pet.phase = .9
            pet.animate()
            self.assertLess(update.call_args.kwargs["gaze"][1], -.25)
            seen = []
            draw = main.paint_weather_frame
            def observe(painter, size, kind, phase, pose, opening, image):
                # A QWidget.grab() paint device lives only for this call.
                seen.append((kind, opening))
                draw(painter, size, kind, phase, pose, opening, image)
            with patch.object(main, "paint_weather_frame", new=observe):
                pet.grab()
                self.assertEqual(seen[-1], ("petals", 0.))
            self.assertIs(pet.edge, dock)

    def test_edge_play_runs_on_both_sides_and_sitting_and_yields_to_a_headpat(self):
        pet = self.pet
        head = QPoint(pet.width()//2, pet.width()//4)
        for kind, destination in (("left", QPoint(self.screen.left(), self.screen.center().y())),
                                  ("right", QPoint(self.screen.right(), self.screen.center().y())),
                                  ("sit", QPoint(self.bar.center().x(), self.bar.top()))):
            self.drag(head, destination)
            self.settle()
            dock = pet.edge
            with patch.object(main.time, "monotonic", return_value=time.monotonic()) as clock:
                dock.since = clock.return_value-4.5
                def tick(count):
                    for _ in range(count):
                        clock.return_value += .033
                        pet.animate()
                tick(30)
                self.assertGreater(dock.play, .88)
                self.assertEqual(pet.pos(), dock.target)
                tick(38)
                self.assertLess(dock.play, -.25)
                self.assertTrue(pet.perform_action("headpat", manual=True, interrupt=True))
                tick(31)
                self.assertGreater(pet.pose.touch_smile, .5)
                self.assertAlmostEqual(dock.play, 0., places=3)
                self.assertIs(pet.edge, dock)
                self.assertEqual(pet.pos(), dock.target)
            pet.leave_edge()

    @unittest.skipUnless(os.name == "nt", "Windows hit-test messages")
    def test_native_hit_test_uses_message_point_even_if_cursor_is_elsewhere(self):
        import ctypes
        from ctypes import wintypes
        message = wintypes.MSG()
        message.hWnd = int(self.pet.winId())
        message.message = 0x0084
        message.lParam = (318 << 16) | (0xffff & -255)
        def client_point(_handle, address):
            point = ctypes.cast(address, ctypes.POINTER(wintypes.POINT)).contents
            self.assertEqual((point.x, point.y), (-255, 318))
            point.x, point.y = 15, 27
            return 1
        with patch.object(main.native, "IS_WINDOWS", True), \
                patch.object(main.native.user32, "ScreenToClient", side_effect=client_point), \
                patch.object(self.pet, "devicePixelRatioF", return_value=1.5), \
                patch.object(self.pet.renderer, "hit_test", return_value=False) as hit:
            self.assertEqual(self.pet.nativeEvent(b"windows_generic_MSG", ctypes.addressof(message)), (True, -1))
            hit.assert_called_once_with(self.pet.rendered, 10., 18.)

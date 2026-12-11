import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QInputMethodEvent, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from chat_panel import ChatComposer, STYLE
from speech_bubble import Bubble


class ChatComposerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QWidget()
        self.window.resize(290, 300)
        self.window.setStyleSheet(STYLE)
        self.editor = ChatComposer()
        QVBoxLayout(self.window).addWidget(self.editor)
        self.window.show()
        self.editor.setFocus()
        self.app.processEvents()
        self.addCleanup(self.window.close)

    def test_shift_enter_and_keypad_enter(self):
        sent = []
        self.editor.returnPressed.connect(lambda: sent.append(self.editor.text()))
        self.editor.setText("前一句")
        self.editor.moveCursor(QTextCursor.End)
        QTest.keyClick(self.editor, Qt.Key_Return, Qt.ShiftModifier)
        QTest.keyClicks(self.editor, "next")
        self.assertFalse(sent)
        QTest.keyClick(self.editor, Qt.Key_Enter, Qt.KeypadModifier)
        self.assertEqual(sent, ["前一句\nnext"])

    def test_enter_confirming_a_chinese_candidate_is_not_sent(self):
        sent = []
        self.editor.returnPressed.connect(lambda: sent.append(self.editor.text()))
        QApplication.sendEvent(self.editor, QInputMethodEvent("ni", []))
        QTest.keyClick(self.editor, Qt.Key_Return)
        self.assertFalse(sent)
        committed = QInputMethodEvent("", [])
        committed.setCommitString("你")
        QApplication.sendEvent(self.editor, committed)
        QTest.keyClick(self.editor, Qt.Key_Return)
        self.assertFalse(sent)
        self.app.processEvents()
        QTest.keyClick(self.editor, Qt.Key_Return)
        self.assertEqual(sent, ["你"])

    def test_wrapping_and_newlines_grow_until_five_lines_then_scroll(self):
        short = self.editor.height()
        self.editor.setText("很长的一句话" * 6)
        self.app.processEvents()
        self.assertGreater(self.editor.height(), short)
        self.editor.setText("一\n二\n三\n四\n五")
        self.app.processEvents()
        limit = self.editor.height()
        self.assertEqual(self.editor.verticalScrollBar().maximum(), 0)
        self.editor.setText("六\n" * 18)
        self.app.processEvents()
        self.assertEqual(self.editor.height(), limit)
        self.assertGreater(self.editor.verticalScrollBar().maximum(), 0)
        self.editor.clear()
        self.app.processEvents()
        self.assertEqual(self.editor.height(), short)

    def test_paste_respects_selection_and_never_splits_an_emoji(self):
        editor = self.editor
        editor.setText("甲" * 3998 + "乙丙")
        cursor = editor.textCursor()
        cursor.setPosition(3)
        cursor.setPosition(5, QTextCursor.KeepAnchor)
        editor.setTextCursor(cursor)
        source = QMimeData()
        source.setText("🙂再说一句")
        editor.insertFromMimeData(source)
        self.assertEqual(editor.text(), "甲" * 3 + "🙂" + "甲" * 3993 + "乙丙")
        QTest.keyClicks(editor, "X")
        self.assertTrue(editor.text().endswith("乙丙"))
        self.assertNotIn("X", editor.text())


class BubbleAnchorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_top_corners_and_player_leave_face_and_controls_clear(self):
        area = QRect(-1160, 40, 1080, 700)
        owner = QWidget(None, Qt.FramelessWindowHint)
        player = QWidget(None, Qt.FramelessWindowHint)
        owner.controller = SimpleNamespace(active_mode="normal", mini_player=player)
        owner.setFixedSize(240, 254)
        player.setFixedSize(240, 76)
        owner.area = lambda: area
        owner.bubble_head_anchor = lambda: QPoint(120, 15)
        bubble = Bubble(owner)
        for widget in (owner, player, bubble):
            self.addCleanup(widget.close)
        for left in (area.left(), area.center().x()-120, area.right()-239):
            owner.move(left, area.top()+2)
            player.move(left+245 if left == area.left() else left-245, area.top()+1)
            player.show()
            bubble.say("在桌面最上面，也能看清我的脸和播放器。")
            self.app.processEvents()
            bubble.reposition()
            self.assertTrue(area.contains(bubble.geometry()))
            self.assertFalse(bubble.geometry().intersects(player.geometry()))
            self.assertFalse(bubble.geometry().intersects(QRect(left+65,area.top()+18,110,114)))
            self.assertNotEqual(bubble._tail_edge, "bottom")
            bubble.hide()

    def test_tail_tracks_pet_on_both_edges_and_on_a_negative_monitor(self):
        owner = QWidget(None, Qt.FramelessWindowHint)
        owner.setFixedSize(160, 174)
        owner.controller = SimpleNamespace(active_mode="normal")
        owner.bubble_head_anchor = lambda: QPoint(owner.width()//2, 15)
        area = QRect(-1160, 40, 1080, 700)
        owner.area = lambda: area
        bubble = Bubble(owner)
        self.addCleanup(owner.close)
        self.addCleanup(bubble.close)
        for pet_x in (area.right() - owner.width() + 1, area.left(), area.center().x() - 80):
            owner.move(pet_x, area.top() + 230)
            bubble.say("Miku 在这里陪着你哦，今天也要元气满满地一起加油♪")
            self.app.processEvents()
            bubble.reposition()
            anchor = owner.mapToGlobal(QPoint(owner.width()//2, 15))
            self.assertTrue(area.contains(bubble.geometry()))
            self.assertEqual(bubble.x() + bubble._tail_x, anchor.x())
            self.assertEqual(bubble.y() + bubble.height() - 1, anchor.y())
            pixels = bubble.grab().toImage()
            self.assertGreater(pixels.pixelColor(bubble._tail_x, bubble.height()-3).alpha(), 90)
            if pet_x != area.center().x() - 80:
                self.assertGreater(abs(bubble._tail_x - bubble.width()//2), 40)
                self.assertEqual(pixels.pixelColor(bubble.width()//2, bubble.height()-3).alpha(), 0)

    def test_sticker_after_short_text_expands_bubble_without_clipping(self):
        area = QRect(0, 0, 1280, 800)
        owner = QWidget(None, Qt.FramelessWindowHint)
        owner.setFixedSize(240, 254)
        owner.controller = SimpleNamespace(active_mode="normal")
        owner.area = lambda: area
        owner.bubble_head_anchor = lambda: QPoint(120, 15)
        bubble = Bubble(owner)
        self.addCleanup(owner.close)
        self.addCleanup(bubble.close)

        with tempfile.TemporaryDirectory() as tmp:
            img = QImage(138, 138, QImage.Format_ARGB32)
            img.fill(QColor(0, 120, 255))
            for i in range(138):
                img.setPixelColor(i, 0, QColor(255, 0, 0))
                img.setPixelColor(i, 137, QColor(255, 0, 0))
                img.setPixelColor(0, i, QColor(255, 0, 0))
                img.setPixelColor(137, i, QColor(255, 0, 0))
            png_path = Path(tmp) / "frame.png"
            self.assertTrue(img.save(str(png_path)))

            gif_path = Path(tmp) / "anim.gif"
            header = "47494638396101000100800000ff00000000ff21ff0b4e45545343415045322e300301000000"
            frame = "21f90400050000002c0000000001000100000202"
            gif_path.write_bytes(bytes.fromhex(header + frame + "440100" + frame + "4c01003b"))

            for pos in ((520, 420), (10, 10), (1030, 10)):
                owner.move(*pos)
                bubble.say("太好啦！")
                self.app.processEvents()
                text_height = bubble.height()
                self.assertLess(text_height, 90)

                bubble.show_sticker(png_path, "测试表情")
                self.app.processEvents()
                self.assertEqual((bubble.width(), bubble.height()), (176, 176))
                rect = bubble.label.geometry()
                self.assertEqual((rect.width(), rect.height()), (138, 138))
                grab = bubble.grab().toImage()
                for x, y in ((rect.left(), rect.top()), (rect.right(), rect.top()),
                             (rect.left(), rect.bottom()), (rect.right(), rect.bottom())):
                    self.assertEqual(grab.pixelColor(x, y).red(), 255)
                self.assertEqual(grab.pixelColor(rect.center().x(), rect.center().y()).blue(), 255)

                bubble.say("再聊几句")
                self.app.processEvents()
                self.assertEqual(bubble.height(), text_height)

                bubble.show_sticker(gif_path, "动图表情")
                self.app.processEvents()
                self.assertEqual((bubble.width(), bubble.height()), (176, 176))
                self.assertEqual((bubble.label.width(), bubble.label.height()), (138, 138))
            bubble.hide()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

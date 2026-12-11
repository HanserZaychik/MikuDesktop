import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QWidget
from agenda_reminder import ReminderPopup


class ReminderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def popup(self, kind="event", text="交报告"):
        popup = ReminderPopup(SimpleNamespace(kind=kind, text=text, when=datetime(2026,8,31,9,30)))
        self.addCleanup(popup.deleteLater)
        self.addCleanup(popup.close)
        return popup

    def test_acknowledgement_waits_for_storage_and_close_is_silent(self):
        popup = self.popup()
        popup.show_for_pet(None)
        spy = QSignalSpy(popup.acknowledged)
        popup.confirm.click()
        self.assertEqual(spy.count(), 1)
        self.assertTrue(popup.isVisible())
        popup.show_error("暂时无法保存。")
        self.assertTrue(popup.error.isVisible())
        popup.confirm.click()
        self.assertEqual(spy.count(), 2)
        popup.close()
        self.assertEqual(spy.count(), 2)
        self.assertFalse(popup.scene.timer.isActive())

    def test_uses_taskbar_work_area_and_can_scroll_a_long_event(self):
        text = "<b>计划</b>\n"+"和 Miku 复习新的乐谱。"*160
        popup = self.popup(text=text)
        pet = QWidget()
        self.addCleanup(pet.close)
        pet.show()
        popup.show_for_pet(pet)
        self.app.processEvents()
        self.assertTrue(popup.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        self.assertTrue(popup.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertEqual(popup.message.toPlainText(), text)
        self.assertGreater(popup.message.verticalScrollBar().maximum(), 0)
        self.assertTrue(pet.screen().availableGeometry().contains(popup.frameGeometry()))
        popup._area = QRect(-900, 40, 290, 290)
        popup._anchor = QRect(-895, 160, 80, 90)
        popup._fit()
        self.assertTrue(popup._area.contains(popup.frameGeometry()))

    def test_moderate_text_has_room_for_line_wrap_on_first_show(self):
        popup = self.popup(text="生日快乐！这块草莓蛋糕，是 Miku 特意为你准备的哦。"*2)
        popup.show_for_pet(None)
        self.app.processEvents()
        self.assertEqual(popup.message.verticalScrollBar().maximum(), 0)

    def test_character_animation_moves_for_each_scene_and_loop_is_continuous(self):
        def frame(scene,t):
            image = QImage(360,147,QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            painter = QPainter(image)
            scene.paint_scene(painter, 360, 147, t)
            painter.end()
            return image

        images = []
        for kind in ("event", "user_birthday", "miku_birthday"):
            with self.subTest(kind=kind):
                scene = self.popup(kind).scene
                start, peak = frame(scene, 0), frame(scene, .63)
                self.assertEqual(start, frame(scene, scene.PERIOD))
                region = QRect(218, 15, 98, 113)
                crops = (start.copy(region), peak.copy(region))
                a, b = (bytes(crop.constBits()) for crop in crops)
                self.assertGreater(sum(abs(u-v)>7 for u,v in zip(a,b))/len(a), .025)
                images.append(start)
        self.assertTrue(all(a!=b for i,a in enumerate(images) for b in images[i+1:]))


if __name__ == "__main__":
    unittest.main()

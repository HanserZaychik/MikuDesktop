import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from festival_calendar import FESTIVAL_NAMES
from festival_scene import (
    FestivalScene, INSCRIPTIONS, _bounds, _font, festival_preview_rect,
    paint_festival_preview, scene_layout,
)


class FestivalSceneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_every_preview_has_distinct_animated_art_and_supports_all_glyphs(self):
        font = _font()
        self.assertTrue(font.isValid())
        for text in INSCRIPTIONS.values():
            self.assertTrue(all(font.glyphIndexesForString(text)))
        for size in (160, 270, 380):
            stages = set()
            rect = festival_preview_rect(size)
            for key in FESTIVAL_NAMES:
                frames = []
                for elapsed in (.25, 2.0):
                    image = QImage(rect.size(), QImage.Format_RGBA8888)
                    image.fill(Qt.transparent)
                    with QPainter(image) as painter:
                        painter.translate(-rect.topLeft())
                        paint_festival_preview(painter, size, key, elapsed)
                    pixels = bytes(image.constBits())
                    self.assertGreater(sum(value > 150 for value in pixels[3::4]), 500)
                    frames.append(hash(pixels))
                self.assertNotEqual(*frames)
                stages.add(frames[0])
            self.assertEqual(len(stages), len(FESTIVAL_NAMES))

    def test_couplet_reading_order_and_clearance_at_edges_and_peek(self):
        for screen in (QRect(0, 0, 1920, 1040), QRect(-1600, -200, 1600, 900)):
            for side in ("left", "right"):
                size = 270
                x = screen.x() if side == "left" else screen.right()-size+1
                for peek in ("", side):
                    for y in (screen.y(), screen.bottom()-size-13):
                        actor = QRect(x, y, size, size+14)
                        # At the top edge the music controls sit at the free side of the actor.
                        control_x = actor.right()+2 if side == "left" else actor.x()-224
                        control = QRect(control_x, screen.y()+2, 220, 85)
                        for key in FESTIVAL_NAMES:
                            with self.subTest(key=key, side=side, y=y, peek=peek):
                                boxes = scene_layout(key, actor, screen, [control], peek)
                                self.assertTrue(screen.contains(_bounds(boxes)))
                                self.assertFalse(any(b.intersects(control) for b in boxes.values()))
                                if key == "new_year":
                                    self.assertLess(boxes["lower"].x(), boxes["upper"].x())
                                    self.assertLess(boxes["plaque"].y(), boxes["upper"].y())
                                visible = QRect(actor)
                                if peek == "left":
                                    visible.setRight(actor.x()+round(size*.34))
                                if peek == "right":
                                    visible.setLeft(actor.right()-round(size*.34))
                                self.assertFalse(any(b.intersects(visible) for b in boxes.values()))

    def test_window_follows_parent_visibility_and_releases_timer(self):
        class Pet(QWidget):
            def area(self):
                return QRect(0, 0, 1024, 768)

        pet = Pet()
        pet.setGeometry(300, 200, 270, 284)
        scene = FestivalScene(pet)
        try:
            scene.set_festival("new_year")
            self.assertFalse(scene.isVisible())
            pet.show()
            self.app.processEvents()
            self.assertTrue(scene.isVisible())
            self.assertTrue(scene.timer.isActive())
            self.assertTrue(scene.windowFlags() & Qt.WindowTransparentForInput)
            pet.hide()
            self.app.processEvents()
            self.assertFalse(scene.isVisible())
            self.assertFalse(scene.timer.isActive())
            pet.show()
            self.app.processEvents()
            self.assertTrue(scene.isVisible())
            scene.set_festival("")
            self.assertFalse(scene.isVisible())
            self.assertFalse(scene.timer.isActive())
        finally:
            pet.close()

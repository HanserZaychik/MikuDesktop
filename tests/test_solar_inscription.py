import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from solar_inscription import (PIGMENTS, TermInscription, _brush_font, _ink_image,
                              inscription_geometry, inscription_size, paint_preview_inscription)
from solar_terms import TERM_NAMES


class InkTitleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_all_terms_have_real_brush_outlines_and_distinct_pigments(self):
        self.assertEqual(set(PIGMENTS), set(TERM_NAMES))
        self.assertEqual(len(set(PIGMENTS.values())), 24)
        characters = set("".join(TERM_NAMES.values()))
        font = _brush_font()
        ids = [font.glyphIndexesForString(ch)[0] for ch in characters]
        self.assertNotIn(0, ids)
        self.assertEqual(len(set(ids)),len(characters))
        for glyph in ids:
            self.assertGreater(font.pathForGlyph(glyph).elementCount(), 15)
        for width in (35, 74, 136):
            image = _ink_image("jingzhe",width)
            self.assertEqual(image.width(),width)
            self.assertEqual(image.pixelColor(0,0).alpha(),0)
            # Dark ink must survive reduction in both characters, even at 160px.
            for ymin,ymax in ((.08,.44),(.49,.78)):
                dark = sum(1 for y in range(round(ymin*image.height()),round(ymax*image.height()))
                           for x in range(width) if (c:=image.pixelColor(x,y)).alpha()>=170
                           and max(c.red(),c.green(),c.blue())<145)
                self.assertGreater(dark, width**2*.04)

    def test_side_flips_at_both_edges_and_follows_the_visible_peek(self):
        area = QRect(-1600,40,1280,720)
        size = inscription_size(270)
        for edge in ("left","right"):
            pet = QRect(area.left() if edge=="left" else area.right()-269, 130,270,284)
            standing = inscription_geometry(pet,size,area)
            self.assertTrue(area.contains(standing))
            self.assertFalse(standing.intersects(pet))
            self.assertFalse(inscription_geometry(pet,size,area,[standing]).intersects(standing))
            peek = inscription_geometry(pet,size,area,peek=edge)
            self.assertTrue(pet.contains(peek))
            if edge == "left":
                self.assertLess(peek.right(),pet.center().x()+10)
            else:
                self.assertGreater(peek.left(),pet.center().x()-10)

    def test_reserved_preview_margin_is_transparent_outside_ink(self):
        preview = QImage(344,314,QImage.Format_ARGB32_Premultiplied)
        preview.fill(Qt.transparent)
        with QPainter(preview) as painter:
            painter.translate(44,0)
            paint_preview_inscription(painter,300,"petals",reserved_left=44)
        self.assertTrue(any(preview.pixelColor(x,y).alpha() for x in range(44) for y in range(48,130)))
        self.assertEqual(preview.pixelColor(44,95),QColor(0,0,0,0))

    def test_clickthrough_window_follows_owner_and_weather_controls(self):
        pet = QWidget(None, Qt.FramelessWindowHint)
        pet.setGeometry(250,130,270,284)
        pet.area = lambda: QRect(0,0,800,600)
        pet.edge = None
        avoid = QWidget(None, Qt.FramelessWindowHint)
        label = TermInscription(pet, (avoid,))
        self.addCleanup(pet.close)
        self.addCleanup(avoid.close)
        self.addCleanup(label.close)
        pet.show()
        label.set_term("bailu")
        self.app.processEvents()
        self.assertEqual(label.accessibleName(),"白露")
        self.assertTrue(label.isVisible())
        self.assertTrue(label.windowFlags() & Qt.WindowTransparentForInput)
        avoid.setGeometry(label.geometry())
        avoid.show()
        self.app.processEvents()
        self.assertFalse(label.geometry().intersects(avoid.geometry()))
        pet.hide()
        self.app.processEvents()
        self.assertFalse(label.isVisible())
        avoid.hide()
        pet.edge = SimpleNamespace(kind="left", painted_age=1.)
        pet.move(QPoint(0,150))
        pet.show()
        self.app.processEvents()
        self.assertTrue(label.isVisible())
        self.assertTrue(pet.frameGeometry().contains(label.geometry()))
        label.set_term("")
        self.assertFalse(label.isVisible())

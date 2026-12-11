import json
import hashlib
from pathlib import Path
import unittest
from zipfile import ZipFile

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from festival_costume import costume_rig
from painted_idle import _cel
from painted_idle_festival import _COSTUMES, dress_cel
from rig import PuppetRenderer


ASSETS = Path(__file__).resolve().parents[1] / "assets"


class IllustratedHolidayGarmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(ASSETS)

    def reference(self, action, festival):
        if action == "catch_petal":
            from tools.build_petal_catch import Artist, KEYS
            return Artist(festival).render(KEYS[2])
        rig = costume_rig(self.rig,festival)
        if action == "skirt_turn":
            from skirt_turn_art import render_cel
            return render_cel(rig,2,2,0.)
        if action == "blow_pinwheel":
            from tools.build_pinwheel_cels import PinwheelDrawings
            return PinwheelDrawings(rig).render_pair(2,2,0.)
        from tools.build_rhythm_cels import RhythmDrawings
        return RhythmDrawings(rig).render_pair(2,2,0.)

    def test_each_wardrobe_matches_its_paintings_including_return_paths(self):
        for path in sorted((ASSETS / "idle-painted").glob("*/drawings.zip")):
            folder = ASSETS / "festival-costumes" / "painted-idle" / "cels" / path.parent.name
            with path.open("rb") as stream:
                fingerprint = hashlib.file_digest(stream, "sha256").hexdigest().encode("ascii")
            with ZipFile(path) as art:
                names = set(art.namelist())
            for key in _COSTUMES:
                with self.subTest(action=path.parent.name, festival=key), ZipFile(folder/(key+".zip")) as book:
                    self.assertEqual(names, set(book.namelist()))
                    self.assertEqual(fingerprint, book.comment)

    def test_costumes_have_distinct_waistlines_and_preserve_painted_skin_and_hair(self):
        for action in ("tap_rhythm", "catch_petal", "skirt_turn", "blow_pinwheel"):
            path = ASSETS / "idle-painted" / action
            points = json.loads((path / "anchors.json").read_text("utf-8"))["01"]
            art = _cel(path, 2, 2, 0)
            self.assertIs(dress_cel(path, 2, 2, 0, art, None), art)
            inks = set()
            for festival in _COSTUMES:
                image = dress_cel(path, 2, 2, 0, art, festival)
                for feature in ("left_eye", "right_eye"):
                    x, y = map(round, points[feature])
                    self.assertEqual(image.pixelColor(x, y), art.pixelColor(x, y), (action, festival, feature))
                # Festival body paintings contain their own ink and skin
                # shading. The decoded hand should match that actual drawing.
                reference = self.reference(action,festival)
                for feature in ("left_hand","right_hand"):
                    x,y = map(round,points[feature])
                    drawn = reference.pixelColor(x,y).getRgb()
                    shown = image.pixelColor(x,y).getRgb()
                    self.assertLessEqual(max(abs(u-v) for u,v in zip(drawn,shown)),14,
                                         (action,festival,feature,drawn,shown))
                for x, y in ((255, 60), (213, 114), (256, 155)):
                    self.assertEqual(image.pixel(x, y), art.pixel(x, y))
                inks.add(bytes(image.copy(223, 258, 70, 66).constBits()))
            self.assertEqual(len(inks), 6)

    def test_the_neutral_handoff_uses_the_actual_standing_costume_and_keeps_frame_registration(self):
        path = ASSETS / "idle-painted" / "catch_petal"
        for key in _COSTUMES:
            native = QImage(str(ASSETS / "festival-costumes" / "painted-idle" / (key + "-rest.webp")))
            start = dress_cel(path, 0, 0, 0, _cel(path, 0, 0, 0), key)
            self.assertEqual(start, native.convertToFormat(QImage.Format_ARGB32_Premultiplied))
            early = dress_cel(path, 0, 1, 1, _cel(path, 0, 1, 1), key)
            self.assertEqual(start.size(), early.size())
            self.assertEqual(early.pixelColor(0, 0).alpha(), 0)
            base = _cel(path, 0, 1, 1)
            for pos in ((256, 193), (278, 195), (65, 278)):
                self.assertEqual(early.pixel(*pos), base.pixel(*pos))


if __name__ == "__main__":
    unittest.main()

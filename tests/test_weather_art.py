"""Rendering coverage at the smallest supported desktop pet size."""
import importlib.util
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from motion import Pose
    from seasonal_art import paint_ambience


@unittest.skipUnless(HAS_QT,"Run with the desktop Qt environment")
class WeatherArtTests(unittest.TestCase):
    def layer(self, kind, tick):
        image = QImage(160,174,QImage.Format_RGBA8888)
        image.fill(Qt.transparent)
        with QPainter(image) as p:
            for front in (False,True):
                paint_ambience(p,160,kind,tick,Pose(),0.,front)
        return bytes(image.constBits())

    def test_each_scene_is_visible_animated_and_distinct_at_minimum_size(self):
        fingerprints = set()
        kinds = ("summer","autumn","winter","heat","cloudy","fog","wind","drizzle",
                 "rain","downpour","thunder","hail","snow","petals")
        for kind in kinds:
            with self.subTest(kind=kind):
                first = self.layer(kind,.2)
                later = self.layer(kind,2.28)
                self.assertNotEqual(first,later)
                self.assertGreater(sum(pixel>=32 for pixel in later[3::4]),60)
                fingerprints.add(later)
        self.assertEqual(len(fingerprints),len(kinds))
        for quiet in ("","unrecognized"):
            self.assertFalse(any(self.layer(quiet,2.28)))

    def test_drizzle_rain_and_downpour_have_distinct_densities(self):
        for tick in (.2,2.28,4.3):
            with self.subTest(time=tick):
                light,normal,heavy = (sum(pixel>=32 for pixel in self.layer(kind,tick)[3::4])
                                      for kind in ("drizzle","rain","downpour"))
                self.assertLess(light*1.6,normal)
                self.assertLess(normal*1.6,heavy)

    def test_each_calendar_term_has_its_own_visible_moving_scene_before_any_caption(self):
        from solar_terms import TERM_NAMES
        from seasonal_term_art import TERM_MOTIFS
        self.assertEqual(set(TERM_MOTIFS),set(TERM_NAMES))
        silhouettes = set()
        for key in TERM_NAMES:
            with self.subTest(key=key):
                first = self.layer(key, .2)[3::4]
                later = self.layer(key, 2.28)[3::4]
                self.assertGreater(sum(a >= 32 for a in later),160)
                self.assertGreater(sum(a != b for a,b in zip(first,later)),30)
                # Independent silhouettes, even without colour, title or puppet.
                silhouettes.add(bytes(a >= 32 for a in later))
        self.assertEqual(len(silhouettes),24)

    def test_light_breezes_have_distinct_petals_and_end_in_transparency(self):
        visible = set()
        for season in ("spring","summer","autumn","winter"):
            kind = "breeze_" + season
            self.assertFalse(any(self.layer(kind, 0.)))
            self.assertFalse(any(self.layer(kind, 12.)))
            first, second = self.layer(kind, 4.), self.layer(kind, 6.)
            self.assertNotEqual(first, second)
            self.assertGreater(sum(alpha >= 32 for alpha in first[3::4]), 10)
            visible.add(first)
        self.assertEqual(len(visible), 4)

    def test_solstice_adds_scenery_without_replacing_the_weather_snow(self):
        for t in (.25,2.28,5.35):
            weather = self.layer("snow",t)
            solstice = self.layer("winter",t)
            # This lower right strip is outside the moon, stars and plum. Its
            # flakes should fall exactly as they do on a regular snowy day.
            for y in range(82,151):
                start = (y*160+94)*4
                self.assertEqual(weather[start:start+66*4], solstice[start:start+66*4])
            differences = sum(weather[i] != solstice[i] for i in range(3,len(weather),4))
            self.assertGreater(differences,700)

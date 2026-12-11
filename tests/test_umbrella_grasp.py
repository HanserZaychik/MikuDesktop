"""Layer registration and hand shape in the painted umbrella animation."""
import os
from pathlib import Path
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from motion import Pose
from rig import PuppetRenderer
from seasonal_art import shelter_pose
import shelter_arm


def hand_shape(image):
    """Largest connected skin silhouette on the sleeve side, in 512px space."""
    pixels = set()
    for y in range(231,318):
        for x in range(279,403):
            r,g,b,a = image.pixelColor(x,y).getRgb()
            # Split the warm blush of the painted skin from the more
            # yellow-tinted ivory cuff, including the pale palm highlights.
            if a > 215 and r > 205 and r-g >= 9 and 0 <= g-b < 30 and r-g > 1.45*(g-b):
                pixels.add((x,y))
    largest = set()
    while pixels:
        seed = pixels.pop()
        component = {seed}
        edge = [seed]
        while edge:
            x,y = edge.pop()
            for neighbour in ((x-1,y),(x+1,y),(x,y-1),(x,y+1)):
                if neighbour in pixels:
                    pixels.remove(neighbour)
                    component.add(neighbour)
                    edge.append(neighbour)
        if len(component) > len(largest):
            largest = component
    return largest


class UmbrellaGraspTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(Path(__file__).resolve().parents[1]/"assets")

    def test_reach_and_grasp_change_the_painted_hand_silhouette(self):
        # Centre each painted silhouette so translating an unchanged hand
        # cannot pass for the anatomical change from open palm to a fist.
        base = Pose(time=.5)
        shapes = []
        for opening in (0.,1.):
            pose = shelter_pose(base,opening)
            image = shelter_arm.render_sheltered(self.rig,512,pose,opening)
            shape = hand_shape(image)
            self.assertGreater(len(shape),60)
            x0 = round(sum(x for x,y in shape)/len(shape))
            y0 = round(sum(y for x,y in shape)/len(shape))
            shapes.append({(x-x0,y-y0) for x,y in shape})
        open_hand,grip = shapes
        self.assertGreater(len(open_hand ^ grip)/len(open_hand | grip),.24)

    def test_registered_drawings_are_distinct_and_reversible(self):
        # Paint each exposed cel from a frozen body pose. Reversing the
        # timeline must produce the very same registered drawings.
        base = Pose(time=.5)
        exposures = {}
        for index in range(1,101):
            phase = index/100
            cel = shelter_arm.cel_at(phase)
            if cel is not None:
                exposures.setdefault(cel.file,[]).append(phase)
        # Keep intermediate drawings for turning, extending, making contact
        # and curling the fingers in addition to the two end poses.
        self.assertGreaterEqual(len(exposures),8)
        midpoints = [(values[0]+values[-1])*.5 for values in exposures.values()]
        images = []
        art = set()
        for phase in midpoints:
            cel = shelter_arm.cel_at(phase)
            original = QImage(str(self.rig.directory/"umbrella-cels"/cel.file))
            self.assertTrue(original.hasAlphaChannel(),cel.file)
            self.assertGreaterEqual(original.width(),2*cel.rect.width(),cel.file)
            self.assertGreaterEqual(original.height(),2*cel.rect.height(),cel.file)
            art.add(bytes(original.constBits()))
            pose = shelter_pose(base,phase)
            rendered = shelter_arm.render_sheltered(self.rig,512,pose,phase)
            images.append(rendered.copy(QRect(275,214,134,145)))
        self.assertEqual(len(art),len(images))
        distinct = {bytes(image.constBits()) for image in images}
        self.assertEqual(len(distinct),len(images))
        for phase,expected in reversed(list(zip(midpoints,images))):
            pose = shelter_pose(base,phase)
            rendered = shelter_arm.render_sheltered(self.rig,512,pose,phase)
            self.assertEqual(rendered.copy(QRect(275,214,134,145)),expected)
        self.assertEqual(shelter_arm.render_sheltered(self.rig,512,base,0.),
                         self.rig.render(512,base))

    def test_the_drawings_preserve_the_face_and_the_planted_feet(self):
        for size,dpr in ((300,1.5),(512,2.)):
            for opening in (.28,.62,1.):
                with self.subTest(size=size,opening=opening):
                    pose = shelter_pose(Pose(time=1.2,breath=.25,head_angle=-1.5),opening)
                    standing = self.rig.render(size,pose,dpr)
                    dressed = shelter_arm.render_sheltered(self.rig,size,pose,opening,dpr)
                    self.assertEqual(dressed.devicePixelRatio(),dpr)
                    factor = size*dpr/512
                    # The portrait is drawn five logical pixels below the widget top.
                    for x,y,w,h in ((168,116,162,75),(201,449,102,42)):
                        box = QRect(round(x*factor),round(5*dpr+y*factor),round(w*factor),round(h*factor))
                        self.assertEqual(dressed.copy(box),standing.copy(box))

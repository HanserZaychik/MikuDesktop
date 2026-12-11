import importlib.util
import os
from pathlib import Path
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QImage, QPainter, QTransform
    from PySide6.QtWidgets import QApplication
    from comfort import ARTWORK_GIFTS, ComfortReaction, FESTIVAL_GIFTS, GIFT_NAMES
    from gift_art import Gift
    from motion import MotionEngine, Pose
    from rig import PuppetRenderer


@unittest.skipUnless(HAS_QT, "Requires desktop renderer")
class GiftArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_gifts_keep_transparent_margins_at_small_sizes(self):
        for kind in ARTWORK_GIFTS:
            gift = Gift(kind)
            for image in gift.levels:
                edge = image.width()-1
                for x, y in ((0,0), (edge,0), (0,edge), (edge,edge)):
                    self.assertLessEqual(image.pixelColor(x,y).alpha(), 2)
                self.assertGreater(image.pixelColor(edge//2, edge//2).alpha(), 235)
        # 睡衣视频专属礼物无独立 gift_assets 贴图，ComfortReaction.renderer 必须安全回退返回 base
        reaction = ComfortReaction()
        reaction.begin("gift_rice", 0.)
        sentinel = object()
        self.assertIs(reaction.renderer(sentinel), sentinel)

    def test_festival_food_loses_a_bite_only_at_the_lips_and_keeps_it_when_lowered(self):
        def silhouette(prop, pose):
            image = QImage(512,512,QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            with QPainter(image) as painter:
                prop.draw(painter, pose, QTransform())
            return image.convertToFormat(QImage.Format_Alpha8)

        for key in ("mid_autumn", "dragon_boat"):
            with self.subTest(key=key):
                kind = FESTIVAL_GIFTS[key]
                reaction = ComfortReaction()
                reaction.begin(kind, 0.)
                prop = Gift(kind)
                before = silhouette(prop,reaction.pose(Pose(),2.6))
                after = silhouette(prop,reaction.pose(Pose(),3.15))
                lowered = silhouette(prop,reaction.pose(Pose(),4.7))
                self.assertEqual(after, lowered)
                removed = sum(a-b for a,b in zip(before.constBits(),after.constBits()))/255
                self.assertGreater(removed, 1600)
                self.assertLess(removed, 9000)

    def test_red_envelope_is_received_with_a_bow_and_never_eaten(self):
        reaction = ComfortReaction()
        reaction.begin(FESTIVAL_GIFTS["new_year"],0.)
        poses = [reaction.pose(Pose(),t) for t in (1.6,2.7,3.12,4.15)]
        self.assertTrue(all(p.tasting == p.gift_bite == p.mouth_open == 0. for p in poses))
        self.assertGreater(poses[2].head_y,poses[0].head_y+5.)
        self.assertGreater(poses[2].touch_smile,.8)
        self.assertGreater(poses[2].fufu_show,.98)
        reaction.begin("gift_halloween_candy",0.)
        self.assertGreater(reaction.pose(Pose(),2.7).tasting,.9)

    def test_yuanxiao_spoon_moves_with_right_palm_while_bowl_stays_in_left(self):
        from dataclasses import replace
        base = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")
        reaction = ComfortReaction()
        self.assertEqual(GIFT_NAMES[FESTIVAL_GIFTS["lantern_festival"]], "元宵")
        reaction.begin(FESTIVAL_GIFTS["lantern_festival"], 0.)
        art = reaction.renderer(base)._fufu_art
        resting, tasting = (reaction.pose(Pose(), t) for t in (1.55, 2.65))
        old = art._hand_targets(resting, QTransform())
        lifted = art._hand_targets(tasting, QTransform())
        self.assertEqual(old.map(QPointF(132,392)), lifted.map(QPointF(132,392)))
        contact = QPointF(380,386)
        rest_hand = art._toy_transform(resting).map(old.map(contact))
        raised_hand = art._toy_transform(tasting).map(lifted.map(contact))
        self.assertGreater(rest_hand.y()-raised_hand.y(), 35.)
        self.assertGreater(reaction.pose(Pose(), 3.05).gift_bite,.99)
        def prop(pose):
            image = QImage(512,512,QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            with QPainter(image) as painter:
                art.toy.draw(painter, pose, QTransform())
            return image
        full, empty = (prop(replace(tasting,gift_bite=bite)) for bite in (0.,1.))
        self.assertNotEqual(full,empty)
        self.assertEqual(full.copy(0,221,512,291),empty.copy(0,221,512,291))

    def test_bite_keeps_the_right_cheek_lock_behind_the_mochi(self):
        renderer = PuppetRenderer(Path(__file__).resolve().parents[1] / "assets")
        motion = MotionEngine()
        for _ in range(105):
            idle = motion.update(1/60)
        comfort = ComfortReaction()
        comfort.begin("gift_daifuku", 0.)
        pose = comfort.pose(idle,2.63)
        actor = comfort.renderer(renderer)
        image = actor.render(512,pose)
        gift = actor._fufu_art
        toy = gift._toy_transform(pose)
        body = QTransform()
        body.translate(0, 5+pose.bob*512/300)
        pivot = renderer._body_pivot_y(pose)
        body.translate(256,pivot)
        body.rotate(pose.body_angle)
        body.translate(-256,-pivot)
        samples = set()
        for x in range(290,430,4):
            for y in range(268,371,4):
                if gift.toy.image.pixelColor(x,y).alpha() >= 240:
                    point = body.map(toy.map(QPointF(x,y))).toPoint()
                    samples.add((point.x(), point.y()))
        colors = [image.pixelColor(x,y) for x,y in samples]
        self.assertGreater(len(colors), 400)
        hair = sum(c.blue()>c.red()+5 and c.green()>c.red()+5 for c in colors)
        self.assertLess(hair, 4)

"""Wagashi and plush props painted between the same sleeves and skin masks as the standing hug."""
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QTransform

from day_fufu_art import DayFufuArt, _shadow_stamp, _surface
from hug_arms import HugArms


def _resolve_image_path(path: Path) -> Path:
    """原 PNG 缺失时自动回退读取同名 WebP（兼容开发态 PNG 与发布态 WebP）。"""
    if path.is_file():
        return path
    webp = path.with_suffix(".webp")
    return webp if webp.is_file() else path


def _spoon_grip(pose):
    return QPointF(413 - 8*pose.fufu_nuzzle, 170 - 14*pose.fufu_nuzzle)


class Gift:
    def __init__(self, name):
        from app_paths import app_root
        self.name = name
        path = app_root() / "gift_assets" / (name + ".png")
        self.image = QImage(str(_resolve_image_path(path))).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if self.image.width() != 512 or self.image.height() != 512:
            raise ValueError(f"Cannot load gift illustration {name}")
        # Keep the paper grain and fine stitches stable when the gift is only
        # a few dozen physical pixels wide in a moving palm.
        self.levels = [self.image]
        for width in (256, 128, 64, 32):
            self.levels.append(self.levels[-1].scaledToWidth(width, Qt.SmoothTransformation))
        if name == "gift_tangyuan":
            spoon = QImage(str(_resolve_image_path(path.with_name("tangyuan-spoon.png")))).convertToFormat(QImage.Format_ARGB32_Premultiplied)
            if spoon.size().toTuple() != (512, 464):
                raise ValueError("缺少元宵的瓷勺画稿")
            self.spoons = (spoon.copy(0, 0, 512, 232), spoon.copy(0, 232, 512, 232))

    def draw(self, painter, pose, transform):
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setWorldTransform(transform, True)
        device = painter.deviceTransform()
        width = 512 * max(math.hypot(device.m11(), device.m12()), math.hypot(device.m21(), device.m22()))
        texture = next((level for level in reversed(self.levels) if level.width() >= width), self.image)
        if pose.gift_bite > 0. and self.name in ("gift_mooncake", "gift_zongzi"):
            # The bitten edge develops under her lips, then travels with the pastry.
            # Offset the cut toward the exposed rice on the right of the folded leaf.
            x = 284 if self.name == "gift_zongzi" else 237
            y = 53 + 74*pose.gift_bite
            cut = QPainterPath(QPointF(x-56, -1))
            cut.lineTo(x-56, y-27)
            cut.cubicTo(x-53, y-6, x-42, y+3, x-28, y-5)
            cut.cubicTo(x-14, y+15, x+3, y+18, x+17, y+3)
            cut.cubicTo(x+32, y+11, x+45, y-2, x+46, y-16)
            cut.lineTo(x+59, -1)
            cut.closeSubpath()
            silhouette = QPainterPath()
            silhouette.setFillRule(Qt.OddEvenFill)
            silhouette.addRect(QRectF(0,0,512,512))
            silhouette.addPath(cut)
            painter.setClipPath(silhouette, Qt.IntersectClip)
        painter.drawImage(QRectF(0, 0, 512, 512), texture)
        if self.name == "gift_tangyuan":
            # The spoon pivots about the right palm. Keep the bowl and the
            # dumplings inside it whole when the one on the spoon is eaten.
            painter.translate(_spoon_grip(pose))
            painter.rotate(-12. + 38.*pose.fufu_nuzzle)
            painter.scale(.49, .49)
            painter.translate(-474, -25)
            painter.drawImage(0, 0, self.spoons[1])
            if pose.gift_bite < 1.:
                cutoff = 232.*pose.gift_bite
                painter.setClipRect(QRectF(0, cutoff, 512, 232-cutoff), Qt.IntersectClip)
                painter.drawImage(0, 0, self.spoons[0])
        painter.restore()


def _skin_assets_dir(puppet) -> Path | None:
    """解析非节日状态下变体皮肤的专属资产根目录。"""
    if getattr(puppet, "festival_key", ""):
        return None
    raw = getattr(puppet, "skin_assets_dir", None)
    if raw:
        return Path(raw)
    variant = getattr(puppet, "skin_variant_key", "")
    if isinstance(variant, str) and variant.strip():
        directory = getattr(puppet, "directory", None)
        if directory:
            cand = Path(directory) / "skins" / variant.strip()
            if cand.is_dir():
                return cand
    return None


def _resolve_skin_bare_body(puppet, skin_dir: Path) -> QImage | None:
    """优先使用皮肤原生 bare_body.webp，缺失时再回退 festival_costume.bare_garment。"""
    body_size = puppet.parts["body"].size()
    bare_path = skin_dir / "bare_body.webp"
    if bare_path.is_file():
        img = QImage(str(bare_path))
        if not img.isNull() and img.size() == body_size:
            return img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    from festival_costume import bare_garment, fabric_key_for_rig
    if fabric_key_for_rig(puppet):
        return bare_garment(puppet)
    return None


class GiftArt(DayFufuArt):
    def __init__(self, puppet, name, shared=None):
        if shared is None:
            skin_dir = _skin_assets_dir(puppet)
            has_native_fold = skin_dir is not None and (skin_dir / "hug_folded_sleeve.webp").is_file()
            if has_native_fold and skin_dir is not None:
                bare_body = _resolve_skin_bare_body(puppet, skin_dir)
                self.arms = HugArms(
                    puppet.directory,
                    puppet.parts["body"],
                    skin_assets_dir=skin_dir,
                    bare_body=bare_body,
                )
                self.chin_shadow = _shadow_stamp(
                    puppet.parts["head_open"],
                    puppet.box("head_open"),
                    176,
                    2,
                    QColor(95, 84, 83),
                )
                self.clothing = _surface(512, 512)
                with QPainter(self.clothing) as p:
                    p.setRenderHint(QPainter.SmoothPixmapTransform)
                    p.drawImage(puppet.box("body"), self.arms.back)
            else:
                super().__init__(puppet.directory, puppet.parts["body"], puppet.parts["head_open"],
                                 puppet.box("head_open"))
                from festival_costume import fabric_key_for_rig
                key = fabric_key_for_rig(puppet)
                if key:
                    from festival_costume import bare_garment, shade_fabric
                    self.arms.back = bare_garment(puppet)
                    self.arms.fold = shade_fabric(self.arms.fold, key)
                    self.arms.fold_levels = tuple(self.arms.fold.scaledToWidth(w, Qt.SmoothTransformation)
                                                  for w in (96, 192, 320)) + (self.arms.fold,)
                    self.clothing.fill(Qt.transparent)
                    with QPainter(self.clothing) as p:
                        p.drawImage(puppet.box("body"), self.arms.back)
        else:
            self.arms, self.clothing, self.chin_shadow = shared.arms, shared.clothing, shared.chin_shadow
        self.name = name
        self._bite = None
        self.contact_height = {"gift_leek": 4., "gift_candy": -46., "gift_daifuku": -48.,
                               "gift_red_envelope": -4., "gift_mooncake": -36.,
                               "gift_zongzi": -37., "gift_halloween_candy": -53., "gift_tangyuan": -44.}[name]
        self.toy = Gift(name)
        self.toy_shadow = _shadow_stamp(self.toy.image, QRectF(0, 0, 512, 512), 144, 3, QColor(91, 88, 68))

    def _toy_transform(self, pose):
        t = QTransform()
        lift, close = pose.fufu_lift, pose.fufu_nuzzle
        plush = self.name == "gift_leek"
        envelope = self.name == "gift_red_envelope"
        # Taste sweets near the lips, or tuck the leek along the cheek.
        # The painted top of each sweet meets the lower lip at the bite.
        # The same transform guides both palms as she brings it back down.
        lateral = 24 if plush else 8
        x = 256 + lateral*close
        y = 320 - 31*pose.fufu_show - 11*lift + self.contact_height*close + pose.breath
        if envelope:
            # The gold flap reads separately from the gold collar of the winter coat.
            x += 10*lift
            y += 10*lift
        t.translate(x, y)
        if plush:
            angle = 14*lift+15*close
        elif envelope:
            angle = 5*(1-lift)-8*close
        else:
            angle = -2*(1-lift)-4*close
        t.rotate(angle)
        scale = (.204 if plush else .188) * (.91 + .09*lift)
        t.scale(scale, scale)
        t.translate(-256, -290)
        return t

    def _hand_targets(self, pose, toy):
        if self.name != "gift_tangyuan":
            return toy
        # The shared sleeves reach (132,392) and (380,386) in prop space.
        # Keep the left under the bowl and register the right to the spoon.
        grip = _spoon_grip(pose)
        sx = (grip.x()-132)/248.
        shear_y = (grip.y()-386)/248.
        return QTransform(sx, shear_y, 0., 1., 132*(1-sx), -132*shear_y) * toy

    def draw(self, painter, pose, head_transform):
        self._bite = None
        if not getattr(pose, "tasting", 0.) or pose.fufu_show < .98:
            super().draw(painter, pose, head_transform)
            return
        # When the sweet comes forward, the sleeves behind the wrist still
        # pass under the hair. The whole sweet and both hands share the front
        # plane so a strand crossing the jaw never cuts through the food.
        toy = self._toy_transform(pose)
        bounds = toy.mapRect(QRectF(0, 0, 512, 512)).toAlignedRect().adjusted(-14, -14, 14, 18)
        self.arms.draw_back(painter, pose, self._hand_targets(pose, toy))
        self._cast_on_garment(painter, pose, toy, None, bounds)
        self._bite = toy, bounds, head_transform

    def draw_bite(self, painter, pose):
        if self._bite is not None:
            toy, bounds, head = self._bite
            grips = self._hand_targets(pose, toy)
            self.toy.draw(painter, pose, toy)
            self._cast_on_plush(painter, pose, toy, head, self.arms.contact_positions(pose, grips), bounds)
            self.arms.draw_front(painter, pose, grips)

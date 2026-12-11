"""Registered standing hug, including shadows masked to their receiving surfaces."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QRadialGradient, QTransform

from hug_arms import HugArms
from hug_plush import HugPlush


_FORMAT = QImage.Format_ARGB32_Premultiplied
_BODY = QRectF(110, 199, 292, 267)
_DESIGN = QRectF(0, 0, 512, 512)


def _ease(value):
    value = min(1., max(0., value))
    return value * value * (3 - 2 * value)


def _surface(width, height):
    image = QImage(width, height, _FORMAT)
    image.fill(Qt.transparent)
    return image


def _shadow_stamp(image, rect, width, step, color):
    """Cache a tinted, feathered alpha silhouette with transparent guard pixels."""
    art = image.scaledToWidth(width, Qt.SmoothTransformation)
    pad = step * 3 + 2
    result = _surface(art.width() + 2 * pad, art.height() + 2 * pad)
    p = QPainter(result)
    p.drawImage(pad, pad, art)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(result.rect(), color)
    p.end()
    kernel = (1, 6, 15, 20, 15, 6, 1)
    for dx, dy in ((step, 0), (0, step)):
        softened = _surface(result.width(), result.height())
        p = QPainter(softened)
        p.setCompositionMode(QPainter.CompositionMode_Plus)
        for index, weight in enumerate(kernel):
            p.setOpacity(weight / 64)
            p.drawImage(dx * (index - 3), dy * (index - 3), result)
        p.end()
        result = softened
    xpad = pad * rect.width() / art.width()
    ypad = pad * rect.height() / art.height()
    return rect.adjusted(-xpad, -ypad, xpad, ypad), result


def _apply_multiply(painter, bounds, shadow, receiver):
    p = QPainter(shadow)
    p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    p.drawImage(0, 0, receiver)
    p.end()
    painter.save()
    painter.setCompositionMode(QPainter.CompositionMode_Multiply)
    painter.drawImage(bounds.topLeft(), shadow)
    painter.restore()


class DayFufuArt:
    def __init__(self, assets_dir, body, head, head_box):
        self.arms = HugArms(assets_dir, body)
        self.toy = HugPlush(assets_dir)
        self.toy_shadow = _shadow_stamp(self.toy.image, _DESIGN, 144, 3, QColor(91, 88, 68))
        self.chin_shadow = _shadow_stamp(head, head_box, 176, 2, QColor(95, 84, 83))
        self.clothing = _surface(512, 512)
        p = QPainter(self.clothing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(_BODY, self.arms.back)
        p.end()

    @staticmethod
    def _location(pose):
        # 100% 实体不透明的玩偶从腰封下方的合拢袖兜后稳稳升至胸前，贴脸时柔顺靠向脸颊
        travel = _ease(pose.fufu_show)
        lift = pose.fufu_lift
        nuzzle = pose.fufu_nuzzle
        x = 256 - 2 * lift + 21 * nuzzle
        y = 366 - 72 * travel - 16 * lift - 2 * nuzzle + 1.1 * pose.breath * travel
        return x, y

    def _toy_transform(self, pose):
        transform = QTransform()
        transform.translate(*self._location(pose))
        transform.rotate(-2.5 * (1 - pose.fufu_show) + 1.5 * (1 - pose.fufu_lift) + 6.5 * pose.fufu_nuzzle)
        scale = 140 / 512 * (.92 + .08 * _ease(pose.fufu_show))
        transform.scale(scale * (1 + .033 * pose.fufu_press),
                        scale * (1 - .045 * pose.fufu_press))
        transform.translate(-257, -274)
        return transform

    def _cast_on_garment(self, p, pose, transform, pocket, bounds):
        shadow = _surface(bounds.width(), bounds.height())
        q = QPainter(shadow)
        q.setRenderHint(QPainter.SmoothPixmapTransform)
        q.translate(-bounds.x(), -bounds.y())
        if pocket is not None:
            q.setClipPath(pocket)
        q.setOpacity((.30 + .06 * pose.fufu_press) * _ease(pose.fufu_show / .35))
        q.translate(1.8, 4.5 - 1.2 * pose.fufu_press)
        q.setWorldTransform(transform, True)
        q.drawImage(*self.toy_shadow)
        q.end()
        receiver = _surface(bounds.width(), bounds.height())
        q = QPainter(receiver)
        q.setRenderHint(QPainter.SmoothPixmapTransform)
        q.translate(-bounds.x(), -bounds.y())
        q.setWorldTransform(self.arms.garment_transform(pose), True)
        q.drawImage(0, 0, self.clothing)
        q.end()
        _apply_multiply(p, bounds, shadow, receiver)

    def _cast_on_plush(self, p, pose, transform, head_transform, hands, bounds):
        receiver = _surface(bounds.width(), bounds.height())
        q = QPainter(receiver)
        q.translate(-bounds.x(), -bounds.y())
        self.toy.draw(q, pose, transform)
        q.end()

        shadow = _surface(bounds.width(), bounds.height())
        q = QPainter(shadow)
        q.setRenderHint(QPainter.SmoothPixmapTransform)
        q.translate(-bounds.x(), -bounds.y())
        hand_shade = _ease((pose.fufu_show - .25) / .45)
        if hand_shade > .01:
            for side, pad in enumerate(hands):
                q.save()
                q.setOpacity(hand_shade)
                q.translate(pad.x() + (1.5 if side == 0 else -1.5), pad.y() + 1.8)
                q.rotate(-16 if side == 0 else 20)
                q.scale(1.6, .78)
                contact = QRadialGradient(0, 0, 12.0)
                contact.setColorAt(0, QColor(83, 73, 72, 96))
                contact.setColorAt(.50, QColor(100, 87, 87, 52))
                contact.setColorAt(1, QColor(107, 98, 93, 0))
                q.setPen(Qt.NoPen)
                q.setBrush(contact)
                q.drawEllipse(QPointF(0, 0), 12.0, 12.0)
                q.restore()
        if pose.fufu_nuzzle > .01:
            q.translate(1.6, 3.0)
            q.setWorldTransform(head_transform, True)
            q.setOpacity(.32 * pose.fufu_nuzzle + .08 * pose.fufu_press)
            q.drawImage(*self.chin_shadow)
        q.end()
        _apply_multiply(p, bounds, shadow, receiver)

    def _hand_targets(self, pose, toy):
        return toy

    def draw(self, painter, pose, head_transform):
        toy = self._toy_transform(pose)
        grips = self._hand_targets(pose, toy)
        self.arms.draw_back(painter, pose, grips)
        if pose.fufu_show > 0:
            hands = self.arms.contact_positions(pose, grips)
            pocket = self.arms.pocket_clip(pose, grips) if pose.fufu_show < .98 else None
            bounds = toy.mapRect(_DESIGN).toAlignedRect().adjusted(-14, -14, 14, 18)
            self._cast_on_garment(painter, pose, toy, pocket, bounds)
            painter.save()
            if pocket is not None:
                painter.setClipPath(pocket, Qt.IntersectClip)
            # 100% 实体不透明绘制，下半身在进出期间由前景合拢双袖与袖兜遮掩，绝无半透明幽灵穿模
            self.toy.draw(painter, pose, toy)
            self._cast_on_plush(painter, pose, toy, head_transform, hands, bounds)
            painter.restore()
        self.arms.draw_front(painter, pose, grips)

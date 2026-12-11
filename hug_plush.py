"""Registered, independently pivoted ears and the sitting daytime fufu."""

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtGui import QImage, QPainter


_LEVELS = (64, 96, 144, 224, 336, 512, 768)
_BODY = QRectF(0, 0, 512, 512)
# Body, ears and the shadow reference share this 512-pixel drawing space.
# Each ear is painted beneath the crown with a hidden seam allowance.
_EARS = (
    (QRectF(32, 32, 256, 192), QPointF(183, 139)),
    (QRectF(240, 0, 256, 192), QPointF(339, 127)),
)


class HugPlush:
    def __init__(self, assets_dir):
        folder = Path(assets_dir)
        self.image = QImage(str(folder / "day-fufu.png")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied)
        atlas = QImage(str(folder / "day-fufu-layers.png")).convertToFormat(
            QImage.Format_ARGB32_Premultiplied)
        if (self.image.width() != 512 or self.image.height() != 512
                or atlas.height() != sum(_LEVELS) or atlas.width() != 3 * max(_LEVELS) // 2):
            raise ValueError("Incomplete daytime fufu artwork")
        self.levels = {}
        row = 0
        for size in _LEVELS:
            ear_w, ear_h = size // 2, 3 * size // 8
            self.levels[size] = (
                atlas.copy(QRect(0, row, size, size)),
                atlas.copy(QRect(size, row, ear_w, ear_h)),
                atlas.copy(QRect(size, row + ear_h, ear_w, ear_h)),
            )
            row += size

    def draw(self, painter, pose, transform):
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setWorldTransform(transform, True)
        device = painter.deviceTransform()
        height = 512 * math.hypot(device.m21(), device.m22())
        # Stay close to 1:1 through small pose changes. Each level was filtered
        # directly from the high-resolution painting in premultiplied alpha.
        size = next((s for s in _LEVELS if s >= height * .95), _LEVELS[-1])
        body, left, right = self.levels[size]
        angles = (pose.fufu_ear_l, pose.fufu_ear_r)
        for (bounds, pivot), image, angle in zip(_EARS, (left, right), angles):
            painter.save()
            painter.translate(pivot)
            painter.rotate(max(-9.0, min(9.0, angle)))
            painter.translate(-pivot)
            painter.drawImage(bounds, image)
            painter.restore()
        painter.drawImage(_BODY, body)
        painter.restore()


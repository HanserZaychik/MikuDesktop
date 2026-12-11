# -*- coding: utf-8 -*-
"""和服渲染管线共享基元与单向底座（彻底打破 rig / shelter_arm / painted_day_hug / seasonal_art 循环依赖）。"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen, QTransform

from app_paths import app_root

ASSETS = app_root() / "assets"

# The right sleeve's full registration tile in the 1154 x 1071 costume plate.
# It includes the top inner seam as well as the old fingers and trailing hem.
SLEEVE_TILE = QRect(709, 167, 411, 513)


def resolve_image_path(path: Path) -> Path:
    """原 PNG 缺失时自动回退读取同名 WebP（兼容开发态 PNG 与发布态 WebP）。"""
    path = Path(path)
    if path.is_file():
        return path
    webp = path.with_suffix(".webp")
    return webp if webp.is_file() else path


def body_pivot_y(pose) -> float:
    """站立期以脚底支撑为枢轴，拎起时枢轴随 carry_mix 上移至提手位。"""
    return 430 + (172 - 430) * pose.carry_mix


def body_matrix(pose) -> QTransform:
    pivot = body_pivot_y(pose)
    body = QTransform()
    body.translate(0.0, pose.bob * 512 / 300)
    body.translate(256.0, pivot)
    body.rotate(pose.body_angle)
    body.translate(-256.0, -pivot)
    return body


def costume_matrix(pose) -> QTransform:
    # Use the standing robe's breathing and horizontal turn at its seam.
    breath = 1.55 * pose.breath / 267
    turn = max(-1.0, min(1.0, pose.turn))
    narrow = 0.035 * abs(turn)
    shoulder_depth = (466.0 - 248.1) / 267
    shoulder_u = (310.2 - 110.0) / 292
    offset_y = turn * (shoulder_u - 0.5) * 1.8 * shoulder_depth
    return QTransform(
        1.0 - narrow,
        0.0,
        -4.0 * turn / 267,
        1.0 + breath,
        256.0 * narrow + 4.0 * turn * 466.0 / 267,
        offset_y - 466.0 * breath,
    ) * body_matrix(pose)


def load_sleeve_underpainting(directory: Path) -> QImage:
    directory = Path(directory)
    tile = resolve_image_path(directory / "sleeve-underpainting.png")
    if tile.is_file():
        image = QImage(str(tile))
        if image.size() == SLEEVE_TILE.size():
            return image
    atlas = QImage(str(resolve_image_path(directory / "sleep-sleeves.png")))
    if atlas.size().toTuple() != (1233, 1584):
        raise ValueError("Missing registered sleeve underpainting")
    return atlas.copy(SLEEVE_TILE)


@dataclass(frozen=True)
class SleeveCel:
    file: str
    phase: float
    rect: QRectF
    grip: QPointF
    shaft_top: QPointF | None


@lru_cache(maxsize=4)
def load_umbrella_drawings(directory: Path) -> tuple[SleeveCel, ...]:
    directory = Path(directory)
    sheet = directory / "umbrella-cels" / "rig.json"
    rows = json.loads(sheet.read_text(encoding="utf-8-sig"))["frames"]
    drawings = tuple(
        SleeveCel(
            row["file"],
            float(row["phase"]),
            QRectF(*row["rect"]),
            QPointF(*row["grip"]),
            QPointF(*row["shaft_top"]) if row.get("shaft_top") is not None else None,
        )
        for row in rows
    )
    if (
        len(drawings) < 2
        or drawings[0].phase != 0
        or drawings[-1].phase != 1
        or any(cel.rect.isEmpty() for cel in drawings)
        or any(a.phase >= b.phase for a, b in zip(drawings, drawings[1:], strict=False))
    ):
        raise ValueError(f"Invalid parasol exposure order in {sheet}")
    return drawings


def cel_at(opening: float, directory: Path = ASSETS) -> SleeveCel:
    """Select one opaque drawing. A reversed phase takes the same route home."""
    return min(load_umbrella_drawings(Path(directory)), key=lambda cel: abs(cel.phase - opening))


def local_grip(pose, opening: float, directory: Path = ASSETS) -> QPointF:
    return costume_matrix(pose).map(cel_at(opening, directory).grip)


def local_shaft_top(pose, opening: float, directory: Path = ASSETS) -> QPointF:
    cel = cel_at(opening, directory)
    matrix = costume_matrix(pose)
    if cel.shaft_top is None:
        # The upper pole overlaps the rounded cap of the pre-contact grip.
        return matrix.map(cel.grip) + QPointF(0.0, -18.0)
    return matrix.map(cel.shaft_top)


def smooth_phase(opening: float, start: float, end: float) -> float:
    u = min(1.0, max(0.0, (opening - start) / (end - start)))
    return u * u * (3.0 - 2.0 * u)


def ink_pen(color, width: float) -> QPen:
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def paint_bamboo_grip(p: QPainter, palm: QPointF, opening: float) -> None:
    """在手掌尚未包住伞柄的预备帧中，沿手掌锚点绘制对应深度与透明度的水彩竹柄。"""
    p.save()
    p.translate(palm)
    p.setOpacity(p.opacity() * smooth_phase(opening, 0.012, 0.12))
    radius = 1.75
    bamboo = QLinearGradient(-radius, 0.0, radius, 0.0)
    bamboo.setColorAt(0.0, QColor("#837c6f"))
    bamboo.setColorAt(0.48, QColor("#dbd1b7"))
    bamboo.setColorAt(1.0, QColor("#a39885"))
    p.setBrush(bamboo)
    p.setPen(ink_pen("#857b6f", 0.65))
    p.drawRoundedRect(QRectF(-radius, -18.4, 2.0 * radius, 34.5), radius, radius)
    p.restore()


def clear_cache() -> None:
    """释放公共伞具曝光表缓存。"""
    load_umbrella_drawings.cache_clear()

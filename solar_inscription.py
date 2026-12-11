"""Vertical ink lettering beside Miku, with a translucent rice-paper wash."""
from functools import lru_cache
import math
import random

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QFont, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen, QRadialGradient, QRawFont, QTransform)
from PySide6.QtWidgets import QWidget

from solar_terms import TERM_NAMES


# Mineral pigment in the loaded brush, followed by the lighter tail of the stroke.
PIGMENTS = {
    "lichun": ("#304d34", "#78994b"), "yushui": ("#27575a", "#689c99"),
    "jingzhe": ("#59405e", "#9d789f"), "petals": ("#673e48", "#c87e89"),
    "qingming": ("#314d47", "#78a88c"), "guyu": ("#454e24", "#92a34f"),
    "lixia": ("#22513f", "#57a374"), "xiaoman": ("#586028", "#a3a74f"),
    "mangzhong": ("#695021", "#c39644"), "summer": ("#78431b", "#cc8646"),
    "xiaoshu": ("#294e52", "#67a5aa"), "dashu": ("#76382c", "#c37654"),
    "liqiu": ("#644931", "#c19871"), "chushu": ("#654131", "#b77f62"),
    "bailu": ("#40585d", "#80a8ad"), "autumn": ("#74402c", "#b56c43"),
    "hanlu": ("#414b6a", "#8292b4"), "shuangjiang": ("#613740", "#a96374"),
    "lidong": ("#393e59", "#737b9c"), "xiaoxue": ("#36516b", "#779fba"),
    "daxue": ("#374669", "#909fc2"), "winter": ("#573744", "#a86e84"),
    "xiaohan": ("#355658", "#77a2a4"), "dahan": ("#44365a", "#9180ac"),
}

_WIDTH, _HEIGHT = 66, 143


def inscription_size(pet_width):
    width = max(35, min(72, round(pet_width * .20)))
    return QSize(width, round(width * _HEIGHT / _WIDTH))


def _tint(color, alpha):
    result = QColor(color)
    result.setAlpha(alpha)
    return result


@lru_cache(maxsize=1)
def _brush_font():
    # A 27-glyph OFL subset also works in the offscreen renderer, with no
    # dependency on the optional Windows Chinese handwriting language pack.
    from app_paths import app_root
    path = app_root() / "assets" / "solar-inscription" / "term-brush.ttf"
    return QRawFont(str(path), 72, QFont.PreferNoHinting)


def _soft_cloud(p, cx, cy, rx, ry, color, alpha):
    """绘制单团五阶柔和羽化的径向宣纸/水墨云晕。"""
    if alpha <= 0 or rx <= 0.5 or ry <= 0.5:
        return
    p.save()
    p.translate(cx, cy)
    p.scale(rx, ry)
    grad = QRadialGradient(QPointF(0.0, 0.0), 1.0)
    grad.setColorAt(0.0, _tint(color, alpha))
    grad.setColorAt(0.42, _tint(color, round(alpha * 0.86)))
    grad.setColorAt(0.68, _tint(color, round(alpha * 0.48)))
    grad.setColorAt(0.86, _tint(color, round(alpha * 0.14)))
    grad.setColorAt(1.0, _tint(color, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
    p.restore()


def _wash(p, rng, tail):
    # 多层有机羽化宣纸水墨云底：以连贯柔边宣纸云团铺底，避免平行竖线在深色壁纸下产生梳齿条码感，
    # 同时在深/浅桌面下均保持温润宣纸透底与高可读性。
    _soft_cloud(p, 32.5, 71.5, 28.0, 64.5, "#fcf7ea", 162)

    # 沿题字中轴交错叠加手绘感宣纸云团，让边缘自然起伏如宣纸晕染
    cloud_bands = (
        (27.0, 23.5, 22.0, "#fdf9ee", 112),
        (43.0, 25.5, 23.5, "#fbf4e3", 118),
        (60.0, 26.0, 24.5, "#fdf8eb", 120),
        (76.0, 26.5, 24.5, "#faf3e0", 116),
        (93.0, 25.5, 23.5, "#fcf7e9", 118),
        (108.5, 23.5, 21.0, "#faf2df", 108),
        (121.0, 19.5, 17.5, "#f9efd9", 96),
    )
    for y_base, rx_base, ry_base, tone, a_base in cloud_bands:
        cx = 32.5 + rng.uniform(-2.6, 2.6)
        cy = y_base + rng.uniform(-1.4, 1.4)
        rx = rx_base + rng.uniform(-1.5, 1.5)
        ry = ry_base + rng.uniform(-1.2, 1.2)
        _soft_cloud(p, cx, cy, rx, ry, tone, round(a_base * rng.uniform(0.92, 1.06)))

    # 极淡节气矿物尾色水晕，呼应书法墨色与花印
    for y_mist, rx_mist, ry_mist, a_mist in ((34.0, 20.0, 22.0, 18), (86.0, 21.0, 24.0, 16), (118.0, 16.0, 15.0, 20)):
        _soft_cloud(
            p,
            32.5 + rng.uniform(-4.5, 4.5),
            y_mist + rng.uniform(-3.0, 3.0),
            rx_mist,
            ry_mist,
            tail,
            a_mist,
        )

    # 极细腻低透明度宣纸纤维短丝（自然散落微斜方向，保留纸感且杜绝平行条纹）
    for _ in range(22):
        x = rng.uniform(11.0, 54.0)
        y = rng.uniform(16.0, 122.0)
        angle = rng.uniform(-math.pi, math.pi)
        length = rng.uniform(2.2, 6.4)
        dx = math.cos(angle) * length
        dy = math.sin(angle) * length
        mx = x + dx * 0.5 + rng.uniform(-0.8, 0.8)
        my = y + dy * 0.5 + rng.uniform(-0.8, 0.8)
        fiber = QPainterPath(QPointF(x, y))
        fiber.quadTo(mx, my, x + dx, y + dy)
        tone = tail if rng.random() < 0.65 else "#e7dac0"
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(_tint(tone, rng.randint(9, 19)), rng.uniform(0.30, 0.55), Qt.SolidLine, Qt.RoundCap))
        p.drawPath(fiber)


def _character(p, glyph, center, angle, ink, tail, rng):
    font = _brush_font()
    indices = font.glyphIndexesForString(glyph)
    if not indices or not indices[0]:
        return
    outline = font.pathForGlyph(indices[0])
    rect = outline.boundingRect()
    if rect.isEmpty():
        return
    scale = min(45 / rect.width(), 47 / rect.height())
    matrix = QTransform()
    matrix.translate(*center)
    matrix.rotate(angle)
    matrix.scale(scale, scale)
    matrix.translate(-rect.center().x(), -rect.center().y())
    path = matrix.map(outline)
    box = path.boundingRect()
    pigment = QLinearGradient(box.topLeft(), box.bottomRight())
    pigment.setColorAt(0., QColor(tail).darker(119))
    pigment.setColorAt(.36, QColor(ink))
    pigment.setColorAt(.71, QColor(ink).lighter(108))
    pigment.setColorAt(1., QColor(tail).darker(124))
    # Rice sizing catches a tiny pale lip; no dark outline around the calligraphy.
    p.setPen(QPen(QColor(255,252,236,160), 1.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(pigment)
    p.drawPath(path)
    p.save()
    p.setClipPath(path)
    for _ in range(44):
        x = rng.uniform(box.left(), box.right())
        y = rng.uniform(box.top(), box.bottom())
        p.setPen(QPen(_tint("#f4eacf", rng.randint(30, 92)), rng.uniform(.32, .65)))
        p.drawLine(QPointF(x, y), QPointF(x+rng.uniform(-1.8,.8), y+rng.uniform(.8, 4.2)))
    p.restore()


def _seal(p, ink, tail):
    # A small carved blossom ties the lettering to the flowers on Miku's kimono.
    p.save()
    p.translate(30.5, 122.5)
    p.rotate(-4)
    p.setPen(Qt.NoPen)
    p.setBrush(_tint(QColor(tail).darker(120), 234))
    p.drawRoundedRect(QRectF(-6.6,-6.6,13.2,13.2), 1.75, 1.2)
    p.setPen(QPen(_tint(ink,170), .45))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(-5.7,-5.7,11.4,11.4), 1., .8)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#fff4df"))
    for _ in range(5):
        p.drawEllipse(QRectF(-.78,-4.2,1.55,2.85))
        p.rotate(72)
    p.drawEllipse(QPointF(),.81,.81)
    p.restore()


@lru_cache(maxsize=64)
def _ink_image(key, native_width):
    # Cache at physical resolution. Art and grain use fixed design coordinates
    # so crossing a high-DPI monitor never changes the lettering or its texture.
    width = max(104, native_width)
    image = QImage(width, round(width*_HEIGHT/_WIDTH), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    rng = random.Random(key)
    ink, tail = PIGMENTS[key]
    with QPainter(image) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.scale(width/_WIDTH, width/_WIDTH)
        _wash(p, rng, tail)
        first, second = TERM_NAMES[key]
        _character(p, first, (34., 36.), -3.5, ink, tail, rng)
        _character(p, second, (30.5, 87.), .5, ink, tail, rng)
        _seal(p, ink, tail)
    if width != native_width:
        image = image.scaledToWidth(native_width, Qt.SmoothTransformation)
    return image


def _paint(painter, key, rect):
    if key in PIGMENTS:
        width = max(1, round(rect.width()*painter.device().devicePixelRatioF()))
        painter.drawImage(QRectF(rect), _ink_image(key, width))


def paint_preview_inscription(painter, pet_width, key, *, reserved_left=0):
    """The painter's origin is at the actor's left edge, after any preview margin."""
    if key in PIGMENTS:
        size = inscription_size(pet_width)
        if reserved_left:
            width = max(1, min(size.width(), reserved_left-4))
            size = QSize(width, round(width*_HEIGHT/_WIDTH))
            x = -width-2
        else:
            x = 5
        _paint(painter, key, QRect(QPoint(x, round(pet_width*.16)), size))


def inscription_geometry(pet, size, screen, avoid=(), peek=""):
    """Choose the nearest free margin, in global Qt logical coordinates."""
    area = screen.adjusted(3, 3, -3, -3)
    gap = max(2, round(pet.width()*.014))
    right = pet.right()+gap
    left = pet.left()-size.width()-gap
    if peek == "left":
        right = pet.left()+round(pet.width()*.33)
    elif peek == "right":
        left = pet.right()-round(pet.width()*.33)-size.width()
    sides = (left, right) if peek == "right" else (right, left)
    top = pet.top()+round(pet.width()*.16)
    # A top-edge player or bubble can occupy the open side. Slide down its
    # outer edge before letting the paper overlap the character.
    heights = [top]+[y for r in avoid for y in (r.bottom()+gap+1, r.top()-size.height()-gap)]
    best, lowest = QRect(), None
    for x in sides:
        for y in heights:
            px = max(area.left(), min(x, area.right()-size.width()+1))
            py = max(area.top(), min(y, area.bottom()-size.height()+1))
            rect = QRect(QPoint(px,py), size)
            overlap = sum(rect.intersected(r).width()*rect.intersected(r).height() for r in avoid)
            score = (overlap > 0, abs(px-x), overlap, abs(py-top))
            if lowest is None or score < lowest:
                best, lowest = rect, score
            if score == (False,0,0,0):
                return best
    return best


class TermInscription(QWidget):
    """A click-through, non-activating annotation owned by the pet window."""
    def __init__(self, pet, avoid=()):
        super().__init__(pet, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.pet, self.avoid = pet, tuple(avoid)
        self.key = ""
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        for window in (pet, *self.avoid):
            window.installEventFilter(self)

    def set_term(self, key):
        term = key if key in PIGMENTS else ""
        if self.key != term:
            self.key = term
            self.setAccessibleName(TERM_NAMES.get(term,""))
            self.setWindowTitle(TERM_NAMES.get(term,"节气"))
            self.update()
        self._sync()

    def _sync(self):
        if not self.key or not self.pet.isVisible():
            self.hide()
            return
        area = self.pet.area()
        size = inscription_size(self.pet.width())
        occupied = [w.frameGeometry().adjusted(-2,-2,2,2) for w in self.avoid if w.isVisible()]
        edge = getattr(self.pet, "edge", None)
        peek = edge.kind if edge and getattr(edge, "painted_age", 0.) >= .6 else ""
        rect = inscription_geometry(self.pet.frameGeometry(), size, area, occupied, peek)
        if self.geometry() != rect:
            self.setGeometry(rect)
        if not self.isVisible():
            self.show()

    def eventFilter(self, watched, event):
        if self.key and event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show,
                                          QEvent.Hide, QEvent.Type.ScreenChangeInternal):
            if watched is self.pet and event.type() == QEvent.Hide:
                self.hide()
            else:
                self._sync()
        return super().eventFilter(watched, event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            _paint(p, self.key, self.rect())

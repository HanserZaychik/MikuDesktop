"""Standing kimono sleeves, clasped cuddle hands, and arm joints of the plush hug."""
import math
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPolygonF, QTransform, QVector3D)


_FORMAT = QImage.Format_ARGB32_Premultiplied
_BODY = QRectF(110, 199, 292, 267)
_SX, _SY = 292 / 1154, 267 / 1071
_WRIST = (234, 440)


def _ease(value):
    value = min(1., max(0., value))
    return value * value * (3 - 2 * value)


def _point(x, y):
    """Register a point in the original kimono painting onto the puppet."""
    return QPointF(110 + (x - 50) * _SX, 199 + (y - 108) * _SY)


def _side(path, right):
    if not right:
        return path
    return QTransform(-1, 0, 0, 1, 1254, 0).map(path)


def _sleeve_outline():
    path = QPainterPath(QPointF(86, 303))
    path.lineTo(364, 301)
    path.cubicTo(388, 306, 424, 314, 448, 289)
    path.cubicTo(445, 332, 428, 419, 446, 469)
    path.cubicTo(427, 520, 401, 583, 370, 637)
    path.cubicTo(333, 699, 279, 746, 226, 782)
    path.lineTo(164, 807)
    path.lineTo(81, 797)
    path.closeSubpath()
    return path


def _exposed_outline():
    path = QPainterPath(QPointF(65, 301))
    path.lineTo(362, 301)
    path.cubicTo(391, 314, 411, 311, 430, 306)
    path.cubicTo(390, 365, 367, 444, 339, 530)
    path.cubicTo(304, 628, 234, 736, 164, 802)
    path.lineTo(65, 802)
    path.closeSubpath()
    return path


def _hand_outline():
    path = QPainterPath(QPointF(217, 411))
    path.cubicTo(229, 419, 242, 445, 249, 466)
    path.cubicTo(240, 476, 223, 483, 215, 497)
    path.cubicTo(209, 504, 204, 515, 197, 515)
    path.cubicTo(189, 514, 190, 505, 191, 497)
    path.lineTo(190, 495)
    path.lineTo(182, 507)
    path.lineTo(180, 524)
    path.lineTo(108, 529)
    path.lineTo(105, 448)
    path.lineTo(160, 439)
    path.cubicTo(183, 427, 201, 418, 217, 411)
    path.closeSubpath()
    return path


def _lining_outline():
    path = QPainterPath(QPointF(197, 424))
    path.quadTo(200, 405, 209, 405)
    path.quadTo(230, 408, 249, 463)
    path.quadTo(260, 500, 264, 532)
    path.quadTo(252, 585, 229, 622)
    path.quadTo(208, 592, 195, 554)
    path.quadTo(184, 511, 191, 473)
    path.closeSubpath()
    return path


def _resolve_image_path(path: Path) -> Path:
    """原 PNG 缺失时自动回退读取同名 WebP。"""
    if path.is_file():
        return path
    webp = path.with_suffix(".webp")
    return webp if webp.is_file() else path


def _feathered_fold_art(assets_dir, fold_path=None):
    """对前臂袖根左端的封闭圆头做平滑渐隐羽化，使其无缝融进同花色的后袖布料。"""
    src = Path(fold_path) if fold_path is not None else _resolve_image_path(Path(assets_dir) / "hug-folded-sleeve.png")
    raw = QImage(str(src)).convertToFormat(_FORMAT)
    if raw.isNull():
        raise ValueError("The folded kimono sleeve is missing")
    p = QPainter(raw)
    p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    fade = QLinearGradient(28, 0, 128, 0)
    fade.setColorAt(0.0, QColor(0, 0, 0, 0))
    fade.setColorAt(0.45, QColor(0, 0, 0, 140))
    fade.setColorAt(1.0, QColor(0, 0, 0, 255))
    p.fillRect(QRectF(0, 0, 132, raw.height()), fade)
    p.end()
    return raw


def _clasped_hand_art(assets_dir):
    """提取原画圆润手背拢握小手，消除翻转摊开手掌造成的反关节伪人感。"""
    plate = QImage(str(_resolve_image_path(Path(assets_dir) / "sleep-bed.png"))).convertToFormat(_FORMAT)
    if plate.isNull():
        raise ValueError("Missing sleep-bed.png for clasped hand reference")
    path = QPainterPath(QPointF(423, 628))
    path.cubicTo(421, 613, 427, 593, 441, 585)
    path.cubicTo(452, 579, 472, 585, 485, 593)
    path.cubicTo(493, 598, 498, 603, 498, 608)
    path.cubicTo(492, 614, 490, 625, 487, 635)
    path.cubicTo(485, 643, 477, 645, 464, 644)
    path.cubicTo(448, 644, 434, 638, 423, 628)
    path.closeSubpath()
    image = QImage(80, 68, _FORMAT)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    painter.translate(-420, -580)
    painter.setClipPath(path)
    painter.drawImage(0, 0, plate)
    painter.end()
    return tuple(image.scaledToWidth(w, Qt.SmoothTransformation) for w in (20, 32, 52)) + (image,)


def _cut(image, mask):
    bounds = mask.boundingRect().toAlignedRect().adjusted(-2, -2, 2, 2)
    piece = QImage(bounds.size(), _FORMAT)
    piece.fill(Qt.transparent)
    painter = QPainter(piece)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(-bounds.x(), -bounds.y())
    painter.setClipPath(mask)
    painter.drawImage(50, 108, image)
    painter.end()
    return piece, bounds


@dataclass
class _Sleeve:
    cloth: QImage
    turned: QImage
    bounds: QRect
    open_hand: tuple
    hand_box: QRectF
    rest_wrist: QPointF
    vertices: tuple
    patches: tuple


@dataclass
class _Arm:
    shoulder: QPointF
    elbow: QPointF
    wrist: QPointF
    pad: QPointF
    shoulder_z: float
    elbow_z: float
    wrist_z: float
    turn: float
    grip: float
    fold: float


class HugArms:
    UPPER_LENGTH = 36.0
    FORE_LENGTH = 33.0

    def __init__(self, assets_dir, body, *, skin_assets_dir=None, bare_body=None):
        skin_dir = Path(skin_assets_dir) if skin_assets_dir else None
        native_fold_path = None
        if skin_dir is not None:
            cand_fold = skin_dir / "hug_folded_sleeve.webp"
            if cand_fold.is_file():
                native_fold_path = cand_fold
        custom_back = None
        if isinstance(bare_body, QImage) and not bare_body.isNull() and bare_body.size() == body.size():
            custom_back = bare_body.convertToFormat(_FORMAT)
        elif skin_dir is not None:
            cand_bare = skin_dir / "bare_body.webp"
            if cand_bare.is_file():
                loaded_bare = QImage(str(cand_bare))
                if not loaded_bare.isNull() and loaded_bare.size() == body.size():
                    custom_back = loaded_bare.convertToFormat(_FORMAT)

        self.has_native_fold = native_fold_path is not None
        use_native_skin = self.has_native_fold or custom_back is not None
        self.back = custom_back.copy() if custom_back is not None else body.copy()
        self.sleeves = []
        self.fold = _feathered_fold_art(assets_dir, fold_path=native_fold_path)
        self.fold_levels = tuple(self.fold.scaledToWidth(w, Qt.SmoothTransformation)
                                 for w in (96, 192, 320)) + (self.fold,)
        self.clasped_hands = _clasped_hand_art(assets_dir)
        back = None
        if custom_back is None:
            back = QPainter(self.back)
            back.setRenderHint(QPainter.Antialiasing)
            back.translate(-50, -108)
            back.setCompositionMode(QPainter.CompositionMode_Clear)
        for right in (False, True):
            if back is not None:
                back.fillPath(_side(_exposed_outline(), right), Qt.black)
            hand_mask = _side(_hand_outline(), right)
            hand_bounds = hand_mask.boundingRect().toAlignedRect().adjusted(-2, -2, 2, 2)
            hand_name = "hug-right-hand.png" if right else "hug-left-hand.png"
            hand = QImage(str(_resolve_image_path(Path(assets_dir) / hand_name))).convertToFormat(_FORMAT)
            if hand.isNull():
                raise ValueError(f"The registered kimono hand is missing: {hand_name}")
            cloth, bounds = _cut(body, _side(_sleeve_outline(), right))
            donor_x = 1254 - 403 if right else 294
            panel = _side(_lining_outline(), right)
            patch = QPainter(cloth)
            patch.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            patch.translate(-bounds.x(), -bounds.y())
            patch.setCompositionMode(QPainter.CompositionMode_Clear)
            patch.fillPath(hand_mask, Qt.black)
            patch.setCompositionMode(QPainter.CompositionMode_SourceOver)
            patch.setClipPath(hand_mask)
            if use_native_skin:
                # 皮肤原生袖体严禁混入春装藕灰内衬 #b4aebc：改为从同侧本衣袖布无缝采样并微压暗影。
                patch.setClipPath(panel, Qt.IntersectClip)
                patch.drawImage(panel.boundingRect(), body, QRectF(donor_x - 50, 394 - 108, 109, 218))
                patch.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                patch.fillRect(panel.boundingRect(), QColor(156, 144, 128, 36))
            else:
                lining = QLinearGradient(0, 419, 0, 517)
                lining.setColorAt(0, QColor("#b4aebc"))
                lining.setColorAt(1, QColor("#cec7d1"))
                patch.fillPath(panel, lining)
            patch.end()

            turned = cloth.copy()
            rolled = QPainter(turned)
            rolled.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            rolled.translate(-bounds.x(), -bounds.y())
            rolled.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            rolled.setClipPath(panel)
            rolled.drawImage(panel.boundingRect(), body, QRectF(donor_x - 50, 394 - 108, 109, 218))
            rolled.end()

            x = 1254 - _WRIST[0] if right else _WRIST[0]
            original_wrist = _point(x, _WRIST[1])
            corner = _point(hand_bounds.x(), hand_bounds.y()) - original_wrist
            hand_box = QRectF(corner.x(), corner.y(), hand_bounds.width() * _SX, hand_bounds.height() * _SY)
            open_levels = tuple(hand.scaledToWidth(w, Qt.SmoothTransformation)
                                for w in (16, 28, 48)) + (hand,)
            vertices, patches = self._cloth_mesh(bounds)
            self.sleeves.append(_Sleeve(cloth, turned, bounds, open_levels, hand_box,
                                        original_wrist, vertices, patches))
        if back is not None:
            back.end()

    @staticmethod
    def _cloth_mesh(bounds):
        cols, rows = 7, 12
        w, h = bounds.width() / cols, bounds.height() / rows
        vertices = tuple(_point(bounds.x() + i * w, bounds.y() + j * h)
                         for j in range(rows + 1) for i in range(cols + 1))
        cells = []
        for j in range(rows):
            for i in range(cols):
                a = j * (cols + 1) + i
                uv = QRectF(i * w, j * h, w, h)
                local = QRectF(0, 0, w, h)
                poly = QPolygonF([local.topLeft(), local.topRight(), local.bottomRight(), local.bottomLeft()])
                cells.append(((a, a + 1, a + cols + 2, a + cols + 1), poly, uv))
        return vertices, tuple(cells)

    @staticmethod
    def garment_transform(pose):
        k = 1.55 * pose.breath / _BODY.height()
        return QTransform(1, 0, 0, 1 + k, 0, -_BODY.bottom() * k)

    @staticmethod
    def _solve(shoulder, goal, depth, side):
        upper, fore = HugArms.UPPER_LENGTH, HugArms.FORE_LENGTH
        axis = QVector3D(goal.x() - shoulder.x(), goal.y() - shoulder.y(), depth)
        distance = min(upper + fore - 1.5, max(abs(upper - fore) + 2.0, axis.length()))
        axis.normalize()
        wrist = axis * distance
        pole = QVector3D(22 if side else -22, 42, -30)
        normal = (pole - axis * QVector3D.dotProduct(pole, axis)).normalized()
        along = (upper * upper - fore * fore + distance * distance) / (2 * distance)
        elbow = axis * along + normal * math.sqrt(max(0., upper * upper - along * along))
        return (shoulder + QPointF(elbow.x(), elbow.y()), elbow.z(),
                shoulder + QPointF(wrist.x(), wrist.y()), wrist.z())

    def _joints(self, pose, toy):
        breathing = self.garment_transform(pose)
        # 双手初段先在怀前合拢成温暖袖兜，随玩偶捧出自然分托于玩偶两侧腰腹
        contacts = (toy.map(QPointF(132, 392)),
                    toy.map(QPointF(380, 386)))
        arms = []
        for side, sleeve in enumerate(self.sleeves):
            support = getattr(pose, "fufu_support", None)
            g = support if not side and support is not None else pose.fufu_grip
            fold = _ease((g - .12) / .44)
            sign = -1 if side else 1
            shoulder = breathing.map(QPointF(313 if side else 199, 245))
            rest = breathing.map(sleeve.rest_wrist)
            offset = QPointF(sign * 10, -2)
            # 合拢袖兜位置：自然落在胸前花朵腰封下方，保持手肘微屈与柔和振袖弧线
            pocket_wrist = QPointF(266. if side else 246., 302.)
            follow = _ease((pose.fufu_show * .65 + .35 * pose.fufu_lift - .06) / .84)
            reach = contacts[side] - offset - shoulder
            radial = math.hypot(reach.x(), reach.y())
            if radial > 66:
                reach *= 66 / radial
            aim = pocket_wrist + (shoulder + reach - pocket_wrist) * follow
            aim.setX(max(263., aim.x()) if side else min(249., aim.x()))
            goal = rest + (aim - rest) * g
            depth = g * (8.5 + 6.5 * math.sin(math.pi * g))
            elbow, ez, wrist, wz = self._solve(shoulder, goal, depth, side)
            turn = ((-12 if side else 12) + (-14 if side else 14) * pose.fufu_lift) * g
            arms.append(_Arm(shoulder, elbow, wrist, wrist + offset * g, 0., ez, wz, turn, g, fold))
        return arms

    def contact_positions(self, pose, toy_transform):
        return tuple(arm.pad for arm in self._joints(pose, toy_transform))

    def pocket_clip(self, pose, toy_transform):
        """在玩偶从合拢的怀袖中捧出/放回阶段，以双臂袖兜中线作为实体遮挡边界（零下沿漏边、零半透明穿模）。"""
        arms = self._joints(pose, toy_transform)
        base_y = max(arms[0].wrist.y(), arms[1].wrist.y()) - 4.0 + 28.0 * _ease((pose.fufu_show - .32) / .58)
        path = QPainterPath(QPointF(0, 0))
        path.lineTo(512, 0)
        path.lineTo(512, arms[1].elbow.y() + 2)
        path.quadTo(336, base_y + 3, 256, base_y + 5)
        path.quadTo(176, base_y + 3, 0, arms[0].elbow.y() + 2)
        path.closeSubpath()
        return path

    @staticmethod
    def _fold_transform(arm, side):
        delta = arm.wrist - arm.elbow
        length = math.hypot(delta.x(), delta.y())
        sign = -1 if side else 1
        normal = QPointF(-delta.y(), delta.x()) * (sign / max(1.e-5, length))
        across = normal * .096 + QPointF(0, .036)
        tr = QTransform(delta.x() / 519, delta.y() / 519, across.x(), across.y(),
                        arm.elbow.x(), arm.elbow.y())
        tr.translate(-73, -60)
        return tr

    def _back_sleeve(self, p, sleeve, arm, pose):
        breathing = self.garment_transform(pose)
        shoulder = arm.shoulder
        rest = breathing.map(sleeve.rest_wrist) - shoulder
        seam = arm.wrist + (arm.elbow - arm.wrist) * (.82 * arm.fold) - shoulder
        radius = math.hypot(rest.x(), rest.y())
        reach = math.hypot(seam.x(), seam.y())
        turn = math.atan2(rest.x() * seam.y() - rest.y() * seam.x(),
                          rest.x() * seam.x() + rest.y() * seam.y())
        destinations = []
        for vertex in sleeve.vertices:
            v = breathing.map(vertex) - shoulder
            r = math.hypot(v.x(), v.y())
            if r < 1.e-6:
                destinations.append(shoulder + v)
                continue
            shortened = r + (reach - radius) * min(1., r / radius)
            drape = 1 - .44 * _ease((r - radius) / 75)
            angle = turn * (.86 + .14 * _ease(r / radius)) * drape
            c, s = math.cos(angle) * shortened / r, math.sin(angle) * shortened / r
            destinations.append(shoulder + QPointF(v.x() * c - v.y() * s, v.x() * s + v.y() * c))
        roll = _ease((arm.grip - .14) / .42)
        bounds = sleeve.bounds
        axis = 184 + 92 * roll
        if sleeve is self.sleeves[1]:
            width = max(0, bounds.right() - (1254 - axis) + 1)
            cover = QRectF(bounds.width() - width, 400 - bounds.y(), width, 230)
        else:
            cover = QRectF(0, 400 - bounds.y(), max(0, axis - bounds.x()), 230)
        # 待机摊开的手在向内转袖时实体缩进袖口遮罩内（不画半透明幽灵残手）
        retract = _ease((arm.grip - .02) / .30)
        if retract < .995:
            p.save()
            right_side = sleeve is self.sleeves[1]
            # 裁剪在袖口外侧可见区，手向袖内回缩自然被袖口挡住
            cuff_x = destinations[4 * 8 + (0 if right_side else 7)].x()
            clip_box = QRectF(arm.wrist.x() - 2, 0, 512, 512) if right_side else QRectF(0, 0, arm.wrist.x() + 2, 512)
            p.setClipRect(clip_box, Qt.IntersectClip)
            slide = (-14.0 if right_side else 14.0) * retract
            p.translate(arm.wrist.x() + slide, arm.wrist.y() - 3.0 * retract)
            p.rotate((-16 if right_side else 16) * retract)
            box = sleeve.hand_box
            device = p.deviceTransform()
            footprint = max(box.width() * math.hypot(device.m11(), device.m12()),
                            box.height() * math.hypot(device.m21(), device.m22()))
            art = next((im for im in sleeve.open_hand if im.width() >= footprint), sleeve.open_hand[-1])
            p.drawImage(box, art)
            p.restore()
        for ids, src_poly, uv in sleeve.patches:
            dest = QPolygonF([destinations[index] for index in ids])
            transform = QTransform()
            if not QTransform.quadToQuad(src_poly, dest, transform):
                continue
            p.save()
            p.setWorldTransform(transform, True)
            source = uv.adjusted(-.36, -.36, .36, .36)
            origin = uv.topLeft()
            p.drawImage(source.translated(-origin), sleeve.cloth, source)
            if roll:
                cuff = source.intersected(cover)
                if not cuff.isEmpty():
                    p.drawImage(cuff.translated(-origin), sleeve.turned, cuff)
            p.restore()

    def draw_back(self, painter, pose, toy_transform):
        painter.save()
        painter.setWorldTransform(self.garment_transform(pose), True)
        painter.drawImage(_BODY, self.back)
        painter.restore()
        for sleeve, arm in zip(self.sleeves, self._joints(pose, toy_transform)):
            self._back_sleeve(painter, sleeve, arm, pose)

    def _forearm(self, p, arm, side, front_rim=False):
        delta = arm.wrist - arm.elbow
        length = math.hypot(delta.x(), delta.y())
        if length < .15 or arm.fold <= .005:
            return
        p.save()
        p.setOpacity(_ease(arm.fold / .32))
        p.setWorldTransform(self._fold_transform(arm, side), True)
        if front_rim:
            p.setClipRect(QRectF(470, 0, 122, 148), Qt.IntersectClip)
        device = p.deviceTransform()
        footprint = 640 * math.hypot(device.m11(), device.m12())
        texture = next((level for level in self.fold_levels if level.width() >= footprint), self.fold)
        p.drawImage(QRectF(0, 0, 640, 256), texture)
        p.restore()

    def _clasped_hand(self, p, arm, side, emerge=1.0):
        # 小手保持实体不透明，在玩偶躯干升入两袖之间时从袖口内自然探出托住两侧
        slide_out = _ease((arm.fold - .28) / .42) * _ease((emerge - .22) / .42)
        if slide_out <= .01:
            return
        p.save()
        p.translate(arm.wrist)
        if side:
            p.scale(-1, 1)
        delta = arm.wrist - arm.elbow
        fore_deg = math.degrees(math.atan2(delta.y(), abs(delta.x()) + 1e-4))
        p.rotate(fore_deg * .55 - 8.0)
        # 仅允许袖口向右（内侧）探出，未伸出部分藏在 front_rim 袖口内侧
        p.setClipRect(QRectF(-2.5, -24.0, 28.0, 48.0), Qt.IntersectClip)
        inset = -13.0 * (1.0 - slide_out)
        target_rect = QRectF(-4.5 + inset, -10.5, 23.5, 20.0)
        device = p.deviceTransform()
        footprint = target_rect.width() * math.hypot(device.m11(), device.m12())
        art = next((im for im in self.clasped_hands if im.width() >= footprint), self.clasped_hands[-1])
        p.drawImage(target_rect, art)
        p.restore()

    def draw_front(self, painter, pose, toy_transform):
        for side, (sleeve, arm) in enumerate(zip(self.sleeves, self._joints(pose, toy_transform))):
            self._forearm(painter, arm, side)
            self._clasped_hand(painter, arm, side, emerge=pose.fufu_show)
            self._forearm(painter, arm, side, front_rim=True)

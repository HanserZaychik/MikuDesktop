"""Sleeping Miku, assembled from the daily puppet's original closed-eye head."""
import json
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPolygonF, QTransform

from render_effects import apply_directional_rim_light, draw_contact_shadow


SLEEP_SECONDS = 16.0
_FORMAT = QImage.Format_ARGB32_Premultiplied
_UNIT = QPolygonF([QPointF(0, 0), QPointF(1, 0), QPointF(1, 1), QPointF(0, 1)])


def bed_transform(size):
    """Map the 1536 × 1024 bed illustration to the pet's logical pixels."""
    scale = size*.92/1536
    view = QTransform()
    view.translate((size-1536*scale)/2, size*.97+5-1024*scale)
    view.scale(scale, scale)
    return view


def _falloff(x, y, cx, cy, rx, ry, core=.15):
    r = math.hypot((x-cx)/rx, (y-cy)/ry)
    t = min(1., max(0., (1.-r)/(1.-core)))
    return t*t*(3.-2.*t)


def _timber():
    path = QPainterPath()
    for points in (
        [(0, 0), (498, 0), (498, 145), (322, 180), (181, 240),
         (66, 390), (66, 700), (0, 802)],
        [(0, 686), (240, 744), (432, 801), (768, 890), (1092, 941),
         (1240, 967), (1251, 1024), (0, 1024)],
        [(1193, 1024), (1193, 810), (1270, 709), (1375, 656),
         (1455, 540), (1500, 479), (1536, 478), (1536, 1024)],
    ):
        path.addPolygon(QPolygonF([QPointF(x,y) for x,y in points]))
        path.closeSubpath()
    return path


def _plush_outline():
    # The head passes behind these embroidered ears when she nuzzles the toy.
    # The boundary follows the ink on the registered 1536 x 1024 bed plate.
    path = QPainterPath(QPointF(351, 401))
    path.cubicTo(330, 385, 330, 357, 346, 340)
    path.cubicTo(368, 319, 398, 330, 417, 347)
    path.cubicTo(427, 357, 435, 367, 441, 381)
    path.cubicTo(485, 366, 521, 369, 556, 399)
    path.cubicTo(580, 414, 597, 432, 601, 461)
    path.cubicTo(615, 477, 628, 498, 625, 517)
    path.cubicTo(626, 539, 581, 559, 548, 574)
    path.lineTo(516, 607)
    path.lineTo(433, 608)
    path.lineTo(397, 566)
    path.cubicTo(370, 556, 356, 529, 359, 480)
    path.cubicTo(328, 495, 298, 487, 282, 473)
    path.cubicTo(262, 451, 263, 427, 282, 411)
    path.cubicTo(301, 395, 328, 394, 351, 401)
    path.closeSubpath()
    return path


def _neckline(plate):
    # Skin between the two collar leaves belongs to the pajama torso. Keep the
    # contact shadow there as the chin lifts, including at the high breath pose.
    neck = QPainterPath(QPointF(581,377))
    neck.cubicTo(589,366,598,348,605,334)
    neck.cubicTo(627,336,649,346,657,356)
    neck.cubicTo(656,362,655,370,652,376)
    neck.cubicTo(641,392,630,411,623,422)
    neck.cubicTo(607,409,583,397,585,385)
    neck.quadTo(586,379,581,377)
    shadow = QLinearGradient(606,367,627,420)
    shadow.setColorAt(0,QColor("#e2adab"))
    shadow.setColorAt(.46,QColor("#f2c8be"))
    shadow.setColorAt(1,QColor("#ffe9da"))
    painter = QPainter(plate)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.fillPath(neck,shadow)
    painter.end()


class SleepPerformance:
    def __init__(self, assets_dir, puppet=None):
        assets_dir = Path(assets_dir)
        self.directory = assets_dir
        self.plate = QImage(str(assets_dir/"sleep-bed.png")).convertToFormat(_FORMAT)
        if self.plate.size().toTuple() != (1536, 1024):
            raise ValueError("The sleeping backplate must match its 1536 x 1024 registration")
        _neckline(self.plate)
        if puppet is not None:
            self.head = puppet.parts["head_closed"]
        else:
            config = json.loads((assets_dir/"rig.json").read_text(encoding="utf-8"))
            atlas = QImage(str(assets_dir/config["image"]))
            self.head = atlas.copy(*config["parts"]["head_closed"]["source"]).convertToFormat(_FORMAT)
        if self.head.isNull():
            raise ValueError("The daily puppet's closed-eye head is missing")
        # 优先使用无硬发箍/春花/流苏的纯净睡眠闭眼头用于床铺绘制，同时保留 self.head 指向原图以兼容外部契约。
        sleep_head_path = self.directory / "head_closed_sleep.webp"
        pure_head = QImage(str(sleep_head_path)) if sleep_head_path.is_file() else QImage()
        if not pure_head.isNull() and pure_head.size() == self.head.size():
            self.sleep_head = pure_head.convertToFormat(_FORMAT)
        else:
            self.sleep_head = self.head
        mask = _plush_outline()
        self.front_rect = mask.boundingRect().toAlignedRect().adjusted(-2,-2,2,2)
        self.front = QImage(self.front_rect.size(), _FORMAT)
        self.front.fill(Qt.transparent)
        p = QPainter(self.front)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(-self.front_rect.topLeft())
        p.setClipPath(mask)
        p.drawImage(0, 0, self.plate)
        p.end()
        self.nodes, self.cells = self._mesh()
        self._last_render_key = None
        self._last_render_cues = None
        self._last_image = QImage()
        self._rim_buffers = {}

    def clear_buffers(self):
        """显式释放睡眠态静息同构帧缓存与轮廓光工作缓冲。"""
        self._last_render_key = None
        self._last_render_cues = None
        self._last_image = QImage()
        self._rim_buffers.clear()

    def _mesh(self):
        # Pin rail-adjacent cells, so their ink lines cannot flex with bedding.
        cols, rows = 24, 18
        timber = _timber()
        nodes, cells, pinned = [], [], set()
        for j in range(rows+1):
            for i in range(cols+1):
                x,y = i*1536/cols, j*1024/rows
                toy = _falloff(x,y,478,490,247,217,.59)
                shoulder = _falloff(x,y,656,489,198,184,.08)
                chest = _falloff(x,y,817,548,395,228,.12)
                hem = _falloff(x,y,999,666,383,218)
                hair = (_falloff(x,y,249,562,157,257)
                        + _falloff(x,y,931,335,340,117))
                ear = _falloff(x,y,373,360,82,82,.12)
                nodes.append((x,y,toy,shoulder,chest,hem,hair,ear))
        for j in range(rows):
            for i in range(cols):
                idx = j*(cols+1)+i
                indices = (idx, idx+1, idx+cols+2, idx+cols+1)
                bounds = QRectF(i*1536/cols, j*1024/rows, 1536/cols, 1024/rows)
                if timber.intersects(bounds):
                    pinned.update(indices)
                # A little overlapping coverage prevents transparent hairline
                # seams at subpixel translations between neighbouring quads.
                sx, sy = bounds.width(), bounds.height()
                source = bounds.adjusted(-.035*sx, -.035*sy, .035*sx, .035*sy)
                source = source.intersected(QRectF(self.plate.rect()))
                unit = QRectF((source.x()-bounds.x())/sx, (source.y()-bounds.y())/sy,
                              source.width()/sx, source.height()/sy)
                cells.append((indices,unit,source,source.intersects(QRectF(self.front_rect))))
        for idx in pinned:
            nodes[idx] = (*nodes[idx][:2],0.,0.,0.,0.,0.,0.)
        moving = [cell for cell in cells if any(any(nodes[i][2:]) for i in cell[0]) or cell[3]]
        return nodes, moving

    @staticmethod
    def _motion(elapsed):
        cycle = math.tau*(elapsed % SLEEP_SECONDS)/SLEEP_SECONDS
        # Quicker inhale, longer settling exhale, and a slightly deeper final breath.
        phase = 4*cycle + .23*math.sin(cycle-.3)
        def breath(delay):
            u = phase-delay
            return math.sin(u + .20*math.sin(u-.65)) * (.92+.08*math.cos(cycle+.4))
        nuzzle = ((1-math.cos(cycle-.60))*.5)**5
        release = ((1-math.cos(cycle-.79))*.5)**5
        return breath(0), breath(.30), breath(.64), nuzzle, release

    @staticmethod
    def _position(node, cues):
        x,y,toy,shoulder,chest,hem,hair,ear = node
        breath,follow,settle,nuzzle,release = cues
        # The toy's face and the enclosing sleeves travel together. Only the
        # soft tips of the ears yield against her cheek during the cuddle.
        fold = chest*(1.-toy)
        dx = (toy*(-2.0*follow+5.9*release) - shoulder*3.7*breath
              + fold*2.8*breath + hem*2.2*follow + hair*4.3*settle - ear*3.2*nuzzle)
        dy = (toy*(-6.7*follow-5.5*release) - (1.-toy)*shoulder*7.2*breath
              - fold*15.5*breath - hem*5.6*follow - hair*2.8*settle + ear*4.0*nuzzle)
        return QPointF(x+dx, y+dy)

    @staticmethod
    def _head_matrix(cues):
        breath,follow,_,nuzzle,_ = cues
        # A single rotation and uniform scale for crown, lashes, cheeks and jaw.
        transform = QTransform()
        transform.translate(548-10.8*nuzzle-1.8*follow, 327+11.*nuzzle-3.5*breath)
        transform.rotate(-27.-3.6*nuzzle+.55*follow)
        transform.scale(1.24,1.24)
        transform.translate(-202,-274)
        return transform

    _DRIFT_WEIGHTS = (15.5, 7.0, 4.5, 24.0, 8.1)

    def render(self, size, elapsed, dpr=1., *, quant_px: float = 0.0, lighting_profile=None):
        size = max(64, int(size))
        dpr = max(1., min(float(dpr), 4.))
        cues = self._motion(float(elapsed))
        qpx = float(quant_px) if quant_px else 0.0
        light_key = lighting_profile.cache_key() if lighting_profile is not None else None
        cache_key = (size, round(dpr, 3), light_key)
        if (
            qpx > 0.0
            and self._last_render_key == cache_key
            and self._last_render_cues is not None
            and not self._last_image.isNull()
        ):
            scale = (size * 0.92 / 1536.0) * dpr
            drift = max(
                abs(a - b) * w * scale
                for a, b, w in zip(cues, self._last_render_cues, self._DRIFT_WEIGHTS)
            )
            if drift < qpx:
                return self._last_image
        density = max(2., dpr)
        out = QImage(round(size*density), round((size+14)*density), _FORMAT)
        out.setDevicePixelRatio(density)
        out.fill(Qt.transparent)
        view = bed_transform(size)
        use_rim = (
            lighting_profile is not None
            and getattr(lighting_profile, "enabled", False)
            and float(getattr(lighting_profile, "rim_opacity", 0.0) or 0.0) > 0.005
        )

        def _paint_bed_foreground(tp: QPainter) -> None:
            tp.setWorldTransform(view)
            tp.drawImage(0, 0, self.plate)
            points = [view.map(self._position(node, cues)) for node in self.nodes]
            foreground = []
            tp.setCompositionMode(QPainter.CompositionMode_Source)
            for indices, unit, src, in_front in self.cells:
                transform = QTransform()
                if QTransform.quadToQuad(_UNIT, QPolygonF([points[k] for k in indices]), transform):
                    tp.setWorldTransform(transform)
                    tp.drawImage(unit, self.plate, src)
                    if in_front:
                        foreground.append((transform, unit, src))
            tp.setCompositionMode(QPainter.CompositionMode_SourceOver)
            tp.setWorldTransform(self._head_matrix(cues)*view)
            tp.drawImage(0, 0, self.sleep_head)
            offset = QPointF(self.front_rect.topLeft())
            for transform, unit, src in foreground:
                tp.setWorldTransform(transform)
                tp.drawImage(unit, self.front, src.translated(-offset))

        p = QPainter(out)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setWorldTransform(view)
        # 午夜小床柔和接地投影：沿床底透视倾角铺设主影，衔接右侧床尾与三根可见床腿落点
        p.save()
        p.translate(692.0, 912.0)
        p.rotate(8.4)
        draw_contact_shadow(p, 0.0, 0.0, 600.0, 104.0, opacity=0.88, warm_tint=False, lighting_profile=lighting_profile)
        p.restore()
        p.save()
        p.translate(1320.0, 898.0)
        p.rotate(-41.0)
        draw_contact_shadow(p, 0.0, 0.0, 185.0, 54.0, opacity=0.72, warm_tint=False, lighting_profile=lighting_profile)
        p.restore()
        draw_contact_shadow(p, 88.0, 855.0, 72.0, 22.0, opacity=0.88, warm_tint=False, lighting_profile=lighting_profile)
        draw_contact_shadow(p, 1223.0, 1020.0, 78.0, 24.0, opacity=0.92, warm_tint=False, lighting_profile=lighting_profile)
        draw_contact_shadow(p, 1458.0, 802.0, 62.0, 20.0, opacity=0.82, warm_tint=False, lighting_profile=lighting_profile)
        if not use_rim:
            _paint_bed_foreground(p)
        else:
            bed_fg = QImage(out.size(), _FORMAT)
            bed_fg.setDevicePixelRatio(density)
            bed_fg.fill(Qt.transparent)
            with QPainter(bed_fg) as fp:
                fp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                _paint_bed_foreground(fp)
            face_center = view.map(QPointF(548.0, 340.0))
            face_r = 210.0 * (size * 0.92 / 1536.0)
            face_guard = QRectF(
                face_center.x() - face_r,
                face_center.y() - face_r * 0.85,
                face_r * 2.0,
                face_r * 1.7,
            )
            bed_fg = apply_directional_rim_light(
                bed_fg,
                lighting_profile,
                face_guard_rect=face_guard,
                work_buffers=self._rim_buffers,
                opacity_scale=0.75,
            )
            p.resetTransform()
            p.drawImage(QPointF(0.0, 0.0), bed_fg)
        p.end()
        if density != dpr:
            out = out.scaled(round(size*dpr), round((size+14)*dpr),
                             Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        out.setDevicePixelRatio(dpr)
        if qpx > 0.0:
            self._last_render_key = cache_key
            self._last_render_cues = cues
            self._last_image = out
        else:
            self._last_render_key = None
            self._last_render_cues = None
            self._last_image = QImage()
        return out

"""Daytime cuddle drawn under Miku's original face and front hair."""
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from itertools import accumulate
import json
import math
import zlib
from zipfile import ZipFile

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QTransform

from miku_render.render_common import load_sleeve_underpainting as _underpainting


_reader = ThreadPoolExecutor(max_workers=1,thread_name_prefix="miku-hug-art")


@lru_cache(maxsize=16)
def _exposure(folder, pair, index, festival_key=None):
    with ZipFile(folder / (pair+".zip")) as book:
        encoded = book.read(f"{index:02d}.webp")
    art = QImage.fromData(encoded, "WEBP").convertToFormat(QImage.Format_ARGB32_Premultiplied)
    if art.isNull():
        raise ValueError(f"Invalid painted hug exposure {pair}/{index}")
    if festival_key:
        from festival_costume import shade_fabric
        masks = folder.parent / "festival-costumes" / "masks" / "day-hug"
        with ZipFile(masks / (pair + ".zip")) as book:
            mask = QImage.fromData(book.read(f"{index:02d}.png"), "PNG")
        art = shade_fabric(art, festival_key, mask)
    return art


@lru_cache(maxsize=30)
def _mip(folder, pair, index, divisor, festival_key=None):
    art = _exposure(folder,pair,index,festival_key)
    if divisor == 1:
        return art
    return art.scaled(art.width()//divisor, art.height()//divisor,
                      Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


# The peripheral flowers and hem are outside the ear and cheek deformation.
_FLEX = QRectF(199,197,120,153)


@lru_cache(maxsize=24)
def _center(folder,pair,index,divisor,source,festival_key=None):
    return _mip(folder,pair,index,divisor,festival_key).copy(QRect(*source))


def clear_cache():
    """统一清空日间抱抱贴图模块的 3 处 LRU 缓存，供外部释放内存。"""
    _center.cache_clear()
    _mip.cache_clear()
    _exposure.cache_clear()


def _phase(pose):
    # Keep the exposure tied to the actual hands on interruptions and replay.
    support = pose.fufu_grip if pose.fufu_support is None else pose.fufu_support
    settled = pose.fufu_lift if pose.fufu_settle is None else pose.fufu_settle
    return max(0., min(8., pose.fufu_grip + support + 3.*pose.fufu_show
                       + pose.fufu_lift + settled + pose.fufu_nuzzle))


def prepare(rig):
    """Use the anticipation beat to decode the underpainting off the GUI thread."""
    if getattr(rig,"_hug_preparation",None) is None:
        def load():
            hug = PaintedDayHug(rig)
            _exposure(hug.folder,hug.pairs[0],0,hug.festival_key)
            return hug
        rig._hug_preparation = _reader.submit(load)


class PaintedDayHug:
    festival_key = None

    def __init__(self, rig):
        self.rig = rig
        from festival_costume import fabric_key_for_rig
        self.festival_key = fabric_key_for_rig(rig)
        self.folder = rig.directory / "day-hug"
        sheet = json.loads((self.folder/"exposures.json").read_text("utf-8-sig"))
        self.steps = sheet["steps"]
        self.rect = QRectF(*sheet["rect"])
        self.density = sheet["density"]
        sequence = sheet["sequence"]
        self.pairs = tuple(a+"-"+b for a,b in zip(sequence,sequence[1:]))
        counts = sheet.get("pair_steps", {})
        self.pair_steps = tuple(counts.get(name, self.steps) for name in self.pairs)
        if any(type(count) is not int or count < 1 for count in self.pair_steps):
            raise ValueError("Invalid daytime cuddle exposure count")
        self.offsets = tuple(accumulate(self.pair_steps, initial=0))
        self.anchor_tracks = sheet.get("anchor_tracks", {})
        self._last_phase = None
        self._lookahead = None
        self._read_job = None
        rows = json.loads((self.folder/"registration.json").read_text("utf-8-sig"))["frames"]
        points = {row["name"]:row["anchors"] for row in rows}
        self.anchors = [points["rest"]] + [points[name] for name in sequence[1:]]
        # Both original sleeve footprints are the only changed pixels of the
        # kimono underpainting. The right tile is shared with the fan and parasol.
        if self.festival_key:
            from festival_costume import bare_garment
            self.body = bare_garment(rig)
            return
        left = zlib.decompress((self.folder/"left-sleeve.rgba.z").read_bytes())
        if len(left) != 411*513*4:
            raise ValueError("Invalid daytime kimono underpainting")
        self.body = rig.parts["body"].copy()
        with QPainter(self.body) as p:
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.drawImage(34,167,QImage(left,411,513,411*4,QImage.Format_RGBA8888))
            p.drawImage(709,167,_underpainting(rig.directory))

    def sample(self, pose):
        phase = _phase(pose)
        part = min(len(self.pairs)-1, int(phase))
        return part, phase-part, round((phase-part)*self.pair_steps[part])

    def _read_ahead(self,part,index,divisor):
        frame = self.offsets[part] + index
        previous = self._last_phase
        self._last_phase = frame
        if previous == frame and self._lookahead and self._lookahead[2] == divisor:
            return
        direction = -1 if previous is not None and frame < previous else 1
        self._lookahead = (frame, direction, divisor)
        if self._read_job is not None and not self._read_job.done():
            return

        def load():
            # Follow the newest pointer even if a replay/interrupt reverses the
            # hands while a texture is decoding. The UI never waits for this job.
            while True:
                cursor = self._lookahead
                start, direction, mip_divisor = cursor
                for advance in range(1, 17):
                    pos = start + advance * direction
                    if not 0 <= pos <= self.offsets[-1]:
                        break
                    segment = min(len(self.pairs)-1, bisect_right(self.offsets, pos)-1)
                    _mip(self.folder, self.pairs[segment], pos-self.offsets[segment], mip_divisor,
                         self.festival_key)
                    if self._lookahead != cursor:
                        break
                if self._lookahead == cursor:
                    return

        self._read_job = _reader.submit(load)

    def draw(self, painter, pose, head_transform):
        if pose.walk_mix > .02 or pose.carry_mix > .02:
            self.rig._body(painter,pose,self.body)
        else:
            # Both original arms have already been removed from this garment.
            # Its torso and skirt follow the live breathing, turn and body pivot.
            # The painted forearms carry the independent wrist and cuff motion.
            box = self.rig.box("body")
            x, y, original_width, height = box.getRect()
            turn = max(-1., min(1., pose.turn))
            width_scale = 1.-.035*abs(turn)
            width = original_width*width_scale
            left = 256+(x-256)*width_scale
            breath = pose.breath*1.55
            wave = (math.sin(pose.walk_phase*math.tau-.45) - turn*.28)*pose.walk_mix
            def garment(u, v):
                return (left+u*width+turn*4*(1-v)+max(0.,(v-.5)*2.)*wave*2.,
                        y+v*height+(turn*(u-.5)*1.8-breath)*(1-v))

            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, False)
            self.rig._warp(painter, self.body, garment, columns=3, rows=4)
            painter.restore()
        self.draw_foreground(painter, pose)

    def draw_foreground(self, painter, pose):
        part, t, index = self.sample(pose)
        painter.save()
        try:
            # Register the shoulder flowers to the same breathing, turn, and
            # body pivot as the robe. The live head is drawn on top by the rig.
            turn = max(-1.,min(1.,pose.turn))
            narrow = .035*abs(turn)
            breath = 1.55*pose.breath/267.
            painter.setWorldTransform(QTransform(1-narrow,0,-4.*turn/267.,1+breath,
                    256*narrow+4.*turn*466./267.,-466*breath), True)
            footprint = painter.deviceTransform()
            ratio = self.density/max(.01,math.hypot(footprint.m11(),footprint.m12()))
            divisor = 4 if ratio >= 4. else 2 if ratio >= 2. else 1
            # Adjacent sequences share their endpoint pixels. Address that
            # exposure exactly as the lookahead does, including in reverse.
            if index == self.pair_steps[part] and part+1 < len(self.pairs):
                image_pair, image_index = self.pairs[part+1], 0
            else:
                image_pair, image_index = self.pairs[part], index
            art = _mip(self.folder, image_pair, image_index, divisor, self.festival_key)
            self._read_ahead(part,index,divisor)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            if max(abs(pose.fufu_ear_l),abs(pose.fufu_ear_r),pose.fufu_press*8.) < .13:
                painter.drawImage(self.rect, art)
                return
            start,end = self.anchors[part], self.anchors[part+1]
            tracked = self.anchor_tracks.get(self.pairs[part], {})
            def point(name):
                if name in tracked:
                    return tracked[name][index]
                return tuple(a+(b-a)*t for a,b in zip(start[name],end[name]))
            ears = []
            for side, angle in (("l",pose.fufu_ear_l),("r",pose.fufu_ear_r)):
                tip_x,tip_y = point("ear_"+side)
                rx,ry = point("ear_root_"+side)
                angle = math.radians(max(-9.,min(9.,angle)))
                ears.append((tip_x,tip_y,(ry-tip_y)*angle,(tip_x-rx)*angle))
            cx,cy = point("eye_l")
            ex,ey = point("eye_r")
            cx,cy = (cx+ex)*.5,(cy+ey)*.5
            press = pose.fufu_press
            # Split at integer texel borders so DPR/mip changes cannot leave
            # a subpixel crack between the live embroidery and still sleeves.
            sx,sy = art.width()/self.rect.width(), art.height()/self.rect.height()
            src = QRect(round((_FLEX.x()-self.rect.x())*sx),round((_FLEX.y()-self.rect.y())*sy),
                        round(_FLEX.width()*sx),round(_FLEX.height()*sy))
            flex = QRectF(self.rect.x()+src.x()/sx,self.rect.y()+src.y()/sy,
                          src.width()/sx,src.height()/sy)
            center = _center(self.folder, image_pair, image_index, divisor, src.getRect(), self.festival_key)
            border = QPainterPath()
            border.setFillRule(Qt.OddEvenFill)
            border.addRect(self.rect)
            border.addRect(flex)
            painter.save()
            painter.setClipPath(border,Qt.IntersectClip)
            painter.drawImage(self.rect,art)
            painter.restore()
            def mapping(u,v):
                x = flex.x()+u*flex.width()
                y = flex.y()+v*flex.height()
                dx = dy = 0.
                for tx,ty,ox,oy in ears:
                    w = math.exp(-((x-tx)/13.)**2-((y-ty)/14.)**2)
                    dx += ox*w
                    dy += oy*w
                w = math.exp(-((x-cx)/35.)**2-((y-cy)/38.)**2)
                pin = min(1.,10*u,10*(1-u),10*v,10*(1-v))
                return x+pin*(dx+(x-cx)*.036*press*w),y+pin*(dy-(y-cy)*.054*press*w)
            painter.setRenderHint(QPainter.Antialiasing, False)
            self.rig._warp(painter, center, mapping, columns=7, rows=8)
        finally:
            painter.restore()

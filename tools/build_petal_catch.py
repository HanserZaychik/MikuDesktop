"""Bake the petal catch from the standing puppet, a hanging sleeve, and four painted hands.

Run with the desktop PySide6 interpreter. No optical flow or full-character morph is used.
"""
import argparse
from dataclasses import dataclass, astuple
from functools import lru_cache
import json
import math
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_STORED

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from idle_choreography import Scene
from idle_exposures import STEPS, pairs_for
from motion import Pose
from rig import PuppetRenderer
from shelter_arm import _Costume, _SLEEVE_TILE
from festival_costume import costume_rig

ASSETS = ROOT / 'assets'
SOURCES = ASSETS / 'idle-painted' / 'originals'
ACTION = ASSETS / 'idle-painted' / 'catch_petal'
FORMAT = QImage.Format_ARGB32_Premultiplied


@dataclass(frozen=True)
class Drawing:
    lift: float         # Degrees at the shoulder. The wrist moves on a fixed-radius arc.
    palm: float         # Supination from relaxed hand through edge to cupped palm.
    tilt: float         # Neck angle while watching the blossom.
    gaze_x: float
    gaze_y: float
    nod: float
    exhale: float = 0.


KEYS = (
    Drawing(0, 0, 0, 0, 0, 0),
    Drawing(5, .09, 2.2, .7, -.65, -.35),     # Notices the falling petal
    Drawing(32, .53, 3.2, 1, -.1, -.25),     # Reaches with the edge of the hand
    Drawing(39, 1, 4.2, 1, 1, .48),           # The cupped palm takes its weight
    Drawing(32, .85, 2.2, 1, -.1, -.55, .32),     # Lets the blossom lift again
    Drawing(36, .82, 3.7, 1, .60, .08),        # Fingers open before contact
    Drawing(20, .29, 1.8, .9, -.25, -.3),    # Relaxes on the way down
)

# Native coordinates inside the registered right-sleeve tile.
SHOULDER = (41., 29.)
WRIST = (264., 165.)
XS, YS = 292 / 1154, 267 / 1071
OX, OY = 110 + 709*XS, 199 + 167*YS


def curved_path(start, controls):
    path = QPainterPath(QPointF(*start))
    for step in controls:
        if len(step) == 2:
            path.lineTo(*step)
        else:
            path.cubicTo(*step)
    path.closeSubpath()
    return path


def masked(image, path):
    result = QImage(image.size(), FORMAT)
    result.fill(Qt.transparent)
    with QPainter(result) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipPath(path)
        painter.drawImage(0, 0, image)
    return result


def art_layers(rig):
    tile = rig.parts['body'].copy(_SLEEVE_TILE)
    # Trace the visible sleeve contour in the native costume painting, including the
    # lower tip over the skirt. In contrast, a pixel subtraction would punch holes
    # through the matching embroidery of the two overlapping fabric panels.
    shoulder_and_hem = curved_path((29, 21), [
        (50,13,69,19,83,16), (109,23,112,36,124,43),
        (153,57,169,75,193,84), (227,94,258,105,282,125),
        (295,133,300,143,302,155), (385,181), (383,245),
        (314,252), (303,239), (305,281,283,321,262,352),
        (265,373,271,383,269,401), (265,436,260,463,268,500),
        (230,483,201,458,171,435), (130,394,111,369,105,346),
        (83,299,65,256,39,221), (56,213,68,207,71,196),
        (58,185,48,171,37,159), (16,128,4,56,29,21)
    ])
    festival = getattr(rig, 'festival_key', None)
    # The seasonal sleeves have individual hemlines: fur cuffs end in a soft
    # oval while the silk and Halloween sleeves keep their own pointed corners.
    cuts = {
        'christmas': ((303,241), [(305,293,284,344,274,367),
            (278,395,267,426,250,432),(224,432,205,403,192,381),
            (152,339,116,311,90,265),(66,223,40,185,20,160)]),
        'new_year': ((304,241), [(309,281,292,333,282,360),
            (285,390,278,424,255,438),(233,455,203,437,189,425),
            (143,402,102,365,76,332),(40,293,28,242,19,194)]),
        'halloween': ((306,238), [(331,261,311,285,295,298),
            (312,316,275,348,265,352),(274,369,255,379,252,381),
            (261,405,267,448,251,482),(239,490,219,464,205,445),
            (151,383,117,344,91,298),(64,248,37,207,20,173)]),
        'dragon_boat': ((300,240), [(302,294,289,328,273,354),
            (278,388,286,431,262,462),(254,471,248,475,244,485),
            (234,464,214,433,191,409),(158,380,114,373,88,343),
            (65,316,45,270,34,231),(27,200,25,170,19,148)])
    }
    if festival in cuts:
        start, hem = cuts[festival]
        # The outer, transparent side is already cut on the original garment.
        # The painted seam along the inner flap separates it from the skirt.
        shoulder_and_hem = curved_path((26,20), [(89,15),(138,43),(190,53),
            (249,79),(301,105),(325,151),(383,167),(383,245),start,
            *hem,(13,112,17,54,26,20)])
    hand_silhouette = curved_path((276,133), [
        (290,143,314,152,341,166), (378,175), (383,190), (379,200),
        (360,201), (380,221), (377,232), (356,229),
        (359,240), (343,245), (334,236), (335,246), (314,245),
        (298,225), (303,240), (283,245), (277,230),
        (269,216,259,206,246,197), (249,178,260,145,276,133)
    ])
    sleeve = masked(tile, shoulder_and_hem)
    shoulder_trim = None
    if festival in ('new_year','christmas'):
        neckline = (curved_path((0,0), [(108,0),(155,24),(165,42),
            (164,63,143,73,119,85),(87,111,43,132,0,140)])
            if festival == 'christmas' else curved_path((0,0),
            [(132,0),(132,64),(103,65),(110,108),
             (112,158,43,164,41,117),(22,149,0,130,0,114)]))
        shoulder_trim = masked(tile, neckline)
        with QPainter(sleeve) as p:
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillPath(neckline,Qt.black)
    original_hand = masked(sleeve, hand_silhouette)
    with QPainter(sleeve) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.fillPath(hand_silhouette, Qt.black)

    # The hand may uncover 4 pixels of cuff lining. Finish that curved inner
    # opening with its own original grey-violet fabric, under the replacement hand.
    opening = curved_path((274,135), [
        (291,145,305,165,305,189), (309,210,306,235,300,251),
        (278,235,257,219,245,198), (245,178,260,145,274,135)
    ])
    # This patch is behind the actual painted rim; isolate it from the skin in
    # the stock painting. The source is the existing inner cuff just below it.
    inner = QImage(tile.size(), FORMAT)
    inner.fill(Qt.transparent)
    with QPainter(inner) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipPath(opening)
        p.drawImage(QRectF(240,132,75,124), tile, QRectF(244,245,48,46))
        p.setClipping(False)
        p.drawImage(0, 0, sleeve)
    # The leading cuff edge always occludes the wrist attachment (also during the turn).
    lip_outline = curved_path((235,93),[
        (248,101,274,115,286,132), (271,133,257,153,250,178),
        (246,191,241,213,238,235), (207,229), (199,128), (235,93)
    ])
    lip = masked(sleeve, lip_outline)
    # The centre lapel hides this part of the lower arm in the standing painting.
    # Complete the fold from the uninterrupted strip immediately to its right.
    overlap = curved_path((24,108), [
        (34,142,69,175,75,195), (74,211,52,225,41,227),
        (29,228,16,207,12,180), (9,151,15,119,24,108)
    ])
    with QPainter(inner) as p:
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setClipPath(overlap)
        p.drawImage(QRectF(9,103,71,130),tile,QRectF(74,111,49,123))
    anchor = QImage(tile.size(), FORMAT)
    anchor.fill(Qt.transparent)
    # Fixed fabric underneath the articulated shoulder cap. The neckline/obi is
    # painted above it, so the exposed armpit connects to the actual front bodice.
    underarm = curved_path((4,33), [(21,13,61,15,92,33),
        (113,48,129,74,138,102),(143,130,132,166,107,183),
        (94,197,67,206,46,204),(26,194,10,163,4,140),(0,92,2,54,4,33)])
    with QPainter(anchor) as p:
        p.setClipPath(underarm)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(0,10,146,204),tile,QRectF(72,54,80,144))
    return inner, original_hand, lip, anchor, shoulder_trim


def clamp(t):
    return max(0., min(1., t))


def smooth(t):
    t = clamp(t)
    return t*t*(3-2*t)


def moved(x, y, lift):
    # Above the cuff the whole sleeve shares the fixed-length arm. Below it,
    # each strip hangs from the arm with progressively less rotation under gravity.
    sx, sy = SHOULDER
    wx, wy = WRIST
    along = clamp((x-sx)/(wx-sx))
    ax, ay = sx+along*(wx-sx), sy+along*(wy-sy)
    hang = smooth((y-ay-23.) / 250.)
    theta = math.radians(-lift)
    c, s = math.cos(theta), math.sin(theta)
    h = theta*(1.-.43*hang)
    cc, ss = math.cos(h), math.sin(h)
    xx = sx+c*(ax-sx)-s*(ay-sy) + cc*(x-ax)-ss*(y-ay)
    yy = sy+s*(ax-sx)+c*(ay-sy) + ss*(x-ax)+cc*(y-ay)
    return OX+XS*xx, OY+YS*yy


# Crops, wrist root, scale and neutral intrinsic tilt were registered against
# the same reference wrist, not the changing hand image bounding boxes.
HAND_CELS = (
    ((120,235,445,267), (135,320), .075, 16.),
    ((722,195,398,307), (735,442), .071, -27.),
    ((120,775,448,294), (135,990), .071, -10.),
    ((704,842,453,224), (717,995), .073, -11.),
)


def pose_of(d):
    return Pose(head_angle=d.tilt, head_x=.22*d.tilt, head_y=d.nod,
                gaze_x=d.gaze_x, gaze_y=d.gaze_y, touch_smile=.53*max(0.,d.gaze_y),
                mouth_open=d.exhale, sung_vowel_width=.56 if d.exhale else 0.)


class Artist:
    def __init__(self, festival=None):
        self.rig = costume_rig(PuppetRenderer(ASSETS), festival)
        self.costume = _Costume(self.rig).rig
        self.sleeve, self.original_hand, self.rim, self.shoulder_pad, self.trim = art_layers(self.rig)
        self.neutral = QImage(str(SOURCES/'neutral.png'))
        if festival:
            self.neutral = QImage(512,512,FORMAT)
            self.neutral.fill(Qt.transparent)
            with QPainter(self.neutral) as painter:
                painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                self.rig.paint(painter,Pose())
        art = QImage(str(SOURCES/'catch_petal-hand-turn.png'))
        if art.isNull() or art.size().toTuple() != (1254,1254):
            raise ValueError('Missing registered painted hand sheet')
        self.hands = [art.copy(*bounds).scaledToWidth(108, Qt.SmoothTransformation)
                      for bounds, *_ in HAND_CELS]

    def draw_arm(self, p, d):
        w, h = self.sleeve.width(), self.sleeve.height()
        def textile(u,v):
            return moved(w*u,h*v,d.lift)
        self.rig._warp(p, self.sleeve, textile, columns=7, rows=12)
        if d.palm < .14:
            self.rig._warp(p, self.original_hand, textile, columns=7, rows=12)
        else:
            idx = 0 if d.palm < .30 else 1 if d.palm < .60 else 2 if d.palm < .91 else 3
            bounds, (hx,hy), scale, intrinsic = HAND_CELS[idx]
            wanted = 18. - 32.*smooth(d.palm/.85)
            p.save()
            p.translate(*moved(*WRIST,d.lift))
            p.rotate(wanted-intrinsic)
            p.scale(scale,scale)
            p.drawImage(QRectF(bounds[0]-hx, bounds[1]-hy, bounds[2], bounds[3]), self.hands[idx])
            p.restore()
        self.rig._warp(p, self.rim, textile, columns=7, rows=12)

    @lru_cache(maxsize=8)
    def render(self, d):
        if d == KEYS[0]:
            return self.neutral
        # Match the exact 512px normal portrait's sample grid; the face, hems and
        # planted shoes retain their ink weight during entry and release.
        frame = QImage(512,512,FORMAT)
        frame.fill(Qt.transparent)
        pose = pose_of(d)
        with QPainter(frame) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            for side in ('left','right'):
                self.rig._foot(p,side,pose)
            for side in ('left_hair','right_hair'):
                self.rig._hair(p,side,(0.,0.,0.,0.),pose)
            p.drawImage(QRectF(OX,OY,XS*self.shoulder_pad.width(),YS*self.shoulder_pad.height()),
                        self.shoulder_pad)
            self.costume._body(p,pose)
            self.draw_arm(p,d)
            if self.trim is not None:
                p.drawImage(QRectF(OX,OY,XS*self.trim.width(),YS*self.trim.height()), self.trim)
            self.rig._head(p,pose,False)
        return frame

    def landmarks(self, key):
        d = KEYS[key]
        head = self.rig._head_transform(pose_of(d))
        fixed = dict(collar=(257,257), left_shoulder=(183,245), right_shoulder=moved(*SHOULDER,0),
                     left_foot=(233,449), right_foot=(277,449),
                     left_wrist=(152,285), left_hand=(138,293))
        for name, point in dict(eye=(256,171), left_eye=(226,171),right_eye=(287,171),
                                chin=(257,219),forelock=(256,58),
                                left_temple=(156,121),right_temple=(353,121)).items():
            fixed[name] = head.map(QPointF(*point)).toTuple()
        wx,wy = moved(*WRIST,d.lift)
        a = math.radians(18.-32.*smooth(d.palm/.85))
        fixed.update(right_wrist=(wx,wy),right_hand=(wx+18*math.cos(a),wy+18*math.sin(a)))
        petal_mark = ((450,62),(426,100),(403,182),
                      (wx+15,wy-16),(417,167),(wx+25,wy-23),(433,134))[key]
        fixed['petal'] = petal_mark
        return {n:[round(x,2),round(y,2)] for n,(x,y) in fixed.items()}


def mix(a,b,t):
    return Drawing(*(x+(y-x)*t for x,y in zip(astuple(KEYS[a]),astuple(KEYS[b]))))


def webp(image):
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    if not image.save(buffer,'WEBP',93):
        raise RuntimeError('WebP encoder unavailable')
    return bytes(buffer.data())


def build(output, keys_only):
    output.mkdir(parents=True,exist_ok=True)
    artist = Artist()
    marks = [artist.landmarks(i) for i in range(len(KEYS))]
    (output/'registration.json').write_text(json.dumps({'points':[
        {n:row[n] for n in ('eye','petal')} for row in marks]}),encoding='utf-8')
    (output/'anchors.json').write_text(json.dumps({f'{i:02}':m for i,m in enumerate(marks[1:])},
                                                 indent=2),encoding='utf-8')
    for i, d in enumerate(KEYS[1:]):
        if not artist.render(d).save(str(output/f'{i:02}.png')):
            raise RuntimeError('PNG write failed')
    if keys_only:
        return
    temp = output / 'drawings.tmp'
    with ZipFile(temp,'w',ZIP_STORED) as archive:
        for i, d in enumerate(KEYS):
            archive.writestr(f'key-{i}.webp',webp(artist.render(d)))
        for a,b in pairs_for(Scene.PETAL):
            for i in range(1,STEPS):
                archive.writestr(f'{a}-{b}/{i:02}.webp',webp(artist.render(mix(a,b,i/STEPS))))
    temp.replace(output/'drawings.zip')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ACTION)
    parser.add_argument('--keys-only',action='store_true')
    opts = parser.parse_args()
    build(opts.output,opts.keys_only)

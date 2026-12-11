"""Washi parasol and seasonal atmosphere, in the puppet's 512px space."""
import math
from dataclasses import replace
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QTransform

from miku_render.render_common import (
    ink_pen as _ink,
    local_grip,
    local_shaft_top,
    paint_bamboo_grip,
    smooth_phase as _smooth_phase,
)
from seasonal_scenes import paint_scene, storm_cloud


HEADROOM_FRACTION = .19


def shelter_pose(pose, opening):
    """Let the weather arm take over as the standing body settles."""
    if opening <= 0:
        return pose
    rest = 1. - opening
    # Leave a little room between the front pole and the eye on its side.
    def toward_pole(value, limit):
        return value - max(0., value) * (1.-limit) * opening

    return replace(pose, gesture_r=pose.gesture_r*rest,
                   wrist_r=pose.wrist_r*rest, cloth_r=pose.cloth_r*rest,
                   body_angle=pose.body_angle*rest, bob=pose.bob*rest, turn=pose.turn*rest,
                   head_angle=toward_pole(pose.head_angle,.70), head_x=toward_pole(pose.head_x,.70),
                   look_yaw=toward_pole(pose.look_yaw,.30), look_eyes=toward_pole(pose.look_eyes,.70),
                   gaze_x=toward_pole(pose.gaze_x,.70),
                   sleeve_right=pose.sleeve_right*rest)


def shelter_transform(size, opening):
    # Reserve space above the crown, holding the soles on the same baseline.
    # Input coordinates are mapped back through this exact transform.
    scale = 1. - HEADROOM_FRACTION*opening
    x, y = size/2, 5 + size*496/512
    return QTransform(scale,0.,0.,scale,(1.-scale)*x,(1.-scale)*y)


def grip_point(pose, opening):
    offset = QPointF(0, 5)
    return shelter_transform(512, opening).map(local_grip(pose, opening) + offset) - offset


def _path(start, *segments):
    path = QPainterPath(QPointF(*start))
    for segment in segments:
        path.cubicTo(*segment)
    return path


# Each point is a visible bamboo tip on one side of the front rim, from
# the central fold to the eave. The opposite half uses the very same ink.
_HALF_RIM = ((0,82), (46,81), (90,77.5), (130,72), (164,64.5), (191,55.5), (211,45))
_PANELS = ("#d4e9df", "#c9e1d6", "#c4dfd5", "#b8d9d0", "#aed4ca", "#a6cbc5")
_PAPER_HALF = 216
_PAPER_TOP = 8
_PAPER_HEIGHT = 97


def _washi_half(p):
    p.setBrush(Qt.NoBrush)
    for i, ((x0,y0),(x1,y1)) in enumerate(zip(_HALF_RIM, _HALF_RIM[1:])):
        path = _path((0,0), (x0*.42,-1,x0*.81,y0*.50,x0,y0),
                     ((2*x0+x1)/3,y0-3.,(x0+2*x1)/3,y1-3.,x1,y1),
                     (x1*.81,y1*.50,x1*.42,-1,0,0))
        grad = QLinearGradient(0,0,x1*.28,90)
        grad.setColorAt(0, QColor("#e7efdd"))
        grad.setColorAt(.60, QColor(_PANELS[i]))
        grad.setColorAt(1, QColor(_PANELS[max(0,i-1)]))
        p.setPen(_ink("#8da69b", 1.05))
        p.setBrush(grad)
        p.drawPath(path)
    p.setBrush(Qt.NoBrush)
    for i, (x,y) in enumerate(_HALF_RIM):
        p.setPen(_ink("#97ac96", 1.65))
        p.drawPath(_path((0,1), (x*.42,0,x*.81,y*.50,x,y+.8)))
        if i:
            p.setPen(_ink("#e1e8d1", .85))
            p.drawPath(_path((0,2), (x*.42-.9,3,x*.81-.9,y*.51,x-1.,y-1.5)))
        p.setPen(_ink("#8fa18d", 2.4))
        p.drawLine(QPointF(x,y-.7),QPointF(x,y+1.6))
        if i == len(_HALF_RIM)-1:
            continue
        nx, ny = _HALF_RIM[i+1]
        p.setPen(_ink("#edf1df", 1.25))
        p.drawPath(_path((x+1,y-4), ((2*x+nx)/3,y-5,(x+2*nx)/3,ny-5,nx-1,ny-4)))
        mx, my = (x+nx)*.5, (y+ny)*.5
        p.setPen(_ink("#c7dbce", .85))
        p.drawPath(_path((mx*.27,my*.08), (mx*.57,my*.21,mx*.78,my*.42,mx*.97,my*.79)))

    # A blossom branch printed just above the outer hem.
    p.setPen(_ink("#8fb7a6", 1.2))
    p.drawPath(_path((134,56), (144,55,158,43,167,42)))
    for x, y, radius in ((138,53,2.8),(146,49,3.5),(152,47,2.3),(163,43,2.8)):
        p.setBrush(QColor("#fcf5e5"))
        p.setPen(_ink("#c4d9ca", .58))
        for n in range(5):
            a = math.tau*n/5
            p.drawEllipse(QPointF(x+math.cos(a)*radius*.62,y+math.sin(a)*radius*.62),radius*.55,radius*.51)
        p.setBrush(QColor("#dcc18d"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(x,y),radius*.27,radius*.27)

    # Small paired jade drops frame the dressed edge.
    x,y = _HALF_RIM[-2]
    p.setPen(_ink("#acaa88", 1.1))
    p.drawLine(QPointF(x,y+1),QPointF(x,y+8))
    p.setBrush(QColor("#c0ddd1"))
    p.setPen(_ink("#91a99b", .9))
    p.drawEllipse(QPointF(x,y+10),2.0,2.5)
    p.setPen(_ink("#c4ae89", 1.))
    p.drawLine(QPointF(x,y+12.5),QPointF(x-.5,y+16.5))
    p.drawLine(QPointF(x,y+12.5),QPointF(x+1.,y+16.))
    p.setPen(_ink("#909a7c",1.05))
    p.setBrush(QColor("#e3cea5"))
    p.drawRoundedRect(QRectF(-3,-4.2,6,7.5),2.,2.)


@lru_cache(maxsize=1)
def _paper():
    # Reflect the painted half, including its scallops and plum blossoms.
    # A fixed 3x master keeps the fine lines clear at fractional device scales.
    density = 3
    half = QImage(_PAPER_HALF*density, _PAPER_HEIGHT*density, QImage.Format_ARGB32_Premultiplied)
    half.fill(Qt.transparent)
    p = QPainter(half)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(density,density)
    p.translate(0,_PAPER_TOP)
    _washi_half(p)
    p.end()
    image = QImage(2*half.width(), half.height(), half.format())
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.drawImage(0,0,half.flipped(Qt.Horizontal))
    p.drawImage(half.width(),0,half)
    p.end()
    return image


@lru_cache(maxsize=3)
def _smaller_paper(divisor):
    # Area-filter fine fibres before the drawing is scaled to a small desktop
    # pet. A single bilinear sample of the 3x master can miss a rib entirely.
    master = _paper()
    return master.scaled(master.width()//divisor, round(master.height()/divisor),
                         Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


def _umbrella(p, pose, opening):
    # Project the upper end of the hand-held grip into the canopy's coordinate
    # space. The pole sits in front of hair, cheek and clothing.
    offset = QPointF(0,5)
    top = shelter_transform(512,opening).map(local_shaft_top(pose,opening)+offset)-offset
    # The paper stays gathered while the empty hand reaches the grip. Once
    # the thumb takes the weight, the ribs spread as the arm lifts the hub.
    spread = _smooth_phase(opening,.70,.98)
    hub_y = 11. + 18.*(1.-_smooth_phase(opening,.71,1.))
    p.save()
    p.setOpacity(p.opacity()*_smooth_phase(opening,.012,.12))
    p.translate(top.x(), hub_y)
    shaft_end = top.y()-hub_y
    for width, color in ((3.5,"#8c9f8d"),(1.85,"#e1ceaa")):
        p.setPen(_ink(color,width))
        p.drawLine(QPointF(), QPointF(0,shaft_end))
    p.scale(.085+.855*spread, 1.69-.85*spread)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    transform = p.deviceTransform()
    density = max(abs(transform.m11()),abs(transform.m22()))
    divisor = 1
    while divisor < 8 and 3/(2*divisor) >= density:
        divisor *= 2
    paper = _smaller_paper(divisor) if divisor > 1 else _paper()
    p.drawImage(QRectF(-_PAPER_HALF,-_PAPER_TOP,2*_PAPER_HALF,_PAPER_HEIGHT),paper)
    p.restore()


# Count, fall time in seconds, side drift, stroke length and width.
_RAIN = {
    "drizzle": (25, 1.22, 18., 8., 1.45),
    "rain": (32, .76, 42., 19., 2.1),
    "downpour": (61, .58, 118., 31., 2.7),
    "thunder": (51, .65, 103., 28., 2.6),
}


def _hailstone(p, radius):
    # Irregular facets, sharp highlights and a dark icy rim distinguish the
    # little pellets from snow crystals, even at the smallest pet size.
    stone = QPainterPath(QPointF(-radius*.85,-radius*.27))
    stone.lineTo(-radius*.44,-radius*.93)
    stone.lineTo(radius*.43,-radius*.82)
    stone.lineTo(radius*.87,-radius*.2)
    stone.lineTo(radius*.53,radius*.62)
    stone.lineTo(-radius*.12,radius*.88)
    stone.lineTo(-radius*.88,radius*.48)
    stone.closeSubpath()
    fill = QLinearGradient(0.,-radius,0.,radius)
    fill.setColorAt(0.,QColor("#f7fffa"))
    fill.setColorAt(.55,QColor("#c5dfdf"))
    fill.setColorAt(1.,QColor("#93b7c6"))
    p.setPen(_ink("#7f9eac",1.4))
    p.setBrush(fill)
    p.drawPath(stone)
    p.setPen(_ink("#f9fff4",1.3))
    p.drawLine(QPointF(-radius*.48,-radius*.02),QPointF(-radius*.15,-radius*.48))


def _particles(p, kind, t, front):
    # Near and far streams have distinct velocities. Petals occasionally arc
    # across the outer hair while the face stays readable.
    rain = _RAIN.get(kind)
    count = rain[0] if rain else {"snow": 17, "petals": 13, "hail": 29}[kind]
    indexes = (i for i in range(count) if (i%3 == 1) == front)
    for i in indexes:
        span = 5.1 + (i % 4)*.6
        if rain:
            span = rain[1] + (i % 4)*.09
        elif kind == "hail":
            span = 1.32+(i%3)*.11
        u = (t/span + i*.379) % 1.
        fade = min(1., u*10., (1.-u)*8.)
        y = -8. + u*485.
        x = 18. + (i*127.4 % 478.) + math.sin(t*.85 + i*2.1 + u*2)*18.
        if rain:
            x += (0.5-u)*rain[2]
        elif kind == "hail":
            ground = 459.+(i%4)*7.
            if u < .77:
                y = -12.+(ground+12.)*(u/.77)**1.5
            else:
                y = ground-14.*math.sin(math.pi*(u-.77)/.23)
            x += (0.5-u)*62.
        if not front and kind == "petals":
            x += 64.*u
        # Leave both the ordinary face and its slightly lower sheltered
        # position legible. The near stream favours the edges of the picture.
        if 145 < x < 353 and 113 < y < 290 and front:
            fade *= max(0., 1. - min(x-145,353-x,y-113,290-y)/20.)
        p.save()
        p.setOpacity((.94 if front else .76)*fade)
        p.translate(x,y)
        if rain:
            length = rain[3]*(1.26 if front else .84)+(i%4)*1.6
            dx = -length*rain[2]/365.
            p.setPen(_ink("#78a6b5", rain[4]*(1.20 if front else .86)))
            p.drawLine(QPointF(), QPointF(dx,length))
            p.setPen(_ink("#d6edeb", min(1.35,rain[4]*.62)))
            p.drawLine(QPointF(dx*.5+.3,length*.5),QPointF(dx+.3,length))
        elif kind == "hail":
            if u < .77:
                trail = 6.+4.*u
                p.setPen(_ink(QColor(146,185,198,147),1.4))
                p.drawLine(QPointF(1.5,-3.),QPointF(1.5+trail*.28,-3.-trail))
            elif u < .93:
                radius = (u-.77)*42.+2.
                p.setBrush(Qt.NoBrush)
                p.setPen(_ink(QColor(154,190,199,137),.9))
                p.drawEllipse(QPointF(0.,ground-y+2.3),radius,radius*.22)
            p.rotate(i*31.+u*64.)
            _hailstone(p,(5.6 if front else 4.1)+.65*(i%3))
        elif kind == "snow":
            r = (8.2 if front else 5.3) + 1.*(i%3)
            p.rotate(t*15 + i*54)
            p.setPen(_ink("#9cbcc5", 3.3))
            for _ in range(3):
                p.drawLine(QPointF(-r,0),QPointF(r,0))
                p.rotate(60)
            p.setPen(_ink("#f6fcfb", 2.0))
            for _ in range(6):
                p.drawLine(QPointF(0,0),QPointF(r,0))
                p.drawLine(QPointF(r*.57,0),QPointF(r*.77,-r*.21))
                p.rotate(60)
        else:
            p.rotate(32*math.sin(t*.8+i)+i*29)
            p.scale(.52+.48*abs(math.sin(i+t*.9)),1.)
            path = _path((-5.7,1.3),(-5,-2.5,-1.5,-6.2,3.2,-5.2),
                         (4.1,-4.9,3.3,-3.5,3.8,-2.8),(4.8,-3.2,5.6,-3.1,5.4,-2.0),
                         (5.3,1.6,.6,6.1,-5.7,1.3))
            grad = QLinearGradient(-5,2,5,-4)
            grad.setColorAt(0,QColor("#efb7be")); grad.setColorAt(1,QColor("#fff0df"))
            p.setBrush(grad); p.setPen(_ink("#bb9fa0",.75)); p.drawPath(path)
        p.restore()


def paint_ambience(p, size, kind, phase, pose, umbrella, foreground):
    if not kind and umbrella <= 0:
        return
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(0,5)
    p.scale(size/512, size/512)
    if foreground and umbrella > 0:
        _umbrella(p, pose, umbrella)
    if kind in ("petals","winter"):
        paint_scene(p,kind,phase,foreground,pose,umbrella)
        _particles(p,"snow" if kind == "winter" else "petals",phase,foreground)
    elif kind in _RAIN or kind in ("snow","hail"):
        if kind == "thunder" and not foreground:
            storm_cloud(p,phase)
        _particles(p, kind, phase, foreground)
    else:
        paint_scene(p,kind,phase,foreground,pose,umbrella)
    p.restore()


def paint_weather_frame(p, size, kind, phase, pose, opening, character):
    paint_ambience(p, size, kind, phase, pose, opening, False)
    p.save()
    if opening:
        p.setWorldTransform(shelter_transform(size, opening), True)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(QPointF(), character)
    p.restore()
    paint_ambience(p, size, kind, phase, pose, opening, True)

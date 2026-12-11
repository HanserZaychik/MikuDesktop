"""Articulate Miku's original sewn garment during the little pivot step."""
from functools import lru_cache
import math

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

# From the neck and obi to the free hem, in the standing drawing's coordinates.
_WAIST = 302.
_BEND_LENGTH = 143.
_HIP_X = 269.


def _ease(value):
    u = min(1., max(0., value))
    return u*u*(3.-2.*u)


def _angle_fraction(u):
    # Ramp the curvature at the waistband and at the hem. Most of the fabric
    # follows a circular arc, keeping inner and outer fold lengths close.
    edge = .13
    if u < edge:
        return u*u/(2.*edge*(1.-edge))
    if u > 1.-edge:
        return 1.-(1.-u)**2/(2.*edge*(1.-edge))
    return (u-edge/2.)/(1.-edge)


# Gauss-Legendre nodes for integrating the tangent direction of a cloth strip.
_QUADRATURE = ((.0694318442,.1739274226),(.3300094782,.3260725774),
               (.6699905218,.3260725774),(.9305681558,.1739274226))


@lru_cache(maxsize=2048)
def _row(y, sweep):
    if y <= _WAIST or not sweep:
        return _HIP_X, y, 1., 0.
    length = min(y-_WAIST,_BEND_LENGTH)
    u = length/_BEND_LENGTH
    cx,cy = _HIP_X,_WAIST
    for node,weight in _QUADRATURE:
        angle = sweep*_angle_fraction(u*node)
        cx -= length*weight*math.sin(angle)
        cy += length*weight*math.cos(angle)
    rotation = sweep*_angle_fraction(u)
    c,s = math.cos(rotation),math.sin(rotation)
    tail = y-_WAIST-length
    return cx-tail*s, cy+tail*c, c, s


def garment_point(d, x, y):
    """Map one ink point on the standing garment to this instant in the step."""
    sweep = math.radians(1.45*d.lift-6.4*d.trail+.40*d.turn)
    xx,yy,c,s = _row(y,sweep)
    across = x-_HIP_X
    xx += c*across
    yy += s*across

    # A cuff, its fingers and the adjacent floral print share one rotation.
    # Only the flexible cloth at the armhole and the trailing sleeve tip blend
    # with the body. The collar and bow sit between the two shoulder seams.
    left = x < 256.
    shoulder = 207. if left else 305.
    outer = shoulder-x if left else x-shoulder
    join = _ease(outer/29.)*(1.-_ease((y-316.)/69.))*_ease((y-209.)/25.)
    if join:
        degrees = (5.8*d.lift+.85*d.turn if left else 3.8*d.turn-1.1*d.lift)
        turn = math.radians(degrees)*join
        rc,rs = math.cos(turn),math.sin(turn)
        # Start the fold at elbow height; rotating the full sleeve around
        # the neckline pulls the embroidered cuff diagonally out of shape.
        dx,dy = x-shoulder,y-284.
        xx += (rc-1.)*dx-rs*dy
        yy += rs*dx+(rc-1.)*dy
    return xx,yy


_PLACKET = (183, 245, 294, 341)
# Approximate the front edge of an overlapping ruffle on each original dress.
# Its ink line is traced at build time so the lower flounce can slide behind it.
_FOLD = {
    None: (433, 397, 440, 449),
    "new_year": (447, 439, 449, 447),
    "lantern_festival": (435, 409, 413, 438),
    "dragon_boat": (442, 408, 430, 439),
    "mid_autumn": (454, 451, 450, 455),
    "halloween": (447, 439, 444, 441),
    "christmas": (445, 420, 433, 444),
}


def _front_fold(body, key, box):
    width, height = round(box.width()), round(box.height())
    luma = body.scaled(width,height,Qt.IgnoreAspectRatio,Qt.SmoothTransformation)
    luma = luma.convertToFormat(QImage.Format_Grayscale8)
    gray = bytes(luma.constBits())
    stride = luma.bytesPerLine()
    guides = _FOLD.get(key,_FOLD[None])
    previous = {}
    backtrack = []
    for x in range(_PLACKET[0],_PLACKET[-1]+1):
        j = 0 if x <= _PLACKET[1] else 1 if x <= _PLACKET[2] else 2
        f = (x-_PLACKET[j])/(_PLACKET[j+1]-_PLACKET[j])
        guide = round(guides[j]+(guides[j+1]-guides[j])*f)
        costs, parents = {},{}
        for y in range(guide-9,guide+10):
            i = (y-round(box.top()))*stride + x-round(box.left())
            ridge = .5*(gray[i-stride]+gray[i+stride])-gray[i]
            edge = abs(gray[i-stride]-gray[i+stride])
            score = .56*abs(y-guide) - .58*ridge - .24*edge
            if previous:
                candidates = [(costs0 + 1.85*abs(y-v),v) for v,costs0 in previous.items() if abs(y-v)<=2]
                if not candidates:
                    continue
                cost,v = min(candidates)
                score += cost
                parents[y] = v
            costs[y] = score
        previous = costs
        backtrack.append(parents)
    y = min(previous,key=previous.get)
    ys = [y]
    for parents in reversed(backtrack[1:]):
        y = parents[y]
        ys.append(y)
    return list(reversed(ys))


def _hem_layers(rig):
    source = rig.parts["body"]
    cached = getattr(rig,"_step_hem",None)
    if cached and cached[0] == source.cacheKey():
        return cached[1:]
    box = rig.box("body")
    sx,sy = source.width()/box.width(),source.height()/box.height()
    def native(x,y):
        return QPointF((x-box.left())*sx,(y-box.top())*sy)
    ys = _front_fold(source,getattr(rig,"festival_key",None),box)
    x0,x1 = _PLACKET[0],_PLACKET[-1]
    cut = QPainterPath(native(x0,ys[0]))
    for i,y in enumerate(ys[1:],1):
        cut.lineTo(native(x0+i,y))
    cut.lineTo(native(x1,box.bottom()+1))
    cut.lineTo(native(x0,box.bottom()+1))
    cut.closeSubpath()
    upper = source.copy()
    with QPainter(upper) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.fillPath(cut,Qt.black)
    lo = native(x0-1,min(ys)-18)
    hi = native(x1+1,box.bottom())
    rect = QRect(math.floor(lo.x()),math.floor(lo.y()),math.ceil(hi.x())-math.floor(lo.x()),source.height()-math.floor(lo.y()))
    origin = (box.left()+rect.x()/sx,box.top()+rect.y()/sy,rect.width()/sx,rect.height()/sy)
    rig._step_hem = (source.cacheKey(),upper,source.copy(rect),origin)
    return rig._step_hem[1:]


def paint_garment(painter, rig, d):
    box = rig.box("body")
    def place(u,v):
        return garment_point(d,box.x()+box.width()*u,box.y()+box.height()*v)
    amount = d.lift*(9.+3.*abs(d.trail))
    if amount <= .01:
        rig._warp(painter,rig.parts["body"],place,columns=14,rows=18)
        return
    upper, lower, (x0,y0,width,height) = _hem_layers(rig)
    def pleat(u,v):
        x,y = x0+u*width,y0+v*height
        dx,dy = garment_point(d,x,y)
        tuck = _ease((x-_PLACKET[0]-2)/29.)*_ease((_PLACKET[-1]-2-x)/29.)
        return dx,dy-amount*tuck
    rig._warp(painter,lower,pleat,columns=10,rows=5)
    rig._warp(painter,upper,place,columns=14,rows=18)

"""Tiny illustrated props, painted in the same 512-unit space as the kimono."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen

from idle_choreography import BEATS, Scene, phrase, pinwheel_angle, ramp


def _pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _petal(p, t, hand):
    landing = hand + QPointF(1., -3.5)
    descent = ramp(t, .08, 2.04)
    flight = ramp(t, 3.27, 4.92)
    flutter = math.sin(math.pi*descent)
    x = 109.+(landing.x()-109.)*descent + 39.*flutter*math.sin(2.*math.pi*descent-.3)
    y = 45.+(landing.y()-45.)*descent - 37.*flutter
    x += 67.*flight
    y -= 120.*flight + 10.*math.sin(flight*math.tau)
    p.translate(x, y)
    p.rotate(-28.+66.*flutter*math.sin(t*4.4)+47.*flight)
    p.scale(1.-.48*flutter*(.5+.5*math.sin(t*6.)), 1.)
    shape = QPainterPath(QPointF(0,5))
    shape.cubicTo(-7.,4.,-18.,-4.,-14.,-13.)
    shape.cubicTo(-11.,-20.,-4.,-22.,1.,-21.)
    shape.quadTo(.5,-17.,4.,-18.)
    shape.cubicTo(13.,-21.,15.,-11.,9.,-4.)
    shape.quadTo(5.,2.,0.,5.)
    wash = QLinearGradient(-7.,-18.,4.,5.)
    wash.setColorAt(0,QColor("#fff0e9"))
    wash.setColorAt(.50,QColor("#efb3bc"))
    wash.setColorAt(1,QColor("#d692a7"))
    p.setPen(_pen("#ab7987",1.1))
    p.setBrush(wash)
    p.drawPath(shape)
    vein = QPainterPath(QPointF(-.2,3.))
    vein.quadTo(-2.,-3.,-5.5,-10.)
    p.setPen(_pen("#f9d9d9",1.0))
    p.setBrush(Qt.NoBrush)
    p.drawPath(vein)


def _notes(p, t, left, right):
    opacity = p.opacity()
    for beat, side in BEATS:
        u = (t-beat)/.86
        if not 0. < u < 1.:
            continue
        hand = left if side < 0 else right
        p.save()
        p.setOpacity(opacity*phrase(u,0.,.15,.55,1.))
        p.translate(hand+QPointF(side*(19.+19.*u), -6.-39.*u))
        p.rotate(side*(13.-23.*u))
        p.scale(1.39,1.39)
        ink = "#508984" if side < 0 else "#b17a88"
        wash = "#92c6ae" if side < 0 else "#edb7be"
        p.setPen(_pen(ink,1.35))
        p.setBrush(QColor(wash))
        p.drawEllipse(QRectF(-5.,-2.,9.,6.))
        flag = QPainterPath(QPointF(3.4,.5))
        flag.lineTo(3.4,-14.)
        flag.cubicTo(5.,-11.,12.,-11.,11.,-5.)
        flag.cubicTo(9.,-8.,6.,-7.,3.4,-9.)
        p.drawPath(flag)
        p.restore()


def _pinwheel(p, t, hand):
    show = phrase(t,.09,.91,4.56,5.67)
    p.setOpacity(p.opacity()*show)
    p.translate(hand)
    for start, duration in ((1.46,.83),(2.88,.9)):
        u = (t-start)/duration
        if 0. < u < 1.:
            p.save()
            p.setOpacity(p.opacity()*.86*phrase(u,0.,.23,.53,1.))
            p.setPen(_pen("#7eafaf",1.45))
            p.setBrush(Qt.NoBrush)
            wind = QPainterPath(QPointF(-93.+21.*u,-70.))
            wind.cubicTo(-81.+25.*u,-76.,-66.+20.*u,-59.,-44.+20.*u,-67.)
            p.drawPath(wind)
            p.restore()
    p.rotate(-7.+2.9*math.sin(t*1.75)*show)
    # The stem meets the upper and lower edges of the palm; her fingers
    # occlude the middle. The blade travels with the wrist and sleeve.
    p.setPen(_pen("#8e856f",3.4))
    p.drawLine(QPointF(.0,-4.),QPointF(12.,-60.))
    p.drawLine(QPointF(-1.7,4.2),QPointF(-3.5,12.))
    p.setPen(_pen("#e7d7ac",1.35))
    p.drawLine(QPointF(.1,-5.),QPointF(12.,-60.))
    p.translate(12.,-60.)
    p.scale(1.13,1.13)
    p.rotate(pinwheel_angle(t))
    blades = (("#dcebd0","#93b7a1","#b3cabb"), ("#f4d5c9","#d0a69f","#dfbab0"),
              ("#cde8e9","#8ebbc3","#a9c9c8"), ("#f8eac1","#c8b382","#d8c6a4"))
    for light, shade, fold in blades:
        # The triangular return fold and curled rim make each wing a piece of paper.
        face = QPainterPath(QPointF(0.,0.))
        face.cubicTo(7.,-7.,13.,-21.,26.,-23.)
        face.lineTo(32.,3.)
        face.cubicTo(21.,-1.,12.,9.,0.,2.)
        face.closeSubpath()
        wash = QLinearGradient(2.,4.,28.,-21.)
        wash.setColorAt(0.,QColor(shade))
        wash.setColorAt(.65,QColor(light))
        wash.setColorAt(1.,QColor("#fcf7e6"))
        p.setPen(_pen("#88988c",.9))
        p.setBrush(wash)
        p.drawPath(face)
        crease = QPainterPath(QPointF(1.,.5))
        crease.quadTo(17.,-1.,26.,-23.)
        crease.quadTo(21.,-5.,12.,3.)
        crease.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(fold))
        p.drawPath(crease)
        p.rotate(90.)
    p.setPen(_pen("#a18966",1.1))
    p.setBrush(QColor("#edcf89"))
    p.drawEllipse(QPointF(0,0),3.8,3.8)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#fff2c9"))
    p.drawEllipse(QPointF(-.85,-1.),1.3,1.3)


def paint(p, pose, hands):
    p.save()
    p.setRenderHint(QPainter.Antialiasing,True)
    p.setOpacity(p.opacity()*pose.idle_visibility)
    if pose.idle_scene == Scene.PETAL:
        _petal(p,pose.idle_elapsed,hands[1])
    elif pose.idle_scene == Scene.RHYTHM:
        _notes(p,pose.idle_elapsed,*hands)
    elif pose.idle_scene == Scene.PINWHEEL:
        _pinwheel(p,pose.idle_elapsed,hands[1])
    p.restore()

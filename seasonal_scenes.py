"""Small atmospheric paintings in the desktop puppet's 512px design space."""
import math
from functools import lru_cache

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainterPath, QPen, QRadialGradient

from seasonal import BREEZE_SECONDS
from seasonal_term_art import paint_term


def _pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


@lru_cache(maxsize=1)
def _sakura_petal():
    petal = QPainterPath(QPointF(0,1.))
    petal.cubicTo(-3.8,-1.5,-7.,-7.4,-4.,-11.2)
    petal.quadTo(-2.3,-12.9,-.3,-10.2)
    petal.quadTo(2.4,-13.3,4.3,-10.7)
    petal.cubicTo(6.2,-6.1,3.8,-2.2,0,1.)
    return petal


def _spring_flowers(p,t,front):
    # Whole blossoms follow a different stream from the loose petals. The
    # front flowers approach along the outside of her sleeves, clear of her face.
    streams = ((31,56,1.18),(329,96,1.06),(62,265,1.02),(348,317,.94)) if front else (
        (71,-34,.83),(302,10,.91),(83,180,.77),(361,126,.76),(111,338,.93))
    wash = QLinearGradient(0,-12,0,1)
    wash.setColorAt(0,QColor("#fff4ef"))
    wash.setColorAt(.55,QColor("#f7d6d3"))
    wash.setColorAt(1,QColor("#df9fa9"))
    for i,(x,y,scale) in enumerate(streams):
        u = (t/(6.7+i*.54)+i*.371+(.08 if front else .25))%1.
        bow = math.sin(u*math.tau)
        p.save()
        p.setOpacity(min(1.,u*8.,(1.-u)*7.)*(.98 if front else .79))
        p.translate(x+73.*u+13.*bow,y+116.*u-19.*bow)
        p.rotate(23.*math.sin(u*math.tau+i)+u*48.)
        p.scale(scale*(.70+.30*abs(math.cos(u*math.tau+i))),scale)
        p.setPen(_pen("#bf8992",1.))
        p.setBrush(wash)
        for _ in range(5):
            p.drawPath(_sakura_petal())
            p.rotate(72)
        p.setPen(_pen("#c78f75",.95))
        p.setBrush(QColor("#e9b564"))
        for _ in range(5):
            p.drawLine(QPointF(),QPointF(.6,-3.7))
            p.drawEllipse(QPointF(.6,-3.7),1.1,1.25)
            p.rotate(72)
        p.restore()
    if front:
        # A brief scatter rides one low arc across the skirt. Its leading
        # petal climbs before the two trailing petals catch up.
        u = (t/7.8+.19)%1.
        if u < .75:
            travel = u/.75
            p.save()
            p.setOpacity(math.sin(math.pi*travel)**1.4*.86)
            p.translate(25.+377.*travel,398.-43.*math.sin(travel*math.tau*.91))
            p.rotate(-25.*math.cos(travel*math.tau*.91))
            arc = QPainterPath(QPointF(-38.,5.))
            arc.cubicTo(-29.,-3.,-22.,-4.,-14.,-2.)
            arc.quadTo(-7.,-.4,-1.,-3.6)
            p.setPen(_pen(QColor(206,159,159,130),1.2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(arc)
            for j,(dx,dy,sc) in enumerate(((6.,-3.,.71),(-13.,4.,.52),(-30.,-4.,.48))):
                p.save()
                p.translate(dx,dy+3.*math.sin(t*2.+j))
                p.rotate(42.+28.*math.sin(t*1.8+j))
                p.scale(sc,sc)
                p.setBrush(QColor("#f3c7cc"))
                p.setPen(_pen("#bc9199",1.3))
                p.drawPath(_sakura_petal())
                p.restore()
            p.restore()


_BREEZE_COLORS = {
    "breeze_spring": ("#fff5ed", "#ebb9c4", "#b78496"),
    "breeze_summer": ("#fffce8", "#dfdfb2", "#999e7e"),
    "breeze_autumn": ("#fff1c5", "#e8b166", "#b28155"),
    "breeze_winter": ("#ffecdf", "#da93a3", "#a66d83"),
}


@lru_cache(maxsize=4)
def _breeze_petal(kind):
    if kind == "breeze_spring":
        return _sakura_petal()
    path = QPainterPath(QPointF(0, 1))
    if kind == "breeze_summer":  # Slender ivory jasmine.
        path.cubicTo(-4.2, -3., -3.8, -11., 0., -14.)
        path.cubicTo(3.8, -10.3, 3., -2., 0., 1.)
    else:  # Rounded osmanthus lobes and plum petals.
        path.cubicTo(-6., -3., -6.4, -10.8, -.3, -10.5)
        path.cubicTo(5.6, -11.8, 5.7, -3.2, 0., 1.)
    return path


def _season_breeze(p, kind, t, front):
    # A single gust crosses in two planes. Staggered arrivals and a shared
    # wind-down let the whole group fade before the quiet interval begins.
    envelope = min(1., max(0., t / 1.6), max(0., (BREEZE_SECONDS - t) / 2.0))
    if envelope <= 0:
        return
    light, pigment, edge = _BREEZE_COLORS[kind]
    wash = QLinearGradient(-3., -12., 3., 1.)
    wash.setColorAt(0., QColor(light))
    wash.setColorAt(.67, QColor(pigment))
    wash.setColorAt(1., QColor(light))
    outline = _pen(edge, 1.0)
    petal = _breeze_petal(kind)
    for i in ((1, 4, 6) if front else (0, 2, 3, 5)):
        u = (t / (6.6 + .31 * i) + i * .237) % 1.
        wave = math.sin(math.tau * (u + .17 * i))
        x = -42. + 601. * u + 13. * wave
        y = (260. + (i % 3) * 61. if front else 34. + (i % 4) * 50.) + 38. * u + 20. * wave
        p.save()
        p.setOpacity(envelope * min(1., u * 7., (1. - u) * 7.) * (.90 if front else .73))
        p.translate(x, y)
        p.rotate(45. + 76. * math.sin(4.6 * u + i) + 36. * u)
        size = 1.22 if front else .87
        p.scale(size * (.47 + .53 * abs(math.cos(math.tau * u + i))), size)
        p.setBrush(wash)
        p.setPen(outline)
        if kind == "breeze_autumn" and i % 3 == 0:
            p.scale(.67, .67)
            for _ in range(4):
                p.drawPath(petal)
                p.rotate(90.)
            p.setBrush(QColor("#efd699"))
            p.drawEllipse(QPointF(), 1.9, 1.9)
        else:
            p.drawPath(petal)
        p.restore()


def _firefly_point(t,i,home):
    a = t*(.40+.037*(i%4))+i*2.41
    return QPointF(home+24.*math.sin(a)+12.*math.sin(2.*a+.3),
                   75.+(i*103%354)+25.*math.cos(a*.83+i)+12.*math.sin(2.*a))


def _rushes(p,t):
    # Two sprays of waving rushes give the low lights somewhere to settle.
    for x,y,mirror in ((44.,469.,1.),(468.,465.,-1.)):
        p.save()
        p.translate(x,y)
        p.scale(mirror,1.)
        p.save()
        p.translate(9.,-29.)
        wash = QRadialGradient(0.,0.,46.)
        wash.setColorAt(0.,QColor(116,160,143,79))
        wash.setColorAt(.57,QColor(159,188,161,44))
        wash.setColorAt(1.,QColor(164,194,165,0))
        p.setPen(Qt.NoPen)
        p.setBrush(wash)
        p.drawEllipse(QPointF(),46.,46.)
        p.restore()
        for i,(dx,dy) in enumerate(((-24,-25),(-10,-53),(13,-41),(26,-24))):
            tip = dx+4.*math.sin(t*.9+i)
            blade = QPainterPath(QPointF(i*2.,0.))
            blade.quadTo(tip*.31,dy*.69,tip,dy)
            blade.quadTo(tip*.28+3.3,dy*.52,i*2.,0.)
            p.setBrush(QColor(134,172,139,179))
            p.setPen(_pen(QColor(108,155,135,172),.95))
            p.drawPath(blade)
        for j,(stem_x,length) in enumerate(((11.,58.),(-8.,45.))):
            tip = stem_x+7.*math.sin(t*.89+x+j*.72)
            p.setBrush(Qt.NoBrush)
            p.setPen(_pen(QColor(98,143,118,196),1.45))
            stem = QPainterPath(QPointF(4.,0.))
            stem.quadTo(tip*.13,-length*.69,tip,-length)
            p.drawPath(stem)
            p.setPen(_pen(QColor(145,155,106,205),1.0))
            p.setBrush(QColor("#dad4a0"))
            for k in range(5):
                stalk_x=tip-.30*k
                stalk_y=-length+1.8*k
                ear = QPainterPath(QPointF(stalk_x,stalk_y))
                side = 1. if k%2 else -1.
                ear.quadTo(stalk_x+2.6*side,stalk_y-.6,stalk_x+4.4*side,stalk_y-5.7)
                ear.quadTo(stalk_x+1.4*side,stalk_y-4.8,stalk_x,stalk_y)
                p.drawPath(ear)
        p.restore()


def _swarm_point(t,i):
    # The flight turns around the right twin-tail and drops toward the reeds.
    # Each follower crosses the same bend a little later, on a different level.
    a = .79*t - .60*i
    x = 422.+45.*math.cos(a)+12.*math.sin(2.*a+.2)+8.*math.sin(1.13*t+i)
    y = 318.+60.*math.sin(a)+15.*math.cos(2.*a+.5)+(-12.,3.,20.,-4.)[i]
    return QPointF(x,y)


def _near_fireflies(p,t):
    for i,size in ((3,.78),(2,.86),(1,1.22),(0,1.35)):
        point = _swarm_point(t,i)
        middle = _swarm_point(t-.48,i)
        tail = _swarm_point(t-.97,i)
        direction = point-_swarm_point(t-.035,i)
        pulse = .5+.5*math.sin(2.1*t+.73*i)
        p.save()
        ink = QLinearGradient(tail,point)
        ink.setColorAt(0.,QColor(220,184,113,0))
        ink.setColorAt(.45,QColor(202,152,78,round(144+pulse*42)))
        ink.setColorAt(1.,QColor(244,193,90,211))
        trail = QPainterPath(tail)
        trail.quadTo(middle*2.-(tail+point)*.5,point)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ink,2.65*size,Qt.SolidLine,Qt.RoundCap))
        p.drawPath(trail)
        for delay in (1.09,1.27):
            mote = _swarm_point(t-delay,i)
            p.setBrush(QColor(215,181,107,151))
            p.setPen(Qt.NoPen)
            p.drawEllipse(mote,1.4*size,1.4*size)
        p.translate(point)
        p.rotate(math.degrees(math.atan2(direction.y(),direction.x())))
        p.scale(size,size)
        halo = QRadialGradient(-6.,0.,17.+6.*pulse)
        halo.setColorAt(0.,QColor(255,238,130,216))
        halo.setColorAt(.50,QColor(248,218,116,118))
        halo.setColorAt(1.,QColor(218,226,139,0))
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(-6.,0.),21.,21.)
        # Narrow waist, lantern abdomen and two veined wings distinguish a
        # firefly from the defocused points of light farther back.
        p.setBrush(QColor("#a7a77d"))
        p.setPen(_pen("#788b76",1.1))
        p.drawEllipse(QPointF(-2.5,0.),5.2,2.55)
        p.setBrush(QColor("#ffdb83"))
        p.setPen(_pen("#b89f64",1.0))
        p.drawEllipse(QPointF(-6.6,0.),3.8,2.8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#fff6bb"))
        p.drawEllipse(QPointF(-7.2,-.4),2.2,1.65)
        flap = .87+.13*math.sin(t*9.+i)
        for side in (-1.,1.):
            p.save()
            p.scale(1.,side*flap)
            wing = QPainterPath(QPointF(0.,.7))
            wing.cubicTo(-1.,5.3,-8.6,10.4,-11.8,8.0)
            wing.cubicTo(-13.3,4.9,-6.6,2.0,0.,.7)
            p.setPen(_pen(QColor(98,134,124,230),1.1))
            p.setBrush(QColor(235,246,223,235))
            p.drawPath(wing)
            p.setPen(_pen(QColor(166,193,152,219),.8))
            p.drawLine(QPointF(-1.,1.7),QPointF(-9.2,7.))
            p.restore()
        p.setPen(_pen("#6f8170",.95))
        p.setBrush(QColor("#a99678"))
        p.drawEllipse(QPointF(1.4,0.),2.9,2.05)
        p.setBrush(QColor("#768871"))
        p.drawEllipse(QPointF(4.5,0.),1.85,1.65)
        p.restore()


def _fireflies(p, t, front):
    if front:
        _near_fireflies(p,t)
        return
    _rushes(p,t)
    for i,home in enumerate((58,425,76,169,447,102,365,63,410,238,455,46,310,374)):
        if i % 3 == 0:
            continue
        a = t*(.40 + .037*(i % 4)) + i*2.41
        point = _firefly_point(t,i,home)
        glow = (.5+.5*math.sin(t*(1.05+.11*(i % 3))+i*1.78))**1.5
        p.save()
        p.translate(point)
        p.rotate(15.*math.cos(a) + (14. if i%2 else -12.))
        halo = QRadialGradient(0.,0.,14.+6.*glow)
        halo.setColorAt(0.,QColor(255,245,155,int(130+85*glow)))
        halo.setColorAt(.40,QColor(230,228,134,int(45+58*glow)))
        halo.setColorAt(1.,QColor(224,233,141,0))
        p.setBrush(halo)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(),20.,20.)
        p.setBrush(QColor(237,246,220,165))
        p.setPen(_pen(QColor(121,149,124,150),.9))
        flap = 1.+.34*math.sin(8.*t+i)
        p.drawEllipse(QPointF(-2.9,-2.2),2.8,1.55*flap)
        p.drawEllipse(QPointF(2.8,-2.5),2.7,1.6*flap)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(105,120,79,203))
        p.drawEllipse(QPointF(0,-2.3),1.55,1.9)
        p.setPen(_pen(QColor(164,151,77,165),.8))
        p.setBrush(QColor(255,244,151,int(168+80*glow)))
        p.drawEllipse(QPointF(0,.9),2.+glow,2.55+glow)
        p.restore()


@lru_cache(maxsize=2)
def _leaf_paths(maple):
    leaf = QPainterPath()
    veins = QPainterPath()
    if maple:
        leaf.moveTo(-.4,6.5)
        for x,y in ((-7,5.4),(-5.3,3),(-11,-.6),(-8,-1.4),(-9.3,-6.5),(-4.1,-3.7),
                    (-4.6,-8.5),(-2,-7.3),(.1,-13.4),(2.3,-7.1),(4.8,-8.1),
                    (4.1,-3.2),(9.4,-6.2),(8,-1.5),(11,-.7),(5,3.3),(6.6,5.2),(1,6.3)):
            leaf.lineTo(x,y)
        for x,y in ((.1,-10.),(-7.1,-4.3),(7.2,-4.2)):
            veins.moveTo(0,5.7)
            veins.quadTo(x*.30,y*.16,x,y)
    else:
        # A ginkgo fan with a split down its centre.
        leaf.moveTo(0,7.5)
        leaf.cubicTo(-1.9,3.5,-7.1,1.9,-10.6,-3.7)
        leaf.quadTo(-10.6,-8.9,-5.9,-8.1)
        leaf.quadTo(-3.5,-11.,-.9,-9.7)
        leaf.lineTo(.1,-5.5)
        leaf.lineTo(1.7,-10.2)
        leaf.quadTo(5.1,-10.5,6.8,-8.6)
        leaf.quadTo(11.6,-8.5,11.1,-5.3)
        leaf.cubicTo(10.2,-1.3,3.1,3.9,0,7.5)
        for x,y in ((-6.8,-6.8),(-2.5,-7.9),(4.1,-7.7),(8.5,-6.4)):
            veins.moveTo(0,6.6)
            veins.quadTo(x*.24,.6,x,y)
    leaf.closeSubpath()
    veins.moveTo(0,6.3)
    veins.quadTo(1.,8.4,-1.,11.2)
    return leaf,veins


def _autumn(p, t, front):
    for i,home in enumerate((23,73,379,37,315,407,22,184,347,374,46,327,210,379,64,105,361,150,16,392)):
        if (i%3 == 1) != front:
            continue
        u = (t/(6.5+.43*(i%5))+i*.383) % 1.
        # Gusts lift the leaf briefly as it rolls, then it loses height again.
        eddy = math.sin(u*math.tau*1.55+i*1.3)
        x = home+72.*u+26.*eddy+9.*math.sin(t*.74)
        y = -15.+514.*u-13.*math.cos(u*math.tau*1.55+i*1.3)
        fade = min(1.,u*12.,(1.-u)*9.)
        if front and 170<x<342 and 108<y<239:
            fade *= max(.1,1.-min(x-170.,342.-x,y-108.,239.-y)/16.)
        maple = i%5 not in (1,4)
        p.save()
        p.translate(x,y)
        p.rotate(i*27.+40.*eddy+33.*u)
        size = (1.49 if front else 1.04)+.10*(i%3)
        roll = math.cos(u*math.tau+i)
        p.scale(size*(.39+.61*abs(roll)),size)
        p.setOpacity(fade*(.98 if front else .81))
        fill = QLinearGradient(-5.,-9.,6.,7.)
        back = .5-.5*roll
        if maple:
            fill.setColorAt(0.,QColor(239,round(148+28*back),round(97+22*back)))
            fill.setColorAt(1.,QColor(185,round(90+28*back),round(77+16*back)))
        else:
            fill.setColorAt(0.,QColor(246,round(209+14*back),round(122+20*back)))
            fill.setColorAt(1.,QColor(202,round(147+18*back),round(75+14*back)))
        leaf,veins = _leaf_paths(maple)
        p.setBrush(fill)
        p.setPen(_pen("#a46c5a" if maple else "#ab875a",.9))
        p.drawPath(leaf)
        p.setBrush(Qt.NoBrush)
        p.setPen(_pen("#ecbe8d" if maple else "#f3deb1",.95))
        p.drawPath(veins)
        p.restore()


@lru_cache(maxsize=1)
def _crescent():
    moon = QPainterPath(QPointF(8.,-21.))
    moon.cubicTo(-6.,-27.,-24.,-17.,-24.,-.5)
    moon.cubicTo(-25.,17.,-8.,28.,8.7,20.)
    moon.cubicTo(-4.,20.,-14.,11.,-14.,-.5)
    moon.cubicTo(-14.,-11.,-6.,-20.,8.,-21.)
    return moon


def _solstice_moon(p,t):
    # A localized blue wash makes the pearl rim legible on white desktops too.
    # The whole moon sits outside the far edge of the opened parasol.
    p.save()
    p.translate(62.,87.+1.6*math.sin(.20*t))
    aura = QRadialGradient(0.,0.,53.)
    aura.setColorAt(0.,QColor(127,154,183,142))
    aura.setColorAt(.5,QColor(154,181,198,95))
    aura.setColorAt(1.,QColor(164,193,205,0))
    p.setPen(Qt.NoPen)
    p.setBrush(aura)
    p.drawEllipse(QPointF(),53.,53.)
    p.rotate(-21.)
    pearl = QLinearGradient(-20.,-20.,6.,18.)
    pearl.setColorAt(0.,QColor("#fff2cd"))
    pearl.setColorAt(.56,QColor("#fffbe2"))
    pearl.setColorAt(1.,QColor("#e4d4aa"))
    p.setBrush(pearl)
    p.setPen(_pen("#aca88e",1.05))
    p.drawPath(_crescent())
    p.restore()
    for i,(x,y,radius) in enumerate(((27,46,3.),(83,38,4.8),(105,78,3.5),(42,137,3.8),
                                     (87,152,2.6),(407,31,3.8),(468,62,4.5),(457,136,2.8))):
        pulse = .58+.42*(.5+.5*math.sin(t*(.85+.09*i)+i*2.8))**2
        r = radius*pulse
        star = QPainterPath(QPointF(x,y-r*1.35))
        for dx,dy in ((.23,-.22),(1.,0.),(.23,.22),(0.,1.35),(-.23,.22),(-1.,0.),(-.23,-.22)):
            star.lineTo(x+dx*r,y+dy*r)
        star.closeSubpath()
        p.setPen(_pen(QColor(127,151,167,round(154*pulse)),.85))
        p.setBrush(QColor(242,233,199,round(238*pulse)))
        p.drawPath(star)


@lru_cache(maxsize=1)
def _plum_branch():
    branch = QPainterPath(QPointF(-1.,0.))
    branch.cubicTo(1.,-22.,-10.,-47.,-5.,-69.)
    branch.cubicTo(-1.,-84.,9.,-93.,7.,-109.)
    branch.moveTo(-5.,-66.)
    branch.quadTo(-16.,-72.,-25.,-91.)
    branch.moveTo(-4.,-43.)
    branch.quadTo(12.,-48.,23.,-70.)
    branch.quadTo(29.,-83.,40.,-83.)
    branch.moveTo(19.,-63.)
    branch.quadTo(20.,-77.,16.,-84.)
    return branch


def _frosted_plum(p,t):
    p.save()
    p.translate(51.,470.)
    drift = QPainterPath(QPointF(-34.,.5))
    drift.cubicTo(-27.,-.4,-23.,-5.5,-15.,-4.2)
    drift.cubicTo(-7.,-9.6,4.,-6.8,11.,-3.8)
    drift.quadTo(25.,-5.,34.,1.3)
    drift.cubicTo(20.,6.9,-21.,7.2,-34.,.5)
    snow = QLinearGradient(0,-5,0,7)
    snow.setColorAt(0.,QColor(251,252,241,224))
    snow.setColorAt(1.,QColor(185,208,213,179))
    p.setBrush(snow)
    p.setPen(_pen(QColor(151,177,186,143),.9))
    p.drawPath(drift)
    p.restore()
    p.save()
    p.translate(51.,470.)
    p.rotate(1.2*math.sin(.79*t)-3.)
    p.setBrush(Qt.NoBrush)
    p.setPen(_pen("#89888d",3.3))
    p.drawPath(_plum_branch())
    p.translate(-.5,-.65)
    p.setPen(_pen("#c7d8db",1.8))
    p.drawPath(_plum_branch())
    for i,(x,y,s) in enumerate(((-25,-90,.74),(-13,-78,.51),(7,-105,.89),
                                 (3,-91,.62),(16,-82,.59),(38,-82,.91),(27,-75,.52))):
        p.save()
        p.translate(x,y)
        p.rotate(i*32.)
        p.scale(s,s)
        p.setBrush(QColor("#dba6ac"))
        p.setPen(_pen("#a27d89",.85))
        for _ in range(5):
            p.drawEllipse(QPointF(.2,-3.),2.85,3.3)
            p.rotate(72.)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#f4dba6"))
        p.drawEllipse(QPointF(),1.65,1.65)
        p.setBrush(QColor("#eef7f3"))
        p.drawEllipse(QPointF(-1.8,-4.6),2.55,1.2)
        p.restore()
    p.restore()


@lru_cache(maxsize=1)
def _cloud_paths():
    cloud = QPainterPath(QPointF(-43,3))
    cloud.cubicTo(-42,-2,-37,-6,-29,-5)
    cloud.cubicTo(-28,-14,-18,-18,-10,-14)
    cloud.cubicTo(-2,-28,17,-23,19,-13)
    cloud.cubicTo(26,-15,34,-9,34,-4)
    cloud.cubicTo(46,-3,48,4,40,7)
    cloud.cubicTo(27,11,18,9,11,10)
    cloud.cubicTo(-3,14,-17,9,-25,10)
    cloud.cubicTo(-34,10,-45,8,-43,3)
    cloud.closeSubpath()
    rim = QPainterPath(QPointF(-29,-5))
    rim.cubicTo(-27,-13,-18,-15,-12,-13)
    rim.moveTo(13,7)
    rim.cubicTo(20,5,28,7,34,4)
    return cloud,rim


def _cloud(p, x, y, scale, dark=False):
    p.save()
    p.translate(x,y)
    p.scale(scale,scale)
    sky = QLinearGradient(0.,-22.,0.,12.)
    sky.setColorAt(0.,QColor(189,202,212,220) if dark else QColor(242,244,236,202))
    sky.setColorAt(.6,QColor(154,174,190,201) if dark else QColor(215,225,225,185))
    sky.setColorAt(1.,QColor(125,145,170,202) if dark else QColor(177,196,205,175))
    cloud,rim = _cloud_paths()
    p.setBrush(sky)
    p.setPen(_pen(QColor(116,140,156,125) if dark else QColor(149,172,181,115),1.0))
    p.drawPath(cloud)
    p.setBrush(Qt.NoBrush)
    p.setPen(_pen(QColor(248,245,224,160),1.5))
    p.drawPath(rim)
    p.restore()


def _cloudy(p,t):
    for i,(x,y,s) in enumerate(((67,82,.98),(395,43,.74),(427,156,.57))):
        _cloud(p,x+21.*math.sin(t*.15+i),y+2.*math.sin(t*.27+i),s)


def _fog(p,t,front):
    # Shallow banks taper to nothing at the ends and drift at ankle height.
    banks = ((165,434,136,19),(380,383,96,14)) if front else (
            (117,205,92,19),(375,231,109,24),(166,357,133,18),(380,452,105,21))
    for i,(x,y,w,h) in enumerate(banks):
        p.save()
        p.translate(x+22.*math.sin(.23*t+i*2.2),y+4.*math.sin(.4*t+i))
        p.scale(w,h)
        grad = QRadialGradient(0,0,1.)
        grad.setColorAt(0.,QColor(231,238,233,150 if front else 121))
        grad.setColorAt(.43,QColor(206,224,225,112))
        grad.setColorAt(.76,QColor(171,196,203,57))
        grad.setColorAt(1.,QColor(154,181,190,0))
        p.setBrush(grad)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(),1.,1.)
        p.translate(.18,.32*math.sin(t*.31+i))
        p.scale(.70,.54)
        p.drawEllipse(QPointF(),1.,1.)
        p.restore()


def _heat(p,t,front,pose,opening):
    if front:
        # One tiny cel-shaded bead runs from the outer temple down a lock of
        # hair. It travels with the head and clears while the parasol lowers.
        u = (t/3.8+.23)%1.
        fade = min(1.,u*8.,(1.-u)*4.)*(1.-opening)
        p.save()
        p.setOpacity(.90*fade)
        p.translate(0.,pose.bob*512/300)
        pivot = 430.+(172.-430.)*pose.carry_mix
        p.translate(256.,pivot)
        p.rotate(pose.body_angle)
        p.translate(0.,235.-pivot)
        p.translate(pose.head_x*512/300,pose.head_y*512/300)
        p.rotate(pose.head_angle)
        p.translate(67.+pose.look_yaw*4.,-68.+18.*u*u)
        p.rotate(-12.)
        drop = QPainterPath(QPointF(0.,-5.))
        drop.cubicTo(-.4,-2.,-3.2,.5,-3.1,2.8)
        drop.cubicTo(-2.8,6.5,2.3,6.7,3.0,3.2)
        drop.cubicTo(3.6,.7,1.3,-1.7,0.,-5.)
        p.setPen(_pen("#86acb5",.95))
        p.setBrush(QColor(193,227,228,235))
        p.drawPath(drop)
        p.setPen(_pen("#f8ffef",1.))
        p.drawLine(QPointF(-1.6,2.),QPointF(-1.5,3.3))
        p.restore()
        return
    # Individual warm currents rise and disappear independently on either side.
    p.save()
    p.translate(70.+6.*math.sin(t*.19),66.)
    glow = QRadialGradient(0,0,30.)
    glow.setColorAt(0.,QColor(255,233,178,138))
    glow.setColorAt(.43,QColor(244,207,134,96))
    glow.setColorAt(1.,QColor(236,199,142,0))
    p.setBrush(glow)
    p.setPen(Qt.NoPen)
    p.drawEllipse(QPointF(),30.,30.)
    p.setBrush(QColor(250,220,154,208))
    p.setPen(_pen(QColor(212,169,110,155),1.))
    p.drawEllipse(QPointF(),8.,8.)
    p.setPen(_pen(QColor(214,166,99,170),1.6))
    for i in range(7):
        a = math.tau*i/7.+.15
        length = 15.+2.*math.sin(t*.72+i)
        p.drawLine(QPointF(11.*math.cos(a),11.*math.sin(a)),QPointF(length*math.cos(a),length*math.sin(a)))
    p.restore()
    for i,(x,y) in enumerate(((67,266),(101,143),(410,123),(455,282),(78,409),(419,431))):
        u = (t/(2.7+.17*i)+i*.39)%1.
        p.save()
        p.setOpacity(.96*math.sin(math.pi*u))
        p.translate(x+2.6*math.sin(t+i),y-34.*u)
        crest = 5.+2.6*math.sin(t*1.6+i)
        path = QPainterPath(QPointF(0,13))
        path.cubicTo(-crest,4.,crest,-1.,1.,-9.)
        path.quadTo(-3.,-13.,-.5,-17.)
        p.setBrush(Qt.NoBrush)
        p.setPen(_pen(QColor(252,226,169,179),6.))
        p.drawPath(path)
        p.setPen(_pen(QColor(206,141,100,193),2.1))
        p.drawPath(path)
        p.restore()


def _wind(p,t,front):
    positions = ((8,320),(301,131),(262,413)) if front else (
                (6,84),(221,45),(8,205),(304,260))
    for i,(x,y) in enumerate(positions):
        u = (t/(2.4+.27*i)+i*.34+(.3 if front else 0.))%1.
        p.save()
        p.translate(x+99.*u,y-20.*u+2.*math.sin(7.*u+i))
        p.setOpacity(math.sin(math.pi*u)*(.95 if front else .79))
        path = QPainterPath(QPointF(0,4))
        path.cubicTo(24,8,47,-10,71,-10)
        path.cubicTo(87,-10,90,0,82,1)
        path.moveTo(16,10)
        path.quadTo(32,10,49,3)
        p.setBrush(Qt.NoBrush)
        p.setPen(_pen(QColor(236,249,236,180),4.))
        p.drawPath(path)
        p.setPen(_pen("#7faeac",1.8))
        p.drawPath(path)
        if i%2 == 0:
            p.translate(72.,-11.)
            p.rotate(13.*math.sin(t*2.0+i))
            leaf = QPainterPath(QPointF(-6,4))
            leaf.quadTo(-3,-5,6,-4)
            leaf.quadTo(4,2,-6,4)
            p.setBrush(QColor("#afc6a0"))
            p.setPen(_pen("#829e85",.9))
            p.drawPath(leaf)
        p.restore()


def storm_cloud(p,t):
    # A small, distant fork breathes in and out below its cloud. Both stay
    # localized; the screen and the character keep their original luminance.
    x = 81.+9.*math.sin(.23*t)
    y = 49.+1.9*math.cos(.30*t)
    u = (t/6.6+.13)%1.
    if u < .35:
        p.save()
        p.translate(x,y+7.)
        p.setOpacity(math.sin(math.pi*u/.35)**1.4)
        spark = QPainterPath(QPointF(4.,0.))
        spark.lineTo(-5.,16.)
        spark.lineTo(.2,14.5)
        spark.lineTo(-11.,34.)
        spark.moveTo(-5.,16.)
        spark.lineTo(-13.,20.)
        spark.lineTo(-17.,26.)
        p.setBrush(Qt.NoBrush)
        p.setPen(_pen(QColor(128,144,162,150),5.))
        p.drawPath(spark)
        p.setPen(_pen("#fff0b4",2.8))
        p.drawPath(spark)
        p.restore()
    _cloud(p,x,y,1.04,True)


def paint_scene(p, kind, t, front, pose, opening):
    if kind in _BREEZE_COLORS:
        _season_breeze(p, kind, t, front)
    elif kind == "petals":
        _spring_flowers(p,t,front)
    elif kind == "summer":
        _fireflies(p,t,front)
    elif kind == "autumn":
        _autumn(p,t,front)
    elif kind == "winter" and not front:
        _solstice_moon(p,t)
        _frosted_plum(p,t)
    elif kind == "cloudy" and not front:
        _cloudy(p,t)
    elif kind == "fog":
        _fog(p,t,front)
    elif kind == "heat":
        _heat(p,t,front,pose,opening)
    elif kind == "wind":
        _wind(p,t,front)
    else:
        paint_term(p,kind,t,front)

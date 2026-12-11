"""Small moving watercolour studies for the twenty supplementary solar terms.

Paintings share the puppet's 512-unit stage. Each foreground vignette stays
beside its sleeves, leaving the eyes and mouth clear on small desktop sizes.
"""
from functools import lru_cache
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen


TERM_MOTIFS = {
    "lichun": "柳梢新绿", "yushui": "双鱼听雨", "jingzhe": "春蛙初醒", "petals": "樱吹雪",
    "qingming": "纸鸢乘风", "guyu": "新茶吐芽", "lixia": "樱桃初熟", "xiaoman": "麦穗将盈",
    "mangzhong": "金芒入束", "summer": "萤火芦汀", "xiaoshu": "琉璃风铃", "dashu": "荷上蜻蜓",
    "liqiu": "梧桐辞枝", "chushu": "白鹭归汀", "bailu": "芦尖凝露", "autumn": "枫银共舞",
    "hanlu": "菊蕊含秋", "shuangjiang": "柿上初霜", "lidong": "蒸笼暖雾", "xiaoxue": "初雪荻花",
    "daxue": "松枝负雪", "winter": "月下霜梅", "xiaohan": "寒雀候春", "dahan": "檐冰滴玉",
}
from app_paths import app_root
_ASSETS = app_root() / "assets" / "term-art"
_TAU = math.tau


@lru_cache(maxsize=8)
def _levels(name):
    source = QImage(str(_ASSETS / (name + ".webp")))
    if source.isNull():
        raise ValueError(f"Missing solar-term painting: {name}")
    images = [source.convertToFormat(QImage.Format_ARGB32_Premultiplied)]
    while max(images[-1].width(), images[-1].height()) > 70:
        last = images[-1]
        images.append(last.scaled(max(1,last.width()//2), max(1,last.height()//2),
                                  Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
    return images


def _painting(p, name, x, y, width, height, angle=0., anchor=(.5,.5), alpha=1.,
              flip=False, wing=1.):
    """Register a motif by its root. Birds can fold the wing above the back."""
    images = _levels(name)
    ratio = min(width/images[0].width(), height/images[0].height())
    w, h = images[0].width()*ratio, images[0].height()*ratio
    transform = p.deviceTransform()
    pixels = max(w, h)*math.hypot(transform.m11(), transform.m12())
    image = next((im for im in reversed(images) if max(im.width(),im.height()) >= pixels), images[0])
    p.save()
    p.translate(x,y)
    p.rotate(angle)
    p.scale(-1. if flip else 1., 1.)
    p.setOpacity(p.opacity()*alpha)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    left, top = -w*anchor[0], -h*anchor[1]
    if wing == 1.:
        p.drawImage(QRectF(left, top, w, h), image)
    else:
        # The upper feather fan folds toward the shoulder. Keep the bird's
        # lower silhouette, legs and flight path steady throughout the beat.
        cut = round(image.height()*.49)
        upper = h*cut/image.height()
        hinge = top+upper
        p.drawImage(QRectF(left, hinge, w, h-upper), image,
                    QRectF(0, cut, image.width(), image.height()-cut))
        p.drawImage(QRectF(left, hinge-upper*wing, w, upper*wing), image,
                    QRectF(0, 0, image.width(), cut))
    p.restore()


def _pen(color, width, alpha=1.):
    ink = QColor(color)
    ink.setAlphaF(max(0., min(1., alpha)))
    return QPen(ink, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _curve(p, start, control, end, color, width, alpha=1.):
    stroke = QPainterPath(QPointF(*start))
    stroke.quadTo(*control, *end)
    p.setBrush(Qt.NoBrush)
    p.setPen(_pen(color,width,alpha))
    p.drawPath(stroke)


def _ring(p,x,y,radius,phase,color):
    radius *= .20+.80*phase
    p.setBrush(Qt.NoBrush)
    p.setPen(_pen(color,1.8,(1.-phase)**.9))
    p.drawEllipse(QPointF(x,y),radius,radius*.24)


def _drop(p,x,y,size,alpha=1.):
    p.save()
    p.translate(x,y)
    p.scale(size,size)
    p.setOpacity(p.opacity()*alpha)
    path = QPainterPath(QPointF(.4,-6.))
    path.cubicTo(-.2,-2.6,-4.,-.3,-3.4,2.3)
    path.cubicTo(-2.7,5.5,2.6,5.4,3.3,2.2)
    path.quadTo(4.,.2,.4,-6.)
    p.setPen(_pen("#638e9a",1.))
    p.setBrush(QColor(177,220,222,218))
    p.drawPath(path)
    p.setPen(_pen("#f4fbeb",1.3))
    p.drawLine(QPointF(-1.4,1.7),QPointF(-1.7,.2))
    p.restore()


def _spark(p,x,y,radius,color):
    p.setPen(_pen(color,1.3))
    p.drawLine(QPointF(x,y-radius),QPointF(x,y+radius))
    p.drawLine(QPointF(x-radius*.65,y),QPointF(x+radius*.65,y))


def _envelope(u):
    return min(1., max(0., u*8), max(0., (1.-u)*8))


def _motes(p,t,x,y,color,dx,dy,reach=5):
    for i in range(reach):
        u = (t/(3.2+.2*i)+i*.37)%1.
        px = x + dx*u + 6*math.sin(6*u+i)
        py = y + dy*u + 10*math.sin(5*u+i*2)
        p.setPen(_pen(color,2.2,_envelope(u)*.78))
        p.drawLine(QPointF(px-1.3,py+2.),QPointF(px+1.3,py-2.))


def _spring(p,kind,t,front):
    if kind == "lichun":
        if front:
            _painting(p,"primrose",69,461,46,53,-13.+5*math.sin(t*.9))
            _motes(p,t,45,317,"#98ab58",45,-60)
        else:
            _painting(p,kind,10,9,146,149,3.*math.sin(t*.72),anchor=(.04,.03))
    elif kind == "yushui":
        x, y, size, offset = (64,425,89,0.) if front else (442,419,64,2.25)
        theta = t*.56+offset
        for i in range(2):
            length = (51.-14*i)*(.94+.06*math.sin(t*.68+i))
            _curve(p,(x-length,y+12+3*i),(x-4,y+32+2*i),(x+length,y+15),
                   "#72a4ad",2.25,.72-.2*i)
        _painting(p,kind,x+21*math.sin(theta),y+10*math.cos(theta),
                  size,size,28+28*math.sin(theta-.6),flip=not front)
        for i in range(3):
            u = (t/(2.4+.37*i)+.27*i)%1.
            a, b = x-28.+25*i, y+26.-12*(i%2)
            if u < .46:
                _drop(p,a,b-65.*(1.-(u/.46)**2),.65,_envelope(u/.46))
            else:
                _ring(p,a,b,25.,(u-.46)/.54,"#7caba8")
    elif kind == "jingzhe":
        if front:
            beat = (t/4.6)%1.
            hop = max(0.,1.-((beat-.54)/.23)**2)
            spring = .5+.5*math.sin(_TAU*beat)
            x, y = 55.-13*math.cos(_TAU*beat), 469.-35*hop
            _painting(p,kind,x,y,88+5*spring,72,-10*hop+3*spring,anchor=(.54,.94))
            if .76 < beat < .98:
                _ring(p,x,y-1,28,(beat-.76)/.22,"#93a66e")
        else:
            _painting(p,"primrose",428,400,43,44,5*math.sin(t*.65))
            _motes(p,t,439,401,"#c6ad77",-17,-68)
    elif kind == "qingming":
        x = 407.+25*math.sin(t*.53)
        y = 93.+13*math.sin(t*.81+.5)
        if not front:
            _curve(p,(x,y),(x-12,187+12*math.sin(t*.65)),(478,237),"#a19c87",1.55,.79)
            _painting(p,kind,x,y,109,108,10*math.sin(t*.68)-7)
        else:
            _motes(p,t,43,369,"#a0b6a3",48,-61,3)
    elif kind == "guyu":
        if front:
            _painting(p,kind,59,478,113,130,-10+6*math.sin(t*.85),anchor=(.45,.98))
            u = (t/3.6)%1.
            _drop(p,42,409+32*u**2,.45+.5*u,_envelope(u))
        else:
            _painting(p,kind,454,387,64,81,18+3*math.cos(t*.76),anchor=(.5,.98),alpha=.71,flip=True)
            for i in range(6):
                u = (t/1.65+i*.31)%1.
                x, y = 403+i*13-12*u,283+90*u
                p.setPen(_pen("#87aaa6",1.45,_envelope(u)*.75))
                p.drawLine(QPointF(x,y),QPointF(x-1.4,y+6.))


def _summer(p,kind,t,front):
    if kind == "lixia":
        if not front:
            _painting(p,kind,49,9,112,135,5.*math.sin(.95*t),anchor=(.50,.02))
        else:
            _motes(p,t,404,358,"#bd9e71",44,-80)
            _motes(p,t*.8,432,400,"#d3947f",-27,-55,3)
    elif kind == "xiaoman":
        if front:
            _painting(p,kind,67,477,95,146,5*math.sin(t*1.08),anchor=(.5,1.))
        else:
            _painting(p,kind,441,465,84,105,-7+4*math.sin(t*.89+1.),anchor=(.5,1.),alpha=.76,flip=True)
    elif kind == "mangzhong":
        if front:
            _painting(p,kind,439,470,97,139,-3+2*math.sin(.67*t),anchor=(.5,.97))
            # Loose kernels and their awns drift toward the standing sheaf.
            for i in range(6):
                u = (t/4.4+.223*i)%1.
                x,y = 387+48*u+9*math.sin(i+7*u), 248+104*u+10*math.cos(5*u+i)
                p.save()
                p.translate(x,y)
                p.rotate(40*math.sin(u*6+i)+24)
                p.setOpacity(p.opacity()*_envelope(u))
                p.setPen(_pen("#a67e46",1.))
                p.setBrush(QColor("#e7be71"))
                p.drawEllipse(QPointF(),2.1,4.4)
                p.drawLine(QPointF(0,-4),QPointF(1.7,-9.))
                p.restore()
        else:
            _motes(p,t,32,283,"#bda071",52,76)
    elif kind == "xiaoshu":
        if front:
            return
        p.save()
        p.translate(74,13)
        p.rotate(5.5*math.sin(t*1.48))
        _painting(p,kind,0,0,90,88,anchor=(.5,.03))
        drift = 13*math.sin(t*1.48-.56)
        _curve(p,(0,82),(1,93),(drift*.25,100),"#8bafa7",1.5)
        tag = QPainterPath(QPointF(drift*.25-5.5,99.))
        tag.quadTo(drift*.7-7.,116,drift-5.,131)
        tag.lineTo(drift+7.,129)
        tag.quadTo(drift*.70+5.,114,drift*.25+5.5,100)
        tag.closeSubpath()
        wash = QLinearGradient(0,100,drift,130)
        wash.setColorAt(0,QColor("#cee1cd"))
        wash.setColorAt(1,QColor("#8db9ad"))
        p.setBrush(wash)
        p.setPen(_pen("#81a49a",1.05))
        p.drawPath(tag)
        p.setPen(_pen("#65958d",1.2))
        p.drawLine(QPointF(drift*.55,108),QPointF(drift*.7+1.2,115))
        p.restore()
    elif kind == "dashu":
        if front:
            _painting(p,kind,68,471,123,132,-5+3*math.sin(.72*t),anchor=(.5,.98))
            a = t*1.2
            _painting(p,"dragonfly",73+25*math.cos(a),313+11*math.sin(1.35*a),
                      48,39,12*math.sin(a+.4))
        else:
            for i in range(2):
                _ring(p,434+18*i,453-7*i,28,(t/3.2+.5*i)%1.,"#87a59b")


def _autumn(p,kind,t,front):
    if kind == "liqiu":
        for i in ((0,1) if front else (2,3)):
            u = (t/(7.+.47*i)+(.16,.74,.53,.34)[i])%1.
            side = 1 if i%2 else -1
            size = (62,47,34,29)[i]
            x = 256+side*(170+33*math.sin(u*_TAU*1.37+i))
            y = -19+524*u-13*math.cos(u*_TAU*1.6)
            _painting(p,kind,x,y,size*(.54+.46*abs(math.cos(u*_TAU+i))),size,
                      31+110*u+32*math.sin(9*u+i),alpha=_envelope(u))
    elif kind == "chushu":
        x,y = (409,86) if front else (75,201)
        a = .58*t+(0 if front else 2.2)
        size = 109 if front else 67
        _painting(p,kind,x+21*math.sin(a),y+11*math.cos(1.3*a),size,size,
                  -5+8*math.cos(a),alpha=1. if front else .74,flip=not front,
                  wing=.8+.19*math.sin(3.4*a))
        if front:
            u = (t/7.+.2)%1.
            _painting(p,"feather",445+13*math.sin(9*u),161+86*u,23,31,39*math.sin(8*u),
                      alpha=_envelope(u)*.87)
    elif kind == "bailu":
        if front:
            _painting(p,kind,69,472,117,133,3*math.sin(.77*t),anchor=(.5,.98))
            for i in range(2):
                u = (t/3.8+.54*i)%1.
                _drop(p,80+22*i,396+23*i+41*max(0.,(u-.68)/.32)**2,.35+.63*u,_envelope(u))
        else:
            _spark(p,433,360,2.8+2.3*math.sin(1.1*t),"#8baaa9")
            _spark(p,452,341,2.2+1.5*math.cos(1.3*t),"#bcc8a6")
    elif kind == "hanlu":
        if front:
            _painting(p,kind,439,472,118,138,4*math.sin(.75*t),anchor=(.5,.98))
        else:
            for i in range(7):
                u = (t/6.+i*.28)%1.
                x = 45+34*math.sin(5*u+i)
                y = 162+133*u+12*i
                _curve(p,(x,y),(x-4,y+4),(x+3,y+8),"#c69e53",2.6,_envelope(u))
    elif kind == "shuangjiang":
        if not front:
            _painting(p,kind,497,16,140,136,-2+2.2*math.sin(.8*t),anchor=(.96,.03))
        else:
            # The rime grows outward from a vein into mirrored fernlets.
            for i in range(3):
                growth = .7+.25*math.sin(.75*t+i)
                p.save()
                p.translate(33+20*i,422+11*i)
                p.rotate(-24+i*23)
                p.scale(growth,growth)
                _curve(p,(0,9),(1,-5),(0,-26),"#7a9e9b",1.8)
                for j in range(4):
                    for sign in (-1.,1.):
                        _curve(p,(0,-4*j),(sign*6,-4*j-3),(sign*(10-j),-4*j-9),"#9bbeb4",1.6)
                p.restore()


def _snow(p,t,homes,size,span,drift):
    for i,(x,y) in enumerate(homes):
        u = (t/span+.37*i+y/512)%1.
        _painting(p,"crystal",x+drift*math.sin(8*u+i),y-83+147*u,
                  size+i%3,size+i%3,17*t+i*32,alpha=_envelope(u)*.9)


def _winter(p,kind,t,front):
    if kind == "lidong":
        if front:
            _painting(p,kind,74,456,110,97,anchor=(.5,.78))
            for i in range(3):
                u = (t/3.1+.34*i)%1.
                x, y = 57+15*i+4*math.sin(7*u+i), 412-51*u
                curve = QPainterPath(QPointF(x,y+7))
                curve.cubicTo(x-11,y-2,x+9,y-5,x+2,y-15)
                p.setBrush(Qt.NoBrush)
                p.setPen(_pen("#b08d78",3.7,.45*_envelope(u)))
                p.drawPath(curve)
                p.setPen(_pen("#f7ead7",1.95,.91*_envelope(u)))
                p.drawPath(curve)
    elif kind == "xiaoxue":
        if front:
            _painting(p,kind,438,474,106,146,8*math.sin(.66*t),anchor=(.5,1.))
            _snow(p,t,((408,338),(445,247),(467,379)),13,5.5,13)
        else:
            _snow(p,t,((42,90),(78,135),(47,182)),14,6.4,16)
    elif kind == "daxue":
        if not front:
            sag = .5+.5*math.sin(t*.85)
            _painting(p,kind,500,21,160,133,-4+4*sag,anchor=(.97,.04))
        else:
            _snow(p,t,((414,139),(447,208),(382,160),(456,301),(61,186),(43,94)),22,4.8,12)
    elif kind == "xiaohan":
        if front:
            # Keeping the twig rooted makes the tiny, fluffed-up bird readable
            # while its chest puffs and settles between breaths.
            breath = .5+.5*math.cos(2.3*t)
            _painting(p,kind,79,434,109,89+3*breath,anchor=(.5,.95))
            _motes(p,t,98,355,"#aab8b6",28,-22,3)
        else:
            _snow(p,t,((443,289),(462,193)),10,7.,6.)
    elif kind == "dahan":
        if not front:
            _painting(p,kind,495,16,145,134,anchor=(.98,.03))
        else:
            for i in range(3):
                u = (t/(3.5+.35*i)+.32*i)%1.
                x, y = 385+30*i,112-9*(i%2)
                if u < .92:
                    falling = max(0.,(u-.68)/.24)
                    _drop(p,x,y+105*falling**2,.35+.79*min(u/.68,1.),_envelope(u))
                else:
                    _ring(p,x,y+105,15.,(u-.92)/.08,"#84a9ba")
            _spark(p,447,79,3.1+2.4*math.cos(1.4*t),"#e2efea")


_STUDIES = {key: paint for paint, keys in (
    (_spring, ("lichun","yushui","jingzhe","qingming","guyu")),
    (_summer, ("lixia","xiaoman","mangzhong","xiaoshu","dashu")),
    (_autumn, ("liqiu","chushu","bailu","hanlu","shuangjiang")),
    (_winter, ("lidong","xiaoxue","daxue","xiaohan","dahan")),
) for key in keys}


def paint_term(painter, kind, elapsed, foreground):
    study = _STUDIES.get(kind)
    if study is not None:
        study(painter,kind,elapsed,foreground)

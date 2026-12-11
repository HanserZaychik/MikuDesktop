"""Bake the fingertip downbeat from the standing doll and a registered finger study."""
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QTransform

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from festival_costume import bare_garment
from idle_choreography import Scene
from idle_exposures import STEPS, pairs_for
from motion import Pose
from rig import PuppetRenderer


@dataclass(frozen=True)
class Beat:
    arm: float
    counter: float
    nod: float
    toe: float
    finger: float


# Rest, prepared, upbeat, downbeat, answering upbeat, gather, anticipation.
BEATS = (Beat(0,0,0,0,0), Beat(-19,-3,.8,1,1), Beat(-9,-11,-1.2,5,1),
         Beat(-35,4,2.2,0,1), Beat(-13,10,-1,4,1), Beat(-9,3,.5,2,1),
         Beat(5,-3,-.65,1,0))
PIVOTS = (QPointF(208.,245.), QPointF(304.,245.))
FORMAT = QImage.Format_ARGB32_Premultiplied
HINTS = QPainter.SmoothPixmapTransform | QPainter.Antialiasing


def on_sleeve(x, y):
    return QPointF(110.+x*292./1154.,199.+y*267./1071.)


def rotate(origin, degrees):
    result = QTransform()
    result.translate(origin.x(), origin.y())
    result.rotate(degrees)
    result.translate(-origin.x(), -origin.y())
    return result


def xy(point):
    return [round(point.x(),2), round(point.y(),2)]


def canvas():
    result = QImage(1024,1024,FORMAT)
    result.setDevicePixelRatio(2.)
    result.fill(Qt.transparent)
    return result


class RhythmDrawings:
    def __init__(self, rig):
        self.rig = rig
        self.folder = rig.directory/"idle-painted/tap_rhythm"
        atlas = QImage(str(rig.directory/"sleep-sleeves.png")).convertToFormat(FORMAT)
        bare = atlas.copy(0,0,1154,1071)
        festival = getattr(rig,"festival_key",None)
        if festival:
            bare = bare_garment(rig)
        self.sleeves = []
        for side, x in enumerate((34,709)):
            sleeve = atlas.copy(side*411,1071,411,513)
            if festival:
                dressed = rig.parts["body"].copy(x,167,411,513)
                with QPainter(dressed) as p:
                    p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                    p.drawImage(0,0,sleeve)
                sleeve = dressed
            self.sleeves.append(sleeve)
        self.contact = QImage(str(self.folder/"contact-sleeve.png")).convertToFormat(FORMAT)
        if festival:
            # Replace only the painted hand and the small cuff opening around
            # it. The actual festival embroidery remains attached to the arm.
            region = QImage(str(self.folder/"contact-region.png")).convertToFormat(QImage.Format_Grayscale8)
            region.reinterpretAsFormat(QImage.Format_Alpha8)
            patch = self.contact.copy()
            with QPainter(patch) as p:
                p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                p.drawImage(0,0,region)
            self.contact = self.sleeves[0].copy()
            with QPainter(self.contact) as p:
                p.setCompositionMode(QPainter.CompositionMode_DestinationOut)
                p.drawImage(0,0,region)
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)
                p.drawImage(0,0,patch)
        self.rects = [QRectF(on_sleeve(x,167),on_sleeve(x+411,680)) for x in (34,709)]
        self.fixed = canvas()
        self.shoulder = canvas()
        self.rest = canvas()
        rest = Pose()
        with QPainter(self.rest) as p:
            p.setRenderHints(HINTS)
            rig.paint(p,rest)
        with QPainter(self.fixed) as p:
            p.setRenderHints(HINTS)
            rig._foot(p,"right",rest)
            rig._hair(p,"left_hair",rest.hair_left,rest)
            rig._hair(p,"right_hair",rest.hair_right,rest)
            rig._body(p,rest,bare)
        with QPainter(self.shoulder) as p:
            p.setRenderHints(HINTS)
            p.setClipRect(QRectF(175,202,162,48))
            rig._body(p,rest,bare)

    def render_pair(self, a, b, t):
        def blend(field):
            x, y = getattr(BEATS[a],field), getattr(BEATS[b],field)
            return x+(y-x)*t
        if (a==0 and t==0) or (b==0 and t==1) or a==b==0:
            out = self.rest
        else:
            out = canvas()
            with QPainter(out) as p:
                p.setRenderHints(HINTS)
                p.save()
                p.setWorldTransform(rotate(QPointF(234,483),blend("toe")),True)
                self.rig._foot(p,"left",Pose())
                p.restore()
                p.drawImage(QPointF(),self.fixed)
                for side, field in enumerate(("arm","counter")):
                    p.save()
                    p.setWorldTransform(rotate(PIVOTS[side],blend(field)),True)
                    sleeve = self.contact if side==0 and blend("finger")>=.53 else self.sleeves[side]
                    p.drawImage(self.rects[side],sleeve)
                    p.restore()
                p.drawImage(QPointF(),self.shoulder)
                self.rig._head(p,Pose(head_angle=blend("nod"),head_y=.43*blend("nod")),False)
        result = out.scaled(512,512,Qt.IgnoreAspectRatio,Qt.SmoothTransformation)
        result.setDevicePixelRatio(1.)
        return result

    def anchors(self, index):
        k = BEATS[index]
        l, r = rotate(PIVOTS[0],k.arm), rotate(PIVOTS[1],k.counter)
        head = self.rig._head_transform(Pose(head_angle=k.nod,head_y=.43*k.nod))
        result = {name:xy(head.map(QPointF(*pos))) for name,pos in
                  (("left_eye",(226,171)),("right_eye",(287,171)),("eye",(256,171)),("chin",(257,217)))}
        result.update(left_hand=xy(l.map(on_sleeve(34+88,167+177))),right_hand=xy(r.map(QPointF(370,290))),
                      left_wrist=xy(l.map(QPointF(155,281))),right_wrist=xy(r.map(QPointF(357,281))),
                      left_shoulder=xy(PIVOTS[0]),right_shoulder=xy(PIVOTS[1]),collar=[256,257],
                      left_foot=xy(rotate(QPointF(234,483),k.toe).map(QPointF(233,450))),right_foot=[277,450])
        return result


def build(output=None):
    artist = RhythmDrawings(PuppetRenderer(ROOT/"assets"))
    output = output or artist.folder
    target = output/"drawings.zip"
    stage = target.with_suffix(".building")
    def write(out, name, image):
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        if not image.save(buf,"WEBP",93):
            raise OSError(name)
        out.writestr(name,bytes(buf.data()))
    with ZipFile(stage,"w") as out:
        for i in range(len(BEATS)):
            image = artist.render_pair(i,i,0.)
            write(out,f"key-{i}.webp",image)
            if i:
                image.save(str(output/f"{i-1:02}.png"))
        for a,b in pairs_for(Scene.RHYTHM):
            for i in range(1,STEPS):
                write(out,f"{a}-{b}/{i:02}.webp",artist.render_pair(a,b,i/STEPS))
    stage.replace(target)
    poses = [artist.anchors(i) for i in range(len(BEATS))]
    for filename,data in (("registration.json",{"points":[{"eye":p["eye"]} for p in poses]}),
                          ("anchors.json",{f"{i:02}":p for i,p in enumerate(poses[1:])})):
        (output/filename).write_text(json.dumps(data,indent=2)+"\n",encoding="utf-8")


if __name__=="__main__":
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication([])
    build()

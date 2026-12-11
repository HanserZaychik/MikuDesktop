"""Playback and hit registration for the hand-painted daytime cels."""
from collections import OrderedDict
from functools import lru_cache
import json
import math
from zipfile import ZipFile

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage

from idle_choreography import SCENES, Scene, pinwheel_angle
from idle_exposures import STEPS, exposure


_NAMES = {scene: name for name, scene in SCENES.items()}
_BOOKS = OrderedDict()


def _book(path):
    key = path.resolve()
    bank = _BOOKS.get(key)
    if bank is not None:
        _BOOKS.move_to_end(key)
        return bank
    bank = ZipFile(path / "drawings.zip")
    _BOOKS[key] = bank
    while len(_BOOKS) > 4:
        _, evicted = _BOOKS.popitem(last=False)
        try:
            evicted.close()
        except OSError:
            pass
    return bank


def close_archives():
    """显式关闭所有缓存的手绘日常动作 ZipFile 句柄并清理帧缓存。"""
    while _BOOKS:
        _, bank = _BOOKS.popitem(last=False)
        try:
            bank.close()
        except OSError:
            pass
    _cel.cache_clear()
    try:
        from painted_idle_festival import close_archives as close_festival_archives
        close_festival_archives()
    except ImportError:
        pass


@lru_cache(maxsize=16)
def _cel(path, a, b, i):
    member = (f"key-{a}.webp" if a == b else f"{a}-{b}/{i:02}.webp")
    data = _book(path).read(member)
    image = QImage.fromData(data, "WEBP").convertToFormat(QImage.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise ValueError(f"Cannot decode painted idle drawing {path.name}/{member}")
    return image


def _drawing(path, a, b, t, festival=None):
    if a > b:
        a, b, t = b, a, 1.-t
    i = round(t*STEPS)
    if i == 0 or a == b:
        b, i = a, 0
    elif i == STEPS:
        a, i = b, 0
    art = _cel(path, a, b, i)
    if festival:
        from painted_idle_festival import dress_cel
        return dress_cel(path, a, b, i, art, festival)
    return art


@lru_cache(maxsize=4)
def _registration(path):
    return json.loads((path / "registration.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=2)
def _prop(path, name):
    return QImage(str(path / name)).convertToFormat(QImage.Format_ARGB32_Premultiplied)


def _landmark(points, a, b, t, name):
    left, right = points[a][name], points[b][name]
    return QPointF(left[0]+(right[0]-left[0])*t, left[1]+(right[1]-left[1])*t)


def active(rig, pose):
    return pose.idle_scene in _NAMES and pose.idle_visibility > .00001


def _sample(rig, pose):
    path = rig.directory / "idle-painted" / _NAMES[pose.idle_scene]
    return path, *exposure(pose.idle_scene, pose.idle_elapsed, pose.idle_release)


def draw(p, rig, pose):
    path, a, b, t = _sample(rig, pose)
    p.save()
    p.drawImage(QRectF(0., 0., 512., 512.), _drawing(path, a, b, t, getattr(rig, "festival_key", None)))
    shown = (1.-t if a else 0.) + (t if b else 0.)
    if pose.idle_scene == Scene.PETAL and shown > .005:
        points = _registration(path)["points"]
        petal = _prop(path, "petal.png")
        pos = _landmark(points, a, b, t, "petal")
        distance = math.dist(points[a]["petal"], points[b]["petal"])
        # A loose petal drifts across its descent; the arc vanishes at palm contact.
        drift = min(15., distance*.20)*math.sin(math.pi*t)
        p.translate(pos.x()+drift, pos.y()-drift*.35)
        palm = (1.-t if a == 3 else 0.) + (t if b == 3 else 0.)
        p.rotate((1.-palm)*(13.*math.sin(3.4*pose.idle_elapsed)+24.*math.sin(math.pi*t)))
        p.scale(1.-.30*palm, 1.-.41*palm)
        p.setOpacity(p.opacity()*shown)
        p.drawImage(QPointF(-petal.width()/2., -petal.height()/2.), petal)
    elif pose.idle_scene == Scene.PINWHEEL:
        registration = _registration(path)
        rotor = registration["rotor"]
        hub = _landmark(registration["points"], a, b, t, "hub")
        if shown > .005:
            p.setOpacity(p.opacity()*shown)
            p.translate(hub)
            p.rotate(pinwheel_angle(pose.idle_elapsed+.38*pose.idle_release) - 9.)
            blade = _prop(path, "rotor.png")
            p.scale(rotor["draw_size"]/blade.width(), rotor["draw_size"]/blade.width())
            p.drawImage(QPointF(-rotor["pivot"][0], -rotor["pivot"][1]), blade)
    p.restore()


def head_hit(rig, pose, x, y):
    path, a, b, t = _sample(rig, pose)
    eye = _landmark(_registration(path)["points"], a, b, t, "eye")
    # Register the original face matte under the corresponding painted eyes.
    head = rig.parts["head_open"]
    rect = rig.box("head_open").translated(eye.x()-256., eye.y()-171.)
    return rig.hit_test(head, (x-rect.x())*head.width()/rect.width(),
                        (y-rect.y())*head.height()/rect.height())

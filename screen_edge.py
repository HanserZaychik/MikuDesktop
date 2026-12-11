"""Release zones and layered taskbar/peek poses in Qt logical desktop coordinates."""
import ctypes
from ctypes import wintypes as _wt
from dataclasses import dataclass, replace
from functools import lru_cache
import math
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QTransform

import native
from render_effects import apply_directional_rim_light


SEAT_Y = 390.0                 # Pelvis on the ledge, in the 512 px puppet rig.
KIMONO_PEEK_INSET = 269.0      # 花间汉服侧边探头水平缩入（头宽 254px）。
PAJAMA_PEEK_INSET = 248.0      # 居家睡衣侧边探头水平缩入（头宽 182.95px，保证小半张脸优雅探出不露缝）。
SETTLE_SECONDS = .44
PEEK_SECONDS = .68
UNFOLD_SECONDS = .30
SEATED_FLOWERS = frozenset(("petals", "breeze_spring", "breeze_summer", "breeze_autumn", "breeze_winter"))


class _MonitorInfoEx(ctypes.Structure):
    """模块级缓存的 MONITORINFOEXW 结构体，避免每次任务栏探测重复定义 ctypes 类型。"""
    _fields_ = [
        ("cbSize", _wt.DWORD),
        ("monitor", _wt.RECT),
        ("work", _wt.RECT),
        ("flags", _wt.DWORD),
        ("device", _wt.WCHAR * 32),
    ]


_USER32 = None


def _init_user32():
    """初始化并配置 user32 WinDLL 的完整 argtypes/restype。"""
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.FindWindowExW.argtypes = [_wt.HWND, _wt.HWND, _wt.LPCWSTR, _wt.LPCWSTR]
    api.FindWindowExW.restype = _wt.HWND
    api.MonitorFromWindow.argtypes = [_wt.HWND, _wt.DWORD]
    api.MonitorFromWindow.restype = _wt.HANDLE
    api.GetMonitorInfoW.argtypes = [_wt.HANDLE, ctypes.POINTER(_MonitorInfoEx)]
    api.GetMonitorInfoW.restype = _wt.BOOL
    api.GetWindowRect.argtypes = [_wt.HWND, ctypes.POINTER(_wt.RECT)]
    api.GetWindowRect.restype = _wt.BOOL
    api.IsWindowVisible.argtypes = [_wt.HWND]
    api.IsWindowVisible.restype = _wt.BOOL
    return api


if native.IS_WINDOWS:
    _USER32 = _init_user32()


def _get_user32():
    global _USER32
    if _USER32 is None:
        _USER32 = _init_user32()
    return _USER32


def _ease(t):
    t = max(0., min(1., t))
    return t*t*(3.-2.*t)


def taskbar_rect(screen):
    """Return this display's visible horizontal shell taskbar, in logical pixels."""
    if not native.IS_WINDOWS:
        return QRect()
    api = _get_user32()
    geo = screen.geometry()
    for cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        handle = None
        while True:
            handle = api.FindWindowExW(None, handle, cls, None)
            if not handle:
                break
            info, bar = _MonitorInfoEx(), _wt.RECT()
            info.cbSize = ctypes.sizeof(info)
            monitor = api.MonitorFromWindow(handle, 2)
            if not (api.IsWindowVisible(handle) and api.GetMonitorInfoW(monitor, ctypes.byref(info))
                    and info.device.casefold() == screen.name().casefold()
                    and api.GetWindowRect(handle, ctypes.byref(bar))):
                continue
            m = info.monitor
            # Relative monitor coordinates handle negative origins and fractional DPR.
            xscale = geo.width() / max(1, m.right-m.left)
            yscale = geo.height() / max(1, m.bottom-m.top)
            rect = QRect(geo.x()+round((bar.left-m.left)*xscale), geo.y()+round((bar.top-m.top)*yscale),
                         round((bar.right-bar.left)*xscale), round((bar.bottom-bar.top)*yscale)).intersected(geo)
            if (rect.width() > rect.height()*2 and rect.height() > 3
                    and (rect.bottom() >= geo.bottom()-2 or rect.top() <= geo.top()+2)):
                return rect
    return QRect()


def exposed_side(screen, screens, side, logical_y):
    """An abutting monitor is a passage for dragging; account for mixed-DPI islands."""
    geo = screen.geometry()
    dpr = screen.devicePixelRatio() if native.IS_WINDOWS else 1.
    edge = geo.x() + (round(geo.width()*dpr) if side == "right" else 0)
    y = geo.y() + (logical_y-geo.y())*dpr
    for other in screens:
        if other == screen:
            continue
        r = other.geometry()
        scale = other.devicePixelRatio() if native.IS_WINDOWS else 1.
        boundary = r.x() if side == "right" else r.x()+round(r.width()*scale)
        if abs(edge-boundary) <= 1 and r.y() <= y < r.y()+round(r.height()*scale):
            return False
    return True


def exposed_top(screen, screens, logical_x):
    """Check the horizontal part of the top edge under the user's pointer."""
    geo = screen.geometry()
    scale = screen.devicePixelRatio() if native.IS_WINDOWS else 1.
    x = geo.x() + (logical_x - geo.x())*scale
    for other in screens:
        if other == screen:
            continue
        bounds = other.geometry()
        dpr = other.devicePixelRatio() if native.IS_WINDOWS else 1.
        if (abs(geo.top() - (bounds.y() + round(bounds.height()*dpr))) <= 1
                and bounds.x() <= x < bounds.x() + round(bounds.width()*dpr)):
            return False
    return True


def swing_area(geo, available, bar):
    area = available.intersected(geo)
    if not bar.isEmpty() and bar.top() <= geo.top()+2:
        area.setTop(max(area.top(), bar.bottom()+1))
    return area


def swing_contact_x(geo, area, pointer, pos, size, *, pointer_only=False):
    reach = min(24, max(12, round(size*.07)))
    bounds = geo.top(), area.top()
    if any(abs(pointer.y()-y) <= reach for y in bounds):
        return pointer.x()
    # The standing head texture begins 8/512 down the rig, below the widget's
    # 5px padding. A user holding the torso can see the crown meet the ledge.
    crown = pos.y() + 5 + size*8/512
    if not pointer_only and any(abs(crown-y) <= reach for y in bounds):
        return pos.x() + size//2
    return None


def release_zone(screen, screens, pointer, pos, size, bar, *, pointer_only=False):
    geo = screen.geometry()
    reach = min(24, max(12, round(size*.07)))
    sides = (("left", pointer.x()-geo.left(), pos.x()+size*.20-geo.left()),
             ("right", geo.right()-pointer.x(), geo.right()-(pos.x()+size*.80)))
    for side, distance, _ in sides:
        if distance <= reach and exposed_side(screen, screens, side, pointer.y()):
            return side
    available = getattr(screen, "availableGeometry", screen.geometry)()
    area = swing_area(geo, available, bar)
    contact_x = swing_contact_x(geo, area, pointer, pos, size, pointer_only=pointer_only)
    if contact_x is not None:
        left = max(area.left(), min(contact_x-size//2, area.right()-size+1))
        if (area.width() >= size and area.height() >= size+14 and area.left() <= contact_x <= area.right()
                and exposed_top(screen, screens, contact_x) and exposed_top(screen, screens, left+size//2)):
            return "swing"
        return None  # Leave internal top seams open for moving between displays.
    if not pointer_only:
        for side, _, silhouette in sides:
            if silhouette < -1 and exposed_side(screen, screens, side, pointer.y()):
                return side
    if not bar.isEmpty() and bar.bottom() >= geo.bottom()-2:
        foot_y = pos.y() + 5 + size * 489 / 512
        aligned = bar.left() <= pos.x()+size/2 <= bar.right()
        if aligned and (abs(pointer.y()-bar.top()) <= reach or
                        (not pointer_only and abs(foot_y-bar.top()) <= reach)):
            return "sit"
    return None


@dataclass
class EdgeDock:
    kind: str
    screen_name: str
    origin: QPoint
    target: QPoint
    since: float
    painted_age: float = 0.
    play: float = 0.
    auto: bool = False
    return_pos: QPoint | None = None
    stay_seconds: float | None = None
    rest_elapsed: float = 0.0
    target_hwnd: int = 0
    window_offset_x: int = 0
    window_rect: QRect | None = None

    def at(self, now):
        duration = SETTLE_SECONDS if self.kind == "sit" else PEEK_SECONDS
        mix = _ease((now-self.since)/duration)
        return self.origin + (self.target-self.origin)*mix


def dock_target(kind, geometry, available, origin, size, bar):
    if kind == "swing":
        area = swing_area(geometry, available, bar)
        return QPoint(max(area.left(), min(origin.x(), area.right()-size+1)), area.top())
    if kind == "sit":
        x = max(available.left(), min(origin.x(), available.right()-size+1))
        return QPoint(x, round(bar.top()-5-size*SEAT_Y/512))
    x = geometry.left() if kind == "left" else geometry.right()-size+1
    y = max(available.top(), min(origin.y(), available.bottom()-size-13))
    return QPoint(x, y)


def play_pulse(elapsed):
    """An occasional tuck, a short wait, then a curious second look."""
    if elapsed < 4.5:
        return 0.
    t = (elapsed-4.5) % 17.3
    hide = _ease(t/.82)*(1-_ease((t-1.13)/.86))
    lean_out = _ease((t-1.58)/.72)*(1-_ease((t-2.55)/.92))
    return hide-.42*lean_out


def flower_gaze(phase):
    """Follow a passing blossom for a moment, then relax the neck."""
    t = (phase % 8.4)/3.8
    attention = _ease(t/.22)*(1-_ease((t-.70)/.30))
    return ((-.72+1.25*t)*attention, (-.59+.78*t)*attention)


def _peek_tilt(elapsed, play):
    curious = .5 + .5*math.sin(elapsed*1.13-.8)
    return 38.+curious*3.5-6.5*play


def peek_transform(kind, elapsed, play=0., *, inset=KIMONO_PEEK_INSET):
    """Tilt from the head/neck junction and tuck the lower body behind the edge."""
    mix = _ease(elapsed/PEEK_SECONDS)
    inward = 1 if kind == "left" else -1
    curious = .5 + .5*math.sin(elapsed*1.13-.8)
    transform = QTransform()
    transform.translate(inward * (-float(inset) + curious*15-39*play)*mix, (43-3*curious+5*play)*mix)
    transform.translate(256, 170)
    transform.rotate(inward*_peek_tilt(elapsed, play)*mix)
    transform.translate(-256, -170)
    return transform


@dataclass
class PeekUnfold:
    """Straighten around the part the user actually grabbed, in rig coordinates."""
    kind: str
    grip: QPointF
    entered: float
    since: float
    painted_age: float = 0.
    play: float = 0.

    def frame(self, age):
        inward = 1 if self.kind == "left" else -1
        start = _ease(self.entered/PEEK_SECONDS)
        remaining = start*(1-_ease(age/UNFOLD_SECONDS))
        transform = QTransform()
        transform.translate(self.grip.x(), self.grip.y())
        transform.rotate(inward*_peek_tilt(self.entered, self.play)*remaining)
        transform.translate(-self.grip.x(), -self.grip.y())
        return remaining, transform


def rig_point(size, local):
    return QPointF(local.x()*512/size, (local.y()-5)*512/size)


def local_point(size, rig):
    return QPointF(rig.x()*size/512, 5+rig.y()*size/512)


def standing_point(kind, elapsed, size, local, play=0., *, peek_inset=KIMONO_PEEK_INSET):
    """Map the visible part back to the normal portrait so a drag stays under the hand."""
    if kind == "sit":
        return QPointF(local)
    if kind == "swing":
        from swing_art import swing_rider_contact
        return swing_rider_contact(size, elapsed, local)
    inverse, _ = peek_transform(kind, elapsed, play, inset=peek_inset).inverted()
    return local_point(size, inverse.map(rig_point(size, local)))


def head_anchor(kind, elapsed, size, unfolding=None, *, play=0., peek_inset=KIMONO_PEEK_INSET):
    if kind == "sit":
        return QPoint(size//2, 12)
    if kind == "swing":
        from swing_art import swing_head_anchor
        return swing_head_anchor(size, elapsed)
    inward = 1 if kind == "left" else -1
    if unfolding:
        mix, matrix = unfolding.frame(elapsed)
    else:
        mix, matrix = _ease(elapsed/PEEK_SECONDS), peek_transform(kind, elapsed, play, inset=peek_inset)
    crown = matrix.map(QPointF(256+inward*28*mix, 10*512/size*(1-mix)+32*mix))
    return QPoint(round(max(4, min(size-4, crown.x()*size/512))), round(5+crown.y()*size/512))


def _skin_assets_dir(rig) -> Path | None:
    """解析皮肤变体的专属资产根目录（优先读取 rig.skin_assets_dir，缺失时按 skin_variant_key 兜底）。"""
    raw = getattr(rig, "skin_assets_dir", None)
    if raw:
        return Path(raw)
    variant = getattr(rig, "skin_variant_key", "")
    if isinstance(variant, str) and variant.strip():
        if rig.directory:
            cand = Path(rig.directory) / "skins" / variant.strip()
            if cand.is_dir():
                return cand
    return None


def _seated_shin(rig, side):
    # The stacked rig's standing feet have a hard cut across the top of each
    # calf. Extend only the painted skin which goes UNDER the hem. Keep the
    # original ankle, ribbons and shoe at their exact source pixel dimensions.
    if getattr(rig, "_seated_shins_owner", None) != id(rig) or not hasattr(rig, "_seated_shins"):
        rig._seated_shins = {}
        rig._seated_shins_owner = id(rig)
    original = rig.parts[side+"_foot"]
    ck = int(original.cacheKey())
    cached = rig._seated_shins.get(side)
    if cached is None or cached[0] != ck:
        box = rig.box(side+"_foot")
        overlap = 22.  # Rig pixels from the old cut up to the hidden knee joint.
        extra = round(overlap * original.height() / box.height())
        calf = round(original.height()*.22)
        texture = QImage(original.width(), original.height()+extra, QImage.Format_ARGB32_Premultiplied)
        texture.fill(Qt.transparent)
        p = QPainter(texture)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRect(0, 0, texture.width(), extra+calf), original, QRect(0, 0, original.width(), calf))
        lower = QRect(0, calf, original.width(), original.height()-calf)
        p.drawImage(lower.translated(0, extra), original, lower)
        p.end()
        rig._seated_shins[side] = (ck, texture, extra * box.height()/original.height())
    return rig._seated_shins[side][1], rig._seated_shins[side][2]


def _sitting_leg(rig, painter, name, sign, swing, mix):
    box = rig.box(name+"_foot")
    if mix <= .001:
        texture, overlap = _seated_shin(rig, name)
        painter.drawImage(QRectF(box.x(),box.y()-overlap,box.width(),box.height()+overlap),texture)
        return
    knee_x = box.center().x()+sign*7*mix
    knee_y = box.top()-22.-16*mix
    settle = _ease((mix-.58)/.42)
    skin_dir = _skin_assets_dir(rig)
    if mix < .58:
        atlas = _foot_drawings(Path(rig.directory), "sit-"+name, skin_dir)
        index = round(15*_ease(mix/.58))
    else:
        atlas = _foot_drawings(Path(rig.directory), "dangling", skin_dir)
        phase = swing*settle
        index = round(24+(12 if phase > 0. else 24)*phase)
    painter.save()
    painter.translate(knee_x, knee_y)
    painter.rotate((-sign*2.3+swing*4.8)*settle)
    if name == "right":
        painter.scale(-1.,1.)
    # Each pose includes the whole calf, buckle and shoe under the opaque lap.
    # The changing instep and outsole carry the kick even at desktop scale.
    painter.drawImage(QRectF(-80/3,0.,160/3,320/3),atlas,
                      QRectF((index%8)*160,(index//8)*320,160,320))
    painter.restore()


@lru_cache(maxsize=12)
def _foot_drawings(directory, name, skin_dir=None):
    base_dir = Path(directory)
    candidates = []
    if skin_dir is not None:
        candidates.append(Path(skin_dir) / "taskbar-seat" / (name + ".webp"))
    candidates.append(base_dir / "taskbar-seat" / (name + ".webp"))
    for path in candidates:
        if path.is_file():
            image = QImage(str(path))
            if not image.isNull():
                return image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    raise ValueError(f"Missing seated leg paintings: {name}")


def _sit(rig, painter, pose, elapsed, speaking, play=0.):
    mix = _ease(elapsed/SETTLE_SECONDS)
    if play:
        pose = replace(pose, head_angle=pose.head_angle-3.8*play, head_x=pose.head_x-1.6*play,
                       gesture_l=pose.gesture_l-7.*play, wrist_l=pose.wrist_l+2.7*play)
    pendulum = math.sin(elapsed*3.35+.25*math.sin(elapsed*1.2))
    sides = (("left", -1, pendulum), ("right", 1, math.sin(elapsed*3.35+2.14)))
    # Both shins hinge at the underside of the lap. Small foreshortening and
    # independently lagging shoes distinguish a pendulum swing from a walking step.
    painter.save()
    painter.translate(0, pose.bob*.4)
    for name, sign, swing in sides:
        _sitting_leg(rig, painter, name, sign, swing, mix)
    painter.save()
    painter.translate(0, 90)
    painter.scale(1, 1-.15*mix)
    painter.translate(0, -90)
    rig._hair(painter, "left_hair", pose.hair_left, pose)
    rig._hair(painter, "right_hair", pose.hair_right, pose)
    painter.restore()
    def cloth(u, v, x, y):
        # The upper torso keeps its length. Fabric spreads across the bent
        # knees, then falls a little below them along the scalloped hem.
        low = _ease((v-.40)/.60)
        lap = math.sin(math.pi*max(0., (v-.30)/.70))
        knee = math.exp(-((abs(u-.5)-.20)/.15)**2)
        sleeve = _ease((abs(u-.5)-.20)/.21) * math.sin(math.pi*_ease((v-.04)/.58))
        x += (u-.5)*(39*lap+14*low-21*sleeve)*mix
        y += mix*(8*sleeve-66*low-8*knee*lap)
        return x, y
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, False)
    rig._body(painter, pose, seated_drape=cloth)
    painter.restore()
    rig.draw_neck_collar_ao(painter, pose)
    rig._head(painter, pose, speaking)
    if pose.huff:
        rig._breath_wisp(painter, pose, pose.huff)
    painter.restore()


class PeekCache:
    """Cache the assembled sleeves, feet and ponytails in the puppet's own coordinates."""

    bounds = QRectF(-96, -16, 704, 552)

    def __init__(self):
        self.key = None
        self.sample_time = -1.
        self.back = QImage()

    def backplate(self, rig, pose, size, dpr, kind, elapsed, mix):
        key = (rig, size, dpr, kind)
        # Translate and rotate the composite every display frame; the small
        # secondary cloth deformations can be sampled more slowly than the neck.
        interval = 1/30 if elapsed < PEEK_SECONDS+.4 or pose.irritation > .02 else 1/15
        if self.key == key and 0 <= elapsed-self.sample_time < interval:
            return self.back
        # Fine features (eyes, mouth, bangs and hair ornaments) are drawn
        # separately at full output DPR. Bound the secondary cloth texture.
        density = max(.8, min(1.35, size*dpr/512))
        bounds = self.bounds
        if self.key != key:
            self.back = QImage(round(bounds.width()*density), round(bounds.height()*density),
                               QImage.Format_ARGB32_Premultiplied)
            self.key = key
        self.sample_time = elapsed
        self.back.fill(Qt.transparent)
        p = QPainter(self.back)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.scale(self.back.width()/bounds.width(), self.back.height()/bounds.height())
        p.translate(-bounds.left(), -bounds.top())
        rig._foot(p, "left", pose)
        rig._foot(p, "right", pose)
        p.translate(0, pose.bob*512/300)
        rig._around(p, 256, rig._body_pivot_y(pose), pose.body_angle)
        inward = 1 if kind == "left" else -1
        for side in ("left", "right"):
            name = side+"_hair"
            box = rig.box(name)
            px, py = rig.config["parts"][name]["pivot"]
            p.save()
            rig._around(p, box.x()+px*box.width(), box.y()+py*box.height(), inward*18*mix)
            rig._hair(p, name, pose.hair_left if side == "left" else pose.hair_right, pose)
            p.restore()
        rig._body(p, pose)
        p.end()
        return self.back


def _edge_face_guard_rect(size, pose, *, kind="sit", world=None):
    """计算边缘坐姿/探头姿态下的脸心保护椭圆（逻辑画布坐标），确保边光零染脏脸颊。"""
    scale = float(size) / 512.0
    head_x = float(pose.head_x or 0.0) if pose is not None else 0.0
    head_y = float(pose.head_y or 0.0) if pose is not None else 0.0
    bob = float(pose.bob or 0.0) if pose is not None else 0.0
    turn = max(-1.0, min(1.0, float(pose.turn or 0.0))) if pose is not None else 0.0
    factor = 512.0 / 300.0
    bob_dy = bob * 0.4 if kind == "sit" else bob * factor
    cx = 256.0 + head_x * factor + turn * 4.0
    cy = 176.0 + bob_dy + head_y * factor
    base_rig = QRectF(cx - 93.0, cy - 76.0, 186.0, 152.0)
    mapped = world.mapRect(base_rig) if world is not None else base_rig
    return QRectF(
        mapped.x() * scale,
        5.0 + mapped.y() * scale,
        mapped.width() * scale,
        mapped.height() * scale,
    )


def _apply_edge_lighting(renderer, image, size, pose, lighting_profile, *, kind="sit", world=None):
    if (
        lighting_profile is None
        or not lighting_profile.enabled
        or float(lighting_profile.rim_opacity or 0.0) <= 0.005
    ):
        return image
    rim_bufs = getattr(renderer, "_rim_buffers", None)
    if rim_bufs is None:
        rim_bufs = {}
        try:
            renderer._rim_buffers = rim_bufs
        except (AttributeError, TypeError):
            pass
    return apply_directional_rim_light(
        image,
        lighting_profile,
        face_guard_rect=_edge_face_guard_rect(size, pose, kind=kind, world=world),
        work_buffers=rim_bufs,
    )


def _peek(rig, size, pose, dpr, side, elapsed, speaking, cache, unfolding, play, *, lighting_profile=None):
    if unfolding is not None:
        mix, world = unfolding.frame(elapsed)
        play = unfolding.play
    else:
        mix, world = _ease(elapsed/PEEK_SECONDS), peek_transform(side, elapsed, play)
    inward = 1 if side == "left" else -1
    hand = 14.+5.*play
    pose = replace(pose, gaze_x=pose.gaze_x*(1-.64*mix)+(.62-.32*play)*inward*mix,
                   look_yaw=pose.look_yaw*(1-.60*mix)+(.24-.20*play)*inward*mix,
                   gesture_r=pose.gesture_r*(1-mix)+(hand*mix if inward > 0 else 0.),
                   gesture_l=pose.gesture_l*(1-mix)-(hand*mix if inward < 0 else 0.))
    image = QImage(round(size*dpr), round((size+14)*dpr), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
    p.translate(0, 5)
    p.scale(size/512, size/512)
    p.setWorldTransform(world, True)
    p.drawImage(cache.bounds, cache.backplate(rig, pose, size, dpr, side, elapsed, mix))
    p.translate(0, pose.bob*512/300)
    rig._around(p, 256, rig._body_pivot_y(pose), pose.body_angle)
    rig.draw_neck_collar_ao(p, pose)
    rig._head(p, pose, speaking)
    if pose.huff:
        rig._breath_wisp(p, pose, pose.huff)
    p.end()
    return _apply_edge_lighting(rig, image, size, pose, lighting_profile, kind=side, world=world)


def render_edge(
    renderer,
    size,
    pose,
    dpr,
    kind,
    elapsed,
    speaking=False,
    *,
    cache=None,
    unfolding=None,
    play=0.,
    lighting_profile=None,
):
    if kind != "sit":
        return _peek(
            renderer, size, pose, dpr, kind, elapsed, speaking,
            cache or PeekCache(), unfolding, play,
            lighting_profile=lighting_profile,
        )
    # Resolve the fine outline, shoe ribbons and warped cloth from at least a
    # rig-sized image before reducing them to the usual 220–300 logical pixels.
    sampling = max(dpr, min(2., 560/size))
    image = QImage(round(size*sampling), round((size+14)*sampling), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(sampling)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
    p.translate(0, 5)
    p.scale(size/512, size/512)
    _sit(renderer, p, pose, elapsed, speaking, play)
    p.end()
    if sampling > dpr:
        image = image.scaled(round(size*dpr), round((size+14)*dpr), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    image.setDevicePixelRatio(dpr)
    return _apply_edge_lighting(renderer, image, size, pose, lighting_profile, kind="sit", world=None)

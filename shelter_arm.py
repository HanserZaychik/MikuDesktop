"""Parasol exposure sheet and compositing for painted kimono sleeves."""
from copy import copy
from functools import lru_cache
from pathlib import Path
from threading import Event
from weakref import WeakSet

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

from miku_render.render_common import (
    ASSETS as _ASSETS,
    SLEEVE_TILE as _SLEEVE_TILE,
    SleeveCel,
    body_matrix as _body_matrix,
    cel_at,
    clear_cache as _clear_common_cache,
    costume_matrix as _costume_matrix,
    load_sleeve_underpainting as _underpainting,
    load_umbrella_drawings as _drawings,
    local_grip,
    local_shaft_top,
    paint_bamboo_grip,
    resolve_image_path as _resolve_image_path,
)
from render_effects import apply_directional_rim_light


_FORMAT = QImage.Format_ARGB32_Premultiplied
# 原图 master 单张可达数 MB，上限收敛至 6 张（LRU 淘汰），由 reduced 承担常规缩放绘制
_MASTER_CACHE_SIZE = 6
_ACTIVE_PAINTINGS: WeakSet = WeakSet()


class _Paintings:
    """Textures belong to one currently displayed prop on one renderer."""
    def __init__(self, directory, festival_key=None):
        self.directory = Path(directory)
        self.festival_key = festival_key or ""
        self.released = Event()
        self.read_job = self.read_request = None
        self.last_lift = 0.

        @lru_cache(maxsize=_MASTER_CACHE_SIZE)
        def master(path):
            resolved = _resolve_image_path(path)
            image = QImage(str(resolved))
            if image.isNull():
                raise ValueError(f"Missing sleeve drawing {path}")
            image = image.convertToFormat(_FORMAT)
            if festival_key:
                from festival_costume import weather_fabric
                image = weather_fabric(image, festival_key, path)
            return image

        @lru_cache(maxsize=48)
        def reduced(path, divisor):
            image = master(path)
            return image.scaled(max(1,image.width()//divisor),max(1,image.height()//divisor),
                                Qt.IgnoreAspectRatio,Qt.SmoothTransformation)

        self.master, self.reduced = master, reduced
        _ACTIVE_PAINTINGS.add(self)

    def clear_cache(self):
        """显式清空该实例持有的原图与缩略图缓存。"""
        self.master.cache_clear()
        self.reduced.cache_clear()

    def close(self):
        self.released.set()
        if self.read_job is not None:
            self.read_job.cancel()
        self.clear_cache()


def clear_cache(rig=None):
    """供外部内存回收调用：释放原图/缩略图贴图与曝光表缓存。"""
    _clear_common_cache()
    if rig is not None:
        release_weather_art(rig)
        return
    for paintings in list(_ACTIVE_PAINTINGS):
        paintings.clear_cache()


def release_weather_art(rig):
    paintings = getattr(rig, "_weather_paintings", None)
    if paintings is not None:
        rig._weather_paintings = rig._shelter_costume = None
        paintings.close()


def _skin_assets_dir(rig) -> Path | None:
    """解析非节日状态下变体皮肤的专属资产根目录。"""
    if getattr(rig, "festival_key", ""):
        return None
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


def _umbrella_assets_root(rig) -> Path:
    """当变体皮肤自带 umbrella-cels/rig.json 时返回皮肤目录，否则回退默认 assets 目录。"""
    skin_dir = _skin_assets_dir(rig)
    if skin_dir is not None and (skin_dir / "umbrella-cels" / "rig.json").is_file():
        return skin_dir
    return Path(rig.directory)


def _is_skin_native_umbrella_dir(rig, directory: Path) -> bool:
    """判断图集目录是否为皮肤原生 umbrella-cels（原生绘色绝不叠加节日/冰青染色）。"""
    skin_dir = _skin_assets_dir(rig)
    if skin_dir is None:
        return False
    native_dir = skin_dir / "umbrella-cels"
    if not (native_dir / "rig.json").is_file():
        return False
    try:
        return Path(directory).resolve() == native_dir.resolve()
    except OSError:
        return Path(directory) == native_dir


def _load_skin_bare_body_right(rig) -> QImage | None:
    """非节日态下优先加载皮肤原生去右臂躯干 bare_body_right.webp（兜底防右肩误切）。"""
    skin_dir = _skin_assets_dir(rig)
    if skin_dir is None:
        return None
    path = _resolve_image_path(skin_dir / "bare_body_right.webp")
    if not path.is_file():
        return None
    img = QImage(str(path))
    if img.isNull() or img.size() != rig.parts["body"].size():
        return None
    return img.convertToFormat(_FORMAT)


def _paintings_for(rig, directory):
    directory = Path(directory)
    if _is_skin_native_umbrella_dir(rig, directory):
        effective_key = ""
    else:
        from festival_costume import fabric_key_for_rig
        effective_key = fabric_key_for_rig(rig)
    paintings = getattr(rig, "_weather_paintings", None)
    if (
        paintings is None
        or paintings.directory != directory
        or paintings.festival_key != effective_key
    ):
        release_weather_art(rig)
        rig._weather_paintings = paintings = _Paintings(directory, effective_key or None)
    return paintings


def _area_divisor(ratio):
    divisor = 1
    while divisor < 8 and ratio >= 2*divisor:
        divisor *= 2
    return divisor


class _Costume:
    def __init__(self, rig):
        from festival_costume import fabric_key_for_rig
        native = _load_skin_bare_body_right(rig)
        if native is None:
            if fabric_key_for_rig(rig):
                from festival_costume import bare_garment
                native = bare_garment(rig, right_only=True)
            else:
                native = rig.parts["body"].copy()
                with QPainter(native) as p:
                    p.setCompositionMode(QPainter.CompositionMode_Source)
                    p.drawImage(_SLEEVE_TILE.topLeft(),_underpainting(rig.directory))
        # Share the face, physics and untouched body artwork with the ordinary
        # puppet. Only this costume's body has the original right arm removed.
        self.rig = copy(rig)
        self.rig.parts = dict(rig.parts,body=native)

    def draw(self, p, cel, directory):
        # Load on exposure so opening the first umbrella never decodes the
        # whole animation at once. Reuse the area-filtered images at each DPR.
        path = directory / cel.file
        paintings = _paintings_for(self.rig, directory)
        master = paintings.master(path)
        source = getattr(cel,"source",None)
        tile = source if source is not None else master.rect()
        transform = p.deviceTransform()
        width = cel.rect.width()*transform.m11()
        height = cel.rect.height()*transform.m22()
        ratio = min(tile.width()/max(1.,width),tile.height()/max(1.,height))
        divisor = _area_divisor(ratio)
        image = paintings.reduced(path,divisor) if divisor > 1 else master
        if source is None:
            p.drawImage(cel.rect,image)
        else:
            # Atlas islands have transparent gutters for area filtering. Only
            # this registered exposure is drawn, including on the front pass.
            source_tile = QRectF(source.x()/divisor,source.y()/divisor,
                                 source.width()/divisor,source.height()/divisor)
            p.drawImage(cel.rect,image,source_tile)


def _render_rig_with_lighting(rig, size, pose, dpr, speaking, offset_x, lighting_profile):
    if lighting_profile is None:
        return rig.render(size, pose, dpr, speaking, offset_x)
    try:
        return rig.render(size, pose, dpr, speaking, offset_x, lighting_profile=lighting_profile)
    except TypeError:
        return rig.render(size, pose, dpr, speaking, offset_x)


def render_sheltered(rig, size, pose, opening, dpr=1., speaking=False, offset_x=0., lighting_profile=None):
    if opening <= 0:
        release_weather_art(rig)
        return _render_rig_with_lighting(rig, size, pose, dpr, speaking, offset_x, lighting_profile)

    umbrella_root = _umbrella_assets_root(rig)
    cel = cel_at(opening, umbrella_root)
    if cel.phase == 0:
        # Keep the exact idle sleeve, including its live wrist and cloth motion,
        # for the first exposure and the final exposure when lowering the arm.
        return _render_rig_with_lighting(rig, size, pose, dpr, speaking, offset_x, lighting_profile)
    handle = (cel.grip, opening) if cel.shaft_top is None else None
    return render_painted_sleeve(rig, size, pose, cel, umbrella_root / "umbrella-cels",
                                 dpr, speaking, offset_x, unheld_handle=handle,
                                 lighting_profile=lighting_profile)


def render_painted_sleeve(rig, size, pose, cel, directory, dpr=1., speaking=False, offset_x=0.,
                          unheld_handle=None, front=None, lighting_profile=None):
    """Register one sleeve to the body, with an optional prop in front of the hair."""
    _paintings_for(rig, directory)
    costume = getattr(rig, "_shelter_costume", None)
    if costume is None:
        costume = rig._shelter_costume = _Costume(rig)
    size = max(64, int(size))
    dpr = min(4., max(1., float(dpr)))
    pw, ph = round(size * dpr), round((size + 14) * dpr)
    image = QImage(pw, ph, _FORMAT)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    ox = max(-1., min(1., offset_x))
    body = _body_matrix(pose)
    costume_matrix = _costume_matrix(pose)
    use_rim = (
        lighting_profile is not None
        and lighting_profile.enabled
        and float(lighting_profile.rim_opacity or 0.0) > 0.005
    )

    def _paint_foreground(tp: QPainter) -> None:
        rig._foot(tp, "left", pose)
        rig._foot(tp, "right", pose)
        tp.save()
        tp.setWorldTransform(body, True)
        rig._hair(tp, "left_hair", pose.hair_left, pose)
        rig._hair(tp, "right_hair", pose.hair_right, pose)
        costume.rig._body(tp, pose)
        tp.restore()

        tp.save()
        tp.setWorldTransform(costume_matrix, True)
        if front is not None:
            behind = QPainterPath()
            behind.addRect(cel.rect)
            tp.setClipPath(behind.subtracted(front), Qt.IntersectClip)
        costume.draw(tp, cel, directory)
        tp.restore()
        # During anticipation the hand is still outside the bamboo. Draw its
        # unoccupied handle in front of the sleeve, at the depth of the first
        # inked handle. The later drawings include its occlusion by the grip.
        if unheld_handle is not None:
            point, opening = unheld_handle
            paint_bamboo_grip(tp, costume_matrix.map(point), opening)
        tp.save()
        tp.setWorldTransform(body, True)
        rig.draw_neck_collar_ao(tp, pose)
        rig._head(tp, pose, speaking)
        if pose.huff:
            rig._breath_wisp(tp, pose, pose.huff)
        tp.restore()
        if front is not None:
            tp.setWorldTransform(costume_matrix, True)
            tp.setClipPath(front, Qt.IntersectClip)
            costume.draw(tp, cel, directory)

    prev_light = rig._active_lighting_profile
    rig._active_lighting_profile = lighting_profile
    try:
        with QPainter(image) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(ox, 5.)
            p.scale(size / 512., size / 512.)
            if hasattr(rig, "_contact_shadow"):
                rig._contact_shadow(p, pose)
            if not use_rim:
                _paint_foreground(p)
            else:
                char_img = QImage(pw, ph, _FORMAT)
                char_img.setDevicePixelRatio(dpr)
                char_img.fill(Qt.transparent)
                with QPainter(char_img) as cp:
                    cp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    cp.translate(ox, 5.)
                    cp.scale(size / 512., size / 512.)
                    _paint_foreground(cp)
                face_guard = rig._face_guard_rect(size, pose, ox)
                rim_bufs = rig._rim_buffers
                if rim_bufs is None:
                    rim_bufs = rig._rim_buffers = {}
                lit_char = apply_directional_rim_light(
                    char_img,
                    lighting_profile,
                    face_guard_rect=face_guard,
                    work_buffers=rim_bufs,
                )
                p.resetTransform()
                p.drawImage(QPointF(0.0, 0.0), lit_char)
    finally:
        rig._active_lighting_profile = prev_light
    rig.last_image = image
    return image

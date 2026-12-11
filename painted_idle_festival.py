"""Replay each holiday's own articulated costume over the corresponding daytime cel."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import logging
from pathlib import Path
import struct
from struct import Struct
import threading
from zipfile import BadZipFile, ZipFile, is_zipfile

from PySide6.QtGui import QImage, QPainter

from festival_costume import _FABRIC
from idle_exposures import STEPS
from miku_core.runtime_log import log_exception_throttled


_LOG = logging.getLogger(__name__)
_COSTUMES = frozenset(_FABRIC)
_HEADER = Struct("<HHI")
_FORMAT = QImage.Format_ARGB32_Premultiplied
_BOOKS = OrderedDict()
_LOCK = threading.RLock()
# 仅缓存极少量已解码的局部差分补丁（当前帧 + 相邻预读帧），总内存严格控制在几 MB 内
_PATCH_CACHE = OrderedDict()
_PATCH_CACHE_MAX = 4
_MISSING = object()
_LAST_FRAME = {}
_PENDING_PREFETCH = set()
_GENERATION = 0
_PREFETCH_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="miku-festival-idle")
_LOGGED_MISSING: set[str] = set()


def _log_missing_once(token: str, msg: str, *args) -> None:
    if token not in _LOGGED_MISSING:
        _LOGGED_MISSING.add(token)
        _LOG.debug(msg, *args)


def has_festival_idle_addon(assets_dir, festival_key=None) -> bool:
    """检测节日手绘小动作扩展包 (assets/festival-costumes/painted-idle) 是否完整可用。"""
    base = Path(assets_dir)
    idle_dir = base if base.name == "painted-idle" else (base / "festival-costumes" / "painted-idle")
    cels_dir = idle_dir / "cels"
    if not idle_dir.is_dir() or not cels_dir.is_dir():
        return False

    def _has_key(key: str) -> bool:
        rest_path = idle_dir / f"{key}-rest.webp"
        try:
            if not rest_path.is_file() or rest_path.stat().st_size <= 0:
                return False
            for action_dir in cels_dir.iterdir():
                if not action_dir.is_dir():
                    continue
                zp = action_dir / f"{key}.zip"
                if zp.is_file() and zp.stat().st_size > 0 and is_zipfile(zp):
                    return True
        except OSError:
            return False
        return False

    if festival_key is not None:
        return festival_key in _COSTUMES and _has_key(festival_key)
    return any(_has_key(k) for k in _COSTUMES)


def _book(directory, action, key):
    directory = Path(directory)
    cache_key = (directory.resolve(), action, key)
    bank = _BOOKS.get(cache_key)
    if bank is not None:
        _BOOKS.move_to_end(cache_key)
        return bank
    zip_path = directory / "cels" / action / (key + ".zip")
    try:
        if not zip_path.is_file() or zip_path.stat().st_size <= 0:
            _log_missing_once(f"book:{zip_path}", "节日手绘小动作差分包缺失或为空: %s", zip_path)
            return None
        bank = ZipFile(zip_path)
    except (OSError, BadZipFile, ValueError):
        _log_missing_once(f"book-bad:{zip_path}", "节日手绘小动作差分包无法读取: %s", zip_path)
        return None
    _BOOKS[cache_key] = bank
    while len(_BOOKS) > 4:
        _, evicted = _BOOKS.popitem(last=False)
        try:
            evicted.close()
        except OSError:
            pass
    return bank


def close_archives():
    """显式关闭缓存的节日差分服装 ZipFile 句柄并彻底释放帧、补丁与预读缓存。"""
    global _GENERATION
    with _LOCK:
        _GENERATION += 1
        while _BOOKS:
            _, bank = _BOOKS.popitem(last=False)
            try:
                bank.close()
            except OSError:
                pass
        _PATCH_CACHE.clear()
        _LAST_FRAME.clear()
        _PENDING_PREFETCH.clear()
    _dressed.cache_clear()
    _rest.cache_clear()


clear_cache = close_archives


def _decode_mask(raw: bytes) -> QImage:
    """解码擦除蒙版：无缝兼容原 PNG 与无损 WebP (RIFF....WEBP / VP8L) 两种格式。"""
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        erase = QImage.fromData(raw, "WEBP")
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        erase = QImage.fromData(raw, "PNG")
    else:
        erase = QImage.fromData(raw)
    if erase.isNull():
        return QImage()
    return erase.convertToFormat(QImage.Format_Grayscale8)


def _decode_patch_bytes(data: bytes, label: str):
    """解析 8 字节头 (<HHI) + 有损 WebP 色块 + 可选 PNG/无损 WebP 擦除蒙版。"""
    if len(data) < _HEADER.size:
        raise ValueError(f"Truncated wardrobe patch header in {label}")
    x, y, length = _HEADER.unpack_from(data)
    if not length:
        return None
    end = _HEADER.size + length
    if len(data) < end:
        raise ValueError(f"Truncated wardrobe patch body in {label}")
    color = QImage.fromData(data[_HEADER.size:end], "WEBP").convertToFormat(_FORMAT)
    if color.isNull():
        raise ValueError(f"Invalid wardrobe patch in {label}")
    erase = None
    if len(data) > end:
        erase = _decode_mask(data[end:])
        if erase.isNull() or erase.size() != color.size():
            raise ValueError(f"Invalid wardrobe cutout in {label}")
        erase.reinterpretAsFormat(QImage.Format_Alpha8)
    return (x, y, color, erase)


def _load_patch_checked(path, a, b, i, key, *, expected_gen=None):
    """加载并解码差分补丁，返回 (ok, patch)；缺失或损坏扩展包时安全返回 (False, None)。"""
    path = Path(path)
    resolved = path.resolve()
    patch_key = (resolved, a, b, i, key)
    with _LOCK:
        if expected_gen is not None and expected_gen != _GENERATION:
            return False, None
        cached = _PATCH_CACHE.get(patch_key, _MISSING)
        if cached is not _MISSING:
            _PATCH_CACHE.move_to_end(patch_key)
            return True, cached
        name = f"key-{a}.webp" if a == b else f"{a}-{b}/{i:02}.webp"
        directory = path.parent.parent / "festival-costumes" / "painted-idle"
        bank = _book(directory, path.name, key)
        if bank is None:
            return False, None
        try:
            data = bank.read(name)
        except (KeyError, OSError, BadZipFile, ValueError):
            _log_missing_once(f"patch-read:{path.name}/{key}/{name}", "节日差分帧读取失败: %s/%s/%s", path.name, key, name)
            return False, None
        gen = _GENERATION
    try:
        patch = _decode_patch_bytes(data, f"{path.name}/{key}/{name}")
    except (ValueError, struct.error):
        _log_missing_once(f"patch-decode:{path.name}/{key}/{name}", "节日差分帧解码损坏: %s/%s/%s", path.name, key, name)
        return False, None
    with _LOCK:
        if gen != _GENERATION:
            return True, patch
        _PATCH_CACHE[patch_key] = patch
        _PATCH_CACHE.move_to_end(patch_key)
        while len(_PATCH_CACHE) > _PATCH_CACHE_MAX:
            _PATCH_CACHE.popitem(last=False)
    return True, patch


def _load_patch(path, a, b, i, key, *, expected_gen=None):
    _, patch = _load_patch_checked(path, a, b, i, key, expected_gen=expected_gen)
    return patch


def _prefetch_neighbor(path, a, b, i, key):
    """按当前播放方向在后台预解码下一帧补丁，平滑冷帧 15ms 抖动且零竞态。"""
    resolved = path.resolve()
    track_key = (resolved, key, a, b)
    with _LOCK:
        prev_i = _LAST_FRAME.get(track_key)
        _LAST_FRAME[track_key] = i
        if len(_LAST_FRAME) > 16:
            _LAST_FRAME.pop(next(iter(_LAST_FRAME)))
        if a == b:
            return
        step = -1 if prev_i is not None and i < prev_i else 1
        ni = i + step
        if 1 <= ni < STEPS:
            na, nb, target_i = a, b, ni
        elif ni == 0 and a != 0:
            na, nb, target_i = a, a, 0
        elif ni == STEPS and b != 0:
            na, nb, target_i = b, b, 0
        else:
            return
        patch_key = (resolved, na, nb, target_i, key)
        if patch_key in _PATCH_CACHE or patch_key in _PENDING_PREFETCH:
            return
        gen = _GENERATION
        _PENDING_PREFETCH.add(patch_key)

    def job():
        try:
            _load_patch(path, na, nb, target_i, key, expected_gen=gen)
        except Exception as exc:
            log_exception_throttled("painted_idle_festival", "load_patch", exc, context="后台加载节日手绘补丁失败")
        finally:
            with _LOCK:
                _PENDING_PREFETCH.discard(patch_key)

    try:
        _PREFETCH_EXECUTOR.submit(job)
    except RuntimeError:
        with _LOCK:
            _PENDING_PREFETCH.discard(patch_key)


@lru_cache(maxsize=2)
def _rest(directory, key):
    rest_path = Path(directory) / (key + "-rest.webp")
    try:
        if not rest_path.is_file() or rest_path.stat().st_size <= 0:
            _log_missing_once(f"rest:{rest_path}", "节日待机立绘缺失或为空: %s", rest_path)
            return None
        image = QImage(str(rest_path))
    except OSError:
        _log_missing_once(f"rest:{rest_path}", "节日待机立绘读取失败: %s", rest_path)
        return None
    if image.isNull() or image.size().toTuple() != (512, 512):
        _log_missing_once(f"rest-bad:{rest_path}", "节日待机立绘损坏或尺寸异常: %s", rest_path)
        return None
    return image.convertToFormat(_FORMAT)


@lru_cache(maxsize=4)
def _dressed(path, a, b, i, key, art_id):
    from painted_idle import _cel
    ok, patch = _load_patch_checked(path, a, b, i, key)
    if not ok:
        return None
    base = _cel(path, a, b, i)
    if patch is None:
        return base
    x, y, color, erase = patch
    if x + color.width() > base.width() or y + color.height() > base.height():
        _log_missing_once(f"patch-bounds:{path.name}/{key}", "节日差分补丁越界: %s/%s", path.name, key)
        return None
    result = base.copy()
    with QPainter(result) as p:
        if erase is not None:
            p.setCompositionMode(QPainter.CompositionMode_DestinationOut)
            p.drawImage(x, y, erase)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.drawImage(x, y, color)
    return result


def dress_cel(path, a, b, i, art, festival_key):
    if festival_key not in _COSTUMES:
        return art
    path = Path(path)
    idle_dir = path.parent.parent / "festival-costumes" / "painted-idle"
    if a == b == 0:
        rest_path = idle_dir / (festival_key + "-rest.webp")
        try:
            if not rest_path.is_file() or rest_path.stat().st_size <= 0:
                return art
        except OSError:
            return art
        rest_img = _rest(idle_dir, festival_key)
        return art if rest_img is None else rest_img
    zip_path = idle_dir / "cels" / path.name / (festival_key + ".zip")
    try:
        if not zip_path.is_file() or zip_path.stat().st_size <= 0:
            return art
    except OSError:
        return art
    image = _dressed(path, a, b, i, festival_key, art.cacheKey())
    if image is None:
        return art
    _prefetch_neighbor(path, a, b, i, festival_key)
    return image

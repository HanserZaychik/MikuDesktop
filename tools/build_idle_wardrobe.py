"""Bake the six actual garments against each registered idle drawing.

Authoring only: run with PySide6, Pillow and NumPy. Each ZIP member contains
<x, y, WebP length> (little-endian HH I), a transparent replacement tile, and
optionally a grayscale PNG with white pixels to erase before applying the tile.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import partial
from hashlib import file_digest
from io import BytesIO
import os
from pathlib import Path
import struct
import sys
from zipfile import ZIP_STORED, ZipFile

import numpy as np
from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, QThreadPool
from PySide6.QtGui import QGuiApplication, QImage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from festival_costume import costume_rig
from idle_choreography import SCENES
from idle_exposures import STEPS
from rig import PuppetRenderer

ASSETS = ROOT / "assets"
FESTIVALS = ("new_year", "lantern_festival", "dragon_boat", "mid_autumn", "halloween", "christmas")
OUTPUT = ASSETS / "festival-costumes/painted-idle/cels"
HEADER = struct.Struct("<HHI")
_app = None


def init_worker():
    global _app
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QGuiApplication.instance() or QGuiApplication([])
    QThreadPool.globalInstance().setMaxThreadCount(1)


def artist(action, festival=None):
    if action == "catch_petal":
        from tools.build_petal_catch import Artist, KEYS, mix
        pen = Artist(festival)
        return lambda a,b,t: pen.render(KEYS[a] if a == b else mix(a,b,t))
    rig = costume_rig(PuppetRenderer(ASSETS), festival)
    if action == "skirt_turn":
        from skirt_turn_art import render_cel
        return partial(render_cel, rig)
    if action == "blow_pinwheel":
        from tools.build_pinwheel_cels import PinwheelDrawings
        return PinwheelDrawings(rig).render_pair
    if action == "tap_rhythm":
        from tools.build_rhythm_cels import RhythmDrawings
        return RhythmDrawings(rig).render_pair
    raise ValueError(action)


def arguments(member):
    name = member.removesuffix(".webp")
    if name.startswith("key-"):
        key = int(name[4:])
        return key, key, 0.
    pair, step = name.split("/")
    a,b = map(int, pair.split("-"))
    return a,b,int(step)/STEPS


def rgba(image, fmt):
    data = image.convertToFormat(fmt)
    return np.frombuffer(bytes(data.constBits()), dtype=np.uint8).reshape(data.height(),data.width(),4)


def encode(image, fmt, **opts):
    out = BytesIO()
    image.save(out, fmt, **opts)
    return out.getvalue()


def difference(plain, dressed):
    # Compare premultiplied channels. A zero-alpha pixel has no visible color,
    # even when the two source PNGs retain different RGB under that pixel.
    first = rgba(plain, QImage.Format_RGBA8888_Premultiplied)
    last = rgba(dressed, QImage.Format_RGBA8888_Premultiplied)
    changed = np.any(np.abs(np.subtract(first,last,dtype=np.int16)) > 2, axis=2)
    ys = np.flatnonzero(changed.any(axis=1))
    xs = np.flatnonzero(changed.any(axis=0))
    if not len(xs):
        tile = Image.new("RGBA",(1,1))
        data = encode(tile,"WEBP",lossless=True)
        return HEADER.pack(0,0,len(data)) + data
    x,y = int(xs[0]),int(ys[0])
    width, height = int(xs[-1])-x+1, int(ys[-1])-y+1
    region = np.s_[y:y+height, x:x+width]
    selection = changed[region]
    color = rgba(dressed.copy(x, y, width, height), QImage.Format_RGBA8888).copy()
    color[~selection] = 0
    data = encode(Image.fromarray(color), "WEBP", quality=92, method=2)
    # SourceOver alone would double-paint an antialiased edge or leave the
    # previous cuff visible through a transparent part of the new sleeve.
    erase = selection & (first[region][:,:,3] > 0) & (last[region][:,:,3] < 255)
    mask = encode(Image.fromarray(erase.astype(np.uint8)*255), "PNG", compress_level=2) if erase.any() else b""
    return HEADER.pack(x,y,len(data)) + data + mask


def validate_source(action, book, draw):
    # Compare the same Qt encoder output, including an in-between: a pack
    # cannot quietly inherit landmarks from an older pose or a stale book.
    quality = 94 if action in ("skirt_turn", "blow_pinwheel") else 93
    names = book.namelist()
    for member in ("key-2.webp", next(n for n in names if n.endswith("/12.webp"))):
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not draw(*arguments(member)).save(buffer, "WEBP", quality) or bytes(buffer.data()) != book.read(member):
            raise ValueError(f"{action}/{member}: ordinary book differs from current artist; rebuild the ordinary action first")


def check_member(payload):
    x,y,n = HEADER.unpack_from(payload)
    webp = payload[HEADER.size:HEADER.size+n]
    if not n or len(webp) != n:
        raise ValueError("Missing wardrobe WebP tile")
    with Image.open(BytesIO(webp)) as image:
        image.load()
        w,h = image.size
        if image.format != "WEBP" or w < 1 or h < 1 or x+w > 512 or y+h > 512:
            raise ValueError(f"Invalid wardrobe bounds {(x,y,w,h)}")
    erase = payload[HEADER.size+n:]
    if erase:
        with Image.open(BytesIO(erase)) as mask:
            mask.load()
            if mask.format != "PNG" or mask.mode != "L" or mask.size != (w,h):
                raise ValueError("Erase mask has the wrong size or color model")


def compare_composite(base, dressed, payload):
    # Exercise the player's DestinationOut + SourceOver contract on the
    # shipped (already WebP-encoded) normal cel, including partial alpha.
    x,y,n = HEADER.unpack_from(payload)
    tile = Image.open(BytesIO(payload[HEADER.size:HEADER.size+n])).convert("RGBA")
    canvas = Image.open(BytesIO(base)).convert("RGBA")
    erase = payload[HEADER.size+n:]
    if erase:
        canvas.paste((0,0,0,0), (x,y,x+tile.width,y+tile.height), Image.open(BytesIO(erase)))
    canvas.alpha_composite(tile,(x,y))
    target = rgba(dressed,QImage.Format_RGBA8888_Premultiplied).astype(np.int16)
    pix = np.asarray(canvas).astype(np.int32)
    pix[:,:,:3] = (pix[:,:,:3]*pix[:,:,3:]+127)//255
    error = np.abs(pix-target)
    if error[:,:,:3].mean() > 2.3 or error[:,:,3].max() > 4:
        raise ValueError(f"Costume reconstruction mean RGB error {error[:,:,:3].mean():.2f}, max alpha error {error[:,:,3].max()}")


def digest(path):
    with path.open("rb") as reader:
        return file_digest(reader, "sha256").hexdigest()


def build(action, festival, fingerprint):
    plain = artist(action)
    dressed = artist(action, festival)
    target = OUTPUT / action / (festival+".zip")
    target.parent.mkdir(parents=True,exist_ok=True)
    stage = target.with_suffix(".building")
    source = ASSETS / "idle-painted" / action / "drawings.zip"
    try:
        with ZipFile(source) as normal, ZipFile(stage, "w", ZIP_STORED) as out:
            validate_source(action, normal, plain)
            out.comment = fingerprint.encode("ascii")
            names = normal.namelist()
            samples = {1, len(names)//3, 2*len(names)//3, len(names)-1}
            for idx, name in enumerate(names):
                args = arguments(name)
                base, garment = plain(*args), dressed(*args)
                data = difference(base, garment)
                out.writestr(name,data)
                if idx in samples:
                    compare_composite(normal.read(name), garment, data)
        # Decode every stored WebP and optional PNG, validating CRCs, bounds,
        # coordinates and complete coverage before replacing the active pack.
        with ZipFile(stage) as check:
            if check.namelist() != names or check.comment.decode() != fingerprint:
                raise ValueError(f"Incomplete wardrobe archive {stage}")
            for name in names:
                check_member(check.read(name))
        if digest(source) != fingerprint:
            raise RuntimeError(f"{source} changed during dress rendering")
        stage.replace(target)
    except BaseException:
        stage.unlink(missing_ok=True)
        raise
    return f"{action}/{festival}: {len(names)} cels, {target.stat().st_size/1048576:.1f} MiB"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actions", nargs="+", choices=tuple(SCENES), default=tuple(SCENES))
    parser.add_argument("--festivals", nargs="+", choices=FESTIVALS, default=FESTIVALS)
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    args = parser.parse_args()
    stamps = {a:digest(ASSETS/"idle-painted"/a/"drawings.zip") for a in args.actions}
    with ProcessPoolExecutor(max_workers=max(1,args.jobs), initializer=init_worker) as pool:
        tasks = {pool.submit(build,a,f,stamps[a]):(a,f) for f in args.festivals for a in args.actions}
        for finished in as_completed(tasks):
            print(finished.result(),flush=True)

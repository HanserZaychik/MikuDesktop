"""Bake the sleeve selections shared by all five wardrobes. Developer-only dependencies
are Pillow, NumPy and OpenCV. Re-run when changing the hug, umbrella or fan paintings.
"""
import json
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image, ImageDraw


ASSETS = Path(__file__).resolve().parents[1] / "assets"
OUT = ASSETS / "festival-costumes" / "masks"


def skin_and_silk(image, x, y, palms):
    rgb = image[..., :3].astype(np.float32)
    r, g, b = rgb.transpose(2, 0, 1)
    warm = np.clip((r - g - .72 * (g - b) - 2) / 5, 0, 1)
    near = np.zeros_like(r)
    for px, py in palms:
        distance = ((x - px) / 16.) ** 2 + ((y - py) / 19.) ** 2
        near = np.maximum(near, np.clip(4. - 3. * distance, 0, 1))
    # Keep the golden stitch highlights as well as the skin in the cuff.
    gold = np.clip((r - b - 31) / 24., 0, 1) * np.clip((r - g - 4) / 14., 0, 1)
    # Neutral rose-grey folds belong to the inner lining. The outer silk and
    # its celadon borders are yellower; retain this textile separation under
    # a red, purple or fir-green dye. Fine gold stitches stay illuminated.
    warmth = (g - b) - .70 * (r - g)
    outer = np.clip((warmth - .2) / 6.8, 0, 1)
    outer = outer * outer * (3. - 2. * outer)
    return (.19 + .81 * outer) * (1 - np.maximum(near * warm, .82 * gold))


def png_bytes(pixels):
    stream = BytesIO()
    Image.fromarray(np.uint8(np.clip(pixels * 255., 0, 255) + .5)).save(stream, "PNG")
    return stream.getvalue()


def weather_masks(name):
    folder = ASSETS / name
    sheet = json.loads((folder / "rig.json").read_text("utf-8-sig"))
    tiles = defaultdict(list)
    for seq in ("frames", "raise", "stroke", "return"):
        for row in sheet.get(seq, []):
            tiles[row["file"]].append(row)
    dest = OUT / name
    dest.mkdir(parents=True, exist_ok=True)
    for file, rows in tiles.items():
        src = Image.open(folder / file).convert("RGBA")
        # Atlas gutters and individual frame coordinates stay aligned at quarter size.
        size = tuple(max(1, round(v / 4)) for v in src.size)
        result = Image.new("L", size)
        for row in rows:
            ax, ay, w, h = row.get("source", (0, 0, *src.size))
            box = tuple(round(a / 4) for a in (ax, ay, ax + w, ay + h))
            small = src.crop((ax, ay, ax + w, ay + h)).resize(
                (box[2] - box[0], box[3] - box[1]), Image.Resampling.LANCZOS)
            art = np.array(small)
            rx, ry, rw, rh = row["rect"]
            y, x = np.indices(art.shape[:2])
            xx, yy = rx + x * rw / small.width, ry + y * rh / small.height
            silk = skin_and_silk(art, xx, yy, [row["palm"]])
            prop = Image.new("L", small.size)
            pen = ImageDraw.Draw(prop)
            def point(xy):
                return (xy[0] - rx) * small.width / rw, (xy[1] - ry) * small.height / rh
            if row.get("front_polygon"):
                pen.polygon([point(xy) for xy in row["front_polygon"]], fill=255)
            elif row.get("fan_center"):
                cx, cy = point(row["fan_center"])
                px, py = point(row["palm"])
                rad = min(29 * small.width / rw, max(4, ((cx-px)**2 + (cy-py)**2)**.5 * .66))
                pen.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=255)
            if row.get("shaft_top") and row.get("shaft_bottom"):
                pen.line([point(row["shaft_top"]), point(row["shaft_bottom"])], fill=255,
                         width=max(1, round(3.5 * small.width / rw)))
            matte = silk * (1 - np.array(prop) / 255.) * np.clip(art[..., 3] / 100, 0, 1)
            result.paste(Image.fromarray((255 * matte).astype(np.uint8)), box[:2])
        result.save(dest / file, "PNG")


def hugging_masks():
    folder = ASSETS / "day-hug"
    sheet = json.loads((folder / "exposures.json").read_text("utf-8-sig"))
    rows = json.loads((folder / "registration.json").read_text("utf-8-sig"))["frames"]
    x0, y0, width, height = sheet["rect"]
    y, x = np.indices((height, width), dtype=np.float32)
    grid = np.dstack((x, y))
    artist_masks = {}
    palms = {}
    for row in rows:
        xx, yy, w, h = row["rect"]
        mask = Image.new("L", (width, height))
        tile = Image.open(folder / row["toy_mask"]).convert("L").resize(
            (round(w), round(h)), Image.Resampling.LANCZOS)
        mask.paste(tile, (round(xx - x0), round(yy - y0)))
        artist_masks[row["name"]] = np.asarray(mask, dtype=np.float32) / 255.
        palms[row["name"]] = np.array([row["anchors"]["palm_l"], row["anchors"]["palm_r"]])
    artist_masks["idle"] = np.zeros((height, width), np.float32)
    palms["idle"] = np.array([[143., 286.], [369., 286.]])
    dest = OUT / "day-hug"
    dest.mkdir(parents=True, exist_ok=True)
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    cv2.setNumThreads(1)
    for first, last in zip(sheet["sequence"], sheet["sequence"][1:]):
        pair = first + "-" + last
        with ZipFile(folder / (pair + ".zip")) as source:
            frames = [np.array(Image.open(BytesIO(source.read(name))).convert("RGBA").resize(
                (width, height), Image.Resampling.LANCZOS)) for name in sorted(source.namelist())]
        gray = [cv2.cvtColor(im[..., :3], cv2.COLOR_RGB2GRAY) for im in frames]
        def track(indices, start):
            masks = [start]
            for old, new in zip(indices, indices[1:]):
                uv = grid + flow.calc(gray[new], gray[old], None)
                masks.append(cv2.remap(masks[-1], uv, None, cv2.INTER_LINEAR))
            return masks
        count = len(frames)
        forward = track(list(range(count)), artist_masks[first])
        backward = track(list(reversed(range(count))), artist_masks[last])[::-1]
        with ZipFile(dest / (pair + ".zip"), "w") as output:
            for i, image in enumerate(frames):
                t = i / (count - 1)
                # Bi-directional registration pins the semantic matte to each
                # real key drawing, including changes in the hand/ear overlap.
                plush = np.clip(((1-t)*forward[i] + t*backward[i] - .1)/.8, 0, 1)
                hands = (1-t)*palms[first] + t*palms[last]
                silk = skin_and_silk(image, x+x0, y+y0, hands)
                alpha = np.clip(image[..., 3].astype(float) / 120., 0, 1)
                output.writestr(f"{i:02d}.png", png_bytes(silk * (1-plush) * alpha))


if __name__ == "__main__":
    weather_masks("umbrella-cels")
    weather_masks("fan-cels")
    hugging_masks()

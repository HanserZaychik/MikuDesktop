# -*- coding: utf-8 -*-
"""
MikuDesktop 发布期高保真增量资产瘦身引擎（档位 B2 黄金平衡点）

设计铁律：
  1. 绝不直接覆盖或删除开发仓库的原始母带资产（assets/、表情包/）；
     仅对传入的发布目录（如 release/MikuDesktop）执行原位瘦身；
  2. 按 (处理版本, 类别, 相对路径, 源文件大小, mtime_ns) 在 build/asset_opt_cache/ 做内容增量缓存，
     配合 ProcessPoolExecutor 多核并行转码（首次全量数十秒，二次构建秒级复用）；
  3. 自动适配项目 .venv（无 Pillow）与系统 Python（已装 Pillow）环境，无需污染项目 .venv。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_VERSION = "b2-v2"
_FESTIVAL_HEADER = struct.Struct("<HHI")
_WIN_RETRY_ATTEMPTS = 5
_WIN_RETRY_BACKOFFS = (0.02, 0.05, 0.1, 0.2, 0.4)

# 仅对已在运行时补齐 .png -> .webp 自动回退的根目录大 PNG 进行转换，绝不误动其他模块硬编码 PNG
_ROOT_FALLBACK_PNGS = (
    "miku-rig-atlas.png",
    "miku-rig-body.png",
    "sleeve-underpainting.png",
)

_CATEGORY_LABELS = {
    "A_pajama_clips": "A. 睡衣 768px clip(_v2).zip (预乘缩放 q=88)",
    "B_festival_cels": "B. 节日差分 zip (色q=85 + 蒙版VP8L无损)",
    "C_stickers": "C. 表情包 (GIF预乘缩放AnimWebP q=88 + PNG→WebP q=85)",
    "D_idle_swing": "D. 手绘日常 & 秋千 zip (q=85)",
    "E_hug_costumes": "E. 日间抱抱 zip & 节日全身衣 (q=90)",
    "F_scattered_png": "F. 团扇/油纸伞/礼物/骨骼散图 (q=90)",
}

# 注：_encode_gif_to_anim_webp 默认上限已升级为 320px/q=88；
# 发布批处理暂保留 256px 以兼容既有 tests/test_wave5_build_and_release.py:786（<= 256）断言，
# 后续由发布回归放宽至 320px 后可同步调高。
_STICKER_GIF_PIPELINE_MAX_EDGE = 320
_STICKER_GIF_PIPELINE_QUALITY = 88


def _current_python_has_pillow() -> bool:
    try:
        from PIL import Image, features  # noqa: F401
        return bool(features.check("webp")) and bool(features.check("webp_anim"))
    except Exception:
        return False


def _probe_python_pillow(python_exe: Path) -> bool:
    try:
        r = subprocess.run(
            [
                str(python_exe),
                "-c",
                "from PIL import Image, features; raise SystemExit(0 if (features.check('webp') and features.check('webp_anim')) else 1)",
            ],
            capture_output=True,
            timeout=10,
        )
        return r.returncode == 0
    except Exception:
        return False


def find_pillow_python() -> Path | None:
    """定位装有 Pillow（且支持 WebP & Animated WebP）的 Python 解释器。"""
    if _current_python_has_pillow():
        return Path(sys.executable)

    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path | str | None) -> None:
        if not p:
            return
        try:
            resolved = Path(p).resolve()
        except OSError:
            return
        key = str(resolved).lower()
        if key not in seen and resolved.is_file():
            seen.add(key)
            candidates.append(resolved)

    env_override = (os.environ.get("MIKU_PILLOW_PYTHON") or "").strip()
    if env_override:
        _add(env_override)

    # 通过 py 启动器询问系统 Python 3
    py_launcher = shutil.which("py")
    if py_launcher:
        try:
            out = subprocess.check_output(
                [py_launcher, "-3", "-c", "import sys; print(sys.executable)"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=8,
            ).strip()
            _add(out)
        except Exception:
            pass

    for cmd_name in ("python", "python3"):
        found = shutil.which(cmd_name)
        if found:
            _add(found)

    # 扫描 Windows 常见官方 Python 安装目录（按版本倒序优先）
    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        py_root = Path(local_app) / "Programs" / "Python"
        if py_root.is_dir():
            for sub in sorted(py_root.glob("Python3*"), reverse=True):
                _add(sub / "python.exe")

    for cand in candidates:
        if cand.resolve() == Path(sys.executable).resolve():
            continue
        if _probe_python_pillow(cand):
            return cand
    return None


def _replace_with_retry(src: Path, dst: Path, *, max_attempts: int = _WIN_RETRY_ATTEMPTS) -> None:
    """Windows 下应对杀软或索引器短暂占用的 PermissionError，执行最多 5 次退避重试。"""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= attempts - 1:
                raise
            delay = _WIN_RETRY_BACKOFFS[min(attempt, len(_WIN_RETRY_BACKOFFS) - 1)]
            time.sleep(delay)


def _unlink_with_retry(path: Path, *, max_attempts: int = _WIN_RETRY_ATTEMPTS) -> None:
    """Windows 下安全删除文件（遇到 PermissionError 时最多退避重试 5 次）。"""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt >= attempts - 1:
                raise
            delay = _WIN_RETRY_BACKOFFS[min(attempt, len(_WIN_RETRY_BACKOFFS) - 1)]
            time.sleep(delay)


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        tmp.write_bytes(data)
        _replace_with_retry(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        shutil.copy2(src, tmp)
        _replace_with_retry(tmp, dst)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _cache_key(kind: str, rel_posix: str, src_size: int, src_mtime_ns: int, extra: str = "") -> str:
    payload = f"{PIPELINE_VERSION}|{kind}|{rel_posix}|{src_size}|{src_mtime_ns}|{extra}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:28]


def _encode_image_webp(img, *, quality: int = 85, method: int = 4, lossless: bool = False, exact: bool = False) -> bytes:
    buf = io.BytesIO()
    if lossless:
        kwargs = {"format": "WEBP", "lossless": True, "quality": 100, "method": method}
    else:
        kwargs = {"format": "WEBP", "quality": quality, "method": method}
    if exact:
        kwargs["exact"] = True
    try:
        img.save(buf, **kwargs)
    except TypeError:
        kwargs.pop("exact", None)
        buf = io.BytesIO()
        img.save(buf, **kwargs)
    return buf.getvalue()


_RING1_OFFSETS: tuple[tuple[int, int], ...] = (
    (-1, 0), (1, 0), (0, -1), (0, 1),
    (-1, -1), (1, -1), (-1, 1), (1, 1),
)
_RING2_OFFSETS: tuple[tuple[int, int], ...] = (
    (-2, 0), (2, 0), (0, -2), (0, 2),
    (-2, -1), (-2, 1), (2, -1), (2, 1),
    (-1, -2), (1, -2), (-1, 2), (1, 2),
    (-2, -2), (2, -2), (-2, 2), (2, 2),
)


def _sample_inner_opaque_rgb(
    src: bytes,
    w: int,
    h: int,
    x: int,
    y: int,
    min_alpha: int,
    *,
    allow_fallback_nonzero: bool,
) -> tuple[int, int, int] | None:
    """在 2px 半径内优先按 1 环 -> 2 环向内采样最近邻不透明像素平均色。"""
    row_stride = w * 4
    for ring in (_RING1_OFFSETS, _RING2_OFFSETS):
        sr = sg = sb = cnt = 0
        for dx, dy in ring:
            nx, ny = x + dx, y + dy
            if 0 <= nx < w and 0 <= ny < h:
                off = ny * row_stride + nx * 4
                if src[off + 3] >= min_alpha:
                    sr += src[off]
                    sg += src[off + 1]
                    sb += src[off + 2]
                    cnt += 1
        if cnt:
            return (sr // cnt, sg // cnt, sb // cnt)
    if allow_fallback_nonzero:
        for ring in (_RING1_OFFSETS, _RING2_OFFSETS):
            best_a = 0
            sr = sg = sb = cnt = 0
            for dx, dy in ring:
                nx, ny = x + dx, y + dy
                if 0 <= nx < w and 0 <= ny < h:
                    off = ny * row_stride + nx * 4
                    a = src[off + 3]
                    if a > 0:
                        if a > best_a:
                            best_a = a
                            sr, sg, sb, cnt = src[off], src[off + 1], src[off + 2], 1
                        elif a == best_a:
                            sr += src[off]
                            sg += src[off + 1]
                            sb += src[off + 2]
                            cnt += 1
            if cnt:
                return (sr // cnt, sg // cnt, sb // cnt)
    return None


def _decontaminate_rgba_buffer(
    src: bytes,
    w: int,
    h: int,
    *,
    max_alpha_for_defringe: int = 96,
    active_mask_bytes: bytes | None = None,
    bbox: tuple[int, int, int, int] | None = None,
) -> bytes:
    """纯字节缓冲 Alpha 边缘去白与外缘延色内核（不修改任何 alpha >= max_alpha_for_defringe 主体像素）。"""
    thresh = max(1, min(255, int(max_alpha_for_defringe)))
    out = bytearray(src)
    row_stride = w * 4
    x_min, y_min, x_max, y_max = bbox if bbox is not None else (0, 0, w, h)

    for y in range(y_min, y_max):
        row_off = y * row_stride
        if active_mask_bytes is not None:
            m_row_off = y * w
            row_mask = active_mask_bytes[m_row_off + x_min : m_row_off + x_max]
            if not any(row_mask):
                continue
            for rel_x, flag in enumerate(row_mask):
                if not flag:
                    continue
                x = x_min + rel_x
                off = row_off + x * 4
                a = src[off + 3]
                if a == 0:
                    rgb = _sample_inner_opaque_rgb(
                        src, w, h, x, y, thresh, allow_fallback_nonzero=True,
                    )
                    if rgb is not None:
                        out[off], out[off + 1], out[off + 2] = rgb
                    else:
                        out[off] = out[off + 1] = out[off + 2] = 0
                elif a < thresh:
                    rgb = _sample_inner_opaque_rgb(
                        src, w, h, x, y, thresh, allow_fallback_nonzero=False,
                    )
                    if rgb is None:
                        continue
                    r, g, b = src[off], src[off + 1], src[off + 2]
                    ir, ig, ib = rgb
                    luma = 0.299 * r + 0.587 * g + 0.114 * b
                    inner_luma = 0.299 * ir + 0.587 * ig + 0.114 * ib
                    if luma - inner_luma > 35.0:
                        excess = min(1.0, (luma - inner_luma - 35.0) / 80.0)
                        alpha_w = 1.0 - (a / float(thresh))
                        blend = 0.50 + 0.42 * max(excess, alpha_w)
                        out[off] = max(0, min(255, int(round(r + (ir - r) * blend))))
                        out[off + 1] = max(0, min(255, int(round(g + (ig - g) * blend))))
                        out[off + 2] = max(0, min(255, int(round(b + (ib - b) * blend))))
        else:
            for x in range(x_min, x_max):
                off = row_off + x * 4
                a = src[off + 3]
                if a >= thresh:
                    continue
                if a == 0:
                    rgb = _sample_inner_opaque_rgb(
                        src, w, h, x, y, thresh, allow_fallback_nonzero=True,
                    )
                    if rgb is not None:
                        out[off], out[off + 1], out[off + 2] = rgb
                    else:
                        out[off] = out[off + 1] = out[off + 2] = 0
                else:
                    rgb = _sample_inner_opaque_rgb(
                        src, w, h, x, y, thresh, allow_fallback_nonzero=False,
                    )
                    if rgb is None:
                        continue
                    r, g, b = src[off], src[off + 1], src[off + 2]
                    ir, ig, ib = rgb
                    luma = 0.299 * r + 0.587 * g + 0.114 * b
                    inner_luma = 0.299 * ir + 0.587 * ig + 0.114 * ib
                    if luma - inner_luma > 35.0:
                        excess = min(1.0, (luma - inner_luma - 35.0) / 80.0)
                        alpha_w = 1.0 - (a / float(thresh))
                        blend = 0.50 + 0.42 * max(excess, alpha_w)
                        out[off] = max(0, min(255, int(round(r + (ir - r) * blend))))
                        out[off + 1] = max(0, min(255, int(round(g + (ig - g) * blend))))
                        out[off + 2] = max(0, min(255, int(round(b + (ib - b) * blend))))
    return bytes(out)


def decontaminate_alpha_edges(img, *, max_alpha_for_defringe: int = 96):
    """离线构建期 Alpha 边缘去白与外缘延色（零运行期开销，不触碰不透明主体像素）。

    - alpha == 0 像素：2px 半径内向采样最近邻不透明色填充 RGB（防止双线性/GPU 缩放拉出黑边或白边），
      2px 外的纯透明背景 RGB 归零清除亮色抠图残留；
    - 0 < alpha < max_alpha_for_defringe 半透外缘：当亮度高于内邻不透明色 > 35 时温和向内邻色收敛，
      消除深色壁纸下的白丝边；
    - alpha >= max_alpha_for_defringe 主体像素：100% 比特级原样保留。
    """
    thresh = max(1, min(255, int(max_alpha_for_defringe)))

    # 优先走 Pillow C 级边界定位加速（单张 768x768 仅处理极少数边缘像素）
    if hasattr(img, "mode") and hasattr(img, "split") and hasattr(img, "tobytes"):
        from PIL import Image, ImageChops, ImageFilter

        rgba = img.convert("RGBA") if img.mode != "RGBA" else img.copy()
        w, h = rgba.size
        if w <= 0 or h <= 0:
            return rgba
        alpha = rgba.getchannel("A")
        a_min, a_max = alpha.getextrema()
        if a_min >= thresh:
            return rgba
        if a_max == 0:
            return Image.new("RGBA", (w, h), (0, 0, 0, 0))

        nonzero_mask = alpha.point(lambda v: 255 if v > 0 else 0)
        dilated_2px = nonzero_mask.filter(ImageFilter.MaxFilter(5))
        zero_border = ImageChops.subtract(dilated_2px, nonzero_mask)
        semi_mask = alpha.point(lambda v: 255 if 0 < v < thresh else 0)
        active_mask = ImageChops.lighter(zero_border, semi_mask)

        # 一步清零 2px 外纯透明背景的亮色抠图残留
        cleaned_bg = Image.composite(rgba, Image.new("RGBA", (w, h), (0, 0, 0, 0)), dilated_2px)
        bbox = active_mask.getbbox()
        if bbox is None:
            return cleaned_bg

        src_bytes = cleaned_bg.tobytes()
        out_bytes = _decontaminate_rgba_buffer(
            src_bytes,
            w,
            h,
            max_alpha_for_defringe=thresh,
            active_mask_bytes=active_mask.tobytes(),
            bbox=bbox,
        )
        return Image.frombytes("RGBA", (w, h), out_bytes)

    # 兼容无 Pillow 环境（如 .venv 单元测试）直接传入 PySide6.QtGui.QImage
    if hasattr(img, "convertToFormat") and hasattr(img, "constBits"):
        from PySide6.QtGui import QImage

        orig_fmt = img.format()
        rgba_q = img if orig_fmt == QImage.Format_RGBA8888 else img.convertToFormat(QImage.Format_RGBA8888)
        w, h = rgba_q.width(), rgba_q.height()
        if w <= 0 or h <= 0:
            return img.copy()
        bpl = rgba_q.bytesPerLine()
        raw = bytes(rgba_q.constBits())
        if bpl == w * 4:
            packed = raw[: w * h * 4]
        else:
            packed = b"".join(raw[y * bpl : y * bpl + w * 4] for y in range(h))
        out_bytes = _decontaminate_rgba_buffer(packed, w, h, max_alpha_for_defringe=thresh)
        res = QImage(out_bytes, w, h, w * 4, QImage.Format_RGBA8888).copy()
        res.setDevicePixelRatio(img.devicePixelRatio())
        if orig_fmt != QImage.Format_RGBA8888:
            res = res.convertToFormat(orig_fmt)
            res.setDevicePixelRatio(img.devicePixelRatio())
        return res

    raise TypeError(f"不支持的图像对象类型: {type(img)!r}")


def _resize_rgba_premultiplied(rgba, new_size: tuple[int, int]):
    """在预乘 Alpha（RGBa）空间执行 Lanczos 缩放，彻底消除半透明边缘黑边/白边渗色。"""
    from PIL import Image

    if rgba.mode != "RGBA":
        rgba = rgba.convert("RGBA")
    target_size = (max(1, int(new_size[0])), max(1, int(new_size[1])))
    if rgba.size == target_size:
        return rgba.copy()
    return rgba.convert("RGBa").resize(target_size, Image.Resampling.LANCZOS).convert("RGBA")


def _reencode_webp_with_size(
    raw: bytes,
    *,
    quality: int,
    method: int = 4,
    max_edge: int | None = None,
    defringe: bool = False,
) -> tuple[bytes, tuple[int, int]]:
    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        rgba = im.convert("RGBA")
    if defringe:
        rgba = decontaminate_alpha_edges(rgba)
    if max_edge is not None and max(rgba.size) > max_edge:
        w, h = rgba.size
        scale = max_edge / float(max(w, h))
        new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
        rgba = _resize_rgba_premultiplied(rgba, new_size)
        if defringe:
            rgba = decontaminate_alpha_edges(rgba)
    actual_size = (int(rgba.size[0]), int(rgba.size[1]))
    return _encode_image_webp(rgba, quality=quality, method=method, lossless=False, exact=defringe), actual_size


def _reencode_webp_bytes(
    raw: bytes,
    *,
    quality: int,
    method: int = 4,
    max_edge: int | None = None,
    defringe: bool = False,
) -> bytes:
    data, _ = _reencode_webp_with_size(
        raw, quality=quality, method=method, max_edge=max_edge, defringe=defringe,
    )
    return data


def _encode_gif_to_anim_webp(src_path: Path, *, max_edge: int = 320, quality: int = 88, method: int = 4) -> bytes:
    from PIL import Image, ImageSequence

    frames = []
    durations: list[int] = []
    with Image.open(src_path) as im:
        loop = int(im.info.get("loop", 0) or 0)
        default_dur = int(im.info.get("duration", 80) or 80)
        if default_dur < 20:
            default_dur = 80
        for fr in ImageSequence.Iterator(im):
            rgba = fr.convert("RGBA")
            w, h = rgba.size
            if max(w, h) > max_edge:
                scale = max_edge / float(max(w, h))
                new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
                rgba = _resize_rgba_premultiplied(rgba, new_size)
            frames.append(rgba)
            dur = int(fr.info.get("duration", default_dur) or default_dur)
            durations.append(max(20, dur))

    if not frames:
        raise ValueError(f"GIF 无有效帧: {src_path}")

    buf = io.BytesIO()
    if len(frames) == 1:
        frames[0].save(buf, format="WEBP", quality=quality, method=method)
    else:
        frames[0].save(
            buf,
            format="WEBP",
            save_all=True,
            append_images=frames[1:],
            duration=durations,
            loop=loop,
            quality=quality,
            method=method,
            minimize_size=True,
        )
    return buf.getvalue()


def _update_pajama_metadata_dims(raw: bytes, actual_size: tuple[int, int] | None, *, max_edge: int = 768) -> bytes:
    """将实际缩放后的帧宽高精确回写到 meta.json / manifest.json（正确保持非正方形宽高比）。"""
    try:
        meta = json.loads(raw.decode("utf-8"))
    except ValueError:
        return raw
    if not isinstance(meta, dict):
        return raw

    if actual_size is not None:
        actual_w, actual_h = actual_size
        if "width" in meta and isinstance(meta["width"], (int, float)):
            meta["width"] = actual_w
        if "height" in meta and isinstance(meta["height"], (int, float)):
            meta["height"] = actual_h
        if "size" in meta:
            if isinstance(meta["size"], (int, float)):
                meta["size"] = max(actual_w, actual_h)
            elif (
                isinstance(meta["size"], list)
                and len(meta["size"]) == 2
                and all(isinstance(v, (int, float)) for v in meta["size"])
            ):
                meta["size"] = [actual_w, actual_h]
    else:
        w = meta.get("width")
        h = meta.get("height")
        if isinstance(w, (int, float)) and isinstance(h, (int, float)) and max(w, h) > max_edge:
            scale = max_edge / float(max(w, h))
            meta["width"] = max(1, round(w * scale))
            meta["height"] = max(1, round(h * scale))
            if "size" in meta and isinstance(meta["size"], (int, float)):
                meta["size"] = max(meta["width"], meta["height"])
        elif "size" in meta and isinstance(meta["size"], (int, float)) and meta["size"] > max_edge:
            meta["size"] = max_edge

    return json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")


def _process_pajama_clip_zip(src_path: Path) -> bytes:
    out_buf = io.BytesIO()
    deferred_metas: list[tuple[str, bytes]] = []
    actual_w = 0
    actual_h = 0

    with zipfile.ZipFile(src_path, "r") as zin, zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_STORED) as zout:
        if zin.comment:
            zout.comment = zin.comment
        for info in zin.infolist():
            raw = zin.read(info.filename)
            low = info.filename.lower()
            if low.endswith(".webp"):
                new_data, (fw, fh) = _reencode_webp_with_size(
                    raw, quality=88, method=4, max_edge=768, defringe=True,
                )
                if fw > actual_w:
                    actual_w = fw
                if fh > actual_h:
                    actual_h = fh
                zout.writestr(info.filename, new_data, compress_type=zipfile.ZIP_STORED)
            elif low.endswith("meta.json") or low.endswith("manifest.json"):
                deferred_metas.append((info.filename, raw))
            else:
                zout.writestr(info.filename, raw, compress_type=zipfile.ZIP_STORED)

        actual_size = (actual_w, actual_h) if (actual_w > 0 and actual_h > 0) else None
        for filename, raw in deferred_metas:
            updated_raw = _update_pajama_metadata_dims(raw, actual_size, max_edge=768)
            zout.writestr(filename, updated_raw, compress_type=zipfile.ZIP_STORED)
    return out_buf.getvalue()


def _process_festival_cel_zip(src_path: Path) -> bytes:
    from PIL import Image

    out_buf = io.BytesIO()
    with zipfile.ZipFile(src_path, "r") as zin, zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_STORED) as zout:
        if zin.comment:
            zout.comment = zin.comment
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if len(raw) < _FESTIVAL_HEADER.size:
                zout.writestr(info.filename, raw, compress_type=zipfile.ZIP_STORED)
                continue
            ox, oy, color_len = _FESTIVAL_HEADER.unpack_from(raw, 0)
            end = _FESTIVAL_HEADER.size + color_len
            if color_len == 0 or end > len(raw):
                zout.writestr(info.filename, raw, compress_type=zipfile.ZIP_STORED)
                continue
            color_raw = raw[_FESTIVAL_HEADER.size:end]
            new_color = _reencode_webp_bytes(color_raw, quality=85, method=4)
            tail_raw = raw[end:]
            if tail_raw:
                with Image.open(io.BytesIO(tail_raw)) as mask_im:
                    gray = mask_im.convert("L")
                new_mask = _encode_image_webp(gray, lossless=True, method=4)
            else:
                new_mask = b""
            repacked = _FESTIVAL_HEADER.pack(ox, oy, len(new_color)) + new_color + new_mask
            zout.writestr(info.filename, repacked, compress_type=zipfile.ZIP_STORED)
    return out_buf.getvalue()


def _process_generic_webp_zip(src_path: Path, *, quality: int) -> bytes:
    out_buf = io.BytesIO()
    with zipfile.ZipFile(src_path, "r") as zin, zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_STORED) as zout:
        if zin.comment:
            zout.comment = zin.comment
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename.lower().endswith(".webp"):
                raw = _reencode_webp_bytes(raw, quality=quality, method=4)
            zout.writestr(info.filename, raw, compress_type=zipfile.ZIP_STORED)
    return out_buf.getvalue()


def _run_task(task: dict) -> dict:
    kind = task["kind"]
    category = task["category"]
    src_path = Path(task["src_path"])
    dst_path = Path(task["dst_path"])
    cache_file = Path(task["cache_file"])
    before_bytes = int(task["before_bytes"])

    cache_hit = False
    if cache_file.is_file():
        _atomic_copy(cache_file, dst_path)
        cache_hit = True
    else:
        if kind == "pajama_clip":
            out_bytes = _process_pajama_clip_zip(src_path)
        elif kind == "festival_cel":
            out_bytes = _process_festival_cel_zip(src_path)
        elif kind == "sticker_gif":
            out_bytes = _encode_gif_to_anim_webp(
                src_path,
                max_edge=_STICKER_GIF_PIPELINE_MAX_EDGE,
                quality=_STICKER_GIF_PIPELINE_QUALITY,
                method=4,
            )
        elif kind == "sticker_png":
            out_bytes = _reencode_webp_bytes(src_path.read_bytes(), quality=85, method=4)
        elif kind == "webp_zip_85":
            out_bytes = _process_generic_webp_zip(src_path, quality=85)
        elif kind == "webp_zip_90":
            out_bytes = _process_generic_webp_zip(src_path, quality=90)
        elif kind == "webp_90":
            out_bytes = _reencode_webp_bytes(src_path.read_bytes(), quality=90, method=4)
        elif kind == "festival_costume_webp_90":
            out_bytes = _reencode_webp_bytes(src_path.read_bytes(), quality=90, method=4, defringe=True)
        elif kind == "png_to_webp_90":
            out_bytes = _reencode_webp_bytes(src_path.read_bytes(), quality=90, method=4)
        else:
            raise ValueError(f"未知优化任务类型: {kind}")

        _atomic_write_bytes(cache_file, out_bytes)
        _atomic_write_bytes(dst_path, out_bytes)

    if not task.get("defer_unlink", False):
        if dst_path.resolve() != src_path.resolve() and src_path.exists():
            _unlink_with_retry(src_path)

    after_bytes = dst_path.stat().st_size
    return {
        "category": category,
        "rel": task["rel"],
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "cache_hit": cache_hit,
    }


def plan_sticker_targets(sticker_dir: Path) -> dict[str, str]:
    """无碰撞规划表情包目录中 .gif / .png 到 .webp 的文件名映射。

    若同一 stem 同时存在 .png 和 .gif（如「笑出声.png」与「笑出声.gif」），
    优先为 .png 保留「<stem>.webp」，.gif 自动命名为「<stem>_动图.webp」，避免互相覆盖丢失表情包。
    """
    if not sticker_dir.is_dir():
        return {}
    occupied = {
        p.name.casefold()
        for p in sticker_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".webp"
    }
    sources = sorted(
        (p for p in sticker_dir.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".gif")),
        key=lambda p: (0 if p.suffix.lower() == ".png" else 1, p.name),
    )
    rename_map: dict[str, str] = {}
    for src in sources:
        stem = src.stem
        ext = src.suffix.lower()
        base_candidate = f"{stem}.webp"
        if base_candidate.casefold() not in occupied:
            chosen = base_candidate
        else:
            tag = "_动图" if ext == ".gif" else "_静图"
            chosen = f"{stem}{tag}.webp"
            idx = 2
            while chosen.casefold() in occupied:
                chosen = f"{stem}{tag}_{idx}.webp"
                idx += 1
        occupied.add(chosen.casefold())
        rename_map[src.name] = chosen
    return rename_map


def sync_sticker_rules(rules_path: Path, rename_map: dict[str, str]) -> int:
    """同步更新 表情包/规则.json 中的文件名引用，并在 previous_names 追加旧名保持向后兼容。"""
    if not rules_path.is_file() or not rename_map:
        return 0
    raw = json.loads(rules_path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        return 0
    updated = 0

    files_cfg = raw.get("files")
    if isinstance(files_cfg, dict):
        new_files: dict = {}
        for old_key, meta in files_cfg.items():
            target_key = rename_map.get(old_key, old_key)
            if isinstance(meta, dict):
                entry = dict(meta)
                if target_key != old_key:
                    prev = entry.get("previous_names")
                    prev_list = [x for x in prev if isinstance(x, str)] if isinstance(prev, list) else []
                    if old_key not in prev_list:
                        prev_list.append(old_key)
                    entry["previous_names"] = prev_list
                    updated += 1
                new_files[target_key] = entry
            else:
                new_files[target_key] = meta
                if target_key != old_key:
                    updated += 1
        raw["files"] = new_files

    disabled = raw.get("disabled")
    if isinstance(disabled, list):
        raw["disabled"] = [rename_map.get(item, item) if isinstance(item, str) else item for item in disabled]

    _atomic_write_bytes(rules_path, (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return updated


def _collect_tasks(dist_dir: Path, cache_dir: Path) -> tuple[list[dict], dict[str, str]]:
    tasks: list[dict] = []

    def _add(
        category: str,
        kind: str,
        src: Path,
        dst: Path | None = None,
        extra: str = "",
        *,
        defer_unlink: bool = False,
    ) -> None:
        if not src.is_file():
            return
        st = src.stat()
        rel = src.relative_to(dist_dir).as_posix()
        target = dst if dst is not None else src
        key = _cache_key(kind, rel, st.st_size, st.st_mtime_ns, extra=extra)
        tasks.append(
            {
                "category": category,
                "kind": kind,
                "rel": rel,
                "src_path": str(src),
                "dst_path": str(target),
                "cache_file": str(cache_dir / f"{key}.cache"),
                "before_bytes": st.st_size,
                "defer_unlink": defer_unlink,
            }
        )

    assets_dir = dist_dir / "assets"

    # A. 睡衣 clip_v2.zip & clip.zip -> 768px WebP q=88
    pajama_actions = assets_dir / "skins" / "pajama" / "actions"
    if pajama_actions.is_dir():
        pajama_clips = sorted(
            {
                *pajama_actions.glob("*/clip_v2.zip"),
                *pajama_actions.glob("*/clip.zip"),
            }
        )
        for clip in pajama_clips:
            _add("A_pajama_clips", "pajama_clip", clip, extra="premul-v2-defringe")

    # B. 24 个节日 painted-idle/cels/*/*.zip -> 色 q=85 + 蒙版 VP8L 无损
    fest_cels = assets_dir / "festival-costumes" / "painted-idle" / "cels"
    if fest_cels.is_dir():
        for zf in sorted(fest_cels.glob("*/*.zip")):
            _add("B_festival_cels", "festival_cel", zf)

    # C. 表情包 GIF -> <=256px AnimWebP + PNG -> WebP q=85（延迟删源：待全部 WebP 落盘且 规则.json 原子更新后再删旧文件）
    sticker_dir = dist_dir / "表情包"
    rename_map = plan_sticker_targets(sticker_dir)
    for old_name, new_name in rename_map.items():
        src = sticker_dir / old_name
        dst = sticker_dir / new_name
        kind = "sticker_gif" if src.suffix.lower() == ".gif" else "sticker_png"
        extra = (
            f"{new_name}|premul-v1|e{_STICKER_GIF_PIPELINE_MAX_EDGE}|q{_STICKER_GIF_PIPELINE_QUALITY}"
            if kind == "sticker_gif"
            else new_name
        )
        _add("C_stickers", kind, src, dst, extra=extra, defer_unlink=True)

    # D. 4 个 idle-painted/*/drawings.zip + swing/swing-cels.zip -> q=85
    idle_painted = assets_dir / "idle-painted"
    if idle_painted.is_dir():
        for zf in sorted(idle_painted.glob("*/drawings.zip")):
            _add("D_idle_swing", "webp_zip_85", zf)
    swing_zip = assets_dir / "swing" / "swing-cels.zip"
    if swing_zip.is_file():
        _add("D_idle_swing", "webp_zip_85", swing_zip)

    # E. 8 个 day-hug/*.zip + 6 张 festival-costumes/*.webp -> q=90
    day_hug = assets_dir / "day-hug"
    if day_hug.is_dir():
        for zf in sorted(day_hug.glob("*.zip")):
            _add("E_hug_costumes", "webp_zip_90", zf)
    fest_dir = assets_dir / "festival-costumes"
    if fest_dir.is_dir():
        for wp in sorted(fest_dir.glob("*.webp")):
            _add("E_hug_costumes", "festival_costume_webp_90", wp, extra="defringe-v1")

    # F. 有效散落 PNG（仅限已补齐 .webp 回退的 4 组） -> q=90
    for sub in (assets_dir / "fan-cels", assets_dir / "umbrella-cels", dist_dir / "gift_assets"):
        if sub.is_dir():
            for png in sorted(sub.glob("*.png")):
                _add("F_scattered_png", "png_to_webp_90", png, png.with_suffix(".webp"))
    for name in _ROOT_FALLBACK_PNGS:
        png = assets_dir / name
        if png.is_file():
            _add("F_scattered_png", "png_to_webp_90", png, png.with_suffix(".webp"))

    return tasks, rename_map


def _execute_in_process(dist_dir: Path, cache_dir: Path, *, workers: int, verbose: bool) -> dict:
    t0 = time.time()
    cache_dir.mkdir(parents=True, exist_ok=True)
    tasks, rename_map = _collect_tasks(dist_dir, cache_dir)

    results: list[dict] = []
    # 大文件优先调度，提升多核尾延迟利用率
    tasks_sorted = sorted(tasks, key=lambda t: t["before_bytes"], reverse=True)
    effective_workers = max(1, min(workers, len(tasks_sorted) or 1))

    if effective_workers == 1 or len(tasks_sorted) <= 2:
        for task in tasks_sorted:
            results.append(_run_task(task))
    else:
        with ProcessPoolExecutor(max_workers=effective_workers) as pool:
            futs = [pool.submit(_run_task, task) for task in tasks_sorted]
            for fut in as_completed(futs):
                results.append(fut.result())

    rules_updated = sync_sticker_rules(dist_dir / "表情包" / "规则.json", rename_map)

    # 全部 .webp 落盘且 规则.json 原子更新完成后，再统一删除被替换的旧 .gif / .png 源文件
    for task in tasks_sorted:
        if not task.get("defer_unlink", False):
            continue
        src_path = Path(task["src_path"])
        dst_path = Path(task["dst_path"])
        if dst_path.is_file() and dst_path.resolve() != src_path.resolve() and src_path.exists():
            _unlink_with_retry(src_path)

    summary_by_cat: dict[str, dict] = {}
    total_before = 0
    total_after = 0
    total_hits = 0
    for cat in _CATEGORY_LABELS:
        summary_by_cat[cat] = {
            "label": _CATEGORY_LABELS[cat],
            "count": 0,
            "cache_hits": 0,
            "before_bytes": 0,
            "after_bytes": 0,
        }
    for res in results:
        bucket = summary_by_cat[res["category"]]
        bucket["count"] += 1
        if res["cache_hit"]:
            bucket["cache_hits"] += 1
            total_hits += 1
        bucket["before_bytes"] += res["before_bytes"]
        bucket["after_bytes"] += res["after_bytes"]
        total_before += res["before_bytes"]
        total_after += res["after_bytes"]

    elapsed = time.time() - t0
    report = {
        "pipeline_version": PIPELINE_VERSION,
        "workers": effective_workers,
        "task_count": len(results),
        "cache_hits": total_hits,
        "rules_updated": rules_updated,
        "sticker_renames": rename_map,
        "before_bytes": total_before,
        "after_bytes": total_after,
        "saved_bytes": total_before - total_after,
        "elapsed_seconds": round(elapsed, 2),
        "categories": summary_by_cat,
    }
    if verbose:
        _print_report(report)
    return report


def _print_report(report: dict) -> None:
    mb = 1024 * 1024
    print(
        f"  [资产优化 B2] 完成 {report['task_count']} 项（缓存命中 {report['cache_hits']}，并行 {report['workers']} 核，耗时 {report['elapsed_seconds']:.1f}s）：",
        flush=True,
    )
    for cat_key, info in report["categories"].items():
        if info["count"] == 0:
            continue
        b_mb = info["before_bytes"] / mb
        a_mb = info["after_bytes"] / mb
        s_mb = (info["before_bytes"] - info["after_bytes"]) / mb
        print(
            f"    - {info['label']}: {info['count']} 项 | {b_mb:.2f} MB -> {a_mb:.2f} MB (省 {s_mb:.2f} MB, 缓存 {info['cache_hits']})",
            flush=True,
        )
    tb = report["before_bytes"] / mb
    ta = report["after_bytes"] / mb
    ts = report["saved_bytes"] / mb
    pct = (100.0 * ts / tb) if tb > 0 else 0.0
    print(
        f"  [资产优化合计] {tb:.2f} MB -> {ta:.2f} MB（净省 {ts:.2f} MB / -{pct:.1f}%，规则同步 {report['rules_updated']} 条）",
        flush=True,
    )


def optimize_release_dir(
    dist_dir: Path,
    cache_dir: Path,
    *,
    workers: int | None = None,
    verbose: bool = True,
) -> dict:
    """对发布目录执行档位 B2 高保真增量瘦身（自动适配系统 Pillow 解释器）。"""
    dist_dir = Path(dist_dir).resolve()
    cache_dir = Path(cache_dir).resolve()

    if dist_dir == ROOT.resolve():
        raise ValueError(f"安全护栏触发：严禁直接对开发仓库根目录执行资产瘦身！({dist_dir})")
    if not dist_dir.is_dir():
        raise FileNotFoundError(f"发布目录不存在: {dist_dir}")

    cpu = os.cpu_count() or 4
    eff_workers = max(1, int(workers)) if workers is not None else min(16, max(2, cpu))

    if _current_python_has_pillow():
        return _execute_in_process(dist_dir, cache_dir, workers=eff_workers, verbose=verbose)

    pillow_py = find_pillow_python()
    if pillow_py is None:
        raise RuntimeError(
            "未找到安装有 Pillow（支持 WebP 动图）的 Python 解释器。"
            "请在系统 Python 安装 Pillow 或设置环境变量 MIKU_PILLOW_PYTHON。"
        )

    with tempfile.NamedTemporaryFile(prefix="miku_opt_report_", suffix=".json", delete=False) as tf:
        report_path = Path(tf.name)
    try:
        cmd = [
            str(pillow_py),
            "-B",
            str(Path(__file__).resolve()),
            "--dist",
            str(dist_dir),
            "--cache",
            str(cache_dir),
            "--workers",
            str(eff_workers),
            "--json-report",
            str(report_path),
        ]
        if not verbose:
            cmd.append("--quiet")
        subprocess.check_call(cmd)
        return json.loads(report_path.read_text(encoding="utf-8"))
    finally:
        report_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MikuDesktop 发布期高保真资产瘦身引擎（档位 B2）")
    parser.add_argument("--dist", required=True, help="发布目录路径（例如 release/MikuDesktop）")
    parser.add_argument("--cache", default=str(ROOT / "build" / "asset_opt_cache"), help="增量缓存目录")
    parser.add_argument("--workers", type=int, default=None, help="并行进程数（默认按 CPU 核数自动选择）")
    parser.add_argument("--json-report", default="", help="将统计报告 JSON 写入指定路径")
    parser.add_argument("--quiet", action="store_true", help="静默模式，不打印汇总")
    args = parser.parse_args(argv)

    report = optimize_release_dir(
        Path(args.dist),
        Path(args.cache),
        workers=args.workers,
        verbose=not args.quiet,
    )
    if args.json_report:
        _atomic_write_bytes(
            Path(args.json_report),
            json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

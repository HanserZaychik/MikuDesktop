"""将纯中性灰底 24fps AI 闭环视频（如 Google Flow / Veo 3.1）转换为高锐度、零闪烁的桌宠透明流式动画包 (clip.zip)。

核心特性（基于 numpy + scipy + Pillow 向量化管线）：
  1. 严格收紧外围 BFS 容差（tol=23.5, sat<=23），杜绝运动模糊浅色睡衣/发丝被单帧啃洞；
  2. 全序列双向迟滞 + 3 帧循环时序去脉冲，彻底根治闭合灰洞单帧闪现；
  3. 2px 欧氏距离软去灰晕 + 钳制反混合增益，消除 H.264 yuv420p 外轮廓灰边抖动且零爆白；
  4. 循环前景曝光低频平滑，抹平首尾与 I 帧亮度阶跃；
  5. 取消 620->512 降采样，按原生 char_size（默认 620x620）+ PIL LANCZOS + 仅限内部实心区的轻度 USM 线条锐化 + WebP q=93 输出。

用法示例：
  python tools/build_pajama_video_clip.py <input.mp4> <dest_action_dir> --char-size 620 --out-size 620 --qc <qc.jpg>
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import subprocess
from zipfile import ZIP_STORED, ZipFile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage


def _probe_video(mp4_path: Path) -> tuple[int, int, float]:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate",
            "-of",
            "json",
            str(mp4_path),
        ],
        text=True,
    )
    info = json.loads(out)["streams"][0]
    w, h = int(info["width"]), int(info["height"])
    num, den = (int(x) for x in str(info["r_frame_rate"]).split("/"))
    fps = num / max(1, den)
    return w, h, fps


def _estimate_border_bg(rgb: np.ndarray) -> np.ndarray:
    """稳健估计纯中性灰外框背景 RGB（按分辨率自适应取四边带宽中位数）。"""
    bw = max(4, round(4.0 * rgb.shape[0] / 720.0))
    top = rgb[:bw, :, :].reshape(-1, 3)
    bot = rgb[-bw:, :, :].reshape(-1, 3)
    lft = rgb[:, :bw, :].reshape(-1, 3)
    rgt = rgb[:, -bw:, :].reshape(-1, 3)
    border = np.concatenate((top, bot, lft, rgt), axis=0)
    return np.median(border, axis=0).astype(np.float32)


def _extract_frame_masks(rgb_u8: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """对单帧 RGB 提取：(bg_rgb, outer_bg, strict_holes, loose_holes)，按输入分辨率自适应面积阈值。"""
    scale_f = rgb_u8.shape[0] / 720.0
    area_f = scale_f * scale_f
    min_loose_area = max(24, round(36 * area_f))
    min_strict_area = max(36, round(52 * area_f))

    rgb = rgb_u8.astype(np.float32)
    bg = _estimate_border_bg(rgb)
    diff = rgb - bg[None, None, :]
    dist = np.sqrt(np.sum(diff * diff, axis=2))
    luma = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    sat = np.max(rgb, axis=2) - np.min(rgb, axis=2)
    bg_sat = float(np.max(bg) - np.min(bg))

    # 1. 外围背景：收紧 tol 与色度门限，防止运动模糊的浅紫睡衣(sat≈27)/浅青发丝(sat≈31)被外围漫水啃洞
    outer_cand = (dist <= 24.5) & (luma >= 82.0) & (sat <= max(22.0, bg_sat + 6.5))
    labeled, n_comp = ndimage.label(outer_cand)
    outer_bg = np.zeros(dist.shape, dtype=bool)
    if n_comp > 0:
        border_lut = np.zeros(n_comp + 1, dtype=bool)
        border_lut[labeled[0, :]] = True
        border_lut[labeled[-1, :]] = True
        border_lut[labeled[:, 0]] = True
        border_lut[labeled[:, -1]] = True
        border_lut[0] = False
        if border_lut.any():
            outer_bg = border_lut[labeled]

    # 2. 内部闭合灰洞双阈值候选：严格候选用于触发，宽松候选用于相邻帧迟滞维持（杜绝临界闪块）
    not_outer = ~outer_bg
    loose_cand = not_outer & (dist <= 18.0) & (luma >= 92.0) & (sat <= max(22.0, bg_sat + 7.5))
    core_mask = (dist <= 10.0) & (sat <= max(19.0, bg_sat + 5.0))

    strict_holes = np.zeros(dist.shape, dtype=bool)
    loose_holes = np.zeros(dist.shape, dtype=bool)
    h_lab, h_n = ndimage.label(loose_cand)
    if h_n > 0:
        flat_lab = h_lab.ravel()
        areas = np.bincount(flat_lab, minlength=h_n + 1)
        cores = np.bincount(flat_lab, weights=core_mask.ravel().astype(np.float32), minlength=h_n + 1)
        ratios = cores / np.maximum(areas, 1)
        strict_lut = (areas >= min_strict_area) & (ratios >= 0.36)
        loose_lut = strict_lut | ((areas >= min_loose_area) & (ratios >= 0.22))
        strict_lut[0] = False
        loose_lut[0] = False
        if strict_lut.any():
            strict_holes = strict_lut[h_lab]
        if loose_lut.any():
            loose_holes = loose_lut[h_lab]

    return bg, outer_bg, strict_holes, loose_holes


def _stabilize_masks_temporally(
    frames_rgb: list[np.ndarray],
    bgs: list[np.ndarray],
    outer_bgs: list[np.ndarray],
    strict_holes: list[np.ndarray],
    loose_holes: list[np.ndarray],
    *,
    n_workers: int = 4,
) -> list[np.ndarray]:
    """全序列双向迟滞 + 3 帧循环去脉冲（向量化并行版）：清零闭合灰洞单帧闪现与高速运动单帧掉块。"""
    n = len(frames_rgb)
    scale_f = frames_rgb[0].shape[0] / 720.0
    min_fg_speck = max(24, round(32 * scale_f * scale_f))

    # Pass A: 初始背景掩码 = 外围 + 严格闭合洞
    masks = [outer_bgs[i] | strict_holes[i] for i in range(n)]

    # Pass B: 并行双向迟滞维持（向量化 bincount 统计重叠率，O(H*W) 零内层扫描）
    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        for _ in range(8):
            def hyst_step(i: int):
                cur = masks[i]
                cand_only = loose_holes[i] & (~cur)
                if not cand_only.any():
                    return cur, False
                neighbor_bg = masks[(i - 1) % n] | masks[(i + 1) % n]
                lab, cnt = ndimage.label(cand_only)
                if cnt == 0:
                    return cur, False
                totals = np.bincount(lab.ravel(), minlength=cnt + 1)
                hits = np.bincount(lab[neighbor_bg].ravel(), minlength=cnt + 1)
                keep_lut = (totals > 0) & ((hits / np.maximum(totals, 1)) >= 0.25)
                keep_lut[0] = False
                if keep_lut.any():
                    return cur | keep_lut[lab], True
                return cur, False

            step_res = list(pool.map(hyst_step, range(n)))
            masks = [x[0] for x in step_res]
            if not any(x[1] for x in step_res):
                break

        # Pass C: 并行 3 帧循环孤立单帧脉冲抑制（专门清零单帧灰块弹出 & 单帧运动模糊啃洞）
        def pulse_step(i: int):
            prev_m = masks[(i - 1) % n]
            cur_m = masks[i]
            next_m = masks[(i + 1) % n]
            both_bg = prev_m & next_m
            both_fg = (~prev_m) & (~next_m)

            rgb = frames_rgb[i].astype(np.float32)
            bg = bgs[i]
            dist = np.sqrt(np.sum((rgb - bg[None, None, :]) ** 2, axis=2))
            sat = np.max(rgb, axis=2) - np.min(rgb, axis=2)
            bg_sat = float(np.max(bg) - np.min(bg))

            fixed = cur_m.copy()
            # 1) 前后两帧皆为背景、仅本帧突然弹出为“前景”，且颜色靠近中性灰 -> 判定为单帧灰洞闪烁，抹回背景！
            flash_gray = both_bg & (~cur_m) & (dist <= 27.0) & (sat <= max(25.0, bg_sat + 9.0))
            fixed[flash_gray] = True
            # 2) 前后两帧皆为前景、仅本帧突然被抠成背景，且颜色并非极纯背景 -> 判定为单帧运动模糊啃洞，复原为前景！
            bite_fg = both_fg & cur_m & (dist >= 12.0)
            fixed[bite_fg] = False

            # 清理极小孤立前景噪点
            fg = ~fixed
            fg_lab, fg_n = ndimage.label(fg)
            if fg_n > 1:
                areas = np.bincount(fg_lab.ravel(), minlength=fg_n + 1)
                drop_lut = areas < min_fg_speck
                drop_lut[0] = False
                if drop_lut.any():
                    fixed |= drop_lut[fg_lab]
            return fixed

        stabilized = list(pool.map(pulse_step, range(n)))
    return stabilized


def _compose_clean_rgba(
    rgb_u8: np.ndarray,
    bg_rgb: np.ndarray,
    bg_mask: np.ndarray,
    exposure_gain: float,
    *,
    char_size: int,
    out_size: int,
    y_shift: float,
    usm_percent: int,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """执行 2px 软去灰晕 + 安全反混合 + 曝光微调 + LANCZOS 精准映射 + 仅限内部实心区的柔和线条锐化。"""
    h, w, _ = rgb_u8.shape
    rgb = rgb_u8.astype(np.float32)
    alpha = np.where(bg_mask, 0.0, 255.0).astype(np.float32)

    # 自适应欧氏距离软去灰晕（按输入分辨率缩放 1px/2px 带宽，彻底消除外轮廓残灰抖动且零爆白！）
    edge_scale = max(1.0, w / 720.0)
    r1_lim = 1.25 * edge_scale
    r2_lim = 2.35 * edge_scale
    d_edge = ndimage.distance_transform_edt(~bg_mask)
    diff = rgb - bg_rgb[None, None, :]
    dist = np.sqrt(np.sum(diff * diff, axis=2))
    luma = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    sat = np.max(rgb, axis=2) - np.min(rgb, axis=2)
    bg_sat = float(np.max(bg_rgb) - np.min(bg_rgb))

    # 1px 等效外圈：按距灰底色差平滑反混合
    ring1 = (~bg_mask) & (d_edge <= r1_lim) & (dist < 48.0) & (luma > 74.0)
    if ring1.any():
        ratio1 = np.clip((dist[ring1] - 13.0) / 26.0, 0.0, 1.0)
        drop1 = ratio1 < 0.22
        r_safe = np.maximum(ratio1, 0.28)
        unmixed = (rgb[ring1] - bg_rgb[None, :] * (1.0 - r_safe[:, None])) / r_safe[:, None]
        unmixed = np.clip(unmixed, 0.0, 255.0)
        unmixed[drop1] = 0.0
        rgb[ring1] = unmixed
        a1 = ratio1 * 255.0
        a1[drop1] = 0.0
        alpha[ring1] = a1

    # 2px 等效次外圈：温和清扫残留低色度灰晕（绝不伤深色描边或高饱和发丝）
    ring2 = (~bg_mask) & (d_edge > r1_lim) & (d_edge <= r2_lim) & (dist < 30.0) & (sat <= max(24.0, bg_sat + 8.0)) & (luma > 88.0)
    if ring2.any():
        ratio2 = np.clip((dist[ring2] - 8.0) / 22.0, 0.32, 1.0)
        unmixed2 = (rgb[ring2] - bg_rgb[None, :] * (1.0 - ratio2[:, None])) / ratio2[:, None]
        rgb[ring2] = np.clip(unmixed2, 0.0, 255.0)
        alpha[ring2] = np.minimum(alpha[ring2], ratio2 * 255.0)

    # 前景曝光时序平滑（温和 ±4% 抹平首尾与 I 帧整体亮度闪跳）
    if abs(exposure_gain - 1.0) > 1e-4:
        fg_vis = alpha > 0
        rgb[fg_vis] = np.clip(rgb[fg_vis] * exposure_gain, 0.0, 255.0)

    # 仅对内部纯实心像素施加轻度动漫线条 USM 锐化（避开边缘防振铃/白边！）
    rgb_clean = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    if usm_percent > 0:
        pil_rgb = Image.fromarray(rgb_clean, mode="RGB")
        usm_r = round(max(1.0, 1.0 * edge_scale), 2)
        sharp_rgb = np.asarray(pil_rgb.filter(ImageFilter.UnsharpMask(radius=usm_r, percent=usm_percent, threshold=3)), dtype=np.uint8)
        interior = d_edge >= (2.2 * edge_scale)
        rgb_clean[interior] = sharp_rgb[interior]

    rgba = np.dstack((rgb_clean, np.clip(np.round(alpha), 0, 255).astype(np.uint8)))
    cut_img = Image.fromarray(rgba, mode="RGBA")

    # 按原始锚定图几何 1:1 映射至 out_size x out_size（零缩小保留原生像素，需要校准缩放时使用 PIL LANCZOS！）
    scale = float(out_size) / float(char_size)
    margin = (w - char_size) * 0.5
    dst_sz = max(1, round(w * scale))
    dst_x = round(-margin * scale)
    dst_y = round(-margin * scale + y_shift * (out_size / 512.0))

    if dst_sz != w:
        # 预乘 Alpha 后执行 LANCZOS 缩放再解预乘，彻底杜绝透明边黑晕
        arr = np.asarray(cut_img, dtype=np.float32)
        a_norm = arr[..., 3:4] / 255.0
        pm = np.concatenate((arr[..., :3] * a_norm, arr[..., 3:4]), axis=2)
        pm_img = Image.fromarray(np.clip(np.round(pm), 0, 255).astype(np.uint8), mode="RGBA")
        pm_res = pm_img.resize((dst_sz, dst_sz), Image.Resampling.LANCZOS)
        r_arr = np.asarray(pm_res, dtype=np.float32)
        ra = r_arr[..., 3:4]
        out_rgb = np.where(ra > 1.0, np.clip(r_arr[..., :3] * (255.0 / np.maximum(ra, 1.0)), 0.0, 255.0), 0.0)
        scaled_img = Image.fromarray(np.concatenate((out_rgb, ra), axis=2).astype(np.uint8), mode="RGBA")
    else:
        scaled_img = cut_img

    canvas = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    canvas.paste(scaled_img, (dst_x, dst_y))
    bb = canvas.getchannel("A").point(lambda v: 255 if v >= 16 else 0).getbbox() or (0, 0, 0, 0)
    return canvas, bb


def _render_dark_qc(webp_frames: list[bytes], out_path: Path, title: str) -> None:
    n = len(webp_frames)
    pick = [round(i * (n - 1) / 15) for i in range(16)] if n >= 16 else list(range(n))
    cols = 4
    rows = (len(pick) + cols - 1) // cols
    cell = 280
    hdr = 42
    W, H = cols * cell, hdr + rows * cell

    sheet = Image.new("RGB", (W, H), (34, 40, 56))
    draw = ImageDraw.Draw(sheet)
    tile = 20
    for gy in range(hdr, H, tile):
        for gx in range(0, W, tile):
            col = (34, 40, 56) if ((gx // tile + gy // tile) % 2 == 0) else (46, 54, 74)
            draw.rectangle([gx, gy, gx + tile - 1, gy + tile - 1], fill=col)
    draw.rectangle([0, 0, W, hdr], fill=(20, 24, 36))
    draw.text((14, 14), title, fill=(235, 245, 255))

    for pos, fidx in enumerate(pick):
        r, c = divmod(pos, cols)
        x0, y0 = c * cell, hdr + r * cell
        im = Image.open(io.BytesIO(webp_frames[fidx])).convert("RGBA").resize((cell, cell), Image.Resampling.LANCZOS)
        sheet.paste(im, (x0, y0), im)
        by = y0 + round(487 * cell / 512)
        draw.line([(x0, by), (x0 + cell, by)], fill=(255, 95, 130), width=1)
        cx = x0 + cell // 2
        draw.line([(cx, y0), (cx, y0 + cell)], fill=(110, 225, 215), width=1)
        draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], outline=(72, 86, 114))
        draw.rectangle([x0 + 4, y0 + 4, x0 + 96, y0 + 22], fill=(18, 22, 32))
        draw.text((x0 + 8, y0 + 7), f"f={fidx:03d}/{n}", fill=(175, 240, 235))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out_path), "JPEG", quality=92)


def _decode_square_frames_raw(
    mp4_path: Path,
    *,
    crop_sz: int,
    crop_x: int,
    crop_y: int,
    work_size: int,
) -> list[np.ndarray]:
    """通过 ffmpeg 管道直接流式解码居中正方形 RGB24 帧（零临时 PNG 磁盘 I/O，4K 高速低占用）。"""
    vf = f"crop={crop_sz}:{crop_sz}:{crop_x}:{crop_y}"
    if work_size != crop_sz:
        vf += f",scale={work_size}:{work_size}:flags=lanczos"
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(mp4_path),
        "-vf",
        vf,
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    frame_bytes = work_size * work_size * 3
    frames: list[np.ndarray] = []
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            frames.append(np.frombuffer(buf, dtype=np.uint8).reshape((work_size, work_size, 3)).copy())
    finally:
        proc.stdout.close()
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr is not None else ""
        if proc.stderr is not None:
            proc.stderr.close()
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg 解码失败 ({rc}): {stderr.strip()}")
    return frames


def build_clip(
    mp4_path: Path,
    dest_dir: Path,
    *,
    char_size: int = 620,
    out_size: int = 620,
    work_size: int | None = None,
    y_shift: float = 0.0,
    quality: int = 93,
    usm_percent: int = 65,
    pingpong_peak: int | None = None,
    workers: int | None = None,
    qc_path: Path | None = None,
) -> dict:
    w, h, fps = _probe_video(mp4_path)
    crop_sz = min(w, h)
    crop_x = (w - crop_sz) // 2
    crop_y = (h - crop_sz) // 2
    eff_work = crop_sz if (work_size is None or work_size <= 0) else min(crop_sz, int(work_size))
    eff_char = round(char_size * (eff_work / float(crop_sz)))

    frames_raw = _decode_square_frames_raw(
        mp4_path, crop_sz=crop_sz, crop_x=crop_x, crop_y=crop_y, work_size=eff_work
    )
    if not frames_raw:
        raise ValueError(f"未能从视频抽取到任何帧: {mp4_path}")
    if pingpong_peak is not None:
        peak = min(pingpong_peak, len(frames_raw) - 1)
        frames_raw = frames_raw[: peak + 1]
    elif len(frames_raw) > 24:
        # 首尾帧闭环视频最后 1 帧与第 0 帧重合，去掉末帧消除停顿
        frames_raw = frames_raw[:-1]

    # 1. 并行计算粗掩码（完全在内存中，零临时文件读写）
    n_workers = workers or max(1, min(8, (os.cpu_count() or 4)))
    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        masked = list(pool.map(_extract_frame_masks, frames_raw))

    frames_rgb = frames_raw
    bgs = [x[0] for x in masked]
    outer_bgs = [x[1] for x in masked]
    s_holes = [x[2] for x in masked]
    l_holes = [x[3] for x in masked]
    del masked

    # 若启用对称往返模式，在时序稳定之前先拼接对称序列以确保折返处时序连续
    if pingpong_peak is not None and len(frames_rgb) > 2:
        tail = list(range(len(frames_rgb) - 2, 0, -1))
        frames_rgb = frames_rgb + [frames_rgb[i] for i in tail]
        bgs = bgs + [bgs[i] for i in tail]
        outer_bgs = outer_bgs + [outer_bgs[i] for i in tail]
        s_holes = s_holes + [s_holes[i] for i in tail]
        l_holes = l_holes + [l_holes[i] for i in tail]

    # 2. 全序列双向迟滞 + 3 帧循环去脉冲（彻底消灭闭合灰洞闪烁与运动啃洞！）
    stable_masks = _stabilize_masks_temporally(
        frames_rgb, bgs, outer_bgs, s_holes, l_holes, n_workers=n_workers
    )
    del outer_bgs, s_holes, l_holes

    # 3. 并行计算前景曝光低频平滑（抹平首尾接缝与 I 帧亮度跳变）
    def _median_luma(i: int) -> float:
        fg = ~stable_masks[i]
        if not fg.any():
            return 180.0
        pix = frames_rgb[i][fg][::4].astype(np.float32)
        lum = 0.299 * pix[:, 0] + 0.587 * pix[:, 1] + 0.114 * pix[:, 2]
        return float(np.median(lum))

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        fg_lumas = list(pool.map(_median_luma, range(len(frames_rgb))))
    luma_arr = np.array(fg_lumas, dtype=np.float32)
    smooth_luma = ndimage.gaussian_filter1d(luma_arr, sigma=6.0, mode="wrap")
    gains = np.clip(smooth_luma / np.maximum(luma_arr, 1.0), 0.96, 1.04)

    # 4. 并行合成 2px 软去灰边 + LANCZOS + 内部轻锐化 USM + 高保真 WebP 编码
    def encode_frame(i: int):
        canvas, bb = _compose_clean_rgba(
            frames_rgb[i],
            bgs[i],
            stable_masks[i],
            float(gains[i]),
            char_size=eff_char,
            out_size=out_size,
            y_shift=y_shift,
            usm_percent=usm_percent,
        )
        bio = io.BytesIO()
        canvas.save(bio, format="WEBP", quality=quality, method=2)
        return bio.getvalue(), bb

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        encoded = list(pool.map(encode_frame, range(len(frames_rgb))))

    webp_frames = [x[0] for x in encoded]
    bboxes = [x[1] for x in encoded]

    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / "clip.zip"
    v2_path = dest_dir / "clip_v2.zip"
    stage = dest_dir / "clip.zip.building"
    meta = {
        "fps": round(fps, 4),
        "frames": len(webp_frames),
        "duration": round(len(webp_frames) / max(1.0, fps), 4),
        "size": out_size,
        "source_width": w,
        "source_height": h,
        "work_size": eff_work,
        "pipeline": "temporal_v2_sharp",
    }
    with ZipFile(stage, "w", compression=ZIP_STORED) as zf:
        zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        for i, payload in enumerate(webp_frames):
            zf.writestr(f"{i:04d}.webp", payload)
    # 优先原子覆盖 clip.zip 并清理旧 clip_v2.zip；仅当 clip.zip 被旧进程占锁时回落写入 clip_v2.zip
    if v2_path.exists():
        try:
            v2_path.unlink()
        except OSError:
            pass
    try:
        if v2_path.exists():
            raise PermissionError(f"旧版 {v2_path.name} 仍被占用，转写 clip_v2.zip")
        os.replace(stage, zip_path)
        final_zip = zip_path
    except PermissionError:
        os.replace(stage, v2_path)
        final_zip = v2_path

    if qc_path is not None:
        _render_dark_qc(
            webp_frames,
            qc_path,
            f"Veo 3.1 4K->24fps Sharp Temporal-Stable QC - {dest_dir.name} ({len(webp_frames)}f, {out_size}px)",
        )

    foot_ys = [b[3] for b in bboxes if b[3] > 0]
    return {
        "zip": str(final_zip),
        "zip_bytes": final_zip.stat().st_size,
        "frames": len(webp_frames),
        "fps": round(fps, 3),
        "out_size": out_size,
        "work_size": eff_work,
        "foot_y_min": min(foot_ys) if foot_ys else 0,
        "foot_y_max": max(foot_ys) if foot_ys else 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mp4", type=Path)
    parser.add_argument("dest_dir", type=Path)
    parser.add_argument("--char-size", type=int, default=620)
    parser.add_argument("--out-size", type=int, default=620)
    parser.add_argument("--work-size", type=int, default=0)
    parser.add_argument("--y-shift", type=float, default=0.0)
    parser.add_argument("--quality", type=int, default=93)
    parser.add_argument("--usm", type=int, default=65)
    parser.add_argument("--pingpong-peak", type=int, default=None)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--qc", type=Path, default=None)
    args = parser.parse_args()
    info = build_clip(
        args.mp4,
        args.dest_dir,
        char_size=args.char_size,
        out_size=args.out_size,
        work_size=args.work_size or None,
        y_shift=args.y_shift,
        quality=args.quality,
        usm_percent=args.usm,
        pingpong_peak=args.pingpong_peak,
        workers=args.workers,
        qc_path=args.qc,
    )
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

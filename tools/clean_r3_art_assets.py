# -*- coding: utf-8 -*-
"""MikuDesktop R3 Wave 3A 美术资产去白边/去白雾可复现清洗工具。

职责范围：
  1. 9 套居家睡衣 24fps 动画包（assets/skins/pajama/actions/*/clip.zip）：
     - 边缘反白污染（Color Decontamination）：用距离变换最近邻纯净前景色 + 白底物理反混合，
       彻底剥离 0 < A < 245 过渡带的 1~2px 白底抠像白晕，同时 100% 保护 A >= 245 实心主体；
     - 极薄外圈游离白雾噪点收敛；
     - 对 4 套触边动作（boxing 左、gaming 左右、pet_cat 底、baseball 左右）触及 0~3px 画布边缘的像素
       施加 4px 线性柔和渐隐羽化，消除硬截断线；
     - 保持原 clip.zip 的 meta.json、文件名顺序、帧数、分辨率与 ZIP_STORED 不变，以 WebP q=90 method=4 原子写回。
  2. 二十四节气水彩插画（assets/term-art/*.webp）：
     - 基于外围连通背景洪泛 + 宣纸底色差 + 彩色纹理梯度 + 轮廓抗锯齿羽化与去纸色污染，
       外科手术级剥离重灾/次重图的外围半透明脏白纸云团，完整保留雪花晶体、积雪、白鹭羽毛与露珠；
     - 跳过本身干净且前景为透明/纯白绒毛的精品图（如 dragonfly.webp / feather.webp 等）。

依赖环境：需在装有 Pillow + numpy + scipy 的 Python 解释器下运行（例如系统 Python 3.13）。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import io
import json
import os
from pathlib import Path
import shutil
import time
import uuid
import zipfile

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]
PAJAMA_ACTIONS_DIR = ROOT / "assets" / "skins" / "pajama" / "actions"
TERM_ART_DIR = ROOT / "assets" / "term-art"

_WIN_RETRY_BACKOFFS = (0.02, 0.05, 0.1, 0.2, 0.4)

# 4 套源帧触及画布边界的动作，对其触及 0~3px 的边缘施加 4px 线性柔和渐隐羽化
PAJAMA_FEATHER_EDGES: dict[str, tuple[str, ...]] = {
    "boxing": ("left",),
    "gaming": ("left", "right"),
    "pet_cat": ("bottom",),
    "baseball": ("left", "right"),
}

# 4px 线性柔和渐隐系数（索引 0 为最外画布边界像素，索引 3 为向内第 4 像素）
_EDGE_FEATHER_RAMP = np.array([0.0, 0.33, 0.67, 0.90], dtype=np.float32)

# 二十四节气水彩图白雾重灾（5 张）与次重（5 张）精修配置；
# dragonfly.webp（透明蜻蜓翅）、feather.webp（柔白羽毛）等原图洁净资产严禁误伤，故不列入清洗清单。
TERM_ART_PROFILES: dict[str, dict] = {
    # 重灾 1：初雪荻花（厚灰白纸云，芦苇细丝梯度极强，允许清理枝叶交叉闭环纸洞）
    "xiaoxue.webp": {
        "max_cloud_alpha": 238,
        "color_thresh": 26.0,
        "grad_thresh": 18.0,
        "clean_inner_holes": True,
        "inner_max_alpha": 220,
        "inner_color_thresh": 22.0,
        "inner_grad_thresh": 14.0,
        "feather_px": 1.6,
        "decontam_band": 2.8,
        "protect_bright_fg": False,
    },
    # 重灾 2：雪花晶体（六角蓝白冰晶外包整圈光滑灰白雾）
    "crystal.webp": {
        "max_cloud_alpha": 244,
        "color_thresh": 24.0,
        "grad_thresh": 20.0,
        "clean_inner_holes": True,
        "inner_max_alpha": 225,
        "inner_color_thresh": 20.0,
        "inner_grad_thresh": 15.0,
        "feather_px": 1.8,
        "decontam_band": 2.5,
        "protect_bright_fg": False,
    },
    # 重灾 3：檐冰滴玉（屋顶实心白雪须 100% 保护，仅外围连通洪泛 + 梯度保护）
    "dahan.webp": {
        "max_cloud_alpha": 232,
        "color_thresh": 26.0,
        "grad_thresh": 19.0,
        "clean_inner_holes": False,
        "feather_px": 1.6,
        "decontam_band": 2.5,
        "protect_bright_fg": True,
    },
    # 重灾 4：松枝负雪（松针与厚积雪保护，仅外围连通洪泛）
    "daxue.webp": {
        "max_cloud_alpha": 232,
        "color_thresh": 26.0,
        "grad_thresh": 20.0,
        "clean_inner_holes": False,
        "feather_px": 1.6,
        "decontam_band": 2.5,
        "protect_bright_fg": True,
    },
    # 重灾 5：寒雀候春（麻雀细绒毛保护，剥离外围白纸云）
    "xiaohan.webp": {
        "max_cloud_alpha": 232,
        "color_thresh": 30.0,
        "grad_thresh": 18.0,
        "clean_inner_holes": False,
        "feather_px": 1.6,
        "decontam_band": 2.6,
        "protect_bright_fg": True,
    },
    # 次重 1：白鹭归汀（前景白鹭为洁白羽翼，极克制仅清外围 A<=218 平滑纸晕）
    "chushu.webp": {
        "max_cloud_alpha": 218,
        "color_thresh": 25.0,
        "grad_thresh": 16.0,
        "clean_inner_holes": False,
        "feather_px": 1.8,
        "decontam_band": 2.4,
        "protect_bright_fg": True,
    },
    # 次重 2：蒸笼暖雾（外围一圈暖米白底纸晕，竹笼与饺子 100% 完整保留）
    "lidong.webp": {
        "max_cloud_alpha": 210,
        "color_thresh": 36.0,
        "grad_thresh": 22.0,
        "clean_inner_holes": False,
        "feather_px": 1.5,
        "decontam_band": 2.5,
        "protect_bright_fg": False,
    },
    # 次重 3：柿上初霜（外围暖灰纸晕及枝杈闭环小灰洞，柿面霜粒 100% 保护）
    "shuangjiang.webp": {
        "max_cloud_alpha": 215,
        "color_thresh": 36.0,
        "grad_thresh": 20.0,
        "clean_inner_holes": True,
        "inner_max_alpha": 150,
        "inner_color_thresh": 24.0,
        "inner_grad_thresh": 12.0,
        "feather_px": 1.5,
        "decontam_band": 2.5,
        "protect_bright_fg": False,
    },
    # 次重 4：菊蕊含秋（花朵与茎叶外围及叶隙淡灰云雾）
    "hanlu.webp": {
        "max_cloud_alpha": 218,
        "color_thresh": 34.0,
        "grad_thresh": 19.0,
        "clean_inner_holes": True,
        "inner_max_alpha": 190,
        "inner_color_thresh": 26.0,
        "inner_grad_thresh": 14.0,
        "feather_px": 1.5,
        "decontam_band": 2.5,
        "protect_bright_fg": False,
    },
    # 次重 5：芦尖凝露（叶片外围与叶叉淡灰绿纸晕，露珠 100% 完整保留）
    "bailu.webp": {
        "max_cloud_alpha": 205,
        "color_thresh": 32.0,
        "grad_thresh": 17.0,
        "clean_inner_holes": True,
        "inner_max_alpha": 155,
        "inner_color_thresh": 22.0,
        "inner_grad_thresh": 11.0,
        "feather_px": 1.6,
        "decontam_band": 2.4,
        "protect_bright_fg": False,
    },
}


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Windows 安全原子写回（临时文件落盘 + PermissionError 退避重试替换）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        tmp.write_bytes(data)
        for attempt in range(len(_WIN_RETRY_BACKOFFS) + 1):
            try:
                os.replace(tmp, target)
                return
            except PermissionError:
                if attempt >= len(_WIN_RETRY_BACKOFFS):
                    raise
                time.sleep(_WIN_RETRY_BACKOFFS[attempt])
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def measure_rgba_halo(arr: np.ndarray) -> dict[str, float | int]:
    """计算 RGBA 图像的边缘白晕与透明度指标（10 <= A <= 210 且 Luma > 225, Sat < 28）。"""
    r = arr[..., 0].astype(np.float32)
    g = arr[..., 1].astype(np.float32)
    b = arr[..., 2].astype(np.float32)
    a = arr[..., 3]
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    edge = (a >= 10) & (a <= 210)
    edge_px = int(edge.sum())
    halo_px = int((edge & (luma > 225.0) & (sat < 28.0)).sum())
    return {
        "edge_px": edge_px,
        "halo_px": halo_px,
        "edge_white_halo_pct": round(100.0 * halo_px / max(1, edge_px), 4),
        "solid_px": int((a >= 245).sum()),
        "visible_px": int((a >= 10).sum()),
    }


def clean_pajama_frame(
    arr: np.ndarray,
    *,
    feather_edges: tuple[str, ...] = (),
) -> np.ndarray:
    """对单帧睡衣 RGBA 执行保真边缘去白晕与可选 4px 触边软羽化。

    算法保证：
      - 绝不修改 A >= 245 内部核心实心前景像素（仅指定边界 0~3px 触边羽化带按线性衰减）；
      - 优先吸附 4.5px 内的非纯白核心线稿/发色/衣色，绕开原 4K 白底抠像溢入 A>=245 外沿 1px 的白染；
      - 超过 4.5px 时安全回退至普通 A >= 245 最近邻，防止大面积无描边纯白高光被错误染色。
    """
    out = arr.copy()
    rgb = arr[..., :3].astype(np.float32)
    a = arr[..., 3].astype(np.float32)

    luma = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    sat = rgb.max(axis=-1) - rgb.min(axis=-1)

    solid = arr[..., 3] >= 245
    if not solid.any():
        return out

    solid_clean = solid & ~((luma > 222.0) & (sat < 28.0))
    if not solid_clean.any():
        solid_clean = solid

    d_all, idx_all = ndimage.distance_transform_edt(~solid, return_indices=True)
    d_clean, idx_clean = ndimage.distance_transform_edt(~solid_clean, return_indices=True)

    nn_all = rgb[idx_all[0], idx_all[1]]
    nn_clean = rgb[idx_clean[0], idx_clean[1]]
    nn_rgb = np.where((d_clean <= 4.5)[..., None], nn_clean, nn_all)

    semi = (arr[..., 3] > 0) & (arr[..., 3] < 245)

    # 基于原白底 255 执行安全物理反混合，并与最近邻核心色按 Alpha/亮度平滑融合
    alpha_f = np.clip(a / 255.0, 0.05, 1.0)
    unblend = np.clip((rgb - 255.0 * (1.0 - alpha_f[..., None])) / alpha_f[..., None], 0.0, 255.0)

    t_high = np.clip((a - 195.0) / 50.0, 0.0, 1.0)
    bright_polluted = (luma > 195.0) & (sat < 45.0)
    blend_nn = np.where(bright_polluted, 1.0 - 0.35 * t_high, 1.0 - 0.65 * t_high)
    blend_nn = np.where(a < 215.0, np.maximum(blend_nn, 0.92), blend_nn)

    new_rgb = blend_nn[..., None] * nn_rgb + (1.0 - blend_nn[..., None]) * unblend
    out_rgb = rgb.copy()
    out_rgb[semi] = new_rgb[semi]

    # 对极薄最外圈白雾噪点（0 < A < 95, 近纯白低饱和, 距核心 > 1.3px）克制平滑 Alpha 收敛
    new_a = a.copy()
    outer_mist = (arr[..., 3] > 0) & (arr[..., 3] < 95) & (luma > 228.0) & (sat < 22.0) & (d_all > 1.3)
    if outer_mist.any():
        decay = np.clip((2.5 - d_all) / 1.2, 0.0, 1.0) * 0.45
        new_a[outer_mist] = a[outer_mist] * decay[outer_mist]

    new_a_u8 = np.clip(np.rint(new_a), 0, 255).astype(np.uint8)
    # 严格锁死核心实心前景（A >= 245）像素零改动
    out_rgb[solid] = rgb[solid]
    new_a_u8[solid] = arr[..., 3][solid]

    # 对指定触边动作施加 4px 边界线性柔和渐隐羽化，消除硬截断线
    if feather_edges:
        af = new_a_u8.astype(np.float32)
        if "left" in feather_edges and af[:, :4].max() > 0:
            af[:, :4] *= _EDGE_FEATHER_RAMP[None, :]
        if "right" in feather_edges and af[:, -4:].max() > 0:
            af[:, -4:] *= _EDGE_FEATHER_RAMP[::-1][None, :]
        if "top" in feather_edges and af[:4, :].max() > 0:
            af[:4, :] *= _EDGE_FEATHER_RAMP[:, None]
        if "bottom" in feather_edges and af[-4:, :].max() > 0:
            af[-4:, :] *= _EDGE_FEATHER_RAMP[::-1][:, None]
        new_a_u8 = np.clip(np.rint(af), 0, 255).astype(np.uint8)

    out[..., :3] = np.clip(np.rint(out_rgb), 0, 255).astype(np.uint8)
    out[..., 3] = new_a_u8
    out[new_a_u8 == 0, :3] = 0
    return out


def clean_term_art_image(arr: np.ndarray, cfg: dict) -> np.ndarray:
    """对单张节气水彩图执行「外围连通纸雾剥离 + 柔边抗锯齿 + 纸色反污染」。"""
    h, w, _ = arr.shape
    rgb = arr[..., :3].astype(np.float32)
    a = arr[..., 3].astype(np.float32)

    # 先估算外围纸雾底色，并将全透明背景（A <= 8）填平为纸底色后再求彩色梯度，
    # 避免透明区存储 RGB=(0,0,0) 在纸雾最外缘形成“假梯度墙”阻断外围连通洪泛。
    coarse_cloud = (a >= 15.0) & (a <= 155.0)
    coarse_paper = (
        np.median(rgb[coarse_cloud], axis=0)
        if coarse_cloud.any()
        else np.array([238.0, 238.0, 238.0], dtype=np.float32)
    )
    rgb_for_grad = np.where((a <= 8.0)[..., None], coarse_paper[None, None, :], rgb)

    # 三通道彩色梯度：可精确区分细微蓝白雪花枝杈/白色羽毛纹理与死寂平滑宣纸雾
    grad_sq = np.zeros((h, w), dtype=np.float32)
    for ch in range(3):
        gx = ndimage.sobel(rgb_for_grad[..., ch], axis=1)
        gy = ndimage.sobel(rgb_for_grad[..., ch], axis=0)
        grad_sq += gx * gx + gy * gy
    grad = np.sqrt(grad_sq / 3.0) / 4.0
    grad_local = ndimage.maximum_filter(grad, size=3)

    cloud_sample = (a >= 18.0) & (a <= 145.0) & (grad_local < 18.0)
    if int(cloud_sample.sum()) < 50:
        cloud_sample = coarse_cloud
    paper_rgb = np.median(rgb[cloud_sample], axis=0) if cloud_sample.any() else coarse_paper
    color_dist = np.linalg.norm(rgb - paper_rgb[None, None, :], axis=-1)

    max_a = float(cfg["max_cloud_alpha"])
    c_thr = float(cfg["color_thresh"])
    g_thr = float(cfg["grad_thresh"])

    soft_mist = (a <= 85.0) & (color_dist < c_thr * 1.35) & (grad_local < g_thr * 1.45)
    mid_mist = (a <= max_a) & (color_dist < c_thr) & (grad_local < g_thr)
    tiny_alpha = a <= 18.0
    cloud_cand = tiny_alpha | soft_mist | mid_mist

    # 仅从图像外框与原有透明背景执行 4-连通洪泛，确保主体内部纯白积雪/白羽/饺子绝不被掏空
    seed = a <= 8.0
    seed[0, :] |= cloud_cand[0, :]
    seed[-1, :] |= cloud_cand[-1, :]
    seed[:, 0] |= cloud_cand[:, 0]
    seed[:, -1] |= cloud_cand[:, -1]

    struct4 = ndimage.generate_binary_structure(2, 1)
    bg_cloud = ndimage.binary_propagation(seed, mask=cloud_cand | seed, structure=struct4)

    # 可选清理枝叶/雪花交叉围出的封闭纯纸洞（采用更严格阈值且仅清理面积 >= 10px 的成片纯雾）
    if cfg.get("clean_inner_holes", False):
        inner_cand = (
            (~bg_cloud)
            & (a > 8.0)
            & (a <= float(cfg.get("inner_max_alpha", 210)))
            & (color_dist < float(cfg.get("inner_color_thresh", 20.0)))
            & (grad_local < float(cfg.get("inner_grad_thresh", 14.0)))
        )
        lbl, n_comp = ndimage.label(inner_cand, structure=struct4)
        if n_comp > 0:
            sizes = np.bincount(lbl.ravel())
            keep_holes = sizes >= 10
            keep_holes[0] = False
            bg_cloud |= keep_holes[lbl]

    fg_raw = (a > 8.0) & (~bg_cloud)
    lbl_fg, n_fg = ndimage.label(fg_raw)
    if n_fg > 1:
        sizes_fg = np.bincount(lbl_fg.ravel())
        tiny_specks = sizes_fg < 6
        tiny_specks[0] = False
        fg_clean = fg_raw & (~tiny_specks[lbl_fg])
    else:
        fg_clean = fg_raw

    if not fg_clean.any():
        return arr.copy()

    # 柔和抗锯齿过渡
    d_out = ndimage.distance_transform_edt(~fg_clean)
    d_in = ndimage.distance_transform_edt(fg_clean)
    feather_px = float(cfg.get("feather_px", 1.6))

    out_factor = np.clip(1.0 - (d_out / feather_px), 0.0, 1.0) ** 1.6
    new_a = np.where(fg_clean, a, a * out_factor)

    border_fg = fg_clean & (d_in <= 1.5) & (color_dist < c_thr * 1.15) & (a < 180.0)
    if border_fg.any():
        new_a[border_fg] *= np.clip(color_dist[border_fg] / (c_thr * 1.15), 0.35, 1.0)

    # 轮廓外缘去宣纸色污染
    decontam_band = float(cfg.get("decontam_band", 2.5))
    if cfg.get("protect_bright_fg", False):
        color_seed = fg_clean & (d_in >= 1.5) & ((color_dist >= c_thr * 0.75) | (a >= 235.0))
    else:
        color_seed = fg_clean & (d_in >= 1.2) & ((color_dist >= c_thr * 0.85) | (a >= 242.0))
    if not color_seed.any():
        color_seed = fg_clean & (a >= 220.0)
    if not color_seed.any():
        color_seed = fg_clean

    _, idx_seed = ndimage.distance_transform_edt(~color_seed, return_indices=True)
    nn_fg_rgb = rgb[idx_seed[0], idx_seed[1]]

    edge_zone = (new_a > 0.5) & (new_a < 235.0) & ((~fg_clean) | (d_in <= decontam_band))
    out_rgb = rgb.copy()
    if edge_zone.any():
        closeness = np.clip(1.0 - color_dist / (c_thr * 2.0), 0.0, 1.0)
        low_a_weight = np.clip((235.0 - new_a) / 140.0, 0.0, 1.0)
        mix = np.clip(np.maximum(low_a_weight * 0.85, closeness * 0.90), 0.0, 1.0)
        if cfg.get("protect_bright_fg", False):
            mix = np.where(fg_clean & (new_a >= 190.0), mix * 0.35, mix)
        out_rgb[edge_zone] = (
            mix[edge_zone, None] * nn_fg_rgb[edge_zone]
            + (1.0 - mix[edge_zone, None]) * rgb[edge_zone]
        )

    out = np.zeros_like(arr)
    out_a = np.clip(np.rint(new_a), 0, 255).astype(np.uint8)
    out[..., :3] = np.clip(np.rint(out_rgb), 0, 255).astype(np.uint8)
    out[..., 3] = out_a
    out[out_a == 0, :3] = 0
    return out


def _encode_webp_bytes(arr: np.ndarray, *, quality: int = 90, method: int = 4) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr, "RGBA").save(buf, format="WEBP", quality=quality, method=method)
    return buf.getvalue()


def clean_pajama_clip_zip(
    clip_path: Path,
    *,
    action_name: str,
    quality: int = 90,
    method: int = 4,
    dry_run: bool = False,
    backup_path: Path | None = None,
) -> dict:
    """原地精修单个睡衣 clip.zip（保持原 meta.json、文件名顺序、帧数、尺寸不变）。"""
    t0 = time.time()
    feather_edges = PAJAMA_FEATHER_EDGES.get(action_name, ())

    if backup_path is not None and not dry_run and not backup_path.exists():
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(clip_path, backup_path)

    before_halos: list[float] = []
    after_halos: list[float] = []
    solid_maes: list[float] = []
    frame_count = 0
    size0: tuple[int, int] | None = None

    out_buf = io.BytesIO()
    with zipfile.ZipFile(clip_path, "r") as zin:
        infos = zin.infolist()
        webp_names = [i.filename for i in infos if i.filename.lower().endswith(".webp")]
        sample_stride = max(1, len(webp_names) // 16)
        sample_set = set(webp_names[::sample_stride])
        before_bytes = clip_path.stat().st_size

        zout = None if dry_run else zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_STORED)
        try:
            if zout is not None and zin.comment:
                zout.comment = zin.comment
            for info in infos:
                raw = zin.read(info.filename)
                if not info.filename.lower().endswith(".webp"):
                    if zout is not None:
                        zout.writestr(info.filename, raw, compress_type=zipfile.ZIP_STORED)
                    continue

                frame_count += 1
                is_sample = info.filename in sample_set
                if dry_run and not is_sample:
                    continue

                with Image.open(io.BytesIO(raw)) as im:
                    rgba = im.convert("RGBA")
                    if size0 is None:
                        size0 = rgba.size
                    arr = np.array(rgba)

                if is_sample:
                    before_halos.append(float(measure_rgba_halo(arr)["edge_white_halo_pct"]))

                cleaned = clean_pajama_frame(arr, feather_edges=feather_edges)
                new_raw = _encode_webp_bytes(cleaned, quality=quality, method=method)

                if is_sample:
                    with Image.open(io.BytesIO(new_raw)) as re_im:
                        re_arr = np.array(re_im.convert("RGBA"))
                    after_halos.append(float(measure_rgba_halo(re_arr)["edge_white_halo_pct"]))
                    inner = arr[..., 3] >= 250
                    inner[:5, :] = False
                    inner[-5:, :] = False
                    inner[:, :5] = False
                    inner[:, -5:] = False
                    if inner.any():
                        mae = float(np.abs(arr[inner, :3].astype(np.float32) - re_arr[inner, :3].astype(np.float32)).mean())
                        solid_maes.append(mae)

                if zout is not None:
                    zout.writestr(info.filename, new_raw, compress_type=zipfile.ZIP_STORED)
        finally:
            if zout is not None:
                zout.close()

    after_bytes = before_bytes
    if not dry_run:
        out_data = out_buf.getvalue()
        # 写前内存自检：确认归档可读、帧数与原包完全一致
        with zipfile.ZipFile(io.BytesIO(out_data), "r") as zchk:
            chk_webps = [n for n in zchk.namelist() if n.lower().endswith(".webp")]
            if len(chk_webps) != frame_count:
                raise RuntimeError(f"{action_name} 校验失败：期望 {frame_count} 帧，实际 {len(chk_webps)} 帧")
            if "meta.json" in zchk.namelist():
                json.loads(zchk.read("meta.json").decode("utf-8"))
        _atomic_write_bytes(clip_path, out_data)
        after_bytes = clip_path.stat().st_size

    return {
        "action": action_name,
        "frames": frame_count,
        "size": list(size0) if size0 else [0, 0],
        "feather_edges": list(feather_edges),
        "before_halo_pct_mean": round(float(np.mean(before_halos)) if before_halos else 0.0, 2),
        "after_halo_pct_mean": round(float(np.mean(after_halos)) if after_halos else 0.0, 2),
        "after_halo_pct_max": round(float(np.max(after_halos)) if after_halos else 0.0, 2),
        "inner_solid_mae": round(float(np.mean(solid_maes)) if solid_maes else 0.0, 2),
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "elapsed_s": round(time.time() - t0, 2),
    }


def _worker_clean_pajama(task: dict) -> dict:
    return clean_pajama_clip_zip(
        Path(task["clip_path"]),
        action_name=task["action"],
        quality=task["quality"],
        method=task["method"],
        dry_run=task["dry_run"],
        backup_path=Path(task["backup_path"]) if task["backup_path"] else None,
    )


def clean_term_art_file(
    webp_path: Path,
    cfg: dict,
    *,
    quality: int = 92,
    method: int = 4,
    dry_run: bool = False,
    backup_path: Path | None = None,
) -> dict:
    """原地精修单张二十四节气水彩 WebP（严格保持原分辨率）。"""
    if backup_path is not None and not dry_run and not backup_path.exists():
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(webp_path, backup_path)

    before_bytes = webp_path.stat().st_size
    with Image.open(webp_path) as im:
        rgba = im.convert("RGBA")
        orig_size = rgba.size
        arr = np.array(rgba)

    before_m = measure_rgba_halo(arr)
    cleaned = clean_term_art_image(arr, cfg)
    new_raw = _encode_webp_bytes(cleaned, quality=quality, method=method)

    with Image.open(io.BytesIO(new_raw)) as re_im:
        re_rgba = re_im.convert("RGBA")
        if re_rgba.size != orig_size:
            raise RuntimeError(f"{webp_path.name} 尺寸异常变化: {orig_size} -> {re_rgba.size}")
        re_arr = np.array(re_rgba)

    after_m = measure_rgba_halo(re_arr)
    after_bytes = before_bytes
    if not dry_run:
        _atomic_write_bytes(webp_path, new_raw)
        after_bytes = webp_path.stat().st_size

    return {
        "name": webp_path.name,
        "size": list(orig_size),
        "before_halo_pct": before_m["edge_white_halo_pct"],
        "after_halo_pct": after_m["edge_white_halo_pct"],
        "before_edge_px": before_m["edge_px"],
        "after_edge_px": after_m["edge_px"],
        "before_halo_px": before_m["halo_px"],
        "after_halo_px": after_m["halo_px"],
        "before_solid_px": before_m["solid_px"],
        "after_solid_px": after_m["solid_px"],
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
    }


def run_pajama_cleaning(
    *,
    actions: list[str] | None = None,
    workers: int | None = None,
    quality: int = 90,
    method: int = 4,
    dry_run: bool = False,
    backup_dir: Path | None = None,
) -> list[dict]:
    """并行清洗全部（或指定）睡衣动作 clip.zip。"""
    tasks: list[dict] = []
    wanted = set(actions) if actions else None
    for act_dir in sorted(PAJAMA_ACTIONS_DIR.iterdir()):
        clip = act_dir / "clip.zip"
        if not clip.is_file():
            continue
        if wanted is not None and act_dir.name not in wanted:
            continue
        bkp = (backup_dir / "pajama" / act_dir.name / "clip.zip") if backup_dir else None
        tasks.append(
            {
                "action": act_dir.name,
                "clip_path": str(clip),
                "quality": quality,
                "method": method,
                "dry_run": dry_run,
                "backup_path": str(bkp) if bkp else "",
            }
        )

    eff_workers = max(1, min(workers or (os.cpu_count() or 4), len(tasks) or 1, 9))
    results: list[dict] = []
    if eff_workers == 1 or len(tasks) <= 1:
        for t in tasks:
            res = _worker_clean_pajama(t)
            results.append(res)
            print(
                f"  [睡衣 {res['action']:10s}] {res['frames']}帧 | "
                f"halo {res['before_halo_pct_mean']:5.2f}% -> {res['after_halo_pct_mean']:5.2f}% "
                f"(max {res['after_halo_pct_max']:4.2f}%) | solid_MAE={res['inner_solid_mae']:.2f} | "
                f"{res['before_bytes']/1e6:.2f}MB -> {res['after_bytes']/1e6:.2f}MB ({res['elapsed_s']:.1f}s)",
                flush=True,
            )
    else:
        with ProcessPoolExecutor(max_workers=eff_workers) as pool:
            futs = [pool.submit(_worker_clean_pajama, t) for t in tasks]
            for fut in as_completed(futs):
                res = fut.result()
                results.append(res)
                print(
                    f"  [睡衣 {res['action']:10s}] {res['frames']}帧 | "
                    f"halo {res['before_halo_pct_mean']:5.2f}% -> {res['after_halo_pct_mean']:5.2f}% "
                    f"(max {res['after_halo_pct_max']:4.2f}%) | solid_MAE={res['inner_solid_mae']:.2f} | "
                    f"{res['before_bytes']/1e6:.2f}MB -> {res['after_bytes']/1e6:.2f}MB ({res['elapsed_s']:.1f}s)",
                    flush=True,
                )
    results.sort(key=lambda r: r["action"])
    return results


def run_term_art_cleaning(
    *,
    names: list[str] | None = None,
    quality: int = 92,
    method: int = 4,
    dry_run: bool = False,
    backup_dir: Path | None = None,
) -> list[dict]:
    """清洗二十四节气白雾重灾与次重水彩图。"""
    wanted = set(names) if names else None
    results: list[dict] = []
    for fname, cfg in TERM_ART_PROFILES.items():
        if wanted is not None and fname not in wanted and fname[:-5] not in wanted:
            continue
        fp = TERM_ART_DIR / fname
        if not fp.is_file():
            continue
        bkp = (backup_dir / "term-art" / fname) if backup_dir else None
        res = clean_term_art_file(fp, cfg, quality=quality, method=method, dry_run=dry_run, backup_path=bkp)
        results.append(res)
        print(
            f"  [节气 {res['name']:16s}] halo {res['before_halo_pct']:5.2f}% -> {res['after_halo_pct']:5.2f}% | "
            f"edge_px {res['before_edge_px']:5d} -> {res['after_edge_px']:5d} | "
            f"halo_px {res['before_halo_px']:5d} -> {res['after_halo_px']:5d} | "
            f"solid {res['before_solid_px']:6d} -> {res['after_solid_px']:6d}",
            flush=True,
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MikuDesktop R3 Wave 3A 美术资产去白边/去白雾清洗工具")
    parser.add_argument("--all", action="store_true", help="同时清洗 9 套睡衣 clip.zip 与 10 张节气水彩图")
    parser.add_argument("--pajama", action="store_true", help="清洗 9 套睡衣 clip.zip")
    parser.add_argument("--term-art", action="store_true", help="清洗二十四节气白雾重灾与次重图")
    parser.add_argument("--actions", nargs="*", default=None, help="仅清洗指定睡衣动作名")
    parser.add_argument("--terms", nargs="*", default=None, help="仅清洗指定节气文件名")
    parser.add_argument("--workers", type=int, default=None, help="睡衣并行进程数")
    parser.add_argument("--dry-run", action="store_true", help="仅评估指标，不写回磁盘")
    parser.add_argument("--backup-dir", default="", help="可选：清洗前将原资产备份至指定外部目录（勿放仓库内）")
    parser.add_argument("--report-json", default="", help="可选：输出完整前后量化报告 JSON 路径")
    args = parser.parse_args(argv)

    do_pajama = args.all or args.pajama or (not args.term_art)
    do_terms = args.all or args.term_art or (not args.pajama)
    backup_dir = Path(args.backup_dir) if args.backup_dir else None

    t0 = time.time()
    report: dict = {"dry_run": args.dry_run, "pajama": [], "term_art": []}
    if do_pajama:
        print("=== 清洗 9 套睡衣 clip.zip（边缘去白晕 + 4 套触边软羽化） ===", flush=True)
        report["pajama"] = run_pajama_cleaning(
            actions=args.actions,
            workers=args.workers,
            dry_run=args.dry_run,
            backup_dir=backup_dir,
        )
    if do_terms:
        print("=== 清洗二十四节气 assets/term-art/*.webp（去外围脏白纸雾云） ===", flush=True)
        report["term_art"] = run_term_art_cleaning(
            names=args.terms,
            dry_run=args.dry_run,
            backup_dir=backup_dir,
        )
    report["elapsed_s"] = round(time.time() - t0, 2)
    print(f"=== 完成，总耗时 {report['elapsed_s']:.1f}s ===", flush=True)

    if args.report_json:
        _atomic_write_bytes(
            Path(args.report_json),
            (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""
MikuDesktop Complete Showcase PV — 终极完全体 60fps 舒展节奏极客导演剪辑引擎

特性：
  1. 完整 2 分 33 秒（153.2s）舒展从容节奏，匹配完整《ミラーミラー》+ 实机切歌《キュート・メドレー》1:1 原声；
  2. 全片 6 大篇章均配 1.5s 极简深空石墨「章节呼吸过渡卡」，同章镜头间采用 0.37s 电影级交叉叠化（Cross-Dissolve）；
  3. 覆盖全仓核心功能：分层骨骼物理/抱 fufu/接花瓣/吹风车/坐任务栏、春分竖排书法题字/雨伞/团扇/完整六大节日、
     AI 伴聊/记忆手账/日程与生日提醒/每日花笺/番茄暖灯书桌/工作穿透、20:00 自动睡衣/MV 点播面板/4K 动作秀 +
     3×3 九宫格 9 大 4K 24fps 动作同屏齐舞、花间汉服 vs 居家睡衣双主题 QQ 音乐播放器对比 + 1:1 真·音画同频切歌变戴墨镜打 DJ、
     00:00 揉眼入睡被窝安睡与 08:00 晨光苏醒拉远定格。
"""

from __future__ import annotations

import argparse
import io
import math
import os
from pathlib import Path
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ---------------------------------------------------------------------------
# 基础路径与输出规格
# ---------------------------------------------------------------------------
W, H = 1920, 1200
FPS = 60

ROOT = Path(__file__).resolve().parents[1]
DEMO_VIDEO_DIR = ROOT / "demo_video"
SRC_MASTER = os.environ.get("MIKU_DEMO_SRC_MASTER", str(DEMO_VIDEO_DIR / "MikuDesktop_master.mp4"))
ASSETS_PAJAMA_DIR = os.environ.get("MIKU_ASSETS_PAJAMA_DIR", str(ROOT / "assets" / "skins" / "pajama" / "actions"))
OUT_VIDEO = os.environ.get("MIKU_DEMO_OUT_FULL_VIDEO", str(DEMO_VIDEO_DIR / "MikuDesktop_Showcase_Full_60fps.mp4"))

BPM = 139.95
BEAT = 60.0 / BPM
PHASE = 0.2278

# 电影级交叉叠化帧数（0.37s 柔滑呼吸过渡，彻底告别硬切走马灯感）
XFADE_N = 22

# 极客作品集统一配色（深空石墨 + 极昼薄荷青 + 居家柔紫 + 暖灯金 + 午夜蓝）
C_BG = (11, 15, 22)
C_MINT = (82, 229, 214)
C_LAVENDER = (172, 146, 248)
C_WARM = (242, 198, 122)
C_FEST = (246, 154, 134)
C_NIGHT = (128, 174, 245)
C_WHITE = (244, 247, 252)
C_MUTED = (168, 180, 196)

F_SANS_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"
F_SANS_REG = r"C:\Windows\Fonts\segoeui.ttf"
F_SANS_LIGHT = r"C:\Windows\Fonts\segoeuil.ttf"
F_MONO = r"C:\Windows\Fonts\consola.ttf"
F_MONO_BOLD = r"C:\Windows\Fonts\consolab.ttf"
F_ZH_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
F_ZH_REG = r"C:\Windows\Fonts\msyh.ttc"
F_ZH_LIGHT = r"C:\Windows\Fonts\msyhl.ttc"


def load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    if not os.path.exists(path):
        path = F_SANS_REG if "segoe" in path.lower() else F_ZH_REG
    return ImageFont.truetype(path, size)


def clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def ease_out_cubic(t: float) -> float:
    t = clamp01(t)
    return 1.0 - (1.0 - t) ** 3


def ease_in_out_cubic(t: float) -> float:
    t = clamp01(t)
    return 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2


def ease_out_quint(t: float) -> float:
    t = clamp01(t)
    return 1.0 - (1.0 - t) ** 5


def beat_pulse(t_sec: float, sharpness: float = 5.5) -> float:
    if t_sec < PHASE:
        return 0.0
    frac = ((t_sec - PHASE) / BEAT) % 1.0
    return math.exp(-frac * sharpness)


# ---------------------------------------------------------------------------
# 音频能量与 24 柱频谱提取
# ---------------------------------------------------------------------------
def extract_audio_features(video_path: str, total_frames: int) -> Tuple[np.ndarray, np.ndarray]:
    cmd = [
        "ffmpeg", "-v", "error", "-i", video_path,
        "-vn", "-ac", "1", "-ar", "24000", "-f", "s16le", "-"
    ]
    raw = subprocess.check_output(cmd)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    sr = 24000
    hop = sr / FPS
    win = 1024
    hann = np.hanning(win).astype(np.float32)

    rms = np.zeros(total_frames, dtype=np.float32)
    bands = np.zeros((total_frames, 24), dtype=np.float32)

    freqs = np.fft.rfftfreq(win, 1.0 / sr)
    edges = np.geomspace(60.0, 7500.0, 25)
    bin_ranges = []
    for i in range(24):
        idx = np.where((freqs >= edges[i]) & (freqs < edges[i + 1]))[0]
        if len(idx) == 0:
            idx = np.array([min(len(freqs) - 1, int(edges[i] / (sr / win)))])
        bin_ranges.append(idx)

    for fi in range(total_frames):
        center = int(fi * hop)
        s0 = max(0, center - win // 2)
        seg = samples[s0:s0 + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        rms[fi] = math.sqrt(float(np.mean(seg * seg)) + 1e-12)
        spec = np.abs(np.fft.rfft(seg * hann))
        for bi, idx in enumerate(bin_ranges):
            bands[fi, bi] = float(np.mean(spec[idx]))

    rms = np.clip(rms / (np.percentile(rms, 98) + 1e-6), 0.0, 1.0)
    b_scale = np.percentile(bands, 97, axis=0) + 1e-6
    bands = np.clip(bands / b_scale[None, :], 0.0, 1.0)
    for fi in range(1, total_frames):
        rms[fi] = 0.65 * rms[fi - 1] + 0.35 * rms[fi]
        bands[fi] = 0.58 * bands[fi - 1] + 0.42 * bands[fi]
    return rms, bands


# ---------------------------------------------------------------------------
# 精确帧级视频解码 + 仅对极少数老母带中景启用的无痕补丁
# ---------------------------------------------------------------------------
def grab_single_frame(path: str, t_sec: float) -> np.ndarray:
    coarse = max(0.0, t_sec - 1.5)
    fine = t_sec - coarse
    cmd = [
        "ffmpeg", "-v", "error",
        "-ss", f"{coarse:.3f}", "-i", path,
        "-ss", f"{fine:.3f}",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
    ]
    raw = subprocess.check_output(cmd)
    return np.frombuffer(raw, dtype=np.uint8).reshape((H, W, 3)).copy()


class CleanPatcher:
    """对极少数借自旧母带的中景镜头无痕擦除左下旧白框与右上旧徽章。"""

    def __init__(self, clean_frame: np.ndarray):
        self.clean = clean_frame
        self.bl_box = (8, 982, 766, 1142)
        self.tr_box = (1544, 18, 1902, 102)
        self.bl_patch, self.bl_alpha = self._build_patch(self.bl_box, feather=10)
        self.tr_patch, self.tr_alpha = self._build_patch(self.tr_box, feather=10)

    def _build_patch(self, box: Tuple[int, int, int, int], feather: int) -> Tuple[np.ndarray, np.ndarray]:
        x0, y0, x1, y1 = box
        pw, ph = x1 - x0, y1 - y0
        mask = Image.new("L", (pw, ph), 0)
        d = ImageDraw.Draw(mask)
        d.rectangle([feather, feather, pw - feather, ph - feather], fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(radius=feather * 0.55))
        alpha = (np.array(mask, dtype=np.float32) / 255.0)[..., None]
        patch = self.clean[y0:y1, x0:x1].astype(np.float32)
        return patch, alpha

    def apply(self, frame: np.ndarray) -> np.ndarray:
        out = frame.copy()
        for (x0, y0, x1, y1), patch, alpha in (
            (self.bl_box, self.bl_patch, self.bl_alpha),
            (self.tr_box, self.tr_patch, self.tr_alpha),
        ):
            roi = out[y0:y1, x0:x1].astype(np.float32)
            out[y0:y1, x0:x1] = np.clip(roi * (1.0 - alpha) + patch * alpha, 0, 255).astype(np.uint8)
        return out


class ClipReader:
    def __init__(self, path: str, start_sec: float, num_frames: int):
        if not os.path.exists(path):
            raise FileNotFoundError(f"源视频不存在，拒绝静默输出黑屏: {path}")
        coarse = max(0.0, start_sec - 2.0)
        fine = start_sec - coarse
        cmd = [
            "ffmpeg", "-v", "error",
            "-ss", f"{coarse:.3f}", "-i", path,
            "-ss", f"{fine:.3f}",
            "-frames:v", str(num_frames + 8),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.frame_bytes = W * H * 3
        self.last_frame: Optional[np.ndarray] = None

    def next_frame(self) -> np.ndarray:
        assert self.proc.stdout is not None
        buf = self.proc.stdout.read(self.frame_bytes)
        if len(buf) == self.frame_bytes:
            self.last_frame = np.frombuffer(buf, dtype=np.uint8).reshape((H, W, 3))
        elif self.last_frame is None:
            self.last_frame = np.zeros((H, W, 3), dtype=np.uint8)
        return self.last_frame

    def close(self) -> None:
        try:
            if self.proc.stdout:
                self.proc.stdout.close()
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 视觉合成基元：运镜裁切、磨砂玻璃 HUD、章节呼吸过渡卡、频谱微条
# ---------------------------------------------------------------------------
def crop_zoom(frame: np.ndarray, zoom: float, focus_x: float, focus_y: float) -> np.ndarray:
    if zoom <= 1.001:
        return frame.copy()
    cw = W / zoom
    ch = H / zoom
    x0 = max(0.0, min(W - cw, focus_x - cw * 0.5))
    y0 = max(0.0, min(H - ch, focus_y - ch * 0.5))
    im = Image.fromarray(frame)
    cropped = im.crop((x0, y0, x0 + cw, y0 + ch))
    resized = cropped.resize((W, H), Image.Resampling.BILINEAR)
    return np.array(resized, dtype=np.uint8, copy=True)


def composite_rgba_roi(dst: np.ndarray, src_rgba: np.ndarray, x: int, y: int, opacity: float = 1.0) -> None:
    if opacity <= 0.001:
        return
    sh, sw = src_rgba.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + sw), min(H, y + sh)
    if x0 >= x1 or y0 >= y1:
        return
    sx0, sy0 = x0 - x, y0 - y
    sub = src_rgba[sy0:sy0 + (y1 - y0), sx0:sx0 + (x1 - x0)]
    a = (sub[..., 3:4].astype(np.float32) / 255.0) * opacity
    rgb = sub[..., :3].astype(np.float32)
    roi = dst[y0:y1, x0:x1].astype(np.float32)
    dst[y0:y1, x0:x1] = np.clip(roi * (1.0 - a) + rgb * a, 0, 255).astype(np.uint8)


def render_hud_badge(
    index_tag: str,
    title_en: str,
    subtitle_zh: str,
    accent: Tuple[int, int, int],
    clock_tag: Optional[str] = None,
) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    f_idx = load_font(F_MONO_BOLD, 17)
    f_title = load_font(F_SANS_BOLD, 34)
    f_sub = load_font(F_ZH_REG, 20)

    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    content_w = int(math.ceil(max(
        dummy.textlength(index_tag, font=f_idx),
        dummy.textlength(title_en, font=f_title),
        dummy.textlength(subtitle_zh, font=f_sub),
    )))
    bw = max(360, min(700, content_w + 56))
    bh = 122

    im = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([1, 1, bw - 2, bh - 2], radius=18, fill=(12, 16, 26, 214), outline=(*accent, 155), width=2)
    d.rounded_rectangle([14, 18, 18, bh - 18], radius=2, fill=(*accent, 245))
    d.text((32, 14), index_tag, font=f_idx, fill=(*accent, 248))
    d.line([(32, 38), (bw - 24, 38)], fill=(255, 255, 255, 42), width=1)
    d.text((32, 43), title_en, font=f_title, fill=(*C_WHITE, 252))
    d.text((32, 86), subtitle_zh, font=f_sub, fill=(214, 224, 238, 238))

    clock_arr = None
    if clock_tag:
        f_clk = load_font(F_MONO_BOLD, 20)
        cw = max(230, int(math.ceil(dummy.textlength(clock_tag, font=f_clk))) + 68)
        ch = 50
        cim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        cd = ImageDraw.Draw(cim)
        cd.rounded_rectangle([1, 1, cw - 2, ch - 2], radius=25, fill=(12, 16, 26, 214), outline=(*accent, 165), width=2)
        cd.ellipse([18, 19, 30, 31], fill=(*accent, 255))
        cd.text((42, 13), clock_tag, font=f_clk, fill=(*C_WHITE, 250))
        clock_arr = np.asarray(cim)

    return np.asarray(im), clock_arr


def draw_bottom_pulse_bar(frame: np.ndarray, t_sec: float, total_sec: float, rms_val: float, accent: Tuple[int, int, int]) -> None:
    progress = clamp01(t_sec / total_sec)
    px = int(progress * W)
    frame[1196:1200, :, :] = (frame[1196:1200, :, :].astype(np.float32) * 0.45 + 16.0).astype(np.uint8)
    if px > 0:
        glow = 0.72 + 0.28 * rms_val
        col = np.array([min(255, int(c * glow)) for c in accent], dtype=np.uint8)
        frame[1196:1200, :px, :] = col
        hx0 = max(0, px - 18)
        frame[1195:1200, hx0:min(W, px + 2), :] = np.array([235, 252, 250], dtype=np.uint8)


def make_studio_backdrop(accent: Tuple[int, int, int], secondary: Tuple[int, int, int]) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    nx = (xx - W * 0.5) / (W * 0.5)
    ny = (yy - H * 0.5) / (H * 0.5)
    g1 = np.exp(-((nx + 0.35) ** 2 * 1.6 + (ny + 0.25) ** 2 * 2.2))
    g2 = np.exp(-((nx - 0.38) ** 2 * 1.7 + (ny - 0.30) ** 2 * 2.2))
    base = np.zeros((H, W, 3), dtype=np.float32)
    base[..., 0] = C_BG[0] + g1 * accent[0] * 0.14 + g2 * secondary[0] * 0.13
    base[..., 1] = C_BG[1] + g1 * accent[1] * 0.14 + g2 * secondary[1] * 0.13
    base[..., 2] = C_BG[2] + g1 * accent[2] * 0.14 + g2 * secondary[2] * 0.13
    base[::80, :, :] += 4.5
    base[:, ::80, :] += 4.5
    return np.clip(base, 0, 255).astype(np.uint8)


def draw_spectrum_ribbon(
    frame: np.ndarray,
    bands: np.ndarray,
    accent: Tuple[int, int, int],
    cx: int,
    base_y: int,
    bar_w: int = 8,
    gap: int = 10,
    max_h: int = 40,
) -> None:
    n = len(bands)
    total_w = n * bar_w + (n - 1) * gap
    x0 = cx - total_w // 2
    col = np.array(accent, dtype=np.float32)
    for i, val in enumerate(bands):
        bh = max(3, int(val * max_h))
        bx = x0 + i * (bar_w + gap)
        by0, by1 = base_y - bh, base_y
        if 0 <= bx and bx + bar_w <= W and 0 <= by0 < by1 <= H:
            a = 0.35 + 0.55 * float(val)
            roi = frame[by0:by1, bx:bx + bar_w].astype(np.float32)
            frame[by0:by1, bx:bx + bar_w] = np.clip(roi * (1.0 - a) + col * a, 0, 255).astype(np.uint8)


def render_intro_frame(t_sec: float, dur: float, backdrop: np.ndarray, bands: np.ndarray) -> np.ndarray:
    frame = backdrop.copy()
    draw_spectrum_ribbon(frame, bands, C_MINT, W // 2, 845, bar_w=6, gap=10, max_h=38)

    im = Image.fromarray(frame)
    d = ImageDraw.Draw(im, "RGBA")
    f_eyebrow = load_font(F_MONO_BOLD, 22)
    f_hero = load_font(F_SANS_BOLD, 108)
    f_sub_zh = load_font(F_ZH_LIGHT, 30)
    f_spec = load_font(F_MONO, 19)

    a1 = ease_out_cubic(clamp01((t_sec - 0.15) / 0.65))
    a2 = ease_out_cubic(clamp01((t_sec - 0.65) / 0.85))
    a3 = ease_out_cubic(clamp01((t_sec - 1.45) / 0.85))
    a4 = ease_out_cubic(clamp01((t_sec - 2.30) / 0.80))

    eyebrow = "COMPLETE EDITION SHOWCASE  //  BUILD 2026"
    ew = d.textlength(eyebrow, font=f_eyebrow)
    d.text(((W - ew) / 2, 376 + int((1.0 - a1) * 14)), eyebrow, font=f_eyebrow, fill=(*C_MINT, int(238 * a1)))

    hero = "MIKUDESKTOP"
    hw = d.textlength(hero, font=f_hero)
    d.text(((W - hw) / 2, 420 + int((1.0 - a2) * 24)), hero, font=f_hero, fill=(*C_WHITE, int(252 * a2)))

    lh = int(265 * a2 * (0.94 + 0.07 * beat_pulse(t_sec)))
    if lh > 2:
        d.line([(W // 2 - lh, 570), (W // 2 + lh, 570)], fill=(*C_MINT, int(195 * a2)), width=2)

    sub = "全天候桌面伴侣 · 骨骼物理 · 二十四节气与六大节日 · 4K 24fps 居家生态"
    sw = d.textlength(sub, font=f_sub_zh)
    d.text(((W - sw) / 2, 598 + int((1.0 - a3) * 16)), sub, font=f_sub_zh, fill=(224, 234, 246, int(238 * a3)))

    spec = "PYTHON  ·  PYSIDE6  ·  LAYERED 2D RIG  ·  4K 24FPS  ·  LIVE AUDIO SYNC"
    spw = d.textlength(spec, font=f_spec)
    d.text(((W - spw) / 2, 678), spec, font=f_spec, fill=(*C_MUTED, int(215 * a4)))

    c_col = (*C_MINT, int(125 * a1))
    m, L = 58, 28
    for (cx0, cy0, dx, dy) in [(m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)]:
        d.line([(cx0, cy0), (cx0 + dx * L, cy0)], fill=c_col, width=2)
        d.line([(cx0, cy0), (cx0, cy0 + dy * L)], fill=c_col, width=2)

    return np.array(im, dtype=np.uint8, copy=True)


def render_chapter_card(
    local_t: float,
    dur: float,
    backdrop: np.ndarray,
    chapter_no: str,
    title_en: str,
    title_zh: str,
    desc_zh: str,
    accent: Tuple[int, int, int],
    bands: np.ndarray,
) -> np.ndarray:
    """极简深空石墨章节呼吸过渡卡（1.5s 左右），给观众从容的视觉留白与章节结构感。"""
    frame = backdrop.copy()
    draw_spectrum_ribbon(frame, bands * 0.75, accent, W // 2, 820, bar_w=6, gap=10, max_h=30)

    im = Image.fromarray(frame)
    d = ImageDraw.Draw(im, "RGBA")
    f_no = load_font(F_MONO_BOLD, 21)
    f_en = load_font(F_SANS_BOLD, 70)
    f_zh = load_font(F_ZH_BOLD, 30)
    f_desc = load_font(F_ZH_LIGHT, 22)

    a = ease_out_cubic(clamp01(local_t / 0.42))
    y_off = int((1.0 - a) * 18)

    nw = d.textlength(chapter_no, font=f_no)
    d.text(((W - nw) / 2, 428 + y_off), chapter_no, font=f_no, fill=(*accent, int(245 * a)))

    ew = d.textlength(title_en, font=f_en)
    d.text(((W - ew) / 2, 468 + y_off), title_en, font=f_en, fill=(*C_WHITE, int(252 * a)))

    lh = int(200 * ease_out_cubic(clamp01(local_t / 0.55)))
    if lh > 2:
        d.line([(W // 2 - lh, 570), (W // 2 + lh, 570)], fill=(*accent, int(210 * a)), width=2)

    zw = d.textlength(title_zh, font=f_zh)
    d.text(((W - zw) / 2, 594 + y_off), title_zh, font=f_zh, fill=(230, 238, 248, int(240 * a)))

    dw = d.textlength(desc_zh, font=f_desc)
    d.text(((W - dw) / 2, 646 + y_off), desc_zh, font=f_desc, fill=(*C_MUTED, int(215 * a)))

    return np.array(im, dtype=np.uint8, copy=True)


def render_outro_frame(local_t: float, dur: float, backdrop: np.ndarray, bands: np.ndarray) -> np.ndarray:
    base = backdrop.copy()
    fade_end = 1.0 - ease_in_out_cubic(clamp01((local_t - (dur - 0.90)) / 0.90))
    text_a = ease_out_cubic(clamp01(local_t / 0.55)) * fade_end

    if text_a > 0.01:
        draw_spectrum_ribbon(base, bands * fade_end, C_MINT, W // 2, 815, bar_w=6, gap=10, max_h=30)
        im = Image.fromarray(base)
        d = ImageDraw.Draw(im, "RGBA")
        f_hero = load_font(F_SANS_BOLD, 88)
        f_tag = load_font(F_SANS_LIGHT, 28)
        f_zh = load_font(F_ZH_LIGHT, 24)
        f_mono = load_font(F_MONO, 18)

        hero = "MIKUDESKTOP"
        hw = d.textlength(hero, font=f_hero)
        d.text(((W - hw) / 2, 428), hero, font=f_hero, fill=(*C_WHITE, int(250 * text_a)))

        d.line([(W // 2 - 200, 546), (W // 2 + 200, 546)], fill=(*C_MINT, int(195 * text_a)), width=2)

        tag = "Every Hour, Alive on Your Desktop."
        tw = d.textlength(tag, font=f_tag)
        d.text(((W - tw) / 2, 574), tag, font=f_tag, fill=(225, 236, 248, int(238 * text_a)))

        zh = "Python · PySide6 · 分层 2D 骨骼 · 二十四节气与六大节日 · 4K 24fps · 实时音乐联动"
        zw = d.textlength(zh, font=f_zh)
        d.text(((W - zw) / 2, 634), zh, font=f_zh, fill=(*C_MUTED, int(215 * text_a)))

        foot = "COMPLETE PERSONAL ENGINEERING SHOWCASE  //  39"
        fw = d.textlength(foot, font=f_mono)
        d.text(((W - fw) / 2, 700), foot, font=f_mono, fill=(*C_MINT, int(215 * text_a)))
        base = np.array(im, dtype=np.uint8, copy=True)

    if fade_end < 0.999:
        base = np.clip(base.astype(np.float32) * fade_end, 0, 255).astype(np.uint8)
    return base


# ---------------------------------------------------------------------------
# 核弹高潮引擎：4K 24fps 居家睡衣 3×3 九宫格同屏齐舞
# ---------------------------------------------------------------------------
PAJAMA_MATRIX_SPEC = [
    ("eating",     "01", "EATING",     "干饭时间"),
    ("pet_cat",    "02", "PET CAT",    "怀抱撸黑猫"),
    ("gaming",     "03", "GAMING",     "趴着打游戏"),
    ("boxing",     "04", "BOXING",     "燃系打拳击"),
    ("singing",    "05", "SINGING",    "拿麦唱歌"),
    ("dj",         "06", "DJ MIX",     "墨镜搓盘打碟"),
    ("baseball",   "07", "BASEBALL",   "挥棒全垒打"),
    ("tambourine", "08", "TAMBOURINE", "节奏摇铃鼓"),
    ("maracas",    "09", "MARACAS",    "活力摇沙锤"),
]


class PajamaMatrixRenderer:
    def __init__(self, backdrop: np.ndarray):
        self.backdrop = backdrop
        self.card_w, self.card_h = 476, 292
        self.gap_x, self.gap_y = 28, 22
        self.sprite_size = 264
        self.grid_w = 3 * self.card_w + 2 * self.gap_x
        self.grid_h = 3 * self.card_h + 2 * self.gap_y
        self.grid_x0 = (W - self.grid_w) // 2
        self.grid_y0 = 136

        self.card_base = self._make_card_base(highlight=False)
        self.card_base_hi = self._make_card_base(highlight=True)
        self.card_labels = [self._make_card_label(num, en, zh) for _, num, en, zh in PAJAMA_MATRIX_SPEC]
        self.header_rgba = self._make_header_overlay()

        print("[Matrix] 正在 9 线程并行解码 4K 24fps 居家睡衣透明动画包...", flush=True)
        t0 = time.time()

        def _decode_one(spec_item):
            folder = spec_item[0]
            zp = os.path.join(ASSETS_PAJAMA_DIR, folder, "clip.zip")
            frames: List[np.ndarray] = []
            with zipfile.ZipFile(zp, "r") as zf:
                for n in sorted(x for x in zf.namelist() if x.endswith(".webp")):
                    with zf.open(n) as f:
                        im = Image.open(io.BytesIO(f.read())).convert("RGBA")
                        im = im.resize((self.sprite_size, self.sprite_size), Image.Resampling.LANCZOS)
                        frames.append(np.asarray(im))
            return frames

        with ThreadPoolExecutor(max_workers=9) as pool:
            self.clips = list(pool.map(_decode_one, PAJAMA_MATRIX_SPEC))
        print(f"[Matrix] 全部 9 套动画解码完成，耗时 {time.time() - t0:.1f}s", flush=True)

        self.break_center_clip: List[np.ndarray] = []
        with zipfile.ZipFile(os.path.join(ASSETS_PAJAMA_DIR, "singing", "clip.zip"), "r") as zf:
            for n in sorted(x for x in zf.namelist() if x.endswith(".webp"))[:60]:
                with zf.open(n) as f:
                    im = Image.open(io.BytesIO(f.read())).convert("RGBA").resize((350, 350), Image.Resampling.LANCZOS)
                    self.break_center_clip.append(np.asarray(im))

        # 4K→640px 聚光灯单人特写缓存（仅解码 4 套标志性单人秀，每套 100 帧 ≈ 4.2s @ 24fps，原生发丝级锐度！）
        print("[Spotlight] 正在并行解码 4 套 640px 4K 聚光灯单人特写动作...", flush=True)
        t_sp = time.time()
        spotlight_keys = ("eating", "pet_cat", "gaming", "boxing")

        def _decode_spotlight(folder: str) -> Tuple[str, List[np.ndarray]]:
            zp = os.path.join(ASSETS_PAJAMA_DIR, folder, "clip.zip")
            frs: List[np.ndarray] = []
            with zipfile.ZipFile(zp, "r") as zf:
                for n in sorted(x for x in zf.namelist() if x.endswith(".webp"))[:110]:
                    with zf.open(n) as f:
                        im = Image.open(io.BytesIO(f.read())).convert("RGBA").resize((640, 640), Image.Resampling.LANCZOS)
                        frs.append(np.asarray(im))
            return folder, frs

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.spotlights = dict(pool.map(_decode_spotlight, spotlight_keys))
        print(f"[Spotlight] 4 套 640px 聚光灯特写就绪，耗时 {time.time() - t_sp:.1f}s", flush=True)

    def render_spotlight_frame(
        self,
        action_key: str,
        local_t: float,
        t_sec: float,
        index_tag: str,
        title_en: str,
        subtitle_zh: str,
        spec_line: str,
        clock_tag: str,
        accent: Tuple[int, int, int],
        bands: np.ndarray,
    ) -> np.ndarray:
        """深空紫光演播室 640×640 原生 4K 超采样单人聚光灯大特写！"""
        frame = self.backdrop.copy()
        draw_spectrum_ribbon(frame, bands * 0.85, accent, 420, 915, bar_w=8, gap=10, max_h=42)

        im = Image.fromarray(frame)
        d = ImageDraw.Draw(im, "RGBA")

        # 右侧玻璃舞台大圆角画框 (x=880..1780, y=155..1045)
        sx0, sy0, sx1, sy1 = 890, 155, 1790, 1045
        pulse = beat_pulse(t_sec, sharpness=5.5)
        d.rounded_rectangle(
            [sx0, sy0, sx1, sy1],
            radius=32,
            fill=(22, 24, 42, 224),
            outline=(*accent, int(150 + 70 * pulse)),
            width=3,
        )
        # 舞台柔和背光光晕
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse([1040, 290, 1640, 900], fill=(*accent, 52))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=46))
        im = Image.alpha_composite(im.convert("RGBA"), glow).convert("RGB")
        d = ImageDraw.Draw(im, "RGBA")

        # 左侧精致排版区（极客作品集杂志风，大面积干净留白）
        a_in = ease_out_cubic(clamp01(local_t / 0.35))
        y_off = int((1.0 - a_in) * 16)
        d.rounded_rectangle([128, 305 + y_off, 134, 455 + y_off], radius=3, fill=(*accent, int(245 * a_in)))
        d.text((160, 302 + y_off), index_tag, font=load_font(F_MONO_BOLD, 21), fill=(*C_MINT, int(245 * a_in)))
        d.text((160, 344 + y_off), title_en, font=load_font(F_SANS_BOLD, 62), fill=(*C_WHITE, int(252 * a_in)))
        d.text((160, 428 + y_off), subtitle_zh, font=load_font(F_ZH_BOLD, 28), fill=(224, 234, 246, int(240 * a_in)))
        d.line([(160, 492), (760, 492)], fill=(255, 255, 255, 45), width=1)
        d.text((160, 518), spec_line, font=load_font(F_MONO, 19), fill=(*C_MUTED, int(225 * a_in)))
        d.text((160, 558), "SOURCE: 4K → 1024×1024 RGBA WEBP · 24FPS LOOP", font=load_font(F_MONO, 17), fill=(*C_LAVENDER, int(215 * a_in)))

        # 右上角胶囊
        f_clk = load_font(F_MONO_BOLD, 20)
        cw = max(230, int(math.ceil(d.textlength(clock_tag, font=f_clk))) + 68)
        cx0 = W - cw - 48
        d.rounded_rectangle([cx0, 40, cx0 + cw, 90], radius=25, fill=(12, 16, 26, 214), outline=(*accent, 165), width=2)
        d.ellipse([cx0 + 18, 59, cx0 + 30, 71], fill=(*accent, 255))
        d.text((cx0 + 42, 53), clock_tag, font=f_clk, fill=(*C_WHITE, 250))

        out = np.array(im, dtype=np.uint8, copy=True)
        frames = self.spotlights[action_key]
        fi = int(local_t * 24.0) % len(frames)
        # 居中置于右侧玻璃画框中，随重拍极微幅律动 4px
        sp_x = (sx0 + sx1 - 640) // 2
        sp_y = (sy0 + sy1 - 640) // 2 - int(round(pulse * 4.0))
        composite_rgba_roi(out, frames[fi], sp_x, sp_y, opacity=a_in)
        return out

    def _make_card_base(self, highlight: bool) -> np.ndarray:
        cw, ch = self.card_w, self.card_h
        im = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        fill = (24, 27, 44, 212) if not highlight else (34, 34, 62, 232)
        outline = (165, 148, 245, 95) if not highlight else (92, 232, 220, 215)
        d.rounded_rectangle([1, 1, cw - 2, ch - 2], radius=20, fill=fill, outline=outline, width=3 if highlight else 2)
        glow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        cx, cy = cw // 2 + 44, ch // 2 + 10
        gd.ellipse([cx - 120, cy - 105, cx + 120, cy + 105], fill=(82, 229, 214, 56) if highlight else (145, 125, 245, 42))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=28))
        return np.asarray(Image.alpha_composite(im, glow))

    def _make_card_label(self, num: str, en: str, zh: str) -> np.ndarray:
        cw, ch = self.card_w, self.card_h
        im = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.text((24, 22), f"ACT.{num}", font=load_font(F_MONO_BOLD, 16), fill=(*C_MINT, 220))
        d.line([(24, 46), (86, 46)], fill=(172, 146, 248, 130), width=2)
        d.text((24, 198), en, font=load_font(F_SANS_BOLD, 21), fill=(*C_WHITE, 245))
        d.text((24, 230), zh, font=load_font(F_ZH_REG, 17), fill=(*C_MUTED, 225))
        d.ellipse([cw - 34, 22, cw - 24, 32], fill=(*C_LAVENDER, 215))
        return np.asarray(im)

    def _make_header_overlay(self) -> np.ndarray:
        im = Image.new("RGBA", (W, 124), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.text((self.grid_x0, 34), "04 // PAJAMA MOTION MATRIX", font=load_font(F_MONO_BOLD, 19), fill=(*C_LAVENDER, 245))
        d.text((self.grid_x0, 62), "9 REAL-TIME 4K → 1024PX ALPHA CLIPS", font=load_font(F_SANS_BOLD, 34), fill=(*C_WHITE, 248))
        right_txt = "24FPS LOOP · ZERO FLICKER · LIVE COMPOSITE"
        rw = d.textlength(right_txt, font=load_font(F_MONO, 18))
        d.text((self.grid_x0 + self.grid_w - rw, 74), right_txt, font=load_font(F_MONO, 18), fill=(*C_MINT, 225))
        d.line([(self.grid_x0, 112), (self.grid_x0 + self.grid_w, 112)], fill=(255, 255, 255, 42), width=1)
        return np.asarray(im)

    def render_break_frame(self, local_t: float, dur: float, bands: np.ndarray, t_sec: float) -> np.ndarray:
        frame = self.backdrop.copy()
        a_in = ease_out_cubic(clamp01(local_t / 0.35))
        draw_spectrum_ribbon(frame, bands, C_LAVENDER, W // 2, 1020, bar_w=7, gap=10, max_h=40)

        cw, ch = 760, 440
        cx0, cy0 = (W - cw) // 2, (H - ch) // 2 - 20
        im = Image.fromarray(frame)
        d = ImageDraw.Draw(im, "RGBA")
        pulse = beat_pulse(t_sec, sharpness=4.5)
        d.rounded_rectangle(
            [cx0, cy0, cx0 + cw, cy0 + ch],
            radius=28,
            fill=(24, 24, 44, int(225 * a_in)),
            outline=(*C_LAVENDER, int((145 + 95 * pulse) * a_in)),
            width=3,
        )
        d.text((cx0 + 52, cy0 + 68), "PIPELINE // 4K UPSCALED", font=load_font(F_MONO_BOLD, 21), fill=(*C_MINT, int(240 * a_in)))
        d.text((cx0 + 52, cy0 + 112), "9 ACTIONS", font=load_font(F_SANS_BOLD, 66), fill=(*C_WHITE, int(252 * a_in)))
        d.text((cx0 + 52, cy0 + 206), "居家睡衣全套 24fps 透明动画矩阵", font=load_font(F_ZH_REG, 24), fill=(224, 232, 245, int(235 * a_in)))
        d.text((cx0 + 52, cy0 + 258), "1024 × 1024 RGBA  ·  ZERO HALO", font=load_font(F_MONO, 18), fill=(*C_MUTED, int(210 * a_in)))
        bar_w = int(320 * clamp01(local_t / dur))
        d.rounded_rectangle([cx0 + 52, cy0 + 340, cx0 + 372, cy0 + 346], radius=3, fill=(255, 255, 255, 36))
        if bar_w > 2:
            d.rounded_rectangle([cx0 + 52, cy0 + 340, cx0 + 52 + bar_w, cy0 + 346], radius=3, fill=(*C_MINT, 240))

        out = np.array(im, dtype=np.uint8, copy=True)
        c_idx = int(local_t * 24.0) % len(self.break_center_clip)
        composite_rgba_roi(out, self.break_center_clip[c_idx], cx0 + 388, cy0 + 46, opacity=a_in)
        return out

    def render_matrix_frame(self, local_t: float, dur: float, t_sec: float, bands: np.ndarray) -> np.ndarray:
        frame = self.backdrop.copy()
        composite_rgba_roi(frame, self.header_rgba, 0, 0, opacity=1.0)
        draw_spectrum_ribbon(frame, bands, C_MINT, W // 2, 1148, bar_w=10, gap=14, max_h=44)

        appear_times = [
            BEAT * 1.1, BEAT * 0.35, BEAT * 1.1,
            BEAT * 0.35, 0.0,        BEAT * 0.35,
            BEAT * 1.1, BEAT * 0.35, BEAT * 1.1,
        ]
        # 每 2.5 拍优雅轮换聚焦框，从容看清全部 9 个动作
        active_cell = int(local_t / (BEAT * 2.2)) % 9
        pulse = beat_pulse(t_sec, sharpness=6.0)

        for idx in range(9):
            r, c = divmod(idx, 3)
            prog = clamp01((local_t - appear_times[idx]) / 0.30)
            if prog <= 0.001:
                continue
            ease = ease_out_quint(prog)
            x = self.grid_x0 + c * (self.card_w + self.gap_x)
            y = self.grid_y0 + r * (self.card_h + self.gap_y) + int((1.0 - ease) * 32)
            is_hi = (idx == active_cell) and (local_t >= BEAT * 1.3)
            composite_rgba_roi(frame, self.card_base_hi if is_hi else self.card_base, x, y, opacity=ease)
            composite_rgba_roi(frame, self.card_labels[idx], x, y, opacity=ease)
            clip = self.clips[idx]
            fi = int((local_t + idx * 0.37) * 24.0) % len(clip)
            sx = x + self.card_w - self.sprite_size - 20
            sy = y + (self.card_h - self.sprite_size) // 2 + 4 - (int(round(pulse * 4.5)) if is_hi else 0)
            composite_rgba_roi(frame, clip[fi], sx, sy, opacity=ease)

        if local_t >= BEAT * 1.4 and local_t < dur - 0.6:
            s = 1.0 + 0.009 * pulse
            if s > 1.001:
                frame = crop_zoom(frame, s, W * 0.5, H * 0.5)
        return frame


# ---------------------------------------------------------------------------
# 全片时间线片段定义（严格顺序拼接，自动按 0.37s 柔滑交叉叠化！）
# ---------------------------------------------------------------------------
@dataclass
class Segment:
    kind: str  # "intro" | "chapter" | "shot" | "spotlight" | "break" | "matrix" | "outro"
    name: str
    duration: float
    accent: Tuple[int, int, int] = C_MINT
    # shot 专用参数
    src_path: str = SRC_MASTER
    src_start: float = 0.0
    zoom_start: float = 1.0
    zoom_end: float = 1.0
    fx_start: float = 960.0
    fy_start: float = 600.0
    fx_end: float = 960.0
    fy_end: float = 600.0
    index_tag: str = ""
    title_en: str = ""
    subtitle_zh: str = ""
    clock_tag: Optional[str] = None
    flash_in: float = 0.0
    # spotlight 专用参数
    action_key: str = ""
    spec_line: str = ""
    # chapter 专用参数
    chapter_no: str = ""
    chapter_zh: str = ""
    chapter_desc: str = ""
    # 叠化控制（默认 0.37s 柔滑溶入；0 为精准切入）
    xfade_in: int = XFADE_N


def build_timeline() -> List[Segment]:
    """
    构建终极完全体 152.9s 舒展分镜表（100% 纯净新母带 + 原生 4K 24fps 透明动画，零外部旧文件依赖）。
    精准同步锚点：实机点击「下一首」切歌变戴墨镜打 DJ（C5_03_pajama_dj）精准落在输出 133.63s，
    与原声音轨 133.65s 切歌静音 -> 135.0s 切入新歌 1:1 毫秒级共振！
    """
    return [
        # ---- Intro (0.00s -> 5.20s) ----
        Segment("intro", "INTRO_TITLE", duration=5.20, accent=C_MINT, xfade_in=0),

        # ---- Chapter 01: 花间汉服 · 分层骨骼与活人感绝活 ----
        Segment(
            "chapter", "CH01_LIVING", duration=1.60, accent=C_MINT,
            chapter_no="CHAPTER 01", title_en="LIVING DESKTOP",
            chapter_zh="花间汉服 · 分层 2D 骨骼与活人感互动",
            chapter_desc="眼神跟随 · 弹簧物理拖尾 · 治愈投喂与自主日常编排",
        ),
        Segment(
            "shot", "C1_01_pan_greet", duration=5.00, accent=C_MINT,
            src_path=SRC_MASTER, src_start=1.20,
            zoom_start=1.00, zoom_end=1.32, fx_start=960, fy_start=600, fx_end=1280, fy_end=740,
            index_tag="01 // LIVING DESKTOP", title_en="HANFU 2D RIG",
            subtitle_zh="花间汉服 · 分层骨骼自然呼吸与微笑问候", clock_tag="14:00 · HANFU",
        ),
        Segment(
            "shot", "C1_02_headpat", duration=4.30, accent=C_MINT,
            src_path=SRC_MASTER, src_start=4.70,
            zoom_start=1.84, zoom_end=1.94, fx_start=1415, fy_start=795, fx_end=1425, fy_end=790,
            index_tag="01 // GAZE & TOUCH", title_en="EYE TRACKING & PAT",
            subtitle_zh="实时目光跟随光标 · 温柔摸头互动反馈", clock_tag="14:00 · INTERACT",
        ),
        Segment(
            "shot", "C1_03_physics", duration=4.40, accent=C_MINT,
            src_path=SRC_MASTER, src_start=8.60,
            zoom_start=1.82, zoom_end=1.90, fx_start=1410, fy_start=760, fx_end=1415, fy_end=755,
            index_tag="01 // SPRING PHYSICS", title_en="REAL-TIME INERTIA",
            subtitle_zh="拎起悬空左右轻晃 · 双马尾与袖摆物理弹簧拖尾", clock_tag="14:00 · PHYSICS",
        ),
        Segment(
            "shot", "C1_04a_candy", duration=3.90, accent=C_MINT,
            src_path=SRC_MASTER, src_start=12.40,
            zoom_start=1.88, zoom_end=1.96, fx_start=1420, fy_start=795, fx_end=1425, fy_end=795,
            index_tag="01 // COMFORT PROPS", title_en="STRAWBERRY CANDY",
            subtitle_zh="投喂草莓糖 · 细腻表情变化与专属气泡反馈", clock_tag="14:00 · TREAT",
        ),
        Segment(
            "shot", "C1_04b_fufu", duration=3.80, accent=C_MINT,
            src_path=SRC_MASTER, src_start=16.00,
            zoom_start=1.88, zoom_end=1.98, fx_start=1420, fy_start=795, fx_end=1425, fy_end=795,
            index_tag="01 // COMFORT PROPS", title_en="HUGGING FUFU PLUSH",
            subtitle_zh="日常治愈互动 · 怀抱软绵绵的 fufu 玩偶", clock_tag="14:00 · COMFORT",
        ),
        Segment(
            "shot", "C1_05_petal", duration=4.40, accent=C_MINT,
            src_path=SRC_MASTER, src_start=19.65,
            zoom_start=1.88, zoom_end=1.98, fx_start=1420, fy_start=795, fx_end=1430, fy_end=790,
            index_tag="01 // IDLE CHOREOGRAPHY", title_en="CATCHING PETALS",
            subtitle_zh="自主日常编排 · 伸手轻接飘落樱花瓣", clock_tag="14:00 · IDLE",
        ),
        Segment(
            "shot", "C1_06_pinwheel", duration=4.40, accent=C_MINT,
            src_path=SRC_MASTER, src_start=24.10,
            zoom_start=1.88, zoom_end=1.98, fx_start=1420, fy_start=795, fx_end=1430, fy_end=790,
            index_tag="01 // IDLE CHOREOGRAPHY", title_en="BLOWING PINWHEEL",
            subtitle_zh="自主日常编排 · 吹动彩色小风车加速旋转", clock_tag="14:00 · IDLE",
        ),

        # ---- Chapter 02: 二十四节气 · 实时天气 · 六大节日全览 ----
        Segment(
            "chapter", "CH02_SEASONS", duration=1.80, accent=C_FEST,
            chapter_no="CHAPTER 02", title_en="SEASONS & FESTIVALS",
            chapter_zh="二十四节气 · 实时天气 · 六大节日限定",
            chapter_desc="离线天文历法题字 · 天气感应道具 · 传统与西洋节日全换装",
        ),
        Segment(
            "shot", "C2_01_solar_spring", duration=4.40, accent=C_MINT,
            src_path=SRC_MASTER, src_start=46.10,
            zoom_start=1.84, zoom_end=1.92, fx_start=1445, fy_start=785, fx_end=1455, fy_end=785,
            index_tag="02 // 24 SOLAR TERMS", title_en="VERNAL EQUINOX",
            subtitle_zh="离线天文历法 · 春分落樱与竖排毛笔题字「春分」", clock_tag="03.20 · EQUINOX",
        ),
        Segment(
            "shot", "C2_02_rain", duration=4.20, accent=C_MINT,
            src_path=SRC_MASTER, src_start=50.30,
            zoom_start=1.88, zoom_end=1.96, fx_start=1420, fy_start=795, fx_end=1425, fy_end=790,
            index_tag="02 // LIVE WEATHER", title_en="RAINY DAY PARASOL",
            subtitle_zh="实时天气感知 · 雨日原地撑起青竹油纸伞", clock_tag="WEATHER · RAIN",
        ),
        Segment(
            "shot", "C2_03_heat_fan", duration=3.80, accent=C_WARM,
            src_path=SRC_MASTER, src_start=55.05,
            zoom_start=1.90, zoom_end=1.98, fx_start=1420, fy_start=795, fx_end=1425, fy_end=795,
            index_tag="02 // THERMAL RESPONSE", title_en="SUMMER HAND FAN",
            subtitle_zh="35℃ 高温感应 · 轻摇团扇清风纳凉", clock_tag="35°C · SUMMER",
        ),
        # 六大传统与西洋节日完整舒展秀（每套稳稳 3.2s + 柔滑叠化，全部英文等宽胶囊零乱码）
        Segment(
            "shot", "C2_04_fest_newyear", duration=3.30, accent=C_FEST,
            src_path=SRC_MASTER, src_start=59.10,
            zoom_start=1.88, zoom_end=1.96, fx_start=1425, fy_start=790, fx_end=1430, fy_end=790,
            index_tag="02 // FESTIVAL 01 / 06", title_en="SPRING FESTIVAL",
            subtitle_zh="春节限定盛装 · 红金拜年袍与喜庆灯笼对联", clock_tag="FEST · NEW YEAR",
        ),
        Segment(
            "shot", "C2_05_fest_lantern", duration=3.20, accent=C_FEST,
            src_path=SRC_MASTER, src_start=62.10,
            zoom_start=1.88, zoom_end=1.96, fx_start=1425, fy_start=790, fx_end=1430, fy_end=790,
            index_tag="02 // FESTIVAL 02 / 06", title_en="LANTERN FESTIVAL",
            subtitle_zh="元宵节限定装 · 提盏上元花灯共赏良宵", clock_tag="FEST · LANTERN",
        ),
        Segment(
            "shot", "C2_06_fest_dragonboat", duration=3.20, accent=C_MINT,
            src_path=SRC_MASTER, src_start=65.10,
            zoom_start=1.88, zoom_end=1.96, fx_start=1425, fy_start=790, fx_end=1430, fy_end=790,
            index_tag="02 // FESTIVAL 03 / 06", title_en="DRAGON BOAT",
            subtitle_zh="端午节限定装 · 清雅青粽纹饰与艾草香囊", clock_tag="FEST · DRAGON",
        ),
        Segment(
            "shot", "C2_07_fest_midautumn", duration=3.20, accent=C_WARM,
            src_path=SRC_MASTER, src_start=68.10,
            zoom_start=1.88, zoom_end=1.96, fx_start=1425, fy_start=790, fx_end=1430, fy_end=790,
            index_tag="02 // FESTIVAL 04 / 06", title_en="MID-AUTUMN",
            subtitle_zh="中秋节限定装 · 金月玉兔与流光花灯", clock_tag="FEST · AUTUMN",
        ),
        Segment(
            "shot", "C2_08_fest_halloween", duration=3.20, accent=C_LAVENDER,
            src_path=SRC_MASTER, src_start=71.10,
            zoom_start=1.88, zoom_end=1.96, fx_start=1425, fy_start=790, fx_end=1430, fy_end=790,
            index_tag="02 // FESTIVAL 05 / 06", title_en="HALLOWEEN NIGHT",
            subtitle_zh="万圣节限定装 · 暗夜礼裙与浮空南瓜灯", clock_tag="FEST · HALLOWEEN",
        ),
        Segment(
            "shot", "C2_09_fest_christmas", duration=3.30, accent=C_FEST,
            src_path=SRC_MASTER, src_start=74.15,
            zoom_start=1.88, zoom_end=1.96, fx_start=1425, fy_start=790, fx_end=1430, fy_end=790,
            index_tag="02 // FESTIVAL 06 / 06", title_en="CHRISTMAS EDITION",
            subtitle_zh="圣诞节限定装 · 冬日毛绒礼服与圣诞袜互动", clock_tag="FEST · XMAS",
        ),

        # ---- Chapter 03: 深度陪伴生产力生态五件套 ----
        Segment(
            "chapter", "CH03_COMPANION", duration=1.80, accent=C_MINT,
            chapter_no="CHAPTER 03", title_en="COMPANION & FOCUS",
            chapter_zh="AI 伴聊 · 记忆手账 · 日程提醒 · 花笺 · 番茄书桌",
            chapter_desc="原生桌面陪伴工具链 · 本地记忆沉淀 · 专注与办公零干扰",
        ),
        Segment(
            "shot", "C3_01_ai_chat", duration=4.70, accent=C_MINT,
            src_path=SRC_MASTER, src_start=78.30,
            zoom_start=1.40, zoom_end=1.46, fx_start=1235, fy_start=725, fx_end=1245, fy_end=725,
            index_tag="03 // AI COMPANION", title_en="NATIVE CHAT & BUBBLE",
            subtitle_zh="快捷键随呼随聊 · 原生对话面板与桌宠气泡实时联动", clock_tag="16:30 · AI CHAT",
        ),
        Segment(
            "shot", "C3_02_journal", duration=4.40, accent=C_MINT,
            src_path=SRC_MASTER, src_start=83.05,
            zoom_start=1.40, zoom_end=1.46, fx_start=1235, fy_start=725, fx_end=1245, fy_end=725,
            index_tag="03 // MEMORY JOURNAL", title_en="LOCAL MEMORY SCRAPBOOK",
            subtitle_zh="自动提炼喜好与约定 · 完整记录听歌与专注陪伴手账", clock_tag="16:30 · MEMORY",
        ),
        Segment(
            "shot", "C3_03_agenda", duration=4.40, accent=C_WARM,
            src_path=SRC_MASTER, src_start=87.15,
            zoom_start=1.40, zoom_end=1.46, fx_start=1245, fy_start=730, fx_end=1255, fy_end=730,
            index_tag="03 // AGENDA & BIRTHDAY", title_en="SCHEDULE & REMINDERS",
            subtitle_zh="本地日程与重要纪念日管理 · 到点弹出专属庆祝卡片", clock_tag="08.31 · AGENDA",
        ),
        Segment(
            "shot", "C3_04_lot", duration=4.50, accent=C_MINT,
            src_path=SRC_MASTER, src_start=91.50,
            zoom_start=1.42, zoom_end=1.48, fx_start=1250, fy_start=730, fx_end=1260, fy_end=730,
            index_tag="03 // DAILY FORTUNE", title_en="BOTANICAL OMAMORI",
            subtitle_zh="每日花笺「海棠 · 良辰吉」· 可一键收录进记忆手账", clock_tag="16:30 · FORTUNE",
        ),
        Segment(
            "shot", "C3_05_pomodoro", duration=4.60, accent=C_WARM,
            src_path=SRC_MASTER, src_start=96.25,
            zoom_start=1.88, zoom_end=2.00, fx_start=1415, fy_start=795, fx_end=1425, fy_end=795,
            index_tag="03 // POMODORO DESK", title_en="WARM FOCUS STUDIO",
            subtitle_zh="番茄钟书桌与暖黄台灯 · 头顶极简计时条静静伴学", clock_tag="19:10 · FOCUS",
        ),
        Segment(
            "shot", "C3_06_work_ghost", duration=3.20, accent=C_NIGHT,
            src_path=SRC_MASTER, src_start=101.05,
            zoom_start=1.82, zoom_end=1.88, fx_start=1415, fy_start=795, fx_end=1420, fy_end=795,
            index_tag="03 // WORK PASSTHROUGH", title_en="CLICK-THROUGH MODE",
            subtitle_zh="一键半透明鼠标穿透 · 写代码与全屏办公零阻挡", clock_tag="WORK · GHOST",
        ),

        # ---- Chapter 04: 20:00 自动换装居家睡衣 + 4K 24fps 演播室单人聚光灯 + 3×3 九宫格大秀 ----
        Segment(
            "chapter", "CH04_PAJAMA", duration=1.80, accent=C_LAVENDER,
            chapter_no="CHAPTER 04", title_en="20:00 AUTO PAJAMA",
            chapter_zh="定时昼夜换装 · 4K 24fps 居家睡衣全动作管线",
            chapter_desc="9 套 4K 超采样无闪烁透明帧序列 · 单人聚光灯特写与九宫格齐舞",
        ),
        Segment(
            "shot", "C4_01_auto_pajama", duration=4.20, accent=C_LAVENDER,
            src_path=SRC_MASTER, src_start=111.55,
            zoom_start=1.90, zoom_end=1.98, fx_start=1425, fy_start=800, fx_end=1432, fy_end=800,
            index_tag="04 // SCHEDULED SKIN", title_en="20:00 PAJAMA SHIFT",
            subtitle_zh="20:00 – 24:00 自动换上软绵绵的居家睡衣模式", clock_tag="20:00 · PAJAMA",
            flash_in=0.25,
        ),
        # 原生 640×640 4K→1024px 透明原帧演播室聚光灯大特写（发丝级锐度，彻底超越拉伸放大的清晰度！）
        Segment(
            "spotlight", "C4_02_spot_eating", duration=3.90, accent=C_LAVENDER,
            action_key="eating",
            index_tag="04 // 4K SPOTLIGHT 01", title_en="MIDNIGHT SNACK",
            subtitle_zh="干饭时间 · 筷子夹饭团与仓鼠鼓腮咀嚼",
            spec_line="ACTION: MV_EATING  ·  ZERO FLICKER  ·  ALPHA MATTED",
            clock_tag="20:00 · 4K 24FPS",
        ),
        Segment(
            "spotlight", "C4_03_spot_petcat", duration=3.90, accent=C_LAVENDER,
            action_key="pet_cat",
            index_tag="04 // 4K SPOTLIGHT 02", title_en="PETTING BLACK CAT",
            subtitle_zh="怀抱撸黑猫 · 温柔贴贴与小黑猫撒娇",
            spec_line="ACTION: MV_PET_CAT  ·  ZERO FLICKER  ·  ALPHA MATTED",
            clock_tag="20:00 · 4K 24FPS",
        ),
        Segment(
            "spotlight", "C4_04_spot_gaming", duration=3.90, accent=C_LAVENDER,
            action_key="gaming",
            index_tag="04 // 4K SPOTLIGHT 03", title_en="COZY GAMING",
            subtitle_zh="趴着打游戏 · 专注搓手柄到通关高举欢呼",
            spec_line="ACTION: MV_GAMING  ·  ZERO FLICKER  ·  ALPHA MATTED",
            clock_tag="20:00 · 4K 24FPS",
        ),
        Segment(
            "spotlight", "C4_05_spot_boxing", duration=3.85, accent=C_LAVENDER,
            action_key="boxing",
            index_tag="04 // 4K SPOTLIGHT 04", title_en="SHADOW BOXING",
            subtitle_zh="燃系打拳击 · 蝴蝶结拳套连招与双马尾随动",
            spec_line="ACTION: MV_BOXING  ·  ZERO FLICKER  ·  ALPHA MATTED",
            clock_tag="20:00 · 4K 24FPS",
        ),
        # 屏息蓄力卡 + 13.25s 3×3 九宫格 9 大动作全员齐舞高潮
        Segment("break", "C4_06_break", duration=2.00, accent=C_LAVENDER),
        Segment("matrix", "C4_07_3x3_matrix", duration=13.25, accent=C_LAVENDER),

        # ---- Chapter 05: 双皮肤 QQ 音乐深度联动 + 1:1 音画同步切歌变 DJ！----
        Segment(
            "chapter", "CH05_MUSIC", duration=1.95, accent=C_MINT,
            chapter_no="CHAPTER 05", title_en="LIVE AUDIO SYNC",
            chapter_zh="双皮肤专属播放器 · 实机切歌随机唱歌 / 打碟",
            chapter_desc="花间汉服青竹宣纸 vs 居家睡衣淡紫星月 · 实时曲目同步与动作联动",
        ),
        Segment(
            "shot", "C5_01_hanfu_music", duration=5.00, accent=C_MINT,
            src_path=SRC_MASTER, src_start=104.50,
            zoom_start=1.94, zoom_end=2.02, fx_start=1430, fy_start=795, fx_end=1435, fy_end=795,
            index_tag="05 // LIVE AUDIO SYNC · HANFU", title_en="HANFU MINI PLAYER",
            subtitle_zh="花间汉服专属青竹白宣纸播放器 · 实时识别播放曲目与歌者律动", clock_tag="17:30 · HANFU SYNC",
        ),
        Segment(
            "shot", "C5_02_pajama_sing", duration=4.90, accent=C_LAVENDER,
            src_path=SRC_MASTER, src_start=129.00,
            zoom_start=1.96, zoom_end=2.04, fx_start=1430, fy_start=795, fx_end=1438, fy_end=795,
            index_tag="05 // LIVE AUDIO SYNC · PAJAMA", title_en="STARLIGHT MINI PLAYER",
            subtitle_zh="居家睡衣淡紫星月专属播放器 · 同曲锁定稳演「拿麦唱歌」", clock_tag="21:30 · PAJAMA SYNC",
        ),
        # 🔥 精准同步！输出 t ≈ 133.63s 起，与真实音轨 133.65s 切歌静音 -> 135.0s 新曲起播 1:1 严丝合缝！
        Segment(
            "shot", "C5_03_pajama_dj", duration=6.30, accent=C_MINT,
            src_path=SRC_MASTER, src_start=133.65,
            zoom_start=1.96, zoom_end=2.06, fx_start=1430, fy_start=795, fx_end=1442, fy_end=795,
            index_tag="05 // TRACK-TRIGGERED MOTION", title_en="SKIP TRACK → DJ MIX",
            subtitle_zh="点击下一首瞬间刷新曲目 · 自动随机切换戴星星墨镜打碟搓盘", clock_tag="21:30 · DJ MIX",
            xfade_in=0,
        ),

        # ---- Chapter 06: 00:00 – 08:00 完整昼夜睡眠仪式与尾声 ----
        Segment(
            "chapter", "CH06_SLEEP", duration=1.60, accent=C_NIGHT,
            chapter_no="CHAPTER 06", title_en="00:00 – 08:00 SLEEP",
            chapter_zh="午夜揉眼安睡 · 晨光苏醒循行",
            chapter_desc="零点自动收起浮窗钻进青莲被窝 · 拂晓换回花间汉服开启新一天",
        ),
        Segment(
            "shot", "C6_01_sleep", duration=5.60, accent=C_NIGHT,
            src_path=SRC_MASTER, src_start=142.80,
            zoom_start=1.98, zoom_end=1.84, fx_start=1435, fy_start=825, fx_end=1400, fy_end=820,
            index_tag="06 // MIDNIGHT REST", title_en="GOODNIGHT IN BED",
            subtitle_zh="00:00 揉眼入眠 · 钻进青莲被窝零打扰静音陪伴", clock_tag="00:00 · SLEEP",
        ),
        Segment(
            "shot", "C6_02_wakeup_pan", duration=4.20, accent=C_MINT,
            src_path=SRC_MASTER, src_start=151.40,
            zoom_start=1.64, zoom_end=1.00, fx_start=1340, fy_start=770, fx_end=960, fy_end=600,
            index_tag="06 // 08:00 WAKE UP", title_en="BACK TO MORNING",
            subtitle_zh="08:00 伸懒腰苏醒换回花间汉服 · 昼夜循行不息", clock_tag="08:00 · MORNING",
        ),
        Segment("outro", "OUTRO_STUDIO", duration=3.00, accent=C_MINT),
    ]


def compute_total_frames(segments: List[Segment]) -> Tuple[int, List[Tuple[int, int, int]]]:
    """计算每段在输出时间轴上的 (start_frame, total_seg_frames, xfade_in_frames) 及总帧数。"""
    cursor = 0
    layout = []
    for idx, seg in enumerate(segments):
        nf = max(XFADE_N + 4, int(round(seg.duration * FPS)))
        xf = 0 if idx == 0 else min(seg.xfade_in, nf // 3)
        start_f = cursor - xf
        layout.append((start_f, nf, xf))
        cursor = start_f + nf
    return cursor, layout


# ---------------------------------------------------------------------------
# 主渲染管线（支持丝滑交叉叠化缓冲队列，内存占用极低 < 250 MB！）
# ---------------------------------------------------------------------------
def main() -> None:
    global SRC_MASTER, ASSETS_PAJAMA_DIR, OUT_VIDEO
    parser = argparse.ArgumentParser(description="MikuDesktop Complete Showcase PV 60fps 导演剪辑引擎")
    parser.add_argument("--src-master", default=SRC_MASTER, help="完全体母带视频路径")
    parser.add_argument("--assets-pajama-dir", default=ASSETS_PAJAMA_DIR, help="居家睡衣 4K 动作资源目录")
    parser.add_argument("--output", default=OUT_VIDEO, help="成品 MP4 输出路径")
    cli_args = parser.parse_args()
    SRC_MASTER = str(Path(cli_args.src_master))
    ASSETS_PAJAMA_DIR = str(Path(cli_args.assets_pajama_dir))
    OUT_VIDEO = str(Path(cli_args.output))

    t_all = time.time()
    segments = build_timeline()
    for seg in segments:
        if seg.kind == "shot":
            seg.src_path = SRC_MASTER
    total_frames, layout = compute_total_frames(segments)
    total_sec = total_frames / FPS

    print("=== MikuDesktop 终极完全体 60fps 舒展节奏 Showcase PV 渲染引擎 ===", flush=True)
    print(f"目标输出: {OUT_VIDEO}", flush=True)
    print(f"规格: {W}x{H} @ {FPS}fps, 总长 {total_sec:.2f}s ({total_frames} 帧), 共 {len(segments)} 段", flush=True)
    for seg, (sf, nf, xf) in zip(segments, layout):
        if seg.name in ("C4_07_3x3_matrix", "C5_01_hanfu_music", "C5_02_pajama_sing", "C5_03_pajama_dj", "OUTRO_STUDIO"):
            print(f"  [时间锚] {seg.name:20s}: {sf / FPS:6.2f}s -> {(sf + nf) / FPS:6.2f}s (xf={xf}f)", flush=True)

    print("[1/4] 提取完整 153s 48kHz 原声频谱特征...", flush=True)
    rms, bands = extract_audio_features(SRC_MASTER, total_frames)

    print("[2/4] 准备演播室底图与 4K 聚光灯 / 九宫格矩阵引擎...", flush=True)
    backdrops = {
        C_MINT: make_studio_backdrop(C_MINT, C_LAVENDER),
        C_LAVENDER: make_studio_backdrop(C_LAVENDER, C_MINT),
        C_FEST: make_studio_backdrop(C_FEST, C_WARM),
        C_NIGHT: make_studio_backdrop(C_NIGHT, C_LAVENDER),
    }
    matrix = PajamaMatrixRenderer(backdrops[C_LAVENDER])

    print("[3/4] 启动 60fps H.264 + AAC 48kHz 实时管线编码...", flush=True)
    os.makedirs(os.path.dirname(OUT_VIDEO), exist_ok=True)
    ff_cmd = [
        "ffmpeg", "-y", "-v", "warning",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{W}x{H}", "-pix_fmt", "rgb24", "-r", str(FPS),
        "-i", "-",
        "-i", SRC_MASTER,
        "-map", "0:v:0", "-map", "1:a:0",
        "-t", f"{total_sec:.3f}",
        "-af", f"afade=t=out:st={max(1.0, total_sec - 2.3):.3f}:d=2.3",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
        "-pix_fmt", "yuv420p", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
        "-movflags", "+faststart",
        OUT_VIDEO,
    ]
    enc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
    assert enc.stdin is not None

    # 交叉叠化尾缓冲：保存上一段尚未写入 ffmpeg 的最后 next_xf 帧
    pending_tail: List[Tuple[np.ndarray, Tuple[int, int, int], bool]] = []
    emitted_idx = 0

    def emit_raw(arr: np.ndarray, accent_bar: Tuple[int, int, int], show_bar: bool) -> None:
        nonlocal emitted_idx
        if not arr.flags.writeable:
            arr = arr.copy()
        if show_bar:
            draw_bottom_pulse_bar(arr, emitted_idx / FPS, total_sec, float(rms[min(emitted_idx, total_frames - 1)]), accent_bar)
        enc.stdin.write(arr.tobytes())
        emitted_idx += 1

    try:
        for seg_i, (seg, (start_f, nf, xf_in)) in enumerate(zip(segments, layout)):
            next_xf = layout[seg_i + 1][2] if seg_i + 1 < len(segments) else 0
            show_bar = seg.kind not in ("intro", "outro")

            # 为当前段构造帧生成器
            if seg.kind == "shot":
                hud_rgba, clk_rgba = render_hud_badge(seg.index_tag, seg.title_en, seg.subtitle_zh, seg.accent, seg.clock_tag)
                reader = ClipReader(seg.src_path, seg.src_start, nf)
            else:
                hud_rgba = clk_rgba = None
                reader = None

            new_tail: List[Tuple[np.ndarray, Tuple[int, int, int], bool]] = []
            try:
                for i in range(nf):
                    global_fi = min(total_frames - 1, max(0, start_f + i))
                    t_sec = global_fi / FPS
                    local_t = i / FPS
                    dur = nf / FPS

                    if seg.kind == "intro":
                        fr = render_intro_frame(local_t, dur, backdrops[C_MINT], bands[global_fi])
                    elif seg.kind == "chapter":
                        bd = backdrops.get(seg.accent, backdrops[C_MINT])
                        fr = render_chapter_card(
                            local_t, dur, bd, seg.chapter_no, seg.title_en, seg.chapter_zh, seg.chapter_desc, seg.accent, bands[global_fi]
                        )
                    elif seg.kind == "spotlight":
                        fr = matrix.render_spotlight_frame(
                            seg.action_key, local_t, t_sec,
                            seg.index_tag, seg.title_en, seg.subtitle_zh, seg.spec_line,
                            seg.clock_tag or "20:00 · 4K 24FPS", seg.accent, bands[global_fi],
                        )
                    elif seg.kind == "break":
                        fr = matrix.render_break_frame(local_t, dur, bands[global_fi], t_sec)
                    elif seg.kind == "matrix":
                        fr = matrix.render_matrix_frame(local_t, dur, t_sec, bands[global_fi])
                    elif seg.kind == "outro":
                        fr = render_outro_frame(local_t, dur, backdrops[C_MINT], bands[global_fi])
                    else:
                        assert reader is not None
                        u = i / max(1, nf - 1)
                        eu = ease_in_out_cubic(u)
                        raw = reader.next_frame()
                        z = seg.zoom_start + (seg.zoom_end - seg.zoom_start) * eu
                        fx = seg.fx_start + (seg.fx_end - seg.fx_start) * eu
                        fy = seg.fy_start + (seg.fy_end - seg.fy_start) * eu
                        fr = crop_zoom(raw, z, fx, fy)

                        t_rem = (nf - 1 - i) / FPS
                        a_hud = ease_out_cubic(clamp01(local_t / 0.34)) * clamp01(t_rem / 0.22)
                        slide_y = int((1.0 - ease_out_cubic(clamp01(local_t / 0.34))) * 12)
                        assert hud_rgba is not None
                        composite_rgba_roi(fr, hud_rgba, 48, 40 + slide_y, opacity=a_hud)
                        if clk_rgba is not None:
                            composite_rgba_roi(fr, clk_rgba, W - clk_rgba.shape[1] - 48, 40, opacity=a_hud)

                        if seg.flash_in > 0.0 and local_t < 0.24:
                            fl = seg.flash_in * ((1.0 - local_t / 0.24) ** 2)
                            fr = np.clip(fr.astype(np.float32) * (1.0 - fl) + 255.0 * fl, 0, 255).astype(np.uint8)

                    # 与上一段尾缓冲执行柔滑交叉叠化
                    if i < xf_in and i < len(pending_tail):
                        prev_fr, prev_acc, prev_bar = pending_tail[i]
                        w = ease_in_out_cubic((i + 1) / (xf_in + 1))
                        blended = np.clip(
                            prev_fr.astype(np.float32) * (1.0 - w) + fr.astype(np.float32) * w, 0, 255
                        ).astype(np.uint8)
                        emit_raw(blended, seg.accent if w > 0.5 else prev_acc, show_bar or prev_bar)
                    elif i >= nf - next_xf:
                        new_tail.append((fr, seg.accent, show_bar))
                    else:
                        emit_raw(fr, seg.accent, show_bar)
            finally:
                if reader is not None:
                    reader.close()

            # 若有未能被 xf_in 消化完的尾帧（例如下一段 xf_in=0），顺次写出
            if xf_in < len(pending_tail):
                for prev_fr, prev_acc, prev_bar in pending_tail[xf_in:]:
                    emit_raw(prev_fr, prev_acc, prev_bar)
            pending_tail = new_tail
            print(f"  [OK] {seg.name:22s} ({start_f / FPS:6.2f}s -> {(start_f + nf) / FPS:6.2f}s, {nf:3d}f)", flush=True)

        # 刷出最后一段尾缓冲
        for prev_fr, prev_acc, prev_bar in pending_tail:
            emit_raw(prev_fr, prev_acc, prev_bar)
    finally:
        enc.stdin.close()
        ret = enc.wait()
        if ret != 0:
            raise RuntimeError(f"ffmpeg 编码异常退出，退出码={ret}")

    size_mb = os.path.getsize(OUT_VIDEO) / (1024 * 1024)
    print(f"[4/4] 终极完全体 PV 渲染完成！耗时 {time.time() - t_all:.1f}s，写出 {emitted_idx} 帧，大小 {size_mb:.2f} MB -> {OUT_VIDEO}", flush=True)


if __name__ == "__main__":
    main()

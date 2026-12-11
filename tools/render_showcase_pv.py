# -*- coding: utf-8 -*-
"""
MikuDesktop Showcase PV — 极客作品集风 60fps 踩点导演精剪引擎

将真机 60fps 演示素材、TAK《ミラーミラー》0:00 48kHz 原声音轨，以及项目内
9 套 4K→1024px 24fps 居家睡衣透明动画包，离线合成为 Apple Keynote / 独立工作室
质感的 1920×1200 @ 60fps 高燃 Showcase PV。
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
# 基础路径与规格配置
# ---------------------------------------------------------------------------
W, H = 1920, 1200
FPS = 60

ROOT = Path(__file__).resolve().parents[1]
DEMO_VIDEO_DIR = ROOT / "demo_video"
SRC_VIDEO = os.environ.get("MIKU_DEMO_SRC_VIDEO", str(DEMO_VIDEO_DIR / "MikuDesktop_demo_src.mp4"))
SRC_AUDIO_VIDEO = os.environ.get("MIKU_DEMO_SRC_AUDIO_VIDEO", str(DEMO_VIDEO_DIR / "MikuDesktop_demo_audio.mp4"))
ASSETS_PAJAMA_DIR = os.environ.get("MIKU_ASSETS_PAJAMA_DIR", str(ROOT / "assets" / "skins" / "pajama" / "actions"))
OUT_VIDEO = os.environ.get("MIKU_DEMO_OUT_VIDEO", str(DEMO_VIDEO_DIR / "MikuDesktop_Showcase_PV_60fps.mp4"))

# 实测《ミラーミラー (feat. Hatsune Miku, Kasane Teto)》精确节拍网格
BPM = 139.95
BEAT = 60.0 / BPM          # 0.428725 s
PHASE = 0.2278             # 第 0 拍起始偏移


def beat_t(b: float) -> float:
    """返回第 b 拍对应的精确视频时间戳（秒）。"""
    return PHASE + b * BEAT


# 关键节奏节点（严格对齐真实 139.95 BPM 鼓点与音乐能量曲线）
T_INTRO_END = beat_t(12)     # 5.37s  重鼓炸开，拉亮纯净桌面全景
T_S01_END = beat_t(20)       # 8.80s  花间汉服全景推镜 + 招手摸头
T_S02_END = beat_t(26)       # 11.37s 物理弹簧拎起甩尾
T_S03_END = beat_t(30)       # 13.09s 投喂草莓糖
T_S04_END = beat_t(36)       # 15.66s 滑行坐任务栏晃脚
T_S05_END = beat_t(42)       # 18.23s 雨天青竹油纸伞
T_S06A_END = beat_t(44)      # 19.09s 35℃ 摇团扇
T_S06B_END = beat_t(46)      # 19.95s 中秋月兔限定
T_S06C_END = beat_t(48)      # 20.81s 圣诞限定装
T_S07_END = beat_t(56)       # 24.24s AI 伴聊窗口 + 双边气泡
T_S08_END = beat_t(62)       # 26.81s 每日花笺「绣球 · 小吉」
T_S09_END = beat_t(70)       # 30.24s 番茄钟书桌 + 暖黄台灯
T_S10A_END = beat_t(74)      # 31.95s 19:59 准备切 20:00
T_S10B_END = beat_t(78)      # 33.67s 20:00 自动换装居家睡衣
T_S11A_END = beat_t(84)      # 36.24s 4K 干饭时间
T_S11B_END = beat_t(90)      # 38.81s 4K 怀抱撸黑猫
T_S11C_END = beat_t(96)      # 41.38s 4K 趴着打游戏
T_S11D_END = beat_t(100)     # 43.10s 4K 打拳击
T_S11E_END = beat_t(104)     # 44.81s 4K 挥棒球棍（卡在 44s 全曲最强能量峰）
T_BREAK_END = beat_t(108)    # 46.53s 1.72s 骤降蓄力 Break 屏息字卡
T_MATRIX_END = beat_t(132)   # 56.82s 3×3 九宫格 4K 24fps 九大动作齐舞高潮
T_S13_END = beat_t(142)      # 61.11s QQ 音乐联动 · 淡紫星月播放器 + 拿麦唱歌
T_S14_END = beat_t(152)      # 65.40s 点击切歌 → 切《PARTY ROCK》+ 戴墨镜打 DJ
T_S15_END = beat_t(160)      # 68.83s 00:00 青莲被窝安睡
T_S16_END = beat_t(166)      # 71.40s 08:00 晨光苏醒拉回完整桌面全景
T_TOTAL = 73.80              # 总时长（含 2.40s 极简落款与柔和音频淡出）

TOTAL_FRAMES = int(round(T_TOTAL * FPS))

# 极客作品集配色（克制高级，不油腻）
C_BG = (11, 15, 22)
C_MINT = (82, 229, 214)       # 初音极昼薄荷青
C_LAVENDER = (172, 146, 248)  # 居家睡衣星月柔紫
C_WARM = (242, 198, 122)      # 番茄暖灯金
C_NIGHT = (128, 174, 245)     # 午夜星蓝
C_WHITE = (244, 247, 252)
C_MUTED = (168, 180, 196)
C_DIM = (112, 126, 146)

# 字体路径
F_SANS_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"
F_SANS_SEMI = r"C:\Windows\Fonts\seguisb.ttf"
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


# ---------------------------------------------------------------------------
# 缓动与工具函数
# ---------------------------------------------------------------------------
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
    """在每个真实节拍点输出 1.0 → 0.0 快速衰减的柔和呼吸脉冲。"""
    if t_sec < PHASE:
        return 0.0
    frac = ((t_sec - PHASE) / BEAT) % 1.0
    return math.exp(-frac * sharpness)


# ---------------------------------------------------------------------------
# 音频能量与 24 柱频谱预计算（直接读取原声实现声画共振）
# ---------------------------------------------------------------------------
def extract_audio_features(video_path: str, total_frames: int) -> Tuple[np.ndarray, np.ndarray]:
    """返回 (rms_per_frame[N], bands_per_frame[N, 24])，均已归一化至 0..1。"""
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

    # 24 个对数分布频段（60Hz .. 7500Hz）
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

    # 归一化 + 时序顺滑平滑
    rms = np.clip(rms / (np.percentile(rms, 98) + 1e-6), 0.0, 1.0)
    b_scale = np.percentile(bands, 97, axis=0) + 1e-6
    bands = np.clip(bands / b_scale[None, :], 0.0, 1.0)
    # 轻微一阶平滑，让视觉条优雅顺滑不鬼畜抖动
    for fi in range(1, total_frames):
        rms[fi] = 0.65 * rms[fi - 1] + 0.35 * rms[fi]
        bands[fi] = 0.58 * bands[fi - 1] + 0.42 * bands[fi]
    return rms, bands


# ---------------------------------------------------------------------------
# 精确帧级视频解码器 + 纯净桌面无痕修补补丁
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
    """用 214931@0.6s 纯净真机原桌面无痕覆盖左下旧白字幕条与右上旧时钟徽章。"""

    def __init__(self, clean_frame: np.ndarray):
        self.clean = clean_frame
        # 左下旧字幕区域: x=[16..743], y=[992..1134] -> 外扩羽化框
        self.bl_box = (8, 982, 766, 1142)     # x0, y0, x1, y1
        self.tr_box = (1544, 18, 1902, 102)   # x0, y0, x1, y1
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
    """按需流式读取源视频片段，内存极省且支持任意慢/常速帧精确定位。"""

    def __init__(self, path: str, start_sec: float, num_frames: int):
        coarse = max(0.0, start_sec - 2.0)
        fine = start_sec - coarse
        cmd = [
            "ffmpeg", "-v", "error",
            "-ss", f"{coarse:.3f}", "-i", path,
            "-ss", f"{fine:.3f}",
            "-frames:v", str(num_frames + 4),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.frame_bytes = W * H * 3
        self.last_frame: Optional[np.ndarray] = None

    def next_frame(self) -> np.ndarray:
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
# 运镜裁切与高级视觉合成基元
# ---------------------------------------------------------------------------
def crop_zoom(frame: np.ndarray, zoom: float, focus_x: float, focus_y: float) -> np.ndarray:
    """
    以 (focus_x, focus_y) 为视口中心进行平滑变焦裁切并高质量缩放回 1920×1200。
    自动限制边界不越界，杜绝黑边。
    """
    if zoom <= 1.001:
        return frame.copy()
    cw = W / zoom
    ch = H / zoom
    x0 = max(0.0, min(W - cw, focus_x - cw * 0.5))
    y0 = max(0.0, min(H - ch, focus_y - ch * 0.5))
    im = Image.fromarray(frame)
    cropped = im.crop((x0, y0, x0 + cw, y0 + ch))
    # BILINEAR 在 60fps 视频运镜中边缘平滑无振铃且渲染提速 ~2.5x
    resized = cropped.resize((W, H), Image.Resampling.BILINEAR)
    return np.array(resized, dtype=np.uint8, copy=True)


def build_left_scrim_mask(width: int = 860, max_alpha: float = 0.56) -> np.ndarray:
    """构建左上角极简柔光暗幕掩码，让极客白字在亮色桌面壁纸上极度锐利而不压暗主角。"""
    xs = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    ys = np.linspace(0.0, 1.0, 420, dtype=np.float32)[:, None]
    # 左上角平滑二维指数过渡
    gx = (1.0 - xs) ** 2.1
    gy = (1.0 - ys) ** 1.65
    m = (gx * gy * max_alpha).astype(np.float32)
    return m[..., None]


LEFT_SCRIM = build_left_scrim_mask()
SCRIM_COLOR = np.array([10.0, 15.0, 24.0], dtype=np.float32)


def apply_left_scrim(frame: np.ndarray, strength: float = 1.0) -> np.ndarray:
    if strength <= 0.001:
        return frame
    sh, sw = LEFT_SCRIM.shape[:2]
    out = frame.copy()
    a = LEFT_SCRIM * strength
    roi = out[:sh, :sw].astype(np.float32)
    out[:sh, :sw] = np.clip(roi * (1.0 - a) + SCRIM_COLOR * a, 0, 255).astype(np.uint8)
    return out


def composite_rgba_roi(
    dst: np.ndarray,
    src_rgba: np.ndarray,
    x: int,
    y: int,
    opacity: float = 1.0,
) -> None:
    """原地将 RGBA 图像叠加到 dst (RGB uint8) 的 (x, y) 位置，支持局部越界裁切。"""
    if opacity <= 0.001:
        return
    sh, sw = src_rgba.shape[:2]
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(W, x + sw)
    y1 = min(H, y + sh)
    if x0 >= x1 or y0 >= y1:
        return
    sx0, sy0 = x0 - x, y0 - y
    sx1, sy1 = sx0 + (x1 - x0), sy0 + (y1 - y0)
    sub = src_rgba[sy0:sy1, sx0:sx1]
    a = (sub[..., 3:4].astype(np.float32) / 255.0) * opacity
    rgb = sub[..., :3].astype(np.float32)
    roi = dst[y0:y1, x0:x1].astype(np.float32)
    dst[y0:y1, x0:x1] = np.clip(roi * (1.0 - a) + rgb * a, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# 极客作品集风 HUD 角标与精致字卡绘制
# ---------------------------------------------------------------------------
def render_hud_badge(
    index_tag: str,
    title_en: str,
    subtitle_zh: str,
    accent: Tuple[int, int, int],
    clock_tag: Optional[str] = None,
) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """
    渲染与 3×3 九宫格、右上角胶囊完全统一视觉语言的深空磨砂玻璃极客角标，
    宽度随文字自适应紧凑包裹，在任意亮色桌面壁纸上都具备刀锋级清晰度。
    """
    f_idx = load_font(F_MONO_BOLD, 17)
    f_title = load_font(F_SANS_BOLD, 34)
    f_sub = load_font(F_ZH_REG, 20)

    # 先测量三行文本宽度，精准自适应卡片尺寸
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    w_idx = dummy.textlength(index_tag, font=f_idx)
    w_title = dummy.textlength(title_en, font=f_title)
    w_sub = dummy.textlength(subtitle_zh, font=f_sub)
    content_w = int(math.ceil(max(w_idx, w_title, w_sub)))
    bw = max(360, min(680, content_w + 56))
    bh = 122

    im = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # 深空石墨磨砂玻璃底卡 + 极细强调色描边
    d.rounded_rectangle(
        [1, 1, bw - 2, bh - 2],
        radius=18,
        fill=(12, 16, 26, 214),
        outline=(*accent, 155),
        width=2,
    )
    # 左侧 4px 强调色精致标尺条
    d.rounded_rectangle([14, 18, 18, bh - 18], radius=2, fill=(*accent, 245))

    # 顶部索引行
    d.text((32, 14), index_tag, font=f_idx, fill=(*accent, 248))
    # 极细分隔线
    d.line([(32, 38), (bw - 24, 38)], fill=(255, 255, 255, 42), width=1)
    # 主标题
    d.text((32, 43), title_en, font=f_title, fill=(*C_WHITE, 252))
    # 克制中文副标
    d.text((32, 86), subtitle_zh, font=f_sub, fill=(214, 224, 238, 238))

    clock_arr = None
    if clock_tag:
        f_clk = load_font(F_MONO_BOLD, 20)
        cw = max(230, int(math.ceil(dummy.textlength(clock_tag, font=f_clk))) + 68)
        ch = 50
        cim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        cd = ImageDraw.Draw(cim)
        cd.rounded_rectangle(
            [1, 1, cw - 2, ch - 2],
            radius=25,
            fill=(12, 16, 26, 214),
            outline=(*accent, 165),
            width=2,
        )
        cd.ellipse([18, 19, 30, 31], fill=(*accent, 255))
        cd.text((42, 13), clock_tag, font=f_clk, fill=(*C_WHITE, 250))
        clock_arr = np.asarray(cim)

    return np.asarray(im), clock_arr


def draw_bottom_pulse_bar(frame: np.ndarray, t_sec: float, rms_val: float, accent: Tuple[int, int, int]) -> None:
    """在屏幕最底缘绘制 3px 极简进度条 + 随音乐微微呼吸的细光点，极度克制高级。"""
    progress = clamp01(t_sec / T_TOTAL)
    px = int(progress * W)
    # 底层极细灰轨 (y=1195..1199)
    frame[1196:1200, :, :] = (frame[1196:1200, :, :].astype(np.float32) * 0.45 + 16.0).astype(np.uint8)
    if px > 0:
        glow = 0.72 + 0.28 * rms_val
        col = np.array([min(255, int(c * glow)) for c in accent], dtype=np.uint8)
        frame[1196:1200, :px, :] = col
        # 前端 18px 微亮光头
        hx0 = max(0, px - 18)
        frame[1195:1200, hx0:min(W, px + 2), :] = np.array([235, 252, 250], dtype=np.uint8)


def make_studio_backdrop(accent: Tuple[int, int, int], secondary: Tuple[int, int, int]) -> np.ndarray:
    """构建 Apple Keynote 级深空石墨径向微光演播室底图（预计算 1 次即可）。"""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    nx = (xx - W * 0.5) / (W * 0.5)
    ny = (yy - H * 0.5) / (H * 0.5)

    # 柔和双源散射光晕
    g1 = np.exp(-((nx + 0.35) ** 2 * 1.6 + (ny + 0.25) ** 2 * 2.2))
    g2 = np.exp(-((nx - 0.38) ** 2 * 1.7 + (ny - 0.30) ** 2 * 2.2))

    base = np.zeros((H, W, 3), dtype=np.float32)
    base[..., 0] = C_BG[0] + g1 * accent[0] * 0.14 + g2 * secondary[0] * 0.13
    base[..., 1] = C_BG[1] + g1 * accent[1] * 0.14 + g2 * secondary[1] * 0.13
    base[..., 2] = C_BG[2] + g1 * accent[2] * 0.14 + g2 * secondary[2] * 0.13

    # 极淡建筑网格参考线（增加极客精密工程质感）
    grid_step = 80
    base[::grid_step, :, :] += 4.5
    base[:, ::grid_step, :] += 4.5
    return np.clip(base, 0, 255).astype(np.uint8)


def draw_spectrum_ribbon(
    frame: np.ndarray,
    bands: np.ndarray,
    accent: Tuple[int, int, int],
    cx: int,
    base_y: int,
    bar_w: int = 8,
    gap: int = 8,
    max_h: int = 44,
) -> None:
    """在演播室卡片下方绘制 24 柱对称极简频谱细条。"""
    n = len(bands)
    total_w = n * bar_w + (n - 1) * gap
    x0 = cx - total_w // 2
    col = np.array(accent, dtype=np.float32)
    for i, val in enumerate(bands):
        bh = max(3, int(val * max_h))
        bx = x0 + i * (bar_w + gap)
        by0 = base_y - bh
        by1 = base_y
        if 0 <= bx and bx + bar_w <= W and 0 <= by0 < by1 <= H:
            a = 0.35 + 0.55 * float(val)
            roi = frame[by0:by1, bx:bx + bar_w].astype(np.float32)
            frame[by0:by1, bx:bx + bar_w] = np.clip(roi * (1.0 - a) + col * a, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# 片头 Title Card & 蓄力 Break Card & 落款 Outro Card
# ---------------------------------------------------------------------------
def render_intro_frame(
    t_sec: float,
    backdrop: np.ndarray,
    bands: np.ndarray,
    rms_val: float,
    preview_desktop: np.ndarray,
) -> np.ndarray:
    """0.00s – 5.37s 极客作品集片头，踩 5.37s 重鼓点丝滑展开真实桌面。"""
    frame = backdrop.copy()
    p = clamp01(t_sec / T_INTRO_END)

    # 极简实时频谱
    draw_spectrum_ribbon(frame, bands, C_MINT, W // 2, 835, bar_w=6, gap=10, max_h=38)

    im = Image.fromarray(frame)
    d = ImageDraw.Draw(im, "RGBA")

    f_eyebrow = load_font(F_MONO_BOLD, 22)
    f_hero = load_font(F_SANS_BOLD, 108)
    f_sub_zh = load_font(F_ZH_LIGHT, 30)
    f_spec = load_font(F_MONO, 19)

    # 分段优雅显现（节奏呼应前奏 3 小节）
    a1 = ease_out_cubic(clamp01((t_sec - 0.18) / 0.65))
    a2 = ease_out_cubic(clamp01((t_sec - 0.72) / 0.85))
    a3 = ease_out_cubic(clamp01((t_sec - 1.55) / 0.85))
    a4 = ease_out_cubic(clamp01((t_sec - 2.45) / 0.80))

    # 尾段 0.32s 微缩收束准备炸开进桌面
    out_p = clamp01((t_sec - (T_INTRO_END - 0.34)) / 0.34)
    fade_out = 1.0 - ease_in_out_cubic(out_p)

    # 顶部细角标
    eyebrow = "PROJECT SHOWCASE  //  BUILD 2026"
    ew = d.textlength(eyebrow, font=f_eyebrow)
    y_off1 = int((1.0 - a1) * 16)
    d.text(((W - ew) / 2, 378 + y_off1), eyebrow, font=f_eyebrow, fill=(*C_MINT, int(235 * a1 * fade_out)))

    # 主标 MIKUDESKTOP（轻盈字距）
    hero = "MIKUDESKTOP"
    hw = d.textlength(hero, font=f_hero)
    y_off2 = int((1.0 - a2) * 26)
    d.text(((W - hw) / 2, 422 + y_off2), hero, font=f_hero, fill=(*C_WHITE, int(252 * a2 * fade_out)))

    # 中央极细薄荷青呼吸装饰线
    line_half = int(260 * a2 * (0.94 + 0.08 * beat_pulse(t_sec)))
    if line_half > 2:
        d.line([(W // 2 - line_half, 572), (W // 2 + line_half, 572)], fill=(*C_MINT, int(190 * a2 * fade_out)), width=2)

    # 克制中文定位语
    sub = "全天候桌面伴侣 · 实时物理骨骼与 4K 24fps 居家生态"
    sw = d.textlength(sub, font=f_sub_zh)
    y_off3 = int((1.0 - a3) * 18)
    d.text(((W - sw) / 2, 600 + y_off3), sub, font=f_sub_zh, fill=(224, 234, 246, int(235 * a3 * fade_out)))

    # 底部技术栈标签
    spec = "PYTHON  ·  PYSIDE6  ·  LAYERED 2D RIG  ·  4K 24FPS  ·  LIVE AUDIO SYNC"
    spw = d.textlength(spec, font=f_spec)
    d.text(((W - spw) / 2, 678), spec, font=f_spec, fill=(*C_MUTED, int(210 * a4 * fade_out)))

    # 四角极客摄影取景细线
    corner_a = int(120 * a1 * fade_out)
    c_col = (*C_MINT, corner_a)
    m, L = 58, 28
    for (cx0, cy0, dx, dy) in [
        (m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)
    ]:
        d.line([(cx0, cy0), (cx0 + dx * L, cy0)], fill=c_col, width=2)
        d.line([(cx0, cy0), (cx0, cy0 + dy * L)], fill=c_col, width=2)

    out = np.asarray(im)

    # 最后 0.24s 快速叠化拉亮至纯净桌面全景（正好踩在 5.37s 重鼓点完全展开！）
    if out_p > 0.25:
        blend = ease_in_out_cubic((out_p - 0.25) / 0.75)
        out = np.clip(out.astype(np.float32) * (1.0 - blend) + preview_desktop.astype(np.float32) * blend, 0, 255).astype(np.uint8)

    return out


def render_outro_frame(
    local_t: float,
    dur: float,
    backdrop: np.ndarray,
    last_desktop: np.ndarray,
    bands: np.ndarray,
) -> np.ndarray:
    """最后 2.40s 极简工作室落款卡片。"""
    # 前 0.48s 从完整桌面柔滑溶入深空工作室底图
    fade_in_bg = ease_in_out_cubic(clamp01(local_t / 0.48))
    base = np.clip(
        last_desktop.astype(np.float32) * (1.0 - fade_in_bg) + backdrop.astype(np.float32) * fade_in_bg,
        0, 255
    ).astype(np.uint8)

    # 尾端 0.75s 渐暗落黑
    fade_end = 1.0 - ease_in_out_cubic(clamp01((local_t - (dur - 0.75)) / 0.75))
    text_a = ease_out_cubic(clamp01((local_t - 0.22) / 0.55)) * fade_end

    if text_a > 0.01:
        draw_spectrum_ribbon(base, bands * fade_end, C_MINT, W // 2, 800, bar_w=6, gap=10, max_h=30)
        im = Image.fromarray(base)
        d = ImageDraw.Draw(im, "RGBA")
        f_hero = load_font(F_SANS_BOLD, 84)
        f_tag = load_font(F_SANS_LIGHT, 28)
        f_zh = load_font(F_ZH_LIGHT, 24)
        f_mono = load_font(F_MONO, 18)

        hero = "MIKUDESKTOP"
        hw = d.textlength(hero, font=f_hero)
        d.text(((W - hw) / 2, 435), hero, font=f_hero, fill=(*C_WHITE, int(250 * text_a)))

        d.line([(W // 2 - 180, 550), (W // 2 + 180, 550)], fill=(*C_MINT, int(195 * text_a)), width=2)

        tag = "Every Hour, Alive on Your Desktop."
        tw = d.textlength(tag, font=f_tag)
        d.text(((W - tw) / 2, 578), tag, font=f_tag, fill=(225, 236, 248, int(235 * text_a)))

        zh = "Python · PySide6 · 分层 2D 骨骼 · 4K 24fps 动画管线 · 原生音频联动"
        zw = d.textlength(zh, font=f_zh)
        d.text(((W - zw) / 2, 636), zh, font=f_zh, fill=(*C_MUTED, int(210 * text_a)))

        foot = "PERSONAL ENGINEERING SHOWCASE  //  39"
        fw = d.textlength(foot, font=f_mono)
        d.text(((W - fw) / 2, 700), foot, font=f_mono, fill=(*C_MINT, int(210 * text_a)))
        base = np.asarray(im)

    if fade_end < 0.999:
        base = np.clip(base.astype(np.float32) * (0.15 + 0.85 * fade_end) * fade_end, 0, 255).astype(np.uint8)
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
    """预加载 9 套真实 4K→1024px 透明 24fps clip.zip，高速合成 3×3 齐舞矩阵。"""

    def __init__(self, backdrop: np.ndarray):
        self.backdrop = backdrop
        self.card_w = 476
        self.card_h = 292
        self.gap_x = 28
        self.gap_y = 22
        self.sprite_size = 264  # 从 1024×1024 超采样缩小，发丝级锐度！

        self.grid_w = 3 * self.card_w + 2 * self.gap_x
        self.grid_h = 3 * self.card_h + 2 * self.gap_y
        self.grid_x0 = (W - self.grid_w) // 2
        self.grid_y0 = 136

        # 预渲染静态玻璃卡片底座模板 + 每张卡片的标签叠加层
        self.card_base = self._make_card_base(highlight=False)
        self.card_base_hi = self._make_card_base(highlight=True)
        self.card_labels: List[np.ndarray] = []
        self.header_rgba = self._make_header_overlay()

        # 多线程并行解码 9 套动作的全部 24fps 帧（WebP C 解码释放 GIL，速度提升 ~6x）
        print("[Matrix] 正在并行解码 9 套 4K 24fps 居家睡衣透明动画包...", flush=True)
        t0 = time.time()
        for _, num, en, zh in PAJAMA_MATRIX_SPEC:
            self.card_labels.append(self._make_card_label(num, en, zh))

        def _decode_one(spec_item: Tuple[str, str, str, str]) -> List[np.ndarray]:
            folder, num, _, _ = spec_item
            zp = os.path.join(ASSETS_PAJAMA_DIR, folder, "clip.zip")
            frames: List[np.ndarray] = []
            with zipfile.ZipFile(zp, "r") as zf:
                names = sorted(n for n in zf.namelist() if n.endswith(".webp"))
                for n in names:
                    with zf.open(n) as f:
                        im = Image.open(io.BytesIO(f.read())).convert("RGBA")
                        im = im.resize((self.sprite_size, self.sprite_size), Image.Resampling.LANCZOS)
                        frames.append(np.asarray(im))
            return frames

        with ThreadPoolExecutor(max_workers=9) as pool:
            self.clips = list(pool.map(_decode_one, PAJAMA_MATRIX_SPEC))
        for (folder, num, _, _), frs in zip(PAJAMA_MATRIX_SPEC, self.clips):
            print(f"  - {num} {folder}: {len(frs)} 帧就绪", flush=True)
        print(f"[Matrix] 全部 9 套动画并行解码完毕，耗时 {time.time() - t0:.1f}s", flush=True)

        # 单独缓存 Break 屏息字卡的较大中央角色 (360x360)
        self.break_center_clip: List[np.ndarray] = []
        zp_sing = os.path.join(ASSETS_PAJAMA_DIR, "singing", "clip.zip")
        with zipfile.ZipFile(zp_sing, "r") as zf:
            names = sorted(n for n in zf.namelist() if n.endswith(".webp"))[:60]
            for n in names:
                with zf.open(n) as f:
                    im = Image.open(io.BytesIO(f.read())).convert("RGBA")
                    im = im.resize((350, 350), Image.Resampling.LANCZOS)
                    self.break_center_clip.append(np.asarray(im))

    def _make_card_base(self, highlight: bool) -> np.ndarray:
        cw, ch = self.card_w, self.card_h
        im = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        fill = (24, 27, 44, 212) if not highlight else (34, 34, 62, 232)
        outline = (165, 148, 245, 95) if not highlight else (92, 232, 220, 215)
        ow = 2 if not highlight else 3
        d.rounded_rectangle([1, 1, cw - 2, ch - 2], radius=20, fill=fill, outline=outline, width=ow)
        # 卡片内部柔和底座光斑（让角色立体不飘）
        glow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        cx = cw // 2 + 44
        cy = ch // 2 + 10
        g_col = (145, 125, 245, 42) if not highlight else (82, 229, 214, 56)
        gd.ellipse([cx - 120, cy - 105, cx + 120, cy + 105], fill=g_col)
        glow = glow.filter(ImageFilter.GaussianBlur(radius=28))
        im = Image.alpha_composite(im, glow)
        return np.asarray(im)

    def _make_card_label(self, num: str, en: str, zh: str) -> np.ndarray:
        cw, ch = self.card_w, self.card_h
        im = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        f_num = load_font(F_MONO_BOLD, 16)
        f_en = load_font(F_SANS_BOLD, 21)
        f_zh = load_font(F_ZH_REG, 17)
        # 左侧竖排精炼技术名片，右侧大空间给 4K 角色展示
        d.text((24, 22), f"ACT.{num}", font=f_num, fill=(*C_MINT, 220))
        d.line([(24, 46), (86, 46)], fill=(172, 146, 248, 130), width=2)
        d.text((24, 198), en, font=f_en, fill=(*C_WHITE, 245))
        d.text((24, 230), zh, font=f_zh, fill=(*C_MUTED, 225))
        # 右上角微型 24FPS 状态灯
        d.ellipse([cw - 34, 22, cw - 24, 32], fill=(*C_LAVENDER, 215))
        return np.asarray(im)

    def _make_header_overlay(self) -> np.ndarray:
        im = Image.new("RGBA", (W, 124), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        f_tag = load_font(F_MONO_BOLD, 19)
        f_title = load_font(F_SANS_BOLD, 34)
        f_meta = load_font(F_MONO, 18)

        d.text((self.grid_x0, 34), "04 // PAJAMA MOTION MATRIX", font=f_tag, fill=(*C_LAVENDER, 245))
        d.text((self.grid_x0, 62), "9 REAL-TIME 4K → 1024PX ALPHA CLIPS", font=f_title, fill=(*C_WHITE, 248))

        right_txt = "24FPS LOOP · ZERO FLICKER · LIVE COMPOSITE"
        rw = d.textlength(right_txt, font=f_meta)
        d.text((self.grid_x0 + self.grid_w - rw, 74), right_txt, font=f_meta, fill=(*C_MINT, 225))
        d.line([(self.grid_x0, 112), (self.grid_x0 + self.grid_w, 112)], fill=(255, 255, 255, 42), width=1)
        return np.asarray(im)

    def render_break_frame(self, local_t: float, dur: float, bands: np.ndarray, t_sec: float) -> np.ndarray:
        """44.81s – 46.53s 音乐骤降蓄力屏息 Break 字卡：居中点亮 1 格 4K 睡衣 Miku。"""
        frame = self.backdrop.copy()
        a_in = ease_out_cubic(clamp01(local_t / 0.35))

        # 实时小频谱
        draw_spectrum_ribbon(frame, bands, C_LAVENDER, W // 2, 1020, bar_w=7, gap=10, max_h=40)

        # 居中大圆角玻璃卡
        cw, ch = 760, 440
        cx0, cy0 = (W - cw) // 2, (H - ch) // 2 - 20
        im = Image.fromarray(frame)
        d = ImageDraw.Draw(im, "RGBA")

        pulse = beat_pulse(t_sec, sharpness=4.5)
        border_a = int((140 + 100 * pulse) * a_in)
        d.rounded_rectangle(
            [cx0, cy0, cx0 + cw, cy0 + ch],
            radius=28,
            fill=(24, 24, 44, int(225 * a_in)),
            outline=(*C_LAVENDER, border_a),
            width=3,
        )

        f_kicker = load_font(F_MONO_BOLD, 21)
        f_big = load_font(F_SANS_BOLD, 66)
        f_zh = load_font(F_ZH_REG, 24)
        f_sub = load_font(F_MONO, 18)

        d.text((cx0 + 52, cy0 + 68), "PIPELINE // 4K UPSCALED", font=f_kicker, fill=(*C_MINT, int(240 * a_in)))
        d.text((cx0 + 52, cy0 + 112), "9 ACTIONS", font=f_big, fill=(*C_WHITE, int(252 * a_in)))
        d.text((cx0 + 52, cy0 + 206), "居家睡衣全套 24fps 透明动画", font=f_zh, fill=(224, 232, 245, int(235 * a_in)))
        d.text((cx0 + 52, cy0 + 258), "1024 × 1024 RGBA  ·  ZERO HALO", font=f_sub, fill=(*C_MUTED, int(210 * a_in)))
        # 蓄力进度细条（恰好填满到 46.53s 副歌 Drop 炸开！）
        bar_w = int(320 * clamp01(local_t / dur))
        d.rounded_rectangle([cx0 + 52, cy0 + 340, cx0 + 372, cy0 + 346], radius=3, fill=(255, 255, 255, 36))
        if bar_w > 2:
            d.rounded_rectangle([cx0 + 52, cy0 + 340, cx0 + 52 + bar_w, cy0 + 346], radius=3, fill=(*C_MINT, 240))

        out = np.array(im, dtype=np.uint8, copy=True)
        # 右侧叠加 350×350 实时歌唱睡衣 Miku
        c_idx = int(local_t * 24.0) % len(self.break_center_clip)
        composite_rgba_roi(out, self.break_center_clip[c_idx], cx0 + 388, cy0 + 46, opacity=a_in)
        return out

    def render_matrix_frame(
        self,
        local_t: float,
        dur: float,
        t_sec: float,
        bands: np.ndarray,
        next_desktop_preview: np.ndarray,
    ) -> np.ndarray:
        """
        46.53s – 56.82s 3×3 九宫格 4K 24fps 全员齐舞！
        - 0.00..0.43s (1 beat): 中心 + 十字 5 格弹入；
        - 0.43..0.86s (1 beat): 四角 4 格弹入，9 格全阵集结；
        - 0.86..9.10s: 全员 24fps 流畅齐舞 + 踩节拍轮换高亮聚焦框 + 呼吸微弹；
        - 9.10..10.29s: 丝滑聚焦淡切回真实桌面右下舞台，无缝衔接 QQ 音乐联动！
        """
        frame = self.backdrop.copy()
        composite_rgba_roi(frame, self.header_rgba, 0, 0, opacity=1.0)

        # 底部 24 柱实时音乐频谱（放在九宫格下方留白）
        draw_spectrum_ribbon(frame, bands, C_MINT, W // 2, 1148, bar_w=10, gap=14, max_h=44)

        # 阶梯点亮时间表（按索引 0..8）
        # 4=中心最先亮，1/3/5/7 十字第 1 拍亮，0/2/6/8 四角第 2 拍亮
        appear_times = [
            BEAT * 1.0, BEAT * 0.25, BEAT * 1.0,
            BEAT * 0.25, 0.0,        BEAT * 0.25,
            BEAT * 1.0, BEAT * 0.25, BEAT * 1.0,
        ]

        # 每 2 拍依次轮换一格高亮扫描框（更有律动感）
        active_cell = int(local_t / (BEAT * 2.0)) % 9
        pulse = beat_pulse(t_sec, sharpness=6.5)

        for idx in range(9):
            r, c = divmod(idx, 3)
            delay = appear_times[idx]
            prog = clamp01((local_t - delay) / 0.24)
            if prog <= 0.001:
                continue
            ease = ease_out_quint(prog)

            x = self.grid_x0 + c * (self.card_w + self.gap_x)
            y = self.grid_y0 + r * (self.card_h + self.gap_y) + int((1.0 - ease) * 34)

            is_hi = (idx == active_cell) and (local_t >= BEAT * 1.2)
            base_card = self.card_base_hi if is_hi else self.card_base
            composite_rgba_roi(frame, base_card, x, y, opacity=ease)
            composite_rgba_roi(frame, self.card_labels[idx], x, y, opacity=ease)

            # 24fps 实时取帧（加错相位偏移让 9 个动作彼此自然错落、更加生动！）
            clip = self.clips[idx]
            fi = int((local_t + idx * 0.37) * 24.0) % len(clip)
            sprite = clip[fi]
            # 角色居中偏右放置，与左侧极简名片零遮挡
            sx = x + self.card_w - self.sprite_size - 20
            sy = y + (self.card_h - self.sprite_size) // 2 + 4
            # 高亮格随重拍极轻微微弹跳 3px
            if is_hi:
                sy -= int(round(pulse * 5.0))
            composite_rgba_roi(frame, sprite, sx, sy, opacity=ease)

        # 整体强拍极轻呼吸缩放（1.000 .. 1.012，高级不晕）
        if local_t >= BEAT * 1.2 and local_t < dur - 0.9:
            s = 1.0 + 0.011 * pulse
            if s > 1.001:
                frame = crop_zoom(frame, s, W * 0.5, H * 0.5)

        # 结尾 0.95s 聚焦到「05 SINGING」顺滑过渡回真实桌面右下舞台
        tail = local_t - (dur - 0.95)
        if tail > 0.0:
            tp = ease_in_out_cubic(clamp01(tail / 0.95))
            # 先微放大九宫格同时溶出真实桌面
            zoomed_m = crop_zoom(frame, 1.0 + 0.35 * tp, W * 0.5, H * 0.5)
            frame = np.clip(
                zoomed_m.astype(np.float32) * (1.0 - tp) + next_desktop_preview.astype(np.float32) * tp,
                0, 255
            ).astype(np.uint8)

        return frame


# ---------------------------------------------------------------------------
# 分镜镜头表定义
# ---------------------------------------------------------------------------
@dataclass
class Shot:
    name: str
    t_start: float
    t_end: float
    src_start: float
    zoom_start: float
    zoom_end: float
    fx_start: float
    fy_start: float
    fx_end: float
    fy_end: float
    index_tag: str
    title_en: str
    subtitle_zh: str
    accent: Tuple[int, int, int]
    clock_tag: Optional[str] = None
    patch_clean: bool = False          # 全景/中景需无痕消除左下旧白条与右上旧徽章
    flash_in: float = 0.0              # 入场柔和白/强调色光闪强度（用于换装跨点）
    use_scrim: bool = False            # 改用深空磨砂玻璃卡片后，无需暗幕压暗画面
    pip_dj: bool = False               # 左下浮现真实 4K 24fps DJ 搓盘联动模式小窗


def build_shots() -> List[Shot]:
    """构建全片 18 个实拍级镜头（全部精准对齐 139.95 BPM 节拍表）。"""
    # 桌宠常驻中心大约 (1565, 835)；配合 1.9x 推镜把主角放在右侧黄金三分线，左上极简留白给标题！
    # 注：zoom=1.92 -> cw=1000, ch=625 -> focus_x=1420 使 x 落在 [920..1920]，主角(1565)位于屏幕 x=1238 (64.5% 黄金右三分！)
    return [
        # 01: 桌面全景拉亮 + 缓动推镜（花间汉服打招呼 & 摸头）
        Shot(
            "S01_pan_greet", T_INTRO_END, T_S01_END, src_start=2.10,
            zoom_start=1.00, zoom_end=1.42, fx_start=960, fy_start=600, fx_end=1320, fy_end=760,
            index_tag="01 // LAYERED 2D RIG",
            title_en="HANFU LIVING DESKTOP",
            subtitle_zh="花间汉服 · 分层 2D 骨骼与自然呼吸",
            accent=C_MINT, clock_tag="14:00 · HANFU", patch_clean=True,
        ),
        # 02: 拎起悬空物理弹簧双马尾甩动
        Shot(
            "S02_physics_drag", T_S01_END, T_S02_END, src_start=8.65,
            zoom_start=1.88, zoom_end=1.96, fx_start=1400, fy_start=760, fx_end=1410, fy_end=750,
            index_tag="01 // SPRING PHYSICS",
            title_en="REAL-TIME INERTIA",
            subtitle_zh="拎起悬空 · 实时双马尾弹簧物理",
            accent=C_MINT, clock_tag="14:00 · PHYSICS",
        ),
        # 03: 投喂草莓糖
        Shot(
            "S03_feed_candy", T_S02_END, T_S03_END, src_start=12.00,
            zoom_start=1.95, zoom_end=2.04, fx_start=1415, fy_start=795, fx_end=1425, fy_end=795,
            index_tag="01 // INTERACTION",
            title_en="EXPRESSIVE FEEDBACK",
            subtitle_zh="投喂草莓糖 · 细腻表情与气泡回应",
            accent=C_MINT, clock_tag="14:00 · INTERACT",
        ),
        # 04: 滑行坐任务栏晃脚（带出底部定制 Miku 图标任务栏！）
        Shot(
            "S04_taskbar_sit", T_S03_END, T_S04_END, src_start=16.60,
            zoom_start=1.78, zoom_end=1.88, fx_start=1280, fy_start=930, fx_end=1280, fy_end=935,
            index_tag="01 // TASKBAR DOCK",
            title_en="DOCKED ON TASKBAR",
            subtitle_zh="自由滑行 · 吸附任务栏边缘轻晃双脚",
            accent=C_MINT, clock_tag="14:00 · DOCKING", patch_clean=True,
        ),
        # 05: 雨天原地撑青竹油纸伞
        Shot(
            "S05_weather_rain", T_S04_END, T_S05_END, src_start=20.70,
            zoom_start=1.90, zoom_end=2.02, fx_start=1415, fy_start=800, fx_end=1425, fy_end=790,
            index_tag="02 // LIVE WEATHER",
            title_en="RAINY DAY UMBRELLA",
            subtitle_zh="实时天气感知 · 雨日撑起青竹油纸伞",
            accent=C_MINT, clock_tag="WEATHER · RAIN",
        ),
        # 06A: 35℃ 摇团扇（踩拍连切 1）
        Shot(
            "S06a_hot_fan", T_S05_END, T_S06A_END, src_start=24.45,
            zoom_start=1.96, zoom_end=2.04, fx_start=1420, fy_start=800, fx_end=1420, fy_end=800,
            index_tag="02 // SEASONS & FESTIVALS",
            title_en="THERMAL & FESTIVE",
            subtitle_zh="35℃ 轻摇团扇 · 温湿自适应动作",
            accent=C_MINT, clock_tag="35°C · SUMMER",
        ),
        # 06B: 中秋月兔限定（踩拍连切 2）
        Shot(
            "S06b_midautumn", T_S06A_END, T_S06B_END, src_start=27.40,
            zoom_start=1.96, zoom_end=2.04, fx_start=1420, fy_start=800, fx_end=1420, fy_end=800,
            index_tag="02 // SEASONS & FESTIVALS",
            title_en="MID-AUTUMN EDITION",
            subtitle_zh="中秋限定形态 · 玉兔花灯自动触发",
            accent=C_WARM, clock_tag="FESTIVAL · AUTUMN",
        ),
        # 06C: 圣诞限定装（踩拍连切 3）
        Shot(
            "S06c_christmas", T_S06B_END, T_S06C_END, src_start=29.45,
            zoom_start=1.96, zoom_end=2.04, fx_start=1420, fy_start=800, fx_end=1420, fy_end=800,
            index_tag="02 // SEASONS & FESTIVALS",
            title_en="CHRISTMAS EDITION",
            subtitle_zh="圣诞限定装扮 · 岁时节日自动切换",
            accent=C_WARM, clock_tag="FESTIVAL · XMAS",
        ),
        # 07: AI 伴聊窗口 + 双边气泡（中景完整框住白底对话面板与右侧主角，上方预留玻璃角标呼吸空隙）
        Shot(
            "S07_ai_chat", T_S06C_END, T_S07_END, src_start=34.00,
            zoom_start=1.42, zoom_end=1.49, fx_start=1235, fy_start=725, fx_end=1248, fy_end=725,
            index_tag="03 // AI COMPANION",
            title_en="NATIVE CHAT & MEMORY",
            subtitle_zh="原生 AI 伴聊面板 · 气泡回应与对话记忆",
            accent=C_MINT, clock_tag="16:30 · AI CHAT", patch_clean=True,
        ),
        # 08: 每日花笺「绣球 · 小吉」
        Shot(
            "S08_fortune", T_S07_END, T_S08_END, src_start=38.50,
            zoom_start=1.44, zoom_end=1.52, fx_start=1255, fy_start=730, fx_end=1268, fy_end=730,
            index_tag="03 // DAILY FORTUNE",
            title_en="BOTANICAL OMAMORI",
            subtitle_zh="每日花笺「绣球 · 小吉」· 桌面仪式感",
            accent=C_MINT, clock_tag="16:30 · FORTUNE", patch_clean=True,
        ),
        # 09: 番茄钟书桌 + 暖黄台灯 + 头顶极简条
        Shot(
            "S09_pomodoro", T_S08_END, T_S09_END, src_start=42.45,
            zoom_start=1.90, zoom_end=2.08, fx_start=1415, fy_start=795, fx_end=1430, fy_end=795,
            index_tag="03 // POMODORO DESK",
            title_en="WARM FOCUS STUDIO",
            subtitle_zh="暖黄台灯书桌 · 番茄钟专注陪读",
            accent=C_WARM, clock_tag="19:10 · FOCUS",
        ),
        # 10A: 19:59 准备晚间自动换装
        Shot(
            "S10a_pre_pajama", T_S09_END, T_S10A_END, src_start=49.00,
            zoom_start=1.88, zoom_end=1.96, fx_start=1415, fy_start=805, fx_end=1425, fy_end=805,
            index_tag="04 // SCHEDULED SKIN",
            title_en="DAY → NIGHT SHIFT",
            subtitle_zh="20:00 定时触达 · 自动切换居家模式",
            accent=C_LAVENDER, clock_tag="19:59 · SCHEDULE",
        ),
        # 10B: 20:00 踩重拍自动换装居家睡衣！
        Shot(
            "S10b_auto_pajama", T_S10A_END, T_S10B_END, src_start=51.00,
            zoom_start=2.06, zoom_end=1.94, fx_start=1430, fy_start=805, fx_end=1425, fy_end=805,
            index_tag="04 // 20:00 AUTO PAJAMA",
            title_en="PAJAMA MODE ACTIVE",
            subtitle_zh="20:00 – 24:00 居家睡衣 · 4K 24fps 引擎就绪",
            accent=C_LAVENDER, clock_tag="20:00 · PAJAMA", flash_in=0.55,
        ),
        # 11A-E: 第一波高能段 4K 睡衣 5 大动作精准踩拍连切（全部精确对齐源片真实动作区间）
        Shot(
            "S11a_eating", T_S10B_END, T_S11A_END, src_start=54.40,
            zoom_start=2.04, zoom_end=2.14, fx_start=1445, fy_start=825, fx_end=1450, fy_end=825,
            index_tag="04 // 4K 24FPS ACTION 01",
            title_en="MIDNIGHT SNACK",
            subtitle_zh="4K 超采样帧序列 · 干饭时间",
            accent=C_LAVENDER, clock_tag="20:00 · 24FPS",
        ),
        Shot(
            "S11b_pet_cat", T_S11A_END, T_S11B_END, src_start=57.40,
            zoom_start=2.06, zoom_end=2.15, fx_start=1445, fy_start=825, fx_end=1450, fy_end=825,
            index_tag="04 // 4K 24FPS ACTION 02",
            title_en="PETTING BLACK CAT",
            subtitle_zh="4K 超采样帧序列 · 怀抱撸黑猫",
            accent=C_LAVENDER, clock_tag="20:00 · 24FPS",
        ),
        Shot(
            "S11c_gaming", T_S11B_END, T_S11C_END, src_start=60.35,
            zoom_start=2.06, zoom_end=2.16, fx_start=1445, fy_start=835, fx_end=1450, fy_end=835,
            index_tag="04 // 4K 24FPS ACTION 03",
            title_en="COZY GAMING",
            subtitle_zh="4K 超采样帧序列 · 趴着打游戏",
            accent=C_LAVENDER, clock_tag="20:00 · 24FPS",
        ),
        Shot(
            "S11d_boxing", T_S11C_END, T_S11D_END, src_start=63.20,
            zoom_start=2.06, zoom_end=2.16, fx_start=1445, fy_start=825, fx_end=1455, fy_end=820,
            index_tag="04 // 4K 24FPS ACTION 04",
            title_en="SHADOW BOXING",
            subtitle_zh="4K 超采样帧序列 · 燃系打拳击",
            accent=C_LAVENDER, clock_tag="20:00 · 24FPS",
        ),
        Shot(
            "S11e_baseball", T_S11D_END, T_S11E_END, src_start=66.20,
            zoom_start=2.06, zoom_end=2.18, fx_start=1445, fy_start=825, fx_end=1455, fy_end=820,
            index_tag="04 // 4K 24FPS ACTION 05",
            title_en="HOME RUN SWING",
            subtitle_zh="4K 超采样帧序列 · 挥棒全垒打",
            accent=C_LAVENDER, clock_tag="20:00 · 24FPS",
        ),
        # （此处插入 BREAK 44.81–46.53s + CLIMAX 3×3 九宫格 46.53–56.82s）
        # 13: QQ 音乐联动 · 淡紫星月播放器 + 拿麦唱歌
        Shot(
            "S13_qq_sing", T_MATRIX_END, T_S13_END, src_start=75.80,
            zoom_start=2.00, zoom_end=2.10, fx_start=1430, fy_start=795, fx_end=1440, fy_end=795,
            index_tag="05 // LIVE AUDIO SYNC",
            title_en="QQ MUSIC MINI PLAYER",
            subtitle_zh="实时监听播放曲目 · 睡衣专属星月播放器 + 拿麦唱歌",
            accent=C_LAVENDER, clock_tag="21:30 · LIVE SYNC",
        ),
        # 14: 点击下一首真实切歌 → 同步刷新《PARTY ROCK ETERNITY》+ 左下实时展示 DJ 搓盘随机双模式！
        Shot(
            "S14_qq_dj", T_S13_END, T_S14_END, src_start=82.20,
            zoom_start=2.00, zoom_end=2.10, fx_start=1430, fy_start=795, fx_end=1440, fy_end=795,
            index_tag="05 // TRACK-TRIGGERED SYNC",
            title_en="SINGING  /  DJ MIX",
            subtitle_zh="切歌实时刷新曲目 · 自动随机切换唱歌或 DJ 搓盘",
            accent=C_MINT, clock_tag="21:30 · TRACK SYNC", flash_in=0.22, pip_dj=True,
        ),
        # 15: 00:00 青莲被窝安睡
        Shot(
            "S15_sleep", T_S14_END, T_S15_END, src_start=98.00,
            zoom_start=2.02, zoom_end=1.82, fx_start=1440, fy_start=835, fx_end=1395, fy_end=825,
            index_tag="06 // 00:00 – 08:00 SLEEP",
            title_en="MIDNIGHT REST MODE",
            subtitle_zh="零点自动钻进青莲被窝 · 静谧安睡陪伴",
            accent=C_NIGHT, clock_tag="00:00 · SLEEP",
        ),
        # 16: 08:00 晨光苏醒拉回完整纯净 Miku 桌面全景！
        Shot(
            "S16_wakeup", T_S15_END, T_S16_END, src_start=106.50,
            zoom_start=1.62, zoom_end=1.00, fx_start=1340, fy_start=775, fx_end=960, fy_end=600,
            index_tag="06 // 08:00 WAKE UP",
            title_en="BACK TO MORNING",
            subtitle_zh="晨光苏醒换回花间汉服 · 昼夜循行",
            accent=C_MINT, clock_tag="08:00 · MORNING", patch_clean=True,
        ),
    ]


# ---------------------------------------------------------------------------
# 主渲染管线：直推 ffmpeg 一步生成 60fps 影院级高码率 MP4
# ---------------------------------------------------------------------------
def main() -> None:
    global SRC_VIDEO, SRC_AUDIO_VIDEO, ASSETS_PAJAMA_DIR, OUT_VIDEO
    parser = argparse.ArgumentParser(description="MikuDesktop Showcase PV 60fps 精剪引擎")
    parser.add_argument("--src-video", default=SRC_VIDEO, help="主画面演示母带视频路径")
    parser.add_argument("--src-audio-video", default=SRC_AUDIO_VIDEO, help="音频与干净桌面参考视频路径")
    parser.add_argument("--assets-pajama-dir", default=ASSETS_PAJAMA_DIR, help="居家睡衣 4K 动作资源目录")
    parser.add_argument("--output", default=OUT_VIDEO, help="成品 MP4 输出路径")
    cli_args = parser.parse_args()
    SRC_VIDEO = str(Path(cli_args.src_video))
    SRC_AUDIO_VIDEO = str(Path(cli_args.src_audio_video))
    ASSETS_PAJAMA_DIR = str(Path(cli_args.assets_pajama_dir))
    OUT_VIDEO = str(Path(cli_args.output))

    t_all = time.time()
    print(f"=== MikuDesktop Showcase PV 60fps 精剪引擎启动 ===", flush=True)
    print(f"目标输出: {OUT_VIDEO}", flush=True)
    print(f"规格: {W}x{H} @ {FPS}fps, 总长 {T_TOTAL:.2f}s ({TOTAL_FRAMES} 帧), BPM={BPM:.2f}", flush=True)

    # 1. 提取音频能量与频谱
    print("[1/4] 提取《ミラーミラー》48kHz 原声频谱特征...", flush=True)
    rms, bands = extract_audio_features(SRC_AUDIO_VIDEO, TOTAL_FRAMES)

    # 2. 构建无痕桌面补丁器 & 演播室底图 & 九宫格 4K 动画预加载
    print("[2/4] 准备无痕补丁底图与 4K 24fps 九宫格矩阵引擎...", flush=True)
    clean_frame = grab_single_frame(SRC_AUDIO_VIDEO, 0.60)
    patcher = CleanPatcher(clean_frame)

    backdrop_mint = make_studio_backdrop(C_MINT, C_LAVENDER)
    backdrop_pajama = make_studio_backdrop(C_LAVENDER, C_MINT)
    matrix = PajamaMatrixRenderer(backdrop_pajama)

    # 预抓两帧衔接预览图：片头切入首帧 + 九宫格缩回 QQ 音乐首帧
    intro_target_desktop = patcher.apply(grab_single_frame(SRC_VIDEO, 2.10))
    qq_target_raw = grab_single_frame(SRC_VIDEO, 75.80)
    qq_target_preview = crop_zoom(qq_target_raw, 2.00, 1430, 795)

    shots = build_shots()

    # 3. 启动 ffmpeg 编码器进程（高画质 libx264 crf 16 + 48kHz 立体声原声 + 尾部 2.0s 柔和淡出）
    print("[3/4] 启动 60fps H.264 + AAC 48kHz 实时管线渲染...", flush=True)
    os.makedirs(os.path.dirname(OUT_VIDEO), exist_ok=True)
    ff_cmd = [
        "ffmpeg", "-y", "-v", "warning",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{W}x{H}", "-pix_fmt", "rgb24", "-r", str(FPS),
        "-i", "-",
        "-i", SRC_AUDIO_VIDEO,
        "-map", "0:v:0", "-map", "1:a:0",
        "-t", f"{T_TOTAL:.3f}",
        "-af", f"afade=t=out:st={T_TOTAL - 2.0:.3f}:d=2.0",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16",
        "-pix_fmt", "yuv420p", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
        "-movflags", "+faststart",
        OUT_VIDEO,
    ]
    enc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
    assert enc.stdin is not None

    def write_frame(arr: np.ndarray, fi: int, accent_bar: Tuple[int, int, int], show_bar: bool = True) -> None:
        if not arr.flags.writeable:
            arr = arr.copy()
        if show_bar:
            draw_bottom_pulse_bar(arr, fi / FPS, float(rms[min(fi, TOTAL_FRAMES - 1)]), accent_bar)
        enc.stdin.write(arr.tobytes())

    frame_idx = 0
    last_written_frame = intro_target_desktop

    # 预渲染 S14 左下角 DJ 模式联动小窗静态玻璃底座（与九宫格/HUD 视觉 100% 统一）
    def _make_dj_pip_base() -> np.ndarray:
        pw, ph = 474, 294
        im = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle(
            [1, 1, pw - 2, ph - 2],
            radius=20,
            fill=(14, 18, 30, 224),
            outline=(*C_MINT, 195),
            width=2,
        )
        glow = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse([pw - 260, 25, pw - 20, ph - 25], fill=(82, 229, 214, 48))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=24))
        im = Image.alpha_composite(im, glow)
        d = ImageDraw.Draw(im)
        f_tag = load_font(F_MONO_BOLD, 15)
        f_en = load_font(F_SANS_BOLD, 28)
        f_zh = load_font(F_ZH_REG, 18)
        f_sub = load_font(F_MONO, 14)
        d.rounded_rectangle([18, 22, 22, 68], radius=2, fill=(*C_MINT, 245))
        d.text((32, 22), "ALT MODE // 50%", font=f_tag, fill=(*C_MINT, 245))
        d.text((32, 46), "DJ MIX", font=f_en, fill=(*C_WHITE, 250))
        d.line([(20, 92), (186, 92)], fill=(255, 255, 255, 45), width=1)
        d.text((22, 114), "切歌随机触发", font=f_zh, fill=(224, 234, 246, 238))
        d.text((22, 144), "墨镜搓盘打碟", font=f_zh, fill=(*C_LAVENDER, 240))
        d.text((22, 242), "4K 24FPS LIVE", font=f_sub, fill=(*C_MUTED, 210))
        return np.asarray(im)

    dj_pip_base = _make_dj_pip_base()
    dj_clip_frames = matrix.clips[5]  # 直接复用已解码好的 4K 24fps DJ 透明动作帧

    def render_shot(shot: Shot) -> None:
        nonlocal frame_idx, last_written_frame
        f_start = frame_idx
        f_end = int(round(shot.t_end * FPS))
        n_frames = max(1, f_end - f_start)

        hud_rgba, clk_rgba = render_hud_badge(
            shot.index_tag, shot.title_en, shot.subtitle_zh, shot.accent, shot.clock_tag
        )
        reader = ClipReader(SRC_VIDEO, shot.src_start, n_frames)
        try:
            for i in range(n_frames):
                fi = f_start + i
                t_sec = fi / FPS
                u = i / max(1, n_frames - 1)
                eu = ease_in_out_cubic(u)

                raw = reader.next_frame()
                if shot.patch_clean:
                    raw = patcher.apply(raw)

                z = shot.zoom_start + (shot.zoom_end - shot.zoom_start) * eu
                fx = shot.fx_start + (shot.fx_end - shot.fx_start) * eu
                fy = shot.fy_start + (shot.fy_end - shot.fy_start) * eu
                fr = crop_zoom(raw, z, fx, fy)

                # 左上角磨砂玻璃极客角标（平滑滑入、柔和收束）
                t_local = i / FPS
                t_rem = (n_frames - 1 - i) / FPS
                a_hud = ease_out_cubic(clamp01(t_local / 0.28)) * clamp01(t_rem / 0.14)
                if shot.use_scrim:
                    fr = apply_left_scrim(fr, strength=0.92 * a_hud)
                slide_y = int((1.0 - ease_out_cubic(clamp01(t_local / 0.28))) * 14)
                composite_rgba_roi(fr, hud_rgba, 48, 40 + slide_y, opacity=a_hud)
                if clk_rgba is not None:
                    composite_rgba_roi(fr, clk_rgba, W - clk_rgba.shape[1] - 48, 40, opacity=a_hud)

                # S14 切歌瞬间在左下角优雅弹出真实 4K 24fps DJ 搓盘联动模式小窗
                if shot.pip_dj and t_local >= 1.05:
                    p_in = ease_out_quint(clamp01((t_local - 1.05) / 0.36))
                    p_out = clamp01(t_rem / 0.18)
                    a_pip = p_in * p_out
                    px = 48
                    py = 852 + int((1.0 - p_in) * 28)
                    composite_rgba_roi(fr, dj_pip_base, px, py, opacity=a_pip)
                    dj_idx = int((t_local - 1.05) * 24.0) % len(dj_clip_frames)
                    composite_rgba_roi(fr, dj_clip_frames[dj_idx], px + 474 - 264 - 16, py + 15, opacity=a_pip)

                # 跨点换装柔光微闪（克制 0.22s 快速回落）
                if shot.flash_in > 0.0 and t_local < 0.22:
                    fl = shot.flash_in * ((1.0 - t_local / 0.22) ** 2)
                    fr = np.clip(fr.astype(np.float32) * (1.0 - fl) + 255.0 * fl, 0, 255).astype(np.uint8)

                write_frame(fr, fi, shot.accent, show_bar=True)
                last_written_frame = fr
        finally:
            reader.close()
        frame_idx = f_end
        print(f"  [OK] {shot.name:18s} ({shot.t_start:5.2f}s -> {shot.t_end:5.2f}s, {n_frames:3d}f)", flush=True)

    try:
        # ---- Stage A: Intro (0.00s -> 5.37s) ----
        f_intro_end = int(round(T_INTRO_END * FPS))
        for fi in range(f_intro_end):
            t_sec = fi / FPS
            fr = render_intro_frame(t_sec, backdrop_mint, bands[fi], float(rms[fi]), intro_target_desktop)
            write_frame(fr, fi, C_MINT, show_bar=False)
            last_written_frame = fr
        frame_idx = f_intro_end
        print(f"  [OK] {'INTRO_TITLE':18s} ( 0.00s -> {T_INTRO_END:5.2f}s, {f_intro_end:3d}f)", flush=True)

        # ---- Stage B: Shots S01 .. S11e (5.37s -> 44.81s) ----
        pre_break_shots = [s for s in shots if s.t_end <= T_S11E_END + 0.01]
        for s in pre_break_shots:
            render_shot(s)

        # ---- Stage C: Break 蓄力字卡 (44.81s -> 46.53s) ----
        f_break_start = frame_idx
        f_break_end = int(round(T_BREAK_END * FPS))
        break_dur = (f_break_end - f_break_start) / FPS
        for fi in range(f_break_start, f_break_end):
            local_t = (fi - f_break_start) / FPS
            fr = matrix.render_break_frame(local_t, break_dur, bands[fi], fi / FPS)
            write_frame(fr, fi, C_LAVENDER, show_bar=True)
            last_written_frame = fr
        frame_idx = f_break_end
        print(f"  [OK] {'BREAK_BUILDUP':18s} ({T_S11E_END:5.2f}s -> {T_BREAK_END:5.2f}s, {f_break_end - f_break_start:3d}f)", flush=True)

        # ---- Stage D: 3×3 九宫格 4K 24fps 全员齐舞高潮 (46.53s -> 56.82s) ----
        f_mat_start = frame_idx
        f_mat_end = int(round(T_MATRIX_END * FPS))
        mat_dur = (f_mat_end - f_mat_start) / FPS
        for fi in range(f_mat_start, f_mat_end):
            local_t = (fi - f_mat_start) / FPS
            fr = matrix.render_matrix_frame(local_t, mat_dur, fi / FPS, bands[fi], qq_target_preview)
            write_frame(fr, fi, C_LAVENDER, show_bar=True)
            last_written_frame = fr
        frame_idx = f_mat_end
        print(f"  [OK] {'CLIMAX_3x3_MATRIX':18s} ({T_BREAK_END:5.2f}s -> {T_MATRIX_END:5.2f}s, {f_mat_end - f_mat_start:3d}f)", flush=True)

        # ---- Stage E: Shots S13 .. S16 (56.82s -> 71.40s) ----
        post_matrix_shots = [s for s in shots if s.t_start >= T_MATRIX_END - 0.01]
        for s in post_matrix_shots:
            render_shot(s)

        # ---- Stage F: Outro 极简工作室落款 (71.40s -> 73.80s) ----
        f_outro_start = frame_idx
        outro_dur = (TOTAL_FRAMES - f_outro_start) / FPS
        final_desktop_snapshot = last_written_frame.copy()
        for fi in range(f_outro_start, TOTAL_FRAMES):
            local_t = (fi - f_outro_start) / FPS
            fr = render_outro_frame(local_t, outro_dur, backdrop_mint, final_desktop_snapshot, bands[fi])
            write_frame(fr, fi, C_MINT, show_bar=False)
        frame_idx = TOTAL_FRAMES
        print(f"  [OK] {'OUTRO_STUDIO':18s} ({T_S16_END:5.2f}s -> {T_TOTAL:5.2f}s, {TOTAL_FRAMES - f_outro_start:3d}f)", flush=True)

    finally:
        enc.stdin.close()
        ret = enc.wait()
        if ret != 0:
            raise RuntimeError(f"ffmpeg 编码异常退出，退出码={ret}")

    size_mb = os.path.getsize(OUT_VIDEO) / (1024 * 1024)
    print(f"[4/4] 渲染大功告成！耗时 {time.time() - t_all:.1f}s，输出 {size_mb:.2f} MB -> {OUT_VIDEO}", flush=True)


if __name__ == "__main__":
    main()

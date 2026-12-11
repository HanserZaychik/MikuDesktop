"""纯标准库 30fps 真实声波口型包络提取与缓存引擎（零第三方依赖）。

面向 16-bit/8-bit PCM 语音数据，以每 1/30 秒窗口计算能量 RMS，经过：
1. 92 分位自适应归一化（防止单点爆音把整句口型压扁）；
2. 绝对底噪 + 动态相对门限双层 Noise Gate（换气与句间停顿严格归 0.0 真闭嘴）；
3. 非对称攻/释平滑（attack ~35ms 快速起音，release ~65ms 顺滑收口并干净归零）。
"""
from __future__ import annotations

from array import array
from collections import OrderedDict
from collections.abc import Callable, Sequence
from itertools import repeat
import math
from operator import add, lt, mul, xor
import os
from pathlib import Path
import struct
import sys
import threading

RMS_FPS = 30

_ABS_NOISE_FLOOR = 0.012
_MIN_REF_RMS = 0.04
_GATE_REL_RATIO = 0.09
_ATTACK_TAU_SEC = 0.035
_RELEASE_TAU_SEC = 0.060
_HARD_ZERO_FLOOR = 0.045
_MAX_SAMPLES_PER_BIN = 96

_VISEME_WINDOW_SAMPLES = 128
_VISEME_WIDTH_MIN = 0.76
_VISEME_WIDTH_MAX = 1.18
_VISEME_SILENCE_OPEN = 0.04
_VISEME_STRUCT_CACHE: dict[tuple[str, int], struct.Struct] = {}


def _extract_raw_rms_bins(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int,
    channels: int,
    sampwidth: int,
    fps: int,
) -> list[float]:
    """按 1/fps 秒窗口提取未归一化的 [0.0, 1.0] 原始 RMS 序列。"""
    if not pcm_bytes or sample_rate <= 0 or channels <= 0 or fps <= 0:
        return []
    if sampwidth not in (1, 2, 4):
        return []

    frame_bytes = channels * sampwidth
    total_frames = len(pcm_bytes) // frame_bytes
    if total_frames <= 0:
        return []

    aligned_len = total_frames * frame_bytes
    view = memoryview(pcm_bytes)[:aligned_len]

    if sampwidth == 2:
        samples = array("h")
        samples.frombytes(view)
        if sys.byteorder != "little":
            samples.byteswap()
        scale_inv = 1.0 / 32768.0
        bias = 0
    elif sampwidth == 1:
        samples = array("B")
        samples.frombytes(view)
        scale_inv = 1.0 / 128.0
        bias = 128
    else:
        samples = array("i")
        samples.frombytes(view)
        if sys.byteorder != "little":
            samples.byteswap()
        scale_inv = 1.0 / 2147483648.0
        bias = 0

    frames_per_bin = sample_rate / float(fps)
    bin_count = max(1, int(math.ceil(total_frames / frames_per_bin)))
    total_samples = total_frames * channels
    raw: list[float] = []

    for idx in range(bin_count):
        f0 = int(idx * frames_per_bin)
        f1 = int((idx + 1) * frames_per_bin)
        if f0 >= total_frames:
            break
        if f1 <= f0:
            f1 = f0 + 1
        if f1 > total_frames:
            f1 = total_frames

        s0 = f0 * channels
        s1 = min(total_samples, f1 * channels)
        span = s1 - s0
        if span <= 0:
            raw.append(0.0)
            continue

        stride = max(1, span // _MAX_SAMPLES_PER_BIN)
        # 避免偶数声道下偶步进只采到单一声道，确保单声道偏移音源也被准确拾取
        if channels > 1 and stride > 1 and (stride % channels) == 0:
            stride -= 1

        chunk = samples[s0:s1:stride]
        count = len(chunk)
        if count <= 0:
            raw.append(0.0)
            continue

        if bias == 0:
            acc = 0.0
            for val in chunk:
                acc += val * val
        else:
            acc = 0.0
            for val in chunk:
                centered = val - bias
                acc += centered * centered

        rms = math.sqrt(acc / count) * scale_inv
        raw.append(1.0 if rms > 1.0 else rms)

    return raw


def _normalize_and_smooth_rms(raw: Sequence[float], fps: int) -> tuple[float, ...]:
    """将原始 RMS 序列经 92 分位自适应归一化、双层 Noise Gate 与非对称平滑转换为口型张度包络。"""
    if not raw or fps <= 0:
        return ()

    peak = max(raw)
    if peak < _ABS_NOISE_FLOOR:
        return (0.0,) * len(raw)

    active = sorted(v for v in raw if v >= _ABS_NOISE_FLOOR)
    if not active:
        return (0.0,) * len(raw)

    # 92 分位参考能量防单点爆音把整句压扁
    p92_idx = int(0.92 * (len(active) - 1))
    ref = max(_MIN_REF_RMS, active[p92_idx])
    gate = max(_ABS_NOISE_FLOOR, ref * _GATE_REL_RATIO)
    denom = max(1e-6, ref - gate)

    dt = 1.0 / float(fps)
    alpha_attack = 1.0 - math.exp(-dt / _ATTACK_TAU_SEC)
    alpha_release = 1.0 - math.exp(-dt / _RELEASE_TAU_SEC)

    result: list[float] = []
    smoothed = 0.0

    for val in raw:
        if val <= gate:
            target = 0.0
        else:
            norm = (val - gate) / denom
            if norm > 1.0:
                norm = 1.0
            # 轻度动态压缩使正常音节清晰可见，同时保留重音与轻音层次
            target = norm ** 0.78

        if target >= smoothed:
            smoothed += (target - smoothed) * alpha_attack
        else:
            smoothed += (target - smoothed) * alpha_release
            if target == 0.0 and smoothed < _HARD_ZERO_FLOOR:
                smoothed = 0.0

        if smoothed <= 0.0:
            result.append(0.0)
        elif smoothed >= 1.0:
            result.append(1.0)
        else:
            result.append(round(smoothed, 4))

    return tuple(result)


def extract_rms_envelope(
    pcm_bytes: bytes,
    sample_rate: int,
    channels: int = 1,
    sampwidth: int = 2,
    *,
    fps: int = RMS_FPS,
) -> tuple[float, ...]:
    """从原始 PCM 字节流提取自适应归一化、带静音门限与非对称平滑的口型包络。"""
    raw = _extract_raw_rms_bins(pcm_bytes, int(sample_rate), int(channels), int(sampwidth), int(fps))
    if not raw:
        return ()
    return _normalize_and_smooth_rms(raw, int(fps))


def _get_viseme_struct(fmt_char: str, count: int) -> struct.Struct:
    key = (fmt_char, count)
    st = _VISEME_STRUCT_CACHE.get(key)
    if st is None:
        st = struct.Struct(f"<{count}{fmt_char}")
        if len(_VISEME_STRUCT_CACHE) < 64:
            _VISEME_STRUCT_CACHE[key] = st
    return st


def extract_viseme_tracks(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int,
    channels: int = 1,
    sampwidth: int = 2,
    *,
    fps: int = RMS_FPS,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """从原始 PCM 提取 30fps 准元音双轨 (open_envelope, width_envelope)。

    严格零跳采：每个 1/fps 秒 bin 取居中连续 win<=128 样本的单声道切片，计算：
    1. 能量 RMS -> 经与 extract_rms_envelope 一致口径归一化得 open_envelope ∈ [0, 1]；
    2. 采样率无关过零率 ZCR 与一阶差分高频/低频能量比 hf_ratio -> 映射 width_envelope ∈ [0.76, 1.18]：
       低频浊元音 (a/o/u) 偏向 0.78-0.92（偏圆收敛），高频前元音/齿擦音 (i/e/s) 偏向 1.06-1.18（偏扁拉宽），
       静音段 (open_level < 0.04) 严格回归 1.0 并施加轻度相邻帧平滑防抖。
    """
    sr = int(sample_rate)
    ch = int(channels)
    sw = int(sampwidth)
    rate_fps = int(fps)
    if not pcm_bytes or sr <= 0 or ch <= 0 or rate_fps <= 0 or sw not in (1, 2, 4):
        return (), ()

    frame_bytes = ch * sw
    total_frames = len(pcm_bytes) // frame_bytes
    if total_frames <= 0:
        return (), ()

    view = memoryview(pcm_bytes)[: total_frames * frame_bytes]
    if sw == 2:
        fmt_char = "h"
        scale_inv = 1.0 / 32768.0
    elif sw == 1:
        fmt_char = "B"
        scale_inv = 1.0 / 128.0
    else:
        fmt_char = "i"
        scale_inv = 1.0 / 2147483648.0

    frames_per_bin = sr / float(rate_fps)
    bin_count = max(1, int(math.ceil(total_frames / frames_per_bin)))
    raw_rms: list[float] = []
    raw_bright: list[float] = []

    _sum = sum
    _map = map
    _mul = mul
    _add = add
    _xor = xor
    _lt = lt
    _zeros = repeat(0)
    _sqrt = math.sqrt
    _asin = math.asin
    sr_over_pi = sr / math.pi
    half_sr = 0.5 * sr
    mono_scale = scale_inv if ch == 1 else (scale_inv / float(ch))

    for idx in range(bin_count):
        f0 = int(idx * frames_per_bin)
        if f0 >= total_frames:
            break
        f1 = int((idx + 1) * frames_per_bin)
        if f1 > total_frames:
            f1 = total_frames
        if f1 <= f0:
            f1 = min(total_frames, f0 + 1)

        span = f1 - f0
        win = _VISEME_WINDOW_SAMPLES if span > _VISEME_WINDOW_SAMPLES else span
        mid = (f0 + f1) >> 1
        w0 = mid - (win >> 1)
        if w0 < f0:
            w0 = f0
        elif w0 + win > f1:
            w0 = f1 - win

        n_samp = win * ch
        raw = _get_viseme_struct(fmt_char, n_samp).unpack_from(view, w0 * frame_bytes)

        if sw == 1:
            if ch == 1:
                mono = [v - 128 for v in raw]
            elif ch == 2:
                mono = [raw[i] + raw[i + 1] - 256 for i in range(0, n_samp, 2)]
            else:
                bias = 128 * ch
                mono = [_sum(raw[i : i + ch]) - bias for i in range(0, n_samp, ch)]
        else:
            if ch == 1:
                mono = raw
            elif ch == 2:
                mono = list(_map(_add, raw[0::2], raw[1::2]))
            else:
                mono = [_sum(raw[i : i + ch]) for i in range(0, n_samp, ch)]

        sum_sq = _sum(_map(_mul, mono, mono))
        if sum_sq == 0 and ch > 1:
            # 极罕见双声道完全反相相消时回退左声道，避免漏检有效音节
            mono = [v - 128 for v in raw[0::ch]] if sw == 1 else raw[0::ch]
            sum_sq = _sum(_map(_mul, mono, mono))
            rms = _sqrt(sum_sq / win) * scale_inv
        else:
            rms = _sqrt(sum_sq / win) * mono_scale
        if rms > 1.0:
            rms = 1.0
        raw_rms.append(rms)

        if rms < _ABS_NOISE_FLOOR or win <= 1 or sum_sq <= 0:
            raw_bright.append(1100.0)
            continue

        m1 = mono[1:]
        # 代数恒等式：diff_sq = sum((x[i+1]-x[i])^2) = 2*sum_sq - x0^2 - xn^2 - 2*dot(x, x[1:])
        # diff_sq + lf_sq = sum((x[i+1]-x[i])^2 + (x[i+1]+x[i])^2) = 4*sum_sq - 2*(x0^2 + xn^2)
        dot = _sum(_map(_mul, mono, m1))
        end_sq = mono[0] * mono[0] + mono[-1] * mono[-1]
        diff_sq = 2 * sum_sq - end_sq - 2 * dot
        total_pair = 4 * sum_sq - 2 * end_sq
        hf_ratio = (diff_sq / total_pair) if total_pair > 0 else 0.0
        if hf_ratio < 0.0:
            hf_ratio = 0.0
        elif hf_ratio > 1.0:
            hf_ratio = 1.0

        zc = _sum(_map(_lt, _map(_xor, mono, m1), _zeros))
        zcr_hz = half_sr * (zc / float(win - 1))
        spec_hz = sr_over_pi * _asin(_sqrt(hf_ratio))
        raw_bright.append(0.45 * zcr_hz + 0.55 * spec_hz)

    open_env = _normalize_and_smooth_rms(raw_rms, rate_fps)
    if not open_env:
        return (), ()

    widths: list[float] = []
    prev_w = 1.0
    _log2 = math.log2
    for op, br_hz in zip(open_env, raw_bright):
        if op < _VISEME_SILENCE_OPEN:
            prev_w = 1.0
            widths.append(1.0)
            continue

        norm_br = (_log2(120.0 if br_hz < 120.0 else br_hz) - 7.8) * 0.25
        if norm_br < 0.0:
            norm_br = 0.0
        elif norm_br > 1.0:
            norm_br = 1.0
        raw_w = 0.78 + norm_br * 0.40
        if raw_w < 1.0 and op > 0.35:
            extra = (op - 0.35) / 0.45
            raw_w -= 0.02 * (1.0 if extra > 1.0 else extra)
            if raw_w < _VISEME_WIDTH_MIN:
                raw_w = _VISEME_WIDTH_MIN

        engage = (op - _VISEME_SILENCE_OPEN) / 0.12
        if engage > 1.0:
            engage = 1.0
        target_w = 1.0 + (raw_w - 1.0) * engage
        smoothed_w = prev_w * 0.35 + target_w * 0.65
        if smoothed_w < _VISEME_WIDTH_MIN:
            smoothed_w = _VISEME_WIDTH_MIN
        elif smoothed_w > _VISEME_WIDTH_MAX:
            smoothed_w = _VISEME_WIDTH_MAX
        prev_w = smoothed_w
        widths.append(round(smoothed_w, 4))

    return open_env, tuple(widths)


def sample_width_envelope(
    width_envelope: Sequence[float],
    elapsed_seconds: float,
    *,
    fps: int = RMS_FPS,
    default: float = 1.0,
) -> float:
    """按播放时刻线性插值查询准元音口型宽度比例 [0.76, 1.18]；空包络或越界严格回归 default (1.0)。"""
    if not width_envelope or fps <= 0:
        return float(default)
    try:
        t = float(elapsed_seconds)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(t) or t < 0.0:
        return float(default)

    n = len(width_envelope)
    pos = t * float(fps)
    if pos >= n:
        return float(default)

    idx = int(pos)
    frac = pos - idx
    v0 = float(width_envelope[idx])
    v1 = float(width_envelope[idx + 1]) if idx + 1 < n else float(default)
    val = v0 + (v1 - v0) * frac
    if val < _VISEME_WIDTH_MIN:
        return _VISEME_WIDTH_MIN
    if val > _VISEME_WIDTH_MAX:
        return _VISEME_WIDTH_MAX
    return val


def sample_envelope(
    envelope: Sequence[float],
    elapsed_seconds: float,
    *,
    fps: int = RMS_FPS,
) -> float:
    """按播放时刻线性插值查询口型开合度 [0.0, 1.0]；空包络或越界严格返回 0.0。"""
    if not envelope or fps <= 0:
        return 0.0
    try:
        t = float(elapsed_seconds)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(t) or t < 0.0:
        return 0.0

    n = len(envelope)
    pos = t * float(fps)
    if pos >= n:
        return 0.0

    idx = int(pos)
    frac = pos - idx
    v0 = float(envelope[idx])
    v1 = float(envelope[idx + 1]) if idx + 1 < n else 0.0
    val = v0 + (v1 - v0) * frac
    if val <= 0.0:
        return 0.0
    if val >= 1.0:
        return 1.0
    return val


class EnvelopeCache:
    """按 (resolved_path, mtime_ns, size) 键控的线程安全离线音频包络 LRU 缓存。"""

    def __init__(self, maxsize: int = 96):
        self._maxsize = max(1, int(maxsize))
        self._lock = threading.Lock()
        self._store: OrderedDict[tuple[str, int, int], tuple[float, ...]] = OrderedDict()
        self._width_store: dict[tuple[str, int, int], tuple[float, ...]] = {}

    @staticmethod
    def _stat_key(path: str | os.PathLike[str]) -> tuple[str, int, int] | None:
        try:
            resolved = Path(path).resolve()
            st = resolved.stat()
            return (str(resolved), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    def get(self, path: str | os.PathLike[str]) -> tuple[float, ...] | None:
        key = self._stat_key(path)
        if key is None:
            return None
        with self._lock:
            val = self._store.get(key)
            if val is not None:
                self._store.move_to_end(key)
            return val

    def get_viseme(self, path: str | os.PathLike[str]) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
        """读取同文件缓存的 (open_envelope, width_envelope) 双轨；缺失任一轨返回 None。"""
        key = self._stat_key(path)
        if key is None:
            return None
        with self._lock:
            open_env = self._store.get(key)
            width_env = self._width_store.get(key)
            if open_env is not None and width_env is not None:
                self._store.move_to_end(key)
                return open_env, width_env
            return None

    def put(self, path: str | os.PathLike[str], envelope: Sequence[float]) -> tuple[float, ...]:
        frozen = tuple(float(v) for v in envelope)
        key = self._stat_key(path)
        if key is None:
            return frozen
        with self._lock:
            self._store[key] = frozen
            self._width_store.pop(key, None)
            self._store.move_to_end(key)
            while len(self._store) > self._maxsize:
                ev_key, _ = self._store.popitem(last=False)
                self._width_store.pop(ev_key, None)
        return frozen

    def put_viseme(
        self,
        path: str | os.PathLike[str],
        open_envelope: Sequence[float],
        width_envelope: Sequence[float],
    ) -> tuple[tuple[float, ...], tuple[float, ...]]:
        """同步写入 (open_envelope, width_envelope) 双轨，共享同一 LRU 淘汰队列。"""
        frozen_open = tuple(float(v) for v in open_envelope)
        frozen_width = tuple(float(v) for v in width_envelope)
        key = self._stat_key(path)
        if key is None:
            return frozen_open, frozen_width
        with self._lock:
            self._store[key] = frozen_open
            self._width_store[key] = frozen_width
            self._store.move_to_end(key)
            while len(self._store) > self._maxsize:
                ev_key, _ = self._store.popitem(last=False)
                self._width_store.pop(ev_key, None)
        return frozen_open, frozen_width

    def get_or_compute(
        self,
        path: str | os.PathLike[str],
        loader: Callable[[], Sequence[float]],
    ) -> tuple[float, ...]:
        cached = self.get(path)
        if cached is not None:
            return cached
        computed = tuple(float(v) for v in loader())
        self.put(path, computed)
        return computed

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._width_store.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)

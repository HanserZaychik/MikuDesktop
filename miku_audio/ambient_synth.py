# -*- coding: utf-8 -*-
"""专注模式本地白噪音离线 PCM 波形合成与预烘焙资产解析（纯标准库，严格零 PySide6 依赖）。"""
from __future__ import annotations

import array
from collections.abc import Callable
import math
import os
from pathlib import Path
import random
import sys
import threading
import time
from typing import Any
import uuid
import wave

import app_paths

BUILTIN_AMBIENT_TRACKS: tuple[str, ...] = ("rain", "wind", "study", "fireplace", "night")

AMBIENT_LABELS: dict[str, str] = {
    "off": "关闭白噪音",
    "rain": "轻雨落檐",
    "wind": "林间微风",
    "study": "书页静室",
    "fireplace": "暖炉噼啪",
    "night": "夏夜微虫",
    "auto_weather": "跟随天气",
    "random": "随机氛围",
    "mixer": "多轨调音台",
}

_VALID_KINDS: frozenset[str] = frozenset(BUILTIN_AMBIENT_TRACKS)
TRACK_LABELS: dict[str, str] = {k: AMBIENT_LABELS[k] for k in BUILTIN_AMBIENT_TRACKS}
_TRACK_SHORT_LABELS: dict[str, str] = {
    "rain": "轻雨",
    "wind": "林风",
    "study": "书页",
    "fireplace": "暖炉",
    "night": "夏夜",
}

# 随机氛围精选组合（单轨与柔和双轨，权重均为 0..100）
_RANDOM_COMBOS: tuple[dict[str, int], ...] = (
    {"rain": 100},
    {"wind": 100},
    {"study": 100},
    {"fireplace": 100},
    {"night": 100},
    {"rain": 75, "study": 55},
    {"wind": 60, "fireplace": 75},
    {"night": 70, "wind": 48},
)

_SAMPLE_RATE = 16000
_LOOP_SECONDS = 28.0
_XFADE_SECONDS = 2.0
_PREBAKED_BLOCK_ALIGN = 256
_PREBAKED_SAMPLES_PER_BLOCK = 505
_PREBAKED_NUM_BLOCKS = 887
PREBAKED_LOOP_SAMPLES = _PREBAKED_NUM_BLOCKS * _PREBAKED_SAMPLES_PER_BLOCK
_REPLACE_BACKOFFS: tuple[float, ...] = (0.02, 0.04, 0.08, 0.12)
_DEFAULT_RANDOM_ROTATE_SECONDS = 240.0
_DEFAULT_FADE_STEPS = 12
_DEFAULT_FADE_STEP_DELAY = 0.16

# 单飞合成注册表：同一目标 WAV 路径在多处并发请求时只合成一次，其余线程等待复用。
_BUILD_LOCK = threading.Lock()
_IN_FLIGHT: dict[Path, threading.Event] = {}


def _synthesize_samples(
    kind: str,
    cancel_event: threading.Event | None = None,
    *,
    n_samples: int | None = None,
) -> array.array[int] | None:
    """用固定随机种子合成柔和的 28s 无缝长循环 16kHz 单声道 PCM 样本（每 4096 样本响应取消）。

    当显式传入 ``n_samples``（例如预烘焙块对齐长度 ``447935 = 887 × 505``）时，
    按目标精确帧数生成并仍采用完整 2.0s 等功率余弦交叉淡化确保首尾零咔哒无缝闭环。
    """
    loop_len = int(_SAMPLE_RATE * _LOOP_SECONDS) if n_samples is None else max(1, int(n_samples))
    xfade = min(int(_SAMPLE_RATE * _XFADE_SECONDS), loop_len)
    total = loop_len + xfade
    seeds = {
        "rain": 1031,
        "wind": 2047,
        "study": 3089,
        "fireplace": 4127,
        "night": 5233,
    }
    rng = random.Random(seeds.get(kind, 999))
    rng_uniform = rng.uniform
    rng_random = rng.random
    sin = math.sin
    cos = math.cos
    tau = math.tau
    inv_sr = 1.0 / _SAMPLE_RATE

    raw = [0.0] * total

    if kind == "rain":
        # 3 阶平滑粉红基底 + 双周期非谐振慢雨势起伏 + 稀疏变音高（1.8–4.2kHz 阻尼正弦）随机雨滴
        b0 = b1 = b2 = 0.0
        drop_env = 0.0
        drop_decay = 0.988
        drop_phase = 0.0
        drop_omega = tau * 2400.0 * inv_sr
        w1 = tau * inv_sr / 19.3
        w2 = tau * inv_sr / 11.7
        for i in range(total):
            if cancel_event is not None and (i & 4095) == 0 and cancel_event.is_set():
                return None
            white = rng_uniform(-1.0, 1.0)
            b0 = 0.995 * b0 + white * 0.048
            b1 = 0.968 * b1 + white * 0.090
            b2 = 0.820 * b2 + white * 0.105
            rain_mod = 0.78 + 0.14 * sin(i * w1) + 0.08 * sin(i * w2 + 1.3)
            if rng_random() < 0.00055:
                freq = rng_uniform(1800.0, 4200.0)
                drop_omega = tau * freq * inv_sr
                drop_phase = 0.0
                drop_env = min(0.85, drop_env * 0.4 + rng_uniform(0.22, 0.48))
                drop_decay = rng_uniform(0.986, 0.994)
            if drop_env > 0.001:
                drop_phase += drop_omega
                drip = drop_env * sin(drop_phase) * 0.15
                drop_env *= drop_decay
            else:
                drop_env = 0.0
                drip = 0.0
            raw[i] = ((b0 * 0.56 + b1 * 0.44 + b2 * 0.16) * rain_mod + drip) * 0.56

    elif kind == "wind":
        # 双级暖色低通/带通柔风 + 多频缓慢非重复阵风起伏 + 极稀疏沙沙叶响
        lp = lp2 = hp_dc = 0.0
        leaf_lp = leaf_hp = 0.0
        leaf_rem = 0
        leaf_total = 1
        leaf_amp = 0.0
        w1 = tau * inv_sr / 17.9
        w2 = tau * inv_sr / 11.3
        w3 = tau * inv_sr / 6.7
        for i in range(total):
            if cancel_event is not None and (i & 4095) == 0 and cancel_event.is_set():
                return None
            swell = (
                0.54
                + 0.24 * sin(i * w1)
                + 0.14 * sin(i * w2 + 1.1)
                + 0.08 * sin(i * w3 + 2.4)
            )
            white = rng_uniform(-1.0, 1.0)
            lp = 0.980 * lp + white * 0.082
            lp2 = 0.925 * lp2 + lp * 0.19
            hp_dc = 0.997 * hp_dc + lp2 * 0.003
            wind_core = (lp2 - hp_dc) * swell * 0.96

            if leaf_rem <= 0 and swell > 0.62 and rng_random() < 0.000045:
                leaf_total = int(rng_uniform(0.09, 0.24) * _SAMPLE_RATE)
                leaf_rem = leaf_total
                leaf_amp = rng_uniform(0.06, 0.12)
            leaf_sig = 0.0
            if leaf_rem > 0:
                p = 1.0 - (leaf_rem / leaf_total)
                env = sin(math.pi * p)
                leaf_lp = 0.62 * leaf_lp + white * 0.38
                leaf_hp = 0.92 * leaf_hp + leaf_lp * 0.08
                leaf_sig = (leaf_lp - leaf_hp) * env * leaf_amp
                leaf_rem -= 1
            raw[i] = wind_core + leaf_sig

    elif kind == "fireplace":
        # 暖红炉火低频呼呼底噪 + 稀疏柔和木柴噼啪短脉冲（自然阻尼与音高变化，绝不突兀刺耳）
        brown = lp = lp2 = 0.0
        pop_env = 0.0
        pop_decay = 0.96
        pop_phase = 0.0
        pop_omega = tau * 1800.0 * inv_sr
        crackle_rem = 0
        crackle_amp = 0.0
        w1 = tau * inv_sr / 7.3
        w2 = tau * inv_sr / 3.9
        w3 = tau * inv_sr / 15.7
        for i in range(total):
            if cancel_event is not None and (i & 4095) == 0 and cancel_event.is_set():
                return None
            white = rng_uniform(-1.0, 1.0)
            brown = brown * 0.993 + white * 0.042
            if brown > 1.0:
                brown = 1.0
            elif brown < -1.0:
                brown = -1.0
            lp = lp * 0.955 + brown * 0.045
            lp2 = lp2 * 0.88 + white * 0.045
            flicker = 0.72 + 0.15 * sin(i * w1) + 0.08 * sin(i * w2 + 0.8) + 0.05 * sin(i * w3 + 2.1)
            base = (lp * 1.15 + lp2 * 0.22) * flicker

            if rng_random() < 0.00018:
                freq = rng_uniform(1200.0, 3300.0)
                pop_omega = tau * freq * inv_sr
                pop_phase = 0.0
                pop_env = rng_uniform(0.14, 0.32)
                pop_decay = rng_uniform(0.945, 0.980)
                if rng_random() < 0.35:
                    crackle_rem = int(rng_uniform(0.004, 0.011) * _SAMPLE_RATE)
                    crackle_amp = rng_uniform(0.07, 0.14)

            spark = 0.0
            if pop_env > 0.001:
                pop_phase += pop_omega
                spark += pop_env * sin(pop_phase) * (0.65 + 0.35 * white)
                pop_env *= pop_decay
            else:
                pop_env = 0.0
            if crackle_rem > 0:
                spark += (white - lp2) * crackle_amp * 0.55
                crackle_amp *= 0.97
                crackle_rem -= 1
            raw[i] = (base + spark) * 0.64

    elif kind == "night":
        # 极轻夜风底噪 + 稀疏远景柔和虫鸣脉冲群（3.8–4.8kHz 温和包络调制，绝不刺耳）
        lp = lp2 = hp_dc = 0.0
        w_wind1 = tau * inv_sr / 21.7
        w_wind2 = tau * inv_sr / 13.1
        # 虫鸣脉冲群状态机：0=静音等待，1=脉冲发声，2=脉冲间隔
        c_state = 0
        c_rem = int(rng_uniform(0.6, 1.8) * _SAMPLE_RATE)
        c_pulses_left = 0
        c_pulse_len = 1
        c_omega = tau * 4200.0 * inv_sr
        c_phase = 0.0
        c_trem_omega = tau * 38.0 * inv_sr
        c_trem_phase = 0.0
        c_amp = 0.08
        for i in range(total):
            if cancel_event is not None and (i & 4095) == 0 and cancel_event.is_set():
                return None
            white = rng_uniform(-1.0, 1.0)
            lp = 0.984 * lp + white * 0.068
            lp2 = 0.940 * lp2 + lp * 0.16
            hp_dc = 0.997 * hp_dc + lp2 * 0.003
            breeze = 0.55 + 0.28 * sin(i * w_wind1) + 0.17 * sin(i * w_wind2 + 1.7)
            night_bed = (lp2 - hp_dc) * breeze * 0.52

            chirp = 0.0
            if c_state == 0:
                c_rem -= 1
                if c_rem <= 0:
                    c_pulses_left = rng.randint(2, 4)
                    c_omega = tau * rng_uniform(3850.0, 4750.0) * inv_sr
                    c_trem_omega = tau * rng_uniform(32.0, 46.0) * inv_sr
                    c_amp = rng_uniform(0.065, 0.115)
                    c_pulse_len = int(rng_uniform(0.050, 0.085) * _SAMPLE_RATE)
                    c_rem = c_pulse_len
                    c_phase = 0.0
                    c_trem_phase = 0.0
                    c_state = 1
            elif c_state == 1:
                p = 1.0 - (c_rem / c_pulse_len)
                # 软余弦半波包络（汉宁窗），起止零斜率绝不刺耳
                soft_env = 0.5 * (1.0 - cos(tau * p))
                c_phase += c_omega
                c_trem_phase += c_trem_omega
                trem = 0.78 + 0.22 * sin(c_trem_phase)
                chirp = sin(c_phase) * soft_env * trem * c_amp
                c_rem -= 1
                if c_rem <= 0:
                    c_pulses_left -= 1
                    if c_pulses_left > 0:
                        c_rem = int(rng_uniform(0.055, 0.095) * _SAMPLE_RATE)
                        c_state = 2
                    else:
                        c_rem = int(rng_uniform(0.9, 2.7) * _SAMPLE_RATE)
                        c_state = 0
            else:
                c_rem -= 1
                if c_rem <= 0:
                    c_pulse_len = int(rng_uniform(0.050, 0.085) * _SAMPLE_RATE)
                    c_rem = c_pulse_len
                    c_phase = 0.0
                    c_state = 1

            raw[i] = night_bed + chirp

    else:
        # 书页静室：极暖布朗静室底噪 + 极轻稀疏模拟翻页/笔尖轻擦微纹理
        brown = lp = 0.0
        tex_lp = tex_hp = 0.0
        tex_rem = 0
        tex_total = 1
        tex_amp = 0.0
        w_room = tau * inv_sr / 23.1
        for i in range(total):
            if cancel_event is not None and (i & 4095) == 0 and cancel_event.is_set():
                return None
            white = rng_uniform(-1.0, 1.0)
            brown = brown * 0.992 + white * 0.036
            if brown > 1.0:
                brown = 1.0
            elif brown < -1.0:
                brown = -1.0
            lp = lp * 0.952 + brown * 0.048
            room_mod = 0.90 + 0.10 * sin(i * w_room)
            base = lp * room_mod * 0.88

            if tex_rem <= 0 and rng_random() < 0.000024:
                tex_total = int(rng_uniform(0.075, 0.185) * _SAMPLE_RATE)
                tex_rem = tex_total
                tex_amp = rng_uniform(0.07, 0.13)
            tex_sig = 0.0
            if tex_rem > 0:
                p = 1.0 - (tex_rem / tex_total)
                env = 0.5 * (1.0 - cos(tau * p))
                tex_lp = 0.72 * tex_lp + white * 0.28
                tex_hp = 0.93 * tex_hp + tex_lp * 0.07
                tex_sig = (tex_lp - tex_hp) * env * tex_amp
                tex_rem -= 1
            raw[i] = base + tex_sig

    # 等功率余弦交叉淡化（淡入 sin(0.5*pi*w)、淡出 cos(0.5*pi*w)），消除线性淡化 -3 dB 接头脉冲
    half_pi = 0.5 * math.pi
    inv_xfade = 1.0 / max(1, xfade)
    out = array.array("h", [0] * loop_len)
    for i in range(loop_len):
        if cancel_event is not None and (i & 4095) == 0 and cancel_event.is_set():
            return None
        val = raw[i]
        if i < xfade:
            angle = half_pi * (i * inv_xfade)
            val = val * sin(angle) + raw[loop_len + i] * cos(angle)
        clamped = -0.92 if val < -0.92 else (0.92 if val > 0.92 else val)
        out[i] = int(clamped * 32767)
    return out


_ORIG_SYNTHESIZE_SAMPLES = _synthesize_samples


def default_prebaked_ambient_dir() -> Path:
    """返回随应用分发的预烘焙 28s 无缝循环白噪音目录（assets/ambient）。"""
    return app_paths.app_root() / "assets" / "ambient"


def _prebaked_wav_path(kind: str, prebaked_dir: Path | str | None = None) -> Path | None:
    if kind not in _VALID_KINDS:
        return None
    base = Path(prebaked_dir) if prebaked_dir is not None else default_prebaked_ambient_dir()
    return base / f"{kind}.wav"


def _is_prebaked_wav_ready(path: Path | None) -> bool:
    """快速验证预烘焙 WAV 资产存在、非空且具备合法 RIFF/WAVE 头（支持 IMA-ADPCM 与 PCM）。"""
    if path is None or not _is_wav_ready(path):
        return False
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
        return len(head) == 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    except OSError:
        return False


def get_prebaked_ambient_wav(kind: str, prebaked_dir: Path | str | None = None) -> Path | None:
    """若对应轨道的预烘焙 WAV 资产就绪则 0ms 直接返回其路径，否则返回 None。"""
    path = _prebaked_wav_path(kind, prebaked_dir=prebaked_dir)
    return path if _is_prebaked_wav_ready(path) else None


def _ambient_wav_path(cache_dir: Path | str, kind: str) -> Path | None:
    if kind not in _VALID_KINDS:
        return None
    return Path(cache_dir) / "ambient_cache" / f"{kind}_v1.wav"


def _is_wav_ready(path: Path | None) -> bool:
    try:
        return path is not None and path.is_file() and path.stat().st_size > 1024
    except OSError:
        return False


def _is_legacy_6s_wav(path: Path | None) -> bool:
    """识别老版 22050Hz × 6s 缓存（自动升级重建），同时 100% 放行单测 2048 帧 mock 文件。"""
    if path is None or not path.is_file():
        return False
    try:
        with wave.open(str(path), "rb") as wav:
            return wav.getframerate() == 22050 and 100000 <= wav.getnframes() <= 145000
    except (wave.Error, OSError, EOFError, ValueError):
        return False


def _is_wav_usable(path: Path | None) -> bool:
    return _is_wav_ready(path) and not _is_legacy_6s_wav(path)


def _resolve_synthesize_fn(
    synth_fn: Callable[..., Any] | None = None,
) -> Callable[..., Any]:
    """解析当前波形合成函数，确保测试对 ``ambient_sound._synthesize_samples`` 的 mock 100% 穿透。"""
    if synth_fn is not None:
        return synth_fn
    amb_mod = sys.modules.get("ambient_sound")
    if amb_mod is not None:
        candidate = getattr(amb_mod, "_synthesize_samples", None)
        if callable(candidate) and candidate is not _ORIG_SYNTHESIZE_SAMPLES:
            return candidate
    return _synthesize_samples


def _call_synthesize(
    kind: str,
    cancel_event: threading.Event | None,
    *,
    synth_fn: Callable[..., Any] | None = None,
) -> array.array[int] | None:
    fn = _resolve_synthesize_fn(synth_fn)
    if cancel_event is None:
        return fn(kind)
    try:
        return fn(kind, cancel_event=cancel_event)
    except TypeError as exc:
        if "cancel_event" not in str(exc) and "positional" not in str(exc):
            raise
        return fn(kind)


def ensure_ambient_wav(
    cache_dir: Path | str,
    kind: str,
    cancel_event: threading.Event | None = None,
    *,
    prebaked_dir: Path | str | None = None,
    prefer_prebaked: bool = False,
) -> Path | None:
    """确保指定类型的本地白噪音 WAV 文件就绪并返回其路径。

    - 当 ``prefer_prebaked=True`` 或显式传入 ``prebaked_dir`` 时，优先 0ms 直接返回预烘焙的
      ``assets/ambient/<kind>.wav``（不触发冷合成、不向 ``ambient_cache/`` 写入冗余 PCM）；
    - 当预烘焙资产缺失或未启用预烘焙时，优雅回退至既有单飞合成 + 自动升级旧 6s 缓存 + 原子写盘逻辑。
    """
    if kind not in _VALID_KINDS:
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    if prefer_prebaked or prebaked_dir is not None:
        prebaked = get_prebaked_ambient_wav(kind, prebaked_dir=prebaked_dir)
        if prebaked is not None:
            return prebaked

    path = _ambient_wav_path(cache_dir, kind)
    if path is None:
        return None
    if _is_wav_usable(path):
        return path

    folder = path.parent
    key = path.resolve()
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return None
        with _BUILD_LOCK:
            if _is_wav_usable(path):
                return path
            existing = _IN_FLIGHT.get(key)
            if existing is None:
                owner_event = threading.Event()
                _IN_FLIGHT[key] = owner_event
                is_owner = True
            else:
                owner_event = existing
                is_owner = False
        if not is_owner:
            while not owner_event.wait(timeout=0.05):
                if cancel_event is not None and cancel_event.is_set():
                    return None
            if cancel_event is not None and cancel_event.is_set():
                return None
            if _is_wav_usable(path):
                return path
            continue

        temp = folder / f".{kind}_v1.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        temp_created = False
        replaced = False
        upgraded_legacy = False
        try:
            if cancel_event is not None and cancel_event.is_set():
                return None
            if _is_legacy_6s_wav(path):
                upgraded_legacy = True
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            samples = _call_synthesize(kind, cancel_event)
            if samples is None or (cancel_event is not None and cancel_event.is_set()):
                return None
            if cancel_event is not None and cancel_event.is_set():
                return None
            folder.mkdir(parents=True, exist_ok=True)
            if cancel_event is not None and cancel_event.is_set():
                return None
            with open(temp, "wb") as raw_fh:
                temp_created = True
                with wave.open(raw_fh, "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(_SAMPLE_RATE)
                    wav.writeframes(samples.tobytes())
                raw_fh.flush()
                try:
                    os.fsync(raw_fh.fileno())
                except OSError:
                    pass
            for attempt in range(len(_REPLACE_BACKOFFS) + 1):
                if cancel_event is not None and cancel_event.is_set():
                    return None
                try:
                    os.replace(temp, path)
                    replaced = True
                    break
                except PermissionError:
                    if attempt >= len(_REPLACE_BACKOFFS):
                        raise
                    time.sleep(_REPLACE_BACKOFFS[attempt])
            if upgraded_legacy or len(samples) >= int(_SAMPLE_RATE * _LOOP_SECONDS):
                try:
                    (folder / ".longloop_v2").write_text("v2_16k_28s\n", encoding="utf-8")
                except OSError:
                    pass
            return path
        finally:
            if temp_created and not replaced:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            with _BUILD_LOCK:
                if _IN_FLIGHT.get(key) is owner_event:
                    _IN_FLIGHT.pop(key, None)
            owner_event.set()


__all__ = (
    "AMBIENT_LABELS",
    "BUILTIN_AMBIENT_TRACKS",
    "PREBAKED_LOOP_SAMPLES",
    "TRACK_LABELS",
    "_BUILD_LOCK",
    "_DEFAULT_FADE_STEPS",
    "_DEFAULT_FADE_STEP_DELAY",
    "_DEFAULT_RANDOM_ROTATE_SECONDS",
    "_IN_FLIGHT",
    "_LOOP_SECONDS",
    "_ORIG_SYNTHESIZE_SAMPLES",
    "_PREBAKED_BLOCK_ALIGN",
    "_PREBAKED_NUM_BLOCKS",
    "_PREBAKED_SAMPLES_PER_BLOCK",
    "_RANDOM_COMBOS",
    "_REPLACE_BACKOFFS",
    "_SAMPLE_RATE",
    "_TRACK_SHORT_LABELS",
    "_VALID_KINDS",
    "_XFADE_SECONDS",
    "_ambient_wav_path",
    "_call_synthesize",
    "_is_legacy_6s_wav",
    "_is_prebaked_wav_ready",
    "_is_wav_ready",
    "_is_wav_usable",
    "_prebaked_wav_path",
    "_synthesize_samples",
    "default_prebaked_ambient_dir",
    "ensure_ambient_wav",
    "get_prebaked_ambient_wav",
)

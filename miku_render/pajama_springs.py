# -*- coding: utf-8 -*-
"""居家睡衣 2D 骨骼数学曲线、120Hz 阻尼弹簧与按需惰性道具加载器。"""
from __future__ import annotations

from collections.abc import Iterator, MutableMapping, Sequence
import math
from pathlib import Path
from typing import Any

from PySide6.QtGui import QImage


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _soft_clamp_coord(v: float, lo_soft: float, hi_soft: float, lo_hard: float, hi_hard: float) -> float:
    """安全区 [lo_soft, hi_soft] 内 100% 恒等输出；越界时用 C1 平滑单调 tanh 温柔压缩进 (lo_hard, hi_hard)。"""
    if v < lo_soft:
        span = lo_soft - lo_hard
        return lo_soft - span * math.tanh((lo_soft - v) / span)
    if v > hi_soft:
        span = hi_hard - hi_soft
        return hi_soft + span * math.tanh((v - hi_soft) / span)
    return v


def _smoothstep(a: float, b: float, x: float) -> float:
    if b <= a:
        return 1.0 if x >= b else 0.0
    t = _clamp((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _fc_tangent(h_prev: float, d_prev: float, h_next: float, d_next: float) -> float:
    """标准 Fritsch-Carlson / Brodlie 加权调和平均单调保形切线（严格 0 过冲且 C1 连续）。"""
    if d_prev * d_next <= 0.0:
        return 0.0
    w1 = 2.0 * h_next + h_prev
    w2 = h_next + 2.0 * h_prev
    return (w1 + w2) / (w1 / d_prev + w2 / d_next)


def _periodic_hermite(t: float, period: float, keys: tuple[tuple[float, float], ...]) -> float:
    """周期闭合 C1 连续单调保形 Fritsch-Carlson Hermite 关键帧插值（零过冲、零速度阶跃、首尾无缝回绕）。"""
    if not keys:
        return 0.0
    if len(keys) == 1:
        return keys[0][1]
    c = t % period
    # keys 按时间升序，首尾值相等（t=0 与 t=period 同值）
    n = len(keys) - 1
    for i in range(n):
        t0, v0 = keys[i]
        t1, v1 = keys[i + 1]
        if c <= t1 or i == n - 1:
            h_curr = max(1e-6, t1 - t0)
            u = _clamp((c - t0) / h_curr, 0.0, 1.0)
            t_prev, v_prev = keys[i - 1] if i > 0 else (keys[n - 1][0] - period, keys[n - 1][1])
            t_next, v_next = keys[i + 2] if i + 2 <= n else (keys[1][0] + period, keys[1][1])
            h_prev = max(1e-6, t0 - t_prev)
            h_next = max(1e-6, t_next - t1)
            d_prev = (v0 - v_prev) / h_prev
            d_curr = (v1 - v0) / h_curr
            d_next = (v_next - v1) / h_next
            m0 = _fc_tangent(h_prev, d_prev, h_curr, d_curr)
            m1 = _fc_tangent(h_curr, d_curr, h_next, d_next)
            uu, uuu = u * u, u * u * u
            h00 = 2.0 * uuu - 3.0 * uu + 1.0
            h10 = uuu - 2.0 * uu + u
            h01 = -2.0 * uuu + 3.0 * uu
            h11 = uuu - uu
            return h00 * v0 + h10 * h_curr * m0 + h01 * v1 + h11 * h_curr * m1
    return keys[0][1]


class _LazyPropsMap(MutableMapping[str, QImage]):
    """按需惰性加载道具字典：冷启动 0 磁盘解码、0 像素常驻，首次访问某动作道具时仅加载该项。"""

    def __init__(self, rig_dir: Path, prop_specs: dict[str, str]):
        self._paths: dict[str, Path] = {name: rig_dir / rel for name, rel in prop_specs.items()}
        self._exists: dict[str, bool] = {}
        self._loaded: dict[str, QImage | None] = {}

    def _file_exists(self, key: str) -> bool:
        cached = self._exists.get(key)
        if cached is not None:
            return cached
        path = self._paths.get(key)
        ok = bool(path is not None and path.is_file())
        self._exists[key] = ok
        return ok

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        if key in self._loaded:
            img = self._loaded[key]
            return img is not None and not img.isNull()
        return self._file_exists(key)

    def __getitem__(self, key: str) -> QImage:
        if key in self._loaded:
            img = self._loaded[key]
            if img is None or img.isNull():
                raise KeyError(key)
            return img
        path = self._paths.get(key)
        if path is None or not self._file_exists(key):
            raise KeyError(key)
        img = QImage(str(path))
        if img.isNull():
            self._loaded[key] = None
            raise KeyError(key)
        pm = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        self._loaded[key] = pm
        return pm

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __setitem__(self, key: str, value: QImage) -> None:
        self._loaded[key] = value
        self._exists[key] = value is not None and not value.isNull()

    def __delitem__(self, key: str) -> None:
        found = False
        if key in self._paths:
            del self._paths[key]
            found = True
        if key in self._exists:
            del self._exists[key]
        if key in self._loaded:
            del self._loaded[key]
            found = True
        if not found:
            raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        seen: set[str] = set()
        for k in list(self._loaded.keys()):
            img = self._loaded[k]
            if img is not None and not img.isNull():
                seen.add(k)
                yield k
        for k in list(self._paths.keys()):
            if k not in seen and k not in self._loaded and self._file_exists(k):
                yield k

    def __len__(self) -> int:
        return sum(1 for _ in self)

    @property
    def loaded_count(self) -> int:
        return sum(1 for img in self._loaded.values() if img is not None and not img.isNull())

    def loaded_keys(self) -> tuple[str, ...]:
        return tuple(k for k, img in self._loaded.items() if img is not None and not img.isNull())


class _ScalarSpring:
    """120Hz 亚步长二阶阻尼弹簧（与原版 MotionEngine 同源，消除任何帧边界顿挫）。"""

    __slots__ = ("x", "v", "freq", "damp")

    def __init__(self, value: float = 0.0, freq: float = 16.0, damp: float = 0.90):
        self.x = float(value)
        self.v = 0.0
        self.freq = float(freq)
        self.damp = float(damp)

    def reset(self, value: float = 0.0) -> None:
        self.x = float(value)
        self.v = 0.0

    def step(self, target: float, dt: float) -> float:
        step_dt = min(0.05, max(0.001, dt))
        sub = max(2, int(math.ceil(step_dt / (1.0 / 120.0))))
        h = step_dt / sub
        w = self.freq
        d = self.damp
        x, v = self.x, self.v
        for _ in range(sub):
            acc = w * w * (target - x) - 2.0 * d * w * v
            v += acc * h
            x += v * h
        self.x, self.v = x, v
        return x


class _ChainSpring:
    """独立 4 节双马尾链式阻尼弹簧（用于动作回退渲染时驱动真实甩尾惯性）。"""

    def __init__(
        self,
        freq_damp: Sequence[tuple[float, float]] = ((7.8, 0.78), (6.6, 0.76), (5.5, 0.74), (4.6, 0.72)),
    ):
        self.pos: list[float] = [0.0] * len(freq_damp)
        self.vel: list[float] = [0.0] * len(freq_damp)
        self.params = tuple(freq_damp)

    def reset(self) -> None:
        for i in range(len(self.pos)):
            self.pos[i] = 0.0
            self.vel[i] = 0.0

    def step(self, targets: Sequence[float], dt: float) -> tuple[float, ...]:
        step_dt = min(0.05, max(0.001, dt))
        sub = 2
        h = step_dt / sub
        for _ in range(sub):
            for i, (w, d) in enumerate(self.params):
                tgt = targets[i]
                acc = w * w * (tgt - self.pos[i]) - 2.0 * d * w * self.vel[i]
                self.vel[i] += acc * h
                self.pos[i] += self.vel[i] * h
                self.pos[i] = _clamp(self.pos[i], -32.0, 32.0)
        return tuple(self.pos)


__all__ = (
    "_ChainSpring",
    "_LazyPropsMap",
    "_ScalarSpring",
    "_clamp",
    "_fc_tangent",
    "_lerp",
    "_periodic_hermite",
    "_smoothstep",
    "_soft_clamp_coord",
)

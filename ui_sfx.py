"""纯标准库零依赖治愈系 UI 微音效惰性合成与异步播放模块。

在本地缓存目录（默认 ``<cache_dir>/sfx_cache/``）惰性生成 5 个极短柔和的 16-bit PCM WAV，
通过独立的轻量 ``native.VoicePlayer(alias_prefix="miku_sfx_")`` 通道非阻塞播放，
不占用语音对话或白噪音通道，在无声卡 / 离线测试 / ``QT_QPA_PLATFORM=offscreen`` 环境下安全零异常。
"""
from __future__ import annotations

import array
import math
import os
from pathlib import Path
import random
import threading
import time
import uuid
import wave

from miku_core.runtime_log import log_exception_throttled
import native

SFX_KINDS = ("pomodoro_chime", "agenda_bell", "lot_shake", "lot_great", "gift_ding")
_VALID_KINDS = frozenset(SFX_KINDS)
_SAMPLE_RATE = 8000
_REPLACE_BACKOFFS = (0.02, 0.04, 0.08, 0.12)

_DURATIONS = {
    "pomodoro_chime": 0.82,
    "agenda_bell": 0.52,
    "lot_shake": 0.32,
    "lot_great": 0.78,
    "gift_ding": 0.26,
}

# 单飞合成注册表：多处并发请求同一音效 WAV 时仅合成并原子写盘一次。
_BUILD_LOCK = threading.Lock()
_IN_FLIGHT: dict[Path, threading.Event] = {}


def _resolve_cache_dir(cache_dir) -> Path:
    base = Path(cache_dir)
    if base.name.lower() == "sfx_cache":
        return base
    return base / "sfx_cache"


def _sfx_wav_path(cache_dir, kind: str) -> Path | None:
    if kind not in _VALID_KINDS:
        return None
    return _resolve_cache_dir(cache_dir) / f"{kind}_v1.wav"


def _is_wav_ready(path: Path | None) -> bool:
    try:
        return path is not None and path.is_file() and path.stat().st_size > 100
    except OSError:
        return False


def _add_bell_note(
    buf: list[float],
    start_sec: float,
    freq: float,
    amp: float,
    decay_rate: float,
    *,
    attack_sec: float = 0.006,
    harmonic2: float = 0.22,
    shimmer: float = 0.07,
) -> None:
    """在样本缓冲中叠加一个柔和指数衰减的风铃/铜铃泛音音符。"""
    n = len(buf)
    start_idx = max(0, int(start_sec * _SAMPLE_RATE))
    attack_samples = max(1, int(attack_sec * _SAMPLE_RATE))
    f2 = freq * 2.0
    f3 = freq * 2.756
    nyquist_guard = _SAMPLE_RATE * 0.46
    for idx in range(start_idx, n):
        dt = (idx - start_idx) / _SAMPLE_RATE
        env = math.exp(-decay_rate * dt)
        if env < 1e-4:
            break
        if idx - start_idx < attack_samples:
            env *= (idx - start_idx + 1) / attack_samples
        val = math.sin(math.tau * freq * dt)
        if harmonic2 > 0.0 and f2 < nyquist_guard:
            val += harmonic2 * math.sin(math.tau * f2 * dt) * math.exp(-decay_rate * 0.65 * dt)
        if shimmer > 0.0 and f3 < nyquist_guard:
            val += shimmer * math.sin(math.tau * f3 * dt) * math.exp(-decay_rate * 1.35 * dt)
        buf[idx] += amp * env * val


def _synthesize_sfx(kind: str, cancel_event: threading.Event | None = None) -> array.array | None:
    """纯标准库合成指定微音效的单声道 16-bit PCM 样本。"""
    if kind not in _VALID_KINDS:
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    duration = _DURATIONS[kind]
    total = int(round(_SAMPLE_RATE * duration))
    buf = [0.0] * total

    if kind == "pomodoro_chime":
        # C5 - E5 - G5 - C6 柔和泛音风铃三和弦（0.82s，指数柔衰）
        notes = (
            (0.00, 523.25, 0.36, 4.6),
            (0.08, 659.25, 0.34, 4.8),
            (0.16, 783.99, 0.33, 5.0),
            (0.25, 1046.50, 0.38, 4.5),
        )
        for onset, freq, amp, decay in notes:
            _add_bell_note(buf, onset, freq, amp, decay, harmonic2=0.20, shimmer=0.06)
    elif kind == "agenda_bell":
        # 清脆温和双响小铜铃（0.52s）
        _add_bell_note(buf, 0.00, 880.00, 0.44, 10.5, attack_sec=0.004, harmonic2=0.26, shimmer=0.08)
        _add_bell_note(buf, 0.18, 1174.66, 0.48, 8.2, attack_sec=0.004, harmonic2=0.22, shimmer=0.07)
    elif kind == "lot_shake":
        # 轻柔短促竹签轻碰声（0.32s）
        rng = random.Random(20260309)
        taps = (
            (0.015, 760.0, 0.42),
            (0.075, 1040.0, 0.34),
            (0.130, 890.0, 0.48),
            (0.195, 1210.0, 0.36),
            (0.250, 960.0, 0.30),
        )
        for onset, base_f, amp in taps:
            start_idx = int(onset * _SAMPLE_RATE)
            tap_len = int(0.042 * _SAMPLE_RATE)
            lp = 0.0
            for offset in range(tap_len):
                idx = start_idx + offset
                if idx >= total:
                    break
                dt = offset / _SAMPLE_RATE
                env = math.exp(-75.0 * dt) * min(1.0, (offset + 1) / 14.0)
                lp = 0.62 * lp + 0.38 * rng.uniform(-1.0, 1.0)
                wood = (
                    0.68 * math.sin(math.tau * base_f * dt)
                    + 0.24 * math.sin(math.tau * (base_f * 1.62) * dt)
                    + 0.18 * lp
                )
                buf[idx] += amp * env * wood
    elif kind == "lot_great":
        # 亮丽上行五声星铃琶音（0.78s）
        notes = (
            (0.00, 523.25, 0.28, 6.2),
            (0.07, 587.33, 0.29, 6.0),
            (0.14, 659.25, 0.31, 5.8),
            (0.21, 783.99, 0.33, 5.6),
            (0.28, 880.00, 0.34, 5.4),
            (0.36, 1046.50, 0.42, 4.6),
        )
        for onset, freq, amp, decay in notes:
            _add_bell_note(buf, onset, freq, amp, decay, attack_sec=0.004, harmonic2=0.24, shimmer=0.09)
    else:
        # gift_ding：单声温暖叮咚提示（0.26s）
        _add_bell_note(buf, 0.00, 659.25, 0.40, 14.0, attack_sec=0.004, harmonic2=0.18, shimmer=0.04)
        _add_bell_note(buf, 0.052, 987.77, 0.46, 11.5, attack_sec=0.004, harmonic2=0.20, shimmer=0.05)

    if cancel_event is not None and cancel_event.is_set():
        return None

    # 归一化峰值并做尾部柔化淡出，杜绝爆音与截断咔嗒声。
    peak = max((abs(v) for v in buf), default=0.0)
    scale = (0.78 / peak) if peak > 0.78 else 1.0
    fade_len = min(total // 8, int(0.025 * _SAMPLE_RATE))
    out = array.array("h", [0] * total)
    for idx in range(total):
        val = buf[idx] * scale
        if fade_len > 0 and idx >= total - fade_len:
            val *= (total - 1 - idx) / max(1, fade_len)
        clamped = max(-0.92, min(0.92, val))
        out[idx] = int(clamped * 32767)
    return out


def ensure_sfx_wav(cache_dir, kind: str, cancel_event: threading.Event | None = None) -> Path | None:
    """惰性合成并原子写盘指定微音效 WAV（并发单飞去重 + 可取消）。"""
    path = _sfx_wav_path(cache_dir, kind)
    if path is None:
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    if _is_wav_ready(path):
        return path

    folder = path.parent
    key = path.resolve()
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return None
        with _BUILD_LOCK:
            if _is_wav_ready(path):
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
            if _is_wav_ready(path):
                return path
            continue

        temp = folder / f".{kind}_v1.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        temp_created = False
        replaced = False
        try:
            samples = _synthesize_sfx(kind, cancel_event=cancel_event)
            if samples is None or (cancel_event is not None and cancel_event.is_set()):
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


class UiSfxPlayer:
    """独立轻量 UI 微音效异步播放器，零阻塞 GUI 主线程且与语音/白噪音通道隔离。"""

    def __init__(self, cache_dir):
        self.cache_dir = _resolve_cache_dir(cache_dir)
        self.player = None
        self._lock = threading.RLock()
        self._closed = False
        self._play_gen = 0
        self._workers: set[threading.Thread] = set()
        self._active_cancels: set[threading.Event] = set()

    def wav_path(self, kind: str) -> Path | None:
        return _sfx_wav_path(self.cache_dir, kind)

    def _ensure_player_locked(self):
        if self.player is None:
            try:
                self.player = native.VoicePlayer(alias_prefix="miku_sfx_")
            except Exception:
                self.player = None
        return self.player

    def _dispatch_play(self, path: Path, volume: int, gen: int) -> bool:
        with self._lock:
            if self._closed or gen != self._play_gen:
                return False
            player = self._ensure_player_locked()
        if player is None:
            return False
        try:
            if hasattr(player, "play_async"):
                return bool(player.play_async(path, volume, repeat=False))
            return bool(player.play(path, volume, repeat=False))
        except Exception:
            return False

    def _prepare_and_play(self, kind: str, volume: int, gen: int, cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            return
        try:
            path = ensure_sfx_wav(self.cache_dir, kind, cancel_event=cancel_event)
        except Exception:
            path = None
        if path is None or cancel_event.is_set():
            return
        self._dispatch_play(path, volume, gen)

    def play(self, kind: str, *, enabled: bool = True, volume: int = 55) -> bool:
        """异步播放指定 UI 微音效；禁用、静音、未知类型或无音频环境时安全返回 False。"""
        if not enabled or kind not in _VALID_KINDS:
            return False
        try:
            vol = max(0, min(100, int(volume)))
        except (TypeError, ValueError):
            return False
        if vol <= 0:
            return False
        with self._lock:
            if self._closed:
                return False
            if not native.IS_WINDOWS:
                return False
            self._play_gen += 1
            gen = self._play_gen
            cached = _sfx_wav_path(self.cache_dir, kind)
            ready = _is_wav_ready(cached)
        if ready and cached is not None:
            return self._dispatch_play(cached, vol, gen)

        cancel_event = threading.Event()

        def _runner():
            try:
                self._prepare_and_play(kind, vol, gen, cancel_event)
            finally:
                with self._lock:
                    self._workers.discard(threading.current_thread())
                    self._active_cancels.discard(cancel_event)

        worker = threading.Thread(target=_runner, name=f"MikuSfxSynth-{kind}", daemon=True)
        with self._lock:
            if self._closed or gen != self._play_gen:
                return False
            self._active_cancels.add(cancel_event)
            self._workers.add(worker)
        worker.start()
        return True

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """等待在途后台微音效合成线程完成（主要供单元测试使用）。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                workers = list(self._workers)
            alive = [w for w in workers if w.is_alive()]
            if not alive:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            alive[0].join(timeout=min(0.1, remaining))

    def close(self) -> None:
        """停止并释放微音效播放器与在途后台合成任务。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._play_gen += 1
            cancels = list(self._active_cancels)
            player, self.player = self.player, None
        for ev in cancels:
            ev.set()
        if player is not None:
            try:
                player.close()
            except Exception as exc:
                log_exception_throttled("ui_sfx", "player_close", exc, context="关闭微音效底层播放器失败")
        self.wait_idle(timeout=0.5)

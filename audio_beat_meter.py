"""纯 Python 低频底鼓踩点分析器（零 numpy）与 Windows WASAPI Loopback 按需本地节拍采集器。

隐私与资源边界：
- 严格按需启停：仅在唱歌模式且外部音乐播放器播放时启动，切离/暂停/静音/隐藏/退出立即停止并释放全部 COM 对象；
- 全程在内存中仅做低频能量包络与鼓点突增分析，绝不保存、录制或上传任何音频样本；
- 任何设备不可用、音频热拔插或非 Windows 环境均静默捕获并回退 (None, 0.0)，绝不崩溃。
"""
from __future__ import annotations

from array import array
from collections import deque
import ctypes
from ctypes import wintypes
import math
import os
import threading
import time
import uuid

from miku_core.runtime_log import log_exception_throttled


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


INTENSITY_TIERS: tuple[str, ...] = ("ballad", "groovy", "chorus")
TIER_MOTION_GAINS: dict[str, float] = {
    "ballad": 0.72,
    "groovy": 1.00,
    "chorus": 1.25,
}


class SongIntensityTracker:
    """基于 4.0s 滑动窗与滞回防抖的唱歌三档曲风动态追踪器（纯标准库，零 PySide6/numpy）。

    持续追踪 4.0s 滑动窗内的能量均值 ``energy_ema`` 与节拍密度 ``beats_per_sec``，
    结合上升/下降双阈值与 ``min_hold = 2.8s`` 最小驻留时间，平滑输出：
    - ``tier`` ∈ ``{"ballad", "groovy", "chorus"}``（抒情慢歌 / 轻快中速 / 高能副歌）
    - ``intensity`` ∈ ``[0.0, 1.0]``（平滑过渡能量标量）
    - ``motion_gain`` ∈ ``[0.72, 1.25]``（平滑动作幅度增益）
    """

    WINDOW_SECONDS = 4.0
    MIN_HOLD_SECONDS = 2.8
    BEAT_REFRACTORY_SECONDS = 0.18
    SUSTAINED_BEAT_INTERVAL = 0.32

    # 上升/下降双阈值滞回带，防止临界区间来回抖动切档
    UP_TO_GROOVY = 0.34
    DOWN_TO_BALLAD = 0.24
    UP_TO_CHORUS = 0.66
    DOWN_TO_GROOVY = 0.54

    def __init__(
        self,
        *,
        window_sec: float = WINDOW_SECONDS,
        min_hold: float = MIN_HOLD_SECONDS,
    ):
        self.window_sec = max(1.0, float(window_sec))
        self.min_hold = max(0.0, float(min_hold))
        self.reset()

    def reset(self) -> None:
        self._clock = 0.0
        self._last_now: float | None = None
        self._energy_ema = 0.0
        self._energy_samples: deque[tuple[float, float, float]] = deque()
        self._beat_times: deque[float] = deque()
        self._last_beat_t = -1e9
        self._prev_beat_pulse = 0.0
        self._intensity = 0.0
        self._tier = "ballad"
        self._tier_changed_at = 0.0
        self._motion_gain = TIER_MOTION_GAINS["ballad"]

    @property
    def tier(self) -> str:
        return self._tier

    @property
    def intensity(self) -> float:
        return self._intensity

    @property
    def energy_ema(self) -> float:
        return self._energy_ema

    @property
    def beats_per_sec(self) -> float:
        cutoff = self._clock - self.window_sec
        while self._beat_times and self._beat_times[0] < cutoff:
            self._beat_times.popleft()
        return len(self._beat_times) / self.window_sec

    @property
    def motion_gain(self) -> float:
        return self._motion_gain

    def state(self) -> tuple[str, float]:
        return self._tier, self._intensity

    def update(
        self,
        sound_level: float | None,
        beat_pulse: float = 0.0,
        *,
        dt: float | None = None,
        now: float | None = None,
        beat_onset: bool | None = None,
    ) -> tuple[str, float]:
        """推进一帧音频采样并更新三档曲风与平滑过渡标量，返回 ``(tier, intensity)``。"""
        if dt is not None:
            try:
                step = float(dt)
                if not math.isfinite(step):
                    step = 0.0
            except (TypeError, ValueError):
                step = 0.0
            step = _clamp(step, 0.0, 10.0)
            self._clock += step
            if now is not None:
                self._last_now = float(now)
        else:
            ts = time.monotonic() if now is None else float(now)
            if not math.isfinite(ts):
                step = 0.0
            elif self._last_now is None:
                step = 0.0
                self._last_now = ts
            else:
                raw_dt = ts - self._last_now
                self._last_now = ts
                step = _clamp(raw_dt, 0.0, 10.0) if raw_dt > 0.0 else 0.0
                self._clock += step

        if sound_level is None:
            lvl = 0.0
        else:
            try:
                raw_lvl = float(sound_level)
                lvl = _clamp(raw_lvl, 0.0, 1.0) if math.isfinite(raw_lvl) else 0.0
            except (TypeError, ValueError):
                lvl = 0.0

        try:
            raw_bp = float(beat_pulse or 0.0)
            bp = _clamp(raw_bp, 0.0, 1.0) if math.isfinite(raw_bp) else 0.0
        except (TypeError, ValueError):
            bp = 0.0

        # 1) 4.0s 滑动窗裁剪
        cutoff = self._clock - self.window_sec
        while self._beat_times and self._beat_times[0] < cutoff:
            self._beat_times.popleft()
        while self._energy_samples and self._energy_samples[0][0] < cutoff:
            self._energy_samples.popleft()

        # 2) 记录鼓点事件（带不应期防同一底鼓重复计数，同时兼容外部脉冲突增与持续高脉冲）
        if step > 0.0 or beat_onset is True:
            since_last = self._clock - self._last_beat_t
            detected = False
            if beat_onset is True:
                detected = since_last >= self.BEAT_REFRACTORY_SECONDS
            elif beat_onset is None and bp >= 0.35:
                rising = (bp > self._prev_beat_pulse + 0.06) or (self._prev_beat_pulse < 0.28)
                sustained = (bp >= 0.65) and (since_last >= self.SUSTAINED_BEAT_INTERVAL)
                detected = (rising and since_last >= self.BEAT_REFRACTORY_SECONDS) or sustained
            if detected:
                self._beat_times.append(self._clock)
                self._last_beat_t = self._clock
        self._prev_beat_pulse = bp

        # 3) 4.0s 滑动窗能量均值与指数平滑 energy_ema
        if step > 0.0:
            self._energy_samples.append((self._clock, lvl, step))
            ema_tau = self.window_sec * 0.28
            alpha_e = 1.0 - math.exp(-step / max(0.2, ema_tau))
            self._energy_ema += (lvl - self._energy_ema) * alpha_e
            if self._energy_ema < 0.002 and lvl <= 0.0:
                self._energy_ema = 0.0
            self._energy_ema = _clamp(self._energy_ema, 0.0, 1.0)

        bps = len(self._beat_times) / self.window_sec
        norm_bps = _clamp(bps / 3.0, 0.0, 1.0)
        # 滑动窗加权平均能量与 EMA 融合，提升 4 秒窗口代表性
        if self._energy_samples:
            w_sum = sum(w for _, _, w in self._energy_samples)
            win_energy = (sum(v * w for _, v, w in self._energy_samples) / w_sum) if w_sum > 1e-6 else self._energy_ema
        else:
            win_energy = self._energy_ema
        blended_energy = 0.65 * self._energy_ema + 0.35 * win_energy
        raw_score = _clamp(0.60 * blended_energy + 0.40 * norm_bps, 0.0, 1.0)

        # 4) 平滑 intensity ∈ [0.0, 1.0]
        if step > 0.0:
            int_tau = 0.55 if raw_score >= self._intensity else 0.80
            alpha_i = 1.0 - math.exp(-step / int_tau)
            self._intensity += (raw_score - self._intensity) * alpha_i
            if raw_score <= 0.001 and self._intensity < 0.004:
                self._intensity = 0.0
            self._intensity = _clamp(self._intensity, 0.0, 1.0)

            # 5) 滞回防抖（最小驻留 min_hold=2.8s + 上升/下降双阈值）
            held_for = self._clock - self._tier_changed_at
            if held_for >= self.min_hold - 1e-9:
                desired = self._tier
                if self._tier == "ballad":
                    if self._intensity >= self.UP_TO_CHORUS:
                        desired = "chorus"
                    elif self._intensity >= self.UP_TO_GROOVY:
                        desired = "groovy"
                elif self._tier == "groovy":
                    if self._intensity >= self.UP_TO_CHORUS:
                        desired = "chorus"
                    elif self._intensity <= self.DOWN_TO_BALLAD:
                        desired = "ballad"
                elif self._tier == "chorus":
                    if self._intensity <= self.DOWN_TO_BALLAD:
                        desired = "ballad"
                    elif self._intensity <= self.DOWN_TO_GROOVY:
                        desired = "groovy"
                if desired != self._tier:
                    self._tier = desired
                    self._tier_changed_at = self._clock

            # 6) 平滑调制幅度增益（ballad: 0.72× / groovy: 1.00× / chorus: 1.25×）
            target_gain = TIER_MOTION_GAINS[self._tier]
            alpha_g = 1.0 - math.exp(-step / 0.65)
            self._motion_gain += (target_gain - self._motion_gain) * alpha_g
            self._motion_gain = _clamp(self._motion_gain, TIER_MOTION_GAINS["ballad"], TIER_MOTION_GAINS["chorus"])

        return self._tier, self._intensity


class BeatAnalyzer:
    """纯 Python 实时底鼓节拍分析器（零 numpy 依赖）。

    处理管线：
      立体声/多声道 PCM -> 盒式抗混叠下采样至 ~2000Hz -> 二阶级联 150Hz 低通滤波提取底鼓低频能量
      -> 短时能量突增对比平滑背景能量产出 beat_pulse ∈ [0, 1] + 自适应 AGC 归一化 sound_level ∈ [0, 1]
      -> 静默态平滑衰减归零。
    """

    _TARGET_RATE = 2000.0
    _LPF_CUTOFF_HZ = 150.0
    _SUBFRAME_SEC = 0.020
    _SILENCE_RMS = 0.0015
    _BASS_GATE_RMS = 0.015

    def __init__(self, sample_rate: int = 48000):
        self.sample_rate = max(4000, int(sample_rate or 48000))
        self._decim = max(1, int(round(self.sample_rate / self._TARGET_RATE)))
        self._eff_rate = self.sample_rate / float(self._decim)
        self._lpf_alpha = 1.0 - math.exp(-2.0 * math.pi * self._LPF_CUTOFF_HZ / self._eff_rate)
        self._max_hop = max(8, int(round(self._eff_rate * self._SUBFRAME_SEC)))
        self._intensity_tracker = SongIntensityTracker()
        self.reset()

    def reset(self) -> None:
        self._lp1 = 0.0
        self._lp2 = 0.0
        self._bg_bass = 0.0
        self._agc_peak = 0.08
        self._sound_level = 0.0
        self._beat_pulse = 0.0
        self._since_beat = 1.0
        self._intensity_tracker.reset()

    @property
    def beat_pulse(self) -> float:
        return self._beat_pulse

    @property
    def sound_level(self) -> float:
        return self._sound_level

    @property
    def intensity_tracker(self) -> SongIntensityTracker:
        return self._intensity_tracker

    @property
    def intensity_tier(self) -> str:
        return self._intensity_tracker.tier

    @property
    def intensity(self) -> float:
        return self._intensity_tracker.intensity

    def sample(self) -> tuple[float, float]:
        return self._sound_level, self._beat_pulse

    def decay(self, dt: float) -> tuple[float, float]:
        """静音或无新数据包时平滑衰减能量与鼓点脉冲至 0.0。"""
        step = max(0.0, min(0.5, float(dt or 0.0)))
        if step <= 0.0:
            return self._sound_level, self._beat_pulse
        self._since_beat += step
        self._sound_level *= math.exp(-step / 0.10)
        if self._sound_level < 0.005:
            self._sound_level = 0.0
        self._beat_pulse *= math.exp(-step / 0.085)
        if self._beat_pulse < 0.008:
            self._beat_pulse = 0.0
        self._bg_bass *= math.exp(-step / 0.45)
        if self._bg_bass < 1e-7:
            self._bg_bass = 0.0
        self._agc_peak = max(0.08, self._agc_peak * math.exp(-step / 3.0))
        self._intensity_tracker.update(self._sound_level, self._beat_pulse, dt=step, beat_onset=False)
        return self._sound_level, self._beat_pulse

    def _downsample_mono(self, samples, channels: int, scale: float) -> list[float]:
        ch = max(1, int(channels or 1))
        total = len(samples)
        n_frames = total // ch
        if n_frames <= 0:
            return []
        decim = self._decim
        # 优先采用单声道切片（立体声取左右等权，多声道取前 2 声道）+ 盒式均化降采样，消除高频混叠
        if ch == 1:
            mono = samples
        elif ch == 2:
            left = samples[0 : n_frames * 2 : 2]
            right = samples[1 : n_frames * 2 : 2]
            # 对块做 C 级 sum() 均化，避免逐帧 Python 循环
            out: list[float] = []
            inv_block = (0.5 * scale) / float(decim)
            full_blocks = n_frames // decim
            for b in range(full_blocks):
                start = b * decim
                end = start + decim
                out.append((sum(left[start:end]) + sum(right[start:end])) * inv_block)
            rem = n_frames - full_blocks * decim
            if rem > 0:
                start = full_blocks * decim
                out.append((sum(left[start:n_frames]) + sum(right[start:n_frames])) * (0.5 * scale / rem))
            return out
        else:
            left = samples[0 : n_frames * ch : ch]
            right = samples[1 : n_frames * ch : ch]
            out = []
            inv_block = (0.5 * scale) / float(decim)
            full_blocks = n_frames // decim
            for b in range(full_blocks):
                start = b * decim
                end = start + decim
                out.append((sum(left[start:end]) + sum(right[start:end])) * inv_block)
            rem = n_frames - full_blocks * decim
            if rem > 0:
                start = full_blocks * decim
                out.append((sum(left[start:n_frames]) + sum(right[start:n_frames])) * (0.5 * scale / rem))
            return out

        out = []
        inv_block = scale / float(decim)
        full_blocks = n_frames // decim
        for b in range(full_blocks):
            start = b * decim
            out.append(sum(mono[start : start + decim]) * inv_block)
        rem = n_frames - full_blocks * decim
        if rem > 0:
            start = full_blocks * decim
            out.append(sum(mono[start:n_frames]) * (scale / rem))
        return out

    def _consume_decimated(self, decimated: list[float]) -> tuple[float, float]:
        if not decimated:
            return self._sound_level, self._beat_pulse

        alpha = self._lpf_alpha
        lp1 = self._lp1
        lp2 = self._lp2
        hop = self._max_hop
        n = len(decimated)
        eff_rate = self._eff_rate

        pos = 0
        while pos < n:
            end = min(n, pos + hop)
            count = end - pos
            dt = count / eff_rate
            full_sq = 0.0
            bass_sq = 0.0
            for i in range(pos, end):
                x = decimated[i]
                if not math.isfinite(x):
                    x = 0.0
                full_sq += x * x
                lp1 += alpha * (x - lp1)
                lp2 += alpha * (lp1 - lp2)
                bass_sq += lp2 * lp2
            pos = end

            rms = math.sqrt(full_sq / count)
            bass_energy = bass_sq / count
            bass_rms = math.sqrt(bass_energy)
            self._since_beat += dt

            if rms < self._SILENCE_RMS:
                # 静默段平滑衰减至 0
                self._sound_level *= math.exp(-dt / 0.095)
                if self._sound_level < 0.005:
                    self._sound_level = 0.0
                self._beat_pulse *= math.exp(-dt / 0.085)
                if self._beat_pulse < 0.008:
                    self._beat_pulse = 0.0
                self._bg_bass *= math.exp(-dt / 0.45)
                if self._bg_bass < 1e-7:
                    self._bg_bass = 0.0
                self._agc_peak = max(0.08, self._agc_peak * math.exp(-dt / 3.0))
                self._intensity_tracker.update(self._sound_level, self._beat_pulse, dt=dt, beat_onset=False)
                continue

            # 自适应 AGC 归一化总电平
            if rms > self._agc_peak:
                agc_alpha = 1.0 - math.exp(-dt / 0.08)
                self._agc_peak += (rms - self._agc_peak) * agc_alpha
            else:
                self._agc_peak = max(0.08, self._agc_peak * math.exp(-dt / 3.2))
            norm = _clamp(rms / max(0.06, self._agc_peak), 0.0, 1.0)
            target_level = _clamp(norm ** 0.72, 0.0, 1.0)
            lvl_tau = 0.028 if target_level > self._sound_level else 0.13
            self._sound_level += (target_level - self._sound_level) * (1.0 - math.exp(-dt / lvl_tau))
            self._sound_level = _clamp(self._sound_level, 0.0, 1.0)

            # 底鼓低频能量突增检测：与平滑背景能量对比
            ref_bg = max(self._bg_bass, 0.00035)
            threshold = ref_bg * 1.38
            onset = 0.0
            if bass_rms >= self._BASS_GATE_RMS and bass_energy > threshold:
                excess = (bass_energy - threshold) / max(threshold, 0.0012)
                onset = _clamp(1.0 - math.exp(-excess * 0.72), 0.0, 1.0)
                if onset >= 0.25:
                    self._since_beat = 0.0

            pulse_decay = math.exp(-dt / 0.13)
            self._beat_pulse = _clamp(max(self._beat_pulse * pulse_decay, onset), 0.0, 1.0)
            if self._beat_pulse < 0.008:
                self._beat_pulse = 0.0

            # 更新平滑低频背景能量（上升稍慢以防吃掉正在发生的鼓点，回落适中跟上乐句切换）
            bg_tau = 0.50 if bass_energy > self._bg_bass else 0.35
            self._bg_bass += (bass_energy - self._bg_bass) * (1.0 - math.exp(-dt / bg_tau))
            self._intensity_tracker.update(
                self._sound_level,
                self._beat_pulse,
                dt=dt,
                beat_onset=(onset >= 0.25),
            )

        self._lp1 = lp1
        self._lp2 = lp2
        return self._sound_level, self._beat_pulse

    def push_pcm_float32(self, samples, channels: int = 2) -> tuple[float, float]:
        """输入 float32 PCM（支持 bytes/memoryview 或 float 序列），返回 (sound_level, beat_pulse)。"""
        if not samples:
            return self._sound_level, self._beat_pulse
        if isinstance(samples, (bytes, bytearray, memoryview)):
            raw = memoryview(samples)
            usable = (raw.nbytes // 4) * 4
            if usable <= 0:
                return self._sound_level, self._beat_pulse
            arr = array("f")
            arr.frombytes(raw[:usable])
            seq = arr
        else:
            seq = samples
        decimated = self._downsample_mono(seq, channels, 1.0)
        return self._consume_decimated(decimated)

    def push_pcm_int16(self, raw_bytes, channels: int = 2) -> tuple[float, float]:
        """输入 int16 LE PCM（支持 bytes/memoryview 或 int 序列），返回 (sound_level, beat_pulse)。"""
        if not raw_bytes:
            return self._sound_level, self._beat_pulse
        if isinstance(raw_bytes, (bytes, bytearray, memoryview)):
            raw = memoryview(raw_bytes)
            usable = (raw.nbytes // 2) * 2
            if usable <= 0:
                return self._sound_level, self._beat_pulse
            arr = array("h")
            arr.frombytes(raw[:usable])
            seq = arr
        else:
            seq = raw_bytes
        decimated = self._downsample_mono(seq, channels, 1.0 / 32768.0)
        return self._consume_decimated(decimated)


# ---------------------------------------------------------------------------
# Pure ctypes Windows Core Audio (WASAPI Loopback) — zero C# / numpy usage.
# ---------------------------------------------------------------------------

from miku_core.win_com_utils import (
    CLSCTX_ALL as _CLSCTX_ALL,
    COINIT_MULTITHREADED as _COINIT_MULTITHREADED,
    GUID as _GUID,
    S_FALSE as _S_FALSE,
    S_OK as _S_OK,
    WAVEFORMATEX as _WAVEFORMATEX,
    WAVEFORMATEXTENSIBLE as _WAVEFORMATEXTENSIBLE,
    com_method as _com_method,
    com_mta_scope,
    com_release as _com_release,
    load_ole32,
    make_guid as _make_guid,
)

_CLSID_MMDeviceEnumerator = _make_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = _make_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioClient = _make_guid("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
_IID_IAudioCaptureClient = _make_guid("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
_SUBTYPE_IEEE_FLOAT_BYTES = uuid.UUID("{00000003-0000-0010-8000-00AA00389B71}").bytes_le
_SUBTYPE_PCM_BYTES = uuid.UUID("{00000001-0000-0010-8000-00AA00389B71}").bytes_le

_ERENDER = 0
_ECONSOLE = 0
_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2
_WAVE_FORMAT_PCM = 1
_WAVE_FORMAT_IEEE_FLOAT = 3
_WAVE_FORMAT_EXTENSIBLE = 0xFFFE
_LOOP_INTERVAL_SEC = 1.0 / 30.0

_ole32 = load_ole32()


def _inspect_mix_format(pwfx_addr: int) -> tuple[str, int, int, int]:
    """解析 WASAPI GetMixFormat 返回的 WAVEFORMATEX，返回 (sample_kind, sample_rate, channels, block_align)。"""
    fmt = _WAVEFORMATEX.from_address(pwfx_addr)
    sample_rate = max(4000, int(fmt.nSamplesPerSec))
    channels = max(1, int(fmt.nChannels))
    bits = int(fmt.wBitsPerSample)
    block_align = max(channels * max(1, bits // 8), int(fmt.nBlockAlign))
    tag = int(fmt.wFormatTag)
    if tag == _WAVE_FORMAT_IEEE_FLOAT and bits == 32:
        return "float32", sample_rate, channels, block_align
    if tag == _WAVE_FORMAT_PCM and bits == 16:
        return "int16", sample_rate, channels, block_align
    if tag == _WAVE_FORMAT_EXTENSIBLE and int(fmt.cbSize) >= 22:
        ext = _WAVEFORMATEXTENSIBLE.from_address(pwfx_addr)
        sub_bytes = bytes(ext.SubFormat)
        if sub_bytes == _SUBTYPE_IEEE_FLOAT_BYTES and bits == 32:
            return "float32", sample_rate, channels, block_align
        if sub_bytes == _SUBTYPE_PCM_BYTES and bits == 16:
            return "int16", sample_rate, channels, block_align
    return "unsupported", sample_rate, channels, block_align


class WasapiLoopbackBeatMeter:
    """Windows WASAPI Loopback 按需实时鼓点与响度采集器。

    仅在 start() 后开启 30Hz 后台采集线程，stop() 立即释放全部 COM 对象与线程资源。
    非 Windows 或任何音频设备异常一律静默降级为 available=False，sample() 返回 (None, 0.0)。
    """

    def __init__(self, *, analyzer: BeatAnalyzer | None = None):
        self._analyzer = analyzer
        self._lock = threading.Lock()
        self._stop_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._available = False
        self._level: float | None = None
        self._beat_pulse: float = 0.0
        self._intensity_tier: str = "ballad"
        self._intensity: float = 0.0
        self._updated_at: float = 0.0

    @property
    def available(self) -> bool:
        with self._lock:
            return self._available

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def start(self) -> bool:
        """按需启动 WASAPI Loopback 后台采样线程；非 Windows 或无 COM 时返回 False 且不崩溃。"""
        if os.name != "nt" or _ole32 is None:
            with self._lock:
                self._available = False
                self._running = False
                self._level = None
                self._beat_pulse = 0.0
            return False

        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True
            stop_ev = threading.Event()
            self._stop_event = stop_ev
            self._running = True
            self._available = False
            self._level = None
            self._beat_pulse = 0.0
            self._intensity_tier = "ballad"
            self._intensity = 0.0
            self._updated_at = 0.0
            thread = threading.Thread(
                target=self._capture_loop,
                args=(stop_ev,),
                name="MikuWasapiBeatMeter",
                daemon=True,
            )
            self._thread = thread
        try:
            thread.start()
            return True
        except Exception:
            with self._lock:
                self._running = False
                self._available = False
                self._stop_event = None
                self._thread = None
            return False

    def stop(self) -> None:
        """立即停止后台采集并确保 COM 对象被释放，可重复安全调用。"""
        with self._lock:
            stop_ev, self._stop_event = self._stop_event, None
            thread, self._thread = self._thread, None
            self._running = False
            self._available = False
            self._level = None
            self._beat_pulse = 0.0
            self._intensity_tier = "ballad"
            self._intensity = 0.0
            self._updated_at = 0.0
        if stop_ev is not None:
            stop_ev.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.5)

    close = stop

    def sample(self, now: float | None = None) -> tuple[float | None, float]:
        """返回 (sound_level, beat_pulse)；不可用或未运行时返回 (None, 0.0)。"""
        with self._lock:
            if not self._running or not self._available or self._level is None:
                return None, 0.0
            ts = time.monotonic() if now is None else float(now)
            if self._updated_at > 0.0 and (ts - self._updated_at) > 0.8:
                return None, 0.0
            return self._level, self._beat_pulse

    def sample_intensity(self, now: float | None = None) -> tuple[str, float]:
        """返回当前实时分析器追踪到的 (intensity_tier, intensity)；不可用或未运行时返回 ('ballad', 0.0)。"""
        with self._lock:
            if not self._running or not self._available or self._level is None:
                return "ballad", 0.0
            ts = time.monotonic() if now is None else float(now)
            if self._updated_at > 0.0 and (ts - self._updated_at) > 0.8:
                return "ballad", 0.0
            return self._intensity_tier, self._intensity

    def _capture_loop(self, stop_event: threading.Event) -> None:
        ole32 = _ole32
        enum_ptr = ctypes.c_void_p()
        dev_ptr = ctypes.c_void_p()
        client_ptr = ctypes.c_void_p()
        capture_ptr = ctypes.c_void_p()
        pwfx = ctypes.c_void_p()
        started_client = False
        try:
            with com_mta_scope(ole32) as (com_ok, _hr_init):
                if not com_ok:
                    return
                try:
                    hr = ole32.CoCreateInstance(
                        ctypes.byref(_CLSID_MMDeviceEnumerator),
                        None,
                        _CLSCTX_ALL,
                        ctypes.byref(_IID_IMMDeviceEnumerator),
                        ctypes.byref(enum_ptr),
                    )
                    if hr != _S_OK or not enum_ptr.value:
                        return

                    # IMMDeviceEnumerator::GetDefaultAudioEndpoint (vtable index 4)
                    hr = _com_method(
                        enum_ptr, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
                    )(enum_ptr, _ERENDER, _ECONSOLE, ctypes.byref(dev_ptr))
                    if hr != _S_OK or not dev_ptr.value:
                        return

                    # IMMDevice::Activate (vtable index 3)
                    hr = _com_method(
                        dev_ptr,
                        3,
                        ctypes.c_long,
                        ctypes.POINTER(_GUID),
                        wintypes.DWORD,
                        ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p),
                    )(dev_ptr, ctypes.byref(_IID_IAudioClient), _CLSCTX_ALL, None, ctypes.byref(client_ptr))
                    if hr != _S_OK or not client_ptr.value:
                        return

                    # IAudioClient::GetMixFormat (vtable index 8)
                    hr = _com_method(client_ptr, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                        client_ptr, ctypes.byref(pwfx)
                    )
                    if hr != _S_OK or not pwfx.value:
                        return

                    sample_kind, sample_rate, channels, block_align = _inspect_mix_format(int(pwfx.value))
                    if sample_kind == "unsupported":
                        return

                    # IAudioClient::Initialize (vtable index 3)
                    hr = _com_method(
                        client_ptr,
                        3,
                        ctypes.c_long,
                        ctypes.c_int,
                        wintypes.DWORD,
                        ctypes.c_int64,
                        ctypes.c_int64,
                        ctypes.c_void_p,
                        ctypes.c_void_p,
                    )(
                        client_ptr,
                        _AUDCLNT_SHAREMODE_SHARED,
                        _AUDCLNT_STREAMFLAGS_LOOPBACK,
                        1_000_000,  # 100ms buffer
                        0,
                        pwfx,
                        None,
                    )
                    if hr != _S_OK:
                        return

                    # IAudioClient::GetService (vtable index 14)
                    hr = _com_method(
                        client_ptr,
                        14,
                        ctypes.c_long,
                        ctypes.POINTER(_GUID),
                        ctypes.POINTER(ctypes.c_void_p),
                    )(client_ptr, ctypes.byref(_IID_IAudioCaptureClient), ctypes.byref(capture_ptr))
                    if hr != _S_OK or not capture_ptr.value:
                        return

                    # IAudioClient::Start (vtable index 10)
                    hr = _com_method(client_ptr, 10, ctypes.c_long)(client_ptr)
                    if hr != _S_OK:
                        return
                    started_client = True

                    analyzer = self._analyzer if self._analyzer is not None else BeatAnalyzer(sample_rate=sample_rate)
                    if analyzer.sample_rate != sample_rate:
                        analyzer = BeatAnalyzer(sample_rate=sample_rate)
                    else:
                        analyzer.reset()

                    get_next_packet = _com_method(capture_ptr, 5, ctypes.c_long, ctypes.POINTER(wintypes.UINT))
                    get_buffer = _com_method(
                        capture_ptr,
                        3,
                        ctypes.c_long,
                        ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.UINT),
                        ctypes.POINTER(wintypes.DWORD),
                        ctypes.POINTER(ctypes.c_uint64),
                        ctypes.POINTER(ctypes.c_uint64),
                    )
                    release_buffer = _com_method(capture_ptr, 4, ctypes.c_long, wintypes.UINT)

                    with self._lock:
                        if not stop_event.is_set() and self._running and self._stop_event is stop_event:
                            self._available = True
                            self._level = 0.0
                            self._beat_pulse = 0.0
                            self._updated_at = time.monotonic()

                    last_tick = time.monotonic()
                    while not stop_event.is_set():
                        now = time.monotonic()
                        got_packet = False
                        packet_len = wintypes.UINT(0)
                        hr = get_next_packet(capture_ptr, ctypes.byref(packet_len))
                        if hr < 0:
                            break

                        while packet_len.value > 0 and not stop_event.is_set():
                            data_ptr = ctypes.c_void_p()
                            num_frames = wintypes.UINT(0)
                            flags = wintypes.DWORD(0)
                            dev_pos = ctypes.c_uint64(0)
                            qpc_pos = ctypes.c_uint64(0)
                            hr = get_buffer(
                                capture_ptr,
                                ctypes.byref(data_ptr),
                                ctypes.byref(num_frames),
                                ctypes.byref(flags),
                                ctypes.byref(dev_pos),
                                ctypes.byref(qpc_pos),
                            )
                            if hr < 0:
                                packet_len.value = 0
                                stop_event.set()
                                break
                            try:
                                n_frames = int(num_frames.value)
                                if n_frames > 0:
                                    got_packet = True
                                    if (flags.value & _AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value:
                                        analyzer.decay(n_frames / float(sample_rate))
                                    else:
                                        byte_len = n_frames * block_align
                                        raw = ctypes.string_at(data_ptr.value, byte_len)
                                        if sample_kind == "float32":
                                            analyzer.push_pcm_float32(raw, channels=channels)
                                        elif sample_kind == "int16":
                                            analyzer.push_pcm_int16(raw, channels=channels)
                            finally:
                                release_buffer(capture_ptr, num_frames.value)

                            if stop_event.is_set():
                                break
                            packet_len.value = 0
                            hr = get_next_packet(capture_ptr, ctypes.byref(packet_len))
                            if hr < 0:
                                stop_event.set()
                                break

                        if not got_packet and not stop_event.is_set():
                            analyzer.decay(max(0.0, now - last_tick))
                        last_tick = now

                        lvl, pulse = analyzer.sample()
                        tier, intensity_val = analyzer.intensity_tier, analyzer.intensity
                        with self._lock:
                            if self._running and not stop_event.is_set() and self._stop_event is stop_event:
                                self._level = lvl
                                self._beat_pulse = pulse
                                self._intensity_tier = tier
                                self._intensity = intensity_val
                                self._updated_at = now

                        stop_event.wait(timeout=_LOOP_INTERVAL_SEC)
                finally:
                    if started_client and client_ptr.value:
                        try:
                            _com_method(client_ptr, 11, ctypes.c_long)(client_ptr)  # IAudioClient::Stop
                        except Exception as exc:
                            log_exception_throttled("audio_beat_meter", "wasapi_stop", exc, context="停止 WASAPI 音频客户端失败")
                    _com_release(capture_ptr)
                    _com_release(client_ptr)
                    _com_release(dev_ptr)
                    _com_release(enum_ptr)
                    if pwfx.value and ole32 is not None:
                        try:
                            ole32.CoTaskMemFree(pwfx)
                        except Exception as exc:
                            log_exception_throttled("audio_beat_meter", "com_free_wfx", exc, context="释放 WASAPI 音频格式内存失败")
                        pwfx.value = None
        except Exception as exc:
            log_exception_throttled("audio_beat_meter", "wasapi_loop", exc, context="WASAPI 节拍采样循环异常")
        finally:
            with self._lock:
                if self._stop_event is stop_event:
                    self._available = False
                    self._running = False
                    self._level = None
                    self._beat_pulse = 0.0
                    self._intensity_tier = "ballad"
                    self._intensity = 0.0

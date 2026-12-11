# -*- coding: utf-8 -*-
"""纯 ctypes winmm.waveIn 16kHz/16-bit/单声道按住说话内存录音器（零 PySide6）。"""
from __future__ import annotations

from array import array
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import io
import math
import sys
import threading
from typing import Any
import wave

from miku_audio.wave_player import _PlayBufferSlot
from miku_core.runtime_log import log_exception_throttled
from miku_audio.win_audio_abi import (
    IS_WINDOWS,
    _CALLBACK_EVENT,
    _WAIT_OBJECT_0,
    _WAVEFORMATEX,
    _WAVEHDR,
    _WAVE_FORMAT_PCM,
    _WAVE_MAPPER,
    _WHDR_DONE,
    _get_win32_apis,
    resolve_facade_attr,
)

# ---- 录音器调优常量 ----
_REC_SAMPLE_RATE = 16000
_REC_CHANNELS = 1
_REC_SAMPWIDTH = 2
_REC_CHUNK_MS = 60
_REC_NUM_BUFFERS = 8
_REC_MAX_SECONDS = 120.0
_REC_MIN_DURATION_SEC = 0.35
_REC_MIN_PEAK_RMS = 0.012


@dataclass(frozen=True)
class RecordedAudio:
    wav_bytes: bytes
    duration_sec: float
    peak_rms: float
    is_silent: bool


def _pcm16_rms_normalized(pcm_bytes: bytes | bytearray | memoryview) -> float:
    """计算 16-bit signed PCM 块的归一化 RMS [0.0, 1.0]。"""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array("h")
    samples.frombytes(memoryview(pcm_bytes)[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n <= 0:
        return 0.0
    acc = 0.0
    for s in samples:
        acc += s * s
    val = math.sqrt(acc / n) / 32768.0
    return 1.0 if val > 1.0 else val


def build_recorded_audio(
    pcm_bytes: bytes | bytearray,
    *,
    sample_rate: int = _REC_SAMPLE_RATE,
    channels: int = _REC_CHANNELS,
    sampwidth: int = _REC_SAMPWIDTH,
    peak_rms: float | None = None,
) -> RecordedAudio:
    """将录得的原始 PCM 封装为标准 WAV 内存字节，并执行时长与静音门限判定。"""
    frame_bytes = max(1, int(channels) * int(sampwidth))
    aligned_len = (len(pcm_bytes) // frame_bytes) * frame_bytes
    pcm = bytes(pcm_bytes[:aligned_len])
    bytes_per_sec = max(1, int(sample_rate) * frame_bytes)
    duration_sec = len(pcm) / float(bytes_per_sec)

    if peak_rms is None:
        # 按 60ms 窗口扫描计算峰值 RMS
        win_bytes = max(frame_bytes, int(sample_rate * _REC_CHUNK_MS / 1000) * frame_bytes)
        peak = 0.0
        for off in range(0, len(pcm), win_bytes):
            r = _pcm16_rms_normalized(pcm[off : off + win_bytes])
            if r > peak:
                peak = r
        computed_peak = peak
    else:
        computed_peak = max(0.0, min(1.0, float(peak_rms)))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(int(channels))
        wf.setsampwidth(int(sampwidth))
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm)

    is_silent = (duration_sec < _REC_MIN_DURATION_SEC) or (computed_peak < _REC_MIN_PEAK_RMS)
    return RecordedAudio(
        wav_bytes=buf.getvalue(),
        duration_sec=duration_sec,
        peak_rms=computed_peak,
        is_silent=is_silent,
    )


class WaveInRecorder:
    """纯 ctypes winmm.waveIn 16kHz/16-bit/单声道按住说话内存录音器。"""

    def __init__(self, *, enabled: bool | None = None):
        is_windows = bool(resolve_facade_attr("IS_WINDOWS", IS_WINDOWS))
        self._enabled = is_windows if enabled is None else bool(enabled and is_windows)
        self._apis = _get_win32_apis() if self._enabled else None
        self._lock = threading.Lock()
        self._starting = False
        self._recording = False
        self._stopping = False
        self._hwi: wintypes.HANDLE | None = None
        self._wave_event: Any = None
        self._stop_event: Any = None
        self._slots: list[_PlayBufferSlot] = []
        self._thread: threading.Thread | None = None
        self._pcm = bytearray()
        self._current_level = 0.0
        self._peak_rms = 0.0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def current_level(self) -> float:
        with self._lock:
            return self._current_level if self._recording else 0.0

    def start(self) -> bool:
        """打开默认麦克风并启动 60ms 环形内存采集；非 Windows 或无设备安全返回 False。"""
        if self._apis is None:
            return False
        winmm, kernel32 = self._apis
        with self._lock:
            if self._recording or self._starting:
                return False
            self._starting = True

        started = False
        wave_ev = None
        stop_ev = None
        hwi: wintypes.HANDLE | None = None
        slots: list[_PlayBufferSlot] = []
        wt = resolve_facade_attr("wintypes", wintypes)
        try:
            if winmm.waveInGetNumDevs() <= 0:
                return False

            wave_ev = kernel32.CreateEventW(None, False, False, None)
            stop_ev = kernel32.CreateEventW(None, True, False, None)
            if not wave_ev or not stop_ev:
                return False

            block_align = _REC_CHANNELS * _REC_SAMPWIDTH
            wfx = _WAVEFORMATEX(
                _WAVE_FORMAT_PCM,
                _REC_CHANNELS,
                _REC_SAMPLE_RATE,
                _REC_SAMPLE_RATE * block_align,
                block_align,
                _REC_SAMPWIDTH * 8,
                0,
            )
            opened_hwi = wt.HANDLE()
            ev_val = int(wave_ev) if isinstance(wave_ev, int) else int(wave_ev.value)
            rc = winmm.waveInOpen(
                ctypes.byref(opened_hwi),
                _WAVE_MAPPER,
                ctypes.byref(wfx),
                ev_val,
                0,
                _CALLBACK_EVENT,
            )
            if rc != 0 or not opened_hwi.value:
                return False
            hwi = opened_hwi

            chunk_bytes = int(_REC_SAMPLE_RATE * _REC_CHUNK_MS / 1000) * block_align
            ok = True
            for _ in range(_REC_NUM_BUFFERS):
                slot = _PlayBufferSlot()
                buf = ctypes.create_string_buffer(chunk_bytes)
                slot.raw_buf = buf
                slot.hdr = _WAVEHDR()
                slot.hdr.lpData = ctypes.addressof(buf)
                slot.hdr.dwBufferLength = chunk_bytes
                if winmm.waveInPrepareHeader(hwi, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr)) != 0:
                    ok = False
                    break
                slot.prepared = True
                # Prepare 成功后立即登记，确保后续 waveInAddBuffer 失败时必定配对 Unprepare
                slots.append(slot)
                if winmm.waveInAddBuffer(hwi, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr)) != 0:
                    ok = False
                    break
                slot.in_flight = True

            if not ok or winmm.waveInStart(hwi) != 0:
                return False

            with self._lock:
                self._hwi = hwi
                self._wave_event = wave_ev
                self._stop_event = stop_ev
                self._slots = slots
                self._pcm = bytearray()
                self._current_level = 0.0
                self._peak_rms = 0.0
                self._stopping = False
                self._recording = True
                self._starting = False
                self._thread = threading.Thread(
                    target=self._capture_loop,
                    args=(hwi, wave_ev, stop_ev, slots),
                    name="MikuWaveInRecorder",
                    daemon=True,
                )
                self._thread.start()
                started = True
            return True
        finally:
            if not started:
                if hwi is not None and hwi.value:
                    try:
                        winmm.waveInReset(hwi)
                    except Exception as exc:
                        log_exception_throttled(
                            "audio.wave_recorder",
                            "start_rollback_reset",
                            exc,
                            context="录音启动回滚 waveInReset 失败",
                            interval=60.0,
                        )
                    for slot in slots:
                        if slot.prepared:
                            try:
                                winmm.waveInUnprepareHeader(hwi, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr))
                            except Exception as exc:
                                log_exception_throttled(
                                    "audio.wave_recorder",
                                    "start_rollback_unprepare",
                                    exc,
                                    context="录音启动回滚 waveInUnprepareHeader 失败",
                                    interval=60.0,
                                )
                            slot.prepared = False
                        slot.in_flight = False
                        slot.raw_buf = None
                    try:
                        winmm.waveInClose(hwi)
                    except Exception as exc:
                        log_exception_throttled(
                            "audio.wave_recorder",
                            "start_rollback_close",
                            exc,
                            context="录音启动回滚 waveInClose 失败",
                            interval=60.0,
                        )
                if wave_ev:
                    try:
                        kernel32.CloseHandle(wave_ev)
                    except Exception as exc:
                        log_exception_throttled(
                            "audio.wave_recorder",
                            "start_rollback_wave_ev",
                            exc,
                            context="录音启动回滚关闭 wave_ev 失败",
                            interval=60.0,
                        )
                if stop_ev:
                    try:
                        kernel32.CloseHandle(stop_ev)
                    except Exception as exc:
                        log_exception_throttled(
                            "audio.wave_recorder",
                            "start_rollback_stop_ev",
                            exc,
                            context="录音启动回滚关闭 stop_ev 失败",
                            interval=60.0,
                        )
                with self._lock:
                    self._starting = False

    def _capture_loop(
        self,
        hwi: wintypes.HANDLE,
        wave_ev: wintypes.HANDLE,
        stop_ev: wintypes.HANDLE,
        slots: list[_PlayBufferSlot],
    ) -> None:
        if self._apis is None:
            return
        winmm, kernel32 = self._apis
        wt = resolve_facade_attr("wintypes", wintypes)
        whdr_done = resolve_facade_attr("_WHDR_DONE", _WHDR_DONE)
        max_bytes = int(_REC_SAMPLE_RATE * _REC_CHANNELS * _REC_SAMPWIDTH * _REC_MAX_SECONDS)
        handles = (wt.HANDLE * 2)(stop_ev, wave_ev)

        while True:
            wait_rc = kernel32.WaitForMultipleObjects(2, handles, False, 100)
            stopping_now = (wait_rc == _WAIT_OBJECT_0) or self._stopping

            for slot in slots:
                if not slot.in_flight:
                    continue
                if slot.hdr.dwFlags & whdr_done:
                    recorded = int(slot.hdr.dwBytesRecorded)
                    if recorded > 0 and slot.raw_buf is not None:
                        data = slot.raw_buf.raw[:recorded]
                        rms = _pcm16_rms_normalized(data)
                        # 将语音常用 RMS 映射到更直观的 [0.0, 1.0] 电平指示
                        display_level = min(1.0, rms * 4.0) if rms >= 0.008 else 0.0
                        with self._lock:
                            if len(self._pcm) < max_bytes:
                                remain = max_bytes - len(self._pcm)
                                self._pcm.extend(data[:remain])
                            self._current_level = display_level
                            if rms > self._peak_rms:
                                self._peak_rms = rms

                    if stopping_now:
                        slot.in_flight = False
                    else:
                        slot.hdr.dwBytesRecorded = 0
                        slot.hdr.dwFlags &= ~whdr_done
                        if winmm.waveInAddBuffer(hwi, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr)) != 0:
                            slot.in_flight = False

            if stopping_now:
                # 若还有未回收的半满缓冲，短暂再收一次（waveInReset 会立刻把全部缓冲置 WHDR_DONE）
                if any(s.in_flight and not (s.hdr.dwFlags & whdr_done) for s in slots):
                    single_wave = (wt.HANDLE * 1)(wave_ev)
                    kernel32.WaitForMultipleObjects(1, single_wave, False, 60)
                    for slot in slots:
                        if slot.in_flight and (slot.hdr.dwFlags & whdr_done):
                            recorded = int(slot.hdr.dwBytesRecorded)
                            if recorded > 0 and slot.raw_buf is not None:
                                data = slot.raw_buf.raw[:recorded]
                                rms = _pcm16_rms_normalized(data)
                                with self._lock:
                                    if len(self._pcm) < max_bytes:
                                        self._pcm.extend(data[: max_bytes - len(self._pcm)])
                                    if rms > self._peak_rms:
                                        self._peak_rms = rms
                            slot.in_flight = False
                return

    def _teardown(self, *, keep_audio: bool) -> RecordedAudio | None:
        with self._lock:
            if not self._recording:
                return None
            self._stopping = True
            hwi = self._hwi
            wave_ev = self._wave_event
            stop_ev = self._stop_event
            slots = self._slots
            thread = self._thread

        if self._apis is not None:
            winmm, kernel32 = self._apis
            if stop_ev:
                try:
                    kernel32.SetEvent(stop_ev)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_recorder",
                        "teardown_set_stop_ev",
                        exc,
                        context="录音停止触发 stop_ev 失败",
                        interval=60.0,
                    )
            if hwi:
                try:
                    winmm.waveInStop(hwi)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_recorder",
                        "teardown_stop",
                        exc,
                        context="录音停止 waveInStop 失败",
                        interval=60.0,
                    )
                try:
                    winmm.waveInReset(hwi)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_recorder",
                        "teardown_reset",
                        exc,
                        context="录音停止 waveInReset 失败",
                        interval=60.0,
                    )

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

        if self._apis is not None:
            winmm, kernel32 = self._apis
            if hwi:
                for slot in slots:
                    if slot.prepared:
                        try:
                            winmm.waveInUnprepareHeader(hwi, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr))
                        except Exception as exc:
                            log_exception_throttled(
                                "audio.wave_recorder",
                                "teardown_unprepare",
                                exc,
                                context="录音清理 waveInUnprepareHeader 失败",
                                interval=60.0,
                            )
                        slot.prepared = False
                    slot.in_flight = False
                    slot.raw_buf = None
                try:
                    winmm.waveInClose(hwi)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_recorder",
                        "teardown_close",
                        exc,
                        context="录音清理 waveInClose 失败",
                        interval=60.0,
                    )
            for ev in (wave_ev, stop_ev):
                if ev:
                    try:
                        kernel32.CloseHandle(ev)
                    except Exception as exc:
                        log_exception_throttled(
                            "audio.wave_recorder",
                            "teardown_close_ev",
                            exc,
                            context="录音清理关闭事件句柄失败",
                            interval=60.0,
                        )

        with self._lock:
            pcm_copy = bytes(self._pcm) if keep_audio else b""
            peak = self._peak_rms
            self._pcm.clear()
            self._slots = []
            self._hwi = None
            self._wave_event = None
            self._stop_event = None
            self._thread = None
            self._current_level = 0.0
            self._peak_rms = 0.0
            self._stopping = False
            self._recording = False

        if not keep_audio:
            return None
        build_fn = resolve_facade_attr("build_recorded_audio", build_recorded_audio)
        return build_fn(
            pcm_copy,
            sample_rate=_REC_SAMPLE_RATE,
            channels=_REC_CHANNELS,
            sampwidth=_REC_SAMPWIDTH,
            peak_rms=peak,
        )

    def stop(self) -> RecordedAudio | None:
        """停止录音并立刻释放麦克风硬件，封装标准 WAV 内存字节返回。"""
        return self._teardown(keep_audio=True)

    def cancel(self) -> None:
        """立即释放麦克风并丢弃内存数据。"""
        self._teardown(keep_audio=False)


__all__ = (
    "_REC_SAMPLE_RATE",
    "_REC_CHANNELS",
    "_REC_SAMPWIDTH",
    "_REC_CHUNK_MS",
    "_REC_NUM_BUFFERS",
    "_REC_MAX_SECONDS",
    "_REC_MIN_DURATION_SEC",
    "_REC_MIN_PEAK_RMS",
    "RecordedAudio",
    "_pcm16_rms_normalized",
    "build_recorded_audio",
    "WaveInRecorder",
)

# -*- coding: utf-8 -*-
"""纯 ctypes winmm.waveOut 50ms 环形流式队列播放器与硬件时钟口型同步（零 PySide6）。"""
from __future__ import annotations

from array import array
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import sys
import threading
import time
from typing import Any

from lip_sync import EnvelopeCache, RMS_FPS, sample_envelope, sample_width_envelope
from miku_audio.audio_decoder import PcmClip, decode_audio_to_pcm
from miku_core.runtime_log import log_exception_throttled
from miku_audio.win_audio_abi import (
    IS_WINDOWS,
    _CALLBACK_EVENT,
    _MMTIME,
    _TIME_BYTES,
    _TIME_MS,
    _TIME_SAMPLES,
    _WAVEFORMATEX,
    _WAVEHDR,
    _WAVE_FORMAT_PCM,
    _WAVE_MAPPER,
    _WHDR_DONE,
    _get_win32_apis,
    resolve_facade_attr,
)

# ---- 播放器调优常量 ----
_CHUNK_MS = 50
_NUM_PLAY_BUFFERS = 4


def _scale_pcm16_bytes(chunk: bytes, volume: int) -> bytes:
    """软件内按 volume (0..100) 实时线性缩放 16-bit PCM 振幅，杜绝多路设备混音串扰。"""
    vol = max(0, min(100, int(volume)))
    if not chunk:
        return b""
    if vol >= 100:
        return chunk
    if vol <= 0:
        return bytes(len(chunk))

    scale_q15 = round((vol / 100.0) * 32768)
    src = array("h")
    src.frombytes(chunk)
    if sys.byteorder != "little":
        src.byteswap()
    scaled = array("h", ((s * scale_q15) >> 15 for s in src))
    if sys.byteorder != "little":
        scaled.byteswap()
    return scaled.tobytes()


@dataclass
class _QueueItem:
    kind: str  # "file" | "pcm"
    gen: int
    payload: Any
    volume: int
    vol_gen: int
    repeat: bool
    on_result: Callable[[bool, float], None] | None = None
    on_started: Callable[[], None] | None = None
    on_finished: Callable[[], None] | None = None
    future: Future | None = None


@dataclass
class _ActiveSegment:
    clip: PcmClip
    gen: int
    repeat: bool
    start_byte: int
    end_byte: int  # repeat=True 时为 -1
    start_mono: float
    bytes_per_sec: int
    on_started: Callable[[], None] | None = None
    on_finished: Callable[[], None] | None = None
    started_fired: bool = False
    finished_fired: bool = False


class _PlayBufferSlot:
    """单个 50ms WAVEHDR 缓冲槽，保持 ctypes 内存生命周期直至 Unprepare 完成。"""

    __slots__ = ("hdr", "raw_buf", "prepared", "in_flight")

    def __init__(self):
        self.hdr = _WAVEHDR()
        self.raw_buf: Any = None
        self.prepared = False
        self.in_flight = False


class NativeAudioPlayer:
    """纯 ctypes winmm.waveOut 流式队列播放器，支持精确口型时钟同步与瞬时打断。"""

    def __init__(
        self,
        *,
        name: str = "MikuAudio",
        envelope_cache: EnvelopeCache | None = None,
        enabled: bool | None = None,
    ):
        is_windows = bool(resolve_facade_attr("IS_WINDOWS", IS_WINDOWS))
        self._name = str(name or "MikuAudio")
        self._enabled = is_windows if enabled is None else bool(enabled and is_windows)
        self._apis = _get_win32_apis() if self._enabled else None
        self._envelope_cache = envelope_cache if envelope_cache is not None else EnvelopeCache(maxsize=96)

        self._lock = threading.Lock()
        self._dev_lock = threading.Lock()

        self._closed = False
        self._gen = 0
        self._volume = 65
        self._vol_gen = 0
        self._duration = 0.0
        self._playing = False
        self._queue: deque[_QueueItem] = deque()
        self._active_segments: deque[_ActiveSegment] = deque()

        # 硬件设备状态（仅 worker 写入，stop() 在 _dev_lock 下读取调 waveOutReset）
        self._hwo: wintypes.HANDLE | None = None
        self._dev_format: tuple[int, int] | None = None  # (sample_rate, channels)
        self._stream_submitted_bytes = 0
        self._last_pos_raw = 0
        self._total_played_bytes = 0

        self._wake_event: wintypes.HANDLE | None = None
        self._wave_event: wintypes.HANDLE | None = None
        self._thread: threading.Thread | None = None

        if self._apis is not None:
            _, kernel32 = self._apis
            self._wake_event = kernel32.CreateEventW(None, False, False, None)
            self._wave_event = kernel32.CreateEventW(None, False, False, None)
            if self._wake_event and self._wave_event:
                self._thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"NativeAudio-{self._name}",
                    daemon=True,
                )
                self._thread.start()
            else:
                self._close_events()

    def _close_events(self) -> None:
        if self._apis is None:
            return
        _, kernel32 = self._apis
        for attr in ("_wake_event", "_wave_event"):
            ev = getattr(self, attr, None)
            setattr(self, attr, None)
            if ev:
                try:
                    kernel32.CloseHandle(ev)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_player",
                        "close_event",
                        exc,
                        context="关闭 waveOut 事件句柄失败",
                        interval=60.0,
                    )

    def _signal_wake(self) -> None:
        if self._apis is not None and self._wake_event:
            try:
                self._apis[1].SetEvent(self._wake_event)
            except Exception as exc:
                log_exception_throttled(
                    "audio.wave_player",
                    "signal_wake",
                    exc,
                    context="唤醒 waveOut 播放线程失败",
                    interval=60.0,
                )

    def _safe_callback(self, fn: Callable | None, *args) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as exc:
            log_exception_throttled(
                "audio.wave_player",
                "callback",
                exc,
                context="播放器生命周期回调执行失败",
                interval=60.0,
            )

    def _is_stale(self, gen: int) -> bool:
        with self._lock:
            return self._closed or gen != self._gen

    def _reset_device_now(self) -> None:
        """在 _dev_lock 下瞬时执行 waveOutReset，实现 <5ms 消音且不与 waveOutClose 竞态。"""
        if self._apis is None:
            return
        winmm = self._apis[0]
        with self._dev_lock:
            hwo = self._hwo
            if hwo:
                try:
                    winmm.waveOutReset(hwo)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_player",
                        "waveout_reset_now",
                        exc,
                        context="即时打断 waveOutReset 失败",
                        interval=60.0,
                    )

    def _query_played_bytes_locked(self, hwo: wintypes.HANDLE, fmt: tuple[int, int]) -> int | None:
        """调用 waveOutGetPosition 读取硬件真实已播放字节数，兼容不同驱动返回类型。"""
        if self._apis is None or not hwo:
            return None
        winmm = self._apis[0]
        sample_rate, channels = fmt
        block_align = channels * 2
        avg_bps = sample_rate * block_align

        mt = _MMTIME()
        mt.wType = _TIME_BYTES
        rc = winmm.waveOutGetPosition(hwo, ctypes.byref(mt), ctypes.sizeof(mt))
        if rc != 0:
            return None
        if mt.wType == _TIME_BYTES:
            raw = int(mt.u.cb)
        elif mt.wType == _TIME_SAMPLES:
            raw = int(mt.u.sample) * block_align
        elif mt.wType == _TIME_MS:
            raw = int(mt.u.ms * avg_bps // 1000)
        else:
            return None
        return raw

    def _current_played_bytes(self) -> int | None:
        """线程安全获取当前打开设备的累计真实已播字节数。"""
        with self._dev_lock:
            hwo = self._hwo
            fmt = self._dev_format
            if not hwo or fmt is None:
                return None
            raw = self._query_played_bytes_locked(hwo, fmt)
            if raw is None:
                return None
            delta = (raw - self._last_pos_raw) & 0xFFFFFFFF
            # 防止异常回跳（如驱动刚 Reset 后返回极小值导致伪大 delta）
            if delta < 0x80000000:
                self._total_played_bytes += delta
            self._last_pos_raw = raw
            return self._total_played_bytes

    def _open_device(self, sample_rate: int, channels: int) -> bool:
        if self._apis is None or not self._wave_event:
            return False
        winmm, kernel32 = self._apis
        if winmm.waveOutGetNumDevs() <= 0:
            return False

        wt = resolve_facade_attr("wintypes", wintypes)
        block_align = channels * 2
        wfx = _WAVEFORMATEX(
            _WAVE_FORMAT_PCM,
            channels,
            sample_rate,
            sample_rate * block_align,
            block_align,
            16,
            0,
        )
        hwo = wt.HANDLE()
        kernel32.ResetEvent(self._wave_event)
        ev_val = int(self._wave_event) if isinstance(self._wave_event, int) else int(self._wave_event.value or 0)
        rc = winmm.waveOutOpen(
            ctypes.byref(hwo),
            _WAVE_MAPPER,
            ctypes.byref(wfx),
            ev_val,
            0,
            _CALLBACK_EVENT,
        )
        if rc != 0 or not hwo.value:
            return False
        with self._dev_lock:
            self._hwo = hwo
            self._dev_format = (sample_rate, channels)
            self._stream_submitted_bytes = 0
            self._last_pos_raw = 0
            self._total_played_bytes = 0
        return True

    def _close_device(self, slots: list[_PlayBufferSlot]) -> None:
        if self._apis is None:
            return
        winmm = self._apis[0]
        with self._dev_lock:
            hwo = self._hwo
        if hwo:
            try:
                winmm.waveOutReset(hwo)
            except Exception as exc:
                log_exception_throttled(
                    "audio.wave_player",
                    "close_reset",
                    exc,
                    context="关闭设备前 waveOutReset 失败",
                    interval=60.0,
                )
            for slot in slots:
                if slot.prepared:
                    try:
                        winmm.waveOutUnprepareHeader(hwo, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr))
                    except Exception as exc:
                        log_exception_throttled(
                            "audio.wave_player",
                            "close_unprepare",
                            exc,
                            context="关闭设备前 waveOutUnprepareHeader 失败",
                            interval=60.0,
                        )
                    slot.prepared = False
                slot.in_flight = False
                slot.raw_buf = None
        with self._dev_lock:
            hwo = self._hwo
            self._hwo = None
            self._dev_format = None
            self._stream_submitted_bytes = 0
            self._last_pos_raw = 0
            self._total_played_bytes = 0
            if hwo:
                try:
                    winmm.waveOutClose(hwo)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.wave_player",
                        "waveout_close",
                        exc,
                        context="关闭 waveOut 设备句柄失败",
                        interval=60.0,
                    )

    def _reclaim_done_slots(self, hwo: wintypes.HANDLE, slots: list[_PlayBufferSlot]) -> int:
        """回收已播完的 WAVEHDR，返回仍处于飞行中的缓冲数量。"""
        if self._apis is None:
            return 0
        winmm = self._apis[0]
        whdr_done = resolve_facade_attr("_WHDR_DONE", _WHDR_DONE)
        in_flight = 0
        for slot in slots:
            if not slot.in_flight:
                continue
            if slot.hdr.dwFlags & whdr_done:
                if slot.prepared:
                    winmm.waveOutUnprepareHeader(hwo, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr))
                    slot.prepared = False
                slot.in_flight = False
                slot.raw_buf = None
            else:
                in_flight += 1
        return in_flight

    def _submit_slot(self, hwo: wintypes.HANDLE, slot: _PlayBufferSlot, pcm_bytes: bytes) -> bool:
        if self._apis is None:
            return False
        winmm = self._apis[0]
        buf = ctypes.create_string_buffer(pcm_bytes, len(pcm_bytes))
        slot.raw_buf = buf
        slot.hdr = _WAVEHDR()
        slot.hdr.lpData = ctypes.addressof(buf)
        slot.hdr.dwBufferLength = len(pcm_bytes)
        slot.hdr.dwFlags = 0
        if winmm.waveOutPrepareHeader(hwo, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr)) != 0:
            slot.raw_buf = None
            return False
        slot.prepared = True
        if winmm.waveOutWrite(hwo, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr)) != 0:
            winmm.waveOutUnprepareHeader(hwo, ctypes.byref(slot.hdr), ctypes.sizeof(slot.hdr))
            slot.prepared = False
            slot.raw_buf = None
            return False
        slot.in_flight = True
        return True

    def _advance_segments(self, current_gen: int, *, force_finish_all: bool = False) -> None:
        """根据硬件真实已播字节数按严格因果顺序推进段生命周期，触发 on_finished -> on_started 回调。"""
        played = self._current_played_bytes()
        now = time.monotonic()
        callbacks: list[Callable[[], None]] = []

        with self._lock:
            if self._closed or current_gen != self._gen:
                return
            while self._active_segments:
                seg = self._active_segments[0]
                if not seg.started_fired:
                    seg.started_fired = True
                    if seg.on_started is not None:
                        callbacks.append(seg.on_started)
                if seg.repeat and not force_finish_all:
                    break
                if force_finish_all:
                    done = True
                elif played is not None and played >= seg.end_byte:
                    done = True
                elif played is None and (now - seg.start_mono) >= seg.clip.duration:
                    done = True
                else:
                    done = False
                if done:
                    self._active_segments.popleft()
                    if not seg.finished_fired:
                        seg.finished_fired = True
                        if seg.on_finished is not None:
                            callbacks.append(seg.on_finished)
                    # 更新下一段活跃时长与起始 wall-clock 基准
                    if self._active_segments:
                        nxt = self._active_segments[0]
                        nxt.start_mono = now
                        self._duration = nxt.clip.duration
                        if not nxt.started_fired:
                            nxt.started_fired = True
                            if nxt.on_started is not None:
                                callbacks.append(nxt.on_started)
                else:
                    break

        for cb in callbacks:
            self._safe_callback(cb)

    def _wait_events(self, timeout_ms: int) -> None:
        if self._apis is None or not self._wake_event or not self._wave_event:
            time.sleep(max(0.005, timeout_ms / 1000.0))
            return
        kernel32 = self._apis[1]
        wt = resolve_facade_attr("wintypes", wintypes)
        arr = (wt.HANDLE * 2)(self._wake_event, self._wave_event)
        kernel32.WaitForMultipleObjects(2, arr, False, int(timeout_ms))

    def _resolve_item_clip(self, item: _QueueItem) -> PcmClip | None:
        if item.kind == "pcm":
            clip = item.payload
            if isinstance(clip, PcmClip) and clip.pcm and clip.sample_rate > 0 and clip.channels > 0:
                return clip
            return None
        decode_fn = resolve_facade_attr("decode_audio_to_pcm", decode_audio_to_pcm)
        if item.repeat:
            try:
                return decode_fn(
                    item.payload,
                    envelope_cache=self._envelope_cache,
                    extract_envelope=False,
                )
            except TypeError as exc:
                if "extract_envelope" not in str(exc):
                    raise
        return decode_fn(item.payload, envelope_cache=self._envelope_cache)

    def _effective_volume_for(self, item: _QueueItem) -> int:
        with self._lock:
            if self._vol_gen > item.vol_gen:
                return self._volume
            return item.volume

    def _notify_item_outcome(self, item: _QueueItem, ok: bool, duration: float) -> None:
        if item.future is not None and not item.future.done():
            item.future.set_result((bool(ok), float(duration)))
        if item.on_result is not None and not self._is_stale(item.gen):
            self._safe_callback(item.on_result, bool(ok), float(duration))

    def _worker_loop(self) -> None:
        slots = [_PlayBufferSlot() for _ in range(_NUM_PLAY_BUFFERS)]
        try:
            while True:
                item: _QueueItem | None = None
                try:
                    stale_futures: list[Future] = []
                    with self._lock:
                        if self._closed:
                            break
                        while self._queue:
                            cand = self._queue.popleft()
                            if cand.gen == self._gen:
                                item = cand
                                break
                            if cand.future is not None and not cand.future.done():
                                stale_futures.append(cand.future)
                        if item is None:
                            self._playing = False

                    for fut in stale_futures:
                        fut.set_result((False, 0.0))

                    if item is None:
                        self._close_device(slots)
                        self._wait_events(250)
                        continue

                    self._play_stream_from(item, slots)
                except Exception as exc:
                    # 单次解码/底层调用异常绝不杀死播放器后台单例线程
                    log_exception_throttled(
                        "audio.wave_player",
                        "worker_loop",
                        exc,
                        context="播放后台线程单轮处理异常",
                        interval=60.0,
                    )
                    if item is not None:
                        try:
                            self._notify_item_outcome(item, False, 0.0)
                        except Exception as notify_exc:
                            log_exception_throttled(
                                "audio.wave_player",
                                "notify_outcome",
                                notify_exc,
                                context="播放失败结果回调通知异常",
                                interval=60.0,
                            )
                    with self._lock:
                        if self._closed:
                            break
                        if item is not None and item.gen == self._gen:
                            self._playing = False
                            self._active_segments.clear()
                    try:
                        self._close_device(slots)
                    except Exception as close_exc:
                        log_exception_throttled(
                            "audio.wave_player",
                            "worker_close_device",
                            close_exc,
                            context="异常恢复阶段关闭 waveOut 设备失败",
                            interval=60.0,
                        )
                    self._wait_events(50)
        finally:
            self._close_device(slots)

    def _play_stream_from(self, first_item: _QueueItem, slots: list[_PlayBufferSlot]) -> None:
        """从 first_item 开始流式播放；若队列中紧随同代数句子则自动无缝续播。"""
        current_gen = first_item.gen
        current_item: _QueueItem | None = first_item
        current_clip: PcmClip | None = None
        pcm_offset = 0
        chunk_bytes = 0
        pending_next_item: _QueueItem | None = None
        pending_next_clip: PcmClip | None = None

        try:
            while True:
                if self._is_stale(current_gen):
                    self._close_device(slots)
                    return

                # 若当前段已投递完毕，尝试无缝拉取同代数下一句
                if current_clip is None:
                    if current_item is None:
                        # 尝试从预解码缓存或队列取下一句
                        if pending_next_item is not None and pending_next_clip is not None:
                            current_item = pending_next_item
                            current_clip = pending_next_clip
                            pending_next_item = None
                            pending_next_clip = None
                        else:
                            stale_futures: list[Future] = []
                            with self._lock:
                                while self._queue:
                                    cand = self._queue.popleft()
                                    if cand.gen == current_gen:
                                        current_item = cand
                                        break
                                    if cand.future is not None and not cand.future.done():
                                        stale_futures.append(cand.future)
                            for fut in stale_futures:
                                fut.set_result((False, 0.0))
                    if current_item is not None and current_clip is None:
                        clip = self._resolve_item_clip(current_item)
                        if self._is_stale(current_gen):
                            self._notify_item_outcome(current_item, False, 0.0)
                            self._close_device(slots)
                            return
                        if clip is None:
                            self._notify_item_outcome(current_item, False, 0.0)
                            current_item = None
                            continue
                        current_clip = clip

                    if current_clip is not None and current_item is not None:
                        fmt = (current_clip.sample_rate, current_clip.channels)
                        with self._dev_lock:
                            cur_fmt = self._dev_format
                            hwo = self._hwo

                        # 格式变化时先排空当前设备再以新格式重开
                        if hwo and cur_fmt != fmt:
                            while not self._is_stale(current_gen):
                                in_flight = self._reclaim_done_slots(hwo, slots)
                                self._advance_segments(current_gen)
                                if in_flight == 0:
                                    break
                                self._wait_events(15)
                            self._advance_segments(current_gen, force_finish_all=True)
                            self._close_device(slots)
                            if self._is_stale(current_gen):
                                self._notify_item_outcome(current_item, False, 0.0)
                                return

                        with self._dev_lock:
                            hwo = self._hwo
                        if not hwo:
                            if not self._open_device(fmt[0], fmt[1]):
                                self._notify_item_outcome(current_item, False, 0.0)
                                current_item = None
                                current_clip = None
                                continue

                        frame_bytes = current_clip.channels * 2
                        chunk_frames = max(1, int(current_clip.sample_rate * _CHUNK_MS / 1000))
                        chunk_bytes = chunk_frames * frame_bytes
                        pcm_offset = 0

                        with self._dev_lock:
                            seg_start = self._stream_submitted_bytes
                        seg_end = -1 if current_item.repeat else (seg_start + len(current_clip.pcm))
                        seg = _ActiveSegment(
                            clip=current_clip,
                            gen=current_gen,
                            repeat=current_item.repeat,
                            start_byte=seg_start,
                            end_byte=seg_end,
                            start_mono=time.monotonic(),
                            bytes_per_sec=current_clip.sample_rate * frame_bytes,
                            on_started=current_item.on_started,
                            on_finished=current_item.on_finished,
                        )
                        fire_started: Callable[[], None] | None = None
                        aborted = False
                        with self._lock:
                            if self._closed or current_gen != self._gen:
                                aborted = True
                            else:
                                self._playing = True
                                if not self._active_segments:
                                    self._duration = current_clip.duration
                                    seg.started_fired = True
                                    fire_started = seg.on_started
                                self._active_segments.append(seg)
                        if aborted:
                            self._notify_item_outcome(current_item, False, 0.0)
                            self._close_device(slots)
                            return

                        self._notify_item_outcome(current_item, True, current_clip.duration)
                        if fire_started is not None:
                            self._safe_callback(fire_started)

                with self._dev_lock:
                    hwo = self._hwo
                if not hwo:
                    return

                # 回收已完成缓冲槽并尽可能填满空闲槽
                in_flight = self._reclaim_done_slots(hwo, slots)
                self._advance_segments(current_gen)

                if current_clip is not None and current_item is not None:
                    for slot in slots:
                        if slot.in_flight:
                            continue
                        if self._is_stale(current_gen):
                            self._close_device(slots)
                            return

                        pcm = current_clip.pcm
                        total_len = len(pcm)
                        if current_item.repeat:
                            # 无缝环形拼接满 chunk_bytes，消除循环接头爆音
                            piece = bytearray()
                            need = chunk_bytes
                            while need > 0:
                                remain = total_len - pcm_offset
                                take = min(need, remain)
                                piece.extend(pcm[pcm_offset : pcm_offset + take])
                                pcm_offset += take
                                need -= take
                                if pcm_offset >= total_len:
                                    pcm_offset = 0
                            raw_chunk = bytes(piece)
                        else:
                            if pcm_offset >= total_len:
                                current_clip = None
                                current_item = None
                                break
                            end = min(total_len, pcm_offset + chunk_bytes)
                            raw_chunk = pcm[pcm_offset:end]
                            pcm_offset = end

                        vol = self._effective_volume_for(current_item)
                        scaled = _scale_pcm16_bytes(raw_chunk, vol)
                        if not self._submit_slot(hwo, slot, scaled):
                            self._close_device(slots)
                            return
                        in_flight += 1
                        with self._dev_lock:
                            self._stream_submitted_bytes += len(scaled)

                        if not current_item.repeat and pcm_offset >= total_len:
                            current_clip = None
                            current_item = None
                            break

                # 若当前句已投完、硬件还在播余量，趁空闲预先拉取下一句实现 0ms 无缝续播
                if current_clip is None and pending_next_item is None:
                    next_cand: _QueueItem | None = None
                    stale_next_futures: list[Future] = []
                    with self._lock:
                        while self._queue:
                            cand = self._queue.popleft()
                            if cand.gen == current_gen:
                                next_cand = cand
                                break
                            if cand.future is not None and not cand.future.done():
                                stale_next_futures.append(cand.future)
                    for fut in stale_next_futures:
                        fut.set_result((False, 0.0))
                    if next_cand is not None:
                        next_clip = self._resolve_item_clip(next_cand)
                        if self._is_stale(current_gen):
                            self._notify_item_outcome(next_cand, False, 0.0)
                            self._close_device(slots)
                            return
                        if next_clip is None:
                            self._notify_item_outcome(next_cand, False, 0.0)
                        else:
                            pending_next_item = next_cand
                            pending_next_clip = next_clip
                            continue

                if current_clip is None and pending_next_item is None and in_flight == 0:
                    # 整个流自然播完
                    self._advance_segments(current_gen, force_finish_all=True)
                    with self._lock:
                        if current_gen == self._gen and not self._queue:
                            self._playing = False
                            self._active_segments.clear()
                    self._close_device(slots)
                    return

                self._wait_events(18)
        finally:
            if pending_next_item is not None and pending_next_item.future is not None and not pending_next_item.future.done():
                pending_next_item.future.set_result((False, 0.0))

    # ---- 公开契约 API ----

    def begin_stream(self, volume: int = 65) -> int:
        """立即打断旧播放，开启新流式会话并返回单调递增的 stream_gen。"""
        vol = max(0, min(100, int(volume)))
        stale_futures: list[Future] = []
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._volume = vol
            self._vol_gen += 1
            self._duration = 0.0
            self._playing = False
            self._active_segments.clear()
            while self._queue:
                old = self._queue.popleft()
                if old.future is not None and not old.future.done():
                    stale_futures.append(old.future)
        for fut in stale_futures:
            fut.set_result((False, 0.0))
        self._reset_device_now()
        self._signal_wake()
        return gen

    def enqueue_file(
        self,
        path: str | os.PathLike[str],
        volume: int = 65,
        *,
        gen: int | None = None,
        on_started: Callable[[], None] | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> bool:
        """不打断前一句，将离线音频文件排入队列尾；过时 gen 自动丢弃。"""
        vol = max(0, min(100, int(volume)))
        with self._lock:
            if self._closed or self._thread is None:
                return False
            target_gen = self._gen if gen is None else int(gen)
            if target_gen != self._gen:
                return False
            self._queue.append(
                _QueueItem(
                    kind="file",
                    gen=target_gen,
                    payload=path,
                    volume=vol,
                    vol_gen=self._vol_gen,
                    repeat=False,
                    on_started=on_started,
                    on_finished=on_finished,
                )
            )
        self._signal_wake()
        return True

    def enqueue_pcm(
        self,
        clip: PcmClip,
        volume: int = 65,
        *,
        gen: int | None = None,
        on_started: Callable[[], None] | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> bool:
        """不打断前一句，将已解码 PcmClip 排入队列尾；过时 gen 自动丢弃。"""
        if not isinstance(clip, PcmClip) or not clip.pcm:
            return False
        vol = max(0, min(100, int(volume)))
        with self._lock:
            if self._closed or self._thread is None:
                return False
            target_gen = self._gen if gen is None else int(gen)
            if target_gen != self._gen:
                return False
            self._queue.append(
                _QueueItem(
                    kind="pcm",
                    gen=target_gen,
                    payload=clip,
                    volume=vol,
                    vol_gen=self._vol_gen,
                    repeat=False,
                    on_started=on_started,
                    on_finished=on_finished,
                )
            )
        self._signal_wake()
        return True

    def play_async(
        self,
        path: str | os.PathLike[str],
        volume: int = 65,
        *,
        repeat: bool = False,
        on_result: Callable[[bool, float], None] | None = None,
    ) -> bool:
        """零阻塞异步播放单个音频文件（打断旧播放）；支持 repeat 无缝循环。"""
        vol = max(0, min(100, int(volume)))
        stale_futures: list[Future] = []
        with self._lock:
            if self._closed or self._thread is None:
                return False
            self._gen += 1
            gen = self._gen
            self._volume = vol
            self._vol_gen += 1
            self._duration = 0.0
            self._playing = False
            self._active_segments.clear()
            while self._queue:
                old = self._queue.popleft()
                if old.future is not None and not old.future.done():
                    stale_futures.append(old.future)
            self._queue.append(
                _QueueItem(
                    kind="file",
                    gen=gen,
                    payload=path,
                    volume=vol,
                    vol_gen=self._vol_gen,
                    repeat=bool(repeat),
                    on_result=on_result,
                )
            )
        for fut in stale_futures:
            fut.set_result((False, 0.0))
        self._reset_device_now()
        self._signal_wake()
        return True

    def play(self, path: str | os.PathLike[str], volume: int = 65, *, repeat: bool = False) -> bool:
        """同步起播单个音频文件，等待解码与硬件起播确认（超时自动取消防幽灵发声）。"""
        vol = max(0, min(100, int(volume)))
        fut: Future = Future()
        stale_futures: list[Future] = []
        with self._lock:
            if self._closed or self._thread is None:
                return False
            self._gen += 1
            gen = self._gen
            self._volume = vol
            self._vol_gen += 1
            self._duration = 0.0
            self._playing = False
            self._active_segments.clear()
            while self._queue:
                old = self._queue.popleft()
                if old.future is not None and not old.future.done():
                    stale_futures.append(old.future)
            self._queue.append(
                _QueueItem(
                    kind="file",
                    gen=gen,
                    payload=path,
                    volume=vol,
                    vol_gen=self._vol_gen,
                    repeat=bool(repeat),
                    future=fut,
                )
            )
        for old_f in stale_futures:
            old_f.set_result((False, 0.0))
        self._reset_device_now()
        self._signal_wake()

        try:
            ok, dur = fut.result(timeout=1.5)
            with self._lock:
                if gen == self._gen:
                    self._duration = float(dur) if ok else 0.0
            return bool(ok)
        except Exception:
            self.stop()
            return False

    def stop(self) -> None:
        """立刻递增代数 + waveOutReset() <5ms 瞬时消音 + 清空排队句与当前口型状态。"""
        stale_futures: list[Future] = []
        with self._lock:
            self._gen += 1
            self._duration = 0.0
            self._playing = False
            self._active_segments.clear()
            while self._queue:
                old = self._queue.popleft()
                if old.future is not None and not old.future.done():
                    stale_futures.append(old.future)
        for fut in stale_futures:
            fut.set_result((False, 0.0))
        self._reset_device_now()
        self._signal_wake()

    def set_volume(self, volume: int) -> None:
        """实时更新软件缩放音量（0..100），下一个 50ms 缓冲块即刻平滑生效，无跨通道串扰。"""
        vol = max(0, min(100, int(volume)))
        with self._lock:
            self._volume = vol
            self._vol_gen += 1

    def duration_seconds(self) -> float:
        with self._lock:
            return float(self._duration)

    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._playing and not self._closed)

    def _current_segment_and_position(self) -> tuple[_ActiveSegment, float] | None:
        played = self._current_played_bytes()
        now = time.monotonic()
        with self._lock:
            if self._closed or not self._playing or not self._active_segments:
                return None
            # 寻找硬件字节位置对应的活跃段
            chosen: _ActiveSegment | None = None
            if played is not None:
                for seg in self._active_segments:
                    if seg.repeat or played < seg.end_byte:
                        chosen = seg
                        break
                if chosen is None:
                    chosen = self._active_segments[-1]
            else:
                chosen = self._active_segments[0]

            if chosen.bytes_per_sec <= 0:
                return None
            if played is not None:
                rel_bytes = max(0, played - chosen.start_byte)
                pos = rel_bytes / float(chosen.bytes_per_sec)
            else:
                pos = max(0.0, now - chosen.start_mono)

            if chosen.repeat and chosen.clip.duration > 0.0:
                pos = pos % chosen.clip.duration
            else:
                pos = min(chosen.clip.duration, pos)
            return chosen, pos

    def playback_position_seconds(self) -> float | None:
        """返回当前正在播放段的真实已播秒数；未播放返回 None。"""
        info = self._current_segment_and_position()
        if info is None:
            return None
        return float(info[1])

    def current_mouth_level(self) -> float | None:
        """按当前播放进度查表返回 [0.0, 1.0] 口型开合度；未播或循环白噪音返回 None。"""
        info = self._current_segment_and_position()
        if info is None:
            return None
        seg, pos = info
        if seg.repeat or not seg.clip.envelope:
            return None
        return sample_envelope(seg.clip.envelope, pos, fps=RMS_FPS)

    def current_mouth_shape(self) -> tuple[float, float]:
        """按当前播放进度查表返回准元音口型 (open_level, width_scale)；静音或未播返回 (0.0, 1.0)。"""
        info = self._current_segment_and_position()
        if info is None:
            return (0.0, 1.0)
        seg, pos = info
        if seg.repeat or not seg.clip.envelope:
            return (0.0, 1.0)
        open_level = sample_envelope(seg.clip.envelope, pos, fps=RMS_FPS)
        if open_level < 0.04 or not seg.clip.width_envelope:
            return (open_level, 1.0)
        width_scale = sample_width_envelope(seg.clip.width_envelope, pos, fps=RMS_FPS)
        return (open_level, width_scale)

    def close(self) -> None:
        """幂等释放后台线程、待播队列、waveOut 句柄与 Win32 事件。"""
        stale_futures: list[Future] = []
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._gen += 1
            self._duration = 0.0
            self._playing = False
            self._active_segments.clear()
            while self._queue:
                old = self._queue.popleft()
                if old.future is not None and not old.future.done():
                    stale_futures.append(old.future)
            thread = self._thread
            self._thread = None

        for fut in stale_futures:
            fut.set_result((False, 0.0))
        self._reset_device_now()
        self._signal_wake()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._close_events()


__all__ = (
    "_CHUNK_MS",
    "_NUM_PLAY_BUFFERS",
    "_scale_pcm16_bytes",
    "_QueueItem",
    "_ActiveSegment",
    "_PlayBufferSlot",
    "NativeAudioPlayer",
)

# -*- coding: utf-8 -*-
"""纯标准库 WAV 极速通道 + Windows Media Foundation 通用音频解码器（零 PySide6）。"""
from __future__ import annotations

from array import array
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import io
import os
from pathlib import Path
import sys
import tempfile
import wave

from lip_sync import EnvelopeCache, RMS_FPS, extract_rms_envelope, extract_viseme_tracks
from miku_core.runtime_log import log_exception_throttled
from miku_core.win_com_utils import com_mta_scope
from miku_audio.ima_adpcm import decode_ima_adpcm_bytes, decode_ima_adpcm_wav
from miku_audio.win_audio_abi import (
    IS_WINDOWS,
    _GUID,
    _MFAudioFormat_PCM,
    _MFMediaType_Audio,
    _MFSTARTUP_LITE,
    _MF_MT_AUDIO_BITS_PER_SAMPLE,
    _MF_MT_AUDIO_NUM_CHANNELS,
    _MF_MT_AUDIO_SAMPLES_PER_SECOND,
    _MF_MT_MAJOR_TYPE,
    _MF_MT_SUBTYPE,
    _MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED,
    _MF_SOURCE_READERF_ENDOFSTREAM,
    _MF_SOURCE_READER_ALL_STREAMS,
    _MF_SOURCE_READER_FIRST_AUDIO_STREAM,
    _MF_VERSION,
    _com_method,
    _com_release,
    _get_mf_apis,
    resolve_facade_attr,
)


@dataclass(frozen=True)
class PcmClip:
    pcm: bytes
    sample_rate: int
    channels: int
    sampwidth: int
    duration: float
    envelope: tuple[float, ...] = ()
    width_envelope: tuple[float, ...] = ()


def _normalize_pcm_to_16bit(raw: bytes, sampwidth: int) -> bytes | None:
    """将 8/16/24/32-bit PCM 统一转换为 16-bit signed little-endian PCM。"""
    if not raw:
        return b""
    if sampwidth == 2:
        aligned = len(raw) - (len(raw) % 2)
        return raw[:aligned]
    if sampwidth == 1:
        # 8-bit unsigned WAV [0..255] -> 16-bit signed [-32768..32512]
        out = array("h", ((b - 128) << 8 for b in raw))
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()
    if sampwidth == 3:
        # 24-bit signed little-endian -> 取高 16 位
        usable = len(raw) - (len(raw) % 3)
        mv = memoryview(raw)
        out_bytes = bytearray((usable // 3) * 2)
        j = 0
        for i in range(0, usable, 3):
            out_bytes[j] = mv[i + 1]
            out_bytes[j + 1] = mv[i + 2]
            j += 2
        return bytes(out_bytes)
    if sampwidth == 4:
        usable = len(raw) - (len(raw) % 4)
        src = array("i")
        src.frombytes(raw[:usable])
        if sys.byteorder != "little":
            src.byteswap()
        out = array("h", (s >> 16 for s in src))
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()
    return None


def _is_riff_wav_file(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    except OSError:
        return False


def _decode_wav_stream(source) -> tuple[bytes, int, int] | None:
    try:
        with wave.open(source, "rb") as wf:
            if wf.getcomptype() != "NONE":
                return None
            sample_rate = int(wf.getframerate())
            channels = int(wf.getnchannels())
            sampwidth = int(wf.getsampwidth())
            nframes = int(wf.getnframes())
            if sample_rate <= 0 or channels <= 0 or nframes <= 0:
                return None
            raw = wf.readframes(nframes)
    except (wave.Error, OSError, EOFError, ValueError):
        return None

    pcm16 = _normalize_pcm_to_16bit(raw, sampwidth)
    if not pcm16:
        return None
    frame_bytes = channels * 2
    usable = len(pcm16) - (len(pcm16) % frame_bytes)
    if usable <= 0:
        return None
    return pcm16[:usable], sample_rate, channels


def _read_mf_audio_format(media_type_ptr: ctypes.c_void_p) -> tuple[int, int, int]:
    get_u32 = _com_method(
        media_type_ptr,
        7,
        ctypes.c_long,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(wintypes.UINT),
    )
    sr = wintypes.UINT(0)
    ch = wintypes.UINT(0)
    bits = wintypes.UINT(0)
    get_u32(media_type_ptr, ctypes.byref(_MF_MT_AUDIO_SAMPLES_PER_SECOND), ctypes.byref(sr))
    get_u32(media_type_ptr, ctypes.byref(_MF_MT_AUDIO_NUM_CHANNELS), ctypes.byref(ch))
    get_u32(media_type_ptr, ctypes.byref(_MF_MT_AUDIO_BITS_PER_SAMPLE), ctypes.byref(bits))
    return int(sr.value), int(ch.value), int(bits.value)


def _decode_with_media_foundation(file_path: Path) -> tuple[bytes, int, int] | None:
    """使用 Windows Media Foundation IMFSourceReader 解码任意音频文件为 16-bit PCM。"""
    apis = _get_mf_apis()
    if apis is None:
        return None
    ole32, mfplat, mfreadwrite = apis

    with com_mta_scope(ole32) as (com_ok, _hr):
        if not com_ok:
            return None

        mf_started = False
        reader = ctypes.c_void_p(None)
        partial_type = ctypes.c_void_p(None)
        actual_type = ctypes.c_void_p(None)

        try:
            if mfplat.MFStartup(_MF_VERSION, _MFSTARTUP_LITE) < 0:
                return None
            mf_started = True

            # 使用完整绝对路径；MFCreateSourceReaderFromURL 原生支持 Unicode/中文/空格/引号
            url = str(file_path.resolve())
            hr = mfreadwrite.MFCreateSourceReaderFromURL(url, None, ctypes.byref(reader))
            if hr < 0 or not reader.value:
                return None

            set_sel = _com_method(reader, 4, ctypes.c_long, wintypes.DWORD, wintypes.BOOL)
            if set_sel(reader, _MF_SOURCE_READER_ALL_STREAMS, False) < 0:
                return None
            if set_sel(reader, _MF_SOURCE_READER_FIRST_AUDIO_STREAM, True) < 0:
                return None

            if mfplat.MFCreateMediaType(ctypes.byref(partial_type)) < 0 or not partial_type.value:
                return None

            set_guid = _com_method(
                partial_type,
                24,
                ctypes.c_long,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(_GUID),
            )
            set_u32 = _com_method(
                partial_type,
                21,
                ctypes.c_long,
                ctypes.POINTER(_GUID),
                wintypes.UINT,
            )
            if set_guid(partial_type, ctypes.byref(_MF_MT_MAJOR_TYPE), ctypes.byref(_MFMediaType_Audio)) < 0:
                return None
            if set_guid(partial_type, ctypes.byref(_MF_MT_SUBTYPE), ctypes.byref(_MFAudioFormat_PCM)) < 0:
                return None
            if set_u32(partial_type, ctypes.byref(_MF_MT_AUDIO_BITS_PER_SAMPLE), 16) < 0:
                return None

            set_cur_type = _com_method(
                reader,
                7,
                ctypes.c_long,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.c_void_p,
            )
            if set_cur_type(reader, _MF_SOURCE_READER_FIRST_AUDIO_STREAM, None, partial_type) < 0:
                return None

            get_cur_type = _com_method(
                reader,
                6,
                ctypes.c_long,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_void_p),
            )
            if get_cur_type(reader, _MF_SOURCE_READER_FIRST_AUDIO_STREAM, ctypes.byref(actual_type)) < 0:
                return None
            if not actual_type.value:
                return None

            sample_rate, channels, bits = _read_mf_audio_format(actual_type)
            if sample_rate <= 0 or channels <= 0 or bits not in (8, 16, 24, 32):
                return None

            read_sample = _com_method(
                reader,
                9,
                ctypes.c_long,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(ctypes.c_longlong),
                ctypes.POINTER(ctypes.c_void_p),
            )

            chunks: list[bytes] = []
            actual_idx = wintypes.DWORD(0)
            flags = wintypes.DWORD(0)
            timestamp = ctypes.c_longlong(0)

            while True:
                sample = ctypes.c_void_p(None)
                hr = read_sample(
                    reader,
                    _MF_SOURCE_READER_FIRST_AUDIO_STREAM,
                    0,
                    ctypes.byref(actual_idx),
                    ctypes.byref(flags),
                    ctypes.byref(timestamp),
                    ctypes.byref(sample),
                )
                if hr < 0:
                    _com_release(sample)
                    return None

                try:
                    if flags.value & _MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED:
                        new_type = ctypes.c_void_p(None)
                        try:
                            if (
                                get_cur_type(
                                    reader,
                                    _MF_SOURCE_READER_FIRST_AUDIO_STREAM,
                                    ctypes.byref(new_type),
                                )
                                >= 0
                                and new_type.value
                            ):
                                sr2, ch2, bits2 = _read_mf_audio_format(new_type)
                                if sr2 > 0 and ch2 > 0 and bits2 in (8, 16, 24, 32):
                                    sample_rate, channels, bits = sr2, ch2, bits2
                        finally:
                            _com_release(new_type)

                    if sample.value:
                        media_buf = ctypes.c_void_p(None)
                        try:
                            to_contig = _com_method(
                                sample,
                                41,
                                ctypes.c_long,
                                ctypes.POINTER(ctypes.c_void_p),
                            )
                            if to_contig(sample, ctypes.byref(media_buf)) >= 0 and media_buf.value:
                                lock_fn = _com_method(
                                    media_buf,
                                    3,
                                    ctypes.c_long,
                                    ctypes.POINTER(ctypes.c_void_p),
                                    ctypes.POINTER(wintypes.DWORD),
                                    ctypes.POINTER(wintypes.DWORD),
                                )
                                unlock_fn = _com_method(media_buf, 4, ctypes.c_long)
                                data_ptr = ctypes.c_void_p(None)
                                max_len = wintypes.DWORD(0)
                                cur_len = wintypes.DWORD(0)
                                if (
                                    lock_fn(
                                        media_buf,
                                        ctypes.byref(data_ptr),
                                        ctypes.byref(max_len),
                                        ctypes.byref(cur_len),
                                    )
                                    >= 0
                                ):
                                    try:
                                        if data_ptr.value and cur_len.value > 0:
                                            chunks.append(ctypes.string_at(data_ptr.value, cur_len.value))
                                    finally:
                                        unlock_fn(media_buf)
                        finally:
                            _com_release(media_buf)
                finally:
                    _com_release(sample)

                if flags.value & _MF_SOURCE_READERF_ENDOFSTREAM:
                    break

            raw_pcm = b"".join(chunks)
            if not raw_pcm:
                return None
            pcm16 = _normalize_pcm_to_16bit(raw_pcm, bits // 8)
            if not pcm16:
                return None
            frame_bytes = channels * 2
            usable = len(pcm16) - (len(pcm16) % frame_bytes)
            if usable <= 0:
                return None
            return pcm16[:usable], sample_rate, channels
        finally:
            _com_release(actual_type)
            _com_release(partial_type)
            _com_release(reader)
            if mf_started:
                try:
                    mfplat.MFShutdown()
                except Exception as exc:
                    log_exception_throttled(
                        "audio.decoder",
                        "mf_shutdown",
                        exc,
                        context="Media Foundation MFShutdown 释放失败",
                        interval=60.0,
                    )


def decode_audio_to_pcm(
    path_or_bytes: str | os.PathLike[str] | bytes | bytearray | memoryview,
    *,
    format_hint: str = "",
    envelope_cache: EnvelopeCache | None = None,
    extract_envelope: bool = True,
) -> PcmClip | None:
    """将音频文件路径或内存字节解码为 16-bit PCM PcmClip，可选提取 30fps 口型包络。"""
    if path_or_bytes is None:
        return None

    is_windows = bool(resolve_facade_attr("IS_WINDOWS", IS_WINDOWS))
    decoded: tuple[bytes, int, int] | None = None
    source_path: Path | None = None

    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(path_or_bytes)
        if not raw_bytes:
            return None
        hint = format_hint.strip().lstrip(".").lower()
        if raw_bytes[:4] == b"RIFF" or hint == "wav":
            decoded = _decode_wav_stream(io.BytesIO(raw_bytes))
            if decoded is None:
                decoded = decode_ima_adpcm_bytes(raw_bytes)
        if decoded is None and is_windows:
            suffix = f".{hint}" if hint else ".mp3"
            tmp_path: Path | None = None
            try:
                fd, tmp_name = tempfile.mkstemp(prefix="miku_mf_", suffix=suffix)
                tmp_path = Path(tmp_name)
                try:
                    os.write(fd, raw_bytes)
                finally:
                    os.close(fd)
                decoded = _decode_with_media_foundation(tmp_path)
            except OSError:
                decoded = None
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
    else:
        try:
            source_path = Path(path_or_bytes)
        except TypeError:
            return None
        if not source_path.is_file():
            return None
        hint = (format_hint or source_path.suffix).strip().lstrip(".").lower()
        if hint == "wav" or _is_riff_wav_file(source_path):
            decoded = _decode_wav_stream(str(source_path))
            if decoded is None:
                decoded = decode_ima_adpcm_wav(source_path)
        if decoded is None and is_windows:
            decoded = _decode_with_media_foundation(source_path)

    if decoded is None:
        return None

    pcm16, sample_rate, channels = decoded
    bytes_per_sec = sample_rate * channels * 2
    if bytes_per_sec <= 0:
        return None
    duration = len(pcm16) / float(bytes_per_sec)

    envelope: tuple[float, ...] | None = None
    width_envelope: tuple[float, ...] | None = None
    if extract_envelope:
        if source_path is not None and envelope_cache is not None:
            get_viseme = getattr(envelope_cache, "get_viseme", None)
            if callable(get_viseme):
                cached_pair = get_viseme(source_path)
                if isinstance(cached_pair, tuple) and len(cached_pair) == 2:
                    envelope, width_envelope = cached_pair
            if envelope is None:
                envelope = envelope_cache.get(source_path)
        if envelope is None:
            extract_fn = resolve_facade_attr("extract_rms_envelope", extract_rms_envelope)
            if extract_fn is not extract_rms_envelope:
                # 若单测 monkeypatch 了 native_audio.extract_rms_envelope，优先遵循该替换
                envelope = tuple(extract_fn(pcm16, sample_rate, channels, 2, fps=RMS_FPS))
                _, width_envelope = extract_viseme_tracks(pcm16, sample_rate, channels, 2, fps=RMS_FPS)
                if len(width_envelope) != len(envelope):
                    width_envelope = (1.0,) * len(envelope)
            else:
                envelope, width_envelope = extract_viseme_tracks(pcm16, sample_rate, channels, 2, fps=RMS_FPS)
            if source_path is not None and envelope_cache is not None:
                put_viseme = getattr(envelope_cache, "put_viseme", None)
                if callable(put_viseme):
                    put_viseme(source_path, envelope, width_envelope)
                else:
                    envelope_cache.put(source_path, envelope)
        elif width_envelope is None:
            _, width_envelope = extract_viseme_tracks(pcm16, sample_rate, channels, 2, fps=RMS_FPS)
            if len(width_envelope) != len(envelope):
                width_envelope = (1.0,) * len(envelope)
            if source_path is not None and envelope_cache is not None:
                put_viseme = getattr(envelope_cache, "put_viseme", None)
                if callable(put_viseme):
                    put_viseme(source_path, envelope, width_envelope)
    else:
        envelope = ()
        width_envelope = ()

    return PcmClip(
        pcm=pcm16,
        sample_rate=sample_rate,
        channels=channels,
        sampwidth=2,
        duration=duration,
        envelope=envelope or (),
        width_envelope=width_envelope or (),
    )


__all__ = (
    "PcmClip",
    "_normalize_pcm_to_16bit",
    "_is_riff_wav_file",
    "_decode_wav_stream",
    "_read_mf_audio_format",
    "_decode_with_media_foundation",
    "decode_audio_to_pcm",
)

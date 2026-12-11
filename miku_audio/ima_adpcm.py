# -*- coding: utf-8 -*-
"""纯标准库 Microsoft IMA-ADPCM (wFormatTag = 0x0011) WAV 解析与解码器（零 PySide6 / 零 numpy）。

支持双通道解码且逐样本 0 LSB 误差完全一致：
1. Windows 原生极速通道：通过 ``ctypes`` 调用系统内置 ``msacm32.dll``（``imaadp32.acm``），
   单轨 28s / 16kHz 仅需 ~4ms，无需 COM 初始化；
2. 纯 Python 标准表兜底通道：完整实现 Microsoft / DVI IMA-ADPCM 步长表与 nibble 解码，
   支持单声道与多声道 4 字节交错块，非 Windows 或 ACM 不可用时自动无缝回退。
"""
from __future__ import annotations

from array import array
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import struct
import sys
import threading

from miku_core.runtime_log import log_exception_throttled

IS_WINDOWS = sys.platform == "win32"
WAVE_FORMAT_PCM = 0x0001
WAVE_FORMAT_IMA_ADPCM = 0x0011

# 标准 IMA / DVI ADPCM 4-bit nibble 索引偏移表（16 项）
_INDEX_TABLE: tuple[int, ...] = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)

# 标准 IMA / DVI ADPCM 量化步长表（89 项，索引 0..88）
_STEP_TABLE: tuple[int, ...] = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

_UNPACK_FMT_BASE = struct.Struct("<HHIIHH").unpack_from
_UNPACK_U16 = struct.Struct("<H").unpack_from
_UNPACK_U32 = struct.Struct("<I").unpack_from
_UNPACK_I16 = struct.Struct("<h").unpack_from

# 惰性构建的单声道字节级查找表：键为 (step_index << 8) | byte_val
_LUT_LOCK = threading.Lock()
_BYTE_LUT: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]] | None = None

# 惰性初始化的 Windows msacm32.dll 句柄与轻量调用锁
_ACM_LOCK = threading.Lock()
_ACM_API_INIT = False
_ACM_DLL = None

_ACM_STREAMSIZEF_SOURCE = 0x00000000
_ACM_STREAMCONVERTF_BLOCKALIGN = 0x00000004
_ACM_STREAMCONVERTF_START = 0x00000010
_ACM_STREAMCONVERTF_END = 0x00000020


@dataclass(frozen=True)
class ImaAdpcmInfo:
    """Microsoft IMA-ADPCM WAV 头元数据。"""

    format_tag: int
    channels: int
    sample_rate: int
    avg_bytes_per_sec: int
    block_align: int
    bits_per_sample: int
    samples_per_block: int
    fact_samples: int
    data_offset: int
    data_size: int
    fmt_raw: bytes

    @property
    def n_blocks(self) -> int:
        if self.block_align <= 0:
            return 0
        return self.data_size // self.block_align


def _build_byte_lut() -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    """惰性构建 89×256 字节级双 nibble 查找表（精确复现 IMA 移位公式）。"""
    global _BYTE_LUT
    lut = _BYTE_LUT
    if lut is not None:
        return lut
    with _LUT_LOCK:
        if _BYTE_LUT is not None:
            return _BYTE_LUT
        d0 = [0] * (89 * 256)
        d1 = [0] * (89 * 256)
        next_idx_shifted = [0] * (89 * 256)
        for idx in range(89):
            base = idx << 8
            step0 = _STEP_TABLE[idx]
            for byte_val in range(256):
                n0 = byte_val & 0x0F
                diff0 = step0 >> 3
                if n0 & 1:
                    diff0 += step0 >> 2
                if n0 & 2:
                    diff0 += step0 >> 1
                if n0 & 4:
                    diff0 += step0
                if n0 & 8:
                    diff0 = -diff0
                idx1 = idx + _INDEX_TABLE[n0]
                if idx1 < 0:
                    idx1 = 0
                elif idx1 > 88:
                    idx1 = 88

                n1 = byte_val >> 4
                step1 = _STEP_TABLE[idx1]
                diff1 = step1 >> 3
                if n1 & 1:
                    diff1 += step1 >> 2
                if n1 & 2:
                    diff1 += step1 >> 1
                if n1 & 4:
                    diff1 += step1
                if n1 & 8:
                    diff1 = -diff1
                idx2 = idx1 + _INDEX_TABLE[n1]
                if idx2 < 0:
                    idx2 = 0
                elif idx2 > 88:
                    idx2 = 88

                key = base | byte_val
                d0[key] = diff0
                d1[key] = diff1
                next_idx_shifted[key] = idx2 << 8
        lut = (tuple(d0), tuple(d1), tuple(next_idx_shifted))
        _BYTE_LUT = lut
        return lut


def _parse_riff_ima_adpcm(data: memoryview) -> ImaAdpcmInfo | None:
    """解析 RIFF/WAVE 字节视图；仅当为合法 Microsoft IMA-ADPCM (0x0011) 时返回头信息。"""
    n = len(data)
    if n < 36:
        return None
    if data[0:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None

    fmt_raw: bytes | None = None
    fact_samples = 0
    data_offset = -1
    data_size = 0

    pos = 12
    while pos + 8 <= n:
        chunk_id = bytes(data[pos : pos + 4])
        chunk_size = _UNPACK_U32(data, pos + 4)[0]
        payload_start = pos + 8
        payload_end = payload_start + chunk_size
        if payload_end > n:
            if chunk_id == b"data":
                # 容忍末尾轻微截断的 data 块，取实际剩余可用字节
                payload_end = n
                chunk_size = max(0, payload_end - payload_start)
            else:
                break

        if chunk_id == b"fmt ":
            fmt_raw = bytes(data[payload_start:payload_end])
        elif chunk_id == b"fact" and chunk_size >= 4:
            fact_samples = int(_UNPACK_U32(data, payload_start)[0])
        elif chunk_id == b"data" and data_offset < 0:
            data_offset = payload_start
            data_size = int(chunk_size)

        pos = payload_start + chunk_size + (chunk_size & 1)
        if fmt_raw is not None and data_offset >= 0 and fact_samples > 0:
            break

    if fmt_raw is None or len(fmt_raw) < 16 or data_offset < 0 or data_size <= 0:
        return None

    format_tag, channels, sample_rate, avg_bps, block_align, bits_per_sample = _UNPACK_FMT_BASE(fmt_raw, 0)
    if format_tag != WAVE_FORMAT_IMA_ADPCM:
        return None
    if channels <= 0 or sample_rate <= 0 or bits_per_sample != 4:
        return None

    header_bytes = 4 * channels
    if block_align < header_bytes:
        return None
    payload_bytes_per_block = block_align - header_bytes
    if channels > 1 and (payload_bytes_per_block % (4 * channels)) != 0:
        # Microsoft 多声道 IMA-ADPCM 块体按每声道 4 字节（8 样本）交替
        return None

    max_samples_per_block = 1 + (payload_bytes_per_block * 2) // channels
    samples_per_block = max_samples_per_block
    if len(fmt_raw) >= 20:
        cb_size = _UNPACK_U16(fmt_raw, 16)[0]
        if cb_size >= 2:
            declared = _UNPACK_U16(fmt_raw, 18)[0]
            if 0 < declared <= max_samples_per_block:
                samples_per_block = int(declared)
    # 为 ACM 补齐标准 20 字节 IMAADPCMWAVEFORMAT 头（若源文件省略扩展字段）
    if len(fmt_raw) < 20:
        fmt_raw = fmt_raw[:16] + struct.pack("<HH", 2, samples_per_block)

    return ImaAdpcmInfo(
        format_tag=int(format_tag),
        channels=int(channels),
        sample_rate=int(sample_rate),
        avg_bytes_per_sec=int(avg_bps),
        block_align=int(block_align),
        bits_per_sample=int(bits_per_sample),
        samples_per_block=int(samples_per_block),
        fact_samples=int(fact_samples),
        data_offset=int(data_offset),
        data_size=int(data_size),
        fmt_raw=fmt_raw,
    )


def _decode_nibble_step(nibble: int, predictor: int, step_index: int) -> tuple[int, int]:
    """单 nibble IMA-ADPCM 解码步骤（用于多声道交错与单声道半块边界）。"""
    step = _STEP_TABLE[step_index]
    diff = step >> 3
    if nibble & 1:
        diff += step >> 2
    if nibble & 2:
        diff += step >> 1
    if nibble & 4:
        diff += step
    if nibble & 8:
        predictor -= diff
    else:
        predictor += diff
    if predictor > 32767:
        predictor = 32767
    elif predictor < -32768:
        predictor = -32768
    step_index += _INDEX_TABLE[nibble]
    if step_index < 0:
        step_index = 0
    elif step_index > 88:
        step_index = 88
    return predictor, step_index


def _decode_ima_adpcm_blocks_python(info: ImaAdpcmInfo, data: memoryview) -> bytes | None:
    """纯 Python 解码 Microsoft IMA-ADPCM 块载荷为 16-bit signed LE PCM 字节。"""
    payload = data[info.data_offset : info.data_offset + info.data_size]
    if len(payload) < 4 * info.channels:
        return None

    channels = info.channels
    block_align = info.block_align
    spb = info.samples_per_block
    n_full_blocks = len(payload) // block_align
    tail_bytes = len(payload) % block_align

    if channels == 1:
        d0_lut, d1_lut, ni_lut = _build_byte_lut()
        unpack_i16 = _UNPACK_I16
        # 计算末尾残留半块可产出的样本数
        tail_samples = 0
        if tail_bytes >= 4:
            tail_samples = min(spb, 1 + (tail_bytes - 4) * 2)
        total_samples = n_full_blocks * spb + tail_samples
        if total_samples <= 0:
            return None

        out = array("h", [0]) * total_samples
        w = 0
        full_byte_pairs = (spb - 1) // 2
        has_odd_tail_nibble = ((spb - 1) & 1) == 1

        for bidx in range(n_full_blocks):
            off = bidx * block_align
            pred = unpack_i16(payload, off)[0]
            si = payload[off + 2]
            if si > 88:
                si = 88
            out[w] = pred
            w += 1
            si_shifted = si << 8
            body_start = off + 4
            body_end = body_start + full_byte_pairs
            for bv in payload[body_start:body_end]:
                key = si_shifted | bv
                pred += d0_lut[key]
                if pred > 32767:
                    pred = 32767
                elif pred < -32768:
                    pred = -32768
                out[w] = pred
                pred += d1_lut[key]
                if pred > 32767:
                    pred = 32767
                elif pred < -32768:
                    pred = -32768
                out[w + 1] = pred
                w += 2
                si_shifted = ni_lut[key]
            if has_odd_tail_nibble and body_end < off + block_align:
                nibble = payload[body_end] & 0x0F
                pred, _ = _decode_nibble_step(nibble, pred, si_shifted >> 8)
                out[w] = pred
                w += 1

        if tail_samples > 0:
            off = n_full_blocks * block_align
            pred = unpack_i16(payload, off)[0]
            si = payload[off + 2]
            if si > 88:
                si = 88
            out[w] = pred
            w += 1
            rem = tail_samples - 1
            byte_pos = off + 4
            while rem > 0 and byte_pos < len(payload):
                bv = payload[byte_pos]
                byte_pos += 1
                pred, si = _decode_nibble_step(bv & 0x0F, pred, si)
                out[w] = pred
                w += 1
                rem -= 1
                if rem > 0:
                    pred, si = _decode_nibble_step((bv >> 4) & 0x0F, pred, si)
                    out[w] = pred
                    w += 1
                    rem -= 1

        if info.fact_samples > 0 and info.fact_samples < len(out):
            del out[info.fact_samples :]
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()

    # 多声道 Microsoft IMA-ADPCM：块头 4*ch 字节，块体每声道 4 字节（8 样本）交替
    if n_full_blocks <= 0:
        return None
    total_frames = n_full_blocks * spb
    out = array("h", [0]) * (total_frames * channels)
    unpack_i16 = _UNPACK_I16
    w_frame = 0

    for bidx in range(n_full_blocks):
        off = bidx * block_align
        preds = [0] * channels
        indices = [0] * channels
        for ch in range(channels):
            preds[ch] = unpack_i16(payload, off + ch * 4)[0]
            si = payload[off + ch * 4 + 2]
            indices[ch] = 88 if si > 88 else si
            out[w_frame * channels + ch] = preds[ch]
        w_frame += 1

        frames_done = 1
        pos = off + 4 * channels
        block_end = off + block_align
        while frames_done < spb and pos + 4 * channels <= block_end:
            group_frames = min(8, spb - frames_done)
            for ch in range(channels):
                ch_pos = pos + ch * 4
                pred = preds[ch]
                si = indices[ch]
                f_idx = 0
                for b_off in range(4):
                    if f_idx >= group_frames:
                        break
                    bv = payload[ch_pos + b_off]
                    pred, si = _decode_nibble_step(bv & 0x0F, pred, si)
                    out[(w_frame + f_idx) * channels + ch] = pred
                    f_idx += 1
                    if f_idx >= group_frames:
                        break
                    pred, si = _decode_nibble_step((bv >> 4) & 0x0F, pred, si)
                    out[(w_frame + f_idx) * channels + ch] = pred
                    f_idx += 1
                preds[ch] = pred
                indices[ch] = si
            w_frame += group_frames
            frames_done += group_frames
            pos += 4 * channels

    if info.fact_samples > 0 and info.fact_samples < total_frames:
        del out[info.fact_samples * channels :]
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


if IS_WINDOWS:
    from ctypes import wintypes

    class _WAVEFORMATEX(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("wFormatTag", wintypes.WORD),
            ("nChannels", wintypes.WORD),
            ("nSamplesPerSec", wintypes.DWORD),
            ("nAvgBytesPerSec", wintypes.DWORD),
            ("nBlockAlign", wintypes.WORD),
            ("wBitsPerSample", wintypes.WORD),
            ("cbSize", wintypes.WORD),
        ]

    class _ACMSTREAMHEADER(ctypes.Structure):
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            # Win64 msacm.h：默认 8 字节自然对齐，_DRVRESERVED = 15
            _fields_ = [
                ("cbStruct", wintypes.DWORD),
                ("fdwStatus", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t),
                ("pbSrc", ctypes.c_void_p),
                ("cbSrcLength", wintypes.DWORD),
                ("cbSrcLengthUsed", wintypes.DWORD),
                ("dwSrcUser", ctypes.c_size_t),
                ("pbDst", ctypes.c_void_p),
                ("cbDstLength", wintypes.DWORD),
                ("cbDstLengthUsed", wintypes.DWORD),
                ("dwDstUser", ctypes.c_size_t),
                ("dwReservedDriver", wintypes.DWORD * 15),
            ]
        else:
            # Win32 msacm.h：#include <pshpack1.h>，_DRVRESERVED = 10
            _pack_ = 1
            _fields_ = [
                ("cbStruct", wintypes.DWORD),
                ("fdwStatus", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t),
                ("pbSrc", ctypes.c_void_p),
                ("cbSrcLength", wintypes.DWORD),
                ("cbSrcLengthUsed", wintypes.DWORD),
                ("dwSrcUser", ctypes.c_size_t),
                ("pbDst", ctypes.c_void_p),
                ("cbDstLength", wintypes.DWORD),
                ("cbDstLengthUsed", wintypes.DWORD),
                ("dwDstUser", ctypes.c_size_t),
                ("dwReservedDriver", wintypes.DWORD * 10),
            ]


def _get_msacm32():
    """惰性加载 Windows ``msacm32.dll`` 并绑定原型。"""
    global _ACM_API_INIT, _ACM_DLL
    if not IS_WINDOWS:
        return None
    if _ACM_API_INIT:
        return _ACM_DLL
    with _ACM_LOCK:
        if _ACM_API_INIT:
            return _ACM_DLL
        _ACM_API_INIT = True
        try:
            dll = ctypes.WinDLL("msacm32")
            dll.acmStreamOpen.argtypes = [
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_size_t,
                wintypes.DWORD,
            ]
            dll.acmStreamOpen.restype = wintypes.DWORD
            dll.acmStreamSize.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                wintypes.DWORD,
            ]
            dll.acmStreamSize.restype = wintypes.DWORD
            dll.acmStreamPrepareHeader.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_ACMSTREAMHEADER),
                wintypes.DWORD,
            ]
            dll.acmStreamPrepareHeader.restype = wintypes.DWORD
            dll.acmStreamConvert.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_ACMSTREAMHEADER),
                wintypes.DWORD,
            ]
            dll.acmStreamConvert.restype = wintypes.DWORD
            dll.acmStreamUnprepareHeader.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_ACMSTREAMHEADER),
                wintypes.DWORD,
            ]
            dll.acmStreamUnprepareHeader.restype = wintypes.DWORD
            dll.acmStreamClose.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            dll.acmStreamClose.restype = wintypes.DWORD
            _ACM_DLL = dll
        except (OSError, AttributeError):
            _ACM_DLL = None
        return _ACM_DLL


def _decode_with_msacm(info: ImaAdpcmInfo, data: memoryview) -> bytes | None:
    """使用 Windows 系统内置 ``msacm32.dll`` (imaadp32.acm) 极速解码整块对齐的 IMA-ADPCM。"""
    if not IS_WINDOWS:
        return None
    # 仅对标准整块对齐载荷启用 ACM，非整块半尾数据交给纯 Python 精确处理
    if info.data_size <= 0 or (info.data_size % info.block_align) != 0:
        return None
    dll = _get_msacm32()
    if dll is None:
        return None

    src_bytes = bytes(data[info.data_offset : info.data_offset + info.data_size])
    dst_block_align = info.channels * 2
    dst_fmt = _WAVEFORMATEX(
        WAVE_FORMAT_PCM,
        info.channels,
        info.sample_rate,
        info.sample_rate * dst_block_align,
        dst_block_align,
        16,
        0,
    )
    src_fmt_buf = ctypes.create_string_buffer(info.fmt_raw, len(info.fmt_raw))

    with _ACM_LOCK:
        has = ctypes.c_void_p(None)
        mmr = dll.acmStreamOpen(
            ctypes.byref(has),
            None,
            src_fmt_buf,
            ctypes.byref(dst_fmt),
            None,
            0,
            0,
            0,
        )
        if mmr != 0 or not has.value:
            return None

        prepared = False
        hdr = _ACMSTREAMHEADER()
        try:
            dst_size = wintypes.DWORD(0)
            if dll.acmStreamSize(has, len(src_bytes), ctypes.byref(dst_size), _ACM_STREAMSIZEF_SOURCE) != 0:
                return None
            expected_bytes = info.n_blocks * info.samples_per_block * dst_block_align
            alloc_size = max(int(dst_size.value), expected_bytes)
            if alloc_size <= 0:
                return None

            src_buf = ctypes.create_string_buffer(src_bytes, len(src_bytes))
            dst_buf = ctypes.create_string_buffer(alloc_size)
            hdr.cbStruct = ctypes.sizeof(_ACMSTREAMHEADER)
            hdr.pbSrc = ctypes.addressof(src_buf)
            hdr.cbSrcLength = len(src_bytes)
            hdr.pbDst = ctypes.addressof(dst_buf)
            hdr.cbDstLength = alloc_size

            if dll.acmStreamPrepareHeader(has, ctypes.byref(hdr), 0) != 0:
                return None
            prepared = True

            flags = _ACM_STREAMCONVERTF_BLOCKALIGN | _ACM_STREAMCONVERTF_START | _ACM_STREAMCONVERTF_END
            if dll.acmStreamConvert(has, ctypes.byref(hdr), flags) != 0:
                return None
            if int(hdr.cbSrcLengthUsed) != len(src_bytes):
                return None
            used = int(hdr.cbDstLengthUsed)
            if used <= 0 or (used % dst_block_align) != 0:
                return None
            pcm = dst_buf.raw[:used]
        finally:
            if prepared:
                try:
                    dll.acmStreamUnprepareHeader(has, ctypes.byref(hdr), 0)
                except Exception as exc:
                    log_exception_throttled(
                        "audio.ima_adpcm",
                        "acm_unprepare",
                        exc,
                        context="IMA-ADPCM acmStreamUnprepareHeader 失败",
                        interval=60.0,
                    )
            try:
                dll.acmStreamClose(has, 0)
            except Exception as exc:
                log_exception_throttled(
                    "audio.ima_adpcm",
                    "acm_close",
                    exc,
                    context="IMA-ADPCM acmStreamClose 失败",
                    interval=60.0,
                )

    if info.fact_samples > 0:
        max_bytes = info.fact_samples * dst_block_align
        if len(pcm) > max_bytes:
            pcm = pcm[:max_bytes]
    return pcm if pcm else None


def parse_ima_adpcm_wav_info(
    path_or_bytes: str | os.PathLike[str] | bytes | bytearray | memoryview,
) -> ImaAdpcmInfo | None:
    """读取并返回 Microsoft IMA-ADPCM WAV 的头信息；非 IMA-ADPCM 返回 ``None``。"""
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        return _parse_riff_ima_adpcm(memoryview(path_or_bytes))
    try:
        path = Path(path_or_bytes)
    except TypeError:
        return None
    if not path.is_file():
        return None
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            raw = head + fh.read()
    except OSError:
        return None
    return _parse_riff_ima_adpcm(memoryview(raw))


def decode_ima_adpcm_bytes(
    data: bytes | bytearray | memoryview,
    *,
    use_acm: bool = True,
) -> tuple[bytes, int, int] | None:
    """从内存字节解码 Microsoft IMA-ADPCM WAV，返回 ``(pcm16_bytes, sample_rate, channels)``。"""
    if not data:
        return None
    mv = memoryview(data)
    info = _parse_riff_ima_adpcm(mv)
    if info is None:
        return None

    pcm16: bytes | None = None
    if use_acm and IS_WINDOWS:
        pcm16 = _decode_with_msacm(info, mv)
    if pcm16 is None:
        pcm16 = _decode_ima_adpcm_blocks_python(info, mv)
    if not pcm16:
        return None

    frame_bytes = info.channels * 2
    usable = len(pcm16) - (len(pcm16) % frame_bytes)
    if usable <= 0:
        return None
    return pcm16[:usable], info.sample_rate, info.channels


def decode_ima_adpcm_wav(
    path: str | os.PathLike[str],
    *,
    use_acm: bool = True,
) -> tuple[bytes, int, int] | None:
    """解码 Microsoft IMA-ADPCM WAV 文件，返回 ``(pcm16_bytes, sample_rate, channels)``；非 IMA-ADPCM 返回 ``None``。"""
    try:
        file_path = Path(path)
    except TypeError:
        return None
    if not file_path.is_file():
        return None

    try:
        with file_path.open("rb") as fh:
            head = fh.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            # 快速探测 fmt 块中的 wFormatTag，非 0x0011 立即退出，避免整文件读入
            fmt_tag = None
            while True:
                ch_hdr = fh.read(8)
                if len(ch_hdr) < 8:
                    break
                cid = ch_hdr[:4]
                csz = _UNPACK_U32(ch_hdr, 4)[0]
                if cid == b"fmt ":
                    if csz < 16:
                        return None
                    tag_bytes = fh.read(2)
                    if len(tag_bytes) < 2:
                        return None
                    fmt_tag = _UNPACK_U16(tag_bytes, 0)[0]
                    break
                fh.seek(csz + (csz & 1), os.SEEK_CUR)
            if fmt_tag != WAVE_FORMAT_IMA_ADPCM:
                return None
            fh.seek(0)
            raw = fh.read()
    except OSError:
        return None

    return decode_ima_adpcm_bytes(raw, use_acm=use_acm)


__all__ = (
    "WAVE_FORMAT_IMA_ADPCM",
    "ImaAdpcmInfo",
    "parse_ima_adpcm_wav_info",
    "decode_ima_adpcm_bytes",
    "decode_ima_adpcm_wav",
)

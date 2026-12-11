# -*- coding: utf-8 -*-
"""本地自定义白噪音轨安全导入、22kHz 单声道 150ms 等功率交叉淡化与 IMA-ADPCM 4:1 压缩存储（零 PySide6）。"""
from __future__ import annotations

from array import array
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
import time
import uuid

from miku_audio.audio_decoder import decode_audio_to_pcm
from miku_audio.ima_adpcm import (
    WAVE_FORMAT_IMA_ADPCM,
    _INDEX_TABLE,
    _STEP_TABLE,
)

MAX_CUSTOM_AMBIENT_TRACKS = 4
MAX_IMPORT_FILE_BYTES = 30 * 1024 * 1024
MAX_LOOP_SECONDS = 90.0
CUSTOM_SAMPLE_RATE = 22050
CROSSFADE_MS = 150
ALLOWED_AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".flac", ".m4a", ".ogg"})
CUSTOM_TRACK_PREFIX = "custom:"

_IMA_BLOCK_ALIGN = 256
_IMA_SAMPLES_PER_BLOCK = 505
_TRACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{3,31}$")
_REPLACE_BACKOFFS = (0.02, 0.04, 0.08, 0.12)


def is_custom_track_key(key: str) -> bool:
    """判断轨道键是否为合法的 `custom:<track_id>` 格式。"""
    if not isinstance(key, str) or not key.startswith(CUSTOM_TRACK_PREFIX):
        return False
    return bool(_TRACK_ID_RE.match(key[len(CUSTOM_TRACK_PREFIX) :]))


def extract_custom_track_id(key_or_id: str) -> str:
    """从 `custom:<id>` 或纯 `<id>` 提取经校验的合法轨道 ID，非法返回空串。"""
    raw = str(key_or_id or "").strip()
    if raw.startswith(CUSTOM_TRACK_PREFIX):
        raw = raw[len(CUSTOM_TRACK_PREFIX) :]
    return raw if _TRACK_ID_RE.match(raw) else ""


def make_custom_track_key(track_id: str) -> str:
    clean_id = extract_custom_track_id(track_id)
    if not clean_id:
        raise ValueError(f"非法的自定义音轨 ID：{track_id!r}")
    return f"{CUSTOM_TRACK_PREFIX}{clean_id}"


def _is_unc_or_device_path(raw: str) -> bool:
    """拦截 UNC 网络共享（\\\\server\\share、//server/share）及 Windows 设备路径（\\\\.\\、\\\\?\\）。"""
    text = str(raw or "").strip()
    if not text:
        return True
    if text.startswith(("\\\\", "//", "\\/", "/\\")):
        return True
    low = text.lower()
    if low.startswith(("\\\\.\\", "\\\\?\\", "//./", "//?/")):
        return True
    return False


def validate_import_path(src_path: str | os.PathLike[str]) -> Path:
    """严格校验待导入音频路径：拦截 UNC/设备路径、符号链接越界、非法扩展名与超大文件。"""
    raw = os.fspath(src_path)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="strict")
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        raise ValueError("音频路径不能为空或包含非法字符。")
    if _is_unc_or_device_path(text):
        raise ValueError("出于安全限制，不支持导入网络共享路径（UNC）或设备路径。")

    path = Path(text)
    suffix = path.suffix.lower()
    if suffix not in ALLOWED_AUDIO_EXTENSIONS:
        allowed = " / ".join(sorted(ALLOWED_AUDIO_EXTENSIONS))
        raise ValueError(f"不支持的音频格式（仅支持 {allowed}）。")

    # 符号链接越界校验：拒绝指向其他目录、网络路径或非法后缀的符号链接
    if path.is_symlink() or os.path.islink(text):
        try:
            resolved = path.resolve(strict=True)
            parent_resolved = path.parent.resolve(strict=True)
        except OSError as exc:
            raise ValueError("无法解析音频符号链接目标。") from exc
        if _is_unc_or_device_path(str(resolved)):
            raise ValueError("出于安全限制，符号链接禁止指向网络共享或设备路径。")
        if resolved.suffix.lower() not in ALLOWED_AUDIO_EXTENSIONS:
            raise ValueError("符号链接目标不是允许的音频格式。")
        try:
            resolved.relative_to(parent_resolved)
        except ValueError as exc:
            raise ValueError("出于安全限制，不支持导入指向外部目录的符号链接文件。") from exc
    else:
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise ValueError("找不到指定的音频文件。") from exc
        if _is_unc_or_device_path(str(resolved)):
            raise ValueError("出于安全限制，不支持导入网络共享或设备路径。")
        # 检查父路径链中是否存在符号链接把路径重定向到 UNC / 非白名单后缀
        if resolved.suffix.lower() not in ALLOWED_AUDIO_EXTENSIONS:
            raise ValueError("解析后的文件不是允许的音频格式。")

    if not resolved.is_file():
        raise ValueError("所选路径不是普通音频文件。")

    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise ValueError("无法读取音频文件大小。") from exc
    if size <= 0:
        raise ValueError("音频文件为空，无法导入。")
    if size > MAX_IMPORT_FILE_BYTES:
        mb = MAX_IMPORT_FILE_BYTES // (1024 * 1024)
        raise ValueError(f"音频文件过大（超过 {mb} MB 上限），请选择更轻量的环境音片段。")
    return resolved


def _pcm16_to_mono_array(pcm: bytes, channels: int) -> array:
    """将 16-bit LE PCM（单声道或多声道交错）转为单声道 signed int16 array('h')。"""
    src = array("h")
    usable = len(pcm) - (len(pcm) % (max(1, channels) * 2))
    src.frombytes(pcm[:usable])
    if sys.byteorder != "little":
        src.byteswap()
    if channels <= 1:
        return src
    n_frames = len(src) // channels
    if channels == 2:
        mono = array("h", ((src[i] + src[i + 1]) >> 1 for i in range(0, n_frames * 2, 2)))
        return mono
    inv_ch = 1.0 / channels
    mono = array("h", [0]) * n_frames
    for f in range(n_frames):
        base = f * channels
        total = 0
        for c in range(channels):
            total += src[base + c]
        mono[f] = int(total * inv_ch)
    return mono


def _resample_mono_linear(samples: array, src_rate: int, dst_rate: int) -> array:
    """线性插值重采样至目标采样率（同采样率零开销直通）。"""
    n_in = len(samples)
    if n_in == 0 or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return array("h", samples)
    n_out = max(1, int(round(n_in * (dst_rate / float(src_rate)))))
    if n_in == 1:
        return array("h", [samples[0]]) * n_out
    out = array("h", [0]) * n_out
    ratio = src_rate / float(dst_rate)
    max_idx = n_in - 1
    for i in range(n_out):
        pos = i * ratio
        idx = int(pos)
        if idx >= max_idx:
            out[i] = samples[max_idx]
        else:
            frac = pos - idx
            s0 = samples[idx]
            s1 = samples[idx + 1]
            val = int(s0 + (s1 - s0) * frac)
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            out[i] = val
    return out


def apply_equal_power_loop_crossfade(
    samples: array,
    sample_rate: int = CUSTOM_SAMPLE_RATE,
    crossfade_ms: float = CROSSFADE_MS,
) -> array:
    """执行等功率余弦首尾交叉淡化（默认 150ms），消除无缝循环播放时的首尾咔嗒音。

    原理：将末尾 ``xfade`` 样本叠入开头 ``xfade`` 样本并缩短总长 ``xfade`` 帧，
    使第 0 帧恰好承接末尾截断点下一时刻的波形，循环回到第 0 帧时零相位跳变。
    """
    n = len(samples)
    if n < 32:
        return array("h", samples)
    xfade = int(round(sample_rate * (float(crossfade_ms) / 1000.0)))
    xfade = min(xfade, n // 3)
    if xfade < 8:
        return array("h", samples)

    loop_len = n - xfade
    out = array("h", samples[:loop_len])
    half_pi = 0.5 * math.pi
    inv_xfade = 1.0 / float(xfade)
    sin = math.sin
    cos = math.cos
    for i in range(xfade):
        angle = half_pi * (i * inv_xfade)
        mixed = int(round(samples[i] * sin(angle) + samples[loop_len + i] * cos(angle)))
        if mixed > 32767:
            mixed = 32767
        elif mixed < -32768:
            mixed = -32768
        out[i] = mixed
    return out


def encode_ima_adpcm_wav(
    samples: array,
    *,
    sample_rate: int = CUSTOM_SAMPLE_RATE,
    block_align: int = _IMA_BLOCK_ALIGN,
) -> bytes:
    """将单声道 16-bit PCM 样本编码为标准 Microsoft IMA-ADPCM (0x0011) 4:1 压缩 WAV 字节。"""
    n_samples = len(samples)
    if n_samples <= 0:
        raise ValueError("无法编码空音频样本。")
    if block_align < 8 or (block_align % 4) != 0:
        raise ValueError("IMA-ADPCM block_align 必须为 >= 8 的 4 字节倍数。")

    samples_per_block = 1 + (block_align - 4) * 2
    n_blocks = (n_samples + samples_per_block - 1) // samples_per_block
    data_size = n_blocks * block_align
    payload = bytearray(data_size)

    step_table = _STEP_TABLE
    index_table = _INDEX_TABLE
    pack_hdr = struct.Struct("<hBB").pack_into

    step_index = 0
    for bidx in range(n_blocks):
        start = bidx * samples_per_block
        off = bidx * block_align
        pred = int(samples[start]) if start < n_samples else 0
        # 若为首块且存在第 2 个样本，以首差值估算一个更贴合的初始步长索引以减小首帧失真
        if bidx == 0 and n_samples > 1:
            init_delta = abs(int(samples[1]) - pred)
            est = 0
            while est < 88 and step_table[est] < init_delta:
                est += 1
            step_index = est

        pack_hdr(payload, off, pred, step_index, 0)
        write_pos = off + 4
        sample_idx = start + 1
        pair_count = (samples_per_block - 1) // 2

        for _ in range(pair_count):
            # 低 4 位 nibble（先样本）
            s0 = int(samples[sample_idx]) if sample_idx < n_samples else pred
            sample_idx += 1
            diff = s0 - pred
            if diff < 0:
                sign = 8
                diff = -diff
            else:
                sign = 0
            step = step_table[step_index]
            n0 = 0
            vpdiff = step >> 3
            if diff >= step:
                n0 = 4
                diff -= step
                vpdiff += step
            step >>= 1
            if diff >= step:
                n0 |= 2
                diff -= step
                vpdiff += step
            step >>= 1
            if diff >= step:
                n0 |= 1
                vpdiff += step
            if sign:
                pred -= vpdiff
                if pred < -32768:
                    pred = -32768
            else:
                pred += vpdiff
                if pred > 32767:
                    pred = 32767
            n0 |= sign
            step_index += index_table[n0]
            if step_index < 0:
                step_index = 0
            elif step_index > 88:
                step_index = 88

            # 高 4 位 nibble（后样本）
            s1 = int(samples[sample_idx]) if sample_idx < n_samples else pred
            sample_idx += 1
            diff = s1 - pred
            if diff < 0:
                sign = 8
                diff = -diff
            else:
                sign = 0
            step = step_table[step_index]
            n1 = 0
            vpdiff = step >> 3
            if diff >= step:
                n1 = 4
                diff -= step
                vpdiff += step
            step >>= 1
            if diff >= step:
                n1 |= 2
                diff -= step
                vpdiff += step
            step >>= 1
            if diff >= step:
                n1 |= 1
                vpdiff += step
            if sign:
                pred -= vpdiff
                if pred < -32768:
                    pred = -32768
            else:
                pred += vpdiff
                if pred > 32767:
                    pred = 32767
            n1 |= sign
            step_index += index_table[n1]
            if step_index < 0:
                step_index = 0
            elif step_index > 88:
                step_index = 88

            payload[write_pos] = n0 | (n1 << 4)
            write_pos += 1

    avg_bytes_per_sec = max(1, int(round(sample_rate * block_align / float(samples_per_block))))
    fmt_chunk = struct.pack(
        "<4sIHHIIHHHH",
        b"fmt ",
        20,
        WAVE_FORMAT_IMA_ADPCM,
        1,
        int(sample_rate),
        avg_bytes_per_sec,
        block_align,
        4,
        2,
        samples_per_block,
    )
    fact_chunk = struct.pack("<4sII", b"fact", 4, n_samples)
    data_hdr = struct.pack("<4sI", b"data", data_size)
    riff_size = 4 + len(fmt_chunk) + len(fact_chunk) + len(data_hdr) + data_size
    riff_hdr = struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE")
    return riff_hdr + fmt_chunk + fact_chunk + data_hdr + bytes(payload)


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    replaced = False
    try:
        with open(temp, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        for attempt in range(len(_REPLACE_BACKOFFS) + 1):
            try:
                temp.replace(target)
                replaced = True
                break
            except PermissionError:
                if attempt >= len(_REPLACE_BACKOFFS):
                    raise
                time.sleep(_REPLACE_BACKOFFS[attempt])
    finally:
        if not replaced:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def _sanitize_display_name(raw_name: str | None, fallback_stem: str) -> str:
    candidate = " ".join(str(raw_name or "").split()).strip()
    if not candidate:
        candidate = " ".join(str(fallback_stem or "").split()).strip()
    candidate = "".join(ch for ch in candidate if ch.isprintable()).strip(" ._-/\\")
    if not candidate:
        candidate = "自定义音轨"
    return candidate[:16]


class CustomAmbientStore:
    """管理最多 4 条用户本地自定义白噪音轨（转码压缩存储、索引持久化与权重读写）。"""

    def __init__(self, data_dir: str | os.PathLike[str]):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "ambient_custom"
        self.index_path = self.root / "index.json"

    def has_index(self) -> bool:
        return self.index_path.is_file()

    def _read_raw_tracks(self) -> list[dict]:
        if not self.index_path.is_file():
            return []
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError):
            return []
        entries = raw.get("tracks") if isinstance(raw, dict) else None
        if not isinstance(entries, list):
            return []
        valid: list[dict] = []
        seen: set[str] = set()
        for item in entries:
            if not isinstance(item, dict):
                continue
            tid = extract_custom_track_id(str(item.get("id") or ""))
            if not tid or tid in seen:
                continue
            wav_path = self.root / f"{tid}.wav"
            if not wav_path.is_file():
                continue
            seen.add(tid)
            try:
                vol = max(0, min(100, int(item.get("volume", 0))))
            except (TypeError, ValueError):
                vol = 0
            try:
                dur = max(0.0, float(item.get("duration_sec", 0.0)))
            except (TypeError, ValueError):
                dur = 0.0
            try:
                sz = max(0, int(item.get("size_bytes", wav_path.stat().st_size)))
            except (TypeError, ValueError, OSError):
                sz = 0
            valid.append({
                "id": tid,
                "key": f"{CUSTOM_TRACK_PREFIX}{tid}",
                "name": _sanitize_display_name(item.get("name"), tid),
                "file": f"{tid}.wav",
                "duration_sec": round(dur, 2),
                "size_bytes": sz,
                "volume": vol,
                "created_at": str(item.get("created_at") or ""),
            })
            if len(valid) >= MAX_CUSTOM_AMBIENT_TRACKS:
                break
        return valid

    def _write_tracks(self, tracks: list[dict]) -> None:
        payload = {
            "version": 1,
            "tracks": [
                {
                    "id": item["id"],
                    "name": item["name"],
                    "file": f"{item['id']}.wav",
                    "duration_sec": round(float(item.get("duration_sec", 0.0)), 2),
                    "size_bytes": int(item.get("size_bytes", 0)),
                    "volume": max(0, min(100, int(item.get("volume", 0)))),
                    "created_at": str(item.get("created_at") or ""),
                }
                for item in tracks[:MAX_CUSTOM_AMBIENT_TRACKS]
            ],
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        _atomic_write_bytes(self.index_path, raw)

    def list_tracks(self) -> list[dict]:
        """列出全部已导入且文件存在的自定义白噪音轨。"""
        tracks = self._read_raw_tracks()
        for item in tracks:
            item["wav_path"] = str(self.root / item["file"])
        return tracks

    def track_wav_path(self, track_id: str) -> Path | None:
        """根据 track_id 或 `custom:<id>` 返回安全的本地转码 WAV 路径，不存在或非法返回 None。"""
        clean_id = extract_custom_track_id(track_id)
        if not clean_id:
            return None
        candidate = self.root / f"{clean_id}.wav"
        try:
            resolved_root = self.root.resolve()
            resolved_wav = candidate.resolve(strict=True)
            resolved_wav.relative_to(resolved_root)
        except (OSError, ValueError):
            return None
        if not resolved_wav.is_file():
            return None
        return resolved_wav

    def track_label(self, track_id: str) -> str:
        clean_id = extract_custom_track_id(track_id)
        if not clean_id:
            return ""
        for item in self._read_raw_tracks():
            if item["id"] == clean_id:
                return str(item["name"])
        return clean_id[:8]

    def mix_weights(self) -> dict[str, int]:
        """返回持久化保存的自定义轨道多轨权重映射 `{ 'custom:<id>': 0..100 }`。"""
        return {item["key"]: int(item.get("volume", 0)) for item in self._read_raw_tracks()}

    def set_mix_weights(self, weights: dict[str, int]) -> dict[str, int]:
        """更新已存在自定义轨道的多轨权重并原子写回 index.json。"""
        tracks = self._read_raw_tracks()
        if not tracks or not isinstance(weights, dict):
            return {item["key"]: int(item.get("volume", 0)) for item in tracks}
        changed = False
        for item in tracks:
            key = item["key"]
            if key in weights:
                raw_v = weights[key]
                try:
                    if isinstance(raw_v, bool):
                        continue
                    v = max(0, min(100, int(round(float(raw_v)))))
                except (TypeError, ValueError, OverflowError):
                    continue
                if item["volume"] != v:
                    item["volume"] = v
                    changed = True
        if changed:
            self._write_tracks(tracks)
        return {item["key"]: int(item.get("volume", 0)) for item in tracks}

    def import_file(
        self,
        src_path: str | os.PathLike[str],
        display_name: str | None = None,
    ) -> dict:
        """安全校验并一次性解码、重采样（22050Hz 单声道）、150ms 交叉淡化与 IMA-ADPCM 4:1 压缩入库。"""
        existing = self._read_raw_tracks()
        if len(existing) >= MAX_CUSTOM_AMBIENT_TRACKS:
            raise ValueError(f"最多只能保留 {MAX_CUSTOM_AMBIENT_TRACKS} 条自定义白噪音轨道，请先移除不需要的轨道。")

        resolved = validate_import_path(src_path)
        clip = decode_audio_to_pcm(resolved, extract_envelope=False)
        if clip is None or not clip.pcm:
            raise ValueError("无法解码该音频文件，请确认文件未损坏且为标准音频格式。")

        mono = _pcm16_to_mono_array(clip.pcm, int(clip.channels or 1))
        if len(mono) < 32:
            raise ValueError("音频片段过短，无法制成循环白噪音。")

        resampled = _resample_mono_linear(mono, int(clip.sample_rate), CUSTOM_SAMPLE_RATE)
        max_samples = int(round(CUSTOM_SAMPLE_RATE * MAX_LOOP_SECONDS))
        # 若原音频超过上限，预留交叉淡化尾部空间再截断，确保最终循环时长严格 <= 90s
        xfade_samples = int(round(CUSTOM_SAMPLE_RATE * (CROSSFADE_MS / 1000.0)))
        if len(resampled) > max_samples + xfade_samples:
            resampled = array("h", resampled[: max_samples + xfade_samples])

        looped = apply_equal_power_loop_crossfade(
            resampled,
            sample_rate=CUSTOM_SAMPLE_RATE,
            crossfade_ms=CROSSFADE_MS,
        )
        if len(looped) > max_samples:
            looped = array("h", looped[:max_samples])

        adpcm_bytes = encode_ima_adpcm_wav(looped, sample_rate=CUSTOM_SAMPLE_RATE)
        track_id = f"trk_{uuid.uuid4().hex[:10]}"
        wav_target = self.root / f"{track_id}.wav"
        _atomic_write_bytes(wav_target, adpcm_bytes)

        name = _sanitize_display_name(display_name, resolved.stem)
        # 重名自动追加数字后缀，避免 UI 混淆
        used_names = {item["name"] for item in existing}
        if name in used_names:
            base = name[:13]
            idx = 2
            while f"{base}{idx}" in used_names:
                idx += 1
            name = f"{base}{idx}"

        entry = {
            "id": track_id,
            "key": f"{CUSTOM_TRACK_PREFIX}{track_id}",
            "name": name,
            "file": f"{track_id}.wav",
            "duration_sec": round(len(looped) / float(CUSTOM_SAMPLE_RATE), 2),
            "size_bytes": len(adpcm_bytes),
            "volume": 50,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        existing.append(entry)
        self._write_tracks(existing)
        result = dict(entry)
        result["wav_path"] = str(wav_target)
        return result

    def remove_track(self, track_id: str) -> bool:
        """移除指定自定义白噪音轨并清理磁盘文件与索引记录。"""
        clean_id = extract_custom_track_id(track_id)
        if not clean_id:
            return False
        existing = self._read_raw_tracks()
        kept = [item for item in existing if item["id"] != clean_id]
        wav_path = self.root / f"{clean_id}.wav"
        removed = len(kept) != len(existing) or wav_path.is_file()
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass
        if len(kept) != len(existing):
            self._write_tracks(kept)
        return removed


__all__ = (
    "MAX_CUSTOM_AMBIENT_TRACKS",
    "MAX_IMPORT_FILE_BYTES",
    "MAX_LOOP_SECONDS",
    "CUSTOM_SAMPLE_RATE",
    "CROSSFADE_MS",
    "ALLOWED_AUDIO_EXTENSIONS",
    "CUSTOM_TRACK_PREFIX",
    "is_custom_track_key",
    "extract_custom_track_id",
    "make_custom_track_key",
    "validate_import_path",
    "apply_equal_power_loop_crossfade",
    "encode_ima_adpcm_wav",
    "CustomAmbientStore",
)

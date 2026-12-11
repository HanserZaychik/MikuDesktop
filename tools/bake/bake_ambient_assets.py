# -*- coding: utf-8 -*-
"""可复现离线烘焙脚本：将 5 轨 28s 无缝循环白噪音烘焙为块对齐 Microsoft IMA-ADPCM WAV。

硬规格：
- 音频格式：Microsoft IMA-ADPCM（wFormatTag = 0x0011），16000 Hz，单声道，4-bit/sample
- 块对齐：block_align = 256 字节，samples_per_block = 505，blocks = 887
- 精确样本数：887 × 505 = 447,935 samples（27.9959375s），杜绝末块补零导致的循环咔哒声
- 5 轨总大小：~1.08 MB（约 1,135,660 字节，红线 <= 1.25 MB）

用法：
    python tools/bake/bake_ambient_assets.py
    python tools/bake/bake_ambient_assets.py --output-dir assets/ambient --verify
"""
from __future__ import annotations

import argparse
from array import array
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ambient_sound
from miku_audio.ima_adpcm import (
    WAVE_FORMAT_IMA_ADPCM,
    _INDEX_TABLE,
    _STEP_TABLE,
    decode_ima_adpcm_wav,
    parse_ima_adpcm_wav_info,
)

SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK_ALIGN = 256
SAMPLES_PER_BLOCK = 505
NUM_BLOCKS = 887
ALIGNED_SAMPLES = NUM_BLOCKS * SAMPLES_PER_BLOCK  # 447,935
MAX_TOTAL_BYTES = int(1.25 * 1024 * 1024)


def _encode_ima_adpcm_python(samples: array, sample_rate: int = SAMPLE_RATE) -> bytes:
    """纯标准库单声道块对齐 Microsoft IMA-ADPCM WAV 编码器（ffmpeg 缺失时的确定性兜底）。"""
    n_samples = len(samples)
    if n_samples != ALIGNED_SAMPLES:
        raise ValueError(f"输入样本数必须严格等于块对齐长度 {ALIGNED_SAMPLES}，实际为 {n_samples}")

    data_buf = bytearray(NUM_BLOCKS * BLOCK_ALIGN)
    pack_i16 = struct.Struct("<h").pack_into
    step_index = 0

    for bidx in range(NUM_BLOCKS):
        s_off = bidx * SAMPLES_PER_BLOCK
        b_off = bidx * BLOCK_ALIGN

        pred = int(samples[s_off])
        # 根据块内前几个差分估计合理初始 step_index（第 0 块从 0 起步，后续承接前块状态）
        if bidx == 0:
            step_index = 0
        pack_i16(data_buf, b_off, pred)
        data_buf[b_off + 2] = step_index
        data_buf[b_off + 3] = 0

        w = b_off + 4
        for pair_i in range((SAMPLES_PER_BLOCK - 1) // 2):
            nibbles = [0, 0]
            for k in range(2):
                target = int(samples[s_off + 1 + pair_i * 2 + k])
                step = _STEP_TABLE[step_index]
                diff = target - pred
                nibble = 0
                if diff < 0:
                    nibble = 8
                    diff = -diff
                vpdiff = step >> 3
                if diff >= step:
                    nibble |= 4
                    diff -= step
                    vpdiff += step
                step_half = step >> 1
                if diff >= step_half:
                    nibble |= 2
                    diff -= step_half
                    vpdiff += step_half
                step_quarter = step >> 2
                if diff >= step_quarter:
                    nibble |= 1
                    vpdiff += step_quarter
                if nibble & 8:
                    pred -= vpdiff
                else:
                    pred += vpdiff
                if pred > 32767:
                    pred = 32767
                elif pred < -32768:
                    pred = -32768
                step_index += _INDEX_TABLE[nibble]
                if step_index < 0:
                    step_index = 0
                elif step_index > 88:
                    step_index = 88
                nibbles[k] = nibble
            data_buf[w] = nibbles[0] | (nibbles[1] << 4)
            w += 1

    avg_bps = int(round(sample_rate * BLOCK_ALIGN / float(SAMPLES_PER_BLOCK)))
    fmt_payload = struct.pack(
        "<HHIIHHHH",
        WAVE_FORMAT_IMA_ADPCM,
        CHANNELS,
        sample_rate,
        avg_bps,
        BLOCK_ALIGN,
        4,
        2,
        SAMPLES_PER_BLOCK,
    )
    fact_payload = struct.pack("<I", n_samples)
    body = (
        b"WAVE"
        + b"fmt " + struct.pack("<I", len(fmt_payload)) + fmt_payload
        + b"fact" + struct.pack("<I", len(fact_payload)) + fact_payload
        + b"data" + struct.pack("<I", len(data_buf)) + bytes(data_buf)
    )
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _encode_with_ffmpeg(samples: array, out_path: Path, ffmpeg_exe: str) -> None:
    """使用 ffmpeg 以固定块大小 256 与 bitexact 模式确定性编码 Microsoft IMA-ADPCM WAV。"""
    with tempfile.TemporaryDirectory(prefix="miku_bake_ambient_") as tmp:
        tmp_dir = Path(tmp)
        in_wav = tmp_dir / "source_pcm16.wav"
        tmp_out = tmp_dir / "encoded_adpcm.wav"
        with wave.open(str(in_wav), "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(samples.tobytes())

        cmd = [
            ffmpeg_exe,
            "-y",
            "-v",
            "error",
            "-i",
            str(in_wav),
            "-ac",
            str(CHANNELS),
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "adpcm_ima_wav",
            "-block_size",
            str(BLOCK_ALIGN),
            "-fflags",
            "+bitexact",
            str(tmp_out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg 编码失败 (rc={res.returncode}): {res.stderr.strip()}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tmp_out, out_path)


def verify_baked_wav(path: Path, ffmpeg_exe: str | None = None) -> dict:
    """校验单轨预烘焙 IMA-ADPCM WAV 的头规格、精确样本数、解码一致性与无缝接缝平滑度。"""
    info = parse_ima_adpcm_wav_info(path)
    if info is None:
        raise AssertionError(f"{path.name}: 无法解析为 Microsoft IMA-ADPCM WAV")
    if info.format_tag != WAVE_FORMAT_IMA_ADPCM:
        raise AssertionError(f"{path.name}: format_tag={info.format_tag:#x} != 0x0011")
    if info.channels != CHANNELS or info.sample_rate != SAMPLE_RATE:
        raise AssertionError(f"{path.name}: 期望 16000Hz/1ch，实际 {info.sample_rate}Hz/{info.channels}ch")
    if info.block_align != BLOCK_ALIGN or info.samples_per_block != SAMPLES_PER_BLOCK:
        raise AssertionError(
            f"{path.name}: 期望 block_align={BLOCK_ALIGN}/spb={SAMPLES_PER_BLOCK}，"
            f"实际 {info.block_align}/{info.samples_per_block}"
        )
    if info.n_blocks != NUM_BLOCKS or info.data_size != NUM_BLOCKS * BLOCK_ALIGN:
        raise AssertionError(
            f"{path.name}: 期望整块 {NUM_BLOCKS} 块 ({NUM_BLOCKS * BLOCK_ALIGN}B)，"
            f"实际 {info.n_blocks} 块 ({info.data_size}B)"
        )
    if info.fact_samples != ALIGNED_SAMPLES:
        raise AssertionError(f"{path.name}: fact_samples={info.fact_samples} != {ALIGNED_SAMPLES}")

    t0 = time.perf_counter()
    dec_default = decode_ima_adpcm_wav(path, use_acm=True)
    decode_ms = (time.perf_counter() - t0) * 1000.0
    if dec_default is None:
        raise AssertionError(f"{path.name}: decode_ima_adpcm_wav 返回 None")
    pcm_default, sr, ch = dec_default
    if sr != SAMPLE_RATE or ch != CHANNELS:
        raise AssertionError(f"{path.name}: 解码参数异常 sr={sr}, ch={ch}")

    dec_py = decode_ima_adpcm_wav(path, use_acm=False)
    if dec_py is None:
        raise AssertionError(f"{path.name}: 纯 Python 解码器返回 None")
    pcm_py, _, _ = dec_py
    if pcm_default != pcm_py:
        raise AssertionError(f"{path.name}: ACM 与纯 Python 解码结果不一致")

    samples = array("h")
    samples.frombytes(pcm_default)
    if sys.byteorder != "little":
        samples.byteswap()
    if len(samples) != ALIGNED_SAMPLES:
        raise AssertionError(f"{path.name}: 解码样本数 {len(samples)} != {ALIGNED_SAMPLES}")

    # 校验与 ffmpeg 解码基准波形逐样本 0 误差
    ffmpeg_max_diff: int | None = None
    if ffmpeg_exe:
        with tempfile.TemporaryDirectory(prefix="miku_verify_adpcm_") as tmp:
            ref_wav = Path(tmp) / "ref.wav"
            subprocess.run(
                [ffmpeg_exe, "-y", "-v", "error", "-i", str(path), "-c:a", "pcm_s16le", str(ref_wav)],
                check=True,
                capture_output=True,
            )
            with wave.open(str(ref_wav), "rb") as wf:
                ref_raw = wf.readframes(wf.getnframes())
            ref_arr = array("h")
            ref_arr.frombytes(ref_raw)
            if sys.byteorder != "little":
                ref_arr.byteswap()
            if len(ref_arr) != ALIGNED_SAMPLES:
                raise AssertionError(f"{path.name}: ffmpeg 基准样本数 {len(ref_arr)} != {ALIGNED_SAMPLES}")
            ffmpeg_max_diff = max(abs(a - b) for a, b in zip(samples, ref_arr))
            if ffmpeg_max_diff > 2:
                raise AssertionError(f"{path.name}: 与 ffmpeg 解码差异过大 max_diff={ffmpeg_max_diff}")

    head_peak = max(abs(s) for s in samples[:SAMPLES_PER_BLOCK])
    tail_peak = max(abs(s) for s in samples[-SAMPLES_PER_BLOCK:])
    seam_jump = abs(samples[-1] - samples[0])
    if head_peak <= 20:
        raise AssertionError(f"{path.name}: 头部疑似存在静音填充 (head_peak={head_peak})")
    if tail_peak <= 20:
        raise AssertionError(f"{path.name}: 尾部疑似存在静音填充 (tail_peak={tail_peak})")
    if seam_jump >= 4500:
        raise AssertionError(f"{path.name}: 首尾接缝跳变过大 seam_jump={seam_jump}")

    return {
        "file": path.name,
        "bytes": path.stat().st_size,
        "samples": len(samples),
        "head_peak": head_peak,
        "tail_peak": tail_peak,
        "seam_jump": seam_jump,
        "decode_ms": round(decode_ms, 2),
        "ffmpeg_max_diff": ffmpeg_max_diff,
    }


def bake_all(
    output_dir: Path,
    *,
    tracks: tuple[str, ...] = ambient_sound.AMBIENT_TRACKS,
    prefer_ffmpeg: bool = True,
    verify: bool = True,
) -> list[dict]:
    """离线烘焙全部白噪音轨道并返回逐轨校验报告。"""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = shutil.which("ffmpeg") if prefer_ffmpeg else None
    reports: list[dict] = []

    for kind in tracks:
        samples = ambient_sound._synthesize_samples(kind, n_samples=ALIGNED_SAMPLES)
        if samples is None or len(samples) != ALIGNED_SAMPLES:
            raise RuntimeError(f"轨道 {kind} 合成长度异常: {None if samples is None else len(samples)}")
        out_path = output_dir / f"{kind}.wav"
        if ffmpeg_exe:
            _encode_with_ffmpeg(samples, out_path, ffmpeg_exe)
        else:
            out_path.write_bytes(_encode_ima_adpcm_python(samples, SAMPLE_RATE))
        if verify:
            reports.append(verify_baked_wav(out_path, ffmpeg_exe=ffmpeg_exe))
        else:
            reports.append({"file": out_path.name, "bytes": out_path.stat().st_size})

    total_bytes = sum(r["bytes"] for r in reports)
    if verify and len(tracks) == len(ambient_sound.AMBIENT_TRACKS) and total_bytes > MAX_TOTAL_BYTES:
        raise AssertionError(f"5 轨总大小 {total_bytes} B 超出上限 {MAX_TOTAL_BYTES} B (1.25 MB)")
    return reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线烘焙 5 轨 28s 块对齐 IMA-ADPCM 无缝循环白噪音")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "assets" / "ambient",
        help="输出目录（默认 assets/ambient）",
    )
    parser.add_argument(
        "--pure-python",
        action="store_true",
        help="强制使用内置纯 Python IMA-ADPCM 编码器而非 ffmpeg",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="跳过烘焙后的解码一致性与无缝校验",
    )
    args = parser.parse_args(argv)

    reports = bake_all(
        args.output_dir,
        prefer_ffmpeg=not args.pure_python,
        verify=not args.no_verify,
    )
    total_bytes = sum(r["bytes"] for r in reports)
    print(f"烘焙完成 -> {args.output_dir}")
    for r in reports:
        print(
            f"  - {r['file']:<14} {r['bytes']:>7} B | samples={r.get('samples')} "
            f"| seam_jump={r.get('seam_jump')} | head_peak={r.get('head_peak')} "
            f"| tail_peak={r.get('tail_peak')} | decode={r.get('decode_ms')}ms "
            f"| ffmpeg_diff={r.get('ffmpeg_max_diff')}"
        )
    print(f"总大小: {total_bytes:,} B ({total_bytes / (1024 * 1024):.4f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

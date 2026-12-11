# -*- coding: utf-8 -*-
"""v3.2 Wave 2B 单元测试：A3 预烘焙 5 轨 28s 块对齐 IMA-ADPCM WAV、纯标准库解码器与 0ms 瞬启。"""
from __future__ import annotations

from array import array
import ast
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ambient_sound
from ambient_sound import (
    AMBIENT_TRACKS,
    PREBAKED_LOOP_SAMPLES,
    AmbientSoundController,
    default_prebaked_ambient_dir,
    ensure_ambient_wav,
    get_prebaked_ambient_wav,
)
from miku_audio import ima_adpcm
from miku_audio.ima_adpcm import (
    WAVE_FORMAT_IMA_ADPCM,
    decode_ima_adpcm_bytes,
    decode_ima_adpcm_wav,
    parse_ima_adpcm_wav_info,
)
import native
import native_audio


EXPECTED_BLOCKS = 887
EXPECTED_BLOCK_ALIGN = 256
EXPECTED_SAMPLES_PER_BLOCK = 505
EXPECTED_SAMPLES = EXPECTED_BLOCKS * EXPECTED_SAMPLES_PER_BLOCK  # 447,935
MAX_TOTAL_ASSET_BYTES = int(1.25 * 1024 * 1024)


class _RecordingVoicePlayer:
    """线程安全假播放器，记录播放路径、音量与重复标志。"""

    def __init__(self, alias_prefix: str = "miku_ambient_"):
        self.alias_prefix = alias_prefix
        self._lock = threading.Lock()
        self.plays: list[tuple[Path, int, bool]] = []
        self.volumes: list[int] = []
        self.stops = 0
        self.closed = False

    def play_async(self, path, volume=65, *, repeat=False, on_result=None):
        with self._lock:
            self.plays.append((Path(path), int(volume), bool(repeat)))
        if callable(on_result):
            on_result(True, 28.0)
        return True

    def play(self, path, volume=65, *, repeat=False):
        return self.play_async(path, volume, repeat=repeat)

    def set_volume(self, volume):
        with self._lock:
            self.volumes.append(int(volume))

    def stop(self):
        with self._lock:
            self.stops += 1

    def close(self):
        with self._lock:
            self.closed = True


class PrebakedAssetSpecAndZeroDepTests(unittest.TestCase):
    """验证 5 轨预烘焙资产存在、总大小 <= 1.25 MB、块对齐规格与 ima_adpcm 零 PySide6/numpy 依赖。"""

    def test_prebaked_5_tracks_exist_block_aligned_and_within_size_budget(self):
        self.assertEqual(PREBAKED_LOOP_SAMPLES, EXPECTED_SAMPLES)
        prebaked_dir = default_prebaked_ambient_dir()
        self.assertTrue(prebaked_dir.is_dir(), f"预烘焙目录缺失: {prebaked_dir}")

        total_bytes = 0
        for track in AMBIENT_TRACKS:
            with self.subTest(track=track):
                wav_path = prebaked_dir / f"{track}.wav"
                self.assertTrue(wav_path.is_file(), f"预烘焙资产缺失: {wav_path}")
                size = wav_path.stat().st_size
                self.assertGreater(size, 100_000)
                total_bytes += size

                info = parse_ima_adpcm_wav_info(wav_path)
                self.assertIsNotNone(info)
                self.assertEqual(info.format_tag, WAVE_FORMAT_IMA_ADPCM)
                self.assertEqual(info.channels, 1)
                self.assertEqual(info.sample_rate, 16000)
                self.assertEqual(info.bits_per_sample, 4)
                self.assertEqual(info.block_align, EXPECTED_BLOCK_ALIGN)
                self.assertEqual(info.samples_per_block, EXPECTED_SAMPLES_PER_BLOCK)
                self.assertEqual(info.n_blocks, EXPECTED_BLOCKS)
                self.assertEqual(info.data_size, EXPECTED_BLOCKS * EXPECTED_BLOCK_ALIGN)
                self.assertEqual(info.fact_samples, EXPECTED_SAMPLES)

        self.assertLessEqual(
            total_bytes,
            MAX_TOTAL_ASSET_BYTES,
            f"5 轨总大小 {total_bytes} B 超出 1.25 MB ({MAX_TOTAL_ASSET_BYTES} B) 红线",
        )

    def test_ima_adpcm_module_has_zero_pyside6_or_numpy_imports(self):
        src = (ROOT / "miku_audio" / "ima_adpcm.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("PySide6", imported)
        self.assertNotIn("numpy", imported)

        # 子进程隔离验证运行时导入也不拉入 PySide6 / numpy
        probe = (
            "import sys\n"
            "import miku_audio.ima_adpcm\n"
            "bad = [m for m in ('PySide6', 'numpy') if m in sys.modules]\n"
            "assert not bad, f'unexpected modules: {bad}'\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)


class ImaAdpcmDecoderAccuracyAndSeamlessTests(unittest.TestCase):
    """验证 IMA-ADPCM 精确 447,935 样本往返解码、跨引擎一致性、无静音头与无缝接缝平滑度。"""

    def test_decode_all_5_tracks_exact_length_bit_exact_and_seamless(self):
        prebaked_dir = default_prebaked_ambient_dir()
        ffmpeg_exe = shutil.which("ffmpeg")
        decode_times_ms: list[float] = []

        for track in AMBIENT_TRACKS:
            with self.subTest(track=track):
                wav_path = prebaked_dir / f"{track}.wav"

                t0 = time.perf_counter()
                dec_default = decode_ima_adpcm_wav(wav_path, use_acm=True)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                decode_times_ms.append(elapsed_ms)

                self.assertIsNotNone(dec_default)
                pcm_default, sr, ch = dec_default
                self.assertEqual(sr, 16000)
                self.assertEqual(ch, 1)
                self.assertEqual(len(pcm_default), EXPECTED_SAMPLES * 2)

                # 验证纯 Python 解码路径与默认（Windows ACM）路径逐字节精确一致
                dec_py = decode_ima_adpcm_wav(wav_path, use_acm=False)
                self.assertIsNotNone(dec_py)
                pcm_py, sr_py, ch_py = dec_py
                self.assertEqual((sr_py, ch_py), (16000, 1))
                self.assertEqual(pcm_default, pcm_py, f"{track} ACM 与纯 Python 解码结果不一致")

                # 内存字节解码路径同样精确一致
                dec_mem = decode_ima_adpcm_bytes(wav_path.read_bytes(), use_acm=True)
                self.assertIsNotNone(dec_mem)
                self.assertEqual(dec_mem[0], pcm_default)

                samples = array("h")
                samples.frombytes(pcm_default)
                if sys.byteorder != "little":
                    samples.byteswap()
                self.assertEqual(len(samples), EXPECTED_SAMPLES)

                # 首尾无静音填充 + 首尾接缝平滑无咔哒突变
                head_peak = max(abs(s) for s in samples[:EXPECTED_SAMPLES_PER_BLOCK])
                tail_peak = max(abs(s) for s in samples[-EXPECTED_SAMPLES_PER_BLOCK:])
                self.assertGreater(head_peak, 200, f"{track} 头部异常静音 head_peak={head_peak}")
                self.assertGreater(tail_peak, 200, f"{track} 尾部异常静音 tail_peak={tail_peak}")

                seam_jump = abs(samples[-1] - samples[0])
                self.assertLess(
                    seam_jump,
                    2000,
                    f"{track} 首尾接缝突变过大: last={samples[-1]}, first={samples[0]}",
                )

                # 若本机有 ffmpeg，逐样本校验与 ffmpeg 解码基准波形容差 <= 2 LSB（实际 0）
                if ffmpeg_exe:
                    with tempfile.TemporaryDirectory() as tmp:
                        ref_wav = Path(tmp) / "ref.wav"
                        subprocess.run(
                            [ffmpeg_exe, "-y", "-v", "error", "-i", str(wav_path), "-c:a", "pcm_s16le", str(ref_wav)],
                            check=True,
                            capture_output=True,
                        )
                        with wave.open(str(ref_wav), "rb") as wf:
                            ref_raw = wf.readframes(wf.getnframes())
                        ref_arr = array("h")
                        ref_arr.frombytes(ref_raw)
                        if sys.byteorder != "little":
                            ref_arr.byteswap()
                        self.assertEqual(len(ref_arr), EXPECTED_SAMPLES)
                        max_diff = max(abs(a - b) for a, b in zip(samples, ref_arr))
                        self.assertLessEqual(max_diff, 2, f"{track} 与 ffmpeg 基准误差 {max_diff} > 2 LSB")

                # 若 audio_decoder 已接入 ima_adpcm 兜底，额外验证 native_audio.decode_audio_to_pcm 一致性
                native_clip = native_audio.decode_audio_to_pcm(wav_path, extract_envelope=False)
                if native_clip is not None:
                    self.assertEqual(native_clip.sample_rate, 16000)
                    self.assertEqual(native_clip.channels, 1)
                    self.assertEqual(native_clip.envelope, ())
                    self.assertEqual(len(native_clip.pcm), EXPECTED_SAMPLES * 2)
                    nat_arr = array("h")
                    nat_arr.frombytes(native_clip.pcm)
                    if sys.byteorder != "little":
                        nat_arr.byteswap()
                    nat_diff = max(abs(a - b) for a, b in zip(samples, nat_arr))
                    self.assertLessEqual(nat_diff, 2)

        # Windows 极速通道（msacm32）下验证单轨 < 30ms、5 轨总解码 < 150ms
        if sys.platform == "win32" and ima_adpcm._get_msacm32() is not None:
            for track, ms in zip(AMBIENT_TRACKS, decode_times_ms):
                self.assertLess(ms, 30.0, f"{track} 解码耗时 {ms:.2f}ms 超过 30ms 红线")
            self.assertLess(sum(decode_times_ms), 150.0, f"5 轨总解码耗时 {sum(decode_times_ms):.2f}ms 超过 150ms 红线")

    def test_decoder_returns_none_for_non_ima_adpcm_and_corrupt_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. 标准 PCM WAV 返回 None（应由 wave 模块处理）
            pcm_wav = root / "plain_pcm.wav"
            with wave.open(str(pcm_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(array("h", [100] * 1024).tobytes())
            self.assertIsNone(decode_ima_adpcm_wav(pcm_wav))
            self.assertIsNone(decode_ima_adpcm_bytes(pcm_wav.read_bytes()))
            self.assertIsNone(parse_ima_adpcm_wav_info(pcm_wav))

            # 2. 非 WAV 字节与缺失文件均安全返回 None
            bad_file = root / "fake.mp3"
            bad_file.write_bytes(b"ID3\x03\x00not-a-wav")
            self.assertIsNone(decode_ima_adpcm_wav(bad_file))
            self.assertIsNone(decode_ima_adpcm_wav(root / "missing.wav"))
            self.assertIsNone(decode_ima_adpcm_bytes(b""))
            self.assertIsNone(decode_ima_adpcm_bytes(b"RIFF\x10\x00\x00\x00WAVEfmt "))

    def test_pure_python_and_acm_match_on_stereo_ima_adpcm(self):
        ffmpeg_exe = shutil.which("ffmpeg")
        if not ffmpeg_exe:
            self.skipTest("ffmpeg 不可用，跳过立体声交叉验证")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "stereo_in.wav"
            interleaved = array("h")
            for i in range(505 * 4):
                interleaved.append(int(10000 * math.sin(2.0 * math.pi * 440.0 * i / 16000.0)))
                interleaved.append(int(9000 * math.cos(2.0 * math.pi * 660.0 * i / 16000.0)))
            with wave.open(str(src), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(interleaved.tobytes())

            adpcm_path = root / "stereo_adpcm.wav"
            subprocess.run(
                [ffmpeg_exe, "-y", "-v", "error", "-i", str(src), "-c:a", "adpcm_ima_wav", "-block_size", "512", str(adpcm_path)],
                check=True,
                capture_output=True,
            )
            dec_acm = decode_ima_adpcm_wav(adpcm_path, use_acm=True)
            dec_py = decode_ima_adpcm_wav(adpcm_path, use_acm=False)
            self.assertIsNotNone(dec_acm)
            self.assertIsNotNone(dec_py)
            self.assertEqual(dec_acm[1:], (16000, 2))
            self.assertEqual(dec_acm, dec_py)


class AmbientPrebakedInstantStartTests(unittest.TestCase):
    """验证 ambient_sound 预烘焙 0ms 瞬启、零冗余缓存写入与缺失资产优雅回退。"""

    def test_default_controller_instant_loads_prebaked_assets_without_writing_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            prebaked_dir = default_prebaked_ambient_dir()
            players: dict[str, _RecordingVoicePlayer] = {}

            def make_player(alias_prefix="miku_ambient_"):
                pl = _RecordingVoicePlayer(alias_prefix=alias_prefix)
                players[alias_prefix] = pl
                return pl

            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", side_effect=make_player):
                ctrl = AmbientSoundController(data_dir)
                self.addCleanup(ctrl.close)

                # 1. 逐轨验证 5 轨 0ms 瞬启（单轨 < 30ms，总计 < 150ms）且完全不触发后台合成线程
                t_all = time.perf_counter()
                for track in AMBIENT_TRACKS:
                    t0 = time.perf_counter()
                    ok = ctrl.sync(True, track, 50)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertTrue(ok)
                    self.assertLess(elapsed_ms, 30.0, f"{track} 预烘焙瞬启耗时 {elapsed_ms:.2f}ms >= 30ms")
                    self.assertEqual(ctrl.playing_kind, track)
                    self.assertEqual(players["miku_ambient_"].plays[-1][0], prebaked_dir / f"{track}.wav")
                    self.assertTrue(players["miku_ambient_"].plays[-1][2])
                total_ms = (time.perf_counter() - t_all) * 1000.0
                self.assertLess(total_ms, 150.0, f"5 轨预烘焙全载耗时 {total_ms:.2f}ms >= 150ms")

                # 2. 多轨混音模式同样瞬启全部预烘焙轨道，且零写入 data/ambient_cache/
                full_mix = {k: 60 for k in AMBIENT_TRACKS}
                t_mix = time.perf_counter()
                self.assertTrue(ctrl.sync(True, "mixer", 50, mix=full_mix))
                self.assertLess((time.perf_counter() - t_mix) * 1000.0, 150.0)
                self.assertEqual(ctrl.playing_kind, "mixer")
                for track in AMBIENT_TRACKS:
                    slot_player = players[f"miku_ambient_{track}_"]
                    self.assertEqual(slot_player.plays[-1][0], prebaked_dir / f"{track}.wav")

                # 绝不向 data_dir/ambient_cache/ 写入任何冗余 WAV
                self.assertFalse(
                    (data_dir / "ambient_cache").exists(),
                    "预烘焙命中的生产路径绝不应创建或写入 data/ambient_cache/",
                )

    def test_missing_prebaked_asset_falls_back_gracefully_to_synthesizer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            partial_prebaked = root / "custom_prebaked"
            partial_prebaked.mkdir(parents=True, exist_ok=True)
            # 仅拷贝 rain.wav，故意缺失 wind.wav
            shutil.copyfile(default_prebaked_ambient_dir() / "rain.wav", partial_prebaked / "rain.wav")

            self.assertEqual(get_prebaked_ambient_wav("rain", prebaked_dir=partial_prebaked), partial_prebaked / "rain.wav")
            self.assertIsNone(get_prebaked_ambient_wav("wind", prebaked_dir=partial_prebaked))

            synth_calls: list[str] = []

            def fast_fallback_synth(kind, cancel_event=None):
                synth_calls.append(kind)
                return array("h", [240] * 2048)

            player = _RecordingVoicePlayer()
            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", return_value=player), \
                    patch.object(ambient_sound, "_synthesize_samples", side_effect=fast_fallback_synth):
                ctrl = AmbientSoundController(data_dir, prebaked_dir=partial_prebaked)
                self.addCleanup(ctrl.close)

                # rain 命中显式注入的预烘焙资产，不调用合成器
                self.assertTrue(ctrl.sync(True, "rain", 45))
                self.assertEqual(ctrl.playing_kind, "rain")
                self.assertEqual(player.plays[-1][0], partial_prebaked / "rain.wav")
                self.assertEqual(synth_calls, [])

                # wind 缺失预烘焙资产，自动优雅回退到既有合成 + ambient_cache 缓存
                self.assertTrue(ctrl.sync(True, "wind", 45))
                self.assertTrue(ctrl.wait_idle(timeout=3.0))
                self.assertEqual(ctrl.playing_kind, "wind")
                self.assertEqual(synth_calls, ["wind"])
                expected_cache = data_dir / "ambient_cache" / "wind_v1.wav"
                self.assertEqual(player.plays[-1][0], expected_cache)
                self.assertTrue(expected_cache.is_file())

    def test_ensure_ambient_wav_prefer_prebaked_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            empty_prebaked = Path(tmp) / "empty_prebaked"
            empty_prebaked.mkdir(parents=True, exist_ok=True)

            # 开启 prefer_prebaked 时优先直接返回 assets/ambient/study.wav 且不写缓存
            resolved = ensure_ambient_wav(data_dir, "study", prefer_prebaked=True)
            self.assertEqual(resolved, default_prebaked_ambient_dir() / "study.wav")
            self.assertFalse((data_dir / "ambient_cache").exists())

            # 指定空预烘焙目录时回退合成到 ambient_cache
            synth_calls: list[str] = []

            def tiny_synth(kind, cancel_event=None):
                synth_calls.append(kind)
                return array("h", [300] * 2048)

            with patch.object(ambient_sound, "_synthesize_samples", side_effect=tiny_synth):
                fallback = ensure_ambient_wav(data_dir, "study", prebaked_dir=empty_prebaked)
            self.assertEqual(synth_calls, ["study"])
            self.assertEqual(fallback, data_dir / "ambient_cache" / "study_v1.wav")
            self.assertTrue(fallback.is_file())


if __name__ == "__main__":
    unittest.main()

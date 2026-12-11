"""v3.0 Wave 1A 单元测试：纯标准库 30fps 声波口型引擎、纯 ctypes 原生音频底座与全场景口型闭环。"""
from __future__ import annotations

import ast
import io
import math
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from focus_performance import FocusPerformance
from lip_sync import EnvelopeCache, RMS_FPS, extract_rms_envelope, sample_envelope
from motion import Pose
import native
from native_audio import (
    IS_WINDOWS,
    NativeAudioPlayer,
    PcmClip,
    RecordedAudio,
    WaveInRecorder,
    build_recorded_audio,
    decode_audio_to_pcm,
)
from rig import PuppetRenderer, pose_visual_signature
from swing_art import SWING_PERIOD, SwingPerformance


def _rgba_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


def _synth_pcm16(segments: list[tuple[float, float, float]], sample_rate: int = 16000) -> bytes:
    """合成多段 16-bit mono PCM，每段为 (duration_sec, amplitude_0_to_1, freq_hz)。"""
    out: list[int] = []
    for dur, amp, freq in segments:
        count = int(round(dur * sample_rate))
        peak = max(0.0, min(1.0, amp)) * 30000.0
        if peak <= 0.0 or freq <= 0.0:
            out.extend([0] * count)
        else:
            step = 2.0 * math.pi * freq / sample_rate
            out.extend(int(peak * math.sin(step * i)) for i in range(count))
    return struct.pack(f"<{len(out)}h", *out)


def _mp3_frame_header_duration(path: Path) -> float:
    """独立扫描 MPEG Audio 帧头计算 MP3 准确时长（用于校验 Media Foundation 解码时长误差）。"""
    data = path.read_bytes()
    pos = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        tag_size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        pos = 10 + tag_size

    br_v1_l3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
    br_v2_l3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
    sr_table = {
        3: (44100, 48000, 32000),
        2: (22050, 24000, 16000),
        0: (11025, 12000, 8000),
    }
    total_samples = 0
    sample_rate = 0
    size = len(data)
    while pos + 4 <= size:
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
            ver = (data[pos + 1] >> 3) & 0x03
            layer = (data[pos + 1] >> 1) & 0x03
            br_idx = (data[pos + 2] >> 4) & 0x0F
            sr_idx = (data[pos + 2] >> 2) & 0x03
            pad = (data[pos + 2] >> 1) & 0x01
            if ver in sr_table and layer == 1 and 0 < br_idx < 15 and sr_idx < 3:
                sr = sr_table[ver][sr_idx]
                br = (br_v1_l3[br_idx] if ver == 3 else br_v2_l3[br_idx]) * 1000
                samples = 1152 if ver == 3 else 576
                frame_len = (samples // 8) * br // sr + pad
                if frame_len >= 4 and pos + frame_len <= size:
                    total_samples += samples
                    sample_rate = sr
                    pos += frame_len
                    continue
        pos += 1
    return total_samples / float(sample_rate) if sample_rate else 0.0


class LipSyncEnvelopeTests(unittest.TestCase):
    """验证 30fps RMS 包络提取、Noise Gate 真闭嘴、抗单点爆音、非对称平滑与 LRU 缓存。"""

    def test_extract_envelope_voiced_high_pause_strict_zero_and_spike_resilient(self):
        # 0.25s 静音 -> 0.40s 正常音节 -> 0.35s 换气停顿 -> 0.03s 单点爆音 -> 0.40s 正常音节 -> 0.35s 尾静音
        pcm = _synth_pcm16(
            [
                (0.25, 0.0, 0.0),
                (0.40, 0.35, 440.0),
                (0.35, 0.0, 0.0),
                (0.03, 1.00, 880.0),
                (0.40, 0.35, 440.0),
                (0.35, 0.0, 0.0),
            ],
            sample_rate=16000,
        )
        env = extract_rms_envelope(pcm, 16000, channels=1, sampwidth=2, fps=RMS_FPS)
        self.assertGreaterEqual(len(env), 50)

        # 开头静音严格归 0.0
        self.assertEqual(sample_envelope(env, 0.05), 0.0)
        self.assertEqual(sample_envelope(env, 0.15), 0.0)

        # 正常音节即使存在单点 1.0 爆音也不应被压扁，保持高开合度
        self.assertGreater(sample_envelope(env, 0.45), 0.70)
        self.assertGreater(sample_envelope(env, 1.25), 0.70)

        # 中间换气停顿后段与末尾静音必须严格归 0.0（真闭嘴！）
        self.assertEqual(sample_envelope(env, 0.92), 0.0)
        self.assertEqual(sample_envelope(env, 1.72), 0.0)

        # 越界与非法输入安全返回 0.0
        self.assertEqual(sample_envelope(env, -0.1), 0.0)
        self.assertEqual(sample_envelope(env, 99.0), 0.0)
        self.assertEqual(sample_envelope(env, float("nan")), 0.0)
        self.assertEqual(sample_envelope((), 0.1), 0.0)

    def test_noise_gate_suppresses_low_floor_and_handles_empty_or_tiny_pcm(self):
        # 极低底噪（振幅 0.005 < 门限 0.012）整段严格归 0.0
        quiet_noise = _synth_pcm16([(0.5, 0.005, 300.0)], sample_rate=16000)
        env_quiet = extract_rms_envelope(quiet_noise, 16000)
        self.assertTrue(env_quiet)
        self.assertTrue(all(v == 0.0 for v in env_quiet))

        # 空字节、不足一帧、非法采样率安全返回 ()
        self.assertEqual(extract_rms_envelope(b"", 16000), ())
        self.assertEqual(extract_rms_envelope(b"\x00", 16000, channels=1, sampwidth=2), ())
        self.assertEqual(extract_rms_envelope(b"\x00\x00\x00\x00", 0), ())

    def test_sample_envelope_linear_interpolation_and_cache_lru(self):
        env = (0.0, 0.6, 1.0, 0.2)
        self.assertAlmostEqual(sample_envelope(env, 0.0, fps=10), 0.0, places=4)
        self.assertAlmostEqual(sample_envelope(env, 0.05, fps=10), 0.3, places=4)
        self.assertAlmostEqual(sample_envelope(env, 0.15, fps=10), 0.8, places=4)
        self.assertAlmostEqual(sample_envelope(env, 0.40, fps=10), 0.0, places=4)

        cache = EnvelopeCache(maxsize=2)
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "a.wav"
            p2 = Path(tmp) / "b.wav"
            p3 = Path(tmp) / "c.wav"
            for p in (p1, p2, p3):
                p.write_bytes(b"1234")
            cache.put(p1, (0.1, 0.2))
            cache.put(p2, (0.3, 0.4))
            self.assertEqual(cache.get(p1), (0.1, 0.2))  # 刷新 p1 活跃度
            cache.put(p3, (0.5, 0.6))  # 淘汰最久未用的 p2
            self.assertIsNone(cache.get(p2))
            self.assertEqual(cache.get(p1), (0.1, 0.2))
            self.assertEqual(cache.get(p3), (0.5, 0.6))
            # 文件内容尺寸变化后缓存自动失效
            p1.write_bytes(b"12345678")
            self.assertIsNone(cache.get(p1))


class RealMachineDecodeTests(unittest.TestCase):
    """真机 Windows 解码实测：WAV 快速通道 + Media Foundation MP3 解码 + 特殊路径兼容。"""

    def test_decode_real_wav_and_8bit_wav_bytes(self):
        wav_path = ROOT / "assets" / "spring-hum.wav"
        self.assertTrue(wav_path.is_file())
        with wave.open(str(wav_path), "rb") as wf:
            expected_dur = wf.getnframes() / float(wf.getframerate())

        cache = EnvelopeCache()
        clip = decode_audio_to_pcm(wav_path, envelope_cache=cache)
        self.assertIsNotNone(clip)
        self.assertGreater(len(clip.pcm), 100_000)
        self.assertEqual(clip.sampwidth, 2)
        self.assertLess(abs(clip.duration - expected_dur), 0.005)
        self.assertTrue(any(v > 0.35 for v in clip.envelope))
        self.assertTrue(any(v == 0.0 for v in clip.envelope))
        self.assertEqual(len(cache), 1)
        # 命中缓存复用
        clip2 = decode_audio_to_pcm(wav_path, envelope_cache=cache)
        self.assertEqual(clip2.envelope, clip.envelope)

        # 8-bit unsigned WAV 自动归一化至 16-bit signed PCM
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(1)
            wf.setframerate(8000)
            samples_u8 = bytes(int(128 + 100 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(1600))
            wf.writeframes(samples_u8)
        clip8 = decode_audio_to_pcm(buf.getvalue(), format_hint="wav")
        self.assertIsNotNone(clip8)
        self.assertEqual(clip8.sampwidth, 2)
        self.assertEqual(len(clip8.pcm), 1600 * 2)
        self.assertAlmostEqual(clip8.duration, 0.2, places=3)

    @unittest.skipUnless(IS_WINDOWS, "Media Foundation MP3 解码仅在 Windows 运行")
    def test_decode_real_voice_pack_mp3_and_special_unicode_quote_space_paths(self):
        voice_dir = ROOT / "assets" / "voice_pack"
        targets = (
            voice_dir / "greeting_morning_01.mp3",
            voice_dir / "pomodoro_focus_done_01.mp3",
            voice_dir / "headpat_triple_01.mp3",
        )
        for mp3_path in targets:
            with self.subTest(file=mp3_path.name):
                self.assertTrue(mp3_path.is_file())
                ref_dur = _mp3_frame_header_duration(mp3_path)
                clip = decode_audio_to_pcm(mp3_path)
                self.assertIsNotNone(clip, f"Media Foundation 解码失败: {mp3_path}")
                self.assertGreater(len(clip.pcm), 10_000)
                self.assertEqual(clip.sampwidth, 2)
                self.assertLess(
                    abs(clip.duration - ref_dur),
                    0.08,
                    f"{mp3_path.name} 时长偏差过大: decoded={clip.duration:.3f}s vs ref={ref_dur:.3f}s",
                )
                self.assertTrue(any(v > 0.4 for v in clip.envelope), "应含明显有声段")
                self.assertTrue(any(v == 0.0 for v in clip.envelope), "应含静音停顿闭嘴段")

        # 含中文 + 空格 + 单引号 + # 的特殊路径副本，彻底解决 MCI 路径失声
        with tempfile.TemporaryDirectory(prefix="初音 语音 '测试' ") as tmp:
            special_path = Path(tmp) / "初音 '问候' #1 语音.mp3"
            shutil.copy2(targets[0], special_path)
            special_clip = decode_audio_to_pcm(special_path)
            orig_clip = decode_audio_to_pcm(targets[0])
            self.assertIsNotNone(special_clip)
            self.assertAlmostEqual(special_clip.duration, orig_clip.duration, delta=0.01)
            self.assertEqual(len(special_clip.pcm), len(orig_clip.pcm))

        # 内存 MP3 字节直接解码
        mem_clip = decode_audio_to_pcm(targets[0].read_bytes(), format_hint="mp3")
        self.assertIsNotNone(mem_clip)
        self.assertAlmostEqual(mem_clip.duration, orig_clip.duration, delta=0.01)

        # 不存在文件与空数据安全返回 None
        self.assertIsNone(decode_audio_to_pcm(Path(voice_dir / "does_not_exist.mp3")))
        self.assertIsNone(decode_audio_to_pcm(b""))


class NativeAudioPlayerAndVoicePlayerTests(unittest.TestCase):
    """测试 NativeAudioPlayer 流式续播、时钟口型同步、瞬时 stop() 与 VoicePlayer 迁移无 MCI。"""

    def test_native_py_has_zero_mci_references_and_exposes_v3_contract(self):
        src = (ROOT / "native.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotEqual(node.id, "mciSendStringW")
            elif isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "mciSendStringW")

        player = native.VoicePlayer(alias_prefix="test_v3_")
        self.addCleanup(player.close)
        for method in (
            "play",
            "play_async",
            "begin_stream",
            "enqueue_file",
            "enqueue_pcm",
            "stop",
            "set_volume",
            "duration_seconds",
            "is_playing",
            "playback_position_seconds",
            "current_mouth_level",
            "close",
        ):
            self.assertTrue(callable(getattr(player, method, None)), f"VoicePlayer 缺少契约方法: {method}")

    @unittest.skipUnless(IS_WINDOWS, "waveOut 流式队列真机测试仅在 Windows 运行")
    def test_streaming_queue_gapless_lipsync_and_instant_stop(self):
        # 全部使用 volume=0 静音走真实 waveOut 硬件时钟，测试期间零扬声器外放噪音
        player = NativeAudioPlayer(name="test_stream")
        self.addCleanup(player.close)
        if player._apis is None or player._apis[0].waveOutGetNumDevs() <= 0:
            self.skipTest("当前环境无可用 waveOut 音频输出设备")

        sr = 16000
        # 构造 0.42s 语音片段：前 0.20s 有声 + 后 0.22s 静音停顿
        pcm = _synth_pcm16([(0.20, 0.7, 440.0), (0.22, 0.0, 0.0)], sample_rate=sr)
        env = extract_rms_envelope(pcm, sr, 1, 2)
        clip = PcmClip(pcm=pcm, sample_rate=sr, channels=1, sampwidth=2, duration=len(pcm) / (sr * 2), envelope=env)

        events: list[str] = []
        mouth_levels: list[float] = []
        positions: list[float] = []

        gen = player.begin_stream(volume=0)
        # 过时 gen 被拒绝
        self.assertFalse(player.enqueue_pcm(clip, volume=0, gen=gen - 1))

        self.assertTrue(
            player.enqueue_pcm(
                clip,
                volume=0,
                gen=gen,
                on_started=lambda: events.append("s1"),
                on_finished=lambda: events.append("f1"),
            )
        )
        self.assertTrue(
            player.enqueue_pcm(
                clip,
                volume=0,
                gen=gen,
                on_started=lambda: events.append("s2"),
                on_finished=lambda: events.append("f2"),
            )
        )

        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            pos = player.playback_position_seconds()
            ml = player.current_mouth_level()
            if pos is not None:
                positions.append(pos)
            if ml is not None:
                mouth_levels.append(ml)
            if len(events) >= 4 and not player.is_playing():
                break
            time.sleep(0.02)

        self.assertEqual(events, ["s1", "f1", "s2", "f2"], f"多句流式回调顺序异常: {events}")
        self.assertTrue(positions, "播放期间应采集到真实播放进度")
        self.assertGreater(max(mouth_levels), 0.5, "有声段应输出高口型电平")
        self.assertLessEqual(min(mouth_levels), 0.05, "换气停顿段口型应明显回落闭嘴")

        # 验证瞬时 stop() 打断与状态立刻归零
        long_pcm = _synth_pcm16([(3.0, 0.6, 440.0)], sample_rate=sr)
        long_clip = PcmClip(
            pcm=long_pcm,
            sample_rate=sr,
            channels=1,
            sampwidth=2,
            duration=3.0,
            envelope=extract_rms_envelope(long_pcm, sr, 1, 2),
        )
        gen2 = player.begin_stream(volume=0)
        started_long = threading.Event()
        self.assertTrue(player.enqueue_pcm(long_clip, volume=0, gen=gen2, on_started=started_long.set))
        self.assertTrue(started_long.wait(timeout=1.5))
        self.assertTrue(player.is_playing())

        t_stop = time.perf_counter()
        player.stop()
        stop_elapsed_ms = (time.perf_counter() - t_stop) * 1000.0
        self.assertLess(stop_elapsed_ms, 50.0, f"stop() 阻塞过久: {stop_elapsed_ms:.2f}ms")
        self.assertFalse(player.is_playing())
        self.assertIsNone(player.current_mouth_level())
        self.assertIsNone(player.playback_position_seconds())

        # repeat=True（白噪音模式）current_mouth_level() 严格返回 None
        with tempfile.TemporaryDirectory() as tmp:
            wav_file = Path(tmp) / "loop.wav"
            with wave.open(str(wav_file), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm)
            res_ev = threading.Event()
            res_box: list[tuple[bool, float]] = []
            self.assertTrue(
                player.play_async(
                    wav_file,
                    volume=0,
                    repeat=True,
                    on_result=lambda ok, dur: (res_box.append((ok, dur)), res_ev.set()),
                )
            )
            self.assertTrue(res_ev.wait(timeout=1.5))
            self.assertTrue(res_box[0][0])
            self.assertTrue(player.is_playing())
            self.assertIsNone(player.current_mouth_level(), "repeat=True 循环白噪音不得驱动口型")
            player.set_volume(0)
            player.stop()


class WaveInRecorderTests(unittest.TestCase):
    """测试录音器静音/短时门限、标准 WAV 封装与无设备/禁用安全兜底。"""

    def test_build_recorded_audio_thresholds_and_valid_wav_format(self):
        # 1. 时长过短 (<0.35s) 即使有声也判 is_silent=True
        short_voiced = _synth_pcm16([(0.20, 0.5, 440.0)], sample_rate=16000)
        rec_short = build_recorded_audio(short_voiced)
        self.assertIsInstance(rec_short, RecordedAudio)
        self.assertTrue(rec_short.is_silent)
        self.assertAlmostEqual(rec_short.duration_sec, 0.20, places=2)
        self.assertGreater(rec_short.peak_rms, 0.2)

        # 2. 时长足够 (>=0.35s) 但峰值 RMS < 0.012 判 is_silent=True
        long_quiet = _synth_pcm16([(0.60, 0.004, 440.0)], sample_rate=16000)
        rec_quiet = build_recorded_audio(long_quiet)
        self.assertTrue(rec_quiet.is_silent)
        self.assertLess(rec_quiet.peak_rms, 0.012)

        # 3. 正常有声录音 (>=0.35s 且 peak_rms >= 0.012) 判 is_silent=False 且 WAV 头完整合法
        normal_voiced = _synth_pcm16([(0.55, 0.45, 440.0)], sample_rate=16000)
        rec_ok = build_recorded_audio(normal_voiced)
        self.assertFalse(rec_ok.is_silent)
        self.assertAlmostEqual(rec_ok.duration_sec, 0.55, places=2)
        with wave.open(io.BytesIO(rec_ok.wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), int(0.55 * 16000))

    def test_recorder_disabled_safe_fallback_and_real_cancel_cleanup(self):
        disabled_rec = WaveInRecorder(enabled=False)
        self.assertFalse(disabled_rec.is_recording)
        self.assertEqual(disabled_rec.current_level(), 0.0)
        self.assertFalse(disabled_rec.start())
        self.assertIsNone(disabled_rec.stop())
        disabled_rec.cancel()

        if IS_WINDOWS:
            unhandled: list[BaseException] = []
            orig_hook = threading.excepthook
            threading.excepthook = lambda args: unhandled.append(args.exc_value)
            try:
                rec = WaveInRecorder()
                if rec.start():
                    self.assertTrue(rec.is_recording)
                    time.sleep(0.10)
                    audio = rec.stop()
                    self.assertFalse(rec.is_recording)
                    self.assertIsNotNone(audio)
                    self.assertEqual(rec.current_level(), 0.0)
                    # 验证可再次启动并通过 cancel() 彻底释放
                    if rec.start():
                        time.sleep(0.06)
                        rec.cancel()
                        self.assertFalse(rec.is_recording)
                self.assertEqual(unhandled, [], f"录音后台线程出现未捕获异常: {unhandled}")
            finally:
                threading.excepthook = orig_hook


class AudioDrivenMouthRenderingTests(unittest.TestCase):
    """验证 rig.py / focus_performance.py / swing_art.py 在真实声波模式下的停顿真闭嘴与开口响应。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.focus = FocusPerformance(cls.assets, puppet=cls.puppet)
        cls.swing = SwingPerformance(cls.assets)

    @classmethod
    def tearDownClass(cls):
        cls.swing.close()

    def test_rig_audio_driven_mouth_closes_on_zero_and_opens_on_high_even_at_sine_peak(self):
        t_peak = math.pi / 27.0  # 传统正弦韵律波峰（若未接管 mouth_from_audio 会张嘴）
        mouth_box = QRect(185, 165, 140, 85)

        silent_pose = Pose(time=t_peak, mouth_open=0.0, mouth_from_audio=False)
        audio_closed_pose = Pose(time=t_peak, mouth_open=0.0, mouth_from_audio=True)
        audio_open_pose = Pose(time=t_peak, mouth_open=0.85, mouth_from_audio=True)

        # 签名必须区分 mouth_from_audio 与 mouth_open 变化，杜绝缓存误命中
        self.assertNotEqual(
            pose_visual_signature(512, silent_pose, 1.0, speaking=True),
            pose_visual_signature(512, audio_closed_pose, 1.0, speaking=True),
        )
        self.assertNotEqual(
            pose_visual_signature(512, audio_closed_pose, 1.0, speaking=True),
            pose_visual_signature(512, audio_open_pose, 1.0, speaking=True),
        )

        img_silent = self.puppet.render(512, silent_pose, dpr=1.0, speaking=False)
        img_audio_closed = self.puppet.render(512, audio_closed_pose, dpr=1.0, speaking=True)
        img_audio_open = self.puppet.render(512, audio_open_pose, dpr=1.0, speaking=True)

        self.assertEqual(
            _rgba_bytes(img_silent.copy(mouth_box)),
            _rgba_bytes(img_audio_closed.copy(mouth_box)),
            "mouth_from_audio=True 且 mouth_open=0.0 时即使 speaking=True 也必须真闭嘴",
        )
        self.assertNotEqual(
            _rgba_bytes(img_audio_closed.copy(mouth_box)),
            _rgba_bytes(img_audio_open.copy(mouth_box)),
            "mouth_from_audio=True 且 mouth_open=0.85 时应明显张嘴",
        )

    def test_focus_performance_mouth_open_param_overrides_sine_and_invalidates_cache(self):
        t_peak = math.pi / 27.0
        mouth_box = QRect(185, 165, 140, 85)
        self.focus.clear_buffers()

        img_silent = self.focus.render(512, t_peak, dpr=1.0, quant_px=0.45, speaking=False)
        img_closed = self.focus.render(512, t_peak, dpr=1.0, quant_px=0.45, speaking=True, mouth_open=0.0)
        img_open = self.focus.render(512, t_peak, dpr=1.0, quant_px=0.45, speaking=True, mouth_open=0.85)
        img_closed_again = self.focus.render(512, t_peak, dpr=1.0, quant_px=0.45, speaking=True, mouth_open=0.0)

        self.assertEqual(
            _rgba_bytes(img_silent.copy(mouth_box)),
            _rgba_bytes(img_closed.copy(mouth_box)),
            "专注书桌 mouth_open=0.0 时必须真闭嘴",
        )
        self.assertIsNot(img_closed, img_open, "mouth_open 变化必须穿透静帧缓存")
        self.assertNotEqual(
            _rgba_bytes(img_closed.copy(mouth_box)),
            _rgba_bytes(img_open.copy(mouth_box)),
            "专注书桌 mouth_open=0.85 时应明显张嘴",
        )
        self.assertEqual(
            _rgba_bytes(img_closed.copy(mouth_box)),
            _rgba_bytes(img_closed_again.copy(mouth_box)),
        )

    def test_swing_art_audio_driven_mouth_strict_threshold_and_pout_priority(self):
        base_cycle = round(SWING_PERIOD * 13.5 / (2.0 * math.pi)) * (2.0 * math.pi) / 13.5
        t_peak = base_cycle + math.pi / 27.0
        face_rect = QRect(174, 133, 164, 119)

        plain = self.swing.render(512, t_peak, pose=Pose(), speaking=False)
        audio_closed = self.swing.render(
            512, t_peak, pose=Pose(mouth_open=0.0, mouth_from_audio=True), speaking=True
        )
        audio_low = self.swing.render(
            512, t_peak, pose=Pose(mouth_open=0.10, mouth_from_audio=True), speaking=True
        )
        audio_open = self.swing.render(
            512, t_peak, pose=Pose(mouth_open=0.85, mouth_from_audio=True), speaking=True
        )
        audio_pout = self.swing.render(
            512, t_peak, pose=Pose(mouth_open=0.85, mouth_from_audio=True, irritation=0.8), speaking=True
        )
        plain_pout = self.swing.render(512, t_peak, pose=Pose(irritation=0.8), speaking=False)

        self.assertEqual(
            _rgba_bytes(plain.copy(face_rect)),
            _rgba_bytes(audio_closed.copy(face_rect)),
            "荡秋千 mouth_from_audio=True 且 mouth_open=0.0 必须真闭嘴",
        )
        self.assertEqual(
            _rgba_bytes(plain.copy(face_rect)),
            _rgba_bytes(audio_low.copy(face_rect)),
            "荡秋千 mouth_open<=0.12 应保持闭嘴",
        )
        self.assertNotEqual(
            _rgba_bytes(plain.copy(face_rect)),
            _rgba_bytes(audio_open.copy(face_rect)),
            "荡秋千 mouth_from_audio=True 且 mouth_open=0.85 应张嘴",
        )
        self.assertEqual(_rgba_bytes(plain_pout), _rgba_bytes(audio_pout), "鼓腮态仍不得叠画张嘴图层")


if __name__ == "__main__":
    unittest.main()

"""v3.0 Wave 1C 单元测试：按住说话（PTT）、解耦式 ASR、WASAPI Loopback 音乐踩点、睡衣声波口型与界面布局红线。"""
from __future__ import annotations

from array import array
import ast
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QScrollArea

import asr_engine
from asr_engine import (
    ASR_MODES,
    AsrManager,
    DEFAULT_ASR_API_MODEL,
    DEFAULT_ASR_API_URL,
    DEFAULT_ASR_LOCAL_URL,
    _WinJobObject,
    build_multipart_form_data,
    transcribe_audio_wav,
)
import audio_beat_meter
from audio_beat_meter import BeatAnalyzer, WasapiLoopbackBeatMeter
import hotkeys
from hotkeys import HotkeyFilter, PttHotkeyWatcher, VK_ESCAPE
import main
from motion import Pose
import native
from pajama_skin import PajamaSkinRenderer
from pet_skin_pipeline import PetSkinPipeline, release_skin_resources
from settings_store import DEFAULTS, Store
from song_performance import SongPerformance, performance_pose


def _pump_until(app: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _make_fake_wav_bytes() -> bytes:
    """构造最小合法 16kHz 单声道 WAV 内存字节流（零落盘）。"""
    pcm = b"\x00\x00" * 1600
    data_len = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_len,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        data_len,
    )
    return header + pcm


def _make_kick_track_float32(sample_rate: int = 48000, bpm: float = 120.0, duration_s: float = 3.0) -> list[float]:
    """合成标准 120 BPM 低频底鼓立体声 PCM 波形（每拍 65Hz 指数衰减底鼓 + 极轻底噪）。"""
    period = 60.0 / bpm
    n_frames = int(sample_rate * duration_s)
    out = [0.0] * (n_frames * 2)
    for i in range(n_frames):
        t = i / sample_rate
        phase_in_beat = t % period
        if phase_in_beat < 0.09:
            env = math.exp(-phase_in_beat / 0.028)
            freq = 62.0 + 48.0 * math.exp(-phase_in_beat / 0.015)
            val = 0.85 * env * math.sin(2.0 * math.pi * freq * phase_in_beat)
        else:
            # 拍间轻柔高频伴奏，验证 150Hz 低通滤波能把低频鼓点与拍间区分开
            val = 0.03 * math.sin(2.0 * math.pi * 1200.0 * t)
        out[i * 2] = val
        out[i * 2 + 1] = val
    return out


class _MockAsrHttpServer:
    """真实回环 HTTP ASR 服务端，用于验证 multipart 解析、代理绕过、JSON/纯文本与错误脱敏。"""

    def __init__(self):
        self.requests: list[dict] = []
        self.response_mode = "json"  # json | text | error_401
        self.response_text = "今天天气真好，一起听歌吧"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1/audio/transcriptions"

    @property
    def localhost_url(self) -> str:
        return f"http://localhost:{self.port}/v1/audio/transcriptions"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path in ("/health", "/v1/models"):
                    raw = json.dumps({"ok": True, "data": [{"id": "sensevoice"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                parent.requests.append({
                    "path": self.path,
                    "content_type": self.headers.get("Content-Type", ""),
                    "authorization": self.headers.get("Authorization", ""),
                    "body": body,
                })
                if parent.response_mode == "error_401":
                    auth_echo = self.headers.get("Authorization", "")
                    raw = json.dumps({"error": {"message": f"invalid token {auth_echo}"}}).encode("utf-8")
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if parent.response_mode == "text":
                    raw = parent.response_text.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                raw = json.dumps({"text": parent.response_text}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        return Handler


class _FakeRecorder:
    """可注入 WaveInRecorder 替身，验证按需开启、即时释放与静音/取消语义。"""

    def __init__(self, *, start_ok: bool = True, recorded=None, level: float = 0.45):
        self.start_ok = start_ok
        self.recorded = recorded
        self.level = level
        self.started_count = 0
        self.stopped_count = 0
        self.cancelled_count = 0
        self.active = False

    def start(self) -> bool:
        self.started_count += 1
        if self.start_ok:
            self.active = True
            return True
        return False

    def stop(self):
        self.stopped_count += 1
        self.active = False
        return self.recorded

    def cancel(self):
        self.cancelled_count += 1
        self.active = False

    def current_level(self) -> float:
        return self.level if self.active else 0.0


class BeatAnalyzerAndWasapiTests(unittest.TestCase):
    """验证纯 Python 低频底鼓踩点分析器与 WASAPI Loopback 降级与按需生命周期。"""

    def test_beat_analyzer_detects_120bpm_kick_peaks_and_decays_to_zero_on_silence(self):
        sr = 48000
        analyzer = BeatAnalyzer(sample_rate=sr)
        samples = _make_kick_track_float32(sample_rate=sr, bpm=120.0, duration_s=3.0)
        chunk_frames = 1600  # ~33.3ms (30Hz)
        chunk_floats = chunk_frames * 2

        beat_peaks = []
        between_beats = []
        for idx in range(0, len(samples), chunk_floats):
            chunk = samples[idx : idx + chunk_floats]
            lvl, pulse = analyzer.push_pcm_float32(chunk, channels=2)
            t = (idx // 2) / sr
            phase = t % 0.5
            if 0.02 <= phase <= 0.12:
                beat_peaks.append(pulse)
            elif 0.34 <= phase <= 0.46 and t >= 0.5:
                between_beats.append(pulse)
            self.assertGreaterEqual(lvl, 0.0)
            self.assertLessEqual(lvl, 1.0)
            self.assertGreaterEqual(pulse, 0.0)
            self.assertLessEqual(pulse, 1.0)

        self.assertTrue(beat_peaks)
        self.assertTrue(between_beats)
        self.assertGreaterEqual(max(beat_peaks), 0.55, f"120 BPM 底鼓峰值不足: {max(beat_peaks):.3f}")
        self.assertGreater(
            sum(beat_peaks) / len(beat_peaks),
            (sum(between_beats) / len(between_beats)) * 1.8,
            "底鼓时刻平均 beat_pulse 应显著高于拍间谷值",
        )

        # 随后推送 1.2s 静音，sound_level 与 beat_pulse 均必须平滑归零
        silence_int16 = b"\x00\x00" * (chunk_frames * 2)
        for _ in range(36):
            analyzer.push_pcm_int16(silence_int16, channels=2)
        self.assertEqual(analyzer.beat_pulse, 0.0)
        self.assertEqual(analyzer.sound_level, 0.0)

    def test_beat_analyzer_int16_bytes_input_produces_pulse_and_zero_numpy(self):
        # 确认 audio_beat_meter 零 numpy 依赖
        src = (ROOT / "audio_beat_meter.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("numpy", imported)

        analyzer = BeatAnalyzer(sample_rate=48000)
        floats = _make_kick_track_float32(sample_rate=48000, bpm=120.0, duration_s=1.0)
        ints = array("h", (max(-32768, min(32767, int(v * 32767))) for v in floats))
        raw = ints.tobytes()
        step_bytes = 1600 * 2 * 2
        peaks = []
        for off in range(0, len(raw), step_bytes):
            _, pulse = analyzer.push_pcm_int16(raw[off : off + step_bytes], channels=2)
            peaks.append(pulse)
        self.assertGreaterEqual(max(peaks), 0.55)

    def test_wasapi_meter_degrades_gracefully_on_non_windows_and_com_failure(self):
        # 1) 非 Windows 环境安全返回 False，sample() 返回 (None, 0.0)
        with patch.object(audio_beat_meter.os, "name", "posix"):
            meter = WasapiLoopbackBeatMeter()
            self.assertFalse(meter.start())
            self.assertFalse(meter.available)
            self.assertEqual(meter.sample(), (None, 0.0))
            meter.stop()

        # 2) COM CoCreateInstance 失败（无默认播放设备 / 音频服务异常）静默降级零崩溃
        fake_ole32 = SimpleNamespace(
            CoInitializeEx=lambda *_: 0,
            CoUninitialize=lambda: None,
            CoTaskMemFree=lambda *_: None,
            CoCreateInstance=lambda *_: -2147467259,  # E_FAIL
        )
        with patch.object(audio_beat_meter.os, "name", "nt"), \
             patch.object(audio_beat_meter, "_ole32", fake_ole32):
            meter = WasapiLoopbackBeatMeter()
            meter.start()
            deadline = time.monotonic() + 1.5
            while meter.running and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(meter.available)
            self.assertEqual(meter.sample(), (None, 0.0))
            meter.stop()

    def test_pet_skin_pipeline_on_demand_beat_meter_lifecycle_and_fallback(self):
        app = QApplication.instance() or QApplication([])
        _ = app

        class _FakeBeatMeter:
            def __init__(self, sample_val=(0.72, 0.86)):
                self.running = False
                self.available = False
                self.starts = 0
                self.stops = 0
                self.sample_val = sample_val

            def start(self):
                self.starts += 1
                self.running = True
                self.available = True
                return True

            def stop(self):
                self.stops += 1
                self.running = False
                self.available = False

            def sample(self, _now=None):
                return self.sample_val if self.running else (None, 0.0)

        captured = []

        class _FakeSingStage:
            def render(self, size, elapsed, dpr=1.0, sound_level=None, beat_pulse=0.0):
                captured.append((sound_level, beat_pulse))
                return QImage(16, 16, QImage.Format_ARGB32_Premultiplied)

        fake_stage = _FakeSingStage()
        fake_controller = SimpleNamespace(
            transition_kind="",
            active_mode="normal",
            closing=False,
            animation_paused=False,
            store=SimpleNamespace(settings={"music_beat_reactive": True}),
            qq_monitor=SimpleNamespace(state="playing", sound_level=lambda _now=None: None),
            activity_elapsed=lambda _now: 1.5,
            voice_until=0.0,
            ambience=SimpleNamespace(umbrella=0.0),
        )
        fake_pet = SimpleNamespace(
            controller=fake_controller,
            is_pajama=False,
            skin_key="kimono",
            isVisible=lambda: True,
            width=lambda: 270,
            devicePixelRatioF=lambda: 1.0,
            prepare_activity=lambda: fake_stage,
            pajama_renderer=None,
            renderer=SimpleNamespace(render=lambda *a, **kw: QImage(16, 16, QImage.Format_ARGB32_Premultiplied)),
            base_renderer=None,
            activity_renderer=None,
            comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=lambda: None),
            hand_fan=SimpleNamespace(lift=0.0),
            weather_visible=lambda: False,
            pose=Pose(),
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            world_x=0.0,
            x=lambda: 0.0,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=ROOT / "assets")
        fake_pet.skin_pipeline = pipeline
        fake_meter = _FakeBeatMeter((0.68, 0.91))
        pipeline._beat_meter = fake_meter

        # 1) 非唱歌态（daily_frame）绝不启动 beat meter
        pipeline.daily_frame(10.0)
        self.assertEqual(fake_meter.starts, 0)
        self.assertFalse(fake_meter.running)

        # 2) 唱歌态 + 外部播放 + 开启踩点 -> 启动并透传 beat_pulse
        fake_controller.active_mode = "sing"
        pipeline.activity_frame(10.5)
        self.assertEqual(fake_meter.starts, 1)
        self.assertTrue(fake_meter.running)
        self.assertEqual(captured[-1], (0.68, 0.91))

        # 3) 外部音乐暂停 -> 立刻 stop 释放并回退 qq_monitor.sound_level
        fake_controller.qq_monitor = SimpleNamespace(state="paused", sound_level=lambda _now=None: 0.0)
        pipeline.activity_frame(11.0)
        self.assertFalse(fake_meter.running)
        self.assertGreaterEqual(fake_meter.stops, 1)
        self.assertEqual(captured[-1], (0.0, 0.0))

        # 4) 重新播放后，beat meter 返回 (None, 0.0) 时无缝回退 qq_monitor.sound_level
        fake_meter.sample_val = (None, 0.0)
        fake_controller.qq_monitor = SimpleNamespace(state="playing", sound_level=lambda _now=None: 0.55)
        pipeline.activity_frame(12.0)
        self.assertTrue(fake_meter.running)
        self.assertEqual(captured[-1], (0.55, 0.0))

        # 5) 释放资源或切出唱歌模式时立即 stop
        fake_controller.active_mode = "normal"
        summary = release_skin_resources(fake_pet, release_all=False)
        self.assertTrue(summary["beat_meter"])
        self.assertFalse(fake_meter.running)


class SongAndPajamaBeatMouthTests(unittest.TestCase):
    """验证 song_performance / pajama_skin 鼓点律动与睡衣真实声波口型换气闭嘴。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.song = SongPerformance(cls.assets)
        cls.pajama = PajamaSkinRenderer(cls.assets)

    @classmethod
    def tearDownClass(cls):
        cls.pajama.close_clips()

    def test_song_performance_beat_pulse_modulates_head_arms_and_cloth(self):
        base = performance_pose(2.0, sound_level=0.6)
        zero = performance_pose(2.0, sound_level=0.6, beat_pulse=0.0)
        self.assertEqual(base, zero)

        hit = performance_pose(2.0, sound_level=0.6, beat_pulse=0.9)
        self.assertGreater(hit.head_y, base.head_y + 1.0)
        self.assertLess(hit.head_angle, base.head_angle - 0.8)
        self.assertGreater(hit.gesture_r, base.gesture_r + 1.5)
        self.assertGreater(hit.cloth_l, base.cloth_l + 0.8)
        self.assertNotEqual(
            self.song.render(220, 2.0, sound_level=0.6, beat_pulse=0.0),
            self.song.render(220, 2.0, sound_level=0.6, beat_pulse=0.9),
        )

    def test_pajama_singing_beat_pulse_and_audio_driven_mouth_closure(self):
        # 1) render_singing 兼容 beat_pulse 并产生律动差异
        img_flat = self.pajama.render_singing(220, 1.0, dpr=1.0, sound_level=0.5, beat_pulse=0.0)
        img_beat = self.pajama.render_singing(220, 1.0, dpr=1.0, sound_level=0.5, beat_pulse=0.95)
        self.assertFalse(img_flat.isNull())
        self.assertFalse(img_beat.isNull())
        self.assertNotEqual(img_flat, img_beat)

        # 2) mouth_from_audio=True 时，即便处于合成语流波峰 t=pi/27，换气停顿 mouth_open<=0.14 仍严格闭嘴 (idle_open)
        t_peak = math.pi / 27.0
        pose_pause = SimpleNamespace(time=t_peak, touch_smile=0.0, blink=0.0, mouth_open=0.05, mouth_from_audio=True)
        pose_talk = SimpleNamespace(time=t_peak, touch_smile=0.0, blink=0.0, mouth_open=0.22, mouth_from_audio=True)
        self.assertIs(
            self.pajama._choose_base_frame(pose_pause, speaking=True, state="idle"),
            self.pajama.base_frames["idle_open"],
        )
        self.assertIs(
            self.pajama._choose_base_frame(pose_talk, speaking=True, state="idle"),
            self.pajama.base_frames["idle_talk"],
        )


class AsrEngineTests(unittest.TestCase):
    """验证 multipart 拼装、本地回环绕代理、Bearer 脱敏、JobObject、Barge-in 与防误触。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_multipart_assembly_loopback_proxy_bypass_plain_text_and_bearer_sanitization(self):
        wav = _make_fake_wav_bytes()
        body, ctype = build_multipart_form_data(
            wav,
            model=DEFAULT_ASR_API_MODEL,
            language="zh",
            boundary="TESTBND",
        )
        self.assertEqual(ctype, "multipart/form-data; boundary=TESTBND")
        self.assertIn(b'Content-Disposition: form-data; name="file"; filename="speech.wav"', body)
        self.assertIn(b"Content-Type: audio/wav", body)
        self.assertIn(wav, body)
        self.assertIn(DEFAULT_ASR_API_MODEL.encode("utf-8"), body)
        self.assertIn(b'name="language"\r\n\r\nzh\r\n', body)

        srv = _MockAsrHttpServer()
        self.addCleanup(srv.close)

        # 1) 注入不可达系统代理：127.0.0.1 与 localhost 必须绕过代理直连成功
        bad_proxies = {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1"}
        with patch.object(urllib.request, "getproxies", return_value=bad_proxies):
            ok, text = transcribe_audio_wav(
                wav,
                url=srv.url,
                api_key="sk-secret-token-1234567890",
                model=DEFAULT_ASR_API_MODEL,
                timeout=3.0,
            )
            self.assertTrue(ok, msg=f"127.0.0.1 未绕过系统代理: {text}")
            self.assertEqual(text, "今天天气真好，一起听歌吧")
            self.assertEqual(srv.requests[-1]["authorization"], "Bearer sk-secret-token-1234567890")
            self.assertIn(wav, srv.requests[-1]["body"])

            # localhost 纯文本响应兼容
            srv.response_mode = "text"
            srv.response_text = "纯文本转写结果"
            ok2, text2 = transcribe_audio_wav(wav, url=srv.localhost_url, timeout=3.0)
            self.assertTrue(ok2)
            self.assertEqual(text2, "纯文本转写结果")

            # 2) 错误响应中的 Bearer 与 sk- 密钥必须彻底脱敏
            srv.response_mode = "error_401"
            secret = "sk-topsecret-9988776655"
            ok3, err3 = transcribe_audio_wav(wav, url=srv.url, api_key=secret, timeout=3.0)
            self.assertFalse(ok3)
            self.assertNotIn(secret, err3)
            self.assertNotIn("9988776655", err3)
            self.assertIn("401", err3)

    @unittest.skipUnless(os.name == "nt", "Windows JobObject KILL_ON_JOB_CLOSE 实测")
    def test_asr_win_job_object_kills_child_on_close(self):
        job = _WinJobObject()
        self.assertTrue(job.active)
        py_exe = getattr(sys, "_base_executable", sys.executable)
        proc = subprocess.Popen(
            [py_exe, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self.assertTrue(job.assign_process(proc))
            self.assertIsNone(proc.poll())
            job.close()
            self.assertIsNotNone(proc.wait(timeout=2.5))
        finally:
            job.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    def test_asr_manager_barge_in_unconfigured_silence_cancel_and_ordering(self):
        wav = _make_fake_wav_bytes()

        # 1) 未配置（asr_mode == "off"）：触发 Barge-in（优先 interrupt_voice），发出友好提示且绝不打开麦克风
        interrupted = []
        ctrl = SimpleNamespace(
            store=SimpleNamespace(settings={"asr_mode": "off", "asr_api_url": DEFAULT_ASR_API_URL, "asr_api_key": ""}),
            interrupt_voice=lambda reason="": interrupted.append(reason),
            stop_voice=lambda: interrupted.append("stop_fallback"),
        )
        rec = _FakeRecorder()
        mgr = AsrManager(ctrl, recorder=rec)
        self.addCleanup(mgr.close)
        failed_msgs = []
        mgr.failed.connect(failed_msgs.append)

        self.assertFalse(mgr.start_ptt())
        self.assertEqual(interrupted, ["ptt"])
        self.assertEqual(rec.started_count, 0, "未开启语音识别时严禁打开麦克风")
        self.assertTrue(any("陪伴设置 → 初音语音" in m for m in failed_msgs))

        # 无 interrupt_voice 时无缝回退 stop_voice
        stopped_fallback = []
        ctrl_legacy = SimpleNamespace(
            store=SimpleNamespace(settings={"asr_mode": "api", "asr_api_url": DEFAULT_ASR_API_URL, "asr_api_key": "sk-test"}),
            stop_voice=lambda: stopped_fallback.append(True),
        )
        rec_silent = _FakeRecorder(
            recorded=SimpleNamespace(wav_bytes=wav, duration_sec=1.2, peak_rms=0.001, is_silent=True)
        )
        transcribe_calls = []
        mgr2 = AsrManager(
            ctrl_legacy,
            recorder=rec_silent,
            transcribe_fn=lambda *a, **kw: (transcribe_calls.append(a), (True, "should_not_call"))[1],
        )
        self.addCleanup(mgr2.close)
        stops2 = []
        fails2 = []
        mgr2.recording_stopped.connect(stops2.append)
        mgr2.failed.connect(fails2.append)

        # 2) 静音录音安静丢弃
        self.assertTrue(mgr2.start_ptt())
        self.assertEqual(stopped_fallback, [True])
        self.assertFalse(mgr2.stop_ptt(cancel=False))
        self.assertEqual(stops2[-1], False)
        self.assertEqual(transcribe_calls, [])
        self.assertEqual(fails2, [])

        # 3) 超短录音 (<0.35s) 安静丢弃
        rec_silent.recorded = SimpleNamespace(wav_bytes=wav, duration_sec=0.20, peak_rms=0.3, is_silent=False)
        self.assertTrue(mgr2.start_ptt())
        self.assertFalse(mgr2.stop_ptt(cancel=False))
        self.assertEqual(transcribe_calls, [])
        self.assertEqual(fails2, [])

        # 4) 取消录音立刻调用 cancel() 且绝不上传
        rec_silent.recorded = SimpleNamespace(wav_bytes=wav, duration_sec=1.5, peak_rms=0.4, is_silent=False)
        self.assertTrue(mgr2.start_ptt())
        self.assertFalse(mgr2.stop_ptt(cancel=True))
        self.assertEqual(rec_silent.cancelled_count, 1)
        self.assertEqual(transcribe_calls, [])

        # 5) 正常语音并发乱序防串台（单调 _req_gen）
        first_gate = threading.Event()
        first_entered = threading.Event()
        call_num = [0]

        def _fake_transcribe(data, **_kw):
            call_num[0] += 1
            if call_num[0] == 1:
                first_entered.set()
                first_gate.wait(timeout=2.0)
                return True, "旧请求迟到结果"
            return True, "  最新的一句话  "

        mgr3 = AsrManager(ctrl_legacy, recorder=rec_silent, transcribe_fn=_fake_transcribe)
        self.addCleanup(mgr3.close)
        transcripts = []
        mgr3.transcribed.connect(transcripts.append)

        self.assertTrue(mgr3.start_ptt())
        self.assertTrue(mgr3.stop_ptt(cancel=False))
        self.assertTrue(first_entered.wait(timeout=2.0))

        self.assertTrue(mgr3.start_ptt())
        self.assertTrue(mgr3.stop_ptt(cancel=False))
        self.assertTrue(_pump_until(self.app, lambda: len(transcripts) == 1))
        self.assertEqual(transcripts, ["最新的一句话"])

        first_gate.set()
        time.sleep(0.1)
        self.app.processEvents()
        self.assertEqual(transcripts, ["最新的一句话"], "迟到的旧转写结果必须被 _req_gen 丢弃")

        # 6) test_connection_async 一键连通性测试（回环绕代理并主线程回调）
        srv = _MockAsrHttpServer()
        self.addCleanup(srv.close)
        test_results = []
        bad_proxies = {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1"}
        with patch.object(urllib.request, "getproxies", return_value=bad_proxies):
            mgr3.test_connection_async(
                {"asr_mode": "local", "asr_local_url": srv.url, "asr_local_service_dir": ""},
                callback=lambda ok, msg: test_results.append((ok, msg)),
            )
            self.assertTrue(_pump_until(self.app, lambda: len(test_results) == 1))
        self.assertTrue(test_results[0][0], msg=f"test_connection_async 应连通本机模拟 ASR: {test_results[0]}")
        self.assertIn("已连通", test_results[0][1])


class SettingsAndHotkeysPttTests(unittest.TestCase):
    """验证 settings_store 新键持久化/DPAPI 加密，以及 hotkeys 无钩子 PTT 松手/Esc 取消/30s 上限。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_settings_store_new_keys_and_dpapi_protection_for_asr_api_key(self):
        for key in (
            "ptt_hotkey",
            "asr_mode",
            "asr_api_url",
            "asr_api_key",
            "asr_api_model",
            "asr_local_url",
            "asr_local_service_dir",
            "music_beat_reactive",
        ):
            self.assertIn(key, DEFAULTS)
        self.assertEqual(DEFAULTS["ptt_hotkey"], "Alt+V")
        self.assertEqual(DEFAULTS["asr_mode"], "off")
        self.assertTrue(DEFAULTS["music_beat_reactive"])

        with tempfile.TemporaryDirectory(prefix="miku-v3w1c-store-") as td:
            store = Store(td)
            store.settings.update(
                ptt_hotkey="Alt+Q",
                asr_mode="api",
                asr_api_url="https://api.openai.com/v1/audio/transcriptions",
                asr_api_key="sk-dpapi-asr-secret-key",
                asr_api_model="whisper-1",
                asr_local_url="http://127.0.0.1:9981/v1/audio/transcriptions",
                asr_local_service_dir=r"D:\LocalAsr",
                music_beat_reactive=False,
            )
            store.save_settings()

            raw_json = json.loads((Path(td) / "settings.json").read_text(encoding="utf-8"))
            if os.name == "nt":
                self.assertTrue(
                    str(raw_json["asr_api_key"]).startswith("dpapi:"),
                    "Windows 下落盘的 asr_api_key 必须经 DPAPI 加密",
                )
                self.assertNotIn("sk-dpapi-asr-secret-key", json.dumps(raw_json))

            reloaded = Store(td)
            self.assertEqual(reloaded.settings["ptt_hotkey"], "Alt+Q")
            self.assertEqual(reloaded.settings["asr_mode"], "api")
            self.assertEqual(reloaded.settings["asr_api_key"], "sk-dpapi-asr-secret-key")
            self.assertEqual(reloaded.settings["asr_api_model"], "whisper-1")
            self.assertEqual(reloaded.settings["asr_local_url"], "http://127.0.0.1:9981/v1/audio/transcriptions")
            self.assertEqual(reloaded.settings["asr_local_service_dir"], r"D:\LocalAsr")
            self.assertFalse(reloaded.settings["music_beat_reactive"])

    def test_hotkeys_zero_keyboard_hook_ast_and_ptt_single_vk_release_esc_and_timeout(self):
        # 1) AST 硬断言：hotkeys.py 与 asr_engine.py 严禁出现 SetWindowsHookEx / WH_KEYBOARD_LL
        for rel in ("hotkeys.py", "asr_engine.py"):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.assertNotIn(node.id, ("SetWindowsHookEx", "SetWindowsHookExW", "SetWindowsHookExA", "WH_KEYBOARD_LL"))
                elif isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("SetWindowsHookEx", "SetWindowsHookExW", "SetWindowsHookExA", "WH_KEYBOARD_LL"))
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn("SetWindowsHookEx", node.value)
                    self.assertNotIn("WH_KEYBOARD_LL", node.value)

        # 2) 单键按住 -> 松手检测（且仅查询 PTT vk 与 VK_ESCAPE）
        events = []
        queried_vks = []
        key_down = {ord("V"): True, VK_ESCAPE: False}
        now = [100.0]

        def _fake_state(vk):
            queried_vks.append(vk)
            return 0x8000 if key_down.get(vk, False) else 0

        watcher = PttHotkeyWatcher(
            ord("V"),
            on_press=lambda: events.append("press") or True,
            on_release=lambda: events.append("release"),
            on_cancel=lambda: events.append("cancel"),
            clock=lambda: now[0],
            key_state_fn=_fake_state,
        )
        self.addCleanup(watcher.stop)

        self.assertTrue(watcher.trigger_press())
        self.assertTrue(watcher.active)
        watcher.poll()
        self.assertTrue(watcher.active)
        self.assertTrue(set(queried_vks) <= {ord("V"), VK_ESCAPE})

        # 松开 V -> 立即 release 且只触发一次
        key_down[ord("V")] = False
        watcher.poll()
        self.assertFalse(watcher.active)
        self.assertEqual(events, ["press", "release"])

        # 3) 按住期间按 Esc -> cancel
        events.clear()
        key_down[ord("V")] = True
        key_down[VK_ESCAPE] = False
        self.assertTrue(watcher.trigger_press())
        key_down[VK_ESCAPE] = True
        watcher.poll()
        self.assertFalse(watcher.active)
        self.assertEqual(events, ["press", "cancel"])

        # 4) 持续按住超过 30 秒 -> 自动安全上限松手
        events.clear()
        key_down[ord("V")] = True
        key_down[VK_ESCAPE] = False
        now[0] = 200.0
        self.assertTrue(watcher.trigger_press())
        now[0] = 230.1
        watcher.poll()
        self.assertFalse(watcher.active)
        self.assertEqual(events, ["press", "release"])

        # 5) HotkeyFilter 注册 PTT 绑定与重复冲突检测
        fake_user32 = SimpleNamespace(
            RegisterHotKey=lambda hwnd, ident, mods, vk: 1,
            UnregisterHotKey=lambda hwnd, ident: 1,
            GetAsyncKeyState=lambda vk: 0,
        )
        with patch.object(native, "IS_WINDOWS", True), patch.object(native, "user32", fake_user32, create=True):
            hk = HotkeyFilter()
            self.addCleanup(hk.close)
            statuses = hk.reconfigure({
                "chat": ("Ctrl+Alt+M", lambda: None),
                "work": ("Ctrl+Alt+P", lambda: None),
                "ptt": ("Alt+V", lambda: True, lambda: None, lambda: None),
            })
            self.assertTrue(statuses["ptt"][0])
            self.assertIsNotNone(hk.ptt_watcher)
            self.assertEqual(hk.ptt_watcher.vk, ord("V"))


class ChatPanelPttUiAndLayoutRedlineTests(unittest.TestCase):
    """验证聊天话筒按钮、ASR 设置白卡行折叠、无字体开关、450×580 零水平溢出与 Tab 2 零垂直溢出。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w1c-ui-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_ptt_mic_button_hold_release_and_drag_cancel_and_shell_autochat(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(0)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        # 话筒按钮紧邻附件按钮，450px 最小窗内所有输入行控件零溢出
        self.assertTrue(hasattr(p, "ptt_button"))
        self.assertLess(
            p.attach_image_button.geometry().right(),
            p.ptt_button.geometry().left(),
        )
        self.assertLess(
            p.ptt_button.geometry().right(),
            p.input.geometry().left(),
        )
        self.assertLessEqual(p.send_button.geometry().right(), p.width())

        # 按住 -> 移出按钮取消 -> 松手传 cancel=True
        events = []
        with patch.object(c.shell, "start_ptt", side_effect=lambda: (events.append("start"), p.set_ptt_state("recording"), True)[2]), \
             patch.object(c.shell, "stop_ptt", side_effect=lambda cancel=False: (events.append(("stop", cancel)), p.set_ptt_state("idle"), True)[2]):
            btn = p.ptt_button
            inside_pt = QPointF(btn.width() * 0.5, btn.height() * 0.5)
            outside_pt = QPointF(-30.0, -30.0)
            press_ev = QMouseEvent(QEvent.MouseButtonPress, inside_pt, btn.mapToGlobal(inside_pt), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            move_ev = QMouseEvent(QEvent.MouseMove, outside_pt, btn.mapToGlobal(outside_pt), Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            rel_ev = QMouseEvent(QEvent.MouseButtonRelease, outside_pt, btn.mapToGlobal(outside_pt), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
            self.app.sendEvent(btn, press_ev)
            self.assertEqual(btn.ptt_state, "recording")
            self.app.sendEvent(btn, move_ev)
            self.assertEqual(btn.ptt_state, "cancelling")
            self.app.sendEvent(btn, rel_ev)
            self.assertEqual(events, ["start", ("stop", True)])

            # 按住并在按钮内松手 -> cancel=False
            events.clear()
            self.app.sendEvent(btn, press_ev)
            rel_in = QMouseEvent(QEvent.MouseButtonRelease, inside_pt, btn.mapToGlobal(inside_pt), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
            self.app.sendEvent(btn, rel_in)
            self.assertEqual(events, ["start", ("stop", False)])

        # 转写成功回调自动填入并触发发送
        sent_texts = []
        with patch.object(c, "send_chat", side_effect=lambda text, **kw: (sent_texts.append(text), True)[1]):
            c.shell._on_asr_transcribed("帮我打开今天的日程")
        self.assertEqual(sent_texts, ["帮我打开今天的日程"])
        self.assertEqual(p.input.text(), "")

    def test_asr_settings_card_row_folding_no_wheel_guard_and_zero_overflow_redlines(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()

        # 确认无字体开关、新控件受滚轮保护、白卡存在
        self.assertFalse(hasattr(p, "miku_font_mode"))
        self.assertEqual(p.asr_card.objectName(), "settingsCard")
        self.assertTrue(bool(p.asr_mode.property("_miku_no_wheel_guarded")))

        # Tab 4 ASR 行随模式优雅收折（isRowVisible）
        p.settings_tabs.setCurrentIndex(4)
        self.app.processEvents()
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("off"))
        self.app.processEvents()
        self.assertFalse(p._asr_form.isRowVisible(p.asr_api_url))
        self.assertFalse(p._asr_form.isRowVisible(p.asr_local_url))
        self.assertFalse(p._asr_form.isRowVisible(p.asr_action_row))

        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        self.app.processEvents()
        self.assertTrue(p._asr_form.isRowVisible(p.asr_api_url))
        self.assertTrue(p._asr_form.isRowVisible(p.asr_api_key_row))
        self.assertTrue(p._asr_form.isRowVisible(p.asr_api_model))
        self.assertFalse(p._asr_form.isRowVisible(p.asr_local_url))
        self.assertTrue(p._asr_form.isRowVisible(p.asr_action_row))

        # 密钥显示与 hide() 自动复位为密码掩码
        p.asr_api_key.setText("sk-ui-mask-check")
        p.asr_api_key_toggle.setChecked(True)
        self.assertEqual(p.asr_api_key.echoMode(), QLineEdit.Normal)
        p.hide()
        self.assertEqual(p.asr_api_key.echoMode(), QLineEdit.Password)
        self.assertFalse(p.asr_api_key_toggle.isChecked())
        p.show()

        # 450x580 最小窗：全部 5 个设置页签（含 ASR api/local 展开态）严格零水平溢出
        for mode_val in ("off", "api", "local"):
            p.asr_mode.setCurrentIndex(p.asr_mode.findData(mode_val))
            p.resize(450, 580)
            for idx in range(p.settings_tabs.count()):
                p.settings_tabs.setCurrentIndex(idx)
                self.app.processEvents()
                scroll = p.settings_tabs.widget(idx)
                self.assertIsInstance(scroll, QScrollArea)
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    msg=f"450x580 (asr_mode={mode_val}) 下设置 Tab {idx} 出现水平溢出",
                )

        # 490x690 默认窗：Tab 2「音乐白噪」严格零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        media_scroll = p.settings_tabs.widget(2)
        self.assertEqual(
            media_scroll.verticalScrollBar().maximum(),
            0,
            f"Tab 2 默认尺寸 490x690 下垂直滚动条最大值应为 0，实际 {media_scroll.verticalScrollBar().maximum()}",
        )

        # 保存新配置并验证重读持久化 + 快捷键冲突拦截
        p.ptt_hotkey.setText("Ctrl+Alt+M")  # 与 chat_hotkey 重复
        self.assertFalse(p.save(refresh_connection=False))
        self.assertIn("不能相同", p.status.text())

        p.ptt_hotkey.setText("Alt+G")
        p.music_beat_reactive.setChecked(False)
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        p.asr_api_key.setText("sk-saved-from-ui")
        self.assertTrue(p.save(refresh_connection=False))
        reloaded = Store(c.store.root)
        self.assertEqual(reloaded.settings["ptt_hotkey"], "Alt+G")
        self.assertFalse(reloaded.settings["music_beat_reactive"])
        self.assertEqual(reloaded.settings["asr_mode"], "api")
        self.assertEqual(reloaded.settings["asr_api_key"], "sk-saved-from-ui")


if __name__ == "__main__":
    unittest.main()

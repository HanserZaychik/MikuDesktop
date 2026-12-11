"""v3.1 深度审计修复（Fix-A）专项回归测试：

覆盖：
- P0-1：NativeAudioPlayer 打开设备期间并发 stop()/close() 绝不自死锁且主线程响应 <100ms
- P0-3：api_http_sse / voice_tts_http / asr_engine / weekly_letter 全线禁用 3xx 重定向且不转发 Authorization
- P1-3：AmbientSoundController 连续 rotate_random 淡出收尾不误杀新轨 + sync()/set_volume() 锁外执行播放器 I/O
- P1-4：WasapiLoopbackBeatMeter 旧线程 finally 不清零新会话 _running / _available / _level
- P1-5：voice_local_supervisor 停服 expected_gen 不错杀新服务 + AsrManager.sync_local_service() & URL/目录变更停旧拉新 + UNC/设备路径拦截
- P1-7 / P1-8 / P1-9：TTS/ASR 拦截 dpapi:/公网 http:// / 127.0.0.1@evil.com / 非回环 local URL + .local 禁明文传 Key + 有界读取防 OOM + 中文紧邻脱敏加固 + 本地翻唱避让
- P2-6：NativeAudioPlayer._worker_loop 异常兜底 + WaveInRecorder.start() 并发防重入与失败路径安全 Unprepare
"""
from __future__ import annotations

from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ambient_sound
import api_http_sse
import api_protocol
import asr_engine
import audio_beat_meter
import desktop_connection
import native
import native_audio
import voice_engine
import voice_local_supervisor
import voice_text_and_pack
import voice_tts_http
import weekly_letter

from PySide6.QtWidgets import QApplication


def _make_wav_bytes(duration_sec: float = 0.2, sample_rate: int = 16000) -> bytes:
    n = int(duration_sec * sample_rate)
    pcm = struct.pack(f"<{n}h", *([2000] * n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class _RedirectTestServer:
    """本地测试服务器：/redirect 返回 302 跳转至 /target，记录所有请求与 Authorization 头。"""

    def __init__(self):
        self.redirect_hits: list[dict] = []
        self.target_hits: list[dict] = []
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _handle_all(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    _ = self.rfile.read(length)
                rec = {
                    "method": self.command,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                }
                if self.path.startswith("/target"):
                    server_ref.target_hits.append(rec)
                    body = b'{"ok":true,"text":"leaked"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                server_ref.redirect_hits.append(rec)
                target_url = f"http://127.0.0.1:{server_ref.port}/target"
                body = b"redirecting"
                self.send_response(302)
                self.send_header("Location", target_url)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _handle_all
            do_POST = _handle_all

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


class _DummyWinMM:
    """用于无硬件依赖验证 WaveInRecorder.start() 错误清理与并发重入的模拟 WinMM。"""

    def __init__(self, *, fail_add_at: int = -1, open_gate: tuple[threading.Event, threading.Event] | None = None):
        self.fail_add_at = fail_add_at
        self.open_gate = open_gate
        self.open_calls = 0
        self.prepared_addrs: list[int] = []
        self.unprepared_addrs: list[int] = []
        self.add_calls = 0
        self.reset_calls = 0
        self.close_calls = 0
        self.close_seen_unprepared_count = -1

    def waveInGetNumDevs(self):
        return 1

    def waveInOpen(self, hwi_ptr, *_args):
        self.open_calls += 1
        if self.open_gate is not None:
            entered, release = self.open_gate
            entered.set()
            release.wait(timeout=3.0)
        hwi_ptr._obj.value = 0x1234
        return 0

    def waveInPrepareHeader(self, _hwi, hdr_ptr, _size):
        self.prepared_addrs.append(int(hdr_ptr._obj.lpData))
        return 0

    def waveInAddBuffer(self, _hwi, _hdr_ptr, _size):
        idx = self.add_calls
        self.add_calls += 1
        if idx == self.fail_add_at:
            return 1  # MMSYSERR_ERROR
        return 0

    def waveInStart(self, _hwi):
        return 0

    def waveInReset(self, _hwi):
        self.reset_calls += 1
        return 0

    def waveInUnprepareHeader(self, _hwi, hdr_ptr, _size):
        self.unprepared_addrs.append(int(hdr_ptr._obj.lpData))
        return 0

    def waveInClose(self, _hwi):
        self.close_calls += 1
        self.close_seen_unprepared_count = len(self.unprepared_addrs)
        return 0


class _DummyKernel32:
    def __init__(self):
        self._next_handle = 100
        self.closed_handles: list[int] = []

    def CreateEventW(self, *_args):
        self._next_handle += 1
        return self._next_handle

    def CloseHandle(self, handle):
        self.closed_handles.append(int(handle))
        return 1


class NativeAudioAndWaveInAuditTests(unittest.TestCase):
    """P0-1 自死锁修复 + P2-6 worker 兜底与 WaveInRecorder 安全清理。"""

    def test_p0_1_stop_and_close_during_open_device_never_self_deadlocks(self):
        if not native_audio.IS_WINDOWS:
            self.skipTest("NativeAudioPlayer worker thread requires Windows events")

        player = native_audio.NativeAudioPlayer(name="audit_p0_1")
        self.addCleanup(player.close)

        pcm = struct.pack("<3200h", *([1500] * 3200))
        clip = native_audio.PcmClip(pcm=pcm, sample_rate=16000, channels=1, sampwidth=2, duration=0.2, envelope=(0.5,) * 6)

        entered_open = threading.Event()
        release_open = threading.Event()
        block_first = [True]

        def _fake_open_device(sr, ch):
            with player._dev_lock:
                player._hwo = native_audio.wintypes.HANDLE(0x55AA)
                player._dev_format = (sr, ch)
                player._stream_submitted_bytes = 0
                player._last_pos_raw = 0
                player._total_played_bytes = 0
            if block_first[0]:
                block_first[0] = False
                entered_open.set()
                release_open.wait(timeout=3.0)
            return True

        def _fake_close_device(slots):
            with player._dev_lock:
                player._hwo = None
                player._dev_format = None
            for slot in slots:
                slot.prepared = False
                slot.in_flight = False
                slot.raw_buf = None

        def _fake_submit_slot(_hwo, slot, _pcm_bytes):
            slot.hdr.dwFlags = native_audio._WHDR_DONE
            slot.in_flight = True
            return True

        def _fake_reclaim(_hwo, slots):
            for slot in slots:
                slot.in_flight = False
            return 0

        with patch.object(player, "_resolve_item_clip", return_value=clip), \
             patch.object(player, "_open_device", side_effect=_fake_open_device), \
             patch.object(player, "_close_device", side_effect=_fake_close_device), \
             patch.object(player, "_reset_device_now", return_value=None), \
             patch.object(player, "_submit_slot", side_effect=_fake_submit_slot), \
             patch.object(player, "_reclaim_done_slots", side_effect=_fake_reclaim), \
             patch.object(player, "_current_played_bytes", return_value=len(pcm)):

            first_cb_results: list[tuple[bool, float]] = []
            self.assertTrue(
                player.play_async(
                    "fake_first.wav",
                    volume=0,
                    on_result=lambda ok, dur: first_cb_results.append((ok, dur)),
                )
            )
            self.assertTrue(entered_open.wait(timeout=2.0), "worker 应进入 _open_device")

            # 在 _open_device 持设备初始化期间并发调用 stop()，促使 worker 命中 L1187 中止分支
            t_stop0 = time.perf_counter()
            player.stop()
            stop_ms = (time.perf_counter() - t_stop0) * 1000.0
            self.assertLess(stop_ms, 100.0, f"stop() 不应阻塞: {stop_ms:.2f}ms")

            release_open.set()
            time.sleep(0.05)

            # 验证主线程读取口型与再次 stop() 均在 100ms 内完成（绝无自死锁）
            t_q0 = time.perf_counter()
            _ = player.current_mouth_level()
            player.stop()
            elapsed_ms = (time.perf_counter() - t_q0) * 1000.0
            self.assertLess(elapsed_ms, 100.0, f"current_mouth_level/stop 疑似死锁: {elapsed_ms:.2f}ms")

            # worker 线程依然健康存活，后续 play_async 的 on_result 必须正常回调
            ok_ev = threading.Event()
            cb_box: list[tuple[bool, float]] = []
            self.assertTrue(
                player.play_async(
                    "fake_second.wav",
                    volume=0,
                    on_result=lambda ok, dur: (cb_box.append((ok, dur)), ok_ev.set()),
                )
            )
            self.assertTrue(ok_ev.wait(timeout=2.0), "中止后 worker 应继续正常服务并触发 on_result 回调")
            self.assertEqual(len(cb_box), 1)
            self.assertTrue(cb_box[0][0])

            # 同样验证打开设备期间直接 close() 绝不自死锁且快速退出
            entered_close = threading.Event()
            release_close = threading.Event()

            def _blocking_open_for_close(sr, ch):
                entered_close.set()
                release_close.wait(timeout=3.0)
                return True

            with patch.object(player, "_open_device", side_effect=_blocking_open_for_close):
                self.assertTrue(player.play_async("fake_third.wav", volume=0))
                self.assertTrue(entered_close.wait(timeout=2.0))
                release_timer = threading.Timer(0.03, release_close.set)
                release_timer.start()
                t_c0 = time.perf_counter()
                player.close()
                close_elapsed = time.perf_counter() - t_c0
                release_timer.cancel()
                self.assertLess(close_elapsed, 1.0, f"close() 发生阻塞或死锁: {close_elapsed:.2f}s")

    def test_p2_6_worker_loop_survives_unexpected_decode_exception(self):
        if not native_audio.IS_WINDOWS:
            self.skipTest("NativeAudioPlayer worker thread requires Windows events")

        player = native_audio.NativeAudioPlayer(name="audit_p2_6_worker")
        self.addCleanup(player.close)

        pcm = struct.pack("<1600h", *([1200] * 1600))
        clip = native_audio.PcmClip(pcm=pcm, sample_rate=16000, channels=1, sampwidth=2, duration=0.1, envelope=(0.3,) * 3)
        calls = [0]

        def _flaky_resolve(_item):
            calls[0] += 1
            if calls[0] == 1:
                raise RuntimeError("simulated decoder crash")
            return clip

        with patch.object(player, "_resolve_item_clip", side_effect=_flaky_resolve), \
             patch.object(player, "_open_device", return_value=True), \
             patch.object(player, "_close_device", return_value=None), \
             patch.object(player, "_reset_device_now", return_value=None), \
             patch.object(player, "_submit_slot", side_effect=lambda _h, s, _b: (setattr(s.hdr, "dwFlags", native_audio._WHDR_DONE), setattr(s, "in_flight", True), True)[2]), \
             patch.object(player, "_reclaim_done_slots", return_value=0), \
             patch.object(player, "_current_played_bytes", return_value=len(pcm)):
            # 第一次异常被安全兜底且不挂死 play()
            self.assertFalse(player.play("crash.wav", volume=0))
            # 第二次播放同一单例播放器依然正常工作
            done_ev = threading.Event()
            res: list[tuple[bool, float]] = []
            self.assertTrue(player.play_async("ok.wav", volume=0, on_result=lambda ok, dur: (res.append((ok, dur)), done_ev.set())))
            self.assertTrue(done_ev.wait(timeout=2.0), "单次解码异常后 worker 线程不应死亡")
            self.assertEqual(res[0][0], True)

    def test_p2_6_wave_in_recorder_unprepares_on_add_buffer_failure_and_blocks_reentry(self):
        # 1) waveInPrepareHeader 成功、waveInAddBuffer 失败时必须先 Unprepare 再 Close
        winmm = _DummyWinMM(fail_add_at=2)
        kernel32 = _DummyKernel32()
        rec = native_audio.WaveInRecorder(enabled=False)
        rec._apis = (winmm, kernel32)

        self.assertFalse(rec.start())
        self.assertFalse(rec.is_recording)
        self.assertFalse(rec._starting)
        self.assertEqual(len(winmm.prepared_addrs), 3)
        self.assertEqual(winmm.unprepared_addrs, winmm.prepared_addrs, "所有已 Prepare 的 header 必须全部 Unprepare")
        self.assertEqual(winmm.close_calls, 1)
        self.assertEqual(winmm.close_seen_unprepared_count, 3, "waveInClose 前必须完成全部 Unprepare")
        self.assertEqual(len(kernel32.closed_handles), 2)

        # 2) 并发重复 start() 必须被 _starting 护栏拦截
        entered = threading.Event()
        release = threading.Event()
        winmm2 = _DummyWinMM(fail_add_at=0, open_gate=(entered, release))
        kernel32_2 = _DummyKernel32()
        rec2 = native_audio.WaveInRecorder(enabled=False)
        rec2._apis = (winmm2, kernel32_2)

        first_res: list[bool] = []
        t = threading.Thread(target=lambda: first_res.append(rec2.start()), daemon=True)
        t.start()
        self.assertTrue(entered.wait(timeout=2.0))
        self.assertFalse(rec2.start(), "启动中并发调用 start() 必须返回 False 防止重入")
        release.set()
        t.join(timeout=2.0)
        self.assertEqual(winmm2.open_calls, 1)
        self.assertFalse(rec2._starting)

    def test_dead_constants_and_short_path_removed(self):
        for name in ("_WHDR_PREPARED", "_WAIT_TIMEOUT", "_INFINITE"):
            self.assertFalse(hasattr(native_audio, name), f"未清理死常量: {name}")
        self.assertFalse(hasattr(native, "_short_path"), "未清理旧 MCI 死函数 _short_path")
        for name in ("_DEFAULT_STICKER_ENGINE", "_load_sticker_catalog", "_pick_sticker_candidates", "_extract_sticker_choice"):
            self.assertFalse(hasattr(desktop_connection, name), f"未清理废弃表情包桩: {name}")
        for name in ("_record_spawn_failure_locked", "_reset_spawn_backoff_locked", "test_tts"):
            self.assertFalse(hasattr(voice_engine.VoiceManager, name), f"未清理 VoiceManager 死方法: {name}")


class RedirectBlockingAuditTests(unittest.TestCase):
    """P0-3：四条 HTTP 链路全线禁止跟随 3xx 重定向且不转发 Authorization、不读重定向 Body。"""

    def test_p0_3_all_four_http_clients_block_302_without_forwarding_auth(self):
        srv = _RedirectTestServer()
        self.addCleanup(srv.close)
        secret = "sk-redirect-secret-token-987654"

        # 1) api_http_sse: fetch_available_models + execute_chat_http_request
        ok_m, models, err_m = api_http_sse.fetch_available_models(f"{srv.base_url}/redirect", secret, timeout=3.0)
        self.assertFalse(ok_m)
        self.assertEqual(models, [])
        self.assertIn("302", err_m)

        chat_res = api_http_sse.execute_chat_http_request(
            endpoint=f"{srv.base_url}/redirect",
            api_key=secret,
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=32,
            is_o_series=False,
            want_stream=False,
            req_id=1,
            kind="chat",
            timeout=3.0,
        )
        self.assertFalse(chat_res.get("ok"))
        self.assertIn("302", chat_res.get("error", ""))

        # 2) voice_tts_http: check_local_tts_health + synthesize_local_tts + synthesize_api_tts
        ok_h, msg_h, _ = voice_tts_http.check_local_tts_health(srv.base_url, timeout=3.0)
        self.assertFalse(ok_h)
        self.assertIn("302", msg_h)

        with self.assertRaisesRegex(RuntimeError, "302"):
            voice_tts_http.synthesize_local_tts(srv.base_url, "早安", timeout=3.0)

        with self.assertRaisesRegex(RuntimeError, "302"):
            voice_tts_http.synthesize_api_tts(
                "openai",
                base_url=f"{srv.base_url}/redirect/speech",
                api_key=secret,
                text="早安",
                timeout=3.0,
            )

        # 3) asr_engine: transcribe_audio_wav + check_asr_connection
        wav = _make_wav_bytes()
        ok_asr, err_asr = asr_engine.transcribe_audio_wav(
            wav,
            url=f"{srv.base_url}/redirect",
            api_key=secret,
            timeout=3.0,
        )
        self.assertFalse(ok_asr)
        self.assertIn("302", err_asr)

        ok_chk, err_chk = asr_engine.check_asr_connection(
            mode="api",
            url=f"{srv.base_url}/redirect",
            api_key=secret,
            timeout=3.0,
        )
        self.assertFalse(ok_chk)
        self.assertIn("302", err_chk)

        # 4) weekly_letter: polish_letter_with_ai
        digest = weekly_letter.PeriodDigest(
            period_kind="week",
            period_key="2026-W49",
            start_day=date(2026, 11, 30),
            end_day=date(2026, 12, 6),
            companion_days=3,
        )
        with self.assertRaises(weekly_letter.WeeklyLetterAIError) as wl_ctx:
            weekly_letter.polish_letter_with_ai(
                digest,
                "离线信稿",
                {
                    "api_base_url": f"{srv.base_url}/redirect",
                    "api_key": secret,
                    "api_model": "gpt-4o-mini",
                },
                timeout=3.0,
            )
        self.assertIn("302", str(wl_ctx.exception))

        # 最关键断言：/redirect 收到请求，但 /target 收到 0 次请求（绝未跟随跳转也绝未转发 Authorization）
        self.assertGreaterEqual(len(srv.redirect_hits), 8)
        self.assertEqual(srv.target_hits, [], f"禁止跟随重定向，/target 不应收到任何请求: {srv.target_hits}")

    def test_p0_3_no_redirect_handler_never_reads_redirect_body(self):
        class _BoomFP:
            def read(self, *_a, **_kw):
                raise AssertionError("禁止读取 3xx 重定向响应体")

            def close(self):
                pass

        req = urllib.request.Request("https://api.example.com/v1/chat/completions")
        for mod in (api_http_sse, voice_tts_http, asr_engine, weekly_letter):
            handler = mod._NoRedirectHandler()
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                handler.http_error_302(req, _BoomFP(), 302, "Found", {"location": "http://evil.example.com/steal"})
            self.assertEqual(ctx.exception.code, 302)
            ctx.exception.close()


class ConcurrencyLifecycleAuditTests(unittest.TestCase):
    """P1-3 随机淡出收尾与缩锁 + P1-4 BeatMeter 会话隔离 + P1-5 TTS/ASR 子进程停服与 UNC 拦截。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_p1_3_ambient_random_crossfade_old_step4_does_not_kill_new_combo_and_locks_released(self):
        with tempfile.TemporaryDirectory(prefix="miku-audit-amb-") as tmp:
            root = Path(tmp)
            wav_data = _make_wav_bytes(0.1)
            for kind in ambient_sound.AMBIENT_TRACKS:
                p = ambient_sound._ambient_wav_path(root, kind)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(wav_data)

            ctrl = ambient_sound.AmbientSoundController(root, fade_steps=2, fade_step_delay=0.0)
            try:
                # 1) 验证 sync() / set_volume() 中所有 VoicePlayer I/O 均在锁外执行
                lock_observed_held: list[bool] = []

                class _LockProbePlayer:
                    def __init__(self, alias_prefix=""):
                        self.alias_prefix = alias_prefix
                        self.stopped = 0
                        self.volumes: list[int] = []
                        self.playing = False

                    def _check_not_holding_ctrl_lock(self):
                        acquired = [False]

                        def _probe():
                            got = ctrl._lock.acquire(blocking=False)
                            acquired[0] = got
                            if got:
                                ctrl._lock.release()

                        t = threading.Thread(target=_probe)
                        t.start()
                        t.join(timeout=1.0)
                        lock_observed_held.append(not acquired[0])

                    def play_async(self, path, volume, repeat=False, on_result=None):
                        self._check_not_holding_ctrl_lock()
                        self.playing = True
                        self.volumes.append(volume)
                        if on_result:
                            on_result(True, 1.0)
                        return True

                    def set_volume(self, volume):
                        self._check_not_holding_ctrl_lock()
                        self.volumes.append(volume)

                    def stop(self):
                        self._check_not_holding_ctrl_lock()
                        self.playing = False
                        self.stopped += 1

                    def close(self):
                        self.playing = False

                with patch.object(ambient_sound.native, "IS_WINDOWS", True), \
                     patch.object(ambient_sound.native, "VoicePlayer", side_effect=lambda alias_prefix="": _LockProbePlayer(alias_prefix)):
                    self.assertTrue(ctrl.sync(True, "mixer", 60, mix={"rain": 100, "wind": 50, "study": 0, "fireplace": 0, "night": 0}))
                    self.assertTrue(ctrl.set_volume(40))
                    self.assertFalse(ctrl.set_volume(0))
                    self.assertTrue(ctrl.sync(True, "rain", 50))
                    self.assertFalse(ctrl.sync(False, "off", 50))

                self.assertTrue(lock_observed_held, "应观测到播放器 I/O 调用")
                self.assertFalse(any(lock_observed_held), "sync()/set_volume() 调用 VoicePlayer I/O 时严禁持有 _lock")

                # 2) 验证旧淡出线程在 Step 4 临界区不会误杀新组合轨道
                with patch.object(ambient_sound.native, "IS_WINDOWS", True), \
                     patch.object(ambient_sound.native, "VoicePlayer", side_effect=lambda alias_prefix="": _LockProbePlayer(alias_prefix)):
                    ctrl.sync(True, "random", 60)
                    # 手动构造场景：rain 当前正在播放（属于新组合），旧 fade1 将 rain 视为 departing
                    rain_slot = ctrl._ensure_slot_locked("rain")
                    rain_slot.playing = True
                    rain_slot.current_vol = 48
                    rain_slot.target_vol = 48
                    wind_slot = ctrl._ensure_slot_locked("wind")
                    wind_slot.playing = True
                    wind_slot.current_vol = 30
                    wind_slot.target_vol = 30

                    old_cancel = threading.Event()
                    new_cancel = threading.Event()
                    # 模拟已被新一次 rotate_random 替换 self._fade_cancel（即使 old_cancel 尚未被 Step 3 捕获）
                    ctrl._fade_cancel = new_cancel
                    mode_gen = ctrl._request_gen
                    stops_before = rain_slot.player.stopped

                    ctrl._run_random_crossfade(
                        mode_gen=mode_gen,
                        old_levels={"rain": 48, "wind": 30},
                        new_combo={"wind": 80, "study": 60},
                        fade_cancel=old_cancel,
                    )
                    self.assertTrue(rain_slot.playing, "过期的旧 crossfade 线程绝不能误杀新组合中的 rain 轨道")
                    self.assertEqual(rain_slot.player.stopped, stops_before)
                    self.assertIs(ctrl._fade_cancel, new_cancel)
            finally:
                ctrl.close()

    def test_p1_4_beat_meter_old_thread_finally_does_not_clobber_new_session(self):
        meter = audio_beat_meter.WasapiLoopbackBeatMeter()
        old_ev = threading.Event()
        old_ev.set()
        new_ev = threading.Event()

        # 模拟新会话已经启动并处于活跃采集态
        with meter._lock:
            meter._stop_event = new_ev
            meter._running = True
            meter._available = True
            meter._level = 0.65
            meter._beat_pulse = 0.85
            meter._updated_at = time.monotonic()

        # 旧线程带着 old_ev 走完 _capture_loop（立即因 COM 失败或异常进入 finally）
        with patch.object(audio_beat_meter, "_ole32", SimpleNamespace(CoInitializeEx=lambda *_: -1)):
            meter._capture_loop(old_ev)

        self.assertTrue(meter.running, "旧线程 finally 绝不能把新会话 _running 清零")
        self.assertTrue(meter.available, "旧线程 finally 绝不能把新会话 _available 清零")
        lvl, pulse = meter.sample()
        self.assertAlmostEqual(lvl, 0.65, places=3)
        self.assertAlmostEqual(pulse, 0.85, places=3)

        # 而当前活跃线程本身退出时，应正常清零
        with patch.object(audio_beat_meter, "_ole32", SimpleNamespace(CoInitializeEx=lambda *_: -1)):
            meter._capture_loop(new_ev)
        self.assertFalse(meter.running)
        self.assertFalse(meter.available)
        self.assertEqual(meter.sample(), (None, 0.0))

    def test_p1_5_local_tts_stop_expected_gen_and_unc_device_path_rejection(self):
        # 1) expected_gen 不匹配时绝不错杀新服务
        with tempfile.TemporaryDirectory(prefix="miku-audit-tts-") as tmp:
            root = Path(tmp)
            store = SimpleNamespace(root=root, settings={"tts_mode": "local", "volume": 65})
            ctrl = SimpleNamespace(store=store, closing=False, args=SimpleNamespace(smoke_test=False))
            mgr = voice_engine.VoiceManager(ctrl, assets_dir=root / "assets")
            try:
                fake_proc = MagicMock()
                fake_proc.poll.return_value = None
                with mgr._local_service_lock:
                    mgr._service_gen = 5
                    mgr._local_proc = fake_proc
                    mgr._local_proc_url = "http://127.0.0.1:9880"

                # 过期停服请求（expected_gen=4）必须放弃停服
                voice_local_supervisor.stop_owned_local_service(mgr, expected_gen=4)
                self.assertIs(mgr._local_proc, fake_proc, "过期的 expected_gen 停服线程绝不能误杀新服务")
                fake_proc.terminate.assert_not_called()

                # 匹配 expected_gen=5 才执行停服
                with patch.object(voice_engine, "_try_shutdown_loopback_tts", return_value=False):
                    fake_proc.wait.side_effect = [voice_local_supervisor.subprocess.TimeoutExpired("cmd", 1.5), 0]
                    voice_local_supervisor.stop_owned_local_service(mgr, expected_gen=5)
                self.assertIsNone(mgr._local_proc)
                fake_proc.terminate.assert_called_once()
            finally:
                mgr.close()

        # 2) UNC / Windows 设备路径一律拒绝且不触发文件系统访问
        bad_paths = (
            r"\\evil-server\share\local_tts",
            "//evil-server/share/local_tts",
            r"\\?\C:\local_tts",
            r"\\.\pipe\local_tts",
        )
        for bad in bad_paths:
            self.assertIsNone(
                voice_local_supervisor._resolve_local_tts_launch(bad, app_dir=Path(tempfile.gettempdir()) / "nonexistent_app_dir"),
                f"TTS 启动目录应拒绝 UNC/设备路径: {bad}",
            )
            self.assertIsNone(asr_engine._resolve_local_asr_launch(bad), f"ASR 启动目录应拒绝 UNC/设备路径: {bad}")

            store = SimpleNamespace(root=Path(tempfile.gettempdir()), settings={"chat_backend": "auto", "bot_root": bad})
            br = desktop_connection.Bridge(store, offline=True)
            self.assertEqual(br._active_backend(), "api", f"bot_root 不应接受 UNC/设备路径: {bad}")
            self.assertFalse(br.start(), f"Bridge.start() 不应接受 UNC/设备路径: {bad}")

    def test_p1_5_asr_sync_local_service_and_port_change_restarts_old_process(self):
        with tempfile.TemporaryDirectory(prefix="miku-audit-asr-") as tmp:
            root = Path(tmp)
            asr_dir = root / "local_asr"
            asr_dir.mkdir()
            (asr_dir / "local_asr_server.py").write_text("# dummy\n", encoding="utf-8")

            settings = {
                "asr_mode": "local",
                "asr_local_url": "http://127.0.0.1:9881/v1/audio/transcriptions",
                "asr_local_service_dir": str(asr_dir),
            }
            ctrl = SimpleNamespace(store=SimpleNamespace(root=root, settings=settings))
            mgr = asr_engine.AsrManager(ctrl)
            try:
                # 1) 配置未变时不应停服；切离 local 时 sync_local_service 异步停掉旧进程
                old_proc_mode = MagicMock()
                old_proc_mode.poll.return_value = None
                with mgr._local_lock:
                    mgr._local_proc = old_proc_mode
                    mgr._local_proc_url = "http://127.0.0.1:9881/v1/audio/transcriptions"
                    mgr._local_proc_dir = asr_engine._normalize_service_dir_key(asr_dir)

                self.assertFalse(mgr.sync_local_service())
                old_proc_mode.terminate.assert_not_called()

                settings["asr_mode"] = "off"
                self.assertTrue(mgr.sync_local_service())
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and old_proc_mode.terminate.call_count == 0:
                    time.sleep(0.01)
                old_proc_mode.terminate.assert_called_once()
                self.assertIsNone(mgr._local_proc)

                # 2) 仍为 local 但切换端口时，sync_local_service 触发异步停服
                settings["asr_mode"] = "local"
                old_proc = MagicMock()
                old_proc.poll.return_value = None
                with mgr._local_lock:
                    mgr._local_proc = old_proc
                    mgr._local_proc_url = "http://127.0.0.1:9881/v1/audio/transcriptions"
                    mgr._local_proc_dir = asr_engine._normalize_service_dir_key(asr_dir)

                settings["asr_local_url"] = "http://127.0.0.1:9882/v1/audio/transcriptions"
                self.assertTrue(mgr.sync_local_service())
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and old_proc.terminate.call_count == 0:
                    time.sleep(0.01)
                old_proc.terminate.assert_called_once()
                self.assertIsNone(mgr._local_proc)

                # 3) _ensure_local_asr_service 在 URL 变更时先停旧再拉新，绝不误返“正在启动中…”
                stale_proc = MagicMock()
                stale_proc.poll.return_value = None
                new_proc = MagicMock()
                new_proc.poll.return_value = None
                with mgr._local_lock:
                    mgr._local_proc = stale_proc
                    mgr._local_proc_url = "http://127.0.0.1:9881/v1/audio/transcriptions"
                    mgr._local_proc_dir = asr_engine._normalize_service_dir_key(asr_dir)

                health_seq = iter([(False, "offline"), (True, "已连通本机离线 ASR 服务")])
                with patch.object(asr_engine, "check_asr_connection", side_effect=lambda **_kw: next(health_seq)), \
                     patch.object(asr_engine.subprocess, "Popen", return_value=new_proc) as mock_popen:
                    ok, msg = mgr._ensure_local_asr_service("http://127.0.0.1:9882/v1/audio/transcriptions", str(asr_dir))
                self.assertTrue(ok, msg)
                self.assertNotIn("正在启动中", msg)
                stale_proc.terminate.assert_called_once()
                mock_popen.assert_called_once()
                self.assertIs(mgr._local_proc, new_proc)
                self.assertEqual(mgr._local_proc_url, "http://127.0.0.1:9882/v1/audio/transcriptions")
            finally:
                mgr.close()


class SecurityValidationBoundedAndDesensitizationTests(unittest.TestCase):
    """P1-7 安全校验 + P1-8 有界读取 + P1-9 中文脱敏修复 + 本地翻唱避让。"""

    def test_p1_7_tts_asr_and_dot_local_security_guards(self):
        # 1) 127.0.0.1@evil.com 不得被误判为回环
        self.assertTrue(voice_tts_http.normalize_api_tts_url("openai", "127.0.0.1@evil.com").startswith("https://"))
        self.assertIsNone(voice_tts_http._parse_loopback_host_port("127.0.0.1@evil.com"))
        self.assertTrue(asr_engine.normalize_asr_url("127.0.0.1@evil.com", mode="api").startswith("https://"))
        self.assertIsNone(asr_engine._parse_loopback_host_port("127.0.0.1@evil.com"))

        # 2) voice_tts_http: 拦截 dpapi: / 公网明文 http:// / 非回环 local URL
        with patch.object(voice_tts_http, "_urlopen_local_aware", side_effect=AssertionError("安全拦截不应发起请求")):
            with self.assertRaisesRegex(ValueError, "加密 API Key"):
                voice_tts_http.synthesize_api_tts("fish", api_key="dpapi:ZmFrZWNpcGhlcg==", voice="ref1", text="hi")
            with self.assertRaisesRegex(ValueError, "https://"):
                voice_tts_http.synthesize_api_tts("openai", base_url="http://api.example.com/v1", api_key="sk-test", text="hi")
            with self.assertRaisesRegex(ValueError, "https://"):
                voice_tts_http.synthesize_api_tts("openai", base_url="http://127.0.0.1@evil.com/v1", api_key="sk-test", text="hi")
            ok_h, msg_h, _ = voice_tts_http.check_local_tts_health("https://evil.example.com")
            self.assertFalse(ok_h)
            self.assertIn("回环", msg_h)
            with self.assertRaisesRegex(ValueError, "回环"):
                voice_tts_http.synthesize_local_tts("https://evil.example.com", "外泄文本")

        # 3) asr_engine: 拦截 dpapi: / 公网明文 http:// / 非回环 local URL
        wav = _make_wav_bytes()
        with patch.object(asr_engine, "_urlopen_local_aware", side_effect=AssertionError("安全拦截不应发起请求")):
            ok1, err1 = asr_engine.transcribe_audio_wav(wav, url="https://api.example.com/v1/audio/transcriptions", api_key="dpapi:ZmFrZQ==")
            self.assertFalse(ok1)
            self.assertIn("加密密钥", err1)
            ok2, err2 = asr_engine.transcribe_audio_wav(wav, url="http://api.example.com/v1/audio/transcriptions", api_key="sk-test")
            self.assertFalse(ok2)
            self.assertIn("https://", err2)
            ok3, err3 = asr_engine.transcribe_audio_wav(wav, url="http://127.0.0.1@evil.com/v1/audio/transcriptions", api_key="sk-test")
            self.assertFalse(ok3)
            self.assertIn("https://", err3)
            ok4, err4 = asr_engine.transcribe_audio_wav(wav, url="https://evil.example.com/v1/audio/transcriptions", mode="local")
            self.assertFalse(ok4)
            self.assertIn("回环", err4)
            ok5, err5 = asr_engine.check_asr_connection(mode="local", url="https://evil.example.com")
            self.assertFalse(ok5)
            self.assertIn("回环", err5)
            ok6, err6 = asr_engine.check_asr_connection(mode="api", url="http://api.example.com/v1", api_key="sk-test")
            self.assertFalse(ok6)
            self.assertIn("https://", err6)

        # 4) .local 局域网主机：允许免代理且无 Key，但禁止明文 http:// 发送非空 API Key
        self.assertTrue(api_protocol._is_local_url("http://ollama.local:11434/v1"))
        self.assertFalse(api_protocol._is_loopback_url("http://ollama.local:11434/v1"))
        _, err_dot_local_key = api_protocol.validate_api_config("http://ollama.local:11434/v1", "sk-secret", "qwen2.5")
        self.assertIsNotNone(err_dot_local_key)
        self.assertIn("https://", err_dot_local_key)
        ep_dot_local_nokey, err_dot_local_nokey = api_protocol.validate_api_config("http://ollama.local:11434/v1", "", "qwen2.5")
        self.assertIsNone(err_dot_local_nokey)
        self.assertTrue(ep_dot_local_nokey.startswith("http://ollama.local:11434"))
        _, err_loopback_key = api_protocol.validate_api_config("http://127.0.0.1:11434/v1", "sk-local", "qwen2.5")
        self.assertIsNone(err_loopback_key)

        ok_m, _, err_m = api_http_sse.fetch_available_models("http://ollama.local:11434/v1", "sk-secret")
        self.assertFalse(ok_m)
        self.assertIn("https://", err_m)

        digest = weekly_letter.PeriodDigest("week", "2026-W49", date(2026, 11, 30), date(2026, 12, 6), companion_days=1)
        with self.assertRaisesRegex(weekly_letter.WeeklyLetterAIError, "https://"):
            weekly_letter.polish_letter_with_ai(
                digest,
                "离线草稿",
                {"api_base_url": "http://ollama.local:11434/v1", "api_key": "sk-secret", "api_model": "qwen2.5"},
            )

    def test_p1_8_voice_tts_http_bounded_read_blocks_oversized_responses(self):
        class _HugeStream:
            def __init__(self, total_bytes: int, status: int = 200):
                self.remaining = total_bytes
                self.status = status
                self.headers = {}
                self.bytes_read = 0

            def read(self, n: int = -1) -> bytes:
                if self.remaining <= 0:
                    return b""
                take = self.remaining if n < 0 else min(self.remaining, n)
                self.remaining -= take
                self.bytes_read += take
                return b"x" * take

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        # 1) /health > 2MB 立即中止
        huge_json = _HugeStream(voice_tts_http._MAX_TTS_JSON_BYTES + 128 * 1024)
        with patch.object(voice_tts_http, "_urlopen_local_aware", return_value=huge_json):
            ok, msg, _ = voice_tts_http.check_local_tts_health("http://127.0.0.1:9880")
        self.assertFalse(ok)
        self.assertIn("上限", msg)
        self.assertLess(huge_json.bytes_read, voice_tts_http._MAX_TTS_JSON_BYTES + 128 * 1024)

        # 2) TTS 音频 > 上限（使用 patch 调小常量验证不消耗大量内存）
        with patch.object(voice_tts_http, "_MAX_TTS_AUDIO_BYTES", 4096):
            huge_audio = _HugeStream(1024 * 1024)
            with patch.object(voice_tts_http, "_urlopen_local_aware", return_value=huge_audio):
                with self.assertRaisesRegex(RuntimeError, "上限"):
                    voice_tts_http.synthesize_local_tts("http://127.0.0.1:9880", "测试")
            self.assertLessEqual(huge_audio.bytes_read, 4096 + 65536)

        # 3) HTTPError 错误体读取严格上限 16KB
        huge_err_fp = _HugeStream(512 * 1024)
        http_err = urllib.error.HTTPError("http://127.0.0.1:9880/tts", 500, "Err", {}, huge_err_fp)
        with patch.object(voice_tts_http, "_urlopen_local_aware", side_effect=http_err):
            with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
                voice_tts_http.synthesize_local_tts("http://127.0.0.1:9880", "测试")
        self.assertLessEqual(huge_err_fp.bytes_read, voice_tts_http._MAX_TTS_ERROR_BYTES + 65536)

    def test_p1_9_chinese_adjacent_desensitization_and_local_cover_ducking(self):
        jwt_tok = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
        cases = [
            ("我的密钥sk-1234567890abcdef在桌面上", "sk-1234567890abcdef"),
            ("密码是Bearer secret_xxx哦", "secret_xxx"),
            ("令牌dpapi:AQAAANCMnd8BFdERjHoAwECl在后面", "AQAAANCMnd8BFdERjHoAwECl"),
            ("联系电话13812345678请回电", "13812345678"),
            ("身份证号11010119900101123X已核验", "11010119900101123X"),
            ("内网主机192.168.1.42超时", "192.168.1.42"),
            (f"会话令牌{jwt_tok}已过期", jwt_tok),
            (r"路径在C:\Users\Zhang San\机密文档，勿外传", "机密文档"),
            ("路径在C:/Users/Alice/doc，勿外传", "Users/Alice/doc"),
            ("今天SecretUserName整理了笔记", "SecretUserName"),
        ]
        with patch.dict(os.environ, {"USERNAME": "SecretUserName"}):
            for raw, secret in cases:
                stripped = weekly_letter._strip_sensitive_fragments(raw)
                self.assertNotIn(secret, stripped, f"_strip_sensitive_fragments 漏脱: {raw!r} -> {stripped!r}")
                redacted = weekly_letter._sanitize_error_message(raw)
                self.assertNotIn(secret, redacted, f"_sanitize_error_message 漏脱: {raw!r} -> {redacted!r}")

        # asr_engine._sanitize_error 中文紧邻脱敏
        asr_cleaned = asr_engine._sanitize_error("接口失败sk-1234567890abcdef在前面且dpapi:AQAAANCMnd8BFdERjHoAwECl在后面")
        self.assertNotIn("1234567890abcdef", asr_cleaned)
        self.assertNotIn("AQAAANCMnd8BFdERjHoAwECl", asr_cleaned)

        # voice_text_and_pack._sanitize_error 补齐 sk- / AIza / dpapi: 脱敏
        vt_cleaned = voice_text_and_pack._sanitize_error(
            "失败sk-1234567890abcdef与AIzaSyD1234567890abcdefghijk及dpapi:AQAAANCMnd8BFdERjHoAwECl"
        )
        self.assertNotIn("1234567890abcdef", vt_cleaned)
        self.assertNotIn("AIzaSyD1234567890abcdefghijk", vt_cleaned)
        self.assertNotIn("AQAAANCMnd8BFdERjHoAwECl", vt_cleaned)

        # play_controller_voice 播报前温和避让本地翻唱
        stop_cover_calls: list[dict] = []
        fake_music = SimpleNamespace(
            is_local_cover_playing=lambda: True,
            stop_local_cover=lambda *, keep_paused=False: stop_cover_calls.append({"keep_paused": keep_paused}),
        )
        fake_player = SimpleNamespace(
            play=lambda _p, _v: True,
            duration_seconds=lambda: 1.5,
        )
        fake_ctrl = SimpleNamespace(
            active_mode="normal",
            closing=False,
            store=SimpleNamespace(settings={"volume": 70}),
            music=fake_music,
            player=fake_player,
            voice_until=0.0,
            panel=SimpleNamespace(status=SimpleNamespace(setText=lambda _s: None)),
        )
        dur = voice_text_and_pack.play_controller_voice(fake_ctrl, "dummy.wav")
        self.assertGreater(dur, 0.0)
        self.assertEqual(stop_cover_calls, [{"keep_paused": True}])


if __name__ == "__main__":
    unittest.main()

"""R2-Wave 1A 并发、流式协议、管道与原生音频稳定性回归测试。"""
from __future__ import annotations

import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QByteArray, QBuffer, QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import ambient_sound
from ambient_sound import AmbientSoundController, _synthesize_samples, ensure_ambient_wav
import desktop_connection
from desktop_connection import Bridge, _read_sse_stream
import native
import pajama_skin
from pajama_skin import PajamaSkinRenderer
import qq_music_controls
from qq_music_controls import QQMusicControls
import qq_music_monitor
from qq_music_monitor import (
    QQMusicMonitor,
    _CoreAudioPeakSampler,
    _PIPE_BUF_MAX_BYTES,
    _PipeProcess,
    _S_OK,
    process_names_from_app_id,
)
from settings_store import Store


class _ChunkedReader:
    """按精确切片返回字节块的模拟响应对象，用于测试跨块 UTF-8、BOM 与超长单行。"""

    def __init__(self, chunks: list[bytes]):
        self._chunks = list(chunks)
        self._idx = 0

    def read(self, _n: int = -1) -> bytes:
        if self._idx >= len(self._chunks):
            return b""
        data = self._chunks[self._idx]
        self._idx += 1
        return data


class _RawHttpTestServer:
    """可输出任意原始字节（含 BOM、无 Content-Type、心跳帧等）的本地 HTTP 测试服务。"""

    def __init__(self):
        self.headers_to_send: list[tuple[str, str]] = []
        self.body_chunks: list[bytes] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    self.rfile.read(length)
                self.send_response(200)
                for k, v in parent.headers_to_send:
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                for chunk in list(parent.body_chunks):
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    time.sleep(0.005)

            def log_message(self, format, *args):
                return

        return Handler


class SseProtocolAndWorkerEmitTests(unittest.TestCase):
    """验证 SSE 增量 UTF-8、>64KB 单行、BOM 剥离、非 JSON 心跳免疫、回缩 delta 与 _worker 安全 emit。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_sse_multibyte_utf8_split_across_chunks_and_over_64kb_single_line(self):
        # 构造一条 >80KB 的纯中文单行 SSE JSON（约 30000 个汉字，UTF-8 > 90KB），并故意按非 3 的倍数（如 7 字节和 4097 字节）劈碎
        long_cn = "初音未来世界第一公主殿下♪🌸" * 2400  # ~33600 字符，UTF-8 约 100KB
        self.assertGreater(len(long_cn.encode("utf-8")), 80_000)

        frame = json.dumps(
            {"model": "miku-large", "choices": [{"delta": {"content": long_cn}}]},
            ensure_ascii=False,
        )
        raw = b"\xef\xbb\xbf" + f"data: {frame}\n\ndata: [DONE]\n\n".encode("utf-8")

        # 刻意把 UTF-8 BOM (3B) 劈成 2+1，并把中文字符按 4097B/13B 交错切碎
        chunks = [raw[:2], raw[2:9], raw[9:22]]
        pos = 22
        step = 4097
        while pos < len(raw):
            chunks.append(raw[pos : pos + step])
            pos += step

        deltas: list[tuple[str, str]] = []
        text, model = _read_sse_stream(
            _ChunkedReader(chunks),
            on_visible_delta=lambda d, full: deltas.append((d, full)),
        )
        self.assertEqual(model, "miku-large")
        self.assertEqual(text, long_cn)
        self.assertNotIn("\ufffd", text, "跨 chunk 切分多字节 UTF-8 不应产生替换字符")
        self.assertEqual(len(deltas), 1)
        self.assertEqual(deltas[0][0], long_cn)

    def test_sse_ignores_non_json_heartbeats_but_errors_on_truncated_json_without_content(self):
        # 1) 首帧与正文间穿插 ping / [KEEPALIVE] / 已有内容后的坏心跳均应安全忽略，绝不砸毁正文
        stream_bytes = (
            b"data: ping\n\n"
            b"data: [KEEPALIVE]\n\n"
            + ("data: " + json.dumps({"model": "hb-m", "choices": [{"delta": {"content": "前半句"}}]}, ensure_ascii=False) + "\n\n").encode("utf-8")
            + b"data: ping\n\n"
            + b"data: [KEEPALIVE]\n\n"
            + b'data: {"broken_heartbeat": true\n\n'
            + ("data: " + json.dumps({"choices": [{"delta": {"content": "后半句♪"}}]}, ensure_ascii=False) + "\n\n").encode("utf-8")
            + b"data: [DONE]\n\n"
        )
        text, model = _read_sse_stream(io.BytesIO(stream_bytes))
        self.assertEqual(model, "hb-m")
        self.assertEqual(text, "前半句后半句♪")

        # 2) 首帧即截断坏 JSON（整场无有效正文）必须仍抛 ValueError
        bad_stream = io.BytesIO(b'data: {"choices":[{"delta":{"content":"broken\n\n')
        with self.assertRaises(ValueError):
            _read_sse_stream(bad_stream)

    def test_sse_shrink_on_trailing_miku_tag_emits_empty_delta_not_full_text(self):
        # chunk1 输出带换行的正文，chunk2 输出 '<' 触发 _visible_stream_text 剥离尾部换行导致 vis 缩短
        pieces = [
            "太好啦！\n",
            "<",
            "miku_gesture>hop</miku_gesture>",
        ]
        raw = b"".join(
            ("data: " + json.dumps({"choices": [{"delta": {"content": p}}]}, ensure_ascii=False) + "\n\n").encode("utf-8")
            for p in pieces
        ) + b"data: [DONE]\n\n"

        events: list[tuple[str, str]] = []
        text, _ = _read_sse_stream(
            io.BytesIO(raw),
            on_visible_delta=lambda d, full: events.append((d, full)),
        )
        self.assertEqual(text, "太好啦！\n<miku_gesture>hop</miku_gesture>")
        # 第一次: delta="太好啦！\n", text="太好啦！\n"
        # 第二次回缩: delta=""（绝不能再塞入 "太好啦！"）, text="太好啦！"
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0], ("太好啦！\n", "太好啦！\n"))
        self.assertEqual(events[1], ("", "太好啦！"))
        # 验证双参消费者按 delta 拼接不会重复全文
        concat_delta = "".join(d for d, _ in events).strip()
        self.assertEqual(concat_delta, "太好啦！")

    def test_bridge_auto_detects_bom_sse_without_content_type(self):
        srv = _RawHttpTestServer()
        self.addCleanup(srv.close)
        # 无 Content-Type（或 text/plain）且以被劈开的 UTF-8 BOM 开头
        f1 = ("data: " + json.dumps({"model": "bom-m", "choices": [{"delta": {"content": "带BOM也"}}]}, ensure_ascii=False) + "\n\n").encode("utf-8")
        f2 = ("data: " + json.dumps({"choices": [{"delta": {"content": "正常流式♪"}}]}, ensure_ascii=False) + "\n\n").encode("utf-8")
        srv.headers_to_send = [("Content-Type", "text/plain; charset=utf-8")]
        srv.body_chunks = [b"\xef\xbb", b"\xbf" + f1, b"data: ping\n\n", f2, b"data: [DONE]\n\n"]

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "data")
            store.settings.update(
                chat_backend="api",
                api_base_url=srv.base_url,
                api_key="sk-test",
                api_model="bom-m",
                api_stream=True,
            )
            bridge = Bridge(store, offline=False)
            self.addCleanup(bridge.stop)

            got = []
            deltas = []
            loop = QEventLoop()
            bridge.result.connect(lambda r: (got.append(r), loop.quit()))
            bridge.stream_delta.connect(deltas.append)
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            timer.start(5000)
            self.assertTrue(bridge.send("chat", "测BOM"))
            loop.exec()
            timer.stop()

            self.assertEqual(len(got), 1)
            self.assertTrue(got[0]["ok"], msg=f"BOM SSE 自动探测失败: {got[0]}")
            self.assertEqual(got[0]["text"], "带BOM也正常流式♪")
            self.assertGreaterEqual(len(deltas), 1)

    def test_worker_safe_emit_handles_runtime_error_without_double_emit_or_thread_crash(self):
        srv = _RawHttpTestServer()
        self.addCleanup(srv.close)
        payload = json.dumps(
            {"model": "m", "choices": [{"message": {"role": "assistant", "content": "你好"}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        srv.headers_to_send = [("Content-Type", "application/json"), ("Content-Length", str(len(payload)))]
        srv.body_chunks = [payload]

        unhandled: list[BaseException] = []
        orig_hook = threading.excepthook

        def _capture_hook(args):
            unhandled.append(args.exc_value)

        threading.excepthook = _capture_hook
        try:
            with tempfile.TemporaryDirectory() as tmp:
                store = Store(Path(tmp) / "data")
                store.settings.update(
                    chat_backend="api",
                    api_base_url=srv.base_url,
                    api_key="sk-test",
                    api_model="m",
                    api_stream=False,
                )
                bridge = Bridge(store, offline=False)
                self.addCleanup(bridge.stop)

                emit_calls = [0]
                done_ev = threading.Event()

                class _DeadSignal:
                    def emit(self, *_a, **_kw):
                        emit_calls[0] += 1
                        done_ev.set()
                        raise RuntimeError("Signal source has been deleted")

                bridge._api_finished = _DeadSignal()
                self.assertTrue(bridge.send("chat", "对象销毁瞬间测试"))
                self.assertTrue(done_ev.wait(timeout=3.0))
                time.sleep(0.1)

                # 仅尝试 emit 一次，绝不落入 except Exception 二次 emit，也无未捕获线程异常
                self.assertEqual(emit_calls[0], 1, f"对象销毁时不应二次 emit，实际次数={emit_calls[0]}")
                self.assertEqual(unhandled, [], f"后台线程抛出了未捕获异常: {unhandled}")
        finally:
            threading.excepthook = orig_hook


class PipeProcessAndWasapiConcurrencyTests(unittest.TestCase):
    """验证 _PipeProcess 并发写/关零 ValueError、缓冲上限、WASAPI 独立 stop_event、HRESULT 检查与 AUMID 正则。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_pipe_process_concurrent_write_close_kill_never_raises_value_error(self):
        # 反复拉起单层 Python 子进程（避开 venv stub 派生孙进程继承管道句柄），多路并发 write / closeWriteChannel / kill
        py_exe = getattr(sys, "_base_executable", sys.executable)
        script = "import sys\nfor line in sys.stdin:\n  if line.strip() == 'quit': break\n  sys.stdout.write('ok\\n'); sys.stdout.flush()\n"
        errors: list[BaseException] = []

        for _ in range(5):
            proc = _PipeProcess()
            proc.start(py_exe, ["-u", "-B", "-c", script])
            time.sleep(0.03)

            def _writer():
                try:
                    for i in range(40):
                        proc.write(f"msg {i}\n".encode("ascii"))
                except Exception as exc:
                    errors.append(exc)

            def _closer():
                try:
                    time.sleep(0.01)
                    proc.closeWriteChannel()
                except Exception as exc:
                    errors.append(exc)

            def _killer():
                try:
                    time.sleep(0.015)
                    proc.kill()
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=_writer),
                threading.Thread(target=_writer),
                threading.Thread(target=_closer),
                threading.Thread(target=_killer),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3.0)
            self.assertTrue(proc.waitForFinished(2000))
            # 退出后再次写入/关闭也必须安全返回 -1 / 无异常
            self.assertEqual(proc.write(b"after\n"), -1)
            proc.closeWriteChannel()

        self.assertEqual(errors, [], f"_PipeProcess 并发写/关出现未捕获异常: {errors}")

    def test_pipe_process_buffer_bounded_under_flood_output(self):
        # 子进程持续输出 2.2 MB 数据，主线程不读取，验证 _buf 严格受 _PIPE_BUF_MAX_BYTES (1 MB) 保护且保留尾部完整行
        flood_script = (
            "import sys\n"
            "line = ('X' * 1020 + '\\n').encode('ascii')\n"
            "for i in range(2300):\n"
            "    sys.stdout.buffer.write(line)\n"
            "sys.stdout.buffer.write(b'TAIL_MARKER_END\\n')\n"
            "sys.stdout.buffer.flush()\n"
        )
        proc = _PipeProcess()
        proc.start(sys.executable, ["-u", "-B", "-c", flood_script])
        self.assertTrue(proc.waitForFinished(5000))
        with proc._lock:
            buf_len = len(proc._buf)
        self.assertLessEqual(buf_len, _PIPE_BUF_MAX_BYTES, f"缓冲超上限: {buf_len}")
        lines = []
        while proc.canReadLine():
            lines.append(proc.readLine())
        self.assertTrue(lines, "裁剪后应仍保留最新完整行")
        self.assertEqual(lines[-1].strip(), b"TAIL_MARKER_END")

    def test_controls_stdin_closed_value_error_handled_safely(self):
        controls = QQMusicControls(source_mode="all")
        self.addCleanup(controls.close)

        class _ClosedStdin:
            def write(self, _data):
                raise ValueError("write to closed file")

            def flush(self):
                raise ValueError("flush of closed file")

            def close(self):
                raise ValueError("already closed")

        class _FakeProc:
            stdin = _ClosedStdin()

            def poll(self):
                return None

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0

        controls._process = _FakeProc()
        # 切换音乐来源遇到已关闭 stdin 抛 ValueError 时应优雅退休而不崩溃
        self.assertEqual(controls.set_music_source("qq"), "qq")
        self.assertIsNone(controls._process)

    @unittest.skipUnless(os.name == "nt", "Windows WASAPI 峰值线程独立 stop_event 测试")
    def test_wasapi_peak_thread_independent_stop_event_never_revives(self):
        first_entered = threading.Event()
        release_first = threading.Event()
        second_entered = threading.Event()
        call_threads: list[int] = []
        call_lock = threading.Lock()
        first_tid_box: list[int] = []

        class _FakeSampler:
            def read(self, _app, _mode):
                tid = threading.get_ident()
                with call_lock:
                    call_threads.append(tid)
                    if not first_tid_box:
                        first_tid_box.append(tid)
                if tid == first_tid_box[0]:
                    first_entered.set()
                    # 刻意阻塞超过 stop() 的 0.3s join 超时，模拟慢 COM 调用
                    release_first.wait(timeout=3.0)
                    return 0.5
                second_entered.set()
                return 0.6

            def clear(self):
                pass

        mon = QQMusicMonitor(source_mode="all")
        self.addCleanup(mon.stop)
        with patch.object(qq_music_monitor, "_CoreAudioPeakSampler", _FakeSampler), \
                patch.object(mon, "_launch", lambda: None):
            mon.start()
            mon._set_state("playing", qq_music_monitor.TrackInfo("song", 1.0, 100.0, 1.0, time.monotonic(), "QQMusic.exe"))
            self.assertTrue(first_entered.wait(timeout=2.0))
            old_thread = mon._peak_thread
            old_stop = mon._peak_stop
            self.assertIsNotNone(old_thread)
            self.assertIsNotNone(old_stop)

            # stop() 时旧线程仍在阻塞，join(0.3) 超时返回；立即再次 start() 启动新线程
            mon.stop()
            self.assertTrue(old_stop.is_set())
            self.assertTrue(old_thread.is_alive())

            mon.start()
            mon._set_state("playing", qq_music_monitor.TrackInfo("song2", 1.0, 100.0, 1.0, time.monotonic(), "QQMusic.exe"))
            new_thread = mon._peak_thread
            new_stop = mon._peak_stop
            self.assertIsNot(new_thread, old_thread)
            self.assertIsNot(new_stop, old_stop)
            self.assertFalse(new_stop.is_set())
            self.assertTrue(old_stop.is_set(), "新线程启动绝不能重置旧线程的 stop_event")
            self.assertTrue(second_entered.wait(timeout=2.0))

            # 放行旧线程：旧线程必须识别自己的 stop_event 立刻退出，绝不复活
            release_first.set()
            old_thread.join(timeout=2.0)
            self.assertFalse(old_thread.is_alive(), "旧 WASAPI 采样线程发生复活泄漏！")
            self.assertTrue(new_thread.is_alive(), "新 WASAPI 采样线程应正常继续运行")
            # 校验 64 位毫秒时间戳 _peak_sampled 信号能正常派发到 _on_native_peak 且无 OverflowError
            self.app.processEvents()
            self.assertIsNotNone(mon.sound_level(), "_peak_sampled 信号应成功更新 sound_level")
            mon.stop()
            new_thread.join(timeout=2.0)
            self.assertFalse(new_thread.is_alive())

    @unittest.skipUnless(os.name == "nt", "Windows WASAPI HRESULT 检查测试")
    def test_core_audio_peak_sampler_checks_getmute_and_getmastervolume_hresult(self):
        E_FAIL = -2147467259

        def run_case(*, mute_hr=_S_OK, vol_hr=_S_OK, peak_hr=_S_OK, muted_val=0, vol_val=0.8, peak_val=0.45):
            sampler = _CoreAudioPeakSampler()
            fake_session = ctypes.c_void_p(0x1001)
            fake_c2 = ctypes.c_void_p(0x2001)
            fake_fader = ctypes.c_void_p(0x3001)
            fake_meter = ctypes.c_void_p(0x4001)
            sampler._sessions = [fake_session]
            sampler._target_key = ("QQMusic.exe", "qq")
            sampler._next_scan = time.monotonic() + 10.0

            def fake_query(ptr, iid):
                if iid is qq_music_monitor._IID_IAudioSessionControl2:
                    return fake_c2
                if iid is qq_music_monitor._IID_ISimpleAudioVolume:
                    return fake_fader
                if iid is qq_music_monitor._IID_IAudioMeterInformation:
                    return fake_meter
                return None

            def fake_method(ptr, index, *_args):
                if ptr is fake_c2 and index == 3:
                    def _get_state(_p, out_st):
                        out_st._obj.value = 1  # AudioSessionStateActive
                        return _S_OK
                    return _get_state
                if ptr is fake_fader and index == 6:
                    def _get_mute(_p, out_muted):
                        if mute_hr == _S_OK:
                            out_muted._obj.value = muted_val
                        return mute_hr
                    return _get_mute
                if ptr is fake_fader and index == 4:
                    def _get_vol(_p, out_vol):
                        if vol_hr == _S_OK:
                            out_vol._obj.value = vol_val
                        return vol_hr
                    return _get_vol
                if ptr is fake_meter and index == 3:
                    def _get_peak(_p, out_peak):
                        if peak_hr == _S_OK:
                            out_peak._obj.value = peak_val
                        return peak_hr
                    return _get_peak
                raise AssertionError(f"unexpected COM call: ptr={ptr}, index={index}")

            with patch.object(qq_music_monitor, "_com_query", side_effect=fake_query), \
                    patch.object(qq_music_monitor, "_com_method", side_effect=fake_method), \
                    patch.object(qq_music_monitor, "_com_release", lambda _p: None):
                val = sampler.read("QQMusic.exe", "qq")
            return val, sampler._next_scan

        # 1) 正常全部 S_OK 返回真实峰值，不触发重扫
        val_ok, next_ok = run_case()
        self.assertIsNotNone(val_ok)
        self.assertAlmostEqual(val_ok, 0.45, places=4)
        self.assertGreater(next_ok, 0.0)

        # 2) GetMasterVolume 返回 E_FAIL：不能误判为 0.0 静音，必须返回 None 且 _next_scan 置 0.0 触发重扫
        val_vol_fail, next_vol_fail = run_case(vol_hr=E_FAIL)
        self.assertIsNone(val_vol_fail, "GetMasterVolume 失败不应误判成静音 0.0")
        self.assertEqual(next_vol_fail, 0.0, "GetMasterVolume 失败应立即置 _next_scan=0.0 触发重扫")

        # 3) GetMute 返回 E_FAIL：同样返回 None 且 _next_scan 置 0.0
        val_mute_fail, next_mute_fail = run_case(mute_hr=E_FAIL)
        self.assertIsNone(val_mute_fail, "GetMute 失败不应返回误判值")
        self.assertEqual(next_mute_fail, 0.0, "GetMute 失败应立即置 _next_scan=0.0 触发重扫")

    def test_aumid_regex_matches_dotted_qqmusic_and_excludes_qqmusicmonitor(self):
        # Python 侧
        self.assertIn("qqmusic", process_names_from_app_id("Tencent.QQMusic.Desktop", "all"))
        self.assertIn("qqmusic", process_names_from_app_id("Tencent.QQMusic.Desktop", "qq"))
        self.assertNotIn("qqmusic", process_names_from_app_id(r"C:\Tools\QQMusicMonitor.exe", "all"))

        # PowerShell 侧（watch_qq_music.ps1 与 control_qq_music.ps1 双向校验）
        if os.name == "nt":
            shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            ps = r"""
$ErrorActionPreference = 'Stop'
foreach ($scriptName in @('watch_qq_music.ps1', 'control_qq_music.ps1')) {
    $tokens = $null
    $errors = $null
    $tree = [Management.Automation.Language.Parser]::ParseFile($scriptName, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw "parse error in $scriptName" }
    foreach ($fnName in @('Test-QQMusicAppId', 'Get-MediaAppPriority')) {
        $fn = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $fnName }, $true)
        if ($null -eq $fn) { throw "missing $fnName in $scriptName" }
        . ([scriptblock]::Create($fn.Extent.Text))
    }
    if (-not (Test-QQMusicAppId 'Tencent.QQMusic.Desktop')) {
        throw "$scriptName failed Test-QQMusicAppId for Tencent.QQMusic.Desktop"
    }
    if ((Get-MediaAppPriority 'Tencent.QQMusic.Desktop') -ne 30) {
        throw "$scriptName wrong priority for Tencent.QQMusic.Desktop"
    }
    if (Test-QQMusicAppId 'C:\Tools\QQMusicMonitor.exe') {
        throw "$scriptName falsely matched QQMusicMonitor.exe"
    }
}
"""
            proc = subprocess.run(
                [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps],
                cwd=str(ROOT / "tools"),
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))


class AmbientSoundCloseRaceTests(unittest.TestCase):
    """验证 ambient_sound.py 的 close() 中止合成不写已删目录与局部变量 player.stop() 回滚。"""

    def test_synthesize_samples_aborts_early_when_cancel_event_set(self):
        cancel = threading.Event()
        cancel.set()
        for kind in ("rain", "wind", "study"):
            self.assertIsNone(_synthesize_samples(kind, cancel_event=cancel))

    def test_close_aborts_synthesis_and_never_writes_deleted_directory(self):
        tmp_dir = Path(tempfile.mkdtemp(prefix="miku-ambient-close-"))
        synth_entered = threading.Event()
        cancel_seen = threading.Event()

        def slow_cancellable_synth(kind, cancel_event=None):
            synth_entered.set()
            # 模拟真实循环中检查 cancel_event
            if cancel_event is not None and cancel_event.wait(timeout=3.0):
                cancel_seen.set()
                return None
            return _synthesize_samples(kind, cancel_event=cancel_event)

        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(ambient_sound, "_synthesize_samples", side_effect=slow_cancellable_synth):
            ctrl = AmbientSoundController(tmp_dir)
            self.assertTrue(ctrl.sync(True, "rain", 50))
            self.assertTrue(synth_entered.wait(timeout=2.0))

            # 调用 close() 应立刻触发 cancel_event 并等待后台线程收敛
            ctrl.close()
            self.assertTrue(cancel_seen.is_set(), "close() 必须触发后台合成的 cancel_event")
            self.assertTrue(ctrl.wait_idle(timeout=1.0))

            # 删除临时目录后不会再有任何后台线程往已删目录建子目录或写文件
            shutil.rmtree(tmp_dir)
            time.sleep(0.1)
            self.assertFalse(tmp_dir.exists(), "close() 后已删目录不应被后台线程重新创建")

    def test_start_playback_rollback_uses_local_player_when_close_clears_self_player(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 预先准备好 WAV，直接进入 _start_playback 路径
            wav_path = ensure_ambient_wav(Path(tmp), "study")
            self.assertIsNotNone(wav_path)

            ctrl_box: list[AmbientSoundController] = []

            class _RacingVoicePlayer:
                def __init__(self, alias_prefix="miku_ambient_"):
                    self.alias_prefix = alias_prefix
                    self.stops = 0
                    self.closed = False
                    self.plays = 0

                def play_async(self, _path, _vol, *, repeat=False, on_result=None):
                    self.plays += 1
                    # 模拟锁外起播过程中，主线程并发调用 close() 将 ctrl.player 置 None！
                    ctrl_box[0].close()
                    return True

                def stop(self):
                    self.stops += 1

                def close(self):
                    self.closed = True

            racing_player = _RacingVoicePlayer()
            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", return_value=racing_player):
                ctrl = AmbientSoundController(Path(tmp))
                ctrl_box.append(ctrl)
                started = ctrl.sync(True, "study", 45)
                self.assertFalse(started)
                self.assertEqual(racing_player.plays, 1)
                self.assertTrue(racing_player.closed)
                self.assertIsNone(ctrl.player)
                # 关键断言：即使 ctrl.player 已被 close() 置为 None，回滚仍必须调用局部 player.stop()！
                self.assertEqual(racing_player.stops, 1, "锁外起播遇 close() 后必须调用局部变量 player.stop() 回滚")
                self.assertEqual(ctrl.playing_kind, "")


class PajamaSkinConcurrencyAndBadFrameTests(unittest.TestCase):
    """验证 pajama_skin.py 预读线程独立 stop_event、_inflight 归属校验与坏帧负缓存。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.real_assets = ROOT / "assets"

    def _build_temp_skin_with_corrupt_frame(self, root: Path) -> Path:
        """构造包含 12 帧 clip.zip 的临时睡衣资产目录，其中 0001.webp 损坏不可解码。"""
        base_src = self.real_assets / "skins" / "pajama" / "base"
        base_dst = root / "skins" / "pajama" / "base"
        base_dst.mkdir(parents=True, exist_ok=True)
        for p in base_src.iterdir():
            if p.is_file():
                shutil.copy2(p, base_dst / p.name)

        # 生成 1 张有效 WebP 字节
        valid_img = QImage(32, 32, QImage.Format_ARGB32)
        valid_img.fill(QColor("#39c5bb"))
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.WriteOnly)
        self.assertTrue(valid_img.save(buf, "WEBP"))
        buf.close()
        valid_webp = bytes(ba)

        act_dir = root / "skins" / "pajama" / "actions" / pajama_skin.PAJAMA_ACTIONS["mv_gaming"]["folder"]
        act_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(act_dir / "clip.zip", "w", compression=ZIP_STORED) as zf:
            zf.writestr("meta.json", json.dumps({"frames": 12, "fps": 24.0}))
            for i in range(12):
                if i == 1:
                    zf.writestr(f"{i:04d}.webp", b"CORRUPT_WEBP_GARBAGE_BYTES")
                else:
                    zf.writestr(f"{i:04d}.webp", valid_webp)
        return root

    def test_prefetch_thread_independent_stop_event_never_revives(self):
        renderer = PajamaSkinRenderer(self.real_assets)
        self.addCleanup(renderer.close_clips)

        first_blocked = threading.Event()
        release_first = threading.Event()
        orig_read = renderer._read_zip_member
        first_worker_tid: list[int] = []

        def slow_first_worker_read(action_key, member, *, allow_reopen):
            if not allow_reopen:
                tid = threading.get_ident()
                if not first_worker_tid:
                    first_worker_tid.append(tid)
                if tid == first_worker_tid[0]:
                    first_blocked.set()
                    release_first.wait(timeout=4.0)
            return orig_read(action_key, member, allow_reopen=allow_reopen)

        with patch.object(renderer, "_read_zip_member", side_effect=slow_first_worker_read):
            img0 = renderer.video_clip_frame("mv_gaming", 0.0, target_px=320)
            self.assertFalse(img0.isNull())
            self.assertTrue(first_blocked.wait(timeout=2.0))
            old_thread = renderer._prefetch_thread
            old_stop = renderer._prefetch_stop
            self.assertIsNotNone(old_thread)
            self.assertIsNotNone(old_stop)

            # 即使 close_clips 的 join 超时（旧线程还在阻塞），旧 stop_event 已置位且绝不被复位
            with patch.object(old_thread, "join", lambda timeout=None: None):
                renderer.close_clips()
            self.assertTrue(old_stop.is_set())
            self.assertTrue(old_thread.is_alive())

            # 立刻重开新播放，启动新预读线程
            img1 = renderer.video_clip_frame("mv_boxing", 0.0, target_px=320)
            self.assertFalse(img1.isNull())
            new_thread = renderer._prefetch_thread
            new_stop = renderer._prefetch_stop
            self.assertIsNot(new_thread, old_thread)
            self.assertIsNot(new_stop, old_stop)
            self.assertTrue(old_stop.is_set(), "新线程启动绝不能复活旧线程的 stop_event")
            self.assertFalse(new_stop.is_set())

            # 放行旧线程，旧线程必须立即退出，绝不与新线程并存泄漏
            release_first.set()
            old_thread.join(timeout=2.0)
            self.assertFalse(old_thread.is_alive(), "旧预读线程发生复活泄漏！")
            self.assertTrue(new_thread.is_alive())

    def test_prefetch_worker_finally_preserves_newer_inflight_event(self):
        renderer = PajamaSkinRenderer(self.real_assets)
        self.addCleanup(renderer.close_clips)
        self.assertIsNotNone(renderer._open_clip("mv_gaming"))

        in_decode = threading.Event()
        release_decode = threading.Event()
        orig_decode = renderer._decode_clip_image
        target_key = ("mv_gaming", 1, 320)
        replacement_ev = threading.Event()

        def gated_decode(data, bucket_px):
            if bucket_px == 320 and not in_decode.is_set():
                in_decode.set()
                release_decode.wait(timeout=3.0)
            return orig_decode(data, bucket_px)

        with patch.object(renderer, "_decode_clip_image", side_effect=gated_decode):
            # 触发后台预读 frame 1
            with renderer._clip_lock:
                renderer._prefetch_queue = [(renderer._prefetch_gen, "mv_gaming", 1, 320)]
                renderer._ensure_prefetch_thread_locked()
                renderer._prefetch_cond.notify()

            self.assertTrue(in_decode.wait(timeout=2.0))
            with renderer._clip_lock:
                worker_ev = renderer._inflight.get(target_key)
                self.assertIsNotNone(worker_ev)
                # 模拟主线程超时兜底，将 _inflight[target_key] 替换为自己的 replacement_ev
                renderer._inflight[target_key] = replacement_ev

            # 放行后台线程完成 finally
            release_decode.set()
            self.assertTrue(worker_ev.wait(timeout=2.0))
            with renderer._clip_lock:
                self.assertIs(
                    renderer._inflight.get(target_key),
                    replacement_ev,
                    "后台线程 finally 不应误删属于主线程的新 _inflight Event",
                )
                renderer._inflight.pop(target_key, None)

    def test_bad_frame_negative_cache_decodes_only_once_and_clears_on_close(self):
        with tempfile.TemporaryDirectory(prefix="miku-bad-frame-") as tmp:
            skin_root = self._build_temp_skin_with_corrupt_frame(Path(tmp))
            renderer = PajamaSkinRenderer(skin_root)
            self.addCleanup(renderer.close_clips)

            read_counts: dict[str, int] = {}
            orig_read = renderer._read_zip_member

            def counting_read(action_key, member, *, allow_reopen):
                read_counts[member] = read_counts.get(member, 0) + 1
                return orig_read(action_key, member, allow_reopen=allow_reopen)

            with patch.object(renderer, "_read_zip_member", side_effect=counting_read):
                # 多次请求坏帧 0001.webp (t = 1/24s ≈ 0.045s)，模拟 60fps 每 16ms 反复刷新
                for _ in range(10):
                    bad = renderer.video_clip_frame("mv_gaming", 0.045, loop=True, target_px=320)
                    self.assertTrue(bad.isNull())
                # 额外等待后台预读线程跑完，验证后台预读也不会反复重读 0001.webp
                time.sleep(0.15)
                renderer.prefetch_clip("mv_gaming", 0.0, loop=True, target_px=320)
                time.sleep(0.1)

                self.assertIn(("mv_gaming", 1), renderer._clip_bad_frames)
                self.assertEqual(
                    read_counts.get("0001.webp", 0),
                    1,
                    f"损坏帧应命中负缓存仅尝试读取解码 1 次，实际={read_counts.get('0001.webp', 0)}",
                )
                # 正常帧（如 0000.webp）不受影响
                ok_img = renderer.video_clip_frame("mv_gaming", 0.0, loop=True, target_px=320)
                self.assertFalse(ok_img.isNull())

            renderer.close_clips()
            self.assertEqual(len(renderer._clip_bad_frames), 0, "close_clips() 应清空坏帧负缓存")


if __name__ == "__main__":
    unittest.main()

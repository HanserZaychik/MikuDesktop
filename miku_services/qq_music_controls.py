"""Queue targeted SMTC media commands via the shared monitor channel or a standalone fallback worker."""
from collections import deque
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

from PySide6.QtCore import QObject, QTimer, Qt, Signal

from miku_services.qq_music_monitor import access_audio_session_volume, normalize_music_source


_TRANSPORT = {"play", "pause", "previous", "next"}


def _helper_command(source_mode=None):
    """返回独立控制辅助进程命令；无参调用保证 args[-1] 严格指向 control_qq_music.ps1。"""
    if os.name != "nt":
        return None
    from app_paths import app_root
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = app_root() / "tools" / "control_qq_music.ps1"
    args = [
        "-NoLogo", "-NoProfile", "-MTA", "-NonInteractive", "-WindowStyle", "Hidden",
        "-ExecutionPolicy", "RemoteSigned", "-File", str(script),
    ]
    if source_mode == "qq":
        args += ["-SourceMode", "qq"]
    return str(shell), args


def _query_session_volume(source_app: str, source_mode: str, requested: int = -1):
    """通过纯 ctypes WASAPI 读写目标播放器应用音量（可被单元测试定向 mock）。"""
    return access_audio_session_volume(source_app, source_mode, requested)


def _receive(process, notify):
    # PowerShell's synchronous Console.In needs a standard Win32 pipe for
    # repeated commands. Keep its blocking readline outside the Qt event loop.
    try:
        with process.stdout:
            for line in process.stdout:
                notify(process, line)
    except (OSError, ValueError, RuntimeError):
        pass
    finally:
        process.wait()
        try:
            notify(process, b"")
        except RuntimeError:
            pass  # Application was destroyed after closing the worker.


class QQMusicControls(QObject):
    """播放控件控制器：绑定 monitor 时复用其单一常驻 PowerShell 进程，独立使用时平滑兼容原协议。"""

    capabilities_changed = Signal(object)
    volume_changed = Signal(object)
    failed = Signal(str)
    _arrived = Signal(object, bytes)
    _channel_done = Signal(int, bool, object, object)

    def __init__(self, parent=None, *, monitor=None, source_mode="all"):
        super().__init__(parent)
        self.source_mode = normalize_music_source(source_mode)
        self.capabilities: set[str] = set()
        self.volume = None
        self._monitor = None
        self._process = None
        self._arrived.connect(self._read, Qt.ConnectionType.QueuedConnection)
        self._channel_done.connect(self._finish_channel_op, Qt.ConnectionType.QueuedConnection)
        self._closed = False
        self._in_flight = None
        self._in_flight_seq = None
        self._op_token = 0
        self._bg_threads = []
        self._last_source_app = ""
        self._transport = deque()
        self._pending_volume = None
        self._refresh_pending = False
        self._watchdog = self._timer(10000, self._worker_failed)
        self._idle = self._timer(45000, self._retire)
        self._debounce = self._timer(100, self._pump)
        if monitor is not None:
            self.bind_monitor(monitor)

    def _timer(self, interval, callback):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(interval)
        timer.timeout.connect(callback)
        return timer

    def _player_label(self):
        return "QQ 音乐" if self.source_mode == "qq" else "当前播放器"

    def bind_monitor(self, monitor):
        """绑定常驻 QQMusicMonitor，彻底复用其单进程双向通道而不额外拉起 PowerShell。"""
        if self._monitor is monitor:
            return
        if self._monitor is not None and hasattr(self._monitor, "control_reply"):
            try:
                self._monitor.control_reply.disconnect(self._on_monitor_reply)
            except (RuntimeError, TypeError):
                pass
        self._monitor = monitor
        if monitor is not None:
            self._retire()
            if hasattr(monitor, "source_mode"):
                self.source_mode = normalize_music_source(monitor.source_mode)
            if hasattr(monitor, "control_reply"):
                monitor.control_reply.connect(self._on_monitor_reply)

    def set_music_source(self, mode):
        """切换音乐联动来源（'all' / 'qq'）。"""
        normalized = normalize_music_source(mode)
        changed = normalized != self.source_mode
        self.source_mode = normalized
        if changed:
            self._last_source_app = ""
            if self._monitor is None and self._process is not None and self._in_flight is None:
                stdin = self._process.stdin
                if stdin is not None:
                    try:
                        stdin.write(f"source {normalized}\n".encode("ascii"))
                        stdin.flush()
                    except (OSError, ValueError, RuntimeError):
                        self._retire()
        return normalized

    def request(self, action):
        if self._closed or action not in _TRANSPORT:
            return False
        if len(self._transport) >= 4:
            self.failed.emit(f"请稍等，{self._player_label()}正在处理前面的操作。")
            return False
        self._transport.append(action)
        self._pump()
        return True

    def set_volume(self, level):
        if self._closed or type(level) is not int or not 0 <= level <= 100:
            return False
        self._pending_volume = level
        self._debounce.start()
        return True

    def refresh(self):
        if not self._closed and self._in_flight != "refresh":
            self._refresh_pending = True
            self._pump()

    def _current_source_app(self):
        if self._monitor is not None:
            track = getattr(self._monitor, "track", None)
            app = getattr(track, "source_app", "") or ""
            if app:
                return app
        return self._last_source_app

    def _dispatch_via_monitor(self, command):
        self._op_token += 1
        token = self._op_token
        if command.startswith("volume "):
            level = int(command.split()[1])
            source_app = self._current_source_app()
            source_mode = self.source_mode
            base_caps = set(self.capabilities) - {"volume"}

            def _apply_volume():
                actual = _query_session_volume(source_app, source_mode, level)
                caps = set(base_caps)
                if actual is not None:
                    caps.add("volume")
                    ok = actual == level
                else:
                    ok = False
                try:
                    self._channel_done.emit(token, ok, caps, actual)
                except RuntimeError:
                    pass

            self._spawn_bg(_apply_volume, name="MikuVolumeControl")
            return

        monitor = self._monitor
        if monitor is None or not hasattr(monitor, "is_running") or not monitor.is_running():
            self._worker_failed()
            return
        seq = monitor.send_control_command(command)
        if seq is None:
            self._worker_failed()
            return
        self._in_flight_seq = seq

    def _on_monitor_reply(self, payload):
        if self._closed or self._monitor is None or not isinstance(payload, dict):
            return
        if payload.get("disconnected"):
            if self._in_flight_seq is not None:
                self._worker_failed()
            return
        if self._in_flight is None or self._in_flight_seq is None:
            return
        if payload.get("seq") != self._in_flight_seq:
            return
        self._in_flight_seq = None
        ok = bool(payload.get("ok"))
        caps: set[str] = {c for c in (payload.get("capabilities") or ()) if isinstance(c, str) and c in _TRANSPORT}
        source_app = str(payload.get("source_app") or "")
        if source_app:
            self._last_source_app = source_app
        else:
            source_app = self._current_source_app()
        token = self._op_token
        source_mode = self.source_mode

        # 仅在有明确来源或 qq 模式下通过纯 ctypes WASAPI 补充读取应用独立音量，零 csc.exe。
        if os.name == "nt" and (source_app or source_mode == "qq"):
            def _attach_volume():
                actual = _query_session_volume(source_app, source_mode, -1)
                merged: set[str] = set(caps)
                if actual is not None:
                    merged.add("volume")
                try:
                    self._channel_done.emit(token, ok, merged, actual)
                except RuntimeError:
                    pass

            self._spawn_bg(_attach_volume, name="MikuVolumeProbe")
        else:
            self._finish_channel_op(token, ok, caps, None)

    def _finish_channel_op(self, token, ok, caps, level):
        if self._closed or token != self._op_token or self._in_flight is None:
            return
        self._complete_command(ok, set(caps), level)

    def _complete_command(self, ok, caps, level):
        self._watchdog.stop()
        command = self._in_flight or ""
        self._in_flight = None
        self._in_flight_seq = None
        self._publish(set(caps), level, confirm_volume=command.startswith("volume "))
        if not ok and command != "refresh":
            label = self._player_label()
            self.failed.emit(
                f"{label}暂时无法调整应用音量。" if command.startswith("volume ")
                else f"{label}暂时无法执行这项播放操作。"
            )
        self._pump()

    def _pump(self):
        if self._closed or self._in_flight is not None:
            return
        if self._transport:
            command = self._transport.popleft()
        elif self._pending_volume is not None and not self._debounce.isActive():
            command = f"volume {self._pending_volume}"
            self._pending_volume = None
        elif self._refresh_pending:
            command = "refresh"
            self._refresh_pending = False
        else:
            if self._process is not None:
                self._idle.start()
            return
        self._idle.stop()
        self._in_flight = command
        self._watchdog.start()

        if self._monitor is not None:
            self._dispatch_via_monitor(command)
            return

        try:
            if self._process is None:
                arguments = _helper_command()
                if not arguments:
                    self._worker_failed()
                    return
                executable, args = arguments
                args = list(args)
                if self.source_mode == "qq" and args and str(args[-1]).lower().endswith(".ps1"):
                    args += ["-SourceMode", "qq"]
                self._process = subprocess.Popen(
                    [executable, *args],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                Thread(target=_receive, args=(self._process, self._arrived.emit), daemon=True).start()
            stdin = self._process.stdin
            if stdin is None:
                raise RuntimeError("control helper stdin unavailable")
            stdin.write((command + "\n").encode("ascii"))
            stdin.flush()
        except (OSError, ValueError, RuntimeError):
            self._worker_failed()

    def _read(self, process, line):
        if process is not self._process:
            return
        if not line or self._in_flight is None:
            self._worker_failed()
            return
        try:
            result = json.loads(line)
            ok, caps, level = result["ok"], result["capabilities"], result["volume"]
            if type(ok) is not bool or not isinstance(caps, list) or not set(caps) <= _TRANSPORT | {"volume"}:
                raise ValueError
            if level is not None and (type(level) is not int or not 0 <= level <= 100):
                raise ValueError
            if ("volume" in caps) != (level is not None):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self._worker_failed()
            return

        source_app = result.get("source_app")
        if isinstance(source_app, str) and source_app:
            self._last_source_app = source_app[:256]

        # 独立进程模式连接真实 control_qq_music.ps1 时，音量由纯 ctypes WASAPI 补齐（不影响 mock 测试）。
        if result.get("volume_delegate") is True and os.name == "nt":
            self._op_token += 1
            token = self._op_token
            command = self._in_flight
            requested = int(command.split()[1]) if command.startswith("volume ") else -1
            app_id = self._last_source_app
            mode = self.source_mode
            base_caps = set(caps) - {"volume"}

            def _resolve_standalone_volume():
                actual = _query_session_volume(app_id, mode, requested)
                merged = set(base_caps)
                final_ok = ok
                if actual is not None:
                    merged.add("volume")
                    if requested >= 0:
                        final_ok = actual == requested
                elif requested >= 0:
                    final_ok = False
                try:
                    self._channel_done.emit(token, final_ok, merged, actual)
                except RuntimeError:
                    pass

            self._spawn_bg(_resolve_standalone_volume, name="MikuVolumeFallback")
            return

        self._complete_command(ok, set(caps), level)

    def _publish(self, caps, level, confirm_volume=False):
        if caps != self.capabilities:
            self.capabilities = caps
            self.capabilities_changed.emit(set(caps))
        # An older reply must not pull a freshly dragged slider backwards.
        if self._pending_volume is None and (level != self.volume or confirm_volume):
            self.volume = level
            self.volume_changed.emit(level)

    def _worker_failed(self):
        user_action = (self._in_flight not in (None, "refresh") or bool(self._transport)
                       or self._pending_volume is not None)
        self._op_token += 1
        self._transport.clear()
        self._in_flight = self._pending_volume = None
        self._in_flight_seq = None
        self._refresh_pending = False
        self._debounce.stop()
        self._retire()
        self._publish(set(), None)
        # A missing acknowledgement may follow a successful skip. Never replay it.
        if user_action and not self._closed:
            self.failed.emit(f"暂时无法连接{self._player_label()}的播放控件。")

    def _retire(self):
        self._watchdog.stop()
        self._idle.stop()
        proc, self._process = self._process, None
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.kill()
                except (OSError, ValueError, RuntimeError):
                    pass
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except (OSError, ValueError, RuntimeError):
                    pass

    def _spawn_bg(self, target, name):
        self._bg_threads = [t for t in self._bg_threads if t.is_alive()]
        th = Thread(target=target, name=name, daemon=True)
        self._bg_threads.append(th)
        th.start()

    def close(self):
        self._closed = True
        if self._monitor is not None and hasattr(self._monitor, "control_reply"):
            try:
                self._monitor.control_reply.disconnect(self._on_monitor_reply)
            except (RuntimeError, TypeError):
                pass
        proc = self._process
        self._worker_failed()
        if proc is not None:
            try:
                proc.wait(timeout=.75)
            except subprocess.TimeoutExpired:
                pass  # Reader will reap it when the kill completes.
        for th in list(self._bg_threads):
            if th.is_alive():
                th.join(timeout=.3)
        self._bg_threads.clear()

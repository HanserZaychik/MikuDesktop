r"""MikuDesktop 方案 A 全自动五幕功能演示导演与真机 60fps 录制工具。

特性：
  1. 100% 真实当前桌面录制（保留动态壁纸、Rainmeter 时钟与频谱、真实任务栏与真实 QQ 音乐原声）；
  2. 全程使用独立隔离临时 data_dir（绝不读取或污染你的真实聊天记录与日程隐私）；
  3. 录前自动暂隐现有日常桌宠与无关窗口，录完（或按 Esc 中止）严格恢复原状；
  4. 屏幕内实时叠加高分磨砂胶囊轻字幕与虚拟时段时钟徽章（随花间汉服 / 居家睡衣自动换色）；
  5. 调用 NVIDIA NVENC (60fps) + WASAPI 48kHz 立体声系统内录，录完自动裁剪头尾、淡入淡出并混流直出 MP4。

用法：
  .\.venv\Scripts\python.exe tools\record_demo_video.py
  自检演练（不录屏、不最小化窗口）：--dry-run
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

import main
import screen_edge
from qq_music_monitor import TrackInfo


# ---------------------------------------------------------------------------
# Win32 桌面窗口暂隐与严格还原（仅在真实录屏模式启用，dry-run 绝不触碰）
# ---------------------------------------------------------------------------
class DesktopStageGuard:
    """录制前暂隐无关顶层窗口与日常桌宠，结束或异常时严格还原。"""

    _KEEP_PROCESSES = {"explorer.exe", "rainmeter.exe", "wallpaper32.exe", "wallpaper64.exe", "webwallpaper32.exe"}
    _HIDE_TITLES = ("Miku · 桌面陪伴", "小广桌宠", "Miku · 小播放器", "Miku · 专注条")

    def __init__(self, *, enabled: bool):
        self.enabled = enabled and (os.name == "nt")
        self._minimized: list[int] = []
        self._hidden: list[int] = []
        self._relaunch_daily_miku = False

    def _pause_daily_miku_process(self):
        """录前优雅关闭正在运行的日常 MikuDesktop 进程（防止 tick 每秒复活造成双桌宠重叠），录完自动重启。"""
        try:
            out = subprocess.check_output(
                [
                    "powershell.exe", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^pythonw?\\.exe$' -and $_.CommandLine -like '*MikuDesktop*main.py*' } | Select-Object -ExpandProperty ProcessId",
                ],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            pids = [int(x.strip()) for x in out.splitlines() if x.strip().isdigit() and int(x.strip()) != os.getpid()]
            if pids:
                self._relaunch_daily_miku = True
                for pid in pids:
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.4)
        except Exception:
            pass

    def enter(self):
        if not self.enabled:
            return
        self._pause_daily_miku_process()
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        my_pid = os.getpid()

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _proc_name(pid: int) -> str:
            h = k32.OpenProcess(0x1000, False, pid)
            if not h:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(260)
                sz = wintypes.DWORD(260)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                    return Path(buf.value).name.lower()
                return ""
            finally:
                k32.CloseHandle(h)

        def _cb(hwnd, _lparam):
            if not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
                return True
            pid = wintypes.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == my_pid:
                return True
            length = u32.GetWindowTextLengthW(hwnd)
            title = ""
            if length > 0:
                tbuf = ctypes.create_unicode_buffer(length + 1)
                u32.GetWindowTextW(hwnd, tbuf, length + 1)
                title = tbuf.value
            pname = _proc_name(pid.value)
            if pname in self._KEEP_PROCESSES:
                return True
            if any(k in title for k in self._HIDE_TITLES):
                u32.ShowWindow(hwnd, 0)  # SW_HIDE
                self._hidden.append(int(hwnd))
                return True
            # 跳过无标题的工具浮窗/系统覆盖层（如任务栏托盘）
            if not title or title in ("TrayRocketView", "Program Manager"):
                return True
            ex_style = u32.GetWindowLongW(hwnd, -20)
            if ex_style & 0x00000080:  # WS_EX_TOOLWINDOW
                return True
            u32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
            self._minimized.append(int(hwnd))
            return True

        u32.EnumWindows(WNDENUMPROC(_cb), 0)

    def restore(self):
        if not self.enabled:
            return
        u32 = ctypes.windll.user32
        for hwnd in reversed(self._hidden):
            try:
                if u32.IsWindow(hwnd):
                    u32.ShowWindow(hwnd, 8)  # SW_SHOWNA
            except Exception:
                pass
        for hwnd in reversed(self._minimized):
            try:
                if u32.IsWindow(hwnd):
                    u32.ShowWindow(hwnd, 9)  # SW_RESTORE
            except Exception:
                pass
        self._hidden.clear()
        self._minimized.clear()
        if self._relaunch_daily_miku:
            self._relaunch_daily_miku = False
            try:
                pyw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
                if pyw.exists():
                    subprocess.Popen(
                        [str(pyw), str(ROOT / "main.py")],
                        cwd=str(ROOT),
                        creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                    )
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 精致磨砂胶囊轻字幕 & 时段时钟徽章（实时绘制，高 DPI 矢量清晰）
# ---------------------------------------------------------------------------
class DemoCaptionOverlay(QWidget):
    """底部偏左磨砂胶囊字幕条：随花间汉服 / 居家睡衣切换配色，带柔和淡入淡出。"""

    def __init__(self, screen_area):
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setWindowTitle("MikuDemoCaption")
        self._title = ""
        self._subtitle = ""
        self._theme = "kimono"
        self._opacity = 0.0
        self._target_opacity = 0.0
        self._area = screen_area
        self.setFixedSize(620, 74)
        self._reposition()
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(16)
        self._fade_timer.timeout.connect(self._tick_fade)

    def _reposition(self):
        x = self._area.left() + 44
        y = self._area.bottom() - self.height() - 26
        self.move(x, y)

    def set_caption(self, title: str, subtitle: str = "", *, theme: str | None = None):
        if theme is not None:
            self._theme = "pajama" if theme == "pajama" else "kimono"
        self._title = title
        self._subtitle = subtitle
        self._target_opacity = 1.0 if title else 0.0
        if not self.isVisible() and title:
            self.show()
        if not self._fade_timer.isActive():
            self._fade_timer.start()
        self.update()

    def _tick_fade(self):
        diff = self._target_opacity - self._opacity
        if abs(diff) < 0.03:
            self._opacity = self._target_opacity
            self._fade_timer.stop()
            if self._opacity <= 0.01:
                self.hide()
        else:
            self._opacity += diff * 0.22
        self.update()

    def paintEvent(self, _event):
        if self._opacity <= 0.01 or not self._title:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(self._opacity)

        pajama = self._theme == "pajama"
        rect = QRectF(4, 3, self.width() - 8, self.height() - 8)
        # 柔光阴影
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(72, 56, 118, 48) if pajama else QColor(34, 64, 54, 46))
        p.drawRoundedRect(rect.translated(0, 3), 20, 20)

        # 磨砂半透明渐变胶囊底
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if pajama:
            grad.setColorAt(0.0, QColor(253, 249, 255, 236))
            grad.setColorAt(1.0, QColor(238, 230, 252, 236))
            border_col = QColor(186, 168, 228, 220)
            dot_col = QColor("#8267c9")
            dot_ring = QColor(110, 201, 190, 150)
            title_col = QColor("#362659")
            sub_col = QColor("#675591")
        else:
            grad.setColorAt(0.0, QColor(255, 253, 246, 236))
            grad.setColorAt(1.0, QColor(232, 245, 237, 236))
            border_col = QColor(156, 194, 174, 220)
            dot_col = QColor("#3d826f")
            dot_ring = QColor(116, 198, 174, 145)
            title_col = QColor("#1f453d")
            sub_col = QColor("#4d7369")

        p.setBrush(grad)
        p.setPen(QPen(border_col, 1.3))
        p.drawRoundedRect(rect, 20, 20)

        # 左侧装饰呼吸点
        cx, cy = rect.left() + 24, rect.center().y()
        p.setPen(Qt.NoPen)
        p.setBrush(dot_ring)
        p.drawEllipse(QPointF(cx, cy), 8.5, 8.5)
        p.setBrush(dot_col)
        p.drawEllipse(QPointF(cx, cy), 4.6, 4.6)

        # 标题与副标题
        text_x = rect.left() + 44
        text_w = rect.width() - 58
        if self._subtitle:
            p.setPen(title_col)
            p.setFont(QFont("Microsoft YaHei UI", 13, QFont.Bold))
            p.drawText(QRectF(text_x, rect.top() + 8, text_w, 26), Qt.AlignLeft | Qt.AlignVCenter, self._title)
            p.setPen(sub_col)
            p.setFont(QFont("Microsoft YaHei UI", 10))
            p.drawText(QRectF(text_x, rect.top() + 35, text_w, 22), Qt.AlignLeft | Qt.AlignVCenter, self._subtitle)
        else:
            p.setPen(title_col)
            p.setFont(QFont("Microsoft YaHei UI", 13, QFont.Bold))
            p.drawText(QRectF(text_x, rect.top(), text_w, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, self._title)
        p.end()


class DemoClockBadge(QWidget):
    """右上角模拟时段徽章：清晰呈现 14:00 汉服 -> 20:00 自动换睡衣 -> 00:00 入睡 -> 08:00 起床。"""

    def __init__(self, screen_area):
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setWindowTitle("MikuDemoClock")
        self._time_text = "14:00"
        self._tag_text = "花间汉服"
        self._theme = "kimono"
        self._area = screen_area
        self.setFixedSize(230, 46)
        self.move(screen_area.right() - self.width() - 28, screen_area.top() + 24)

    def set_clock(self, time_text: str, tag_text: str, *, theme: str):
        self._time_text = time_text
        self._tag_text = tag_text
        self._theme = theme
        if not self.isVisible():
            self.show()
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(3, 3, self.width() - 6, self.height() - 6)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(40, 48, 72, 42))
        p.drawRoundedRect(rect.translated(0, 2), 16, 16)

        if self._theme == "pajama":
            bg = QColor(246, 240, 255, 236)
            border = QColor(186, 168, 228, 220)
            time_col = QColor("#4d3580")
            tag_bg = QColor("#8267c9")
        elif self._theme == "sleep":
            bg = QColor(34, 44, 72, 232)
            border = QColor(120, 146, 198, 210)
            time_col = QColor("#e8f0ff")
            tag_bg = QColor("#536fa8")
        else:
            bg = QColor(250, 253, 248, 236)
            border = QColor(158, 196, 176, 220)
            time_col = QColor("#214c42")
            tag_bg = QColor("#428471")

        p.setBrush(bg)
        p.setPen(QPen(border, 1.2))
        p.drawRoundedRect(rect, 16, 16)

        p.setPen(time_col)
        p.setFont(QFont("Segoe UI", 13, QFont.Bold))
        p.drawText(QRectF(rect.left() + 14, rect.top(), 68, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, self._time_text)

        pill = QRectF(rect.left() + 82, rect.top() + 8, rect.width() - 94, rect.height() - 16)
        p.setPen(Qt.NoPen)
        p.setBrush(tag_bg)
        p.drawRoundedRect(pill, 10, 10)
        p.setPen(QColor("#ffffff"))
        p.setFont(QFont("Microsoft YaHei UI", 9, QFont.Bold))
        p.drawText(pill, Qt.AlignCenter, self._tag_text)
        p.end()


# ---------------------------------------------------------------------------
# 平滑实体鼠标移动辅助器（仅实录模式移动物理光标，dry-run 跳过）
# ---------------------------------------------------------------------------
class SmoothCursor:
    def __init__(self, *, real_move: bool):
        self.real_move = real_move
        self._timer = QTimer()
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)
        self._start = QPoint(0, 0)
        self._end = QPoint(0, 0)
        self._t0 = 0.0
        self._dur = 0.4
        self._on_step = None
        self._on_done = None

    def glide_to(self, target: QPoint, duration: float = 0.55, *, on_step=None, on_done=None):
        self._timer.stop()
        self._on_step = on_step
        self._on_done = on_done
        if not self.real_move:
            if on_done:
                QTimer.singleShot(max(10, int(duration * 1000)), on_done)
            return
        self._start = QCursor.pos()
        self._end = QPoint(target)
        self._t0 = time.monotonic()
        self._dur = max(0.05, float(duration))
        self._timer.start()

    def _step(self):
        u = min(1.0, (time.monotonic() - self._t0) / self._dur)
        ease = u * u * (3.0 - 2.0 * u)
        x = round(self._start.x() + (self._end.x() - self._start.x()) * ease)
        y = round(self._start.y() + (self._end.y() - self._start.y()) * ease)
        pt = QPoint(x, y)
        QCursor.setPos(pt)
        if self._on_step is not None:
            self._on_step(pt)
        if u >= 1.0:
            self._timer.stop()
            cb = self._on_done
            self._on_done = None
            if cb is not None:
                cb()

    def stop(self):
        self._timer.stop()


# ---------------------------------------------------------------------------
# 屏幕录制器（ddagrab -> gdigrab 自动回退；h264_nvenc -> libx264 自动回退）+ WASAPI 内录
# ---------------------------------------------------------------------------
class MediaCaptureSession:
    def __init__(self, work_dir: Path, *, fps: int = 60, out_w: int = 1920, out_h: int = 1200):
        self.work_dir = work_dir
        self.fps = fps
        self.out_w = out_w
        self.out_h = out_h
        self.raw_video = work_dir / "raw_screen.mkv"
        self.raw_audio = work_dir / "raw_audio.wav"
        self.audio_stop = work_dir / "stop_audio.flag"
        self.v_proc: subprocess.Popen | None = None
        self.a_proc: subprocess.Popen | None = None
        self.capture_mode = ""
        self.started_at = 0.0

    def _spawn_ffmpeg(self, capture: str, encoder: str) -> subprocess.Popen:
        if capture == "ddagrab":
            in_args = [
                "-filter_complex",
                f"ddagrab=framerate={self.fps}:draw_mouse=1,hwdownload,format=bgra,scale={self.out_w}:{self.out_h}:flags=lanczos,format=yuv420p",
            ]
        else:
            in_args = [
                "-f", "gdigrab",
                "-framerate", str(self.fps),
                "-draw_mouse", "1",
                "-i", "desktop",
                "-vf", f"scale={self.out_w}:{self.out_h}:flags=lanczos,format=yuv420p",
            ]

        if encoder == "nvenc":
            enc_args = ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "18", "-b:v", "14M", "-maxrate", "22M"]
        else:
            enc_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]

        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "warning", *in_args, *enc_args, str(self.raw_video)]
        log_file = (self.work_dir / f"ffmpeg_{capture}_{encoder}.log").open("wb")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log_file)
        proc._log_file = log_file  # type: ignore[attr-defined]
        return proc

    def start(self):
        # 1. 启动视频录屏（优先 ddagrab+nvenc，失败则自动逐级回退）
        attempts = [
            ("ddagrab", "nvenc"),
            ("gdigrab", "nvenc"),
            ("ddagrab", "x264"),
            ("gdigrab", "x264"),
        ]
        for cap, enc in attempts:
            t_spawn = time.monotonic()
            proc = self._spawn_ffmpeg(cap, enc)
            time.sleep(0.9)
            if proc.poll() is None:
                self.v_proc = proc
                self.capture_mode = f"{cap}+{enc}"
                self.started_at = t_spawn
                break
            try:
                proc._log_file.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        if self.v_proc is None:
            raise RuntimeError("所有录屏管线（ddagrab/gdigrab + nvenc/x264）均未能启动，请检查日志。")

        # 2. 同步启动 WASAPI 系统音频内录
        if self.audio_stop.exists():
            self.audio_stop.unlink()
        ps1 = ROOT / "tools" / "record_loopback.ps1"
        a_log = (self.work_dir / "wasapi_audio.log").open("wb")
        self.a_proc = subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(ps1), "-OutWav", str(self.raw_audio), "-StopFile", str(self.audio_stop),
            ],
            stdout=a_log,
            stderr=subprocess.STDOUT,
        )
        self.a_proc._log_file = a_log  # type: ignore[attr-defined]
        print(f"[capture] 录制已启动：{self.capture_mode} @ {self.out_w}x{self.out_h} {self.fps}fps + WASAPI 48kHz")

    def stop(self):
        # 优雅停音频
        try:
            self.audio_stop.write_text("stop", encoding="utf-8")
        except OSError:
            pass
        # 优雅停 ffmpeg（写入 'q' 让容器正确写完索引与结尾帧）
        if self.v_proc is not None and self.v_proc.poll() is None:
            try:
                if self.v_proc.stdin is not None:
                    self.v_proc.stdin.write(b"q\n")
                    self.v_proc.stdin.flush()
            except OSError:
                pass
            try:
                self.v_proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.v_proc.terminate()
                self.v_proc.wait(timeout=5)
        if self.a_proc is not None and self.a_proc.poll() is None:
            try:
                self.a_proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.a_proc.terminate()
        for p in (self.v_proc, self.a_proc):
            if p is not None and hasattr(p, "_log_file"):
                try:
                    p._log_file.close()
                except Exception:
                    pass

    def finalize_mp4(self, out_mp4: Path, *, trim_start: float = 0.0, duration: float | None = None):
        """将原始录屏与 WASAPI 立体声内录精准对齐、加淡入淡出并混流为高兼容性成品 MP4。"""
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        # 探测视频实际时长以精准放淡出
        probe_out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(self.raw_video),
            ],
            text=True,
        ).strip()
        raw_dur = float(probe_out) if probe_out else 100.0
        eff_dur = min(raw_dur - trim_start, duration) if duration else max(1.0, raw_dur - trim_start)
        fade_out_v = max(0.5, eff_dur - 0.9)
        fade_out_a = max(0.5, eff_dur - 1.4)

        has_audio = self.raw_audio.exists() and self.raw_audio.stat().st_size > 1024
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "warning"]
        if trim_start > 0.05:
            cmd += ["-ss", f"{trim_start:.3f}"]
        cmd += ["-i", str(self.raw_video)]
        if has_audio:
            if trim_start > 0.05:
                cmd += ["-ss", f"{trim_start:.3f}"]
            cmd += ["-i", str(self.raw_audio)]
        cmd += ["-t", f"{eff_dur:.3f}"]
        vf = f"fade=t=in:st=0:d=0.45,fade=t=out:st={fade_out_v:.3f}:d=0.85"
        cmd += ["-vf", vf]
        if has_audio:
            # 开场切歌从 0:00 第一拍精准起播，保留原汁原味的前奏开头，仅在片尾做柔和淡出
            af = f"afade=t=out:st={fade_out_a:.3f}:d=1.35"
            cmd += ["-af", af, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
        else:
            cmd += ["-an"]
        # 用 libx264 high profile + faststart 确保任意播放器/B站/微信/手机 100% 兼容清晰
        cmd += [
            "-c:v", "libx264", "-preset", "medium", "-crf", "17",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_mp4),
        ]
        subprocess.check_call(cmd)
        return out_mp4


# ---------------------------------------------------------------------------
# 六幕完全体自动导演引擎（纯净大片模式 + 毫秒级 timeline.json 自动记录）
# ---------------------------------------------------------------------------
class DemoDirector:
    """编排并驱动 MikuDesktop 完全体六幕舒展演示（~155 秒，dry-run 可 15 倍速演练校验）。"""

    def __init__(
        self,
        app: QApplication,
        *,
        dry_run: bool = False,
        speed: float = 1.0,
        start_music: str = "next",
        clean_stage: bool = True,
    ):
        self.app = app
        self.dry_run = dry_run
        self.speed = max(1.0, float(speed)) if dry_run else 1.0
        self.start_music = start_music if start_music in ("next", "play") else "next"
        self.clean_stage = bool(clean_stage)
        self.aborted = False
        self.temp_dir = Path(tempfile.mkdtemp(prefix="miku_demo_session_"))
        self.data_dir = self.temp_dir / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sim_wall = datetime(2026, 12, 3, 14, 0, 0)
        self.allow_qq_follow = False
        self.cursor = SmoothCursor(real_move=not dry_run)
        self.timers: list[QTimer] = []
        self.drag_timer: QTimer | None = None
        self.drag_t0 = 0.0
        self.drag_origin = QPoint(0, 0)
        self.scene_start_at = 0.0
        self.scene_end_at = 0.0
        self._on_finished = None
        self.events_log: list[str] = []
        self.timeline_records: list[dict] = []
        self.errors: list[str] = []

        # 预写隔离配置：右下角白纸主舞台，290px 大气清晰展示
        area = app.primaryScreen().availableGeometry()
        self.area = area
        self.pet_size = 290
        self.home_x = max(area.left() + 40, area.right() - self.pet_size - 170)
        self.home_y = max(area.top() + 180, area.bottom() - (self.pet_size + 14) - 125)
        demo_settings = {
            "bot_root": os.environ.get("MIKU_BOT_ROOT", ""),
            "skin": "auto",
            "size": self.pet_size,
            "roam": False,
            "proactive": False,
            "quiet_hours": [0, 8],
            "voice": False,
            "volume": 0,
            "respect_fullscreen": False,
            "fullscreen_same_monitor": False,
            "gaze_follow": True,
            "idle_gestures": False,
            "startup_greeting": "silent",
            "active_mode": "normal",
            "seasonal": True,
            "festivals": True,
            "local_weather": False,
            "weather_place": "",
            "sleep_date": None,
            "sleep_override_date": None,
            "position": [self.home_x, self.home_y],
            "focus_minutes": 25,
            "focus_ambient": "off",
        }
        (self.data_dir / "settings.json").write_text(
            json.dumps(demo_settings, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 在完全隔离的临时 data_dir 中预埋零隐私演示手账与日程数据
        self._seed_demo_companion_data()

        # 启动真实但完全隔离的 MikuDesktop Controller
        args = SimpleNamespace(
            data_dir=self.data_dir,
            offline=True,
            smoke_test=dry_run,
            show_panel=False,
        )
        self.c = main.Controller(app, args, local_now=lambda: self.sim_wall)
        # 演示期间接管 QQ 音乐自动跟播开关（普通幕放 BGM 不抢镜，音乐联动幕放行实时联动！）
        orig_can_follow = self.c.music.can_follow
        self.c.music.can_follow = lambda: self.allow_qq_follow and orig_can_follow()

        # 演示用极速暖心 AI 聊天回复（零外网等待、绝不暴露真实聊天记录）
        self._patch_demo_chat_bridge()

        # 仅在显式关闭 --clean-stage 时展示旧轻字幕与右上角模拟时钟徽章
        self.caption = DemoCaptionOverlay(area)
        self.clock_badge = DemoClockBadge(area)

        # ESC 随时安全中止（仅实录模式轮询 GetAsyncKeyState）
        self._esc_timer = QTimer()
        self._esc_timer.setInterval(120)
        self._esc_timer.timeout.connect(self._check_esc)
        if not dry_run and os.name == "nt":
            self._esc_timer.start()

    def _seed_demo_companion_data(self):
        """向隔离临时 data_dir 预埋演示用记忆手账、专注记录与日程（绝不触碰用户真实数据）。"""
        try:
            from agenda import Agenda
            ag = Agenda(self.data_dir)
            ag.set_birthday(8, 31)
            # 全部设为晚于演示时钟(2026-12-04)的未来日程，确保列表饱满展示且不会在非日程幕意外触发到期提醒弹窗
            ag.add(datetime(2026, 12, 5, 20, 0), "晚间听歌放松与居家睡衣时段")
            ag.add(datetime(2026, 12, 10, 19, 30), "整理 MikuDesktop 4K 动作资源与音乐歌单")
            ag.add(datetime(2027, 8, 31, 0, 0), "初音未来诞生祭 · 39 周年纪念日")
        except Exception as exc:
            print(f"[seed] 预埋演示日程跳过：{exc}")
        try:
            from desktop_memory import DesktopMemory
            mem = DesktopMemory(self.data_dir, os.environ.get("MIKU_BOT_ROOT", ""))
            mem.add("我平时最喜欢边写代码边听初音未来的 Vocaloid 电子流行曲")
            mem.add("约好了每天晚上专注完成一轮番茄钟后一起听歌放松")
            mem.add("最近正在打磨 MikuDesktop 4K 24fps 居家睡衣动作管线与桌面生态")
            mem.record_focus(datetime(2026, 12, 3).date(), 50, "番茄专注陪读")
            mem.record_activity(datetime(2026, 12, 3).date(), {"ミラーミラー (feat. Hatsune Miku)": 180.0})
        except Exception as exc:
            print(f"[seed] 预埋演示记忆手账跳过：{exc}")

    def _set_caption(self, title: str, subtitle: str = "", *, theme: str | None = None):
        if not self.clean_stage:
            self.caption.set_caption(title, subtitle, theme=theme)

    def _set_clock(self, time_text: str, tag_text: str, *, theme: str):
        if not self.clean_stage:
            self.clock_badge.set_clock(time_text, tag_text, theme=theme)

    def _snapshot_rects(self) -> dict:
        """采集当前桌宠与所有可见子浮窗的屏幕像素坐标，供后期剪辑引擎精准自动追踪。"""
        def _rect_list(w) -> list[int] | None:
            if w is None:
                return None
            try:
                if not w.isVisible():
                    return None
                g = w.frameGeometry()
                return [int(g.x()), int(g.y()), int(g.width()), int(g.height())]
            except Exception:
                return None

        c = self.c
        rects: dict[str, list[int]] = {}
        for k, w in (
            ("pet", c.pet),
            ("panel", c.panel),
            ("daily_lot", c.daily_lot_dialog),
            ("agenda", getattr(c.agenda_windows, "editor", None)),
            ("action_picker", c.action_picker),
            ("mini_player", c.mini_player),
            ("focus_bar", c.focus_mini_bar),
            ("term_inscription", c.term_inscription),
        ):
            r = _rect_list(w)
            if r is not None:
                rects[k] = r
        return rects

    def _record_event(self, key: str, planned_sec: float, label: str):
        actual_sec = max(0.0, (time.monotonic() - self.scene_start_at) * self.speed)
        rec = {
            "key": key,
            "label": label,
            "planned_sec": round(planned_sec, 3),
            "actual_sec": round(actual_sec, 3),
            "rects": self._snapshot_rects(),
        }
        self.timeline_records.append(rec)

        # 动作就位 0.85s 后再补采样一次实时窗口坐标（专门捕获滑行到达顶边荡秋千/侧边探头/弹窗打开后的精准位置！）
        def _sample_settled():
            rec["settled_rects"] = self._snapshot_rects()
        self._at_rel(0.85, _sample_settled)

    def _patch_demo_chat_bridge(self):
        c = self.c
        def _fake_send(kind, text="", **kwargs):
            if kind == "chat":
                c.bridge.sequence += 1
                ident = c.bridge.sequence
                c.bridge.pending = {"id": ident, "kind": "chat", "text": text}
                c.bridge.busy_changed.emit(True)
                def _deliver():
                    c.bridge.pending = None
                    c.bridge.busy_changed.emit(False)
                    c.reply({
                        "id": ident,
                        "kind": "chat",
                        "ok": True,
                        "text": "辛苦啦！先把肩膀放松一下，Miku 这就搬出小书桌陪你专心学习，先抽一支今日花笺讨个好彩头吧♪",
                    })
                self._at_rel(0.75, _deliver)
                return True
            return False
        c.bridge.send = _fake_send

    def _check_esc(self):
        if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
            print("\n[director] 检测到 Esc，正在安全中止并还原桌面...")
            self.aborted = True
            self.finish()

    def _at_rel(self, delay_sec: float, fn):
        t = QTimer()
        t.setSingleShot(True)
        t.setInterval(max(10, int(round(delay_sec * 1000.0 / self.speed))))
        def _wrapped():
            if not self.aborted:
                try:
                    fn()
                except Exception:
                    tb = traceback.format_exc()
                    self.errors.append(tb)
                    print(tb, file=sys.stderr)
        t.timeout.connect(_wrapped)
        t.start()
        self.timers.append(t)

    def _at(self, sec: float, name: str, fn, *, key: str = ""):
        def _run():
            self.events_log.append(f"{sec:05.1f}s {name}")
            if not self.dry_run:
                print(f"  [{sec:05.1f}s] {name}")
            fn()
            if key:
                self._record_event(key, sec, name)
        self._at_rel(sec, _run)

    def _ensure_home(self):
        self.c.pet.leave_edge()
        self.c.pet.move(self.home_x, self.home_y)
        self.c.pet.world_x = float(self.home_x)
        self.c.pet.last_standing_pos = QPoint(self.home_x, self.home_y)
        self.c.pet.raise_()

    def _pet_center(self) -> QPoint:
        g = self.c.pet.frameGeometry()
        return QPoint(g.center().x(), g.center().y())

    def _pet_head(self) -> QPoint:
        g = self.c.pet.frameGeometry()
        return QPoint(g.center().x(), g.top() + round(g.height() * 0.28))

    def _start_carry_sway(self, duration_sec: float = 2.6):
        """模拟玩家拎起 Miku 左右轻晃，展示真分层骨骼双马尾/袖摆物理弹簧拖尾。"""
        pet = self.c.pet
        self.drag_origin = QPoint(pet.pos())
        self.drag_t0 = time.monotonic()
        pet.dragging = True
        pet.state = "happy"
        pet.cancel_touch()
        pet.timer.setInterval(16)
        dur = max(0.3, duration_sec / self.speed)

        def _tick():
            el = time.monotonic() - self.drag_t0
            if el >= dur or self.aborted:
                if self.drag_timer:
                    self.drag_timer.stop()
                pet.dragging = False
                pet.carry_velocity = QPointF(0.0, 0.0)
                pet.move(self.drag_origin)
                pet.world_x = float(self.drag_origin.x())
                pet.state = "idle"
                return
            u = el / dur
            # 平滑抬高并左右轻摇 1.5 个周期
            lift = math.sin(math.pi * min(1.0, u / 0.15)) if u < 0.15 else (math.sin(math.pi * (1.0 - (u - 0.85) / 0.15)) if u > 0.85 else 1.0)
            dx = round(78.0 * math.sin(u * math.tau * 1.45) * lift)
            dy = round(-42.0 * lift)
            nx = self.drag_origin.x() + dx
            ny = self.drag_origin.y() + dy
            vx = 240.0 * math.cos(u * math.tau * 1.45) * lift
            pet.carry_velocity = QPointF(vx, 0.0)
            pet.move(nx, ny)
            pet.world_x = float(nx)
            if not self.dry_run:
                QCursor.setPos(pet.frameGeometry().center().x(), pet.frameGeometry().top() + round(pet.height() * 0.24))

        self.drag_timer = QTimer()
        self.drag_timer.setInterval(16)
        self.drag_timer.timeout.connect(_tick)
        self.drag_timer.start()

    def _kick_qq_music_play(self):
        """开场启动配乐：默认切到下一首从 0:00 第一拍精准起播（用户提前停在上一首即可）；若切后未播自动补发 play。"""
        if self.dry_run:
            return
        if self.start_music == "next":
            self.c.music.controls.request("next")
            def _ensure_playing():
                if self.c.music.monitor.state != "playing":
                    self.c.music.controls.request("play")
            QTimer.singleShot(450, _ensure_playing)
        else:
            self.c.music.controls.request("play")

    def start(self, *, on_finished):
        self._on_finished = on_finished
        self.scene_start_at = time.monotonic()
        c = self.c
        pet = c.pet
        self._ensure_home()
        pet.show()
        pet.raise_()

        # 启动 QQ 音乐播放作为全程实录原声 BGM
        self._kick_qq_music_play()

        # =====================================================================
        # 第一幕（0.0s - 28.8s）：花间汉服 · 分层骨骼、物理弹簧与日常活人感绝活
        # =====================================================================
        def act1_open():
            self.sim_wall = datetime(2026, 12, 3, 14, 0, 0)
            self._set_clock("14:00", "花间汉服", theme="kimono")
            self._set_caption(
                "MikuDesktop · 你的全天候桌面初音伙伴",
                "真实驻留桌面 · 24 小时陪伴从午后开始",
                theme="kimono",
            )
            pet.perform_action("greet", manual=True, interrupt=True)
            pet.bubble.say("嗨！今天也由 Miku 在你的桌面上陪着你哦♪", 3.8)

        def act1_gaze_and_headpat():
            head = self._pet_head()
            if not self.dry_run:
                QCursor.setPos(head.x() - 260, head.y() + 20)
            self.cursor.glide_to(
                head, 1.25,
                on_done=lambda: (
                    pet.perform_action("headpat", manual=True, interrupt=True),
                    pet.bubble.say("嘿嘿，被摸头好开心～", 2.6),
                ),
            )

        def act1_lift():
            self._set_caption(
                "花间汉服 · 真分层 2D 骨骼与物理弹簧",
                "拎起甩尾、投喂零食、抱抱 fufu、接花瓣与吹风车",
                theme="kimono",
            )
            self._start_carry_sway(3.0)

        def act1_gift_candy():
            pet.receive_comfort("gift_candy")
            pet.bubble.say("哇，是草莓糖！甜滋滋的～", 2.8)

        def act1_hug_fufu():
            pet.comfort.kind = None
            pet.perform_action("hug_fufu", manual=True, interrupt=True)
            pet.bubble.say("抱紧软绵绵的 fufu 玩偶♪", 2.8)

        def act1_catch_petal():
            pet.interrupt_fufu(immediate=True)
            pet.comfort.kind = None
            pet.perform_action("catch_petal", manual=True, interrupt=True)
            pet.bubble.say("接住一片轻轻飘落的花瓣～", 3.2)

        def act1_blow_pinwheel():
            pet.interrupt_idle_choreography(immediate=True)
            pet.perform_action("blow_pinwheel", manual=True, interrupt=True)
            pet.bubble.say("呼——小风车转起来啦♪", 3.2)

        self._at(0.4, "第一幕：花间汉服招手问候", act1_open, key="act1_greet")
        self._at(4.6, "第一幕：目光跟随与摸头互动", act1_gaze_and_headpat, key="act1_headpat")
        self._at(8.6, "第一幕：物理拎起甩尾", act1_lift, key="act1_physics")
        self._at(12.4, "第一幕：投喂草莓糖", act1_gift_candy, key="act1_candy")
        self._at(16.0, "第一幕：怀抱 fufu 玩偶", act1_hug_fufu, key="act1_fufu")
        self._at(19.6, "第一幕：伸手接飘落花瓣", act1_catch_petal, key="act1_petal")
        self._at(24.2, "第一幕：轻吹旋转小风车", act1_blow_pinwheel, key="act1_pinwheel")

        # =====================================================================
        # 第二幕（28.8s - 45.8s）：桌面自主边缘探索（坐任务栏 / 顶边荡秋千 / 侧边悄悄探头）
        # =====================================================================
        def _prep_edge():
            pet.interrupt_idle_choreography(immediate=True)
            pet.interrupt_fufu(immediate=True)
            pet.comfort.kind = None
            pet.pending_action = "none"
            pet.action_busy_until = 0.0
            pet.cancel_edge_glide(snap_home=False)
            pet.leave_edge()
            pet.timer.setInterval(16)

        def act2_edge_sit():
            _prep_edge()
            scr = pet.screen() or self.app.primaryScreen()
            bar = screen_edge.taskbar_rect(scr)
            sit_x = max(self.area.left() + 360, self.home_x - 220)
            if not bar.isEmpty():
                sit_target = screen_edge.dock_target("sit", scr.geometry(), scr.availableGeometry(), QPoint(sit_x, pet.y()), pet.width(), bar)
            else:
                sit_target = QPoint(sit_x, self.area.bottom() - pet.height() + 4)
            pet.begin_auto_edge("sit", sit_target, scr.name(), time.monotonic())
            pet.bubble.say("坐到任务栏上晃晃脚歇一会儿～", 3.0)

        def act2_edge_swing():
            _prep_edge()
            scr = pet.screen() or self.app.primaryScreen()
            geo = scr.geometry()
            avail = scr.availableGeometry()
            bar = screen_edge.taskbar_rect(scr)
            # 选在屏幕顶边右侧干净天蓝色留白处，避开正中 Rainmeter 时钟！
            swing_x = max(avail.left() + 260, min(avail.right() - pet.width() - 220, int(avail.left() + avail.width() * 0.66)))
            swing_target = screen_edge.dock_target("swing", geo, avail, QPoint(swing_x, avail.top()), pet.width(), bar)
            pet.begin_auto_edge("swing", swing_target, scr.name(), time.monotonic())
            pet.bubble.say("去屏幕顶边荡会儿小秋千♪", 3.5)

        def act2_edge_peek():
            _prep_edge()
            scr = pet.screen() or self.app.primaryScreen()
            geo = scr.geometry()
            avail = scr.availableGeometry()
            bar = screen_edge.taskbar_rect(scr)
            peek_y = max(avail.top() + 240, min(avail.bottom() - pet.height() - 140, self.home_y - 160))
            peek_target = screen_edge.dock_target("right", geo, avail, QPoint(self.home_x, peek_y), pet.width(), bar)
            pet.begin_auto_edge("right", peek_target, scr.name(), time.monotonic())
            pet.bubble.say("悄悄从屏幕边缘探出头来看看你～", 3.6)

        def act2_edge_return():
            pet.begin_edge_return(time.monotonic())

        self._at(28.8, "第二幕：滑行坐上任务栏晃脚", act2_edge_sit, key="act2_sit")
        self._at(33.4, "第二幕：滑向屏幕顶边荡秋千", act2_edge_swing, key="act2_swing")
        self._at(39.0, "第二幕：滑向屏幕右侧悄悄探头", act2_edge_peek, key="act2_peek")
        self._at(44.4, "第二幕：自动滑回主舞台", act2_edge_return)

        # =====================================================================
        # 第三幕（45.8s - 77.6s）：二十四节气题字 · 实时天气 · 六大传统与西方节日全览
        # =====================================================================
        def _clear_stage_props():
            self._ensure_home()
            pet.interrupt_idle_choreography(immediate=True)
            pet.interrupt_fufu(immediate=True)
            pet.comfort.kind = None
            pet.pending_action = "none"
            pet.action_busy_until = 0.0
            pet.hand_fan.reset()
            pet.timer.setInterval(16)

        def act3_solar_spring():
            _clear_stage_props()
            # 2026-03-20 真实春分：触发樱花飘落景致 + 竖排毛笔题字「春分」
            self.sim_wall = datetime(2026, 3, 20, 14, 0, 0)
            c.ambience.update_calendar(self.sim_wall)
            c.ambience.season = "petals"
            c.sync_term_inscription(active_effect="petals")
            pet.perform_action("sway", manual=True, interrupt=True)
            pet.bubble.say("二十四节气 · 春分，樱花随风轻落♪", 3.4)

        def act3_rain_umbrella():
            _clear_stage_props()
            self.sim_wall = datetime(2026, 12, 3, 14, 0, 0)
            c.ambience.update_calendar(self.sim_wall)
            c.ambience.season = "rain"
            c.sync_term_inscription()
            pet.bubble.say("下雨啦，撑起青竹油纸伞听雨声♪", 3.4)

        def act3_heat_fan():
            c.ambience.umbrella = 0.0
            c.ambience.season = "heat"
            pet.pending_action = "none"
            pet.action_busy_until = 0.0
            pet.timer.setInterval(16)
            pet.bubble.say("35℃ 有点热乎乎的，轻摇团扇纳凉～", 3.2)

        def _show_festival(fkey: str, act_name: str, line: str):
            c.ambience.season = ""
            c.ambience.umbrella = 0.0
            pet.hand_fan.reset()
            c.sync_term_inscription()
            pet.set_festival(fkey)
            c.festival_scene.set_festival(fkey)
            pet.perform_action(act_name, manual=True, interrupt=True)
            pet.bubble.say(line, 2.6)

        def act3_clear_festival():
            pet.set_festival("")
            c.festival_scene.set_festival("")

        self._at(45.8, "第三幕：二十四节气春分樱花与竖排题字", act3_solar_spring, key="act3_solar")
        self._at(50.4, "第三幕：实时天气雨日撑青竹油纸伞", act3_rain_umbrella, key="act3_rain")
        self._at(54.8, "第三幕：35℃ 高温轻摇团扇", act3_heat_fan, key="act3_heat")
        self._at(58.8, "第三幕：春节限定装", lambda: _show_festival("new_year", "greet", "新春快乐！换上红金年节盛装拜年啦♪"), key="act3_fest_newyear")
        self._at(62.0, "第三幕：元宵节限定装", lambda: _show_festival("lantern_festival", "sway", "元宵佳节，提盏花灯共赏上元夜色～"), key="act3_fest_lantern")
        self._at(65.0, "第三幕：端午节限定装", lambda: _show_festival("dragon_boat", "hop", "端午安康，佩上艾草香囊元气满满！"), key="act3_fest_dragonboat")
        self._at(68.0, "第三幕：中秋节玉兔花灯", lambda: _show_festival("mid_autumn", "sway", "中秋月明，一起赏花灯吃月饼吧♪"), key="act3_fest_midautumn")
        self._at(71.0, "第三幕：万圣节暗夜南瓜装", lambda: _show_festival("halloween", "curious", "不给糖就捣蛋～万圣夜限定装扮登场！"), key="act3_fest_halloween")
        self._at(74.2, "第三幕：圣诞节限定装", lambda: _show_festival("christmas", "hop", "圣诞快乐！悄悄挂好了冬日圣诞袜♪"), key="act3_fest_christmas")
        self._at(77.2, "第三幕：恢复日常花间汉服", act3_clear_festival)

        # =====================================================================
        # 第四幕（77.6s - 104.2s）：深度陪伴五件套（AI伴聊 / 记忆手账 / 日程生日 / 每日花笺 / 番茄书桌 / 工作穿透）
        # =====================================================================
        def act4_open_chat():
            self.sim_wall = datetime(2026, 12, 3, 16, 30, 0)
            self._set_clock("16:30", "AI 陪伴", theme="kimono")
            c.open_chat()
            c.panel.tabs.setCurrentIndex(0)
            c.panel.resize(420, 470)
            c.panel.move(max(self.area.left() + 340, self.home_x - 465), max(self.area.top() + 170, self.home_y - 165))
            c.panel.input.setText("今天有点累，陪我专注学习一会儿吧")
            self._at_rel(0.65, c.panel.send)

        def act4_show_journal():
            if not c.panel.isVisible():
                c.open_chat()
            c.panel.tabs.setCurrentWidget(c.panel.journal)
            try:
                c.panel.journal.refresh()
            except Exception:
                pass
            pet.bubble.say("平时聊过的喜好和约定，Miku 都收进记忆手账啦♪", 3.4)

        def act4_show_agenda():
            c.panel.hide()
            c.open_agenda()
            ed = getattr(c.agenda_windows, "editor", None)
            if ed is not None:
                ed.resize(430, 440)
                ed.move(max(self.area.left() + 340, self.home_x - 470), max(self.area.top() + 180, self.home_y - 150))
                ed.raise_()
            pet.bubble.say("日程和重要纪念日都会按时在桌面提醒你哦", 3.4)
            # 顺带短暂展示 2 秒专属生日提醒预览卡，再在切入花笺前自动干净关闭，绝不滞留
            self._at_rel(1.6, lambda: c.agenda_windows.show_preview("miku_birthday"))

        def act4_daily_lot():
            c.agenda_windows.close_preview()
            c.agenda_windows.close_popup()
            ed = getattr(c.agenda_windows, "editor", None)
            if ed is not None:
                ed.hide()
            c.open_daily_lot()
            dlg = c.daily_lot_dialog
            if dlg is not None:
                dlg.move(max(self.area.left() + 360, self.home_x - 445), max(self.area.top() + 180, self.home_y - 140))
                btn = dlg.draw_button
                target = btn.mapToGlobal(btn.rect().center())
                self.cursor.glide_to(target, 0.55, on_done=dlg.start_draw)

        def act4_focus_mode():
            if c.daily_lot_dialog is not None:
                c.daily_lot_dialog.hide()
            self.sim_wall = datetime(2026, 12, 3, 19, 10, 0)
            self._set_clock("19:10", "专注读书", theme="kimono")
            c.pomodoro.start()
            c.focus_mini_bar.set_ambient_mode("study")

        def act4_work_passthrough():
            c.pomodoro.stop()
            c.toggle_work_mode()
            pet.bubble.say("已开启半透明点击穿透，写代码办公零干扰", 2.4)

        def act4_end_work():
            if pet.work_mode:
                c.toggle_work_mode()

        self._at(77.6, "第四幕：原生 AI 伴聊与气泡回复", act4_open_chat, key="act4_chat")
        self._at(83.0, "第四幕：切换记忆手账展示自动提炼记录", act4_show_journal, key="act4_journal")
        self._at(87.2, "第四幕：打开日程与生日提醒管理", act4_show_agenda, key="act4_agenda")
        self._at(91.4, "第四幕：抽取每日花笺", act4_daily_lot, key="act4_lot")
        self._at(96.2, "第四幕：番茄钟专注书桌与暖黄台灯", act4_focus_mode, key="act4_pomodoro")
        self._at(101.0, "第四幕：工作模式半透明鼠标穿透", act4_work_passthrough, key="act4_work")
        self._at(103.8, "第四幕：退出工作穿透模式", act4_end_work)

        # =====================================================================
        # 第五幕（104.2s - 140.4s）：双皮肤 QQ 音乐深度联动 + 20:00 自动睡衣与 4K 动作秀
        # =====================================================================
        def _enter_music_mode():
            c.music.sync._dismissed = False
            c.music.sync.singing = False
            c.music.sync._status = "unknown"
            self.allow_qq_follow = True
            if self.dry_run:
                c.music.monitor._set_state("playing", TrackInfo("ミラーミラー (feat. Hatsune Miku, Kasane Teto)", 104.0, 165.0, 1.0))
                c.music.controls.capabilities_changed.emit({"previous", "next", "play", "pause", "volume"})
                c.music.controls.volume_changed.emit(65)
            else:
                if c.music.monitor.state != "playing":
                    c.music.controls.request("play")
                c.music.on_playback_changed("playing")
                if c.active_mode != "sing":
                    c.select_companion_mode("sing")
                    c.music.sync.singing = True
            c.music.sync_player_theme()
            c.sync_mini_player()
            if c.mini_player is not None:
                c.mini_player.raise_()
                c.music.controls.refresh()

        def act5_hanfu_music():
            self.sim_wall = datetime(2026, 12, 3, 17, 30, 0)
            c.sync_skin_schedule(self.sim_wall)
            _enter_music_mode()

        def act5_exit_hanfu_music_1959():
            self.allow_qq_follow = False
            c.music.dismiss()
            c.music.mini_pause_until = 0.0
            c.sync_mini_player()
            self.sim_wall = datetime(2026, 12, 3, 19, 59, 0)

        def act5_auto_pajama():
            self.sim_wall = datetime(2026, 12, 3, 20, 0, 0)
            c.sync_skin_schedule(self.sim_wall)
            pet.bubble.say("晚上八点啦！自动换上软绵绵的居家睡衣放松一下♪", 2.8)

        def act5_show_picker():
            c.open_action_picker()
            if c.action_picker is not None:
                c.action_picker.move(max(self.area.left() + 360, self.home_x - 420), max(self.area.top() + 200, self.home_y - 100))

        def _play_mv(act_key: str):
            if c.action_picker is not None and c.action_picker.isVisible():
                c.action_picker.hide()
            c.play_pet_action(act_key)

        def act5_pajama_qq_sing():
            pet.stop_pajama_action(immediate=True)
            self.sim_wall = datetime(2026, 12, 3, 21, 30, 0)
            # 先锁定当前曲目为「拿麦唱歌」，等切歌瞬间再锁死为「戴墨镜打 DJ 搓盘」
            if pet.pajama_renderer is not None:
                self._orig_pick_music = getattr(self, "_orig_pick_music", pet.pajama_renderer.pick_music_action)
                pet.pajama_renderer.pick_music_action = lambda *, rng=None, action_key=None: self._orig_pick_music(
                    action_key=action_key or "mv_singing"
                )
                self._orig_pick_music(action_key="mv_singing")
            _enter_music_mode()

        def act5_pajama_skip_to_dj():
            # 锁死切歌后的所有 reroll 一律返回 mv_dj，彻底杜绝 on_mini_command + on_track_changed 双重 reroll 把 DJ 覆盖回唱歌！
            if pet.pajama_renderer is not None:
                orig = getattr(self, "_orig_pick_music", pet.pajama_renderer.pick_music_action)
                pet.pajama_renderer.pick_music_action = lambda *, rng=None, action_key=None: orig(action_key="mv_dj")
            mini = c.mini_player
            if mini is not None and mini.isVisible():
                btn = mini.next
                target = btn.mapToGlobal(btn.rect().center())
                def _do_next():
                    if self.dry_run:
                        c.music.on_mini_command("next")
                        c.music.monitor._set_state("playing", TrackInfo("PARTY ROCK ETERNITY - 八王子P", 1.0, 172.0, 1.0))
                    else:
                        if btn.isEnabled():
                            btn.click()
                        else:
                            c.music.controls.request("next")
                        c.music.reroll_pajama_music_action()
                self.cursor.glide_to(target, 0.65, on_done=_do_next)
            else:
                c.music.reroll_pajama_music_action()

        self._at(104.2, "第五幕：花间汉服专属 QQ 音乐与青竹迷你播放器", act5_hanfu_music, key="act5_hanfu_music")
        self._at(110.0, "第五幕：19:59 准备晚间换装", act5_exit_hanfu_music_1959, key="act5_pre_pajama")
        self._at(111.2, "第五幕：20:00 自动切换居家睡衣", act5_auto_pajama, key="act5_auto_pajama")
        self._at(114.4, "第五幕：居家睡衣 MV 九宫格点播面板", act5_show_picker, key="act5_picker")
        self._at(117.4, "第五幕：4K 动作 - 干饭时间", lambda: _play_mv("mv_eating"), key="act5_mv_eating")
        self._at(121.2, "第五幕：4K 动作 - 怀抱撸黑猫", lambda: _play_mv("mv_pet_cat"), key="act5_mv_petcat")
        self._at(125.0, "第五幕：4K 动作 - 趴着打游戏", lambda: (_play_mv("mv_gaming"), c.music.controls.refresh()), key="act5_mv_gaming")
        self._at(128.6, "第五幕：居家睡衣淡紫星月播放器 + 拿麦唱歌", act5_pajama_qq_sing, key="act5_pajama_sing")
        self._at(133.8, "第五幕：实机点击下一首 → 必现戴星星墨镜打 DJ 搓盘", act5_pajama_skip_to_dj, key="act5_pajama_dj")

        # =====================================================================
        # 第六幕 & 尾声（140.4s - 155.8s）：00:00 揉眼入睡 -> 被窝甜睡 -> 08:00 晨光苏醒
        # =====================================================================
        def act6_bedtime():
            self.allow_qq_follow = False
            c.music.dismiss()
            c.music.mini_pause_until = 0.0
            c.sync_mini_player()
            c.last_sleep_check = datetime(2026, 12, 3, 23, 59, 59)
            self.sim_wall = datetime(2026, 12, 4, 0, 0, 1)
            c.check_sleep_schedule(time.monotonic())
            c.sync_skin_schedule(self.sim_wall)

        def act6_wake_hanfu():
            self.sim_wall = datetime(2026, 12, 4, 8, 0, 1)
            c.check_sleep_schedule(time.monotonic())
            c.sync_skin_schedule(self.sim_wall)

        def act6_finale_wave():
            if c.transition_kind:
                c.finish_sleep_transition()
            pet.perform_action("greet", manual=True, interrupt=True)
            pet.bubble.say("早安！今天也要元气满满哦♪", 3.0)

        self._at(140.4, "第六幕：00:00 揉眼打哈欠过渡 → 钻进青莲被窝安睡", act6_bedtime, key="act6_sleep")
        self._at(150.2, "第六幕：08:00 伸懒腰起床换回花间汉服", act6_wake_hanfu, key="act6_wake")
        self._at(153.2, "尾声：晨光招手定格收尾", act6_finale_wave, key="act6_finale")
        self._at(155.8, "录制收官", self.finish)

    def finish(self):
        self.scene_end_at = time.monotonic()
        self._esc_timer.stop()
        self.cursor.stop()
        if self.drag_timer is not None:
            self.drag_timer.stop()
        for t in self.timers:
            t.stop()
        self.timers.clear()
        self.caption.hide()
        self.clock_badge.hide()
        self.c.shutdown()
        self.app.removeNativeEventFilter(self.c.hotkey)
        for w in (
            self.caption, self.clock_badge,
            self.c.pet.bubble, self.c.pet, self.c.panel, self.c.menu,
            self.c.action_picker, self.c.motion_preview, self.c.daily_lot_dialog,
            self.c.focus_dialog, getattr(self.c.agenda_windows, "editor", None),
        ):
            if w is not None:
                try:
                    w.hide()
                    w.deleteLater()
                except Exception:
                    pass
        self.c.deleteLater()
        if self._on_finished is not None:
            cb = self._on_finished
            self._on_finished = None
            QTimer.singleShot(150, cb)

    def cleanup_temp(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)


def run(args) -> int:
    if args.dry_run:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    out_dir = Path(args.output).resolve().parent
    out_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = Path(args.output).resolve()

    guard = DesktopStageGuard(enabled=not args.dry_run)
    work_dir = Path(tempfile.mkdtemp(prefix="miku_demo_cap_"))
    capture = MediaCaptureSession(work_dir, fps=args.fps, out_w=args.width, out_h=args.height)
    director: DemoDirector | None = None

    if not args.dry_run:
        print("=" * 68)
        print("  MikuDesktop 终极完全体 · 六幕纯净大片 60fps 全自动实录")
        print(f"  输出母带：{out_mp4}")
        print(f"  时间轴表：{out_mp4.with_suffix('.timeline.json')}")
        print("  画面模式：" + ("纯净大片模式（关闭旧字幕/旧徽章，供后期极客剪辑）" if args.clean_stage else "带实时字幕与徽章"))
        if args.start_music == "next":
            print("  音乐提示：请确保 QQ 音乐停在目标曲目的「上一首」，开录瞬间自动切歌从 0:00 起播！")
        print("  全程约 2 分 36 秒（含荡秋千/探头/六节日/节气/双播放器/实机 DJ），期间请勿动键鼠；Esc 可中止。")
        print("=" * 68)
        for sec in (3, 2, 1):
            print(f"  倒计时 {sec} ...", flush=True)
            time.sleep(1.0)

    try:
        guard.enter()
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        director = DemoDirector(
            app,
            dry_run=args.dry_run,
            speed=args.speed,
            start_music=args.start_music,
            clean_stage=args.clean_stage,
        )
        if not args.dry_run:
            # 提前预热 QQ 音乐播控进程，让开录 t=0 瞬间切歌零冷启动延迟！
            director.c.music.controls.refresh()
            app.processEvents()
            time.sleep(0.55)
            app.processEvents()
            capture.start()
            time.sleep(0.25)

        def _on_done():
            app.quit()

        director.start(on_finished=_on_done)
        app.exec()

        if not args.dry_run:
            capture.stop()
    finally:
        guard.restore()
        if director is not None:
            director.cleanup_temp()

    if args.dry_run:
        assert director is not None
        shutil.rmtree(work_dir, ignore_errors=True)
        if director.errors:
            print(f"[dry-run] 发现 {len(director.errors)} 处异常！", file=sys.stderr)
            return 1
        print(f"[dry-run] 全部 {len(director.events_log)} 个分镜节点 0 报错演练通过！")
        for item in director.events_log:
            print("  -", item)
        return 0

    if director is not None and director.aborted:
        print("[director] 已中止录制，桌面已恢复原状。")
        shutil.rmtree(work_dir, ignore_errors=True)
        return 2

    print("\n[post] 正在裁剪头尾、封装 60fps 高清纯净母带 MP4 并写出毫秒级 timeline.json...")
    trim_start = max(0.0, (director.scene_start_at - capture.started_at) if director else 0.0)
    total_dur = max(5.0, (director.scene_end_at - director.scene_start_at) if director else 156.0)
    capture.finalize_mp4(out_mp4, trim_start=trim_start, duration=total_dur)

    # 写出精确时间轴与实时窗口坐标清单（供后期剪辑引擎 0 误差追踪运镜）
    timeline_path = out_mp4.with_suffix(".timeline.json")
    if director is not None:
        meta = {
            "video": str(out_mp4),
            "width": args.width,
            "height": args.height,
            "fps": args.fps,
            "clean_stage": bool(args.clean_stage),
            "duration": round(total_dur, 3),
            "screen_area": [
                director.area.x(), director.area.y(), director.area.width(), director.area.height()
            ],
            "events": director.timeline_records,
        }
        timeline_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # 输出质检摘要
    size_mb = out_mp4.stat().st_size / (1024 * 1024)
    print("=" * 68)
    print(f"  录制完成！母带已保存：{out_mp4}")
    print(f"  时间轴表：{timeline_path}（记录 {len(director.timeline_records) if director else 0} 个精确镜头锚点）")
    print(f"  文件大小：{size_mb:.2f} MB | 时长约：{total_dur:.1f}s | 录屏管线：{capture.capture_mode}")
    print("=" * 68)
    shutil.rmtree(work_dir, ignore_errors=True)
    if os.name == "nt":
        try:
            os.startfile(str(out_mp4.parent))
        except OSError:
            pass
    return 0


def main_cli() -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    default_out = ROOT / "demo_video" / f"MikuDesktop_完全体母带_{stamp}.mp4"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=default_out)
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1200)
    parser.add_argument("--dry-run", action="store_true", help="离线加速演练全部六幕分镜，不录屏不最小化窗口")
    parser.add_argument("--speed", type=float, default=15.0, help="dry-run 模式加速倍率")
    parser.add_argument("--start-music", choices=("next", "play"), default="next", help="开场起播方式：next=切下一首从0:00精准开播（默认），play=直接继续播放")
    parser.add_argument("--show-overlays", dest="clean_stage", action="store_false", help="显示旧版屏幕字幕与右上徽章（默认纯净大片模式不显示）")
    parser.set_defaults(clean_stage=True)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main_cli())

"""Launch the user's Miku playlist in the official Windows QQ Music client."""
import ntpath
import os
from pathlib import Path
import re

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from app_paths import app_root


_LOCAL_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_playlist_name(playlist_name) -> str:
    """清洗歌单名中的控制字符并限长；空串回退默认歌单 'Miku'。"""
    if not isinstance(playlist_name, str):
        return "Miku"
    cleaned = _CONTROL_CHARS_RE.sub("", playlist_name).strip()
    if not cleaned:
        return "Miku"
    return cleaned[:128]


def _is_safe_local_drive_path(text: str) -> bool:
    """校验路径语法为本机盘符绝对路径，严禁 '-' 开关、UNC (\\\\server\\share) 与设备路径。"""
    if not text or _CONTROL_CHARS_RE.search(text):
        return False
    if text.startswith("-"):
        return False
    if text.startswith(("\\\\", "//")) or text.lower().startswith("file:"):
        return False
    if not _LOCAL_DRIVE_PATH_RE.match(text):
        return False
    drive, _ = ntpath.splitdrive(text)
    if not re.fullmatch(r"[A-Za-z]:", drive):
        return False
    return True


def _resolve_local_qq_exe(candidate: Path) -> str | None:
    """确认路径指向本机磁盘中真实存在的 QQMusic.exe，且解析链接后未逃逸到 UNC/远程路径。"""
    raw = str(candidate)
    if not _is_safe_local_drive_path(raw):
        return None
    try:
        resolved = os.path.realpath(raw)
    except OSError:
        return None
    if not _is_safe_local_drive_path(resolved):
        return None
    target = Path(resolved)
    if not target.is_file():
        return None
    if target.suffix.lower() != ".exe" or target.name.lower() != "qqmusic.exe":
        return None
    return str(target)


def validate_qq_music_path(raw_path, *, require_exists=True):
    """校验自定义 QQ 音乐路径，返回 ``(ok, normalized_path, error_message)``。

    - 留空返回 ``(True, "", "")``，表示交由本机自动探测。
    - 拒绝以 ``-`` 开头的开关注入、``\\\\server\\share`` / ``//server/share`` UNC 远程路径、
      设备路径（``\\\\?\\`` / ``\\\\.\\``）、相对路径、非 ``.exe`` 及非 ``QQMusic.exe`` 文件。
    """
    if raw_path is None:
        return True, "", ""
    if not isinstance(raw_path, str):
        return False, "", "QQ 音乐路径无效，仅允许本机磁盘中存在的 QQMusic.exe 绝对路径。"
    if _CONTROL_CHARS_RE.search(raw_path):
        return False, "", "QQ 音乐路径包含非法控制字符，已拒绝启动。"
    trimmed = raw_path.strip()
    if len(trimmed) >= 2 and trimmed[0] == '"' and trimmed[-1] == '"':
        trimmed = trimmed[1:-1].strip()
    if not trimmed:
        return True, "", ""
    if trimmed.startswith("-"):
        return False, "", "QQ 音乐路径不能以 '-' 开头，已拦截异常参数。"
    if trimmed.startswith(("\\\\", "//")) or trimmed.lower().startswith("file:"):
        return False, "", "安全限制：禁止使用网络共享（UNC）或远程路径启动 QQ 音乐。"
    if not _is_safe_local_drive_path(trimmed):
        return False, "", "安全限制：仅允许使用本机磁盘盘符开头的 QQMusic.exe 绝对路径。"

    if not require_exists:
        norm = ntpath.normpath(trimmed)
        if not _is_safe_local_drive_path(norm):
            return False, "", "安全限制：仅允许使用本机磁盘盘符开头的 QQMusic.exe 绝对路径。"
        name = ntpath.basename(norm).lower()
        if not name.endswith(".exe") or name != "qqmusic.exe":
            return False, "", "QQ 音乐路径必须指向本机 QQMusic.exe 可执行文件。"
        return True, norm, ""

    path_obj = Path(trimmed)
    direct = _resolve_local_qq_exe(path_obj)
    if direct:
        return True, direct, ""

    # 兼容用户填写本机 QQMusic 安装目录，但仅在解析出真实本机 QQMusic.exe 时放行。
    if path_obj.is_dir():
        try:
            dir_real = os.path.realpath(str(path_obj))
        except OSError:
            dir_real = ""
        if _is_safe_local_drive_path(dir_real):
            base = Path(dir_real)
            direct_in_dir = _resolve_local_qq_exe(base / "QQMusic.exe")
            if direct_in_dir:
                return True, direct_in_dir, ""
            try:
                subs = sorted(
                    (p for p in base.iterdir() if p.is_dir() and p.name.lower().startswith("qqmusic")),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
            except OSError:
                subs = []
            for sub in subs:
                found = _resolve_local_qq_exe(sub / "QQMusic.exe")
                if found:
                    return True, found, ""

    return False, "", "未在本机找到有效的 QQMusic.exe，请填写本机磁盘中存在的 QQMusic.exe 绝对路径。"


class QQPlaylistLauncher(QObject):
    finished = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._process = None
        self._closed = False
        self._playlist_name = "Miku"
        self.last_error = ""
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._timed_out)

    def start(self, *, qq_music_path="", playlist_name="Miku"):
        self.last_error = ""
        if self._closed or self._process is not None or os.name != "nt":
            return False
        ok, safe_path, err = validate_qq_music_path(qq_music_path, require_exists=True)
        if not ok:
            self.last_error = err
            return False
        self._playlist_name = sanitize_playlist_name(playlist_name)
        process = QProcess(self)
        self._process = process
        process.finished.connect(lambda *_: self._complete(process))
        process.errorOccurred.connect(
            lambda error: self._complete(process) if error == QProcess.ProcessError.FailedToStart else None)

        # 通过进程环境变量传递歌单名与已校验路径，杜绝 PowerShell 将 '-' 前缀值解析为命名开关。
        env = QProcessEnvironment.systemEnvironment()
        env.insert("MIKU_PLAYLIST_NAME", self._playlist_name)
        if safe_path:
            env.insert("MIKU_QQ_MUSIC_PATH", safe_path)
        else:
            env.remove("MIKU_QQ_MUSIC_PATH")
        process.setProcessEnvironment(env)

        engine = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = app_root() / "tools" / "open_qq_playlist.ps1"
        args = [
            "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-ExecutionPolicy", "RemoteSigned", "-File", str(script),
            "-Diagnostic",
        ]
        process.start(str(engine), args)
        self._timeout.start(23000)
        return True

    def _complete(self, process):
        if self._process is not process:
            return
        self._timeout.stop()
        self._process = None
        code = bytes(process.readAllStandardOutput()).decode("ascii", errors="ignore").strip()
        process.deleteLater()
        pname = self._playlist_name
        errors = {
            "invalid_path": "QQ 音乐路径无效，仅允许本机磁盘中存在的 QQMusic.exe 绝对路径。",
            "not_installed": "未找到 QQ 音乐 Windows 客户端，可在「陪伴设置」中手动填写 QQMusic.exe 路径。",
            "no_window": "QQ 音乐未能打开主窗口。",
            "no_library": "QQ 音乐当前窗口未显示歌单侧栏。",
            "no_playlist": f"请确认 QQ 音乐已登录，并且自建歌单里有名为「{pname}」的歌单（可在「陪伴设置」修改歌单名）。",
            "ambiguous": f"找到多个同名「{pname}」歌单，无法确定要播放哪一个。",
            "covered": "QQ 音乐未能确认目标控件的位置。",
            "delivery_failed": "QQ 音乐未接受歌单播放指令。",
            "no_button": f"找到了歌单，未能确认「{pname}」歌单页上的「播放全部」。",
            "library_hidden": "QQ 音乐没有从歌曲详情或精简窗口返回歌单页。",
        }
        ok = code == "submitted"
        if ok:
            message = f"已向 QQ 音乐提交「{pname}」歌单播放。"
        elif code in errors:
            message = errors[code]
        elif re.fullmatch(r"client_error:[a-z.]{1,40}:[A-Za-z0-9_]{1,80}:[0-9A-F]{8}:[A-Za-z0-9_]{1,100}", code):
            _, stage, error, hresult, method = code.split(":")
            message = f"QQ 音乐打开 Miku 歌单失败（{stage} / {method}，{error} 0x{hresult}）。"
        elif process.error() == QProcess.ProcessError.FailedToStart:
            message = "启动 QQ 音乐歌单助手失败。"
        else:
            message = f"QQ 音乐歌单助手未返回有效结果（退出码 {process.exitCode()}）。"
        if not ok:
            details = bytes(process.readAllStandardError()).decode("ascii", errors="ignore").strip()
            match = re.fullmatch(r"stage=([a-z.]{1,40}) result=[a-z_]{1,40} route=([a-z0-9.,]{0,400})", details)
            if match:
                message += f"（{match[1]} / {match[2] or 'start'}）"
        self.finished.emit(ok, message)

    def _timed_out(self):
        if self._process is not None:
            self.cancel()
            self.finished.emit(False, "等待 QQ 音乐打开 Miku 歌单超时。")

    def cancel(self):
        self._timeout.stop()
        process, self._process = self._process, None
        if process is not None:
            process.finished.connect(process.deleteLater)
            if process.state() == QProcess.ProcessState.NotRunning:
                process.deleteLater()
            else:
                process.kill()

    def close(self):
        self._closed = True
        process = self._process
        self.cancel()
        if process is not None and process.state() != QProcess.ProcessState.NotRunning:
            process.waitForFinished(750)

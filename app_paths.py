"""统一解析源码运行与 PyInstaller 冻结 EXE 运行时的应用根目录、可写数据目录与启动错误日志。"""
import os
from pathlib import Path
import sys
import tempfile
import uuid


def app_root() -> Path:
    """返回应用根目录：打包为 EXE 后指向可执行文件所在目录，源码运行指向项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _probe_writable_dir(target: Path) -> bool:
    """尝试创建目标目录并以写删探针文件验证实际写权限。"""
    probe = None
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / f".miku_write_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        probe.write_bytes(b"ok")
        probe.unlink()
        return True
    except OSError:
        if probe is not None:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def _local_appdata_data_dir() -> Path:
    base = (os.environ.get("LOCALAPPDATA") or "").strip()
    root = Path(base) if base else (Path.home() / "AppData" / "Local")
    return root / "MikuDesktop" / "data"


def resolve_data_dir(preferred) -> tuple[Path, bool]:
    """解析实际可写的数据目录，返回 ``(actual_path, fell_back)``。

    优先使用 ``preferred``；若目标位置只读或无写入权限（例如解压在 Program Files），
    依次回退到 ``%LOCALAPPDATA%\\MikuDesktop\\data`` 与系统临时目录 ``MikuDesktop\\data``。
    """
    preferred_path = Path(preferred)
    if _probe_writable_dir(preferred_path):
        return preferred_path, False

    local_fallback = _local_appdata_data_dir()
    if _probe_writable_dir(local_fallback):
        return local_fallback, True

    temp_fallback = Path(tempfile.gettempdir()) / "MikuDesktop" / "data"
    _probe_writable_dir(temp_fallback)
    return temp_fallback, True


def write_startup_error_log(preferred_root, text) -> Path | None:
    """优先将启动异常日志写入应用 data 目录，失败时回退到系统临时目录，绝不抛出二次异常。"""
    content = str(text)
    candidates = (
        Path(preferred_root) / "data" / "startup-error.log",
        Path(tempfile.gettempdir()) / "MikuDesktop-startup-error.log",
    )
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return path
        except OSError:
            continue
    return None

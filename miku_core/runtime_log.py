# -*- coding: utf-8 -*-
"""应用运行期脱敏滚动日志（纯标准库，严格零 PySide6 顶层导入）。

能力与隐私边界：
- RotatingFileHandler（2MB × 2 备份，UTF-8，delay=True），只读目录自动回退
  %LOCALAPPDATA%\\MikuDesktop\\data\\runtime.log，仍不可写静默降级 NullHandler，永不阻塞启动；
- RedactingFilter + sanitize_log_text 强力脱敏所有 API 密钥、Bearer/X-Miku-Token、DPAPI、
  本机用户名、用户主目录、项目根目录及敏感本地开发路径；
- install_runtime_logging 挂接 sys.excepthook、threading.excepthook 与可选 Qt 消息钩子；
- log_exception_throttled 按 (logger_name, key) 做时间窗节流，避免高频轮询异常刷爆日志。
"""
from __future__ import annotations

import logging
import logging.handlers
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import traceback
from typing import Any
import uuid


LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 2
ROOT_LOGGER_NAME = "miku"

# ---- 静态密钥与敏感路径脱敏正则（支持中文紧邻，不依赖 \b 词边界） ----
_RE_BEARER = re.compile(r"(?i)(?<![A-Za-z0-9_])(Bearer\s+)[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）]+")
_RE_X_MIKU_TOKEN = re.compile(r"(?i)(?<![A-Za-z0-9_-])(X-Miku-Token\s*[:=]\s*)[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）]+")
_RE_API_KEY_KV = re.compile(r"(?i)(?<![A-Za-z0-9_])(api[_-]?key\s*[:=]\s*)[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）&]+")
_RE_SK_PROJ = re.compile(r"(?<![A-Za-z0-9_])sk-proj-[A-Za-z0-9_-]{8,}")
_RE_SK = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{6,}")
_RE_AIZA = re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{10,}")
_RE_DPAPI = re.compile(r"(?i)(?<![A-Za-z0-9_])dpapi:[A-Za-z0-9+/=]{6,}")
_RE_JWT = re.compile(r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_RE_GH_TOKEN = re.compile(r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{10,}")

# 本机敏感目录与用户目录正则
_RE_USERS_DIR = re.compile(r"(?i)(?:(?:[A-Za-z]:)?[\\/]+)?(?<![A-Za-z0-9_])Users[\\/]+[^\\/\s\"'<>|，。！？；;]+")
_RE_POSIX_HOME_DIR = re.compile(r"(?<![A-Za-z0-9_])/home/[^/\s\"'<>|，。！？；;]+")
_RE_MIKU_BOT_PATH = re.compile(r"(?i)[A-Za-z]:[\\/]+(?:[^\s\"'<>|，。！？；;]*?[\\/])?Miku_bot(?:[\\/][^\s\"'<>|，。！？；;]*)?")
_RE_SING_LAB_PATH = re.compile(r"(?i)(?:[A-Za-z]:[\\/]+[^\s\"'<>|，。！？；;]*?[\\/])?Miku_Sing_Lab(?:[\\/][^\s\"'<>|，。！？；;]*)?")
_RE_ANTIGRAVITY_PATH = re.compile(r"(?i)(?:[A-Za-z]:[\\/]+[^\s\"'<>|，。！？；;]*?[\\/])?Antigravity_Workspace(?:[\\/][^\s\"'<>|，。！？；;]*)?")

_INSTALL_LOCK = threading.Lock()
_ACTIVE_LOG_PATH: Path | None = None
_MANAGED_HANDLER: logging.Handler | None = None
_ORIG_SYS_EXCEPTHOOK: Any = sys.excepthook
_ORIG_THREADING_EXCEPTHOOK = getattr(threading, "excepthook", None)
_HOOKS_INSTALLED = False
_QT_HANDLER_INSTALLED = False
_IN_QT_MSG = threading.local()

_THROTTLE_LOCK = threading.Lock()
_THROTTLE_STATE: dict[tuple[str, str] | str, tuple[float, int]] = {}
_THROTTLE_MAX_KEYS = 256


def _project_root_variants() -> tuple[str, ...]:
    """收集当前应用根目录（正反斜杠双形式），用于剥离 traceback 中的本机仓库路径。"""
    roots: list[Path] = []
    try:
        roots.append(Path(__file__).resolve().parents[1])
    except Exception:
        pass
    if getattr(sys, "frozen", False) and sys.executable:
        try:
            roots.append(Path(sys.executable).resolve().parent)
        except Exception:
            pass
    variants: list[str] = []
    for r in roots:
        for text in (str(r), r.as_posix()):
            cleaned = text.rstrip("\\/")
            if cleaned and len(cleaned) >= 4:
                variants.append(cleaned)
    return tuple(dict.fromkeys(variants))


def _home_dir_variants() -> tuple[str, ...]:
    """动态收集当前环境 HOME / USERPROFILE / Path.home() 路径变体。"""
    raw_dirs: list[str] = []
    for env_key in ("USERPROFILE", "HOME"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            raw_dirs.append(val)
    try:
        raw_dirs.append(str(Path.home()))
    except Exception:
        pass
    variants: list[str] = []
    for item in raw_dirs:
        cleaned = item.rstrip("\\/")
        if len(cleaned) < 4:
            continue
        variants.append(cleaned)
        posix_form = cleaned.replace("\\", "/")
        if posix_form != cleaned:
            variants.append(posix_form)
    # 按长度降序优先替换更长前缀
    return tuple(sorted(dict.fromkeys(variants), key=len, reverse=True))


def _os_usernames() -> tuple[str, ...]:
    names: list[str] = []
    for env_key in ("USERNAME", "USER"):
        val = (os.environ.get(env_key) or "").strip()
        if len(val) >= 2:
            names.append(val)
    return tuple(dict.fromkeys(names))


def sanitize_log_text(text: object, *, extra_secrets: tuple[str, ...] = ()) -> str:
    """对日志文本与堆栈执行多轮严格脱敏，确保不含 API 密钥、令牌、用户名或本机敏感路径。"""
    if text is None:
        return ""
    cleaned = str(text)
    if not cleaned:
        return ""

    # 1) 显式传入的明文密钥优先抹除
    for secret in extra_secrets:
        sec = str(secret or "").strip()
        if len(sec) >= 4 and sec in cleaned:
            cleaned = cleaned.replace(sec, "[REDACTED]")

    # 2) 密钥、鉴权头与密文令牌
    cleaned = _RE_BEARER.sub(r"\1[REDACTED]", cleaned)
    cleaned = _RE_X_MIKU_TOKEN.sub(r"\1[REDACTED]", cleaned)
    cleaned = _RE_API_KEY_KV.sub(r"\1[REDACTED]", cleaned)
    cleaned = _RE_JWT.sub("[REDACTED_JWT]", cleaned)
    cleaned = _RE_SK_PROJ.sub("[REDACTED_KEY]", cleaned)
    cleaned = _RE_SK.sub("[REDACTED_KEY]", cleaned)
    cleaned = _RE_AIZA.sub("[REDACTED_KEY]", cleaned)
    cleaned = _RE_DPAPI.sub("[REDACTED_DPAPI]", cleaned)
    cleaned = _RE_GH_TOKEN.sub("[REDACTED_KEY]", cleaned)

    # 3) 特定敏感工作区与本地服务路径前缀
    cleaned = _RE_MIKU_BOT_PATH.sub("<LOCAL_BOT_DIR>", cleaned)
    cleaned = _RE_SING_LAB_PATH.sub("<LOCAL_SING_DIR>", cleaned)
    cleaned = _RE_ANTIGRAVITY_PATH.sub("<WORKSPACE_DIR>", cleaned)

    # 4) 用户主目录（含动态 env HOME / USERPROFILE 与通用 C:\Users\<name>）
    for home_var in _home_dir_variants():
        cleaned = re.sub(re.escape(home_var), "<USER_HOME>", cleaned, flags=re.IGNORECASE)
    cleaned = _RE_USERS_DIR.sub("<USER_HOME>", cleaned)
    cleaned = _RE_POSIX_HOME_DIR.sub("<USER_HOME>", cleaned)

    # 5) 项目根目录（剥离本机仓库绝对路径，保留相对文件名以便排查）
    for root_var in _project_root_variants():
        cleaned = re.sub(re.escape(root_var), "<APP_ROOT>", cleaned, flags=re.IGNORECASE)

    # 6) 兜底抹除独立出现的本机 USERNAME / USER
    for uname in _os_usernames():
        if uname.isascii():
            cleaned = re.sub(
                r"(?<![A-Za-z0-9_])" + re.escape(uname) + r"(?![A-Za-z0-9_])",
                "<USER>",
                cleaned,
                flags=re.IGNORECASE,
            )
        else:
            cleaned = cleaned.replace(uname, "<USER>")

    return cleaned


class RedactingFilter(logging.Filter):
    """强制挂接在 Handler 上的脱敏过滤器，覆盖消息正文、格式化参数、异常堆栈与栈信息。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = sanitize_log_text(rendered)
        record.args = ()

        if record.exc_info:
            try:
                exc_str = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            except Exception:
                exc_str = str(record.exc_info)
            record.exc_text = sanitize_log_text(exc_str)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = sanitize_log_text(record.exc_text)

        if record.stack_info:
            record.stack_info = sanitize_log_text(record.stack_info)

        return True


def _probe_log_target_writable(log_path: Path) -> bool:
    """在不创建空 runtime.log（保持 delay=True）的前提下探测目标日志路径是否可写。"""
    probe = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists():
            if log_path.is_dir():
                return False
            with open(log_path, "ab"):
                return True
        probe = log_path.parent / f".miku_log_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        if probe is not None:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def _fallback_log_path() -> Path:
    base = (os.environ.get("LOCALAPPDATA") or "").strip()
    if base:
        root = Path(base)
    else:
        try:
            root = Path.home() / "AppData" / "Local"
        except Exception:
            root = Path(tempfile.gettempdir())
    return root / "MikuDesktop" / "data" / "runtime.log"


def get_active_log_path() -> Path | None:
    """返回当前生效的 runtime.log 路径；若降级为 NullHandler 则返回 None。"""
    return _ACTIVE_LOG_PATH


def get_logger(name: str = "") -> logging.Logger:
    """获取位于 `miku.*` 命名空间下的子 Logger。"""
    clean = str(name or "").strip().lstrip(".")
    if not clean or clean == ROOT_LOGGER_NAME:
        return logging.getLogger(ROOT_LOGGER_NAME)
    if clean.startswith(f"{ROOT_LOGGER_NAME}."):
        return logging.getLogger(clean)
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{clean}")


def _make_formatter() -> logging.Formatter:
    return logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
    try:
        if exc_type is not None and not issubclass(exc_type, KeyboardInterrupt):
            get_logger("uncaught").critical(
                "未捕获主线程异常",
                exc_info=(exc_type, exc_value, exc_tb),
            )
    except Exception:
        pass
    if callable(_ORIG_SYS_EXCEPTHOOK):
        _ORIG_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)


def _threading_excepthook(args) -> None:
    try:
        exc_type = getattr(args, "exc_type", None)
        exc_value = getattr(args, "exc_value", None)
        exc_tb = getattr(args, "exc_traceback", None)
        thread = getattr(args, "thread", None)
        tname = getattr(thread, "name", "unknown") if thread is not None else "unknown"
        if exc_type is not None and not issubclass(exc_type, SystemExit):
            get_logger("thread").error(
                "后台线程未捕获异常（thread=%s）",
                tname,
                exc_info=(exc_type, exc_value, exc_tb),
            )
    except Exception:
        pass
    if callable(_ORIG_THREADING_EXCEPTHOOK):
        _ORIG_THREADING_EXCEPTHOOK(args)


def _install_qt_message_handler() -> bool:
    """延迟挂接 Qt 消息处理器：仅捕获 Warning/Critical/Fatal 并做防重入与脱敏。"""
    global _QT_HANDLER_INSTALLED
    if _QT_HANDLER_INSTALLED:
        return True
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except Exception:
        return False

    def _qt_handler(msg_type, _context, message):
        if getattr(_IN_QT_MSG, "active", False):
            return
        _IN_QT_MSG.active = True
        try:
            if msg_type == QtMsgType.QtFatalMsg:
                level = logging.CRITICAL
            elif msg_type == QtMsgType.QtCriticalMsg:
                level = logging.ERROR
            elif msg_type == QtMsgType.QtWarningMsg:
                level = logging.WARNING
            else:
                return
            text = sanitize_log_text(message or "")
            if not text:
                return
            # 对同类 Qt 警告做 30s 节流防止绘图/字体消息刷屏
            key = f"qt:{level}:{text[:64]}"
            now = time.monotonic()
            with _THROTTLE_LOCK:
                prev = _THROTTLE_STATE.get(key)
                if prev is not None and (now - prev[0]) < 30.0:
                    _THROTTLE_STATE[key] = (prev[0], prev[1] + 1)
                    return
                suppressed = prev[1] if prev is not None else 0
                if len(_THROTTLE_STATE) >= _THROTTLE_MAX_KEYS:
                    oldest_key = min(_THROTTLE_STATE, key=lambda k: _THROTTLE_STATE[k][0])
                    _THROTTLE_STATE.pop(oldest_key, None)
                _THROTTLE_STATE[key] = (now, 0)
            suffix = f" (suppressed={suppressed})" if suppressed > 0 else ""
            get_logger("qt").log(level, "%s%s", text[:400], suffix)
        except Exception:
            pass
        finally:
            _IN_QT_MSG.active = False

    try:
        qInstallMessageHandler(_qt_handler)
        _QT_HANDLER_INSTALLED = True
        return True
    except Exception:
        return False


def install_runtime_logging(
    data_dir: Path | str,
    *,
    install_qt: bool = True,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
) -> Path | None:
    """初始化运行期脱敏滚动日志系统，绝不因权限异常导致启动崩溃。"""
    global _ACTIVE_LOG_PATH, _MANAGED_HANDLER, _HOOKS_INSTALLED

    primary = Path(data_dir) / "runtime.log"
    fallback = _fallback_log_path()

    chosen: Path | None = None
    for candidate in (primary, fallback):
        if _probe_log_target_writable(candidate):
            chosen = candidate
            break

    with _INSTALL_LOCK:
        root_logger = logging.getLogger(ROOT_LOGGER_NAME)
        root_logger.setLevel(logging.INFO)
        root_logger.propagate = False

        if _MANAGED_HANDLER is not None:
            try:
                root_logger.removeHandler(_MANAGED_HANDLER)
                _MANAGED_HANDLER.close()
            except Exception:
                pass
            _MANAGED_HANDLER = None

        handler: logging.Handler
        if chosen is not None:
            try:
                handler = logging.handlers.RotatingFileHandler(
                    chosen,
                    maxBytes=max(1024, int(max_bytes)),
                    backupCount=max(0, int(backup_count)),
                    encoding="utf-8",
                    delay=True,
                )
                handler.setLevel(logging.INFO)
                handler.setFormatter(_make_formatter())
                handler.addFilter(RedactingFilter())
                _ACTIVE_LOG_PATH = chosen
            except OSError:
                handler = logging.NullHandler()
                _ACTIVE_LOG_PATH = None
        else:
            handler = logging.NullHandler()
            _ACTIVE_LOG_PATH = None

        root_logger.addHandler(handler)
        _MANAGED_HANDLER = handler

        if not _HOOKS_INSTALLED:
            sys.excepthook = _sys_excepthook
            if hasattr(threading, "excepthook"):
                threading.excepthook = _threading_excepthook
            _HOOKS_INSTALLED = True

        if install_qt:
            _install_qt_message_handler()

    return _ACTIVE_LOG_PATH


def shutdown_runtime_logging() -> None:
    """关闭并解绑当前托管的滚动日志 Handler（用于退出收口或测试清理）。"""
    global _ACTIVE_LOG_PATH, _MANAGED_HANDLER
    with _INSTALL_LOCK:
        root_logger = logging.getLogger(ROOT_LOGGER_NAME)
        if _MANAGED_HANDLER is not None:
            try:
                _MANAGED_HANDLER.flush()
            except Exception:
                pass
            try:
                root_logger.removeHandler(_MANAGED_HANDLER)
                _MANAGED_HANDLER.close()
            except Exception:
                pass
            _MANAGED_HANDLER = None
        _ACTIVE_LOG_PATH = None


def log_exception_throttled(
    logger_name: str,
    key: str,
    exc: BaseException | str,
    *,
    context: str = "",
    interval: float = 60.0,
) -> bool:
    """按 (logger_name, key) 节流记录脱敏 WARNING 日志，防止高频异常刷屏。

    调用方严禁通过 context 或 exc 传入用户聊天原文、转写文本或 API 密钥。
    返回 True 表示本次实际写入，False 表示处于节流窗口内已静默计数。
    """
    bucket = (str(logger_name or ROOT_LOGGER_NAME), str(key or "default"))
    now = time.monotonic()
    min_gap = max(0.0, float(interval))
    suppressed = 0

    with _THROTTLE_LOCK:
        prev = _THROTTLE_STATE.get(bucket)
        if prev is not None and min_gap > 0.0 and (now - prev[0]) < min_gap:
            _THROTTLE_STATE[bucket] = (prev[0], prev[1] + 1)
            return False
        if prev is not None:
            suppressed = prev[1]
        elif len(_THROTTLE_STATE) >= _THROTTLE_MAX_KEYS:
            oldest = min(_THROTTLE_STATE, key=lambda k: _THROTTLE_STATE[k][0])
            _THROTTLE_STATE.pop(oldest, None)
        _THROTTLE_STATE[bucket] = (now, 0)

    if isinstance(exc, BaseException):
        exc_type = type(exc).__name__
        exc_detail = sanitize_log_text(str(exc))[:240]
        err_repr = f"{exc_type}: {exc_detail}" if exc_detail else exc_type
    else:
        err_repr = sanitize_log_text(str(exc or ""))[:240]

    ctx = sanitize_log_text(context)[:120] if context else ""
    sup_note = f" (suppressed={suppressed})" if suppressed > 0 else ""
    if ctx:
        msg = f"[{bucket[1]}] {ctx} | {err_repr}{sup_note}"
    else:
        msg = f"[{bucket[1]}] {err_repr}{sup_note}"

    try:
        get_logger(logger_name).warning("%s", msg)
    except Exception:
        return False
    return True

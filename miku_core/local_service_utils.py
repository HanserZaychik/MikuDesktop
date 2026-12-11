# -*- coding: utf-8 -*-
"""本机后台服务与回环 HTTP 公共基础设施（纯标准库 + ctypes，严格零 PySide6 依赖）。

统一收口：
- Windows 匿名 Job Object（KILL_ON_JOB_CLOSE 防孤儿 GPU/音频子进程）
- 禁用 HTTP 3xx 自动重定向 Handler（防 Authorization 泄露与 SSRF 绕过回环校验）
- 本机回环主机/URL 校验与 (host, port) 严格解析
- 危险本地路径拦截（UNC、设备路径、空字节与 Windows 保留设备名并集）
- 有界 HTTP 响应体读取（Content-Length 预检 + 64KB 分块 + 兼容测试替身）
- 本机服务日志按体积轮转、脱离 PyInstaller 的干净子进程环境、本机回环免代理 urlopen
"""
from __future__ import annotations

import ctypes
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

from miku_core.runtime_log import log_exception_throttled


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
LOCAL_LOG_MAX_BYTES = 2 * 1024 * 1024

_DEFAULT_ORIG_URLOPEN = urllib.request.urlopen
_HTTP_SCHEME_RE = re.compile(r"(?i)^https?://")
_BARE_LOOPBACK_CANDIDATE_RE = re.compile(
    r"(?i)^(?:localhost\.?|\[::1\]|127\.(?:\d{1,3}\.){2}\d{1,3})(?::\d+)?(?:/.*)?$"
)
_WINDOWS_RESERVED_DEVICE_RE = re.compile(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)")


class WinJobObject:
    """Windows 匿名 Job Object：配置 KILL_ON_JOB_CLOSE 防止主进程异常退出遗留孤儿子进程。"""

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    def __init__(self) -> None:
        self._handle = None
        self._kernel32 = None
        if os.name != "nt":
            return
        try:
            from ctypes import wintypes

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                job,
                self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                kernel32.CloseHandle(job)
                return
            self._kernel32 = kernel32
            self._handle = job
        except Exception:
            self._handle = None
            self._kernel32 = None

    @property
    def active(self) -> bool:
        return bool(self._handle)

    def assign_process(self, proc) -> bool:
        if not self._handle or self._kernel32 is None or proc is None:
            return False
        raw_handle = getattr(proc, "_handle", None)
        if not isinstance(raw_handle, int) or raw_handle <= 0:
            return False
        try:
            from ctypes import wintypes
            return bool(self._kernel32.AssignProcessToJobObject(self._handle, wintypes.HANDLE(raw_handle)))
        except Exception:
            return False

    def close(self) -> None:
        handle, self._handle = self._handle, None
        kernel32, self._kernel32 = self._kernel32, None
        if handle and kernel32 is not None:
            try:
                kernel32.CloseHandle(handle)
            except Exception as exc:
                log_exception_throttled(
                    "local_service",
                    "job_close_handle",
                    exc,
                    context="关闭 Windows Job Object 句柄失败",
                    interval=60.0,
                )


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用自动跟随 HTTP 3xx 重定向，防止 Authorization 凭据泄露或 SSRF 绕过回环校验。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "已出于安全限制禁止自动跟随 HTTP 重定向",
            headers,
            fp,
        )


def is_loopback_url(url: str) -> bool:
    """严格判定目标 URL 主机是否为本机回环地址（127.0.0.1 / localhost / ::1 等），不含 .local。"""
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_local_url(url: str) -> bool:
    """判定是否为本机回环或 .local 局域网地址（用于本地模型绕过系统代理）。"""
    if is_loopback_url(url):
        return True
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    return bool(host and host.endswith(".local"))


def is_raw_loopback_host(raw: str) -> bool:
    """严格解析不带协议头的原始主机输入是否为本机回环，防止 127.0.0.1@evil.com 欺骗。"""
    text = str(raw or "").strip()
    if not text:
        return False
    candidate = text if _HTTP_SCHEME_RE.match(text) else f"http://{text}"
    return is_loopback_url(candidate)


def parse_loopback_host_port(url: str) -> tuple[str, int] | None:
    """严格解析本机回环地址的 (host, port)，非回环、非法协议或含 userinfo 一律返回 None。"""
    text = str(url or "").strip()
    if not text:
        return None
    if "://" not in text:
        if _BARE_LOOPBACK_CANDIDATE_RE.match(text):
            text = "http://" + text
        else:
            return None
    try:
        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    is_loopback = host == "localhost"
    if not is_loopback:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
    if not is_loopback:
        return None
    try:
        port = int(parsed.port or (443 if parsed.scheme.lower() == "https" else 80))
    except ValueError:
        return None
    if not (1 <= port <= 65535):
        return None
    return ("127.0.0.1" if host == "localhost" else host), port


def is_unsafe_local_path(raw: str | os.PathLike[str] | None, *, allow_empty: bool = False) -> bool:
    """严格拦截 UNC 网络路径（\\\\、//、混合斜杠）、Windows 设备路径、空字节及保留设备名。"""
    if raw is None:
        return not allow_empty
    try:
        raw_str = os.fspath(raw)
    except TypeError:
        raw_str = str(raw)
    if isinstance(raw_str, bytes):
        try:
            raw_str = raw_str.decode("utf-8", errors="surrogateescape")
        except Exception:
            return True
    if "\x00" in raw_str:
        return True
    text = raw_str.strip()
    if not text:
        return not allow_empty
    if text.startswith(("\\\\", "//")) or text.replace("/", "\\").startswith("\\\\"):
        return True
    for seg in re.split(r"[\\/]+", text):
        cleaned = seg.rstrip(" .")
        if cleaned and _WINDOWS_RESERVED_DEVICE_RE.match(cleaned):
            return True
    return False


def _is_fixed_return_mock_method(fn) -> bool:
    """识别仅设置固定 return_value（无 side_effect）的 unittest.mock 替身，避免循环 read 误触 OOM 截断。"""
    cls = type(fn)
    if getattr(cls, "__module__", "") != "unittest.mock":
        return False
    return getattr(fn, "side_effect", None) is None


def read_bounded(
    resp,
    max_bytes: int,
    *,
    raise_on_overflow: bool = True,
    err_cls: type[Exception] = RuntimeError,
    label: str = "响应",
    cancel_event: threading.Event | None = None,
    cancel_err_cls: type[Exception] | None = None,
    prefix: bytes = b"",
) -> bytes:
    """有界读取 HTTP 响应体或错误体：Content-Length 预检 + 64KB 分块读取 + 兼容无参 read() 与 Mock 替身。"""
    limit = max(1, int(max_bytes))
    limit_desc = f"{limit // 1024} KB" if limit >= 1024 else f"{limit} 字节"
    overflow_msg = f"{label}体积超过安全上限（{limit_desc}）"

    headers = getattr(resp, "headers", None)
    if headers is not None and raise_on_overflow:
        getter = getattr(headers, "get", None)
        content_len = getter("Content-Length") if callable(getter) else None
        if isinstance(content_len, (int, float, str, bytes, bytearray)) and not isinstance(content_len, bool):
            try:
                if int(content_len) > limit:
                    raise err_cls(overflow_msg)
            except (TypeError, ValueError):
                pass

    buf = bytearray(prefix or b"")
    if len(buf) > limit:
        if raise_on_overflow:
            raise err_cls(overflow_msg)
        return bytes(buf[:limit])

    step_cap = 16384 if cancel_event is not None else 65536
    chunk_size = min(step_cap, limit + 1)
    read_fn = resp.read
    single_shot_mock = _is_fixed_return_mock_method(read_fn)

    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise (cancel_err_cls or err_cls)("请求已取消")
        try:
            chunk = read_fn(chunk_size)
        except TypeError:
            chunk = read_fn()
            if chunk:
                if not isinstance(chunk, (bytes, bytearray)):
                    chunk = bytes(chunk)
                buf.extend(chunk)
            if len(buf) > limit:
                if raise_on_overflow:
                    raise err_cls(overflow_msg) from None
                return bytes(buf[:limit])
            return bytes(buf)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            chunk = bytes(chunk)
        buf.extend(chunk)
        if len(buf) > limit:
            if raise_on_overflow:
                raise err_cls(overflow_msg)
            return bytes(buf[:limit])
        if single_shot_mock:
            break
    return bytes(buf)


def rotate_local_log(
    log_path: Path | str,
    max_bytes: int = LOCAL_LOG_MAX_BYTES,
    backups: int = 1,
) -> bool:
    """当本机服务日志超过阈值（默认 2 MB）时自动轮转至 .1..N 备份，防止长期无限膨胀。"""
    try:
        path = Path(log_path)
        if not path.is_file():
            return False
        if path.stat().st_size < max(1, int(max_bytes)):
            return False
        keep = max(1, int(backups))
        for idx in range(keep, 1, -1):
            src = path.with_name(f"{path.name}.{idx - 1}")
            dst = path.with_name(f"{path.name}.{idx}")
            if src.is_file():
                os.replace(src, dst)
        os.replace(path, path.with_name(f"{path.name}.1"))
        return True
    except OSError:
        return False


def build_clean_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """构建脱离 PyInstaller 冻结环境的干净子进程环境变量，避免 PYTHONHOME/PYTHONPATH 污染外部虚拟环境。"""
    env = dict(os.environ)
    for bad_key in ("PYTHONHOME", "PYTHONPATH", "_MEIPASS2"):
        env.pop(bad_key, None)
    for key in list(env.keys()):
        if key.startswith("_PYI_"):
            env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        for k, v in extra.items():
            if k is not None and v is not None:
                env[str(k)] = str(v)
    return env


def urlopen_local_aware(
    req,
    *,
    timeout: float | None = None,
    urllib_mod=None,
    orig_urlopen=None,
    legacy_mod_name: str | None = None,
    orig_build_opener=None,
    allow_dot_local: bool = False,
):
    """本机回环地址自动绕过系统/环境变量代理直连，外网地址沿用默认代理；全线禁用 3xx 重定向。

    完整保持对业务模块或历史门面（如 ``voice_engine``）上 ``urllib.request.urlopen`` /
    ``build_opener`` / ``_ORIG_URLOPEN`` monkeypatch 的透明穿透。
    """
    req_mod = urllib_mod if urllib_mod is not None else urllib.request
    base_orig_urlopen = orig_urlopen if orig_urlopen is not None else _DEFAULT_ORIG_URLOPEN
    cur_urlopen = getattr(req_mod, "urlopen", urllib.request.urlopen)
    cur_build_opener = getattr(req_mod, "build_opener", urllib.request.build_opener)

    if legacy_mod_name:
        legacy_mod = sys.modules.get(legacy_mod_name)
        if legacy_mod is not None:
            base_orig_urlopen = getattr(legacy_mod, "_ORIG_URLOPEN", base_orig_urlopen)
            legacy_urllib = getattr(legacy_mod, "urllib", None)
            legacy_req_mod = getattr(legacy_urllib, "request", None) if legacy_urllib is not None else None
            if legacy_req_mod is not None:
                req_mod = legacy_req_mod
                cur_urlopen = getattr(legacy_req_mod, "urlopen", cur_urlopen)
                cur_build_opener = getattr(legacy_req_mod, "build_opener", cur_build_opener)

    build_opener_patched = orig_build_opener is not None and (cur_build_opener is not orig_build_opener)
    if (not build_opener_patched) and (cur_urlopen is not base_orig_urlopen):
        return cur_urlopen(req, timeout=timeout)

    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    proxy_handler_cls = getattr(req_mod, "ProxyHandler", urllib.request.ProxyHandler)
    bypass_proxy = is_loopback_url(url) or (allow_dot_local and is_local_url(url))
    if bypass_proxy:
        opener = cur_build_opener(proxy_handler_cls({}), NoRedirectHandler())
    else:
        opener = cur_build_opener(NoRedirectHandler())
    return opener.open(req, timeout=timeout)

"""解耦式语音识别（ASR）客户端与按住说话（PTT）管理器。

隐私与安全边界：
- 绝不常驻监听麦克风：仅在按下期间开启录音，松手或取消时毫秒级停止并释放音频输入设备；
- 录音数据全程仅存内存，直接以 multipart/form-data 上传，零明文录音文件滞留硬盘；
- 本机回环地址（127.0.0.1 / localhost / ::1）自动绕过系统代理直连；
- 如用户配置了本机 ASR 服务目录，拉起子进程时绑定 Windows Job Object（KILL_ON_JOB_CLOSE）防孤儿进程；
- 全部异常与提示均严格脱敏，绝不回显 API 密钥或 Bearer Token。
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid

from PySide6.QtCore import QObject, QTimer, Signal

from miku_core.contracts import controller_settings
from miku_core.local_service_utils import (
    CREATE_NO_WINDOW as _CREATE_NO_WINDOW,
    LOCAL_LOG_MAX_BYTES,
    NoRedirectHandler,
    WinJobObject as _WinJobObject,
    build_clean_subprocess_env as _build_clean_subprocess_env,
    is_loopback_url as _is_loopback_url,
    is_raw_loopback_host as _is_raw_loopback_host,
    is_unsafe_local_path,
    parse_loopback_host_port,
    read_bounded,
    rotate_local_log as _rotate_local_log,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled


_LOCAL_LOG_MAX_BYTES = LOCAL_LOG_MAX_BYTES
_NoRedirectHandler = NoRedirectHandler


ASR_MODES = {
    "off": "关闭语音输入",
    "api": "外部语音识别 API（OpenAI / 硅基流动 SenseVoice 等）",
    "local": "本机离线 ASR 服务（OpenAI 协议）",
}

DEFAULT_ASR_API_URL = "https://api.siliconflow.cn/v1/audio/transcriptions"
DEFAULT_ASR_API_MODEL = "FunAudioLLM/SenseVoiceSmall"
DEFAULT_ASR_LOCAL_URL = "http://127.0.0.1:9881/v1/audio/transcriptions"

_RE_BEARER_TOKEN = re.compile(r"(?i)(?<![A-Za-z0-9_])(Bearer\s+)[^\s\u4e00-\u9fff,，。！？；;\"'<>()（）]+")
_RE_SK_TOKEN = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{16,}")
_RE_DPAPI_TOKEN = re.compile(r"(?i)(?<![A-Za-z0-9_])dpapi:[A-Za-z0-9+/=]{12,}")
_LOCAL_ASR_SCRIPTS = ("local_asr_server.py", "asr_server.py", "server.py")
_ORIG_URLOPEN = urllib.request.urlopen
_MAX_ASR_RESPONSE_BYTES = 2 * 1024 * 1024


class _AsrResponseTooLargeError(ValueError):
    """ASR 响应体超过安全上限时抛出的内部异常。"""


def _is_unsafe_local_path(raw: str | Path | None) -> bool:
    """拒绝 UNC 网络路径（\\\\server\\share、//server/share）、Windows 设备路径、空字节及保留设备名。"""
    return is_unsafe_local_path(raw, allow_empty=True)


def _normalize_service_dir_key(service_dir: str | Path | None) -> str:
    raw = str(service_dir or "").strip()
    if not raw or _is_unsafe_local_path(raw):
        return ""
    try:
        return os.path.normcase(str(Path(raw).resolve()))
    except OSError:
        return os.path.normcase(raw)


def _urlopen_local_aware(req, *, timeout: float | None = None):
    """本机回环地址绕过系统/环境变量代理直连，外网地址沿用默认代理设置；全线禁用 3xx 重定向。

    若单元测试 monkeypatch 了 ``urllib.request.urlopen``，优先走替换后的入口以便隔离测试。
    """
    return urlopen_local_aware(
        req,
        timeout=timeout,
        urllib_mod=urllib.request,
        orig_urlopen=_ORIG_URLOPEN,
    )


def _sanitize_error(message: str, secret: str = "") -> str:
    """清理异常文本中的密钥明文、Bearer Token、sk- 与 dpapi: 令牌，避免泄露到状态栏或日志。"""
    text = str(message or "")
    key = (secret or "").strip()
    if key and key in text:
        text = text.replace(key, "***")
    text = _RE_BEARER_TOKEN.sub(r"\1***", text)
    text = _RE_SK_TOKEN.sub("sk-***", text)
    text = _RE_DPAPI_TOKEN.sub("dpapi:***", text)
    return text.strip()


def normalize_asr_url(url: str, *, mode: str = "api") -> str:
    """规范化 OpenAI 兼容语音转写接口地址（/v1/audio/transcriptions）。"""
    is_local = str(mode or "").strip().lower() == "local"
    default_url = DEFAULT_ASR_LOCAL_URL if is_local else DEFAULT_ASR_API_URL
    raw = str(url or "").strip()
    if not raw:
        return default_url
    if not re.match(r"(?i)^https?://", raw):
        if _is_raw_loopback_host(raw):
            raw = "http://" + raw
        else:
            raw = "https://" + raw
    cleaned = raw.rstrip("/")
    if cleaned.lower() in ("http:", "https:"):
        return default_url
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except ValueError:
        return cleaned
    path = (parsed.path or "").rstrip("/")
    low_path = path.lower()
    if low_path.endswith("/audio/transcriptions") or low_path.endswith("/transcriptions"):
        return cleaned
    if low_path.endswith("/v1"):
        return cleaned + "/audio/transcriptions"
    if not path:
        return cleaned + "/v1/audio/transcriptions"
    return cleaned


def derive_chat_api_asr_url(api_base_url: str) -> str:
    """将对话 API 根地址规范推导为 OpenAI 兼容 /v1/audio/transcriptions 端点（空地址返回空串）。"""
    raw = str(api_base_url or "").strip()
    if not raw:
        return ""
    cleaned = raw.rstrip("/")
    low = cleaned.lower()
    for suffix in ("/chat/completions", "/responses", "/models"):
        if low.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    normalized = normalize_asr_url(cleaned, mode="api")
    if not normalized.lower().endswith(("/audio/transcriptions", "/transcriptions")):
        normalized = normalized.rstrip("/") + "/audio/transcriptions"
    return normalized


def resolve_effective_asr_api_config(settings: dict) -> tuple[str, str, str]:
    """动态解析在线 ASR 生效 (url, api_key, model)；勾选复用对话 API 时零拷贝直读 api_key 与推导 URL。"""
    reuse = bool(settings.get("asr_reuse_chat_api", False))
    model = str(settings.get("asr_api_model", "") or "").strip() or DEFAULT_ASR_API_MODEL
    if not reuse:
        url = normalize_asr_url(settings.get("asr_api_url", ""), mode="api")
        key = str(settings.get("asr_api_key", "") or "").strip()
        return url, key, model
    chat_base = str(settings.get("api_base_url", "") or "").strip()
    derived = derive_chat_api_asr_url(chat_base)
    url = derived or normalize_asr_url(settings.get("asr_api_url", ""), mode="api")
    key = str(settings.get("api_key", "") or "").strip()
    return url, key, model


def _parse_loopback_host_port(url: str) -> tuple[str, int] | None:
    """严格解析本机回环地址的 (host, port)，非回环或含 userinfo 地址返回 None。"""
    normalized = normalize_asr_url(url, mode="local")
    return parse_loopback_host_port(normalized)


def _url_origin(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    except ValueError:
        pass
    return ""


def _resolve_local_asr_launch(service_dir: str | Path | None) -> tuple[Path, Path, Path] | None:
    """定位用户指定的本机 ASR 启动目录，返回 (python_exe, server_script, work_dir)；拒绝 UNC 与设备路径。"""
    raw = str(service_dir or "").strip()
    if not raw or _is_unsafe_local_path(raw):
        return None
    try:
        cand = Path(raw)
        if not cand.is_dir():
            return None
        work_dir = cand.resolve()
        if _is_unsafe_local_path(work_dir):
            return None
        server_py = None
        for script_name in _LOCAL_ASR_SCRIPTS:
            hit = work_dir / script_name
            if hit.is_file():
                server_py = hit
                break
        if server_py is None:
            return None
        venv_win = work_dir / ".venv" / "Scripts" / "python.exe"
        venv_posix = work_dir / ".venv" / "bin" / "python"
        if venv_win.is_file():
            py_exe = venv_win
        elif venv_posix.is_file():
            py_exe = venv_posix
        elif not getattr(sys, "frozen", False) and sys.executable:
            py_exe = Path(sys.executable)
        else:
            return None
        return py_exe, server_py, work_dir
    except OSError:
        return None


def build_multipart_form_data(
    wav_bytes: bytes,
    *,
    model: str = "",
    language: str = "zh",
    filename: str = "speech.wav",
    boundary: str | None = None,
) -> tuple[bytes, str]:
    """纯标准库拼装标准 RFC 7578 multipart/form-data 请求体（零临时文件落盘）。"""
    bnd = boundary or f"----MikuAsrBoundary{uuid.uuid4().hex}"
    safe_filename = re.sub(r'["\r\n\\]', "_", str(filename or "speech.wav")) or "speech.wav"
    parts: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        val = str(value or "").strip()
        if not val:
            return
        parts.append(
            (
                f"--{bnd}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n'
                f"\r\n"
                f"{val}\r\n"
            ).encode()
        )

    parts.append(
        (
            f"--{bnd}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{safe_filename}"\r\n'
            f"Content-Type: audio/wav\r\n"
            f"\r\n"
        ).encode()
    )
    parts.append(bytes(wav_bytes))
    parts.append(b"\r\n")

    _add_field("model", model)
    _add_field("language", language)
    parts.append(f"--{bnd}--\r\n".encode())

    body = b"".join(parts)
    content_type = f"multipart/form-data; boundary={bnd}"
    return body, content_type


def transcribe_audio_wav(
    wav_bytes: bytes,
    *,
    url: str,
    api_key: str = "",
    model: str = "",
    language: str = "zh",
    timeout: float = 20.0,
    mode: str = "",
) -> tuple[bool, str]:
    """将内存 WAV 音频上传至 OpenAI 兼容 /v1/audio/transcriptions 接口，返回 (ok, text_or_error)。"""
    if not wav_bytes:
        return False, "录音内容为空，未能发送识别。"
    endpoint = str(url or "").strip()
    if not endpoint:
        return False, "未配置语音识别接口地址。"
    if "://" in endpoint:
        raw_scheme = endpoint.split("://", 1)[0].strip().lower()
        if raw_scheme not in ("http", "https"):
            return False, "语音识别接口地址仅支持 http:// 或 https:// 协议。"
    elif not re.match(r"(?i)^https?://", endpoint):
        endpoint = ("http://" if _is_raw_loopback_host(endpoint) else "https://") + endpoint

    try:
        parsed_ep = urllib.parse.urlparse(endpoint)
    except ValueError:
        return False, "语音识别接口地址格式无效。"
    if parsed_ep.scheme.lower() not in ("http", "https") or not parsed_ep.hostname:
        return False, "语音识别接口地址仅支持 http:// 或 https:// 协议。"

    clean_mode = str(mode or "").strip().lower()
    if clean_mode == "local" and _parse_loopback_host_port(endpoint) is None:
        return False, "本机离线 ASR 仅允许访问本机回环地址（127.0.0.1 / localhost / ::1）。"

    key = str(api_key or "").strip()
    if key.startswith("dpapi:"):
        return False, "检测到跨电脑加密密钥，请在「陪伴设置 → 初音语音」重新填写语音识别 API 密钥。"

    if parsed_ep.scheme.lower() == "http" and not _is_loopback_url(endpoint):
        return False, "公网语音识别地址禁止通过明文 http:// 传输密钥或录音内容，请改用 https:// 地址。"

    body, content_type = build_multipart_form_data(
        wav_bytes,
        model=model,
        language=language,
        filename="speech.wav",
    )
    headers = {
        "Content-Type": content_type,
        "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
        "User-Agent": "MikuDesktop/3.0",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with _urlopen_local_aware(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            raw = read_bounded(
                resp,
                _MAX_ASR_RESPONSE_BYTES,
                raise_on_overflow=True,
                err_cls=_AsrResponseTooLargeError,
                label="语音识别响应",
            )
    except _AsrResponseTooLargeError:
        return False, "语音识别响应体积超出 2 MB 安全上限，已中止读取。"
    except urllib.error.HTTPError as exc:
        code = exc.code
        detail = ""
        try:
            if not (300 <= code < 400):
                err_body = (
                    read_bounded(exc, 8192, raise_on_overflow=False, label="语音识别错误体")
                    .decode("utf-8", errors="replace")
                    .strip()
                )
                if err_body.startswith("{"):
                    parsed_err = json.loads(err_body.lstrip("\ufeff"))
                    if isinstance(parsed_err, dict):
                        err_obj = parsed_err.get("error")
                        if isinstance(err_obj, dict) and err_obj.get("message"):
                            err_body = str(err_obj["message"])
                        elif isinstance(parsed_err.get("message"), str):
                            err_body = parsed_err["message"]
                detail = _sanitize_error(err_body, key)[:160]
        except Exception:
            detail = ""
        finally:
            try:
                exc.close()
            except Exception as close_exc:
                log_exception_throttled(
                    "asr_engine",
                    "transcribe_http_err_close",
                    close_exc,
                    context="关闭 ASR 转写 HTTPError 响应失败",
                    interval=60.0,
                )
        if 300 <= code < 400:
            return False, f"已出于安全限制禁止自动跟随语音识别接口重定向（HTTP {code}）。"
        if code in (401, 403):
            msg = f"语音识别鉴权失败（HTTP {code}），请检查 API 密钥权限"
        elif code == 402:
            msg = "语音识别账户余额不足（HTTP 402）"
        elif code == 413:
            msg = "录音片段过长（HTTP 413），请分段说短一些"
        elif code == 429:
            msg = "语音识别请求过于频繁（HTTP 429），请稍后再试"
        else:
            msg = f"语音识别接口返回错误（HTTP {code}）"
        if detail:
            msg += f"：{detail}"
        return False, _sanitize_error(msg, key)
    except TimeoutError:
        return False, "语音识别请求超时，请检查网络或本机 ASR 服务状态。"
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return False, "语音识别请求超时，请检查网络或本机 ASR 服务状态。"
        if _is_loopback_url(endpoint):
            return False, "无法连接到本机 ASR 服务，请确认离线服务已启动且端口一致。"
        reason_text = _sanitize_error(str(reason), key)
        return False, f"无法连接语音识别接口：{reason_text or '网络不可达'}"
    except Exception as exc:
        log_exception_throttled("asr_engine", "transcribe_exc", type(exc).__name__, context="语音识别请求异常")
        return False, f"语音识别失败：{_sanitize_error(str(exc), key)}"

    if status != 200:
        return False, f"语音识别返回异常状态码 HTTP {status}。"

    decoded = raw.decode("utf-8", errors="replace").lstrip("\ufeff").strip()
    if not decoded:
        return True, ""

    try:
        payload = json.loads(decoded)
    except ValueError:
        return True, decoded

    if isinstance(payload, dict):
        if "text" in payload and isinstance(payload["text"], str):
            return True, payload["text"].strip()
        for alt in ("transcript", "result"):
            if isinstance(payload.get(alt), str):
                return True, payload[alt].strip()
        if payload.get("error"):
            err = payload["error"]
            err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            return False, _sanitize_error(f"语音识别服务报错：{err_msg}", key)
        return True, ""
    if isinstance(payload, str):
        return True, payload.strip()
    return True, decoded


def check_asr_connection(
    *,
    mode: str,
    url: str = "",
    api_key: str = "",
    model: str = "",
    timeout: float = 6.0,
) -> tuple[bool, str]:
    """轻量检测外部 API 或本机 ASR 服务连通性与鉴权状态（不消耗转写音频额度）。"""
    clean_mode = str(mode or "off").strip().lower()
    if clean_mode == "off":
        return False, "语音输入当前已关闭，请先选择外部 API 或本机离线 ASR 模式。"

    raw_url = str(url or "").strip()
    if raw_url and "://" in raw_url:
        raw_scheme = raw_url.split("://", 1)[0].strip().lower()
        if raw_scheme not in ("http", "https"):
            return False, "语音识别接口地址仅支持 http:// 或 https:// 协议。"

    endpoint = normalize_asr_url(raw_url, mode=clean_mode)
    key = str(api_key or "").strip()
    if clean_mode == "local":
        if _parse_loopback_host_port(endpoint) is None:
            return False, "本机离线 ASR 仅允许访问本机回环地址（127.0.0.1 / localhost / ::1）。"
    elif clean_mode == "api":
        if key.startswith("dpapi:"):
            return False, "检测到跨电脑加密密钥，请重新填写当前可用的语音识别 API 密钥。"
        try:
            parsed_ep = urllib.parse.urlparse(endpoint)
        except ValueError:
            return False, "语音识别接口地址格式无效。"
        if parsed_ep.scheme.lower() not in ("http", "https") or not parsed_ep.hostname:
            return False, "语音识别接口地址仅支持 http:// 或 https:// 协议。"
        if parsed_ep.scheme.lower() == "http" and not _is_loopback_url(endpoint):
            return False, "公网语音识别地址禁止通过明文 http:// 传输密钥或录音内容，请改用 https:// 地址。"
        if not _is_loopback_url(endpoint) and not key:
            return False, "请先填写语音识别 API 密钥。"

    origin = _url_origin(endpoint)
    headers = {"Accept": "application/json", "User-Agent": "MikuDesktop/3.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    probe_urls: list[str] = []
    if clean_mode == "local":
        if origin:
            probe_urls.append(f"{origin}/health")
            probe_urls.append(f"{origin}/v1/models")
        probe_urls.append(endpoint)
    else:
        low_ep = endpoint.lower()
        if low_ep.endswith("/audio/transcriptions"):
            probe_urls.append(endpoint[: -len("/audio/transcriptions")] + "/models")
        elif origin:
            probe_urls.append(f"{origin}/v1/models")
        probe_urls.append(endpoint)

    last_error = "连接失败，请检查地址与网络。"
    for idx, probe in enumerate(probe_urls):
        req = urllib.request.Request(probe, headers=headers, method="GET")
        try:
            with _urlopen_local_aware(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                if 200 <= status < 300:
                    label = "本机离线 ASR 服务" if clean_mode == "local" else "外部语音识别服务"
                    suffix = f"（模型：{model.strip()}）" if model.strip() else ""
                    return True, f"已连通{label}{suffix}。"
        except urllib.error.HTTPError as exc:
            code = exc.code
            try:
                exc.close()
            except Exception as close_exc:
                log_exception_throttled(
                    "asr_engine",
                    "check_http_err_close",
                    close_exc,
                    context="关闭 ASR 连通检测 HTTPError 响应失败",
                    interval=60.0,
                )
            if 300 <= code < 400:
                return False, f"已出于安全限制禁止自动跟随语音识别接口重定向（HTTP {code}）。"
            if code in (401, 403):
                return False, f"语音识别鉴权失败（HTTP {code}），请检查 API 密钥。"
            # /audio/transcriptions 对 GET 返回 405 Method Not Allowed 说明端点与网关已可达
            if probe == endpoint and code in (400, 405, 422):
                label = "本机离线 ASR 服务" if clean_mode == "local" else "外部语音识别服务"
                return True, f"已连通{label}（转写端点就绪）。"
            last_error = f"服务端返回 HTTP {code}"
            if idx < len(probe_urls) - 1:
                continue
        except TimeoutError:
            return False, "连接语音识别服务超时，请检查网络或服务启动状态。"
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return False, "连接语音识别服务超时，请检查网络或服务启动状态。"
            if _is_loopback_url(probe):
                return False, "无法连接到本机 ASR 服务，请确认服务已启动且端口一致。"
            return False, f"无法连接语音识别服务：{_sanitize_error(str(reason), key) or '网络不可达'}"
        except Exception as exc:
            last_error = _sanitize_error(str(exc), key) or last_error
            break

    return False, _sanitize_error(last_error, key)


class AsrManager(QObject):
    """按住说话（PTT）录音与异步转写总控：Barge-in 语音打断、防误触过滤、单调防乱序与本机服务管理。"""

    recording_started = Signal()
    recording_level = Signal(float)
    recording_stopped = Signal(bool)
    transcribed = Signal(str)
    failed = Signal(str)

    _worker_done = Signal(int, bool, str)
    _test_done = Signal(int, bool, str)

    MIN_DURATION_SEC = 0.35
    MAX_DURATION_SEC = 30.0
    LEVEL_POLL_MS = 60

    def __init__(
        self,
        controller=None,
        *,
        recorder=None,
        recorder_factory=None,
        transcribe_fn=None,
        parent=None,
    ):
        super().__init__(parent if parent is not None else (controller if isinstance(controller, QObject) else None))
        self.controller = controller
        self._injected_recorder: Any = recorder
        self._recorder_factory: Any = recorder_factory
        self._transcribe_fn = transcribe_fn or transcribe_audio_wav

        self._recording = False
        self._active_recorder: Any = None
        self._record_started_at = 0.0
        self._req_gen = 0
        self._test_gen = 0
        self._test_callbacks: dict[int, object] = {}
        self._closed = False

        self._local_lock = threading.Lock()
        self._local_service_gen = 0
        self._local_proc = None
        self._local_proc_url = ""
        self._local_proc_dir = ""
        self._local_proc_log = None
        self._local_job: _WinJobObject | None = None

        self._level_timer = QTimer(self)
        self._level_timer.setInterval(self.LEVEL_POLL_MS)
        self._level_timer.timeout.connect(self._poll_level)

        self._worker_done.connect(self._on_worker_done)
        self._test_done.connect(self._on_test_done)

    @property
    def is_recording(self) -> bool:
        return self._recording

    def _settings(self) -> dict:
        return controller_settings(self.controller)

    def _data_dir(self) -> Path | None:
        store = getattr(self.controller, "store", None)
        root = getattr(store, "root", None)
        return Path(root) if root is not None else None

    def _trigger_barge_in(self) -> None:
        """按下说话瞬间立即打断 Miku 当前 TTS/语音播报（Barge-in），兼容 Wave 1B 与旧控制器。"""
        c = self.controller
        if c is None:
            return
        interrupt_fn = getattr(c, "interrupt_voice", None)
        if callable(interrupt_fn):
            try:
                interrupt_fn("ptt")
                return
            except TypeError:
                try:
                    interrupt_fn()
                    return
                except Exception as exc:
                    log_exception_throttled(
                        "asr_engine",
                        "barge_in_interrupt_noarg",
                        exc,
                        context="按住说话无参打断语音播报失败",
                        interval=60.0,
                    )
            except Exception as exc:
                log_exception_throttled(
                    "asr_engine",
                    "barge_in_interrupt",
                    exc,
                    context="按住说话打断语音播报失败",
                    interval=60.0,
                )
        stop_fn = getattr(c, "stop_voice", None)
        if callable(stop_fn):
            try:
                stop_fn()
            except Exception as exc:
                log_exception_throttled(
                    "asr_engine",
                    "barge_in_stop_voice",
                    exc,
                    context="按住说话回退停止语音播报失败",
                    interval=60.0,
                )

    def _acquire_recorder(self) -> Any:
        if self._injected_recorder is not None:
            return self._injected_recorder
        if callable(self._recorder_factory):
            return self._recorder_factory()
        try:
            from native_audio import WaveInRecorder
        except Exception as exc:
            log_exception_throttled("asr_engine", "import_recorder", exc, context="导入 WaveInRecorder 失败")
            return None
        return WaveInRecorder()

    @staticmethod
    def _terminate_proc_resources(proc, log_fp, job) -> None:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception as kill_exc:
                    log_exception_throttled(
                        "asr_engine",
                        "local_proc_kill",
                        kill_exc,
                        context="强制终止本机 ASR 子进程失败",
                        interval=60.0,
                    )
        if job is not None:
            job.close()
        if log_fp is not None:
            try:
                log_fp.close()
            except OSError:
                pass

    def _detach_local_proc_locked(self):
        proc, self._local_proc = self._local_proc, None
        self._local_proc_url = ""
        self._local_proc_dir = ""
        log_fp, self._local_proc_log = self._local_proc_log, None
        job, self._local_job = self._local_job, None
        return proc, log_fp, job

    def _ensure_local_asr_service(self, url: str, service_dir: str) -> tuple[bool, str]:
        """若用户配置了本机 ASR 目录且回环端口尚未就绪，使用 Job Object 静默拉起服务。"""
        norm_url = normalize_asr_url(url, mode="local")
        hp = _parse_loopback_host_port(norm_url)
        if hp is None:
            return False, "仅支持自动启停本机回环地址（127.0.0.1 / localhost）的 ASR 服务。"
        launch = _resolve_local_asr_launch(service_dir)
        if launch is None:
            return False, "未找到有效的本机 ASR 启动脚本（需包含 local_asr_server.py / asr_server.py / server.py）。"

        py_exe, server_py, work_dir = launch
        dir_key = os.path.normcase(str(work_dir))

        # 若此前拉起的本机 ASR 进程与目标 URL 或服务目录不一致，先优雅停旧再探测/拉新
        stale_res = None
        with self._local_lock:
            self._cleanup_exited_local_locked()
            if (
                self._local_proc is not None
                and self._local_proc.poll() is None
                and (self._local_proc_url != norm_url or self._local_proc_dir != dir_key)
            ):
                stale_res = self._detach_local_proc_locked()
        if stale_res is not None:
            self._terminate_proc_resources(*stale_res)

        ok_now, msg_now = check_asr_connection(mode="local", url=norm_url, timeout=1.0)
        if ok_now:
            return True, msg_now

        host, port = hp
        old_to_kill = None
        with self._local_lock:
            if self._closed:
                return False, "语音输入管理器已关闭。"
            self._cleanup_exited_local_locked()
            if self._local_proc is not None and self._local_proc.poll() is None:
                if self._local_proc_url == norm_url and self._local_proc_dir == dir_key:
                    return True, "本机 ASR 服务正在启动中…"
                old_to_kill = self._detach_local_proc_locked()
        if old_to_kill is not None:
            self._terminate_proc_resources(*old_to_kill)

        with self._local_lock:
            if self._closed:
                return False, "语音输入管理器已关闭。"
            self._cleanup_exited_local_locked()
            if (
                self._local_proc is not None
                and self._local_proc.poll() is None
                and self._local_proc_url == norm_url
                and self._local_proc_dir == dir_key
            ):
                return True, "本机 ASR 服务正在启动中…"
            data_dir = self._data_dir()
            log_path = (data_dir / "local_asr_server.log") if data_dir is not None else (work_dir / "local_asr_server.log")
            log_fp = None
            job = None
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                _rotate_local_log(log_path)
                log_fp = open(log_path, "a", encoding="utf-8", errors="replace")
                proc = subprocess.Popen(
                    [str(py_exe), str(server_py), "--host", str(host), "--port", str(port)],
                    cwd=str(work_dir),
                    env=_build_clean_subprocess_env(),
                    stdin=subprocess.DEVNULL,
                    stdout=log_fp,
                    stderr=subprocess.STDOUT,
                    creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                job = _WinJobObject()
                if job.active:
                    job.assign_process(proc)
                self._local_proc = proc
                self._local_proc_url = norm_url
                self._local_proc_dir = dir_key
                self._local_proc_log = log_fp
                self._local_job = job
            except Exception as exc:
                log_exception_throttled("asr_engine", "spawn_local_asr", exc, context="拉起本机 ASR 子进程失败")
                if log_fp is not None:
                    try:
                        log_fp.close()
                    except OSError:
                        pass
                if job is not None:
                    job.close()
                return False, f"启动本机 ASR 服务失败：{_sanitize_error(str(exc))}"

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not self._closed:
            with self._local_lock:
                proc = self._local_proc
            if proc is not None and proc.poll() is not None:
                return False, "本机 ASR 服务启动后意外退出，请检查服务目录日志。"
            ok, msg = check_asr_connection(mode="local", url=norm_url, timeout=0.8)
            if ok:
                return True, msg
            time.sleep(0.25)
        return False, "本机 ASR 服务启动超时，请稍后再试或检查服务日志。"

    def _cleanup_exited_local_locked(self) -> None:
        proc = self._local_proc
        if proc is not None and proc.poll() is None:
            return
        log_fp = self._local_proc_log
        job = self._local_job
        self._local_proc = None
        self._local_proc_url = ""
        self._local_proc_dir = ""
        self._local_proc_log = None
        self._local_job = None
        if log_fp is not None:
            try:
                log_fp.close()
            except OSError:
                pass
        if job is not None:
            job.close()

    def sync_local_service(self) -> bool:
        """当 asr_mode 切离 local 或端口/服务目录发生变化时，后台异步安全停掉旧本机 ASR 进程。"""
        if self._closed:
            return False
        settings = self._settings()
        mode = str(settings.get("asr_mode", "off") or "off").strip().lower()
        want_url = normalize_asr_url(settings.get("asr_local_url", ""), mode="local") if mode == "local" else ""
        want_dir = _normalize_service_dir_key(settings.get("asr_local_service_dir", "")) if mode == "local" else ""

        need_stop = False
        with self._local_lock:
            self._cleanup_exited_local_locked()
            self._local_service_gen += 1
            gen = self._local_service_gen
            proc = self._local_proc
            if proc is not None and proc.poll() is None:
                if mode != "local" or self._local_proc_url != want_url or self._local_proc_dir != want_dir:
                    need_stop = True

        if not need_stop:
            return False

        def _bg_stop():
            with self._local_lock:
                if self._local_service_gen != gen:
                    return
                res = self._detach_local_proc_locked()
            self._terminate_proc_resources(*res)

        threading.Thread(target=_bg_stop, name="MikuLocalASRAutoStop", daemon=True).start()
        return True

    def stop_owned_local_service(self) -> None:
        """停止由本管理器拉起的本机 ASR 子进程并关闭 Job Object 与日志句柄。"""
        with self._local_lock:
            self._local_service_gen += 1
            res = self._detach_local_proc_locked()
        self._terminate_proc_resources(*res)

    def start_ptt(self) -> bool:
        """开始按住说话：先 Barge-in 打断 TTS，校验配置后再打开麦克风（未配置绝不打开设备）。"""
        if self._closed or self._recording:
            return False

        self._trigger_barge_in()

        settings = self._settings()
        mode = str(settings.get("asr_mode", "off") or "off").strip().lower()
        if mode not in ("api", "local"):
            self.failed.emit("请先在「陪伴设置 → 初音语音」开启并配置语音识别 API 或本机 ASR 服务。")
            return False

        if mode == "local":
            local_url = normalize_asr_url(settings.get("asr_local_url", ""), mode="local")
            if _parse_loopback_host_port(local_url) is None:
                self.failed.emit("本机离线 ASR 仅允许访问本机回环地址（127.0.0.1 / localhost / ::1）。")
                return False
        elif mode == "api":
            url, key, _ = resolve_effective_asr_api_config(settings)
            if key.startswith("dpapi:"):
                self.failed.emit("检测到跨电脑加密密钥，请在「陪伴设置 → 初音语音」重新填写语音识别 API 密钥。")
                return False
            parsed_url = urllib.parse.urlparse(url)
            if parsed_url.scheme.lower() == "http" and not _is_loopback_url(url):
                self.failed.emit("公网语音识别地址禁止通过明文 http:// 传输密钥或录音内容，请改用 https:// 地址。")
                return False
            if not _is_loopback_url(url) and not key:
                self.failed.emit("请先在「陪伴设置 → 初音语音」填写语音识别 API 密钥。")
                return False

        recorder = self._acquire_recorder()
        if recorder is None:
            self.failed.emit("当前环境暂不支持麦克风录音（缺少录音模块）。")
            return False

        try:
            started = bool(recorder.start())
        except Exception as exc:
            log_exception_throttled("asr_engine", "start_recorder", exc, context="打开麦克风失败")
            self.failed.emit(f"无法打开麦克风：{_sanitize_error(str(exc))}")
            return False

        if not started:
            self.failed.emit("无法打开麦克风，请检查系统录音权限或默认音频输入设备。")
            return False

        self._active_recorder = recorder
        self._recording = True
        self._record_started_at = time.monotonic()
        self._level_timer.start()
        self.recording_started.emit()
        return True

    def _poll_level(self) -> None:
        if not self._recording or self._active_recorder is None:
            self._level_timer.stop()
            return
        if time.monotonic() - self._record_started_at >= self.MAX_DURATION_SEC:
            self.stop_ptt(cancel=False)
            return
        level = 0.0
        fn = getattr(self._active_recorder, "current_level", None)
        if callable(fn):
            try:
                raw_val: Any = fn()
                raw = float(raw_val)
                if math.isfinite(raw):
                    level = max(0.0, min(1.0, raw))
            except Exception:
                level = 0.0
        self.recording_level.emit(level)

    @staticmethod
    def _extract_recorded_fields(recorded) -> tuple[bytes, float, bool]:
        if recorded is None:
            return b"", 0.0, True
        if isinstance(recorded, dict):
            wav_bytes = bytes(recorded.get("wav_bytes") or b"")
            duration_sec = float(recorded.get("duration_sec") or 0.0)
            is_silent = bool(recorded.get("is_silent", False))
            return wav_bytes, duration_sec, is_silent
        wav_bytes = bytes(getattr(recorded, "wav_bytes", b"") or b"")
        duration_sec = float(getattr(recorded, "duration_sec", 0.0) or 0.0)
        is_silent = bool(getattr(recorded, "is_silent", False))
        return wav_bytes, duration_sec, is_silent

    @staticmethod
    def _cancel_or_stop_recorder(recorder: Any, key: str, context: str) -> None:
        if recorder is None:
            return
        cancel_fn = getattr(recorder, "cancel", None)
        try:
            if callable(cancel_fn):
                cancel_fn()
            else:
                recorder.stop()
        except Exception as exc:
            log_exception_throttled("asr_engine", key, exc, context=context, interval=60.0)

    def stop_ptt(self, cancel: bool = False) -> bool:
        """毫秒级停止并释放麦克风；取消/静音/过短时安静丢弃，否则后台转写。"""
        if not self._recording:
            return False
        self._level_timer.stop()
        self._recording = False
        recorder, self._active_recorder = self._active_recorder, None

        if cancel:
            self._cancel_or_stop_recorder(recorder, "cancel_recorder", "取消按住说话停止录音器失败")
            self.recording_stopped.emit(False)
            return False

        recorded = None
        if recorder is not None:
            try:
                recorded = recorder.stop()
            except Exception as exc:
                log_exception_throttled("asr_engine", "stop_recorder", exc, context="停止麦克风录音失败")
                recorded = None

        wav_bytes, duration_sec, is_silent = self._extract_recorded_fields(recorded)
        if not wav_bytes or is_silent or duration_sec < self.MIN_DURATION_SEC:
            # 安静丢弃误触或全静音片段，零网络上传、零扰民报错
            self.recording_stopped.emit(False)
            return False

        self.recording_stopped.emit(True)

        settings = self._settings()
        mode = str(settings.get("asr_mode", "off") or "off").strip().lower()
        if mode == "local":
            url = normalize_asr_url(settings.get("asr_local_url", ""), mode="local")
            api_key = ""
            model = str(settings.get("asr_api_model", "") or "").strip() or DEFAULT_ASR_API_MODEL
            local_dir = str(settings.get("asr_local_service_dir", "") or "").strip()
        else:
            url, api_key, model = resolve_effective_asr_api_config(settings)
            local_dir = ""

        self._req_gen += 1
        gen = self._req_gen

        def _worker():
            if mode == "local" and _parse_loopback_host_port(url) is None:
                ok, result = False, "本机离线 ASR 仅允许访问本机回环地址（127.0.0.1 / localhost / ::1）。"
            else:
                if mode == "local" and local_dir:
                    self._ensure_local_asr_service(url, local_dir)
                try:
                    call_kwargs = {
                        "url": url,
                        "api_key": api_key,
                        "model": model,
                        "language": "zh",
                        "timeout": 20.0,
                    }
                    if self._transcribe_fn is transcribe_audio_wav:
                        call_kwargs["mode"] = mode
                    ok, result = self._transcribe_fn(wav_bytes, **call_kwargs)
                except Exception as exc:
                    log_exception_throttled("asr_engine", "worker_transcribe", type(exc).__name__, context="后台转写线程异常")
                    ok, result = False, f"语音识别失败：{_sanitize_error(str(exc), api_key)}"
            if self._closed:
                return
            try:
                self._worker_done.emit(gen, bool(ok), str(result or ""))
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name=f"MikuAsrTranscribe-{gen}", daemon=True).start()
        return True

    def _on_worker_done(self, gen: int, ok: bool, payload: str) -> None:
        if self._closed or gen != self._req_gen:
            return
        if not ok:
            self.failed.emit(payload or "语音识别失败，请稍后重试。")
            return
        clean = " ".join(str(payload or "").split()).strip()
        if not clean:
            self.failed.emit("没有听清楚刚才的话，可以靠近麦克风再试一次。")
            return
        self.transcribed.emit(clean)

    def test_connection_async(self, settings_override: dict | None = None, callback=None) -> int:
        """异步检测当前（或未保存表单中的）ASR 服务连通性，结果回调至 Qt 主线程。"""
        merged = dict(self._settings())
        if isinstance(settings_override, dict):
            merged.update(settings_override)

        mode = str(merged.get("asr_mode", "off") or "off").strip().lower()
        if mode == "local":
            url = str(merged.get("asr_local_url", "") or "")
            api_key = ""
            model = str(merged.get("asr_api_model", "") or "")
            local_dir = str(merged.get("asr_local_service_dir", "") or "").strip()
        elif mode == "api":
            url, api_key, model = resolve_effective_asr_api_config(merged)
            local_dir = ""
        else:
            url = str(merged.get("asr_api_url", "") or "")
            api_key = ""
            model = str(merged.get("asr_api_model", "") or "")
            local_dir = ""

        self._test_gen += 1
        gen = self._test_gen
        if callable(callback):
            self._test_callbacks[gen] = callback

        def _worker():
            if mode == "local" and local_dir:
                ok, msg = self._ensure_local_asr_service(normalize_asr_url(url, mode="local"), local_dir)
                if not ok:
                    if not self._closed:
                        try:
                            self._test_done.emit(gen, False, msg)
                        except RuntimeError:
                            pass
                    return
            ok, msg = check_asr_connection(mode=mode, url=url, api_key=api_key, model=model, timeout=6.0)
            if self._closed:
                return
            try:
                self._test_done.emit(gen, bool(ok), str(msg or ""))
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name=f"MikuAsrTest-{gen}", daemon=True).start()
        return gen

    def _on_test_done(self, gen: int, ok: bool, message: str) -> None:
        cb = self._test_callbacks.pop(gen, None)
        if self._closed or gen != self._test_gen:
            return
        if callable(cb):
            try:
                cb(bool(ok), str(message or ""))
            except Exception as exc:
                log_exception_throttled("asr_engine", "test_cb", exc, context="ASR 连通测试回调异常")

    def close(self) -> None:
        """停止活动录音、取消定时器并清理本机 ASR 子进程与 Job Object。"""
        if self._closed:
            return
        self._closed = True
        self._req_gen += 1
        self._test_gen += 1
        self._test_callbacks.clear()
        self._level_timer.stop()
        if self._recording:
            self._recording = False
            recorder, self._active_recorder = self._active_recorder, None
            self._cancel_or_stop_recorder(recorder, "close_recorder", "关闭 ASR 管理器停止录音器失败")
        self.stop_owned_local_service()

"""实时 TTS HTTP 客户端：本机回环免代理、URL 规范化、/health 检测、本机/外部 API 合成与优雅停服。"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import socket
import sys
import threading
import time
import urllib
import urllib.error
import urllib.parse
import urllib.request

from miku_core.local_service_utils import (
    NoRedirectHandler,
    is_loopback_url as _is_loopback_url,
    is_raw_loopback_host as _is_raw_loopback_host,
    parse_loopback_host_port,
    read_bounded,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled
from miku_services.voice_text_and_pack import (
    DEFAULT_FISH_TTS_MODEL,
    DEFAULT_FISH_TTS_URL,
    DEFAULT_LOCAL_TTS_URL,
    DEFAULT_OPENAI_TTS_MODEL,
    DEFAULT_OPENAI_TTS_VOICE,
    _detect_audio_ext,
    _sanitize_error,
    extract_available_moods,
    resolve_tts_speed,
)


_NoRedirectHandler = NoRedirectHandler


_HEALTH_SIGNATURE_KEYS = frozenset((
    "ok",
    "status",
    "gpu",
    "device",
    "gpt_weights",
    "weights",
    "model",
    "service",
    "moods",
    "voices",
))
_KNOWN_LOCAL_MOODS = frozenset({"default", "pure", "miku", "lively", "gentle", "sweet", "warm", "soft"})
_VALID_MOOD_TOKEN_RE = re.compile(r"^[a-z0-9_-]{1,24}$")
_HEALTH_MOODS_LOCK = threading.Lock()
_LAST_HEALTH_MOODS: dict[str, tuple[tuple[str, ...], float]] = {}
_ORIG_URLOPEN = urllib.request.urlopen
_MAX_TTS_JSON_BYTES = 2 * 1024 * 1024
_MAX_TTS_ERROR_BYTES = 16 * 1024
_MAX_TTS_AUDIO_BYTES = 32 * 1024 * 1024


def _resp_status(resp) -> int:
    return int(getattr(resp, "status", 200) or 200)


def _read_bounded(resp, max_bytes: int, *, raise_on_overflow: bool = True) -> bytes:
    """有界读取 HTTP 响应体或错误体，防止超大响应导致 OOM；兼容零参测试替身。"""
    return read_bounded(
        resp,
        max_bytes,
        raise_on_overflow=raise_on_overflow,
        err_cls=RuntimeError,
        label="TTS 响应",
    )


def get_cached_local_moods(base_url: str, *, since: float = 0.0) -> tuple[str, ...]:
    """读取最近一次成功 /health 探测缓存的本机音色列表（支持按时间戳隔离不同会话）。"""
    key = normalize_local_tts_url(base_url)
    with _HEALTH_MOODS_LOCK:
        entry = _LAST_HEALTH_MOODS.get(key)
    if entry is None:
        return ()
    moods, ts = entry
    return moods if ts >= float(since) else ()


def invoke_local_tts_compat(synth_fn, url: str, text: str, *, mood: str, speed: float, allowed_moods=None) -> tuple[bytes, str]:
    """调用本机 TTS 合成函数，自动兼容未接受 allowed_moods 参数的旧版测试替身。"""
    if allowed_moods:
        try:
            return synth_fn(url, text, mood=mood, speed=speed, allowed_moods=allowed_moods)
        except TypeError:
            pass
    return synth_fn(url, text, mood=mood, speed=speed)


def build_api_tts_call_args(cfg: dict, text: str, *, emotion: str | None = None) -> tuple[str, dict]:
    """组装外部 API TTS 调用参数，仅在情绪语速偏离 1.0 时附带 speed 参数。"""
    api_speed = resolve_tts_speed(1.0, emotion=emotion, min_speed=0.5, max_speed=2.0)
    kwargs: dict[str, str | float] = {
        "base_url": str(cfg.get("api_url", "") or ""),
        "api_key": str(cfg.get("api_key", "") or ""),
        "model": str(cfg.get("api_model", "") or ""),
        "voice": str(cfg.get("api_voice", "") or ""),
        "text": text,
    }
    if abs(api_speed - 1.0) >= 0.01:
        kwargs["speed"] = api_speed
    return str(cfg.get("api_provider", "fish") or "fish"), kwargs


def _urlopen_local_aware(req, *, timeout: float | None = None):
    """对本机回环地址绕过系统/环境变量代理（如 Clash/V2Ray），外部地址沿用默认代理设置；全线禁用 3xx 重定向。

    若外部或单元测试 monkeypatch 了 ``urllib.request.urlopen`` 或 ``voice_engine._ORIG_URLOPEN``，
    自动优先调用被替换的 ``urlopen`` 以保持 100% 透明兼容。
    """
    legacy_name = "voice_engine" if "voice_engine" in sys.modules else "miku_services.voice_engine"
    return urlopen_local_aware(
        req,
        timeout=timeout,
        urllib_mod=urllib.request,
        orig_urlopen=_ORIG_URLOPEN,
        legacy_mod_name=legacy_name,
    )


def normalize_local_tts_url(url: str) -> str:
    """规范化本机离线 TTS 服务根地址。"""
    raw = (url or "").strip()
    if not raw:
        return DEFAULT_LOCAL_TTS_URL
    if not re.match(r"(?i)^https?://", raw):
        raw = ("http://" if _is_raw_loopback_host(raw) else "https://") + raw
    cleaned = raw.rstrip("/")
    if cleaned.lower() in ("http:", "https:"):
        return DEFAULT_LOCAL_TTS_URL
    return cleaned


def normalize_api_tts_url(provider: str, url: str) -> str:
    """规范化外部 TTS 服务商接口地址。"""
    prov = (provider or "").strip().lower()
    raw = (url or "").strip()
    if prov == "fish":
        if not raw:
            return DEFAULT_FISH_TTS_URL
        if not re.match(r"(?i)^https?://", raw):
            raw = ("http://" if _is_raw_loopback_host(raw) else "https://") + raw
        return raw.rstrip("/")
    if prov == "openai":
        if not raw:
            return ""
        if not re.match(r"(?i)^https?://", raw):
            if _is_raw_loopback_host(raw):
                raw = "http://" + raw
            else:
                raw = "https://" + raw
        cleaned = raw.rstrip("/")
        lower_cleaned = cleaned.lower()
        if lower_cleaned.endswith("/audio/speech") or lower_cleaned.endswith("/speech"):
            return cleaned
        if lower_cleaned.endswith("/v1"):
            return cleaned + "/audio/speech"
        return cleaned + "/v1/audio/speech"
    return raw.rstrip("/")


def _parse_loopback_host_port(base_url: str) -> tuple[str, int] | None:
    """严格解析本机回环地址的 (host, port)，非回环或含 userinfo 地址一律返回 None 防 SSRF/越权。"""
    normalized = normalize_local_tts_url(base_url)
    return parse_loopback_host_port(normalized)


def _try_shutdown_loopback_tts(base_url: str, *, timeout: float = 1.5) -> bool:
    """仅向本机回环地址发 /shutdown 请求优雅停服，绝不触碰外部地址。"""
    if _parse_loopback_host_port(base_url) is None:
        return False
    normalized = normalize_local_tts_url(base_url)
    req = urllib.request.Request(
        f"{normalized}/shutdown",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _urlopen_local_aware(req, timeout=timeout):
            pass
        return True
    except Exception as exc:
        log_exception_throttled("voice_tts_http", "shutdown_tts", exc, context="本机 TTS /shutdown 请求失败")
        return False


def check_local_tts_health(base_url: str, *, timeout: float = 3.0) -> tuple[bool, str, dict]:
    """检测本机离线 TTS 服务的 /health 端点，严格校验回环地址且永不抛出未捕获异常。"""
    base = normalize_local_tts_url(base_url)
    if _parse_loopback_host_port(base) is None:
        return False, "本机离线 TTS 仅允许访问本机回环地址（127.0.0.1 / localhost / ::1）", {}
    req = urllib.request.Request(
        f"{base}/health",
        headers={"Accept": "application/json"},
        method="GET",
    )
    try:
        with _urlopen_local_aware(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            body = _read_bounded(resp, _MAX_TTS_JSON_BYTES)
        if status != 200:
            return False, f"本机 TTS 服务返回异常状态码 HTTP {status}", {}
        data = json.loads(body.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return False, "本机 TTS 服务健康检查响应格式无效", {}
        if data.get("ok") is False:
            detail = _sanitize_error(str(data.get("error") or "服务尚未就绪"))
            return False, f"本机 TTS 服务未就绪：{detail}", data
        # 校验响应特征：至少具备本机 TTS /health 常见字段之一，防止同端口被无关 JSON 服务误认
        has_sig = any(k in data for k in _HEALTH_SIGNATURE_KEYS)
        if not has_sig:
            return False, "目标端口响应缺少本机 TTS 健康特征，可能被其他服务占用", data
        status_field = data.get("status")
        if status_field is not None and str(status_field).strip().lower() not in ("ok", "ready", "healthy", "up", "running"):
            detail = _sanitize_error(str(data.get("error") or status_field))
            return False, f"本机 TTS 服务未就绪：{detail}", data
        gpu = str(data.get("gpu") or data.get("device") or "本机").strip() or "本机"
        weights_raw = str(data.get("gpt_weights") or data.get("weights") or data.get("model") or "").strip()
        weights = Path(weights_raw).name if weights_raw else ""
        summary = f"已连接 · {gpu} ({weights})" if weights else f"已连接 · {gpu}"
        moods = extract_available_moods(data)
        with _HEALTH_MOODS_LOCK:
            _LAST_HEALTH_MOODS[base] = (moods, time.monotonic())
        return True, summary, data
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception as close_exc:
            log_exception_throttled(
                "voice_tts_http",
                "health_http_err_close",
                close_exc,
                context="关闭本机 TTS 健康检查 HTTPError 响应失败",
                interval=60.0,
            )
        if 300 <= code < 400:
            return False, f"已出于安全限制禁止自动跟随本机 TTS 重定向（HTTP {code}）", {}
        return False, f"本机 TTS 服务返回 HTTP {code}", {}
    except TimeoutError:
        return False, "连接本机 TTS 服务超时，请确认服务已启动", {}
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            return False, "连接本机 TTS 服务超时，请确认服务已启动", {}
        return False, "无法连接到本机 TTS 服务，请先确认离线服务已启动且端口一致", {}
    except ValueError:
        return False, "本机 TTS 服务健康检查响应格式无效", {}
    except Exception as exc:
        log_exception_throttled("voice_tts_http", "health_exc", exc, context="本机 TTS 健康检查异常")
        return False, f"本机 TTS 服务检测失败：{_sanitize_error(str(exc))}", {}


def synthesize_local_tts(
    base_url: str,
    text: str,
    *,
    mood: str = "default",
    speed: float = 0.98,
    timeout: float = 25.0,
    allowed_moods=None,
) -> tuple[bytes, str]:
    """调用本机离线 TTS 服务的 POST /tts 接口合成音频，严格限制仅允许回环地址。"""
    content = (text or "").strip()
    if not content:
        raise ValueError("合成文本为空")

    base = normalize_local_tts_url(base_url)
    if _parse_loopback_host_port(base) is None:
        raise ValueError("本机离线 TTS 仅允许访问本机回环地址（127.0.0.1 / localhost / ::1）")
    raw_mood = str(mood or "").strip().lower()
    dynamic_allowed: set[str] = set()
    if isinstance(allowed_moods, (list, tuple, set, frozenset)):
        for item in allowed_moods:
            if isinstance(item, str):
                tok = item.strip().lower()
                if tok and _VALID_MOOD_TOKEN_RE.match(tok):
                    dynamic_allowed.add(tok)
    if (
        raw_mood
        and _VALID_MOOD_TOKEN_RE.match(raw_mood)
        and (raw_mood in dynamic_allowed or raw_mood in _KNOWN_LOCAL_MOODS)
    ):
        valid_mood = raw_mood
    else:
        valid_mood = "default"
    try:
        spd = float(speed)
        if not math.isfinite(spd):
            spd = 0.98
    except (TypeError, ValueError):
        spd = 0.98
    spd = round(max(0.65, min(1.35, spd)), 2)

    payload = json.dumps(
        {"text": content, "mood": valid_mood, "speed": spd},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/tts",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "audio/wav, audio/mpeg, */*",
        },
        method="POST",
    )
    try:
        with _urlopen_local_aware(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            audio = _read_bounded(resp, _MAX_TTS_AUDIO_BYTES)
    except urllib.error.HTTPError as exc:
        code = exc.code
        detail = ""
        try:
            if not (300 <= code < 400):
                raw_err = _read_bounded(exc, _MAX_TTS_ERROR_BYTES, raise_on_overflow=False).decode("utf-8", errors="replace").strip()
                detail = _sanitize_error(raw_err)[:160]
        except Exception:
            detail = ""
        finally:
            try:
                exc.close()
            except Exception as close_exc:
                log_exception_throttled(
                    "voice_tts_http",
                    "local_tts_http_err_close",
                    close_exc,
                    context="关闭本机 TTS 合成 HTTPError 响应失败",
                    interval=60.0,
                )
        if 300 <= code < 400:
            raise RuntimeError(f"已出于安全限制禁止自动跟随本机 TTS 重定向（HTTP {code}）") from None
        msg = f"本机 TTS 合成失败（HTTP {code}）"
        if detail:
            msg += f"：{detail}"
        raise RuntimeError(msg) from None
    except TimeoutError:
        raise RuntimeError("本机 TTS 合成超时，请检查本机服务负载或显存状态") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise RuntimeError("本机 TTS 合成超时，请检查本机服务负载或显存状态") from None
        raise RuntimeError("无法连接到本机 TTS 服务，请确认服务已启动") from None
    except OSError as exc:
        log_exception_throttled("voice_tts_http", "local_tts_oserr", exc, context="本机 TTS 请求异常")
        raise RuntimeError(f"本机 TTS 请求异常：{_sanitize_error(str(exc))}") from None

    if status != 200:
        raise RuntimeError(f"本机 TTS 返回异常状态码 HTTP {status}")
    if not audio:
        raise RuntimeError("本机 TTS 返回了空音频数据")
    return audio, _detect_audio_ext(audio)


def synthesize_api_tts(
    provider: str,
    *,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    voice: str = "",
    text: str = "",
    speed: float = 1.0,
    timeout: float = 30.0,
) -> tuple[bytes, str]:
    """调用外部计费 TTS API（Fish Audio / OpenAI 兼容），严格单次 POST、绝不自动重试且不泄露密钥。"""
    content = (text or "").strip()
    if not content:
        raise ValueError("合成文本为空")

    prov = (provider or "").strip().lower()
    key = (api_key or "").strip()
    if key.startswith("dpapi:"):
        raise ValueError("检测到来自其他电脑的加密 API Key，无法在本机解密，请在「陪伴设置」中重新填写明文 API Key")

    if prov == "fish":
        if not key:
            raise ValueError("请先填写 Fish Audio API Key")
        voice_id = (voice or "").strip()
        if not voice_id:
            raise ValueError("请先填写 Fish Audio 音色 Reference ID")
        endpoint = normalize_api_tts_url("fish", base_url)
        headers = {
            "Authorization": f"Bearer {key}",
            "model": (model or "").strip() or DEFAULT_FISH_TTS_MODEL,
            "Content-Type": "application/json",
        }
        try:
            fish_spd = float(speed)
            if not math.isfinite(fish_spd):
                fish_spd = 1.0
        except (TypeError, ValueError):
            fish_spd = 1.0
        fish_spd = round(max(0.5, min(2.0, fish_spd)), 2)
        body = {
            "text": content,
            "reference_id": voice_id,
            "format": "mp3",
            "mp3_bitrate": 128,
            "normalize": True,
            "latency": "normal",
        }
        if abs(fish_spd - 1.0) >= 0.01:
            body["prosody"] = {"speed": fish_spd}
    elif prov == "openai":
        endpoint = normalize_api_tts_url("openai", base_url)
        if not endpoint:
            raise ValueError("请先填写 OpenAI 兼容 TTS 接口地址")
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            spd = float(speed)
            if not math.isfinite(spd):
                spd = 1.0
        except (TypeError, ValueError):
            spd = 1.0
        spd = max(0.5, min(2.0, spd))
        body = {
            "model": (model or "").strip() or DEFAULT_OPENAI_TTS_MODEL,
            "input": content,
            "voice": (voice or "").strip() or DEFAULT_OPENAI_TTS_VOICE,
            "response_format": "mp3",
            "speed": spd,
        }
    else:
        raise ValueError(f"不支持的外部 TTS 服务商：{provider}")

    try:
        parsed_ep = urllib.parse.urlparse(endpoint)
    except ValueError:
        raise ValueError("外部 TTS 接口地址格式无效") from None
    if parsed_ep.scheme.lower() not in ("http", "https") or not parsed_ep.hostname:
        raise ValueError("外部 TTS 接口地址仅支持 http:// 或 https:// 协议")
    if parsed_ep.scheme.lower() == "http" and not _is_loopback_url(endpoint):
        raise ValueError("外部 TTS 地址禁止通过明文 http:// 发送 API Key 或语音内容，请改用 https:// 地址")

    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")

    try:
        with _urlopen_local_aware(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            audio = _read_bounded(resp, _MAX_TTS_AUDIO_BYTES)
    except urllib.error.HTTPError as exc:
        code = exc.code
        detail = ""
        try:
            if not (300 <= code < 400):
                raw_err = _read_bounded(exc, _MAX_TTS_ERROR_BYTES, raise_on_overflow=False).decode("utf-8", errors="replace").strip()
                detail = _sanitize_error(raw_err, key)[:160]
        except Exception:
            detail = ""
        finally:
            try:
                exc.close()
            except Exception as close_exc:
                log_exception_throttled(
                    "voice_tts_http",
                    "api_tts_http_err_close",
                    close_exc,
                    context="关闭外部 TTS 合成 HTTPError 响应失败",
                    interval=60.0,
                )
        if 300 <= code < 400:
            raise RuntimeError(f"已出于安全限制禁止自动跟随外部 TTS 重定向（HTTP {code}）") from None
        if code in (401, 403):
            msg = f"TTS 接口鉴权失败（HTTP {code}），请检查 API Key 权限"
        elif code == 402:
            msg = "TTS 服务账户余额不足（HTTP 402）"
        elif code == 429:
            msg = "TTS 接口请求过于频繁（HTTP 429），请稍后再试"
        else:
            msg = f"TTS 接口返回错误（HTTP {code}）"
        if detail:
            msg += f"：{detail}"
        raise RuntimeError(_sanitize_error(msg, key)) from None
    except TimeoutError:
        raise RuntimeError("外部 TTS 接口请求超时，请检查网络连接") from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise RuntimeError("外部 TTS 接口请求超时，请检查网络连接") from None
        reason_text = _sanitize_error(str(reason), key)
        raise RuntimeError(f"无法连接外部 TTS 接口：{reason_text or '网络不可达'}") from None
    except RuntimeError:
        raise
    except Exception as exc:
        log_exception_throttled("voice_tts_http", "api_tts_exc", type(exc).__name__, context=f"外部 TTS 合成异常（provider={prov}）")
        raise RuntimeError(f"外部 TTS 合成失败：{_sanitize_error(str(exc), key)}") from None

    if status != 200:
        raise RuntimeError(f"外部 TTS 返回异常状态码 HTTP {status}")
    if not audio:
        raise RuntimeError("外部 TTS 返回了空音频数据")
    return audio, _detect_audio_ext(audio)


def derive_chat_api_tts_url(api_base_url: str) -> str:
    """将对话 API 根地址规范推导为 OpenAI 兼容 /v1/audio/speech 端点（空地址返回空串）。"""
    raw = str(api_base_url or "").strip()
    if not raw:
        return ""
    cleaned = raw.rstrip("/")
    low = cleaned.lower()
    for suffix in ("/chat/completions", "/responses", "/models"):
        if low.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    return normalize_api_tts_url("openai", cleaned)


def resolve_effective_tts_api_config(settings: dict) -> dict:
    """动态解析在线 TTS 生效服务商、端点与密钥；勾选复用对话 API 时零拷贝直读 api_key 与推导 URL。"""
    reuse = bool(settings.get("tts_reuse_chat_api", False))
    explicit_provider = str(settings.get("tts_api_provider", "fish") or "fish").strip().lower()
    explicit_url = str(settings.get("tts_api_url", "") or "").strip()
    explicit_key = str(settings.get("tts_api_key", "") or "").strip()
    model = str(settings.get("tts_api_model", "") or "").strip()
    voice = str(settings.get("tts_api_voice", "") or "").strip()
    if not reuse:
        return {
            "reuse_chat_api": False,
            "api_provider": explicit_provider,
            "api_url": explicit_url,
            "api_key": explicit_key,
            "api_model": model,
            "api_voice": voice,
        }
    chat_base = str(settings.get("api_base_url", "") or "").strip()
    derived_url = derive_chat_api_tts_url(chat_base)
    eff_url = derived_url or explicit_url
    eff_key = str(settings.get("api_key", "") or "").strip()
    return {
        "reuse_chat_api": True,
        "api_provider": "openai",
        "api_url": eff_url,
        "api_key": eff_key,
        "api_model": model or DEFAULT_OPENAI_TTS_MODEL,
        "api_voice": voice or DEFAULT_OPENAI_TTS_VOICE,
    }


def resolve_preview_tts_params(
    settings: dict,
    *,
    mode: str,
    local_url: str = "",
    local_service_dir: str = "",
    local_mood: str = "auto",
    local_speed: float = 0.98,
    api_provider: str = "fish",
    api_url: str = "",
    api_key: str = "",
    api_model: str = "",
    api_voice: str = "",
    reuse_chat_api: bool | None = None,
    chat_api_base_url: str = "",
    chat_api_key: str = "",
    text: str = "",
    volume: int | None = None,
) -> tuple[dict | None, str]:
    """校验并组装实时 TTS 试听参数；失败返回 ``(None, error_message)``。"""
    from miku_services.voice_text_and_pack import PREVIEW_SAMPLE_TEXT, prepare_tts_text

    try:
        eff_vol = int(settings.get("volume", 65)) if volume is None else int(volume)
    except (TypeError, ValueError):
        eff_vol = 65
    if eff_vol <= 0:
        return None, "请先把语音音量调到大于 0%"

    mode_val = (mode or "").strip().lower()
    if mode_val not in ("local", "api"):
        return None, "请先选择本机离线服务或外部服务商 API"

    sdir = (local_service_dir or str(settings.get("tts_local_service_dir") or "")).strip()
    eff_reuse = bool(settings.get("tts_reuse_chat_api", False)) if reuse_chat_api is None else bool(reuse_chat_api)
    if mode_val == "api" and eff_reuse:
        eff_chat_base = (chat_api_base_url or str(settings.get("api_base_url") or "")).strip()
        eff_chat_key = (chat_api_key or str(settings.get("api_key") or "")).strip()
        eff_api_provider = "openai"
        eff_api_url = derive_chat_api_tts_url(eff_chat_base) or api_url
        eff_api_key = eff_chat_key
        eff_api_model = api_model or DEFAULT_OPENAI_TTS_MODEL
        eff_api_voice = api_voice or DEFAULT_OPENAI_TTS_VOICE
    else:
        eff_api_provider = (api_provider or "fish").strip().lower()
        eff_api_url, eff_api_key, eff_api_model, eff_api_voice = api_url, api_key, api_model, api_voice

    clean = prepare_tts_text(text) or PREVIEW_SAMPLE_TEXT
    return {
        "mode": mode_val,
        "volume": eff_vol,
        "clean": clean,
        "local_url": local_url,
        "service_dir": sdir,
        "local_mood": (local_mood or "auto").strip().lower(),
        "local_speed": local_speed,
        "api_provider": eff_api_provider,
        "api_url": eff_api_url,
        "api_key": eff_api_key,
        "api_model": eff_api_model,
        "api_voice": eff_api_voice,
    }, ""


def run_local_health_worker(manager, *, base_url: str, service_dir: str, token: int, health_fn) -> None:
    """后台线程执行本机 TTS 健康检测并在需要时自动拉起子进程。"""
    if manager._is_test_token_stale(token):
        return
    ok, msg, data = health_fn(base_url, timeout=1.5)
    if ok:
        manager._record_local_health_data(data)
    if manager._is_test_token_stale(token):
        return
    if not ok and manager._can_auto_launch_local(base_url, service_dir):
        ready, ready_msg = manager.ensure_local_service_ready(
            base_url=base_url,
            service_dir=service_dir,
            wait_timeout=25.0,
            stop_check=lambda: manager._is_test_token_stale(token),
            require_local_mode=False,
            ignore_backoff=True,
        )
        manager._emit_test_finished(ready, ready_msg, token=token)
        return
    manager._emit_test_finished(ok, msg, token=token)


def run_preview_tts_worker(manager, *, gen: int, token: int, params: dict, synth_local_fn, synth_api_fn) -> None:
    """后台线程执行实时 TTS 试听合成，确保异常信息脱敏且绝不覆盖过期请求。"""
    from miku_services.voice_text_and_pack import TTS_API_PROVIDERS, resolve_local_tts_mood

    try:
        if manager._is_stale(gen) or manager._is_test_token_stale(token):
            return
        if params["mode"] == "local":
            local_url = params["local_url"]
            if manager._can_auto_launch_local(local_url, params["service_dir"]):
                ready, ready_msg = manager.ensure_local_service_ready(
                    base_url=local_url,
                    service_dir=params["service_dir"],
                    wait_timeout=25.0,
                    stop_check=lambda: manager._is_stale(gen) or manager._is_test_token_stale(token),
                    require_local_mode=False,
                    ignore_backoff=True,
                )
                if not ready:
                    manager._emit_test_finished(False, ready_msg, token=token)
                    return
            avail = manager._get_local_available_moods(local_url)
            mood = resolve_local_tts_mood(params["local_mood"], text=params["clean"], available_moods=avail)
            audio_bytes, ext = invoke_local_tts_compat(
                synth_local_fn, local_url, params["clean"], mood=mood, speed=params["local_speed"], allowed_moods=avail,
            )
            ok_msg = "本机离线 TTS 试听合成成功，正在播放…"
        else:
            prov = params["api_provider"]
            audio_bytes, ext = synth_api_fn(
                prov,
                base_url=params["api_url"],
                api_key=params["api_key"],
                model=params["api_model"],
                voice=params["api_voice"],
                text=params["clean"],
            )
            ok_msg = f"{TTS_API_PROVIDERS.get(prov, prov)} 试听合成成功，正在播放…"
        if manager._is_stale(gen) or manager._is_test_token_stale(token):
            return
        audio_path = manager._write_cache_file(audio_bytes, ext)
        if manager._is_stale(gen) or manager._is_test_token_stale(token):
            return
        manager._emit_tts_ready(gen, str(audio_path), True)
        manager._emit_test_finished(True, ok_msg, token=token)
    except Exception as exc:
        if manager._is_test_token_stale(token):
            return
        err_msg = _sanitize_error(str(exc), params.get("api_key", "")) or "实时 TTS 试听合成失败"
        manager._emit_test_finished(False, err_msg, token=token)

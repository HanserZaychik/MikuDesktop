# -*- coding: utf-8 -*-
"""本机初音 SVC 翻唱回环 HTTP 客户端与参数校验层（纯标准库，零 PySide6 依赖）。"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from miku_core.local_service_utils import (
    is_unsafe_local_path,
    parse_loopback_host_port,
    read_bounded,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled
from miku_services.sing_cover_capture import SUPPORTED_PLAIN_AUDIO_EXTS, is_supported_plain_audio
from miku_services.voice_text_and_pack import _sanitize_error

DEFAULT_LOCAL_SING_URL = "http://127.0.0.1:9882"
_LOOPBACK_ONLY_ERROR = "出于安全限制，本机初音翻唱仅允许连接回环地址（127.0.0.1 / localhost / ::1）"
_MAX_JSON_HTTP_BYTES = 2 * 1024 * 1024
_MAX_ERROR_HTTP_BYTES = 16 * 1024
_ORIG_URLOPEN = urllib.request.urlopen
_SAFE_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SING_HEALTH_SIGNATURE_KEYS = frozenset((
    "ok",
    "status",
    "gpu",
    "device",
    "model",
    "service",
    "svc",
    "version",
    "ready",
    "engine",
))
_STAGE_LABELS: dict[str, str] = {
    "queued": "排队等待中…",
    "pending": "排队等待中…",
    "separating": "人声分离中…",
    "converting": "初音音色转换中…",
    "mixing": "伴奏混音中…",
    "done": "练会啦♪",
    "completed": "练会啦♪",
    "cancelled": "已取消练歌",
    "canceled": "已取消练歌",
    "failed": "练歌失败",
    "error": "练歌失败",
}
_STAGE_PROGRESS_FALLBACK: dict[str, int] = {
    "queued": 5,
    "pending": 5,
    "separating": 25,
    "converting": 60,
    "mixing": 88,
    "done": 100,
    "completed": 100,
    "cancelled": 0,
    "canceled": 0,
    "failed": 0,
    "error": 0,
}


def _urlopen_local_aware(req: Any, *, timeout: float | None = None) -> Any:
    """本机回环地址绕过系统/环境变量代理直连，全线禁用 3xx 重定向并保持测试 patch 穿透。"""
    return urlopen_local_aware(
        req,
        timeout=timeout,
        urllib_mod=urllib.request,
        orig_urlopen=_ORIG_URLOPEN,
    )


_ORIG_URLOPEN_LOCAL_AWARE = _urlopen_local_aware


def _resolve_urlopen() -> Any:
    """优先透传单测在 ``sing_cover_engine`` 上 patch 的 ``_urlopen_local_aware``。"""
    for mod_name in ("miku_services.sing_cover_engine", "sing_cover_engine"):
        eng = sys.modules.get(mod_name)
        if eng is not None:
            candidate = getattr(eng, "_urlopen_local_aware", None)
            if callable(candidate) and candidate is not _ORIG_URLOPEN_LOCAL_AWARE:
                return candidate
    return _urlopen_local_aware


def normalize_local_sing_url(url: str | None) -> str:
    """规范化本机初音翻唱服务根地址。"""
    raw = str(url or "").strip()
    if not raw:
        return DEFAULT_LOCAL_SING_URL
    if not re.match(r"(?i)^https?://", raw):
        raw = "http://" + raw
    cleaned = raw.rstrip("/")
    if cleaned.lower() in ("http:", "https:"):
        return DEFAULT_LOCAL_SING_URL
    return cleaned


def _parse_loopback_sing_host_port(base_url: str | None) -> tuple[str, int] | None:
    """严格解析本机回环地址的 (host, port)，非回环地址一律返回 None。"""
    normalized = normalize_local_sing_url(base_url)
    return parse_loopback_host_port(normalized)


def _ensure_loopback_base(base_url: str | None) -> tuple[str, str]:
    normalized = normalize_local_sing_url(base_url)
    if _parse_loopback_sing_host_port(normalized) is None:
        return normalized, _LOOPBACK_ONLY_ERROR
    return normalized, ""


def _is_unc_or_device_path(raw: str | os.PathLike[str] | None) -> bool:
    return is_unsafe_local_path(raw, allow_empty=False)


def _clamp_pitch_shift(value: Any) -> int:
    """安全解析并钳制移调半音数 [-12, 12]，拦截 NaN / Inf / bool / OverflowError。"""
    if isinstance(value, bool):
        return 0
    try:
        fv = float(value)
        if not math.isfinite(fv):
            return 0
        return max(-12, min(12, int(round(fv))))
    except (TypeError, ValueError, OverflowError):
        return 0


def _normalize_pitch_param(value: Any) -> int | str:
    """兼容支持 'auto' 自动估算音高与整数移调 [-12, 12]。"""
    if isinstance(value, str) and value.strip().lower() == "auto":
        return "auto"
    return _clamp_pitch_shift(value)


def _parse_optional_pitch(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        fv = float(value)
        if not math.isfinite(fv):
            return None
        return max(-12, min(12, int(round(fv))))
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_finite_float(
    value: Any,
    default: float = 0.0,
    *,
    lo: float | None = None,
    hi: float | None = None,
    ndigits: int = 4,
) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        fv = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(fv):
        return default
    if lo is not None:
        fv = max(lo, fv)
    if hi is not None:
        fv = min(hi, fv)
    return round(fv, ndigits)


def _validate_remix_params(
    *,
    vocal_gain_db: float = 0.0,
    inst_gain_db: float = 0.0,
    reverb_wet: float = 0.12,
) -> tuple[bool, dict[str, float], str]:
    """严格校验实时混音微调参数，拦截 bool / NaN / Inf / 越界值。"""
    specs = (
        ("vocal_gain_db", vocal_gain_db, -6.0, 6.0, "人声增益必须在 -6 ~ +6 dB 范围内"),
        ("inst_gain_db", inst_gain_db, -6.0, 6.0, "伴奏增益必须在 -6 ~ +6 dB 范围内"),
        ("reverb_wet", reverb_wet, 0.0, 0.30, "混响比例必须在 0% ~ 30%（0.0 ~ 0.30）范围内"),
    )
    out: dict[str, float] = {}
    for key, raw, lo, hi, err in specs:
        if isinstance(raw, bool):
            return False, {}, err
        try:
            fv = float(raw)
        except (TypeError, ValueError, OverflowError):
            return False, {}, err
        if not math.isfinite(fv) or fv < lo or fv > hi:
            return False, {}, err
        out[key] = round(fv, 4)
    return True, out, ""


def _read_bounded_http(resp: Any, max_bytes: int, *, truncate: bool = False) -> bytes:
    """有界读取 HTTP 响应体，防止过大响应耗尽内存；兼容测试中无参 read() 与 Mock 伪响应对象。"""
    return read_bounded(
        resp,
        max_bytes,
        raise_on_overflow=not truncate,
        err_cls=ValueError,
        label="本机翻唱响应",
    )


def _build_sing_headers(base_headers: dict[str, str], auth_token: str = "") -> dict[str, str]:
    headers = dict(base_headers)
    tok = str(auth_token or "").strip()
    if tok:
        headers["X-Miku-Token"] = tok
    return headers


def _resp_status(resp: Any) -> int:
    return int(getattr(resp, "status", 200) or 200)


def _read_http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw_bytes = _read_bounded_http(exc, _MAX_ERROR_HTTP_BYTES, truncate=True)
        raw = raw_bytes.decode("utf-8", errors="replace").strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("error"):
                    raw = str(parsed["error"])
            except ValueError:
                pass
            return _sanitize_error(raw)[:160]
    except Exception as read_exc:
        log_exception_throttled(
            "sing_cover_http",
            "read_http_err_detail",
            read_exc,
            context="读取翻唱服务 HTTP 错误详情失败",
            interval=60.0,
        )
    return ""


def check_local_sing_health(
    base_url: str | None,
    *,
    timeout: float = 3.0,
    auth_token: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """检测本机初音翻唱服务的 GET /health 端点；拦截非回环地址，永不抛未捕获异常。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err, {}

    req = urllib.request.Request(
        f"{base}/health",
        headers=_build_sing_headers({"Accept": "application/json"}, auth_token),
        method="GET",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            body = _read_bounded_http(resp, _MAX_JSON_HTTP_BYTES)
        if status != 200:
            return False, f"本机翻唱服务返回异常状态码 HTTP {status}", {}
        data = json.loads(body.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return False, "本机翻唱服务健康检查响应格式无效", {}
        if data.get("ok") is False:
            detail = _sanitize_error(str(data.get("error") or "服务尚未就绪"))
            return False, f"本机翻唱服务未就绪：{detail}", data
        if not any(k in data for k in _SING_HEALTH_SIGNATURE_KEYS):
            return False, "目标端口响应缺少本机翻唱服务健康特征，可能被其他程序占用", data
        status_field = data.get("status")
        if status_field is not None and str(status_field).strip().lower() not in (
            "ok",
            "ready",
            "healthy",
            "up",
            "running",
        ):
            detail = _sanitize_error(str(data.get("error") or status_field))
            return False, f"本机翻唱服务未就绪：{detail}", data
        gpu = str(data.get("gpu") or data.get("device") or "本机").strip() or "本机"
        model = str(data.get("model") or data.get("svc") or data.get("engine") or "").strip()
        summary = f"已连接 · {gpu} ({model})" if model else f"已连接 · {gpu}"
        return True, summary, data
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        msg = f"本机翻唱服务返回 HTTP {exc.code}" + (f"：{detail}" if detail else "")
        return False, msg, {}
    except TimeoutError:
        return False, "连接本机翻唱服务超时，请确认服务已启动", {}
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return False, "连接本机翻唱服务超时，请确认服务已启动", {}
        return False, "无法连接到本机翻唱服务，请确认服务已启动且端口一致", {}
    except ValueError:
        return False, "本机翻唱服务健康检查响应格式无效", {}
    except Exception as exc:
        return False, f"本机翻唱服务检测失败：{_sanitize_error(str(exc))}", {}


def submit_cover_job(
    base_url: str | None,
    audio_path: str | os.PathLike[str],
    *,
    title: str = "",
    artist: str = "",
    pitch_shift: int | str = 0,
    output_dir: str | os.PathLike[str] = "",
    timeout: float = 30.0,
    auth_token: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """向本机回环翻唱服务 POST /jobs/cover 提交练歌任务（JSON 协议，支持 pitch_shift='auto' 或 -12..+12）。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err, {}

    valid_audio, audio_err = is_supported_plain_audio(audio_path)
    if not valid_audio:
        return False, audio_err, {}

    src = Path(audio_path)
    if not src.is_file():
        return False, "找不到待练歌的音频文件，请重新录制或选择", {}

    pitch = _normalize_pitch_param(pitch_shift)

    clean_title = " ".join(str(title or "").split())[:120].strip() or src.stem
    clean_artist = " ".join(str(artist or "").split())[:80].strip()
    body: dict[str, Any] = {
        "audio_path": str(src.resolve()),
        "title": clean_title,
        "artist": clean_artist,
        "pitch_shift": pitch,
    }
    if str(output_dir or "").strip():
        body["output_dir"] = str(Path(output_dir).resolve())

    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/jobs/cover",
        data=payload,
        headers=_build_sing_headers(
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            auth_token,
        ),
        method="POST",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            raw = _read_bounded_http(resp, _MAX_JSON_HTTP_BYTES)
        if status not in (200, 201, 202):
            return False, f"提交练歌任务失败（HTTP {status}）", {}
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return False, "本机翻唱服务响应格式无效", {}
        if data.get("ok") is False:
            detail = _sanitize_error(str(data.get("error") or "提交被拒绝"))
            return False, f"提交练歌任务失败：{detail}", data
        job_id = str(data.get("job_id") or data.get("id") or "").strip()
        if not job_id:
            return False, "本机翻唱服务未返回有效的任务 ID", data
        normalized = dict(data)
        normalized["job_id"] = job_id
        return True, "", normalized
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        msg = f"提交练歌任务失败（HTTP {exc.code}）" + (f"：{detail}" if detail else "")
        return False, msg, {}
    except TimeoutError:
        return False, "提交练歌任务超时，请检查本机翻唱服务状态", {}
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return False, "提交练歌任务超时，请检查本机翻唱服务状态", {}
        return False, "无法连接到本机翻唱服务，请确认服务已启动", {}
    except ValueError:
        return False, "本机翻唱服务返回的提交结果格式无效", {}
    except Exception as exc:
        return False, f"提交练歌任务异常：{_sanitize_error(str(exc))}", {}


def poll_cover_job(
    base_url: str | None,
    job_id: str,
    *,
    timeout: float = 5.0,
    auth_token: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """查询本机翻唱任务进度 GET /jobs/{job_id}。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err, {}
    jid = str(job_id or "").strip()
    if not jid:
        return False, "任务 ID 为空", {}

    safe_jid = urllib.parse.quote(jid, safe="")
    req = urllib.request.Request(
        f"{base}/jobs/{safe_jid}",
        headers=_build_sing_headers({"Accept": "application/json"}, auth_token),
        method="GET",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status_code = _resp_status(resp)
            raw = _read_bounded_http(resp, _MAX_JSON_HTTP_BYTES)
        if status_code != 200:
            return False, f"查询练歌进度失败（HTTP {status_code}）", {}
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return False, "练歌进度响应格式无效", {}

        raw_status = str(data.get("status") or "queued").strip().lower()
        if raw_status == "completed":
            norm_status = "done"
        elif raw_status == "error":
            norm_status = "failed"
        elif raw_status == "pending":
            norm_status = "queued"
        elif raw_status in ("cancelled", "canceled"):
            norm_status = "cancelled"
        else:
            norm_status = raw_status

        try:
            progress_raw = data.get("progress")
            if progress_raw is None or isinstance(progress_raw, bool):
                progress = _STAGE_PROGRESS_FALLBACK.get(norm_status, 0)
            else:
                pfv = float(progress_raw)
                if not math.isfinite(pfv):
                    progress = _STAGE_PROGRESS_FALLBACK.get(norm_status, 0)
                else:
                    progress = max(0, min(100, int(round(pfv))))
        except (TypeError, ValueError, OverflowError):
            progress = _STAGE_PROGRESS_FALLBACK.get(norm_status, 0)
        if norm_status == "done":
            progress = 100
        elif norm_status == "cancelled":
            progress = 0

        stage_label = str(data.get("stage_label") or "").strip() or _STAGE_LABELS.get(norm_status, "正在练歌中…")
        output_path = str(data.get("output_path") or "").strip()
        try:
            dur = float(data.get("duration_sec") or 0.0)
            if not math.isfinite(dur) or dur < 0.0:
                dur = 0.0
        except (TypeError, ValueError, OverflowError):
            dur = 0.0
        error_text = _sanitize_error(str(data.get("error") or "").strip())
        rec_pitch = _parse_optional_pitch(data.get("recommended_pitch"))
        f0_hz = _parse_finite_float(data.get("f0_median_hz"), 0.0, lo=0.0, ndigits=2)
        pitch_hint = _sanitize_error(str(data.get("pitch_hint") or "").strip())[:160]
        stem_cache_hit = bool(data.get("stem_cache_hit", False))
        can_remix = bool(data.get("can_remix", False))
        vocal_gain = _parse_finite_float(data.get("vocal_gain_db"), 0.0, lo=-6.0, hi=6.0, ndigits=2)
        inst_gain = _parse_finite_float(data.get("inst_gain_db"), 0.0, lo=-6.0, hi=6.0, ndigits=2)
        reverb_wet = _parse_finite_float(data.get("reverb_wet"), 0.12, lo=0.0, hi=0.30, ndigits=4)
        try:
            mix_rev = max(0, int(data.get("mix_rev") or 0))
        except (TypeError, ValueError, OverflowError):
            mix_rev = 0

        result = dict(data)
        result.update({
            "job_id": str(data.get("job_id") or jid),
            "status": norm_status,
            "progress": progress,
            "stage_label": stage_label,
            "output_path": output_path,
            "duration_sec": round(dur, 3),
            "recommended_pitch": rec_pitch,
            "f0_median_hz": f0_hz,
            "pitch_hint": pitch_hint,
            "stem_cache_hit": stem_cache_hit,
            "can_remix": can_remix,
            "vocal_gain_db": vocal_gain,
            "inst_gain_db": inst_gain,
            "reverb_wet": reverb_wet,
            "mix_rev": mix_rev,
            "error": error_text,
        })
        return True, "", result
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        msg = f"查询练歌进度失败（HTTP {exc.code}）" + (f"：{detail}" if detail else "")
        return False, msg, {}
    except TimeoutError:
        return False, "查询练歌进度超时", {}
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return False, "查询练歌进度超时", {}
        return False, "无法连接到本机翻唱服务", {}
    except ValueError:
        return False, "练歌进度响应格式无效", {}
    except Exception as exc:
        return False, f"查询练歌进度异常：{_sanitize_error(str(exc))}", {}


def cancel_cover_job(
    base_url: str | None,
    job_id: str,
    *,
    timeout: float = 5.0,
    auth_token: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """向本机回环翻唱服务 POST /jobs/{job_id}/cancel 取消任务并释放显存。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err, {}
    jid = str(job_id or "").strip()
    if not jid or not _SAFE_TRACK_ID_RE.fullmatch(jid):
        return False, "任务 ID 无效", {}

    safe_jid = urllib.parse.quote(jid, safe="")
    req = urllib.request.Request(
        f"{base}/jobs/{safe_jid}/cancel",
        data=b"{}",
        headers=_build_sing_headers(
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            auth_token,
        ),
        method="POST",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            raw = _read_bounded_http(resp, _MAX_JSON_HTTP_BYTES)
        if status not in (200, 202):
            return False, f"取消练歌任务失败（HTTP {status}）", {}
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return False, "取消练歌响应格式无效", {}
        if data.get("ok") is False:
            detail = _sanitize_error(str(data.get("error") or "取消被拒绝"))
            return False, detail, data
        msg = _sanitize_error(str(data.get("message") or data.get("stage_label") or "已取消练歌"))
        return True, msg, data
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        msg = detail or f"取消练歌任务失败（HTTP {exc.code}）"
        return False, msg, {}
    except TimeoutError:
        return False, "取消练歌请求超时", {}
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return False, "取消练歌请求超时", {}
        return False, "无法连接到本机翻唱服务", {}
    except ValueError:
        return False, "取消练歌响应格式无效", {}
    except Exception as exc:
        return False, f"取消练歌任务异常：{_sanitize_error(str(exc))}", {}


def remix_cover_track(
    base_url: str | None,
    track_id: str,
    *,
    vocal_gain_db: float = 0.0,
    inst_gain_db: float = 0.0,
    reverb_wet: float = 0.12,
    timeout: float = 15.0,
    auth_token: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """向本机回环翻唱服务 POST /library/{track_id}/remix 触发 0.1s 纯 CPU 实时混音微调。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err, {}
    tid = str(track_id or "").strip()
    if not tid or not _SAFE_TRACK_ID_RE.fullmatch(tid):
        return False, "曲目 ID 无效", {}

    ok_p, params, err_p = _validate_remix_params(
        vocal_gain_db=vocal_gain_db,
        inst_gain_db=inst_gain_db,
        reverb_wet=reverb_wet,
    )
    if not ok_p:
        return False, err_p, {}

    safe_tid = urllib.parse.quote(tid, safe="")
    payload = json.dumps(params, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/library/{safe_tid}/remix",
        data=payload,
        headers=_build_sing_headers(
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            auth_token,
        ),
        method="POST",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            raw = _read_bounded_http(resp, _MAX_JSON_HTTP_BYTES)
        if status != 200:
            return False, f"实时混音微调失败（HTTP {status}）", {}
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return False, "实时混音响应格式无效", {}
        if data.get("ok") is False:
            detail = _sanitize_error(str(data.get("error") or "混音微调失败"))
            return False, detail, data
        audio_raw = str(data.get("audio_path") or data.get("output_path") or "").strip()
        if not audio_raw:
            return False, "实时混音未返回新的音频文件路径", data
        if _is_unc_or_device_path(audio_raw):
            return False, "实时混音返回了不安全的音频路径", {}
        if Path(audio_raw).suffix.lower() not in SUPPORTED_PLAIN_AUDIO_EXTS:
            return False, "实时混音返回了不受支持的音频格式", {}
        normalized = dict(data)
        normalized["audio_path"] = audio_raw
        normalized["output_path"] = audio_raw
        normalized["remix_params"] = dict(data.get("remix_params") or params)
        try:
            normalized["mix_rev"] = max(0, int(data.get("mix_rev") or 0))
        except (TypeError, ValueError, OverflowError):
            normalized["mix_rev"] = 0
        return True, "", normalized
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        msg = detail or f"实时混音微调失败（HTTP {exc.code}）"
        return False, msg, {}
    except TimeoutError:
        return False, "实时混音微调超时，请稍后重试", {}
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return False, "实时混音微调超时，请稍后重试", {}
        return False, "无法连接到本机翻唱服务，请确认服务已启动", {}
    except ValueError:
        return False, "实时混音响应格式无效", {}
    except Exception as exc:
        return False, f"实时混音微调异常：{_sanitize_error(str(exc))}", {}


def fetch_remote_library(
    base_url: str | None,
    *,
    timeout: float = 5.0,
    auth_token: str = "",
) -> tuple[bool, str, list[dict[str, Any]]]:
    """从本机翻唱服务读取 GET /library 列表。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err, []
    req = urllib.request.Request(
        f"{base}/library",
        headers=_build_sing_headers({"Accept": "application/json"}, auth_token),
        method="GET",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status = _resp_status(resp)
            raw = _read_bounded_http(resp, _MAX_JSON_HTTP_BYTES)
        if status != 200:
            return False, f"读取远程曲库失败（HTTP {status}）", []
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict):
            items = data.get("tracks") or data.get("items") or []
        elif isinstance(data, list):
            items = data
        else:
            return False, "远程曲库响应格式无效", []
        cleaned = [item for item in items if isinstance(item, dict)]
        return True, "", cleaned
    except urllib.error.HTTPError as exc:
        return False, f"读取远程曲库失败（HTTP {exc.code}）", []
    except Exception as exc:
        return False, f"读取远程曲库失败：{_sanitize_error(str(exc))}", []


def delete_remote_cover(
    base_url: str | None,
    cover_id: str,
    *,
    timeout: float = 5.0,
    auth_token: str = "",
) -> tuple[bool, str]:
    """通知本机翻唱服务 DELETE /library/{id} 删除远端条目。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False, err
    cid = str(cover_id or "").strip()
    if not cid:
        return False, "曲目 ID 为空"
    safe_cid = urllib.parse.quote(cid, safe="")
    req = urllib.request.Request(
        f"{base}/library/{safe_cid}",
        headers=_build_sing_headers({"Accept": "application/json"}, auth_token),
        method="DELETE",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout) as resp:
            status = _resp_status(resp)
        if status in (200, 202, 204):
            return True, ""
        return False, f"删除远程翻唱失败（HTTP {status}）"
    except urllib.error.HTTPError as exc:
        return False, f"删除远程翻唱失败（HTTP {exc.code}）"
    except Exception as exc:
        return False, f"删除远程翻唱失败：{_sanitize_error(str(exc))}"


def try_shutdown_loopback_sing(
    base_url: str | None,
    *,
    timeout: float = 1.5,
    auth_token: str = "",
) -> bool:
    """仅向本机回环地址发 POST /shutdown 优雅停服，绝不触碰外部地址。"""
    base, err = _ensure_loopback_base(base_url)
    if err:
        return False
    req = urllib.request.Request(
        f"{base}/shutdown",
        data=b"{}",
        headers=_build_sing_headers({"Content-Type": "application/json"}, auth_token),
        method="POST",
    )
    try:
        with _resolve_urlopen()(req, timeout=timeout):
            pass
        return True
    except Exception as exc:
        log_exception_throttled("sing_cover", "shutdown_sing", exc, context="本机翻唱 /shutdown 请求失败")
        return False


__all__ = (
    "DEFAULT_LOCAL_SING_URL",
    "_LOOPBACK_ONLY_ERROR",
    "_MAX_ERROR_HTTP_BYTES",
    "_MAX_JSON_HTTP_BYTES",
    "_ORIG_URLOPEN",
    "_SAFE_TRACK_ID_RE",
    "_SING_HEALTH_SIGNATURE_KEYS",
    "_STAGE_LABELS",
    "_STAGE_PROGRESS_FALLBACK",
    "_build_sing_headers",
    "_clamp_pitch_shift",
    "_ensure_loopback_base",
    "_is_unc_or_device_path",
    "_normalize_pitch_param",
    "_parse_finite_float",
    "_parse_loopback_sing_host_port",
    "_parse_optional_pitch",
    "_read_bounded_http",
    "_read_http_error_detail",
    "_urlopen_local_aware",
    "_validate_remix_params",
    "cancel_cover_job",
    "check_local_sing_health",
    "delete_remote_cover",
    "fetch_remote_library",
    "normalize_local_sing_url",
    "poll_cover_job",
    "remix_cover_track",
    "submit_cover_job",
    "try_shutdown_loopback_sing",
)

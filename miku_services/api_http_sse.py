"""OpenAI 兼容 API HTTP/SSE 传输层（纯标准库，零 PySide6 依赖）：本地直连、有界读取、/models 与 SSE 流式对话执行。"""
from __future__ import annotations

import codecs
import http.client
import json
import socket
import sys
import threading
import urllib
import urllib.error
import urllib.parse
import urllib.request

from miku_services.api_protocol import (
    API_REQUEST_TIMEOUT,
    MAX_RESPONSE_BYTES,
    _RequestCancelledError,
    _ResponseTooLargeError,
    _SSE_BRACKET_SENTINEL_RE,
    _StreamProtocolError,
    _ThinkStreamSplitter,
    _extract_reply_and_thinking,
    _extract_stream_chunk_delta_ex,
    _has_forbidden_scheme,
    _is_local_url,
    _is_loopback_url,
    _peek_emotion_tag,
    _visible_stream_text,
    resolve_models_url,
)
from miku_core.local_service_utils import (
    NoRedirectHandler as _NoRedirectHandler,
    read_bounded,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled


_ORIG_BUILD_OPENER = urllib.request.build_opener
_ORIG_URLOPEN = urllib.request.urlopen
_LOCAL_OPENER_LOCK = threading.Lock()
_LOCAL_OPENER = None
_EXTERNAL_OPENER = None


def _urlopen_local_aware(req, *, timeout: float | None = None):
    """本模块薄委托至公共回环免代理/禁重定向 urlopen。"""
    return urlopen_local_aware(
        req,
        timeout=timeout,
        urllib_mod=urllib.request,
        orig_urlopen=_ORIG_URLOPEN,
        orig_build_opener=_ORIG_BUILD_OPENER,
        allow_dot_local=True,
    )


def _resolve_dc_module():
    return sys.modules.get("desktop_connection") or sys.modules.get("miku_services.desktop_connection")


def _resolve_dc_urllib_request(dc_mod=None):
    mod = _resolve_dc_module() if dc_mod is None else dc_mod
    if mod is None:
        return urllib.request
    u_mod = getattr(mod, "urllib", urllib)
    return getattr(u_mod, "request", urllib.request)


def _resolve_dc_open_url():
    dc_mod = _resolve_dc_module()
    return getattr(dc_mod, "_open_url", _open_url) if dc_mod is not None else _open_url


def _resp_headers(resp):
    return getattr(resp, "headers", None)


def _get_local_opener():
    global _LOCAL_OPENER
    dc_mod = _resolve_dc_module()
    orig_build = getattr(dc_mod, "_ORIG_BUILD_OPENER", _ORIG_BUILD_OPENER) if dc_mod is not None else _ORIG_BUILD_OPENER
    cur_build = _resolve_dc_urllib_request(dc_mod).build_opener
    if cur_build is not orig_build:
        return cur_build(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    with _LOCAL_OPENER_LOCK:
        if _LOCAL_OPENER is None:
            _LOCAL_OPENER = orig_build(urllib.request.ProxyHandler({}), _NoRedirectHandler())
        return _LOCAL_OPENER


def _get_external_opener():
    global _EXTERNAL_OPENER
    dc_mod = _resolve_dc_module()
    orig_build = getattr(dc_mod, "_ORIG_BUILD_OPENER", _ORIG_BUILD_OPENER) if dc_mod is not None else _ORIG_BUILD_OPENER
    cur_build = _resolve_dc_urllib_request(dc_mod).build_opener
    if cur_build is not orig_build:
        return cur_build(_NoRedirectHandler())
    with _LOCAL_OPENER_LOCK:
        if _EXTERNAL_OPENER is None:
            _EXTERNAL_OPENER = orig_build(_NoRedirectHandler())
        return _EXTERNAL_OPENER


def _open_url(req: urllib.request.Request, *, endpoint: str, timeout: float):
    """本地地址绕过系统代理直连，公网地址遵循系统网络设置；全线禁用 3xx 重定向以防密钥转发或 SSRF。"""
    if _is_local_url(endpoint):
        opener = _get_local_opener()
        return opener.open(req, timeout=timeout)
    cur_urlopen = _resolve_dc_urllib_request().urlopen
    if cur_urlopen is not _ORIG_URLOPEN:
        return cur_urlopen(req, timeout=timeout)
    opener = _get_external_opener()
    return opener.open(req, timeout=timeout)


def _force_close_response(resp) -> None:
    """非阻塞中断底层 socket 立即唤醒阻塞读线程；若无真实 socket 则回退关闭 resp。"""
    if resp is None:
        return
    signaled_sock = False
    try:
        fp = getattr(resp, "fp", None)
        raw = getattr(fp, "raw", None)
        sock = getattr(raw, "_sock", None)
        if sock is not None:
            signaled_sock = True
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    except Exception as exc:
        log_exception_throttled(
            "api_http_sse",
            "force_close_sock",
            exc,
            context="中断对话 HTTP 底层 socket 失败",
            interval=60.0,
        )
    if not signaled_sock:
        try:
            resp.close()
        except Exception as exc:
            log_exception_throttled(
                "api_http_sse",
                "force_close_resp",
                exc,
                context="关闭对话 HTTP 响应流失败",
                interval=60.0,
            )


def _read_bounded_bytes(
    resp,
    *,
    limit: int = MAX_RESPONSE_BYTES,
    cancel_event: threading.Event | None = None,
    prefix: bytes = b"",
) -> bytes:
    """按块读取响应体，强制执行字节上限并支持即时取消。"""
    return read_bounded(
        resp,
        limit,
        raise_on_overflow=True,
        err_cls=_ResponseTooLargeError,
        label="对话 API 响应",
        cancel_event=cancel_event,
        cancel_err_cls=_RequestCancelledError,
        prefix=prefix,
    )


def _is_non_json_sse_control(payload_str: str) -> bool:
    """识别中转站常见的非 JSON 心跳/控制帧（如 ping、[KEEPALIVE] 等）。"""
    if not payload_str:
        return True
    if not payload_str.startswith(("{", "[")):
        return True
    if _SSE_BRACKET_SENTINEL_RE.fullmatch(payload_str):
        return True
    return False


def fetch_available_models(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 10.0,
) -> tuple[bool, list[str], str]:
    """拉取 OpenAI 兼容端点 /models 可用模型列表，复用代理绕过、URL/DPAPI 安全校验与 2MB 上限。"""
    raw_url = (base_url or "").strip()
    key = (api_key or "").strip()

    if raw_url and _has_forbidden_scheme(raw_url):
        return False, [], "API 地址仅支持 http:// 或 https:// 协议，请检查「陪伴设置」中的接口地址。"

    endpoint = resolve_models_url(raw_url)
    if not endpoint:
        return False, [], "请先填写有效的 API 地址后再拉取模型列表。"

    if key.startswith("dpapi:"):
        return False, [], "检测到来自其他电脑的加密 API Key，无法在本机解密，请在「陪伴设置」中重新填写。"

    scheme = urllib.parse.urlparse(endpoint).scheme.lower()
    is_local = _is_local_url(endpoint)
    is_loopback = _is_loopback_url(endpoint)
    if scheme == "http" and not is_loopback and key:
        return False, [], "非本机回环地址禁止通过明文 http:// 发送 API Key，以防密钥在局域网或公网泄露，请改用 https:// 地址。"

    if not key and not is_local:
        return False, [], "请先填写对话 API Key 后再拉取模型列表。"

    headers = {
        "Accept": "application/json",
        "User-Agent": "MikuDesktop/1.0",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"

    dc_mod = _resolve_dc_module()
    open_fn = _resolve_dc_open_url()
    max_bytes = getattr(dc_mod, "MAX_RESPONSE_BYTES", MAX_RESPONSE_BYTES) if dc_mod is not None else MAX_RESPONSE_BYTES

    resp = None
    try:
        req = urllib.request.Request(endpoint, headers=headers, method="GET")
        resp = open_fn(req, endpoint=endpoint, timeout=max(1.0, float(timeout)))
        resp_hdrs = _resp_headers(resp)
        content_len_hdr = resp_hdrs.get("Content-Length") if resp_hdrs else None
        if content_len_hdr is not None:
            try:
                if int(content_len_hdr) > max_bytes:
                    raise _ResponseTooLargeError("Content-Length exceeds limit")
            except ValueError:
                pass
        raw_bytes = _read_bounded_bytes(resp, limit=max_bytes)
        data = json.loads(raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff"))
    except _ResponseTooLargeError:
        return False, [], "模型列表响应体积超过 2 MB 上限，已安全中止。"
    except urllib.error.HTTPError as exc:
        code = exc.code
        log_exception_throttled("api_http_sse", f"models_http_{code}", f"HTTP {code}", context="拉取 /models HTTP 错误")
        try:
            exc.close()
        except Exception as close_exc:
            log_exception_throttled(
                "api_http_sse",
                "models_http_err_close",
                close_exc,
                context="关闭 /models HTTPError 响应失败",
                interval=60.0,
            )
        if 300 <= code < 400:
            return False, [], f"已出于安全限制禁止自动跟随 HTTP 重定向（HTTP {code}），请填写最终 API 地址。"
        if code == 401:
            return False, [], "API Key 无效或已过期（HTTP 401），请检查密钥。"
        if code == 403:
            return False, [], "无权访问模型列表接口（HTTP 403），可手动输入模型名称。"
        if code == 404:
            return False, [], "服务端未提供 /models 接口（HTTP 404），可手动输入模型名称。"
        if code == 429:
            return False, [], "请求过于频繁（HTTP 429），请稍后再试。"
        if 500 <= code <= 599:
            return False, [], f"服务端暂时异常（HTTP {code}），请稍后再试。"
        return False, [], f"拉取模型列表失败（HTTP {code}），请检查 API 地址与配置。"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            return False, [], "拉取模型列表超时，请稍后再试。"
        return False, [], "无法连接到 API 地址，请检查网络或 Base URL。"
    except TimeoutError:
        return False, [], "拉取模型列表超时，请稍后再试。"
    except (http.client.HTTPException, OSError) as exc:
        log_exception_throttled("api_http_sse", "models_conn_err", type(exc).__name__, context="拉取 /models 连接中断")
        return False, [], "拉取模型列表时连接中断，请稍后重试。"
    except Exception as exc:
        log_exception_throttled("api_http_sse", "models_parse_err", type(exc).__name__, context="解析 /models 响应失败")
        return False, [], "解析模型列表响应失败，请确认服务端兼容 OpenAI /models 格式。"
    finally:
        _force_close_response(resp)

    raw_items = None
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            raw_items = data["data"]
        elif isinstance(data.get("models"), list):
            raw_items = data["models"]
    elif isinstance(data, list):
        raw_items = data

    model_ids: set[str] = set()
    if isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, str) and item.strip():
                model_ids.add(item.strip())
            elif isinstance(item, dict):
                mid = item.get("id") or item.get("name") or item.get("model")
                if isinstance(mid, str) and mid.strip():
                    model_ids.add(mid.strip())

    sorted_ids = sorted(model_ids)
    if not sorted_ids:
        return False, [], "接口已响应，但未返回可用模型列表，可手动填写模型名称。"
    return True, sorted_ids, f"已拉取 {len(sorted_ids)} 个可用模型"


def _read_sse_stream_ex(
    resp,
    *,
    limit: int = MAX_RESPONSE_BYTES,
    cancel_event: threading.Event | None = None,
    first_line: bytes = b"",
    on_visible_delta=None,
    on_thinking_delta=None,
    on_emotion=None,
) -> tuple[str, str, str | None]:
    """按块增量 UTF-8 解码读取 OpenAI SSE 流，同时实时分离思维链（reasoning_content 与 <think>）、情绪标签和正文。"""
    total_bytes = len(first_line)
    if total_bytes > limit:
        raise _ResponseTooLargeError("SSE stream exceeds limit")

    accumulated: list[str] = []
    thinking_chunks: list[str] = []
    last_visible = ""
    emitted_emotion: str | None = None
    actual_model: str | None = None
    data_lines: list[str] = []
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    splitter = _ThinkStreamSplitter()
    text_buf = ""
    bom_checked = False
    read_chunk = resp.read1 if hasattr(resp, "read1") else resp.read

    def _emit_thinking(piece: str) -> None:
        if not piece:
            return
        thinking_chunks.append(piece)
        if on_thinking_delta is not None:
            on_thinking_delta(piece, "".join(thinking_chunks))

    def _emit_answer(piece: str) -> None:
        nonlocal last_visible, emitted_emotion
        if not piece:
            return
        accumulated.append(piece)
        raw_now = "".join(accumulated) if (on_emotion is not None or on_visible_delta is not None) else ""
        if on_emotion is not None and emitted_emotion is None:
            found_emo = _peek_emotion_tag(raw_now)
            if found_emo:
                emitted_emotion = found_emo
                on_emotion(found_emo)
        if on_visible_delta is not None:
            vis = _visible_stream_text(raw_now)
            if vis != last_visible:
                delta_vis = vis[len(last_visible):] if vis.startswith(last_visible) else ""
                last_visible = vis
                on_visible_delta(delta_vis, vis)

    def _consume_event(*, strict: bool) -> bool:
        nonlocal actual_model
        if not data_lines:
            return False
        payload_str = "\n".join(data_lines).strip()
        if not payload_str:
            data_lines.clear()
            return False
        if payload_str == "[DONE]":
            data_lines.clear()
            return True
        try:
            obj = json.loads(payload_str)
        except ValueError:
            if strict:
                data_lines.clear()
                # 安全忽略非 JSON 控制/心跳帧，以及已有正常正文/思考内容时夹杂的坏心跳；
                # 仅当首帧/整场无有效内容且遇到截断坏 JSON 时抛错。
                if _is_non_json_sse_control(payload_str) or accumulated or thinking_chunks:
                    return False
                raise
            return False
        data_lines.clear()
        if isinstance(obj, dict) and obj.get("error"):
            err = obj["error"]
            code = err.get("code") if isinstance(err, dict) else None
            raise _StreamProtocolError(f"stream_error:{code or 'unknown'}")
        content_piece, reasoning_piece, mdl = _extract_stream_chunk_delta_ex(obj)
        if mdl:
            actual_model = mdl
        if reasoning_piece:
            _emit_thinking(reasoning_piece)
        if content_piece:
            think_delta, ans_delta = splitter.feed(content_piece)
            if think_delta:
                _emit_thinking(think_delta)
            if ans_delta:
                _emit_answer(ans_delta)
        return False

    def _process_line(raw_line_str: str) -> bool:
        line = raw_line_str.rstrip("\r")
        if not line:
            return _consume_event(strict=True)
        if line.startswith(":"):
            return False
        if line.startswith("data:"):
            data_val = line[5:]
            if data_val.startswith(" "):
                data_val = data_val[1:]
            if data_val.strip() == "[DONE]":
                if data_lines:
                    _consume_event(strict=True)
                return True
            data_lines.append(data_val)
            # OpenAI 常见实现每行即完整 JSON，尝试即时消费以实现最低首字延迟
            if _consume_event(strict=False):
                return True
        return False

    def _feed_text(decoded: str) -> bool:
        nonlocal text_buf, bom_checked
        if not decoded:
            return False
        if not bom_checked:
            bom_checked = True
            if decoded.startswith("\ufeff"):
                decoded = decoded[1:]
                if not decoded:
                    return False
        text_buf += decoded
        start = 0
        while True:
            nl = text_buf.find("\n", start)
            if nl < 0:
                break
            line_str = text_buf[start:nl]
            start = nl + 1
            if _process_line(line_str):
                text_buf = text_buf[start:]
                return True
        if start:
            text_buf = text_buf[start:]
        return False

    pending_first = first_line
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise _RequestCancelledError()
        if pending_first:
            chunk = pending_first
            pending_first = b""
        else:
            chunk = read_chunk(8192)
            if not chunk:
                tail = decoder.decode(b"", final=True)
                if _feed_text(tail):
                    break
                if text_buf:
                    rem = text_buf
                    text_buf = ""
                    if _process_line(rem):
                        break
                _consume_event(strict=True)
                break
            total_bytes += len(chunk)
            if total_bytes > limit:
                raise _ResponseTooLargeError("SSE stream exceeds limit")

        decoded = decoder.decode(chunk, final=False)
        if _feed_text(decoded):
            break

    tail_think, tail_ans = splitter.finish()
    if tail_think:
        _emit_thinking(tail_think)
    if tail_ans:
        _emit_answer(tail_ans)

    return "".join(accumulated).strip(), "".join(thinking_chunks).strip(), actual_model


def _read_sse_stream(
    resp,
    *,
    limit: int = MAX_RESPONSE_BYTES,
    cancel_event: threading.Event | None = None,
    first_line: bytes = b"",
    on_visible_delta=None,
    on_thinking_delta=None,
    on_emotion=None,
) -> tuple[str, str | None]:
    """向后兼容包装：按块增量解码 SSE 流并返回 (纯正文, 模型名)。"""
    text, _thinking, model = _read_sse_stream_ex(
        resp,
        limit=limit,
        cancel_event=cancel_event,
        first_line=first_line,
        on_visible_delta=on_visible_delta,
        on_thinking_delta=on_thinking_delta,
        on_emotion=on_emotion,
    )
    return text, model


def _format_chat_http_error(code: int) -> str:
    """将对话 API HTTP 状态码映射为用户可读错误文案。"""
    if 300 <= code < 400:
        return f"已出于安全限制禁止自动跟随 HTTP 重定向（HTTP {code}），请填写最终 API 地址。"
    if code == 401:
        return "API Key 无效或已过期（HTTP 401），请在「陪伴设置」中检查密钥。"
    if code == 402:
        return "API 账户余额不足（HTTP 402），请检查服务商额度。"
    if code == 403:
        return "API 访问被拒绝（HTTP 403），请检查密钥权限或地区限制。"
    if code == 404:
        return "接口地址或模型名称不存在（HTTP 404），请检查 API 地址与模型名。"
    if code == 429:
        return "请求过于频繁或触发限流（HTTP 429），请稍后再试。"
    if 500 <= code <= 599:
        return f"对话服务端暂时异常（HTTP {code}），请稍后再试。"
    return f"对话 API 返回错误（HTTP {code}），请检查接口配置。"


def _read_chat_response_body(
    resp,
    *,
    content_type: str,
    model: str,
    want_stream: bool,
    max_response_bytes: int,
    cancel_event: threading.Event | None,
    emit_delta,
    emit_thinking_delta,
    emit_emotion,
) -> tuple[str, str, str]:
    """按 Content-Type 或首块探测读取对话响应体，返回 (reply_text, reply_thinking, actual_model)。"""
    if "text/event-stream" in content_type:
        reply_text, reply_thinking, stream_model = _read_sse_stream_ex(
            resp,
            limit=max_response_bytes,
            cancel_event=cancel_event,
            on_visible_delta=emit_delta if want_stream else None,
            on_thinking_delta=emit_thinking_delta if want_stream else None,
            on_emotion=emit_emotion if want_stream else None,
        )
        return reply_text, reply_thinking, stream_model or model

    if "application/json" in content_type:
        raw_bytes = _read_bounded_bytes(resp, limit=max_response_bytes, cancel_event=cancel_event)
        data = json.loads(raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff"))
        reply_text, reply_thinking = _extract_reply_and_thinking(data)
        actual_model = data.get("model") if isinstance(data.get("model"), str) else model
        return reply_text, reply_thinking, actual_model

    # 未声明 Content-Type 或返回 text/plain 时按首块自动探测 SSE vs 普通 JSON（剥离 UTF-8 BOM）
    read_chunk = resp.read1 if hasattr(resp, "read1") else resp.read
    first_chunk = read_chunk(8192)
    if len(first_chunk) > max_response_bytes:
        raise _ResponseTooLargeError("response exceeds limit")
    probe_buf = bytearray(first_chunk)
    while first_chunk and len(probe_buf) < 64 and b"\n" not in probe_buf:
        raw_probe = bytes(probe_buf)
        if not (len(raw_probe) < 3 and b"\xef\xbb\xbf".startswith(raw_probe)):
            stripped_probe = raw_probe[3:] if raw_probe.startswith(b"\xef\xbb\xbf") else raw_probe
            stripped_probe = stripped_probe.lstrip()
            if stripped_probe.startswith((b"data:", b"event:", b":")):
                break
            if stripped_probe and not any(
                p.startswith(stripped_probe) for p in (b"data:", b"event:", b":")
            ):
                break
        if cancel_event is not None and cancel_event.is_set():
            raise _RequestCancelledError()
        more = read_chunk(8192)
        if not more:
            break
        probe_buf.extend(more)
        if len(probe_buf) > max_response_bytes:
            raise _ResponseTooLargeError("response exceeds limit")

    first_bytes = bytes(probe_buf)
    stripped_first = first_bytes[3:] if first_bytes.startswith(b"\xef\xbb\xbf") else first_bytes
    stripped_first = stripped_first.lstrip()
    if want_stream and stripped_first.startswith((b"data:", b"event:", b":")):
        reply_text, reply_thinking, stream_model = _read_sse_stream_ex(
            resp,
            limit=max_response_bytes,
            cancel_event=cancel_event,
            first_line=first_bytes,
            on_visible_delta=emit_delta,
            on_thinking_delta=emit_thinking_delta,
            on_emotion=emit_emotion,
        )
        return reply_text, reply_thinking, stream_model or model

    raw_bytes = _read_bounded_bytes(
        resp,
        limit=max_response_bytes,
        cancel_event=cancel_event,
        prefix=first_bytes,
    )
    data = json.loads(raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff"))
    reply_text, reply_thinking = _extract_reply_and_thinking(data)
    actual_model = data.get("model") if isinstance(data.get("model"), str) else model
    return reply_text, reply_thinking, actual_model


def execute_chat_http_request(
    *,
    endpoint: str,
    api_key: str,
    model: str,
    messages: list[dict],
    max_tokens: int,
    is_o_series: bool,
    want_stream: bool,
    req_id: int,
    kind: str,
    timeout: float = API_REQUEST_TIMEOUT,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    open_url_fn=None,
    cancel_event: threading.Event | None = None,
    on_response_opened=None,
    on_response_closed=None,
    on_stream_delta=None,
) -> dict:
    """执行一次 OpenAI 兼容 Chat Completions HTTP/SSE 请求并完成协议探测与错误分类。

    返回值结构：
    - 取消：``{"cancelled": True}``
    - 成功：``{"ok": True, "reply_text": str, "reply_thinking": str, "actual_model": str}``
    - 失败：``{"ok": False, "error": str}``
    """
    def _is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    stream_state = {"thinking_chars": 0, "answer_text": "", "emotion": None}

    def _emit_thinking_delta(_delta_think: str, full_think: str):
        if _is_cancelled() or on_stream_delta is None:
            return
        stream_state["thinking_chars"] = len(full_think)
        on_stream_delta({
            "type": "stream_delta",
            "id": req_id,
            "kind": kind,
            "delta": "",
            "text": stream_state["answer_text"],
            "phase": "thinking",
            "thinking_chars": stream_state["thinking_chars"],
        })

    def _emit_emotion(emo: str):
        if _is_cancelled() or on_stream_delta is None or not emo:
            return
        if stream_state["emotion"] == emo:
            return
        stream_state["emotion"] = emo
        on_stream_delta({
            "type": "stream_delta",
            "id": req_id,
            "kind": kind,
            "delta": "",
            "text": stream_state["answer_text"],
            "phase": "answer",
            "thinking_chars": stream_state["thinking_chars"],
            "emotion": emo,
        })

    def _emit_delta(delta_vis: str, full_vis: str):
        if _is_cancelled() or on_stream_delta is None:
            return
        stream_state["answer_text"] = full_vis
        ev = {
            "type": "stream_delta",
            "id": req_id,
            "kind": kind,
            "delta": delta_vis,
            "text": full_vis,
            "phase": "answer",
            "thinking_chars": stream_state["thinking_chars"],
        }
        if stream_state["emotion"]:
            ev["emotion"] = stream_state["emotion"]
        on_stream_delta(ev)

    resp = None
    try:
        if _is_cancelled():
            return {"cancelled": True}

        payload_obj: dict = {
            "model": model,
            "messages": messages,
        }
        if is_o_series:
            # OpenAI o1/o3/o4 要求使用 max_completion_tokens 且不支持自定义 temperature
            payload_obj["max_completion_tokens"] = max_tokens
        else:
            payload_obj["temperature"] = 0.75
            payload_obj["max_tokens"] = max_tokens
        if want_stream:
            payload_obj["stream"] = True

        body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json" if want_stream else "application/json",
            "User-Agent": "MikuDesktop/1.0",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        # 显式拦截包含控制字符的非法 header 值，避免底层编码阶段异常逃逸
        for hdr_val in headers.values():
            if not isinstance(hdr_val, str) or any(ch in hdr_val for ch in ("\r", "\n", "\x00")):
                raise ValueError("invalid HTTP header value")

        req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        opener = open_url_fn
        if opener is None:
            opener = _resolve_dc_open_url()

        if _is_cancelled():
            return {"cancelled": True}
        resp = opener(req, endpoint=endpoint, timeout=timeout)
        if callable(on_response_opened):
            if on_response_opened(resp) is False:
                return {"cancelled": True}
        elif _is_cancelled():
            return {"cancelled": True}

        # 预检 Content-Length，避免大包进入内存
        resp_hdrs = _resp_headers(resp)
        content_len_hdr = resp_hdrs.get("Content-Length") if resp_hdrs else None
        if content_len_hdr is not None:
            try:
                if int(content_len_hdr) > max_response_bytes:
                    raise _ResponseTooLargeError("Content-Length exceeds limit")
            except ValueError:
                pass

        content_type = (resp_hdrs.get("Content-Type") or "").lower() if resp_hdrs else ""

        reply_text, reply_thinking, actual_model = _read_chat_response_body(
            resp,
            content_type=content_type,
            model=model,
            want_stream=want_stream,
            max_response_bytes=max_response_bytes,
            cancel_event=cancel_event,
            emit_delta=_emit_delta,
            emit_thinking_delta=_emit_thinking_delta,
            emit_emotion=_emit_emotion,
        )

        if _is_cancelled():
            return {"cancelled": True}
        return {
            "ok": True,
            "reply_text": reply_text,
            "reply_thinking": reply_thinking,
            "actual_model": actual_model,
        }
    except _RequestCancelledError:
        return {"cancelled": True}
    except _ResponseTooLargeError:
        return {"ok": False, "error": "对话 API 返回内容过大（超过 2 MB 上限），已安全中止。"}
    except urllib.error.HTTPError as exc:
        code = exc.code
        log_exception_throttled("api_http_sse", f"chat_http_{code}", f"HTTP {code}", context=f"对话 API 错误（kind={kind}）")
        try:
            exc.close()
        except Exception as close_exc:
            log_exception_throttled(
                "api_http_sse",
                "chat_http_err_close",
                close_exc,
                context="关闭对话 HTTPError 响应失败",
                interval=60.0,
            )
        if _is_cancelled():
            return {"cancelled": True}
        return {"ok": False, "error": _format_chat_http_error(code)}
    except urllib.error.URLError as exc:
        if _is_cancelled():
            return {"cancelled": True}
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            msg = "对话 API 响应超时，请稍后再试。"
        else:
            msg = "无法连接到对话 API 地址，请检查网络或 API Base URL。"
        return {"ok": False, "error": msg}
    except TimeoutError:
        return {"ok": False, "error": "对话 API 响应超时，请稍后再试。"}
    except (http.client.HTTPException, OSError) as exc:
        log_exception_throttled("api_http_sse", "chat_conn_err", type(exc).__name__, context=f"对话 API 连接中断（kind={kind}）")
        return {"ok": False, "error": "与对话 API 的连接意外中断，请检查网络后重试。"}
    except Exception as exc:
        if resp is None:
            log_exception_throttled(
                "api_http_sse",
                "chat_req_err",
                type(exc).__name__,
                context=f"构造对话 API 请求失败（kind={kind}）",
            )
            return {"ok": False, "error": "构造对话 API 请求失败，请检查接口配置或请求参数。"}
        log_exception_throttled("api_http_sse", "chat_parse_err", type(exc).__name__, context=f"解析对话 API 响应失败（kind={kind}）")
        return {"ok": False, "error": "解析对话 API 响应失败，请确认接口兼容 OpenAI 格式。"}
    finally:
        if callable(on_response_closed):
            on_response_closed(resp)
        _force_close_response(resp)

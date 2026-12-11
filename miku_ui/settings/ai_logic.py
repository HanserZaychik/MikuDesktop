# -*- coding: utf-8 -*-
"""陪伴设置页 AI 服务商预设、人设模板、密钥掩码、模型列表拉取与目录选择逻辑。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import json
import re
import sys
import threading
from typing import cast
import urllib.error
import urllib.parse
import urllib.request

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QLineEdit, QMenu

import desktop_connection
from miku_core.local_service_utils import (
    NoRedirectHandler as _NoRedirectHandler,
    is_loopback_url as _is_loopback_host_url,
)
from miku_ui.settings.presets import (
    API_PROVIDER_PRESETS,
    PERSONA_PRESETS,
    ROOT,
    _file_dialog_cls,
    _has_dpapi_prefix,
    _is_ollama_url,
)

_FALLBACK_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_FALLBACK_BEARER_RE = re.compile(r"(?i)(Bearer\s+)\S+")
_FALLBACK_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")


def _sanitize_fallback_error(message: str, secret: str = "") -> str:
    text = str(message or "")
    key = (secret or "").strip()
    if key and key in text:
        text = text.replace(key, "***")
    text = _FALLBACK_BEARER_RE.sub(r"\1***", text)
    text = _FALLBACK_SK_RE.sub("sk-***", text)
    return text.strip()


def _fallback_fetch_models(base_url: str, api_key: str, *, timeout: float = 10.0) -> tuple[bool, list[str], str]:
    """当 desktop_connection.fetch_available_models 尚未注入时的本地兼容回退实现。"""
    url = (base_url or "").strip().rstrip("/")
    key = (api_key or "").strip()
    if not url:
        return False, [], "请先填写接口地址。"
    if _has_dpapi_prefix(key):
        return False, [], "检测到跨电脑加密密钥，无法在本机解密，请在「陪伴设置」中重新填写 API Key。"

    scheme_match = _FALLBACK_SCHEME_RE.match(url)
    if scheme_match is not None:
        if scheme_match.group(1).lower() not in ("http", "https"):
            return False, [], "接口地址仅支持 http:// 或 https:// 协议，请检查地址配置。"
    else:
        low_raw = url.lower()
        if low_raw.startswith(("127.0.0.1", "localhost", "[::1]")):
            url = "http://" + url
        else:
            url = "https://" + url

    low = url.lower()
    if low.endswith("/chat/completions"):
        models_url = url[: -len("/chat/completions")] + "/models"
    elif low.endswith("/models"):
        models_url = url
    else:
        parsed = urllib.parse.urlparse(url)
        models_url = (url + "/v1/models") if not (parsed.path or "").strip("/") else (url + "/models")

    try:
        parsed_ep = urllib.parse.urlparse(models_url)
    except ValueError:
        return False, [], "接口地址格式无效，请检查后重试。"
    if parsed_ep.scheme.lower() not in ("http", "https") or not parsed_ep.netloc:
        return False, [], "接口地址格式无效，仅支持 http:// 或 https:// 地址。"

    is_local = _is_loopback_host_url(models_url)
    if parsed_ep.scheme.lower() == "http" and not is_local and key:
        return False, [], "公网地址禁止通过明文 http:// 发送 API Key，以防密钥泄露，请改用 https:// 地址。"

    # 动态经 chat_panel_settings_logic 门面查找 urllib.request.build_opener，保障单测 patch 穿透
    facade_mod = sys.modules.get("chat_panel_settings_logic")
    facade_urllib = getattr(facade_mod, "urllib", None)
    facade_req_mod = getattr(facade_urllib, "request", None) if facade_urllib is not None else None
    build_opener = getattr(facade_req_mod, "build_opener", urllib.request.build_opener)
    proxy_handler_cls = getattr(facade_req_mod, "ProxyHandler", urllib.request.ProxyHandler)
    request_cls = getattr(facade_req_mod, "Request", urllib.request.Request)
    no_redirect_cls = getattr(facade_mod, "_NoRedirectHandler", _NoRedirectHandler)

    headers = {"Accept": "application/json", "User-Agent": "MikuDesktop/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = request_cls(models_url, headers=headers, method="GET")
    max_bytes = 2 * 1024 * 1024
    try:
        if is_local:
            opener = build_opener(proxy_handler_cls({}), no_redirect_cls())
        else:
            opener = build_opener(no_redirect_cls())
        with opener.open(req, timeout=timeout) as resp:
            try:
                raw = resp.read(max_bytes + 1)
            except TypeError:
                raw = resp.read()
        if len(raw) > max_bytes:
            return False, [], "模型列表响应体积超过 2 MB 上限，已安全中止。"
        payload = json.loads(raw.decode("utf-8", errors="replace").lstrip("\ufeff"))
        items = payload.get("data") if isinstance(payload, dict) else payload
        models = []
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
                    models.append(entry["id"].strip())
                elif isinstance(entry, str) and entry.strip():
                    models.append(entry.strip())
        models = list(dict.fromkeys(models))
        if not models:
            return False, [], "接口响应成功，但未返回可用模型列表。"
        return True, models, f"成功获取 {len(models)} 个模型"
    except urllib.error.HTTPError as exc:
        code = int(exc.code or 0)
        if 300 <= code <= 399:
            return False, [], f"拉取模型列表失败（HTTP {code}），出于安全限制已禁止自动重定向。"
        return False, [], f"拉取模型列表失败（HTTP {code}），请检查接口地址与密钥。"
    except Exception as exc:
        detail = _sanitize_fallback_error(str(exc), key)
        if detail:
            return False, [], f"拉取模型列表失败：{detail[:120]}"
        return False, [], "拉取模型列表失败，请检查网络或接口地址。"


def set_active_persona_button(panel, preset_key: str):
    buttons = panel.persona_preset_buttons if hasattr(panel, "persona_preset_buttons") else {}
    for key, btn in buttons.items():
        btn.setProperty("active", key == preset_key)
        btn.style().unpolish(btn)
        btn.style().polish(btn)


def apply_persona_preset(panel, preset_key: str) -> bool:
    """一键填入预设人设模板（不自动保存，允许继续微调）。"""
    spec = PERSONA_PRESETS.get(preset_key)
    if spec is None:
        return False
    panel._active_persona_preset = preset_key
    panel._set_active_persona_button(preset_key)
    panel.api_system_prompt.setText(spec["prompt"])
    panel.status.setText(f"已填入「{spec['label']}」人设模板，可继续微调后保存。")
    return True


def fetch_available_models(panel):
    """后台拉取当前 OpenAI 兼容接口的可用模型列表并弹出选择菜单。"""
    base_url = panel.api_base_url.text().strip()
    api_key = panel.api_key.text().strip()
    if not base_url:
        panel.status.setText("请先填写或选择一个接口地址，再拉取模型列表。")
        panel.api_base_url.setFocus()
        return
    panel._model_fetch_seq += 1
    seq = panel._model_fetch_seq
    if hasattr(panel, "fetch_models_button"):
        panel.fetch_models_button.setEnabled(False)
        panel.fetch_models_button.setText("拉取中…")
    panel.status.setText("正在拉取可用模型列表…")

    def _worker():
        dc_mod = sys.modules.get("desktop_connection", desktop_connection)
        fetcher = getattr(dc_mod, "fetch_available_models", None)
        panel_mod = sys.modules.get("chat_panel")
        facade_mod = sys.modules.get("chat_panel_settings_logic")
        panel_fb = getattr(panel_mod, "_fallback_fetch_models", None)
        facade_fb = getattr(facade_mod, "_fallback_fetch_models", None)
        if panel_fb is not None and panel_fb is not _fallback_fetch_models:
            fallback_fn = panel_fb
        elif facade_fb is not None:
            fallback_fn = facade_fb
        else:
            fallback_fn = _fallback_fetch_models
        try:
            if callable(fetcher):
                typed_fetcher = cast(Callable[..., tuple[bool, Sequence[str], str]], fetcher)
                ok, models, msg = typed_fetcher(base_url, api_key, timeout=10.0)
            else:
                ok, models, msg = fallback_fn(base_url, api_key, timeout=10.0)
        except Exception as exc:
            ok, models, msg = False, [], f"拉取模型列表失败：{exc}"
        try:
            panel._models_fetched.emit(seq, bool(ok), list(models or ()), str(msg or ""))
        except RuntimeError:
            pass

    threading.Thread(target=_worker, name=f"MikuFetchModels-{seq}", daemon=True).start()


def on_models_fetched(panel, seq: int, ok: bool, models, message: str):
    if seq != panel._model_fetch_seq:
        return
    if hasattr(panel, "fetch_models_button"):
        mode = panel.chat_backend.currentData() or "auto"
        panel.fetch_models_button.setEnabled(mode in ("api", "auto"))
        panel.fetch_models_button.setText("拉取")
    clean_models = [str(m).strip() for m in (models or ()) if str(m).strip()]
    if not ok or not clean_models:
        panel.status.setText(message or "未能拉取到可用模型列表，请检查接口地址与密钥。")
        return
    panel._fetched_models = clean_models
    panel.status.setText(f"已拉取 {len(clean_models)} 个可用模型，请在菜单中选择。")
    panel.show_models_menu(clean_models)


def show_models_menu(panel, models: list[str]) -> QMenu:
    """展示可一键填入 api_model 的非阻塞下拉菜单。"""
    if panel._models_menu is not None:
        panel._models_menu.close()
        panel._models_menu.deleteLater()
        panel._models_menu = None
    menu = QMenu(panel)
    for model_id in models[:30]:
        act = menu.addAction(model_id)
        act.triggered.connect(lambda _=False, name=model_id: panel._select_fetched_model(name))
    panel._models_menu = menu
    anchor = panel.fetch_models_button if hasattr(panel, "fetch_models_button") else panel.api_model
    menu.popup(anchor.mapToGlobal(QPoint(0, anchor.height())))
    return menu


def select_fetched_model(panel, model_name: str):
    panel.api_model.setText(model_name)
    panel.status.setText(f"已选择模型：{model_name}（点击「保存设置」生效）。")


def set_active_preset_button(panel, provider_key: str):
    buttons = panel.api_preset_buttons if hasattr(panel, "api_preset_buttons") else {}
    for key, btn in buttons.items():
        btn.setProperty("active", key == provider_key)
        btn.style().unpolish(btn)
        btn.style().polish(btn)


def apply_api_preset(panel, provider_key: str) -> bool:
    """一键填入常见服务商预设的 base_url 与 model，绝不误清用户已有 API Key。"""
    spec = API_PROVIDER_PRESETS.get(provider_key)
    if spec is None:
        return False
    panel._active_api_preset = provider_key
    panel._set_active_preset_button(provider_key)
    panel.api_base_url.setText(spec["base_url"])
    panel.api_model.setText(spec["model"])
    if not spec.get("requires_key", True):
        panel.api_key.setPlaceholderText("本地 Ollama 无需 API Key，留空即可")
    else:
        panel.api_key.setPlaceholderText("填写你的 API Key（本地 Ollama 可留空）")
    panel._refresh_api_key_notice(preset_hint=spec.get("hint", ""))
    return True


def refresh_api_key_notice(panel, preset_hint: str = ""):
    if not hasattr(panel, "api_key_notice"):
        return
    form = panel._ai_form if hasattr(panel, "_ai_form") else None
    key_text = panel.api_key.text()
    if _has_dpapi_prefix(key_text):
        panel.api_key_notice.setStyleSheet("color: #c84b28; font-size: 12px; font-weight: 600;")
        panel.api_key_notice.setText("检测到跨电脑加密密钥，请重新填写当前可用的 API Key。")
        panel._set_form_row_visible(form, panel.api_key_notice, True)
        return
    if panel._active_api_preset == "ollama" or _is_ollama_url(panel.api_base_url.text()):
        panel.api_key_notice.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        panel.api_key_notice.setText("本地 Ollama 免 API Key，留空即可连接本机服务（请先启动 Ollama）。")
        panel._set_form_row_visible(form, panel.api_key_notice, True)
        return
    if preset_hint:
        panel.api_key_notice.setStyleSheet("color: #4a8478; font-size: 12px;")
        panel.api_key_notice.setText(preset_hint)
        panel._set_form_row_visible(form, panel.api_key_notice, True)
        return
    panel.api_key_notice.clear()
    panel._set_form_row_visible(form, panel.api_key_notice, False)


def mask_api_key(panel):
    """关闭或隐藏设置面板时强制复位 API Key 为密码掩码，避免下次打开直接明文露出。"""
    if hasattr(panel, "api_key_toggle"):
        panel.api_key_toggle.blockSignals(True)
        panel.api_key_toggle.setChecked(False)
        panel.api_key_toggle.setText("显示")
        panel.api_key_toggle.blockSignals(False)
    if hasattr(panel, "api_key"):
        panel.api_key.setEchoMode(QLineEdit.EchoMode.Password)
    if hasattr(panel, "tts_api_key_toggle"):
        panel.tts_api_key_toggle.blockSignals(True)
        panel.tts_api_key_toggle.setChecked(False)
        panel.tts_api_key_toggle.setText("显示")
        panel.tts_api_key_toggle.blockSignals(False)
    if hasattr(panel, "tts_api_key"):
        panel.tts_api_key.setEchoMode(QLineEdit.EchoMode.Password)
    if hasattr(panel, "asr_api_key_toggle"):
        panel.asr_api_key_toggle.blockSignals(True)
        panel.asr_api_key_toggle.setChecked(False)
        panel.asr_api_key_toggle.setText("显示")
        panel.asr_api_key_toggle.blockSignals(False)
    if hasattr(panel, "asr_api_key"):
        panel.asr_api_key.setEchoMode(QLineEdit.EchoMode.Password)


def toggle_api_key_visibility(panel, checked):
    panel.api_key.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
    panel.api_key_toggle.setText("隐藏" if checked else "显示")


def sync_backend_fields(panel):
    mode = panel.chat_backend.currentData() or "auto"
    use_api = mode in ("api", "auto")
    use_bot = mode in ("miku_bot", "auto")
    for w in (
        panel.api_base_url, panel.api_key, panel.api_key_toggle, panel.api_model,
        panel.api_system_prompt, panel.api_stream,
    ):
        w.setEnabled(use_api)
    if hasattr(panel, "fetch_models_button"):
        panel.fetch_models_button.setEnabled(use_api)
    if hasattr(panel, "api_preset_buttons"):
        for btn in panel.api_preset_buttons.values():
            btn.setEnabled(use_api)
    if hasattr(panel, "persona_preset_buttons"):
        for btn in panel.persona_preset_buttons.values():
            btn.setEnabled(use_api)
    panel.bot_path.setEnabled(use_bot)
    panel.bot_browse.setEnabled(use_bot)


def browse_bot_root(panel):
    start_dir = panel.bot_path.text().strip() or str(ROOT)
    chosen = _file_dialog_cls().getExistingDirectory(panel, "选择本地 Miku_bot 目录", start_dir)
    if chosen:
        panel.bot_path.setText(chosen)


def browse_sticker_dir(panel):
    start_dir = panel.sticker_dir.text().strip() or str(ROOT / "表情包")
    chosen = _file_dialog_cls().getExistingDirectory(panel, "选择聊天表情包目录", start_dir)
    if chosen:
        panel.sticker_dir.setText(chosen)

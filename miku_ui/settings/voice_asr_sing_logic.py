# -*- coding: utf-8 -*-
"""陪伴设置页音量/语速联动、TTS/ASR/翻唱本地服务浏览、健康检测与试听逻辑。"""
from __future__ import annotations

import inspect
import re
import urllib.parse

from PySide6.QtWidgets import QLineEdit

from miku_core.runtime_log import log_exception_throttled

from miku_ui.settings.presets import (
    DEFAULT_ASR_API_MODEL,
    DEFAULT_ASR_API_URL,
    DEFAULT_ASR_LOCAL_URL,
    DEFAULT_LOCAL_SING_URL,
    DEFAULT_LOCAL_TTS_URL,
    ROOT,
    _file_dialog_cls,
    _has_dpapi_prefix,
    _is_ollama_url,
)


def _derive_openai_audio_endpoint(api_base_url: str, leaf: str) -> str:
    """从对话 API 根地址派生 /v1/audio/<leaf> 端点（leaf 为 speech 或 transcriptions）。"""
    raw = str(api_base_url or "").strip()
    if not raw:
        return ""
    if not re.match(r"(?i)^https?://", raw):
        low_raw = raw.lower()
        if low_raw.startswith(("127.0.0.1", "localhost", "[::1]")):
            raw = "http://" + raw
        else:
            raw = "https://" + raw
    cleaned = raw.rstrip("/")
    low = cleaned.lower()
    for suffix in ("/chat/completions", "/responses", "/models", "/audio/speech", "/audio/transcriptions"):
        if low.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            low = cleaned.lower()
            break
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    path = (parsed.path or "").rstrip("/")
    if not path:
        return f"{cleaned}/v1/audio/{leaf}"
    return f"{cleaned}/audio/{leaf}"


def resolve_chat_api_audio_preset(api_base_url: str) -> dict:
    """按「对话人设」接口地址智能识别语音 TTS / ASR 复用映射方案（绝不触碰或复制密钥）。"""
    raw = str(api_base_url or "").strip()
    if not raw:
        return {
            "supported": False,
            "platform": "empty",
            "label": "",
            "message": "请先在「对话人设」填写或选择对话接口地址后再复用。",
        }
    if _is_ollama_url(raw):
        return {
            "supported": False,
            "platform": "ollama",
            "label": "本地 Ollama",
            "message": "本地 Ollama 暂无原生语音 TTS / ASR 端点，请改用本机离线初音语音服务或单独配置在线服务。",
        }
    probe = raw if re.match(r"(?i)^https?://", raw) else ("https://" + raw)
    try:
        host = (urllib.parse.urlparse(probe).hostname or "").strip().lower()
    except ValueError:
        host = ""
    if not host:
        return {
            "supported": False,
            "platform": "invalid",
            "label": "",
            "message": "当前对话接口地址格式无效，暂无法推导语音端点。",
        }
    if "deepseek" in host:
        return {
            "supported": False,
            "platform": "deepseek",
            "label": "DeepSeek",
            "message": "DeepSeek 暂无原生语音 TTS / ASR 端点，已保留当前语音配置（可改用本机离线服务或单独配置语音平台）。",
        }
    tts_url = _derive_openai_audio_endpoint(raw, "speech")
    asr_url = _derive_openai_audio_endpoint(raw, "transcriptions")
    if not tts_url or not asr_url:
        return {
            "supported": False,
            "platform": "invalid",
            "label": "",
            "message": "当前对话接口地址无法推导 /v1/audio/* 端点，请检查地址格式。",
        }
    if host == "api.openai.com" or host.endswith(".openai.com"):
        return {
            "supported": True,
            "platform": "openai",
            "label": "OpenAI",
            "tts_provider": "openai",
            "tts_url": tts_url,
            "tts_model": "tts-1",
            "tts_voice": "nova",
            "asr_url": asr_url,
            "asr_model": "whisper-1",
            "message": "已按 OpenAI 平台复用对话 API 配置（密钥零拷贝动态复用）。",
        }
    if host == "api.siliconflow.cn" or "siliconflow" in host:
        return {
            "supported": True,
            "platform": "siliconflow",
            "label": "硅基流动",
            "tts_provider": "openai",
            "tts_url": tts_url,
            "tts_model": "FunAudioLLM/CosyVoice2-0.5B",
            "tts_voice": "",
            "asr_url": asr_url,
            "asr_model": "FunAudioLLM/SenseVoiceSmall",
            "message": "已按硅基流动平台复用对话 API 配置（密钥零拷贝动态复用）。",
        }
    return {
        "supported": True,
        "platform": "openai_compat",
        "label": "OpenAI 兼容中转",
        "tts_provider": "openai",
        "tts_url": tts_url,
        "tts_model": "tts-1",
        "tts_voice": "nova",
        "asr_url": asr_url,
        "asr_model": "whisper-1",
        "message": "已按当前对话 API 地址自动派生 /v1/audio/* 语音端点（密钥零拷贝动态复用）。",
    }


def sync_volume_from_slider(panel, value: int):
    if panel.volume.value() != value:
        panel.volume.blockSignals(True)
        panel.volume.setValue(value)
        panel.volume.blockSignals(False)


def sync_volume_from_spin(panel, value: int):
    if panel.volume_slider.value() != value:
        panel.volume_slider.blockSignals(True)
        panel.volume_slider.setValue(value)
        panel.volume_slider.blockSignals(False)


def sync_ambient_vol_from_slider(panel, value: int):
    if panel.focus_ambient_volume.value() != value:
        panel.focus_ambient_volume.blockSignals(True)
        panel.focus_ambient_volume.setValue(value)
        panel.focus_ambient_volume.blockSignals(False)


def sync_ambient_vol_from_spin(panel, value: int):
    if panel.focus_ambient_volume_slider.value() != value:
        panel.focus_ambient_volume_slider.blockSignals(True)
        panel.focus_ambient_volume_slider.setValue(value)
        panel.focus_ambient_volume_slider.blockSignals(False)


def sync_tts_speed_from_slider(panel, value: int):
    target = max(0.65, min(1.35, round(value / 100.0, 2)))
    if abs(panel.tts_local_speed.value() - target) >= 0.005:
        panel.tts_local_speed.blockSignals(True)
        panel.tts_local_speed.setValue(target)
        panel.tts_local_speed.blockSignals(False)


def sync_tts_speed_from_spin(panel, value: float):
    target = max(65, min(135, int(round(float(value) * 100))))
    if panel.tts_local_speed_slider.value() != target:
        panel.tts_local_speed_slider.blockSignals(True)
        panel.tts_local_speed_slider.setValue(target)
        panel.tts_local_speed_slider.blockSignals(False)


def sync_tts_mode_fields(panel, *_):
    mode = panel.tts_mode.currentData() or "off"
    if hasattr(panel, "tts_local_box"):
        panel.tts_local_box.setVisible(mode == "local")
    if hasattr(panel, "tts_api_box"):
        panel.tts_api_box.setVisible(mode == "api")


def _controller_music(panel):
    return getattr(panel.controller, "music", None)


def _panel_checkbox_checked(panel, attr_name: str) -> bool:
    return bool(getattr(panel, attr_name).isChecked()) if hasattr(panel, attr_name) else False


def sync_asr_mode_fields(panel, *_):
    mode = panel.asr_mode.currentData() or "off"
    form = panel._asr_form if hasattr(panel, "_asr_form") else None
    is_api = mode == "api"
    is_local = mode == "local"
    if hasattr(panel, "asr_reuse_chat_api"):
        panel._set_form_row_visible(form, panel.asr_reuse_chat_api, is_api)
    panel._set_form_row_visible(form, panel.asr_api_url, is_api)
    panel._set_form_row_visible(form, panel.asr_api_key_row, is_api)
    panel._set_form_row_visible(form, panel.asr_api_model, is_api)
    panel._set_form_row_visible(form, panel.asr_local_url, is_local)
    panel._set_form_row_visible(form, panel.asr_local_dir_row, is_local)
    panel._set_form_row_visible(form, panel.asr_action_row, is_api or is_local)
    sync_asr_reuse_fields(panel)
    panel._refresh_asr_api_key_notice()


def sync_tts_reuse_fields(panel, *_):
    """按 tts_reuse_chat_api 状态切换只读态与占位提示，严禁拷贝明文密钥。"""
    reuse = _panel_checkbox_checked(panel, "tts_reuse_chat_api")
    if hasattr(panel, "tts_api_key"):
        panel.tts_api_key.setReadOnly(reuse)
        if reuse:
            panel.tts_api_key.setEchoMode(QLineEdit.EchoMode.Password)
            panel.tts_api_key.setPlaceholderText("已自动复用对话 API 密钥")
        else:
            panel.tts_api_key.setPlaceholderText("填写语音服务 API Key（本机加密保存）")
    if hasattr(panel, "tts_api_key_toggle"):
        if reuse:
            panel.tts_api_key_toggle.blockSignals(True)
            panel.tts_api_key_toggle.setChecked(False)
            panel.tts_api_key_toggle.setText("显示")
            panel.tts_api_key_toggle.blockSignals(False)
        panel.tts_api_key_toggle.setEnabled(not reuse)
    if hasattr(panel, "tts_api_url"):
        panel.tts_api_url.setReadOnly(reuse)
    if hasattr(panel, "tts_api_provider"):
        panel.tts_api_provider.setEnabled(not reuse)
    if reuse and hasattr(panel, "api_base_url") and hasattr(panel, "tts_api_url"):
        derived = _derive_openai_audio_endpoint(panel.api_base_url.text(), "speech")
        if derived:
            panel.tts_api_url.setPlaceholderText(derived)
        else:
            panel.tts_api_url.setPlaceholderText("已自动复用对话 API 接口地址")
    elif not reuse:
        sync_tts_api_placeholders(panel)


def sync_asr_reuse_fields(panel, *_):
    """按 asr_reuse_chat_api 状态切换只读态与占位提示，严禁拷贝明文密钥。"""
    reuse = _panel_checkbox_checked(panel, "asr_reuse_chat_api")
    if hasattr(panel, "asr_api_key"):
        panel.asr_api_key.setReadOnly(reuse)
        if reuse:
            panel.asr_api_key.setEchoMode(QLineEdit.EchoMode.Password)
            panel.asr_api_key.setPlaceholderText("已自动复用对话 API 密钥")
        else:
            panel.asr_api_key.setPlaceholderText("填写语音识别 API Key（本机加密保存）")
    if hasattr(panel, "asr_api_key_toggle"):
        if reuse:
            panel.asr_api_key_toggle.blockSignals(True)
            panel.asr_api_key_toggle.setChecked(False)
            panel.asr_api_key_toggle.setText("显示")
            panel.asr_api_key_toggle.blockSignals(False)
        panel.asr_api_key_toggle.setEnabled(not reuse)
    if hasattr(panel, "asr_api_url"):
        panel.asr_api_url.setReadOnly(reuse)
        if reuse and hasattr(panel, "api_base_url"):
            derived = _derive_openai_audio_endpoint(panel.api_base_url.text(), "transcriptions")
            panel.asr_api_url.setPlaceholderText(derived or "已自动复用对话 API 接口地址")
        else:
            panel.asr_api_url.setPlaceholderText(f"默认 {DEFAULT_ASR_API_URL}")


def on_tts_reuse_toggled(panel, checked: bool):
    """勾选在线 TTS 复用对话 API 时自动识别平台并填充端点/模型，零拷贝明文密钥。"""
    if panel._syncing_settings:
        sync_tts_reuse_fields(panel)
        return
    if not checked:
        sync_tts_reuse_fields(panel)
        panel._refresh_tts_api_key_notice()
        return
    base_url = panel.api_base_url.text().strip() if hasattr(panel, "api_base_url") else ""
    preset = resolve_chat_api_audio_preset(base_url)
    if not preset["supported"]:
        if hasattr(panel, "tts_reuse_chat_api"):
            panel.tts_reuse_chat_api.blockSignals(True)
            panel.tts_reuse_chat_api.setChecked(False)
            panel.tts_reuse_chat_api.blockSignals(False)
        sync_tts_reuse_fields(panel)
        set_tts_status(panel, preset["message"], ok=False)
        return
    prov_idx = panel.tts_api_provider.findData(preset["tts_provider"])
    if prov_idx >= 0:
        panel.tts_api_provider.setCurrentIndex(prov_idx)
    panel.tts_api_url.setText(preset["tts_url"])
    panel.tts_api_model.setText(preset["tts_model"])
    if preset.get("tts_voice"):
        panel.tts_api_voice.setText(preset["tts_voice"])
    sync_tts_reuse_fields(panel)
    panel._refresh_tts_api_key_notice()
    set_tts_status(panel, preset["message"], ok=True)


def on_asr_reuse_toggled(panel, checked: bool):
    """勾选在线 ASR 复用对话 API 时自动识别平台并填充端点/模型，零拷贝明文密钥。"""
    if panel._syncing_settings:
        sync_asr_reuse_fields(panel)
        return
    if not checked:
        sync_asr_reuse_fields(panel)
        panel._refresh_asr_api_key_notice()
        return
    base_url = panel.api_base_url.text().strip() if hasattr(panel, "api_base_url") else ""
    preset = resolve_chat_api_audio_preset(base_url)
    if not preset["supported"]:
        if hasattr(panel, "asr_reuse_chat_api"):
            panel.asr_reuse_chat_api.blockSignals(True)
            panel.asr_reuse_chat_api.setChecked(False)
            panel.asr_reuse_chat_api.blockSignals(False)
        sync_asr_reuse_fields(panel)
        set_asr_status(panel, preset["message"], ok=False)
        return
    panel.asr_api_url.setText(preset["asr_url"])
    panel.asr_api_model.setText(preset["asr_model"])
    sync_asr_reuse_fields(panel)
    panel._refresh_asr_api_key_notice()
    set_asr_status(panel, preset["message"], ok=True)


def apply_voice_reuse_chat_api(panel) -> bool:
    """Tab 4 一键复用「对话人设」API 配置（同时联动在线 TTS 与在线 ASR，绝不复制明文密钥）。"""
    base_url = panel.api_base_url.text().strip() if hasattr(panel, "api_base_url") else ""
    preset = resolve_chat_api_audio_preset(base_url)
    if not preset["supported"]:
        set_tts_status(panel, preset["message"], ok=False)
        set_asr_status(panel, preset["message"], ok=False)
        if hasattr(panel, "status"):
            panel.status.setText(preset["message"])
        return False

    # 自动切入在线 API 模式（仅在原模式为 off 时自动开启，不强行覆盖本机离线服务用户选择）
    if (panel.tts_mode.currentData() or "off") == "off":
        idx = panel.tts_mode.findData("api")
        if idx >= 0:
            panel.tts_mode.setCurrentIndex(idx)
    if (panel.asr_mode.currentData() or "off") == "off":
        idx = panel.asr_mode.findData("api")
        if idx >= 0:
            panel.asr_mode.setCurrentIndex(idx)

    prov_idx = panel.tts_api_provider.findData(preset["tts_provider"])
    if prov_idx >= 0:
        panel.tts_api_provider.setCurrentIndex(prov_idx)
    panel.tts_api_url.setText(preset["tts_url"])
    panel.tts_api_model.setText(preset["tts_model"])
    if preset.get("tts_voice"):
        panel.tts_api_voice.setText(preset["tts_voice"])
    panel.asr_api_url.setText(preset["asr_url"])
    panel.asr_api_model.setText(preset["asr_model"])

    if hasattr(panel, "tts_reuse_chat_api"):
        panel.tts_reuse_chat_api.blockSignals(True)
        panel.tts_reuse_chat_api.setChecked(True)
        panel.tts_reuse_chat_api.blockSignals(False)
    if hasattr(panel, "asr_reuse_chat_api"):
        panel.asr_reuse_chat_api.blockSignals(True)
        panel.asr_reuse_chat_api.setChecked(True)
        panel.asr_reuse_chat_api.blockSignals(False)

    sync_tts_reuse_fields(panel)
    sync_asr_reuse_fields(panel)
    panel._refresh_tts_api_key_notice()
    panel._refresh_asr_api_key_notice()
    panel._mark_settings_dirty()

    msg = f"已一键复用「{preset['label']}」对话 API（密钥零拷贝动态复用），点「保存设置」生效。"
    set_tts_status(panel, msg, ok=True)
    set_asr_status(panel, msg, ok=True)
    if hasattr(panel, "status"):
        panel.status.setText(msg)
    return True


def toggle_asr_api_key_visibility(panel, checked):
    panel.asr_api_key.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
    panel.asr_api_key_toggle.setText("隐藏" if checked else "显示")


def refresh_asr_api_key_notice(panel):
    if not hasattr(panel, "asr_api_key_notice"):
        return
    form = panel._asr_form if hasattr(panel, "_asr_form") else None
    mode = panel.asr_mode.currentData() or "off"
    reusing = _panel_checkbox_checked(panel, "asr_reuse_chat_api")
    key_text = (panel.api_key.text() if hasattr(panel, "api_key") else "") if reusing else panel.asr_api_key.text()
    if mode == "api" and _has_dpapi_prefix(key_text):
        panel.asr_api_key_notice.setStyleSheet("color: #c84b28; font-size: 12px; font-weight: 600;")
        panel.asr_api_key_notice.setText("检测到跨电脑加密密钥，请重新填写当前可用的语音识别 API Key。")
        panel._set_form_row_visible(form, panel.asr_api_key_notice, True)
        return
    panel.asr_api_key_notice.clear()
    panel._set_form_row_visible(form, panel.asr_api_key_notice, False)


def set_asr_status(panel, message: str, *, ok: bool | None = None):
    if not hasattr(panel, "asr_status_label"):
        return
    if ok is True:
        panel.asr_status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
    elif ok is False:
        panel.asr_status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
    else:
        panel.asr_status_label.setStyleSheet("color: #7a918b; font-size: 12px;")
    panel.asr_status_label.setText(str(message or ""))


def browse_asr_local_service_dir(panel):
    start_dir = panel.asr_local_service_dir.text().strip() or str(ROOT)
    chosen = _file_dialog_cls().getExistingDirectory(panel, "选择本机 ASR 服务目录", start_dir)
    if chosen and chosen.strip():
        panel.asr_local_service_dir.setText(chosen.strip())


def on_asr_test_clicked(panel):
    mode = panel.asr_mode.currentData() or "off"
    if mode == "off":
        panel._set_asr_status("请先选择外部 API 或本机离线 ASR 模式。", ok=False)
        return
    reusing = _panel_checkbox_checked(panel, "asr_reuse_chat_api")
    override = {
        "asr_mode": mode,
        "asr_api_url": panel.asr_api_url.text().strip() or DEFAULT_ASR_API_URL,
        "asr_api_key": panel.asr_api_key.text().strip(),
        "asr_api_model": panel.asr_api_model.text().strip() or DEFAULT_ASR_API_MODEL,
        "asr_reuse_chat_api": reusing,
        "asr_local_url": panel.asr_local_url.text().strip() or DEFAULT_ASR_LOCAL_URL,
        "asr_local_service_dir": panel.asr_local_service_dir.text().strip(),
    }
    if reusing:
        if hasattr(panel, "api_base_url"):
            override["api_base_url"] = panel.api_base_url.text().strip()
        if hasattr(panel, "api_key"):
            override["api_key"] = panel.api_key.text().strip()
    panel._set_asr_status("正在检测语音识别服务连接…", ok=None)
    shell = getattr(panel.controller, "shell", None)
    tester = getattr(shell, "test_asr_connection_async", None) if shell is not None else None
    if callable(tester):
        tester(override, lambda ok, msg: panel._set_asr_status(msg, ok=ok))
    else:
        panel._set_asr_status("语音输入管理器尚未就绪，暂无法测试连接。", ok=False)


def sync_sing_local_fields(panel, *_):
    if hasattr(panel, "sing_local_box") and hasattr(panel, "sing_local_enabled"):
        panel.sing_local_box.setVisible(bool(panel.sing_local_enabled.isChecked()))


def set_sing_local_status(panel, message: str, *, ok: bool | None = None):
    if not hasattr(panel, "sing_local_status_label"):
        return
    if ok is True:
        panel.sing_local_status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
    elif ok is False:
        panel.sing_local_status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
    else:
        panel.sing_local_status_label.setStyleSheet("color: #7a918b; font-size: 12px;")
    panel.sing_local_status_label.setText(str(message or ""))


def browse_sing_local_service_dir(panel):
    start_dir = panel.sing_local_service_dir.text().strip() or str(ROOT)
    chosen = _file_dialog_cls().getExistingDirectory(panel, "选择本机初音翻唱服务目录", start_dir)
    if chosen and chosen.strip():
        panel.sing_local_service_dir.setText(chosen.strip())


def on_sing_local_test_clicked(panel):
    url = panel.sing_local_url.text().strip() or DEFAULT_LOCAL_SING_URL
    sdir = panel.sing_local_service_dir.text().strip()
    set_sing_local_status(panel, "正在启动并检测本机初音翻唱服务…" if sdir else "正在检测本机初音翻唱服务…", ok=None)
    music = _controller_music(panel)
    tester = getattr(music, "test_sing_cover_connection_async", None) if music is not None else None
    if callable(tester):
        tester(url, sdir, lambda ok, msg: set_sing_local_status(panel, msg, ok=ok))
        return
    set_sing_local_status(panel, "音乐协调器尚未就绪，暂无法检测连接。", ok=False)


def on_sing_local_library_clicked(panel):
    music = _controller_music(panel)
    opener = getattr(music, "open_cover_library_dialog", None) if music is not None else None
    if callable(opener):
        opener(parent=panel)
    else:
        set_sing_local_status(panel, "翻唱歌单模块尚未就绪。", ok=False)


def sync_tts_api_placeholders(panel, *_):
    if not hasattr(panel, "tts_api_provider"):
        return
    provider = panel.tts_api_provider.currentData() or "fish"
    if provider == "openai":
        panel.tts_api_url.setPlaceholderText("如 https://api.openai.com/v1/audio/speech")
        panel.tts_api_model.setPlaceholderText("默认 tts-1")
        panel.tts_api_voice.setPlaceholderText("如 alloy / nova / shimmer")
    else:
        panel.tts_api_url.setPlaceholderText("留空默认 https://api.fish.audio/v1/tts")
        panel.tts_api_model.setPlaceholderText("默认 s2.1-pro")
        panel.tts_api_voice.setPlaceholderText("填写 Fish Audio Reference ID")


def toggle_tts_api_key_visibility(panel, checked):
    panel.tts_api_key.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
    panel.tts_api_key_toggle.setText("隐藏" if checked else "显示")


def refresh_tts_api_key_notice(panel):
    if not hasattr(panel, "tts_api_key_notice"):
        return
    form = panel._tts_api_form if hasattr(panel, "_tts_api_form") else None
    reusing = _panel_checkbox_checked(panel, "tts_reuse_chat_api")
    key_text = (panel.api_key.text() if hasattr(panel, "api_key") else "") if reusing else panel.tts_api_key.text()
    if _has_dpapi_prefix(key_text):
        panel.tts_api_key_notice.setStyleSheet("color: #c84b28; font-size: 12px; font-weight: 600;")
        panel.tts_api_key_notice.setText("检测到跨电脑加密密钥，请重新填写当前可用的语音 API Key。")
        panel._set_form_row_visible(form, panel.tts_api_key_notice, True)
        return
    panel.tts_api_key_notice.clear()
    panel._set_form_row_visible(form, panel.tts_api_key_notice, False)


def set_tts_status(panel, message: str, *, ok: bool | None = None):
    if not hasattr(panel, "tts_status_label"):
        return
    if ok is True:
        panel.tts_status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
    elif ok is False:
        panel.tts_status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
    else:
        panel.tts_status_label.setStyleSheet("color: #7a918b; font-size: 12px;")
    panel.tts_status_label.setText(str(message or ""))


def ensure_voice_manager_connected(panel):
    vm = getattr(panel.controller, "voice_manager", None)
    if vm is None:
        return None
    if panel._connected_voice_manager is not vm:
        sig = getattr(vm, "test_finished", None)
        if sig is not None and callable(getattr(sig, "connect", None)):
            try:
                sig.connect(panel._on_tts_test_finished)
                panel._connected_voice_manager = vm
            except Exception as exc:
                log_exception_throttled(
                    "settings.voice_asr_sing",
                    "connect_vm_test_finished",
                    exc,
                    context="连接语音管理器测试完成信号失败",
                    interval=60.0,
                )
    return vm


def on_tts_test_finished(panel, *args):
    ok = None
    message = ""
    if len(args) >= 3 and isinstance(args[1], bool):
        ok = args[1]
        message = str(args[2] or "")
    elif len(args) >= 2 and isinstance(args[0], bool):
        ok = args[0]
        message = str(args[1] or "")
    elif len(args) >= 2 and isinstance(args[1], bool):
        ok = args[1]
        message = str(args[0] or "")
    elif len(args) == 1:
        if isinstance(args[0], bool):
            ok = args[0]
            message = "测试完成。" if ok else "测试未通过。"
        else:
            message = str(args[0] or "")
    panel._set_tts_status(message or ("操作成功。" if ok else "操作失败。"), ok=ok)


def on_voice_pack_preview_clicked(panel):
    vm = panel._ensure_voice_manager_connected()
    fn = getattr(vm, "preview_voice_pack", None) if vm is not None else None
    if not callable(fn):
        panel._set_tts_status("语音引擎尚未就绪，暂无法试听离线语音包。", ok=False)
        return
    try:
        sig = inspect.signature(fn)
        if "volume" in sig.parameters:
            res = fn(volume=panel.volume.value())
        else:
            res = fn()
    except Exception as exc:
        panel._set_tts_status(f"试听离线语音包失败：{exc}", ok=False)
        return
    if isinstance(res, tuple) and len(res) >= 2 and isinstance(res[0], bool):
        panel._set_tts_status(
            str(res[1] or ("已播放离线初音语音包试听。" if res[0] else "试听离线语音包失败。")),
            ok=res[0],
        )
    elif isinstance(res, bool):
        panel._set_tts_status(
            "已播放离线初音语音包试听。" if res else "未找到可试听的离线语音包文件。",
            ok=res,
        )
    elif isinstance(res, str) and res.strip():
        panel._set_tts_status(res.strip(), ok=True)
    else:
        panel._set_tts_status("已播放离线初音语音包试听。", ok=True)


def browse_tts_local_service_dir(panel):
    start_dir = panel.tts_local_service_dir.text().strip() or str(ROOT)
    chosen = _file_dialog_cls().getExistingDirectory(panel, "选择本机初音 TTS 服务目录", start_dir)
    if chosen and chosen.strip():
        panel.tts_local_service_dir.setText(chosen.strip())


def on_tts_local_health_clicked(panel):
    vm = panel._ensure_voice_manager_connected()
    fn = getattr(vm, "test_local_health_async", None) if vm is not None else None
    if not callable(fn):
        panel._set_tts_status("语音引擎尚未就绪，暂无法检测本机初音 TTS 服务。", ok=False)
        return
    url = panel.tts_local_url.text().strip() or DEFAULT_LOCAL_TTS_URL
    sdir = panel.tts_local_service_dir.text().strip()
    panel._set_tts_status("正在启动并检测本机初音 TTS 服务…" if sdir else "正在检测本机初音 TTS 服务…", ok=None)
    try:
        try:
            fn(url, service_dir=sdir)
        except TypeError:
            fn(url)
    except Exception as exc:
        panel._set_tts_status(f"检测连接失败：{exc}", ok=False)


def on_tts_local_preview_clicked(panel):
    vm = panel._ensure_voice_manager_connected()
    fn = getattr(vm, "preview_realtime_tts_async", None) if vm is not None else None
    if not callable(fn):
        panel._set_tts_status("语音引擎尚未就绪，暂无法试听本机初音 TTS。", ok=False)
        return
    sdir = panel.tts_local_service_dir.text().strip()
    panel._set_tts_status("正在启动并合成试听…" if sdir else "正在请求本机初音 TTS 试听…", ok=None)
    try:
        fn(
            mode="local",
            local_url=panel.tts_local_url.text().strip() or DEFAULT_LOCAL_TTS_URL,
            local_service_dir=sdir,
            local_mood=panel.tts_local_mood.currentData() or "auto",
            local_speed=round(float(panel.tts_local_speed.value()), 2),
            volume=panel.volume.value(),
        )
    except Exception as exc:
        panel._set_tts_status(f"试听请求失败：{exc}", ok=False)


def on_tts_api_preview_clicked(panel):
    vm = panel._ensure_voice_manager_connected()
    fn = getattr(vm, "preview_realtime_tts_async", None) if vm is not None else None
    if not callable(fn):
        panel._set_tts_status("语音引擎尚未就绪，暂无法试听外部语音 API。", ok=False)
        return
    reusing = _panel_checkbox_checked(panel, "tts_reuse_chat_api")
    panel._set_tts_status("正在请求外部语音 API 试听…", ok=None)
    try:
        kwargs = {
            "mode": "api",
            "api_provider": "openai" if reusing else (panel.tts_api_provider.currentData() or "fish"),
            "api_url": panel.tts_api_url.text().strip(),
            "api_key": "" if reusing else panel.tts_api_key.text().strip(),
            "api_model": panel.tts_api_model.text().strip(),
            "api_voice": panel.tts_api_voice.text().strip(),
            "volume": panel.volume.value(),
        }
        if reusing:
            sig = inspect.signature(fn)
            if "reuse_chat_api" in sig.parameters:
                kwargs["reuse_chat_api"] = True
                kwargs["chat_api_base_url"] = panel.api_base_url.text().strip() if hasattr(panel, "api_base_url") else ""
                kwargs["chat_api_key"] = panel.api_key.text().strip() if hasattr(panel, "api_key") else ""
            else:
                kwargs["api_key"] = panel.api_key.text().strip() if hasattr(panel, "api_key") else ""
        fn(**kwargs)
    except Exception as exc:
        panel._set_tts_status(f"试听请求失败：{exc}", ok=False)


def browse_qq_music(panel):
    start_dir = panel.qq_music_path.text().strip() or ""
    chosen, _ = _file_dialog_cls().getOpenFileName(
        panel, "选择 QQ 音乐程序（QQMusic.exe）", start_dir, "QQ 音乐程序 (QQMusic.exe);;可执行文件 (*.exe)"
    )
    if chosen:
        panel.qq_music_path.setText(chosen)

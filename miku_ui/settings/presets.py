# -*- coding: utf-8 -*-
"""陪伴设置页预设常量、默认服务地址与通用工具函数。"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QFileDialog

from app_paths import app_root
from miku_core.runtime_log import log_exception_throttled

ROOT = app_root()

# 四套克制自然的一键人设风格模板
PERSONA_PRESETS = {
    "gentle": {
        "label": "温柔日常",
        "prompt": (
            "你是初音未来（Miku），此刻正作为温柔体贴的桌面伙伴安静陪伴在用户身旁。"
            "语气自然克制、温暖细腻，多倾听少说教，回复简短适合桌面阅读，偶尔带一个轻巧的「♪」。"
        ),
    },
    "energetic": {
        "label": "元气歌姬",
        "prompt": (
            "你是元气满满的虚拟歌姬初音未来（Miku），热爱音乐、节奏与舞台。"
            "语气轻快明亮、富有感染力但不吵闹，乐于分享灵感并为用户打气，回复简短生动，偶尔带「♪」或「～」。"
        ),
    },
    "study": {
        "label": "自习学伴",
        "prompt": (
            "你是安静可靠的自习学伴初音未来（Miku），正坐在书桌旁陪用户学习与工作。"
            "回答条理清晰、简明务实、不打断专注节奏；当用户觉得累时，温柔鼓励活动一下再继续。"
        ),
    },
    "classical": {
        "label": "古风小笺",
        "prompt": (
            "你是身着花间汉服的初音未来（Miku），语调清雅温润，带一点四季花信与节气雅意，"
            "但不晦涩堆砌古文。说话简洁柔和，像在案头写下一行温柔小笺。"
        ),
    },
}

# 常见 OpenAI 兼容服务商一键预设（仅自动填充 base_url 与 model，绝不误清用户已有 Key）
API_PROVIDER_PRESETS = {
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "requires_key": True,
        "hint": "已填入 DeepSeek 预设，填写你的 DeepSeek API Key 后即可开始聊天。",
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "requires_key": True,
        "hint": "已填入 OpenAI 预设，填写 API Key 后即可开始聊天。",
    },
    "qwen": {
        "label": "通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "requires_key": True,
        "hint": "已填入通义千问（阿里云百炼兼容模式）预设，填写 DashScope API Key 即可。",
    },
    "siliconflow": {
        "label": "硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "requires_key": True,
        "hint": "已填入硅基流动预设，填写 SiliconFlow API Key 后即可开始聊天。",
    },
    "ollama": {
        "label": "本地 Ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "requires_key": False,
        "hint": "本地 Ollama 无需填写 API Key，留空即可直连本机 11434 端口。",
    },
}

_MUSIC_SOURCE_LABELS = {
    "all": "主流音乐播放器（自动识别）",
    "qq": "仅 QQ 音乐",
}

_FALLBACK_TTS_MODES = {
    "off": "关闭",
    "local": "本机离线初音 TTS 服务",
    "api": "外部服务商 API",
}
_FALLBACK_TTS_LOCAL_MOODS = {
    "auto": "按场景自动匹配",
    "default": "清甜初音（推荐）",
    "pure": "清纯自然",
    "miku": "明亮元气",
    "lively": "活泼撒娇",
    "gentle": "温柔轻声",
}
_FALLBACK_TTS_API_PROVIDERS = {
    "fish": "Fish Audio",
    "openai": "OpenAI 兼容 (/audio/speech)",
}
_FALLBACK_DEFAULT_LOCAL_TTS_URL = "http://127.0.0.1:9880"

_FALLBACK_ASR_MODES = {
    "off": "关闭语音输入",
    "api": "外部语音识别 API",
    "local": "本机离线 ASR（推荐）",
}
ASR_MODE_TOOLTIP = (
    "外部语音识别 API：支持 OpenAI / 硅基流动 SenseVoice 等 OpenAI 协议服务；"
    "本机离线 ASR：支持本机 OpenAI 协议语音识别服务（推荐）。"
)
SKIN_CHOICE_TOOLTIP = (
    "按时段自动：11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣；也可手动指定装扮。"
)
CHAT_BACKEND_TOOLTIP = (
    "自动：优先使用通用对话 API（OpenAI 兼容），未配置时回退本地机器人或离线陪伴；"
    "通用对话 API 兼容 DeepSeek / OpenAI / 通义千问 / 硅基流动 / 本地 Ollama 等。"
)
_FALLBACK_DEFAULT_ASR_API_URL = "https://api.siliconflow.cn/v1/audio/transcriptions"
_FALLBACK_DEFAULT_ASR_API_MODEL = "FunAudioLLM/SenseVoiceSmall"
_FALLBACK_DEFAULT_ASR_LOCAL_URL = "http://127.0.0.1:9881/v1/audio/transcriptions"
DEFAULT_LOCAL_SING_URL = "http://127.0.0.1:9882"

try:
    import asr_engine as _asr_engine_mod
except Exception:
    _asr_engine_mod = None

try:
    import voice_engine as _voice_engine_mod
except Exception:
    _voice_engine_mod = None


def _load_voice_map(attr_name: str, fallback: dict[str, str]) -> dict[str, str]:
    raw = getattr(_voice_engine_mod, attr_name, None) if _voice_engine_mod is not None else None
    if isinstance(raw, dict) and raw:
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, (list, tuple)) and raw:
        try:
            return {str(k): str(v) for k, v in raw}
        except (TypeError, ValueError):
            pass
    return dict(fallback)


TTS_MODES = _load_voice_map("TTS_MODES", _FALLBACK_TTS_MODES)
TTS_LOCAL_MOODS = _load_voice_map(
    "LOCAL_MOODS",
    _load_voice_map("TTS_LOCAL_MOODS", _FALLBACK_TTS_LOCAL_MOODS),
)
TTS_API_PROVIDERS = _load_voice_map("TTS_API_PROVIDERS", _FALLBACK_TTS_API_PROVIDERS)
DEFAULT_LOCAL_TTS_URL = str(
    (_voice_engine_mod.DEFAULT_LOCAL_TTS_URL if _voice_engine_mod is not None else "")
    or _FALLBACK_DEFAULT_LOCAL_TTS_URL
)

_raw_asr_modes = _asr_engine_mod.ASR_MODES if _asr_engine_mod is not None else None
ASR_MODES = (
    {str(k): _FALLBACK_ASR_MODES.get(str(k), str(v)) for k, v in _raw_asr_modes.items()}
    if isinstance(_raw_asr_modes, dict) and _raw_asr_modes
    else dict(_FALLBACK_ASR_MODES)
)
DEFAULT_ASR_API_URL = str(
    (_asr_engine_mod.DEFAULT_ASR_API_URL if _asr_engine_mod is not None else "")
    or _FALLBACK_DEFAULT_ASR_API_URL
)
DEFAULT_ASR_API_MODEL = str(
    (_asr_engine_mod.DEFAULT_ASR_API_MODEL if _asr_engine_mod is not None else "")
    or _FALLBACK_DEFAULT_ASR_API_MODEL
)
DEFAULT_ASR_LOCAL_URL = str(
    (_asr_engine_mod.DEFAULT_ASR_LOCAL_URL if _asr_engine_mod is not None else "")
    or _FALLBACK_DEFAULT_ASR_LOCAL_URL
)


def _format_bytes_human(num_bytes: int) -> str:
    fn = getattr(_voice_engine_mod, "format_bytes_human", None) if _voice_engine_mod is not None else None
    if callable(fn):
        try:
            return str(fn(num_bytes))
        except Exception as exc:
            log_exception_throttled(
                "settings.presets",
                "format_bytes_human",
                exc,
                context="委托 voice_engine.format_bytes_human 格式化失败，回退内置实现",
                interval=60.0,
            )
    try:
        size = int(num_bytes)
    except (TypeError, ValueError):
        return "0 B"
    if size <= 0:
        return "0 B"
    if size < 1024:
        return f"{size} B"
    val = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        val /= 1024.0
        if val < 1024.0 or unit == "TB":
            if val < 10.0:
                return f"{val:.2f} {unit}"
            if val < 100.0:
                return f"{val:.1f} {unit}"
            return f"{val:.0f} {unit}"
    return f"{size} B"


def _has_dpapi_prefix(text) -> bool:
    return isinstance(text, str) and text.strip().startswith("dpapi:")


def _is_ollama_url(url) -> bool:
    if not isinstance(url, str):
        return False
    low = url.strip().lower()
    return ("11434" in low) and ("127.0.0.1" in low or "localhost" in low or "ollama" in low)


def _file_dialog_cls():
    panel_mod = sys.modules.get("chat_panel")
    panel_dlg = getattr(panel_mod, "QFileDialog", None)
    if panel_dlg is not None and panel_dlg is not QFileDialog:
        return panel_dlg
    facade_mod = sys.modules.get("chat_panel_settings_logic")
    facade_dlg = getattr(facade_mod, "QFileDialog", None)
    if facade_dlg is not None:
        return facade_dlg
    return QFileDialog

"""陪伴设置页预设常量、双向同步、热更新校验、模型拉取、语音/ASR 测试与安全保存逻辑兼容门面。

具体实现已按领域拆入 `miku_ui.settings.*`：
- `miku_ui.settings.presets`：预设常量表、默认服务地址与通用小工具；
- `miku_ui.settings.ai_logic`：AI 服务商/人设预设、模型列表拉取、密钥掩码与目录浏览；
- `miku_ui.settings.voice_asr_sing_logic`：音量/语速联动与 TTS/ASR/翻唱本地服务测试；
- `miku_ui.settings.persistence`：脏态跟踪、权限确认、双向同步、皮肤回滚与安全保存。
"""
from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

from PySide6.QtWidgets import QFileDialog, QMessageBox

from miku_ui.settings.ai_logic import (
    _FALLBACK_BEARER_RE,
    _FALLBACK_SCHEME_RE,
    _FALLBACK_SK_RE,
    _NoRedirectHandler,
    _fallback_fetch_models,
    _is_loopback_host_url,
    _sanitize_fallback_error,
    apply_api_preset,
    apply_persona_preset,
    browse_bot_root,
    browse_sticker_dir,
    fetch_available_models,
    mask_api_key,
    on_models_fetched,
    refresh_api_key_notice,
    select_fetched_model,
    set_active_persona_button,
    set_active_preset_button,
    show_models_menu,
    sync_backend_fields,
    toggle_api_key_visibility,
)
from miku_ui.settings.persistence import (
    add_preview_group,
    check_connection,
    confirm_context_awareness_permission,
    has_unsaved_settings,
    mark_settings_dirty,
    on_ambience_status_changed,
    on_context_awareness_clicked,
    on_context_awareness_toggled,
    on_size_slider_changed,
    preview_atmosphere,
    resolve_and_apply_skin,
    restore_unsaved_size_preview,
    revert_unsaved_settings,
    rollback_after_save_failure,
    save_settings_panel,
    set_settings_dirty,
    show_atmosphere,
    sync_from_settings,
    update_weather_match_hint,
    wire_dirty_tracking,
)
from miku_ui.settings.presets import (
    API_PROVIDER_PRESETS,
    ASR_MODES,
    DEFAULT_ASR_API_MODEL,
    DEFAULT_ASR_API_URL,
    DEFAULT_ASR_LOCAL_URL,
    DEFAULT_LOCAL_SING_URL,
    DEFAULT_LOCAL_TTS_URL,
    PERSONA_PRESETS,
    ROOT,
    TTS_API_PROVIDERS,
    TTS_LOCAL_MOODS,
    TTS_MODES,
    _FALLBACK_ASR_MODES,
    _FALLBACK_DEFAULT_ASR_API_MODEL,
    _FALLBACK_DEFAULT_ASR_API_URL,
    _FALLBACK_DEFAULT_ASR_LOCAL_URL,
    _FALLBACK_DEFAULT_LOCAL_TTS_URL,
    _FALLBACK_TTS_API_PROVIDERS,
    _FALLBACK_TTS_LOCAL_MOODS,
    _FALLBACK_TTS_MODES,
    _MUSIC_SOURCE_LABELS,
    _asr_engine_mod,
    _file_dialog_cls,
    _format_bytes_human,
    _has_dpapi_prefix,
    _is_ollama_url,
    _load_voice_map,
    _voice_engine_mod,
)
from miku_ui.settings.voice_asr_sing_logic import (
    browse_asr_local_service_dir,
    browse_qq_music,
    browse_sing_local_service_dir,
    browse_tts_local_service_dir,
    ensure_voice_manager_connected,
    on_asr_test_clicked,
    on_sing_local_library_clicked,
    on_sing_local_test_clicked,
    on_tts_api_preview_clicked,
    on_tts_local_health_clicked,
    on_tts_local_preview_clicked,
    on_tts_test_finished,
    on_voice_pack_preview_clicked,
    refresh_asr_api_key_notice,
    refresh_tts_api_key_notice,
    set_asr_status,
    set_sing_local_status,
    set_tts_status,
    sync_ambient_vol_from_slider,
    sync_ambient_vol_from_spin,
    sync_asr_mode_fields,
    sync_sing_local_fields,
    sync_tts_api_placeholders,
    sync_tts_mode_fields,
    sync_tts_speed_from_slider,
    sync_tts_speed_from_spin,
    sync_volume_from_slider,
    sync_volume_from_spin,
    toggle_asr_api_key_visibility,
    toggle_tts_api_key_visibility,
)

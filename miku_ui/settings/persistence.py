# -*- coding: utf-8 -*-
"""陪伴设置页脏态跟踪、权限确认、双向同步、皮肤校验回滚与安全保存逻辑。"""
from __future__ import annotations

import copy
import sys

from PySide6.QtWidgets import QMessageBox

from behavior import behavior_settings
from cn_cities_geo import lookup_city
from hotkeys import parse_hotkey
from miku_ui.settings.presets import (
    API_PROVIDER_PRESETS,
    DEFAULT_ASR_API_MODEL,
    DEFAULT_ASR_API_URL,
    DEFAULT_ASR_LOCAL_URL,
    DEFAULT_LOCAL_SING_URL,
    DEFAULT_LOCAL_TTS_URL,
    PERSONA_PRESETS,
    ROOT,
    _has_dpapi_prefix,
)
from miku_ui.settings.voice_asr_sing_logic import (
    sync_asr_reuse_fields,
    sync_sing_local_fields,
    sync_tts_reuse_fields,
)
from pajama_skin import is_pajama_skin_available
from seasonal import location_input

FREQUENCY_PRESETS: tuple[tuple[str, tuple[int, int] | None], ...] = (
    ("常来陪我 · 8—15 分钟", (8, 15)),
    ("刚刚好 · 18—35 分钟", (18, 35)),
    ("安静一些 · 40—70 分钟", (40, 70)),
    ("极简少打扰 · 90—150 分钟", (90, 150)),
    ("自定义间隔", None),
)
CUSTOM_FREQUENCY_INDEX = 4
_AUTONOMY_PACE_KEYS: tuple[str, ...] = ("lively", "balanced", "calm", "still")


def _normalize_interval_bounds(raw_min, raw_max) -> tuple[int, int]:
    """将主动搭话间隔分钟数归一化至合法有序闭区间（1–180 / low–240）。"""
    try:
        low = int(raw_min)
    except (TypeError, ValueError):
        low = 18
    try:
        high = int(raw_max)
    except (TypeError, ValueError):
        high = 35
    low = max(1, min(180, low))
    high = max(low, min(240, high))
    return low, high


def frequency_index_for_intervals(interval_min: int, interval_max: int) -> int:
    """根据 (interval_min, interval_max) 精确回显频率预设索引（0..3），未命中则归入自定义（4）。"""
    pair = _normalize_interval_bounds(interval_min, interval_max)
    for idx, (_label, bounds) in enumerate(FREQUENCY_PRESETS):
        if bounds == pair:
            return idx
    return CUSTOM_FREQUENCY_INDEX


# ---- 尺寸预览、脏态跟踪与隐私权限确认 ----


def _parse_quiet_hours(raw) -> tuple[bool, int, int]:
    """解析 quiet_hours 配置为 (是否启用, 开始小时, 结束小时)，范围 0–23 并支持跨零点。"""
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        raw_start, raw_end = raw[0], raw[1]
        if not isinstance(raw_start, bool) and not isinstance(raw_end, bool):
            try:
                return True, max(0, min(23, int(raw_start))), max(0, min(23, int(raw_end)))
            except (TypeError, ValueError):
                pass
    return False, 0, 8


def _controller_pet(panel):
    return getattr(panel.controller, "pet", None)


def _controller_set_skin(panel):
    fn = getattr(panel.controller, "set_skin", None)
    return fn if callable(fn) else None


def _desk_prop_checks(panel) -> dict:
    return (panel.desk_prop_checks or {}) if hasattr(panel, "desk_prop_checks") else {}


def _resolve_msg_box_cls():
    """动态查找 chat_panel.QMessageBox，保障 patch.object(chat_panel, 'QMessageBox', ...) 穿透生效。"""
    panel_mod = sys.modules.get("chat_panel")
    panel_box = getattr(panel_mod, "QMessageBox", None)
    if panel_box is not None and panel_box is not QMessageBox:
        return panel_box
    facade_mod = sys.modules.get("chat_panel_settings_logic")
    return getattr(facade_mod, "QMessageBox", QMessageBox)


def on_size_slider_changed(panel, value: int):
    panel.size_value_label.setText(f"{value} px")
    if panel._syncing_settings:
        return
    pet = _controller_pet(panel)
    if pet is not None and hasattr(pet, "set_size") and callable(pet.set_size):
        pet.set_size(int(value))


def restore_unsaved_size_preview(panel):
    saved_size = int(panel.controller.store.settings.get("size", 270))
    pet = _controller_pet(panel)
    if pet is not None and hasattr(pet, "set_size") and callable(pet.set_size):
        cur_w = pet.width() if (hasattr(pet, "width") and callable(pet.width)) else saved_size
        if cur_w != saved_size:
            pet.set_size(saved_size)


def wire_dirty_tracking(panel):
    sliders_and_spins = (
        panel.size, panel.volume, panel.volume_slider,
        panel.tts_local_speed, panel.tts_local_speed_slider,
        panel.focus_ambient_volume, panel.focus_ambient_volume_slider,
        panel.break_time, panel.focus_minutes, panel.short_break_minutes, panel.long_break_minutes,
    )
    for widget in sliders_and_spins:
        widget.valueChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "tts_event_api_daily_limit"):
        panel.tts_event_api_daily_limit.valueChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "quiet_start_spin") and panel.quiet_start_spin is not None:
        panel.quiet_start_spin.valueChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "quiet_end_spin") and panel.quiet_end_spin is not None:
        panel.quiet_end_spin.valueChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "interval_min_spin") and panel.interval_min_spin is not None:
        panel.interval_min_spin.valueChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "interval_max_spin") and panel.interval_max_spin is not None:
        panel.interval_max_spin.valueChanged.connect(panel._mark_settings_dirty)

    combos = (
        panel.skin_choice, panel.chat_backend, panel.music_source,
        panel.focus_ambient, panel.startup_greeting, panel.frequency,
        panel.tts_mode, panel.tts_local_mood, panel.tts_api_provider,
        panel.asr_mode,
    )
    for widget in combos:
        widget.currentIndexChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "pajama_sleep_style"):
        panel.pajama_sleep_style.currentIndexChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "autonomy_pace") and panel.autonomy_pace is not None:
        panel.autonomy_pace.currentIndexChanged.connect(panel._mark_settings_dirty)

    checks = (
        panel.daylight_lighting,
        panel.roam, panel.gaze_follow, panel.idle_gestures,
        panel.window_sitting, panel.system_sensors,
        panel.fullscreen, panel.fullscreen_same_monitor,
        panel.focus_typing_companion,
        panel.seasonal, panel.festivals, panel.local_weather,
        panel.api_stream, panel.voice, panel.voice_pack_enabled,
        panel.sing_local_enabled,
        panel.music_beat_reactive,
        panel.ambient_keep_in_fullscreen, panel.ui_sfx,
        panel.proactive, panel.quiet,
    )
    for widget in checks:
        widget.toggled.connect(panel._mark_settings_dirty)
    for opt_check_name in (
        "sing_stage_fx",
        "fullscreen_other_monitor_quiet",
        "focus_agenda_silent",
        "music_browser_smtc",
        "meeting_dnd_include_im",
        "memory_embedding_enabled",
        "tts_reuse_chat_api",
        "tts_event_dynamic_local",
        "tts_event_dynamic_api",
        "asr_reuse_chat_api",
        "proactive_chat",
        "proactive_return",
    ):
        opt_w = getattr(panel, opt_check_name, None)
        if opt_w is not None:
            opt_w.toggled.connect(panel._mark_settings_dirty)
    for prop_cb in _desk_prop_checks(panel).values():
        prop_cb.toggled.connect(panel._mark_settings_dirty)
    panel.context_awareness.toggled.connect(panel._on_context_awareness_toggled)
    if hasattr(panel, "meeting_auto_dnd"):
        panel.meeting_auto_dnd.toggled.connect(lambda checked=False, p=panel: on_meeting_auto_dnd_toggled(p, checked))

    edits = (
        panel.weather_place, panel.api_base_url, panel.api_key, panel.api_model,
        panel.sticker_dir, panel.bot_path, panel.qq_music_path, panel.qq_playlist_name,
        panel.chat_hotkey, panel.work_hotkey, panel.ptt_hotkey,
        panel.tts_local_url, panel.tts_local_service_dir, panel.tts_api_url, panel.tts_api_key,
        panel.tts_api_model, panel.tts_api_voice,
        panel.asr_api_url, panel.asr_api_key, panel.asr_api_model,
        panel.asr_local_url, panel.asr_local_service_dir,
        panel.sing_local_url, panel.sing_local_service_dir,
    )
    for widget in edits:
        widget.textChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "memory_embedding_model"):
        panel.memory_embedding_model.textChanged.connect(panel._mark_settings_dirty)
    if hasattr(panel, "user_address_name"):
        panel.user_address_name.textChanged.connect(panel._mark_settings_dirty)
    panel.api_system_prompt.textChanged.connect(panel._mark_settings_dirty)


def _resolve_msg_box_enums(msg_box_cls):
    """兼容真实 QMessageBox 全限定枚举与单测 stub 类属性。"""
    if msg_box_cls is QMessageBox:
        return (
            QMessageBox.Icon.Information,
            QMessageBox.ButtonRole.AcceptRole,
            QMessageBox.ButtonRole.RejectRole,
        )
    return (
        getattr(msg_box_cls, "Information", QMessageBox.Icon.Information),
        getattr(msg_box_cls, "AcceptRole", QMessageBox.ButtonRole.AcceptRole),
        getattr(msg_box_cls, "RejectRole", QMessageBox.ButtonRole.RejectRole),
    )


def confirm_context_awareness_permission(panel) -> bool:
    """弹出「场景知觉」权限与隐私说明确认框，确认开启返回 True，取消返回 False。"""
    handler = getattr(panel, "_context_awareness_confirm_callback", None)
    if callable(handler):
        return bool(handler())
    from context_awareness import (
        CONTEXT_AWARENESS_CONSENT_TEXT,
        CONTEXT_AWARENESS_CONSENT_TITLE,
    )
    msg_box_cls = _resolve_msg_box_cls()
    icon_info, accept_role, reject_role = _resolve_msg_box_enums(msg_box_cls)
    box = msg_box_cls(panel)
    box.setIcon(icon_info)
    box.setWindowTitle(CONTEXT_AWARENESS_CONSENT_TITLE)
    box.setText(CONTEXT_AWARENESS_CONSENT_TEXT)
    confirm_btn = box.addButton("确认开启", accept_role)
    cancel_btn = box.addButton("取消", reject_role)
    box.setDefaultButton(cancel_btn)
    box.exec()
    return box.clickedButton() is confirm_btn


def on_context_awareness_toggled(panel, _checked: bool):
    if panel._syncing_settings:
        return
    panel._pre_context_dirty = panel._settings_dirty
    panel._mark_settings_dirty()


def on_context_awareness_clicked(panel, checked: bool):
    if panel._syncing_settings:
        return
    if not checked:
        panel._context_awareness_confirmed = False
        panel._mark_settings_dirty()
        return
    if panel._context_awareness_confirmed:
        return
    approved = False
    try:
        approved = bool(panel._confirm_context_awareness_permission())
    except Exception:
        approved = False
    if not approved:
        panel.context_awareness.blockSignals(True)
        panel.context_awareness.setChecked(False)
        panel.context_awareness.blockSignals(False)
        panel._context_awareness_confirmed = False
        if not panel._pre_context_dirty:
            panel._set_settings_dirty(False)
        return
    panel._context_awareness_confirmed = True
    panel._mark_settings_dirty()


def sync_memory_embedding_fields(panel, *_):
    """手账语义向量模型输入框仅在勾选开启后展开，默认折叠占 0px。"""
    if hasattr(panel, "memory_embedding_box") and hasattr(panel, "memory_embedding_enabled"):
        panel.memory_embedding_box.setVisible(bool(panel.memory_embedding_enabled.isChecked()))


def confirm_meeting_dnd_permission(panel) -> bool:
    """首次开启「会议 / 录屏自动免打扰」时弹出隐私说明确认框。"""
    handler = getattr(panel, "_meeting_dnd_confirm_callback", None)
    if callable(handler):
        return bool(handler())
    from miku_core.meeting_dnd import MEETING_DND_CONSENT_TEXT, MEETING_DND_CONSENT_TITLE

    msg_box_cls = _resolve_msg_box_cls()
    icon_info, accept_role, reject_role = _resolve_msg_box_enums(msg_box_cls)
    box = msg_box_cls(panel)
    box.setIcon(icon_info)
    box.setWindowTitle(MEETING_DND_CONSENT_TITLE)
    box.setText(MEETING_DND_CONSENT_TEXT)
    confirm_btn = box.addButton("确认开启", accept_role)
    cancel_btn = box.addButton("取消", reject_role)
    box.setDefaultButton(cancel_btn)
    box.exec()
    return box.clickedButton() is confirm_btn


def on_meeting_auto_dnd_toggled(panel, _checked: bool):
    if panel._syncing_settings:
        return
    panel._pre_meeting_dnd_dirty = panel._settings_dirty
    panel._mark_settings_dirty()


def on_meeting_auto_dnd_clicked(panel, checked: bool):
    if panel._syncing_settings:
        return
    if not checked:
        panel._meeting_auto_dnd_confirmed = False
        panel._mark_settings_dirty()
        return
    if panel._meeting_auto_dnd_confirmed:
        return
    approved = False
    try:
        approved = bool(confirm_meeting_dnd_permission(panel))
    except Exception:
        approved = False
    if not approved:
        panel.meeting_auto_dnd.blockSignals(True)
        panel.meeting_auto_dnd.setChecked(False)
        panel.meeting_auto_dnd.blockSignals(False)
        if hasattr(panel, "meeting_dnd_include_im"):
            panel.meeting_dnd_include_im.setEnabled(False)
        panel._meeting_auto_dnd_confirmed = False
        if not panel._pre_meeting_dnd_dirty:
            panel._set_settings_dirty(False)
        return
    panel._meeting_auto_dnd_confirmed = True
    panel._mark_settings_dirty()


def mark_settings_dirty(panel, *_):
    if panel._syncing_settings:
        return
    panel._set_settings_dirty(True)


def set_settings_dirty(panel, dirty: bool):
    panel._settings_dirty = bool(dirty)
    if hasattr(panel, "save_button"):
        panel.save_button.setText("保存设置 •" if panel._settings_dirty else "保存设置")
    if hasattr(panel, "unsaved_banner"):
        panel.unsaved_banner.setVisible(panel._settings_dirty)


def has_unsaved_settings(panel) -> bool:
    """返回设置页是否存在尚未保存的更改。"""
    return bool(panel._settings_dirty)


def revert_unsaved_settings(panel):
    """放弃未保存的更改，从 store.settings 还原所有控件并恢复桌宠尺寸预览。"""
    panel.sync_from_settings()
    panel._restore_unsaved_size_preview()
    panel.status.setText("已还原未保存的设置更改。")


# ---- 天气状态提示与氛围预览 ----


def on_ambience_status_changed(panel, text: str):
    if hasattr(panel, "weather_info"):
        panel.weather_info.setText(text)
    if hasattr(panel, "weather_place"):
        panel._update_weather_match_hint(panel.weather_place.text())


def update_weather_match_hint(panel, text: str = ""):
    if not hasattr(panel, "weather_offline_hint"):
        return
    cleaned = (text or "").strip()
    if not cleaned:
        panel.weather_offline_hint.setStyleSheet("color: #7a918b; font-size: 12px;")
        panel.weather_offline_hint.setText("支持本地瞬时匹配中国省市区县，留空或填「纬度, 经度」均可。")
        return
    hit = lookup_city(cleaned)
    if hit is not None:
        lat, lon, canonical = hit
        panel.weather_offline_hint.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        panel.weather_offline_hint.setText(f"✓ 本地瞬时匹配：{canonical}（{lat:.2f}, {lon:.2f}）")
        return
    amb = getattr(panel.controller, "ambience", None)
    if (
        amb is not None
        and str(getattr(amb, "place", "") or "").strip() == cleaned
        and getattr(amb, "point", None) is not None
    ):
        panel.weather_offline_hint.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        panel.weather_offline_hint.setText("✓ 已在线精准定位该区县坐标（当前天气已生效）")
        return
    panel.weather_offline_hint.setStyleSheet("color: #7a918b; font-size: 12px;")
    panel.weather_offline_hint.setText("不在内置常用市表内，启用天气后将自动在线精准定位该区县。")


def add_preview_group(panel, label):
    panel.weather_choice.addItem(label)
    item = panel.weather_choice.model().item(panel.weather_choice.count() - 1)
    item.setEnabled(False)
    font = item.font()
    font.setBold(True)
    item.setFont(font)


def preview_atmosphere(panel):
    panel.show_atmosphere(panel.weather_choice)


def show_atmosphere(panel, choice):
    if panel.season_demo is None:
        from seasonal_preview import SeasonPreview
        panel.season_demo = SeasonPreview(ROOT / "assets", panel)
    panel.season_demo.present(choice.currentData(), choice.currentText())


# ---- 双向同步、皮肤校验、回滚与安全保存 ----


def sync_from_settings(panel):
    """将当前 store.settings 完整同步回设置面板全部控件（首次向导保存或写盘失败回滚时调用）。"""
    settings = panel.controller.store.settings
    panel._syncing_settings = True
    try:
        panel.size.setValue(max(160, min(440, int(settings.get("size", 270)))))
        skin_idx = panel.skin_choice.findData(settings.get("skin", "auto"))
        if skin_idx >= 0:
            panel.skin_choice.setCurrentIndex(skin_idx)
        if hasattr(panel, "pajama_sleep_style"):
            ps_idx = panel.pajama_sleep_style.findData(settings.get("pajama_sleep_style", "q_nap"))
            if ps_idx >= 0:
                panel.pajama_sleep_style.setCurrentIndex(ps_idx)
        if hasattr(panel, "daylight_lighting"):
            panel.daylight_lighting.setChecked(bool(settings.get("daylight_lighting", True)))
        if hasattr(panel, "sing_stage_fx"):
            panel.sing_stage_fx.setChecked(bool(settings.get("sing_stage_fx", True)))
        panel.roam.setChecked(bool(settings.get("roam", True)))
        panel.gaze_follow.setChecked(bool(settings.get("gaze_follow", True)))
        panel.idle_gestures.setChecked(bool(settings.get("idle_gestures", True)))
        panel.window_sitting.setChecked(bool(settings.get("window_sitting", True)))
        panel.system_sensors.setChecked(bool(settings.get("system_sensors", True)))
        panel.fullscreen.setChecked(bool(settings.get("respect_fullscreen", True)))
        panel.fullscreen_same_monitor.setChecked(bool(settings.get("fullscreen_same_monitor", True)))
        panel.fullscreen_same_monitor.setEnabled(panel.fullscreen.isChecked())
        if hasattr(panel, "fullscreen_other_monitor_quiet"):
            panel.fullscreen_other_monitor_quiet.setChecked(
                bool(settings.get("fullscreen_other_monitor_quiet", True))
            )
            panel.fullscreen_other_monitor_quiet.setEnabled(panel.fullscreen.isChecked())
        if hasattr(panel, "focus_agenda_silent"):
            panel.focus_agenda_silent.setChecked(bool(settings.get("focus_agenda_silent", True)))
        panel.context_awareness.blockSignals(True)
        panel.context_awareness.setChecked(bool(settings.get("context_awareness", False)))
        panel.context_awareness.blockSignals(False)
        panel._context_awareness_confirmed = panel.context_awareness.isChecked()
        panel.focus_typing_companion.setChecked(bool(settings.get("focus_typing_companion", True)))
        if hasattr(panel, "meeting_auto_dnd"):
            panel.meeting_auto_dnd.blockSignals(True)
            panel.meeting_auto_dnd.setChecked(bool(settings.get("meeting_auto_dnd", False)))
            panel.meeting_auto_dnd.blockSignals(False)
            panel._meeting_auto_dnd_confirmed = panel.meeting_auto_dnd.isChecked()
        if hasattr(panel, "meeting_dnd_include_im"):
            panel.meeting_dnd_include_im.setChecked(bool(settings.get("meeting_dnd_include_im", True)))
            if hasattr(panel, "meeting_auto_dnd"):
                panel.meeting_dnd_include_im.setEnabled(panel.meeting_auto_dnd.isChecked())
        panel.seasonal.setChecked(bool(settings.get("seasonal", True)))
        panel.festivals.setChecked(bool(settings.get("festivals", True)))
        panel.local_weather.setChecked(bool(settings.get("local_weather", False)))
        panel.weather_place.setText(str(settings.get("weather_place", "") or ""))
        panel.weather_place.setEnabled(panel.local_weather.isChecked())

        cb_idx = panel.chat_backend.findData(settings.get("chat_backend", "auto"))
        if cb_idx >= 0:
            panel.chat_backend.setCurrentIndex(cb_idx)
        api_url = str(settings.get("api_base_url", "") or "")
        panel.api_base_url.setText(api_url)
        matched_preset = next(
            (k for k, spec in API_PROVIDER_PRESETS.items() if spec["base_url"] == api_url),
            "",
        )
        panel._active_api_preset = matched_preset
        panel._set_active_preset_button(matched_preset)
        panel.api_key.setText(str(settings.get("api_key", "") or ""))
        panel.api_model.setText(str(settings.get("api_model", "") or ""))
        panel.api_stream.setChecked(bool(settings.get("api_stream", True)))
        prompt_text = str(settings.get("api_system_prompt", "") or "")
        panel.api_system_prompt.setText(prompt_text)
        if hasattr(panel, "user_address_name"):
            panel.user_address_name.setText(str(settings.get("user_address_name", "你") or "你"))
        matched_persona = next(
            (k for k, spec in PERSONA_PRESETS.items() if spec["prompt"] == prompt_text.strip()),
            "",
        )
        panel._active_persona_preset = matched_persona
        panel._set_active_persona_button(matched_persona)
        panel.sticker_dir.setText(str(settings.get("sticker_dir", "") or ""))
        panel.bot_path.setText(str(settings.get("bot_root", "") or ""))
        if hasattr(panel, "memory_embedding_enabled"):
            panel.memory_embedding_enabled.setChecked(bool(settings.get("memory_embedding_enabled", False)))
        if hasattr(panel, "memory_embedding_model"):
            panel.memory_embedding_model.setText(str(settings.get("memory_embedding_model", "") or ""))

        ms_idx = panel.music_source.findData(settings.get("music_source", "all"))
        if ms_idx >= 0:
            panel.music_source.setCurrentIndex(ms_idx)
        panel.qq_music_path.setText(str(settings.get("qq_music_path", "") or ""))
        panel.qq_playlist_name.setText(str(settings.get("qq_playlist_name", "Miku") or "Miku"))
        panel.music_beat_reactive.setChecked(bool(settings.get("music_beat_reactive", True)))
        if hasattr(panel, "music_browser_smtc"):
            panel.music_browser_smtc.setChecked(bool(settings.get("music_browser_smtc", False)))
        panel.voice.setChecked(bool(settings.get("voice", False)))
        vol = max(0, min(100, int(settings.get("volume", 65))))
        panel.volume.setValue(vol)
        panel.volume_slider.setValue(vol)
        amb_idx = panel.focus_ambient.findData(settings.get("focus_ambient", "off"))
        if amb_idx >= 0:
            panel.focus_ambient.setCurrentIndex(amb_idx)
        amb_vol = max(0, min(100, int(settings.get("focus_ambient_volume", 35))))
        panel.focus_ambient_volume.setValue(amb_vol)
        panel.focus_ambient_volume_slider.setValue(amb_vol)
        panel.ambient_keep_in_fullscreen.setChecked(bool(settings.get("ambient_keep_in_fullscreen", True)))
        panel.ui_sfx.setChecked(bool(settings.get("ui_sfx", True)))

        panel.proactive.setChecked(bool(settings.get("proactive", True)))
        if hasattr(panel, "proactive_chat") and panel.proactive_chat is not None:
            panel.proactive_chat.setChecked(bool(settings.get("proactive_chat", True)))
        if hasattr(panel, "proactive_return") and panel.proactive_return is not None:
            panel.proactive_return.setChecked(bool(settings.get("proactive_return", True)))
        quiet_enabled, quiet_start, quiet_end = _parse_quiet_hours(settings.get("quiet_hours"))
        panel.quiet.setChecked(quiet_enabled)
        if hasattr(panel, "quiet_start_spin"):
            if quiet_enabled:
                panel.quiet_start_spin.setValue(quiet_start)
            panel.quiet_start_spin.setEnabled(quiet_enabled)
        if hasattr(panel, "quiet_end_spin"):
            if quiet_enabled:
                panel.quiet_end_spin.setValue(quiet_end)
            panel.quiet_end_spin.setEnabled(quiet_enabled)
        sg_idx = panel.startup_greeting.findData(settings.get("startup_greeting", "natural"))
        if sg_idx >= 0:
            panel.startup_greeting.setCurrentIndex(sg_idx)
        if hasattr(panel, "autonomy_pace") and panel.autonomy_pace is not None:
            pace_val = str(settings.get("autonomy_pace", "balanced") or "balanced").strip().lower()
            pace_idx = panel.autonomy_pace.findData(pace_val)
            if pace_idx < 0:
                pace_idx = panel.autonomy_pace.findData("balanced")
            if pace_idx >= 0:
                panel.autonomy_pace.setCurrentIndex(pace_idx)
        low, high = _normalize_interval_bounds(settings.get("interval_min", 18), settings.get("interval_max", 35))
        if hasattr(panel, "interval_min_spin") and panel.interval_min_spin is not None:
            panel.interval_min_spin.blockSignals(True)
            panel.interval_min_spin.setValue(low)
            panel.interval_min_spin.blockSignals(False)
        if hasattr(panel, "interval_max_spin") and panel.interval_max_spin is not None:
            panel.interval_max_spin.blockSignals(True)
            panel.interval_max_spin.setValue(high)
            panel.interval_max_spin.blockSignals(False)
        panel.frequency.setCurrentIndex(frequency_index_for_intervals(low, high))
        sync_rhythm_fn = getattr(panel, "_sync_proactive_rhythm_controls", None)
        if callable(sync_rhythm_fn):
            sync_rhythm_fn()
        panel.break_time.setValue(max(0, min(180, int(settings.get("break_after_minutes", 50)))))
        panel.focus_minutes.setValue(max(1, min(240, int(settings.get("focus_minutes", 25)))))
        panel.short_break_minutes.setValue(max(1, min(240, int(settings.get("short_break_minutes", 5)))))
        panel.long_break_minutes.setValue(max(1, min(240, int(settings.get("long_break_minutes", 15)))))
        hidden_props = set(settings.get("focus_desk_props_hidden") or ())
        for p_key, prop_cb in _desk_prop_checks(panel).items():
            prop_cb.setChecked(p_key not in hidden_props)
        panel.chat_hotkey.setText(str(settings.get("chat_hotkey", "Ctrl+Alt+M") or ""))
        panel.work_hotkey.setText(str(settings.get("work_hotkey", "Ctrl+Alt+P") or ""))
        panel.ptt_hotkey.setText(str(settings.get("ptt_hotkey", "Alt+V") or ""))

        panel.voice_pack_enabled.setChecked(bool(settings.get("voice_pack_enabled", True)))
        tts_mode_idx = panel.tts_mode.findData(settings.get("tts_mode", "off"))
        panel.tts_mode.setCurrentIndex(max(0, tts_mode_idx))
        panel.tts_local_url.setText(str(settings.get("tts_local_url", DEFAULT_LOCAL_TTS_URL) or DEFAULT_LOCAL_TTS_URL))
        panel.tts_local_service_dir.setText(str(settings.get("tts_local_service_dir", "") or ""))
        mood_idx = panel.tts_local_mood.findData(settings.get("tts_local_mood", "auto"))
        panel.tts_local_mood.setCurrentIndex(max(0, mood_idx))
        try:
            tts_speed = float(settings.get("tts_local_speed", 0.98))
        except (TypeError, ValueError):
            tts_speed = 0.98
        tts_speed = max(0.65, min(1.35, round(tts_speed, 2)))
        panel.tts_local_speed.setValue(tts_speed)
        panel.tts_local_speed_slider.setValue(int(round(tts_speed * 100)))
        prov_idx = panel.tts_api_provider.findData(settings.get("tts_api_provider", "fish"))
        panel.tts_api_provider.setCurrentIndex(max(0, prov_idx))
        panel.tts_api_url.setText(str(settings.get("tts_api_url", "") or ""))
        panel.tts_api_key.setText(str(settings.get("tts_api_key", "") or ""))
        panel.tts_api_model.setText(str(settings.get("tts_api_model", "") or ""))
        panel.tts_api_voice.setText(str(settings.get("tts_api_voice", "") or ""))
        if hasattr(panel, "tts_reuse_chat_api"):
            panel.tts_reuse_chat_api.blockSignals(True)
            panel.tts_reuse_chat_api.setChecked(bool(settings.get("tts_reuse_chat_api", False)))
            panel.tts_reuse_chat_api.blockSignals(False)
        if hasattr(panel, "tts_event_dynamic_local"):
            panel.tts_event_dynamic_local.setChecked(bool(settings.get("tts_event_dynamic_local", True)))
        if hasattr(panel, "tts_event_dynamic_api"):
            panel.tts_event_dynamic_api.setChecked(bool(settings.get("tts_event_dynamic_api", False)))
        if hasattr(panel, "tts_event_api_daily_limit"):
            panel.tts_event_api_daily_limit.setValue(
                max(0, min(500, int(settings.get("tts_event_api_daily_limit", 30))))
            )
            if hasattr(panel, "tts_event_dynamic_api"):
                panel.tts_event_api_daily_limit.setEnabled(panel.tts_event_dynamic_api.isChecked())

        asr_mode_idx = panel.asr_mode.findData(settings.get("asr_mode", "off"))
        panel.asr_mode.setCurrentIndex(max(0, asr_mode_idx))
        panel.asr_api_url.setText(str(settings.get("asr_api_url", DEFAULT_ASR_API_URL) or DEFAULT_ASR_API_URL))
        panel.asr_api_key.setText(str(settings.get("asr_api_key", "") or ""))
        panel.asr_api_model.setText(str(settings.get("asr_api_model", DEFAULT_ASR_API_MODEL) or DEFAULT_ASR_API_MODEL))
        if hasattr(panel, "asr_reuse_chat_api"):
            panel.asr_reuse_chat_api.blockSignals(True)
            panel.asr_reuse_chat_api.setChecked(bool(settings.get("asr_reuse_chat_api", False)))
            panel.asr_reuse_chat_api.blockSignals(False)
        panel.asr_local_url.setText(str(settings.get("asr_local_url", DEFAULT_ASR_LOCAL_URL) or DEFAULT_ASR_LOCAL_URL))
        panel.asr_local_service_dir.setText(str(settings.get("asr_local_service_dir", "") or ""))

        if hasattr(panel, "sing_local_enabled"):
            panel.sing_local_enabled.setChecked(bool(settings.get("sing_local_enabled", False)))
        if hasattr(panel, "sing_local_url"):
            panel.sing_local_url.setText(str(settings.get("sing_local_url", DEFAULT_LOCAL_SING_URL) or DEFAULT_LOCAL_SING_URL))
        if hasattr(panel, "sing_local_service_dir"):
            panel.sing_local_service_dir.setText(str(settings.get("sing_local_service_dir", "") or ""))

        panel._sync_backend_fields()
        panel._refresh_api_key_notice()
        panel._sync_tts_mode_fields()
        panel._sync_tts_api_placeholders()
        sync_tts_reuse_fields(panel)
        panel._refresh_tts_api_key_notice()
        panel._sync_asr_mode_fields()
        sync_asr_reuse_fields(panel)
        panel._refresh_asr_api_key_notice()
        sync_sing_local_fields(panel)
        sync_memory_embedding_fields(panel)
        if (
            hasattr(panel, "set_settings_section_expanded")
            and callable(panel.set_settings_section_expanded)
            and (
                bool(settings.get("sing_local_enabled", False))
                or bool(settings.get("voice", False))
            )
        ):
            panel.set_settings_section_expanded("tab4_advanced", True)
        if hasattr(panel, "simple_settings_view") and panel.simple_settings_view is not None:
            panel.simple_settings_view.sync_from_panel()
    finally:
        panel._syncing_settings = False
    panel._set_settings_dirty(False)


def resolve_and_apply_skin(panel, requested_skin: str, settings: dict) -> str | None:
    """先校验并热切换皮肤，把最终生效的皮肤值写回 settings['skin']，返回回退告警或 None。"""
    set_skin_fn = _controller_set_skin(panel)
    fallback_warning = None
    if set_skin_fn is not None:
        try:
            actual = set_skin_fn(requested_skin, save=False, announce=False)
        except TypeError:
            actual = set_skin_fn(requested_skin, save=False)
        if requested_skin == "pajama":
            fell_back = (isinstance(actual, str) and actual != "pajama") or settings.get("skin") != "pajama"
            if fell_back:
                settings["skin"] = "kimono"
                fallback_warning = "未找到居家睡衣皮肤素材，已自动回退为花间汉服"
    elif requested_skin == "pajama" and not is_pajama_skin_available(ROOT / "assets"):
        settings["skin"] = "kimono"
        fallback_warning = "未找到居家睡衣皮肤素材，已自动回退为花间汉服"

    if fallback_warning:
        idx = panel.skin_choice.findData("kimono")
        if idx >= 0 and panel.skin_choice.currentIndex() != idx:
            panel.skin_choice.setCurrentIndex(idx)
    return fallback_warning


def rollback_after_save_failure(panel, prev_settings: dict, prev_skin_pref: str, prev_pet_skin: str | None):
    """落盘失败时完整回滚内存配置、桌宠皮肤与面板控件，杜绝内存/磁盘/UI 状态撕裂。"""
    settings = panel.controller.store.settings
    settings.clear()
    settings.update(prev_settings)
    set_skin_fn = _controller_set_skin(panel)
    if set_skin_fn is not None:
        try:
            set_skin_fn(prev_skin_pref, save=False, announce=False)
        except TypeError:
            set_skin_fn(prev_skin_pref, save=False)
    pet = _controller_pet(panel)
    if (
        prev_pet_skin
        and pet is not None
        and getattr(pet, "skin_key", None) != prev_pet_skin
        and hasattr(pet, "set_skin")
        and callable(pet.set_skin)
    ):
        pet.set_skin(prev_pet_skin)
    # 确保恢复后的皮肤偏好与快照一致
    settings["skin"] = prev_skin_pref
    panel._restore_unsaved_size_preview()
    panel.sync_from_settings()


def save_settings_panel(panel, *, refresh_connection=True):
    settings = panel.controller.store.settings
    freq_idx = panel.frequency.currentIndex()
    preset_bounds = FREQUENCY_PRESETS[freq_idx][1] if 0 <= freq_idx < len(FREQUENCY_PRESETS) else None
    if preset_bounds is not None:
        low, high = preset_bounds
    elif (
        hasattr(panel, "interval_min_spin")
        and panel.interval_min_spin is not None
        and hasattr(panel, "interval_max_spin")
        and panel.interval_max_spin is not None
    ):
        low = max(1, min(180, int(panel.interval_min_spin.value())))
        high = max(low, min(240, int(panel.interval_max_spin.value())))
    else:
        low, high = _normalize_interval_bounds(settings.get("interval_min", 18), settings.get("interval_max", 35))
    new_path = panel.bot_path.text().strip()
    place = panel.weather_place.text().strip()
    if panel.local_weather.isChecked():
        try:
            location_input(place)
        except ValueError as exc:
            panel.weather_info.setText(str(exc))
            panel.status.setText(str(exc))
            panel.settings_tabs.setCurrentIndex(0)
            panel.weather_place.setFocus()
            return False
    chat_hk = panel.chat_hotkey.text().strip()
    work_hk = panel.work_hotkey.text().strip()
    ptt_hk = panel.ptt_hotkey.text().strip()
    try:
        parsed_chat = parse_hotkey(chat_hk)
        parsed_work = parse_hotkey(work_hk)
        parsed_ptt = parse_hotkey(ptt_hk)
    except ValueError as exc:
        panel.hotkey_info.setStyleSheet("color: #a24342; font-size: 12px;")
        panel.hotkey_info.setText(str(exc))
        panel.status.setText(str(exc))
        panel.settings_tabs.setCurrentIndex(3)
        return False
    parsed_pairs = (
        ("聊天快捷键", parsed_chat),
        ("穿透模式快捷键", parsed_work),
        ("按住说话快捷键", parsed_ptt),
    )
    for i in range(len(parsed_pairs)):
        for j in range(i + 1, len(parsed_pairs)):
            n1, p1 = parsed_pairs[i]
            n2, p2 = parsed_pairs[j]
            if p1 is not None and p2 is not None and p1[:2] == p2[:2]:
                msg = f"{n1}与{n2}不能相同。"
                panel.hotkey_info.setStyleSheet("color: #a24342; font-size: 12px;")
                panel.hotkey_info.setText(msg)
                panel.status.setText(msg)
                panel.settings_tabs.setCurrentIndex(3)
                return False
    chat_hk = parsed_chat[2] if parsed_chat is not None else ""
    work_hk = parsed_work[2] if parsed_work is not None else ""
    ptt_hk = parsed_ptt[2] if parsed_ptt is not None else ""
    panel.chat_hotkey.setText(chat_hk)
    panel.work_hotkey.setText(work_hk)
    panel.ptt_hotkey.setText(ptt_hk)

    new_backend = panel.chat_backend.currentData() or "auto"
    new_api_url = panel.api_base_url.text().strip()
    new_api_key = panel.api_key.text().strip()
    new_api_model = panel.api_model.text().strip()
    new_api_prompt = panel.api_system_prompt.text().strip()
    new_api_stream = panel.api_stream.isChecked()
    new_music_source = panel.music_source.currentData() or "all"
    new_qq_path = panel.qq_music_path.text().strip()
    new_qq_playlist = panel.qq_playlist_name.text().strip() or "Miku"
    new_music_beat_reactive = panel.music_beat_reactive.isChecked()
    new_music_browser_smtc = (
        bool(panel.music_browser_smtc.isChecked())
        if hasattr(panel, "music_browser_smtc")
        else bool(settings.get("music_browser_smtc", False))
    )
    new_fullscreen_other_monitor_quiet = (
        bool(panel.fullscreen_other_monitor_quiet.isChecked())
        if hasattr(panel, "fullscreen_other_monitor_quiet")
        else bool(settings.get("fullscreen_other_monitor_quiet", True))
    )
    new_focus_agenda_silent = (
        bool(panel.focus_agenda_silent.isChecked())
        if hasattr(panel, "focus_agenda_silent")
        else bool(settings.get("focus_agenda_silent", True))
    )
    if hasattr(panel, "quiet_start_spin") and hasattr(panel, "quiet_end_spin"):
        q_start = max(0, min(23, int(panel.quiet_start_spin.value())))
        q_end = max(0, min(23, int(panel.quiet_end_spin.value())))
    else:
        _q_en, q_start, q_end = _parse_quiet_hours(settings.get("quiet_hours"))
    new_quiet_hours = [q_start, q_end] if panel.quiet.isChecked() else None
    new_autonomy_pace = (
        str(panel.autonomy_pace.currentData() or "balanced").strip().lower()
        if hasattr(panel, "autonomy_pace") and panel.autonomy_pace is not None
        else str(settings.get("autonomy_pace", "balanced") or "balanced").strip().lower()
    )
    if new_autonomy_pace not in _AUTONOMY_PACE_KEYS:
        new_autonomy_pace = "balanced"
    new_proactive_chat = (
        bool(panel.proactive_chat.isChecked())
        if hasattr(panel, "proactive_chat") and panel.proactive_chat is not None
        else bool(settings.get("proactive_chat", True))
    )
    new_proactive_return = (
        bool(panel.proactive_return.isChecked())
        if hasattr(panel, "proactive_return") and panel.proactive_return is not None
        else bool(settings.get("proactive_return", True))
    )
    new_sticker_dir = panel.sticker_dir.text().strip()
    new_focus_ambient = panel.focus_ambient.currentData() or "off"
    new_focus_ambient_vol = panel.focus_ambient_volume.value()
    new_ambient_keep_fs = panel.ambient_keep_in_fullscreen.isChecked()
    new_focus_mins = panel.focus_minutes.value()
    new_short_mins = panel.short_break_minutes.value()
    new_long_mins = panel.long_break_minutes.value()
    desk_prop_checks = _desk_prop_checks(panel)
    if desk_prop_checks:
        new_hidden_props = [k for k, cb in desk_prop_checks.items() if not cb.isChecked()]
    else:
        new_hidden_props = list(settings.get("focus_desk_props_hidden") or ())
    requested_skin = panel.skin_choice.currentData() or "auto"
    new_voice_pack_enabled = panel.voice_pack_enabled.isChecked()
    new_tts_mode = panel.tts_mode.currentData() or "off"
    new_tts_local_url = panel.tts_local_url.text().strip() or DEFAULT_LOCAL_TTS_URL
    new_tts_local_service_dir = panel.tts_local_service_dir.text().strip()
    new_tts_local_mood = panel.tts_local_mood.currentData() or "auto"
    new_tts_local_speed = round(max(0.65, min(1.35, float(panel.tts_local_speed.value()))), 2)
    new_tts_api_provider = panel.tts_api_provider.currentData() or "fish"
    new_tts_api_url = panel.tts_api_url.text().strip()
    new_tts_api_key = panel.tts_api_key.text().strip()
    new_tts_api_model = panel.tts_api_model.text().strip()
    new_tts_api_voice = panel.tts_api_voice.text().strip()
    new_asr_mode = panel.asr_mode.currentData() or "off"
    new_asr_api_url = panel.asr_api_url.text().strip() or DEFAULT_ASR_API_URL
    new_asr_api_key = panel.asr_api_key.text().strip()
    new_asr_api_model = panel.asr_api_model.text().strip() or DEFAULT_ASR_API_MODEL
    new_asr_local_url = panel.asr_local_url.text().strip() or DEFAULT_ASR_LOCAL_URL
    new_asr_local_service_dir = panel.asr_local_service_dir.text().strip()
    new_daylight_lighting = bool(panel.daylight_lighting.isChecked()) if hasattr(panel, "daylight_lighting") else True
    new_sing_stage_fx = bool(panel.sing_stage_fx.isChecked()) if hasattr(panel, "sing_stage_fx") else bool(settings.get("sing_stage_fx", True))
    new_meeting_auto_dnd = bool(panel.meeting_auto_dnd.isChecked()) if hasattr(panel, "meeting_auto_dnd") else bool(settings.get("meeting_auto_dnd", False))
    new_meeting_dnd_include_im = bool(panel.meeting_dnd_include_im.isChecked()) if hasattr(panel, "meeting_dnd_include_im") else bool(settings.get("meeting_dnd_include_im", True))
    new_memory_embedding_enabled = bool(panel.memory_embedding_enabled.isChecked()) if hasattr(panel, "memory_embedding_enabled") else bool(settings.get("memory_embedding_enabled", False))
    new_memory_embedding_model = panel.memory_embedding_model.text().strip()[:160] if hasattr(panel, "memory_embedding_model") else str(settings.get("memory_embedding_model", "") or "")
    new_tts_reuse_chat_api = bool(panel.tts_reuse_chat_api.isChecked()) if hasattr(panel, "tts_reuse_chat_api") else bool(settings.get("tts_reuse_chat_api", False))
    new_tts_event_dynamic_local = bool(panel.tts_event_dynamic_local.isChecked()) if hasattr(panel, "tts_event_dynamic_local") else bool(settings.get("tts_event_dynamic_local", True))
    new_tts_event_dynamic_api = bool(panel.tts_event_dynamic_api.isChecked()) if hasattr(panel, "tts_event_dynamic_api") else bool(settings.get("tts_event_dynamic_api", False))
    new_tts_event_api_daily_limit = (
        max(0, min(500, int(panel.tts_event_api_daily_limit.value())))
        if hasattr(panel, "tts_event_api_daily_limit")
        else int(settings.get("tts_event_api_daily_limit", 30))
    )
    new_pajama_sleep_style = (
        (panel.pajama_sleep_style.currentData() or "q_nap")
        if hasattr(panel, "pajama_sleep_style")
        else str(settings.get("pajama_sleep_style", "q_nap") or "q_nap")
    )
    from miku_core.addressing import normalize_user_address, set_current_user_address
    new_user_address_name = normalize_user_address(
        panel.user_address_name.text()
        if hasattr(panel, "user_address_name")
        else settings.get("user_address_name", "你")
    )
    if hasattr(panel, "user_address_name"):
        panel.user_address_name.setText(new_user_address_name)
    new_asr_reuse_chat_api = bool(panel.asr_reuse_chat_api.isChecked()) if hasattr(panel, "asr_reuse_chat_api") else bool(settings.get("asr_reuse_chat_api", False))
    new_settings_view_mode = str(
        (panel._persisted_settings_view_mode if hasattr(panel, "_persisted_settings_view_mode") else settings.get("settings_view_mode", "simple"))
        or "simple"
    )
    if new_settings_view_mode not in ("simple", "advanced"):
        new_settings_view_mode = "simple"
    new_sing_local_enabled = bool(panel.sing_local_enabled.isChecked()) if hasattr(panel, "sing_local_enabled") else False
    new_sing_local_url = (
        (panel.sing_local_url.text().strip() or DEFAULT_LOCAL_SING_URL)
        if hasattr(panel, "sing_local_url")
        else DEFAULT_LOCAL_SING_URL
    )
    new_sing_local_service_dir = (
        panel.sing_local_service_dir.text().strip()
        if hasattr(panel, "sing_local_service_dir")
        else ""
    )
    panel.qq_playlist_name.setText(new_qq_playlist)

    conn_changed = (
        new_path != settings.get("bot_root", "")
        or new_backend != settings.get("chat_backend", "auto")
        or new_api_url != settings.get("api_base_url", "")
        or new_api_key != settings.get("api_key", "")
        or new_api_model != settings.get("api_model", "")
        or new_api_prompt != settings.get("api_system_prompt", "")
        or new_user_address_name != settings.get("user_address_name", "你")
    )
    if conn_changed and (panel.controller.bridge.busy or panel.controller.delivery.active):
        panel.status.setText("请等当前回复结束后再更换对话连接配置。")
        return False

    # 修改内存设置与切换皮肤前拍下快照，写盘失败时完整回滚
    prev_settings = copy.deepcopy(settings)
    prev_skin_pref = str(prev_settings.get("skin", "auto"))
    pet = _controller_pet(panel)
    prev_pet_skin = pet.skin_key if (pet is not None and hasattr(pet, "skin_key")) else None

    settings.update(
        size=panel.size.value(),
        daylight_lighting=new_daylight_lighting,
        sing_stage_fx=new_sing_stage_fx,
        roam=panel.roam.isChecked(),
        proactive=panel.proactive.isChecked(),
        proactive_chat=new_proactive_chat,
        proactive_return=new_proactive_return,
        autonomy_pace=new_autonomy_pace,
        skin=requested_skin,
        pajama_sleep_style=new_pajama_sleep_style,
        seasonal=panel.seasonal.isChecked(),
        festivals=panel.festivals.isChecked(),
        local_weather=panel.local_weather.isChecked(),
        weather_place=place,
        gaze_follow=panel.gaze_follow.isChecked(),
        idle_gestures=panel.idle_gestures.isChecked(),
        window_sitting=panel.window_sitting.isChecked(),
        system_sensors=panel.system_sensors.isChecked(),
        context_awareness=panel.context_awareness.isChecked(),
        focus_typing_companion=panel.focus_typing_companion.isChecked(),
        meeting_auto_dnd=new_meeting_auto_dnd,
        meeting_dnd_include_im=new_meeting_dnd_include_im,
        settings_view_mode=new_settings_view_mode,
        memory_embedding_enabled=new_memory_embedding_enabled,
        memory_embedding_model=new_memory_embedding_model,
        startup_greeting=panel.startup_greeting.currentData(),
        quiet_hours=new_quiet_hours,
        respect_fullscreen=panel.fullscreen.isChecked(),
        fullscreen_same_monitor=panel.fullscreen_same_monitor.isChecked(),
        fullscreen_other_monitor_quiet=new_fullscreen_other_monitor_quiet,
        ambient_keep_in_fullscreen=new_ambient_keep_fs,
        focus_agenda_silent=new_focus_agenda_silent,
        ui_sfx=panel.ui_sfx.isChecked(),
        chat_hotkey=chat_hk,
        work_hotkey=work_hk,
        ptt_hotkey=ptt_hk,
        voice=panel.voice.isChecked(),
        volume=panel.volume.value(),
        voice_pack_enabled=new_voice_pack_enabled,
        tts_mode=new_tts_mode,
        tts_local_url=new_tts_local_url,
        tts_local_service_dir=new_tts_local_service_dir,
        tts_local_mood=new_tts_local_mood,
        tts_local_speed=new_tts_local_speed,
        tts_api_provider=new_tts_api_provider,
        tts_api_url=new_tts_api_url,
        tts_api_key=new_tts_api_key,
        tts_api_model=new_tts_api_model,
        tts_api_voice=new_tts_api_voice,
        tts_reuse_chat_api=new_tts_reuse_chat_api,
        tts_event_dynamic_local=new_tts_event_dynamic_local,
        tts_event_dynamic_api=new_tts_event_dynamic_api,
        tts_event_api_daily_limit=new_tts_event_api_daily_limit,
        asr_mode=new_asr_mode,
        asr_api_url=new_asr_api_url,
        asr_api_key=new_asr_api_key,
        asr_api_model=new_asr_api_model,
        asr_reuse_chat_api=new_asr_reuse_chat_api,
        asr_local_url=new_asr_local_url,
        asr_local_service_dir=new_asr_local_service_dir,
        sing_local_enabled=new_sing_local_enabled,
        sing_local_url=new_sing_local_url,
        sing_local_service_dir=new_sing_local_service_dir,
        interval_min=low,
        interval_max=high,
        break_after_minutes=panel.break_time.value(),
        focus_minutes=new_focus_mins,
        short_break_minutes=new_short_mins,
        long_break_minutes=new_long_mins,
        focus_ambient=new_focus_ambient,
        focus_ambient_volume=new_focus_ambient_vol,
        focus_desk_props_hidden=new_hidden_props,
        chat_backend=new_backend,
        api_base_url=new_api_url,
        api_key=new_api_key,
        api_model=new_api_model,
        api_system_prompt=new_api_prompt,
        user_address_name=new_user_address_name,
        api_stream=new_api_stream,
        bot_root=new_path,
        music_source=new_music_source,
        music_browser_smtc=new_music_browser_smtc,
        qq_music_path=new_qq_path,
        qq_playlist_name=new_qq_playlist,
        music_beat_reactive=new_music_beat_reactive,
        sticker_dir=new_sticker_dir,
    )

    # 1. 先校验并应用皮肤，确保最终生效皮肤写回 settings["skin"] 后再落盘，绝不残留无效 "pajama"
    warnings = []
    skin_warning = panel._resolve_and_apply_skin(requested_skin, settings)
    if skin_warning:
        warnings.append(skin_warning)

    # 2. 安全落盘（优先调用 controller.save_settings_safe）；失败时完整回滚内存、皮肤与 UI 控件
    c = panel.controller
    saver = c.save_settings_safe if hasattr(c, "save_settings_safe") else c.store.save_settings
    save_failed = False
    try:
        saved_ok = saver()
        if saved_ok is False:
            save_failed = True
    except OSError:
        save_failed = True
        panel.status.setText("配置保存失败，请检查数据目录写入权限或磁盘空间。")
    if save_failed:
        panel._rollback_after_save_failure(prev_settings, prev_skin_pref, prev_pet_skin)
        return False

    # 3. 热同步称呼、语音音量、本机 TTS 启停、音乐来源、快捷键、白噪音与番茄钟
    set_current_user_address(settings.get("user_address_name", "你"))
    if hasattr(panel, "_sync_input_placeholder") and callable(panel._sync_input_placeholder):
        panel._sync_input_placeholder()
    if hasattr(c, "sync_voice_volume") and callable(c.sync_voice_volume):
        c.sync_voice_volume(settings["volume"])

    vm = c.voice_manager if hasattr(c, "voice_manager") else None
    if vm is not None and hasattr(vm, "sync_local_service") and callable(vm.sync_local_service):
        vm.sync_local_service()

    asr_mgr = c.asr_manager if hasattr(c, "asr_manager") else None
    if asr_mgr is None and hasattr(c, "shell") and c.shell is not None and hasattr(c.shell, "asr_manager"):
        asr_mgr = c.shell.asr_manager
    if asr_mgr is not None and hasattr(asr_mgr, "sync_local_service") and callable(asr_mgr.sync_local_service):
        asr_mgr.sync_local_service()

    music = c.music if hasattr(c, "music") else None
    if music is not None:
        if hasattr(music, "sync_cover_volume") and callable(music.sync_cover_volume):
            music.sync_cover_volume(settings["volume"])
        if hasattr(music, "set_music_source") and callable(music.set_music_source):
            music.set_music_source(settings["music_source"])
        if hasattr(music, "set_allow_browser") and callable(music.set_allow_browser):
            music.set_allow_browser(bool(settings.get("music_browser_smtc", False)))
        if hasattr(music, "sync_sing_cover_settings") and callable(music.sync_sing_cover_settings):
            music.sync_sing_cover_settings()
    if hasattr(c, "sync_qq_observer") and callable(c.sync_qq_observer):
        c.sync_qq_observer()

    if hasattr(c, "apply_hotkeys") and callable(c.apply_hotkeys):
        hk_statuses = c.apply_hotkeys()
        if isinstance(hk_statuses, dict):
            hk_labels = {"chat": "聊天快捷键", "work": "穿透快捷键", "ptt": "按住说话快捷键"}
            for name, item in hk_statuses.items():
                if isinstance(item, (tuple, list)) and len(item) >= 2 and item[0] is False:
                    detail = str(item[1] or "注册失败")
                    warnings.append(f"{hk_labels.get(name, name)}：{detail}")

    if not new_music_beat_reactive and pet is not None and hasattr(pet, "skin_pipeline"):
        pipeline = pet.skin_pipeline
        if pipeline is not None and hasattr(pipeline, "stop_beat_meter") and callable(pipeline.stop_beat_meter):
            pipeline.stop_beat_meter()

    if not settings.get("system_sensors", True):
        if pet is not None and hasattr(pet, "cpu_fan_until"):
            pet.cpu_fan_until = 0.0

    panel._context_awareness_confirmed = bool(settings.get("context_awareness", False))
    if not settings.get("context_awareness", False) and hasattr(c, "context_monitor") and c.context_monitor is not None:
        ctx_monitor = c.context_monitor
        if hasattr(ctx_monitor, "clear") and callable(ctx_monitor.clear):
            ctx_monitor.clear()
        elif hasattr(ctx_monitor, "poll") and callable(ctx_monitor.poll):
            ctx_monitor.poll(0.0, enabled=False)

    panel._meeting_auto_dnd_confirmed = bool(settings.get("meeting_auto_dnd", False))
    if not settings.get("meeting_auto_dnd", False):
        dnd_monitor = c.meeting_dnd_monitor if hasattr(c, "meeting_dnd_monitor") else None
        if dnd_monitor is not None and hasattr(dnd_monitor, "reset") and callable(dnd_monitor.reset):
            dnd_monitor.reset()
        scene_mgr = c.scene_manager if hasattr(c, "scene_manager") else None
        if scene_mgr is not None and hasattr(scene_mgr, "set_meeting_dnd_active") and callable(scene_mgr.set_meeting_dnd_active):
            scene_mgr.set_meeting_dnd_active(False)
        elif hasattr(c, "meeting_dnd_active") and c.meeting_dnd_active:
            c.meeting_dnd_active = False

    if not settings.get("focus_typing_companion", True) and hasattr(c, "focus_companion") and c.focus_companion is not None:
        if hasattr(c.focus_companion, "reset") and callable(c.focus_companion.reset):
            c.focus_companion.reset()

    c.ambience.configure()
    c.sync_term_inscription()
    c.sync_festival()
    c.pet.set_size(settings["size"])
    if hasattr(c.pet, "update") and callable(c.pet.update):
        c.pet.update()
    c.engine.set_settings(behavior_settings(settings))

    import autonomy_scheduler
    sync_pace_fn = getattr(autonomy_scheduler, "sync_autonomy_pace", None)
    if callable(sync_pace_fn):
        sync_pace_fn(c)
    from miku_ui.paper_menu import sync_rhythm_menu
    sync_rhythm_menu(c)

    pomodoro = c.pomodoro if hasattr(c, "pomodoro") else None
    pomodoro_idle = pomodoro is not None and hasattr(pomodoro, "phase") and pomodoro.phase == "idle"
    if pomodoro_idle and pomodoro is not None and hasattr(pomodoro, "configure") and callable(pomodoro.configure):
        pomodoro.configure(
            focus_minutes=new_focus_mins,
            short_break_minutes=new_short_mins,
            long_break_minutes=new_long_mins,
        )
    focus_dialog = c.focus_dialog if hasattr(c, "focus_dialog") else None
    if focus_dialog is not None:
        if hasattr(focus_dialog, "sync_ambient_controls") and callable(focus_dialog.sync_ambient_controls):
            focus_dialog.sync_ambient_controls(new_focus_ambient, new_focus_ambient_vol)
        if pomodoro_idle:
            if hasattr(focus_dialog, "focus_minutes"):
                focus_dialog.focus_minutes.setValue(new_focus_mins)
            if hasattr(focus_dialog, "short_break_minutes"):
                focus_dialog.short_break_minutes.setValue(new_short_mins)
            if hasattr(focus_dialog, "long_break_minutes"):
                focus_dialog.long_break_minutes.setValue(new_long_mins)
    if hasattr(c, "sync_focus_ambient") and callable(c.sync_focus_ambient):
        c.sync_focus_ambient()
    focus_mini_bar = c.focus_mini_bar if hasattr(c, "focus_mini_bar") else None
    if focus_mini_bar is not None and hasattr(focus_mini_bar, "set_ambient_mode") and callable(focus_mini_bar.set_ambient_mode):
        amb_ctrl = c.ambient_sound if hasattr(c, "ambient_sound") else None
        summary = ""
        if amb_ctrl is not None and hasattr(amb_ctrl, "active_tracks_summary") and callable(amb_ctrl.active_tracks_summary):
            summary = amb_ctrl.active_tracks_summary()
        try:
            focus_mini_bar.set_ambient_mode(new_focus_ambient, summary=summary)
        except TypeError:
            focus_mini_bar.set_ambient_mode(new_focus_ambient)

    if settings["volume"] == 0 or (
        not settings.get("voice_pack_enabled", True)
        and settings.get("tts_mode", "off") == "off"
        and not settings.get("voice", False)
    ):
        panel.controller.stop_voice()
    if conn_changed:
        panel.controller.bridge.stop()
        if refresh_connection and panel.controller.chat_available:
            panel.controller.bridge.send("status")

    # 4. 汇总 DPAPI 跨电脑提示及其他告警，绝不用固定“已保存”文案覆盖告警
    panel._refresh_api_key_notice()
    panel._refresh_tts_api_key_notice()
    panel._refresh_asr_api_key_notice()
    if _has_dpapi_prefix(new_api_key):
        warnings.append("检测到跨电脑加密密钥，请重新填写当前可用的 API Key")
    if _has_dpapi_prefix(new_tts_api_key):
        warnings.append("检测到跨电脑加密密钥，请重新填写当前可用的语音 API Key")
    if _has_dpapi_prefix(new_asr_api_key):
        warnings.append("检测到跨电脑加密密钥，请重新填写当前可用的语音识别 API Key")

    panel._set_settings_dirty(False)
    if warnings:
        unique_warnings = list(dict.fromkeys(warnings))
        panel.status.setText("设置已保存，但存在提醒：" + "；".join(unique_warnings) + "。")
    else:
        panel.status.setText("设置已保存。她会按你喜欢的节奏陪伴。")
    return True


def check_connection(panel):
    if not panel.controller.chat_available or panel.controller.bridge.busy:
        return
    if panel.save(refresh_connection=False) and panel.controller.bridge.send("probe"):
        panel.status.setText("正在实际连接聊天模型…")

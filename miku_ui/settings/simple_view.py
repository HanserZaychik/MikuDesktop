# -*- coding: utf-8 -*-
"""设置页「常用精简」视图（10–12 项高频核心项，与 5 页签主控件唯一真相源双向静默同步）。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ambient_sound import AMBIENT_LABELS
from app_paths import app_root
from chat_panel_settings_logic import API_PROVIDER_PRESETS
from chat_panel_style import (
    add_aligned_row,
    configure_compact_combo,
    make_aligned_form,
    make_settings_card,
    wrap_settings_tab,
)
from miku_services.voice_text_and_pack import VoicePackCatalog
from miku_ui.settings.persistence import CUSTOM_FREQUENCY_INDEX, FREQUENCY_PRESETS
from miku_ui.settings.presets import CHAT_BACKEND_TOOLTIP
import settings_store as _settings_store
from settings_store import CHAT_BACKENDS
from settings_widgets import ElidedComboBox, install_no_wheel_guard
from skin_manifest import available_skins_dict, skin_choice_tooltip

_FALLBACK_AUTONOMY_PACES: dict[str, str] = {
    "lively": "活泼 · 常动爱玩",
    "balanced": "适中 · 自然节奏（默认）",
    "calm": "悠闲 · 轻缓少动",
    "still": "几乎不动 · 仅轻呼吸",
}


def _autonomy_paces() -> dict[str, str]:
    raw = getattr(_settings_store, "AUTONOMY_PACES", None)
    return dict(raw) if isinstance(raw, dict) and raw else dict(_FALLBACK_AUTONOMY_PACES)


def _resolve_panel_assets_dir(panel) -> Path | None:
    cached = getattr(panel, "_assets_dir", None)
    if cached is not None:
        return Path(cached)
    ctrl = getattr(panel, "controller", None)
    if ctrl is None:
        return None
    ctrl_assets = getattr(ctrl, "assets_dir", None)
    if ctrl_assets is not None:
        return Path(ctrl_assets)
    pet = getattr(ctrl, "pet", None)
    pipeline = getattr(pet, "skin_pipeline", None) if pet is not None else None
    pipe_assets = getattr(pipeline, "assets_dir", None) if pipeline is not None else None
    if pipe_assets is not None:
        return Path(pipe_assets)
    return None


def _detect_panel_voice_pack(panel, assets_dir: Path | None) -> bool:
    cached = getattr(panel, "_has_voice_pack", None)
    if isinstance(cached, bool):
        return cached
    ctrl = getattr(panel, "controller", None)
    explicit_assets = getattr(ctrl, "assets_dir", None) if ctrl is not None else None
    vm = getattr(ctrl, "voice_manager", None) if ctrl is not None else None
    if explicit_assets is not None:
        target_pack_dir = Path(explicit_assets) / "voice_pack"
        if vm is not None:
            vm_pack_dir = getattr(vm, "pack_dir", None)
            catalog = getattr(vm, "catalog", None)
            has_clips = getattr(catalog, "has_clips", None)
            if vm_pack_dir is not None and callable(has_clips):
                try:
                    if Path(vm_pack_dir).resolve() == target_pack_dir.resolve():
                        return bool(has_clips())
                except OSError:
                    pass
        return VoicePackCatalog(target_pack_dir).has_clips()
    if vm is not None:
        catalog = getattr(vm, "catalog", None)
        has_clips = getattr(catalog, "has_clips", None)
        if callable(has_clips):
            return bool(has_clips())
    eff_assets = Path(assets_dir) if assets_dir is not None else (app_root() / "assets")
    return VoicePackCatalog(eff_assets / "voice_pack").has_clips()


class SimpleSettingsView(QWidget):
    """高频精选设置页：仅代理既有 5 页签主控件，零重复持久化/脏检逻辑，450×580 严格零水平溢出。"""

    expand_advanced_requested = Signal()

    def __init__(self, panel, parent: QWidget | None = None):
        super().__init__(parent)
        self._panel = panel
        self._syncing = False
        self._assets_dir = _resolve_panel_assets_dir(panel)
        self._has_voice_pack = _detect_panel_voice_pack(panel, self._assets_dir)
        self.setMinimumWidth(0)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        body = QWidget()
        body.setMinimumWidth(0)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(6, 5, 6, 8)
        body_layout.setSpacing(7)

        # 卡片 1：形象与尺寸（装扮皮肤 + 桌宠体型）
        look_card, look_box = make_settings_card("形象与尺寸", margins=(9, 7, 9, 7), spacing=5)
        look_form = make_aligned_form(7)

        self.skin_choice = ElidedComboBox()
        self.skin_choice.setAccessibleName("常用设置：装扮皮肤")
        self.skin_choice.setToolTip(skin_choice_tooltip(self._assets_dir))
        for key, label in available_skins_dict(self._assets_dir).items():
            self.skin_choice.addItem(label, key)
        configure_compact_combo(self.skin_choice, popup_min_width=220, min_chars=8)
        add_aligned_row(look_form, "装扮皮肤", self.skin_choice, 78)

        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(160, 440)
        self.size_value_label = QLabel("270 px")
        self.size_value_label.setObjectName("hint")
        self.size_value_label.setMinimumWidth(52)
        self.size_value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        size_row = QHBoxLayout()
        size_row.setSpacing(8)
        size_row.addWidget(self.size_slider, 1)
        size_row.addWidget(self.size_value_label)
        add_aligned_row(look_form, "桌宠体型", size_row, 78)
        look_box.addLayout(look_form)
        body_layout.addWidget(look_card)

        # 卡片 2：AI 对话连接（连接模式 + 一键平台预设 + 模型名称）
        ai_card, ai_box = make_settings_card("AI 对话连接", margins=(9, 7, 9, 7), spacing=6)
        ai_form = make_aligned_form(7)

        self.chat_backend = ElidedComboBox()
        self.chat_backend.setAccessibleName("常用设置：对话方式")
        self.chat_backend.setToolTip(CHAT_BACKEND_TOOLTIP)
        for key, label in CHAT_BACKENDS.items():
            self.chat_backend.addItem(label, key)
        configure_compact_combo(self.chat_backend, popup_min_width=250, min_chars=8)
        add_aligned_row(ai_form, "连接模式", self.chat_backend, 78)
        ai_box.addLayout(ai_form)

        preset_wrap = QWidget()
        preset_wrap.setMinimumWidth(0)
        preset_grid = QGridLayout(preset_wrap)
        preset_grid.setContentsMargins(0, 0, 0, 0)
        preset_grid.setSpacing(5)
        self.api_preset_buttons: dict[str, QPushButton] = {}
        for idx, (pkey, spec) in enumerate(API_PROVIDER_PRESETS.items()):
            btn = QPushButton(spec["label"])
            btn.setObjectName("presetChip")
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setToolTip(f"一键填入 {spec['label']} 接口与默认模型")
            btn.clicked.connect(lambda _c=False, key=pkey: self._on_preset_clicked(key))
            self.api_preset_buttons[pkey] = btn
            preset_grid.addWidget(btn, idx // 3, idx % 3)
        ai_box.addWidget(preset_wrap)

        ai_model_form = make_aligned_form(7)
        self.api_model = QLineEdit()
        self.api_model.setMinimumWidth(0)
        self.api_model.setPlaceholderText("如 deepseek-chat / gpt-4o-mini / qwen-plus")
        add_aligned_row(ai_model_form, "对话模型", self.api_model, 78)

        self.api_key = QLineEdit()
        self.api_key.setMinimumWidth(0)
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("填写 API Key（本地 Ollama 可留空）")
        add_aligned_row(ai_model_form, "接口密钥", self.api_key, 78)
        ai_box.addLayout(ai_model_form)
        body_layout.addWidget(ai_card)

        # 卡片 3：专注、语音与打扰节奏
        flow_card, flow_box = make_settings_card("专注白噪、语音与打扰节奏", margins=(9, 7, 9, 7), spacing=5)
        flow_form = make_aligned_form(7)

        self.focus_ambient = ElidedComboBox()
        self.focus_ambient.setAccessibleName("常用设置：专注白噪音")
        for key, label in AMBIENT_LABELS.items():
            self.focus_ambient.addItem(label, key)
        configure_compact_combo(self.focus_ambient, popup_min_width=210, min_chars=8)
        add_aligned_row(flow_form, "专注白噪", self.focus_ambient, 78)

        self.focus_ambient_volume = QSlider(Qt.Orientation.Horizontal)
        self.focus_ambient_volume.setRange(0, 100)
        self.focus_ambient_volume_label = QLabel("35%")
        self.focus_ambient_volume_label.setObjectName("hint")
        self.focus_ambient_volume_label.setMinimumWidth(44)
        self.focus_ambient_volume_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        amb_vol_row = QHBoxLayout()
        amb_vol_row.setSpacing(8)
        amb_vol_row.addWidget(self.focus_ambient_volume, 1)
        amb_vol_row.addWidget(self.focus_ambient_volume_label)
        add_aligned_row(flow_form, "白噪音量", amb_vol_row, 78)

        self.autonomy_pace = ElidedComboBox()
        self.autonomy_pace.setAccessibleName("常用设置：动作节奏")
        self.autonomy_pace.setToolTip("调节日常漫步、闲暇小动作与桌面自发互动频率。")
        for key, label in _autonomy_paces().items():
            self.autonomy_pace.addItem(label, key)
        configure_compact_combo(self.autonomy_pace, popup_min_width=210, min_chars=8)
        add_aligned_row(flow_form, "动作节奏", self.autonomy_pace, 78)

        self.frequency = ElidedComboBox()
        self.frequency.setAccessibleName("常用设置：搭话频率")
        self.frequency.setToolTip("选择主动搭话频率；选「自定义间隔」可在高级设置中细调分钟数。")
        for label, _bounds in FREQUENCY_PRESETS:
            self.frequency.addItem(label)
        configure_compact_combo(self.frequency, popup_min_width=210, min_chars=8)
        add_aligned_row(flow_form, "搭话频率", self.frequency, 78)
        flow_box.addLayout(flow_form)

        self.custom_frequency_hint = QLabel("自定义分钟间隔可在「全部高级设置 → 作息按键」中细调。")
        self.custom_frequency_hint.setObjectName("hint")
        self.custom_frequency_hint.setWordWrap(True)
        self.custom_frequency_hint.setMinimumWidth(0)
        self.custom_frequency_hint.setVisible(False)
        flow_box.addWidget(self.custom_frequency_hint)

        if self._has_voice_pack:
            self.voice_enabled = QCheckBox("语音朗读（离线语音包 / 实时 TTS）")
            self.voice_enabled.setToolTip("控制内置离线语音包；实时动态 TTS 可在高级设置「初音语音」中细调。")
        else:
            self.voice_enabled = QCheckBox("实时语音朗读（TTS）")
            self.voice_enabled.setToolTip("控制实时动态 TTS 朗读；未开启时勾选将引导前往高级设置「初音语音」进行配置。")
        self.ptt_enabled = QCheckBox("启用按住说话语音输入（PTT）")
        self.ptt_enabled.setToolTip("开启后按住热键或聊天话筒按钮即可语音转写，细项在高级设置「初音语音」中配置。")
        self.proactive = QCheckBox("主动搭话、回来时打招呼")
        self.quiet = QCheckBox("深夜安静陪伴（00:00—08:00）")
        self.respect_fullscreen = QCheckBox("全屏时安静并隐藏（自动避让）")
        self.respect_fullscreen.setToolTip(
            "全屏游戏或观看视频时自动安静并隐藏桌宠，退出全屏后回来；多屏细节可在高级设置调整。"
        )
        self.focus_agenda_silent = QCheckBox("专注期间日程提醒静默防打扰")
        self.focus_agenda_silent.setToolTip(
            "番茄钟专注期间到点的日程提醒保持静默，不播放铃声与语音，避免打断专注心流。"
        )
        self.meeting_auto_dnd = QCheckBox("会议/录屏自动免打扰（仅查进程名）")
        self.meeting_auto_dnd.setToolTip("检测到腾讯会议、Zoom、OBS 等进程时自动静音与隐藏气泡，退出 5 秒后无损恢复。")
        for cb in (
            self.voice_enabled,
            self.ptt_enabled,
            self.proactive,
            self.quiet,
            self.respect_fullscreen,
            self.focus_agenda_silent,
            self.meeting_auto_dnd,
        ):
            flow_box.addWidget(cb)
        body_layout.addWidget(flow_card)

        # 底部快捷展开链
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(2, 2, 2, 2)
        footer_row.addStretch(1)
        self.expand_advanced_button = QPushButton("展开全部 5 页签高级设置 →")
        self.expand_advanced_button.setObjectName("clearChip")
        self.expand_advanced_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_advanced_button.setStyleSheet(
            "QPushButton#clearChip { background: transparent; border: 1px solid #cce0d5; "
            "color: #2b685b; font-size: 12px; font-weight: 600; padding: 5px 12px; border-radius: 9px; }"
            "QPushButton#clearChip:hover { background: #e8f4ee; border-color: #84b8a6; }"
        )
        self.expand_advanced_button.clicked.connect(self.expand_advanced_requested.emit)
        footer_row.addWidget(self.expand_advanced_button)
        footer_row.addStretch(1)
        body_layout.addLayout(footer_row)
        body_layout.addStretch(1)

        self.scroll_area: QScrollArea = wrap_settings_tab(body)
        root_layout.addWidget(self.scroll_area, 1)

        self._wire_bidirectional_sync()
        self.sync_from_panel()
        install_no_wheel_guard(self)

    def _wire_bidirectional_sync(self) -> None:
        p = self._panel

        # Simple -> Master
        self.skin_choice.currentIndexChanged.connect(self._push_skin)
        self.size_slider.valueChanged.connect(self._push_size)
        self.chat_backend.currentIndexChanged.connect(self._push_chat_backend)
        self.api_model.textChanged.connect(self._push_api_model)
        self.api_key.textChanged.connect(self._push_api_key)
        self.focus_ambient.currentIndexChanged.connect(self._push_focus_ambient)
        self.focus_ambient_volume.valueChanged.connect(self._push_focus_ambient_volume)
        self.autonomy_pace.currentIndexChanged.connect(self._push_autonomy_pace)
        self.frequency.currentIndexChanged.connect(self._push_frequency)
        self.voice_enabled.toggled.connect(self._push_voice_enabled)
        self.ptt_enabled.toggled.connect(self._push_ptt_enabled)
        self.proactive.toggled.connect(self._push_proactive)
        self.quiet.toggled.connect(self._push_quiet)
        self.respect_fullscreen.toggled.connect(self._push_respect_fullscreen)
        self.focus_agenda_silent.toggled.connect(self._push_focus_agenda_silent)
        self.meeting_auto_dnd.clicked.connect(self._push_meeting_auto_dnd_clicked)

        # Master -> Simple
        p.skin_choice.currentIndexChanged.connect(self._pull_skin)
        p.size.valueChanged.connect(self._pull_size)
        p.chat_backend.currentIndexChanged.connect(self._pull_chat_backend)
        p.api_base_url.textChanged.connect(self._pull_preset_highlight)
        p.api_model.textChanged.connect(self._pull_api_model)
        p.api_key.textChanged.connect(self._pull_api_key)
        p.focus_ambient.currentIndexChanged.connect(self._pull_focus_ambient)
        p.focus_ambient_volume.valueChanged.connect(self._pull_focus_ambient_volume)
        if hasattr(p, "autonomy_pace"):
            p.autonomy_pace.currentIndexChanged.connect(self._pull_autonomy_pace)
        if hasattr(p, "frequency"):
            p.frequency.currentIndexChanged.connect(self._pull_frequency)
        if hasattr(p, "proactive_chat"):
            p.proactive_chat.toggled.connect(self._pull_frequency)
        p.voice_pack_enabled.toggled.connect(self._pull_voice_enabled)
        p.tts_mode.currentIndexChanged.connect(self._pull_voice_enabled)
        p.asr_mode.currentIndexChanged.connect(self._pull_ptt_enabled)
        p.proactive.toggled.connect(self._pull_proactive)
        p.quiet.toggled.connect(self._pull_quiet)
        if hasattr(p, "quiet_start_spin"):
            p.quiet_start_spin.valueChanged.connect(self._pull_quiet)
        if hasattr(p, "quiet_end_spin"):
            p.quiet_end_spin.valueChanged.connect(self._pull_quiet)
        if hasattr(p, "fullscreen"):
            p.fullscreen.toggled.connect(self._pull_respect_fullscreen)
        if hasattr(p, "focus_agenda_silent"):
            p.focus_agenda_silent.toggled.connect(self._pull_focus_agenda_silent)
        if hasattr(p, "meeting_auto_dnd"):
            p.meeting_auto_dnd.toggled.connect(self._pull_meeting_auto_dnd)

    def _on_preset_clicked(self, key: str) -> None:
        self._panel.apply_api_preset(key)
        self._pull_preset_highlight()

    def _push_skin(self, _idx: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            key = self.skin_choice.currentData()
            idx = self._panel.skin_choice.findData(key)
            if idx >= 0 and self._panel.skin_choice.currentIndex() != idx:
                self._panel.skin_choice.setCurrentIndex(idx)
        finally:
            self._syncing = False

    def _pull_skin(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            key = self._panel.skin_choice.currentData()
            idx = self.skin_choice.findData(key)
            if idx >= 0 and self.skin_choice.currentIndex() != idx:
                self.skin_choice.blockSignals(True)
                self.skin_choice.setCurrentIndex(idx)
                self.skin_choice.blockSignals(False)
        finally:
            self._syncing = False

    def _push_size(self, value: int) -> None:
        self.size_value_label.setText(f"{int(value)} px")
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._panel.size.value() != int(value):
                self._panel.size.setValue(int(value))
        finally:
            self._syncing = False

    def _pull_size(self, *_args) -> None:
        val = int(self._panel.size.value())
        self.size_value_label.setText(f"{val} px")
        if self._syncing:
            return
        self._syncing = True
        try:
            if self.size_slider.value() != val:
                self.size_slider.blockSignals(True)
                self.size_slider.setValue(val)
                self.size_slider.blockSignals(False)
        finally:
            self._syncing = False

    def _push_chat_backend(self, _idx: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            key = self.chat_backend.currentData()
            idx = self._panel.chat_backend.findData(key)
            if idx >= 0 and self._panel.chat_backend.currentIndex() != idx:
                self._panel.chat_backend.setCurrentIndex(idx)
        finally:
            self._syncing = False
        self._sync_ai_enabled_state()

    def _pull_chat_backend(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            key = self._panel.chat_backend.currentData()
            idx = self.chat_backend.findData(key)
            if idx >= 0 and self.chat_backend.currentIndex() != idx:
                self.chat_backend.blockSignals(True)
                self.chat_backend.setCurrentIndex(idx)
                self.chat_backend.blockSignals(False)
        finally:
            self._syncing = False
        self._sync_ai_enabled_state()

    def _sync_ai_enabled_state(self) -> None:
        mode = self._panel.chat_backend.currentData() or "auto"
        use_api = mode in ("api", "auto")
        self.api_model.setEnabled(use_api)
        self.api_key.setEnabled(use_api)
        for btn in self.api_preset_buttons.values():
            btn.setEnabled(use_api)

    def _pull_preset_highlight(self, *_args) -> None:
        url = self._panel.api_base_url.text().strip()
        active_key = next(
            (k for k, spec in API_PROVIDER_PRESETS.items() if spec["base_url"] == url),
            "",
        )
        for k, btn in self.api_preset_buttons.items():
            btn.setProperty("active", k == active_key)
            style = btn.style()
            if style is not None:
                style.unpolish(btn)
                style.polish(btn)

    def _push_api_model(self, text: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._panel.api_model.text() != text:
                self._panel.api_model.setText(text)
        finally:
            self._syncing = False

    def _pull_api_model(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            text = self._panel.api_model.text()
            if self.api_model.text() != text:
                self.api_model.blockSignals(True)
                self.api_model.setText(text)
                self.api_model.blockSignals(False)
        finally:
            self._syncing = False

    def _push_api_key(self, text: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._panel.api_key.text() != text:
                self._panel.api_key.setText(text)
        finally:
            self._syncing = False

    def _pull_api_key(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            text = self._panel.api_key.text()
            if self.api_key.text() != text:
                self.api_key.blockSignals(True)
                self.api_key.setText(text)
                self.api_key.blockSignals(False)
        finally:
            self._syncing = False

    def _push_focus_ambient(self, _idx: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            key = self.focus_ambient.currentData()
            idx = self._panel.focus_ambient.findData(key)
            if idx >= 0 and self._panel.focus_ambient.currentIndex() != idx:
                self._panel.focus_ambient.setCurrentIndex(idx)
        finally:
            self._syncing = False

    def _pull_focus_ambient(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            key = self._panel.focus_ambient.currentData()
            idx = self.focus_ambient.findData(key)
            if idx >= 0 and self.focus_ambient.currentIndex() != idx:
                self.focus_ambient.blockSignals(True)
                self.focus_ambient.setCurrentIndex(idx)
                self.focus_ambient.blockSignals(False)
        finally:
            self._syncing = False

    def _push_focus_ambient_volume(self, value: int) -> None:
        self.focus_ambient_volume_label.setText(f"{int(value)}%")
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._panel.focus_ambient_volume.value() != int(value):
                self._panel.focus_ambient_volume.setValue(int(value))
        finally:
            self._syncing = False

    def _pull_focus_ambient_volume(self, *_args) -> None:
        val = int(self._panel.focus_ambient_volume.value())
        self.focus_ambient_volume_label.setText(f"{val}%")
        if self._syncing:
            return
        self._syncing = True
        try:
            if self.focus_ambient_volume.value() != val:
                self.focus_ambient_volume.blockSignals(True)
                self.focus_ambient_volume.setValue(val)
                self.focus_ambient_volume.blockSignals(False)
        finally:
            self._syncing = False

    def _push_voice_enabled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._syncing = True
        guide_to_tts_tab = False
        try:
            if self._has_voice_pack:
                if self._panel.voice_pack_enabled.isChecked() != bool(checked):
                    self._panel.voice_pack_enabled.setChecked(bool(checked))
                if not checked and (self._panel.tts_mode.currentData() or "off") != "off":
                    off_idx = self._panel.tts_mode.findData("off")
                    if off_idx >= 0:
                        self._panel.tts_mode.setCurrentIndex(off_idx)
            else:
                cur_tts = self._panel.tts_mode.currentData() or "off"
                if checked:
                    if cur_tts == "off":
                        self.voice_enabled.blockSignals(True)
                        self.voice_enabled.setChecked(False)
                        self.voice_enabled.blockSignals(False)
                        guide_to_tts_tab = True
                elif cur_tts != "off":
                    off_idx = self._panel.tts_mode.findData("off")
                    if off_idx >= 0:
                        self._panel.tts_mode.setCurrentIndex(off_idx)
        finally:
            self._syncing = False
        if guide_to_tts_tab:
            set_mode = getattr(self._panel, "set_settings_view_mode", None)
            if callable(set_mode):
                set_mode("advanced", persist=False)
            tabs = getattr(self._panel, "settings_tabs", None)
            if tabs is not None and hasattr(tabs, "setCurrentIndex"):
                tabs.setCurrentIndex(4)
            tts_combo = getattr(self._panel, "tts_mode", None)
            if tts_combo is not None and hasattr(tts_combo, "setFocus"):
                tts_combo.setFocus()
            status = getattr(self._panel, "status", None)
            if status is not None and hasattr(status, "setText"):
                status.setText("请在「初音语音」中选择本机或外部 API 实时 TTS 并保存配置。")

    def _pull_voice_enabled(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._has_voice_pack:
                on = bool(
                    self._panel.voice_pack_enabled.isChecked()
                    or (self._panel.tts_mode.currentData() or "off") != "off"
                )
            else:
                on = (self._panel.tts_mode.currentData() or "off") != "off"
            if self.voice_enabled.isChecked() != on:
                self.voice_enabled.blockSignals(True)
                self.voice_enabled.setChecked(on)
                self.voice_enabled.blockSignals(False)
        finally:
            self._syncing = False

    def _push_ptt_enabled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            cur = self._panel.asr_mode.currentData() or "off"
            if checked and cur == "off":
                api_idx = self._panel.asr_mode.findData("api")
                if api_idx >= 0:
                    self._panel.asr_mode.setCurrentIndex(api_idx)
            elif not checked and cur != "off":
                off_idx = self._panel.asr_mode.findData("off")
                if off_idx >= 0:
                    self._panel.asr_mode.setCurrentIndex(off_idx)
        finally:
            self._syncing = False

    def _pull_ptt_enabled(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            on = (self._panel.asr_mode.currentData() or "off") != "off"
            if self.ptt_enabled.isChecked() != on:
                self.ptt_enabled.blockSignals(True)
                self.ptt_enabled.setChecked(on)
                self.ptt_enabled.blockSignals(False)
        finally:
            self._syncing = False

    def _sync_frequency_state(self) -> None:
        p = self._panel
        proactive_on = bool(p.proactive.isChecked())
        chat_on = bool(p.proactive_chat.isChecked()) if hasattr(p, "proactive_chat") else True
        self.frequency.setEnabled(proactive_on and chat_on)
        self.custom_frequency_hint.setVisible(self.frequency.currentIndex() == CUSTOM_FREQUENCY_INDEX)

    def _push_autonomy_pace(self, _idx: int) -> None:
        if self._syncing or not hasattr(self._panel, "autonomy_pace"):
            return
        self._syncing = True
        try:
            key = self.autonomy_pace.currentData()
            idx = self._panel.autonomy_pace.findData(key)
            if idx >= 0 and self._panel.autonomy_pace.currentIndex() != idx:
                self._panel.autonomy_pace.setCurrentIndex(idx)
        finally:
            self._syncing = False

    def _pull_autonomy_pace(self, *_args) -> None:
        if self._syncing or not hasattr(self._panel, "autonomy_pace"):
            return
        self._syncing = True
        try:
            key = self._panel.autonomy_pace.currentData()
            idx = self.autonomy_pace.findData(key)
            if idx >= 0 and self.autonomy_pace.currentIndex() != idx:
                self.autonomy_pace.blockSignals(True)
                self.autonomy_pace.setCurrentIndex(idx)
                self.autonomy_pace.blockSignals(False)
        finally:
            self._syncing = False

    def _push_frequency(self, idx: int) -> None:
        if self._syncing or not hasattr(self._panel, "frequency"):
            self._sync_frequency_state()
            return
        self._syncing = True
        try:
            if 0 <= idx < self._panel.frequency.count() and self._panel.frequency.currentIndex() != idx:
                self._panel.frequency.setCurrentIndex(idx)
        finally:
            self._syncing = False
        self._sync_frequency_state()

    def _pull_frequency(self, *_args) -> None:
        if self._syncing or not hasattr(self._panel, "frequency"):
            return
        self._syncing = True
        try:
            idx = self._panel.frequency.currentIndex()
            if 0 <= idx < self.frequency.count() and self.frequency.currentIndex() != idx:
                self.frequency.blockSignals(True)
                self.frequency.setCurrentIndex(idx)
                self.frequency.blockSignals(False)
        finally:
            self._syncing = False
        self._sync_frequency_state()

    def _push_proactive(self, checked: bool) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._panel.proactive.isChecked() != bool(checked):
                self._panel.proactive.setChecked(bool(checked))
        finally:
            self._syncing = False
        self._sync_frequency_state()

    def _pull_proactive(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            val = bool(self._panel.proactive.isChecked())
            if self.proactive.isChecked() != val:
                self.proactive.blockSignals(True)
                self.proactive.setChecked(val)
                self.proactive.blockSignals(False)
        finally:
            self._syncing = False
        self._sync_frequency_state()

    def _push_quiet(self, checked: bool) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            if self._panel.quiet.isChecked() != bool(checked):
                self._panel.quiet.setChecked(bool(checked))
        finally:
            self._syncing = False

    def _pull_quiet(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            start_spin = getattr(self._panel, "quiet_start_spin", None)
            end_spin = getattr(self._panel, "quiet_end_spin", None)
            q_start = int(start_spin.value()) if start_spin is not None else 0
            q_end = int(end_spin.value()) if end_spin is not None else 8
            quiet_text = f"深夜安静陪伴（{q_start:02d}:00—{q_end:02d}:00）"
            if self.quiet.text() != quiet_text:
                self.quiet.setText(quiet_text)
            val = bool(self._panel.quiet.isChecked())
            if self.quiet.isChecked() != val:
                self.quiet.blockSignals(True)
                self.quiet.setChecked(val)
                self.quiet.blockSignals(False)
        finally:
            self._syncing = False

    def _push_respect_fullscreen(self, checked: bool) -> None:
        if self._syncing or not hasattr(self._panel, "fullscreen"):
            return
        self._syncing = True
        try:
            if self._panel.fullscreen.isChecked() != bool(checked):
                self._panel.fullscreen.setChecked(bool(checked))
        finally:
            self._syncing = False

    def _pull_respect_fullscreen(self, *_args) -> None:
        if self._syncing or not hasattr(self._panel, "fullscreen"):
            return
        self._syncing = True
        try:
            val = bool(self._panel.fullscreen.isChecked())
            if self.respect_fullscreen.isChecked() != val:
                self.respect_fullscreen.blockSignals(True)
                self.respect_fullscreen.setChecked(val)
                self.respect_fullscreen.blockSignals(False)
        finally:
            self._syncing = False

    def _push_focus_agenda_silent(self, checked: bool) -> None:
        if self._syncing or not hasattr(self._panel, "focus_agenda_silent"):
            return
        self._syncing = True
        try:
            if self._panel.focus_agenda_silent.isChecked() != bool(checked):
                self._panel.focus_agenda_silent.setChecked(bool(checked))
        finally:
            self._syncing = False

    def _pull_focus_agenda_silent(self, *_args) -> None:
        if self._syncing or not hasattr(self._panel, "focus_agenda_silent"):
            return
        self._syncing = True
        try:
            val = bool(self._panel.focus_agenda_silent.isChecked())
            if self.focus_agenda_silent.isChecked() != val:
                self.focus_agenda_silent.blockSignals(True)
                self.focus_agenda_silent.setChecked(val)
                self.focus_agenda_silent.blockSignals(False)
        finally:
            self._syncing = False

    def _push_meeting_auto_dnd_clicked(self, checked: bool) -> None:
        if self._syncing or not hasattr(self._panel, "meeting_auto_dnd"):
            return
        # 统一交由主控件 clicked 路径（含首次隐私说明弹窗），避免绕过确认或状态撕裂
        self._syncing = True
        try:
            if self._panel.meeting_auto_dnd.isChecked() != bool(checked):
                self._panel.meeting_auto_dnd.click()
            actual = bool(self._panel.meeting_auto_dnd.isChecked())
            self.meeting_auto_dnd.blockSignals(True)
            self.meeting_auto_dnd.setChecked(actual)
            self.meeting_auto_dnd.blockSignals(False)
        finally:
            self._syncing = False

    def _pull_meeting_auto_dnd(self, *_args) -> None:
        if self._syncing or not hasattr(self._panel, "meeting_auto_dnd"):
            return
        self._syncing = True
        try:
            val = bool(self._panel.meeting_auto_dnd.isChecked())
            if self.meeting_auto_dnd.isChecked() != val:
                self.meeting_auto_dnd.blockSignals(True)
                self.meeting_auto_dnd.setChecked(val)
                self.meeting_auto_dnd.blockSignals(False)
        finally:
            self._syncing = False

    def sync_from_panel(self) -> None:
        """从 5 页签主控件全量静默刷新精简页，绝不产生回环或误标脏态。"""
        self._pull_skin()
        self._pull_size()
        self._pull_chat_backend()
        self._pull_preset_highlight()
        self._pull_api_model()
        self._pull_api_key()
        self._pull_focus_ambient()
        self._pull_focus_ambient_volume()
        self._pull_autonomy_pace()
        self._pull_frequency()
        self._pull_voice_enabled()
        self._pull_ptt_enabled()
        self._pull_proactive()
        self._pull_quiet()
        self._pull_respect_fullscreen()
        self._pull_focus_agenda_silent()
        self._pull_meeting_auto_dnd()

    def hideEvent(self, event) -> None:
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        super().hideEvent(event)

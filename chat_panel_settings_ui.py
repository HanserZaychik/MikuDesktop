"""陪伴设置 5 个子页签的 UI 构建模块（全部控件属性原位挂载于 Panel 实例）。"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QFontMetrics, QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ambient_sound import AMBIENT_LABELS
from app_paths import app_root
from miku_core.contracts import controller_settings
from chat_panel_settings_logic import (
    API_PROVIDER_PRESETS,
    ASR_MODES,
    DEFAULT_ASR_API_MODEL,
    DEFAULT_ASR_API_URL,
    DEFAULT_ASR_LOCAL_URL,
    DEFAULT_LOCAL_SING_URL,
    DEFAULT_LOCAL_TTS_URL,
    PERSONA_PRESETS,
    TTS_API_PROVIDERS,
    TTS_LOCAL_MOODS,
    TTS_MODES,
    _FALLBACK_ASR_MODES,
    _FALLBACK_TTS_API_PROVIDERS,
    _FALLBACK_TTS_LOCAL_MOODS,
    _FALLBACK_TTS_MODES,
    _MUSIC_SOURCE_LABELS,
    browse_sing_local_service_dir,
    on_sing_local_library_clicked,
    on_sing_local_test_clicked,
    sync_sing_local_fields,
)
from chat_panel_style import _HotkeySequenceEdit, _MultilineTextCompat
from festival_calendar import FESTIVAL_NAMES
from miku_ui.settings.persistence import (
    CUSTOM_FREQUENCY_INDEX,
    FREQUENCY_PRESETS,
    _parse_quiet_hours,
    frequency_index_for_intervals,
    on_meeting_auto_dnd_clicked,
    sync_memory_embedding_fields,
)
from miku_services.voice_text_and_pack import VoicePackCatalog
from miku_ui.settings.presets import (
    ASR_MODE_TOOLTIP,
    CHAT_BACKEND_TOOLTIP,
)
from miku_ui.settings.search_index import SettingSearchEntry, search_settings_entries
from miku_ui.settings.simple_view import SimpleSettingsView
from miku_ui.settings.voice_asr_sing_logic import (
    apply_voice_reuse_chat_api,
    on_asr_reuse_toggled,
    on_tts_reuse_toggled,
    sync_asr_reuse_fields,
    sync_tts_reuse_fields,
)
from seasonal_term_art import TERM_MOTIFS
import settings_store as _settings_store
from settings_store import CHAT_BACKENDS, MUSIC_SOURCES
from settings_widgets import ElidedComboBox, _AutoHeightLabel, install_no_wheel_guard
from skin_manifest import available_skins_dict, is_skin_available, skin_choice_tooltip
from solar_terms import TERM_NAMES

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
    vm = getattr(ctrl, "voice_manager", None)
    pack_dir = getattr(vm, "pack_dir", None) if vm is not None else None
    if pack_dir is not None:
        return Path(pack_dir).parent
    return None


def _detect_voice_pack_available(panel, assets_dir: Path | None) -> bool:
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


class _HourSpinBox(QSpinBox):
    """两位补零小时微调器（00 时–23 时），完整继承全局 QSpinBox 样式并按字体度量自适配宽度。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setRange(0, 23)
        self.setWrapping(True)
        self.setSuffix(" 时")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def _compute_preferred_width(self) -> int:
        fm_self = QFontMetrics(self.font())
        le = self.lineEdit()
        fm_edit = QFontMetrics(le.font()) if le is not None else fm_self
        max_text_px = max(
            max(fm_self.horizontalAdvance(f"{hour:02d} 时"), fm_edit.horizontalAdvance(f"{hour:02d} 时"))
            for hour in range(24)
        )
        # 继承全局 QSpinBox 样式（按钮 20px + 左右内边距与边框 33px），额外预留充足呼吸余量并受控 <= 116px
        return min(116, max(104, max_text_px + 68))

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        return QSize(self._compute_preferred_width(), base.height())

    def minimumSizeHint(self) -> QSize:
        base = super().minimumSizeHint()
        return QSize(self._compute_preferred_width(), base.height())

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Polish):
            self.updateGeometry()

    def textFromValue(self, val: int) -> str:
        return f"{int(val):02d}"


class _MinuteSpinBox(QSpinBox):
    """分钟微调器（如 1–180 / 1–240 分钟），完整继承全局 QSpinBox 样式并按字体度量自适配宽度。"""

    def __init__(self, min_value: int = 1, max_value: int = 240, parent: QWidget | None = None):
        super().__init__(parent)
        self.setRange(int(min_value), int(max_value))
        self.setSuffix(" 分钟")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def _compute_preferred_width(self) -> int:
        fm_self = QFontMetrics(self.font())
        le = self.lineEdit()
        fm_edit = QFontMetrics(le.font()) if le is not None else fm_self
        sample = f"{max(240, self.maximum())} 分钟"
        max_text_px = max(
            fm_self.horizontalAdvance(sample),
            fm_edit.horizontalAdvance(sample),
        )
        # 继承全局 QSpinBox 样式，确保 150% DPI 下 "240 分钟" 净宽 >= adv+4 零截断且 450px 并排零横向溢出
        return min(116, max(108, max_text_px + 58))

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        return QSize(self._compute_preferred_width(), base.height())

    def minimumSizeHint(self) -> QSize:
        base = super().minimumSizeHint()
        return QSize(self._compute_preferred_width(), base.height())

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Polish):
            self.updateGeometry()


class _SearchHitCard(QFrame):
    """单条设置搜索命中卡片：整卡可点，同时提供紧凑「直达」按钮，450px 零水平溢出。"""

    activated = Signal(object)

    def __init__(self, entry: SettingSearchEntry, parent: QWidget | None = None):
        super().__init__(parent)
        self.entry = entry
        self.setObjectName("settingsCard")
        self.setMinimumWidth(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(9, 7, 9, 7)
        outer.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        badge = QLabel(f"{entry.tab_title} · {entry.card_title}")
        badge.setStyleSheet("color: #4f8577; font-size: 11px; font-weight: 600; background: transparent;")
        badge.setWordWrap(True)
        badge.setMinimumWidth(0)

        title_lbl = QLabel(entry.title)
        title_lbl.setStyleSheet("color: #1f4840; font-size: 13px; font-weight: 700; background: transparent;")
        title_lbl.setWordWrap(True)
        title_lbl.setMinimumWidth(0)

        desc_lbl = QLabel(entry.description)
        desc_lbl.setObjectName("hint")
        desc_lbl.setWordWrap(True)
        desc_lbl.setMinimumWidth(0)

        text_col.addWidget(badge)
        text_col.addWidget(title_lbl)
        text_col.addWidget(desc_lbl)
        outer.addLayout(text_col, 1)

        self.jump_button = QPushButton("直达")
        self.jump_button.setObjectName("clearChip")
        self.jump_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump_button.setToolTip(f"跳转到「{entry.tab_title} → {entry.card_title}」")
        self.jump_button.clicked.connect(lambda _c=False: self.activated.emit(self.entry))
        outer.addWidget(self.jump_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.entry)
            event.accept()
            return
        super().mousePressEvent(event)


class SettingsSearchView(QWidget):
    """独立只读搜索结果视图（挂载于 settings_view_stack 索引 2，绝不触碰 5 页签内部控件显隐）。"""

    entry_selected = Signal(object)
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, has_pajama: bool = True):
        super().__init__(parent)
        self._has_pajama = bool(has_pajama)
        self.setMinimumWidth(0)
        self.result_entries: list[SettingSearchEntry] = []
        self.result_buttons: list[tuple[SettingSearchEntry, QPushButton]] = []

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self._body = QWidget()
        self._body.setMinimumWidth(0)
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(6, 5, 6, 8)
        self._body_layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(2, 0, 2, 0)
        header_row.setSpacing(6)
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("hint")
        self.summary_label.setWordWrap(True)
        self.summary_label.setMinimumWidth(0)
        self.clear_button = QPushButton("清空搜索")
        self.clear_button.setObjectName("clearChip")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self.clear_requested.emit)
        header_row.addWidget(self.summary_label, 1)
        header_row.addWidget(self.clear_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self._body_layout.addLayout(header_row)

        self._results_host = QWidget()
        self._results_host.setMinimumWidth(0)
        self._results_layout = QVBoxLayout(self._results_host)
        self._results_layout.setContentsMargins(0, 0, 0, 0)
        self._results_layout.setSpacing(6)
        self._body_layout.addWidget(self._results_host)
        self._body_layout.addStretch(1)

        from chat_panel_style import wrap_settings_tab

        self.scroll_area: QScrollArea = wrap_settings_tab(self._body)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root_layout.addWidget(self.scroll_area, 1)

    def _clear_result_cards(self) -> None:
        self.result_entries.clear()
        self.result_buttons.clear()
        while self._results_layout.count():
            item = self._results_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def set_results(self, query: str, entries: list[SettingSearchEntry]) -> None:
        self._clear_result_cards()
        self.result_entries = list(entries)
        if not entries:
            self.summary_label.setText(f"未找到与「{query}」匹配的设置项")
            empty_card = QFrame()
            empty_card.setObjectName("settingsCard")
            empty_card.setMinimumWidth(0)
            empty_box = QVBoxLayout(empty_card)
            empty_box.setContentsMargins(12, 12, 12, 12)
            empty_box.setSpacing(6)
            empty_hint_text = (
                "试试搜索：语音、TTS、翻唱、音量、天气、快捷键、睡衣、冬装、全屏、会议、深夜、补丁、备份、浏览器、白噪音、番茄钟、记忆、人设。"
                if self._has_pajama
                else "试试搜索：语音、TTS、翻唱、音量、天气、快捷键、冬装、全屏、会议、深夜、补丁、备份、浏览器、白噪音、番茄钟、记忆、人设。"
            )
            hint = QLabel(empty_hint_text)
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            hint.setMinimumWidth(0)
            empty_box.addWidget(hint)
            self._results_layout.addWidget(empty_card)
            self.scroll_area.verticalScrollBar().setValue(0)
            return

        self.summary_label.setText(f"找到 {len(entries)} 项与「{query}」相关的设置（点击直达对应位置）")
        for entry in entries:
            card = _SearchHitCard(entry)
            card.activated.connect(self.entry_selected.emit)
            self.result_buttons.append((entry, card.jump_button))
            self._results_layout.addWidget(card)
        self.scroll_area.verticalScrollBar().setValue(0)


class _CompatSettingsTabWidget(QTabWidget):
    """兼容桥 QTabWidget：外部或历史单测显式调用 setCurrentIndex 时自动切至「全部高级设置」视图。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._on_explicit_tab_select = None
        self._compat_bridge_active = False

    def bind_compat_switch(self, callback) -> None:
        self._on_explicit_tab_select = callback
        self._compat_bridge_active = True

    def sync_hidden_geometry(self, target_size) -> None:
        """在精简视图展示时维持高级 5 页签与 TabBar 的实时宽度布局，保障最小窗宽几何测量一致。"""
        if target_size is None or target_size.width() <= 0 or target_size.height() <= 0:
            return
        self.ensurePolished()
        old_self_sz = self.size()
        if old_self_sz != target_size:
            self.resize(target_size)
        tb = super().tabBar()
        if tb is not None:
            tb.ensurePolished()
            old_tb_sz = tb.size()
            th = max(tb.height(), tb.sizeHint().height(), 28)
            new_tb_sz = QSize(target_size.width(), th)
            if old_tb_sz != new_tb_sz or tb.tabRect(max(0, self.count() - 1)).right() < target_size.width() - 20:
                tb.resize(new_tb_sz)
                if QApplication.instance() is not None:
                    QApplication.sendEvent(tb, QResizeEvent(new_tb_sz, old_tb_sz))

    def tabBar(self):
        if not self.isVisible():
            parent = self.parentWidget()
            if parent is not None and parent.width() > 0:
                self.sync_hidden_geometry(parent.size())
        return super().tabBar()

    def setCurrentIndex(self, index: int) -> None:
        if self._compat_bridge_active and callable(self._on_explicit_tab_select):
            self._on_explicit_tab_select()
        super().setCurrentIndex(index)

    def setCurrentWidget(self, widget: QWidget) -> None:
        if self._compat_bridge_active and callable(self._on_explicit_tab_select):
            self._on_explicit_tab_select()
        super().setCurrentWidget(widget)


class _SettingsViewStack(QStackedWidget):
    """精简 / 高级设置视图栈：同步隐藏页尺寸以消除窄窗几何测量偏差。"""

    def _sync_hidden_pages(self) -> None:
        sz = self.size()
        if sz.width() <= 0 or sz.height() <= 0:
            return
        for idx in range(self.count()):
            page = self.widget(idx)
            if page is not None and page is not self.currentWidget():
                if isinstance(page, _CompatSettingsTabWidget):
                    page.sync_hidden_geometry(sz)
                elif page.size() != sz:
                    page.resize(sz)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_hidden_pages()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_hidden_pages()


def _on_open_profile_backup_clicked(panel) -> None:
    """打开一键个人伴侣档案备份与跨机迁徙对话框。"""
    ctrl = panel.controller
    if ctrl is None:
        return
    shell = getattr(ctrl, "shell", None)
    opener = getattr(shell, "open_profile_backup", None) if shell is not None else None
    if callable(opener):
        opener()
        return
    store = ctrl.store
    data_dir = store.root if store is not None else None
    if data_dir is None:
        return
    from miku_ui.maintenance_dialogs import ProfileBackupDialog
    dlg = ProfileBackupDialog(data_dir, parent=panel)
    dlg.exec()


def _on_open_patch_updater_clicked(panel) -> None:
    """打开应用内增量补丁自更新对话框（源码模式下只读置灰保护）。"""
    ctrl = panel.controller
    if ctrl is None:
        return
    shell = getattr(ctrl, "shell", None)
    opener = getattr(shell, "open_patch_updater", None) if shell is not None else None
    if callable(opener):
        opener()
        return
    store = ctrl.store
    data_dir = store.root if store is not None else None
    if data_dir is None:
        return
    from app_paths import app_root
    from miku_ui.maintenance_dialogs import PatchUpdaterDialog

    settings_dict = dict(controller_settings(ctrl))
    args_obj = getattr(ctrl, "args", None)
    offline = bool(getattr(args_obj, "offline", False)) if args_obj is not None else False
    smoke_test = bool(getattr(args_obj, "smoke_test", False)) if args_obj is not None else False

    def _on_updater_settings_changed(updates: dict) -> None:
        if store is not None and isinstance(getattr(store, "settings", None), dict):
            store.settings.update(updates)
        save_fn = getattr(ctrl, "save_settings_safe", None)
        if callable(save_fn):
            save_fn()
        elif store is not None and callable(getattr(store, "save", None)):
            store.save()

    dlg = PatchUpdaterDialog(
        app_root(),
        data_dir,
        parent=panel,
        on_ready_to_quit=getattr(ctrl, "quit", None),
        settings=settings_dict,
        on_settings_changed=_on_updater_settings_changed,
        offline=offline,
        smoke_test=smoke_test,
    )
    dlg.exec()


def _on_export_diag_clicked(panel) -> None:
    """设置页 Tab 3 一键导出脱敏诊断包，不修改 chat_panel_settings_logic.py。"""
    from miku_core.diag_bundle import export_diagnostic_bundle_interactive

    ctrl = panel.controller
    if ctrl is None:
        return
    store = ctrl.store
    data_dir = store.root if store is not None else None
    if data_dir is None:
        return
    settings_dict = dict(controller_settings(ctrl))
    pet = ctrl.pet
    extra_status = {
        "active_mode": str(ctrl.active_mode or ""),
        "skin": str((pet.skin_key if pet is not None else "") or settings_dict.get("skin", "")),
    }
    out_path = export_diagnostic_bundle_interactive(
        panel,
        data_dir,
        settings_dict=settings_dict,
        extra_status=extra_status,
    )
    if out_path is not None and hasattr(panel, "export_diag_status"):
        panel.export_diag_status.setText(f"已导出诊断包：{out_path.name}")


def _build_appearance_tab(
    panel,
    settings: dict,
    *,
    assets_dir: Path | None = None,
    has_pajama: bool = True,
) -> QWidget:
    """构建「1. 外观与显示」页签。"""
    appearance_page = QWidget()
    appearance_layout = QVBoxLayout(appearance_page)
    appearance_layout.setContentsMargins(6, 6, 6, 8)
    appearance_layout.setSpacing(8)

    basic_card, basic_box = panel._make_settings_card("形象与尺寸", margins=(9, 8, 9, 8), spacing=6)
    panel.appearance_basic_card = basic_card
    appearance_form = panel._make_aligned_form(9)
    panel.skin_choice = ElidedComboBox()
    panel.skin_choice.setAccessibleName("选择桌宠装扮皮肤")
    panel.skin_choice.setToolTip(skin_choice_tooltip(assets_dir))
    for key, label in available_skins_dict(assets_dir).items():
        panel.skin_choice.addItem(label, key)
    panel._configure_compact_combo(panel.skin_choice, popup_min_width=240, min_chars=8)
    skin_idx = panel.skin_choice.findData(settings.get("skin", "auto"))
    panel.skin_choice.setCurrentIndex(max(0, skin_idx))
    panel._add_aligned_row(appearance_form, "装扮皮肤", panel.skin_choice, 96)

    panel.pajama_sleep_style = ElidedComboBox()
    panel.pajama_sleep_style.setAccessibleName("选择睡衣入睡视觉风格")
    panel.pajama_sleep_style.addItem("Q 版睡衣窝枕小憩（推荐）", "q_nap")
    panel.pajama_sleep_style.addItem("经典水彩床铺插画", "illustration_bed")
    panel._configure_compact_combo(panel.pajama_sleep_style, popup_min_width=220, min_chars=8)
    ps_idx = panel.pajama_sleep_style.findData(settings.get("pajama_sleep_style", "q_nap"))
    panel.pajama_sleep_style.setCurrentIndex(max(0, ps_idx))
    panel._add_aligned_row(appearance_form, "睡衣入睡", panel.pajama_sleep_style, 96)
    if not has_pajama:
        panel._set_form_row_visible(appearance_form, panel.pajama_sleep_style, False)

    panel.size = QSlider(Qt.Horizontal)
    panel.size.setRange(160, 440)
    panel.size.setValue(int(settings.get("size", 270)))
    panel.size_value_label = QLabel(f"{panel.size.value()} px")
    panel.size_value_label.setObjectName("hint")
    panel.size_value_label.setMinimumWidth(52)
    panel.size_value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    panel.size.valueChanged.connect(panel._on_size_slider_changed)
    size_row = QHBoxLayout()
    size_row.setSpacing(8)
    size_row.addWidget(panel.size, 1)
    size_row.addWidget(panel.size_value_label)
    panel._add_aligned_row(appearance_form, "桌宠尺寸", size_row, 96)
    basic_box.addLayout(appearance_form)
    panel.daylight_lighting = QCheckBox("四时段柔和昼夜光影")
    panel.daylight_lighting.setToolTip("随本地时段（清晨/午后/傍晚/深夜）为桌宠叠加柔和的环境光影层次，可随时关闭。")
    panel.daylight_lighting.setChecked(bool(settings.get("daylight_lighting", True)))
    basic_box.addWidget(panel.daylight_lighting)
    panel.sing_stage_fx = QCheckBox("唱歌副歌极淡葱绿舞台微粒")
    panel.sing_stage_fx.setToolTip("唱歌模式高能副歌段在人物四周点缀极淡葱绿微粒与微光，可随时关闭。")
    panel.sing_stage_fx.setChecked(bool(settings.get("sing_stage_fx", True)))
    basic_box.addWidget(panel.sing_stage_fx)
    appearance_layout.addWidget(basic_card)

    interact_card, interact_box = panel._make_settings_card("互动与防打扰", margins=(9, 8, 9, 8), spacing=4)
    panel.appearance_interact_card = interact_card
    panel.roam = QCheckBox("在桌面散步、自然摆动")
    panel.roam.setChecked(bool(settings.get("roam", True)))
    panel.gaze_follow = QCheckBox("偶尔看看鼠标，然后自然移开视线")
    panel.gaze_follow.setChecked(bool(settings.get("gaze_follow", True)))
    panel.idle_gestures = QCheckBox("闲下来时做小动作、抱 fufu")
    panel.idle_gestures.setToolTip("一会儿没互动，她可能接住花瓣、打拍子、转动裙摆或吹纸风车。也可以右键点「来个小动作」。")
    panel.idle_gestures.setChecked(bool(settings.get("idle_gestures", True)))
    panel.window_sitting = QCheckBox("拖拽可吸附坐在活动窗口标题栏上")
    panel.window_sitting.setToolTip("将 Miku 拖到浏览器或编辑器窗口顶部松手即可稳稳坐下，窗口关闭或最小化时会自动轻盈跳回")
    panel.window_sitting.setChecked(bool(settings.get("window_sitting", True)))
    panel.system_sensors = QCheckBox("电脑低电量关心与 CPU 高负载摇扇提醒")
    panel.system_sensors.setToolTip("笔记本电量低于 15% 未插电时温柔提醒，CPU 持续高负载发热时偶发拿小团扇扇风；专注与全屏时自动静默")
    panel.system_sensors.setChecked(bool(settings.get("system_sensors", True)))
    panel.fullscreen = QCheckBox("全屏时安静并隐藏，退出后回来")
    panel.fullscreen.setChecked(bool(settings.get("respect_fullscreen", True)))
    panel.fullscreen_same_monitor = QCheckBox("仅当前台全屏与 Miku 同屏时隐藏（多屏）")
    panel.fullscreen_same_monitor.setToolTip("多显示器场景下，仅当前台全屏窗口与 Miku 位于同一屏幕时隐藏。")
    panel.fullscreen_same_monitor.setChecked(bool(settings.get("fullscreen_same_monitor", True)))
    panel.fullscreen_same_monitor.setEnabled(panel.fullscreen.isChecked())
    panel.fullscreen.toggled.connect(panel.fullscreen_same_monitor.setEnabled)
    panel.fullscreen_other_monitor_quiet = QCheckBox("副屏全屏时保持安静免打扰（多屏）")
    panel.fullscreen_other_monitor_quiet.setToolTip(
        "多显示器场景下，当另一块屏幕运行全屏游戏或视频时保留 Miku 显示，但自动静默语音、气泡与主动搭话。"
    )
    panel.fullscreen_other_monitor_quiet.setChecked(bool(settings.get("fullscreen_other_monitor_quiet", True)))
    panel.fullscreen_other_monitor_quiet.setEnabled(panel.fullscreen.isChecked())
    panel.fullscreen.toggled.connect(panel.fullscreen_other_monitor_quiet.setEnabled)
    panel.ambient_keep_in_fullscreen = QCheckBox("全屏避让时保持白噪音播放")
    panel.ambient_keep_in_fullscreen.setToolTip("看全屏视频或沉浸写作隐藏桌宠时，专注白噪音仍继续轻柔播放。")
    panel.ambient_keep_in_fullscreen.setChecked(bool(settings.get("ambient_keep_in_fullscreen", True)))
    panel.focus_agenda_silent = QCheckBox("专注模式期间日程提醒仅静默展示")
    panel.focus_agenda_silent.setToolTip(
        "开启后，番茄钟专注期间到点的日程提醒不发出铃声与语音，避免打断专注心流。"
    )
    panel.focus_agenda_silent.setChecked(bool(settings.get("focus_agenda_silent", True)))
    panel.context_awareness = QCheckBox("场景知觉（默认关闭）")
    panel.context_awareness.setToolTip(
        "默认关闭；开启后仅在本地按前台进程文件名白名单做粗粒度分类（写代码 / 写文档或论文 / 浏览网页 / 听音乐 / 创作与设计），"
        "绝不读取窗口标题与按键明文，仅暂存于内存不落盘。"
    )
    panel.context_awareness.setChecked(bool(settings.get("context_awareness", False)))
    panel._context_awareness_confirmed = panel.context_awareness.isChecked()
    panel.context_awareness.clicked.connect(panel._on_context_awareness_clicked)
    panel.focus_typing_companion = QCheckBox("专注模式键鼠节奏伴读")
    panel.focus_typing_companion.setToolTip(
        "专注学习期间仅统计只读活跃输入间隔、绝不记录按键内容；连续专注达到一定时长时轻柔点头或翻页呼应。"
    )
    panel.focus_typing_companion.setChecked(bool(settings.get("focus_typing_companion", True)))
    panel.meeting_auto_dnd = QCheckBox("会议/录屏自动免打扰（仅查进程名）")
    panel.meeting_auto_dnd.setToolTip(
        "检测到腾讯会议、Zoom、OBS 等白名单进程时自动暂闭语音、音效、翻唱与专注白噪音并隐藏气泡，"
        "绝不读取窗口标题、绝不落盘，退出 5 秒后按原音量无损恢复。"
    )
    panel.meeting_auto_dnd.setChecked(bool(settings.get("meeting_auto_dnd", False)))
    panel._meeting_auto_dnd_confirmed = panel.meeting_auto_dnd.isChecked()
    panel._meeting_dnd_confirm_callback = None
    panel._pre_meeting_dnd_dirty = False
    panel.meeting_auto_dnd.clicked.connect(lambda checked=False, p=panel: on_meeting_auto_dnd_clicked(p, checked))
    panel.meeting_dnd_include_im = QCheckBox("钉钉/飞书/Teams 仅在占麦时免打扰")
    panel.meeting_dnd_include_im.setToolTip(
        "仅当钉钉、飞书、Teams、企业微信等常驻办公软件同时占用系统麦克风时触发免打扰，避免后台挂机误静音。"
    )
    panel.meeting_dnd_include_im.setChecked(bool(settings.get("meeting_dnd_include_im", True)))
    panel.meeting_dnd_include_im.setEnabled(panel.meeting_auto_dnd.isChecked())
    panel.meeting_auto_dnd.toggled.connect(panel.meeting_dnd_include_im.setEnabled)

    # 常用高频互动与防打扰开关直接呈现
    for item in (
        panel.roam,
        panel.gaze_follow,
        panel.idle_gestures,
        panel.fullscreen,
        panel.meeting_auto_dnd,
        panel.meeting_dnd_include_im,
        panel.focus_typing_companion,
    ):
        interact_box.addWidget(item)

    # 进阶防打扰与感知细项优雅折叠（默认收起，搜索命中或点击一键展开，绝不标脏）
    panel.interact_advanced_toggle = QPushButton("▶ 展开进阶防打扰与感知细项（7 项）")
    panel.interact_advanced_toggle.setObjectName("clearChip")
    panel.interact_advanced_toggle.setCheckable(True)
    panel.interact_advanced_toggle.setChecked(False)
    panel.interact_advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
    panel.interact_advanced_toggle.setToolTip("展开或收起多屏全屏策略、专注日程静默、窗口吸附、系统感知与场景知觉")
    panel.interact_advanced_toggle.setStyleSheet(
        "QPushButton#clearChip { text-align: left; padding: 4px 10px; font-size: 12px; "
        "color: #2b685b; background: #eef6f1; border: 1px solid #d4e4dc; border-radius: 8px; }"
        "QPushButton#clearChip:hover { background: #e1f0e8; }"
    )
    panel.interact_advanced_box = QWidget()
    panel.interact_advanced_box.setMinimumWidth(0)
    adv_interact_layout = QVBoxLayout(panel.interact_advanced_box)
    adv_interact_layout.setContentsMargins(6, 4, 0, 2)
    adv_interact_layout.setSpacing(4)
    for item in (
        panel.fullscreen_same_monitor,
        panel.fullscreen_other_monitor_quiet,
        panel.ambient_keep_in_fullscreen,
        panel.focus_agenda_silent,
        panel.window_sitting,
        panel.system_sensors,
        panel.context_awareness,
    ):
        adv_interact_layout.addWidget(item)
    panel.interact_advanced_box.setVisible(False)

    def _sync_interact_advanced_box(expanded: bool) -> None:
        is_open = bool(expanded)
        panel.interact_advanced_box.setVisible(is_open)
        panel.interact_advanced_toggle.setText(
            "▼ 收起进阶防打扰与感知细项" if is_open else "▶ 展开进阶防打扰与感知细项（7 项）"
        )

    panel.interact_advanced_toggle.toggled.connect(_sync_interact_advanced_box)
    interact_box.addWidget(panel.interact_advanced_toggle)
    interact_box.addWidget(panel.interact_advanced_box)
    appearance_layout.addWidget(interact_card)

    weather_card, weather_box = panel._make_settings_card("节气、节日与当地天气", margins=(9, 8, 9, 8), spacing=5)
    panel.appearance_weather_card = weather_card
    panel.seasonal = QCheckBox("二十四节气动画、当日题字与四季微风")
    panel.seasonal.setChecked(bool(settings.get("seasonal", True)))
    panel.festivals = QCheckBox("节日当天自动换装，挂上限定装饰")
    panel.festivals.setChecked(bool(settings.get("festivals", True)))
    panel.local_weather = QCheckBox("跟随当地天气，降水时原地撑伞")
    panel.local_weather.setToolTip("普通晴天保持日常。白天晴或大部晴、气温达到 35°C 时，Miku 会拿团扇给自己扇风。")
    panel.local_weather.setChecked(bool(settings.get("local_weather", False)))
    for item in (panel.seasonal, panel.festivals, panel.local_weather):
        weather_box.addWidget(item)

    weather_form = panel._make_aligned_form(9)
    panel.weather_place = QLineEdit(str(settings.get("weather_place", "") or ""))
    panel.weather_place.setMinimumWidth(0)
    panel.weather_place.setMaxLength(100)
    panel.weather_place.setPlaceholderText("支持本地瞬时匹配中国省市区县（如 杭州余杭），或纬度, 经度")
    panel.weather_place.setEnabled(panel.local_weather.isChecked())
    panel.local_weather.toggled.connect(panel.weather_place.setEnabled)
    panel.weather_place.textChanged.connect(panel._update_weather_match_hint)
    panel._add_aligned_row(weather_form, "天气地点", panel.weather_place, 96)

    panel.weather_offline_hint = _AutoHeightLabel()
    panel.weather_offline_hint.setObjectName("hint")
    panel._update_weather_match_hint(panel.weather_place.text())
    panel._add_aligned_row(weather_form, "", panel.weather_offline_hint, 96)

    panel.weather_info = _AutoHeightLabel(panel.controller.ambience.status)
    panel.controller.ambience.status_changed.connect(panel._on_ambience_status_changed)
    attribution = QLabel('<a href="https://open-meteo.com/" style="color:#397e6e;text-decoration:none;">Open-Meteo</a>')
    attribution.setOpenExternalLinks(True)
    weather_status_row = QHBoxLayout()
    weather_status_row.setContentsMargins(0, 0, 0, 0)
    weather_status_row.setSpacing(8)
    weather_status_row.addWidget(panel.weather_info, 1)
    weather_status_row.addWidget(attribution, 0, Qt.AlignRight | Qt.AlignVCenter)
    panel._add_aligned_row(weather_form, "天气状态", weather_status_row, 96)

    panel.festival_choice = ElidedComboBox()
    panel.festival_choice.setAccessibleName("选择要试穿的节日服装")
    for key, label in FESTIVAL_NAMES.items():
        panel.festival_choice.addItem(label, key)
    panel._configure_compact_combo(panel.festival_choice, popup_min_width=180, min_chars=6)
    panel.festival_preview = QPushButton("试穿")
    panel.festival_preview.setObjectName("clearChip")
    panel.festival_preview.clicked.connect(lambda: panel.show_atmosphere(panel.festival_choice))
    outfit_row = QHBoxLayout()
    outfit_row.setSpacing(6)
    outfit_row.addWidget(panel.festival_choice, 1)
    outfit_row.addWidget(panel.festival_preview)
    panel._add_aligned_row(weather_form, "节日装扮", outfit_row, 96)

    panel.weather_choice = ElidedComboBox()
    panel.weather_choice.setAccessibleName("节气与天气预览场景")
    panel.weather_choice.setMaxVisibleItems(14)
    # The astronomical table starts in January. Browse the four seasons from 立春.
    year = list(TERM_NAMES)
    year = year[2:] + year[:2]
    for season, start in zip("春夏秋冬", range(0, 24, 6), strict=True):
        panel.add_preview_group(season + "季节气")
        for key in year[start : start + 6]:
            panel.weather_choice.addItem(TERM_NAMES[key] + " · " + TERM_MOTIFS[key], key)
    panel.add_preview_group("天气与四季微风")
    for label, key in (
        ("高温晴天 · 摇团扇", "heat"), ("多云 / 阴天", "cloudy"), ("大风", "wind"), ("雾天", "fog"),
        ("毛毛雨", "drizzle"), ("雨中静立撑伞", "rain"), ("大雨", "downpour"),
        ("雷雨", "thunder"), ("雷雨伴冰雹", "hail"), ("下雪 · 撑伞", "snow"),
        ("春日微风 · 樱瓣", "breeze_spring"), ("夏日微风 · 茉莉", "breeze_summer"),
        ("秋日微风 · 桂花", "breeze_autumn"), ("冬日微风 · 梅瓣", "breeze_winter"),
    ):
        panel.weather_choice.addItem(label, key)
    panel._configure_compact_combo(panel.weather_choice, popup_min_width=240, min_chars=6)
    nearby = panel.controller.ambience.nearby_term
    preferred = nearby if isinstance(nearby, str) and nearby in TERM_NAMES else "lichun"
    panel.weather_choice.setCurrentIndex(panel.weather_choice.findData(preferred))
    panel.weather_preview = QPushButton("预览")
    panel.weather_preview.setObjectName("clearChip")
    panel.weather_preview.clicked.connect(panel.preview_atmosphere)
    weather_row = QHBoxLayout()
    weather_row.setSpacing(6)
    weather_row.addWidget(panel.weather_choice, 1)
    weather_row.addWidget(panel.weather_preview)
    panel._add_aligned_row(weather_form, "节气与天气预览", weather_row, 96)
    weather_box.addLayout(weather_form)
    appearance_layout.addWidget(weather_card)
    appearance_layout.addStretch(1)
    return appearance_page


def _build_ai_tab(panel, settings: dict) -> QWidget:
    """构建「2. AI 对话与人设」页签。"""
    ai_page = QWidget()
    ai_layout = QVBoxLayout(ai_page)
    ai_layout.setContentsMargins(6, 6, 6, 8)
    ai_layout.setSpacing(8)

    ai_conn_card, ai_conn_box = panel._make_settings_card("对话连接与一键预设", margins=(9, 8, 9, 8), spacing=7)
    panel.ai_conn_card = ai_conn_card
    ai_top_form = panel._make_aligned_form(8)
    panel.chat_backend = ElidedComboBox()
    panel.chat_backend.setToolTip(CHAT_BACKEND_TOOLTIP)
    for key, label in CHAT_BACKENDS.items():
        panel.chat_backend.addItem(label, key)
    panel._configure_compact_combo(panel.chat_backend, popup_min_width=280, min_chars=8)
    cb_idx = panel.chat_backend.findData(settings.get("chat_backend", "auto"))
    panel.chat_backend.setCurrentIndex(max(0, cb_idx))
    panel._add_aligned_row(ai_top_form, "对话方式", panel.chat_backend, 78)
    ai_conn_box.addLayout(ai_top_form)

    # 一键服务商预设栏独占整行，避免在 450px 最小窗宽或 150% DPI 下挤裁右侧按钮
    preset_wrap = QWidget()
    preset_wrap.setMinimumWidth(0)
    preset_grid = QGridLayout(preset_wrap)
    preset_grid.setContentsMargins(0, 0, 0, 0)
    preset_grid.setSpacing(6)
    panel.api_preset_buttons = {}
    for idx, (pkey, spec) in enumerate(API_PROVIDER_PRESETS.items()):
        btn = QPushButton(spec["label"])
        btn.setObjectName("presetChip")
        btn.setMinimumWidth(0)
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        btn.setToolTip(f"填充 {spec['base_url']} 与 {spec['model']}（保留已有 API Key）")
        btn.clicked.connect(lambda _checked=False, key=pkey: panel.apply_api_preset(key))
        panel.api_preset_buttons[pkey] = btn
        preset_grid.addWidget(btn, idx // 3, idx % 3)
    ai_conn_box.addWidget(preset_wrap)

    panel._ai_form = ai_form = panel._make_aligned_form(9)
    panel.api_base_url = QLineEdit(str(settings.get("api_base_url", "") or ""))
    panel.api_base_url.setMinimumWidth(0)
    panel.api_base_url.setPlaceholderText("如 https://api.deepseek.com/v1（兼容 OpenAI 接口）")
    panel.api_base_url.textChanged.connect(lambda _t: panel._refresh_api_key_notice())
    panel._add_aligned_row(ai_form, "接口地址", panel.api_base_url, 78)

    panel.api_key = QLineEdit(str(settings.get("api_key", "") or ""))
    panel.api_key.setMinimumWidth(0)
    panel.api_key.setEchoMode(QLineEdit.Password)
    panel.api_key.setPlaceholderText("填写你的 API Key（本地 Ollama 可留空）")
    panel.api_key.textChanged.connect(lambda _t: panel._refresh_api_key_notice())
    panel.api_key_toggle = QPushButton("显示")
    panel.api_key_toggle.setObjectName("clearChip")
    panel.api_key_toggle.setCheckable(True)
    panel.api_key_toggle.toggled.connect(panel._toggle_api_key_visibility)
    api_key_row = QHBoxLayout()
    api_key_row.setSpacing(6)
    api_key_row.addWidget(panel.api_key, 1)
    api_key_row.addWidget(panel.api_key_toggle)
    panel._add_aligned_row(ai_form, "接口密钥", api_key_row, 78)

    panel.api_key_notice = _AutoHeightLabel()
    panel._add_aligned_row(ai_form, "", panel.api_key_notice, 78)
    panel._set_form_row_visible(panel._ai_form, panel.api_key_notice, False)

    panel.api_model = QLineEdit(str(settings.get("api_model", "") or ""))
    panel.api_model.setMinimumWidth(0)
    panel.api_model.setPlaceholderText("如 deepseek-chat / gpt-4o-mini / qwen-plus")
    panel.fetch_models_button = QPushButton("拉取")
    panel.fetch_models_button.setObjectName("clearChip")
    panel.fetch_models_button.setToolTip("从当前接口拉取可用模型列表并一键选择")
    panel.fetch_models_button.clicked.connect(panel.fetch_available_models)
    model_row = QHBoxLayout()
    model_row.setSpacing(6)
    model_row.addWidget(panel.api_model, 1)
    model_row.addWidget(panel.fetch_models_button)
    panel._add_aligned_row(ai_form, "模型名称", model_row, 78)
    ai_conn_box.addLayout(ai_form)

    # 独占一行避免在 450px–490px 宽度与 150% DPI 下撑爆双列 QFormLayout
    panel.api_stream = QCheckBox("逐字打字机回复（边生成边展示）")
    panel.api_stream.setToolTip("开启后，AI 回复会边生成边逐字展示打字机预览，减少等待感。")
    panel.api_stream.setChecked(bool(settings.get("api_stream", True)))
    ai_conn_box.addWidget(panel.api_stream)
    ai_layout.addWidget(ai_conn_card)

    ai_persona_card, ai_persona_box = panel._make_settings_card("人设与扩展目录", margins=(9, 8, 9, 8), spacing=7)
    panel.ai_persona_card = ai_persona_card
    # 一键人设风格 Chip（独占整行 4 列均分，450px 最小窗宽下零横向溢出）
    persona_wrap = QWidget()
    persona_wrap.setMinimumWidth(0)
    persona_grid = QGridLayout(persona_wrap)
    persona_grid.setContentsMargins(0, 0, 0, 0)
    persona_grid.setSpacing(5)
    panel.persona_preset_buttons = {}
    panel._active_persona_preset = ""
    for idx, (pkey, spec) in enumerate(PERSONA_PRESETS.items()):
        btn = QPushButton(spec["label"])
        btn.setObjectName("presetChip")
        btn.setMinimumWidth(0)
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        btn.setStyleSheet("padding: 4px 4px; font-size: 11px;")
        btn.setToolTip(f"填入「{spec['label']}」人设模板")
        btn.clicked.connect(lambda _checked=False, key=pkey: panel.apply_persona_preset(key))
        panel.persona_preset_buttons[pkey] = btn
        persona_grid.addWidget(btn, 0, idx)
    ai_persona_box.addWidget(persona_wrap)

    ai_extra_form = panel._make_aligned_form(9)
    panel.user_address_name = QLineEdit(str(settings.get("user_address_name", "你") or "你"))
    panel.user_address_name.setMinimumWidth(0)
    panel.user_address_name.setMaxLength(8)
    panel.user_address_name.setPlaceholderText("默认「你」，可选 Master 或 1–8 字昵称")
    addr_row = QHBoxLayout()
    addr_row.setSpacing(5)
    addr_row.addWidget(panel.user_address_name, 1)
    for preset_addr in ("你", "Master"):
        ab = QPushButton(preset_addr)
        ab.setObjectName("clearChip")
        ab.setToolTip(f"设为「{preset_addr}」")
        ab.clicked.connect(lambda _c=False, v=preset_addr, p=panel: p.user_address_name.setText(v))
        addr_row.addWidget(ab)
    panel._add_aligned_row(ai_extra_form, "称呼我为", addr_row, 78)

    panel.api_system_prompt = _MultilineTextCompat(str(settings.get("api_system_prompt", "") or ""))
    panel.api_system_prompt.setMinimumWidth(0)
    panel.api_system_prompt.setPlaceholderText("留空使用默认初音未来桌面伙伴人设（支持多行编写称呼、语气与背景设定）")
    panel._add_aligned_row(ai_extra_form, "自定义人设", panel.api_system_prompt, 78)

    panel.sticker_dir = QLineEdit(str(settings.get("sticker_dir", "") or ""))
    panel.sticker_dir.setMinimumWidth(0)
    panel.sticker_dir.setPlaceholderText("留空自动使用内置「表情包」目录，也可自选文件夹")
    panel.sticker_browse = QPushButton("浏览")
    panel.sticker_browse.setObjectName("clearChip")
    panel.sticker_browse.clicked.connect(panel._browse_sticker_dir)
    sticker_row = QHBoxLayout()
    sticker_row.setSpacing(6)
    sticker_row.addWidget(panel.sticker_dir, 1)
    sticker_row.addWidget(panel.sticker_browse)
    panel._add_aligned_row(ai_extra_form, "表情包目录", sticker_row, 78)

    panel.bot_path = QLineEdit(str(settings.get("bot_root", "") or ""))
    panel.bot_path.setMinimumWidth(0)
    panel.bot_path.setPlaceholderText("可选：仅使用本地 Miku_bot 后端时填写")
    panel.bot_browse = QPushButton("浏览")
    panel.bot_browse.setObjectName("clearChip")
    panel.bot_browse.clicked.connect(panel._browse_bot_root)
    bot_row = QHBoxLayout()
    bot_row.setSpacing(6)
    bot_row.addWidget(panel.bot_path, 1)
    bot_row.addWidget(panel.bot_browse)
    panel._add_aligned_row(ai_extra_form, "机器人目录", bot_row, 78)
    ai_persona_box.addLayout(ai_extra_form)

    panel.memory_embedding_enabled = QCheckBox("手账语义向量检索")
    panel.memory_embedding_enabled.setToolTip(
        "默认关闭；开启后将复用当前对话 API 平台调用 /v1/embeddings 增强手账语义回忆，失败自动降级本地检索。"
    )
    panel.memory_embedding_enabled.setChecked(bool(settings.get("memory_embedding_enabled", False)))
    ai_persona_box.addWidget(panel.memory_embedding_enabled)

    panel.memory_embedding_box = QWidget()
    panel.memory_embedding_box.setMinimumWidth(0)
    emb_box_layout = QVBoxLayout(panel.memory_embedding_box)
    emb_box_layout.setContentsMargins(0, 0, 0, 0)
    emb_box_layout.setSpacing(0)
    emb_form = panel._make_aligned_form(6)
    panel.memory_embedding_model = QLineEdit(str(settings.get("memory_embedding_model", "") or ""))
    panel.memory_embedding_model.setMinimumWidth(0)
    panel.memory_embedding_model.setMaxLength(160)
    panel.memory_embedding_model.setPlaceholderText("可选：留空按平台自动选模型（如 text-embedding-3-small）")
    panel._add_aligned_row(emb_form, "向量模型", panel.memory_embedding_model, 78)
    emb_box_layout.addLayout(emb_form)
    panel.memory_embedding_box.setVisible(panel.memory_embedding_enabled.isChecked())
    panel.memory_embedding_enabled.toggled.connect(lambda _c=False, p=panel: sync_memory_embedding_fields(p))
    ai_persona_box.addWidget(panel.memory_embedding_box)

    ai_note = QLabel("通用对话 API 兼容 DeepSeek / OpenAI / 通义千问 / 硅基流动 / 本地 Ollama 等，密钥仅经系统加密保存在本机 data/settings.json。")
    ai_note.setObjectName("hint")
    ai_note.setWordWrap(True)
    ai_persona_box.addWidget(ai_note)
    ai_layout.addWidget(ai_persona_card)
    ai_layout.addStretch(1)
    return ai_page


def _build_media_tab(panel, settings: dict) -> QWidget:
    """构建「3. 音乐与白噪音」页签（紧凑排布以保障 490x690 下零垂直滚动条）。"""
    media_page = QWidget()
    media_layout = QVBoxLayout(media_page)
    media_layout.setContentsMargins(6, 1, 6, 1)
    media_layout.setSpacing(3)

    music_card, music_box = panel._make_settings_card("音乐播放联动", margins=(9, 3, 9, 3), spacing=1)
    panel.media_music_card = music_card
    music_form = panel._make_aligned_form(2)
    panel.music_source = ElidedComboBox()
    panel.music_source.setAccessibleName("选择音乐联动来源")
    panel.music_source.setToolTip("自动识别 QQ 音乐、网易云音乐、酷狗、Spotify 及主流音乐播放器的播放状态与歌名。")
    for key, label in MUSIC_SOURCES.items():
        panel.music_source.addItem(_MUSIC_SOURCE_LABELS.get(key, label), key)
    panel._configure_compact_combo(panel.music_source, popup_min_width=260, min_chars=8)
    ms_idx = panel.music_source.findData(settings.get("music_source", "all"))
    panel.music_source.setCurrentIndex(max(0, ms_idx))
    panel._add_aligned_row(music_form, "音乐联动来源", panel.music_source, 84)

    panel.qq_music_path = QLineEdit(str(settings.get("qq_music_path", "") or ""))
    panel.qq_music_path.setMinimumWidth(0)
    panel.qq_music_path.setPlaceholderText("留空自动查找；若未识别请选择 QQMusic.exe")
    panel.qq_music_browse = QPushButton("浏览")
    panel.qq_music_browse.setObjectName("clearChip")
    panel.qq_music_browse.clicked.connect(panel._browse_qq_music)
    qq_row = QHBoxLayout()
    qq_row.setSpacing(6)
    qq_row.addWidget(panel.qq_music_path, 1)
    qq_row.addWidget(panel.qq_music_browse)
    panel._add_aligned_row(music_form, "QQ 音乐路径", qq_row, 84)

    panel.qq_playlist_name = QLineEdit(str(settings.get("qq_playlist_name", "Miku") or "Miku"))
    panel.qq_playlist_name.setMinimumWidth(0)
    panel.qq_playlist_name.setMaxLength(60)
    panel.qq_playlist_name.setPlaceholderText("点唱时打开的自建歌单名，默认 Miku")
    panel._add_aligned_row(music_form, "QQ 音乐歌单", panel.qq_playlist_name, 84)
    music_box.addLayout(music_form)

    panel.music_beat_reactive = QCheckBox("音乐鼓点实时踩点（WASAPI 本地分析）")
    panel.music_beat_reactive.setStyleSheet("padding: 0px 0;")
    panel.music_beat_reactive.setToolTip("唱歌模式播放外部音乐时，在本地实时分析低频鼓点律动，不录制不上传任何音频。")
    panel.music_beat_reactive.setChecked(bool(settings.get("music_beat_reactive", True)))
    music_box.addWidget(panel.music_beat_reactive)

    panel.music_browser_smtc = QCheckBox("识别浏览器网页音乐（默认关闭）")
    panel.music_browser_smtc.setStyleSheet("padding: 0px 0;")
    panel.music_browser_smtc.setToolTip(
        "默认关闭以避免刷视频误触发唱歌模式；开启后可识别 B站、网易云/QQ 音乐网页版等浏览器音频播放状态。"
    )
    panel.music_browser_smtc.setChecked(bool(settings.get("music_browser_smtc", False)))
    music_box.addWidget(panel.music_browser_smtc)
    media_layout.addWidget(music_card)

    audio_card, audio_box = panel._make_settings_card("专注白噪音与微音效", margins=(9, 3, 9, 3), spacing=1)
    panel.media_audio_card = audio_card
    audio_form = panel._make_aligned_form(2)
    panel.focus_ambient = ElidedComboBox()
    panel.focus_ambient.setAccessibleName("选择专注白噪音")
    for key, label in AMBIENT_LABELS.items():
        panel.focus_ambient.addItem(label, key)
    panel._configure_compact_combo(panel.focus_ambient, popup_min_width=220, min_chars=8)
    amb_idx = panel.focus_ambient.findData(settings.get("focus_ambient", "off"))
    panel.focus_ambient.setCurrentIndex(max(0, amb_idx))
    panel._add_aligned_row(audio_form, "专注白噪音", panel.focus_ambient, 84)

    init_amb_vol = max(0, min(100, int(settings.get("focus_ambient_volume", 35))))
    panel.focus_ambient_volume_slider = QSlider(Qt.Horizontal)
    panel.focus_ambient_volume_slider.setRange(0, 100)
    panel.focus_ambient_volume_slider.setValue(init_amb_vol)
    panel.focus_ambient_volume = QSpinBox()
    panel.focus_ambient_volume.setRange(0, 100)
    panel.focus_ambient_volume.setSuffix("%")
    panel.focus_ambient_volume.setValue(init_amb_vol)
    panel.focus_ambient_volume_slider.valueChanged.connect(panel._sync_ambient_vol_from_slider)
    panel.focus_ambient_volume.valueChanged.connect(panel._sync_ambient_vol_from_spin)
    amb_vol_row = QHBoxLayout()
    amb_vol_row.setSpacing(8)
    amb_vol_row.addWidget(panel.focus_ambient_volume_slider, 1)
    amb_vol_row.addWidget(panel.focus_ambient_volume)
    panel._add_aligned_row(audio_form, "白噪音音量", amb_vol_row, 84)
    audio_box.addLayout(audio_form)

    panel.ui_sfx = QCheckBox("启用治愈微音效（风铃 / 摇签 / 提示音）")
    panel.ui_sfx.setStyleSheet("padding: 0px 0;")
    panel.ui_sfx.setToolTip("番茄钟结束、日程提醒、摇签抽花笺与投喂时播放轻柔微音效。")
    panel.ui_sfx.setChecked(bool(settings.get("ui_sfx", True)))
    audio_box.addWidget(panel.ui_sfx)

    media_note = QLabel("主流音乐自动识别（浏览器网页可按需开启）；多轨混音与配方可在专注计时窗口调配。")
    media_note.setObjectName("hint")
    media_note.setStyleSheet("font-size: 11px; color: #7a918b;")
    media_note.setWordWrap(True)
    audio_box.addWidget(media_note)
    media_layout.addWidget(audio_card)
    media_layout.addStretch(1)
    return media_page


def _build_schedule_tab(panel, settings: dict) -> QWidget:
    """构建「4. 作息与快捷键」页签。"""
    schedule_page = QWidget()
    schedule_layout = QVBoxLayout(schedule_page)
    schedule_layout.setContentsMargins(6, 6, 6, 8)
    schedule_layout.setSpacing(8)

    rhythm_card, rhythm_box = panel._make_settings_card("陪伴节奏与作息", margins=(9, 8, 9, 8), spacing=5)
    panel.schedule_rhythm_card = rhythm_card
    panel.proactive = QCheckBox("主动搭话、回来时打招呼")
    panel.proactive.setChecked(bool(settings.get("proactive", True)))
    panel.proactive_chat = QCheckBox("定时随机搭话")
    panel.proactive_chat.setToolTip("按下方「主动频率」在桌面空闲时主动找你聊几句。")
    panel.proactive_chat.setChecked(bool(settings.get("proactive_chat", True)))
    panel.proactive_return = QCheckBox("离开回来打招呼")
    panel.proactive_return.setToolTip("离开电脑一段时间后重新回来操作时，轻声欢迎你回来。")
    panel.proactive_return.setChecked(bool(settings.get("proactive_return", True)))
    proactive_sub_row = QHBoxLayout()
    proactive_sub_row.setContentsMargins(18, 0, 0, 0)
    proactive_sub_row.setSpacing(12)
    proactive_sub_row.addWidget(panel.proactive_chat)
    proactive_sub_row.addWidget(panel.proactive_return)
    proactive_sub_row.addStretch(1)

    quiet_enabled, quiet_start, quiet_end = _parse_quiet_hours(settings.get("quiet_hours"))
    panel.quiet = QCheckBox("深夜安静陪伴（勿扰时段）")
    panel.quiet.setToolTip("开启后在下方设置的起止小时内暂停主动搭话与语音打扰，支持跨零点（如 23 时至 08 时）。")
    panel.quiet.setChecked(quiet_enabled)
    rhythm_box.addWidget(panel.proactive)
    rhythm_box.addLayout(proactive_sub_row)
    rhythm_box.addWidget(panel.quiet)

    schedule_form = panel._make_aligned_form(9)
    panel._schedule_form = schedule_form
    panel.quiet_start_spin = _HourSpinBox()
    panel.quiet_start_spin.setValue(quiet_start)
    panel.quiet_start_spin.setEnabled(quiet_enabled)
    panel.quiet_start_spin.setToolTip("深夜勿扰开始小时（0–23 时，支持跨零点）")
    panel.quiet_end_spin = _HourSpinBox()
    panel.quiet_end_spin.setValue(quiet_end)
    panel.quiet_end_spin.setEnabled(quiet_enabled)
    panel.quiet_end_spin.setToolTip("深夜勿扰结束小时（0–23 时，不含该整点）")
    panel.quiet.toggled.connect(panel.quiet_start_spin.setEnabled)
    panel.quiet.toggled.connect(panel.quiet_end_spin.setEnabled)
    quiet_range_row = QHBoxLayout()
    quiet_range_row.setContentsMargins(0, 0, 0, 0)
    quiet_range_row.setSpacing(6)
    quiet_range_row.addWidget(panel.quiet_start_spin)
    quiet_range_row.addWidget(QLabel("至"))
    quiet_range_row.addWidget(panel.quiet_end_spin)
    quiet_range_row.addStretch(1)
    panel._add_aligned_row(schedule_form, "勿扰时段", quiet_range_row, 84)
    panel.startup_greeting = ElidedComboBox()
    for label, value in (("简短问候 · 重开时只挥手", "natural"), ("只挥手，不说话", "wave"), ("安静出现", "silent")):
        panel.startup_greeting.addItem(label, value)
    panel._configure_compact_combo(panel.startup_greeting, popup_min_width=220, min_chars=8)
    sg_idx = panel.startup_greeting.findData(settings.get("startup_greeting", "natural"))
    panel.startup_greeting.setCurrentIndex(max(0, sg_idx))
    panel._add_aligned_row(schedule_form, "启动时", panel.startup_greeting, 84)

    panel.autonomy_pace = ElidedComboBox()
    panel.autonomy_pace.setAccessibleName("选择动作活跃度")
    panel.autonomy_pace.setToolTip("控制日常漫步、闲暇小动作、抱 fufu 与桌面自发互动频率；不影响手动点播与聊天回应。")
    for key, label in _autonomy_paces().items():
        panel.autonomy_pace.addItem(label, key)
    panel._configure_compact_combo(panel.autonomy_pace, popup_min_width=220, min_chars=8)
    pace_idx = panel.autonomy_pace.findData(str(settings.get("autonomy_pace", "balanced") or "balanced").strip().lower())
    if pace_idx < 0:
        pace_idx = panel.autonomy_pace.findData("balanced")
    panel.autonomy_pace.setCurrentIndex(max(0, pace_idx))
    panel._add_aligned_row(schedule_form, "动作活跃度", panel.autonomy_pace, 84)

    panel.frequency = ElidedComboBox()
    panel.frequency.setAccessibleName("选择主动搭话频率")
    for label, _bounds in FREQUENCY_PRESETS:
        panel.frequency.addItem(label)
    panel._configure_compact_combo(panel.frequency, popup_min_width=220, min_chars=8)
    try:
        interval_min = max(1, min(180, int(settings.get("interval_min", 18))))
    except (TypeError, ValueError):
        interval_min = 18
    try:
        interval_max = max(interval_min, min(240, int(settings.get("interval_max", 35))))
    except (TypeError, ValueError):
        interval_max = max(interval_min, 35)
    panel.frequency.setCurrentIndex(frequency_index_for_intervals(interval_min, interval_max))
    panel._add_aligned_row(schedule_form, "主动频率", panel.frequency, 84)

    panel.custom_interval_row = QWidget()
    panel.custom_interval_row.setMinimumWidth(0)
    custom_interval_layout = QHBoxLayout(panel.custom_interval_row)
    custom_interval_layout.setContentsMargins(0, 0, 0, 0)
    custom_interval_layout.setSpacing(4)
    panel.interval_min_spin = _MinuteSpinBox(1, 180)
    panel.interval_min_spin.setToolTip("自定义主动搭话最短间隔（1–180 分钟）")
    panel.interval_min_spin.setValue(interval_min)
    panel.interval_max_spin = _MinuteSpinBox(1, 240)
    panel.interval_max_spin.setToolTip("自定义主动搭话最长间隔（1–240 分钟）")
    panel.interval_max_spin.setValue(interval_max)
    custom_interval_layout.addWidget(panel.interval_min_spin)
    custom_interval_layout.addWidget(QLabel("至"))
    custom_interval_layout.addWidget(panel.interval_max_spin)
    custom_interval_layout.addStretch(1)
    panel._add_aligned_row(schedule_form, "自定义间隔", panel.custom_interval_row, 84)

    def _on_interval_min_changed(val: int) -> None:
        if panel.interval_max_spin.value() < val:
            panel.interval_max_spin.setValue(val)

    def _on_interval_max_changed(val: int) -> None:
        if panel.interval_min_spin.value() > val:
            panel.interval_min_spin.setValue(min(val, panel.interval_min_spin.maximum()))

    def _sync_proactive_rhythm_controls(*_args) -> None:
        proactive_on = bool(panel.proactive.isChecked())
        panel.proactive_chat.setEnabled(proactive_on)
        panel.proactive_return.setEnabled(proactive_on)
        freq_enabled = proactive_on and bool(panel.proactive_chat.isChecked())
        panel.frequency.setEnabled(freq_enabled)
        is_custom = panel.frequency.currentIndex() == CUSTOM_FREQUENCY_INDEX
        panel._set_form_row_visible(schedule_form, panel.custom_interval_row, is_custom)
        panel.interval_min_spin.setEnabled(freq_enabled)
        panel.interval_max_spin.setEnabled(freq_enabled)

    panel._sync_proactive_rhythm_controls = _sync_proactive_rhythm_controls
    panel.interval_min_spin.valueChanged.connect(_on_interval_min_changed)
    panel.interval_max_spin.valueChanged.connect(_on_interval_max_changed)
    panel.proactive.toggled.connect(_sync_proactive_rhythm_controls)
    panel.proactive_chat.toggled.connect(_sync_proactive_rhythm_controls)
    panel.frequency.currentIndexChanged.connect(_sync_proactive_rhythm_controls)
    _sync_proactive_rhythm_controls()

    panel.break_time = QSpinBox()
    panel.break_time.setRange(0, 180)
    panel.break_time.setSpecialValueText("关闭")
    panel.break_time.setSuffix(" 分钟")
    panel.break_time.setValue(int(settings.get("break_after_minutes", 50)))
    panel._add_aligned_row(schedule_form, "久坐提醒", panel.break_time, 84)

    panel.focus_minutes = QSpinBox()
    panel.focus_minutes.setRange(1, 240)
    panel.focus_minutes.setSuffix(" 分钟")
    panel.focus_minutes.setValue(int(settings.get("focus_minutes", 25)))
    panel._add_aligned_row(schedule_form, "番茄钟专注", panel.focus_minutes, 84)

    panel.short_break_minutes = QSpinBox()
    panel.short_break_minutes.setRange(1, 240)
    panel.short_break_minutes.setSuffix(" 分钟")
    panel.short_break_minutes.setValue(int(settings.get("short_break_minutes", 5)))
    panel._add_aligned_row(schedule_form, "番茄钟短休", panel.short_break_minutes, 84)

    panel.long_break_minutes = QSpinBox()
    panel.long_break_minutes.setRange(1, 240)
    panel.long_break_minutes.setSuffix(" 分钟")
    panel.long_break_minutes.setValue(int(settings.get("long_break_minutes", 15)))
    panel._add_aligned_row(schedule_form, "番茄钟长休", panel.long_break_minutes, 84)
    rhythm_box.addLayout(schedule_form)

    # 专注书桌摆件自由陈列（已解锁档位可随时自由显示/隐藏，2×2 紧凑排布 450px 零溢出）
    prop_label = QLabel("书桌摆件自由陈列（取消勾选可隐藏对应已解锁摆件）")
    prop_label.setObjectName("hint")
    prop_label.setWordWrap(True)
    rhythm_box.addWidget(prop_label)
    prop_grid = QGridLayout()
    prop_grid.setContentsMargins(0, 0, 0, 0)
    prop_grid.setHorizontalSpacing(10)
    prop_grid.setVerticalSpacing(4)
    hidden_set = set(settings.get("focus_desk_props_hidden") or ())
    panel.desk_prop_checks = {}
    for p_idx, (p_key, p_name) in enumerate((
        ("tea_cup", "青瓷茶盏 (5h)"),
        ("pen_holder", "青瓷笔筒 (15h)"),
        ("succulent", "桌面多肉 (30h)"),
        ("vinyl_player", "黑胶唱机 (60h)"),
    )):
        cb = QCheckBox(p_name)
        cb.setChecked(p_key not in hidden_set)
        panel.desk_prop_checks[p_key] = cb
        prop_grid.addWidget(cb, p_idx // 2, p_idx % 2)
    rhythm_box.addLayout(prop_grid)
    schedule_layout.addWidget(rhythm_card)

    hotkey_card, hotkey_box = panel._make_settings_card("全局快捷键（点击按键直接录制）", margins=(9, 8, 9, 8), spacing=6)
    panel.schedule_hotkey_card = hotkey_card
    hotkey_form = panel._make_aligned_form(9)
    panel.chat_hotkey = _HotkeySequenceEdit(settings.get("chat_hotkey", "Ctrl+Alt+M"))
    panel.chat_hotkey.setMaxLength(32)
    panel.chat_hotkey.setPlaceholderText("点击按下组合键，如 Ctrl+Alt+M，清除关闭")
    panel._add_aligned_row(hotkey_form, "聊天快捷键", panel.chat_hotkey, 96)

    panel.work_hotkey = _HotkeySequenceEdit(settings.get("work_hotkey", "Ctrl+Alt+P"))
    panel.work_hotkey.setMaxLength(32)
    panel.work_hotkey.setPlaceholderText("点击按下组合键，如 Ctrl+Alt+P，清除关闭")
    panel._add_aligned_row(hotkey_form, "穿透模式快捷键", panel.work_hotkey, 96)

    panel.ptt_hotkey = _HotkeySequenceEdit(settings.get("ptt_hotkey", "Alt+V"))
    panel.ptt_hotkey.setMaxLength(32)
    panel.ptt_hotkey.setPlaceholderText("点击按下组合键，如 Alt+V，清除关闭")
    panel._add_aligned_row(hotkey_form, "按住说话快捷键", panel.ptt_hotkey, 96)

    panel.hotkey_info = _AutoHeightLabel()
    panel.hotkey_info.setObjectName("hint")
    panel._add_aligned_row(hotkey_form, "快捷键状态", panel.hotkey_info, 96)
    hotkey_box.addLayout(hotkey_form)

    schedule_note = QLabel("主动频率为随机间隔；离开电脑、专注计时或深夜勿扰时段会自动暂停打扰。")
    schedule_note.setObjectName("hint")
    schedule_note.setWordWrap(True)
    hotkey_box.addWidget(schedule_note)
    schedule_layout.addWidget(hotkey_card)

    diag_card, diag_box = panel._make_settings_card("档案备份、补丁更新与诊断", margins=(9, 7, 9, 7), spacing=6)
    panel.schedule_diag_card = diag_card
    ops_row = QHBoxLayout()
    ops_row.setContentsMargins(0, 0, 0, 0)
    ops_row.setSpacing(6)
    panel.profile_backup_button = QPushButton("伴侣档案备份与迁徙")
    panel.profile_backup_button.setObjectName("clearChip")
    panel.profile_backup_button.setToolTip("一键导出或跨机还原手账、聊天、图鉴、周记、日程与歌单（自动脱敏本机加密密钥）")
    panel.profile_backup_button.clicked.connect(lambda _c=False, p=panel: _on_open_profile_backup_clicked(p))
    panel.patch_update_button = QPushButton("导入增量补丁更新")
    panel.patch_update_button.setObjectName("clearChip")
    panel.patch_update_button.setToolTip("便携版 EXE 可导入增量补丁包自动校验、原子升级并重启（绝不触碰 data/ 目录）")
    panel.patch_update_button.clicked.connect(lambda _c=False, p=panel: _on_open_patch_updater_clicked(p))
    ops_row.addWidget(panel.profile_backup_button)
    ops_row.addWidget(panel.patch_update_button)
    ops_row.addStretch(1)
    diag_box.addLayout(ops_row)

    diag_row = QHBoxLayout()
    diag_row.setContentsMargins(0, 0, 0, 0)
    diag_row.setSpacing(8)
    panel.export_diag_button = QPushButton("导出诊断包")
    panel.export_diag_button.setObjectName("clearChip")
    panel.export_diag_button.setToolTip(
        "导出已自动脱敏的运行日志、数据库健康与本机服务状态 ZIP（不含密钥、路径与聊天正文）"
    )
    panel.export_diag_button.clicked.connect(lambda _c=False, p=panel: _on_export_diag_clicked(p))
    panel.export_diag_status = _AutoHeightLabel("仅含脱敏日志与状态摘要，不含密钥与聊天内容。")
    panel.export_diag_status.setObjectName("hint")
    diag_row.addWidget(panel.export_diag_button, 0, Qt.AlignVCenter)
    diag_row.addWidget(panel.export_diag_status, 1, Qt.AlignVCenter)
    diag_box.addLayout(diag_row)
    install_no_wheel_guard(diag_card)
    schedule_layout.addWidget(diag_card)
    schedule_layout.addStretch(1)
    return schedule_page


def _build_voice_tab(panel, settings: dict, *, has_voice_pack: bool = True) -> QWidget:
    """构建「5. 初音语音」页签（通用音量、离线语音包、实时 TTS 与 PTT ASR）。"""
    voice_page = QWidget()
    voice_layout = QVBoxLayout(voice_page)
    voice_layout.setContentsMargins(6, 6, 6, 8)
    voice_layout.setSpacing(8)

    # ① 通用语音音量
    vol_card, vol_box = panel._make_settings_card("通用语音音量", margins=(9, 8, 9, 8), spacing=5)
    panel.voice_vol_card = vol_card
    voice_vol_form = panel._make_aligned_form(6)
    init_vol = max(0, min(100, int(settings.get("volume", 65))))
    panel.volume_slider = QSlider(Qt.Horizontal)
    panel.volume_slider.setRange(0, 100)
    panel.volume_slider.setValue(init_vol)
    panel.volume = QSpinBox()
    panel.volume.setRange(0, 100)
    panel.volume.setSuffix("%")
    panel.volume.setValue(init_vol)
    panel.volume_slider.valueChanged.connect(panel._sync_volume_from_slider)
    panel.volume.valueChanged.connect(panel._sync_volume_from_spin)
    vol_row = QHBoxLayout()
    vol_row.setSpacing(8)
    vol_row.addWidget(panel.volume_slider, 1)
    vol_row.addWidget(panel.volume)
    panel._add_aligned_row(voice_vol_form, "语音音量", vol_row, 80)
    vol_box.addLayout(voice_vol_form)

    voice_vol_hint = QLabel("遵守静音与深夜勿扰设置，新语音播放时自动打断上一条。")
    voice_vol_hint.setObjectName("hint")
    voice_vol_hint.setWordWrap(True)
    vol_box.addWidget(voice_vol_hint)
    voice_layout.addWidget(vol_card)

    # ② 区块一：内置离线初音语音包（与实时 TTS 完全解耦）
    pack_card, pack_box = panel._make_settings_card("内置离线初音语音包", margins=(9, 8, 9, 8), spacing=5)
    panel.voice_pack_card = pack_card
    panel.voice_pack_enabled = QCheckBox("启用内置初音陪伴语音包（离线零延迟）")
    panel.voice_pack_enabled.setChecked(bool(settings.get("voice_pack_enabled", True)))
    pack_box.addWidget(panel.voice_pack_enabled)

    panel.voice_pack_test_button = QPushButton("试听语音包")
    panel.voice_pack_test_button.setObjectName("clearChip")
    panel.voice_pack_test_button.clicked.connect(panel._on_voice_pack_preview_clicked)
    voice_pack_btn_row = QHBoxLayout()
    voice_pack_btn_row.setSpacing(8)
    voice_pack_btn_row.addWidget(panel.voice_pack_test_button)
    voice_pack_btn_row.addStretch(1)
    pack_box.addLayout(voice_pack_btn_row)

    voice_pack_hint = QLabel("涵盖 72 句早中晚、摸头、投喂、番茄钟、求签、切歌、提醒与里程碑高频语音，零显卡零额度。")
    voice_pack_hint.setObjectName("hint")
    voice_pack_hint.setWordWrap(True)
    pack_box.addWidget(voice_pack_hint)
    if not has_voice_pack:
        pack_card.hide()
    voice_layout.addWidget(pack_card)

    # ③ 区块二：实时动态 TTS（AI 自由聊天朗读）
    tts_card, tts_box = panel._make_settings_card("实时动态 TTS（AI 自由聊天朗读）", margins=(9, 8, 9, 8), spacing=6)
    panel.voice_tts_card = tts_card
    reuse_quick_row = QHBoxLayout()
    reuse_quick_row.setContentsMargins(0, 0, 0, 0)
    reuse_quick_row.setSpacing(6)
    panel.voice_reuse_chat_api_button = QPushButton("一键复用对话 API 配置")
    panel.voice_reuse_chat_api_button.setObjectName("clearChip")
    panel.voice_reuse_chat_api_button.setToolTip(
        "自动识别「对话人设」平台（OpenAI / 硅基流动 / 兼容中转），联动在线 TTS 与 ASR 端点，运行时动态复用密钥零拷贝。"
    )
    panel.voice_reuse_chat_api_button.clicked.connect(lambda _c=False, p=panel: apply_voice_reuse_chat_api(p))
    reuse_quick_row.addWidget(panel.voice_reuse_chat_api_button)
    reuse_quick_row.addStretch(1)
    tts_box.addLayout(reuse_quick_row)

    tts_mode_form = panel._make_aligned_form(8)
    panel.tts_mode = ElidedComboBox()
    panel.tts_mode.setAccessibleName("选择实时动态 TTS 模式")
    for key in ("off", "local", "api"):
        panel.tts_mode.addItem(TTS_MODES.get(key, _FALLBACK_TTS_MODES[key]), key)
    panel._configure_compact_combo(panel.tts_mode, popup_min_width=240, min_chars=8)
    tts_mode_idx = panel.tts_mode.findData(settings.get("tts_mode", "off"))
    panel.tts_mode.setCurrentIndex(max(0, tts_mode_idx))
    panel._add_aligned_row(tts_mode_form, "实时朗读", panel.tts_mode, 80)
    tts_box.addLayout(tts_mode_form)

    # 本机离线初音 TTS 子容器
    panel.tts_local_box = QWidget()
    panel.tts_local_box.setMinimumWidth(0)
    local_layout = QVBoxLayout(panel.tts_local_box)
    local_layout.setContentsMargins(0, 2, 0, 2)
    local_layout.setSpacing(8)
    local_form = panel._make_aligned_form(8)

    panel.tts_local_url = QLineEdit(str(settings.get("tts_local_url", DEFAULT_LOCAL_TTS_URL) or DEFAULT_LOCAL_TTS_URL))
    panel.tts_local_url.setMinimumWidth(0)
    panel.tts_local_url.setPlaceholderText("默认 http://127.0.0.1:9880")
    panel._add_aligned_row(local_form, "服务地址", panel.tts_local_url, 80)

    panel.tts_local_service_dir = QLineEdit(str(settings.get("tts_local_service_dir", "") or ""))
    panel.tts_local_service_dir.setMinimumWidth(0)
    panel.tts_local_service_dir.setPlaceholderText("可选：含 local_tts_server.py 的目录，开启时自动静默启停")
    panel.tts_local_service_browse = QPushButton("浏览")
    panel.tts_local_service_browse.setObjectName("clearChip")
    panel.tts_local_service_browse.clicked.connect(panel._browse_tts_local_service_dir)
    local_dir_row = QHBoxLayout()
    local_dir_row.setSpacing(6)
    local_dir_row.addWidget(panel.tts_local_service_dir, 1)
    local_dir_row.addWidget(panel.tts_local_service_browse)
    panel._add_aligned_row(local_form, "服务目录", local_dir_row, 80)

    panel.tts_local_mood = ElidedComboBox()
    panel.tts_local_mood.setAccessibleName("选择本机初音音色")
    for key in ("auto", "default", "pure", "miku", "lively", "gentle"):
        panel.tts_local_mood.addItem(TTS_LOCAL_MOODS.get(key, _FALLBACK_TTS_LOCAL_MOODS[key]), key)
    panel._configure_compact_combo(panel.tts_local_mood, popup_min_width=220, min_chars=8)
    mood_idx = panel.tts_local_mood.findData(settings.get("tts_local_mood", "auto"))
    panel.tts_local_mood.setCurrentIndex(max(0, mood_idx))
    panel._add_aligned_row(local_form, "初音音色", panel.tts_local_mood, 80)

    try:
        init_tts_speed = float(settings.get("tts_local_speed", 0.98))
    except (TypeError, ValueError):
        init_tts_speed = 0.98
    init_tts_speed = max(0.65, min(1.35, round(init_tts_speed, 2)))
    panel.tts_local_speed_slider = QSlider(Qt.Horizontal)
    panel.tts_local_speed_slider.setRange(65, 135)
    panel.tts_local_speed_slider.setValue(int(round(init_tts_speed * 100)))
    panel.tts_local_speed = QDoubleSpinBox()
    panel.tts_local_speed.setRange(0.65, 1.35)
    panel.tts_local_speed.setSingleStep(0.02)
    panel.tts_local_speed.setDecimals(2)
    panel.tts_local_speed.setSuffix("x")
    panel.tts_local_speed.setValue(init_tts_speed)
    panel.tts_local_speed_slider.valueChanged.connect(panel._sync_tts_speed_from_slider)
    panel.tts_local_speed.valueChanged.connect(panel._sync_tts_speed_from_spin)
    speed_row = QHBoxLayout()
    speed_row.setSpacing(8)
    speed_row.addWidget(panel.tts_local_speed_slider, 1)
    speed_row.addWidget(panel.tts_local_speed)
    panel._add_aligned_row(local_form, "语速微调", speed_row, 80)
    local_layout.addLayout(local_form)

    panel.tts_event_dynamic_local = QCheckBox("互动与彩蛋启用本机动态语音")
    panel.tts_event_dynamic_local.setToolTip(
        "开启后，V 家彩蛋、问候、花笺等专属台词优先走本机 TTS 并本地缓存复用；超时自动无缝回退离线语音包并后台预热。"
        if has_voice_pack
        else "开启后，V 家彩蛋、问候、花笺等专属台词优先走本机 TTS 并本地缓存复用；首次合成超时时自动后台预热供下次即时播放。"
    )
    panel.tts_event_dynamic_local.setChecked(bool(settings.get("tts_event_dynamic_local", True)))
    local_layout.addWidget(panel.tts_event_dynamic_local)

    panel.tts_local_health_button = QPushButton("检测连接")
    panel.tts_local_health_button.setObjectName("clearChip")
    panel.tts_local_health_button.clicked.connect(panel._on_tts_local_health_clicked)
    panel.tts_local_preview_button = QPushButton("试听当前音色")
    panel.tts_local_preview_button.setObjectName("clearChip")
    panel.tts_local_preview_button.clicked.connect(panel._on_tts_local_preview_clicked)
    local_btn_row = QHBoxLayout()
    local_btn_row.setSpacing(8)
    local_btn_row.addWidget(panel.tts_local_health_button)
    local_btn_row.addWidget(panel.tts_local_preview_button)
    local_btn_row.addStretch(1)
    local_layout.addLayout(local_btn_row)
    tts_box.addWidget(panel.tts_local_box)

    # 外部服务商 API 子容器
    panel.tts_api_box = QWidget()
    panel.tts_api_box.setMinimumWidth(0)
    api_tts_layout = QVBoxLayout(panel.tts_api_box)
    api_tts_layout.setContentsMargins(0, 2, 0, 2)
    api_tts_layout.setSpacing(8)
    panel.tts_reuse_chat_api = QCheckBox("复用对话 API 地址与密钥（零拷贝）")
    panel.tts_reuse_chat_api.setToolTip("运行时直接动态读取「对话人设」密钥与推导端点，绝不复制明文密钥。")
    panel.tts_reuse_chat_api.setChecked(bool(settings.get("tts_reuse_chat_api", False)))
    panel.tts_reuse_chat_api.toggled.connect(lambda checked=False, p=panel: on_tts_reuse_toggled(p, checked))
    api_tts_layout.addWidget(panel.tts_reuse_chat_api)
    panel._tts_api_form = api_tts_form = panel._make_aligned_form(8)

    panel.tts_api_provider = ElidedComboBox()
    panel.tts_api_provider.setAccessibleName("选择外部语音服务商")
    for key in ("fish", "openai"):
        panel.tts_api_provider.addItem(TTS_API_PROVIDERS.get(key, _FALLBACK_TTS_API_PROVIDERS[key]), key)
    panel._configure_compact_combo(panel.tts_api_provider, popup_min_width=240, min_chars=8)
    prov_idx = panel.tts_api_provider.findData(settings.get("tts_api_provider", "fish"))
    panel.tts_api_provider.setCurrentIndex(max(0, prov_idx))
    panel.tts_api_provider.currentIndexChanged.connect(panel._sync_tts_api_placeholders)
    panel._add_aligned_row(api_tts_form, "语音服务商", panel.tts_api_provider, 80)

    panel.tts_api_url = QLineEdit(str(settings.get("tts_api_url", "") or ""))
    panel.tts_api_url.setMinimumWidth(0)
    panel._add_aligned_row(api_tts_form, "接口地址", panel.tts_api_url, 80)

    panel.tts_api_key = QLineEdit(str(settings.get("tts_api_key", "") or ""))
    panel.tts_api_key.setMinimumWidth(0)
    panel.tts_api_key.setEchoMode(QLineEdit.Password)
    panel.tts_api_key.setPlaceholderText("填写语音服务 API Key（本机加密保存）")
    panel.tts_api_key.textChanged.connect(lambda _t: panel._refresh_tts_api_key_notice())
    panel.tts_api_key_toggle = QPushButton("显示")
    panel.tts_api_key_toggle.setObjectName("clearChip")
    panel.tts_api_key_toggle.setCheckable(True)
    panel.tts_api_key_toggle.toggled.connect(panel._toggle_tts_api_key_visibility)
    tts_key_row = QHBoxLayout()
    tts_key_row.setSpacing(6)
    tts_key_row.addWidget(panel.tts_api_key, 1)
    tts_key_row.addWidget(panel.tts_api_key_toggle)
    panel._add_aligned_row(api_tts_form, "接口密钥", tts_key_row, 80)

    panel.tts_api_key_notice = _AutoHeightLabel()
    panel._add_aligned_row(api_tts_form, "", panel.tts_api_key_notice, 80)
    panel._set_form_row_visible(panel._tts_api_form, panel.tts_api_key_notice, False)

    panel.tts_api_model = QLineEdit(str(settings.get("tts_api_model", "") or ""))
    panel.tts_api_model.setMinimumWidth(0)
    panel._add_aligned_row(api_tts_form, "模型名称", panel.tts_api_model, 80)

    panel.tts_api_voice = QLineEdit(str(settings.get("tts_api_voice", "") or ""))
    panel.tts_api_voice.setMinimumWidth(0)
    panel._add_aligned_row(api_tts_form, "音色 / ID", panel.tts_api_voice, 80)
    api_tts_layout.addLayout(api_tts_form)

    panel.tts_event_dynamic_api = QCheckBox("允许云端 API 动态合成互动语音（默认关）")
    panel.tts_event_dynamic_api.setToolTip(
        "默认关闭以保护云端按字计费额度；勾选后才会对互动/彩蛋触发云端合成，并自动本地缓存与受每日上限保护。"
    )
    panel.tts_event_dynamic_api.setChecked(bool(settings.get("tts_event_dynamic_api", False)))
    api_tts_layout.addWidget(panel.tts_event_dynamic_api)

    api_limit_row = QHBoxLayout()
    api_limit_row.setSpacing(6)
    api_limit_lbl = QLabel("云端事件每日上限")
    api_limit_lbl.setObjectName("hint")
    panel.tts_event_api_daily_limit = QSpinBox()
    panel.tts_event_api_daily_limit.setRange(0, 500)
    panel.tts_event_api_daily_limit.setSuffix(" 次/日")
    panel.tts_event_api_daily_limit.setValue(max(0, min(500, int(settings.get("tts_event_api_daily_limit", 30)))))
    panel.tts_event_api_daily_limit.setToolTip("每日新增云端互动合成上限；设为 0 表示仅复用已缓存音频，不发起新合成。")
    panel.tts_event_api_daily_limit.setEnabled(panel.tts_event_dynamic_api.isChecked())
    panel.tts_event_dynamic_api.toggled.connect(panel.tts_event_api_daily_limit.setEnabled)
    api_limit_row.addWidget(api_limit_lbl)
    api_limit_row.addWidget(panel.tts_event_api_daily_limit)
    api_limit_row.addStretch(1)
    api_tts_layout.addLayout(api_limit_row)

    panel.tts_api_preview_button = QPushButton("测试试听")
    panel.tts_api_preview_button.setObjectName("clearChip")
    panel.tts_api_preview_button.clicked.connect(panel._on_tts_api_preview_clicked)
    api_tts_btn_row = QHBoxLayout()
    api_tts_btn_row.setSpacing(8)
    api_tts_btn_row.addWidget(panel.tts_api_preview_button)
    api_tts_btn_row.addStretch(1)
    api_tts_layout.addLayout(api_tts_btn_row)
    tts_box.addWidget(panel.tts_api_box)

    # 统一非弹窗状态提示行
    panel.tts_status_label = _AutoHeightLabel("")
    panel.tts_status_label.setObjectName("hint")
    tts_box.addWidget(panel.tts_status_label)
    voice_layout.addWidget(tts_card)

    # ④ 区块三：语音输入（按住说话 PTT）
    panel.asr_card, asr_box = panel._make_settings_card("语音输入（按住说话 PTT）", margins=(9, 8, 9, 8), spacing=6)
    panel._asr_form = asr_form = panel._make_aligned_form(8)

    panel.asr_mode = ElidedComboBox()
    panel.asr_mode.setAccessibleName("选择语音识别模式")
    panel.asr_mode.setToolTip(ASR_MODE_TOOLTIP)
    for key in ("off", "api", "local"):
        panel.asr_mode.addItem(ASR_MODES.get(key, _FALLBACK_ASR_MODES[key]), key)
    panel._configure_compact_combo(panel.asr_mode, popup_min_width=240, min_chars=8)
    asr_mode_idx = panel.asr_mode.findData(settings.get("asr_mode", "off"))
    panel.asr_mode.setCurrentIndex(max(0, asr_mode_idx))
    panel._add_aligned_row(asr_form, "识别方式", panel.asr_mode, 80)

    panel.asr_reuse_chat_api = QCheckBox("复用对话 API 地址与密钥（零拷贝）")
    panel.asr_reuse_chat_api.setToolTip("运行时直接动态读取「对话人设」密钥与推导 /v1/audio/transcriptions 端点，绝不复制明文密钥。")
    panel.asr_reuse_chat_api.setChecked(bool(settings.get("asr_reuse_chat_api", False)))
    panel.asr_reuse_chat_api.toggled.connect(lambda checked=False, p=panel: on_asr_reuse_toggled(p, checked))
    asr_form.addRow(panel.asr_reuse_chat_api)

    panel.asr_api_url = QLineEdit(str(settings.get("asr_api_url", DEFAULT_ASR_API_URL) or DEFAULT_ASR_API_URL))
    panel.asr_api_url.setMinimumWidth(0)
    panel.asr_api_url.setPlaceholderText(f"默认 {DEFAULT_ASR_API_URL}")
    panel._add_aligned_row(asr_form, "识别地址", panel.asr_api_url, 80)

    panel.asr_api_key_row = QWidget()
    panel.asr_api_key_row.setMinimumWidth(0)
    asr_key_layout = QHBoxLayout(panel.asr_api_key_row)
    asr_key_layout.setContentsMargins(0, 0, 0, 0)
    asr_key_layout.setSpacing(6)
    panel.asr_api_key = QLineEdit(str(settings.get("asr_api_key", "") or ""))
    panel.asr_api_key.setMinimumWidth(0)
    panel.asr_api_key.setEchoMode(QLineEdit.Password)
    panel.asr_api_key.setPlaceholderText("填写语音识别 API Key（本机加密保存）")
    panel.asr_api_key.textChanged.connect(lambda _t: panel._refresh_asr_api_key_notice())
    panel.asr_api_key_toggle = QPushButton("显示")
    panel.asr_api_key_toggle.setObjectName("clearChip")
    panel.asr_api_key_toggle.setCheckable(True)
    panel.asr_api_key_toggle.toggled.connect(panel._toggle_asr_api_key_visibility)
    asr_key_layout.addWidget(panel.asr_api_key, 1)
    asr_key_layout.addWidget(panel.asr_api_key_toggle)
    panel._add_aligned_row(asr_form, "识别密钥", panel.asr_api_key_row, 80)

    panel.asr_api_key_notice = _AutoHeightLabel()
    panel._add_aligned_row(asr_form, "", panel.asr_api_key_notice, 80)
    panel._set_form_row_visible(panel._asr_form, panel.asr_api_key_notice, False)

    panel.asr_api_model = QLineEdit(str(settings.get("asr_api_model", DEFAULT_ASR_API_MODEL) or DEFAULT_ASR_API_MODEL))
    panel.asr_api_model.setMinimumWidth(0)
    panel.asr_api_model.setPlaceholderText(f"如 {DEFAULT_ASR_API_MODEL} / whisper-1")
    panel._add_aligned_row(asr_form, "识别模型", panel.asr_api_model, 80)

    panel.asr_local_url = QLineEdit(str(settings.get("asr_local_url", DEFAULT_ASR_LOCAL_URL) or DEFAULT_ASR_LOCAL_URL))
    panel.asr_local_url.setMinimumWidth(0)
    panel.asr_local_url.setPlaceholderText(f"默认 {DEFAULT_ASR_LOCAL_URL}")
    panel._add_aligned_row(asr_form, "本机地址", panel.asr_local_url, 80)

    panel.asr_local_dir_row = QWidget()
    panel.asr_local_dir_row.setMinimumWidth(0)
    asr_dir_layout = QHBoxLayout(panel.asr_local_dir_row)
    asr_dir_layout.setContentsMargins(0, 0, 0, 0)
    asr_dir_layout.setSpacing(6)
    panel.asr_local_service_dir = QLineEdit(str(settings.get("asr_local_service_dir", "") or ""))
    panel.asr_local_service_dir.setMinimumWidth(0)
    panel.asr_local_service_dir.setPlaceholderText("可选：本机 ASR 服务启动目录（留空则连接已启动服务）")
    panel.asr_local_service_browse = QPushButton("浏览")
    panel.asr_local_service_browse.setObjectName("clearChip")
    panel.asr_local_service_browse.clicked.connect(panel._browse_asr_local_service_dir)
    asr_dir_layout.addWidget(panel.asr_local_service_dir, 1)
    asr_dir_layout.addWidget(panel.asr_local_service_browse)
    panel._add_aligned_row(asr_form, "服务目录", panel.asr_local_dir_row, 80)

    panel.asr_action_row = QWidget()
    panel.asr_action_row.setMinimumWidth(0)
    asr_btn_layout = QHBoxLayout(panel.asr_action_row)
    asr_btn_layout.setContentsMargins(0, 0, 0, 0)
    asr_btn_layout.setSpacing(8)
    panel.asr_test_button = QPushButton("测试连接")
    panel.asr_test_button.setObjectName("clearChip")
    panel.asr_test_button.clicked.connect(panel._on_asr_test_clicked)
    asr_btn_layout.addWidget(panel.asr_test_button)
    asr_btn_layout.addStretch(1)
    panel._add_aligned_row(asr_form, "", panel.asr_action_row, 80)
    asr_box.addLayout(asr_form)

    panel.asr_status_label = _AutoHeightLabel("")
    panel.asr_status_label.setObjectName("hint")
    asr_box.addWidget(panel.asr_status_label)

    asr_privacy_hint = QLabel("仅在按住说话期间开启麦克风，松手立即释放设备；录音内存直传不留存硬盘。")
    asr_privacy_hint.setObjectName("hint")
    asr_privacy_hint.setWordWrap(True)
    asr_box.addWidget(asr_privacy_hint)
    voice_layout.addWidget(panel.asr_card)

    # ⑤ 区块四：本机初音翻唱联动（可选高级，默认关闭且下方配置折叠隐藏）
    panel.sing_local_card, sing_box = panel._make_settings_card("本机初音翻唱联动（可选高级）", margins=(9, 8, 9, 8), spacing=5)
    panel.sing_local_enabled = QCheckBox("启用本机初音翻唱与边听边学（默认关闭）")
    panel.sing_local_enabled.setToolTip(
        "纯本机回环连接自建初音 SVC 翻唱服务；关闭时隐藏小播放器学唱/歌单入口，日常使用零感知。"
    )
    panel.sing_local_enabled.setChecked(bool(settings.get("sing_local_enabled", False)))
    sing_box.addWidget(panel.sing_local_enabled)

    panel.sing_local_box = QWidget()
    panel.sing_local_box.setMinimumWidth(0)
    sing_local_layout = QVBoxLayout(panel.sing_local_box)
    sing_local_layout.setContentsMargins(0, 2, 0, 2)
    sing_local_layout.setSpacing(6)
    sing_form = panel._make_aligned_form(8)

    panel.sing_local_url = QLineEdit(str(settings.get("sing_local_url", DEFAULT_LOCAL_SING_URL) or DEFAULT_LOCAL_SING_URL))
    panel.sing_local_url.setMinimumWidth(0)
    panel.sing_local_url.setPlaceholderText(f"默认 {DEFAULT_LOCAL_SING_URL}")
    panel._add_aligned_row(sing_form, "服务地址", panel.sing_local_url, 80)

    panel.sing_local_service_dir = QLineEdit(str(settings.get("sing_local_service_dir", "") or ""))
    panel.sing_local_service_dir.setMinimumWidth(0)
    panel.sing_local_service_dir.setPlaceholderText("可选：含 local_sing_server.py 的目录")
    panel.sing_local_service_browse = QPushButton("浏览")
    panel.sing_local_service_browse.setObjectName("clearChip")
    panel.sing_local_service_browse.clicked.connect(lambda _c=False, p=panel: browse_sing_local_service_dir(p))
    sing_dir_row = QHBoxLayout()
    sing_dir_row.setSpacing(6)
    sing_dir_row.addWidget(panel.sing_local_service_dir, 1)
    sing_dir_row.addWidget(panel.sing_local_service_browse)
    panel._add_aligned_row(sing_form, "服务目录", sing_dir_row, 80)
    sing_local_layout.addLayout(sing_form)

    panel.sing_local_test_button = QPushButton("测试连接")
    panel.sing_local_test_button.setObjectName("clearChip")
    panel.sing_local_test_button.clicked.connect(lambda _c=False, p=panel: on_sing_local_test_clicked(p))
    panel.sing_local_library_button = QPushButton("打开翻唱歌单")
    panel.sing_local_library_button.setObjectName("clearChip")
    panel.sing_local_library_button.clicked.connect(lambda _c=False, p=panel: on_sing_local_library_clicked(p))
    sing_btn_row = QHBoxLayout()
    sing_btn_row.setSpacing(8)
    sing_btn_row.addWidget(panel.sing_local_test_button)
    sing_btn_row.addWidget(panel.sing_local_library_button)
    sing_btn_row.addStretch(1)
    sing_local_layout.addLayout(sing_btn_row)

    panel.sing_local_status_label = _AutoHeightLabel("")
    panel.sing_local_status_label.setObjectName("hint")
    sing_local_layout.addWidget(panel.sing_local_status_label)

    sing_hint = QLabel("仅支持边听边学系统录制或导入普通无加密音频，绝不扫描加密音乐缓存。")
    sing_hint.setObjectName("hint")
    sing_hint.setWordWrap(True)
    sing_local_layout.addWidget(sing_hint)

    sing_box.addWidget(panel.sing_local_box)

    # 旧版 Miku_bot 语音兼容卡与本机初音翻唱一起收纳进低频高阶折叠区（未启用时默认折叠）
    panel.voice_bot_compat_card, bot_compat_box = panel._make_settings_card(
        "旧版后端语音兼容", margins=(9, 7, 9, 7), spacing=4
    )
    panel.voice = QCheckBox("兼容本地 Miku_bot 语音")
    panel.voice.setToolTip("仅在使用本地 Miku_bot 目录后端时生效")
    panel.voice.setChecked(bool(settings.get("voice", False)))
    bot_compat_box.addWidget(panel.voice)
    voice_compat_hint = QLabel("仅使用本地 Miku_bot 后端时生效。")
    voice_compat_hint.setObjectName("hint")
    voice_compat_hint.setWordWrap(True)
    bot_compat_box.addWidget(voice_compat_hint)

    init_voice_adv_open = bool(panel.sing_local_enabled.isChecked() or panel.voice.isChecked())
    panel.voice_advanced_toggle = QPushButton(
        "▼ 收起高阶翻唱与旧版兼容" if init_voice_adv_open else "▶ 展开高阶翻唱与旧版兼容（默认折叠）"
    )
    panel.voice_advanced_toggle.setObjectName("clearChip")
    panel.voice_advanced_toggle.setCheckable(True)
    panel.voice_advanced_toggle.setChecked(init_voice_adv_open)
    panel.voice_advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
    panel.voice_advanced_toggle.setToolTip("展开或收起本机初音 SVC 翻唱联动与本地 Miku_bot 语音兼容选项")
    panel.voice_advanced_toggle.setStyleSheet(
        "QPushButton#clearChip { text-align: left; padding: 5px 10px; font-size: 12px; "
        "color: #2b685b; background: #eef6f1; border: 1px solid #d4e4dc; border-radius: 8px; }"
        "QPushButton#clearChip:hover { background: #e1f0e8; }"
    )
    panel.voice_advanced_box = QWidget()
    panel.voice_advanced_box.setMinimumWidth(0)
    voice_adv_layout = QVBoxLayout(panel.voice_advanced_box)
    voice_adv_layout.setContentsMargins(0, 0, 0, 0)
    voice_adv_layout.setSpacing(8)
    voice_adv_layout.addWidget(panel.sing_local_card)
    voice_adv_layout.addWidget(panel.voice_bot_compat_card)
    panel.voice_advanced_box.setVisible(init_voice_adv_open)

    def _sync_voice_advanced_box(expanded: bool) -> None:
        is_open = bool(expanded)
        panel.voice_advanced_box.setVisible(is_open)
        panel.voice_advanced_toggle.setText(
            "▼ 收起高阶翻唱与旧版兼容" if is_open else "▶ 展开高阶翻唱与旧版兼容（默认折叠）"
        )

    def _auto_expand_voice_advanced(checked: bool) -> None:
        if checked and not panel.voice_advanced_toggle.isChecked():
            panel.voice_advanced_toggle.setChecked(True)

    panel.voice_advanced_toggle.toggled.connect(_sync_voice_advanced_box)
    panel.sing_local_enabled.toggled.connect(_auto_expand_voice_advanced)
    panel.voice.toggled.connect(_auto_expand_voice_advanced)

    voice_layout.addWidget(panel.voice_advanced_toggle)
    voice_layout.addWidget(panel.voice_advanced_box)
    voice_layout.addStretch(1)
    return voice_page


def build_settings_container(panel) -> QWidget:
    """构建完整「陪伴设置」页容器并将全部子页签、精简/高级双视图、横幅与按钮挂回 Panel 实例。"""
    settings = panel.controller.store.settings
    panel.season_demo = None
    panel._active_api_preset = ""

    assets_dir = _resolve_panel_assets_dir(panel)
    has_pajama = is_skin_available("pajama", assets_dir)
    has_voice_pack = _detect_voice_pack_available(panel, assets_dir)
    panel._assets_dir = assets_dir
    panel._has_pajama = has_pajama
    panel._has_voice_pack = has_voice_pack

    panel.settings_tabs = _CompatSettingsTabWidget()
    panel.settings_tabs.setObjectName("settingsTabs")
    panel.settings_tabs.setDocumentMode(True)
    panel.settings_tabs.setUsesScrollButtons(False)
    panel.settings_tabs.tabBar().setExpanding(True)
    panel.settings_tabs.tabBar().setElideMode(Qt.ElideNone)

    appearance_page = _build_appearance_tab(panel, settings, assets_dir=assets_dir, has_pajama=has_pajama)
    ai_page = _build_ai_tab(panel, settings)
    media_page = _build_media_tab(panel, settings)
    schedule_page = _build_schedule_tab(panel, settings)
    voice_page = _build_voice_tab(panel, settings, has_voice_pack=has_voice_pack)

    panel.settings_tabs.addTab(panel._wrap_settings_tab(appearance_page), "外观显示")
    panel.settings_tabs.addTab(panel._wrap_settings_tab(ai_page), "对话人设")
    panel.settings_tabs.addTab(panel._wrap_settings_tab(media_page), "音乐白噪")
    panel.settings_tabs.addTab(panel._wrap_settings_tab(schedule_page), "作息按键")
    panel.settings_tabs.addTab(panel._wrap_settings_tab(voice_page), "初音语音")

    panel.chat_backend.currentIndexChanged.connect(panel._sync_backend_fields)
    panel.tts_mode.currentIndexChanged.connect(panel._sync_tts_mode_fields)
    panel.asr_mode.currentIndexChanged.connect(panel._sync_asr_mode_fields)
    panel.sing_local_enabled.toggled.connect(lambda _c=False, p=panel: sync_sing_local_fields(p))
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

    # 顶部分段胶囊切换栏 + 同行右侧紧凑实时搜索框（总高固定 26px <= 28px，零挤占 Tab 2 垂直空间）
    panel.settings_mode_bar = QFrame()
    panel.settings_mode_bar.setObjectName("settingsModeBar")
    panel.settings_mode_bar.setFixedHeight(26)
    panel.settings_mode_bar.setStyleSheet(
        "QFrame#settingsModeBar { background: #eaf3ee; border: 1px solid #d4e4dc; border-radius: 9px; }"
        "QPushButton#settingsModePill { background: transparent; border: 0; border-radius: 7px; "
        "padding: 2px 8px; font-size: 11.5px; color: #54766d; font-weight: 600; }"
        "QPushButton#settingsModePill:hover:!checked { background: #dcebe3; color: #275e50; }"
        "QPushButton#settingsModePill:checked { background: #397e6e; color: #ffffff; }"
        "QLineEdit#settingsSearchEdit { background: #ffffff; border: 1px solid #cce0d5; border-radius: 7px; "
        "padding: 0px 6px; font-size: 11px; color: #24443f; }"
        "QLineEdit#settingsSearchEdit:focus { border: 1px solid #4d9782; }"
    )
    mode_row = QHBoxLayout(panel.settings_mode_bar)
    mode_row.setContentsMargins(2, 2, 2, 2)
    mode_row.setSpacing(3)
    panel.settings_simple_btn = QPushButton("常用精简")
    panel.settings_simple_btn.setObjectName("settingsModePill")
    panel.settings_simple_btn.setCheckable(True)
    panel.settings_simple_btn.setFixedHeight(20)
    panel.settings_simple_btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    panel.settings_advanced_btn = QPushButton("全部高级设置")
    panel.settings_advanced_btn.setObjectName("settingsModePill")
    panel.settings_advanced_btn.setCheckable(True)
    panel.settings_advanced_btn.setFixedHeight(20)
    panel.settings_advanced_btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    panel.settings_search_edit = QLineEdit()
    panel.settings_search_edit.setObjectName("settingsSearchEdit")
    panel.settings_search_edit.setPlaceholderText("搜索设置项")
    panel.settings_search_edit.setClearButtonEnabled(True)
    panel.settings_search_edit.setFixedHeight(20)
    panel.settings_search_edit.setMinimumWidth(90)
    panel.settings_search_edit.setToolTip("输入关键词实时检索全部 5 页签设置项（Ctrl+F 聚焦，Esc 清空恢复）")
    mode_row.addWidget(panel.settings_simple_btn, 0)
    mode_row.addWidget(panel.settings_advanced_btn, 0)
    mode_row.addWidget(panel.settings_search_edit, 1)

    panel.simple_settings_view = SimpleSettingsView(panel)
    panel.settings_search_view = SettingsSearchView(has_pajama=has_pajama)
    panel.settings_view_stack = _SettingsViewStack()
    panel.settings_view_stack.setMinimumWidth(0)
    panel.settings_view_stack.addWidget(panel.simple_settings_view)
    panel.settings_view_stack.addWidget(panel.settings_tabs)
    panel.settings_view_stack.addWidget(panel.settings_search_view)

    initial_view_mode = str(settings.get("settings_view_mode", "simple") or "simple").strip().lower()
    if initial_view_mode not in ("simple", "advanced"):
        initial_view_mode = "simple"
    panel._settings_view_mode = initial_view_mode
    panel._persisted_settings_view_mode = initial_view_mode

    def _clear_search_input_silently() -> None:
        if panel.settings_search_edit.text():
            panel.settings_search_edit.blockSignals(True)
            panel.settings_search_edit.clear()
            panel.settings_search_edit.blockSignals(False)

    def _set_settings_section_expanded(section_key: str, expanded: bool) -> bool:
        """静默展开或收起设置折叠区，绝不触发脏态标记。"""
        is_open = bool(expanded)
        if section_key == "tab0_advanced":
            panel.interact_advanced_toggle.setChecked(is_open)
            panel.interact_advanced_box.setVisible(is_open)
            return True
        if section_key == "tab4_advanced":
            panel.voice_advanced_toggle.setChecked(is_open)
            panel.voice_advanced_box.setVisible(is_open)
            return True
        return False

    def _set_settings_view_mode(mode: str, *, persist: bool = False) -> None:
        clean = "advanced" if str(mode or "").strip().lower() == "advanced" else "simple"
        _clear_search_input_silently()
        panel._settings_view_mode = clean
        is_adv = clean == "advanced"
        if not is_adv:
            panel.simple_settings_view.sync_from_panel()
        panel.settings_view_stack.setCurrentIndex(1 if is_adv else 0)
        panel.settings_simple_btn.blockSignals(True)
        panel.settings_advanced_btn.blockSignals(True)
        panel.settings_simple_btn.setChecked(not is_adv)
        panel.settings_advanced_btn.setChecked(is_adv)
        panel.settings_simple_btn.blockSignals(False)
        panel.settings_advanced_btn.blockSignals(False)
        if persist:
            panel._persisted_settings_view_mode = clean
            ctrl = panel.controller
            store = ctrl.store if ctrl is not None else None
            if store is not None and isinstance(store.settings, dict):
                if store.settings.get("settings_view_mode") != clean:
                    store.settings["settings_view_mode"] = clean
                    saver = getattr(ctrl, "save_settings_safe", None)
                    if callable(saver):
                        saver()

    def _on_settings_search_changed(text: str) -> None:
        query = str(text or "").strip()
        if not query:
            is_adv = panel._settings_view_mode == "advanced"
            if not is_adv:
                panel.simple_settings_view.sync_from_panel()
            panel.settings_view_stack.setCurrentIndex(1 if is_adv else 0)
            return
        hits: list[SettingSearchEntry] = []
        for entry in search_settings_entries(query):
            if not has_pajama and (
                entry.entry_id == "pajama_sleep_style" or entry.widget_attr == "pajama_sleep_style"
            ):
                continue
            if not has_voice_pack and (
                entry.entry_id == "voice_pack_enabled" or entry.widget_attr == "voice_pack_enabled"
            ):
                continue
            if not has_pajama and entry.entry_id == "skin_choice":
                entry = dataclasses.replace(entry, description="按季节自动或手动切换花间汉服、明制冬装")
            hits.append(entry)
        panel.settings_search_view.set_results(query, hits)
        panel.settings_view_stack.setCurrentIndex(2)

    def _scroll_setting_into_view(tab_idx: int, widget_attr: str, card_attr: str) -> None:
        scroll = panel.settings_tabs.widget(tab_idx)
        target = getattr(panel, widget_attr, None)
        card = getattr(panel, card_attr, None)
        if isinstance(scroll, QScrollArea):
            inner = scroll.widget()
            if inner is not None:
                inner.adjustSize()
            if isinstance(card, QWidget) and card.isVisible():
                scroll.ensureWidgetVisible(card, 12, 24)
            if isinstance(target, QWidget) and target.isVisible():
                scroll.ensureWidgetVisible(target, 12, 28)
        if isinstance(target, QWidget) and target.isVisible() and target.isEnabled():
            target.setFocus()

    def _navigate_to_setting_entry(entry: SettingSearchEntry) -> bool:
        """点击搜索命中项：退出搜索、切至高级页对应页签、自动展开折叠区并滚动聚焦，绝不标脏。"""
        if not isinstance(entry, SettingSearchEntry):
            return False
        _clear_search_input_silently()
        _set_settings_view_mode("advanced", persist=False)
        panel.settings_tabs.setCurrentIndex(entry.tab_index)
        if entry.collapsible_key:
            _set_settings_section_expanded(entry.collapsible_key, True)
        _scroll_setting_into_view(entry.tab_index, entry.widget_attr, entry.card_attr)
        QTimer.singleShot(
            0,
            panel.settings_tabs,
            lambda idx=entry.tab_index, wa=entry.widget_attr, ca=entry.card_attr: _scroll_setting_into_view(
                idx, wa, ca
            ),
        )
        return True

    def _focus_settings_search() -> None:
        panel.settings_search_edit.setFocus()
        panel.settings_search_edit.selectAll()

    panel.set_settings_view_mode = _set_settings_view_mode
    panel.set_settings_section_expanded = _set_settings_section_expanded
    panel.navigate_to_setting_entry = _navigate_to_setting_entry
    panel.apply_voice_reuse_chat_api = lambda: apply_voice_reuse_chat_api(panel)
    panel.settings_simple_btn.clicked.connect(lambda _c=False: _set_settings_view_mode("simple", persist=True))
    panel.settings_advanced_btn.clicked.connect(lambda _c=False: _set_settings_view_mode("advanced", persist=True))
    panel.settings_search_edit.textChanged.connect(_on_settings_search_changed)
    panel.settings_search_view.entry_selected.connect(_navigate_to_setting_entry)
    panel.settings_search_view.clear_requested.connect(panel.settings_search_edit.clear)
    panel.simple_settings_view.expand_advanced_requested.connect(
        lambda: _set_settings_view_mode("advanced", persist=True)
    )
    _set_settings_view_mode(initial_view_mode, persist=False)
    # 兼容桥在初始视图就位后启用：显式调用 p.settings_tabs.setCurrentIndex(...) 自动切至高级页且不标脏
    panel.settings_tabs.bind_compat_switch(lambda: _set_settings_view_mode("advanced", persist=False))

    panel.unsaved_banner = QFrame()
    panel.unsaved_banner.setObjectName("unsavedBanner")
    banner_row = QHBoxLayout(panel.unsaved_banner)
    banner_row.setContentsMargins(10, 5, 8, 5)
    banner_row.setSpacing(6)
    panel.unsaved_banner_label = QLabel("有未保存的设置更改")
    panel.unsaved_banner_label.setStyleSheet("color: #7c5616; font-size: 12px; font-weight: 600; background: transparent;")
    panel.banner_save_button = QPushButton("立即保存")
    panel.banner_save_button.setObjectName("primary")
    panel.banner_save_button.setStyleSheet("padding: 4px 10px; font-size: 12px;")
    panel.banner_save_button.clicked.connect(panel.save)
    panel.banner_revert_button = QPushButton("还原")
    panel.banner_revert_button.setObjectName("clearChip")
    panel.banner_revert_button.setStyleSheet("padding: 4px 9px; font-size: 12px;")
    panel.banner_revert_button.clicked.connect(panel.revert_unsaved_settings)
    banner_row.addWidget(panel.unsaved_banner_label, 1)
    banner_row.addWidget(panel.banner_save_button)
    banner_row.addWidget(panel.banner_revert_button)
    panel.unsaved_banner.hide()

    buttons = QHBoxLayout()
    panel.preview_button = QPushButton("动作预览")
    panel.preview_button.clicked.connect(panel.controller.open_motion_preview)
    panel.reconnect_button = QPushButton("检查连接")
    panel.reconnect_button.clicked.connect(panel.check_connection)
    panel.save_button = QPushButton("保存设置")
    panel.save_button.setObjectName("primary")
    panel.save_button.clicked.connect(panel.save)
    buttons.addWidget(panel.preview_button)
    buttons.addWidget(panel.reconnect_button)
    buttons.addWidget(panel.save_button)

    container = QWidget()
    container_layout = QVBoxLayout(container)
    container_layout.setContentsMargins(0, 0, 0, 0)
    container_layout.setSpacing(5)
    container_layout.addWidget(panel.unsaved_banner)
    container_layout.addWidget(panel.settings_mode_bar)
    container_layout.addWidget(panel.settings_view_stack, 1)
    container_layout.addLayout(buttons)

    panel.settings_search_shortcut = QShortcut(QKeySequence.StandardKey.Find, container)
    panel.settings_search_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    panel.settings_search_shortcut.activated.connect(_focus_settings_search)
    panel._settings_search_esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), panel.settings_search_edit)
    panel._settings_search_esc_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
    panel._settings_search_esc_shortcut.activated.connect(panel.settings_search_edit.clear)

    panel._wire_dirty_tracking()
    panel._set_settings_dirty(False)
    return container

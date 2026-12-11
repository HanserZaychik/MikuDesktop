"""Desktop chat, archive references and companion settings."""
from pathlib import Path

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app_paths import app_root
from archive_quote_card import ArchiveQuoteCard
from chat_actions_ui import ActionProposalCard
from chat_composer_widgets import (
    ChatComposer,
    IMAGE_MAX_EDGE,
    MAX_PENDING_IMAGES,
    _VISION_IMAGE_EXTS,
    _extract_mime_image_paths,
    encode_image_file_to_data_url,
    encode_qimage_to_data_url,
)
import chat_panel_settings_logic as _settings_logic
from chat_panel_settings_logic import (
    API_PROVIDER_PRESETS,
    ASR_MODES,
    DEFAULT_ASR_API_MODEL,
    DEFAULT_ASR_API_URL,
    DEFAULT_ASR_LOCAL_URL,
    DEFAULT_LOCAL_TTS_URL,
    PERSONA_PRESETS,
    TTS_API_PROVIDERS,
    TTS_LOCAL_MOODS,
    TTS_MODES,
    _fallback_fetch_models,
    _format_bytes_human,
    _has_dpapi_prefix,
    _is_ollama_url,
)
from chat_panel_settings_ui import build_settings_container
from chat_panel_style import (
    STYLE,
    _BubbleStickerBrowser,
    _HotkeySequenceEdit,
    _MultilineTextCompat,
    _PttMicButton,
    _QT_KEY_TOKEN_MAP,
    _USER_BUBBLE_BG,
    _USER_BUBBLE_BORDER,
    _USER_CSS_FONT,
    _hotkey_text_to_qt_sequence,
    _qt_sequence_to_hotkey_text,
    add_aligned_row,
    apply_stream_preview_style,
    configure_compact_combo,
    format_message_html,
    make_aligned_form,
    make_settings_card,
    section_label,
    set_form_row_visible,
    wrap_settings_tab,
)
from memory_journal import JournalPage
from miku_fonts import current_font_mode
from settings_widgets import (
    ElidedComboBox,
    _AutoHeightLabel,
    _build_rcc_v1,
    _qt_resource_hash,
    _render_chevron_png,
    ensure_ui_icons_registered,
    install_no_wheel_guard,
)

ROOT = app_root()

ensure_ui_icons_registered()


class Panel(QWidget):
    _models_fetched = Signal(int, bool, object, str)

    def __init__(self, controller):
        super().__init__()
        ensure_ui_icons_registered()
        self.controller = controller
        self._model_fetch_seq = 0
        self._fetched_models = []
        self._models_menu = None
        self._settings_dirty = False
        self._syncing_settings = False
        self._context_awareness_confirm_callback = None
        self._context_awareness_confirmed = False
        self._pre_context_dirty = False
        self._pending_summary_note = ""
        self._connected_voice_manager = None
        self.setObjectName("panel")
        self.setWindowTitle("Miku · 花间小憩")
        self.setMinimumSize(450, 580)
        self.resize(490, 690)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 23, 24, 20)
        layout.setSpacing(13)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.avatar = QLabel()
        ico = QIcon(str(ROOT / "assets" / "miku.ico"))
        if not ico.isNull():
            self.avatar.setPixmap(ico.pixmap(76, 76))
        header.addWidget(self.avatar)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.eyebrow = QLabel("MIKU · 桌面陪伴")
        self.eyebrow.setObjectName("eyebrow")
        self.eyebrow.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        title = QLabel("花间小憩")
        title.setObjectName("title")
        texts.addWidget(self.eyebrow)
        texts.addWidget(title)
        header.addLayout(texts, 1)
        self.moments_button = QPushButton("花间时光")
        self.moments_button.setToolTip("打开每日花笺、花间周记、花间图鉴或日程与生日")
        self.moments_menu = QMenu(self.moments_button)
        self._header_lot_action = self.moments_menu.addAction("每日花笺")
        if hasattr(controller, "open_daily_lot"):
            self._header_lot_action.triggered.connect(controller.open_daily_lot)
        self._header_letter_action = self.moments_menu.addAction("花间周记")
        if hasattr(controller, "open_weekly_letter"):
            self._header_letter_action.triggered.connect(controller.open_weekly_letter)
        self._header_codex_action = self.moments_menu.addAction("花间图鉴")
        if hasattr(controller, "open_codex"):
            self._header_codex_action.triggered.connect(controller.open_codex)
        self.moments_menu.addSeparator()
        self._header_agenda_action = self.moments_menu.addAction("日程与生日")
        if hasattr(controller, "open_agenda"):
            self._header_agenda_action.triggered.connect(controller.open_agenda)
        self.moments_button.setMenu(self.moments_menu)
        self.lot_button = self.moments_button
        header.addWidget(self.moments_button)
        layout.addLayout(header)
        self.status = QLabel("正在准备和 Miku 的连接…")
        self.status.setObjectName("status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        chat = self._build_chat_tab(controller)
        self.tabs.addTab(chat, "和她聊天")
        self.tabs.addTab(self.make_settings(), "陪伴设置")
        self.journal = JournalPage(controller.journal_tracker)
        self.journal.source_requested.connect(self.open_journal_source)
        self.tabs.addTab(self.journal, "记忆手账")
        self._models_fetched.connect(self._on_models_fetched)
        self._ensure_voice_manager_connected()
        install_no_wheel_guard(self)
        self.redraw()

    def _sync_input_placeholder(self):
        from miku_core.addressing import normalize_user_address
        addr = normalize_user_address(self.controller.store.settings.get("user_address_name", "你"))
        self.input.setPlaceholderText("想说什么都可以…" if addr == "你" else f"想说什么都可以，{addr}…")

    def _build_chat_tab(self, controller) -> QWidget:
        chat = QWidget()
        chat_layout = QVBoxLayout(chat)
        chat_layout.setContentsMargins(0, 0, 0, 0)
        chat_layout.setSpacing(7)
        self.transcript = _BubbleStickerBrowser(controller.store.root)
        self.transcript.setMinimumHeight(180)
        self.transcript.setOpenExternalLinks(False)
        self.transcript.setOpenLinks(False)
        self.transcript.quote_requested.connect(self.set_archive_quote)
        self.transcript.regenerate_requested.connect(self._request_regenerate)
        self.transcript.thinking_toggled.connect(self.toggle_thinking_at)
        self._archived_count = controller.store.chat_history.archive_count
        self._follow_chat = True
        self._expanded_thinking = set()
        self._rendered_keys = []
        self._rendered_font_mode = current_font_mode()
        self._transcript_initialized = False
        self._align_chat_timer = QTimer(self)
        self._align_chat_timer.setSingleShot(True)
        self._align_chat_timer.timeout.connect(self._align_chat_end)
        scrollbar = self.transcript.verticalScrollBar()
        scrollbar.valueChanged.connect(self._chat_scrolled)
        scrollbar.rangeChanged.connect(self._chat_range_changed)
        self.memory_toast_label = None
        self._memory_toast_layout = None
        self._memory_toast_full_text = ""
        self.transcript.installEventFilter(self)
        chat_layout.addWidget(self.transcript, 1)

        self._stream_preview_text = ""
        self._stream_preview_phase = "answer"
        self.stream_preview_card = QFrame()
        self.stream_preview_card.setObjectName("streamPreviewCard")
        stream_outer = QHBoxLayout(self.stream_preview_card)
        stream_outer.setContentsMargins(8, 7, 10, 8)
        stream_outer.setSpacing(8)
        accent_bar = QFrame(self.stream_preview_card)
        accent_bar.setObjectName("streamAccentBar")
        accent_bar.setFixedWidth(3)
        stream_outer.addWidget(accent_bar)
        stream_layout = QVBoxLayout()
        stream_layout.setContentsMargins(0, 0, 0, 0)
        stream_layout.setSpacing(3)
        self.stream_preview_header = QLabel("Miku · 正在输入…")
        self.stream_preview_header.setStyleSheet("color: #3e8b73; font-size: 11px; font-weight: 700;")
        self.stream_preview_label = QLabel()
        self.stream_preview_label.setTextFormat(Qt.PlainText)
        self.stream_preview_label.setWordWrap(True)
        self.stream_preview_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._apply_stream_preview_style("answer")
        stream_layout.addWidget(self.stream_preview_header)
        stream_layout.addWidget(self.stream_preview_label)
        stream_outer.addLayout(stream_layout, 1)
        self.stream_preview_card.hide()
        chat_layout.addWidget(self.stream_preview_card)

        # 5 秒可撤回「Miku 记进手账了」轻提示条（默认隐藏占 0px）
        self._memory_toast_card_id = ""
        self._memory_toast_raw_content = ""
        self._memory_toast_full_text = ""
        self._memory_toast_timer = QTimer(self)
        self._memory_toast_timer.setSingleShot(True)
        self._memory_toast_timer.timeout.connect(self.hide_memory_toast)
        self.memory_toast = QFrame()
        self.memory_toast.setObjectName("memoryToast")
        toast_row = QHBoxLayout(self.memory_toast)
        toast_row.setContentsMargins(9, 5, 7, 5)
        toast_row.setSpacing(6)
        self._memory_toast_layout = toast_row
        self.memory_toast_label = QLabel()
        self.memory_toast_label.setTextFormat(Qt.PlainText)
        self.memory_toast_label.setStyleSheet("color: #27584c; font-size: 12px; background: transparent;")
        self.memory_toast_label.setMinimumWidth(0)
        self.memory_toast_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.memory_toast_label.installEventFilter(self)
        self.memory_toast_view_button = QPushButton("查看")
        self.memory_toast_view_button.setObjectName("memoryToastBtn")
        self.memory_toast_view_button.setToolTip("打开记忆手账查看这条记忆")
        self.memory_toast_view_button.clicked.connect(self._view_memory_toast)
        self.memory_toast_undo_button = QPushButton("撤回")
        self.memory_toast_undo_button.setObjectName("memoryToastUndoBtn")
        self.memory_toast_undo_button.setToolTip("立刻从记忆手账中撤回这条自动记录")
        self.memory_toast_undo_button.clicked.connect(self._undo_memory_toast)
        toast_row.addWidget(self.memory_toast_label, 1)
        toast_row.addWidget(self.memory_toast_view_button)
        toast_row.addWidget(self.memory_toast_undo_button)
        self.memory_toast.hide()
        chat_layout.addWidget(self.memory_toast)

        self.quote_card = ArchiveQuoteCard()
        chat_layout.addWidget(self.quote_card)
        self.action_card = ActionProposalCard()
        if hasattr(controller, "execute_chat_action"):
            self.action_card.confirmed.connect(controller.execute_chat_action)
        chat_layout.addWidget(self.action_card)

        # 快捷场景胶囊条（紧凑单行，最小窗宽 450px 下绝不溢出）
        self.quick_bar = QWidget()
        self.quick_bar.setMinimumWidth(0)
        quick_row = QHBoxLayout(self.quick_bar)
        quick_row.setContentsMargins(0, 0, 0, 0)
        quick_row.setSpacing(5)
        self.quick_lot_button = QPushButton("🌸 今日花笺")
        self.quick_focus_button = QPushButton("🍅 25分专注")
        self.quick_summary_button = QPushButton("📋 今日小结")
        self.quick_regen_button = QPushButton("🔄 换一句")
        self.quick_lot_button.setToolTip("抽取或查看今天的每日花笺")
        self.quick_focus_button.setToolTip("开启一轮 25 分钟番茄钟专注")
        self.quick_summary_button.setToolTip("离线汇总今日专注、听歌、花笺与聊天小结")
        self.quick_regen_button.setToolTip("请 Miku 重新回应上一句话")
        self.quick_lot_button.clicked.connect(self._trigger_quick_lot)
        self.quick_focus_button.clicked.connect(self._trigger_quick_focus)
        self.quick_summary_button.clicked.connect(self._trigger_quick_summary)
        self.quick_regen_button.clicked.connect(self._request_regenerate)
        self.quick_capsule_buttons = (
            self.quick_lot_button,
            self.quick_focus_button,
            self.quick_summary_button,
            self.quick_regen_button,
        )
        for chip in self.quick_capsule_buttons:
            chip.setObjectName("quickChip")
            chip.setMinimumWidth(0)
            chip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            quick_row.addWidget(chip, 1)
        chat_layout.addWidget(self.quick_bar)

        # 多模态待发图片缩略图预览条（最多 3 张，无图时自动隐藏占 0px）
        self._pending_images = []
        self.image_strip = QFrame()
        self.image_strip.setObjectName("imageStrip")
        self._image_strip_layout = QHBoxLayout(self.image_strip)
        self._image_strip_layout.setContentsMargins(8, 5, 8, 5)
        self._image_strip_layout.setSpacing(8)
        self.image_strip.hide()
        chat_layout.addWidget(self.image_strip)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.attach_image_button = QPushButton("📎")
        self.attach_image_button.setObjectName("attachButton")
        self.attach_image_button.setFixedWidth(36)
        self.attach_image_button.setAccessibleName("添加图片")
        self.attach_image_button.setToolTip("选择图片发给 Miku 看（也支持 Ctrl+V 粘贴截图或拖入图片，最多 3 张）")
        self.attach_image_button.clicked.connect(self._browse_attach_images)
        self.ptt_button = _PttMicButton()
        self.ptt_button.ptt_pressed.connect(self._on_ptt_button_pressed)
        self.ptt_button.ptt_drag_cancel_changed.connect(self._on_ptt_drag_cancel_changed)
        self.ptt_button.ptt_released.connect(self._on_ptt_button_released)
        self.input = ChatComposer()
        self._sync_input_placeholder()
        self.input.returnPressed.connect(self.send)
        self.input.image_pasted.connect(self.add_pending_image)
        self.send_button = QPushButton("发送")
        self.send_button.setObjectName("primary")
        self.send_button.clicked.connect(self.send)
        self.stop_button = QPushButton("停一下")
        self.stop_button.setObjectName("stopButton")
        self.stop_button.setToolTip("立刻停下当前回复生成")
        self.stop_button.clicked.connect(self._cancel_active_chat)
        self.stop_button.hide()
        row.addWidget(self.attach_image_button, 0, Qt.AlignBottom)
        row.addWidget(self.ptt_button, 0, Qt.AlignBottom)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_button, 0, Qt.AlignBottom)
        row.addWidget(self.stop_button, 0, Qt.AlignBottom)
        chat_layout.addLayout(row)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.chat_hint = QLabel(controller.store.chat_history.warning or "这里显示最近 30 条消息。")
        self.chat_hint.setObjectName("hint")
        self.chat_hint.setWordWrap(True)
        footer.addWidget(self.chat_hint, 1)
        self.summary_journal_button = QPushButton("记入手账")
        self.summary_journal_button.setObjectName("summaryJournalChip")
        self.summary_journal_button.setToolTip("将刚刚生成的今日小结存入记忆手账")
        self.summary_journal_button.clicked.connect(self._save_summary_to_journal)
        self.summary_journal_button.hide()
        footer.addWidget(self.summary_journal_button)
        self.goto_ai_settings_button = QPushButton("去配置 AI")
        self.goto_ai_settings_button.setObjectName("gotoAiChip")
        self.goto_ai_settings_button.setToolTip("跳转到「陪伴设置 → 对话人设」")
        self.goto_ai_settings_button.clicked.connect(self.open_ai_settings)
        self.goto_ai_settings_button.hide()
        footer.addWidget(self.goto_ai_settings_button)
        self._quoted_turn = None
        self.retry_quote_button = QPushButton("重试上条消息")
        self.retry_quote_button.setToolTip("使用上次发送时的引用重试")
        self.retry_quote_button.clicked.connect(self.retry_quoted_turn)
        self.retry_quote_button.hide()
        footer.addWidget(self.retry_quote_button)
        self.archive_dialog = None
        self.archive_button = QPushButton("聊天归档")
        self.archive_button.clicked.connect(self.open_chat_archive)
        footer.addWidget(self.archive_button)
        chat_layout.addLayout(footer)
        return chat

    def eventFilter(self, watched, event):
        if watched is self.transcript and event.type() == QEvent.Show:
            self.show_latest_chat()
        elif watched is self.memory_toast_label and event.type() in (
            QEvent.Resize,
            QEvent.Show,
            QEvent.FontChange,
            QEvent.StyleChange,
        ):
            self._refresh_memory_toast_text()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_memory_toast_text()

    def _chat_scrolled(self, value):
        self._follow_chat = value == self.transcript.verticalScrollBar().maximum()

    def _chat_range_changed(self, minimum, maximum):
        if self._follow_chat:
            self._align_chat_timer.start(0)

    def _align_chat_end(self):
        if self._follow_chat:
            bar = self.transcript.verticalScrollBar()
            bar.setValue(bar.maximum())

    def show_latest_chat(self):
        self._follow_chat = True
        self._align_chat_end()
        # Showing a tab can reflow the wrapped document after the show event.
        self._align_chat_timer.start(0)

    def _reading_position(self, dropped):
        position = self.transcript.verticalScrollBar().value()
        if dropped <= 0:
            return position
        # Each message occupies two paragraphs after the transcript's greeting.
        doc = self.transcript.document()
        surviving = doc.findBlockByNumber(1 + 2 * dropped)
        if not surviving.isValid():
            return 0
        layout = doc.documentLayout()
        first_y = layout.blockBoundingRect(doc.findBlockByNumber(1)).top()
        surviving_y = layout.blockBoundingRect(surviving).top()
        return position - round(surviving_y - first_y)

    @staticmethod
    def _record_render_key(record) -> tuple:
        if not isinstance(record, dict):
            return ("", "", "", "", "", False, "", False, 0)
        return (
            record.get("role", ""),
            record.get("text", ""),
            record.get("source", ""),
            record.get("sticker", ""),
            record.get("time", ""),
            bool(record.get("archive_quote")),
            str(record.get("thinking") or ""),
            bool(record.get("offline")),
            int(record.get("images_count") or 0),
        )

    def _format_message_html(self, idx: int, r: dict) -> str:
        return format_message_html(idx, r, expanded_thinking=self._expanded_thinking)

    def _apply_stream_preview_style(self, phase: str = "answer"):
        if hasattr(self, "stream_preview_label"):
            apply_stream_preview_style(self.stream_preview_label, phase)

    def apply_miku_font(self):
        """字体模式热切换后同步刷新流式预览槽、引文预览与聊天区全部 Miku 回复。"""
        self._apply_stream_preview_style(self._stream_preview_phase)
        self.quote_card.refresh_fonts()
        self.redraw(force_full=True)

    def toggle_thinking_at(self, index: int):
        """折叠或展开某条助手消息下方的思维链摘要。"""
        if index in self._expanded_thinking:
            self._expanded_thinking.discard(index)
        else:
            self._expanded_thinking.add(index)
        self.redraw(force_full=True)

    def redraw(self, *, force_full: bool = False):
        archived = self.controller.store.chat_history.archive_count
        records = list(self.controller.store.records)
        follow = self._follow_chat
        dropped = archived - self._archived_count
        position = None if follow else self._reading_position(dropped)
        new_keys = [self._record_render_key(r) for r in records]
        active_font_mode = current_font_mode()
        can_append = (
            not force_full
            and self._transcript_initialized
            and self._rendered_font_mode == active_font_mode
            and archived == self._archived_count
            and len(new_keys) > len(self._rendered_keys)
            and new_keys[: len(self._rendered_keys)] == self._rendered_keys
        )
        self._archived_count = archived
        if can_append:
            start_idx = len(self._rendered_keys)
            for idx in range(start_idx, len(records)):
                frag = self._format_message_html(idx, records[idx])
                self.transcript.append_message_html(
                    frag,
                    record=records[idx],
                    index=idx,
                    seq=archived + idx + 1,
                )
            self._rendered_keys = new_keys
        else:
            if dropped > 0 and self._expanded_thinking:
                self._expanded_thinking = {
                    i - dropped for i in self._expanded_thinking if i >= dropped
                }
            chunks = ["<p style='color:#779388;font-size:12px'>一小片花香，和属于你们的闲聊。</p>"]
            for idx, r in enumerate(records):
                chunks.append(self._format_message_html(idx, r))
            self.transcript.set_messages("".join(chunks), records, archive_count=archived)
            self._rendered_keys = new_keys
            self._rendered_font_mode = active_font_mode
            self._transcript_initialized = True
        self._apply_stream_preview_style("answer")
        self.clear_stream_preview()
        if follow:
            self.show_latest_chat()
        else:
            bar = self.transcript.verticalScrollBar()
            bar.setValue(position)
            self._chat_scrolled(bar.value())

    def has_active_stream_preview(self) -> bool:
        """当前是否正展示流式正文预览（用于平滑落盘消除闪烁）。"""
        return bool(
            self._stream_preview_phase == "answer"
            and self._stream_preview_text.strip()
            and hasattr(self, "stream_preview_card")
            and not self.stream_preview_card.isHidden()
        )

    def update_stream_preview(self, text: str = "", *, phase: str = "answer", thinking_chars: int = 0):
        """在聊天区底部预览槽平滑展示思考态提示或流式正文，不修改 store.records。"""
        if phase == "thinking":
            chars = max(0, int(thinking_chars or 0))
            self._stream_preview_phase = "thinking"
            self._stream_preview_text = ""
            self.stream_preview_header.setText("Miku · 思考中…")
            self._apply_stream_preview_style("thinking")
            hint = f"Miku 正在认真想…（已思考 {chars} 字）" if chars > 0 else "Miku 正在认真想…"
            self.stream_preview_label.setText(hint)
            if self.stream_preview_card.isHidden():
                self.stream_preview_card.show()
            if self._follow_chat:
                self._align_chat_timer.start(0)
            return
        preview = "" if text is None else str(text)
        if not preview.strip():
            self.clear_stream_preview()
            return
        self._stream_preview_phase = "answer"
        self._stream_preview_text = preview
        self.stream_preview_header.setText("Miku · 正在输入…")
        self._apply_stream_preview_style("answer")
        self.stream_preview_label.setText(preview)
        if self.stream_preview_card.isHidden():
            self.stream_preview_card.show()
        if self._follow_chat:
            self._align_chat_timer.start(0)

    def clear_stream_preview(self):
        """收起并清空流式打字机预览槽。"""
        self._stream_preview_text = ""
        self._stream_preview_phase = "answer"
        if hasattr(self, "stream_preview_header"):
            self.stream_preview_header.setText("Miku · 正在输入…")
        if hasattr(self, "stream_preview_label"):
            self.stream_preview_label.clear()
        if hasattr(self, "stream_preview_card"):
            self.stream_preview_card.hide()

    def _memory_toast_available_width(self) -> int:
        label = self.memory_toast_label
        if label is None:
            return 200
        if self.memory_toast.isVisible() and label.width() > 24:
            margins = label.contentsMargins()
            return max(24, label.width() - margins.left() - margins.right() - 2)
        container_w = self.memory_toast.width()
        if container_w <= 80:
            if hasattr(self, "transcript") and self.transcript.width() > 80:
                container_w = self.transcript.width()
            else:
                container_w = max(self.width(), 450) - 48
        row = self._memory_toast_layout
        lm = row.contentsMargins() if row is not None else None
        h_margins = (lm.left() + lm.right()) if lm is not None else 16
        spacing = row.spacing() if row is not None and row.spacing() >= 0 else 6
        view_w = max(self.memory_toast_view_button.width(), self.memory_toast_view_button.sizeHint().width())
        undo_w = max(self.memory_toast_undo_button.width(), self.memory_toast_undo_button.sizeHint().width())
        return max(80, container_w - h_margins - spacing * 2 - view_w - undo_w - 4)

    def _refresh_memory_toast_text(self):
        if self.memory_toast_label is None:
            return
        full_text = self._memory_toast_full_text
        if not full_text:
            if self.memory_toast_label.text():
                self.memory_toast_label.clear()
            return
        self.memory_toast_label.ensurePolished()
        avail_w = self._memory_toast_available_width()
        elided = self.memory_toast_label.fontMetrics().elidedText(full_text, Qt.ElideRight, avail_w)
        if self.memory_toast_label.text() != elided:
            self.memory_toast_label.setText(elided)

    def show_memory_toast(self, card_id: str, content: str, *, duration_ms: int = 5000):
        """展示 5 秒自动收起的「Miku 记进手账了」轻提示条，支持一键查看或立刻撤回。"""
        clean = " ".join(str(content or "").split())
        if not card_id or not clean:
            return
        self._memory_toast_card_id = str(card_id)
        self._memory_toast_raw_content = clean
        self._memory_toast_full_text = f"✨ Miku 记进手账了：“{clean}”"
        self.memory_toast_label.setToolTip(clean)
        self.memory_toast.show()
        self._refresh_memory_toast_text()
        QTimer.singleShot(0, self, self._refresh_memory_toast_text)
        self._memory_toast_timer.start(max(500, int(duration_ms)))

    def hide_memory_toast(self):
        """收起并重置自动记手账轻提示条。"""
        if hasattr(self, "_memory_toast_timer"):
            self._memory_toast_timer.stop()
        self._memory_toast_card_id = ""
        self._memory_toast_raw_content = ""
        self._memory_toast_full_text = ""
        if hasattr(self, "memory_toast_label"):
            self.memory_toast_label.clear()
        if hasattr(self, "memory_toast"):
            self.memory_toast.hide()

    def _view_memory_toast(self):
        card_id = self._memory_toast_card_id
        self.hide_memory_toast()
        self.tabs.setCurrentIndex(2)
        if hasattr(self, "journal"):
            if card_id:
                self.journal.selection = card_id
            self.journal.refresh()

    def _undo_memory_toast(self) -> bool:
        card_id = self._memory_toast_card_id
        self.hide_memory_toast()
        if not card_id:
            return False
        try:
            from desktop_memory import DesktopMemory
            mem = DesktopMemory(
                self.controller.store.root,
                self.controller.store.settings.get("bot_root", ""),
            )
            mem.delete(card_id)
        except Exception:
            self.status.setText("撤回失败，请在「记忆手账」中手动删除。")
            return False
        self.journal.refresh()
        self.status.setText("已撤回刚才自动记入手账的内容。")
        return True

    # ---- 多模态待发图片队列 ----

    def pending_images(self) -> list[dict]:
        """返回与 desktop_connection Vision 接口对齐的图片载荷列表（mime / data_b64 / name）。"""
        return [
            {
                "mime": item["mime"],
                "data_b64": item["data_b64"],
                "name": item["name"],
            }
            for item in self._pending_images
        ]

    def add_pending_image(self, source, *, label: str = "") -> bool:
        """添加一张待发图片（支持 QImage / QPixmap / 本地图片路径），最多 3 张。"""
        if len(self._pending_images) >= MAX_PENDING_IMAGES:
            self.chat_hint.setText(f"一次最多可附带 {MAX_PENDING_IMAGES} 张图片，可以先移除一张再添加。")
            return False
        encoded = None
        display_label = label
        if isinstance(source, (str, Path)):
            path = Path(source)
            display_label = display_label or path.name
            encoded = encode_image_file_to_data_url(path, max_edge=IMAGE_MAX_EDGE)
        elif isinstance(source, QPixmap):
            encoded = encode_qimage_to_data_url(source.toImage(), max_edge=IMAGE_MAX_EDGE)
            display_label = display_label or "剪贴板截图"
        elif isinstance(source, QImage):
            encoded = encode_qimage_to_data_url(source, max_edge=IMAGE_MAX_EDGE)
            display_label = display_label or "剪贴板截图"
        if encoded is None:
            self.chat_hint.setText("未能读取这张图片，支持 PNG / JPG / WebP / GIF。")
            return False
        data_url, scaled_img = encoded
        raw_b64 = data_url.split(",", 1)[1] if "," in data_url else data_url
        name = display_label or "图片"
        thumb = QPixmap.fromImage(scaled_img).scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._pending_images.append({
            "mime": "image/jpeg",
            "data_b64": raw_b64,
            "data_url": data_url,
            "name": name,
            "label": name,
            "thumb": thumb,
        })
        self._refresh_image_strip()
        return True

    def remove_pending_image(self, index: int):
        if 0 <= index < len(self._pending_images):
            self._pending_images.pop(index)
            self._refresh_image_strip()

    def clear_pending_images(self):
        if self._pending_images:
            self._pending_images.clear()
        self._refresh_image_strip()

    def _refresh_image_strip(self):
        while self._image_strip_layout.count():
            item = self._image_strip_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        if not self._pending_images:
            self.image_strip.hide()
            return
        for idx, entry in enumerate(self._pending_images):
            card = QFrame(self.image_strip)
            card.setStyleSheet(
                "QFrame { background: #ffffff; border: 1px solid #cce0d5; border-radius: 8px; }"
            )
            card_row = QHBoxLayout(card)
            card_row.setContentsMargins(4, 3, 4, 3)
            card_row.setSpacing(4)
            thumb_lbl = QLabel(card)
            thumb_lbl.setPixmap(entry["thumb"])
            thumb_lbl.setFixedSize(40, 40)
            thumb_lbl.setAlignment(Qt.AlignCenter)
            thumb_lbl.setToolTip(entry["label"])
            remove_btn = QPushButton("×", card)
            remove_btn.setFixedSize(20, 20)
            remove_btn.setToolTip(f"移除 {entry['label']}")
            remove_btn.setStyleSheet(
                "QPushButton { background: #eef4f0; color: #527068; border-radius: 10px; "
                "padding: 0; font-size: 13px; font-weight: bold; }"
                "QPushButton:hover { background: #f2d9d4; color: #b54534; }"
            )
            remove_btn.clicked.connect(lambda _=False, i=idx: self.remove_pending_image(i))
            card_row.addWidget(thumb_lbl)
            card_row.addWidget(remove_btn, 0, Qt.AlignTop)
            self._image_strip_layout.addWidget(card)
        count_lbl = QLabel(f"{len(self._pending_images)}/{MAX_PENDING_IMAGES}", self.image_strip)
        count_lbl.setObjectName("hint")
        self._image_strip_layout.addStretch(1)
        self._image_strip_layout.addWidget(count_lbl)
        self.image_strip.show()

    def _browse_attach_images(self):
        if len(self._pending_images) >= MAX_PENDING_IMAGES:
            self.chat_hint.setText(f"一次最多可附带 {MAX_PENDING_IMAGES} 张图片，可以先移除一张再添加。")
            return
        chosen, _ = QFileDialog.getOpenFileNames(
            self,
            "选择图片发给 Miku 看",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.gif *.bmp)",
        )
        for path in chosen:
            if not self.add_pending_image(path):
                break

    # ---- 快捷场景胶囊与引导跳转 ----

    def open_ai_settings(self):
        """一键跳转到陪伴设置的「AI 对话与人设」页签。"""
        self.tabs.setCurrentIndex(1)
        if hasattr(self, "settings_tabs"):
            self.settings_tabs.setCurrentIndex(1)
        if hasattr(self, "api_base_url") and not self.api_base_url.text().strip():
            self.api_base_url.setFocus()
        elif hasattr(self, "api_key"):
            self.api_key.setFocus()

    def set_ai_setup_prompt(self, visible: bool):
        if hasattr(self, "goto_ai_settings_button"):
            self.goto_ai_settings_button.setVisible(bool(visible))

    def offer_summary_journal(self, summary_text: str):
        self._pending_summary_note = str(summary_text or "").strip()
        if hasattr(self, "summary_journal_button"):
            self.summary_journal_button.setVisible(bool(self._pending_summary_note))

    def _save_summary_to_journal(self):
        note = self._pending_summary_note
        if not note:
            return
        if self.controller.execute_chat_action({"type": "journal_add", "text": note}):
            self._pending_summary_note = ""
            self.summary_journal_button.hide()

    def _trigger_quick_lot(self):
        self.controller.open_daily_lot()

    def _trigger_quick_focus(self):
        pomodoro = self.controller.pomodoro
        if pomodoro is not None and pomodoro.phase != "idle" and not pomodoro.waiting:
            self.controller.focus()
            return
        self.controller.execute_chat_action({"type": "focus_start", "minutes": 25, "label": ""})

    def _trigger_quick_summary(self):
        self.controller.summarize_today()

    def _request_regenerate(self):
        self.controller.regenerate_last_reply()

    def _cancel_active_chat(self):
        cancel_fn = getattr(self.controller, "cancel_chat", None)
        if callable(cancel_fn):
            cancel_fn()
        else:
            self.clear_stream_preview()
            self.controller.bridge.cancel()

    def open_chat_archive(self):
        if self.archive_dialog is None:
            from chat_archive import ChatArchiveDialog
            self.archive_dialog = ChatArchiveDialog(self.controller.store.chat_history, self)
            self.archive_dialog.continue_requested.connect(self.stage_archive_quote)
        else:
            self.archive_dialog.refresh()
        self.archive_dialog.showNormal()
        self.archive_dialog.raise_()
        self.archive_dialog.activateWindow()

    def open_journal_source(self, seq):
        self.open_chat_archive()
        self.archive_dialog.open_record(seq, from_journal=True)

    def stage_archive_quote(self, value):
        if not self.quote_card.set_quote(value):
            return
        if not self.controller.chat_available:
            message = "引用已暂存。恢复日常陪伴后，打开「和她聊天」就能接着说。"
            if self.archive_dialog is not None:
                self.archive_dialog.show_continue_notice(message)
            self.status.setText(message)
            return
        if self.archive_dialog is not None:
            self.archive_dialog.hide()
        self.controller.open_chat()

    set_archive_quote = stage_archive_quote

    def set_avatar_pixmap(self, pixmap):
        if pixmap is not None and not pixmap.isNull():
            self.avatar.setPixmap(pixmap.scaled(76, 76, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def show_action_proposal(self, proposal):
        return self.action_card.set_proposal(proposal)

    def track_quoted_turn(self, ident, text, quote):
        # 无论是否带归档引用，都记录本轮发送内容，失败时支持一键重发且不重复落盘。
        self._quoted_turn = (ident, text, quote) if text else None
        self.retry_quote_button.hide()

    def finish_quoted_turn(self, ident, failed):
        if self._quoted_turn is not None and self._quoted_turn[0] == ident:
            if failed:
                has_quote = bool(self._quoted_turn[2])
                self.retry_quote_button.setToolTip(
                    "使用上次发送时的引用重试" if has_quote else "重新发送上一条未送达的消息"
                )
                self.retry_quote_button.show()
            else:
                self._quoted_turn = None
                self.retry_quote_button.hide()

    def retry_quoted_turn(self):
        if self._quoted_turn is not None and not self.retry_quote_button.isHidden():
            _, text, quote = self._quoted_turn
            self.controller.chat(text, archive_quote=quote, already_saved=True)

    def _invoke_controller_chat(self, text: str, *, archive_quote=None, images=None):
        use_send_chat = (
            hasattr(type(self.controller), "send_chat")
            or "send_chat" in getattr(self.controller, "__dict__", {})
        )
        target = self.controller.send_chat if use_send_chat else self.controller.chat
        if images:
            try:
                return target(text, archive_quote=archive_quote, images=images)
            except TypeError:
                return target(text, archive_quote=archive_quote)
        return target(text, archive_quote=archive_quote)

    def send(self):
        if not self.controller.chat_available:
            return
        text = self.input.text().strip()
        images = self.pending_images()
        if not text and not images and self.quote_card.quote is not None:
            self.chat_hint.setText("写一句想接着聊的话，再点发送。")
            self.input.setFocus()
            return
        if not text and images:
            text = "看看这张图"
        if text and self.controller.bridge.busy and self.controller.bridge.pending.get("kind") in ("proactive", "voice"):
            self.controller.bridge.cancel()
            self.controller.last_event = None
        if text and not self.controller.bridge.busy and self._invoke_controller_chat(
            text,
            archive_quote=self.quote_card.quote,
            images=images or None,
        ):
            self.clear_stream_preview()
            self.clear_pending_images()
            self.input.clear()
            self.quote_card.clear()
            self.action_card.clear()
            self.summary_journal_button.hide()

    def busy(self, busy):
        pending = self.controller.bridge.pending or {}
        is_chat_busy = bool(busy and pending.get("kind") == "chat")
        waiting = bool(busy and pending.get("kind") not in ("proactive", "voice"))
        self.send_button.setEnabled(self.controller.chat_available and not waiting)
        self.send_button.setVisible(not is_chat_busy)
        self.stop_button.setVisible(is_chat_busy)
        self.stop_button.setEnabled(self.controller.chat_available and is_chat_busy)
        self.retry_quote_button.setEnabled(self.controller.chat_available and not busy)
        self.reconnect_button.setEnabled(self.controller.chat_available and not busy)
        if hasattr(self, "attach_image_button"):
            self.attach_image_button.setEnabled(self.controller.chat_available and not waiting)
        if hasattr(self, "ptt_button"):
            if self.ptt_button.ptt_state != "recording":
                self.ptt_button.setEnabled(self.controller.chat_available and not waiting)
        if hasattr(self, "quick_regen_button"):
            self.quick_regen_button.setEnabled(self.controller.chat_available and not waiting)
        self.send_button.setText("停一下" if is_chat_busy else "发送")

    def set_ptt_state(self, state: str):
        if hasattr(self, "ptt_button"):
            self.ptt_button.set_ptt_state(state)

    def set_ptt_level(self, level: float):
        if hasattr(self, "ptt_button"):
            self.ptt_button.set_ptt_level(level)

    def _on_ptt_button_pressed(self):
        shell = self.controller.shell
        if shell is not None and callable(getattr(shell, "start_ptt", None)):
            ok = shell.start_ptt()
            if not ok and hasattr(self, "ptt_button"):
                self.ptt_button.set_ptt_state("idle")
        else:
            self.status.setText("语音输入模块尚未就绪。")
            if hasattr(self, "ptt_button"):
                self.ptt_button.set_ptt_state("idle")

    def _on_ptt_drag_cancel_changed(self, outside: bool):
        if outside:
            self.status.setText("松手取消发送… 移回按钮继续说话")
        else:
            self.status.setText("正在听你说… 松开发送 / 移出取消")

    def _on_ptt_button_released(self, cancelled: bool):
        shell = self.controller.shell
        if shell is not None and callable(getattr(shell, "stop_ptt", None)):
            shell.stop_ptt(cancel=bool(cancelled))
        elif hasattr(self, "ptt_button"):
            self.ptt_button.set_ptt_state("idle")

    # ---- 设置页构建与逻辑薄代理（保持全部方法名、签名与属性树 100% 兼容） ----

    _wrap_settings_tab = staticmethod(wrap_settings_tab)
    _section_label = staticmethod(section_label)
    _make_settings_card = staticmethod(make_settings_card)
    _add_aligned_row = staticmethod(add_aligned_row)
    _make_aligned_form = staticmethod(make_aligned_form)
    _configure_compact_combo = staticmethod(configure_compact_combo)
    _set_form_row_visible = staticmethod(set_form_row_visible)

    def make_settings(self):
        return build_settings_container(self)

    def _on_size_slider_changed(self, value: int):
        return _settings_logic.on_size_slider_changed(self, value)

    def _restore_unsaved_size_preview(self):
        return _settings_logic.restore_unsaved_size_preview(self)

    def _wire_dirty_tracking(self):
        return _settings_logic.wire_dirty_tracking(self)

    def _confirm_context_awareness_permission(self) -> bool:
        return _settings_logic.confirm_context_awareness_permission(self)

    def _on_context_awareness_toggled(self, _checked: bool):
        return _settings_logic.on_context_awareness_toggled(self, _checked)

    def _on_context_awareness_clicked(self, checked: bool):
        return _settings_logic.on_context_awareness_clicked(self, checked)

    def _mark_settings_dirty(self, *_):
        return _settings_logic.mark_settings_dirty(self, *_)

    def _set_settings_dirty(self, dirty: bool):
        return _settings_logic.set_settings_dirty(self, dirty)

    def has_unsaved_settings(self) -> bool:
        return _settings_logic.has_unsaved_settings(self)

    def revert_unsaved_settings(self):
        return _settings_logic.revert_unsaved_settings(self)

    def _set_active_persona_button(self, preset_key: str):
        return _settings_logic.set_active_persona_button(self, preset_key)

    def apply_persona_preset(self, preset_key: str) -> bool:
        return _settings_logic.apply_persona_preset(self, preset_key)

    def fetch_available_models(self):
        return _settings_logic.fetch_available_models(self)

    def _on_models_fetched(self, seq: int, ok: bool, models, message: str):
        return _settings_logic.on_models_fetched(self, seq, ok, models, message)

    def show_models_menu(self, models: list[str]) -> QMenu:
        return _settings_logic.show_models_menu(self, models)

    def _select_fetched_model(self, model_name: str):
        return _settings_logic.select_fetched_model(self, model_name)

    def _sync_volume_from_slider(self, value: int):
        return _settings_logic.sync_volume_from_slider(self, value)

    def _sync_volume_from_spin(self, value: int):
        return _settings_logic.sync_volume_from_spin(self, value)

    def _sync_ambient_vol_from_slider(self, value: int):
        return _settings_logic.sync_ambient_vol_from_slider(self, value)

    def _sync_ambient_vol_from_spin(self, value: int):
        return _settings_logic.sync_ambient_vol_from_spin(self, value)

    def _sync_tts_speed_from_slider(self, value: int):
        return _settings_logic.sync_tts_speed_from_slider(self, value)

    def _sync_tts_speed_from_spin(self, value: float):
        return _settings_logic.sync_tts_speed_from_spin(self, value)

    def _sync_tts_mode_fields(self, *_):
        return _settings_logic.sync_tts_mode_fields(self, *_)

    def _sync_asr_mode_fields(self, *_):
        return _settings_logic.sync_asr_mode_fields(self, *_)

    def _toggle_asr_api_key_visibility(self, checked):
        return _settings_logic.toggle_asr_api_key_visibility(self, checked)

    def _refresh_asr_api_key_notice(self):
        return _settings_logic.refresh_asr_api_key_notice(self)

    def _set_asr_status(self, message: str, *, ok: bool | None = None):
        return _settings_logic.set_asr_status(self, message, ok=ok)

    def _browse_asr_local_service_dir(self):
        return _settings_logic.browse_asr_local_service_dir(self)

    def _on_asr_test_clicked(self):
        return _settings_logic.on_asr_test_clicked(self)

    def _sync_tts_api_placeholders(self, *_):
        return _settings_logic.sync_tts_api_placeholders(self, *_)

    def _toggle_tts_api_key_visibility(self, checked):
        return _settings_logic.toggle_tts_api_key_visibility(self, checked)

    def _refresh_tts_api_key_notice(self):
        return _settings_logic.refresh_tts_api_key_notice(self)

    def _set_tts_status(self, message: str, *, ok: bool | None = None):
        return _settings_logic.set_tts_status(self, message, ok=ok)

    def _ensure_voice_manager_connected(self):
        return _settings_logic.ensure_voice_manager_connected(self)

    def _on_tts_test_finished(self, *args):
        return _settings_logic.on_tts_test_finished(self, *args)

    def _on_voice_pack_preview_clicked(self):
        return _settings_logic.on_voice_pack_preview_clicked(self)

    def _browse_tts_local_service_dir(self):
        return _settings_logic.browse_tts_local_service_dir(self)

    def _on_tts_local_health_clicked(self):
        return _settings_logic.on_tts_local_health_clicked(self)

    def _on_tts_local_preview_clicked(self):
        return _settings_logic.on_tts_local_preview_clicked(self)

    def _on_tts_api_preview_clicked(self):
        return _settings_logic.on_tts_api_preview_clicked(self)

    def _on_ambience_status_changed(self, text: str):
        return _settings_logic.on_ambience_status_changed(self, text)

    def _update_weather_match_hint(self, text: str = ""):
        return _settings_logic.update_weather_match_hint(self, text)

    def _set_active_preset_button(self, provider_key: str):
        return _settings_logic.set_active_preset_button(self, provider_key)

    def apply_api_preset(self, provider_key: str) -> bool:
        return _settings_logic.apply_api_preset(self, provider_key)

    def _refresh_api_key_notice(self, preset_hint: str = ""):
        return _settings_logic.refresh_api_key_notice(self, preset_hint=preset_hint)

    def sync_from_settings(self):
        return _settings_logic.sync_from_settings(self)

    sync_settings_controls = sync_from_settings
    load_settings = sync_from_settings

    def _mask_api_key(self):
        return _settings_logic.mask_api_key(self)

    def _toggle_api_key_visibility(self, checked):
        return _settings_logic.toggle_api_key_visibility(self, checked)

    def _sync_backend_fields(self):
        return _settings_logic.sync_backend_fields(self)

    def _browse_bot_root(self):
        return _settings_logic.browse_bot_root(self)

    def _browse_qq_music(self):
        return _settings_logic.browse_qq_music(self)

    def _browse_sticker_dir(self):
        return _settings_logic.browse_sticker_dir(self)

    def add_preview_group(self, label):
        return _settings_logic.add_preview_group(self, label)

    def preview_atmosphere(self):
        return _settings_logic.preview_atmosphere(self)

    def show_atmosphere(self, choice):
        return _settings_logic.show_atmosphere(self, choice)

    def _resolve_and_apply_skin(self, requested_skin: str, settings: dict) -> str | None:
        return _settings_logic.resolve_and_apply_skin(self, requested_skin, settings)

    def _rollback_after_save_failure(self, prev_settings: dict, prev_skin_pref: str, prev_pet_skin: str | None):
        return _settings_logic.rollback_after_save_failure(self, prev_settings, prev_skin_pref, prev_pet_skin)

    def save(self, *, refresh_connection=True):
        return _settings_logic.save_settings_panel(self, refresh_connection=refresh_connection)

    save_settings = save

    def check_connection(self):
        return _settings_logic.check_connection(self)

    def hideEvent(self, event):
        self._mask_api_key()
        self._restore_unsaved_size_preview()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._mask_api_key()
        self._restore_unsaved_size_preview()
        event.ignore()
        self.hide()


ChatPanel = Panel

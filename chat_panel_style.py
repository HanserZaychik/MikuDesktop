"""聊天与设置面板全局样式表（QSS）、气泡视觉绘制与通用表单样式控件。"""
import html
import math

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chat_quote import quote_summary
from chat_stickers import StickerBrowser, sticker_html
from hotkeys import parse_hotkey
from miku_fonts import (
    MIKU_BUBBLE_BG,
    MIKU_BUBBLE_BORDER,
    MIKU_SPEECH_COLOR,
    make_speech_font,
    speech_css_font_stack,
    speech_font,
    ui_sans_css_font_stack,
)
from miku_ui.app_qss import STYLE, _UI_SANS_CSS

_QT_KEY_TOKEN_MAP = {
    "meta": "Win",
    "return": "Enter",
    "del": "Delete",
    "ins": "Insert",
}

_USER_CSS_FONT = _UI_SANS_CSS
_USER_BUBBLE_BG = "#E8F2EC"
_USER_BUBBLE_BORDER = "#D1E3D9"


def _qt_sequence_to_hotkey_text(sequence: QKeySequence) -> str:
    """将 Qt QKeySequence 转为与 hotkeys.parse_hotkey 兼容的规范文本。"""
    raw = sequence.toString(QKeySequence.PortableText).strip()
    if not raw:
        return ""
    first = raw.split(",")[0].strip()
    if not first:
        return ""
    mapped = []
    for token in first.split("+"):
        part = token.strip()
        if not part:
            continue
        mapped.append(_QT_KEY_TOKEN_MAP.get(part.lower(), part))
    candidate = "+".join(mapped)
    try:
        parsed = parse_hotkey(candidate)
        if parsed is not None:
            return parsed[2]
    except ValueError:
        pass
    return candidate


def _hotkey_text_to_qt_sequence(text: str) -> QKeySequence:
    raw = (text or "").strip()
    if not raw:
        return QKeySequence()
    parts = []
    for token in raw.split("+"):
        part = token.strip()
        if not part:
            continue
        if part.lower() == "win":
            parts.append("Meta")
        else:
            parts.append(part)
    return QKeySequence.fromString("+".join(parts), QKeySequence.PortableText)


class _MultilineTextCompat(QPlainTextEdit):
    """兼容 QLineEdit 契约（.text/.setText/.setPlaceholderText）的多行纯文本编辑框。"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setObjectName("multilineEdit")
        self.setTabChangesFocus(True)
        self.setMinimumHeight(74)
        self.setMaximumHeight(118)
        self._max_length = None
        if text:
            self.setPlainText(str(text))

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text) -> None:
        value = "" if text is None else str(text)
        if self._max_length is not None and len(value) > self._max_length:
            value = value[: self._max_length]
        self.setPlainText(value)

    def setPlaceholderText(self, text: str) -> None:
        super().setPlaceholderText("" if text is None else str(text))

    def setMaxLength(self, length: int) -> None:
        self._max_length = max(0, int(length))


class _HotkeySequenceEdit(QWidget):
    """可视化快捷键录制控件（内置 QKeySequenceEdit + 清除按钮），完整兼容 QLineEdit 文本接口。"""

    textChanged = Signal(str)

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._raw_text = ""
        self._placeholder = ""
        self._max_length = 40
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.key_edit = QKeySequenceEdit(self)
        if hasattr(self.key_edit, "setMaximumSequenceLength"):
            self.key_edit.setMaximumSequenceLength(1)
        self.key_edit.keySequenceChanged.connect(self._on_sequence_changed)
        self.clear_button = QPushButton("清除", self)
        self.clear_button.setObjectName("clearChip")
        self.clear_button.setToolTip("清除并关闭此全局快捷键")
        self.clear_button.clicked.connect(self.clear)
        row.addWidget(self.key_edit, 1)
        row.addWidget(self.clear_button)
        self.setFocusProxy(self.key_edit)
        self.setText(text)

    def _on_sequence_changed(self, sequence: QKeySequence):
        converted = _qt_sequence_to_hotkey_text(sequence)
        if converted != self._raw_text:
            self._raw_text = converted
            self.textChanged.emit(self._raw_text)

    def text(self) -> str:
        return self._raw_text

    def setText(self, text) -> None:
        raw = "" if text is None else str(text)
        if self._max_length and len(raw) > self._max_length:
            raw = raw[: self._max_length]
        changed = raw != self._raw_text
        self._raw_text = raw
        seq = _hotkey_text_to_qt_sequence(raw)
        self.key_edit.blockSignals(True)
        try:
            self.key_edit.setKeySequence(seq)
        finally:
            self.key_edit.blockSignals(False)
        if changed:
            self.textChanged.emit(self._raw_text)

    def clear(self) -> None:
        changed = bool(self._raw_text)
        self._raw_text = ""
        self.key_edit.blockSignals(True)
        try:
            self.key_edit.clear()
        finally:
            self.key_edit.blockSignals(False)
        if changed:
            self.textChanged.emit("")

    def placeholderText(self) -> str:
        return self._placeholder

    def setPlaceholderText(self, text: str) -> None:
        self._placeholder = "" if text is None else str(text)
        inner = self.key_edit.findChild(QLineEdit)
        if inner is not None:
            inner.setPlaceholderText(self._placeholder)
        self.key_edit.setToolTip(self._placeholder)

    def setMaxLength(self, length: int) -> None:
        self._max_length = max(0, int(length))

    def keySequence(self) -> QKeySequence:
        return self.key_edit.keySequence()

    def setKeySequence(self, sequence: QKeySequence) -> None:
        self.key_edit.setKeySequence(sequence)


class _PttMicButton(QPushButton):
    """聊天输入行按住说话（PTT）话筒按钮：按住录音、松开发送、拖出按钮区域取消。"""

    ptt_pressed = Signal()
    ptt_drag_cancel_changed = Signal(bool)
    ptt_released = Signal(bool)

    def __init__(self, parent=None):
        super().__init__("🎙", parent)
        self.setObjectName("pttButton")
        self.setFixedWidth(36)
        self.setAccessibleName("按住说话")
        self.setToolTip("按住说话，松开发送，移出按钮取消（也可使用全局快捷键）")
        self._holding = False
        self._drag_cancelled = False
        self._state = "idle"
        self.setProperty("ptt_state", "idle")
        self.setProperty("pulse", "low")

    @property
    def ptt_state(self) -> str:
        return self._state

    @property
    def is_holding(self) -> bool:
        return self._holding

    def _repolish(self) -> None:
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    def set_ptt_state(self, state: str) -> None:
        clean = str(state or "idle").strip().lower()
        if clean not in ("idle", "recording", "cancelling", "transcribing"):
            clean = "idle"
        self._state = clean
        if clean == "idle":
            self._holding = False
            self._drag_cancelled = False
            self.setDown(False)
            self.setText("🎙")
            self.setProperty("pulse", "low")
        elif clean == "recording":
            self.setText("●")
        elif clean == "cancelling":
            self.setText("✕")
            self.setProperty("pulse", "low")
        elif clean == "transcribing":
            self._holding = False
            self._drag_cancelled = False
            self.setDown(False)
            self.setText("…")
            self.setProperty("pulse", "low")
        self.setProperty("ptt_state", clean)
        self._repolish()

    def set_ptt_level(self, level: float) -> None:
        if self._state != "recording":
            return
        pulse = "high" if float(level or 0.0) >= 0.22 else "low"
        if self.property("pulse") != pulse:
            self.setProperty("pulse", pulse)
            self._repolish()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled():
            self._holding = True
            self._drag_cancelled = False
            self.setDown(True)
            event.accept()
            self.ptt_pressed.emit()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._holding:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            outside = not self.rect().contains(pos)
            if outside != self._drag_cancelled:
                self._drag_cancelled = outside
                self.set_ptt_state("cancelling" if outside else "recording")
                self.ptt_drag_cancel_changed.emit(outside)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._holding:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            cancelled = self._drag_cancelled or (not self.rect().contains(pos))
            self._holding = False
            self._drag_cancelled = False
            self.setDown(False)
            event.accept()
            self.ptt_released.emit(bool(cancelled))
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self._holding and event.key() == Qt.Key_Escape:
            self._holding = False
            self._drag_cancelled = False
            self.setDown(False)
            event.accept()
            self.ptt_released.emit(True)
            return
        super().keyPressEvent(event)

    def hideEvent(self, event):
        if self._holding:
            self._holding = False
            self._drag_cancelled = False
            self.setDown(False)
            self.ptt_released.emit(True)
        super().hideEvent(event)


class _BubbleStickerBrowser(StickerBrowser):
    """在严格保持每条消息 2 个 QTextBlock 契约的前提下，绘制柔和圆角气泡卡片边框与思维链青竹竖线。"""

    def paintEvent(self, event):
        doc = self.document()
        layout = doc.documentLayout()
        vp_rect = self.viewport().rect()
        dx = self.horizontalScrollBar().value()
        dy = self.verticalScrollBar().value()
        miku_bg = MIKU_BUBBLE_BG.lower()
        user_bg = _USER_BUBBLE_BG.lower()
        visible_cards = []

        block = doc.begin()
        while block.isValid():
            bfmt = block.blockFormat()
            brush = bfmt.background()
            if brush.style() != Qt.NoBrush:
                color_key = brush.color().name().lower()
                if color_key in (miku_bg, user_bg):
                    raw_rect = layout.blockBoundingRect(block)
                    left_shift = bfmt.leftMargin()
                    inner_rect = QRectF(
                        raw_rect.left() + left_shift - dx,
                        raw_rect.top() - dy,
                        raw_rect.width(),
                        raw_rect.height(),
                    )
                    card_rect = QRectF(
                        math.floor(inner_rect.left() - 6.0) + 0.5,
                        math.floor(inner_rect.top() - 4.0) + 0.5,
                        math.ceil(inner_rect.width() + 12.0) - 1.0,
                        math.ceil(inner_rect.height() + 8.0) - 1.0,
                    )
                    if card_rect.bottom() >= vp_rect.top() - 4 and card_rect.top() <= vp_rect.bottom() + 4:
                        visible_cards.append((block, color_key, inner_rect, card_rect))
            block = block.next()

        if visible_cards:
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.Antialiasing)
            for _blk, color_key, _inner, card_rect in visible_cards:
                is_miku = color_key == miku_bg
                p.setBrush(QColor(MIKU_BUBBLE_BG if is_miku else _USER_BUBBLE_BG))
                p.setPen(QPen(QColor(MIKU_BUBBLE_BORDER if is_miku else _USER_BUBBLE_BORDER), 1.0))
                p.drawRoundedRect(card_rect, 10.0, 10.0)
            p.end()

        super().paintEvent(event)

        if visible_cards:
            thinking_bars = []
            for blk, color_key, inner_rect, _card_rect in visible_cards:
                if color_key != miku_bg:
                    continue
                txt = blk.text()
                marker_pos = txt.find("收起思考过程")
                if marker_pos < 0:
                    continue
                blayout = blk.layout()
                if blayout is None or blayout.lineCount() < 2:
                    continue
                toggle_line = blayout.lineForTextPosition(marker_pos)
                if not toggle_line.isValid():
                    continue
                first_t_idx = toggle_line.lineNumber() + 1
                if first_t_idx >= blayout.lineCount():
                    continue
                first_line = blayout.lineAt(first_t_idx)
                last_line = blayout.lineAt(blayout.lineCount() - 1)
                top_y = inner_rect.top() + first_line.y() + 1.0
                bot_y = inner_rect.top() + last_line.y() + last_line.height() - 1.0
                if bot_y > top_y + 2.0:
                    thinking_bars.append(QRectF(inner_rect.left() + 1.0, top_y, 3.0, bot_y - top_y))
            if thinking_bars:
                p = QPainter(self.viewport())
                p.setRenderHint(QPainter.Antialiasing)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#7ab5a2"))
                for bar in thinking_bars:
                    p.drawRoundedRect(bar, 1.5, 1.5)
                p.end()


def format_message_html(idx: int, r: dict, *, expanded_thinking=()) -> str:
    """将单条消息记录格式化为聊天气泡 HTML（严格维持每条消息 2 个段落块契约）。"""
    user = r.get("role") == "user"
    name = "你" if user else "Miku"
    suffix = " · 主动找你" if r.get("source") == "proactive" else ""
    if not user and r.get("offline"):
        suffix += " · 离线陪伴"
    elif not user and r.get("source") == "summary":
        suffix += " · 今日小结"
    raw_text = html.escape(r.get("text", "")).replace("\n", "<br>")
    if not raw_text.strip():
        raw_text = "&nbsp;"
    if user:
        body_html = f"<span style='font-family:{_USER_CSS_FONT};color:#244038;font-size:13px;'>{raw_text}</span>"
        images_count = int(r.get("images_count") or 0)
        if images_count > 0:
            body_html = (
                f"<span style='font-family:{_USER_CSS_FONT};color:#4f7a6d;font-size:12px;'>"
                f"[附带 {images_count} 张图片]</span><br>{body_html}"
            )
        summary = quote_summary(r.get("archive_quote"))
        if summary:
            body_html = (
                f"<span style='font-family:{_USER_CSS_FONT};color:#527568;font-size:12px;'>"
                f"{html.escape(summary)}</span><br>{body_html}"
            )
        body_html += sticker_html(r)
        return (
            f"<p style='margin-top:12px;margin-bottom:2px;margin-left:8px;color:#68847a;"
            f"font-size:11px;font-family:{_USER_CSS_FONT};'><b>{name}{suffix}</b></p>"
            f"<p style='margin-top:4px;margin-bottom:8px;margin-left:10px;margin-right:6px;"
            f"padding:8px 12px;background-color:{_USER_BUBBLE_BG};border:1px solid {_USER_BUBBLE_BORDER};"
            f"line-height:150%;font-family:{_USER_CSS_FONT};color:#244038;font-size:13px;'>{body_html}</p>"
        )

    speech_css = speech_css_font_stack()
    body_html = f"<span style='font-family:{speech_css};color:{MIKU_SPEECH_COLOR};font-size:15px;'>{raw_text}</span>"
    summary = quote_summary(r.get("archive_quote"))
    if summary:
        body_html = (
            f"<span style='font-family:{_USER_CSS_FONT};color:#527568;font-size:12px;'>"
            f"{html.escape(summary)}</span><br>{body_html}"
        )
    body_html += sticker_html(r)
    thinking = str(r.get("thinking") or "").strip()
    if thinking:
        t_len = len(thinking)
        if idx in expanded_thinking:
            escaped_t = html.escape(thinking).replace("\n", "<br>")
            body_html += (
                f"<br><a href='miku-thinking:{idx}' style='font-family:{_USER_CSS_FONT};"
                f"color:#4a7f70;font-size:11px;text-decoration:none'>"
                f"💭 收起思考过程（{t_len} 字）</a>"
                f"<br><span style='font-family:{_USER_CSS_FONT};background-color:#F4FAF7;"
                f"border-left:3px solid #7ab5a2;color:#627f76;font-size:11px;'>　{escaped_t}</span>"
            )
        else:
            body_html += (
                f"<br><a href='miku-thinking:{idx}' style='font-family:{_USER_CSS_FONT};"
                f"color:#6d8f84;font-size:11px;text-decoration:none'>"
                f"💭 已整理思路（{t_len} 字 · 点击展开）</a>"
            )
    return (
        f"<p style='margin-top:12px;margin-bottom:2px;margin-left:2px;color:#3e8b73;"
        f"font-size:11px;font-family:{_USER_CSS_FONT};'><b>{name}{suffix}</b></p>"
        f"<p style='margin-top:4px;margin-bottom:8px;margin-left:6px;margin-right:16px;"
        f"padding:8px 12px;background-color:{MIKU_BUBBLE_BG};border:1px solid {MIKU_BUBBLE_BORDER};"
        f"line-height:160%;font-family:{speech_css};color:{MIKU_SPEECH_COLOR};font-size:15px;'>{body_html}</p>"
    )


def apply_stream_preview_style(label: QLabel, phase: str = "answer") -> None:
    """应用流式预览正文（手写清楷 + 黛竹青）或思考态（雅黑灰绿）样式。"""
    if phase == "thinking":
        label.setStyleSheet(
            f"font-family: {_USER_CSS_FONT}; color: #627f76; font-size: 12px; background: transparent;"
        )
        return
    speech_css = speech_css_font_stack()
    label.setFont(speech_font(15))
    label.setStyleSheet(
        f"font-family: {speech_css}; color: {MIKU_SPEECH_COLOR}; font-size: 15px; background: transparent;"
    )


def wrap_settings_tab(content: QWidget) -> QScrollArea:
    content.setObjectName("settingsTabBody")
    scroll = QScrollArea()
    scroll.setObjectName("settingsScroll")
    scroll.setStyleSheet("QScrollArea#settingsScroll, QWidget#settingsTabBody { background: #f8fcfa; border: 0; }")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidget(content)
    return scroll


def section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def make_settings_card(
    title: str = "",
    *,
    margins: tuple[int, int, int, int] = (9, 8, 9, 8),
    spacing: int = 6,
) -> tuple[QFrame, QVBoxLayout]:
    """构建带柔和青灰边框与呼吸感的白底设置分组卡。"""
    card = QFrame()
    card.setObjectName("settingsCard")
    card.setMinimumWidth(0)
    box = QVBoxLayout(card)
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    if title:
        lbl = QLabel(title)
        lbl.setObjectName("sectionTitle")
        lbl.setStyleSheet("padding-top: 0px;")
        box.addWidget(lbl)
    return card, box


def add_aligned_row(form: QFormLayout, label, field, label_width: int = 96):
    """统一左列标签固定最小宽度，保证同页多段 QFormLayout 输入框左缘严格垂直对齐。"""
    if isinstance(label, QWidget):
        lbl = label
    else:
        lbl = QLabel(str(label))
    lbl.setMinimumWidth(label_width)
    form.addRow(lbl, field)
    return lbl


def make_aligned_form(vertical_spacing: int = 10) -> QFormLayout:
    form = QFormLayout()
    form.setVerticalSpacing(vertical_spacing)
    form.setHorizontalSpacing(10)
    form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
    return form


def _refresh_compact_combo_popup_width(combo: QComboBox) -> int:
    """按最长选项文本宽 + 30px 与预设 popup_min_width 取较大值并封顶，保证下拉列表全文不截断。"""
    base_min = int(combo.property("_miku_popup_min_width") or 0)
    max_cap = int(combo.property("_miku_popup_max_width") or 380)
    view = combo.view()
    if view is None:
        return base_min
    view.ensurePolished()
    fm = view.fontMetrics()
    longest = 0
    for idx in range(combo.count()):
        text = combo.itemText(idx)
        if text:
            longest = max(longest, fm.horizontalAdvance(text))
    target = max(base_min, (longest + 30) if longest > 0 else 0)
    effective_cap = max(max_cap, base_min) if max_cap > 0 else 0
    if effective_cap > 0:
        target = min(target, effective_cap)
    if target > 0:
        view.setMinimumWidth(target)
    return target


def configure_compact_combo(
    combo: QComboBox,
    *,
    popup_min_width: int = 240,
    min_chars: int = 8,
    max_popup_width: int = 380,
):
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(min_chars)
    combo.setMinimumWidth(0)
    combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    combo.setProperty("_miku_popup_min_width", int(popup_min_width or 0))
    combo.setProperty("_miku_popup_max_width", int(max_popup_width or 0))
    _refresh_compact_combo_popup_width(combo)
    model = combo.model()
    if model is not None and not combo.property("_miku_popup_width_wired"):
        combo.setProperty("_miku_popup_width_wired", True)
        model.rowsInserted.connect(lambda *_args, cb=combo: _refresh_compact_combo_popup_width(cb))
        model.dataChanged.connect(lambda *_args, cb=combo: _refresh_compact_combo_popup_width(cb))


def set_form_row_visible(form: QFormLayout | None, widget: QWidget, visible: bool):
    if form is not None:
        form.setRowVisible(widget, bool(visible))
    else:
        widget.setVisible(bool(visible))

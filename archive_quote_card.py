"""Preview and edit the archive excerpt attached to a desktop chat draft."""
from html import escape

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                               QPlainTextEdit, QPushButton, QScrollArea, QTextBrowser, QVBoxLayout, QWidget)

from chat_quote import NEIGHBOR_TEXT_LIMIT, TARGET_TEXT_LIMIT, normalize_archive_quote
from chat_history import message_local_time
from miku_fonts import (
    MIKU_BUBBLE_BG,
    MIKU_BUBBLE_BORDER,
    MIKU_SPEECH_COLOR,
    make_speech_font,
    speech_css_font_stack,
)

_USER_CSS_FONT = '"Microsoft YaHei UI", "Microsoft YaHei", sans-serif'


def _byline(row):
    stamp = message_local_time(row["time"])
    day = stamp.strftime("%Y-%m-%d %H:%M") if stamp is not None else ""
    speaker = "你" if row["role"] == "user" else "Miku"
    return f"{speaker} · {day}" if day else speaker


QUOTE_EDITOR_STYLE = """
QDialog#quoteEditor { background: #f5faf7; color: #24443f; }
QLabel { color: #24443f; background: transparent; }
QLabel#quoteEditorHint { color: #617d72; font-size: 12px; }
QLabel#quoteTargetTitle { font-weight: 700; color: #2d6757; }
QLabel#quoteEditorError { color: #a24342; font-size: 12px; }
QScrollArea#quoteEditorScroll, QWidget#quoteEditorBody { background: #f5faf7; border: 0; }
QPlainTextEdit {
    background: #ffffff; color: #24443f; border: 1px solid #cfe0d8;
    border-radius: 10px; padding: 7px 10px; selection-background-color: #c5e9df;
}
QPlainTextEdit:focus { border: 1px solid #64aa95; }
QPlainTextEdit:disabled { background: #eef5f1; color: #839a91; border-color: #dbe8e1; }
QCheckBox { color: #2d5c4f; spacing: 7px; padding: 2px 0; }
QPushButton { background: #e6f1ea; color: #295848; border: 0; border-radius: 9px; padding: 7px 14px; }
QPushButton:hover { background: #d5eadd; }
QPushButton#primary { background: #397e6e; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #2b685b; }
QPushButton:disabled { background: #dbe6df; color: #8ca399; }
"""


class QuoteEditor(QDialog):
    def __init__(self, quote, parent):
        super().__init__(parent)
        self.setObjectName("quoteEditor")
        self.setWindowTitle("编辑引用摘录")
        self.setStyleSheet(QUOTE_EDITOR_STYLE)
        self.resize(440, min(545, 180 + 95 * len(quote["messages"])))
        self.setWindowModality(Qt.WindowModal)
        self.quote = quote
        self.rows = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        hint = QLabel("仅修改本次引用，原归档会保留。")
        hint.setObjectName("quoteEditorHint")
        layout.addWidget(hint)
        scroll = QScrollArea()
        scroll.setObjectName("quoteEditorScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("quoteEditorBody")
        form = QVBoxLayout(body)
        form.setContentsMargins(2, 2, 4, 2)
        form.setSpacing(6)
        for row in quote["messages"]:
            is_target = row["seq"] == quote["target"]
            title = _byline(row)
            include = None
            if is_target:
                label = QLabel(f"选中原句 · {title}")
                label.setObjectName("quoteTargetTitle")
                form.addWidget(label)
            else:
                include = QCheckBox(title)
                include.setChecked(True)
                form.addWidget(include)
            edit = QPlainTextEdit(row["text"])
            edit.setAccessibleName(("选中原句 · " if is_target else "上下文 · ") + title)
            edit.setFixedHeight(65)
            if row["role"] != "user":
                speech_css = speech_css_font_stack()
                edit.setFont(make_speech_font(14))
                edit.setStyleSheet(
                    f"QPlainTextEdit {{ font-family: {speech_css}; font-size: 14px; "
                    f"background: {MIKU_BUBBLE_BG}; color: {MIKU_SPEECH_COLOR}; "
                    f"border: 1px solid {MIKU_BUBBLE_BORDER}; border-radius: 10px; padding: 7px 10px; "
                    f"selection-background-color: #c5e9df; }}"
                    "QPlainTextEdit:focus { border: 1px solid #64aa95; }"
                    "QPlainTextEdit:disabled { background: #eef5f1; color: #839a91; border-color: #dbe8e1; }"
                )
            else:
                user_font = QFont("Microsoft YaHei UI")
                user_font.setPixelSize(13)
                edit.setFont(user_font)
                edit.setStyleSheet(
                    f"QPlainTextEdit {{ font-family: {_USER_CSS_FONT}; font-size: 13px; color: #244038; "
                    "background: #ffffff; border: 1px solid #cfe0d8; border-radius: 10px; padding: 7px 10px; "
                    "selection-background-color: #c5e9df; }"
                    "QPlainTextEdit:focus { border: 1px solid #64aa95; }"
                    "QPlainTextEdit:disabled { background: #eef5f1; color: #839a91; border-color: #dbe8e1; }"
                )
            form.addWidget(edit)
            self.rows.append((row, include, edit))
            edit.textChanged.connect(self._validate)
            if include is not None:
                include.toggled.connect(edit.setEnabled)
                include.toggled.connect(self._validate)
        form.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        self.error = QLabel()
        self.error.setObjectName("quoteEditorError")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox()
        self.save_button = buttons.addButton("使用这份摘录", QDialogButtonBox.AcceptRole)
        self.save_button.setObjectName("primary")
        buttons.addButton("取消", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._validate()

    def _validate(self):
        problem = ""
        for row, include, edit in self.rows:
            if include is not None and not include.isChecked():
                continue
            text = edit.toPlainText().strip()
            limit = TARGET_TEXT_LIMIT if row["seq"] == self.quote["target"] else NEIGHBOR_TEXT_LIMIT
            if not text and include is None:
                problem = "请保留选中原句的摘录。"
                break
            if len(text) > limit:
                problem = f"请将这条摘录缩短至 {limit} 字以内。"
                break
        self.error.setText(problem)
        self.error.setVisible(bool(problem))
        self.save_button.setEnabled(not problem)

    def edited_quote(self):
        rows = [dict(row, text=edit.toPlainText().strip()) for row, include, edit in self.rows
                if (include is None or include.isChecked()) and edit.toPlainText().strip()]
        return normalize_archive_quote({"target": self.quote["target"], "messages": rows})


class ArchiveQuoteCard(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("archiveQuoteCard")
        self.setStyleSheet("QFrame#archiveQuoteCard {background:#eaf4ee; border:1px solid #c8ded1;"
                           "border-radius:9px;} QTextBrowser {background:transparent; border:0; padding:0;}"
                           "QPushButton {padding:3px 7px;}")
        self.quote = None
        self.editor = None
        self._speech_font = make_speech_font(14)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 4, 9, 5)
        layout.setSpacing(3)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setStyleSheet("font-weight:bold; color:#2a6354;")
        header.addWidget(self.title, 1)
        self.edit_button = QPushButton("编辑")
        self.edit_button.setAccessibleName("编辑引用摘录")
        self.edit_button.clicked.connect(self.edit)
        self.remove_button = QPushButton("移除")
        self.remove_button.setAccessibleName("移除整段引用")
        self.remove_button.clicked.connect(self.clear)
        header.addWidget(self.edit_button)
        header.addWidget(self.remove_button)
        layout.addLayout(header)
        self.preview = QTextBrowser()
        self.preview.setAccessibleName("本次引用摘录")
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        layout.addWidget(self.preview)
        self.hide()

    def clear(self):
        self.set_quote(None)

    def set_quote(self, value):
        quote = normalize_archive_quote(value)
        if value is not None and quote is None:
            return False
        if self.editor is not None:
            self.editor.reject()
        self.quote = quote
        if self.quote is None:
            self.preview.clear()
            self.hide()
            return False
        self._render_preview()
        self.preview.setFixedHeight(84 if len(self.quote["messages"]) > 1 else 50)
        self.show()
        QTimer.singleShot(0, self, self._center_target)
        return True

    def _render_preview(self):
        if self.quote is None:
            self.preview.clear()
            return
        messages = self.quote["messages"]
        self.title.setText(f"归档引用 · {len(messages)} 条消息")
        self._speech_font = make_speech_font(14)
        speech_css = speech_css_font_stack()
        lines = []
        for row in messages:
            who = escape(_byline(row))
            body = escape(row["text"]).replace("\n", "<br>")
            if row["seq"] == self.quote["target"]:
                who = f"<a name='target'></a><b>选中原句 · {who}</b>"
            if row["role"] != "user":
                body_html = (
                    f"<span style='font-family:{speech_css};font-size:14px;color:{MIKU_SPEECH_COLOR};'>{body}</span>"
                )
            else:
                body_html = (
                    f"<span style='font-family:{_USER_CSS_FONT};font-size:13px;color:#244038;'>{body}</span>"
                )
            lines.append(
                f"<p style='margin:2px 0'>"
                f"<span style='color:#3d7363;font-family:{_USER_CSS_FONT};font-size:12px;'>{who}</span>　{body_html}</p>"
            )
        self.preview.setHtml("".join(lines))

    def refresh_fonts(self):
        """字体模式热切换时同步刷新引文预览中的 Miku 原句字体。"""
        self._speech_font = make_speech_font(14)
        if self.quote is not None:
            self._render_preview()

    def _center_target(self):
        self.preview.scrollToAnchor("target")
        bar = self.preview.verticalScrollBar()
        bar.setValue(bar.value() - self.preview.viewport().height() // 3)

    def edit(self):
        if self.quote is None or self.editor is not None:
            return
        self.editor = QuoteEditor(self.quote, self)
        self.editor.finished.connect(self._edited)
        self.editor.open()

    def _edited(self, code):
        editor, self.editor = self.editor, None
        if code == QDialog.Accepted:
            self.set_quote(editor.edited_quote())
        editor.deleteLater()

"""聊天输入编辑器（ChatComposer）与多模态待发图片编码辅助工具。"""
from __future__ import annotations

import base64
import math
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QImageReader, QInputMethodEvent, QPainter, QPixmap
from PySide6.QtWidgets import QTextEdit

MAX_PENDING_IMAGES = 3
IMAGE_MAX_EDGE = 1280
_VISION_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


def encode_qimage_to_data_url(
    image: QImage,
    *,
    max_edge: int = IMAGE_MAX_EDGE,
    quality: int = 85,
) -> tuple[str, QImage] | None:
    """将 QImage 等比缩放至 max_edge 内并编码为 JPEG Data URL（兼容透明底铺白）。"""
    if not isinstance(image, QImage) or image.isNull():
        return None
    scaled = image
    if scaled.width() > max_edge or scaled.height() > max_edge:
        scaled = scaled.scaled(max_edge, max_edge, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    if scaled.hasAlphaChannel():
        canvas = QImage(scaled.size(), QImage.Format_RGB32)
        canvas.fill(QColor(255, 255, 255))
        painter = QPainter(canvas)
        painter.drawImage(0, 0, scaled)
        painter.end()
        rgb = canvas
    else:
        rgb = scaled.convertToFormat(QImage.Format_RGB32)
    raw = QByteArray()
    buf = QBuffer(raw)
    if not buf.open(QIODevice.WriteOnly):
        return None
    ok = rgb.save(buf, "JPEG", quality)
    buf.close()
    if not ok or raw.isEmpty():
        return None
    encoded = base64.b64encode(bytes(raw)).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}", rgb


def encode_image_file_to_data_url(
    path: str | Path,
    *,
    max_edge: int = IMAGE_MAX_EDGE,
    quality: int = 85,
) -> tuple[str, QImage] | None:
    """读取本地图片文件（支持 PNG/JPG/WebP/GIF）并转为缩放后的 JPEG Data URL。"""
    try:
        file_path = Path(path)
        if not file_path.is_file() or file_path.suffix.lower() not in _VISION_IMAGE_EXTS:
            return None
        reader = QImageReader(str(file_path))
        reader.setAutoTransform(True)
        img = reader.read()
    except (OSError, ValueError, RuntimeError):
        return None
    return encode_qimage_to_data_url(img, max_edge=max_edge, quality=quality)


def _extract_mime_image_paths(source) -> list[Path]:
    if source is None or not source.hasUrls():
        return []
    paths = []
    for url in source.urls():
        if not url.isLocalFile():
            continue
        local = Path(url.toLocalFile())
        if local.suffix.lower() in _VISION_IMAGE_EXTS and local.is_file():
            paths.append(local)
    return paths


class ChatComposer(QTextEdit):
    """A plain-text draft with the previous 4,000 UTF-16 unit limit plus image paste/drop."""

    returnPressed = Signal()
    image_pasted = Signal(object)
    MAX_UNITS = 4000
    MAX_LINES = 5

    def __init__(self):
        super().__init__()
        self.setObjectName("chatComposer")
        self.setAccessibleName("聊天输入框")
        self.setAccessibleDescription("Enter 发送，Shift+Enter 换行，支持粘贴截图或拖入图片")
        self.setToolTip(self.accessibleDescription())
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self._preedit = False
        self._just_committed = QTimer(self)
        self._just_committed.setSingleShot(True)
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        self._fit_height()

    def _fit_height(self, *_):
        metrics = self.fontMetrics()
        first = self.document().firstBlock().layout().lineAt(0)
        line = math.ceil(first.height()) if first.isValid() else metrics.height()
        content = max(line, math.ceil(self.document().size().height()))
        maximum = self.MAX_LINES * max(line, metrics.lineSpacing())
        padding = max(0, self.height() - self.viewport().height())
        height = min(content, maximum) + padding
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_height()

    @staticmethod
    def _truncate(text, units):
        # QTextCursor and the platform IME address UTF-16 offsets on Windows.
        units = max(0, units)
        return text[:units].encode("utf-16-le")[: units * 2].decode("utf-16-le", errors="ignore")

    def _room(self, replacement_start=0, replacement_length=0):
        cursor = self.textCursor()
        start = cursor.selectionStart()
        remaining = self.document().characterCount() - 1 - (cursor.selectionEnd() - start)
        # IME replacement coordinates refer to text after the selection is removed.
        begin = max(0, start + replacement_start)
        end = min(remaining, start + replacement_start + replacement_length)
        return self.MAX_UNITS - remaining + max(0, end - begin)

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)

    def setPlainText(self, text):
        super().setPlainText(self._truncate(text, self.MAX_UNITS))

    def insertPlainText(self, text):
        super().insertPlainText(self._truncate(text, self._room()))

    def canInsertFromMimeData(self, source):
        if source is not None and (source.hasImage() or bool(_extract_mime_image_paths(source))):
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source is None:
            return
        image_paths = _extract_mime_image_paths(source)
        if image_paths:
            for path in image_paths:
                self.image_pasted.emit(path)
            return
        if source.hasImage():
            raw = source.imageData()
            img = raw.toImage() if isinstance(raw, QPixmap) else raw
            if isinstance(img, QImage) and not img.isNull():
                self.image_pasted.emit(img)
                return
        if source.hasText():
            self.insertPlainText(source.text())

    def inputMethodEvent(self, event):
        composing = self._preedit
        self._preedit = bool(event.preeditString())
        commit = event.commitString()
        # A platform can deliver the candidate commit and its confirming
        # Return in the same turn. That key belongs to the input method.
        if composing and commit and not self._preedit:
            self._just_committed.start(0)
        fitted = self._truncate(commit, self._room(event.replacementStart(), event.replacementLength()))
        if fitted != commit:
            limited = QInputMethodEvent(event.preeditString(), event.attributes())
            limited.setCommitString(fitted, event.replacementStart(), event.replacementLength())
            super().inputMethodEvent(limited)
            event.setAccepted(limited.isAccepted())
        else:
            super().inputMethodEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            event.accept()
            if self._preedit:
                QGuiApplication.inputMethod().commit()
            elif self._just_committed.isActive():
                self._just_committed.stop()
            elif event.modifiers() & Qt.ShiftModifier:
                if self._room() > 0:
                    self.insertPlainText("\n")
            elif not event.isAutoRepeat():
                self.returnPressed.emit()
            return
        typed = event.text()
        if typed and typed.isprintable():
            fitted = self._truncate(typed, self._room())
            if fitted != typed:
                if fitted:
                    self.insertPlainText(fitted)
                event.accept()
                return
        super().keyPressEvent(event)

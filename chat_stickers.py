"""Keep sent artwork with the local transcript and animate visible stickers in Qt."""
import hashlib
from pathlib import Path
import re
import shutil
import tempfile

from PySide6.QtCore import QPoint, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (
    QGuiApplication,
    QImageReader,
    QMovie,
    QPixmap,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from app_paths import app_root
from chat_quote import build_archive_quote


CACHE = "chat_stickers"
_NAME = re.compile(r"[0-9a-f]{64}\.(?:png|gif|jpe?g|webp)")
_STICKER_SRC_RE = re.compile(r"miku-sticker:([0-9a-f]{64}\.(?:png|gif|jpe?g|webp))")
_TOP_MARGIN_RE = re.compile(r"margin-top\s*:\s*(\d+(?:\.\d+)?)\s*px", re.I)
STICKER_EXTS = (".gif", ".png", ".jpg", ".jpeg", ".webp")


def resolve_sticker_dir(sticker_dir: str = "", bot_root: str = "") -> Path | None:
    """按优先级查找可用表情包目录：用户自定义目录 -> 程序内置 表情包/ -> 本地 Miku_bot/表情包。"""
    candidates: list[Path] = []
    if isinstance(sticker_dir, str) and sticker_dir.strip():
        candidates.append(Path(sticker_dir.strip()))
    candidates.append(app_root() / "表情包")
    if isinstance(bot_root, str) and bot_root.strip():
        candidates.append(Path(bot_root.strip()) / "表情包")
    for folder in candidates:
        try:
            if folder.is_dir():
                return folder.resolve()
        except OSError:
            continue
    return None


def _allowed_sticker_folders(bot_root, sticker_dir=""):
    folders = []
    for raw in (sticker_dir, str(app_root() / "表情包")):
        if isinstance(raw, str) and raw.strip():
            try:
                p = Path(raw.strip()).resolve()
                if p.is_dir() and p not in folders:
                    folders.append(p)
            except OSError:
                pass
    if isinstance(bot_root, (str, Path)) and str(bot_root).strip():
        try:
            p = (Path(bot_root).resolve() / "表情包")
            if p.is_dir() and p not in folders:
                folders.append(p)
        except OSError:
            pass
    return folders


def cache_sticker(source, bot_root, data_root, *, sticker_dir=""):
    """Return a content-addressed filename only for artwork from the configured/bundled pack."""
    if not isinstance(source, str):
        return None
    try:
        folders = _allowed_sticker_folders(bot_root, sticker_dir)
        path = Path(source).resolve(strict=True)
        if not folders or path.parent not in folders or path.suffix.lower() not in STICKER_EXTS:
            return None
        with path.open("rb") as stream:
            content = stream.read(10 * 1024 * 1024 + 1)
        if len(content) > 10 * 1024 * 1024 or not QImageReader(str(path)).canRead():
            return None
        name = hashlib.sha256(content).hexdigest() + path.suffix.lower()
        dest = Path(data_root) / CACHE / name
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as output:
                    temp = Path(output.name)
                    output.write(content)
                temp.replace(dest)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        return name
    except (OSError, ValueError, RuntimeError):
        return None


def _name(record):
    value = record.get("sticker")
    return value if isinstance(value, str) and _NAME.fullmatch(value) else None


def sticker_reader(path, edge):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid():
        reader.setScaledSize(size.scaled(QSize(edge, edge), Qt.KeepAspectRatio))
    return reader


def sticker_html(record):
    name = _name(record)
    if not name:
        return ""
    return f"<br><a href='miku-sticker:{name}' style='text-decoration:none'><img src='miku-sticker:{name}'></a>"


class StickerPreviewDialog(QDialog):
    """轻量表情包大图预览框：支持动图 QMovie 与静图缩放展示及另存为。"""

    MAX_EDGE = 320

    def __init__(self, sticker_path: Path, parent=None):
        super().__init__(parent)
        self.sticker_path = Path(sticker_path)
        self._movie = None
        self.setWindowTitle("表情包预览")
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setStyleSheet(
            "QDialog { background: #f5faf7; }"
            "QLabel#stickerStage { background: #ffffff; border: 1px solid #deebe4; border-radius: 12px; padding: 12px; }"
            "QLabel#previewHint { color: #6c8980; font-size: 12px; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        self.stage = QLabel(self)
        self.stage.setObjectName("stickerStage")
        self.stage.setAlignment(Qt.AlignCenter)
        self.stage.setMinimumSize(180, 180)
        layout.addWidget(self.stage, 1)

        self.hint_label = QLabel("", self)
        self.hint_label.setObjectName("previewHint")
        self.hint_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.hint_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.save_button = QPushButton("另存为…", self)
        self.save_button.clicked.connect(self.save_as)
        self.close_button = QPushButton("关闭", self)
        self.close_button.setObjectName("primary")
        self.close_button.clicked.connect(self.close)
        row.addWidget(self.save_button)
        row.addWidget(self.close_button)
        layout.addLayout(row)

        self._load_media()
        self.adjustSize()

    def _load_media(self):
        reader = sticker_reader(self.sticker_path, self.MAX_EDGE)
        scaled = reader.scaledSize()
        if reader.supportsAnimation() and reader.canRead():
            movie = QMovie(str(self.sticker_path), parent=self)
            if scaled.isValid():
                movie.setScaledSize(scaled)
            self._movie = movie
            self.stage.setMovie(movie)
            movie.start()
            self.hint_label.setText("动态表情包 · 点击「另存为」可保存到本地")
        else:
            img = reader.read()
            if not img.isNull():
                self.stage.setPixmap(QPixmap.fromImage(img))
                self.hint_label.setText(f"{img.width()} × {img.height()} · 点击「另存为」可保存到本地")
            else:
                self.stage.setText("表情包暂不可预览")
                self.save_button.setEnabled(False)

    def save_as(self) -> str:
        ext = self.sticker_path.suffix.lower() or ".png"
        default_name = f"miku-sticker{ext}"
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "另存表情包",
            default_name,
            f"图片文件 (*{ext});;所有文件 (*.*)",
        )
        if not chosen:
            return ""
        try:
            shutil.copy2(self.sticker_path, chosen)
            self.hint_label.setText("已保存到本地。")
            return chosen
        except OSError:
            self.hint_label.setText("保存失败，请检查目标目录权限。")
            return ""

    def hideEvent(self, event):
        if self._movie is not None:
            self._movie.setPaused(True)
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self._movie is not None:
            if self._movie.state() == QMovie.NotRunning:
                self._movie.start()
            else:
                self._movie.setPaused(False)

    def closeEvent(self, event):
        if self._movie is not None:
            self._movie.stop()
        super().closeEvent(event)


class StickerBrowser(QTextBrowser):
    """Use local QTextDocument resources. Only visible GIFs need a running decoder."""

    quote_requested = Signal(dict)
    regenerate_requested = Signal()
    thinking_toggled = Signal(int)
    sticker_clicked = Signal(str)

    def __init__(self, root):
        super().__init__()
        self.root = root
        self._stills = {}
        self._movies = {}
        self._blocks = {}
        self._message_entries = []
        self._archive_count = 0
        self._preview_dialog = None
        self.verticalScrollBar().valueChanged.connect(self._sync_movies)
        self.anchorClicked.connect(self._on_anchor_clicked)

    def _ensure_sticker_resource(self, name: str):
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return
        if name in self._movies or name in self._stills:
            return
        path = Path(self.root) / CACHE / name
        reader = sticker_reader(path, 112)
        if reader.supportsAnimation() and reader.canRead():
            movie = QMovie(str(path), parent=self)
            movie.setScaledSize(reader.scaledSize())
            movie.frameChanged.connect(lambda _, key=name: self._frame(key))
            self._movies[name] = movie
            movie.jumpToFrame(0)
        else:
            still = self._stills[name] = reader.read()
            self.document().addResource(QTextDocument.ImageResource, QUrl("miku-sticker:" + name), still)

    def _index_movie_blocks(self, start_block: int = 0):
        if not self._movies:
            return
        block = self.document().findBlockByNumber(max(0, int(start_block)))
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                fmt = it.fragment().charFormat()
                if fmt.isImageFormat():
                    name = fmt.toImageFormat().name().removeprefix("miku-sticker:")
                    if name in self._movies:
                        blocks = self._blocks.setdefault(name, [])
                        bnum = block.blockNumber()
                        if not blocks or blocks[-1] != bnum:
                            blocks.append(bnum)
                it += 1
            block = block.next()

    def set_messages(self, content, records, *, archive_count=None):
        records = list(records or ())
        if archive_count is not None:
            self._archive_count = max(0, int(archive_count))
        names = {name for record in records if isinstance(record, dict) and (name := _name(record))}
        names.update(_STICKER_SRC_RE.findall(content or ""))
        for name in self._movies.keys() - names:
            movie = self._movies.pop(name)
            movie.stop()
            movie.deleteLater()
        for name in self._stills.keys() - names:
            del self._stills[name]
        for name in names:
            self._ensure_sticker_resource(name)
        self.setHtml(content)
        self._blocks = {}
        self._index_movie_blocks(0)
        self._message_entries = []
        total_blocks = self.document().blockCount()
        offset = max(0, total_blocks - 2 * len(records))
        for idx, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            start_b = offset + 2 * idx
            end_b = min(total_blocks - 1, start_b + 1)
            self._message_entries.append({
                "index": idx,
                "seq": self._archive_count + idx + 1,
                "role": str(record.get("role") or "assistant"),
                "text": str(record.get("text") or ""),
                "time": str(record.get("time") or ""),
                "sticker": _name(record),
                "start_block": start_b,
                "end_block": end_b,
            })
        self._sync_movies()

    def set_messages_html(self, content, records=None, *, archive_count=None):
        """全量刷新聊天区 HTML（用于清空、归档翻卷或展开思考摘要时）。"""
        self.set_messages(content, records or (), archive_count=archive_count)

    def append_message_html(self, html_fragment: str, stickers=None, *, record=None, index=None, seq=None):
        """利用 QTextCursor.End 增量追加消息 HTML，仅对新插入块索引动图以消除长对话重排抖动。"""
        if not isinstance(html_fragment, str) or not html_fragment:
            return (0, 0)
        names = set(_STICKER_SRC_RE.findall(html_fragment))
        if isinstance(stickers, str):
            if _NAME.fullmatch(stickers):
                names.add(stickers)
        elif stickers:
            for item in stickers:
                if isinstance(item, str) and _NAME.fullmatch(item):
                    names.add(item)
        if isinstance(record, dict):
            rec_sticker = _name(record)
            if rec_sticker:
                names.add(rec_sticker)
        for name in names:
            self._ensure_sticker_resource(name)

        doc = self.document()
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.End)
        if doc.isEmpty():
            start_block = 0
            cursor.insertHtml(html_fragment)
        else:
            start_block = doc.blockCount()
            bfmt = QTextBlockFormat()
            match = _TOP_MARGIN_RE.search(html_fragment[:120])
            bfmt.setTopMargin(float(match.group(1)) if match else 16.0)
            bfmt.setBottomMargin(12.0)
            cursor.insertBlock(bfmt, QTextCharFormat())
            cursor.insertHtml(html_fragment)
        end_block = max(start_block, doc.blockCount() - 1)
        self._index_movie_blocks(start_block)

        entry_index = len(self._message_entries) if index is None else int(index)
        entry_seq = (self._archive_count + entry_index + 1) if seq is None else int(seq)
        if isinstance(record, dict):
            entry_role = str(record.get("role") or "assistant")
            entry_text = str(record.get("text") or "")
            entry_time = str(record.get("time") or "")
            entry_sticker = _name(record)
        else:
            lines = []
            for bnum in range(start_block, end_block + 1):
                blk = doc.findBlockByNumber(bnum)
                if blk.isValid():
                    lines.append(blk.text())
            entry_role = "user" if lines and lines[0].startswith("你") else "assistant"
            entry_text = "\n".join(lines[1:] if len(lines) > 1 else lines)
            entry_time = ""
            entry_sticker = next(iter(names), None)
        self._message_entries.append({
            "index": entry_index,
            "seq": entry_seq,
            "role": entry_role,
            "text": entry_text,
            "time": entry_time,
            "sticker": entry_sticker,
            "start_block": start_block,
            "end_block": end_block,
        })
        self._sync_movies()
        return (start_block, end_block)

    def open_sticker_preview(self, name: str):
        """打开轻量表情包大图预览框（支持动图与静图及另存为）。"""
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return None
        path = Path(self.root) / CACHE / name
        if not path.is_file():
            return None
        if self._preview_dialog is not None:
            self._preview_dialog.close()
            self._preview_dialog.deleteLater()
            self._preview_dialog = None
        dlg = StickerPreviewDialog(path, self)
        self._preview_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def _on_anchor_clicked(self, url: QUrl):
        href = url.toString()
        if href.startswith("miku-sticker:"):
            name = href.removeprefix("miku-sticker:")
            self.sticker_clicked.emit(name)
            self.open_sticker_preview(name)
        elif href.startswith("miku-thinking:"):
            raw_idx = href.removeprefix("miku-thinking:")
            try:
                self.thinking_toggled.emit(int(raw_idx))
            except ValueError:
                pass

    def _sticker_at_pos(self, pos: QPoint) -> str | None:
        href = self.anchorAt(pos)
        if href and href.startswith("miku-sticker:"):
            name = href.removeprefix("miku-sticker:")
            if _NAME.fullmatch(name):
                return name
        cursor = self.cursorForPosition(pos)
        for probe_pos in (cursor.position(), cursor.position() + 1):
            if probe_pos <= 0:
                continue
            probe = QTextCursor(self.document())
            probe.setPosition(min(probe_pos, max(0, self.document().characterCount() - 1)))
            fmt = probe.charFormat()
            if fmt.isImageFormat():
                name = fmt.toImageFormat().name().removeprefix("miku-sticker:")
                if _NAME.fullmatch(name):
                    return name
        return None

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and not self.textCursor().hasSelection():
            pos = event.position().toPoint()
            if not self.anchorAt(pos):
                sticker = self._sticker_at_pos(pos)
                if sticker:
                    self.sticker_clicked.emit(sticker)
                    self.open_sticker_preview(sticker)
        super().mouseReleaseEvent(event)

    def _entry_at_pos(self, pos: QPoint) -> dict | None:
        if not self._message_entries:
            return None
        block_num = self.cursorForPosition(pos).blockNumber()
        for entry in self._message_entries:
            if entry["start_block"] <= block_num <= entry["end_block"]:
                return entry
        return None

    def _build_quote_for_entry(self, entry: dict) -> dict | None:
        if not isinstance(entry, dict):
            return None
        target_seq = int(entry.get("seq") or 0)
        if target_seq <= 0:
            target_seq = int(entry.get("index", 0)) + 1
        rows = []
        for item in self._message_entries:
            seq = int(item.get("seq") or (item.get("index", 0) + 1))
            rows.append((seq, {
                "role": item.get("role", "assistant"),
                "text": item.get("text", ""),
                "time": item.get("time", ""),
            }))
        return build_archive_quote(rows, target_seq)

    def build_context_menu(self, pos: QPoint) -> QMenu:
        """构建消息右键菜单（复制文本 / 引用接着聊 / 重生成 / 预览表情包）。"""
        menu = QMenu(self)
        if self.textCursor().hasSelection():
            copy_sel = menu.addAction("复制选中内容")
            copy_sel.triggered.connect(self.copy)
        entry = self._entry_at_pos(pos)
        if entry is not None and entry.get("text"):
            copy_msg = menu.addAction("复制消息文本")
            text_val = entry["text"]
            copy_msg.triggered.connect(lambda _=False, t=text_val: QGuiApplication.clipboard().setText(t))
            quote = self._build_quote_for_entry(entry)
            if quote is not None:
                quote_act = menu.addAction("引用这条接着聊")
                quote_act.triggered.connect(lambda _=False, q=quote: self.quote_requested.emit(q))
        if self._message_entries:
            regen_act = menu.addAction("重新生成最后一条回复")
            regen_act.triggered.connect(self.regenerate_requested.emit)
        sticker = self._sticker_at_pos(pos) or (entry.get("sticker") if entry else None)
        if sticker:
            preview_act = menu.addAction("放大预览表情包")
            preview_act.triggered.connect(lambda _=False, s=sticker: self.open_sticker_preview(s))
        return menu

    def contextMenuEvent(self, event):
        menu = self.build_context_menu(event.pos())
        if menu.actions():
            menu.exec(event.globalPos())

    def _frame(self, name):
        movie = self._movies.get(name)
        if movie is not None:
            self.document().addResource(QTextDocument.ImageResource, QUrl("miku-sticker:" + name), movie.currentImage())
            self.viewport().update()

    def _sync_movies(self):
        if not self._movies:
            return
        first = self.cursorForPosition(QPoint(0, 0)).blockNumber()
        last = self.cursorForPosition(self.viewport().rect().bottomRight()).blockNumber()
        for name, movie in self._movies.items():
            visible = self.isVisible() and any(first <= n <= last for n in self._blocks.get(name, ()))
            if visible and movie.state() == QMovie.NotRunning:
                movie.start()
            elif movie.state() != QMovie.NotRunning:
                movie.setPaused(not visible)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_movies()

    def hideEvent(self, event):
        super().hideEvent(event)
        for movie in self._movies.values():
            movie.setPaused(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_movies()

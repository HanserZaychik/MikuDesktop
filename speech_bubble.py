"""Text and sticker bubbles anchored to the desktop companion."""
import time

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import QColor, QFontMetrics, QMovie, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from chat_stickers import sticker_reader
from miku_fonts import MIKU_SPEECH_COLOR, speech_css_font_stack, speech_font


# 四个尾巴方向的内边距总和保持恒定（水平 38px、垂直 38px），避免切换方向时尺寸抖动，同时确保内容与圆角边框保持足够安全间距。
EDGE_MARGINS = {
    "bottom": (19, 15, 19, 23),
    "top": (19, 23, 19, 15),
    "left": (23, 19, 15, 19),
    "right": (15, 19, 23, 19),
}


class Bubble(QWidget):
    def __init__(self, owner):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.owner = owner
        self._tail_x = self.width()/2
        self._tail_y = 0
        self._tail_edge = "bottom"
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("Miku · 悄悄话")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*EDGE_MARGINS["bottom"])
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.PlainText)
        self.label.setMaximumWidth(270)
        layout.addWidget(self.label)
        self.movie = None
        self.apply_miku_font()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)

    def _apply_font_style(self, mode=None):
        font = speech_font(17) if mode is None else speech_font(17, mode=mode)
        stack = speech_css_font_stack() if mode is None else speech_css_font_stack(mode)
        self.label.setStyleSheet(
            f"color:{MIKU_SPEECH_COLOR}; background:transparent; font-family:{stack}; font-size:17px;"
        )
        self.label.setFont(font)
        self.label.ensurePolished()

    def _compute_text_width(self, text):
        max_w = min(305, max(1, self.owner.area().width() - 16))
        fm = QFontMetrics(self.label.font())
        lines = text.splitlines() or [text]
        max_line_w = max((fm.horizontalAdvance(line) for line in lines), default=0)
        # 左右安全边距恒为 38px，叠加 10px 容错余量，避免短句硬锁 305px 或意外折行。
        natural_w = max_line_w + 38 + 10
        return min(max_w, max(116, natural_w))

    def _refit_text_geometry(self, text):
        width = self._compute_text_width(text)
        content_w = max(1, width - 38)
        self.label.setWordWrap(True)
        self.label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.label.setMinimumSize(0, 0)
        self.label.setMaximumSize(content_w, 16777215)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        self.setFixedWidth(width)
        self.layout().activate()
        height = self.layout().heightForWidth(width)
        if height <= 0:
            height = self.sizeHint().height()
        fm = QFontMetrics(self.label.font())
        text_rect = fm.boundingRect(QRect(0, 0, content_w, 10000), Qt.AlignLeft | Qt.TextWordWrap, text)
        min_h = text_rect.height() + 38 + 4
        self.resize(width, max(1, height, min_h))

    def apply_miku_font(self, mode=None):
        """应用 Miku 说话字体（霞鹜文楷 Lite Regular / 系统雅黑）与定案黛竹青色。"""
        self._apply_font_style(mode=mode)
        if self.isVisible() and self.movie is None and self.label.text():
            self._refit_text_geometry(self.label.text())
            self.reposition()
        self.update()

    def _apply_edge_margins(self, edge):
        margins = EDGE_MARGINS.get(edge, EDGE_MARGINS["bottom"])
        layout = self.layout()
        current = layout.contentsMargins()
        if (current.left(), current.top(), current.right(), current.bottom()) != margins:
            layout.setContentsMargins(*margins)
            layout.activate()

    def say(self, text, seconds=None, animate_mouth=True):
        if self.owner.controller.active_mode != "normal":
            return
        self.owner.talk_until = time.monotonic()+min(8, max(2, len(text)*.07)) if animate_mouth else 0.0
        if len(text) > 145:
            text = text[:130].rstrip() + "…\n双击我查看完整回复。"
        self._clear_movie()
        self._apply_edge_margins("bottom")
        self._apply_font_style()
        self.label.setText(text)
        self._refit_text_geometry(text)
        self.reposition()
        self.show()
        self.raise_()
        self.timer.start(int(1000 * (seconds or min(30, max(10, len(text) * .24)))))

    def show_sticker(self, path, label):
        self._clear_movie()
        self._apply_edge_margins("bottom")
        reader = sticker_reader(path, 138)
        # 展示表情包时必须关闭 wordWrap，避免 QLabel::heightForWidth 按空文本返回 0 导致气泡压扁裁切图片。
        self.label.setWordWrap(False)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setAccessibleName(label)
        size = reader.scaledSize()
        if reader.supportsAnimation():
            self.movie = QMovie(str(path), parent=self)
            if size.isValid():
                self.movie.setScaledSize(size)
            self.label.setMovie(self.movie)
            self.movie.start()
            if not size.isValid():
                self.movie.jumpToFrame(0)
                raw_size = self.movie.currentImage().size()
                if raw_size.isValid():
                    size = raw_size.scaled(QSize(138, 138), Qt.KeepAspectRatio)
                    self.movie.setScaledSize(size)
        else:
            image = reader.read()
            if not size.isValid() and not image.isNull():
                size = image.size().scaled(QSize(138, 138), Qt.KeepAspectRatio)
                image = image.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.label.setPixmap(QPixmap.fromImage(image))
        if not size.isValid():
            size = QSize(138, 138)
        self.owner.talk_until = 0
        self.label.setFixedSize(size)
        margins = self.layout().contentsMargins()
        width = max(55, size.width() + margins.left() + margins.right())
        height = max(55, size.height() + margins.top() + margins.bottom())
        self.setFixedSize(width, height)
        self.layout().activate()
        self.reposition()
        self.show()
        self.raise_()
        self.timer.start(6500)

    def _clear_movie(self):
        self.label.setAccessibleName("")
        if self.movie is not None:
            self.label.clear()
            self.movie.stop()
            self.movie.deleteLater()
            self.movie = None

    def hideEvent(self, event):
        self._clear_movie()
        super().hideEvent(event)

    def reposition(self):
        anchor = self.owner.mapToGlobal(self.owner.bubble_head_anchor())
        area = self.owner.area().adjusted(8, 8, -8, -8)
        w, h = self.width(), self.height()
        pet = self.owner.frameGeometry()
        cheek = QPoint(anchor.x(), anchor.y()+round(pet.width()*.27))
        radius = max(20, round(pet.width()*.24))
        face = QRect(anchor.x()-radius, anchor.y()+1, 2*radius+1, 2*radius)
        player = getattr(self.owner.controller, "mini_player", None)
        obstacles = [face]
        if player is not None and player.isVisible():
            obstacles.append(player.frameGeometry().adjusted(-4,-4,4,4))
        centered = anchor.x()-w//2
        sides = ((pet.left()-w-4, "right"), (pet.right()+5, "left"))
        places = [(centered, anchor.y()-h+1, "bottom")]
        places.extend((x, cheek.y()-h//2, edge) for x,edge in sides)
        if len(obstacles) > 1:
            panel = obstacles[1]
            # At a top corner the player often sits beside Miku. A bubble
            # just under its controls can still point sideways at her cheek.
            places.extend((x, panel.bottom()+1, edge) for x,edge in sides)
            places.extend(((centered, panel.top()-h, "bottom"),
                           (panel.left()-w, cheek.y()-h//2, "right"),
                           (panel.right()+1, cheek.y()-h//2, "left"),
                           (centered, max(face.bottom(),panel.bottom())+1, "top")))
        places.append((centered, pet.bottom()+5, "top"))
        best = None
        for x, y, edge in places:
            left = max(area.left(), min(x, area.right()+1-w))
            top = max(area.top(), min(y, area.bottom()+1-h))
            rect = QRect(left,top,w,h)
            if edge == "right" and rect.right() > face.left() or edge == "left" and rect.left() < face.right():
                continue
            overlap = 0
            for obstacle in obstacles:
                hit = rect.intersected(obstacle)
                overlap += hit.width()*hit.height()
            if best is None or overlap < best[0]:
                best = (overlap, rect.topLeft(), edge)
            if overlap == 0:
                break
        _, position, edge = best
        self._apply_edge_margins(edge)
        if self.pos() != position:
            self.move(position)
        tip_x = max(2, min(w-2, anchor.x()-position.x()))
        tip_y = max(2, min(h-2, cheek.y()-position.y()))
        if (tip_x,tip_y,edge) != (self._tail_x,self._tail_y,self._tail_edge):
            self._tail_x, self._tail_y, self._tail_edge = tip_x, tip_y, edge
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        edge = self._tail_edge
        # 四周预留外投影安全边距（同时确保贴纸 138x138 内容与尾巴像素锚点 100% 居中不裁切）
        if edge == "bottom":
            rect = QRectF(3.5, 2.5, w - 7.0, h - 14.5)
        elif edge == "top":
            rect = QRectF(3.5, 11.5, w - 7.0, h - 16.0)
        elif edge == "left":
            rect = QRectF(11.5, 2.5, w - 15.0, h - 7.0)
        else:
            rect = QRectF(3.5, 2.5, w - 15.0, h - 7.0)

        # 两层轻柔青黛外投影，增强纯白文档与深色壁纸下的浮层边界层次感
        painter.setPen(Qt.NoPen)
        shadow_outer = QPainterPath()
        shadow_outer.addRoundedRect(rect.adjusted(-1.5, 0.5, 1.5, 3.0), 16.5, 16.5)
        painter.setBrush(QColor(38, 68, 56, 16))
        painter.drawPath(shadow_outer)
        shadow_inner = QPainterPath()
        shadow_inner.addRoundedRect(rect.adjusted(-0.5, 1.0, 0.5, 2.0), 15.5, 15.5)
        painter.setBrush(QColor(38, 68, 56, 26))
        painter.drawPath(shadow_inner)

        body = QPainterPath()
        body.addRoundedRect(rect, 15, 15)
        tail = QPainterPath()
        if edge in ("top", "bottom"):
            base = max(25, min(w - 25, self._tail_x))
            lip, end = (rect.top() + 1, 1) if edge == "top" else (rect.bottom() - 1, h - 1)
            tail.moveTo(base - 8, lip)
            tail.lineTo(self._tail_x, end)
            tail.lineTo(base + 8, lip)
        else:
            margin = min(24, h / 2)
            base = max(margin, min(h - margin, self._tail_y))
            lip, end = (rect.left() + 1, 1) if edge == "left" else (rect.right() - 1, w - 1)
            tail.moveTo(lip, base - 7)
            tail.lineTo(end, self._tail_y)
            tail.lineTo(lip, base + 7)
        tail.closeSubpath()
        painter.setPen(QPen(QColor("#BBDAD0"), 1.0))
        painter.setBrush(QColor(252, 255, 253, 248))
        painter.drawPath(body.united(tail))

    def mousePressEvent(self, event):
        self.owner.controller.open_chat()
        self.hide()

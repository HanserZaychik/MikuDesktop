"""「花间周记」宣纸小信界面：宣纸双框画布、玄冬楷书抬头与朱红邮戳、霞鹜文楷黛竹青正文与异步 AI 润色。"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import html
from pathlib import Path
import threading

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app_paths import app_root
from desktop_memory import DesktopMemory, MEMORY_ERRORS
from miku_fonts import (
    FONT_MODE_HANDWRITING,
    MIKU_SPEECH_COLOR,
    ceremony_css_font_stack,
    ceremony_font,
    ensure_miku_fonts_loaded,
    speech_css_font_stack,
    speech_font,
    tabular_num_font,
    ui_sans_css_font_stack,
    ui_sans_font,
)
from settings_widgets import ensure_ui_icons_registered, install_no_wheel_guard
from weekly_letter import (
    LetterRecord,
    PeriodDigest,
    collect_period_digest,
    format_period_badge,
    format_stamp_date,
    generate_or_load_letter,
    load_letter_record,
    normalize_period_kind,
    polish_and_save_letter,
)

VERMILION_STAMP_COLOR = "#B84A39"


def _rice_paper_tile_path() -> Path:
    return app_root() / "assets" / "textures" / "rice_paper_tile.webp"


@lru_cache(maxsize=1)
def _load_rice_paper_tile() -> QImage | None:
    """惰性加载共享冷压宣纸纤维无缝底纹；缺失或损坏时静默跳过。"""
    path = _rice_paper_tile_path()
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        img = QImage(str(path))
    except OSError:
        return None
    if img.isNull():
        return None
    return img.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def _paint_rice_paper_texture(p: QPainter, rect: QRectF, radius: float, *, opacity: float = 0.19) -> bool:
    tile = _load_rice_paper_tile()
    if tile is None:
        return False
    p.save()
    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    p.setClipPath(clip, Qt.IntersectClip)
    p.setOpacity(max(0.0, min(1.0, float(opacity))))
    p.fillRect(rect, QBrush(tile))
    p.restore()
    return True


def _build_dialog_style() -> str:
    ui_sans_css = ui_sans_css_font_stack()
    return f"""
QDialog#weeklyLetterDialog {{
    background: #f5faf7;
    color: #24443f;
    font-family: {ui_sans_css};
    font-size: 13px;
}}
QLabel#toolbarHint {{
    color: #5b7c70;
    font-family: {ui_sans_css};
    font-size: 12px;
    background: transparent;
}}
QLabel#letterStatus {{
    color: #5d7e72;
    font-family: {ui_sans_css};
    font-size: 11px;
    background: transparent;
}}
QLabel#statChip {{
    background: #eef6f1;
    color: #2c5b4d;
    border: 1px solid #d4e4dc;
    border-radius: 9px;
    padding: 3px 8px;
    font-family: {ui_sans_css};
    font-size: 11px;
}}
QPushButton {{
    background: #e6f1ea;
    color: #245245;
    border: 1px solid #cfe0d8;
    border-radius: 9px;
    padding: 6px 12px;
    font-family: {ui_sans_css};
    font-size: 12px;
}}
QPushButton:hover {{
    background: #d7eae0;
    border-color: #b7d3c6;
}}
QPushButton:disabled {{
    background: #e1eae5;
    color: #8ca299;
    border-color: #d6e2dc;
}}
QPushButton#periodTab {{
    background: #ebf4ef;
    color: #356356;
    border: 1px solid #cfe0d8;
    border-radius: 9px;
    padding: 5px 10px;
    font-weight: 500;
}}
QPushButton#periodTab:checked {{
    background: #397e6e;
    color: #ffffff;
    border-color: #397e6e;
    font-weight: 600;
}}
QPushButton#starBtn {{
    background: #faf5e9;
    color: #8b6830;
    border: 1px solid #e3d2ab;
    border-radius: 9px;
    padding: 5px 10px;
    font-weight: 600;
}}
QPushButton#starBtn:hover {{
    background: #f5ebd5;
}}
QPushButton#starBtn[starred="true"] {{
    background: #f6e7c5;
    color: #965718;
    border-color: #d7ae62;
}}
QPushButton#primary {{
    background: #397e6e;
    color: #ffffff;
    border: 1px solid #327263;
    font-weight: 600;
}}
QPushButton#primary:hover {{
    background: #2c6a5b;
}}
QPushButton#primary:disabled {{
    background: #b7cfc5;
    color: #f4faf7;
    border-color: #b7cfc5;
}}
QComboBox#historyCombo {{
    background: #ffffff;
    color: #24443f;
    border: 1px solid #cfe0d8;
    border-radius: 8px;
    padding: 4px 26px 4px 9px;
    min-height: 22px;
    font-family: {ui_sans_css};
    font-size: 12px;
}}
QComboBox#historyCombo:hover {{
    border-color: #93bfb0;
}}
QComboBox#historyCombo::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
}}
QComboBox#historyCombo::down-arrow {{
    image: url(:/miku_ui/chevron_down.png);
    width: 12px;
    height: 12px;
}}
QComboBox#historyCombo QAbstractItemView {{
    background: #fcfdfb;
    color: #24443f;
    border: 1px solid #c6ddd2;
    selection-background-color: #e3f2eb;
    selection-color: #1c4e41;
    outline: 0;
}}
"""


_DIALOG_STYLE = _build_dialog_style()


class _PolishRelay(QObject):
    """将后台线程的 AI 润色结果安全转发回 Qt 主线程。"""

    finished = Signal(int, bool, object, str)


class _PostmarkOverlay(QWidget):
    """覆盖在宣纸卡面右下角的朱红邮戳（鼠标事件完全穿透，不阻碍信纸滚动）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self._stamp_date = "2026.W01"
        self.setFixedSize(118, 86)

    def set_stamp_date(self, text: str):
        self._stamp_date = str(text or "MIKU").strip()
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        stamp_color = QColor(VERMILION_STAMP_COLOR)

        # 左侧小巧朱红方闲章「花信」
        seal_rect = QRectF(4.0, 44.0, 22.0, 34.0)
        p.save()
        p.translate(seal_rect.center())
        p.rotate(-3.0)
        p.translate(-seal_rect.center())
        fill_seal = QColor(stamp_color)
        fill_seal.setAlpha(204)
        p.setPen(Qt.NoPen)
        p.setBrush(fill_seal)
        p.drawRoundedRect(seal_rect, 4.0, 4.0)
        p.setPen(QColor(252, 248, 240, 238))
        p.setFont(ui_sans_font(11, weight=QFont.Bold))
        p.drawText(QRectF(seal_rect.left(), seal_rect.top() + 2.0, seal_rect.width(), 15.0), Qt.AlignCenter, "花")
        p.drawText(QRectF(seal_rect.left(), seal_rect.top() + 17.0, seal_rect.width(), 15.0), Qt.AlignCenter, "信")
        p.restore()

        # 右侧主圆形朱红邮戳：「花间邮驿」「初音寄」+ 周期日期戳
        cx, cy = 74.0, 43.0
        outer_r = 37.0
        inner_r = 31.0

        p.save()
        p.translate(cx, cy)
        p.rotate(-8.0)

        # 极浅朱红印泥底晕
        tint = QColor(stamp_color)
        tint.setAlpha(18)
        p.setPen(Qt.NoPen)
        p.setBrush(tint)
        p.drawEllipse(QPointF(0.0, 0.0), outer_r, outer_r)

        # 双圈朱红印环
        ring_outer = QColor(stamp_color)
        ring_outer.setAlpha(220)
        p.setPen(QPen(ring_outer, 1.8))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(0.0, 0.0), outer_r, outer_r)

        ring_inner = QColor(stamp_color)
        ring_inner.setAlpha(165)
        p.setPen(QPen(ring_inner, 1.0, Qt.DashLine))
        p.drawEllipse(QPointF(0.0, 0.0), inner_r, inner_r)

        # 中央双细横栏
        bar_pen = QPen(QColor(stamp_color.red(), stamp_color.green(), stamp_color.blue(), 175), 0.9)
        p.setPen(bar_pen)
        p.drawLine(QPointF(-27.0, -11.0), QPointF(27.0, -11.0))
        p.drawLine(QPointF(-27.0, 12.0), QPointF(27.0, 12.0))

        # 印文：顶部小字用清晰功能无衬线体、中心大字玄冬楷书、底部日期用等宽数字 11px
        ink = QColor(stamp_color)
        ink.setAlpha(232)
        p.setPen(ink)

        p.setFont(ui_sans_font(11, weight=QFont.DemiBold))
        p.drawText(QRectF(-29.0, -28.0, 58.0, 16.0), Qt.AlignCenter, "花间邮驿")

        p.setFont(ceremony_font(16, mode=FONT_MODE_HANDWRITING))
        p.drawText(QRectF(-28.0, -11.0, 56.0, 23.0), Qt.AlignCenter, "初音寄")

        p.setFont(tabular_num_font(11, weight=QFont.DemiBold))
        p.drawText(QRectF(-30.0, 12.5, 60.0, 15.0), Qt.AlignCenter, self._stamp_date)

        p.restore()
        p.end()


class LetterPaperCanvas(QWidget):
    """自绘宣纸信笺卡面：暖宣纸渐变、青金双细框、宣纸微格线、玄冬楷书抬头、霞鹜文楷正文与朱红邮戳。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        ensure_miku_fonts_loaded()
        self.setObjectName("letterPaperCanvas")
        self.setMinimumSize(360, 340)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(24, 20, 24, 18)
        root_layout.setSpacing(6)

        # 抬头区：玄冬楷书主标题 + 右侧信源小徽标
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        lot_stack = ceremony_css_font_stack(FONT_MODE_HANDWRITING)
        speech_stack = speech_css_font_stack(FONT_MODE_HANDWRITING)

        self.title_label = QLabel("花间周记", self)
        self.title_label.setObjectName("letterTitle")
        self.title_label.setFont(ceremony_font(22, mode=FONT_MODE_HANDWRITING))
        self.title_label.setStyleSheet(
            f"color: #21493E; background: transparent; font-family: {lot_stack}; font-size: 22px;"
        )
        self.title_label.setTextFormat(Qt.PlainText)

        self.source_badge = QLabel("手写离线", self)
        self.source_badge.setObjectName("letterSourceBadge")
        self.source_badge.setFont(ui_sans_font(11, weight=QFont.DemiBold))
        self.source_badge.setStyleSheet(
            "background: rgba(235, 243, 237, 210); color: #3d6d5f;"
            "border: 1px solid #cddfd4; border-radius: 8px; padding: 2px 7px;"
        )
        self.source_badge.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        header_row.addWidget(self.title_label, 1)
        header_row.addWidget(self.source_badge, 0, Qt.AlignVCenter)
        root_layout.addLayout(header_row)

        # 副题日期徽章（玄冬楷书 15px）：如「二零二六年冬 · 第49周」
        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 2)
        sub_row.setSpacing(8)

        self.period_label = QLabel("二零二六年冬 · 第1周", self)
        self.period_label.setObjectName("letterPeriodBadge")
        self.period_label.setFont(ceremony_font(15, mode=FONT_MODE_HANDWRITING))
        self.period_label.setStyleSheet(
            f"color: #6b5c3d; background: rgba(246, 239, 222, 185); font-family: {lot_stack}; font-size: 15px;"
            "border: 1px solid #e5d8b8; border-radius: 7px; padding: 1px 8px;"
        )
        self.period_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

        self.date_range_label = QLabel("", self)
        self.date_range_label.setFont(tabular_num_font(11))
        self.date_range_label.setStyleSheet("color: #7d8f86; background: transparent;")

        sub_row.addWidget(self.period_label, 0, Qt.AlignVCenter)
        sub_row.addWidget(self.date_range_label, 0, Qt.AlignVCenter)
        sub_row.addStretch(1)
        root_layout.addLayout(sub_row)

        # 抬头细青金分隔线
        divider = QFrame(self)
        divider.setFixedHeight(1)
        divider.setStyleSheet("background: #e2d9c2; border: none;")
        root_layout.addWidget(divider)

        # 正文阅读区：强制锁死霞鹜文楷 Lite Regular 15px + 黛竹青 #1E6B58 + 1.65 舒朗行距
        self.body_view = QTextBrowser(self)
        self.body_view.setObjectName("letterBodyView")
        self.body_view.setFrameShape(QFrame.NoFrame)
        self.body_view.setOpenExternalLinks(False)
        self.body_view.setReadOnly(True)
        self.body_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.body_view.setFont(speech_font(15, mode=FONT_MODE_HANDWRITING))
        self.body_view.viewport().setAutoFillBackground(False)
        self.body_view.setStyleSheet(
            f"""
            QTextBrowser#letterBodyView {{
                background: transparent;
                border: none;
                color: #21493E;
                font-family: {speech_stack};
                font-size: 15px;
                selection-background-color: #d3ebdf;
                selection-color: #174b3e;
                padding: 4px 2px 2px 2px;
            }}
            QTextBrowser#letterBodyView QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                margin: 2px 0px;
            }}
            QTextBrowser#letterBodyView QScrollBar::handle:vertical {{
                background: rgba(114, 156, 141, 130);
                border-radius: 3px;
                min-height: 24px;
            }}
            QTextBrowser#letterBodyView QScrollBar::add-line:vertical,
            QTextBrowser#letterBodyView QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            """
        )
        root_layout.addWidget(self.body_view, 1)

        # 宣纸底部独立落款与朱红邮戳栏（与正文滚动区彻底分离，绝不遮挡任何一行信笺文字）
        stamp_divider = QFrame(self)
        stamp_divider.setFixedHeight(1)
        stamp_divider.setStyleSheet("background: rgba(217, 206, 180, 150); border: none;")
        root_layout.addWidget(stamp_divider)

        footer_stamp_row = QHBoxLayout()
        footer_stamp_row.setContentsMargins(2, 2, 0, 0)
        footer_stamp_row.setSpacing(8)

        self.seal_motto = QLabel("花间小憩 · 见字安暖", self)
        self.seal_motto.setObjectName("letterSealMotto")
        self.seal_motto.setFont(speech_font(14, mode=FONT_MODE_HANDWRITING))
        self.seal_motto.setStyleSheet(
            f"color: #4f7d6f; background: transparent; font-family: {speech_stack}; font-size: 14px;"
        )
        self.postmark_overlay = _PostmarkOverlay(self)
        footer_stamp_row.addWidget(self.seal_motto, 0, Qt.AlignBottom | Qt.AlignLeft)
        footer_stamp_row.addStretch(1)
        footer_stamp_row.addWidget(self.postmark_overlay, 0, Qt.AlignBottom | Qt.AlignRight)
        root_layout.addLayout(footer_stamp_row)

    def postmark_rect(self) -> QRect:
        """返回朱红邮戳在画布内的几何区域。"""
        return QRect(self.postmark_overlay.geometry())

    def resizeEvent(self, event):
        super().resizeEvent(event)

    @staticmethod
    def _format_body_html(body: str) -> str:
        """生成锁定霞鹜文楷 + 黛竹青 #1E6B58 + 1.65 行距的信笺 HTML。"""
        stack = speech_css_font_stack(FONT_MODE_HANDWRITING).replace('"', "'")
        raw_blocks = [blk.strip() for blk in str(body or "").replace("\r\n", "\n").split("\n\n") if blk.strip()]
        if not raw_blocks:
            raw_blocks = ["桌角清风尚暖，待我们共同写下这一页。"]

        html_parts: list[str] = []
        for idx, block in enumerate(raw_blocks):
            escaped = html.escape(block).replace("\n", "<br/>")
            span = (
                f'<span style="font-family: {stack}; font-size: 15px; '
                f'color: {MIKU_SPEECH_COLOR};">{escaped}</span>'
            )
            is_signoff = block.startswith(("——", "—")) and idx == len(raw_blocks) - 1
            if is_signoff:
                html_parts.append(
                    f'<p style="margin: 10px 4px 6px 0px; text-align: right; '
                    f'line-height: 1.65;">{span}</p>'
                )
            else:
                mb = 6 if idx == len(raw_blocks) - 1 else 10
                html_parts.append(
                    f'<p style="margin: 0px 0px {mb}px 0px; text-indent: 0px; '
                    f'line-height: 1.65;">{span}</p>'
                )
        return (
            f'<div style="font-family: {stack}; font-size: 15px; '
            f'line-height: 1.65; color: {MIKU_SPEECH_COLOR};">'
            + "".join(html_parts)
            + "</div>"
        )

    def set_letter(self, record: LetterRecord, digest: PeriodDigest | None = None):
        """刷新宣纸卡面的标题、副题日期徽章、正文与右下角朱红邮戳。"""
        ensure_miku_fonts_loaded()
        self.title_label.setFont(ceremony_font(22, mode=FONT_MODE_HANDWRITING))
        self.period_label.setFont(ceremony_font(15, mode=FONT_MODE_HANDWRITING))
        self.body_view.setFont(speech_font(15, mode=FONT_MODE_HANDWRITING))

        self.title_label.setText(record.title or "花间周记")
        start_d = digest.start_day if digest is not None else None
        end_d = digest.end_day if digest is not None else None
        badge = format_period_badge(record.period_kind, record.period_key, start_d, end_d)
        self.period_label.setText(badge)
        if start_d is not None and end_d is not None:
            if record.period_kind == "annual" or start_d.year != end_d.year:
                self.date_range_label.setText(f"{start_d.strftime('%Y.%m.%d')} – {end_d.strftime('%Y.%m.%d')}")
            else:
                self.date_range_label.setText(f"{start_d.strftime('%m.%d')} – {end_d.strftime('%m.%d')}")
        else:
            self.date_range_label.setText(record.period_key)

        self.seal_motto.setText("岁华长卷 · 四时相伴" if record.period_kind == "annual" else "花间小憩 · 见字安暖")

        is_ai = record.source_mode == "ai"
        self.source_badge.setText("AI 润色" if is_ai else "手写离线")
        if is_ai:
            self.source_badge.setStyleSheet(
                "background: rgba(232, 245, 240, 225); color: #1E6B58;"
                "border: 1px solid #b5d8cb; border-radius: 8px; padding: 2px 7px;"
            )
        else:
            self.source_badge.setStyleSheet(
                "background: rgba(244, 239, 226, 220); color: #6e5f41;"
                "border: 1px solid #dfd2b5; border-radius: 8px; padding: 2px 7px;"
            )

        self.body_view.setHtml(self._format_body_html(record.body))
        self.body_view.verticalScrollBar().setValue(0)
        self.postmark_overlay.set_stamp_date(format_stamp_date(record.period_kind, record.period_key))
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        w, h = float(self.width()), float(self.height())
        if w <= 8 or h <= 8:
            p.end()
            return

        # 暖宣纸渐变底卡 (#FCF9F1 -> #F4EFE3) + 冷压宣纸纤维底纹
        outer_rect = QRectF(3.0, 3.0, w - 6.0, h - 6.0)
        grad = QLinearGradient(0.0, 0.0, w, h)
        grad.setColorAt(0.0, QColor("#FCF9F1"))
        grad.setColorAt(1.0, QColor("#F4EFE3"))
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(outer_rect, 14.0, 14.0)
        _paint_rice_paper_texture(p, outer_rect.adjusted(1.5, 1.5, -1.5, -1.5), 12.5, opacity=0.19)
        p.setPen(QPen(QColor("#D7E4DC"), 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(outer_rect, 14.0, 14.0)

        # 青金内细框 (#E5D8B8)
        inner_rect = QRectF(11.0, 11.0, w - 22.0, h - 22.0)
        p.setPen(QPen(QColor("#E5D8B8"), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(inner_rect, 10.0, 10.0)

        # 极浅宣纸信笺竖/横微格线（限定在正文区间内）
        body_top = max(86.0, float(self.body_view.geometry().top()) + 6.0)
        body_bottom = min(h - 20.0, float(self.body_view.geometry().bottom()) - 6.0)
        left_x = inner_rect.left() + 14.0
        right_x = inner_rect.right() - 14.0
        if body_bottom > body_top + 20.0 and right_x > left_x + 40.0:
            p.setPen(QPen(QColor(224, 214, 192, 115), 0.8))
            y = body_top + 26.0
            while y < body_bottom:
                p.drawLine(QPointF(left_x, y), QPointF(right_x, y))
                y += 27.0
            # 左右轻淡竖界线，营造传统宣纸信笺格调
            p.setPen(QPen(QColor(215, 228, 220, 130), 0.8))
            p.drawLine(QPointF(left_x, body_top), QPointF(left_x, body_bottom))
            p.drawLine(QPointF(right_x, body_top), QPointF(right_x, body_bottom))

        # 四角克制青金小角饰
        corner_pen = QPen(QColor("#C8DAD0"), 1.2)
        p.setPen(corner_pen)
        cl = 8.0
        for cx, cy, sx, sy in (
            (inner_rect.left() + 5.0, inner_rect.top() + 5.0, 1.0, 1.0),
            (inner_rect.right() - 5.0, inner_rect.top() + 5.0, -1.0, 1.0),
            (inner_rect.left() + 5.0, inner_rect.bottom() - 5.0, 1.0, -1.0),
            (inner_rect.right() - 5.0, inner_rect.bottom() - 5.0, -1.0, -1.0),
        ):
            p.drawLine(QPointF(cx, cy), QPointF(cx + sx * cl, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + sy * cl))

        p.end()


class WeeklyLetterDialog(QDialog):
    """「花间周记」宣纸小信独立弹窗：周/月切换、往期回看、收藏置顶、刷新统计与异步 AI 润色。"""

    def __init__(
        self,
        memory_or_root,
        *,
        settings_getter=None,
        local_now=None,
        parent=None,
        initial_period_kind: str = "week",
    ):
        super().__init__(parent)
        ensure_ui_icons_registered()
        ensure_miku_fonts_loaded()

        if isinstance(memory_or_root, DesktopMemory):
            self.memory = memory_or_root
        else:
            self.memory = DesktopMemory(Path(memory_or_root))

        self._settings_getter = settings_getter
        self._local_now = local_now or datetime.now
        self._period_kind = normalize_period_kind(initial_period_kind)
        self.current_record: LetterRecord | None = None
        self.current_digest: PeriodDigest | None = None
        self._history_records: list[LetterRecord] = []
        self._syncing_combo = False
        self._closing = False
        self._polish_gen = 0
        self._polishing = False
        self._worker_lock = threading.Lock()
        self._workers: list[threading.Thread] = []

        self._polish_relay = _PolishRelay(self)
        self._polish_relay.finished.connect(self._on_polish_finished)

        self.setObjectName("weeklyLetterDialog")
        self.setWindowTitle("Miku · 花间周记")
        self.setStyleSheet(_build_dialog_style())
        self.setMinimumSize(440, 560)
        self.resize(460, 600)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        # ---- 顶栏 1：本周周记 / 本月月记 / 时光长卷 切换 + 收藏按钮 ----
        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        self.week_btn = QPushButton("本周周记", self)
        self.week_btn.setObjectName("periodTab")
        self.week_btn.setCheckable(True)
        self.week_btn.clicked.connect(lambda: self.switch_period("week"))

        self.month_btn = QPushButton("本月月记", self)
        self.month_btn.setObjectName("periodTab")
        self.month_btn.setCheckable(True)
        self.month_btn.clicked.connect(lambda: self.switch_period("month"))

        self.annual_btn = QPushButton("时光长卷", self)
        self.annual_btn.setObjectName("periodTab")
        self.annual_btn.setCheckable(True)
        self.annual_btn.setToolTip("展开跨季 / 年度岁华时光长卷")
        self.annual_btn.clicked.connect(lambda: self.switch_period("annual"))

        self.star_btn = QPushButton("☆ 收藏", self)
        self.star_btn.setObjectName("starBtn")
        self.star_btn.clicked.connect(self.toggle_star)

        top_row.addWidget(self.week_btn)
        top_row.addWidget(self.month_btn)
        top_row.addWidget(self.annual_btn)
        top_row.addStretch(1)
        top_row.addWidget(self.star_btn)
        layout.addLayout(top_row)

        # ---- 顶栏 2：往期信件选择器（带星标置顶） ----
        hist_row = QHBoxLayout()
        hist_row.setSpacing(8)
        hist_label = QLabel("往期信笺", self)
        hist_label.setObjectName("toolbarHint")
        self.history_combo = QComboBox(self)
        self.history_combo.setObjectName("historyCombo")
        self.history_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.history_combo.setMinimumWidth(180)
        self.history_combo.currentIndexChanged.connect(self._on_history_selected)

        hist_row.addWidget(hist_label)
        hist_row.addWidget(self.history_combo, 1)
        layout.addLayout(hist_row)

        # ---- 中间主体：宣纸信笺画布 ----
        self.canvas = LetterPaperCanvas(self)
        layout.addWidget(self.canvas, 1)

        # ---- 底栏 1：统计胶囊速览 ----
        stats_row = QHBoxLayout()
        stats_row.setSpacing(5)
        self.stat_days_chip = self._make_stat_chip("陪伴 0 天")
        self.stat_focus_chip = self._make_stat_chip("专注 0 分")
        self.stat_todo_chip = self._make_stat_chip("待办 0 件")
        self.stat_song_chip = self._make_stat_chip("常听 留白")
        self.stat_song_chip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        stats_row.addWidget(self.stat_days_chip)
        stats_row.addWidget(self.stat_focus_chip)
        stats_row.addWidget(self.stat_todo_chip)
        stats_row.addWidget(self.stat_song_chip, 1)
        layout.addLayout(stats_row)

        # ---- 底栏 2：轻量状态栏 ----
        self.status_label = QLabel("离线本地生成 · 所有统计仅留在本机。", self)
        self.status_label.setObjectName("letterStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # ---- 底栏 3：操作按钮行 ----
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.refresh_btn = QPushButton("刷新统计", self)
        self.refresh_btn.clicked.connect(self.refresh_current_letter)

        self.polish_btn = QPushButton("AI 润色重寄", self)
        self.polish_btn.setObjectName("primary")
        self.polish_btn.clicked.connect(self.start_ai_polish)

        self.close_btn = QPushButton("收好", self)
        self.close_btn.clicked.connect(self.hide)

        btn_row.addWidget(self.refresh_btn)
        btn_row.addWidget(self.polish_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

        # 全窗挂载防滚轮误改守卫（覆盖 history_combo 及后续子控件）
        install_no_wheel_guard(self)

        self._sync_period_buttons()
        self.load_current_period(force_refresh=False)

    def _make_stat_chip(self, text: str) -> QLabel:
        chip = QLabel(text, self)
        chip.setObjectName("statChip")
        chip.setTextFormat(Qt.PlainText)
        chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        return chip

    def _current_settings(self) -> dict:
        getter = self._settings_getter
        if callable(getter):
            try:
                val = getter()
                return dict(val) if isinstance(val, dict) else {}
            except Exception:
                return {}
        if isinstance(getter, dict):
            return dict(getter)
        return {}

    def _sync_period_buttons(self):
        self.week_btn.setChecked(self._period_kind == "week")
        self.month_btn.setChecked(self._period_kind == "month")
        self.annual_btn.setChecked(self._period_kind == "annual")

    def _sync_star_button(self, starred: bool):
        self.star_btn.setText("★ 已收藏" if starred else "☆ 收藏")
        self.star_btn.setProperty("starred", "true" if starred else "false")
        style = self.star_btn.style()
        if style is not None:
            style.unpolish(self.star_btn)
            style.polish(self.star_btn)

    def _update_stat_chips(self, digest: PeriodDigest):
        self.stat_days_chip.setText(f"陪伴 {digest.companion_days} 天")
        if digest.period_kind == "annual" and digest.focus_minutes >= 60:
            self.stat_focus_chip.setText(f"专注 {digest.focus_minutes / 60.0:.1f} 时")
        else:
            self.stat_focus_chip.setText(f"专注 {digest.focus_minutes} 分")
        self.stat_todo_chip.setText(f"待办 {digest.todos_done_count} 件")
        if digest.top_songs:
            song_title = digest.top_songs[0][0]
            fm = QFontMetrics(self.stat_song_chip.font())
            elided = fm.elidedText(song_title, Qt.ElideRight, 118)
            self.stat_song_chip.setText(f"常听《{elided}》")
            self.stat_song_chip.setToolTip("最常听：" + "、".join(t for t, _ in digest.top_songs))
        else:
            self.stat_song_chip.setText("常听 留白")
            self.stat_song_chip.setToolTip("本周期暂未记录常听单曲")

    def _reload_history_combo(self, select_id: int | None = None):
        rows = self.memory.list_letters()
        self._history_records = [LetterRecord.from_row(r) for r in rows]
        self._syncing_combo = True
        try:
            self.history_combo.clear()
            target_idx = -1
            for idx, rec in enumerate(self._history_records):
                star_prefix = "★ " if rec.starred else ""
                kind_tag = {"month": "月", "annual": "卷"}.get(rec.period_kind, "周")
                label = f"{star_prefix}[{kind_tag}] {rec.period_key} · {rec.title}"
                self.history_combo.addItem(label, (rec.period_kind, rec.period_key, rec.id))
                if select_id is not None and rec.id == select_id:
                    target_idx = idx
            if target_idx >= 0:
                self.history_combo.setCurrentIndex(target_idx)
        finally:
            self._syncing_combo = False

    def _apply_record(self, record: LetterRecord, digest: PeriodDigest | None = None):
        self.current_record = record
        if digest is None:
            digest = PeriodDigest.from_summary_dict(
                record.summary,
                fallback_kind=record.period_kind,
                fallback_key=record.period_key,
            )
        self.current_digest = digest
        self._period_kind = normalize_period_kind(record.period_kind)
        self._sync_period_buttons()
        self.canvas.set_letter(record, digest)
        self._sync_star_button(record.starred)
        self._update_stat_chips(digest)
        self._reload_history_combo(select_id=record.id)

    def load_current_period(self, *, force_refresh: bool = False):
        """加载或刷新当前所选周期（本周/本月）的小信。"""
        now_val = self._local_now()
        try:
            record = generate_or_load_letter(
                self.memory,
                period_kind=self._period_kind,
                ref_date=now_val,
                force_refresh=force_refresh,
            )
        except MEMORY_ERRORS:
            self.status_label.setText("手账数据库暂时不可读写，请稍后重试。")
            return None
        digest = PeriodDigest.from_summary_dict(
            record.summary,
            fallback_kind=record.period_kind,
            fallback_key=record.period_key,
        )
        self._apply_record(record, digest)
        if force_refresh:
            self.status_label.setText("已按最新统计重新整理离线信稿（已保留收藏状态）。")
        elif record.source_mode == "ai":
            self.status_label.setText("当前为 AI 润色版本 · 仅发送过脱敏统计摘要。")
        else:
            self.status_label.setText("离线本地生成 · 所有统计与手记仅留在本机。")
        return record

    def switch_period(self, period_kind: str):
        kind = normalize_period_kind(period_kind)
        self._period_kind = kind
        self._sync_period_buttons()
        return self.load_current_period(force_refresh=False)

    def refresh_current_letter(self):
        """刷新当前所展示周期的统计并重新生成离线信稿。"""
        if self.current_digest is not None:
            ref_day = self.current_digest.end_day
            kind = self.current_digest.period_kind
        else:
            ref_day = self._local_now()
            kind = self._period_kind
        try:
            record = generate_or_load_letter(
                self.memory,
                period_kind=kind,
                ref_date=ref_day,
                force_refresh=True,
            )
        except MEMORY_ERRORS:
            self.status_label.setText("刷新统计失败：本地手账数据库暂不可写。")
            return None
        digest = PeriodDigest.from_summary_dict(
            record.summary,
            fallback_kind=record.period_kind,
            fallback_key=record.period_key,
        )
        self._apply_record(record, digest)
        self.status_label.setText("已按最新统计刷新宣纸信稿♪")
        return record

    def toggle_star(self) -> bool:
        """切换当前信件的收藏状态并实时写库与更新往期星标排序。"""
        if self.current_record is None:
            return False
        new_state = not bool(self.current_record.starred)
        ok = self.memory.set_letter_starred(self.current_record.id, new_state)
        if not ok:
            self.status_label.setText("收藏状态未能写入，请稍后重试。")
            return False
        self.current_record.starred = new_state
        self._sync_star_button(new_state)
        self._reload_history_combo(select_id=self.current_record.id)
        self.status_label.setText("已收进星标收藏，往期列表将为你置顶保留★" if new_state else "已取消这封信的星标收藏。")
        return True

    def _on_history_selected(self, index: int):
        if self._syncing_combo or index < 0:
            return
        data = self.history_combo.itemData(index)
        if not isinstance(data, tuple) or len(data) < 2:
            return
        kind, key = data[0], data[1]
        if self.current_record is not None and (self.current_record.period_kind, self.current_record.period_key) == (kind, key):
            return
        row = load_letter_record(self.memory, kind, key)
        if row is None:
            return
        record = LetterRecord.from_row(row)
        self._apply_record(record)
        self.status_label.setText(f"正在回看 {record.period_key} 的往期宣纸小信。")

    def _set_polishing_ui(self, busy: bool):
        self._polishing = bool(busy)
        self.polish_btn.setEnabled(not busy)
        self.refresh_btn.setEnabled(not busy)
        self.polish_btn.setText("正在润色…" if busy else "AI 润色重寄")

    def start_ai_polish(self) -> bool:
        """启动后台异步线程执行脱敏 AI 润色重寄，不阻塞桌面与界面交互。"""
        if self._closing or self._polishing:
            return False
        if self.current_record is None:
            self.load_current_period(force_refresh=False)
        if self.current_record is None:
            return False

        record = self.current_record
        ref_day = self.current_digest.end_day if self.current_digest is not None else self._local_now()
        try:
            fresh_digest = collect_period_digest(self.memory, record.period_kind, ref_day)
        except MEMORY_ERRORS:
            fresh_digest = self.current_digest or PeriodDigest.from_summary_dict(
                record.summary,
                fallback_kind=record.period_kind,
                fallback_key=record.period_key,
            )

        settings_snapshot = self._current_settings()
        self._polish_gen += 1
        gen = self._polish_gen
        self._set_polishing_ui(True)
        self.status_label.setText("正在只发送脱敏统计摘要，请 Miku 轻润信稿…")

        def _worker():
            try:
                new_rec, ok, err = polish_and_save_letter(
                    self.memory,
                    fresh_digest,
                    record.body,
                    settings_snapshot,
                    title=record.title,
                )
            except Exception as exc:
                new_rec, ok, err = record, False, f"AI 润色未完成（{type(exc).__name__}），已保留本地离线信稿。"
            if not self._closing:
                try:
                    self._polish_relay.finished.emit(gen, bool(ok), new_rec, str(err or ""))
                except RuntimeError:
                    pass

        thread = threading.Thread(target=_worker, name=f"MikuLetterAI-{gen}", daemon=True)
        with self._worker_lock:
            self._workers = [t for t in self._workers if t.is_alive()]
            self._workers.append(thread)
        thread.start()
        return True

    def _on_polish_finished(self, gen: int, ok: bool, record_obj, error_msg: str):
        if self._closing or gen != self._polish_gen:
            return
        self._set_polishing_ui(False)
        if ok and isinstance(record_obj, LetterRecord):
            self._apply_record(record_obj)
            self.status_label.setText("已由 Miku 用脱敏统计润色重寄并自动保存♪")
        else:
            self.status_label.setText(error_msg or "AI 润色暂不可用，已优雅保留原离线信稿。")

    def wait_for_workers(self, timeout: float = 2.0) -> bool:
        """等待后台润色线程安全结束（主要用于关闭校验与测试断言）。"""
        with self._worker_lock:
            threads = list(self._workers)
        deadline = timeout
        for t in threads:
            if t.is_alive():
                t.join(timeout=max(0.05, deadline))
        with self._worker_lock:
            self._workers = [t for t in self._workers if t.is_alive()]
            return not self._workers

    def shutdown(self):
        """外部或主壳层关闭时取消在途回调并清理后台线程引用，防止悬挂。"""
        self._closing = True
        self._polish_gen += 1
        self.wait_for_workers(timeout=0.35)

    def closeEvent(self, event):
        self._polish_gen += 1
        self._set_polishing_ui(False)
        super().closeEvent(event)

    def present(self, period_kind: str | None = None):
        """打开并前置展示「花间周记」弹窗，支持按需指定初始周期类型（week / month / annual）。"""
        self._closing = False
        if period_kind is not None and str(period_kind).strip().lower() in ("week", "month", "annual", "year"):
            self._period_kind = normalize_period_kind(period_kind)
        self._sync_period_buttons()
        self.load_current_period(force_refresh=False)
        self.showNormal()
        self.raise_()
        self.activateWindow()

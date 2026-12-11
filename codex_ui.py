"""花间图鉴（时光收集册）古风宣纸青绿弹窗：未遇素笺淡墨封印、遇见点亮、4 列卡片墙与底部宣纸详情笺。"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import html
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QMetaMethod, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app_paths import app_root
from codex import (
    CATALOG_BY_VOLUME,
    CodexEntry,
    VOLUME_ENCOUNTER,
    VOLUME_GLIMMER,
    VOLUME_LOT,
    VOLUME_TAB_LABELS,
    VOLUME_TITLES,
    VOLUMES,
    get_codex_snapshot,
    sync_codex_backfill,
)
from desktop_memory import DesktopMemory
from miku_core.runtime_log import log_exception_throttled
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
from miku_ui.codex_emblems import (
    VERMILION_SEAL_COLOR,
    _draw_badge_in_circle,
    _draw_encounter_vector_emblem,
    _draw_flower_emblem,
    _draw_glimmer_vector_emblem,
    _draw_sealed_medallion,
    _draw_term_fallback_emblem,
)
from settings_widgets import install_no_wheel_guard
from skin_manifest import is_skin_available

if TYPE_CHECKING:
    from miku_core.contracts import PanelProtocol


def _build_dialog_style() -> str:
    ui_sans_css = ui_sans_css_font_stack()
    return f"""
QDialog#codexDialog {{
    background: #f5faf7;
    color: #24443f;
    font-family: {ui_sans_css};
    font-size: 13px;
}}
QLabel#codexSubtitle {{
    color: #638277;
    font-family: {ui_sans_css};
    font-size: 11px;
    background: transparent;
}}
QLabel#codexFooterHint {{
    color: #658478;
    font-family: {ui_sans_css};
    font-size: 11px;
    background: transparent;
}}
QPushButton#volumeTab {{
    background: #ebf4ef;
    color: #2e5d50;
    border: 1px solid #cde0d6;
    border-radius: 10px;
    padding: 5px 7px;
    font-family: {ui_sans_css};
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#volumeTab:hover {{
    background: #deeee5;
    border-color: #b4d1c4;
}}
QPushButton#volumeTab:checked {{
    background: #397e6e;
    color: #fffdf8;
    border: 1px solid #2f6e5f;
    font-weight: 600;
}}
QPushButton#codexCloseBtn {{
    background: #e6f1ea;
    color: #245245;
    border: 1px solid #cfe0d8;
    border-radius: 9px;
    padding: 6px 16px;
    font-family: {ui_sans_css};
    font-size: 12px;
}}
QPushButton#codexCloseBtn:hover {{
    background: #d7eae0;
    border-color: #b6d2c5;
}}
QPushButton#codexAnnualBtn {{
    background: #f5efe0;
    color: #6d5428;
    border: 1px solid #dfd0ad;
    border-radius: 9px;
    padding: 6px 12px;
    font-family: {ui_sans_css};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#codexAnnualBtn:hover {{
    background: #ede3cc;
    border-color: #d0bc8e;
}}
QLabel#vinylMasterBadge {{
    background: #fbf5e6;
    color: #7a5724;
    border: 1px solid #e1c78f;
    border-radius: 9px;
    padding: 3px 10px;
    font-family: {ui_sans_css};
    font-size: 11px;
    font-weight: 600;
}}
QLabel#specialStampBadge {{
    background: #f3f8f4;
    color: #366858;
    border: 1px solid #cbe0d6;
    border-radius: 9px;
    padding: 3px 10px;
    font-family: {ui_sans_css};
    font-size: 11px;
    font-weight: 600;
}}
QScrollArea#codexScroll {{
    background: transparent;
    border: none;
}}
QScrollArea#codexScroll > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 4px 0px;
    border: none;
}}
QScrollBar::handle:vertical {{
    background: #bfd7cb;
    border-radius: 3px;
    min-height: 26px;
}}
QScrollBar::handle:vertical:hover {{
    background: #98bfb0;
}}
QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {{
    height: 0px;
    border: none;
    background: transparent;
}}
QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {{
    background: transparent;
}}
"""


_DIALOG_STYLE = _build_dialog_style()


def _is_treasured(entry: CodexEntry) -> bool:
    """典藏级条目采用暖金宣纸双框点缀（上上签、百日/岁华里程碑、十卷青灯及高阶微光典藏印）。"""
    return entry.badge == "上上签" or entry.key in (
        "milestone:100",
        "milestone:365",
        "focus:10",
        "glimmer_music_100",
        "glimmer_cover_10",
        "glimmer_focus_30h",
        "glimmer_lot_best",
    )


def _codex_assets_dir() -> Path:
    return app_root() / "assets" / "codex"


def _rice_paper_tile_path() -> Path:
    return app_root() / "assets" / "textures" / "rice_paper_tile.webp"


@lru_cache(maxsize=1)
def _load_rice_paper_tile() -> QImage | None:
    """惰性加载共享冷压宣纸纤维无缝底纹；缺失或无效时静默返回 None。"""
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
    """在圆角宣纸底卡上以极克制低透明度平铺冷压宣纸纤维纹理，不损文字对比度。"""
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


@lru_cache(maxsize=128)
def _load_codex_badge_image(key: str) -> QImage | None:
    """优先查找 ``assets/codex/{icon_key}.webp`` 高质感水彩徽章。"""
    clean_key = str(key or "").strip()
    if not clean_key:
        return None
    path = _codex_assets_dir() / f"{clean_key}.webp"
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        img = QImage(str(path))
    except OSError:
        return None
    if img.isNull():
        return None
    return img.convertToFormat(QImage.Format_ARGB32_Premultiplied)


@lru_cache(maxsize=128)
def _load_sealed_badge_image(key: str) -> QImage | None:
    """为未解锁态水彩徽章生成低饱和宣纸淡墨剪影，保留柔和水彩轮廓且零压迫感。"""
    img = _load_codex_badge_image(key)
    if img is None:
        return None
    mono = img.convertToFormat(QImage.Format_Grayscale8).convertToFormat(QImage.Format_ARGB32)
    mono.setAlphaChannel(img.convertToFormat(QImage.Format_Alpha8))
    mono = mono.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    out = QImage(img.size(), QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    with QPainter(out) as p:
        p.setOpacity(0.32)
        p.drawImage(0, 0, mono)
        p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
        p.setOpacity(0.58)
        p.fillRect(out.rect(), QColor("#8CA69C"))
    return out


@lru_cache(maxsize=128)
def _load_asset_image(kind: str, key: str) -> QImage | None:
    """优先加载 assets/codex/{key}.webp，其次回退节气贴图或礼物 PNG；缺失返回 None 由矢量兜底。"""
    clean_key = str(key or "").strip()
    if not clean_key:
        return None
    codex_badge = _load_codex_badge_image(clean_key)
    if codex_badge is not None:
        return codex_badge
    root = app_root()
    if kind == "term":
        path = root / "assets" / "term-art" / f"{clean_key}.webp"
    elif kind == "gift_asset":
        path = root / "gift_assets" / f"{clean_key}.png"
    else:
        return None
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        img = QImage(str(path))
    except OSError:
        return None
    if img.isNull():
        return None
    return img.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def clear_codex_art_cache() -> None:
    """清空图鉴水彩徽章与宣纸底纹缓存（供资源热重载或测试降级验证使用）。"""
    _load_rice_paper_tile.cache_clear()
    _load_codex_badge_image.cache_clear()
    _load_sealed_badge_image.cache_clear()
    _load_asset_image.cache_clear()


def _draw_sealed_entry_emblem(p: QPainter, cx: float, cy: float, radius: float, entry: CodexEntry):
    """未解锁态统一入口：水彩徽章存在时绘柔和宣纸淡墨剪影，缺失时回退原矢量剪影或未遇圆印。"""
    if entry.icon_kind in ("glimmer", "term", "vector"):
        sealed_img = _load_sealed_badge_image(entry.icon_key)
        if sealed_img is not None:
            p.save()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(229, 237, 232, 185))
            p.drawEllipse(QPointF(cx, cy), radius, radius)
            p.setPen(QPen(QColor("#BCCEC5"), 1.0, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), radius - 2.4, radius - 2.4)
            box = radius * 1.66
            iw, ih = max(1, sealed_img.width()), max(1, sealed_img.height())
            scale = min(box / iw, box / ih)
            dw, dh = iw * scale, ih * scale
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(QRectF(cx - dw / 2.0, cy - dh / 2.0, dw, dh), sealed_img)
            p.restore()
            return
    if entry.icon_kind == "glimmer":
        _draw_glimmer_vector_emblem(p, cx, cy, radius, entry, silhouette=True)
    else:
        _draw_sealed_medallion(p, cx, cy, radius, "未遇")


def _draw_entry_emblem(p: QPainter, cx: float, cy: float, radius: float, entry: CodexEntry):
    """统一入口：优先加载 assets/codex 水彩徽章或既有贴图，缺失时无缝回退手绘矢量徽记。"""
    img = _load_asset_image(entry.icon_kind, entry.icon_key)
    if img is not None:
        ratio = 1.82 if _load_codex_badge_image(entry.icon_key) is not None else 1.72
        _draw_badge_in_circle(p, cx, cy, radius, img, entry.accent, box_ratio=ratio)
        return

    if entry.icon_kind == "glimmer":
        _draw_glimmer_vector_emblem(p, cx, cy, radius, entry, silhouette=False)
        return
    if entry.icon_kind == "term":
        _draw_term_fallback_emblem(p, cx, cy, radius, entry)
        return
    if entry.icon_kind == "flower":
        _draw_flower_emblem(p, cx, cy, radius, entry)
    else:
        _draw_encounter_vector_emblem(p, cx, cy, radius, entry)


def _format_tile_date_count(first_day: str, count: int, compact: bool = False) -> str:
    day = str(first_day or "").strip()
    if compact and len(day) == 10 and day[4] == "-" and day[7] == "-":
        day = day[2:].replace("-", ".")
    cnt = max(1, int(count or 1))
    return f"{day} · ×{cnt}" if day else f"×{cnt}"


class _CollectionSealBadge(QWidget):
    """顶部右侧朱红收藏印章胶囊（如「藏 | 已遇 12 / 80」）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._unlocked = 0
        self._total = 80
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setToolTip("当前已点亮的时光收集进度")

    def set_progress(self, unlocked: int, total: int):
        self._unlocked = max(0, int(unlocked))
        self._total = max(1, int(total))
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return f"已遇 {self._unlocked} / {self._total}"

    def sizeHint(self) -> QSize:
        f = tabular_num_font(11, weight=QFont.DemiBold)
        fm = QFontMetrics(f)
        w = 34 + fm.horizontalAdvance(self.text()) + 14
        return QSize(max(114, w), 30)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)

        p.setPen(QPen(QColor("#D89E93"), 1.0))
        p.setBrush(QColor("#FCF2EF"))
        p.drawRoundedRect(rect, 14.0, 14.0)

        # 左侧朱红小圆印「藏」（小尺寸收回糊笔小楷，改用清晰功能无衬线体）
        seal_r = 10.0
        sx = rect.left() + 14.5
        sy = rect.center().y()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(VERMILION_SEAL_COLOR))
        p.drawEllipse(QPointF(sx, sy), seal_r, seal_r)
        p.setPen(QColor("#FFF8F2"))
        p.setFont(ui_sans_font(11, weight=QFont.Bold))
        p.drawText(QRectF(sx - seal_r, sy - seal_r, seal_r * 2.0, seal_r * 2.0), Qt.AlignCenter, "藏")

        # 右侧等宽数字计数
        p.setFont(tabular_num_font(11, weight=QFont.DemiBold))
        p.setPen(QColor("#963C2E"))
        text_rect = QRectF(rect.left() + 28.0, rect.top(), rect.width() - 36.0, rect.height())
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignCenter, self.text())
        p.end()


class _CodexTile(QAbstractButton):
    """单枚古风收集卡片：已点亮暖宣纸（上上签/典藏暖金双框）vs 未遇素笺淡墨封印。"""

    def __init__(self, item: dict, parent=None):
        super().__init__(parent)
        self.item = item
        self.entry: CodexEntry = item["entry"]
        self._selected = False
        self._hovered = False
        self.setCheckable(False)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(118)
        self.setMinimumWidth(96)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus)
        self._sync_accessibility()

    def sizeHint(self) -> QSize:
        return QSize(108, 118)

    def minimumSizeHint(self) -> QSize:
        return QSize(96, 118)

    def _sync_accessibility(self):
        unlocked = bool(self.item.get("unlocked"))
        name = self.entry.title if unlocked else (self.entry.sealed_title or "未遇")
        self.setAccessibleName(name)
        self.setToolTip(
            f"{self.entry.title} · 共遇 ×{self.item.get('count', 1)}"
            if unlocked
            else f"{name} · 静候相逢"
        )

    def set_item(self, item: dict):
        self.item = item
        self.entry = item["entry"]
        self._sync_accessibility()
        self.update()

    def set_selected(self, selected: bool):
        if self._selected != bool(selected):
            self._selected = bool(selected)
            self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        w, h = float(self.width()), float(self.height())
        unlocked = bool(self.item.get("unlocked"))
        treasured = unlocked and _is_treasured(self.entry)
        outer = QRectF(2.0, 2.0, w - 4.0, h - 4.0)

        if unlocked:
            grad = QLinearGradient(0.0, 0.0, w, h)
            if treasured:
                grad.setColorAt(0.0, QColor("#FCF9F0"))
                grad.setColorAt(1.0, QColor("#F5EEE0"))
                border_col = QColor("#397E6E") if self._selected else (QColor("#CCA866") if self._hovered else QColor("#DFC798"))
                inner_col = QColor("#EAD7B2")
            else:
                grad.setColorAt(0.0, QColor("#FCFBF6"))
                grad.setColorAt(1.0, QColor("#F2F7F2"))
                border_col = QColor("#397E6E") if self._selected else (QColor("#78B3A0") if self._hovered else QColor("#C8DCD1"))
                inner_col = QColor("#E0ECE5")

            # 选中/悬停极轻暖青外晕
            if self._selected:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(57, 126, 110, 34))
                p.drawRoundedRect(outer.adjusted(-1.5, -1.5, 1.5, 1.5), 12.5, 12.5)

            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(outer, 11.0, 11.0)
            _paint_rice_paper_texture(p, outer.adjusted(1.2, 1.2, -1.2, -1.2), 10.0, opacity=0.19)
            p.setPen(QPen(border_col, 1.8 if self._selected else 1.15))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(outer, 11.0, 11.0)

            p.setPen(QPen(inner_col, 0.85))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(outer.adjusted(4.5, 4.5, -4.5, -4.5), 7.5, 7.5)

            # 专属徽记
            _draw_entry_emblem(p, w * 0.5, 42.0, 22.0, self.entry)

            # 右上角精致小戳（极小微标使用清晰 11px 功能无衬线体，杜绝糊笔小楷）
            if self.entry.volume == VOLUME_ENCOUNTER:
                seal_rect = QRectF(w - 26.0, 8.0, 18.0, 18.0)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(VERMILION_SEAL_COLOR))
                p.drawRoundedRect(seal_rect, 4.0, 4.0)
                p.setPen(QColor("#FFF8F2"))
                p.setFont(ui_sans_font(11, weight=QFont.Bold))
                p.drawText(seal_rect, Qt.AlignCenter, "遇")
            elif self.entry.badge:
                badge_font = ui_sans_font(11, weight=QFont.DemiBold)
                bfm = QFontMetrics(badge_font)
                bw = min(w - 14.0, bfm.horizontalAdvance(self.entry.badge) + 10.0)
                brect = QRectF(w - bw - 7.0, 7.0, bw, 17.5)
                accent = QColor(self.entry.accent or "#5b8d7d")
                if self.entry.badge == "上上签":
                    p.setPen(QPen(QColor("#DFB878"), 0.8))
                    p.setBrush(QColor("#FBF1DF"))
                    p.drawRoundedRect(brect, 6.0, 6.0)
                    p.setPen(QColor("#A94A34"))
                else:
                    tint = QColor(accent)
                    tint.setAlpha(28)
                    p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 110), 0.8))
                    p.setBrush(tint)
                    p.drawRoundedRect(brect, 6.0, 6.0)
                    p.setPen(accent.darker(130))
                p.setFont(badge_font)
                p.drawText(brect, Qt.AlignCenter, self.entry.badge)

            # 卡片主标题（玄冬楷书保底 >= 14px，长标题超宽时优雅切为清晰 13px 功能无衬线体）
            title = self.entry.title
            t_font = ceremony_font(15, mode=FONT_MODE_HANDWRITING)
            if QFontMetrics(t_font).horizontalAdvance(title) > w - 12:
                t_font = ceremony_font(14, mode=FONT_MODE_HANDWRITING)
            if QFontMetrics(t_font).horizontalAdvance(title) > w - 12:
                t_font = ui_sans_font(13, weight=QFont.DemiBold)
            p.setFont(t_font)
            p.setPen(QColor("#21493E"))
            p.drawText(QRectF(6.0, 69.0, w - 12.0, 22.0), Qt.AlignCenter, title)

            # 底部初遇日与累计计数（收敛至 11px 清晰功能无衬线体）
            meta_font = ui_sans_font(11)
            mfm = QFontMetrics(meta_font)
            full_meta = _format_tile_date_count(self.item.get("first_day", ""), self.item.get("count", 1), compact=False)
            if mfm.horizontalAdvance(full_meta) > w - 10:
                full_meta = _format_tile_date_count(self.item.get("first_day", ""), self.item.get("count", 1), compact=True)
            p.setFont(meta_font)
            p.setPen(QColor("#69867B"))
            p.drawText(QRectF(5.0, 93.0, w - 10.0, 18.0), Qt.AlignCenter, full_meta)
        else:
            # 未遇素笺淡墨封印态
            grad = QLinearGradient(0.0, 0.0, w, h)
            grad.setColorAt(0.0, QColor("#F5F7F5"))
            grad.setColorAt(1.0, QColor("#EEF2EF"))
            pen_col = QColor("#679787") if self._selected else (QColor("#A3BCB0") if self._hovered else QColor("#C9D7CF"))
            pen_style = Qt.SolidLine if self._selected else Qt.DashLine
            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(outer, 11.0, 11.0)
            _paint_rice_paper_texture(p, outer.adjusted(1.2, 1.2, -1.2, -1.2), 10.0, opacity=0.16)
            p.setPen(QPen(pen_col, 1.6 if self._selected else 1.15, pen_style))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(outer, 11.0, 11.0)

            p.setPen(QPen(QColor("#DEE7E2"), 0.8))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(outer.adjusted(4.5, 4.5, -4.5, -4.5), 7.5, 7.5)

            sealed_r = 19.5 if self.entry.icon_kind == "glimmer" else 19.0
            _draw_sealed_entry_emblem(p, w * 0.5, 42.0, sealed_r, self.entry)

            sealed_title = self.entry.sealed_title or "待逢"
            p.setFont(ceremony_font(14, mode=FONT_MODE_HANDWRITING))
            p.setPen(QColor("#8A9F96"))
            p.drawText(QRectF(6.0, 69.0, w - 12.0, 22.0), Qt.AlignCenter, sealed_title)

            meta_font = ui_sans_font(11)
            p.setFont(meta_font)
            p.setPen(QColor("#96ABA2"))
            p.drawText(QRectF(6.0, 93.0, w - 12.0, 18.0), Qt.AlignCenter, "静候相逢")

        p.end()


class _DetailEmblemWidget(QWidget):
    """底部详情笺左侧专属徽记与朱红/淡墨小方印。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._item: dict | None = None
        self.setFixedSize(76, 108)

    def set_item(self, item: dict | None):
        self._item = item
        self.update()

    def paintEvent(self, _event):
        if not self._item:
            return
        entry: CodexEntry = self._item["entry"]
        unlocked = bool(self._item.get("unlocked"))
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        cx = self.width() * 0.5
        if unlocked:
            _draw_entry_emblem(p, cx, 40.0, 30.0, entry)
            seal_text = (entry.seal or entry.title[:2])[:2]
            seal_rect = QRectF(cx - 19.0, 78.0, 38.0, 21.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(VERMILION_SEAL_COLOR))
            p.drawRoundedRect(seal_rect, 4.5, 4.5)
            p.setPen(QColor("#FFF8F2"))
            p.setFont(ui_sans_font(11, weight=QFont.Bold))
            p.drawText(seal_rect, Qt.AlignCenter, seal_text)
        else:
            _draw_sealed_entry_emblem(p, cx, 44.0, 26.0, entry)
            seal_rect = QRectF(cx - 19.0, 80.0, 38.0, 19.0)
            p.setPen(QPen(QColor("#C6D4CD"), 0.9, Qt.DashLine))
            p.setBrush(QColor("#EDF2EF"))
            p.drawRoundedRect(seal_rect, 4.5, 4.5)
            p.setPen(QColor("#8FA49B"))
            p.setFont(ui_sans_font(11))
            p.drawText(seal_rect, Qt.AlignCenter, "素笺")
        p.end()


class _CodexDetailPanel(QFrame):
    """底部固定高度宣纸详情笺栏：已点亮展示玄冬楷书标题 + 霞鹜文楷黛竹青释文；未遇仅显温和线索。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("codexDetailPanel")
        self.setFixedHeight(146)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._unlocked = False
        self._treasured = False
        self._full_subtitle = ""

        lot_stack = ceremony_css_font_stack(FONT_MODE_HANDWRITING)
        speech_stack = speech_css_font_stack(FONT_MODE_HANDWRITING)
        ui_sans_css = ui_sans_css_font_stack()

        root = QHBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(12)

        self.emblem = _DetailEmblemWidget(self)
        root.addWidget(self.emblem, 0, Qt.AlignVCenter)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(4)

        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(8)

        self.title_label = QLabel("花间图鉴", self)
        self.title_label.setObjectName("codexDetailTitle")
        self.title_label.setFont(ceremony_font(19, mode=FONT_MODE_HANDWRITING))
        self.title_label.setStyleSheet(
            f"color: #21493E; background: transparent; font-family: {lot_stack}; font-size: 19px;"
        )
        self.title_label.setTextFormat(Qt.PlainText)

        self.subtitle_label = QLabel("", self)
        self.subtitle_label.setObjectName("codexDetailSubtitle")
        self.subtitle_label.setFont(ui_sans_font(11))
        self.subtitle_label.setStyleSheet(
            f"color: #6b867b; background: transparent; font-family: {ui_sans_css}; font-size: 11px;"
        )
        self.subtitle_label.setTextFormat(Qt.PlainText)
        self.subtitle_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.subtitle_label.setMinimumWidth(0)

        self.meta_label = QLabel("", self)
        self.meta_label.setObjectName("codexDetailMeta")
        self.meta_label.setFont(ui_sans_font(11, weight=QFont.DemiBold))
        self.meta_label.setStyleSheet(
            f"color: #5c7c71; background: rgba(235, 244, 239, 200); font-family: {ui_sans_css}; font-size: 11px;"
            "border: 1px solid #d1e2d9; border-radius: 7px; padding: 2px 7px;"
        )
        self.meta_label.setTextFormat(Qt.PlainText)
        self.meta_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        head_row.addWidget(self.title_label, 0, Qt.AlignVCenter)
        head_row.addWidget(self.subtitle_label, 1, Qt.AlignVCenter)
        head_row.addWidget(self.meta_label, 0, Qt.AlignVCenter)
        right.addLayout(head_row)

        divider = QFrame(self)
        divider.setFixedHeight(1)
        divider.setStyleSheet("background: #e4dcc8; border: none;")
        right.addWidget(divider)

        self.body_view = QTextBrowser(self)
        self.body_view.setObjectName("codexDetailBody")
        self.body_view.setFrameShape(QFrame.NoFrame)
        self.body_view.setOpenExternalLinks(False)
        self.body_view.setReadOnly(True)
        self.body_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.body_view.setFont(speech_font(14, mode=FONT_MODE_HANDWRITING))
        self.body_view.viewport().setAutoFillBackground(False)
        self.body_view.setStyleSheet(
            f"""
            QTextBrowser#codexDetailBody {{
                background: transparent;
                border: none;
                color: {MIKU_SPEECH_COLOR};
                font-family: {speech_stack};
                font-size: 14px;
                padding: 2px 0px 0px 0px;
            }}
            QTextBrowser#codexDetailBody QScrollBar:vertical {{
                background: transparent;
                width: 5px;
            }}
            QTextBrowser#codexDetailBody QScrollBar::handle:vertical {{
                background: rgba(122, 162, 148, 120);
                border-radius: 2px;
            }}
            QTextBrowser#codexDetailBody QScrollBar::add-line:vertical,
            QTextBrowser#codexDetailBody QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            """
        )
        right.addWidget(self.body_view, 1)
        root.addLayout(right, 1)

    @staticmethod
    def _render_body_html(text: str, *, unlocked: bool) -> str:
        stack = speech_css_font_stack(FONT_MODE_HANDWRITING).replace('"', "'")
        color = MIKU_SPEECH_COLOR if unlocked else "#627F75"
        escaped = html.escape(str(text or "")).replace("\n", "<br/>")
        return (
            f'<div style="font-family: {stack}; font-size: 14px; line-height: 1.55; color: {color};">'
            f"{escaped}</div>"
        )

    @staticmethod
    def _format_detail_meta(first_day: str, last_day: str, count: int) -> tuple[str, str]:
        """格式化详情栏右上角日期印记，返回 (紧凑显示文本, 完整悬浮提示)。"""
        f_day = str(first_day or "").strip()
        l_day = str(last_day or "").strip()
        cnt = max(1, int(count or 1))
        if f_day and l_day and l_day != f_day:
            full_tip = f"初遇 {f_day} · 近遇 {l_day} · ×{cnt}"
            if len(f_day) == 10 and len(l_day) == 10 and f_day[:4] == l_day[:4]:
                compact = f"{f_day}～{l_day[5:]} · ×{cnt}"
            elif len(f_day) == 10 and len(l_day) == 10:
                compact = f"{f_day[2:].replace('-', '.')}～{l_day[2:].replace('-', '.')} · ×{cnt}"
            else:
                compact = full_tip
            return compact, full_tip
        if f_day:
            text = f"初遇 {f_day} · ×{cnt}"
            return text, text
        text = f"已遇 ×{cnt}"
        return text, text

    def _refresh_elided_subtitle(self):
        raw = self._full_subtitle
        if not raw:
            self.subtitle_label.setText("")
            self.subtitle_label.setToolTip("")
            return
        avail = self.subtitle_label.width()
        if avail <= 12:
            # 尚未完成首次布局时按总宽保守估算剩余空间，避免首帧越界撑宽
            est_total = max(220, self.width() - 124)
            avail = max(48, est_total - self.title_label.sizeHint().width() - self.meta_label.sizeHint().width() - 24)
        fm = QFontMetrics(self.subtitle_label.font())
        elided = fm.elidedText(raw, Qt.ElideRight, avail)
        self.subtitle_label.setText(elided)
        self.subtitle_label.setToolTip(raw if elided != raw else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_elided_subtitle()

    def set_item(self, item: dict | None):
        ensure_miku_fonts_loaded()
        self.emblem.set_item(item)
        if not item:
            self._unlocked = False
            self._treasured = False
            self._full_subtitle = ""
            self.title_label.setText("花间图鉴")
            self.subtitle_label.setText("")
            self.subtitle_label.setToolTip("")
            self.meta_label.setText("静候相逢")
            self.meta_label.setToolTip("")
            self.body_view.setHtml(self._render_body_html("点击上方任意一枚图鉴卡片，细品四时风候与相伴微光。", unlocked=False))
            self.update()
            return

        entry: CodexEntry = item["entry"]
        unlocked = bool(item.get("unlocked"))
        self._unlocked = unlocked
        self._treasured = unlocked and _is_treasured(entry)
        lot_stack = ceremony_css_font_stack(FONT_MODE_HANDWRITING)
        ui_sans_css = ui_sans_css_font_stack()
        self.title_label.setFont(ceremony_font(19, mode=FONT_MODE_HANDWRITING))
        self.body_view.setFont(speech_font(14, mode=FONT_MODE_HANDWRITING))

        if unlocked:
            self.title_label.setStyleSheet(
                f"color: #21493E; background: transparent; font-family: {lot_stack}; font-size: 19px;"
            )
            self.title_label.setText(entry.title)
            self._full_subtitle = entry.subtitle
            first_day = str(item.get("first_day") or "")
            last_day = str(item.get("last_day") or "")
            count = max(1, int(item.get("count") or 1))
            meta, meta_tip = self._format_detail_meta(first_day, last_day, count)
            self.meta_label.setText(meta)
            self.meta_label.setToolTip(meta_tip)
            self.meta_label.setStyleSheet(
                f"color: #2c6252; background: rgba(232, 245, 239, 220); font-family: {ui_sans_css}; font-size: 11px;"
                "border: 1px solid #c4dfd3; border-radius: 7px; padding: 2px 7px;"
            )
            self._refresh_elided_subtitle()
            self.body_view.setHtml(self._render_body_html(entry.lore, unlocked=True))
        else:
            # 未遇时绝不剧透花笺签文与点亮释文，仅温和呈现相遇线索
            self.title_label.setStyleSheet(
                f"color: #799087; background: transparent; font-family: {lot_stack}; font-size: 19px;"
            )
            self.title_label.setText(entry.sealed_title or "待逢")
            self._full_subtitle = "未遇素笺"
            self.meta_label.setText("静候有缘相逢")
            self.meta_label.setToolTip("")
            self.meta_label.setStyleSheet(
                f"color: #7c9289; background: rgba(238, 243, 240, 210); font-family: {ui_sans_css}; font-size: 11px;"
                "border: 1px solid #d4dfd9; border-radius: 7px; padding: 2px 7px;"
            )
            self._refresh_elided_subtitle()
            self.body_view.setHtml(self._render_body_html(f"相遇线索：{entry.clue}", unlocked=False))

        self.body_view.verticalScrollBar().setValue(0)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        w, h = float(self.width()), float(self.height())
        if w <= 8 or h <= 8:
            p.end()
            return
        outer = QRectF(2.0, 2.0, w - 4.0, h - 4.0)
        grad = QLinearGradient(0.0, 0.0, w, h)
        if self._treasured:
            grad.setColorAt(0.0, QColor("#FCF9F0"))
            grad.setColorAt(1.0, QColor("#F5EFE1"))
            outer_pen = QPen(QColor("#DFC798"), 1.35)
            inner_pen = QPen(QColor("#EAD7B2"), 0.95)
        elif self._unlocked:
            grad.setColorAt(0.0, QColor("#FCFBF5"))
            grad.setColorAt(1.0, QColor("#F3F7F2"))
            outer_pen = QPen(QColor("#C8DDD2"), 1.2)
            inner_pen = QPen(QColor("#E3DAC4"), 0.9)
        else:
            grad.setColorAt(0.0, QColor("#F7FAF8"))
            grad.setColorAt(1.0, QColor("#EFF4F1"))
            outer_pen = QPen(QColor("#CEDCD4"), 1.1, Qt.DashLine)
            inner_pen = QPen(QColor("#E2EAE5"), 0.85)

        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(outer, 13.0, 13.0)
        _paint_rice_paper_texture(p, outer.adjusted(1.5, 1.5, -1.5, -1.5), 11.5, opacity=0.19)
        p.setPen(outer_pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(outer, 13.0, 13.0)

        inner = outer.adjusted(6.0, 6.0, -6.0, -6.0)
        p.setPen(inner_pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(inner, 9.0, 9.0)

        # 四角克制青金小角饰
        p.setPen(QPen(QColor("#C9DBD2"), 1.1))
        cl = 6.5
        for cx, cy, sx, sy in (
            (inner.left() + 4.0, inner.top() + 4.0, 1.0, 1.0),
            (inner.right() - 4.0, inner.top() + 4.0, -1.0, 1.0),
            (inner.left() + 4.0, inner.bottom() - 4.0, 1.0, -1.0),
            (inner.right() - 4.0, inner.bottom() - 4.0, -1.0, -1.0),
        ):
            p.drawLine(QPointF(cx, cy), QPointF(cx + sx * cl, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + sy * cl))
        p.end()


class CodexDialog(QDialog):
    """「花间图鉴 · 时光收集册」古风宣纸青绿弹窗（4 卷 80 枚，540×620）。"""

    volume_changed = Signal(str)
    annual_letter_requested = Signal()

    def __init__(
        self,
        data_dir,
        *,
        memory: DesktopMemory | None = None,
        local_now=None,
        parent: QWidget | PanelProtocol | None = None,
        auto_backfill: bool = True,
        initial_volume: str = VOLUME_LOT,
        annual_letter_opener=None,
        assets_dir: Path | str | None = None,
    ):
        super().__init__(parent)
        ensure_miku_fonts_loaded()

        self.data_dir = Path(data_dir)
        self._assets_dir = Path(assets_dir) if assets_dir is not None else None
        self.memory = memory if isinstance(memory, DesktopMemory) else DesktopMemory(self.data_dir)
        self._local_now = local_now or datetime.now
        self._auto_backfill = bool(auto_backfill)
        self._annual_letter_opener = annual_letter_opener
        self._annual_dialog = None
        self._current_volume = initial_volume if initial_volume in CATALOG_BY_VOLUME else VOLUME_LOT
        self._selected_key_by_volume: dict[str, str] = {}
        self._snapshot: dict = {}
        self._tiles: list[_CodexTile] = []

        self.setObjectName("codexDialog")
        self.setWindowTitle("Miku · 花间图鉴")
        self.setStyleSheet(_build_dialog_style())
        self.setMinimumSize(500, 560)
        self.resize(540, 620)

        lot_stack = ceremony_css_font_stack(FONT_MODE_HANDWRITING)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # ---- 1. 顶部典籍卷首栏 ----
        header_row = QHBoxLayout()
        header_row.setContentsMargins(2, 0, 2, 0)
        header_row.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)

        self.title_label = QLabel("花间图鉴 · 时光收集册", self)
        self.title_label.setObjectName("codexTitle")
        self.title_label.setFont(ceremony_font(22, mode=FONT_MODE_HANDWRITING))
        self.title_label.setStyleSheet(
            f"color: #21493E; background: transparent; font-family: {lot_stack}; font-size: 22px;"
        )
        self.title_label.setTextFormat(Qt.PlainText)

        self.subtitle_label = QLabel("四时花信与相伴微光，皆藏于此笺", self)
        self.subtitle_label.setObjectName("codexSubtitle")
        self.subtitle_label.setTextFormat(Qt.PlainText)

        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)

        self.progress_seal = _CollectionSealBadge(self)

        header_row.addLayout(title_col, 1)
        header_row.addWidget(self.progress_seal, 0, Qt.AlignVCenter | Qt.AlignRight)
        root.addLayout(header_row)

        # ---- 2. 四卷书签切换胶囊（清晰功能无衬线体 13px DemiBold，零糊笔楷书、500×560 与 540×620 单行零溢出） ----
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(6)
        self.volume_buttons: dict[str, QPushButton] = {}
        tab_font = ui_sans_font(13, weight=QFont.DemiBold)
        for vol in VOLUMES:
            btn = QPushButton(VOLUME_TAB_LABELS.get(vol, VOLUME_TITLES[vol]), self)
            btn.setObjectName("volumeTab")
            btn.setCheckable(True)
            btn.setFont(tab_font)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.clicked.connect(lambda _checked=False, v=vol: self.switch_volume(v))
            self.volume_buttons[vol] = btn
            tab_row.addWidget(btn, 1)
        root.addLayout(tab_row)

        # ---- 2.5 卷四 60h 黑胶满阶印记（仅达标时温柔呈现，未满 60h 严格隐藏、零催促）与岁时纪念戳 ----
        self.vinyl_master_badge = QLabel("♪ 60h · 案头黑胶已满阶", self)
        self.vinyl_master_badge.setObjectName("vinylMasterBadge")
        self.vinyl_master_badge.setTextFormat(Qt.PlainText)
        self.vinyl_master_badge.setAlignment(Qt.AlignCenter)
        self.vinyl_master_badge.setToolTip("累计专注已满 60 小时，书桌四阶黑胶唱机已点亮，这份安静的陪伴已被妥帖珍藏♪")
        self.vinyl_master_badge.hide()
        root.addWidget(self.vinyl_master_badge)

        self.special_stamp_badge = QLabel("", self)
        self.special_stamp_badge.setObjectName("specialStampBadge")
        self.special_stamp_badge.setTextFormat(Qt.PlainText)
        self.special_stamp_badge.setAlignment(Qt.AlignCenter)
        self.special_stamp_badge.hide()
        root.addWidget(self.special_stamp_badge)

        # ---- 3. 中部 4 列古风卡片墙 ----
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("codexScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        self._grid_host = QWidget(self.scroll_area)
        self._grid_host.setMinimumWidth(0)
        self._grid_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.grid_layout = QGridLayout(self._grid_host)
        self.grid_layout.setContentsMargins(2, 2, 6, 6)
        self.grid_layout.setHorizontalSpacing(9)
        self.grid_layout.setVerticalSpacing(9)
        for col in range(4):
            self.grid_layout.setColumnStretch(col, 1)
        self.scroll_area.setWidget(self._grid_host)
        root.addWidget(self.scroll_area, 1)

        # ---- 4. 底部固定宣纸详情笺栏 ----
        self.detail_panel = _CodexDetailPanel(self)
        root.addWidget(self.detail_panel)

        # ---- 5. 底栏轻提示与收好按钮 ----
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(2, 0, 2, 0)
        footer_row.setSpacing(8)

        self.footer_hint = QLabel("所有收藏印记仅留在本机，静候四时有缘相逢。", self)
        self.footer_hint.setObjectName("codexFooterHint")
        self.footer_hint.setTextFormat(Qt.PlainText)

        self.annual_scroll_button = QPushButton("时光长卷", self)
        self.annual_scroll_button.setObjectName("codexAnnualBtn")
        self.annual_scroll_button.setToolTip("打开岁华时光长卷，回望春夏秋冬的相伴点滴")
        self.annual_scroll_button.setCursor(Qt.PointingHandCursor)
        self.annual_scroll_button.clicked.connect(self._on_annual_scroll_clicked)

        self.close_button = QPushButton("收好", self)
        self.close_button.setObjectName("codexCloseBtn")
        self.close_button.setCursor(Qt.PointingHandCursor)
        self.close_button.clicked.connect(self.hide)

        footer_row.addWidget(self.footer_hint, 1)
        footer_row.addWidget(self.annual_scroll_button, 0)
        footer_row.addWidget(self.close_button, 0)
        root.addLayout(footer_row)

        # 挂载滚轮防误改守卫（自动保护非滚动选择控件，保留卡片墙滚动区正常滚轮翻页）
        install_no_wheel_guard(self)

        self.reload(run_backfill=self._auto_backfill)

    @property
    def current_volume(self) -> str:
        return self._current_volume

    @property
    def tiles(self) -> list[_CodexTile]:
        return list(self._tiles)

    def _clear_grid(self):
        self._tiles.clear()
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _on_annual_scroll_clicked(self):
        self.annual_letter_requested.emit()
        if callable(self._annual_letter_opener):
            self._annual_letter_opener()
            return
        sig_method = QMetaMethod.fromSignal(self.annual_letter_requested)
        if self.isSignalConnected(sig_method):
            return
        from weekly_letter_ui import WeeklyLetterDialog

        if self._annual_dialog is None:
            self._annual_dialog = WeeklyLetterDialog(
                self.memory,
                local_now=self._local_now,
                parent=self,
                initial_period_kind="annual",
            )
        self._annual_dialog.present("annual")

    def closeEvent(self, event):
        if self._annual_dialog is not None:
            try:
                self._annual_dialog.shutdown()
                self._annual_dialog.hide()
            except Exception as exc:
                log_exception_throttled("codex_ui", "annual_dialog_close", exc, context="关闭年度回信弹窗失败")
        super().closeEvent(event)

    def _sync_header_and_tabs(self):
        unlocked = int(self._snapshot.get("unlocked", 0))
        total = int(self._snapshot.get("total", 80))
        self.progress_seal.set_progress(unlocked, total)
        vols = self._snapshot.get("volumes") or {}
        for vol, btn in self.volume_buttons.items():
            vinfo = vols.get(vol) or {}
            vu = int(vinfo.get("unlocked", 0))
            vt = int(vinfo.get("total", len(CATALOG_BY_VOLUME[vol])))
            short_label = VOLUME_TAB_LABELS.get(vol, VOLUME_TITLES[vol])
            btn.setText(f"{short_label} ({vu}/{vt})")
            btn.setToolTip(f"{VOLUME_TITLES[vol]}（已遇 {vu} / {vt}）")
            btn.setChecked(vol == self._current_volume)
        vinyl_mastered = bool(self._snapshot.get("vinyl_mastered", False))
        self.vinyl_master_badge.setVisible(vinyl_mastered and self._current_volume == VOLUME_GLIMMER)
        stamps = list(self._snapshot.get("special_day_stamps") or ())
        if stamps and self._current_volume == VOLUME_ENCOUNTER:
            titles = " · ".join(str(s.get("title") or s.get("key") or "") for s in stamps[:3] if s)
            self.special_stamp_badge.setText(f"✦ 纪念戳：{titles}")
            self.special_stamp_badge.setVisible(bool(titles))
        else:
            self.special_stamp_badge.setVisible(False)

    def _rebuild_current_volume(self):
        self._clear_grid()
        vols = self._snapshot.get("volumes") or {}
        vinfo = vols.get(self._current_volume) or {}
        items: list[dict] = list(vinfo.get("items") or ())

        for idx, item in enumerate(items):
            tile = _CodexTile(item, self._grid_host)
            tile.clicked.connect(lambda _checked=False, key=item["entry"].key: self.select_entry(key))
            row, col = divmod(idx, 4)
            self.grid_layout.addWidget(tile, row, col)
            self._tiles.append(tile)

        rows = (len(items) + 3) // 4
        margins = self.grid_layout.contentsMargins()
        v_space = self.grid_layout.verticalSpacing()
        exact_h = rows * 118 + max(0, rows - 1) * v_space + margins.top() + margins.bottom()
        self._grid_host.setMinimumHeight(exact_h)
        self._grid_host.setMaximumHeight(max(exact_h, 120))
        self.grid_layout.invalidate()
        self.grid_layout.activate()
        self._grid_host.updateGeometry()
        self._grid_host.adjustSize()

        # 默认选中记住的条目，否则优先选中本卷第一枚已点亮条目，再否则选第一枚
        preferred_key = self._selected_key_by_volume.get(self._current_volume)
        if not any(t.entry.key == preferred_key for t in self._tiles):
            first_unlocked = next((t.entry.key for t in self._tiles if t.item.get("unlocked")), None)
            preferred_key = first_unlocked or (self._tiles[0].entry.key if self._tiles else "")
        if preferred_key:
            self.select_entry(preferred_key)
        else:
            self.detail_panel.set_item(None)
        self.scroll_area.verticalScrollBar().setValue(0)

    def select_entry(self, entry_key: str) -> bool:
        """选中当前卷中指定 key 的卡片并刷新底部宣纸详情笺。"""
        found_item = None
        for tile in self._tiles:
            matched = tile.entry.key == entry_key
            tile.set_selected(matched)
            if matched:
                found_item = tile.item
        if found_item is not None:
            self._selected_key_by_volume[self._current_volume] = entry_key
            self.detail_panel.set_item(found_item)
            return True
        return False

    def switch_volume(self, volume: str):
        if volume not in CATALOG_BY_VOLUME:
            return
        changed = self._current_volume != volume
        self._current_volume = volume
        self._sync_header_and_tabs()
        self._rebuild_current_volume()
        if changed:
            self.volume_changed.emit(volume)

    def _codex_skin_assets_dir(self) -> Path:
        if self._assets_dir is not None:
            return self._assets_dir
        parent = self.parent()
        ctrl = getattr(parent, "controller", None) if parent is not None else None
        if ctrl is not None:
            ctrl_assets = getattr(ctrl, "assets_dir", None)
            if ctrl_assets is not None:
                return Path(ctrl_assets)
            pet = getattr(ctrl, "pet", None)
            pipe = getattr(pet, "skin_pipeline", None) if pet is not None else None
            pipe_assets = getattr(pipe, "assets_dir", None) if pipe is not None else None
            if pipe_assets is not None:
                return Path(pipe_assets)
        return app_root() / "assets"

    def _filter_snapshot_for_display(self, snapshot: dict) -> dict:
        """仅在展示层过滤缺少睡衣资产时的 gift:gift_rice 卡片，并同步扣减卷三与总展示分母。"""
        if is_skin_available("pajama", self._codex_skin_assets_dir()):
            return snapshot
        vols = snapshot.get("volumes")
        if not isinstance(vols, dict) or VOLUME_ENCOUNTER not in vols:
            return snapshot
        enc_info = vols.get(VOLUME_ENCOUNTER)
        if not isinstance(enc_info, dict):
            return snapshot
        raw_items = list(enc_info.get("items") or ())
        filtered_items = [item for item in raw_items if item["entry"].key != "gift:gift_rice"]
        removed_items = [item for item in raw_items if item["entry"].key == "gift:gift_rice"]
        if not removed_items:
            return snapshot
        removed_total = len(removed_items)
        removed_unlocked = sum(1 for item in removed_items if item.get("unlocked"))
        new_enc = dict(enc_info)
        new_enc["items"] = filtered_items
        new_enc["total"] = max(0, int(enc_info.get("total", len(raw_items))) - removed_total)
        new_enc["unlocked"] = max(0, int(enc_info.get("unlocked", 0)) - removed_unlocked)
        new_vols = dict(vols)
        new_vols[VOLUME_ENCOUNTER] = new_enc
        new_snap = dict(snapshot)
        new_snap["volumes"] = new_vols
        new_snap["total"] = max(0, int(snapshot.get("total", 80)) - removed_total)
        new_snap["unlocked"] = max(0, int(snapshot.get("unlocked", 0)) - removed_unlocked)
        return new_snap

    def reload(self, *, run_backfill: bool = False):
        """重新从本地 SQLite 加载全部 4 卷 80 枚图鉴状态，必要时先执行幂等历史回填。"""
        ensure_miku_fonts_loaded()
        if run_backfill:
            try:
                sync_codex_backfill(self.data_dir, self.memory, now=self._local_now())
            except Exception as exc:
                log_exception_throttled("codex_ui", "codex_backfill", exc, context="同步图鉴历史回填失败")
        self._snapshot = self._filter_snapshot_for_display(get_codex_snapshot(self.memory))
        self._sync_header_and_tabs()
        self._rebuild_current_volume()

    def present(self, *, volume: str | None = None):
        """刷新图鉴状态并置顶展示收集册弹窗。"""
        if volume in CATALOG_BY_VOLUME:
            self._current_volume = volume
        self.reload(run_backfill=self._auto_backfill)
        self.showNormal()
        self.raise_()
        self.activateWindow()

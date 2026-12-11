"""每日花笺水彩竖排签卡界面（贴合花间小憩宣纸青绿美学）。"""
from functools import lru_cache
from pathlib import Path
import sqlite3

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app_paths import app_root
from daily_lot import DailyLotStore, format_journal_entry
from desktop_memory import DesktopMemory, MEMORY_ERRORS
from desktop_state import WEATHER
from miku_core.runtime_log import log_exception_throttled
from miku_fonts import (
    MIKU_SPEECH_COLOR,
    ensure_miku_fonts_loaded,
    make_lot_font,
    ui_sans_css_font_stack,
    ui_sans_font,
)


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


class _LotCanvas(QWidget):
    """手绘宣纸风花笺卡面：展示印章、竖排花名、签级、签文与宜忌。"""

    def __init__(self):
        super().__init__()
        self.record = None
        self.shaking = False
        self._shake_step = 0
        self.setMinimumSize(320, 310)

    def set_record(self, record):
        self.record = record
        self.shaking = False
        self.update()

    def set_shaking(self, step):
        self.shaking = True
        self._shake_step = step
        self.update()

    @staticmethod
    def _flower_char_rects(strip: QRectF, seal_rect: QRectF, count: int) -> list[QRectF]:
        """在印章上方有效竖条区间内计算竖排花名居中格区（2 字舒朗、3-4 字紧凑且绝不压印章）。"""
        n = max(1, int(count))
        avail_top = strip.top() + 12.0
        avail_bottom = seal_rect.top() - 10.0
        avail_h = max(24.0, avail_bottom - avail_top)
        if n <= 2:
            char_h = min(38.0, avail_h / n)
            gap = min(18.0, max(6.0, (avail_h - n * char_h) * 0.22)) if n > 1 else 0.0
        elif n == 3:
            char_h = min(36.0, avail_h / n)
            gap = min(10.0, max(2.0, (avail_h - n * char_h) * 0.12))
        else:
            gap = 4.0 if avail_h >= n * 34.0 else 0.0
            char_h = min(34.0, max(12.0, (avail_h - gap * (n - 1)) / n))
        total_h = n * char_h + max(0, n - 1) * gap
        if total_h > avail_h:
            gap = 0.0
            char_h = avail_h / n
            total_h = avail_h
        start_y = avail_top + (avail_h - total_h) * 0.5
        return [
            QRectF(strip.left(), start_y + idx * (char_h + gap), strip.width(), char_h)
            for idx in range(n)
        ]

    def _is_great_lot(self) -> bool:
        if not isinstance(self.record, dict):
            return False
        lot = self.record.get("lot")
        return getattr(lot, "rank", "") == "上上签"

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        w, h = self.width(), self.height()

        is_great = self._is_great_lot()
        # 宣纸渐变底卡：上上签切为暖宣纸淡金双框，普通签保持浅青宣纸底卡
        grad = QLinearGradient(0, 0, w, h)
        if is_great:
            grad.setColorAt(0.0, QColor("#FCF9F0"))
            grad.setColorAt(1.0, QColor("#F6F0E2"))
            outer_pen = QPen(QColor("#DFC798"), 1.5)
            inner_pen = QPen(QColor("#EAD7B2"), 1.0)
        else:
            grad.setColorAt(0.0, QColor("#fcfbf6"))
            grad.setColorAt(1.0, QColor("#f2f7f2"))
            outer_pen = QPen(QColor("#c7d9ce"), 1.2)
            inner_pen = QPen(QColor("#dce8e0"), 1.0)
        outer_rect = QRectF(4, 4, w - 8, h - 8)
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(outer_rect, 16, 16)
        _paint_rice_paper_texture(p, outer_rect.adjusted(1.5, 1.5, -1.5, -1.5), 14.5, opacity=0.19)
        p.setPen(outer_pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(outer_rect, 16, 16)

        # 内框细线
        p.setPen(inner_pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(13, 13, w - 26, h - 26), 11, 11)

        if self.shaking:
            offset = (-6, 6, -4, 4, -2, 0)[self._shake_step % 6]
            p.save()
            p.translate(offset, 0)
            p.setPen(QColor("#386c5c"))
            p.setFont(make_lot_font(20))
            p.drawText(QRectF(24, h * 0.35, w - 48, 42), Qt.AlignCenter, "轻摇竹筒，花信将至…")
            p.setPen(QColor("#78968b"))
            p.setFont(ui_sans_font(13))
            p.drawText(QRectF(24, h * 0.53, w - 48, 28), Qt.AlignCenter, "正为你撷取今日一支花笺")
            p.restore()
            p.end()
            return

        if self.record is None:
            p.setPen(QColor("#316859"))
            p.setFont(make_lot_font(22))
            p.drawText(QRectF(24, h * 0.30, w - 48, 44), Qt.AlignCenter, "花 间 小 笺")
            p.setPen(QColor("#69877c"))
            p.setFont(ui_sans_font(13))
            p.drawText(
                QRectF(28, h * 0.47, w - 56, 68),
                Qt.AlignCenter | Qt.TextWordWrap,
                "每日一签，随四时风候而异。\n点击下方按钮，请 Miku 抽今日花笺。",
            )
            p.end()
            return

        lot = self.record["lot"]
        accent = QColor(lot.accent)

        # 顶部日期、节气与天气注脚（功能小字保持清晰功能无衬线体）
        meta_parts = [self.record["day"]]
        if self.record.get("term"):
            meta_parts.append(self.record["term"])
        w_label = WEATHER.get(self.record.get("weather", ""))
        if w_label:
            meta_parts.append(w_label)
        p.setPen(QColor("#6d897e"))
        p.setFont(ui_sans_font(12))
        p.drawText(QRectF(24, 22, w - 48, 22), Qt.AlignLeft | Qt.AlignVCenter, " · ".join(meta_parts))

        # 右上角朱砂风签级徽章（功能小字保持清晰功能无衬线体）
        badge_rect = QRectF(w - 94, 22, 68, 24)
        p.setPen(QPen(accent, 1.0))
        badge_bg = QColor(accent)
        badge_bg.setAlpha(28)
        p.setBrush(badge_bg)
        p.drawRoundedRect(badge_rect, 8, 8)
        p.setPen(accent.darker(125))
        p.setFont(ui_sans_font(12, weight=QFont.Bold))
        p.drawText(badge_rect, Qt.AlignCenter, lot.rank)

        # 左侧竖排花名条 + 底部朱红小印
        strip = QRectF(26, 56, 60, h - 84)
        strip_bg = QColor(accent)
        strip_bg.setAlpha(22)
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 80), 1.0))
        p.setBrush(strip_bg)
        p.drawRoundedRect(strip, 12, 12)

        # 小印章位置先定，花名在印章上方有效竖条区间内垂直居中排布
        seal_rect = QRectF(strip.center().x() - 18, strip.bottom() - 36, 36, 24)
        chars = list(lot.flower)
        char_rects = self._flower_char_rects(strip, seal_rect, len(chars))
        p.setPen(QColor("#234940"))
        flower_px = 26
        if char_rects and char_rects[0].height() < 28:
            flower_px = max(14, int(char_rects[0].height() - 2))
        p.setFont(make_lot_font(flower_px))
        for ch, rect in zip(chars, char_rects):
            p.drawText(rect, Qt.AlignCenter, ch)

        # 左下朱红小印（功能小字保持清晰功能无衬线体）
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#b95654"))
        p.drawRoundedRect(seal_rect, 5, 5)
        p.setPen(QColor("#fff8f3"))
        p.setFont(ui_sans_font(11, weight=QFont.Bold))
        p.drawText(seal_rect, Qt.AlignCenter, lot.seal)

        # 右侧正文区：花语与签诗采用玄冬楷书，签诗使用定案黛竹青 #1E6B58
        rx = 102
        rw = w - rx - 26
        p.setPen(accent.darker(120))
        p.setFont(make_lot_font(17))
        p.drawText(QRectF(rx, 56, rw, 28), Qt.AlignLeft | Qt.AlignVCenter, f"花语 · {lot.language}")

        p.setPen(QPen(QColor("#e5d7b8" if is_great else "#d9e6de"), 1.0))
        p.drawLine(rx, 90, rx + rw, 90)

        p.setPen(QColor(MIKU_SPEECH_COLOR))
        p.setFont(make_lot_font(19))
        p.drawText(QRectF(rx, 98, rw, max(64, h - 212)), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, lot.poem)

        # 宜忌浅底卡片（功能小字保持清晰功能无衬线体）
        hint_rect = QRectF(rx, h - 108, rw, 80)
        p.setPen(QPen(QColor("#e7d8ba" if is_great else "#dde9e2"), 1.0))
        p.setBrush(QColor(255, 255, 255, 210))
        p.drawRoundedRect(hint_rect, 10, 10)
        p.setPen(QColor("#336e5c"))
        p.setFont(ui_sans_font(12, weight=QFont.DemiBold))
        p.drawText(
            QRectF(rx + 10, hint_rect.top() + 8, rw - 20, 32),
            Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap,
            f"宜：{lot.yi}",
        )
        p.setPen(QColor("#7d6b66"))
        p.setFont(ui_sans_font(12))
        p.drawText(
            QRectF(rx + 10, hint_rect.top() + 42, rw - 20, 32),
            Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap,
            f"忌：{lot.ji}",
        )
        p.end()


class DailyLotDialog(QDialog):
    """每日花笺抽签弹窗，支持摇签动效与一键收录到记忆手账。"""

    lot_drawn = Signal(dict)
    save_to_journal_requested = Signal(str)
    shake_started = Signal()
    codex_requested = Signal()

    def __init__(self, store_root, local_now, weather_callable=None, parent=None, *, journal_saver=None, sfx_callback=None):
        super().__init__(parent)
        self.lot_store = DailyLotStore(store_root)
        self.local_now = local_now
        self.weather_callable = weather_callable or (lambda: "")
        self.journal_saver = journal_saver
        self.sfx_callback = sfx_callback
        self.current_record = None
        self._shake_step = 0

        self.setObjectName("dailyLotDialog")
        self.setWindowTitle("Miku · 每日花笺")
        ui_sans_css = ui_sans_css_font_stack()
        self.setStyleSheet(
            f"""
            QDialog#dailyLotDialog {{ background: #f4faf6; color: #24443f; font-family: {ui_sans_css}; font-size: 13px; }}
            QLabel#lotHint {{ color: #638378; font-size: 12px; }}
            QPushButton {{ background: #e6f1ea; color: #265144; border: 0; border-radius: 9px; padding: 8px 14px; font-size: 13px; }}
            QPushButton:hover {{ background: #d6e9de; }}
            QPushButton#primary {{ background: #397e6e; color: white; font-weight: 600; }}
            QPushButton#primary:hover {{ background: #2c6a5b; }}
            QPushButton:disabled, QPushButton#primary:disabled {{ background: #dce6e0; color: #8ba097; }}
            """
        )
        self.resize(396, 430)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        self.canvas = _LotCanvas()
        layout.addWidget(self.canvas, 1)

        self.hint = QLabel("今日尚未抽签。")
        self.hint.setObjectName("lotHint")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.draw_button = QPushButton("抽今日花笺")
        self.draw_button.setObjectName("primary")
        self.draw_button.clicked.connect(self.start_draw)

        self.journal_button = QPushButton("记入手账")
        self.journal_button.clicked.connect(self.save_to_journal)

        self.codex_button = QPushButton("花间图鉴")
        self.codex_button.setObjectName("lotCodexBtn")
        self.codex_button.setToolTip("打开花间图鉴，翻阅已收集的花笺")
        self.codex_button.clicked.connect(self.codex_requested.emit)

        self.close_button = QPushButton("收好")
        self.close_button.clicked.connect(self.hide)

        row.addWidget(self.draw_button)
        row.addWidget(self.journal_button)
        row.addWidget(self.codex_button)
        row.addStretch(1)
        row.addWidget(self.close_button)
        layout.addLayout(row)

        self._shake_timer = QTimer(self)
        self._shake_timer.setInterval(70)
        self._shake_timer.timeout.connect(self._tick_shake)

        self.refresh()

    def _sync_journal_button_style(self, saved: bool):
        target_name = "" if saved else "primary"
        if self.journal_button.objectName() != target_name:
            self.journal_button.setObjectName(target_name)
            style = self.journal_button.style()
            if style is not None:
                style.unpolish(self.journal_button)
                style.polish(self.journal_button)

    def refresh(self):
        self._shake_timer.stop()
        record = self.lot_store.today_record(self.local_now())
        self.current_record = record
        self.canvas.set_record(record)
        if record is None:
            self.draw_button.setText("抽今日花笺")
            self.draw_button.setEnabled(True)
            self.draw_button.show()
            self.journal_button.hide()
            self.hint.setText("每日一签，随节气与今日天气轻轻取一支花笺。")
        else:
            self.draw_button.hide()
            self.journal_button.show()
            saved = record.get("saved_to_journal", False)
            self._sync_journal_button_style(saved)
            self.journal_button.setEnabled(not saved)
            self.journal_button.setText("已记入手账" if saved else "记入手账")
            self.hint.setText(f"今日花笺：{record['lot'].flower} · {record['lot'].rank}。明天再来抽下一支吧♪")

    def start_draw(self):
        if self._shake_timer.isActive():
            return
        self._shake_step = 0
        self.draw_button.setEnabled(False)
        self.hint.setText("轻摇竹筒中…")
        self.canvas.set_shaking(0)
        self.shake_started.emit()
        if callable(self.sfx_callback):
            try:
                self.sfx_callback("lot_shake")
            except Exception as exc:
                log_exception_throttled("daily_lot_ui", "lot_shake_sfx", exc, context="播放摇签微音效失败")
        self._shake_timer.start()

    def _tick_shake(self):
        self._shake_step += 1
        if self._shake_step < 6:
            self.canvas.set_shaking(self._shake_step)
            return
        self._shake_timer.stop()
        self.finish_draw()

    def finish_draw(self):
        wall = self.local_now()
        weather = self.weather_callable() if callable(self.weather_callable) else ""
        try:
            record, created = self.lot_store.draw_today(wall, weather=weather)
        except OSError:
            self.canvas.set_record(self.current_record)
            self.draw_button.setEnabled(True)
            self.draw_button.show()
            self.hint.setText("抽签未能写入本地数据目录，请检查目录权限后再试一次。")
            return
        self.current_record = record
        self.canvas.set_record(record)
        self.draw_button.hide()
        self.journal_button.show()
        saved = record.get("saved_to_journal", False)
        self._sync_journal_button_style(saved)
        self.journal_button.setEnabled(not saved)
        self.journal_button.setText("已记入手账" if saved else "记入手账")
        self.hint.setText(f"抽到「{record['lot'].flower} · {record['lot'].rank}」——{record['lot'].language}。")
        if created:
            self.lot_drawn.emit(record)

    @staticmethod
    def _failure_reason(exc):
        if isinstance(exc, PermissionError):
            return "保存失败，请检查数据目录权限。"
        if isinstance(exc, sqlite3.Error):
            return "保存失败，记忆手账数据库暂时不可写，请稍后重试。"
        if isinstance(exc, OSError):
            return "保存失败，无法写入本地数据目录，请检查目录权限。"
        msg = str(exc).strip()
        return msg if msg.startswith("保存失败") else (f"保存失败：{msg}" if msg else "保存失败，请检查数据目录权限。")

    def _persist_journal_entry(self, record, text):
        """真正将花笺落盘到记忆手账，返回 (ok: bool, error_reason: str)。"""
        if callable(self.journal_saver):
            try:
                res = self.journal_saver(text)
            except Exception as exc:
                return False, self._failure_reason(exc)
            if isinstance(res, tuple) and len(res) >= 2:
                ok = bool(res[0])
                reason = str(res[1] or "").strip()
                return ok, ("" if ok else (reason or "保存失败，请检查数据目录权限。"))
            ok = bool(res)
            return ok, ("" if ok else "保存失败，请检查数据目录权限。")
        try:
            DesktopMemory(self.lot_store.root).remember_lot(record["day"], text)
            return True, ""
        except MEMORY_ERRORS as exc:
            return False, self._failure_reason(exc)

    def save_to_journal(self):
        if self.current_record is None or self.current_record.get("saved_to_journal"):
            return False
        text = format_journal_entry(self.current_record)
        ok, reason = self._persist_journal_entry(self.current_record, text)
        if not ok:
            self.hint.setText(reason or "保存失败，请检查数据目录权限。")
            self.journal_button.setEnabled(True)
            self.journal_button.setText("记入手账")
            return False
        try:
            marked = bool(self.lot_store.mark_saved_to_journal(self.current_record["day"]))
        except OSError as exc:
            self.hint.setText(self._failure_reason(exc))
            self._sync_journal_button_style(False)
            self.journal_button.setEnabled(True)
            self.journal_button.setText("记入手账")
            return False
        if not marked:
            self.hint.setText("保存失败，今日花笺状态未能写入，请检查数据目录权限。")
            self._sync_journal_button_style(False)
            self.journal_button.setEnabled(True)
            self.journal_button.setText("记入手账")
            return False
        self.current_record["saved_to_journal"] = True
        self._sync_journal_button_style(True)
        self.journal_button.setEnabled(False)
        self.journal_button.setText("已记入手账")
        self.hint.setText("已把今日花笺收进记忆手账啦♪")
        self.save_to_journal_requested.emit(text)
        return True

    def refresh_fonts(self):
        """字体模式切换后刷新花笺宣纸画布。"""
        ensure_miku_fonts_loaded()
        self.canvas.update()

    def present(self):
        self.refresh()
        self.showNormal()
        self.raise_()
        self.activateWindow()

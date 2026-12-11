# -*- coding: utf-8 -*-
"""专注悬浮条无焦点抢占白噪音微面板（宣纸青绿毛玻璃圆角浮卡，约 232×164px）。"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QLinearGradient, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ambient_sound import (
    AMBIENT_LABELS,
    is_custom_track_key,
    normalize_ambient_mix,
    normalize_ambient_presets,
)
from miku_fonts import tabular_num_css_font_stack, tabular_num_font, ui_sans_css_font_stack
from settings_store import DEFAULT_AMBIENT_PRESETS
from settings_widgets import install_no_wheel_guard
from skin_manifest import skin_ui_theme_key


_THEMES = {
    "kimono": {
        "shadow_soft": (38, 68, 54, 15),
        "shadow": (38, 68, 54, 30),
        "bg_top": (252, 255, 251, 244),
        "bg_bottom": (236, 246, 240, 244),
        "border": "#b2cebc",
        "title": "#26594c",
        "muted": "#5c7c71",
        "chip_bg": "#e7f2ec",
        "chip_border": "#cde0d5",
        "chip_fg": "#28584a",
        "chip_hover": "#d7eae0",
        "active_bg": "#397e6e",
        "active_border": "#2d695b",
        "active_fg": "#ffffff",
        "groove": "#d8e9e0",
        "fill": "#397e6e",
        "link_fg": "#2f6e5e",
        "link_hover": "#e4f2eb",
    },
    "pajama": {
        "shadow_soft": (82, 64, 128, 16),
        "shadow": (82, 64, 128, 32),
        "bg_top": (253, 250, 255, 244),
        "bg_bottom": (238, 231, 251, 244),
        "border": "#c4b3e6",
        "title": "#4e3c78",
        "muted": "#726199",
        "chip_bg": "#eee6fc",
        "chip_border": "#d6c8f0",
        "chip_fg": "#4f3c7c",
        "chip_hover": "#e0d3f7",
        "active_bg": "#8267c9",
        "active_border": "#6e53b8",
        "active_fg": "#ffffff",
        "groove": "#e3dbf5",
        "fill": "#8267c9",
        "link_fg": "#654ca8",
        "link_hover": "#ece4fa",
    },
}


def _resolve_theme_key(pet_or_key) -> str:
    key = skin_ui_theme_key(pet_or_key)
    return key if key in _THEMES else "kimono"


class FocusAmbientPopover(QWidget):
    """专注悬浮条旁的无焦点白噪音速调浮卡：3 预设配方 + 静音速切 + 总音量 + 混音器轻链。"""

    toggle_mute_requested = Signal()
    preset_selected = Signal(int, dict)
    volume_changed = Signal(int)
    open_mixer_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, theme_key: str = "kimono"):
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("focusAmbientPopover")
        self.setWindowTitle("Miku · 白噪音微面板")

        self.theme_key = _resolve_theme_key(theme_key)
        self._mode = "off"
        self._volume = 35
        self._mix = normalize_ambient_mix(None)
        self._presets = normalize_ambient_presets(DEFAULT_AMBIENT_PRESETS)
        self._active_preset_index = -1
        self._custom_tracks: list[tuple[str, int]] = []
        self._anchor_widget: QWidget | None = None
        self._app_filter_installed = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(13, 11, 13, 12)
        outer.setSpacing(7)

        # 顶行：状态标题 + 静音/开启速切按钮
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.status_label = QLabel("白噪音 · 静音")
        self.status_label.setObjectName("popoverStatus")
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.mute_button = QPushButton("开启")
        self.mute_button.setObjectName("popoverMute")
        self.mute_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mute_button.setFixedHeight(22)
        self.mute_button.clicked.connect(self.toggle_mute_requested.emit)
        header.addWidget(self.status_label, 1)
        header.addWidget(self.mute_button)
        outer.addLayout(header)

        # 中行：3 枚多轨预设配方胶囊
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(5)
        self.preset_buttons: list[QPushButton] = []
        for idx in range(3):
            btn = QPushButton()
            btn.setObjectName("popoverPreset")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setMinimumWidth(0)
            btn.setFixedHeight(26)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _c=False, i=idx: self._on_preset_clicked(i))
            self.preset_buttons.append(btn)
            preset_row.addWidget(btn, 1)
        outer.addLayout(preset_row)

        # 总音量滑块行（挂载防滚轮误改守卫）
        vol_row = QHBoxLayout()
        vol_row.setContentsMargins(0, 2, 0, 1)
        vol_row.setSpacing(7)
        vol_caption = QLabel("音量")
        vol_caption.setObjectName("popoverMuted")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(35)
        self.volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume_slider.valueChanged.connect(self._on_volume_slider_changed)
        self.volume_label = QLabel("35%")
        self.volume_label.setObjectName("popoverPct")
        self.volume_label.setFont(tabular_num_font(11))
        self.volume_label.setMinimumWidth(32)
        self.volume_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        vol_row.addWidget(vol_caption)
        vol_row.addWidget(self.volume_slider, 1)
        vol_row.addWidget(self.volume_label)
        outer.addLayout(vol_row)

        # 自定义本地音轨柔和摘要行（仅存在激活的自定义轨时显示，严守 232px 紧凑宽度零溢出）
        self.custom_tracks_label = QLabel("")
        self.custom_tracks_label.setObjectName("popoverCustom")
        self.custom_tracks_label.setTextFormat(Qt.TextFormat.PlainText)
        self.custom_tracks_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.custom_tracks_label.hide()
        outer.addWidget(self.custom_tracks_label)

        # 底部轻链：打开完整 FocusDialog 多轨混音
        link_row = QHBoxLayout()
        link_row.setContentsMargins(0, 0, 0, 0)
        link_row.addStretch(1)
        self.mixer_link_button = QPushButton("细调多轨混音…")
        self.mixer_link_button.setObjectName("popoverLink")
        self.mixer_link_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mixer_link_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mixer_link_button.setFixedHeight(22)
        self.mixer_link_button.clicked.connect(self._on_open_mixer_clicked)
        link_row.addWidget(self.mixer_link_button)
        link_row.addStretch(1)
        outer.addLayout(link_row)

        self.setFixedWidth(232)
        self.setMinimumHeight(148)
        self.setMaximumHeight(198)
        self._apply_theme(self.theme_key)
        self._refresh_preset_buttons()
        self.adjustSize()
        install_no_wheel_guard(self)

    def _apply_theme(self, theme_key: str) -> None:
        key = _resolve_theme_key(theme_key)
        t = _THEMES[key]
        self.theme_key = key
        ui_sans_css = ui_sans_css_font_stack()
        tabular_css = tabular_num_css_font_stack()
        self.setStyleSheet(
            f"""
            QLabel#popoverStatus {{ color: {t["title"]}; font-family: {ui_sans_css}; font-size: 12px; font-weight: 700; background: transparent; }}
            QLabel#popoverMuted {{ color: {t["muted"]}; font-family: {ui_sans_css}; font-size: 11px; background: transparent; }}
            QLabel#popoverCustom {{ color: {t["link_fg"]}; font-family: {ui_sans_css}; font-size: 11px; background: transparent; }}
            QLabel#popoverPct {{ color: {t["muted"]}; font-family: {tabular_css}; font-size: 11px; background: transparent; }}
            QPushButton#popoverMute {{
                background: {t["chip_bg"]}; color: {t["chip_fg"]}; border: 1px solid {t["chip_border"]};
                border-radius: 7px; padding: 1px 8px; font-family: {ui_sans_css}; font-size: 11px; font-weight: 600;
            }}
            QPushButton#popoverMute:hover {{ background: {t["chip_hover"]}; }}
            QPushButton#popoverMute[active="true"] {{
                background: {t["active_bg"]}; color: {t["active_fg"]}; border-color: {t["active_border"]};
            }}
            QPushButton#popoverPreset {{
                background: {t["chip_bg"]}; color: {t["chip_fg"]}; border: 1px solid {t["chip_border"]};
                border-radius: 8px; padding: 2px 4px; font-family: {ui_sans_css}; font-size: 11px;
            }}
            QPushButton#popoverPreset:hover {{ background: {t["chip_hover"]}; }}
            QPushButton#popoverPreset[active="true"] {{
                background: {t["active_bg"]}; color: {t["active_fg"]}; border-color: {t["active_border"]}; font-weight: 600;
            }}
            QPushButton#popoverLink {{
                background: transparent; color: {t["link_fg"]}; border: 0; border-radius: 7px;
                padding: 2px 10px; font-family: {ui_sans_css}; font-size: 11px; font-weight: 600;
            }}
            QPushButton#popoverLink:hover {{ background: {t["link_hover"]}; }}
            QSlider:horizontal {{ min-height: 18px; }}
            QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {t["groove"]}; }}
            QSlider::sub-page:horizontal {{ height: 4px; border-radius: 2px; background: {t["fill"]}; }}
            QSlider::handle:horizontal {{
                width: 13px; height: 13px; margin: -5px 0; border-radius: 7px;
                background: #ffffff; border: 2px solid {t["fill"]};
            }}
            """
        )
        self.volume_label.setFont(tabular_num_font(11))
        self.update()

    def set_theme(self, skin_key: str) -> None:
        target = _resolve_theme_key(skin_key)
        if target != self.theme_key:
            self._apply_theme(target)

    def _match_preset_index(self, mode: str, mix: dict[str, int]) -> int:
        if mode != "mixer":
            return -1
        for idx, preset in enumerate(self._presets[:3]):
            if normalize_ambient_mix(preset.get("mix")) == mix:
                return idx
        return -1

    def _repolish(self, widget: QWidget) -> None:
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)

    def _refresh_preset_buttons(self) -> None:
        presets = self._presets[:3]
        for idx, btn in enumerate(self.preset_buttons):
            if idx < len(presets):
                name = str(presets[idx].get("name") or f"配方 {idx + 1}")
                btn.setText(name)
                btn.setToolTip(f"立即切换到多轨配方：{name}")
                btn.setProperty("active", idx == self._active_preset_index)
                btn.show()
                self._repolish(btn)
            else:
                btn.hide()

    def sync_state(
        self,
        mode: str,
        volume: int,
        mix: dict | None = None,
        presets: list[dict] | None = None,
        *,
        theme_key: str | None = None,
        custom_tracks: list | None = None,
    ) -> None:
        """外部静默同步当前模式、音量、3 套配方与激活的自定义本地音轨，绝不触发回环信号。"""
        if theme_key is not None:
            self.set_theme(theme_key)
        self._mode = str(mode or "off")
        self._volume = max(0, min(100, int(volume)))
        if mix is not None:
            self._mix = normalize_ambient_mix(mix)
        if presets is not None:
            self._presets = normalize_ambient_presets(presets)
        self._active_preset_index = self._match_preset_index(self._mode, self._mix)

        active_custom: list[tuple[str, int]] = []
        if custom_tracks is not None:
            for item in custom_tracks:
                if isinstance(item, dict):
                    name = str(item.get("name") or "").strip()
                    pct = max(0, min(100, int(item.get("volume", 0))))
                elif isinstance(item, (tuple, list)) and len(item) >= 2:
                    name = str(item[0] or "").strip()
                    pct = max(0, min(100, int(item[1])))
                else:
                    continue
                if name and pct > 0:
                    active_custom.append((name, pct))
            self._custom_tracks = active_custom
        else:
            active_custom = list(self._custom_tracks)

        is_on = self._mode != "off" and self._volume > 0
        if is_on and self._mode == "mixer" and 0 <= self._active_preset_index < len(self._presets) and not active_custom:
            label = str(self._presets[self._active_preset_index].get("name") or "多轨调音台")
        elif is_on and is_custom_track_key(self._mode):
            label = active_custom[0][0] if active_custom else "自定义音轨"
        else:
            label = AMBIENT_LABELS.get(self._mode, "关闭白噪音")
        self.status_label.setText(f"白噪音 · {'静音' if not is_on else label}")
        self.mute_button.setText("静音" if is_on else "开启")
        self.mute_button.setProperty("active", is_on)
        self._repolish(self.mute_button)

        if is_on and self._mode == "mixer" and active_custom:
            raw_summary = "自选 · " + " / ".join(f"{name} {pct}%" for name, pct in active_custom[:2])
            if len(active_custom) > 2:
                raw_summary += f" +{len(active_custom) - 2}"
            elided = self.custom_tracks_label.fontMetrics().elidedText(raw_summary, Qt.TextElideMode.ElideRight, 202)
            self.custom_tracks_label.setText(elided)
            self.custom_tracks_label.setToolTip(" · ".join(f"{name} {pct}%" for name, pct in active_custom))
            self.custom_tracks_label.show()
        else:
            self.custom_tracks_label.clear()
            self.custom_tracks_label.setToolTip("")
            self.custom_tracks_label.hide()

        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(self._volume)
        self.volume_slider.blockSignals(False)
        self.volume_label.setText(f"{self._volume}%")
        self._refresh_preset_buttons()
        self.adjustSize()

    def _on_preset_clicked(self, index: int) -> None:
        if not (0 <= index < len(self._presets)):
            return
        mix = normalize_ambient_mix(self._presets[index].get("mix"))
        self._mode = "mixer"
        self._mix = dict(mix)
        self._active_preset_index = index
        self._refresh_preset_buttons()
        self.preset_selected.emit(index, mix)

    def _on_volume_slider_changed(self, value: int) -> None:
        vol = max(0, min(100, int(value)))
        self._volume = vol
        self.volume_label.setText(f"{vol}%")
        self.volume_changed.emit(vol)

    def _on_open_mixer_clicked(self) -> None:
        self.hide()
        self.open_mixer_requested.emit()

    def position_near(self, anchor_widget: QWidget | None) -> QPoint:
        """智能贴靠锚点控件上方居中；顶边越屏时自动翻折至下方并严防越出可用工作区。"""
        self._anchor_widget = anchor_widget
        self.adjustSize()
        w, h = max(1, self.width()), max(1, self.height())
        if anchor_widget is not None:
            top_left = anchor_widget.mapToGlobal(QPoint(0, 0))
            anchor_rect = QRect(top_left, anchor_widget.size())
            screen = (
                QGuiApplication.screenAt(anchor_rect.center())
                or anchor_widget.screen()
                or QGuiApplication.primaryScreen()
            )
        else:
            anchor_rect = QRect(200, 200, 40, 24)
            screen = QGuiApplication.primaryScreen()

        if screen is not None:
            area = screen.availableGeometry().adjusted(6, 6, -6, -6)
        else:
            area = QRect(0, 0, 1920, 1080)

        x = anchor_rect.center().x() - w // 2
        y_above = anchor_rect.top() - h - 6
        y_below = anchor_rect.bottom() + 6
        y = y_above if y_above >= area.top() else y_below

        x = max(area.left(), min(x, area.right() - w + 1))
        y = max(area.top(), min(y, area.bottom() - h + 1))
        target = QPoint(x, y)
        self.move(target)
        return target

    def present_near(self, anchor_widget: QWidget | None) -> None:
        self.position_near(anchor_widget)
        self.show()
        self.raise_()

    def _install_app_filter(self) -> None:
        app = QApplication.instance()
        if app is not None and not self._app_filter_installed:
            app.installEventFilter(self)
            self._app_filter_installed = True

    def _remove_app_filter(self) -> None:
        app = QApplication.instance()
        if app is not None and self._app_filter_installed:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass
            self._app_filter_installed = False

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._install_app_filter()

    def hideEvent(self, event) -> None:
        self._remove_app_filter()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._remove_app_filter()
        super().closeEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if not self.isVisible():
            return False
        etype = event.type()
        if etype == QEvent.Type.ApplicationDeactivate:
            self.hide()
            return False
        if etype == QEvent.Type.MouseButtonPress:
            if isinstance(event, QMouseEvent):
                gpos = event.globalPosition().toPoint()
            else:
                gpos_fn = getattr(event, "globalPosition", None)
                if callable(gpos_fn):
                    raw_pos = gpos_fn()
                    to_point_fn = getattr(raw_pos, "toPoint", None)
                    gpos = to_point_fn() if callable(to_point_fn) else raw_pos
                elif hasattr(event, "globalPos"):
                    gpos = event.globalPos()
                else:
                    return False
                if not isinstance(gpos, QPoint):
                    return False
            if self.frameGeometry().contains(gpos):
                return False
            anchor = self._anchor_widget
            if anchor is not None and anchor.isVisible():
                anchor_rect = QRect(anchor.mapToGlobal(QPoint(0, 0)), anchor.size())
                if anchor_rect.contains(gpos):
                    return False
            self.hide()
        return False

    def paintEvent(self, _event) -> None:
        t = _THEMES[self.theme_key]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(3.0, 2.0, self.width() - 6.0, self.height() - 6.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(*t["shadow_soft"]))
        p.drawRoundedRect(frame.adjusted(-1.0, 0.5, 1.0, 3.0), 15, 15)
        p.setBrush(QColor(*t["shadow"]))
        p.drawRoundedRect(frame.translated(0, 2.0), 14, 14)
        surface = QLinearGradient(frame.left(), frame.top(), frame.right(), frame.bottom())
        surface.setColorAt(0, QColor(*t["bg_top"]))
        surface.setColorAt(1, QColor(*t["bg_bottom"]))
        p.setBrush(surface)
        p.setPen(QPen(QColor(t["border"]), 1.0))
        p.drawRoundedRect(frame, 14, 14)
        p.end()

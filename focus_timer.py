"""A user-started Pomodoro clock and its local control window."""
import math
import time

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLayout,
                               QLineEdit, QProgressBar, QPushButton, QSizePolicy, QSlider, QSpinBox, QVBoxLayout, QWidget)

from ambient_sound import (
    AMBIENT_LABELS,
    AMBIENT_TRACKS,
    TRACK_LABELS,
    is_custom_track_key,
    normalize_ambient_mix,
    normalize_ambient_presets,
)
from miku_audio.custom_ambient import MAX_CUSTOM_AMBIENT_TRACKS
from miku_core.runtime_log import log_exception_throttled
from focus_todo import FocusTodoSection
from miku_fonts import tabular_num_css_font_stack, tabular_num_font, ui_sans_css_font_stack
from settings_widgets import ensure_ui_icons_registered, install_no_wheel_guard


PHASE_NAMES = {"focus": "专注", "short_break": "短休息", "long_break": "长休息"}


class _AmbientVolumeSpinBox(QSpinBox):
    """专注弹窗白噪音音量微调器（0%–100%）：基于字体度量自适配宽度，杜绝 150% HiDPI 下 100% 截断。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ambientVolumeSpin")
        self.setRange(0, 100)
        self.setSuffix("%")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def _compute_preferred_width(self) -> int:
        fm_self = QFontMetrics(self.font())
        le = self.lineEdit()
        fm_edit = QFontMetrics(le.font()) if le is not None else fm_self
        max_text_px = max(fm_self.horizontalAdvance("100%"), fm_edit.horizontalAdvance("100%"))
        # 配合 QSpinBox#ambientVolumeSpin 的 padding: 4px 4px 4px 7px（按钮已由 Qt 独立扣除 22px，
        # 非文本净开销 35px），预留 >= 9px 文本余量并保持 FocusDialog 紧凑布局（默认 80px <= 82px）
        return max(80, max_text_px + 44)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        return QSize(self._compute_preferred_width(), base.height())

    def minimumSizeHint(self) -> QSize:
        base = super().minimumSizeHint()
        return QSize(self._compute_preferred_width(), base.height())

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Polish):
            self.updateGeometry()


class Pomodoro(QObject):
    changed = Signal()
    elapsed = Signal(str)
    configured = Signal(int, int, int)
    focus_completed = Signal(int, str)

    def __init__(self, parent=None, *, clock=time.monotonic):
        super().__init__(parent)
        self.clock = clock
        self.focus_minutes, self.short_break_minutes, self.long_break_minutes = 25, 5, 15
        self.task_label = ""
        self.phase = "idle"
        self.completed_focus = 0
        self.waiting = False
        self._deadline = None
        self._remaining = 0.
        self._last_second = 0

    @property
    def running(self):
        return self._deadline is not None

    @property
    def paused(self):
        return self.phase != "idle" and not self.running and not self.waiting

    @property
    def remaining_seconds(self):
        if self.phase == "idle":
            return self.focus_minutes * 60
        remaining = self._deadline - self.clock() if self.running else self._remaining
        return max(0, math.ceil(remaining))

    @property
    def round_number(self):
        if self.phase == "focus" and not self.waiting:
            return self.completed_focus + 1
        return max(1, self.completed_focus)

    @property
    def next_phase(self):
        if self.phase == "focus":
            if self.waiting and self.completed_focus % 4 == 0:
                return "long_break"
            return "short_break"
        return "focus"

    def configure(self, *, focus_minutes, short_break_minutes, long_break_minutes, task_label=None):
        values = focus_minutes, short_break_minutes, long_break_minutes
        if self.phase != "idle":
            return False
        if any(type(value) is not int or not 1 <= value <= 240 for value in values):
            raise ValueError("每段时长须为 1 至 240 分钟的整数")
        self.focus_minutes, self.short_break_minutes, self.long_break_minutes = values
        if task_label is not None:
            self.task_label = " ".join(str(task_label).split())[:40]
        self.configured.emit(*values)
        self.changed.emit()
        return True

    def _begin(self, phase):
        self.phase = phase
        self.waiting = False
        self._remaining = getattr(self, phase + "_minutes") * 60.
        self._last_second = int(self._remaining)
        self._deadline = self.clock() + self._remaining
        self.changed.emit()

    def start(self, *, focus_minutes=None, task_label=None):
        if self.phase != "idle" and not self.waiting:
            return False
        if focus_minutes is not None:
            if self.next_phase != "focus":
                return False
            if type(focus_minutes) is not int or not 1 <= focus_minutes <= 240:
                raise ValueError("专注时长须为 1 至 240 分钟的整数")
            self.focus_minutes = focus_minutes
            self.configured.emit(self.focus_minutes, self.short_break_minutes, self.long_break_minutes)
        if task_label is not None and self.next_phase == "focus":
            self.task_label = " ".join(str(task_label).split())[:40]
        self._begin(self.next_phase)
        return True

    def pause(self):
        self.tick()
        if not self.running:
            return False
        self._remaining = max(0., self._deadline - self.clock())
        self._deadline = None
        self.changed.emit()
        return True

    def resume(self):
        if not self.paused:
            return False
        self._deadline = self.clock() + self._remaining
        self.changed.emit()
        return True

    def skip(self):
        if self.phase == "idle" or self.waiting:
            return False
        self.tick()
        if self.waiting:
            # The deadline and click can arrive before the same Qt redraw.
            return False
        if self.phase == "focus":
            self._begin("short_break")
        else:
            self._finish(notify=False)
        return True

    def stop(self):
        if self.phase == "idle":
            return False
        self.phase, self.waiting, self.completed_focus = "idle", False, 0
        self._deadline, self._remaining = None, 0.
        self.changed.emit()
        return True

    def _finish(self, *, notify):
        finished = self.phase
        self._deadline, self._remaining, self.waiting = None, 0., True
        if finished == "focus":
            self.completed_focus += 1
        self.changed.emit()
        if notify:
            if finished == "focus":
                self.focus_completed.emit(self.focus_minutes, self.task_label)
            self.elapsed.emit(finished)

    def tick(self):
        if not self.running:
            return
        seconds = self.remaining_seconds
        if seconds == 0:
            self._finish(notify=True)
        elif seconds != self._last_second:
            self._last_second = seconds
            self.changed.emit()


class FocusDialog(QDialog):
    ambient_changed = Signal(str, int)
    ambient_mix_changed = Signal(dict)
    ambient_presets_changed = Signal(list)
    custom_ambient_changed = Signal()
    todo_completed = Signal(str)

    def __init__(
        self,
        timer,
        parent=None,
        *,
        ambient_mode="off",
        ambient_volume=35,
        ambient_mix=None,
        ambient_presets=None,
        todo_store=None,
        day_provider=None,
        today_agenda=None,
        custom_ambient_manager=None,
    ):
        super().__init__(parent, Qt.Tool | Qt.WindowCloseButtonHint)
        ensure_ui_icons_registered()
        self.timer = timer
        self.setWindowTitle("Miku · 专注计时")
        self.setObjectName("focusClock")
        ui_sans_css = ui_sans_css_font_stack()
        tabular_css = tabular_num_css_font_stack()
        self.setStyleSheet(f"""
            QDialog#focusClock {{ background: #f5faf7; color: #24443f; font-family: {ui_sans_css}; font-size: 13px; }}
            QFrame#clockCard {{ background: #ffffff; border: 1px solid #d5e6dd; border-radius: 14px; }}
            QLabel#focusPhase {{ background: #eaf5ef; color: #2a6355; border: 1px solid #cde3d8;
                                border-radius: 10px; padding: 3px 11px; font-size: 13px; font-weight: 600; }}
            QLabel#focusTime {{ color: #224c42; font-family: {tabular_css}; font-size: 44px; font-weight: 600;
                               background: transparent; }}
            QLabel#focusCount {{ color: #5b786e; background: transparent; }}
            QLabel#focusTask {{ background: #ecf6f1; color: #2a5f51; border: 1px solid #cfe0d8;
                               border-radius: 9px; padding: 6px 11px; font-size: 12px; }}
            QSpinBox, QComboBox, QLineEdit {{ background: #ffffff; border: 1px solid #cfe0d8;
                       border-radius: 8px; padding: 5px 8px; min-width: 96px; color: #24443f; }}
            QSpinBox:focus, QComboBox:focus, QLineEdit:focus {{ border: 1px solid #589f8b; }}
            QComboBox {{ padding-right: 26px; }}
            QComboBox::drop-down {{ subcontrol-origin: border; subcontrol-position: top right;
                                   width: 22px; margin: 1px 1px 1px 0px; border: 0; border-left: 1px solid #d7e6de;
                                   border-top-right-radius: 7px; border-bottom-right-radius: 7px;
                                   background: #edf6f1; }}
            QComboBox::drop-down:hover {{ background: #dff0e7; }}
            QComboBox::down-arrow {{ image: url(:/miku_ui/chevron_down.png); width: 10px; height: 10px; }}
            QComboBox::down-arrow:disabled {{ image: url(:/miku_ui/chevron_down_disabled.png); }}
            QComboBox QAbstractItemView {{ background: #ffffff; border: 1px solid #cfe0d8;
                                          border-radius: 8px; selection-background-color: #dff0e8;
                                          selection-color: #1f4d43; outline: 0; padding: 3px; }}
            QSpinBox {{ padding-right: 24px; }}
            QSpinBox#ambientVolumeSpin {{ min-width: 0px; padding: 4px 4px 4px 7px; }}
            QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 20px;
                                                         border: 0; border-left: 1px solid #d7e6de;
                                                         background: #edf6f1; }}
            QSpinBox::up-button {{ subcontrol-position: top right; margin: 1px 1px 0px 0px;
                                  border-top-right-radius: 7px; border-bottom: 1px solid #dceae2; }}
            QSpinBox::down-button {{ subcontrol-position: bottom right; margin: 0px 1px 1px 0px;
                                    border-bottom-right-radius: 7px; }}
            QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: #dff0e7; }}
            QSpinBox::up-arrow {{ image: url(:/miku_ui/chevron_up.png); width: 9px; height: 9px; }}
            QSpinBox::down-arrow {{ image: url(:/miku_ui/chevron_down.png); width: 9px; height: 9px; }}
            QSpinBox::up-arrow:disabled {{ image: url(:/miku_ui/chevron_up_disabled.png); }}
            QSpinBox::down-arrow:disabled {{ image: url(:/miku_ui/chevron_down_disabled.png); }}
            QSlider::groove:horizontal {{ height: 5px; border-radius: 2px; background: #dcebe3; }}
            QSlider::sub-page:horizontal {{ height: 5px; border-radius: 2px; background: #397e6e; }}
            QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0;
                                         border-radius: 7px; background: #ffffff; border: 2px solid #397e6e; }}
            QSlider::handle:horizontal:hover {{ background: #eef8f3; border-color: #2b685b; }}
            QPushButton {{ background: #e6f1ea; color: #285649; border: 0;
                          border-radius: 8px; padding: 8px 13px; }}
            QPushButton:hover {{ background: #d7e9dd; }}
            QPushButton#focusPrimary {{ background: #397e6e; color: #ffffff; font-weight: 600; }}
            QPushButton#focusPrimary:hover {{ background: #2b685b; }}
            QFrame#mixerCard {{ background: #ffffff; border: 1px solid #d5e6dd; border-radius: 10px; }}
            QPushButton#mixerToggle {{ background: #eaf5ef; color: #2a6355; border: 1px solid #cde3d8;
                                      border-radius: 8px; padding: 5px 8px; font-size: 11px; }}
            QPushButton#mixerToggle:hover {{ background: #dff0e7; }}
            QPushButton#mixerPreset {{ background: #edf6f1; color: #285649; border: 1px solid #cfe0d8;
                                      border-radius: 9px; padding: 3px 7px; font-size: 11px; }}
            QPushButton#mixerPreset:hover {{ background: #dff0e7; }}
            QPushButton#mixerPreset[active="true"] {{ background: #397e6e; color: #ffffff;
                                                     border-color: #397e6e; font-weight: 600; }}
            QPushButton#mixerSave {{ background: #e6f1ea; color: #285649; border: 1px solid #cfe0d8;
                                    border-radius: 8px; padding: 3px 7px; font-size: 11px; }}
            QPushButton#mixerSave:hover {{ background: #d7e9dd; }}
            QLabel#mixerTrack {{ color: #365a50; font-size: 11px; background: transparent; }}
            QLabel#mixerPct {{ color: #5b786e; font-family: {tabular_css}; font-size: 11px; background: transparent; }}
            QLabel#mixerHint {{ color: #4b7a6c; font-size: 11px; background: transparent; }}
            QFrame#focusAgendaCard {{ background: #f8fcf9; border: 1px solid #d5e6dd; border-radius: 10px; }}
            QLabel#focusAgendaTitle {{ color: #2b6354; font-size: 11px; font-weight: 600; background: transparent; }}
            QLabel#focusAgendaText {{ color: #365a50; font-size: 11px; background: transparent; }}
            QPushButton#focusAgendaAddBtn {{ background: #e8f4ee; color: #26594c; border: 1px solid #cde2d7;
                                            border-radius: 7px; padding: 2px 7px; font-size: 11px; font-weight: 600; }}
            QPushButton#focusAgendaAddBtn:hover {{ background: #d8ece2; }}
            QPushButton#mixerImportBtn {{ background: #edf6f1; color: #285649; border: 1px solid #cfe0d8;
                                          border-radius: 7px; padding: 2px 8px; font-size: 11px; }}
            QPushButton#mixerImportBtn:hover {{ background: #dff0e7; }}
            QPushButton#mixerImportBtn:disabled {{ background: #edf3ef; color: #9bb0a7; border-color: #dde8e2; }}
            QPushButton#mixerRemoveBtn {{ background: transparent; color: #8da59c; border: 0;
                                          border-radius: 6px; padding: 0px; font-size: 12px; font-weight: 600; }}
            QPushButton#mixerRemoveBtn:hover {{ background: #fdf1ef; color: #b45345; }}
            QProgressBar {{ border: none; border-radius: 3px; background: #e2efe8; }}
            QProgressBar::chunk {{ border-radius: 3px; background: #397e6e; }}
        """)
        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QLayout.SetFixedSize)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(9)

        # 顶部白卡倒计时与阶段胶囊
        self.clock_card = QFrame(self)
        self.clock_card.setObjectName("clockCard")
        card_layout = QVBoxLayout(self.clock_card)
        card_layout.setContentsMargins(14, 10, 14, 11)
        card_layout.setSpacing(6)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.phase_label = QLabel("专注计时")
        self.phase_label.setObjectName("focusPhase")
        self.count_label = QLabel()
        self.count_label.setObjectName("focusCount")
        header.addWidget(self.phase_label)
        header.addStretch(1)
        header.addWidget(self.count_label)
        card_layout.addLayout(header)
        self.time_label = QLabel()
        self.time_label.setObjectName("focusTime")
        self.time_label.setFont(tabular_num_font(44, weight=QFont.DemiBold))
        self.time_label.setAlignment(Qt.AlignCenter)
        self.time_label.setMinimumWidth(296)
        card_layout.addWidget(self.time_label)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        card_layout.addWidget(self.progress)
        outer.addWidget(self.clock_card)

        self.active_task_label = QLabel()
        self.active_task_label.setObjectName("focusTask")
        self.active_task_label.setTextFormat(Qt.PlainText)
        self.active_task_label.setWordWrap(True)
        self.active_task_label.setAccessibleName("当前专注目标")
        self.active_task_label.hide()
        outer.addWidget(self.active_task_label)

        # 今日专注小目标卡片（支持持久化存储或无存储时的内存预览模式）
        self.todo_section = FocusTodoSection(
            self,
            todo_store=todo_store,
            day_provider=day_provider,
        )
        self.todo_section.todo_completed.connect(self._on_todo_completed)
        outer.addWidget(self.todo_section)

        # 今日到期日程轻量胶囊区（无日程时自动隐藏 0 占高，最多展示 2 条并支持一键加入今日小目标）
        self.today_agenda_card = QFrame(self)
        self.today_agenda_card.setObjectName("focusAgendaCard")
        agenda_layout = QVBoxLayout(self.today_agenda_card)
        agenda_layout.setContentsMargins(10, 6, 10, 6)
        agenda_layout.setSpacing(4)
        self.today_agenda_title = QLabel("今日日程")
        self.today_agenda_title.setObjectName("focusAgendaTitle")
        agenda_layout.addWidget(self.today_agenda_title)
        self._today_agenda_rows_layout = QVBoxLayout()
        self._today_agenda_rows_layout.setContentsMargins(0, 0, 0, 0)
        self._today_agenda_rows_layout.setSpacing(3)
        agenda_layout.addLayout(self._today_agenda_rows_layout)
        self.today_agenda_buttons: list[QPushButton] = []
        self._today_agenda_items: list[dict] = []
        self.today_agenda_card.hide()
        outer.addWidget(self.today_agenda_card)
        self.set_today_agenda(today_agenda)

        label_width = 90
        self.settings = QWidget()
        self.fields = QFormLayout(self.settings)
        self.fields.setContentsMargins(0, 1, 0, 2)
        self.fields.setHorizontalSpacing(10)
        self.fields.setVerticalSpacing(6)
        self.fields.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.fields.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        self.task_input = QLineEdit(timer.task_label)
        self.task_input.setMaxLength(40)
        self.task_input.setPlaceholderText("可选，例如：看论文 / 写代码")
        self.task_input.setAccessibleName("专注目标")
        self._add_aligned_row(self.fields, "专注目标", self.task_input, label_width)
        self.focus_minutes = self._minutes(self.fields, "本轮专注", timer.focus_minutes, label_width)
        self.short_break_minutes = self._minutes(self.fields, "短休息", timer.short_break_minutes, label_width)
        self.long_break_minutes = self._minutes(self.fields, "每四轮长休息", timer.long_break_minutes, label_width)
        self.focus_minutes.valueChanged.connect(self.refresh)
        outer.addWidget(self.settings)

        # 白噪音控制区在专注进行中也可随时切换和调音量，并与上方表单左缘严格对齐。
        init_volume = max(0, min(100, int(ambient_volume)))
        self._ambient_mix = normalize_ambient_mix(ambient_mix)
        self._ambient_presets = normalize_ambient_presets(ambient_presets)
        self._active_preset_index = self._match_preset_index(self._ambient_mix)
        self._target_preset_index = self._active_preset_index if self._active_preset_index >= 0 else 0
        self.ambient_form = QFormLayout()
        self.ambient_form.setContentsMargins(0, 0, 0, 0)
        self.ambient_form.setHorizontalSpacing(10)
        self.ambient_form.setVerticalSpacing(6)
        self.ambient_form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.ambient_form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        self.ambient_combo = QComboBox()
        self.ambient_combo.setAccessibleName("专注白噪音")
        for key, label in AMBIENT_LABELS.items():
            self.ambient_combo.addItem(label, key)
        idx = self.ambient_combo.findData(ambient_mode)
        self.ambient_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.ambient_combo.currentIndexChanged.connect(self._on_ambient_combo_changed)
        self.mixer_toggle_button = QPushButton("调音台 ▼")
        self.mixer_toggle_button.setObjectName("mixerToggle")
        self.mixer_toggle_button.setToolTip("展开或收起多轨白噪音调音台与配方")
        self.mixer_toggle_button.clicked.connect(self._toggle_mixer_card)
        ambient_mode_row = QHBoxLayout()
        ambient_mode_row.setContentsMargins(0, 0, 0, 0)
        ambient_mode_row.setSpacing(6)
        ambient_mode_row.addWidget(self.ambient_combo, 1)
        ambient_mode_row.addWidget(self.mixer_toggle_button)
        self._add_aligned_row(self.ambient_form, "白噪音", ambient_mode_row, label_width)

        volume_row = QHBoxLayout()
        volume_row.setContentsMargins(0, 0, 0, 0)
        volume_row.setSpacing(10)
        self.ambient_volume_slider = QSlider(Qt.Horizontal)
        self.ambient_volume_slider.setRange(0, 100)
        self.ambient_volume_slider.setValue(init_volume)
        self.ambient_volume_slider.setAccessibleName("白噪音音量滑块")
        self.ambient_volume = _AmbientVolumeSpinBox(self)
        self.ambient_volume.setValue(init_volume)
        self.ambient_volume.setAccessibleName("白噪音音量")
        self.ambient_volume_slider.valueChanged.connect(self._on_ambient_slider_changed)
        self.ambient_volume.valueChanged.connect(self._on_ambient_spin_changed)
        volume_row.addWidget(self.ambient_volume_slider, 1)
        volume_row.addWidget(self.ambient_volume)
        self._add_aligned_row(self.ambient_form, "白噪音音量", volume_row, label_width)
        outer.addLayout(self.ambient_form)

        # 紧凑可折叠多轨调音台白卡（仅在 mixer 模式或手动展开时显示，不增大固定窗口高度）
        self.mixer_card = QFrame(self)
        self.mixer_card.setObjectName("mixerCard")
        mixer_layout = QVBoxLayout(self.mixer_card)
        mixer_layout.setContentsMargins(10, 8, 10, 8)
        mixer_layout.setSpacing(5)

        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(5)
        self.preset_buttons: list[QPushButton] = []
        for p_idx in range(min(3, len(self._ambient_presets))):
            preset = self._ambient_presets[p_idx]
            btn = QPushButton(preset["name"])
            btn.setObjectName("mixerPreset")
            btn.setToolTip(self._format_preset_tooltip(preset))
            btn.clicked.connect(lambda _checked=False, i=p_idx: self._apply_preset(i))
            self.preset_buttons.append(btn)
            preset_row.addWidget(btn, 1)
        self.save_preset_button = QPushButton("存为当前配方")
        self.save_preset_button.setObjectName("mixerSave")
        self.save_preset_button.setToolTip("将当前 5 轨混音占比保存到当前选中的配方")
        self.save_preset_button.clicked.connect(self._save_current_preset)
        preset_row.addWidget(self.save_preset_button)
        mixer_layout.addLayout(preset_row)

        self.mixer_sliders: dict[str, QSlider] = {}
        self.mixer_value_labels: dict[str, QLabel] = {}
        for kind in AMBIENT_TRACKS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            lbl = QLabel(TRACK_LABELS[kind])
            lbl.setObjectName("mixerTrack")
            lbl.setFixedWidth(54)
            slider = QSlider(Qt.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(int(self._ambient_mix[kind]))
            slider.setAccessibleName(f"{TRACK_LABELS[kind]}轨道音量")
            pct_lbl = QLabel(f"{int(self._ambient_mix[kind])}%")
            pct_lbl.setObjectName("mixerPct")
            pct_lbl.setFont(tabular_num_font(11))
            pct_lbl.setFixedWidth(38)
            pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            slider.valueChanged.connect(lambda val, k=kind: self._on_track_slider_changed(k, val))
            self.mixer_sliders[kind] = slider
            self.mixer_value_labels[kind] = pct_lbl
            row.addWidget(lbl)
            row.addWidget(slider, 1)
            row.addWidget(pct_lbl)
            mixer_layout.addLayout(row)

        self._custom_ambient_manager = custom_ambient_manager
        self._custom_mix: dict[str, int] = {}
        if isinstance(ambient_mix, dict):
            for ck, cv in ambient_mix.items():
                if is_custom_track_key(ck):
                    try:
                        self._custom_mix[ck] = max(0, min(100, int(round(float(cv)))))
                    except (TypeError, ValueError):
                        pass
        self.custom_mixer_sliders: dict[str, QSlider] = {}
        self.custom_mixer_value_labels: dict[str, QLabel] = {}
        self.custom_mixer_remove_buttons: dict[str, QPushButton] = {}

        custom_header = QHBoxLayout()
        custom_header.setContentsMargins(0, 3, 0, 0)
        custom_header.setSpacing(6)
        self.custom_tracks_caption = QLabel(f"自定义本地音轨 (0/{MAX_CUSTOM_AMBIENT_TRACKS})")
        self.custom_tracks_caption.setObjectName("mixerTrack")
        self.import_custom_ambient_button = QPushButton("+ 导入本地音频")
        self.import_custom_ambient_button.setObjectName("mixerImportBtn")
        self.import_custom_ambient_button.setAutoDefault(False)
        self.import_custom_ambient_button.setToolTip("导入本地音频（wav/mp3/flac/m4a/ogg，≤30MB，最多 4 轨）")
        self.import_custom_ambient_button.clicked.connect(self._on_import_custom_ambient_clicked)
        custom_header.addWidget(self.custom_tracks_caption, 1)
        custom_header.addWidget(self.import_custom_ambient_button)
        mixer_layout.addLayout(custom_header)

        self.custom_tracks_container = QWidget(self.mixer_card)
        self.custom_tracks_container.setStyleSheet("background: transparent;")
        self._custom_tracks_layout = QVBoxLayout(self.custom_tracks_container)
        self._custom_tracks_layout.setContentsMargins(0, 0, 0, 0)
        self._custom_tracks_layout.setSpacing(4)
        self.custom_tracks_container.hide()
        mixer_layout.addWidget(self.custom_tracks_container)

        self.mixer_hint = QLabel("")
        self.mixer_hint.setObjectName("mixerHint")
        self.mixer_hint.setWordWrap(True)
        self.mixer_hint.hide()
        mixer_layout.addWidget(self.mixer_hint)
        outer.addWidget(self.mixer_card)
        self._refresh_custom_ambient_rows()
        self._refresh_preset_buttons()
        self.set_mixer_expanded(self.ambient_combo.currentData() == "mixer")

        controls = QHBoxLayout()
        self.primary = QPushButton()
        self.primary.setObjectName("focusPrimary")
        self.primary.setDefault(True)
        self.primary.clicked.connect(self.primary_action)
        self.skip_button = QPushButton()
        self.skip_button.clicked.connect(timer.skip)
        self.stop_button = QPushButton("结束")
        self.stop_button.clicked.connect(timer.stop)
        for button in (self.primary, self.skip_button, self.stop_button):
            controls.addWidget(button)
        outer.addLayout(controls)
        self.timer.changed.connect(self.refresh)
        self.refresh()
        install_no_wheel_guard(self)

    def set_today_agenda(self, items) -> None:
        """以极轻量单行纸笺胶囊展示今日到期日程（最多 2 条）并支持一键转为今日小目标；无日程时自动隐藏 0 占高。"""
        normalized: list[dict] = []
        for entry in (items or ()):
            if isinstance(entry, dict):
                text = " ".join(str(entry.get("text") or "").split()).strip()
                time_str = str(entry.get("time") or "").strip()
            elif isinstance(entry, str):
                text = " ".join(entry.split()).strip()
                time_str = ""
            else:
                text = " ".join(str(getattr(entry, "text", "") or "").split()).strip()
                when_obj = getattr(entry, "when", None)
                time_str = when_obj.strftime("%H:%M") if hasattr(when_obj, "strftime") else ""
            if not text:
                continue
            normalized.append({"time": time_str, "text": text})
            if len(normalized) >= 2:
                break

        self._today_agenda_items = normalized
        self.today_agenda_buttons.clear()
        while self._today_agenda_rows_layout.count():
            child = self._today_agenda_rows_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        if not normalized:
            self.today_agenda_card.hide()
            self.adjustSize()
            return

        for item in normalized:
            row_w = QWidget(self.today_agenda_card)
            row_w.setStyleSheet("background: transparent;")
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(6)
            display = f"{item['time']} · {item['text']}" if item["time"] else item["text"]
            lbl = QLabel(row_w)
            lbl.setObjectName("focusAgendaText")
            lbl.setTextFormat(Qt.PlainText)
            lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            lbl.setText(lbl.fontMetrics().elidedText(display, Qt.ElideRight, 198))
            lbl.setToolTip(display)
            btn = QPushButton("+ 转为小目标", row_w)
            btn.setObjectName("focusAgendaAddBtn")
            btn.setAutoDefault(False)
            btn.setDefault(False)
            btn.setToolTip(f"把「{item['text']}」加入今日专注小目标")
            btn.clicked.connect(lambda _c=False, txt=item["text"]: self._promote_agenda_to_todo(txt))
            row_l.addWidget(lbl, 1)
            row_l.addWidget(btn)
            self._today_agenda_rows_layout.addWidget(row_w)
            self.today_agenda_buttons.append(btn)

        self.today_agenda_card.show()
        self.adjustSize()

    def _resolve_voice_owner(self):
        """解析承载 play_voice_event 的控制器宿主（兼容 controller / parent / timer.parent）。"""
        for cand in (
            getattr(self, "controller", None),
            self.parent(),
            self.timer.parent() if callable(getattr(self.timer, "parent", None)) else None,
        ):
            if cand is not None and callable(getattr(cand, "play_voice_event", None)):
                return cand
        return None

    def _on_todo_completed(self, text: str) -> None:
        """勾选完成今日专注小目标时转发信号，并触发 focus_todo_done 语音（受静音/勿扰/冷却门控）。"""
        self.todo_completed.emit(text)
        owner = self._resolve_voice_owner()
        if owner is None or getattr(owner, "closing", False):
            return
        play_ev = getattr(owner, "play_voice_event", None)
        if not callable(play_ev):
            return
        clean = " ".join(str(text or "").split()).strip()
        try:
            play_ev(
                "focus_todo_done",
                allow_in_focus=True,
                text=(f"太棒啦，{clean}搞定咯！" if clean else None),
                emotion="happy",
            )
        except TypeError:
            try:
                play_ev("focus_todo_done")
            except Exception as exc:
                log_exception_throttled("focus_timer", "todo_done_voice_fallback", exc, context="待办完成语音回退调用失败")
        except Exception as exc:
            log_exception_throttled("focus_timer", "todo_done_voice", exc, context="播放待办完成语音失败")

    def _promote_agenda_to_todo(self, text: str):
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            return None
        self.todo_section.input.setText(clean)
        created = self.todo_section.add_from_input()
        self.adjustSize()
        return created

    def set_custom_ambient_manager(self, manager) -> None:
        self._custom_ambient_manager = manager
        self._refresh_custom_ambient_rows()

    def _emit_mix_payload(self) -> dict[str, int]:
        payload = dict(self._ambient_mix)
        for ck, cv in self._custom_mix.items():
            if is_custom_track_key(ck):
                payload[ck] = int(cv)
        return payload

    def _refresh_custom_ambient_rows(self) -> None:
        self.custom_mixer_sliders.clear()
        self.custom_mixer_value_labels.clear()
        self.custom_mixer_remove_buttons.clear()
        while self._custom_tracks_layout.count():
            child = self._custom_tracks_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        mgr = self._custom_ambient_manager
        tracks = mgr.list_tracks() if (mgr is not None and callable(getattr(mgr, "list_tracks", None))) else []
        valid_keys = {item["key"] for item in tracks}
        for stale_key in list(self._custom_mix):
            if stale_key not in valid_keys:
                self._custom_mix.pop(stale_key, None)

        count = len(tracks)
        self.custom_tracks_caption.setText(f"自定义本地音轨 ({count}/{MAX_CUSTOM_AMBIENT_TRACKS})")
        can_import = mgr is not None and count < MAX_CUSTOM_AMBIENT_TRACKS
        self.import_custom_ambient_button.setEnabled(can_import)
        if mgr is None:
            self.import_custom_ambient_button.setToolTip("当前预览模式暂不支持导入本地音频")
        elif count >= MAX_CUSTOM_AMBIENT_TRACKS:
            self.import_custom_ambient_button.setToolTip(f"已达上限（最多 {MAX_CUSTOM_AMBIENT_TRACKS} 轨），请先移除后再导入")
        else:
            self.import_custom_ambient_button.setToolTip("导入本地音频（wav/mp3/flac/m4a/ogg，≤30MB，最多 4 轨）")

        for item in tracks:
            key = item["key"]
            tid = item["id"]
            name = str(item.get("name") or tid)
            val = int(self._custom_mix.get(key, item.get("volume", 0)))
            self._custom_mix[key] = max(0, min(100, val))

            row_w = QWidget(self.custom_tracks_container)
            row_w.setStyleSheet("background: transparent;")
            row = QHBoxLayout(row_w)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)

            lbl = QLabel(row_w)
            lbl.setObjectName("mixerTrack")
            lbl.setFixedWidth(54)
            lbl.setText(lbl.fontMetrics().elidedText(name, Qt.ElideRight, 54))
            lbl.setToolTip(name)

            slider = QSlider(Qt.Horizontal, row_w)
            slider.setRange(0, 100)
            slider.setValue(self._custom_mix[key])
            slider.setAccessibleName(f"{name}自定义轨道音量")
            slider.valueChanged.connect(lambda v, ck=key: self._on_custom_track_slider_changed(ck, v))

            pct_lbl = QLabel(f"{self._custom_mix[key]}%", row_w)
            pct_lbl.setObjectName("mixerPct")
            pct_lbl.setFont(tabular_num_font(11))
            pct_lbl.setFixedWidth(38)
            pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

            del_btn = QPushButton("×", row_w)
            del_btn.setObjectName("mixerRemoveBtn")
            del_btn.setFixedSize(20, 20)
            del_btn.setAutoDefault(False)
            del_btn.setToolTip(f"移除自定义音轨「{name}」")
            del_btn.clicked.connect(lambda _c=False, track_id=tid: self.remove_custom_ambient_track(track_id))

            row.addWidget(lbl)
            row.addWidget(slider, 1)
            row.addWidget(pct_lbl)
            row.addWidget(del_btn)
            self._custom_tracks_layout.addWidget(row_w)
            self.custom_mixer_sliders[key] = slider
            self.custom_mixer_value_labels[key] = pct_lbl
            self.custom_mixer_remove_buttons[key] = del_btn

        self.custom_tracks_container.setVisible(count > 0)
        install_no_wheel_guard(self.custom_tracks_container)
        self.adjustSize()

    def _on_custom_track_slider_changed(self, track_key: str, value: int) -> None:
        clamped = max(0, min(100, int(value)))
        self._custom_mix[track_key] = clamped
        if track_key in self.custom_mixer_value_labels:
            self.custom_mixer_value_labels[track_key].setText(f"{clamped}%")
        if self._custom_ambient_manager is not None and callable(
            getattr(self._custom_ambient_manager, "set_mix_weights", None)
        ):
            try:
                self._custom_ambient_manager.set_mix_weights({track_key: clamped})
            except OSError:
                pass
        self.mixer_hint.hide()
        if str(self.ambient_combo.currentData() or "off") != "mixer":
            idx = self.ambient_combo.findData("mixer")
            if idx >= 0:
                self.ambient_combo.blockSignals(True)
                self.ambient_combo.setCurrentIndex(idx)
                self.ambient_combo.blockSignals(False)
                self._emit_ambient()
        self.ambient_mix_changed.emit(self._emit_mix_payload())

    def _on_import_custom_ambient_clicked(self) -> None:
        if self._custom_ambient_manager is None:
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择本地环境音频",
            "",
            "音频文件 (*.wav *.mp3 *.flac *.m4a *.ogg)",
        )
        if not file_path:
            return
        self.import_custom_ambient_file(file_path)

    def import_custom_ambient_file(self, src_path, display_name: str | None = None) -> dict | None:
        """导入本地音频文件为无缝循环自定义白噪音轨并刷新调音台。"""
        mgr = self._custom_ambient_manager
        if mgr is None:
            return None
        try:
            entry = mgr.import_file(src_path, display_name=display_name)
        except (ValueError, OSError) as exc:
            self.mixer_hint.setText(str(exc))
            self.mixer_hint.show()
            self.adjustSize()
            return None
        self._custom_mix[entry["key"]] = int(entry.get("volume", 50))
        self._refresh_custom_ambient_rows()
        self.mixer_hint.setText(f"已导入「{entry['name']}」（{entry['duration_sec']:.1f}s 无缝循环）")
        self.mixer_hint.show()
        if str(self.ambient_combo.currentData() or "off") != "mixer":
            idx = self.ambient_combo.findData("mixer")
            if idx >= 0:
                self.ambient_combo.blockSignals(True)
                self.ambient_combo.setCurrentIndex(idx)
                self.ambient_combo.blockSignals(False)
                self._emit_ambient()
        self.adjustSize()
        self.ambient_mix_changed.emit(self._emit_mix_payload())
        self.custom_ambient_changed.emit()
        return entry

    def remove_custom_ambient_track(self, track_id: str) -> bool:
        mgr = self._custom_ambient_manager
        if mgr is None:
            return False
        removed = bool(mgr.remove_track(track_id))
        if not removed:
            return False
        self._refresh_custom_ambient_rows()
        self.mixer_hint.setText("已移除自定义音轨")
        self.mixer_hint.show()
        self.adjustSize()
        self.ambient_mix_changed.emit(self._emit_mix_payload())
        self.custom_ambient_changed.emit()
        return True

    @staticmethod
    def _format_preset_tooltip(preset: dict) -> str:
        mix = preset.get("mix") or {}
        parts = [f"{TRACK_LABELS[k]} {int(mix.get(k, 0))}%" for k in AMBIENT_TRACKS if int(mix.get(k, 0)) > 0]
        detail = " · ".join(parts) if parts else "全静音"
        return f"应用配方「{preset.get('name', '')}」：{detail}"

    def _match_preset_index(self, mix: dict) -> int:
        for i, preset in enumerate(self._ambient_presets[:3]):
            if preset.get("mix") == mix:
                return i
        return -1

    def _refresh_preset_buttons(self):
        for i, btn in enumerate(self.preset_buttons):
            if i < len(self._ambient_presets):
                preset = self._ambient_presets[i]
                btn.setText(preset["name"])
                btn.setToolTip(self._format_preset_tooltip(preset))
                btn.setProperty("active", i == self._active_preset_index)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
                btn.show()
            else:
                btn.hide()
        if hasattr(self, "save_preset_button") and self._ambient_presets:
            slot_idx = self._target_preset_index if 0 <= self._target_preset_index < min(3, len(self._ambient_presets)) else 0
            target_name = self._ambient_presets[slot_idx]["name"]
            self.save_preset_button.setToolTip(f"将当前 5 轨混音保存到配方「{target_name}」")

    def set_mixer_expanded(self, expanded: bool):
        show = bool(expanded)
        self.mixer_card.setVisible(show)
        self.mixer_toggle_button.setText("调音台 ▲" if show else "调音台 ▼")
        if not show:
            self.mixer_hint.hide()
        self.adjustSize()

    def _toggle_mixer_card(self):
        self.set_mixer_expanded(not self.mixer_card.isVisible())

    def _on_ambient_combo_changed(self, *_):
        mode = str(self.ambient_combo.currentData() or "off")
        self.set_mixer_expanded(mode == "mixer")
        self._emit_ambient()

    def _on_track_slider_changed(self, kind: str, value: int):
        clamped = max(0, min(100, int(value)))
        self._ambient_mix[kind] = clamped
        self.mixer_value_labels[kind].setText(f"{clamped}%")
        self.mixer_hint.hide()
        self._active_preset_index = self._match_preset_index(self._ambient_mix)
        self._refresh_preset_buttons()
        if str(self.ambient_combo.currentData() or "off") != "mixer":
            idx = self.ambient_combo.findData("mixer")
            if idx >= 0:
                self.ambient_combo.blockSignals(True)
                self.ambient_combo.setCurrentIndex(idx)
                self.ambient_combo.blockSignals(False)
                self._emit_ambient()
        self.ambient_mix_changed.emit(self._emit_mix_payload())

    def _apply_preset(self, index: int):
        if not (0 <= index < len(self._ambient_presets)):
            return
        preset = self._ambient_presets[index]
        self._active_preset_index = index
        self._target_preset_index = index
        self._ambient_mix = normalize_ambient_mix(preset.get("mix"))
        for kind in AMBIENT_TRACKS:
            val = int(self._ambient_mix[kind])
            slider = self.mixer_sliders[kind]
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
            self.mixer_value_labels[kind].setText(f"{val}%")
        self._refresh_preset_buttons()
        self.mixer_hint.hide()
        if str(self.ambient_combo.currentData() or "off") != "mixer":
            idx = self.ambient_combo.findData("mixer")
            if idx >= 0:
                self.ambient_combo.blockSignals(True)
                self.ambient_combo.setCurrentIndex(idx)
                self.ambient_combo.blockSignals(False)
                self._emit_ambient()
        self.ambient_mix_changed.emit(self._emit_mix_payload())

    def _save_current_preset(self):
        if not self._ambient_presets:
            return
        limit = min(3, len(self._ambient_presets))
        slot_idx = self._target_preset_index if 0 <= self._target_preset_index < limit else 0
        self._ambient_presets[slot_idx]["mix"] = dict(self._ambient_mix)
        self._active_preset_index = slot_idx
        self._target_preset_index = slot_idx
        self._refresh_preset_buttons()
        name = self._ambient_presets[slot_idx]["name"]
        self.mixer_hint.setText(f"已更新配方「{name}」")
        self.mixer_hint.show()
        self.adjustSize()
        self.ambient_presets_changed.emit(normalize_ambient_presets(self._ambient_presets))

    def set_ambient_mix(self, mix, presets=None):
        """静默同步 5 轨混音推子、自定义轨推子与可选配方列表（不触发信号回环）。"""
        self._ambient_mix = normalize_ambient_mix(mix)
        if presets is not None:
            self._ambient_presets = normalize_ambient_presets(presets)
        for kind in AMBIENT_TRACKS:
            val = int(self._ambient_mix[kind])
            slider = self.mixer_sliders[kind]
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
            self.mixer_value_labels[kind].setText(f"{val}%")
        if isinstance(mix, dict):
            for ck, slider in self.custom_mixer_sliders.items():
                if ck in mix:
                    val = max(0, min(100, int(round(float(mix[ck])))))
                    self._custom_mix[ck] = val
                    slider.blockSignals(True)
                    slider.setValue(val)
                    slider.blockSignals(False)
                    if ck in self.custom_mixer_value_labels:
                        self.custom_mixer_value_labels[ck].setText(f"{val}%")
        self._active_preset_index = self._match_preset_index(self._ambient_mix)
        if self._active_preset_index >= 0:
            self._target_preset_index = self._active_preset_index
        self._refresh_preset_buttons()

    def _on_ambient_slider_changed(self, value: int):
        if self.ambient_volume.value() != value:
            self.ambient_volume.blockSignals(True)
            self.ambient_volume.setValue(value)
            self.ambient_volume.blockSignals(False)
        self._emit_ambient()

    def _on_ambient_spin_changed(self, value: int):
        if self.ambient_volume_slider.value() != value:
            self.ambient_volume_slider.blockSignals(True)
            self.ambient_volume_slider.setValue(value)
            self.ambient_volume_slider.blockSignals(False)
        self._emit_ambient()

    def _emit_ambient(self, *_):
        self.ambient_changed.emit(str(self.ambient_combo.currentData()), int(self.ambient_volume.value()))

    def sync_ambient_controls(self, mode, volume, *, mix=None, presets=None):
        clamped = max(0, min(100, int(volume)))
        self.ambient_combo.blockSignals(True)
        self.ambient_volume.blockSignals(True)
        self.ambient_volume_slider.blockSignals(True)
        idx = self.ambient_combo.findData(mode)
        if idx >= 0:
            self.ambient_combo.setCurrentIndex(idx)
        self.ambient_volume.setValue(clamped)
        self.ambient_volume_slider.setValue(clamped)
        self.ambient_combo.blockSignals(False)
        self.ambient_volume.blockSignals(False)
        self.ambient_volume_slider.blockSignals(False)
        if mix is not None or presets is not None:
            self.set_ambient_mix(
                self._ambient_mix if mix is None else mix,
                presets=presets,
            )
        self.set_mixer_expanded(mode == "mixer")

    @staticmethod
    def _add_aligned_row(layout: QFormLayout, label: str, field, label_width: int = 90):
        lbl = QLabel(label)
        lbl.setObjectName("focusCount")
        lbl.setMinimumWidth(label_width)
        layout.addRow(lbl, field)
        return lbl

    @classmethod
    def _minutes(cls, layout, label, initial, label_width: int = 90):
        box = QSpinBox()
        box.setRange(1, 240)
        box.setValue(initial)
        box.setSuffix(" 分钟")
        box.setAccessibleName(label + "时长")
        cls._add_aligned_row(layout, label, box, label_width)
        return box

    def primary_action(self):
        timer = self.timer
        if timer.phase == "idle":
            timer.configure(focus_minutes=self.focus_minutes.value(),
                            short_break_minutes=self.short_break_minutes.value(),
                            long_break_minutes=self.long_break_minutes.value(),
                            task_label=self.task_input.text())
            timer.start()
        elif timer.waiting:
            timer.start(
                focus_minutes=self.focus_minutes.value() if timer.next_phase == "focus" else None,
                task_label=self.task_input.text() if timer.next_phase == "focus" else None,
            )
        elif timer.running:
            timer.pause()
        else:
            timer.resume()

    def refresh(self):
        timer = self.timer
        idle = timer.phase == "idle"
        choosing_focus = idle or timer.waiting and timer.next_phase == "focus"
        focus_label = "本轮专注" if idle else "下一轮专注"
        self.settings.setVisible(choosing_focus)
        current_task = (timer.task_label or "").strip()
        show_active_task = (not choosing_focus) and bool(current_task)
        self.active_task_label.setText(f"专注目标：{current_task}" if show_active_task else "")
        self.active_task_label.setVisible(show_active_task)
        self.time_label.setAccessibleName(focus_label+"时长" if choosing_focus else "剩余时间")
        self.fields.labelForField(self.focus_minutes).setText(focus_label)
        self.focus_minutes.setAccessibleName(focus_label+"时长")
        self.fields.setRowVisible(self.short_break_minutes, idle)
        self.fields.setRowVisible(self.long_break_minutes, idle)
        self.skip_button.setVisible(not idle and not timer.waiting)
        self.stop_button.setVisible(not idle)
        self.progress.setVisible(not choosing_focus)
        seconds = self.focus_minutes.value()*60 if choosing_focus else timer.remaining_seconds
        minutes, remainder = divmod(seconds, 60)
        text = f"{minutes:02d}:{remainder:02d}"
        if self.time_label.text() != text:
            self.time_label.setText(text)
        self.count_label.setText("" if idle else f"已完成 {timer.completed_focus} 轮")
        if idle:
            self.phase_label.setText("专注计时")
            self.primary.setText("开始专注")
        else:
            name = PHASE_NAMES[timer.phase]
            suffix = "结束" if timer.waiting else "已暂停" if timer.paused else "中"
            self.phase_label.setText(name + suffix)
            end = getattr(timer, timer.phase + "_minutes")*60
            self.progress.setRange(0, end)
            self.progress.setValue(end - seconds)
            if timer.waiting:
                self.primary.setText("开始下一轮专注" if choosing_focus else "开始"+PHASE_NAMES[timer.next_phase])
            else:
                self.primary.setText("继续" if timer.paused else "暂停")
            self.skip_button.setText("提前休息" if timer.phase == "focus" else "提前结束休息")

    def present(self):
        self.timer.tick()
        self.todo_section.reload_day()
        self.refresh()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self.settings.isVisible():
            self.focus_minutes.setFocus()
            self.focus_minutes.selectAll()

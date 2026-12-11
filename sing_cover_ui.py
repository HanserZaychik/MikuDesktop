"""宣纸青绿风格《Miku 翻唱歌单》与「边听边学 / 移调提交」弹窗。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
)

from miku_core.runtime_log import log_exception_throttled
from miku_fonts import MIKU_SPEECH_COLOR, ensure_miku_fonts_loaded, make_speech_font
from settings_widgets import ElidedComboBox, _AutoHeightLabel, install_no_wheel_guard
from sing_cover_capture import (
    MAX_CAPTURE_SECONDS,
    WasapiLoopbackRecorder,
    is_supported_plain_audio,
)
from sing_cover_store import CoverTrack


_SING_DIALOG_STYLE = """
QDialog#learnCoverDialog, QDialog#coverLibraryDialog {
    background: #f5faf7;
    font-family: 'Microsoft YaHei UI';
    font-size: 13px;
    color: #24443f;
}
QFrame#singCard {
    background: #ffffff;
    border: 1px solid #deebe4;
    border-radius: 12px;
}
QFrame#jobBanner {
    background: #eef8f3;
    border: 1px solid #c3e2d3;
    border-radius: 10px;
}
QFrame#recommendBanner {
    background: #f2f9f5;
    border: 1px solid #c6e2d5;
    border-radius: 10px;
}
QFrame#remixCard {
    background: #ffffff;
    border: 1px solid #d5e7de;
    border-radius: 10px;
}
QLabel#singTitle {
    font-size: 18px;
    font-weight: 700;
    color: #245e54;
}
QLabel#singSection {
    font-size: 13px;
    font-weight: 700;
    color: #2b685b;
}
QLabel#singHint {
    font-size: 12px;
    color: #6f8a83;
}
QLineEdit, QSpinBox, QComboBox {
    background: #ffffff;
    border: 1px solid #cfe1d7;
    border-radius: 8px;
    padding: 6px 9px;
    color: #24443f;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #59a28d;
}
QComboBox::drop-down {
    border: 0;
    width: 22px;
}
QSlider::groove:horizontal {
    height: 5px;
    border-radius: 2px;
    background: #dbe8e1;
}
QSlider::sub-page:horizontal {
    border-radius: 2px;
    background: #4e9482;
}
QSlider::handle:horizontal {
    width: 12px;
    margin: -4px 0;
    border-radius: 6px;
    background: #397e6e;
}
QSlider::handle:horizontal:disabled {
    background: #adc2b8;
}
QPushButton {
    background: #e8f3ec;
    border: 1px solid #cfe2d8;
    border-radius: 8px;
    padding: 6px 11px;
    color: #245147;
}
QPushButton:hover {
    background: #d8ece0;
}
QPushButton#primary {
    background: #397e6e;
    border: 1px solid #316e60;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primary:hover {
    background: #2b685b;
}
QPushButton#danger {
    background: #fdf2f0;
    border: 1px solid #e6c2ba;
    color: #a64336;
}
QPushButton#danger:hover {
    background: #f9e2dd;
}
QPushButton#pitchChip {
    background: #edf6f1;
    border: 1px solid #cfe2d8;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    color: #295c51;
}
QPushButton#pitchChip:hover {
    background: #dceee4;
}
QPushButton#pitchChip[active="true"] {
    background: #397e6e;
    border-color: #2f6c5d;
    color: #ffffff;
    font-weight: 600;
}
QPushButton:disabled {
    background: #e6eee9;
    border-color: #d6e2db;
    color: #93a9a1;
}
QProgressBar {
    background: #e3efe8;
    border: 0;
    border-radius: 5px;
    height: 8px;
    text-align: center;
}
QProgressBar::chunk {
    background: #397e6e;
    border-radius: 5px;
}
QListWidget {
    background: #ffffff;
    border: 1px solid #deebe4;
    border-radius: 10px;
    padding: 4px;
    outline: 0;
}
QListWidget::item {
    padding: 8px 10px;
    border-radius: 8px;
    margin: 2px 0;
}
QListWidget::item:selected {
    background: #e2f2ea;
    color: #1d4f44;
}
QListWidget::item:hover:!selected {
    background: #f3faf6;
}
"""


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(float(seconds or 0.0))))
    m, s = divmod(sec, 60)
    return f"{m:02d}:{s:02d}"


def _format_pitch_badge(pitch: int) -> str:
    val = int(pitch or 0)
    if val > 0:
        return f"+{val} 半音"
    if val < 0:
        return f"{val} 半音"
    return "原调 0"


class LearnCoverDialog(QDialog):
    """「边听边学」实时录制 / 导入无加密音频 + 自动/手动移调提交弹窗。"""

    cover_submitted = Signal(dict)
    cancel_job_requested = Signal()
    _auto_stopped_bridge = Signal()

    def __init__(
        self,
        *,
        capture_dir: str | Path | None = None,
        initial_title: str = "",
        initial_artist: str = "",
        initial_source_path: str = "",
        initial_pitch: int | str = "auto",
        recommended_pitch: int | None = None,
        pitch_hint: str = "",
        cover_manager=None,
        recorder: WasapiLoopbackRecorder | None = None,
        parent=None,
    ):
        super().__init__(parent)
        ensure_miku_fonts_loaded()
        self.setObjectName("learnCoverDialog")
        self.setWindowTitle("Miku · 边听边学练新歌")
        self.setAcceptDrops(True)
        self.setMinimumWidth(420)
        self.resize(460, 540)
        self.setStyleSheet(_SING_DIALOG_STYLE)

        self._cover_manager = cover_manager
        self._cover_manager_disconnected = False
        self._recorder = recorder if recorder is not None else WasapiLoopbackRecorder(capture_dir=capture_dir)
        self._from_capture = False
        self._syncing_pitch_ui = False
        self._recommended_pitch: int | None = None
        self._recommended_hint: str = ""
        self.submitted_payload: dict | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        header = QLabel("陪 Miku 一起练新歌 ♪")
        header.setObjectName("singTitle")
        header.setFont(make_speech_font(18, bold=True))
        header.setStyleSheet(f"color: {MIKU_SPEECH_COLOR};")
        root.addWidget(header)

        # 活动练歌任务条 + 醒目紧凑「取消练歌」按钮（仅练歌进行中显现）
        self.active_job_banner = QFrame()
        self.active_job_banner.setObjectName("jobBanner")
        aj_box = QVBoxLayout(self.active_job_banner)
        aj_box.setContentsMargins(10, 7, 10, 7)
        aj_box.setSpacing(5)
        aj_top = QHBoxLayout()
        aj_top.setSpacing(6)
        self.active_job_label = QLabel("正在练歌中…")
        self.active_job_label.setStyleSheet("color: #245e54; font-size: 12px; font-weight: 600;")
        self.cancel_job_btn = QPushButton("取消练歌")
        self.cancel_job_btn.setObjectName("danger")
        self.cancel_job_btn.setStyleSheet("padding: 3px 9px; font-size: 12px;")
        self.cancel_job_btn.clicked.connect(self._on_cancel_active_job_clicked)
        aj_top.addWidget(self.active_job_label, 1)
        aj_top.addWidget(self.cancel_job_btn)
        self.active_job_progress = QProgressBar()
        self.active_job_progress.setRange(0, 100)
        self.active_job_progress.setValue(0)
        self.active_job_progress.setTextVisible(False)
        aj_box.addLayout(aj_top)
        aj_box.addWidget(self.active_job_progress)
        self.active_job_banner.hide()
        root.addWidget(self.active_job_banner)

        # ① 边听边学实时回环采集白卡
        cap_card = QFrame()
        cap_card.setObjectName("singCard")
        cap_box = QVBoxLayout(cap_card)
        cap_box.setContentsMargins(12, 10, 12, 10)
        cap_box.setSpacing(7)

        cap_title = QLabel("方式一 · 边听边学（录制系统当前播放）")
        cap_title.setObjectName("singSection")
        cap_box.addWidget(cap_title)

        cap_row = QHBoxLayout()
        cap_row.setSpacing(6)
        self.record_start_btn = QPushButton("开始边听边学")
        self.record_start_btn.setObjectName("primary")
        self.record_start_btn.clicked.connect(self._on_start_recording)
        self.record_finish_btn = QPushButton("录好了，开始练歌")
        self.record_finish_btn.setEnabled(False)
        self.record_finish_btn.clicked.connect(self._on_finish_recording)
        self.record_cancel_btn = QPushButton("取消并清理")
        self.record_cancel_btn.setObjectName("danger")
        self.record_cancel_btn.setEnabled(False)
        self.record_cancel_btn.clicked.connect(self._on_cancel_recording)
        cap_row.addWidget(self.record_start_btn)
        cap_row.addWidget(self.record_finish_btn)
        cap_row.addWidget(self.record_cancel_btn)
        cap_box.addLayout(cap_row)

        meter_row = QHBoxLayout()
        meter_row.setSpacing(8)
        self.record_time_label = QLabel(f"00:00 / {_format_duration(MAX_CAPTURE_SECONDS)}")
        self.record_time_label.setObjectName("singHint")
        self.record_progress = QProgressBar()
        self.record_progress.setRange(0, int(MAX_CAPTURE_SECONDS))
        self.record_progress.setValue(0)
        self.record_progress.setTextVisible(False)
        meter_row.addWidget(self.record_time_label)
        meter_row.addWidget(self.record_progress, 1)
        cap_box.addLayout(meter_row)

        cap_tip = QLabel("播放喜欢的一首歌，录满整首或只录 30–60 秒副歌即可随时点「录好了，开始练歌」，自动裁切头尾静音。")
        cap_tip.setObjectName("singHint")
        cap_tip.setWordWrap(True)
        cap_box.addWidget(cap_tip)
        root.addWidget(cap_card)

        # ② 导入无加密普通音频白卡
        imp_card = QFrame()
        imp_card.setObjectName("singCard")
        imp_box = QVBoxLayout(imp_card)
        imp_box.setContentsMargins(12, 10, 12, 10)
        imp_box.setSpacing(6)

        imp_title = QLabel("方式二 · 选择或拖入普通无加密音频")
        imp_title.setObjectName("singSection")
        imp_box.addWidget(imp_title)

        file_row = QHBoxLayout()
        file_row.setSpacing(6)
        self.file_path_edit = QLineEdit(str(initial_source_path or "").strip())
        self.file_path_edit.setMinimumWidth(0)
        self.file_path_edit.setPlaceholderText("支持拖入或选择 .wav / .mp3 / .m4a / .flac / .ogg")
        self.browse_file_btn = QPushButton("选择音频…")
        self.browse_file_btn.clicked.connect(self._on_browse_audio)
        file_row.addWidget(self.file_path_edit, 1)
        file_row.addWidget(self.browse_file_btn)
        imp_box.addLayout(file_row)
        root.addWidget(imp_card)

        # ③ 曲目信息与音高移调（Pitch Shift）白卡
        meta_card = QFrame()
        meta_card.setObjectName("singCard")
        meta_box = QVBoxLayout(meta_card)
        meta_box.setContentsMargins(12, 10, 12, 10)
        meta_box.setSpacing(7)

        meta_title = QLabel("曲目信息与音高移调")
        meta_title.setObjectName("singSection")
        meta_box.addWidget(meta_title)

        form = QFormLayout()
        form.setVerticalSpacing(7)
        form.setHorizontalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)

        self.title_edit = QLineEdit(str(initial_title or "").strip())
        self.title_edit.setMinimumWidth(0)
        self.title_edit.setMaxLength(120)
        self.title_edit.setPlaceholderText("自动带入当前播放歌名，可自行修改")
        form.addRow("歌曲名称", self.title_edit)

        self.artist_edit = QLineEdit(str(initial_artist or "").strip())
        self.artist_edit.setMinimumWidth(0)
        self.artist_edit.setMaxLength(80)
        self.artist_edit.setPlaceholderText("可选：原唱歌手")
        form.addRow("原唱歌手", self.artist_edit)

        pitch_col = QVBoxLayout()
        pitch_col.setContentsMargins(0, 0, 0, 0)
        pitch_col.setSpacing(6)

        self.pitch_combo = ElidedComboBox()
        self.pitch_combo.addItem("✨ 自动估算原唱音高（推荐）", "auto")
        self.pitch_combo.addItem("女声原唱 / 原调 (0 半音)", 0)
        self.pitch_combo.addItem("男声原唱 / 升八度 (+12 半音)", 12)
        self.pitch_combo.addItem("自定义半音微调", "custom")
        self.pitch_combo.currentIndexChanged.connect(self._on_pitch_combo_changed)
        pitch_col.addWidget(self.pitch_combo)

        pitch_wrap = QHBoxLayout()
        pitch_wrap.setSpacing(6)
        self.pitch_female_btn = QPushButton("女声原唱 (0)")
        self.pitch_female_btn.setObjectName("pitchChip")
        self.pitch_female_btn.clicked.connect(lambda: self._select_manual_pitch(0))
        self.pitch_male_btn = QPushButton("男声原唱 (+12)")
        self.pitch_male_btn.setObjectName("pitchChip")
        self.pitch_male_btn.clicked.connect(lambda: self._select_manual_pitch(12))
        self.pitch_spin = QSpinBox()
        self.pitch_spin.setRange(-12, 12)
        self.pitch_spin.setSuffix(" 半音")
        self.pitch_spin.valueChanged.connect(self._on_pitch_spin_changed)
        pitch_wrap.addWidget(self.pitch_female_btn)
        pitch_wrap.addWidget(self.pitch_male_btn)
        pitch_wrap.addWidget(self.pitch_spin)
        pitch_col.addLayout(pitch_wrap)
        form.addRow("音高移调", pitch_col)
        meta_box.addLayout(form)

        # 智能移调推荐角标（检测到 recommended_pitch 与当前不同时柔和显现）
        self.recommend_banner = QFrame()
        self.recommend_banner.setObjectName("recommendBanner")
        rec_row = QHBoxLayout(self.recommend_banner)
        rec_row.setContentsMargins(9, 6, 9, 6)
        rec_row.setSpacing(8)
        self.recommend_label = QLabel("")
        self.recommend_label.setStyleSheet("color: #2b685b; font-size: 12px;")
        self.recommend_label.setWordWrap(True)
        self.apply_recommend_btn = QPushButton("一键重练")
        self.apply_recommend_btn.setObjectName("pitchChip")
        self.apply_recommend_btn.clicked.connect(self._on_apply_recommend_clicked)
        rec_row.addWidget(self.recommend_label, 1)
        rec_row.addWidget(self.apply_recommend_btn)
        self.recommend_banner.hide()
        meta_box.addWidget(self.recommend_banner)

        root.addWidget(meta_card)

        self.hint_label = _AutoHeightLabel("")
        self.hint_label.setObjectName("singHint")
        root.addWidget(self.hint_label)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.close_btn = QPushButton("取消")
        self.close_btn.clicked.connect(self.reject)
        self.submit_btn = QPushButton("提交给 Miku 练歌")
        self.submit_btn.setObjectName("primary")
        self.submit_btn.clicked.connect(self._on_submit_clicked)
        footer.addWidget(self.close_btn)
        footer.addWidget(self.submit_btn)
        root.addLayout(footer)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(200)
        self._tick_timer.timeout.connect(self._on_record_tick)
        self._auto_stopped_bridge.connect(self._on_auto_stopped)

        self._init_pitch_selection(initial_pitch)
        if recommended_pitch is not None:
            self.set_pitch_recommendation(recommended_pitch, pitch_hint=pitch_hint)

        if self._cover_manager is not None:
            self._cover_manager.status_changed.connect(self.on_job_status_changed)
            self._cover_manager.job_finished.connect(self.on_job_finished)
            self._cover_manager.job_failed.connect(self.on_job_failed)
            if hasattr(self._cover_manager, "job_cancelled"):
                self._cover_manager.job_cancelled.connect(self.on_job_cancelled)
            active = self._cover_manager.active_job_info()
            if active is not None:
                self.on_job_status_changed(
                    str(active.get("job_id") or ""),
                    int(active.get("progress") or 0),
                    str(active.get("stage_label") or "练歌中…"),
                )
                if active.get("recommended_pitch") is not None:
                    self.set_pitch_recommendation(
                        active.get("recommended_pitch"),
                        pitch_hint=str(active.get("pitch_hint") or ""),
                    )

        install_no_wheel_guard(self)

    def _init_pitch_selection(self, initial_pitch: int | str) -> None:
        self._syncing_pitch_ui = True
        try:
            if isinstance(initial_pitch, str) and initial_pitch.strip().lower() == "auto":
                self.pitch_combo.setCurrentIndex(0)
                self.pitch_spin.setValue(0)
                self.pitch_spin.setEnabled(False)
                self._refresh_pitch_chips(None)
            else:
                val = max(-12, min(12, int(initial_pitch or 0)))
                self.pitch_spin.setValue(val)
                self.pitch_spin.setEnabled(True)
                self._sync_combo_for_int_locked(val)
                self._refresh_pitch_chips(val)
        finally:
            self._syncing_pitch_ui = False

    def _sync_combo_for_int_locked(self, val: int) -> None:
        target_data = val if val in (0, 12) else "custom"
        for idx in range(self.pitch_combo.count()):
            if self.pitch_combo.itemData(idx) == target_data:
                self.pitch_combo.setCurrentIndex(idx)
                return

    def selected_pitch_shift(self) -> int | str:
        if self.pitch_combo.currentData() == "auto":
            return "auto"
        return int(self.pitch_spin.value())

    def _select_manual_pitch(self, val: int) -> None:
        clamped = max(-12, min(12, int(val)))
        self._syncing_pitch_ui = True
        try:
            self.pitch_spin.setEnabled(True)
            self.pitch_spin.setValue(clamped)
            self._sync_combo_for_int_locked(clamped)
            self._refresh_pitch_chips(clamped)
        finally:
            self._syncing_pitch_ui = False
        self._refresh_recommend_banner()

    def _on_pitch_combo_changed(self, _index: int) -> None:
        if self._syncing_pitch_ui:
            return
        data = self.pitch_combo.currentData()
        self._syncing_pitch_ui = True
        try:
            if data == "auto":
                self.pitch_spin.setEnabled(False)
                self._refresh_pitch_chips(None)
            elif isinstance(data, int):
                self.pitch_spin.setEnabled(True)
                self.pitch_spin.setValue(data)
                self._refresh_pitch_chips(data)
            else:
                self.pitch_spin.setEnabled(True)
                self._refresh_pitch_chips(self.pitch_spin.value())
        finally:
            self._syncing_pitch_ui = False
        self._refresh_recommend_banner()

    def _on_pitch_spin_changed(self, val: int) -> None:
        if self._syncing_pitch_ui:
            return
        self._syncing_pitch_ui = True
        try:
            self._sync_combo_for_int_locked(int(val))
            self._refresh_pitch_chips(int(val))
        finally:
            self._syncing_pitch_ui = False
        self._refresh_recommend_banner()

    def set_pitch_recommendation(self, recommended_pitch: int | None, *, pitch_hint: str = "") -> None:
        """设置或清除原唱基频推荐移调，并在与当前移调不同时展示一键重练角标。"""
        if recommended_pitch is None:
            self._recommended_pitch = None
            self._recommended_hint = ""
            self.recommend_banner.hide()
            return
        self._recommended_pitch = max(-12, min(12, int(recommended_pitch)))
        self._recommended_hint = str(pitch_hint or "").strip()
        self._refresh_recommend_banner()

    def _refresh_recommend_banner(self) -> None:
        rec = self._recommended_pitch
        if rec is None:
            self.recommend_banner.hide()
            return
        cur = self.selected_pitch_shift()
        if isinstance(cur, int) and cur == rec:
            self.recommend_banner.hide()
            return
        badge = _format_pitch_badge(rec)
        detail = self._recommended_hint or f"检测到原唱音域更适合移调 {badge}"
        self.recommend_label.setText(f"✨ {detail}")
        self.apply_recommend_btn.setText(f"推荐移调 {badge}（一键重练）")
        self.recommend_banner.show()

    def _on_apply_recommend_clicked(self) -> None:
        if self._recommended_pitch is None:
            return
        self._select_manual_pitch(self._recommended_pitch)
        raw = self.file_path_edit.text().strip()
        if raw and Path(raw).is_file():
            self._submit_path(raw, from_capture=self._from_capture)
        else:
            self._set_hint(f"已切换至推荐移调 {_format_pitch_badge(self._recommended_pitch)}，请选择音频后提交练歌♪")

    def on_job_status_changed(self, _job_id: str, progress: int, label: str) -> None:
        pct = max(0, min(100, int(progress or 0)))
        self.active_job_label.setText(f"{label}（{pct}%）")
        self.active_job_progress.setValue(pct)
        self.active_job_banner.show()
        self.cancel_job_btn.setEnabled(True)
        if self._cover_manager is not None:
            active = self._cover_manager.active_job_info()
            if active is not None and active.get("recommended_pitch") is not None:
                self.set_pitch_recommendation(
                    active.get("recommended_pitch"),
                    pitch_hint=str(active.get("pitch_hint") or ""),
                )

    def on_job_finished(self, track: CoverTrack) -> None:
        self.active_job_banner.hide()
        rec = track.recommended_pitch
        if rec is not None:
            self.set_pitch_recommendation(rec, pitch_hint=str(track.pitch_hint or ""))

    def on_job_failed(self, error: str) -> None:
        self.active_job_banner.hide()
        self._set_hint(str(error or "练歌失败"), error=True)

    def on_job_cancelled(self, msg: str = "") -> None:
        self.active_job_banner.hide()
        self._set_hint(str(msg or "已取消当前练歌任务并释放显存。"))

    def _on_cancel_active_job_clicked(self) -> None:
        self.cancel_job_btn.setEnabled(False)
        self.cancel_job_requested.emit()
        if self._cover_manager is not None and hasattr(self._cover_manager, "cancel_active_job"):
            ok, msg = self._cover_manager.cancel_active_job()
            self._set_hint(msg or ("正在取消练歌…" if ok else "当前没有活动练歌任务"), error=not ok)
            if not ok:
                self.active_job_banner.hide()

    def _disconnect_cover_manager(self) -> None:
        if self._cover_manager is None or self._cover_manager_disconnected:
            return
        self._cover_manager_disconnected = True
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for sig_name, slot in (
                ("status_changed", self.on_job_status_changed),
                ("job_finished", self.on_job_finished),
                ("job_failed", self.on_job_failed),
                ("job_cancelled", self.on_job_cancelled),
            ):
                sig = getattr(self._cover_manager, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass

    def _set_hint(self, text: str, *, error: bool = False) -> None:
        color = "#c84b28" if error else "#3a7d6c"
        self.hint_label.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.hint_label.setText(str(text or ""))

    def _refresh_pitch_chips(self, val: int | None) -> None:
        for btn, target in ((self.pitch_female_btn, 0), (self.pitch_male_btn, 12)):
            active = val is not None and int(val) == target
            btn.setProperty("active", active)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _sync_recording_buttons(self, recording: bool) -> None:
        self.record_start_btn.setEnabled(not recording)
        self.record_finish_btn.setEnabled(recording)
        self.record_cancel_btn.setEnabled(recording)
        self.browse_file_btn.setEnabled(not recording)
        self.submit_btn.setEnabled(not recording)

    def _on_start_recording(self) -> None:
        ok, err = self._recorder.start(
            on_auto_stopped=lambda: self._auto_stopped_bridge.emit(),
        )
        if not ok:
            self._set_hint(err or "无法启动边听边学录制", error=True)
            self._sync_recording_buttons(False)
            return
        self._from_capture = True
        self._sync_recording_buttons(True)
        self._set_hint("正在边听边学录制系统播放音频… 录完副歌或整首随时可点「录好了，开始练歌」。")
        self._tick_timer.start()

    def _on_record_tick(self) -> None:
        elapsed = self._recorder.elapsed_seconds
        limit = max(1.0, self._recorder.max_seconds)
        self.record_time_label.setText(f"{_format_duration(elapsed)} / {_format_duration(limit)}")
        self.record_progress.setMaximum(int(limit))
        self.record_progress.setValue(min(int(limit), int(elapsed)))
        if not self._recorder.is_recording:
            self._tick_timer.stop()

    def _on_auto_stopped(self) -> None:
        self._tick_timer.stop()
        self._set_hint("已达到单次 6 分钟录制上限并自动封口，点击「录好了，开始练歌」即可开始练歌♪")
        self._sync_recording_buttons(False)
        self.record_finish_btn.setEnabled(True)
        self.record_cancel_btn.setEnabled(True)

    def _on_finish_recording(self) -> None:
        self._tick_timer.stop()
        ok, wav_path, dur, err = self._recorder.stop(trim_silence=True)
        self._sync_recording_buttons(False)
        if not ok or wav_path is None:
            self._set_hint(err or "录音无效，请确认音乐已正常播放后重试", error=True)
            return
        self._from_capture = True
        self.file_path_edit.setText(str(wav_path))
        if not self.title_edit.text().strip():
            self.title_edit.setText("边听边学录歌")
        self._set_hint(f"已裁切静音并保留 {dur:.1f} 秒有效片段，正在提交练歌…")
        self._submit_path(str(wav_path), from_capture=True)

    def _on_cancel_recording(self) -> None:
        self._tick_timer.stop()
        self._recorder.cancel()
        self._from_capture = False
        self.record_progress.setValue(0)
        self.record_time_label.setText(f"00:00 / {_format_duration(MAX_CAPTURE_SECONDS)}")
        self._sync_recording_buttons(False)
        self._set_hint("已取消录制并彻底清理临时录音文件。")

    def set_audio_file(self, path: str | Path) -> bool:
        """校验并填入用户选择或拖入的普通无加密音频路径；加密音频给出温和拦截提示。"""
        ok, err = is_supported_plain_audio(path)
        if not ok:
            self._set_hint(err, error=True)
            return False
        p = Path(path)
        if not p.is_file():
            self._set_hint("找不到所选音频文件，请重新选择。", error=True)
            return False
        self._from_capture = False
        self.file_path_edit.setText(str(p.resolve()))
        if not self.title_edit.text().strip():
            self.title_edit.setText(p.stem)
        self._set_hint(f"已载入普通音频：{p.name}")
        return True

    def _on_browse_audio(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择普通无加密音频文件",
            "",
            "普通音频 (*.wav *.mp3 *.m4a *.flac *.ogg);;所有文件 (*.*)",
        )
        if chosen:
            self.set_audio_file(chosen)

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            if any(url.isLocalFile() for url in mime.urls()):
                event.acceptProposedAction()
                return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    self.set_audio_file(url.toLocalFile())
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def _submit_path(self, raw_path: str, *, from_capture: bool) -> bool:
        ok, err = is_supported_plain_audio(raw_path)
        if not ok:
            self._set_hint(err, error=True)
            return False
        p = Path(raw_path)
        if not p.is_file():
            self._set_hint("请先录制或选择一个存在的普通音频文件。", error=True)
            return False
        title = self.title_edit.text().strip() or p.stem
        artist = self.artist_edit.text().strip()
        pitch = self.selected_pitch_shift()
        payload = {
            "audio_path": str(p.resolve()),
            "title": title,
            "artist": artist,
            "pitch_shift": pitch,
            "from_capture": bool(from_capture),
        }
        self.submitted_payload = payload
        self.cover_submitted.emit(payload)
        self.accept()
        return True

    def _on_submit_clicked(self) -> None:
        raw = self.file_path_edit.text().strip()
        if not raw:
            self._set_hint("请先使用「边听边学」录制一段音频，或选择/拖入普通音频文件。", error=True)
            return
        self._submit_path(raw, from_capture=self._from_capture)

    def reject(self) -> None:
        self._tick_timer.stop()
        self._disconnect_cover_manager()
        if self._recorder.is_recording or self._recorder.auto_stopped:
            self._recorder.cancel()
        super().reject()

    def closeEvent(self, event) -> None:
        self._tick_timer.stop()
        self._disconnect_cover_manager()
        if self._recorder.is_recording or self._recorder.auto_stopped:
            self._recorder.cancel()
        super().closeEvent(event)


class CoverLibraryDialog(QDialog):
    """宣纸青绿《Miku 翻唱歌单》管理、实时混音微调与播放弹窗。"""

    play_requested = Signal(object)
    learn_new_requested = Signal()
    retrain_requested = Signal(object)
    track_deleting = Signal(str)
    remix_applied = Signal(object)

    def __init__(self, cover_manager, *, on_before_delete_track=None, parent=None):
        super().__init__(parent)
        ensure_miku_fonts_loaded()
        self.cover_manager = cover_manager
        self._on_before_delete_track = on_before_delete_track
        self._syncing_remix_ui = False
        self.setObjectName("coverLibraryDialog")
        self.setWindowTitle("Miku · 翻唱歌单")
        self.setMinimumSize(430, 440)
        self.resize(480, 560)
        self.setStyleSheet(_SING_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        title_lbl = QLabel("《Miku 翻唱歌单》")
        title_lbl.setObjectName("singTitle")
        title_lbl.setFont(make_speech_font(19, bold=True))
        title_lbl.setStyleSheet(f"color: {MIKU_SPEECH_COLOR};")
        self.learn_btn = QPushButton("＋ 去学新歌")
        self.learn_btn.setObjectName("primary")
        self.learn_btn.clicked.connect(self.learn_new_requested)
        top.addWidget(title_lbl, 1)
        top.addWidget(self.learn_btn)
        root.addLayout(top)

        # 实时练歌进度条横幅（仅练歌期间显示，带一键「取消练歌」按钮）
        self.job_banner = QFrame()
        self.job_banner.setObjectName("jobBanner")
        jb_layout = QVBoxLayout(self.job_banner)
        jb_layout.setContentsMargins(10, 8, 10, 8)
        jb_layout.setSpacing(5)
        jb_head = QHBoxLayout()
        jb_head.setSpacing(6)
        self.job_stage_label = QLabel("正在练歌中…")
        self.job_stage_label.setStyleSheet("color: #245e54; font-size: 12px; font-weight: 600;")
        self.cancel_job_btn = QPushButton("取消练歌")
        self.cancel_job_btn.setObjectName("danger")
        self.cancel_job_btn.setStyleSheet("padding: 3px 9px; font-size: 12px;")
        self.cancel_job_btn.clicked.connect(self._on_cancel_job_clicked)
        jb_head.addWidget(self.job_stage_label, 1)
        jb_head.addWidget(self.cancel_job_btn)
        self.job_progress_bar = QProgressBar()
        self.job_progress_bar.setRange(0, 100)
        self.job_progress_bar.setValue(0)
        self.job_progress_bar.setTextVisible(False)
        jb_layout.addLayout(jb_head)
        jb_layout.addWidget(self.job_progress_bar)
        self.job_banner.hide()
        root.addWidget(self.job_banner)

        # 曲目列表
        self.track_list = QListWidget()
        self.track_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.track_list.setTextElideMode(Qt.ElideRight)
        self.track_list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.track_list.currentItemChanged.connect(self._sync_action_buttons)
        self.track_list.itemDoubleClicked.connect(self._on_item_double_clicked)
        root.addWidget(self.track_list, 1)

        self.empty_label = QLabel("还没有学会的翻唱曲目哦，点击右上角「去学新歌」陪 Miku 边听边学吧♪")
        self.empty_label.setObjectName("singHint")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        root.addWidget(self.empty_label)

        # 原唱基频推荐移调一行角标（仅选中曲目存在推荐移调且与当前不同时显现）
        self.recommend_bar = QFrame()
        self.recommend_bar.setObjectName("recommendBanner")
        rb_row = QHBoxLayout(self.recommend_bar)
        rb_row.setContentsMargins(9, 5, 9, 5)
        rb_row.setSpacing(6)
        self.recommend_label = QLabel("")
        self.recommend_label.setStyleSheet("color: #2b685b; font-size: 12px;")
        self.recommend_label.setWordWrap(True)
        self.recommend_retrain_btn = QPushButton("推荐移调（一键重练）")
        self.recommend_retrain_btn.setObjectName("pitchChip")
        self.recommend_retrain_btn.clicked.connect(self._on_recommend_retrain_clicked)
        rb_row.addWidget(self.recommend_label, 1)
        rb_row.addWidget(self.recommend_retrain_btn)
        self.recommend_bar.hide()
        root.addWidget(self.recommend_bar)

        # 操作按钮行（紧凑排布，430px 零横向溢出）
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        self.play_btn = QPushButton("▶ 唱这首")
        self.play_btn.setObjectName("primary")
        self.play_btn.clicked.connect(self._on_play_clicked)
        self.fav_btn = QPushButton("★ 收藏")
        self.fav_btn.clicked.connect(self._on_fav_clicked)
        self.rename_btn = QPushButton("重命名")
        self.rename_btn.clicked.connect(self._on_rename_clicked)
        self.retrain_btn = QPushButton("调音重练")
        self.retrain_btn.clicked.connect(self._on_retrain_clicked)
        self.delete_btn = QPushButton("删除")
        self.delete_btn.setObjectName("danger")
        self.delete_btn.clicked.connect(self._on_delete_clicked)
        for btn in (self.play_btn, self.fav_btn, self.rename_btn, self.retrain_btn, self.delete_btn):
            btn.setMinimumWidth(0)
            act_row.addWidget(btn)
        root.addLayout(act_row)

        # 可折叠 0.1s 纯 CPU 实时混音微调微面板（「调音台微调 ▾」）
        remix_head = QHBoxLayout()
        remix_head.setContentsMargins(0, 0, 0, 0)
        remix_head.setSpacing(6)
        self.remix_toggle_btn = QPushButton("调音台微调 ▾")
        self.remix_toggle_btn.setObjectName("pitchChip")
        self.remix_toggle_btn.setCheckable(True)
        self.remix_toggle_btn.toggled.connect(self._on_remix_toggled)
        remix_head.addWidget(self.remix_toggle_btn)
        remix_head.addStretch(1)
        root.addLayout(remix_head)

        self.remix_panel = QFrame()
        self.remix_panel.setObjectName("remixCard")
        rm_box = QVBoxLayout(self.remix_panel)
        rm_box.setContentsMargins(11, 9, 11, 9)
        rm_box.setSpacing(6)

        def _make_slider_row(label_text: str, lo: int, hi: int, val: int, step: int, page: int):
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = QLabel(label_text)
            lbl.setFixedWidth(58)
            lbl.setStyleSheet("font-size: 12px; color: #2b685b;")
            slider = QSlider(Qt.Horizontal)
            slider.setRange(lo, hi)
            slider.setSingleStep(step)
            slider.setPageStep(page)
            slider.setValue(val)
            val_lbl = QLabel("")
            val_lbl.setFixedWidth(52)
            val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            val_lbl.setStyleSheet("font-size: 12px; color: #24443f;")
            row.addWidget(lbl)
            row.addWidget(slider, 1)
            row.addWidget(val_lbl)
            rm_box.addLayout(row)
            return slider, val_lbl

        self.vocal_gain_slider, self.vocal_gain_value_label = _make_slider_row("人声增益", -60, 60, 0, 5, 10)
        self.inst_gain_slider, self.inst_gain_value_label = _make_slider_row("伴奏增益", -60, 60, 0, 5, 10)
        self.reverb_wet_slider, self.reverb_wet_value_label = _make_slider_row("混响比例", 0, 30, 12, 1, 5)
        self.vocal_gain_slider.valueChanged.connect(self._update_remix_value_labels)
        self.inst_gain_slider.valueChanged.connect(self._update_remix_value_labels)
        self.reverb_wet_slider.valueChanged.connect(self._update_remix_value_labels)

        self.remix_hint_label = _AutoHeightLabel("")
        self.remix_hint_label.setObjectName("singHint")
        rm_box.addWidget(self.remix_hint_label)

        rm_btns = QHBoxLayout()
        rm_btns.setSpacing(6)
        rm_btns.addStretch(1)
        self.remix_reset_btn = QPushButton("恢复默认")
        self.remix_reset_btn.clicked.connect(self._on_remix_reset_clicked)
        self.remix_apply_btn = QPushButton("应用混音")
        self.remix_apply_btn.setObjectName("primary")
        self.remix_apply_btn.clicked.connect(self._on_remix_apply_clicked)
        rm_btns.addWidget(self.remix_reset_btn)
        rm_btns.addWidget(self.remix_apply_btn)
        rm_box.addLayout(rm_btns)

        self.remix_panel.hide()
        root.addWidget(self.remix_panel)

        self.status_label = _AutoHeightLabel("")
        self.status_label.setObjectName("singHint")
        root.addWidget(self.status_label)

        if self.cover_manager is not None:
            self.cover_manager.status_changed.connect(self.on_job_status_changed)
            self.cover_manager.job_finished.connect(self.on_job_finished)
            self.cover_manager.job_failed.connect(self.on_job_failed)
            if hasattr(self.cover_manager, "job_cancelled"):
                self.cover_manager.job_cancelled.connect(self.on_job_cancelled)
            if hasattr(self.cover_manager, "remix_finished"):
                self.cover_manager.remix_finished.connect(self.on_remix_finished)
            if hasattr(self.cover_manager, "remix_failed"):
                self.cover_manager.remix_failed.connect(self.on_remix_failed)
            self.cover_manager.library_changed.connect(self.refresh)
            active = self.cover_manager.active_job_info()
            if active is not None:
                self.on_job_status_changed(
                    active.get("job_id", ""),
                    int(active.get("progress", 0)),
                    str(active.get("stage_label", "练歌中…")),
                )

        self._update_remix_value_labels()
        self.refresh()
        install_no_wheel_guard(self)

    def _selected_track(self) -> CoverTrack | None:
        item = self.track_list.currentItem()
        if item is None:
            return None
        tid = item.data(Qt.UserRole)
        if not tid or self.cover_manager is None:
            return None
        return self.cover_manager.store.get_track(str(tid))

    def refresh(self) -> None:
        prev_id = None
        cur = self.track_list.currentItem()
        if cur is not None:
            prev_id = cur.data(Qt.UserRole)

        self.track_list.clear()
        tracks = self.cover_manager.store.list_tracks(favorites_first=True) if self.cover_manager is not None else []
        self.empty_label.setVisible(not tracks)
        self.track_list.setVisible(bool(tracks))

        restore_row = 0
        for idx, track in enumerate(tracks):
            star = "★ " if track.favorite else "♪ "
            artist_part = f" - {track.artist}" if track.artist else ""
            pitch_part = f" [{_format_pitch_badge(track.pitch_shift)}]" if track.pitch_shift != 0 else ""
            dur_part = f"  {_format_duration(track.duration_sec)}" if track.duration_sec > 0 else ""
            label = f"{star}{track.title}{artist_part}{pitch_part}{dur_part}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, track.id)
            item.setToolTip(
                f"{track.title}{artist_part}\n移调：{_format_pitch_badge(track.pitch_shift)}"
                f" · 时长：{_format_duration(track.duration_sec)} · 播放：{track.play_count} 次"
            )
            self.track_list.addItem(item)
            if prev_id and track.id == prev_id:
                restore_row = idx

        if tracks:
            self.track_list.setCurrentRow(restore_row)
        if self.cover_manager is not None and self.cover_manager.active_job_info() is None:
            self.job_banner.hide()
        self._sync_action_buttons()

    def _sync_action_buttons(self, *_args) -> None:
        track = self._selected_track()
        has_sel = track is not None
        for btn in (self.play_btn, self.fav_btn, self.rename_btn, self.delete_btn):
            btn.setEnabled(has_sel)
        self.retrain_btn.setEnabled(bool(track is not None and track.source_exists()))
        self.remix_toggle_btn.setEnabled(has_sel)
        if not has_sel and self.remix_toggle_btn.isChecked():
            self.remix_toggle_btn.setChecked(False)
        if track is not None:
            self.fav_btn.setText("☆ 取消收藏" if track.favorite else "★ 收藏")
            self._sync_remix_sliders_from_track(track)
            self._sync_recommend_bar(track)
        else:
            self.fav_btn.setText("★ 收藏")
            self.recommend_bar.hide()

    def _sync_recommend_bar(self, track: CoverTrack) -> None:
        rec = track.recommended_pitch
        if rec is None or int(rec) == int(track.pitch_shift):
            self.recommend_bar.hide()
            return
        badge = _format_pitch_badge(int(rec))
        hint = str(track.pitch_hint or "").strip()
        self.recommend_label.setText(f"✨ {hint}" if hint else f"✨ 原唱音域建议移调 {badge}")
        self.recommend_retrain_btn.setText(f"推荐移调 {badge}（一键重练）")
        can_retrain = track.source_exists()
        self.recommend_retrain_btn.setEnabled(can_retrain)
        self.recommend_retrain_btn.setToolTip(
            "使用推荐移调参数快速重练（命中茎干缓存约 15 秒）"
            if can_retrain
            else "原始音频文件已不可用，请重新导入后重练"
        )
        self.recommend_bar.show()

    def _sync_remix_sliders_from_track(self, track: CoverTrack) -> None:
        self._syncing_remix_ui = True
        try:
            self.vocal_gain_slider.setValue(max(-60, min(60, int(round(float(track.vocal_gain_db or 0.0) * 10.0)))))
            self.inst_gain_slider.setValue(max(-60, min(60, int(round(float(track.inst_gain_db or 0.0) * 10.0)))))
            self.reverb_wet_slider.setValue(max(0, min(30, int(round(float(track.reverb_wet if track.reverb_wet is not None else 0.12) * 100.0)))))
        finally:
            self._syncing_remix_ui = False
        self._update_remix_value_labels()
        if track.can_remix:
            rev = int(track.mix_rev or 0)
            rev_note = f"（当前混音版 r{rev}）" if rev > 0 else ""
            self.remix_hint_label.setText(f"拖动滑块后点「应用混音」约 0.1 秒纯 CPU 即时生效，零显存占用{rev_note}。")
        else:
            self.remix_hint_label.setText("提示：旧曲目若尚未留存干声缓存，可先「调音重练」一次后再实时微调混音。")

    def _update_remix_value_labels(self, *_args) -> None:
        v_db = self.vocal_gain_slider.value() / 10.0
        i_db = self.inst_gain_slider.value() / 10.0
        r_pct = self.reverb_wet_slider.value()
        self.vocal_gain_value_label.setText(f"{v_db:+.1f} dB")
        self.inst_gain_value_label.setText(f"{i_db:+.1f} dB")
        self.reverb_wet_value_label.setText(f"{r_pct}%")

    def _on_remix_toggled(self, checked: bool) -> None:
        self.remix_panel.setVisible(bool(checked))
        self.remix_toggle_btn.setText("调音台微调 ▴" if checked else "调音台微调 ▾")

    def _on_remix_reset_clicked(self) -> None:
        self.vocal_gain_slider.setValue(0)
        self.inst_gain_slider.setValue(0)
        self.reverb_wet_slider.setValue(12)
        self._update_remix_value_labels()

    def _on_remix_apply_clicked(self) -> None:
        track = self._selected_track()
        if track is None or self.cover_manager is None or not hasattr(self.cover_manager, "remix_track"):
            return
        v_db = round(self.vocal_gain_slider.value() / 10.0, 2)
        i_db = round(self.inst_gain_slider.value() / 10.0, 2)
        r_wet = round(self.reverb_wet_slider.value() / 100.0, 4)
        self.remix_apply_btn.setEnabled(False)
        self.status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        self.status_label.setText(f"正在为《{track.title}》执行 0.1s 实时混音微调…")
        ok, err = self.cover_manager.remix_track(
            track.id,
            vocal_gain_db=v_db,
            inst_gain_db=i_db,
            reverb_wet=r_wet,
        )
        if not ok:
            self.remix_apply_btn.setEnabled(True)
            self.status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
            self.status_label.setText(err or "实时混音微调提交失败")

    def on_remix_finished(self, track: CoverTrack) -> None:
        self.remix_apply_btn.setEnabled(True)
        self.status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        rev = int(track.mix_rev or 0)
        self.status_label.setText(f"《{track.title}》混音微调已生效（r{rev}），点「唱这首」立即试听♪")
        self.refresh()
        self.remix_applied.emit(track)

    def on_remix_failed(self, error: str) -> None:
        self.remix_apply_btn.setEnabled(True)
        self.status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
        self.status_label.setText(str(error or "实时混音微调失败"))

    def _on_cancel_job_clicked(self) -> None:
        if self.cover_manager is None or not hasattr(self.cover_manager, "cancel_active_job"):
            return
        self.cancel_job_btn.setEnabled(False)
        ok, msg = self.cover_manager.cancel_active_job()
        self.status_label.setStyleSheet("color: #6f8a83; font-size: 12px;")
        self.status_label.setText(msg or ("正在取消练歌…" if ok else "当前没有活动练歌任务"))
        if not ok:
            self.job_banner.hide()

    def _on_recommend_retrain_clicked(self) -> None:
        track = self._selected_track()
        if track is None or track.recommended_pitch is None:
            return
        if not track.source_exists():
            self.status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
            self.status_label.setText("原始音频已不可用，请重新录制或导入后再移调重练。")
            return
        data = track.to_dict()
        data["pitch_shift"] = int(track.recommended_pitch)
        self.retrain_requested.emit(CoverTrack(**data))

    def on_job_status_changed(self, _job_id: str, progress: int, label: str) -> None:
        pct = max(0, min(100, int(progress or 0)))
        self.job_stage_label.setText(f"{label}（{pct}%）")
        self.job_progress_bar.setValue(pct)
        self.cancel_job_btn.setEnabled(True)
        self.job_banner.setVisible(True)

    def on_job_finished(self, track: CoverTrack) -> None:
        self.job_progress_bar.setValue(0)
        self.job_stage_label.setText("")
        self.cancel_job_btn.setEnabled(False)
        self.job_banner.hide()
        title = track.title
        self.status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        self.status_label.setText(f"新曲《{title}》已收入歌单，双击即可让 Miku 唱给你听♪")
        self.refresh()

    def on_job_failed(self, error: str) -> None:
        self.job_banner.hide()
        self.status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
        self.status_label.setText(str(error or "练歌失败"))

    def on_job_cancelled(self, msg: str = "") -> None:
        self.job_banner.hide()
        self.status_label.setStyleSheet("color: #6f8a83; font-size: 12px;")
        self.status_label.setText(str(msg or "已取消当前练歌任务并释放显存。"))

    def _on_item_double_clicked(self, _item) -> None:
        self._on_play_clicked()

    def _on_play_clicked(self) -> None:
        track = self._selected_track()
        if track is None:
            return
        if not track.audio_exists():
            self.status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
            self.status_label.setText("找不到该曲目的成品音频文件，可能已被移动或删除。")
            return
        self.status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
        self.status_label.setText(f"♪ 正在让 Miku 唱《{track.title}》…")
        self.play_requested.emit(track)

    def _on_fav_clicked(self) -> None:
        track = self._selected_track()
        if track is None or self.cover_manager is None:
            return
        updated = self.cover_manager.store.toggle_favorite(track.id)
        if updated is not None:
            self.cover_manager.library_changed.emit()
            self.status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
            self.status_label.setText(f"已{'收藏置顶' if updated.favorite else '取消收藏'}《{updated.title}》。")

    def _on_rename_clicked(self) -> None:
        track = self._selected_track()
        if track is None or self.cover_manager is None:
            return
        new_title, ok = QInputDialog.getText(self, "重命名翻唱", "输入新的歌曲名称：", text=track.title)
        if not ok or not new_title.strip():
            return
        updated = self.cover_manager.store.rename_track(track.id, new_title.strip())
        if updated is not None:
            self.cover_manager.library_changed.emit()
            self.status_label.setStyleSheet("color: #2b7a5a; font-size: 12px;")
            self.status_label.setText(f"已重命名为《{updated.title}》。")

    def _on_retrain_clicked(self) -> None:
        track = self._selected_track()
        if track is None:
            return
        if not track.source_exists():
            self.status_label.setStyleSheet("color: #c84b28; font-size: 12px;")
            self.status_label.setText("原始音频已不可用，请重新录制或导入后再移调重练。")
            return
        self.retrain_requested.emit(track)

    def _on_delete_clicked(self) -> None:
        track = self._selected_track()
        if track is None or self.cover_manager is None:
            return
        res = QMessageBox.question(
            self,
            "删除翻唱曲目",
            f"确定从歌单中移除《{track.title}》吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if res != QMessageBox.Yes:
            return
        # 删除文件前先同步通知上层停播同 ID 曲目并释放音频句柄
        self.track_deleting.emit(track.id)
        if callable(self._on_before_delete_track):
            try:
                self._on_before_delete_track(track.id)
            except Exception as exc:
                log_exception_throttled("sing_cover_ui", "before_delete_track", exc, context="删除翻唱曲目前置回调异常")
        if self.cover_manager.store.delete_track(track.id, delete_files=True):
            self.cover_manager.library_changed.emit()
            self.status_label.setStyleSheet("color: #6f8a83; font-size: 12px;")
            self.status_label.setText(f"已从歌单移除《{track.title}》。")

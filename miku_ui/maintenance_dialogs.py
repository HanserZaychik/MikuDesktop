# -*- coding: utf-8 -*-
"""运维双闭环宣纸青绿对话框：伴侣档案备份/跨机迁徙（D9=A）与应用内增量补丁自更新。

排版规范：
- 严格遵循四层语义字体体系（功能区统一 `ui_sans_font` + 数字统计位 `tabular_num_font`），整数 px；
- 紧凑宣纸青绿风格，最小窗宽 <= 440px 且零水平溢出；
- 严禁任何按钮、标签或菜单项尾部带省略号。
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app_paths import app_root
from miku_core.app_meta import APP_SEMVER, APP_VERSION
from miku_core.in_app_updater import (
    PatchInspectionResult,
    inspect_patch_zip,
    stage_and_launch_patch,
)
from miku_core.profile_backup import (
    ProfileBackupInfo,
    ProfileExportResult,
    ProfileRestoreResult,
    estimate_backup_sizes,
    export_profile_backup,
    import_profile_backup,
    inspect_profile_backup,
)
from miku_core.version_check import (
    PatchDownloadResult,
    VersionCheckResult,
    download_verified_patch,
    fetch_latest_release,
    is_version_ignored,
    validate_github_repo,
    validate_update_url,
)
from miku_fonts import (
    TYPE_SCALE,
    tabular_num_font,
    ui_sans_css_font_stack,
    ui_sans_font,
)

_SECRET_LABELS = {
    "api_key": "对话 API Key",
    "tts_api_key": "语音合成（TTS）API Key",
    "asr_api_key": "语音识别（ASR）API Key",
}


def _build_dialog_stylesheet() -> str:
    sans_css = ui_sans_css_font_stack()
    return f"""
QDialog#profileBackupDialog, QDialog#patchUpdaterDialog {{
    background: #f5faf7;
    color: #24443f;
    font-family: {sans_css};
    font-size: 13px;
}}
QFrame#maintCard {{
    background: #ffffff;
    border: 1px solid #dceae2;
    border-radius: 12px;
}}
QFrame#maintNotice {{
    background: #edf7f2;
    border: 1px solid #c8e2d6;
    border-radius: 10px;
}}
QFrame#maintWarnBanner {{
    background: #fff7e6;
    border: 1px solid #e7cf9a;
    border-radius: 10px;
}}
QLabel#maintTitle {{
    color: #1f5a4d;
    font-size: 17px;
    font-weight: 700;
}}
QLabel#maintLead {{
    color: #5b7c73;
    font-size: 12px;
}}
QLabel#maintSection {{
    color: #276154;
    font-size: 13px;
    font-weight: 700;
}}
QLabel#maintStatValue {{
    color: #1e5b4d;
    font-size: 14px;
    font-weight: 700;
}}
QLabel#maintMuted {{
    color: #628077;
    font-size: 12px;
}}
QLabel#maintStatus {{
    color: #245a4d;
    font-size: 12px;
}}
QLabel#maintError {{
    color: #a13f34;
    font-size: 12px;
}}
QCheckBox#maintCheck {{
    color: #24443f;
    font-size: 13px;
    spacing: 7px;
}}
QPushButton {{
    background: #e6f1ea;
    border: 1px solid #cfe2d8;
    border-radius: 9px;
    padding: 7px 12px;
    color: #24443f;
    font-size: 13px;
}}
QPushButton:hover {{
    background: #d7e9dd;
    border-color: #9ec8b8;
}}
QPushButton#primaryBtn {{
    background: #397e6e;
    border: 1px solid #2f6c5d;
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#primaryBtn:hover {{
    background: #2f6c5d;
}}
QPushButton#primaryBtn:disabled {{
    background: #c6dbd2;
    border-color: #b7cfc5;
    color: #f4faf7;
}}
QPushButton:disabled {{
    background: #e3ece7;
    border-color: #d6e2dc;
    color: #8fa69d;
}}
"""


def _format_size_mb(byte_count: int) -> str:
    size = max(0, int(byte_count))
    if size == 0:
        return "0.0 MB"
    mb = size / (1024.0 * 1024.0)
    if mb < 0.1:
        return "0.1 MB"
    return f"{mb:.1f} MB"


def _format_size_human(byte_count: int) -> str:
    size = max(0, int(byte_count))
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024.0:.1f} KB"
    return f"{size / (1024.0 * 1024.0):.1f} MB"


def _apply_window_icon(dialog: QDialog) -> None:
    ico_path = app_root() / "assets" / "miku.ico"
    if ico_path.is_file():
        ico = QIcon(str(ico_path))
        if not ico.isNull():
            dialog.setWindowIcon(ico)


class ProfileBackupDialog(QDialog):
    """一键个人伴侣档案备份与跨机迁徙对话框（紧凑 440px，D9=A）。"""

    def __init__(
        self,
        data_dir: Path | str,
        parent: QWidget | None = None,
        *,
        on_restored: Callable[[ProfileRestoreResult], None] | None = None,
        app_version: str | None = None,
    ):
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.on_restored = on_restored
        self.app_version = str(app_version or APP_VERSION)
        self._last_estimate: dict[str, int] = {
            "core_bytes": 0,
            "media_bytes": 0,
            "core_files": 0,
            "media_files": 0,
        }
        self.last_export_result: ProfileExportResult | None = None
        self.last_restore_result: ProfileRestoreResult | None = None

        self.setObjectName("profileBackupDialog")
        self.setWindowTitle("伴侣档案备份与迁徙")
        self.setStyleSheet(_build_dialog_stylesheet())
        self.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.setMinimumWidth(416)
        self.setMinimumHeight(458)
        self.resize(440, 476)
        _apply_window_icon(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 14)
        outer.setSpacing(10)

        # 顶栏标题与简述
        title = QLabel("伴侣档案备份与跨机迁徙")
        title.setObjectName("maintTitle")
        title.setFont(ui_sans_font(TYPE_SCALE["lead"], bold=True))
        title.setWordWrap(True)
        outer.addWidget(title)

        lead = QLabel(
            "打包手账、聊天归档、花间图鉴、周记、花笺、日程、自定义白噪音与偏好设置；"
            "本机加密 API 密钥导出时将自动脱敏。"
        )
        lead.setObjectName("maintLead")
        lead.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        lead.setWordWrap(True)
        outer.addWidget(lead)

        # 卡片 1：实时体积估算 + D9=A 媒体复选框
        est_card = QFrame()
        est_card.setObjectName("maintCard")
        est_layout = QVBoxLayout(est_card)
        est_layout.setContentsMargins(14, 12, 14, 12)
        est_layout.setSpacing(8)

        sec1 = QLabel("备份内容与预估体积")
        sec1.setObjectName("maintSection")
        sec1.setFont(ui_sans_font(TYPE_SCALE["body"], bold=True))
        est_layout.addWidget(sec1)

        core_row = QHBoxLayout()
        core_row.setContentsMargins(0, 0, 0, 0)
        core_row.setSpacing(8)
        core_desc = QLabel("核心档案（手账、聊天、图鉴、周记、花笺、日程与设置）")
        core_desc.setObjectName("maintMuted")
        core_desc.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        core_desc.setWordWrap(True)
        core_desc.setMinimumHeight(32)
        core_desc.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.core_size_label = QLabel("0 B")
        self.core_size_label.setObjectName("maintStatValue")
        self.core_size_label.setFont(tabular_num_font(TYPE_SCALE["body"], bold=True))
        self.core_size_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        core_row.addWidget(core_desc, 1)
        core_row.addWidget(self.core_size_label)
        est_layout.addLayout(core_row)

        self.core_count_label = QLabel("共 0 个核心文件")
        self.core_count_label.setObjectName("maintMuted")
        self.core_count_label.setFont(tabular_num_font(TYPE_SCALE["caption"]))
        est_layout.addWidget(self.core_count_label)

        # D9=A 默认不勾选的可选媒体复选框
        self.include_media_checkbox = QCheckBox("同时备份本地表情包与翻唱成品库（预估 +0.0 MB）")
        self.include_media_checkbox.setObjectName("maintCheck")
        self.include_media_checkbox.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.include_media_checkbox.setMinimumHeight(24)
        self.include_media_checkbox.setChecked(False)
        self.include_media_checkbox.toggled.connect(self._update_total_preview_label)
        est_layout.addWidget(self.include_media_checkbox)

        self.total_preview_label = QLabel("本次导出预计总计：0 B")
        self.total_preview_label.setObjectName("maintMuted")
        self.total_preview_label.setFont(tabular_num_font(TYPE_SCALE["caption"]))
        self.total_preview_label.setWordWrap(True)
        est_layout.addWidget(self.total_preview_label)

        outer.addWidget(est_card)

        # 卡片 2：一键导出与导入操作
        action_card = QFrame()
        action_card.setObjectName("maintCard")
        action_layout = QVBoxLayout(action_card)
        action_layout.setContentsMargins(14, 12, 14, 12)
        action_layout.setSpacing(8)

        sec2 = QLabel("档案导出与还原")
        sec2.setObjectName("maintSection")
        sec2.setFont(ui_sans_font(TYPE_SCALE["body"], bold=True))
        action_layout.addWidget(sec2)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(8)

        self.export_button = QPushButton("导出伴侣档案")
        self.export_button.setObjectName("primaryBtn")
        self.export_button.setFont(ui_sans_font(TYPE_SCALE["body"], bold=True))
        self.export_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.export_button.clicked.connect(self._on_export_clicked)

        self.import_button = QPushButton("导入并还原档案")
        self.import_button.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.import_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.import_button.clicked.connect(self._on_import_clicked)

        btn_row.addWidget(self.export_button, 1)
        btn_row.addWidget(self.import_button, 1)
        action_layout.addLayout(btn_row)

        safe_note = QLabel("导入前将自动校验全部文件 SHA-256 完整性，失败时自动回滚至原状。")
        safe_note.setObjectName("maintMuted")
        safe_note.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        safe_note.setWordWrap(True)
        action_layout.addWidget(safe_note)

        outer.addWidget(action_card)

        # 状态回显区
        status_box = QFrame()
        status_box.setObjectName("maintNotice")
        status_layout = QVBoxLayout(status_box)
        status_layout.setContentsMargins(12, 10, 12, 10)
        self.status_label = QLabel("就绪：可随时导出轻量档案用于本机备份或跨电脑迁徙。")
        self.status_label.setObjectName("maintStatus")
        self.status_label.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.status_label.setWordWrap(True)
        status_layout.addWidget(self.status_label)
        outer.addWidget(status_box)

        # 底栏关闭按钮
        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 2, 0, 0)
        bottom_row.addStretch(1)
        self.close_button = QPushButton("关闭")
        self.close_button.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.close_button.clicked.connect(self.accept)
        bottom_row.addWidget(self.close_button)
        outer.addLayout(bottom_row)

        self.refresh_estimates()

    def refresh_estimates(self) -> dict[str, int]:
        """重新扫描数据目录并刷新界面预估体积。"""
        est = estimate_backup_sizes(self.data_dir)
        self._last_estimate = est
        self.core_size_label.setText(_format_size_human(est["core_bytes"]))
        self.core_count_label.setText(f"共 {est['core_files']} 个核心档案文件")
        media_mb = _format_size_mb(est["media_bytes"])
        self.include_media_checkbox.setText(
            f"同时备份本地表情包与翻唱成品库（预估 +{media_mb}）"
        )
        self._update_total_preview_label()
        return est

    def _update_total_preview_label(self) -> None:
        include_media = self.include_media_checkbox.isChecked()
        total_b = self._last_estimate["core_bytes"] + (
            self._last_estimate["media_bytes"] if include_media else 0
        )
        total_n = self._last_estimate["core_files"] + (
            self._last_estimate["media_files"] if include_media else 0
        )
        scope = "核心档案 + 表情包与翻唱库" if include_media else "轻量核心档案"
        self.total_preview_label.setText(
            f"本次导出范围：{scope}（{total_n} 个文件，预计 {_format_size_human(total_b)}）"
        )

    def _set_status(self, message: str, *, is_error: bool = False) -> None:
        self.status_label.setObjectName("maintError" if is_error else "maintStatus")
        self.status_label.setText(message)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def export_to_path(self, dest_zip: Path | str) -> ProfileExportResult | None:
        """执行伴侣档案导出并刷新状态提示。"""
        target = Path(dest_zip)
        if target.suffix.lower() != ".zip":
            target = target.with_suffix(".zip")
        try:
            res = export_profile_backup(
                self.data_dir,
                target,
                include_media=self.include_media_checkbox.isChecked(),
                app_version=self.app_version,
            )
        except Exception as exc:
            self._set_status(f"导出伴侣档案失败：{exc}", is_error=True)
            return None

        self.last_export_result = res
        stripped_note = (
            f"已自动脱敏 {len(res.stripped_secret_keys)} 项本机加密密钥"
            if res.stripped_secret_keys
            else "已确认未包含本机加密密钥明文"
        )
        self._set_status(
            f"导出成功：{res.dest_zip}\n"
            f"共打包 {res.file_count} 个文件（{_format_size_human(res.zip_bytes)}），{stripped_note}。"
        )
        return res

    def _confirm_restore_default(self, info: ProfileBackupInfo) -> bool:
        keys_text = (
            "、".join(_SECRET_LABELS.get(k, k) for k in info.stripped_secret_keys)
            if info.stripped_secret_keys
            else "无（无需重配密钥）"
        )
        media_text = "包含本地表情包与翻唱成品库" if info.include_media else "仅核心伴侣档案"
        prompt = (
            f"即将从此备份还原伴侣档案并覆盖当前数据：\n\n"
            f"来源版本：{info.app_version or '未知'}\n"
            f"创建时间：{info.created_at or '未知'}\n"
            f"归档范围：{media_text}（{info.file_count} 个文件，{_format_size_human(info.total_bytes)}）\n"
            f"还原后需重新配置的密钥：{keys_text}\n\n"
            f"确定继续还原吗？"
        )
        reply = QMessageBox.question(
            self,
            "确认导入并还原伴侣档案",
            prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def import_from_path(
        self,
        zip_path: Path | str,
        *,
        confirm_fn: Callable[[ProfileBackupInfo], bool] | None = None,
    ) -> ProfileRestoreResult | None:
        """先预检备份包，经二次确认后执行原子还原并触发回调。"""
        info = inspect_profile_backup(zip_path)
        if not info.ok:
            self._set_status(f"备份包校验未通过：{info.error}", is_error=True)
            return None

        asker = confirm_fn if confirm_fn is not None else self._confirm_restore_default
        if not asker(info):
            self._set_status("已取消导入，当前伴侣档案未发生任何变动。")
            return None

        try:
            result = import_profile_backup(zip_path, self.data_dir)
        except Exception as exc:
            self._set_status(f"还原失败：{exc}", is_error=True)
            return None

        self.last_restore_result = result
        self.refresh_estimates()
        self._set_status(
            f"还原成功（来源版本 {result.app_version or '未知'}，共 {len(result.restored_files)} 个文件）。\n"
            f"{result.reconfig_hint}"
        )
        if callable(self.on_restored):
            self.on_restored(result)
        return result

    def _on_export_clicked(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"MikuDesktop_Profile_{self.app_version}_{stamp}.zip"
        desktop = Path.home() / "Desktop"
        start_dir = desktop if desktop.is_dir() else Path.home()
        selected, _ = QFileDialog.getSaveFileName(
            self,
            "保存伴侣档案备份包",
            str(start_dir / default_name),
            "伴侣档案压缩包 (*.zip)",
        )
        if not selected:
            return
        self.export_to_path(Path(selected))

    def _on_import_clicked(self) -> None:
        desktop = Path.home() / "Desktop"
        start_dir = desktop if desktop.is_dir() else Path.home()
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择要还原的伴侣档案压缩包",
            str(start_dir),
            "伴侣档案压缩包 (*.zip)",
        )
        if not selected:
            return
        self.import_from_path(Path(selected))


class PatchUpdaterDialog(QDialog):
    """应用内增量补丁安全自更新与轻量版本检测对话框（紧凑 440px，源码模式严格置灰拦截）。"""

    _version_check_finished = Signal(object)
    _patch_download_progress = Signal(int, int)
    _patch_download_finished = Signal(object)

    def __init__(
        self,
        app_dir: Path | str,
        data_dir: Path | str,
        *,
        is_frozen: bool | None = None,
        parent: QWidget | None = None,
        on_ready_to_quit: Callable[[], None] | None = None,
        spawn_fn=None,
        settings: dict | None = None,
        on_settings_changed: Callable[[dict], None] | None = None,
        offline: bool = False,
        smoke_test: bool = False,
        version_fetcher: Callable[..., VersionCheckResult] | None = None,
        url_opener: Callable[[str], bool] | None = None,
        patch_downloader: Callable[..., PatchDownloadResult] | None = None,
    ):
        super().__init__(parent)
        self.app_dir = Path(app_dir)
        self.data_dir = Path(data_dir)
        self.is_frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
        self.on_ready_to_quit = on_ready_to_quit
        self._spawn_fn = spawn_fn
        self._settings: dict = settings if isinstance(settings, dict) else {}
        self.on_settings_changed = on_settings_changed
        self.offline = bool(offline)
        self.smoke_test = bool(smoke_test)
        self._version_fetcher = version_fetcher
        self._url_opener = url_opener
        self._patch_downloader = patch_downloader
        self.selected_zip: Path | None = None
        self.last_inspection: PatchInspectionResult | None = None
        self.last_version_check: VersionCheckResult | None = None
        self.last_patch_download: PatchDownloadResult | None = None
        self._check_in_progress = False
        self._download_in_progress = False
        self._download_cancel_event = threading.Event()
        self._closed = False
        self._latest_release_url = ""
        self._latest_version_tag = ""
        self._latest_patch_url = ""
        self._latest_patch_sha256 = ""

        self._version_check_finished.connect(self._on_version_check_finished)
        self._patch_download_progress.connect(self._on_patch_download_progress)
        self._patch_download_finished.connect(self._on_patch_download_finished)

        self.setObjectName("patchUpdaterDialog")
        self.setWindowTitle("应用内增量补丁更新")
        self.setStyleSheet(_build_dialog_stylesheet())
        self.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.setMinimumWidth(416)
        self.resize(440, 520)
        _apply_window_icon(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 14)
        outer.setSpacing(10)

        title = QLabel("应用内增量补丁更新")
        title.setObjectName("maintTitle")
        title.setFont(ui_sans_font(TYPE_SCALE["lead"], bold=True))
        outer.addWidget(title)

        ver_row = QHBoxLayout()
        ver_row.setContentsMargins(0, 0, 0, 0)
        ver_row.setSpacing(8)
        mode_tag = "便携版 EXE" if self.is_frozen else "源码开发模式"
        self.version_label = QLabel(f"当前版本：{APP_VERSION}（{mode_tag}）")
        self.version_label.setObjectName("maintMuted")
        self.version_label.setFont(tabular_num_font(TYPE_SCALE["caption"]))
        self.version_label.setWordWrap(True)
        ver_row.addWidget(self.version_label, 1)
        outer.addLayout(ver_row)

        # 源码开发模式提示横幅
        self.source_banner = QFrame()
        self.source_banner.setObjectName("maintWarnBanner")
        sb_layout = QVBoxLayout(self.source_banner)
        sb_layout.setContentsMargins(12, 9, 12, 9)
        self.source_banner_label = QLabel(
            "当前为源码开发运行模式，应用内补丁更新仅适用于便携版 EXE，请使用 git 更新源码。"
        )
        self.source_banner_label.setObjectName("maintMuted")
        self.source_banner_label.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.source_banner_label.setWordWrap(True)
        sb_layout.addWidget(self.source_banner_label)
        self.source_banner.setVisible(not self.is_frozen)
        outer.addWidget(self.source_banner)

        # 顶部紧凑卡片：轻量无感版本检测（D9=A，默认关闭自动周检）
        self.version_card = QFrame()
        self.version_card.setObjectName("maintCard")
        vc_layout = QVBoxLayout(self.version_card)
        vc_layout.setContentsMargins(14, 10, 14, 10)
        vc_layout.setSpacing(6)

        vc_header = QHBoxLayout()
        vc_header.setContentsMargins(0, 0, 0, 0)
        vc_header.setSpacing(8)
        vc_sec = QLabel("版本检测")
        vc_sec.setObjectName("maintSection")
        vc_sec.setFont(ui_sans_font(TYPE_SCALE["body"], bold=True))
        self.check_update_button = QPushButton("检查新版本")
        self.check_update_button.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.check_update_button.clicked.connect(self.start_version_check)
        self.toggle_source_button = QPushButton("配置更新源")
        self.toggle_source_button.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.toggle_source_button.setCheckable(True)
        self.toggle_source_button.toggled.connect(self._on_toggle_source_panel)
        vc_header.addWidget(vc_sec, 1)
        vc_header.addWidget(self.toggle_source_button)
        vc_header.addWidget(self.check_update_button)
        vc_layout.addLayout(vc_header)

        self.auto_check_checkbox = QCheckBox("每周静默检查一次更新（仅轻提示）")
        self.auto_check_checkbox.setObjectName("maintCheck")
        self.auto_check_checkbox.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.auto_check_checkbox.setChecked(bool(self._settings.get("update_check_auto", False)))
        self.auto_check_checkbox.toggled.connect(self._on_auto_check_toggled)
        vc_layout.addWidget(self.auto_check_checkbox)

        # 默认折叠的紧凑更新源配置区（440px 零横向溢出）
        self.source_config_box = QFrame()
        self.source_config_box.setObjectName("maintNotice")
        sc_layout = QVBoxLayout(self.source_config_box)
        sc_layout.setContentsMargins(10, 8, 10, 8)
        sc_layout.setSpacing(6)

        repo_row = QHBoxLayout()
        repo_row.setContentsMargins(0, 0, 0, 0)
        repo_row.setSpacing(6)
        repo_lbl = QLabel("GitHub 仓库")
        repo_lbl.setObjectName("maintMuted")
        repo_lbl.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.update_repo_edit = QLineEdit(str(self._settings.get("update_repo") or ""))
        self.update_repo_edit.setPlaceholderText("owner/repo（留空表示不外联）")
        self.update_repo_edit.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        repo_row.addWidget(repo_lbl)
        repo_row.addWidget(self.update_repo_edit, 1)
        sc_layout.addLayout(repo_row)

        feed_row = QHBoxLayout()
        feed_row.setContentsMargins(0, 0, 0, 0)
        feed_row.setSpacing(6)
        feed_lbl = QLabel("静态源 URL")
        feed_lbl.setObjectName("maintMuted")
        feed_lbl.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.update_feed_edit = QLineEdit(str(self._settings.get("update_feed_url") or ""))
        self.update_feed_edit.setPlaceholderText("https://example.com/latest.json（可选）")
        self.update_feed_edit.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        feed_row.addWidget(feed_lbl)
        feed_row.addWidget(self.update_feed_edit, 1)
        sc_layout.addLayout(feed_row)

        sc_btn_row = QHBoxLayout()
        sc_btn_row.setContentsMargins(0, 0, 0, 0)
        sc_btn_row.setSpacing(8)
        self.source_hint_label = QLabel("留空时严格零外联，仅使用本地补丁。")
        self.source_hint_label.setObjectName("maintMuted")
        self.source_hint_label.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.source_hint_label.setWordWrap(True)
        self.save_source_button = QPushButton("保存更新源")
        self.save_source_button.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.save_source_button.clicked.connect(self._on_save_source_clicked)
        sc_btn_row.addWidget(self.source_hint_label, 1)
        sc_btn_row.addWidget(self.save_source_button)
        sc_layout.addLayout(sc_btn_row)

        self.source_config_box.setVisible(False)
        vc_layout.addWidget(self.source_config_box)

        self.update_result_label = QLabel(
            "点击「检查新版本」手动检测，未配置在线源时可直接导入本地补丁包。"
        )
        self.update_result_label.setObjectName("maintMuted")
        self.update_result_label.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.update_result_label.setWordWrap(True)
        vc_layout.addWidget(self.update_result_label)

        self.update_actions_bar = QWidget()
        ua_layout = QHBoxLayout(self.update_actions_bar)
        ua_layout.setContentsMargins(0, 2, 0, 0)
        ua_layout.setSpacing(6)
        self.download_patch_button = QPushButton("下载并校验补丁")
        self.download_patch_button.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.download_patch_button.clicked.connect(self.start_patch_download)
        self.download_patch_button.setVisible(False)
        self.open_release_button = QPushButton("前往发布页")
        self.open_release_button.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.open_release_button.clicked.connect(self._on_open_release_clicked)
        self.ignore_version_button = QPushButton("忽略此版本")
        self.ignore_version_button.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.ignore_version_button.clicked.connect(self._on_ignore_version_clicked)
        ua_layout.addWidget(self.download_patch_button)
        ua_layout.addWidget(self.open_release_button)
        ua_layout.addWidget(self.ignore_version_button)
        ua_layout.addStretch(1)
        self.update_actions_bar.setVisible(False)
        vc_layout.addWidget(self.update_actions_bar)

        self.download_progress_row = QWidget()
        dp_layout = QHBoxLayout(self.download_progress_row)
        dp_layout.setContentsMargins(0, 2, 0, 0)
        dp_layout.setSpacing(6)
        self.download_progress_bar = QProgressBar()
        self.download_progress_bar.setRange(0, 100)
        self.download_progress_bar.setValue(0)
        self.download_progress_bar.setTextVisible(True)
        self.download_progress_bar.setFixedHeight(18)
        self.cancel_download_button = QPushButton("取消下载")
        self.cancel_download_button.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.cancel_download_button.clicked.connect(self.cancel_patch_download)
        dp_layout.addWidget(self.download_progress_bar, 1)
        dp_layout.addWidget(self.cancel_download_button)
        self.download_progress_row.setVisible(False)
        vc_layout.addWidget(self.download_progress_row)

        outer.addWidget(self.version_card)

        # 卡片 1：补丁包选择与预览
        card = QFrame()
        card.setObjectName("maintCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)

        pick_row = QHBoxLayout()
        pick_row.setContentsMargins(0, 0, 0, 0)
        pick_row.setSpacing(8)
        sec = QLabel("增量补丁包（.zip）")
        sec.setObjectName("maintSection")
        sec.setFont(ui_sans_font(TYPE_SCALE["body"], bold=True))
        self.select_button = QPushButton("选择增量补丁包")
        self.select_button.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.select_button.clicked.connect(self._on_select_clicked)
        pick_row.addWidget(sec, 1)
        pick_row.addWidget(self.select_button)
        card_layout.addLayout(pick_row)

        self.path_label = QLabel("尚未选择补丁包")
        self.path_label.setObjectName("maintMuted")
        self.path_label.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.path_label.setWordWrap(True)
        card_layout.addWidget(self.path_label)

        self.summary_label = QLabel("变更概览：待校验")
        self.summary_label.setObjectName("maintStatValue")
        self.summary_label.setFont(tabular_num_font(TYPE_SCALE["body"], bold=True))
        self.summary_label.setWordWrap(True)
        card_layout.addWidget(self.summary_label)

        guard_note = QLabel(
            "安全守卫：自动校验全部文件 SHA-256 与基线版本，严禁触碰 data/ 个人档案，失败将自动回滚。"
        )
        guard_note.setObjectName("maintMuted")
        guard_note.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        guard_note.setWordWrap(True)
        card_layout.addWidget(guard_note)

        outer.addWidget(card)

        # 状态提示框
        status_box = QFrame()
        status_box.setObjectName("maintNotice")
        status_layout = QVBoxLayout(status_box)
        status_layout.setContentsMargins(12, 10, 12, 10)
        self.status_label = QLabel(
            "请选择对应版本的官方增量补丁压缩包。"
            if self.is_frozen
            else "源码模式下已禁用补丁写入，保护开发目录零误覆写。"
        )
        self.status_label.setObjectName("maintStatus")
        self.status_label.setFont(ui_sans_font(TYPE_SCALE["caption"]))
        self.status_label.setWordWrap(True)
        status_layout.addWidget(self.status_label)
        outer.addWidget(status_box)

        # 底部按钮行
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 2, 0, 0)
        bottom.setSpacing(8)
        self.apply_button = QPushButton("开始更新并重启")
        self.apply_button.setObjectName("primaryBtn")
        self.apply_button.setFont(ui_sans_font(TYPE_SCALE["body"], bold=True))
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._on_apply_clicked)

        self.close_button = QPushButton("关闭")
        self.close_button.setFont(ui_sans_font(TYPE_SCALE["body"]))
        self.close_button.clicked.connect(self.reject)

        bottom.addWidget(self.apply_button, 1)
        bottom.addWidget(self.close_button)
        outer.addLayout(bottom)

        if not self.is_frozen:
            self.select_button.setEnabled(False)
            self.apply_button.setEnabled(False)

    def _set_status(self, message: str, *, is_error: bool = False) -> None:
        self.status_label.setObjectName("maintError" if is_error else "maintStatus")
        self.status_label.setText(message)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _emit_settings_update(self, updates: dict) -> None:
        if not isinstance(updates, dict) or not updates:
            return
        self._settings.update(updates)
        if callable(self.on_settings_changed):
            self.on_settings_changed(dict(updates))

    def _on_auto_check_toggled(self, checked: bool) -> None:
        self._emit_settings_update({"update_check_auto": bool(checked)})

    def _on_toggle_source_panel(self, checked: bool) -> None:
        self.source_config_box.setVisible(bool(checked))

    def _on_save_source_clicked(self) -> None:
        repo = self.update_repo_edit.text().strip()
        feed_url = self.update_feed_edit.text().strip()
        if repo:
            ok_repo, reason = validate_github_repo(repo)
            if not ok_repo:
                self.source_hint_label.setText(reason)
                return
        if feed_url:
            ok_url, reason = validate_update_url(feed_url)
            if not ok_url:
                self.source_hint_label.setText(reason)
                return
        self._emit_settings_update({"update_repo": repo, "update_feed_url": feed_url})
        if repo or feed_url:
            self.source_hint_label.setText("已保存更新源配置，点击「检查新版本」立即生效。")
        else:
            self.source_hint_label.setText("已清空在线更新源，将保持零外联。")

    def closeEvent(self, event) -> None:
        self._closed = True
        self._download_cancel_event.set()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._closed = True
        self._download_cancel_event.set()
        super().done(result)

    def start_version_check(self) -> None:
        """在后台守护线程中异步检查最新版本，通过 Qt 信号回主线程刷新，绝不阻塞 UI。"""
        if self._check_in_progress:
            return
        self._check_in_progress = True
        self.check_update_button.setEnabled(False)
        self.check_update_button.setText("正在检查")
        self.update_result_label.setText("正在检查公开版本信息，请稍候。")
        self.update_actions_bar.setVisible(False)

        repo = str(self._settings.get("update_repo") or "").strip()
        feed_url = str(self._settings.get("update_feed_url") or "").strip()
        fetcher = self._version_fetcher or fetch_latest_release

        def _worker() -> None:
            try:
                result = fetcher(
                    repo=repo,
                    feed_url=feed_url,
                    current_version=APP_SEMVER,
                    offline=self.offline,
                    smoke_test=self.smoke_test,
                )
            except Exception as exc:
                result = VersionCheckResult(
                    ok=False,
                    has_update=False,
                    current_version=APP_SEMVER,
                    error=f"版本检测异常：{exc}",
                    checked_at=time.time(),
                    source="error",
                )
            if self._closed:
                return
            try:
                self._version_check_finished.emit(result)
            except RuntimeError:
                pass

        worker = threading.Thread(target=_worker, name="miku-version-check", daemon=True)
        worker.start()

    @staticmethod
    def _format_display_version(version: str) -> str:
        text = str(version or "").strip()
        if not text:
            return APP_VERSION
        return text if text.lower().startswith("v") else f"v{text}"

    def _on_version_check_finished(self, result: object) -> None:
        self._check_in_progress = False
        if self._closed:
            return
        self.check_update_button.setEnabled(True)
        self.check_update_button.setText("检查新版本")

        if not isinstance(result, VersionCheckResult):
            self.update_result_label.setText("未能解析版本检测结果，可直接选择本地补丁包更新。")
            self.update_actions_bar.setVisible(False)
            return

        self.last_version_check = result
        if not result.ok:
            self.update_result_label.setText(
                result.error or "暂未获取到在线版本信息，可直接导入本地增量补丁包。"
            )
            self.update_actions_bar.setVisible(False)
            return

        checked_ts = int(result.checked_at or time.time())
        if checked_ts > 0:
            self._emit_settings_update({"update_check_last_at": checked_ts})

        if result.has_update:
            ver_disp = self._format_display_version(result.latest_version)
            ignored = is_version_ignored(self._settings, result.latest_version)
            headline = f"发现新版本 {ver_disp}（已忽略）" if ignored else f"发现新版本 {ver_disp}"
            msg_parts = [f"{headline}：{result.notes_short}" if result.notes_short else headline]
            self._latest_release_url = result.release_url
            self._latest_version_tag = result.latest_version
            self._latest_patch_url = result.patch_url if (result.patch_url and validate_update_url(result.patch_url)[0]) else ""
            self._latest_patch_sha256 = str(result.patch_sha256 or "").strip().lower()
            can_download_patch = bool(
                self._latest_patch_url and len(self._latest_patch_sha256) == 64
            )
            if self._latest_patch_url and not can_download_patch:
                msg_parts.append("（发布源缺少补丁 SHA-256 校验值，已拒绝自动下载，请前往发布页手动核验）")
            self.update_result_label.setText("".join(msg_parts))
            has_url = bool(result.release_url and validate_update_url(result.release_url)[0])
            self.download_patch_button.setVisible(can_download_patch)
            self.download_patch_button.setEnabled(can_download_patch and not self._download_in_progress)
            self.open_release_button.setVisible(has_url)
            self.ignore_version_button.setVisible(not ignored)
            self.update_actions_bar.setVisible(can_download_patch or has_url or not ignored)
            return

        self._latest_release_url = ""
        self._latest_version_tag = ""
        self._latest_patch_url = ""
        self._latest_patch_sha256 = ""
        self.download_patch_button.setVisible(False)
        self.update_result_label.setText(f"当前已是最新版 {APP_VERSION}")
        self.update_actions_bar.setVisible(False)

    def start_patch_download(self) -> None:
        """在后台线程受控下载并校验整包 SHA-256，校验通过后自动衔接本地补丁预检。"""
        if self._download_in_progress:
            return
        if self.offline or self.smoke_test:
            self._set_status("当前处于离线或冒烟模式，无法在线下载补丁包。", is_error=True)
            return
        url = self._latest_patch_url.strip()
        sha = self._latest_patch_sha256.strip().lower()
        if not url or len(sha) != 64:
            self._set_status("安全拦截：缺少有效的补丁链接或 64 位 SHA-256 校验值，已拒绝下载。", is_error=True)
            return

        self._download_in_progress = True
        self._download_cancel_event.clear()
        self.download_patch_button.setEnabled(False)
        self.download_progress_bar.setRange(0, 100)
        self.download_progress_bar.setValue(0)
        self.download_progress_row.setVisible(True)
        self._set_status("正在安全下载增量补丁并计算整包 SHA-256。")
        downloader = self._patch_downloader or download_verified_patch

        def _on_prog(done_bytes: int, total_bytes: int) -> None:
            if self._closed:
                return
            try:
                self._patch_download_progress.emit(int(done_bytes), int(total_bytes))
            except RuntimeError:
                pass

        def _worker() -> None:
            try:
                dl_res = downloader(
                    url,
                    expected_sha256=sha,
                    on_progress=_on_prog,
                    cancel_check=self._download_cancel_event.is_set,
                )
            except Exception as exc:
                dl_res = PatchDownloadResult(ok=False, error=f"补丁下载异常：{exc}")
            if self._closed:
                return
            try:
                self._patch_download_finished.emit(dl_res)
            except RuntimeError:
                pass

        worker = threading.Thread(target=_worker, name="miku-patch-download", daemon=True)
        worker.start()

    def cancel_patch_download(self) -> None:
        if self._download_in_progress:
            self._download_cancel_event.set()
            self._set_status("正在取消补丁下载。")

    def _on_patch_download_progress(self, done_bytes: int, total_bytes: int) -> None:
        if self._closed:
            return
        if total_bytes > 0:
            pct = max(0, min(100, int(done_bytes * 100 // total_bytes)))
            self.download_progress_bar.setRange(0, 100)
            self.download_progress_bar.setValue(pct)
        else:
            self.download_progress_bar.setRange(0, 0)

    def _on_patch_download_finished(self, result: object) -> None:
        self._download_in_progress = False
        if self._closed:
            return
        self.download_progress_row.setVisible(False)
        self.download_progress_bar.setRange(0, 100)
        self.download_patch_button.setEnabled(bool(self._latest_patch_url and len(self._latest_patch_sha256) == 64))
        if not isinstance(result, PatchDownloadResult):
            self._set_status("补丁下载结果解析失败。", is_error=True)
            return
        self.last_patch_download = result
        if not result.ok or result.path is None:
            self._set_status(result.error or "补丁下载失败。", is_error=not result.cancelled)
            return
        self.load_patch_zip(result.path)

    def _on_open_release_clicked(self) -> None:
        url = self._latest_release_url.strip()
        if not url:
            return
        ok, _ = validate_update_url(url)
        if not ok:
            self.update_result_label.setText("发布页链接未通过安全校验，已拦截打开。")
            return
        if callable(self._url_opener):
            self._url_opener(url)
            return
        QDesktopServices.openUrl(QUrl(url))

    def _on_ignore_version_clicked(self) -> None:
        ver = self._latest_version_tag.strip()
        if not ver:
            return
        self._emit_settings_update({"update_ignored_version": ver})
        ver_disp = self._format_display_version(ver)
        self.update_result_label.setText(f"已忽略新版本 {ver_disp}，后续静默检测将不再提示此版本。")
        self.ignore_version_button.setVisible(False)
        if not self.open_release_button.isVisible():
            self.update_actions_bar.setVisible(False)

    def load_patch_zip(self, zip_path: Path | str) -> PatchInspectionResult:
        """加载并只读预检所选增量补丁包，根据校验结果启用或禁用执行按钮。"""
        zpath = Path(zip_path)
        self.selected_zip = zpath
        self.path_label.setText(f"已选文件：{zpath.name}")
        result = inspect_patch_zip(zpath, self.app_dir, is_frozen=self.is_frozen)
        self.last_inspection = result

        if not result.ok:
            self.summary_label.setText("变更概览：校验未通过")
            self.apply_button.setEnabled(False)
            self._set_status(result.error, is_error=True)
            return result

        from_v = result.from_version or "当前"
        to_v = result.to_version or "新版"
        self.summary_label.setText(
            f"{from_v} → {to_v}｜新增 {result.added_count} / 更新 {result.modified_count} / 移除 {result.removed_count}"
        )
        warn_suffix = ("\n提示：" + "；".join(result.warnings)) if result.warnings else ""
        self._set_status(f"补丁包完整性与本地基线哈希校验通过，可以开始更新。{warn_suffix}")
        self.apply_button.setEnabled(self.is_frozen)
        return result

    def apply_selected_patch(self) -> tuple[bool, str]:
        """暂存补丁并拉起外部 PowerShell 更新器，成功后通知主程序退出。"""
        if not self.is_frozen:
            msg = "当前为源码开发运行模式，应用内补丁更新仅适用于便携版 EXE，请使用 git 更新源码。"
            self._set_status(msg, is_error=True)
            return False, msg
        if self.selected_zip is None:
            msg = "请先选择一个有效的增量补丁压缩包。"
            self._set_status(msg, is_error=True)
            return False, msg

        ok, msg = stage_and_launch_patch(
            self.selected_zip,
            self.app_dir,
            data_dir=self.data_dir,
            current_pid=os.getpid(),
            relaunch_exe=self.app_dir / "MikuDesktop.exe",
            is_frozen=self.is_frozen,
            spawn_fn=self._spawn_fn,
        )
        self._set_status(msg, is_error=not ok)
        if ok:
            self.apply_button.setEnabled(False)
            self.select_button.setEnabled(False)
            if callable(self.on_ready_to_quit):
                self.on_ready_to_quit()
        return ok, msg

    def _on_select_clicked(self) -> None:
        desktop = Path.home() / "Desktop"
        start_dir = desktop if desktop.is_dir() else Path.home()
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择增量补丁压缩包",
            str(start_dir),
            "增量补丁压缩包 (*.zip)",
        )
        if not selected:
            return
        self.load_patch_zip(Path(selected))

    def _on_apply_clicked(self) -> None:
        self.apply_selected_patch()


__all__ = (
    "ProfileBackupDialog",
    "PatchUpdaterDialog",
)

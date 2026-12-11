# -*- coding: utf-8 -*-
"""应用全局样式表（QSS）纯轻量模块：零聊天历史/表情包/网络/手账依赖。

将全局 ``STYLE`` 从 ``chat_panel_style.py`` 剥离至本模块，避免冷启动读取
``main.STYLE`` 时雪崩式拉起 ``chat_panel``、``chat_stickers``、``memory_journal``
与 ``urllib`` 等数百个非首帧模块。
"""
from __future__ import annotations

from miku_fonts import ui_sans_css_font_stack

_UI_SANS_CSS = ui_sans_css_font_stack()


def build_app_qss(ui_sans_css: str | None = None) -> str:
    """按给定无衬线 CSS 字体栈构造完整全局 QSS 字符串（全整数 px，零 pt）。"""
    font_css = _UI_SANS_CSS if ui_sans_css is None else str(ui_sans_css)
    return f"""
QWidget {{ font-family: {font_css}; font-size: 13px; color: #24443f; }}
QDialog, QWidget#panel {{ background: #f5faf7; }}
QLabel#eyebrow {{ color: #63948a; font-size: 11px; letter-spacing: 1px; }}
QLabel#title {{ font-size: 22px; font-weight: 700; color: #245e54; }}
QLabel#hint {{ color: #7a918b; font-size: 12px; }}
QLabel#status {{ color: #4a8478; font-size: 12px; }}
QLabel#sectionTitle {{ color: #2b685b; font-size: 13px; font-weight: 700; padding-top: 4px; }}
QTextBrowser {{ background: #ffffff; border: 1px solid #deebe4; border-radius: 14px; padding: 12px; selection-background-color: #c5e9df; }}
QLineEdit {{ background: white; border: 1px solid #cfe1d7; border-radius: 10px; padding: 8px 10px; }}
QPlainTextEdit#multilineEdit {{ background: white; border: 1px solid #cfe1d7; border-radius: 10px; padding: 7px 10px; selection-background-color: #c5e9df; }}
QKeySequenceEdit {{ background: white; border: 1px solid #cfe1d7; border-radius: 10px; padding: 6px 10px; }}
QTextEdit#chatComposer {{ background: white; border: 1px solid #cfe1d7; border-radius: 12px; padding: 8px 10px; selection-background-color: #c5e9df; }}
QLineEdit:focus, QPlainTextEdit#multilineEdit:focus, QKeySequenceEdit:focus, QTextEdit#chatComposer:focus {{ border: 1px solid #64aa95; }}
QPushButton {{ background: #e6f1ea; border: 0; border-radius: 9px; padding: 8px 13px; }}
QPushButton:hover {{ background: #d7e9dd; }}
QPushButton#primary {{ background: #397e6e; color: white; font-weight: bold; }}
QPushButton#primary:hover {{ background: #2b685b; }}
QPushButton#stopButton {{ background: #d46958; color: white; font-weight: bold; }}
QPushButton#stopButton:hover {{ background: #bc5545; }}
QPushButton#quickChip {{ background: #eef6f1; border: 1px solid #d2e4da; border-radius: 11px; padding: 4px 5px; font-size: 11px; color: #2b6154; }}
QPushButton#quickChip:hover {{ background: #ddeee5; border-color: #8cc0ae; }}
QPushButton#attachButton {{ background: #eaf4ee; border: 1px solid #cfe1d7; border-radius: 10px; padding: 6px 0px; font-size: 14px; color: #2b6154; }}
QPushButton#attachButton:hover {{ background: #d9ebe1; border-color: #87bcab; }}
QPushButton#pttButton {{ background: #eaf4ee; border: 1px solid #cfe1d7; border-radius: 10px; padding: 6px 0px; font-size: 14px; color: #2b6154; }}
QPushButton#pttButton:hover {{ background: #d9ebe1; border-color: #87bcab; }}
QPushButton#pttButton[ptt_state="recording"] {{ background: #2f8f76; border: 1px solid #1e6b58; color: #ffffff; font-weight: 700; }}
QPushButton#pttButton[ptt_state="recording"][pulse="high"] {{ background: #38a88b; border: 1px solid #1e6b58; color: #ffffff; font-weight: 700; }}
QPushButton#pttButton[ptt_state="cancelling"] {{ background: #d46958; border: 1px solid #b54f3f; color: #ffffff; font-weight: 700; }}
QPushButton#pttButton[ptt_state="transcribing"] {{ background: #d6ece2; border: 1px solid #75b5a2; color: #1e5f4f; font-weight: 600; }}
QPushButton#gotoAiChip {{ background: #fef4dd; border: 1px solid #e5cb8d; border-radius: 8px; padding: 5px 9px; font-size: 12px; color: #7a5210; font-weight: 600; }}
QPushButton#gotoAiChip:hover {{ background: #f9e8c3; }}
QPushButton#summaryJournalChip {{ background: #e8f5ee; border: 1px solid #bfdccc; border-radius: 8px; padding: 5px 9px; font-size: 12px; color: #276353; font-weight: 600; }}
QPushButton#summaryJournalChip:hover {{ background: #d7ece1; }}
QFrame#imageStrip {{ background: #f2f9f5; border: 1px solid #d2e5da; border-radius: 10px; }}
QFrame#unsavedBanner {{ background: #fff8e6; border: 1px solid #e6cf98; border-radius: 9px; }}
QFrame#settingsCard {{ background: #ffffff; border: 1px solid #deebe4; border-radius: 10px; }}
QPushButton#presetChip {{ background: #edf6f1; border: 1px solid #cfe2d8; border-radius: 8px; padding: 5px 7px; font-size: 12px; color: #295c51; }}
QPushButton#presetChip:hover {{ background: #dceee4; border-color: #7eb5a2; }}
QPushButton#presetChip[active="true"] {{ background: #397e6e; border-color: #2f6c5d; color: #ffffff; font-weight: 600; }}
QPushButton#presetChip[active="true"]:hover {{ background: #2f6c5d; }}
QPushButton#clearChip {{ background: #eef4f0; border: 1px solid #d5e4dc; border-radius: 8px; padding: 6px 10px; font-size: 12px; color: #54756c; }}
QPushButton#clearChip:hover {{ background: #e1ece6; }}
QPushButton:disabled {{ background: #dbe6df; color: #8ca399; }}
QTabWidget::pane {{ border: 0; padding-top: 10px; }}
QTabBar::tab {{ padding: 8px 14px; background: transparent; color: #7d948c; }}
QTabBar::tab:selected {{ color: #276e5c; border-bottom: 2px solid #579a83; }}
QTabWidget#settingsTabs::pane {{ border: 1px solid #e1ede6; border-radius: 12px; background: #f8fcfa; padding: 6px; margin-top: 6px; }}
QTabWidget#settingsTabs QTabBar::tab {{ padding: 6px 4px; margin-right: 3px; border-radius: 8px; background: #eaf3ee; color: #5f7f76; font-size: 12px; border-bottom: 0; }}
QTabWidget#settingsTabs QTabBar::tab:last {{ margin-right: 0; }}
QTabWidget#settingsTabs QTabBar::tab:selected {{ background: #397e6e; color: #ffffff; font-weight: 600; border-bottom: 0; }}
QTabWidget#settingsTabs QTabBar::tab:hover:!selected {{ background: #dcebe3; }}
QFrame#streamPreviewCard {{ background: #F1FAF6; border: 1px solid #C8E4D8; border-radius: 10px; }}
QFrame#streamAccentBar {{ background: #489782; border: 0; border-radius: 1px; }}
QFrame#memoryToast {{ background: #edf7f1; border: 1px solid #b9dac8; border-radius: 9px; }}
QPushButton#memoryToastBtn {{ background: #ffffff; border: 1px solid #c2ded0; border-radius: 7px; padding: 3px 8px; font-size: 11px; color: #286253; font-weight: 600; }}
QPushButton#memoryToastBtn:hover {{ background: #dff0e6; }}
QPushButton#memoryToastUndoBtn {{ background: #fdf3f1; border: 1px solid #e7c2ba; border-radius: 7px; padding: 3px 8px; font-size: 11px; color: #9c4237; font-weight: 600; }}
QPushButton#memoryToastUndoBtn:hover {{ background: #f8e2dd; }}
QComboBox, QSpinBox, QDoubleSpinBox {{ background: white; border: 1px solid #cfe1d7; border-radius: 7px; padding: 5px 8px; color: #24443f; }}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border: 1px solid #64aa95; }}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ background: #eff5f2; color: #8ca399; border-color: #dce7e1; }}
QComboBox {{ padding-right: 6px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right; width: 23px; border: 0; border-left: 1px solid #e1ede6; border-top-right-radius: 6px; border-bottom-right-radius: 6px; background: #f2f8f5; }}
QComboBox::drop-down:hover {{ background: #e2f0e8; }}
QComboBox::down-arrow {{ image: url(:/miku_ui/chevron_down.png); width: 10px; height: 10px; }}
QComboBox::down-arrow:disabled {{ image: url(:/miku_ui/chevron_down_disabled.png); }}
QComboBox QAbstractItemView {{ background: #ffffff; border: 1px solid #cfe1d7; border-radius: 8px; selection-background-color: #dff0e8; selection-color: #1f4d43; outline: 0; padding: 3px; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 22px; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ subcontrol-origin: border; width: 20px; border: 0; border-left: 1px solid #e1ede6; background: #f2f8f5; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; border-bottom: 1px solid #e6f0ea; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{ background: #e2f0e8; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url(:/miku_ui/chevron_up.png); width: 9px; height: 9px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url(:/miku_ui/chevron_down.png); width: 9px; height: 9px; }}
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled {{ image: url(:/miku_ui/chevron_up_disabled.png); }}
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled {{ image: url(:/miku_ui/chevron_down_disabled.png); }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; border: 0; }}
QScrollBar::handle:vertical {{ background: #c5dad0; min-height: 28px; border-radius: 4px; }}
QScrollBar::handle:vertical:hover {{ background: #9bc0b0; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: 0; background: none; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0 2px; border: 0; }}
QScrollBar::handle:horizontal {{ background: #c5dad0; min-width: 28px; border-radius: 4px; }}
QScrollBar::handle:horizontal:hover {{ background: #9bc0b0; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; border: 0; background: none; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; }}
QCheckBox {{ spacing: 8px; padding: 3px 0; color: #24443f; }}
QCheckBox:disabled {{ color: #8da59c; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid #b5cdc2; background: #ffffff; }}
QCheckBox::indicator:hover {{ border-color: #397e6e; background: #f4fbf7; }}
QCheckBox::indicator:checked {{ background: #397e6e; border-color: #397e6e; image: url(:/miku_ui/check_white.png); }}
QCheckBox::indicator:checked:hover {{ background: #2f6d5f; border-color: #2f6d5f; }}
QCheckBox::indicator:disabled {{ background: #eff5f2; border-color: #cfe0d8; }}
QCheckBox::indicator:checked:disabled {{ background: #a8c7bc; border-color: #a8c7bc; image: url(:/miku_ui/check_white_disabled.png); }}
QSlider:horizontal {{ min-height: 20px; }}
QSlider::groove:horizontal {{ height: 5px; border-radius: 2px; background: #dbe9e2; }}
QSlider::sub-page:horizontal {{ height: 5px; border-radius: 2px; background: #397e6e; }}
QSlider::add-page:horizontal {{ height: 5px; border-radius: 2px; background: #dbe9e2; }}
QSlider::handle:horizontal {{ width: 15px; height: 15px; margin: -7px 0; border-radius: 9px; background: #ffffff; border: 2px solid #397e6e; }}
QSlider::handle:horizontal:hover {{ background: #edf8f3; border-color: #2b685b; }}
QSlider::handle:horizontal:pressed {{ background: #dceee5; border-color: #255b4f; }}
QSlider::groove:horizontal:disabled, QSlider::add-page:horizontal:disabled {{ background: #e8f0ec; }}
QSlider::sub-page:horizontal:disabled {{ background: #a8c7bc; }}
QSlider::handle:horizontal:disabled {{ background: #f4f8f6; border-color: #b5cdc2; }}
QMenu {{ background: #fbfdfb; padding: 6px; border: 1px solid #d8e5dd; }}
QMenu::item {{ padding: 6px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: #e0f0e7; }}
QMenu::separator {{ height: 1px; background: #dce9e2; margin: 4px 10px; }}
"""


STYLE = build_app_qss(_UI_SANS_CSS)

__all__ = (
    "_UI_SANS_CSS",
    "STYLE",
    "build_app_qss",
)

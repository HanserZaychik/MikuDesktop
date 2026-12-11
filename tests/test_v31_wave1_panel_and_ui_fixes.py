"""MikuDesktop v3.1 波次 1A 回归测试：chat_panel 瘦身门面兼容、ElidedComboBox 右省略修复与 Mock 穿透校验。"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QMessageBox,
        QScrollArea,
        QStyle,
        QStyleOptionComboBox,
    )
    import chat_composer_widgets
    import chat_panel
    import chat_panel_settings_logic
    import chat_panel_settings_ui
    from chat_panel_style import STYLE, configure_compact_combo
    import desktop_connection
    import main
    import settings_widgets
    from settings_widgets import ElidedComboBox, NoWheelEventFilter, _AutoHeightLabel


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class V31Wave1PanelAndUiFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v31w1a-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    # ---- 1. chat_panel.py 行数瘦身与根目录平级模块结构 ----

    def test_chat_panel_line_limit_and_flat_root_modules(self):
        chat_panel_path = ROOT / "chat_panel.py"
        lines = chat_panel_path.read_text(encoding="utf-8").splitlines()
        self.assertLess(
            len(lines),
            1300,
            msg=f"chat_panel.py 行数 {len(lines)} 超出 < 1300 瘦身目标",
        )
        for mod_file in (
            "chat_composer_widgets.py",
            "chat_panel_settings_ui.py",
            "chat_panel_settings_logic.py",
        ):
            self.assertTrue((ROOT / mod_file).is_file(), msg=f"缺少根目录平级拆分模块: {mod_file}")

    # ---- 2. 完整门面符号重导出与原位属性/方法别名兼容 ----

    def test_chat_panel_facade_exports_and_identity_guarantees(self):
        required_symbols = (
            "Panel",
            "ChatPanel",
            "STYLE",
            "_AutoHeightLabel",
            "QMessageBox",
            "ChatComposer",
            "API_PROVIDER_PRESETS",
            "PERSONA_PRESETS",
            "MAX_PENDING_IMAGES",
            "IMAGE_MAX_EDGE",
            "encode_qimage_to_data_url",
            "encode_image_file_to_data_url",
            "TTS_MODES",
            "TTS_LOCAL_MOODS",
            "TTS_API_PROVIDERS",
            "DEFAULT_LOCAL_TTS_URL",
            "ASR_MODES",
            "DEFAULT_ASR_API_URL",
            "DEFAULT_ASR_API_MODEL",
            "DEFAULT_ASR_LOCAL_URL",
            "_format_bytes_human",
            "_has_dpapi_prefix",
            "_is_ollama_url",
            "_fallback_fetch_models",
            "_extract_mime_image_paths",
            "ElidedComboBox",
        )
        for name in required_symbols:
            self.assertTrue(hasattr(chat_panel, name), msg=f"chat_panel 缺少门面重导出符号: {name}")

        self.assertIs(chat_panel._AutoHeightLabel, settings_widgets._AutoHeightLabel)
        self.assertIs(chat_panel.ElidedComboBox, settings_widgets.ElidedComboBox)
        self.assertIs(chat_panel.ChatPanel, chat_panel.Panel)
        self.assertIs(chat_panel.ChatComposer, chat_composer_widgets.ChatComposer)
        self.assertIs(chat_panel.API_PROVIDER_PRESETS, chat_panel_settings_logic.API_PROVIDER_PRESETS)
        self.assertIs(chat_panel.PERSONA_PRESETS, chat_panel_settings_logic.PERSONA_PRESETS)
        self.assertTrue(callable(chat_panel_settings_ui.build_settings_container))

        # 方法别名完全保持一致
        self.assertIs(chat_panel.Panel.save_settings, chat_panel.Panel.save)
        self.assertIs(chat_panel.Panel.sync_settings_controls, chat_panel.Panel.sync_from_settings)
        self.assertIs(chat_panel.Panel.load_settings, chat_panel.Panel.sync_from_settings)
        self.assertIs(chat_panel.Panel.set_archive_quote, chat_panel.Panel.stage_archive_quote)

        # Panel 实例属性树完整挂载，无字体开关回归
        p = self.c.panel
        for attr in (
            "_ai_form",
            "_asr_form",
            "_tts_api_form",
            "_context_awareness_confirm_callback",
            "settings_tabs",
            "unsaved_banner",
            "banner_save_button",
            "banner_revert_button",
            "skin_choice",
            "festival_choice",
            "weather_choice",
            "chat_backend",
            "music_source",
            "focus_ambient",
            "startup_greeting",
            "frequency",
            "tts_mode",
            "tts_local_mood",
            "tts_api_provider",
            "asr_mode",
            "hotkey_info",
            "window_sitting",
            "system_sensors",
            "context_awareness",
            "focus_typing_companion",
            "music_beat_reactive",
            "ptt_button",
        ):
            self.assertTrue(hasattr(p, attr), msg=f"Panel 实例缺少预期属性: {attr}")
        self.assertFalse(hasattr(p, "miku_font_mode"))
        self.assertFalse(hasattr(p, "font_choice"))

    # ---- 3. ElidedComboBox 子类契约、450px 平滑省略、tooltip 保护与弹出宽 ----

    def test_elided_combo_box_behavior_450px_layout_and_popup_width(self):
        self.assertTrue(issubclass(ElidedComboBox, QComboBox))
        self.assertIn("QComboBox { padding-right: 6px; }", STYLE)
        self.assertNotIn("QComboBox { padding-right: 26px; }", STYLE)

        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        # 全部 12 个设置页下拉框均已升级为 ElidedComboBox 且保持 QComboBox 子类与滚轮守卫
        all_combos = (
            p.skin_choice,
            p.festival_choice,
            p.weather_choice,
            p.chat_backend,
            p.music_source,
            p.focus_ambient,
            p.startup_greeting,
            p.frequency,
            p.tts_mode,
            p.tts_local_mood,
            p.tts_api_provider,
            p.asr_mode,
        )
        self.assertIsInstance(getattr(p, "_miku_no_wheel_filter", None), NoWheelEventFilter)
        for cb in all_combos:
            self.assertIsInstance(cb, ElidedComboBox)
            self.assertIsInstance(cb, QComboBox)
            self.assertTrue(bool(cb.property("_miku_no_wheel_guarded")))

        # 450px 下三个典型长文本下拉框平滑省略（带 …）且 currentText() 保持完整原文，自动补 tooltip
        p.settings_tabs.setCurrentIndex(0)
        p.skin_choice.setCurrentIndex(p.skin_choice.findData("auto"))
        self.app.processEvents()
        _ = p.skin_choice.grab()

        p.settings_tabs.setCurrentIndex(1)
        p.chat_backend.setCurrentIndex(p.chat_backend.findData("auto"))
        self.app.processEvents()
        _ = p.chat_backend.grab()

        p.settings_tabs.setCurrentIndex(4)
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        self.app.processEvents()
        _ = p.asr_mode.grab()

        for name, cb in (
            ("skin_choice", p.skin_choice),
            ("chat_backend", p.chat_backend),
            ("asr_mode", p.asr_mode),
        ):
            full_text = cb.currentText()
            elided = cb.elided_text()
            self.assertEqual(elided, full_text, msg=f"v4.1 精炼后 450px 下 {name} 应完整显示且零省略，实际: {elided!r}")
            self.assertFalse(elided.endswith("…"), msg=f"450px 下 {name} 不应截断出省略号: {elided!r}")
            self.assertTrue(bool(cb.toolTip()), msg=f"{name} 应提供完整业务说明 tooltip")
            opt = QStyleOptionComboBox()
            cb.initStyleOption(opt)
            edit_rect = cb.style().subControlRect(QStyle.CC_ComboBox, opt, QStyle.SC_ComboBoxEditField, cb)
            self.assertLessEqual(
                cb.fontMetrics().horizontalAdvance(elided),
                edit_rect.width(),
                msg=f"{name} 文案宽超出 SC_ComboBoxEditField 宽度",
            )

        # 验证无业务 tooltip 的极窄 ElidedComboBox 仍具备平滑省略 + 自动全文 tooltip + 切回短项自动清理能力
        auto_cb = ElidedComboBox()
        self.addCleanup(auto_cb.close)
        long_auto = "这是一段在极窄下拉框里会自动平滑省略并回填全文提示的长文案"
        auto_cb.addItem(long_auto)
        auto_cb.addItem("短项")
        auto_cb.resize(120, 30)
        auto_cb.show()
        self.app.processEvents()
        _ = auto_cb.grab()
        self.assertTrue(auto_cb.elided_text().endswith("…"))
        self.assertEqual(auto_cb.toolTip(), long_auto)
        auto_cb.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(auto_cb.elided_text(), "短项")
        self.assertEqual(auto_cb.toolTip(), "")

        biz_tip = p.music_source.toolTip()
        self.assertIn("QQ 音乐", biz_tip)
        custom_cb = ElidedComboBox()
        self.addCleanup(custom_cb.close)
        custom_cb.setToolTip(biz_tip)
        custom_cb.addItem("这是一段很长很长的业务选项用于验证不会覆盖既有提示语")
        custom_cb.resize(120, 30)
        custom_cb.show()
        self.app.processEvents()
        _ = custom_cb.grab()
        self.assertTrue(custom_cb.elided_text().endswith("…"))
        self.assertEqual(custom_cb.toolTip(), biz_tip)

        # popup_min_width 足以完整容纳最长 ASR 项（且受 380px 上限保护）
        asr_fm = p.asr_mode.view().fontMetrics()
        longest_asr = max(chat_panel.ASR_MODES.values(), key=lambda s: asr_fm.horizontalAdvance(s))
        expected_asr_popup = min(380, max(240, asr_fm.horizontalAdvance(longest_asr) + 30))
        self.assertEqual(p.asr_mode.view().minimumWidth(), expected_asr_popup)
        self.assertGreaterEqual(p.asr_mode.view().minimumWidth(), min(380, asr_fm.horizontalAdvance(longest_asr) + 30))

        # 验证先 configure_compact_combo 后 addItem 也能动态同步 popup_min_width
        dyn_cb = ElidedComboBox()
        self.addCleanup(dyn_cb.close)
        configure_compact_combo(dyn_cb, popup_min_width=200, min_chars=6)
        dyn_cb.addItem(longest_asr)
        self.assertEqual(
            dyn_cb.view().minimumWidth(),
            min(380, max(200, dyn_cb.view().fontMetrics().horizontalAdvance(longest_asr) + 30)),
        )

        # 450x580 下全部 5 个设置页签零水平溢出
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        p.resize(450, 580)
        for idx in range(p.settings_tabs.count()):
            p.settings_tabs.setCurrentIndex(idx)
            self.app.processEvents()
            scroll = p.settings_tabs.widget(idx)
            self.assertIsInstance(scroll, QScrollArea)
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0, msg=f"450x580 Tab {idx} 水平溢出")

        # 490x690 下 Tab 2 严格零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(p.settings_tabs.widget(2).verticalScrollBar().maximum(), 0)

    # ---- 4. 拆分后 Mock 穿透校验（chat_panel.QMessageBox & desktop_connection.fetch_available_models） ----

    def test_mock_penetration_after_panel_split(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(0)
        p.show()
        self.app.processEvents()

        recorded = []

        class _FakeMessageBox:
            Information = QMessageBox.Information
            AcceptRole = QMessageBox.AcceptRole
            RejectRole = QMessageBox.RejectRole
            next_action = "cancel"

            def __init__(self, parent=None):
                self.parent = parent
                self.buttons = []
                self._clicked = None
                recorded.append(self)

            def setIcon(self, _icon):
                pass

            def setWindowTitle(self, title):
                self.title = title

            def setText(self, text):
                self.text = text

            def addButton(self, label, role):
                btn = SimpleNamespace(label=label, role=role)
                self.buttons.append(btn)
                return btn

            def setDefaultButton(self, btn):
                self.default_btn = btn

            def exec(self):
                want = "确认开启" if self.next_action == "confirm" else "取消"
                self._clicked = next(b for b in self.buttons if b.label == want)
                return 0

            def clickedButton(self):
                return self._clicked

        # 1) patch.object(chat_panel, "QMessageBox", ...) 穿透至 chat_panel_settings_logic
        with patch.object(chat_panel, "QMessageBox", _FakeMessageBox):
            _FakeMessageBox.next_action = "cancel"
            p.context_awareness.click()
            self.assertEqual(len(recorded), 1)
            self.assertFalse(p.context_awareness.isChecked())
            self.assertFalse(p.has_unsaved_settings())

            _FakeMessageBox.next_action = "confirm"
            p.context_awareness.click()
            self.assertEqual(len(recorded), 2)
            self.assertTrue(p.context_awareness.isChecked())
            self.assertTrue(p.has_unsaved_settings())

        # 2) patch.object(desktop_connection, "fetch_available_models", ...) 穿透至后台拉取线程
        p.settings_tabs.setCurrentIndex(1)
        p.api_base_url.setText("https://api.deepseek.com/v1")
        p.api_key.setText("sk-test-penetration")
        with patch.object(
            desktop_connection,
            "fetch_available_models",
            return_value=(True, ["deepseek-chat", "deepseek-reasoner"], "ok"),
            create=True,
        ) as fake_fetch:
            p.fetch_models_button.click()
            for _ in range(60):
                self.app.processEvents()
                if p._models_menu is not None and p._models_menu.actions():
                    break
                QTest.qWait(10)
            fake_fetch.assert_called_once()
        self.assertIsNotNone(p._models_menu)
        self.assertEqual([a.text() for a in p._models_menu.actions()], ["deepseek-chat", "deepseek-reasoner"])
        p._models_menu.close()


if __name__ == "__main__":
    unittest.main()

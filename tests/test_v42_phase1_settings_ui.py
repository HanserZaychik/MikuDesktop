# -*- coding: utf-8 -*-
"""MikuDesktop v4.2 Phase 1-A 设置页降噪重构、同行实时搜索、分级折叠与新配置持久化专项测试。"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_ui.settings.search_index import (
    ALL_SETTINGS_CARDS,
    SETTINGS_SEARCH_ENTRIES,
    search_settings_entries,
)
from settings_store import DEFAULTS, Store

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QLineEdit,
        QPushButton,
        QScrollArea,
        QStyle,
        QStyleOptionComboBox,
    )
    import main


class SettingsSearchIndexTests(unittest.TestCase):
    """零 Qt 依赖校验：全 5 页签 15 卡片完整覆盖与 22 组高频同义词检索精度。"""

    def test_index_covers_all_5_tabs_and_15_cards(self):
        self.assertEqual(len(ALL_SETTINGS_CARDS), 15)
        tabs_seen = {tab_idx for tab_idx, _card_attr, _card_title in ALL_SETTINGS_CARDS}
        self.assertEqual(tabs_seen, {0, 1, 2, 3, 4})

        indexed_cards = {(e.tab_index, e.card_title) for e in SETTINGS_SEARCH_ENTRIES}
        for tab_idx, _card_attr, card_title in ALL_SETTINGS_CARDS:
            self.assertIn(
                (tab_idx, card_title),
                indexed_cards,
                f"搜索索引漏掉了 Tab {tab_idx} 的卡片「{card_title}」",
            )

    def test_high_frequency_keywords_and_multi_token_queries(self):
        expected_keyword_tabs = {
            "语音": 4,
            "TTS": 4,
            "翻唱": 4,
            "音量": 4,
            "天气": 0,
            "快捷键": 3,
            "睡衣": 0,
            "冬装": 0,
            "防打扰": 0,
            "全屏": 0,
            "会议": 0,
            "静音": 0,
            "深夜": 3,
            "补丁": 3,
            "更新": 3,
            "备份": 3,
            "浏览器": 2,
            "B站": 2,
            "白噪音": 2,
            "番茄钟": 3,
            "记忆": 1,
            "人设": 1,
        }
        for kw, want_tab in expected_keyword_tabs.items():
            with self.subTest(keyword=kw):
                hits = search_settings_entries(kw)
                self.assertTrue(hits, f"高频词「{kw}」未命中任何设置项")
                hit_tabs = {h.tab_index for h in hits}
                self.assertIn(want_tab, hit_tabs, f"高频词「{kw}」未命中预期 Tab {want_tab}，实际 {hit_tabs}")

        # 大小写无关 + 多词 AND 组合 + 空串/无结果安全
        self.assertEqual(search_settings_entries(""), [])
        self.assertEqual(search_settings_entries("   "), [])
        self.assertEqual(search_settings_entries("绝无此设置项XYZ999"), [])

        bili_hits = search_settings_entries("b站 音乐")
        self.assertTrue(any(h.widget_attr == "music_browser_smtc" for h in bili_hits))
        other_mon_hits = search_settings_entries("全屏 副屏")
        self.assertTrue(any(h.widget_attr == "fullscreen_other_monitor_quiet" for h in other_mon_hits))
        self.assertTrue(any(h.collapsible_key == "tab0_advanced" for h in other_mon_hits))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class V42Phase1SettingsUiQtTests(unittest.TestCase):
    """覆盖同行搜索栏高度、跨页直达、分级折叠零标脏、490x690/450x580/150% DPI 与新配置持久化。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v42p1-ui-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 9, 14, 0))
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

    def _assert_zero_truncation(self, root_widget, *, label: str, max_checkbox_width: int = 321):
        for cb in root_widget.findChildren(QComboBox):
            if not cb.isVisible():
                continue
            orig_idx = cb.currentIndex()
            try:
                for idx in range(cb.count()):
                    model = cb.model()
                    item = model.item(idx) if hasattr(model, "item") else None
                    if item is not None and not item.isEnabled():
                        continue
                    cb.setCurrentIndex(idx)
                    self.app.processEvents()
                    full_text = cb.currentText()
                    self.assertFalse(full_text.endswith("…"), f"{label} 下拉选项含尾部省略号: {full_text!r}")
                    elided = cb.elided_text() if hasattr(cb, "elided_text") else full_text
                    self.assertEqual(elided, full_text, f"{label} 下拉框发生截断: {full_text!r} -> {elided!r}")
                    opt = QStyleOptionComboBox()
                    cb.initStyleOption(opt)
                    edit_rect = cb.style().subControlRect(
                        QStyle.ComplexControl.CC_ComboBox,
                        opt,
                        QStyle.SubControl.SC_ComboBoxEditField,
                        cb,
                    )
                    self.assertLessEqual(
                        cb.fontMetrics().horizontalAdvance(full_text),
                        edit_rect.width(),
                        f"{label} 下拉文本宽超编辑区: {full_text!r}",
                    )
            finally:
                cb.setCurrentIndex(orig_idx)

        for chk in root_widget.findChildren(QCheckBox):
            if not chk.isVisible():
                continue
            sh_w = chk.sizeHint().width()
            self.assertLessEqual(
                sh_w,
                chk.width(),
                f"{label} CheckBox 溢出实际宽度: {chk.text()!r} (sizeHint={sh_w} > width={chk.width()})",
            )
            self.assertLessEqual(
                sh_w,
                max_checkbox_width,
                f"{label} CheckBox 超过 {max_checkbox_width}px 上限: {chk.text()!r} ({sh_w})",
            )

        for btn in root_widget.findChildren(QPushButton):
            self.assertFalse(btn.text().endswith("…"), f"{label} 按钮禁尾部省略号: {btn.text()!r}")

    def test_inline_search_bar_height_cross_tab_jump_collapsible_expand_and_zero_dirty(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(490, 690)
        p.show()
        self.app.processEvents()

        # 1. 同行搜索栏红线：settings_mode_bar 高 <= 28px，搜索框高 <= 24px，带清除按钮、无尾部省略号
        self.assertLessEqual(p.settings_mode_bar.height(), 28)
        self.assertIsInstance(p.settings_search_edit, QLineEdit)
        self.assertIs(p.settings_search_edit.parentWidget(), p.settings_mode_bar)
        self.assertLessEqual(p.settings_search_edit.height(), 24)
        self.assertTrue(p.settings_search_edit.isClearButtonEnabled())
        self.assertFalse(p.settings_search_edit.placeholderText().endswith("…"))
        self.assertEqual(p.settings_view_stack.count(), 3)
        self.assertFalse(p.has_unsaved_settings())

        # 验证全部 15 张卡片属性已在面板上挂齐
        for _tab_idx, card_attr, _card_title in ALL_SETTINGS_CARDS:
            self.assertTrue(hasattr(p, card_attr), f"面板缺少卡片属性: {card_attr}")

        # 2. 默认折叠态检查（Tab 0 进阶感知区 & Tab 4 高阶翻唱兼容区），切换折叠绝不标脏
        self.assertFalse(p.interact_advanced_toggle.isChecked())
        self.assertTrue(p.interact_advanced_box.isHidden())
        self.assertFalse(p.voice_advanced_toggle.isChecked())
        self.assertTrue(p.voice_advanced_box.isHidden())
        p.interact_advanced_toggle.click()
        self.assertFalse(p.interact_advanced_box.isHidden())
        p.interact_advanced_toggle.click()
        self.assertTrue(p.interact_advanced_box.isHidden())
        p.voice_advanced_toggle.click()
        self.assertFalse(p.voice_advanced_box.isHidden())
        p.voice_advanced_toggle.click()
        self.assertTrue(p.voice_advanced_box.isHidden())
        self.assertFalse(p.has_unsaved_settings(), "展开/收起折叠区绝不得标脏")

        # 3. 在精简页发起实时搜索 -> 切入索引 2 独立搜索视图 -> 清空无损回到精简页 0，全程零标脏且不触碰原动态显隐
        p.set_settings_view_mode("simple", persist=False)
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 0)
        self.assertTrue(p.tts_local_box.isHidden())
        self.assertTrue(p.memory_embedding_box.isHidden())

        p.settings_search_edit.setText("语音")
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 2)
        self.assertGreaterEqual(len(p.settings_search_view.result_buttons), 3)
        self.assertFalse(p.has_unsaved_settings())
        self.assertTrue(p.tts_local_box.isHidden())
        self.assertTrue(p.memory_embedding_box.isHidden())

        p.settings_search_edit.clear()
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 0)
        self.assertFalse(p.has_unsaved_settings())

        # 4. 在高级页搜索无结果 -> 点「清空搜索」恢复高级页 1，零标脏
        p.set_settings_view_mode("advanced", persist=False)
        p.settings_search_edit.setText("不存在的关键词XYZ")
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 2)
        self.assertEqual(len(p.settings_search_view.result_buttons), 0)
        p.settings_search_view.clear_button.click()
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 1)
        self.assertEqual(p.settings_search_edit.text(), "")
        self.assertFalse(p.has_unsaved_settings())

        # 5. 搜索跨 5 Tab 点击直达 + 自动展开 Tab 0 / Tab 4 折叠区，全程零标脏
        jump_cases = (
            ("副屏", 0, "fullscreen_other_monitor_quiet", "tab0_advanced"),
            ("人设", 1, "api_system_prompt", ""),
            ("B站", 2, "music_browser_smtc", ""),
            ("补丁", 3, "patch_update_button", ""),
            ("翻唱", 4, "sing_local_enabled", "tab4_advanced"),
        )
        for kw, want_tab, want_attr, collapse_key in jump_cases:
            with self.subTest(keyword=kw, tab=want_tab):
                if collapse_key:
                    p.set_settings_section_expanded(collapse_key, False)
                p.settings_search_edit.setText(kw)
                self.app.processEvents()
                self.assertEqual(p.settings_view_stack.currentIndex(), 2)
                match_pair = next(
                    (
                        (entry, btn)
                        for entry, btn in p.settings_search_view.result_buttons
                        if entry.widget_attr == want_attr
                    ),
                    None,
                )
                self.assertIsNotNone(match_pair, f"搜索「{kw}」未找到目标 {want_attr}")
                assert match_pair is not None
                _entry, jump_btn = match_pair
                jump_btn.click()
                self.app.processEvents()

                self.assertEqual(p.settings_search_edit.text(), "")
                self.assertEqual(p.settings_view_stack.currentIndex(), 1)
                self.assertEqual(p.settings_tabs.currentIndex(), want_tab)
                if collapse_key == "tab0_advanced":
                    self.assertTrue(p.interact_advanced_toggle.isChecked())
                    self.assertTrue(p.interact_advanced_box.isVisible())
                elif collapse_key == "tab4_advanced":
                    self.assertTrue(p.voice_advanced_toggle.isChecked())
                    self.assertTrue(p.voice_advanced_box.isVisible())
                self.assertFalse(p.has_unsaved_settings(), f"搜索跳转「{kw}」绝不得触发标脏")

        # 6. Ctrl+F 快捷键绑定校验
        self.assertTrue(hasattr(p, "settings_search_shortcut"))
        p.settings_search_shortcut.activated.emit()
        self.app.processEvents()

    def test_simple_view_new_switches_quiet_hours_and_three_new_settings_persistence(self):
        c, p = self.c, self.c.panel
        sv = p.simple_settings_view
        p.tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # 默认值校验
        self.assertIs(DEFAULTS["fullscreen_other_monitor_quiet"], True)
        self.assertIs(DEFAULTS["focus_agenda_silent"], True)
        self.assertIs(DEFAULTS["music_browser_smtc"], False)
        self.assertTrue(p.fullscreen_other_monitor_quiet.isChecked())
        self.assertTrue(p.focus_agenda_silent.isChecked())
        self.assertFalse(p.music_browser_smtc.isChecked())
        self.assertTrue(sv.respect_fullscreen.isChecked())
        self.assertTrue(sv.focus_agenda_silent.isChecked())
        self.assertEqual(p.quiet_start_spin.value(), 0)
        self.assertEqual(p.quiet_end_spin.value(), 8)
        self.assertEqual(p.quiet_start_spin.text(), "00 时")
        self.assertEqual(p.quiet_end_spin.text(), "08 时")
        self.assertTrue(bool(p.quiet_start_spin.property("_miku_no_wheel_guarded")))
        self.assertTrue(bool(p.quiet_end_spin.property("_miku_no_wheel_guarded")))
        self.assertFalse(p.has_unsaved_settings())

        # 精简页新增双向开关同步
        sv.respect_fullscreen.setChecked(False)
        self.assertFalse(p.fullscreen.isChecked())
        self.assertFalse(p.fullscreen_other_monitor_quiet.isEnabled())
        self.assertTrue(p.has_unsaved_settings())

        sv.respect_fullscreen.setChecked(True)
        self.assertTrue(p.fullscreen.isChecked())
        self.assertTrue(p.fullscreen_other_monitor_quiet.isEnabled())

        sv.focus_agenda_silent.setChecked(False)
        self.assertFalse(p.focus_agenda_silent.isChecked())

        # 修改其余新项与自定义跨零点深夜勿扰时段 [23, 7]
        p.fullscreen_other_monitor_quiet.setChecked(False)
        p.music_browser_smtc.setChecked(True)
        p.quiet.setChecked(True)
        p.quiet_start_spin.setValue(23)
        p.quiet_end_spin.setValue(7)
        self.assertIn("23:00—07:00", sv.quiet.text())

        self.assertTrue(p.save(refresh_connection=False))
        self.assertFalse(p.has_unsaved_settings())

        # 落盘与 BehaviorEngine 热同步核验
        reloaded = Store(c.store.root)
        self.assertFalse(reloaded.settings["fullscreen_other_monitor_quiet"])
        self.assertFalse(reloaded.settings["focus_agenda_silent"])
        self.assertTrue(reloaded.settings["music_browser_smtc"])
        self.assertEqual(reloaded.settings["quiet_hours"], [23, 7])
        self.assertEqual(c.engine.settings["quiet_hours"], (23, 7))
        self.assertTrue(c.engine.is_quiet_hour(23))
        self.assertTrue(c.engine.is_quiet_hour(6))
        self.assertFalse(c.engine.is_quiet_hour(7))
        self.assertFalse(c.engine.is_quiet_hour(14))

        # 取消勾选「深夜安静陪伴」-> 禁用微调器并安全保存为 None（遵守 BehaviorEngine & Store 契约）
        p.quiet.setChecked(False)
        self.assertFalse(p.quiet_start_spin.isEnabled())
        self.assertFalse(p.quiet_end_spin.isEnabled())
        self.assertTrue(p.save(refresh_connection=False))
        self.assertIsNone(Store(c.store.root).settings["quiet_hours"])
        self.assertIsNone(c.engine.settings["quiet_hours"])

        # 外部更新配置后 sync_from_settings 完整回显，且不标脏
        c.store.settings["quiet_hours"] = [22, 6]
        c.store.settings["fullscreen_other_monitor_quiet"] = True
        c.store.settings["focus_agenda_silent"] = True
        c.store.settings["music_browser_smtc"] = False
        p.sync_from_settings()
        self.assertTrue(p.quiet.isChecked())
        self.assertTrue(p.quiet_start_spin.isEnabled())
        self.assertEqual(p.quiet_start_spin.value(), 22)
        self.assertEqual(p.quiet_end_spin.value(), 6)
        self.assertIn("22:00—06:00", sv.quiet.text())
        self.assertTrue(p.fullscreen_other_monitor_quiet.isChecked())
        self.assertTrue(p.focus_agenda_silent.isChecked())
        self.assertTrue(sv.focus_agenda_silent.isChecked())
        self.assertFalse(p.music_browser_smtc.isChecked())
        self.assertFalse(p.has_unsaved_settings())

        # 写盘失败回滚校验
        p.music_browser_smtc.setChecked(True)
        p.quiet_start_spin.setValue(1)
        with patch.object(c, "save_settings_safe", return_value=False):
            self.assertFalse(p.save(refresh_connection=False))
        self.assertFalse(p.music_browser_smtc.isChecked())
        self.assertEqual(p.quiet_start_spin.value(), 22)

    def test_geometry_redlines_490x690_tab2_450x580_expanded_and_150_dpi(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # 1. 490x690 默认窗：Tab 2「音乐白噪」垂直滚动条恒为 0，顶部栏高 <= 28
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertLessEqual(p.settings_mode_bar.height(), 28)
        self.assertEqual(
            p.settings_tabs.widget(2).verticalScrollBar().maximum(),
            0,
            "490x690 下 Tab 2「音乐白噪」出现垂直滚动条",
        )

        # 2. 450x580 最小窗：精简页 + 搜索结果页 + 全 5 高级页签（含 Tab 0 & Tab 4 折叠区全展开）零水平溢出/零截断
        p.resize(450, 580)
        p.set_settings_section_expanded("tab0_advanced", True)
        p.set_settings_section_expanded("tab4_advanced", True)
        p.memory_embedding_enabled.setChecked(True)
        p.sing_local_enabled.setChecked(True)
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        self.app.processEvents()

        p.set_settings_view_mode("simple", persist=False)
        self.app.processEvents()
        self.assertEqual(p.simple_settings_view.scroll_area.horizontalScrollBar().maximum(), 0)
        self._assert_zero_truncation(p.simple_settings_view, label="Simple@450x580")

        p.settings_search_edit.setText("全屏")
        self.app.processEvents()
        self.assertEqual(p.settings_search_view.scroll_area.horizontalScrollBar().maximum(), 0)
        self._assert_zero_truncation(p.settings_search_view, label="Search@450x580")
        p.settings_search_edit.clear()
        self.app.processEvents()

        p.set_settings_view_mode("advanced", persist=False)
        for tidx in range(p.settings_tabs.count()):
            p.settings_tabs.setCurrentIndex(tidx)
            self.app.processEvents()
            scroll = p.settings_tabs.widget(tidx)
            self.assertIsInstance(scroll, QScrollArea)
            modes = ("local", "api") if tidx == 4 else ("default",)
            for mode in modes:
                if tidx == 4:
                    p.tts_mode.setCurrentIndex(p.tts_mode.findData(mode))
                    self.app.processEvents()
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    f"450x580 展开态 Tab {tidx} ({mode}) 出现水平滚动条",
                )
                self._assert_zero_truncation(scroll, label=f"Tab{tidx}({mode})@450x580")

        # 3. 150% DPI 子进程实测（含 Tab 0 / Tab 4 展开态、搜索态与 Tab 2 490x690 零垂直滚动）
        probe = (
            "import tempfile\n"
            "from datetime import datetime\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "from unittest.mock import patch\n"
            "from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QPushButton\n"
            "import main\n"
            "app = QApplication([])\n"
            "app.setStyle('Fusion')\n"
            "app.setStyleSheet(main.STYLE)\n"
            "with tempfile.TemporaryDirectory() as tmp:\n"
            "    with patch.object(main.native, 'IS_WINDOWS', False):\n"
            "        args = SimpleNamespace(data_dir=Path(tmp), offline=True, smoke_test=True, show_panel=False)\n"
            "        c = main.Controller(app, args, local_now=lambda: datetime(2026, 12, 9, 14, 0))\n"
            "        c.tick_timer.stop(); c.pet.timer.stop()\n"
            "        p = c.panel\n"
            "        p.tabs.setCurrentIndex(1)\n"
            "        p.resize(450, 580)\n"
            "        p.show(); app.processEvents()\n"
            "        p.set_settings_section_expanded('tab0_advanced', True)\n"
            "        p.set_settings_section_expanded('tab4_advanced', True)\n"
            "        p.memory_embedding_enabled.setChecked(True)\n"
            "        p.sing_local_enabled.setChecked(True)\n"
            "        issues = []\n"
            "        if p.settings_mode_bar.height() > 28:\n"
            "            issues.append(f'mode_bar_h:{p.settings_mode_bar.height()}')\n"
            "        def scan(root, tag):\n"
            "            for cb in root.findChildren(QComboBox):\n"
            "                if not cb.isVisible(): continue\n"
            "                orig = cb.currentIndex()\n"
            "                for i in range(cb.count()):\n"
            "                    item = cb.model().item(i) if hasattr(cb.model(), 'item') else None\n"
            "                    if item is not None and not item.isEnabled(): continue\n"
            "                    cb.setCurrentIndex(i); app.processEvents()\n"
            "                    ft = cb.currentText()\n"
            "                    el = cb.elided_text() if hasattr(cb, 'elided_text') else ft\n"
            "                    if el != ft or ft.endswith('…'):\n"
            "                        issues.append(f'{tag}:combo:{ft}->{el}')\n"
            "                cb.setCurrentIndex(orig)\n"
            "            for chk in root.findChildren(QCheckBox):\n"
            "                if not chk.isVisible(): continue\n"
            "                if chk.sizeHint().width() > min(321, chk.width()):\n"
            "                    issues.append(f'{tag}:chk:{chk.text()}:{chk.sizeHint().width()}/{chk.width()}')\n"
            "            for btn in root.findChildren(QPushButton):\n"
            "                if btn.text().endswith('…'):\n"
            "                    issues.append(f'{tag}:btn:{btn.text()}')\n"
            "        p.set_settings_view_mode('simple', persist=False); app.processEvents()\n"
            "        if p.simple_settings_view.scroll_area.horizontalScrollBar().maximum() != 0:\n"
            "            issues.append('simple:hscroll')\n"
            "        scan(p.simple_settings_view, 'simple')\n"
            "        p.settings_search_edit.setText('语音'); app.processEvents()\n"
            "        if p.settings_search_view.scroll_area.horizontalScrollBar().maximum() != 0:\n"
            "            issues.append('search:hscroll')\n"
            "        scan(p.settings_search_view, 'search')\n"
            "        p.settings_search_edit.clear(); app.processEvents()\n"
            "        p.set_settings_view_mode('advanced', persist=False)\n"
            "        for sz in ((450, 580), (450, 690), (490, 690)):\n"
            "            p.resize(*sz); app.processEvents()\n"
            "            for tidx in range(p.settings_tabs.count()):\n"
            "                p.settings_tabs.setCurrentIndex(tidx); app.processEvents()\n"
            "                scroll = p.settings_tabs.widget(tidx)\n"
            "                if scroll.horizontalScrollBar().maximum() != 0:\n"
            "                    issues.append(f'{sz[0]}x{sz[1]}:tab{tidx}:hscroll:{scroll.horizontalScrollBar().maximum()}')\n"
            "                if sz == (450, 580):\n"
            "                    for tm in (('local', 'api') if tidx == 4 else ('default',)):\n"
            "                        if tidx == 4:\n"
            "                            p.tts_mode.setCurrentIndex(p.tts_mode.findData(tm)); app.processEvents()\n"
            "                        scan(scroll, f'tab{tidx}_{tm}')\n"
            "        p.resize(450, 690); p.settings_tabs.setCurrentIndex(3); app.processEvents()\n"
            "        for attr in ('quiet_start_spin', 'quiet_end_spin'):\n"
            "            sp = getattr(p, attr)\n"
            "            for h_val, h_txt in ((0, '00 时'), (23, '23 时')):\n"
            "                sp.setValue(h_val); app.processEvents()\n"
            "                le = sp.lineEdit()\n"
            "                adv = max(sp.fontMetrics().horizontalAdvance(h_txt), le.fontMetrics().horizontalAdvance(h_txt))\n"
            "                if sp.text() != h_txt or le.contentsRect().width() < adv + 4:\n"
            "                    issues.append(f'dpi150:{attr}:{h_txt}:cr={le.contentsRect().width()}<adv={adv}+4')\n"
            "        from focus_timer import FocusDialog, Pomodoro\n"
            "        fdlg = FocusDialog(Pomodoro(), ambient_mode='rain', ambient_volume=100)\n"
            "        fdlg.show(); app.processEvents()\n"
            "        fsp = fdlg.ambient_volume; fle = fsp.lineEdit()\n"
            "        fadv = max(fsp.fontMetrics().horizontalAdvance('100%'), fle.fontMetrics().horizontalAdvance('100%'))\n"
            "        if fsp.text() != '100%' or fle.contentsRect().width() < fadv + 4:\n"
            "            issues.append(f'dpi150:focus_ambient_volume:cr={fle.contentsRect().width()}<adv={fadv}+4')\n"
            "        fdlg.close()\n"
            "        p.resize(490, 690)\n"
            "        p.settings_tabs.setCurrentIndex(2); app.processEvents()\n"
            "        if p.settings_tabs.widget(2).verticalScrollBar().maximum() != 0:\n"
            "            issues.append(f'tab2:vscroll:{p.settings_tabs.widget(2).verticalScrollBar().maximum()}')\n"
            "        c.shutdown()\n"
            "        assert p.devicePixelRatioF() >= 1.5, p.devicePixelRatioF()\n"
            "        assert not issues, issues\n"
            "        print('V42_DPI_150_OK')\n"
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["QT_SCALE_FACTOR"] = "1.5"
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"150% DPI 校验失败:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        self.assertIn("V42_DPI_150_OK", res.stdout)

    def test_short_spinbox_zero_truncation_and_5_tabs_zero_hscroll_450_490(self):
        """回归断言：勿扰时段 _HourSpinBox、FocusDialog.ambient_volume 零截断及 450x690/490x690 全 5 页签零横向溢出。"""
        from focus_timer import FocusDialog, Pomodoro

        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()
        p.set_settings_view_mode("advanced", persist=False)
        self.app.processEvents()

        # 1. 450x690 与 490x690 下 5 个页签 horizontalScrollBar().maximum() 均为 0
        for width, height in ((450, 690), (490, 690)):
            p.resize(width, height)
            self.app.processEvents()
            for tidx in range(p.settings_tabs.count()):
                p.settings_tabs.setCurrentIndex(tidx)
                self.app.processEvents()
                scroll = p.settings_tabs.widget(tidx)
                self.assertIsInstance(scroll, QScrollArea)
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    f"{width}x{height} 下 Tab {tidx} 出现水平滚动条",
                )

        # 2. _HourSpinBox 在 "00 时" 与 "23 时" 下文本净宽零截断且宽度受控
        p.resize(450, 690)
        p.settings_tabs.setCurrentIndex(3)
        self.app.processEvents()
        for attr in ("quiet_start_spin", "quiet_end_spin"):
            spin = getattr(p, attr)
            self.assertGreaterEqual(spin.width(), 100)
            self.assertLessEqual(spin.width(), 116)
            for hour_val, expected_text in ((0, "00 时"), (23, "23 时")):
                spin.setValue(hour_val)
                self.app.processEvents()
                self.assertEqual(spin.text(), expected_text)
                le = spin.lineEdit()
                self.assertIsNotNone(le)
                assert le is not None
                text_px = max(
                    spin.fontMetrics().horizontalAdvance(expected_text),
                    le.fontMetrics().horizontalAdvance(expected_text),
                )
                self.assertGreaterEqual(
                    le.contentsRect().width(),
                    text_px + 4,
                    f"{attr} 在 {expected_text!r} 下发生截断: cr={le.contentsRect().width()} < {text_px}+4",
                )

        # 3. FocusDialog.ambient_volume 在 "100%" 下保持紧凑宽度且文本净宽零截断
        dlg = FocusDialog(Pomodoro(), ambient_mode="rain", ambient_volume=100)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        amb_spin = dlg.ambient_volume
        self.assertEqual(amb_spin.text(), "100%")
        self.assertGreaterEqual(amb_spin.width(), 64)
        self.assertLessEqual(amb_spin.width(), 82)
        amb_le = amb_spin.lineEdit()
        self.assertIsNotNone(amb_le)
        assert amb_le is not None
        amb_text_px = max(
            amb_spin.fontMetrics().horizontalAdvance("100%"),
            amb_le.fontMetrics().horizontalAdvance("100%"),
        )
        self.assertGreaterEqual(
            amb_le.contentsRect().width(),
            amb_text_px + 4,
            f"FocusDialog.ambient_volume 在 '100%' 下发生截断: cr={amb_le.contentsRect().width()} < {amb_text_px}+4",
        )


if __name__ == "__main__":
    unittest.main()

"""R3 Wave 1A 单元测试：UI P0 硬伤清零 + 全局控件鼠标滚轮防误改。"""
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QDate, QEvent, QPoint, QPointF, Qt, QTime
    from PySide6.QtGui import QFont, QPixmap, QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QDateEdit,
        QDialogButtonBox,
        QDoubleSpinBox,
        QPlainTextEdit,
        QScrollArea,
        QSlider,
        QSpinBox,
        QTimeEdit,
        QToolButton,
        QVBoxLayout,
        QWidget,
    )
    from agenda import Agenda
    from agenda_editor import AgendaEditor
    from archive_quote_card import QuoteEditor
    from chat_archive import ChatArchiveDialog
    from chat_history import ChatHistory
    import chat_panel
    from focus_timer import FocusDialog, Pomodoro
    import main
    from settings_widgets import (
        NoWheelEventFilter,
        _AutoHeightLabel,
        ensure_ui_icons_registered,
        install_no_wheel_guard,
    )


def _make_wheel_event(widget: QWidget, delta_y: int = -120) -> QWheelEvent:
    center = QPointF(max(1, widget.width() // 2), max(1, widget.height() // 2))
    gpos = QPointF(widget.mapToGlobal(center.toPoint()))
    return QWheelEvent(
        center,
        gpos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R3Wave1UiP0Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r3w1a-", dir=Path(__file__).parent)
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

    # ---- 1. 全局控件鼠标滚轮防误改 ----

    def test_no_wheel_guard_idempotent_blocks_controls_allows_open_combo_and_scrollbar(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.resize(320, 140)
        body = QWidget()
        layout = QVBoxLayout(body)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(50)
        spin = QSpinBox()
        spin.setRange(0, 100)
        spin.setValue(25)
        dspin = QDoubleSpinBox()
        dspin.setRange(0.5, 2.0)
        dspin.setSingleStep(0.1)
        dspin.setValue(1.0)
        date_edit = QDateEdit(QDate(2026, 11, 20))
        time_edit = QTimeEdit(QTime(14, 30))
        combo = QComboBox()
        combo.addItems(["选项一", "选项二", "选项三"])
        combo.setCurrentIndex(1)
        spacer = QWidget()
        spacer.setFixedHeight(360)
        for w in (slider, spin, dspin, date_edit, time_edit, combo, spacer):
            layout.addWidget(w)
        scroll.setWidget(body)
        self.addCleanup(scroll.close)

        guard1 = install_no_wheel_guard(scroll)
        guard2 = install_no_wheel_guard(scroll)
        self.assertIsInstance(guard1, NoWheelEventFilter)
        self.assertIs(guard1, guard2)

        scroll.show()
        self.app.processEvents()

        # 全部目标控件均标记防重复属性，滚动条本身不被误拦
        for w in (slider, spin, dspin, date_edit, time_edit, combo):
            self.assertTrue(bool(w.property("_miku_no_wheel_guarded")))
        self.assertFalse(bool(scroll.verticalScrollBar().property("_miku_no_wheel_guarded")))

        # 未展开下拉框、滑块、数值框与日期/时间框在滚轮事件下绝不改值且事件被 ignore 以便冒泡
        for w, getter, expected in (
            (slider, slider.value, 50),
            (spin, spin.value, 25),
            (dspin, lambda: round(dspin.value(), 2), 1.0),
            (date_edit, date_edit.date, QDate(2026, 11, 20)),
            (time_edit, time_edit.time, QTime(14, 30)),
            (combo, combo.currentIndex, 1),
        ):
            ev = _make_wheel_event(w, -120)
            self.app.sendEvent(w, ev)
            self.assertFalse(ev.isAccepted(), msg=f"{type(w).__name__} 滚轮事件应被 ignore 以便冒泡")
            self.assertEqual(getter(), expected, msg=f"{type(w).__name__} 滚轮不应误改值")

        # QScrollBar 自身滚轮不被拦截，可正常滚动外层 QScrollArea
        vbar = scroll.verticalScrollBar()
        self.assertGreater(vbar.maximum(), 0)
        vbar.setValue(0)
        bar_ev = _make_wheel_event(vbar, -120)
        self.app.sendEvent(vbar, bar_ev)
        self.assertGreater(vbar.value(), 0)

        # QComboBox 下拉列表展开时放行滚轮
        combo.showPopup()
        self.app.processEvents()
        self.assertTrue(combo.view().isVisible())
        popup_ev = _make_wheel_event(combo, -120)
        self.assertFalse(guard1.eventFilter(combo, popup_ev))
        combo.hidePopup()

        # 动态新增子控件也会通过 ChildAdded / ChildPolished 自动获得守卫
        late_spin = QSpinBox()
        late_spin.setRange(0, 100)
        late_spin.setValue(42)
        layout.addWidget(late_spin)
        install_no_wheel_guard(scroll)
        late_ev = _make_wheel_event(late_spin, 120)
        self.app.sendEvent(late_spin, late_ev)
        self.assertFalse(late_ev.isAccepted())
        self.assertEqual(late_spin.value(), 42)

    def test_no_wheel_guard_active_on_panel_agenda_focus_and_archive(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # ChatPanel 内的滑块、下拉框、数值框、浮点微调框均防滚轮误改
        orig_size = p.size.value()
        orig_skin = p.skin_choice.currentIndex()
        orig_vol = p.volume.value()
        orig_speed = round(p.tts_local_speed.value(), 2)
        for w in (p.size, p.skin_choice, p.volume, p.tts_local_speed):
            ev = _make_wheel_event(w, -120)
            self.app.sendEvent(w, ev)
            self.assertFalse(ev.isAccepted())
        self.assertEqual(p.size.value(), orig_size)
        self.assertEqual(p.skin_choice.currentIndex(), orig_skin)
        self.assertEqual(p.volume.value(), orig_vol)
        self.assertEqual(round(p.tts_local_speed.value(), 2), orig_speed)

        # FocusDialog 防滚轮误改
        pomodoro = Pomodoro()
        focus_dlg = FocusDialog(pomodoro)
        self.addCleanup(focus_dlg.close)
        focus_dlg.show()
        self.app.processEvents()
        orig_focus = focus_dlg.focus_minutes.value()
        orig_amb = focus_dlg.ambient_combo.currentIndex()
        orig_amb_vol = focus_dlg.ambient_volume.value()
        for w in (focus_dlg.focus_minutes, focus_dlg.ambient_combo, focus_dlg.ambient_volume):
            ev = _make_wheel_event(w, -120)
            self.app.sendEvent(w, ev)
            self.assertFalse(ev.isAccepted())
        self.assertEqual(focus_dlg.focus_minutes.value(), orig_focus)
        self.assertEqual(focus_dlg.ambient_combo.currentIndex(), orig_amb)
        self.assertEqual(focus_dlg.ambient_volume.value(), orig_amb_vol)

        # AgendaEditor 防滚轮误改
        store = Agenda(Path(self.temp))
        agenda_dlg = AgendaEditor(store, lambda: datetime(2026, 11, 20, 14, 0))
        self.addCleanup(agenda_dlg.close)
        agenda_dlg.show()
        self.app.processEvents()
        orig_date = agenda_dlg.date.date()
        orig_time = agenda_dlg.time.time()
        orig_filter = agenda_dlg.list_filter.currentIndex()
        for w in (agenda_dlg.date, agenda_dlg.time, agenda_dlg.list_filter):
            ev = _make_wheel_event(w, -120)
            self.app.sendEvent(w, ev)
            self.assertFalse(ev.isAccepted())
        self.assertEqual(agenda_dlg.date.date(), orig_date)
        self.assertEqual(agenda_dlg.time.time(), orig_time)
        self.assertEqual(agenda_dlg.list_filter.currentIndex(), orig_filter)

        # ChatArchiveDialog 已挂载滚轮防误改守卫
        archive_dlg = ChatArchiveDialog(ChatHistory(Path(self.temp)))
        self.addCleanup(archive_dlg.close)
        self.assertIsInstance(getattr(archive_dlg, "_miku_no_wheel_filter", None), NoWheelEventFilter)

    # ---- 2. UI-P0-1: _AutoHeightLabel 彻底消除 +4px 单调增高泄漏 ----

    def test_auto_height_label_no_monotonic_leak_preserves_angle_brackets_and_reacts_to_font(self):
        self.assertIs(chat_panel._AutoHeightLabel, _AutoHeightLabel)

        # (a) 真实设置页多次 490->450->490 缩放循环后高度严格收敛，零逐次递增泄漏
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(0)
        p.resize(490, 690)
        p.show()
        self.app.processEvents()
        p.weather_place.setText("南京市溧水区")
        p.weather_info.setText("溧水区 · 江苏省 · 阴天\n13.1 °C · 23:45")
        self.app.processEvents()
        baseline_hint_h = p.weather_offline_hint.minimumHeight()
        baseline_info_h = p.weather_info.minimumHeight()
        self.assertGreater(baseline_hint_h, 0)
        self.assertGreater(baseline_info_h, 0)

        for _ in range(5):
            p.resize(450, 580)
            self.app.processEvents()
            p.resize(490, 690)
            self.app.processEvents()

        self.assertEqual(p.weather_offline_hint.minimumHeight(), baseline_hint_h)
        self.assertEqual(p.weather_info.minimumHeight(), baseline_info_h)

        # (b) 独立验证：窄宽 (<80px) 不锁死错误高；纯文本 <...> 不被正则误剥；字体变化时重算
        lbl = _AutoHeightLabel()
        self.addCleanup(lbl.close)
        lbl.setTextFormat(Qt.PlainText)
        plain_with_brackets = "提示：<城市名称> 或 <纬度, 经度> 坐标格式示例 " * 6
        lbl.resize(30, 20)
        lbl.setText(plain_with_brackets)
        self.assertEqual(lbl.minimumHeight(), 0)

        lbl.resize(220, 40)
        lbl.show()
        self.app.processEvents()
        h_plain = lbl.minimumHeight()
        self.assertGreater(h_plain, lbl.fontMetrics().height() * 2)

        # 若错误地用正则剥掉 <...>，相同文本去括号后会明显变矮；验证纯文本完整计入宽度
        stripped = plain_with_brackets.replace("<城市名称>", "").replace("<纬度, 经度>", "")
        lbl_stripped = _AutoHeightLabel()
        self.addCleanup(lbl_stripped.close)
        lbl_stripped.setTextFormat(Qt.PlainText)
        lbl_stripped.resize(220, 40)
        lbl_stripped.setText(stripped)
        lbl_stripped.show()
        self.app.processEvents()
        self.assertGreater(h_plain, lbl_stripped.minimumHeight())

        # 富文本模式正确按 HTML 解析换行
        lbl_rich = _AutoHeightLabel()
        self.addCleanup(lbl_rich.close)
        lbl_rich.setTextFormat(Qt.RichText)
        lbl_rich.resize(240, 40)
        lbl_rich.setText("<b>第一行</b><br>第二行<br>第三行")
        lbl_rich.show()
        self.app.processEvents()
        self.assertGreaterEqual(lbl_rich.minimumHeight(), lbl_rich.fontMetrics().height() * 3)

        # 字体放大与还原触发 changeEvent(FontChange) 重算高度，且可回落
        big_font = QFont(lbl.font())
        big_font.setPointSize(max(16, (big_font.pointSize() if big_font.pointSize() > 0 else 10) + 6))
        orig_font = QFont(lbl.font())
        lbl.setFont(big_font)
        self.app.processEvents()
        self.assertGreater(lbl.minimumHeight(), h_plain)
        lbl.setFont(orig_font)
        self.app.processEvents()
        self.assertEqual(lbl.minimumHeight(), h_plain)

    # ---- 3. UI-P0-2: 450px 最小窗宽下 5 个设置子页签零溢出、零箭头、无半截字 ----

    def test_settings_5_tabs_compact_no_overflow_no_scroll_buttons_at_450px(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        expected_titles = ["外观显示", "对话人设", "音乐白噪", "作息按键", "初音语音"]
        tb = p.settings_tabs.tabBar()
        self.assertEqual([p.settings_tabs.tabText(i) for i in range(p.settings_tabs.count())], expected_titles)
        self.assertFalse(p.settings_tabs.usesScrollButtons())
        self.assertTrue(tb.expanding())
        visible_scroll_arrows = [b for b in tb.findChildren(QToolButton) if b.isVisible()]
        self.assertEqual(visible_scroll_arrows, [], "450px 宽度下设置页签不应出现 < > 滚动箭头")

        fm = tb.fontMetrics()
        tabs_w = p.settings_tabs.width()
        for i, title in enumerate(expected_titles):
            rect = tb.tabRect(i)
            text_w = fm.horizontalAdvance(title)
            self.assertLess(rect.right(), tabs_w, msg=f"页签 {title} 右边界 {rect.right()} 超出容器宽度 {tabs_w}")
            self.assertGreaterEqual(
                rect.width(),
                text_w + 6,
                msg=f"页签 {title} 宽 {rect.width()} 不足以完整显示文案宽 {text_w}",
            )

    # ---- 4. UI-P0-3: AgendaEditor 下拉/微调箭头图标注册与可见渲染 ----

    def test_agenda_editor_registers_and_styles_chevron_arrows(self):
        self.assertTrue(ensure_ui_icons_registered())
        for res in (
            ":/miku_ui/chevron_down.png",
            ":/miku_ui/chevron_up.png",
            ":/miku_ui/chevron_down_disabled.png",
            ":/miku_ui/chevron_up_disabled.png",
        ):
            pix = QPixmap(res)
            self.assertFalse(pix.isNull(), msg=f"Qt 内嵌箭头资源缺失: {res}")

        store = Agenda(Path(self.temp))
        dlg = AgendaEditor(store, lambda: datetime(2026, 11, 20, 14, 0))
        self.addCleanup(dlg.close)
        css = dlg.styleSheet()
        self.assertIn("QDateEdit::down-arrow", css)
        self.assertIn("QTimeEdit::up-arrow", css)
        self.assertIn("QTimeEdit::down-arrow", css)
        self.assertIn(":/miku_ui/chevron_down.png", css)
        self.assertIn(":/miku_ui/chevron_up.png", css)

        dlg.show()
        self.app.processEvents()
        # 抓取 QDateEdit / QTimeEdit / QComboBox 右侧按钮区域，确认实际绘制出了深青绿色箭头像素
        for name, widget in (("date", dlg.date), ("time", dlg.time), ("list_filter", dlg.list_filter)):
            img = widget.grab().toImage()
            self.assertFalse(img.isNull())
            start_x = max(0, img.width() - 24)
            dark_pixels = 0
            top_half_dark = 0
            bottom_half_dark = 0
            mid_y = img.height() // 2
            for x in range(start_x, img.width() - 2):
                for y in range(2, img.height() - 2):
                    c = img.pixelColor(x, y)
                    # 2x 抗锯齿青绿箭头 (#487e70) 叠在浅青底 (#f2f8f4) 上明显偏暗
                    if c.red() < 165 and c.green() < 195:
                        dark_pixels += 1
                        if y < mid_y:
                            top_half_dark += 1
                        elif y > mid_y:
                            bottom_half_dark += 1
            self.assertGreaterEqual(dark_pixels, 8, msg=f"AgendaEditor.{name} 右侧按钮未检测到可见箭头像素")
            if name == "time":
                self.assertGreaterEqual(top_half_dark, 4, msg="AgendaEditor.time 上箭头未检测到可见像素")
                self.assertGreaterEqual(bottom_half_dark, 4, msg="AgendaEditor.time 下箭头未检测到可见像素")

    # ---- 5. UI-P0-5: memory_toast 按可用宽度动态省略，不被右侧按钮裁切 ----

    def test_memory_toast_elides_dynamically_by_width_and_updates_on_resize(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(0)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()

        long_note = "我最近每天晚上都会在书桌旁喝一杯温热的宇治抹茶拿铁并听初音未来的经典钢琴曲"
        p.show_memory_toast("card-long-1", long_note)
        self.app.processEvents()

        self.assertFalse(p.memory_toast.isHidden())
        self.assertEqual(p.memory_toast_label.toolTip(), long_note)
        narrow_text = p.memory_toast_label.text()
        self.assertIn("Miku 记进手账了", narrow_text)
        self.assertTrue(narrow_text.endswith("…"))
        # 文案绘制宽度不超出标签自身可用宽度，且标签右缘严格位于「查看」按钮左侧
        fm = p.memory_toast_label.fontMetrics()
        self.assertLessEqual(
            fm.horizontalAdvance(narrow_text),
            p.memory_toast_label.width(),
            msg="450px 下 memory_toast 文案宽超出标签宽度导致被裁切",
        )
        self.assertLess(
            p.memory_toast_label.geometry().right(),
            p.memory_toast_view_button.geometry().left(),
        )

        # 拉宽窗口后应显示更多字符（彻底废除 clean[:21] 硬切片）
        p.resize(720, 620)
        self.app.processEvents()
        wide_text = p.memory_toast_label.text()
        self.assertGreater(len(wide_text), len(narrow_text))
        self.assertLessEqual(fm.horizontalAdvance(wide_text), p.memory_toast_label.width())

        # 缩回 450px 后重新优雅省略
        p.resize(450, 580)
        self.app.processEvents()
        self.assertEqual(p.memory_toast_label.text(), narrow_text)

    # ---- 6. UI-P0-6: ChatArchiveDialog 搜索结果零横向滚动条且无右侧截断 ----

    def test_chat_archive_search_results_zero_horizontal_scrollbar_and_full_wrap(self):
        root = Path(self.temp) / "archive_wrap"
        root.mkdir()
        long_cn = "关键检索词：" + "这是一段用于验证归档搜索结果在窄窗下自动折行且不出现横向滚动条的长句子" * 3
        long_url = "关键检索词：https://example.com/very/long/unbroken/path/" + "abcdef0123456789" * 8
        rows = [
            {"role": "user", "text": long_cn, "time": "2026-11-20T10:00:00"},
            {"role": "assistant", "text": long_url, "time": "2026-11-20T10:01:00"},
        ]
        (root / "conversation.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        dlg = ChatArchiveDialog(ChatHistory(root))
        self.addCleanup(dlg.close)
        dlg.resize(320, 480)
        dlg.show()
        self.app.processEvents()

        self.assertEqual(dlg.results.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        dlg.search_input.setText("关键检索词")
        dlg.search_input.returnPressed.emit()
        for _ in range(100):
            if dlg.results.count() == 2:
                break
            QTest.qWait(15)
        self.assertEqual(dlg.results.count(), 2)
        self.app.processEvents()

        self.assertEqual(dlg.results.horizontalScrollBar().maximum(), 0)
        vp_w = dlg.results.viewport().width()
        line_h = dlg.results.fontMetrics().height()
        for i in range(dlg.results.count()):
            rect = dlg.results.visualItemRect(dlg.results.item(i))
            self.assertLessEqual(rect.width(), vp_w, msg=f"结果第 {i} 条宽 {rect.width()} 超出视口宽 {vp_w}")
            self.assertGreater(rect.height(), line_h * 3, msg=f"结果第 {i} 条未在窄视口下多行折行")

    # ---- 7. UI-P0-7: 隐藏 api_key_notice / tts_api_key_notice 彻底折叠行占位 ----

    def test_hidden_api_key_notices_collapse_form_row_with_zero_extra_gap(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(490, 690)
        p.show()
        self.app.processEvents()

        # Tab 1: AI 接口密钥提示行默认折叠，与正常相邻行间距一致（无 24px 空白缝）
        p.settings_tabs.setCurrentIndex(1)
        p.api_base_url.setText("https://api.deepseek.com/v1")
        p.api_key.setText("sk-normal-key")
        p._refresh_api_key_notice()
        self.app.processEvents()
        self.assertFalse(p._ai_form.isRowVisible(p.api_key_notice))
        normal_gap_ai = p.api_key.geometry().top() - p.api_base_url.geometry().bottom()
        collapsed_gap_ai = p.api_model.geometry().top() - p.api_key.geometry().bottom()
        self.assertLessEqual(
            abs(collapsed_gap_ai - normal_gap_ai),
            3,
            msg=f"隐藏 api_key_notice 后出现异常空白缝: {collapsed_gap_ai}px vs 正常行距 {normal_gap_ai}px",
        )

        # 显示提示时该行展开，再次隐藏后恢复折叠
        p.api_key.setText("dpapi:foreign_cipher")
        self.app.processEvents()
        self.assertTrue(p._ai_form.isRowVisible(p.api_key_notice))
        expanded_gap_ai = p.api_model.geometry().top() - p.api_key.geometry().bottom()
        self.assertGreater(expanded_gap_ai, collapsed_gap_ai + 12)

        p.api_key.setText("sk-normal-key")
        self.app.processEvents()
        self.assertFalse(p._ai_form.isRowVisible(p.api_key_notice))
        self.assertEqual(p.api_model.geometry().top() - p.api_key.geometry().bottom(), collapsed_gap_ai)

        # Tab 4: 外部语音 API 密钥提示行同样用 setRowVisible 彻底折叠
        p.settings_tabs.setCurrentIndex(4)
        p.tts_mode.setCurrentIndex(p.tts_mode.findData("api"))
        p.tts_api_key.setText("sk-voice-normal")
        p._refresh_tts_api_key_notice()
        self.app.processEvents()
        self.assertFalse(p._tts_api_form.isRowVisible(p.tts_api_key_notice))
        normal_gap_tts = p.tts_api_key.geometry().top() - p.tts_api_url.geometry().bottom()
        collapsed_gap_tts = p.tts_api_model.geometry().top() - p.tts_api_key.geometry().bottom()
        self.assertLessEqual(
            abs(collapsed_gap_tts - normal_gap_tts),
            3,
            msg=f"隐藏 tts_api_key_notice 后出现异常空白缝: {collapsed_gap_tts}px vs 正常行距 {normal_gap_tts}px",
        )

        p.tts_api_key.setText("dpapi:foreign_voice")
        self.app.processEvents()
        self.assertTrue(p._tts_api_form.isRowVisible(p.tts_api_key_notice))
        self.assertGreater(p.tts_api_model.geometry().top() - p.tts_api_key.geometry().bottom(), collapsed_gap_tts + 12)

    # ---- 8. UI-P0-8: QuoteEditor & JournalPage.edit_note 宣纸浅青底圆角样式 ----

    def test_quote_editor_and_journal_note_dialog_use_unified_theme(self):
        quote = {
            "target": 2,
            "messages": [
                {"seq": 1, "role": "user", "time": "2026-11-20T10:00:00", "text": "前文"},
                {"seq": 2, "role": "assistant", "time": "2026-11-20T10:01:00", "text": "目标句"},
            ],
        }
        qe = QuoteEditor(quote, self.c.panel)
        self.addCleanup(qe.close)
        qe_css = qe.styleSheet()
        self.assertEqual(qe.objectName(), "quoteEditor")
        self.assertIn("#f5faf7", qe_css)
        self.assertIn("border: 1px solid #cfe0d8", qe_css)
        self.assertIn("border-radius: 10px", qe_css)
        self.assertIn("#397e6e", qe_css)
        self.assertEqual(qe.save_button.objectName(), "primary")

        note_dlg, note_editor = self.c.panel.journal._build_note_editor_dialog(new=True)
        self.addCleanup(note_dlg.close)
        note_css = note_dlg.styleSheet()
        self.assertEqual(note_dlg.objectName(), "journalNoteDialog")
        self.assertIn("#f5faf7", note_css)
        self.assertIn("border: 1px solid #cfe0d8", note_css)
        self.assertIn("border-radius: 10px", note_css)
        self.assertIn("#397e6e", note_css)
        self.assertIsInstance(note_editor, QPlainTextEdit)
        save_btn = note_dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Save)
        self.assertEqual(save_btn.objectName(), "primary")


if __name__ == "__main__":
    unittest.main()

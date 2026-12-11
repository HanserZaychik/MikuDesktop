"""R3 Wave 2A 单元测试：双字体锁定生效、S1 青竹复选框/滑块与内存图标、S3 聊天气泡卡片化、S5 设置白卡化、手账呼吸感与引文卡字体。"""
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QEventLoop, QPoint, Qt, QTimer, QUrl
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QFrame,
        QScrollArea,
        QSlider,
        QVBoxLayout,
        QWidget,
    )
    from archive_quote_card import ArchiveQuoteCard, QuoteEditor
    import chat_panel
    from desktop_memory import DesktopMemory
    import main
    from memory_journal import _JournalEntryDelegate
    import miku_fonts
    import settings_store
    from settings_widgets import ensure_ui_icons_registered


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R3Wave2FontsAndPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r3w2a-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        # 确保默认锁定手写清楷模式
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)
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

    # ---- 1. 内存 RCC 白色对勾图标 + S1 全局青竹 QCheckBox & QSlider ----

    def test_memory_rcc_check_white_icons_and_s1_bamboo_checkbox_slider_qss(self):
        self.assertTrue(ensure_ui_icons_registered())
        self.assertIsNotNone(getattr(sys, "_miku_ui_icon_rcc_refs", None))

        for res in (":/miku_ui/check_white.png", ":/miku_ui/check_white_disabled.png"):
            pix = QPixmap(res)
            self.assertFalse(pix.isNull(), msg=f"内存图标缺失: {res}")
            self.assertEqual((pix.width(), pix.height()), (24, 24))
            img = pix.toImage()
            bright_px = sum(
                1
                for y in range(img.height())
                for x in range(img.width())
                if img.pixelColor(x, y).alpha() > 150 and img.pixelColor(x, y).red() > 220
            )
            self.assertGreaterEqual(bright_px, 25, msg=f"对勾图标 {res} 有效白色像素不足")

        css = chat_panel.STYLE
        for snippet in (
            "QCheckBox::indicator",
            "border-radius: 4px",
            "#b5cdc2",
            "QCheckBox::indicator:checked",
            "url(:/miku_ui/check_white.png)",
            "url(:/miku_ui/check_white_disabled.png)",
            "QSlider::groove:horizontal",
            "#dbe9e2",
            "QSlider::sub-page:horizontal",
            "#397e6e",
            "QSlider::handle:horizontal",
            "2px solid #397e6e",
            "#edf8f3",
        ):
            self.assertIn(snippet, css, msg=f"STYLE 缺少 S1 关键样式片段: {snippet}")

        host = QWidget()
        lay = QVBoxLayout(host)
        cb = QCheckBox("测试青竹复选框")
        cb.setChecked(True)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(0, 100)
        sl.setValue(50)
        lay.addWidget(cb)
        lay.addWidget(sl)
        host.resize(260, 100)
        self.addCleanup(host.close)
        host.show()
        self.app.processEvents()

        cb_img = cb.grab().toImage()
        teal_cb = sum(
            1
            for y in range(cb_img.height())
            for x in range(min(26, cb_img.width()))
            if cb_img.pixelColor(x, y).name().lower() == "#397e6e"
        )
        white_cb = sum(
            1
            for y in range(cb_img.height())
            for x in range(min(26, cb_img.width()))
            if cb_img.pixelColor(x, y).red() > 235
            and cb_img.pixelColor(x, y).green() > 235
            and cb_img.pixelColor(x, y).blue() > 235
        )
        self.assertGreaterEqual(teal_cb, 120)
        self.assertGreaterEqual(white_cb, 20)

        sl_img = sl.grab().toImage()
        teal_sl = sum(
            1
            for y in range(sl_img.height())
            for x in range(sl_img.width())
            if sl_img.pixelColor(x, y).name().lower() == "#397e6e"
        )
        groove_sl = sum(
            1
            for y in range(sl_img.height())
            for x in range(sl_img.width())
            if sl_img.pixelColor(x, y).name().lower() == "#dbe9e2"
        )
        self.assertGreaterEqual(teal_sl, 100)
        self.assertGreaterEqual(groove_sl, 100)

    # ---- 2. 默认双字体锁定生效 + 无多余开关 + main.py 行数红线 ----

    def test_locked_dual_fonts_no_switcher_and_main_line_limit(self):
        speech_fam, lot_fam = miku_fonts.ensure_miku_fonts_loaded()
        self.assertIn("LXGW WenKai", speech_fam)
        self.assertTrue(bool(lot_fam))
        self.assertEqual(miku_fonts.current_font_mode(), miku_fonts.FONT_MODE_HANDWRITING)

        # 按用户拍板：不增加字体切换配置项与设置页下拉框
        self.assertNotIn("miku_font_mode", settings_store.DEFAULTS)
        self.assertFalse(hasattr(self.c.panel, "miku_font_mode"))

        main_lines = len((ROOT / "main.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(main_lines, 1645, msg=f"main.py 行数超出红线: {main_lines}")

    # ---- 3. S3 聊天气泡卡片化：Miku 霞鹜文楷+黛竹青、用户雅黑、思维链引用块与流式预览 ----

    def test_chat_bubbles_miku_wenkai_daizhuqing_user_yahei_thinking_and_stream(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()

        c.store.append("user", "今天也辛苦啦，记得喝口温水。")
        c.save_chat_message(
            "assistant",
            "嗯嗯，Master 也别太累着自己呀♪",
            thinking="先温柔回应，再轻轻叮嘱休息。",
        )
        p.redraw()
        self.app.processEvents()

        # 严格保持 1 句问候 + 每条消息 2 个块
        self.assertEqual(p.transcript.document().blockCount(), 1 + 2 * 2)

        full_html = p.transcript.toHtml()
        self.assertIn("LXGW WenKai", full_html)
        self.assertIn("#1e6b58", full_html.lower())
        self.assertIn("#f1faf6", full_html.lower())
        self.assertIn("#e8f2ec", full_html.lower())
        self.assertIn("#244038", full_html.lower())

        # 分别校验用户消息 HTML 片段与 Miku 消息 HTML 片段互不串味
        user_frag = p._format_message_html(0, c.store.records[0])
        miku_frag = p._format_message_html(1, c.store.records[1])
        self.assertIn("Microsoft YaHei", user_frag)
        self.assertIn("#244038", user_frag)
        self.assertIn("#E8F2EC", user_frag)
        self.assertNotIn("LXGW WenKai", user_frag)

        self.assertIn("LXGW WenKai", miku_frag)
        self.assertIn("#1E6B58", miku_frag)
        self.assertIn("#F1FAF6", miku_frag)
        self.assertIn("#C8E4D8", miku_frag)

        # 展开思考链：不破坏 2 块契约，HTML 包含左侧青竹竖线与浅青底，视口实际绘制出圆角卡边框与竖线像素
        p.transcript.anchorClicked.emit(QUrl("miku-thinking:1"))
        self.app.processEvents()
        self.assertEqual(p.transcript.document().blockCount(), 1 + 2 * 2)
        expanded_frag = p._format_message_html(1, c.store.records[1])
        self.assertIn("border-left:3px solid #7ab5a2", expanded_frag)
        self.assertIn("#F4FAF7", expanded_frag)

        vp_img = p.transcript.viewport().grab().toImage()
        hits = {}
        for y in range(vp_img.height()):
            for x in range(vp_img.width()):
                col = vp_img.pixelColor(x, y).name().lower()
                if col in ("#f1faf6", "#c8e4d8", "#e8f2ec", "#d1e3d9", "#f4faf7", "#7ab5a2"):
                    hits[col] = hits.get(col, 0) + 1
        self.assertGreater(hits.get("#f1faf6", 0), 1000)
        self.assertGreater(hits.get("#c8e4d8", 0), 100)
        self.assertGreater(hits.get("#e8f2ec", 0), 500)
        self.assertGreater(hits.get("#d1e3d9", 0), 100)
        self.assertGreater(hits.get("#f4faf7", 0), 100)
        self.assertGreater(hits.get("#7ab5a2", 0), 10)

        # 流式预览槽：正文态同步使用霞鹜文楷 + 黛竹青 #1E6B58，思考态切回雅黑灰绿
        p.update_stream_preview("正在为你轻声哼唱一段旋律♪", phase="answer")
        self.app.processEvents()
        self.assertIn("LXGW WenKai", p.stream_preview_label.styleSheet())
        self.assertIn("#1E6B58", p.stream_preview_label.styleSheet())

        p.update_stream_preview("", phase="thinking", thinking_chars=36)
        self.app.processEvents()
        self.assertIn("Microsoft YaHei", p.stream_preview_label.styleSheet())
        self.assertNotIn("LXGW WenKai", p.stream_preview_label.styleSheet())
        p.clear_stream_preview()

    # ---- 4. S5 设置页分块白卡化、死 QSS 清理与零溢出验证 ----

    def test_s5_settings_white_cards_dead_qss_cleanup_and_geometry(self):
        self.assertNotIn("storageCard", chat_panel.STYLE)
        self.assertIn("QFrame#settingsCard", chat_panel.STYLE)

        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()

        # 5 个设置页签均具备白底分组卡片
        for tab_idx in range(p.settings_tabs.count()):
            scroll = p.settings_tabs.widget(tab_idx)
            self.assertIsInstance(scroll, QScrollArea)
            cards = [
                f for f in scroll.widget().findChildren(QFrame) if f.objectName() == "settingsCard"
            ]
            self.assertGreaterEqual(len(cards), 2, msg=f"设置 Tab {tab_idx} 缺少 settingsCard 分组卡片")

        # 辅助小按钮统一样式对象名
        for btn in (
            p.sticker_browse,
            p.bot_browse,
            p.qq_music_browse,
            p.tts_local_service_browse,
            p.festival_preview,
            p.weather_preview,
        ):
            self.assertEqual(btn.objectName(), "clearChip")

        # 450x580 最小窗零水平溢出 & Tab 2 在 490x690 下零垂直溢出 & Tab 0 左缘对齐
        for size in ((490, 690), (450, 580)):
            p.resize(*size)
            for tab_idx in range(p.settings_tabs.count()):
                p.settings_tabs.setCurrentIndex(tab_idx)
                self.app.processEvents()
                scroll = p.settings_tabs.widget(tab_idx)
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(p.settings_tabs.widget(2).verticalScrollBar().maximum(), 0)

        p.settings_tabs.setCurrentIndex(0)
        self.app.processEvents()
        vp0 = p.settings_tabs.widget(0).viewport()
        self.assertEqual(
            p.skin_choice.mapTo(vp0, QPoint(0, 0)).x(),
            p.weather_place.mapTo(vp0, QPoint(0, 0)).x(),
        )

    # ---- 5. S5 记忆手账淡分隔线与分类胶囊徽章 ----

    def test_memory_journal_breathing_dividers_and_category_badges(self):
        c, p = self.c, self.c.panel
        mem = DesktopMemory(c.store.root, "")
        mem.add("我最喜欢的单曲循环是春风旋律")
        mem.add("【每日花笺 · 2026-11-20】山茶（上上签）：愿你平安顺遂。")
        mem.add("我的生日在十月十六日，记得一起庆祝。")
        mem.remember("我最喜欢冰镇抹茶拿铁。", datetime(2026, 11, 20, 14, 0))

        p.tabs.setCurrentIndex(2)
        p.resize(490, 690)
        p.show()
        p.journal.refresh()

        deadline = time.monotonic() + 5.0
        loop = QEventLoop()
        wakeup = QTimer()
        wakeup.setSingleShot(True)
        wakeup.timeout.connect(loop.quit)
        c.journal_tracker.finished.connect(loop.quit)
        try:
            while p.journal.entries.count() < 4 and time.monotonic() < deadline:
                wakeup.start(20)
                loop.exec()
                self.app.processEvents()
        finally:
            wakeup.stop()
            try:
                c.journal_tracker.finished.disconnect(loop.quit)
            except (RuntimeError, TypeError):
                pass

        journal = p.journal
        self.assertIsInstance(journal.entries.itemDelegate(), _JournalEntryDelegate)
        self.assertEqual(journal.entries.count(), 4)
        self.assertEqual(journal.entries.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertEqual(journal.entries.textElideMode(), Qt.ElideRight)

        badges = {journal.entries.item(i).data(Qt.UserRole)["badge"] for i in range(journal.entries.count())}
        self.assertTrue({"花笺", "常听单曲", "重要日子", "偏好"} <= badges, msg=f"实际徽章集合: {badges}")

        vp_img = journal.entries.viewport().grab().toImage()
        divider_px = sum(
            1
            for y in range(vp_img.height())
            for x in range(vp_img.width())
            if vp_img.pixelColor(x, y).name().lower() == "#e2ede7"
        )
        self.assertGreaterEqual(divider_px, 100, "记忆手账列表条目间应绘制 #e2ede7 淡分隔线")

    # ---- 6. archive_quote_card：Miku 原句使用霞鹜文楷 14px + 黛竹青，用户原句保持雅黑 ----

    def test_archive_quote_card_and_editor_miku_speech_font_and_user_yahei(self):
        quote = {
            "target": 2,
            "messages": [
                {"seq": 1, "role": "user", "time": "2026-11-20T10:00:00", "text": "今晚会有晚风吗？"},
                {"seq": 2, "role": "assistant", "time": "2026-11-20T10:01:00", "text": "会的呀，微风里还有花香呢♪"},
            ],
        }
        card = ArchiveQuoteCard()
        self.addCleanup(card.close)
        self.assertTrue(card.set_quote(quote))
        preview_html = card.preview.toHtml()
        self.assertIn("LXGW WenKai", preview_html)
        self.assertIn("#1e6b58", preview_html.lower())
        self.assertIn("Microsoft YaHei", preview_html)
        self.assertIn("#244038", preview_html.lower())

        editor = QuoteEditor(quote, self.c.panel)
        self.addCleanup(editor.close)
        user_edit = editor.rows[0][2]
        miku_edit = editor.rows[1][2]
        self.assertEqual(miku_edit.font().pixelSize(), 14)
        self.assertTrue(
            any("LXGW WenKai" in fam for fam in miku_edit.font().families()),
            msg=f"Miku 引文编辑框字体应包含 LXGW WenKai，实际: {miku_edit.font().families()}",
        )
        self.assertIn("#1E6B58", miku_edit.styleSheet())
        self.assertFalse(any("LXGW WenKai" in fam for fam in user_edit.font().families()))


if __name__ == "__main__":
    unittest.main()

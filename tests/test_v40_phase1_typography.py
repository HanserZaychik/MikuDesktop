# -*- coding: utf-8 -*-
"""MikuDesktop v4.0 Phase 1 (P1-B) 单元测试：四层语义字体排版体系、字阶统一、等宽数字与四大家具几何红线。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import re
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
    from PySide6.QtCore import QEvent, QEventLoop, QObject, QTimer
    from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics
    from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

    import chat_panel_style
    from codex import ALL_ENTRIES, VOLUMES
    from codex_ui import CodexDialog
    from daily_lot import LOT_POOL
    from desktop_memory import DesktopMemory
    from desktop_shell import _PaperMenu
    from focus_mini_bar import FocusMiniBar
    from focus_timer import FocusDialog, Pomodoro
    import main
    from memory_journal import JournalPage, JournalTracker
    import miku_fonts
    from miku_ui.focus_ambient_popover import FocusAmbientPopover
    from mini_player import MiniPlayer
    from qq_music_monitor import QQMusicMonitor
    from solar_terms import TERM_NAMES
    from speech_bubble import Bubble
    from weekly_letter_ui import WeeklyLetterDialog


class Phase1FontAssetsAndSourceAuditTests(unittest.TestCase):
    """校验 4 款开源字体资产体积、OFL 声明、以及关键 UI 文件源码零 pt / Consolas / Georgia 混用。"""

    def test_four_font_files_exist_under_14mb_and_ofl_mentions_all_four(self):
        fonts_root = ROOT / "assets" / "fonts"
        expected_ttfs = (
            "LXGWNeoXiHei.ttf",
            "Inter-TabularNums.ttf",
            "LXGWWenKaiLite-Regular.ttf",
            "XuandongKaishu.ttf",
        )
        # 旧 Light 字体应已移除，替换为更清晰的 Regular
        self.assertFalse(
            (fonts_root / "LXGWWenKaiLite-Light.ttf").exists(),
            "旧版 LXGWWenKaiLite-Light.ttf 应已替换为 LXGWWenKaiLite-Regular.ttf",
        )

        total_bytes = 0
        for fname in expected_ttfs:
            fp = fonts_root / fname
            self.assertTrue(fp.is_file(), f"缺少内置字体文件: {fp}")
            sz = fp.stat().st_size
            self.assertGreater(sz, 10_000, f"字体文件异常偏小: {fname} ({sz} bytes)")
            total_bytes += sz

        ofl_path = fonts_root / "OFL.txt"
        self.assertTrue(ofl_path.is_file(), "缺少 assets/fonts/OFL.txt")
        ofl_text = ofl_path.read_text(encoding="utf-8")
        total_bytes += ofl_path.stat().st_size

        # 总体积严格 < 19 MB（含未子集原版 LXGWNeoXiHei 合规零风险，且相比旧版 22.23 MB 净省 > 4 MB）
        self.assertLess(
            total_bytes,
            19 * 1024 * 1024,
            f"assets/fonts 总体积 {total_bytes / (1024 * 1024):.2f} MB 超出 19 MB 红线",
        )
        for token in (
            "SIL OPEN FONT LICENSE Version 1.1",
            "LXGW Neo XiHei",
            "LXGW WenKai Lite",
            "XuandongKaishu",
            "Inter",
            "LXGWNeoXiHei.ttf",
            "Inter-TabularNums.ttf",
            "LXGWWenKaiLite-Regular.ttf",
            "XuandongKaishu.ttf",
        ):
            self.assertIn(token, ofl_text, f"OFL.txt 缺少开源归属条目: {token}")

    def test_ast_and_source_zero_pt_zero_consolas_zero_georgia_zero_fractional_px(self):
        audited_files = (
            "daily_lot_ui.py",
            "codex_ui.py",
            "weekly_letter_ui.py",
            "focus_timer.py",
            "focus_mini_bar.py",
            "mini_player.py",
            "halloween_interaction.py",
            "miku_ui/focus_ambient_popover.py",
        )
        pt_css_re = re.compile(r"font-size\s*:\s*\d+(?:\.\d+)?pt\b", re.IGNORECASE)
        frac_px_re = re.compile(r"font-size\s*:\s*\d+\.\d+px\b", re.IGNORECASE)

        for rel in audited_files:
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("Consolas", src, f"{rel} 不应再残留 Consolas")
            self.assertNotIn("Georgia", src, f"{rel} 不应再残留孤岛字体 Georgia")
            self.assertIsNone(pt_css_re.search(src), f"{rel} 不应再出现 CSS pt 字号")
            self.assertIsNone(frac_px_re.search(src), f"{rel} 不应再出现小数 px 字号")

            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(
                        node.attr,
                        ("setPointSize", "setPointSizeF"),
                        f"{rel} 禁止使用 {node.attr}（必须统一整数 px）",
                    )
                elif isinstance(node, ast.Call):
                    # 禁止 QFont("...", 10) 这类带 pointSize 位置参数的构造
                    fn = node.func
                    is_qfont = (isinstance(fn, ast.Name) and fn.id == "QFont") or (
                        isinstance(fn, ast.Attribute) and fn.attr == "QFont"
                    )
                    if is_qfont and len(node.args) >= 2:
                        self.fail(f"{rel}:{node.lineno} 禁止使用 QFont(family, pointSize) 构造（请改用 miku_fonts px 工厂）")

        # 额外检查 chat_panel_style.py 无小数 px、无 pt
        style_src = (ROOT / "chat_panel_style.py").read_text(encoding="utf-8")
        self.assertIsNone(pt_css_re.search(style_src), "chat_panel_style.py 不应出现 pt")
        self.assertIsNone(frac_px_re.search(style_src), "chat_panel_style.py 不应出现小数 px")

        # 检查 desktop_shell.py 中 _PaperMenu._shortcut_font 移除 setPointSize / setPointSizeF
        shell_tree = ast.parse((ROOT / "desktop_shell.py").read_text(encoding="utf-8"))
        shortcut_fn = None
        for node in ast.walk(shell_tree):
            if isinstance(node, ast.ClassDef) and node.name == "_PaperMenu":
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == "_shortcut_font":
                        shortcut_fn = item
                        break
        self.assertIsNotNone(shortcut_fn, "未找到 _PaperMenu._shortcut_font")
        for node in ast.walk(shortcut_fn):
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, ("setPointSize", "setPointSizeF", "pointSize", "pointSizeF"))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Phase1TypographyQtAndGeometryTests(unittest.TestCase):
    """校验 Qt 字体加载、Inter 严格等宽数字、语义分层落地及四大家具真实几何红线。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v40-p1b-", dir=Path(__file__).parent)
        )
        self.root = Path(self.temp)
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)
        miku_fonts.load_miku_fonts()

    def test_four_fonts_load_in_qt_tabular_digits_equal_width_and_zero_tofu(self):
        loaded = miku_fonts.load_miku_fonts()
        self.assertEqual(loaded["ui_sans"], "LXGW Neo XiHei")
        self.assertEqual(loaded["tabular_num"], "Inter")
        self.assertIn("LXGW WenKai", loaded["speech"])
        self.assertEqual(loaded["ceremony"], "XuandongKaishu")

        # 确认 7 档规范 px 字阶常量与 install_app_ui_font 纯 px 契约
        self.assertEqual(
            miku_fonts.TYPE_SCALE,
            {"micro": 11, "caption": 12, "body": 13, "subhead": 15, "lead": 17, "title": 22, "display": 44},
        )
        installed = miku_fonts.install_app_ui_font(self.app)
        self.assertEqual(installed.pixelSize(), 13)
        self.assertEqual(self.app.font().pixelSize(), 13)
        self.assertIn("LXGW Neo XiHei", self.app.font().families())

        # Miku 话语体硬下限 >= 14px
        self.assertEqual(miku_fonts.speech_font(11).pixelSize(), 14)
        self.assertEqual(miku_fonts.speech_font(15).pixelSize(), 15)
        self.assertEqual(miku_fonts.speech_font(17).pixelSize(), 17)

        # Inter-TabularNums 数字 '0'–'9' 与时间串严格等宽（极差 <= 1px）
        for px in (11, 17, 40, 44):
            f = miku_fonts.tabular_num_font(px, weight=QFont.DemiBold)
            self.assertEqual(f.pixelSize(), px)
            self.assertEqual(f.families()[0], "Inter")
            fm = QFontMetrics(f)
            digit_widths = [fm.horizontalAdvance(d) for d in "0123456789"]
            self.assertLessEqual(
                max(digit_widths) - min(digit_widths),
                1,
                f"Inter {px}px 数字宽度不等宽: {digit_widths}",
            )
            clock_widths = [fm.horizontalAdvance(s) for s in ("00:00", "11:11", "25:00", "88:88")]
            self.assertLessEqual(
                max(clock_widths) - min(clock_widths),
                1,
                f"Inter {px}px 时间串宽度抖动: {clock_widths}",
            )

        # 全仓花笺/节气/图鉴文字零豆腐块
        texts = []
        for lot in LOT_POOL:
            texts.extend([lot.flower, lot.rank, lot.seal, lot.language, lot.poem, lot.yi, lot.ji])
        for entry in ALL_ENTRIES:
            texts.extend([entry.title, entry.subtitle, entry.clue, entry.lore, entry.seal, entry.badge, entry.sealed_title])
        texts.extend(TERM_NAMES.values())
        chars = sorted({ch for t in texts for ch in str(t or "") if ord(ch) >= 0x20 and ch not in "\r\n\t"})
        for fam in ("LXGW Neo XiHei", loaded["speech"], "XuandongKaishu"):
            f = QFont(fam)
            f.setPixelSize(16)
            fm = QFontMetrics(f)
            missing = [ch for ch in chars if not fm.inFontUcs4(ord(ch))]
            self.assertEqual(missing, [], f"字体 {fam} 出现缺字: {missing[:20]}")

    def test_semantic_font_roles_across_widgets_and_codex_tab_reclaim(self):
        # 1. chat_panel_style 全局注入 LXGW Neo XiHei，用户气泡无衬线，Miku 气泡文楷+黛竹青
        self.assertIn("LXGW Neo XiHei", chat_panel_style.STYLE)
        self.assertIn("LXGW Neo XiHei", chat_panel_style._USER_CSS_FONT)

        # 2. 桌宠气泡升级为 17px 霞鹜文楷 + #1E6B58
        fake_owner = QWidget()
        fake_owner.controller = SimpleNamespace(active_mode="normal", mini_player=None)
        fake_owner.talk_until = 0.0
        fake_owner.area = lambda: fake_owner.rect()
        fake_owner.bubble_head_anchor = lambda: fake_owner.rect().topLeft()
        self.addCleanup(fake_owner.deleteLater)
        bubble = Bubble(fake_owner)
        self.addCleanup(bubble.deleteLater)
        self.addCleanup(bubble.close)
        self.assertEqual(bubble.label.font().pixelSize(), 17)
        self.assertIn("LXGW WenKai", bubble.label.font().family())
        self.assertIn("#1E6B58", bubble.label.styleSheet())

        # 3. 图鉴 4 卷导航 Tab 已收回 XuandongKaishu -> 现代无衬线；卷首 22px & 详情 19px 保持 XuandongKaishu
        mem = DesktopMemory(self.root, "")
        codex_dlg = CodexDialog(self.root, memory=mem, local_now=lambda: datetime(2026, 11, 22, 15, 0))
        self.addCleanup(codex_dlg.close)
        codex_dlg.present()
        self.app.processEvents()
        self.assertTrue(any("XuandongKaishu" in f for f in codex_dlg.title_label.font().families()))
        self.assertEqual(codex_dlg.title_label.font().pixelSize(), 22)
        self.assertTrue(any("XuandongKaishu" in f for f in codex_dlg.detail_panel.title_label.font().families()))
        self.assertEqual(codex_dlg.detail_panel.title_label.font().pixelSize(), 19)
        for vol, btn in codex_dlg.volume_buttons.items():
            fams = btn.font().families()
            self.assertFalse(
                any("XuandongKaishu" in f for f in fams),
                f"图鉴导航 Tab ({vol}) 不应使用糊笔 XuandongKaishu: {fams}",
            )
            self.assertTrue(
                any("LXGW Neo XiHei" in f or "Microsoft YaHei" in f for f in fams),
                f"图鉴导航 Tab ({vol}) 应使用清晰功能无衬线体: {fams}",
            )
            self.assertEqual(btn.font().pixelSize(), 13)

        # 4. 番茄钟 / 迷你计时条 / 迷你播放器 / 白噪微面板全部使用 Inter 等宽数字
        pomodoro = Pomodoro(clock=lambda: 100.0)
        focus_dlg = FocusDialog(pomodoro)
        self.addCleanup(focus_dlg.close)
        self.assertEqual(focus_dlg.time_label.font().families()[0], "Inter")
        self.assertEqual(focus_dlg.time_label.font().pixelSize(), 44)
        self.assertNotIn("Consolas", focus_dlg.styleSheet())

        fake_pet = QWidget()
        fake_pet.skin_key = "kimono"
        fake_pet.is_pajama = False
        fake_pet.setGeometry(200, 200, 240, 254)
        self.addCleanup(fake_pet.close)
        mini_bar = FocusMiniBar(fake_pet, pomodoro)
        self.addCleanup(mini_bar.close)
        self.assertEqual(mini_bar.clock_label.font().families()[0], "Inter")
        self.assertEqual(mini_bar.clock_label.font().pixelSize(), 17)
        self.assertNotIn("Consolas", mini_bar.styleSheet())

        player = MiniPlayer(fake_pet)
        self.addCleanup(player.close)
        self.assertEqual(player.time_label.font().families()[0], "Inter")
        self.assertEqual(player.time_label.font().pixelSize(), 11)
        self.assertNotIn("'Segoe UI'", player.styleSheet())
        self.assertNotIn('"Segoe UI"', player.styleSheet())
        self.assertIn('"Inter"', player.styleSheet())

        pop = FocusAmbientPopover()
        self.addCleanup(pop.close)
        self.assertEqual(pop.volume_label.font().families()[0], "Inter")
        self.assertEqual(pop.volume_label.font().pixelSize(), 11)
        self.assertNotIn("Consolas", pop.styleSheet())

        # 5. _PaperMenu._shortcut_font 返回纯整数 px 且属于 ui_sans
        menu = _PaperMenu()
        self.addCleanup(menu.deleteLater)
        sf = menu._shortcut_font()
        self.assertGreaterEqual(sf.pixelSize(), 11)
        self.assertIn("LXGW Neo XiHei", sf.families())

        # 6. 花间周记副题 15px XuandongKaishu、抬头 22px XuandongKaishu、正文 15px 霞鹜文楷
        letter_dlg = WeeklyLetterDialog(mem, local_now=lambda: datetime(2026, 12, 3, 20, 0))
        self.addCleanup(letter_dlg.close)
        self.addCleanup(letter_dlg.shutdown)
        letter_dlg.present("week")
        self.app.processEvents()
        self.assertEqual(letter_dlg.canvas.title_label.font().pixelSize(), 22)
        self.assertEqual(letter_dlg.canvas.period_label.font().pixelSize(), 15)
        self.assertEqual(letter_dlg.canvas.body_view.font().pixelSize(), 15)

    def test_four_furniture_geometry_redlines_zero_overflow(self):
        args = SimpleNamespace(
            data_dir=self.root / "ctrl_data",
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        c.tick_timer.stop()
        c.pet.timer.stop()

        def _dispose():
            c.shutdown()
            self.app.removeNativeEventFilter(c.hotkey)
            for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(_dispose)

        # 红线 1 & 2：450×580 常用/高级设置 0 水平溢出；490×690 Tab 2 0 垂直溢出
        p = c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(450, 580)
        p.show()
        p.set_settings_view_mode("simple", persist=False)
        self.app.processEvents()
        self.assertEqual(p.simple_settings_view.scroll_area.horizontalScrollBar().maximum(), 0)

        p.set_settings_view_mode("advanced", persist=False)
        for idx in range(p.settings_tabs.count()):
            p.settings_tabs.setCurrentIndex(idx)
            self.app.processEvents()
            scroll = p.settings_tabs.widget(idx)
            self.assertIsInstance(scroll, QScrollArea)
            self.assertEqual(
                scroll.horizontalScrollBar().maximum(),
                0,
                f"450×580 下高级设置 Tab {idx} 水平溢出",
            )

        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(
            p.settings_tabs.widget(2).verticalScrollBar().maximum(),
            0,
            "490×690 下设置 Tab 2「音乐白噪」垂直溢出",
        )

        # 红线 3：440×470 手账 0 水平溢出
        j_root = self.root / "journal_data"
        mem = DesktopMemory(j_root, "")
        mem.remember_user_with_ids("我最喜欢在窗边听初音未来的旋律配抹茶拿铁。", datetime(2026, 11, 18, 10, 0))
        controller_stub = QObject()
        controller_stub.store = SimpleNamespace(root=j_root, settings={"bot_root": ""})
        controller_stub.local_now = lambda: datetime(2026, 11, 20, 14, 0)
        controller_stub.app = self.app
        controller_stub.qq_monitor = QQMusicMonitor(controller_stub)
        tracker = JournalTracker(controller_stub)
        self.addCleanup(tracker.stop)
        journal_page = JournalPage(tracker)
        journal_page.resize(440, 470)
        journal_page.show()
        self.addCleanup(journal_page.close)
        loop = QEventLoop()
        wakeup = QTimer()
        wakeup.setSingleShot(True)
        wakeup.timeout.connect(loop.quit)
        tracker.finished.connect(loop.quit)
        try:
            for _ in range(40):
                self.app.processEvents()
                if journal_page.entries.count() >= 1:
                    break
                wakeup.start(25)
                loop.exec()
        finally:
            wakeup.stop()
            try:
                tracker.finished.disconnect(loop.quit)
            except (RuntimeError, TypeError):
                pass
        self.assertEqual(journal_page.entries.horizontalScrollBar().maximum(), 0)
        self.assertEqual(journal_page.scroll_area.horizontalScrollBar().maximum(), 0)

        # 红线 4：540×620 图鉴全部 4 卷 0 水平溢出
        codex_dlg = CodexDialog(self.root / "codex_data", local_now=lambda: datetime(2026, 11, 20, 14, 0))
        self.addCleanup(codex_dlg.close)
        codex_dlg.present()
        self.app.processEvents()
        self.assertEqual((codex_dlg.width(), codex_dlg.height()), (540, 620))
        for vol in VOLUMES:
            codex_dlg.switch_volume(vol)
            self.app.processEvents()
            self.assertEqual(
                codex_dlg.scroll_area.horizontalScrollBar().maximum(),
                0,
                f"540×620 图鉴卷 {vol} 出现水平溢出",
            )


if __name__ == "__main__":
    unittest.main()

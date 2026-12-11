"""R3 Wave 2C 单元测试：S2 宣纸圆角右键菜单、S4 专注窗白卡与跨窗色板、P1 九宫格与动态居中、归档精致化。"""
from __future__ import annotations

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
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtGui import QImage, QPixmap
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QFrame, QMenu, QPushButton, QSlider

    from agenda import Agenda
    from agenda_editor import AgendaEditor
    from chat_archive import ChatArchiveDialog, _ITEM_ROLE_KEY, _message_html
    from chat_history import ChatHistory
    from companion import ACTION_LABELS
    from desktop_shell import _PaperMenu
    from focus_timer import FocusDialog, Pomodoro
    import main
    from miku_fonts import MIKU_SPEECH_COLOR
    from motion_preview import ActionPicker, MotionPreview
    from pajama_skin import PAJAMA_ACTION_LABELS
    from rig import PuppetRenderer
    from settings_widgets import NoWheelEventFilter


def _render_widget_rgba(widget) -> QImage:
    """将带透明通道的窗口完整绘制到 ARGB32 画布，用于精确检查边角透明度与配色。"""
    widget.ensurePolished()
    size = widget.sizeHint()
    if size.width() > 0 and size.height() > 0:
        widget.resize(size)
    img = QImage(widget.size(), QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    widget.render(img)
    return img


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R3Wave2ChromeAndDialogsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)
        cls.assets = Path(__file__).resolve().parents[1] / "assets"
        cls.shared_renderer = PuppetRenderer(cls.assets)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r3w2c-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 30))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (
            c.pet.bubble,
            c.pet,
            c.panel,
            c.menu,
            c.action_picker,
            c.motion_preview,
            c.focus_dialog,
            c.daily_lot_dialog,
        ):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    # ---- 1. S2 宣纸圆角投影右键菜单 + \t 右对齐快捷键 + 退出淡朱砂警示 ----

    def test_paper_context_menu_rounded_transparent_shortcuts_and_danger_quit(self):
        c = self.c
        for m in (c.menu, c.gift_menu, c.mode_menu, c.skin_menu, c.window_menu):
            self.assertIsInstance(m, _PaperMenu)
            self.assertIsInstance(m, QMenu)
            self.assertEqual(m.objectName(), "mikuPaperMenu")
            self.assertTrue(m.testAttribute(Qt.WA_TranslucentBackground))
            self.assertTrue(bool(m.windowFlags() & Qt.NoDropShadowWindowHint))
            self.assertTrue(bool(m.windowFlags() & Qt.FramelessWindowHint))

        # 快捷键使用 \t 右对齐，且 apply_hotkeys 刷新后依然保持 \t 格式
        self.assertIn("\t", c.chat_action.text())
        self.assertIn("和她聊天", c.chat_action.text())
        self.assertIn("Ctrl+Alt+M", c.chat_action.text())
        self.assertIn("\t", c.work_action.text())
        self.assertIn("工作穿透模式", c.work_action.text())
        self.assertIn("Ctrl+Alt+P", c.work_action.text())
        c.store.settings["chat_hotkey"] = "Ctrl+Alt+K"
        c.apply_hotkeys()
        self.assertEqual(c.chat_action.text(), "和她聊天\tCtrl+Alt+K")

        # 退出项保持文案精确兼容，并带淡朱砂警示标记
        self.assertEqual(c.quit_action.text(), "退出 Miku")
        self.assertTrue(bool(c.quit_action.property("miku_danger")))

        # 菜单总高度继续保持紧凑门禁 <= 405px
        self.assertLessEqual(c.menu.sizeHint().height(), 405)

        # 渲染检查：最外沿 4 个顶点严格全透明（零黑角、零直角裁切）
        c.work_action.setChecked(True)
        c.menu.setActiveAction(c.chat_action)
        img_normal = _render_widget_rgba(c.menu)
        w, h = img_normal.width(), img_normal.height()
        for px, py in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            self.assertEqual(
                img_normal.pixelColor(px, py).alpha(),
                0,
                msg=f"菜单外角 ({px},{py}) 非透明，存在黑角风险",
            )
        # 宣纸卡片内部存在清晰不透明的浅白宣纸像素
        center_px = img_normal.pixelColor(w // 2, h // 2)
        self.assertEqual(center_px.alpha(), 255)

        # 悬浮「退出 Miku」应渲染淡朱砂偏暖红高亮，明显区别于普通青绿高亮
        c.menu.setActiveAction(c.quit_action)
        img_quit = _render_widget_rgba(c.menu)
        qrect = c.menu.actionGeometry(c.quit_action)
        warm_pixels = 0
        for x in range(max(12, qrect.left() + 8), min(w - 12, qrect.right() - 8), 2):
            col = img_quit.pixelColor(x, qrect.center().y())
            if col.red() > col.green() + 8 and col.red() > col.blue() + 8:
                warm_pixels += 1
        self.assertGreater(warm_pixels, 15, "退出项悬浮态未呈现淡朱砂警示高亮")

    # ---- 2. S4 FocusDialog 跨窗色板统一 + 白卡倒计时 + 音量 SpinBox 收窄与滑块联动 ----

    def test_focus_dialog_clock_card_palette_narrow_volume_spin_and_slider(self):
        clock = Pomodoro(clock=lambda: 100.0)
        dlg = FocusDialog(clock, ambient_mode="rain", ambient_volume=40)
        self.addCleanup(dlg.close)
        dlg.present()
        self.app.processEvents()

        css = dlg.styleSheet()
        self.assertIn("#f5faf7", css)
        self.assertIn("#397e6e", css)
        self.assertIn("QFrame#clockCard", css)
        self.assertIn("QSlider::groove:horizontal", css)
        self.assertIn("QSlider::handle:horizontal", css)

        clock_card = dlg.findChild(QFrame, "clockCard")
        self.assertIsNotNone(clock_card)
        self.assertTrue(clock_card.isAncestorOf(dlg.phase_label))
        self.assertTrue(clock_card.isAncestorOf(dlg.time_label))
        self.assertTrue(clock_card.isAncestorOf(dlg.progress))

        # 音量 QSpinBox 显著收窄至 76px 左右，旁边配有双向联动的 QSlider
        self.assertLessEqual(dlg.ambient_volume.width(), 82)
        self.assertGreaterEqual(dlg.ambient_volume.width(), 64)
        self.assertIsInstance(dlg.ambient_volume_slider, QSlider)
        self.assertEqual(dlg.ambient_volume_slider.value(), 40)

        # 左缘与上方表单严格对齐
        task_x = dlg.task_input.mapTo(dlg, QPoint(0, 0)).x()
        ambient_x = dlg.ambient_combo.mapTo(dlg, QPoint(0, 0)).x()
        self.assertEqual(task_x, ambient_x)

        # 滑块 <-> SpinBox 双向同步与信号单次触发
        emitted = []
        dlg.ambient_changed.connect(lambda m, v: emitted.append((m, v)))
        dlg.ambient_volume_slider.setValue(68)
        self.assertEqual(dlg.ambient_volume.value(), 68)
        self.assertEqual(emitted, [("rain", 68)])

        dlg.ambient_volume.setValue(25)
        self.assertEqual(dlg.ambient_volume_slider.value(), 25)
        self.assertEqual(emitted[-1], ("rain", 25))

        # 外部 sync_ambient_controls 同步不发射多余信号
        emitted.clear()
        dlg.sync_ambient_controls("wind", 55)
        self.assertEqual(dlg.ambient_combo.currentData(), "wind")
        self.assertEqual(dlg.ambient_volume.value(), 55)
        self.assertEqual(dlg.ambient_volume_slider.value(), 55)
        self.assertEqual(emitted, [])

    # ---- 3. S4 AgendaEditor 色板统一 + 保留 Wave 1A 图标与滚轮守卫 ----

    def test_agenda_editor_unified_palette_preserves_chevrons_and_wheel_guard(self):
        store = Agenda(Path(self.temp))
        dlg = AgendaEditor(store, lambda: datetime(2026, 11, 20, 14, 30))
        self.addCleanup(dlg.close)
        css = dlg.styleSheet()
        for token in ("#f5faf7", "#ffffff", "#cfe0d8", "#397e6e", ":/miku_ui/chevron_down.png", ":/miku_ui/chevron_up.png"):
            self.assertIn(token, css)
        self.assertIsInstance(getattr(dlg, "_miku_no_wheel_filter", None), NoWheelEventFilter)

    # ---- 4. P1 ActionPicker 睡衣 9 动作 3x3 九宫格 + PreviewStage 静态动态水平居中 ----

    def test_action_picker_pajama_nine_grid_and_kimono_four_columns(self):
        self.assertEqual(len(PAJAMA_ACTION_LABELS), 9)
        picker = ActionPicker()
        self.addCleanup(picker.close)

        picker.set_actions(PAJAMA_ACTION_LABELS, show_preview=False)
        positions = []
        for idx in range(picker.grid.count()):
            row, col, _, _ = picker.grid.getItemPosition(idx)
            positions.append((row, col))
        self.assertEqual(len(positions), 9)
        self.assertEqual({r for r, _ in positions}, {0, 1, 2})
        self.assertEqual({c for _, c in positions}, {0, 1, 2})
        for r in range(3):
            self.assertEqual(sum(1 for row, _ in positions if row == r), 3)

        # 切回和服动作保持 4 列舒适网格
        picker.set_actions(ACTION_LABELS, show_preview=True)
        kimono_cols = {picker.grid.getItemPosition(i)[1] for i in range(picker.grid.count())}
        self.assertEqual(kimono_cols, {0, 1, 2, 3})

    def test_preview_stage_dynamically_centers_character_in_static_modes_and_resizes(self):
        with patch("motion_preview.PuppetRenderer", return_value=self.shared_renderer):
            win = MotionPreview(self.assets)
        self.addCleanup(win.close)
        win.resize(660, 740)
        win.show()
        self.app.processEvents()
        stage = win.stage
        stage.timer.stop()

        stage.set_mode("idle")
        w1 = stage.width()
        size1 = min(350, stage.height() - 20)
        expected_1 = max(0.0, (w1 - size1) * 0.5)
        self.assertAlmostEqual(stage.position, expected_1, places=3)
        self.assertNotAlmostEqual(stage.position, 90.0, places=1)

        # 拉宽窗口后 resizeEvent 自动重新动态水平居中
        win.resize(840, 740)
        self.app.processEvents()
        w2 = stage.width()
        size2 = min(350, stage.height() - 20)
        expected_2 = max(0.0, (w2 - size2) * 0.5)
        self.assertGreater(w2, w1 + 100)
        self.assertAlmostEqual(stage.position, expected_2, places=3)

        # 行走模式仍能离开中心并在安全可视范围往返
        stage.set_mode("walk")
        stage.last_time = 1000.0
        with patch("motion_preview.time.monotonic") as clock, patch.object(
            stage.renderer, "render", return_value=QImage()
        ):
            for step in range(1, 61):
                clock.return_value = 1000.0 + step / 60.0
                stage.advance()
        self.assertGreater(abs(stage.position - expected_2), 8.0)

        # 切回静态模式（如 carry / showcase）立即回归水平居中
        stage.set_mode("carry")
        self.assertAlmostEqual(stage.position, expected_2, places=3)

    # ---- 5. P1 ChatArchiveDialog 日期下拉箭头精致化 + Miku 黛竹青点缀 ----

    def test_chat_archive_date_filter_chevron_unified_theme_and_miku_teal_tint(self):
        root = Path(self.temp) / "archive_style"
        root.mkdir()
        rows = [
            {"role": "user", "text": "今晚一起听初音未来的歌吧", "time": "2026-11-20T20:00:00"},
            {"role": "assistant", "text": "好呀，我已经把旋律准备好了♪", "time": "2026-11-20T20:01:00"},
        ]
        (root / "conversation.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        dlg = ChatArchiveDialog(ChatHistory(root))
        self.addCleanup(dlg.close)

        css = dlg.styleSheet()
        self.assertEqual(dlg.objectName(), "chatArchive")
        self.assertEqual(dlg.start_date_edit.objectName(), "dateFilterButton")
        self.assertEqual(dlg.end_date_edit.objectName(), "dateFilterButton")
        self.assertIn("#f5faf7", css)
        self.assertIn("#397e6e", css)
        self.assertIn("QPushButton#dateFilterButton::menu-indicator", css)
        self.assertIn(":/miku_ui/chevron_down.png", css)
        self.assertFalse(QPixmap(":/miku_ui/chevron_down.png").isNull())

        # 归档正文 HTML 对 Miku 话语应用黛竹青 #1E6B58，用户保持深墨
        miku_html = _message_html(rows[1])
        user_html = _message_html(rows[0])
        self.assertIn(MIKU_SPEECH_COLOR, miku_html)
        self.assertNotIn(MIKU_SPEECH_COLOR, user_html)

        # 搜索结果列表写入角色元数据并真实渲染区分 Miku 黛竹青
        dlg.resize(460, 520)
        dlg.show()
        self.app.processEvents()
        dlg.search_input.setText("2026")
        dlg.search_input.setText("")
        dlg.start_date_edit.setDate(dlg.start_date_edit.date().currentDate().fromString("2026-11-20", "yyyy-MM-dd"))
        for _ in range(100):
            if dlg.results.count() == 2:
                break
            QTest.qWait(15)
        self.assertEqual(dlg.results.count(), 2)
        roles = [dlg.results.item(i).data(_ITEM_ROLE_KEY) for i in range(dlg.results.count())]
        self.assertEqual(set(roles), {"user", "assistant"})

        # 取消选中后抓图，确认 Miku 条目正文像素比用户条目显著更偏向青绿色调 (G - R)
        dlg.results.clearSelection()
        self.app.processEvents()
        vp_img = dlg.results.viewport().grab().toImage()
        teal_counts = {}
        for i in range(dlg.results.count()):
            item = dlg.results.item(i)
            role = item.data(_ITEM_ROLE_KEY)
            rect = dlg.results.visualItemRect(item)
            # 采样条目下半部分（正文行区域）中明显呈青绿倾向的像素数量
            count = 0
            y_start = rect.top() + int(rect.height() * 0.45)
            for y in range(max(0, y_start), min(vp_img.height(), rect.bottom() - 2)):
                for x in range(max(0, rect.left() + 6), min(vp_img.width(), rect.right() - 6)):
                    col = vp_img.pixelColor(x, y)
                    if col.green() - col.red() >= 25 and col.green() < 200:
                        count += 1
            teal_counts[role] = count
        self.assertGreater(
            teal_counts["assistant"],
            teal_counts["user"] + 10,
            msg=f"搜索结果 Miku 正文未明显应用黛竹青点缀: {teal_counts}",
        )


if __name__ == "__main__":
    unittest.main()

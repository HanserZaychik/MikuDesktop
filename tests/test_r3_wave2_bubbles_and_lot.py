"""R3-Wave 2B 单元测试：桌面气泡文楷与短句收窄、每日花笺玄冬楷书与上上签淡金双框、浮窗投影/省略与引导窗高。"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontMetrics
    from PySide6.QtWidgets import QApplication, QWidget
    from agenda_reminder import ReminderPopup
    from daily_lot import LOT_POOL
    from daily_lot_ui import DailyLotDialog, _LotCanvas
    from focus_mini_bar import FocusMiniBar
    from focus_timer import Pomodoro
    import main
    import miku_fonts
    from mini_player import MiniPlayer
    from onboarding_dialog import OnboardingDialog
    from speech_bubble import Bubble


class _FakePetOwner(QWidget):
    """最小化桌宠宿主桩，供 Bubble 独立测试使用。"""

    def __init__(self, screen_rect: QRect | None = None):
        super().__init__()
        self.controller = SimpleNamespace(active_mode="normal", mini_player=None)
        self.talk_until = 0.0
        self._area = screen_rect or QRect(0, 0, 1280, 760)
        self.setGeometry(500, 400, 260, 274)

    def area(self) -> QRect:
        return QRect(self._area)

    def bubble_head_anchor(self) -> QPoint:
        return QPoint(self.width() // 2, 16)


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R3Wave2BubblesAndLotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r3w2b-", dir=Path(__file__).parent)
        )
        miku_fonts.ensure_miku_fonts_loaded()

    # ---- 1. speech_bubble.py：霞鹜文楷 Lite + 黛竹青 + 短句自适应收窄 ----

    def test_speech_bubble_uses_lxgw_wenkai_color_and_adaptive_width(self):
        owner = _FakePetOwner()
        self.addCleanup(owner.deleteLater)
        bubble = Bubble(owner)
        self.addCleanup(bubble.deleteLater)
        self.addCleanup(bubble.close)

        # 默认 handwriting 模式：使用 LXGW WenKai Lite、17px、黛竹青 #1E6B58，且带雅黑/符号回退链
        self.assertIn("LXGW WenKai", bubble.label.font().family())
        self.assertEqual(bubble.label.font().pixelSize(), 17)
        self.assertIn("Microsoft YaHei UI", bubble.label.font().families())
        self.assertIn("Segoe UI Symbol", bubble.label.font().families())
        self.assertIn("#1E6B58", bubble.label.styleSheet())

        # 短句「早安♪」自适应收窄，显著小于旧硬锁 305px 且不小于 116px 下限
        bubble.say("早安♪")
        self.app.processEvents()
        short_w = bubble.width()
        short_h = bubble.height()
        self.assertGreaterEqual(short_w, 116)
        self.assertLess(short_w, 200, f"短句气泡应紧凑收窄，当前宽 {short_w}px")

        # 中等短句自适应展开，依然小于 305px
        bubble.say("今天风好温柔呀♪")
        self.app.processEvents()
        mid_w = bubble.width()
        self.assertGreater(mid_w, short_w)
        self.assertLess(mid_w, 305)

        # 长句优雅限制在 <= 305px 并多行折行增高、零截断
        long_text = "今天下午阳光很好呢，要不要泡一杯温热的抹茶拿铁，顺便把待办清单慢慢划掉呀？我会一直在屏幕角落陪着你的♪"
        bubble.say(long_text)
        self.app.processEvents()
        self.assertLessEqual(bubble.width(), 305)
        self.assertGreater(bubble.height(), short_h + 24, "长句应多行折行并自然增高")

        # 再次调用 apply_miku_font 保持锁定霞鹜文楷 Lite + 黛竹青 #1E6B58，且气泡宣纸底/青竹边框可正常绘制
        bubble.apply_miku_font()
        self.app.processEvents()
        self.assertIn("LXGW WenKai", bubble.label.font().family())
        self.assertIn("#1E6B58", bubble.label.styleSheet())
        img = bubble.grab().toImage()
        self.assertFalse(img.isNull())
        # 气泡顶边青竹边框 (#BBDAD0) 与内部温润浅薄荷宣纸底 (#FCFFFD)
        mid_x = img.width() // 2
        interior = img.pixelColor(mid_x, 8)
        self.assertGreaterEqual(interior.red(), 245)
        self.assertGreaterEqual(interior.green(), 250)
        self.assertGreaterEqual(interior.blue(), 248)

    # ---- 2. daily_lot_ui.py：玄冬楷书 + 花名垂直居中 + 上上签淡金双框 ----

    def test_daily_lot_vertical_centering_xuandong_kaishu_and_great_lot_gold_border(self):
        great_lot = next(item for item in LOT_POOL if item.rank == "上上签" and len(item.flower) == 2)
        normal_lot = next(item for item in LOT_POOL if item.rank != "上上签" and len(item.flower) == 2)
        four_char_lot = next(item for item in LOT_POOL if len(item.flower) == 4)

        # (a) 验证竖排花名几何排布：2 字垂直居中（不再顶格留 140px 空白），3/4 字绝不压印章
        strip = QRectF(26, 56, 60, 260)
        seal_rect = QRectF(strip.center().x() - 18, strip.bottom() - 36, 36, 24)
        avail_top = strip.top() + 12.0
        avail_bottom = seal_rect.top() - 10.0
        avail_mid = (avail_top + avail_bottom) / 2.0

        rects_2 = _LotCanvas._flower_char_rects(strip, seal_rect, 2)
        self.assertEqual(len(rects_2), 2)
        block_mid = (rects_2[0].top() + rects_2[-1].bottom()) / 2.0
        self.assertAlmostEqual(block_mid, avail_mid, delta=1.5)
        self.assertGreater(rects_2[0].top(), avail_top + 25.0, "两字花名不应顶死在竖条最上方")
        self.assertLessEqual(rects_2[-1].bottom(), avail_bottom)

        for count in (3, 4):
            rects_n = _LotCanvas._flower_char_rects(strip, seal_rect, count)
            self.assertEqual(len(rects_n), count)
            self.assertGreaterEqual(rects_n[0].top(), avail_top - 0.1)
            self.assertLessEqual(rects_n[-1].bottom(), avail_bottom + 0.1)
            self.assertLess(rects_n[-1].bottom(), seal_rect.top(), f"{count} 字花名绝不能压到朱红印章")

        # (b) 验证实际绘制调用玄冬楷书（XuandongKaishu）且签诗用黛竹青 #1E6B58
        dlg = DailyLotDialog(Path(self.temp), lambda: datetime(2026, 4, 5, 9, 30))
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        great_rec = {
            "day": "2026-04-05",
            "lot": great_lot,
            "term": "清明",
            "weather": "clear",
            "saved_to_journal": False,
        }
        normal_rec = {
            "day": "2026-04-05",
            "lot": normal_lot,
            "term": "清明",
            "weather": "clear",
            "saved_to_journal": False,
        }
        four_rec = {
            "day": "2026-04-05",
            "lot": four_char_lot,
            "term": "清明",
            "weather": "rain",
            "saved_to_journal": False,
        }

        used_fonts: list[QFont] = []
        orig_make_lot_font = miku_fonts.make_lot_font

        def spy_make_lot_font(pixel_size=18, **kwargs):
            f = orig_make_lot_font(pixel_size, **kwargs)
            used_fonts.append(f)
            return f

        dlg.canvas.set_record(great_rec)
        with patch("daily_lot_ui.make_lot_font", side_effect=spy_make_lot_font):
            great_img = dlg.canvas.grab().toImage()

        self.assertGreaterEqual(len(used_fonts), 3)
        self.assertTrue(
            all("XuandongKaishu" in f.family() for f in used_fonts),
            f"花笺仪式位应使用 XuandongKaishu，实际为: {[f.family() for f in used_fonts]}",
        )
        self.assertEqual([f.pixelSize() for f in used_fonts], [26, 17, 19])

        # 校验未抽签态与摇签态也调用玄冬楷书
        used_fonts.clear()
        dlg.canvas.set_record(None)
        with patch("daily_lot_ui.make_lot_font", side_effect=spy_make_lot_font):
            _ = dlg.canvas.grab().toImage()
        self.assertEqual(len(used_fonts), 1)
        self.assertIn("XuandongKaishu", used_fonts[0].family())
        self.assertEqual(used_fonts[0].pixelSize(), 22)

        used_fonts.clear()
        dlg.canvas.set_shaking(1)
        with patch("daily_lot_ui.make_lot_font", side_effect=spy_make_lot_font):
            _ = dlg.canvas.grab().toImage()
        self.assertEqual(len(used_fonts), 1)
        self.assertIn("XuandongKaishu", used_fonts[0].family())
        self.assertEqual(used_fonts[0].pixelSize(), 20)

        # (c) 像素级校验上上签淡金双层边框 (#DFC798 / #EAD7B2) 与普通签浅青边框 (#c7d9ce) 区分
        dlg.canvas.set_record(great_rec)
        self.app.processEvents()
        great_img = dlg.canvas.grab().toImage()

        dlg.canvas.set_record(normal_rec)
        self.app.processEvents()
        normal_img = dlg.canvas.grab().toImage()

        # 采样顶边外框线中点 (w//2, 4) 与内框线中点 (w//2, 13)
        mid_x = great_img.width() // 2
        great_outer = great_img.pixelColor(mid_x, 4)
        normal_outer = normal_img.pixelColor(mid_x, 4)
        great_inner = great_img.pixelColor(mid_x, 13)
        normal_inner = normal_img.pixelColor(mid_x, 13)

        # 上上签淡金框偏暖金（R > B 且显著高于普通浅青框的 R - B）
        self.assertGreater(great_outer.red() - great_outer.blue(), 40, f"上上签外框非淡金色: {great_outer.name()}")
        self.assertGreater(great_inner.red() - great_inner.blue(), 30, f"上上签内框非淡金色: {great_inner.name()}")
        self.assertLess(normal_outer.red() - normal_outer.blue(), 15, f"普通签外框应偏浅青: {normal_outer.name()}")
        self.assertLess(normal_inner.red() - normal_inner.blue(), 15, f"普通签内框应偏浅青: {normal_inner.name()}")

        # 4 字花名卡片也可干净绘制无异常，refresh_fonts 刷新后仍保持玄冬楷书
        dlg.canvas.set_record(four_rec)
        used_fonts.clear()
        dlg.refresh_fonts()
        with patch("daily_lot_ui.make_lot_font", side_effect=spy_make_lot_font):
            four_img = dlg.canvas.grab().toImage()
        self.assertFalse(four_img.isNull())
        self.assertGreaterEqual(len(used_fonts), 3)
        self.assertTrue(all("XuandongKaishu" in f.family() for f in used_fonts))

    # ---- 3. agenda_reminder.py & mini_player.py：柔投影与文楷黛竹青 ----

    def test_agenda_reminder_soft_shadow_and_miku_font(self):
        notice = SimpleNamespace(kind="event", text="记得喝口温水，顺便伸个懒腰呀♪", when=datetime(2026, 8, 31, 15, 0))
        popup = ReminderPopup(notice)
        self.addCleanup(popup.deleteLater)
        self.addCleanup(popup.close)
        popup.show_for_pet(None)
        self.app.processEvents()

        # Miku 提醒正文采用霞鹜文楷 15px 黛竹青，按钮保持清晰雅黑
        self.assertIn("LXGW WenKai", popup.message.font().family())
        self.assertEqual(popup.message.font().pixelSize(), 15)
        self.assertIn("#1E6B58", popup.styleSheet())
        self.assertEqual(popup.confirm.font().family(), "Microsoft YaHei UI")

        # 卡片下方边距区存在柔和半透明青黛外投影像素
        img = popup.grab().toImage()
        self.assertFalse(img.isNull())
        card_bottom = popup.card.geometry().bottom()
        shadow_alpha = img.pixelColor(img.width() // 2, min(img.height() - 1, card_bottom + 2)).alpha()
        self.assertGreater(shadow_alpha, 0)
        self.assertLess(shadow_alpha, 120)

        # 再次调用 apply_miku_font 保持锁定霞鹜文楷 + 雅黑/符号回退链，按钮维持清晰雅黑
        popup.apply_miku_font()
        self.assertIn("LXGW WenKai", popup.message.font().family())
        self.assertIn("Microsoft YaHei UI", popup.message.font().families())
        self.assertEqual(popup.snooze.font().family(), "Microsoft YaHei UI")

    def test_mini_player_renders_dual_layer_soft_shadow_for_both_themes(self):
        pet = QWidget()
        pet.setGeometry(260, 300, 260, 274)
        pet.show()
        self.addCleanup(pet.close)
        self.addCleanup(pet.deleteLater)

        player = MiniPlayer(pet)
        self.addCleanup(player.close)
        self.addCleanup(player.deleteLater)
        player.present()
        self.app.processEvents()

        for theme_key in ("kimono", "pajama"):
            with self.subTest(theme=theme_key):
                player.set_theme(theme_key)
                self.app.processEvents()
                img = player.grab().toImage()
                self.assertFalse(img.isNull())
                # 底部阴影区 (y = height - 2) 应有柔和半透明外投影像素
                shadow_alpha = img.pixelColor(img.width() // 2, img.height() - 2).alpha()
                self.assertGreater(shadow_alpha, 0)
                self.assertLess(shadow_alpha, 120)

    # ---- 4. focus_mini_bar.py：长任务名像素省略 + tooltip ----

    def test_focus_mini_bar_elides_long_task_by_pixel_width_with_tooltip(self):
        pomodoro = Pomodoro(clock=lambda: 100.0)
        fake_pet = QWidget()
        fake_pet.skin_key = "kimono"
        fake_pet.is_pajama = False
        fake_pet.setFixedSize(240, 254)
        self.addCleanup(fake_pet.close)
        self.addCleanup(fake_pet.deleteLater)

        bar = FocusMiniBar(fake_pet, pomodoro)
        self.addCleanup(bar.close)
        self.addCleanup(bar.deleteLater)

        long_task = "完成雷达杂波建模与多目标跟踪仿真实验报告并核对全部图表与参考文献"
        pomodoro.task_label = long_task
        pomodoro.start(focus_minutes=25)
        bar.present()
        self.app.processEvents()

        # 固定宽度 220px 不被长任务名撑宽
        self.assertEqual(bar.width(), 220)
        self.assertTrue(bar.task_label.isVisible())
        self.assertEqual(bar.task_label.toolTip(), long_task)
        displayed = bar.task_label.text()
        self.assertTrue(displayed.startswith("目标："))
        self.assertTrue(displayed.endswith("…"), f"长任务名应像素级右省略，实际为: {displayed!r}")
        self.assertNotIn(long_task, displayed)

        fm = QFontMetrics(bar.task_label.font())
        avail_w = bar.width() - (bar.layout().contentsMargins().left() + bar.layout().contentsMargins().right())
        self.assertLessEqual(
            fm.horizontalAdvance(displayed),
            avail_w,
            msg=f"省略后文本宽 {fm.horizontalAdvance(displayed)} 超出可用宽 {avail_w}",
        )

        # 拉宽后触发 resizeEvent，应展示更多字符；缩短任务名后不省略
        bar.setFixedWidth(340)
        self.app.processEvents()
        wider_text = bar.task_label.text()
        self.assertGreater(len(wider_text), len(displayed))

        bar.setFixedWidth(220)
        pomodoro.task_label = "读论文"
        bar.refresh()
        self.app.processEvents()
        self.assertEqual(bar.task_label.text(), "目标：读论文")
        self.assertEqual(bar.task_label.toolTip(), "读论文")

    # ---- 5. onboarding_dialog.py：默认高度 +36px 完整展示三卡无滚动溢出 ----

    def test_onboarding_dialog_default_height_shows_three_cards_without_scroll_and_clamps_small_screen(self):
        ctrl = SimpleNamespace(
            store=SimpleNamespace(settings={"size": 270}),
            pet=None,
            panel=None,
        )
        dlg = OnboardingDialog(ctrl)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        # 标准/宽裕屏幕下默认高度 680px，默认折叠态三卡无垂直滚动条
        self.assertEqual(dlg.height(), 680)
        self.assertEqual(
            dlg.scroll_area.verticalScrollBar().maximum(),
            0,
            f"默认高度下三张引导卡应无垂直滚动溢出，当前 maximum={dlg.scroll_area.verticalScrollBar().maximum()}",
        )
        self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)

        # 模拟矮屏（availableGeometry 高 640px）安全夹紧，不超出工作区
        with patch("onboarding_dialog._available_screen_height", return_value=640):
            dlg_small = OnboardingDialog(ctrl)
            self.addCleanup(dlg_small.deleteLater)
            self.addCleanup(dlg_small.close)
            self.assertLessEqual(dlg_small.height(), 600)
            self.assertGreaterEqual(dlg_small.height(), dlg_small.minimumHeight())


if __name__ == "__main__":
    unittest.main()

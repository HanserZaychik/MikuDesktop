"""R2-Wave 3C 单元测试：右键菜单 4 分组瘦身、工作穿透提示与脚边微标、互动彩蛋、记忆撤回条、微音效串联与几何零溢出。"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea
    from agenda import Reminder
    from agenda_reminder import ReminderPopup
    from companion import ACTION_LABELS
    from daily_lot import LOT_POOL
    from desktop_memory import DesktopMemory
    import main
    from onboarding_dialog import OnboardingDialog
    from settings_store import DEFAULTS, Store


def _count_visible_pixels(image, x0: int, y0: int, x1: int, y1: int) -> int:
    total = 0
    for y in range(max(0, y0), min(image.height(), y1)):
        for x in range(max(0, x0), min(image.width(), x1)):
            if image.pixelColor(x, y).alpha() > 20:
                total += 1
    return total


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R2Wave3RitualsAndPolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r2w3c-", dir=Path(__file__).parent)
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
            c.pet.bubble, c.pet, c.panel, c.menu,
            c.action_picker, c.motion_preview, c.focus_dialog, c.daily_lot_dialog,
            getattr(c, "onboarding_dialog", None), getattr(c, "work_mode_toast", None),
        ):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    # ---- 1. 右键菜单 4 分组瘦身 + 全量兼容 Action 属性 ----

    def test_context_menu_four_groups_compact_height_and_legacy_actions_preserved(self):
        c = self.c
        top_actions = c.menu.actions()
        separators = [a for a in top_actions if a.isSeparator()]
        non_sep = [a for a in top_actions if not a.isSeparator()]

        # 4 个语义分组 = 3 条分隔线，v4.0 收拢花笺/周记/图鉴/日程进「花间时光」子菜单，顶层更清爽（10 项，<= 405px）
        self.assertEqual(len(separators), 3)
        self.assertEqual(len(non_sep), 10)
        self.assertIsNotNone(getattr(c, "moments_menu", None))
        for ma in (c.daily_lot_action, c.weekly_letter_action, c.codex_action, c.agenda_action):
            self.assertIn(ma, c.moments_menu.actions())
        menu_height = c.menu.sizeHint().height()
        self.assertLessEqual(menu_height, 405, f"右键菜单一级高度应显著低于旧 496px，当前 {menu_height}px")

        # 关键既有公开属性完整保留
        for attr in (
            "chat_action", "gift_menu", "daily_lot_action", "weekly_letter_action", "picker_action",
            "mode_menu", "focus_action", "skin_menu", "work_action", "work_mode_action",
            "agenda_action", "settings_action", "window_menu",
            "preview_action", "reset_pet_action", "pause_action", "hide_action", "quit_action",
        ):
            self.assertIsNotNone(getattr(c, attr, None), f"缺少兼容菜单属性: {attr}")
        self.assertIs(c.work_mode_action, c.work_action)

        # 专注读书已聚合进「陪伴模式」子菜单，同时保留 mode_actions['focus'] 互斥契约
        self.assertIn(c.focus_action, c.mode_menu.actions())
        self.assertIs(c.mode_actions["focus"], c.focus_action)
        self.assertIn(c.preview_action, c.window_menu.actions())
        self.assertIn(c.pause_action, c.window_menu.actions())
        self.assertIn(c.hide_action, c.window_menu.actions())
        self.assertEqual(c.picker_action.text(), "来个小动作")
        self.assertIn(c.picker_action, top_actions)
        self.assertEqual(c.quit_action.text(), "退出 Miku")

    # ---- 2. 工作穿透轻提示条 + 脚边极淡微标 ----

    def test_work_mode_toast_and_foot_badge_rendering(self):
        c = self.c
        pet = c.pet
        pet.show()
        self.app.processEvents()

        normal_img = pet.grab().toImage()
        foot_normal = _count_visible_pixels(normal_img, 10, normal_img.height() - 18, normal_img.width() - 10, normal_img.height())

        c.toggle_work_mode()
        self.app.processEvents()
        self.assertTrue(pet.work_mode)
        self.assertTrue(c.work_action.isChecked())
        toast = c.shell.work_mode_toast
        self.assertIsNotNone(toast)
        self.assertTrue(toast.isVisible())
        self.assertIn("工作穿透模式", toast.label.text())
        self.assertIn(c.store.settings["work_hotkey"], toast.label.text())
        self.assertTrue(toast.timer.isActive())
        self.assertTrue(toast.testAttribute(Qt.WA_TransparentForMouseEvents))

        # 穿透态脚边应绘出清晰可见的半透明胶囊微标
        work_img = pet.grab().toImage()
        foot_work = _count_visible_pixels(work_img, 10, work_img.height() - 18, work_img.width() - 10, work_img.height())
        self.assertGreater(foot_work, foot_normal + 120, "工作穿透态应在脚边绘制穿透微标")

        # 退出穿透模式：提示条隐藏且脚边微标消失
        c.toggle_work_mode()
        self.app.processEvents()
        self.assertFalse(pet.work_mode)
        self.assertFalse(toast.isVisible())
        restored_img = pet.grab().toImage()
        foot_restored = _count_visible_pixels(restored_img, 10, restored_img.height() - 18, restored_img.width() - 10, restored_img.height())
        self.assertEqual(foot_restored, foot_normal)

    # ---- 3. 互动彩蛋可发现性（ActionPicker 持久化关闭 + Onboarding 初见气泡 + 摸头/顺毛气泡） ----

    def test_action_picker_easter_tip_persistence_and_onboarding_welcome_bubble(self):
        c = self.c
        self.assertFalse(DEFAULTS["interaction_tips_dismissed"])
        c.open_action_picker()
        picker = c.action_picker
        self.assertIsNotNone(picker)
        self.assertFalse(picker.tips_card.isHidden())
        self.assertIn("小秘密", picker.tips_label.text())

        # 关闭按钮不会污染 QPushButton 动作按钮集合
        push_buttons = [b for b in picker.findChildren(QPushButton) if b is not picker.preview_button]
        self.assertEqual(len(push_buttons), len(ACTION_LABELS))

        # 点击 × 永久关闭并持久化到 settings.json
        picker.tips_close_button.click()
        self.assertTrue(picker.tips_card.isHidden())
        self.assertTrue(c.store.settings["interaction_tips_dismissed"])
        self.assertTrue(Store(c.store.root).settings["interaction_tips_dismissed"])

        # 再次打开仍保持关闭
        picker.hide()
        c.open_action_picker()
        self.assertTrue(picker.tips_card.isHidden())

        # OnboardingDialog 完成与跳过时，若桌宠可见，温柔弹一句附带彩蛋提示的初次见面气泡
        c.pet.show()
        self.app.processEvents()
        c.pet.bubble.hide()
        dlg_finish = OnboardingDialog(c)
        self.addCleanup(dlg_finish.deleteLater)
        dlg_finish.complete_onboarding()
        self.assertTrue(c.pet.bubble.isVisible())
        self.assertIn("摸", c.pet.bubble.label.text())

        c.pet.bubble.hide()
        dlg_skip = OnboardingDialog(c)
        self.addCleanup(dlg_skip.deleteLater)
        dlg_skip.skip_onboarding()
        self.assertTrue(c.pet.bubble.isVisible())
        self.assertIn("你好呀", c.pet.bubble.label.text())
        self.assertNotIn("Master", c.pet.bubble.label.text())

    def test_headpat_pout_and_soothe_bubbles_with_cooldown(self):
        c, pet = self.c, self.c.pet
        pet.show()
        pet.rendered = pet.renderer.render(pet.width(), pet.pose, pet.devicePixelRatioF())
        head = QPoint(pet.width() // 2, round(pet.width() * 0.27))

        # 三连摸头触发气鼓鼓傲娇短气泡
        with patch.object(pet.bubble, "say", wraps=pet.bubble.say) as say_spy:
            now = time.monotonic()
            pet.pending_head_taps = [now - 0.6, now - 0.3, now]
            pet.confirm_head_taps()
            self.assertEqual(say_spy.call_count, 1)
            self.assertTrue(pet.bubble.isVisible())

            # 15 秒冷却内再次触发不会刷屏
            pet.pending_head_taps = [now + 0.1]
            pet.confirm_head_taps()
            self.assertEqual(say_spy.call_count, 1)

        # 慢速顺毛哄好触发温柔原谅短气泡
        pet.bubble.hide()
        with patch.object(main.time, "monotonic", return_value=900.0) as clock, \
                patch.object(pet.bubble, "say", wraps=pet.bubble.say) as say_spy:
            for t in (899.0, 899.3, 899.6):
                pet.touch_mood.pat(t)
            anchor = pet.mapToGlobal(head)
            QTest.mousePress(pet, Qt.LeftButton, pos=head)
            for dx in (5, 12, 20, 25, 19, 12, 4, -3):
                clock.return_value += 0.12
                ev = QMouseEvent(
                    QEvent.MouseMove,
                    QPointF(pet.mapFromGlobal(anchor + QPoint(dx, 1))),
                    QPointF(anchor + QPoint(dx, 1)),
                    Qt.NoButton,
                    Qt.LeftButton,
                    Qt.NoModifier,
                )
                QApplication.sendEvent(pet, ev)
            QTest.mouseRelease(pet, Qt.LeftButton, pos=head)
            self.assertEqual(pet.comfort.kind, "soothed")
            self.assertEqual(say_spy.call_count, 1)
            self.assertTrue(pet.bubble.isVisible())

    # ---- 4. 聊天 5 秒可撤回「Miku 记进手账了」轻提示条 ----

    def test_memory_toast_show_view_and_undo_deletes_card(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()
        self.assertTrue(p.memory_toast.isHidden())

        saved = c.shell.capture_chat_memory("我最喜欢喝宇治抹茶拿铁", sync=True)
        self.assertTrue(saved)
        card_id, content = saved[-1]
        self.assertIn("抹茶拿铁", content)
        self.assertFalse(p.memory_toast.isHidden())
        self.assertIn("Miku 记进手账了", p.memory_toast_label.text())
        self.assertTrue(p._memory_toast_timer.isActive())

        # 点击「查看」切换到记忆手账页签并隐藏轻提示条
        p.memory_toast_view_button.click()
        self.assertEqual(p.tabs.currentIndex(), 2)
        self.assertTrue(p.memory_toast.isHidden())

        # 确认卡片真实存在于 DesktopMemory，然后通过「撤回」立刻删除并收起
        mem = DesktopMemory(c.store.root, "")
        _, rows_before, _ = mem.page("宇治抹茶拿铁", 0, 10)
        self.assertEqual(len(rows_before), 1)
        self.assertEqual(rows_before[0]["id"], card_id)

        p.tabs.setCurrentIndex(0)
        p.show_memory_toast(card_id, content)
        self.assertFalse(p.memory_toast.isHidden())
        p.memory_toast_undo_button.click()
        self.assertTrue(p.memory_toast.isHidden())
        _, rows_after, _ = mem.page("宇治抹茶拿铁", 0, 10)
        self.assertEqual(rows_after, [])
        self.assertIn("已撤回", p.status.text())

    # ---- 5. 设置页微音效开关持久化 + Tab 2 垂直零滚动 + 4 Tab 水平零溢出 ----

    def test_settings_ui_sfx_persistence_and_zero_scroll_overflow(self):
        c, p = self.c, self.c.panel
        self.assertTrue(DEFAULTS["ui_sfx"])
        self.assertTrue(p.ui_sfx.isChecked())

        p.tabs.setCurrentIndex(1)
        p.show()
        for width, height in ((490, 690), (450, 580)):
            with self.subTest(size=(width, height)):
                p.resize(width, height)
                self.app.processEvents()
                for idx in range(p.settings_tabs.count()):
                    p.settings_tabs.setCurrentIndex(idx)
                    self.app.processEvents()
                    scroll = p.settings_tabs.widget(idx)
                    self.assertIsInstance(scroll, QScrollArea)
                    self.assertEqual(
                        scroll.horizontalScrollBar().maximum(),
                        0,
                        msg=f"尺寸 {(width, height)} 下 Tab {idx} 出现横向溢出",
                    )

        # 默认尺寸 490x690 下 Tab 2 加入 ui_sfx 复选框后依然垂直零滚动
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        media_scroll = p.settings_tabs.widget(2)
        self.assertEqual(
            media_scroll.verticalScrollBar().maximum(),
            0,
            msg=f"Tab 2 出现垂直滚动条 maximum={media_scroll.verticalScrollBar().maximum()}",
        )

        # 开关脏态、保存持久化、sync_from_settings 同步与静音拦截
        p.ui_sfx.setChecked(False)
        self.assertTrue(p.has_unsaved_settings())
        self.assertTrue(p.save(refresh_connection=False))
        self.assertFalse(c.store.settings["ui_sfx"])
        self.assertFalse(Store(c.store.root).settings["ui_sfx"])

        fake_player = Mock()
        c.ui_sfx = fake_player
        self.assertFalse(c.play_ui_sfx("gift_ding"))
        fake_player.play.assert_not_called()

        c.store.settings["ui_sfx"] = True
        p.sync_from_settings()
        self.assertTrue(p.ui_sfx.isChecked())
        self.assertTrue(c.play_ui_sfx("gift_ding"))
        fake_player.play.assert_called_once_with("gift_ding", enabled=True, volume=55)

    # ---- 6. 四位一体微音效、上上签 4 秒花瓣雨与 3A/3B 契约透传 ----

    def test_four_sfx_hooks_great_lot_petal_rain_and_gift_reaction(self):
        c = self.c
        c.pet.show()
        self.app.processEvents()

        played = []
        with patch.object(c, "play_ui_sfx", side_effect=lambda kind: played.append(kind) or True):
            # 1) 番茄钟完成 -> pomodoro_chime + 桌面鼓励提示
            c.pomodoro.start()
            with patch.object(c.tray, "showMessage"):
                c.focus_elapsed("focus")
            self.assertIn("pomodoro_chime", played)
            self.assertIsNotNone(c.shell.work_mode_toast)
            self.assertTrue(c.shell.work_mode_toast.isVisible())
            c.pomodoro.stop()

            # 2) 日程提醒弹窗 -> agenda_bell
            notice = Reminder("ev-sfx", "event", "下午三点喝杯茶", datetime(2026, 11, 20, 15, 0))
            popup = ReminderPopup(notice, rig=c.pet.base_renderer)
            self.addCleanup(popup.deleteLater)
            popup.show_for_pet(c.pet)
            self.assertIn("agenda_bell", played)
            popup.hide()

            # 3) 每日花笺摇签 -> lot_shake；抽到上上签 -> lot_great + 专属气泡 + 4 秒花瓣雨
            c.open_daily_lot()
            dlg = c.daily_lot_dialog
            dlg.start_draw()
            self.assertIn("lot_shake", played)
            dlg._shake_timer.stop()

            great_lot = next(item for item in LOT_POOL if item.rank == "上上签")
            before_img = c.pet.grab().toImage()
            c.on_daily_lot_drawn({"day": "2026-11-20", "lot": great_lot, "term": "", "weather": "clear"})
            self.assertIn("lot_great", played)
            self.assertTrue(c.pet.bubble.isVisible())
            self.assertIn(great_lot.flower, c.pet.bubble.label.text())
            self.assertGreater(c.pet.celebration_until, time.monotonic() + 2.5)
            after_img = c.pet.grab().toImage()
            self.assertNotEqual(before_img, after_img)

            # 4) 右键投喂 -> gift_ding + 温柔回应气泡（含 8s 冷却防连点刷屏）
            c.pet.celebration_until = 0.0
            c.pet.bubble.hide()
            c.gift_menu.actions()[0].trigger()
            self.assertIn("gift_ding", played)
            self.assertTrue(c.pet.bubble.isVisible())
            first_gift_text = c.pet.bubble.label.text()
            c.pet.comfort.kind = None
            c.pet.bubble.hide()
            c.gift_menu.actions()[1].trigger()
            self.assertEqual(played.count("gift_ding"), 2)
            self.assertFalse(c.pet.bubble.isVisible(), "8 秒冷却内连续投喂不应再次弹出气泡")
            self.assertTrue(first_gift_text)

    def test_3a_3b_contracts_music_source_app_and_startup_context_passthrough(self):
        c = self.c

        # 3A 契约：desktop_snapshot 透传 music_source_app
        captured_snap = {}
        c.qq_monitor.track = SimpleNamespace(title="Tell Your World", source_app="网易云音乐")

        def spy_snapshot(*args, **kwargs):
            captured_snap.update(kwargs)
            return {"mode": "normal", "music_source_app": kwargs.get("music_source_app", "")}

        with patch.object(c.desktop_state, "snapshot", side_effect=spy_snapshot):
            res = c.desktop_snapshot()
        self.assertEqual(captured_snap.get("music_source_app"), "网易云音乐")
        self.assertEqual(res["music_source_app"], "网易云音乐")

        # 3B 契约：greeting 向 startup_message 透传 companion_days / due_promises / weather / solar_term
        c.store.settings.update(startup_greeting="natural")
        c.engine.set_settings(quiet_hours=None)
        c.ambience.season = "lichun"
        captured_greet = {}

        def spy_startup(wall, state, established, **kwargs):
            captured_greet.update(kwargs)
            return "立春快乐，Master♪", {"welcomed": True, "last_greeting_at": wall.isoformat(timespec="seconds")}

        with patch.object(main, "startup_message", side_effect=spy_startup), \
                patch.object(c.ambience, "current_weather", return_value="rain"), \
                patch.object(c.pet.bubble, "say") as say:
            c.greeting()
        self.assertEqual(captured_greet.get("weather"), "rain")
        self.assertEqual(captured_greet.get("solar_term"), "立春")
        self.assertIn("companion_days", captured_greet)
        self.assertIn("due_promises", captured_greet)
        say.assert_called_once()

    # ---- 7. main.py 行数架构门禁（严格保持 < 1650 行） ----

    def test_main_py_stays_under_1650_lines(self):
        line_count = len((main.ROOT / "main.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(line_count, 1650, f"main.py 当前 {line_count} 行，超出 1650 行架构门禁")


if __name__ == "__main__":
    unittest.main()

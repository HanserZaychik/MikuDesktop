"""R2-Wave 1C 回归测试：DPI/溢出修复、保存回滚安全、API 掩码复位、幽灵按钮清零与浮层质感。"""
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
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QScrollArea, QWidget
    from companion import ACTION_LABELS
    from focus_mini_bar import FocusMiniBar
    from focus_timer import FocusDialog, Pomodoro
    import main
    from motion_preview import ActionPicker
    from onboarding_dialog import OnboardingDialog
    from pajama_skin import PAJAMA_ACTION_LABELS
    from settings_store import Store


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R2Wave1UiFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r2w1c-", dir=Path(__file__).parent)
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

    def test_panel_settings_tabs_zero_horizontal_overflow_and_tab2_zero_vertical_overflow(self):
        p = self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()

        # 校验默认宽度 490x690 与最小宽度 450x580 下，所有 4 个设置页签均零横向溢出
        for width, height in ((490, 690), (450, 580)):
            with self.subTest(size=(width, height)):
                p.resize(width, height)
                self.app.processEvents()
                # 顶部副标题已精简且在最小宽下不被挤切
                self.assertEqual(p.eyebrow.text(), "MIKU · 桌面陪伴")
                self.assertGreaterEqual(p.eyebrow.width(), p.eyebrow.sizeHint().width())

                for idx in range(p.settings_tabs.count()):
                    p.settings_tabs.setCurrentIndex(idx)
                    self.app.processEvents()
                    scroll = p.settings_tabs.widget(idx)
                    self.assertIsInstance(scroll, QScrollArea)
                    self.assertEqual(
                        scroll.horizontalScrollBar().maximum(),
                        0,
                        msg=f"尺寸 {(width, height)} 下设置 Tab {idx} 出现横向溢出",
                    )

                # Tab 1「AI 对话与人设」所有右侧按钮和下拉框 100% 落在视口内
                p.settings_tabs.setCurrentIndex(1)
                self.app.processEvents()
                ai_scroll = p.settings_tabs.widget(1)
                vp_w = ai_scroll.viewport().width()
                for name, widget in (
                    ("chat_backend", p.chat_backend),
                    ("api_key_toggle", p.api_key_toggle),
                    ("sticker_browse", p.sticker_browse),
                    ("bot_browse", p.bot_browse),
                    ("preset_qwen", p.api_preset_buttons["qwen"]),
                    ("preset_ollama", p.api_preset_buttons["ollama"]),
                ):
                    right_x = widget.mapTo(ai_scroll.viewport(), QPoint(widget.width() - 1, 0)).x()
                    self.assertLess(
                        right_x,
                        vp_w,
                        msg=f"尺寸 {(width, height)} 下 Tab 1 控件 {name} 右边缘 {right_x} 超出视口宽 {vp_w}",
                    )

        # 默认尺寸 490x690 下，Tab 2「音乐与白噪音」零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        media_scroll = p.settings_tabs.widget(2)
        self.assertEqual(media_scroll.verticalScrollBar().maximum(), 0, "Tab 2 默认高度下不应出现垂直滚动条")

        # Tab 0 两段表单左缘垂直对齐
        p.settings_tabs.setCurrentIndex(0)
        self.app.processEvents()
        tab0_vp = p.settings_tabs.widget(0).viewport()
        skin_x = p.skin_choice.mapTo(tab0_vp, QPoint(0, 0)).x()
        weather_x = p.weather_place.mapTo(tab0_vp, QPoint(0, 0)).x()
        self.assertEqual(skin_x, weather_x, f"Tab 0 两段表单左缘未对齐: {skin_x} vs {weather_x}")

        # 聊天记录区最小高度保护 + 去除生硬技术黑话
        self.assertGreaterEqual(p.transcript.minimumHeight(), 180)
        self.assertNotIn("SSE", p.api_stream.text())
        self.assertNotIn("SMTC", p.music_source.itemText(0))
        self.assertNotIn("0ms", p.weather_place.placeholderText())
        self.assertNotIn("0ms", p.weather_offline_hint.text())

    def test_onboarding_639px_height_keeps_inputs_tall_preset_active_and_reject_rolls_back(self):
        c = self.c
        init_size = c.store.settings["size"]
        c.store.settings["onboarding_done"] = False

        dlg = OnboardingDialog(c)
        self.addCleanup(dlg.deleteLater)
        dlg.resize(500, 639)
        dlg.show()
        self.app.processEvents()

        # 卡片包在无边框 QScrollArea 中且禁用横向滚动条
        self.assertIsInstance(dlg.scroll_area, QScrollArea)
        self.assertEqual(dlg.scroll_area.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertTrue(dlg.scroll_area.widgetResizable())

        # 受限 639px 逻辑高度下，卡片 ③ 三个 QLineEdit 均保持 >= 34px 不被压扁
        for name, field in (
            ("city_edit", dlg.city_edit),
            ("api_base_url", dlg.api_base_url),
            ("api_model", dlg.api_model),
            ("api_key", dlg.api_key),
        ):
            self.assertGreaterEqual(
                field.height(),
                34,
                msg=f"639px 高度下 {name} 被压缩为 {field.height()}px (< 34px)",
            )

        # 预设按钮点击呈现选中态高亮，切换时互斥刷新
        dlg.preset_buttons["deepseek"].click()
        self.assertTrue(dlg.preset_buttons["deepseek"].property("active"))
        self.assertFalse(dlg.preset_buttons["ollama"].property("active"))
        dlg.preset_buttons["ollama"].click()
        self.assertTrue(dlg.preset_buttons["ollama"].property("active"))
        self.assertFalse(dlg.preset_buttons["deepseek"].property("active"))

        # 拖动预览改变尺寸并打开明文显示，然后通过 reject() 关闭（模拟点 × 或 Esc）
        dlg.size_slider.setValue(390)
        self.assertEqual(c.pet.width(), 390)
        dlg.api_key_toggle.setChecked(True)
        self.assertEqual(dlg.api_key.echoMode(), QLineEdit.Normal)

        dlg.reject()
        self.assertTrue(dlg.skipped)
        self.assertEqual(c.pet.width(), init_size)
        self.assertEqual(dlg.api_key.echoMode(), QLineEdit.Password)
        self.assertTrue(c.store.settings["onboarding_done"])
        self.assertTrue(Store(c.store.root).settings["onboarding_done"])

    def test_action_picker_no_ghost_buttons_and_no_bottom_clipping(self):
        picker = ActionPicker()
        self.addCleanup(picker.deleteLater)
        picker.show()
        self.app.processEvents()

        # 连续多次切换动作集合，故意不等 DeferredDelete 立刻检查活跃子按钮数量
        picker.set_actions(ACTION_LABELS, show_preview=True)
        active_1 = [b for b in picker.findChildren(QPushButton) if b is not picker.preview_button]
        self.assertEqual(len(active_1), len(ACTION_LABELS))

        picker.set_actions(PAJAMA_ACTION_LABELS, show_preview=False)
        active_2 = [b for b in picker.findChildren(QPushButton) if b is not picker.preview_button]
        self.assertEqual(len(active_2), len(PAJAMA_ACTION_LABELS))
        self.assertFalse(picker.preview_button.isVisible())

        picker.set_actions(ACTION_LABELS, show_preview=True)
        self.app.processEvents()
        active_3 = [b for b in picker.findChildren(QPushButton) if b is not picker.preview_button]
        self.assertEqual(len(active_3), len(ACTION_LABELS))
        self.assertTrue(picker.preview_button.isVisible())

        # 所有按钮及底部「打开动作预览」按钮均完整在窗口高度内，不被裁切
        for btn in active_3 + [picker.preview_button]:
            self.assertLessEqual(
                btn.geometry().bottom(),
                picker.height(),
                msg=f"按钮 {btn.text()} 底部 {btn.geometry().bottom()} 超出窗口高度 {picker.height()}",
            )

    def test_memory_journal_list_disables_horizontal_scrollbar_and_elides_right(self):
        journal = self.c.panel.journal
        self.assertEqual(journal.entries.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertEqual(journal.entries.textElideMode(), Qt.ElideRight)

    def test_panel_hide_and_close_reset_api_key_mask_and_save_failure_rolls_back(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()

        # 1. hide() 与 close() 均把明文 API Key 复位为密码掩码
        p.api_key.setText("sk-secret-reset-check")
        p.api_key_toggle.setChecked(True)
        self.assertEqual(p.api_key.echoMode(), QLineEdit.Normal)
        self.assertEqual(p.api_key_toggle.text(), "隐藏")
        p.hide()
        self.assertFalse(p.api_key_toggle.isChecked())
        self.assertEqual(p.api_key_toggle.text(), "显示")
        self.assertEqual(p.api_key.echoMode(), QLineEdit.Password)

        p.show()
        p.api_key_toggle.setChecked(True)
        self.assertEqual(p.api_key.echoMode(), QLineEdit.Normal)
        p.close()
        self.assertFalse(p.api_key_toggle.isChecked())
        self.assertEqual(p.api_key.echoMode(), QLineEdit.Password)

        # 2. save_settings_safe 返回 False 时完整回滚内存设置、皮肤与界面控件
        orig_size = c.store.settings["size"]
        orig_vol = c.store.settings["volume"]
        orig_model = c.store.settings["api_model"]
        orig_roam = c.store.settings["roam"]
        orig_skin = c.store.settings["skin"]
        orig_pet_skin = c.pet.skin_key

        p.size.setValue(395)
        p.volume.setValue(18)
        p.api_model.setText("temp-unsaved-model")
        p.roam.setChecked(not orig_roam)
        kimono_idx = p.skin_choice.findData("kimono")
        p.skin_choice.setCurrentIndex(kimono_idx)

        with patch.object(c, "save_settings_safe", return_value=False):
            self.assertFalse(p.save(refresh_connection=False))

        self.assertEqual(c.store.settings["size"], orig_size)
        self.assertEqual(c.store.settings["volume"], orig_vol)
        self.assertEqual(c.store.settings["api_model"], orig_model)
        self.assertEqual(c.store.settings["roam"], orig_roam)
        self.assertEqual(c.store.settings["skin"], orig_skin)
        self.assertEqual(c.pet.skin_key, orig_pet_skin)
        # 界面控件同步回滚
        self.assertEqual(p.size.value(), orig_size)
        self.assertEqual(p.volume.value(), orig_vol)
        self.assertEqual(p.api_model.text(), orig_model)
        self.assertEqual(p.roam.isChecked(), orig_roam)
        self.assertEqual(p.skin_choice.currentData(), orig_skin)

        # 3. 落盘直接抛出 OSError 时同样安全捕获并完整回滚
        p.size.setValue(360)
        p.api_model.setText("oserror-unsaved-model")
        with patch.object(c, "save_settings_safe", side_effect=OSError("disk full")):
            self.assertFalse(p.save(refresh_connection=False))
        self.assertEqual(c.store.settings["size"], orig_size)
        self.assertEqual(c.store.settings["api_model"], orig_model)
        self.assertEqual(p.size.value(), orig_size)
        self.assertEqual(p.api_model.text(), orig_model)
        self.assertIn("保存失败", p.status.text())

    def test_focus_mini_bar_skip_label_pajama_theme_and_focus_dialog_active_task(self):
        now = [100.0]
        pomodoro = Pomodoro(clock=lambda: now[0])
        fake_pet = QWidget()
        fake_pet.skin_key = "kimono"
        fake_pet.is_pajama = False
        fake_pet.setFixedSize(240, 254)
        self.addCleanup(fake_pet.close)

        bar = FocusMiniBar(fake_pet, pomodoro)
        self.addCleanup(bar.close)
        dialog = FocusDialog(pomodoro)
        self.addCleanup(dialog.close)

        # idle 态白噪音下拉框与专注目标输入框左缘严格对齐
        dialog.present()
        self.app.processEvents()
        task_x = dialog.task_input.mapTo(dialog, QPoint(0, 0)).x()
        ambient_x = dialog.ambient_combo.mapTo(dialog, QPoint(0, 0)).x()
        self.assertEqual(task_x, ambient_x, f"FocusDialog 白噪音行左缘未对齐: {ambient_x} vs {task_x}")
        self.assertFalse(dialog.active_task_label.isVisible())

        # 开始带专注目标的番茄钟：运行态 FocusDialog 保留只读显示当前专注目标
        dialog.task_input.setText("整理实验记录与图表")
        dialog.primary.click()
        self.app.processEvents()
        self.assertFalse(dialog.settings.isVisible())
        self.assertTrue(dialog.active_task_label.isVisible())
        self.assertEqual(dialog.active_task_label.text(), "专注目标：整理实验记录与图表")

        # 进入短休息阶段：FocusMiniBar 跳过按钮清晰显示「跳过」，绝不含病句「结束休」
        pomodoro.skip()
        self.app.processEvents()
        self.assertEqual(pomodoro.phase, "short_break")
        self.assertEqual(bar.skip_button.text(), "跳过")
        self.assertNotIn("结束休", bar.skip_button.text())
        self.assertTrue(dialog.active_task_label.isVisible())

        # 支持居家睡衣紫星主题手动切换与随桌宠皮肤自动同步
        self.assertEqual(bar.theme_key, "kimono")
        bar.set_theme("pajama")
        self.assertEqual(bar.theme_key, "pajama")
        self.assertFalse(bar.grab().isNull())
        bar.set_theme("kimono")
        self.assertEqual(bar.theme_key, "kimono")
        fake_pet.skin_key = "pajama"
        fake_pet.is_pajama = True
        bar.refresh()
        self.assertEqual(bar.theme_key, "pajama")
        self.assertFalse(bar.grab().isNull())

        # 结束回到 idle 态后隐藏只读目标标签、恢复配置表单
        dialog.stop_button.click()
        self.app.processEvents()
        self.assertFalse(dialog.active_task_label.isVisible())
        self.assertTrue(dialog.settings.isVisible())

    def test_speech_bubble_renders_soft_drop_shadow_without_clipping(self):
        c = self.c
        c.pet.show()
        c.pet.bubble.say("测试一下轻柔外投影♪")
        self.app.processEvents()
        img = c.pet.bubble.grab().toImage()
        self.assertFalse(img.isNull())
        # 气泡底部下方居中处（气泡本体底边下方 1px，阴影区内）应有柔和半透明阴影像素
        shadow_y = img.height() - 11
        center_x = img.width() // 2
        if abs(center_x - c.pet.bubble._tail_x) > 15:
            alpha = img.pixelColor(center_x, shadow_y).alpha()
            self.assertGreater(alpha, 0)
            self.assertLess(alpha, 120)


if __name__ == "__main__":
    unittest.main()

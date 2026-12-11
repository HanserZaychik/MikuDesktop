"""Wave 4A 单元测试：陪伴设置 4 分组 UX、一键预设、热更新一致性、流式预览与首次 30 秒轻向导。"""
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTabWidget
    import chat_panel
    import main
    from onboarding_dialog import OnboardingDialog, should_show_onboarding
    from settings_store import Store
    from settings_widgets import ElidedComboBox


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class Wave4UxAndOnboardingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-wave4-", dir=Path(__file__).parent)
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
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_settings_tabs_structure_and_backward_compatible_attributes(self):
        p = self.c.panel
        # 顶层 Tab 索引 0 为聊天、索引 1 为陪伴设置（冒烟截图依赖）
        self.assertEqual(p.tabs.tabText(0), "和她聊天")
        self.assertEqual(p.tabs.tabText(1), "陪伴设置")
        self.assertEqual(p.tabs.tabText(2), "记忆手账")

        # 5 个清晰子分组页签
        self.assertIsInstance(p.settings_tabs, QTabWidget)
        tab_titles = [p.settings_tabs.tabText(i) for i in range(p.settings_tabs.count())]
        self.assertEqual(tab_titles, ["外观显示", "对话人设", "音乐白噪", "作息按键", "初音语音"])

        # 全部既有属性与新增控件属性完好保留
        required_attrs = (
            "size", "skin_choice", "roam", "gaze_follow", "idle_gestures",
            "fullscreen", "fullscreen_same_monitor", "seasonal", "festivals",
            "local_weather", "weather_place", "weather_info", "weather_choice", "weather_preview",
            "festival_choice", "festival_preview",
            "chat_backend", "api_base_url", "api_key", "api_key_toggle", "api_model",
            "api_system_prompt", "api_stream", "api_preset_buttons", "api_key_notice",
            "sticker_dir", "sticker_browse", "bot_path", "bot_browse",
            "music_source", "qq_music_path", "qq_music_browse", "qq_playlist_name",
            "voice", "volume", "volume_slider", "focus_ambient", "focus_ambient_volume",
            "ambient_keep_in_fullscreen",
            "voice_pack_enabled", "voice_pack_test_button",
            "tts_mode", "tts_local_box", "tts_local_url", "tts_local_service_dir", "tts_local_service_browse", "tts_local_mood",
            "tts_local_speed", "tts_local_speed_slider",
            "tts_local_health_button", "tts_local_preview_button",
            "tts_api_box", "tts_api_provider", "tts_api_url", "tts_api_key",
            "tts_api_key_toggle", "tts_api_key_notice", "tts_api_model", "tts_api_voice",
            "tts_api_preview_button", "tts_status_label",
            "startup_greeting", "proactive", "frequency", "quiet", "break_time",
            "focus_minutes", "short_break_minutes", "long_break_minutes",
            "chat_hotkey", "work_hotkey", "hotkey_info",
            "preview_button", "reconnect_button",
        )
        for attr in required_attrs:
            self.assertTrue(hasattr(p, attr), msg=f"缺少属性: {attr}")

    def test_multiline_prompt_and_hotkey_sequence_edit_compat(self):
        p = self.c.panel

        # 多行人设框 .text() / .setText() / .setPlaceholderText() 兼容与多行保存
        p.api_system_prompt.setPlaceholderText("自定义人设占位")
        self.assertEqual(p.api_system_prompt.placeholderText(), "自定义人设占位")
        multiline_prompt = "你是温柔的初音未来。\n请用简短可爱的中文回应。"
        p.api_system_prompt.setText(multiline_prompt)
        self.assertEqual(p.api_system_prompt.text(), multiline_prompt)

        # QKeySequenceEdit 快捷键控件支持按键录制、文本读写、占位符与清除按钮
        p.chat_hotkey.setPlaceholderText("按下聊天快捷键")
        self.assertEqual(p.chat_hotkey.placeholderText(), "按下聊天快捷键")
        p.chat_hotkey.setText("ctrl + alt + k")
        self.assertEqual(p.chat_hotkey.text(), "ctrl + alt + k")
        p.work_hotkey.key_edit.setKeySequence(QKeySequence("Ctrl+Shift+W"))
        self.assertEqual(p.work_hotkey.text(), "Ctrl+Shift+W")

        self.assertTrue(p.save(refresh_connection=False))
        reloaded = Store(self.c.store.root)
        self.assertEqual(reloaded.settings["api_system_prompt"], multiline_prompt)
        self.assertEqual(reloaded.settings["chat_hotkey"], "Ctrl+Alt+K")
        self.assertEqual(reloaded.settings["work_hotkey"], "Ctrl+Shift+W")

        # 清除按钮将快捷键清空并可保存为关闭状态
        p.work_hotkey.clear_button.click()
        self.assertEqual(p.work_hotkey.text(), "")
        self.assertTrue(p.save(refresh_connection=False))
        self.assertEqual(Store(self.c.store.root).settings["work_hotkey"], "")

        # 非法字符串 setText 仍被保留以触发 parse_hotkey 校验拦阻
        p.chat_hotkey.setText("Ctrl+UnknownKey")
        self.assertFalse(p.save(refresh_connection=False))
        self.assertIn("不支持的按键", p.status.text())

    def test_api_provider_presets_fill_and_never_clear_existing_key(self):
        p = self.c.panel
        p.api_key.setText("sk-my-existing-secret")

        # 点击 DeepSeek 预设
        p.api_preset_buttons["deepseek"].click()
        self.assertEqual(p.api_base_url.text(), "https://api.deepseek.com/v1")
        self.assertEqual(p.api_model.text(), "deepseek-chat")
        self.assertEqual(p.api_key.text(), "sk-my-existing-secret")

        # 点击通义千问预设
        p.api_preset_buttons["qwen"].click()
        self.assertEqual(p.api_base_url.text(), "https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(p.api_model.text(), "qwen-plus")
        self.assertEqual(p.api_key.text(), "sk-my-existing-secret")

        # 点击硅基流动预设
        p.api_preset_buttons["siliconflow"].click()
        self.assertEqual(p.api_base_url.text(), "https://api.siliconflow.cn/v1")
        self.assertEqual(p.api_model.text(), "Qwen/Qwen2.5-7B-Instruct")
        self.assertEqual(p.api_key.text(), "sk-my-existing-secret")

        # 点击本地 Ollama 预设：不误删已有 Key，并给出免 Key 提示
        p.api_preset_buttons["ollama"].click()
        self.assertEqual(p.api_base_url.text(), "http://127.0.0.1:11434/v1")
        self.assertEqual(p.api_model.text(), "qwen2.5:7b")
        self.assertEqual(p.api_key.text(), "sk-my-existing-secret")
        self.assertFalse(p.api_key_notice.isHidden())
        self.assertIn("免 API Key", p.api_key_notice.text())

    def test_skin_validation_precedes_disk_save_and_warning_not_overwritten(self):
        c, p = self.c, self.c.panel
        c.pet.pajama_renderer = None
        c.pet.skin_key = "kimono"
        pajama_idx = p.skin_choice.findData("pajama")
        self.assertGreaterEqual(pajama_idx, 0)
        p.skin_choice.setCurrentIndex(pajama_idx)

        # 模拟缺少居家睡衣资产导致回退 kimono
        with patch.object(main, "is_pajama_skin_available", return_value=False):
            self.assertTrue(p.save(refresh_connection=False))

        # 内存、UI 下拉框与磁盘 settings.json 全部为最终生效的 kimono，绝不残留 "pajama"
        self.assertEqual(c.store.settings["skin"], "kimono")
        self.assertEqual(p.skin_choice.currentData(), "kimono")
        disk_raw = json.loads((c.store.root / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(disk_raw["skin"], "kimono")
        self.assertEqual(Store(c.store.root).settings["skin"], "kimono")

        # 状态提示栏显式呈现回退告警，不被纯“已保存”覆盖
        self.assertIn("睡衣", p.status.text())
        self.assertIn("回退", p.status.text())

    def test_hotkey_conflict_warning_and_hot_sync_volume_music_stream_dpapi(self):
        c, p = self.c, self.c.panel

        # 1. 热键系统占用告警不被固定“已保存”文案覆盖
        with patch.object(
            c,
            "apply_hotkeys",
            return_value={
                "chat": (False, "Ctrl+Alt+M 已被其他程序占用"),
                "work": (True, "Ctrl+Alt+P（已配置）"),
            },
        ):
            self.assertTrue(p.save(refresh_connection=False))
        self.assertIn("已被其他程序占用", p.status.text())

        # 2. 音量滑块、music_source、api_stream、ambient_keep_in_fullscreen 与 save_settings_safe 热同步
        p.volume_slider.setValue(42)
        self.assertEqual(p.volume.value(), 42)
        p.music_source.setCurrentIndex(p.music_source.findData("qq"))
        p.api_stream.setChecked(False)
        p.ambient_keep_in_fullscreen.setChecked(False)
        p.focus_ambient.setCurrentIndex(p.focus_ambient.findData("rain"))
        p.focus_ambient_volume_slider.setValue(55)
        self.assertEqual(p.focus_ambient_volume.value(), 55)
        p.focus_minutes.setValue(30)

        with patch.object(c, "save_settings_safe", wraps=c.save_settings_safe) as save_safe, \
                patch.object(c, "sync_voice_volume", wraps=c.sync_voice_volume) as sync_vol, \
                patch.object(c.music, "set_music_source", wraps=c.music.set_music_source) as set_music:
            self.assertTrue(p.save(refresh_connection=False))
            save_safe.assert_called_once()
            sync_vol.assert_called_once_with(42)
            set_music.assert_called_with("qq")

        reloaded = Store(c.store.root)
        self.assertEqual(reloaded.settings["volume"], 42)
        self.assertEqual(reloaded.settings["music_source"], "qq")
        self.assertFalse(reloaded.settings["api_stream"])
        self.assertFalse(reloaded.settings["ambient_keep_in_fullscreen"])
        self.assertEqual(reloaded.settings["focus_ambient"], "rain")
        self.assertEqual(reloaded.settings["focus_ambient_volume"], 55)
        self.assertEqual(reloaded.settings["focus_minutes"], 30)

        # 3. DPAPI 跨电脑加密前缀提醒与保存告警保留
        p.api_key.setText("dpapi:AAAA_foreign_machine_cipher")
        self.assertFalse(p.api_key_notice.isHidden())
        self.assertIn("跨电脑加密密钥", p.api_key_notice.text())
        self.assertTrue(p.save(refresh_connection=False))
        self.assertIn("跨电脑加密密钥", p.status.text())

        # 重新填写正常 Key 后，跨机警告消失
        p.api_key.setText("sk-fresh-key")
        self.assertTrue(p.api_key_notice.isHidden() or "跨电脑" not in p.api_key_notice.text())

    def test_stream_preview_does_not_mutate_records_and_clears_on_redraw(self):
        c, p = self.c, self.c.panel
        before_records = list(c.store.records)

        p.update_stream_preview("正在逐字输入 <b>不解析HTML</b> …")
        self.assertFalse(p.stream_preview_card.isHidden())
        self.assertEqual(p.stream_preview_label.text(), "正在逐字输入 <b>不解析HTML</b> …")
        self.assertEqual(c.store.records, before_records)

        # 正式消息落盘后 redraw() 自动收起预览气泡
        c.store.append("assistant", "正式回复已送达♪")
        p.redraw()
        self.assertTrue(p.stream_preview_card.isHidden())
        self.assertEqual(p.stream_preview_label.text(), "")
        self.assertIn("正式回复已送达♪", p.transcript.toPlainText())

        # 显式 clear_stream_preview() 与空白输入自动收起
        p.update_stream_preview("下一段流式预览")
        self.assertFalse(p.stream_preview_card.isHidden())
        p.clear_stream_preview()
        self.assertTrue(p.stream_preview_card.isHidden())
        p.update_stream_preview("   ")
        self.assertTrue(p.stream_preview_card.isHidden())

    def test_onboarding_dialog_skip_save_and_should_show_rules(self):
        # 1. should_show_onboarding 严格边界判断
        fresh_store = SimpleNamespace(established=False, settings={"onboarding_done": False})
        old_store = SimpleNamespace(established=True, settings={"onboarding_done": False})
        done_store = SimpleNamespace(established=False, settings={"onboarding_done": True})
        normal_args = SimpleNamespace(smoke_test=False, offline=False)
        smoke_args = SimpleNamespace(smoke_test=True, offline=False)
        offline_args = SimpleNamespace(smoke_test=False, offline=True)

        self.assertTrue(should_show_onboarding(fresh_store, normal_args))
        self.assertTrue(OnboardingDialog.should_show_onboarding(fresh_store, normal_args))
        self.assertFalse(should_show_onboarding(fresh_store, smoke_args))
        self.assertFalse(should_show_onboarding(fresh_store, offline_args))
        self.assertFalse(should_show_onboarding(old_store, normal_args))
        self.assertFalse(should_show_onboarding(done_store, normal_args))

        # 2. 跳过离线启动：恢复初始尺寸并写入 onboarding_done=True
        c = self.c
        init_size = c.store.settings["size"]
        dlg_skip = OnboardingDialog(c)
        self.addCleanup(dlg_skip.deleteLater)
        dlg_skip.size_slider.setValue(360)
        self.assertEqual(c.pet.width(), 360)  # 拖动即时预览生效
        dlg_skip.skip_button.click()
        self.assertTrue(dlg_skip.skipped)
        self.assertEqual(c.pet.width(), init_size)  # 跳过恢复原尺寸
        self.assertTrue(c.store.settings["onboarding_done"])
        self.assertTrue(Store(c.store.root).settings["onboarding_done"])

        # 3. 完整配置并「开始陪伴」：城市 0ms 本地匹配、AI 预设保留 Key、配置持久化并同步 panel
        c.store.settings["onboarding_done"] = False
        dlg = OnboardingDialog(c)
        self.addCleanup(dlg.deleteLater)
        dlg.size_slider.setValue(310)
        self.assertEqual(c.pet.width(), 310)

        dlg.city_edit.setText("杭州余杭")
        self.assertIsNotNone(dlg.last_city_match)
        self.assertIn("离线瞬时匹配成功", dlg.city_match_label.text())
        self.assertIn("余杭", dlg.city_match_label.text())

        dlg.api_key.setText("sk-onboarding-keep")
        dlg.preset_buttons["deepseek"].click()
        self.assertEqual(dlg.api_base_url.text(), "https://api.deepseek.com/v1")
        self.assertEqual(dlg.api_model.text(), "deepseek-chat")
        self.assertEqual(dlg.api_key.text(), "sk-onboarding-keep")

        dlg.finish_button.click()
        self.assertFalse(dlg.skipped)
        reloaded = Store(c.store.root)
        self.assertTrue(reloaded.settings["onboarding_done"])
        self.assertEqual(reloaded.settings["size"], 310)
        self.assertTrue(reloaded.settings["local_weather"])
        self.assertEqual(reloaded.settings["weather_place"], "杭州余杭")
        self.assertEqual(reloaded.settings["api_base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(reloaded.settings["api_model"], "deepseek-chat")
        self.assertEqual(reloaded.settings["api_key"], "sk-onboarding-keep")
        # 设置面板已同步更新
        self.assertEqual(c.panel.size.value(), 310)
        self.assertEqual(c.panel.weather_place.text(), "杭州余杭")
        self.assertEqual(c.panel.api_base_url.text(), "https://api.deepseek.com/v1")

    def test_onboarding_play_guide_tone_collapsible_ai_skin_and_layout(self):
        c = self.c
        c.store.settings["onboarding_done"] = False
        c.store.settings["skin"] = "auto"
        c.store.settings["api_base_url"] = ""
        c.store.settings["api_key"] = ""

        # 1. 默认状态：去套话零 Master、玩法速览齐全、按钮无尾部省略号、AI 配置默认折叠
        dlg = OnboardingDialog(c)
        self.addCleanup(dlg.deleteLater)
        dlg.show()
        self.app.processEvents()

        self.assertEqual(dlg.windowTitle(), "欢迎来到 Miku · 上手引导")
        self.assertEqual(dlg.skip_button.text(), "先直接开始")
        self.assertEqual(dlg.finish_button.text(), "开始陪伴")

        visible_labels = [lbl.text() for lbl in dlg.findChildren(QLabel) if lbl.isVisible() and lbl.text()]
        joined_labels = "\n".join(visible_labels)
        self.assertNotIn("master", joined_labels.lower())
        self.assertIn("你好呀，我是初音未来♪", joined_labels)
        for keyword in ("Ctrl+Alt+M", "Ctrl+Alt+P", "摸头", "听歌", "番茄钟", "换装"):
            self.assertIn(keyword, joined_labels, msg=f"玩法速览缺少关键词: {keyword}")

        for btn in dlg.findChildren(QPushButton):
            text = btn.text()
            self.assertNotIn("master", text.lower())
            self.assertFalse(text.endswith("…") or text.endswith("..."), msg=f"按钮不应以省略号结尾: {text!r}")

        # 默认尺寸折叠态无水平/垂直溢出，且 150% DPI 受限高度与最小尺寸均零横向溢出、输入框不压扁
        self.assertTrue(dlg.ai_config_box.isHidden())
        self.assertFalse(dlg.ai_toggle_button.isChecked())
        self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)
        self.assertEqual(dlg.scroll_area.verticalScrollBar().maximum(), 0)

        # 点击折叠按钮展开与收起，调用 apply_preset 自动展开
        dlg.ai_toggle_button.click()
        self.app.processEvents()
        self.assertFalse(dlg.ai_config_box.isHidden())
        self.assertTrue(dlg.ai_toggle_button.isChecked())
        self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)

        dlg.ai_toggle_button.click()
        self.app.processEvents()
        self.assertTrue(dlg.ai_config_box.isHidden())
        self.assertFalse(dlg.ai_toggle_button.isChecked())

        self.assertTrue(dlg.apply_preset("deepseek"))
        self.app.processEvents()
        self.assertFalse(dlg.ai_config_box.isHidden())
        self.assertTrue(dlg.ai_toggle_button.isChecked())

        for width, height in ((540, 680), (500, 639), (500, 480)):
            dlg.resize(width, height)
            for expanded in (False, True):
                dlg.ai_toggle_button.setChecked(expanded)
                self.app.processEvents()
                self.assertEqual(
                    dlg.scroll_area.horizontalScrollBar().maximum(),
                    0,
                    msg=f"尺寸 {(width, height)} expanded={expanded} 出现横向溢出",
                )
                for field in (dlg.skin_choice, dlg.city_edit, dlg.api_base_url, dlg.api_model, dlg.api_key):
                    self.assertGreaterEqual(field.height(), 34)

        # 2. 装扮偏好跳过时回滚至初始皮肤，且欢迎气泡自然无 Master
        self.assertIsInstance(dlg.skin_choice, ElidedComboBox)
        self.assertEqual(dlg.skin_choice.currentData(), "auto")
        kimono_idx = dlg.skin_choice.findData("kimono")
        self.assertGreaterEqual(kimono_idx, 0)
        dlg.skin_choice.setCurrentIndex(kimono_idx)
        self.assertEqual(c.pet.skin_key, "kimono")

        c.pet.show()
        self.app.processEvents()
        c.pet.bubble.hide()
        dlg.skip_button.click()
        self.assertTrue(dlg.skipped)
        self.assertEqual(c.store.settings["skin"], "auto")
        self.assertEqual(Store(c.store.root).settings["skin"], "auto")
        self.assertEqual(c.panel.skin_choice.currentData(), "auto")
        self.assertTrue(c.pet.bubble.isVisible())
        bubble_text = c.pet.bubble.label.text()
        self.assertNotIn("master", bubble_text.lower())
        self.assertIn("摸", bubble_text)
        self.assertIn("标题栏", bubble_text)

        # 3. 装扮偏好选择后点击「开始陪伴」持久化保存并同步设置面板
        c.store.settings["onboarding_done"] = False
        dlg_save = OnboardingDialog(c)
        self.addCleanup(dlg_save.deleteLater)
        winter_idx = dlg_save.skin_choice.findData("winter_hanfu")
        self.assertGreaterEqual(winter_idx, 0)
        dlg_save.skin_choice.setCurrentIndex(winter_idx)
        dlg_save.finish_button.click()
        self.assertFalse(dlg_save.skipped)
        self.assertEqual(c.store.settings["skin"], "winter_hanfu")
        self.assertEqual(Store(c.store.root).settings["skin"], "winter_hanfu")
        self.assertEqual(c.panel.skin_choice.currentData(), "winter_hanfu")

        # 4. 初始已配置 api_base_url 或 api_key 时，AI 配置区默认自动展开
        c.store.settings["onboarding_done"] = False
        c.store.settings["api_base_url"] = "https://api.deepseek.com/v1"
        dlg_existing_ai = OnboardingDialog(c)
        self.addCleanup(dlg_existing_ai.deleteLater)
        self.assertFalse(dlg_existing_ai.ai_config_box.isHidden())
        self.assertTrue(dlg_existing_ai.ai_toggle_button.isChecked())

    def test_voice_tab_modes_storage_management_and_auto_height_labels(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox, QScrollArea

        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(4)
        p.show()
        self.app.processEvents()

        # 1. 默认 off 模式：本机与外部 API 子容器隐藏
        self.assertEqual(p.tts_mode.currentData(), "off")
        self.assertTrue(p.tts_local_box.isHidden())
        self.assertTrue(p.tts_api_box.isHidden())

        # 2. 切换 local / api 模式，校验双向语速同步、动态 placeholder 与 450x580 零横向溢出
        p.tts_mode.setCurrentIndex(p.tts_mode.findData("local"))
        self.app.processEvents()
        self.assertFalse(p.tts_local_box.isHidden())
        self.assertTrue(p.tts_api_box.isHidden())
        p.tts_local_speed_slider.setValue(112)
        self.assertAlmostEqual(p.tts_local_speed.value(), 1.12, places=2)
        p.tts_local_speed.setValue(0.86)
        self.assertEqual(p.tts_local_speed_slider.value(), 86)

        for width, height in ((490, 690), (450, 580)):
            p.resize(width, height)
            for mode_key in ("off", "local", "api"):
                p.tts_mode.setCurrentIndex(p.tts_mode.findData(mode_key))
                self.app.processEvents()
                scroll = p.settings_tabs.widget(4)
                self.assertIsInstance(scroll, QScrollArea)
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    msg=f"尺寸 {(width, height)} 下 Tab 4 ({mode_key}) 出现横向溢出",
                )

        p.tts_mode.setCurrentIndex(p.tts_mode.findData("api"))
        p.tts_api_provider.setCurrentIndex(p.tts_api_provider.findData("fish"))
        self.assertIn("fish.audio", p.tts_api_url.placeholderText())
        self.assertIn("s2.1-pro", p.tts_api_model.placeholderText())
        p.tts_api_provider.setCurrentIndex(p.tts_api_provider.findData("openai"))
        self.assertIn("/audio/speech", p.tts_api_url.placeholderText())
        self.assertIn("tts-1", p.tts_api_model.placeholderText())

        # 3. 语音密钥 DPAPI 跨机提示与保存持久化
        p.tts_api_key.setText("dpapi:foreign_voice_cipher")
        self.assertFalse(p.tts_api_key_notice.isHidden())
        self.assertTrue(p.save(refresh_connection=False))
        self.assertIn("跨电脑加密密钥", p.status.text())

        p.tts_api_key.setText("sk-voice-valid")
        p.tts_api_url.setText("https://example.com/v1/audio/speech")
        p.tts_api_model.setText("tts-1-hd")
        p.tts_api_voice.setText("nova")
        p.voice_pack_enabled.setChecked(False)
        self.assertTrue(p.save(refresh_connection=False))
        reloaded = Store(c.store.root)
        self.assertFalse(reloaded.settings["voice_pack_enabled"])
        self.assertEqual(reloaded.settings["tts_mode"], "api")
        self.assertEqual(reloaded.settings["tts_api_provider"], "openai")
        self.assertEqual(reloaded.settings["tts_api_model"], "tts-1-hd")
        self.assertEqual(reloaded.settings["tts_api_voice"], "nova")
        self.assertEqual(reloaded.settings["tts_api_key"], "sk-voice-valid")

        # 4. 动态多行标签防截断 + 天气在线精准定位绿字联动
        p.settings_tabs.setCurrentIndex(0)
        p.resize(450, 580)
        self.app.processEvents()
        p.weather_place.setText("南京市溧水区")
        self.assertIn("不在内置常用市表内", p.weather_offline_hint.text())
        self.assertNotIn("0ms", p.weather_offline_hint.text())
        c.ambience.place = "南京市溧水区"
        c.ambience.point = (31.65, 119.03)
        c.ambience.status_changed.emit("溧水区 · 江苏省 · 阴天\n13.1 °C · 23:45")
        self.app.processEvents()
        self.assertIn("已在线精准定位该区县坐标", p.weather_offline_hint.text())
        single_line_h = p.weather_info.fontMetrics().height()
        self.assertGreaterEqual(p.weather_info.minimumHeight(), single_line_h * 2)

        p.settings_tabs.setCurrentIndex(3)
        self.app.processEvents()
        p.hotkey_info.setText("聊天：Ctrl+Alt+M 已生效 · 穿透：Ctrl+Alt+P 已生效（全局快捷键工作正常）")
        self.app.processEvents()
        self.assertGreaterEqual(p.hotkey_info.minimumHeight(), p.hotkey_info.fontMetrics().height() * 2)


if __name__ == "__main__":
    unittest.main()

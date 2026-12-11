"""R2-Wave 2B 单元测试：多模态识图、流式停一下与思维链、零闪烁落盘、增量渲染与右键/放大预览、快捷胶囊、设置页增强与新轻指令执行。"""
from datetime import datetime
import hashlib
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
    from PySide6.QtCore import QEvent, QMimeData, QPoint, Qt, QUrl
    from PySide6.QtGui import QColor, QImage, QMovie
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QScrollArea
    import chat_panel
    from chat_stickers import CACHE, StickerPreviewDialog, sticker_html
    import desktop_connection
    from desktop_memory import DesktopMemory
    import main
    from settings_store import Store


def _two_frame_gif() -> bytes:
    header = "47494638396101000100800000ff00000000ff21ff0b4e45545343415045322e300301000000"
    frame = "21f90400050000002c0000000001000100000202"
    return bytes.fromhex(header + frame + "440100" + frame + "4c01003b")


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class R2Wave2UxAndVisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-r2w2b-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 15, 30))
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
        ):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    # ---- 1. 多模态截图/拖图输入与发送透传 ----

    def test_vision_image_paste_drop_scale_limit_remove_and_send_passthrough(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()

        # 1) 粘贴超大剪贴板截图 -> 自动等比缩放到 1280 内并编码为 JPEG Data URL
        big_img = QImage(2560, 1440, QImage.Format_ARGB32)
        big_img.fill(QColor(80, 180, 160, 200))
        mime_img = QMimeData()
        mime_img.setImageData(big_img)
        self.assertTrue(p.input.canInsertFromMimeData(mime_img))
        p.input.insertFromMimeData(mime_img)
        self.assertEqual(len(p.pending_images()), 1)
        first_img = p.pending_images()[0]
        self.assertIsInstance(first_img, dict)
        self.assertEqual(first_img["mime"], "image/jpeg")
        self.assertTrue(first_img["data_b64"])
        self.assertFalse(p.image_strip.isHidden())
        # 与 R2-Wave 2A desktop_connection._sanitize_vision_images 载荷格式 100% 对齐
        sanitizer = getattr(desktop_connection, "_sanitize_vision_images", None)
        if callable(sanitizer):
            self.assertEqual(len(sanitizer(p.pending_images())), 1)
        encoded = chat_panel.encode_qimage_to_data_url(big_img)
        self.assertIsNotNone(encoded)
        self.assertLessEqual(encoded[1].width(), 1280)
        self.assertLessEqual(encoded[1].height(), 1280)

        # 2) 拖入本地图片文件（最多 3 张，第 4 张被柔和拦截）
        img_paths = []
        for idx in range(3):
            fp = Path(self.temp) / f"sample_{idx}.png"
            im = QImage(320, 240, QImage.Format_RGB32)
            im.fill(QColor(40 * idx + 30, 140, 120))
            self.assertTrue(im.save(str(fp)))
            img_paths.append(fp)

        mime_files = QMimeData()
        mime_files.setUrls([QUrl.fromLocalFile(str(fp)) for fp in img_paths])
        self.assertTrue(p.input.canInsertFromMimeData(mime_files))
        p.input.insertFromMimeData(mime_files)
        self.assertEqual(len(p.pending_images()), 3)
        self.assertIn("最多可附带 3 张", p.chat_hint.text())

        # 3) 移除其中 1 张后剩 2 张
        p.remove_pending_image(1)
        self.assertEqual(len(p.pending_images()), 2)

        # 4) 仅发图片（不填文字）时自动补温柔提示并透传 images，发完清空预览条
        captured = {}

        def fake_bridge_send(kind, text="", context=None, *, archive_quote=None, images=None):
            captured["kind"] = kind
            captured["text"] = text
            captured["images"] = images
            return True

        with patch.object(c.bridge, "send", side_effect=fake_bridge_send):
            p.input.clear()
            p.send()

        self.assertEqual(captured["kind"], "chat")
        self.assertEqual(captured["text"], "看看这张图")
        self.assertEqual(len(captured["images"]), 2)
        self.assertEqual(p.pending_images(), [])
        self.assertTrue(p.image_strip.isHidden())
        self.assertIn("[附带 2 张图片]", p.transcript.toPlainText())

    # ---- 2. 停止生成、思考态预览、可折叠思维链与零闪烁落盘 ----

    def test_stop_generation_thinking_preview_collapsible_cot_and_zero_flicker(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()

        # 1) busy(True) 进入生成态显示「停一下」，点击触发 cancel_chat()
        with patch.object(c.bridge, "pending", {"id": 5, "kind": "chat"}):
            c.bridge.sequence = 5
            p.busy(True)
            self.assertFalse(p.send_button.isEnabled())
            self.assertTrue(p.stop_button.isVisible())
            self.assertTrue(p.stop_button.isEnabled())
            self.assertEqual(p.stop_button.text(), "停一下")
            with patch.object(c, "cancel_chat", wraps=c.cancel_chat) as cancel_spy:
                p.stop_button.click()
                cancel_spy.assert_called_once()

        self.assertFalse(c.bridge.busy)
        self.assertTrue(p.send_button.isEnabled())
        self.assertEqual(p.send_button.text(), "发送")
        self.assertFalse(p.stop_button.isVisible())

        # 2) 思考态流式增量温和显示字数，不倾倒思维链正文
        c.bridge.stream_delta.emit({
            "type": "stream_delta",
            "id": 9,
            "kind": "chat",
            "delta": "",
            "text": "",
            "phase": "thinking",
            "thinking_chars": 88,
        })
        self.assertFalse(p.stream_preview_card.isHidden())
        self.assertIn("思考中", p.stream_preview_header.text())
        self.assertEqual(p.stream_preview_label.text(), "Miku 正在认真想…（已思考 88 字）")
        self.assertFalse(p.has_active_stream_preview())

        # 3) 进入正文阶段 -> 实时打字机预览；随后收到两段式最终回复 -> 一次性平滑落盘（零闪烁、不重复落盘），且支持折叠思维链
        c.bridge.stream_delta.emit({
            "type": "stream_delta",
            "id": 9,
            "kind": "chat",
            "delta": "第一句",
            "text": "第一句\n第二句",
            "phase": "answer",
            "thinking_chars": 88,
        })
        self.assertTrue(p.has_active_stream_preview())
        self.assertEqual(p.stream_preview_label.text(), "第一句\n第二句")

        c.reply({
            "kind": "chat",
            "id": 9,
            "ok": True,
            "text": "第一句\n第二句",
            "thinking": "这是内部推理步骤，默认折叠不打扰正文。",
            "parts": [
                {"type": "text", "text": "第一句"},
                {"type": "text", "text": "第二句", "delay_ms": 20},
            ],
        })
        # 首帧即完成落盘并收起流式预览，且桌面气泡仍保持分句节奏
        self.assertTrue(p.stream_preview_card.isHidden())
        self.assertEqual(len(c.store.records), 1)
        self.assertEqual(c.store.records[0]["text"], "第一句\n第二句")
        self.assertEqual(c.pet.bubble.label.text(), "第一句")
        QTest.qWait(60)
        # 第二句播完桌面气泡后，聊天记录仍仅 1 条（无重复写入）
        self.assertEqual(len(c.store.records), 1)
        self.assertEqual(c.pet.bubble.label.text(), "第二句")

        # 默认折叠思维链，仅展示柔和摘要；点击后展开全文，再次点击收起
        plain_collapsed = p.transcript.toPlainText()
        self.assertIn("已整理思路", plain_collapsed)
        self.assertNotIn("这是内部推理步骤", plain_collapsed)
        p.transcript.anchorClicked.emit(QUrl("miku-thinking:0"))
        plain_expanded = p.transcript.toPlainText()
        self.assertIn("收起思考过程", plain_expanded)
        self.assertIn("这是内部推理步骤", plain_expanded)
        p.transcript.anchorClicked.emit(QUrl("miku-thinking:0"))
        self.assertNotIn("这是内部推理步骤", p.transcript.toPlainText())

    # ---- 3. 增量追加 HTML + 右键菜单 + 表情包放大预览 ----

    def test_sticker_browser_incremental_append_context_menu_and_enlarged_preview(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()

        # 准备一张本地缓存 GIF 表情包
        gif_bytes = _two_frame_gif()
        gif_name = hashlib.sha256(gif_bytes).hexdigest() + ".gif"
        cache_dir = c.store.root / CACHE
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / gif_name).write_bytes(gif_bytes)

        c.store.append("user", "Miku 今天开心吗？")
        c.store.append("assistant", "[表情] 小跳", sticker=gif_name)
        p.redraw()
        self.assertIn(gif_name, p.transcript._movies)
        existing_movie = p.transcript._movies[gif_name]
        blocks_before = p.transcript.document().blockCount()

        # 新增第三条消息 -> 走增量 append_message_html，不重建旧 QMovie 实例
        c.store.append("assistant", "超开心呀，刚刚还在听歌呢♪")
        with patch.object(p.transcript, "append_message_html", wraps=p.transcript.append_message_html) as append_spy, \
                patch.object(p.transcript, "set_messages", wraps=p.transcript.set_messages) as full_spy:
            p.redraw()
            append_spy.assert_called_once()
            full_spy.assert_not_called()
        self.assertIs(p.transcript._movies[gif_name], existing_movie)
        self.assertEqual(p.transcript.document().blockCount(), blocks_before + 2)
        self.assertIn("超开心呀", p.transcript.toPlainText())

        # 右键菜单：包含复制、引用、重生成、放大预览；触发引用直接填充 quote_card
        target_block = p.transcript.document().findBlockByNumber(4)
        cursor = p.transcript.textCursor()
        cursor.setPosition(target_block.position())
        rect = p.transcript.cursorRect(cursor)
        menu = p.transcript.build_context_menu(rect.center())
        labels = [act.text() for act in menu.actions()]
        self.assertIn("复制消息文本", labels)
        self.assertIn("引用这条接着聊", labels)
        self.assertIn("重新生成最后一条回复", labels)

        quote_act = next(act for act in menu.actions() if act.text() == "引用这条接着聊")
        quote_act.trigger()
        self.assertIsNotNone(p.quote_card.quote)
        self.assertFalse(p.quote_card.isHidden())

        # 点击表情包链接弹出大图预览框（支持 QMovie 动图）
        self.assertIn(f"href='miku-sticker:{gif_name}'", sticker_html({"sticker": gif_name}))
        p.transcript.anchorClicked.emit(QUrl(f"miku-sticker:{gif_name}"))
        dlg = p.transcript._preview_dialog
        self.assertIsInstance(dlg, StickerPreviewDialog)
        self.assertTrue(dlg.isVisible())
        self.assertIsNotNone(dlg._movie)
        self.assertEqual(dlg._movie.state(), QMovie.Running)
        dlg.close()

    # ---- 4. 快捷场景胶囊（今日小结 + 一键记手账 / 换一句 / 离线去配置 AI）----

    def test_quick_capsules_summary_regenerate_and_goto_ai_settings(self):
        c, p = self.c, self.c.panel
        p.show()
        self.app.processEvents()

        # 写入一轮今日专注与一次花笺，然后点击「📋 今日小结」
        mem = DesktopMemory(c.store.root, "")
        mem.record_focus(c.local_now().date(), 25, "读论文")
        c.lot_store.draw_today(c.local_now(), weather="clear")
        c.store.append("user", "今天效率还不错")
        p.redraw()

        p.quick_summary_button.click()
        self.assertIn("25 分钟", c.store.records[-1]["text"])
        self.assertIn("今日花笺", c.store.records[-1]["text"])
        self.assertTrue(p.summary_journal_button.isVisible())

        # 一键记入手账
        p.summary_journal_button.click()
        self.assertFalse(p.summary_journal_button.isVisible())
        _, rows, _ = mem.page("今日小结", 0, 10)
        self.assertTrue(rows)

        # 「🔄 换一句」复用最后一条用户消息且不重复落盘
        count_before = len(c.store.records)
        with patch.object(c.bridge, "send", return_value=True) as send_mock:
            p.quick_regen_button.click()
            send_mock.assert_called_once()
            self.assertEqual(send_mock.call_args.args[:2], ("chat", "今天效率还不错"))
        self.assertEqual(len(c.store.records), count_before)

        # 离线/报错时显示「去配置 AI」，一键直达设置页 AI Tab
        c.reply({"kind": "chat", "id": 99, "ok": False, "error": "暂未配置 API Key"})
        self.assertTrue(p.goto_ai_settings_button.isVisible())
        p.goto_ai_settings_button.click()
        self.assertEqual(p.tabs.currentIndex(), 1)
        self.assertEqual(p.settings_tabs.currentIndex(), 1)

        # 连接测试返回 Miku 真实问候句时柔和展示在状态栏与气泡并隐藏引导按钮
        c.reply({"kind": "probe", "id": 100, "ok": True, "model": "deepseek-chat", "text": "早安呀，Master♪"})
        self.assertIn("deepseek-chat", p.status.text())
        self.assertIn("早安呀，Master♪", p.status.text())
        self.assertEqual(c.pet.bubble.label.text(), "早安呀，Master♪")
        self.assertFalse(p.goto_ai_settings_button.isVisible())

    # ---- 5. 设置页 AI 增强（4 人设 Chip / 拉取模型列表 / 尺寸实时预览 / 非阻塞未保存脏态）----

    def test_settings_persona_chips_fetch_models_live_size_and_unsaved_banner(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.settings_tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # 初始无未保存脏态
        self.assertFalse(p.has_unsaved_settings())
        self.assertEqual(p.save_button.text(), "保存设置")
        self.assertTrue(p.unsaved_banner.isHidden())

        # 1) 4 个一键人设 Chip 均可用并触发未保存脏态
        self.assertEqual(
            [btn.text() for btn in p.persona_preset_buttons.values()],
            ["温柔日常", "元气歌姬", "自习学伴", "古风小笺"],
        )
        p.persona_preset_buttons["study"].click()
        self.assertIn("自习学伴", p.api_system_prompt.text())
        self.assertTrue(p.has_unsaved_settings())
        self.assertEqual(p.save_button.text(), "保存设置 •")
        self.assertFalse(p.unsaved_banner.isHidden())

        # 2) 一键拉取模型列表 -> 弹出非阻塞菜单，点击填入 api_model
        p.api_base_url.setText("https://api.deepseek.com/v1")
        p.api_key.setText("sk-demo-key")
        with patch.object(
            desktop_connection,
            "fetch_available_models",
            return_value=(True, ["deepseek-chat", "deepseek-reasoner"], "ok"),
            create=True,
        ):
            p.fetch_models_button.click()
            for _ in range(50):
                self.app.processEvents()
                if p._models_menu is not None and p._models_menu.actions():
                    break
                QTest.qWait(10)
        self.assertIsNotNone(p._models_menu)
        model_names = [a.text() for a in p._models_menu.actions()]
        self.assertEqual(model_names, ["deepseek-chat", "deepseek-reasoner"])
        p._models_menu.actions()[1].trigger()
        p._models_menu.close()
        self.assertEqual(p.api_model.text(), "deepseek-reasoner")

        # 3) 尺寸滑块拖动即时预览桌宠尺寸，点击「还原」恢复滑块与桌宠尺寸并清除脏态
        orig_size = c.store.settings["size"]
        p.size.setValue(360)
        self.assertEqual(c.pet.width(), 360)
        self.assertTrue(p.has_unsaved_settings())
        p.banner_revert_button.click()
        self.assertFalse(p.has_unsaved_settings())
        self.assertTrue(p.unsaved_banner.isHidden())
        self.assertEqual(p.save_button.text(), "保存设置")
        self.assertEqual(p.size.value(), orig_size)
        self.assertEqual(c.pet.width(), orig_size)

        # 4) 拖动尺寸后未保存直接隐藏面板 -> 桌宠尺寸回退到已保存值（绝不卡在未保存尺寸）
        p.size.setValue(380)
        self.assertEqual(c.pet.width(), 380)
        p.hide()
        self.assertEqual(c.pet.width(), orig_size)

        # 5) 通过顶部条「立即保存」可持久保存并清脏态
        p.show()
        p.size.setValue(320)
        p.banner_save_button.click()
        self.assertFalse(p.has_unsaved_settings())
        self.assertEqual(c.store.settings["size"], 320)
        self.assertEqual(Store(c.store.root).settings["size"], 320)
        self.assertEqual(c.pet.width(), 320)

    # ---- 6. 4 个新 chat_actions 端到端执行 ----

    def test_four_new_chat_actions_execute_end_to_end(self):
        c = self.c

        # 1) change_skin
        self.assertTrue(c.execute_chat_action({"type": "change_skin", "skin": "kimono"}))
        self.assertEqual(c.store.settings["skin"], "kimono")
        self.assertEqual(c.panel.skin_choice.currentData(), "kimono")

        # 2) play_ambient
        self.assertTrue(c.execute_chat_action({"type": "play_ambient", "mode": "rain"}))
        self.assertEqual(c.store.settings["focus_ambient"], "rain")
        self.assertEqual(c.panel.focus_ambient.currentData(), "rain")

        # 3) draw_lot
        self.assertTrue(c.execute_chat_action({"type": "draw_lot"}))
        self.assertIsNotNone(c.daily_lot_dialog)
        self.assertTrue(c.daily_lot_dialog.isVisible())

        # 4) journal_add（并通过确认卡片点击端到端验证）
        note = "今天和 Miku 一起把 R2-Wave 2B 全链路打磨完成了♪"
        if c.panel.show_action_proposal({"type": "journal_add", "text": note}):
            c.panel.action_card.confirm_button.click()
        else:
            self.assertTrue(c.execute_chat_action({"type": "journal_add", "text": note}))
        mem = DesktopMemory(c.store.root, "")
        _, rows, _ = mem.page("R2-Wave 2B", 0, 10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], note)

    # ---- 7. 几何零溢出复核（Tab 1 水平零溢出 + Tab 2 垂直零溢出 + 聊天区胶囊零溢出）----

    def test_geometry_zero_overflow_after_wave2b_enhancements(self):
        p = self.c.panel
        p.show()

        # 聊天页在最小宽 450x580 下 4 个快捷胶囊全部落在可视宽内且 transcript >= 180px
        p.tabs.setCurrentIndex(0)
        p.resize(450, 580)
        self.app.processEvents()
        self.assertGreaterEqual(p.transcript.height(), 180)
        for chip in p.quick_capsule_buttons:
            right_x = chip.mapTo(p, QPoint(chip.width() - 1, 0)).x()
            self.assertLess(right_x, p.width(), msg=f"快捷胶囊 {chip.text()} 溢出面板宽度")

        # 设置页全部 4 个 Tab 在 490x690 与 450x580 均零水平溢出；Tab 1 新控件 100% 在视口内
        p.tabs.setCurrentIndex(1)
        for width, height in ((490, 690), (450, 580)):
            with self.subTest(size=(width, height)):
                p.resize(width, height)
                self.app.processEvents()
                for idx in range(p.settings_tabs.count()):
                    p.settings_tabs.setCurrentIndex(idx)
                    self.app.processEvents()
                    scroll = p.settings_tabs.widget(idx)
                    self.assertIsInstance(scroll, QScrollArea)
                    self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

                p.settings_tabs.setCurrentIndex(1)
                self.app.processEvents()
                ai_scroll = p.settings_tabs.widget(1)
                vp_w = ai_scroll.viewport().width()
                for name, widget in (
                    ("fetch_models_button", p.fetch_models_button),
                    ("persona_gentle", p.persona_preset_buttons["gentle"]),
                    ("persona_classical", p.persona_preset_buttons["classical"]),
                ):
                    right_x = widget.mapTo(ai_scroll.viewport(), QPoint(widget.width() - 1, 0)).x()
                    self.assertLess(right_x, vp_w, msg=f"尺寸 {(width, height)} 下 {name} 溢出视口")

        # 默认尺寸 490x690 下 Tab 2 零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(p.settings_tabs.widget(2).verticalScrollBar().maximum(), 0)


if __name__ == "__main__":
    unittest.main()

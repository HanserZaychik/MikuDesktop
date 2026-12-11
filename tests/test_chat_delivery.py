"""Exercise actual desktop reply widgets, timers, message storage and local GIF frames."""
from datetime import datetime
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QUrl
from PySide6.QtGui import QColor, QImage, QMovie, QTextDocument
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

import main
from chat_stickers import CACHE
from qq_player_fixture import install_qq_fixtures


def two_frame_gif():
    header = "47494638396101000100800000ff00000000ff21ff0b4e45545343415045322e300301000000"
    frame = "21f90400050000002c0000000001000100000202"
    return bytes.fromhex(header + frame + "440100" + frame + "4c01003b")


class ReplyDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        install_qq_fixtures(self, main)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = SimpleNamespace(data_dir=root / "desktop", offline=True, show_panel=False, smoke_test=True)
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 12))
        self.addCleanup(self.close)
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.c.store.settings["bot_root"] = str(root / "bot")
        self.pack = root / "bot" / "表情包"
        self.pack.mkdir(parents=True)
        self.receipt = self.enterContext(patch.object(self.c.bridge, "presented"))

    def close(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def turn(self, parts, gesture=None):
        self.c.reply({"kind": "chat", "id": 70, "ok": True, "text": "合并的文本", "parts": parts,
                      "gesture": gesture})

    def test_interrupt_skips_the_unsent_part_and_voice(self):
        c = self.c
        c.store.settings["voice"] = True
        self.turn([{"type": "text", "text": "我听着呢。"},
                   {"type": "text", "text": "第二句", "delay_ms": 65}], "nod")
        self.assertEqual(c.pet.pending_action, "nod")
        self.assertEqual(c.pet.state, "idle")
        self.assertEqual(c.pet.talk_until, 0)
        self.assertEqual([r["text"] for r in c.store.records], ["我听着呢。"])
        self.assertTrue(c.panel.send_button.isEnabled())
        with patch.object(c, "request_voice") as voice:
            c.panel.input.setText("等一下")
            c.panel.send()
            QTest.qWait(120)
            voice.assert_not_called()
        self.assertEqual([r["text"] for r in c.store.records], ["我听着呢。", "等一下"])
        self.receipt.assert_called_once_with(70, 0)

    def test_gif_frames_in_chat_and_overhead_then_resume_text(self):
        c = self.c
        path = self.pack / "小跳.gif"
        path.write_bytes(two_frame_gif())
        c.open_chat()
        self.turn([{"type": "text", "text": "太好啦！"},
                   {"type": "sticker", "path": str(path), "label": "小跳", "delay_ms": 5},
                   {"type": "text", "text": "再说一点～", "delay_ms": 600}], "hop")
        self.assertEqual(c.pet.pending_action, "hop")
        for _ in range(25):
            if len(c.store.records) >= 2:
                break
            QTest.qWait(15)
        record = c.store.records[-1]
        self.assertIn("小跳", record["text"])
        self.assertEqual((c.store.root / CACHE / record["sticker"]).read_bytes(), two_frame_gif())
        path.unlink()  # Archived art survives a source pack replacement.
        view = c.panel.transcript
        movie = view._movies[record["sticker"]]
        self.assertEqual(movie.state(), QMovie.Running)
        self.assertEqual(c.pet.bubble.label.movie().state(), QMovie.Running)
        self.assertTrue(QSignalSpy(movie.frameChanged).wait(250))
        image = view.document().resource(QTextDocument.ImageResource, QUrl("miku-sticker:" + record["sticker"]))
        self.assertFalse(image.isNull())
        self.assertEqual(image.pixelColor(0, 0), movie.currentImage().pixelColor(0, 0))
        c.panel.hide()
        self.assertEqual(movie.state(), QMovie.Paused)
        for _ in range(60):
            if len(c.store.records) >= 3:
                break
            QTest.qWait(25)
        self.assertEqual([r["text"] for r in c.store.records], ["太好啦！", "[表情] 小跳", "再说一点～"])
        self.assertEqual(c.pet.bubble.label.text(), "再说一点～")
        self.assertIsNone(c.pet.bubble.movie)
        self.assertEqual([call.args for call in self.receipt.call_args_list], [(70, 0), (70, 1), (70, 2)])

    def test_static_sticker_and_missing_sticker_preserve_text_and_receipt_indexes(self):
        c = self.c
        c.open_chat()
        path = self.pack / "摸头.png"
        png = QImage(48, 32, QImage.Format_ARGB32)
        png.fill(QColor("pink"))
        self.assertTrue(png.save(str(path)))
        self.turn([{"type": "sticker", "path": str(path), "label": "摸摸头"},
                   {"type": "sticker", "path": str(path.parent.parent / "outside.png"), "delay_ms": 1},
                   {"type": "text", "text": "我在", "delay_ms": 1}])
        self.assertFalse(c.pet.bubble.label.pixmap().isNull())
        record = c.store.records[0]
        image = c.panel.transcript.document().resource(QTextDocument.ImageResource,
                                                       QUrl("miku-sticker:" + record["sticker"]))
        self.assertEqual(image.pixelColor(0, 0), QColor("pink"))
        QTest.qWait(90)
        self.assertEqual([r["text"] for r in c.store.records], ["[表情] 摸摸头", "我在"])
        self.assertEqual([call.args for call in self.receipt.call_args_list], [(70, 0), (70, 2)])

    def test_overhead_has_reading_time_with_panel_closed_or_on_settings(self):
        c = self.c
        parts = [{"type": "text", "text": "你可以慢慢读这一句话。" * 8},
                 {"type": "text", "text": "还有呢！", "delay_ms": 800}]
        self.turn(parts)
        self.assertEqual(c.delivery.timer.interval(), 4200)
        c.open_settings()
        self.turn(parts)
        self.assertEqual(c.delivery.timer.interval(), 4200)
        c.open_chat()
        self.turn(parts)
        self.assertEqual(c.delivery.timer.interval(), 800)

    def test_mode_change_discards_remaining_bubbles_even_after_return(self):
        c = self.c
        self.turn([{"type": "text", "text": "晚安～"}, {"type": "text", "text": "还在吗？", "delay_ms": 40}])
        with patch.object(c.pet, "prepare_activity"):
            c.set_mode("sleep")
            c.set_mode("normal")
        QTest.qWait(100)
        self.assertEqual([r["text"] for r in c.store.records], ["晚安～"])
        self.receipt.assert_called_once_with(70, 0)

    def test_mouth_follows_actual_voice_start_and_interruption(self):
        c = self.c
        c.store.settings["voice"] = True
        c.player = Mock()
        c.player.duration_seconds.return_value = 4.5
        self.turn([{"type": "text", "text": "谢谢你呀。"}], "bow")
        self.assertEqual((c.pet.talk_until, c.voice_until), (0, 0))
        with patch.object(main.time, "monotonic", return_value=50):
            c.reply({"kind": "voice", "ok": True, "audio_path": "example.mp3"})
        self.assertEqual(c.voice_until, 54.5)
        c.stop_voice()
        self.assertEqual(c.voice_until, 0)

    def test_prefetched_audio_starts_with_its_own_bubble_without_overlap(self):
        c = self.c
        c.store.settings["voice"] = True
        c.open_chat()
        c.player = Mock()
        c.player.duration_seconds.return_value = .16
        c.reply({"kind":"chat", "id":80, "ok":True, "text":"一。二。", "voice_parts":[0,1],
                 "parts":[{"type":"text","text":"一。"},{"type":"text","text":"二。","delay_ms":4}]})
        self.assertFalse(c.store.records)
        c.bridge.voice_part.emit({"kind":"voice_part","id":80,"index":0,"ok":True,"audio_path":"1.mp3"})
        self.assertEqual([r["text"] for r in c.store.records], ["一。"])
        self.assertEqual(c.pet.bubble.label.text(), "一。")
        self.assertEqual(c.pet.talk_until, 0)
        self.assertGreater(c.voice_until, 0)
        c.bridge.voice_part.emit({"kind":"voice_part","id":80,"index":1,"ok":True,"audio_path":"2.mp3"})
        QTest.qWait(45)
        self.assertEqual(c.player.play.call_count, 1)
        for _ in range(30):
            if c.pet.bubble.label.text() == "二。":
                break
            QTest.qWait(15)
        self.assertEqual(c.pet.bubble.label.text(), "二。")
        self.assertEqual([v.args[0] for v in c.player.play.call_args_list], ["1.mp3", "2.mp3"])

    def test_voice_timeout_keeps_text_and_ignores_late_audio(self):
        c = self.c
        c.store.settings["voice"] = True
        c.delivery.VOICE_WAIT_MS = 20
        with patch.object(c.bridge, "cancel_voice") as cancel, patch.object(c, "play_voice") as play:
            c.reply({"kind":"chat","id":81,"ok":True,"text":"听得到吗？","voice_parts":[0]})
            self.assertFalse(c.store.records)
            for _ in range(30):
                if c.store.records:
                    break
                QTest.qWait(15)
            self.assertEqual([r["text"] for r in c.store.records], ["听得到吗？"])
            cancel.assert_called_once_with(81)
            c.bridge.voice_part.emit({"kind":"voice_part","id":81,"index":0,"ok":True,"audio_path":"late.mp3"})
            play.assert_not_called()

    def test_voice_failure_does_not_drop_an_already_prepared_earlier_bubble(self):
        c = self.c
        c.store.settings["voice"] = True
        c.open_chat()
        c.reply({"kind":"chat", "id":84, "ok":True,"text":"两句","voice_parts":[0,1],
                 "parts":[{"type":"text","text":"一"},{"type":"text","text":"二","delay_ms":5}]})
        with patch.object(c, "play_voice", return_value=.04) as play:
            c.bridge.voice_part.emit({"kind":"voice_part","id":84,"index":0,"ok":True,"audio_path":"ok.mp3"})
            c.bridge.voice_part.emit({"kind":"voice_part","id":84,"index":1,"ok":False})
            for _ in range(30):
                if len(c.store.records) >= 2:
                    break
                QTest.qWait(15)
            play.assert_called_once_with("ok.mp3")
            self.assertEqual([r["text"] for r in c.store.records], ["一", "二"])

    def test_mute_or_singing_during_model_generation_disarms_only_that_turn(self):
        c = self.c
        c.store.settings["voice"] = True
        with patch.object(c.bridge, "_voice_control") as control, patch.object(c, "play_voice") as play:
            for ident, reason in ((101, "sing"), (102, "mute"), (103, "zero volume")):
                with self.subTest(reason=reason):
                    c.bridge.pending = {"id": ident, "kind": "chat", "prefetch_voice": True}
                    if reason == "sing":
                        with patch.object(c.pet, "prepare_activity"):
                            c.apply_qq_action("follow_sing")
                            c.set_mode("normal")
                    elif reason == "mute":
                        c.store.settings["voice"] = False
                        c.stop_voice()
                        c.store.settings["voice"] = True
                    else:
                        c.panel.bot_path.setText(c.store.settings["bot_root"])
                        c.panel.voice.setChecked(True)
                        c.panel.volume.setValue(0)
                        c.panel.save()
                        self.assertFalse(c.voice_allowed())
                        c.panel.volume.setValue(45)
                        c.panel.save()
                    control.assert_called_once_with("cancel_voice", ident)
                    self.assertTrue(c.bridge.busy)
                    self.assertNotIn("prefetch_voice", c.bridge.pending)
                    c.bridge.complete({"kind":"chat","id":ident,"ok":True,"text":reason,"voice_parts":[0]})
                    self.assertEqual(c.store.records[-1]["text"], reason)
                    self.assertFalse(c.delivery.voice_timer.isActive())
                    control.assert_called_once_with("cancel_voice", ident)
                    play.assert_not_called()
                    control.reset_mock()

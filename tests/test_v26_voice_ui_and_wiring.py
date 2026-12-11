"""v2.6 语音系统端到端集成测试：真实音频资产校验、全场景互动/聊天串联、解耦与本机模型卸载闭环。"""
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QMessageBox
    import main
    import sing_audio
    import voice_engine
    from settings_store import Store


class FakeVoicePlayer:
    """模拟 Windows MCI 播放器，记录播放轨迹与新语音打断旧语音行为。"""

    def __init__(self):
        self.calls: list[tuple[str, int]] = []
        self.stopped = 0
        self.closed = False
        self.last_volume = 65

    def play(self, path, volume):
        self.calls.append((str(path), int(volume)))
        self.last_volume = int(volume)
        return True

    def duration_seconds(self):
        return 3.2

    def set_volume(self, volume):
        self.last_volume = int(volume)

    def stop(self):
        self.stopped += 1

    def close(self):
        self.closed = True


class VoiceAssetsIntegrityTests(unittest.TestCase):
    """校验真实打包的 45 句离线语音包与初音版 spring-hum.wav 帧精确对齐。"""

    def test_voice_pack_manifest_and_all_16_categories_present(self):
        pack_dir = Path(__file__).resolve().parent.parent / "assets" / "voice_pack"
        manifest = pack_dir / "manifest.json"
        self.assertTrue(manifest.is_file(), f"缺少语音包清单: {manifest}")

        data = json.loads(manifest.read_text(encoding="utf-8"))
        items = data.get("items") or []
        self.assertGreaterEqual(len(items), 35)
        self.assertLessEqual(len(items), 80)

        catalog = voice_engine.VoicePackCatalog(pack_dir)
        expected_categories = {
            "greeting_morning",
            "greeting_afternoon",
            "greeting_evening",
            "greeting_night",
            "headpat",
            "headpat_triple",
            "gift_candy",
            "gift_daifuku",
            "gift_leek",
            "pomodoro_focus_done",
            "pomodoro_break_done",
            "daily_lot_great",
            "daily_lot_normal",
            "music_switch",
            "break_reminder",
            "milestone",
        }
        self.assertTrue(expected_categories.issubset(set(catalog.categories())))

        for item in items:
            mp3_path = pack_dir / item["file"]
            self.assertTrue(mp3_path.is_file(), f"缺失音频文件: {mp3_path}")
            self.assertGreater(mp3_path.stat().st_size, 4096)

    def test_spring_hum_wav_exact_frame_alignment_for_sing_audio(self):
        wav_path = Path(__file__).resolve().parent.parent / "assets" / "spring-hum.wav"
        self.assertTrue(wav_path.is_file())
        with wave.open(str(wav_path), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 2)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 32000)
            self.assertEqual(wf.getnframes(), 590769)
            duration_s = wf.getnframes() / wf.getframerate()
            self.assertAlmostEqual(duration_s, sing_audio.LOOP_SECONDS, places=3)


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class V26VoiceWiringAndUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v26-wire-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.fake_player = FakeVoicePlayer()
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.now_dt = datetime(2026, 11, 20, 9, 30)
        self.c = main.Controller(self.app, args, local_now=lambda: self.now_dt)
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.c.player = self.fake_player
        self.c.store.settings["voice_pack_enabled"] = True
        self.c.store.settings["tts_mode"] = "off"
        self.c.store.settings["volume"] = 70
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

    def _reset_cooldowns(self):
        self.c.voice_manager._last_global_play_at = -1e9
        self.c.voice_manager._last_category_play_at.clear()

    def test_high_frequency_events_play_offline_pack_without_realtime_tts(self):
        c = self.c
        c.store.settings["tts_mode"] = "off"
        c.panel.hide()

        # 1) 早间开机问候 -> greeting_morning
        c.greeting()
        self.assertEqual(len(self.fake_player.calls), 1)
        self.assertIn("greeting_morning", Path(self.fake_player.calls[-1][0]).name)
        self.assertEqual(self.fake_player.calls[-1][1], 70)

        # 2) 陪伴里程碑（7 天） -> milestone
        self._reset_cooldowns()
        c.store.companion_state = {"celebrated_milestones": []}
        with patch.object(c.shell, "startup_context", return_value={"companion_days": 7}):
            c.greeting()
        self.assertIn("milestone", Path(self.fake_player.calls[-1][0]).name)

        # 3) 投喂草莓糖 / 抹茶大福 / 小葱玩偶
        for kind in ("gift_candy", "gift_daifuku", "gift_leek"):
            self._reset_cooldowns()
            c.pet.comfort.kind = None
            self.assertTrue(c.shell.give_ordinary_gift(kind))
            self.assertIn(kind, Path(self.fake_player.calls[-1][0]).name)
        c.pet.comfort.kind = None

        # 4) 每日花笺：上上签 & 普通签
        self._reset_cooldowns()
        c.on_daily_lot_drawn(
            {"lot": SimpleNamespace(flower="山茶", rank="上上签", language="春风得意", accent="#d88a96")}
        )
        self.assertIn("daily_lot_great", Path(self.fake_player.calls[-1][0]).name)

        self._reset_cooldowns()
        c.on_daily_lot_drawn(
            {"lot": SimpleNamespace(flower="铃兰", rank="中吉", language="平安顺遂", accent="#7ba99a")}
        )
        self.assertIn("daily_lot_normal", Path(self.fake_player.calls[-1][0]).name)

        # 5) 番茄钟专注结束（即便处于 focus 模式也可播报）与休息结束
        self._reset_cooldowns()
        c.pomodoro.start()
        c.focus_changed()
        c.focus_notice = "这轮专注结束了，起来活动一下吧。"
        c.show_focus_notice()
        self.assertIn("pomodoro_focus_done", Path(self.fake_player.calls[-1][0]).name)

        self._reset_cooldowns()
        c.focus_notice = "休息结束啦，准备好就开始下一轮。"
        c.show_focus_notice()
        self.assertIn("pomodoro_break_done", Path(self.fake_player.calls[-1][0]).name)
        c.pomodoro.stop()
        c.focus_changed()

        # 6) 唱歌模式切歌（allow_in_sing=True）
        self._reset_cooldowns()
        c.store.settings["active_mode"] = "sing"
        orig_mini = c.music.mini_player
        c.music.mini_player = SimpleNamespace(isVisible=lambda: True)
        try:
            with patch.object(c.music.controls, "request", return_value=True):
                c.music.on_mini_command("next")
        finally:
            c.music.mini_player = orig_mini
        self.assertIn("music_switch", Path(self.fake_player.calls[-1][0]).name)
        c.store.settings["active_mode"] = "normal"

        # 7) 连续点击摸头受冷却保护防刷屏；三连摸头高优先级可触发
        self._reset_cooldowns()
        self.assertTrue(c.play_voice_event("headpat"))
        before_count = len(self.fake_player.calls)
        self.assertFalse(c.play_voice_event("headpat"))
        self.assertEqual(len(self.fake_player.calls), before_count)
        self.assertTrue(c.play_voice_event("headpat_triple"))
        self.assertIn("headpat_triple", Path(self.fake_player.calls[-1][0]).name)

    def test_chat_reply_routes_to_realtime_tts_and_degrades_silently_on_error(self):
        c = self.c
        c.store.settings["voice_pack_enabled"] = False
        c.store.settings["tts_mode"] = "local"
        c.panel.status.setText("正常状态")

        # 1) 实时 TTS 失败（服务未启动/超时）时静默降级，不弹框、不覆盖错误到状态栏
        with patch.object(voice_engine, "synthesize_local_tts", side_effect=RuntimeError("连接被拒绝")), \
             patch.object(QMessageBox, "warning") as mock_warn, \
             patch.object(QMessageBox, "critical") as mock_crit:
            c.delivery.start({"id": 101, "kind": "chat", "ok": True, "text": "今天写代码辛苦啦，歇一会儿吧！"})
            # 等待后台线程跑完
            for _ in range(30):
                self.app.processEvents()
            mock_warn.assert_not_called()
            mock_crit.assert_not_called()
            self.assertEqual(len(self.fake_player.calls), 0)

        # 2) 实时 TTS 正常返回音频时，通过主线程信号自动播放，且离线语音包关闭也不受影响
        def _fake_synth(*_args, **_kwargs):
            return b"RIFF\x24\x00\x00\x00WAVEfmt ", ".wav"

        with patch.object(voice_engine, "synthesize_local_tts", side_effect=_fake_synth):
            c.delivery.start({"id": 102, "kind": "chat", "ok": True, "text": "欢迎回来，今晚想听什么歌呢？"})
            import time
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(self.fake_player.calls) == 0:
                self.app.processEvents()
                time.sleep(0.02)
            self.assertEqual(len(self.fake_player.calls), 1)
            self.assertTrue(self.fake_player.calls[0][0].endswith(".wav"))

    def test_mute_volume_zero_and_pause_block_playback(self):
        c = self.c
        c.store.settings["volume"] = 0
        self.assertFalse(c.play_voice_event("headpat"))
        self.assertEqual(len(self.fake_player.calls), 0)

        c.store.settings["volume"] = 60
        c.paused = True
        self.assertFalse(c.play_voice_event("headpat"))
        self.assertEqual(len(self.fake_player.calls), 0)

    def test_auto_height_labels_never_clip_multiline_text_in_settings(self):
        p = self.c.panel
        p.resize(490, 690)
        p.tabs.setCurrentIndex(1)
        p.show()

        # Tab 0：天气状态更新为两行真实文本，高度必须覆盖完整换行高度
        p.settings_tabs.setCurrentIndex(0)
        self.app.processEvents()
        p.weather_info.setText("溧水区 · 江苏省 · 阴天\n13.1 °C · 23:45")
        self.app.processEvents()
        needed_weather = p.weather_info.heightForWidth(max(80, p.weather_info.width()))
        self.assertGreaterEqual(p.weather_info.height(), needed_weather)

        # Tab 3：快捷键状态更新为两行真实文本，高度必须覆盖完整换行高度
        p.settings_tabs.setCurrentIndex(3)
        self.app.processEvents()
        p.hotkey_info.setText("聊天：Ctrl+Alt+M 已生效 · 穿透：Ctrl+Alt+P 已生效")
        self.app.processEvents()
        needed_hk = p.hotkey_info.heightForWidth(max(80, p.hotkey_info.width()))
        self.assertGreaterEqual(p.hotkey_info.height(), needed_hk)


if __name__ == "__main__":
    unittest.main()

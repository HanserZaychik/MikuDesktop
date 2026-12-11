"""v3.0 Wave 1B 单元测试：流式分句切分器、保序并发 TTS 流水线、Barge-in 打断、声波口型接线与冷启动门禁。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (ROOT, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app_bootstrap
from speech_pipeline import (
    SentenceStreamSplitter,
    StreamingTtsSession,
    has_real_method,
    sync_pet_audio_mouth,
)

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    import chat_delivery
    import main
    from motion import Pose
    from qq_player_fixture import install_qq_fixtures
    import voice_engine


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _pump_until(app, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


class SentenceStreamSplitterTests(unittest.TestCase):
    """验证流式分句器的首句抢跑、强句界切分、过滤清洗、短句合批与超长句断句。"""

    def test_first_sentence_early_split_for_low_ttfa(self):
        splitter = SentenceStreamSplitter()
        # 未到 18 字不抢跑
        self.assertEqual(splitter.feed("早安呀，今天窗外的阳光真"), [])
        self.assertEqual(splitter.feed("早安呀，今天窗外的阳光真的很温柔呢，"), [])
        # 累积 >= 18 可读字且已有逗号，立刻抢跑切出首句
        early = splitter.feed("早安呀，今天窗外的阳光真的很温柔呢，要不要一起")
        self.assertEqual(early, ["早安呀，今天窗外的阳光真的很温柔呢，"])
        # 后续补齐句末并冲刷尾句
        self.assertEqual(splitter.feed("早安呀，今天窗外的阳光真的很温柔呢，要不要一起去散步？"), [])
        self.assertEqual(splitter.flush(), ["要不要一起去散步？"])
        # 重复 flush 幂等
        self.assertEqual(splitter.flush(), [])

    def test_first_sentence_skips_digit_comma_and_tiny_prefix(self):
        splitter = SentenceStreamSplitter()
        # 仅有一个 1 字前缀逗号 + 数字千分位逗号时不得把 "嗯，" 拆成 1 字碎句
        self.assertEqual(splitter.feed("嗯，今天预算大概是1,200元左右而且我觉得"), [])
        # 出现有效逗号后立即抢跑
        out = splitter.feed("嗯，今天预算大概是1,200元左右而且我觉得，这个方案很稳妥")
        self.assertEqual(out, ["嗯，今天预算大概是1,200元左右而且我觉得，"])
        self.assertEqual(splitter.flush(), ["这个方案很稳妥"])

    def test_strong_boundaries_short_sentence_batching_and_music_note(self):
        splitter = SentenceStreamSplitter()
        # 首句遇到强标点 ♪ 立刻切出并剥离音符符号
        first = splitter.feed("今天也要元气满满哦♪")
        self.assertEqual(first, ["今天也要元气满满哦"])

        # 后续极短碎句（< 10 字）先合批，达标后一次性发出
        self.assertEqual(splitter.feed("今天也要元气满满哦♪嗯！"), [])
        self.assertEqual(splitter.feed("今天也要元气满满哦♪嗯！好呀！"), [])
        batched = splitter.feed("今天也要元气满满哦♪嗯！好呀！我们一起去公园散步吧！")
        self.assertEqual(batched, ["嗯！好呀！我们一起去公园散步吧！"])

        # 尾部短句留在 flush 冲刷
        self.assertEqual(splitter.feed("今天也要元气满满哦♪嗯！好呀！我们一起去公园散步吧！走咯！"), [])
        self.assertEqual(splitter.flush(), ["走咯！"])

    def test_overlong_sentence_wraps_on_comma_or_space(self):
        splitter = SentenceStreamSplitter()
        # 先发一句首句让后续句进入常规长句逻辑
        self.assertEqual(splitter.feed("第一句完成。"), ["第一句完成。"])

        long_cn = (
            "第一句完成。"
            "关于桌面陪伴系统的流式分句引擎设计其实非常讲究细节，"
            "我们既要在首句尽可能压低首音等待延迟让对话像真人一样自然，"
            "又要在长段解释的时候按逗号优雅断开避免一次合成过长导致显存压力飙升"
        )
        out = splitter.feed(long_cn)
        tail = splitter.flush()
        all_chunks = out + tail
        self.assertGreaterEqual(len(all_chunks), 2)
        for ch in all_chunks:
            self.assertLessEqual(len(ch), 75)
        self.assertTrue(all_chunks[0].endswith("，"))

        # 英文无标点超长句按空格优雅断句，不把单词截成两半
        splitter.reset()
        self.assertEqual(splitter.feed("Ready! "), ["Ready!"])
        words = " ".join(f"word{i:02d}" for i in range(25))
        eng_chunks = splitter.feed("Ready! " + words) + splitter.flush()
        self.assertGreaterEqual(len(eng_chunks), 2)
        for ch in eng_chunks:
            for tok in ch.split():
                self.assertTrue(tok.startswith("word") and len(tok) == 6, f"英文单词被错误截断: {tok!r}")

    def test_strips_code_blocks_urls_miku_tags_and_pure_symbols_during_streaming(self):
        splitter = SentenceStreamSplitter()
        # 纯符号与代码块均不发声
        self.assertEqual(splitter.feed("！？♪♫♬ *** ___"), [])
        self.assertEqual(splitter.flush(), [])

        splitter.reset()
        # 流式过程：代码块尚未闭合时绝不能泄漏代码正文；未闭合 <miku_*> 标签与 URL 同样绝不泄漏
        chunks = [
            "给你写个示例函数：\n``",
            "给你写个示例函数：\n```python\ndef secret():\n    print('DO NOT SPEAK!')\n",
            "给你写个示例函数：\n```python\ndef secret():\n    print('DO NOT SPEAK!')\n```\n",
            "给你写个示例函数：\n```python\ndef secret():\n    print('DO NOT SPEAK!')\n```\n参考文档可以看 https://example.com/docs/v3 ",
            "给你写个示例函数：\n```python\ndef secret():\n    print('DO NOT SPEAK!')\n```\n参考文档可以看 https://example.com/docs/v3 哦！<miku_act",
            "给你写个示例函数：\n```python\ndef secret():\n    print('DO NOT SPEAK!')\n```\n参考文档可以看 https://example.com/docs/v3 哦！<miku_action>{\"type\":\"nod\"}</miku_action>",
        ]
        emitted: list[str] = []
        for full in chunks:
            emitted.extend(splitter.feed(full))
        emitted.extend(splitter.flush(chunks[-1]))
        joined = " ".join(emitted)
        self.assertIn("给你写个示例函数", joined)
        self.assertIn("参考文档可以看", joined)
        self.assertNotIn("DO NOT SPEAK", joined)
        self.assertNotIn("secret", joined)
        self.assertNotIn("https://", joined)
        self.assertNotIn("example.com", joined)
        self.assertNotIn("miku_action", joined)
        self.assertNotIn("nod", joined)


class StreamingTtsSessionTests(unittest.TestCase):
    """验证保序交付、local=1 / api=2 并发上限与 Barge-in 瞬时打断。"""

    def test_out_of_order_completion_delivers_strictly_in_sequence_and_skips_failures(self):
        delivered: list[tuple[int, int, str, str]] = []
        gate_seq0 = threading.Event()
        seq1_done = threading.Event()
        all_done = threading.Event()

        def synth(text: str, ctx: dict) -> str | None:
            seq = ctx["seq"]
            if seq == 0:
                gate_seq0.wait(timeout=2.0)
                return "/tmp/s0.wav"
            if seq == 1:
                seq1_done.set()
                return "/tmp/s1.wav"
            if seq == 2:
                raise RuntimeError("transient synthesis failure")
            return f"/tmp/s{seq}.wav"

        def on_audio(turn_gen: int, seq: int, path: str, text: str):
            delivered.append((turn_gen, seq, path, text))
            if seq == 3:
                all_done.set()

        session = StreamingTtsSession(
            synthesize_fn=synth,
            on_sentence_audio=on_audio,
            local_max_workers=1,
            api_max_workers=2,
        )
        self.addCleanup(session.close)

        gen = session.start_turn("t1", mode="api")
        self.assertEqual(session.push_sentences(gen, ["第一句", "第二句", "失败句", "第四句"]), 4)
        # 第二句已完成，但第一句尚未放行 -> 严禁抢先交付第二句
        self.assertTrue(seq1_done.wait(timeout=2.0))
        time.sleep(0.05)
        self.assertEqual(delivered, [], "第 2 句先合成完时必须等待第 1 句就绪后保序交付")

        # 放行第 1 句 -> 依次保序交付 seq=0, seq=1，跳过失败的 seq=2，继续交付 seq=3
        gate_seq0.set()
        self.assertTrue(all_done.wait(timeout=3.0))
        self.assertEqual(
            [(seq, path) for _g, seq, path, _t in delivered],
            [(0, "/tmp/s0.wav"), (1, "/tmp/s1.wav"), (3, "/tmp/s3.wav")],
        )

    def test_concurrency_caps_local_1_and_api_2(self):
        # 1) local 模式：并发上限严格为 1（防本机 GPU 爆显存）
        cur_local = 0
        max_local = 0
        lock = threading.Lock()
        done_local = threading.Event()
        delivered_local: list[int] = []

        def synth_local(text: str, ctx: dict) -> str:
            nonlocal cur_local, max_local
            with lock:
                cur_local += 1
                max_local = max(max_local, cur_local)
            time.sleep(0.04)
            with lock:
                cur_local -= 1
            return f"/tmp/l_{ctx['seq']}.wav"

        def on_local(_g, seq, _p, _t):
            delivered_local.append(seq)
            if len(delivered_local) == 3:
                done_local.set()

        sess_local = StreamingTtsSession(synthesize_fn=synth_local, on_sentence_audio=on_local)
        self.addCleanup(sess_local.close)
        g_loc = sess_local.start_turn("loc1", mode="local")
        self.assertEqual(sess_local.max_workers_for_mode("local"), 1)
        sess_local.push_sentences(g_loc, ["一", "二", "三"])
        self.assertTrue(done_local.wait(timeout=3.0))
        self.assertEqual(max_local, 1, "local 模式并发上限必须严格为 1")
        self.assertEqual(delivered_local, [0, 1, 2])

        # 2) api 模式：并发上限严格为 2
        cur_api = 0
        max_api = 0
        both_in = threading.Event()
        done_api = threading.Event()
        delivered_api: list[int] = []

        def synth_api(text: str, ctx: dict) -> str:
            nonlocal cur_api, max_api
            with lock:
                cur_api += 1
                max_api = max(max_api, cur_api)
                if cur_api >= 2:
                    both_in.set()
            both_in.wait(timeout=0.5)
            time.sleep(0.03)
            with lock:
                cur_api -= 1
            return f"/tmp/a_{ctx['seq']}.wav"

        def on_api(_g, seq, _p, _t):
            delivered_api.append(seq)
            if len(delivered_api) == 4:
                done_api.set()

        sess_api = StreamingTtsSession(synthesize_fn=synth_api, on_sentence_audio=on_api)
        self.addCleanup(sess_api.close)
        g_api = sess_api.start_turn("api1", mode="api")
        self.assertEqual(sess_api.max_workers_for_mode("api"), 2)
        sess_api.push_sentences(g_api, ["一", "二", "三", "四"])
        self.assertTrue(done_api.wait(timeout=3.0))
        self.assertEqual(max_api, 2, "api 模式并发上限必须为 2")
        self.assertEqual(delivered_api, [0, 1, 2, 3])

    def test_interrupt_barge_in_cancels_queued_and_blocks_late_callbacks(self):
        started0 = threading.Event()
        release0 = threading.Event()
        synth_called: list[int] = []
        delivered: list[tuple[int, int]] = []
        interrupted_reasons: list[str] = []

        def synth(text: str, ctx: dict) -> str:
            seq = ctx["seq"]
            synth_called.append(seq)
            if seq == 0:
                started0.set()
                release0.wait(timeout=2.0)
            return f"/tmp/b_{seq}.wav"

        session = StreamingTtsSession(
            synthesize_fn=synth,
            on_sentence_audio=lambda g, seq, _p, _t: delivered.append((g, seq)),
            on_interrupt=lambda reason: interrupted_reasons.append(reason),
        )
        self.addCleanup(session.close)

        g1 = session.start_turn("turn1", mode="local")
        session.push_sentences(g1, ["第零句", "第一句", "第二句"])
        self.assertTrue(started0.wait(timeout=2.0))

        # 立刻 Barge-in 打断
        g_after = session.interrupt("user_barge_in")
        self.assertGreater(g_after, g1)
        self.assertEqual(interrupted_reasons, ["user_barge_in"])

        # 放行在途第 0 句：既不得回调，也不得继续合成已取消的第 1/2 句
        release0.set()
        time.sleep(0.1)
        self.assertEqual(delivered, [])
        self.assertEqual(synth_called, [0])

        # 向过期 turn_gen 投递句子也直接丢弃
        self.assertEqual(session.push_sentences(g1, ["过时句子"]), 0)


class _FakeStreamingPlayer:
    """实现 Wave 1A 契约的轻量播放器替身，验证 begin_stream / enqueue_file / stop / 口型同步。"""

    def __init__(self):
        self.gen_seq = 0
        self.begin_calls: list[int] = []
        self.enqueued: list[tuple[str, int, int | None]] = []
        self.stops = 0
        self.mouth_level: float | None = None
        self.playing = False

    def begin_stream(self, volume=65) -> int:
        self.gen_seq += 1
        self.begin_calls.append(int(volume))
        self.playing = True
        return self.gen_seq

    def enqueue_file(self, path, volume=65, *, gen=None, on_started=None, on_finished=None) -> bool:
        self.enqueued.append((str(path), int(volume), gen))
        self.playing = True
        return True

    def stop(self):
        self.stops += 1
        self.playing = False
        self.mouth_level = None

    def current_mouth_level(self) -> float | None:
        return self.mouth_level

    def is_playing(self) -> bool:
        return self.playing

    def close(self):
        self.stop()


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class EndToEndStreamingDeliveryBargeInAndMouthTests(unittest.TestCase):
    """验证 chat_delivery -> VoiceManager -> Controller -> Pet 全链路接线与门禁。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        install_qq_fixtures(self, main)
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="miku-v3w1b-", dir=Path(__file__).parent))
        args = SimpleNamespace(
            data_dir=Path(self.temp) / "desktop",
            offline=True,
            show_panel=False,
            smoke_test=True,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 7, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if w is not None:
                w.hide()
                w.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_stream_delta_skips_thinking_streams_answer_and_finish_flushes_tail_without_duplicate(self):
        c = self.c
        c.store.settings["tts_mode"] = "local"
        c.store.settings["volume"] = 72
        fake_player = _FakeStreamingPlayer()
        c.player = fake_player

        synth_texts: list[str] = []

        def _fake_local_tts(base_url, text, *, mood="default", speed=0.98, timeout=25.0):
            synth_texts.append(text)
            return b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32, ".wav"

        with patch.object(voice_engine, "synthesize_local_tts", side_effect=_fake_local_tts), \
             patch.object(c, "speak_chat_reply", wraps=c.speak_chat_reply) as spy_full_speak:
            # 1) thinking 阶段绝不触发 TTS
            chat_delivery.handle_stream_delta(c, {
                "id": 101,
                "kind": "chat",
                "delta": "",
                "text": "这是一段不应该被朗读的思维链！",
                "phase": "thinking",
                "thinking_chars": 15,
            })
            self.assertFalse(c.voice_manager.has_stream_turn(101))
            self.assertEqual(synth_texts, [])

            # 2) answer 阶段流式喂入：第一句立刻开播，尾句暂留在分句缓冲
            chat_delivery.handle_stream_delta(c, {
                "id": 101,
                "kind": "chat",
                "delta": "早安呀Master！",
                "text": "早安呀Master！",
                "phase": "answer",
            })
            self.assertTrue(c.voice_manager.has_stream_turn(101))
            self.assertTrue(_pump_until(self.app, lambda: len(fake_player.enqueued) == 1))

            chat_delivery.handle_stream_delta(c, {
                "id": 101,
                "kind": "chat",
                "delta": "今天一起加油",
                "text": "早安呀Master！今天一起加油",
                "phase": "answer",
            })

            # 3) 回复结束落盘：ReplyDelivery 只调用 finish_stream_speech 冲刷尾句，绝不重复 speak_chat_reply
            c.delivery.start(
                {"id": 101, "kind": "chat", "ok": True, "text": "早安呀Master！今天一起加油"},
                stream_preview_shown=True,
            )
            self.assertTrue(_pump_until(self.app, lambda: len(fake_player.enqueued) == 2))
            spy_full_speak.assert_not_called()

        self.assertEqual(synth_texts, ["早安呀Master！", "今天一起加油"])
        # 同一回合只调一次 begin_stream，两句复用同一个 stream gen 无缝连播
        self.assertEqual(fake_player.begin_calls, [72])
        self.assertEqual([g for _p, _v, g in fake_player.enqueued], [1, 1])

    def test_send_chat_and_cancel_chat_trigger_instant_barge_in(self):
        c = self.c
        c.store.settings["tts_mode"] = "local"
        c.store.settings["volume"] = 70
        fake_player = _FakeStreamingPlayer()
        c.player = fake_player

        synth_started = threading.Event()
        synth_release = threading.Event()

        def _slow_local_tts(base_url, text, *, mood="default", speed=0.98, timeout=25.0):
            synth_started.set()
            synth_release.wait(timeout=2.0)
            return b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32, ".wav"

        with patch.object(voice_engine, "synthesize_local_tts", side_effect=_slow_local_tts):
            chat_delivery.handle_stream_delta(c, {
                "id": 201,
                "kind": "chat",
                "delta": "第一句很长正在合成！",
                "text": "第一句很长正在合成！",
                "phase": "answer",
            })
            self.assertTrue(synth_started.wait(timeout=2.0))

            # 1) 发送新消息自动触发 Barge-in 打断
            with patch.object(c.bridge, "send"), \
                 patch.object(c, "interrupt_voice", wraps=c.interrupt_voice) as spy_interrupt:
                self.assertTrue(c.send_chat("打断一下，换个话题"))
                spy_interrupt.assert_called_once_with("user_barge_in")

            self.assertGreaterEqual(fake_player.stops, 1)
            synth_release.set()
            time.sleep(0.08)
            self.app.processEvents()
            # 被打断的旧句绝不能在迟到后被入队播放
            self.assertEqual(fake_player.enqueued, [])

        # 2) 点击「停一下」cancel_chat 同样立即触发 Barge-in
        prev_stops = fake_player.stops
        with patch.object(c, "interrupt_voice", wraps=c.interrupt_voice) as spy_interrupt:
            c.cancel_chat()
            spy_interrupt.assert_called_once_with("user_barge_in")
        self.assertGreater(fake_player.stops, prev_stops)

    def test_legacy_mock_player_graceful_fallback_and_real_audio_mouth_sync(self):
        c = self.c
        c.store.settings["volume"] = 65

        # 1) 裸 Mock 播放器：has_real_method 不误判为流式播放器，平滑回退 play_voice
        legacy_mock = Mock()
        legacy_mock.play.return_value = True
        legacy_mock.duration_seconds.return_value = 2.4
        self.assertFalse(has_real_method(legacy_mock, "enqueue_file"))
        self.assertFalse(has_real_method(legacy_mock, "current_mouth_level"))
        c.player = legacy_mock
        ok = c.enqueue_voice_stream("clip1.wav")
        self.assertTrue(ok)
        legacy_mock.play.assert_called_once()
        legacy_mock.current_mouth_level.assert_not_called()

        # 2) 支持 current_mouth_level() 的播放器驱动真实声波口型并动态维护 voice_until
        fake_player = _FakeStreamingPlayer()
        c.player = fake_player
        c.voice_until = 0.0
        fake_player.playing = True
        fake_player.mouth_level = 0.73

        c.pet.pose = Pose()
        sync_pet_audio_mouth(c.pet, 100.0)
        self.assertAlmostEqual(c.pet.pose.mouth_open, 0.73, places=3)
        self.assertIs(getattr(c.pet.pose, "mouth_from_audio", None), True)
        self.assertGreater(c.voice_until, 100.0)

        # 播放持续推进时 voice_until 保持活跃不提前截止
        fake_player.mouth_level = 0.42
        sync_pet_audio_mouth(c.pet, 105.0)
        self.assertAlmostEqual(c.pet.pose.mouth_open, 0.42, places=3)
        self.assertIs(getattr(c.pet.pose, "mouth_from_audio", None), True)
        self.assertGreater(c.voice_until, 105.0)

        # 播放结束后立即复位 mouth_from_audio=False 并清理 voice_until（不僵死张嘴）
        fake_player.mouth_level = None
        fake_player.playing = False
        sync_pet_audio_mouth(c.pet, 106.0)
        self.assertIs(getattr(c.pet.pose, "mouth_from_audio", None), False)
        self.assertEqual(c.voice_until, 0.0)

        # 通过 Pet.update_gestures 主循环也能端到端驱动声波口型
        fake_player.playing = True
        fake_player.mouth_level = 0.58
        c.pet.update_gestures(0.016, 110.0, (0.0, 0.0), 0.0, False)
        self.assertAlmostEqual(c.pet.pose.mouth_open, 0.58, places=3)
        self.assertIs(getattr(c.pet.pose, "mouth_from_audio", None), True)
        self.assertGreater(c.voice_until, 110.0)


class ArchitectureAndColdBootGatesTests(unittest.TestCase):
    """验证 main.py < 1505 行红线、LAZY_EXPORTS 预留项与 import main 冷启动速度/干净度。"""

    def test_lazy_exports_and_main_line_budget_and_cold_import(self):
        # 1) app_bootstrap.LAZY_EXPORTS 预留项齐全
        self.assertEqual(app_bootstrap.LAZY_EXPORTS.get("AsrManager"), ("asr_engine", "AsrManager"))
        self.assertEqual(
            app_bootstrap.LAZY_EXPORTS.get("WasapiLoopbackBeatMeter"),
            ("audio_beat_meter", "WasapiLoopbackBeatMeter"),
        )
        self.assertEqual(
            app_bootstrap.LAZY_EXPORTS.get("StreamingTtsSession"),
            ("speech_pipeline", "StreamingTtsSession"),
        )

        # 2) main.py 行数严格 < 1505 且顶层未新增非首帧导入
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        line_count = len(main_src.splitlines())
        self.assertLess(line_count, 1505, f"main.py 当前 {line_count} 行，超出 < 1505 严控红线")

        tree = ast.parse(main_src)
        top_mods = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        forbidden = {"speech_pipeline", "voice_engine", "asr_engine", "audio_beat_meter", "chat_delivery"}
        self.assertTrue(forbidden.isdisjoint(top_mods), f"main.py 顶层不应冷导入: {forbidden & top_mods}")

        # 3) 独立子进程实测 import main 冷启动 < 300ms 且未拉入流式/语音模块
        probe = (
            "import json, sys, time\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "ms = (time.perf_counter() - t0) * 1000.0\n"
            "loaded = [m for m in ('speech_pipeline', 'voice_engine', 'asr_engine', "
            "'audio_beat_meter', 'chat_delivery') if m in sys.modules]\n"
            "print(json.dumps({'ms': round(ms, 2), 'loaded': loaded}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["loaded"], [], f"冷导入 main 不应拉入非首帧模块: {payload['loaded']}")
        self.assertLess(payload["ms"], 300.0, f"冷导入 import main 耗时 {payload['ms']}ms 超出 300ms 门禁")


if __name__ == "__main__":
    unittest.main()

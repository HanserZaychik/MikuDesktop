"""v3.1 Wave 2B 单元测试：AI 情绪协议 <miku_emotion>、流式首块零泄露解析、离线情绪、交付路由与 TTS 音色/语速动态协商闭环。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (ROOT, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

import api_http_sse
import api_protocol
from api_protocol import (
    EMOTION_ALIASES,
    EMOTION_NAMES,
    EMOTION_PROMPT,
    _visible_stream_text,
    extract_emotion_tag,
    infer_emotion_fallback,
    normalize_emotion,
)
import bridge as local_bridge_mod
import chat_delivery
import desktop_connection
from offline_companion import OfflineCompanionEngine
from settings_store import Store
from speech_pipeline import SentenceStreamSplitter
import voice_engine
from voice_engine import (
    EMOTION_MOOD_PRIORITY,
    EMOTION_SPEED_FACTOR,
    VoiceManager,
    check_local_tts_health,
    extract_available_moods,
    infer_mood_for_text,
    resolve_local_tts_mood,
    resolve_tts_speed,
    synthesize_api_tts,
    synthesize_local_tts,
)


class _FakeHTTPResp:
    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/json"):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def read1(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def close(self) -> None:
        self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _pump_until(app: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _build_sse_char_stream(full_content: str, *, model: str = "miku-emo-test") -> bytes:
    """将完整回复拆成单字符 SSE 帧，极限测试跨 chunk 半截控制标签零泄露与首块解析。"""
    frames: list[bytes] = []
    for idx, ch in enumerate(full_content):
        obj: dict = {"choices": [{"delta": {"content": ch}}]}
        if idx == 0:
            obj["model"] = model
        frames.append(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
    frames.append(b"data: [DONE]\n\n")
    return b"".join(frames)


class EmotionProtocolAndStreamingTests(unittest.TestCase):
    """覆盖 8 态规范情绪、中英文别名、多格式标签提取、流式逐字零泄露、Bridge 门面与本地 bridge.py。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_canonical_emotions_aliases_and_tag_extraction(self):
        self.assertEqual(
            EMOTION_NAMES,
            frozenset({"neutral", "happy", "gentle", "shy", "curious", "surprised", "sulky", "sleepy"}),
        )
        # 验证 desktop_connection 门面重导出一致
        self.assertIs(desktop_connection.EMOTION_NAMES, EMOTION_NAMES)
        self.assertIs(desktop_connection.EMOTION_ALIASES, EMOTION_ALIASES)
        self.assertIs(desktop_connection.EMOTION_PROMPT, EMOTION_PROMPT)
        self.assertIs(desktop_connection.normalize_emotion, normalize_emotion)
        self.assertIs(desktop_connection.extract_emotion_tag, extract_emotion_tag)

        # 中英文别称归一化
        cases = {
            "happy": ("happy", "lively", "excited", "cheer", "proud", "joy", "开心", "雀跃", "高兴", "骄傲"),
            "gentle": ("gentle", "cozy", "warm", "soft", "comfort", "worry", "care", "温柔", "安慰", "关心", "担忧"),
            "shy": ("shy", "blush", "embarrassed", "害羞", "脸红", "有点害羞"),
            "curious": ("curious", "think", "wonder", "好奇", "思考", "疑惑"),
            "surprised": ("surprised", "shock", "amazed", "惊讶", "惊喜"),
            "sulky": ("sulky", "pout", "angry", "annoyed", "委屈", "生气", "气鼓鼓", "撅嘴"),
            "sleepy": ("sleepy", "tired", "drowsy", "困倦", "犯困", "瞌睡"),
            "neutral": ("neutral", "calm", "normal", "default", "平静", "普通"),
        }
        for expected, tokens in cases.items():
            for raw in tokens:
                with self.subTest(raw=raw, expected=expected):
                    self.assertEqual(normalize_emotion(raw), expected)

        for bad in ("", "   ", "unknown_xyz", None, 123):
            self.assertIsNone(normalize_emotion(bad))

        # 多种标签格式与位置（首行/尾行/中间行/单标签/自闭合/属性）且不留残余空行
        self.assertEqual(
            extract_emotion_tag("<miku_emotion>shy</miku_emotion>\n诶嘿嘿，谢谢你呀♪"),
            ("shy", "诶嘿嘿，谢谢你呀♪"),
        )
        self.assertEqual(
            extract_emotion_tag("晚安呀，做个好梦♪\n<miku_emotion>困倦</miku_emotion>"),
            ("sleepy", "晚安呀，做个好梦♪"),
        )
        self.assertEqual(
            extract_emotion_tag("第一句。\n<miku_emotion:happy/>\n第二句。"),
            ("happy", "第一句。\n第二句。"),
        )
        self.assertEqual(
            extract_emotion_tag('<miku_emotion name="gentle"/>\n辛苦啦，喝口温水吧♪'),
            ("gentle", "辛苦啦，喝口温水吧♪"),
        )
        self.assertEqual(
            extract_emotion_tag("你好<miku_emotion:curious>世界"),
            ("curious", "你好世界"),
        )
        self.assertEqual(
            extract_emotion_tag("纯文本回复♪"),
            (None, "纯文本回复♪"),
        )

        # 弱兜底：有明确动作/语义时温和补齐，平淡文本保持 None
        self.assertEqual(infer_emotion_fallback("你好呀", gesture="hop"), "happy")
        self.assertEqual(infer_emotion_fallback("晚安呀，早点睡哦"), "sleepy")
        self.assertIsNone(infer_emotion_fallback("日程已经记好啦。"))

    def test_sse_char_by_char_zero_leak_and_first_chunk_emotion_emission(self):
        variants = [
            ("<miku_emotion>shy</miku_emotion>\n诶嘿嘿，谢谢夸奖呀♪\n<miku_gesture>shy</miku_gesture>", "shy", "诶嘿嘿，谢谢夸奖呀♪"),
            ("<miku_emotion:gentle/>\n今天辛苦啦，歇一会儿吧♪", "gentle", "今天辛苦啦，歇一会儿吧♪"),
            ('<miku_emotion name="sleepy"/>\n夜深啦，早点睡哦♪', "sleepy", "夜深啦，早点睡哦♪"),
        ]
        for full_content, expected_emo, expected_text in variants:
            with self.subTest(expected_emo=expected_emo):
                raw_sse = _build_sse_char_stream(full_content)
                events: list[dict] = []

                def _fake_open(_req, *, endpoint, timeout):
                    return _FakeHTTPResp(raw_sse, content_type="text/event-stream; charset=utf-8")

                res = api_http_sse.execute_chat_http_request(
                    endpoint="https://api.example.com/v1/chat/completions",
                    api_key="sk-test",
                    model="miku-emo-test",
                    messages=[{"role": "user", "content": "hi"}],
                    max_tokens=256,
                    is_o_series=False,
                    want_stream=True,
                    req_id=42,
                    kind="chat",
                    open_url_fn=_fake_open,
                    on_stream_delta=events.append,
                )
                self.assertTrue(res["ok"])
                # 首块情绪事件必须在首字正文发出之前或同时立刻产生
                emo_events = [ev for ev in events if ev.get("emotion")]
                self.assertTrue(emo_events, f"未收到带 emotion 的流式事件: {events}")
                self.assertEqual(emo_events[0]["emotion"], expected_emo)
                # 逐帧检查：绝不泄露任何 <miku_ / </miku_ / emotion 标签字符，且正文开头无残余空行
                for ev in events:
                    txt = ev.get("text", "")
                    dlt = ev.get("delta", "")
                    for piece in (txt, dlt):
                        self.assertNotIn("<miku", piece.lower())
                        self.assertNotIn("</miku", piece.lower())
                        self.assertNotIn("miku_emotion", piece.lower())
                        self.assertNotIn("miku_gesture", piece.lower())
                    if txt:
                        self.assertFalse(txt.startswith("\n"), f"流式正文开头残留空行: {txt!r}")
                # 最终流式可见正文与预期正文完全一致
                self.assertEqual(events[-1]["text"], expected_text)

    def test_visible_stream_text_and_sentence_splitter_hide_partial_emotion_tags(self):
        # 逐字符前缀检查 _visible_stream_text 零泄露
        raw = "<miku_emotion>surprised</miku_emotion>\n真的吗！好神奇呀♪\n<miku_emotion:happy/>"
        for i in range(1, len(raw) + 1):
            vis = _visible_stream_text(raw[:i])
            self.assertNotIn("<miku", vis.lower())
            self.assertNotIn("surprised", vis.lower())
            self.assertNotIn("happy", vis.lower())
            if vis:
                self.assertFalse(vis.startswith("\n"))
        self.assertEqual(_visible_stream_text(raw), "真的吗！好神奇呀♪")

        # SentenceStreamSplitter 逐块喂入含双标签与冒号单标签，绝不送入 TTS
        splitter = SentenceStreamSplitter()
        emitted: list[str] = []
        stream_seq = [
            "<miku_em",
            "<miku_emotion>sh",
            "<miku_emotion>shy</miku_em",
            "<miku_emotion>shy</miku_emotion>\n早安呀！",
            "<miku_emotion>shy</miku_emotion>\n早安呀！<miku_emotion:hap",
            "<miku_emotion>shy</miku_emotion>\n早安呀！<miku_emotion:happy/>今天也要元气满满哦！",
        ]
        for chunk in stream_seq:
            emitted.extend(splitter.feed(chunk))
        emitted.extend(splitter.flush(stream_seq[-1]))
        joined = " ".join(emitted)
        self.assertIn("早安呀！", joined)
        self.assertIn("今天也要元气满满哦！", joined)
        for forbidden in ("miku_emotion", "shy", "happy", "<miku", "</miku"):
            self.assertNotIn(forbidden, joined.lower())

    def test_bridge_api_end_to_end_injects_prompt_and_outputs_canonical_emotion(self):
        with tempfile.TemporaryDirectory(prefix="miku-v31w2b-api-") as tmp:
            store = Store(Path(tmp) / "data")
            store.settings.update(
                chat_backend="api",
                api_base_url="https://api.example.com/v1",
                api_key="sk-test",
                api_model="miku-chat",
                api_stream=True,
            )
            br = desktop_connection.Bridge(store, offline=False)
            self.addCleanup(br.stop)

            seen_bodies: list[dict] = []
            sse_bytes = _build_sse_char_stream("<miku_emotion>blush</miku_emotion>\n被你夸得都脸红啦♪")

            def _fake_open(req, *, endpoint, timeout):
                seen_bodies.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResp(sse_bytes, content_type="text/event-stream; charset=utf-8")

            results: list[dict] = []
            deltas: list[dict] = []
            loop = QEventLoop()
            br.result.connect(lambda r: (results.append(r), loop.quit()))
            br.stream_delta.connect(deltas.append)
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            timer.start(4000)

            with patch.object(desktop_connection, "_open_url", side_effect=_fake_open):
                self.assertTrue(br.send("chat", "Miku 今天好可爱呀"))
                loop.exec()
            timer.stop()

            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertTrue(res["ok"])
            self.assertEqual(res["emotion"], "shy")
            self.assertEqual(res["text"], "被你夸得都脸红啦♪")
            self.assertTrue(any(d.get("emotion") == "shy" for d in deltas))
            # 确认 EMOTION_PROMPT 注入系统提示词
            sys_msg = seen_bodies[0]["messages"][0]["content"]
            self.assertIn("<miku_emotion>", sys_msg)

    def test_local_bridge_presentation_extracts_emotion_and_injects_prompt(self):
        with tempfile.TemporaryDirectory(prefix="miku-v31w2b-lb-") as tmp:
            pres = local_bridge_mod.ReplyPresentation(SimpleNamespace(), Path(tmp), Path(tmp))
            msgs = [{"role": "system", "content": "基础设定"}, {"role": "user", "content": "你好"}]
            pres.prepare(msgs, False, "你好", 8000)
            self.assertIn("<miku_emotion>", msgs[0]["content"])

            built = pres.build(
                "<miku_emotion>excited</miku_emotion>\n太棒啦！\n<miku_gesture>hop</miku_gesture>",
                None,
                "我考过啦",
                False,
                2000,
            )
            self.assertEqual(built["emotion"], "happy")
            self.assertEqual(built["gesture"], "hop")
            self.assertEqual(built["text"], "太棒啦！")


class OfflineCompanionEmotionTests(unittest.TestCase):
    """覆盖无网离线陪伴在晚安/累了/被夸/抽签/提问/发图/主动关怀场景下的规范 8 态情绪。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_offline_companion_direct_and_via_bridge(self):
        eng = OfflineCompanionEngine(rng=random.Random(5), clock=lambda: datetime(2026, 12, 7, 15, 0))

        # 直接调用：所有路径均产出合法 8 态 ai_emotion
        r_night = eng.reply("晚安呀，我去睡觉啦")
        self.assertEqual(r_night["ai_emotion"], "sleepy")

        r_tired = eng.reply("今天加班好辛苦好累")
        self.assertEqual(r_tired["ai_emotion"], "gentle")

        r_praise = eng.reply("Miku 好可爱最喜欢你啦")
        self.assertEqual(r_praise["ai_emotion"], "shy")

        r_lot = eng.reply("抽张今日花笺")
        self.assertEqual(r_lot["emotion"], "happy")
        self.assertEqual(r_lot["ai_emotion"], "happy")

        r_happy = eng.reply("今天考过啦超级开心！")
        self.assertEqual(r_happy["ai_emotion"], "happy")

        r_ask = eng.reply("这件事情为什么会这样呢？")
        self.assertEqual(r_ask["emotion"], "curious")
        self.assertEqual(r_ask["ai_emotion"], "curious")

        r_pro_night = eng.proactive(context={"event": "rest"}, now=datetime(2026, 12, 7, 23, 40))
        self.assertEqual(r_pro_night["emotion"], "sleepy")

        r_pro_day = eng.proactive(context={"event": "rest"}, now=datetime(2026, 12, 7, 15, 0))
        self.assertEqual(r_pro_day["emotion"], "gentle")

        # 通过 Bridge 离线陪伴：payload["emotion"] 自动统一为规范 8 态
        with tempfile.TemporaryDirectory(prefix="miku-v31w2b-off-") as tmp:
            store = Store(Path(tmp) / "data")
            store.settings.update(chat_backend="api", api_base_url="", api_key="", api_model="")
            br = desktop_connection.Bridge(store, offline=False)
            self.addCleanup(br.stop)

            got: list[dict] = []
            loop = QEventLoop()
            br.result.connect(lambda r: (got.append(r), loop.quit()))
            QTimer.singleShot(3000, loop.quit)
            self.assertTrue(br.send("chat", "晚安呀，我去睡啦"))
            loop.exec()
            self.assertEqual(len(got), 1)
            self.assertTrue(got[0]["ok"])
            self.assertTrue(got[0]["offline"])
            self.assertEqual(got[0]["emotion"], "sleepy")
            self.assertIn(got[0]["emotion"], EMOTION_NAMES)


class ChatDeliveryEmotionRoutingTests(unittest.TestCase):
    """覆盖 chat_delivery 流式首块与终态情绪派发、弱动作补齐与老 Mock 签名兼容。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_stub_controller(self, *, pet_target: str = "skin_pipeline", legacy_vm: bool = False, legacy_speak: bool = False):
        emo_calls: list[tuple[str, float]] = []
        preview_calls: list[tuple] = []
        feed_calls: list[tuple] = []
        finish_calls: list[tuple] = []
        speak_calls: list[tuple] = []
        actions_done: list[str] = []
        poses_done: list[tuple] = []
        pending_emo_log: list[str | None] = []

        def _record_emo(emo, duration=4.6):
            emo_calls.append((emo, duration))

        pet = SimpleNamespace(
            press=None,
            dragging=False,
            bubble=SimpleNamespace(say=lambda *a, **kw: None, show_sticker=lambda *a, **kw: None),
            set_pose=lambda expr, dur, gesture=False: poses_done.append((expr, dur)),
            perform_action=lambda g: actions_done.append(g),
        )
        if pet_target == "skin_pipeline":
            pet.skin_pipeline = SimpleNamespace(set_ai_emotion=_record_emo)
        elif pet_target == "pet":
            pet.set_ai_emotion = _record_emo
        elif pet_target == "motion":
            pet.motion = SimpleNamespace(set_ai_emotion=_record_emo)

        if legacy_vm:
            vm = SimpleNamespace(
                feed_stream_delta=lambda req_id, text, phase="answer": feed_calls.append((req_id, text, phase)),
                has_stream_turn=lambda tid: tid == 99,
                finish_stream_speech=lambda tid, text: finish_calls.append((tid, text)),
                has_realtime_tts=lambda source="chat": True,
                will_speak_text=lambda _t: True,
            )
        else:
            vm = SimpleNamespace(
                feed_stream_delta=lambda req_id, text, phase="answer", emotion=None: feed_calls.append((req_id, text, phase, emotion)),
                has_stream_turn=lambda tid: tid == 99,
                finish_stream_speech=lambda tid, text, emotion=None: finish_calls.append((tid, text, emotion)),
                has_realtime_tts=lambda source="chat": True,
                will_speak_text=lambda _t: True,
                set_pending_emotion=lambda emo: pending_emo_log.append(emo),
            )

        if legacy_speak:
            def _speak_chat_reply(text, *, source="chat"):
                speak_calls.append((text, source))
                return True
        else:
            def _speak_chat_reply(text, *, source="chat", emotion=None):
                speak_calls.append((text, source, emotion))
                return True

        c = SimpleNamespace(
            closing=False,
            chat_available=True,
            discarded_request=0,
            active_mode="normal",
            paused=False,
            speech_suppressed=False,
            manual_hidden=False,
            feedback_action=None,
            pet=pet,
            voice_manager=vm,
            panel=SimpleNamespace(
                update_stream_preview=lambda text, phase="answer", thinking_chars=0: preview_calls.append((text, phase)),
                redraw=lambda: None,
                isVisible=lambda: False,
                status=SimpleNamespace(setText=lambda _t: None),
            ),
            store=SimpleNamespace(settings={"voice": False, "bot_root": "", "sticker_dir": ""}, root=Path(".")),
            bridge=SimpleNamespace(presented=lambda *a: None, prepare_voice=lambda *a: None, cancel_voice=lambda *a: None),
            voice_allowed=lambda: True,
            unsolicited_allowed=lambda: True,
            save_chat_message=lambda *a, **kw: True,
            speak_chat_reply=_speak_chat_reply,
        )
        return c, {
            "emo": emo_calls,
            "preview": preview_calls,
            "feed": feed_calls,
            "finish": finish_calls,
            "speak": speak_calls,
            "actions": actions_done,
            "poses": poses_done,
            "pending": pending_emo_log,
        }

    def test_stream_delta_applies_pet_emotion_and_forwards_to_voice_manager(self):
        c, logs = self._make_stub_controller(pet_target="skin_pipeline")
        # 首块仅含 emotion，正文尚空：立刻驱动桌宠表情，但不推空文本给预览或 TTS
        chat_delivery.handle_stream_delta(c, {
            "id": 10, "kind": "chat", "delta": "", "text": "", "phase": "answer", "emotion": "shy",
        })
        self.assertEqual(logs["emo"], [("shy", 5.0)])
        self.assertEqual(logs["preview"], [])
        self.assertEqual(logs["feed"], [])

        # 正文增量到达：预览更新且将 emotion 透传至 feed_stream_delta
        chat_delivery.handle_stream_delta(c, {
            "id": 10, "kind": "chat", "delta": "谢谢夸奖呀！", "text": "谢谢夸奖呀！", "phase": "answer", "emotion": "shy",
        })
        self.assertEqual(logs["preview"], [("谢谢夸奖呀！", "answer")])
        self.assertEqual(logs["feed"], [(10, "谢谢夸奖呀！", "answer", "shy")])

        # 兼容老签名 Mock（不接收 emotion 参数）及无 set_ai_emotion 的 pet Stub
        c_old, logs_old = self._make_stub_controller(pet_target="none", legacy_vm=True, legacy_speak=True)
        chat_delivery.handle_stream_delta(c_old, {
            "id": 11, "kind": "chat", "delta": "你好！", "text": "你好！", "phase": "answer", "emotion": "happy",
        })
        self.assertEqual(logs_old["feed"], [(11, "你好！", "answer")])

    def test_reply_delivery_emotion_targets_gesture_fallback_and_tts_routing(self):
        # 1) skin_pipeline / pet / motion 降级链均能接收 set_ai_emotion
        for target in ("skin_pipeline", "pet", "motion"):
            with self.subTest(target=target):
                c, logs = self._make_stub_controller(pet_target=target)
                delivery = chat_delivery.ReplyDelivery(c)
                delivery.start({"id": 50, "kind": "chat", "ok": True, "text": "好耶！", "emotion": "happy"})
                self.assertEqual(logs["emo"], [("happy", 4.8)])
                # 无显式 gesture 时 happy 温和补齐 hop
                self.assertEqual(logs["actions"], ["hop"])
                self.assertEqual(logs["speak"], [("好耶！", "chat", "happy")])

        # 2) 有显式 gesture 时绝不覆盖
        c2, logs2 = self._make_stub_controller(pet_target="pet")
        d2 = chat_delivery.ReplyDelivery(c2)
        d2.start({"id": 51, "kind": "chat", "ok": True, "text": "谢谢你！", "gesture": "bow", "emotion": "happy"})
        self.assertEqual(logs2["actions"], ["bow"])

        # 3) 敏感交互（dragging=True）期间不执行动作补齐
        c3, logs3 = self._make_stub_controller(pet_target="pet")
        c3.pet.dragging = True
        d3 = chat_delivery.ReplyDelivery(c3)
        d3.start({"id": 52, "kind": "chat", "ok": True, "text": "嘿嘿", "emotion": "shy"})
        self.assertEqual(logs3["actions"], [])

        # 4) 流式已接管回合（id=99）走 finish_stream_speech 且透传 emotion
        c4, logs4 = self._make_stub_controller(pet_target="skin_pipeline")
        d4 = chat_delivery.ReplyDelivery(c4)
        d4.start({"id": 99, "kind": "chat", "ok": True, "text": "晚安啦", "emotion": "sleepy"}, stream_preview_shown=True)
        self.assertEqual(logs4["finish"], [(99, "晚安啦", "sleepy")])
        self.assertEqual(logs4["speak"], [])

        # 5) 兼容 main.py 老签名 speak_chat_reply(text, *, source="chat")：通过 set_pending_emotion 桥接并清理
        c5, logs5 = self._make_stub_controller(pet_target="pet", legacy_speak=True)
        d5 = chat_delivery.ReplyDelivery(c5)
        d5.start({"id": 55, "kind": "chat", "ok": True, "text": "慢慢来就好", "emotion": "gentle"})
        self.assertEqual(logs5["speak"], [("慢慢来就好", "chat")])
        self.assertEqual(logs5["pending"], ["gentle", None])


class TtsDynamicMoodAndSpeedTests(unittest.TestCase):
    """覆盖 /health 动态音色协商、8 态音色/语速映射、本地白名单扩展、Fish Audio prosody 与 VoiceManager 全链路。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_resolve_local_tts_mood_and_speed_with_dynamic_health_moods(self):
        # 严格确认 infer_mood_for_text 旧行为未受破坏
        self.assertEqual(infer_mood_for_text("普通聊天", hour=23), "gentle")
        self.assertEqual(infer_mood_for_text("今天辛苦啦，早点休息哦", hour=15), "gentle")
        self.assertEqual(infer_mood_for_text("哇，抽到上上签啦！", hour=14), "lively")
        self.assertEqual(infer_mood_for_text("今天日程已经帮你记好啦。", hour=14), "default")

        hybrid_moods = ("default", "sweet", "lively", "warm", "soft")
        self.assertEqual(
            extract_available_moods({"ok": True, "moods": ["default", "Sweet", "lively", "warm", "soft", "bad/../x"]}),
            hybrid_moods,
        )

        # 1) 本机 /health 实报 refs_cute_hybrid 音色列表时，8 态自动精准协商
        expected_hybrid = {
            "shy": "sweet",
            "gentle": "soft",
            "sleepy": "soft",
            "happy": "lively",
            "surprised": "lively",
            "curious": "sweet",
            "sulky": "lively",
            "neutral": "default",
        }
        for emo, expected_mood in expected_hybrid.items():
            with self.subTest(emo=emo):
                self.assertEqual(
                    resolve_local_tts_mood("auto", text="你好呀", emotion=emo, hour=14, available_moods=hybrid_moods),
                    expected_mood,
                )

        # 2) 无显式 emotion 但文本/深夜命中 infer_mood_for_text == "gentle" 时，自动映射为本机有的 "soft"（不再错落 default！）
        self.assertEqual(
            resolve_local_tts_mood("auto", text="今天辛苦啦，早点休息哦", hour=15, available_moods=hybrid_moods),
            "soft",
        )
        self.assertEqual(
            resolve_local_tts_mood("auto", text="普通聊天", hour=23, available_moods=hybrid_moods),
            "soft",
        )

        # 3) 用户手动指定音色：在可用列表则直接尊重；不在则按近义链平滑回退
        self.assertEqual(resolve_local_tts_mood("warm", emotion="happy", available_moods=hybrid_moods), "warm")
        self.assertEqual(resolve_local_tts_mood("gentle", emotion="happy", available_moods=hybrid_moods), "soft")

        # 4) 未探测 /health（available_moods 为空）时安全落回传统白名单交集
        self.assertEqual(resolve_local_tts_mood("auto", emotion="shy"), "gentle")
        self.assertEqual(resolve_local_tts_mood("auto", emotion="happy"), "lively")
        self.assertEqual(resolve_local_tts_mood("auto", emotion="curious"), "miku")
        self.assertEqual(resolve_local_tts_mood("auto", emotion="sleepy"), "gentle")

        # 5) 语速微调与夹紧
        self.assertEqual(set(EMOTION_MOOD_PRIORITY.keys()), EMOTION_NAMES)
        self.assertEqual(set(EMOTION_SPEED_FACTOR.keys()), EMOTION_NAMES)
        self.assertEqual(resolve_tts_speed(0.98, emotion="sleepy"), 0.87)
        self.assertEqual(resolve_tts_speed(0.98, emotion="happy"), 1.02)
        self.assertEqual(resolve_tts_speed(0.98, emotion="neutral"), 0.98)
        self.assertEqual(resolve_tts_speed(0.65, emotion="sleepy"), 0.65)
        self.assertEqual(resolve_tts_speed(1.35, emotion="surprised"), 1.35)

    def test_http_clients_extended_local_moods_and_fish_prosody_speed(self):
        sent_payloads: list[dict] = []

        def _capture_open(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            if req.full_url.endswith("/tts") and "127.0.0.1" in req.full_url:
                return _FakeHTTPResp(b"RIFF\x10\x00\x00\x00WAVEfmt ", status=200)
            return _FakeHTTPResp(b"ID3\x03\x00\x00\x00mp3data", status=200)

        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=_capture_open):
            # 本机扩展音色 sweet/warm/soft 直接放行
            synthesize_local_tts("http://127.0.0.1:9880", "诶嘿嘿", mood="sweet", speed=0.92)
            self.assertEqual(sent_payloads[-1], {"text": "诶嘿嘿", "mood": "sweet", "speed": 0.92})

            # /health 动态音色通过 allowed_moods 放行；非法字符串安全回落 default
            synthesize_local_tts(
                "http://127.0.0.1:9880", "轻声说", mood="whisper_v2", speed=0.9, allowed_moods=("default", "whisper_v2"),
            )
            self.assertEqual(sent_payloads[-1]["mood"], "whisper_v2")
            synthesize_local_tts("http://127.0.0.1:9880", "非法音色", mood="../hack", speed=0.98)
            self.assertEqual(sent_payloads[-1]["mood"], "default")

            # Fish Audio: speed=1.0 严格保持原 6 字段（无 prosody）
            synthesize_api_tts("fish", api_key="sk-fish", voice="ref_1", text="平淡一句", speed=1.0)
            fish_default = sent_payloads[-1]
            self.assertEqual(
                set(fish_default.keys()),
                {"text", "reference_id", "format", "mp3_bitrate", "normalize", "latency"},
            )
            self.assertEqual(fish_default["text"], "平淡一句")

            # Fish Audio: speed!=1.0 附带 prosody.speed，且文本零括号情绪注入
            synthesize_api_tts("fish", api_key="sk-fish", voice="ref_1", text="晚安好梦", speed=0.89)
            fish_sleepy = sent_payloads[-1]
            self.assertEqual(fish_sleepy["prosody"], {"speed": 0.89})
            self.assertEqual(fish_sleepy["text"], "晚安好梦")
            self.assertNotIn("(", fish_sleepy["text"])
            self.assertNotIn("（", fish_sleepy["text"])

    def test_voice_manager_health_caches_moods_and_drives_local_and_api_tts_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="miku-v31w2b-vm-") as tmp:
            root = Path(tmp)
            store = Store(root / "data")
            store.settings.update(
                tts_mode="local",
                tts_local_url="http://127.0.0.1:19881",
                tts_local_mood="auto",
                tts_local_speed=0.98,
                volume=70,
                voice_pack_enabled=False,
            )
            played: list[str] = []
            ctrl = SimpleNamespace(
                store=store,
                closing=False,
                paused=False,
                manual_hidden=False,
                speech_suppressed=False,
                active_mode="normal",
                unsolicited_allowed=lambda: True,
                play_voice=lambda p, **_kw: (played.append(p), 1.0)[1],
            )
            mgr = VoiceManager(ctrl, assets_dir=root / "assets")
            self.addCleanup(mgr.close)

            sent_reqs: list[tuple[str, dict]] = []
            health_payload = json.dumps({
                "ok": True,
                "gpu": "RTX 4070",
                "moods": ["default", "sweet", "lively", "warm", "soft"],
            }).encode("utf-8")

            def _fake_urlopen(req, timeout=None):
                if req.full_url.endswith("/health"):
                    return _FakeHTTPResp(health_payload, status=200)
                sent_reqs.append((req.full_url, json.loads(req.data.decode("utf-8"))))
                if "127.0.0.1" in req.full_url:
                    return _FakeHTTPResp(b"RIFF\x10\x00\x00\x00WAVEfmt ", status=200)
                return _FakeHTTPResp(b"ID3\x03\x00\x00\x00mp3data", status=200)

            with patch.object(voice_engine.urllib.request, "urlopen", side_effect=_fake_urlopen):
                # 1) 异步健康检查自动缓存 /health 返回的 moods
                health_done: list[tuple[bool, str]] = []
                mgr.test_finished.connect(lambda ok, msg: health_done.append((ok, msg)))
                mgr.test_local_health_async("http://127.0.0.1:19881")
                self.assertTrue(_pump_until(self.app, lambda: len(health_done) == 1))
                self.assertTrue(health_done[0][0])

                # 2) 非流式 speak_text 携带 shy -> 命中本机 sweet 音色 + 0.92 语速
                self.assertTrue(mgr.speak_text("被夸得有点不好意思啦！", emotion="shy", hour=14))
                self.assertTrue(_pump_until(self.app, lambda: len(played) == 1))
                self.assertEqual(sent_reqs[-1][1]["mood"], "sweet")
                self.assertEqual(sent_reqs[-1][1]["speed"], 0.92)

                # 3) 流式 feed_stream_delta + finish_stream_speech 携带 sleepy -> 命中 soft + 0.87 语速
                self.assertGreaterEqual(mgr.feed_stream_delta(701, "晚安呀！", phase="answer", emotion="sleepy"), 1)
                self.assertTrue(_pump_until(self.app, lambda: len(played) == 2))
                self.assertEqual(sent_reqs[-1][1]["mood"], "soft")
                self.assertEqual(sent_reqs[-1][1]["speed"], 0.87)
                mgr.finish_stream_speech(701, "晚安呀！好梦哦", emotion="sleepy")
                self.assertTrue(_pump_until(self.app, lambda: len(played) == 3))
                self.assertEqual(sent_reqs[-1][1]["mood"], "soft")

                # 4) 切到 Fish Audio API 模式：sleepy 发送 prosody.speed=0.89，neutral 保持原 6 字段
                store.settings.update(
                    tts_mode="api",
                    tts_api_provider="fish",
                    tts_api_key="sk-fish-e2e",
                    tts_api_voice="ref_miku",
                )
                self.assertTrue(mgr.speak_chat_reply("快去睡个好觉吧", emotion="sleepy"))
                self.assertTrue(_pump_until(self.app, lambda: len(played) == 4))
                self.assertEqual(sent_reqs[-1][1].get("prosody"), {"speed": 0.89})
                self.assertEqual(sent_reqs[-1][1]["text"], "快去睡个好觉吧")

                self.assertTrue(mgr.speak_chat_reply("普通回复一句", emotion="neutral"))
                self.assertTrue(_pump_until(self.app, lambda: len(played) == 5))
                self.assertNotIn("prosody", sent_reqs[-1][1])


if __name__ == "__main__":
    unittest.main()

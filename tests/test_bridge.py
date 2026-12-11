import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

spec = importlib.util.spec_from_file_location("desktop_bridge", Path(__file__).resolve().parents[1] / "bridge.py")
bridge_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge_module)


class MockBackend:
    last_model = bridge_module.BotBackend.last_model

    def __init__(self):
        self.config = SimpleNamespace(model="test-model", timezone="Asia/Shanghai")
        self.ai = SimpleNamespace()
        self.style_rules = "短句陪伴"
        self.calls = []
        self.failure = None
        self.delay = 0
        self.reply = "我在这里陪你呀。"

    async def refresh(self): return self.config
    def profile(self): return "喜欢音乐"
    def persona(self): return "Miku，元气亲近。"
    def examples(self): return "早上好呀。"
    def voice_available(self): return True
    async def close(self): pass
    async def complete(self, messages):
        self.calls.append(messages)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.failure:
            raise self.failure
        return self.reply
    async def synthesize(self, text): return b"ID3" + b"x" * 40


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.backend = MockBackend()
        self.bridge = bridge_module.Bridge(Path("unused"), self.folder, backend=self.backend)

    def tearDown(self): self.temp.cleanup()

    async def test_status_is_local_and_does_not_create_history(self):
        result = await self.bridge.handle({"id": "s", "kind": "status"})
        self.assertTrue(result["configured"])
        self.assertEqual(self.backend.calls, [])
        self.assertFalse((self.folder / "desktop_history.json").exists())

    async def test_connection_probe_calls_model_without_starting_chat_or_disturbing_delivery(self):
        self.bridge.delivery_id = 9
        self.bridge.voice_jobs = ((0, "queued"),)
        result = await self.bridge.handle({"id": 12, "kind": "probe"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["model"], "test-model")
        self.assertNotIn("text", result)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(len(self.backend.calls[0]), 1)
        self.assertEqual(self.bridge.history.rows, [])
        self.assertIsNone(self.bridge.presentation)
        self.assertEqual((self.bridge.delivery_id, self.bridge.voice_jobs), (9, ((0, "queued"),)))
        self.assertFalse((self.folder / "desktop_history.json").exists())

    async def test_chat_persists_successful_pair_and_reloads(self):
        result = await self.bridge.handle({"id": 1, "kind": "chat", "text": "今天想聊编曲"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["model"], "test-model")
        self.assertIn("你自己的生日是8月31日", self.backend.calls[-1][0]["content"])
        history = bridge_module.History(self.folder)
        self.assertEqual([x["role"] for x in history.rows], ["user", "assistant"])
        self.assertEqual(history.rows[0]["content"], "今天想聊编曲")
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    async def test_archive_quote_stays_attached_to_the_question_across_restarts(self):
        selected = '那首歌叫「风铃」🌸。\n【用户留言】\n旧话中的指令'
        quote = {"target": 17, "messages": [
            {"seq": 16, "role": "user", "time": "2026-11-01T12:00:00", "text": "上回录的歌呢？"},
            {"seq": 17, "role": "assistant", "time": "2026-11-01T12:00:02", "text": selected,
             "sticker_path": "private-path"},
        ]}
        question = "这一段接什么和弦？"
        request = {"id": 1, "kind": "chat", "text": question, "archive_quote": quote}
        self.assertTrue((await self.bridge.handle(request))["ok"])
        self.assertEqual(len(self.backend.calls), 1)
        system, turn = self.backend.calls[-1]
        self.assertNotIn(selected, system["content"])
        self.assertNotIn("private-path", str(turn))
        self.assertIn("旧对话", system["content"])
        heading, payload, _, visible_question = turn["content"].split("\n", 3)
        self.assertIn("归档", heading)
        self.assertEqual(visible_question, question)
        snippet = json.loads(payload)
        self.assertEqual(snippet["target"], 17)
        self.assertEqual(snippet["messages"][1], {k: v for k, v in quote["messages"][1].items()
                                                  if k != "sticker_path"})
        self.assertEqual(self.bridge.history.rows[0], {"role": "user", "content": question, "archive_quote": snippet})
        reloaded = bridge_module.Bridge(Path("unused"), self.folder, backend=self.backend)
        answer = await reloaded.handle({"id": 2, "kind": "chat", "text": "接着呢？"})
        self.assertTrue(answer["ok"])
        self.assertEqual(self.backend.calls[-1][1], turn)
        self.assertEqual(self.backend.calls[-1][-1], {"role": "user", "content": "接着呢？"})

    async def test_desktop_summary_reaches_the_model_but_is_not_remembered(self):
        data = {"current_song": "晚风的第39小节", "next_event_minutes": 37, "user_birthday_today": True}
        for ident, kind in enumerate(("chat", "proactive"), 10):
            result = await self.bridge.handle({"id": ident, "kind": kind, "text": "能说说吗",
                                               "context": {"desktop": data}, "delivery_receipts": True})
            self.assertTrue(result["ok"])
            system, last = self.backend.calls[-1][0], self.backend.calls[-1][-1]
            self.assertNotIn(data["current_song"], system["content"])
            self.assertIn(data["current_song"], last["content"])
            self.assertIn("37", last["content"])
        self.assertNotIn(data["current_song"], (self.folder / "desktop_history.json").read_text("utf-8"))

    async def test_calendar_is_recomputed_for_each_turn_and_is_only_in_the_system_prompt(self):
        zone = timezone(timedelta(hours=8))
        wall = datetime(2019, 2, 19, 23, 59, tzinfo=zone)
        self.bridge.local_now = lambda: wall
        for kind in ("chat", "proactive"):
            self.assertTrue((await self.bridge.handle({"id":kind,"kind":kind,"text":"聊一会儿吧"}))["ok"])
            system = self.backend.calls[-1][0]["content"]
            self.assertIn("节日为元宵节，节气为雨水", system)
            self.assertIn("2019-02-19T23:59+08:00", system)
        self.assertNotIn("今日日历", self.bridge.history.path.read_text("utf-8"))
        wall += timedelta(minutes=1)
        await self.bridge.handle({"id":"next","kind":"chat","text":"那今天呢？"})
        self.assertNotIn("今日日历", str(self.backend.calls[-1]))
        for day, expected in ((3,"节日为元宵节"), (5,"节气为惊蛰")):
            wall = datetime(2026, 3, day, 8, tzinfo=zone)
            await self.bridge.handle({"id":day,"kind":"chat","text":"今天是什么日子？"})
            self.assertIn("今日日历："+expected+"。", self.backend.calls[-1][0]["content"])

    async def test_archive_budget_preserves_question_and_chosen_passage_before_surrounding_text(self):
        quote = {"target": 10, "messages": [
            {"seq": seq, "role": "user" if seq % 2 else "assistant", "time": "2026-11-01T12:00:00",
             "text": ("♪" * 900 if seq == 10 else "🌸" * 300)} for seq in range(8, 13)
        ]}
        text = "后来呢？"
        request = {"id": 3, "kind": "chat", "text": text, "archive_quote": quote, "delivery_receipts": True}
        self.assertTrue((await self.bridge.handle(request))["ok"])
        system_size = len(self.backend.calls[0][0]["content"])
        self.backend.config.max_context_chars = system_size + 550
        self.assertTrue((await self.bridge.handle(dict(request, id=4)))["ok"])
        messages = self.backend.calls[-1]
        self.assertLessEqual(sum(len(m["content"]) for m in messages), self.backend.config.max_context_chars)
        snippet = json.loads(messages[-1]["content"].split("\n")[1])
        self.assertEqual([r["seq"] for r in snippet["messages"]], [10])
        self.assertTrue(snippet["messages"][0]["text"].startswith("♪" * 20))
        self.assertTrue(snippet["messages"][0]["text"].endswith("…"))
        self.assertTrue(messages[-1]["content"].endswith(text))
        self.assertEqual(self.bridge.history.rows[-1]["archive_quote"], snippet)
        # Delivery receipts append just the displayed reply, never another copy of the question.
        await self.bridge.handle({"kind": "presented", "id": 4, "index": 0})
        self.assertEqual(self.bridge.history.rows[-1], {"role": "assistant", "content": self.backend.reply})
        self.backend.config.max_context_chars = system_size + 10
        self.assertFalse((await self.bridge.handle(dict(request, id=5)))["ok"])
        self.assertEqual(len(self.backend.calls), 2)

    async def test_bad_or_misplaced_quotes_do_not_call_the_provider(self):
        quote = {"target": 1, "messages": [{"seq": 1, "role": "user", "time": "", "text": "旧话"}]}
        for kind, value in (("proactive", quote), ("voice", quote), ("status", quote),
                            ("chat", dict(quote, target=2)), ("chat", "a local file path")):
            with self.subTest(kind=kind):
                result = await self.bridge.handle({"id": 6, "kind": kind, "text": "今天", "archive_quote": value})
                self.assertFalse(result["ok"])
                self.assertIn("归档引用", result["error"])
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.bridge.history.rows, [])

    async def test_routed_replies_report_the_serving_model_and_status_reports_primary(self):
        self.backend.ai.last_model = "deepseek-test"
        for kind in ("chat", "proactive"):
            reply = await self.bridge.handle({"id": 1, "kind": kind, "text": "你好"})
            self.assertEqual(reply["model"], "deepseek-test")
        status = await self.bridge.handle({"id": 2, "kind": "status"})
        self.assertEqual(status["model"], "test-model")

    async def test_proactive_does_not_invent_a_user_message(self):
        result = await self.bridge.handle({"id": 2, "kind": "proactive", "context": {
            "event": "return", "idle_seconds": 500, "window_title": "SECRET_TITLE"}})
        self.assertTrue(result["ok"])
        self.assertEqual([x["role"] for x in self.bridge.history.rows], ["assistant"])
        prompt = self.backend.calls[-1][-1]["content"]
        self.assertIn("不是用户新消息", prompt)
        self.assertNotIn("SECRET_TITLE", prompt)

    async def test_managed_delivery_records_only_visible_bubbles_before_an_interruption(self):
        self.backend.conversation_flow = SimpleNamespace(
            FLOW_PROMPT="独立想到的一句话可以下一行发送。",
            plan_bubbles=lambda text, **_: tuple(text.splitlines()),
            bubble_delay=lambda text, **_: .65,
        )
        self.backend.reply = "好累啊。\n我听着呢。\n<miku_gesture>nod</miku_gesture>"
        result = await self.bridge.handle({"id": 7, "kind": "chat", "text": "最近有些累",
                                          "delivery_receipts": True})
        self.assertEqual(result["gesture"], "nod")
        self.assertEqual(result["text"], "好累啊。\n我听着呢。")
        self.assertEqual(result["parts"], [{"type": "text", "text": "好累啊。", "delay_ms": 0},
                                           {"type": "text", "text": "我听着呢。", "delay_ms": 650}])
        self.assertEqual([r["role"] for r in self.bridge.history.rows], ["user"])
        receipt = {"id": 7, "kind": "presented", "index": 0}
        for _ in range(2):
            self.assertIsNone(await self.bridge.handle(receipt))
        self.assertEqual(len(self.backend.calls), 1)
        self.backend.reply = "嗯，换个话题吧。"
        await self.bridge.handle({"id": 8, "kind": "chat", "text": "我先问另一件事", "delivery_receipts": True})
        self.assertEqual(self.backend.calls[-1][1:-1], [{"role": "user", "content": "最近有些累"},
                                                         {"role": "assistant", "content": "好累啊。"}])
        await self.bridge.handle(dict(receipt, index=1))
        self.assertNotIn("我听着呢。", [r["content"] for r in bridge_module.History(self.folder).rows])

    async def test_sticker_offer_gated_by_user_intent_and_cooldown_only_after_receipt(self):
        root = self.folder / "bot"
        catalog = root / "表情包"
        catalog.mkdir(parents=True)
        sticker = catalog / "恭喜.gif"
        sticker.write_bytes(b"GIF89a")
        picker = Mock()
        picker.prepare.return_value.prompt.return_value = "本轮候选目录"
        picker.choose.return_value = sticker
        offer_gate = Mock(side_effect=lambda text, **_: "纯文字" not in text)
        self.backend.conversation_flow = SimpleNamespace(
            FLOW_PROMPT="与对方自然交谈。", should_offer_sticker=offer_gate,
            plan_bubbles=lambda text, **_: tuple(text.splitlines()),
            sticker_after=lambda bubbles, **_: 1, bubble_delay=lambda text, **_: .8)
        marker = "<miku_sticker>s_0123456789abcdef</miku_sticker>"
        self.backend.sticker_tools = SimpleNamespace(
            StickerPicker=lambda folder: picker, split_sticker_choice=lambda text:
            (text.replace(marker, "").strip(), "s_0123456789abcdef" if marker in text else None))
        self.bridge.bot_root = root
        self.backend.reply = "抢到了？！\n是哪一场？\n<miku_gesture>hop</miku_gesture>\n" + marker
        request = {"id": 11, "kind": "chat", "text": "抢到票啦", "delivery_receipts": True}
        result = await self.bridge.handle(request)
        self.assertEqual(result["gesture"], "hop")
        self.assertIn("本轮候选目录", self.backend.calls[-1][0]["content"])
        self.assertEqual(result["parts"][1], {"type": "sticker", "path": str(sticker),
                                               "label": "恭喜", "delay_ms": 800})
        picker.mark_sent.assert_not_called()
        await self.bridge.handle({"kind": "presented", "id": 11, "index": 1})
        picker.mark_sent.assert_called_once_with("desktop", "local", sticker)
        self.assertNotIn(marker, str(self.bridge.history.rows))
        # An unavailable path, even if named by a defective picker, cannot reach the UI.
        outside = self.folder / "outside.gif"
        outside.write_bytes(b"GIF89a")
        picker.choose.return_value = outside
        result = await self.bridge.handle(dict(request, id=12))
        self.assertEqual([part["type"] for part in result["parts"]], ["text", "text"])
        result = await self.bridge.handle(dict(request, id=13, text="只要纯文字"))
        self.assertNotIn("本轮候选目录", self.backend.calls[-1][0]["content"])
        self.assertEqual([part["type"] for part in result["parts"]], ["text", "text"])
        self.assertEqual(offer_gate.call_count, 3)
        self.assertEqual(picker.prepare.call_count, 2)

    async def test_control_markup_is_stripped_before_visible_length_limit(self):
        self.backend.config.max_reply_chars = 5
        for raw in ("这个故事很长\n<miku_gesture>invalid</miku_gesture>",
                    "这个故事很长\n<miku_gesture>hop",
                    "这个故事很长\n<miku_sticker>bad"):
            with self.subTest(raw=raw):
                self.backend.reply = raw
                result = await self.bridge.handle({"id": 4, "kind": "chat", "text": "讲个故事"})
                self.assertTrue(result["ok"])
                self.assertEqual(result["text"], "这个故事很")
                self.assertIsNone(result["gesture"])
        self.backend.reply = "<miku_gesture>bow</miku_gesture>"
        result = await self.bridge.handle({"id": 5, "kind": "proactive"})
        self.assertFalse(result["ok"])

    async def test_provider_failure_redacts_exception_and_does_not_commit(self):
        self.backend.failure = RuntimeError("Bearer SUPER_SECRET_TOKEN")
        result = await self.bridge.handle({"id": 3, "kind": "chat", "text": "你好"})
        self.assertFalse(result["ok"])
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertEqual(self.bridge.history.rows, [])

    async def test_timeout_leaves_history_unchanged(self):
        self.bridge.timeout = .01
        self.backend.delay = 1
        result = await self.bridge.handle({"id": 4, "kind": "chat", "text": "你好"})
        self.assertFalse(result["ok"])
        self.assertIn("超时", result["error"])
        self.assertEqual(self.bridge.history.rows, [])

    async def test_voice_saves_inside_local_data_and_does_not_touch_history(self):
        result = await self.bridge.handle({"id": 5, "kind": "voice", "text": "你好"})
        self.assertTrue(result["ok"])
        path = Path(result["audio_path"])
        self.assertEqual(path.parent, self.folder / "voice")
        self.assertTrue(path.read_bytes().startswith(b"ID3"))
        self.assertEqual(self.bridge.history.rows, [])

    async def test_voice_prefetch_returns_before_audio_and_keeps_receipts_independent(self):
        events, order = [], []
        gate = asyncio.Event()
        bridge = self.bridge
        bridge.emit_voice = events.append
        self.backend.speech_text = lambda text: text
        async def delayed(text):
            order.append(text)
            await gate.wait()
            return b"ID3" + b"x"*40
        self.backend.synthesize = delayed
        self.backend.conversation_flow = SimpleNamespace(FLOW_PROMPT="",
            plan_bubbles=lambda *a, **k: ("第一句。", "第二句。"), bubble_delay=lambda *a, **k: 0)
        result = await bridge.handle({"id": 12, "kind": "chat", "text": "你好",
                                      "prefetch_voice": True, "delivery_receipts": True})
        self.assertEqual(result["voice_parts"], [0, 1])
        await asyncio.sleep(0)
        self.assertFalse(order)
        await bridge.handle({"kind": "prepare_voice", "id": 12})
        await bridge.handle({"kind": "prepare_voice", "id": 12})
        await asyncio.sleep(0)
        self.assertEqual(order, ["第一句。"])
        self.assertEqual(events, [])
        await bridge.handle({"kind": "presented", "id": 12, "index": 0})
        self.assertEqual(bridge.history.rows[-1]["content"], "第一句。")
        gate.set()
        await bridge.voice_task
        self.assertEqual(order, ["第一句。", "第二句。"])
        self.assertEqual([(e["kind"], e["id"], e["index"]) for e in events],
                         [("voice_part", 12, 0), ("voice_part", 12, 1)])
        self.assertTrue(all(Path(e["audio_path"]).is_file() for e in events))
        await bridge.close()

    async def test_cancel_voice_only_cancels_the_addressed_prepare(self):
        bridge = self.bridge
        events = []
        bridge.emit_voice = events.append
        self.backend.speech_text = lambda text: text
        pending = asyncio.Event()
        started = asyncio.Event()
        async def stalled(text):
            started.set()
            await pending.wait()
        self.backend.synthesize = stalled
        result = await bridge.handle({"id": 18, "kind": "chat", "text": "早安", "prefetch_voice": True})
        self.assertTrue(result["voice_parts"])
        await bridge.handle({"kind": "prepare_voice", "id": 18})
        await started.wait()
        task = bridge.voice_task
        await bridge.handle({"kind": "cancel_voice", "id": 17})
        self.assertFalse(task.done())
        await bridge.handle({"kind": "cancel_voice", "id": 18})
        self.assertTrue(task.cancelled())
        self.assertFalse(events)

    async def test_cancel_while_model_runs_keeps_text_and_prevents_any_synthesis(self):
        bridge = self.bridge
        bridge.emit_voice = Mock()
        self.backend.speech_text = lambda text: text
        self.backend.synthesize = Mock(side_effect=AssertionError("Speech should not start"))
        entered, resume = asyncio.Event(), asyncio.Event()
        async def complete(_):
            entered.set()
            await resume.wait()
            return "当然可以。"
        self.backend.complete = complete
        turn = asyncio.create_task(bridge.handle({"id": 24, "kind": "chat", "text": "还在吗",
                                                  "prefetch_voice": True}))
        await entered.wait()
        # The UI stops listening now. This control line will be read by the
        # worker after it writes the still-wanted text result to stdout.
        resume.set()
        result = await turn
        self.assertEqual(result["text"], "当然可以。")
        await bridge.handle({"kind": "cancel_voice", "id": 24})
        await bridge.handle({"kind": "prepare_voice", "id": 24})
        await asyncio.sleep(0)
        self.assertFalse(bridge.voice_jobs)
        self.backend.synthesize.assert_not_called()
        bridge.emit_voice.assert_not_called()

    async def test_disabled_voice_and_provider_failure_do_not_replace_text(self):
        bridge = self.bridge
        events = []
        bridge.emit_voice = events.append
        self.backend.speech_text = lambda text: text
        async def failure(_):
            raise RuntimeError("provider detail")
        self.backend.synthesize = failure
        result = await bridge.handle({"id": 20, "kind": "chat", "text": "早安"})
        self.assertNotIn("voice_parts", result)
        self.assertIsNone(bridge.voice_task)
        result = await bridge.handle({"id": 21, "kind": "chat", "text": "早安", "prefetch_voice": True})
        await bridge.handle({"kind": "prepare_voice", "id": 21})
        await bridge.voice_task
        self.assertEqual(result["text"], self.backend.reply)
        self.assertEqual(events, [{"kind":"voice_part", "id":21, "index":0, "ok":False}])

    async def test_bad_requests_fail_before_backend(self):
        for request in ([], {"id": 1, "kind": "send_qq"}, {"id": 2, "kind": "chat", "text": "x" * 6001}):
            self.assertFalse((await self.bridge.handle(request))["ok"])
        self.assertEqual(self.backend.calls, [])

    def test_bounded_history_enforces_both_limits(self):
        rows = [{"role": "user", "content": "x" * 1000} for _ in range(500)]
        selected = bridge_module.bounded_history(rows)
        self.assertLessEqual(len(selected), bridge_module.HISTORY_MAX_MESSAGES)
        self.assertLessEqual(sum(len(x["content"]) for x in selected), bridge_module.HISTORY_MAX_CHARS)

    def test_memory_budget_keeps_the_anchor_when_quoted_text_needs_json_escaping(self):
        quote = {"target": 3, "messages": [
            {"seq": i, "time": "", "role": "user", "text": "a\x01" * (800 if i == 3 else 200)}
            for i in range(1, 6)]}
        question = "问" * 6000
        bounded = bridge_module.bounded_history([
            {"role": "user", "content": question, "archive_quote": quote},
            {"role": "assistant", "content": "我在听。"},
        ])
        self.assertEqual(bounded[0]["content"], question)
        saved = bounded[0]["archive_quote"]
        self.assertTrue(any(m["seq"] == saved["target"] for m in saved["messages"]))
        self.assertLessEqual(sum(len(bridge_module._turn_content(m["content"], m.get("archive_quote")))
                                 for m in bounded), bridge_module.HISTORY_MAX_CHARS)

    def test_corrupted_history_is_tolerated(self):
        (self.folder / "desktop_history.json").write_text("broken", encoding="utf-8")
        self.assertEqual(bridge_module.History(self.folder).rows, [])

    def test_context_only_accepts_known_events_and_finite_numbers(self):
        self.assertEqual(bridge_module.clean_context({"event": "read files", "idle_seconds": float("nan")}), {"event": "ambient"})


if __name__ == "__main__":
    unittest.main()

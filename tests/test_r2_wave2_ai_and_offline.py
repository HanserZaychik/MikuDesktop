"""R2-Wave 2A 单元测试：零 API 离线轻陪伴引擎、深度推理模型全栈适配、Vision 多模态发图、/v1/models 拉取与新轻指令。"""
from __future__ import annotations

import base64
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from chat_actions import (
    ACTION_PROMPT,
    describe_proposal,
    detect_ambient_intent,
    detect_draw_lot_intent,
    detect_focus_intent,
    detect_journal_intent,
    detect_skin_intent,
    extract_action_proposal,
    validate_action_proposal,
)
import desktop_connection
from desktop_connection import (
    API_DEFAULT_MAX_TOKENS,
    API_REASONING_MAX_TOKENS,
    Bridge,
    _ThinkStreamSplitter,
    _build_api_messages,
    _is_openai_o_series,
    _is_reasoning_model,
    _merge_consecutive_roles,
    _sanitize_vision_images,
    fetch_available_models,
    resolve_models_url,
    split_thinking_text,
)
from desktop_memory import DesktopMemory
from offline_companion import OFFLINE_IMAGE_REMINDER, OfflineCompanionEngine
from settings_store import Store
from sticker_engine import EMOTION_CLUSTERS, StickerEngine


def _make_png(path: Path, color: str = "#39c5bb") -> Path:
    img = QImage(16, 16, QImage.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path))
    return path


def _tiny_png_b64() -> str:
    # 合法 1x1 透明 PNG
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    return base64.b64encode(raw).decode("ascii")


def _send_and_wait(
    bridge: Bridge,
    kind: str,
    text: str = "",
    context=None,
    *,
    archive_quote=None,
    images=None,
    timeout_ms: int = 6000,
):
    got = []
    deltas = []
    loop = QEventLoop()

    def _on_res(res):
        got.append(res)
        loop.quit()

    def _on_delta(ev):
        deltas.append(ev)

    bridge.result.connect(_on_res)
    bridge.stream_delta.connect(_on_delta)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(timeout_ms)
    started = bridge.send(kind, text, context=context, archive_quote=archive_quote, images=images)
    assert started, "bridge.send 返回 False"
    loop.exec()
    timer.stop()
    bridge.result.disconnect(_on_res)
    bridge.stream_delta.disconnect(_on_delta)
    assert len(got) == 1, f"{kind} 未收到回调（got={got}）"
    return got[0], deltas


class _Wave2MockServer:
    """支持推理 SSE（reasoning_content + 内嵌 <think>）、非流式推理 JSON、Vision 抓包与 /v1/models 的本地测试服务。"""

    def __init__(self):
        self.post_requests: list[dict] = []
        self.get_requests: list[dict] = []
        self.post_mode = "json"
        self.json_message: dict = {"role": "assistant", "content": "你好呀♪"}
        self.sse_frames: list[dict] = []
        self.models_status = 200
        self.models_payload: dict | bytes = {
            "object": "list",
            "data": [
                {"id": "deepseek-reasoner"},
                {"id": "deepseek-chat"},
                {"id": "deepseek-chat"},
                {"id": "gpt-4o-mini"},
            ],
        }
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self):
        ctrl = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                ctrl.get_requests.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                })
                raw = (
                    ctrl.models_payload
                    if isinstance(ctrl.models_payload, bytes)
                    else json.dumps(ctrl.models_payload, ensure_ascii=False).encode("utf-8")
                )
                self.send_response(ctrl.models_status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                body = json.loads(raw.decode("utf-8")) if raw else {}
                ctrl.post_requests.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body,
                })
                if ctrl.post_mode == "sse":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    try:
                        for frame in list(ctrl.sse_frames):
                            self.wfile.write(
                                ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")
                            )
                            self.wfile.flush()
                            time.sleep(0.005)
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                    return

                reply = {
                    "id": "chatcmpl-w2",
                    "model": body.get("model", "mock-model"),
                    "choices": [{"index": 0, "message": dict(ctrl.json_message)}],
                }
                payload = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, format, *args):
                return

        return Handler


class OfflineCompanionEngineTests(unittest.TestCase):
    """覆盖 OfflineCompanionEngine 10 情绪簇、6 轮防复读、实况融合、表情包搭配、离线指令直通与离线识图提醒。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _build_pack(self, root: Path) -> Path:
        pack = root / "stickers"
        pack.mkdir(parents=True, exist_ok=True)
        files = {
            "抱一下.png": {"keywords": ["抱抱", "安慰", "累", "辛苦"], "description": "温柔拥抱安慰"},
            "撒花庆祝.png": {"keywords": ["开心", "庆祝", "好消息", "上岸"], "description": "开心撒花庆祝"},
            "早呀.png": {"keywords": ["早安", "早上好", "打招呼"], "description": "挥手道早安"},
            "加油打气.png": {"keywords": ["加油", "专注", "学习", "论文"], "description": "举拳鼓励加油"},
            "比心害羞.png": {"keywords": ["喜欢", "谢谢", "害羞", "想你"], "description": "害羞比心"},
            "好奇歪头.png": {"keywords": ["疑惑", "惊讶", "思考", "好奇"], "description": "歪头好奇思考"},
            "摊手没事.png": {"keywords": ["抱歉", "没关系", "傲娇", "吐槽"], "description": "摊手说没关系"},
            "干饭时间.png": {"keywords": ["吃饭", "干饭", "下雨", "喝水"], "description": "端碗提醒吃饭喝水"},
            "打call.png": {"keywords": ["唱歌", "听歌", "音乐", "游戏"], "description": "挥荧光棒打call"},
            "节日烟花.png": {"keywords": ["节日", "春节", "中秋", "生日"], "description": "节日庆祝烟花"},
        }
        for name in files:
            _make_png(pack / name)
        (pack / "规则.json").write_text(
            json.dumps(
                {
                    "enabled": True,
                    "default_probability": 100,
                    "default_cooldown_minutes": 0,
                    "min_interval_seconds": 0,
                    "files": files,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return pack

    def test_all_ten_emotion_clusters_and_sticker_pairing(self):
        self.assertEqual(len(EMOTION_CLUSTERS), 10)
        samples = {
            "happy": "今天考过啦超级开心！好消息想跟你分享！",
            "comfort": "加班到整个人都要没电了，好疲惫有点委屈",
            "encourage": "准备开始写毕业论文啦，给我加油打气吧",
            "greeting": "早安呀 Miku，刚起床",
            "affection": "谢谢你一直陪着我，好喜欢你呀",
            "surprise_think": "真的假的？我怎么没听懂这是怎么回事",
            "playful_apology": "对不起刚才手滑点错了哈哈真尴尬",
            "daily_weather_food": "肚子好饿呀，午饭想吃点好吃的",
            "music_game": "今晚和朋友开黑打游戏冲分啦",
            "festival": "中秋节快乐！刚吃了甜甜的月饼",
        }
        with tempfile.TemporaryDirectory() as tmp:
            pack = self._build_pack(Path(tmp))
            se = StickerEngine(rng=random.Random(7))
            engine = OfflineCompanionEngine(
                sticker_engine=se,
                rng=random.Random(7),
                clock=lambda: datetime(2026, 11, 10, 15, 0),
            )
            for cluster, prompt in samples.items():
                with self.subTest(cluster=cluster):
                    res = engine.reply(prompt, sticker_engine=se, sticker_folder=pack)
                    self.assertTrue(res["ok"])
                    self.assertTrue(res["offline"])
                    self.assertEqual(res["emotion"], cluster)
                    self.assertTrue(res["text"])
                    self.assertIn(res["gesture"], {"greet", "nod", "hop", "shy", "curious", "bow"})
                    self.assertIn("sticker", res)
                    self.assertEqual(res["parts"][-1]["type"], "sticker")
                    self.assertTrue(Path(res["parts"][-1]["path"]).is_file())

            # 纯文字请求时必须抑制表情包
            res_plain = engine.reply("早安，纯文字回复不要发表情包", sticker_engine=se, sticker_folder=pack)
            self.assertNotIn("sticker", res_plain)
            self.assertTrue(all(p["type"] == "text" for p in res_plain["parts"]))

    def test_six_turn_anti_repetition_and_desktop_context_fusion(self):
        engine = OfflineCompanionEngine(
            rng=random.Random(11),
            clock=lambda: datetime(2026, 10, 1, 20, 30),  # 国庆节
        )
        replies = [engine.reply("今天好累好困啊") for _ in range(6)]
        texts = [r["text"] for r in replies]
        self.assertEqual(len(set(texts)), 6, f"近 6 轮不应重复回应：{texts}")

        # 实况融合：正在播放音乐 / 天气下雨 / 今日花笺 / 节日
        res_ctx = engine.reply(
            "哈喽在吗",
            context={
                "desktop": {
                    "weather": "rain",
                    "current_song": "Melt - ryo",
                    "today_lot": "青梅（上吉）",
                }
            },
            now=datetime(2026, 10, 1, 15, 0),
        )
        self.assertIn("Melt - ryo", res_ctx["text"])
        # 第二轮自动切换到下一条未提过的实况（雨天），不机械复读同一句
        res_ctx2 = engine.reply(
            "你好呀",
            context={
                "desktop": {
                    "weather": "rain",
                    "current_song": "Melt - ryo",
                    "today_lot": "青梅（上吉）",
                }
            },
            now=datetime(2026, 10, 1, 15, 5),
        )
        self.assertIn("下雨", res_ctx2["text"])
        res_ctx3 = engine.reply(
            "在呀",
            context={
                "desktop": {
                    "weather": "rain",
                    "current_song": "Melt - ryo",
                    "today_lot": "青梅（上吉）",
                }
            },
            now=datetime(2026, 10, 1, 15, 10),
        )
        self.assertIn("青梅（上吉）", res_ctx3["text"])

    def test_offline_direct_actions_memory_write_images_and_proactive(self):
        engine = OfflineCompanionEngine(rng=random.Random(3))

        # 1) 唱歌模式
        r_sing = engine.reply("有点想听你唱歌呀")
        self.assertEqual(r_sing.get("action_proposal"), {"type": "sing_mode"})
        self.assertEqual(r_sing["actions"], [{"type": "sing_mode"}])
        r_sing_dup = engine.reply("我想听歌", context={"desktop": {"mode": "sing"}})
        self.assertNotIn("action_proposal", r_sing_dup)

        # 2) 专注 / 番茄钟
        r_focus = engine.reply("帮我开启45分钟番茄钟写论文")
        self.assertEqual(r_focus.get("action_proposal"), {"type": "focus_start", "minutes": 45, "label": "写论文"})
        self.assertIn("45", r_focus["text"])

        # 3) 换装
        self.assertEqual(engine.reply("帮我换上居家睡衣").get("action_proposal"), {"type": "change_skin", "skin": "pajama"})
        self.assertEqual(engine.reply("换回花间汉服吧").get("action_proposal"), {"type": "change_skin", "skin": "kimono"})
        self.assertEqual(engine.reply("恢复按时段自动换装").get("action_proposal"), {"type": "change_skin", "skin": "auto"})

        # 4) 白噪音
        self.assertEqual(engine.reply("放点雨声白噪音").get("action_proposal"), {"type": "play_ambient", "mode": "rain"})
        self.assertEqual(engine.reply("来点微风声").get("action_proposal"), {"type": "play_ambient", "mode": "wind"})
        self.assertEqual(engine.reply("关掉白噪音").get("action_proposal"), {"type": "play_ambient", "mode": "off"})

        # 5) 抽花笺
        self.assertEqual(engine.reply("抽张今日花笺").get("action_proposal"), {"type": "draw_lot"})

        # 6) 记住……：不传 memory 时产出 journal_add 提案；传入真实 DesktopMemory 时直接写入
        r_journal_prop = engine.reply("记住我最喜欢喝冰镇抹茶拿铁")
        self.assertIn("好呀，我记进手账里啦♪", r_journal_prop["text"])
        self.assertEqual(
            r_journal_prop.get("action_proposal"),
            {"type": "journal_add", "text": "我最喜欢喝冰镇抹茶拿铁"},
        )

        with tempfile.TemporaryDirectory() as tmp:
            mem = DesktopMemory(Path(tmp))
            r_journal_direct = engine.reply("记住下周五要去听初音演唱会", memory=mem)
            self.assertIn("好呀，我记进手账里啦♪", r_journal_direct["text"])
            self.assertTrue(r_journal_direct.get("memory_saved"))
            self.assertNotIn("action_proposal", r_journal_direct)
            _, rows, _ = mem.page(keyword="初音演唱会")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["content"], "下周五要去听初音演唱会")

        # 7) 离线发图温柔提醒
        r_img = engine.reply("帮我看看这张图", images=[{"mime": "image/png", "data_b64": _tiny_png_b64(), "name": "a.png"}])
        self.assertTrue(r_img["ok"])
        self.assertTrue(r_img["offline"])
        self.assertEqual(r_img["text"], OFFLINE_IMAGE_REMINDER)

        # 8) 离线主动关怀绝不附带动作提案
        r_pro = engine.proactive(
            context={"event": "return", "desktop": {"weather": "rain"}},
            now=datetime(2026, 11, 10, 16, 0),
        )
        self.assertTrue(r_pro["ok"])
        self.assertTrue(r_pro["offline"])
        self.assertEqual(r_pro["actions"], [])
        self.assertNotIn("action_proposal", r_pro)
        self.assertTrue(r_pro["text"])


class ReasoningModelAndBridgeWave2Tests(unittest.TestCase):
    """覆盖推理模型识别与切分、o-series 协议、Vision 多模态、/v1/models 拉取与 Bridge 离线分流兼容边界。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.srv = _Wave2MockServer()
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp_ctx.name)
        self.store = Store(self.tmp_dir / "data")
        self.store.settings.update(
            chat_backend="api",
            api_base_url=self.srv.base_url,
            api_key="sk-wave2-secret",
            api_model="deepseek-chat",
            api_stream=True,
        )
        self.bridge = Bridge(self.store, offline=False)

    def tearDown(self):
        self.bridge.stop()
        self.srv.close()
        self.tmp_ctx.cleanup()

    def test_reasoning_model_detection_and_think_stream_splitter(self):
        for mdl in (
            "deepseek-reasoner",
            "deepseek-r1",
            "deepseek-r1-distill-qwen-32b",
            "deepseek/deepseek-r1:free",
            "qwq-32b",
            "qwen/qwq-plus",
            "gemini-2.5-flash-thinking",
            "o1",
            "o1-mini",
            "o3",
            "o3-mini",
            "o4-mini",
            "openai/o3-mini",
        ):
            self.assertTrue(_is_reasoning_model(mdl), f"应识别为推理模型: {mdl}")

        for mdl in ("deepseek-chat", "gpt-4o", "gpt-4o-mini", "qwen-plus", "claude-3-5-sonnet", "o2-custom"):
            self.assertFalse(_is_reasoning_model(mdl), f"不应误判为推理模型: {mdl}")

        for mdl in ("o1", "o1-preview", "o3", "o3-mini", "o4-mini", "openai/o4-mini"):
            self.assertTrue(_is_openai_o_series(mdl), f"应识别为 o-series: {mdl}")
        for mdl in ("deepseek-reasoner", "deepseek-r1", "gpt-4o", "gpt-4o-mini", "qwq-32b"):
            self.assertFalse(_is_openai_o_series(mdl), f"不应误判为 o-series: {mdl}")

        # 跨 chunk 半截标签切分 + <thought> + 普通小于号不被破坏
        splitter = _ThinkStreamSplitter()
        chunks = [
            "<t", "hink>第一步：a < b 且 </test>", " 继续想</th", "ink>\n\n你好呀♪ ",
            "<tho", "ught>补充核对</thou", "ght>1 < 2 <miku_gesture>nod</miku_gesture>",
        ]
        think_deltas, ans_deltas = [], []
        for c in chunks:
            t_d, a_d = splitter.feed(c)
            if t_d:
                think_deltas.append(t_d)
            if a_d:
                ans_deltas.append(a_d)
        t_tail, a_tail = splitter.finish()
        if t_tail:
            think_deltas.append(t_tail)
        if a_tail:
            ans_deltas.append(a_tail)

        self.assertEqual("".join(think_deltas), "第一步：a < b 且 </test> 继续想补充核对")
        self.assertEqual("".join(ans_deltas), "你好呀♪ 1 < 2 <miku_gesture>nod</miku_gesture>")
        self.assertNotIn("<think", "".join(ans_deltas))
        self.assertNotIn("</think", "".join(ans_deltas))

        # 未闭合 <think> 绝不泄漏到正文
        ans_unclosed, think_unclosed = split_thinking_text("<think>只思考了一半")
        self.assertEqual(ans_unclosed, "")
        self.assertEqual(think_unclosed, "只思考了一半")

    def test_sse_reasoning_content_and_inline_think_tags_end_to_end(self):
        # 1) DeepSeek-R1 独立 reasoning_content 字段 + max_tokens=2048
        self.store.settings["api_model"] = "deepseek-reasoner"
        self.srv.post_mode = "sse"
        self.srv.sse_frames = [
            {"model": "deepseek-reasoner", "choices": [{"delta": {"reasoning_content": "先理解用户情绪，"}}]},
            {"choices": [{"delta": {"reasoning_content": "准备温柔安慰。"}}]},
            {"choices": [{"delta": {"content": "辛苦你啦，"}}]},
            {"choices": [{"delta": {"content": "快歇一会儿吧♪\n<miku_gesture>nod</miku_gesture>"}}]},
        ]
        res, deltas = _send_and_wait(self.bridge, "chat", "今天加班好累")
        self.assertTrue(res["ok"])
        req_body = self.srv.post_requests[-1]["body"]
        self.assertEqual(req_body["max_tokens"], API_REASONING_MAX_TOKENS)
        self.assertEqual(req_body["temperature"], 0.75)
        self.assertEqual(res["thinking"], "先理解用户情绪，准备温柔安慰。")
        self.assertEqual(res["text"], "辛苦你啦，快歇一会儿吧♪")
        self.assertEqual(res["gesture"], "nod")

        thinking_events = [d for d in deltas if d["phase"] == "thinking"]
        answer_events = [d for d in deltas if d["phase"] == "answer"]
        self.assertGreaterEqual(len(thinking_events), 2)
        self.assertGreaterEqual(len(answer_events), 2)
        self.assertLess(thinking_events[0]["thinking_chars"], thinking_events[-1]["thinking_chars"])
        self.assertEqual(thinking_events[-1]["thinking_chars"], len(res["thinking"]))
        for ev in answer_events:
            self.assertNotIn("先理解", ev["text"])
            self.assertEqual(ev["thinking_chars"], len(res["thinking"]))

        # 2) QwQ / Ollama 内嵌跨 chunk <think>...</think>
        self.store.settings["api_model"] = "qwq-32b"
        self.srv.sse_frames = [
            {"model": "qwq-32b", "choices": [{"delta": {"content": "<t"}}]},
            {"choices": [{"delta": {"content": "hink>一步两步"}}]},
            {"choices": [{"delta": {"content": "</th"}}]},
            {"choices": [{"delta": {"content": "ink>\n\n答复来啦♪"}}]},
        ]
        res_qwq, deltas_qwq = _send_and_wait(self.bridge, "chat", "测一下 QwQ")
        self.assertTrue(res_qwq["ok"])
        self.assertEqual(self.srv.post_requests[-1]["body"]["max_tokens"], API_REASONING_MAX_TOKENS)
        self.assertEqual(res_qwq["thinking"], "一步两步")
        self.assertEqual(res_qwq["text"], "答复来啦♪")
        for ev in deltas_qwq:
            self.assertNotIn("<think", ev["text"])
            self.assertNotIn("</think", ev["text"])
            self.assertNotIn("一步两步", ev["text"])
        self.assertTrue(any(ev["phase"] == "thinking" and ev["thinking_chars"] == 4 for ev in deltas_qwq))
        self.assertEqual(deltas_qwq[-1]["phase"], "answer")
        self.assertEqual(deltas_qwq[-1]["text"], "答复来啦♪")

        # 3) 非流式 JSON 响应同时支持 reasoning_content 与 <think> 剥离
        self.store.settings["api_stream"] = False
        self.srv.post_mode = "json"
        self.srv.json_message = {
            "role": "assistant",
            "reasoning_content": "非流式思维链",
            "content": "<think>内嵌补充</think>\n纯净正文♪",
        }
        res_json, _ = _send_and_wait(self.bridge, "chat", "非流式推理")
        self.assertTrue(res_json["ok"])
        self.assertEqual(res_json["text"], "纯净正文♪")
        self.assertIn("非流式思维链", res_json["thinking"])
        self.assertIn("内嵌补充", res_json["thinking"])
        self.assertNotIn("<think", res_json["text"])

    def test_openai_o_series_uses_max_completion_tokens_and_omits_temperature(self):
        self.store.settings["api_model"] = "o3-mini"
        self.store.settings["api_stream"] = False
        self.srv.post_mode = "json"
        self.srv.json_message = {"role": "assistant", "content": "o3-mini 正常回复♪"}

        res, _ = _send_and_wait(self.bridge, "chat", "你好 o3")
        self.assertTrue(res["ok"])
        body = self.srv.post_requests[-1]["body"]
        self.assertEqual(body.get("max_completion_tokens"), API_REASONING_MAX_TOKENS)
        self.assertNotIn("max_tokens", body)
        self.assertNotIn("temperature", body)

        # 普通模型仍保留 max_tokens=512 与 temperature=0.75
        self.store.settings["api_model"] = "deepseek-chat"
        res_normal, _ = _send_and_wait(self.bridge, "chat", "普通模型")
        self.assertTrue(res_normal["ok"])
        body_norm = self.srv.post_requests[-1]["body"]
        self.assertEqual(body_norm.get("max_tokens"), API_DEFAULT_MAX_TOKENS)
        self.assertEqual(body_norm.get("temperature"), 0.75)
        self.assertNotIn("max_completion_tokens", body_norm)

    def test_vision_multimodal_messages_and_merge_consecutive_roles(self):
        b64 = _tiny_png_b64()
        # 1) 校验图片安全清洗（拦截非法 MIME、损坏 base64、超限大小）
        sanitized = _sanitize_vision_images([
            {"mime": "image/png", "data_b64": b64, "name": "ok.png"},
            {"mime": "image/jpg", "data_b64": b64, "name": "jpg_alias.jpg"},
            {"mime": "application/pdf", "data_b64": b64, "name": "evil.pdf"},
            {"mime": "image/png", "data_b64": "not!!valid!!b64", "name": "broken.png"},
        ])
        self.assertEqual(len(sanitized), 2)
        self.assertEqual([x["mime"] for x in sanitized], ["image/png", "image/jpeg"])

        # 2) _merge_consecutive_roles 完美兼容 str + list / list + str / list + list，绝不 TypeError
        img_part = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
        merged = _merge_consecutive_roles([
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "前面一句话"},
            {"role": "user", "content": [{"type": "text", "text": "看看图"}, img_part]},
            {"role": "user", "content": "还有补充"},
            {"role": "assistant", "content": "收到啦"},
        ])
        self.assertEqual([m["role"] for m in merged], ["system", "user", "assistant"])
        self.assertIsInstance(merged[1]["content"], list)
        self.assertEqual(merged[1]["content"][0], {"type": "text", "text": "前面一句话\n看看图"})
        self.assertEqual(merged[1]["content"][1], img_part)
        self.assertEqual(merged[1]["content"][2], {"type": "text", "text": "还有补充"})

        # 3) _build_api_messages 与 Bridge.send(..., images=...) 端到端发图协议
        built = _build_api_messages(
            "sys",
            [{"role": "user", "content": "旧消息"}],
            "这张图好看吗？",
            images=[{"mime": "image/png", "data_b64": b64, "name": "pic.png"}],
        )
        self.assertEqual(len(built), 2)
        self.assertIsInstance(built[1]["content"], list)
        self.assertEqual(built[1]["content"][1]["type"], "image_url")
        self.assertTrue(built[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))

        self.store.append("user", "先发一条纯文字历史")
        self.store.settings["api_stream"] = False
        self.srv.post_mode = "json"
        self.srv.json_message = {"role": "assistant", "content": "这张小图配色真清爽呀♪"}
        res_vis, _ = _send_and_wait(
            self.bridge,
            "chat",
            "帮我看看这张图",
            images=[{"mime": "image/png", "data_b64": b64, "name": "test.png"}],
        )
        self.assertTrue(res_vis["ok"])
        sent_msgs = self.srv.post_requests[-1]["body"]["messages"]
        last_user = sent_msgs[-1]
        self.assertEqual(last_user["role"], "user")
        self.assertIsInstance(last_user["content"], list)
        self.assertTrue(any(p.get("type") == "image_url" for p in last_user["content"]))

    def test_fetch_available_models_success_proxy_bypass_and_security_guards(self):
        # 1) 端点推导
        self.assertEqual(resolve_models_url("https://api.deepseek.com"), "https://api.deepseek.com/v1/models")
        self.assertEqual(resolve_models_url("https://api.deepseek.com/v1/"), "https://api.deepseek.com/v1/models")
        self.assertEqual(
            resolve_models_url("https://api.deepseek.com/v1/chat/completions"),
            "https://api.deepseek.com/v1/models",
        )
        self.assertEqual(resolve_models_url("http://127.0.0.1:11434/v1"), "http://127.0.0.1:11434/v1/models")
        self.assertEqual(resolve_models_url("file:///C:/Windows/win.ini"), "")

        # 2) 成功拉取（去重排序 + 绕过死端口系统代理）
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "http_proxy": "http://127.0.0.1:1"}):
            ok, models, msg = fetch_available_models(self.srv.base_url, "sk-local-test")
        self.assertTrue(ok, msg=msg)
        self.assertEqual(models, ["deepseek-chat", "deepseek-reasoner", "gpt-4o-mini"])
        self.assertEqual(self.srv.get_requests[-1]["path"], "/v1/models")
        self.assertEqual(self.srv.get_requests[-1]["auth"], "Bearer sk-local-test")

        # 3) 本地空 Key 允许且不发 Authorization 头
        ok_local, models_local, _ = fetch_available_models(self.srv.base_url, "")
        self.assertTrue(ok_local)
        self.assertEqual(len(models_local), 3)
        self.assertIsNone(self.srv.get_requests[-1]["auth"])

        # 4) 安全拦截：非法协议 / dpapi: 密文 / 公网明文 http
        with patch.object(desktop_connection, "_open_url", side_effect=AssertionError("安全拦截不应发请求")):
            ok_file, _, err_file = fetch_available_models("file:///etc/passwd", "sk-1")
            self.assertFalse(ok_file)
            self.assertIn("http", err_file)

            ok_dpapi, _, err_dpapi = fetch_available_models("https://api.example.com/v1", "dpapi:ZmFrZQ==")
            self.assertFalse(ok_dpapi)
            self.assertIn("其他电脑", err_dpapi)

            ok_http, _, err_http = fetch_available_models("http://api.example.com/v1", "sk-secret")
            self.assertFalse(ok_http)
            self.assertIn("https://", err_http)
            self.assertNotIn("sk-secret", err_http)

        # 5) HTTP 401 不泄漏密钥 & 超 2MB 上限保护
        self.srv.models_status = 401
        self.srv.models_payload = {"error": "unauthorized"}
        ok_401, _, err_401 = fetch_available_models(self.srv.base_url, "sk-must-not-leak")
        self.assertFalse(ok_401)
        self.assertIn("401", err_401)
        self.assertNotIn("sk-must-not-leak", err_401)

        self.srv.models_status = 200
        self.srv.models_payload = b'{"data":[{"id":"' + (b"X" * (2 * 1024 * 1024 + 4096)) + b'"}]}'
        ok_big, _, err_big = fetch_available_models(self.srv.base_url, "")
        self.assertFalse(ok_big)
        self.assertIn("2 MB", err_big)

    def test_bridge_offline_companion_routing_and_strict_compatibility(self):
        # 1) 三项全空 + 正常模式(offline=False)：chat & proactive 平滑走零 API 离线轻陪伴；status/probe 仍报 ok=False
        empty_store = Store(self.tmp_dir / "empty_data")
        empty_store.settings.update(chat_backend="api", api_base_url="", api_key="", api_model="")
        bridge = Bridge(empty_store, offline=False)
        self.addCleanup(bridge.stop)

        res_status, _ = _send_and_wait(bridge, "status")
        self.assertFalse(res_status["ok"])
        self.assertIn("陪伴设置", res_status["error"])

        res_probe, _ = _send_and_wait(bridge, "probe")
        self.assertFalse(res_probe["ok"])

        res_chat, _ = _send_and_wait(bridge, "chat", "早安呀 Miku")
        self.assertTrue(res_chat["ok"])
        self.assertTrue(res_chat.get("offline"))
        self.assertTrue(res_chat["text"])
        self.assertEqual(res_chat["gesture"], "greet")

        res_pro, _ = _send_and_wait(bridge, "proactive", context={"event": "return"})
        self.assertTrue(res_pro["ok"])
        self.assertTrue(res_pro.get("offline"))
        self.assertEqual(res_pro["actions"], [])

        # 2) 配置填了一半（如只填了 URL 或只填了 Key）必须依然 ok=False 精准报错，绝不误走离线轻陪伴
        empty_store.settings["api_base_url"] = "https://api.deepseek.com/v1"
        res_half, _ = _send_and_wait(bridge, "chat", "你好")
        self.assertFalse(res_half["ok"])
        self.assertNotIn("offline", res_half)

        # 3) 显式 offline=True, offline_companion=True 可开启离线轻陪伴；默认 offline=True 保持既有断连单测契约
        empty_store.settings["api_base_url"] = ""
        bridge_off_on = Bridge(empty_store, offline=True, offline_companion=True)
        self.addCleanup(bridge_off_on.stop)
        res_off_chat, _ = _send_and_wait(bridge_off_on, "chat", "抽张今日花笺")
        self.assertTrue(res_off_chat["ok"])
        self.assertTrue(res_off_chat.get("offline"))
        self.assertEqual(res_off_chat.get("action_proposal"), {"type": "draw_lot"})

        bridge_off_legacy = Bridge(empty_store, offline=True)
        self.addCleanup(bridge_off_legacy.stop)
        res_legacy, _ = _send_and_wait(bridge_off_legacy, "chat", "断连兼容测试")
        self.assertFalse(res_legacy["ok"])


class ChatActionsWave2Tests(unittest.TestCase):
    """覆盖 chat_actions 新增的 4 个安全轻指令、非法值拦截、卡片摘要与自然语言兜底识别。"""

    def test_four_new_whitelist_actions_and_illegal_value_rejection(self):
        self.assertIn("change_skin", ACTION_PROMPT)
        self.assertIn("play_ambient", ACTION_PROMPT)
        self.assertIn("draw_lot", ACTION_PROMPT)
        self.assertIn("journal_add", ACTION_PROMPT)

        # 1) change_skin
        for skin in ("auto", "kimono", "pajama", " PAJAMA "):
            raw = f'换好啦♪\n<miku_action>{{"type":"change_skin","skin":"{skin}"}}</miku_action>'
            clean, prop = extract_action_proposal(raw)
            self.assertEqual(clean.strip(), "换好啦♪")
            self.assertEqual(prop, {"type": "change_skin", "skin": skin.strip().lower()})
            title, detail, btn = describe_proposal(prop)
            self.assertTrue(title and detail and btn)
        for bad_skin in ("", "bikini", "hanfu", 123, None):
            self.assertIsNone(validate_action_proposal({"type": "change_skin", "skin": bad_skin}))

        # 2) play_ambient
        for mode in ("off", "rain", "wind", "study", "auto_weather"):
            prop = validate_action_proposal({"type": "play_ambient", "mode": mode})
            self.assertEqual(prop, {"type": "play_ambient", "mode": mode})
            title, detail, btn = describe_proposal(prop)
            self.assertTrue(title and detail and btn)
        for bad_mode in ("", "ocean", "thunder", 0, None):
            self.assertIsNone(validate_action_proposal({"type": "play_ambient", "mode": bad_mode}))

        # 3) draw_lot
        clean_lot, prop_lot = extract_action_proposal('来看看今日签文♪\n<miku_action>{"type":"draw_lot"}</miku_action>')
        self.assertEqual(clean_lot.strip(), "来看看今日签文♪")
        self.assertEqual(prop_lot, {"type": "draw_lot"})
        self.assertTrue(all(describe_proposal(prop_lot)))

        # 4) journal_add（清洗控制字符 + 200 字截断 + 空值拒绝）
        long_note = "  我最喜欢\n\t冰镇抹茶拿铁  " + "呀" * 240
        prop_j = validate_action_proposal({"type": "journal_add", "text": long_note})
        self.assertIsNotNone(prop_j)
        self.assertEqual(prop_j["type"], "journal_add")
        self.assertLessEqual(len(prop_j["text"]), 200)
        self.assertNotIn("\n", prop_j["text"])
        self.assertNotIn("\t", prop_j["text"])
        self.assertTrue(all(describe_proposal(prop_j)))

        for bad_text in ("", "   \n\t ", 123, None):
            self.assertIsNone(validate_action_proposal({"type": "journal_add", "text": bad_text}))

    def test_natural_language_fallback_intent_detectors(self):
        # 换装
        self.assertEqual(detect_skin_intent("换回睡衣吧"), {"type": "change_skin", "skin": "pajama"})
        self.assertEqual(detect_skin_intent("切到花间汉服"), {"type": "change_skin", "skin": "kimono"})
        self.assertEqual(detect_skin_intent("恢复自动换装"), {"type": "change_skin", "skin": "auto"})
        self.assertIsNone(detect_skin_intent("今天汉服真好看"))
        self.assertIsNone(detect_skin_intent("别换睡衣了"))

        # 白噪音（绝不误伤普通天气聊天）
        self.assertEqual(detect_ambient_intent("放点雨声白噪音"), {"type": "play_ambient", "mode": "rain"})
        self.assertEqual(detect_ambient_intent("开微风白噪音"), {"type": "play_ambient", "mode": "wind"})
        self.assertEqual(detect_ambient_intent("打开书房白噪音"), {"type": "play_ambient", "mode": "study"})
        self.assertEqual(detect_ambient_intent("白噪音跟随天气"), {"type": "play_ambient", "mode": "auto_weather"})
        self.assertEqual(detect_ambient_intent("关掉雨声吧"), {"type": "play_ambient", "mode": "off"})
        self.assertIsNone(detect_ambient_intent("外面下雨了，记得带伞"))
        self.assertIsNone(detect_ambient_intent("今天风好大呀"))

        # 抽花笺
        self.assertEqual(detect_draw_lot_intent("抽张今日花笺"), {"type": "draw_lot"})
        self.assertEqual(detect_draw_lot_intent("来一签吧"), {"type": "draw_lot"})
        self.assertIsNone(detect_draw_lot_intent("今天抽过签了"))
        self.assertIsNone(detect_draw_lot_intent("不想抽签"))

        # 记手账
        self.assertEqual(
            detect_journal_intent("记住我周末要去爬山"),
            {"type": "journal_add", "text": "我周末要去爬山"},
        )
        self.assertEqual(
            detect_journal_intent("帮我把下周二开会写进手账"),
            {"type": "journal_add", "text": "下周二开会"},
        )
        self.assertIsNone(detect_journal_intent("你还记得我喜欢什么吗？"))
        self.assertIsNone(detect_journal_intent("别记下来哦"))

        # 专注
        self.assertEqual(
            detect_focus_intent("帮我开个半小时专注"),
            {"type": "focus_start", "minutes": 30, "label": ""},
        )
        self.assertIsNone(detect_focus_intent("刚完成 25 分钟专注好爽"))


if __name__ == "__main__":
    unittest.main()

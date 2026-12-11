"""Wave 3B 单元测试：BM25 表情包检索引擎、通用 OpenAI API 全栈补齐、SSE 流式与网络异常全矩阵。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import select
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from chat_quote import build_archive_quote
import chat_history
import desktop_connection
from desktop_connection import (
    Bridge,
    _is_local_url,
    _merge_consecutive_roles,
    _split_reply_bubbles,
    _visible_stream_text,
    resolve_chat_completions_url,
    validate_api_config,
)
import desktop_memory
from settings_store import Store
import sticker_engine
from sticker_engine import StickerEngine, should_offer_sticker


# 最小合法 1x1 RGBA PNG 字节，替代上百次 QImage.save() 磁盘编码开销
_MIN_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\xdac\x88yx"
    b"\xed?\x00\x06\xc3\x03\x13\x85\x90m\x8e\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_png(path: Path, color: str = "#5ce1d6") -> Path:
    path.write_bytes(_MIN_PNG)
    return path


class _FastThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _ControllableMockServer:
    """支持 JSON、SSE 流式、超限 2MB、卡顿取消与全 HTTP/断网异常矩阵的本地测试服务端。"""

    def __init__(self):
        self.requests: list[dict] = []
        self.mode = "json"
        self.status_code = 200
        self.reply_text = "你好呀♪"
        self.sse_chunks: list[str] = []
        self.delay_seconds = 0.0
        self.delay_event = threading.Event()
        self.hold_event = threading.Event()
        self.first_chunk_sent = threading.Event()
        self.handler_done = threading.Event()
        self.raw_body = b""
        self.oversize_bytes = 0
        self.chunked_oversize_bytes = 0
        self.server = _FastThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def reset(self):
        """在每个用例开始前重置状态，实现类级共享服务端与用例级 100% 隔离。"""
        self.release_waits()
        self.requests.clear()
        self.mode = "json"
        self.status_code = 200
        self.reply_text = "你好呀♪"
        self.sse_chunks = []
        self.delay_seconds = 0.0
        self.delay_event.clear()
        self.hold_event.clear()
        self.first_chunk_sent.clear()
        self.handler_done.clear()
        self.raw_body = b""
        self.oversize_bytes = 0
        self.chunked_oversize_bytes = 0

    def release_waits(self):
        self.delay_event.set()
        self.hold_event.set()

    def close(self):
        self.release_waits()
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self):
        ctrl = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    body = {}
                ctrl.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "auth": self.headers.get("Authorization"),
                    "body": body,
                })

                mode = ctrl.mode
                delay = ctrl.delay_seconds
                status_code = ctrl.status_code
                reply_text = ctrl.reply_text
                sse_chunks = list(ctrl.sse_chunks)

                # 所有响应显式关闭连接，消除本地 HTTP/1.1 keep-alive 停滞
                self.close_connection = True

                if delay > 0:
                    ctrl.delay_event.wait(timeout=delay)

                if mode == "http_error":
                    payload = json.dumps({"error": {"message": "mock_err"}}).encode("utf-8")
                    self.send_response(status_code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except OSError:
                        pass
                    return

                if mode == "drop_connection":
                    return

                if mode == "truncated_json":
                    payload = b'{"id":"1","choices":[{"message":{"content":"\xe4\xbd\xa0\xe5\xa5\xbd'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except OSError:
                        pass
                    return

                if mode == "empty_choices":
                    payload = json.dumps({"id": "1", "model": body.get("model", "m"), "choices": []}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except OSError:
                        pass
                    return

                if mode == "oversize_json":
                    pad = "A" * (ctrl.oversize_bytes or (2 * 1024 * 1024 + 4096))
                    payload = json.dumps(
                        {"model": "m", "choices": [{"message": {"role": "assistant", "content": pad}}]}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except OSError:
                        pass
                    return

                if mode == "oversize_no_cl":
                    pad = "B" * (ctrl.chunked_oversize_bytes or (2 * 1024 * 1024 + 4096))
                    payload = json.dumps(
                        {"model": "m", "choices": [{"message": {"role": "assistant", "content": pad}}]}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        for i in range(0, len(payload), 65536):
                            self.wfile.write(payload[i : i + 65536])
                            self.wfile.flush()
                    except OSError:
                        pass
                    return

                if mode == "oversize_sse":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    block = "C" * 32768
                    line = (
                        "data: "
                        + json.dumps({"model": "sse-m", "choices": [{"delta": {"content": block}}]})
                        + "\n\n"
                    ).encode("utf-8")
                    try:
                        for _ in range(90):  # ~2.9 MB
                            self.wfile.write(line)
                            self.wfile.flush()
                    except OSError:
                        pass
                    return

                if mode == "truncated_sse":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(b'data: {"choices":[{"delta":{"content":"broken\n\n')
                        self.wfile.flush()
                    except OSError:
                        pass
                    return

                if mode == "sse":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    mdl = body.get("model", "sse-model")
                    try:
                        for idx, piece in enumerate(sse_chunks):
                            frame = {
                                "id": "chatcmpl-sse",
                                "model": mdl,
                                "choices": [{"index": 0, "delta": {"content": piece}}],
                            }
                            self.wfile.write(
                                ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")
                            )
                            self.wfile.flush()
                            if idx == 0:
                                ctrl.first_chunk_sent.set()
                            time.sleep(0.003)
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                    return

                if mode == "sse_hold":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    mdl = body.get("model", "sse-hold-model")
                    try:
                        first = {
                            "id": "chatcmpl-hold",
                            "model": mdl,
                            "choices": [{"index": 0, "delta": {"content": "先说一半…"}}],
                        }
                        self.wfile.write(
                            ("data: " + json.dumps(first, ensure_ascii=False) + "\n\n").encode("utf-8")
                        )
                        self.wfile.flush()
                        ctrl.first_chunk_sent.set()
                        # 等待放行信号或感知客户端主动发送 FIN 断流，避免 Windows 下取消等待满 8s
                        deadline = time.monotonic() + 8.0
                        while not ctrl.hold_event.is_set() and time.monotonic() < deadline:
                            try:
                                readable, _, _ = select.select([self.connection], [], [], 0.02)
                                if readable:
                                    peek = self.connection.recv(1, socket.MSG_PEEK)
                                    if not peek:
                                        break
                            except OSError:
                                break
                        second = {
                            "id": "chatcmpl-hold",
                            "model": mdl,
                            "choices": [{"index": 0, "delta": {"content": "后半句"}}],
                        }
                        self.wfile.write(
                            ("data: " + json.dumps(second, ensure_ascii=False) + "\n\n").encode("utf-8")
                        )
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                    finally:
                        ctrl.handler_done.set()
                    return

                # 默认：普通 JSON 响应（用于验证 SSE -> JSON 自动降级以及非流式模式）
                reply = {
                    "id": "chatcmpl-json",
                    "model": body.get("model", "mock-model"),
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": reply_text}}
                    ],
                }
                payload = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, format, *args):
                return

        return Handler


def _send_and_wait(bridge: Bridge, kind: str, text: str = "", context=None, *, archive_quote=None, timeout_ms: int = 6000):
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
    started = bridge.send(kind, text, context=context, archive_quote=archive_quote)
    assert started, "bridge.send 返回 False"
    loop.exec()
    timer.stop()
    bridge.result.disconnect(_on_res)
    bridge.stream_delta.disconnect(_on_delta)
    assert len(got) == 1, f"{kind} 未收到回调（got={got}）"
    return got[0], deltas


class StickerEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _build_pack(self, root: Path, files_meta: dict, extra_rules: dict | None = None) -> Path:
        pack = root / "stickers"
        pack.mkdir(parents=True, exist_ok=True)
        for fname in files_meta:
            _make_png(pack / fname)
        rules = {
            "enabled": True,
            "default_probability": 100,
            "default_cooldown_minutes": 15,
            "min_interval_seconds": 0,
            "max_candidates": 40,
            "files": files_meta,
        }
        if extra_rules:
            rules.update(extra_rules)
        (pack / "规则.json").write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
        return pack

    def test_mtime_cache_hits_and_rebuilds_on_dir_or_rules_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = self._build_pack(
                Path(tmp),
                {
                    "早呀.png": {"keywords": ["早安", "早上好"], "description": "笑着道早安"},
                    "抱一下.png": {"keywords": ["拥抱", "安慰"], "description": "温柔安慰"},
                },
            )
            engine = StickerEngine(rng=random.Random(42))
            with patch.object(sticker_engine.os, "scandir", wraps=os.scandir) as mock_scandir:
                for _ in range(5):
                    offer = engine.search_candidates(pack, "早上好")
                    self.assertEqual(len(offer.candidates), 2)
                self.assertEqual(engine.rebuild_count, 1)
                self.assertEqual(mock_scandir.call_count, 1)

                # 修改 规则.json 并推进 mtime，应触发重建并立即生效
                rules_path = pack / "规则.json"
                data = json.loads(rules_path.read_text(encoding="utf-8"))
                data["files"]["抱一下.png"]["enabled"] = False
                rules_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                st = rules_path.stat()
                os.utime(rules_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

                offer2 = engine.search_candidates(pack, "抱抱安慰")
                self.assertEqual(engine.rebuild_count, 2)
                self.assertEqual(mock_scandir.call_count, 2)
                self.assertEqual([c.entry.name for c in offer2.candidates], ["早呀.png"])

                # 目录新增图片并推进目录 mtime，应触发重建并纳入新图
                _make_png(pack / "庆祝一下.png")
                dir_st = pack.stat()
                os.utime(pack, ns=(dir_st.st_atime_ns, dir_st.st_mtime_ns + 5_000_000_000))
                offer3 = engine.search_candidates(pack, "庆祝一下")
                self.assertEqual(engine.rebuild_count, 3)
                self.assertIn("庆祝一下.png", [c.entry.name for c in offer3.candidates])

    def test_chinese_bigram_bm25_and_emotion_cluster_recall_on_large_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            files_meta = {
                "电量见底.png": {"keywords": ["没电", "心累", "累了", "摆烂"], "description": "精力耗尽想歇一歇再继续"},
                "辛苦了.png": {"keywords": ["辛苦", "劳累", "加完班", "忙了一整天"], "description": "忙完一段工作后肯定对方付出"},
                "抱一下.png": {"keywords": ["拥抱", "抱抱", "安慰"], "description": "对方不顺或疲惫时张开双臂安慰"},
                "恭喜呀.png": {"keywords": ["恭喜", "祝贺", "上岸", "录取", "考试通过"], "description": "祝贺对方获奖录取或顺利上岸"},
                "下雨啦.png": {"keywords": ["下雨", "带伞", "雨天", "雨伞"], "description": "聊到下雨出行提醒记得带伞"},
                "唱给你听.png": {"keywords": ["唱歌", "点歌", "听歌"], "description": "聊到音乐舞台想一起听歌"},
            }
            # 注入 120 个无关干扰项，模拟真实 150 图库
            for idx in range(120):
                files_meta[f"日常杂项{idx:03d}.png"] = {
                    "keywords": [f"杂项词{idx}", "普通日常"],
                    "description": f"普通静态占位图片编号{idx}",
                }
            pack = self._build_pack(Path(tmp), files_meta)
            engine = StickerEngine(rng=random.Random(7))

            # 长句自然表达：旧版整句连续子串匹配几乎 0 命中，BM25 + 情绪簇应把核心表情排进前列
            offer_tired = engine.search_candidates(
                pack,
                "今天在公司改了一整天方案压力山大整个人都要崩溃了，好想充会儿电歇一歇",
                limit=18,
            )
            self.assertEqual(len(offer_tired.candidates), 18)
            top5_tired = [c.entry.name for c in offer_tired.candidates[:5]]
            self.assertTrue(
                any(name in top5_tired for name in ("电量见底.png", "辛苦了.png", "抱一下.png")),
                f"疲惫长句未召回预期表情，实际 Top5={top5_tired}",
            )

            offer_exam = engine.search_candidates(pack, "刚刚查到成绩啦！研究生复试终于顺利上岸拿到录取通知了！", limit=18)
            top3_exam = [c.entry.name for c in offer_exam.candidates[:3]]
            self.assertIn("恭喜呀.png", top3_exam)

            offer_rain = engine.search_candidates(pack, "窗外哗啦啦下大雨，出门忘了带雨伞怎么办", limit=18)
            top3_rain = [c.entry.name for c in offer_rain.candidates[:3]]
            self.assertIn("下雨啦.png", top3_rain)

            # Prompt 体积受控且使用短 ID
            prompt = offer_rain.build_prompt()
            self.assertIn("#01 ", prompt)
            self.assertLess(len(prompt), 2400)

    def test_rules_json_disabled_cooldown_probability_and_thread_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            now_box = [1000.0]
            pack = self._build_pack(
                Path(tmp),
                {
                    "早呀.png": {"keywords": ["早安"], "description": "道早安", "cooldown_minutes": 10},
                    "隐藏禁用.png": {"enabled": False, "keywords": ["早安"], "description": "单图禁用"},
                    "列表禁用.png": {"keywords": ["早安"], "description": "顶部禁用列表"},
                    "零概率.png": {"keywords": ["早安"], "probability": 0},
                    "半概率.png": {"keywords": ["早安"], "probability": 50, "cooldown_minutes": 0},
                },
                extra_rules={"disabled": ["列表禁用.png"], "min_interval_seconds": 30},
            )
            engine = StickerEngine(clock=lambda: now_box[0], rng=random.Random(123))

            offer = engine.search_candidates(pack, "早安")
            names = [c.entry.name for c in offer.candidates]
            self.assertEqual(sorted(names), ["半概率.png", "早呀.png"])

            # 标记早呀.png 已发送：立即触发 min_interval_seconds=30 全局冷却
            early_entry = offer.resolve("早呀.png")
            assert early_entry is not None
            engine.mark_used(early_entry)
            self.assertEqual(engine.search_candidates(pack, "早安").candidates, ())

            # 推进 40 秒：全局间隔解除，但 早呀.png 仍在 10 分钟单图冷却内
            now_box[0] += 40.0
            offer_after = engine.search_candidates(pack, "早安")
            self.assertEqual([c.entry.name for c in offer_after.candidates], ["半概率.png"])

            # 推进超过 10 分钟：早呀.png 重新可用
            now_box[0] += 600.0
            offer_ready = engine.search_candidates(pack, "早安")
            self.assertIn("早呀.png", [c.entry.name for c in offer_ready.candidates])

            # 验证概率门控（probability=50 多次抽取既有命中也有跳过）
            hits = 0
            for _ in range(40):
                _, chosen = engine.extract_and_resolve(
                    "早安\n<miku_sticker>半概率.png</miku_sticker>",
                    offer_ready,
                    check_probability=True,
                    mark_used=False,
                )
                if chosen is not None:
                    hits += 1
            self.assertTrue(0 < hits < 40, f"期望概率 50% 既有命中又有跳过，实际 hits={hits}")

            # 全局 enabled=false 彻底关闭
            rules_path = pack / "规则.json"
            raw = json.loads(rules_path.read_text(encoding="utf-8"))
            raw["enabled"] = False
            rules_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            st = rules_path.stat()
            os.utime(rules_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
            self.assertEqual(engine.search_candidates(pack, "早安").candidates, ())

            # 用户明确要求纯文字时拒绝供给
            self.assertFalse(should_offer_sticker("这次纯文字回复，不要发表情包"))
            self.assertTrue(should_offer_sticker("他刚才说“别发表情包”，哈哈"))

            # 多线程并发读写冷却表无竞态崩溃
            errors = []

            def _worker(i):
                try:
                    engine.mark_used(f"img_{i % 5}.png")
                    _ = engine.recent_snapshot()
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(16)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3)
            self.assertEqual(errors, [])

    def test_short_id_filename_and_fuzzy_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = self._build_pack(
                Path(tmp),
                {
                    "早呀.png": {"keywords": ["早安", "刚起床"], "description": "早晨笑着道早安"},
                    "庆祝一下.png": {"keywords": ["庆祝", "撒花"], "description": "收到好消息撒花庆祝"},
                },
            )
            engine = StickerEngine(rng=random.Random(1))
            offer = engine.search_candidates(pack, "早上好")
            first = offer.candidates[0]
            self.assertEqual(first.short_id, "#01")

            # 1) 短 ID 多种写法
            for tag in ("#01", "01", "#1", f"#01 {first.entry.stem}"):
                clean, chosen = engine.extract_and_resolve(
                    f"早安呀！\n<miku_sticker>{tag}</miku_sticker>",
                    offer,
                    mark_used=False,
                )
                self.assertEqual(clean, "早安呀！")
                self.assertIsNotNone(chosen, msg=f"短 ID {tag} 解析失败")
                self.assertEqual(chosen.name, first.entry.name)

            # 2) 精确文件名与无后缀主名向后兼容
            for tag in ("庆祝一下.png", "庆祝一下"):
                clean, chosen = engine.extract_and_resolve(
                    f"好耶！\n<miku_sticker>{tag}</miku_sticker>",
                    offer,
                    mark_used=False,
                )
                self.assertEqual(clean, "好耶！")
                self.assertIsNotNone(chosen)
                self.assertEqual(chosen.name, "庆祝一下.png")

            # 3) 描述模糊兜底匹配
            _, chosen_fuzzy = engine.extract_and_resolve(
                "恭喜你！\n<miku_sticker>撒花庆祝</miku_sticker>",
                offer,
                mark_used=False,
            )
            self.assertIsNotNone(chosen_fuzzy)
            self.assertEqual(chosen_fuzzy.name, "庆祝一下.png")

            # 4) 不存在的乱码与未闭合标签：安全剥离且返回 None
            clean_bad, chosen_bad = engine.extract_and_resolve(
                "普通回复\n<miku_sticker>不存在的乱码xyz999</miku_sticker><miku_sticker>#01",
                offer,
                mark_used=False,
            )
            self.assertEqual(clean_bad, "普通回复")
            self.assertIsNone(chosen_bad)


class DesktopConnectionWave3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.mock_server = _ControllableMockServer()
        # 复用仅含空 ProxyHandler({}) 的本地直连 Opener，避免每次 POST 在 Windows 上重复加载系统证书库（~170ms/次）
        cls._orig_build_opener = urllib.request.build_opener
        cls._local_opener = cls._orig_build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def _cached_build_opener(cls, *handlers):
        if (
            len(handlers) == 1
            and isinstance(handlers[0], urllib.request.ProxyHandler)
            and handlers[0].proxies == {}
        ):
            return cls._local_opener
        return cls._orig_build_opener(*handlers)

    @classmethod
    def tearDownClass(cls):
        cls.mock_server.close()

    def setUp(self):
        self.mock_server.reset()
        self.opener_patch = patch.object(urllib.request, "build_opener", side_effect=self._cached_build_opener)
        self.opener_patch.start()
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp_ctx.name)
        self.store = Store(self.tmp_dir / "data")
        self.store.settings.update(
            chat_backend="api",
            api_base_url=self.mock_server.base_url,
            api_key="sk-wave3-test",
            api_model="deepseek-chat",
            api_stream=True,
        )
        self.bridge = Bridge(self.store, offline=False)

    def tearDown(self):
        self.bridge.stop()
        self.mock_server.release_waits()
        self.opener_patch.stop()
        self.tmp_ctx.cleanup()

    def test_archive_quote_full_context_and_no_duplicate_user_turn(self):
        quote = build_archive_quote(
            [
                (15, {"role": "user", "text": "上回写的那段副歌旋律你还记得吗？", "time": "2026-11-01T20:10:00"}),
                (16, {"role": "assistant", "text": "记得呀，是柔和的 Cmaj7 起手♪", "time": "2026-11-01T20:10:05"}),
            ],
            target=16,
        )
        question = "那后面接什么和弦更顺耳？"
        # 模拟 Controller.chat：发送前已将用户消息写入 store
        self.store.append("user", question, archive_quote=quote)
        self.mock_server.mode = "json"
        self.mock_server.reply_text = "接 Am7 再转 Fmaj7 会很温柔哦♪"

        res, _ = _send_and_wait(self.bridge, "chat", question, archive_quote=quote)
        self.assertTrue(res["ok"])
        sent_body = self.mock_server.requests[-1]["body"]
        self.assertEqual(sent_body["max_tokens"], 512)
        messages = sent_body["messages"]
        self.assertIn("引用历史对话", messages[0]["content"])
        user_msgs = [m for m in messages if m["role"] == "user"]
        self.assertEqual(len(user_msgs), 1, f"不应重复注入 user 消息：{user_msgs}")
        self.assertIn("Cmaj7", user_msgs[0]["content"])
        self.assertIn("选中原句", user_msgs[0]["content"])
        self.assertIn(question, user_msgs[0]["content"])

    def test_proactive_return_event_with_situation_and_no_actions(self):
        self.mock_server.mode = "json"
        self.mock_server.reply_text = (
            '欢迎回来呀，我一直在这儿陪你♪\n<miku_action>{"type":"sing_mode"}</miku_action>\n<miku_gesture>greet</miku_gesture>'
        )
        situation = "系统至少三分钟没有键鼠输入，现在恢复了输入。轻轻欢迎 Master 回来；不追问去向。"
        res, _ = _send_and_wait(
            self.bridge,
            "proactive",
            context={"event": "return", "idle_seconds": 240, "situation": situation},
        )
        self.assertTrue(res["ok"])
        self.assertNotIn("action_proposal", res)
        self.assertEqual(res["actions"], [])
        self.assertEqual(res["gesture"], "greet")
        self.assertNotIn("<miku_", res["text"])

        sent_msgs = self.mock_server.requests[-1]["body"]["messages"]
        prompt_text = sent_msgs[-1]["content"]
        self.assertIn("欢迎回来", prompt_text)
        self.assertIn(situation, prompt_text)
        self.assertIn("240 秒", prompt_text)

    def test_desktop_snapshot_and_optional_memory_recall_injected(self):
        self.bridge.desktop_snapshot = lambda: {
            "mode": "normal",
            "weather": "rain",
            "current_song": "Melt - ryo",
            "posture": "sit",
            "skin": "kimono",
            "recent_focus": "刚完成 25 分钟论文阅读",
            "today_lot": "青梅（上吉）",
        }
        self.mock_server.mode = "json"
        self.mock_server.reply_text = "外面下雨了呢，听着 Melt 刚刚好♪"

        with patch.object(
            desktop_memory.DesktopMemory,
            "recall_for_prompt",
            create=True,
            return_value="用户最喜欢初音未来的经典曲目《Melt》，平时习惯晚上读论文。",
        ):
            res, _ = _send_and_wait(self.bridge, "chat", "今天外面好凉快")

        self.assertTrue(res["ok"])
        sys_prompt = self.mock_server.requests[-1]["body"]["messages"][0]["content"]
        self.assertIn("下雨", sys_prompt)
        self.assertIn("Melt - ryo", sys_prompt)
        self.assertIn("花间汉服", sys_prompt)
        self.assertIn("论文阅读", sys_prompt)
        self.assertIn("记忆手账", sys_prompt)
        self.assertIn("《Melt》", sys_prompt)

        # 验证真实 DesktopMemory.recall_for_prompt 零 mock 端到端召回注入
        mem = desktop_memory.DesktopMemory(self.store.root)
        mem.add("我最喜欢喝冰镇抹茶拿铁")
        res_real_mem, _ = _send_and_wait(self.bridge, "chat", "下午想喝点什么好呢？抹茶拿铁怎么样")
        self.assertTrue(res_real_mem["ok"])
        sys_prompt_real = self.mock_server.requests[-1]["body"]["messages"][0]["content"]
        self.assertIn("记忆手账", sys_prompt_real)
        self.assertIn("冰镇抹茶拿铁", sys_prompt_real)

    def test_actions_gesture_segments_and_short_id_sticker(self):
        pack = self.tmp_dir / "my_pack"
        pack.mkdir()
        _make_png(pack / "庆祝一下.png")
        (pack / "规则.json").write_text(
            json.dumps(
                {"enabled": True, "files": {"庆祝一下.png": {"keywords": ["庆祝", "报告"], "description": "撒花庆祝"}}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.store.settings["sticker_dir"] = str(pack)
        self.mock_server.mode = "json"
        self.mock_server.reply_text = (
            "好呀，我记下来啦♪\n\n明早九点前我会准时提醒你提交报告的！\n"
            '<miku_action>{"type":"agenda_add","when":"2026-12-06 09:00","text":"提交报告"}</miku_action>\n'
            "<miku_gesture>wave</miku_gesture>\n"
            "<miku_sticker>#01</miku_sticker>"
        )

        res, _ = _send_and_wait(self.bridge, "chat", "明早九点提醒我提交报告，顺便庆祝一下")
        self.assertTrue(res["ok"])
        self.assertNotIn("<miku_", res["text"])
        self.assertEqual(res["gesture"], "greet")
        self.assertEqual(
            res["action_proposal"],
            {"type": "agenda_add", "when": "2026-12-06 09:00", "text": "提交报告"},
        )
        self.assertEqual(res["actions"], [res["action_proposal"]])
        self.assertEqual(len(res["segments"]), 2)
        self.assertEqual(res["sticker"]["name"], "庆祝一下.png")
        self.assertEqual(res["sticker"]["short_id"], "#01")
        self.assertEqual([p["type"] for p in res["parts"]], ["text", "text", "sticker"])

        # 验证点歌意图兜底：模型未吐 <miku_action> 但用户明确想听歌 -> 自动补全 sing_mode
        self.mock_server.reply_text = "好呀，我这就拿起麦克风唱给你听♪"
        res_sing, _ = _send_and_wait(self.bridge, "chat", "有点想听你唱歌呀")
        self.assertTrue(res_sing["ok"])
        self.assertEqual(res_sing.get("action_proposal"), {"type": "sing_mode"})

        # 已在唱歌模式时不再重复触发 sing_mode
        self.bridge.desktop_snapshot = lambda: {"mode": "sing"}
        res_already, _ = _send_and_wait(self.bridge, "chat", "我想听歌")
        self.assertTrue(res_already["ok"])
        self.assertNotIn("action_proposal", res_already)

    def test_sse_streaming_filters_partial_tags_and_falls_back_to_json(self):
        pack = self.tmp_dir / "sse_pack"
        pack.mkdir()
        _make_png(pack / "开心蹦蹦.png")
        (pack / "规则.json").write_text(
            json.dumps({"enabled": True, "files": {"开心蹦蹦.png": {"keywords": ["开心"], "description": "蹦起来开心"}}}, ensure_ascii=False),
            encoding="utf-8",
        )
        self.store.settings["sticker_dir"] = str(pack)

        # 1) 真实 SSE 流式响应，故意把控制标签拆成多个碎片发送
        self.mock_server.mode = "sse"
        self.mock_server.sse_chunks = [
            "太好啦！",
            "替你开心哦♪\n",
            "<",
            "miku_",
            "gesture>hop</miku_gesture>\n",
            "<miku_sti",
            "cker>#01</miku_sticker>",
        ]
        res, deltas = _send_and_wait(self.bridge, "chat", "我今天超级开心！")
        self.assertTrue(res["ok"])
        self.assertTrue(self.mock_server.requests[-1]["body"].get("stream"))
        self.assertGreaterEqual(len(deltas), 2)
        for ev in deltas:
            self.assertEqual(ev["type"], "stream_delta")
            self.assertNotIn("<miku", ev["text"])
            self.assertNotIn("<miku", ev["delta"])
        self.assertEqual(deltas[-1]["text"], "太好啦！替你开心哦♪")
        self.assertEqual(res["text"], "太好啦！替你开心哦♪")
        self.assertEqual(res["gesture"], "hop")
        self.assertEqual(res["sticker"]["name"], "开心蹦蹦.png")

        # 2) 平滑降级：客户端带 stream=true，服务端返回普通 JSON 也能无缝成功
        self.mock_server.mode = "json"
        self.mock_server.reply_text = "普通 JSON 降级回复也正常哦♪"
        res_fallback, deltas_fb = _send_and_wait(self.bridge, "chat", "测一下降级")
        self.assertTrue(res_fallback["ok"])
        self.assertTrue(self.mock_server.requests[-1]["body"].get("stream"))
        self.assertEqual(deltas_fb, [])
        self.assertEqual(res_fallback["text"], "普通 JSON 降级回复也正常哦♪")

        # 3) 关闭 api_stream 时请求体不携带 stream
        self.store.settings["api_stream"] = False
        res_nostream, _ = _send_and_wait(self.bridge, "chat", "非流式请求")
        self.assertTrue(res_nostream["ok"])
        self.assertNotIn("stream", self.mock_server.requests[-1]["body"])

    def test_visible_stream_text_and_bubble_splitter_edge_cases(self):
        self.assertEqual(_visible_stream_text("1 < 2 且给你比心 <3"), "1 < 2 且给你比心 <3")
        self.assertEqual(_visible_stream_text("你好呀！\n<miku_"), "你好呀！")
        self.assertEqual(_visible_stream_text("你好呀！\n<"), "你好呀！")
        self.assertEqual(_visible_stream_text("你好呀！\n</miku_st"), "你好呀！")
        long_para = (
            "今天真的辛苦你啦，忙了这么久肯定累坏了吧。"
            "先把屏幕放一放，站起来伸个懒腰喝一口温水吧。"
            "剩下的事情明天再慢慢收尾也不迟，我就在桌边安静陪着你哦♪"
        )
        bubbles = _split_reply_bubbles(long_para)
        self.assertGreaterEqual(len(bubbles), 2)
        self.assertEqual("".join(bubbles), long_para)
        code_reply = "```python\nprint('hi')\nprint('miku')\n```"
        self.assertEqual(_split_reply_bubbles(code_reply), [code_reply])

    def test_local_url_bypasses_system_proxy(self):
        self.assertTrue(_is_local_url("http://127.0.0.1:11434/v1/chat/completions"))
        self.assertTrue(_is_local_url("http://localhost:11434/v1/chat/completions"))
        self.assertTrue(_is_local_url("http://[::1]:11434/v1/chat/completions"))
        self.assertTrue(_is_local_url("http://ollama.local:11434/v1/chat/completions"))
        self.assertFalse(_is_local_url("http://127.evil.com/v1/chat/completions"))
        self.assertFalse(_is_local_url("https://api.deepseek.com/v1/chat/completions"))

        # 设置指向死端口的系统代理，本地 127.0.0.1 请求必须绕过代理直连成功
        self.mock_server.mode = "json"
        self.mock_server.reply_text = "绕过系统代理直连成功♪"
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "http_proxy": "http://127.0.0.1:1"}):
            res, _ = _send_and_wait(self.bridge, "chat", "测本地代理绕过")
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "绕过系统代理直连成功♪")

    def test_url_security_and_dpapi_cross_machine_guard(self):
        # 1) 拒绝 file:// / ftp:// 等非 http(s) 协议
        self.assertEqual(resolve_chat_completions_url("file:///C:/Windows/win.ini"), "")
        self.assertEqual(resolve_chat_completions_url("ftp://example.com/v1"), "")
        _, err_file = validate_api_config("file:///C:/Windows/win.ini", "sk-1", "m")
        self.assertIsNotNone(err_file)
        self.assertIn("http", err_file)

        # 2) 公网明文 http:// 携带 API Key 直接拦截，不发出请求且不泄露密钥
        self.store.settings.update(
            api_base_url="http://api.example.com/v1",
            api_key="sk-never-leak-me",
            api_model="gpt-4o-mini",
        )
        with patch.object(desktop_connection, "_open_url", side_effect=AssertionError("不应发起公网明文请求")):
            res_http, _ = _send_and_wait(self.bridge, "chat", "你好")
        self.assertFalse(res_http["ok"])
        self.assertIn("https://", res_http["error"])
        self.assertNotIn("sk-never-leak-me", res_http["error"])

        # 3) 跨电脑复制无法解密的 dpapi: 密文提示，不发出请求
        self.store.settings.update(
            api_base_url="https://api.example.com/v1",
            api_key="dpapi:ZmFrZS1vdGhlci1wYy1jaXBoZXI=",
            api_model="deepseek-chat",
        )
        with patch.object(desktop_connection, "_open_url", side_effect=AssertionError("不应发送未解密 dpapi 密文")):
            res_dpapi, _ = _send_and_wait(self.bridge, "chat", "你好")
        self.assertFalse(res_dpapi["ok"])
        self.assertIn("其他电脑", res_dpapi["error"])
        self.assertIn("重新填写", res_dpapi["error"])

    def test_ollama_empty_api_key_omits_authorization_header(self):
        self.store.settings["api_key"] = "   "
        self.mock_server.mode = "json"
        self.mock_server.reply_text = "本地 Ollama 回复♪"
        res, _ = _send_and_wait(self.bridge, "chat", "你好本地模型")
        self.assertTrue(res["ok"])
        self.assertIsNone(self.mock_server.requests[-1]["auth"])
        self.assertNotIn("authorization", self.mock_server.requests[-1]["headers"])

    def test_history_budget_trimming_and_same_role_merging(self):
        merged = _merge_consecutive_roles([
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "第一句"},
            {"role": "user", "content": "第二句"},
            {"role": "assistant", "content": "回复一"},
            {"role": "assistant", "content": "回复二"},
            {"role": "user", "content": "第三句"},
        ])
        self.assertEqual([m["role"] for m in merged], ["system", "user", "assistant", "user"])
        self.assertEqual(merged[1]["content"], "第一句\n第二句")
        self.assertEqual(merged[2]["content"], "回复一\n回复二")

        # 写入大量超长历史记录 + 连续同 role，确认裁剪预算生效且无相邻同 role（免去 45 次 NTFS fsync/SQLite 刷盘等待）
        def _fast_sqlite(conn, *, readonly=False):
            if not readonly:
                conn.execute("PRAGMA synchronous=OFF")

        with patch("settings_store.os.fsync"), patch.object(chat_history, "_configure_sqlite", _fast_sqlite):
            for i in range(15):
                self.store.append("user", f"旧消息{i}-" + "甲" * 600)
                self.store.append("user", f"追问{i}-" + "乙" * 200)
                self.store.append("assistant", f"旧回复{i}-" + "丙" * 600)

        self.mock_server.mode = "json"
        self.mock_server.reply_text = "收到啦♪"
        res, _ = _send_and_wait(self.bridge, "chat", "最新的一句话")
        self.assertTrue(res["ok"])
        msgs = self.mock_server.requests[-1]["body"]["messages"]
        non_sys = [m for m in msgs if m["role"] != "system"]
        total_hist_chars = sum(len(m["content"]) for m in non_sys[:-1])
        self.assertLessEqual(total_hist_chars, desktop_connection.HISTORY_CHAR_BUDGET)
        for prev, curr in zip(non_sys, non_sys[1:]):
            self.assertNotEqual(prev["role"], curr["role"], "不应存在相邻同 role 消息")
        self.assertIn("最新的一句话", non_sys[-1]["content"])

    def test_oversize_2mb_responses_aborted_safely(self):
        for mode in ("oversize_json", "oversize_no_cl", "oversize_sse"):
            with self.subTest(mode=mode):
                self.mock_server.mode = mode
                res, _ = _send_and_wait(self.bridge, "chat", f"测试超限-{mode}")
                self.assertFalse(res["ok"])
                self.assertIn("2 MB", res["error"])

    def test_cancel_aborts_in_flight_sse_and_allows_clean_followup(self):
        self.mock_server.mode = "sse_hold"
        self.mock_server.hold_event.clear()
        self.mock_server.first_chunk_sent.clear()

        results = []
        deltas = []
        self.bridge.result.connect(results.append)
        self.bridge.stream_delta.connect(deltas.append)

        self.assertTrue(self.bridge.send("chat", "长流请求"))
        self.assertTrue(self.bridge.busy)
        self.assertTrue(self.mock_server.first_chunk_sent.wait(timeout=3.0))

        # 等 Qt 事件循环收到第一帧流增量
        deadline = time.monotonic() + 2.0
        while not deltas and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(deltas)

        # 主动中断：立即释放 busy，断开底层 socket 并丢弃过时回包
        self.bridge.cancel()
        self.assertFalse(self.bridge.busy)
        self.mock_server.hold_event.set()
        self.mock_server.handler_done.wait(timeout=1.0)
        time.sleep(0.03)
        self.app.processEvents()
        self.assertEqual(results, [], "已取消请求的过期回调不应再触发 result")

        self.bridge.result.disconnect(results.append)
        self.bridge.stream_delta.disconnect(deltas.append)

        # 后续新请求正常工作
        self.mock_server.mode = "json"
        self.mock_server.reply_text = "新请求恢复正常♪"
        res_next, _ = _send_and_wait(self.bridge, "chat", "下一条消息")
        self.assertTrue(res_next["ok"])
        self.assertEqual(res_next["text"], "新请求恢复正常♪")

    def test_network_and_http_error_matrix(self):
        # 1) HTTP 状态码矩阵：401 / 404 / 429 / 500 / 502
        for code in (401, 404, 429, 500, 502):
            with self.subTest(http_code=code):
                self.mock_server.mode = "http_error"
                self.mock_server.status_code = code
                res, _ = _send_and_wait(self.bridge, "chat", f"err-{code}")
                self.assertFalse(res["ok"])
                self.assertIn(str(code), res["error"])
                self.assertNotIn("sk-wave3-test", res["error"])

        # 2) 超时
        self.mock_server.mode = "json"
        self.mock_server.delay_event.clear()
        self.mock_server.delay_seconds = 0.6
        with patch.object(desktop_connection, "API_REQUEST_TIMEOUT", 0.15):
            res_timeout, _ = _send_and_wait(self.bridge, "chat", "测试超时")
        self.mock_server.delay_seconds = 0.0
        self.mock_server.delay_event.set()
        self.assertFalse(res_timeout["ok"])
        self.assertIn("超时", res_timeout["error"])

        # 3) 服务端直接断连
        self.mock_server.mode = "drop_connection"
        res_drop, _ = _send_and_wait(self.bridge, "chat", "测试断连")
        self.assertFalse(res_drop["ok"])
        self.assertTrue(res_drop["error"])

        # 4) 截断 JSON 与截断 SSE JSON
        for bad_mode in ("truncated_json", "truncated_sse"):
            with self.subTest(bad_mode=bad_mode):
                self.mock_server.mode = bad_mode
                res_bad, _ = _send_and_wait(self.bridge, "chat", f"测试-{bad_mode}")
                self.assertFalse(res_bad["ok"])
                self.assertIn("解析", res_bad["error"])

        # 5) choices=[] 空回复
        self.mock_server.mode = "empty_choices"
        res_empty, _ = _send_and_wait(self.bridge, "chat", "测试空choices")
        self.assertFalse(res_empty["ok"])
        self.assertIn("有效回复内容", res_empty["error"])

        # 6) 端口不可达（断网 / 连接被拒）：精确注入 URLError(ConnectionRefusedError) 走完整客户端断网路径，免 Windows 2.26s TCP 重传
        refused_err = urllib.error.URLError(ConnectionRefusedError(10061, "Connection refused"))
        with patch.object(urllib.request.OpenerDirector, "open", side_effect=refused_err), \
                patch.object(urllib.request, "urlopen", side_effect=refused_err):
            res_refused, _ = _send_and_wait(self.bridge, "chat", "测试断网")
        self.assertFalse(res_refused["ok"])
        self.assertIn("无法连接", res_refused["error"])


if __name__ == "__main__":
    unittest.main()

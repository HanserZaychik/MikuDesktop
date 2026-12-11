"""验证通用对话 API 直连、QQ 音乐路径/歌单设置、去隐私默认值与陪伴设置保存闭环。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import app_paths
from chat_stickers import cache_sticker
from desktop_connection import Bridge, resolve_chat_completions_url
from settings_store import DEFAULTS, Store


class _MockOpenAIHandler(BaseHTTPRequestHandler):
    last_request = None
    next_reply_text = "你好呀，今天也要元气满满哦♪"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).last_request = {
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": body,
        }
        if self.headers.get("Authorization") == "Bearer bad-key":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":"invalid_api_key"}')
            return
        reply = {
            "id": "chatcmpl-test",
            "model": body.get("model", "mock-model"),
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": type(self).next_reply_text}}
            ],
        }
        payload = json.dumps(reply, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


class PortableSettingsAndApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_defaults_have_no_personal_hardcoded_paths(self):
        self.assertEqual(DEFAULTS["bot_root"], "")
        self.assertEqual(DEFAULTS["api_key"], "")
        self.assertEqual(DEFAULTS["qq_music_path"], "")
        self.assertEqual(DEFAULTS["qq_playlist_name"], "Miku")
        self.assertEqual(app_paths.app_root(), Path(__file__).resolve().parents[1])

    def test_resolve_chat_completions_url(self):
        self.assertEqual(
            resolve_chat_completions_url("https://api.deepseek.com"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            resolve_chat_completions_url("https://api.deepseek.com/v1/"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            resolve_chat_completions_url("https://example.com/custom/v1/chat/completions"),
            "https://example.com/custom/v1/chat/completions",
        )
        self.assertEqual(
            resolve_chat_completions_url("http://127.0.0.1:11434/v1"),
            "http://127.0.0.1:11434/v1/chat/completions",
        )

    def test_settings_store_persists_api_and_qq_music_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            store.settings.update(
                chat_backend="api",
                api_base_url="https://api.deepseek.com/v1",
                api_key="sk-test-123",
                api_model="deepseek-chat",
                api_system_prompt="温柔简短回答",
                qq_music_path=r"D:\QQMusic\QQMusic.exe",
                qq_playlist_name="初音未来",
            )
            store.save_settings()

            reloaded = Store(tmp)
            self.assertEqual(reloaded.settings["chat_backend"], "api")
            self.assertEqual(reloaded.settings["api_base_url"], "https://api.deepseek.com/v1")
            self.assertEqual(reloaded.settings["api_key"], "sk-test-123")
            self.assertEqual(reloaded.settings["api_model"], "deepseek-chat")
            self.assertEqual(reloaded.settings["qq_music_path"], r"D:\QQMusic\QQMusic.exe")
            self.assertEqual(reloaded.settings["qq_playlist_name"], "初音未来")

    def test_openai_compatible_bridge_status_probe_chat_and_auth_error(self):
        server = HTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                store = Store(tmp)
                store.settings.update(
                    chat_backend="api",
                    api_base_url=f"http://127.0.0.1:{port}/v1",
                    api_key="sk-ok",
                    api_model="deepseek-chat",
                )
                bridge = Bridge(store, offline=False)

                def _send_and_wait(kind, text=""):
                    got = []
                    loop = QEventLoop()

                    def _on_res(res):
                        got.append(res)
                        loop.quit()

                    bridge.result.connect(_on_res)
                    QTimer.singleShot(5000, loop.quit)
                    self.assertTrue(bridge.send(kind, text))
                    loop.exec()
                    bridge.result.disconnect(_on_res)
                    self.assertEqual(len(got), 1, f"{kind} 未收到回调")
                    return got[0]

                res_status = _send_and_wait("status")
                self.assertTrue(res_status["ok"])
                self.assertIn("deepseek-chat", res_status["text"])

                res_probe = _send_and_wait("probe")
                self.assertTrue(res_probe["ok"])
                self.assertEqual(res_probe["model"], "deepseek-chat")

                res_chat = _send_and_wait("chat", "你好 Miku")
                self.assertTrue(res_chat["ok"])
                self.assertIn("元气满满", res_chat["text"])
                self.assertEqual(_MockOpenAIHandler.last_request["path"], "/v1/chat/completions")
                self.assertEqual(_MockOpenAIHandler.last_request["auth"], "Bearer sk-ok")

                # 验证 401 错误返回友好提示且绝不泄漏密钥
                store.settings["api_key"] = "bad-key"
                res_err = _send_and_wait("chat", "再试一次")
                self.assertFalse(res_err["ok"])
                self.assertIn("401", res_err["error"])
                self.assertNotIn("bad-key", res_err["error"])
        finally:
            server.shutdown()
            server.server_close()

    def test_openai_compatible_bridge_attaches_sticker_from_configured_pack(self):
        server = HTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        orig_text = _MockOpenAIHandler.next_reply_text
        try:
            with tempfile.TemporaryDirectory() as tmp:
                pack = Path(tmp) / "my_stickers"
                pack.mkdir()
                img = QImage(32, 32, QImage.Format_ARGB32)
                img.fill(QColor("#5ce1d6"))
                sticker_file = pack / "早呀.png"
                self.assertTrue(img.save(str(sticker_file)))
                (pack / "规则.json").write_text(
                    json.dumps({"enabled": True, "files": {"早呀.png": {"keywords": ["早安"], "description": "道早安"}}}, ensure_ascii=False),
                    encoding="utf-8",
                )

                data_dir = Path(tmp) / "data"
                store = Store(data_dir)
                store.settings.update(
                    chat_backend="api",
                    api_base_url=f"http://127.0.0.1:{port}/v1",
                    api_key="sk-ok",
                    api_model="deepseek-chat",
                    sticker_dir=str(pack),
                )
                bridge = Bridge(store, offline=False)
                _MockOpenAIHandler.next_reply_text = "早安呀！今天也要加油哦♪\n<miku_sticker>早呀.png</miku_sticker>"

                got = []
                loop = QEventLoop()
                bridge.result.connect(lambda r: (got.append(r), loop.quit()))
                QTimer.singleShot(5000, loop.quit)
                self.assertTrue(bridge.send("chat", "早安 Miku"))
                loop.exec()
                self.assertEqual(len(got), 1)
                res = got[0]
                self.assertTrue(res["ok"])
                self.assertNotIn("<miku_sticker>", res["text"])
                self.assertEqual(len(res["parts"]), 2)
                self.assertEqual(res["parts"][1]["type"], "sticker")
                cached = cache_sticker(res["parts"][1]["path"], "", data_dir, sticker_dir=str(pack))
                self.assertIsNotNone(cached)
                self.assertTrue((data_dir / "chat_stickers" / cached).is_file())
        finally:
            _MockOpenAIHandler.next_reply_text = orig_text
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()

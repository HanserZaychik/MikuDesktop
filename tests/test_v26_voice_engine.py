"""v2.6 语音引擎与配置存储单元测试（全程 mock 网络请求，支持 offscreen 快速运行）。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import random
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

import settings_store
from settings_store import DEFAULTS, Store
import voice_engine
from voice_engine import (
    DEFAULT_FISH_TTS_MODEL,
    DEFAULT_FISH_TTS_URL,
    DEFAULT_LOCAL_TTS_URL,
    DEFAULT_OPENAI_TTS_MODEL,
    DEFAULT_OPENAI_TTS_VOICE,
    LOCAL_MOODS,
    PREVIEW_SAMPLE_TEXT,
    TTS_API_PROVIDERS,
    TTS_MODES,
    VoiceManager,
    VoicePackCatalog,
    check_local_tts_health,
    greeting_category_for_hour,
    infer_mood_for_text,
    normalize_api_tts_url,
    normalize_local_tts_url,
    prepare_tts_text,
    synthesize_api_tts,
    synthesize_local_tts,
)


class _FakeHTTPResponse:
    """模拟 urllib.request.urlopen 返回的上下文管理器响应。"""

    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_fake_controller(root: Path, *, overrides: dict | None = None, legacy_play_signature: bool = False):
    store = Store(root)
    if overrides:
        store.settings.update(overrides)
    played: list[dict] = []

    if legacy_play_signature:
        def _play_voice(path):
            played.append({"path": path})
            return 1.2
    else:
        def _play_voice(path, *, allow_in_focus=False, force_preview=False, volume=None):
            played.append({
                "path": path,
                "allow_in_focus": allow_in_focus,
                "force_preview": force_preview,
                "volume": volume,
            })
            return 1.2

    ctrl = SimpleNamespace(
        store=store,
        closing=False,
        paused=False,
        manual_hidden=False,
        speech_suppressed=False,
        active_mode="normal",
        _unsolicited_ok=True,
        play_voice=_play_voice,
        played=played,
    )
    ctrl.unsolicited_allowed = lambda: ctrl._unsolicited_ok
    return ctrl


def _create_sample_pack(assets_dir: Path) -> Path:
    pack_dir = assets_dir / "voice_pack"
    pack_dir.mkdir(parents=True, exist_ok=True)
    wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
    clips = [
        {"id": "hp_1", "category": "headpat", "file": "hp_1.wav", "text": "嘿嘿，摸头好舒服呀！", "duration_s": 1.6},
        {"id": "hp_2", "category": "headpat", "file": "hp_2.wav", "text": "头发都要被揉乱啦！", "duration_s": 1.5},
        {"id": "hp3_1", "category": "headpat_triple", "file": "hp3_1.wav", "text": "连摸三次也太偏爱我了吧！", "duration_s": 2.1},
        {"id": "gift_1", "category": "gift_daifuku", "file": "gift_1.wav", "text": "哇，是草莓大福！谢谢你！", "duration_s": 2.0},
        {"id": "greet_m", "category": "greeting_morning", "file": "greet_m.wav", "text": "早安呀，今天也要元气满满哦！", "duration_s": 2.2},
        {"id": "pomo_1", "category": "pomodoro_focus_done", "file": "pomo_1.wav", "text": "专注完成啦，起来活动一下吧！", "duration_s": 2.3},
        {"id": "missing_1", "category": "headpat", "file": "not_exist.wav", "text": "缺失文件", "duration_s": 1.0},
    ]
    for clip in clips:
        if clip["id"] != "missing_1":
            (pack_dir / clip["file"]).write_bytes(wav_bytes)
    (pack_dir / "manifest.json").write_text(
        json.dumps({"version": 1, "clips": clips}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return pack_dir


def _pump_until(app: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


class SettingsStoreVoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v26-store-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_defaults_and_validation_for_voice_fields(self):
        store = Store(self.root)
        self.assertIs(store.settings["voice_pack_enabled"], True)
        self.assertEqual(store.settings["tts_mode"], "off")
        self.assertEqual(store.settings["tts_local_url"], "http://127.0.0.1:9880")
        self.assertEqual(store.settings["tts_local_mood"], "auto")
        self.assertEqual(store.settings["tts_local_speed"], 0.98)
        self.assertEqual(store.settings["tts_api_provider"], "fish")
        self.assertEqual(store.settings["tts_api_url"], "")
        self.assertEqual(store.settings["tts_api_key"], "")
        self.assertEqual(store.settings["tts_api_model"], "")
        self.assertEqual(store.settings["tts_api_voice"], "")

        # 写入非法/越界配置，验证自动修正
        bad_payload = {
            "voice_pack_enabled": "yes",
            "tts_mode": "invalid_mode",
            "tts_local_url": 12345,
            "tts_local_mood": "angry",
            "tts_local_speed": 2.9,
            "tts_api_provider": "unknown",
            "tts_api_url": ["bad"],
            "tts_api_key": None,
            "tts_api_model": 999,
            "tts_api_voice": False,
        }
        (self.root / "settings.json").write_text(json.dumps(bad_payload), encoding="utf-8")
        reloaded = Store(self.root)
        self.assertIs(reloaded.settings["voice_pack_enabled"], True)
        self.assertEqual(reloaded.settings["tts_mode"], "off")
        self.assertEqual(reloaded.settings["tts_local_url"], DEFAULTS["tts_local_url"])
        self.assertEqual(reloaded.settings["tts_local_mood"], "auto")
        self.assertEqual(reloaded.settings["tts_local_speed"], 1.35)
        self.assertEqual(reloaded.settings["tts_api_provider"], "fish")
        self.assertEqual(reloaded.settings["tts_api_url"], "")
        self.assertEqual(reloaded.settings["tts_api_key"], "")
        self.assertEqual(reloaded.settings["tts_api_model"], "")
        self.assertEqual(reloaded.settings["tts_api_voice"], "")

        # 下界夹紧、bool 与非法字符串回退 0.98
        for raw_speed, expected in ((0.2, 0.65), (1.126, 1.13), (True, 0.98), ("fast", 0.98)):
            (self.root / "settings.json").write_text(
                json.dumps({"tts_local_speed": raw_speed}),
                encoding="utf-8",
            )
            s = Store(self.root)
            self.assertEqual(s.settings["tts_local_speed"], expected)

    def test_tts_api_key_dpapi_encryption_and_plaintext_compatibility(self):
        secret = "fish-sk-super-secret-987654"
        store = Store(self.root)
        store.settings.update(
            voice_pack_enabled=False,
            tts_mode="api",
            tts_api_provider="fish",
            tts_api_key=secret,
            tts_api_model="s2.1-pro",
            tts_api_voice="ref_miku_01",
            tts_local_speed=1.05,
        )
        store.save_settings()

        raw_disk = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
        if os.name == "nt":
            self.assertTrue(raw_disk["tts_api_key"].startswith("dpapi:"))
            self.assertNotIn(secret, raw_disk["tts_api_key"])
        # 内存中保持明文
        self.assertEqual(store.settings["tts_api_key"], secret)

        # 重新加载自动解密
        reloaded = Store(self.root)
        self.assertEqual(reloaded.settings["tts_api_key"], secret)
        self.assertIs(reloaded.settings["voice_pack_enabled"], False)
        self.assertEqual(reloaded.settings["tts_mode"], "api")
        self.assertEqual(reloaded.settings["tts_local_speed"], 1.05)

        # 兼容历史/手动写入的明文 tts_api_key
        raw_disk["tts_api_key"] = "plain-key-legacy-123"
        (self.root / "settings.json").write_text(json.dumps(raw_disk), encoding="utf-8")
        legacy = Store(self.root)
        self.assertEqual(legacy.settings["tts_api_key"], "plain-key-legacy-123")


class TextAndMoodHelpersTests(unittest.TestCase):
    def test_exported_constants(self):
        self.assertEqual(set(TTS_MODES.keys()), {"off", "local", "api"})
        self.assertEqual(set(LOCAL_MOODS.keys()), {"auto", "default", "pure", "miku", "lively", "gentle"})
        self.assertEqual(set(TTS_API_PROVIDERS.keys()), {"fish", "openai"})
        self.assertEqual(DEFAULT_LOCAL_TTS_URL, "http://127.0.0.1:9880")
        self.assertEqual(DEFAULT_FISH_TTS_URL, "https://api.fish.audio/v1/tts")
        self.assertEqual(DEFAULT_FISH_TTS_MODEL, "s2.1-pro")
        self.assertEqual(DEFAULT_OPENAI_TTS_MODEL, "tts-1")
        self.assertEqual(DEFAULT_OPENAI_TTS_VOICE, "alloy")
        self.assertTrue(PREVIEW_SAMPLE_TEXT)

    def test_prepare_tts_text_cleaning_and_truncation(self):
        # 含代码块直接跳过
        self.assertEqual(prepare_tts_text("给你代码：\n```python\nprint('hi')\n```"), "")
        # 去除 URL、Markdown、CQ 码、音符与多余空白
        dirty = "### **早安** __呀__ `Miku` ♪♫♬ [CQ:face,id=1] 看这里 https://example.com/demo?a=1 ！"
        self.assertEqual(prepare_tts_text(dirty), "早安 呀 Miku 看这里 ！")
        # 纯符号无中英文字符返回空
        self.assertEqual(prepare_tts_text("！？♪♫♬ *** ___ ### https://example.com [CQ:at,qq=1]"), "")
        # 超长按最近句末标点优雅截断
        long_text = "今天天气真好，微风轻轻吹过窗台。" + "我们一起完成今天的小目标吧！" + "这是一段非常非常长的补充说明" * 15
        cut = prepare_tts_text(long_text, max_chars=40)
        self.assertLessEqual(len(cut), 40)
        self.assertTrue(cut.endswith("！"))
        self.assertIn("我们一起完成今天的小目标吧！", cut)

    def test_infer_mood_for_text(self):
        self.assertEqual(infer_mood_for_text("普通聊天", hour=23), "gentle")
        self.assertEqual(infer_mood_for_text("好耶！谢谢抹茶大福", hour=2), "gentle")
        self.assertEqual(infer_mood_for_text("今天辛苦啦，早点休息哦", hour=15), "gentle")
        self.assertEqual(infer_mood_for_text("你好呀", hour=14, event="greeting_night"), "gentle")
        self.assertEqual(infer_mood_for_text("哇，抽到上上签啦！", hour=14), "lively")
        self.assertEqual(infer_mood_for_text("你好呀", hour=14, event="gift_daifuku"), "lively")
        self.assertEqual(infer_mood_for_text("你好呀", hour=14, event="milestone"), "lively")
        self.assertEqual(infer_mood_for_text("今天日程已经帮你记好啦。", hour=14), "default")

    def test_greeting_category_for_hour(self):
        self.assertEqual(greeting_category_for_hour(5), "greeting_morning")
        self.assertEqual(greeting_category_for_hour(11), "greeting_morning")
        self.assertEqual(greeting_category_for_hour(12), "greeting_afternoon")
        self.assertEqual(greeting_category_for_hour(17), "greeting_afternoon")
        self.assertEqual(greeting_category_for_hour(18), "greeting_evening")
        self.assertEqual(greeting_category_for_hour(22), "greeting_evening")
        self.assertEqual(greeting_category_for_hour(23), "greeting_night")
        self.assertEqual(greeting_category_for_hour(0), "greeting_night")
        self.assertEqual(greeting_category_for_hour(4), "greeting_night")


class UrlAndClientTests(unittest.TestCase):
    def test_url_normalization(self):
        self.assertEqual(normalize_local_tts_url(""), DEFAULT_LOCAL_TTS_URL)
        self.assertEqual(normalize_local_tts_url("127.0.0.1:9880/"), "http://127.0.0.1:9880")
        self.assertEqual(normalize_local_tts_url("https://localhost:9880///"), "https://localhost:9880")

        self.assertEqual(normalize_api_tts_url("fish", ""), DEFAULT_FISH_TTS_URL)
        self.assertEqual(normalize_api_tts_url("fish", "https://proxy.example/v1/tts/"), "https://proxy.example/v1/tts")

        self.assertEqual(normalize_api_tts_url("openai", ""), "")
        self.assertEqual(normalize_api_tts_url("openai", "https://api.openai.com"), "https://api.openai.com/v1/audio/speech")
        self.assertEqual(normalize_api_tts_url("openai", "https://api.openai.com/v1/"), "https://api.openai.com/v1/audio/speech")
        self.assertEqual(normalize_api_tts_url("openai", "https://custom.host/audio/speech/"), "https://custom.host/audio/speech")
        self.assertEqual(normalize_api_tts_url("openai", "http://127.0.0.1:8000/speech"), "http://127.0.0.1:8000/speech")

    def test_local_health_and_synthesize_client(self):
        health_body = json.dumps({
            "ok": True,
            "gpu": "RTX 4070",
            "gpt_weights": "models/miku_s2.ckpt",
        }).encode("utf-8")

        captured = {}

        def _fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["timeout"] = timeout
            captured["body"] = req.data
            if req.full_url.endswith("/health"):
                return _FakeHTTPResponse(health_body, 200)
            return _FakeHTTPResponse(b"RIFF\x10\x00\x00\x00WAVEfmt ", 200)

        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=_fake_urlopen):
            ok, msg, data = check_local_tts_health("127.0.0.1:9880/")
            self.assertTrue(ok)
            self.assertEqual(msg, "已连接 · RTX 4070 (miku_s2.ckpt)")
            self.assertEqual(data["gpu"], "RTX 4070")
            self.assertEqual(captured["url"], "http://127.0.0.1:9880/health")

            audio, ext = synthesize_local_tts("http://127.0.0.1:9880", "早安呀！", mood="lively", speed=1.02)
            self.assertEqual(ext, ".wav")
            self.assertTrue(audio.startswith(b"RIFF"))
            self.assertEqual(captured["url"], "http://127.0.0.1:9880/tts")
            self.assertEqual(captured["method"], "POST")
            sent = json.loads(captured["body"].decode("utf-8"))
            self.assertEqual(sent, {"text": "早安呀！", "mood": "lively", "speed": 1.02})

        # 健康检查异常绝不抛未捕获异常
        with patch.object(
            voice_engine.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
        ):
            ok, msg, data = check_local_tts_health("http://127.0.0.1:9880")
            self.assertFalse(ok)
            self.assertTrue(msg)
            self.assertEqual(data, {})

    def test_fish_audio_client_single_post_validation_and_no_key_leak(self):
        # 缺少 Reference ID 直接报错且不发请求
        with patch.object(voice_engine.urllib.request, "urlopen") as mock_open:
            with self.assertRaisesRegex(ValueError, "Reference ID"):
                synthesize_api_tts("fish", api_key="sk-fish-secret", voice="", text="测试")
            mock_open.assert_not_called()

        # 正常单次 POST 请求校验 Header 与 Body
        calls = []

        def _fake_fish_open(req, timeout=None):
            calls.append((req, timeout))
            return _FakeHTTPResponse(b"ID3\x03\x00\x00\x00mp3data", 200)

        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=_fake_fish_open):
            audio, ext = synthesize_api_tts(
                "fish",
                api_key="sk-fish-secret",
                voice="ref_miku_123",
                text="你好呀",
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(ext, ".mp3")
        self.assertTrue(audio.startswith(b"ID3"))
        req, _ = calls[0]
        self.assertEqual(req.full_url, DEFAULT_FISH_TTS_URL)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-fish-secret")
        self.assertEqual(req.get_header("Model"), DEFAULT_FISH_TTS_MODEL)
        payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(payload["reference_id"], "ref_miku_123")
        self.assertEqual(payload["format"], "mp3")
        self.assertEqual(payload["mp3_bitrate"], 128)
        self.assertIs(payload["normalize"], True)
        self.assertEqual(payload["latency"], "normal")

        # HTTP 错误时严格单次请求（绝不重试）且绝不泄露 api_key
        secret = "sk-do-not-leak-99999"
        err_stream = io.BytesIO(f'{{"error":"invalid key {secret} Bearer {secret}"}}'.encode("utf-8"))
        http_err = urllib.error.HTTPError(
            DEFAULT_FISH_TTS_URL,
            401,
            "Unauthorized",
            hdrs={},
            fp=err_stream,
        )
        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=http_err) as mock_open:
            with self.assertRaises(RuntimeError) as ctx:
                synthesize_api_tts("fish", api_key=secret, voice="ref_1", text="测试")
            self.assertEqual(mock_open.call_count, 1)
            self.assertNotIn(secret, str(ctx.exception))
            self.assertIn("401", str(ctx.exception))

    def test_openai_compatible_client(self):
        calls = []

        def _fake_openai_open(req, timeout=None):
            calls.append(req)
            return _FakeHTTPResponse(b"\xff\xfb\x90\x00fake-mp3", 200)

        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=_fake_openai_open):
            audio, ext = synthesize_api_tts(
                "openai",
                base_url="https://tts.example.com/v1",
                api_key="sk-oa-secret",
                text="晚上好",
                speed=3.5,
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(ext, ".mp3")
        self.assertTrue(audio)
        req = calls[0]
        self.assertEqual(req.full_url, "https://tts.example.com/v1/audio/speech")
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-oa-secret")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], DEFAULT_OPENAI_TTS_MODEL)
        self.assertEqual(body["voice"], DEFAULT_OPENAI_TTS_VOICE)
        self.assertEqual(body["input"], "晚上好")
        self.assertEqual(body["response_format"], "mp3")
        self.assertEqual(body["speed"], 2.0)


class VoicePackCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v26-pack-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_missing_directory_graceful_empty(self):
        cat = VoicePackCatalog(self.root / "nonexistent")
        self.assertFalse(cat.has_clips())
        self.assertFalse(cat.has_clips("headpat"))
        self.assertEqual(cat.categories(), ())
        self.assertIsNone(cat.pick("headpat"))
        self.assertIsNone(cat.pick_any())

    def test_loads_existing_clips_and_avoids_consecutive_repeats(self):
        pack_dir = _create_sample_pack(self.root)
        cat = VoicePackCatalog(pack_dir)
        self.assertTrue(cat.has_clips())
        self.assertTrue(cat.has_clips("headpat"))
        self.assertFalse(cat.has_clips("unknown_cat"))
        self.assertIn("headpat", cat.categories())

        # headpat 有 2 条有效文件（missing_1 已被过滤），连续抽取绝不连续重复
        rng = random.Random(42)
        picks = [cat.pick("headpat", rng=rng)["id"] for _ in range(10)]
        self.assertEqual(set(picks), {"hp_1", "hp_2"})
        for prev, curr in zip(picks, picks[1:]):
            self.assertNotEqual(prev, curr)

        # pick_any 返回代表句且不连续重复
        any_picks = [cat.pick_any(rng=rng) for _ in range(6)]
        self.assertTrue(all(item is not None and item["abs_path"].is_file() for item in any_picks))
        for prev, curr in zip(any_picks, any_picks[1:]):
            self.assertNotEqual(prev["id"], curr["id"])


class VoiceManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v26-mgr-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.assets_dir = self.root / "assets"
        _create_sample_pack(self.assets_dir)

    def test_gates_cooldowns_high_priority_interrupt_and_legacy_signature(self):
        ctrl = _make_fake_controller(self.root / "data", legacy_play_signature=True)
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        # 首次播放成功
        self.assertTrue(mgr.play_event("headpat", now=10.0))
        self.assertEqual(len(ctrl.played), 1)

        # 分类冷却 4.5s 内被拦截
        self.assertFalse(mgr.play_event("headpat", now=13.0))
        # 全局 1.0s 防抖拦截普通事件
        self.assertFalse(mgr.play_event("gift_daifuku", now=10.5))
        # 高优先事件可突破全局防抖并打断上一条
        self.assertTrue(mgr.play_event("headpat_triple", now=10.5))
        self.assertEqual(len(ctrl.played), 2)
        # 高优先事件仍受自身 6.0s 分类冷却约束
        self.assertFalse(mgr.play_event("headpat_triple", now=15.0))
        self.assertTrue(mgr.play_event("headpat_triple", now=16.6))
        self.assertEqual(len(ctrl.played), 3)

        # 静音 / 暂停 / 隐藏 / 全屏防打扰 / 睡眠 / 专注 / 主动勿扰门控
        ctrl.store.settings["volume"] = 0
        self.assertFalse(mgr.can_play_voice())
        self.assertFalse(mgr.can_play_voice(force_preview=True))
        ok_prev, msg_prev = mgr.preview_voice_pack()
        self.assertFalse(ok_prev)
        self.assertIn("0%", msg_prev)

        ctrl.store.settings["volume"] = 60
        ok_prev, msg_prev = mgr.preview_voice_pack()
        self.assertTrue(ok_prev)
        self.assertIn("正在试听：", msg_prev)

        ctrl.paused = True
        self.assertFalse(mgr.can_play_voice())
        self.assertTrue(mgr.can_play_voice(force_preview=True))
        ctrl.paused = False

        ctrl.manual_hidden = True
        self.assertFalse(mgr.can_play_voice())
        ctrl.manual_hidden = False

        ctrl.speech_suppressed = True
        self.assertFalse(mgr.can_play_voice())
        ctrl.speech_suppressed = False

        ctrl.active_mode = "sleep"
        self.assertFalse(mgr.can_play_voice())
        ctrl.active_mode = "focus"
        self.assertFalse(mgr.can_play_voice())
        self.assertTrue(mgr.can_play_voice(allow_in_focus=True))
        self.assertTrue(mgr.play_event("pomodoro_focus_done", allow_in_focus=True, now=50.0))

        ctrl.active_mode = "normal"
        ctrl._unsolicited_ok = False
        self.assertFalse(mgr.can_play_voice(unsolicited=True))
        self.assertTrue(mgr.can_play_voice(unsolicited=False))

    def test_decoupling_between_voice_pack_and_realtime_tts(self):
        # 1) 仅开离线包、关实时 TTS
        ctrl = _make_fake_controller(
            self.root / "d1",
            overrides={"voice_pack_enabled": True, "tts_mode": "off"},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)
        self.assertTrue(mgr.play_event("headpat", now=10.0))
        self.assertFalse(mgr.speak_chat_reply("你好呀"))

        # 2) 关离线包、开实时 TTS（两者完全解耦）
        ctrl.store.settings["voice_pack_enabled"] = False
        ctrl.store.settings["tts_mode"] = "local"
        self.assertFalse(mgr.play_event("gift_daifuku", now=30.0))

        with patch.object(
            voice_engine.urllib.request,
            "urlopen",
            return_value=_FakeHTTPResponse(b"RIFF\x10\x00\x00\x00WAVEfmt ", 200),
        ):
            self.assertTrue(mgr.speak_chat_reply("今天辛苦啦，早点休息哦", hour=14))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 2))
            self.assertTrue(ctrl.played[-1]["path"].endswith(".wav"))

        # 3) 双开与全关
        ctrl.store.settings["voice_pack_enabled"] = True
        self.assertTrue(mgr.play_event("gift_daifuku", now=40.0))
        ctrl.store.settings["voice_pack_enabled"] = False
        ctrl.store.settings["tts_mode"] = "off"
        self.assertFalse(mgr.play_event("greeting_morning", now=100.0))
        self.assertFalse(mgr.speak_chat_reply("再聊一句"))

    def test_async_generation_supersedes_stale_tts_and_errors_swallowed_silently(self):
        ctrl = _make_fake_controller(
            self.root / "d_gen",
            overrides={"voice_pack_enabled": True, "tts_mode": "local"},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        started = threading.Event()
        release = threading.Event()

        def _slow_local_tts(req, timeout=None):
            started.set()
            release.wait(2.0)
            return _FakeHTTPResponse(b"RIFF\x10\x00\x00\x00WAVEfmt ", 200)

        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=_slow_local_tts):
            self.assertTrue(mgr.speak_chat_reply("这条旧语音应该被新事件打断"))
            self.assertTrue(started.wait(2.0))
            # 播放离线事件语音递增 _tts_gen，自动作废在途异步 TTS
            self.assertTrue(mgr.play_event("headpat", now=10.0))
            self.assertEqual(len(ctrl.played), 1)
            release.set()
            time.sleep(0.08)
            self.app.processEvents()
            # 晚到的异步 TTS 不得覆盖播放
            self.assertEqual(len(ctrl.played), 1)

        # 网络异常/超时静默吞掉不抛错、不播放
        with patch.object(
            voice_engine.urllib.request,
            "urlopen",
            side_effect=TimeoutError("timed out"),
        ):
            self.assertTrue(mgr.speak_chat_reply("网络断了也要保持安静"))
            time.sleep(0.08)
            self.app.processEvents()
            self.assertEqual(len(ctrl.played), 1)

    def test_async_health_and_preview_signals_and_cache_pruning(self):
        ctrl = _make_fake_controller(self.root / "d_prev")
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        results: list[tuple[bool, str]] = []
        mgr.test_finished.connect(lambda ok, msg: results.append((ok, msg)))

        # 1) 本机健康检查异步回调
        health_bytes = json.dumps({"ok": True, "gpu": "RTX 4090", "gpt_weights": "miku.ckpt"}).encode("utf-8")
        with patch.object(
            voice_engine.urllib.request,
            "urlopen",
            return_value=_FakeHTTPResponse(health_bytes, 200),
        ):
            mgr.test_local_health_async("http://127.0.0.1:9880")
            self.assertTrue(_pump_until(self.app, lambda: len(results) == 1))
        self.assertTrue(results[0][0])
        self.assertIn("RTX 4090", results[0][1])

        # 2) 外部 API 试听失败时绝不泄露 api_key
        secret = "sk-preview-secret-777"
        err_stream = io.BytesIO(f"unauthorized {secret}".encode("utf-8"))
        http_err = urllib.error.HTTPError(DEFAULT_FISH_TTS_URL, 401, "Unauthorized", hdrs={}, fp=err_stream)
        with patch.object(voice_engine.urllib.request, "urlopen", side_effect=http_err):
            mgr.preview_realtime_tts_async(
                mode="api",
                api_provider="fish",
                api_key=secret,
                api_voice="ref_1",
            )
            self.assertTrue(_pump_until(self.app, lambda: len(results) == 2))
        self.assertFalse(results[1][0])
        self.assertNotIn(secret, results[1][1])

        # 3) 临时缓存超过 20 个文件自动淘汰最旧文件
        for i in range(25):
            mgr._write_cache_file(b"ID3" + bytes([i]), ".mp3")
        cached = list(mgr.cache_dir.glob("*.mp3"))
        self.assertEqual(len(cached), 20)

    def test_mood_labels_contain_no_internal_test_numbers(self):
        for key, label in LOCAL_MOODS.items():
            self.assertNotIn("#1", label, f"音色 {key} 不应包含内部测试编号")
            self.assertNotIn("#4", label, f"音色 {key} 不应包含内部测试编号")

    def test_local_tts_auto_start_and_auto_stop_lifecycle(self):
        fake_svc = self.root / "my_local_tts"
        (fake_svc / ".venv" / "Scripts").mkdir(parents=True)
        (fake_svc / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
        (fake_svc / "local_tts_server.py").write_text("# mock", encoding="utf-8")

        ctrl = _make_fake_controller(
            self.root / "data",
            overrides={
                "tts_mode": "local",
                "tts_local_url": "http://127.0.0.1:19880",
                "tts_local_service_dir": str(fake_svc),
            },
        )
        ctrl.args = SimpleNamespace(smoke_test=False)
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        class _FakeProc:
            def __init__(self):
                self.returncode = None
                self.terminated = False
                self.waited = 0

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.waited += 1
                if self.returncode is None:
                    self.returncode = 0
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def kill(self):
                self.returncode = -9

        fake_proc = _FakeProc()
        health_calls = {"n": 0}

        def _fake_health(_url, timeout=3.0):
            health_calls["n"] += 1
            if health_calls["n"] <= 3:
                return False, "未启动", {}
            return True, "已连接 · MockGPU", {"status": "ok"}

        spawn_calls = []

        def _fake_popen(cmd, **kwargs):
            spawn_calls.append((cmd, kwargs))
            return fake_proc

        with patch.object(voice_engine, "check_local_tts_health", side_effect=_fake_health), \
             patch.object(voice_engine.subprocess, "Popen", side_effect=_fake_popen):
            ready, msg = mgr.ensure_local_service_ready(wait_timeout=3.0)
            self.assertTrue(ready, msg)
            self.assertEqual(len(spawn_calls), 1)
            self.assertIn("local_tts_server.py", spawn_calls[0][0][1])
            self.assertEqual(spawn_calls[0][0][2:], ["--host", "127.0.0.1", "--port", "19880"])
            self.assertNotIn("PYTHONHOME", spawn_calls[0][1]["env"])
            self.assertNotIn("PYTHONPATH", spawn_calls[0][1]["env"])

            # 切离 local 模式时自动关闭自己拉起的进程
            shutdown_urls = []
            with patch.object(voice_engine, "_try_shutdown_loopback_tts", side_effect=lambda u, **kw: shutdown_urls.append(u) or True):
                mgr.stop_owned_local_service()
            self.assertEqual(shutdown_urls, ["http://127.0.0.1:19880"])
            self.assertIsNone(mgr._local_proc)

        # 非回环地址严禁自动拉起
        ok_ext, _ = mgr._spawn_local_service_if_needed(
            base_url="https://remote.example.com:9880",
            service_dir=str(fake_svc),
        )
        self.assertFalse(ok_ext)


if __name__ == "__main__":
    unittest.main()

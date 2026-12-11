# -*- coding: utf-8 -*-
"""MikuDesktop v4.0 Phase 2 单元测试（P2-A）：
- 2A 服务层 14 模块归位 `miku_services/`、根目录 5 行同对象别名垫片与 unittest.mock.patch 穿透；
- 2B 统一称呼 `miku_core/addressing.py`、克制歌姬系统提示词、`♪` 饱和度 <= 25% 与去百科感彩蛋；
- 2B `EventTtsCache` 内容寻址持久化缓存（原子落盘、LRU 双上限淘汰、云端每日配额）与
  `VoiceManager.play_event` 动态事件 TTS（0ms 缓存命中、450ms SLA 回退离线包+后台预热、
  云端默认关闭防扣费、不打断聊天长回复、latest-wins 防刷屏）及 `speak_chat_reply(..., emotion=...)`。
"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (ROOT, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from PySide6.QtWidgets import QApplication

import behavior
import companion
from miku_core import addressing, vocaloid_eggs
from miku_services import api_protocol
from miku_services.event_tts_cache import EventTtsCache, build_event_tts_cache_key, is_valid_audio_bytes
from miku_services.voice_text_and_pack import EVENT_EMOTION_PROSODY, resolve_event_prosody
from music_coordinator import MusicCoordinator
import offline_companion
from qq_music_monitor import TrackInfo
from settings_store import Store
import voice_engine
from voice_engine import VoiceManager


MIGRATED_14 = (
    "voice_engine",
    "voice_text_and_pack",
    "voice_tts_http",
    "voice_local_supervisor",
    "asr_engine",
    "sing_cover_engine",
    "sing_cover_store",
    "sing_cover_capture",
    "qq_music_monitor",
    "qq_music_controls",
    "qq_playlist",
    "desktop_connection",
    "api_protocol",
    "api_http_sse",
)

WAV_SAMPLE = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
MP3_SAMPLE = b"ID3\x03\x00\x00\x00" + b"\x11" * 40


def _pump_until(app: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _create_sample_voice_pack(assets_dir: Path) -> Path:
    pack_dir = assets_dir / "voice_pack"
    pack_dir.mkdir(parents=True, exist_ok=True)
    clips = [
        {"id": "hp_1", "category": "headpat", "file": "hp_1.wav", "text": "摸头好舒服呀", "duration_s": 1.2},
        {"id": "hp3_1", "category": "headpat_triple", "file": "hp3_1.wav", "text": "发型都要乱掉啦", "duration_s": 1.4},
        {"id": "ms_1", "category": "music_switch", "file": "ms_1.wav", "text": "切到新歌啦", "duration_s": 1.3},
        {"id": "gm_1", "category": "greeting_morning", "file": "gm_1.wav", "text": "早安呀", "duration_s": 1.2},
        {"id": "gift_1", "category": "gift_daifuku", "file": "gift_1.wav", "text": "谢谢你的大福", "duration_s": 1.3},
    ]
    for clip in clips:
        (pack_dir / clip["file"]).write_bytes(WAV_SAMPLE)
    (pack_dir / "manifest.json").write_text(
        json.dumps({"version": 1, "clips": clips}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return pack_dir


def _make_fake_controller(root: Path, *, overrides: dict | None = None):
    store = Store(root)
    if overrides:
        store.settings.update(overrides)
    played: list[dict] = []

    def _play_voice(path, *, allow_in_focus=False, allow_in_sing=False, force_preview=False, volume=None):
        played.append({
            "path": str(path),
            "allow_in_focus": allow_in_focus,
            "allow_in_sing": allow_in_sing,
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
        voice_until=0.0,
        player=None,
        args=SimpleNamespace(smoke_test=True),
        unsolicited_allowed=lambda: True,
        play_voice=_play_voice,
        played=played,
    )
    return ctrl


class ServicesMigrationAndIdentityTests(unittest.TestCase):
    """验证 14 个服务模块归位、根目录 5 行同对象别名垫片、mock.patch 穿透与纯核心零 Qt/零隐私红线。"""

    def test_all_14_modules_share_same_object_identity_and_5_line_shims(self):
        for name in MIGRATED_14:
            with self.subTest(module=name):
                root_file = ROOT / f"{name}.py"
                svc_file = ROOT / "miku_services" / f"{name}.py"
                self.assertTrue(root_file.is_file(), f"缺少根目录兼容垫片: {root_file}")
                self.assertTrue(svc_file.is_file(), f"缺少 miku_services 归位模块: {svc_file}")
                shim_lines = root_file.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(shim_lines), 5, f"{name}.py 垫片应严格为 5 行，实际 {len(shim_lines)} 行")
                self.assertIn(f"miku_services.{name}", "\n".join(shim_lines))

                mod_root = importlib.import_module(name)
                mod_svc = importlib.import_module(f"miku_services.{name}")
                self.assertIs(mod_root, mod_svc, f"{name} 与 miku_services.{name} 必须为同一模块对象")

    def test_mock_patch_penetrates_between_root_alias_and_miku_services(self):
        import desktop_connection
        import miku_services.desktop_connection as svc_dc
        import miku_services.sing_cover_engine as svc_sc
        import miku_services.voice_engine as svc_ve
        import sing_cover_engine

        sentinel_tts = lambda *a, **kw: (WAV_SAMPLE, ".wav")
        with patch("voice_engine.synthesize_local_tts", sentinel_tts):
            self.assertIs(svc_ve.synthesize_local_tts, sentinel_tts)
            self.assertIs(voice_engine.synthesize_local_tts, sentinel_tts)

        sentinel_open = lambda *a, **kw: None
        with patch("desktop_connection._open_url", sentinel_open):
            self.assertIs(svc_dc._open_url, sentinel_open)
            self.assertIs(desktop_connection._open_url, sentinel_open)

        sentinel_health = lambda *a, **kw: (True, "ok", {})
        with patch("sing_cover_engine.check_local_sing_health", sentinel_health):
            self.assertIs(svc_sc.check_local_sing_health, sentinel_health)
            self.assertIs(sing_cover_engine.check_local_sing_health, sentinel_health)

    def test_line_budgets_zero_getwindowtextw_and_zero_qt_in_pure_modules(self):
        ve_lines = len((ROOT / "miku_services" / "voice_engine.py").read_text(encoding="utf-8").splitlines())
        dc_lines = len((ROOT / "miku_services" / "desktop_connection.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(ve_lines, 1000, f"miku_services/voice_engine.py 当前 {ve_lines} 行，必须 < 1000")
        self.assertLess(dc_lines, 900, f"miku_services/desktop_connection.py 当前 {dc_lines} 行，必须 < 900")

        # 扫描 miku_services 全部文件物理零 GetWindowTextW
        for py in sorted((ROOT / "miku_services").glob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.assertNotEqual(node.id, "GetWindowTextW", f"{py.name} 发现 GetWindowTextW")
                elif isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "GetWindowTextW", f"{py.name} 发现 GetWindowTextW")

        # 纯净子进程验证纯标准库模块零 PySide6 导入
        probe = (
            "import sys; "
            "import miku_core.addressing, miku_core.vocaloid_eggs, "
            "miku_services.api_protocol, miku_services.api_http_sse, miku_services.event_tts_cache; "
            "qt = [m for m in sys.modules if m == 'PySide6' or m.startswith('PySide6.')]; "
            "assert not qt, f'意外加载 PySide6: {qt}'"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class PersonaAndAddressingTests(unittest.TestCase):
    """验证称呼规范化、温和替换零病句、系统提示词零廉价梗与台词库 ♪ 饱和度 <= 25%。"""

    def tearDown(self):
        addressing.set_current_user_address(addressing.DEFAULT_USER_ADDRESS)

    def test_addressing_normalization_and_natural_replacement(self):
        self.assertEqual(addressing.DEFAULT_USER_ADDRESS, "你")
        self.assertEqual(addressing.PRESET_USER_ADDRESSES, ("你", "Master"))

        # 清洗控制符、空白、超长截断至 8 字与空值回退
        self.assertEqual(addressing.normalize_user_address(""), "你")
        self.assertEqual(addressing.normalize_user_address("   \r\n\t\x00  "), "你")
        self.assertEqual(addressing.normalize_user_address(None), "你")
        self.assertEqual(addressing.normalize_user_address("  Master\x07  "), "Master")
        self.assertEqual(addressing.normalize_user_address("一二三四五六七八九十"), "一二三四五六七八")
        self.assertEqual(addressing.normalize_user_address("  小\u200b夏  "), "小夏")

        # 默认「你」替换：零生硬病句
        natural_cases = [
            ("Master，早上好", "早上好"),
            ("Master，回来啦～", "回来啦～"),
            ("早呀，Master。", "早呀。"),
            ("今天是不是要答辩呀，Master？", "今天是不是要答辩呀？"),
            ("雨天最适合放慢脚步啦，Master，今天也慢慢来", "雨天最适合放慢脚步啦，今天也慢慢来"),
            ("咦，Master 回来了。", "咦，你回来了。"),
            ("和 Master 相伴的第 7 天呢。", "和你相伴的第 7 天呢。"),
            ("谢谢 Master 的小礼物。", "谢谢你的小礼物。"),
            ("Master 果然很懂我呀！", "你果然很懂我呀！"),
            ("回来啦 Master，桌角的小位置留着呢", "回来啦，桌角的小位置留着呢"),
            ("{address}，我在呀。", "我在呀。"),
            ("早呀，{address}。", "早呀。"),
            ("谢谢 {address}！", "谢谢你！"),
        ]
        for raw, expected in natural_cases:
            with self.subTest(raw=raw):
                got = addressing.apply_user_address(raw, "你")
                self.assertEqual(got, expected)
                self.assertNotRegex(got, r"(?:^|[。？！，])你[，。？！]|，你$")
                self.assertNotIn("Master", got)

        # 自定义中文与英文称呼排版自然
        self.assertEqual(addressing.apply_user_address("Master，早上好", "阿明"), "阿明，早上好")
        self.assertEqual(addressing.apply_user_address("和 Master 相伴的第 7 天", "阿明"), "和阿明相伴的第 7 天")
        self.assertEqual(addressing.apply_user_address("谢谢 {address} 的礼物", "Master"), "谢谢 Master 的礼物")
        self.assertEqual(addressing.apply_user_address("谢谢 {address} 的礼物", "Alex"), "谢谢 Alex 的礼物")
        # 不误伤无关英文复合词
        self.assertEqual(addressing.apply_user_address("MasterCard and GetMasterVolume", "你"), "MasterCard and GetMasterVolume")

        # 进程级称呼切换
        addressing.set_current_user_address("小夏")
        self.assertEqual(addressing.current_user_address(), "小夏")
        self.assertEqual(addressing.apply_user_address("早呀，{address}。"), "早呀，小夏。")

    def test_system_prompt_restrained_vocaloid_persona_and_zero_cheap_memes(self):
        prompt = api_protocol.DEFAULT_API_SYSTEM_PROMPT
        for banned in ("大葱", "甩葱", "世界第一公主殿下", "P主", "调教"):
            self.assertNotIn(banned, prompt, f"默认系统提示词禁止出现廉价梗: {banned}")
        self.assertTrue(any(k in prompt for k in ("乐句", "旋律", "伴奏", "歌姬")))

        p_default = api_protocol.build_system_prompt(settings={})
        self.assertIn("「你」", p_default)
        self.assertNotIn("Master", p_default)

        p_master = api_protocol.build_system_prompt(settings={"user_address_name": "Master"})
        self.assertIn("「Master」", p_master)
        self.assertIn("不要每句话都机械重复", p_master)

        p_custom = api_protocol.build_system_prompt(user_address="阿明")
        self.assertIn("「阿明」", p_custom)

    def test_companion_behavior_offline_and_eggs_address_consistency_and_note_ratio(self):
        # 1) 默认称呼「你」下零 Master 泄露，且切至 Master/阿明 时能唤出称呼
        line_default = companion.milestone_line(7, rng=random.Random(1))
        self.assertNotIn("Master", line_default)
        self.assertNotIn("你，", line_default)
        line_master = companion.milestone_line(7, rng=random.Random(1), address="Master")
        self.assertIn("Master", line_master)
        line_custom = companion.gift_reaction_line("草莓大福", rng=random.Random(0), address="阿明")
        self.assertNotIn("Master", line_custom)

        ctx_def, fb_def = behavior.compose_proactive_context("return", 14, rng=random.Random(0))
        self.assertNotIn("Master", ctx_def)
        self.assertNotIn("Master", fb_def)
        self.assertNotIn("你，", fb_def)
        ctx_am, _ = behavior.compose_proactive_context("return", 14, rng=random.Random(0), address="阿明")
        self.assertIn("阿明", ctx_am)

        # 2) 台词库 ♪ 饱和度严格 <= 25%（v4.2 扩至 64 首经典 V 家曲目 = 128 句）
        egg_lines = [ln for s in vocaloid_eggs.VOCALOID_CLASSICS for ln in s.lines]
        self.assertGreaterEqual(len(egg_lines), 120)
        egg_ratio = sum("♪" in ln for ln in egg_lines) / len(egg_lines)
        self.assertLessEqual(egg_ratio, 0.25, f"vocaloid_eggs ♪ 占比过高: {egg_ratio:.1%}")
        for ln in egg_lines:
            for stiff in ("殿堂级", "魔法未来主题曲", "阳炎计划", "传说曲", "世界第一的公主殿下", "摇晃小葱"):
                self.assertNotIn(stiff, ln, f"彩蛋台词偏百科或梗味过重: {ln}")

        oc_lines = [
            ln
            for pool in (offline_companion._REPLY_POOLS, offline_companion._ACTION_REPLY_POOLS, offline_companion._PROACTIVE_POOLS)
            for vals in pool.values()
            for ln in vals
        ]
        oc_ratio = sum("♪" in ln for ln in oc_lines) / len(oc_lines)
        self.assertLessEqual(oc_ratio, 0.25, f"offline_companion ♪ 占比过高: {oc_ratio:.1%}")

        # 采样 companion 与 behavior 全场景台词验证 ♪ <= 25%
        comp_samples: list[str] = []
        for days in (7, 30, 100, 365):
            for seed in range(6):
                comp_samples.append(companion.milestone_line(days, rng=random.Random(seed)))
        for gift in ("小葱", "热米饭", "抹茶拿铁", "草莓蛋糕", "书签", ""):
            for seed in range(4):
                comp_samples.append(companion.gift_reaction_line(gift, rng=random.Random(seed)))
        for seed in range(6):
            comp_samples.append(companion.headpat_pout_line(rng=random.Random(seed)))
            comp_samples.append(companion.headpat_soothe_line(rng=random.Random(seed)))
            comp_samples.append(companion.lot_great_line("青梅", rng=random.Random(seed)))
        for hour in (7, 14, 20, 2):
            for weather in ("", "rain", "sunny", "snow", "wind", "cloudy"):
                txt, _ = companion.startup_message(datetime(2026, 12, 8, hour, 0), {}, established=True, rng=random.Random(hour), weather=weather)
                if txt:
                    comp_samples.append(txt)
        comp_ratio = sum("♪" in s for s in comp_samples) / len(comp_samples)
        self.assertLessEqual(comp_ratio, 0.25, f"companion ♪ 占比过高: {comp_ratio:.1%}")

        beh_samples: list[str] = []
        for kind in ("return", "break", "chat"):
            for seed in range(10):
                _, fb = behavior.compose_proactive_context(kind, 14, rng=random.Random(seed))
                beh_samples.append(fb)
        beh_ratio = sum("♪" in s for s in beh_samples) / len(beh_samples)
        self.assertLessEqual(beh_ratio, 0.25, f"behavior ♪ 占比过高: {beh_ratio:.1%}")


class EventTtsCacheTests(unittest.TestCase):
    """验证内容寻址缓存的 SHA-256 键、原子落盘、音频头校验、双上限 LRU 淘汰与每日云端配额。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="miku-v40-evcache-")
        self.addCleanup(self.tmp.cleanup)
        self.cache_dir = Path(self.tmp.name) / "event_tts_cache"

    def test_key_normalization_atomic_put_validation_and_corrupt_cleanup(self):
        k1 = build_event_tts_cache_key("local", "http://127.0.0.1:9880", "sweet", "shy", 0.95, "早安呀♪  ")
        k2 = build_event_tts_cache_key("local", "http://127.0.0.1:9880", "sweet", "shy", 0.9501, "早安呀")
        k3 = build_event_tts_cache_key("local", "http://127.0.0.1:9880", "lively", "happy", 1.04, "早安呀")
        self.assertEqual(len(k1), 64)
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k3)
        self.assertEqual(build_event_tts_cache_key("local", "u", "v", "happy", 1.0, "```code```"), "")

        self.assertTrue(is_valid_audio_bytes(WAV_SAMPLE))
        self.assertTrue(is_valid_audio_bytes(MP3_SAMPLE))
        self.assertFalse(is_valid_audio_bytes(b""))
        self.assertFalse(is_valid_audio_bytes(b'{"error":"bad"}'))
        self.assertFalse(is_valid_audio_bytes(b"<html>404</html>"))

        cache = EventTtsCache(self.cache_dir)
        self.assertIsNone(cache.put(k1, b'{"error":1}', ".wav"))
        saved = cache.put(k1, WAV_SAMPLE, ".wav")
        self.assertIsNotNone(saved)
        self.assertTrue(saved.is_file())
        self.assertEqual(list(self.cache_dir.glob("*.tmp")), [])
        self.assertEqual(cache.get(k1), saved)

        # 文件损坏为无效字节后，get 自动清理并返回 None
        saved.write_bytes(b"corrupt")
        self.assertIsNone(cache.get(k1))
        self.assertFalse(saved.exists())

    def test_lru_eviction_by_entries_and_bytes(self):
        # 1) 条数上限 LRU：命中 k1 后，k2 成为最旧项被淘汰
        c_entries = EventTtsCache(self.cache_dir / "by_entries", max_entries=2, max_bytes=1024 * 1024)
        k1 = c_entries.make_key("local", "ep", "v", "happy", 1.0, "第一句")
        k2 = c_entries.make_key("local", "ep", "v", "happy", 1.0, "第二句")
        k3 = c_entries.make_key("local", "ep", "v", "happy", 1.0, "第三句")
        c_entries.put(k1, WAV_SAMPLE, ".wav")
        c_entries.put(k2, WAV_SAMPLE, ".wav")
        self.assertIsNotNone(c_entries.get(k1))  # 刷新 k1 为最近使用
        c_entries.put(k3, WAV_SAMPLE, ".wav")
        self.assertIsNotNone(c_entries.get(k1))
        self.assertIsNone(c_entries.get(k2))
        self.assertIsNotNone(c_entries.get(k3))

        # 2) 总字节上限淘汰
        chunk = b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 48  # 60 bytes
        c_bytes = EventTtsCache(self.cache_dir / "by_bytes", max_entries=10, max_bytes=130)
        b1 = c_bytes.make_key("local", "ep", "v", "happy", 1.0, "甲")
        b2 = c_bytes.make_key("local", "ep", "v", "happy", 1.0, "乙")
        b3 = c_bytes.make_key("local", "ep", "v", "happy", 1.0, "丙")
        c_bytes.put(b1, chunk, ".wav")
        c_bytes.put(b2, chunk, ".wav")
        c_bytes.put(b3, chunk, ".wav")
        self.assertIsNone(c_bytes.get(b1))
        self.assertIsNotNone(c_bytes.get(b2))
        self.assertIsNotNone(c_bytes.get(b3))

    def test_daily_api_quota_limit_zero_and_day_rollover(self):
        day_box = ["2026-12-08"]
        cache = EventTtsCache(self.cache_dir / "quota", date_provider=lambda: day_box[0])

        # limit=0：严禁发起新云端合成
        self.assertFalse(cache.can_spend_api_quota(0))
        self.assertFalse(cache.consume_api_quota(0))
        self.assertEqual(cache.api_daily_count(), 0)

        # limit=2：前两次放行，第三次拦截
        self.assertTrue(cache.consume_api_quota(2))
        self.assertTrue(cache.consume_api_quota(2))
        self.assertFalse(cache.consume_api_quota(2))
        self.assertEqual(cache.api_daily_count(), 2)

        # 跨实例持久化恢复
        reloaded = EventTtsCache(self.cache_dir / "quota", date_provider=lambda: day_box[0])
        self.assertEqual(reloaded.api_daily_count(), 2)
        self.assertFalse(reloaded.can_spend_api_quota(2))

        # 跨自然日自动清零
        day_box[0] = "2026-12-09"
        self.assertEqual(reloaded.api_daily_count(), 0)
        self.assertTrue(reloaded.consume_api_quota(2))
        self.assertEqual(reloaded.api_daily_count(), 1)


class DynamicEventTtsAndMusicWiringTests(unittest.TestCase):
    """验证 VoiceManager 动态事件 TTS 闭环、450ms SLA、API 防偷跑、不打断聊天、latest-wins 与音乐透传。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="miku-v40-evtts-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets_dir = self.root / "assets"
        _create_sample_voice_pack(self.assets_dir)

    def test_event_emotion_prosody_coverage(self):
        for key in (
            "greet", "return", "pat", "pout", "soothe", "gift",
            "focus", "break", "lot", "agenda", "song", "egg",
            "sleep", "wake", "cpu_hot",
        ):
            self.assertIn(key, EVENT_EMOTION_PROSODY, f"缺少事件韵律映射: {key}")
            emo, mood, speed = EVENT_EMOTION_PROSODY[key]
            self.assertTrue(emo and mood)
            self.assertGreaterEqual(speed, 0.8)
            self.assertLessEqual(speed, 1.2)
        emo, _mood, _spd = resolve_event_prosody("pat", emotion="happy")
        self.assertEqual(emo, "happy")

    def test_local_dynamic_event_tts_fast_hit_and_0ms_cache_replay(self):
        ctrl = _make_fake_controller(
            self.root / "d_fast",
            overrides={"tts_mode": "local", "tts_event_dynamic_local": True, "voice_pack_enabled": True},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)
        self.assertEqual(VoiceManager.DEFAULT_EVENT_SLA_MS, 450.0)

        synth_calls: list[tuple[str, str, float]] = []

        def _fast_synth(_url, text, *, mood="default", speed=0.98, **_kw):
            synth_calls.append((text, mood, speed))
            return WAV_SAMPLE, ".wav"

        with patch("voice_engine.synthesize_local_tts", side_effect=_fast_synth):
            # 1) 首次未命中：在 450ms 内返回并播放缓存落盘文件
            self.assertTrue(mgr.play_event("pat", text="轻一点摸头呀", now=10.0))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1))
            first_path = Path(ctrl.played[-1]["path"])
            self.assertEqual(first_path.parent, mgr.event_tts_cache.cache_dir)
            self.assertEqual(len(synth_calls), 1)

            # 2) 第二次同文本触发：0ms 同步缓存命中，零再次合成
            t0 = time.perf_counter()
            self.assertTrue(mgr.play_event("pat", text="轻一点摸头呀♪", now=20.0))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(len(ctrl.played), 2)
            self.assertEqual(Path(ctrl.played[-1]["path"]), first_path)
            self.assertEqual(len(synth_calls), 1, "缓存命中不得再次调用 TTS 合成")
            self.assertLess(elapsed_ms, 80.0)

    def test_sla_timeout_falls_back_to_offline_pack_and_warms_cache_in_background(self):
        ctrl = _make_fake_controller(
            self.root / "d_sla",
            overrides={"tts_mode": "local", "tts_event_dynamic_local": True, "voice_pack_enabled": True},
        )
        # 设为 80ms SLA 以便毫秒级稳定验证 450ms SLA 状态机
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir, event_sla_ms=80.0)
        self.addCleanup(mgr.close)

        release_synth = threading.Event()
        synth_finished = threading.Event()
        synth_calls: list[str] = []

        def _slow_synth(_url, text, **_kw):
            synth_calls.append(text)
            release_synth.wait(timeout=2.0)
            synth_finished.set()
            return WAV_SAMPLE, ".wav"

        with patch("voice_engine.synthesize_local_tts", side_effect=_slow_synth):
            self.assertTrue(mgr.play_event("headpat", text="慢速合成预热测试句", now=10.0))
            # 超过 SLA 后立刻无缝回退离线 72 句语音包
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1, timeout_ms=1000))
            self.assertIn("voice_pack", ctrl.played[-1]["path"])

            # 放行后台慢合成 -> 静默写盘预热，但绝不二次插播
            release_synth.set()
            self.assertTrue(synth_finished.wait(timeout=2.0))
            self.assertTrue(_pump_until(self.app, lambda: len(list(mgr.event_tts_cache.cache_dir.glob("*.wav"))) == 1))
            time.sleep(0.04)
            self.app.processEvents()
            self.assertEqual(len(ctrl.played), 1, "超时回退离线包后，后台预热完成不得二次打断播放")

            # 下一次触发同一事件文本 -> 0ms 瞬播刚才预热好的缓存真语音，零新合成！
            self.assertTrue(mgr.play_event("headpat", text="慢速合成预热测试句", now=25.0))
            self.assertEqual(len(ctrl.played), 2)
            self.assertEqual(Path(ctrl.played[-1]["path"]).parent, mgr.event_tts_cache.cache_dir)
            self.assertEqual(len(synth_calls), 1)

    def test_api_dynamic_event_disabled_by_default_and_daily_limit_protection(self):
        ctrl = _make_fake_controller(
            self.root / "d_api",
            overrides={
                "tts_mode": "api",
                "tts_api_provider": "fish",
                "tts_api_key": "sk-api-test",
                "tts_api_voice": "ref_miku",
                "voice_pack_enabled": True,
            },
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        api_calls: list[str] = []

        def _fake_api(_prov, **kw):
            api_calls.append(kw["text"])
            return MP3_SAMPLE, ".mp3"

        with patch("voice_engine.synthesize_api_tts", side_effect=_fake_api):
            # 1) 默认 tts_event_dynamic_api=False：绝不调用云端 API，直接播离线包
            self.assertTrue(mgr.play_event("headpat", text="默认不应偷跑云端额度", now=10.0))
            self.assertEqual(api_calls, [])
            self.assertEqual(len(ctrl.played), 1)
            self.assertIn("voice_pack", ctrl.played[-1]["path"])

            # 2) 显式开启 + 每日软上限=1：第 1 句合成并缓存，第 2 句超限回退离线包，重播第 1 句 0ms 命中缓存
            ctrl.store.settings["tts_event_dynamic_api"] = True
            ctrl.store.settings["tts_event_api_daily_limit"] = 1
            self.assertTrue(mgr.play_event("headpat", text="云端第一句", now=20.0))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 2))
            self.assertEqual(api_calls, ["云端第一句"])
            self.assertEqual(Path(ctrl.played[-1]["path"]).parent, mgr.event_tts_cache.cache_dir)

            # 第 2 句新文案超当日配额 -> 立刻回退离线包且不再发云端请求
            self.assertTrue(mgr.play_event("gift_daifuku", text="云端第二句超限", now=30.0))
            self.assertEqual(api_calls, ["云端第一句"])
            self.assertEqual(len(ctrl.played), 3)
            self.assertIn("voice_pack", ctrl.played[-1]["path"])

            # 即使 limit=0（仅用缓存），已缓存的第 1 句仍可 0ms 瞬播
            ctrl.store.settings["tts_event_api_daily_limit"] = 0
            self.assertTrue(mgr.play_event("headpat", text="云端第一句", now=40.0))
            self.assertEqual(api_calls, ["云端第一句"])
            self.assertEqual(len(ctrl.played), 4)
            self.assertEqual(Path(ctrl.played[-1]["path"]).parent, mgr.event_tts_cache.cache_dir)

    def test_does_not_interrupt_active_chat_speech_and_latest_wins_anti_spam(self):
        ctrl = _make_fake_controller(
            self.root / "d_chat_guard",
            overrides={"tts_mode": "local", "tts_event_dynamic_local": True, "voice_pack_enabled": True},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir, event_sla_ms=300.0)
        self.addCleanup(mgr.close)

        # 1) 聊天正在播放窗口（voice_until > now）期间：动态事件绝不打断
        with patch("voice_engine.synthesize_local_tts", return_value=(WAV_SAMPLE, ".wav")):
            self.assertTrue(mgr.speak_chat_reply("这是一段正在朗读的聊天长回复。", source="chat"))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1))
            ctrl.voice_until = time.monotonic() + 8.0
            self.assertFalse(mgr.play_event("headpat", text="不应该打断聊天", force=True))
            self.assertEqual(len(ctrl.played), 1)
            # 聊天播完后恢复正常
            ctrl.voice_until = 0.0

        # 2) latest-wins 防刷屏：
        #    (a) 本机单飞互斥（max_workers=1）：事件 1 阻塞在途 -> 依次投递事件 2（排队过期）与事件 3（最新）->
        #        放行事件 1 后，旧事件 1 迟到不回流、中间过期事件 2 零开销跳过不合成、仅播放最新事件 3
        gate_first = threading.Event()
        first_started = threading.Event()
        seen_local_texts: list[str] = []

        def _ordered_local_synth(_url, text, **_kw):
            seen_local_texts.append(text)
            if "旧事件" in text:
                first_started.set()
                gate_first.wait(timeout=2.0)
                return b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x01" * 32, ".wav"
            if "中间过期" in text:
                return b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x09" * 32, ".wav"
            return b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x02" * 32, ".wav"

        ctrl.played.clear()
        with patch("voice_engine.synthesize_local_tts", side_effect=_ordered_local_synth):
            self.assertTrue(mgr.play_event("music_switch", text="旧事件第一下", force=True))
            self.assertTrue(first_started.wait(timeout=1.5))
            self.assertTrue(mgr.play_event("music_switch", text="中间过期第二下", force=True))
            self.assertTrue(mgr.play_event("music_switch", text="最新事件第三下", force=True))
            gate_first.set()
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1))
            time.sleep(0.08)
            self.app.processEvents()
            # 仅播了最新事件那 1 条音频；旧事件不回流，中间过期事件零开销跳过未进入合成
            self.assertEqual(len(ctrl.played), 1)
            self.assertNotIn("中间过期第二下", seen_local_texts)
            played_bytes = Path(ctrl.played[0]["path"]).read_bytes()
            self.assertTrue(played_bytes.endswith(b"\x02" * 32))

        #    (b) 云端 API 模式并行超车 latest-wins：事件 1 慢，事件 2 快 -> 只播最新事件 2，事件 1 迟到不回流
        ctrl.store.settings.update(
            tts_mode="api",
            tts_event_dynamic_api=True,
            tts_event_api_daily_limit=10,
            tts_api_provider="fish",
            tts_api_key="sk-latest-wins",
            tts_api_voice="ref_miku",
        )
        api_gate_first = threading.Event()
        api_first_started = threading.Event()

        def _ordered_api_synth(_prov, *, text="", **_kw):
            if "云端旧事件" in text:
                api_first_started.set()
                api_gate_first.wait(timeout=2.0)
                return b"ID3\x03\x00\x00\x00" + b"\x01" * 32, ".mp3"
            return b"ID3\x03\x00\x00\x00" + b"\x02" * 32, ".mp3"

        ctrl.played.clear()
        with patch("voice_engine.synthesize_api_tts", side_effect=_ordered_api_synth):
            self.assertTrue(mgr.play_event("music_switch", text="云端旧事件第一下", force=True))
            self.assertTrue(api_first_started.wait(timeout=1.5))
            self.assertTrue(mgr.play_event("music_switch", text="云端最新事件第二下", force=True))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1))
            api_gate_first.set()
            time.sleep(0.08)
            self.app.processEvents()
            self.assertEqual(len(ctrl.played), 1)
            self.assertTrue(Path(ctrl.played[0]["path"]).read_bytes().endswith(b"\x02" * 32))

    def test_speak_chat_reply_explicit_emotion_and_pending_fallback(self):
        ctrl = _make_fake_controller(
            self.root / "d_emo",
            overrides={"tts_mode": "local", "tts_local_mood": "auto", "tts_local_speed": 0.98},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)
        mgr._record_local_health_data({"ok": True, "moods": ["default", "sweet", "lively", "soft"]})

        captured: list[tuple[str, float]] = []

        def _cap_synth(_url, _text, *, mood="default", speed=0.98, **_kw):
            captured.append((mood, speed))
            return WAV_SAMPLE, ".wav"

        with patch("voice_engine.synthesize_local_tts", side_effect=_cap_synth):
            # 显式 emotion="shy" 优先覆盖 pending="sleepy"
            mgr.set_pending_emotion("sleepy")
            self.assertTrue(mgr.speak_chat_reply("被你夸得有点不好意思", emotion="shy", hour=14))
            self.assertTrue(_pump_until(self.app, lambda: len(captured) == 1))
            self.assertEqual(captured[-1], ("sweet", 0.92))

            # 未传 emotion 时平滑回退 set_pending_emotion
            mgr.set_pending_emotion("sleepy")
            self.assertTrue(mgr.speak_chat_reply("晚安好梦", hour=14))
            self.assertTrue(_pump_until(self.app, lambda: len(captured) == 2))
            self.assertEqual(captured[-1], ("soft", 0.87))

    def test_music_coordinator_forwards_dynamic_text_and_handles_legacy_stub(self):
        events: list[tuple[str, dict]] = []

        class _FakeMonitor:
            def __init__(self, _p=None):
                self.state = "playing"
                self.track = TrackInfo("", 0.0, 0.0)
                self.playback_changed = MagicMock()
                self.track_changed = MagicMock()

            def start(self):
                pass

            def stop(self):
                pass

        class _FakeControls:
            def __init__(self, _p=None):
                self.capabilities = set()
                self.capabilities_changed = MagicMock()
                self.volume_changed = MagicMock()
                self.failed = MagicMock()

            def close(self):
                pass

        class _FakePlaylist:
            def __init__(self, _p=None):
                self.finished = MagicMock()

            def close(self):
                pass

        def _make_mc(play_ev_fn):
            ctrl = SimpleNamespace(
                closing=False,
                manual_hidden=False,
                speech_suppressed=False,
                paused=False,
                active_mode="sing",
                voice_until=0.0,
                args=SimpleNamespace(smoke_test=True),
                store=SimpleNamespace(root=None, settings={"music_source": "all", "volume": 65}),
                desktop_state=SimpleNamespace(observe_music=lambda *a, **kw: None),
                bridge=SimpleNamespace(busy=False),
                delivery=SimpleNamespace(active=False),
                panel=SimpleNamespace(status=SimpleNamespace(setText=lambda _t: None)),
                pet=SimpleNamespace(
                    isVisible=lambda: True,
                    is_pajama=False,
                    talk_until=0.0,
                    bubble=SimpleNamespace(isVisible=lambda: False, say=lambda *_a, **_kw: None),
                ),
                local_now=lambda: datetime(2026, 12, 8, 20, 0),
                play_voice_event=play_ev_fn,
            )
            return MusicCoordinator(ctrl, monitor_cls=_FakeMonitor, controls_cls=_FakeControls, playlist_cls=_FakePlaylist)

        # 1) 现代签名接收 text 与 emotion
        mc = _make_mc(lambda cat, **kw: (events.append((cat, kw)), True)[1])
        self.addCleanup(mc.shutdown)
        mc.on_track_changed(TrackInfo("千本樱 (feat. 初音ミク)", 1.0, 240.0, 1.0))
        egg_ev = [row for row in events if row[0] == "vocaloid_egg"]
        self.assertEqual(len(egg_ev), 1)
        self.assertIn("千本樱", egg_ev[0][1].get("text", ""))
        self.assertEqual(egg_ev[0][1].get("emotion"), "happy")

        mc.on_track_changed(TrackInfo("普通的日常歌", 1.0, 180.0, 1.0))
        sw_ev = [row for row in events if row[0] == "music_switch"]
        self.assertEqual(len(sw_ev), 1)
        self.assertIn("普通的日常歌", sw_ev[0][1].get("text", ""))
        self.assertEqual(sw_ev[0][1].get("emotion"), "happy")

        # 2) 老签名单参 stub 安全降级不报错
        legacy_cats: list[str] = []
        mc_legacy = _make_mc(lambda cat: (legacy_cats.append(cat), True)[1])
        self.addCleanup(mc_legacy.shutdown)
        mc_legacy.on_track_changed(TrackInfo("深海少女", 1.0, 210.0, 1.0))
        self.assertIn("vocaloid_egg", legacy_cats)


if __name__ == "__main__":
    unittest.main()

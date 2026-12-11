# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 1-B 单元测试：
- 事件双层策略（Tier 1 瞬时零延迟+P2 静默补录 / Tier 2 自适应 SLA 2200ms/1800ms/3500ms）与 voice_pack_enabled 解绑；
- 缓存命中 _next_gen() 抢占、local_mood="auto" 跨整点缓存键稳定性与显式 emotion 区分；
- 全局本机 TTS 优先级单飞调度器 LocalTtsScheduler（P0 > P1 > P2、max_workers=1、is_stale 跳过、干净 shutdown）；
- 启动后低优静默预热机制（门控、去重、单次上限、P0/P1 让路、快速中止零残留线程）；
- 6 类 12 句休眠离线语音激活：low_battery / cpu_hot / daily_lot_best / codex_unlock / weekly_letter / focus_todo_done。
"""
from __future__ import annotations

import ast
from datetime import date, datetime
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
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (ROOT, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

import daily_lot
from desktop_memory import DesktopMemory
import desktop_shell
from desktop_shell import DesktopShell
from focus_timer import FocusDialog, Pomodoro
from focus_todo import FocusTodoStore
from miku_services.event_tts_cache import (
    DEFAULT_API_EVENT_SLA_MS,
    DEFAULT_LOCAL_EVENT_SLA_MS,
    DEFAULT_NO_FALLBACK_EVENT_SLA_MS,
    resolve_event_sla_ms,
)
from miku_services.voice_text_and_pack import build_event_tts_plan, is_tier1_instant_event
from miku_services.voice_tts_scheduler import (
    LocalTtsScheduler,
    P0_CHAT,
    P1_EVENT,
    P2_WARMUP,
    build_warmup_candidates,
)
from settings_store import Store
from system_sensors import (
    BatteryStatus,
    CpuLoadSampler,
    SystemSensorMonitor,
    poll_controller_system_sensors,
)
import voice_engine
from voice_engine import VoiceManager


WAV_SAMPLE = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
WAV_ALT = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x07" * 32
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
        {"id": "gift_1", "category": "gift_daifuku", "file": "gift_1.wav", "text": "谢谢你的大福", "duration_s": 1.3},
        {"id": "gift_c", "category": "gift_candy", "file": "gift_c.wav", "text": "草莓糖真甜", "duration_s": 1.2},
        {"id": "ms_1", "category": "music_switch", "file": "ms_1.wav", "text": "切到新歌啦", "duration_s": 1.3},
        {"id": "gm_1", "category": "greeting_morning", "file": "gm_1.wav", "text": "早安呀", "duration_s": 1.2},
        {"id": "lb_1", "category": "low_battery", "file": "lb_1.wav", "text": "电量快见底啦", "duration_s": 1.2},
        {"id": "ch_1", "category": "cpu_hot", "file": "ch_1.wav", "text": "电脑发烫啦", "duration_s": 1.2},
    ]
    for clip in clips:
        (pack_dir / clip["file"]).write_bytes(WAV_SAMPLE)
    (pack_dir / "manifest.json").write_text(
        json.dumps({"version": 1, "clips": clips}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return pack_dir


def _make_fake_controller(root: Path, *, overrides: dict | None = None, smoke_test: bool = True, offline: bool = False):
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

    return SimpleNamespace(
        store=store,
        closing=False,
        paused=False,
        manual_hidden=False,
        speech_suppressed=False,
        meeting_dnd_active=False,
        active_mode="normal",
        voice_until=0.0,
        player=None,
        args=SimpleNamespace(smoke_test=smoke_test, offline=offline),
        unsolicited_allowed=lambda: True,
        play_voice=_play_voice,
        played=played,
    )


class ArchitectureAndPureStdlibTests(unittest.TestCase):
    """验证 voice_engine.py 行数红线、纯标准库零 PySide6 与物理零 GetWindowTextW。"""

    def test_line_budget_and_pure_scheduler_zero_qt(self):
        ve_lines = len((ROOT / "miku_services" / "voice_engine.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(ve_lines, 980, f"miku_services/voice_engine.py 当前 {ve_lines} 行，应 < 980")

        sched_src = (ROOT / "miku_services" / "voice_tts_scheduler.py").read_text(encoding="utf-8")
        tree = ast.parse(sched_src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotEqual(node.id, "GetWindowTextW")
            elif isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "GetWindowTextW")

        probe = (
            "import sys; "
            "import miku_services.voice_tts_scheduler, miku_services.event_tts_cache; "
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


class LocalTtsSchedulerTests(unittest.TestCase):
    """验证全局本机 TTS 优先级队列 P0 > P1 > P2、max_workers=1 单飞互斥、is_stale 跳过与干净退出。"""

    def test_priority_ordering_single_flight_stale_skip_and_clean_shutdown(self):
        sched = LocalTtsScheduler(max_workers=1)
        gate = threading.Event()
        blocker_entered = threading.Event()
        order: list[str] = []
        done_all = threading.Event()
        active_now = 0
        max_concurrency = 0
        count_lock = threading.Lock()

        def _track(name: str, *, block: bool = False, final: bool = False):
            nonlocal active_now, max_concurrency
            with count_lock:
                active_now += 1
                max_concurrency = max(max_concurrency, active_now)
            if block:
                blocker_entered.set()
                gate.wait(timeout=2.0)
            order.append(name)
            time.sleep(0.01)
            with count_lock:
                active_now -= 1
            if final:
                done_all.set()

        # 占住唯一 worker，再乱序压入 P2 / P1 / 过期 P1 / P0
        self.assertTrue(sched.submit(lambda: _track("blocker", block=True), priority=P1_EVENT))
        self.assertTrue(blocker_entered.wait(timeout=1.5))

        stale_flag = [False]
        self.assertTrue(sched.submit(lambda: _track("p2_warm", final=True), priority=P2_WARMUP))
        self.assertTrue(sched.submit(lambda: _track("p1_stale"), priority=P1_EVENT, is_stale=lambda: stale_flag[0]))
        self.assertTrue(sched.submit(lambda: _track("p1_event"), priority=P1_EVENT))
        self.assertTrue(sched.submit(lambda: _track("p0_chat"), priority=P0_CHAT))
        self.assertTrue(sched.has_higher_priority_pending())
        # 在出队前把中间 P1 标为过期 -> 必须零开销跳过
        stale_flag[0] = True

        gate.set()
        self.assertTrue(done_all.wait(timeout=3.0))
        self.assertEqual(order, ["blocker", "p0_chat", "p1_event", "p2_warm"])
        self.assertEqual(max_concurrency, 1)
        self.assertFalse(sched.has_higher_priority_pending())

        # shutdown(wait=True) 后所有 worker 干净退出、零残留线程，且拒绝新任务
        sched.shutdown(wait=True, timeout=2.0)
        self.assertTrue(sched.closed)
        self.assertEqual(sched.active_worker_threads(), ())
        self.assertFalse(sched.submit(lambda: None, priority=P0_CHAT))


class DynamicEventTieringSlaAndDecouplingTests(unittest.TestCase):
    """验证 voice_pack_enabled 解绑、Tier 1/2 策略、自适应 SLA、缓存抢占与跨整点情绪键稳定性。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="miku-v41-dyn-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets_dir = self.root / "assets"
        _create_sample_voice_pack(self.assets_dir)

    def test_decoupled_voice_pack_disabled_still_plays_dynamic_event_tts(self):
        ctrl = _make_fake_controller(
            self.root / "decoupled",
            overrides={
                "voice_pack_enabled": False,
                "tts_mode": "local",
                "tts_event_dynamic_local": True,
            },
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        # 关闭离线包 + 不传 text -> 仍返回 False（保护旧行为）
        self.assertFalse(mgr.play_event("greeting_morning", now=10.0))

        # 关闭离线包 + 开启本机动态事件 TTS + 传 text -> 正常动态合成播放！
        with patch("voice_engine.synthesize_local_tts", return_value=(WAV_ALT, ".wav")):
            self.assertTrue(mgr.play_event("greeting_morning", text="早安呀，今天也一起加油！", now=20.0))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1))
            self.assertEqual(Path(ctrl.played[0]["path"]).parent, mgr.event_tts_cache.cache_dir)

        # 关闭离线包 + API 动态事件配额用尽 -> 不得偷播离线包，安全返回 False
        ctrl.store.settings.update(
            tts_mode="api",
            tts_event_dynamic_api=True,
            tts_event_api_daily_limit=0,
            tts_api_provider="fish",
            tts_api_key="sk-test",
            tts_api_voice="ref_1",
        )
        self.assertFalse(mgr.play_event("music_switch", text="换了一首新歌", now=100.0))
        self.assertEqual(len(ctrl.played), 1)

    def test_tier1_instant_offline_zero_latency_background_record_and_cache_preemption(self):
        for cat in ("headpat", "headpat_triple", "gift_candy", "gift_daifuku", "gift_leek", "gift_rice"):
            self.assertTrue(is_tier1_instant_event(cat))
        self.assertFalse(is_tier1_instant_event("music_switch"))
        self.assertFalse(is_tier1_instant_event("vocaloid_egg"))

        ctrl = _make_fake_controller(
            self.root / "tier1",
            overrides={"voice_pack_enabled": True, "tts_mode": "local", "tts_event_dynamic_local": True},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        synth_gate = threading.Event()
        synth_calls: list[str] = []

        def _slow_local(_url, text, **_kw):
            synth_calls.append(text)
            synth_gate.wait(timeout=2.0)
            return WAV_ALT, ".wav"

        with patch("voice_engine.synthesize_local_tts", side_effect=_slow_local):
            # 1) 首次未命中：0ms 立即同步播离线包，不启动 SLA 定时器，后台 P2 静默补录
            t0 = time.perf_counter()
            self.assertTrue(mgr.play_event("gift_daifuku", text="软糯的抹茶大福真好吃！", now=10.0))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 80.0)
            self.assertEqual(len(ctrl.played), 1)
            self.assertIn("voice_pack", ctrl.played[0]["path"])
            self.assertFalse(mgr._event_sla_timer.isActive())

            # 放行后台 P2 补录 -> 写盘缓存但不二次插播
            synth_gate.set()
            self.assertTrue(_pump_until(self.app, lambda: len(list(mgr.event_tts_cache.cache_dir.glob("*.wav"))) == 1))
            time.sleep(0.05)
            self.app.processEvents()
            self.assertEqual(len(ctrl.played), 1)

            # 2) 第二次同句：0ms 直接命中缓存播放动态音频，并递增 _tts_gen 抢占旧播报！
            gen_before = mgr._tts_gen
            self.assertTrue(mgr.play_event("gift_daifuku", text="软糯的抹茶大福真好吃！", now=20.0))
            self.assertGreater(mgr._tts_gen, gen_before, "缓存命中必须调用 _next_gen() 抢占旧播放")
            self.assertEqual(len(ctrl.played), 2)
            self.assertEqual(Path(ctrl.played[-1]["path"]).parent, mgr.event_tts_cache.cache_dir)
            self.assertEqual(len(synth_calls), 1)

    def test_adaptive_tier2_sla_and_explicit_override_and_timeout_cache_warming(self):
        ctrl = _make_fake_controller(
            self.root / "tier2_sla",
            overrides={"voice_pack_enabled": True, "tts_mode": "local", "tts_event_dynamic_local": True},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        # 保留向后兼容常量 450.0，同时默认按后端自适应 SLA
        self.assertEqual(VoiceManager.DEFAULT_EVENT_SLA_MS, 450.0)
        self.assertEqual(
            resolve_event_sla_ms(mgr, ctrl.store.settings, tts_mode="local", category="music_switch", has_fallback=True),
            DEFAULT_LOCAL_EVENT_SLA_MS,
        )
        self.assertEqual(
            resolve_event_sla_ms(mgr, ctrl.store.settings, tts_mode="api", category="music_switch", has_fallback=True),
            DEFAULT_API_EVENT_SLA_MS,
        )
        self.assertEqual(
            resolve_event_sla_ms(mgr, ctrl.store.settings, tts_mode="local", category="vocaloid_egg", has_fallback=True),
            DEFAULT_NO_FALLBACK_EVENT_SLA_MS,
        )
        self.assertEqual(
            resolve_event_sla_ms(mgr, ctrl.store.settings, tts_mode="local", category="music_switch", has_fallback=False),
            DEFAULT_NO_FALLBACK_EVENT_SLA_MS,
        )

        # 读取自定义设置项契约
        custom_settings = {"tts_event_local_sla_ms": 2600, "tts_event_api_sla_ms": 1500}
        self.assertEqual(
            resolve_event_sla_ms(mgr, custom_settings, tts_mode="local", category="milestone", has_fallback=True),
            2600.0,
        )
        self.assertEqual(
            resolve_event_sla_ms(mgr, custom_settings, tts_mode="api", category="milestone", has_fallback=True),
            1500.0,
        )

        # 覆写 manager._event_sla_ms 或构造显式传 event_sla_ms 必须优先尊重
        mgr._event_sla_ms = 95.0
        self.assertEqual(
            resolve_event_sla_ms(mgr, custom_settings, tts_mode="local", category="vocaloid_egg", has_fallback=False),
            95.0,
        )

        mgr_exp = VoiceManager(ctrl, assets_dir=self.assets_dir, event_sla_ms=70.0)
        self.addCleanup(mgr_exp.close)
        self.assertEqual(
            resolve_event_sla_ms(mgr_exp, custom_settings, tts_mode="local", category="vocaloid_egg", has_fallback=False),
            70.0,
        )

        # Tier 2 超时不中断有效合成：超时回退离线包，后台合成完写盘入缓存，不二次串播，下次 0ms 命中
        gate = threading.Event()
        calls = []

        def _slow_tier2(_url, text, **_kw):
            calls.append(text)
            gate.wait(timeout=2.0)
            return WAV_ALT, ".wav"

        with patch("voice_engine.synthesize_local_tts", side_effect=_slow_tier2):
            self.assertTrue(mgr_exp.play_event("music_switch", text="换到这首旋律好好听呀", now=10.0))
            self.assertTrue(_pump_until(self.app, lambda: len(ctrl.played) == 1, timeout_ms=1000))
            self.assertIn("voice_pack", ctrl.played[-1]["path"])
            gate.set()
            self.assertTrue(_pump_until(self.app, lambda: len(list(mgr_exp.event_tts_cache.cache_dir.glob("*.wav"))) == 1))
            time.sleep(0.05)
            self.app.processEvents()
            self.assertEqual(len(ctrl.played), 1, "迟到合成绝不二次串播")

            self.assertTrue(mgr_exp.play_event("music_switch", text="换到这首旋律好好听呀", now=80.0))
            self.assertEqual(len(ctrl.played), 2)
            self.assertEqual(Path(ctrl.played[-1]["path"]).parent, mgr_exp.event_tts_cache.cache_dir)
            self.assertEqual(len(calls), 1)

    def test_auto_mood_cache_key_stable_across_hours_while_preserving_explicit_emotion(self):
        settings = {"tts_mode": "local", "tts_local_url": "http://127.0.0.1:9880", "tts_local_mood": "auto", "tts_local_speed": 0.98}
        avail = ("default", "sweet", "lively", "warm", "soft")

        # 跨整点（14 点 vs 22 点 vs 23 点 vs 3 点）：同句同分类缓存键必须完全一致
        keys_unmapped = set()
        keys_neutral = set()
        for hr in (3, 14, 22, 23):
            p1 = build_event_tts_plan(settings, category="custom_unmapped", clean_text="今天天气真舒服呀", tts_mode="local", eff_hour=hr, available_moods=avail)
            keys_unmapped.add((p1["voice_key"], p1["emotion"], p1["speed"]))
            p2 = build_event_tts_plan(settings, category="music_switch", clean_text="换一首轻快的歌", tts_mode="local", eff_hour=hr, emotion="neutral", available_moods=avail)
            keys_neutral.add((p2["voice_key"], p2["emotion"], p2["speed"]))
        self.assertEqual(len(keys_unmapped), 1, f"跨整点不应分裂缓存键: {keys_unmapped}")
        self.assertEqual(len(keys_neutral), 1, f"显式 neutral 跨整点不应分裂缓存键: {keys_neutral}")

        # 显式不同 emotion 仍严格区分缓存键
        p_happy = build_event_tts_plan(settings, category="music_switch", clean_text="同一句台词", tts_mode="local", eff_hour=14, emotion="happy", available_moods=avail)
        p_gentle = build_event_tts_plan(settings, category="music_switch", clean_text="同一句台词", tts_mode="local", eff_hour=14, emotion="gentle", available_moods=avail)
        p_shy = build_event_tts_plan(settings, category="music_switch", clean_text="同一句台词", tts_mode="local", eff_hour=14, emotion="shy", available_moods=avail)
        self.assertEqual(len({(p["voice_key"], p["emotion"], p["speed"]) for p in (p_happy, p_gentle, p_shy)}), 3)

    def test_global_single_flight_across_chat_stream_and_event_tts(self):
        ctrl = _make_fake_controller(
            self.root / "single_flight",
            overrides={"voice_pack_enabled": False, "tts_mode": "local", "tts_event_dynamic_local": True},
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir, event_sla_ms=1500.0)
        self.addCleanup(mgr.close)

        cur = 0
        peak = 0
        lock = threading.Lock()
        event_entered = threading.Event()
        release_event = threading.Event()
        synth_texts: list[str] = []

        def _counting_synth(_url, text, **_kw):
            nonlocal cur, peak
            with lock:
                cur += 1
                peak = max(peak, cur)
            synth_texts.append(text)
            if text == "动态事件先入队":
                event_entered.set()
                release_event.wait(timeout=2.0)
            else:
                time.sleep(0.02)
            with lock:
                cur -= 1
            return WAV_SAMPLE, ".wav"

        with patch("voice_engine.synthesize_local_tts", side_effect=_counting_synth):
            # 1) P1 动态事件先进入唯一 worker 并持锁运行
            self.assertTrue(mgr.play_event("music_switch", text="动态事件先入队", now=10.0))
            self.assertTrue(event_entered.wait(timeout=1.5))
            # 2) 在途期间投递 P0 流式对话两句：必须排队等待单飞释放，绝不并发冲击本机 GPU
            self.assertGreaterEqual(mgr.feed_stream_delta(88, "流式第一句！", phase="answer"), 1)
            self.assertGreaterEqual(mgr.finish_stream_speech(88, "流式第一句！流式第二句！"), 1)
            time.sleep(0.04)
            self.assertEqual(synth_texts, ["动态事件先入队"], "单飞锁占用期间 P0 不得并行打入 /tts")
            release_event.set()
            self.assertTrue(_pump_until(self.app, lambda: len(synth_texts) == 3, timeout_ms=3000))
            self.assertEqual(peak, 1, f"本机 TTS 全链路并发峰值必须为 1，实测 {peak}")
            self.assertEqual(synth_texts, ["动态事件先入队", "流式第一句！", "流式第二句！"])


class LocalWarmupTests(unittest.TestCase):
    """验证启动后低优静默预热机制：门控、跳过已缓存、上限控制、P0/P1 让路与关闭零残留。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="miku-v41-warm-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets_dir = self.root / "assets"
        _create_sample_voice_pack(self.assets_dir)

    def test_warmup_candidates_cover_greetings_and_vocaloid_eggs_with_cap(self):
        cands = build_warmup_candidates(9, max_items=10)
        self.assertEqual(len(cands), 10)
        cats = [c[0] for c in cands]
        self.assertIn("greeting_morning", cats)
        self.assertIn("vocaloid_egg", cats)

    def test_warmup_gates_skips_cached_respects_cap_and_stops_cleanly(self):
        # 1) smoke_test / offline / warmup_enabled=False 时严格禁止预热
        ctrl_smoke = _make_fake_controller(
            self.root / "w_smoke",
            overrides={"tts_mode": "local", "tts_event_dynamic_local": True, "tts_event_warmup_enabled": True},
            smoke_test=True,
        )
        mgr_smoke = VoiceManager(ctrl_smoke, assets_dir=self.assets_dir)
        self.addCleanup(mgr_smoke.close)
        self.assertFalse(mgr_smoke.schedule_local_warmup(delay_sec=0.0, item_interval_sec=0.0))

        ctrl_off = _make_fake_controller(
            self.root / "w_off",
            overrides={"tts_mode": "local", "tts_event_dynamic_local": True, "tts_event_warmup_enabled": False},
            smoke_test=False,
        )
        mgr_off = VoiceManager(ctrl_off, assets_dir=self.assets_dir)
        self.addCleanup(mgr_off.close)
        self.assertFalse(mgr_off.schedule_local_warmup(delay_sec=0.0, item_interval_sec=0.0))

        # 2) 正常本机模式：健康就绪后慢速预热未命中条目、跳过已缓存条目、严守上限
        ctrl = _make_fake_controller(
            self.root / "w_ok",
            overrides={"tts_mode": "local", "tts_event_dynamic_local": True, "tts_event_warmup_enabled": True},
            smoke_test=False,
            offline=False,
        )
        mgr = VoiceManager(ctrl, assets_dir=self.assets_dir)
        self.addCleanup(mgr.close)

        # 预先缓存第 1 句，验证预热会跳过它而不重复合成
        pre_text = "早安呀，这句已经缓存过啦！"
        pre_plan = build_event_tts_plan(
            ctrl.store.settings, category="greeting_morning", clean_text=pre_text,
            tts_mode="local", eff_hour=9, available_moods=("default", "lively"),
        )
        pre_key = mgr.event_tts_cache.make_key(
            pre_plan["tts_mode"], pre_plan["endpoint_key"], pre_plan["voice_key"],
            pre_plan["emotion"], pre_plan["speed"], pre_text,
        )
        mgr.event_tts_cache.put(pre_key, WAV_SAMPLE, ".wav")

        warmed_texts: list[str] = []

        def _fake_synth(_url, text, **_kw):
            warmed_texts.append(text)
            return WAV_ALT, ".wav"

        cands = [
            ("greeting_morning", pre_text, None),
            ("greeting_morning", "早安呀，第一句新预热！", None),
            ("vocaloid_egg", "千本樱的前奏响起来啦！", "happy"),
            ("vocaloid_egg", "超过上限不该被预热的第三句", "happy"),
        ]
        with patch("voice_engine.check_local_tts_health", return_value=(True, "ok", {"ok": True, "moods": ["default", "lively"]})), \
             patch("voice_engine.synthesize_local_tts", side_effect=_fake_synth):
            self.assertTrue(mgr.schedule_local_warmup(delay_sec=0.01, item_interval_sec=0.02, max_items=2, candidates=cands))
            self.assertTrue(_pump_until(self.app, lambda: mgr._warmup_controller.warmed_count == 2, timeout_ms=2500))
            time.sleep(0.06)
            self.assertEqual(warmed_texts, ["早安呀，第一句新预热！", "千本樱的前奏响起来啦！"])

        # shutdown 后预热线程与调度器 worker 均干净退出
        mgr.stop_local_warmup(wait=True)
        mgr._local_scheduler.shutdown(wait=True, timeout=2.0)
        self.assertFalse(mgr._warmup_controller.is_running())
        self.assertEqual(mgr._local_scheduler.active_worker_threads(), ())


class DormantOfflineVoiceActivationTests(unittest.TestCase):
    """验证 6 类共 12 句休眠离线语音资产的真实业务触发点全部激活且遵守门控。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="miku-v41-dormant-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_sensors_trigger_low_battery_and_cpu_hot_voice_events(self):
        voice_calls: list[tuple[str, dict]] = []
        bat_box = [BatteryStatus(True, False, 12)]
        cpu_box = [91.0]

        class _ConstCpu:
            def sample(self):
                return cpu_box[0]

        pet = SimpleNamespace(
            state="idle",
            is_pajama=False,
            skin_key="kimono",
            dragging=False,
            press=None,
            cpu_fan_until=0.0,
            weather_visible=lambda: True,
            bubble=SimpleNamespace(isVisible=lambda: False, say=MagicMock()),
            frame_scheduler=SimpleNamespace(boost=MagicMock()),
            timer=object(),
        )
        ctrl = SimpleNamespace(
            closing=False,
            active_mode="normal",
            paused=False,
            manual_hidden=False,
            speech_suppressed=False,
            store=SimpleNamespace(settings={"system_sensors": True}),
            pet=pet,
            ambience=SimpleNamespace(umbrella=0.0),
            system_sensors=SystemSensorMonitor(
                battery_reader=lambda: bat_box[0],
                cpu_sampler=_ConstCpu(),
            ),
            play_voice_event=lambda cat, **kw: (voice_calls.append((cat, kw)), True)[1],
        )

        # 1) 低电量 -> low_battery
        alert_bat = poll_controller_system_sensors(ctrl, 100.0)
        self.assertIsNotNone(alert_bat)
        self.assertEqual(alert_bat.kind, "low_battery")
        self.assertEqual([c for c, _ in voice_calls], ["low_battery"])
        self.assertTrue(voice_calls[-1][1].get("unsolicited"))

        # 2) 恢复插电后持续高 CPU -> cpu_hot（先记录高负载起点，再 25s 后触发）
        bat_box[0] = BatteryStatus(True, True, 80)
        self.assertIsNone(poll_controller_system_sensors(ctrl, 110.0))
        alert_cpu = poll_controller_system_sensors(ctrl, 136.0)
        self.assertIsNotNone(alert_cpu)
        self.assertEqual(alert_cpu.kind, "cpu_hot")
        self.assertEqual([c for c, _ in voice_calls], ["low_battery", "cpu_hot"])

    def test_desktop_shell_triggers_daily_lot_best_codex_unlock_and_weekly_letter(self):
        voice_calls: list[str] = []

        class _FakeCtrl(QObject):
            def __init__(self, root: Path):
                super().__init__()
                self.store = Store(root)
                self.closing = False
                self.active_mode = "normal"
                self.paused = False
                self.manual_hidden = False
                self.speech_suppressed = False
                self.meeting_dnd_active = False
                self.delivery = SimpleNamespace(active=False)
                self.bridge = SimpleNamespace(busy=False)
                self.desktop_state = SimpleNamespace(note=MagicMock())
                self.pet = SimpleNamespace(
                    receive_comfort=MagicMock(return_value=True),
                    perform_action=MagicMock(),
                    start_petal_celebration=MagicMock(),
                    bubble=SimpleNamespace(say=MagicMock()),
                )
                self.panel = None
                self.weekly_letter_dialog = None
                self.codex_dialog = None
                self.local_now = lambda: datetime(2026, 4, 5, 10, 0)

            def play_ui_sfx(self, _kind):
                return False

            def play_voice_event(self, cat, **_kw):
                voice_calls.append(cat)
                return True

        ctrl = _FakeCtrl(self.root / "shell_data")
        self.addCleanup(lambda: (self.app.processEvents(), ctrl.deleteLater(), self.app.processEvents()))
        shell = DesktopShell(ctrl)

        # 1) 抽签：节气/天气共振上上签 & 显式大吉 -> daily_lot_best；无天时普通上上签 -> daily_lot_great
        cherry_lot = next(it for it in daily_lot.LOT_POOL if it.id == "spr_cherry")
        shell.on_daily_lot_drawn({"day": "2026-04-05", "lot": cherry_lot, "term": "清明", "weather": "clear"})
        self.assertEqual(voice_calls[-1], "daily_lot_best")

        shell.on_daily_lot_drawn({"lot": SimpleNamespace(flower="玉兰", rank="大吉", language="瑞气盈门", accent="#d88a96")})
        self.assertEqual(voice_calls[-1], "daily_lot_best")

        shell.on_daily_lot_drawn({"lot": SimpleNamespace(flower="山茶", rank="上上签", language="春风得意", accent="#d88a96")})
        self.assertEqual(voice_calls[-1], "daily_lot_great")

        # 2) 新解锁图鉴 -> codex_unlock；重复记录同一已解锁图鉴不重复误播
        voice_calls.clear()
        self.assertTrue(shell.record_codex_festival("mid_autumn", day=date(2026, 9, 25), sync=True))
        self.assertEqual(voice_calls, ["codex_unlock"])
        # 同节日再次触发（次年新事件，条目早已点亮）-> 不再重复触发 codex_unlock
        self.assertTrue(shell.record_codex_festival("mid_autumn", day=date(2027, 9, 15), sync=True))
        self.assertEqual(voice_calls, ["codex_unlock"])

        # 3) 打开/新生成花间周记 -> weekly_letter
        voice_calls.clear()
        fake_dlg = SimpleNamespace(isVisible=lambda: True)
        with patch.object(desktop_shell, "open_shell_weekly_letter", return_value=fake_dlg):
            got = shell.open_weekly_letter("week")
        self.assertIs(got, fake_dlg)
        self.assertEqual(voice_calls, ["weekly_letter"])

    def test_focus_dialog_todo_completion_triggers_focus_todo_done_via_timer_parent(self):
        voice_calls: list[tuple[str, dict]] = []

        class _FakeOwner(QObject):
            def __init__(self):
                super().__init__()
                self.closing = False

            def play_voice_event(self, cat, **kw):
                voice_calls.append((cat, kw))
                return True

        owner = _FakeOwner()
        self.addCleanup(owner.deleteLater)
        pomodoro = Pomodoro(owner, clock=lambda: 100.0)
        todo_store = FocusTodoStore(self.root / "focus_data")
        dlg = FocusDialog(pomodoro, todo_store=todo_store, day_provider=lambda: date(2026, 12, 8))
        self.addCleanup(dlg.close)
        dlg.present()
        self.app.processEvents()

        dlg.todo_section.input.setText("写完动态事件测试")
        dlg.todo_section.add_button.click()
        self.app.processEvents()

        cb = dlg.todo_section.checkboxes()[0]
        cb.setChecked(True)
        self.app.processEvents()
        self.assertEqual(len(voice_calls), 1)
        self.assertEqual(voice_calls[0][0], "focus_todo_done")
        self.assertTrue(voice_calls[0][1].get("allow_in_focus"))
        self.assertIn("写完动态事件测试", voice_calls[0][1].get("text", ""))

        # 取消勾选绝不再次触发语音
        cb.setChecked(False)
        self.app.processEvents()
        self.assertEqual(len(voice_calls), 1)


if __name__ == "__main__":
    unittest.main()

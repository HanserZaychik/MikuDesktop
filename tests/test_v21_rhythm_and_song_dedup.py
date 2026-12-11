# -*- coding: utf-8 -*-
"""MikuDesktop v2.1 专项综合测试：
1. 双维度可控主动互动节奏（settings_store 持久化、IdleGestureSchedule 四档倍率与防爆发、
   BehaviorEngine 拆分随机搭话/回来打招呼、设置页双视图自定义间隔与 150% DPI 零截断、
   右键「陪伴模式 → 互动节奏」快捷热切换与零懒加载触发）；
2. 4 层曲目防复读与新鲜度冷却门控（DesktopState 25m 退场 / 45m 冷却 / 12m 未切老化、
   api_protocol 近 8 轮去重与非音乐话题抑止 [常听曲目]、BehaviorEngine 3h 冷却与跳过 return/break、
   OfflineCompanionEngine 45m 防复读、ReplyDelivery 自动回写冷却状态）；
3. v2.1 / 2.1.0 版本号同步与菜单/几何硬红线守卫。
"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]

from agenda import Agenda
import behavior
import desktop_state as ds
from edge_autonomy import EdgeAutonomySchedule
from fufu_event import FufuEventSchedule
from idle_events import (
    AUTONOMY_PACE_PROFILES,
    IdleGestureSchedule,
    autonomy_pace_profile,
    normalize_autonomy_pace,
)
from miku_core.app_meta import APP_SEMVER, APP_VERSION
from miku_services.api_protocol import (
    _build_memory_companion_hints,
    _format_desktop_context,
    prepare_turn_music_context,
)
from offline_companion import OfflineCompanionEngine
from settings_store import AUTONOMY_PACES, DEFAULTS, Store

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QScrollArea
    import main


class V21PureRhythmAndSongDedupTests(unittest.TestCase):
    """纯标准库零 Qt 单元测试：双维度互动节奏引擎 + 4 层曲目防复读。"""

    def test_v21_meta_and_settings_store_persistence_and_normalization(self):
        self.assertEqual(APP_VERSION, "v2.1")
        self.assertEqual(APP_SEMVER, "2.1.0")
        self.assertEqual(tuple(AUTONOMY_PACES.keys()), ("lively", "balanced", "calm", "still"))
        self.assertEqual(DEFAULTS["autonomy_pace"], "balanced")
        self.assertTrue(DEFAULTS["proactive_chat"])
        self.assertTrue(DEFAULTS["proactive_return"])

        with tempfile.TemporaryDirectory(prefix="miku-v21-store-") as td:
            root = Path(td)
            (root / "settings.json").write_text(
                json.dumps(
                    {
                        "autonomy_pace": "invalid_pace",
                        "proactive_chat": False,
                        "proactive_return": True,
                        "interval_min": 60,
                        "interval_max": 20,
                    }
                ),
                encoding="utf-8",
            )
            st = Store(root)
            self.assertEqual(st.settings["autonomy_pace"], "balanced")
            self.assertFalse(st.settings["proactive_chat"])
            self.assertTrue(st.settings["proactive_return"])
            self.assertEqual(st.settings["interval_min"], 60)
            self.assertEqual(st.settings["interval_max"], 60)

            st.settings["autonomy_pace"] = "calm"
            st.settings["interval_min"] = 12
            st.settings["interval_max"] = 28
            st.save_settings()
            reloaded = Store(root)
            self.assertEqual(reloaded.settings["autonomy_pace"], "calm")
            self.assertEqual(reloaded.settings["interval_min"], 12)
            self.assertEqual(reloaded.settings["interval_max"], 28)

    def test_idle_fufu_edge_schedules_respect_all_four_autonomy_paces(self):
        self.assertEqual(normalize_autonomy_pace("CALM"), "calm")
        self.assertEqual(normalize_autonomy_pace("bad"), "balanced")
        self.assertFalse(autonomy_pace_profile("still")["enabled"])
        self.assertLess(
            float(AUTONOMY_PACE_PROFILES["lively"]["interval_scale"]),
            float(AUTONOMY_PACE_PROFILES["balanced"]["interval_scale"]),
        )
        self.assertGreater(
            float(AUTONOMY_PACE_PROFILES["calm"]["interval_scale"]),
            float(AUTONOMY_PACE_PROFILES["balanced"]["interval_scale"]),
        )

        # 1) still 模式下三个调度器均永不触发
        idle = IdleGestureSchedule(100.0, rng=random.Random(1))
        fufu = FufuEventSchedule(100.0, rng=random.Random(1))
        edge = EdgeAutonomySchedule(100.0, rng=random.Random(1))
        for sch in (idle, fufu, edge):
            sch.set_pace("still", now=100.0)
        for t in (200.0, 260.0, 320.0, 600.0, 900.0):
            self.assertFalse(idle.due(t, available=True, ready=True))
            self.assertFalse(fufu.due(t, 14, available=True, ready=True))
            self.assertFalse(edge.due(t, available=True, ready=True))

        # 2) lively 比 calm 显著更早到达首次检查窗，且从 still 切回不会瞬间爆发
        idle_lively = IdleGestureSchedule(0.0, rng=random.Random(7))
        idle_lively.set_pace("lively", now=0.0)
        idle_calm = IdleGestureSchedule(0.0, rng=random.Random(7))
        idle_calm.set_pace("calm", now=0.0)
        self.assertLess(idle_lively._effective_first_after(), idle_calm._effective_first_after())
        self.assertLess(idle_lively._effective_cooldown(), idle_calm._effective_cooldown())

        idle_from_still = IdleGestureSchedule(0.0, rng=random.Random(7))
        idle_from_still.set_pace("still", now=0.0)
        idle_from_still.due(500.0, available=True, ready=True)
        idle_from_still.set_pace("lively", now=500.0)
        self.assertFalse(idle_from_still.due(501.0, available=True, ready=True))

    def test_behavior_engine_splits_return_and_chat_and_throttles_top_song(self):
        # 1) 仅开启离开回来打招呼，关闭定时随机搭话
        eng_ret_only = behavior.BehaviorEngine(
            {"proactive": True, "proactive_return": True, "proactive_chat": False, "quiet_hours": None, "break_after_minutes": 0},
            rng=random.Random(42),
            top_song="Hand in Hand",
        )
        eng_ret_only.tick(0.0, 0.0, 14)
        # 超过定时搭话间隔仍不触发 chat
        for t in range(30, 3600, 30):
            ev = eng_ret_only.tick(float(t), 10.0, 14)
            self.assertIsNone(ev, f"proactive_chat=False 不应触发随机搭话: {ev}")
        # 空闲 4 分钟后回来，应触发 return 且不自动注入 top_song
        eng_ret_only.tick(3600.0, 240.0, 14)
        ev_ret = eng_ret_only.tick(3605.0, 1.0, 14)
        self.assertIsNotNone(ev_ret)
        assert ev_ret is not None
        self.assertEqual(ev_ret.kind, "return")
        self.assertNotIn("Hand in Hand", ev_ret.context)

        # 2) 仅开启定时随机搭话，关闭离开回来打招呼 + 短自定义间隔加速首聊
        eng_chat_only = behavior.BehaviorEngine(
            {
                "proactive": True,
                "proactive_return": False,
                "proactive_chat": True,
                "interval_min": 4,
                "interval_max": 6,
                "quiet_hours": None,
                "break_after_minutes": 0,
            },
            rng=random.Random(99),
            top_song="Hand in Hand",
        )
        eng_chat_only.tick(0.0, 0.0, 14)
        eng_chat_only.tick(10.0, 240.0, 14)
        self.assertIsNone(eng_chat_only.tick(12.0, 1.0, 14), "proactive_return=False 不应触发回来打招呼")
        # 标记 Hand in Hand 刚被提过 -> 45 分钟内即使触发 chat 也绝不复读该曲
        eng_chat_only.mark_song_mentioned("Hand in Hand", 15.0)
        got_chat = []
        for t in range(30, 1800, 30):
            ev = eng_chat_only.tick(float(t), 5.0, 14)
            if ev is not None:
                got_chat.append(ev)
                self.assertNotIn("Hand in Hand", ev.context)
                self.assertNotIn("Hand in Hand", ev.fallback)
        self.assertGreaterEqual(len(got_chat), 2)

    def test_four_layer_song_dedup_freshness_and_music_question_escape(self):
        self.assertEqual(ds.MUSIC_MINUTES, 25)
        with tempfile.TemporaryDirectory(prefix="miku-v21-ds-") as td:
            agenda = Agenda(td)
            state = ds.DesktopState()
            wall = datetime(2026, 12, 11, 15, 0)

            # 1) 刚切到新歌：新鲜可用
            state.observe_music("playing", "Tell Your World", 100.0, source_app="QQMusic.exe")
            snap_fresh = state.snapshot(120.0, wall, "sing", "playing", "Tell Your World", agenda, music_source_app="QQMusic.exe")
            self.assertEqual(snap_fresh["current_song"], "Tell Your World")
            self.assertEqual(snap_fresh["current_song_age_sec"], 20)

            # 2) Miku 在回复中提过一次后，45 分钟内主动搭话与普通闲聊自动剥离该歌，但用户明确问歌时准确保留
            matched = state.note_reply_text("刚刚听着《Tell Your World》节奏好轻快呢♪", 130.0)
            self.assertIn("Tell Your World", matched)
            snap_after = state.snapshot(200.0, wall, "sing", "playing", "Tell Your World", agenda, music_source_app="QQMusic.exe")
            self.assertIn("Tell Your World", snap_after.get("song_mentioned_recently", []))

            ctx_proactive, inc_top_p, excl_p = prepare_turn_music_context(
                {"desktop": snap_after}, kind="proactive", user_text="", history_snapshot=[]
            )
            self.assertNotIn("current_song", ctx_proactive["desktop"])
            self.assertFalse(inc_top_p)
            self.assertIn(ds.normalize_song_key("Tell Your World"), excl_p)

            ctx_casual, inc_top_c, _ = prepare_turn_music_context(
                {"desktop": snap_after}, kind="chat", user_text="今天好累，晚饭吃什么好呢", history_snapshot=[]
            )
            self.assertNotIn("current_song", ctx_casual["desktop"])
            self.assertFalse(inc_top_c)

            ctx_ask, inc_top_a, _ = prepare_turn_music_context(
                {"desktop": snap_after}, kind="chat", user_text="我现在在听什么歌？", history_snapshot=[]
            )
            self.assertEqual(ctx_ask["desktop"].get("current_song"), "Tell Your World")
            self.assertTrue(inc_top_a)

            # 3) 即使从未提过，只要同一首歌持续未切超过 12 分钟，主动搭话也不再把老歌当新鲜事推送
            state2 = ds.DesktopState()
            state2.observe_music("playing", "Melt", 0.0, source_app="QQMusic.exe")
            snap_stale = state2.snapshot(800.0, wall, "sing", "playing", "Melt", agenda, music_source_app="QQMusic.exe")
            ctx_stale, _, _ = prepare_turn_music_context(
                {"desktop": snap_stale}, kind="proactive", user_text="", history_snapshot=[]
            )
            self.assertNotIn("current_song", ctx_stale["desktop"])

            # 4) 切到新歌立刻刷新新鲜窗口
            state2.observe_music("playing", "World is Mine", 810.0, source_app="QQMusic.exe")
            snap_new = state2.snapshot(820.0, wall, "sing", "playing", "World is Mine", agenda, music_source_app="QQMusic.exe")
            ctx_new, _, _ = prepare_turn_music_context(
                {"desktop": snap_new}, kind="proactive", user_text="", history_snapshot=[]
            )
            self.assertEqual(ctx_new["desktop"].get("current_song"), "World is Mine")
            desktop_prompt = _format_desktop_context(ctx_new, wall, {})
            self.assertIn("切勿反复重提同一首歌", desktop_prompt)

            # 5) 停播超过 25 分钟后 recent_songs 自动淡出
            state2.observe_music("paused", "World is Mine", 850.0)
            snap_expired = state2.snapshot(850.0 + 26 * 60.0, wall, "normal", "paused", "", agenda)
            self.assertEqual(snap_expired["recent_songs"], [])

            # 6) 记忆 [常听曲目] 仅在 include_top_song=True 且不在 exclude_songs 时注入
            fake_mem = SimpleNamespace(top_song_title=lambda: "Tell Your World", pending_followup=lambda now=None: None)
            self.assertEqual(_build_memory_companion_hints(fake_mem, include_top_song=False), [])
            self.assertEqual(
                _build_memory_companion_hints(
                    fake_mem,
                    include_top_song=True,
                    exclude_songs=(ds.normalize_song_key("Tell Your World"),),
                ),
                [],
            )
            self.assertEqual(len(_build_memory_companion_hints(fake_mem, include_top_song=True)), 1)

            # 7) 离线陪伴引擎：同一首歌仅提 1 次，45 分钟内不再复读
            offline = OfflineCompanionEngine(rng=random.Random(5))
            s1 = offline._build_context_suffix({"current_song": "千本樱"}, wall, pool_key="general", proactive=False)
            self.assertIn("千本樱", s1)
            s2 = offline._build_context_suffix({"current_song": "千本樱"}, wall, pool_key="general", proactive=False)
            self.assertNotIn("千本樱", s2)


@unittest.skipUnless(HAS_QT, "需要 PySide6 运行设置页与右键菜单集成测试")
class V21RhythmUiAndMenuQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v21-qt-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(data_dir=Path(self.temp), offline=True, smoke_test=True, show_panel=False)
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 11, 15, 0))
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

    def test_settings_custom_interval_dual_view_sync_and_right_click_rhythm_menu(self):
        c = self.c
        # 1) 右键快捷菜单在面板未物化前就能热切换动作节奏与搭话频率，且守住顶层 10 项门禁
        top_non_sep = [a for a in c.menu.actions() if not a.isSeparator()]
        self.assertEqual(len(top_non_sep), 10)
        self.assertIsNotNone(getattr(c, "rhythm_menu", None))
        self.assertIn(c.rhythm_menu.menuAction(), c.mode_menu.actions())

        c.pace_actions["calm"].trigger()
        self.assertEqual(c.store.settings["autonomy_pace"], "calm")
        self.assertEqual(c.idle_schedule.pace, "calm")
        self.assertEqual(c.fufu_schedule.pace, "calm")
        self.assertEqual(c.edge_schedule.pace, "calm")

        c.proactive_rhythm_actions[("preset", 90, 150)].trigger()
        self.assertTrue(c.store.settings["proactive"])
        self.assertEqual(c.store.settings["interval_min"], 90)
        self.assertEqual(c.store.settings["interval_max"], 150)
        self.assertEqual(c.engine.settings["interval_min"], 90.0)
        self.assertEqual(c.engine.settings["interval_max"], 150.0)

        # 2) 打开设置页：双向同步 + 自定义间隔 + 拆分开关落盘 + 450px 零横向滚动
        p = c.panel
        p.tabs.setCurrentIndex(1)
        p.resize(450, 690)
        p.show()
        p.set_settings_view_mode("advanced", persist=False)
        p.settings_tabs.setCurrentIndex(3)
        self.app.processEvents()

        self.assertEqual(p.autonomy_pace.currentData(), "calm")
        self.assertEqual(p.frequency.currentIndex(), 3)
        self.assertEqual(p.simple_settings_view.autonomy_pace.currentData(), "calm")
        self.assertEqual(p.simple_settings_view.frequency.currentIndex(), 3)

        # 切到自定义间隔并验证双向防倒挂与零横向溢出
        p.frequency.setCurrentIndex(4)
        self.app.processEvents()
        self.assertFalse(p.custom_interval_row.isHidden())
        p.interval_min_spin.setValue(25)
        p.interval_max_spin.setValue(12)
        self.app.processEvents()
        self.assertGreaterEqual(p.interval_max_spin.value(), p.interval_min_spin.value())
        p.interval_min_spin.setValue(12)
        p.interval_max_spin.setValue(45)
        p.proactive_return.setChecked(False)
        p.autonomy_pace.setCurrentIndex(p.autonomy_pace.findData("still"))
        self.app.processEvents()

        scroll = p.settings_tabs.widget(3)
        self.assertIsInstance(scroll, QScrollArea)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

        self.assertTrue(p.save(refresh_connection=False))
        reloaded = Store(c.store.root)
        self.assertEqual(reloaded.settings["autonomy_pace"], "still")
        self.assertEqual(reloaded.settings["interval_min"], 12)
        self.assertEqual(reloaded.settings["interval_max"], 45)
        self.assertFalse(reloaded.settings["proactive_return"])
        self.assertTrue(reloaded.settings["proactive_chat"])
        self.assertEqual(c.idle_schedule.pace, "still")
        self.assertFalse(c.engine.settings["proactive_return"])


if __name__ == "__main__":
    unittest.main()

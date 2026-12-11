"""R2-Wave 3B 单元测试：活起来的记忆系统（净化/日期锚定/BM25+分类半衰期/可撤回）、情感里程碑与治愈微音效。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from behavior import BehaviorEngine, compose_proactive_context
from companion import (
    gift_reaction_line,
    headpat_pout_line,
    headpat_soothe_line,
    lot_great_line,
    milestone_line,
    startup_message,
)
from desktop_memory import DesktopMemory, OWNER, _extract_due_day, extract_notes
from local_memory_index import LocalMemoryIndex
import native
import ui_sfx
from ui_sfx import SFX_KINDS, UiSfxPlayer, ensure_sfx_wav


class _FakeSfxVoicePlayer:
    """无声卡依赖的 VoicePlayer 替身，记录播放请求与关闭状态。"""

    def __init__(self, alias_prefix="miku_sfx_"):
        self.alias_prefix = alias_prefix
        self.plays: list[tuple[Path, int, bool]] = []
        self.closed = False
        self._lock = threading.Lock()

    def play_async(self, path, volume=55, *, repeat=False, on_result=None):
        with self._lock:
            self.plays.append((Path(path), int(volume), bool(repeat)))
        if on_result is not None:
            on_result(True, 0.5)
        return True

    def stop(self):
        pass

    def close(self):
        with self._lock:
            self.closed = True


class MemorySanitizationTests(unittest.TestCase):
    """extract_notes 防代码/报错/路径/URL/转述污染与偏好扩展测试。"""

    def test_blocks_code_blocks_tracebacks_urls_paths_and_quotes(self):
        polluted_samples = [
            "帮我看看这段代码：\n```python\nprint('我最喜欢草莓')\n# 明天我们一起听歌吧\n```",
            "Traceback (most recent call last):\n  File \"C:\\proj\\main.py\", line 42, in run\n    raise ValueError('我最喜欢抹茶')\nValueError: 我最喜欢抹茶",
            "打开 C:\\Users\\Miku\\Desktop\\notes.txt 里面写着我最喜欢乌龙茶",
            "我在 /usr/local/bin/python 跑的时候报错说我明天要答辩",
            "看看这个链接 https://example.com/posts/123 我最喜欢这个网站",
            "> 别人文章里写着我最喜欢秋天，明天一起去公园。",
            "报错：KeyError: 我最喜欢草莓",
            "2026-05-10 12:00:00 [ERROR] 我明天要去开会",
            "def main(): return '我最喜欢蛋糕'",
        ]
        for text in polluted_samples:
            with self.subTest(text=text[:40]):
                self.assertEqual(list(extract_notes(text)), [], msg=f"污染文本不应写入记忆: {text!r}")

    def test_blocks_reported_speech_and_hypotheticals_but_keeps_real_dislikes(self):
        rejected = [
            "别人说我喜欢草莓。",
            "题目说我明天要买三个苹果。",
            "书里写我最喜欢夏天。",
            "假设我最喜欢抹茶拿铁。",
            "谁说我喜欢吃香菜。",
            "并不是我喜欢加班。",
            "歌词里写明天我们一起去看海。",
        ]
        for text in rejected:
            with self.subTest(text=text):
                self.assertEqual(list(extract_notes(text)), [], msg=f"转述/假设不应写入记忆: {text!r}")

        # 真实个人负面喜好仍正常保留，同时与代码块混排时仅保留干净人话。
        mixed = "```python\nx = '我喜欢苹果'\n```\n我不太喜欢草莓。明天我们一起听歌吧！"
        self.assertEqual(
            list(extract_notes(mixed)),
            [("preference", "我不太喜欢草莓。"), ("promise", "明天我们一起听歌吧！")],
        )

    def test_captures_nickname_profession_and_favorite_song_preferences(self):
        cases = (
            ("以后叫我小宇就好。", "preference"),
            ("我的昵称是青空。", "preference"),
            ("我是算法工程师。", "preference"),
            ("我的职业是前端工程师。", "preference"),
            ("我最爱的歌是《Tell Your World》。", "preference"),
            ("我一直单曲循环《千本樱》。", "preference"),
            ("我最喜欢抹茶，朋友说这家店不错。", "preference"),
            ("明天记得叫我起床。", "promise"),  # 不能被“叫我”误判为称呼喜好
            ("我明天要答辩，你会来为我加油吗？", "news"),
        )
        for text, expected_kind in cases:
            with self.subTest(text=text):
                got = list(extract_notes(text))
                self.assertEqual(len(got), 1, msg=f"应提取 1 条: {text!r}, got={got}")
                self.assertEqual(got[0][0], expected_kind)


class RelativeDateAndDuePromisesTests(unittest.TestCase):
    """相对日期解析、due_promises 精准命中、撤回删除与统计兜底测试。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_extract_due_day_parses_relative_weekday_and_calendar_dates(self):
        wed = datetime(2026, 5, 6, 10, 0)  # 2026-05-06 周三
        sun = datetime(2026, 5, 10, 20, 0)  # 2026-05-10 周日
        dec = date(2026, 12, 28)

        self.assertEqual(_extract_due_day("今天晚上一起看星星", wed), "2026-05-06")
        self.assertEqual(_extract_due_day("今晚别忘了早睡", wed), "2026-05-06")
        self.assertEqual(_extract_due_day("明天我们一起听歌", wed), "2026-05-07")
        self.assertEqual(_extract_due_day("明晚一起庆祝", wed), "2026-05-07")
        self.assertEqual(_extract_due_day("后天去花店", wed), "2026-05-08")
        self.assertEqual(_extract_due_day("大后天出差", wed), "2026-05-09")
        self.assertEqual(_extract_due_day("本周五交报告", wed), "2026-05-08")
        self.assertEqual(_extract_due_day("下周三毕业答辩", wed), "2026-05-13")
        self.assertEqual(_extract_due_day("下周三毕业答辩", sun), "2026-05-13")
        self.assertEqual(_extract_due_day("12月25日一起过圣诞", wed), "2026-12-25")
        self.assertEqual(_extract_due_day("12月25号一起过圣诞", wed), "2026-12-25")
        self.assertEqual(_extract_due_day("1月5日面试", dec), "2027-01-05")
        self.assertEqual(_extract_due_day("2月30日开会", wed), "")
        self.assertEqual(_extract_due_day("以后一起去海边", wed), "")

    def test_due_promises_remember_with_ids_undo_and_empty_db_fallbacks(self):
        mem = DesktopMemory(self.root, "")
        # 无数据库时全部安全兜底且不创建空库文件
        self.assertEqual(mem.due_promises(date(2026, 5, 7)), [])
        self.assertEqual(mem.companion_days_count(), 0)
        self.assertEqual(mem.top_song_title(), "")
        self.assertFalse(mem.path.exists())

        base = datetime(2026, 5, 6, 14, 0)
        # 无记忆内容时返回 [] 且不落库
        self.assertEqual(mem.remember_user_with_ids("哈哈好的！", base), [])
        self.assertFalse(mem.path.exists())

        # 写入新约定与答辩计划：返回新写入 (card_id, content)
        added = mem.remember_user_with_ids("我明天要答辩，你能为我打气吗？下周三我们一起庆祝吧！", base)
        self.assertEqual(len(added), 2)
        defense_id, defense_content = added[0]
        party_id, party_content = added[1]
        self.assertIn("答辩", defense_content)
        self.assertIn("庆祝", party_content)

        # 重复提交同句不会再次返回新 ID
        self.assertEqual(mem.remember_user_with_ids("我明天要答辩", base), [])

        # 通过 DesktopMemory 写入的临期约定在 LocalMemoryIndex.search 中命中 journal_promises 并获 3x 加权
        with closing(sqlite3.connect(mem.path)) as db:
            idx = LocalMemoryIndex(db, "desktop_private", clock=lambda: datetime(2026, 5, 7, 9, 0).timestamp())
            recalled = idx.search(OWNER, "答辩", pinned=False, limit=4)
            self.assertEqual(recalled[0]["id"], defense_id)
            self.assertGreaterEqual(recalled[0]["score"], 3.0)

        # due_promises 精准命中当日，window_days 支持未来窗口
        due_tomorrow = mem.due_promises(date(2026, 5, 7))
        self.assertEqual(due_tomorrow, [{"id": defense_id, "content": defense_content, "due_day": "2026-05-07"}])
        self.assertEqual(mem.due_promises(date(2026, 5, 8)), [])
        due_week = mem.due_promises(date(2026, 5, 7), window_days=7)
        self.assertEqual([item["id"] for item in due_week], [defense_id, party_id])

        # 一键 delete(card_id) 撤回同步清理 memory_cards 与 journal_promises
        self.assertTrue(mem.delete(defense_id))
        self.assertFalse(mem.delete(defense_id))  # 幂等安全
        self.assertEqual(mem.due_promises(date(2026, 5, 7)), [])
        with closing(sqlite3.connect(mem.path)) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM journal_promises WHERE card_id=?", (defense_id,)).fetchone()[0], 0
            )

        # 通过 change(..., delete=True) 删除同样清理 journal_promises
        rows = mem.page()[1]
        party_row = next(r for r in rows if r["id"] == party_id)
        mem.change(party_row, delete=True)
        self.assertEqual(mem.due_promises(date(2026, 5, 13)), [])

        # companion_days_count 与 top_song_title
        mem.record_activity(date(2026, 5, 6), {"Melt": 120, "World is Mine": 80})
        mem.record_activity(date(2026, 5, 7), {"World is Mine": 90})
        self.assertEqual(mem.companion_days_count(), 2)
        self.assertEqual(mem.top_song_title(), "World is Mine")


class Bm25AndCategoryHalfLifeTests(unittest.TestCase):
    """LocalMemoryIndex 真·BM25 与分类差异化半衰期 / 临期约定 3x 加权测试。"""

    def test_preference_outlives_stale_news_and_near_due_promise_gets_3x_boost(self):
        now = datetime(2026, 6, 15, 12, 0).timestamp()
        day = 86400.0
        with closing(sqlite3.connect(":memory:")) as db:
            idx = LocalMemoryIndex(db, "desktop_private", clock=lambda: now)

            # 1) 同样 90 天前的记忆：长期喜好应显著高于过时近况
            pref_id = idx.put(
                OWNER, kind="preference", title="喜好", content="我最喜欢冰镇抹茶拿铁。",
                source="pref/matcha", evidence="聊天", created=now - 90 * day,
            )
            old_news_id = idx.put(
                OWNER, kind="news", title="近况", content="我今天喝了冰镇抹茶拿铁。",
                source="news/matcha", evidence="聊天", created=now - 90 * day,
            )
            db.commit()

            hits = idx.search(OWNER, "冰镇抹茶拿铁", pinned=False, limit=4)
            self.assertEqual([h["id"] for h in hits[:2]], [pref_id, old_news_id])
            self.assertGreater(hits[0]["score"], hits[1]["score"] * 1.4)

            # 2) 临期约定（±2 天内）权重乘以 3.0，超越同日普通近况
            due_promise_id = idx.put(
                OWNER, kind="promise", title="约定", content="明天一起准备毕业答辩演讲。",
                source="plan/defense", evidence="聊天", created=now,
            )
            today_news_id = idx.put(
                OWNER, kind="news", title="近况", content="今天整理了毕业答辩演讲稿。",
                source="news/defense", evidence="聊天", created=now,
            )
            db.commit()

            defense_hits = idx.search(OWNER, "毕业答辩演讲", pinned=False, limit=4)
            self.assertEqual(defense_hits[0]["id"], due_promise_id)
            self.assertGreater(defense_hits[0]["score"], defense_hits[1]["score"] * 2.0)

    def test_bm25_breaks_ties_for_denser_more_focused_match(self):
        now = datetime(2026, 6, 15, 12, 0).timestamp()
        with closing(sqlite3.connect(":memory:")) as db:
            idx = LocalMemoryIndex(db, "desktop_private", clock=lambda: now)
            # 插入若干背景卡片建立正常 IDF 分布
            for i in range(8):
                idx.put(OWNER, kind="note", title="手记", content=f"日常散步记录第{i}天风和日丽云淡风轻。", source=f"bg/{i}", created=now)
            focused_id = idx.put(
                OWNER, kind="note", title="手记", content="樱花季赏樱花，樱花飘落好美。",
                source="bm25/focused", created=now,
            )
            diluted_id = idx.put(
                OWNER, kind="note", title="手记",
                content="今天去公园散步顺便买咖啡看书整理照片写笔记顺路看到一点樱花还不错。",
                source="bm25/diluted", created=now,
            )
            db.commit()

            hits = idx.search(OWNER, "樱花", pinned=False, limit=4)
            self.assertEqual(hits[0]["id"], focused_id)
            self.assertEqual(hits[1]["id"], diluted_id)
            self.assertGreater(hits[0]["score"], hits[1]["score"])


class CompanionAndBehaviorTests(unittest.TestCase):
    """startup_message 情感优先级、新短气泡文案与 behavior 去机械化测试。"""

    def test_startup_message_priority_promises_milestones_long_absence_and_ambient(self):
        now = datetime(2026, 5, 10, 10, 0)
        rng = random.Random(42)

        # 1. 到期约定最高优先级（高于里程碑与久别）
        text, state = startup_message(
            now,
            {"last_greeting_at": (now - timedelta(days=6)).isoformat(), "welcomed": True},
            established=True,
            rng=rng,
            companion_days=30,
            due_promises=[{"id": "1", "content": "我明天要答辩", "due_day": "2026-05-10"}],
        )
        self.assertIn("答辩", text)
        self.assertNotIn("搬到", text)
        self.assertNotIn("桌面", text)

        # 2. 7 / 30 / 100 / 365 天里程碑专属问候，且同一里程碑仅庆贺一次
        st = {"welcomed": True}
        for days in (7, 30, 100, 365):
            with self.subTest(days=days):
                msg, st = startup_message(
                    now + timedelta(hours=days),
                    st,
                    established=True,
                    rng=random.Random(days),
                    companion_days=days,
                )
                self.assertIn(str(days), msg)
                self.assertIn(days, st.get("celebrated_milestones", []))
                # 再次启动（过 30 分钟冷却后）不再重复庆贺同一里程碑
                msg2, st = startup_message(
                    now + timedelta(hours=days, minutes=40),
                    st,
                    established=True,
                    rng=random.Random(days),
                    companion_days=days,
                )
                self.assertNotIn(f"{days} 天", msg2)

        # 3. 超过 3 天久别重逢轻声欢迎
        long_text, _ = startup_message(
            now,
            {"welcomed": True, "last_greeting_at": (now - timedelta(days=5)).isoformat()},
            established=True,
            rng=random.Random(7),
        )
        self.assertTrue(any(w in long_text for w in ("好久不见", "隔了", "回来")))

        # 4. 融入天气/节气触感
        weather_text, _ = startup_message(
            now, {"welcomed": True}, established=True, rng=random.Random(2), weather="rain", solar_term="谷雨"
        )
        self.assertIn("谷雨", weather_text)
        self.assertIn("雨", weather_text)

        # 5. 无新参调用完全向后兼容原行为
        legacy_first, legacy_state = startup_message(now, {}, False, random.Random(3))
        self.assertIn("你好", legacy_first)
        legacy_next, _ = startup_message(now + timedelta(hours=2), legacy_state, True, random.Random(3))
        self.assertNotEqual(legacy_first, legacy_next)

    def test_companion_short_bubble_helpers_and_behavior_proactive_variety(self):
        rng = random.Random(9)
        self.assertIn("大葱", gift_reaction_line("大葱", rng=rng))
        self.assertIn("抹茶拿铁", gift_reaction_line("抹茶拿铁", rng=rng))
        self.assertTrue(gift_reaction_line("", rng=rng))
        self.assertTrue(headpat_pout_line(rng=rng))
        self.assertTrue(headpat_soothe_line(rng=rng))
        self.assertIn("早樱", lot_great_line("早樱", rng=rng))
        self.assertIn("100", milestone_line(100, rng=rng))
        self.assertEqual(milestone_line(0, rng=rng), "")

        ctx, fb = compose_proactive_context(
            "chat", 15, weather="小雨", solar_term="谷雨", just_finished_focus=True, rng=random.Random(1)
        )
        self.assertIn("谷雨", ctx)
        self.assertIn("小雨", ctx)
        self.assertIn("专注", ctx)
        self.assertIn("专注", fb)

        # BehaviorEngine 连续触发主动事件时不重复上一句兜底文案
        engine = BehaviorEngine({"quiet_hours": None, "interval_min": 10, "interval_max": 10}, rng=random.Random(5))
        events = []
        for t in range(0, 3500):
            ev = engine.tick(t, 0, 15, weather="rain", solar_term="立秋")
            if ev is not None:
                events.append(ev)
        self.assertGreaterEqual(len(events), 3)
        self.assertIn("立秋", events[0].context)
        for prev, curr in zip(events, events[1:]):
            self.assertNotEqual(prev.fallback, curr.fallback)


class UiSfxPlayerTests(unittest.TestCase):
    """纯标准库治愈微音效合成、体积约束、静音、非阻塞与关闭清理测试。"""

    def test_synthesizes_all_5_valid_wavs_under_size_budget_without_tmp_leftovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            total_bytes = 0
            for kind in SFX_KINDS:
                path = ensure_sfx_wav(Path(tmp), kind)
                self.assertIsNotNone(path)
                self.assertTrue(path.is_file())
                total_bytes += path.stat().st_size
                with wave.open(str(path), "rb") as wav:
                    self.assertEqual(wav.getnchannels(), 1)
                    self.assertEqual(wav.getsampwidth(), 2)
                    duration = wav.getnframes() / wav.getframerate()
                    self.assertGreaterEqual(duration, 0.24)
                    self.assertLessEqual(duration, 0.92)
            self.assertLess(total_bytes, 45 * 1024, f"5 个微音效总字节超标: {total_bytes}")
            self.assertLess(total_bytes, 60 * 1024)
            leftovers = list((Path(tmp) / "sfx_cache").glob("*.tmp"))
            self.assertEqual(leftovers, [])

    def test_concurrent_ensure_sfx_wav_is_single_flight(self):
        with tempfile.TemporaryDirectory() as tmp:
            count_lock = threading.Lock()
            calls = [0]
            orig = ui_sfx._synthesize_sfx

            def counted_synth(kind, cancel_event=None):
                with count_lock:
                    calls[0] += 1
                time.sleep(0.03)
                return orig(kind, cancel_event=cancel_event)

            results = []
            with patch.object(ui_sfx, "_synthesize_sfx", side_effect=counted_synth):
                threads = [
                    threading.Thread(target=lambda: results.append(ensure_sfx_wav(Path(tmp), "agenda_bell")))
                    for _ in range(5)
                ]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=5.0)
            self.assertEqual(calls[0], 1)
            self.assertEqual(len(results), 5)
            self.assertTrue(all(p is not None and p.is_file() for p in results))

    def test_play_respects_enabled_volume_async_playback_and_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_player = _FakeSfxVoicePlayer()
            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", return_value=fake_player) as ctor:
                sfx = UiSfxPlayer(Path(tmp))
                self.addCleanup(sfx.close)

                # enabled=False / volume<=0 / 未知类型直接安全返回 False，不触发播放
                self.assertFalse(sfx.play("gift_ding", enabled=False, volume=60))
                self.assertFalse(sfx.play("gift_ding", enabled=True, volume=0))
                self.assertFalse(sfx.play("unknown_kind", enabled=True, volume=60))
                self.assertEqual(fake_player.plays, [])

                # 首次播放非阻塞异步合成并调用 play_async
                t0 = time.monotonic()
                ok = sfx.play("pomodoro_chime", enabled=True, volume=55)
                elapsed = time.monotonic() - t0
                self.assertTrue(ok)
                self.assertLess(elapsed, 0.25)
                self.assertTrue(sfx.wait_idle(timeout=4.0))
                self.assertEqual(len(fake_player.plays), 1)
                played_path, played_vol, played_repeat = fake_player.plays[0]
                self.assertEqual(played_path.name, "pomodoro_chime_v1.wav")
                self.assertEqual(played_vol, 55)
                self.assertFalse(played_repeat)
                ctor.assert_called_once_with(alias_prefix="miku_sfx_")

                # 命中缓存后直接异步播放
                self.assertTrue(sfx.play("pomodoro_chime", enabled=True, volume=40))
                self.assertEqual(len(fake_player.plays), 2)
                self.assertEqual(fake_player.plays[1][1], 40)

                # close 后安全释放且不再播放
                sfx.close()
                self.assertTrue(fake_player.closed)
                self.assertFalse(sfx.play("gift_ding", enabled=True, volume=55))

    def test_safe_no_crash_without_audio_device_or_non_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(native, "IS_WINDOWS", False):
                sfx = UiSfxPlayer(Path(tmp) / "sfx_cache")
                self.assertFalse(sfx.play("lot_great", enabled=True, volume=55))
                sfx.close()
            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", side_effect=OSError("no audio device")):
                sfx2 = UiSfxPlayer(Path(tmp))
                ensure_sfx_wav(Path(tmp), "gift_ding")
                self.assertFalse(sfx2.play("gift_ding", enabled=True, volume=55))
                sfx2.close()


if __name__ == "__main__":
    unittest.main()

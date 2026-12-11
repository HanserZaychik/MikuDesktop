# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 3-A 单元测试：
1. 零额外费用双引擎记忆联想（D7=A）：memory_tags 幂等迁移、单字高价值实体、55+ 概念簇、Tag 精确加权与二跳实体/主题召回；
2. miku_core/memory_extractor.py：离线结构化线索提取、安全 <miku_memory> 解析与防垃圾过滤、4 天 Followup 宽容窗口与 6 套变体；
3. api_protocol / desktop_connection (<900 行) / shell_tray：<miku_memory> 流式零泄露剥离、0 额外请求透传、top_song 与 followup 注入；
4. 3 个月长期陪伴耐玩度扩容：动态问候 32–40 句 + 3 天刷新 + 脱敏、behavior 12 角度/6 去重/常听歌轻提及、24 花 3 异签语录、月记/年卷月度印记、60h 满阶四季桌面微景零渗漏。
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import behavior
import daily_lot
from desktop_memory import DesktopMemory, OWNER, SPACE
from local_memory_index import (
    CONCEPT_CLUSTERS,
    LocalMemoryIndex,
    SYNONYM_CLUSTERS,
    _SINGLE_CHAR_ENTITIES,
    expand_synonym_tokens,
    tokens,
)
from miku_core import dynamic_greetings as dg
from miku_core.memory_extractor import (
    FOLLOWUP_PROMPT_TEMPLATES_DAY1,
    FOLLOWUP_PROMPT_TEMPLATES_LATER,
    extract_structured_clues,
    parse_miku_memory_tag,
)
from miku_services import api_protocol
from weekly_letter import build_sanitized_ai_summary, collect_period_digest, render_offline_letter

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEventLoop, QRect, QTimer, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from focus_performance import FocusPerformance
    from miku_render import focus_desk_props
    from miku_services import desktop_connection
    from miku_ui.shell_tray import capture_shell_chat_memory
    from rig import PuppetRenderer
    from settings_store import Store


class _FakeHTTPResp:
    def __init__(self, body: bytes):
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self.closed = True


class DualEngineMemoryAssociationTests(unittest.TestCase):
    """验证 D7=A 零额外费用双引擎记忆联想：单字白名单、55+ 概念簇、memory_tags 与二跳关联召回。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v41p3-mem-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mem = DesktopMemory(self.root, "")

    def test_single_char_entities_and_55_plus_concept_clusters(self):
        self.assertGreaterEqual(len(SYNONYM_CLUSTERS), 55)
        self.assertEqual(len(CONCEPT_CLUSTERS), len(SYNONYM_CLUSTERS))
        for ch in ("猫", "狗", "茶", "雨", "雪", "葱", "书", "歌", "画", "琴", "花", "海", "山", "星", "月"):
            self.assertIn(ch, _SINGLE_CHAR_ENTITIES)
            self.assertIn(ch, tokens(ch))
        # 复合句中单字实体也能保留
        self.assertIn("猫", tokens("我养了一只猫"))
        self.assertIn("茶", tokens("晚上想泡一杯茶"))
        # 科研与宠物概念簇跨词扩展
        exp_thesis = expand_synonym_tokens("明天要答辩了")
        self.assertIn("毕设", exp_thesis)
        self.assertIn("实验", exp_thesis)
        exp_pet = expand_synonym_tokens("明天带猫打疫苗")
        self.assertIn("驱虫", exp_pet)
        self.assertIn("猫粮", exp_pet)

    def test_legacy_db_migrates_memory_tags_and_crud(self):
        # 构造缺少 memory_tags 表的老库，校验平滑迁移且保留旧数据
        with closing(sqlite3.connect(self.mem.path)) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE memory_cards (
                    id TEXT PRIMARY KEY, space TEXT NOT NULL, owner TEXT NOT NULL,
                    kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
                    source TEXT NOT NULL, evidence TEXT NOT NULL,
                    created REAL NOT NULL, updated REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active', pinned INTEGER NOT NULL DEFAULT 0,
                    managed INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE memory_versions (
                    id TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(id, version)
                );
                """
            )
        self.mem.ensure()
        with closing(sqlite3.connect(self.mem.path)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            self.assertIn("memory_tags", tables)
            self.assertIn("idx_memory_tags_tag", indexes)
            self.assertIn("idx_memory_tags_card", indexes)

            idx = LocalMemoryIndex(conn, SPACE)
            cid = idx.put(OWNER, kind="news", title="近况", content="我家养了一只小猫叫布丁", source="t/cat")
            self.assertIsNotNone(cid)
            idx.set_card_tags(cid, ["养猫宠物", "小猫", "猫"], entity="布丁", clues=("宠物",))
            got = idx.get_card_tags(cid)
            self.assertEqual(got["entity"], "布丁")
            self.assertIn("养猫宠物", got["tags"])
            self.assertIn("宠物", got["clues"])

            idx.delete(OWNER, cid)
            self.assertEqual(idx.get_card_tags(cid), {"entity": "", "tags": [], "clues": []})

    def test_zero_embedding_cross_term_and_two_hop_entity_recall(self):
        # 严格不启用外部 Embedding API，验证“毕设实验 -> 明天答辩”与“布丁打疫苗 -> 养猫 + 二跳实体关联”
        day1 = datetime(2026, 6, 1, 10, 0)
        day2 = datetime(2026, 6, 5, 11, 0)
        self.mem.capture_turn("我最近一直在赶毕设实验和仿真数据。", stamp=day1)
        self.mem.capture_turn(
            "我家养了一只小猫叫布丁。",
            stamp=day1,
            llm_memories=[{"kind": "news", "entity": "布丁", "tags": ["猫", "宠物", "布丁"]}],
        )
        # 一条仅提实体名“布丁”、未出现“猫/疫苗”字样的旧记录，验证二跳实体关联
        self.mem.capture_turn(
            "布丁把窗台上的花盆碰倒了。",
            stamp=day2,
            llm_memories=[{"kind": "note", "entity": "布丁", "tags": ["布丁", "日常"], "content": "布丁把窗台上的花盆碰倒了。"}],
        )
        self.mem.capture_turn("我周末想去公园看樱花。", stamp=day2)

        # 1) 前一周说赶毕设实验 -> 今天说明天答辩（跨词精准打通）
        thesis_hits = self.mem.recall("明天就要答辩了，好紧张", embedding_config=None)
        self.assertTrue(
            any("毕设实验" in item["记忆"] for item in thesis_hits),
            f"未跨词召回毕设实验记忆: {thesis_hits}",
        )

        # 2) 布丁打疫苗 -> 关联召回养猫记录，且二跳拉出同实体旧记录
        cat_hits = self.mem.recall("明天要带布丁去打疫苗", embedding_config=None)
        cat_texts = [item["记忆"] for item in cat_hits]
        self.assertTrue(any("小猫叫布丁" in t for t in cat_texts), f"未召回养猫记录: {cat_texts}")
        self.assertTrue(any("花盆" in t for t in cat_texts), f"未二跳召回同实体布丁旧记录: {cat_texts}")

        # 3) 仅问“小猫疫苗怎么预约”（未提名字“布丁”）也能通过“养猫宠物”命中养猫卡片，再二跳关联到实体“布丁”的花盆卡片
        pet_two_hop = self.mem.recall("小猫打疫苗需要注意什么", embedding_config=None)
        pet_texts = [item["记忆"] for item in pet_two_hop]
        self.assertTrue(any("小猫叫布丁" in t for t in pet_texts), f"一跳未命中养猫卡片: {pet_texts}")
        self.assertTrue(any("花盆" in t for t in pet_texts), f"二跳未通过实体布丁关联旧卡片: {pet_texts}")

    def test_extract_structured_clues_and_parse_miku_memory_tag_safety(self):
        clues = extract_structured_clues("我家养了一只小猫叫布丁，昨天刚买了猫粮。", kind="news")
        self.assertEqual(clues["entity"], "布丁")
        self.assertIn("养猫宠物", clues["tags"])
        self.assertIn("猫", clues["tags"])

        # 单对象合法解析并剥离
        raw_single = (
            "原来你的小猫叫布丁呀，真可爱♪\n"
            '<miku_memory>{"kind":"news","entity":"布丁","tags":["猫","宠物","布丁"]}</miku_memory>'
        )
        clean, items = parse_miku_memory_tag(raw_single)
        self.assertEqual(clean, "原来你的小猫叫布丁呀，真可爱♪")
        self.assertNotIn("miku_memory", clean)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["entity"], "布丁")
        self.assertEqual(items[0]["kind"], "news")

        # 列表解析 + 过滤非法 kind / 玩笑 / URL / 路径 / 第三人称垃圾写入
        raw_list = (
            "记下啦♪\n<miku_memory>"
            + json.dumps(
                [
                    {"kind": "preference", "entity": "抹茶拿铁", "tags": ["茶饮咖啡", "抹茶"]},
                    {"kind": "evil_cmd", "entity": "注入", "tags": ["bad"]},
                    {"kind": "news", "entity": "火星出差", "content": "我明天去火星出差哈哈开玩笑的"},
                    {"kind": "note", "entity": "https://evil.example/x", "tags": ["C:\\Windows\\cmd.exe"]},
                    {"kind": "preference", "entity": "美式", "content": "我朋友平时喜欢喝美式咖啡"},
                ],
                ensure_ascii=False,
            )
            + "</miku_memory>"
        )
        clean2, items2 = parse_miku_memory_tag(raw_list)
        self.assertEqual(clean2, "记下啦♪")
        self.assertEqual(len(items2), 1)
        self.assertEqual(items2[0]["entity"], "抹茶拿铁")

        # 损坏 JSON / 未闭合标签绝不抛异常且完全剥离
        broken_clean, broken_items = parse_miku_memory_tag("早安呀♪\n<miku_memory>{bad json")
        self.assertEqual(broken_clean, "早安呀♪")
        self.assertEqual(broken_items, [])

    def test_followup_four_day_window_variants_topics_and_monthly_imprint(self):
        day0 = datetime(2026, 5, 6, 10, 0)
        created = self.mem.capture_turn("我明天要毕业答辩，你能为我加油吗？", stamp=day0)
        self.assertEqual(len(created), 1)
        card_id = created[0][0]

        # due_day = 2026-05-07, followup_day = 2026-05-08 -> 宽容窗口 [2026-05-08, 2026-05-11]
        self.assertIsNone(self.mem.pending_followup(date(2026, 5, 7)))
        seen_prompts: set[str] = set()
        for offset, expected_days_since in ((0, 1), (1, 2), (2, 3), (3, 4)):
            probe_day = date(2026, 5, 8) + timedelta(days=offset)
            fu = self.mem.pending_followup(probe_day)
            self.assertIsNotNone(fu, f"窗口第 {offset} 天 ({probe_day}) 应仍可触发温柔追问")
            self.assertEqual(fu["card_id"], card_id)
            self.assertEqual(fu["due_day"], "2026-05-07")
            self.assertEqual(fu["days_since"], expected_days_since)
            self.assertIn("毕业答辩", fu["topic"])
            seen_prompts.add(fu["prompt"])
        self.assertGreaterEqual(len(FOLLOWUP_PROMPT_TEMPLATES_DAY1), 6)
        self.assertGreaterEqual(len(FOLLOWUP_PROMPT_TEMPLATES_LATER), 6)
        self.assertGreaterEqual(len(seen_prompts), 2)

        # 超出 4 天宽容窗口（2026-05-12 = followup_day + 4）静默归档，不再打扰
        self.assertIsNone(self.mem.pending_followup(date(2026, 5, 12)))

        # recent_memory_topics 仅返回短主题标签，绝不泄露隐私原文
        self.mem.capture_turn("我最喜欢喝抹茶拿铁，下午在书房写论文。", stamp=datetime(2026, 5, 12, 15, 0))
        topics = self.mem.recent_memory_topics(limit=8)
        self.assertTrue(topics)
        self.assertTrue(all(len(t) <= 10 and " " not in t for t in topics))
        self.assertFalse(any("下午在书房写论文" in t for t in topics))

        # monthly_companion_imprint 统计相伴天数、专注总时长、最常伴读时段与当月最常听曲目
        self.mem.record_activity(date(2026, 5, 2), {"Tell Your World": 480.0, "Melt": 120.0})
        self.mem.record_activity(date(2026, 5, 5), {"Tell Your World": 240.0})
        self.mem.record_focus(date(2026, 5, 2), 25, "论文实验", completed_at="2026-05-02T20:30:00")
        self.mem.record_focus(date(2026, 5, 5), 50, "答辩稿", completed_at="2026-05-05T21:15:00")
        imprint = self.mem.monthly_companion_imprint(2026, 5)
        self.assertEqual(imprint["month_key"], "2026-05")
        self.assertEqual(imprint["companion_days"], 2)
        self.assertEqual(imprint["focus_sessions"], 2)
        self.assertEqual(imprint["focus_minutes"], 75)
        self.assertEqual(imprint["favorite_focus_period"], "傍晚/夜读")
        self.assertEqual(imprint["top_song"], "Tell Your World")


class ProtocolStreamAndLineBudgetTests(unittest.TestCase):
    """校验 <miku_memory> 流式零泄露、系统上下文注入常听歌与 followup 线索及行数红线。"""

    def test_visible_stream_text_hides_every_prefix_of_miku_memory(self):
        raw = (
            "<miku_emotion>gentle</miku_emotion>\n"
            "明天答辩别太紧张，你已经准备得很认真啦♪\n"
            '<miku_memory>{"kind":"news","entity":"答辩","tags":["学习科研","答辩"]}</miku_memory>'
        )
        for i in range(1, len(raw) + 1):
            vis = api_protocol._visible_stream_text(raw[:i])
            self.assertNotIn("miku_memory", vis.lower(), f"前缀长度 {i} 泄露隐藏标签: {vis!r}")
            self.assertNotIn("entity", vis, f"前缀长度 {i} 泄露 JSON 键: {vis!r}")
        self.assertEqual(api_protocol._visible_stream_text(raw), "明天答辩别太紧张，你已经准备得很认真啦♪")

    def test_recall_memory_summary_injects_top_song_and_followup_hints(self):
        with tempfile.TemporaryDirectory(prefix="miku-v41p3-ctx-") as tmp:
            root = Path(tmp)
            mem = DesktopMemory(root, "")
            mem.record_activity(date.today(), {"千本樱": 600.0})
            yesterday = datetime.now() - timedelta(days=1)
            mem.capture_turn("我今天要参加项目答辩。", stamp=yesterday)
            summary = api_protocol._recall_memory_summary(root, "", "今天心情不错")
            self.assertIn("千本樱", summary)
            self.assertIn("项目答辩", summary)

    def test_line_budget_guards_strictly_respected(self):
        conn_lines = len((ROOT / "miku_services" / "desktop_connection.py").read_text(encoding="utf-8").splitlines())
        dm_lines = len((ROOT / "desktop_memory.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(conn_lines, 900, f"desktop_connection.py 超出 900 行红线: {conn_lines}")
        self.assertLess(dm_lines, 1100, f"desktop_memory.py 超出 1100 行红线: {dm_lines}")


class LongevityExpansionTests(unittest.TestCase):
    """验证 3 个月长期陪伴耐玩度扩容：动态问候 32–40 句/3 天周期、behavior 12 角度、24 花 3 异签、月记/年卷印记。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v41p3-long-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_dynamic_greetings_32_to_40_capacity_3day_cycle_and_sanitized_topics(self):
        settings = {
            "backend": "api",
            "api_base_url": "https://api.example.com/v1",
            "api_key": "sk-test-secret-888888",
            "api_model": "gpt-test",
        }
        now = datetime(2026, 12, 8, 12, 0, 0)
        # 构造 4 桶 × 9 句 = 36 句（单次 LLM 调用产出 32–40 句）
        ai_items = {
            bucket: [f"{bucket}第{i}句冬日微光伴你慢慢前行呀♪" for i in range(1, 10)]
            for bucket in dg.GREETING_BUCKETS
        }
        api_reply = json.dumps(
            {"choices": [{"message": {"content": json.dumps(ai_items, ensure_ascii=False)}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        sent_payloads: list[str] = []

        def _fake_open(req, timeout=None):
            sent_payloads.append(req.data.decode("utf-8"))
            return _FakeHTTPResp(api_reply)

        with patch("miku_core.dynamic_greetings.urllib.request.urlopen", side_effect=_fake_open):
            loaded = dg.refresh_dynamic_greetings(
                self.root,
                settings,
                now=now,
                solar_term="大雪",
                focus_minutes=300,
                top_song="Tell Your World",
                memory_topics=(
                    "毕设",
                    "养猫",
                    "这是一整句私密聊天原文绝不能发送给外部模型",
                    "https://secret.example/x",
                    "sk-leak-123456",
                ),
            )

        self.assertEqual(len(sent_payloads), 1)
        body = sent_payloads[0]
        self.assertIn("Tell Your World", body)
        self.assertIn("毕设", body)
        self.assertIn("养猫", body)
        for forbidden in ("私密聊天原文", "secret.example", "sk-leak-123456"):
            self.assertNotIn(forbidden, body)

        total = sum(len(v) for v in loaded.values())
        self.assertEqual(total, 36)
        self.assertTrue(all(len(v) == 9 for v in loaded.values()))

        # 2 天内命中缓存（0 网络请求）；满 3 天后允许轻量刷新（即使仍处同一 ISO 周）
        allowed_day2, reason_day2 = dg.should_refresh_greetings(self.root, settings, now=now + timedelta(days=2))
        self.assertFalse(allowed_day2)
        self.assertEqual(reason_day2, "cached_fresh")

        allowed_day3, reason_day3 = dg.should_refresh_greetings(self.root, settings, now=now + timedelta(days=3, minutes=5))
        self.assertTrue(allowed_day3, reason_day3)

    def test_behavior_12_angles_dedup_6_and_top_song_mention(self):
        self.assertEqual(len(behavior._CHAT_ANGLES), 12)
        eng = behavior.BehaviorEngine({"quiet_hours": None}, rng=random.Random(19), top_song="Tell Your World")
        self.assertEqual(eng._recent_angles.maxlen, 6)

        contexts: list[str] = []
        fallbacks: list[str] = []
        recent_angles = eng._recent_angles
        recent_fb = eng._recent_fallbacks
        for _ in range(18):
            ctx, fb = behavior.compose_proactive_context(
                "chat",
                15,
                rng=eng.rng,
                recent_fallbacks=recent_fb,
                recent_angles=recent_angles,
                top_song="Tell Your World",
            )
            contexts.append(ctx)
            fallbacks.append(fb)
            recent_fb.append(fb)

        self.assertTrue(all("Tell Your World" in c for c in contexts))
        self.assertGreaterEqual(len(set(fallbacks)), 8)
        self.assertTrue(any("Tell Your World" in fb for fb in fallbacks))

    def test_daily_lot_24_flowers_have_3_distinct_poems_and_rotate_by_date(self):
        self.assertEqual(len(daily_lot.LOT_POOL), 24)
        for lot in daily_lot.LOT_POOL:
            self.assertEqual(len(lot.poem_variants), 3, f"{lot.id} 应具备 3 句异签语录变体")
            self.assertEqual(len(set(lot.poem_variants)), 3, f"{lot.id} 3 句变体必须互不相同")
            self.assertIn(lot.poem, lot.poem_variants)

        sample_lot = daily_lot.LOT_POOL[0]
        poems_3_days = [
            daily_lot.resolve_lot_for_day(sample_lot, date(2026, 4, 1) + timedelta(days=d)).poem
            for d in range(3)
        ]
        self.assertEqual(len(set(poems_3_days)), 3)

        # DailyLotStore 按不同日期抽到同花时展示不同异签语录，同日保持稳定
        store = daily_lot.DailyLotStore(self.root)
        with patch.object(daily_lot, "pick_lot", return_value=sample_lot):
            rec_d1, created1 = store.draw_today(datetime(2026, 4, 1, 9, 0))
            rec_d1_again, created1_again = store.draw_today(datetime(2026, 4, 1, 18, 0))
            rec_d2, created2 = store.draw_today(datetime(2026, 4, 2, 9, 0))
            rec_d3, created3 = store.draw_today(datetime(2026, 4, 3, 9, 0))
        self.assertTrue(created1 and not created1_again and created2 and created3)
        self.assertEqual(rec_d1["lot"].poem, rec_d1_again["lot"].poem)
        self.assertEqual(len({rec_d1["lot"].poem, rec_d2["lot"].poem, rec_d3["lot"].poem}), 3)

    def test_weekly_letter_month_and_annual_integrate_imprint_and_top_song(self):
        mem = DesktopMemory(self.root, "")
        mem.record_activity(date(2026, 10, 3), {"春风旋律": 420.0})
        mem.record_focus(date(2026, 10, 3), 30, "阅读", completed_at="2026-10-03T21:00:00")
        mem.record_activity(date(2026, 11, 12), {"Tell Your World": 900.0})
        mem.record_focus(date(2026, 11, 12), 45, "写作", completed_at="2026-11-12T22:10:00")
        mem.record_activity(date(2026, 12, 5), {"夜驱": 300.0})
        mem.record_focus(date(2026, 12, 5), 50, "仿真", completed_at="2026-12-05T20:20:00")

        month_digest = collect_period_digest(mem, "month", date(2026, 12, 10))
        self.assertEqual(month_digest.favorite_focus_period, "傍晚/夜读")
        self.assertEqual(month_digest.all_time_top_song, "Tell Your World")
        self.assertEqual(len(month_digest.monthly_imprints), 1)
        _m_title, m_body = render_offline_letter(month_digest)
        self.assertIn("傍晚/夜读", m_body)
        m_ai = build_sanitized_ai_summary(month_digest)
        self.assertEqual(m_ai["favorite_focus_period"], "傍晚/夜读")
        self.assertEqual(m_ai["all_time_top_song"], "Tell Your World")
        self.assertEqual(len(m_ai["monthly_imprints"]), 1)

        annual_digest = collect_period_digest(mem, "annual", date(2026, 12, 10))
        self.assertEqual(len(annual_digest.monthly_imprints), 3)
        self.assertEqual(annual_digest.all_time_top_song, "Tell Your World")
        self.assertEqual(annual_digest.favorite_focus_period, "傍晚/夜读")
        _a_title, a_body = render_offline_letter(annual_digest)
        self.assertIn("3 枚温润的月度印记", a_body)
        self.assertIn("傍晚/夜读", a_body)
        a_ai = build_sanitized_ai_summary(annual_digest)
        self.assertEqual(len(a_ai["monthly_imprints"]), 3)
        self.assertEqual(a_ai["all_time_top_song"], "Tell Your World")


@unittest.skipUnless(HAS_QT, "需要 PySide6 运行连接透传与桌面微景测试")
class QtBridgeAndSeasonalDeskVignetteTests(unittest.TestCase):
    """校验 Bridge <miku_memory> 0 额外请求透传、shell_tray 写库以及 60h 满阶四季桌面微景。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.study = FocusPerformance(cls.assets, cls.puppet)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v41p3-qt-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        focus_desk_props.clear_cache()

    def test_bridge_strips_and_forwards_miku_memory_to_shell_tray_with_zero_extra_http(self):
        store = Store(self.root / "data")
        store.settings.update(
            chat_backend="api",
            api_base_url="https://api.openai.com/v1",
            api_key="sk-test",
            api_model="gpt-4o-mini",
            api_stream=False,
        )
        bridge = desktop_connection.Bridge(store, offline=False)
        self.addCleanup(bridge.stop)

        http_calls = [0]
        seen_sys: list[str] = []

        def _fake_chat_open(req, *, endpoint, timeout):
            http_calls[0] += 1
            payload = json.loads(req.data.decode("utf-8"))
            seen_sys.append(payload["messages"][0]["content"])
            reply_content = (
                "<miku_emotion>happy</miku_emotion>\n"
                "布丁听起来是一只很粘人的小猫呢♪\n"
                '<miku_memory>{"kind":"news","entity":"布丁","tags":["养猫宠物","猫","布丁"]}</miku_memory>'
            )
            return _FakeHTTPResp(
                json.dumps(
                    {"model": "gpt-4o-mini", "choices": [{"message": {"role": "assistant", "content": reply_content}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
            )

        got: list[dict] = []
        loop = QEventLoop()
        bridge.result.connect(lambda r: (got.append(r), loop.quit()))
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(4000)
        with patch.object(desktop_connection, "_open_url", side_effect=_fake_chat_open):
            self.assertTrue(bridge.send("chat", "我家小猫布丁今天超乖"))
            loop.exec()
        timer.stop()

        self.assertEqual(http_calls[0], 1, "必须保持 0 额外 HTTP 请求")
        self.assertEqual(len(got), 1)
        res = got[0]
        self.assertTrue(res["ok"], res)
        self.assertIn("<miku_memory>", seen_sys[0])
        self.assertNotIn("miku_memory", res["text"])
        self.assertEqual(res["text"], "布丁听起来是一只很粘人的小猫呢♪")
        self.assertEqual(len(res["memories"]), 1)
        self.assertEqual(res["memories"][0]["entity"], "布丁")

        # 通过 shell_tray.capture_shell_chat_memory 传给 DesktopMemory.capture_turn
        toasts: list[tuple[str, str]] = []
        fake_shell = SimpleNamespace(
            controller=SimpleNamespace(
                closing=False,
                store=store,
                local_now=lambda: datetime(2026, 6, 1, 14, 0),
                journal_tracker=None,
            ),
            _deliver_memory_toast=lambda cid, body: toasts.append((cid, body)),
        )
        saved = capture_shell_chat_memory(fake_shell, "布丁今天把毛线球滚了一地", sync=True, result=res)
        self.assertEqual(len(saved), 1)
        mem = DesktopMemory(store.root, "")
        with mem.open() as (_db, index):
            tags_info = index.get_card_tags(saved[0][0])
        self.assertEqual(tags_info["entity"], "布丁")
        self.assertIn("养猫宠物", tags_info["tags"])

    def test_seasonal_desk_vignette_at_tier4_distinct_zero_overlap_and_zero_leak(self):
        vrect = focus_desk_props.SEASONAL_VIGNETTE_RECT
        for tier_idx, prect in focus_desk_props.PROP_RECTS.items():
            self.assertFalse(vrect.intersects(prect), f"四季微景与摆件 tier={tier_idx} 重叠")

        # 构造纯木桌底图以逐像素校验 0 透明渗漏
        desk_only = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        desk_only.fill(Qt.transparent)
        with QPainter(desk_only) as dp:
            self.study._table(dp)

        def _count_transparent_leaks(orig: QImage, modified: QImage) -> int:
            r0 = orig.convertToFormat(QImage.Format_RGBA8888)
            r1 = modified.convertToFormat(QImage.Format_RGBA8888)
            b0, b1 = bytes(r0.constBits()), bytes(r1.constBits())
            leaks = 0
            for i in range(3, len(b0), 4):
                if b0[i] == 0 and b1[i] > 0:
                    leaks += 1
            return leaks

        # tier=3 时不应在 SEASONAL_VIGNETTE_RECT 绘制 60h 满阶微景
        crop_rect = QRect(int(vrect.left()), int(vrect.top()), int(vrect.width()), int(vrect.height()))
        t3_plain = desk_only.copy()
        with QPainter(t3_plain) as p:
            focus_desk_props.paint_focus_desk_props(p, 3, scale=1.0, season="")
        t3_spring = desk_only.copy()
        with QPainter(t3_spring) as p:
            focus_desk_props.paint_focus_desk_props(p, 3, scale=1.0, season="spring")
        self.assertEqual(t3_plain.copy(crop_rect), t3_spring.copy(crop_rect))

        # tier=4 时四季各自绘制独特微景、均与空白不同、两两互不相同、且严格 0 透明渗漏与四角全透明
        t4_plain = desk_only.copy()
        with QPainter(t4_plain) as p:
            focus_desk_props.paint_focus_desk_props(p, 4, scale=1.0, season="")

        season_crops: dict[str, QImage] = {}
        for season in ("spring", "summer", "autumn", "winter"):
            canvas = desk_only.copy()
            with QPainter(canvas) as p:
                focus_desk_props.paint_focus_desk_props(p, 4, scale=1.0, elapsed=1.2, season=season)
            self.assertEqual(_count_transparent_leaks(desk_only, canvas), 0, f"season={season} 渗漏到桌面透明区")
            for cx in (0, 511):
                for cy in (0, 511):
                    self.assertEqual(canvas.pixelColor(cx, cy).alpha(), 0)
            crop = canvas.copy(crop_rect)
            self.assertNotEqual(crop, t4_plain.copy(crop_rect), f"season={season} 微景未绘制")
            season_crops[season] = crop

        seasons = list(season_crops.keys())
        for i in range(len(seasons)):
            for j in range(i + 1, len(seasons)):
                self.assertNotEqual(
                    season_crops[seasons[i]],
                    season_crops[seasons[j]],
                    f"{seasons[i]} 与 {seasons[j]} 四季微景应当各具特色",
                )


if __name__ == "__main__":
    unittest.main()

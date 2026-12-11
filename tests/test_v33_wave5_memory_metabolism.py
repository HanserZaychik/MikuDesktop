"""MikuDesktop v3.3 Wave 5 (W5-B) 单元测试：C14 记忆时间代谢、次日温柔追问、中文同义词簇、轻量向量召回与往期回望 UI。"""
from __future__ import annotations

from array import array
import ast
from contextlib import closing
from datetime import date, datetime, timedelta
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop_memory import DesktopMemory, OWNER, SPACE, infer_memory_expiry
from local_memory_index import (
    ARCHIVED_SCORE_MULTIPLIER,
    EXACT_TOKEN_WEIGHT,
    LocalMemoryIndex,
    SYNONYM_CLUSTERS,
    SYNONYM_TOKEN_WEIGHT,
    expand_synonym_tokens,
    tokens,
)
import miku_core.memory_embeddings as mem_emb

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEventLoop, QObject, QTimer
    from PySide6.QtWidgets import QApplication

    import desktop_connection
    from memory_journal import JournalPage, JournalTracker
    from qq_music_monitor import QQMusicMonitor
    from settings_store import Store
    from settings_widgets import NoWheelEventFilter


def _top_imported_modules(rel_path: str) -> set[str]:
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return mods


class _FakeHTTPResp:
    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/json"):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def close(self) -> None:
        self._stream.close()


class Wave5PurityAndSchemaTests(unittest.TestCase):
    """校验纯标准库零 PySide6/零 numpy 约束，以及 W5-A 增量迁移与只读回填契约。"""

    def test_zero_pyside6_and_zero_numpy_in_memory_core_modules(self):
        for rel in ("miku_core/memory_embeddings.py", "local_memory_index.py", "desktop_memory.py"):
            mods = _top_imported_modules(rel)
            forbidden = {m for m in mods if m.lower().startswith(("pyside", "pyqt", "numpy"))}
            self.assertEqual(forbidden, set(), f"{rel} 存在违规依赖: {forbidden}")

        probe = (
            "import json, sys\n"
            "import miku_core.memory_embeddings, local_memory_index, desktop_memory\n"
            "bad = [m for m in sys.modules if m.startswith(('PySide6', 'PyQt', 'numpy'))]\n"
            "print(json.dumps({'bad': bad}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["bad"], [], f"运行时导入不应拉入 PySide6/numpy: {payload['bad']}")

    def test_legacy_focus_migration_and_codex_backfill_sources_contract(self):
        with tempfile.TemporaryDirectory(prefix="miku-w5b-mig-") as tmp:
            root = Path(tmp)
            db_path = root / "desktop_memory.sqlite3"
            # 模拟旧版数据库：journal_focus 缺少 completed_at 列，且无 journal_memory_meta / memory_embeddings
            with closing(sqlite3.connect(db_path)) as conn:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE journal_days (day TEXT PRIMARY KEY);
                        CREATE TABLE journal_songs (title TEXT PRIMARY KEY, seconds REAL NOT NULL);
                        CREATE TABLE journal_focus (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            day TEXT NOT NULL,
                            minutes INTEGER NOT NULL,
                            label TEXT NOT NULL DEFAULT ''
                        );
                        INSERT INTO journal_days(day) VALUES ('2026-08-01');
                        INSERT INTO journal_songs(title, seconds) VALUES ('Tell Your World', 240.0);
                        INSERT INTO journal_focus(day, minutes, label) VALUES ('2026-08-01', 25, '读论文');
                        """
                    )

            mem = DesktopMemory(root, "")
            # 升级前只读调用 codex_backfill_sources 也必须兼容无 completed_at 列的老库
            before = mem.codex_backfill_sources()
            self.assertEqual(before["days"], ["2026-08-01"])
            self.assertEqual(before["focus_rows"][0]["completed_at"], "")
            self.assertEqual(before["songs"], [{"title": "Tell Your World", "seconds": 240.0}])
            self.assertEqual(before["todos"], [])
            self.assertEqual(before["letters"], [])

            # ensure() 幂等迁移补齐 completed_at、journal_memory_meta 与 memory_embeddings
            mem.ensure()
            mem.ensure()
            with closing(sqlite3.connect(db_path)) as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_focus)").fetchall()}
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("completed_at", cols)
            self.assertTrue({"journal_memory_meta", "memory_embeddings"} <= tables)

            # 写入新专注记录自动填入本地 ISO completed_at，并写入待办与周记
            mem.record_focus(date(2026, 8, 2), 30, "写实验代码")
            mem.save_letter("week", "2026-W31", "八月第一封信", "这周一起听了歌，也认真专注啦。")
            with mem.open() as (db, _):
                db.execute(
                    "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, ?, ?)",
                    ("2026-08-02", "整理实验曲线", 1, "2026-08-02T18:00:00"),
                )

            sources = mem.codex_backfill_sources()
            self.assertEqual(len(sources["focus_rows"]), 2)
            self.assertRegex(sources["focus_rows"][1]["completed_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
            self.assertEqual(sources["songs"][0]["title"], "Tell Your World")
            self.assertEqual(len(sources["todos"]), 1)
            self.assertEqual(sources["todos"][0]["text"], "整理实验曲线")
            self.assertTrue(sources["todos"][0]["done"])
            self.assertEqual(len(sources["letters"]), 1)
            self.assertEqual(sources["letters"][0]["period_key"], "2026-W31")


class MemoryMetabolismAndFollowupTests(unittest.TestCase):
    """C14-1：自动过期推断、代谢归档、次日温柔追问、due_promises 过滤与 0.25x 归档降权。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-w5b-meta-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mem = DesktopMemory(self.root, "")

    def test_infer_memory_expiry_rules(self):
        base = datetime(2026, 5, 6, 10, 0)  # 周三
        # 置顶 / preference / identity 永不自动过期
        self.assertEqual(infer_memory_expiry("preference", "我最喜欢抹茶拿铁。", base), ("", ""))
        self.assertEqual(infer_memory_expiry("identity", "我是研究生。", base), ("", ""))
        self.assertEqual(infer_memory_expiry("promise", "明天要参加答辩", base, pinned=True), ("", ""))

        # 带时间锚点的 promise / event / news -> expires_day = due_day, followup_day = due_day + 1
        self.assertEqual(infer_memory_expiry("promise", "明天我们一起听歌吧", base), ("2026-05-07", "2026-05-08"))
        self.assertEqual(infer_memory_expiry("news", "我明天要毕业答辩", base), ("2026-05-07", "2026-05-08"))
        self.assertEqual(infer_memory_expiry("event", "5月10日参加面试", base), ("2026-05-10", "2026-05-11"))

        # 当日病痛/情绪 -> today + 3 天；周级近况 -> today + 7 天
        self.assertEqual(infer_memory_expiry("news", "我今天感冒发烧了，有点头疼", base), ("2026-05-09", ""))
        self.assertEqual(infer_memory_expiry("status", "昨晚熬夜太累了", base), ("2026-05-09", ""))
        self.assertEqual(infer_memory_expiry("news", "最近忙着写开题报告，这周好忙", base), ("2026-05-13", ""))

    def test_metabolism_followup_stale_silence_restore_and_due_promises(self):
        day0 = datetime(2026, 5, 6, 14, 0)
        pref = self.mem.remember_user_with_ids("我最喜欢冰抹茶拿铁。", day0)
        event = self.mem.remember_user_with_ids("我明天要毕业答辩，你能为我加油吗？", day0)
        sick = self.mem.remember_user_with_ids("我今天感冒发烧了，好头疼。", day0)
        missed = self.mem.remember_user_with_ids("我5月1日要去面试。", datetime(2026, 4, 30, 10, 0))

        self.assertEqual(len(pref), 1)
        self.assertEqual(len(event), 1)
        self.assertEqual(len(sick), 1)
        self.assertEqual(len(missed), 1)
        event_id = event[0][0]
        sick_id = sick[0][0]
        missed_id = missed[0][0]

        # 1) 到期当天（2026-05-07）：due_promises 命中毕业答辩，但过滤掉已过期的 5 月 1 日面试
        due = self.mem.due_promises(date(2026, 5, 7))
        self.assertEqual([d["id"] for d in due], [event_id])
        # 先在 2026-05-08 调用 metabolize：毕业答辩处于次日追问窗口不被提前归档；错过次日超 3 天的 5/1 面试静默归档
        archived_count = self.mem.metabolize(date(2026, 5, 8))
        self.assertEqual(archived_count, 1)
        self.assertIsNone(self.mem.pending_followup(date(2026, 5, 7)))

        # 2) 次日（2026-05-08）：毕业答辩触发次日温柔追问
        followup = self.mem.pending_followup(date(2026, 5, 8))
        self.assertIsNotNone(followup)
        self.assertEqual(followup["card_id"], event_id)
        self.assertEqual(followup["due_day"], "2026-05-07")
        self.assertIn("毕业答辩", followup["prompt"])
        self.assertIn("顺利", followup["prompt"])

        # 验证另一条错过次日超 4 天的事件会被 pending_followup 静默归档而不翻旧账
        #（注：v4.1 起追问窗口放宽为 [followup_day, followup_day + 3]，2026-05-08 的毕业答辩在 5/9 仍处宽容期内，故先以 5/12 验证超时归档或仅验证 5/2 事件过期）
        late_missed_id = self.mem.remember_user_with_ids("我5月2日要参加考试。", datetime(2026, 5, 1, 10, 0))[0][0]
        self.assertIsNone(self.mem.pending_followup(date(2026, 5, 12)))
        with closing(sqlite3.connect(self.mem.path)) as conn:
            self.assertEqual(
                conn.execute("SELECT archived FROM journal_memory_meta WHERE card_id=?", (late_missed_id,)).fetchone()[0],
                1,
            )

        # 确认 missed_id 已被静默归档且 memory_cards.status 仍严格保持 'active'（绝不改 status 枚举）
        with closing(sqlite3.connect(self.mem.path)) as conn:
            st = conn.execute("SELECT status FROM memory_cards WHERE id=?", (missed_id,)).fetchone()[0]
            arch = conn.execute("SELECT archived FROM journal_memory_meta WHERE card_id=?", (missed_id,)).fetchone()[0]
        self.assertEqual(st, "active")
        self.assertEqual(arch, 1)

        # 3) 标记已追问后自动置 archived=1，不再重复追问，due_promises 也不再包含它
        self.assertTrue(self.mem.mark_followup_asked(event_id, date(2026, 5, 8)))
        self.assertIsNone(self.mem.pending_followup(date(2026, 5, 8)))
        self.assertEqual(self.mem.due_promises(date(2026, 5, 7)), [])

        # 4) 短期感冒记忆（2026-05-06 + 3 天 = 2026-05-09）：5/10 代谢自动归档；preference 永不归档
        self.assertEqual(self.mem.metabolize(date(2026, 5, 9)), 0)
        self.assertEqual(self.mem.metabolize(date(2026, 5, 10)), 1)

        # page() 兼容元组与 scope 筛选
        stats_act, rows_act, more_act = self.mem.page(scope="active")
        stats_arc, rows_arc, _ = self.mem.page(scope="archived")
        stats_all, rows_all, _ = self.mem.page(scope="all")
        self.assertEqual(len(stats_act), 3)
        self.assertEqual(stats_act, stats_arc)
        self.assertEqual(stats_act, stats_all)
        self.assertFalse(more_act)
        self.assertEqual([r["id"] for r in rows_act], [pref[0][0]])
        self.assertEqual({r["id"] for r in rows_arc}, {event_id, sick_id, missed_id, late_missed_id})
        self.assertEqual(len(rows_all), 5)

        # 5) 恢复活跃：restore_memory 清空 expires_day 并回到活跃列表
        self.assertTrue(self.mem.restore_memory(sick_id))
        self.assertIn(sick_id, {r["id"] for r in self.mem.page(scope="active")[1]})
        self.assertEqual(self.mem.metabolize(date(2026, 6, 1)), 0)

    def test_archived_memory_gets_025x_penalty_and_tagged_recall(self):
        day_old = datetime(2026, 5, 1, 10, 0)
        day_new = datetime(2026, 5, 15, 10, 0)
        old_id = self.mem.remember_user_with_ids("我今天感冒发烧了，嗓子好疼。", day_old)[0][0]
        self.mem.metabolize(date(2026, 5, 15))
        new_id = self.mem.remember_user_with_ids("我最喜欢蜂蜜柠檬水缓解嗓子疼。", day_new)[0][0]

        with closing(sqlite3.connect(self.mem.path)) as conn:
            idx = LocalMemoryIndex(conn, SPACE, clock=lambda: day_new.timestamp())
            hits = idx.search(OWNER, "嗓子疼", pinned=False, limit=4)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["id"], new_id)
        self.assertEqual(hits[1]["id"], old_id)
        self.assertEqual(hits[0]["archived"], 0)
        self.assertEqual(hits[1]["archived"], 1)
        # 归档记忆被施加 0.25x 强降权，得分显著低于同关键词活跃记忆
        self.assertLess(hits[1]["score"], hits[0]["score"] * 0.4)
        self.assertAlmostEqual(ARCHIVED_SCORE_MULTIPLIER, 0.25)

        # recall() 与 recall_for_prompt() 高匹配时带 [往期回望] 标记低频召回
        recalled = self.mem.recall("感冒发烧")
        self.assertTrue(any(item["记忆"].startswith("[往期回望] ") and "感冒发烧" in item["记忆"] for item in recalled))
        prompt_lines = self.mem.recall_for_prompt("感冒发烧", limit=4)
        self.assertTrue(any("[往期回望" in line and "感冒发烧" in line for line in prompt_lines))

    def test_pinned_memory_never_archived_even_after_due_day(self):
        day0 = datetime(2026, 5, 6, 10, 0)
        cid = self.mem.remember_user_with_ids("我明天要毕业答辩。", day0)[0][0]
        row = self.mem.page()[1][0]
        self.mem.change(row, pinned=True)
        self.assertEqual(self.mem.metabolize(date(2026, 5, 20)), 0)
        self.assertEqual([r["id"] for r in self.mem.page(scope="active")[1]], [cid])


class SynonymClusterSearchTests(unittest.TestCase):
    """C14-2：22 组日常同义词簇离线检索与 1.0 vs 0.55 权重排序校验。"""

    def test_synonym_clusters_count_tokens_compat_and_cross_term_recall(self):
        self.assertGreaterEqual(len(SYNONYM_CLUSTERS), 55)
        self.assertEqual(EXACT_TOKEN_WEIGHT, 1.0)
        self.assertEqual(SYNONYM_TOKEN_WEIGHT, 0.55)
        self.assertIn("论文", tokens("最近写论文卡壳了"))
        expanded = expand_synonym_tokens("最近写论文卡壳了")
        self.assertIn("开题", expanded)
        self.assertIn("仿真", expanded)
        self.assertIn("实验", expanded)
        self.assertNotIn("论文", expanded)

        with closing(sqlite3.connect(":memory:")) as db:
            idx = LocalMemoryIndex(db, SPACE, clock=lambda: datetime(2026, 5, 10, 12, 0).timestamp())
            syn_id = idx.put(
                OWNER,
                kind="promise",
                title="约定",
                content="下周二要交开题报告和跑仿真实验。",
                source="syn/1",
                evidence="聊天",
            )
            noise_id = idx.put(
                OWNER,
                kind="note",
                title="手记",
                content="周末去公园散步看樱花。",
                source="syn/2",
                evidence="聊天",
            )
            db.commit()

            # FTS5 模式：「最近写论文卡壳了」跨词精准召回「开题报告和跑仿真实验」
            hits = idx.search(OWNER, "最近写论文卡壳了", pinned=False, limit=4)
            self.assertTrue(hits)
            self.assertEqual(hits[0]["id"], syn_id)
            self.assertNotIn(noise_id, [h["id"] for h in hits])

            # 降级 LIKE 模式同样生效
            idx.fts = False
            like_hits = idx.search(OWNER, "最近写论文卡壳了", pinned=False, limit=4)
            self.assertTrue(like_hits)
            self.assertEqual(like_hits[0]["id"], syn_id)

            # 加入精确词命中条目后，精确词（1.0）始终严格排在纯同义词（0.55）之前
            idx.fts = True
            exact_id = idx.put(
                OWNER,
                kind="note",
                title="手记",
                content="最近写论文的第三章结构已经定下来了。",
                source="syn/3",
                evidence="聊天",
            )
            db.commit()
            ranked = idx.search(OWNER, "最近写论文卡壳了", pinned=False, limit=4)
            self.assertEqual([h["id"] for h in ranked[:2]], [exact_id, syn_id])
            self.assertGreater(ranked[0]["score"], ranked[1]["score"])


class EmbeddingsAndCircuitBreakerTests(unittest.TestCase):
    """C14-3：500 条 512 维纯 Python BLOB 点积性能、默认关闭 0 请求、语义召回与会话级熔断。"""

    def setUp(self):
        mem_emb.reset_circuit_breaker()
        self.addCleanup(mem_emb.reset_circuit_breaker)

    def test_500_by_512_blob_dot_product_under_50ms(self):
        rng = random.Random(2026)
        dim = 512
        q_vec = mem_emb.normalize_vector([rng.uniform(-1.0, 1.0) for _ in range(dim)])
        self.assertIsNotNone(q_vec)

        blob_rows: list[tuple[str, int, bytes]] = []
        # 放入 499 条随机归一化向量 + 1 条与查询完全同向的目标向量
        for i in range(499):
            raw = [rng.uniform(-1.0, 1.0) for _ in range(dim)]
            packed = mem_emb.vector_to_blob(raw)
            self.assertIsNotNone(packed)
            blob_rows.append((f"card-{i}", packed[1], packed[0]))
        target_blob, target_dim = mem_emb.vector_to_blob(q_vec)
        blob_rows.append(("card-target", target_dim, target_blob))

        # 预热一次后计时 500 条 512 维纯 Python 点积
        _ = mem_emb.score_blob_vectors(q_vec, blob_rows[:10], top_k=3)
        t0 = time.perf_counter()
        top = mem_emb.score_blob_vectors(q_vec, blob_rows, min_score=0.0, top_k=5)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertEqual(top[0][0], "card-target")
        self.assertGreater(top[0][1], 0.999)
        self.assertLess(elapsed_ms, 50.0, f"500 条 512 维点积耗时超标: {elapsed_ms:.2f}ms")

    def test_default_disabled_zero_network_and_circuit_breaker_fallback(self):
        with tempfile.TemporaryDirectory(prefix="miku-w5b-emb-") as tmp:
            mem = DesktopMemory(Path(tmp), "")
            mem.add("周末想带着相机去湖边看晚霞。")

            with patch.object(mem_emb, "urlopen_local_aware", side_effect=AssertionError("禁止发起网络请求")):
                # 1) 默认关闭 / 未传 embedding_config -> 0 网络请求
                self.assertTrue(mem.recall_for_prompt("晚霞", limit=4))
                # 2) enabled=False -> 0 网络请求
                self.assertTrue(
                    mem.recall_for_prompt(
                        "晚霞",
                        limit=4,
                        embedding_config={"enabled": False, "base_url": "https://api.openai.com/v1", "api_key": "sk-1"},
                    )
                )
                # 3) 非 api 后端 -> 0 网络请求
                self.assertTrue(
                    mem.recall_for_prompt(
                        "晚霞",
                        limit=4,
                        embedding_config={"enabled": True, "backend": "miku_bot", "base_url": "https://api.openai.com/v1", "api_key": "sk-1"},
                    )
                )
                # 4) 公网无 Key -> 0 网络请求
                self.assertTrue(
                    mem.recall_for_prompt(
                        "晚霞",
                        limit=4,
                        embedding_config={"enabled": True, "backend": "api", "base_url": "https://api.openai.com/v1", "api_key": ""},
                    )
                )

            # 5) HTTP 404 触发会话级熔断，后续请求 0 次网络调用且静默降级至离线召回
            calls = [0]

            def _http_404(req, **_kw):
                calls[0] += 1
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"not found"))

            cfg_404 = {
                "enabled": True,
                "backend": "api",
                "base_url": "https://api.siliconflow.cn/v1",
                "api_key": "sk-test",
                "model": "",
            }
            with patch.object(mem_emb, "urlopen_local_aware", side_effect=_http_404):
                r1 = mem.recall_for_prompt("晚霞", limit=4, embedding_config=cfg_404)
                r2 = mem.recall_for_prompt("晚霞", limit=4, embedding_config=cfg_404)
            self.assertEqual(calls[0], 1, "首次 404 熔断后二次请求应零等待跳过网络")
            self.assertTrue(mem_emb.is_circuit_open("https://api.siliconflow.cn/v1", "BAAI/bge-m3"))
            self.assertTrue(any("晚霞" in line for line in r1))
            self.assertTrue(any("晚霞" in line for line in r2))

            # 6) TimeoutError 同样触发熔断
            calls_timeout = [0]

            def _timeout(_req, **_kw):
                calls_timeout[0] += 1
                raise TimeoutError("timed out")

            cfg_timeout = {
                "enabled": True,
                "backend": "api",
                "base_url": "https://api.openai.com/v1",
                "api_key": "sk-test",
                "model": "text-embedding-3-small",
            }
            with patch.object(mem_emb, "urlopen_local_aware", side_effect=_timeout):
                mem.recall_for_prompt("相机", limit=4, embedding_config=cfg_timeout)
                mem.recall_for_prompt("相机", limit=4, embedding_config=cfg_timeout)
            self.assertEqual(calls_timeout[0], 1)
            self.assertTrue(mem_emb.is_circuit_open("https://api.openai.com/v1", "text-embedding-3-small"))

    def test_online_embeddings_cache_and_semantic_recall_without_lexical_overlap(self):
        with tempfile.TemporaryDirectory(prefix="miku-w5b-sem-") as tmp:
            mem = DesktopMemory(Path(tmp), "")
            card_id = mem.add("我在准备去北海道看粉雪和泡温泉。")

            request_batches: list[object] = []

            def _fake_embed_open(req, *, timeout=2.0, **_kw):
                self.assertLessEqual(timeout, 2.5)
                body = json.loads(req.data.decode("utf-8"))
                inp = body["input"]
                items = inp if isinstance(inp, list) else [inp]
                request_batches.append(items)
                data = []
                for idx, txt in enumerate(items):
                    # 让“冬日北国旅行”与“北海道看粉雪和泡温泉”高度同向，且零词面重叠
                    vec = [0.95, 0.30, 0.05, 0.0] if ("北海道" in txt or "北国" in txt) else [0.0, 0.0, 0.1, 0.99]
                    data.append({"index": idx, "embedding": vec})
                return _FakeHTTPResp(json.dumps({"data": data}).encode("utf-8"))

            cfg = {
                "enabled": True,
                "backend": "api",
                "base_url": "https://api.openai.com/v1",
                "api_key": "sk-test",
                "model": "text-embedding-3-small",
            }
            with patch.object(mem_emb, "urlopen_local_aware", side_effect=_fake_embed_open):
                # 首次请求：同时携带 query 与待补齐卡片，并落盘 BLOB 缓存
                recalled1 = mem.recall_for_prompt("想去冬日北国度假", limit=4, embedding_config=cfg)
                # 二次请求：卡片已命中缓存，仅发送 query 本身
                recalled2 = mem.recall_for_prompt("想去冬日北国度假", limit=4, embedding_config=cfg)

            self.assertEqual(len(request_batches[0]), 2)
            self.assertEqual(len(request_batches[1]), 1)
            self.assertTrue(any("北海道" in line for line in recalled1))
            self.assertTrue(any("北海道" in line for line in recalled2))
            with closing(sqlite3.connect(mem.path)) as conn:
                row = conn.execute("SELECT model, dim, length(vec) FROM memory_embeddings WHERE card_id=?", (card_id,)).fetchone()
            self.assertEqual(row, ("text-embedding-3-small", 4, 16))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Wave5JournalUiAndConnectionTests(unittest.TestCase):
    """C14-4：往期回望紧凑筛选、一键恢复、440×470 零横向溢出与 Bridge 后台透传测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        mem_emb.reset_circuit_breaker()
        self.addCleanup(mem_emb.reset_circuit_breaker)
        self.temp = tempfile.TemporaryDirectory(prefix="miku-w5b-ui-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _wait(self, tracker, condition, timeout=5.0):
        self.app.processEvents()
        if condition():
            return
        deadline = time.monotonic() + timeout
        loop = QEventLoop()
        wakeup = QTimer()
        wakeup.setSingleShot(True)
        wakeup.timeout.connect(loop.quit)
        tracker.finished.connect(loop.quit)
        try:
            while not condition():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                wakeup.start(min(15, max(1, int(remaining * 1000))))
                loop.exec()
                self.app.processEvents()
        finally:
            wakeup.stop()
            try:
                tracker.finished.disconnect(loop.quit)
            except (RuntimeError, TypeError):
                pass
        self.assertTrue(condition())

    def test_journal_archived_filter_restore_no_wheel_guard_and_440x470_zero_overflow(self):
        controller = QObject()
        controller.store = SimpleNamespace(root=self.root, settings={"bot_root": ""})
        controller.local_now = lambda: datetime(2026, 5, 20, 14, 0)
        controller.app = self.app
        controller.qq_monitor = QQMusicMonitor(controller)
        tracker = JournalTracker(controller)
        self.addCleanup(tracker.stop)

        mem = DesktopMemory(self.root, "")
        mem.remember_user_with_ids("我最喜欢冰镇抹茶拿铁，而且喜欢在窗台边慢慢喝上一整杯。", datetime(2026, 5, 1, 10, 0))
        mem.remember_user_with_ids(
            "我今天感冒发烧了而且嗓子特别疼，需要多喝热水早点休息把身体养好。",
            datetime(2026, 5, 1, 10, 0),
        )
        mem.metabolize(date(2026, 5, 20))

        page = JournalPage(tracker)
        page.resize(440, 470)
        page.show()
        self.addCleanup(page.close)

        # 默认仅显示活跃记忆（1 条抹茶拿铁），且 440×470 零横向溢出
        self._wait(tracker, lambda: page.entries.count() == 1 and "抹茶" in page.detail.toPlainText())
        self.assertTrue(page.scope_active_button.isChecked())
        self.assertFalse(page.restore.isVisible())
        self.assertTrue(page.pin.isVisible())
        self.assertEqual(page.entries.horizontalScrollBar().maximum(), 0)
        self.assertEqual(page.scroll_area.horizontalScrollBar().maximum(), 0)
        self.assertTrue(any(isinstance(c, NoWheelEventFilter) for c in page.children()))

        # 切到「往期回望」：柔和标明 [往期回望] 并展示一键「恢复活跃」按钮
        page.scope_archived_button.click()
        self._wait(tracker, lambda: page.entries.count() == 1 and "感冒发烧" in page.detail.toPlainText())
        self.assertIn("[往期回望]", page.entries.item(0).text())
        self.assertIn("[往期回望]", page.detail.toPlainText())
        self.assertTrue(page.restore.isVisible())
        self.assertTrue(page.restore.isEnabled())
        self.assertFalse(page.pin.isVisible())
        self.assertEqual(page.entries.horizontalScrollBar().maximum(), 0)

        # 切到「全部」：同时看到活跃与归档共 2 条
        page.scope_all_button.click()
        self._wait(tracker, lambda: page.entries.count() == 2)
        self.assertEqual(page.entries.horizontalScrollBar().maximum(), 0)

        # 切回「往期回望」并一键恢复活跃
        page.scope_archived_button.click()
        self._wait(tracker, lambda: page.entries.count() == 1 and page.restore.isVisible())
        page.restore.click()
        self._wait(tracker, lambda: page.entries.count() == 0)

        # 切回「活跃」确认已恢复为 2 条活跃记忆
        page.scope_active_button.click()
        self._wait(tracker, lambda: page.entries.count() == 2)
        self.assertEqual(page.entries.horizontalScrollBar().maximum(), 0)

    def test_bridge_passes_embedding_settings_in_background_worker(self):
        store = Store(self.root / "data")
        store.settings.update(
            chat_backend="api",
            api_base_url="https://api.openai.com/v1",
            api_key="sk-test",
            api_model="gpt-4o-mini",
            api_stream=False,
            memory_embedding_enabled=True,
            memory_embedding_model="text-embedding-3-small",
        )
        mem = DesktopMemory(store.root, "")
        mem.add("我准备秋天去京都看红叶。")

        bridge = desktop_connection.Bridge(store, offline=False)
        self.addCleanup(bridge.stop)

        captured_sys: list[str] = []
        embed_calls = [0]

        def _fake_embed_open(req, **_kw):
            embed_calls[0] += 1
            body = json.loads(req.data.decode("utf-8"))
            items = body["input"] if isinstance(body["input"], list) else [body["input"]]
            data = [{"index": i, "embedding": [0.9, 0.1, 0.0, 0.0]} for i in range(len(items))]
            return _FakeHTTPResp(json.dumps({"data": data}).encode("utf-8"))

        def _fake_chat_open(req, *, endpoint, timeout):
            payload = json.loads(req.data.decode("utf-8"))
            captured_sys.append(payload["messages"][0]["content"])
            reply = {"model": "gpt-4o-mini", "choices": [{"message": {"role": "assistant", "content": "红叶一定很美♪"}}]}
            return _FakeHTTPResp(json.dumps(reply, ensure_ascii=False).encode("utf-8"))

        got: list[dict] = []
        loop = QEventLoop()
        bridge.result.connect(lambda r: (got.append(r), loop.quit()))
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(4000)

        with patch.object(mem_emb, "urlopen_local_aware", side_effect=_fake_embed_open), \
             patch.object(desktop_connection, "_open_url", side_effect=_fake_chat_open):
            self.assertTrue(bridge.send("chat", "想规划一趟赏枫旅行"))
            loop.exec()
        timer.stop()

        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["ok"], got[0])
        self.assertEqual(embed_calls[0], 1)
        self.assertTrue(captured_sys and "京都看红叶" in captured_sys[0])


if __name__ == "__main__":
    unittest.main()

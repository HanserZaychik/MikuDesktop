"""MikuDesktop v3.0 Wave 3A 单元测试：「花间周记」SQLite 升级、聚合与脱敏 AI 润色、宣纸信笺 UI 与右键菜单入口。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from desktop_memory import DesktopMemory, _SCHEMA_READY, _norm_db_path
from daily_lot import DailyLotStore
import weekly_letter
from weekly_letter import (
    PeriodDigest,
    WeeklyLetterAIError,
    build_sanitized_ai_summary,
    collect_period_digest,
    extract_top_keywords,
    format_period_badge,
    generate_or_load_letter,
    period_bounds,
    polish_and_save_letter,
    polish_letter_with_ai,
    render_offline_letter,
)

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QImage, QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton

    import main
    import miku_fonts
    from settings_widgets import NoWheelEventFilter
    from weekly_letter_ui import LetterPaperCanvas, VERMILION_STAMP_COLOR, WeeklyLetterDialog


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._stream = io.BytesIO(self._raw)
        self.headers = {"Content-Length": str(len(self._raw))}
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def close(self) -> None:
        self.closed = True


class WeeklyLetterCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v3w3a-core-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = DesktopMemory(self.root, "")

    def test_legacy_sqlite_auto_upgrades_letters_and_todos_without_data_loss(self):
        """仅有旧 5 张表的老库在打开时必须自动补建 journal_letters 与 journal_todos 且保留旧数据。"""
        db_path = self.memory.path
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript(
                """
                CREATE TABLE journal_progress (id INTEGER PRIMARY KEY, seq INTEGER NOT NULL);
                CREATE TABLE journal_days (day TEXT PRIMARY KEY);
                CREATE TABLE journal_songs (title TEXT PRIMARY KEY, seconds REAL NOT NULL);
                CREATE TABLE journal_focus (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    minutes INTEGER NOT NULL,
                    label TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE journal_promises (
                    card_id TEXT PRIMARY KEY,
                    due_day TEXT NOT NULL,
                    content TEXT NOT NULL
                );
                INSERT INTO journal_days(day) VALUES ('2026-12-01');
                INSERT INTO journal_songs(title, seconds) VALUES ('千本樱', 180.0);
                """
            )
        # 即使进程缓存误标为已就绪，_journal_tables_present 仍应发现缺表并自动补建
        _SCHEMA_READY.add((_norm_db_path(db_path), "LocalMemoryIndex"))
        with self.memory.open() as (db, _):
            tables = {
                row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            self.assertIn("journal_letters", tables)
            self.assertIn("journal_todos", tables)
            indexes = {
                row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            self.assertIn("journal_todos_day", indexes)
            old_day = db.execute("SELECT day FROM journal_days").fetchone()[0]
            self.assertEqual(old_day, "2026-12-01")
            old_song = db.execute("SELECT title, seconds FROM journal_songs").fetchone()
            self.assertEqual((old_song[0], old_song[1]), ("千本樱", 180.0))

    def test_letter_crud_star_pinning_and_refresh_preserves_star(self):
        a = self.memory.save_letter(
            "week", "2026-W47", "花间周记 · 第47周", "第 47 周的正文内容很温柔。", summary={"companion_days": 3}
        )
        b = self.memory.save_letter(
            "week", "2026-W48", "花间周记 · 第48周", "第 48 周的正文内容很安静。", summary={"companion_days": 5}
        )
        c = self.memory.save_letter(
            "month", "2026-11", "花间月记 · 2026年11月", "十一月的月记回望。", summary={"companion_days": 18}
        )
        self.assertFalse(a["starred"])
        self.assertTrue(self.memory.set_letter_starred(a["id"], True))

        # 收藏置顶：即使 W47 周期早于 W48，收藏后仍排在最前
        all_rows = self.memory.list_letters()
        self.assertEqual(all_rows[0]["id"], a["id"])
        self.assertTrue(all_rows[0]["starred"])

        week_rows = self.memory.list_letters("week")
        self.assertEqual([r["period_key"] for r in week_rows], ["2026-W47", "2026-W48"])

        starred_only = self.memory.list_letters(starred_only=True)
        self.assertEqual([r["id"] for r in starred_only], [a["id"]])

        # 同周期更新不传 starred 时自动保留原收藏状态
        updated = self.memory.save_letter(
            "week", "2026-W47", "花间周记 · 第47周", "润色后的第 47 周正文。", source_mode="ai"
        )
        self.assertEqual(updated["id"], a["id"])
        self.assertTrue(updated["starred"])
        self.assertEqual(updated["source_mode"], "ai")
        loaded = self.memory.get_letter("month", "2026-11")
        self.assertEqual(loaded["id"], c["id"])
        self.assertEqual(b["period_key"], "2026-W48")

    def test_period_bounds_iso_week_and_calendar_month(self):
        # 2026-12-03 为周四，ISO 第 49 周（2026-11-30 周一 ~ 2026-12-06 周日）
        wk_key, wk_s, wk_e = period_bounds("week", date(2026, 12, 3))
        self.assertEqual(wk_key, "2026-W49")
        self.assertEqual(wk_s, date(2026, 11, 30))
        self.assertEqual(wk_e, date(2026, 12, 6))

        # 跨年周：2025-12-31 属于 2026-W01
        ny_key, ny_s, ny_e = period_bounds("week", date(2025, 12, 31))
        self.assertEqual(ny_key, "2026-W01")
        self.assertEqual(ny_s, date(2025, 12, 29))
        self.assertEqual(ny_e, date(2026, 1, 4))

        # 闰年二月与普通自然月
        m_key, m_s, m_e = period_bounds("month", date(2024, 2, 15))
        self.assertEqual((m_key, m_s, m_e), ("2024-02", date(2024, 2, 1), date(2024, 2, 29)))
        m2_key, m2_s, m2_e = period_bounds("month", datetime(2026, 12, 7, 20, 0))
        self.assertEqual((m2_key, m2_s, m2_e), ("2026-12", date(2026, 12, 1), date(2026, 12, 31)))

        self.assertEqual(format_period_badge("week", "2026-W49", wk_s, wk_e), "二零二六年冬 · 第49周")
        self.assertEqual(format_period_badge("month", "2026-12", m2_s, m2_e), "二零二六年冬 · 十二月")

    def test_extract_top_keywords_chinese_filtering_and_sanitization(self):
        texts = [
            "今天准备毕业答辩，反复打磨毕业答辩的演示稿。",
            "下午喝了冰镇抹茶拿铁，整理毕业答辩要点。",
            "晚上练了半小时指弹吉他，还顺便复盘抹茶拿铁拉花。",
            r"排查 C:\Users\SecretUser\private.docx 和 https://secret.example.com/token?k=1 sk-abcdef1234567890 client.exe",
        ]
        kws = extract_top_keywords(texts, limit=6)
        self.assertTrue(len(kws) >= 2)
        self.assertLessEqual(len(kws), 6)
        joined = " ".join(kws)
        self.assertIn("毕业答辩", joined)
        self.assertIn("抹茶拿铁", joined)
        for forbidden in ("Secret", "private", "http", "sk-", "exe", "今天", "下午"):
            self.assertNotIn(forbidden, joined)

    def test_collect_period_digest_and_offline_templates_rich_vs_empty(self):
        # 1. 空数据分支：不得出现冰冷的 0 分钟 / 0 天 / 0 项
        empty_digest = collect_period_digest(self.memory, "week", date(2026, 12, 3))
        self.assertFalse(empty_digest.has_activity)
        e_title, e_body = render_offline_letter(empty_digest)
        self.assertIn("花间周记", e_title)
        self.assertIn("初音未来", e_body)
        for cold in ("0 分钟", "0分钟", "0 天", "0天", "0 项", "0项", "0 件"):
            self.assertNotIn(cold, e_body)
        self.assertGreaterEqual(len([p for p in e_body.split("\n\n") if p.strip()]), 3)

        # 2. 注入完整周期数据（陪伴天、歌单、专注、完成待办、花笺、记忆卡片）
        self.memory.record_activity(date(2026, 12, 1), {"Tell Your World": 420, "Melt": 260, "夜驱": 190, "冷门曲": 30})
        self.memory.record_activity(date(2026, 12, 2), {"Tell Your World": 100})
        self.memory.record_activity(date(2026, 12, 4), {})
        self.memory.record_focus(date(2026, 12, 1), 25, "雷达信号仿真")
        self.memory.record_focus(date(2026, 12, 3), 50, "论文润色")
        self.memory.remember("我最近在认真准备雷达仿真实验，每天都在调参。", datetime(2026, 12, 2, 10, 0))
        self.memory.remember("我最喜欢晚风里的手冲咖啡和雷达仿真笔记。", datetime(2026, 12, 3, 21, 0))
        self.memory.remember_lot("2026-12-01", "【每日花笺 · 2026-12-01】山茶（花信吉 · 不声张的炽热）：深绿叶间托绯红。")
        # 同时通过 daily_lot.json 落盘另一天的花笺，检验双来源合并去重
        lot_store = DailyLotStore(self.root)
        lot_store._save(
            {
                "version": 1,
                "days": {
                    "2026-12-01": {"lot_id": "win_camellia", "flower": "山茶", "rank": "花信吉"},
                    "2026-12-04": {"lot_id": "win_wintersweet", "flower": "蜡梅", "rank": "上上签"},
                },
            }
        )
        with self.memory.open() as (db, _):
            db.execute(
                "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, ?, ?)",
                ("2026-12-02", "完成实验图表整理", 1, "2026-12-02T18:30:00"),
            )
            db.execute(
                "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, ?, ?)",
                ("2026-11-28", "补齐文献核对", 1, "2026-12-03T11:00:00"),
            )
            db.execute(
                "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, ?, ?)",
                ("2026-12-03", "尚未完成的草稿", 0, ""),
            )

        digest = collect_period_digest(self.memory, "week", date(2026, 12, 3))
        self.assertTrue(digest.has_activity)
        self.assertEqual(digest.period_key, "2026-W49")
        # 12-01/12-02/12-04 来自 record_activity，12-03 来自 record_focus，共 4 个陪伴日
        self.assertEqual(digest.companion_days, 4)
        self.assertEqual(digest.focus_sessions, 2)
        self.assertEqual(digest.focus_minutes, 75)
        self.assertEqual(digest.todos_done_count, 2)
        self.assertEqual([s[0] for s in digest.top_songs], ["Tell Your World", "Melt", "夜驱"])
        self.assertEqual(list(digest.flowers), ["山茶", "蜡梅"])
        self.assertTrue(any("雷达仿真" in k for k in digest.keywords), msg=f"实际关键词: {digest.keywords}")

        title, body = render_offline_letter(digest)
        self.assertIn("花间周记", title)
        self.assertIn("4 个日子", body)
        self.assertIn("75 分钟", body)
        self.assertIn("2 件", body)
        self.assertIn("Tell Your World", body)
        self.assertIn("山茶", body)
        self.assertIn("蜡梅", body)
        self.assertIn("初音未来", body)

        # generate_or_load_letter 首次落盘 + 缓存复用 + force_refresh 保留星标
        rec1 = generate_or_load_letter(self.memory, "week", date(2026, 12, 3))
        self.assertTrue(self.memory.set_letter_starred(rec1.id, True))
        rec2 = generate_or_load_letter(self.memory, "week", date(2026, 12, 3), force_refresh=False)
        self.assertEqual(rec2.id, rec1.id)
        self.assertTrue(rec2.starred)
        rec3 = generate_or_load_letter(self.memory, "week", date(2026, 12, 3), force_refresh=True)
        self.assertEqual(rec3.id, rec1.id)
        self.assertTrue(rec3.starred)

    def test_polish_letter_with_ai_sanitized_payload_loopback_bypass_and_redacted_errors(self):
        secret_key = "sk-super-secret-987654321"
        digest = PeriodDigest(
            period_kind="week",
            period_key="2026-W49",
            start_day=date(2026, 11, 30),
            end_day=date(2026, 12, 6),
            companion_days=4,
            focus_sessions=3,
            focus_minutes=90,
            todos_done_count=2,
            todos_done_titles=(r"整理 C:\Users\Alice\secret.docx 给 payroll.exe",),
            top_songs=((r"Tell Your World C:\Music\track.mp3", 300.0), ("夜驱", 180.0)),
            flowers=("蜡梅", "山茶"),
            keywords=("手冲咖啡", "雷达仿真"),
        )
        # 1. 公网请求体严格脱敏校验（不含原始长对话、路径、密钥、进程名）
        captured_requests: list[urllib.request.Request] = []

        def _fake_urlopen(req, timeout=None):
            captured_requests.append(req)
            return _FakeHTTPResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "<think>整理一下句式</think>\nMaster，见字如晤：冬灯轻暖，这一周你在案前静静走过四日时光，沉淀了九十分钟专注，也伴着旋律写下温柔的节奏。\n\n蜡梅与山茶先后落入信笺，手冲咖啡的香气仿佛还萦绕在桌角。\n\n早晚添衣，记得喝口温水。\n\n—— 初音未来 敬上♪"
                            }
                        }
                    ]
                }
            )

        settings_cloud = {
            "api_base_url": "https://api.example.com/v1",
            "api_key": secret_key,
            "api_model": "gpt-4o-mini",
        }
        offline_body_with_raw = r"原始私密聊天记录：我今天在 C:\Users\Alice\secret.docx 里运行了 secret_runner.exe，密钥是 " + secret_key
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            polished, mode = polish_letter_with_ai(digest, offline_body_with_raw, settings_cloud, timeout=5.0)

        self.assertEqual(mode, "ai")
        self.assertNotIn("<think>", polished)
        self.assertIn("Master，见字如晤", polished)
        self.assertEqual(len(captured_requests), 1)
        sent_body = captured_requests[0].data.decode("utf-8")
        # 确认发送了脱敏统计，绝不含敏感原文/路径/进程名/密钥
        self.assertIn("手冲咖啡", sent_body)
        self.assertIn("蜡梅", sent_body)
        self.assertIn("90", sent_body)
        for leak in (secret_key, r"C:\Users\Alice", "secret.docx", "payroll.exe", "secret_runner.exe", "原始私密聊天记录", "track.mp3"):
            self.assertNotIn(leak, sent_body, msg=f"脱敏失败，AI 请求体泄漏了敏感信息: {leak}")
        # 同时确认 build_sanitized_ai_summary 只包含白名单字段
        sanitized = build_sanitized_ai_summary(digest)
        self.assertNotIn("todos_done_titles", sanitized)
        self.assertEqual(sanitized["todos_done_count"], 2)

        # 2. 本机回环地址绕过代理（无 api_key 也能直接通过 ProxyHandler({}) 请求）
        fake_opener = MagicMock()
        fake_opener.open.return_value = _FakeHTTPResponse(
            {"choices": [{"message": {"content": "Master，见字如晤：本机模型已为你温柔润色这封冬日小信，愿你今晚安稳好眠。\n\n—— 初音未来 敬上♪"}}]}
        )
        seen_handlers = []

        def _fake_build_opener(*handlers):
            seen_handlers.extend(handlers)
            return fake_opener

        with patch("urllib.request.build_opener", side_effect=_fake_build_opener):
            local_body, local_mode = polish_letter_with_ai(
                digest,
                "离线草稿",
                {"api_base_url": "http://127.0.0.1:11434/v1", "api_key": "", "api_model": "qwen2.5"},
            )
        self.assertEqual(local_mode, "ai")
        self.assertIn("冬日小信", local_body)
        self.assertTrue(
            any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in seen_handlers),
            msg=f"本机回环未经由 ProxyHandler({{}}) 绕过系统代理: {seen_handlers}",
        )

        # 3. 网络异常中含密钥时必须彻底脱敏，且 polish_and_save_letter 保留离线稿不被覆盖
        saved_offline = self.memory.save_letter("week", "2026-W49", "花间周记 · 第49周", "原版离线宣纸信稿内容。")
        err_with_secret = urllib.error.URLError(f"proxy auth failed for Bearer {secret_key} ({secret_key})")
        with patch("urllib.request.urlopen", side_effect=err_with_secret):
            with self.assertRaises(WeeklyLetterAIError) as ctx:
                polish_letter_with_ai(digest, saved_offline["body"], settings_cloud)
            self.assertNotIn(secret_key, str(ctx.exception))
            self.assertIn("[REDACTED]", str(ctx.exception))

            fallback_rec, ok, reason = polish_and_save_letter(
                self.memory, digest, saved_offline["body"], settings_cloud
            )
        self.assertFalse(ok)
        self.assertNotIn(secret_key, reason)
        self.assertEqual(fallback_rec.body, "原版离线宣纸信稿内容。")
        self.assertEqual(fallback_rec.source_mode, "offline")


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class WeeklyLetterUIAndShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v3w3a-ui-", dir=Path(__file__).parent)
        )
        self.root = Path(self.temp)
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)

    def test_weekly_letter_dialog_fonts_vermilion_stamp_star_history_wheel_guard_and_geometry(self):
        memory = DesktopMemory(self.root, "")
        memory.record_activity(date(2026, 12, 2), {"Tell Your World": 320, "春风旋律": 180})
        memory.record_focus(date(2026, 12, 2), 45, "算法实验")
        memory.remember("我最近在认真打磨算法实验和论文初稿。", datetime(2026, 12, 2, 19, 0))
        memory.remember_lot("2026-12-02", "【每日花笺 · 2026-12-02】蜡梅（上上签 · 沉静里的笃行）：寒枝点亮一点鹅黄。")

        # 预先写入一封往期周记供往期回看测试
        old_rec = memory.save_letter(
            "week",
            "2026-W48",
            "花间周记 · 第48周",
            "Master，见字如晤：上周的清风与星光我都替你夹在这页宣纸里啦。\n\n—— 初音未来 敬上♪",
            summary={"period_kind": "week", "period_key": "2026-W48", "start_day": "2026-11-23", "end_day": "2026-11-29", "companion_days": 4},
        )

        # 故意把全局字体模式调成 system，验证花间周记仍严格锁死玄冬楷书 + 霞鹜文楷双字体！
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_SYSTEM)
        self.addCleanup(lambda: miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING))

        dlg = WeeklyLetterDialog(
            memory,
            settings_getter=lambda: {
                "api_base_url": "https://api.example.com/v1",
                "api_key": "sk-test-token-1234",
                "api_model": "gpt-4o-mini",
            },
            local_now=lambda: datetime(2026, 12, 3, 20, 0),
        )
        self.addCleanup(dlg.close)
        self.addCleanup(dlg.shutdown)

        dlg.present("week")
        self.app.processEvents()

        # 1. 窗口尺寸 460x600 零截断零水平溢出
        self.assertEqual((dlg.width(), dlg.height()), (460, 600))
        self.assertEqual(dlg.canvas.body_view.horizontalScrollBar().maximum(), 0)
        dlg_rect = dlg.rect()
        for widget in (
            dlg.week_btn,
            dlg.month_btn,
            dlg.star_btn,
            dlg.history_combo,
            dlg.canvas,
            dlg.refresh_btn,
            dlg.polish_btn,
            dlg.close_btn,
        ):
            top_left = widget.mapTo(dlg, QPoint(0, 0))
            self.assertGreaterEqual(top_left.x(), dlg_rect.left())
            self.assertGreaterEqual(top_left.y(), dlg_rect.top())
            self.assertLessEqual(top_left.x() + widget.width(), dlg_rect.right() + 1, msg=f"{widget.objectName()} 右侧溢出")
            self.assertLessEqual(top_left.y() + widget.height(), dlg_rect.bottom() + 1, msg=f"{widget.objectName()} 底部溢出")

        # 2. 双字体与色板严格锁死校验（标题/副题 XuandongKaishu，正文 LXGW WenKai Lite + #1E6B58 + 1.65）
        self.assertTrue(
            any("XuandongKaishu" in f for f in dlg.canvas.title_label.font().families()),
            msg=f"标题未使用玄冬楷书: {dlg.canvas.title_label.font().families()}",
        )
        self.assertTrue(
            any("XuandongKaishu" in f for f in dlg.canvas.period_label.font().families()),
            msg=f"副题未使用玄冬楷书: {dlg.canvas.period_label.font().families()}",
        )
        self.assertTrue(
            any("LXGW WenKai" in f for f in dlg.canvas.body_view.font().families()),
            msg=f"正文未使用霞鹜文楷: {dlg.canvas.body_view.font().families()}",
        )
        body_html = dlg.canvas.body_view.toHtml()
        self.assertIn("LXGW WenKai", body_html)
        self.assertIn("#1e6b58", body_html.lower())
        self.assertIn("1.65", dlg.canvas._format_body_html(dlg.current_record.body))

        # 3. 宣纸底色 + 右下角朱红邮戳 (#B84A39) 像素渲染验证
        canvas_img = dlg.canvas.grab().toImage()
        stamp_rect = dlg.canvas.postmark_rect()
        vermilion_pixels = 0
        for y in range(max(0, stamp_rect.top()), min(canvas_img.height(), stamp_rect.bottom())):
            for x in range(max(0, stamp_rect.left()), min(canvas_img.width(), stamp_rect.right())):
                col = canvas_img.pixelColor(x, y)
                if col.red() >= 150 and (col.red() - col.green()) >= 55 and (col.red() - col.blue()) >= 55:
                    vermilion_pixels += 1
        self.assertGreater(
            vermilion_pixels,
            180,
            msg=f"右下角朱红邮戳 ({VERMILION_STAMP_COLOR}) 渲染像素不足: {vermilion_pixels}",
        )
        # 确认无任何字体切换器控件
        self.assertFalse(hasattr(dlg, "font_mode_combo"))

        # 4. install_no_wheel_guard 挂载且未展开下拉框忽略滚轮不误切换
        self.assertIsInstance(getattr(dlg, "_miku_no_wheel_filter", None), NoWheelEventFilter)
        self.assertGreaterEqual(dlg.history_combo.count(), 2)
        before_idx = dlg.history_combo.currentIndex()
        wheel_ev = QWheelEvent(
            QPointF(10.0, 10.0),
            QPointF(10.0, 10.0),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(dlg.history_combo, wheel_ev)
        self.app.processEvents()
        self.assertEqual(dlg.history_combo.currentIndex(), before_idx)

        # 5. 收藏切换写库并置顶星标
        cur_id = dlg.current_record.id
        dlg.star_btn.click()
        self.app.processEvents()
        self.assertTrue(dlg.current_record.starred)
        self.assertIn("已收藏", dlg.star_btn.text())
        self.assertTrue(memory.get_letter("week", "2026-W49")["starred"])
        self.assertTrue(dlg.history_combo.itemText(0).startswith("★ "))

        # 6. 往期信件切换与本月月记切换
        target_hist_idx = next(
            i for i in range(dlg.history_combo.count()) if dlg.history_combo.itemData(i)[2] == old_rec["id"]
        )
        dlg.history_combo.setCurrentIndex(target_hist_idx)
        self.app.processEvents()
        self.assertEqual(dlg.current_record.period_key, "2026-W48")
        self.assertIn("上周的清风", dlg.canvas.body_view.toPlainText())

        dlg.month_btn.click()
        self.app.processEvents()
        self.assertEqual(dlg.current_record.period_kind, "month")
        self.assertEqual(dlg.current_record.period_key, "2026-12")
        self.assertTrue(dlg.month_btn.isChecked())
        self.assertFalse(dlg.week_btn.isChecked())

        # 7. 异步 AI 润色重寄不阻塞 UI，写库且无悬挂线程
        def _fake_ai_urlopen(req, timeout=None):
            return _FakeHTTPResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "Master，见字如晤：十二月的微雪与暖灯都替你收进信纸，愿你的算法实验顺顺利利。\n\n—— 初音未来 敬上♪"
                            }
                        }
                    ]
                }
            )

        with patch("urllib.request.urlopen", side_effect=_fake_ai_urlopen):
            started = dlg.start_ai_polish()
            self.assertTrue(started)
            deadline = time.monotonic() + 4.0
            while dlg._polishing and time.monotonic() < deadline:
                QTest.qWait(15)
                self.app.processEvents()
        self.assertFalse(dlg._polishing)
        self.assertEqual(dlg.current_record.source_mode, "ai")
        self.assertIn("十二月的微雪", dlg.canvas.body_view.toPlainText())
        self.assertTrue(dlg.wait_for_workers(timeout=2.0))
        self.assertEqual(cur_id, memory.get_letter("week", "2026-W49")["id"])

    def test_desktop_shell_menu_entry_open_weekly_letter_and_close_overlays(self):
        args = SimpleNamespace(
            data_dir=self.root / "ctrl_data",
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 3, 20, 0))
        c.tick_timer.stop()
        c.pet.timer.stop()

        def _dispose():
            c.shutdown()
            self.app.removeNativeEventFilter(c.hotkey)
            for widget in (
                c.pet.bubble,
                c.pet,
                c.panel,
                c.menu,
                c.action_picker,
                c.motion_preview,
                c.focus_dialog,
                c.daily_lot_dialog,
                getattr(c, "weekly_letter_dialog", None),
            ):
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()
            c.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(_dispose)

        # 右键菜单 4 分组结构（3 条分隔线）与 <= 405px 高度门禁保持完好，并挂载花间周记入口
        top_actions = c.menu.actions()
        separators = [a for a in top_actions if a.isSeparator()]
        self.assertEqual(len(separators), 3)
        self.assertLessEqual(c.menu.sizeHint().height(), 405)
        self.assertIsNotNone(getattr(c, "weekly_letter_action", None))
        self.assertEqual(c.weekly_letter_action.text(), "花间周记")
        moments_actions = c.moments_menu.actions()
        self.assertIn(c.weekly_letter_action, moments_actions)
        self.assertEqual(moments_actions.index(c.weekly_letter_action), moments_actions.index(c.daily_lot_action) + 1)
        # 既有全部公开 Action 引用零丢失
        for attr in (
            "chat_action", "gift_menu", "daily_lot_action", "weekly_letter_action", "picker_action",
            "mode_menu", "focus_action", "skin_menu", "work_action", "work_mode_action",
            "agenda_action", "settings_action", "window_menu",
            "preview_action", "reset_pet_action", "pause_action", "hide_action", "quit_action",
        ):
            self.assertIsNotNone(getattr(c, attr, None), f"缺少菜单属性: {attr}")

        # 触发右键菜单动作惰性创建并展示 WeeklyLetterDialog
        self.assertIsNone(c.shell.weekly_letter_dialog)
        c.weekly_letter_action.trigger()
        self.app.processEvents()
        dlg = c.shell.weekly_letter_dialog
        self.assertIsInstance(dlg, WeeklyLetterDialog)
        self.assertIs(c.weekly_letter_dialog, dlg)
        self.assertTrue(dlg.isVisible())
        self.assertIn(int(dlg.winId()), c.own_window_handles())

        # close_overlays 统一关闭并清理引用
        c.shell.close_overlays()
        self.app.processEvents()
        self.assertIsNone(c.shell.weekly_letter_dialog)
        self.assertIsNone(c.weekly_letter_dialog)


if __name__ == "__main__":
    unittest.main()

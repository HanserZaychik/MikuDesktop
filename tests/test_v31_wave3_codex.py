"""MikuDesktop v3.1 Wave 3B 单元测试：「花间图鉴 / 时光收集册」3 卷 64 枚、SQLite 幂等回填、实时点亮与宣纸青绿 UI。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_bootstrap
import codex
from codex import (
    ALL_ENTRIES,
    CATALOG_BY_VOLUME,
    CodexEntry,
    CodexService,
    ENCOUNTER_ENTRIES,
    LOT_ENTRIES,
    TERM_ENTRIES,
    VOLUME_ENCOUNTER,
    VOLUME_LOT,
    VOLUME_TERM,
    get_codex_snapshot,
    record_festival_visit,
    record_focus_milestone,
    record_gift_given,
    record_lot_draw,
    record_solar_term_seen,
    sync_codex_backfill,
)
from daily_lot import LOT_POOL
from desktop_memory import DesktopMemory, _SCHEMA_READY, _norm_db_path
from solar_terms import TERM_NAMES

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtWidgets import QApplication

    from codex_ui import CodexDialog, VERMILION_SEAL_COLOR
    from daily_lot_ui import DailyLotDialog
    import main
    import miku_fonts
    import seasonal_term_art
    from settings_widgets import NoWheelEventFilter


class CodexCoreAndBackfillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v31w3b-core-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = DesktopMemory(self.root, "")

    def test_catalog_strict_64_entries_unique_keys_and_zero_pyside6(self):
        # 严格 3 卷 64 枚：24 花笺 + 24 节气 + 16 岁时礼遇（4×4 无孤卡）
        self.assertEqual(len(LOT_ENTRIES), 24)
        self.assertEqual(len(TERM_ENTRIES), 24)
        self.assertEqual(len(ENCOUNTER_ENTRIES), 16)
        self.assertEqual(len(ALL_ENTRIES), 80)
        self.assertEqual(len(CATALOG_BY_VOLUME), 4)

        seen_pairs = set()
        for entry in ALL_ENTRIES:
            self.assertIsInstance(entry, CodexEntry)
            pair = (entry.volume, entry.key)
            self.assertNotIn(pair, seen_pairs, f"重复图鉴键: {pair}")
            seen_pairs.add(pair)
            self.assertTrue(entry.title.strip())
            self.assertTrue(entry.clue.strip())
            self.assertTrue(entry.lore.strip())
            self.assertTrue(entry.accent.startswith("#"))

        # 花笺卷覆盖全部 24 支花笺；节气卷从立春开始覆盖全部 24 节气
        self.assertEqual([e.key for e in LOT_ENTRIES], [lot.id for lot in LOT_POOL])
        self.assertEqual(TERM_ENTRIES[0].key, "lichun")
        self.assertEqual(TERM_ENTRIES[0].title, "立春")
        self.assertEqual(set(e.key for e in TERM_ENTRIES), set(TERM_NAMES.keys()))

        # 岁时礼遇卷精确包含 6 节 + 4 投喂（含睡衣大米饭）+ 4 里程碑 + 2 专注伴读
        expected_encounters = [
            "festival:new_year",
            "festival:lantern_festival",
            "festival:dragon_boat",
            "festival:mid_autumn",
            "festival:halloween",
            "festival:christmas",
            "gift:gift_candy",
            "gift:gift_daifuku",
            "gift:gift_leek",
            "gift:gift_rice",
            "milestone:7",
            "milestone:30",
            "milestone:100",
            "milestone:365",
            "focus:first",
            "focus:10",
        ]
        self.assertEqual([e.key for e in ENCOUNTER_ENTRIES], expected_encounters)

        # 验证 codex.py 纯标准库零 PySide6 依赖
        script = (
            "import sys\n"
            "class BlockQt:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'PySide6' or name.startswith('PySide6.'):\n"
            "            raise ModuleNotFoundError('PySide6 blocked')\n"
            "sys.meta_path.insert(0, BlockQt())\n"
            "import codex\n"
            "assert len(codex.ALL_ENTRIES) == 80\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

        # 校验 app_bootstrap 惰性导出与 main.py <= 1500 行门禁
        self.assertEqual(app_bootstrap.LAZY_EXPORTS.get("CodexDialog"), ("codex_ui", "CodexDialog"))
        self.assertEqual(app_bootstrap.LAZY_EXPORTS.get("sync_codex_backfill"), ("codex", "sync_codex_backfill"))
        main_lines = len((ROOT / "main.py").read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(main_lines, 1500, f"main.py 行数 {main_lines} 超过 1500 行红线")

    def test_legacy_sqlite_auto_upgrade_and_record_codex_unlock_idempotency(self):
        # 构造老库（无 journal_codex / journal_codex_events）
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
                INSERT INTO journal_days(day) VALUES ('2026-10-01');
                """
            )
        # 模拟进程缓存误认为已就绪，验证仍能自动发现缺表并安全升级且保留旧数据
        _SCHEMA_READY.add((_norm_db_path(db_path), "LocalMemoryIndex"))
        # 只读查询老库也不修改既有表
        ro_src = self.memory.codex_backfill_sources()
        self.assertEqual(ro_src["days"], ["2026-10-01"])
        self.assertEqual(ro_src["focus_rows"], [])

        with self.memory.open() as (db, _):
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("journal_codex", tables)
            self.assertIn("journal_codex_events", tables)
            self.assertEqual(db.execute("SELECT day FROM journal_days").fetchone()[0], "2026-10-01")

        # 单事件重复写入 5 次：仅第 1 次返回 True，计数严格为 1
        self.assertTrue(
            self.memory.record_codex_unlock("lot", "spr_cherry", day="2026-04-05", event_key="lot:2026-04-05")
        )
        for _ in range(4):
            self.assertFalse(
                self.memory.record_codex_unlock("lot", "spr_cherry", day="2026-04-05", event_key="lot:2026-04-05")
            )
        # 新事件跨日写入（更早与更晚日期）：精准维护 first_day=min, last_day=max, count+=1
        self.assertTrue(
            self.memory.record_codex_unlock("lot", "spr_cherry", day="2026-03-20", event_key="lot:2026-03-20")
        )
        self.assertTrue(
            self.memory.record_codex_unlock("lot", "spr_cherry", day="2026-04-12", event_key="lot:2026-04-12")
        )
        recs = self.memory.load_codex_records()
        rec = recs[("lot", "spr_cherry")]
        self.assertEqual(rec["first_day"], "2026-03-20")
        self.assertEqual(rec["last_day"], "2026-04-12")
        self.assertEqual(rec["count"], 3)

    def test_sync_codex_backfill_five_runs_100_percent_idempotent(self):
        # 1) daily_lot.json：2 天花笺（其中 2026-11-22 为小雪交节当天，同时回填节气卷）
        (self.root / "daily_lot.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "days": {
                        "2026-11-20": {"lot_id": "win_wintersweet", "flower": "蜡梅", "rank": "上上签", "term": ""},
                        "2026-11-22": {"lot_id": "win_camellia", "flower": "山茶", "rank": "花信吉", "term": "小雪"},
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        # 2) memory_cards：同日 2026-11-20 重复花笺（应与 daily_lot.json 归一为 count=1）+ 另一日 2026-10-15 金桂
        self.memory.remember_lot(
            "2026-11-20",
            "【每日花笺 · 2026-11-20】蜡梅（上上签 · 沉静里的笃行）：寒枝点亮一点鹅黄。",
        )
        self.memory.remember_lot(
            "2026-10-15",
            "【每日花笺 · 2026-10-15】金桂（上上签 · 细碎而丰盈的收获）：风里忽来桂子香。",
        )
        # 3) festival_visits.json：万圣夜 + 圣诞 stocking & thanked 同年去重为 1 次
        (self.root / "festival_visits.json").write_text(
            json.dumps(
                {"halloween": "2026-10-31", "stocking": "2026-12-25", "thanked": "2026-12-25"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        # 4) journal_days 连续 30 天 + companion_state.json
        base_day = date(2026, 10, 1)
        for offset in range(30):
            self.memory.record_activity(base_day + timedelta(days=offset), {})
        (self.root / "companion_state.json").write_text(
            json.dumps(
                {"welcomed": True, "celebrated_milestones": [7], "last_greeting_at": "2026-10-30T09:00:00"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        # 5) journal_focus 累计 10 轮专注
        for idx in range(10):
            self.memory.record_focus(base_day + timedelta(days=idx), 25, f"专注第{idx + 1}轮")

        # 首次回填
        res1 = sync_codex_backfill(self.root, self.memory, now=datetime(2026, 11, 25, 12, 0))
        self.assertGreater(res1["added_total"], 0)
        baseline = self.memory.load_codex_records()

        # 关键断言：精准去重与达成日
        self.assertEqual(baseline[("lot", "win_wintersweet")]["count"], 1)
        self.assertEqual(baseline[("lot", "win_wintersweet")]["first_day"], "2026-11-20")
        self.assertEqual(baseline[("lot", "win_camellia")]["count"], 1)
        self.assertEqual(baseline[("lot", "aut_osmanthus")]["count"], 1)
        self.assertEqual(baseline[("term", "xiaoxue")]["count"], 1)
        self.assertEqual(baseline[("encounter", "festival:halloween")]["count"], 1)
        self.assertEqual(baseline[("encounter", "festival:christmas")]["count"], 1)
        self.assertEqual(baseline[("encounter", "milestone:7")]["first_day"], "2026-10-07")
        self.assertEqual(baseline[("encounter", "milestone:30")]["first_day"], "2026-10-30")
        self.assertNotIn(("encounter", "milestone:100"), baseline)
        self.assertEqual(baseline[("encounter", "focus:first")]["first_day"], "2026-10-01")
        self.assertEqual(baseline[("encounter", "focus:10")]["first_day"], "2026-10-10")

        # 连续再执行 4 次（共 5 次）：0 新增、所有 count 与 first_day/last_day 100% 不变
        for _ in range(4):
            again = sync_codex_backfill(self.root, self.memory, now=datetime(2026, 11, 25, 12, 0))
            self.assertEqual(again["added_total"], 0)
            self.assertEqual(self.memory.load_codex_records(), baseline)

    def test_solar_term_live_window_vs_preview_and_service_api(self):
        svc = CodexService(self.root)
        # 2026-11-22 为小雪交节当天；2026-11-25 为交节后 3 天（7 天窗内）
        # 1) preview=True 绝不点亮
        self.assertFalse(svc.record_solar_term_seen("xiaoxue", now=datetime(2026, 11, 22, 12, 0), preview=True))
        # 2) 非当令节气（如立春）在 11 月绝不点亮
        self.assertFalse(svc.record_solar_term_seen("lichun", now=datetime(2026, 11, 22, 12, 0), preview=False))
        # 3) 真实交节当天点亮，7 天内再次遇到同自然年幂等不翻倍
        self.assertTrue(svc.record_solar_term_seen("xiaoxue", now=datetime(2026, 11, 22, 12, 0), preview=False))
        self.assertFalse(svc.record_solar_term_seen("xiaoxue", now=datetime(2026, 11, 25, 12, 0), preview=False))
        # 4) 翌年再次交节计数 +1
        self.assertTrue(svc.record_solar_term_seen("xiaoxue", now=datetime(2027, 11, 22, 18, 0), preview=False))

        snap = svc.snapshot()
        self.assertEqual(snap["total"], 80)
        self.assertEqual(snap["records"][("term", "xiaoxue")]["count"], 2)
        self.assertEqual(snap["records"][("term", "xiaoxue")]["first_day"], "2026-11-22")
        self.assertEqual(snap["records"][("term", "xiaoxue")]["last_day"], "2027-11-22")

        # 岁时节日 preview=True 绝不点亮
        self.assertFalse(record_festival_visit(self.memory, "mid_autumn", day="2026-09-25", preview=True))
        self.assertTrue(record_festival_visit(self.memory, "mid_autumn", day="2026-09-25", preview=False))
        # 投喂大米饭累计计数
        self.assertTrue(record_gift_given(self.memory, "gift_rice", day="2026-11-22"))
        self.assertTrue(record_gift_given(self.memory, "gift_rice", day="2026-11-22"))
        self.assertEqual(self.memory.load_codex_records()[("encounter", "gift:gift_rice")]["count"], 2)

        # 专注 1 轮与 10 轮
        self.assertEqual(record_focus_milestone(self.memory, day="2026-11-22", rounds=1), 1)
        self.assertIn(("encounter", "focus:first"), self.memory.load_codex_records())
        self.assertNotIn(("encounter", "focus:10"), self.memory.load_codex_records())
        self.assertEqual(record_focus_milestone(self.memory, day="2026-11-25", rounds=10), 1)
        self.assertIn(("encounter", "focus:10"), self.memory.load_codex_records())


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class CodexUiAndIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v31w3b-ui-", dir=Path(__file__).parent)
        )
        self.root = Path(self.temp)
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)

    def _make_controller(self, wall: datetime):
        self._wall = wall
        args = SimpleNamespace(
            data_dir=self.root / "ctrl_data",
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: self._wall)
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
                getattr(c, "codex_dialog", None),
            ):
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()
            c.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(_dispose)
        return c

    def test_term_motifs_match_seasonal_term_art_verbatim(self):
        self.assertEqual(codex.TERM_MOTIFS, seasonal_term_art.TERM_MOTIFS)

    def test_codex_dialog_three_volumes_anti_spoiler_fonts_seal_and_no_overflow(self):
        mem = DesktopMemory(self.root, "")
        cherry = LOT_POOL[0]   # 早樱 · 上上签（已点亮）
        magnolia = LOT_POOL[1] # 白玉兰（未遇，校验防剧透）
        record_lot_draw(mem, cherry, day="2026-04-05")
        record_solar_term_seen(mem, "xiaoxue", now=datetime(2026, 11, 22, 12, 0), preview=False)
        record_gift_given(mem, "gift_rice", day="2026-10-01")
        record_gift_given(mem, "gift_rice", day="2026-11-22")

        # 故意把全局模式切为 system，校验花间图鉴仍严格锁死玄冬楷书 + 霞鹜文楷双字体
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_SYSTEM)
        self.addCleanup(lambda: miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING))

        dlg = CodexDialog(self.root, memory=mem, local_now=lambda: datetime(2026, 11, 22, 15, 0))
        self.addCleanup(dlg.close)
        dlg.present()
        self.app.processEvents()

        # 尺寸 540x620 且零水平溢出
        self.assertEqual((dlg.width(), dlg.height()), (540, 620))
        self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)
        self.assertEqual(dlg.progress_seal.text(), "已遇 3 / 80")
        self.assertIsInstance(getattr(dlg, "_miku_no_wheel_filter", None), NoWheelEventFilter)

        # 双字体与黛竹青色板锁死校验
        self.assertTrue(any("XuandongKaishu" in f for f in dlg.title_label.font().families()))
        self.assertTrue(any("XuandongKaishu" in f for f in dlg.detail_panel.title_label.font().families()))
        self.assertTrue(any("LXGW WenKai" in f for f in dlg.detail_panel.body_view.font().families()))

        # 默认卷一花笺卷（24 枚）并优先选中已点亮的早樱
        self.assertEqual(dlg.current_volume, VOLUME_LOT)
        self.assertEqual(len(dlg.tiles), 24)
        self.assertEqual(dlg.detail_panel.title_label.text(), cherry.flower)
        unlocked_html = dlg.detail_panel.body_view.toHtml()
        self.assertIn("LXGW WenKai", unlocked_html)
        self.assertIn("#1e6b58", unlocked_html.lower())
        self.assertIn(cherry.poem, dlg.detail_panel.body_view.toPlainText())

        # 选中未遇的白玉兰：绝不剧透花名与签文，卡片与详情仅显示素笺与温和线索
        dlg.select_entry(magnolia.id)
        self.app.processEvents()
        self.assertEqual(dlg.detail_panel.title_label.text(), "？？花笺")
        sealed_text = dlg.detail_panel.body_view.toPlainText()
        self.assertIn("相遇线索", sealed_text)
        self.assertNotIn(magnolia.flower, sealed_text)
        self.assertNotIn(magnolia.poem, sealed_text)
        self.assertNotIn(magnolia.poem, dlg.detail_panel.body_view.toHtml())

        # 切卷二节气卷（24 枚）与卷三岁时礼遇（16 枚 4×4 无孤卡）
        dlg.switch_volume(VOLUME_TERM)
        self.app.processEvents()
        self.assertEqual(len(dlg.tiles), 24)
        self.assertEqual(dlg.detail_panel.title_label.text(), "小雪")
        self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)

        dlg.switch_volume(VOLUME_ENCOUNTER)
        self.app.processEvents()
        self.assertEqual(len(dlg.tiles), 16)
        self.assertEqual(dlg.detail_panel.title_label.text(), "热乎大米饭")
        # 5 字长条目跨日累计时，右侧 meta_label 绝不被挤裁且保留完整悬浮提示
        meta_lbl = dlg.detail_panel.meta_label
        self.assertIn("2026-10-01", meta_lbl.text())
        self.assertIn("×2", meta_lbl.text())
        self.assertGreaterEqual(meta_lbl.width(), meta_lbl.sizeHint().width())
        self.assertLessEqual(meta_lbl.geometry().right(), dlg.detail_panel.width() - 10)
        # 核对 4×4 网格位置无孤卡且 16 张卡片两两零重叠
        positions = {
            (dlg.grid_layout.getItemPosition(i)[0], dlg.grid_layout.getItemPosition(i)[1])
            for i in range(dlg.grid_layout.count())
        }
        self.assertEqual(len(positions), 16)
        self.assertEqual({r for r, _ in positions}, {0, 1, 2, 3})
        self.assertEqual({col for _, col in positions}, {0, 1, 2, 3})
        rects = [t.geometry() for t in dlg.tiles]
        for i in range(len(rects)):
            self.assertEqual(rects[i].height(), 118)
            for j in range(i + 1, len(rects)):
                self.assertFalse(
                    rects[i].intersects(rects[j]),
                    msg=f"岁时礼遇卷卡片 {i} 与 {j} 发生几何重叠: {rects[i]} vs {rects[j]}",
                )
        self.assertGreater(dlg.scroll_area.verticalScrollBar().maximum(), 0)

        # 缩至最小尺寸 500×560 仍严格零水平滚动溢出，且顶部朱红印章像素真实渲染
        dlg.resize(500, 560)
        self.app.processEvents()
        self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)
        seal_img = dlg.progress_seal.grab().toImage()
        vermilion_px = sum(
            1
            for y in range(seal_img.height())
            for x in range(seal_img.width())
            if (col := seal_img.pixelColor(x, y)).red() >= 150
            and col.red() - col.green() >= 55
            and col.red() - col.blue() >= 55
        )
        self.assertGreater(vermilion_px, 80, f"顶部朱红收藏印章 ({VERMILION_SEAL_COLOR}) 渲染像素不足: {vermilion_px}")
        self.assertFalse(dlg.grab().isNull())

    def test_realtime_hooks_entries_menu_gate_and_preview_never_unlocks(self):
        # 设在小雪交节当天（2026-11-22 UTC+8）
        c = self._make_controller(datetime(2026, 11, 22, 12, 0, tzinfo=timezone(timedelta(hours=8))))
        c.pet.show()
        self.app.processEvents()

        # 1) 右键一级菜单收拢为 10 项 + 3 分隔线 + <= 405px；花间图鉴归入「花间时光」子菜单，不再与诊断包混置
        top_actions = c.menu.actions()
        separators = [a for a in top_actions if a.isSeparator()]
        non_sep = [a for a in top_actions if not a.isSeparator()]
        self.assertEqual(len(separators), 3)
        self.assertEqual(len(non_sep), 10)
        self.assertLessEqual(c.menu.sizeHint().height(), 405)
        self.assertIn(c.codex_action, c.moments_menu.actions())
        self.assertNotIn(c.codex_action, c.window_menu.actions())
        self.assertEqual(c.codex_action.text(), "花间图鉴")

        # 2) 设置页手动预览节气（如立春）与节日（如端午）绝不点亮图鉴！
        p = c.panel
        idx_lichun = p.weather_choice.findData("lichun")
        p.weather_choice.setCurrentIndex(idx_lichun)
        p.weather_preview.click()
        if p.season_demo is not None:
            p.season_demo.timer.stop()
            p.season_demo.hide()
        idx_db = p.festival_choice.findData("dragon_boat")
        p.festival_choice.setCurrentIndex(idx_db)
        p.festival_preview.click()
        if p.season_demo is not None:
            p.season_demo.timer.stop()
            p.season_demo.hide()
        # 显式校验 preview=True 拦截
        self.assertFalse(c.shell.record_solar_term_if_live("lichun", preview=True, sync=True))
        self.assertFalse(c.shell.record_codex_festival("dragon_boat", preview=True, sync=True))

        # 3) 真实小雪节气在屏展示 -> 点亮 xiaoxue（而 lichun / dragon_boat 绝对未点亮！）
        c.tick()
        self.app.processEvents()

        # 4) 抽花笺实时点亮 + 花笺弹窗「花间图鉴」按钮信号联动
        c.open_daily_lot()
        lot_dlg = c.daily_lot_dialog
        self.assertIsInstance(lot_dlg, DailyLotDialog)
        self.assertEqual(lot_dlg.codex_button.text(), "花间图鉴")
        lot_dlg.finish_draw()
        drawn_lot_id = lot_dlg.current_record["lot"].id

        # 5) 常规投喂（草莓糖 + 睡衣大米饭 gift_rice）实时点亮
        c.pet.comfort.kind = None
        self.assertTrue(c.shell.give_ordinary_gift("gift_candy"))
        # 模拟睡衣皮肤投喂热乎大米饭
        with patch.object(c.pet, "receive_comfort", return_value=True):
            self.assertTrue(c.shell.give_ordinary_gift("gift_rice"))

        # 6) 专注完成 1 轮点亮 focus:first，满 10 轮点亮 focus:10
        c.record_focus_completion(25, "专注首轮")
        for i in range(9):
            c.record_focus_completion(25, f"专注第{i + 2}轮")

        # 7) 真实中秋送月饼实时点亮 festival:mid_autumn（不影响 festival_visits.json）
        self._wall = datetime(2026, 9, 25, 13, 0, tzinfo=timezone(timedelta(hours=8)))
        c.sync_festival(self._wall)
        c.pet.comfort.kind = None
        with patch.object(c.pet, "receive_comfort", return_value=True):
            self.assertTrue(c.festival_play.activate(self._wall.date(), "mid_autumn"))

        # 等待单线程 journal_tracker 全部异步写盘任务刷完
        c.journal_tracker.stop()
        mem = DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))
        recs = mem.load_codex_records()
        self.assertIn(("term", "xiaoxue"), recs)
        self.assertNotIn(("term", "lichun"), recs)
        self.assertNotIn(("encounter", "festival:dragon_boat"), recs)
        self.assertIn(("lot", drawn_lot_id), recs)
        self.assertIn(("encounter", "gift:gift_candy"), recs)
        self.assertIn(("encounter", "gift:gift_rice"), recs)
        self.assertIn(("encounter", "focus:first"), recs)
        self.assertIn(("encounter", "focus:10"), recs)
        self.assertIn(("encounter", "festival:mid_autumn"), recs)

        # 8) 三路入口打开 CodexDialog + 450px 记忆手账封面右上角不拥挤
        p.tabs.setCurrentIndex(2)
        p.resize(450, 580)
        p.show()
        self.app.processEvents()
        journal = p.journal
        self.assertEqual(journal.codex_button.text(), "花间图鉴")
        self.assertEqual(journal.weekly_letter_button.text(), "花间周记")
        # 两按钮在封面内水平无重叠、无右溢出
        self.assertLess(
            journal.codex_button.geometry().right(),
            journal.weekly_letter_button.geometry().left(),
        )
        self.assertLessEqual(
            journal.weekly_letter_button.mapTo(p, QPoint(journal.weekly_letter_button.width(), 0)).x(),
            p.width(),
        )

        # 入口 1：手账按钮触发信号并打开 CodexDialog
        sig_hits = []
        journal.codex_requested.connect(lambda: sig_hits.append(True))
        journal.codex_button.click()
        self.app.processEvents()
        self.assertEqual(sig_hits, [True])
        dlg = c.shell.codex_dialog
        self.assertIsInstance(dlg, CodexDialog)
        self.assertIs(c.codex_dialog, dlg)
        self.assertTrue(dlg.isVisible())
        self.assertIn(int(dlg.winId()), c.own_window_handles())

        # 入口 2：每日花笺「花间图鉴」按钮切回花笺卷
        dlg.switch_volume(VOLUME_ENCOUNTER)
        lot_dlg.codex_button.click()
        self.app.processEvents()
        self.assertEqual(dlg.current_volume, VOLUME_LOT)

        # 入口 3：右键二级子菜单「花间图鉴…」可唤醒置顶；close_overlays 干净清理
        dlg.hide()
        c.codex_action.trigger()
        self.app.processEvents()
        self.assertTrue(dlg.isVisible())
        c.shell.close_overlays()
        self.app.processEvents()
        self.assertIsNone(c.shell.codex_dialog)
        self.assertIsNone(c.codex_dialog)


if __name__ == "__main__":
    unittest.main()

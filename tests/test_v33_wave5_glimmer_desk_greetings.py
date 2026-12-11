"""MikuDesktop v3.3 Wave 5 (W5-A) 单元测试：
1. 花间图鉴第四卷「日常微光卷」16 枚（全册 80 枚）、0 PySide6、幂等回填与 500×560 / 540×620 四卷胶囊零截断；
2. 专注书桌 4 阶段无焦虑轻养成摆件（0 重叠安全坐标、逐档像素变化、缓存命中、零破坏既有采样点与渲染透传）；
3. 周频 AI 脱敏动态问候池（0 PySide6、严格脱敏、门控零网络请求、24h 冷却、原子落盘、50/50 混合去重与 followup_line 消费口）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import urllib.error
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import behavior
import codex
from codex import (
    ALL_ENTRIES,
    CATALOG_BY_VOLUME,
    GLIMMER_ENTRIES,
    VOLUME_ENCOUNTER,
    VOLUME_GLIMMER,
    VOLUME_LOT,
    VOLUME_TAB_LABELS,
    VOLUME_TERM,
    VOLUME_TITLES,
    VOLUMES,
    backfill_from_local_data,
    desk_tier_for_focus_minutes,
    record_glimmer_night_watch,
    record_glimmer_unlock,
)
import companion
from desktop_memory import DesktopMemory
from miku_core import dynamic_greetings as dg

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QFontMetrics, QImage
    from PySide6.QtWidgets import QApplication

    from activity_art import ActivityRenderer
    from codex_ui import CodexDialog
    from focus_performance import FIRST_TURN, FocusPerformance
    from miku_render import focus_desk_props
    import miku_fonts
    from pet_skin_pipeline import PetSkinPipeline
    from rig import PuppetRenderer


EXPECTED_GLIMMER_TITLES = [
    ("glimmer_streak_3", "三日初暖"),
    ("glimmer_streak_7", "七日成诗"),
    ("glimmer_days_21", "月满长伴"),
    ("glimmer_music_10", "十曲知音"),
    ("glimmer_music_50", "五十余韵"),
    ("glimmer_music_100", "百曲长歌"),
    ("glimmer_cover_1", "初试新声"),
    ("glimmer_cover_5", "五音相和"),
    ("glimmer_cover_10", "十曲安可"),
    ("glimmer_focus_5h", "盏茶静心"),
    ("glimmer_focus_15h", "笔底生花"),
    ("glimmer_focus_30h", "青翠常在"),
    ("glimmer_focus_night", "深夜孤灯"),
    ("glimmer_todo_10", "十件小事"),
    ("glimmer_letter_first", "青鸟来信"),
    ("glimmer_lot_best", "上上吉光"),
]


class _FakeHTTPResponse:
    def __init__(self, body: bytes, *, headers: dict | None = None):
        self._buf = io.BytesIO(body)
        self.headers = headers or {}
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self.closed = True


class GlimmerCodexCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v33w5-glimmer-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = DesktopMemory(self.root, "")

    def test_four_volumes_80_entries_labels_desk_tiers_and_zero_pyside6(self):
        self.assertEqual(VOLUMES, (VOLUME_LOT, VOLUME_TERM, VOLUME_ENCOUNTER, VOLUME_GLIMMER))
        self.assertEqual(VOLUME_TITLES[VOLUME_GLIMMER], "日常微光卷")
        self.assertEqual(
            VOLUME_TAB_LABELS,
            {
                VOLUME_LOT: "花笺",
                VOLUME_TERM: "节气",
                VOLUME_ENCOUNTER: "礼遇",
                VOLUME_GLIMMER: "微光",
            },
        )
        self.assertEqual(len(CATALOG_BY_VOLUME), 4)
        self.assertEqual(len(GLIMMER_ENTRIES), 16)
        self.assertEqual(len(ALL_ENTRIES), 80)
        self.assertEqual([(e.key, e.title) for e in GLIMMER_ENTRIES], EXPECTED_GLIMMER_TITLES)

        # 专注时长 -> 书桌档位映射严格边界
        cases = [
            (-5, 0),
            (None, 0),
            (0, 0),
            (299, 0),
            (300, 1),
            (899, 1),
            (900, 2),
            (1799, 2),
            (1800, 3),
            (3599, 3),
            (3600, 4),
            (9999, 4),
        ]
        for mins, expected_tier in cases:
            with self.subTest(mins=mins):
                self.assertEqual(desk_tier_for_focus_minutes(mins), expected_tier)

        # codex.py 严格 0 PySide6
        script = (
            "import sys\n"
            "class BlockQt:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'PySide6' or name.startswith('PySide6.'):\n"
            "            raise ModuleNotFoundError('PySide6 blocked')\n"
            "sys.meta_path.insert(0, BlockQt())\n"
            "import codex\n"
            "assert len(codex.ALL_ENTRIES) == 80\n"
            "assert codex.desk_tier_for_focus_minutes(1800) == 3\n"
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

    def test_backfill_all_16_glimmers_idempotent_and_preserves_unlocked_at(self):
        # 1) 写入 21 天活跃日（前 7 天连续 + 后续间断满 21 天，验证无断签惩罚）
        start = date(2026, 9, 1)
        active_days = [start + timedelta(days=i) for i in range(7)] + [
            start + timedelta(days=10 + i * 2) for i in range(14)
        ]
        self.assertEqual(len(active_days), 21)
        songs_batch = {f"初音曲目_{i:03d}": 180.0 for i in range(100)}
        for idx, d in enumerate(active_days):
            self.memory.record_activity(d, songs_batch if idx == 0 else {})

        # 2) 写入 30 小时（1800 分钟）专注记录
        for idx in range(30):
            self.memory.record_focus(start + timedelta(days=idx % 20), 60, f"专注第{idx + 1}小时")

        # 3) 写入 10 项已完成待办（其中 1 项在 23:45 完成触发深夜孤灯）
        with self.memory.open() as (db, _):
            for idx in range(10):
                comp = "2026-09-12T23:45:00" if idx == 9 else f"2026-09-{idx + 1:02d}T15:00:00"
                db.execute(
                    "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, 1, ?)",
                    (f"2026-09-{idx + 1:02d}", f"小目标 {idx + 1}", comp),
                )

        # 4) 写入 1 封花间周记
        self.memory.save_letter(
            "week",
            "2026-W37",
            "花间周记 · 第37周",
            "Master，见字如晤：秋风正好，本周一同认真度过啦。\n\n—— 初音未来 敬上♪",
            now=datetime(2026, 9, 13, 20, 0, 0),
        )

        # 5) 写入 10 首本地翻唱 data/sing_covers/covers.json
        covers_dir = self.root / "sing_covers"
        covers_dir.mkdir(parents=True, exist_ok=True)
        (covers_dir / "covers.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "tracks": [
                        {
                            "id": f"cover_{i:02d}",
                            "title": f"翻唱第{i + 1}首",
                            "created_at": f"2026-09-{i + 1:02d}T18:00:00",
                        }
                        for i in range(10)
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 6) 写入含上上签的 data/daily_lot.json
        (self.root / "daily_lot.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "days": {
                        "2026-09-05": {
                            "lot_id": "aut_osmanthus",
                            "flower": "金桂",
                            "rank": "上上签",
                            "term": "",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        t1 = datetime(2026, 10, 10, 12, 0, 0)
        res1 = backfill_from_local_data(self.root, self.memory, now=t1)
        self.assertEqual(res1["added_by_volume"][VOLUME_GLIMMER], 16)
        recs1 = self.memory.load_codex_records()
        for key, _ in EXPECTED_GLIMMER_TITLES:
            self.assertIn((VOLUME_GLIMMER, key), recs1, f"缺失微光成就: {key}")
            self.assertEqual(recs1[(VOLUME_GLIMMER, key)]["meta"].get("unlocked_at"), t1.isoformat(timespec="seconds"))

        # 隔天多次重复回填：0 新增，且已解锁条目的 first_day 与 unlocked_at 100% 不被覆写
        for offset_days in (1, 5, 12):
            t_later = t1 + timedelta(days=offset_days)
            again = backfill_from_local_data(self.root, self.memory, now=t_later)
            self.assertEqual(again["added_total"], 0)
            recs_later = self.memory.load_codex_records()
            self.assertEqual(recs_later, recs1)
            self.assertEqual(
                recs_later[(VOLUME_GLIMMER, "glimmer_lot_best")]["meta"].get("unlocked_at"),
                t1.isoformat(timespec="seconds"),
            )

    def test_backfill_gracefully_reads_extended_sources_dict(self):
        # 模拟 W5-B 扩展后的 codex_backfill_sources() 直接提供 songs/todos/letters
        fake_sources = {
            "days": ["2026-11-01", "2026-11-02", "2026-11-03"],
            "focus_rows": [{"id": 1, "day": "2026-11-02", "minutes": 300, "label": "深夜伴读"}],
            "cards": [],
            "songs": [{"title": f"Song-{i}", "seconds": 60.0} for i in range(10)],
            "todos": [
                {"id": i, "day": "2026-11-02", "text": f"t{i}", "done": True, "completed_at": "2026-11-02T10:00:00"}
                for i in range(10)
            ],
            "letters": [{"id": 1, "period_kind": "week", "period_key": "2026-W44", "created_at": "2026-11-02T20:00:00"}],
        }
        with patch.object(self.memory, "codex_backfill_sources", return_value=fake_sources):
            res = backfill_from_local_data(self.root, self.memory, now=datetime(2026, 11, 3, 10, 0, 0))
        self.assertGreaterEqual(res["added_by_volume"][VOLUME_GLIMMER], 6)
        recs = self.memory.load_codex_records()
        for key in (
            "glimmer_streak_3",
            "glimmer_music_10",
            "glimmer_focus_5h",
            "glimmer_focus_night",
            "glimmer_todo_10",
            "glimmer_letter_first",
        ):
            self.assertIn((VOLUME_GLIMMER, key), recs)
        # 未达标项不应误解锁
        self.assertNotIn((VOLUME_GLIMMER, "glimmer_streak_7"), recs)
        self.assertNotIn((VOLUME_GLIMMER, "glimmer_focus_15h"), recs)

        # 实时深夜守夜边界（23:00-04:59 点亮，14:00 绝不点亮）
        mem2 = DesktopMemory(self.root / "night_test", "")
        self.assertFalse(record_glimmer_night_watch(mem2, now=datetime(2026, 11, 3, 14, 0, 0)))
        self.assertTrue(record_glimmer_night_watch(mem2, now=datetime(2026, 11, 4, 1, 30, 0)))
        self.assertFalse(record_glimmer_unlock(mem2, "glimmer_focus_night", now=datetime(2026, 11, 5, 2, 0, 0)))


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class GlimmerUiAndFocusDeskPropsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.study = FocusPerformance(cls.assets, cls.puppet)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v33w5-ui-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        miku_fonts.set_current_font_mode(miku_fonts.FONT_MODE_HANDWRITING)
        focus_desk_props.clear_cache()

    def test_codex_dialog_four_tabs_no_truncation_no_overflow_and_glimmer_grid(self):
        mem = DesktopMemory(self.root, "")
        record_glimmer_unlock(mem, "glimmer_focus_5h", day="2026-11-10", now=datetime(2026, 11, 10, 12, 0))
        record_glimmer_unlock(mem, "glimmer_lot_best", day="2026-11-11", now=datetime(2026, 11, 11, 12, 0))

        dlg = CodexDialog(self.root, memory=mem, auto_backfill=False, local_now=lambda: datetime(2026, 11, 12, 12, 0))
        self.addCleanup(dlg.close)
        dlg.present()
        self.app.processEvents()

        self.assertEqual(dlg.progress_seal.text(), "已遇 2 / 80")

        # 依次验证默认 540×620 与最小 500×560 两个窗口尺寸下，4 枚短标胶囊单行零截断、零重叠、零溢出
        expected_prefixes = {
            VOLUME_LOT: "花笺 (",
            VOLUME_TERM: "节气 (",
            VOLUME_ENCOUNTER: "礼遇 (",
            VOLUME_GLIMMER: "微光 (",
        }
        for width, height in ((540, 620), (500, 560)):
            with self.subTest(size=(width, height)):
                dlg.resize(width, height)
                self.app.processEvents()
                self.assertEqual(dlg.scroll_area.horizontalScrollBar().maximum(), 0)
                btns = [dlg.volume_buttons[v] for v in VOLUMES]
                prev_right = -1
                y_centers = set()
                for vol, btn in zip(VOLUMES, btns):
                    txt = btn.text()
                    self.assertTrue(txt.startswith(expected_prefixes[vol]), f"按钮文案不符: {txt}")
                    fm = QFontMetrics(btn.font())
                    text_w = fm.horizontalAdvance(txt)
                    # 按钮实际宽度必须容纳完整文字 + 左右 padding（>= text_w + 12px）
                    self.assertGreaterEqual(
                        btn.width(),
                        text_w + 12,
                        f"{width}x{height} 下按钮 {txt!r} 宽度 {btn.width()} 不足文本宽 {text_w}",
                    )
                    geo = btn.geometry()
                    self.assertGreater(geo.left(), prev_right, f"书签按钮水平发生重叠: {vol}")
                    self.assertLessEqual(geo.right(), dlg.width() - 10, f"书签按钮右溢出: {vol}")
                    prev_right = geo.right()
                    y_centers.add(geo.center().y())
                # 4 枚严格共处同一水平行
                self.assertEqual(len(y_centers), 1)

        # 切入第四卷日常微光卷：16 枚 4×4 无孤卡、零重叠、点亮与剪影态真实可绘
        dlg.switch_volume(VOLUME_GLIMMER)
        self.app.processEvents()
        self.assertEqual(len(dlg.tiles), 16)
        self.assertEqual(dlg.detail_panel.title_label.text(), "盏茶静心")
        positions = {
            (dlg.grid_layout.getItemPosition(i)[0], dlg.grid_layout.getItemPosition(i)[1])
            for i in range(dlg.grid_layout.count())
        }
        self.assertEqual(len(positions), 16)
        self.assertEqual({r for r, _ in positions}, {0, 1, 2, 3})
        self.assertEqual({col for _, col in positions}, {0, 1, 2, 3})
        rects = [t.geometry() for t in dlg.tiles]
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                self.assertFalse(rects[i].intersects(rects[j]))
        # 抓取已点亮与未遇微光卡片，确认均有真实矢量绘制且视觉差异明显
        unlocked_tile = next(t for t in dlg.tiles if t.entry.key == "glimmer_focus_5h")
        sealed_tile = next(t for t in dlg.tiles if t.entry.key == "glimmer_streak_3")
        img_on = unlocked_tile.grab().toImage()
        img_off = sealed_tile.grab().toImage()
        self.assertFalse(img_on.isNull())
        self.assertFalse(img_off.isNull())
        self.assertNotEqual(img_on, img_off)

    def test_focus_desk_props_zero_overlap_tiered_pixels_cache_and_preserve_legacy_samples(self):
        # 1) 校验 4 个摆件安全坐标两两零重叠
        prop_rects = [focus_desk_props.PROP_RECTS[i] for i in (1, 2, 3, 4)]
        for i in range(len(prop_rects)):
            for j in range(i + 1, len(prop_rects)):
                self.assertFalse(prop_rects[i].intersects(prop_rects[j]))

        # 2) desk_tier=0 与默认旧渲染 100% 像素一致
        base_default = self.study.render(512, 1.0)
        tier0 = self.study.render(512, 1.0, desk_tier=0)
        self.assertEqual(base_default, tier0)

        # 3) tier 0 -> 1 -> 2 -> 3 -> 4 逐档新增像素变化，且未解锁区域 100% 不受影响
        frames = [tier0] + [self.study.render(512, 1.0, desk_tier=t) for t in (1, 2, 3, 4)]
        for tier in (1, 2, 3, 4):
            r = focus_desk_props.PROP_RECTS[tier]
            # FocusPerformance 画布带 translate(0, 5)
            qrect = QRect(int(r.left()), int(r.top()) + 5, int(r.width()), int(r.height()))
            prev_crop = frames[tier - 1].copy(qrect)
            curr_crop = frames[tier].copy(qrect)
            self.assertNotEqual(prev_crop, curr_crop, f"tier={tier} 对应安全区像素未发生变化")
            # 更高档的未解锁区域必须仍与 tier0 完全一致
            for higher in range(tier + 1, 5):
                hr = focus_desk_props.PROP_RECTS[higher]
                hq = QRect(int(hr.left()), int(hr.top()) + 5, int(hr.width()), int(hr.height()))
                self.assertEqual(
                    frames[tier].copy(hq),
                    tier0.copy(hq),
                    f"tier={tier} 越界污染了更高档区域 {higher}",
                )

        # 4) 验证缓存命中（同 scale_bucket + desk_tier 复用透明层）
        before_hits = focus_desk_props.cache_info()["hits"]
        _ = self.study.render(512, 1.2, desk_tier=4)
        after_hits = focus_desk_props.cache_info()["hits"]
        self.assertGreater(after_hits, before_hits)

        # 5) 量化缓存键必须纳入 desk_tier：切档立即重绘，不误复用旧档位缓存帧
        q_t1 = self.study.render(512, 1.0, quant_px=0.45, desk_tier=1)
        q_t2 = self.study.render(512, 1.0, quant_px=0.45, desk_tier=2)
        self.assertNotEqual(q_t1, q_t2)

        # 6) 即使在 tier=4 下，test_focus_performance.py 全部核心采样点与翻页框 100% 零破坏
        day4 = frames[4]
        night4 = self.study.render(512, 1.0, lamp_on=True, desk_tier=4)
        for frame in (day4, night4):
            for x in (0, frame.width() - 1):
                for y in (0, frame.height() - 1):
                    self.assertEqual(frame.pixelColor(x, y).alpha(), 0)
        self.assertEqual(day4.pixelColor(30, 322).alpha(), 0)
        self.assertGreater(night4.pixelColor(30, 322).alpha(), 10)
        self.assertEqual(day4.pixelColor(84, 365), tier0.pixelColor(84, 365))
        self.assertNotEqual(day4.pixelColor(84, 365), night4.pixelColor(84, 365))
        # 翻页框保持 100% 无遮挡
        still0 = self.study.render(512, FIRST_TURN, desk_tier=0)
        still4 = self.study.render(512, FIRST_TURN, desk_tier=4)
        for region in (QRect(252, 338, 74, 31), QRect(337, 330, 27, 18)):
            self.assertEqual(still0.copy(region), still4.copy(region))
        # 夜晚开台灯时摆件吃满暖光氛围（tier=4 夜晚与白天茶盏区域色彩有明显暖色变化）
        tea_rect = QRect(62, 368 + 5, 28, 22)
        self.assertNotEqual(day4.copy(tea_rect), night4.copy(tea_rect))

    def test_activity_renderer_and_skin_pipeline_pass_desk_tier_without_sqlite(self):
        art = ActivityRenderer(self.assets, puppet=self.puppet)
        f0 = art.render("focus", 256, 1.0, 1.0, desk_tier=0)
        f3 = art.render("focus", 256, 1.0, 1.0, desk_tier=3)
        self.assertNotEqual(f0, f3)

        captured: list[dict] = []

        class _SpyStage:
            def render(self, size, elapsed, **kwargs):
                captured.append(dict(kwargs))
                return QImage(16, 16, QImage.Format_ARGB32_Premultiplied)

        class _LegacyStage:
            def render(self, size, elapsed, dpr=1.0, lamp_on=False, on_break=False, speaking=False):
                captured.append({"legacy": True, "lamp_on": lamp_on})
                return QImage(16, 16, QImage.Format_ARGB32_Premultiplied)

        fake_controller = SimpleNamespace(
            transition_kind="",
            active_mode="focus",
            activity_elapsed=lambda _now: 1.0,
            local_now=lambda: SimpleNamespace(hour=14),
            pomodoro=SimpleNamespace(phase="focus", waiting=False),
            voice_until=0.0,
            store=SimpleNamespace(settings={"focus_typing_companion": False}),
            focus_companion=None,
            focus_desk_tier=0,
        )
        stage_box = [_SpyStage()]
        fake_pet = SimpleNamespace(
            controller=fake_controller,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            width=lambda: 270,
            devicePixelRatioF=lambda: 1.0,
            prepare_activity=lambda: stage_box[0],
            focus_lamp=False,
        )
        pipeline = PetSkinPipeline(fake_pet, assets_dir=self.assets)

        # tier=0 时不添加 desk_tier（与旧测试 spy 签名 100% 兼容）
        pipeline.activity_frame(10.0)
        self.assertNotIn("desk_tier", captured[-1])

        # tier=3 时透传预缓存 focus_desk_tier（绝不触碰 SQLite）
        fake_controller.focus_desk_tier = 3
        with patch("sqlite3.connect", side_effect=AssertionError("渲染帧严禁查询 SQLite")):
            pipeline.activity_frame(10.0)
        self.assertEqual(captured[-1].get("desk_tier"), 3)

        # 旧式无 desk_tier 签名 stage 优雅降级
        stage_box[0] = _LegacyStage()
        pipeline.activity_frame(10.0, quant_px=0.45)
        self.assertTrue(captured[-1].get("legacy"))


class DynamicGreetingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-v33w5-greet-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.valid_settings = {
            "backend": "api",
            "api_base_url": "https://api.example.com/v1",
            "api_key": "sk-test-secret-999999",
            "api_model": "gpt-test",
        }

    def test_zero_pyside6_and_strict_sanitization_no_pii_or_raw_chat(self):
        script = (
            "import sys\n"
            "class BlockQt:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'PySide6' or name.startswith('PySide6.'):\n"
            "            raise ModuleNotFoundError('PySide6 blocked')\n"
            "sys.meta_path.insert(0, BlockQt())\n"
            "from miku_core import dynamic_greetings\n"
            "assert dynamic_greetings.CACHE_VERSION == 1\n"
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

        dirty_texts = [
            "聊天原文请勿泄露 sk-live-secret-abcdefg https://private.corp/doc",
            r"本地路径 C:\Users\Alice\Desktop\secret.docx 邮箱 alice@example.com 手机 13812345678",
            "最近一直在认真推进算法实验和论文写作，节奏很稳。",
        ]
        summary = dg.build_sanitized_greeting_context(
            now=datetime(2026, 12, 8, 10, 0),
            solar_term="大雪",
            focus_minutes=210,
            songs=[("Miku - Tell Your World", 300.0), ("C:\\secret\\private.mp3", 120.0)],
            keywords=["算法实验", "sk-secret12345", "https://bad.url/x"],
            raw_texts=dirty_texts,
        )
        serialized = json.dumps(summary, ensure_ascii=False)
        for forbidden in (
            "sk-live",
            "sk-secret",
            "private.corp",
            "Alice",
            "alice@example.com",
            "13812345678",
            "聊天原文请勿泄露",
            "secret.docx",
            "private.mp3",
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(summary["season"], "冬")
        self.assertEqual(summary["solar_term"], "大雪")
        self.assertIn("沉心耕耘", summary["focus_band"])

    def test_strict_zero_network_gates_and_24h_cooldown(self):
        now = datetime(2026, 12, 8, 12, 0, 0)
        gate_cases = [
            ("offline", self.valid_settings, True),
            ("non_api", {**self.valid_settings, "backend": "local"}, False),
            ("no_key", {**self.valid_settings, "api_key": ""}, False),
            ("dpapi_key", {**self.valid_settings, "api_key": "dpapi:AAAA1111"}, False),
            ("insecure_http", {**self.valid_settings, "api_base_url": "http://remote.example.com/v1"}, False),
            ("disabled", {**self.valid_settings, "dynamic_greetings_enabled": False}, False),
        ]
        for label, cfg, offline_flag in gate_cases:
            with self.subTest(gate=label):
                with patch("miku_core.dynamic_greetings.urllib.request.urlopen") as mock_open:
                    res = dg.refresh_dynamic_greetings(
                        self.root / label,
                        cfg,
                        offline=offline_flag,
                        now=now,
                    )
                self.assertEqual(res, {})
                self.assertEqual(mock_open.call_count, 0)

        # 模拟网络失败 -> 写入 24h 冷却，冷却期内严禁重试，24h 后放行
        fail_dir = self.root / "cooldown_case"
        with patch(
            "miku_core.dynamic_greetings.urllib.request.urlopen",
            side_effect=urllib.error.URLError("network down"),
        ) as mock_fail:
            self.assertEqual(dg.refresh_dynamic_greetings(fail_dir, self.valid_settings, now=now), {})
            self.assertEqual(mock_fail.call_count, 1)

        with patch("miku_core.dynamic_greetings.urllib.request.urlopen") as mock_blocked:
            self.assertEqual(
                dg.refresh_dynamic_greetings(fail_dir, self.valid_settings, now=now + timedelta(hours=12)),
                {},
            )
            self.assertEqual(mock_blocked.call_count, 0)

        allowed_after, reason_after = dg.should_refresh_greetings(
            fail_dir,
            self.valid_settings,
            now=now + timedelta(hours=25),
        )
        self.assertTrue(allowed_after, reason_after)

    def test_atomic_cache_validation_week_hit_and_corrupt_fallback(self):
        now = datetime(2026, 12, 8, 12, 0, 0)
        ai_items = {
            "startup": [
                "冬日窗边光线柔柔的，今天也按自己节奏来♪",
                "大雪时节屋里暖暖的，我陪你轻快开局呀♪",
                "**违规Markdown加粗不应该通过**",
                "含换行\n不应该通过",
            ],
            "chat": [
                "刚刚想到一段轻快葱色旋律，哼给你听一小节♪",
                "忙的时候不用回我，我就在屏幕角落安静陪着。",
                "太短了",
            ],
            "return": [
                "回来啦 Master，桌角的小位置一直替你留着呢♪",
                "脚步声回来了呀，先松一口气再慢慢继续吧♪",
            ],
            "break": [
                "先停半拍喝口温水吧，窗外天色也值得看两秒♪",
                "伸个大大的懒腰放松肩膀，我陪你歇一小会儿♪",
            ],
        }
        api_reply = json.dumps(
            {"choices": [{"message": {"content": json.dumps(ai_items, ensure_ascii=False)}}]},
            ensure_ascii=False,
        ).encode("utf-8")

        captured_reqs = []

        def _fake_open(req, timeout=None):
            captured_reqs.append((req.full_url, req.data.decode("utf-8")))
            return _FakeHTTPResponse(api_reply)

        with patch("miku_core.dynamic_greetings.urllib.request.urlopen", side_effect=_fake_open):
            loaded = dg.refresh_dynamic_greetings(
                self.root,
                self.valid_settings,
                now=now,
                solar_term="大雪",
                focus_minutes=120,
                raw_texts=["敏感聊天原文 sk-leak-999999 C:\\Users\\Bob\\note.txt"],
            )

        self.assertEqual(len(captured_reqs), 1)
        sent_body = captured_reqs[0][1]
        self.assertNotIn("sk-leak-999999", sent_body)
        self.assertNotIn("Bob", sent_body)
        self.assertNotIn("敏感聊天原文", sent_body)

        total = sum(len(v) for v in loaded.values())
        self.assertGreaterEqual(total, 8)
        self.assertLessEqual(total, 12)
        for lines in loaded.values():
            for line in lines:
                self.assertNotIn("\n", line)
                self.assertNotIn("**", line)
                self.assertGreaterEqual(len(line), 8)
                self.assertLessEqual(len(line), 32)

        cache_path = dg.cache_file_path(self.root)
        self.assertTrue(cache_path.is_file())
        raw_disk = json.loads(cache_path.read_text(encoding="utf-8"))
        self.assertEqual(raw_disk["version"], 1)
        self.assertEqual(raw_disk["week_key"], "2026-W50")

        # 本周已缓存：再次调用严格零网络请求
        with patch("miku_core.dynamic_greetings.urllib.request.urlopen") as mock_no_call:
            again = dg.refresh_dynamic_greetings(
                self.root,
                self.valid_settings,
                now=now + timedelta(days=2),
            )
        self.assertEqual(mock_no_call.call_count, 0)
        self.assertEqual(again, loaded)

        # 缓存损坏时 100% 静默降级返回空池
        cache_path.write_text("{corrupt json!!!", encoding="utf-8")
        self.assertEqual(dg.load_cached_greetings(self.root, now=now), {})

    def test_companion_and_behavior_blend_50_50_dedup_and_followup_slot(self):
        dyn_pool = {
            "startup": [
                "冬日晨光刚落上窗台，今天也一起慢慢展开吧♪",
                "案头温水正正好，我在这里安静陪你开局呀♪",
            ],
            "chat": [
                "指尖悄悄打着慢拍，愿你此刻心境也松快下来♪",
                "听见窗边风声轻轻掠过，你忙你的不用急着回我。",
            ],
            "return": [
                "欢迎回到桌角呀 Master，位置一直暖暖地留着♪",
            ],
            "break": [
                "抬头看看远处松松肩颈，再喝一口温水润润喉吧♪",
            ],
        }
        # 1) companion.startup_message 50/50 混合与去重
        rng = random.Random(42)
        dyn_hits = 0
        static_hits = 0
        prev_text = ""
        for idx in range(40):
            now = datetime(2026, 12, 8, 9, 0) + timedelta(hours=idx)
            text, _ = companion.startup_message(
                now,
                {"welcomed": True, "last_greeting_text": prev_text},
                established=True,
                rng=rng,
                dynamic_greetings=dyn_pool,
            )
            self.assertNotEqual(text, prev_text)
            if text in dyn_pool["startup"]:
                dyn_hits += 1
            else:
                static_hits += 1
            prev_text = text
        self.assertGreater(dyn_hits, 5)
        self.assertGreater(static_hits, 5)

        # 损坏动态池静默降级静态池
        text_fb, _ = companion.startup_message(
            datetime(2026, 12, 8, 9, 0),
            {"welcomed": True},
            established=True,
            rng=random.Random(7),
            dynamic_greetings={"startup": ["**bad**", "短"]},
        )
        self.assertTrue(text_fb)
        self.assertNotIn("**bad**", text_fb)

        # 2) behavior.compose_proactive_context 混合与去重
        b_rng = random.Random(123)
        b_dyn = 0
        b_static = 0
        recent = []
        for _ in range(40):
            _, line = behavior.compose_proactive_context(
                "chat",
                14,
                rng=b_rng,
                recent_fallbacks=recent[-3:],
                dynamic_greetings=dyn_pool,
            )
            if line in dyn_pool["chat"]:
                b_dyn += 1
            else:
                b_static += 1
            recent.append(line)
        self.assertGreater(b_dyn, 5)
        self.assertGreater(b_static, 5)

        # 3) BehaviorEngine 预留 followup_line 消费口：无事件不吞，触发 return/chat 即单次消费
        eng = behavior.BehaviorEngine(
            {"quiet_hours": None, "interval_min": 18, "interval_max": 18},
            rng=random.Random(7),
            dynamic_greetings=dyn_pool,
        )
        eng.set_followup_line("昨天的答辩顺利结束了吗，Master？辛苦啦，今天好好歇一歇♪")
        # 普通无事件 tick 不应误吞追问
        self.assertIsNone(eng.tick(0, 0, 12))
        self.assertIsNone(eng.tick(1, 200, 12))
        ev = eng.tick(2, 0, 12)
        self.assertIsNotNone(ev)
        self.assertEqual(ev.kind, "return")
        self.assertEqual(ev.fallback, "昨天的答辩顺利结束了吗，Master？辛苦啦，今天好好歇一歇♪")
        # 已消费完毕，槽位清空
        self.assertEqual(eng.consume_followup_line(), "")


if __name__ == "__main__":
    unittest.main()

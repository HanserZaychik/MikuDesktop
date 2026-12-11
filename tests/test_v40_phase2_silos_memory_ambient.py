# -*- coding: utf-8 -*-
"""MikuDesktop v4.0 Phase 2 (P2-C) 单元测试：记忆提取精准降噪、按日听歌与孤岛打通、本地自定义白噪音轨与双巨石拆解。"""
from __future__ import annotations

from array import array
import ast
from contextlib import closing
from datetime import date, datetime
import importlib.util
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenda import Agenda
import ambient_sound
from ambient_sound import AmbientSoundController
import chat_actions
from desktop_memory import DesktopMemory, extract_notes
from miku_audio.custom_ambient import (
    CROSSFADE_MS,
    CUSTOM_SAMPLE_RATE,
    MAX_CUSTOM_AMBIENT_TRACKS,
    MAX_IMPORT_FILE_BYTES,
    CustomAmbientStore,
    apply_equal_power_loop_crossfade,
    validate_import_path,
)
from miku_audio.ima_adpcm import WAVE_FORMAT_IMA_ADPCM, decode_ima_adpcm_wav, parse_ima_adpcm_wav_info
import native
from settings_store import Store
from weekly_letter import build_sanitized_ai_summary, collect_period_digest, render_offline_letter

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from agenda_ui import AGENDA_WINDOW_TITLE, AgendaWindows
    import desktop_shell
    from focus_timer import FocusDialog, Pomodoro
    from focus_todo import FocusTodoStore
    import main
    from miku_ui.focus_ambient_popover import FocusAmbientPopover
    from scene_mode_manager import SceneModeManager


def _write_sine_wav(
    path: Path,
    *,
    sample_rate: int = 44100,
    channels: int = 2,
    duration_sec: float = 1.2,
    freq: float = 220.0,
    amp: int = 12000,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    nframes = max(64, int(round(sample_rate * duration_sec)))
    buf = array("h")
    for i in range(nframes):
        val = int(round(amp * math.sin(math.tau * freq * i / sample_rate)))
        for _ in range(channels):
            buf.append(val)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(buf.tobytes())
    return path


class _MockVoicePlayer:
    def __init__(self, alias_prefix="miku_ambient_"):
        self.alias_prefix = alias_prefix
        self._lock = threading.Lock()
        self.plays: list[tuple[Path, int, bool]] = []
        self.volumes: list[int] = []
        self.stops = 0
        self.closed = False
        self.playing = False

    def play_async(self, path, volume=65, *, repeat=False, on_result=None):
        with self._lock:
            self.plays.append((Path(path), int(volume), bool(repeat)))
            self.playing = True
        if callable(on_result):
            on_result(True, 10.0)
        return True

    def play(self, path, volume=65, *, repeat=False):
        return self.play_async(path, volume, repeat=repeat)

    def set_volume(self, volume):
        with self._lock:
            self.volumes.append(int(volume))

    def stop(self):
        with self._lock:
            self.stops += 1
            self.playing = False

    def close(self):
        with self._lock:
            self.closed = True
            self.playing = False


class MemoryExtractorPrecisionTests(unittest.TestCase):
    """校验重构后的 extract_notes() 精准根治 5 大误存漏网点且正当提取 100% 保留。"""

    def test_blocks_all_five_false_positive_categories(self):
        # 1) 全句扫描玩笑 / 假设 / 反事实 / 反讽（不再受句首 ^ 死锁）
        jokes_and_hypotheticals = (
            "我明天去火星出差哈哈开玩笑的",
            "本来打算去跑步结果睡着了",
            "如果我中彩票就辞职",
            "难道我喜欢加班啊！",
            "我原本计划周末去爬山，结果取消了",
            "我最喜欢熬夜才怪呢",
        )
        for text in jokes_and_hypotheticals:
            with self.subTest(cat="joke_hypothetical", text=text):
                self.assertEqual(list(extract_notes(text)), [], f"应拦截玩笑/假设/反事实: {text!r}")

        # 2) 第三人称偏好强制过滤
        third_person = (
            "他最喜欢打篮球",
            "她特别讨厌吃香菜",
            "朋友平时喜欢喝美式咖啡",
            "室友一直讨厌下雨",
            "同事爱吃麻辣烫",
            "老板最喜欢开长会",
            "别人比较喜欢甜的",
            "我朋友最喜欢喝抹茶拿铁",
            "我室友讨厌吃葱",
        )
        for text in third_person:
            with self.subTest(cat="third_person", text=text):
                self.assertEqual(list(extract_notes(text)), [], f"应拦截第三人称偏好: {text!r}")

        # 3) 移除危险的疑问句前半截断逻辑
        dangerous_questions = (
            "我打算辞职，开玩笑的你信吗？",
            "我打算辞职，你信吗？",
            "我最喜欢加班，可能吗？",
            "我喜欢吃香菜，对不对？",
        )
        for text in dangerous_questions:
            with self.subTest(cat="dangerous_question", text=text):
                self.assertEqual(list(extract_notes(text)), [], f"不得截断危险疑问句: {text!r}")

        # 4) 拦截反问与否定句型
        rhetorical_negated = (
            "谁喜欢熬夜呀",
            "我可不是讨厌下雨",
            "我才不是喜欢加班呢",
            "哪有人喜欢通宵改 bug",
            "难道我爱吃香菜吗",
        )
        for text in rhetorical_negated:
            with self.subTest(cat="rhetorical_negated", text=text):
                self.assertEqual(list(extract_notes(text)), [], f"应拦截反问/反驳否定: {text!r}")

        # 5) 过滤短引号 / 歌词 / 转述片段
        quoted_or_lyrics = (
            "“我最喜欢夏天的风”",
            "「我最喜欢夏天的风」",
            '"我最喜欢抹茶拿铁"',
            "歌词里写着我最喜欢夏天的风",
            "台词里说我明天要去远方",
            "这首歌的歌词唱：我最喜欢雨后的阳光",
        )
        for text in quoted_or_lyrics:
            with self.subTest(cat="quoted_lyrics", text=text):
                self.assertEqual(list(extract_notes(text)), [], f"应拦截短引号/歌词/转述: {text!r}")

    def test_keeps_legitimate_first_person_preferences_and_facts(self):
        legit = (
            ("我最喜欢喝抹茶拿铁", "preference"),
            ("我不太喜欢草莓。", "preference"),
            ("我下周三有个项目答辩", "news"),
            ("明天我们一起听歌吧！", "promise"),
            ("我最爱的歌是《Tell Your World》。", "preference"),
            ("请记住，把兔子的绰号写成翡翠。", "note"),
            ("我明天要答辩，你会来为我加油吗？", "news"),
        )
        for text, expected_kind in legit:
            with self.subTest(text=text):
                got = list(extract_notes(text))
                self.assertEqual(len(got), 1, f"正当第一人称陈述应提取 1 条: {text!r}, got={got}")
                self.assertEqual(got[0][0], expected_kind)


class DailySongsTodosAndWeeklyLetterTests(unittest.TestCase):
    """校验按日听歌 journal_songs_daily 修复、chat_actions todo_add 与周记融入待办/日程。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-p2c-mem-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mem = DesktopMemory(self.root, "")

    def test_journal_songs_daily_migration_and_isolation(self):
        # 构造只有旧 journal_songs 的老库，验证平滑升级补建 journal_songs_daily
        with closing(sqlite3.connect(self.mem.path)) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE journal_days (day TEXT PRIMARY KEY);
                CREATE TABLE journal_songs (title TEXT PRIMARY KEY, seconds REAL NOT NULL);
                INSERT INTO journal_songs(title, seconds) VALUES ('历史老歌', 9999.0);
                """
            )
        self.mem.ensure()
        with closing(sqlite3.connect(self.mem.path)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        self.assertIn("journal_songs_daily", tables)

        day1 = date(2026, 12, 8)
        day2 = date(2026, 12, 9)
        self.mem.record_activity(day1, {"昨日曲": 600.0})
        self.mem.record_activity(day2, {"今日新歌": 180.0})

        # 按日精确隔离：day2 只能查到「今日新歌」，绝不被历史 9999s 的「历史老歌」或昨日 600s 污染
        self.assertEqual(self.mem.top_song_for_day(day1), ("昨日曲", 600.0))
        self.assertEqual(self.mem.top_song_for_day(day2), ("今日新歌", 180.0))
        self.assertIsNone(self.mem.top_song_for_day(date(2026, 12, 10)))
        # 全量总累计仍保持兼容
        self.assertEqual(self.mem.top_song_title(), "历史老歌")

    def test_chat_actions_todo_add_validation_intent_and_execution(self):
        # 兼容 {"action": "todo_add"} 与 {"type": "todo_add"} 两种格式
        p1 = chat_actions.validate_action_proposal({"action": "todo_add", "text": "  整理实验曲线  "})
        self.assertEqual(p1, {"type": "todo_add", "text": "整理实验曲线"})
        p2 = chat_actions.validate_action_proposal({"type": "todo_add", "text": "写完引言"})
        self.assertEqual(p2, {"type": "todo_add", "text": "写完引言"})
        self.assertIsNone(chat_actions.validate_action_proposal({"action": "todo_add", "text": "   "}))

        # 自然意图识别与否定拦截
        self.assertEqual(
            chat_actions.detect_todo_intent("把整理参考文献加入今日待办"),
            {"type": "todo_add", "text": "整理参考文献"},
        )
        self.assertEqual(
            chat_actions.detect_todo_intent("添加待办：完成代码评审"),
            {"type": "todo_add", "text": "完成代码评审"},
        )
        self.assertIsNone(chat_actions.detect_todo_intent("今天有什么待办吗？"))
        self.assertIsNone(chat_actions.detect_todo_intent("别加待办了"))
        self.assertEqual(
            chat_actions.detect_fallback_action("帮我加个小目标：复核论文公式"),
            {"type": "todo_add", "text": "复核论文公式"},
        )

        # 卡片描述与通过 DesktopMemory.add_todo 执行落盘
        title, detail, btn = chat_actions.describe_proposal(p1)
        self.assertIn("小目标", title)
        self.assertIn("整理实验曲线", detail)
        self.assertEqual(btn, "加入待办")

        ok, reply = chat_actions.execute_todo_add(
            {"action": "todo_add", "text": "整理实验曲线"},
            memory=self.mem,
            day=date(2026, 12, 9),
        )
        self.assertTrue(ok)
        self.assertIn("整理实验曲线", reply)
        done, total, _ = self.mem.day_todos_summary(date(2026, 12, 9))
        self.assertEqual((done, total), (0, 1))

    def test_weekly_letter_includes_completed_todos_and_agenda_events(self):
        # 写入本周日程、已完成专注待办
        agenda = Agenda(self.root)
        agenda.add(datetime(2026, 12, 8, 14, 30), "雷达检测项目答辩")
        agenda.add(datetime(2026, 12, 10, 10, 0), "导师组会汇报")
        agenda.add(datetime(2026, 12, 25, 9, 0), "下月圣诞计划")  # 超出本周区间

        todo = self.mem.add_todo("补齐消融实验表格", day=date(2026, 12, 9))
        with self.mem.open() as (db, _):
            db.execute(
                "UPDATE journal_todos SET done = 1, completed_at = '2026-12-09T18:00:00' WHERE id = ?",
                (todo["id"],),
            )
        self.mem.record_focus(date(2026, 12, 9), 25, "整理论文")

        digest = collect_period_digest(self.mem, "week", date(2026, 12, 9))
        self.assertEqual(digest.todos_done_count, 1)
        self.assertIn("雷达检测项目答辩", digest.agenda_events)
        self.assertIn("导师组会汇报", digest.agenda_events)
        self.assertNotIn("下月圣诞计划", digest.agenda_events)

        _title, body = render_offline_letter(digest)
        self.assertIn("补齐消融实验表格", body)
        self.assertIn("雷达检测项目答辩", body)
        ai_summary = build_sanitized_ai_summary(digest)
        self.assertEqual(ai_summary["todos_done_count"], 1)
        self.assertIn("雷达检测项目答辩", ai_summary.get("agenda_events", []))


class CustomAmbientStoreAndMixerTests(unittest.TestCase):
    """校验本地自定义白噪音轨安全路径拦截、IMA-ADPCM 4:1 转码与 150ms 交叉淡化、4 轨上限与混音兼容。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-p2c-amb-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = CustomAmbientStore(self.root)

    def test_security_path_guards_block_unc_device_bad_ext_oversize_and_escape_symlink(self):
        for bad in (
            r"\\evil-server\share\rain.wav",
            "//evil-server/share/rain.wav",
            r"\\.\PhysicalDrive0.wav",
            r"\\?\C:\audio\rain.wav",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_import_path(bad)

        bad_ext = self.root / "bad.txt"
        bad_ext.write_text("not audio", encoding="utf-8")
        with self.assertRaises(ValueError):
            validate_import_path(bad_ext)

        # 超限文件体积（通过 mock stat 模拟 > 30MB）
        ok_wav = _write_sine_wav(self.root / "sample.wav", duration_sec=0.5)
        fake_stat = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=MAX_IMPORT_FILE_BYTES + 1)
        with patch.object(Path, "stat", return_value=fake_stat):
            with self.assertRaises(ValueError):
                validate_import_path(ok_wav)

        # 符号链接指向外部目录时拒绝（如 Windows 无 symlink 权限则验证 os.path.islink 分支）
        outside_dir = self.root / "outside"
        outside_wav = _write_sine_wav(outside_dir / "ext.wav", duration_sec=0.4)
        inside_dir = self.root / "inside"
        inside_dir.mkdir(exist_ok=True)
        link_path = inside_dir / "escape.wav"
        try:
            os.symlink(outside_wav, link_path)
            symlink_created = True
        except OSError:
            symlink_created = False
        if symlink_created:
            with self.assertRaises(ValueError):
                validate_import_path(link_path)

    def test_wav_import_ima_adpcm_compression_crossfade_limit_remove_and_controller_mix(self):
        # 1) 150ms 等功率交叉淡化验证：人为构造首尾台阶突变波形，淡化后首尾衔接平滑无突变
        sr = CUSTOM_SAMPLE_RATE
        step_wave = array("h", [12000] * (sr // 2) + [-12000] * (sr // 2))
        faded = apply_equal_power_loop_crossfade(step_wave, sample_rate=sr, crossfade_ms=CROSSFADE_MS)
        expected_xfade = int(round(sr * CROSSFADE_MS / 1000.0))
        self.assertEqual(len(faded), len(step_wave) - expected_xfade)
        # 首样本与尾样本连续（均接近 -12000，无 24000 爆音台阶！）
        self.assertLess(abs(faded[0] - faded[-1]), 200)

        # 2) 导入 44.1kHz 立体声 WAV -> 转码为 22050Hz 单声道 IMA-ADPCM 4:1 WAV
        src_wav = _write_sine_wav(self.root / "cafe_rain.wav", sample_rate=44100, channels=2, duration_sec=1.5)
        entry = self.store.import_file(src_wav, display_name="午后咖啡馆")
        self.assertEqual(entry["name"], "午后咖啡馆")
        self.assertTrue(entry["key"].startswith("custom:"))
        wav_path = self.store.track_wav_path(entry["id"])
        self.assertIsNotNone(wav_path)
        self.assertTrue(wav_path.is_file())

        info = parse_ima_adpcm_wav_info(wav_path)
        self.assertIsNotNone(info)
        self.assertEqual(info.format_tag, WAVE_FORMAT_IMA_ADPCM)
        self.assertEqual(info.channels, 1)
        self.assertEqual(info.sample_rate, CUSTOM_SAMPLE_RATE)
        # 校验可被原生/纯 Python 解码器完整解码，且压缩比接近 4:1（比等价 PCM16 小 3.5x 以上）
        decoded = decode_ima_adpcm_wav(wav_path, use_acm=False)
        self.assertIsNotNone(decoded)
        pcm_bytes, dec_sr, dec_ch = decoded
        self.assertEqual((dec_sr, dec_ch), (CUSTOM_SAMPLE_RATE, 1))
        self.assertLess(wav_path.stat().st_size * 3.5, len(pcm_bytes))

        # 3) 4 轨上限护栏
        for idx in range(2, MAX_CUSTOM_AMBIENT_TRACKS + 1):
            extra = _write_sine_wav(self.root / f"extra_{idx}.wav", sample_rate=22050, channels=1, duration_sec=0.6)
            self.store.import_file(extra, display_name=f"轨{idx}")
        self.assertEqual(len(self.store.list_tracks()), MAX_CUSTOM_AMBIENT_TRACKS)
        fifth = _write_sine_wav(self.root / "extra_5.wav", sample_rate=22050, channels=1, duration_sec=0.6)
        with self.assertRaises(ValueError):
            self.store.import_file(fifth)

        # 4) AmbientSoundController 融合内置 + 自定义多轨混音与单轨播放
        created: dict[str, _MockVoicePlayer] = {}

        def _make_player(alias_prefix="miku_ambient_"):
            pl = _MockVoicePlayer(alias_prefix)
            created[alias_prefix] = pl
            return pl

        with patch.object(native, "IS_WINDOWS", True), \
                patch.object(native, "VoicePlayer", side_effect=_make_player), \
                patch.object(ambient_sound, "_synthesize_samples", return_value=array("h", [120] * 2048)):
            ctrl = AmbientSoundController(self.root)
            self.addCleanup(ctrl.close)
            mix = {"rain": 50, "wind": 0, "study": 0, "fireplace": 0, "night": 0, entry["key"]: 80}
            self.assertTrue(ctrl.sync(True, "mixer", 60, mix=mix))
            self.assertTrue(ctrl.wait_idle(timeout=4.0))
            self.assertEqual(ctrl.playing_kind, "mixer")
            custom_alias = f"miku_ambient_{entry['key']}_"
            self.assertIn(custom_alias, created)
            self.assertEqual(created[custom_alias].plays[-1][0], wav_path)
            self.assertEqual(created[custom_alias].plays[-1][1], 48)
            self.assertIn("午后咖啡馆 80%", ctrl.active_tracks_summary())

            # 删除自定义轨并清理磁盘文件与悬空槽位
            self.assertTrue(self.store.remove_track(entry["id"]))
            self.assertFalse(wav_path.exists())
            ctrl.reload_custom_tracks()
            self.assertFalse(created[custom_alias].playing)


@unittest.skipUnless(HAS_QT, "需要 PySide6 运行 UI 联动测试")
class Phase2SilosMenuAndUiTests(unittest.TestCase):
    """校验右键菜单「花间时光」、AgendaEditor 窗题、FocusDialog 日程转待办与自定义音轨、summarize_today 与 Popover。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-p2c-ui-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_focus_dialog_today_agenda_promote_and_custom_ambient_compact_width(self):
        todo_store = FocusTodoStore(self.root)
        custom_store = CustomAmbientStore(self.root)
        today = date(2026, 12, 9)
        clock = Pomodoro(clock=lambda: 100.0)

        dlg = FocusDialog(
            clock,
            ambient_mode="mixer",
            ambient_volume=50,
            todo_store=todo_store,
            day_provider=lambda: today,
            today_agenda=[
                {"time": "14:00", "text": "项目组会与论文进度对齐"},
                {"time": "17:30", "text": "提交实验总结报告"},
                {"time": "20:00", "text": "第三条不应撑高"},
            ],
            custom_ambient_manager=custom_store,
        )
        self.addCleanup(dlg.close)
        dlg.present()
        self.app.processEvents()

        # 最多展示 2 条今日日程胶囊，点击「+ 转为小目标」直接写入 journal_todos
        self.assertTrue(dlg.today_agenda_card.isVisible())
        self.assertEqual(len(dlg.today_agenda_buttons), 2)
        dlg.today_agenda_buttons[0].click()
        self.app.processEvents()
        saved_todos = todo_store.list_for_day(today)
        self.assertEqual(len(saved_todos), 1)
        self.assertEqual(saved_todos[0].text, "项目组会与论文进度对齐")

        # 无日程时自动隐藏 0 占高
        dlg.set_today_agenda([])
        self.app.processEvents()
        self.assertFalse(dlg.today_agenda_card.isVisible())

        # 在调音台导入本地音频轨并检查紧凑宽度零溢出（<= 430px）
        src_wav = _write_sine_wav(self.root / "library_clock.wav", sample_rate=22050, channels=1, duration_sec=0.8)
        mix_events: list[dict] = []
        dlg.ambient_mix_changed.connect(mix_events.append)
        entry = dlg.import_custom_ambient_file(src_wav, display_name="图书馆钟声")
        self.app.processEvents()
        self.assertIsNotNone(entry)
        self.assertIn(entry["key"], dlg.custom_mixer_sliders)
        self.assertTrue(any(entry["key"] in ev for ev in mix_events))
        self.assertLessEqual(dlg.width(), 430, f"FocusDialog 含自定义音轨时宽度溢出: {dlg.width()}px")

        # 删除轨道后恢复干净状态
        self.assertTrue(dlg.remove_custom_ambient_track(entry["id"]))
        self.app.processEvents()
        self.assertEqual(len(dlg.custom_mixer_sliders), 0)

        # FocusAmbientPopover 柔和展示激活自定义轨且宽度锁死 232px
        pop = FocusAmbientPopover()
        self.addCleanup(pop.close)
        pop.sync_state("mixer", 55, custom_tracks=[("午后咖啡馆超长名称测试", 70)])
        self.app.processEvents()
        self.assertTrue(pop.custom_tracks_label.isVisibleTo(pop))
        self.assertIn("自选", pop.custom_tracks_label.text())
        self.assertEqual(pop.width(), 232)

    def test_desktop_shell_moments_submenu_agenda_title_and_summarize_today_fixes(self):
        args = SimpleNamespace(
            data_dir=self.root,
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        wall = datetime(2026, 12, 9, 15, 0)
        with patch.object(main.native, "IS_WINDOWS", False):
            c = main.Controller(self.app, args, local_now=lambda: wall)
            try:
                c.tick_timer.stop()
                c.pet.timer.stop()

                # 1) 右键菜单新建「花间时光」子菜单统一收纳 4 项，且「窗口与预览」不再包含花间图鉴
                self.assertTrue(hasattr(c, "moments_menu"))
                self.assertEqual(c.moments_menu.title(), "花间时光")
                moments_actions = c.moments_menu.actions()
                self.assertIn(c.daily_lot_action, moments_actions)
                self.assertIn(c.weekly_letter_action, moments_actions)
                self.assertIn(c.codex_action, moments_actions)
                self.assertIn(c.agenda_action, moments_actions)
                self.assertNotIn(c.codex_action, c.window_menu.actions())
                self.assertIn(c.export_diag_action, c.window_menu.actions())
                self.assertLessEqual(c.menu.sizeHint().height(), 405)

                # desktop_shell 全量重导出符号核验
                for sym in (
                    "DesktopShell",
                    "FALLBACK_SCREEN_RECT",
                    "acquire_single_instance",
                    "bind_single_instance_handler",
                    "instance_socket_name",
                    "resolve_data_dir",
                    "write_startup_error_log",
                    "_PaperMenu",
                ):
                    self.assertTrue(hasattr(desktop_shell, sym), f"desktop_shell 缺少重导出符号: {sym}")

                # 2) AgendaWindows 打开 AgendaEditor 窗题统一为 "Miku · 日程与生日"
                c.agenda_windows.open_editor(QIcon())
                self.app.processEvents()
                self.assertIsNotNone(c.agenda_windows.editor)
                self.assertEqual(c.agenda_windows.editor.windowTitle(), AGENDA_WINDOW_TITLE)
                self.assertEqual(AGENDA_WINDOW_TITLE, "Miku · 日程与生日")

                # 3) execute_chat_action 支持 todo_add
                self.assertTrue(c.execute_chat_action({"action": "todo_add", "text": "完成阶段二自检"}))
                todo_store = FocusTodoStore(self.root)
                items = todo_store.list_for_day(wall.date())
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0].text, "完成阶段二自检")
                todo_store.set_done(items[0].id, True, now_iso="2026-12-09T14:50:00")

                # 4) summarize_today 按日听歌（不被昨日历史第一曲污染）+ 纳入今日待办与今日日程
                mem = DesktopMemory(self.root, "")
                mem.record_activity(date(2026, 12, 8), {"昨日神曲": 3600.0})
                mem.record_activity(date(2026, 12, 9), {"今日小调": 180.0})
                c.agenda_windows.agenda.add(datetime(2026, 12, 9, 18, 0), "晚间组会")

                summary = c.scene_manager.summarize_today()
                self.assertIn("今日小调", summary)
                self.assertNotIn("昨日神曲", summary)
                self.assertIn("完成阶段二自检", summary)
                self.assertIn("晚间组会", summary)
            finally:
                c.shutdown()
                self.app.removeNativeEventFilter(c.hotkey)
                for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
                    if widget is not None:
                        widget.hide()
                        widget.deleteLater()
                c.deleteLater()
                self.app.processEvents()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)


class ArchitectureAndLineBudgetGateTests(unittest.TestCase):
    """校验双巨石拆解行数红线（< 1100 行）与 miku_core/miku_audio 零 PySide6 导入。"""

    def test_monolith_line_budgets_and_zero_qt_in_core_and_audio(self):
        dm_lines = len((ROOT / "desktop_memory.py").read_text(encoding="utf-8").splitlines())
        ds_lines = len((ROOT / "desktop_shell.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(dm_lines, 1100, f"desktop_memory.py 行数未达 < 1100 门禁: {dm_lines}")
        self.assertLess(ds_lines, 1100, f"desktop_shell.py 行数未达 < 1100 门禁: {ds_lines}")

        for rel in (
            "miku_core/memory_extractor.py",
            "miku_core/memory_journal.py",
            "miku_audio/custom_ambient.py",
        ):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith(("PySide6", "PyQt6", "PyQt5")),
                            f"{rel} 严禁导入 Qt: {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith(("PySide6", "PyQt6", "PyQt5")),
                        f"{rel} 严禁导入 Qt: {node.module}",
                    )


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""v3.2 Wave 3B 专项单元测试：
- B8-2：SongIntensityTracker 三档曲风（ballad/groovy/chorus）切换、2.8s 滞回防抖、BeatAnalyzer 内置追踪、
  汉服三档 motion_gain（0.72×/1.00×/1.25×）渲染差异与 PetSkinPipeline 睡衣/汉服统一透传；
- B11-1：8.31 生日葱绿荧光棒单帧 <1ms & 零面部遮挡、副歌微粒/声波弧线峰值 alpha <= 0.32 & sing_stage_fx=False 零绘制、
  8.31 birthday-hum.wav 缺失/损坏无缝回落 spring-hum.wav 与 birthday_greeting 按日去重；
- B11-2：vocaloid_eggs 0 PySide6 边界、30 首经典曲多语精准命中、短词误报拦截、三重纯内存冷却与
  MusicCoordinator 外部听歌/本地翻唱非打断触发 + sing_cover_start/ready 语音挂接 + supports_edge_swing 兼容。
"""
from __future__ import annotations

import ast
from datetime import datetime
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

import activity_art
from activity_art import (
    ActivityRenderer,
    DynamicSongPerformance,
    SING_TIER_MOTION_GAINS,
    modulate_sing_pose,
    resolve_sing_motion_gain,
)
from agenda import MIKU_BIRTHDAY
import audio_beat_meter
from audio_beat_meter import (
    BeatAnalyzer,
    INTENSITY_TIERS,
    SongIntensityTracker,
    TIER_MOTION_GAINS,
)
from miku_core import vocaloid_eggs
from miku_core.vocaloid_eggs import (
    DAILY_MAX_TRIGGERS,
    GLOBAL_COOLDOWN_SEC,
    SONG_COOLDOWN_SEC,
    VOCALOID_CLASSICS,
    VocaloidEggRecognizer,
)
from miku_render import vocaloid_fx
from miku_render.vocaloid_fx import (
    ChorusStageFxState,
    MAX_CHORUS_FX_ALPHA,
    apply_vocaloid_overlays,
    is_miku_birthday,
    paint_birthday_glowstick,
    paint_chorus_stage_fx,
)
from motion import Pose
from music_coordinator import MusicCoordinator
from pet_skin_pipeline import PetSkinPipeline
from qq_music_monitor import TrackInfo
from rig import PuppetRenderer
from scene_mode_manager import SceneModeManager
from settings_store import DEFAULTS, Store
import sing_audio
from sing_audio import BIRTHDAY_SONG_FILENAME, SONG_FILENAME, SingingAudio, resolve_song_path
from song_performance import performance_pose


def _make_kick_track(sample_rate: int = 48000, bpm: float = 175.0, duration_s: float = 5.0) -> list[float]:
    """合成高速强劲低频底鼓立体声 PCM，用于验证 BeatAnalyzer 内置 SongIntensityTracker 升档。"""
    period = 60.0 / bpm
    n_frames = int(sample_rate * duration_s)
    out = [0.0] * (n_frames * 2)
    for i in range(n_frames):
        t = i / sample_rate
        phase = t % period
        if phase < 0.11:
            env = math.exp(-phase / 0.036)
            freq = 64.0 + 42.0 * math.exp(-phase / 0.018)
            val = 0.90 * env * math.sin(2.0 * math.pi * freq * phase)
        else:
            val = 0.35 * math.sin(2.0 * math.pi * 440.0 * t)
        out[i * 2] = val
        out[i * 2 + 1] = val
    return out


class ZeroPySide6AndSettingsTests(unittest.TestCase):
    """验证纯标准库边界、_ole32 锚点与 settings_store.sing_stage_fx 规范化。"""

    def test_audio_beat_meter_and_vocaloid_eggs_have_zero_pyside6_and_ole32_anchor(self):
        for rel in ("audio_beat_meter.py", "miku_core/vocaloid_eggs.py"):
            path = ROOT / rel
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            self.assertNotIn("PySide6", imported, f"{rel} 严禁导入 PySide6")
            self.assertNotIn("numpy", imported, f"{rel} 严禁导入 numpy")

        self.assertTrue(hasattr(audio_beat_meter, "_ole32"), "audio_beat_meter 必须保留 _ole32 锚点")

        # 独立纯净子进程验证导入零 PySide6 副作用
        code = (
            "import sys; "
            "import audio_beat_meter, miku_core.vocaloid_eggs; "
            "qt = [m for m in sys.modules if m == 'PySide6' or m.startswith('PySide6.')]; "
            "assert not qt, f'意外加载 PySide6: {qt}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_settings_store_sing_stage_fx_default_roundtrip_and_normalization(self):
        self.assertIn("sing_stage_fx", DEFAULTS)
        self.assertTrue(DEFAULTS["sing_stage_fx"])
        with tempfile.TemporaryDirectory(prefix="miku-v32w3b-store-") as td:
            store = Store(td)
            self.assertTrue(store.settings["sing_stage_fx"])
            store.update({"sing_stage_fx": False}, save=True)
            reloaded = Store(td)
            self.assertFalse(reloaded.settings["sing_stage_fx"])

            # 非法类型自动归一化回默认 True
            (Path(td) / "settings.json").write_text(json.dumps({"sing_stage_fx": "yes"}), encoding="utf-8")
            reloaded2 = Store(td)
            self.assertTrue(reloaded2.settings["sing_stage_fx"])


class SongIntensityTrackerTests(unittest.TestCase):
    """验证 B8-2 SongIntensityTracker 三档切换、2.8s 滞回防抖与 BeatAnalyzer 集成。"""

    def test_three_tier_progression_and_2_8s_hysteresis_anti_jitter(self):
        self.assertEqual(INTENSITY_TIERS, ("ballad", "groovy", "chorus"))
        self.assertEqual(TIER_MOTION_GAINS, {"ballad": 0.72, "groovy": 1.00, "chorus": 1.25})

        tracker = SongIntensityTracker()
        self.assertEqual(tracker.tier, "ballad")
        self.assertEqual(tracker.intensity, 0.0)

        # 1) 轻柔慢歌（低电平、无密集鼓点）持续 4.0s -> 保持 ballad
        for _ in range(40):
            tier, inten = tracker.update(0.18, 0.0, dt=0.1)
        self.assertEqual(tier, "ballad")
        self.assertLess(inten, 0.30)

        # 2) 中速轻快段（110 BPM ≈ 每 0.55s 一拍，电平 0.55）持续 4.5s -> 升档至 groovy
        for i in range(90):
            pulse = 0.75 if (i % 11 == 0) else 0.05
            tier, inten = tracker.update(0.55, pulse, dt=0.05)
        self.assertEqual(tier, "groovy", f"中速段应切入 groovy，实得 tier={tier}, intensity={inten:.3f}")
        self.assertGreaterEqual(inten, 0.34)
        self.assertLess(inten, 0.66)

        # 3) 高能副歌段（180 BPM ≈ 每 0.33s 一拍，电平 0.88）持续 5.0s -> 升档至 chorus
        for i in range(100):
            pulse = 0.90 if (i % 7 == 0) else 0.08
            tier, inten = tracker.update(0.88, pulse, dt=0.05)
        self.assertEqual(tier, "chorus", f"高能副歌应切入 chorus，实得 tier={tier}, intensity={inten:.3f}")
        self.assertGreater(inten, 0.68)
        self.assertGreater(tracker.motion_gain, 1.15)

        # 4) 滞回防抖核心验证：刚进入 chorus 后立刻掉入静音 1.5s（< min_hold 2.8s），绝不 1 秒内抽搐切档
        # 先构造一次精确刚切换时刻
        fresh = SongIntensityTracker(min_hold=2.8)
        # 在 t=0..2.7s 推高能量，t=2.8s 刚发生 ballad -> chorus 切换
        for i in range(58):
            pulse = 0.92 if (i % 6 == 0) else 0.05
            fresh.update(0.92, pulse, dt=0.05)
        self.assertEqual(fresh.tier, "chorus")
        # 切换后立即切入 1.6s 静默（远小于 2.8s）：tier 必须稳住 chorus 不来回跳动
        for _ in range(32):
            fresh.update(0.0, 0.0, dt=0.05)
        self.assertEqual(fresh.tier, "chorus", "2.8s 最小驻留期内不得抽搐退档")

        # 继续静默满 7.0s -> 经历平滑逐级退档（chorus -> groovy -> ballad）后完整回归 ballad 与 0.72× 基准
        for _ in range(140):
            fresh.update(None, 0.0, dt=0.05)
        self.assertEqual(fresh.tier, "ballad")
        self.assertLess(fresh.intensity, 0.05)
        self.assertAlmostEqual(fresh.motion_gain, 0.72, delta=0.03)

        # 5) 双阈值滞回死区验证：处于 groovy 且能量停留在 (DOWN_TO_BALLAD=0.24, UP_TO_GROOVY=0.34) 之间时稳定不掉档
        hyst = SongIntensityTracker(min_hold=2.8)
        for i in range(90):
            pulse = 0.75 if (i % 11 == 0) else 0.05
            hyst.update(0.55, pulse, dt=0.05)
        self.assertEqual(hyst.tier, "groovy")
        # 温和降至 0.48（无鼓点，raw_score ≈ 0.288，恰好落在 0.24~0.34 滞回带内），即便超过 2.8s 也不反复跌回 ballad
        for _ in range(120):
            hyst.update(0.48, 0.0, dt=0.05)
        self.assertGreater(hyst.intensity, hyst.DOWN_TO_BALLAD)
        self.assertLess(hyst.intensity, hyst.UP_TO_GROOVY)
        self.assertEqual(hyst.tier, "groovy", "双阈值滞回带内应保持当前档位避免边界抖动")

    def test_beat_analyzer_builtin_intensity_tracker_and_reset(self):
        sr = 48000
        analyzer = BeatAnalyzer(sample_rate=sr)
        self.assertEqual(analyzer.intensity_tier, "ballad")
        self.assertEqual(analyzer.intensity, 0.0)

        samples = _make_kick_track(sample_rate=sr, bpm=180.0, duration_s=5.0)
        chunk_floats = 1600 * 2  # ~33.3ms
        for idx in range(0, len(samples), chunk_floats):
            analyzer.push_pcm_float32(samples[idx : idx + chunk_floats], channels=2)

        self.assertIn(analyzer.intensity_tier, ("groovy", "chorus"))
        self.assertGreater(analyzer.intensity, 0.45)

        analyzer.reset()
        self.assertEqual(analyzer.intensity_tier, "ballad")
        self.assertEqual(analyzer.intensity, 0.0)


class VocaloidEggsTests(unittest.TestCase):
    """验证 B11-2 30 首经典 Vocaloid 曲目精准匹配、短词防误报与三重纯内存冷却。"""

    def test_catalog_has_30_unique_classics_with_multilingual_aliases_and_lines(self):
        self.assertGreaterEqual(len(VOCALOID_CLASSICS), 60)
        ids = [s.song_id for s in VOCALOID_CLASSICS]
        self.assertEqual(len(set(ids)), len(VOCALOID_CLASSICS))
        rec = VocaloidEggRecognizer()
        for song in VOCALOID_CLASSICS:
            self.assertGreaterEqual(len(song.lines), 1, f"{song.song_id} 缺少专属气泡台词")
            self.assertLessEqual(len(song.lines), 2)
            # 每首至少一个别名能通过 identify 精准命中自身（必要时带首作者上下文）
            all_aliases = song.distinctive_aliases + song.standalone_or_context_aliases + song.context_required_aliases
            self.assertTrue(all_aliases, f"{song.song_id} 缺少别名")
            artist = song.producers[0] if song.producers else "初音ミク"
            hit = rec.identify(all_aliases[0], artist=artist)
            self.assertIsNotNone(hit, f"{song.song_id} 首别名未能命中")
            self.assertEqual(hit[0].song_id, song.song_id)

    def test_multilingual_matching_and_strict_short_word_false_positive_blocking(self):
        rec = VocaloidEggRecognizer()

        # 1) 多语种正例精准命中
        positives = (
            ("千本樱", "", "external", "senbonzakura"),
            ("千本桜 (feat. 初音ミク)", "", "external", "senbonzakura"),
            ("Senbonzakura - KurousaP", "", "external", "senbonzakura"),
            ("世界第一的公主殿下", "", "external", "world_is_mine"),
            ("World is Mine (feat. 初音ミク)", "", "external", "world_is_mine"),
            ("Tell Your World - livetune", "", "external", "tell_your_world"),
            ("メルト", "", "external", "melt"),
            ("Melt", "ryo (supercell)", "external", "melt"),
            ("Melt (feat. Hatsune Miku)", "", "external", "melt"),
            ("深海少女", "", "external", "shinkai_shoujo"),
            ("炉心融解", "", "external", "meltdown"),
            ("罗密欧与辛德瑞拉", "", "external", "romeo_and_cinderella"),
            ("ローリンガール", "", "external", "rolling_girl"),
            ("初音未来的消失", "", "external", "disappearance"),
            ("Ievan Polkka", "", "external", "ievan_polkka"),
            ("Ghost Rule / 幽灵法则", "", "external", "ghost_rule"),
            ("砂の惑星 (feat. 初音ミク)", "", "external", "suna_no_wakusei"),
            ("ODDS&ENDS", "", "external", "odds_and_ends"),
            ("39 Music!", "", "external", "39_music"),
            ("39みゅーじっく", "", "external", "39_music"),
            ("39 (feat. 初音ミク)", "", "external", "39_music"),
            ("Hand in Hand", "livetune feat. 初音ミク", "external", "hand_in_hand"),
            ("愛言葉", "", "external", "ai_kotoba"),
            ("Blessing", "halyosy feat. VOCALOID", "external", "blessing"),
            ("六兆年与一夜物语", "", "external", "six_trillion_years"),
            ("脑浆炸裂女孩", "", "external", "brain_fluid_explosion_girl"),
            ("恋爱裁判", "", "external", "love_trial"),
            ("Bitter Choco Decoration", "", "external", "bitter_choco_decoration"),
            ("地球最后的告白", "", "external", "last_confession"),
            ("夜咄ディセイブ", "", "external", "yobanashi_deceive"),
            ("Karakuri Pierrot", "", "external", "karakuri_pierrot"),
            ("HIBANA", "", "external", "hibana"),
            ("ヒバナ - DECO*27", "", "external", "hibana"),
            ("火花", "DECO*27", "external", "hibana"),
            ("Daybreak Frontline", "", "external", "daybreak_frontline"),
            ("ヴァンパイア", "", "external", "vampire"),
            ("Vampire (feat. 初音ミク)", "", "external", "vampire"),
            ("KING", "Kanaria", "external", "king"),
            ("ROKI", "", "external", "roki"),
            ("ロキ - みきとP", "", "external", "roki"),
            ("妄想感伤代偿联盟", "", "external", "mkdr"),
            # 本地初音翻唱库天然自带 V 家上下文
            ("Melt", "", "local_cover", "melt"),
            ("KING", "", "local_cover", "king"),
        )
        for title, artist, source, expected_id in positives:
            with self.subTest(title=title, artist=artist, source=source):
                hit = rec.identify(title, artist=artist, source=source)
                self.assertIsNotNone(hit, f"期望命中 {expected_id}，实际未命中: {title!r}")
                self.assertEqual(hit[0].song_id, expected_id)

        # 2) 短词与日常英文/中文歌名严禁误触发
        negatives = (
            ("39", ""),
            ("Room 39", ""),
            ("1939", ""),
            ("39度发烧", ""),
            ("Melt", ""),
            ("Melt Away", ""),
            ("Melting Snow", ""),
            ("King", ""),
            ("King", "Years & Years"),
            ("The Lion King", ""),
            ("Kingdom Hearts", ""),
            ("King of Pop", ""),
            ("Vampire", ""),
            ("Vampire", "Olivia Rodrigo"),
            ("Vampire Weekend", ""),
            ("Blessing", ""),
            ("Blessing in Disguise", ""),
            ("Hand in Hand", "Coldplay"),
            ("火花", ""),
            ("青春的火花", ""),
            ("Hibanashi", ""),
            ("HIBANA", "Some Pop Band"),
            ("Karaoke Night", ""),
            ("Broken Wings", ""),
            ("Roki Balboa", ""),
            ("ROKI", "Unknown Rapper"),
            ("Melting", "", "local_cover"),
            ("Kingdom", "", "local_cover"),
        )
        for row in negatives:
            title, artist = row[0], row[1]
            source = row[2] if len(row) > 2 else "external"
            with self.subTest(neg_title=title, artist=artist, source=source):
                self.assertIsNone(
                    rec.identify(title, artist=artist, source=source),
                    f"日常歌名/短词不应误触发: title={title!r}, artist={artist!r}",
                )

    def test_triple_in_memory_cooldown_24h_song_30min_global_and_3_per_day(self):
        self.assertEqual(SONG_COOLDOWN_SEC, 86400.0)
        self.assertEqual(GLOBAL_COOLDOWN_SEC, 1800.0)
        self.assertEqual(DAILY_MAX_TRIGGERS, 3)

        rec = VocaloidEggRecognizer()
        t0 = 10_000.0

        # 第 1 首命中
        m1 = rec.match("千本樱", now=t0, day_iso="2026-12-08")
        self.assertIsNotNone(m1)
        self.assertEqual(m1.song.song_id, "senbonzakura")
        self.assertEqual(rec.daily_remaining(day_iso="2026-12-08"), 2)

        # 全局 30min 冷却期内：换不同歌也拦截
        self.assertIsNone(rec.match("深海少女", now=t0 + 600.0, day_iso="2026-12-08"))
        self.assertIsNone(rec.match("深海少女", now=t0 + 1799.0, day_iso="2026-12-08"))

        # 满 30min 后：同曲受单曲 24h 冷却拦截，不同曲放行（第 2 次）
        self.assertIsNone(rec.match("千本樱", now=t0 + 1801.0, day_iso="2026-12-08"))
        m2 = rec.match("深海少女", now=t0 + 1801.0, day_iso="2026-12-08")
        self.assertIsNotNone(m2)
        self.assertEqual(m2.song.song_id, "shinkai_shoujo")

        # 再过 30min：第 3 首放行，触达当日上限 3 次
        m3 = rec.match("Tell Your World", now=t0 + 3605.0, day_iso="2026-12-08")
        self.assertIsNotNone(m3)
        self.assertEqual(rec.daily_remaining(day_iso="2026-12-08"), 0)

        # 当日第 4 首即使过了 2 小时仍被每日上限拦截
        self.assertIsNone(rec.match("Ghost Rule", now=t0 + 10_800.0, day_iso="2026-12-08"))

        # 跨自然日后每日计数归零，但千本樱距首播仅 12h（<24h）仍被单曲冷却拦截，新歌放行
        self.assertIsNone(rec.match("千本樱", now=t0 + 43_200.0, day_iso="2026-12-09"))
        m4 = rec.match("Ghost Rule", now=t0 + 43_200.0, day_iso="2026-12-09")
        self.assertIsNotNone(m4)

        # 满 24h 后千本樱重新放行
        m5 = rec.match("千本樱", now=t0 + 86_405.0, day_iso="2026-12-09")
        self.assertIsNotNone(m5)


class VocaloidFxVisualAndPerfTests(unittest.TestCase):
    """验证 B11-1 生日荧光棒单帧 <1ms、副歌微粒 alpha <= 0.32 与关闭零绘制。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_birthday_glowstick_perf_under_1ms_and_zero_face_occlusion(self):
        self.assertEqual(MIKU_BIRTHDAY, (8, 31))
        self.assertTrue(is_miku_birthday(datetime(2026, 8, 31, 9, 0)))
        self.assertFalse(is_miku_birthday(datetime(2026, 8, 30, 23, 59)))
        self.assertFalse(is_miku_birthday(datetime(2026, 9, 1, 0, 0)))

        w, h = 270, 284
        canvas = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        with QPainter(canvas) as p:
            ok = paint_birthday_glowstick(p, w, h, 0.8, dpr=1.0, skin_key="kimono")
        self.assertTrue(ok)

        # 确认右下角绘有葱绿像素，且面部中心区域（x∈[0.32w,0.68w], y∈[0.16h,0.48h]）完全零遮挡
        teal_pixels = 0
        for y in range(h):
            for x in range(w):
                c = canvas.pixelColor(x, y)
                if c.alpha() > 0:
                    if int(w * 0.32) <= x <= int(w * 0.68) and int(h * 0.16) <= y <= int(h * 0.48):
                        self.fail(f"生日荧光棒不应遮挡面部区域: ({x}, {y}) alpha={c.alpha()}")
                    if c.green() > c.red() + 20 and c.blue() > c.red() + 15:
                        teal_pixels += 1
        self.assertGreater(teal_pixels, 30, "应绘出精致可见的 #39C5BB 葱绿荧光棒")

        # 性能压测：连续绘制 100 帧，单帧平均耗时严格 < 1.0ms
        bench = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        bench.fill(Qt.transparent)
        t0 = time.perf_counter()
        with QPainter(bench) as p:
            for i in range(100):
                paint_birthday_glowstick(p, w, h, i * 0.05, dpr=1.0, skin_key="pajama")
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 100.0
        self.assertLess(avg_ms, 1.0, f"生日荧光棒单帧绘制超时: {avg_ms:.3f}ms")

    def test_chorus_stage_fx_alpha_strictly_capped_at_0_32_and_zero_draw_when_disabled(self):
        self.assertAlmostEqual(MAX_CHORUS_FX_ALPHA, 0.32, places=4)
        w, h = 270, 284

        # 1) sing_stage_fx=False（enabled=False）严格零绘制
        disabled_img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        disabled_img.fill(Qt.transparent)
        with QPainter(disabled_img) as p:
            drawn = paint_chorus_stage_fx(p, w, h, 1.2, fx_mix=1.0, beat_pulse=1.0, enabled=False)
        self.assertFalse(drawn)
        self.assertEqual(bytes(disabled_img.constBits()), b"\x00" * disabled_img.sizeInBytes())

        # 2) 开启且处于高能副歌峰值（fx_mix=1.0, beat_pulse=1.0）：多相位像素级检查峰值 alpha <= 0.32
        max_seen_alpha = 0
        non_empty_count = 0
        for phase in (0.0, 0.7, 1.5, 2.3, 3.8):
            img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            with QPainter(img) as p:
                drawn = paint_chorus_stage_fx(
                    p, w, h, phase, fx_mix=1.0, beat_pulse=1.0, enabled=True, tier="chorus", intensity=0.95,
                )
            self.assertTrue(drawn)
            for y in range(h):
                for x in range(w):
                    a = img.pixelColor(x, y).alpha()
                    if a > 0:
                        non_empty_count += 1
                        if a > max_seen_alpha:
                            max_seen_alpha = a
        self.assertGreater(non_empty_count, 50)
        self.assertLessEqual(
            max_seen_alpha / 255.0,
            0.32 + 1e-6,
            f"副歌音律微粒/声波弧线像素 alpha={max_seen_alpha / 255.0:.4f} 超出 0.32 红线",
        )

        # 3) ChorusStageFxState 平滑淡入、退回 ballad 平滑归零、关闭立即归零
        st = ChorusStageFxState()
        for _ in range(30):
            m = st.step(enabled=True, tier="chorus", intensity=0.9, dt=0.1)
        self.assertGreater(m, 0.95)
        for _ in range(60):
            m = st.step(enabled=True, tier="ballad", intensity=0.1, dt=0.1)
        self.assertEqual(m, 0.0)
        st.step(enabled=True, tier="chorus", intensity=0.9, dt=1.0)
        self.assertGreater(st.mix, 0.5)
        self.assertEqual(st.step(enabled=False, tier="chorus", intensity=0.9, dt=0.1), 0.0)

        # 4) apply_vocaloid_overlays 未激活时零拷贝原样返回同一 QImage 对象
        base = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
        base.fill(Qt.transparent)
        same = apply_vocaloid_overlays(base, phase=1.0, birthday=False, chorus_mix=0.0, stage_fx_enabled=True)
        self.assertIs(same, base)
        same_off = apply_vocaloid_overlays(base, phase=1.0, birthday=False, chorus_mix=1.0, stage_fx_enabled=False)
        self.assertIs(same_off, base)


class BirthdayAudioAndSceneManagerTests(unittest.TestCase):
    """验证 8.31 birthday-hum.wav 缺失/损坏安全回落 spring-hum.wav 与 birthday_greeting 按日去重。"""

    def test_birthday_hum_fallback_to_spring_hum_when_missing_or_corrupt(self):
        self.assertEqual(BIRTHDAY_SONG_FILENAME, "birthday-hum.wav")
        with tempfile.TemporaryDirectory(prefix="miku-v32w3b-bday-") as td:
            assets = Path(td)
            spring = assets / SONG_FILENAME
            spring.write_bytes(b"SPRING_FALLBACK")

            # 1) birthday-hum.wav 不存在 -> 8.31 无缝回落 spring-hum.wav
            self.assertEqual(resolve_song_path(assets, is_birthday=True), spring.resolve())
            self.assertEqual(resolve_song_path(assets, is_birthday=False), spring.resolve())

            audio = SingingAudio(assets)
            opened_paths: list[Path] = []
            audio.output.open = lambda path, vol, el: (opened_paths.append(Path(path)), True)[1]
            self.assertTrue(audio.start(35, 0.5, is_birthday=True))
            self.assertEqual(opened_paths[-1], spring.resolve())

            # 2) birthday-hum.wav 存在且可读 -> 8.31 优先选用 birthday-hum.wav，非生日仍用 spring-hum.wav
            bday = assets / BIRTHDAY_SONG_FILENAME
            bday.write_bytes(b"BIRTHDAY_HUM")
            self.assertEqual(resolve_song_path(assets, is_birthday=True), bday.resolve())
            self.assertEqual(resolve_song_path(assets, is_birthday=False), spring.resolve())
            self.assertTrue(audio.start(35, 0.5, is_birthday=True))
            self.assertEqual(opened_paths[-1], bday.resolve())

            # 3) birthday-hum.wav 损坏（open 返回 False）-> 自动零报错回落 spring-hum.wav
            opened_paths.clear()

            def _fail_bday(path, vol, el):
                p = Path(path)
                opened_paths.append(p)
                return p == spring.resolve()

            audio.output.open = _fail_bday
            self.assertTrue(audio.start(35, 0.5, is_birthday=True))
            self.assertEqual(opened_paths, [bday.resolve(), spring.resolve()])

    def test_scene_mode_manager_birthday_voice_dedup_and_sing_birthday_flag(self):
        wall_box = [datetime(2026, 8, 31, 10, 0)]
        voice_calls: list[tuple[str, dict]] = []
        hum_starts: list[tuple[int, float, bool]] = []

        class _FakeHum:
            def start(self, vol, elapsed=0.0, *, is_birthday=False):
                hum_starts.append((vol, elapsed, is_birthday))
                return True

            def set_volume(self, _v):
                return True

            def stop(self):
                pass

        ctrl = SimpleNamespace(
            closing=False,
            transition_kind=None,
            paused=False,
            animation_paused=False,
            manual_hidden=False,
            speech_suppressed=False,
            active_mode="normal",
            voice_until=0.0,
            store=SimpleNamespace(settings={"active_mode": "normal", "volume": 60}),
            pet=SimpleNamespace(isVisible=lambda: True, prepare_activity=lambda: None),
            singing_audio=_FakeHum(),
            music=SimpleNamespace(
                monitor=SimpleNamespace(state="absent"),
                sync=SimpleNamespace(paused_standby=False, singing=False),
            ),
            festival_play=SimpleNamespace(halloween=SimpleNamespace(phase="idle", cancel=lambda: None), can_play_halloween=lambda: True),
            local_now=lambda: wall_box[0],
            activity_elapsed=lambda _now=None: 0.0,
            activity_started=None,
            sync_mini_player=lambda: None,
            sync_focus_mini_bar=lambda: None,
            sync_focus_ambient=lambda: None,
            suspend_activity=lambda: None,
            play_voice_event=lambda cat, **kw: (voice_calls.append((cat, kw)), True)[1],
        )
        mgr = SceneModeManager(ctrl)

        # 1) 8.31 首次同步开机：播放 1 次 birthday_greeting
        mgr.sync_activity()
        self.assertEqual(len(voice_calls), 1)
        self.assertEqual(voice_calls[0][0], "birthday_greeting")

        # 同日重复同步绝不重复播放
        mgr.sync_activity()
        self.assertFalse(mgr.maybe_play_birthday_greeting(allow_in_sing=True))
        self.assertEqual(len(voice_calls), 1)

        # 2) 进入唱歌模式启动内置清唱时传递 is_birthday=True
        ctrl.active_mode = "sing"
        ctrl.store.settings["active_mode"] = "sing"
        self.assertTrue(mgr.sync_singing_audio())
        self.assertEqual(hum_starts[-1][2], True)

        # 3) 跨到次年 8.31 再次允许播放 1 次（如直接进入唱歌态）
        wall_box[0] = datetime(2027, 8, 31, 9, 0)
        self.assertTrue(mgr.maybe_play_birthday_greeting(allow_in_sing=True))
        self.assertEqual(len(voice_calls), 2)
        self.assertTrue(voice_calls[-1][1].get("allow_in_sing"))


class HanfuMotionGainAndPipelineWiringTests(unittest.TestCase):
    """验证汉服三档 motion_gain 渲染差异、PetSkinPipeline 透传/兼容与 MusicCoordinator 集成。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)
        cls.art = ActivityRenderer(cls.assets, puppet=cls.puppet)

    def test_hanfu_three_tier_motion_gain_produces_distinct_poses_and_renders(self):
        self.assertEqual(SING_TIER_MOTION_GAINS, {"ballad": 0.72, "groovy": 1.00, "chorus": 1.25})
        self.assertAlmostEqual(resolve_sing_motion_gain("ballad"), 0.72)
        self.assertAlmostEqual(resolve_sing_motion_gain("groovy"), 1.00)
        self.assertAlmostEqual(resolve_sing_motion_gain("chorus"), 1.25)

        t = 18.5 * sing_audio.BEAT_SECONDS
        base_pose = performance_pose(t, sound_level=0.65, beat_pulse=0.35)
        p_ballad = modulate_sing_pose(base_pose, resolve_sing_motion_gain("ballad"))
        p_groovy = modulate_sing_pose(base_pose, resolve_sing_motion_gain("groovy"))
        p_chorus = modulate_sing_pose(base_pose, resolve_sing_motion_gain("chorus"))

        # 唇形与眨眼绝对保真，动作幅度按 0.72× < 1.00× < 1.25× 明显拉开起承转合
        self.assertEqual(p_ballad.mouth_open, p_groovy.mouth_open)
        self.assertEqual(p_chorus.mouth_open, p_groovy.mouth_open)
        self.assertEqual(p_ballad.blink, p_chorus.blink)
        self.assertLess(abs(p_ballad.gesture_r), abs(p_groovy.gesture_r))
        self.assertLess(abs(p_groovy.gesture_r), abs(p_chorus.gesture_r))
        self.assertLess(abs(p_ballad.hair_left[0]), abs(p_chorus.hair_left[0]))

        stage = self.art.prepare("sing")
        self.assertIsInstance(stage, DynamicSongPerformance)
        img_b = self.art.render("sing", 200, t, 1.0, sound_level=0.65, beat_pulse=0.35, intensity_tier="ballad")
        img_g = self.art.render("sing", 200, t, 1.0, sound_level=0.65, beat_pulse=0.35, intensity_tier="groovy")
        img_c = self.art.render("sing", 200, t, 1.0, sound_level=0.65, beat_pulse=0.35, intensity_tier="chorus")
        self.assertNotEqual(img_b, img_g)
        self.assertNotEqual(img_g, img_c)
        self.assertNotEqual(img_b, img_c)

    def test_pipeline_forwards_intensity_overlays_and_edge_swing_compat(self):
        # 1) 验证睡衣 render_singing 同时支持新版 (intensity_tier, intensity) 与旧版 TypeError 回退，
        #    且 sing_stage_fx 开关控制副歌特效叠加，8.31 叠加荧光棒
        pajama_calls: list[dict] = []

        class _ModernPajama:
            def render_singing(self, size, elapsed, dpr=1.0, sound_level=None, beat_pulse=0.0, lighting_profile=None, intensity_tier="ballad", intensity=0.0):
                pajama_calls.append({"tier": intensity_tier, "intensity": intensity})
                img = QImage(size, size + 14, QImage.Format_ARGB32_Premultiplied)
                img.fill(Qt.transparent)
                return img

        class _LegacyPajama:
            def render_singing(self, size, elapsed, dpr=1.0, sound_level=None, beat_pulse=0.0):
                pajama_calls.append({"legacy": True})
                img = QImage(size, size + 14, QImage.Format_ARGB32_Premultiplied)
                img.fill(Qt.transparent)
                return img

        settings = {"daylight_lighting": False, "music_beat_reactive": True, "sing_stage_fx": True}
        wall_box = [datetime(2026, 11, 19, 14, 0)]
        tracker = SongIntensityTracker(min_hold=0.5)
        controller = SimpleNamespace(
            store=SimpleNamespace(settings=settings),
            local_now=lambda: wall_box[0],
            active_mode="sing",
            transition_kind="",
            activity_elapsed=lambda _now: 1.5,
            voice_until=0.0,
            ambience=SimpleNamespace(umbrella=0.0),
            closing=False,
            animation_paused=False,
            qq_monitor=None,
            music=SimpleNamespace(
                intensity_tracker=tracker,
                local_cover_audio_sample=lambda _now=None: (0.92, 0.88),
            ),
        )
        pet = SimpleNamespace(
            controller=controller,
            is_pajama=True,
            skin_key="pajama",
            pajama_renderer=_ModernPajama(),
            renderer=self.puppet,
            base_renderer=self.puppet,
            comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=lambda: None),
            hand_fan=SimpleNamespace(lift=0.0, reset=lambda: None),
            weather_visible=lambda: False,
            width=lambda: 200,
            x=lambda: 0.0,
            world_x=0.0,
            phase=0.5,
            pose=Pose(),
            devicePixelRatioF=lambda: 1.0,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            motion=None,
            isVisible=lambda: True,
            prepare_activity=lambda: self.art.prepare("sing"),
        )
        pipe = PetSkinPipeline(pet, assets_dir=self.assets)

        # 持续高能采样进入 chorus，副歌特效应绘制可见葱绿像素且 alpha <= 0.32
        frame = None
        for step in range(45):
            frame = pipe.activity_frame(10.0 + step * 0.1)
        self.assertEqual(pajama_calls[-1]["tier"], "chorus")
        self.assertGreater(pajama_calls[-1]["intensity"], 0.68)
        has_fx_pixels = any(
            frame.pixelColor(x, y).alpha() > 0
            for y in range(0, frame.height(), 2)
            for x in range(0, frame.width(), 2)
        )
        self.assertTrue(has_fx_pixels, "sing_stage_fx=True 且高能副歌时睡衣唱歌应叠加极淡葱绿层")

        # 关闭 sing_stage_fx -> 严格零绘制（纯透明底保持全零）
        settings["sing_stage_fx"] = False
        frame_off = pipe.activity_frame(20.0)
        self.assertEqual(bytes(frame_off.constBits()), b"\x00" * frame_off.sizeInBytes())

        # 旧版不接受 intensity_tier 的睡衣渲染器优雅 TypeError 回退
        pet.pajama_renderer = _LegacyPajama()
        frame_leg = pipe.activity_frame(20.1)
        self.assertFalse(frame_leg.isNull())
        self.assertTrue(pajama_calls[-1].get("legacy"))

        # 8.31 生日在唱歌态即使 sing_stage_fx=False 也会绘出生日荧光棒
        wall_box[0] = datetime(2026, 8, 31, 14, 0)
        frame_bday = pipe.activity_frame(20.2)
        self.assertNotEqual(bytes(frame_bday.constBits()), b"\x00" * frame_bday.sizeInBytes())

        # 2) set_skin supports_edge_swing 兼容校验：支持 edge_dock 但不支持 edge_swing 时仅在秋千上退出
        leave_calls = []
        edge_pet = SimpleNamespace(
            skin_key="kimono",
            pajama_renderer=object(),
            edge=SimpleNamespace(kind="sit"),
            edge_glide=None,
            controller=SimpleNamespace(
                active_mode="normal",
                closing=False,
                feedback_action=None,
                ambience=SimpleNamespace(umbrella=0.0),
                interrupt_action_feedback=lambda: None,
            ),
            isVisible=lambda: True,
            stop_pajama_action=lambda immediate=True: None,
            leave_edge=lambda: leave_calls.append(True),
            interrupt_fufu=lambda immediate=True: None,
            interrupt_idle_choreography=lambda immediate=True, force=True: None,
            hand_fan=SimpleNamespace(reset=lambda: None),
            renderer=None,
            base_renderer=None,
            activity_renderer=None,
            rendered=QImage(),
            update=lambda: None,
        )
        edge_pipe = PetSkinPipeline(edge_pet, assets_dir=self.assets)
        fake_caps_no_swing = SimpleNamespace(
            supports_edge_dock=True,
            supports_edge_swing=False,
            supports_fufu=True,
            supports_idle_choreography=True,
            supports_weather_props=True,
            supports_hand_fan=True,
        )
        fake_spec = SimpleNamespace(renderer_kind="puppet_rig", capabilities=fake_caps_no_swing)
        fake_manifest = SimpleNamespace(default_skin="kimono", auto_mode=SimpleNamespace(key="auto"))
        with patch("pet_skin_pipeline.load_skin_manifest", return_value=fake_manifest), \
             patch("pet_skin_pipeline.normalize_skin_pref", return_value="pajama"), \
             patch("pet_skin_pipeline.get_skin_spec", return_value=fake_spec):
            # 当前在 sit 坐姿 -> 不退出边缘
            edge_pipe.set_skin("pajama")
            self.assertEqual(leave_calls, [])
            # 切回 kimono 后再处于 swing 秋千态切到不支持秋千的皮肤 -> 必须退出秋千
            edge_pet.skin_key = "kimono"
            edge_pet.edge = SimpleNamespace(kind="swing")
            edge_pipe.set_skin("pajama")
            self.assertEqual(len(leave_calls), 1)

    def test_music_coordinator_vocaloid_eggs_non_interrupt_and_cover_voice_events(self):
        voice_events: list[tuple[str, dict]] = []
        bubble_shown: list[str] = []
        bubble_visible = [False]

        class _FakeMonitor:
            def __init__(self, _parent=None):
                self.state = "playing"
                self.track = TrackInfo("", 0.0, 0.0)
                self.playback_changed = MagicMock()
                self.track_changed = MagicMock()

            def start(self):
                pass

            def stop(self):
                pass

        class _FakeControls:
            def __init__(self, _parent=None):
                self.capabilities = set()
                self.capabilities_changed = MagicMock()
                self.volume_changed = MagicMock()
                self.failed = MagicMock()

            def close(self):
                pass

        class _FakePlaylist:
            def __init__(self, _parent=None):
                self.finished = MagicMock()

            def close(self):
                pass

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
                bubble=SimpleNamespace(
                    isVisible=lambda: bubble_visible[0],
                    say=lambda text, _s=6, animate_mouth=False: (bubble_shown.append(text), bubble_visible.__setitem__(0, True)),
                ),
            ),
            local_now=lambda: datetime(2026, 12, 8, 20, 0),
            play_voice_event=lambda cat, **kw: (voice_events.append((cat, kw)), True)[1],
        )
        mc = MusicCoordinator(
            ctrl,
            monitor_cls=_FakeMonitor,
            controls_cls=_FakeControls,
            playlist_cls=_FakePlaylist,
        )
        self.addCleanup(mc.shutdown)

        # 1) 外部听歌命中经典 V 家曲目「千本樱」-> 弹出温柔粉丝向气泡
        mc.on_track_changed(TrackInfo("千本樱 (feat. 初音ミク)", 1.0, 240.0, 1.0))
        self.assertEqual(len(bubble_shown), 1)
        self.assertIn("千本樱", bubble_shown[-1])

        # 2) 正在对话（bridge.busy=True）或已有气泡可见时绝不打断
        mc.vocaloid_eggs.reset_cooldowns()
        bubble_visible[0] = True
        mc.on_track_changed(TrackInfo("深海少女", 1.0, 210.0, 1.0))
        self.assertEqual(len(bubble_shown), 1, "已有气泡显示时严禁打断覆盖")

        bubble_visible[0] = False
        ctrl.bridge.busy = True
        mc.on_track_changed(TrackInfo("深海少女", 2.0, 210.0, 1.0))
        self.assertEqual(len(bubble_shown), 1, "正在对话生成时严禁打断")
        ctrl.bridge.busy = False

        # 3) 本地翻唱播放命中经典曲目（且不触发旧冷却后）同样轻柔冒泡
        mc.vocaloid_eggs.reset_cooldowns()
        fake_mgr = SimpleNamespace(
            store=SimpleNamespace(record_play=lambda _id: None),
            library_changed=SimpleNamespace(emit=lambda: None),
            submit_cover_async=lambda *a, **kw: (True, ""),
        )
        mc.cover_manager = fake_mgr
        mc._cover_player = SimpleNamespace(
            begin_stream=lambda volume=65: 1,
            enqueue_pcm=lambda *a, **kw: None,
            stop=lambda: None,
            close=lambda: None,
        )
        fake_track = SimpleNamespace(id="c1", title="Tell Your World", artist="livetune", duration_sec=3.0)
        fake_clip = SimpleNamespace(duration=3.0, envelope=(0.5,), width_envelope=())
        mc._start_decoded_cover(1, fake_track, fake_clip, ())
        self.assertEqual(len(bubble_shown), 2)
        self.assertIn("Tell Your World", bubble_shown[-1])

        # 4) Wave 2 翻唱语音事件挂接：提交练歌 -> sing_cover_start；练会完成 -> sing_cover_ready
        mc._submit_cover_payload({"audio_path": "a.wav", "title": "千本樱", "artist": "Miku"})
        mc._on_cover_job_finished(SimpleNamespace(title="千本樱"))
        cats = [cat for cat, _ in voice_events]
        self.assertIn("sing_cover_start", cats)
        self.assertIn("sing_cover_ready", cats)
        for cat, kw in voice_events:
            if cat in ("sing_cover_start", "sing_cover_ready"):
                self.assertTrue(kw.get("allow_in_sing"))


if __name__ == "__main__":
    unittest.main()

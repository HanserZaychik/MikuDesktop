"""v3.2 Wave 2B/W2-C 专项测试：72 句离线初音语音包完整性、Media Foundation 解码质检与新事件接线。"""
from __future__ import annotations

from array import array
from collections import Counter
import json
import math
import os
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

import native_audio
from settings_store import Store
import voice_engine
from voice_engine import (
    EVENT_CATEGORY_ALIASES,
    EVENT_CATEGORY_FALLBACKS,
    EVENT_COOLDOWNS,
    EVENT_HIGH_PRIORITY_CATEGORIES,
    EVENT_VOLUME_SCALE,
    VOICE_EVENT_COOLDOWNS,
    VoiceManager,
    VoicePackCatalog,
)

PACK_DIR = ROOT / "assets" / "voice_pack"
MANIFEST_PATH = PACK_DIR / "manifest.json"

LEGACY_CATEGORY_COUNTS: dict[str, int] = {
    "greeting_morning": 3,
    "greeting_afternoon": 3,
    "greeting_evening": 3,
    "greeting_night": 3,
    "headpat": 4,
    "headpat_triple": 3,
    "gift_candy": 2,
    "gift_daifuku": 2,
    "gift_leek": 2,
    "pomodoro_focus_done": 4,
    "pomodoro_break_done": 2,
    "daily_lot_great": 3,
    "daily_lot_normal": 2,
    "music_switch": 3,
    "break_reminder": 3,
    "milestone": 3,
}

NEW_V32_CATEGORY_COUNTS: dict[str, int] = {
    "gift_rice": 3,
    "window_sit": 3,
    "low_battery": 2,
    "cpu_hot": 2,
    "weekly_letter": 3,
    "codex_unlock": 2,
    "daily_lot_best": 1,
    "sing_cover_start": 1,
    "sing_cover_ready": 2,
    "focus_todo_done": 2,
    "weather_rain_indoor": 2,
    "agenda_reminder": 2,
    "birthday_greeting": 2,
}

ALL_EXPECTED_CATEGORY_COUNTS: dict[str, int] = {
    **LEGACY_CATEGORY_COUNTS,
    **NEW_V32_CATEGORY_COUNTS,
}


class VoicePack72AssetIntegrityTests(unittest.TestCase):
    """校验 72 句语音包清单、文件存在性、总包体积上限与原生音频解码质检。"""

    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8-sig"))
        cls.items = cls.manifest.get("items") or []

    def test_manifest_has_exact_72_clips_and_all_29_categories_counts(self):
        self.assertEqual(self.manifest.get("clip_count"), 72)
        self.assertEqual(len(self.items), 72)
        self.assertEqual(self.manifest.get("model"), "Miku_Cute_Hybrid_v2ProPlus")

        ids = [str(it.get("id") or "") for it in self.items]
        files = [str(it.get("file") or "") for it in self.items]
        self.assertEqual(len(set(ids)), 72, "所有 clip id 必须唯一")
        self.assertEqual(len(set(files)), 72, "所有音频文件名必须唯一")

        counts = Counter(str(it.get("category") or "") for it in self.items)
        self.assertEqual(sum(LEGACY_CATEGORY_COUNTS.values()), 45)
        self.assertEqual(sum(NEW_V32_CATEGORY_COUNTS.values()), 27)
        self.assertEqual(dict(counts), ALL_EXPECTED_CATEGORY_COUNTS)

        for it in self.items:
            self.assertTrue(str(it.get("text") or "").strip(), f"台词不能为空: {it}")
            self.assertGreater(float(it.get("duration_s") or 0.0), 0.7, f"时长元数据异常: {it}")

    def test_all_72_mp3_files_exist_nonempty_and_within_size_budget(self):
        legacy_bytes = 0
        new_bytes = 0
        for it in self.items:
            p = PACK_DIR / str(it["file"])
            self.assertTrue(p.is_file(), f"缺少音频文件: {p}")
            sz = p.stat().st_size
            self.assertGreaterEqual(sz, 8192, f"音频文件过小疑似损坏: {p.name} ({sz} bytes)")
            if str(it["category"]) in NEW_V32_CATEGORY_COUNTS:
                new_bytes += sz
            else:
                legacy_bytes += sz

        total_bytes = legacy_bytes + new_bytes
        total_mb = total_bytes / (1024 * 1024)
        new_mb = new_bytes / (1024 * 1024)
        self.assertLessEqual(total_mb, 4.2, f"整包 72 句体积 {total_mb:.2f} MB 超出 4.2 MB 上限")
        self.assertGreaterEqual(new_mb, 0.85, f"新增 27 句体积 {new_mb:.2f} MB 异常偏小")
        self.assertLessEqual(new_mb, 1.80, f"新增 27 句体积 {new_mb:.2f} MB 异常偏大")

        manifest_kb = float(self.manifest.get("total_size_kb") or 0.0)
        actual_kb = total_bytes / 1024.0
        self.assertAlmostEqual(manifest_kb, actual_kb, delta=2.0, msg="manifest total_size_kb 应与磁盘实际字节一致")

    @unittest.skipUnless(native_audio.IS_WINDOWS, "Media Foundation MP3 解码校验需在 Windows 下运行")
    def test_all_72_mp3_decode_pcm_duration_format_and_not_silent(self):
        for it in self.items:
            p = PACK_DIR / str(it["file"])
            cat = str(it["category"])
            clip = native_audio.decode_audio_to_pcm(p, extract_envelope=False)
            self.assertIsNotNone(clip, f"Media Foundation 无法解码: {p.name}")
            self.assertEqual(clip.sample_rate, 32000, f"采样率应为 32000 Hz: {p.name}")
            self.assertEqual(clip.channels, 1, f"声道数应为单声道 mono: {p.name}")
            self.assertGreaterEqual(clip.duration, 0.7, f"有效时长过短: {p.name} ({clip.duration:.2f}s)")
            self.assertLessEqual(clip.duration, 8.0, f"有效时长过长: {p.name} ({clip.duration:.2f}s)")
            if cat in NEW_V32_CATEGORY_COUNTS:
                self.assertGreaterEqual(clip.duration, 1.0, f"新增语音时长应 >=1.0s: {p.name} ({clip.duration:.2f}s)")
                self.assertLessEqual(clip.duration, 6.5, f"新增语音时长应 <=6.5s: {p.name} ({clip.duration:.2f}s)")

            samples = array("h")
            samples.frombytes(clip.pcm)
            if sys.byteorder != "little":
                samples.byteswap()
            self.assertGreater(len(samples), 0, f"PCM 样本为空: {p.name}")
            peak = max(abs(s) for s in samples) / 32768.0
            rms = math.sqrt(sum((s / 32768.0) ** 2 for s in samples) / len(samples))
            self.assertGreaterEqual(peak, 0.20, f"疑似静音或音量极低(peak={peak:.3f}): {p.name}")
            self.assertGreaterEqual(rms, 0.03, f"有效响度过低(rms={rms:.4f}): {p.name}")


class VoicePack72CatalogAndManagerTests(unittest.TestCase):
    """校验 29 类别目录抽取、冷却/高优先级/音量缩放、原生命中与降级回退。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_manager(self, assets_dir: Path | None = None, volume: int = 80):
        tmp = tempfile.TemporaryDirectory(prefix="miku-v32-vp72-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        store = Store(root / "data")
        store.settings.update(volume=volume, voice_pack_enabled=True)
        played: list[dict] = []

        def _play_voice(path, *, allow_in_focus=False, allow_in_sing=False, force_preview=False, volume=None):
            played.append(
                {
                    "path": str(path),
                    "name": Path(path).name,
                    "allow_in_focus": allow_in_focus,
                    "allow_in_sing": allow_in_sing,
                    "force_preview": force_preview,
                    "volume": volume,
                }
            )
            return 2.0

        ctrl = SimpleNamespace(
            store=store,
            closing=False,
            paused=False,
            manual_hidden=False,
            speech_suppressed=False,
            active_mode="normal",
            unsolicited_allowed=lambda: True,
            play_voice=_play_voice,
            played=played,
        )
        mgr = VoiceManager(ctrl, assets_dir=assets_dir or (ROOT / "assets"))
        self.addCleanup(mgr.close)
        return ctrl, mgr

    def test_catalog_picks_all_29_categories_and_avoids_consecutive_repeats(self):
        cat = VoicePackCatalog(PACK_DIR)
        self.assertEqual(set(cat.categories()), set(ALL_EXPECTED_CATEGORY_COUNTS.keys()))
        rng = random.Random(20261208)

        for category, expected_cnt in ALL_EXPECTED_CATEGORY_COUNTS.items():
            self.assertTrue(cat.has_clips(category), f"目录缺少分类: {category}")
            picks = [cat.pick(category, rng=rng) for _ in range(6)]
            self.assertTrue(all(p is not None and p["abs_path"].is_file() for p in picks))
            if expected_cnt >= 2:
                for prev, curr in zip(picks, picks[1:]):
                    self.assertNotEqual(prev["id"], curr["id"], f"多条分类 {category} 不应连续重复")

    def test_new_categories_play_native_clips_cooldowns_volume_scale_and_aliases(self):
        self.assertIs(VOICE_EVENT_COOLDOWNS, EVENT_COOLDOWNS)
        for cat in ALL_EXPECTED_CATEGORY_COUNTS:
            self.assertIn(cat, EVENT_COOLDOWNS, f"EVENT_COOLDOWNS 缺少分类: {cat}")
            self.assertGreater(EVENT_COOLDOWNS[cat], 0.0)

        ctrl, mgr = self._make_manager(volume=80)
        ts = 100.0
        for category in NEW_V32_CATEGORY_COUNTS:
            ts += 5.0
            ok = mgr.play_event(category, now=ts)
            self.assertTrue(ok, f"新增事件类别 {category} 应可成功播放")
            last = ctrl.played[-1]
            self.assertTrue(
                last["name"].startswith(f"{category}_"),
                f"{category} 应命中自身原生语音，实得 {last['name']}",
            )
            # 校验音量缩放（若配置）
            expected_scale = EVENT_VOLUME_SCALE.get(category)
            if expected_scale is not None:
                self.assertEqual(last["volume"], max(1, min(100, round(80 * expected_scale))))
            else:
                self.assertIsNone(last["volume"])

            # 同类别在冷却期内被拦截，冷却后恢复
            cd = EVENT_COOLDOWNS[category]
            self.assertFalse(mgr.play_event(category, now=ts + cd * 0.5), f"{category} 冷却期内应被拦截")
            ts += cd + 1.0
            self.assertTrue(mgr.play_event(category, now=ts), f"{category} 冷却结束后应可再次播放")

        # 单独校验 agenda_reminder 直接命中自身原生音频且突破 1s 普通防抖
        self.assertTrue(mgr.play_event("gift_rice", now=2000.0))
        self.assertTrue(ctrl.played[-1]["name"].startswith("gift_rice_"))
        self.assertTrue(mgr.play_event("agenda_reminder", now=2000.2))
        self.assertTrue(ctrl.played[-1]["name"].startswith("agenda_reminder_"))

        # 校验高优先级新事件可突破 1.0s 全局普通防抖
        for hi_cat in ("codex_unlock", "daily_lot_best", "focus_todo_done", "sing_cover_ready", "weekly_letter", "birthday_greeting"):
            self.assertIn(hi_cat, EVENT_HIGH_PRIORITY_CATEGORIES)
        self.assertTrue(mgr.play_event("window_sit", now=3000.0))
        self.assertFalse(mgr.play_event("low_battery", now=3000.3), "普通优先级事件应受 1.0s 全局防抖约束")
        self.assertTrue(mgr.play_event("codex_unlock", now=3000.3), "高优先级事件 codex_unlock 应突破 1.0s 全局防抖")

        # 校验类别别名规范化（共用目标类别冷却）
        self.assertEqual(EVENT_CATEGORY_ALIASES.get("rain_indoor"), "weather_rain_indoor")
        self.assertTrue(mgr.play_event("rain_indoor", now=5000.0))
        self.assertTrue(ctrl.played[-1]["name"].startswith("weather_rain_indoor_"))
        self.assertFalse(mgr.play_event("weather_rain_indoor", now=5010.0), "别名应与规范类别共享冷却状态")

    def test_slim_pack_falls_back_gracefully_when_new_clip_missing(self):
        with tempfile.TemporaryDirectory(prefix="miku-slim-pack-") as tmp:
            assets_dir = Path(tmp) / "assets"
            pack_dir = assets_dir / "voice_pack"
            pack_dir.mkdir(parents=True)
            wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
            (pack_dir / "break_reminder_01.wav").write_bytes(wav_bytes)
            (pack_dir / "daily_lot_great_01.wav").write_bytes(wav_bytes)
            manifest = {
                "version": "2.6",
                "items": [
                    {"id": "br_1", "category": "break_reminder", "file": "break_reminder_01.wav", "duration_s": 2.0},
                    {"id": "lg_1", "category": "daily_lot_great", "file": "daily_lot_great_01.wav", "duration_s": 2.0},
                ],
            }
            (pack_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            ctrl, mgr = self._make_manager(assets_dir=assets_dir)
            self.assertTrue(mgr.play_event("agenda_reminder", now=10.0))
            self.assertEqual(ctrl.played[-1]["name"], "break_reminder_01.wav")
            self.assertTrue(mgr.play_event("daily_lot_best", now=20.0))
            self.assertEqual(ctrl.played[-1]["name"], "daily_lot_great_01.wav")

    def test_voice_engine_line_budget_and_reexports(self):
        ve_lines = len((ROOT / "voice_engine.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(ve_lines, 1000, f"voice_engine.py 当前 {ve_lines} 行，必须 < 1000 行")
        for sym in ("VOICE_EVENT_COOLDOWNS", "EVENT_COOLDOWNS", "EVENT_VOLUME_SCALE", "EVENT_CATEGORY_ALIASES", "EVENT_CATEGORY_FALLBACKS"):
            self.assertTrue(hasattr(voice_engine, sym), f"voice_engine 缺少重导出符号: {sym}")


if __name__ == "__main__":
    unittest.main()

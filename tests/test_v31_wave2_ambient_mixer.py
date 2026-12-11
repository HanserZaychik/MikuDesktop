"""v3.1 波次 2A 单元测试：专注白噪音 28s 长循环 5 轨、多轨混音调音台、随机氛围淡入淡出、native_audio 与 UI 零溢出。"""
from __future__ import annotations

import array
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ambient_sound
from ambient_sound import (
    AMBIENT_LABELS,
    AMBIENT_TRACKS,
    DEFAULT_AMBIENT_MIX,
    DEFAULT_AMBIENT_PRESETS,
    TRACK_LABELS,
    AmbientSoundController,
    _is_legacy_6s_wav,
    _synthesize_samples,
    ensure_ambient_wav,
    normalize_ambient_mix,
    normalize_ambient_presets,
)
from chat_actions import (
    VALID_AMBIENT_MODES,
    describe_proposal,
    detect_ambient_intent,
    validate_action_proposal,
)
import native
import native_audio
from settings_store import AMBIENT_MODES, DEFAULTS, Store

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from focus_mini_bar import FocusMiniBar
    from focus_timer import FocusDialog, Pomodoro
    import main
    from scene_mode_manager import SceneModeManager


class _RecordingVoicePlayer:
    """线程安全的假播放器，记录别名、起播、音量轨迹与停止/关闭状态。"""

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
            on_result(True, 28.0)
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


def _write_test_wav(path: Path, sample_rate: int, nframes: int, value: int = 120):
    path.parent.mkdir(parents=True, exist_ok=True)
    samples = array.array("h", [value] * nframes)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())


class AmbientSynthesisAndCacheTests(unittest.TestCase):
    """测试 28s @ 16kHz 5 轨合成质量、取消响应与旧 6s 缓存升级策略。"""

    def test_5_tracks_synthesize_28s_16khz_seamless_and_cancellable(self):
        self.assertEqual(len(AMBIENT_LABELS), 9)
        self.assertEqual(AMBIENT_TRACKS, ("rain", "wind", "study", "fireplace", "night"))
        self.assertEqual(set(TRACK_LABELS.keys()), set(AMBIENT_TRACKS))
        expected_frames = int(16000 * 28.0)

        cancel_now = threading.Event()
        cancel_now.set()
        for kind in AMBIENT_TRACKS:
            with self.subTest(kind=kind):
                # 已置位取消事件立刻返回 None
                self.assertIsNone(_synthesize_samples(kind, cancel_event=cancel_now))

                samples = _synthesize_samples(kind)
                self.assertIsNotNone(samples)
                self.assertEqual(len(samples), expected_frames)

                peak = max(abs(s) for s in samples)
                self.assertGreater(peak, 200, f"{kind} 信号过弱接近静音")
                self.assertLessEqual(peak, int(0.92 * 32767) + 2, f"{kind} 超出限幅红线")

                # 头尾衔接跳变检查：等功率交叉淡化后 samples[-1] -> samples[0] 连续无爆音台阶
                seam_jump = abs(samples[-1] - samples[0])
                self.assertLess(
                    seam_jump,
                    4500,
                    f"{kind} 首尾衔接跳变过大: last={samples[-1]}, first={samples[0]}",
                )

    def test_legacy_6s_cache_auto_upgrades_while_2048_mock_passes_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. 老版 22050Hz × 6s (132300 帧) 缓存应被精准识别并重建
            legacy_rain = tmp_path / "ambient_cache" / "rain_v1.wav"
            _write_test_wav(legacy_rain, 22050, 132300, value=100)
            self.assertTrue(_is_legacy_6s_wav(legacy_rain))

            synth_calls = []

            def fast_28s_synth(kind, cancel_event=None):
                synth_calls.append(kind)
                return array.array("h", [180] * (16000 * 28))

            with patch.object(ambient_sound, "_synthesize_samples", side_effect=fast_28s_synth):
                upgraded = ensure_ambient_wav(tmp_path, "rain")
            self.assertEqual(upgraded, legacy_rain)
            self.assertEqual(synth_calls, ["rain"])
            self.assertFalse(_is_legacy_6s_wav(legacy_rain))
            self.assertTrue((tmp_path / "ambient_cache" / ".longloop_v2").is_file())
            with wave.open(str(legacy_rain), "rb") as wf:
                self.assertEqual(wf.getframerate(), 16000)
                self.assertEqual(wf.getnframes(), 16000 * 28)

            # 2. 单测 2048 帧 mock 文件（无论 16000Hz 还是 22050Hz）不被误判为旧 6s 缓存，直接放行
            mock_study = tmp_path / "ambient_cache" / "study_v1.wav"
            _write_test_wav(mock_study, 22050, 2048, value=256)
            self.assertFalse(_is_legacy_6s_wav(mock_study))
            synth_calls.clear()
            with patch.object(ambient_sound, "_synthesize_samples", side_effect=fast_28s_synth):
                kept = ensure_ambient_wav(tmp_path, "study")
            self.assertEqual(kept, mock_study)
            self.assertEqual(synth_calls, [], "2048 帧 mock 文件应直接放行，绝不触发重建")


class NativeAudioRepeatEnvelopeTests(unittest.TestCase):
    """测试 native_audio repeat=True 跳过耗时的 30fps RMS 包络提取。"""

    def test_decode_audio_to_pcm_and_resolve_item_clip_skip_envelope_for_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "loop_test.wav"
            _write_test_wav(wav_path, 16000, 3200, value=6000)

            with patch.object(
                native_audio,
                "extract_rms_envelope",
                wraps=native_audio.extract_rms_envelope,
            ) as mock_rms:
                clip_no_env = native_audio.decode_audio_to_pcm(wav_path, extract_envelope=False)
                self.assertIsNotNone(clip_no_env)
                self.assertEqual(clip_no_env.envelope, ())
                self.assertEqual(mock_rms.call_count, 0)

                clip_with_env = native_audio.decode_audio_to_pcm(wav_path)
                self.assertIsNotNone(clip_with_env)
                self.assertGreater(len(clip_with_env.envelope), 0)
                self.assertEqual(mock_rms.call_count, 1)

            # 验证 NativeAudioPlayer._resolve_item_clip 对 repeat=True / False 的差异化调用
            player = native_audio.NativeAudioPlayer(name="test_env_skip", enabled=False)
            self.addCleanup(player.close)
            with patch.object(
                native_audio,
                "extract_rms_envelope",
                wraps=native_audio.extract_rms_envelope,
            ) as mock_rms:
                repeat_item = native_audio._QueueItem(
                    kind="file", gen=1, payload=wav_path, volume=40, vol_gen=1, repeat=True
                )
                clip_rep = player._resolve_item_clip(repeat_item)
                self.assertIsNotNone(clip_rep)
                self.assertEqual(clip_rep.envelope, ())
                self.assertEqual(mock_rms.call_count, 0)

                once_item = native_audio._QueueItem(
                    kind="file", gen=1, payload=wav_path, volume=40, vol_gen=1, repeat=False
                )
                clip_once = player._resolve_item_clip(once_item)
                self.assertIsNotNone(clip_once)
                self.assertGreater(len(clip_once.envelope), 0)
                self.assertEqual(mock_rms.call_count, 1)


class AmbientMixerAndRandomControllerTests(unittest.TestCase):
    """测试多轨并发混音、独立推子热调、总音量联动、随机氛围交叉淡入淡出与彻底清理。"""

    def test_mixer_multitrack_concurrent_faders_master_volume_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            created: dict[str, _RecordingVoicePlayer] = {}

            def make_player(alias_prefix="miku_ambient_"):
                pl = _RecordingVoicePlayer(alias_prefix=alias_prefix)
                created[alias_prefix] = pl
                return pl

            def fast_synth(kind, cancel_event=None):
                return array.array("h", [200] * 2048)

            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", side_effect=make_player), \
                    patch.object(ambient_sound, "_synthesize_samples", side_effect=fast_synth):
                ctrl = AmbientSoundController(Path(tmp))
                self.addCleanup(ctrl.close)

                mix1 = {"rain": 60, "wind": 0, "study": 40, "fireplace": 80, "night": 0}
                self.assertTrue(ctrl.sync(True, "mixer", 50, mix=mix1))
                self.assertTrue(ctrl.wait_idle(timeout=4.0))

                self.assertEqual(ctrl.playing_kind, "mixer")
                self.assertIn("miku_ambient_rain_", created)
                self.assertIn("miku_ambient_study_", created)
                self.assertIn("miku_ambient_fireplace_", created)
                self.assertNotIn("miku_ambient_wind_", created)
                self.assertNotIn("miku_ambient_night_", created)

                # 验证有效音量 = round(50 * pct / 100)
                self.assertEqual(created["miku_ambient_rain_"].plays[-1][1], 30)
                self.assertEqual(created["miku_ambient_study_"].plays[-1][1], 20)
                self.assertEqual(created["miku_ambient_fireplace_"].plays[-1][1], 40)
                self.assertEqual(ctrl.active_tracks_summary(), "轻雨 60% · 书页 40% · 暖炉 80%")

                # 热调推子：rain 60->80（热 set_volume 无重启）、fireplace 80->0（立即停播）、night 0->50（新轨起播）
                mix2 = {"rain": 80, "wind": 0, "study": 40, "fireplace": 0, "night": 50}
                self.assertTrue(ctrl.sync(True, "mixer", 50, mix=mix2))
                self.assertTrue(ctrl.wait_idle(timeout=4.0))

                self.assertEqual(len(created["miku_ambient_rain_"].plays), 1)
                self.assertEqual(created["miku_ambient_rain_"].volumes[-1], 40)
                self.assertEqual(len(created["miku_ambient_study_"].plays), 1)
                self.assertGreaterEqual(created["miku_ambient_fireplace_"].stops, 1)
                self.assertFalse(created["miku_ambient_fireplace_"].playing)
                self.assertIn("miku_ambient_night_", created)
                self.assertEqual(created["miku_ambient_night_"].plays[-1][1], 25)

                # 总音量热联动：50 -> 100
                self.assertTrue(ctrl.set_volume(100))
                self.assertEqual(created["miku_ambient_rain_"].volumes[-1], 80)
                self.assertEqual(created["miku_ambient_study_"].volumes[-1], 40)
                self.assertEqual(created["miku_ambient_night_"].volumes[-1], 50)

                # 全部拉 0 -> 自动停止
                self.assertFalse(
                    ctrl.sync(True, "mixer", 100, mix={"rain": 0, "wind": 0, "study": 0, "fireplace": 0, "night": 0})
                )
                self.assertEqual(ctrl.playing_kind, "")

                # 重新开启后再 close()，全部槽位关闭且后台彻底收敛
                self.assertTrue(ctrl.sync(True, "mixer", 60, mix=DEFAULT_AMBIENT_MIX))
                self.assertTrue(ctrl.wait_idle(timeout=4.0))
                ctrl.close()
                self.assertTrue(ctrl.wait_idle(timeout=1.0))
                self.assertEqual(ctrl.playing_kind, "")
                self.assertTrue(all(pl.closed for pl in created.values()))

    def test_random_atmosphere_crossfade_timeout_rotation_and_cancel_on_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 预生成 5 轨轻量缓存，加速淡入淡出测试
            for k in AMBIENT_TRACKS:
                _write_test_wav(Path(tmp) / "ambient_cache" / f"{k}_v1.wav", 16000, 2048, value=160)

            created: dict[str, _RecordingVoicePlayer] = {}

            def make_player(alias_prefix="miku_ambient_"):
                pl = _RecordingVoicePlayer(alias_prefix=alias_prefix)
                created[alias_prefix] = pl
                return pl

            now = [100.0]
            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", side_effect=make_player):
                ctrl = AmbientSoundController(
                    Path(tmp),
                    random_rotate_seconds=240.0,
                    fade_steps=6,
                    fade_step_delay=0.01,
                    rng=random.Random(7),
                    clock=lambda: now[0],
                )
                self.addCleanup(ctrl.close)

                self.assertTrue(ctrl.sync(True, "random", 60))
                self.assertTrue(ctrl.wait_idle(timeout=3.0))
                self.assertEqual(ctrl.playing_kind, "random")
                first_tracks = ctrl.current_random_tracks()
                self.assertGreaterEqual(len(first_tracks), 1)
                self.assertTrue(ctrl.active_tracks_summary().startswith("随机 · "))

                # 超过 240s 后再次 sync 自动触发交叉淡入淡出轮换至不同组合
                now[0] += 245.0
                self.assertTrue(ctrl.sync(True, "random", 60))
                self.assertTrue(ctrl.wait_idle(timeout=3.0))
                second_tracks = ctrl.current_random_tracks()
                self.assertNotEqual(second_tracks, first_tracks, "随机氛围轮换后应与上次组合不同")

                # 校验退场轨曾平滑淡出且最终停止，新增轨从 0 静音起播并平滑淡入
                departed = set(first_tracks) - set(second_tracks)
                entered = set(second_tracks) - set(first_tracks)
                for k in departed:
                    pl = created[f"miku_ambient_{k}_"]
                    self.assertGreaterEqual(len(pl.volumes), 2)
                    self.assertGreater(pl.volumes[0], pl.volumes[-1])
                    self.assertFalse(pl.playing)
                for k in entered:
                    pl = created[f"miku_ambient_{k}_"]
                    self.assertEqual(pl.plays[-1][1], 0, "新增轨应从 0 音量静音起播再淡入")
                    self.assertGreaterEqual(len(pl.volumes), 2)
                    self.assertGreater(pl.volumes[-1], pl.volumes[0])
                    self.assertTrue(pl.playing)

                # 在慢速淡入淡出中途调用 stop() 应毫秒级取消，绝不阻塞
                ctrl._fade_step_delay = 0.25
                self.assertTrue(ctrl.rotate_random(crossfade=True))
                t0 = time.monotonic()
                ctrl.stop()
                self.assertTrue(ctrl.wait_idle(timeout=1.0))
                self.assertLess(time.monotonic() - t0, 0.35)
                self.assertEqual(ctrl.playing_kind, "")


class SettingsStoreAmbientPersistenceTests(unittest.TestCase):
    """测试 settings_store 新字段持久化、旧配置升级与异常输入归一化。"""

    def test_store_persists_new_modes_mix_presets_and_normalizes_bad_inputs(self):
        self.assertEqual(
            AMBIENT_MODES,
            ("off", "rain", "wind", "study", "fireplace", "night", "auto_weather", "random", "mixer"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. 旧版 settings.json（无 focus_ambient_mix / presets）无缝升级
            (root / "settings.json").write_text(
                json.dumps({"focus_ambient": "rain", "focus_ambient_volume": 45}, ensure_ascii=False),
                encoding="utf-8",
            )
            store = Store(root)
            self.assertEqual(store.settings["focus_ambient"], "rain")
            self.assertEqual(store.settings["focus_ambient_mix"], DEFAULT_AMBIENT_MIX)
            self.assertEqual(len(store.settings["focus_ambient_presets"]), 3)
            # 确认深拷贝隔离，不污染全局 DEFAULTS
            store.settings["focus_ambient_mix"]["rain"] = 99
            self.assertEqual(DEFAULTS["focus_ambient_mix"]["rain"], 60)

            # 2. 更新非法值与越界值，验证严格归一化
            store.update(
                {
                    "focus_ambient": "mixer",
                    "focus_ambient_mix": {"rain": 150, "wind": -10, "study": True, "fireplace": "42", "night": "bad"},
                    "focus_ambient_presets": [
                        {"name": "  我的深夜   配方  ", "mix": {"rain": 80, "night": 50}},
                        {"name": "我的深夜 配方", "mix": {"wind": 90}},  # 重名去重
                        "invalid-entry",
                    ],
                },
                save=True,
            )
            reloaded = Store(root)
            self.assertEqual(reloaded.settings["focus_ambient"], "mixer")
            self.assertEqual(
                reloaded.settings["focus_ambient_mix"],
                {"rain": 100, "wind": 0, "study": 0, "fireplace": 42, "night": 0},
            )
            self.assertEqual(len(reloaded.settings["focus_ambient_presets"]), 1)
            self.assertEqual(reloaded.settings["focus_ambient_presets"][0]["name"], "我的深夜 配方")
            self.assertEqual(reloaded.settings["focus_ambient_presets"][0]["mix"]["rain"], 80)

            # 3. 损坏配置恢复为默认，不崩溃
            (root / "settings.json").write_text(
                json.dumps(
                    {
                        "focus_ambient": "unknown_mode",
                        "focus_ambient_mix": "not-a-dict",
                        "focus_ambient_presets": [],
                    }
                ),
                encoding="utf-8",
            )
            repaired = Store(root)
            self.assertEqual(repaired.settings["focus_ambient"], "off")
            self.assertEqual(repaired.settings["focus_ambient_mix"], DEFAULT_AMBIENT_MIX)
            self.assertEqual(repaired.settings["focus_ambient_presets"], DEFAULT_AMBIENT_PRESETS)
            self.assertEqual(normalize_ambient_mix({"bad": 1}), DEFAULT_AMBIENT_MIX)
            self.assertEqual(len(normalize_ambient_presets(None)), 3)


class ChatActionsAmbientIntentTests(unittest.TestCase):
    """测试 chat_actions 新增 4 种白噪音自然语言识别与防误触发。"""

    def test_new_and_legacy_ambient_intents_and_negative_cases(self):
        self.assertTrue({"fireplace", "night", "random", "mixer"} <= VALID_AMBIENT_MODES)

        positive_cases = (
            ("放点暖炉白噪音", "fireplace"),
            ("听听壁炉柴火声", "fireplace"),
            ("来点篝火声", "fireplace"),
            ("打开夏夜虫鸣", "night"),
            ("放点蝉鸣白噪音", "night"),
            ("听一下蛐蛐声", "night"),
            ("来个随机白噪音", "random"),
            ("打开随机环境音", "random"),
            ("随便放点白噪音", "random"),
            ("打开多轨白噪音", "mixer"),
            ("切到调音台白噪音", "mixer"),
            # 既有模式回归
            ("放点雨声白噪音", "rain"),
            ("开微风白噪音", "wind"),
            ("打开书房白噪音", "study"),
            ("白噪音跟随天气", "auto_weather"),
            ("关掉雨声吧", "off"),
            ("关掉暖炉声", "off"),
        )
        for text, expected_mode in positive_cases:
            with self.subTest(text=text):
                prop = detect_ambient_intent(text)
                self.assertEqual(prop, {"type": "play_ambient", "mode": expected_mode})
                self.assertEqual(validate_action_proposal(prop), prop)
                title, detail, btn = describe_proposal(prop)
                self.assertTrue(all((title, detail, btn)))

        # 普通闲聊绝不误触发
        for chatter in (
            "外面下雨了，记得带伞",
            "今天风好大呀",
            "冬天烤壁炉好暖和",
            "夏夜的星星真好看",
            "外面的蝉鸣有点吵",
            "刚才看到一台专业调音台",
            "随便聊聊吧",
        ):
            with self.subTest(chatter=chatter):
                self.assertIsNone(detect_ambient_intent(chatter))


@unittest.skipUnless(HAS_QT, "Run with the MikuDesktop virtual environment for Qt checks")
class FocusDialogMixerAndPanelLayoutTests(unittest.TestCase):
    """测试 FocusDialog 折叠调音台、配方读写、FocusMiniBar 摘要与设置面板零溢出红线。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def test_focus_dialog_collapsible_mixer_presets_signals_and_wheel_guard(self):
        timer = Pomodoro(clock=lambda: 100.0)
        dlg = FocusDialog(timer, ambient_mode="off", ambient_volume=45)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        # 默认非 mixer 模式完全折叠，高度紧凑
        self.assertEqual(dlg.ambient_combo.count(), 9)
        self.assertFalse(dlg.mixer_card.isVisible())
        collapsed_h = dlg.height()

        # 全部 5 条轨道推子均挂载滚轮防误改守卫
        self.assertEqual(len(dlg.mixer_sliders), 5)
        for slider in dlg.mixer_sliders.values():
            self.assertTrue(bool(slider.property("_miku_no_wheel_guarded")))

        # 点击折叠按钮展开调音台
        dlg.mixer_toggle_button.click()
        self.app.processEvents()
        self.assertTrue(dlg.mixer_card.isVisible())
        self.assertGreater(dlg.height(), collapsed_h)

        # 应用第 2 套配方「林风炉火」：自动切入 mixer 并发射 ambient_changed + ambient_mix_changed
        amb_events = []
        mix_events = []
        preset_events = []
        dlg.ambient_changed.connect(lambda m, v: amb_events.append((m, v)))
        dlg.ambient_mix_changed.connect(mix_events.append)
        dlg.ambient_presets_changed.connect(preset_events.append)

        self.assertEqual(len(dlg.preset_buttons), 3)
        dlg.preset_buttons[1].click()
        self.app.processEvents()
        self.assertEqual(dlg.ambient_combo.currentData(), "mixer")
        self.assertEqual(amb_events[-1], ("mixer", 45))
        self.assertEqual(mix_events[-1], {"rain": 0, "wind": 50, "study": 0, "fireplace": 65, "night": 0})
        self.assertEqual(dlg.mixer_sliders["fireplace"].value(), 65)
        self.assertEqual(dlg.mixer_value_labels["fireplace"].text(), "65%")

        # 拖动推子并点击「存为当前配方」
        dlg.mixer_sliders["night"].setValue(30)
        self.app.processEvents()
        self.assertEqual(mix_events[-1]["night"], 30)

        dlg.save_preset_button.click()
        self.app.processEvents()
        self.assertEqual(len(preset_events), 1)
        self.assertEqual(preset_events[0][1]["name"], "林风炉火")
        self.assertEqual(preset_events[0][1]["mix"]["night"], 30)

        # 切回单轨模式自动收起调音台并恢复紧凑高度
        dlg.ambient_combo.setCurrentIndex(dlg.ambient_combo.findData("rain"))
        self.app.processEvents()
        self.assertFalse(dlg.mixer_card.isVisible())
        self.assertLessEqual(abs(dlg.height() - collapsed_h), 4)

        # 外部静默同步 set_ambient_mix 不触发回环信号
        before_mix_cnt = len(mix_events)
        dlg.set_ambient_mix({"rain": 15, "wind": 25, "study": 0, "fireplace": 0, "night": 45})
        self.assertEqual(len(mix_events), before_mix_cnt)
        self.assertEqual(dlg.mixer_sliders["night"].value(), 45)

    def test_scene_mode_manager_and_focus_mini_bar_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root)
            store.update({"focus_ambient": "random", "focus_ambient_volume": 55}, save=True)
            pomodoro = Pomodoro(clock=lambda: 100.0)
            amb = AmbientSoundController(root, rng=random.Random(11))
            self.addCleanup(amb.close)

            mini_bar = FocusMiniBar(None, pomodoro)
            self.addCleanup(mini_bar.close)

            saved_count = [0]
            controller = SimpleNamespace(
                closing=False,
                active_mode="focus",
                manual_hidden=False,
                speech_suppressed=False,
                locked_suppressed=False,
                store=store,
                pomodoro=pomodoro,
                ambient_sound=amb,
                ambience=SimpleNamespace(effect=lambda: ""),
                pet=SimpleNamespace(isVisible=lambda: True),
                focus_mini_bar=mini_bar,
                focus_dialog=None,
                local_now=lambda: datetime(2026, 11, 20, 14, 0),
                save_settings_safe=lambda: (saved_count.__setitem__(0, saved_count[0] + 1), store.save_settings()),
                panel=SimpleNamespace(status=SimpleNamespace(setText=lambda _t: None)),
            )
            mgr = SceneModeManager(controller)
            controller.sync_focus_ambient = mgr.sync_focus_ambient
            controller.set_focus_ambient = mgr.set_focus_ambient

            with patch.object(native, "IS_WINDOWS", False):
                pomodoro.start()
                mgr.sync_focus_ambient()
                self.assertEqual(amb.playing_kind, "random")
                self.assertEqual(mini_bar.ambient_button.text(), "随机")
                self.assertIn("随机 ·", mini_bar.ambient_button.toolTip())

                # 打开 FocusDialog 调配多轨并保存至 store
                mgr.open_focus_dialog()
                self.addCleanup(controller.focus_dialog.close)
                controller.focus_dialog.preset_buttons[0].click()
                self.app.processEvents()
                self.assertEqual(store.settings["focus_ambient"], "mixer")
                self.assertEqual(store.settings["focus_ambient_mix"]["rain"], 65)
                self.assertEqual(amb.playing_kind, "mixer")
                self.assertEqual(mini_bar.ambient_button.text(), "混音")
                self.assertIn("轻雨 65%", mini_bar.ambient_button.toolTip())

    def test_settings_panel_9_ambient_modes_zero_overflow_450x580_and_490x690_tab2(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(main.native, "IS_WINDOWS", False):
                args = SimpleNamespace(
                    data_dir=Path(tmp),
                    offline=True,
                    smoke_test=True,
                    show_panel=False,
                )
                c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
                c.tick_timer.stop()
                c.pet.timer.stop()
                try:
                    p = c.panel
                    p.tabs.setCurrentIndex(1)
                    p.show()
                    self.app.processEvents()

                    self.assertEqual(p.focus_ambient.count(), 9)
                    keys = [p.focus_ambient.itemData(i) for i in range(p.focus_ambient.count())]
                    self.assertEqual(tuple(keys), AMBIENT_MODES)

                    # 450x580 全 5 页签严格零水平溢出
                    p.resize(450, 580)
                    for tab_idx in range(p.settings_tabs.count()):
                        p.settings_tabs.setCurrentIndex(tab_idx)
                        self.app.processEvents()
                        scroll = p.settings_tabs.widget(tab_idx)
                        self.assertEqual(
                            scroll.horizontalScrollBar().maximum(),
                            0,
                            f"450x580 下设置 Tab {tab_idx} 出现水平溢出",
                        )

                    # 490x690 Tab 2（音乐白噪）严格零垂直溢出
                    p.resize(490, 690)
                    p.settings_tabs.setCurrentIndex(2)
                    self.app.processEvents()
                    self.assertEqual(
                        p.settings_tabs.widget(2).verticalScrollBar().maximum(),
                        0,
                        "490x690 下 Tab 2 出现垂直滚动条",
                    )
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


if __name__ == "__main__":
    unittest.main()

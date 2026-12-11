# -*- coding: utf-8 -*-
"""v3.2 Wave 1A 单元测试：win_com_utils 共用 COM 底座、native_audio 拆解门面穿透与离线烘焙脚本归位。"""
from __future__ import annotations

import ast
import ctypes
import io
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import uuid
import wave

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_core import win_com_utils
from miku_audio import audio_decoder, wave_player, wave_recorder, win_audio_abi
import audio_beat_meter
import native_audio
import sing_cover_capture


def _make_wav_bytes(sample_rate: int = 16000, frames: int = 1600, amp: int = 8000) -> bytes:
    samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)) for i in range(frames)]
    pcm = struct.pack(f"<{frames}h", *samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class ZeroPySide6BoundaryTests(unittest.TestCase):
    """验证 miku_core/win_com_utils 与 miku_audio/* 以及 native_audio 严格零 PySide6 依赖。"""

    TARGET_FILES = (
        ROOT / "miku_core" / "win_com_utils.py",
        ROOT / "miku_audio" / "win_audio_abi.py",
        ROOT / "miku_audio" / "audio_decoder.py",
        ROOT / "miku_audio" / "wave_player.py",
        ROOT / "miku_audio" / "wave_recorder.py",
        ROOT / "native_audio.py",
    )

    def test_ast_imports_have_zero_pyside6_or_numpy(self):
        for path in self.TARGET_FILES:
            with self.subTest(file=str(path.relative_to(ROOT))):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                imported: set[str] = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        imported.update(alias.name.split(".")[0] for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        imported.add(node.module.split(".")[0])
                self.assertNotIn("PySide6", imported)
                self.assertNotIn("numpy", imported)

    def test_clean_subprocess_import_loads_zero_pyside6(self):
        code = (
            "import sys; "
            "import miku_core.win_com_utils, "
            "miku_audio.win_audio_abi, "
            "miku_audio.audio_decoder, "
            "miku_audio.wave_player, "
            "miku_audio.wave_recorder, "
            "native_audio; "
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


class WinComUtilsTests(unittest.TestCase):
    """验证 GUID / WAVEFORMATEX / com_mta_scope / load_ole32 与下游模块去重复用。"""

    def test_guid_and_waveformat_abi_layout(self):
        guid_text = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
        g = win_com_utils.make_guid(guid_text)
        self.assertEqual(ctypes.sizeof(win_com_utils.GUID), 16)
        self.assertEqual(bytes(g), uuid.UUID(guid_text).bytes_le)

        self.assertEqual(ctypes.sizeof(win_com_utils.WAVEFORMATEX), 18)
        self.assertEqual(ctypes.sizeof(win_com_utils.WAVEFORMATEXTENSIBLE), 40)

        wfx = win_com_utils.WAVEFORMATEX(1, 2, 48000, 192000, 4, 16, 0)
        self.assertEqual(wfx.wFormatTag, 1)
        self.assertEqual(wfx.nChannels, 2)
        self.assertEqual(wfx.nSamplesPerSec, 48000)

        # com_release 对 None 与空指针必须安全空操作
        win_com_utils.com_release(None)
        null_ptr = ctypes.c_void_p(None)
        win_com_utils.com_release(null_ptr)
        self.assertIsNone(null_ptr.value)

    def test_com_mta_scope_semantics_for_all_hresult_cases(self):
        # 1) ole32=None
        with win_com_utils.com_mta_scope(None) as (ok, hr):
            self.assertFalse(ok)
            self.assertEqual(hr, -1)

        # 2) S_OK / S_FALSE -> ok=True 且退出配对 CoUninitialize（含异常路径）
        for code in (win_com_utils.S_OK, win_com_utils.S_FALSE):
            uninit_calls: list[int] = []
            fake = SimpleNamespace(
                CoInitializeEx=lambda _r, _f, c=code: c,
                CoUninitialize=lambda: uninit_calls.append(1),
            )
            with win_com_utils.com_mta_scope(fake) as (ok, hr):
                self.assertTrue(ok)
                self.assertEqual(hr, code)
                self.assertEqual(len(uninit_calls), 0)
            self.assertEqual(len(uninit_calls), 1)

            uninit_calls.clear()
            with self.assertRaises(RuntimeError):
                with win_com_utils.com_mta_scope(fake) as (ok, _hr):
                    self.assertTrue(ok)
                    raise RuntimeError("boom")
            self.assertEqual(len(uninit_calls), 1)

        # 3) RPC_E_CHANGED_MODE -> ok=True，但绝不调用 CoUninitialize
        changed_uninit: list[int] = []
        fake_changed = SimpleNamespace(
            CoInitializeEx=lambda *_: win_com_utils.RPC_E_CHANGED_MODE,
            CoUninitialize=lambda: changed_uninit.append(1),
        )
        with win_com_utils.com_mta_scope(fake_changed) as (ok, hr):
            self.assertTrue(ok)
            self.assertEqual(hr, win_com_utils.RPC_E_CHANGED_MODE)
        self.assertEqual(changed_uninit, [])

        # 4) 其他失败 HRESULT -> ok=False，且不调用 CoUninitialize（即使对象无 CoUninitialize 属性）
        fake_fail = SimpleNamespace(CoInitializeEx=lambda *_: -1)
        with win_com_utils.com_mta_scope(fake_fail) as (ok, hr):
            self.assertFalse(ok)
            self.assertEqual(hr, -1)

    def test_load_ole32_and_consumer_dedup_anchors(self):
        with patch.object(win_com_utils.os, "name", "posix"):
            self.assertIsNone(win_com_utils.load_ole32())

        if os.name == "nt":
            ole = win_com_utils.load_ole32()
            self.assertIsNotNone(ole)
            self.assertEqual(len(ole.CoCreateInstance.argtypes), 5)

        # 下游模块复用同一份 GUID / WAVEFORMATEX 定义并保留测试 monkeypatch 锚点
        self.assertIs(audio_beat_meter._GUID, win_com_utils.GUID)
        self.assertIs(audio_beat_meter._WAVEFORMATEX, win_com_utils.WAVEFORMATEX)
        self.assertIs(audio_beat_meter._WAVEFORMATEXTENSIBLE, win_com_utils.WAVEFORMATEXTENSIBLE)
        self.assertIs(win_audio_abi._GUID, win_com_utils.GUID)
        self.assertIs(win_audio_abi._WAVEFORMATEX, win_com_utils.WAVEFORMATEX)
        self.assertTrue(hasattr(audio_beat_meter, "_ole32"))
        self.assertIs(sing_cover_capture._abm, audio_beat_meter)

        import qq_music_monitor

        self.assertIs(qq_music_monitor._GUID, win_com_utils.GUID)
        self.assertTrue(callable(qq_music_monitor._com_query))
        self.assertTrue(callable(qq_music_monitor._com_method))
        self.assertTrue(callable(qq_music_monitor._com_release))


class NativeAudioFacadeAndPatchPenetrationTests(unittest.TestCase):
    """验证 native_audio 门面符号导出完整性与 monkeypatch 穿透生效。"""

    def test_facade_exports_match_miku_audio_submodules(self):
        expected_pairs = (
            ("IS_WINDOWS", win_audio_abi.IS_WINDOWS),
            ("wintypes", win_audio_abi.wintypes),
            ("_WHDR_DONE", win_audio_abi._WHDR_DONE),
            ("_WAVEFORMATEX", win_audio_abi._WAVEFORMATEX),
            ("PcmClip", audio_decoder.PcmClip),
            ("decode_audio_to_pcm", audio_decoder.decode_audio_to_pcm),
            ("NativeAudioPlayer", wave_player.NativeAudioPlayer),
            ("_QueueItem", wave_player._QueueItem),
            ("_PlayBufferSlot", wave_player._PlayBufferSlot),
            ("RecordedAudio", wave_recorder.RecordedAudio),
            ("build_recorded_audio", wave_recorder.build_recorded_audio),
            ("WaveInRecorder", wave_recorder.WaveInRecorder),
        )
        for attr, target in expected_pairs:
            self.assertIs(getattr(native_audio, attr), target, f"门面导出不匹配: {attr}")
        self.assertTrue(callable(native_audio.extract_rms_envelope))
        for dead in ("_WHDR_PREPARED", "_WAIT_TIMEOUT", "_INFINITE"):
            self.assertFalse(hasattr(native_audio, dead), f"门面不应重导出已清理死常量: {dead}")

    def test_patch_decode_audio_to_pcm_penetrates_wave_player(self):
        player = native_audio.NativeAudioPlayer(name="patch_decode_test", enabled=False)
        self.addCleanup(player.close)
        sentinel = native_audio.PcmClip(
            pcm=b"\x01\x00" * 160,
            sample_rate=16000,
            channels=1,
            sampwidth=2,
            duration=0.01,
            envelope=(0.5,),
        )
        called: list[tuple] = []

        def fake_decode(payload, *, envelope_cache=None, extract_envelope=True):
            called.append((payload, extract_envelope))
            return sentinel

        with patch.object(native_audio, "decode_audio_to_pcm", side_effect=fake_decode):
            item_once = native_audio._QueueItem(
                kind="file", gen=1, payload="voice.wav", volume=50, vol_gen=1, repeat=False
            )
            self.assertIs(player._resolve_item_clip(item_once), sentinel)
            item_rep = native_audio._QueueItem(
                kind="file", gen=1, payload="rain.wav", volume=50, vol_gen=1, repeat=True
            )
            self.assertIs(player._resolve_item_clip(item_rep), sentinel)

        self.assertEqual(called, [("voice.wav", True), ("rain.wav", False)])

    def test_patch_extract_rms_envelope_penetrates_audio_decoder(self):
        wav_bytes = _make_wav_bytes()
        with patch.object(native_audio, "extract_rms_envelope", return_value=(0.12, 0.34)) as mock_env:
            clip = native_audio.decode_audio_to_pcm(wav_bytes, format_hint="wav")
            self.assertIsNotNone(clip)
            self.assertEqual(clip.envelope, (0.12, 0.34))
            self.assertEqual(mock_env.call_count, 1)

            clip_no_env = native_audio.decode_audio_to_pcm(wav_bytes, format_hint="wav", extract_envelope=False)
            self.assertIsNotNone(clip_no_env)
            self.assertEqual(clip_no_env.envelope, ())
            self.assertEqual(mock_env.call_count, 1)

    def test_patch_is_windows_and_whdr_done_penetrate_player_and_recorder(self):
        with patch.object(native_audio, "IS_WINDOWS", False):
            player = native_audio.NativeAudioPlayer(name="non_win_patch")
            self.addCleanup(player.close)
            self.assertFalse(player._enabled)
            self.assertIsNone(player._apis)

            rec = native_audio.WaveInRecorder()
            self.assertFalse(rec._enabled)
            self.assertIsNone(rec._apis)
            self.assertFalse(rec.start())

            # 非 WAV 内存字节在 IS_WINDOWS=False 时跳过 Media Foundation 安全返回 None
            self.assertIsNone(native_audio.decode_audio_to_pcm(b"ID3fake-mp3-data", format_hint="mp3"))

        # _WHDR_DONE 动态穿透验证
        player2 = native_audio.NativeAudioPlayer(name="whdr_patch", enabled=False)
        self.addCleanup(player2.close)
        fake_winmm = MagicMock()
        player2._apis = (fake_winmm, MagicMock())
        slot = native_audio._PlayBufferSlot()
        slot.in_flight = True
        slot.prepared = True
        slot.hdr.dwFlags = 0x10

        with patch.object(native_audio, "_WHDR_DONE", 0x10):
            in_flight = player2._reclaim_done_slots(ctypes.c_void_p(0x1234), [slot])
        self.assertEqual(in_flight, 0)
        self.assertFalse(slot.in_flight)
        self.assertFalse(slot.prepared)
        fake_winmm.waveOutUnprepareHeader.assert_called_once()

    def test_patch_build_recorded_audio_penetrates_wave_recorder(self):
        rec = native_audio.WaveInRecorder(enabled=False)
        rec._recording = True
        rec._pcm = bytearray(b"\x00\x10" * 100)
        rec._peak_rms = 0.25
        fake_audio = native_audio.RecordedAudio(wav_bytes=b"RIFF", duration_sec=0.5, peak_rms=0.25, is_silent=False)

        with patch.object(native_audio, "build_recorded_audio", return_value=fake_audio) as mock_build:
            res = rec.stop()
        self.assertIs(res, fake_audio)
        mock_build.assert_called_once()


class OfflineBakeMigrationTests(unittest.TestCase):
    """验证 4 个离线烘焙脚本已迁入 tools/bake/ 且根兼容别名与 patch 穿透完全一致。"""

    def test_tools_bake_modules_and_root_aliases_share_identity(self):
        import skirt_lining
        import skirt_step
        import skirt_step_cloth
        import skirt_turn_art
        from tools.bake import (
            skirt_lining as bake_lining,
            skirt_step as bake_step,
            skirt_step_cloth as bake_cloth,
            skirt_turn_art as bake_turn,
        )

        self.assertIs(skirt_lining, bake_lining)
        self.assertIs(skirt_step, bake_step)
        self.assertIs(skirt_step_cloth, bake_cloth)
        self.assertIs(skirt_turn_art, bake_turn)

        # 验证 patch("skirt_turn_art._paint_lining") 直接作用在 tools.bake.skirt_turn_art 上
        orig = bake_turn._paint_lining
        with patch("skirt_turn_art._paint_lining") as mock_lining:
            self.assertIs(bake_turn._paint_lining, mock_lining)
        self.assertIs(bake_turn._paint_lining, orig)


if __name__ == "__main__":
    unittest.main()

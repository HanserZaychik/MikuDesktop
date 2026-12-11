"""v3.2 Wave 2A 单元测试：A3 骨骼 512px 物理宽封顶 & pajama_skin 原生降采样降载 + B12 零新素材准元音口型。"""
from __future__ import annotations

import ast
from dataclasses import replace
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lip_sync import (
    EnvelopeCache,
    RMS_FPS,
    extract_rms_envelope,
    extract_viseme_tracks,
    sample_envelope,
    sample_width_envelope,
)
from motion import AI_EMOTION_PROFILES, MotionEngine, Pose
import native
import native_audio
from native_audio import NativeAudioPlayer, PcmClip, decode_audio_to_pcm

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRect, QSize
    from PySide6.QtGui import QImage, QImageReader
    from PySide6.QtWidgets import QApplication
    import main
    from music_coordinator import MusicCoordinator
    from pajama_rig import PajamaPuppetRig
    from pajama_skin import (
        PajamaSkinRenderer,
        _CLIP_COMPACT_FRAME_LRU_MAX,
        _bucket_target_px,
        _clip_target_px,
    )
    from pet_skin_pipeline import PetSkinPipeline, effective_render_dpr
    from rig import PuppetRenderer, pose_visual_signature


def _rgba_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(converted.constBits())


def _diff_bytes(a: bytes, b: bytes) -> int:
    return sum(x != y for x, y in zip(a, b))


def _synth_pcm16_segments(
    segments: list[tuple[float, float, str | float]],
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    seed: int = 42,
) -> bytes:
    """合成多段 16-bit PCM：(duration_sec, amplitude_0_1, freq_hz_or_'noise')。"""
    rng = random.Random(seed)
    out: list[int] = []
    for dur, amp, kind in segments:
        count = int(round(dur * sample_rate))
        peak = max(0.0, min(1.0, float(amp))) * 28000.0
        if peak <= 0.0 or kind == 0.0:
            out.extend([0] * (count * channels))
        elif kind == "noise":
            for _ in range(count):
                s = int(rng.uniform(-peak, peak))
                if channels == 1:
                    out.append(s)
                else:
                    out.extend([s] * channels)
        else:
            step = 2.0 * math.pi * float(kind) / float(sample_rate)
            for i in range(count):
                s = int(peak * math.sin(step * i))
                if channels == 1:
                    out.append(s)
                else:
                    out.extend([s] * channels)
    return struct.pack(f"<{len(out)}h", *out)


def _wav_bytes_from_pcm(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class VisemeAudioExtractionTests(unittest.TestCase):
    """验证 B12 纯标准库准元音口型提取精度、采样率无关性、静音归 1.0 与 <15ms 性能门禁。"""

    def test_lip_sync_module_zero_third_party_imports(self):
        src = (ROOT / "lip_sync.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for forbidden in ("PySide6", "numpy", "scipy", "librosa"):
            self.assertNotIn(forbidden, imported, f"lip_sync.py 严禁依赖第三方库: {forbidden}")

    def test_extract_viseme_tracks_distinguishes_round_vowels_wide_fricatives_and_silence(self):
        sr = 16000
        # 0.25s 静音 | 0.45s 320Hz (o/u 圆唇) | 0.25s 静音 | 0.45s 2800Hz (i/e 扁唇) | 0.25s 静音 | 0.45s 白噪 (s 扁唇) | 0.25s 尾静音
        pcm = _synth_pcm16_segments(
            [
                (0.25, 0.0, 0.0),
                (0.45, 0.55, 320.0),
                (0.25, 0.0, 0.0),
                (0.45, 0.55, 2800.0),
                (0.25, 0.0, 0.0),
                (0.45, 0.55, "noise"),
                (0.25, 0.0, 0.0),
            ],
            sample_rate=sr,
            channels=1,
        )
        open_env, width_env = extract_viseme_tracks(pcm, sr, 1, fps=RMS_FPS)
        self.assertGreater(len(open_env), 60)
        self.assertEqual(len(open_env), len(width_env))

        # 全部值严格落在合法边界内
        for op, wd in zip(open_env, width_env):
            self.assertTrue(0.0 <= op <= 1.0)
            self.assertTrue(0.76 <= wd <= 1.18)
            if op < 0.04:
                self.assertEqual(wd, 1.0, f"静音段 (open={op}) width_scale 必须严格回归 1.0，实际={wd}")

        # 静音段严格闭嘴且 width == 1.0
        for t_sil in (0.10, 0.88, 1.58, 2.28):
            self.assertEqual(sample_envelope(open_env, t_sil), 0.0)
            self.assertEqual(sample_width_envelope(width_env, t_sil), 1.0)

        # 低频正弦 (o/u) -> 偏圆收敛 [0.76, 0.92]
        w_round = sample_width_envelope(width_env, 0.48)
        self.assertGreater(sample_envelope(open_env, 0.48), 0.60)
        self.assertLessEqual(w_round, 0.92, f"低频元音应偏圆收敛 <=0.92，实际={w_round}")
        self.assertGreaterEqual(w_round, 0.76)

        # 高频正弦 (i/e) -> 偏扁拉宽 [1.06, 1.18]
        w_wide_tone = sample_width_envelope(width_env, 1.18)
        self.assertGreater(sample_envelope(open_env, 1.18), 0.60)
        self.assertGreaterEqual(w_wide_tone, 1.06, f"高频前元音应偏扁拉宽 >=1.06，实际={w_wide_tone}")
        self.assertLessEqual(w_wide_tone, 1.18)

        # 白噪声 (s) -> 偏扁拉宽 [1.06, 1.18]
        w_wide_noise = sample_width_envelope(width_env, 1.88)
        self.assertGreater(sample_envelope(open_env, 1.88), 0.60)
        self.assertGreaterEqual(w_wide_noise, 1.06, f"白噪齿擦音应偏扁拉宽 >=1.06，实际={w_wide_noise}")
        self.assertLessEqual(w_wide_noise, 1.18)

        # 清晰区分度
        self.assertGreater(w_wide_tone - w_round, 0.20)
        self.assertGreater(w_wide_noise - w_round, 0.22)

        # 44.1kHz 立体声同样采样率无关区分
        pcm_44_st = _synth_pcm16_segments(
            [(0.35, 0.55, 320.0), (0.20, 0.0, 0.0), (0.35, 0.55, 2900.0)],
            sample_rate=44100,
            channels=2,
        )
        op44, wd44 = extract_viseme_tracks(pcm_44_st, 44100, 2, fps=RMS_FPS)
        self.assertEqual(len(op44), len(wd44))
        self.assertLessEqual(sample_width_envelope(wd44, 0.18), 0.92)
        self.assertGreaterEqual(sample_width_envelope(wd44, 0.72), 1.06)

        # 空字节与非法输入安全返回空元组
        self.assertEqual(extract_viseme_tracks(b"", 16000, 1), ((), ()))
        self.assertEqual(extract_viseme_tracks(b"\x00\x00\x00\x00", 0, 1), ((), ()))

    def test_extract_viseme_tracks_5s_audio_under_15ms_gate(self):
        sr = 16000
        pcm_5s = _synth_pcm16_segments(
            [
                (1.0, 0.55, 340.0),
                (0.5, 0.0, 0.0),
                (1.5, 0.60, 2400.0),
                (0.5, 0.0, 0.0),
                (1.5, 0.50, "noise"),
            ],
            sample_rate=sr,
            channels=1,
        )
        # 预热结构缓存
        extract_viseme_tracks(pcm_5s[:3200], sr, 1, fps=RMS_FPS)
        t0 = time.perf_counter()
        op, wd = extract_viseme_tracks(pcm_5s, sr, 1, fps=RMS_FPS)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(len(op), 150)
        self.assertEqual(len(wd), 150)
        self.assertLess(elapsed_ms, 15.0, f"5s 音频准元音提取耗时 {elapsed_ms:.2f}ms 超过 15ms 门禁")

    def test_audio_decoder_and_player_mouth_shape_pipeline(self):
        sr = 16000
        pcm = _synth_pcm16_segments(
            [(0.35, 0.60, 320.0), (0.25, 0.0, 0.0), (0.35, 0.60, 2800.0)],
            sample_rate=sr,
            channels=1,
        )
        wav_data = _wav_bytes_from_pcm(pcm, sr, 1)
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "viseme_sample.wav"
            wav_path.write_bytes(wav_data)

            cache = EnvelopeCache()
            clip = decode_audio_to_pcm(wav_path, envelope_cache=cache)
            self.assertIsNotNone(clip)
            self.assertGreater(len(clip.envelope), 20)
            self.assertEqual(len(clip.width_envelope), len(clip.envelope))
            self.assertLessEqual(sample_width_envelope(clip.width_envelope, 0.18), 0.92)
            self.assertGreaterEqual(sample_width_envelope(clip.width_envelope, 0.78), 1.06)

            # 缓存二次读取复用双轨
            clip2 = decode_audio_to_pcm(wav_path, envelope_cache=cache)
            self.assertEqual(clip2.envelope, clip.envelope)
            self.assertEqual(clip2.width_envelope, clip.width_envelope)

            # extract_envelope=False 保持双轨皆空
            clip_no_env = decode_audio_to_pcm(wav_path, extract_envelope=False)
            self.assertEqual(clip_no_env.envelope, ())
            self.assertEqual(clip_no_env.width_envelope, ())

        # 旧构造签名不传 width_envelope 仍完全兼容
        legacy_clip = PcmClip(pcm=pcm, sample_rate=sr, channels=1, sampwidth=2, duration=0.95, envelope=(0.5,))
        self.assertEqual(legacy_clip.width_envelope, ())

        # NativeAudioPlayer 与 VoicePlayer 均提供 current_mouth_shape()，未播严格返回 (0.0, 1.0)
        player = NativeAudioPlayer(name="viseme_unit", enabled=False)
        self.addCleanup(player.close)
        self.assertEqual(player.current_mouth_shape(), (0.0, 1.0))

        # 模拟活跃播放段查表：有声段输出非 1.0 准元音宽度，静音段归 1.0
        seg = native_audio._ActiveSegment(
            clip=clip,
            gen=1,
            repeat=False,
            start_byte=0,
            end_byte=len(clip.pcm),
            start_mono=time.monotonic() - 0.18,
            bytes_per_sec=sr * 2,
        )
        player._playing = True
        player._active_segments.append(seg)
        op_r, wd_r = player.current_mouth_shape()
        self.assertGreater(op_r, 0.5)
        self.assertLessEqual(wd_r, 0.92)

        seg.start_mono = time.monotonic() - 0.78
        op_w, wd_w = player.current_mouth_shape()
        self.assertGreater(op_w, 0.5)
        self.assertGreaterEqual(wd_w, 1.06)

        vp = native.VoicePlayer(alias_prefix="viseme_vp_")
        self.addCleanup(vp.close)
        self.assertEqual(vp.current_mouth_shape(), (0.0, 1.0))


class MotionMouthWidthTests(unittest.TestCase):
    """验证 MotionEngine 对 mouth_width 的平滑插值、边界钳位与帧率无关性。"""

    def test_motion_engine_smoothly_interpolates_mouth_width_framerate_independently(self):
        self.assertEqual(Pose().mouth_width, 1.0)

        eng = MotionEngine(random.Random(7))
        p0 = eng.update(1.0 / 60.0)
        self.assertEqual(p0.mouth_width, 1.0)

        # 切入圆唇 0.80：首帧平滑过渡不硬跳，约 0.25s 后稳定收敛
        p1 = eng.update(1.0 / 60.0, mouth_width=0.80)
        self.assertLess(p1.mouth_width, 1.0)
        self.assertGreater(p1.mouth_width, 0.82)
        for _ in range(24):
            p_round = eng.update(1.0 / 60.0, mouth_width=0.80)
        self.assertAlmostEqual(p_round.mouth_width, 0.80, delta=0.015)

        # 切入扁唇 1.16 并校验钳位（输入超界 1.5 -> 1.18）
        for _ in range(30):
            p_wide = eng.update(1.0 / 60.0, mouth_width=1.50)
        self.assertAlmostEqual(p_wide.mouth_width, 1.18, delta=0.01)

        # 30fps vs 60fps 严格帧率无关
        e30 = MotionEngine(random.Random(9))
        e60 = MotionEngine(random.Random(9))
        for _ in range(6):
            r30 = e30.update(1.0 / 30.0, mouth_width=0.82)
        for _ in range(12):
            r60 = e60.update(1.0 / 60.0, mouth_width=0.82)
        self.assertAlmostEqual(r30.mouth_width, r60.mouth_width, places=6)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class SkeletonCapPajamaDecodeAndVisemeRenderTests(unittest.TestCase):
    """验证 A3-1 512px 封顶、A3-2 睡衣原生降采样与 B12 双皮肤像素级准元音口型渲染。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"
        cls.kimono = PuppetRenderer(cls.assets)
        cls.pajama = PajamaSkinRenderer(cls.assets)
        cls.pajama_rig = cls.pajama.rig

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "pajama", None) is not None:
            cls.pajama.close_clips()

    def test_effective_render_dpr_boundaries_and_440_2x_cap_size_and_speed(self):
        # 1. 纯函数边界
        self.assertEqual(effective_render_dpr(270, 1.0), 1.0)
        self.assertEqual(effective_render_dpr(270, 1.5), 1.5)
        self.assertEqual(effective_render_dpr(270, 2.0), 2.0)
        self.assertEqual(effective_render_dpr(340, 2.0), 2.0)
        self.assertAlmostEqual(effective_render_dpr(341, 2.0), 512.0 / 341.0, places=6)
        self.assertEqual(effective_render_dpr(440, 1.0), 1.0)
        self.assertAlmostEqual(effective_render_dpr(440, 1.5), 512.0 / 440.0, places=6)
        self.assertAlmostEqual(effective_render_dpr(440, 2.0), 512.0 / 440.0, places=6)
        self.assertEqual(effective_render_dpr(600, 2.0), 1.0)

        # 2. 汉服 PuppetRenderer：max_phys_width=None 保持 880x908 @ dpr=2.0；max_phys_width=512 封顶 512px
        pose = Pose(breath=0.4, head_angle=2.0)
        img_full = self.kimono.render(440, pose, dpr=2.0)
        self.assertEqual((img_full.width(), img_full.height()), (880, 908))
        self.assertEqual(img_full.devicePixelRatio(), 2.0)

        img_cap = self.kimono.render(440, pose, dpr=2.0, max_phys_width=512)
        expected_dpr = 512.0 / 440.0
        self.assertEqual(img_cap.width(), 512)
        self.assertEqual(img_cap.height(), round(454 * expected_dpr))
        self.assertAlmostEqual(img_cap.devicePixelRatio(), expected_dpr, places=6)
        self.assertEqual(img_cap.pixelColor(0, 0).alpha(), 0)
        # 逻辑坐标命中测试与未封顶版本在角色躯干中心与透明角完全一致
        self.assertTrue(self.kimono.hit_test(img_cap, 220, 240))
        self.assertEqual(self.kimono.hit_test(img_cap, 220, 240), self.kimono.hit_test(img_full, 220, 240))
        self.assertFalse(self.kimono.hit_test(img_cap, 4, 4))

        # 耗时对比：512px 封顶应明显快于 880px 全分辨率
        self.kimono.render(440, pose, dpr=2.0)
        self.kimono.render(440, pose, dpr=2.0, max_phys_width=512)
        t0 = time.perf_counter()
        for i in range(6):
            self.kimono.render(440, replace(pose, breath=0.1 * i), dpr=2.0)
        full_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        for i in range(6):
            self.kimono.render(440, replace(pose, breath=0.1 * i), dpr=2.0, max_phys_width=512)
        cap_ms = (time.perf_counter() - t1) * 1000.0
        self.assertLess(
            cap_ms,
            full_ms,
            f"440@2.0x 封顶 512px 渲染应快于 880px: cap={cap_ms:.2f}ms vs full={full_ms:.2f}ms",
        )

        # 3. 睡衣 PajamaPuppetRig & PajamaSkinRenderer 同样支持可选 max_phys_width
        p_full = self.pajama_rig.render_daily(440, pose, dpr=2.0)
        self.assertEqual((p_full.width(), p_full.height()), (880, 908))
        self.assertEqual(p_full.devicePixelRatio(), 2.0)

        p_cap = self.pajama_rig.render_daily(440, pose, dpr=2.0, max_phys_width=512)
        self.assertEqual(p_cap.width(), 512)
        self.assertAlmostEqual(p_cap.devicePixelRatio(), expected_dpr, places=6)

        ps_cap = self.pajama.render_daily(440, pose, dpr=2.0, max_phys_width=512)
        self.assertEqual(ps_cap.width(), 512)
        self.assertAlmostEqual(ps_cap.devicePixelRatio(), expected_dpr, places=6)
        self.assertTrue(self.pajama.hit_test(ps_cap, 220, 240))
        self.assertFalse(self.pajama.hit_test(ps_cap, 4, 4))

    def test_pajama_clip_decode_uses_scaled_size_and_compact_runtime_cache(self):
        # 1. 自动缩放上限 512px 与旧 _bucket_target_px(1400)==1024 共存
        self.assertEqual(_bucket_target_px(1400), 1024)
        self.assertEqual(_clip_target_px(270, 1.5), 448)
        self.assertEqual(_clip_target_px(440, 2.0), 512)

        # 2. _decode_clip_image 严禁引用 QPixmap 且在 bucket_px!=None 时走 setScaledSize
        src = (ROOT / "pajama_skin.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        decode_fn = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_decode_clip_image":
                decode_fn = node
                break
        self.assertIsNotNone(decode_fn)
        decode_names = {
            n.id for n in ast.walk(decode_fn) if isinstance(n, ast.Name)
        } | {
            n.attr for n in ast.walk(decode_fn) if isinstance(n, ast.Attribute)
        }
        self.assertNotIn("QPixmap", decode_names, "_decode_clip_image 严禁触碰 QPixmap")
        self.assertIn("setScaledSize", decode_names)

        r = PajamaSkinRenderer(self.assets)
        try:
            raw = r._read_zip_member("mv_gaming", "0000.webp", allow_reopen=True)
            self.assertIsNotNone(raw)
            scaled_calls: list[QSize] = []

            class _SpyImageReader(QImageReader):
                def setScaledSize(self, qsize):
                    scaled_calls.append(QSize(qsize))
                    return super().setScaledSize(qsize)

            import pajama_skin as pajama_skin_mod
            with patch.object(pajama_skin_mod, "QImageReader", _SpyImageReader):
                img_small = r._decode_clip_image(raw, 448)
                img_orig = r._decode_clip_image(raw, None)

            self.assertEqual(len(scaled_calls), 1)
            self.assertEqual((scaled_calls[0].width(), scaled_calls[0].height()), (448, 448))
            self.assertEqual((img_small.width(), img_small.height()), (448, 448))
            self.assertEqual(img_small.format(), QImage.Format_ARGB32_Premultiplied)
            self.assertGreaterEqual(img_orig.width(), 1024)

            # 3. render_daily 运行时播放 clip.zip 缓存收敛至 <= _CLIP_COMPACT_FRAME_LRU_MAX (4)
            pose = Pose()
            for step in range(8):
                r.render_daily(
                    440,
                    pose,
                    dpr=2.0,
                    active_action="mv_gaming",
                    action_elapsed=0.20 + step * 0.05,
                    action_remaining=6.0,
                    max_phys_width=512,
                )
            time.sleep(0.08)
            with r._clip_lock:
                self.assertLessEqual(
                    len(r._clip_frames),
                    _CLIP_COMPACT_FRAME_LRU_MAX,
                    f"render_daily 运行时帧缓存未收敛至 <= {_CLIP_COMPACT_FRAME_LRU_MAX}: {len(r._clip_frames)}",
                )
        finally:
            r.close_clips()

    def test_kimono_and_pajama_viseme_mouth_width_pixels_cache_silence_and_emotions(self):
        # 1. 汉服 PuppetRenderer：0.78 圆唇 vs 1.16 扁唇像素明显不同，且穿透脏检缓存
        k_box = self.kimono.box("head_open")
        k_mouth = QRect(
            math.floor(k_box.x() + 164 * k_box.width() / 403.0),
            math.floor(5.0 + k_box.y() + 274 * k_box.height() / 388.0),
            math.ceil(76 * k_box.width() / 403.0),
            math.ceil(58 * k_box.height() / 388.0),
        )
        pose_round = Pose(mouth_open=0.80, mouth_width=0.78, mouth_from_audio=True)
        pose_wide = Pose(mouth_open=0.80, mouth_width=1.16, mouth_from_audio=True)
        pose_closed = Pose(mouth_open=0.0, mouth_width=1.16, mouth_from_audio=True)
        pose_silent = Pose(mouth_open=0.0, mouth_width=1.0, mouth_from_audio=False)

        self.assertNotEqual(
            pose_visual_signature(512, pose_round, dpr=1.0, speaking=True, quant_px=0.45),
            pose_visual_signature(512, pose_wide, dpr=1.0, speaking=True, quant_px=0.45),
        )
        self.kimono.clear_buffers()
        img_k_round = self.kimono.render(512, pose_round, dpr=1.0, speaking=True, quant_px=0.45)
        img_k_wide = self.kimono.render(512, pose_wide, dpr=1.0, speaking=True, quant_px=0.45)
        self.assertIsNot(img_k_round, img_k_wide, "不同 mouth_width 必须穿透汉服帧缓存")
        self.assertGreater(
            _diff_bytes(_rgba_bytes(img_k_round.copy(k_mouth)), _rgba_bytes(img_k_wide.copy(k_mouth))),
            60,
            "汉服 mouth_width=0.78 vs 1.16 应在嘴部产生明显像素差异",
        )

        # 汉服静音换气严格闭合（即使 speaking=True & mouth_width=1.16）
        img_k_closed = self.kimono.render(512, pose_closed, dpr=1.0, speaking=True)
        img_k_silent = self.kimono.render(512, pose_silent, dpr=1.0, speaking=False)
        self.assertEqual(_rgba_bytes(img_k_closed.copy(k_mouth)), _rgba_bytes(img_k_silent.copy(k_mouth)))

        # 汉服与 6 通道情绪微表情完美叠加无冲突
        prof_shy = AI_EMOTION_PROFILES["shy"]
        pose_emo_round = replace(
            pose_round,
            emotion_blush=prof_shy["blush"],
            emotion_smile=prof_shy["smile"],
            emotion_brow=prof_shy["brow"],
            emotion_eye_soft=prof_shy["eye_soft"],
        )
        img_k_emo = self.kimono.render(512, pose_emo_round, dpr=1.0, speaking=True)
        k_lip = QRect(
            math.floor(k_box.x() + 176 * k_box.width() / 403.0),
            math.floor(5.0 + k_box.y() + 286 * k_box.height() / 388.0),
            math.ceil(52 * k_box.width() / 403.0),
            math.ceil(36 * k_box.height() / 388.0),
        )
        self.assertEqual(
            _rgba_bytes(img_k_round.copy(k_lip)),
            _rgba_bytes(img_k_emo.copy(k_lip)),
            "汉服开口准元音与情绪叠加时嘴唇核心区不得出现双嘴重影",
        )

        # 2. 睡衣 PajamaPuppetRig：0.78 圆唇 vs 1.16 扁唇像素明显不同，且静音严格闭合
        p_box = self.pajama_rig.box("head_open")
        p_mouth = QRect(
            math.floor(p_box.x() + 70 * p_box.width() / 186.0),
            math.floor(5.0 + p_box.y() + 194 * p_box.height() / 244.0),
            math.ceil(46 * p_box.width() / 186.0),
            math.ceil(34 * p_box.height() / 244.0),
        )
        img_p_round = self.pajama_rig.render_daily(512, pose_round, dpr=1.0, speaking=True)
        img_p_wide = self.pajama_rig.render_daily(512, pose_wide, dpr=1.0, speaking=True)
        self.assertGreater(
            _diff_bytes(_rgba_bytes(img_p_round.copy(p_mouth)), _rgba_bytes(img_p_wide.copy(p_mouth))),
            50,
            "睡衣 mouth_width=0.78 vs 1.16 应在嘴部产生明显像素差异",
        )
        img_p_closed = self.pajama_rig.render_daily(512, pose_closed, dpr=1.0, speaking=True)
        img_p_silent = self.pajama_rig.render_daily(512, pose_silent, dpr=1.0, speaking=False)
        self.assertEqual(_rgba_bytes(img_p_closed.copy(p_mouth)), _rgba_bytes(img_p_silent.copy(p_mouth)))

    def test_skin_pipeline_sync_mouth_shape_and_paint_event_no_redundant_redraw(self):
        # 1. 验证 PetSkinPipeline.sync_audio_mouth_shape 读取 player.current_mouth_shape()
        class _FakeVisemePlayer:
            def __init__(self):
                self.playing = True
                self.shape = (0.75, 0.80)

            def is_playing(self):
                return self.playing

            def current_mouth_shape(self):
                return self.shape

        fake_player = _FakeVisemePlayer()
        fake_pet = SimpleNamespace(
            pose=Pose(mouth_open=0.75, mouth_from_audio=True),
            motion=MotionEngine(random.Random(5)),
            controller=SimpleNamespace(player=fake_player, music=None),
        )
        pipe = PetSkinPipeline(fake_pet, assets_dir=self.assets)
        op, wd = pipe.sync_audio_mouth_shape(10.0)
        self.assertAlmostEqual(op, 0.75, places=3)
        self.assertAlmostEqual(wd, 0.80, places=3)
        self.assertAlmostEqual(fake_pet.pose.mouth_width, 0.80, places=3)

        # 切换到静音 -> 严格回归 1.0
        fake_player.shape = (0.0, 1.15)
        op2, wd2 = pipe.sync_audio_mouth_shape(10.05)
        self.assertEqual(op2, 0.0)
        self.assertEqual(wd2, 1.0)
        self.assertEqual(fake_pet.pose.mouth_width, 1.0)

        # 2. 验证 MusicCoordinator.local_cover_mouth_shape 未播返回 (0.0, 1.0)，有声段查表返回有效宽度
        sr = 16000
        pcm = _synth_pcm16_segments([(0.40, 0.60, 2900.0)], sample_rate=sr, channels=1)
        op_env, wd_env = extract_viseme_tracks(pcm, sr, 1, fps=RMS_FPS)
        cover_clip = PcmClip(
            pcm=pcm,
            sample_rate=sr,
            channels=1,
            sampwidth=2,
            duration=0.40,
            envelope=op_env,
            width_envelope=wd_env,
        )
        dummy_mc = SimpleNamespace(
            _cover_playing=True,
            _cover_track=object(),
            _cover_clip=cover_clip,
            _cover_player=None,
            _cover_started_at=100.0,
        )
        dummy_mc.is_local_cover_playing = lambda: True
        dummy_mc._local_cover_position = lambda now=None: 0.20
        mc_open, mc_width = MusicCoordinator.local_cover_mouth_shape(dummy_mc, 100.20)
        self.assertGreater(mc_open, 0.5)
        self.assertGreaterEqual(mc_width, 1.06)

        # 3. 验证 440@2.0x 下 Pet.paintEvent 不因封顶 eff_dpr 与窗口 dpr 差异触发二次 daily_frame 重绘
        cap_img = self.kimono.render(440, Pose(), dpr=2.0, max_phys_width=512)
        daily_calls = []
        fake_widget = SimpleNamespace(
            rendered=cap_img,
            skin_pipeline=PetSkinPipeline(SimpleNamespace(), assets_dir=self.assets),
            width=lambda: 440,
            devicePixelRatioF=lambda: 2.0,
            controller=SimpleNamespace(
                active_mode="normal",
                paused=False,
                ambience=SimpleNamespace(umbrella=0.0),
                festival_play=SimpleNamespace(draw_stocking=lambda _p: None),
                shell=SimpleNamespace(
                    draw_celebration_petals=lambda _p, _w: None,
                    draw_work_mode_badge=lambda _p, _w: None,
                ),
            ),
            edge=None,
            peek_out=None,
            atmosphere="",
            ambient_suppressed=False,
            weather_visible=lambda: False,
            daily_frame=lambda now: (daily_calls.append(now), cap_img)[1],
            activity_frame=lambda now: cap_img,
            draw_edge=lambda now: cap_img,
        )
        expected_dpr = fake_widget.skin_pipeline.effective_render_dpr(440, 2.0)
        cur_dpr = fake_widget.rendered.devicePixelRatio() or 1.0
        needs_redraw = (
            fake_widget.rendered.isNull()
            or (abs(cur_dpr - expected_dpr) > 0.01 and abs(cur_dpr - fake_widget.devicePixelRatioF()) > 0.01)
            or round(fake_widget.rendered.width() / cur_dpr) != fake_widget.width()
        )
        self.assertFalse(needs_redraw, "440@2.0x 封顶帧不应触发 paintEvent 每帧二次重绘")

    def test_main_py_line_budget_and_cold_import_gate(self):
        main_lines = (ROOT / "main.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(main_lines), 1500, f"main.py 行数超标: {len(main_lines)} > 1500")

        probe = (
            "import json, time\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "ms = (time.perf_counter() - t0) * 1000.0\n"
            "print(json.dumps({'ms': round(ms, 2)}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertLess(payload["ms"], 300.0, f"import main 冷导入耗时 {payload['ms']}ms >= 300ms")


if __name__ == "__main__":
    unittest.main()

"""Wave 2B 居家睡衣流式解码引擎、帧率无关 EMA、冷启动瘦身与单调样条全面单测。"""
from __future__ import annotations

import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import main
from motion import Pose
import pajama_rig
from pajama_rig import PajamaPuppetRig, _periodic_hermite
import pajama_skin
from pajama_skin import (
    PAJAMA_ACTIONS,
    PajamaSkinRenderer,
    _EMA_TAU_GAZE,
    _EMA_TAU_SOUND,
    _EMA_TAU_TOUCH,
    _bucket_target_px,
    _clip_target_px,
    _ema_alpha,
)


def _reference_collar_overlay(torso: QImage, cut_ratio: float) -> QImage:
    """原纯 Python 逐像素参考实现，用于校验新 QPainter 合成的视觉等价性。"""
    src = torso.convertToFormat(QImage.Format_ARGB32)
    w, h = src.width(), src.height()
    cut_y = int(h * cut_ratio)
    fade_h = max(8, int(h * 0.08))
    out = QImage(w, h, QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    for y in range(min(h, cut_y + fade_h)):
        wy = 1.0 if y <= cut_y else max(0.0, min(1.0, 1.0 - (y - cut_y) / fade_h))
        for x in range(w):
            c = src.pixelColor(x, y)
            if c.alpha() > 0:
                out.setPixelColor(x, y, QColor(c.red(), c.green(), c.blue(), round(c.alpha() * wy)))
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


class PajamaStreamDecodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = main.ROOT / "assets"

    def test_disk_zipfile_random_read_without_bytesio(self):
        """验证 _open_clip 直接打开磁盘 ZipFile 随机读，不再整包 read_bytes 塞入 BytesIO。"""
        renderer = PajamaSkinRenderer(self.assets)
        try:
            entry = renderer._open_clip("mv_gaming")
            self.assertIsNotNone(entry)
            zf, count, fps = entry
            self.assertGreaterEqual(count, 180)
            self.assertGreaterEqual(fps, 23.0)
            self.assertIsNotNone(zf.fp)
            self.assertNotIsInstance(zf.fp, io.BytesIO, "不应整包读入 BytesIO，应直接磁盘随机读")

            # 不传 target_px 时保持原始 >=1024px 分辨率兼容旧测试
            full_img = renderer.video_clip_frame("mv_gaming", 0.0, loop=False)
            self.assertFalse(full_img.isNull())
            self.assertGreaterEqual(full_img.width(), 1024)
            self.assertEqual(full_img.convertToFormat(QImage.Format_ARGB32).pixelColor(2, 2).alpha(), 0)
            self.assertGreater(full_img.convertToFormat(QImage.Format_ARGB32).pixelColor(512, 512).alpha(), 150)
        finally:
            renderer.close_clips()

    def test_target_px_bucketing_downscale_and_main_thread_cache_hit(self):
        """验证 64px 分桶防抖、目标尺寸降采样缓存与 60fps 重复帧快速命中。"""
        # 1. 分桶防抖与 [256, 1024] 钳位
        self.assertEqual(_bucket_target_px(180), 256)
        self.assertEqual(_bucket_target_px(256), 256)
        self.assertEqual(_bucket_target_px(270), 320)
        self.assertEqual(_bucket_target_px(400), 448)
        self.assertEqual(_bucket_target_px(405), 448)
        self.assertEqual(_bucket_target_px(448), 448)
        self.assertEqual(_bucket_target_px(1400), 1024)
        self.assertEqual(_clip_target_px(270, 1.5), 448)
        self.assertEqual(_clip_target_px(270, 1.0), 320)

        renderer = PajamaSkinRenderer(self.assets)
        pose = Pose()
        try:
            # 2. 降采样帧尺寸精准落入分桶尺寸（内存从 4.19MB 降至 ~0.80MB）
            down_img = renderer.video_clip_frame("mv_gaming", 0.25, target_px=405)
            self.assertFalse(down_img.isNull())
            self.assertEqual(down_img.width(), 448)
            self.assertEqual(down_img.height(), 448)
            self.assertEqual(down_img.format(), QImage.Format_ARGB32_Premultiplied)
            self.assertLessEqual(down_img.sizeInBytes(), 900_000)

            # 3. 60fps 同一 24fps 帧连续展示的 2~3 个 tick 直接命中最近帧与画布缓存，耗时极低
            im0 = renderer.render_daily(
                270, pose, dpr=1.5, phase=1.00,
                active_action="mv_gaming", action_elapsed=1.00, action_remaining=6.8,
            )
            t0 = time.perf_counter()
            im1 = renderer.render_daily(
                270, pose, dpr=1.5, phase=1.01,
                active_action="mv_gaming", action_elapsed=1.01, action_remaining=6.79,
            )
            hit_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIs(im0, im1, "60fps 同 24fps 帧重复 tick 应直接命中最近画布缓存")
            self.assertLess(hit_ms, 2.0, f"缓存命中耗时异常: {hit_ms:.3f}ms")

            # 4. 日常待机与 render_singing 在视频片段可用时不泄漏任何废弃静态帧进 _action_cache
            renderer.render_daily(270, pose, dpr=1.5, phase=2.0)
            renderer.render_singing(270, 0.5, dpr=1.5, sound_level=0.6)
            self.assertEqual(renderer._action_cache, {}, f"不应预载废弃静态帧: {list(renderer._action_cache)}")
        finally:
            renderer.close_clips()

    def test_background_prefetch_and_close_clips_reopen_lifecycle(self):
        """验证后台单线程异步预读未来 4~6 帧，以及 close_clips() 完整释放后可无缝重开。"""
        renderer = PajamaSkinRenderer(self.assets)
        try:
            # 触发首帧读取，自动拉起后台 daemon 预读线程预解未来 5 帧
            first = renderer.video_clip_frame("mv_gaming", 0.0, loop=True, target_px=384)
            self.assertFalse(first.isNull())
            worker = renderer._prefetch_thread
            self.assertIsNotNone(worker)
            self.assertTrue(worker.daemon)

            # 等待后台线程完成未来几帧预读（最多等 1.5s）
            deadline = time.perf_counter() + 1.5
            prefetched_indices = set()
            while time.perf_counter() < deadline:
                with renderer._clip_lock:
                    prefetched_indices = {
                        idx for (act, idx, bpx) in renderer._clip_frames
                        if act == "mv_gaming" and bpx == 384 and idx > 0
                    }
                if len(prefetched_indices) >= 4:
                    break
                time.sleep(0.02)

            self.assertGreaterEqual(
                len(prefetched_indices), 4,
                msg=f"后台预读线程应提前预解至少 4 帧，实际={sorted(prefetched_indices)}",
            )
            self.assertLessEqual(len(renderer._clip_frames), 12)

            # 取出底层 ZipFile 引用，检验 close_clips() 彻底释放句柄、缓存与线程
            zf_old = renderer._clip_cache["mv_gaming"][0]
            renderer.close_clips()
            self.assertIsNone(zf_old.fp, "close_clips() 后磁盘 ZipFile 句柄必须已关闭")
            self.assertEqual(len(renderer._clip_cache), 0)
            self.assertEqual(len(renderer._clip_frames), 0)
            self.assertIsNone(renderer._last_clip_key)
            self.assertIsNone(renderer._last_canvas_key)
            self.assertIsNone(renderer._prefetch_thread)
            self.assertFalse(worker.is_alive(), "close_clips() 后旧后台预读线程应已退出")

            # 关闭后再次切回睡衣播放：透明重开磁盘 ZipFile 与新预读线程
            reopened = renderer.video_clip_frame("mv_boxing", 0.10, loop=True, target_px=384)
            self.assertFalse(reopened.isNull())
            self.assertEqual(reopened.width(), 384)
            self.assertIn("mv_boxing", renderer._clip_cache)
            self.assertIsNotNone(renderer._prefetch_thread)
            self.assertIsNot(renderer._prefetch_thread, worker)
        finally:
            renderer.close_clips()

    def test_framerate_independent_ema_30fps_vs_60fps_vs_120fps(self):
        """验证帧率无关指数衰减 EMA 在 dt=1/60 精确匹配原系数，且 30/60/120fps 同物理时长收敛一致。"""
        # 1. dt=1/60 精确对齐原系数 0.16 / 0.20 / 0.14
        self.assertAlmostEqual(_ema_alpha(1.0 / 60.0, _EMA_TAU_GAZE), 0.16, places=12)
        self.assertAlmostEqual(_ema_alpha(1.0 / 60.0, _EMA_TAU_TOUCH), 0.20, places=12)
        self.assertAlmostEqual(_ema_alpha(1.0 / 60.0, _EMA_TAU_SOUND), 0.14, places=12)

        # 2. _idle_params: 30fps / 60fps / 120fps 在相同 0.5 秒恒定输入后结果严格一致
        def run_idle_ema(fps: int) -> tuple[float, float, float]:
            r = PajamaSkinRenderer(self.assets)
            try:
                pose = Pose(gaze_x=1.0, gaze_y=-0.8, touch_smile=1.0)
                dt = 1.0 / fps
                steps = int(round(0.5 * fps))
                for i in range(1, steps + 1):
                    r._idle_params(pose, phase=i * dt, velocity=0.0, tx=0.0, dt=dt)
                return r._smooth_gaze_x, r._smooth_gaze_y, r._smooth_touch
            finally:
                r.close_clips()

        g30, gy30, t30 = run_idle_ema(30)
        g60, gy60, t60 = run_idle_ema(60)
        g120, gy120, t120 = run_idle_ema(120)
        self.assertAlmostEqual(g30, g60, places=6)
        self.assertAlmostEqual(g60, g120, places=6)
        self.assertAlmostEqual(gy30, gy60, places=6)
        self.assertAlmostEqual(t30, t60, places=6)
        self.assertAlmostEqual(t60, t120, places=6)

        # 3. render_singing 音量 EMA：30fps vs 60fps 经由 elapsed 差分自然保持一致
        def run_sing_ema(fps: int) -> float:
            r = PajamaSkinRenderer(self.assets)
            try:
                dt = 1.0 / fps
                # 首帧在 t=0 建立基准时间戳，再推进 0.5s
                r._smooth_sound = 0.0
                r._smooth_sound_last_t = 0.0
                steps = int(round(0.5 * fps))
                for i in range(1, steps + 1):
                    r.render_singing(256, i * dt, dpr=1.0, sound_level=1.0, action_key="mv_singing")
                return r._smooth_sound
            finally:
                r.close_clips()

        s30 = run_sing_ema(30)
        s60 = run_sing_ema(60)
        self.assertAlmostEqual(s30, s60, places=5)
        self.assertGreater(s60, 0.95)


class PajamaRigOptimizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = main.ROOT / "assets"
        cls.rig_dir = cls.assets / "skins" / "pajama" / "rig"

    def test_periodic_hermite_fritsch_carlson_monotonic_no_overshoot(self):
        """验证严格 Fritsch-Carlson 调和平均切线消除斜率悬殊关键帧的局部过冲，且保持 C1 周期连续。"""
        # 斜率极端悬殊的关键帧：旧算术平均在 [0.0, 0.5] 会严重负过冲 (< 0) 且在平台交界超 1.0
        period = 2.0
        keys = (
            (0.0, 0.0),
            (0.5, 0.01),
            (1.0, 1.0),
            (1.4, 1.0),
            (1.7, 0.98),
            (2.0, 0.0),
        )
        # 1. 每段区间严格有界（零局部过冲）
        for i in range(len(keys) - 1):
            t0, v0 = keys[i]
            t1, v1 = keys[i + 1]
            lo, hi = min(v0, v1), max(v0, v1)
            prev_val = None
            for step in range(201):
                t = t0 + (t1 - t0) * (step / 200.0)
                val = _periodic_hermite(t, period, keys)
                self.assertGreaterEqual(val, lo - 1e-9, msg=f"区间 [{t0},{t1}] t={t:.4f} 发生下过冲: {val} < {lo}")
                self.assertLessEqual(val, hi + 1e-9, msg=f"区间 [{t0},{t1}] t={t:.4f} 发生上过冲: {val} > {hi}")
                if prev_val is not None:
                    if v1 >= v0:
                        self.assertGreaterEqual(val, prev_val - 1e-9, msg=f"递增区间 [{t0},{t1}] 出现非单调反转")
                    else:
                        self.assertLessEqual(val, prev_val + 1e-9, msg=f"递减区间 [{t0},{t1}] 出现非单调反转")
                prev_val = val

        # 2. 周期闭合首尾值连续且无跳变
        eps = 1e-5
        v_start = _periodic_hermite(0.0, period, keys)
        v_end = _periodic_hermite(period - eps, period, keys)
        self.assertAlmostEqual(v_start, keys[0][1], places=9)
        self.assertLess(abs(v_start - v_end), 1e-3)

    def test_build_collar_overlay_fast_and_visually_aligned(self):
        """验证 QPainter + DestinationIn 领口生成耗时 <5ms 且与原逐像素参考实现视觉对齐。"""
        rig = PajamaPuppetRig(self.rig_dir)
        for label, src_img, ratio in (
            ("body_armless", rig.body_armless, 0.35),
            ("gaming_body", rig.props["gaming_body"], 0.27),
        ):
            # 预热一次后计时，避免首次调用受冷缓存干扰
            _ = PajamaPuppetRig._build_collar_overlay(src_img, ratio)
            t0 = time.perf_counter()
            fast = PajamaPuppetRig._build_collar_overlay(src_img, ratio)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 5.0, msg=f"{label} 领口生成过慢: {elapsed_ms:.2f}ms")

            ref = _reference_collar_overlay(src_img, ratio)
            self.assertEqual(fast.size(), ref.size())
            f_argb = fast.convertToFormat(QImage.Format_ARGB32)
            r_argb = ref.convertToFormat(QImage.Format_ARGB32)
            w, h = f_argb.width(), f_argb.height()
            cut_y = int(h * ratio)
            fade_h = max(8, int(h * 0.08))

            # 领口上方像素 100% 一致
            for y in range(0, cut_y, 6):
                for x in range(0, w, 6):
                    self.assertEqual(f_argb.pixelColor(x, y), r_argb.pixelColor(x, y), msg=f"{label} 领口上区 ({x},{y}) 不一致")
            # 渐变区以下完全透明
            for y in range(min(h, cut_y + fade_h + 1), h, 6):
                for x in range(0, w, 6):
                    self.assertEqual(f_argb.pixelColor(x, y).alpha(), 0, msg=f"{label} 裁剪下区 ({x},{y}) 未透明")
            # 渐变区内 Alpha 平均误差极小（半像素梯度采样偏差）
            alpha_diffs = [
                abs(f_argb.pixelColor(x, y).alpha() - r_argb.pixelColor(x, y).alpha())
                for y in range(cut_y, min(h, cut_y + fade_h))
                for x in range(0, w, 4)
            ]
            mean_diff = sum(alpha_diffs) / max(1, len(alpha_diffs))
            self.assertLess(mean_diff, 3.0, msg=f"{label} 渐变区 Alpha 均值偏差过大: {mean_diff:.2f}")

    def test_dead_code_removed_and_adaptive_hair_mesh_grid(self):
        """验证实锤死代码已移除，且双马尾网格密度按画布物理像素自适应。"""
        for dead in ("_ease_out_quart", "_cubic_bezier"):
            self.assertFalse(hasattr(pajama_rig, dead), msg=f"模块死代码 {dead} 未清理")
        for dead_m in ("_draw_glove", "_draw_textured_segment", "_draw_pajama_sleeve", "_init_sleeve_textures"):
            self.assertFalse(hasattr(PajamaPuppetRig, dead_m), msg=f"类死方法 {dead_m} 未清理")

        # 双马尾自适应细分档位
        self.assertEqual(PajamaPuppetRig._hair_mesh_grid(220), (4, 14))
        self.assertEqual(PajamaPuppetRig._hair_mesh_grid(270), (4, 14))
        self.assertEqual(PajamaPuppetRig._hair_mesh_grid(405), (5, 18))
        self.assertEqual(PajamaPuppetRig._hair_mesh_grid(440), (6, 24))
        self.assertEqual(PajamaPuppetRig._hair_mesh_grid(512), (6, 24))

        rig = PajamaPuppetRig(self.rig_dir)
        pose = Pose()
        for sz, dpr in ((270, 1.0), (270, 1.5), (512, 1.0)):
            img = rig.render_daily(sz, pose, dpr=dpr)
            self.assertFalse(img.isNull())
            self.assertEqual(img.convertToFormat(QImage.Format_ARGB32).pixelColor(2, 2).alpha(), 0)

    def test_lazy_prop_loading_and_fallback_module_isolation(self):
        """验证 60 张道具图在冷启动与日常/视频播放期间 0 加载，且 pajama_fallback_props 未被导入。"""
        # 1. 干净子进程验证：冷启动 + 日常渲染 + 24fps 视频播放不导入 pajama_fallback_props 且 props_loaded == 0
        probe = (
            "import os, sys, json; from pathlib import Path; "
            "os.environ['QT_QPA_PLATFORM']='offscreen'; "
            "from PySide6.QtWidgets import QApplication; QApplication([]); "
            "from pajama_skin import PajamaSkinRenderer; from motion import Pose; "
            "r = PajamaSkinRenderer(Path(sys.argv[1])); "
            "r.render_daily(270, Pose(), dpr=1.5); "
            "r.render_daily(270, Pose(), dpr=1.5, active_action='mv_gaming', action_elapsed=0.3, action_remaining=6.0); "
            "r.render_singing(270, 0.5, dpr=1.5, sound_level=0.6); "
            "out = {'fallback_imported': 'pajama_fallback_props' in sys.modules, "
            "'props_loaded': r.rig.props.loaded_count, 'action_cache': len(r._action_cache)}; "
            "r.close_clips(); print(json.dumps(out))"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe, str(self.assets)],
            cwd=str(main.ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        info = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertFalse(info["fallback_imported"], "clip.zip 就绪时不应导入 pajama_fallback_props")
        self.assertEqual(info["props_loaded"], 0, "冷启动与视频播放不应加载任何旧道具图")
        self.assertEqual(info["action_cache"], 0, "不应加载废弃静态帧进入 _action_cache")

        # 2. 按动作首次走回退路径仅加载该动作所需道具（不连带加载全部 60 张）
        rig = PajamaPuppetRig(self.rig_dir)
        self.assertEqual(rig.props.loaded_count, 0)
        for fn in (
            "has_boxing_rig", "has_gaming_rig", "has_dj_rig", "has_singing_rig",
            "has_eating_rig", "has_tambourine_rig", "has_maracas_rig", "has_baseball_rig", "has_pet_cat_rig",
        ):
            self.assertTrue(getattr(rig, fn)(), msg=f"{fn} 应返回 True")
        self.assertEqual(rig.props.loaded_count, 0, "has_*_rig() 存在性探测不应解码任何道具图片")

        img = rig.render_boxing(256, Pose(), 0.80, dpr=1.0, remaining=5.0)
        self.assertFalse(img.isNull())
        self.assertEqual(rig.props.loaded_count, 6, f"仅调用 render_boxing 应只加载 6 张拳击臂道具，实际={rig.props.loaded_keys()}")

    def test_missing_and_corrupted_prop_assets_graceful_degradation(self):
        """验证道具文件缺失或损坏时 PajamaPuppetRig 优雅降级输出有效日常帧，零崩溃。"""
        with tempfile.TemporaryDirectory(prefix="miku-rig-degrade-") as tmp:
            tmp_rig = Path(tmp) / "rig"
            tmp_rig.mkdir(parents=True)
            cfg = json.loads((self.rig_dir / "rig.json").read_text(encoding="utf-8"))
            # 仅复制 9 个核心骨骼部件，故意不复制任何道具文件
            for name in pajama_rig._CORE_PARTS:
                rel = cfg["parts"][name]["image"]
                shutil.copy2(self.rig_dir / rel, tmp_rig / rel)
            # 额外写入 2 个损坏的伪道具文件（存在但无法解码）
            (tmp_rig / "gaming_body.webp").write_bytes(b"NOT_A_VALID_WEBP")
            (tmp_rig / "gaming_arms_pad.webp").write_bytes(b"CORRUPTED_BYTES")
            (tmp_rig / "boxing_arm_00.webp").write_bytes(b"")
            (tmp_rig / "rig.json").write_text(json.dumps(cfg), encoding="utf-8")

            rig = PajamaPuppetRig(tmp_rig)
            self.assertEqual(rig.props.loaded_count, 0)
            self.assertFalse(rig.has_boxing_rig())
            self.assertFalse(rig.has_dj_rig())
            self.assertFalse(rig.has_singing_rig())
            self.assertFalse(rig.has_eating_rig())
            self.assertFalse(rig.has_tambourine_rig())
            self.assertFalse(rig.has_maracas_rig())
            self.assertFalse(rig.has_baseball_rig())
            self.assertFalse(rig.has_pet_cat_rig())
            # 损坏文件尝试读取时安全返回 None 而非崩溃
            self.assertIsNone(rig.props.get("gaming_body"))
            self.assertIsNone(rig.props.get("gaming_arms_pad"))
            self.assertEqual(rig.boxing_arm_cels, {})

            # 全部 9 套回退动作在资产缺失/损坏时均优雅降级渲染非空有效透明图
            pose = Pose()
            for method_name in (
                "render_boxing", "render_gaming", "render_dj", "render_singing",
                "render_eating", "render_tambourine", "render_maracas", "render_baseball", "render_pet_cat",
            ):
                img = getattr(rig, method_name)(256, pose, 1.2, dpr=1.0, remaining=5.0)
                self.assertFalse(img.isNull(), msg=f"{method_name} 缺失资产降级后返回空图")
                self.assertEqual(img.convertToFormat(QImage.Format_ARGB32).pixelColor(2, 2).alpha(), 0)


if __name__ == "__main__":
    unittest.main()

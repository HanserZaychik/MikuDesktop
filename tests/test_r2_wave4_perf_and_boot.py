"""R2-Wave 4A 极限性能优化与冷启动重构专项测试。

覆盖：
1. PuppetRenderer 二阶表情纹理惰性属性化、像素等价性与 warm_expression_assets() 预热；
2. Idle Body LOD 静息身体快速路径（单次 drawImage / 4x6 网格）高保真与动作自动回切 12x14；
3. pose_visual_signature 与 Dirty-Pose Skipping（14fps 30s 跳过率 >= 45%、跳过帧零 pet.update()）；
4. SleepPerformance / FocusPerformance 静息量化缓存命中、clear_buffers() 与活动模式零重绘；
5. 冷启动重构：main.py 行数门禁、顶层 AST 剔除 inspect/pajama_skin/非首帧重型模块、子进程 import main 耗时与 __getattr__ 兜底导出。
"""
from __future__ import annotations

import ast
from dataclasses import replace
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import random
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

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication
    import autonomy_scheduler
    from autonomy_scheduler import AdaptiveFrameScheduler
    from focus_performance import FocusPerformance
    import main
    from motion import MotionEngine, Pose
    from rig import PuppetRenderer, pose_visual_signature
    from sleep_performance import SleepPerformance


def _mean_and_max_byte_diff(a: QImage, b: QImage) -> tuple[float, int]:
    ba, bb = bytes(a.constBits()), bytes(b.constBits())
    if ba == bb:
        return 0.0, 0
    total = 0
    max_d = 0
    for x, y in zip(ba, bb):
        d = x - y if x >= y else y - x
        if d:
            total += d
            if d > max_d:
                max_d = d
    return total / len(ba), max_d


_LAZY_EXPR_CACHES = (
    "_sulky_eyes_cache",
    "_cuddle_skin_cache",
    "_pickup_lid_cache",
    "_pickup_ink_cache",
    "_brow_skin_cache",
    "_mouth_skin_cache",
    "_touch_mouths_cache",
    "_cuddle_mouth_cache",
    "_pout_base_cache",
    "_pout_cheeks_cache",
    "_cheek_glow_cache",
    "_pout_lip_skin_cache",
)


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class R2Wave4PerfAndBootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"

    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="miku-r2w4a-", dir=Path(__file__).parent))
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self._controllers = []

    def tearDown(self):
        for c in reversed(self._controllers):
            c.shutdown()
            for w in (
                c.pet.bubble, c.pet, c.panel, c.menu,
                c.action_picker, c.motion_preview, getattr(c, "onboarding_dialog", None),
            ):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
        self._controllers.clear()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def _make_controller(self, *, smoke_test=True, offline=True):
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=offline,
            smoke_test=smoke_test,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        c.tick_timer.stop()
        c.pet.timer.stop()
        self._controllers.append(c)
        return c

    # ---- 1. 惰性二阶表情属性化与后台预热 ----

    def test_lazy_expression_assets_unbuilt_on_init_built_on_demand_and_warmable(self):
        rig = PuppetRenderer(self.assets)
        for cache_attr in _LAZY_EXPR_CACHES:
            self.assertIsNone(getattr(rig, cache_attr), f"__init__ 不应提前构建 {cache_attr}")

        # 首帧静息渲染（含常规眨眼）不得触发任何二阶表情构图
        first_frame = rig.render(270, Pose())
        self.assertFalse(first_frame.isNull())
        blink_frame = rig.render(270, Pose(blink=0.5))
        self.assertFalse(blink_frame.isNull())
        for cache_attr in _LAZY_EXPR_CACHES:
            self.assertIsNone(getattr(rig, cache_attr), f"首帧静息/眨眼不应触发 {cache_attr}")

        # 首次渲染气鼓鼓仅按需构建对应纹理，且与独立预热实例像素位级一致
        pout_pose = Pose(irritation=0.85, blink=0.2)
        pout_img = rig.render(270, pout_pose)
        self.assertIsNotNone(rig._sulky_eyes_cache)
        self.assertIsNotNone(rig._brow_skin_cache)
        self.assertIsNotNone(rig._pout_base_cache)
        self.assertIsNotNone(rig._pout_cheeks_cache)
        self.assertIsNotNone(rig._cheek_glow_cache)
        self.assertIsNotNone(rig._pout_lip_skin_cache)
        # 尚未访问抱抱/摸头嘴型，仍保持未构建
        self.assertIsNone(rig._cuddle_skin_cache)
        self.assertIsNone(rig._cuddle_mouth_cache)
        self.assertIsNone(rig._touch_mouths_cache)

        warmed = PuppetRenderer(self.assets)
        warmed.warm_expression_assets()
        for cache_attr in _LAZY_EXPR_CACHES:
            self.assertIsNotNone(getattr(warmed, cache_attr), f"warm_expression_assets 应预热 {cache_attr}")

        self.assertEqual(bytes(pout_img.constBits()), bytes(warmed.render(270, pout_pose).constBits()))

        # 首次抱抱与摸头按需构建，且像素 100% 一致
        cuddle_pose = Pose(cuddle=0.9, cuddle_eyes=True, touch_smile=0.9)
        self.assertEqual(bytes(rig.render(270, cuddle_pose).constBits()), bytes(warmed.render(270, cuddle_pose).constBits()))
        self.assertIsNotNone(rig._cuddle_skin_cache)
        self.assertIsNotNone(rig._cuddle_mouth_cache)

        pat_pose = Pose(touch_smile=0.8, surprise=0.45)
        self.assertEqual(bytes(rig.render(270, pat_pose).constBits()), bytes(warmed.render(270, pat_pose).constBits()))
        self.assertIsNotNone(rig._touch_mouths_cache)
        self.assertIsNotNone(rig._mouth_skin_cache)

        # 验证 setter 兼容测试替换属性
        sentinel = object()
        rig.sulky_eyes = sentinel
        self.assertIs(rig.sulky_eyes, sentinel)

    def test_controller_schedules_expression_warmup_outside_smoke_test(self):
        scheduled = []
        with patch.object(main.QTimer, "singleShot", side_effect=lambda delay, cb: scheduled.append((delay, cb))):
            c = self._make_controller(smoke_test=False)
        warm_entries = [(d, cb) for d, cb in scheduled if d == 450]
        self.assertEqual(len(warm_entries), 1, f"非 smoke_test 应安排 450ms 表情预热，实际: {scheduled}")
        self.assertIsNone(c.pet.base_renderer._sulky_eyes_cache)
        warm_entries[0][1]()
        for cache_attr in _LAZY_EXPR_CACHES:
            self.assertIsNotNone(getattr(c.pet.base_renderer, cache_attr))

    # ---- 2. Idle Body LOD 静息快速路径与自动回切 ----

    def test_idle_body_lod_selection_and_pixel_fidelity(self):
        rig = PuppetRenderer(self.assets)

        def capture_body_warp(pose):
            calls = []
            orig_warp = rig._warp

            def spy_warp(painter, image, mapping, columns=1, rows=18):
                calls.append((columns, rows))
                return orig_warp(painter, image, mapping, columns, rows)

            canvas = QImage(270, 284, QImage.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.transparent)
            with patch.object(rig, "_warp", side_effect=spy_warp), QPainter(canvas) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                p.translate(0, 5)
                p.scale(270 / 512, 270 / 512)
                rig._body(p, pose)
            return canvas, calls

        # 1) 纯静息呼吸态走单次缩放 drawImage（0 次 _warp）
        still_pose = Pose(breath=0.55)
        still_img, still_calls = capture_body_warp(still_pose)
        self.assertEqual(still_calls, [])

        # 2) 轻袖摆静息态走 4x6（24 格）轻量网格
        sleeve_pose = Pose(breath=0.55, sleeve_left=0.75, sleeve_right=-0.6)
        sleeve_img, sleeve_calls = capture_body_warp(sleeve_pose)
        self.assertEqual(sleeve_calls, [(4, 6)])

        # 3) 抬手、行走、转体、手腕、甩袖、掀裙、大袖摆全部自动回切 12x14 全精度网格
        for label, active_pose in (
            ("gesture", Pose(gesture_r=6.0)),
            ("walk", Pose(walk_mix=0.4, walk_phase=0.3)),
            ("turn", Pose(turn=0.35)),
            ("wrist", Pose(wrist_l=4.0)),
            ("cloth", Pose(cloth_r=1.5)),
            ("skirt_raise", Pose(skirt_raise=0.3)),
            ("big_sleeve", Pose(sleeve_left=6.5)),
        ):
            with self.subTest(case=label):
                _, calls = capture_body_warp(active_pose)
                self.assertEqual(calls, [(12, 14)], f"{label} 应回切全精度 12x14 网格")

        # 4) 像素高保真对比：强制以 12x14 绘制相同静息姿态（无内部 AA 接缝），与 LOD 对比平均差极微
        def render_full_body(pose):
            # 传入恒等 seated_drape 强制走全精度路径（此处只用于对比 12x16 vs LOD）
            canvas = QImage(270, 284, QImage.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.transparent)
            with QPainter(canvas) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                p.translate(0, 5)
                p.scale(270 / 512, 270 / 512)
                rig._body(p, pose, seated_drape=lambda _u, _v, x, y: (x, y))
            return canvas

        mean_still, _ = _mean_and_max_byte_diff(still_img, render_full_body(still_pose))
        mean_sleeve, _ = _mean_and_max_byte_diff(sleeve_img, render_full_body(sleeve_pose))
        self.assertLess(mean_still, 0.12, f"单次 drawImage 与全精度平均通道误差过大: {mean_still}")
        self.assertLess(mean_sleeve, 0.15, f"4x6 LOD 与全精度平均通道误差过大: {mean_sleeve}")

    # ---- 3. Dirty-Pose Skipping 与真正零重绘待机 ----

    def test_dirty_pose_skipping_420_ticks_and_zero_skip_when_interactive(self):
        rig = PuppetRenderer(self.assets)

        # 签名单元测试：亚像素微动签名一致；眨眼/表情/尺寸/DPR 改变立刻变签名
        base = Pose(breath=0.30, head_angle=0.05)
        tiny = replace(base, breath=0.31, head_angle=0.055)
        self.assertEqual(
            pose_visual_signature(270, base, 1.0, quant_px=0.45),
            pose_visual_signature(270, tiny, 1.0, quant_px=0.45),
        )
        self.assertNotEqual(
            pose_visual_signature(270, base, 1.0, quant_px=0.45),
            pose_visual_signature(270, replace(base, blink=0.25), 1.0, quant_px=0.45),
        )
        self.assertNotEqual(
            pose_visual_signature(270, base, 1.0, quant_px=0.45),
            pose_visual_signature(270, replace(base, irritation=0.05), 1.0, quant_px=0.45),
        )
        self.assertNotEqual(
            pose_visual_signature(270, base, 1.0, quant_px=0.45),
            pose_visual_signature(300, base, 1.0, quant_px=0.45),
        )

        # 模拟 14fps 静息 30s（420 ticks）
        eng = MotionEngine(random.Random(42))
        for _ in range(360):
            eng.update(1 / 60)
        poses = [eng.update(0.072) for _ in range(420)]

        rig.clear_buffers()
        prev = None
        skipped = 0
        with patch.object(rig, "_render_frame", wraps=rig._render_frame) as spy_render:
            for ps in poses:
                img = rig.render(270, ps, dpr=1.0, quant_px=0.45)
                if img is prev:
                    skipped += 1
                prev = img
            render_calls = spy_render.call_count

        skip_rate = skipped / len(poses)
        self.assertGreaterEqual(skip_rate, 0.45, f"14fps 30s 静息跳过率应 >= 45%，实际 {skip_rate:.1%}")
        self.assertEqual(render_calls + skipped, len(poses))

        # clear_buffers() 必须清空脏检缓存
        rig.clear_buffers()
        self.assertIsNone(rig._last_render_sig)
        self.assertTrue(rig.last_image.isNull())
        refreshed = rig.render(270, poses[-1], dpr=1.0, quant_px=0.45)
        self.assertIsNot(refreshed, prev)

        # 交互态 quant_px=0.0 零跳过
        prev_i = None
        inter_skipped = 0
        for ps in poses[:20]:
            img = rig.render(270, ps, dpr=1.0, quant_px=0.0)
            if img is prev_i:
                inter_skipped += 1
            prev_i = img
        self.assertEqual(inter_skipped, 0, "交互态 quant_px=0.0 不应跳过任何帧")

    def test_end_to_end_idle_pet_skips_update_and_resumes_on_interaction(self):
        c = self._make_controller()
        pet = c.pet
        c.store.settings.update(roam=False, gaze_follow=False, idle_gestures=False)
        pet.until = pet.next_move = pet.next_pose = float("inf")
        pet.atmosphere = ""
        pet.bubble.hide()
        c.panel.hide()
        pet.show()
        pet.timer.start(AdaptiveFrameScheduler.TIER_IDLE)
        far_cursor = QPoint(-5000, -5000)

        # 先稳定运动引擎并渲染一帧建立初始 pet.rendered
        pet.motion = MotionEngine(random.Random(42))
        for _ in range(360):
            pet.motion.update(1 / 60)
        pet.pose = pet.motion.pose
        pet.rendered = pet.renderer.render(pet.width(), pet.pose, pet.devicePixelRatioF(), quant_px=0.0)

        with patch.object(main.QCursor, "pos", return_value=far_cursor), \
                patch.object(autonomy_scheduler.QCursor, "pos", return_value=far_cursor), \
                patch.object(main.time, "monotonic") as clock, \
                patch.object(autonomy_scheduler.time, "monotonic") as sched_clock, \
                patch.object(pet, "update", wraps=pet.update) as spy_update, \
                patch.object(pet.renderer, "_render_frame", wraps=pet.renderer._render_frame) as spy_raster:
            t = 5000.0
            pet.frame_scheduler.last_active_at = t - 20.0
            pet.last_frame = t
            clock.return_value = sched_clock.return_value = t

            total_ticks = 420
            for i in range(1, total_ticks + 1):
                now = t + i * 0.072
                clock.return_value = sched_clock.return_value = now
                pet.animate()

            skipped_updates = total_ticks - spy_update.call_count
            self.assertEqual(pet.frame_scheduler.current_interval, AdaptiveFrameScheduler.TIER_IDLE)
            self.assertGreaterEqual(
                skipped_updates / total_ticks,
                0.45,
                f"端到端 14fps 30s 静息跳过 pet.update() 应 >= 45%，实际 {skipped_updates}/{total_ticks}",
            )
            self.assertEqual(spy_raster.call_count, spy_update.call_count)

            # 一旦发生交互（如气泡/拖拽），立刻切回全精度重绘并触发 pet.update()
            before_updates = spy_update.call_count
            before_rasters = spy_raster.call_count
            pet.dragging = True
            now = t + (total_ticks + 1) * 0.072
            clock.return_value = sched_clock.return_value = now
            pet.animate()
            self.assertEqual(pet.frame_scheduler.current_interval, AdaptiveFrameScheduler.TIER_ACTIVE)
            self.assertEqual(spy_update.call_count, before_updates + 1)
            self.assertEqual(spy_raster.call_count, before_rasters + 1)

    # ---- 4. 睡眠与专注渲染量化缓存与零重绘 ----

    def test_sleep_and_focus_quantized_cache_hit_and_clear_buffers(self):
        rig = PuppetRenderer(self.assets)

        # SleepPerformance: 14fps 30s (420 ticks, quant_px=0.65) 应跳过 >= 65%
        sleep_stage = SleepPerformance(self.assets, puppet=rig)
        prev = None
        sleep_skipped = 0
        for i in range(420):
            img = sleep_stage.render(270, i * 0.072, dpr=1.0, quant_px=0.65)
            if img is prev:
                sleep_skipped += 1
            prev = img
        self.assertGreaterEqual(
            sleep_skipped / 420, 0.65,
            f"睡眠态 quant_px=0.65 应跳过 >= 65%，实际 {sleep_skipped}/420",
        )
        # clear_buffers() 清除缓存后必重绘新对象
        sleep_stage.clear_buffers()
        self.assertIsNot(sleep_stage.render(270, 419 * 0.072, dpr=1.0, quant_px=0.65), prev)
        # quant_px=0.0 零跳过
        f1 = sleep_stage.render(270, 1.0, dpr=1.0, quant_px=0.0)
        f2 = sleep_stage.render(270, 1.0, dpr=1.0, quant_px=0.0)
        self.assertIsNot(f1, f2)

        # FocusPerformance: 学习与休息态均显著跳过，且状态切换（lamp_on / on_break）立即失效重绘
        focus_stage = FocusPerformance(self.assets, puppet=rig)
        for on_break, min_rate in ((False, 0.45), (True, 0.65)):
            focus_stage.clear_buffers()
            prev = None
            skipped = 0
            for i in range(420):
                img = focus_stage.render(270, i * 0.072, dpr=1.0, lamp_on=False, on_break=on_break, quant_px=0.45)
                if img is prev:
                    skipped += 1
                prev = img
            self.assertGreaterEqual(
                skipped / 420, min_rate,
                f"专注态 on_break={on_break} 跳过率应 >= {min_rate:.0%}，实际 {skipped}/420",
            )
        # 开灯切换必须立刻返回全新帧
        day_img = focus_stage.render(270, 1.0, dpr=1.0, lamp_on=False, on_break=False, quant_px=0.45)
        night_img = focus_stage.render(270, 1.0, dpr=1.0, lamp_on=True, on_break=False, quant_px=0.45)
        self.assertIsNot(day_img, night_img)
        focus_stage.clear_buffers()
        self.assertIsNot(focus_stage.render(270, 1.0, dpr=1.0, lamp_on=True, on_break=False, quant_px=0.45), night_img)

    def test_sleep_mode_idle_animate_skips_pet_update_on_cached_frame(self):
        c = self._make_controller()
        pet = c.pet
        pet.show()
        c.select_companion_mode("sleep")
        c.finish_sleep_transition()
        far_cursor = QPoint(-5000, -5000)

        with patch.object(autonomy_scheduler.QCursor, "pos", return_value=far_cursor), \
                patch.object(main.time, "monotonic") as clock, \
                patch.object(pet, "update", wraps=pet.update) as spy_update:
            t = 8000.0
            c.activity_started = t
            c.activity_played = 0.0
            pet.frame_scheduler.last_active_at = t - 20.0
            pet.last_frame = t
            clock.return_value = t
            pet.rendered = pet.activity_frame(t)
            spy_update.reset_mock()

            for i in range(1, 61):
                clock.return_value = t + i * 0.072
                pet.animate()

            self.assertEqual(pet.frame_scheduler.current_interval, AdaptiveFrameScheduler.TIER_IDLE)
            self.assertLess(spy_update.call_count, 25, f"睡眠静息 60 ticks 应跳过 60%+ update，实际调用 {spy_update.call_count}")

    # ---- 5. 冷启动重构、AST 守门与模块级 __getattr__ 兼容导出 ----

    def test_cold_boot_import_time_lazy_modules_and_getattr_exports(self):
        # 1) main.py 行数门禁 < 1650 且顶层无 inspect / pajama_skin / 非首帧重型模块
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertLess(len(main_src.splitlines()), 1650)

        def top_imported_modules(rel_path: str) -> set[str]:
            tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
            mods = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    mods.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods.add(node.module.split(".")[0])
            return mods

        main_top = top_imported_modules("main.py")
        forbidden_main_top = {
            "inspect", "argparse", "pajama_skin", "chat_panel", "desktop_connection",
            "agenda_ui", "ambient_sound", "music_coordinator",
            "qq_music_controls", "qq_music_monitor", "qq_playlist",
        }
        self.assertTrue(
            forbidden_main_top.isdisjoint(main_top),
            f"main.py 顶层不应冷导入: {forbidden_main_top & main_top}",
        )
        self.assertNotIn("pajama_skin", top_imported_modules("autonomy_scheduler.py"))
        self.assertNotIn("pajama_skin", top_imported_modules("pet_skin_pipeline.py"))

        # 2) 子进程实测 `import main` 冷导入耗时与 sys.modules 干净度
        probe = (
            "import json, sys, time\n"
            "t0 = time.perf_counter()\n"
            "import main\n"
            "ms = (time.perf_counter() - t0) * 1000.0\n"
            "loaded = [m for m in ('pajama_skin', 'chat_panel', 'desktop_connection', "
            "'agenda_ui', 'ambient_sound', 'music_coordinator', 'qq_music_controls', "
            "'qq_music_monitor', 'qq_playlist') if m in sys.modules]\n"
            "# 验证 __getattr__ 兜底导出 100% 透明兼容\n"
            "from main import Panel, STYLE, Bridge\n"
            "assert Panel is not None and isinstance(STYLE, str) and Bridge is not None\n"
            "print(json.dumps({'ms': round(ms, 2), 'loaded': loaded}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        import json
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["loaded"], [], f"冷导入 main 不应拉入非首帧模块: {payload['loaded']}")
        self.assertLess(payload["ms"], 520.0, f"冷导入 import main 耗时应显著低于优化前 606ms，实际 {payload['ms']}ms")


if __name__ == "__main__":
    unittest.main()

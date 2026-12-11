"""Wave 2A 单元测试：解析阻尼弹簧、二阶差分脉冲、rig 矩阵平衡与 _warp 共享顶点网格、贴图缓存与双格式蒙版。"""
from __future__ import annotations

from dataclasses import replace
import math
import os
from pathlib import Path
import random
from struct import Struct
import tempfile
import unittest
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPolygonF, QTransform
from PySide6.QtWidgets import QApplication

import motion
from motion import MotionEngine, Pose, _Spring, _spring_coeffs
import painted_day_hug
import painted_idle
import painted_idle_festival
from rig import PuppetRenderer
import shelter_arm


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"


def _rk4_spring_reference(x0: float, v0: float, target: float, w: float, zeta: float, dt: float, steps: int = 20000):
    """独立高阶 RK4 参考积分器，用于校验解析阻尼谐振子闭式解的精度。"""
    h = dt / steps
    x, v = x0, v0

    def acc(pos: float, vel: float) -> float:
        return w * w * (target - pos) - 2.0 * zeta * w * vel

    for _ in range(steps):
        k1x, k1v = v, acc(x, v)
        k2x, k2v = v + 0.5 * h * k1v, acc(x + 0.5 * h * k1x, v + 0.5 * h * k1v)
        k3x, k3v = v + 0.5 * h * k2v, acc(x + 0.5 * h * k2x, v + 0.5 * h * k2v)
        k4x, k4v = v + h * k3v, acc(x + h * k3x, v + h * k3v)
        x += (h / 6.0) * (k1x + 2.0 * k2x + 2.0 * k3x + k4x)
        v += (h / 6.0) * (k1v + 2.0 * k2v + 2.0 * k3v + k4v)
    return x, v


def _legacy_warp_reference(painter: QPainter, image: QImage, mapping, columns: int, rows: int):
    """原版逐格调用 mapping(u, v) 四次的参考实现，用于像素一致性校验。"""
    width, height = image.width(), image.height()
    for row in range(rows):
        v0 = max(0.0, row / rows - 0.3 / height)
        v1 = min(1.0, (row + 1) / rows + 0.3 / height)
        for col in range(columns):
            u0 = max(0.0, col / columns - 0.3 / width)
            u1 = min(1.0, (col + 1) / columns + 0.3 / width)
            sw, sh = (u1 - u0) * width, (v1 - v0) * height
            source = QPolygonF([QPointF(0, 0), QPointF(sw, 0), QPointF(sw, sh), QPointF(0, sh)])
            dest = QPolygonF([
                QPointF(*mapping(u0, v0)),
                QPointF(*mapping(u1, v0)),
                QPointF(*mapping(u1, v1)),
                QPointF(*mapping(u0, v1)),
            ])
            transform = QTransform()
            if not QTransform.quadToQuad(source, dest, transform):
                continue
            painter.save()
            painter.setWorldTransform(transform, True)
            painter.drawImage(QRectF(0, 0, sw, sh), image, QRectF(u0 * width, v0 * height, sw, sh))
            painter.restore()


class AnalyticalSpringTests(unittest.TestCase):
    def test_underdamped_critical_and_overdamped_match_closed_form_solution(self):
        # 覆盖欠阻尼（含无阻尼 zeta=0）、临界阻尼（精确 1.0 与 |zeta-1|<1e-4）、过阻尼及大阻尼比
        cases = (
            (10.0, 0.0, 0.37),
            (12.0, 0.35, 0.29),
            (8.5, 0.78, 0.43),
            (14.0, 1.0, 0.25),
            (11.0, 1.6, 0.31),
            (9.0, 4.5, 0.40),
        )
        for w, zeta, dt in cases:
            with self.subTest(w=w, zeta=zeta, dt=dt):
                spring = _Spring(value=-2.3, frequency=w, damping=zeta)
                spring.v = 7.4
                spring.step(5.1, dt)
                ref_x, ref_v = _rk4_spring_reference(-2.3, 7.4, 5.1, w, zeta, dt, steps=12000)
                self.assertAlmostEqual(spring.x, ref_x, places=10)
                self.assertAlmostEqual(spring.v, ref_v, places=9)

        # 临界阻尼阈值邻域 |zeta - 1| < 1e-4 保持平滑无奇异值
        for zeta in (1.0 - 5e-5, 1.0, 1.0 + 5e-5):
            spring = _Spring(value=0.0, frequency=12.0, damping=zeta)
            spring.step(1.0, 0.2)
            self.assertTrue(math.isfinite(spring.x) and math.isfinite(spring.v))
            self.assertGreater(spring.x, 0.0)
            self.assertLessEqual(spring.x, 1.0)

        # 临界阻尼与过阻尼在初速为 0 时对阶跃目标严格单调收敛、零过冲
        for zeta in (1.0, 1.35, 3.0):
            spring = _Spring(value=0.0, frequency=15.0, damping=zeta)
            prev = 0.0
            for _ in range(120):
                spring.step(10.0, 1.0 / 60.0)
                self.assertGreaterEqual(spring.x, prev - 1e-12)
                self.assertLessEqual(spring.x, 10.0 + 1e-12)
                prev = spring.x

    def test_degenerate_frequency_and_non_positive_dt(self):
        for w in (0.0, -8.0):
            spring = _Spring(value=3.5, frequency=w, damping=1.0)
            spring.v = 2.0
            spring.step(10.0, 0.5)
            self.assertEqual(spring.x, 3.5)
            self.assertEqual(spring.v, 2.0)

        spring = _Spring(value=1.25, frequency=12.0, damping=0.9)
        spring.v = -3.0
        for dt in (0.0, -0.1):
            spring.step(8.0, dt)
            self.assertEqual(spring.x, 1.25)
            self.assertEqual(spring.v, -3.0)

    def test_large_dt_unconditional_stability(self):
        # 传统半隐式 Euler 在 w=28, dt=2.0 下会剧烈爆炸发散；解析解对任意大 dt 均绝对稳定
        for w in (5.0, 12.0, 28.0, 60.0):
            for zeta in (0.2, 0.85, 1.0, 1.8, 5.0):
                for dt in (0.5, 2.0, 10.0, 100.0, 1e6):
                    with self.subTest(w=w, zeta=zeta, dt=dt):
                        spring = _Spring(value=-10.0, frequency=w, damping=zeta)
                        spring.v = 25.0
                        spring.step(4.0, dt)
                        self.assertTrue(math.isfinite(spring.x))
                        self.assertTrue(math.isfinite(spring.v))
                        # 即使 dt=2.0 也不发散（能量单调衰减，绝不会像 Euler 那样发散到 10^6）
                        self.assertLess(abs(spring.x - 4.0), 30.0)
                        if dt >= 100.0:
                            self.assertAlmostEqual(spring.x, 4.0, places=6)
                            self.assertAlmostEqual(spring.v, 0.0, places=6)
                        if dt >= 1e5:
                            self.assertEqual(spring.x, 4.0)
                            self.assertEqual(spring.v, 0.0)

    def test_semigroup_consistency_across_30_60_120_fps(self):
        # 单个 _Spring：单步 dt=1.0 与 30/60/120 Hz 分步积分严格等价
        for w, zeta in ((7.5, 0.65), (12.0, 1.0), (9.0, 2.2)):
            with self.subTest(w=w, zeta=zeta):
                single = _Spring(value=-4.0, frequency=w, damping=zeta)
                single.v = 3.0
                single.step(6.0, 1.0)
                for fps in (30, 60, 120):
                    stepped = _Spring(value=-4.0, frequency=w, damping=zeta)
                    stepped.v = 3.0
                    for _ in range(fps):
                        stepped.step(6.0, 1.0 / fps)
                    self.assertAlmostEqual(stepped.x, single.x, places=10)
                    self.assertAlmostEqual(stepped.v, single.v, places=10)

        # 完整 MotionEngine 在 30/60/120 fps 下轨迹完全一致
        traces = []
        for fps in (30, 60, 120):
            eng = MotionEngine(random.Random(42))
            eng.update(0.0, action="hop", action_strength=1.5)
            pose = eng.pose
            for _ in range(3 * fps):
                pose = eng.update(1.0 / fps, locomotion_speed=36.0, gaze=(0.6, -0.2), expression="happy")
            traces.append(pose)
        for other in traces[1:]:
            self.assertAlmostEqual(traces[0].body_angle, other.body_angle, places=9)
            self.assertAlmostEqual(traces[0].head_angle, other.head_angle, places=9)
            self.assertAlmostEqual(traces[0].bob, other.bob, places=9)
            for a, b in zip(traces[0].hair_left, other.hair_left):
                self.assertAlmostEqual(a, b, places=9)

    def test_coeff_cache_hits_and_invalidates_on_parameter_change(self):
        _spring_coeffs.cache_clear()
        s1 = _Spring(0.0, frequency=12.0, damping=1.0)
        s2 = _Spring(0.0, frequency=12.0, damping=1.0)
        s1.step(1.0, 1.0 / 60.0)
        misses_after_first = _spring_coeffs.cache_info().misses
        s2.step(1.0, 1.0 / 60.0)
        self.assertEqual(_spring_coeffs.cache_info().misses, misses_after_first)
        self.assertGreaterEqual(_spring_coeffs.cache_info().hits, 1)

        # 修改弹簧频率后自动重算转移矩阵
        s1.frequency = 24.0
        before = s1.x
        s1.step(2.0, 1.0 / 60.0)
        self.assertNotEqual(s1.x, before)
        self.assertEqual(s1._cached_w, 24.0)

    def test_vertical_acceleration_cold_start_and_dt_bounded_impulse(self):
        # 1. 冷启动首帧无 1/dt 假冲激：静止呼吸前 5 帧 _vertical_inertia 保持微小且平滑
        eng = MotionEngine(random.Random(1))
        for _ in range(5):
            eng.update(MotionEngine.STEP)
            self.assertLess(abs(eng._vertical_inertia.x), 1.0)

        # 2. 阶跃速度脉冲在不同步长下（30Hz / 120Hz / 1000Hz）峰值有界且总冲量守恒
        tau = MotionEngine._BOB_ACCEL_TAU
        delta_v = 10.0  # px/s 速度阶跃
        for fps in (30, 120, 1000):
            dt = 1.0 / fps
            v_filt = 0.0
            impulse = 0.0
            peak_acc = 0.0
            for _ in range(fps):  # 1 秒
                rate = -math.expm1(-dt / tau) / dt
                acc = (delta_v - v_filt) * rate
                v_filt += acc * dt
                impulse += acc * dt
                peak_acc = max(peak_acc, abs(acc))
            # 峰值绝不超过连续极限 delta_v / tau，不会随 1/dt 发散
            self.assertLessEqual(peak_acc, delta_v / tau + 1e-9)
            # 总积分冲量精确守恒等于 delta_v
            self.assertAlmostEqual(impulse, delta_v, places=6)


class RigTransformAndWarpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(ASSETS)

    def test_breath_wisp_and_paint_preserve_world_transform_without_leak(self):
        canvas = QImage(512, 526, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        pose = Pose(huff=0.5, bob=10.0, body_angle=15.0, head_angle=-6.0, look_yaw=0.35, irritation=0.8)

        # 1. 直接测试 _breath_wisp（正负两个方向）不污染 worldTransform 与 opacity
        for huff in (0.5, -0.5):
            p = QPainter(canvas)
            try:
                p.translate(17.5, 23.0)
                p.scale(1.2, 0.95)
                p.rotate(7.0)
                p.setOpacity(0.85)
                before_t = QTransform(p.worldTransform())
                before_op = p.opacity()
                self.rig._breath_wisp(p, replace(pose, huff=huff), huff)
                self.assertEqual(p.worldTransform(), before_t)
                self.assertAlmostEqual(p.opacity(), before_op, places=9)
            finally:
                p.end()

        # 2. 测试完整 PuppetRenderer.paint（常规与 supersampled_mesh 两种模式）零矩阵泄漏
        for supersampled in (False, True):
            p = QPainter(canvas)
            try:
                p.translate(9.0, 5.0)
                p.scale(0.75, 0.75)
                before_t = QTransform(p.worldTransform())
                before_op = p.opacity()
                self.rig.paint(p, pose, speaking=True, supersampled_mesh=supersampled)
                self.assertEqual(p.worldTransform(), before_t)
                self.assertAlmostEqual(p.opacity(), before_op, places=9)
            finally:
                p.end()

    def test_warp_shared_vertex_grid_reduces_calls_and_matches_reference_pixels(self):
        # 1. 验证不同网格规格下 mapping(u, v) 调用次数精确降至 (cols+1)*(rows+1)
        texture = self.rig.parts["body"]
        for cols, rows in ((12, 14), (7, 8), (1, 24)):
            with self.subTest(cols=cols, rows=rows):
                calls = 0

                def linear_map(u, v):
                    nonlocal calls
                    calls += 1
                    return 80.0 + u * 320.0 + 8.0 * math.sin(v * math.pi), 120.0 + v * 300.0

                canvas = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
                canvas.fill(Qt.transparent)
                with QPainter(canvas) as p:
                    self.rig._warp(p, texture, linear_map, columns=cols, rows=rows)

                expected_calls = (cols + 1) * (rows + 1)
                legacy_calls = cols * rows * 4
                self.assertEqual(calls, expected_calls)
                self.assertLess(calls, legacy_calls * 0.55)

        # 2. 对比新共享顶点 _warp 与旧版逐格 _warp 在复杂非线性形变下的像素一致性
        box = self.rig.box("body")

        def nonlinear_mapping(u, v):
            x = box.x() + u * box.width() + 14.0 * math.sin(v * math.pi) * (2.0 * u - 1.0)
            y = box.y() + v * box.height() - 6.0 * math.cos(u * math.pi) * (1.0 - v)
            return x, y

        new_img = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        ref_img = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        new_img.fill(Qt.transparent)
        ref_img.fill(Qt.transparent)
        with QPainter(new_img) as p_new:
            p_new.setRenderHint(QPainter.SmoothPixmapTransform)
            self.rig._warp(p_new, texture, nonlinear_mapping, columns=12, rows=14)
        with QPainter(ref_img) as p_ref:
            p_ref.setRenderHint(QPainter.SmoothPixmapTransform)
            _legacy_warp_reference(p_ref, texture, nonlinear_mapping, columns=12, rows=14)

        b_new = bytes(new_img.constBits())
        b_ref = bytes(ref_img.constBits())
        diffs = [abs(a - b) for a, b in zip(b_new, b_ref)]
        mean_diff = sum(diffs) / len(diffs)
        max_diff = max(diffs)
        self.assertLess(mean_diff, 0.05)
        self.assertLessEqual(max_diff, 4)

    def test_scratch_buffer_pool_reuses_temp_images_without_dirty_writes(self):
        rig = PuppetRenderer(ASSETS)
        rig.clear_buffers()
        self.assertEqual(len(rig._scratch_pool), 0)

        pose_a = Pose(look_yaw=0.55, irritation=0.12, blink=0.25)
        pose_b = Pose(look_yaw=-0.55, irritation=0.12, blink=0.80)

        # 首次渲染应填充 head 与 eye onset 两类临时缓冲
        img_a1 = rig.render(270, pose_a, dpr=1.0)
        head = rig.parts["head_open"]
        head_key = (head.width(), head.height(), head.format())
        eye_key = (220, 66, QImage.Format_ARGB32_Premultiplied)
        self.assertIn(head_key, rig._scratch_pool)
        self.assertIn(eye_key, rig._scratch_pool)
        first_head_id = id(rig._scratch_pool[head_key][0])

        # 第二次渲染复用同一张临时画布且绝不覆盖前一次返回的输出图像
        snap_a1 = bytes(img_a1.constBits())
        img_b = rig.render(270, pose_b, dpr=1.0)
        self.assertEqual(id(rig._scratch_pool[head_key][0]), first_head_id)
        self.assertEqual(bytes(img_a1.constBits()), snap_a1)
        self.assertNotEqual(bytes(img_b.constBits()), snap_a1)

        # 显式释放缓冲池
        rig.clear_buffers()
        self.assertEqual(len(rig._scratch_pool), 0)


class TextureCacheAndFestivalMaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rig = PuppetRenderer(ASSETS)

    def test_shelter_arm_master_cache_capped_at_6_and_clearable(self):
        folder = ASSETS / "umbrella-cels"
        files = sorted(folder.glob("*.png")) + sorted(folder.glob("*.webp"))
        self.assertGreater(len(files), 6)

        paintings = shelter_arm._Paintings(folder)
        self.addCleanup(paintings.close)
        self.assertEqual(paintings.master.cache_info().maxsize, 6)

        for path in files[:10]:
            paintings.master(path)
            self.assertLessEqual(paintings.master.cache_info().currsize, 6)
        self.assertEqual(paintings.master.cache_info().currsize, 6)

        paintings.reduced(files[0], 2)
        self.assertGreater(paintings.reduced.cache_info().currsize, 0)

        # 触发模块级 _drawings 缓存并验证 clear_cache() 全面清空
        shelter_arm.cel_at(0.5, ASSETS)
        self.assertGreater(shelter_arm._drawings.cache_info().currsize, 0)

        shelter_arm.clear_cache()
        self.assertEqual(paintings.master.cache_info().currsize, 0)
        self.assertEqual(paintings.reduced.cache_info().currsize, 0)
        self.assertEqual(shelter_arm._drawings.cache_info().currsize, 0)

    def test_painted_day_hug_clear_cache_clears_all_three_caches(self):
        folder = ASSETS / "day-hug"
        painted_day_hug.clear_cache()
        self.assertEqual(painted_day_hug._exposure.cache_info().currsize, 0)
        self.assertEqual(painted_day_hug._mip.cache_info().currsize, 0)
        self.assertEqual(painted_day_hug._center.cache_info().currsize, 0)

        # 依次填充 _exposure、_mip、_center 三处 LRU 缓存
        painted_day_hug._center(folder, "rest-gather", 0, 2, (10, 10, 32, 32), None)
        self.assertGreater(painted_day_hug._exposure.cache_info().currsize, 0)
        self.assertGreater(painted_day_hug._mip.cache_info().currsize, 0)
        self.assertGreater(painted_day_hug._center.cache_info().currsize, 0)

        painted_day_hug.clear_cache()
        self.assertEqual(painted_day_hug._exposure.cache_info().currsize, 0)
        self.assertEqual(painted_day_hug._mip.cache_info().currsize, 0)
        self.assertEqual(painted_day_hug._center.cache_info().currsize, 0)

    def test_painted_idle_festival_decodes_png_and_lossless_webp_masks_bit_identically(self):
        # 选取一份真实包含 PNG 擦除蒙版的节日差分帧
        src_action = "catch_petal"
        src_key = "christmas"
        src_zip = ASSETS / "festival-costumes" / "painted-idle" / "cels" / src_action / f"{src_key}.zip"
        hdr = Struct("<HHI")
        sample_name = None
        sample_data = None
        with ZipFile(src_zip) as book:
            for name in book.namelist():
                raw = book.read(name)
                _, _, length = hdr.unpack_from(raw)
                if length and len(raw) > hdr.size + length:
                    sample_name = name
                    sample_data = raw
                    break
        self.assertIsNotNone(sample_name, "未找到含擦除蒙版的测试帧")

        x, y, length = hdr.unpack_from(sample_data)
        end = hdr.size + length
        png_mask_bytes = sample_data[end:]
        self.assertTrue(png_mask_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

        # 将同一擦除蒙版无损转码为 VP8L WebP（RIFF....WEBP）
        mask_img = QImage.fromData(png_mask_bytes, "PNG").convertToFormat(QImage.Format_Grayscale8)
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        self.assertTrue(mask_img.save(buf, "WEBP", 100))
        webp_mask_bytes = bytes(buf.data())
        self.assertEqual(webp_mask_bytes[:4], b"RIFF")
        self.assertEqual(webp_mask_bytes[8:12], b"WEBP")
        self.assertIn(b"VP8L", webp_mask_bytes)

        # 1. _decode_mask 对 PNG 与无损 WebP 输出比特级完全一致
        dec_png = painted_idle_festival._decode_mask(png_mask_bytes)
        dec_webp = painted_idle_festival._decode_mask(webp_mask_bytes)
        self.assertEqual(dec_png.size(), dec_webp.size())
        self.assertEqual(dec_png.format(), QImage.Format_Grayscale8)
        self.assertEqual(dec_webp.format(), QImage.Format_Grayscale8)
        self.assertEqual(bytes(dec_png.constBits()), bytes(dec_webp.constBits()))

        # 2. _decode_patch_bytes 与完整 dress_cel 流程对比原 PNG 蒙版 vs 无损 WebP 蒙版比特级完全一致
        webp_frame_data = sample_data[:end] + webp_mask_bytes
        px_png, py_png, color_png, erase_png = painted_idle_festival._decode_patch_bytes(sample_data, "png")
        px_webp, py_webp, color_webp, erase_webp = painted_idle_festival._decode_patch_bytes(webp_frame_data, "webp")
        self.assertEqual((px_png, py_png), (px_webp, py_webp))
        self.assertEqual(bytes(color_png.constBits()), bytes(color_webp.constBits()))
        self.assertEqual(bytes(erase_png.constBits()), bytes(erase_webp.constBits()))

        # 3. 构造完整临时目录树跑通 dress_cel 端到端解码合成
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            action_dir = root / "idle-painted" / src_action
            action_dir.mkdir(parents=True)
            fest_cels = root / "festival-costumes" / "painted-idle" / "cels" / src_action
            fest_cels.mkdir(parents=True)

            # 创建纯底图 drawings.zip，放一帧测试底图
            base_img = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
            base_img.fill(QColor(120, 180, 210, 255))
            base_buf = QBuffer()
            base_buf.open(QIODevice.WriteOnly)
            base_img.save(base_buf, "WEBP", 95)
            with ZipFile(action_dir / "drawings.zip", "w") as z:
                z.writestr("0-1/05.webp", bytes(base_buf.data()))

            with ZipFile(fest_cels / "christmas.zip", "w") as z:
                z.writestr("0-1/05.webp", sample_data)
            with ZipFile(fest_cels / "new_year.zip", "w") as z:
                z.writestr("0-1/05.webp", webp_frame_data)

            try:
                painted_idle.close_archives()
                painted_idle_festival.close_archives()
                base_art = painted_idle._cel(action_dir, 0, 1, 5)
                out_png = painted_idle_festival.dress_cel(action_dir, 0, 1, 5, base_art, "christmas")
                out_webp = painted_idle_festival.dress_cel(action_dir, 0, 1, 5, base_art, "new_year")
                self.assertNotEqual(bytes(out_png.constBits()), bytes(base_art.constBits()))
                self.assertEqual(bytes(out_png.constBits()), bytes(out_webp.constBits()))
            finally:
                painted_idle.close_archives()
                painted_idle_festival.close_archives()

        # 4. 损坏的蒙版字节抛出 ValueError
        bad_frame = sample_data[:end] + b"NOT_A_VALID_IMAGE_HEADER"
        with self.assertRaises(ValueError):
            painted_idle_festival._decode_patch_bytes(bad_frame, "corrupt")

    def test_painted_idle_festival_prefetch_bounded_lru_and_cleanup(self):
        path = ASSETS / "idle-painted" / "catch_petal"
        painted_idle_festival.close_archives()
        self.addCleanup(painted_idle_festival.close_archives)

        # 顺序播放两帧，触发后台单帧相邻预读第 3 帧补丁
        for idx in (1, 2):
            art = painted_idle._cel(path, 0, 1, idx)
            painted_idle_festival.dress_cel(path, 0, 1, idx, art, "christmas")

        # 提交空任务到单线程预读池以同步等待前一预读完成
        painted_idle_festival._PREFETCH_EXECUTOR.submit(lambda: None).result(timeout=5.0)
        expected_next = (path.resolve(), 0, 1, 3, "christmas")
        with painted_idle_festival._LOCK:
            self.assertIn(expected_next, painted_idle_festival._PATCH_CACHE)
            self.assertLessEqual(len(painted_idle_festival._PATCH_CACHE), painted_idle_festival._PATCH_CACHE_MAX)

        # 继续推进多帧，验证小容量 LRU 严格受控
        for idx in range(3, 10):
            art = painted_idle._cel(path, 0, 1, idx)
            painted_idle_festival.dress_cel(path, 0, 1, idx, art, "christmas")
        painted_idle_festival._PREFETCH_EXECUTOR.submit(lambda: None).result(timeout=5.0)
        with painted_idle_festival._LOCK:
            self.assertLessEqual(len(painted_idle_festival._PATCH_CACHE), painted_idle_festival._PATCH_CACHE_MAX)
        self.assertLessEqual(painted_idle_festival._dressed.cache_info().currsize, 4)

        # close_archives() 彻底释放 ZipFile、补丁缓存与 LRU 缓存
        painted_idle_festival.close_archives()
        painted_idle_festival._PREFETCH_EXECUTOR.submit(lambda: None).result(timeout=5.0)
        with painted_idle_festival._LOCK:
            self.assertEqual(len(painted_idle_festival._BOOKS), 0)
            self.assertEqual(len(painted_idle_festival._PATCH_CACHE), 0)
            self.assertEqual(len(painted_idle_festival._LAST_FRAME), 0)
        self.assertEqual(painted_idle_festival._dressed.cache_info().currsize, 0)
        self.assertEqual(painted_idle_festival._rest.cache_info().currsize, 0)


if __name__ == "__main__":
    unittest.main()

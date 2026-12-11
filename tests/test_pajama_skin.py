"""覆盖居家睡衣（MV 联动）全身皮肤加载、透明通道校验、切换持久化、动作点播与热扩充能力的回归测试。"""
from datetime import datetime
import os
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import main
from pajama_skin import (
    PAJAMA_ACTIONS,
    PajamaSkinRenderer,
    choose_pajama_action,
    is_pajama_skin_available,
)
from settings_store import SKINS, Store


# C 级 bytes.translate 查表：用于精准像素 alpha 分类统计
_TBL_OPAQUE = bytes(1 if v >= 200 else 0 for v in range(256))
_TBL_SEMI = bytes(1 if 20 <= v < 200 else 0 for v in range(256))
_TBL_TRANSP = bytes(1 if v < 20 else 0 for v in range(256))


class _SkipRaster(Exception):
    """内部控制流异常：仅在非断言预热帧中于弹簧状态更新完毕后跳过 512px 光栅化。"""


def _step_springs_only(rig, fn, *args, **kwargs):
    """完整运行生产代码中的弹簧步进与目标插值，仅跳过无消费对象的画布光栅化。"""
    orig = rig._begin_canvas

    def _stop(_size, _dpr):
        raise _SkipRaster()

    rig._begin_canvas = _stop
    try:
        fn(*args, **kwargs)
    except _SkipRaster:
        pass
    finally:
        rig._begin_canvas = orig


def _rgba_data(img: QImage) -> tuple[bytes, int, int, int]:
    """统一转换为平台无关 RGBA8888 字节缓冲区，避免逐像素 QImage.pixelColor 开销。"""
    rgba = img if img.format() == QImage.Format_RGBA8888 else img.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _has_edge_ink(buf: bytes, bpl: int, x: int, y0: int, y1: int, step: int = 4, threshold: int = 60) -> bool:
    col = buf[y0 * bpl + x * 4 + 3 : y1 * bpl + x * 4 + 3 : step * bpl]
    return bool(col) and max(col) > threshold


def _row_max_alpha(buf: bytes, bpl: int, y: int, x0: int, x1: int, step: int = 1) -> int:
    row = buf[y * bpl + x0 * 4 + 3 : y * bpl + x1 * 4 + 3 : step * 4]
    return max(row) if row else 0


class PajamaSkinAssetAndRendererTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = main.ROOT / "assets"
        cls.renderer = PajamaSkinRenderer(cls.assets)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "renderer", None) is not None:
            cls.renderer.close_clips()

    def setUp(self):
        # 每个用例前重置共享渲染器的瞬态播放/弹簧计时状态，确保用例间完全隔离
        r = self.renderer
        r._music_action = None
        r._sing_clip_action = None
        r._sing_clip_phase = 0.0
        r._sing_clip_last_t = -1.0
        r._smooth_sound = 0.35
        r._smooth_sound_last_t = -1.0
        r._smooth_gaze_x = 0.0
        r._smooth_gaze_y = 0.0
        r._smooth_touch = 0.0
        r._idle_last_phase = None
        if r.rig is not None:
            rig = r.rig
            rig._last_boxing_t = -1.0
            rig._last_gaming_t = -1.0
            rig._last_dj_t = -1.0
            rig._last_singing_t = -1.0
            rig._last_eating_t = -1.0
            rig._last_tamb_t = -1.0
            rig._last_mara_t = -1.0
            rig._last_bat_t = -1.0
            rig._last_cat_t = -1.0
            rig._hair_spring_l.reset()
            rig._hair_spring_r.reset()

    def test_pajama_base_and_ready_actions_have_clean_transparent_alpha(self):
        assets = self.assets
        self.assertTrue(is_pajama_skin_available(assets))
        renderer = self.renderer
        ready = renderer.available_actions()
        for key in ("mv_gaming", "mv_boxing", "mv_singing", "mv_eating", "mv_dj"):
            self.assertIn(key, ready, msg=f"缺少已上线动作: {key}")

        # 验证每张基础图和 5 套动作帧四角完全透明、主体完整且站姿高度对齐原版花间汉服
        for name, img in renderer.base_frames.items():
            self.assertEqual((img.width(), img.height()), (512, 512), msg=name)
            for cx, cy in ((2, 2), (509, 2), (2, 509), (509, 509)):
                self.assertEqual(img.pixelColor(cx, cy).alpha(), 0, msg=f"{name} 角点不透明")
        buf, _, _, bpl = _rgba_data(renderer.base_frames["idle_open"])
        ys = [y for y in range(512) if _row_max_alpha(buf, bpl, y, 0, 512, step=4) > 20]
        self.assertGreaterEqual(ys[-1] - ys[0] + 1, 470, msg="站姿高度应与原版花间汉服对齐")

        expected_min_frames = {
            "mv_gaming": 6,
            "mv_boxing": 4,
            "mv_singing": 4,
            "mv_eating": 4,
            "mv_dj": 4,
        }
        for key, min_cnt in expected_min_frames.items():
            frames = renderer.action_frames(key)
            self.assertGreaterEqual(len(frames), min_cnt, msg=f"{key} 帧数不足")
            for idx, img in enumerate(frames):
                self.assertEqual((img.width(), img.height()), (512, 512))
                self.assertEqual(img.pixelColor(2, 2).alpha(), 0, msg=f"{key}[{idx}] 左上角不透明")
                self.assertGreater(img.pixelColor(256, 260).alpha(), 200, msg=f"{key}[{idx}] 主体缺失")

    def test_choreography_is_grounded_and_smoothly_transitions(self):
        from motion import Pose

        renderer = self.renderer
        # 打游戏任意时刻盘腿贴地不浮空（ty 恒为 0）
        gaming_frames = renderer.action_frames("mv_gaming")
        for t in (0.4, 1.5, 3.0, 4.9, 6.6):
            _, params = renderer._compose_action("mv_gaming", gaming_frames, t)
            self.assertEqual(params["ty"], 0.0)
        # 打拳击、干饭时间、打 DJ 均贴地且完整遍历各关键帧
        for key, step_dt, steps, expect_grounded in (
            ("mv_boxing", 0.1, 24, True),
            ("mv_eating", 0.2, 22, True),
            ("mv_dj", 0.2, 18, True),
            ("mv_singing", 0.25, 20, False),
        ):
            frames = renderer.action_frames(key)
            seen = set()
            for step in range(steps):
                frame, params = renderer._compose_action(key, frames, step * step_dt)
                if expect_grounded:
                    self.assertEqual(params["ty"], 0.0, msg=f"{key} 不应离地浮空")
                seen.add(frames.index(frame))
            self.assertGreaterEqual(len(seen), 4, msg=f"{key} 编舞未覆盖全部 4 个关键帧")
        # 唱歌模式在 0s(拿麦唱歌) 与 12s(打 DJ 搓盘) 之间平滑轮换
        sing_a = renderer.render_singing(220, 1.2, dpr=1.5, sound_level=0.7)
        sing_b = renderer.render_singing(220, 12.2, dpr=1.5, sound_level=0.7)
        self.assertFalse(sing_a.isNull())
        self.assertFalse(sing_b.isNull())
        self.assertNotEqual(sing_a, sing_b)
        # Squash-Pop 进场/退场与柔性脊柱渲染均产出非空有效帧
        pose = Pose()
        for t in (0.04, 0.16, 0.25, 7.80, 7.94):
            img = renderer.render_daily(
                220, pose, dpr=1.5, phase=t,
                active_action="mv_gaming", action_elapsed=t, action_remaining=8.0 - t,
            )
            self.assertFalse(img.isNull())
            self.assertEqual(img.pixelColor(2, 2).alpha(), 0)

    def test_layered_rig_drag_physics_and_60fps_continuous_boxing(self):
        from motion import MotionEngine

        renderer = self.renderer
        self.assertIsNotNone(renderer.rig, "居家睡衣真分层骨骼应已就绪")
        self.assertTrue(renderer.rig.has_boxing_rig(), "居家睡衣拳击连续骨骼配件应已就绪")

        # 真实 120Hz MotionEngine 拖动甩尾：左右拖动产出的画面必须显著随物理弹簧变化
        eng = MotionEngine()
        for _ in range(20):
            p_right = eng.update(1 / 60, dragging=True, carry_speed=220.0)
        img_right = renderer.render_daily(220, p_right, dpr=1.5, dragging=True)
        for _ in range(24):
            p_left = eng.update(1 / 60, dragging=True, carry_speed=-220.0)
        img_left = renderer.render_daily(220, p_left, dpr=1.5, dragging=True)
        self.assertFalse(img_right.isNull())
        self.assertFalse(img_left.isNull())
        self.assertNotEqual(img_right, img_left)

        # 60fps 连续骨骼拳击样板：出拳推进期间相邻 0.04s 帧必须连续变化而非静图硬停，且全周期无跳变断层
        pose = MotionEngine().update(1 / 60)
        b_a = renderer.render_daily(220, pose, dpr=1.5, active_action="mv_boxing", action_elapsed=0.62, action_remaining=6.6)
        b_b = renderer.render_daily(220, pose, dpr=1.5, active_action="mv_boxing", action_elapsed=0.66, action_remaining=6.56)
        b_c = renderer.render_daily(220, pose, dpr=1.5, active_action="mv_boxing", action_elapsed=0.70, action_remaining=6.50)
        self.assertNotEqual(b_a, b_b)
        self.assertNotEqual(b_b, b_c)

        # 验证打拳击 6 阶一体手绘替换臂严格短萌等长守恒（严防手臂变长穿模回归）
        self.assertEqual(len(renderer.rig.boxing_arm_cels.get("left", [])), 6, "应加载全部 6 阶左拳一体手绘替换臂")
        self.assertEqual(len(renderer.rig.boxing_arm_cels.get("right", [])), 6, "应加载全部 6 阶右拳一体手绘替换臂")
        for cel in renderer.rig.boxing_arm_cels["right"]:
            self.assertLessEqual(cel["w"], 156.0, msg=f"拳击臂宽超限存在手臂伸长风险: {cel['w']:.1f}px")
        self.assertIn("gaming_arms_pad", renderer.rig.props, "应加载完整一体手绘打游戏双弯袖手柄")

        # 验证打拳击 60fps 完整周期（跨越 t=2.60 回绕点）弹簧轨迹处处 C1 平滑无速度突跳
        renderer.rig._last_boxing_t = -1.0
        lx_vals, body_vals = [], []
        for i in range(190):
            t_cur = 0.02 + i / 60.0
            _step_springs_only(renderer.rig, renderer.rig.render_boxing, 256, pose, t_cur, dpr=1.0, remaining=6.0)
            if t_cur >= 0.40:
                lx_vals.append(renderer.rig._box_springs["lx"].x)
                body_vals.append(renderer.rig._box_springs["body_angle"].x)
        max_dlx = max(abs(b - a) for a, b in zip(lx_vals, lx_vals[1:]))
        max_db = max(abs(b - a) for a, b in zip(body_vals, body_vals[1:]))
        self.assertLessEqual(max_dlx, 15.0, msg=f"拳击左拳存在单帧瞬移跳变: {max_dlx:.2f}px")
        self.assertLessEqual(max_db, 1.8, msg=f"拳击躯干角度存在单帧顿挫: {max_db:.2f}deg")

        # 60fps 真分层骨骼「打游戏」：相邻 0.05s 帧必须连续变化，且进退场全程颈部实体相连无断头缝
        self.assertTrue(renderer.rig.has_gaming_rig(), "居家睡衣打游戏真分层骨骼部件应已就绪")
        g_a = renderer.render_daily(220, pose, dpr=1.5, active_action="mv_gaming", action_elapsed=0.70, action_remaining=7.3)
        g_b = renderer.render_daily(220, pose, dpr=1.5, active_action="mv_gaming", action_elapsed=0.75, action_remaining=7.25)
        g_c = renderer.render_daily(220, pose, dpr=1.5, active_action="mv_gaming", action_elapsed=3.10, action_remaining=4.90)
        self.assertNotEqual(g_a, g_b)
        self.assertNotEqual(g_b, g_c)
        renderer.rig._last_gaming_t = -1.0
        for t_check, rem_check in ((0.16, 7.84), (0.36, 7.64), (3.10, 4.90), (7.84, 0.16)):
            g_full = renderer.rig.render_gaming(512, pose, t_check, dpr=1.0, remaining=rem_check)
            buf, _, _, bpl = _rgba_data(g_full)
            # 沿中轴带宽 x=240..272 从额头到腰部 (y=210..355) 每行均应有实体像素相连（绝无断头透明缝）
            row_max_alphas = [
                _row_max_alpha(buf, bpl, y, 240, 273, step=2)
                for y in range(210, 355, 4)
            ]
            self.assertTrue(all(a > 120 for a in row_max_alphas), msg=f"打游戏 t={t_check} 颈部出现断层缝隙")

    def test_continuous_single_base_face_and_no_hair_tuck_after_drag(self):
        from motion import MotionEngine, Pose

        renderer = self.renderer
        rig = renderer.rig
        self.assertIsNotNone(rig)

        # 1. 连续眨眼、连续说话与连续鼓腮均应产出互不相同的真实中间帧（非 PPT 硬切）
        blink_frames = [rig.render_daily(256, Pose(blink=b), dpr=1.0) for b in (0.0, 0.45, 0.85, 1.0)]
        for i in range(len(blink_frames) - 1):
            self.assertNotEqual(blink_frames[i], blink_frames[i + 1], msg=f"眨眼中间帧 {i} 缺少连续过渡")

        talk_frames = [rig.render_daily(256, Pose(mouth_open=m), dpr=1.0) for m in (0.0, 0.35, 0.85)]
        for i in range(len(talk_frames) - 1):
            self.assertNotEqual(talk_frames[i], talk_frames[i + 1], msg=f"说话口型中间帧 {i} 缺少连续过渡")

        pout_frames = [rig.render_daily(256, Pose(irritation=v), dpr=1.0) for v in (0.0, 0.50, 1.0)]
        for i in range(len(pout_frames) - 1):
            self.assertNotEqual(pout_frames[i], pout_frames[i + 1], msg=f"鼓腮中间帧 {i} 缺少连续过渡")

        # 2. 单底图脸型轮廓锁死：中立、拎起笑眼、张嘴说话、闭眼四种表情下头顶与下巴边界严格 0px 跳变
        def head_y_bounds(img: QImage):
            buf, _, _, bpl = _rgba_data(img)
            ys = [y for y in range(0, 275) if _row_max_alpha(buf, bpl, y, 175, 338, step=2) > 30]
            return ys[0], ys[-1]

        ref_bounds = head_y_bounds(rig.render_daily(512, Pose(), dpr=1.0))
        for label, pose in (
            ("cuddle_eyes", Pose(cuddle=0.9, cuddle_eyes=True)),
            ("talk", Pose(mouth_open=0.85)),
            ("blink", Pose(blink=1.0)),
        ):
            self.assertEqual(head_y_bounds(rig.render_daily(512, pose, dpr=1.0)), ref_bounds, msg=f"{label} 导致脸型高度跳变")

        # 3. 取消发束内推收起：拖前静止与拖后恢复静止双马尾外展跨度一致且接近定妆原图（无永久收起）
        def hair_span_x(img: QImage):
            buf, w, _, bpl = _rgba_data(img)
            xs = [
                x for x in range(0, w, 2)
                if _has_edge_ink(buf, bpl, x, 100, 460, step=4, threshold=25)
            ]
            return xs[-1] - xs[0] + 1

        eng = MotionEngine()
        img_before = rig.render_daily(512, eng.update(1 / 60), dpr=1.0)
        for _ in range(20):
            eng.update(1 / 60, dragging=True, carry_speed=260.0)
        for _ in range(24):
            eng.update(1 / 60, dragging=True, carry_speed=-260.0)
        for _ in range(180):
            p_after = eng.update(1 / 60, dragging=False, carry_speed=0.0)
        img_after = rig.render_daily(512, p_after, dpr=1.0)

        span_base = hair_span_x(renderer.base_frames["idle_open"])
        span_before = hair_span_x(img_before)
        span_after = hair_span_x(img_after)
        self.assertLessEqual(abs(span_before - span_after), 4, msg=f"拖后双马尾发生残留收起: {span_before} -> {span_after}")
        self.assertGreaterEqual(span_after, span_base - 10, msg=f"静态双马尾过窄收起: {span_after} vs base {span_base}")

    def test_boxing_and_gaming_transition_preserves_neck_length(self):
        from motion import Pose

        renderer = self.renderer
        rig = renderer.rig
        self.assertIsNotNone(rig)
        pose = Pose()

        def measure_chin_to_collar_span(img: QImage) -> int:
            """沿中轴 x=256 测量鼻下至大圆领上缘的完整肤色跨度（跨过微笑/撇嘴细线），精确捕捉任何脖子异常拉伸。"""
            buf, _, _, bpl = _rgba_data(img)
            # 扫描脸部到领口附近所有肤色 y（嘴唇细线高度仅 2..5px，合并间隔 <= 12px 的连续肤色区间）
            skin_ys = []
            x_off = 256 * 4
            for y in range(170, 360):
                off = y * bpl + x_off
                r, g, b, a = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
                if a > 200 and r > 220 and g > 170 and b > 150 and (r - b) > 12:
                    skin_ys.append(y)
            self.assertTrue(skin_ys, "中轴线上未检测到完整面部+颈部皮肤区域")
            clusters = []
            st = prev = skin_ys[0]
            for y in skin_ys[1:]:
                if y - prev <= 12:
                    prev = y
                else:
                    clusters.append((st, prev))
                    st = prev = y
            clusters.append((st, prev))
            top_y, bot_y = max(clusters, key=lambda r: r[1] - r[0])
            return bot_y - top_y

        ref_span = measure_chin_to_collar_span(rig.render_daily(512, pose, dpr=1.0))

        # 1. 打拳击进场/深蹲蓄力/退场全程：头与躯干领口严格刚体耦合，脖子绝不拉长
        rig._last_boxing_t = -1.0
        box_checks = {3, 8, 13, 33}
        for step in range(40):
            t_cur = step / 60.0
            if step in box_checks:
                img = rig.render_boxing(512, pose, t_cur, dpr=1.0, remaining=6.0)
                span = measure_chin_to_collar_span(img)
                self.assertLessEqual(
                    abs(span - ref_span), 5,
                    msg=f"打拳击 t={t_cur:.2f} 出现脖子异常拉伸: span={span}px vs ref={ref_span}px",
                )
            else:
                _step_springs_only(rig, rig.render_boxing, 512, pose, t_cur, dpr=1.0, remaining=6.0)

        # 2. 打游戏站姿下蹲 → 切入鸭子坐 → 坐稳全程：禁止拉高 gaming_body，脖子高度始终与站姿一致
        rig._last_gaming_t = -1.0
        game_checks = {4, 9, 11, 17, 36}
        for step in range(42):
            t_cur = step / 60.0
            if step in game_checks:
                img = rig.render_gaming(512, pose, t_cur, dpr=1.0, remaining=7.5)
                span = measure_chin_to_collar_span(img)
                self.assertLessEqual(
                    abs(span - ref_span), 5,
                    msg=f"打游戏 t={t_cur:.2f} 出现脖子异常拉伸: span={span}px vs ref={ref_span}px",
                )
            else:
                _step_springs_only(rig, rig.render_gaming, 512, pose, t_cur, dpr=1.0, remaining=7.5)

    def test_dj_layered_rig_fixed_deck_height_and_smooth_arm_transitions(self):
        from motion import Pose

        renderer = self.renderer
        rig = renderer.rig
        self.assertIsNotNone(rig)
        self.assertTrue(rig.has_dj_rig(), "打 DJ 真分层骨骼（固定台面/清透星星墨镜/6 阶等长胖袖）应已就绪")
        self.assertIn("left", rig.dj_arm_cels)
        self.assertEqual(len(rig.dj_arm_cels.get("right", [])), 6, "应加载全部 6 阶等长短萌胖袖 DJ 右臂")

        pose = Pose()
        rig._last_dj_t = -1.0
        r_steps = []
        deck_bot_ys = []
        sample_frames = []
        sample_steps = {24, 48, 72, 82, 94, 114, 144, 160, 186, 214, 232}
        for i in range(250):
            t_cur = i / 60.0
            if i in sample_steps:
                img = rig.render_dj(512, pose, t_cur, dpr=1.0, remaining=8.0)
                r_steps.append(rig._dj_springs["r_step"].x)
                sample_frames.append(img)
                buf, _, _, bpl = _rgba_data(img)
                x_off = 256 * 4
                border_ys = []
                for y in range(340, 418):
                    off = y * bpl + x_off
                    r, g, b, a = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
                    if a > 220 and (0.299 * r + 0.587 * g + 0.114 * b) < 165:
                        border_ys.append(y)
                self.assertTrue(border_ys, f"DJ 帧 step={i} 未检测到固定 DJ 台边框")
                deck_bot_ys.append(max(border_ys))
                # 验证双马尾甩动完全留在 512px 画布安全区内，0px 贴边截断！
                left_edge_ink = _has_edge_ink(buf, bpl, 1, 60, 480, step=4, threshold=60)
                right_edge_ink = _has_edge_ink(buf, bpl, 510, 60, 480, step=4, threshold=60)
                self.assertFalse(left_edge_ink or right_edge_ink, msg=f"DJ 帧 step={i} 双马尾超出画布边界发生切边")
            else:
                _step_springs_only(rig, rig.render_dj, 512, pose, t_cur, dpr=1.0, remaining=8.0)
                r_steps.append(rig._dj_springs["r_step"].x)

        # 1. DJ 台在完整表演周期内必须 0.00px 高度漂移
        self.assertEqual(
            max(deck_bot_ys) - min(deck_bot_ys), 0,
            msg=f"DJ 台在表演过程中高度发生漂移: {deck_bot_ys}",
        )
        # 2. 右臂 6 阶连续曲线单调平滑推进（覆盖 Step 0 -> 5 全部过渡阶，杜绝 PPT 巨幅硬跳）
        max_drs = max(abs(b - a) for a, b in zip(r_steps, r_steps[1:]))
        self.assertLessEqual(max_drs, 0.25, msg=f"DJ 右臂存在大幅瞬移跳切: max_drs={max_drs:.3f}")
        self.assertGreater(max(r_steps), 4.7, "DJ 右臂应平滑演进至 Step 5 胖袖指天阶段")
        # 3. 连续 60fps 画面真实变化 + 唱歌模式 DJ 轮换段走真分层渲染
        for a, b in zip(sample_frames, sample_frames[1:]):
            self.assertNotEqual(a, b)
        sing_dj = renderer.render_singing(220, 12.5, dpr=1.0, sound_level=0.7)
        self.assertFalse(sing_dj.isNull())

    def test_singing_and_eating_layered_rigs_continuous_and_in_bounds(self):
        from motion import Pose

        renderer = self.renderer
        rig = renderer.rig
        self.assertIsNotNone(rig)
        self.assertTrue(rig.has_singing_rig(), "拿麦唱歌真分层骨骼应已就绪")
        self.assertTrue(rig.has_eating_rig(), "干饭时间真分层骨骼应已就绪")
        self.assertEqual(len(rig.singing_arm_cels.get("right", [])), 5)
        self.assertEqual(len(rig.eating_arm_cels.get("chops", [])), 5)

        pose = Pose()
        # 1. 拿麦唱歌：覆盖起唱、挥手、双手捧麦闭眼、高潮弯月欢唱，且 0px 贴边切边
        rig._last_singing_t = -1.0
        sing_frames = []
        sing_samples = {28, 78, 100, 172, 238}
        for i in range(290):
            if i in sing_samples:
                img = rig.render_singing(512, pose, i / 60.0, dpr=1.0, remaining=6.0)
                sing_frames.append(img)
                buf, _, _, bpl = _rgba_data(img)
                self.assertFalse(_has_edge_ink(buf, bpl, 1, 60, 480, step=4, threshold=60))
                self.assertFalse(_has_edge_ink(buf, bpl, 510, 60, 480, step=4, threshold=60))
            else:
                _step_springs_only(rig, rig.render_singing, 512, pose, i / 60.0, dpr=1.0, remaining=6.0)
        for a, b in zip(sing_frames, sing_frames[1:]):
            self.assertNotEqual(a, b)
        # 唱歌模式 0..10s 应同样走真分层拿麦唱歌
        self.assertFalse(renderer.render_singing(220, 2.5, dpr=1.0, sound_level=0.65).isNull())

        # 2. 干饭时间：覆盖碗边夹饭、喂进小嘴、仓鼠鼓腮嚼嚼嚼、幸福眯眼笑，且 0px 贴边切边
        rig._last_eating_t = -1.0
        eat_frames = []
        max_puff = 0.0
        eat_samples = {28, 66, 82, 126, 268}
        for i in range(300):
            if i in eat_samples:
                img = rig.render_eating(512, pose, i / 60.0, dpr=1.0, remaining=6.0)
                max_puff = max(max_puff, rig._eat_springs["chew_puff"].x)
                eat_frames.append(img)
                buf, _, _, bpl = _rgba_data(img)
                self.assertFalse(_has_edge_ink(buf, bpl, 1, 60, 480, step=4, threshold=60))
                self.assertFalse(_has_edge_ink(buf, bpl, 510, 60, 480, step=4, threshold=60))
            else:
                _step_springs_only(rig, rig.render_eating, 512, pose, i / 60.0, dpr=1.0, remaining=6.0)
                max_puff = max(max_puff, rig._eat_springs["chew_puff"].x)
        self.assertGreater(max_puff, 0.75, "干饭时间应真实触发仓鼠鼓腮咀嚼变形")
        for a, b in zip(eat_frames, eat_frames[1:]):
            self.assertNotEqual(a, b)

    def test_remaining_four_mv_nine_grid_layered_rigs(self):
        from motion import Pose

        renderer = self.renderer
        rig = renderer.rig
        self.assertIsNotNone(rig)
        self.assertEqual(len(renderer.available_actions()), 9, f"应热解锁 MV 九宫格全部 9 大动作: {renderer.available_actions()}")
        for has_fn in ("has_tambourine_rig", "has_maracas_rig", "has_baseball_rig", "has_pet_cat_rig"):
            self.assertTrue(getattr(rig, has_fn)(), f"{has_fn} 应已就绪")

        pose = Pose()
        for act_key, check_steps in (
            ("mv_tambourine", (26, 88, 144, 186)),
            ("mv_maracas", (24, 86, 150, 190)),
            ("mv_baseball", (24, 76, 98, 138)),
            ("mv_pet_cat", (28, 84, 156, 232)),
        ):
            frames = []
            # 24fps 流式视频包渲染是纯时间函数（无跨帧弹簧依赖），直接渲染采样帧即可；
            # 若无视频包走回退弹簧骨骼，则保留逐帧推进以确保弹簧收敛。
            step_iter = check_steps if renderer.has_video_clip(act_key) else range(max(check_steps) + 2)
            check_set = set(check_steps)
            for i in step_iter:
                img = renderer.render_daily(512, pose, dpr=1.0, active_action=act_key, action_elapsed=i / 60.0, action_remaining=6.0)
                if i in check_set:
                    frames.append(img)
                    buf, _, _, bpl = _rgba_data(img)
                    self.assertEqual(buf[2 * bpl + 2 * 4 + 3], 0, msg=f"{act_key} step={i} 左上角未透明")
                    self.assertEqual(buf[2 * bpl + 509 * 4 + 3], 0, msg=f"{act_key} step={i} 右上角未透明")
                    if act_key in ("mv_tambourine", "mv_pet_cat"):
                        self.assertFalse(_has_edge_ink(buf, bpl, 1, 60, 480, step=4, threshold=60), msg=f"{act_key} step={i} 左切边")
                        self.assertFalse(_has_edge_ink(buf, bpl, 510, 60, 480, step=4, threshold=60), msg=f"{act_key} step={i} 右切边")
            for a, b in zip(frames, frames[1:]):
                self.assertNotEqual(a, b, msg=f"{act_key} 连续帧应动态变化")

        # 唱歌模式 4 套音乐轮换（0s 唱歌手绘 / 12s DJ 骨骼 / 22s 铃鼓手绘 / 32s 沙锤手绘）全部顺滑输出
        for t_slot in (2.5, 12.5, 22.5, 32.5):
            img = renderer.render_singing(220, t_slot, dpr=1.0, sound_level=0.72)
            self.assertFalse(img.isNull(), msg=f"唱歌轮换 t={t_slot} 渲染为空")

    def test_six_handdrawn_fullbody_sequences_rigidly_aligned_and_active(self):
        """校验 6 套推倒重画的完整一体手绘逐帧动作（9~10 帧/动作）已全部激活、脚底刚性对齐、0 切边且无代码歪斜扭曲。"""
        from motion import Pose

        renderer = self.renderer
        pose = Pose()
        expected = {
            "mv_singing": 9,
            "mv_eating": 9,
            "mv_pet_cat": 10,
            "mv_tambourine": 9,
            "mv_maracas": 9,
            "mv_baseball": 9,
        }
        for act_key, min_frames in expected.items():
            self.assertTrue(renderer._has_handdrawn_sequence(act_key), msg=f"{act_key} 应优先启用高密度手绘逐帧序列")
            frames = renderer.action_frames(act_key)
            self.assertGreaterEqual(len(frames), min_frames, msg=f"{act_key} 手绘帧数不足: {len(frames)} < {min_frames}")

            # 校验脚底刚性对齐（漂移 <= 2px）与四边零切边
            foot_ys = []
            for idx, fr in enumerate(frames):
                buf, w, h, bpl = _rgba_data(fr)
                self.assertEqual(w, 512)
                self.assertEqual(h, 512)
                self.assertEqual(buf[2 * bpl + 2 * 4 + 3], 0, msg=f"{act_key}[{idx}] 左上角未透明")
                self.assertFalse(_has_edge_ink(buf, bpl, 1, 20, 500, step=4, threshold=60), msg=f"{act_key}[{idx}] 左切边")
                self.assertFalse(_has_edge_ink(buf, bpl, 510, 20, 500, step=4, threshold=60), msg=f"{act_key}[{idx}] 右切边")
                bot = 0
                for y in range(509, 439, -1):
                    if _row_max_alpha(buf, bpl, y, 120, 392, step=4) > 80:
                        bot = y
                        break
                foot_ys.append(bot)
            self.assertLessEqual(max(foot_ys) - min(foot_ys), 2, msg=f"{act_key} 脚底基准未刚性对齐: {foot_ys}")

            # 校验播放参数 0 旋转/0 弯曲（不把碗、猫、话筒、球棒拧歪）且连续播放输出不同帧
            _, params = renderer._compose_action(act_key, frames, 0.80)
            self.assertEqual(params["angle"], 0.0, msg=f"{act_key} 严禁叠加代码旋转")
            self.assertEqual(params["bend"], 0.0, msg=f"{act_key} 严禁叠加代码弯曲")
            out_a = renderer.render_daily(320, pose, dpr=1.0, active_action=act_key, action_elapsed=0.35, action_remaining=6.0)
            out_b = renderer.render_daily(320, pose, dpr=1.0, active_action=act_key, action_elapsed=1.05, action_remaining=5.3)
            self.assertNotEqual(out_a, out_b, msg=f"{act_key} 手绘逐帧播放应随时间推进")

    def test_veo_24fps_streaming_video_clip_playback(self):
        """校验 MV 九宫格全部 9 大动作的 24fps 透明流式动画包 (clip.zip / clip_v2.zip) 均已生效、按需 LRU 解码且退场直连日常骨骼。"""
        from motion import Pose

        renderer = self.renderer
        pose = Pose()
        clip_actions = tuple(PAJAMA_ACTIONS.keys())
        self.assertEqual(len(clip_actions), 9)
        for act_key in clip_actions:
            self.assertTrue(renderer.has_video_clip(act_key), f"{act_key} 应已启用 24fps 流式动画包")
            info = renderer.video_clip_info(act_key)
            self.assertIsNotNone(info)
            self.assertGreaterEqual(info["frames"], 180, f"{act_key} 帧数不足: {info}")
            self.assertGreaterEqual(info["fps"], 23.0, f"{act_key} 帧率不足: {info}")

            f0 = renderer.render_daily(320, pose, dpr=1.0, active_action=act_key, action_elapsed=0.25, action_remaining=7.5)
            f1 = renderer.render_daily(320, pose, dpr=1.0, active_action=act_key, action_elapsed=1.80, action_remaining=6.0)
            f2 = renderer.render_daily(320, pose, dpr=1.0, active_action=act_key, action_elapsed=4.50, action_remaining=3.3)
            f_exit = renderer.render_daily(320, pose, dpr=1.0, active_action=act_key, action_elapsed=7.90, action_remaining=0.05)
            for im in (f0, f1, f2, f_exit):
                self.assertFalse(im.isNull())
                self.assertEqual(im.pixelColor(2, 2).alpha(), 0)
            self.assertNotEqual(f0, f1, f"{act_key} 连续帧应动态推进")
            self.assertNotEqual(f1, f2, f"{act_key} 连续帧应动态推进")

        # 校验 LRU 缓存上限受控，9 套合计 1,700+ 帧不会常驻挤爆内存
        self.assertLessEqual(len(renderer._clip_cache), 2, "已打开 ZipFile 句柄 LRU 上限应 <= 2")
        for k in range(36):
            renderer.video_clip_frame("mv_eating", k / 24.0)
        self.assertLessEqual(len(renderer._clip_frames), 12)

    def test_video_clip_no_tail_wrap_monotonic_singing_and_hidpi_hd(self):
        """防闪光/防糊专项回归：校验 4K->1024px 超采样包、末帧钳位防回绕、唱歌单调相位防倒放与 HiDPI 退场。"""
        from motion import Pose

        renderer = self.renderer
        pose = Pose()
        # 1. 全量 9 套均为 >=1024px 4K 超采样高清源帧，且单次播放 loop=False 超时钳位在末帧绝不回绕至 f0
        for act_key in PAJAMA_ACTIONS:
            info = renderer.video_clip_info(act_key)
            self.assertIsNotNone(info)
            f_first = renderer.video_clip_frame(act_key, 0.0, loop=False)
            f_last = renderer.video_clip_frame(act_key, (info["frames"] - 1) / info["fps"] + 0.001, loop=False)
            f_over = renderer.video_clip_frame(act_key, info["duration"] + 0.50, loop=False)
            self.assertGreaterEqual(f_first.width(), 1024, msg=f"{act_key} 源帧分辨率未达 1024px 4K 超采样标准")
            self.assertEqual(f_over, f_last, msg=f"{act_key} loop=False 超时发生回绕跳回首帧")
        self.assertLessEqual(len(renderer._clip_cache), 2, "打开全部 9 套后 Zip LRU 上限仍须 <= 2")

        # 2. 唱歌模式剧烈音量波动（0.05 <-> 0.95）下，单调相位严格递增 0 次倒放回跳
        phases = []
        for step in range(120):
            t_cur = 0.05 + step / 60.0
            lvl = 0.95 if (step % 4 < 2) else 0.05
            im = renderer.render_singing(270, t_cur, dpr=1.5, sound_level=lvl)
            self.assertFalse(im.isNull())
            phases.append(renderer._sing_clip_phase)
        backwards = [i for i in range(1, len(phases)) if phases[i] < phases[i - 1]]
        self.assertEqual(backwards, [], msg=f"唱歌模式在音量波动时出现倒放回跳: {backwards[:5]}")

        # 3. 非整数 HiDPI（dpr=1.25 / 1.5）进退场及残余负值均平滑无报错
        for dpr in (1.25, 1.5):
            for el, rem in ((0.02, 7.80), (0.12, 7.70), (7.78, 0.09), (7.90, -0.02)):
                im = renderer.render_daily(
                    270, pose, dpr=dpr, phase=el,
                    active_action="mv_singing", action_elapsed=el, action_remaining=rem,
                )
                self.assertFalse(im.isNull(), msg=f"dpr={dpr} el={el} rem={rem} 输出空帧")
                self.assertEqual(im.pixelColor(2, 2).alpha(), 0)

    def test_pure_white_bg_assets_no_hollow_sleeves(self):
        """纯白底去背保护回归：校验唱歌挥手袖、DJ 高举袖与 DJ 银盘等核心配件内部无透明掏空。"""
        rig_dir = self.assets / "skins" / "pajama" / "rig"
        targets = (
            "sing_r_00", "sing_r_01", "sing_r_02", "sing_r_03", "sing_r_04", "sing_arm_mic",
            "dj_arm_00", "dj_arm_01", "dj_arm_02", "dj_arm_03", "dj_arm_04", "dj_arm_05", "dj_deck",
            "eat_arm_bowl", "eat_chop_00", "eat_chop_01", "eat_chop_02", "eat_chop_03", "eat_chop_04",
        )
        for name in targets:
            img = QImage(str(rig_dir / f"{name}.webp")).convertToFormat(QImage.Format_RGBA8888)
            self.assertFalse(img.isNull(), msg=f"缺少核心配件: {name}.webp")
            w, h = img.width(), img.height()
            bpl = img.bytesPerLine()
            raw = bytes(img.constBits())
            if bpl == w * 4:
                alphas = raw[3 : w * h * 4 : 4]
            else:
                alphas = b"".join(raw[y * bpl + 3 : y * bpl + w * 4 : 4] for y in range(h))

            op_mask = alphas.translate(_TBL_OPAQUE)
            opaque = op_mask.count(1)
            semi = alphas.translate(_TBL_SEMI).count(1)
            tr_mask = alphas.translate(_TBL_TRANSP)

            row_lo = [w] * h
            row_hi = [-1] * h
            min_x, max_x = w, -1
            for y in range(h):
                row = op_mask[y * w : (y + 1) * w]
                lo = row.find(1)
                if lo != -1:
                    hi = row.rfind(1)
                    row_lo[y] = lo
                    row_hi[y] = hi
                    if lo < min_x:
                        min_x = lo
                    if hi > max_x:
                        max_x = hi

            col_lo = [h] * w
            col_hi = [-1] * w
            for x in range(min_x, max_x + 1):
                col = op_mask[x::w]
                clo = col.find(1)
                if clo != -1:
                    col_lo[x] = clo
                    col_hi[x] = col.rfind(1)

            gap = 0
            for y in range(h):
                lo, hi = row_lo[y], row_hi[y]
                if hi <= lo:
                    continue
                row_tr = tr_mask[y * w : (y + 1) * w]
                pos = row_tr.find(1, lo + 1, hi)
                while pos != -1:
                    if col_lo[pos] < y < col_hi[pos]:
                        gap += 1
                    pos = row_tr.find(1, pos + 1, hi)

            gap_pct = 100.0 * gap / max(1, opaque + gap)
            semi_pct = 100.0 * semi / max(1, opaque + semi)
            limit = 5.5 if name.startswith("eat_chop_") else 1.5
            self.assertLessEqual(
                gap_pct, limit,
                msg=f"{name}.webp 内部出现异常透明掏空: gap={gap} ({gap_pct:.2f}% > {limit}%)",
            )
            self.assertLessEqual(
                semi_pct, 2.0,
                msg=f"{name}.webp 出现异常半透明腐蚀: semi={semi} ({semi_pct:.2f}%)",
            )

    def test_eating_shoulder_continuity_without_dislocation(self):
        """干饭肩部防脱臼回归：校验 5 阶夹饭→喂嘴→回落全程左肩锚稳锁肩窝、无真空缝与大幅上飞。"""
        from motion import Pose

        renderer = self.renderer
        rig = renderer.rig
        self.assertIsNotNone(rig)
        pose = Pose()

        # Pass 1：仅推进弹簧轨迹（<1ms），找出 5 个阶段误差最小的采样步索引
        rig._last_eating_t = -1.0
        best_step = {}
        t = 0.0
        step = 0
        while t <= 4.30:
            _step_springs_only(rig, rig.render_eating, 512, pose, t, dpr=1.0, remaining=8.0)
            if t >= 0.55:
                cs = rig._eat_springs["chop_step"].x
                idx = min(4, int(cs + 0.5))
                err = abs(cs - idx)
                if idx not in best_step or err < best_step[idx][0]:
                    best_step[idx] = (err, step)
            t += 0.03
            step += 1
        self.assertEqual(set(best_step.keys()), {0, 1, 2, 3, 4}, "应采样到干饭全部 5 个阶段")

        # Pass 2：复现完全相同的弹簧轨迹，仅在选中的 5 个关键帧执行 512px 光栅化并校验左右肩窝
        target_steps = {s: idx for idx, (_, s) in best_step.items()}
        rig._last_eating_t = -1.0
        frames = {}
        t = 0.0
        step = 0
        while t <= 4.30:
            if step in target_steps:
                img = rig.render_eating(512, pose, t, dpr=1.0, remaining=8.0)
                frames[target_steps[step]] = img
            else:
                _step_springs_only(rig, rig.render_eating, 512, pose, t, dpr=1.0, remaining=8.0)
            t += 0.03
            step += 1

        # 校验所有 5 阶的左右真实肩窝连接带（考虑 render_eating 全局 y+5 平移：y=266..280，左肩 x=210..224，右肩 x=286..300）
        # 全程 94%+ 连续实心，彻底杜绝肩部外脱形成透明真空缝！
        for idx, img in sorted(frames.items()):
            buf, _, _, bpl = _rgba_data(img)
            for side, x0, x1 in (("左肩", 210, 225), ("右肩", 286, 301)):
                opaque_cnt = 0
                total = 0
                for y in range(266, 281, 2):
                    alphas = buf[y * bpl + x0 * 4 + 3 : y * bpl + x1 * 4 + 3 : 8]
                    total += len(alphas)
                    opaque_cnt += sum(a > 200 for a in alphas)
                self.assertGreaterEqual(
                    opaque_cnt / total, 0.94,
                    msg=f"干饭 step={idx} {side}肩窝出现透明脱臼缝: 实心率={opaque_cnt}/{total}",
                )

    def test_choose_pajama_action_avoids_repeat_and_weights_mealtime(self):
        rng = random.Random(42)
        picks = [choose_pajama_action(["mv_gaming", "mv_eating"], hour=12, rng=rng) for _ in range(100)]
        self.assertGreater(picks.count("mv_eating"), picks.count("mv_gaming"))
        # 避开最近播放过的动作
        self.assertEqual(choose_pajama_action(["mv_gaming", "mv_boxing"], hour=15, recent=("mv_gaming",), rng=rng), "mv_boxing")

    def test_store_validates_skin_setting(self):
        # 确认默认皮肤名称已更正为「汉服」，不再出现「和服」
        self.assertIn("汉服", SKINS["kimono"])
        self.assertTrue(all("和服" not in label for label in SKINS.values()))
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            self.assertEqual(store.settings["skin"], "auto")
            store.settings["skin"] = "pajama"
            store.save_settings()
            self.assertEqual(Store(Path(tmp)).settings["skin"], "pajama")
            # 兼容别名 hanfu -> kimono，非法值回退默认 auto
            (Path(tmp) / "settings.json").write_text('{"skin":"hanfu"}', encoding="utf-8")
            self.assertEqual(Store(Path(tmp)).settings["skin"], "kimono")
            (Path(tmp) / "settings.json").write_text('{"skin":"invalid_skin"}', encoding="utf-8")
            self.assertEqual(Store(Path(tmp)).settings["skin"], "auto")


class PajamaSkinIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _cleanup_controller(self, c):
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def test_skin_switch_menu_rendering_and_mv_action_playback(self):
        with tempfile.TemporaryDirectory(prefix="miku-pajama-", dir=Path(__file__).parent) as tmp, \
                patch.object(main.native, "IS_WINDOWS", False):
            args = SimpleNamespace(data_dir=Path(tmp), offline=True, smoke_test=True, show_panel=False)
            c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 1, 18, 0))
            c.tick_timer.stop()
            c.pet.timer.stop()
            try:
                pet = c.pet
                # 18:00 在默认「按时段自动」模式下应穿花间汉服
                self.assertFalse(pet.is_pajama)
                self.assertTrue(c.skin_actions["auto"].isChecked())
                self.assertEqual(c.mini_player.theme_key, "kimono")

                # 手动切换到居家睡衣皮肤
                self.assertEqual(c.set_skin("pajama"), "pajama")
                self.assertTrue(pet.is_pajama)
                self.assertTrue(c.skin_actions["pajama"].isChecked())
                self.assertEqual(c.panel.skin_choice.currentData(), "pajama")
                self.assertEqual(c.mini_player.theme_key, "pajama")
                self.assertEqual(Store(c.store.root).settings["skin"], "pajama")

                # 渲染基础帧并校验透明点击穿透与头部命中区
                frame = pet.daily_frame(main.time.monotonic())
                self.assertFalse(frame.isNull())
                self.assertFalse(pet._hit_test(2, 2))
                self.assertTrue(pet._hit_test(pet.width() // 2, pet.width() // 2))
                self.assertTrue(pet._head_hit(pet.width() // 2, round(pet.width() * 0.25)))

                # 点播全部 9 套 MV 九宫格专属动作按钮均已自动热解锁，且逐一点击均可成功开启预览（含 4 个纯真分层 rig 新动作！）
                c.open_action_picker()
                btn_texts = [b.text() for b in c.action_picker._action_buttons]
                for expected_label in ("打游戏", "打拳击", "拿麦唱歌", "干饭时间", "打 DJ 搓盘", "摇铃鼓", "摇双沙锤", "挥棒球棍", "怀抱撸黑猫"):
                    self.assertIn(expected_label, btn_texts)
                for act_key in PAJAMA_ACTIONS:
                    self.assertTrue(pet.pajama_renderer.has_action(act_key), msg=f"has_action({act_key}) 应返回 True")
                    self.assertTrue(c.play_pet_action(act_key), msg=f"来个小动作点播 {act_key} 失败！")
                    self.assertEqual(pet.pajama_action, act_key)
                    act_frame = pet.daily_frame(main.time.monotonic() + 0.55)
                    self.assertFalse(act_frame.isNull(), msg=f"{act_key} 渲染帧为空")
                    self.assertNotEqual(act_frame, frame, msg=f"{act_key} 渲染帧应与待机帧不同")

                self.assertTrue(c.play_pet_action("mv_boxing"))
                self.assertEqual(pet.pajama_action, "mv_boxing")
                # 默认时长精准对齐 24fps 动画包实际 duration（防 8.0s > 7.83s 尾帧回绕跳闪）
                boxing_info = pet.pajama_renderer.video_clip_info("mv_boxing")
                self.assertAlmostEqual(pet.pajama_action_until - pet.pajama_action_started, boxing_info["duration"], places=2)
                # 播放居家动作期间保持 60fps (16ms) 高刷
                self.assertEqual(pet.timer.interval(), 16)
                pet.animate()
                self.assertEqual(pet.timer.interval(), 16)
                # 提前结束动作触发平滑退场过渡而非硬切
                pet.stop_pajama_action()
                self.assertIsNone(pet.pajama_action)
                self.assertEqual(pet.pajama_exit_action, "mv_boxing")
                exit_frame = pet.daily_frame(main.time.monotonic() + 0.10)
                self.assertFalse(exit_frame.isNull())
                # 接近自然退场末期（remaining=0.09 < 0.13）打断不再二次触发退场闪回
                self.assertTrue(c.play_pet_action("mv_boxing"))
                pet.pajama_action_until = main.time.monotonic() + 0.09
                pet.stop_pajama_action()
                self.assertIsNone(pet.pajama_exit_action)

                # 唱歌模式联动居家睡衣渲染
                c.select_companion_mode("sing")
                sing_frame = pet.activity_frame(main.time.monotonic())
                self.assertFalse(sing_frame.isNull())
                c.select_companion_mode("normal")

                # 切回花间汉服皮肤后全部恢复原貌
                self.assertEqual(c.set_skin("kimono"), "kimono")
                self.assertFalse(pet.is_pajama)
                self.assertIsNone(pet.pajama_action)
                self.assertTrue(c.skin_actions["kimono"].isChecked())
                self.assertEqual(c.mini_player.theme_key, "kimono")
                self.assertGreater(len(c.action_picker._action_buttons), 10)
                self.assertFalse(c.play_pet_action("mv_gaming"))
            finally:
                self._cleanup_controller(c)

    def test_auto_skin_schedule_and_pajama_qq_music_track_change_randomization(self):
        """端到端校验：20-24点自动穿睡衣/0-8点睡觉/8-20点汉服 + QQ音乐仅切歌时随机唱歌或打碟 + 睡衣播放器。"""
        import sys
        from PySide6.QtTest import QTest
        from qq_music_monitor import TrackInfo

        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        from qq_player_fixture import install_qq_fixtures

        with tempfile.TemporaryDirectory(prefix="miku-pajama-qq-", dir=Path(__file__).parent) as tmp, \
                patch.object(main.native, "IS_WINDOWS", False):
            monitor, playlist = install_qq_fixtures(self, main)
            clock_now = [datetime(2026, 12, 3, 19, 59, 0)]
            args = SimpleNamespace(data_dir=Path(tmp), offline=True, smoke_test=True, show_panel=False)
            c = main.Controller(self.app, args, local_now=lambda: clock_now[0])
            c.tick_timer.stop()
            c.pet.timer.stop()
            try:
                # 1. 19:59 正常花间汉服
                self.assertEqual(c.store.settings["skin"], "auto")
                self.assertFalse(c.pet.is_pajama)
                self.assertEqual(c.mini_player.theme_key, "kimono")

                # 2. 20:00 自动切换为居家睡衣与睡衣主题播放器
                clock_now[0] = datetime(2026, 12, 3, 20, 0, 0)
                c.tick()
                self.assertTrue(c.pet.is_pajama)
                self.assertEqual(c.mini_player.theme_key, "pajama")
                self.assertEqual(c.active_mode, "normal")

                # 3. 21:00 QQ 音乐播放联动：仅在拿麦唱歌 / 打 DJ 搓盘间随机，同首歌全程锁定不切换
                clock_now[0] = datetime(2026, 12, 3, 21, 0, 0)
                c.tick()
                renderer = c.pet.pajama_renderer
                picks = []
                orig_pick = renderer.pick_music_action
                seq = iter(["mv_singing", "mv_dj", "mv_singing", "mv_dj"])

                def tracked_pick(*, rng=None, action_key=None):
                    chosen = orig_pick(action_key=next(seq) if action_key is None else action_key)
                    picks.append(chosen)
                    return chosen

                with patch.object(renderer, "pick_music_action", side_effect=tracked_pick), \
                     patch.object(main.time, "monotonic", return_value=500.0) as mono, \
                     patch("music_coordinator.time.monotonic", side_effect=lambda: mono.return_value):
                    monitor.report_track(TrackInfo("歌曲A - 初音未来", 5.0, 210.0, 1.0, 500.0))
                    monitor.report("playing")
                    self.assertEqual(c.active_mode, "sing")
                    self.assertTrue(c.mini_player.isVisible())
                    self.assertEqual(c.mini_player.theme_key, "pajama")
                    self.assertLess(c.mini_player.geometry().bottom(), c.pet.geometry().top() + 12)

                    # 首次开播选定 mv_singing，同首歌播放 35 秒内绝不中途切动作
                    act_a = renderer.current_music_action()
                    self.assertEqual(act_a, "mv_singing")
                    for sec in (0.5, 5.0, 12.0, 25.0, 35.0):
                        im = renderer.render_singing(270, sec, dpr=1.0, sound_level=0.7)
                        self.assertFalse(im.isNull())
                    self.assertEqual(renderer.current_music_action(), "mv_singing")
                    self.assertEqual(len(picks), 1)
                    self.assertIn("拿麦唱歌", c.panel.status.text())

                    # 暂停再恢复同一首歌：不触发随机改变动作
                    c.music_controls.capabilities_changed.emit({"previous", "next", "play", "pause", "volume"})
                    QTest.mouseClick(c.mini_player.toggle, Qt.LeftButton)
                    monitor.report("paused")
                    mono.return_value += 2.0
                    c.poll_qq_music()
                    self.assertEqual(c.active_mode, "normal")
                    self.assertTrue(c.mini_player.isVisible())
                    QTest.mouseClick(c.mini_player.toggle, Qt.LeftButton)
                    monitor.report("playing")
                    self.assertEqual(c.active_mode, "sing")
                    self.assertEqual(len(picks), 1, "暂停恢复同一首歌不应重新随机动作")

                    # 自动切歌到「歌曲B」：触发 1 次随机切换至打 DJ 搓盘
                    mono.return_value += 10.0
                    monitor.report_track(TrackInfo("歌曲B - Miku", 0.5, 195.0, 1.0, mono.return_value))
                    self.assertEqual(len(picks), 2)
                    self.assertEqual(renderer.current_music_action(), "mv_dj")
                    self.assertIn("打 DJ 搓盘", c.panel.status.text())

                    # 手动点击下一首：立即触发 1 次随机，随后 0.4s 到达的「歌曲C」元数据不重复二次触发！
                    mono.return_value += 5.0
                    QTest.mouseClick(c.mini_player.next, Qt.LeftButton)
                    c.music_controls.request.assert_called_with("next")
                    self.assertEqual(len(picks), 3)
                    self.assertEqual(renderer.current_music_action(), "mv_singing")
                    mono.return_value += 0.4
                    monitor.report_track(TrackInfo("歌曲C - Miku", 0.2, 180.0, 1.0, mono.return_value))
                    self.assertEqual(len(picks), 3, "手动切歌后的元数据到达不应二次重抽")

                    # 手动点击上一首：再次触发 1 次随机
                    mono.return_value += 5.0
                    QTest.mouseClick(c.mini_player.previous, Qt.LeftButton)
                    c.music_controls.request.assert_called_with("previous")
                    self.assertEqual(len(picks), 4)
                    self.assertEqual(renderer.current_music_action(), "mv_dj")

                    # 4. 00:01 进入 0-8 点睡觉模式（依然是睡觉模式），并复位汉服底装
                    clock_now[0] = datetime(2026, 12, 4, 0, 1, 0)
                    mono.return_value += 10.0
                    c.tick()
                    self.assertEqual(c.active_mode, "sleep")
                    self.assertFalse(c.mini_player.isVisible())

                    # 5. 08:01 自动起床并保持花间汉服
                    clock_now[0] = datetime(2026, 12, 4, 8, 1, 0)
                    mono.return_value += 8 * 3600
                    c.tick()
                    if c.transition_kind == "wake":
                        mono.return_value += main.WAKE_SECONDS + 1.0
                        c.tick()
                    self.assertEqual(c.active_mode, "normal")
                    self.assertFalse(c.pet.is_pajama)
                    self.assertEqual(c.mini_player.theme_key, "kimono")
            finally:
                self._cleanup_controller(c)

    def test_pajama_gift_menu_shows_only_rice_and_triggers_eating(self):
        from comfort import GIFTS, PAJAMA_GIFTS
        import companion

        with tempfile.TemporaryDirectory(prefix="miku-pajama-gift-", dir=Path(__file__).parent) as tmp, \
                patch.object(main.native, "IS_WINDOWS", False):
            args = SimpleNamespace(data_dir=Path(tmp), offline=True, smoke_test=True, show_panel=False)
            c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 4, 14, 0, 0))
            c.tick_timer.stop()
            c.pet.timer.stop()
            try:
                # 汉服皮肤：保持原有三项常规投喂
                self.assertFalse(c.pet.is_pajama)
                self.assertEqual([a.text() for a in c.ordinary_gift_actions], list(GIFTS.values()))
                self.assertFalse(c.pet.receive_comfort("gift_rice"))

                # 切至居家睡衣皮肤：仅显示唯一「大米饭」选项
                c.set_skin("pajama", save=False, announce=False)
                self.assertTrue(c.pet.is_pajama)
                self.assertEqual([a.text() for a in c.ordinary_gift_actions], list(PAJAMA_GIFTS.values()))
                self.assertEqual([a.text() for a in c.ordinary_gift_actions], ["大米饭"])

                # 点击投喂大米饭：触发干饭动作、大米饭气泡回应并记录桌面状态
                c.pet.show()
                c.ordinary_gift_actions[0].trigger()
                self.assertEqual(c.pet.comfort.kind, "gift_rice")
                self.assertEqual(c.pet.pajama_action, "mv_eating")
                self.assertIn("gift_rice", c.desktop_state.events)
                self.assertIn("大米饭", c.pet.bubble.label.text())
                self.assertIn("大米饭", companion.gift_reaction_line("大米饭"))

                # 切回花间汉服：自动恢复原有三项常规投喂
                c.set_skin("kimono", save=False, announce=False)
                self.assertFalse(c.pet.is_pajama)
                self.assertEqual([a.text() for a in c.ordinary_gift_actions], list(GIFTS.values()))
            finally:
                self._cleanup_controller(c)


if __name__ == "__main__":
    unittest.main()

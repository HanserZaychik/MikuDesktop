"""R3 Wave 3B 专项单测：双皮肤接地接触投影、睡衣极限拖拽双马尾软夹紧、和服半尺寸 Mipmap 与睡衣 9 套动作校准。"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from festival_costume import costume_rig
    from idle_choreography import Scene
    from motion import MotionEngine, Pose
    from pajama_rig import PajamaPuppetRig, _soft_clamp_coord
    from pajama_skin import PAJAMA_ACTIONS, PajamaSkinRenderer, _CLIP_CALIBRATION
    import rig as rig_mod
    from rig import PuppetRenderer


def _rgba_buf(image: QImage) -> tuple[bytes, int, int, int]:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    return bytes(rgba.constBits()), rgba.width(), rgba.height(), rgba.bytesPerLine()


def _max_alpha_in_rect(image: QImage, x0: int, y0: int, x1: int, y1: int) -> int:
    buf, w, h, bpl = _rgba_buf(image)
    cx0, cy0 = max(0, x0), max(0, y0)
    cx1, cy1 = min(w, x1), min(h, y1)
    best = 0
    for y in range(cy0, cy1):
        row = buf[y * bpl + cx0 * 4 + 3 : y * bpl + cx1 * 4 + 3 : 4]
        if row:
            m = max(row)
            if m > best:
                best = m
    return best


def _edge_opaque_count(image: QImage, *, alpha_gt: int = 0) -> tuple[int, int, int]:
    """统计左边缘 x=0、右边缘 x=w-1 与顶边缘 y=0 中 alpha > alpha_gt 的硬裁像素数。"""
    buf, w, h, bpl = _rgba_buf(image)
    left = sum(1 for y in range(h) if buf[y * bpl + 3] > alpha_gt)
    right = sum(1 for y in range(h) if buf[y * bpl + (w - 1) * 4 + 3] > alpha_gt)
    top = sum(1 for x in range(w) if buf[x * 4 + 3] > alpha_gt)
    return left, right, top


def _noop(*_args, **_kwargs):
    return None


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop's PySide6 environment")
class Wave3BRenderingTests(unittest.TestCase):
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

    # ---------- 1. 双皮肤动态落地接触投影与拎起消隐 ----------

    def test_kimono_contact_shadow_present_when_grounded_and_vanishes_when_lifted(self):
        # 仅保留接地投影层（屏蔽身体/脚/发/头），精确验证站立投影像素存在、拎起彻底消隐与横向偏移跟随
        with patch.multiple(self.kimono, _foot=_noop, _hair=_noop, _body=_noop, _head=_noop):
            grounded = self.kimono.render(512, Pose(), dpr=1.0)
            lifted = self.kimono.render(512, Pose(carry_mix=1.0), dpr=1.0)
            swept = self.kimono.render(512, Pose(skirt_sweep=1.0), dpr=1.0)

        # 脚底椭圆投影核心区（logic cy=483 -> window y=488）应呈现柔和半透 AO 影
        core_alpha = _max_alpha_in_rect(grounded, 220, 480, 292, 496)
        self.assertGreater(core_alpha, 35, f"和服站立态脚底投影过弱或缺失: alpha={core_alpha}")
        self.assertLess(core_alpha, 120, f"和服脚底投影不应过黑生硬: alpha={core_alpha}")

        # 拎起 carry_mix=1.0 时投影完全消隐
        lifted_alpha = _max_alpha_in_rect(lifted, 0, 440, 512, 526)
        self.assertEqual(lifted_alpha, 0, f"和服拎起时接地投影未完全消隐: alpha={lifted_alpha}")

        # skirt_sweep=1.0 时投影中心右移 +18px（右侧投影更浓、左侧更淡）
        right_delta = _max_alpha_in_rect(swept, 295, 485, 340, 492) - _max_alpha_in_rect(grounded, 295, 485, 340, 492)
        self.assertGreater(right_delta, 4, "skirt_sweep 未带动接地投影中心平移")

        # 完整渲染下脚底下方投影可见且最底 3 行严格全透明不硬切
        full = self.kimono.render(270, Pose(), dpr=1.0)
        buf, w, h, bpl = _rgba_buf(full)
        for y in range(h - 3, h):
            row = buf[y * bpl + 3 : y * bpl + w * 4 : 4]
            self.assertEqual(max(row), 0, f"和服投影触及底边第 y={y} 行")

    def test_kimono_painted_idle_draws_contact_shadow_before_cel(self):
        # painted_idle.active 分支也应先绘接触投影再绘手绘帧
        pose = Pose(idle_scene=Scene.PETAL, idle_visibility=1.0, idle_elapsed=0.8)
        calls = []
        orig_shadow = self.kimono._contact_shadow

        def spy_shadow(p, ps):
            calls.append("shadow")
            return orig_shadow(p, ps)

        with patch.object(self.kimono, "_contact_shadow", side_effect=spy_shadow), \
                patch.object(rig_mod.painted_idle, "draw", side_effect=lambda *a, **kw: calls.append("cel")):
            self.kimono.render(270, pose, dpr=1.0)

        self.assertEqual(calls, ["shadow", "cel"], "painted_idle 必须先绘接地投影再绘手绘帧")

    def test_pajama_rig_contact_shadow_present_and_vanishes_when_carried(self):
        rig = self.pajama_rig
        self.assertIsNotNone(rig)
        with patch.multiple(rig, _paint_foot=_noop, _paint_hair=_noop, _paint_body=_noop, _paint_head=_noop):
            grounded = rig.render_daily(512, Pose(), dpr=1.0)
            lifted = rig.render_daily(512, Pose(carry_mix=1.0), dpr=1.0)
            hopped = rig.render_daily(512, Pose(bob=-9.0), dpr=1.0)

        g_alpha = _max_alpha_in_rect(grounded, 220, 484, 292, 498)
        h_alpha = _max_alpha_in_rect(hopped, 220, 484, 292, 498)
        l_alpha = _max_alpha_in_rect(lifted, 0, 440, 512, 526)
        self.assertGreater(g_alpha, 35, f"睡衣骨骼站立态脚底投影缺失: alpha={g_alpha}")
        self.assertLess(h_alpha, g_alpha, "睡衣腾空时脚底投影应随高度淡化")
        self.assertEqual(l_alpha, 0, f"睡衣拎起 carry_mix=1.0 时接地投影未完全消隐: alpha={l_alpha}")

    # ---------- 2. 睡衣极限拖拽双马尾边界软夹紧（ART-P0-3） ----------

    def test_soft_clamp_identity_monotonic_and_bounded(self):
        # 安全区 [18, 494] 内 100% 恒等
        for v in (18.0, 25.5, 120.0, 256.0, 486.2, 494.0):
            self.assertEqual(_soft_clamp_coord(v, 18.0, 494.0, 4.0, 508.0), v)
        # 极端负值/正值严格单调递增且收敛在 [4.0, 508.0] 内（中等越界严格落在开区间 (4.0, 508.0)）
        samples = [-500.0, -120.0, -20.0, 0.0, 10.0, 18.0, 256.0, 494.0, 505.0, 540.0, 680.0, 1200.0]
        mapped = [_soft_clamp_coord(x, 18.0, 494.0, 4.0, 508.0) for x in samples]
        for a, b in zip(mapped, mapped[1:]):
            self.assertLessEqual(a, b)
        self.assertGreaterEqual(mapped[0], 4.0)
        self.assertLessEqual(mapped[-1], 508.0)
        self.assertGreater(_soft_clamp_coord(-20.0, 18.0, 494.0, 4.0, 508.0), 4.0)
        self.assertLess(_soft_clamp_coord(540.0, 18.0, 494.0, 4.0, 508.0), 508.0)

    def test_pajama_extreme_drag_twintails_zero_hard_clipping_at_canvas_edges(self):
        rig = self.pajama_rig
        self.assertIsNotNone(rig)

        extreme_poses = (
            ("extreme_right_whip", Pose(
                carry_mix=1.0, body_angle=-18.0, head_angle=-12.0, bob=-10.0,
                hair_left=(34.0, 26.0, 22.0, 18.0), hair_right=(42.0, 32.0, 28.0, 22.0),
            )),
            ("extreme_left_whip", Pose(
                carry_mix=1.0, body_angle=18.0, head_angle=12.0, bob=-10.0,
                hair_left=(-42.0, -32.0, -28.0, -22.0), hair_right=(-34.0, -26.0, -22.0, -18.0),
            )),
            ("extreme_splay", Pose(
                carry_mix=1.0, body_angle=0.0, head_angle=0.0, bob=-6.0,
                hair_left=(-45.0, -35.0, -28.0, -24.0), hair_right=(45.0, 35.0, 28.0, 24.0),
            )),
            ("extreme_upward_whip", Pose(
                carry_mix=1.0, body_angle=0.0, head_angle=0.0, bob=-6.0,
                hair_left=(-85.0, -45.0, -35.0, -30.0), hair_right=(85.0, 45.0, 35.0, 30.0),
            )),
        )

        for label, pose in extreme_poses:
            for sz, dpr, ox in ((270, 1.0, 0.0), (270, 1.5, 0.8), (512, 1.0, -0.8)):
                with self.subTest(case=label, size=sz, dpr=dpr, offset_x=ox):
                    img = rig.render_daily(sz, pose, dpr=dpr, offset_x=ox)
                    left, right, top = _edge_opaque_count(img, alpha_gt=0)
                    self.assertEqual(left, 0, f"{label} ({sz}@{dpr}x) 左边界存在 {left}px 硬裁")
                    self.assertEqual(right, 0, f"{label} ({sz}@{dpr}x) 右边界存在 {right}px 硬裁")
                    self.assertEqual(top, 0, f"{label} ({sz}@{dpr}x) 顶边界存在 {top}px 硬裁")

        # 真实物理引擎猛烈左右拖拽全过程也必须 0 硬裁
        eng = MotionEngine(random.Random(9))
        for speed in (520.0, -520.0, 520.0):
            for step in range(36):
                p_drag = eng.update(1.0 / 60.0, dragging=True, carry_speed=speed)
                if step % 6 == 0:
                    img = rig.render_daily(270, p_drag, dpr=1.0)
                    left, right, top = _edge_opaque_count(img, alpha_gt=0)
                    self.assertEqual((left, right, top), (0, 0, 0), f"真实猛拖 speed={speed} step={step} 边界硬裁")

    # ---------- 3. 和服 body 半尺寸 Mipmap 与节日换装自动切换 ----------

    def test_kimono_body_half_mipmap_hit_high_res_bypass_and_festival_cache_key_switch(self):
        fresh = PuppetRenderer(self.assets)
        self.assertEqual(fresh._body_mips, {}, "__init__ 不应提前预生成 body Mipmap")
        base_body = fresh.parts["body"]
        self.assertEqual((base_body.width(), base_body.height()), (1154, 1071))

        # 1) 270@1x (270px <= 460) 和 270@1.5x (405px <= 460) 命中 577x536 半尺寸 Mipmap
        seen_sizes = []
        orig_mip = fresh._body_mip_for

        def spy_mip(img):
            out = orig_mip(img)
            seen_sizes.append((img.cacheKey(), out.width(), out.height()))
            return out

        with patch.object(fresh, "_body_mip_for", side_effect=spy_mip):
            fresh.render(270, Pose(), dpr=1.0)
            fresh.render(270, Pose(), dpr=1.5)
            # 270@2x (540px > 460) 与 512@1x (512px > 460) 应直出原图，不再触发 Mipmap
            fresh.render(270, Pose(), dpr=2.0)
            fresh.render(512, Pose(), dpr=1.0)

        self.assertEqual(len(seen_sizes), 2, f"仅 <=460px 目标尺寸应命中半尺寸 Mipmap，实际={seen_sizes}")
        self.assertEqual(seen_sizes[0], (base_body.cacheKey(), 577, 536))
        self.assertEqual(seen_sizes[1], (base_body.cacheKey(), 577, 536))
        base_mip = fresh._body_mips[base_body.cacheKey()]
        self.assertEqual(base_mip.format(), QImage.Format_ARGB32_Premultiplied)

        # 2) 节日换装后 body cacheKey 自动切换生成对应节日半尺寸 Mipmap，互不串图
        ny_rig = costume_rig(fresh, "new_year")
        xmas_rig = costume_rig(fresh, "christmas")
        self.assertNotEqual(ny_rig.parts["body"].cacheKey(), base_body.cacheKey())
        self.assertNotEqual(xmas_rig.parts["body"].cacheKey(), ny_rig.parts["body"].cacheKey())

        ny_img = ny_rig.render(270, Pose(), dpr=1.0)
        xmas_img = xmas_rig.render(270, Pose(), dpr=1.0)
        self.assertFalse(ny_img.isNull())
        self.assertFalse(xmas_img.isNull())
        self.assertIn(ny_rig.parts["body"].cacheKey(), ny_rig._body_mips)
        self.assertIn(xmas_rig.parts["body"].cacheKey(), xmas_rig._body_mips)

        ny_mip = ny_rig._body_mips[ny_rig.parts["body"].cacheKey()]
        xmas_mip = xmas_rig._body_mips[xmas_rig.parts["body"].cacheKey()]
        self.assertEqual((ny_mip.width(), ny_mip.height()), (577, 536))
        self.assertEqual((xmas_mip.width(), xmas_mip.height()), (577, 536))
        self.assertNotEqual(bytes(base_mip.constBits()), bytes(ny_mip.constBits()))
        self.assertNotEqual(bytes(ny_mip.constBits()), bytes(xmas_mip.constBits()))

    # ---------- 4. 睡衣 9 套 clip.zip 校准表与动作接地投影 ----------

    def test_pajama_clip_calibration_applied_and_draws_contact_shadow(self):
        self.assertEqual(set(_CLIP_CALIBRATION.keys()), set(PAJAMA_ACTIONS.keys()))
        r = self.pajama
        pose = Pose()

        # 1) 验证每个动作在 render_daily 播放 clip.zip 时准确应用 (dx, dy, scale) 并绘制接地投影
        for act_key, (dx, dy, sc) in _CLIP_CALIBRATION.items():
            with self.subTest(action=act_key):
                r._last_canvas_key = None
                captured = {}
                orig_paint = r._paint_soft_sprite

                def spy_paint(painter, source, **kw):
                    captured.update(kw)
                    return orig_paint(painter, source, **kw)

                with patch.object(r, "_paint_soft_sprite", side_effect=spy_paint):
                    img = r.render_daily(
                        320, pose, dpr=1.0,
                        active_action=act_key, action_elapsed=0.60, action_remaining=6.5,
                    )
                self.assertFalse(img.isNull())
                self.assertAlmostEqual(captured["tx"], dx, places=4)
                self.assertAlmostEqual(captured["ty"], dy, places=4)
                self.assertAlmostEqual(captured["sx"], sc, places=4)
                self.assertAlmostEqual(captured["sy"], sc, places=4)
                self.assertEqual(img.pixelColor(2, 2).alpha(), 0)

        # 2) 验证 render_singing 的 mv_singing 与 mv_dj 均应用校准偏移
        for music_act in ("mv_singing", "mv_dj"):
            dx, dy, sc = _CLIP_CALIBRATION[music_act]
            r._last_canvas_key = None
            captured = {}
            orig_paint = r._paint_soft_sprite

            def spy_sing_paint(painter, source, **kw):
                captured.update(kw)
                return orig_paint(painter, source, **kw)

            with patch.object(r, "_paint_soft_sprite", side_effect=spy_sing_paint):
                img = r.render_singing(320, 0.50, dpr=1.0, sound_level=0.6, action_key=music_act)
            self.assertFalse(img.isNull())
            self.assertAlmostEqual(captured["tx"], dx, places=4)
            self.assertAlmostEqual(captured["ty"], dy, places=4)
            self.assertAlmostEqual(captured["sx"], sc, places=4)
            self.assertAlmostEqual(captured["sy"], sc, places=4)

        # 3) 验证 _draw_canvas 正常状态绘制接地投影，拖拽兜底状态（shadow=False）不绘制投影
        with patch.object(r, "_paint_soft_sprite", side_effect=_noop):
            r._last_canvas_key = None
            clip_shadow_only = r.render_daily(
                512, pose, dpr=1.0,
                active_action="mv_pet_cat", action_elapsed=0.60, action_remaining=6.5,
            )
            drag_fallback = r._draw_canvas(512, 1.0, r.base_frames["idle_open"], shadow=False)

        self.assertGreater(_max_alpha_in_rect(clip_shadow_only, 220, 484, 292, 498), 35)
        self.assertEqual(_max_alpha_in_rect(drag_fallback, 0, 440, 512, 526), 0)


if __name__ == "__main__":
    unittest.main()

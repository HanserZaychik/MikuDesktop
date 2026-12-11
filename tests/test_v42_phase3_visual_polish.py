# -*- coding: utf-8 -*-
"""v4.2 Phase 3-C 纯算法视觉精修专项单测（D6=A 昼夜边缘光柔化与墨线保护 + D7=A Core 睡衣手绘呼吸）。"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from motion import Pose
    from pajama_skin import PajamaSkinRenderer
    from render_effects import _ambient_shade_spec, daylight_profile_for_time


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class V42Phase3VisualPolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.pajama = PajamaSkinRenderer(ROOT / "assets")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "pajama", None) is not None:
            cls.pajama.close_clips()

    def test_softened_daylight_rim_and_ambient_shade_restraint(self):
        dawn = daylight_profile_for_time(7.0)
        dusk = daylight_profile_for_time(18.5)
        night = daylight_profile_for_time(23.5)

        # D6=A 柔化红线：不透明度、线宽、背光暗面与深夜泛光均收紧护墨线
        self.assertLessEqual(dawn.rim_opacity, 0.20)
        self.assertLessEqual(dusk.rim_opacity, 0.22)
        self.assertLessEqual(night.rim_opacity, 0.20)
        self.assertLessEqual(dusk.rim_width_px, 2.05)
        self.assertLessEqual(night.night_ambient_glow, 0.09)

        # 高侧暖夕阳不再低斜横劈
        self.assertGreater(dusk.rim_dir_x, 0.35)
        self.assertLess(dusk.rim_dir_y, -0.80)

        dusk_shade = _ambient_shade_spec(dusk, 1.0)
        self.assertIsNotNone(dusk_shade)
        assert dusk_shade is not None
        self.assertLessEqual(dusk_shade[1], 0.038)

    def test_pajama_draw_canvas_forwards_pose_and_offset_x_to_face_guard(self):
        pose = Pose(head_x=14.0, head_y=-6.0, bob=3.0)
        base = self.pajama._choose_base_frame(pose, False, "idle")
        prof = daylight_profile_for_time(18.5)
        captured = []
        orig_guard = self.pajama._face_guard_rect

        def _spy(size, offset_x=0.0, pose=None):
            captured.append((size, offset_x, pose))
            return orig_guard(size, offset_x, pose=pose)

        with patch.object(self.pajama, "_face_guard_rect", side_effect=_spy):
            self.pajama._draw_canvas(270, 1.5, base, lighting_profile=prof, pose=pose, offset_x=0.45)

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][1], 0.45)
        self.assertIs(captured[0][2], pose)

    def test_core_handdrawn_fallback_breath_bounds_without_rotation_or_bend(self):
        dummy_frames = [QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied) for _ in range(9)]
        ys = []
        xs = []
        for step in range(40):
            _frame, params = self.pajama._compose_handdrawn_loop("mv_singing", dummy_frames, step * 0.12)
            self.assertEqual(params["angle"], 0.0)
            self.assertEqual(params["bend"], 0.0)
            self.assertEqual(params["head_shift"], 0.0)
            self.assertEqual(params["chest_swell"], 0.0)
            self.assertGreaterEqual(params["sy"], 0.9919)
            self.assertLessEqual(params["sy"], 1.0081)
            self.assertGreaterEqual(params["sx"], 0.9969)
            self.assertLessEqual(params["sx"], 1.0031)
            ys.append(params["sy"])
            xs.append(params["sx"])
        self.assertGreater(max(ys) - min(ys), 0.010, "Core 手绘回退应具备可见但克制的呼吸缩放")


if __name__ == "__main__":
    unittest.main()

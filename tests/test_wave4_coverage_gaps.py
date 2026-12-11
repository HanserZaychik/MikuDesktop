"""Wave 4C 核心测试覆盖盲区补测：覆盖 app_paths frozen 分支与 8 个 0 直接测试的运行时模块。"""
from __future__ import annotations

import ctypes
from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QIcon, QImage, QMouseEvent, QPainter, QTransform
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget

import agenda_ui
import app_paths
from archive_quote_card import ArchiveQuoteCard, QuoteEditor, _byline
from chat_quote import NEIGHBOR_TEXT_LIMIT, TARGET_TEXT_LIMIT
from festival_interactions import FestivalInteractions, GIFT_REPLIES, MENU_LABELS
from focus_mini_bar import FocusMiniBar, _ThinBar
from focus_timer import Pomodoro
from hug_arms import HugArms, _ease
from idle_choreography import BEATS, Scene
import idle_props
from motion import Pose
import seasonal_scenes
import song_buffer
from song_buffer import SongBuffer


def _has_visible_pixels(image: QImage, threshold: int = 1) -> bool:
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    raw = bytes(rgba.constBits())
    alphas = raw[3::4]
    return bool(alphas) and max(alphas) >= threshold


def _paint_canvas(size: int = 512) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    return img


# =====================================================================
# 1. app_paths.py：frozen 分支、只读目录多级回退与启动错误日志
# =====================================================================


class AppPathsFrozenAndFallbackTests(unittest.TestCase):
    def test_app_root_source_and_pyinstaller_frozen_branches(self):
        # 源码运行模式：指向项目根目录
        with patch.object(sys, "frozen", False, create=True):
            self.assertEqual(app_paths.app_root(), Path(app_paths.__file__).resolve().parent)

        # PyInstaller 冻结打包模式：指向 sys.executable 所在目录
        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "bundle_dir" / "MikuDesktop.exe"
            fake_exe.parent.mkdir(parents=True, exist_ok=True)
            fake_exe.write_bytes(b"MZ")
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(fake_exe)):
                self.assertEqual(app_paths.app_root(), fake_exe.parent.resolve())

    def test_resolve_data_dir_preferred_writable_and_no_probe_residue(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "portable_data"
            actual, fell_back = app_paths.resolve_data_dir(target)
            self.assertEqual(actual, target)
            self.assertFalse(fell_back)
            self.assertTrue(target.is_dir())
            # 确认探针文件已自动清理不残留
            self.assertEqual(list(target.glob(".miku_write_probe_*")), [])

    def test_resolve_data_dir_falls_back_to_localappdata_then_tempdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 用已存在的普通文件作为 preferred，必然触发 mkdir OSError 模拟只读/非法路径
            blocker = tmp_path / "readonly_blocker"
            blocker.write_text("occupied", encoding="utf-8")
            fake_local = tmp_path / "local_appdata"
            with patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local)}):
                actual, fell_back = app_paths.resolve_data_dir(blocker)
            self.assertTrue(fell_back)
            self.assertEqual(actual, fake_local / "MikuDesktop" / "data")
            self.assertTrue(actual.is_dir())

            # 首选与 LOCALAPPDATA 均不可写时，继续回退到系统临时目录
            fake_temp = tmp_path / "sys_temp"
            fake_temp.mkdir()
            with patch.object(app_paths, "_probe_writable_dir", side_effect=[False, False, True]), \
                    patch.object(tempfile, "gettempdir", return_value=str(fake_temp)):
                actual2, fell_back2 = app_paths.resolve_data_dir(tmp_path / "no_perm")
            self.assertTrue(fell_back2)
            self.assertEqual(actual2, fake_temp / "MikuDesktop" / "data")

    def test_write_startup_error_log_primary_fallback_and_silent_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 首选写入成功
            written = app_paths.write_startup_error_log(tmp_path, "boom-primary")
            self.assertEqual(written, tmp_path / "data" / "startup-error.log")
            self.assertEqual(written.read_text(encoding="utf-8"), "boom-primary")

            # 首选 data 路径被文件占满 -> 回退到 tempdir
            blocked_root = tmp_path / "blocked"
            blocked_root.mkdir()
            (blocked_root / "data").write_text("not-a-dir", encoding="utf-8")
            fallback_tmp = tmp_path / "fallback_tmp"
            fallback_tmp.mkdir()
            with patch.object(tempfile, "gettempdir", return_value=str(fallback_tmp)):
                written2 = app_paths.write_startup_error_log(blocked_root, "boom-fallback")
            self.assertEqual(written2, fallback_tmp / "MikuDesktop-startup-error.log")
            self.assertEqual(written2.read_text(encoding="utf-8"), "boom-fallback")

            # 所有候选路径均失败时安静返回 None，绝不抛出二次异常
            with patch.object(Path, "mkdir", side_effect=OSError("disk full")):
                self.assertIsNone(app_paths.write_startup_error_log(tmp_path, "boom-none"))


# =====================================================================
# 2. seasonal_scenes.py：四季微风、天气场景、前后景边界与雷雨云
# =====================================================================


class SeasonalScenesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _render_scene(self, kind: str, t: float, front: bool, pose=None, opening: float = 0.0) -> QImage:
        img = _paint_canvas(512)
        with QPainter(img) as p:
            p.setRenderHint(QPainter.Antialiasing)
            seasonal_scenes.paint_scene(p, kind, t, front, pose or Pose(), opening)
        return img

    def test_breeze_envelope_boundaries_and_visible_mid_gust(self):
        for kind in ("breeze_spring", "breeze_summer", "breeze_autumn", "breeze_winter"):
            # t <= 0 或 t >= BREEZE_SECONDS 时包络为 0，画布必须完全透明
            self.assertFalse(_has_visible_pixels(self._render_scene(kind, 0.0, front=True)), msg=kind)
            self.assertFalse(_has_visible_pixels(self._render_scene(kind, seasonal_scenes.BREEZE_SECONDS, front=False)), msg=kind)
            # 阵风中段前后景均应画出真实花瓣/桂花像素
            self.assertTrue(_has_visible_pixels(self._render_scene(kind, 3.0, front=False)), msg=f"{kind} back")
            self.assertTrue(_has_visible_pixels(self._render_scene(kind, 3.0, front=True)), msg=f"{kind} front")

    def test_all_seasonal_and_weather_scenes_front_back_semantics(self):
        pose = Pose(bob=-2.0, body_angle=3.0, head_angle=-4.0, look_yaw=0.5)
        # 前后景均有绘制的场景
        for kind in ("petals", "summer", "autumn", "fog", "wind"):
            self.assertTrue(_has_visible_pixels(self._render_scene(kind, 2.2, front=False, pose=pose)), msg=f"{kind} back")
            self.assertTrue(_has_visible_pixels(self._render_scene(kind, 2.2, front=True, pose=pose)), msg=f"{kind} front")

        # winter 与 cloudy 仅在后景绘制，前景应保持完全透明不挡人物
        for kind in ("winter", "cloudy"):
            self.assertTrue(_has_visible_pixels(self._render_scene(kind, 2.0, front=False, pose=pose)), msg=f"{kind} back")
            self.assertFalse(_has_visible_pixels(self._render_scene(kind, 2.0, front=True, pose=pose)), msg=f"{kind} front")

        # heat 前景汗珠在撑伞 opening=1.0 时完全淡出，在 opening=0.0 时清晰可见
        heat_back = self._render_scene("heat", 1.8, front=False, pose=pose, opening=0.0)
        heat_sweat_open = self._render_scene("heat", 1.8, front=True, pose=pose, opening=0.0)
        heat_sweat_shaded = self._render_scene("heat", 1.8, front=True, pose=pose, opening=1.0)
        self.assertTrue(_has_visible_pixels(heat_back))
        self.assertTrue(_has_visible_pixels(heat_sweat_open))
        self.assertFalse(_has_visible_pixels(heat_sweat_shaded))

    def test_storm_cloud_lightning_phase_and_term_fallback(self):
        img_flash = _paint_canvas(512)
        with QPainter(img_flash) as p:
            seasonal_scenes.storm_cloud(p, 0.3)  # u < 0.35 触发闪电
        img_calm = _paint_canvas(512)
        with QPainter(img_calm) as p:
            seasonal_scenes.storm_cloud(p, 3.6)  # u >= 0.35 仅绘乌云
        self.assertTrue(_has_visible_pixels(img_flash))
        self.assertTrue(_has_visible_pixels(img_calm))
        self.assertNotEqual(img_flash, img_calm)

        # 未匹配内置天气时应转发至 paint_term，未知 key 不抛异常
        unknown = self._render_scene("nonexistent_term_xyz", 1.0, front=False)
        self.assertFalse(unknown.isNull())


# =====================================================================
# 3. hug_arms.py：抱抱双臂 3D IK 几何约束与前后层渲染边界
# =====================================================================


class HugArmsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        assets = ROOT / "assets"
        cfg = json.loads((assets / "rig.json").read_text(encoding="utf-8"))
        body_spec = cfg["parts"]["body"]
        atlas_name = body_spec.get("image", cfg["image"])
        src = QImage(str(assets / atlas_name))
        cls.body_img = src.copy(*body_spec["source"]).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        cls.hug_arms = HugArms(assets, cls.body_img)

    def test_ease_clamping_and_missing_asset_raises(self):
        self.assertEqual(_ease(-5.0), 0.0)
        self.assertEqual(_ease(0.0), 0.0)
        self.assertAlmostEqual(_ease(0.5), 0.5)
        self.assertEqual(_ease(1.0), 1.0)
        self.assertEqual(_ease(3.0), 1.0)
        with tempfile.TemporaryDirectory() as empty_dir:
            with self.assertRaises(ValueError):
                HugArms(Path(empty_dir), self.body_img)

    def test_ik_solver_clamps_extreme_targets_and_preserves_bone_lengths(self):
        shoulder = QPointF(200.0, 245.0)
        for side in (0, 1):
            # 1. 远超最大臂展目标：安全钳位，不产生 NaN 且严格保持上下臂骨长
            elbow, ez, wrist, wz = HugArms._solve(shoulder, QPointF(900.0, 900.0), 50.0, side)
            upper_len = math.sqrt((elbow.x() - shoulder.x()) ** 2 + (elbow.y() - shoulder.y()) ** 2 + ez ** 2)
            fore_len = math.sqrt((wrist.x() - elbow.x()) ** 2 + (wrist.y() - elbow.y()) ** 2 + (wz - ez) ** 2)
            reach = math.sqrt((wrist.x() - shoulder.x()) ** 2 + (wrist.y() - shoulder.y()) ** 2 + wz ** 2)
            self.assertAlmostEqual(upper_len, HugArms.UPPER_LENGTH, places=3)
            self.assertAlmostEqual(fore_len, HugArms.FORE_LENGTH, places=3)
            self.assertLessEqual(reach, HugArms.UPPER_LENGTH + HugArms.FORE_LENGTH - 1.49)

            # 2. 目标与肩点重合（零距离奇异点）：零除零异常、全部坐标有限
            elbow2, ez2, wrist2, wz2 = HugArms._solve(shoulder, QPointF(200.0, 245.0), 0.0, side)
            self.assertTrue(all(math.isfinite(v) for v in (elbow2.x(), elbow2.y(), ez2, wrist2.x(), wrist2.y(), wz2)))

            # 3. 极近非零目标：安全钳位至下界 abs(UPPER - FORE) + 2.0，严格维持骨长
            elbow3, ez3, wrist3, wz3 = HugArms._solve(shoulder, QPointF(200.5, 245.5), 0.1, side)
            reach3 = math.sqrt((wrist3.x() - shoulder.x()) ** 2 + (wrist3.y() - shoulder.y()) ** 2 + wz3 ** 2)
            self.assertGreaterEqual(reach3, abs(HugArms.UPPER_LENGTH - HugArms.FORE_LENGTH) + 1.99)
            self.assertTrue(all(math.isfinite(v) for v in (elbow3.x(), elbow3.y(), ez3, wrist3.x(), wrist3.y(), wz3)))

    def test_garment_transform_pocket_clip_and_back_front_rendering(self):
        # 呼吸变形随 breath 非恒等
        tr_rest = HugArms.garment_transform(Pose(breath=0.0))
        tr_inhale = HugArms.garment_transform(Pose(breath=1.0))
        self.assertTrue(tr_rest.isIdentity())
        self.assertGreater(tr_inhale.m22(), 1.0)

        toy_xf = QTransform()
        toy_xf.translate(180.0, 175.0)
        toy_xf.scale(0.30, 0.30)

        rest_pose = Pose(fufu_grip=0.0, fufu_show=0.0, fufu_lift=0.0)
        hold_pose = Pose(fufu_grip=1.0, fufu_show=1.0, fufu_lift=1.0)

        contacts_rest = self.hug_arms.contact_positions(rest_pose, toy_xf)
        contacts_hold = self.hug_arms.contact_positions(hold_pose, toy_xf)
        self.assertEqual(len(contacts_rest), 2)
        self.assertNotEqual(contacts_rest, contacts_hold)

        clip_path = self.hug_arms.pocket_clip(hold_pose, toy_xf)
        self.assertFalse(clip_path.isEmpty())
        self.assertGreater(clip_path.boundingRect().height(), 200.0)

        # 静止态：draw_back 绘制后身与垂袖，draw_front fold=0 不绘前臂（全透明）
        back_rest = _paint_canvas(512)
        with QPainter(back_rest) as p:
            self.hug_arms.draw_back(p, rest_pose, toy_xf)
        front_rest = _paint_canvas(512)
        with QPainter(front_rest) as p:
            self.hug_arms.draw_front(p, rest_pose, toy_xf)
        self.assertTrue(_has_visible_pixels(back_rest))
        self.assertFalse(_has_visible_pixels(front_rest))

        # 抱偶态：draw_back 与 draw_front 均绘制可见像素，前层含拢握小手与折叠振袖
        back_hold = _paint_canvas(512)
        with QPainter(back_hold) as p:
            self.hug_arms.draw_back(p, hold_pose, toy_xf)
        front_hold = _paint_canvas(512)
        with QPainter(front_hold) as p:
            self.hug_arms.draw_front(p, hold_pose, toy_xf)
        self.assertTrue(_has_visible_pixels(back_hold))
        self.assertTrue(_has_visible_pixels(front_hold))
        self.assertNotEqual(back_rest, back_hold)


# =====================================================================
# 4. focus_mini_bar.py：专注迷你条状态刷新、信号触发与显隐跟随
# =====================================================================


class FocusMiniBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_thin_bar_clamps_fraction_and_paints(self):
        bar = _ThinBar()
        self.addCleanup(bar.deleteLater)
        bar.resize(120, 4)
        bar.set_fraction(-0.5)
        self.assertEqual(bar._fraction, 0.0)
        bar.set_fraction(1.8)
        self.assertEqual(bar._fraction, 1.0)
        bar.set_fraction(0.42)
        self.assertAlmostEqual(bar._fraction, 0.42)
        pm = bar.grab()
        self.assertFalse(pm.isNull())

    def test_mini_bar_states_buttons_signals_and_pet_tracking(self):
        now = [1000.0]
        pet = QWidget()
        pet.resize(220, 220)
        pet.move(300, 300)
        pet.show()
        self.addCleanup(pet.close)
        self.addCleanup(pet.deleteLater)

        pomodoro = Pomodoro(clock=lambda: now[0])
        bar = FocusMiniBar(pet, pomodoro)
        self.addCleanup(bar.close)
        self.addCleanup(bar.deleteLater)

        # idle 态保持初始文案
        self.assertEqual(bar.phase_label.text(), "专注中")

        # 启动带超长任务名的专注：截断至 22 字、显示倒计时、按钮为「暂停」「休息」
        long_task = "整理毕业论文第3章雷达检测仿真实验数据与误差分析汇总"
        pomodoro.start(focus_minutes=25, task_label=long_task)
        bar.present()
        self.assertTrue(bar.isVisible())
        self.assertIn("专注中", bar.phase_label.text())
        self.assertEqual(bar.clock_label.text(), "25:00")
        self.assertTrue(bar.task_label.isVisible())
        self.assertTrue(bar.task_label.text().startswith("目标："))
        self.assertTrue(bar.task_label.text().endswith("…"))
        self.assertEqual(bar.task_label.toolTip(), long_task)
        self.assertEqual(bar.toggle_button.text(), "暂停")
        self.assertEqual(bar.skip_button.text(), "休息")

        # 点击暂停 / 继续按钮驱动真实 Pomodoro 状态
        bar.toggle_button.click()
        self.assertTrue(pomodoro.paused)
        self.assertIn("已暂停", bar.phase_label.text())
        self.assertEqual(bar.toggle_button.text(), "继续")

        bar.toggle_button.click()
        self.assertTrue(pomodoro.running)
        self.assertEqual(bar.toggle_button.text(), "暂停")

        # 推进到专注结束进入 waiting 态：按钮切换为「下一段」，隐藏跳过按钮
        now[0] += 25 * 60 + 1
        pomodoro.tick()
        self.assertTrue(pomodoro.waiting)
        self.assertEqual(bar.toggle_button.text(), "下一段")
        self.assertFalse(bar.skip_button.isVisible())

        # 点击「下一段」进入短休息
        bar.toggle_button.click()
        self.assertEqual(pomodoro.phase, "short_break")
        self.assertEqual(bar.skip_button.text(), "跳过")
        self.assertTrue(bar.skip_button.isVisible())

        # 白噪音标签切换 & 按钮信号 + 左键双击触发详情，右键双击不触发
        bar.set_ambient_mode("off")
        self.assertEqual(bar.ambient_button.text(), "静音")
        bar.set_ambient_mode("rain")
        self.assertNotEqual(bar.ambient_button.text(), "静音")
        self.assertIn("点击切换", bar.ambient_button.toolTip())

        ambient_hits = []
        detail_hits = []
        bar.toggle_ambient_requested.connect(lambda: ambient_hits.append(1))
        bar.open_dialog_requested.connect(lambda: detail_hits.append(1))
        bar.ambient_button.click()
        bar.detail_button.click()
        self.assertEqual(len(ambient_hits), 1)
        self.assertEqual(len(detail_hits), 1)

        left_dbl = QMouseEvent(
            QEvent.MouseButtonDblClick, QPointF(20, 20), QPointF(20, 20),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        )
        right_dbl = QMouseEvent(
            QEvent.MouseButtonDblClick, QPointF(20, 20), QPointF(20, 20),
            Qt.RightButton, Qt.RightButton, Qt.NoModifier,
        )
        bar.mouseDoubleClickEvent(left_dbl)
        bar.mouseDoubleClickEvent(right_dbl)
        self.assertEqual(len(detail_hits), 2)

        # 绘制测试 + pet 移动重定位 + pet 隐藏联动隐藏
        self.assertFalse(bar.grab().isNull())
        pet.move(360, 340)
        self.app.processEvents()
        pet.hide()
        self.app.processEvents()
        self.assertFalse(bar.isVisible())


# =====================================================================
# 5. festival_interactions.py：节日菜单、圣诞袜子与万圣节状态流转
# =====================================================================


class _DummyStore:
    def __init__(self, root: Path, *, fail_write: bool = False):
        self.root = root
        self.fail_write = fail_write
        self.settings = {"proactive": True}

    def write(self, name: str, payload):
        if self.fail_write:
            raise OSError("read-only disk")
        (self.root / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class FestivalInteractionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _make_fixture(self, tmp_path: Path, now_dt: datetime):
        class _DummyBubble(QWidget):
            def __init__(self):
                super().__init__()
                self.said = []

            def say(self, text, sec=5, **kw):
                self.said.append((text, sec, kw))

        bubble = _DummyBubble()
        self.addCleanup(bubble.deleteLater)
        pet = QWidget()
        pet.resize(260, 260)
        pet.show()
        self.addCleanup(pet.close)
        self.addCleanup(pet.deleteLater)
        pet.bubble = bubble
        pet.dragging = False
        pet.comfort = SimpleNamespace(kind="")
        pet.actions_performed = []
        pet.comforts_received = []
        pet.perform_action = lambda name: pet.actions_performed.append(name)
        pet.receive_comfort = lambda kind: (pet.comforts_received.append(kind) or True)

        menu = QMenu()
        gift_menu = QMenu()
        self.addCleanup(menu.deleteLater)
        self.addCleanup(gift_menu.deleteLater)
        ord_act = gift_menu.addAction("常规小礼物")
        status_label = SimpleNamespace(text="", setText=lambda t: setattr(status_label, "text", t))
        notes = []
        clock = [now_dt]

        controller = SimpleNamespace(
            store=_DummyStore(tmp_path),
            pet=pet,
            mini_player=QWidget(),
            term_inscription=QWidget(),
            menu=menu,
            gift_menu=gift_menu,
            ordinary_gift_actions=[ord_act],
            closing=False,
            manual_hidden=False,
            speech_suppressed=False,
            active_mode="normal",
            paused=False,
            transition_kind="",
            delivery=SimpleNamespace(active=False),
            bridge=SimpleNamespace(busy=False),
            panel=SimpleNamespace(status=status_label, isVisible=lambda: False),
            engine=SimpleNamespace(is_quiet_hour=lambda _h: False),
            agenda_windows=SimpleNamespace(popup=None),
            last_idle=10.0,
            local_now=lambda: clock[0],
            activity_elapsed=lambda _now: 1.5,
            sync_festival=MagicMock(),
            desktop_state=SimpleNamespace(note=lambda k, t: notes.append((k, t))),
        )
        self.addCleanup(controller.mini_player.deleteLater)
        self.addCleanup(controller.term_inscription.deleteLater)
        fi = FestivalInteractions(controller)
        self.addCleanup(fi.halloween.cancel)
        return fi, controller, clock, notes

    def test_corrupt_record_fallback_menu_lifecycle_and_mid_autumn_gift(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 损坏 JSON 文件应被容错忽略
            (tmp_path / "festival_visits.json").write_text("{broken json", encoding="utf-8")
            # 2026-09-25 为 2026 年中秋节
            mid_autumn = date(2026, 9, 25)
            fi, c, clock, _ = self._make_fixture(tmp_path, datetime(2026, 9, 25, 19, 0))
            self.assertEqual(fi.record, {})

            fi.set_day(mid_autumn, "mid_autumn")
            self.assertIsNotNone(fi.action)
            self.assertEqual(fi.action.text(), MENU_LABELS["mid_autumn"])
            self.assertTrue(fi.action.isEnabled())

            # 跨天/不匹配节日键时拒绝激活并触发 refresh_menu
            self.assertFalse(fi.activate(date(2026, 9, 24), "mid_autumn"))
            self.assertTrue(c.sync_festival.called)

            # 正确当天激活中秋礼物：触发 comfort 与专属台词
            self.assertTrue(fi.activate(mid_autumn, "mid_autumn"))
            self.assertEqual(c.pet.comforts_received[-1], "gift_mooncake")
            self.assertEqual(c.pet.bubble.said[-1][0], GIFT_REPLIES["mid_autumn"])

            # 切换到非节日日：自动移除节日菜单项
            fi.set_day(date(2026, 9, 26), "")
            self.assertIsNone(fi.action)

    def test_christmas_stocking_fill_save_error_and_next_day_thanks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xmas = date(2026, 12, 25)
            fi, c, clock, notes = self._make_fixture(tmp_path, datetime(2026, 12, 25, 23, 30))
            fi.set_day(xmas, "christmas")

            # 清醒态袜子不可见，无法塞礼物
            self.assertFalse(fi.stocking_visible())
            self.assertFalse(fi.fill_stocking())

            # 进入睡眠态：袜子可见，写入失败时提示错误且不置位
            c.active_mode = "sleep"
            self.assertTrue(fi.stocking_visible())
            c.store.fail_write = True
            self.assertFalse(fi.fill_stocking())
            self.assertIn("暂时无法保存", c.panel.status.text)
            self.assertFalse(fi.stocking_filled())

            # 恢复可写：成功塞入礼物、持久化、禁止重复塞入，且可绘制袜子
            c.store.fail_write = False
            self.assertTrue(fi.activate(xmas, "christmas"))
            self.assertTrue(fi.stocking_filled())
            self.assertFalse(fi.fill_stocking())
            self.assertFalse(fi.action.isEnabled())

            canvas = _paint_canvas(260)
            with QPainter(canvas) as p:
                fi.draw_stocking(p)
            self.assertTrue(_has_visible_pixels(canvas))

            # 次日清晨醒来 tick：自动致谢一次并记录 thanked，之后不再重复
            clock[0] = datetime(2026, 12, 26, 8, 30)
            c.active_mode = "normal"
            fi.set_day(date(2026, 12, 26), "")
            fi.tick(clock[0])
            self.assertEqual(fi.record.get("thanked"), "2026-12-25")
            self.assertTrue(any("袜子鼓鼓的" in msg for msg, _, _ in c.pet.bubble.said))
            self.assertTrue(any(k == "stocking_gift" for k, _ in notes))

            before_count = len(c.pet.bubble.said)
            fi.tick(clock[0])
            self.assertEqual(len(c.pet.bubble.said), before_count)

    def test_halloween_resolved_prank_and_candy_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hw_day = date(2026, 10, 31)
            fi, c, _, notes = self._make_fixture(tmp_path, datetime(2026, 10, 31, 20, 0))
            fi.set_day(hw_day, "halloween")
            self.assertTrue(fi.can_play_halloween())
            self.assertTrue(fi.give_halloween_candy())
            self.assertEqual(c.pet.comforts_received[-1], "gift_halloween_candy")

            fi.halloween_resolved("2026-10-31", "declined")
            self.assertEqual(fi.record.get("halloween"), "2026-10-31")
            self.assertIn("hop", c.pet.actions_performed)
            self.assertTrue(any(k == "halloween_prank" for k, _ in notes))


# =====================================================================
# 6. archive_quote_card.py：归档引用卡片渲染、多条折叠与编辑校验
# =====================================================================


class ArchiveQuoteCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_card_render_escape_height_and_clear(self):
        card = ArchiveQuoteCard()
        self.addCleanup(card.deleteLater)

        self.assertFalse(card.set_quote(None))
        self.assertFalse(card.set_quote({"target": 1, "messages": []}))
        self.assertFalse(card.isVisible())

        # 单条消息：高度 50px，HTML 特殊字符必须安全转义
        single = {
            "target": 10,
            "messages": [{"seq": 10, "role": "user", "time": "2026-10-01T09:30:00", "text": "<b>测试</b>\n换行"}],
        }
        self.assertTrue(card.set_quote(single))
        self.assertEqual(card.title.text(), "归档引用 · 1 条消息")
        self.assertEqual(card.preview.height(), 50)
        html = card.preview.toHtml()
        plain = card.preview.toPlainText()
        self.assertIn("选中原句", plain)
        self.assertIn("<b>测试</b>", plain)
        self.assertIn("&lt;b&gt;测试&lt;/b&gt;", html)
        self.assertIn('name="target"', html)

        # 多条消息：高度扩展为 84px
        multi = {
            "target": 2,
            "messages": [
                {"seq": 1, "role": "user", "time": "2026-10-01T09:00:00", "text": "前文第一句"},
                {"seq": 2, "role": "assistant", "time": "2026-10-01T09:01:00", "text": "核心命中句"},
                {"seq": 3, "role": "user", "time": "", "text": "后文跟进句"},
            ],
        }
        self.assertTrue(card.set_quote(multi))
        self.assertEqual(card.title.text(), "归档引用 · 3 条消息")
        self.assertEqual(card.preview.height(), 84)
        self.assertEqual(_byline({"role": "assistant", "time": ""}), "Miku")

        card.remove_button.click()
        self.assertIsNone(card.quote)
        self.assertFalse(card.isVisible())

    def test_quote_editor_validation_truncation_limits_and_neighbor_folding(self):
        card = ArchiveQuoteCard()
        self.addCleanup(card.deleteLater)
        multi = {
            "target": 2,
            "messages": [
                {"seq": 1, "role": "user", "time": "2026-10-01T09:00:00", "text": "可折叠上文"},
                {"seq": 2, "role": "assistant", "time": "2026-10-01T09:01:00", "text": "目标原句"},
                {"seq": 3, "role": "user", "time": "2026-10-01T09:02:00", "text": "可折叠下文"},
            ],
        }
        card.set_quote(multi)
        editor = QuoteEditor(card.quote, card)
        self.addCleanup(editor.deleteLater)

        # 1. 清空目标原句 -> 报错误并禁用保存
        target_edit = editor.rows[1][2]
        target_edit.setPlainText("   ")
        self.assertFalse(editor.save_button.isEnabled())
        self.assertIn("保留选中原句", editor.error.text())

        # 2. 目标原句超字数上限 -> 禁用保存
        target_edit.setPlainText("字" * (TARGET_TEXT_LIMIT + 1))
        self.assertFalse(editor.save_button.isEnabled())
        self.assertIn(str(TARGET_TEXT_LIMIT), editor.error.text())

        # 3. 邻居超字数上限 -> 禁用保存；取消勾选该邻居后自动折叠并恢复可保存
        target_edit.setPlainText("精简后的目标句")
        neighbor_cb, neighbor_edit = editor.rows[0][1], editor.rows[0][2]
        neighbor_edit.setPlainText("邻" * (NEIGHBOR_TEXT_LIMIT + 1))
        self.assertFalse(editor.save_button.isEnabled())
        self.assertIn(str(NEIGHBOR_TEXT_LIMIT), editor.error.text())

        neighbor_cb.setChecked(False)
        self.assertFalse(neighbor_edit.isEnabled())
        self.assertTrue(editor.save_button.isEnabled())
        self.assertEqual(editor.error.text(), "")

        edited = editor.edited_quote()
        self.assertEqual([m["seq"] for m in edited["messages"]], [2, 3])
        self.assertEqual(edited["messages"][0]["text"], "精简后的目标句")

        # 验证经 ArchiveQuoteCard.edit() 回调回写
        card.edit()
        self.assertIsNotNone(card.editor)
        card.editor.rows[2][1].setChecked(False)
        card.editor.accept()
        self.app.processEvents()
        self.assertIsNone(card.editor)
        self.assertEqual(len(card.quote["messages"]), 2)


# =====================================================================
# 7. idle_props.py：待机花瓣/音符/风车道具渲染与时间窗边界
# =====================================================================


class IdlePropsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _draw_prop(self, scene: Scene, elapsed: float, visibility: float = 1.0) -> QImage:
        img = _paint_canvas(512)
        pose = Pose(idle_scene=scene, idle_elapsed=elapsed, idle_visibility=visibility)
        hands = (QPointF(195.0, 295.0), QPointF(315.0, 295.0))
        with QPainter(img) as p:
            idle_props.paint(p, pose, hands)
        return img

    def test_idle_props_visibility_and_three_scenes_boundaries(self):
        # NONE 场景或可见度为 0 时画布保持完全透明
        self.assertFalse(_has_visible_pixels(self._draw_prop(Scene.NONE, 1.5, 1.0)))
        self.assertFalse(_has_visible_pixels(self._draw_prop(Scene.PETAL, 1.5, 0.0)))

        # PETAL：降落期与飞离期均绘出花瓣且位置不同
        petal_a = self._draw_prop(Scene.PETAL, 1.0)
        petal_b = self._draw_prop(Scene.PETAL, 3.8)
        self.assertTrue(_has_visible_pixels(petal_a))
        self.assertTrue(_has_visible_pixels(petal_b))
        self.assertNotEqual(petal_a, petal_b)

        # RHYTHM：节拍窗口内绘出音符，窗口外无像素
        beat_t = BEATS[0][0] + 0.30
        self.assertTrue(_has_visible_pixels(self._draw_prop(Scene.RHYTHM, beat_t)))
        self.assertFalse(_has_visible_pixels(self._draw_prop(Scene.RHYTHM, 25.0)))

        # PINWHEEL：展示窗外不显示，展示窗内两段时刻随旋转产生不同像素
        self.assertFalse(_has_visible_pixels(self._draw_prop(Scene.PINWHEEL, 0.05)))
        self.assertFalse(_has_visible_pixels(self._draw_prop(Scene.PINWHEEL, 6.0)))
        pw_a = self._draw_prop(Scene.PINWHEEL, 1.75)
        pw_b = self._draw_prop(Scene.PINWHEEL, 3.15)
        self.assertTrue(_has_visible_pixels(pw_a))
        self.assertTrue(_has_visible_pixels(pw_b))
        self.assertNotEqual(pw_a, pw_b)


# =====================================================================
# 8. agenda_ui.py：日程弹窗、抑制、确认失败容错与预览边界
# =====================================================================


class AgendaWindowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_editor_due_popup_suppress_confirm_error_and_preview_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            pet = QWidget()
            pet.resize(240, 240)
            pet.show()
            self.addCleanup(pet.close)
            self.addCleanup(pet.deleteLater)

            now = [datetime(2026, 6, 15, 10, 0, 12)]
            aw = agenda_ui.AgendaWindows(Path(tmp), lambda: now[0], pet)
            self.addCleanup(aw.shutdown)

            # 添加一条恰好到期的日程 + 闰日生日 (2月29日) 测平年钳位
            aw.agenda.add(datetime(2026, 6, 15, 10, 0), "喝水休息一下")
            aw.agenda.set_birthday(2, 29)

            # 打开编辑器
            aw.open_editor(QIcon())
            self.assertIsNotNone(aw.editor)
            self.assertIn(aw.editor, aw.windows())

            # 首次轮询弹出到期提醒；同分钟内再次轮询幂等不重建弹窗
            aw.poll(suppressed=False)
            self.assertIsNotNone(aw.popup)
            first_popup = aw.popup
            self.assertIn(first_popup, aw.windows())
            aw.poll(suppressed=False)
            self.assertIs(aw.popup, first_popup)

            # 抑制模式隐藏弹窗并关闭预览
            aw.show_preview("event")
            self.assertIsNotNone(aw.preview)
            aw.poll(suppressed=True)
            self.assertFalse(first_popup.isVisible())
            self.assertIsNone(aw.preview)

            # 解除抑制重新展示原提醒
            aw.poll(suppressed=False)
            self.assertTrue(aw.popup.isVisible())

            # 忽略过期的非当前 popup 确认
            aw.confirm(object())
            self.assertIsNotNone(aw.popup)

            # acknowledge 抛出 OSError 时保留弹窗并展示错误
            with patch.object(aw.agenda, "acknowledge", side_effect=OSError("locked")), \
                    patch.object(aw.popup, "show_error") as show_err:
                aw.confirm(aw.popup)
            self.assertIsNotNone(aw.popup)
            show_err.assert_called_once()

            # 正常确认后关闭弹窗并标记完成
            aw.confirm(aw.popup)
            self.assertIsNone(aw.popup)
            self.assertEqual(aw.agenda.due(now[0].replace(second=0, microsecond=0)), [])

            # 预览三种合法类型（平年 2026 下 2/29 钳位至 2/28）与未知类型忽略
            aw.show_preview("user_birthday")
            self.assertIsNotNone(aw.preview)
            self.assertEqual(aw.preview.scene.notice.when.month, 2)
            self.assertEqual(aw.preview.scene.notice.when.day, 28)

            aw.show_preview("miku_birthday")
            self.assertEqual((aw.preview.scene.notice.when.month, aw.preview.scene.notice.when.day), (8, 31))

            prev_ref = aw.preview
            aw.show_preview("unknown_kind")
            self.assertIs(aw.preview, prev_ref)

            # shutdown 幂等清理全部窗口
            aw.shutdown()
            aw.shutdown()
            self.assertEqual(aw.windows(), ())


# =====================================================================
# 9. song_buffer.py：非 Windows / 坏路径 / 关闭幂等 / 音量钳位与 HRESULT
# =====================================================================


class SongBufferTests(unittest.TestCase):
    def test_non_windows_empty_invalid_and_zero_frame_wav_open_returns_false(self):
        buf = SongBuffer()
        # 非 Windows 平台直接返回 False
        with patch.object(song_buffer.os, "name", "posix"):
            self.assertFalse(buf.open("any.wav", 80, 0.0))

        # 空路径与不存在文件安全返回 False
        with patch.object(song_buffer.os, "name", "nt"):
            self.assertFalse(buf.open("", 80, 0.0))
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                self.assertFalse(buf.open(tmp_path / "missing.wav", 80, 0.0))

                # 损坏 WAV 内容
                bad_wav = tmp_path / "corrupt.wav"
                bad_wav.write_bytes(b"not a riff wave file")
                self.assertFalse(buf.open(bad_wav, 80, 0.0))

                # 合法 WAV 头但 0 帧空音频
                empty_wav = tmp_path / "empty.wav"
                with wave.open(str(empty_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(22050)
                    wf.writeframes(b"")
                self.assertFalse(buf.open(empty_wav, 80, 0.0))

    def test_close_idempotent_volume_clamping_position_and_hresult_check(self):
        buf = SongBuffer()
        # 未打开时关闭幂等、音量返回 False、位置返回 None
        buf.close()
        buf.close()
        self.assertFalse(buf.set_volume(50))
        self.assertIsNone(buf.position())

        # _check 正负 HRESULT 行为
        song_buffer._check(0)
        song_buffer._check(1)
        with self.assertRaises(OSError) as ctx:
            song_buffer._check(-2005401480)
        self.assertIn("0x88780078", str(ctx.exception))

        # 模拟有效 DirectSound 缓冲区，校验音量钳位 [-10000, 0]、position 换算与 close 顺序
        calls = []

        def fake_call(obj, slot, parameters=(), arguments=()):
            calls.append((slot, arguments))
            if slot == 4:  # GetCurrentPosition
                ptr_cursor = arguments[0]
                ctypes.cast(ptr_cursor, ctypes.POINTER(ctypes.c_uint32)).contents.value = 44100
            return 0

        buf.buffer = ctypes.c_void_p(0x1234)
        buf.device = ctypes.c_void_p(0x5678)
        buf.bytes_per_second = 88200

        with patch.object(song_buffer, "_call", side_effect=fake_call):
            self.assertTrue(buf.set_volume(-50))
            self.assertEqual(calls[-1], (15, (-10000,)))

            self.assertTrue(buf.set_volume(0))
            self.assertEqual(calls[-1], (15, (-10000,)))

            self.assertTrue(buf.set_volume(50))
            self.assertEqual(calls[-1], (15, (round(2000 * math.log10(0.5)),)))

            self.assertTrue(buf.set_volume(100))
            self.assertEqual(calls[-1], (15, (0,)))

            self.assertTrue(buf.set_volume(250))
            self.assertEqual(calls[-1], (15, (0,)))

            self.assertAlmostEqual(buf.position(), 0.5, places=6)

            calls.clear()
            buf.close()
            # 按序 Stop(18) -> Release buffer(2) -> Release device(2)
            self.assertEqual([slot for slot, _ in calls], [18, 2, 2])
            self.assertFalse(buf.buffer)
            self.assertFalse(buf.device)

            # 二次关闭幂等：不触发任何额外 COM 调用
            calls.clear()
            buf.close()
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

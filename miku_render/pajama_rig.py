# -*- coding: utf-8 -*-
"""居家睡衣皮肤「真·分层 2D 骨骼」物理渲染器与 60fps 连续面部/关节引擎。

完整对齐原版 PuppetRenderer (rig.py) 的核心设计逻辑：
  - 永远锁死单一 head_open 脸型轮廓底图，彻底杜绝拖动或小动作时脸型跳变与表情 PPT 感；
  - 眼部采用连续不透明眼睑遮罩 (_aperture) + 随动上睫毛 + 眼眶内瞳孔连续跟随鼠标；
  - 嘴部采用本地皮肤渐变底板 + 连续缩放张合说话口型 / 连续微笑 / 惊讶 / 抿嘴变形；
  - 生闷气与拳击蓄力采用原版同款 5x6 脸颊局部连续鼓腮变形 + 柔粉腮红光晕 + 连续微皱眉；
  - 取消双边发束边缘内推收起逻辑，双马尾始终保持自然蓬松外展并与 120Hz 4 节弹簧物理联动；
  - 60 张旧版道具图与 9 套回退动作路径改为按需惰性加载（由 pajama_fallback_props.py 承接）。
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap, QPolygonF, QTransform

from miku_render.pajama_rig_assets import PajamaRigAssetsMixin
from miku_render.pajama_rig_face_edge import PajamaRigFaceEdgeMixin
from miku_render.pajama_springs import (
    _ChainSpring as _ChainSpring,
    _LazyPropsMap as _LazyPropsMap,
    _ScalarSpring as _ScalarSpring,
    _clamp as _clamp,
    _fc_tangent as _fc_tangent,
    _lerp as _lerp,
    _periodic_hermite as _periodic_hermite,
    _smoothstep as _smoothstep,
    _soft_clamp_coord as _soft_clamp_coord,
)
from render_effects import draw_contact_shadow

if TYPE_CHECKING:
    from motion import Pose

_CORE_PARTS = (
    "head_open",
    "head_blink",
    "head_talk",
    "head_happy",
    "body",
    "left_hair",
    "right_hair",
    "left_foot",
    "right_foot",
)


def _load_fallback_props():
    """惰性导入回退道具动作绘制模块，避免 clip.zip 就绪时解析数千行冷代码。"""
    import pajama_fallback_props
    return pajama_fallback_props


class PajamaPuppetRig(PajamaRigAssetsMixin, PajamaRigFaceEdgeMixin):
    """居家睡衣真分层 2D 骨骼渲染器（完整对接原版 MotionEngine Pose 与连续面部引擎）。"""

    DJ_DECK_RECT = QRectF(93.0, 335.0, 326.0, 70.0)

    def __init__(self, rig_dir: Path) -> None:
        self.rig_dir = Path(rig_dir)
        cfg_path = self.rig_dir / "rig.json"
        if not cfg_path.is_file():
            raise FileNotFoundError(f"缺少居家睡衣骨骼配置: {cfg_path}")
        self.config: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.parts: dict[str, QImage] = {}
        self._boxes: dict[str, QRectF] = {}
        parts_cfg = self.config["parts"]
        for name, spec in parts_cfg.items():
            self._boxes[name] = QRectF(*spec["target"])
        for name in _CORE_PARTS:
            spec = parts_cfg.get(name)
            if spec is None:
                raise ValueError(f"缺少居家睡衣骨骼部件: {name}")
            img = QImage(str(self.rig_dir / spec["image"]))
            if img.isNull():
                raise ValueError(f"缺少居家睡衣骨骼部件: {name}")
            self.parts[name] = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

        # 60 张旧版道具图完全按需惰性加载，避免冷启动 115ms + 24.8MB RAM 浪费
        self.props = _LazyPropsMap(self.rig_dir, self.config.get("props", {}))

        # 惰性缓存槽（日常渲染完全不触发构建）
        self._body_armless_cache: QImage | None = None
        self._body_collar_cache: QImage | None = None
        self._gaming_collar_cache: QImage | None = None
        self._boxing_arm_cels_cache: dict[str, list[dict[str, Any]]] | None = None
        self._dj_arm_cels_cache: dict[str, Any] | None = None
        self._singing_arm_cels_cache: dict[str, Any] | None = None
        self._eating_arm_cels_cache: dict[str, Any] | None = None
        self._tambourine_cels_cache: dict[str, Any] | None = None
        self._maracas_cels_cache: dict[str, Any] | None = None
        self._baseball_cels_cache: list[dict[str, Any]] | None = None
        self._pet_cat_cels_cache: dict[str, Any] | None = None

        self._box_springs_cache: dict[str, _ScalarSpring] | None = None
        self._game_springs_cache: dict[str, _ScalarSpring] | None = None
        self._dj_springs_cache: dict[str, _ScalarSpring] | None = None
        self._sing_springs_cache: dict[str, _ScalarSpring] | None = None
        self._eat_springs_cache: dict[str, _ScalarSpring] | None = None
        self._tamb_springs_cache: dict[str, _ScalarSpring] | None = None
        self._mara_springs_cache: dict[str, _ScalarSpring] | None = None
        self._bat_springs_cache: dict[str, _ScalarSpring] | None = None
        self._cat_springs_cache: dict[str, _ScalarSpring] | None = None

        self._meshes: dict[
            tuple[int, int, int, int],
            tuple[tuple[QPolygonF, QRectF, QRectF, tuple[tuple[float, float], ...]], ...],
        ] = {}
        self._body_geometry: dict[
            tuple[float, float],
            tuple[int, float, float, float, float, float],
        ] = {}
        self._hair_spring_l = _ChainSpring()
        self._hair_spring_r = _ChainSpring()
        self._last_boxing_t = -1.0
        self._last_gaming_t = -1.0
        self._last_dj_t = -1.0
        self._last_singing_t = -1.0
        self._last_eating_t = -1.0
        self._last_tamb_t = -1.0
        self._last_mara_t = -1.0
        self._last_bat_t = -1.0
        self._last_cat_t = -1.0
        self._rim_buffers: dict[Any, Any] = {}
        self.last_image = QImage()

        # 基于单一 head_open 底图预构建全部连续局部面部资产（零逐像素 Qt 调用）
        self._init_continuous_face_assets()

    # ==================== 惰性回退资产与弹簧属性 ====================

    @property
    def body_armless(self) -> QImage:
        if self._body_armless_cache is None:
            self._body_armless_cache = self._build_armless_torso(self.parts["body"])
        return self._body_armless_cache

    @property
    def body_collar(self) -> QImage:
        if self._body_collar_cache is None:
            self._body_collar_cache = self._build_collar_overlay(self.body_armless, cut_ratio=0.35)
        return self._body_collar_cache

    @property
    def gaming_collar(self) -> QImage:
        if self._gaming_collar_cache is None:
            gb = self.props.get("gaming_body")
            self._gaming_collar_cache = (
                self._build_collar_overlay(gb, cut_ratio=0.27)
                if gb is not None and not gb.isNull()
                else QImage()
            )
        return self._gaming_collar_cache

    @property
    def boxing_arm_cels(self) -> dict[str, list[dict[str, Any]]]:
        if self._boxing_arm_cels_cache is None:
            self._boxing_arm_cels_cache = _load_fallback_props().init_boxing_arm_cels(self)
        return self._boxing_arm_cels_cache

    @property
    def dj_arm_cels(self) -> dict[str, Any]:
        if self._dj_arm_cels_cache is None:
            self._dj_arm_cels_cache = _load_fallback_props().init_dj_arm_cels(self)
        return self._dj_arm_cels_cache

    @property
    def singing_arm_cels(self) -> dict[str, Any]:
        if self._singing_arm_cels_cache is None:
            self._singing_arm_cels_cache = _load_fallback_props().init_singing_arm_cels(self)
        return self._singing_arm_cels_cache

    @property
    def eating_arm_cels(self) -> dict[str, Any]:
        if self._eating_arm_cels_cache is None:
            self._eating_arm_cels_cache = _load_fallback_props().init_eating_arm_cels(self)
        return self._eating_arm_cels_cache

    @property
    def tambourine_cels(self) -> dict[str, Any]:
        if self._tambourine_cels_cache is None:
            self._tambourine_cels_cache = _load_fallback_props().init_tambourine_cels(self)
        return self._tambourine_cels_cache

    @property
    def maracas_cels(self) -> dict[str, Any]:
        if self._maracas_cels_cache is None:
            self._maracas_cels_cache = _load_fallback_props().init_maracas_cels(self)
        return self._maracas_cels_cache

    @property
    def baseball_cels(self) -> list[dict[str, Any]]:
        if self._baseball_cels_cache is None:
            self._baseball_cels_cache = _load_fallback_props().init_baseball_cels(self)
        return self._baseball_cels_cache

    @property
    def pet_cat_cels(self) -> dict[str, Any]:
        if self._pet_cat_cels_cache is None:
            self._pet_cat_cels_cache = _load_fallback_props().init_pet_cat_cels(self)
        return self._pet_cat_cels_cache

    @property
    def _box_springs(self) -> dict[str, _ScalarSpring]:
        if self._box_springs_cache is None:
            self._box_springs_cache = _load_fallback_props().make_boxing_springs()
        return self._box_springs_cache

    @property
    def _game_springs(self) -> dict[str, _ScalarSpring]:
        if self._game_springs_cache is None:
            self._game_springs_cache = _load_fallback_props().make_gaming_springs()
        return self._game_springs_cache

    @property
    def _dj_springs(self) -> dict[str, _ScalarSpring]:
        if self._dj_springs_cache is None:
            self._dj_springs_cache = _load_fallback_props().make_dj_springs()
        return self._dj_springs_cache

    @property
    def _sing_springs(self) -> dict[str, _ScalarSpring]:
        if self._sing_springs_cache is None:
            self._sing_springs_cache = _load_fallback_props().make_singing_springs()
        return self._sing_springs_cache

    @property
    def _eat_springs(self) -> dict[str, _ScalarSpring]:
        if self._eat_springs_cache is None:
            self._eat_springs_cache = _load_fallback_props().make_eating_springs()
        return self._eat_springs_cache

    @property
    def _tamb_springs(self) -> dict[str, _ScalarSpring]:
        if self._tamb_springs_cache is None:
            self._tamb_springs_cache = _load_fallback_props().make_tambourine_springs()
        return self._tamb_springs_cache

    @property
    def _mara_springs(self) -> dict[str, _ScalarSpring]:
        if self._mara_springs_cache is None:
            self._mara_springs_cache = _load_fallback_props().make_maracas_springs()
        return self._mara_springs_cache

    @property
    def _bat_springs(self) -> dict[str, _ScalarSpring]:
        if self._bat_springs_cache is None:
            self._bat_springs_cache = _load_fallback_props().make_baseball_springs()
        return self._bat_springs_cache

    @property
    def _cat_springs(self) -> dict[str, _ScalarSpring]:
        if self._cat_springs_cache is None:
            self._cat_springs_cache = _load_fallback_props().make_pet_cat_springs()
        return self._cat_springs_cache

    # ==================== 能力探测（纯元数据/存在性检查，不解码道具图） ====================

    @classmethod
    def is_available(cls, assets_root: Path) -> bool:
        rig_dir = Path(assets_root) / "skins" / "pajama" / "rig"
        cfg = rig_dir / "rig.json"
        if not cfg.is_file():
            return False
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        parts = data.get("parts", {})
        return all(k in parts and (rig_dir / parts[k]["image"]).is_file() for k in _CORE_PARTS)

    def has_boxing_rig(self) -> bool:
        return all(f"boxing_arm_0{i}" in self.props for i in range(6)) or (
            "glove_left" in self.props and "glove_right" in self.props
        )

    def has_gaming_rig(self) -> bool:
        return "gaming_body" in self.props and (
            "gaming_arms_pad" in self.props or "gaming_hands" in self.props
        )

    def has_dj_rig(self) -> bool:
        return (
            "dj_deck" in self.props
            and "dj_glasses" in self.props
            and all(f"dj_arm_0{i}" in self.props for i in range(6))
        )

    def has_singing_rig(self) -> bool:
        return "sing_arm_mic" in self.props and all(f"sing_r_0{i}" in self.props for i in range(5))

    def has_eating_rig(self) -> bool:
        return "eat_arm_bowl" in self.props and all(f"eat_chop_0{i}" in self.props for i in range(5))

    def has_tambourine_rig(self) -> bool:
        return all(f"tamb_l_0{i}" in self.props for i in range(3)) and all(
            f"tamb_r_0{i}" in self.props for i in range(3)
        )

    def has_maracas_rig(self) -> bool:
        return all(f"mara_l_0{i}" in self.props for i in range(3)) and all(
            f"mara_r_0{i}" in self.props for i in range(3)
        )

    def has_baseball_rig(self) -> bool:
        return all(f"bat_0{i}" in self.props for i in range(6))

    def has_pet_cat_rig(self) -> bool:
        return (
            "cat_hug_open" in self.props
            and "cat_hug_happy" in self.props
            and all(f"cat_pet_0{i}" in self.props for i in range(4))
        )

    def box(self, name: str) -> QRectF:
        return self._boxes[name]

    def avatar_pixmap(self) -> QPixmap:
        return QPixmap.fromImage(self.parts["head_open"])

    # ==================== 核心几何变形与基础骨骼部件渲染 ====================

    @staticmethod
    def _around(p: QPainter | QTransform, x: float, y: float, angle: float) -> None:
        if abs(angle) > 1e-4:
            p.translate(x, y)
            p.rotate(angle)
            p.translate(-x, -y)

    @staticmethod
    def _body_pivot_y(pose: Pose) -> float:
        carry = float(pose.carry_mix)
        return 430.0 + (172.0 - 430.0) * carry

    @staticmethod
    def _turn(pose: Pose) -> float:
        return _clamp(float(pose.turn), -1.0, 1.0)

    @staticmethod
    def _look_offset(u: float, v: float, yaw: float) -> float:
        side = _clamp(2.0 * u - 1.0, -1.0, 1.0)
        dome = (1.0 - side * side) ** 2
        front = max(0.0, 1.0 - ((v - 0.65) / 0.69) ** 2)
        return yaw * dome * (0.010 + 0.052 * front) - 0.022 * yaw * yaw * side

    @staticmethod
    def _hair_mesh_grid(canvas_px: int) -> tuple[int, int]:
        """按目标画布物理像素自适应双马尾细分密度：常规 270px 降载提速，高分 440px+ 保持 6x24。"""
        if canvas_px >= 440:
            return 6, 24
        if canvas_px >= 320:
            return 5, 18
        return 4, 14

    def _mesh(
        self,
        image: QImage,
        columns: int,
        rows: int,
    ) -> tuple[tuple[QPolygonF, QRectF, QRectF, tuple[tuple[float, float], ...]], ...]:
        w, h = image.width(), image.height()
        key = (w, h, columns, rows)
        if key in self._meshes:
            return self._meshes[key]
        cells: list[tuple[QPolygonF, QRectF, QRectF, tuple[tuple[float, float], ...]]] = []
        for row in range(rows):
            v0 = max(0.0, row / rows - 0.35 / h)
            v1 = min(1.0, (row + 1) / rows + 0.35 / h)
            for col in range(columns):
                u0 = max(0.0, col / columns - 0.35 / w)
                u1 = min(1.0, (col + 1) / columns + 0.35 / w)
                sw, sh = (u1 - u0) * w, (v1 - v0) * h
                source = QPolygonF([QPointF(0, 0), QPointF(sw, 0), QPointF(sw, sh), QPointF(0, sh)])
                cells.append((
                    source,
                    QRectF(0, 0, sw, sh),
                    QRectF(u0 * w, v0 * h, sw, sh),
                    ((u0, v0), (u1, v0), (u1, v1), (u0, v1)),
                ))
        self._meshes[key] = tuple(cells)
        return self._meshes[key]

    def _warp(
        self,
        painter: QPainter,
        image: QImage,
        mapping: Callable[[float, float], tuple[float, float]],
        columns: int = 1,
        rows: int = 18,
    ) -> None:
        for source, target_rect, source_rect, uv in self._mesh(image, columns, rows):
            pts = [mapping(u, v) for u, v in uv]
            p0, p1, p2, p3 = pts
            # 凸性校验：自交/凹/退化四边形会使 quadToQuad 射影消失线落入源图内导致像素炸屏
            c0 = (p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0])
            c1 = (p2[0] - p1[0]) * (p3[1] - p2[1]) - (p2[1] - p1[1]) * (p3[0] - p2[0])
            c2 = (p3[0] - p2[0]) * (p0[1] - p3[1]) - (p3[1] - p2[1]) * (p0[0] - p3[0])
            c3 = (p0[0] - p3[0]) * (p1[1] - p0[1]) - (p0[1] - p3[1]) * (p1[0] - p0[0])
            if not (
                (c0 > 1e-3 and c1 > 1e-3 and c2 > 1e-3 and c3 > 1e-3)
                or (c0 < -1e-3 and c1 < -1e-3 and c2 < -1e-3 and c3 < -1e-3)
            ):
                continue
            dest = QPolygonF([QPointF(px, py) for px, py in pts])
            transform = QTransform()
            if not QTransform.quadToQuad(source, dest, transform):
                continue
            painter.save()
            painter.setWorldTransform(transform, True)
            painter.drawImage(target_rect, image, source_rect)
            painter.restore()

    def _head_transform(
        self,
        pose: Pose,
        *,
        extra_x: float = 0.0,
        extra_y: float = 0.0,
        extra_angle: float = 0.0,
    ) -> QTransform:
        turn = self._turn(pose)
        hx = float(pose.head_x) * 512.0 / 300.0 + turn * 3.5 + extra_x
        hy = float(pose.head_y) * 512.0 / 300.0 + extra_y
        ha = float(pose.head_angle) + extra_angle
        box = self.box("head_open")
        pivot_x, pivot_y = box.center().x(), box.bottom() - 16.0
        matrix = QTransform()
        matrix.translate(hx, hy)
        matrix.translate(pivot_x, pivot_y)
        matrix.rotate(ha)
        if abs(turn) > 0.02:
            matrix.scale(1.0 - 0.025 * abs(turn), 1.0)
        matrix.translate(-pivot_x, -pivot_y)
        return matrix

    def _paint_hair(
        self,
        painter: QPainter,
        name: str,
        angles: Sequence[float],
        pose: Pose,
        *,
        head_matrix: QTransform,
        length_scale: float = 1.0,
        extra_flare: float = 0.0,
        clamp_bounds: bool = True,
    ) -> None:
        """渲染自然蓬松外展的 4 节弹簧物理双马尾（网格密度按画布物理像素自适应）。"""
        box = self.box(name)
        pivot = self.config["parts"][name].get("pivot", [0.5, 0.0])
        root_x = box.x() + box.width() * pivot[0]
        root_y = box.y() + box.height() * pivot[1]
        joints = len(angles)
        yaw = float(pose.look_yaw)
        if abs(yaw) > 0.002:
            head = self.box("head_open")
            u = (root_x - head.x()) / head.width()
            v = (root_y - head.y()) / head.height()
            root_x += self._look_offset(u, v, yaw) * head.width()
        root = head_matrix.map(QPointF(root_x, root_y))
        root_x, root_y = root.x(), root.y()
        head_angle = float(pose.head_angle)
        left_tail = name == "left_hair"
        natural_flare = (-1.8 - extra_flare) if left_tail else (1.8 + extra_flare)

        def direction(t: float) -> float:
            root_blend = _smoothstep(0.0, 0.26, t)
            flare = natural_flare * (math.sin(t * math.pi) ** 1.6)
            value = -head_angle * math.exp(-t * 3.0) + flare + angles[0] * root_blend
            for index, angle in enumerate(angles[1:], 1):
                mix = _clamp((t * joints - index + 0.45) / 0.9, 0.0, 1.0)
                value += angle * mix * mix * (3.0 - 2.0 * mix)
            return value

        samples = [(0.0, 0.0)]
        segments = 64
        seg_len = (box.height() * length_scale) / segments
        for i in range(segments):
            rad = math.radians(direction((i + 0.5) / segments))
            samples.append((samples[-1][0] + math.sin(rad) * seg_len, samples[-1][1] + math.cos(rad) * seg_len))

        def spine(t: float) -> tuple[float, float, float]:
            index = min(segments - 1, int(t * segments))
            frac = t * segments - index
            x = samples[index][0] * (1.0 - frac) + samples[index + 1][0] * frac
            y = samples[index][1] * (1.0 - frac) + samples[index + 1][1] * frac
            return x, y, direction(t)

        spine_cache: dict[float, tuple[float, float, float, float]] = {}
        box_w = box.width()
        piv0 = pivot[0]

        dev = painter.device()
        canvas_px = dev.width() if dev is not None else 512
        # 构造局部坐标 <-> 512 逻辑画布坐标的仿射映射，把 body_angle / bob / offset_x 全部计入边界保护
        to_canvas: QTransform | None = None
        from_canvas: QTransform | None = None
        if dev is not None and dev.width() > 0:
            dpr = float(dev.devicePixelRatio()) if hasattr(dev, "devicePixelRatio") else 1.0
            logical_w = dev.width() / max(1e-6, dpr)
            if logical_w > 0.0:
                inv_scale = 512.0 / logical_w
                win_to_512 = QTransform()
                win_to_512.scale(inv_scale, inv_scale)
                win_to_512.translate(0.0, -5.0)
                cand = painter.worldTransform() * win_to_512
                if cand.isAffine():
                    inv, ok = cand.inverted()
                    if ok and inv.isAffine():
                        to_canvas = cand
                        from_canvas = inv

        if not clamp_bounds:
            def _clamp_cross_section(cx: float, cy: float, cos_a: float, sin_a: float) -> tuple[float, float]:
                return cx, cy
        elif to_canvas is not None and from_canvas is not None:
            m11, m21, m31 = to_canvas.m11(), to_canvas.m21(), to_canvas.dx()
            m12, m22, m32 = to_canvas.m12(), to_canvas.m22(), to_canvas.dy()
            i11, i21 = from_canvas.m11(), from_canvas.m21()
            i12, i22 = from_canvas.m12(), from_canvas.m22()

            def _clamp_cross_section(cx: float, cy: float, cos_a: float, sin_a: float) -> tuple[float, float]:
                # 计算整条横截面两端 (u=0, u=1) 在 512 画布中的坐标；安全区内零改动，越界时整束平移收束，
                # 既保持发丝蓬松宽度不压扁，又从根本上避免相邻网格压成奇异四边形。
                d0 = -piv0 * box_w
                d1 = (1.0 - piv0) * box_w
                x0, y0 = cx + cos_a * d0, cy - sin_a * d0
                x1, y1 = cx + cos_a * d1, cy - sin_a * d1
                gx0 = m11 * x0 + m21 * y0 + m31
                gy0 = m12 * x0 + m22 * y0 + m32
                gx1 = m11 * x1 + m21 * y1 + m31
                gy1 = m12 * x1 + m22 * y1 + m32

                min_x, max_x = (gx0, gx1) if gx0 <= gx1 else (gx1, gx0)
                min_y, max_y = (gy0, gy1) if gy0 <= gy1 else (gy1, gy0)
                if 18.0 <= min_x and max_x <= 494.0 and 14.0 <= min_y and max_y <= 498.0:
                    return cx, cy

                shift_x = 0.0
                if min_x < 18.0:
                    shift_x = _soft_clamp_coord(min_x, 18.0, 494.0, 4.0, 508.0) - min_x
                elif max_x > 494.0:
                    shift_x = _soft_clamp_coord(max_x, 18.0, 494.0, 4.0, 508.0) - max_x

                shift_y = 0.0
                if min_y < 14.0:
                    shift_y = _soft_clamp_coord(min_y, 14.0, 498.0, 4.0, 509.0) - min_y
                elif max_y > 498.0:
                    shift_y = _soft_clamp_coord(max_y, 14.0, 498.0, 4.0, 509.0) - max_y

                return cx + i11 * shift_x + i21 * shift_y, cy + i12 * shift_x + i22 * shift_y
        else:
            def _clamp_cross_section(cx: float, cy: float, cos_a: float, sin_a: float) -> tuple[float, float]:
                d0 = -piv0 * box_w
                d1 = (1.0 - piv0) * box_w
                x0, y0 = cx + cos_a * d0, cy - sin_a * d0
                x1, y1 = cx + cos_a * d1, cy - sin_a * d1
                min_x, max_x = (x0, x1) if x0 <= x1 else (x1, x0)
                min_y, max_y = (y0, y1) if y0 <= y1 else (y1, y0)
                if 18.0 <= min_x and max_x <= 494.0 and 14.0 <= min_y and max_y <= 498.0:
                    return cx, cy
                shift_x = 0.0
                if min_x < 18.0:
                    shift_x = _soft_clamp_coord(min_x, 18.0, 494.0, 4.0, 508.0) - min_x
                elif max_x > 494.0:
                    shift_x = _soft_clamp_coord(max_x, 18.0, 494.0, 4.0, 508.0) - max_x
                shift_y = 0.0
                if min_y < 14.0:
                    shift_y = _soft_clamp_coord(min_y, 14.0, 498.0, 4.0, 509.0) - min_y
                elif max_y > 498.0:
                    shift_y = _soft_clamp_coord(max_y, 14.0, 498.0, 4.0, 509.0) - max_y
                return cx + shift_x, cy + shift_y

        def mapping(u: float, v: float) -> tuple[float, float]:
            if v not in spine_cache:
                ox, oy, ang = spine(v)
                rad = math.radians(ang)
                cos_a, sin_a = math.cos(rad), math.sin(rad)
                cx, cy = _clamp_cross_section(root_x + ox, root_y + oy, cos_a, sin_a)
                spine_cache[v] = (cx, cy, cos_a, sin_a)
            cx, cy, cos_a, sin_a = spine_cache[v]
            dist = (u - piv0) * box_w
            return cx + cos_a * dist, cy - sin_a * dist

        cols, rows = self._hair_mesh_grid(canvas_px)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        self._warp(painter, self.parts[name], mapping, columns=cols, rows=rows)
        painter.restore()

    def _paint_foot(
        self,
        p: QPainter,
        side: str,
        pose: Pose,
        *,
        extra_x: float = 0.0,
        extra_y: float = 0.0,
        extra_angle: float = 0.0,
        scale_y: float = 1.0,
    ) -> None:
        name = f"{side}_foot"
        box = self.box(name)
        factor = 512.0 / 300.0
        if side == "left":
            foot_x = float(pose.left_foot_x)
            foot_y = float(pose.left_foot_y)
            foot_angle = float(pose.left_foot_angle)
        else:
            foot_x = float(pose.right_foot_x)
            foot_y = float(pose.right_foot_y)
            foot_angle = float(pose.right_foot_angle)
        x = foot_x * factor + extra_x
        y = (foot_y + float(pose.bob) * float(pose.walk_mix)) * factor + extra_y
        angle = foot_angle + extra_angle
        carry = float(pose.carry_mix)
        p.save()
        if carry > 0.0:
            self._around(p, 256.0, self._body_pivot_y(pose), float(pose.body_angle) * carry)
        p.translate(256.0, 0.0)
        p.scale(1.0 - 0.035 * abs(self._turn(pose)), 1.0)
        p.translate(-256.0, 0.0)
        p.translate(x, y)
        if abs(scale_y - 1.0) > 1e-4:
            p.translate(box.center().x(), box.bottom())
            p.scale(1.0, scale_y)
            p.translate(-box.center().x(), -box.bottom())
        self._around(p, box.center().x(), box.y() + 10.0, angle)
        p.drawImage(box, self.parts[name])
        p.restore()

    def _paint_body(
        self,
        p: QPainter,
        pose: Pose,
        *,
        armless: bool = False,
        squash_x: float = 1.0,
        squash_y: float = 1.0,
        twist: float = 0.0,
        override_img: QImage | None = None,
        seated_mix: float = 0.0,
    ) -> None:
        box = self.box("body")
        src = override_img if override_img is not None else (self.body_armless if armless else self.parts["body"])
        turn = _clamp(self._turn(pose) + twist, -1.0, 1.0)
        breath = float(pose.breath)
        walk_mix = float(pose.walk_mix)
        walk_phase = float(pose.walk_phase)
        wave = math.sin(walk_phase * math.tau - 0.45) * walk_mix - turn * 0.25 * walk_mix

        no_arms = armless or (override_img is not None)
        gestures = (
            0.0 if no_arms else _clamp(float(pose.gesture_l), -16.0, 16.0),
            0.0 if no_arms else _clamp(float(pose.gesture_r), -16.0, 16.0),
        )
        sleeves = (
            0.0 if no_arms else float(pose.sleeve_left),
            0.0 if no_arms else float(pose.sleeve_right),
        )

        def rot(deg: float) -> tuple[float, float]:
            r = math.radians(deg)
            return math.cos(r), math.sin(r)

        signed_lifts = (-gestures[0], gestures[1])
        arms: list[tuple[float, float]] = []
        for idx, lift in enumerate(signed_lifts):
            sign = 1.0 if idx == 0 else -1.0
            ang = lift * 1.25 * sign if lift >= 0 else lift * 0.78 * sign
            arms.append(rot(ang))

        def mapping(u: float, v: float) -> tuple[float, float]:
            key = (u, v)
            if key not in self._body_geometry:
                side = 0 if u < 0.5 else 1
                outward = abs(u - 0.5)
                sleeve_w = math.sin(v * math.pi) * (outward * 2.0) ** 2.6
                arm_w = (
                    _smoothstep(0.16, 0.34, outward)
                    * _smoothstep(0.08, 0.22, v)
                    * (1.0 - _smoothstep(0.68, 0.90, v))
                )
                sh_u = 0.29 if side == 0 else 0.71
                self._body_geometry[key] = (
                    side, sleeve_w, max(0.0, (v - 0.55) * 2.0), arm_w,
                    (u - sh_u) * box.width(), (v - 0.24) * box.height(),
                )
            side, sleeve_w, hem, arm_w, adx, ady = self._body_geometry[key]
            sl_ang = sleeves[side]
            x = box.x() + u * box.width() + sleeve_w * sl_ang * 0.55 + hem * wave * 1.4
            y = box.y() + v * box.height() - breath * 1.45 * (1.0 - v) + sleeve_w * abs(sl_ang) * 0.08
            if gestures[side] and arm_w > 0.001:
                c, s = arms[side]
                lift = signed_lifts[side]
                sx_g = gestures[side] * (0.16 if lift >= 0 else 0.34)
                sy_g = -abs(lift) * (0.68 if lift >= 0 else 0.85)
                x += arm_w * (adx * (c - 1.0) - ady * s + sx_g)
                y += arm_w * (adx * s + ady * (c - 1.0) + sy_g)
            cx = box.center().x()
            cy = box.bottom()
            x = cx + (x - cx) * squash_x * (1.0 - 0.04 * abs(turn)) + turn * 4.5 * (1.0 - v)
            y = cy + (y - cy) * squash_y + turn * (u - 0.5) * 2.0 * (1.0 - v)
            if seated_mix > 0.001:
                low = _smoothstep(0.42, 1.0, v)
                lap = math.sin(math.pi * _clamp((v - 0.32) / 0.68, 0.0, 1.0))
                x += (u - 0.5) * (15.0 * lap + 8.0 * low) * seated_mix
                y -= (5.5 * low + 2.5 * lap) * seated_mix
            return x, y

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        self._warp(p, src, mapping, columns=10, rows=12)
        p.restore()

    def _begin_canvas(self, size: float, dpr: float) -> QImage:
        width = max(1, round(size * dpr))
        height = max(1, round((size + 14) * dpr))
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.GlobalColor.transparent)
        return image

    # ==================== 日常 2D 骨骼渲染入口 ====================

    def render_daily(
        self,
        size: float,
        pose: Pose,
        dpr: float = 1.0,
        *,
        speaking: bool = False,
        state: str = "idle",
        offset_x: float = 0.0,
        max_phys_width: int | None = None,
    ) -> QImage:
        """渲染真·分层 2D 骨骼居家睡衣日常帧（锁死不变形脸底 + 连续眼嘴鼓腮 + 蓬松外展物理双马尾）。"""
        eff_dpr = _clamp(float(dpr), 1.0, 4.0)
        if max_phys_width is not None:
            cap = max(64, int(max_phys_width))
            if float(size) * eff_dpr > cap:
                eff_dpr = max(1.0, min(eff_dpr, cap / max(1.0, float(size))))
        image = self._begin_canvas(size, eff_dpr)
        scale = size / 512.0
        pivot_y = self._body_pivot_y(pose)
        body_angle = float(pose.body_angle)
        bob = float(pose.bob) * 512.0 / 300.0
        head_matrix = self._head_transform(pose)
        happy_state = 1.0 if state == "happy" else None

        with QPainter(image) as p:
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
            p.scale(scale, scale)

            carry_mix = float(pose.carry_mix or 0.0)
            raw_bob = float(pose.bob or 0.0)
            draw_contact_shadow(
                p, 256.0, 486.0, 102.0, 16.5,
                opacity=0.92,
                elevation=max(carry_mix, max(0.0, -raw_bob / 18.0)),
            )

            self._paint_foot(p, "left", pose)
            self._paint_foot(p, "right", pose)

            p.save()
            p.translate(0.0, bob)
            self._around(p, 256.0, pivot_y, body_angle)

            self._paint_hair(p, "left_hair", pose.hair_left, pose, head_matrix=head_matrix)
            self._paint_hair(p, "right_hair", pose.hair_right, pose, head_matrix=head_matrix)

            self._paint_body(p, pose, armless=False)
            self._paint_head(p, pose, speaking, head_matrix, happy_mix=happy_state)
            p.restore()

        self.last_image = image
        return image

    # ==================== 9 套旧版分层骨骼道具动作回退代理（首次调用时惰性导入） ====================

    def render_boxing(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_boxing(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, offset_x=offset_x,
        )

    def render_gaming(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_gaming(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, offset_x=offset_x,
        )

    def render_dj(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, sound_level: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_dj(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, sound_level=sound_level, offset_x=offset_x,
        )

    def render_singing(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, sound_level: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_singing(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, sound_level=sound_level, offset_x=offset_x,
        )

    def render_eating(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_eating(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, offset_x=offset_x,
        )

    def render_tambourine(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, sound_level: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_tambourine(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, sound_level=sound_level, offset_x=offset_x,
        )

    def render_maracas(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, sound_level: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_maracas(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, sound_level=sound_level, offset_x=offset_x,
        )

    def render_baseball(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_baseball(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, offset_x=offset_x,
        )

    def render_pet_cat(
        self, size: float, pose: Pose, elapsed: float, dpr: float = 1.0, *, remaining: float | None = None, offset_x: float = 0.0,
    ) -> QImage:
        return _load_fallback_props().render_pet_cat(
            self, size, pose, elapsed, dpr=dpr, remaining=remaining, offset_x=offset_x,
        )


__all__ = (
    "PajamaPuppetRig",
    "_CORE_PARTS",
    "_ChainSpring",
    "_LazyPropsMap",
    "_ScalarSpring",
    "_clamp",
    "_fc_tangent",
    "_lerp",
    "_load_fallback_props",
    "_periodic_hermite",
    "_smoothstep",
    "_soft_clamp_coord",
)

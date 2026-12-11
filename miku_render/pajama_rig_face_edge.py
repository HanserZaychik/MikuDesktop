# -*- coding: utf-8 -*-
"""居家睡衣 2D 骨骼面部表情合成与边缘坐姿/探头渲染 Mixin。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import dataclasses
import math
from typing import TYPE_CHECKING, Any, overload

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QTransform

from miku_render.pajama_expressions import (
    aperture_path as _aperture_path,
    draw_emotion_brows as _draw_emotion_brows_fn,
    draw_emotion_eyes as _draw_emotion_eyes_fn,
    draw_morphed_lash as _draw_morphed_lash_fn,
    draw_pinched_brows as _draw_pinched_brows_fn,
    emotion_yield as _emotion_yield_fn,
    paint_chew_mouth as _paint_chew_mouth_fn,
    paint_face as _paint_face_fn,
    paint_mouth as _paint_mouth_fn,
    paint_pout_mouth as _paint_pout_mouth_fn,
    paint_single_eye as _paint_single_eye_fn,
    puffed_head as _puffed_head_fn,
)
from miku_render.pajama_springs import _clamp, _smoothstep
from render_effects import apply_directional_rim_light, capture_contact_shadows, draw_contact_shadow

if TYPE_CHECKING:
    from motion import Pose
    from render_effects import DaylightProfile
    from screen_edge import PeekUnfold


class PajamaRigFaceEdgeMixin:
    """承载单底图连续面部表情合成与零重绘边缘坐姿/侧边探头渲染逻辑。"""

    if TYPE_CHECKING:
        config: dict[str, Any]
        parts: dict[str, QImage]
        brow_skin: QPainterPath
        _eye_cheek_rgb: tuple[tuple[int, int, int], tuple[int, int, int]]
        mouth_skin: QImage
        _rim_buffers: dict[Any, Any]
        last_image: QImage

        def box(self, name: str) -> QRectF: ...
        @staticmethod
        def _around(p: QPainter | QTransform, x: float, y: float, angle: float) -> None: ...
        @staticmethod
        def _body_pivot_y(pose: Pose) -> float: ...
        @staticmethod
        def _look_offset(u: float, v: float, yaw: float) -> float: ...
        def _warp(
            self,
            painter: QPainter,
            image: QImage,
            mapping: Callable[[float, float], tuple[float, float]],
            columns: int = 1,
            rows: int = 18,
        ) -> None: ...
        def _head_transform(
            self,
            pose: Pose,
            *,
            extra_x: float = 0.0,
            extra_y: float = 0.0,
            extra_angle: float = 0.0,
        ) -> QTransform: ...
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
        ) -> None: ...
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
        ) -> None: ...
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
        ) -> None: ...
        def _begin_canvas(self, size: float, dpr: float) -> QImage: ...

    # ==================== 原版 rig.py 级连续单底图面部动画引擎 ====================

    @staticmethod
    def _aperture(
        rect: QRectF,
        closed_line: Sequence[float],
        blink: float,
        open_line: Sequence[float],
    ) -> QPainterPath:
        """不透明眼睑连续遮罩：随 blink (0..1) 逐像素平滑遮蔽瞳孔。"""
        return _aperture_path(rect, closed_line, blink, open_line)

    def _puffed_head(self, p: QPainter, box: QRectF, amount: float) -> None:
        """原版同款 5x6 局部连续鼓腮网格变形 + 暖粉腮红（始终基于 head_open 原底图）。"""
        _puffed_head_fn(self, p, box, amount, warp_fn=self._warp)

    @staticmethod
    def _emotion_yield(pose: Pose, *, irritation: float = 0.0, chew_puff: float = 0.0) -> float:
        """强硬交互或鼓腮咀嚼期间让步 AI 微表情，防止叠加冲突。"""
        return _emotion_yield_fn(pose, irritation=irritation, chew_puff=chew_puff)

    def _draw_emotion_brows(self, p: QPainter, box: QRectF, amount: float) -> None:
        """在 brow_skin 剪裁内绘制睡衣情绪微眉（正值扬眉灵动、负值柔蹙/小委屈），刘海恒在前层。"""
        _draw_emotion_brows_fn(p, box, amount, self.brow_skin)

    def _draw_emotion_eyes(
        self,
        p: QPainter,
        box: QRectF,
        eye_soft: float,
        surprise: float,
        bl: float,
        br: float,
        hl: float,
        hr: float,
    ) -> None:
        """在未闭眼/非满弯月笑眼态叠画柔和下睑微弯与惊觉清亮高光。"""
        _draw_emotion_eyes_fn(p, box, self._eye_cheek_rgb, eye_soft, surprise, bl, br, hl, hr)

    def _draw_pinched_brows(self, p: QPainter, box: QRectF, amount: float) -> None:
        """连续微皱小眉（生气/拳击蓄力认真表情，随 amount 0..1 平滑浮现）。"""
        _draw_pinched_brows_fn(p, box, amount)

    @staticmethod
    def _draw_morphed_lash(
        p: QPainter,
        rect: QRectF,
        line_vals: Sequence[float],
        is_right: bool,
        *,
        opacity: float = 1.0,
        smile_lift: float = 0.0,
    ) -> None:
        """绘制统一水彩渐细实心睫毛弧带：随曲线连续形变。"""
        _draw_morphed_lash_fn(p, rect, line_vals, is_right, opacity=opacity, smile_lift=smile_lift)

    def _paint_single_eye(
        self,
        p: QPainter,
        box: QRectF,
        eye: dict[str, Any],
        blink: float,
        gaze_x: float,
        gaze_y: float,
        look_eyes: float,
        happy_mix: float,
    ) -> None:
        _paint_single_eye_fn(p, box, eye, blink, gaze_x, gaze_y, look_eyes, happy_mix, warp_fn=self._warp)

    def _paint_pout_mouth(self, p: QPainter, rect: QRectF, amount: float) -> None:
        """连续瘪嘴/鼓腮小嘴。"""
        _paint_pout_mouth_fn(p, rect, amount, self.mouth_skin)

    @staticmethod
    def _paint_chew_mouth(p: QPainter, rect: QRectF, amount: float, chew_wave: float) -> None:
        """干饭仓鼠鼓腮咀嚼小嘴。"""
        _paint_chew_mouth_fn(p, rect, amount, chew_wave)

    def _paint_mouth(
        self,
        p: QPainter,
        box: QRectF,
        pose: Pose,
        speaking: bool,
        *,
        irritation: float,
        smile_override: float = 0.0,
        happy_open_override: float = 0.0,
        mouth_open_override: float | None = None,
        chew_puff: float = 0.0,
        chew_wave: float = 0.0,
    ) -> None:
        _paint_mouth_fn(
            self,
            p,
            box,
            pose,
            speaking,
            irritation=irritation,
            smile_override=smile_override,
            happy_open_override=happy_open_override,
            mouth_open_override=mouth_open_override,
            chew_puff=chew_puff,
            chew_wave=chew_wave,
        )

    def _paint_face(
        self,
        p: QPainter,
        box: QRectF,
        pose: Pose,
        speaking: bool,
        *,
        blink_l: float | None = None,
        blink_r: float | None = None,
        happy_mix: float | None = None,
        happy_mix_l: float | None = None,
        happy_mix_r: float | None = None,
        irritation_override: float | None = None,
        smile_override: float = 0.0,
        happy_open_override: float = 0.0,
        mouth_open_override: float | None = None,
        gaze_x_override: float | None = None,
        gaze_y_override: float | None = None,
        look_eyes_override: float | None = None,
        chew_puff: float = 0.0,
        chew_wave: float = 0.0,
    ) -> None:
        """在唯一 head_open 底图上连续合成鼓腮、腮红、左右独立眼睑、瞳孔、眉毛与连续嘴巴。"""
        _paint_face_fn(
            self,
            p,
            box,
            pose,
            speaking,
            blink_l=blink_l,
            blink_r=blink_r,
            happy_mix=happy_mix,
            happy_mix_l=happy_mix_l,
            happy_mix_r=happy_mix_r,
            irritation_override=irritation_override,
            smile_override=smile_override,
            happy_open_override=happy_open_override,
            mouth_open_override=mouth_open_override,
            gaze_x_override=gaze_x_override,
            gaze_y_override=gaze_y_override,
            look_eyes_override=look_eyes_override,
            chew_puff=chew_puff,
            chew_wave=chew_wave,
        )

    def _paint_head(
        self,
        p: QPainter,
        pose: Pose,
        speaking: bool,
        head_matrix: QTransform,
        **face_kwargs: Any,
    ) -> None:
        box = self.box("head_open")
        yaw = float(pose.look_yaw)
        p.save()
        p.setWorldTransform(head_matrix, True)
        if abs(yaw) <= 0.004:
            self._paint_face(p, box, pose, speaking, **face_kwargs)
        else:
            head = self.parts["head_open"]
            artwork = QImage(head.size(), head.format())
            artwork.fill(Qt.GlobalColor.transparent)
            with QPainter(artwork) as layer:
                layer.setRenderHints(
                    QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                )
                self._paint_face(layer, QRectF(artwork.rect()), pose, speaking, **face_kwargs)

            def mapping(u: float, v: float) -> tuple[float, float]:
                return box.x() + (u + self._look_offset(u, v, yaw)) * box.width(), box.y() + v * box.height()

            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            self._warp(p, artwork, mapping, columns=8, rows=6)
        p.restore()

    # ==================== 边缘停靠：零重绘膝铰链坐姿与侧边探头 ====================

    @overload
    @staticmethod
    def _pose_with_updates(pose: Pose, **updates: Any) -> Pose: ...

    @overload
    @staticmethod
    def _pose_with_updates(pose: None, **updates: Any) -> None: ...

    @staticmethod
    def _pose_with_updates(pose: Pose | None, **updates: Any) -> Pose | None:
        if pose is None:
            return None
        if dataclasses.is_dataclass(pose) and not isinstance(pose, type):
            field_names = {f.name for f in dataclasses.fields(pose)}
            valid = {k: v for k, v in updates.items() if k in field_names}
            return dataclasses.replace(pose, **valid) if valid else pose
        return pose

    def _paint_seated_leg(
        self,
        p: QPainter,
        side: str,
        sign: int,
        swing: float,
        mix: float,
        play: float,
    ) -> None:
        """围绕隐藏在衣摆下 18px 的膝铰链 (y=382) 错相轻柔摆腿，双脚永不脱节断层。"""
        name = f"{side}_foot"
        box = self.box(name)
        settle = _smoothstep(0.32, 1.0, mix)
        knee_x = box.center().x() + sign * 3.5 * mix
        knee_y = 382.0
        kick_gain = 1.0 + 0.55 * abs(play)
        angle = (-sign * 2.4 + swing * 8.2 * kick_gain) * settle
        scale_y = 1.0 - 0.14 * mix - 0.055 * max(0.0, swing) * settle
        lift_y = -6.0 * mix - 3.5 * max(0.0, swing) * settle
        p.save()
        p.translate(knee_x, knee_y + lift_y)
        p.rotate(angle)
        p.scale(1.0, scale_y)
        p.translate(-knee_x, -knee_y)
        p.drawImage(box, self.parts[name])
        p.restore()

    def _paint_edge_sit(
        self,
        p: QPainter,
        pose: Pose,
        age: float,
        speaking: bool,
        *,
        play: float = 0.0,
        seat_y: float = 390.0,
        settle_seconds: float = 0.44,
    ) -> None:
        """窗顶 / 任务栏坐姿：臀部衣摆贴合 SEAT_Y=390，双腿膝铰链错相晃脚，保留完整面部/眨眼/口型。"""
        mix = _smoothstep(0.0, settle_seconds, max(0.0, float(age)))
        eff_play = float(play or 0.0)
        if abs(eff_play) > 1e-4:
            pose = self._pose_with_updates(
                pose,
                head_angle=float(pose.head_angle) - 3.6 * eff_play,
                head_x=float(pose.head_x) - 1.5 * eff_play,
                gesture_l=float(pose.gesture_l) - 6.0 * eff_play,
            )
        pendulum = math.sin(age * 3.15 + 0.22 * math.sin(age * 1.15))
        right_swing = math.sin(age * 3.15 + 2.25)
        bob = float(pose.bob) * 0.45 * 512.0 / 300.0
        body_angle = float(pose.body_angle) * 0.65
        head_matrix = self._head_transform(
            pose,
            extra_y=2.2 * mix + 1.1 * abs(eff_play),
            extra_angle=0.8 * mix,
        )

        # 坐沿轻柔接触影（绝不在悬空脚底画站立大影）
        draw_contact_shadow(
            p,
            256.0,
            float(seat_y) + 2.0,
            72.0,
            6.5,
            opacity=0.45 * mix + 0.30 * (1.0 - mix),
            elevation=0.0,
        )

        p.save()
        p.translate(0.0, bob)
        self._paint_seated_leg(p, "left", -1, pendulum, mix, eff_play)
        self._paint_seated_leg(p, "right", 1, right_swing, mix, eff_play)

        self._around(p, 256.0, float(seat_y), body_angle)
        self._paint_hair(
            p,
            "left_hair",
            pose.hair_left,
            pose,
            head_matrix=head_matrix,
            length_scale=1.0 - 0.08 * mix,
            extra_flare=2.2 * mix,
        )
        self._paint_hair(
            p,
            "right_hair",
            pose.hair_right,
            pose,
            head_matrix=head_matrix,
            length_scale=1.0 - 0.08 * mix,
            extra_flare=2.2 * mix,
        )
        self._paint_body(
            p,
            pose,
            armless=False,
            squash_y=1.0 - 0.025 * mix,
            seated_mix=mix,
        )
        self._paint_head(p, pose, speaking, head_matrix)
        p.restore()

    def _paint_edge_peek(
        self,
        p: QPainter,
        pose: Pose,
        kind: str,
        age: float,
        speaking: bool,
        *,
        play: float = 0.0,
        unfolding: PeekUnfold | None = None,
    ) -> QTransform:
        """侧边探头 / 展开缓动：复用 screen_edge 曲线并采用睡衣专属水平缩入 (-248px)。"""
        import screen_edge

        eff_play = float(play or 0.0)
        if unfolding is not None:
            mix, world = unfolding.frame(age)
            eff_play = float(unfolding.play or 0.0)
        else:
            mix = screen_edge._ease(age / screen_edge.PEEK_SECONDS)
            world = screen_edge.peek_transform(kind, age, eff_play, inset=screen_edge.PAJAMA_PEEK_INSET)

        inward = 1.0 if kind == "left" else -1.0
        hand = 12.0 + 4.5 * eff_play
        cur_gx = float(pose.gaze_x)
        cur_yaw = float(pose.look_yaw)
        cur_gr = float(pose.gesture_r)
        cur_gl = float(pose.gesture_l)
        pose = self._pose_with_updates(
            pose,
            gaze_x=cur_gx * (1.0 - 0.64 * mix) + (0.62 - 0.32 * eff_play) * inward * mix,
            look_yaw=cur_yaw * (1.0 - 0.60 * mix) + (0.24 - 0.20 * eff_play) * inward * mix,
            gesture_r=cur_gr * (1.0 - mix) + (hand * mix if inward > 0.0 else 0.0),
            gesture_l=cur_gl * (1.0 - mix) - (hand * mix if inward < 0.0 else 0.0),
        )

        bob = float(pose.bob) * 512.0 / 300.0
        body_angle = float(pose.body_angle)
        pivot_y = self._body_pivot_y(pose)
        head_matrix = self._head_transform(pose)

        p.save()
        p.setWorldTransform(world, True)
        self._paint_foot(p, "left", pose)
        self._paint_foot(p, "right", pose)
        p.translate(0.0, bob)
        self._around(p, 256.0, pivot_y, body_angle)

        for name, hair_angles in (("left_hair", pose.hair_left), ("right_hair", pose.hair_right)):
            box = self.box(name)
            piv = self.config["parts"][name].get("pivot", [0.5, 0.0])
            p.save()
            self._around(p, box.x() + piv[0] * box.width(), box.y() + piv[1] * box.height(), inward * 14.0 * mix)
            self._paint_hair(
                p,
                name,
                hair_angles,
                pose,
                head_matrix=head_matrix,
                clamp_bounds=False,
            )
            p.restore()

        self._paint_body(p, pose, armless=False)
        self._paint_head(p, pose, speaking, head_matrix)
        p.restore()
        return world

    def _edge_face_guard_rect(self, size: float, world: QTransform | None = None) -> QRectF:
        """计算边缘姿态下的脸部保护椭圆（支持侧边探头世界变换投影，确保脸心零微光污染）。"""
        scale = float(size) / 512.0
        base_rig = QRectF(256.0 - 83.0, 188.0 - 74.0, 166.0, 148.0)
        if world is not None:
            mapped = world.mapRect(base_rig)
        else:
            mapped = base_rig
        return QRectF(
            mapped.x() * scale,
            5.0 + mapped.y() * scale,
            mapped.width() * scale,
            mapped.height() * scale,
        )

    def render_edge(
        self,
        size: float,
        pose: Pose,
        dpr: float = 1.0,
        kind: str = "sit",
        age: float = 0.0,
        speaking: bool = False,
        *,
        play: float = 0.0,
        unfolding: PeekUnfold | None = None,
        lighting_profile: DaylightProfile | None = None,
        max_phys_width: int | None = None,
    ) -> QImage:
        """零重绘渲染居家睡衣边缘姿态：窗顶/任务栏膝铰链坐姿 (`sit`) 与侧边探头 (`left`/`right`)。"""
        import screen_edge

        eff_dpr = _clamp(float(dpr), 1.0, 4.0)
        if max_phys_width is not None:
            cap = max(64, int(max_phys_width))
            if float(size) * eff_dpr > cap:
                eff_dpr = max(1.0, min(eff_dpr, cap / max(1.0, float(size))))

        use_lighting = lighting_profile is not None and bool(lighting_profile.enabled)
        scale = float(size) / 512.0
        world_holder: list[QTransform | None] = [None]

        def _render_raw() -> QImage:
            img = self._begin_canvas(size, eff_dpr)
            with QPainter(img) as p:
                p.setRenderHints(
                    QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                )
                p.translate(0.0, 5.0)
                p.scale(scale, scale)
                if kind == "sit" and unfolding is None:
                    self._paint_edge_sit(
                        p,
                        pose,
                        max(0.0, float(age)),
                        speaking,
                        play=play,
                        seat_y=screen_edge.SEAT_Y,
                        settle_seconds=screen_edge.SETTLE_SECONDS,
                    )
                else:
                    side = kind if kind in ("left", "right") else (unfolding.kind if unfolding is not None else "left")
                    world_holder[0] = self._paint_edge_peek(
                        p,
                        pose,
                        side,
                        max(0.0, float(age)),
                        speaking,
                        play=play,
                        unfolding=unfolding,
                    )
            return img

        if not use_lighting:
            image = _render_raw()
            self.last_image = image
            return image

        with capture_contact_shadows() as shadows:
            char_img = _render_raw()
        if char_img.isNull():
            self.last_image = char_img
            return char_img

        lit_char = apply_directional_rim_light(
            char_img,
            lighting_profile,
            face_guard_rect=self._edge_face_guard_rect(size, world_holder[0]),
            work_buffers=self._rim_buffers,
        )
        if not shadows:
            self.last_image = lit_char
            return lit_char

        out = QImage(char_img.size(), QImage.Format.Format_ARGB32_Premultiplied)
        out.setDevicePixelRatio(char_img.devicePixelRatio() or eff_dpr)
        out.fill(Qt.GlobalColor.transparent)
        with QPainter(out) as p:
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            for rec in shadows:
                p.save()
                p.setWorldTransform(rec["transform"])
                draw_contact_shadow(
                    p,
                    rec["cx"],
                    rec["cy"],
                    rec["rx"],
                    rec["ry"],
                    opacity=rec["opacity"],
                    elevation=rec["elevation"],
                    warm_tint=rec["warm_tint"],
                    lighting_profile=lighting_profile,
                    max_bottom_y=505.0,
                )
                p.restore()
            p.resetTransform()
            p.drawImage(QPointF(0.0, 0.0), lit_char)
        self.last_image = out
        return out

    def head_hit(
        self,
        size: float,
        pose: Pose | None,
        x: float,
        y: float,
        *,
        offset_x: float = 0.0,
    ) -> bool:
        """将标准站立逻辑坐标逆变换到 head_open 贴图空间判定头部像素命中（兼容侧边探头/坐姿逆映射）。"""
        scale = max(64.0, float(size)) / 512.0
        body = QTransform()
        body.translate(_clamp(float(offset_x), -1.0, 1.0), 5.0)
        body.scale(scale, scale)
        bob = float(pose.bob) if pose is not None else 0.0
        body_angle = float(pose.body_angle) if pose is not None else 0.0
        body.translate(0.0, bob * 512.0 / 300.0)
        self._around(body, 256.0, self._body_pivot_y(pose) if pose is not None else 430.0, body_angle)
        head_tf = self._head_transform(pose) if pose is not None else QTransform()
        inverse, ok = (head_tf * body).inverted()
        if not ok:
            return False
        point = inverse.map(QPointF(float(x), float(y)))
        box = self.box("head_open")
        head = self.parts["head_open"]
        u = (point.x() - box.x()) / max(1e-6, box.width())
        v = (point.y() - box.y()) / max(1e-6, box.height())
        yaw = float(pose.look_yaw) if pose is not None else 0.0
        if abs(yaw) > 0.002:
            projected = u
            for _ in range(6):
                u = projected - self._look_offset(u, v, yaw)
        px = int(u * head.width())
        py = int(v * head.height())
        return 0 <= px < head.width() and 0 <= py < head.height() and head.pixelColor(px, py).alpha() >= 16


__all__ = ("PajamaRigFaceEdgeMixin",)

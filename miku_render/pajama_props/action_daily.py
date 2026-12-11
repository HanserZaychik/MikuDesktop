# -*- coding: utf-8 -*-
"""睡衣皮肤旧版回退动作绘制：日常治愈类（干饭时间 / 怀抱撸黑猫）。"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

from miku_render.pajama_props.common import (
    _paint_arm_cel,
    _paint_collar_clipped,
    _paint_hearts,
)
from miku_render.pajama_rig import _clamp, _lerp, _periodic_hermite, _smoothstep


def _paint_eating_steam_and_sparkles(p: QPainter, c: float, T: float, happy_glow: float, alpha: float) -> None:
    """在薄荷小黑猫饭碗上方绘制两缕极淡柔白饭香微热气，并在满足眯眼笑段飘出暖萌小星星！"""
    if alpha <= 0.02:
        return
    p.save()
    for idx, (bx, phase_off) in enumerate(((266.0, 0.0), (284.0, 0.48))):
        u = ((c / T) * 2.0 + phase_off) % 1.0
        fade = math.sin(u * math.pi) * 0.48 * alpha
        if fade > 0.03:
            y0 = 286.0 - 16.0 * u
            path = QPainterPath(QPointF(bx, y0))
            w1 = math.sin(u * math.tau + idx) * 4.2
            path.cubicTo(bx + w1, y0 - 8.0, bx - w1, y0 - 16.0, bx + w1 * 0.5, y0 - 24.0)
            p.setOpacity(fade)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 230), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawPath(path)

    if happy_glow > 0.05:
        for off, sx, sy, col in (
            (0.0, 152.0, 172.0, QColor(255, 224, 150)),
            (0.35, 362.0, 166.0, QColor(255, 185, 218)),
        ):
            u = ((c / T) * 2.5 + off) % 1.0
            fade = math.sin(u * math.pi) * happy_glow * alpha * 0.85
            if fade <= 0.04:
                continue
            p.save()
            p.setOpacity(fade)
            p.translate(sx, sy - 18.0 * u)
            sc = 0.7 + 0.35 * math.sin(u * math.pi)
            p.scale(sc, sc)
            star = QPainterPath()
            for k in range(8):
                ang = k * math.pi * 0.25
                r = 8.0 if k % 2 == 0 else 3.2
                pt = QPointF(math.cos(ang) * r, math.sin(ang) * r)
                if k == 0:
                    star.moveTo(pt)
                else:
                    star.lineTo(pt)
            star.closeSubpath()
            p.setPen(QPen(QColor(130, 108, 120, 200), 1.3))
            p.setBrush(col)
            p.drawPath(star)
            p.restore()
    p.restore()


def render_eating(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「干饭时间」：稳托薄荷小黑猫饭碗 + 5 阶夹饭喂嘴 + 仓鼠鼓腮嚼嚼嚼！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_eating_t < 0.0 or t < rig._last_eating_t or (t - rig._last_eating_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_eating_t)
    rig._last_eating_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    eat_cels = rig.eating_arm_cels
    eat_active = blend >= 0.35 and bool(eat_cels)

    T = 5.00
    c = t % T
    chew_wave = math.sin((c / T) * math.tau * 12.0)

    def _eat_chop_phase(x: float) -> float:
        for a, b, va, vb in (
            (0.00, 0.72, 0.0, 0.0),
            (0.72, 1.28, 0.0, 3.0),
            (1.28, 1.48, 3.0, 3.0),
            (1.48, 1.72, 3.0, 4.0),
            (1.72, 1.94, 4.0, 5.0),
            (1.94, 2.78, 5.0, 5.0),
            (2.78, 3.32, 0.0, 3.0),
            (3.32, 3.50, 3.0, 3.0),
            (3.50, 3.72, 3.0, 4.0),
            (3.72, 3.94, 4.0, 5.0),
            (3.94, 5.00, 5.0, 5.0),
        ):
            if a <= x <= b:
                u = _smoothstep(a, b, x)
                return va + (vb - va) * u
        return 0.0

    chop_raw = _eat_chop_phase(c)
    t_chop_norm = 0.0 if chop_raw >= 4.85 else chop_raw

    chew_gate = (
        _periodic_hermite(c, T, (
            (0.00, 0.0), (1.50, 0.0), (1.72, 1.0), (2.56, 1.0), (2.78, 0.0),
            (3.52, 0.0), (3.70, 0.85), (4.06, 0.85), (4.24, 0.0), (5.00, 0.0),
        ))
        * (1.0 if eat_active else 0.0)
    )
    t_chew_puff = chew_gate * (0.76 + 0.24 * (0.5 + 0.5 * chew_wave))

    t_mouth = _periodic_hermite(c, T, (
        (0.00, 0.24), (0.68, 0.28), (1.06, 0.88), (1.44, 0.92), (1.60, 0.0),
        (2.80, 0.0), (3.12, 0.86), (3.46, 0.90), (3.62, 0.0), (4.85, 0.0), (5.00, 0.24),
    )) * (1.0 if eat_active else 0.0)

    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (4.08, 0.0), (4.30, 1.0), (4.84, 1.0), (4.98, 0.0), (5.00, 0.0),
    )) * (1.0 if eat_active else 0.0)
    t_smile = _clamp(t_happy_e * 0.95, 0.0, 1.0)

    t_gaze_y = (0.28 * (1.0 - chew_gate) * (1.0 - t_happy_e) - 0.10 * t_mouth) * (1.0 if eat_active else 0.0)

    happy_sway = math.sin((c / T) * math.tau * 4.0)
    chew_nod = math.sin((c / T) * math.tau * 6.0)
    t_body_ang = (2.4 * chew_gate * chew_nod + 3.2 * t_happy_e * happy_sway + 1.0 * math.sin((c / T) * math.tau * 2.0))
    t_bob = 1.2 + 2.4 * abs(chew_wave) * chew_gate + 2.6 * abs(happy_sway) * t_happy_e
    t_knee = 1.0 - (0.014 + 0.020 * abs(chew_wave) * chew_gate + 0.022 * abs(happy_sway) * t_happy_e)
    t_hx = t_body_ang * 0.50
    t_hy = 0.5 + 1.4 * abs(chew_wave) * chew_gate - 1.2 * t_mouth
    t_ha = (3.8 * chew_gate * chew_nod + 4.4 * t_happy_e * happy_sway - 2.2 * t_mouth)
    t_bowl_ang = 2.5 * t_mouth + 2.2 * t_happy_e * happy_sway

    targets = {
        "chop_step": t_chop_norm,
        "bowl_ang": t_bowl_ang * blend,
        "body_angle": t_body_ang * blend,
        "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "head_x": t_hx * blend,
        "head_y": t_hy * blend,
        "head_ang": t_ha * blend,
        "gaze_y": t_gaze_y,
        "mouth": t_mouth,
        "chew_puff": t_chew_puff,
        "happy_eyes": t_happy_e,
        "smile": t_smile,
    }

    sp = rig._eat_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    if t_chop_norm == 0.0 and sp["chop_step"].x > 3.75:
        sp["chop_step"].reset(0.0)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    groove_vel = _clamp(-sp["body_angle"].v * 0.14 - cur["body_angle"] * 0.52, -5.5, 5.5)
    wave_h = math.sin((c / T) * math.tau * 2.0 - 0.5) * 1.2 * blend
    tgt_l = (groove_vel * 0.34 + wave_h, groove_vel * 0.44 + wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62)
    tgt_r = (groove_vel * 0.34 - wave_h, groove_vel * 0.44 - wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62)
    hair_l = rig._hair_spring_l.step(tgt_l, dt)
    hair_r = rig._hair_spring_r.step(tgt_r, dt)

    blink_cycle = (c + 0.4) % 2.75
    if blink_cycle < 0.08:
        auto_blink = _smoothstep(0.0, 0.08, blink_cycle)
    elif blink_cycle < 0.12:
        auto_blink = 1.0
    elif blink_cycle < 0.22:
        auto_blink = 1.0 - _smoothstep(0.12, 0.22, blink_cycle)
    else:
        auto_blink = 0.0

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 438.0

    pre_q = _smoothstep(0.0, 0.35, blend)
    knee_sq = cur["knee_squash"]
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.26
    eff_body_sq_y = base_sq_y if eat_active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.55
    head_matrix = rig._head_transform(
        pose,
        extra_x=cur["head_x"],
        extra_y=torso_drop + cur["head_y"],
        extra_angle=cur["head_ang"],
    )

    sh_y = 266.0 + torso_drop * 0.74
    l_shoulder = (213.0, sh_y + 1.0)
    r_shoulder = (292.0, sh_y + 3.0)

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(p, "left", pose, extra_x=-2.2 * blend, scale_y=knee_sq)
        rig._paint_foot(p, "right", pose, extra_x=2.2 * blend, scale_y=knee_sq)

        p.save()
        p.translate(0.0, cur["bob_y"])
        rig._around(p, 256.0, pivot_y, cur["body_angle"])

        rig._paint_hair(p, "left_hair", hair_l, pose, head_matrix=head_matrix)
        rig._paint_hair(p, "right_hair", hair_r, pose, head_matrix=head_matrix)

        if not eat_active:
            rig._paint_body(p, pose, armless=False, squash_x=sq_x + 0.025 * pre_q, squash_y=eff_body_sq_y)
        else:
            pop_sc = 0.95 + 0.05 * _smoothstep(0.35, 0.62, blend)
            rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y)
            _paint_arm_cel(p, eat_cels["bowl"], r_shoulder, cur["bowl_ang"], scale=pop_sc)
            _paint_collar_clipped(rig, p, pose, squash_x=sq_x, squash_y=eff_body_sq_y, left_max_x=222.0, right_min_x=282.0)

        happy_e = _clamp(cur["happy_eyes"], 0.0, 1.0)
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=auto_blink * (1.0 - happy_e),
            blink_r=auto_blink * (1.0 - happy_e),
            happy_mix=happy_e,
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            mouth_open_override=_clamp(cur["mouth"], 0.0, 1.0),
            gaze_y_override=_clamp(cur["gaze_y"], -0.5, 0.5),
            chew_puff=_clamp(cur["chew_puff"], 0.0, 1.0),
            chew_wave=chew_wave,
        )

        if eat_active:
            pop_sc = 0.95 + 0.05 * _smoothstep(0.35, 0.62, blend)
            cs = _clamp(cur["chop_step"], 0.0, 4.0)
            c_idx = min(4, int(cs + 0.5))
            c_local = _clamp(cs - c_idx, -0.5, 0.5)
            c_cel = eat_cels["chops"][c_idx]
            poke = math.sin((c / T) * math.tau * 8.0) * 3.5 if (c_idx == 0 and c < 0.72) else 0.0
            c_ang = -c_local * 6.0 + poke
            c_dx = 3.5 if c_idx == 3 else (1.0 if c_idx == 2 else 0.0)
            c_dy = 1.5 if c_idx == 3 else (0.0 if c_idx == 2 else 0.5)
            _paint_arm_cel(p, c_cel, (l_shoulder[0] + c_dx, l_shoulder[1] + c_dy), c_ang, scale=pop_sc)
            _paint_collar_clipped(rig, p, pose, squash_x=sq_x, squash_y=eff_body_sq_y, left_max_x=226.0, right_min_x=400.0)

        p.restore()

        if eat_active:
            _paint_eating_steam_and_sparkles(p, c, T, happy_e, _smoothstep(0.35, 0.58, blend))

    rig.last_image = image
    return image


def render_pet_cat(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「怀抱撸黑猫」：稳抱毛绒小黑猫 + 温柔顺毛撸头 + 猫咪呼噜眯眼冒爱心！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_cat_t < 0.0 or t < rig._last_cat_t or (t - rig._last_cat_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_cat_t)
    rig._last_cat_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    cat_cels = rig.pet_cat_cels
    active = blend >= 0.35 and bool(cat_cels)

    T = 5.00
    c = t % T
    t_pstep = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.62, 0.0), (0.98, 1.0), (1.38, 2.0), (1.76, 1.0),
        (2.16, 2.0), (2.56, 1.0), (3.08, 3.0), (4.26, 3.0), (4.88, 0.0), (5.00, 0.0),
    ))
    t_cat_happy = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.10, 0.0), (1.42, 1.0), (4.35, 1.0), (4.78, 0.0), (5.00, 0.0),
    )) * (1.0 if active else 0.0)
    cuddle_w = _smoothstep(2.4, 3.0, t_pstep)

    soft_sway = math.sin((c / T) * math.tau * 2.0)
    t_body_ang = (2.2 + 1.4 * cuddle_w) * soft_sway
    t_bob = 1.2 + 2.0 * abs(soft_sway)
    t_knee = 1.0 - (0.012 + 0.016 * abs(soft_sway))
    t_hx = t_body_ang * 0.55
    t_hy = 0.6 + 1.0 * cuddle_w
    t_ha = (3.4 + 2.0 * cuddle_w) * math.sin((c / T) * math.tau * 2.0 - 0.3)
    t_gaze_y = 0.28 * (1.0 - cuddle_w) * (1.0 if active else 0.0)
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.78, 0.0), (3.10, 1.0), (4.35, 1.0), (4.70, 0.0), (5.00, 0.0),
    )) * (1.0 if active else 0.0)
    t_smile = _clamp(0.88 * (1.0 if active else 0.0), 0.0, 1.0)

    targets = {
        "pet_step": t_pstep, "cat_happy": t_cat_happy,
        "body_angle": t_body_ang * blend, "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "head_x": t_hx * blend, "head_y": t_hy * blend, "head_ang": t_ha * blend,
        "gaze_y": t_gaze_y, "happy_eyes": t_happy_e, "smile": t_smile,
    }
    sp = rig._cat_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    groove_vel = _clamp(-sp["body_angle"].v * 0.12 - cur["body_angle"] * 0.48, -5.2, 5.2)
    wave_h = math.sin((c / T) * math.tau * 2.0 - 0.6) * 1.1 * blend
    hair_l = rig._hair_spring_l.step((groove_vel * 0.34 + wave_h, groove_vel * 0.44 + wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62), dt)
    hair_r = rig._hair_spring_r.step((groove_vel * 0.34 - wave_h, groove_vel * 0.44 - wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62), dt)

    blink_cycle = (c + 0.5) % 2.85
    if blink_cycle < 0.08:
        auto_blink = _smoothstep(0.0, 0.08, blink_cycle)
    elif blink_cycle < 0.12:
        auto_blink = 1.0
    elif blink_cycle < 0.22:
        auto_blink = 1.0 - _smoothstep(0.12, 0.22, blink_cycle)
    else:
        auto_blink = 0.0

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 438.0
    pre_q = _smoothstep(0.0, 0.35, blend)
    knee_sq = cur["knee_squash"]
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.26
    eff_body_sq_y = base_sq_y if active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.55
    head_matrix = rig._head_transform(pose, extra_x=cur["head_x"], extra_y=torso_drop + cur["head_y"], extra_angle=cur["head_ang"])

    sh_y = 266.0 + torso_drop * 0.74
    l_shoulder = (212.0, sh_y + 2.0)
    r_shoulder = (295.0, sh_y + 3.0)

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(p, "left", pose, extra_x=-2.0 * blend, scale_y=knee_sq)
        rig._paint_foot(p, "right", pose, extra_x=2.0 * blend, scale_y=knee_sq)

        p.save()
        p.translate(0.0, cur["bob_y"])
        rig._around(p, 256.0, pivot_y, cur["body_angle"])
        rig._paint_hair(p, "left_hair", hair_l, pose, head_matrix=head_matrix)
        rig._paint_hair(p, "right_hair", hair_r, pose, head_matrix=head_matrix)

        if not active:
            rig._paint_body(p, pose, armless=False, squash_x=sq_x + 0.025 * pre_q, squash_y=eff_body_sq_y)
        else:
            pop_sc = 0.95 + 0.05 * _smoothstep(0.35, 0.62, blend)
            rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y)

            purr_ang = math.sin((c / T) * math.tau * 8.0) * 1.4 * cur["cat_happy"]
            cat_cel = cat_cels["hug_happy"] if cur["cat_happy"] >= 0.5 else cat_cels["hug_open"]
            _paint_arm_cel(p, cat_cel, r_shoulder, purr_ang, scale=pop_sc)

            ps = _clamp(cur["pet_step"], 0.0, 3.0)
            p_idx = min(3, int(ps + 0.5))
            p_local = _clamp(ps - p_idx, -0.5, 0.5)
            pet_cel = cat_cels["pets"][p_idx]
            stroke_wave = math.sin((c / T) * math.tau * 4.0) if p_idx in (1, 2) else 0.0
            stroke_dx = 1.2 * stroke_wave
            stroke_ang = 4.2 * stroke_wave - p_local * 4.0
            p_dy = -1.5 if p_idx == 0 else (1.0 if p_idx == 3 else 0.0)
            _paint_arm_cel(p, pet_cel, (l_shoulder[0] + stroke_dx, l_shoulder[1] + p_dy), stroke_ang, scale=pop_sc)

            _paint_collar_clipped(rig, p, pose, squash_x=sq_x, squash_y=eff_body_sq_y, left_max_x=222.0, right_min_x=284.0)

        happy_e = _clamp(cur["happy_eyes"], 0.0, 1.0)
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=auto_blink * (1.0 - happy_e),
            blink_r=auto_blink * (1.0 - happy_e),
            happy_mix=happy_e,
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            gaze_y_override=_clamp(cur["gaze_y"], -0.4, 0.4),
        )
        p.restore()

        if active:
            _paint_hearts(p, c, T, _clamp(cur["cat_happy"], 0.0, 1.0), _smoothstep(0.35, 0.58, blend))

    rig.last_image = image
    return image

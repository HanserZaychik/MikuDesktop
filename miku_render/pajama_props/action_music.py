# -*- coding: utf-8 -*-
"""睡衣皮肤旧版回退动作绘制：音乐与节奏类（打 DJ / 拿麦唱歌 / 摇铃鼓 / 摇双沙锤）。"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from miku_render.pajama_props.common import (
    DJ_DECK_RECT,
    _paint_arm_cel,
    _paint_collar_clipped,
    load_fallback_props_config,
)
from miku_render.pajama_rig import _clamp, _lerp, _periodic_hermite, _smoothstep


def _paint_dj_deck(
    rig,
    p: QPainter,
    *,
    alpha: float,
    l_spin: float,
    r_spin: float,
    beat_drop: float,
    phase_t: float,
    amp: float,
) -> None:
    """在绝对静止世界坐标系中绘制固定高度 DJ 控制器台（0.00px 高度漂移）+ 动感黑胶转盘与水彩均衡器音浪。"""
    deck = rig.props.get("dj_deck")
    if deck is None or deck.isNull() or alpha <= 0.005:
        return
    rect = DJ_DECK_RECT
    p.save()
    if alpha < 0.999:
        p.setOpacity(p.opacity() * _clamp(alpha, 0.0, 1.0))

    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(135, 118, 165, 42))
    p.drawRoundedRect(QRectF(rect.x() + 8.0, rect.bottom() - 4.0, rect.width() - 16.0, 8.0), 4.0, 4.0)
    p.restore()

    p.drawImage(rect, deck)

    platters = (
        (rect.x() + rect.width() * 0.238, rect.y() + rect.height() * 0.295, l_spin),
        (rect.x() + rect.width() * 0.735, rect.y() + rect.height() * 0.295, r_spin),
    )
    for cx, cy, spin_deg in platters:
        p.save()
        p.translate(cx, cy)
        p.scale(1.0, 0.31)
        arc_outer = QRectF(-34.0, -34.0, 68.0, 68.0)
        arc_inner = QRectF(-22.0, -22.0, 44.0, 44.0)
        base16 = int((spin_deg % 360.0) * 16.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 85))
        p.drawPie(arc_outer, base16, 42 * 16)
        p.setBrush(QColor(168, 245, 238, 75))
        p.drawPie(arc_outer, base16 + 180 * 16, 36 * 16)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 210), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_outer, base16 + 6 * 16, 52 * 16)
        p.setPen(QPen(QColor(150, 242, 234, 185), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_inner, base16 + 186 * 16, 58 * 16)
        p.restore()

    eq_colors = (
        QColor(210, 155, 245, 195),
        QColor(132, 232, 222, 205),
        QColor(248, 165, 215, 205),
        QColor(132, 232, 222, 205),
        QColor(198, 162, 248, 195),
    )
    p.setPen(Qt.PenStyle.NoPen)
    for i, col in enumerate(eq_colors):
        u = 0.402 + i * 0.043
        wave = 0.5 + 0.5 * math.sin(phase_t * math.tau * 2.0 + i * 1.15)
        level = _clamp((0.25 + 0.55 * beat_drop + 0.35 * wave) * amp, 0.20, 1.0)
        bar_h = 4.0 + 14.0 * level
        bx = rect.x() + rect.width() * u - 3.2
        by = rect.y() + rect.height() * 0.58 - bar_h
        p.setBrush(col)
        p.drawRoundedRect(QRectF(bx, by, 6.4, bar_h), 2.5, 2.5)
        p.setBrush(QColor(255, 255, 255, round(170 * level)))
        p.drawRoundedRect(QRectF(bx + 1.0, by + 1.0, 4.4, 2.5), 1.2, 1.2)

    p.restore()


def _paint_dj_live_notes(p: QPainter, c: float, T: float, intensity: float, alpha: float) -> None:
    """在高潮指天与重拍时刻轻盈飘出 3 枚柔美水彩电音小音符/星芒。"""
    if alpha <= 0.02 or intensity <= 0.02:
        return
    specs = load_fallback_props_config()["particles"]["dj_live_notes"]
    p.save()
    for item in specs:
        off = float(item["off"])
        x0 = float(item["x0"])
        y0 = float(item["y0"])
        dx = float(item["dx"])
        rise = float(item["rise"])
        col = QColor(*item["rgb"])
        is_star = bool(item["is_star"])
        u = ((c / T) * 2.0 + off) % 1.0
        fade = math.sin(u * math.pi) ** 0.75 * intensity * alpha
        if fade <= 0.04:
            continue
        nx = x0 + dx * u + math.sin(u * math.tau) * 5.0
        ny = y0 - rise * u
        sc = 0.72 + 0.34 * math.sin(u * math.pi)
        p.save()
        p.setOpacity(p.opacity() * _clamp(fade * 0.85, 0.0, 0.88))
        p.translate(nx, ny)
        p.rotate(math.sin(u * math.tau) * 14.0)
        p.scale(sc, sc)
        outline = QColor(112, 94, 118, 220)
        if is_star:
            path = QPainterPath()
            for k in range(8):
                ang = k * math.pi * 0.25
                r = 9.5 if k % 2 == 0 else 3.8
                pt = QPointF(math.cos(ang) * r, math.sin(ang) * r)
                if k == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            path.closeSubpath()
            p.setPen(QPen(outline, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(col)
            p.drawPath(path)
        else:
            p.setPen(QPen(outline, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(col)
            p.drawEllipse(QPointF(-2.5, 4.5), 5.2, 3.9)
            stem = QPainterPath(QPointF(2.0, 3.8))
            stem.lineTo(2.0, -9.0)
            stem.quadTo(9.0, -6.5, 8.2, -0.5)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(outline, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(stem)
            p.setPen(QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(stem)
        p.restore()
    p.restore()


def _paint_dj_scratch_ik(
    rig,
    p: QPainter,
    cel: dict,
    shoulder_world: tuple[float, float],
    hand_world: tuple[float, float],
    *,
    scale: float = 1.0,
) -> None:
    """正交基体积守恒 IK 贴盘搓碟：肩帽钉在摇摆领下、小手稳贴静止银唱盘椭圆搓转。"""
    w, h = cel["w"] * scale, cel["h"] * scale
    sx0, sy0 = cel["su"] * w, cel["sv"] * h
    hx0, hy0 = cel["hu"] * w, cel["hv"] * h
    v0x, v0y = hx0 - sx0, hy0 - sy0
    l0 = max(1.0, math.hypot(v0x, v0y))
    e0tx, e0ty = v0x / l0, v0y / l0
    e0nx, e0ny = -e0ty, e0tx

    v1x, v1y = hand_world[0] - shoulder_world[0], hand_world[1] - shoulder_world[1]
    l1 = max(1.0, math.hypot(v1x, v1y))
    e1tx, e1ty = v1x / l1, v1y / l1
    e1nx, e1ny = -e1ty, e1tx

    axial = _clamp(l1 / l0, 0.90, 1.08)
    normal = 1.0 / math.sqrt(axial)

    def mapping(u: float, v: float):
        px = u * w - sx0
        py = v * h - sy0
        t_proj = px * e0tx + py * e0ty
        n_proj = px * e0nx + py * e0ny
        t_new = t_proj * axial
        n_new = n_proj * normal
        return (
            shoulder_world[0] + t_new * e1tx + n_new * e1nx,
            shoulder_world[1] + t_new * e1ty + n_new * e1ny,
        )

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    rig._warp(p, cel["img"], mapping, columns=4, rows=4)
    p.restore()


def render_dj(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    sound_level: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「打 DJ 搓盘」：固定高度零漂移台面 + 6 阶胖袖无缝衔接 + IK 贴盘搓碟！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_dj_t < 0.0 or t < rig._last_dj_t or (t - rig._last_dj_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_dj_t)
    rig._last_dj_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    dj_cels = rig.dj_arm_cels
    dj_active = blend >= 0.38 and bool(dj_cels)

    T = 4.00
    c = t % T
    amp = 0.92 if sound_level is None else _clamp(0.65 + 0.60 * float(sound_level), 0.65, 1.25)

    beat_idx = int(c / 0.50) % 8
    beat_u = (c % 0.50) / 0.50
    if beat_u < 0.24:
        beat_drop = _smoothstep(0.0, 0.24, beat_u)
    else:
        beat_drop = (1.0 - _smoothstep(0.24, 0.88, beat_u)) ** 1.35
    half_ang = (c / T) * math.tau * 4.0
    sway = math.sin(half_ang)
    head_sway = math.sin(half_ang - 0.34)

    t_rstep = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.02, 0.0), (1.52, 3.0), (2.20, 3.0),
        (2.56, 5.0), (3.40, 5.0), (3.94, 0.0), (4.00, 0.0),
    )) * (1.0 if dj_active else 0.0)

    scr_ang = (c / T) * math.tau * 8.0
    l_scr_wave = math.sin(scr_ang) + 0.38 * math.sin(scr_ang * 2.0 - 0.55)
    r_scr_wave = math.sin(scr_ang + math.pi * 0.72) + 0.38 * math.sin(scr_ang * 2.0 + 0.9)
    t_l_sx = _clamp(l_scr_wave, -1.2, 1.2) * 10.5 * amp
    t_l_sy = math.cos(scr_ang) * 3.8 * amp
    t_r_sx = _clamp(r_scr_wave, -1.2, 1.2) * 10.5 * amp
    t_r_sy = math.cos(scr_ang + math.pi * 0.72) * 3.8 * amp

    cheer_w = _smoothstep(3.5, 5.0, t_rstep)
    t_body_ang = (4.6 + 1.6 * cheer_w) * sway * amp
    t_bob = (1.5 + 5.8 * beat_drop + 1.2 * cheer_w * beat_drop) * amp
    t_knee = 1.0 - (0.018 + 0.048 * beat_drop) * amp
    t_tap_l = beat_drop * (1.0 if beat_idx % 2 == 1 else 0.0) * amp
    t_tap_r = beat_drop * (1.0 if beat_idx % 2 == 0 else 0.0) * amp

    t_hx = t_body_ang * 0.55 + head_sway * 1.8 * amp
    t_hy = 0.4 + 1.6 * beat_drop * amp
    t_ha = (5.4 + 2.2 * cheer_w) * head_sway * amp

    t_wink_r = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.36, 0.0), (1.56, 1.0), (2.18, 1.0), (2.36, 0.0), (4.00, 0.0),
    )) * (1.0 if dj_active else 0.0)
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.36, 0.0), (2.56, 1.0), (3.44, 1.0), (3.66, 0.0), (4.00, 0.0),
    )) * (1.0 if dj_active else 0.0)
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.52, 0.0), (0.68, 0.55), (0.94, 0.0),
        (2.38, 0.0), (2.58, 0.96), (3.42, 0.96), (3.64, 0.0), (4.00, 0.0),
    )) * (1.0 if dj_active else 0.0)
    t_smile = _clamp(0.88 * (1.0 - t_happy_o) * (1.0 if dj_active else 0.0), 0.0, 1.0)

    targets = {
        "r_step": t_rstep,
        "l_scr_x": t_l_sx * blend,
        "l_scr_y": t_l_sy * blend,
        "r_scr_x": t_r_sx * blend,
        "r_scr_y": t_r_sy * blend,
        "body_angle": t_body_ang * blend,
        "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "foot_tap_l": t_tap_l * blend,
        "foot_tap_r": t_tap_r * blend,
        "head_x": t_hx * blend,
        "head_y": t_hy * blend,
        "head_ang": t_ha * blend,
        "wink_r": t_wink_r,
        "happy_eyes": t_happy_e,
        "smile": t_smile,
        "happy_open": t_happy_o,
    }

    sp = rig._dj_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    groove_vel = _clamp(-sp["body_angle"].v * 0.14 - sp["head_ang"].v * 0.08 - cur["body_angle"] * 0.55, -6.2, 6.2)
    bounce_flare = (0.5 + 0.9 * beat_drop) * blend * amp
    wave_h = math.sin(half_ang - 0.65) * 1.5 * blend * amp
    tgt_l = (
        groove_vel * 0.34 + wave_h - bounce_flare * 0.25,
        groove_vel * 0.44 + wave_h * 0.85 - bounce_flare * 0.35,
        groove_vel * 0.54 - wave_h * 0.25 - bounce_flare * 0.45,
        groove_vel * 0.62 - bounce_flare * 0.50,
    )
    tgt_r = (
        groove_vel * 0.34 - wave_h + bounce_flare * 0.25,
        groove_vel * 0.44 - wave_h * 0.85 + bounce_flare * 0.35,
        groove_vel * 0.54 + wave_h * 0.25 + bounce_flare * 0.45,
        groove_vel * 0.62 + bounce_flare * 0.50,
    )
    hair_l = rig._hair_spring_l.step(tgt_l, dt)
    hair_r = rig._hair_spring_r.step(tgt_r, dt)

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 438.0

    pre_q = _smoothstep(0.0, 0.38, blend)
    knee_sq = cur["knee_squash"]
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.26
    eff_body_sq_y = base_sq_y if dj_active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.60
    head_matrix = rig._head_transform(
        pose,
        extra_x=cur["head_x"],
        extra_y=torso_drop + cur["head_y"],
        extra_angle=cur["head_ang"],
    )

    body_xf = QTransform()
    body_xf.translate(0.0, cur["bob_y"])
    body_xf.translate(256.0, pivot_y)
    body_xf.rotate(cur["body_angle"])
    body_xf.translate(-256.0, -pivot_y)

    sh_y = 266.0 + torso_drop * 0.74
    l_sh_local = (226.0, sh_y)
    r_sh_local = (286.0, sh_y)
    l_sh_world = body_xf.map(QPointF(*l_sh_local))
    r_sh_world = body_xf.map(QPointF(*r_sh_local))

    deck_r = DJ_DECK_RECT
    l_platter = (deck_r.x() + deck_r.width() * 0.238, deck_r.y() + deck_r.height() * 0.295)
    r_platter = (deck_r.x() + deck_r.width() * 0.735, deck_r.y() + deck_r.height() * 0.295)

    rs = _clamp(cur["r_step"], 0.0, 5.0)
    l_spin = t * 185.0 + cur["l_scr_x"] * 5.2
    r_spin = t * 185.0 + cur["r_scr_x"] * 5.2 * (1.0 - _smoothstep(0.0, 0.8, rs))
    deck_alpha = _smoothstep(0.38, 0.56, blend) if dj_active else 0.0

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(
            p, "left", pose,
            extra_x=-4.5 * blend - cur["foot_tap_l"] * 1.5,
            extra_y=-cur["foot_tap_l"] * 4.2,
            extra_angle=2.5 * blend + cur["foot_tap_l"] * 10.5,
            scale_y=knee_sq,
        )
        rig._paint_foot(
            p, "right", pose,
            extra_x=4.5 * blend + cur["foot_tap_r"] * 1.5,
            extra_y=-cur["foot_tap_r"] * 4.2,
            extra_angle=-2.5 * blend - cur["foot_tap_r"] * 10.5,
            scale_y=knee_sq,
        )

        p.save()
        p.setWorldTransform(body_xf, True)
        rig._paint_hair(p, "left_hair", hair_l, pose, head_matrix=head_matrix)
        rig._paint_hair(p, "right_hair", hair_r, pose, head_matrix=head_matrix)
        if not dj_active:
            rig._paint_body(p, pose, armless=False, squash_x=sq_x + 0.025 * pre_q, squash_y=eff_body_sq_y)
        else:
            rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y)
        p.restore()

        if dj_active:
            _paint_dj_deck(
                rig, p,
                alpha=deck_alpha,
                l_spin=l_spin,
                r_spin=r_spin,
                beat_drop=beat_drop,
                phase_t=c / T,
                amp=amp,
            )

        if dj_active:
            pop_sc = 0.94 + 0.06 * _smoothstep(0.38, 0.62, blend)
            l_hand_target = (l_platter[0] + cur["l_scr_x"], l_platter[1] - 3.0 + cur["l_scr_y"])
            _paint_dj_scratch_ik(
                rig, p, dj_cels["left"],
                (l_sh_world.x(), l_sh_world.y()),
                l_hand_target,
                scale=pop_sc,
            )
            if rs < 0.35:
                r_hand_target = (r_platter[0] + cur["r_scr_x"], r_platter[1] - 3.0 + cur["r_scr_y"])
                _paint_dj_scratch_ik(
                    rig, p, dj_cels["right"][0],
                    (r_sh_world.x(), r_sh_world.y()),
                    r_hand_target,
                    scale=pop_sc,
                )

        p.save()
        p.setWorldTransform(body_xf, True)

        if dj_active and rs >= 0.35:
            pop_sc = 0.94 + 0.06 * _smoothstep(0.38, 0.62, blend)
            idx = min(5, int(rs + 0.5))
            local = _clamp(rs - idx, -0.5, 0.5)
            cel = dj_cels["right"][idx]
            micro_ang = -local * 7.5
            if idx == 3:
                micro_ang += (beat_drop - 0.35) * 6.5 * amp
            elif idx == 5:
                micro_ang += -(beat_drop - 0.35) * 8.5 * amp
            sh_dx = -8.0 if idx >= 4 else (-3.0 if idx == 3 else 0.0)
            sh_dy = 6.0 if idx >= 4 else (2.0 if idx == 3 else 0.0)
            arm_sc = pop_sc * (1.03 if idx >= 4 else 1.0)
            _paint_arm_cel(
                p, cel, (r_sh_local[0] + sh_dx, r_sh_local[1] + sh_dy),
                micro_ang, shift_y=-beat_drop * 1.8 if idx == 5 else 0.0, scale=arm_sc,
            )

        if dj_active:
            collar = rig.body_collar
            if not collar.isNull():
                rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y, override_img=collar)

        happy_base = _clamp(cur["happy_eyes"], 0.0, 1.0)
        happy_r = max(happy_base, _clamp(cur["wink_r"], 0.0, 1.0))
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=0.0,
            blink_r=0.0,
            happy_mix_l=happy_base,
            happy_mix_r=happy_r,
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
            mouth_open_override=0.0,
        )

        glasses = rig.props.get("dj_glasses")
        if dj_active and glasses is not None and not glasses.isNull():
            g_alpha = _smoothstep(0.38, 0.56, blend)
            gw = 144.0
            gh = gw * (glasses.height() / max(1, glasses.width()))
            g_drop = -7.0 * (1.0 - g_alpha)
            p.save()
            p.setWorldTransform(head_matrix, True)
            p.setOpacity(p.opacity() * g_alpha)
            p.drawImage(QRectF(256.0 - gw * 0.5, 184.5 - gh * 0.5 + g_drop, gw, gh), glasses)
            p.restore()

        p.restore()

        if dj_active:
            note_power = _clamp(0.45 + 0.55 * cheer_w, 0.0, 1.0)
            _paint_dj_live_notes(p, c, T, note_power, deck_alpha)

    rig.last_image = image
    return image


def render_singing(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    sound_level: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「拿麦唱歌」：一体持麦左臂 + 5 阶胖袖挥手/捧麦 + 真声乐口型！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_singing_t < 0.0 or t < rig._last_singing_t or (t - rig._last_singing_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_singing_t)
    rig._last_singing_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    sing_cels = rig.singing_arm_cels
    sing_active = blend >= 0.35 and bool(sing_cels)

    T = 4.80
    c = t % T
    amp = 0.90 if sound_level is None else _clamp(0.55 + 0.65 * float(sound_level), 0.55, 1.25)

    beat_idx = int(c / 0.60) % 8
    beat_u = (c % 0.60) / 0.60
    beat_drop = _smoothstep(0.0, 0.26, beat_u) if beat_u < 0.26 else (1.0 - _smoothstep(0.26, 0.90, beat_u)) ** 1.3
    sway_ang = (c / T) * math.tau * 3.0
    sway = math.sin(sway_ang)
    head_sway = math.sin(sway_ang - 0.36)

    t_rstep = _periodic_hermite(c, T, (
        (0.00, 1.0), (0.95, 1.0), (1.38, 4.0), (2.05, 4.0),
        (2.50, 0.0), (3.30, 0.0), (3.72, 4.0), (4.42, 4.0), (4.76, 1.0), (4.80, 1.0),
    ))
    climax_w = _smoothstep(3.40, 3.85, c) * (1.0 - _smoothstep(4.40, 4.75, c))
    tender_w = _smoothstep(2.25, 2.60, c) * (1.0 - _smoothstep(3.20, 3.48, c))

    t_mic_ang = (-5.5 * tender_w + 3.2 * sway + 2.6 * beat_drop * climax_w) * amp
    t_body_ang = (3.2 + 1.6 * climax_w + 0.9 * tender_w) * sway * amp
    t_bob = (1.2 + 3.8 * beat_drop * (1.0 - 0.45 * tender_w)) * amp
    t_knee = 1.0 - (0.015 + 0.032 * beat_drop * (1.0 - 0.45 * tender_w)) * amp
    t_tap_l = beat_drop * (1.0 if beat_idx % 2 == 1 else 0.0) * (1.0 - 0.7 * tender_w) * amp
    t_tap_r = beat_drop * (1.0 if beat_idx % 2 == 0 else 0.0) * (1.0 - 0.7 * tender_w) * amp
    t_hx = t_body_ang * 0.55 + head_sway * 1.4 * amp
    t_hy = 0.4 + 1.2 * beat_drop * amp
    t_ha = (4.2 + 1.8 * climax_w + 1.2 * tender_w) * head_sway * amp

    t_close_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.22, 0.0), (2.52, 1.0), (3.22, 1.0), (3.48, 0.0), (4.80, 0.0),
    )) * (1.0 if sing_active else 0.0)
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (3.42, 0.0), (3.68, 1.0), (4.48, 1.0), (4.74, 0.0), (4.80, 0.0),
    )) * (1.0 if sing_active else 0.0)
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.15, 0.0), (1.38, 0.85), (1.98, 0.85), (2.22, 0.0),
        (3.48, 0.0), (3.70, 0.96), (4.45, 0.96), (4.70, 0.0), (4.80, 0.0),
    )) * (1.0 if sing_active else 0.0)
    syllable = (0.5 + 0.5 * math.sin((c / T) * math.tau * 10.0)) ** 0.75 * (0.65 + 0.35 * math.sin((c / T) * math.tau * 3.0 + 0.4))
    t_mouth = syllable * 0.72 * amp * (1.0 - t_happy_o) * (1.0 - t_close_e * 0.85) * (1.0 if sing_active else 0.0)
    t_smile = _clamp((0.88 * t_close_e + 0.55 * (1.0 - t_happy_o) * (1.0 - t_mouth)) * (1.0 if sing_active else 0.0), 0.0, 1.0)

    targets = {
        "r_step": t_rstep,
        "mic_ang": t_mic_ang * blend,
        "body_angle": t_body_ang * blend,
        "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "foot_tap_l": t_tap_l * blend,
        "foot_tap_r": t_tap_r * blend,
        "head_x": t_hx * blend,
        "head_y": t_hy * blend,
        "head_ang": t_ha * blend,
        "close_eyes": t_close_e,
        "happy_eyes": t_happy_e,
        "smile": t_smile,
        "happy_open": t_happy_o,
        "mouth": t_mouth,
    }

    sp = rig._sing_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    groove_vel = _clamp(-sp["body_angle"].v * 0.14 - sp["head_ang"].v * 0.08 - cur["body_angle"] * 0.52, -6.0, 6.0)
    wave_h = math.sin(sway_ang - 0.65) * 1.4 * blend * amp
    tgt_l = (groove_vel * 0.34 + wave_h, groove_vel * 0.44 + wave_h * 0.85, groove_vel * 0.54 - wave_h * 0.25, groove_vel * 0.62)
    tgt_r = (groove_vel * 0.34 - wave_h, groove_vel * 0.44 - wave_h * 0.85, groove_vel * 0.54 + wave_h * 0.25, groove_vel * 0.62)
    hair_l = rig._hair_spring_l.step(tgt_l, dt)
    hair_r = rig._hair_spring_r.step(tgt_r, dt)

    blink_cycle = (c + 0.6) % 2.90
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
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.28
    eff_body_sq_y = base_sq_y if sing_active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.58
    head_matrix = rig._head_transform(
        pose,
        extra_x=cur["head_x"],
        extra_y=torso_drop + cur["head_y"],
        extra_angle=cur["head_ang"],
    )

    sh_y = 266.0 + torso_drop * 0.74
    l_shoulder = (223.0, sh_y + 3.0)
    r_shoulder = (286.0, sh_y)

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(
            p, "left", pose,
            extra_x=-3.2 * blend - cur["foot_tap_l"] * 1.2,
            extra_y=-cur["foot_tap_l"] * 3.5,
            extra_angle=2.0 * blend + cur["foot_tap_l"] * 8.5,
            scale_y=knee_sq,
        )
        rig._paint_foot(
            p, "right", pose,
            extra_x=3.2 * blend + cur["foot_tap_r"] * 1.2,
            extra_y=-cur["foot_tap_r"] * 3.5,
            extra_angle=-2.0 * blend - cur["foot_tap_r"] * 8.5,
            scale_y=knee_sq,
        )

        p.save()
        p.translate(0.0, cur["bob_y"])
        rig._around(p, 256.0, pivot_y, cur["body_angle"])

        rig._paint_hair(p, "left_hair", hair_l, pose, head_matrix=head_matrix)
        rig._paint_hair(p, "right_hair", hair_r, pose, head_matrix=head_matrix)

        if not sing_active:
            rig._paint_body(p, pose, armless=False, squash_x=sq_x + 0.025 * pre_q, squash_y=eff_body_sq_y)
        else:
            pop_sc = 0.95 + 0.05 * _smoothstep(0.35, 0.62, blend)
            rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y)

            rs = _clamp(cur["r_step"], 0.0, 4.0)
            idx = min(4, int(rs + 0.5))
            local = _clamp(rs - idx, -0.5, 0.5)
            r_cel = sing_cels["right"][idx]
            wave_ang = math.sin((c / T) * math.tau * 8.0) * 6.5 * amp if idx == 4 else (sway * 3.5 * amp if idx == 1 else 0.0)
            r_ang = -local * 7.5 + wave_ang
            r_dx = -6.0 if idx >= 3 else (2.0 if idx == 0 else -1.0)
            r_dy = 6.0 if idx >= 3 else (3.0 if idx == 0 else 1.0)
            if idx >= 1:
                _paint_arm_cel(p, r_cel, (r_shoulder[0] + r_dx, r_shoulder[1] + r_dy), r_ang, scale=pop_sc)

            _paint_arm_cel(p, sing_cels["mic"], l_shoulder, cur["mic_ang"], scale=pop_sc)
            if idx == 0:
                _paint_arm_cel(p, r_cel, (r_shoulder[0] - 4.0, r_shoulder[1] + 4.0), r_ang + cur["mic_ang"] * 0.4, scale=pop_sc)

            _paint_collar_clipped(rig, p, pose, squash_x=sq_x, squash_y=eff_body_sq_y, left_max_x=232.0, right_min_x=270.0)

        happy_e = _clamp(cur["happy_eyes"], 0.0, 1.0)
        close_e = max(auto_blink, _clamp(cur["close_eyes"], 0.0, 1.0)) * (1.0 - happy_e)
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=close_e,
            blink_r=close_e,
            happy_mix=happy_e,
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
            mouth_open_override=_clamp(cur["mouth"], 0.0, 1.0),
        )
        p.restore()

        if sing_active:
            note_power = _clamp(0.28 + 0.72 * max(climax_w, _smoothstep(1.2, 2.0, c) * (1.0 - _smoothstep(2.0, 2.3, c))), 0.0, 1.0)
            _paint_dj_live_notes(p, c, T, note_power, _smoothstep(0.35, 0.58, blend))

    rig.last_image = image
    return image


def render_tambourine(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    sound_level: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「摇铃鼓」：120 BPM 拍鼓清脆星光 + 高举抖腕摇铃 + 小猫拖鞋踩拍！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_tamb_t < 0.0 or t < rig._last_tamb_t or (t - rig._last_tamb_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_tamb_t)
    rig._last_tamb_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    tamb_cels = rig.tambourine_cels
    active = blend >= 0.35 and bool(tamb_cels)

    T = 4.00
    c = t % T
    amp = 0.92 if sound_level is None else _clamp(0.60 + 0.65 * float(sound_level), 0.60, 1.25)
    beat_idx = int(c / 0.50) % 8
    beat_u = (c % 0.50) / 0.50
    beat_drop = _smoothstep(0.0, 0.24, beat_u) if beat_u < 0.24 else (1.0 - _smoothstep(0.24, 0.88, beat_u)) ** 1.3
    half_ang = (c / T) * math.tau * 4.0
    sway = math.sin(half_ang)
    head_sway = math.sin(half_ang - 0.32)

    t_lstep = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.92, 0.0), (2.32, 2.0), (3.42, 2.0), (3.88, 0.0), (4.00, 0.0),
    ))
    t_rstep = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.28, 0.0), (0.46, 2.0), (0.64, 2.0), (0.96, 0.0),
        (1.26, 0.0), (1.46, 2.0), (1.64, 2.0), (1.96, 0.0), (4.00, 0.0),
    ))
    shake_w = _smoothstep(1.2, 2.0, t_lstep)
    clap_hit = _smoothstep(1.5, 2.0, t_rstep) * (1.0 - shake_w)

    t_body_ang = (3.8 + 1.6 * shake_w) * sway * amp
    t_bob = (1.4 + 4.8 * beat_drop) * amp
    t_knee = 1.0 - (0.016 + 0.042 * beat_drop) * amp
    t_tap_l = beat_drop * (1.0 if beat_idx % 2 == 1 else 0.0) * amp
    t_tap_r = beat_drop * (1.0 if beat_idx % 2 == 0 else 0.0) * amp
    t_hx = t_body_ang * 0.55 + head_sway * 1.5 * amp
    t_hy = 0.4 + 1.4 * beat_drop * amp
    t_ha = (4.6 + 2.0 * shake_w) * head_sway * amp

    t_wink_r = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.38, 0.0), (0.52, 1.0), (0.86, 1.0), (1.04, 0.0), (4.00, 0.0),
    )) * (1.0 if active else 0.0)
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.15, 0.0), (2.38, 1.0), (3.46, 1.0), (3.70, 0.0), (4.00, 0.0),
    )) * (1.0 if active else 0.0)
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.18, 0.0), (2.42, 0.94), (3.42, 0.94), (3.66, 0.0), (4.00, 0.0),
    )) * (1.0 if active else 0.0)
    t_smile = _clamp(0.88 * (1.0 - t_happy_o) * (1.0 if active else 0.0), 0.0, 1.0)

    targets = {
        "l_step": t_lstep, "r_step": t_rstep,
        "body_angle": t_body_ang * blend, "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "foot_tap_l": t_tap_l * blend, "foot_tap_r": t_tap_r * blend,
        "head_x": t_hx * blend, "head_y": t_hy * blend, "head_ang": t_ha * blend,
        "wink_r": t_wink_r, "happy_eyes": t_happy_e, "smile": t_smile, "happy_open": t_happy_o,
    }
    sp = rig._tamb_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    groove_vel = _clamp(-sp["body_angle"].v * 0.14 - cur["body_angle"] * 0.52, -6.0, 6.0)
    wave_h = math.sin(half_ang - 0.65) * 1.4 * blend * amp
    hair_l = rig._hair_spring_l.step((groove_vel * 0.34 + wave_h, groove_vel * 0.44 + wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62), dt)
    hair_r = rig._hair_spring_r.step((groove_vel * 0.34 - wave_h, groove_vel * 0.44 - wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62), dt)

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 438.0
    pre_q = _smoothstep(0.0, 0.35, blend)
    knee_sq = cur["knee_squash"]
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.26
    eff_body_sq_y = base_sq_y if active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.58
    head_matrix = rig._head_transform(pose, extra_x=cur["head_x"], extra_y=torso_drop + cur["head_y"], extra_angle=cur["head_ang"])

    sh_y = 266.0 + torso_drop * 0.74
    l_shoulder = (212.0, sh_y + 2.0)
    r_shoulder = (295.0, sh_y + 2.0)

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(p, "left", pose, extra_x=-3.5 * blend - cur["foot_tap_l"] * 1.2, extra_y=-cur["foot_tap_l"] * 3.8, extra_angle=2.2 * blend + cur["foot_tap_l"] * 9.5, scale_y=knee_sq)
        rig._paint_foot(p, "right", pose, extra_x=3.5 * blend + cur["foot_tap_r"] * 1.2, extra_y=-cur["foot_tap_r"] * 3.8, extra_angle=-2.2 * blend - cur["foot_tap_r"] * 9.5, scale_y=knee_sq)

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

            ls = _clamp(cur["l_step"], 0.0, 2.0)
            l_idx = min(2, int(ls + 0.5))
            l_cel = tamb_cels["left"][l_idx]
            jingle = math.sin((c / T) * math.tau * 22.0) * 8.5 * amp if l_idx == 2 else (-clap_hit * 5.0)
            l_anchor = l_shoulder if l_idx == 0 else (222.0, sh_y + (5.0 if l_idx == 2 else 1.0))
            _paint_arm_cel(p, l_cel, l_anchor, jingle, scale=pop_sc)

            rs = _clamp(cur["r_step"], 0.0, 2.0)
            r_idx = min(2, int(rs + 0.5))
            r_cel = tamb_cels["right"][r_idx]
            r_sway = math.sin(half_ang) * 7.0 * amp if (r_idx == 0 and shake_w > 0.4) else 0.0
            _paint_arm_cel(p, r_cel, r_shoulder, r_sway, scale=pop_sc)
            _paint_collar_clipped(rig, p, pose, squash_x=sq_x, squash_y=eff_body_sq_y, left_max_x=224.0, right_min_x=282.0)

        happy_e = _clamp(cur["happy_eyes"], 0.0, 1.0)
        happy_r = max(happy_e, _clamp(cur["wink_r"], 0.0, 1.0))
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=0.0, blink_r=0.0,
            happy_mix_l=happy_e, happy_mix_r=happy_r,
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
        )
        p.restore()

        if active:
            _paint_dj_live_notes(p, c, T, _clamp(0.4 + 0.6 * max(shake_w, clap_hit), 0.0, 1.0), _smoothstep(0.35, 0.58, blend))

    rig.last_image = image
    return image


def render_maracas(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    sound_level: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「摇双沙锤」：左薄荷黄星 / 右樱花粉薄荷星双沙锤 128 BPM 桑巴交替高频摇摆！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_mara_t < 0.0 or t < rig._last_mara_t or (t - rig._last_mara_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_mara_t)
    rig._last_mara_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    mara_cels = rig.maracas_cels
    active = blend >= 0.35 and bool(mara_cels)

    T = 3.75
    c = t % T
    amp = 0.94 if sound_level is None else _clamp(0.62 + 0.65 * float(sound_level), 0.62, 1.25)
    beat_idx = int(c / (T / 8.0)) % 8
    beat_u = (c % (T / 8.0)) / (T / 8.0)
    beat_drop = _smoothstep(0.0, 0.24, beat_u) if beat_u < 0.24 else (1.0 - _smoothstep(0.24, 0.88, beat_u)) ** 1.3
    half_ang = (c / T) * math.tau * 4.0
    sway = math.sin(half_ang)
    head_sway = math.sin(half_ang - 0.34)

    t_lstep = _periodic_hermite(c, T, (
        (0.00, 1.0), (0.35, 2.0), (0.95, 2.0), (1.30, 0.0), (1.92, 0.0),
        (2.25, 2.0), (3.25, 2.0), (3.68, 1.0), (3.75, 1.0),
    ))
    t_rstep = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.95, 0.0), (1.30, 2.0), (3.25, 2.0), (3.68, 0.0), (3.75, 0.0),
    ))
    both_high = _smoothstep(1.3, 2.0, min(t_lstep, t_rstep))

    t_body_ang = (4.2 + 1.8 * both_high) * sway * amp
    t_bob = (1.5 + 5.2 * beat_drop) * amp
    t_knee = 1.0 - (0.018 + 0.044 * beat_drop) * amp
    t_tap_l = beat_drop * (1.0 if beat_idx % 2 == 1 else 0.0) * amp
    t_tap_r = beat_drop * (1.0 if beat_idx % 2 == 0 else 0.0) * amp
    t_hx = t_body_ang * 0.55 + head_sway * 1.6 * amp
    t_hy = 0.4 + 1.4 * beat_drop * amp
    t_ha = (5.0 + 2.0 * both_high) * head_sway * amp

    t_wink_r = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.15, 0.0), (1.35, 1.0), (1.88, 1.0), (2.06, 0.0), (3.75, 0.0),
    )) * (1.0 if active else 0.0)
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.08, 0.0), (2.30, 1.0), (3.30, 1.0), (3.55, 0.0), (3.75, 0.0),
    )) * (1.0 if active else 0.0)
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.12, 0.0), (2.34, 0.95), (3.28, 0.95), (3.52, 0.0), (3.75, 0.0),
    )) * (1.0 if active else 0.0)
    t_smile = _clamp(0.88 * (1.0 - t_happy_o) * (1.0 if active else 0.0), 0.0, 1.0)

    targets = {
        "l_step": t_lstep, "r_step": t_rstep,
        "body_angle": t_body_ang * blend, "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "foot_tap_l": t_tap_l * blend, "foot_tap_r": t_tap_r * blend,
        "head_x": t_hx * blend, "head_y": t_hy * blend, "head_ang": t_ha * blend,
        "wink_r": t_wink_r, "happy_eyes": t_happy_e, "smile": t_smile, "happy_open": t_happy_o,
    }
    sp = rig._mara_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    groove_vel = _clamp(-sp["body_angle"].v * 0.14 - cur["body_angle"] * 0.52, -6.0, 6.0)
    wave_h = math.sin(half_ang - 0.65) * 1.4 * blend * amp
    hair_l = rig._hair_spring_l.step((groove_vel * 0.34 + wave_h, groove_vel * 0.44 + wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62), dt)
    hair_r = rig._hair_spring_r.step((groove_vel * 0.34 - wave_h, groove_vel * 0.44 - wave_h * 0.85, groove_vel * 0.54, groove_vel * 0.62), dt)

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 438.0
    pre_q = _smoothstep(0.0, 0.35, blend)
    knee_sq = cur["knee_squash"]
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.26
    eff_body_sq_y = base_sq_y if active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.58
    head_matrix = rig._head_transform(pose, extra_x=cur["head_x"], extra_y=torso_drop + cur["head_y"], extra_angle=cur["head_ang"])

    sh_y = 266.0 + torso_drop * 0.74
    l_shoulder = (224.0, sh_y + 2.0)
    r_shoulder = (288.0, sh_y + 2.0)

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(p, "left", pose, extra_x=-4.0 * blend - cur["foot_tap_l"] * 1.3, extra_y=-cur["foot_tap_l"] * 4.0, extra_angle=2.4 * blend + cur["foot_tap_l"] * 10.0, scale_y=knee_sq)
        rig._paint_foot(p, "right", pose, extra_x=4.0 * blend + cur["foot_tap_r"] * 1.3, extra_y=-cur["foot_tap_r"] * 4.0, extra_angle=-2.4 * blend - cur["foot_tap_r"] * 10.0, scale_y=knee_sq)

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

            shake_l = math.sin((c / T) * math.tau * 20.0) * 9.5 * amp
            shake_r = math.sin((c / T) * math.tau * 20.0 + math.pi * 0.85) * 9.5 * amp
            l_idx = min(2, int(_clamp(cur["l_step"], 0.0, 2.0) + 0.5))
            r_idx = min(2, int(_clamp(cur["r_step"], 0.0, 2.0) + 0.5))
            _paint_arm_cel(
                p, mara_cels["left"][l_idx],
                (l_shoulder[0] + (4.0 if l_idx == 2 else 0.0), l_shoulder[1] + (5.0 if l_idx == 2 else 0.0)),
                shake_l, scale=pop_sc,
            )
            _paint_arm_cel(
                p, mara_cels["right"][r_idx],
                (r_shoulder[0] - (4.0 if r_idx == 2 else 0.0), r_shoulder[1] + (5.0 if r_idx == 2 else 0.0)),
                shake_r, scale=pop_sc,
            )
            collar = rig.body_collar
            if not collar.isNull():
                rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y, override_img=collar)

        happy_e = _clamp(cur["happy_eyes"], 0.0, 1.0)
        happy_r = max(happy_e, _clamp(cur["wink_r"], 0.0, 1.0))
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=0.0, blink_r=0.0,
            happy_mix_l=happy_e, happy_mix_r=happy_r,
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
        )
        p.restore()

        if active:
            _paint_dj_live_notes(p, c, T, _clamp(0.45 + 0.55 * both_high, 0.0, 1.0), _smoothstep(0.35, 0.58, blend))

    rig.last_image = image
    return image

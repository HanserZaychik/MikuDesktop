# -*- coding: utf-8 -*-
"""睡衣皮肤旧版回退动作绘制：运动与游戏类（打拳击 / 打游戏 / 挥棒球棍）。"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from miku_render.pajama_props.common import _paint_arm_cel
from miku_render.pajama_rig import _clamp, _lerp, _periodic_hermite, _smoothstep


def _paint_boxing_arm_cel(
    rig,
    p: QPainter,
    side: str,
    shoulder: tuple[float, float],
    ext: float,
    *,
    guard_wave: float = 0.0,
    guard_bob: float = 0.0,
    pop_scale: float = 1.0,
) -> None:
    """绘制等长守恒 6 阶一体手绘拳击替换臂（严格禁止非等比拉伸手臂与重影残影，全程短萌刚性恒定！）。"""
    cels = rig.boxing_arm_cels.get(side)
    if not cels:
        return
    sgn = -1.0 if side == "left" else 1.0

    if ext <= 0.0:
        idx = 0
        micro_ang = sgn * (ext * 10.0) + guard_wave * 2.8
        shift_y = -ext * 5.0 - 2.6 * guard_bob
        shift_x = -sgn * (-ext * 3.0)
    else:
        idx = min(5, int(ext + 0.5))
        local = _clamp(ext - idx, -0.5, 0.5)
        micro_ang = sgn * (local * 5.0) + (guard_wave * 2.5 if idx == 0 else 0.0)
        shift_y = -2.6 * guard_bob if idx == 0 else 0.0
        shift_x = 0.0

    cel = cels[idx]
    w, h = cel["w"] * pop_scale, cel["h"] * pop_scale
    px, py = w * cel["su"], h * cel["sv"]
    total_ang = cel["base_deg"] + micro_ang

    p.save()
    p.translate(shoulder[0] + shift_x, shoulder[1] + shift_y)
    if abs(total_ang) > 1e-3:
        p.rotate(total_ang)
    p.drawImage(QRectF(-px, -py, w, h), cel["img"])
    p.restore()


def _paint_gaming_body(
    rig,
    p: QPainter,
    body_ang: float,
    lean: float,
    breath: float,
    sit_drop: float = 0.0,
    override_img: QImage | None = None,
) -> None:
    """绘制等比例无拉伸的鸭子坐睡衣身躯（固定 226x226 永不竖直扯长脖子，坐实后膝盖拖鞋 100% 锁地 y=492！）。"""
    img = override_img if override_img is not None else rig.props.get("gaming_body")
    if img is None or img.isNull():
        return
    box = QRectF(143.0, 266.0 + sit_drop, 226.0, 226.0)
    cx = box.center().x()
    pivot_y = box.y() + box.height() * 0.72
    rad = math.radians(body_ang)
    cos_a, sin_a = math.cos(rad), math.sin(rad)

    def mapping(u: float, v: float):
        upper = 1.0 - _smoothstep(0.56, 0.80, v)
        x0 = box.x() + u * box.width()
        y0 = box.y() + v * box.height()
        chest = math.sin(math.pi * _clamp(v / 0.72, 0.0, 1.0)) * upper
        x = cx + (x0 - cx) * (1.0 + 0.016 * breath * chest + 0.025 * lean * upper)
        y = y0 - breath * 2.0 * upper + lean * 6.0 * upper
        dx, dy = x - cx, y - pivot_y
        rx = cx + dx * cos_a - dy * sin_a
        ry = pivot_y + dx * sin_a + dy * cos_a
        x = x + (rx - x) * upper
        y = y + (ry - y) * upper
        return x, y

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    rig._warp(p, img, mapping, columns=10, rows=10)
    p.restore()


def _paint_gaming_arms_pad(
    rig,
    p: QPainter,
    sit_drop: float,
    body_ang: float,
    lean: float,
    breath: float,
    pad_dx: float,
    pad_dy: float,
    pad_ang: float,
    pad_sc: float,
) -> None:
    """绘制完整一体手绘水彩「双弯袖+双手+紫色手柄」：严格对齐原画 164px 窄肩短萌比例，零拉长、零穿模！"""
    img = rig.props.get("gaming_arms_pad")
    if img is None or img.isNull():
        return
    body_top = 266.0 + sit_drop
    body_h = 226.0
    w = 166.0
    h = w * (img.height() / max(1, img.width()))
    top_y = body_top + body_h * 0.16
    box = QRectF(256.0 - w * 0.5, top_y, w, h)
    cx = 256.0
    piv_body_y = body_top + body_h * 0.72
    b_rad = math.radians(body_ang)
    bca, bsa = math.cos(b_rad), math.sin(b_rad)

    rel_dx = _clamp(pad_dx, -4.5, 4.5)
    rel_dy = _clamp(pad_dy, -4.5, 3.0)
    rel_ang = _clamp(pad_ang, -6.0, 6.0)
    rel_sc = _clamp(pad_sc, 0.99, 1.02)
    pad_cy0 = box.y() + box.height() * 0.78
    p_rad = math.radians(rel_ang)
    pca, psa = math.cos(p_rad), math.sin(p_rad)

    def mapping(u: float, v: float):
        x0 = box.x() + u * box.width()
        y0 = box.y() + v * box.height()
        mw = _smoothstep(0.28, 0.68, v)
        if mw > 0.001:
            dx_p = (x0 - cx) * rel_sc
            dy_p = (y0 - pad_cy0) * rel_sc
            lx = cx + rel_dx + dx_p * pca - dy_p * psa
            ly = pad_cy0 + rel_dy + dx_p * psa + dy_p * pca
            x0 = x0 + (lx - x0) * mw
            y0 = y0 + (ly - y0) * mw
        y_b = y0 - breath * 1.8 + lean * 5.5
        dx_b, dy_b = x0 - cx, y_b - piv_body_y
        return cx + dx_b * bca - dy_b * bsa, piv_body_y + dx_b * bsa + dy_b * bca

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    rig._warp(p, img, mapping, columns=10, rows=6)
    p.restore()


def render_boxing(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 一体手绘替换臂「打拳击」：6 阶零穿模手绘长袖拳套 + 120Hz 弹簧 + 渐细连续眼嘴。"""
    t = max(0.0, float(elapsed))
    reset = rig._last_boxing_t < 0.0 or t < rig._last_boxing_t or (t - rig._last_boxing_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_boxing_t)
    rig._last_boxing_t = t

    enter_mix = _smoothstep(0.0, 0.32, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.32, remaining)
    blend = min(enter_mix, exit_mix)
    show_boxing_arms = blend >= 0.32

    T = 2.60
    c = t % T
    guard_gate = _periodic_hermite(c, T, (
        (0.00, 1.0), (0.28, 1.0), (0.44, 0.0), (1.16, 0.0),
        (1.30, 1.0), (1.50, 1.0), (1.66, 0.0), (2.40, 0.0), (2.54, 1.0), (2.60, 1.0),
    ))
    beat_ang = (c / T) * math.tau * 4.0
    g_wave = math.sin(beat_ang) * guard_gate
    g_bob = (0.5 - 0.5 * math.cos(beat_ang * 2.0)) * guard_gate

    t_lext = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.34, 0.0), (0.56, -0.60), (0.80, 5.0), (0.98, 5.0),
        (1.26, 0.0), (1.56, 0.0), (1.78, -0.25), (2.02, -0.30), (2.20, -0.30),
        (2.46, 0.0), (2.60, 0.0),
    ))
    t_rext = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.34, 0.0), (0.56, -0.25), (0.80, -0.30), (0.98, -0.30),
        (1.26, 0.0), (1.56, 0.0), (1.78, -0.60), (2.02, 5.0), (2.20, 5.0),
        (2.46, 0.0), (2.60, 0.0),
    ))
    t_lx = 204.0 - 14.0 * max(0.0, t_lext) + 8.0 * max(0.0, -t_lext)
    t_rx = 308.0 + 14.0 * max(0.0, t_rext) - 8.0 * max(0.0, -t_rext)

    t_body_ang = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.34, 0.0), (0.56, 5.2), (0.78, -6.5), (0.96, -6.5),
        (1.24, 0.0), (1.56, 0.0), (1.78, -5.2), (2.00, 6.5), (2.18, 6.5),
        (2.44, 0.0), (2.60, 0.0),
    )) + 1.4 * g_wave
    t_body_twist = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.34, 0.0), (0.56, 0.25), (0.78, -0.35), (0.96, -0.35),
        (1.24, 0.0), (1.56, 0.0), (1.78, -0.25), (2.00, 0.35), (2.18, 0.35),
        (2.44, 0.0), (2.60, 0.0),
    )) + 0.05 * g_wave
    t_bob = _periodic_hermite(c, T, (
        (0.00, 2.0), (0.34, 2.0), (0.56, 8.8), (0.78, 3.8), (0.96, 3.8),
        (1.24, 2.0), (1.56, 2.0), (1.78, 8.8), (2.00, 3.8), (2.18, 3.8),
        (2.44, 2.0), (2.60, 2.0),
    )) + 2.8 * g_bob
    t_knee = _periodic_hermite(c, T, (
        (0.00, 0.985), (0.34, 0.985), (0.56, 0.928), (0.78, 0.965), (0.96, 0.965),
        (1.24, 0.985), (1.56, 0.985), (1.78, 0.928), (2.00, 0.965), (2.18, 0.965),
        (2.44, 0.985), (2.60, 0.985),
    )) - 0.018 * g_bob
    t_stance = _periodic_hermite(c, T, (
        (0.00, 7.5), (0.56, 8.5), (0.78, 11.8), (0.96, 11.8), (1.24, 7.5),
        (1.78, 8.5), (2.00, 11.8), (2.18, 11.8), (2.44, 7.5), (2.60, 7.5),
    ))
    t_hx = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.34, 0.0), (0.56, 3.2), (0.78, -4.6), (0.96, -4.6),
        (1.24, 0.0), (1.56, 0.0), (1.78, -3.2), (2.00, 4.6), (2.18, 4.6),
        (2.44, 0.0), (2.60, 0.0),
    )) + 0.9 * g_wave
    t_hy = _periodic_hermite(c, T, (
        (0.00, 0.4), (0.34, 0.4), (0.56, 1.8), (0.78, 0.6), (0.96, 0.6),
        (1.24, 0.4), (1.56, 0.4), (1.78, 1.8), (2.00, 0.6), (2.18, 0.6),
        (2.44, 0.4), (2.60, 0.4),
    )) + 0.6 * g_bob
    t_ha = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.34, 0.0), (0.56, 3.6), (0.78, -4.6), (0.96, -4.6),
        (1.24, 0.0), (1.56, 0.0), (1.78, -3.6), (2.00, 4.6), (2.18, 4.6),
        (2.44, 0.0), (2.60, 0.0),
    )) + 1.4 * g_wave

    t_pout = _periodic_hermite(c, T, (
        (0.00, 0.45), (0.34, 0.45), (0.54, 0.88), (0.68, 0.0), (1.02, 0.0),
        (1.26, 0.45), (1.56, 0.45), (1.76, 0.88), (1.90, 0.0), (2.24, 0.0),
        (2.48, 0.45), (2.60, 0.45),
    ))
    t_wink = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.48, 0.0), (0.74, 1.0), (0.96, 1.0), (1.22, 0.0), (2.60, 0.0),
    ))
    t_smile = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.48, 0.0), (0.74, 1.0), (0.96, 1.0), (1.22, 0.0), (2.60, 0.0),
    ))
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.70, 0.0), (1.96, 1.0), (2.18, 1.0), (2.44, 0.0), (2.60, 0.0),
    ))
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.72, 0.0), (1.98, 1.0), (2.18, 1.0), (2.42, 0.0), (2.60, 0.0),
    ))

    targets = {
        "l_ext": t_lext * blend,
        "r_ext": t_rext * blend,
        "lx": _lerp(198.0, t_lx, blend),
        "rx": _lerp(314.0, t_rx, blend),
        "body_angle": t_body_ang * blend,
        "body_twist": t_body_twist * blend,
        "bob_y": t_bob * blend,
        "knee_squash": _lerp(1.0, t_knee, blend),
        "stance": t_stance * blend,
        "head_x": t_hx * blend,
        "head_y": t_hy * blend,
        "head_ang": t_ha * blend,
        "pout": t_pout * blend,
        "wink_r": t_wink * blend,
        "happy_eyes": t_happy_e * blend,
        "smile": t_smile * blend,
        "happy_open": t_happy_o * blend,
    }

    sp = rig._box_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)

    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    punch_vel = _clamp((sp["lx"].v + sp["rx"].v) * 0.036 + sp["body_angle"].v * 0.35, -24.0, 24.0)
    idle_sway = math.sin(beat_ang * 0.5) * 2.4 * blend
    tgt_l = (
        -cur["body_angle"] * 0.62 + punch_vel * 0.52 + idle_sway,
        punch_vel * 0.72 + idle_sway * 1.1,
        punch_vel * 0.88 - idle_sway * 0.6,
        punch_vel * 0.96,
    )
    tgt_r = (
        -cur["body_angle"] * 0.62 + punch_vel * 0.52 - idle_sway,
        punch_vel * 0.72 - idle_sway * 1.1,
        punch_vel * 0.88 + idle_sway * 0.6,
        punch_vel * 0.96,
    )
    hair_l = rig._hair_spring_l.step(tgt_l, dt)
    hair_r = rig._hair_spring_r.step(tgt_r, dt)

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 435.0

    knee_sq = cur["knee_squash"]
    body_tw = cur["body_twist"]
    pre_q = _smoothstep(0.0, 0.32, blend)
    base_body_sq_y = 1.0 - (1.0 - knee_sq) * 0.35
    use_boxing_arms = show_boxing_arms and bool(rig.boxing_arm_cels)
    eff_body_sq_y = base_body_sq_y if use_boxing_arms else base_body_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    torso_shift_x = body_tw * 4.5
    head_matrix = rig._head_transform(
        pose,
        extra_x=torso_shift_x + cur["head_x"],
        extra_y=torso_drop + cur["head_y"],
        extra_angle=cur["head_ang"],
    )

    sh_y = 268.0 + torso_drop * 0.74
    l_shoulder = (224.0 + body_tw * 7.0, sh_y)
    r_shoulder = (288.0 + body_tw * 7.0, sh_y)

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(p, "left", pose, extra_x=-cur["stance"], extra_angle=4.2 * blend, scale_y=knee_sq)
        rig._paint_foot(p, "right", pose, extra_x=cur["stance"], extra_angle=-4.2 * blend, scale_y=knee_sq)

        p.save()
        p.translate(0.0, cur["bob_y"])
        rig._around(p, 256.0, pivot_y, cur["body_angle"])

        rig._paint_hair(p, "left_hair", hair_l, pose, head_matrix=head_matrix)
        rig._paint_hair(p, "right_hair", hair_r, pose, head_matrix=head_matrix)

        sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.65
        if not use_boxing_arms:
            rig._paint_body(p, pose, armless=False, squash_x=sq_x + 0.025 * pre_q, squash_y=eff_body_sq_y, twist=body_tw)
        else:
            rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y, twist=body_tw)
            pop_sc = 0.94 + 0.06 * _smoothstep(0.32, 0.62, blend)
            draw_order = (
                ("right", r_shoulder, cur["r_ext"], guard_gate - g_bob),
                ("left", l_shoulder, cur["l_ext"], g_bob),
            ) if cur["l_ext"] >= cur["r_ext"] else (
                ("left", l_shoulder, cur["l_ext"], g_bob),
                ("right", r_shoulder, cur["r_ext"], guard_gate - g_bob),
            )
            for side_name, sh, ext_v, bob_v in draw_order:
                _paint_boxing_arm_cel(
                    rig, p, side_name, sh, ext_v,
                    guard_wave=g_wave, guard_bob=bob_v, pop_scale=pop_sc,
                )
            collar = rig.body_collar
            if not collar.isNull():
                rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y, twist=body_tw, override_img=collar)

        happy_base = _clamp(cur["happy_eyes"], 0.0, 1.0)
        happy_r = max(happy_base, _clamp(cur["wink_r"], 0.0, 1.0))
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=0.0,
            blink_r=0.0,
            happy_mix_l=happy_base,
            happy_mix_r=happy_r,
            irritation_override=_clamp(cur["pout"], 0.0, 1.0),
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
        )
        p.restore()

    rig.last_image = image
    return image


def render_gaming(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「打游戏」：复用唯一 head_open 单底图连续面部，0 眼睛跳变、0 脸型变形！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_gaming_t < 0.0 or t < rig._last_gaming_t or (t - rig._last_gaming_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_gaming_t)
    rig._last_gaming_t = t

    enter_mix = _smoothstep(0.0, 0.36, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.36, remaining)
    sit_mix = min(enter_mix, exit_mix)

    T = 8.0
    c = t % T
    breath = math.sin((c / T) * math.tau * 3.0)

    intense = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.35, 0.0), (2.75, 1.0), (4.55, 1.0), (4.85, 0.3), (5.80, 0.2), (6.30, 0.0), (8.00, 0.0),
    ))
    cheer = _periodic_hermite(c, T, (
        (0.00, 0.0), (4.55, 0.0), (4.95, 1.0), (5.85, 1.0), (6.40, 0.4), (7.60, 0.0), (8.00, 0.0),
    ))
    pad_sway = math.sin((c / T) * math.tau * 8.0)
    pad_mash = math.sin((c / T) * math.tau * 22.0) * intense
    pad_jitter = math.sin((c / T) * math.tau * 14.0) * (0.35 + 0.65 * intense)

    t_body_ang = (2.2 + 2.4 * intense) * math.sin((c / T) * math.tau * 4.0) + 1.8 * math.sin((c / T) * math.tau * 8.0) * cheer
    t_body_lean = 0.06 + 0.52 * intense - 0.32 * cheer
    t_pad_x = 256.0 + (4.5 + 4.0 * intense) * pad_sway + 2.2 * pad_mash
    t_pad_y = 362.0 - 11.0 * cheer + 3.0 * intense - 3.5 * abs(math.sin((c / T) * math.tau * 8.0)) * cheer + 1.6 * pad_jitter
    t_pad_ang = (5.2 + 5.0 * intense) * pad_sway + 4.0 * pad_mash
    t_pad_sc = 1.0 + 0.045 * cheer + 0.015 * intense * abs(pad_mash)

    t_hx = t_body_ang * 0.95
    t_hy = 52.0 * sit_mix + 4.5 * intense - 3.8 * cheer - 1.5 * breath
    t_ha = t_body_ang * 1.15 + 2.2 * math.sin((c / T) * math.tau * 6.0) * cheer

    t_gx = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.65, -0.68), (1.45, 0.62), (2.20, -0.45), (2.95, 0.55),
        (3.55, -0.58), (4.15, 0.42), (4.65, 0.0), (6.50, 0.0), (7.30, -0.30), (8.00, 0.0),
    )) * (1.0 - cheer * 0.9)
    t_gy = 0.28 * (1.0 - cheer * 0.8)

    blink_cycle = (c + 0.9) % 2.65
    if blink_cycle < 0.09:
        auto_blink = _smoothstep(0.0, 0.09, blink_cycle)
    elif blink_cycle < 0.13:
        auto_blink = 1.0
    elif blink_cycle < 0.25:
        auto_blink = 1.0 - _smoothstep(0.13, 0.25, blink_cycle)
    else:
        auto_blink = 0.0

    t_pout = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.40, 0.0), (2.90, 0.42), (4.35, 0.48), (4.70, 0.0), (8.00, 0.0),
    )) * sit_mix
    t_mouth = _periodic_hermite(c, T, (
        (0.00, 0.0), (2.55, 0.0), (3.10, 0.36), (3.65, 0.18), (4.20, 0.46), (4.65, 0.0), (8.00, 0.0),
    )) * sit_mix
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (4.60, 0.0), (4.92, 1.0), (6.95, 1.0), (7.45, 0.0), (8.00, 0.0),
    )) * sit_mix
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (4.65, 0.0), (4.98, 0.95), (5.85, 0.95), (6.25, 0.0), (8.00, 0.0),
    )) * sit_mix
    t_smile = _periodic_hermite(c, T, (
        (0.00, 0.22), (2.30, 0.22), (2.75, 0.0), (5.80, 0.0), (6.20, 0.92), (7.40, 0.85), (8.00, 0.22),
    )) * sit_mix

    targets = {
        "pad_x": t_pad_x,
        "pad_y": _lerp(398.0, t_pad_y, sit_mix),
        "pad_ang": t_pad_ang * sit_mix,
        "pad_sc": _lerp(0.84, t_pad_sc, sit_mix),
        "body_ang": t_body_ang * sit_mix,
        "body_lean": t_body_lean * sit_mix,
        "head_x": t_hx * sit_mix,
        "head_y": t_hy,
        "head_ang": t_ha * sit_mix,
        "gaze_x": t_gx * sit_mix,
        "gaze_y": t_gy * sit_mix,
        "mouth": t_mouth,
        "pout": t_pout,
        "smile": t_smile,
        "happy_eyes": t_happy_e,
        "happy_open": t_happy_o,
    }

    sp = rig._game_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    sway_vel = _clamp(-sp["body_ang"].v * 0.42 - cur["body_ang"] * 0.85, -16.0, 16.0)
    soft_wave = math.sin((c / T) * math.tau * 4.0 - 0.6) * 2.5 * sit_mix
    tgt_l = (
        sway_vel * 0.48 + soft_wave,
        sway_vel * 0.66 + soft_wave * 1.1,
        sway_vel * 0.80 - soft_wave * 0.5,
        sway_vel * 0.90,
    )
    tgt_r = (
        sway_vel * 0.48 - soft_wave,
        sway_vel * 0.66 - soft_wave * 1.1,
        sway_vel * 0.80 + soft_wave * 0.5,
        sway_vel * 0.90,
    )
    hair_l = rig._hair_spring_l.step(tgt_l, dt)
    hair_r = rig._hair_spring_r.step(tgt_r, dt)

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0

    gaming_body_img = rig.props.get("gaming_body")
    has_gaming_body = gaming_body_img is not None and not gaming_body_img.isNull()
    arms_pad_img = rig.props.get("gaming_arms_pad")
    has_arms_pad = arms_pad_img is not None and not arms_pad_img.isNull()
    is_sitting = sit_mix >= 0.45 and has_gaming_body

    if not is_sitting:
        q_sq = _smoothstep(0.0, 0.45, sit_mix)
        stand_drop = 34.0 * q_sq if has_gaming_body else 0.0
        sit_drop = -16.0
        head_extra_x = 0.0
        head_extra_y = stand_drop
        head_extra_ang = 0.0
    else:
        q_sit = _smoothstep(0.45, 1.0, sit_mix)
        sit_drop = _lerp(-16.0, 0.0, q_sit)
        body_top = 266.0 + sit_drop
        body_h = 226.0
        piv_y = body_top + body_h * 0.72
        ang_rad = math.radians(cur["body_ang"])
        ca, sa = math.cos(ang_rad), math.sin(ang_rad)
        collar_y0 = body_top + body_h * 0.14
        upper_dy = -breath * 2.0 + cur["body_lean"] * 6.0
        dy_piv = (collar_y0 + upper_dy) - piv_y
        rot_dx = -dy_piv * sa
        rot_dy = dy_piv * ca - dy_piv
        head_extra_x = rot_dx + cur["head_x"] * 0.30
        head_extra_y = 50.0 + sit_drop + upper_dy + rot_dy
        head_extra_ang = cur["body_ang"] + cur["head_ang"] * 0.35

    head_matrix = rig._head_transform(
        pose,
        extra_x=head_extra_x,
        extra_y=head_extra_y,
        extra_angle=head_extra_ang,
    )

    pad_img = None if has_arms_pad else rig.props.get("gaming_hands")
    pad_y_coupled = cur["pad_y"] + sit_drop

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_hair(
            p, "left_hair", hair_l, pose,
            head_matrix=head_matrix,
            length_scale=_lerp(1.0, 0.87, sit_mix if has_gaming_body else 0.0),
            extra_flare=3.8 * (sit_mix if has_gaming_body else 0.0),
        )
        rig._paint_hair(
            p, "right_hair", hair_r, pose,
            head_matrix=head_matrix,
            length_scale=_lerp(1.0, 0.87, sit_mix if has_gaming_body else 0.0),
            extra_flare=3.8 * (sit_mix if has_gaming_body else 0.0),
        )

        if not is_sitting:
            q_sq = _smoothstep(0.0, 0.45, sit_mix) if has_gaming_body else 0.0
            stand_sq = _lerp(1.0, 0.72, q_sq)
            rig._paint_foot(p, "left", pose, scale_y=stand_sq)
            rig._paint_foot(p, "right", pose, scale_y=stand_sq)
            p.save()
            p.translate(0.0, stand_drop)
            rig._paint_body(p, pose, armless=False, squash_x=1.0 + 0.04 * q_sq, squash_y=1.0)
            p.restore()
        else:
            _paint_gaming_body(rig, p, cur["body_ang"], cur["body_lean"], breath, sit_drop=sit_drop)
            if has_arms_pad:
                _paint_gaming_arms_pad(
                    rig, p, sit_drop, cur["body_ang"], cur["body_lean"], breath,
                    pad_dx=cur["pad_x"] - 256.0,
                    pad_dy=cur["pad_y"] - 362.0,
                    pad_ang=cur["pad_ang"],
                    pad_sc=cur["pad_sc"],
                )
            g_collar = rig.gaming_collar
            if not g_collar.isNull():
                _paint_gaming_body(
                    rig, p, cur["body_ang"], cur["body_lean"], breath,
                    sit_drop=sit_drop, override_img=g_collar,
                )

        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=auto_blink,
            blink_r=auto_blink,
            happy_mix=_clamp(cur["happy_eyes"], 0.0, 1.0),
            irritation_override=_clamp(cur["pout"], 0.0, 1.0),
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
            mouth_open_override=_clamp(cur["mouth"], 0.0, 1.0),
            gaze_x_override=_clamp(cur["gaze_x"], -1.0, 1.0),
            gaze_y_override=_clamp(cur["gaze_y"], -1.0, 1.0),
            look_eyes_override=_clamp(cur["gaze_x"] * 0.55, -0.7, 0.7),
        )

        if not has_arms_pad and pad_img is not None and not pad_img.isNull() and is_sitting:
            pad_alpha = _smoothstep(0.45, 0.72, sit_mix)
            if pad_alpha > 0.01:
                pad_w = 118.0 * cur["pad_sc"]
                pad_h = pad_w * (pad_img.height() / max(1, pad_img.width()))
                p.save()
                p.setOpacity(pad_alpha)
                p.translate(cur["pad_x"], pad_y_coupled)
                if abs(cur["pad_ang"]) > 1e-3:
                    p.rotate(cur["pad_ang"])
                p.drawImage(QRectF(-pad_w * 0.5, -pad_h * 0.5, pad_w, pad_h), pad_img)
                p.restore()

    rig.last_image = image
    return image


def render_baseball(
    rig,
    size: float,
    pose,
    elapsed: float,
    dpr: float = 1.0,
    *,
    remaining: float | None = None,
    offset_x: float = 0.0,
) -> QImage:
    """60fps 真·分层 2D 骨骼「挥棒球棍」：6 阶一体双胖袖全垒打横扫 + 扭腰蓄力鼓腮 + 收棒俏皮 Wink！"""
    t = max(0.0, float(elapsed))
    reset = rig._last_bat_t < 0.0 or t < rig._last_bat_t or (t - rig._last_bat_t) > 0.25
    dt = 1.0 / 60.0 if reset else max(1.0 / 240.0, t - rig._last_bat_t)
    rig._last_bat_t = t

    enter_mix = _smoothstep(0.0, 0.30, t)
    exit_mix = 1.0 if remaining is None else _smoothstep(0.0, 0.30, remaining)
    blend = min(enter_mix, exit_mix)
    bat_cels = rig.baseball_cels
    active = blend >= 0.35 and len(bat_cels) == 6

    T = 3.60
    c = t % T
    t_bstep = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.38, 1.0), (0.72, 0.4), (1.15, 2.0), (1.36, 2.0),
        (1.52, 3.0), (1.68, 4.0), (1.92, 5.0), (2.82, 5.0), (3.48, 0.0), (3.60, 0.0),
    ))
    hit_u = _clamp((c - 1.48) / 0.72, 0.0, 1.0) if 1.48 <= c <= 2.20 else -1.0

    t_body_ang = _periodic_hermite(c, T, (
        (0.00, 0.5), (0.72, 1.0), (1.24, 6.2), (1.52, -5.8), (1.88, -3.5), (2.80, -2.5), (3.48, 0.5), (3.60, 0.5),
    ))
    t_twist = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.72, 0.08), (1.24, 0.38), (1.54, -0.40), (1.92, -0.22), (2.80, -0.15), (3.48, 0.0), (3.60, 0.0),
    ))
    t_bob = _periodic_hermite(c, T, (
        (0.00, 1.8), (1.24, 6.8), (1.56, 2.2), (1.92, 3.4), (2.80, 2.4), (3.48, 1.8), (3.60, 1.8),
    ))
    t_knee = _periodic_hermite(c, T, (
        (0.00, 0.98), (1.24, 0.935), (1.56, 0.975), (2.80, 0.97), (3.60, 0.98),
    ))
    t_stance = _periodic_hermite(c, T, (
        (0.00, 7.5), (1.24, 10.5), (1.56, 11.5), (2.80, 8.0), (3.60, 7.5),
    ))
    t_hx = t_body_ang * 0.55
    t_hy = _periodic_hermite(c, T, ((0.00, 0.5), (1.24, 1.8), (1.56, 0.6), (3.60, 0.5)))
    t_ha = t_body_ang * 0.85

    t_pout = _periodic_hermite(c, T, (
        (0.00, 0.0), (0.76, 0.0), (1.02, 0.85), (1.38, 0.85), (1.54, 0.0), (3.60, 0.0),
    )) * (1.0 if active else 0.0)
    t_wink_r = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.82, 0.0), (2.06, 1.0), (2.82, 1.0), (3.06, 0.0), (3.60, 0.0),
    )) * (1.0 if active else 0.0)
    t_happy_e = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.46, 0.0), (1.62, 0.85), (1.84, 0.0), (3.60, 0.0),
    )) * (1.0 if active else 0.0)
    t_happy_o = _periodic_hermite(c, T, (
        (0.00, 0.0), (1.44, 0.0), (1.62, 0.92), (2.68, 0.82), (2.96, 0.0), (3.60, 0.0),
    )) * (1.0 if active else 0.0)
    t_smile = _clamp((0.45 * (1.0 - t_pout) * (1.0 - t_happy_o)) * (1.0 if active else 0.0), 0.0, 1.0)

    targets = {
        "bat_step": t_bstep, "body_angle": t_body_ang * blend, "body_twist": t_twist * blend,
        "bob_y": t_bob * blend, "knee_squash": _lerp(1.0, t_knee, blend), "stance": t_stance * blend,
        "head_x": t_hx * blend, "head_y": t_hy * blend, "head_ang": t_ha * blend,
        "pout": t_pout, "wink_r": t_wink_r, "happy_eyes": t_happy_e, "smile": t_smile, "happy_open": t_happy_o,
    }
    sp = rig._bat_springs
    if reset:
        rig._hair_spring_l.reset()
        rig._hair_spring_r.reset()
        for k, val in targets.items():
            sp[k].reset(val)
    cur = {k: sp[k].step(val, dt) for k, val in targets.items()}

    swing_vel = _clamp(-sp["body_angle"].v * 0.16 - cur["body_angle"] * 0.55, -6.2, 6.2)
    hair_l = rig._hair_spring_l.step((swing_vel * 0.35, swing_vel * 0.45, swing_vel * 0.55, swing_vel * 0.62), dt)
    hair_r = rig._hair_spring_r.step((swing_vel * 0.35, swing_vel * 0.45, swing_vel * 0.55, swing_vel * 0.62), dt)

    image = rig._begin_canvas(size, dpr)
    scale = size / 512.0
    pivot_y = 435.0
    pre_q = _smoothstep(0.0, 0.35, blend)
    knee_sq = cur["knee_squash"]
    body_tw = cur["body_twist"]
    base_sq_y = 1.0 - (1.0 - knee_sq) * 0.32
    eff_body_sq_y = base_sq_y if active else base_sq_y * (1.0 - 0.025 * pre_q)
    torso_drop = rig.box("body").height() * (1.0 - eff_body_sq_y)
    sq_x = 1.0 + (1.0 - eff_body_sq_y) * 0.60
    head_matrix = rig._head_transform(
        pose,
        extra_x=body_tw * 4.5 + cur["head_x"],
        extra_y=torso_drop + cur["head_y"],
        extra_angle=cur["head_ang"],
    )

    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(_clamp(offset_x, -1.0, 1.0), 5.0)
        p.scale(scale, scale)

        rig._paint_foot(p, "left", pose, extra_x=-cur["stance"], extra_angle=4.0 * blend, scale_y=knee_sq)
        rig._paint_foot(p, "right", pose, extra_x=cur["stance"], extra_angle=-4.0 * blend, scale_y=knee_sq)

        p.save()
        p.translate(0.0, cur["bob_y"])
        rig._around(p, 256.0, pivot_y, cur["body_angle"])
        rig._paint_hair(p, "left_hair", hair_l, pose, head_matrix=head_matrix)
        rig._paint_hair(p, "right_hair", hair_r, pose, head_matrix=head_matrix)

        front_bat_draw: tuple[dict, tuple[float, float], float, float] | None = None
        if not active:
            rig._paint_body(p, pose, armless=False, squash_x=sq_x + 0.025 * pre_q, squash_y=eff_body_sq_y, twist=body_tw)
        else:
            pop_sc = 0.95 + 0.05 * _smoothstep(0.35, 0.62, blend)
            rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y, twist=body_tw)
            bs = _clamp(cur["bat_step"], 0.0, 5.0)
            idx = min(5, int(bs + 0.5))
            local = _clamp(bs - idx, -0.5, 0.5)
            cel = bat_cels[idx]
            bat_front = idx in (2, 3, 4)
            bat_dx = 10.0 if idx == 2 else (-6.0 if idx == 4 else 0.0)
            bat_dy = 4.0 if idx == 3 else 0.0
            chest_anchor = (256.0 + body_tw * 7.0 + bat_dx, 286.0 + torso_drop * 0.74 + bat_dy)
            if not bat_front:
                _paint_arm_cel(p, cel, chest_anchor, -local * 6.0, scale=pop_sc)
                collar = rig.body_collar
                if not collar.isNull():
                    rig._paint_body(p, pose, armless=True, squash_x=sq_x, squash_y=eff_body_sq_y, twist=body_tw, override_img=collar)
            else:
                front_bat_draw = (cel, chest_anchor, -local * 6.0, pop_sc)

        happy_e = _clamp(cur["happy_eyes"], 0.0, 1.0)
        happy_r = max(happy_e, _clamp(cur["wink_r"], 0.0, 1.0))
        rig._paint_head(
            p, pose, False, head_matrix,
            blink_l=0.0, blink_r=0.0,
            happy_mix_l=happy_e, happy_mix_r=happy_r,
            irritation_override=_clamp(cur["pout"], 0.0, 1.0),
            smile_override=_clamp(cur["smile"], 0.0, 1.0),
            happy_open_override=_clamp(cur["happy_open"], 0.0, 1.0),
        )
        if front_bat_draw is not None:
            f_cel, f_anchor, f_angle, f_scale = front_bat_draw
            _paint_arm_cel(p, f_cel, f_anchor, f_angle, scale=f_scale)
        p.restore()

        if active and 0.0 <= hit_u <= 1.0:
            fade = math.sin(hit_u * math.pi) ** 0.6
            bx = 166.0 - 92.0 * hit_u
            by = 282.0 - 110.0 * hit_u - 28.0 * math.sin(hit_u * math.pi)
            p.save()
            p.setOpacity(fade * 0.92)
            p.setPen(QPen(QColor(255, 226, 150, round(180 * fade)), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(bx + 18.0, by + 18.0), QPointF(bx + 42.0, by + 40.0))
            p.translate(bx, by)
            p.rotate(hit_u * 420.0)
            p.setPen(QPen(QColor(122, 102, 114), 1.6))
            p.setBrush(QColor(255, 252, 250))
            p.drawEllipse(QPointF(0.0, 0.0), 9.5, 9.5)
            p.setPen(QPen(QColor(242, 132, 158), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-13.0, -7.0, 11.0, 14.0), -45 * 16, 90 * 16)
            p.drawArc(QRectF(2.0, -7.0, 11.0, 14.0), 135 * 16, 90 * 16)
            p.restore()

    rig.last_image = image
    return image

"""纯 PySide6 精灵表切片、高精度去背（外围漫水 + 闭合镂空识别 + 抗锯齿反混合）与统一脚底基线对齐工具。"""
from collections import deque
import json
import math
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen


CELL_SIZE = 512
FOOT_BASELINE = 490
TARGET_HEIGHT = 480


def _rgb_dist(r1, g1, b1, r2, g2, b2):
    return math.sqrt((r1 - r2) ** 2 + (g1 - g2) ** 2 + (b1 - b2) ** 2)


def _median_border_color(buf, w, h):
    samples = []
    step_x = max(1, w // 32)
    step_y = max(1, h // 32)
    for x in range(0, w, step_x):
        for y in (2, h - 3):
            off = (y * w + x) * 4
            samples.append((buf[off], buf[off + 1], buf[off + 2]))
    for y in range(0, h, step_y):
        for x in (2, w - 3):
            off = (y * w + x) * 4
            samples.append((buf[off], buf[off + 1], buf[off + 2]))
    rs = sorted(p[0] for p in samples)
    gs = sorted(p[1] for p in samples)
    bs = sorted(p[2] for p in samples)
    mid = len(samples) // 2
    return rs[mid], gs[mid], bs[mid]


def remove_flat_background(qimg, *, tol=38.0, soft_band=28.0, min_hole_area=None):
    """对外围中性灰纯色背景做 BFS 漫水抠除，并识别双马尾/双腿/手臂围出的闭合镂空灰洞。"""
    img = qimg.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    ptr = img.bits()
    buf = bytearray(ptr[: w * h * 4])

    # 若四角原本已是真透明，则直接保留
    corners = [
        buf[(2 * w + 2) * 4 + 3],
        buf[(2 * w + (w - 3)) * 4 + 3],
        buf[((h - 3) * w + 2) * 4 + 3],
        buf[((h - 3) * w + (w - 3)) * 4 + 3],
    ]
    if all(a < 16 for a in corners):
        return img

    br, bg_g, bb = _median_border_color(buf, w, h)
    bg_sat = max(br, bg_g, bb) - min(br, bg_g, bb)
    # 纯白底动作配件板中，淡薰衣草紫睡衣袖身距纯白欧氏距离仅约 26~30、色度 8~11；
    # 若直接沿用中性灰底的 tol=38 / sat<=36，会把未封口的浅紫袖身与亮白高光误判为背景掏空。
    is_pure_white_bg = br >= 248 and bg_g >= 248 and bb >= 248 and bg_sat <= 6
    if is_pure_white_bg:
        tol = min(tol, 18.0)
        soft_band = min(soft_band, 12.0)
    low_sat_limit = 10 if is_pure_white_bg else 36

    def is_bg_like(r, g, b):
        dist = _rgb_dist(r, g, b, br, bg_g, bb)
        if dist <= tol:
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            if luma < 74:
                return False
            if bg_sat < 22 and (max(r, g, b) - min(r, g, b)) > low_sat_limit:
                return False
            return True
        return False

    visited = bytearray(w * h)
    bg_mask = bytearray(w * h)
    q = deque()

    def seed(x, y):
        idx = y * w + x
        if visited[idx]:
            return
        off = idx * 4
        if buf[off + 3] < 16 or is_bg_like(buf[off], buf[off + 1], buf[off + 2]):
            visited[idx] = 1
            bg_mask[idx] = 1
            q.append((x, y))

    for x in range(w):
        seed(x, 0)
        seed(x, h - 1)
    for y in range(h):
        seed(0, y)
        seed(w - 1, y)

    while q:
        cx, cy = q.popleft()
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not visited[idx]:
                    off = idx * 4
                    if buf[off + 3] < 16 or is_bg_like(buf[off], buf[off + 1], buf[off + 2]):
                        visited[idx] = 1
                        bg_mask[idx] = 1
                        q.append((nx, ny))

    # 扫描内部闭合镂空背景洞（如手臂、肩颈、双腿、纤细波浪双马尾发丝间围住的纯中性灰/纯白背景）：
    # 纯白底图集下收紧核心色差与纯度门槛，防止误抠 DJ 银盘白反光、白米饭高光或浅紫睡衣内部；
    # 中性冷灰底（如 #A0A6B0, bg_sat≈16）严格限定距背景 <=11/18 且最小面积 >=48px，清零腋下/腿间灰洞同时绝不误伤发带下细水彩阴影。
    hole_seed_dist = 6.0 if is_pure_white_bg else 11.0
    hole_seed_sat = 5 if is_pure_white_bg else max(14, bg_sat + 7)
    hole_core_dist = 4.5 if is_pure_white_bg else 8.5
    hole_core_sat = 4 if is_pure_white_bg else max(12, bg_sat + 6)
    hole_nbr_dist = 12.0 if is_pure_white_bg else 17.5
    hole_nbr_sat = 8 if is_pure_white_bg else max(18, bg_sat + 10)
    hole_core_ratio = 0.65 if is_pure_white_bg else 0.42
    hole_min_area = min_hole_area if min_hole_area is not None else (10 if is_pure_white_bg else 48)
    for y in range(2, h - 2):
        row = y * w
        for x in range(2, w - 2):
            idx = row + x
            if bg_mask[idx] or visited[idx]:
                continue
            off = idx * 4
            r, g, b = buf[off], buf[off + 1], buf[off + 2]
            if _rgb_dist(r, g, b, br, bg_g, bb) <= hole_seed_dist and (
                bg_sat >= 22 or (max(r, g, b) - min(r, g, b)) <= hole_seed_sat
            ):
                comp = []
                core_hits = 0
                cq = deque([(x, y)])
                visited[idx] = 1
                while cq:
                    ux, uy = cq.popleft()
                    comp.append((ux, uy))
                    uoff = (uy * w + ux) * 4
                    ur, ug, ub = buf[uoff], buf[uoff + 1], buf[uoff + 2]
                    if _rgb_dist(ur, ug, ub, br, bg_g, bb) <= hole_core_dist and (
                        bg_sat >= 22 or (max(ur, ug, ub) - min(ur, ug, ub)) <= hole_core_sat
                    ):
                        core_hits += 1
                    for nx, ny in ((ux - 1, uy), (ux + 1, uy), (ux, uy - 1), (ux, uy + 1)):
                        if 0 <= nx < w and 0 <= ny < h:
                            nidx = ny * w + nx
                            if bg_mask[nidx] or visited[nidx]:
                                continue
                            noff = nidx * 4
                            nr, ng, nb = buf[noff], buf[noff + 1], buf[noff + 2]
                            nd = _rgb_dist(nr, ng, nb, br, bg_g, bb)
                            if nd <= hole_nbr_dist and (
                                bg_sat >= 22 or (max(nr, ng, nb) - min(nr, ng, nb)) <= hole_nbr_sat
                            ):
                                visited[nidx] = 1
                                cq.append((nx, ny))
                if len(comp) >= hole_min_area and (core_hits / len(comp)) >= hole_core_ratio:
                    for ux, uy in comp:
                        bg_mask[uy * w + ux] = 1

    # 清空背景像素，并对紧贴背景的 1~2px 抗锯齿边界做去灰边反混合
    for y in range(h):
        row = y * w
        for x in range(w):
            idx = row + x
            off = idx * 4
            if bg_mask[idx]:
                buf[off] = buf[off + 1] = buf[off + 2] = buf[off + 3] = 0
                continue
            near_bg = False
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= nx < w and 0 <= ny < h and bg_mask[ny * w + nx]:
                    near_bg = True
                    break
            if near_bg:
                r, g, b, a = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
                dist = _rgb_dist(r, g, b, br, bg_g, bb)
                luma = 0.299 * r + 0.587 * g + 0.114 * b
                if dist < tol + soft_band and luma > 76:
                    ratio = max(0.0, min(1.0, (dist - tol * 0.65) / max(1.0, soft_band)))
                    if ratio > 0.10:
                        buf[off] = max(0, min(255, round((r - br * (1.0 - ratio)) / ratio)))
                        buf[off + 1] = max(0, min(255, round((g - bg_g * (1.0 - ratio)) / ratio)))
                        buf[off + 2] = max(0, min(255, round((b - bb * (1.0 - ratio)) / ratio)))
                        buf[off + 3] = round(a * ratio)
                    else:
                        buf[off] = buf[off + 1] = buf[off + 2] = buf[off + 3] = 0

    # 清除面积极小的孤立噪点岛（< 36 像素）
    seen = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            idx = row + x
            if seen[idx] or buf[idx * 4 + 3] == 0:
                continue
            comp = []
            cq = deque([(x, y)])
            seen[idx] = 1
            while cq:
                ux, uy = cq.popleft()
                comp.append((ux, uy))
                for nx, ny in ((ux - 1, uy), (ux + 1, uy), (ux, uy - 1), (ux, uy + 1)):
                    if 0 <= nx < w and 0 <= ny < h:
                        nidx = ny * w + nx
                        if not seen[nidx] and buf[nidx * 4 + 3] > 0:
                            seen[nidx] = 1
                            cq.append((nx, ny))
            if len(comp) < 36:
                for ux, uy in comp:
                    off = (uy * w + ux) * 4
                    buf[off] = buf[off + 1] = buf[off + 2] = buf[off + 3] = 0

    out = QImage(bytes(buf), w, h, w * 4, QImage.Format_RGBA8888).copy()
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def alpha_bbox(qimg, threshold=16):
    img = qimg.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    buf = bytes(img.bits()[: w * h * 4])
    min_x, min_y, max_x, max_y = w, h, -1, -1
    for y in range(h):
        row = y * w * 4
        for x in range(w):
            if buf[row + x * 4 + 3] >= threshold:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if max_x < min_x:
        return None
    return QRect(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)


def split_2x2(path):
    img = QImage(str(path))
    if img.isNull():
        raise ValueError(f"无法读取图片: {path}")
    w, h = img.width(), img.height()
    hw, hh = w // 2, h // 2
    pad = 2
    rects = (
        QRect(0, 0, hw - pad, hh - pad),
        QRect(hw + pad, 0, w - hw - pad, hh - pad),
        QRect(0, hh + pad, hw - pad, h - hh - pad),
        QRect(hw + pad, hh + pad, w - hw - pad, h - hh - pad),
    )
    return [remove_flat_background(img.copy(r)) for r in rects]


def _find_grid_cuts(qimg, count=3):
    """分列寻找 3x3 精灵表的精准切缝：先垂直切分三列，再在每列内定位上一行深色黑猫鞋底最下缘下刀，绝不削呆毛。"""
    img = qimg.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    buf = bytes(img.bits()[: w * h * 4])
    br, bg_g, bb = _median_border_color(buf, w, h)

    def col_energy(x):
        cnt = 0
        for y in range(0, h, 2):
            off = (y * w + x) * 4
            if _rgb_dist(buf[off], buf[off + 1], buf[off + 2], br, bg_g, bb) > 28.0:
                cnt += 1
        return cnt

    xs = [0]
    for i in range(1, count):
        nom = round(w * i / count)
        span = max(8, round(w * 0.045))
        best_x = min(range(max(1, nom - span), min(w - 1, nom + span + 1)), key=lambda xx: (col_energy(xx), abs(xx - nom)))
        xs.append(best_x)
    xs.append(w)

    # 每列独立寻找两道行切缝：锁定上一行黑猫拖鞋最底线 y_shoe，若两行间存在纯灰缝则取纯灰缝，否则紧贴鞋底 y_shoe+1 下刀
    col_ys = []
    for c in range(count):
        x0, x1 = xs[c], xs[c + 1]
        cx0 = x0 + round((x1 - x0) * 0.28)
        cx1 = x0 + round((x1 - x0) * 0.72)
        ys = [0]
        for i in range(1, count):
            nom = round(h * i / count)
            span_up = max(10, round(h * 0.055))
            span_dn = max(10, round(h * 0.035))
            # 先找上一行黑猫拖鞋最底端（中心 44% 宽带内深色像素 luma < 110 且显著异于灰底）
            shoe_bot = None
            for y in range(min(h - 2, nom + span_dn), max(1, nom - span_up), -1):
                rbase = y * w * 4
                dark_hits = 0
                for x in range(cx0, cx1):
                    off = rbase + x * 4
                    luma = 0.299 * buf[off] + 0.587 * buf[off + 1] + 0.114 * buf[off + 2]
                    if luma < 110 and _rgb_dist(buf[off], buf[off + 1], buf[off + 2], br, bg_g, bb) > 40.0:
                        dark_hits += 1
                if dark_hits >= 14:
                    shoe_bot = y
                    break
            # 在鞋底正下方 [shoe_bot+1, shoe_bot+20] 优先找零前景纯灰行，若呆毛紧贴鞋底则直接贴鞋底 +1 切分！
            if shoe_bot is not None:
                lo = shoe_bot + 1
                hi = min(h - 2, shoe_bot + 24)
            else:
                lo = max(1, nom - span_up)
                hi = min(h - 2, nom + span_dn)

            def row_energy_col(yy):
                rbase = yy * w * 4
                cnt = 0
                for x in range(x0, x1, 2):
                    off = rbase + x * 4
                    if _rgb_dist(buf[off], buf[off + 1], buf[off + 2], br, bg_g, bb) > 28.0:
                        cnt += 1
                return cnt

            zero_rows = [yy for yy in range(lo, hi + 1) if row_energy_col(yy) == 0]
            if zero_rows:
                best_y = zero_rows[len(zero_rows) // 2]
            elif shoe_bot is not None:
                # 呆毛与拖鞋极近时，紧贴拖鞋底缘 +1 下刀，确保呆毛完整归属下一行！
                best_y = min(h - 2, shoe_bot + 1)
            else:
                best_y = min(range(lo, hi + 1), key=lambda yy: (row_energy_col(yy), abs(yy - nom)))
            ys.append(best_y)
        ys.append(h)
        col_ys.append(ys)
    return xs, col_ys


def _clean_cell_edge_debris(qimg, *, max_debris_area=1200, edge_margin=10):
    """清除切格后紧贴底边/左右边的孤立邻格残留（如贴进鞋底缝的下一行呆毛尖），同时严密保护本角色顶部中轴的完整呆毛。"""
    img = qimg.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    buf = bytearray(img.bits()[: w * h * 4])
    seen = bytearray(w * h)
    comps = []
    for y in range(h):
        rbase = y * w
        for x in range(w):
            idx = rbase + x
            if seen[idx] or buf[idx * 4 + 3] < 16:
                continue
            comp = []
            touch_top = touch_bot = touch_side = False
            sum_x = sum_y = 0
            cq = deque([(x, y)])
            seen[idx] = 1
            while cq:
                ux, uy = cq.popleft()
                comp.append((ux, uy))
                sum_x += ux
                sum_y += uy
                if uy < edge_margin:
                    touch_top = True
                if uy >= h - edge_margin:
                    touch_bot = True
                if ux < edge_margin or ux >= w - edge_margin:
                    touch_side = True
                for nx, ny in ((ux - 1, uy), (ux + 1, uy), (ux, uy - 1), (ux, uy + 1)):
                    if 0 <= nx < w and 0 <= ny < h:
                        nidx = ny * w + nx
                        if not seen[nidx] and buf[nidx * 4 + 3] >= 16:
                            seen[nidx] = 1
                            cq.append((nx, ny))
            cx = sum_x / len(comp)
            cy = sum_y / len(comp)
            comps.append((len(comp), touch_top, touch_bot, touch_side, cx, cy, comp))
    if not comps:
        return qimg
    max_area = max(c[0] for c in comps)
    for area, touch_top, touch_bot, touch_side, cx, cy, comp in comps:
        # 保护位于顶部中轴附近（32%..68% 宽）的本格呆毛（即使与发带有 1px 断开也不误删！）
        is_own_ahoge = (not touch_bot) and (0.32 * w <= cx <= 0.68 * w) and (cy < h * 0.18) and area >= 90
        if is_own_ahoge:
            continue
        touches_edge = touch_top or touch_bot or touch_side
        if area < max_area * 0.25 and ((touches_edge and area <= max_debris_area) or area < 180):
            for ux, uy in comp:
                off = (uy * w + ux) * 4
                buf[off] = buf[off + 1] = buf[off + 2] = buf[off + 3] = 0
    out = QImage(bytes(buf), w, h, w * 4, QImage.Format_RGBA8888).copy()
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def split_grid_3x3(path, *, tol=34.0, soft_band=24.0):
    """分列自适应鞋底切分 3x3 精灵表（9 格，先行后列），下格向上微借呆毛区防削顶、上格自动净化鞋间残尖。"""
    img = QImage(str(path))
    if img.isNull():
        raise ValueError(f"无法读取图片: {path}")
    xs, col_ys = _find_grid_cuts(img, count=3)
    h_img = img.height()
    cells = []
    for r in range(3):
        for c in range(3):
            ys = col_ys[c]
            y0, y1 = ys[r], ys[r + 1]
            # 行 1/2 向上多借 22px 让略伸入上一行两鞋夹缝的呆毛顶保持 100% 完整，随后清掉左右两侧深色鞋底残片！
            borrow = 22 if r > 0 and y0 >= 22 else 0
            crop_y0 = y0 - borrow
            rect = QRect(xs[c], crop_y0, xs[c + 1] - xs[c], y1 - crop_y0)
            sub = img.copy(rect)
            cut = remove_flat_background(sub, tol=tol, soft_band=soft_band)
            if borrow > 0:
                # 仅保留顶部借来区域中轴夹缝内的浅薄荷青呆毛，清除上一行深色黑猫鞋底（luma < 125）
                rgba = cut.convertToFormat(QImage.Format_RGBA8888)
                cw, ch = rgba.width(), rgba.height()
                rbuf = bytearray(rgba.bits()[: cw * ch * 4])
                for yy in range(min(borrow + 2, ch)):
                    rbase = yy * cw * 4
                    for xx in range(cw):
                        off = rbase + xx * 4
                        if rbuf[off + 3] > 0:
                            luma = 0.299 * rbuf[off] + 0.587 * rbuf[off + 1] + 0.114 * rbuf[off + 2]
                            # 清除上一行黑猫拖鞋底或非呆毛区像素
                            if luma < 125 or xx < cw * 0.38 or xx > cw * 0.62:
                                rbuf[off] = rbuf[off + 1] = rbuf[off + 2] = rbuf[off + 3] = 0
                cut = QImage(bytes(rbuf), cw, ch, cw * 4, QImage.Format_RGBA8888).copy().convertToFormat(QImage.Format_ARGB32_Premultiplied)
            if r < 2:
                # 清除上一行两只黑猫拖鞋最底端正中夹缝里偶发粘连的下一行浅薄荷绿呆毛尖（拖鞋为深黑 luma<110，绝不误伤鞋面）
                rgba = cut.convertToFormat(QImage.Format_RGBA8888)
                cw, ch = rgba.width(), rgba.height()
                rbuf = bytearray(rgba.bits()[: cw * ch * 4])
                for yy in range(max(0, ch - 22), ch):
                    rbase = yy * cw * 4
                    for xx in range(round(cw * 0.43), round(cw * 0.57)):
                        off = rbase + xx * 4
                        if rbuf[off + 3] > 0:
                            r_c, g_c, b_c = rbuf[off], rbuf[off + 1], rbuf[off + 2]
                            luma = 0.299 * r_c + 0.587 * g_c + 0.114 * b_c
                            if luma > 130 and g_c >= r_c + 4:
                                rbuf[off] = rbuf[off + 1] = rbuf[off + 2] = rbuf[off + 3] = 0
                cut = QImage(bytes(rbuf), cw, ch, cw * 4, QImage.Format_RGBA8888).copy().convertToFormat(QImage.Format_ARGB32_Premultiplied)
            # 顺便清理底边紧贴两鞋夹缝内未与鞋相连的孤立下格呆毛残尖
            cut = _clean_cell_edge_debris(cut)
            cells.append(cut)
    return cells


def _measure_head_and_feet_anchor(qimg, bb):
    """测量单格角色的头顶中轴与双脚中心（不受两侧飞扬双马尾、球棒或沙锤宽度干扰）。"""
    img = qimg.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    buf = bytes(img.bits()[: w * h * 4])

    # 1. 头顶发带/刘海核心带：y ∈ [top + 13%*H, top + 25%*H]，取每行最长连续不透明段的中点
    y_h0 = bb.top() + round(bb.height() * 0.13)
    y_h1 = bb.top() + round(bb.height() * 0.26)
    head_mids = []
    for y in range(max(0, y_h0), min(h, y_h1 + 1)):
        rbase = y * w * 4
        best_len = 0
        best_mid = None
        run_s = -1
        for x in range(bb.left(), bb.right() + 2):
            solid = (x <= bb.right()) and (buf[rbase + x * 4 + 3] >= 120)
            if solid and run_s < 0:
                run_s = x
            elif not solid and run_s >= 0:
                rlen = x - run_s
                if rlen > best_len:
                    best_len = rlen
                    best_mid = 0.5 * (run_s + x - 1)
                run_s = -1
        if best_mid is not None and best_len >= bb.width() * 0.14:
            head_mids.append(best_mid)

    # 2. 双脚黑猫拖鞋中心带：y ∈ [bottom - 14%*H, bottom]，优先锁定深色黑猫拖鞋像素避免长马尾干扰
    y_f0 = bb.bottom() - round(bb.height() * 0.14)
    y_f1 = bb.bottom()
    dark_xs = []
    all_foot_xs = []
    for y in range(max(0, y_f0), min(h, y_f1 + 1)):
        rbase = y * w * 4
        for x in range(bb.left(), bb.right() + 1):
            off = rbase + x * 4
            if buf[off + 3] >= 160:
                all_foot_xs.append(x)
                luma = 0.299 * buf[off] + 0.587 * buf[off + 1] + 0.114 * buf[off + 2]
                if luma < 125:
                    dark_xs.append(x)

    cx_head = sorted(head_mids)[len(head_mids) // 2] if head_mids else 0.5 * (bb.left() + bb.right())
    if dark_xs:
        cx_feet = 0.5 * (min(dark_xs) + max(dark_xs))
    elif all_foot_xs:
        cx_feet = sorted(all_foot_xs)[len(all_foot_xs) // 2]
    else:
        cx_feet = cx_head
    return 0.65 * cx_head + 0.35 * cx_feet


def normalize_cells_anchored(cells, *, target_height=468, baseline=487):
    """跨帧统一尺度 + 脚底线与头/脚中轴刚性配准，确保 9 帧连续播放不缩水、不横跳、0 切边。"""
    metas = []
    for c in cells:
        bb = alpha_bbox(c)
        if bb is None:
            raise ValueError("检测到空白精灵格")
        anchor_x = _measure_head_and_feet_anchor(c, bb)
        metas.append((c, bb, anchor_x))

    # 全表统一缩放系数：按角色身高中位数对齐日常站姿身高，同时确保任意一格不触碰画布左右/顶部边缘
    heights = sorted(bb.height() for _, bb, _ in metas)
    med_h = heights[len(heights) // 2]
    scale = target_height / max(1.0, med_h)
    for _, bb, anchor_x in metas:
        left_span = max(1.0, anchor_x - bb.left())
        right_span = max(1.0, bb.right() - anchor_x)
        # 允许微小中心避让（最多 18px）以兼顾宽幅挥棒/双马尾不切边
        max_w_scale = (CELL_SIZE - 12) / max(1.0, bb.width())
        max_h_scale = (baseline - 6) / max(1.0, bb.height())
        scale = min(scale, max_w_scale, max_h_scale)
        # 若单侧甩尾超宽则微调但保持全表绝对同一比例
        if left_span * scale > 250.0 and right_span * scale > 250.0:
            scale = min(scale, 250.0 / max(left_span, right_span))

    aligned = []
    for c, bb, anchor_x in metas:
        crop = c.copy(bb)
        nw = max(1, round(bb.width() * scale))
        nh = max(1, round(bb.height() * scale))
        resized = crop.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        canvas = QImage(CELL_SIZE, CELL_SIZE, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        # 以头/脚中轴对准 x=256，仅当外延越界时夹紧至 [5, 507]
        rel_anchor = (anchor_x - bb.left()) * scale
        x = round(256.0 - rel_anchor)
        x = max(5, min(CELL_SIZE - 5 - nw, x))
        y = max(5, baseline - nh)
        with QPainter(canvas) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.drawImage(x, y, resized)
        aligned.append(canvas)
    return aligned


def normalize_cells(cells, *, shared_scale=True, target_height=TARGET_HEIGHT, baseline=FOOT_BASELINE):
    bboxes = []
    for c in cells:
        bb = alpha_bbox(c)
        if bb is None:
            raise ValueError("检测到空白精灵格")
        bboxes.append(bb)

    max_h = max(bb.height() for bb in bboxes)
    max_w = max(bb.width() for bb in bboxes)
    common_scale = min(target_height / max(1, max_h), (CELL_SIZE - 14) / max(1, max_w))

    aligned = []
    for c, bb in zip(cells, bboxes):
        crop = c.copy(bb)
        scale = common_scale if shared_scale else min(target_height / max(1, bb.height()), (CELL_SIZE - 14) / max(1, bb.width()))
        nw = max(1, round(bb.width() * scale))
        nh = max(1, round(bb.height() * scale))
        resized = crop.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        canvas = QImage(CELL_SIZE, CELL_SIZE, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        x = (CELL_SIZE - nw) // 2
        y = max(4, baseline - nh)
        with QPainter(canvas) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.drawImage(x, y, resized)
        aligned.append(canvas)
    return aligned


def make_qc_preview(frames, out_path):
    n = len(frames)
    tile = 256
    sheet = QImage(tile * n, tile * 2, QImage.Format_RGB32)
    sheet.fill(QColor(24, 28, 40))
    with QPainter(sheet) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        for row in range(2):
            for col, frame in enumerate(frames):
                x0, y0 = col * tile, row * tile
                if row == 0:
                    step = 16
                    for yy in range(0, tile, step):
                        for xx in range(0, tile, step):
                            color = QColor(232, 236, 240) if ((xx // step + yy // step) % 2 == 0) else QColor(196, 202, 210)
                            p.fillRect(x0 + xx, y0 + yy, step, step, color)
                else:
                    p.fillRect(x0, y0, tile, tile, QColor(24, 28, 44))
                p.drawImage(QRect(x0, y0, tile, tile), frame)
                by = y0 + round(FOOT_BASELINE * tile / CELL_SIZE)
                p.setPen(QPen(QColor(255, 80, 120), 1))
                p.drawLine(x0, by, x0 + tile, by)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out_path), "JPG", 92)


def build_sheet(src_path, dest_dir, names, *, qc_path=None, shared_scale=True, target_height=TARGET_HEIGHT):
    cells = split_2x2(Path(src_path))
    aligned = normalize_cells(cells, shared_scale=shared_scale, target_height=target_height)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    saved = []
    for name, frame in zip(names, aligned):
        target = dest / f"{name}.webp"
        if not frame.save(str(target), "WEBP", 92):
            target = dest / f"{name}.png"
            frame.save(str(target), "PNG")
        saved.append(target)
    if qc_path is not None:
        make_qc_preview(aligned, qc_path)
    return saved


if __name__ == "__main__":
    app = QGuiApplication.instance() or QGuiApplication([])
    src, dest, qc, raw_names = sys.argv[1:5]
    target_h = int(sys.argv[5]) if len(sys.argv) > 5 else TARGET_HEIGHT
    names = [n.strip() for n in raw_names.split(",") if n.strip()]
    out = build_sheet(src, dest, names, qc_path=qc, target_height=target_h)
    print(json.dumps({"ok": True, "files": [str(p) for p in out]}, ensure_ascii=False))

"""构建居家睡衣皮肤「真·分层 2D 骨骼」透明部件图集与 rig.json 标定配置。

输出目录：assets/skins/pajama/rig/
包含部件：
  - head_open / head_blink / head_talk / head_happy / head_pout / head_wink（纯头部，无后方双马尾）
  - body（独立蕾丝睡衣躯干+小脖子+短裤+双臂）
  - left_hair / right_hair（独立波浪双马尾，用于 4 节链式物理弯曲）
  - left_foot / right_foot（独立小腿+短袜+立体小黑猫拖鞋，用于迈步与凌空摆动）
  - glove_left / glove_right（独立蝴蝶结粉红拳击手套，用于 60fps 连续骨骼拳击样板）
"""
from collections import deque
import json
import math
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_pajama_skin import alpha_bbox, remove_flat_background


def _save_webp(img: QImage, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not img.save(str(path), "WEBP", 95):
        raise RuntimeError(f"保存失败: {path}")


def _crop_tight(img: QImage, pad: int = 4) -> tuple[QImage, QRect]:
    bb = alpha_bbox(img, threshold=12)
    if bb is None:
        raise ValueError("空白图层")
    x0 = max(0, bb.left() - pad)
    y0 = max(0, bb.top() - pad)
    x1 = min(img.width() - 1, bb.right() + pad)
    y1 = min(img.height() - 1, bb.bottom() + pad)
    rect = QRect(x0, y0, x1 - x0 + 1, y1 - y0 + 1)
    return img.copy(rect), rect


def _strip_twintails_from_head(cell_img: QImage) -> QImage:
    """从 rig_heads_sheet 单格中沿发箍与耳边鬓发精准剥离后方双马尾，保留纯净圆润头部。"""
    w, h = cell_img.width(), cell_img.height()
    # 先整体去背，得到透明画布上的头+双马尾
    clean = remove_flat_background(cell_img).convertToFormat(QImage.Format_ARGB32)

    # 在归一化 [0..512] 坐标系上精确定义纯头部保留多边形（紧贴云朵发箍外缘、太阳穴、耳边碎发与圆下巴）
    # 坐标对照 grid_rig_head0.jpg（每格 32px）：
    #   呆毛顶 y=14, 发箍外侧最宽 x=162..350 (y=96..160), 鬓发下尖 x=178..336 (y=248), 下巴底 y=256
    sx, sy = w / 512.0, h / 512.0
    # 严格紧贴云朵发箍外弧与两侧耳边贴脸鬓发，绝不带入两侧双马尾发根青色尖角
    pts = [
        (216, 10), (298, 10),         # 呆毛与头顶蝴蝶结上方
        (316, 62), (334, 96),         # 右上发箍内收贴弧
        (345, 134), (344, 178),       # 右侧发箍末端与右耳外沿
        (336, 220), (316, 256),       # 右脸颊与右鬓发尖
        (256, 260),                   # 下巴底部中心
        (196, 256), (176, 220),       # 左鬓发尖与左脸颊
        (168, 178), (167, 134),       # 左耳外沿与左侧发箍末端
        (178, 96), (196, 62),         # 左上发箍内收贴弧
    ]
    clip = QPainterPath(QPointF(pts[0][0] * sx, pts[0][1] * sy))
    for px, py in pts[1:]:
        clip.lineTo(px * sx, py * sy)
    clip.closeSubpath()

    # 用柔和抗锯齿遮罩裁出头部（同时把左右紧贴发箍外侧被带入的极小独立青发角岛清理掉）
    out = QImage(w, h, QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    with QPainter(out) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setClipPath(clip)
        p.drawImage(0, 0, clean)

    # 仅保留面积最大的主连通块（头部本体），自动剔除边缘可能误切残留的小碎块
    visited = bytearray(w * h)
    best_comp = []
    comps = []
    for y in range(0, h, 1):
        for x in range(0, w, 1):
            idx = y * w + x
            if visited[idx] or out.pixelColor(x, y).alpha() < 12:
                continue
            comp = []
            q = deque([(x, y)])
            visited[idx] = 1
            while q:
                cx, cy = q.popleft()
                comp.append((cx, cy))
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < w and 0 <= ny < h:
                        nidx = ny * w + nx
                        if not visited[nidx] and out.pixelColor(nx, ny).alpha() >= 12:
                            visited[nidx] = 1
                            q.append((nx, ny))
            comps.append(comp)
            if len(comp) > len(best_comp):
                best_comp = comp

    for comp in comps:
        if comp is best_comp:
            continue
        # 保留主头部附近的呆毛（若与头顶有 1px 微断）或其他面积 > 800 且位于上方的头饰，删掉两侧外沿小碎块
        xs = [p[0] for p in comp]
        ys = [p[1] for p in comp]
        if len(comp) < 400 or min(xs) < 170 * sx or max(xs) > 342 * sx or max(ys) > 258 * sy:
            for cx, cy in comp:
                out.setPixelColor(cx, cy, QColor(0, 0, 0, 0))
    return out


def build_pajama_rig(scratch_dir: Path, rig_dir: Path) -> dict:
    heads_src = QImage(str(scratch_dir / "rig_heads_sheet.png"))
    parts_src = QImage(str(scratch_dir / "rig_parts_sheet.png"))
    if heads_src.isNull() or parts_src.isNull():
        raise FileNotFoundError("缺少 rig_heads_sheet.png 或 rig_parts_sheet.png")

    rig_dir.mkdir(parents=True, exist_ok=True)

    # 1. 剥离并统一裁剪 6 颗纯头部（共享同一包围盒保证睁眼/眨眼/张嘴/眯眼笑/鼓腮/Wink 0.0px 抖动！）
    hw, hh = heads_src.width() // 2, heads_src.height() // 2
    head_quads = (
        ("head_open", heads_src, QRect(0, 0, hw - 2, hh - 2)),
        ("head_blink", heads_src, QRect(hw + 2, 0, heads_src.width() - hw - 2, hh - 2)),
        ("head_talk", heads_src, QRect(0, hh + 2, hw - 2, heads_src.height() - hh - 2)),
        ("head_happy", heads_src, QRect(hw + 2, hh + 2, heads_src.width() - hw - 2, heads_src.height() - hh - 2)),
    )
    raw_heads = {name: _strip_twintails_from_head(src.copy(r)) for name, src, r in head_quads}

    boxing_parts_path = scratch_dir / "rig_boxing_parts.png"
    if boxing_parts_path.is_file():
        bp = QImage(str(boxing_parts_path))
        bw, bh = bp.width() // 2, bp.height() // 2
        raw_heads["head_pout"] = _strip_twintails_from_head(bp.copy(0, 0, bw - 2, bh - 2))
        raw_heads["head_wink"] = _strip_twintails_from_head(bp.copy(bw + 2, 0, bp.width() - bw - 2, bh - 2))
        # 从下半两格直接去背并紧裁出完整独立的樱花粉蝴蝶结拳击手套（带白色蕾丝腕环！）
        glove_l_clean = remove_flat_background(bp.copy(0, bh + 2, bw - 2, bp.height() - bh - 2))
        glove_r_clean = remove_flat_background(bp.copy(bw + 2, bh + 2, bp.width() - bw - 2, bp.height() - bh - 2))
        glove_l, _ = _crop_tight(glove_l_clean, pad=4)
        glove_r, _ = _crop_tight(glove_r_clean, pad=4)
        _save_webp(glove_l, rig_dir / "glove_left.webp")
        _save_webp(glove_r, rig_dir / "glove_right.webp")

    props_cfg: dict[str, str] = {
        "glove_left": "glove_left.webp",
        "glove_right": "glove_right.webp",
    }

    gaming_parts_path = scratch_dir / "rig_gaming_parts.png"
    if gaming_parts_path.is_file():
        gp = QImage(str(gaming_parts_path))
        gw_mid = gp.width() // 2
        g_body_clean = remove_flat_background(gp.copy(0, 0, gw_mid - 4, gp.height()))
        g_hands_clean = remove_flat_background(gp.copy(gw_mid + 4, 0, gp.width() - gw_mid - 4, gp.height()))
        g_body_img, _ = _crop_tight(g_body_clean, pad=4)
        g_hands_img, _ = _crop_tight(g_hands_clean, pad=4)
        # 清理手柄左右袖口外上方极细的旧袖轮廓残丝（保留完整蕾丝袖口与手部）
        ghw, ghh = g_hands_img.width(), g_hands_img.height()
        g_hands_img = g_hands_img.convertToFormat(QImage.Format_ARGB32)
        for py in range(int(ghh * 0.24)):
            for px in range(ghw):
                if px < int(ghw * 0.16) or px > int(ghw * 0.84):
                    g_hands_img.setPixelColor(px, py, QColor(0, 0, 0, 0))
        g_hands_img, _ = _crop_tight(g_hands_img, pad=4)
        _save_webp(g_body_img, rig_dir / "gaming_body.webp")
        _save_webp(g_hands_img, rig_dir / "gaming_hands.webp")
        props_cfg["gaming_body"] = "gaming_body.webp"
        props_cfg["gaming_hands"] = "gaming_hands.webp"

    sleeves_path = scratch_dir / "rig_sleeves_sheet.png"
    if sleeves_path.is_file():
        sp = QImage(str(sleeves_path))
        sh_mid = sp.height() // 2
        sl_clean = remove_flat_background(sp.copy(0, 0, sp.width(), sh_mid - 4))
        sr_clean = remove_flat_background(sp.copy(0, sh_mid + 4, sp.width(), sp.height() - sh_mid - 4))
        sl_img, _ = _crop_tight(sl_clean, pad=4)
        sr_img, _ = _crop_tight(sr_clean, pad=4)
        _save_webp(sl_img, rig_dir / "sleeve_left.webp")
        _save_webp(sr_img, rig_dir / "sleeve_right.webp")
        props_cfg["sleeve_left"] = "sleeve_left.webp"
        props_cfg["sleeve_right"] = "sleeve_right.webp"

    # 完整一体手绘「打游戏」双弯袖+双手+手柄前景层（彻底替代两段拼装弯袖，0 穿模 0 重叠描边！）
    gaming_arms_path = scratch_dir / "rig_gaming_arms_pad.png"
    if gaming_arms_path.is_file():
        gap_clean = remove_flat_background(QImage(str(gaming_arms_path)))
        gap_img, _ = _crop_tight(gap_clean, pad=4)
        _save_webp(gap_img, rig_dir / "gaming_arms_pad.webp")
        props_cfg["gaming_arms_pad"] = "gaming_arms_pad.webp"

    # 原版 hand_fan.py 同款「打拳击」6 阶等长守恒短萌一体手绘替换臂（长袖+蕾丝袖口+蝴蝶结拳套一体绘制，永绝穿模与手臂伸长！）
    boxing_v2_path = scratch_dir / "rig_boxing_arms_v2.png"
    boxing_cels_path = boxing_v2_path if boxing_v2_path.is_file() else (scratch_dir / "rig_boxing_arms_cels.png")
    if boxing_cels_path.is_file():
        bc = QImage(str(boxing_cels_path))
        cw, ch = bc.width() // 3, bc.height() // 2
        if boxing_cels_path == boxing_v2_path:
            # v2 无文字净图，严格按 00(抱架) -> 01(蓄力) -> 02(25%) -> 03(50%) -> 04(75%) -> 05(100%) 排布
            cel_order = (
                ("boxing_arm_00", 0, 0),
                ("boxing_arm_01", 1, 0),
                ("boxing_arm_02", 2, 0),
                ("boxing_arm_03", 0, 1),
                ("boxing_arm_04", 1, 1),
                ("boxing_arm_05", 2, 1),
            )
            y_frac = 0.96
        else:
            cel_order = (
                ("boxing_arm_00", 1, 0),
                ("boxing_arm_01", 0, 0),
                ("boxing_arm_02", 2, 0),
                ("boxing_arm_03", 0, 1),
                ("boxing_arm_04", 1, 1),
                ("boxing_arm_05", 2, 1),
            )
            y_frac = 0.78
        for name, col, row in cel_order:
            cell = bc.copy(col * cw + 6, row * ch + 4, cw - 12, int(ch * y_frac))
            clean = remove_flat_background(cell)
            cropped, _ = _crop_tight(clean, pad=4)
            _save_webp(cropped, rig_dir / f"{name}.webp")
            props_cfg[name] = f"{name}.webp"

    # 「打 DJ 搓盘」真分层 2K 配件（按纯白空隙自动投影定位，0 切边 0 串格！）
    dj_parts_path = scratch_dir / "rig_dj_parts.png"
    if dj_parts_path.is_file():
        dp = QImage(str(dj_parts_path)).convertToFormat(QImage.Format_ARGB32)
        dw_s, dh_s = dp.width(), dp.height()

        def _find_nonwhite_spans(y0: int, y1: int) -> list[tuple[int, int]]:
            spans: list[tuple[int, int]] = []
            in_span, start_x = False, 0
            for x in range(dw_s):
                has_ink = False
                for y in range(y0, y1, 2):
                    c = dp.pixelColor(x, y)
                    if c.red() < 242 or c.green() < 242 or c.blue() < 242:
                        has_ink = True
                        break
                if has_ink and not in_span:
                    start_x, in_span = x, True
                elif not has_ink and in_span:
                    if x - start_x > 20:
                        spans.append((start_x, x - 1))
                    in_span = False
            if in_span and dw_s - start_x > 20:
                spans.append((start_x, dw_s - 1))
            return spans

        empty_rows = [
            y for y in range(int(dh_s * 0.35), int(dh_s * 0.65))
            if not any(
                (c := dp.pixelColor(x, y)) and (c.red() < 242 or c.green() < 242 or c.blue() < 242)
                for x in range(0, dw_s, 3)
            )
        ]
        y_split = (min(empty_rows) + max(empty_rows)) // 2 if empty_rows else dh_s // 2
        top_spans = _find_nonwhite_spans(0, y_split)
        bot_spans = _find_nonwhite_spans(y_split, dh_s)
        dj_boxes: list[tuple[str, QRect]] = []
        if len(top_spans) >= 3 and len(bot_spans) >= 2:
            for name, (x0, x1) in zip(("dj_deck", "dj_glasses", "dj_arm_scratch"), top_spans[:3]):
                pad_x = 10
                rx0 = max(0, x0 - pad_x)
                rx1 = min(dw_s - 1, x1 + pad_x)
                dj_boxes.append((name, QRect(rx0, 0, rx1 - rx0 + 1, y_split)))
            for name, (x0, x1) in zip(("dj_arm_lift", "dj_arm_cheer"), bot_spans[:2]):
                pad_x = 10
                rx0 = max(0, x0 - pad_x)
                rx1 = min(dw_s - 1, x1 + pad_x)
                dj_boxes.append((name, QRect(rx0, y_split, rx1 - rx0 + 1, dh_s - y_split)))
        for name, rect in dj_boxes:
            cell = dp.copy(rect)
            clean = remove_flat_background(cell)
            # 星星墨镜镜片采用原画同款清透梦幻粉紫水晶质感（~78% 柔紫滤镜，保留闪亮星形反光且避免下方黑睫毛显脏！）
            if name == "dj_glasses":
                clean = clean.convertToFormat(QImage.Format_ARGB32)
                gw_g, gh_g = clean.width(), clean.height()
                for gy in range(gh_g):
                    for gx in range(gw_g):
                        c = clean.pixelColor(gx, gy)
                        if c.alpha() > 20:
                            lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
                            if lum > 175 and (c.blue() - c.green()) > 5:
                                clean.setPixelColor(gx, gy, QColor(c.red(), c.green(), c.blue(), round(c.alpha() * 0.78)))
            cropped, _ = _crop_tight(clean, pad=4)
            _save_webp(cropped, rig_dir / f"{name}.webp")
            props_cfg[name] = f"{name}.webp"

    # 6 阶统一短萌胖袖连续 DJ 右臂序列（dj_arm_00..05：贴盘→微抬→胸侧→耳侧听拍→扬手→胖袖指天！）
    dj_6step_path = scratch_dir / "rig_dj_arms_6step.png"
    if dj_6step_path.is_file():
        d6 = QImage(str(dj_6step_path)).convertToFormat(QImage.Format_ARGB32)
        w6, h6 = d6.width(), d6.height()

        def _find_spans_6(y0: int, y1: int) -> list[tuple[int, int]]:
            spans: list[tuple[int, int]] = []
            in_s, sx = False, 0
            for x in range(w6):
                has_ink = any(
                    (c := d6.pixelColor(x, y)) and (c.red() < 242 or c.green() < 242 or c.blue() < 242)
                    for y in range(y0, y1, 2)
                )
                if has_ink and not in_s:
                    sx, in_s = x, True
                elif not has_ink and in_s:
                    if x - sx > 24:
                        spans.append((sx, x - 1))
                    in_s = False
            if in_s and w6 - sx > 24:
                spans.append((sx, w6 - 1))
            return spans

        empty_r6 = [
            y for y in range(int(h6 * 0.38), int(h6 * 0.62))
            if not any(
                (c := d6.pixelColor(x, y)) and (c.red() < 242 or c.green() < 242 or c.blue() < 242)
                for x in range(0, w6, 3)
            )
        ]
        y_mid6 = (min(empty_r6) + max(empty_r6)) // 2 if empty_r6 else h6 // 2
        top6 = _find_spans_6(0, y_mid6)
        bot6 = _find_spans_6(y_mid6, h6)
        if len(top6) >= 3 and len(bot6) >= 3:
            rects6 = [
                ("dj_arm_00", top6[0], 0, y_mid6),
                ("dj_arm_01", top6[1], 0, y_mid6),
                ("dj_arm_02", top6[2], 0, y_mid6),
                ("dj_arm_03", bot6[0], y_mid6, h6),
                ("dj_arm_04", bot6[1], y_mid6, h6),
                ("dj_arm_05", bot6[2], y_mid6, h6),
            ]
            for name, (x0, x1), ry0, ry1 in rects6:
                rx0, rx1 = max(0, x0 - 10), min(w6 - 1, x1 + 10)
                clean = remove_flat_background(d6.copy(QRect(rx0, ry0, rx1 - rx0 + 1, ry1 - ry0)))
                cropped, _ = _crop_tight(clean, pad=4)
                _save_webp(cropped, rig_dir / f"{name}.webp")
                props_cfg[name] = f"{name}.webp"

    def _strip_small_text_islands(img: QImage, min_area: int = 1600) -> QImage:
        """剔除面积小于 min_area 的孤立黑色标签字母连通块，完整保留手臂与细小吊坠/筷子/饭团。"""
        src = img.convertToFormat(QImage.Format_ARGB32)
        w, h = src.width(), src.height()
        visited = bytearray(w * h)
        keep = bytearray(w * h)
        for y in range(h):
            row_off = y * w
            for x in range(w):
                idx = row_off + x
                if visited[idx] or src.pixelColor(x, y).alpha() <= 16:
                    continue
                stack = [(x, y)]
                visited[idx] = 1
                comp = []
                dark_cnt = 0
                while stack:
                    cx, cy = stack.pop()
                    comp.append((cx, cy))
                    c = src.pixelColor(cx, cy)
                    if c.red() < 75 and c.green() < 75 and c.blue() < 75:
                        dark_cnt += 1
                    for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                        if 0 <= nx < w and 0 <= ny < h:
                            nidx = ny * w + nx
                            if not visited[nidx] and src.pixelColor(nx, ny).alpha() > 16:
                                visited[nidx] = 1
                                stack.append((nx, ny))
                # 保留大面积主部件，以及非纯黑的彩色配件（如薄荷小星星吊坠）；纯黑小字块与串格碎边一律清除！
                is_black_text = (len(comp) < min_area) and (dark_cnt > len(comp) * 0.45)
                if not is_black_text and len(comp) >= 120:
                    for px, py in comp:
                        keep[py * w + px] = 1
        out = QImage(w, h, QImage.Format_ARGB32)
        out.fill(Qt.transparent)
        for y in range(h):
            row_off = y * w
            for x in range(w):
                if keep[row_off + x]:
                    out.setPixelColor(x, y, src.pixelColor(x, y))
        return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)

    def _keep_largest_component(img: QImage) -> QImage:
        """保留单格中面积最大的主连通域（彻底清除相邻格溢出切线边缘的孤立串格碎角！）。"""
        src = img.convertToFormat(QImage.Format_ARGB32)
        w, h = src.width(), src.height()
        visited = bytearray(w * h)
        best: list[tuple[int, int]] = []
        for y in range(h):
            for x in range(w):
                idx = y * w + x
                if visited[idx] or src.pixelColor(x, y).alpha() <= 16:
                    continue
                stack = [(x, y)]
                visited[idx] = 1
                comp = []
                while stack:
                    cx, cy = stack.pop()
                    comp.append((cx, cy))
                    for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                        if 0 <= nx < w and 0 <= ny < h:
                            nidx = ny * w + nx
                            if not visited[nidx] and src.pixelColor(nx, ny).alpha() > 16:
                                visited[nidx] = 1
                                stack.append((nx, ny))
                if len(comp) > len(best):
                    best = comp
        out = QImage(w, h, QImage.Format_ARGB32)
        out.fill(Qt.transparent)
        for px, py in best:
            out.setPixelColor(px, py, src.pixelColor(px, py))
        return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)

    def _extract_6cell_action_sheet(
        filename: str,
        names: tuple[str, ...],
        *,
        flip_names: tuple[str, ...] = (),
        largest_only: bool = False,
    ) -> None:
        sheet_path = scratch_dir / filename
        if not sheet_path.is_file():
            return
        sh = QImage(str(sheet_path)).convertToFormat(QImage.Format_ARGB32)
        sw, sh_h = sh.width(), sh.height()
        cw, ch = sw // 3, sh_h // 2
        for idx, name in enumerate(names):
            col, row = idx % 3, idx // 3
            cell = sh.copy(QRect(col * cw + 4, row * ch + 2, cw - 8, ch - 4))
            clean = remove_flat_background(cell)
            clean = _keep_largest_component(clean) if largest_only else _strip_small_text_islands(clean)
            cropped, _ = _crop_tight(clean, pad=4)
            if name in flip_names:
                cropped = cropped.flipped(Qt.Horizontal) if hasattr(cropped, "flipped") else cropped.mirrored(True, False)
            _save_webp(cropped, rig_dir / f"{name}.webp")
            props_cfg[name] = f"{name}.webp"

    # 「拿麦唱歌」6 格真分层手臂（一体持麦左臂 + 5 阶统一胖袖右臂，sing_r_00 镜像对齐右臂胸前捧麦）
    _extract_6cell_action_sheet(
        "rig_singing_parts.png",
        ("sing_arm_mic", "sing_r_00", "sing_r_01", "sing_r_02", "sing_r_03", "sing_r_04"),
        flip_names=("sing_r_00",),
    )
    # 「干饭时间」6 格真分层配件（右臂稳托薄荷小黑猫米饭碗 + 5 阶筷子夹饭/喂嘴/空筷回落左臂）
    _extract_6cell_action_sheet(
        "rig_eating_parts.png",
        ("eat_arm_bowl", "eat_chop_00", "eat_chop_01", "eat_chop_02", "eat_chop_03", "eat_chop_04"),
        flip_names=("eat_arm_bowl",),
    )

    # MV 九宫格剩余 4 大核心动作（全部复用统一去字去白底 6 格切分器！）
    # 1. 「摇铃鼓」：tamb_l_00 胸前方便拍鼓，tamb_l_01/02 水平镜像朝左上空中高举摇铃（1:1 复刻 MV 左中格）；右臂 3 阶镜像向左拍鼓
    _extract_6cell_action_sheet(
        "rig_tambourine_parts.png",
        ("tamb_l_00", "tamb_l_01", "tamb_l_02", "tamb_r_00", "tamb_r_01", "tamb_r_02"),
        flip_names=("tamb_l_01", "tamb_l_02", "tamb_r_00", "tamb_r_01", "tamb_r_02"),
    )
    # 2. 「摇双沙锤」：左臂 3 阶薄荷青黄星沙锤（齐朝左）+ 右臂 3 阶樱花粉薄荷星沙锤（齐朝右）
    _extract_6cell_action_sheet(
        "rig_maracas_parts.png",
        ("mara_l_00", "mara_l_01", "mara_l_02", "mara_r_00", "mara_r_01", "mara_r_02"),
        flip_names=("mara_l_00", "mara_l_02"),
    )
    # 3. 「挥棒球棍」：6 阶一体双胖袖共握粉紫薄荷星纹棒球棍（启用 largest_only 彻底清除相邻格切边棒头碎屑！）
    _extract_6cell_action_sheet(
        "rig_baseball_parts.png",
        ("bat_00", "bat_02", "bat_03", "bat_01", "bat_04", "bat_05"),
        largest_only=True,
    )
    # 4. 「怀抱撸黑猫」：Cell 1/2 采用并集包围盒同步裁切 + 镜像，保证小黑猫睁眼↔幸福眯眼呼噜 0.00px 抖动！
    pet_cat_path = scratch_dir / "rig_pet_cat_parts.png"
    if pet_cat_path.is_file():
        pc = QImage(str(pet_cat_path)).convertToFormat(QImage.Format_ARGB32)
        pcw, pch = pc.width() // 3, pc.height() // 2
        raw_cat_open = _strip_small_text_islands(remove_flat_background(pc.copy(QRect(4, 2, pcw - 8, pch - 4))))
        raw_cat_happy = _strip_small_text_islands(remove_flat_background(pc.copy(QRect(pcw + 4, 2, pcw - 8, pch - 4))))
        bb_open = alpha_bbox(raw_cat_open, threshold=12)
        bb_happy = alpha_bbox(raw_cat_happy, threshold=12)
        union_cat = bb_open.united(bb_happy).adjusted(-4, -4, 4, 4).intersected(QRect(0, 0, raw_cat_open.width(), raw_cat_open.height()))
        for cname, raw_im in (("cat_hug_open", raw_cat_open), ("cat_hug_happy", raw_cat_happy)):
            crop = raw_im.copy(union_cat)
            crop = crop.flipped(Qt.Horizontal) if hasattr(crop, "flipped") else crop.mirrored(True, False)
            _save_webp(crop, rig_dir / f"{cname}.webp")
            props_cfg[cname] = f"{cname}.webp"
        for pname, col, row in (("cat_pet_00", 2, 0), ("cat_pet_01", 0, 1), ("cat_pet_02", 1, 1), ("cat_pet_03", 2, 1)):
            cell = pc.copy(QRect(col * pcw + 4, row * pch + 2, pcw - 8, pch - 4))
            clean = _strip_small_text_islands(remove_flat_background(cell))
            cropped, _ = _crop_tight(clean, pad=4)
            _save_webp(cropped, rig_dir / f"{pname}.webp")
            props_cfg[pname] = f"{pname}.webp"

    # 计算 6 颗纯头部的并集包围盒（保证全部表情切换 0.00px 漂移）
    union_bb = None
    for img in raw_heads.values():
        bb = alpha_bbox(img, threshold=12)
        union_bb = bb if union_bb is None else union_bb.united(bb)
    union_bb = union_bb.adjusted(-4, -4, 4, 4).intersected(QRect(0, 0, hw - 2, hh - 2))
    heads = {name: img.copy(union_bb) for name, img in raw_heads.items()}

    for name, img in heads.items():
        _save_webp(img, rig_dir / f"{name}.webp")

    # 2. 切分并去背 body、left_hair、right_hair、left_foot、right_foot
    pw, ph = parts_src.width() // 2, parts_src.height() // 2
    body_clean = remove_flat_background(parts_src.copy(0, 0, pw - 2, ph - 2))
    body_img, _ = _crop_tight(body_clean, pad=4)
    _save_webp(body_img, rig_dir / "body.webp")

    # 右上格含一对完全隔离的左/右波浪双马尾
    hairs_cell = remove_flat_background(parts_src.copy(pw + 2, 0, parts_src.width() - pw - 2, ph - 2))
    hw_mid = hairs_cell.width() // 2
    left_hair_img, _ = _crop_tight(hairs_cell.copy(0, 0, hw_mid, hairs_cell.height()), pad=4)
    right_hair_img, _ = _crop_tight(hairs_cell.copy(hw_mid, 0, hairs_cell.width() - hw_mid, hairs_cell.height()), pad=4)
    _save_webp(left_hair_img, rig_dir / "left_hair.webp")
    _save_webp(right_hair_img, rig_dir / "right_hair.webp")

    # 右下格含一对宽间距独立小腿与毛绒小黑猫拖鞋
    legs_cell = remove_flat_background(parts_src.copy(pw + 2, ph + 2, parts_src.width() - pw - 2, parts_src.height() - ph - 2))
    lw_mid = legs_cell.width() // 2
    left_foot_img, _ = _crop_tight(legs_cell.copy(0, 0, lw_mid, legs_cell.height()), pad=4)
    right_foot_img, _ = _crop_tight(legs_cell.copy(lw_mid, 0, legs_cell.width() - lw_mid, legs_cell.height()), pad=4)
    _save_webp(left_foot_img, rig_dir / "left_foot.webp")
    _save_webp(right_foot_img, rig_dir / "right_foot.webp")

    # 3. 精确标定 512x512 骨骼拼装几何（与原版花间汉服 480px 身高 & v2_base_sheet 黄金比例严丝合缝对齐！）
    #    参考 v2_base_sheet (478px, y=12..489)：
    #      - 头部（含呆毛）: y=12..250，高=238px，按原图宽高比自适应宽度并水平居中 x=256
    #      - 躯干（含小脖子到短裤蕾丝底边）: 颈顶藏于下巴后 y=224，底边至 y=400，高=176px，居中 x=256
    #      - 双腿（大腿顶藏于短裤后 y=370，拖鞋脚底严丝合缝踩在 y=490）: 高=120px，左右对称
    #      - 双马尾（顶部发根稳锚在发箍耳后 y=82，波浪垂至 y=474）: 高=392px
    def _fit_box(img: QImage, cx: float, top_y: float, target_h: float) -> list[float]:
        ratio = img.width() / max(1, img.height())
        w = target_h * ratio
        return [round(cx - w * 0.5, 2), round(top_y, 2), round(w, 2), round(target_h, 2)]

    head_box = _fit_box(heads["head_open"], 256.0, 12.0, 240.0)
    body_box = _fit_box(body_img, 256.0, 222.0, 178.0)

    lh_h = 396.0
    lh_w = round(lh_h * left_hair_img.width() / max(1, left_hair_img.height()) * 1.06, 2)
    rh_w = round(lh_h * right_hair_img.width() / max(1, right_hair_img.height()) * 1.06, 2)
    # 遵循原版 rig.json 规范，pivot_y 严格为 0.0（整条双马尾位于旋转轴下方，急拖甩尾绝不反翘露发根！）
    lh_pivot = [0.80, 0.0]
    rh_pivot = [0.20, 0.0]
    left_hair_box = [round(176.0 - lh_w * lh_pivot[0], 2), round(78.0, 2), lh_w, lh_h]
    right_hair_box = [round(336.0 - rh_w * rh_pivot[0], 2), round(78.0, 2), rh_w, lh_h]

    foot_h = 134.0
    lf_w = round(foot_h * left_foot_img.width() / max(1, left_foot_img.height()), 2)
    rf_w = round(foot_h * right_foot_img.width() / max(1, right_foot_img.height()), 2)
    # 拖鞋底严丝合缝踩在 y=490，大腿顶多藏 12px 进短裤荷叶边内，走路与拎起踢腿绝不露缝
    left_foot_box = [round(231.0 - lf_w * 0.5, 2), round(490.0 - foot_h, 2), lf_w, foot_h]
    right_foot_box = [round(281.0 - rf_w * 0.5, 2), round(490.0 - foot_h, 2), rf_w, foot_h]

    config = {
        "coordinate_system": "512px square; target is [x, y, width, height]",
        "parts": {
            "head_open": {"image": "head_open.webp", "target": head_box},
            "head_blink": {"image": "head_blink.webp", "target": head_box},
            "head_talk": {"image": "head_talk.webp", "target": head_box},
            "head_happy": {"image": "head_happy.webp", "target": head_box},
            "head_pout": {"image": "head_pout.webp", "target": head_box},
            "head_wink": {"image": "head_wink.webp", "target": head_box},
            "body": {"image": "body.webp", "target": body_box},
            "left_hair": {"image": "left_hair.webp", "target": left_hair_box, "pivot": lh_pivot},
            "right_hair": {"image": "right_hair.webp", "target": right_hair_box, "pivot": rh_pivot},
            "left_foot": {"image": "left_foot.webp", "target": left_foot_box},
            "right_foot": {"image": "right_foot.webp", "target": right_foot_box},
        },
        "props": props_cfg,
    }
    (rig_dir / "rig.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. 导出拆件一览图 + 拼装对照图（对比 v2_base 定妆照）做 100% 肉眼质检！
    part_list = [
        ("head_open", heads["head_open"]),
        ("head_pout", heads.get("head_pout", heads["head_open"])),
        ("head_wink", heads.get("head_wink", heads["head_happy"])),
        ("body", body_img),
        ("left_hair", left_hair_img),
        ("right_hair", right_hair_img),
        ("left_foot", left_foot_img),
        ("right_foot", right_foot_img),
    ]
    tile = 220
    qc_parts = QImage(tile * 4, tile * 2, QImage.Format_RGB32)
    qc_parts.fill(QColor(235, 238, 244))
    with QPainter(qc_parts) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        for i, (_, im) in enumerate(part_list):
            ox, oy = (i % 4) * tile, (i // 4) * tile
            p.fillRect(ox + 2, oy + 2, tile - 4, tile - 4, QColor(30, 34, 48) if i % 2 == 1 else QColor(244, 246, 250))
            sc = min((tile - 16) / max(1, im.width()), (tile - 16) / max(1, im.height()))
            dw, dh = im.width() * sc, im.height() * sc
            p.drawImage(QRectF(ox + (tile - dw) / 2, oy + (tile - dh) / 2, dw, dh), im)
    qc_parts.save(str(scratch_dir / "qc_pajama_rig_parts.jpg"), "JPEG", 92)

    # 拼装后与原定妆照并排比对
    assembled = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
    assembled.fill(Qt.transparent)
    with QPainter(assembled) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        for key in ("left_hair", "right_hair", "left_foot", "right_foot", "body", "head_open"):
            im = QImage(str(rig_dir / config["parts"][key]["image"]))
            p.drawImage(QRectF(*config["parts"][key]["target"]), im)
    ref_base = QImage(str(ROOT / "assets" / "skins" / "pajama" / "base" / "idle_open.webp"))
    comp = QImage(1024, 512, QImage.Format_RGB32)
    with QPainter(comp) as p:
        p.fillRect(0, 0, 512, 512, QColor(244, 246, 250))
        p.fillRect(512, 0, 512, 512, QColor(240, 242, 248))
        p.drawImage(0, 0, ref_base)
        p.drawImage(512, 0, assembled)
        p.setPen(QColor(255, 80, 120, 150))
        p.drawLine(0, 490, 1024, 490)
    comp.save(str(scratch_dir / "qc_pajama_rig_compare.jpg"), "JPEG", 92)
    return config


if __name__ == "__main__":
    _app = QGuiApplication([])
    scratch = Path(sys.argv[1])
    rig_out = Path(sys.argv[2])
    cfg = build_pajama_rig(scratch, rig_out)
    print("Built pajama rig with parts:", list(cfg["parts"].keys()))

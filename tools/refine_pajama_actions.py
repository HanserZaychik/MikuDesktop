"""精修居家睡衣皮肤动作帧（消除镜像穿帮、对齐重心步幅并合成中间过渡帧）。

仅依赖 PySide6.QtGui，无须 Pillow/NumPy，所有合成结果均输出棋盘格与深底双重质检预览图。
"""
import argparse
import math
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath


def _load(path: Path) -> QImage:
    img = QImage(str(path))
    if img.isNull():
        raise FileNotFoundError(f"无法读取图像: {path}")
    return img.convertToFormat(QImage.Format_ARGB32)


def _save_webp(img: QImage, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not img.save(str(path), "WEBP", 95):
        raise RuntimeError(f"保存 WebP 失败: {path}")


def _shift_image(img: QImage, dx: float, dy: float = 0.0) -> QImage:
    out = QImage(img.width(), img.height(), QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    with QPainter(out) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.drawImage(QPointF(dx, dy), img)
    return out


def _head_center_x(img: QImage, y0: int = 50, y1: int = 220) -> float:
    total = 0.0
    count = 0
    for y in range(y0, y1, 2):
        for x in range(120, 392, 2):
            if img.pixelColor(x, y).alpha() > 40:
                total += x
                count += 1
    return total / count if count else 256.0


def _foot_bottom_y(img: QImage) -> int:
    for y in range(img.height() - 1, 360, -1):
        for x in range(80, 432, 2):
            if img.pixelColor(x, y).alpha() > 40:
                return y
    return 491


def _align_bottom(img: QImage, target_bottom: int = 491) -> QImage:
    cur = _foot_bottom_y(img)
    if cur == target_bottom:
        return img
    return _shift_image(img, 0.0, float(target_bottom - cur))


def _is_pink_glove(c: QColor) -> bool:
    """识别拳击手套的亮粉红主色像素。"""
    if c.alpha() < 80:
        return False
    r, g, b = c.red(), c.green(), c.blue()
    # 粉红手套高 R、较低 G、偏高 B（与皮肤的 R>G>B 明显区分：手套 R-G >= 48 且 B >= G+10）
    return r >= 150 and (r - g) >= 48 and (b - g) >= 8


def _extract_glove_layer(img: QImage, roi: QRect) -> QImage:
    """从指定 ROI 精准提取粉红拳击手套及其紧贴的 5px 深色外描边，生成干净前景层。"""
    w, h = img.width(), img.height()
    x0, y0 = max(0, roi.left()), max(0, roi.top())
    x1, y1 = min(w - 1, roi.right()), min(h - 1, roi.bottom())

    seed = set()
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            if _is_pink_glove(img.pixelColor(x, y)):
                seed.add((x, y))

    # 向外扩张 6px 囊括手套闭合深紫描边（仅吸收较暗描边或同色系抗锯齿像素，不吃入白色睡衣/皮肤）
    mask = set(seed)
    frontier = set(seed)
    for step in range(6):
        nxt = set()
        for cx, cy in frontier:
            for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                if nx < x0 or nx > x1 or ny < y0 or ny > y1 or (nx, ny) in mask:
                    continue
                c = img.pixelColor(nx, ny)
                if c.alpha() < 20:
                    continue
                r, g, b = c.red(), c.green(), c.blue()
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                # 吸收深紫描边 (lum < 135) 或粉紫过渡像素
                if lum < 138 or _is_pink_glove(c) or (step <= 2 and (r - g) >= 24 and b >= g):
                    mask.add((nx, ny))
                    nxt.add((nx, ny))
        frontier = nxt

    out = QImage(w, h, QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    for x, y in mask:
        out.setPixelColor(x, y, img.pixelColor(x, y))
    return out


def _blend_ellipse_patch(base: QImage, donor: QImage, cx: float, cy: float, rx: float, ry: float, feather: float = 0.22) -> QImage:
    """以羽化椭圆蒙版将 donor 局部无缝融合到 base 上。"""
    out = base.copy()
    x0 = max(0, int(cx - rx - 2))
    x1 = min(base.width() - 1, int(cx + rx + 2))
    y0 = max(0, int(cy - ry - 2))
    y1 = min(base.height() - 1, int(cy + ry + 2))
    inner = max(0.01, 1.0 - feather)
    for y in range(y0, y1 + 1):
        dy = (y - cy) / ry
        dy2 = dy * dy
        for x in range(x0, x1 + 1):
            dx = (x - cx) / rx
            d = math.sqrt(dx * dx + dy2)
            if d >= 1.0:
                continue
            t = 1.0 if d <= inner else max(0.0, min(1.0, (1.0 - d) / feather))
            # 平滑 smoothstep 羽化
            w_d = t * t * (3.0 - 2.0 * t)
            cb = out.pixelColor(x, y)
            cd = donor.pixelColor(x, y)
            if cd.alpha() == 0 and cb.alpha() == 0:
                continue
            r = int(round(cb.red() * (1.0 - w_d) + cd.red() * w_d))
            g = int(round(cb.green() * (1.0 - w_d) + cd.green() * w_d))
            b = int(round(cb.blue() * (1.0 - w_d) + cd.blue() * w_d))
            a = int(round(cb.alpha() * (1.0 - w_d) + cd.alpha() * w_d))
            out.setPixelColor(x, y, QColor(r, g, b, a))
    return out


def _make_qc_sheet(frames: list[QImage], out_path: Path) -> None:
    """导出棋盘格 + 深底双重质检预览图（带红线脚底基准与中心垂线）。"""
    n = len(frames)
    tile = 256
    sheet = QImage(tile * n, tile * 2, QImage.Format_RGB32)
    with QPainter(sheet) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        # 上半棋盘格，下半深色背景
        cell = 16
        for y in range(0, tile, cell):
            for x in range(0, tile * n, cell):
                odd = ((x // cell) + (y // cell)) % 2 == 1
                p.fillRect(x, y, cell, cell, QColor(214, 218, 224) if odd else QColor(242, 244, 248))
        p.fillRect(0, tile, tile * n, tile, QColor(24, 28, 42))
        for i, f in enumerate(frames):
            ox = i * tile
            p.drawImage(QRectF(ox, 0, tile, tile), f)
            p.drawImage(QRectF(ox, tile, tile, tile), f)
            # 画中心垂线与脚底基线检查对齐度
            p.setPen(QColor(255, 80, 120, 120))
            p.drawLine(ox + tile // 2, 0, ox + tile // 2, tile * 2)
        p.setPen(QColor(255, 80, 120, 180))
        by = int(round(492 * tile / 512))
        p.drawLine(0, by, tile * n, by)
        p.drawLine(0, tile + by, tile * n, tile + by)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out_path), "JPEG", 92)


def refine_gaming(gaming_dir: Path, qc_dir: Path) -> list[Path]:
    """重构打游戏 6 帧：同表情支持双态搓手柄，彻底消除抽风变脸。

    帧表：
      00: 平静专注 + 手柄姿态 A（左稳）
      01: 平静专注 + 手柄姿态 B（右抬）
      02: 紧张微张嘴 + 手柄姿态 A（左稳）
      03: 紧张微张嘴 + 手柄姿态 B（右抬）
      04: 激动大笑 + 手柄姿态 B（连招爆发）
      05: 通关眯眼笑 + 手柄姿态 A（开心庆祝）
    """
    # 读取原始 4 帧（如已扩展为 6 帧则保留备份逻辑，这里首次从 00..03 备份读取）
    backup_dir = qc_dir / "orig_gaming"
    if not (backup_dir / "00.webp").is_file():
        backup_dir.mkdir(parents=True, exist_ok=True)
        for i in range(4):
            src = _load(gaming_dir / f"0{i}.webp")
            _save_webp(src, backup_dir / f"0{i}.webp")

    g0 = _load(backup_dir / "00.webp")  # 平静 + 姿态 A
    g1 = _load(backup_dir / "01.webp")  # 微张嘴 + 姿态 B
    g2 = _load(backup_dir / "02.webp")  # 激动大笑 + 姿态 B
    g3 = _load(backup_dir / "03.webp")  # 眯眼笑 + 姿态 A

    # 脸部精确区域：中心 (255, 214)，半轴 (54, 42)，覆盖双眼+脸颊+嘴巴，不触及刘海和衣领
    calm_pose_b = _blend_ellipse_patch(g1, g0, cx=255.0, cy=214.0, rx=52.0, ry=40.0, feather=0.22)
    tense_pose_a = _blend_ellipse_patch(g0, g1, cx=255.0, cy=214.0, rx=52.0, ry=40.0, feather=0.22)

    frames = [g0, calm_pose_b, tense_pose_a, g1, g2, g3]
    out_paths = []
    for idx, frame in enumerate(frames):
        p = gaming_dir / f"{idx:02d}.webp"
        _save_webp(frame, p)
        out_paths.append(p)
    _make_qc_sheet(frames, qc_dir / "qc_gaming_refined.jpg")
    return out_paths


def _flip_h(img: QImage) -> QImage:
    if hasattr(img, "flipped"):
        return img.flipped(Qt.Horizontal)
    return img.mirrored(True, False)


def refine_boxing(boxing_dir: Path, qc_dir: Path) -> list[Path]:
    """重构打拳击 6 帧：统一马步重心、消除镜像发卡/口袋穿帮，并合成左右半程出拳过渡帧。

    帧表：
      00: 抱拳稳扎马步（Guard）
      01: 左拳半伸过渡（Left Mid，干净无重影）
      02: 左直拳完全出击（Left Full，重心微向左压，俏皮眨眼）
      03: 抱拳蓄力微沉（Guard Crouch，保持同马步不缩脚）
      04: 右拳半伸过渡（Right Mid，发卡与胸袋保持正向在右，干净无重影）
      05: 右直拳完全出击（Right Full，对称马步，发卡与胸袋保持正向在右，元气笑脸）
    """
    backup_dir = qc_dir / "orig_boxing"
    if not (backup_dir / "00.webp").is_file():
        backup_dir.mkdir(parents=True, exist_ok=True)
        for i in range(4):
            src = _load(boxing_dir / f"0{i}.webp")
            _save_webp(src, backup_dir / f"0{i}.webp")

    b0 = _align_bottom(_load(backup_dir / "00.webp"))  # 抱拳基准（head_cx≈255.8, foot_span=148）
    b1_raw = _align_bottom(_load(backup_dir / "01.webp"))  # 左拳出击（head_cx≈261.0, foot_span=154）
    b3_raw = _align_bottom(_load(backup_dir / "03.webp"))  # 原镜像右拳（含开心张嘴五官）

    # 1. 校准 02（左直拳）：让头部微向左压重心至 x=254（与 00 的 256 仅差 -2px，发力自然）
    dx_b1 = 254.0 - _head_center_x(b1_raw)
    left_full = _align_bottom(_shift_image(b1_raw, dx_b1, 0.0))

    # 2. 合成 05（零穿帮零重影对称右直拳）：
    mirrored_full = _flip_h(left_full)
    dx_m = 258.0 - _head_center_x(mirrored_full)
    mirrored_full = _align_bottom(_shift_image(mirrored_full, dx_m, 0.0))

    right_jab_glove = _extract_glove_layer(mirrored_full, QRect(298, 192, 134, 94))
    left_guard_glove = _extract_glove_layer(mirrored_full, QRect(158, 202, 104, 106))

    # 正向头部+双马尾（右移 2px 匹配右出拳重心）+ 还原回正向的开心张嘴五官
    b0_right = _shift_image(b0, 2.0, 0.0)
    b3_unflipped = _flip_h(b3_raw)
    dx_face = _head_center_x(b0_right) - _head_center_x(b3_unflipped)
    b3_face_aligned = _shift_image(b3_unflipped, dx_face, -3.0)
    happy_head = _blend_ellipse_patch(b0_right, b3_face_aligned, cx=258.0, cy=188.0, rx=52.0, ry=38.0, feather=0.22)

    # 彻底清空 mirrored_full 的所有旧头部和两侧旧双马尾，保留躯干+对称马步+完整右伸手臂袖口
    right_body = mirrored_full.copy()
    with QPainter(right_body) as p:
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.fillRect(QRectF(0.0, 0.0, 512.0, 224.0), Qt.transparent)
        # 清理左侧旧双马尾（左防御臂外缘在 x>=166）
        p.fillRect(QRectF(0.0, 200.0, 166.0, 140.0), Qt.transparent)
        # 清理右侧旧双马尾与腋下残留孤点（右伸直拳的拳套+袖口占 y=200..288, x=300..406）
        p.fillRect(QRectF(406.0, 200.0, 106.0, 140.0), Qt.transparent)
        p.fillRect(QRectF(328.0, 286.0, 184.0, 64.0), Qt.transparent)
        # 清理下巴两侧残留的镜像小碎发
        p.fillRect(QRectF(166.0, 220.0, 28.0, 26.0), Qt.transparent)

    # 构造干净胸片：仅取 b0_right 的纯衣身与猫耳口袋，剔除任何可能混入的粉红拳套像素
    chest_donor = QImage(512, 512, QImage.Format_ARGB32)
    chest_donor.fill(Qt.transparent)
    for y in range(266, 372):
        for x in range(224, 314):
            c = b0_right.pixelColor(x, y)
            if c.alpha() > 0 and not _is_pink_glove(c):
                # 剔除拳套紧邻的底部深描边（位于 y < 292 且 x > 282）
                if y < 294 and x > 286 and (0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()) < 140:
                    continue
                chest_donor.setPixelColor(x, y, c)

    # 组合五层：正向完整头与双马尾（底后层）-> 对称躯干与马步 -> 纯净正向猫耳口袋胸片 -> 正向脸 -> 前景双拳套
    right_full = QImage(512, 512, QImage.Format_ARGB32)
    right_full.fill(Qt.transparent)
    with QPainter(right_full) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        # Layer 1: 正向双马尾后景（WindingFill 防止重叠矩形被异或掏空，完整覆盖头顶与双马尾）
        p.save()
        twintail_clip = QPainterPath()
        twintail_clip.setFillRule(Qt.WindingFill)
        twintail_clip.addRect(QRectF(40.0, 20.0, 432.0, 212.0))
        twintail_clip.addRect(QRectF(40.0, 220.0, 140.0, 84.0))
        twintail_clip.addRect(QRectF(338.0, 220.0, 134.0, 84.0))
        p.setClipPath(twintail_clip)
        p.drawImage(0, 0, happy_head)
        p.restore()

        # Layer 2: 对称马步躯干与右伸衣袖
        p.drawImage(0, 0, right_body)

        # Layer 3: 纯净正向睡衣前襟与右侧猫耳口袋（已剔除拳套粉边）
        p.drawImage(0, 0, chest_donor)

        # Layer 4: 正向头部脸蛋（覆盖领口交界处确保下巴轮廓锐利）
        face_clip = QPainterPath()
        face_clip.addEllipse(QPointF(258.0, 142.0), 96.0, 96.0)
        p.save()
        p.setClipPath(face_clip)
        p.drawImage(0, 0, happy_head)
        p.restore()

        # Layer 5: 最顶层画回纯净前景双拳套（自然遮挡下巴边、胸口与右双马尾）
        p.drawImage(0, 0, left_guard_glove)
        p.drawImage(0, 0, right_jab_glove)

    # 3. 合成 03（抱拳蓄力微沉）：保持 b0 脚底与马步 100% 锁定，上半身微压 5px、双拳略收紧
    guard_crouch = QImage(512, 512, QImage.Format_ARGB32)
    guard_crouch.fill(Qt.transparent)
    with QPainter(guard_crouch) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(0.0, 384.0, 512.0, 128.0), b0, QRectF(0.0, 384.0, 512.0, 128.0))
        p.drawImage(QRectF(-3.5, 9.0, 519.0, 378.0), b0, QRectF(0.0, 0.0, 512.0, 388.0))

    # 4. 合成 01（左拳半伸过渡）与 04（右拳半伸过渡）：
    #    用 left_full / right_full 的干净出拳衣袖躯干为底，但将伸出拳套向内回缩一半（无双拳重影！）
    left_jab_glove = _extract_glove_layer(left_full, QRect(96, 192, 126, 110))
    left_mid_bg = _shift_image(b0, -1.0, 0.0)
    # 先用 left_full 左侧肩袖区域盖掉 b0 胸前原左拳套（避免双拳重影！），再把左拳套放在半伸位置
    left_mid = left_mid_bg.copy()
    with QPainter(left_mid) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        # 取 left_full 的左胸与伸出左袖口覆盖原左拳套及袖口外沿，避免双拳重影
        p.save()
        patch = QPainterPath()
        patch.addRoundedRect(QRectF(150.0, 204.0, 96.0, 114.0), 20.0, 20.0)
        p.setClipPath(patch)
        p.drawImage(0, 0, left_full)
        p.restore()
        # 压回完整下巴边缘避免裁口
        p.save()
        chin = QPainterPath()
        chin.addEllipse(QPointF(255.0, 168.0), 74.0, 62.0)
        p.setClipPath(chin)
        p.drawImage(0, 0, left_mid_bg)
        p.restore()
        # 在半程位置干净绘制实体左拳套，零虚影！
        p.save()
        p.translate(182.0, 244.0)
        p.rotate(-4.0)
        p.scale(0.97, 0.99)
        p.translate(-160.0, -242.0)
        p.drawImage(0, 0, left_jab_glove)
        p.restore()

    right_mid_bg = _shift_image(b0, 1.0, 0.0)
    right_mid = right_mid_bg.copy()
    with QPainter(right_mid) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.save()
        patch = QPainterPath()
        patch.addRoundedRect(QRectF(266.0, 204.0, 96.0, 114.0), 20.0, 20.0)
        p.setClipPath(patch)
        p.drawImage(0, 0, right_full)
        p.restore()
        p.save()
        chin = QPainterPath()
        chin.addEllipse(QPointF(257.0, 168.0), 74.0, 62.0)
        p.setClipPath(chin)
        p.drawImage(0, 0, right_mid_bg)
        p.restore()
        # 在半程位置干净绘制实体右拳套，零虚影！
        p.save()
        p.translate(330.0, 244.0)
        p.rotate(4.0)
        p.scale(0.97, 0.99)
        p.translate(-352.0, -242.0)
        p.drawImage(0, 0, right_jab_glove)
        p.restore()

    frames = [b0, left_mid, left_full, guard_crouch, right_mid, right_full]
    out_paths = []
    for idx, frame in enumerate(frames):
        p = boxing_dir / f"{idx:02d}.webp"
        _save_webp(frame, p)
        out_paths.append(p)
    _make_qc_sheet(frames, qc_dir / "qc_boxing_refined.jpg")
    return out_paths


def main() -> int:
    parser = argparse.ArgumentParser(description="精修居家睡衣皮肤动作帧并生成质检图")
    parser.add_argument("--assets", default="assets/skins/pajama/actions", help="动作资产根目录")
    parser.add_argument("--qc-dir", required=True, help="质检预览输出目录")
    args = parser.parse_args()

    _app = QGuiApplication([])
    root = Path(args.assets)
    qc = Path(args.qc_dir)
    g = refine_gaming(root / "gaming", qc)
    b = refine_boxing(root / "boxing", qc)
    print(f"Refined gaming ({len(g)} frames) and boxing ({len(b)} frames). QC saved to {qc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

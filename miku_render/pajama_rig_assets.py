# -*- coding: utf-8 -*-
"""居家睡衣 2D 骨骼持续面部资产预处理与惰性贴图构造 Mixin。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from miku_render.pajama_springs import _smoothstep


class PajamaRigAssetsMixin:
    """承载居家睡衣 2D 骨骼的持续面部局部资产预烘焙与惰性躯干/衣领遮片构造。"""

    if TYPE_CHECKING:
        parts: dict[str, QImage]

    _eye_cheek_rgb: tuple[tuple[int, int, int], tuple[int, int, int]]
    brow_skin: QPainterPath
    eye_assets: list[dict[str, Any]]
    mouth_bounds: tuple[float, float, float, float]
    mouth_neutral: QImage
    mouth_open: QImage
    mouth_happy: QImage
    mouth_skin: QImage
    touch_smile_mouth: QImage
    surprise_mouth: QImage
    pout_base: QImage
    pout_cheeks: list[tuple[QRectF, QImage, int]]
    cheek_top: float
    cheek_glow: QImage

    # ==================== 高速图像预烘焙（QPainter / 字节批处理） ====================

    @staticmethod
    def _build_collar_overlay(torso: QImage, cut_ratio: float) -> QImage:
        """提取蕾丝大圆领前景遮片：QPainter 渐变 DestinationIn 合成，耗时 <1ms 且与逐像素输出视觉一致。"""
        if torso.isNull() or torso.width() <= 0 or torso.height() <= 0:
            return QImage()
        w, h = torso.width(), torso.height()
        cut_y = int(h * cut_ratio)
        fade_h = max(8, int(h * 0.08))
        out = torso.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied).copy()
        grad = QLinearGradient(0.0, float(cut_y), 0.0, float(cut_y + fade_h))
        grad.setColorAt(0.0, QColor(255, 255, 255, 255))
        grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        with QPainter(out) as p:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.fillRect(0, 0, w, h, grad)
        return out

    @staticmethod
    def _make_eye_feather_mask(ew: int, eh: int) -> QImage:
        """构造 48x48 四周线性羽化遮罩（水平 6px、垂直 5px），供闭眼/笑眼贴片复用。"""
        mask = QImage(ew, eh, QImage.Format.Format_ARGB32_Premultiplied)
        mask.fill(Qt.GlobalColor.transparent)
        h_grad = QLinearGradient(0.0, 0.0, float(ew), 0.0)
        fx = min(0.49, 6.0 / max(1.0, float(ew)))
        h_grad.setColorAt(0.0, QColor(255, 255, 255, 0))
        h_grad.setColorAt(fx, QColor(255, 255, 255, 255))
        h_grad.setColorAt(1.0 - fx, QColor(255, 255, 255, 255))
        h_grad.setColorAt(1.0, QColor(255, 255, 255, 0))

        v_grad = QLinearGradient(0.0, 0.0, 0.0, float(eh))
        fy_top = min(0.49, 5.0 / max(1.0, float(eh)))
        fy_bot = min(0.49, 6.0 / max(1.0, float(eh)))
        v_grad.setColorAt(0.0, QColor(255, 255, 255, 0))
        v_grad.setColorAt(fy_top, QColor(255, 255, 255, 255))
        v_grad.setColorAt(1.0 - fy_bot, QColor(255, 255, 255, 255))
        v_grad.setColorAt(1.0, QColor(255, 255, 255, 0))

        with QPainter(mask) as p:
            p.fillRect(0, 0, ew, eh, h_grad)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.fillRect(0, 0, ew, eh, v_grad)
        return mask

    @staticmethod
    def _build_eye_skin_patch(
        opened_pm: QImage,
        top_rgb: tuple[int, int, int],
        bot_rgb: tuple[int, int, int],
    ) -> QImage:
        """用 QPainter 垂直线性渐变 + 椭圆径向羽化合成纯眼睑皮肤底板，消除 Python 逐像素循环。"""
        ew, eh = opened_pm.width(), opened_pm.height()
        fill = QImage(ew, eh, QImage.Format.Format_ARGB32_Premultiplied)
        fill.fill(Qt.GlobalColor.transparent)
        v_grad = QLinearGradient(0.0, 5.0, 0.0, float(max(6, eh - 6)))
        v_grad.setColorAt(0.0, QColor(top_rgb[0], top_rgb[1], top_rgb[2], 255))
        v_grad.setColorAt(1.0, QColor(bot_rgb[0], bot_rgb[1], bot_rgb[2], 255))

        cx_e, cy_e = ew * 0.5, eh * 0.54
        rx_e, ry_e = ew * 0.46, eh * 0.44
        r_grad = QRadialGradient(QPointF(0.0, 0.0), 1.0)
        r_grad.setColorAt(0.0, QColor(255, 255, 255, 255))
        r_grad.setColorAt(0.66, QColor(255, 255, 255, 255))
        for stop in (0.74, 0.83, 0.92, 1.0):
            alpha = round((1.0 - _smoothstep(0.66, 1.0, stop)) * 255.0)
            r_grad.setColorAt(stop, QColor(255, 255, 255, alpha))

        with QPainter(fill) as p:
            p.fillRect(0, 0, ew, eh, v_grad)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.translate(cx_e, cy_e)
            p.scale(rx_e, ry_e)
            p.fillRect(QRectF(-2.0, -2.0, 4.0, 4.0), r_grad)

        skin = opened_pm.copy()
        with QPainter(skin) as p:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            p.drawImage(0, 0, fill)
        return skin

    @staticmethod
    def _extract_eye_bangs(opened_argb: QImage, open_line: list[float]) -> QImage:
        """基于字节流批处理提取眼睑上方青绿色空气刘海发丝（零 QColor 逐像素构造）。"""
        ew, eh = opened_argb.width(), opened_argb.height()
        src = bytes(opened_argb.constBits())
        bpl = opened_argb.bytesPerLine()
        out_buf = bytearray(ew * eh * 4)
        max_py = min(eh, int(max(open_line) * eh))
        lash_ys = [v * eh - 1.5 for v in open_line]
        for py in range(max_py):
            src_row = py * bpl
            dst_row = py * ew * 4
            for px in range(ew):
                limit_y = lash_ys[px]
                if py >= limit_y:
                    continue
                off = src_row + px * 4
                b = src[off]
                g = src[off + 1]
                r = src[off + 2]
                a = src[off + 3]
                if a > 30 and g > 145 and g >= r + 4 and b >= r + 2:
                    fade_b = (limit_y - py) / 4.0
                    if fade_b > 1.0:
                        fade_b = 1.0
                    doff = dst_row + px * 4
                    out_buf[doff] = b
                    out_buf[doff + 1] = g
                    out_buf[doff + 2] = r
                    out_buf[doff + 3] = int(a * fade_b + 0.5)
        img = QImage(bytes(out_buf), ew, eh, ew * 4, QImage.Format.Format_ARGB32)
        return img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    @staticmethod
    def _build_mouth_skin(mouth_neutral: QImage) -> QImage:
        """从嘴部上下真实皮肤字节流线性插值构造无嘴唇纯皮肤底层。"""
        mw, mh = mouth_neutral.width(), mouth_neutral.height()
        src = bytes(mouth_neutral.constBits())
        bpl = mouth_neutral.bytesPerLine()
        top_row_off = 2 * bpl
        bot_row_off = max(0, mh - 3) * bpl
        top_cols = [
            (src[top_row_off + x * 4], src[top_row_off + x * 4 + 1], src[top_row_off + x * 4 + 2])
            for x in range(mw)
        ]
        bot_cols = [
            (src[bot_row_off + x * 4], src[bot_row_off + x * 4 + 1], src[bot_row_off + x * 4 + 2])
            for x in range(mw)
        ]
        out_buf = bytearray(mw * mh * 4)
        denom = float(max(1, mh - 1))
        for py in range(mh):
            k = py / denom
            inv_k = 1.0 - k
            dst_row = py * mw * 4
            for px in range(mw):
                tb, tg, tr = top_cols[px]
                bb, bg, br = bot_cols[px]
                doff = dst_row + px * 4
                out_buf[doff] = int(tb * inv_k + bb * k + 0.5)
                out_buf[doff + 1] = int(tg * inv_k + bg * k + 0.5)
                out_buf[doff + 2] = int(tr * inv_k + br * k + 0.5)
                out_buf[doff + 3] = 255
        img = QImage(bytes(out_buf), mw, mh, mw * 4, QImage.Format.Format_ARGB32)
        return img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    @staticmethod
    def _build_brow_skin_path(head_pm: QImage) -> QPainterPath:
        """从 head_open 额眉区按字节流提取非刘海暴露皮肤路径，保证睡衣微眉始终藏于青绿刘海之后。"""
        argb = head_pm.convertToFormat(QImage.Format.Format_ARGB32)
        w, h = argb.width(), argb.height()
        src = bytes(argb.constBits())
        bpl = argb.bytesPerLine()
        path = QPainterPath()
        y0, y1 = max(0, 136), min(h, 159)
        x0, x1 = max(0, 36), min(w, 150)
        for py in range(y0, y1):
            row_off = py * bpl
            start: int | None = None
            for px in range(x0, x1):
                off = row_off + px * 4
                b = src[off]
                g = src[off + 1]
                r = src[off + 2]
                a = src[off + 3]
                is_bangs = g > r + 4 and b > r
                exposed = a > 120 and not is_bangs
                if exposed and start is None:
                    start = px
                elif not exposed and start is not None:
                    path.addRect(float(start), float(py), float(px - start), 1.0)
                    start = None
            if start is not None:
                path.addRect(float(start), float(py), float(x1 - start), 1.0)
        return path

    def _init_continuous_face_assets(self) -> None:
        head_pm = self.parts["head_open"]
        blink_pm = self.parts["head_blink"]
        talk_pm = self.parts["head_talk"]
        happy_pm = self.parts["head_happy"]
        hw, hh = head_pm.width(), head_pm.height()  # 186 x 244

        c_nose = head_pm.pixelColor(93, 176)
        skin_top_rgb = (
            min(255, round(c_nose.red() * 1.005)),
            min(255, round(c_nose.green() * 1.01)),
            min(255, round(c_nose.blue() * 1.01)),
        )
        c_cheek_l = head_pm.pixelColor(56, 196)
        c_cheek_r = head_pm.pixelColor(130, 196)
        self._eye_cheek_rgb = (
            (c_cheek_l.red(), c_cheek_l.green(), c_cheek_l.blue()),
            (c_cheek_r.red(), c_cheek_r.green(), c_cheek_r.blue()),
        )
        self.brow_skin = self._build_brow_skin_path(head_pm)
        eye_rects = (
            (32, 152, 48, 48, False, c_cheek_l),
            (106, 152, 48, 48, True, c_cheek_r),
        )
        feather_mask = self._make_eye_feather_mask(48, 48)
        self.eye_assets = []
        for x0, y0, ew, eh, is_right, c_cheek in eye_rects:
            bounds = (x0 / hw, y0 / hh, ew / hw, eh / hh)
            opened_pm = head_pm.copy(x0, y0, ew, eh)
            opened_argb = opened_pm.convertToFormat(QImage.Format.Format_ARGB32)
            closed_pm = blink_pm.copy(x0, y0, ew, eh)
            happy_pm_patch = happy_pm.copy(x0, max(0, y0 - 5), ew, eh)

            open_line: list[float] = []
            closed_line: list[float] = []
            happy_line: list[float] = []
            cx_norm = 0.46 if not is_right else 0.54
            inv_ew = 1.0 / max(1, ew - 1)
            for px in range(ew):
                u = (px * inv_ew - cx_norm) / 0.42
                u2 = min(1.35, u * u)
                open_line.append(0.21 + 0.125 * u2)
                closed_line.append(0.765 - 0.082 * u2)
                happy_line.append(0.568 + 0.132 * u2)

            top_rgb = (
                round(skin_top_rgb[0] * 0.85 + c_cheek.red() * 0.15),
                round(skin_top_rgb[1] * 0.85 + c_cheek.green() * 0.15),
                round(skin_top_rgb[2] * 0.85 + c_cheek.blue() * 0.15),
            )
            bot_rgb = (
                round(c_cheek.red() * 0.68 + skin_top_rgb[0] * 0.32),
                round(c_cheek.green() * 0.68 + skin_top_rgb[1] * 0.32),
                round(c_cheek.blue() * 0.68 + skin_top_rgb[2] * 0.32),
            )

            skin_pm = self._build_eye_skin_patch(opened_pm, top_rgb, bot_rgb)
            bangs_pm = self._extract_eye_bangs(opened_argb, open_line)

            def _feather_eye(patch_pm: QImage, _opened: QImage = opened_pm) -> QImage:
                masked = patch_pm.copy()
                with QPainter(masked) as mp:
                    mp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                    mp.drawImage(0, 0, feather_mask)
                res = _opened.copy()
                with QPainter(res) as rp:
                    rp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
                    rp.drawImage(0, 0, masked)
                return res

            self.eye_assets.append({
                "bounds": bounds,
                "is_right": is_right,
                "opened": opened_pm,
                "closed": _feather_eye(closed_pm),
                "happy": _feather_eye(happy_pm_patch),
                "skin": skin_pm,
                "bangs": bangs_pm,
                "open_line": tuple(open_line),
                "closed_line": tuple(closed_line),
                "happy_line": tuple(happy_line),
            })

        # 2. 精确嘴部连续动画资产
        mx, my, mw, mh = 73, 198, 40, 28
        self.mouth_bounds = (mx / hw, my / hh, mw / hw, mh / hh)
        self.mouth_neutral = head_pm.copy(mx, my, mw, mh).convertToFormat(QImage.Format.Format_ARGB32)
        self.mouth_open = talk_pm.copy(mx, my - 4, mw, mh)
        self.mouth_happy = happy_pm.copy(mx, my - 5, mw, mh)
        self.mouth_skin = self._build_mouth_skin(self.mouth_neutral)
        self.touch_smile_mouth = self._build_vector_mouth(self.mouth_skin, kind="smile")
        self.surprise_mouth = self._build_vector_mouth(self.mouth_skin, kind="surprise")

        # 3. 局部 5x6 鼓腮变形资产
        self.pout_base = head_pm.copy()
        self.pout_cheeks = []
        self.cheek_top = 0.72
        erase = QPainter(self.pout_base)
        erase.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        for u0, side in ((0.16, -1), (0.58, 1)):
            tile = QRect(round(u0 * hw), round(self.cheek_top * hh), round(0.26 * hw), round(0.18 * hh))
            self.pout_cheeks.append((QRectF(tile), head_pm.copy(tile), side))
            erase.fillRect(tile.adjusted(2, 2, -2, -2), Qt.GlobalColor.transparent)
        erase.end()

        # 4. 暖粉水彩腮红光晕
        self.cheek_glow = QImage(64, 36, QImage.Format.Format_ARGB32_Premultiplied)
        self.cheek_glow.fill(Qt.GlobalColor.transparent)
        with QPainter(self.cheek_glow) as gp:
            gp.scale(64, 36)
            wash = QRadialGradient(QPointF(0.5, 0.5), 0.5)
            wash.setColorAt(0.0, QColor(238, 134, 132, 115))
            wash.setColorAt(0.55, QColor(246, 158, 150, 65))
            wash.setColorAt(1.0, QColor(250, 180, 168, 0))
            gp.fillRect(QRectF(0.0, 0.0, 1.0, 1.0), wash)

    @staticmethod
    def _build_vector_mouth(skin: QImage, kind: str) -> QImage:
        patch = skin.copy()
        with QPainter(patch) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(patch.width(), patch.height())
            pen = QPen(
                QColor("#a06568"),
                0.042,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            p.setPen(pen)
            if kind == "surprise":
                p.setBrush(QColor("#d98f8c"))
                p.drawEllipse(QRectF(0.39, 0.30, 0.22, 0.36))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#f1b3ae"))
                p.drawEllipse(QRectF(0.44, 0.49, 0.12, 0.11))
            else:
                path = QPainterPath(QPointF(0.28, 0.44))
                path.cubicTo(0.40, 0.62, 0.60, 0.62, 0.72, 0.43)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path)
        return patch

    @staticmethod
    def _build_armless_torso(body: QImage) -> QImage:
        w, h = body.width(), body.height()
        clip = QPainterPath(QPointF(w * 0.28, 0.0))
        clip.lineTo(w * 0.72, 0.0)
        clip.lineTo(w * 0.725, h * 0.24)
        clip.quadTo(w * 0.755, h * 0.48, w * 0.765, h * 0.78)
        clip.lineTo(w * 0.765, h)
        clip.lineTo(w * 0.235, h)
        clip.lineTo(w * 0.235, h * 0.78)
        clip.quadTo(w * 0.245, h * 0.48, w * 0.275, h * 0.24)
        clip.closeSubpath()

        out = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(Qt.GlobalColor.transparent)
        with QPainter(out) as p:
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            p.setClipPath(clip)
            p.drawImage(0, 0, body)
        return out


__all__ = ("PajamaRigAssetsMixin",)

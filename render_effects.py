"""轻量共享桌面渲染光影助手：接触投影（Contact Shadow AO）与四时段非滤镜感方向性边缘轮廓微光引擎。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import math
import threading

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QRadialGradient, QTransform


_SHADOW_TLS = threading.local()
_RIM_MAX_DIM = 256
_RIM_BUFFER_CAP = 12


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_rgb(c0: tuple[int, int, int], c1: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(round(_clamp(_lerp(c0[0], c1[0], t), 0.0, 255.0))),
        int(round(_clamp(_lerp(c0[1], c1[1], t), 0.0, 255.0))),
        int(round(_clamp(_lerp(c0[2], c1[2], t), 0.0, 255.0))),
    )


def _normalize_dir(dx: float, dy: float) -> tuple[float, float]:
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return (0.0, -1.0)
    return (dx / length, dy / length)


@dataclass(frozen=True)
class DaylightProfile:
    """四时段非滤镜感昼夜光影配置：仅驱动方向性边缘轮廓微光与动态色温接触影，严禁污染面部肤色。"""

    period: str
    bucket: int
    enabled: bool
    rim_dir_x: float
    rim_dir_y: float
    rim_color: tuple[int, int, int]
    rim_accent: tuple[int, int, int]
    rim_opacity: float
    rim_width_px: float
    shadow_offset_x: float
    shadow_scale_x: float
    shadow_rgb: tuple[int, int, int]
    shadow_opacity_mul: float
    night_ambient_glow: float

    def cache_key(self) -> tuple:
        """返回轻量可哈希缓存签名，供各渲染器脏帧跳过复用（同 10 分钟分桶 0.00ms 命中）。"""
        if not self.enabled:
            return (False,)
        return (
            True,
            self.period,
            int(self.bucket),
            round(self.rim_dir_x, 3),
            round(self.rim_dir_y, 3),
            self.rim_color,
            self.rim_accent,
            round(self.rim_opacity, 3),
            round(self.rim_width_px, 2),
            round(self.shadow_offset_x, 3),
            round(self.shadow_scale_x, 3),
            self.shadow_rgb,
            round(self.shadow_opacity_mul, 3),
            round(self.night_ambient_glow, 3),
        )

    def for_lamp_active(self) -> DaylightProfile:
        """晚间书桌暖金台灯点亮时的无缝让位配置：停用冷月光，切为极克制书桌暖金侧微光与暖褐影。"""
        if not self.enabled:
            return self
        lx, ly = _normalize_dir(-0.82, -0.57)
        warm_op = _clamp(min(0.13, max(0.10, self.rim_opacity * 0.48)), 0.10, 0.14)
        return DaylightProfile(
            period=self.period,
            bucket=self.bucket,
            enabled=True,
            rim_dir_x=lx,
            rim_dir_y=ly,
            rim_color=(255, 218, 152),
            rim_accent=(255, 236, 196),
            rim_opacity=warm_op,
            rim_width_px=1.9,
            shadow_offset_x=0.08,
            shadow_scale_x=1.03,
            shadow_rgb=(50, 38, 32),
            shadow_opacity_mul=0.98,
            night_ambient_glow=0.0,
        )


@dataclass(frozen=True)
class _AnchorSpec:
    rim_dir_x: float
    rim_dir_y: float
    rim_color: tuple[int, int, int]
    rim_accent: tuple[int, int, int]
    rim_opacity: float
    rim_width_px: float
    shadow_offset_x: float
    shadow_scale_x: float
    shadow_rgb: tuple[int, int, int]
    shadow_opacity_mul: float
    night_ambient_glow: float


# 四时段核心美学锚点：方向性受光、克制不透明度、影向随光照反侧微偏
_DAYLIGHT_ANCHORS: dict[str, _AnchorSpec] = {
    # 清晨 (05:00-09:00, 峰值 07:00)：左上暖香槟桃金晨光 + 右偏斜长青暖灰影
    "dawn": _AnchorSpec(
        rim_dir_x=-0.78,
        rim_dir_y=-0.62,
        rim_color=(255, 224, 186),
        rim_accent=(255, 240, 220),
        rim_opacity=0.19,
        rim_width_px=1.9,
        shadow_offset_x=0.12,
        shadow_scale_x=1.08,
        shadow_rgb=(34, 46, 46),
        shadow_opacity_mul=0.94,
        night_ambient_glow=0.0,
    ),
    # 午后 (09:00-17:00, 峰值 13:00)：正上微偏右清透淡象牙顶光 + 居中清透青黛紧凑影
    "day": _AnchorSpec(
        rim_dir_x=0.22,
        rim_dir_y=-0.97,
        rim_color=(255, 253, 244),
        rim_accent=(255, 254, 250),
        rim_opacity=0.13,
        rim_width_px=1.7,
        shadow_offset_x=-0.02,
        shadow_scale_x=0.98,
        shadow_rgb=(26, 44, 40),
        shadow_opacity_mul=1.00,
        night_ambient_glow=0.0,
    ),
    # 傍晚 (17:00-20:00, 峰值 18:30)：高侧柔和暖琥珀夕阳（顺应原画顶光不横劈打架）+ 左偏柔暖褐影
    "dusk": _AnchorSpec(
        rim_dir_x=0.42,
        rim_dir_y=-0.91,
        rim_color=(255, 198, 134),
        rim_accent=(255, 228, 182),
        rim_opacity=0.21,
        rim_width_px=2.0,
        shadow_offset_x=-0.09,
        shadow_scale_x=1.06,
        shadow_rgb=(54, 40, 34),
        shadow_opacity_mul=1.02,
        night_ambient_glow=0.0,
    ),
    # 深夜 (20:00-05:00, 峰值 23:30)：左上柔和月华淡青银边（收紧泛光与拖尾）+ 右偏深靛柔影
    "night": _AnchorSpec(
        rim_dir_x=-0.74,
        rim_dir_y=-0.67,
        rim_color=(184, 228, 242),
        rim_accent=(218, 244, 250),
        rim_opacity=0.19,
        rim_width_px=1.9,
        shadow_offset_x=0.10,
        shadow_scale_x=1.05,
        shadow_rgb=(22, 34, 48),
        shadow_opacity_mul=0.92,
        night_ambient_glow=0.08,
    ),
}

# 四时段交界 60 分钟 smoothstep 平滑过渡窗（中心分别对齐 05:00 / 09:00 / 17:00 / 20:00）
_TRANSITION_WINDOWS: tuple[tuple[int, int, str, str], ...] = (
    (270, 330, "night", "dawn"),    # 04:30 -> 05:30
    (510, 570, "dawn", "day"),      # 08:30 -> 09:30
    (990, 1050, "day", "dusk"),     # 16:30 -> 17:30
    (1170, 1230, "dusk", "night"),  # 19:30 -> 20:30
)


def _minute_of_day_and_bucket(dt_or_hour) -> tuple[int, int]:
    """将 datetime / time / 仅含 hour 属性的伪时钟 / 浮点小时 / None 解析并量化到 10 分钟分桶。"""
    if dt_or_hour is None:
        now = datetime.now()
        raw_minutes = now.hour * 60 + now.minute
    elif hasattr(dt_or_hour, "hour"):
        raw_minutes = int(dt_or_hour.hour) * 60 + int(getattr(dt_or_hour, "minute", 0) or 0)
    else:
        hour_f = float(dt_or_hour) % 24.0
        raw_minutes = int(math.floor(hour_f * 60.0 + 1e-6)) % 1440
    raw_minutes %= 1440
    bucket = raw_minutes // 10
    return bucket * 10, bucket


def _period_for_minute(minute_of_day: int) -> str:
    if 300 <= minute_of_day < 540:
        return "dawn"
    if 540 <= minute_of_day < 1020:
        return "day"
    if 1020 <= minute_of_day < 1200:
        return "dusk"
    return "night"


def _blend_anchors(a: _AnchorSpec, b: _AnchorSpec, t: float) -> _AnchorSpec:
    if t <= 0.0:
        dx, dy = _normalize_dir(a.rim_dir_x, a.rim_dir_y)
        return _AnchorSpec(
            rim_dir_x=dx,
            rim_dir_y=dy,
            rim_color=a.rim_color,
            rim_accent=a.rim_accent,
            rim_opacity=a.rim_opacity,
            rim_width_px=a.rim_width_px,
            shadow_offset_x=a.shadow_offset_x,
            shadow_scale_x=a.shadow_scale_x,
            shadow_rgb=a.shadow_rgb,
            shadow_opacity_mul=a.shadow_opacity_mul,
            night_ambient_glow=a.night_ambient_glow,
        )
    if t >= 1.0:
        dx, dy = _normalize_dir(b.rim_dir_x, b.rim_dir_y)
        return _AnchorSpec(
            rim_dir_x=dx,
            rim_dir_y=dy,
            rim_color=b.rim_color,
            rim_accent=b.rim_accent,
            rim_opacity=b.rim_opacity,
            rim_width_px=b.rim_width_px,
            shadow_offset_x=b.shadow_offset_x,
            shadow_scale_x=b.shadow_scale_x,
            shadow_rgb=b.shadow_rgb,
            shadow_opacity_mul=b.shadow_opacity_mul,
            night_ambient_glow=b.night_ambient_glow,
        )
    dx, dy = _normalize_dir(_lerp(a.rim_dir_x, b.rim_dir_x, t), _lerp(a.rim_dir_y, b.rim_dir_y, t))
    return _AnchorSpec(
        rim_dir_x=dx,
        rim_dir_y=dy,
        rim_color=_lerp_rgb(a.rim_color, b.rim_color, t),
        rim_accent=_lerp_rgb(a.rim_accent, b.rim_accent, t),
        rim_opacity=_lerp(a.rim_opacity, b.rim_opacity, t),
        rim_width_px=_lerp(a.rim_width_px, b.rim_width_px, t),
        shadow_offset_x=_lerp(a.shadow_offset_x, b.shadow_offset_x, t),
        shadow_scale_x=_lerp(a.shadow_scale_x, b.shadow_scale_x, t),
        shadow_rgb=_lerp_rgb(a.shadow_rgb, b.shadow_rgb, t),
        shadow_opacity_mul=_lerp(a.shadow_opacity_mul, b.shadow_opacity_mul, t),
        night_ambient_glow=_lerp(a.night_ambient_glow, b.night_ambient_glow, t),
    )


def daylight_profile_for_time(
    dt_or_hour=None,
    *,
    enabled: bool = True,
    lamp_active: bool = False,
) -> DaylightProfile:
    """按 10 分钟分桶与 60 分钟 smoothstep 平滑插值计算当前四时段昼夜光影参数。"""
    minute_of_day, bucket = _minute_of_day_and_bucket(dt_or_hour)
    period = _period_for_minute(minute_of_day)

    if not enabled:
        return DaylightProfile(
            period=period,
            bucket=bucket,
            enabled=False,
            rim_dir_x=0.0,
            rim_dir_y=-1.0,
            rim_color=(255, 255, 255),
            rim_accent=(255, 255, 255),
            rim_opacity=0.0,
            rim_width_px=0.0,
            shadow_offset_x=0.0,
            shadow_scale_x=1.0,
            shadow_rgb=(26, 44, 40),
            shadow_opacity_mul=1.0,
            night_ambient_glow=0.0,
        )

    spec: _AnchorSpec | None = None
    for start_m, end_m, src_key, dst_key in _TRANSITION_WINDOWS:
        if start_m <= minute_of_day <= end_m:
            mix = _smoothstep(float(start_m), float(end_m), float(minute_of_day))
            spec = _blend_anchors(_DAYLIGHT_ANCHORS[src_key], _DAYLIGHT_ANCHORS[dst_key], mix)
            break
    if spec is None:
        spec = _blend_anchors(_DAYLIGHT_ANCHORS[period], _DAYLIGHT_ANCHORS[period], 0.0)

    profile = DaylightProfile(
        period=period,
        bucket=bucket,
        enabled=True,
        rim_dir_x=spec.rim_dir_x,
        rim_dir_y=spec.rim_dir_y,
        rim_color=spec.rim_color,
        rim_accent=spec.rim_accent,
        rim_opacity=spec.rim_opacity,
        rim_width_px=spec.rim_width_px,
        shadow_offset_x=spec.shadow_offset_x,
        shadow_scale_x=spec.shadow_scale_x,
        shadow_rgb=spec.shadow_rgb,
        shadow_opacity_mul=spec.shadow_opacity_mul,
        night_ambient_glow=spec.night_ambient_glow,
    )
    if lamp_active:
        return profile.for_lamp_active()
    return profile


def _borrow_buffer(
    work_buffers: dict | None,
    name: str,
    width: int,
    height: int,
    *,
    dpr: float = 1.0,
) -> QImage:
    """从可复用工作缓冲池借用或分配指定物理尺寸的透明 ARGB32_Premultiplied 画布。"""
    key = (name, int(width), int(height))
    img: QImage | None = None
    if work_buffers is not None:
        img = work_buffers.get(key)
        if img is None:
            if len(work_buffers) >= _RIM_BUFFER_CAP:
                work_buffers.clear()
            img = QImage(int(width), int(height), QImage.Format_ARGB32_Premultiplied)
            work_buffers[key] = img
    else:
        img = QImage(int(width), int(height), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(float(dpr))
    img.fill(Qt.transparent)
    return img


def _resolve_face_guard_small(
    face_guard_rect: QRectF | None,
    sw: int,
    sh: int,
    logical_w: float,
    logical_h: float,
) -> QRectF:
    """将面部保护椭圆（支持归一化 [0..1] 或逻辑像素坐标）映射到小图缓冲坐标系。"""
    if face_guard_rect is None:
        return QRectF(0.30 * sw, 0.16 * sh, 0.40 * sw, 0.32 * sh)
    if (
        0.0 <= face_guard_rect.x() <= 1.05
        and 0.0 <= face_guard_rect.y() <= 1.05
        and 0.0 < face_guard_rect.width() <= 1.05
        and 0.0 < face_guard_rect.height() <= 1.05
        and face_guard_rect.right() <= 1.05
        and face_guard_rect.bottom() <= 1.05
    ):
        return QRectF(
            face_guard_rect.x() * sw,
            face_guard_rect.y() * sh,
            face_guard_rect.width() * sw,
            face_guard_rect.height() * sh,
        )
    sx = sw / max(1.0, logical_w)
    sy = sh / max(1.0, logical_h)
    return QRectF(
        face_guard_rect.x() * sx,
        face_guard_rect.y() * sy,
        face_guard_rect.width() * sx,
        face_guard_rect.height() * sy,
    )


def _ambient_shade_spec(
    profile: DaylightProfile,
    opacity_scale: float,
) -> tuple[tuple[int, int, int], float] | None:
    """为清晨/傍晚/深夜的背光侧返回极克制（4%–6%）的冷暖互补暗面色与不透明度；午后与台灯让位态跳过。"""
    if not profile.enabled:
        return None
    # 台灯暖光让位态（暖金微光 <= 0.145 且无夜氛围）保持纯暖润不叠冷暗面
    if profile.rim_opacity <= 0.145 and profile.rim_color == (255, 218, 152) and profile.night_ambient_glow <= 0.0:
        return None
    scale = _clamp(float(opacity_scale), 0.0, 1.0)
    if scale <= 0.01:
        return None
    period = profile.period
    if period == "day":
        # 午后保留最通透原画质感；仅在靠近傍晚/清晨过渡窗且受光明显增强时轻柔浮现
        if profile.rim_opacity <= 0.16:
            return None
        mix = _smoothstep(0.16, 0.21, profile.rim_opacity)
        rgb = (54, 58, 94) if profile.rim_dir_x > 0.0 else (44, 74, 96)
        return rgb, 0.032 * mix * scale
    if period == "dawn":
        # 清晨左上暖金光 -> 右下背光侧极轻微冷蓝青
        return (42, 76, 98), 0.036 * scale
    if period == "dusk":
        # 傍晚高侧暖夕阳 -> 左侧背光侧极轻微紫蓝（<= 3.6%，消除浑浊脏灰）
        return (58, 52, 96), 0.036 * scale
    # 深夜左上月华光 -> 右下背光侧极轻微靛蓝
    return (30, 44, 86), 0.038 * scale


def apply_directional_rim_light(
    image: QImage,
    profile: DaylightProfile | None,
    *,
    face_guard_rect: QRectF | None = None,
    work_buffers: dict | None = None,
    opacity_scale: float = 1.0,
) -> QImage:
    """纯 Qt 方向性边缘轮廓微光：迎光外缘 1.6-2.8px 提亮 + 背光侧 4%–6% 互补微层次，脸心零染脏、透明背景 0px 渗漏。"""
    if profile is None or not profile.enabled or image.isNull():
        return image
    eff_opacity = _clamp(float(profile.rim_opacity) * float(opacity_scale), 0.0, 0.45)
    if eff_opacity <= 0.005 or profile.rim_width_px <= 0.1:
        return image

    w, h = image.width(), image.height()
    if w < 4 or h < 4:
        return image
    dpr = float(image.devicePixelRatio() or 1.0)
    logical_w = w / dpr
    logical_h = h / dpr

    # 1) 缩绘至最大边 <= 256px 的轻量缓冲，确保 150%-200% HiDPI 单帧 < 1.5ms
    down_scale = min(1.0, float(_RIM_MAX_DIM) / float(max(w, h)))
    sw = max(16, int(round(w * down_scale)))
    sh = max(16, int(round(h * down_scale)))

    small_src = _borrow_buffer(work_buffers, "small_src", sw, sh, dpr=1.0)
    with QPainter(small_src) as sp:
        sp.setRenderHint(QPainter.SmoothPixmapTransform, True)
        sp.drawImage(QRectF(0.0, 0.0, float(sw), float(sh)), image)

    # 2) 在小缓冲上沿背光方向两级柔边挖空，精准提取迎光单侧 1.6-2.8px 渐变轮廓（内部实心区 Alpha 严格归 0）
    dx, dy = _normalize_dir(profile.rim_dir_x, profile.rim_dir_y)
    shift = _clamp(float(profile.rim_width_px) * (float(sw) / 270.0), 1.0, 4.5)
    back_x = -dx * shift
    back_y = -dy * shift
    guard = _resolve_face_guard_small(face_guard_rect, sw, sh, logical_w, logical_h)
    cx, cy = sw * 0.5, sh * 0.5
    span = 0.52 * math.hypot(float(sw), float(sh))
    lit_pt = QPointF(cx + dx * span, cy + dy * span)
    dark_pt = QPointF(cx - dx * span, cy - dy * span)

    small_rim = _borrow_buffer(work_buffers, "small_rim", sw, sh, dpr=1.0)
    with QPainter(small_rim) as rp:
        rp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        rp.drawImage(QPointF(0.0, 0.0), small_src)

        # 三级背光柔边挖空：外缘 100% 锐润高光、贴线内侧 55% 柔光、羽化尾 19% 自然消融，>= 1.65*shift 内区严格归 0
        rp.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        rp.setOpacity(0.45)
        rp.drawImage(QPointF(back_x * 0.55, back_y * 0.55), small_src)
        rp.setOpacity(0.65)
        rp.drawImage(QPointF(back_x * 1.05, back_y * 1.05), small_src)
        rp.setOpacity(1.0)
        rp.drawImage(QPointF(back_x * 1.65, back_y * 1.65), small_src)

        # 面部中心保护罩：以柔边径向 DestinationOut 彻底杜绝刘海/眼部微缝产生任何误亮
        if guard.width() > 2.0 and guard.height() > 2.0:
            rp.save()
            rp.translate(guard.center())
            rp.scale(guard.width() * 0.5, guard.height() * 0.5)
            guard_grad = QRadialGradient(QPointF(0.0, 0.0), 1.0)
            guard_grad.setColorAt(0.0, QColor(0, 0, 0, 255))
            guard_grad.setColorAt(0.72, QColor(0, 0, 0, 255))
            guard_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            rp.setPen(Qt.NoPen)
            rp.setBrush(guard_grad)
            rp.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
            rp.restore()

        # 仅给迎光一侧赋予柔和方向线性渐变（背光侧渐隐至全透明，杜绝整圈硬描边贴纸感）
        rp.setCompositionMode(QPainter.CompositionMode_SourceIn)
        r0, g0, b0 = profile.rim_color
        r1, g1, b1 = profile.rim_accent
        night_boost = _clamp(float(profile.night_ambient_glow), 0.0, 0.35)
        mid_a = int(round(_clamp(204.0 + night_boost * 65.0, 0.0, 255.0)))
        tail_a = int(round(_clamp(54.0 + night_boost * 70.0, 0.0, 125.0)))
        grad = QLinearGradient(lit_pt, dark_pt)
        grad.setColorAt(0.0, QColor(r0, g0, b0, 255))
        grad.setColorAt(0.36, QColor(r1, g1, b1, mid_a))
        grad.setColorAt(0.58, QColor(r1, g1, b1, tail_a))
        grad.setColorAt(0.74, QColor(r1, g1, b1, 0))
        grad.setColorAt(1.0, QColor(r1, g1, b1, 0))
        rp.setPen(Qt.NoPen)
        rp.fillRect(QRectF(0.0, 0.0, float(sw), float(sh)), grad)

    # 3) 放大至全尺寸后立即以原角色 Alpha 做 DestinationIn 严格裁切，确保透明背景 0px 渗漏
    full_rim = _borrow_buffer(work_buffers, "full_rim", w, h, dpr=dpr)
    with QPainter(full_rim) as fp:
        fp.setRenderHint(QPainter.SmoothPixmapTransform, True)
        fp.drawImage(QRectF(0.0, 0.0, logical_w, logical_h), small_rim)
        fp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        fp.drawImage(QPointF(0.0, 0.0), image)

    # 4) 不原地破坏调用方原图：先叠加背光侧极克制冷暖互补暗面（4%–6%），再 Screen+SourceOver 提亮迎光外缘
    out = image.copy()
    if out.format() != QImage.Format_ARGB32_Premultiplied:
        out = out.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(dpr)

    shade_spec = _ambient_shade_spec(profile, opacity_scale)
    if shade_spec is not None:
        shade_rgb, shade_opacity = shade_spec
        sr, sg, sb = shade_rgb
        # 复用 small_rim / full_rim 工作缓冲零新增堆分配；背光侧线性渐入并严格挖空脸心保护区
        small_rim.fill(Qt.transparent)
        with QPainter(small_rim) as sp_sh:
            sp_sh.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            shade_grad = QLinearGradient(dark_pt, lit_pt)
            shade_grad.setColorAt(0.0, QColor(sr, sg, sb, 255))
            shade_grad.setColorAt(0.45, QColor(sr, sg, sb, 145))
            shade_grad.setColorAt(0.76, QColor(sr, sg, sb, 0))
            shade_grad.setColorAt(1.0, QColor(sr, sg, sb, 0))
            sp_sh.setPen(Qt.NoPen)
            sp_sh.fillRect(QRectF(0.0, 0.0, float(sw), float(sh)), shade_grad)
            if guard.width() > 2.0 and guard.height() > 2.0:
                sp_sh.setCompositionMode(QPainter.CompositionMode_DestinationOut)
                sp_sh.save()
                sp_sh.translate(guard.center())
                # 适度外扩 1.24× 并保持 0.86 内核全透明，确保矩形脸颊四角及上采样插值绝不侵染脸心肤色
                sp_sh.scale(guard.width() * 0.62, guard.height() * 0.62)
                sh_guard = QRadialGradient(QPointF(0.0, 0.0), 1.0)
                sh_guard.setColorAt(0.0, QColor(0, 0, 0, 255))
                sh_guard.setColorAt(0.86, QColor(0, 0, 0, 255))
                sh_guard.setColorAt(1.0, QColor(0, 0, 0, 0))
                sp_sh.setBrush(sh_guard)
                sp_sh.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
                sp_sh.restore()

        # 先画迎光微光（压低 SourceOver 染色倍率 0.36->0.18 以保护水彩外缘墨线），再裁切背光暗面
        chroma_opacity = eff_opacity * 0.18
        with QPainter(out) as op:
            op.setCompositionMode(QPainter.CompositionMode_Screen)
            op.setOpacity(eff_opacity)
            op.drawImage(QPointF(0.0, 0.0), full_rim)
            if chroma_opacity > 0.01:
                op.setCompositionMode(QPainter.CompositionMode_SourceOver)
                op.setOpacity(chroma_opacity)
                op.drawImage(QPointF(0.0, 0.0), full_rim)

        full_rim.fill(Qt.transparent)
        with QPainter(full_rim) as fp_sh:
            fp_sh.setRenderHint(QPainter.SmoothPixmapTransform, True)
            fp_sh.drawImage(QRectF(0.0, 0.0, logical_w, logical_h), small_rim)
            fp_sh.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            fp_sh.drawImage(QPointF(0.0, 0.0), image)

        with QPainter(out) as op_sh:
            op_sh.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            op_sh.setOpacity(shade_opacity)
            op_sh.drawImage(QPointF(0.0, 0.0), full_rim)
        return out

    chroma_opacity = eff_opacity * 0.18
    with QPainter(out) as op:
        op.setCompositionMode(QPainter.CompositionMode_Screen)
        op.setOpacity(eff_opacity)
        op.drawImage(QPointF(0.0, 0.0), full_rim)
        if chroma_opacity > 0.01:
            op.setCompositionMode(QPainter.CompositionMode_SourceOver)
            op.setOpacity(chroma_opacity)
            op.drawImage(QPointF(0.0, 0.0), full_rim)
    return out


@contextmanager
def capture_contact_shadows():
    """在当前线程内拦截 draw_contact_shadow 调用并记录参数，供外层实现角色与阴影无污染分离。"""
    prev = getattr(_SHADOW_TLS, "captured", None)
    records: list[dict] = []
    _SHADOW_TLS.captured = records
    try:
        yield records
    finally:
        _SHADOW_TLS.captured = prev


def draw_contact_shadow(
    painter: QPainter,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    *,
    opacity: float = 1.0,
    elevation: float = 0.0,
    warm_tint: bool = False,
    lighting_profile: DaylightProfile | None = None,
    max_bottom_y: float | None = None,
) -> None:
    """在当前逻辑坐标系绘制自然双层椭圆接地投影（外层广域柔散 + 内层核心 AO）。

    Parameters
    ----------
    cx, cy:
        椭圆投影中心坐标（通常对齐脚底或家具底面中点）。
    rx, ry:
        贴地态水平/垂直半径。
    opacity:
        基础强度倍率（0.0~1.5），<= 0.005 时直接跳过零开销。
    elevation:
        相对离地高度因子（0.0 表示紧贴桌面，1.0 表示完全拎起悬空消隐）。
    warm_tint:
        True 时偏向暖木褐青阴影（适配书桌/晚间台灯），False 为清透青黛灰影。
    lighting_profile:
        可选四时段昼夜光影配置，启用时微调影心横移、水平柔展与色温。
    max_bottom_y:
        可选逻辑底部安全界限，防止投影外晕触及画布最底透明防裁行。
    """
    captured = getattr(_SHADOW_TLS, "captured", None)
    if captured is not None:
        captured.append(
            {
                "transform": QTransform(painter.worldTransform()),
                "cx": float(cx),
                "cy": float(cy),
                "rx": float(rx),
                "ry": float(ry),
                "opacity": float(opacity),
                "elevation": float(elevation),
                "warm_tint": bool(warm_tint),
                "max_bottom_y": max_bottom_y,
            }
        )
        return

    elev = _clamp(float(elevation), 0.0, 1.0)
    strength = _clamp(float(opacity), 0.0, 1.5) * ((1.0 - elev) ** 1.45)

    eff_cx = float(cx)
    eff_rx = float(rx)
    rgb = (44, 38, 34) if warm_tint else (26, 44, 40)

    if lighting_profile is not None and lighting_profile.enabled:
        eff_cx += float(rx) * _clamp(float(lighting_profile.shadow_offset_x), -0.25, 0.25) * 0.45
        eff_rx *= _clamp(float(lighting_profile.shadow_scale_x), 0.90, 1.20)
        strength *= _clamp(float(lighting_profile.shadow_opacity_mul), 0.80, 1.15)
        prof_rgb = lighting_profile.shadow_rgb
        if warm_tint:
            rgb = _lerp_rgb(prof_rgb, (48, 38, 32), 0.55)
        else:
            rgb = prof_rgb

    if strength <= 0.008 or eff_rx <= 1.0 or ry <= 0.5:
        return

    # 离地升高时影晕略微弥散放大但明显变淡
    spread = 1.0 + 0.24 * elev
    outer_rx = eff_rx * spread
    outer_ry = ry * (1.0 + 0.18 * elev)
    inner_rx = eff_rx * (0.62 + 0.12 * elev)
    inner_ry = ry * (0.58 + 0.10 * elev)

    if max_bottom_y is not None:
        avail_ry = float(max_bottom_y) - float(cy)
        if avail_ry <= 0.5:
            return
        if outer_ry > avail_ry:
            outer_ry = avail_ry
        if inner_ry > avail_ry * 0.92:
            inner_ry = max(0.5, avail_ry * 0.92)

    painter.save()
    painter.setPen(Qt.NoPen)

    # 1) 外层广域柔散影
    outer_a = int(round(_clamp(34.0 * strength, 0.0, 110.0)))
    if outer_a > 0:
        painter.save()
        painter.translate(eff_cx, cy)
        painter.scale(1.0, outer_ry / outer_rx)
        grad_outer = QRadialGradient(QPointF(0.0, 0.0), outer_rx)
        grad_outer.setColorAt(0.0, QColor(rgb[0], rgb[1], rgb[2], outer_a))
        grad_outer.setColorAt(0.55, QColor(rgb[0], rgb[1], rgb[2], int(outer_a * 0.48)))
        grad_outer.setColorAt(1.0, QColor(rgb[0], rgb[1], rgb[2], 0))
        painter.setBrush(grad_outer)
        painter.drawEllipse(QRectF(-outer_rx, -outer_rx, outer_rx * 2.0, outer_rx * 2.0))
        painter.restore()

    # 2) 内层核心接触 AO 影（仅贴地或近地时清晰呈现）
    core_a = int(round(_clamp(54.0 * strength * (1.0 - 0.55 * elev), 0.0, 130.0)))
    if core_a > 0:
        painter.save()
        painter.translate(eff_cx, cy)
        painter.scale(1.0, inner_ry / inner_rx)
        grad_inner = QRadialGradient(QPointF(0.0, 0.0), inner_rx)
        grad_inner.setColorAt(0.0, QColor(rgb[0], rgb[1], rgb[2], core_a))
        grad_inner.setColorAt(0.62, QColor(rgb[0], rgb[1], rgb[2], int(core_a * 0.42)))
        grad_inner.setColorAt(1.0, QColor(rgb[0], rgb[1], rgb[2], 0))
        painter.setBrush(grad_inner)
        painter.drawEllipse(QRectF(-inner_rx, -inner_rx, inner_rx * 2.0, inner_rx * 2.0))
        painter.restore()

    painter.restore()

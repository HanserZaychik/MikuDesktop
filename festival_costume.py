"""Registered festival garments, seasonal puppet variants, and the fabric pass for hand-painted action cels."""
from copy import copy
from functools import lru_cache
import logging
from pathlib import Path
import re

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter


_LOG = logging.getLogger(__name__)
_LOGGED_MISSING: set[str] = set()


def _log_missing_once(token: str, msg: str, *args) -> None:
    if token not in _LOGGED_MISSING:
        _LOGGED_MISSING.add(token)
        _LOG.warning(msg, *args)


# Dyes for the articulated fabric only. The skin, toy and held props have their
# own masks. The hems, collars and embroidery of each dress are painted.
_FABRIC = {
    "new_year": "#ce5754",
    "lantern_festival": "#9baea7",
    "dragon_boat": "#9cbf98",
    "mid_autumn": "#b7a3d1",
    "halloween": "#86627f",
    "christmas": "#718e77",
}
# 换季/变体皮肤的布料染色映射表（独立于 6 大节日 _FABRIC，避免污染 painted_idle_festival._COSTUMES）
_VARIANT_FABRIC: dict[str, str] = {
    "winter_hanfu": "#a9c5d1",
}
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_FORMAT = QImage.Format_ARGB32_Premultiplied


def _resolve_dye_hex(key_or_hex) -> str | None:
    """解析节日键、变体皮肤键或 #RRGGBB 十六进制色值，不支持时返回 None。"""
    if not isinstance(key_or_hex, str):
        return None
    token = key_or_hex.strip()
    if not token:
        return None
    if token in _FABRIC:
        return _FABRIC[token]
    low = token.lower()
    if low in _VARIANT_FABRIC:
        return _VARIANT_FABRIC[low]
    if _HEX_COLOR_RE.fullmatch(token):
        return token
    return None


def register_variant_fabric(variant_key: str, hex_color: str) -> None:
    """将自定义变体皮肤键注册至布料染色表，供雨伞/团扇/抱 Fufu 同步染调。"""
    if not isinstance(variant_key, str) or not isinstance(hex_color, str):
        return
    clean_key = variant_key.strip().lower()
    clean_hex = hex_color.strip()
    if clean_key and _HEX_COLOR_RE.fullmatch(clean_hex):
        _VARIANT_FABRIC[clean_key] = clean_hex


def fabric_key_for_rig(rig) -> str:
    """提取骨骼当前生效的布料染色键或色值（优先节日装，其次换季变体染色色值/键）。"""
    if rig is None:
        return ""
    fest = getattr(rig, "festival_key", "")
    if isinstance(fest, str) and fest:
        return fest
    dye = getattr(rig, "fabric_dye_hex", "")
    if isinstance(dye, str) and dye:
        return dye
    var = getattr(rig, "skin_variant_key", "")
    if isinstance(var, str) and var in _VARIANT_FABRIC:
        return var
    return ""


def _load_optional_part(
    path: Path,
    *,
    expected_size=None,
    token_prefix: str,
    label: str,
) -> QImage | None:
    """安全加载可选变体部件（如鞋履/头饰/书桌立绘）；缺失时静默跳过，损坏或尺寸异常时单次告警。"""
    try:
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size <= 0:
            _log_missing_once(f"{token_prefix}:{path}", "%s文件无效或为空，已跳过: %s", label, path)
            return None
        raw = QImage(str(path))
    except OSError:
        _log_missing_once(f"{token_prefix}:{path}", "%s读取失败，已跳过: %s", label, path)
        return None
    if raw.isNull():
        _log_missing_once(f"{token_prefix}-invalid:{path}", "%s解码失败，已跳过: %s", label, path)
        return None
    img = raw.convertToFormat(_FORMAT)
    if expected_size is not None and img.size() != expected_size:
        _log_missing_once(f"{token_prefix}-size:{path}", "%s尺寸不匹配，已跳过: %s", label, path)
        return None
    return img


def _resolve_override(overrides: dict[str, str], slot: str, default_name: str) -> str:
    """解析部件覆写路径：显式传入空串时跳过该槽位，未声明时回落默认文件名。"""
    if slot in overrides:
        return str(overrides[slot] or "").strip()
    return default_name


def variant_rig(
    base,
    variant_key: str,
    *,
    asset_dir: Path | str,
    overrides: dict[str, str] | None = None,
    fabric_dye_hex: str = "",
):
    """基于原始骨骼浅拷贝构造多部件换装变体，复用原面部表情、眼睛/口型与全部物理弹簧。"""
    if base is None or not hasattr(base, "parts") or "body" not in base.parts:
        return base
    origin = getattr(base, "_base_rig", None) or base
    root = Path(asset_dir)
    ov = overrides if isinstance(overrides, dict) else {}
    clean_key = str(variant_key or "").strip().lower()

    body_rel = str(ov.get("body") or "body.webp").strip()
    body_path = root / body_rel
    try:
        if not body_path.is_file() or body_path.stat().st_size <= 0:
            _log_missing_once(f"variant-body:{clean_key}:{body_path}", "换装变体身体立绘缺失，已回退原装扮: %s", body_path)
            return base
        raw_body = QImage(str(body_path))
    except OSError:
        _log_missing_once(f"variant-body:{clean_key}:{body_path}", "换装变体身体立绘读取失败，已回退原装扮: %s", body_path)
        return base
    if raw_body.isNull():
        _log_missing_once(f"variant-body-invalid:{clean_key}:{body_path}", "换装变体身体立绘损坏，已回退原装扮: %s", body_path)
        return base
    body = raw_body.convertToFormat(_FORMAT)
    if body.size() != origin.parts["body"].size():
        _log_missing_once(f"variant-body-size:{clean_key}:{body_path}", "换装变体身体立绘尺寸不匹配，已回退原装扮: %s", body_path)
        return base

    parts = dict(origin.parts)
    parts["body"] = body

    for slot, default_name, label in (
        ("left_foot", "left_foot.webp", "变体左脚"),
        ("right_foot", "right_foot.webp", "变体右脚"),
        ("left_hair", "left_hair.webp", "变体左马尾"),
        ("right_hair", "right_hair.webp", "变体右马尾"),
    ):
        rel = _resolve_override(ov, slot, default_name)
        if not rel:
            continue
        expected = origin.parts[slot].size() if slot in origin.parts else None
        loaded = _load_optional_part(
            root / rel,
            expected_size=expected,
            token_prefix=f"variant-{slot}:{clean_key}",
            label=label,
        )
        if loaded is not None:
            parts[slot] = loaded

    head_expected = origin.parts["head_open"].size() if "head_open" in origin.parts else None
    head_rel = _resolve_override(ov, "head_open", "head_open.webp")
    head_img = (
        _load_optional_part(
            root / head_rel,
            expected_size=head_expected,
            token_prefix=f"variant-head-open:{clean_key}",
            label="变体头部",
        )
        if head_rel
        else None
    )
    if head_img is not None:
        # 优先使用整张像素配准的纯净冬装 head_open，并移除旧 head_accessory 叠层避免重影
        parts["head_open"] = head_img
        parts.pop("head_accessory", None)
    else:
        acc_rel = _resolve_override(ov, "head_accessory", "head_accessory.webp")
        if acc_rel:
            acc_img = _load_optional_part(
                root / acc_rel,
                expected_size=head_expected,
                token_prefix=f"variant-head-acc:{clean_key}",
                label="变体头饰",
            )
            if acc_img is not None:
                parts["head_accessory"] = acc_img
            else:
                parts.pop("head_accessory", None)
        else:
            parts.pop("head_accessory", None)

    reader_rel = _resolve_override(
        ov,
        "reader_image" if "reader_image" in ov else ("reader" if "reader" in ov else "reader_image"),
        "reader_winter.webp",
    )
    reader_img = (
        _load_optional_part(
            root / reader_rel,
            expected_size=None,
            token_prefix=f"variant-reader:{clean_key}",
            label="变体专注书桌立绘",
        )
        if reader_rel
        else None
    )

    rig = copy(origin)
    rig.parts = parts
    rig._base_rig = origin
    rig.festival_key = ""
    rig.skin_variant_key = clean_key
    rig.skin_assets_dir = root
    dye_hex = str(fabric_dye_hex or "").strip()
    if dye_hex and _HEX_COLOR_RE.fullmatch(dye_hex):
        rig.fabric_dye_hex = dye_hex
        if clean_key:
            _VARIANT_FABRIC[clean_key] = dye_hex
    else:
        rig.fabric_dye_hex = _VARIANT_FABRIC.get(clean_key, "")
    rig.reader_image = reader_img
    if head_img is not None:
        # 鼓腮底图拷贝自整张 head_open，换头后必须重建以免生气时闪回春装发饰
        rig._pout_base_cache = None
        rig._pout_cheeks_cache = None
        rig._emotion_eye_skin_cache = None
    rig._fufu_art = rig._hug_preparation = rig._weather_paintings = rig._shelter_costume = None
    rig._body_mips = {}
    rig._body_mid_mips = {}
    rig._scratch_pool = {}
    rig._rim_buffers = {}
    rig._last_render_sig = None
    rig.last_image = QImage()
    return rig


def costume_rig(base, key):
    """Return this doll in the selected dress, cleanly isolated from seasonal variant parts."""
    if key not in _FABRIC:
        return base
    origin = getattr(base, "_base_rig", None) or base
    path = origin.directory / "festival-costumes" / (key + ".webp")
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            _log_missing_once(f"costume:{path}", "节日立绘缺失，已回退日常装扮: %s", path)
            return base
        raw = QImage(str(path))
    except OSError:
        _log_missing_once(f"costume:{path}", "节日立绘读取失败，已回退日常装扮: %s", path)
        return base
    if raw.isNull():
        _log_missing_once(f"costume-invalid:{path}", "节日立绘损坏或无效，已回退日常装扮: %s", path)
        return base
    body = raw.convertToFormat(_FORMAT)
    if body.size() != origin.parts["body"].size():
        _log_missing_once(f"costume-size:{path}", "节日立绘尺寸不匹配，已回退日常装扮: %s", path)
        return base
    rig = copy(origin)
    parts = dict(origin.parts)
    parts.pop("head_accessory", None)
    parts["body"] = body
    rig.parts = parts
    rig._base_rig = origin
    rig.festival_key = key
    rig.skin_variant_key = ""
    rig.fabric_dye_hex = ""
    rig.skin_assets_dir = None
    rig.reader_image = None
    rig._pout_base_cache = None
    rig._pout_cheeks_cache = None
    rig._fufu_art = rig._hug_preparation = rig._weather_paintings = rig._shelter_costume = None
    rig._body_mips = {}
    rig._body_mid_mips = {}
    rig._scratch_pool = {}
    rig._rim_buffers = {}
    rig._last_render_sig = None
    rig.last_image = QImage()
    return rig


@lru_cache(maxsize=1)
def _sleeveless_mask(directory):
    """The native shoulder/skirt silhouette after both articulated arms lift."""
    template = QImage(str(directory / "sleep-sleeves.png")).copy(0, 0, 1154, 1071)
    return template.convertToFormat(QImage.Format_Alpha8)


@lru_cache(maxsize=8)
def _load_bare_garment_cached(path_str: str, mtime_ns: int, size_bytes: int) -> QImage | None:
    """带轻量 mtime/size 缓存读取皮肤专属无袖躯干图，避免每帧重复读盘解码。"""
    del mtime_ns, size_bytes
    raw = QImage(path_str)
    if raw.isNull():
        return None
    return raw.convertToFormat(_FORMAT)


def bare_garment(rig, right_only=False):
    skin_dir = getattr(rig, "skin_assets_dir", None)
    if skin_dir is not None:
        root = Path(skin_dir)
        expected_size = rig.parts["body"].size() if hasattr(rig, "parts") and "body" in rig.parts else None
        candidates = ("bare_body_right.webp", "bare_body.webp") if right_only else ("bare_body.webp",)
        for filename in candidates:
            path = root / filename
            try:
                if not path.is_file():
                    continue
                st = path.stat()
                if st.st_size <= 0:
                    continue
                resolved = str(path.resolve())
            except OSError:
                continue
            cached = _load_bare_garment_cached(resolved, st.st_mtime_ns, st.st_size)
            if cached is not None and (expected_size is None or cached.size() == expected_size):
                return cached.copy()
    body = rig.parts["body"].copy()
    # Apply the old seam matte only across the sleeve zone. The new shoulder
    # decorations and the painted silhouette of each new skirt keep their alpha.
    x = body.width() // 2 if right_only else 0
    band = QRect(x, 152, body.width() - x, 563)
    with QPainter(body) as p:
        p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        p.drawImage(band, _sleeveless_mask(rig.directory), band)
    return body


def shade_fabric(image, key, mask=None):
    hex_color = _resolve_dye_hex(key)
    if hex_color is None:
        return image
    # 以约 0.84 强度的柔和 Multiply 奠定饱满丝绸色相，再通过 SoftLight 透出原稿
    # 丝绸高光与金线层次并叠一层轻柔同色系柔光提鲜，避免暗光下死沉发泥或泛白发粉；
    # 最后精准还原原始 Alpha 通道，确保透明边缘与非布料遮罩区域逐像素不受干扰。
    base = image.convertToFormat(QImage.Format_RGB32)
    dyed = base.copy()
    dye_color = QColor(hex_color)
    glow_color = dye_color.lighter(126)
    with QPainter(dyed) as p:
        if mask is None:
            p.setCompositionMode(QPainter.CompositionMode_Multiply)
            p.setOpacity(0.84)
            p.fillRect(dyed.rect(), dye_color)

            p.setCompositionMode(QPainter.CompositionMode_SoftLight)
            p.setOpacity(0.28)
            p.drawImage(0, 0, base)

            p.setCompositionMode(QPainter.CompositionMode_SoftLight)
            p.setOpacity(0.16)
            p.fillRect(dyed.rect(), glow_color)
        else:
            alpha_mask = mask.convertToFormat(QImage.Format_Grayscale8)
            alpha_mask.reinterpretAsFormat(QImage.Format_Alpha8)

            dye = QImage(alpha_mask.size(), _FORMAT)
            dye.fill(dye_color)
            dye.setAlphaChannel(alpha_mask)

            glow = QImage(alpha_mask.size(), _FORMAT)
            glow.fill(glow_color)
            glow.setAlphaChannel(alpha_mask)

            highlight = base.convertToFormat(QImage.Format_ARGB32)
            if alpha_mask.size() == highlight.size():
                highlight.setAlphaChannel(alpha_mask)
            else:
                highlight.setAlphaChannel(
                    alpha_mask.scaled(highlight.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                )
            highlight = highlight.convertToFormat(_FORMAT)

            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.setCompositionMode(QPainter.CompositionMode_Multiply)
            p.setOpacity(0.84)
            p.drawImage(dyed.rect(), dye)

            p.setCompositionMode(QPainter.CompositionMode_SoftLight)
            p.setOpacity(0.28)
            p.drawImage(dyed.rect(), highlight)

            p.setCompositionMode(QPainter.CompositionMode_SoftLight)
            p.setOpacity(0.16)
            p.drawImage(dyed.rect(), glow)
    dyed.setAlphaChannel(image.convertToFormat(QImage.Format_Alpha8))
    return dyed.convertToFormat(_FORMAT)


def weather_fabric(image, key, path):
    if not key or _resolve_dye_hex(key) is None:
        return image
    mask_path = path.parent.parent / "festival-costumes" / "masks" / path.parent.name / path.name
    try:
        if not mask_path.is_file() or mask_path.stat().st_size <= 0:
            _log_missing_once(f"mask:{mask_path}", "节日天气布料遮罩缺失，已安全回退原图: %s", mask_path)
            return image
        mask = QImage(str(mask_path))
    except OSError:
        _log_missing_once(f"mask:{mask_path}", "节日天气布料遮罩读取失败，已安全回退原图: %s", mask_path)
        return image
    if mask.isNull():
        _log_missing_once(f"mask-invalid:{mask_path}", "节日天气布料遮罩无效，已安全回退原图: %s", mask_path)
        return image
    return shade_fabric(image, key, mask)

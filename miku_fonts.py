"""Miku 四层语义字体排版中枢与 7 档整数 px 字阶契约（全开源字体子集 + 雅黑/符号回退链）。

四层语义字体角色：
- Role 1 功能无衬线（菜单 / 设置表单 / 按钮 / 导航 Tab / 输入框 / 用户消息）：
  霞鹜新晰黑 LXGW Neo XiHei + Microsoft YaHei UI 回退（严禁使用古风/手写体）
- Role 2 等宽数字位（番茄钟倒计时 / 迷你播放器时间 / 白噪百分比 / 日程大日期 / 邮戳日期）：
  Inter Tabular Numerals（默认字形已烘焙 tnum/lnum/cv05，0–9 严格等宽零抖动）
- Role 3 Miku 话语体（桌面气泡 / 聊天回复 / 日程提醒正文 / 花间周记正文 / 图鉴释文）：
  霞鹜文楷 Lite Regular（SIL OFL 1.1）+ 黛竹青 #1E6B58，硬下限 >= 14px
- Role 4 宣纸仪式大字（花笺竖排花名/花语/签诗 / 周记抬头 / 图鉴卷首与详情大标题）：
  玄冬楷书 XuandongKaishu（SIL OFL 1.1），仅用于大号仪式展示位（推荐 >= 15px）

强制附加 ["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI Symbol", "Segoe UI Emoji"] 回退链，
确保生僻字、♪ 与 Emoji 零缺字。全系统统一使用整数 px（setPixelSize），杜绝 pt 混用。
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication

from app_paths import app_root

# 定案色板 1 · 黛竹青（白底对比度 6.2:1，温润护眼且呼应初音青绿调）
MIKU_SPEECH_COLOR = "#1E6B58"
MIKU_BUBBLE_BG = "#F1FAF6"
MIKU_BUBBLE_BORDER = "#C8E4D8"

FONT_MODE_HANDWRITING = "handwriting"
FONT_MODE_SYSTEM = "system"

# 四层语义内置开源字体文件名
UI_SANS_FONT_FILE = "LXGWNeoXiHei.ttf"
TABULAR_NUM_FONT_FILE = "Inter-TabularNums.ttf"
SPEECH_FONT_FILE = "LXGWWenKaiLite-Regular.ttf"
LOT_FONT_FILE = "XuandongKaishu.ttf"

BUILTIN_FONT_FILES = (
    UI_SANS_FONT_FILE,
    TABULAR_NUM_FONT_FILE,
    SPEECH_FONT_FILE,
    LOT_FONT_FILE,
)

# 7 档规范整数 px 字阶（全应用严守整数 px，禁止 pt/小数 px 混用）
TYPE_SCALE: dict[str, int] = {
    "micro": 11,
    "caption": 12,
    "body": 13,
    "subhead": 15,
    "lead": 17,
    "title": 22,
    "display": 44,
}

SPEECH_MIN_PIXEL_SIZE = 14
CEREMONY_RECOMMENDED_MIN_PIXEL_SIZE = 15

_DEFAULT_PRIMARY_FAMILIES: dict[str, str] = {
    UI_SANS_FONT_FILE: "LXGW Neo XiHei",
    TABULAR_NUM_FONT_FILE: "Inter",
    SPEECH_FONT_FILE: "LXGW WenKai Lite",
    LOT_FONT_FILE: "XuandongKaishu",
}

_FALLBACK_FAMILIES = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI Symbol", "Segoe UI Emoji")
_SYSTEM_FAMILIES = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI Symbol", "Segoe UI Emoji")

_loaded_families: dict[str, str] = {}
_current_mode: str = FONT_MODE_HANDWRITING


def normalize_font_mode(value) -> str:
    text = str(value or "").strip().lower()
    if text in (FONT_MODE_SYSTEM, "yahei", "default_system", "off", "false", "0"):
        return FONT_MODE_SYSTEM
    return FONT_MODE_HANDWRITING


def current_font_mode() -> str:
    return _current_mode


def set_current_font_mode(mode) -> str:
    global _current_mode
    _current_mode = normalize_font_mode(mode)
    return _current_mode


def fonts_dir(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else app_root()
    return base / "assets" / "fonts"


def _ensure_font_loaded(filename: str, *, root: Path | None = None) -> str:
    """幂等向 Qt 字体库注册内置开源字体；无 QGuiApplication 或文件缺失时优雅回退空串。"""
    cache_key = f"{root or ''}|{filename}"
    if cache_key in _loaded_families:
        return _loaded_families[cache_key]
    if QGuiApplication.instance() is None:
        return ""
    path = fonts_dir(root) / filename
    if not path.is_file():
        return ""
    font_id = QFontDatabase.addApplicationFont(str(path))
    if font_id < 0:
        return ""
    families = QFontDatabase.applicationFontFamilies(font_id)
    family = str(families[0]) if families else ""
    if family:
        _loaded_families[cache_key] = family
    return family


def _resolve_primary_family(filename: str, *, root: Path | None = None, allow_pre_app_hint: bool = False) -> str:
    """加载并返回主族名；当尚未创建 QGuiApplication 但文件存在且允许预声明时返回已知族名。"""
    loaded = _ensure_font_loaded(filename, root=root)
    if loaded:
        return loaded
    if allow_pre_app_hint and QGuiApplication.instance() is None:
        if (fonts_dir(root) / filename).is_file():
            return _DEFAULT_PRIMARY_FAMILIES.get(filename, "")
    return ""


def load_miku_fonts(*, root: Path | None = None) -> dict[str, str]:
    """幂等注册全部 4 款内置开源字体，返回各语义角色对应的已注册 Qt 字体族名。"""
    return {
        "ui_sans": _ensure_font_loaded(UI_SANS_FONT_FILE, root=root),
        "tabular_num": _ensure_font_loaded(TABULAR_NUM_FONT_FILE, root=root),
        "speech": _ensure_font_loaded(SPEECH_FONT_FILE, root=root),
        "ceremony": _ensure_font_loaded(LOT_FONT_FILE, root=root),
    }


def ensure_miku_fonts_loaded(*, root: Path | None = None) -> tuple[str, str]:
    """确保内置开源字体全部注册；保持历史返回签名 (speech_family, lot_family)。"""
    loaded = load_miku_fonts(root=root)
    return loaded["speech"], loaded["ceremony"]


def _apply_weight(font: QFont, *, weight: QFont.Weight | int | None = None, bold: bool = False) -> None:
    if weight is not None:
        font.setWeight(weight)
    elif bold:
        font.setWeight(QFont.DemiBold)


# ---- Role 1: 功能无衬线体（LXGW Neo XiHei + Microsoft YaHei UI 回退） ----


def ui_sans_families(*, root: Path | None = None, allow_pre_app_hint: bool = False) -> list[str]:
    primary = _resolve_primary_family(UI_SANS_FONT_FILE, root=root, allow_pre_app_hint=allow_pre_app_hint)
    if primary:
        return [primary, *_FALLBACK_FAMILIES]
    return list(_SYSTEM_FAMILIES)


def ui_sans_family(*, root: Path | None = None) -> str:
    return ui_sans_families(root=root, allow_pre_app_hint=True)[0]


def ui_sans_font(
    pixel_size: int = TYPE_SCALE["body"],
    *,
    weight: QFont.Weight | int | None = None,
    bold: bool = False,
    root: Path | None = None,
) -> QFont:
    font = QFont()
    font.setFamilies(ui_sans_families(root=root))
    font.setPixelSize(max(10, int(pixel_size)))
    _apply_weight(font, weight=weight, bold=bold)
    return font


def ui_sans_css_font_stack(*, root: Path | None = None) -> str:
    return css_font_stack(ui_sans_families(root=root, allow_pre_app_hint=True))


# ---- Role 2: 等宽数字体（Inter Tabular + 功能无衬线回退） ----


def tabular_num_families(*, root: Path | None = None, allow_pre_app_hint: bool = False) -> list[str]:
    primary = _resolve_primary_family(TABULAR_NUM_FONT_FILE, root=root, allow_pre_app_hint=allow_pre_app_hint)
    sans = ui_sans_families(root=root, allow_pre_app_hint=allow_pre_app_hint)
    if primary:
        return [primary, *sans]
    return sans


def tabular_num_family(*, root: Path | None = None) -> str:
    return tabular_num_families(root=root, allow_pre_app_hint=True)[0]


def tabular_num_font(
    pixel_size: int = TYPE_SCALE["lead"],
    *,
    weight: QFont.Weight | int | None = None,
    bold: bool = False,
    root: Path | None = None,
) -> QFont:
    font = QFont()
    font.setFamilies(tabular_num_families(root=root))
    font.setPixelSize(max(10, int(pixel_size)))
    _apply_weight(font, weight=weight, bold=bold)
    return font


def tabular_num_css_font_stack(*, root: Path | None = None) -> str:
    return css_font_stack(tabular_num_families(root=root, allow_pre_app_hint=True))


# ---- Role 3: Miku 话语体（LXGW WenKai Lite Regular，硬下限 >= 14px） ----


def speech_font_families(mode: str | None = None, *, root: Path | None = None) -> list[str]:
    resolved = _current_mode if mode is None else normalize_font_mode(mode)
    if resolved == FONT_MODE_HANDWRITING:
        primary = _ensure_font_loaded(SPEECH_FONT_FILE, root=root)
        if primary:
            return [primary, *_FALLBACK_FAMILIES]
    return list(_SYSTEM_FAMILIES)


def speech_font_family(mode: str | None = None, *, root: Path | None = None) -> str:
    return speech_font_families(mode, root=root)[0]


def speech_font(
    pixel_size: int = TYPE_SCALE["subhead"],
    *,
    mode: str | None = None,
    weight: QFont.Weight | int | None = None,
    bold: bool = False,
    root: Path | None = None,
) -> QFont:
    font = QFont()
    font.setFamilies(speech_font_families(mode, root=root))
    font.setPixelSize(max(SPEECH_MIN_PIXEL_SIZE, int(pixel_size)))
    _apply_weight(font, weight=weight, bold=bold)
    return font


def make_speech_font(
    pixel_size: int = 16,
    *,
    mode: str | None = None,
    bold: bool = False,
    root: Path | None = None,
) -> QFont:
    return speech_font(pixel_size, mode=mode, bold=bold, root=root)


# ---- Role 4: 宣纸仪式大字（XuandongKaishu，推荐 >= 15px） ----


def lot_font_families(mode: str | None = None, *, root: Path | None = None) -> list[str]:
    resolved = _current_mode if mode is None else normalize_font_mode(mode)
    if resolved == FONT_MODE_HANDWRITING:
        primary = _ensure_font_loaded(LOT_FONT_FILE, root=root)
        if primary:
            return [primary, *_FALLBACK_FAMILIES]
    return list(_SYSTEM_FAMILIES)


def lot_font_family(mode: str | None = None, *, root: Path | None = None) -> str:
    return lot_font_families(mode, root=root)[0]


ceremony_font_families = lot_font_families
ceremony_font_family = lot_font_family


def ceremony_font(
    pixel_size: int = 19,
    *,
    mode: str | None = None,
    weight: QFont.Weight | int | None = None,
    bold: bool = False,
    root: Path | None = None,
) -> QFont:
    font = QFont()
    font.setFamilies(lot_font_families(mode, root=root))
    font.setPixelSize(max(11, int(pixel_size)))
    _apply_weight(font, weight=weight, bold=bold)
    return font


def make_lot_font(
    pixel_size: int = 18,
    *,
    mode: str | None = None,
    bold: bool = False,
    root: Path | None = None,
) -> QFont:
    return ceremony_font(pixel_size, mode=mode, bold=bold, root=root)


lot_font = make_lot_font


# ---- CSS 字体栈与应用全局字体安装 ----


def css_font_stack(families: Sequence[str]) -> str:
    quoted = []
    for fam in families:
        clean = str(fam or "").strip().replace('"', "")
        if clean:
            quoted.append(f'"{clean}"')
    quoted.append("sans-serif")
    return ", ".join(quoted)


def speech_css_font_stack(mode: str | None = None, *, root: Path | None = None) -> str:
    return css_font_stack(speech_font_families(mode, root=root))


def lot_css_font_stack(mode: str | None = None, *, root: Path | None = None) -> str:
    return css_font_stack(lot_font_families(mode, root=root))


ceremony_css_font_stack = lot_css_font_stack


def install_app_ui_font(
    app,
    *,
    pixel_size: int = TYPE_SCALE["body"],
    root: Path | None = None,
) -> QFont:
    """注册 4 款内置开源字体并将应用默认字体统一设为整数 px 功能无衬线体（消灭 10pt 混用）。"""
    load_miku_fonts(root=root)
    font = ui_sans_font(pixel_size, root=root)
    if app is not None and callable(getattr(app, "setFont", None)):
        app.setFont(font)
    return font

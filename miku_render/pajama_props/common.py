# -*- coding: utf-8 -*-
"""睡衣皮肤旧版回退道具的 JSON 配置惰性加载、Cel/弹簧工厂与公共画笔原语。"""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from app_paths import app_root
from miku_render.pajama_rig import _ScalarSpring, _clamp

DEFAULT_FALLBACK_PROPS_PATH = app_root() / "assets" / "skins" / "pajama" / "rig" / "fallback_props.json"


@lru_cache(maxsize=4)
def _load_json_cached(path_str: str) -> dict:
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def load_fallback_props_config(rig=None) -> dict:
    """按需惰性读取 fallback_props.json；若临时测试目录未携带该文件，自动回退至默认资产路径。"""
    if rig is not None:
        rig_dir = getattr(rig, "directory", None)
        if rig_dir is not None:
            candidate = Path(rig_dir) / "fallback_props.json"
            if candidate.is_file():
                return _load_json_cached(str(candidate.resolve()))
    return _load_json_cached(str(DEFAULT_FALLBACK_PROPS_PATH.resolve()))


# 固定高度 DJ 控制器台面坐标（512x512 逻辑画布，匹配完整 502x108 双圆角原比例）：任何时刻严禁上下漂移！
DJ_DECK_RECT = QRectF(*load_fallback_props_config()["dj_deck_rect"])


def _flip_horizontal(img):
    return img.flipped(Qt.Orientation.Horizontal) if hasattr(img, "flipped") else img.mirrored(True, False)


# ==================== 动作专属替代臂 / 道具 Cel 惰性初始化 ====================

def init_boxing_arm_cels(rig) -> dict[str, list[dict]]:
    """加载 6 阶等长守恒短萌一体手绘拳击替换臂（按拳套实测直径自动归一化，严禁手臂伸长与拳套忽大忽小！）。"""
    spec = load_fallback_props_config(rig)["cels"]["boxing"]
    target_glove_diag = float(spec["target_glove_diag"])
    right_cels: list[dict] = []
    left_cels: list[dict] = []
    for row in spec["frames"]:
        img = rig.props.get(row["key"])
        if img is None or img.isNull():
            return {}
        su = float(row["su"])
        sv = float(row["sv"])
        base_deg = float(row["base_deg"])
        g_diag = float(row["glove_diag"])
        sc = target_glove_diag / g_diag
        w, h = img.width() * sc, img.height() * sc
        right_cels.append({"img": img, "w": w, "h": h, "su": su, "sv": sv, "base_deg": base_deg})
        mir = _flip_horizontal(img)
        left_cels.append({"img": mir, "w": w, "h": h, "su": 1.0 - su, "sv": sv, "base_deg": -base_deg})
    return {"right": right_cels, "left": left_cels}


def init_dj_arm_cels(rig) -> dict:
    """加载 6 阶统一短萌胖袖连续 DJ 手臂（dj_arm_00..05），按实测薄荷腕带与臂长严格等长归一化，零变细零伸长！"""
    spec = load_fallback_props_config(rig)["cels"]["dj"]
    target_mint = float(spec["target_mint"])
    right_cels: list[dict] = []
    for row in spec["frames"]:
        img = rig.props.get(row["key"])
        if img is None or img.isNull():
            return {}
        su = float(row["su"])
        sv = float(row["sv"])
        hu = float(row["hu"])
        hv = float(row["hv"])
        mint_px = float(row["mint_px"])
        base_deg = float(row["base_deg"])
        max_reach = float(row["max_reach"])
        raw_reach = math.hypot((hu - su) * img.width(), (hv - sv) * img.height())
        sc = min(target_mint / max(1.0, mint_px), max_reach / max(1.0, raw_reach))
        w, h = img.width() * sc, img.height() * sc
        right_cels.append({
            "img": img, "w": w, "h": h,
            "su": su, "sv": sv, "hu": hu, "hv": hv,
            "base_deg": base_deg,
        })
    r0 = right_cels[0]
    img_l0 = _flip_horizontal(r0["img"])
    left_cel = {
        "img": img_l0, "w": r0["w"], "h": r0["h"],
        "su": 1.0 - r0["su"], "sv": r0["sv"],
        "hu": 1.0 - r0["hu"], "hv": r0["hv"],
        "base_deg": -r0["base_deg"],
    }
    return {"left": left_cel, "right": right_cels}


def init_singing_arm_cels(rig) -> dict:
    """加载「拿麦唱歌」一体持麦左臂 + 5 阶统一胖袖右臂（按薄荷腕带与臂长严格等长归一化，零变形零伸长！）。"""
    spec = load_fallback_props_config(rig)["cels"]["singing"]
    mic_spec = spec["mic"]
    mic_img = rig.props.get(mic_spec["key"])
    if mic_img is None or mic_img.isNull():
        return {}
    mic_sc = float(mic_spec["scale"])
    mic_cel = {
        "img": mic_img,
        "w": mic_img.width() * mic_sc,
        "h": mic_img.height() * mic_sc,
        "su": float(mic_spec["su"]),
        "sv": float(mic_spec["sv"]),
        "base_deg": float(mic_spec["base_deg"]),
    }
    target_mint = float(spec["target_mint"])
    right_cels: list[dict] = []
    for row in spec["right"]:
        img = rig.props.get(row["key"])
        if img is None or img.isNull():
            return {}
        sc = min(target_mint / max(1.0, float(row["mint_px"])), float(row["max_w"]) / max(1.0, img.width()))
        right_cels.append({
            "img": img,
            "w": img.width() * sc,
            "h": img.height() * sc,
            "su": float(row["su"]),
            "sv": float(row["sv"]),
            "base_deg": float(row["base_deg"]),
        })
    return {"mic": mic_cel, "right": right_cels}


def init_eating_arm_cels(rig) -> dict:
    """加载「干饭时间」右臂稳托薄荷小黑猫饭碗 + 5 阶等长筷子喂饭左臂（固定肩窝绕肩旋转，零脱臼）。"""
    spec = load_fallback_props_config(rig)["cels"]["eating"]
    bowl_spec = spec["bowl"]
    bowl_img = rig.props.get(bowl_spec["key"])
    if bowl_img is None or bowl_img.isNull():
        return {}
    b_sc = float(bowl_spec["target_w"]) / max(1.0, bowl_img.width())
    bowl_cel = {
        "img": bowl_img,
        "w": bowl_img.width() * b_sc,
        "h": bowl_img.height() * b_sc,
        "su": float(bowl_spec["su"]),
        "sv": float(bowl_spec["sv"]),
        "base_deg": float(bowl_spec["base_deg"]),
    }
    target_mint = float(spec["target_mint"])
    max_w = float(spec["max_w"])
    chops: list[dict] = []
    for row in spec["chops"]:
        img = rig.props.get(row["key"])
        if img is None or img.isNull():
            return {}
        sc = min(target_mint / max(1.0, float(row["mint_px"])), max_w / max(1.0, img.width()))
        chops.append({
            "img": img,
            "w": img.width() * sc,
            "h": img.height() * sc,
            "su": float(row["su"]),
            "sv": float(row["sv"]),
            "base_deg": float(row["base_deg"]),
        })
    return {"bowl": bowl_cel, "chops": chops}


def init_tambourine_cels(rig) -> dict:
    """加载「摇铃鼓」左臂 3 阶持樱花粉银铃鼓 + 右臂 3 阶拍掌。"""
    spec = load_fallback_props_config(rig)["cels"]["tambourine"]
    target_mint = float(spec["target_mint"])
    left_cels: list[dict] = []
    right_cels: list[dict] = []
    for dst, rows in ((left_cels, spec["left"]), (right_cels, spec["right"])):
        for row in rows:
            img = rig.props.get(row["key"])
            if img is None or img.isNull():
                return {}
            sc = target_mint / max(1.0, float(row["mint_px"]))
            dst.append({
                "img": img,
                "w": img.width() * sc,
                "h": img.height() * sc,
                "su": float(row["su"]),
                "sv": float(row["sv"]),
                "base_deg": float(row["base_deg"]),
            })
    return {"left": left_cels, "right": right_cels}


def init_maracas_cels(rig) -> dict:
    """加载「摇双沙锤」左臂 3 阶薄荷青黄星沙锤 + 右臂 3 阶樱花粉薄荷星沙锤。"""
    spec = load_fallback_props_config(rig)["cels"]["maracas"]
    sc = float(spec["scale_num"]) / float(spec["scale_den"])
    left_cels: list[dict] = []
    right_cels: list[dict] = []
    for dst, rows in ((left_cels, spec["left"]), (right_cels, spec["right"])):
        for row in rows:
            img = rig.props.get(row["key"])
            if img is None or img.isNull():
                return {}
            dst.append({
                "img": img,
                "w": img.width() * sc,
                "h": img.height() * sc,
                "su": float(row["su"]),
                "sv": float(row["sv"]),
                "base_deg": float(row["base_deg"]),
            })
    return {"left": left_cels, "right": right_cels}


def init_baseball_cels(rig) -> list[dict]:
    """加载「挥棒球棍」6 阶一体双胖袖共握粉紫薄荷星纹棒球棍。"""
    spec = load_fallback_props_config(rig)["cels"]["baseball"]
    cels: list[dict] = []
    for row in spec["frames"]:
        img = rig.props.get(row["key"])
        if img is None or img.isNull():
            return []
        sc = float(row["scale"])
        cels.append({
            "img": img,
            "w": img.width() * sc,
            "h": img.height() * sc,
            "su": float(row["su"]),
            "sv": float(row["sv"]),
            "base_deg": float(row.get("base_deg", 0.0)),
        })
    return cels


def init_pet_cat_cels(rig) -> dict:
    """加载「怀抱撸黑猫」右臂稳抱睁眼/眯眼小黑猫 + 左臂 4 阶温柔顺毛抚摸与贴贴抱紧。"""
    spec = load_fallback_props_config(rig)["cels"]["pet_cat"]
    cat_open = rig.props.get(spec["hug_open_key"])
    cat_happy = rig.props.get(spec["hug_happy_key"])
    if cat_open is None or cat_open.isNull() or cat_happy is None or cat_happy.isNull():
        return {}
    cat_sc = float(spec["cat_target_w"]) / max(1.0, cat_open.width())
    cat_su = float(spec["cat_su"])
    cat_sv = float(spec["cat_sv"])
    cat_deg = float(spec["cat_base_deg"])
    hug_open = {
        "img": cat_open,
        "w": cat_open.width() * cat_sc,
        "h": cat_open.height() * cat_sc,
        "su": cat_su,
        "sv": cat_sv,
        "base_deg": cat_deg,
    }
    hug_happy = {
        "img": cat_happy,
        "w": cat_happy.width() * cat_sc,
        "h": cat_happy.height() * cat_sc,
        "su": cat_su,
        "sv": cat_sv,
        "base_deg": cat_deg,
    }
    target_mint = float(spec["target_mint"])
    pets: list[dict] = []
    for row in spec["pets"]:
        img = rig.props.get(row["key"])
        if img is None or img.isNull():
            return {}
        sc = target_mint / max(1.0, float(row["mint_px"]))
        pets.append({
            "img": img,
            "w": img.width() * sc,
            "h": img.height() * sc,
            "su": float(row["su"]),
            "sv": float(row["sv"]),
            "base_deg": float(row["base_deg"]),
        })
    return {"hug_open": hug_open, "hug_happy": hug_happy, "pets": pets}


# ==================== 动作弹簧组工厂 ====================

def build_springs_from_config(group: str) -> dict[str, _ScalarSpring]:
    """按 JSON 配置中的弹簧组名批量构造 120Hz 阻尼弹簧字典。"""
    entries = load_fallback_props_config()["springs"][group]
    return {
        key: _ScalarSpring(float(item["value"]), freq=float(item["freq"]), damp=float(item["damp"]))
        for key, item in entries.items()
    }


def make_boxing_springs() -> dict[str, _ScalarSpring]:
    """打拳击全通道 120Hz 阻尼弹簧组（驱动 6 阶一体手绘臂进度 + 身体/头部/连续眼部）。"""
    return build_springs_from_config("boxing")


def make_gaming_springs() -> dict[str, _ScalarSpring]:
    """打游戏全通道 120Hz 阻尼弹簧组（盘腿坐姿摇摆 + 手柄搓动 + 专注追屏眼神）。"""
    return build_springs_from_config("gaming")


def make_dj_springs() -> dict[str, _ScalarSpring]:
    """打 DJ 搓盘全通道 120Hz 阻尼弹簧组。"""
    return build_springs_from_config("dj")


def make_singing_springs() -> dict[str, _ScalarSpring]:
    """拿麦唱歌全通道 120Hz 阻尼弹簧组。"""
    return build_springs_from_config("singing")


def make_eating_springs() -> dict[str, _ScalarSpring]:
    """干饭时间全通道 120Hz 阻尼弹簧组。"""
    return build_springs_from_config("eating")


def make_tambourine_springs() -> dict[str, _ScalarSpring]:
    return build_springs_from_config("tambourine")


def make_maracas_springs() -> dict[str, _ScalarSpring]:
    return build_springs_from_config("maracas")


def make_baseball_springs() -> dict[str, _ScalarSpring]:
    return build_springs_from_config("baseball")


def make_pet_cat_springs() -> dict[str, _ScalarSpring]:
    return build_springs_from_config("pet_cat")


# ==================== 公共道具 / 特效绘制辅助 ====================

def _paint_arm_cel(
    p: QPainter,
    cel: dict,
    shoulder: tuple[float, float],
    angle_deg: float,
    *,
    shift_x: float = 0.0,
    shift_y: float = 0.0,
    scale: float = 1.0,
) -> None:
    """围绕固定肩帽锚点刚性绘制等长短萌胖袖手臂（严禁拉伸手臂长度！）。"""
    w, h = cel["w"] * scale, cel["h"] * scale
    ax, ay = cel["su"] * w, cel["sv"] * h
    p.save()
    p.translate(shoulder[0] + shift_x, shoulder[1] + shift_y)
    total_ang = cel["base_deg"] + angle_deg
    if abs(total_ang) > 1e-3:
        p.rotate(total_ang)
    p.drawImage(QRectF(-ax, -ay, w, h), cel["img"])
    p.restore()


def _paint_collar_clipped(
    rig,
    p: QPainter,
    pose,
    *,
    squash_x: float,
    squash_y: float,
    left_max_x: float = 236.0,
    right_min_x: float = 272.0,
) -> None:
    """绘制避开中胸道具（麦克风/饭碗/筷子）的左右双肩薄荷蕾丝大圆领遮片，既完美遮肩帽又绝不压道具！"""
    collar = rig.body_collar
    if collar.isNull():
        return
    for rect in (
        QRectF(120.0, 200.0, max(0.0, left_max_x - 120.0), 120.0),
        QRectF(right_min_x, 200.0, max(0.0, 400.0 - right_min_x), 120.0),
    ):
        if rect.width() > 1.0:
            p.save()
            p.setClipRect(rect)
            rig._paint_body(p, pose, armless=True, squash_x=squash_x, squash_y=squash_y, override_img=collar)
            p.restore()


def _paint_hearts(p: QPainter, c: float, T: float, intensity: float, alpha: float) -> None:
    """怀抱撸黑猫呼噜呼噜时从脸颊两侧外缘轻盈飘起 3 颗治愈系水彩樱花粉小爱心。"""
    if alpha <= 0.02 or intensity <= 0.04:
        return
    specs = load_fallback_props_config()["particles"]["hearts"]
    p.save()
    for item in specs:
        off = float(item["off"])
        x0 = float(item["x0"])
        y0 = float(item["y0"])
        dx = float(item["dx"])
        rise = float(item["rise"])
        col = QColor(*item["rgb"])
        u = ((c / T) * 1.8 + off) % 1.0
        fade = (math.sin(u * math.pi) ** 0.7) * intensity * alpha
        if fade <= 0.04:
            continue
        p.save()
        p.setOpacity(p.opacity() * _clamp(fade * 0.88, 0.0, 0.90))
        p.translate(x0 + dx * u + math.sin(u * math.tau) * 4.0, y0 - rise * u)
        p.rotate(math.sin(u * math.tau) * 10.0)
        sc = 0.65 + 0.42 * math.sin(u * math.pi)
        p.scale(sc, sc)
        heart = QPainterPath(QPointF(0.0, 5.5))
        heart.cubicTo(-9.0, -0.5, -8.5, -8.5, -3.5, -8.5)
        heart.cubicTo(-0.8, -8.5, 0.0, -5.8, 0.0, -4.5)
        heart.cubicTo(0.0, -5.8, 0.8, -8.5, 3.5, -8.5)
        heart.cubicTo(8.5, -8.5, 9.0, -0.5, 0.0, 5.5)
        p.setPen(QPen(QColor(132, 98, 114, 210), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(col)
        p.drawPath(heart)
        p.restore()
    p.restore()

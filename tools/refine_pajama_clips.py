"""居家睡衣 9 套 24fps 视频切片离线一致性分析、温和精修与脚底锚点校准工具。

特点：
- 零第三方图像库依赖：仅依赖 Python 标准库 + PySide6.QtGui（使用 C 级字节查表与位掩码实现高速处理）；
- 严格仅作用于实心像素（alpha > 128），所有半透明抗锯齿边缘（alpha <= 128）与 Alpha 通道 100% 保持原样；
- 采用保护高光与暗部的软膝 Gamma 亮度匹配 + 正弦中调色温微调 + 极克制过锐收敛，杜绝过曝与色偏；
- 支持 `--dry-run`（默认，只读输出前后指标对比）与 `--apply`（原子写入 `.tmp` 校验后再 `os.replace` 替换）。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import sys
import time
from zipfile import ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, Qt
from PySide6.QtGui import QImage, QImageReader, QImageWriter, QPainter
from PySide6.QtWidgets import QApplication

from motion import Pose
from pajama_rig import PajamaPuppetRig
from render_effects import capture_contact_shadows
from skin_manifest import get_skin_spec


_PIVOT_Y = 492.0
_TARGET_FOOT_Y = 488.0
_MASK_GT_128 = bytes(255 if i > 128 else 0 for i in range(256))

# 温和精修安全上限：宁可克制保守，绝不过曝高光、洗白黑猫或引入色偏
_LUM_BLEND_RATIO = 0.72
_GAMMA_MIN = 0.88
_GAMMA_MAX = 1.08
_RB_BLEND_RATIO = 0.75
_RB_SHIFT_MAX = 4.5
_SHARP_SOFTEN_THRESHOLD = 37.5
_SHARP_TARGET = 34.5
_SOFTEN_MIX_MAX = 0.16


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _ensure_qt_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
        app.setQuitOnLastWindowClosed(False)
    return app


def _decode_webp(data: bytes, *, target_px: int | None = None) -> QImage:
    ba = QByteArray(data)
    buf = QBuffer()
    buf.setData(ba)
    if not buf.open(QBuffer.ReadOnly):
        return QImage()
    try:
        reader = QImageReader(buf, b"webp")
        if target_px is not None:
            src_size = reader.size()
            if src_size.isValid() and (src_size.width() > target_px or src_size.height() > target_px):
                scaled = src_size.scaled(target_px, target_px, Qt.KeepAspectRatio)
                if scaled.isValid():
                    reader.setScaledSize(scaled)
        img = reader.read()
    finally:
        buf.close()
    return img


def _encode_webp(image: QImage, *, quality: int = 92) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    if not buf.open(QBuffer.WriteOnly):
        raise RuntimeError("无法打开内存缓冲编码 WebP")
    try:
        writer = QImageWriter(buf, b"webp")
        writer.setQuality(int(_clamp(quality, 60, 100)))
        if not writer.write(image):
            raise RuntimeError(f"WebP 编码失败: {writer.errorString()}")
    finally:
        buf.close()
    return bytes(ba)


def measure_image_metrics(image: QImage, *, y_offset: int = 0, sample_step: int = 2) -> dict[str, float]:
    """统计透明图中 alpha > 128 实心区的亮度、色温 (R-B)、内部锐度与脚底/头顶边界。"""
    rgba = image if image.format() == QImage.Format_RGBA8888 else image.convertToFormat(QImage.Format_RGBA8888)
    w, h, bpl = rgba.width(), rgba.height(), rgba.bytesPerLine()
    raw = bytes(rgba.constBits())

    top_y = h
    foot_y = -1
    for y in range(h):
        row_a = raw[y * bpl + 3 : y * bpl + w * 4 : 4]
        if row_a and max(row_a) > 128:
            if y < top_y:
                top_y = y
            foot_y = y

    r_sum = g_sum = b_sum = l_sum = 0.0
    cnt = 0
    sharp_sum = 0.0
    sharp_cnt = 0
    step = max(1, int(sample_step))

    for y in range(1, h - 1, step):
        row_off = y * bpl
        up_off = (y - 1) * bpl
        dn_off = (y + 1) * bpl
        for x in range(1, w - 1, step):
            o = row_off + x * 4
            if raw[o + 3] > 128:
                rr, gg, bb = raw[o], raw[o + 1], raw[o + 2]
                r_sum += rr
                g_sum += gg
                b_sum += bb
                lum = 0.299 * rr + 0.587 * gg + 0.114 * bb
                l_sum += lum
                cnt += 1
                if (
                    raw[o - 4 + 3] > 128
                    and raw[o + 4 + 3] > 128
                    and raw[up_off + x * 4 + 3] > 128
                    and raw[dn_off + x * 4 + 3] > 128
                ):
                    ol, orr = o - 4, o + 4
                    ou, od = up_off + x * 4, dn_off + x * 4
                    ll = 0.299 * raw[ol] + 0.587 * raw[ol + 1] + 0.114 * raw[ol + 2]
                    lr = 0.299 * raw[orr] + 0.587 * raw[orr + 1] + 0.114 * raw[orr + 2]
                    lu = 0.299 * raw[ou] + 0.587 * raw[ou + 1] + 0.114 * raw[ou + 2]
                    ld = 0.299 * raw[od] + 0.587 * raw[od + 1] + 0.114 * raw[od + 2]
                    sharp_sum += abs(4.0 * lum - ll - lr - lu - ld)
                    sharp_cnt += 1

    denom = max(1, cnt)
    mr, mg, mb = r_sum / denom, g_sum / denom, b_sum / denom
    ml = l_sum / denom
    return {
        "lum": round(ml, 3),
        "r": round(mr, 3),
        "g": round(mg, 3),
        "b": round(mb, 3),
        "rb": round(mr - mb, 3),
        "sharp": round(sharp_sum / max(1, sharp_cnt), 3),
        "foot_y": float(foot_y - y_offset) if foot_y >= 0 else -1.0,
        "top_y": float(top_y - y_offset) if top_y < h else -1.0,
        "opaque_samples": float(cnt),
    }


def measure_rig_reference(assets_root: Path) -> dict[str, float]:
    """以无影睡衣分层骨骼站立帧（512px）作为亮度/色温/脚底基准。"""
    _ensure_qt_app()
    rig = PajamaPuppetRig(Path(assets_root) / "skins" / "pajama" / "rig")
    with capture_contact_shadows():
        img = rig.render_daily(512, Pose(), dpr=1.0)
    return measure_image_metrics(img, y_offset=5, sample_step=2)


def build_channel_luts(gamma: float, rb_shift_r: float, rb_shift_b: float) -> tuple[bytes, bytes, bytes]:
    """构造高光/暗部保形的 256 级 RGB 查找表（v=0 与 v=255 严格不动）。"""
    lut_r = bytearray(256)
    lut_g = bytearray(256)
    lut_b = bytearray(256)
    for v in range(256):
        norm = v / 255.0
        base = 255.0 * (norm ** gamma)
        # 正弦中调包络：黑线(0)与高光白(255)零色偏，仅温柔校准肤色与衣料中调色温
        mid_bell = math.sin(math.pi * norm)
        lut_r[v] = int(round(_clamp(base + rb_shift_r * mid_bell, 0.0, 255.0)))
        lut_g[v] = int(round(_clamp(base, 0.0, 255.0)))
        lut_b[v] = int(round(_clamp(base + rb_shift_b * mid_bell, 0.0, 255.0)))
    return bytes(lut_r), bytes(lut_g), bytes(lut_b)


def compute_refinement_plan(clip_metrics: dict[str, float], ref_metrics: dict[str, float]) -> dict:
    """根据当前切片与睡衣骨骼基准指标计算保守、防过曝的精修参数方案。"""
    cur_lum = max(32.0, min(245.0, float(clip_metrics["lum"])))
    ref_lum = max(32.0, min(245.0, float(ref_metrics["lum"])))
    target_lum = cur_lum + (ref_lum - cur_lum) * _LUM_BLEND_RATIO
    raw_gamma = math.log(target_lum / 255.0) / math.log(cur_lum / 255.0)
    gamma = _clamp(raw_gamma, _GAMMA_MIN, _GAMMA_MAX)

    cur_rb = float(clip_metrics["rb"])
    ref_rb = float(ref_metrics["rb"])
    # 亮度 gamma 轻微提升时会按比例略微拉大 |R-B|，预估后再计算残余色温差
    est_r = 255.0 * ((max(1.0, float(clip_metrics["r"])) / 255.0) ** gamma)
    est_b = 255.0 * ((max(1.0, float(clip_metrics["b"])) / 255.0) ** gamma)
    est_rb = est_r - est_b
    delta_rb = (ref_rb - est_rb) * _RB_BLEND_RATIO
    # 仅中调包络平均增益约 0.65，折算为对称红/蓝偏移并严格钳位
    half_shift = _clamp((delta_rb / 0.65) * 0.5, -_RB_SHIFT_MAX, _RB_SHIFT_MAX)
    rb_shift_r = round(half_shift, 3)
    rb_shift_b = round(-half_shift, 3)

    cur_sharp = float(clip_metrics["sharp"])
    if cur_sharp > _SHARP_SOFTEN_THRESHOLD:
        excess = cur_sharp - _SHARP_TARGET
        soften_mix = round(_clamp(excess / 55.0, 0.0, _SOFTEN_MIX_MAX), 3)
    else:
        soften_mix = 0.0

    lut_r, lut_g, lut_b = build_channel_luts(gamma, rb_shift_r, rb_shift_b)
    return {
        "gamma": round(gamma, 4),
        "rb_shift_r": rb_shift_r,
        "rb_shift_b": rb_shift_b,
        "soften_mix": soften_mix,
        "lut_r": lut_r,
        "lut_g": lut_g,
        "lut_b": lut_b,
    }


def refine_frame_image(image: QImage, plan: dict) -> QImage:
    """对单帧执行严格限于 alpha > 128 实心区的亮度/色温/微锐度一致化精修，100% 保护抗锯齿边缘。"""
    src = image if image.format() == QImage.Format_ARGB32 else image.convertToFormat(QImage.Format_ARGB32)
    w, h = src.width(), src.height()
    bpl = src.bytesPerLine()
    n = w * h
    raw = bytes(src.constBits())
    if bpl != w * 4:
        raw = b"".join(raw[y * bpl : y * bpl + w * 4] for y in range(h))

    # 小端 Format_ARGB32 内存字节序为 B, G, R, A
    b_ch = raw[0::4]
    g_ch = raw[1::4]
    r_ch = raw[2::4]
    a_ch = raw[3::4]

    mask_bytes = a_ch.translate(_MASK_GT_128)
    mi = int.from_bytes(mask_bytes, "little")
    full_bits = (1 << (n * 8)) - 1
    nmi = full_bits ^ mi

    soften_mix = float(plan.get("soften_mix", 0.0) or 0.0)
    if soften_mix > 0.005 and w >= 32 and h >= 32:
        # 仅对内部实心像素（本身与四邻域全部 alpha > 128）混入极克制平滑版本，零边缘渗色
        sw = max(16, (w * 3) // 4)
        sh = max(16, (h * 3) // 4)
        soft = src.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).scaled(
            w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation,
        )
        blended = src.copy()
        with QPainter(blended) as painter:
            painter.setOpacity(_clamp(soften_mix, 0.0, _SOFTEN_MIX_MAX))
            painter.drawImage(0, 0, soft)
        if blended.format() != QImage.Format_ARGB32:
            blended = blended.convertToFormat(QImage.Format_ARGB32)
        b_raw = bytes(blended.constBits())
        if blended.bytesPerLine() != w * 4:
            b_raw = b"".join(b_raw[y * blended.bytesPerLine() : y * blended.bytesPerLine() + w * 4] for y in range(h))
        # 四邻域腐蚀掩码：确保边缘抗锯齿附近 1px 绝不被平滑污染
        row_shift = w * 8
        mi_inner = mi & (mi << 8) & (mi >> 8) & (mi << row_shift) & (mi >> row_shift) & full_bits
        nmi_inner = full_bits ^ mi_inner
        b_ch = ((int.from_bytes(b_raw[0::4], "little") & mi_inner) | (int.from_bytes(b_ch, "little") & nmi_inner)).to_bytes(n, "little")
        g_ch = ((int.from_bytes(b_raw[1::4], "little") & mi_inner) | (int.from_bytes(g_ch, "little") & nmi_inner)).to_bytes(n, "little")
        r_ch = ((int.from_bytes(b_raw[2::4], "little") & mi_inner) | (int.from_bytes(r_ch, "little") & nmi_inner)).to_bytes(n, "little")

    lut_r = plan["lut_r"]
    lut_g = plan["lut_g"]
    lut_b = plan["lut_b"]

    b_out = ((int.from_bytes(b_ch.translate(lut_b), "little") & mi) | (int.from_bytes(b_ch, "little") & nmi)).to_bytes(n, "little")
    g_out = ((int.from_bytes(g_ch.translate(lut_g), "little") & mi) | (int.from_bytes(g_ch, "little") & nmi)).to_bytes(n, "little")
    r_out = ((int.from_bytes(r_ch.translate(lut_r), "little") & mi) | (int.from_bytes(r_ch, "little") & nmi)).to_bytes(n, "little")

    out_buf = bytearray(n * 4)
    out_buf[0::4] = b_out
    out_buf[1::4] = g_out
    out_buf[2::4] = r_out
    out_buf[3::4] = a_ch  # Alpha 通道逐字节原样保留

    out_img = QImage(out_buf, w, h, w * 4, QImage.Format_ARGB32)
    return out_img.copy()


def analyze_clip(
    zip_path: Path,
    calibration: tuple[float, float, float],
    *,
    sample_frames: int = 24,
    foot_step: int = 2,
) -> dict:
    """采样测量单个 clip.zip 的亮度/色温/锐度与 512px 脚底中位数并计算校准 dy。"""
    _ensure_qt_app()
    dx, dy, sc = (float(calibration[0]), float(calibration[1]), float(calibration[2]))
    with ZipFile(zip_path, "r") as zf:
        meta = json.loads(zf.read("meta.json").decode("utf-8"))
        n = int(meta["frames"])
        fps = float(meta.get("fps", 24.0))
        size = int(meta.get("size", 1024))

        metric_indices = sorted(set(
            [0, n - 1] + [int(i * (n - 1) / max(1, sample_frames - 1)) for i in range(sample_frames)]
        ))
        foot_indices = sorted(set(list(range(0, n, max(1, foot_step))) + [n - 1]))
        all_indices = sorted(set(metric_indices) | set(foot_indices))
        metric_set = set(metric_indices)

        lums, rs, gs, bs, rbs, sharps = [], [], [], [], [], []
        raw_foots: list[float] = []
        for idx in all_indices:
            img = _decode_webp(zf.read(f"{idx:04d}.webp"), target_px=512)
            if img.isNull():
                raise ValueError(f"{zip_path.name} 第 {idx} 帧解码失败")
            if idx in metric_set:
                m = measure_image_metrics(img, y_offset=0, sample_step=2)
                lums.append(m["lum"])
                rs.append(m["r"])
                gs.append(m["g"])
                bs.append(m["b"])
                rbs.append(m["rb"])
                sharps.append(m["sharp"])
                raw_foots.append(m["foot_y"] * 512.0 / max(1, img.height()))
            else:
                rgba = img.convertToFormat(QImage.Format_RGBA8888)
                w, h, bpl = rgba.width(), rgba.height(), rgba.bytesPerLine()
                raw = bytes(rgba.constBits())
                fy = -1
                for y in range(h - 1, -1, -1):
                    if max(raw[y * bpl + 3 : y * bpl + w * 4 : 4]) > 128:
                        fy = y
                        break
                if fy >= 0:
                    raw_foots.append(fy * 512.0 / max(1, h))

    raw_foots.sort()
    med_raw_foot = raw_foots[len(raw_foots) // 2] if raw_foots else _TARGET_FOOT_Y
    cur_ren_foot = _PIVOT_Y + dy + (med_raw_foot - _PIVOT_Y) * sc
    rec_dy = round(_TARGET_FOOT_Y - _PIVOT_Y - (med_raw_foot - _PIVOT_Y) * sc, 1)
    rec_ren_foot = _PIVOT_Y + rec_dy + (med_raw_foot - _PIVOT_Y) * sc

    return {
        "frames": n,
        "fps": fps,
        "size": size,
        "calibration": (dx, dy, sc),
        "lum": round(sum(lums) / max(1, len(lums)), 2),
        "r": round(sum(rs) / max(1, len(rs)), 2),
        "g": round(sum(gs) / max(1, len(gs)), 2),
        "b": round(sum(bs) / max(1, len(bs)), 2),
        "rb": round(sum(rbs) / max(1, len(rbs)), 2),
        "sharp": round(sum(sharps) / max(1, len(sharps)), 2),
        "med_raw_foot": round(med_raw_foot, 2),
        "cur_ren_foot": round(cur_ren_foot, 2),
        "recommended_dy": rec_dy,
        "recommended_ren_foot": round(rec_ren_foot, 2),
    }


def refine_clip_archive(
    zip_path: Path,
    plan: dict,
    *,
    quality: int = 92,
    workers: int = 0,
) -> dict:
    """并发精修单个 clip.zip 的全部帧并原子写入替换，保证帧数/尺寸/透明角点 100% 校验通过。"""
    _ensure_qt_app()
    zip_path = Path(zip_path)
    t0 = time.perf_counter()

    with ZipFile(zip_path, "r") as zf:
        meta_bytes = zf.read("meta.json")
        meta = json.loads(meta_bytes.decode("utf-8"))
        n = int(meta["frames"])
        expected_size = int(meta.get("size", 1024))
        raw_frames = [zf.read(f"{idx:04d}.webp") for idx in range(n)]

    max_workers = int(workers) if workers and workers > 0 else max(2, min(8, (os.cpu_count() or 4)))

    def _process_one(raw_webp: bytes) -> bytes:
        img = _decode_webp(raw_webp, target_px=None)
        if img.isNull():
            raise ValueError("帧解码失败")
        if img.width() != expected_size or img.height() != expected_size:
            raise ValueError(f"帧尺寸异常: {img.width()}x{img.height()} != {expected_size}")
        refined = refine_frame_image(img, plan)
        # 校验四角透明零渗漏
        for cx, cy in ((0, 0), (expected_size - 1, 0), (0, expected_size - 1), (expected_size - 1, expected_size - 1)):
            if img.pixelColor(cx, cy).alpha() == 0 and refined.pixelColor(cx, cy).alpha() != 0:
                raise ValueError(f"透明角点 ({cx},{cy}) 发生渗漏")
        return _encode_webp(refined, quality=quality)

    if max_workers <= 1:
        encoded_frames = [_process_one(b) for b in raw_frames]
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            encoded_frames = list(pool.map(_process_one, raw_frames))

    if len(encoded_frames) != n:
        raise RuntimeError(f"帧数不匹配: {len(encoded_frames)} != {n}")

    tmp_path = zip_path.with_suffix(".zip.tmp")
    try:
        with ZipFile(tmp_path, "w", compression=ZIP_STORED) as out_zf:
            out_zf.writestr("meta.json", meta_bytes)
            for idx, data in enumerate(encoded_frames):
                out_zf.writestr(f"{idx:04d}.webp", data)
        # 落盘前完整性二次验签：确认可读、帧数一致、首尾帧可解码且四角透明
        with ZipFile(tmp_path, "r") as check_zf:
            check_meta = json.loads(check_zf.read("meta.json").decode("utf-8"))
            if int(check_meta["frames"]) != n:
                raise RuntimeError("校验失败：meta.json 帧数异常")
            for idx in (0, n // 2, n - 1):
                im = _decode_webp(check_zf.read(f"{idx:04d}.webp"))
                if im.isNull() or im.width() != expected_size or im.height() != expected_size:
                    raise RuntimeError(f"校验失败：第 {idx} 帧尺寸或解码异常")
                if im.pixelColor(2, 2).alpha() != 0:
                    raise RuntimeError(f"校验失败：第 {idx} 帧左上角非透明")
        os.replace(tmp_path, zip_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return {
        "frames": n,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "bytes": zip_path.stat().st_size,
    }


def run_refinement(
    assets_root: Path,
    *,
    apply: bool = False,
    actions: list[str] | None = None,
    quality: int = 92,
    workers: int = 0,
) -> dict:
    """执行全量或指定动作的分析（dry-run）与可选原子精修（apply），返回完整量化报告。"""
    assets_root = Path(assets_root)
    spec = get_skin_spec("pajama", assets_root=assets_root)
    ref = measure_rig_reference(assets_root)
    action_keys = sorted(spec.actions.keys())
    if actions:
        wanted = set(actions)
        action_keys = [k for k in action_keys if k in wanted]

    rows: list[dict] = []
    actions_dir = assets_root / (spec.asset_root or "skins/pajama") / "actions"
    for act_key in action_keys:
        act_spec = spec.actions[act_key]
        zip_path = actions_dir / act_spec.folder / "clip.zip"
        if not zip_path.is_file():
            continue
        before = analyze_clip(zip_path, act_spec.calibration)
        plan = compute_refinement_plan(before, ref)
        entry = {
            "action": act_key,
            "folder": act_spec.folder,
            "zip_path": str(zip_path),
            "before": before,
            "plan": {
                "gamma": plan["gamma"],
                "rb_shift_r": plan["rb_shift_r"],
                "rb_shift_b": plan["rb_shift_b"],
                "soften_mix": plan["soften_mix"],
            },
            "after": None,
            "apply_info": None,
        }
        if apply:
            entry["apply_info"] = refine_clip_archive(zip_path, plan, quality=quality, workers=workers)
            new_cal = (act_spec.calibration[0], before["recommended_dy"], act_spec.calibration[2])
            entry["after"] = analyze_clip(zip_path, new_cal)
        rows.append(entry)

    return {"reference": ref, "applied": bool(apply), "rows": rows}


def _print_report(report: dict) -> None:
    ref = report["reference"]
    print(
        f"[Rig Reference] lum={ref['lum']:.2f}  R-B={ref['rb']:+.2f}  "
        f"sharp={ref['sharp']:.2f}  foot_y={ref['foot_y']:.1f}"
    )
    if report["applied"]:
        print(
            f"{'Action':14s} | {'Lum B->A':15s} | {'R-B B->A':17s} | "
            f"{'Sharp B->A':15s} | {'FootY B->A':15s} | {'Rec dy':6s} | {'Time':5s}"
        )
        print("-" * 104)
        for row in report["rows"]:
            b, a = row["before"], row["after"]
            dt = row["apply_info"]["elapsed_s"]
            print(
                f"{row['action']:14s} | {b['lum']:6.2f}->{a['lum']:6.2f} | "
                f"{b['rb']:+6.2f}->{a['rb']:+6.2f}   | "
                f"{b['sharp']:6.2f}->{a['sharp']:6.2f} | "
                f"{b['cur_ren_foot']:6.1f}->{a['cur_ren_foot']:6.1f} | "
                f"{b['recommended_dy']:+6.1f} | {dt:4.1f}s"
            )
    else:
        print(
            f"{'Action':14s} | {'Lum':6s} | {'R-B':7s} | {'Sharp':6s} | "
            f"{'CurFoot':7s} | {'RecDy':6s} | {'Gamma':6s} | {'dR/dB':11s} | {'Soft':5s}"
        )
        print("-" * 96)
        for row in report["rows"]:
            b, p = row["before"], row["plan"]
            print(
                f"{row['action']:14s} | {b['lum']:6.2f} | {b['rb']:+7.2f} | {b['sharp']:6.2f} | "
                f"{b['cur_ren_foot']:7.1f} | {b['recommended_dy']:+6.1f} | "
                f"{p['gamma']:6.4f} | {p['rb_shift_r']:+5.2f}/{p['rb_shift_b']:+5.2f} | {p['soften_mix']:5.3f}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="居家睡衣 9 套 24fps 视频切片一致性分析与温和精修工具")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="仅分析指标并输出拟议精修方案（默认，不写盘）")
    mode.add_argument("--apply", action="store_true", help="原子更新 9 套 clip.zip 并输出修前后量化对比")
    parser.add_argument("--assets-root", type=Path, default=ROOT / "assets", help="assets 目录路径")
    parser.add_argument("--actions", type=str, default="", help="逗号分隔的动作键子集（默认全部 9 套）")
    parser.add_argument("--quality", type=int, default=92, help="WebP 输出质量 (60-100，默认 92)")
    parser.add_argument("--workers", type=int, default=0, help="并发线程数（默认按 CPU 核数自动选择）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出完整报告")
    args = parser.parse_args(argv)

    action_list = [x.strip() for x in args.actions.split(",") if x.strip()] if args.actions else None
    report = run_refinement(
        args.assets_root,
        apply=bool(args.apply),
        actions=action_list,
        quality=args.quality,
        workers=args.workers,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""R3 Wave 3A 美术资产去白边/去白雾清洗与 B2 预乘 Alpha 缩放管线综合验收测试。

环境兼容设计：
  - 核心资产像素核验基于 PySide6.QtGui.QImage（不依赖 Pillow/numpy/scipy），
    在项目 .venv 下 100% 实测真实资产与 B2 预乘缩放链路；
  - 直接导入 clean_r3_art_assets / PIL 内核的算法白盒单测使用 skipUnless 门控，
    在系统 Python（含 PIL+numpy+scipy）下自动全量执行。
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import optimize_release_assets

HAS_QT = importlib.util.find_spec("PySide6") is not None
HAS_PIL = importlib.util.find_spec("PIL") is not None
HAS_CLEAN_DEPS = all(importlib.util.find_spec(m) is not None for m in ("PIL", "numpy", "scipy"))

if HAS_QT:
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

# C 级 bytes.translate 查表：用于零 numpy 高速统计 RGBA8888 边缘与实心像素
_TBL_EDGE = bytes(1 if 10 <= v <= 210 else 0 for v in range(256))
_TBL_SOLID = bytes(1 if v >= 245 else 0 for v in range(256))
_TBL_VIS = bytes(1 if v >= 10 else 0 for v in range(256))

_ALL_PAJAMA_ACTIONS = (
    "baseball",
    "boxing",
    "dj",
    "eating",
    "gaming",
    "maracas",
    "pet_cat",
    "singing",
    "tambourine",
)

_TOUCHING_FEATHER_SPECS = {
    "boxing": ("left",),
    "gaming": ("left", "right"),
    "pet_cat": ("bottom",),
    "baseball": ("left", "right"),
}


def _qimage_rgba_bytes(img: "QImage") -> tuple[bytes, int, int]:
    """将 QImage 转为紧凑无行填充的 RGBA8888 字节流。"""
    rgba = img if img.format() == QImage.Format_RGBA8888 else img.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    bpl = rgba.bytesPerLine()
    raw = bytes(rgba.constBits())
    if bpl == w * 4:
        return raw[: w * h * 4], w, h
    row_bytes = w * 4
    return b"".join(raw[y * bpl : y * bpl + row_bytes] for y in range(h)), w, h


def _measure_qimage_halo(img: "QImage") -> dict[str, float | int]:
    """纯 Qt + 标准库高速测算边缘白晕率（10 <= A <= 210 且 Luma > 225, Sat < 28）。"""
    buf, w, h = _qimage_rgba_bytes(img)
    alphas = buf[3::4]
    edge_mask = alphas.translate(_TBL_EDGE)
    edge_px = edge_mask.count(1)
    solid_px = alphas.translate(_TBL_SOLID).count(1)
    vis_px = alphas.translate(_TBL_VIS).count(1)

    halo_px = 0
    pos = edge_mask.find(1)
    while pos != -1:
        off = pos * 4
        r = buf[off]
        g = buf[off + 1]
        b = buf[off + 2]
        # 整数精确等价：299*R + 587*G + 114*B > 225000 且 max-min < 28
        if 299 * r + 587 * g + 114 * b > 225000:
            hi = r if r >= g else g
            if b > hi:
                hi = b
            lo = r if r <= g else g
            if b < lo:
                lo = b
            if hi - lo < 28:
                halo_px += 1
        pos = edge_mask.find(1, pos + 1)

    return {
        "width": w,
        "height": h,
        "edge_px": edge_px,
        "halo_px": halo_px,
        "halo_pct": 100.0 * halo_px / max(1, edge_px),
        "solid_px": solid_px,
        "vis_px": vis_px,
    }


@unittest.skipUnless(HAS_QT, "Requires PySide6")
class R3Wave3CleanedAssetsPixelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.pajama_dir = ROOT / "assets" / "skins" / "pajama" / "actions"
        cls.term_dir = ROOT / "assets" / "term-art"

    def test_all_9_pajama_clips_white_halo_below_3_percent_and_intact(self):
        """全部 9 套睡衣 clip.zip 的边缘白晕率降至 < 3%，且帧数、尺寸、meta.json 与核心主体完好。"""
        for action in _ALL_PAJAMA_ACTIONS:
            clip = self.pajama_dir / action / "clip.zip"
            self.assertTrue(clip.is_file(), f"缺少睡衣动作包: {clip}")
            with zipfile.ZipFile(clip, "r") as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(".webp")]
                self.assertGreaterEqual(len(names), 180, f"{action} 帧数异常不足: {len(names)}")
                self.assertIn("meta.json", zf.namelist(), f"{action} 缺少 meta.json")
                meta = json.loads(zf.read("meta.json").decode("utf-8"))
                self.assertEqual(int(meta.get("frames", 0)), len(names), f"{action} meta.json 帧数不匹配")
                self.assertEqual(int(meta.get("size", 0)), 1024, f"{action} meta.json 尺寸异常")

                # 每套均匀抽检 4 帧做逐像素校验
                step = max(1, len(names) // 4)
                sample_names = names[::step][:4]
                halos: list[float] = []
                for fname in sample_names:
                    img = QImage.fromData(zf.read(fname), "WEBP")
                    self.assertFalse(img.isNull(), f"{action}/{fname} 解码失败")
                    self.assertEqual((img.width(), img.height()), (1024, 1024))
                    # 四角保持完全透明
                    for cx, cy in ((2, 2), (1021, 2), (2, 1021), (1021, 1021)):
                        self.assertEqual(img.pixelColor(cx, cy).alpha(), 0, f"{action}/{fname} 角点不透明")
                    m = _measure_qimage_halo(img)
                    self.assertGreater(m["solid_px"], 60_000, f"{action}/{fname} 核心实心主体像素异常偏少")
                    self.assertLess(
                        m["halo_pct"],
                        3.0,
                        f"{action}/{fname} 边缘白晕率超标: {m['halo_pct']:.2f}% >= 3.0%",
                    )
                    halos.append(float(m["halo_pct"]))

                mean_halo = sum(halos) / len(halos)
                self.assertLess(mean_halo, 3.0, f"{action} 平均白晕率超标: {mean_halo:.2f}%")

    def test_4_touching_pajama_clips_have_feathered_outermost_border(self):
        """4 套触边睡衣动作（boxing 左 / gaming 左右 / pet_cat 底 / baseball 左右）最外 1px 边界已柔化消除硬切。"""
        for action, edges in _TOUCHING_FEATHER_SPECS.items():
            clip = self.pajama_dir / action / "clip.zip"
            with zipfile.ZipFile(clip, "r") as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(".webp")]
                step = max(1, len(names) // 6)
                for fname in names[::step][:6]:
                    img = QImage.fromData(zf.read(fname), "WEBP")
                    buf, w, h = _qimage_rgba_bytes(img)
                    alphas = buf[3::4]
                    if "left" in edges:
                        self.assertEqual(max(alphas[0::w]), 0, f"{action}/{fname} 左边界 x=0 未完成柔化渐隐")
                    if "right" in edges:
                        self.assertEqual(max(alphas[w - 1 :: w]), 0, f"{action}/{fname} 右边界 x={w-1} 未完成柔化渐隐")
                    if "bottom" in edges:
                        self.assertEqual(max(alphas[(h - 1) * w : h * w]), 0, f"{action}/{fname} 底边界 y={h-1} 未完成柔化渐隐")

    def test_term_art_24_images_intact_and_white_fog_removed(self):
        """全部 24 张节气图无损可加载、尺寸保持原样，重灾/次重图脏白纸雾大幅清除且前景实心体完整。"""
        all_webps = sorted(self.term_dir.glob("*.webp"))
        self.assertEqual(len(all_webps), 24, f"节气图数量应为 24，实际 {len(all_webps)}")

        # 清洗前重灾/次重图的脏雾像素基线与最低主体实心像素下限
        cleaned_expectations = {
            # (max_halo_px, max_edge_px, min_solid_px)
            "xiaoxue.webp": (5500, 14000, 24000),      # 清洗前 halo_px=51835, edge_px=53323
            "crystal.webp": (4500, 11000, 44000),      # 清洗前 halo_px=27730, edge_px=31800
            "dahan.webp": (4500, 12000, 50000),        # 清洗前 halo_px=25679, edge_px=29210
            "daxue.webp": (3500, 9000, 58000),         # 清洗前 halo_px=13627, edge_px=18099
            "xiaohan.webp": (1200, 12000, 55000),      # 清洗前 halo_px=8540,  edge_px=19672
            "chushu.webp": (3500, 14000, 43000),       # 清洗前 halo_px=10118, edge_px=17239
            "lidong.webp": (200, 6500, 110000),        # 清洗前 halo_px=292,   edge_px=9397
            "shuangjiang.webp": (250, 15500, 68000),   # 清洗前 edge_px=18004
            "hanlu.webp": (200, 22000, 43000),         # 清洗前 edge_px=28971
            "bailu.webp": (1200, 25000, 14000),        # 清洗前 edge_px=28775
        }

        for wp in all_webps:
            img = QImage(str(wp))
            self.assertFalse(img.isNull(), f"节气图解码失败: {wp.name}")
            self.assertGreaterEqual(max(img.width(), img.height()), 300, f"节气图尺寸异常: {wp.name}")
            m = _measure_qimage_halo(img)
            self.assertGreater(m["vis_px"], 15_000, f"节气图可见主体过少: {wp.name}")

            if wp.name in cleaned_expectations:
                max_halo_px, max_edge_px, min_solid_px = cleaned_expectations[wp.name]
                self.assertLessEqual(
                    m["halo_px"],
                    max_halo_px,
                    f"{wp.name} 残留白雾像素偏高: {m['halo_px']} > {max_halo_px}",
                )
                self.assertLessEqual(
                    m["edge_px"],
                    max_edge_px,
                    f"{wp.name} 边缘半透明带偏大: {m['edge_px']} > {max_edge_px}",
                )
                self.assertGreaterEqual(
                    m["solid_px"],
                    min_solid_px,
                    f"{wp.name} 实心前景被误损: {m['solid_px']} < {min_solid_px}",
                )

        # 重点保护图（透明蜻蜓翅、柔和白羽毛）完好未损
        for protected, min_vis in (("dragonfly.webp", 30_000), ("feather.webp", 55_000)):
            m = _measure_qimage_halo(QImage(str(self.term_dir / protected)))
            self.assertGreaterEqual(m["vis_px"], min_vis, f"保护资产 {protected} 可见像素受损")


class R3Wave3PremultipliedReleaseOptimizerTests(unittest.TestCase):
    def test_api_contract_and_gif_defaults_upgraded(self):
        """校验 optimize_release_assets 已导出 _resize_rgba_premultiplied 且 GIF 默认参数升级至 320/88。"""
        self.assertTrue(callable(getattr(optimize_release_assets, "_resize_rgba_premultiplied", None)))
        sig = inspect.signature(optimize_release_assets._encode_gif_to_anim_webp)
        self.assertEqual(sig.parameters["max_edge"].default, 320)
        self.assertEqual(sig.parameters["quality"].default, 88)

    def test_premultiplied_resize_eliminates_black_and_white_edge_bleed(self):
        """通过带 Pillow 的解释器实测 _resize_rgba_premultiplied 与 _encode_gif_to_anim_webp 无黑边/白边渗色。"""
        pillow_py = optimize_release_assets.find_pillow_python()
        if pillow_py is None:
            self.skipTest("当前环境未找到装有 Pillow 的 Python 解释器")

        probe_code = r"""
import io
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, sys.argv[1])
import optimize_release_assets as ora
from PIL import Image

def make_sample(bg_rgba):
    im = Image.new("RGBA", (128, 128), bg_rgba)
    px = im.load()
    for y in range(28, 100):
        for x in range(28, 100):
            px[x, y] = (216, 48, 64, 255)
    return im

out_black = ora._resize_rgba_premultiplied(make_sample((0, 0, 0, 0)), (63, 63))
out_white = ora._resize_rgba_premultiplied(make_sample((255, 255, 255, 0)), (63, 63))
out_green = ora._resize_rgba_premultiplied(make_sample((0, 255, 0, 0)), (63, 63))

assert out_black.size == (63, 63) and out_black.mode == "RGBA"
# 三种不同透明背景 RGB 在预乘缩放后必须输出完全一致的无渗色边缘
assert out_black.tobytes() == out_white.tobytes(), "透明黑/白背景缩放结果不一致，存在颜色渗漏！"
assert out_black.tobytes() == out_green.tobytes(), "透明黑/绿背景缩放结果不一致，存在颜色渗漏！"

# 检验半透明抗锯齿边缘 RGB 严格贴近真实前景色 (216, 48, 64)，无暗边/白边污染
edge_pixels = [
    (r, g, b)
    for (r, g, b, a) in out_black.getdata()
    if 25 <= a <= 230
]
assert len(edge_pixels) > 20
mean_r = sum(p[0] for p in edge_pixels) / len(edge_pixels)
mean_g = sum(p[1] for p in edge_pixels) / len(edge_pixels)
mean_b = sum(p[2] for p in edge_pixels) / len(edge_pixels)
assert abs(mean_r - 216) < 8, f"红通道偏移: {mean_r}"
assert abs(mean_g - 48) < 8, f"绿通道偏移: {mean_g}"
assert abs(mean_b - 64) < 8, f"蓝通道偏移: {mean_b}"

# 检验 _encode_gif_to_anim_webp 默认参数（max_edge=320, quality=88）能无损保留 320px 并缩放 360px -> 320px
with tempfile.TemporaryDirectory(prefix="miku_gif_premul_") as td:
    gif320 = Path(td) / "text_320.gif"
    gif360 = Path(td) / "big_360.gif"
    f1 = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
    f2 = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
    for y in range(80, 240):
        for x in range(80, 240):
            f1.putpixel((x, y), (57, 197, 187, 255))
            f2.putpixel((x, y), (240, 120, 150, 255))
    f1.save(gif320, format="GIF", save_all=True, append_images=[f2], duration=80, loop=0, disposal=2)
    raw320 = ora._encode_gif_to_anim_webp(gif320)
    with Image.open(io.BytesIO(raw320)) as dec320:
        assert dec320.size == (320, 320), f"320px GIF 不应被缩小: {dec320.size}"

    b1 = f1.resize((360, 360), Image.Resampling.NEAREST)
    b2 = f2.resize((360, 360), Image.Resampling.NEAREST)
    b1.save(gif360, format="GIF", save_all=True, append_images=[b2], duration=80, loop=0, disposal=2)
    raw360 = ora._encode_gif_to_anim_webp(gif360)
    with Image.open(io.BytesIO(raw360)) as dec360:
        assert dec360.size == (320, 320), f"360px GIF 应默认缩放至 320px: {dec360.size}"
print("PREMUL_OK")
"""
        proc = subprocess.run(
            [str(pillow_py), "-c", probe_code, str(TOOLS_DIR)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"预乘缩放校验失败:\nSTDOUT={proc.stdout}\nSTDERR={proc.stderr}")
        self.assertIn("PREMUL_OK", proc.stdout)


@unittest.skipUnless(HAS_CLEAN_DEPS, "Requires Pillow + numpy + scipy")
class R3Wave3CleaningAlgorithmUnitTests(unittest.TestCase):
    def test_clean_pajama_frame_decontaminates_halo_preserves_solid_and_feathers_border(self):
        import numpy as np
        import clean_r3_art_assets as cleaner

        # 构造模拟白底抠像帧：内部含深青色轮廓 + 纯白睡衣块，外围 2px 纯白半透明白晕，且左侧触边
        arr = np.zeros((128, 128, 4), dtype=np.uint8)
        # 左侧触边实心青色块（x=0..60, y=30..90）+ 内部纯白睡衣块（x=20..45, y=45..75）
        arr[30:90, 0:60] = (57, 197, 187, 255)
        arr[45:75, 20:45] = (250, 250, 250, 255)
        # 在右/上/下外围 2px 构造典型白底污染过渡带
        arr[28:30, 0:62] = (244, 245, 246, 120)
        arr[90:92, 0:62] = (244, 245, 246, 120)
        arr[30:90, 60:62] = (244, 245, 246, 120)

        before = cleaner.measure_rgba_halo(arr)
        self.assertGreater(before["edge_white_halo_pct"], 95.0)

        cleaned = cleaner.clean_pajama_frame(arr, feather_edges=("left",))
        after = cleaner.measure_rgba_halo(cleaned)
        self.assertLess(after["edge_white_halo_pct"], 1.0)

        # 1) 内部纯白睡衣实心块必须 100% 比特级零改动！
        np.testing.assert_array_equal(cleaned[45:75, 20:45], arr[45:75, 20:45])
        # 2) 非触边区域的实心青色主体必须 100% 零改动！
        np.testing.assert_array_equal(cleaned[30:90, 5:20], arr[30:90, 5:20])
        # 3) 左侧 4px 触边羽化精确渐隐：x=0 -> 0，x=1 < x=2 < x=3 < x=4
        self.assertEqual(int(cleaned[50, 0, 3]), 0)
        self.assertLess(int(cleaned[50, 1, 3]), int(cleaned[50, 2, 3]))
        self.assertLess(int(cleaned[50, 2, 3]), int(cleaned[50, 3, 3]))
        self.assertEqual(int(cleaned[50, 4, 3]), 255)

    def test_clean_term_art_removes_exterior_fog_and_protects_interior_white_snow(self):
        import numpy as np
        import clean_r3_art_assets as cleaner

        # 构造模拟节气水彩图：深绿描边包裹一块纯白实心积雪，最外围裹 12px 半透明灰白纸雾云
        arr = np.zeros((160, 160, 4), dtype=np.uint8)
        # 外围脏白纸雾云（A=120, 光滑灰白）
        arr[20:140, 20:140] = (238, 239, 240, 120)
        # 主体深色轮廓（A=255）
        arr[45:115, 45:115] = (55, 110, 75, 255)
        # 被主体包裹在内的纯白积雪（A=255, 与纸雾同色但在主体内部！）
        arr[58:102, 58:102] = (242, 243, 244, 255)

        cfg = cleaner.TERM_ART_PROFILES["daxue.webp"]
        cleaned = cleaner.clean_term_art_image(arr, cfg)

        # 1) 外围远离主体的纸雾云（如 (24, 24)）被彻底清零
        self.assertEqual(int(cleaned[24, 24, 3]), 0)
        # 2) 主体内部的纯白实心积雪 100% 保留不掏空！
        self.assertTrue((cleaned[60:100, 60:100, 3] == 255).all())
        self.assertGreater(int(cleaned[80, 80, 0]), 235)


if __name__ == "__main__":
    unittest.main()

"""MikuDesktop v3.3 Wave 6 (W6-A) 专项测试：
1. 缺失扩展包（Addon_PajamaClips / Addon_FestivalIdle）与缺失节日装饰/立绘/遮罩的零崩溃优雅降级；
2. build_release.py 分层打包过滤规则（full / core / addons）与 Core + Addons 无损拼合 == Full；
3. generate_file_manifest + build_incremental_patch + 真实 PowerShell apply_patch.ps1 升级与回滚事务；
4. run_privacy_audit 拦截 dynamic_greetings.json；
5. Scoop 与 Winget 声明式分发模板格式、persist 字段、版本号与隐私红线校验。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_release

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    import festival_costume
    import festival_scene
    from motion import Pose
    import painted_idle_festival
    import pajama_skin
    from pajama_skin import PAJAMA_ACTIONS, PajamaSkinRenderer, is_pajama_skin_available
    from rig import PuppetRenderer


def _snapshot_tree_hashes(root: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for dp, ds, fs in os.walk(root):
        ds.sort()
        fs.sort()
        for f in fs:
            fp = Path(dp) / f
            rel = fp.relative_to(root).as_posix()
            snap[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    return snap


@unittest.skipUnless(HAS_QT, "Requires PySide6")
class Wave6MissingAddonGracefulFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.assets = ROOT / "assets"

    def tearDown(self):
        painted_idle_festival.close_archives()
        festival_scene._ornament.cache_clear()

    def test_painted_idle_festival_missing_or_corrupt_addon_falls_back_cleanly(self):
        # 真实完整仓库应检测到全部 6 个节日扩展包
        self.assertTrue(painted_idle_festival.has_festival_idle_addon(self.assets))
        for key in painted_idle_festival._COSTUMES:
            self.assertTrue(painted_idle_festival.has_festival_idle_addon(self.assets, key))
        self.assertFalse(painted_idle_festival.has_festival_idle_addon(self.assets, "not_a_festival"))

        base_art = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
        base_art.fill(QColor(57, 197, 187, 255))

        with tempfile.TemporaryDirectory(prefix="miku_no_fest_idle_") as td:
            fake_assets = Path(td) / "assets"
            action_dir = fake_assets / "idle-painted" / "catch_petal"
            action_dir.mkdir(parents=True)

            # 1) 整个 painted-idle 目录缺失：has_festival_idle_addon == False，6 节日均优雅回退 art 且不触发预读
            self.assertFalse(painted_idle_festival.has_festival_idle_addon(fake_assets))
            with patch.object(painted_idle_festival, "_prefetch_neighbor") as mock_prefetch:
                for key in painted_idle_festival._COSTUMES:
                    self.assertFalse(painted_idle_festival.has_festival_idle_addon(fake_assets, key))
                    self.assertIsNone(
                        painted_idle_festival._rest(fake_assets / "festival-costumes" / "painted-idle", key)
                    )
                    self.assertIsNone(
                        painted_idle_festival._book(
                            fake_assets / "festival-costumes" / "painted-idle", "catch_petal", key
                        )
                    )
                    self.assertIsNone(painted_idle_festival._load_patch(action_dir, 0, 1, 1, key))
                    out_rest = painted_idle_festival.dress_cel(action_dir, 0, 0, 0, base_art, key)
                    out_mid = painted_idle_festival.dress_cel(action_dir, 0, 1, 1, base_art, key)
                    self.assertIs(out_rest, base_art)
                    self.assertIs(out_mid, base_art)
                mock_prefetch.assert_not_called()

            # 2) 文件存在但为 0 字节或损坏假字节：同样不抛异常、回退 art 且不触发预读
            painted_idle_festival.close_archives()
            idle_dir = fake_assets / "festival-costumes" / "painted-idle"
            cels_dir = idle_dir / "cels" / "catch_petal"
            cels_dir.mkdir(parents=True)
            (idle_dir / "new_year-rest.webp").write_bytes(b"")
            (cels_dir / "new_year.zip").write_bytes(b"")
            (idle_dir / "christmas-rest.webp").write_bytes(b"CORRUPT-WEBP")
            (cels_dir / "christmas.zip").write_bytes(b"NOT-A-VALID-ZIP")

            self.assertFalse(painted_idle_festival.has_festival_idle_addon(fake_assets, "new_year"))
            self.assertFalse(painted_idle_festival.has_festival_idle_addon(fake_assets, "christmas"))
            with patch.object(painted_idle_festival, "_prefetch_neighbor") as mock_prefetch:
                for key in ("new_year", "christmas"):
                    self.assertIsNone(painted_idle_festival._rest(idle_dir, key))
                    self.assertIsNone(painted_idle_festival._book(idle_dir, "catch_petal", key))
                    self.assertIsNone(painted_idle_festival._load_patch(action_dir, 0, 1, 1, key))
                    self.assertIs(painted_idle_festival.dress_cel(action_dir, 0, 0, 0, base_art, key), base_art)
                    self.assertIs(painted_idle_festival.dress_cel(action_dir, 0, 1, 1, base_art, key), base_art)
                mock_prefetch.assert_not_called()

    def test_festival_costume_and_scene_missing_assets_degrade_safely(self):
        # 1) costume_rig 缺失或损坏立绘时优雅回退返回原 base，weather_fabric 缺失遮罩时返回原 image
        with tempfile.TemporaryDirectory(prefix="miku_no_fest_costume_") as td:
            fake_assets = Path(td) / "assets"
            for name in ("rig.json", "miku-rig-atlas.png", "miku-rig-body.png", "sleep-eyelids.png"):
                src = self.assets / name
                dst = fake_assets / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            base_rig = PuppetRenderer(fake_assets)

            # 缺失立绘文件
            for key in festival_costume._FABRIC:
                self.assertIs(festival_costume.costume_rig(base_rig, key), base_rig)

            # 损坏立绘文件
            fc_dir = fake_assets / "festival-costumes"
            fc_dir.mkdir(parents=True, exist_ok=True)
            (fc_dir / "new_year.webp").write_bytes(b"BROKEN-IMAGE-BYTES")
            self.assertIs(festival_costume.costume_rig(base_rig, "new_year"), base_rig)

            # weather_fabric 缺失遮罩文件
            sample_img = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
            sample_img.fill(QColor(120, 180, 200, 255))
            fake_cel = fake_assets / "fan-cels" / "raise-1.png"
            fake_cel.parent.mkdir(parents=True, exist_ok=True)
            self.assertIs(festival_costume.weather_fabric(sample_img, "christmas", fake_cel), sample_img)

        # 2) festival_scene 缺失单张或全部装饰图时跳过绘制、零崩溃
        with tempfile.TemporaryDirectory(prefix="miku_no_fest_decor_") as td:
            empty_decor = Path(td) / "festival-decor"
            empty_decor.mkdir(parents=True)
            # 复制字体但故意不复制任何 .webp 装饰图，再放一张损坏装饰图
            shutil.copy2(self.assets / "festival-decor" / "festival-brush.ttf", empty_decor / "festival-brush.ttf")
            (empty_decor / "christmas-left.webp").write_bytes(b"CORRUPT")

            with patch.object(festival_scene, "ART", empty_decor):
                festival_scene._ornament.cache_clear()
                rect = festival_scene.festival_preview_rect(220)
                for key in festival_scene.FESTIVAL_NAMES:
                    canvas = QImage(rect.size(), QImage.Format_RGBA8888)
                    canvas.fill(Qt.transparent)
                    with QPainter(canvas) as p:
                        p.translate(-rect.topLeft())
                        festival_scene.paint_festival_preview(p, 220, key, 0.5)
                    self.assertFalse(canvas.isNull())

    def test_pajama_skin_without_clips_addon_is_available_and_renders_fallback(self):
        pose = Pose()
        with tempfile.TemporaryDirectory(prefix="miku_pajama_core_") as td:
            tmp_assets = Path(td) / "assets"
            pajama_dst = tmp_assets / "skins" / "pajama"
            shutil.copytree(self.assets / "skins" / "pajama" / "base", pajama_dst / "base")
            shutil.copytree(self.assets / "skins" / "pajama" / "rig", pajama_dst / "rig")
            # 额外塞一个损坏的空 clip.zip 验证仍安全降级
            bad_dj = pajama_dst / "actions" / "dj"
            bad_dj.mkdir(parents=True, exist_ok=True)
            (bad_dj / "clip.zip").write_bytes(b"")

            self.assertTrue(is_pajama_skin_available(tmp_assets))
            renderer = PajamaSkinRenderer(tmp_assets)
            self.addCleanup(renderer.close_clips)

            self.assertEqual(renderer.available_actions(), ())
            for act_key in PAJAMA_ACTIONS:
                self.assertFalse(renderer.has_video_clip(act_key))

            # 日常待机、请求缺失动作、退出过渡与唱歌渲染全部输出有效非空图像、零崩溃
            idle_img = renderer.render_daily(240, pose, dpr=1.0, phase=0.5)
            act_img = renderer.render_daily(
                240, pose, dpr=1.0, phase=1.0, active_action="mv_gaming", action_elapsed=0.35, action_remaining=5.0
            )
            exit_img = renderer.render_daily(
                240, pose, dpr=1.0, phase=1.2, exit_action="mv_boxing", exit_progress=0.4, exit_elapsed=1.0
            )
            sing_img_a = renderer.render_singing(240, 0.8, dpr=1.0, sound_level=0.7, action_key="mv_singing")
            sing_img_b = renderer.render_singing(240, 1.8, dpr=1.0, sound_level=0.5)
            for label, img in (
                ("idle", idle_img),
                ("active_action", act_img),
                ("exit_action", exit_img),
                ("sing_explicit", sing_img_a),
                ("sing_auto", sing_img_b),
            ):
                self.assertFalse(img.isNull(), f"{label} 输出了空 QImage")
                self.assertGreater(img.width(), 0)
                self.assertGreater(img.height(), 0)

        # 纯 base/（无 rig 道具且无 clip*.zip）同样可初始化并优雅回退基础睡衣待机/唱歌渲染
        with tempfile.TemporaryDirectory(prefix="miku_pajama_base_only_") as td:
            tmp_assets = Path(td) / "assets"
            shutil.copytree(self.assets / "skins" / "pajama" / "base", tmp_assets / "skins" / "pajama" / "base")
            self.assertTrue(is_pajama_skin_available(tmp_assets))
            renderer = PajamaSkinRenderer(tmp_assets)
            self.addCleanup(renderer.close_clips)
            self.assertIsNone(renderer.rig)
            self.assertEqual(renderer.available_actions(), ())
            self.assertFalse(renderer.render_daily(220, pose, active_action="mv_eating", action_elapsed=0.5).isNull())
            self.assertFalse(renderer.render_singing(220, 1.2, sound_level=0.65).isNull())


class Wave6TieredPackagingAndPatchTests(unittest.TestCase):
    def _build_mock_full_dist(self, base: Path) -> Path:
        dist = base / "MikuDesktop"
        files = {
            "MikuDesktop.exe": b"MZ-FAKE-MIKU-EXE-V33",
            "_internal/PySide6/plugins/imageformats/qgif.dll": b"GIF-DLL",
            "_internal/PySide6/plugins/imageformats/qwebp.dll": b"WEBP-DLL",
            "表情包/规则.json": json.dumps({"enabled": True, "files": {"开心.webp": {}}}, ensure_ascii=False).encode("utf-8"),
            "表情包/开心.webp": b"RIFF0000WEBP-STICKER-DATA",
            "assets/skin_manifest.json": b'{"version": 1}',
            "assets/fonts/LXGWNeoXiHei.ttf": b"TTF-NEOXIHEI",
            "assets/fonts/Inter-TabularNums.ttf": b"TTF-INTER-TNUM",
            "assets/fonts/LXGWWenKaiLite-Regular.ttf": b"TTF-WENKAI",
            "assets/fonts/XuandongKaishu.ttf": b"TTF-XUANDONG",
            "assets/fonts/OFL.txt": b"OFL-LICENSE",
            "assets/voice_pack/manifest.json": b'{"count": 72}',
            "assets/voice_pack/greeting_morning_01.mp3": b"ID3-MP3-DATA",
            "assets/ambient/rain.wav": b"RIFF-WAV-RAIN",
            "assets/skins/pajama/base/idle_open.webp": b"RIFF-PAJAMA-BASE",
            "assets/skins/pajama/rig/rig.json": b'{"rig": true}',
            "assets/skins/pajama/actions/dj/clip.zip": b"PK-DJ-CLIP-V1",
            "assets/skins/pajama/actions/gaming/clip_v2.zip": b"PK-GAMING-CLIP-V2",
            "assets/festival-costumes/christmas.webp": b"RIFF-FEST-XMAS",
            "assets/festival-costumes/masks/fan-cels/raise-1.png": b"\x89PNG-MASK",
            "assets/festival-decor/new_year-left.webp": b"RIFF-DECOR",
            "assets/festival-costumes/painted-idle/christmas-rest.webp": b"RIFF-IDLE-REST",
            "assets/festival-costumes/painted-idle/cels/catch_petal/christmas.zip": b"PK-IDLE-CEL",
        }
        for rel, content in files.items():
            fp = dist / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(content)
        return dist

    def test_addon_path_predicates_and_core_plus_addons_reconstruct_full(self):
        # 1) 路径谓词精准匹配
        self.assertTrue(build_release.is_pajama_clips_addon_asset("assets/skins/pajama/actions/dj/clip.zip"))
        self.assertTrue(build_release.is_pajama_clips_addon_asset("assets/skins/pajama/actions/gaming/clip_v2.zip"))
        self.assertTrue(build_release.is_pajama_clips_addon_asset("skins/pajama/actions/boxing/clip.zip"))
        self.assertFalse(build_release.is_pajama_clips_addon_asset("assets/skins/pajama/base/idle_open.webp"))
        self.assertFalse(build_release.is_pajama_clips_addon_asset("assets/skins/pajama/rig/rig.json"))
        self.assertFalse(build_release.is_pajama_clips_addon_asset("assets/festival-costumes/christmas.webp"))

        self.assertTrue(
            build_release.is_festival_idle_addon_asset("assets/festival-costumes/painted-idle/christmas-rest.webp")
        )
        self.assertTrue(
            build_release.is_festival_idle_addon_asset(
                "assets/festival-costumes/painted-idle/cels/catch_petal/new_year.zip"
            )
        )
        self.assertTrue(
            build_release.is_festival_idle_addon_asset("festival-costumes/painted-idle/cels/skirt_turn/christmas.zip")
        )
        self.assertFalse(build_release.is_festival_idle_addon_asset("assets/festival-costumes/christmas.webp"))
        self.assertFalse(build_release.is_festival_idle_addon_asset("assets/festival-costumes/masks/fan-cels/raise-1.png"))
        self.assertFalse(build_release.is_festival_idle_addon_asset("assets/festival-decor/new_year-left.webp"))

        # 2) Full / Core / Addons 分包产出校验与叠加还原等价性校验
        with tempfile.TemporaryDirectory(prefix="miku_tiered_pkg_") as td:
            root = Path(td)
            dist = self._build_mock_full_dist(root)
            out_dir = root / "release"
            full_zip = build_release.create_release_zip(
                dist, out_dir / "MikuDesktop_Windows_Portable_v3.3.zip", write_sums=False
            )
            core_zip = build_release.create_core_zip(dist, out_dir / "MikuDesktop_Core_v3.3.zip")
            addons = build_release.create_addon_zips(dist, out_dir, version="v3.3")
            pajama_zip = addons["pajama_clips"]
            festival_zip = addons["festival_idle"]

            with zipfile.ZipFile(core_zip, "r") as zc:
                core_names = set(zc.namelist())
            # Core 精准排除两块扩展包
            self.assertNotIn("MikuDesktop/assets/skins/pajama/actions/dj/clip.zip", core_names)
            self.assertNotIn("MikuDesktop/assets/skins/pajama/actions/gaming/clip_v2.zip", core_names)
            self.assertNotIn("MikuDesktop/assets/festival-costumes/painted-idle/christmas-rest.webp", core_names)
            self.assertNotIn(
                "MikuDesktop/assets/festival-costumes/painted-idle/cels/catch_petal/christmas.zip", core_names
            )
            # Core 100% 保留表情包、字体、语音包、预烘焙白噪音、睡衣 base/rig、节日立绘与遮罩/装饰
            for must_keep in (
                "MikuDesktop/表情包/规则.json",
                "MikuDesktop/表情包/开心.webp",
                "MikuDesktop/assets/fonts/LXGWNeoXiHei.ttf",
                "MikuDesktop/assets/fonts/Inter-TabularNums.ttf",
                "MikuDesktop/assets/fonts/LXGWWenKaiLite-Regular.ttf",
                "MikuDesktop/assets/fonts/XuandongKaishu.ttf",
                "MikuDesktop/assets/voice_pack/manifest.json",
                "MikuDesktop/assets/voice_pack/greeting_morning_01.mp3",
                "MikuDesktop/assets/ambient/rain.wav",
                "MikuDesktop/assets/skins/pajama/base/idle_open.webp",
                "MikuDesktop/assets/skins/pajama/rig/rig.json",
                "MikuDesktop/assets/festival-costumes/christmas.webp",
                "MikuDesktop/assets/festival-costumes/masks/fan-cels/raise-1.png",
                "MikuDesktop/assets/festival-decor/new_year-left.webp",
            ):
                self.assertIn(must_keep, core_names, f"Core 误删核心资产: {must_keep}")

            # 两个 Addon 各自精准包含对应扩展资产
            with zipfile.ZipFile(pajama_zip, "r") as zp:
                self.assertEqual(
                    set(zp.namelist()),
                    {
                        "assets/skins/pajama/actions/dj/clip.zip",
                        "assets/skins/pajama/actions/gaming/clip_v2.zip",
                    },
                )
            with zipfile.ZipFile(festival_zip, "r") as zf:
                self.assertEqual(
                    set(zf.namelist()),
                    {
                        "assets/festival-costumes/painted-idle/christmas-rest.webp",
                        "assets/festival-costumes/painted-idle/cels/catch_petal/christmas.zip",
                    },
                )

            # 解压 Core 后再将两个 Addon 覆盖解压至 Core 目录 (MikuDesktop/)，结果与 Full 100% 比特级一致
            full_extract = root / "full_extracted"
            merged_extract = root / "merged_extracted"
            with zipfile.ZipFile(full_zip, "r") as zfull:
                zfull.extractall(full_extract)
            with zipfile.ZipFile(core_zip, "r") as zcore:
                zcore.extractall(merged_extract)
            core_app_dir = merged_extract / "MikuDesktop"
            with zipfile.ZipFile(pajama_zip, "r") as zp:
                zp.extractall(core_app_dir)
            with zipfile.ZipFile(festival_zip, "r") as zf:
                zf.extractall(core_app_dir)

            self.assertEqual(
                _snapshot_tree_hashes(full_extract / "MikuDesktop"),
                _snapshot_tree_hashes(core_app_dir),
                "Core 叠加两个 Addon 扩展包后必须与 Full 资产集 100% 吻合",
            )

            # write_sha256sums extra_files 支持统一输出多产物校验和
            sums_file = build_release.write_sha256sums(
                full_zip,
                dist / "MikuDesktop.exe",
                out_dir / "SHA256SUMS.txt",
                extra_files=[core_zip, pajama_zip, festival_zip],
            )
            lines = sums_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 5)
            labels = [line.split("  ", 1)[1] for line in lines]
            self.assertEqual(
                labels,
                [
                    full_zip.name,
                    "MikuDesktop/MikuDesktop.exe",
                    core_zip.name,
                    pajama_zip.name,
                    festival_zip.name,
                ],
            )

    def test_run_exe_smoke_test_core_mode_checks_stripped_addons(self):
        with tempfile.TemporaryDirectory(prefix="miku_smoke_core_") as td:
            dist = self._build_mock_full_dist(Path(td))
            # Core 模式下若未剥离扩展包，必须断言报错
            with patch.object(build_release.subprocess, "run") as mock_run:
                with self.assertRaises(AssertionError):
                    build_release.run_exe_smoke_test(optimized=False, edition="core", dist_app_dir=dist)
                mock_run.assert_not_called()

            # 剥离扩展包后，Core 模式跳过 dj_clip 强制存在断言并正常调用 MikuDesktop.exe --smoke-test --offline
            stripped = build_release._strip_core_addons_in_place(dist)
            self.assertEqual(stripped, 4)
            fake_ok = subprocess.CompletedProcess(["MikuDesktop.exe"], 0, stdout="", stderr="")
            with patch.object(build_release.subprocess, "run", return_value=fake_ok) as mock_run:
                build_release.run_exe_smoke_test(optimized=False, edition="core", dist_app_dir=dist)
                self.assertEqual(mock_run.call_count, 1)
                cmd = mock_run.call_args[0][0]
                self.assertIn("--smoke-test", cmd)
                self.assertIn("--offline", cmd)

    def test_manifest_and_incremental_patch_end_to_end_apply_and_rollback(self):
        with tempfile.TemporaryDirectory(prefix="miku_patch_e2e_") as td:
            root = Path(td)
            old_dist = root / "old_dist"
            new_dist = root / "new_dist"
            manifest_dir = root / "manifests"

            # 构造旧目录（包含未变大文件、待更新 2 个小文件、待移除文件、中文子目录）
            base_files = {
                "MikuDesktop.exe": b"MZ-OLD-EXE-CONTENT",
                "assets/skin_manifest.json": b'{"version": "3.2"}',
                "assets/big_unchanged.bin": b"U" * (2 * 1024 * 1024),  # 2 MB 未变更资产，不应进补丁包
                "表情包/保留表情.webp": b"RIFF-KEEP-STICKER",
                "obsolete/old_helper.txt": b"remove-me",
            }
            for rel, raw in base_files.items():
                fp = old_dist / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(raw)

            old_manifest = build_release.generate_file_manifest(
                old_dist, version="v3.2", edition="full", out_dir=manifest_dir
            )
            self.assertEqual(old_manifest["file_count"], len(base_files))
            self.assertTrue((manifest_dir / "file_manifest_v3.2_full.json").is_file())
            self.assertTrue((manifest_dir / "file_manifest_v3.2.json").is_file())

            # 构造新目录：仅改 2 个小文件、新增 1 个文件、删除 1 个旧文件
            shutil.copytree(old_dist, new_dist)
            (new_dist / "MikuDesktop.exe").write_bytes(b"MZ-NEW-EXE-CONTENT-V33")
            (new_dist / "assets/skin_manifest.json").write_bytes(b'{"version": "3.3"}')
            (new_dist / "docs/release_notes.txt").parent.mkdir(parents=True, exist_ok=True)
            (new_dist / "docs/release_notes.txt").write_bytes("v3.3 增量升级说明\n".encode("utf-8"))
            (new_dist / "obsolete/old_helper.txt").unlink()

            patch_zip = root / "MikuDesktop_Patch_to_v3.3.zip"
            report = build_release.build_incremental_patch(
                manifest_dir / "file_manifest_v3.2_full.json",
                new_dist,
                patch_zip,
                to_version="v3.3",
            )
            self.assertLess(patch_zip.stat().st_size, 6 * 1024 * 1024, "增量补丁包体积应远小于 6 MB")
            self.assertEqual([x["path"] for x in report["added"]], ["docs/release_notes.txt"])
            self.assertEqual(
                [x["path"] for x in report["modified"]],
                ["MikuDesktop.exe", "assets/skin_manifest.json"],
            )
            self.assertEqual([x["path"] for x in report["removed"]], ["obsolete/old_helper.txt"])

            with zipfile.ZipFile(patch_zip, "r") as zf:
                self.assertIsNone(zf.testzip())
                names = set(zf.namelist())
                self.assertIn("patch_manifest.json", names)
                self.assertIn("apply_patch.ps1", names)
                self.assertNotIn("payload/assets/big_unchanged.bin", names)
                # apply_patch.ps1 须为 UTF-8 with BOM 防止 PS 5.1 中文乱码
                self.assertTrue(zf.read("apply_patch.ps1").startswith(b"\xef\xbb\xbf"))

            # 1) 真实运行 PowerShell apply_patch.ps1 将旧目录升级到新状态
            patch_dir = root / "patch_extracted"
            with zipfile.ZipFile(patch_zip, "r") as zf:
                zf.extractall(patch_dir)

            target_ok = root / "target_upgrade"
            shutil.copytree(old_dist, target_ok)
            res_ok = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(patch_dir / "apply_patch.ps1"),
                    "-TargetDir",
                    str(target_ok),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(
                res_ok.returncode,
                0,
                f"apply_patch.ps1 正常升级失败:\nSTDOUT:\n{res_ok.stdout}\nSTDERR:\n{res_ok.stderr}",
            )
            self.assertEqual(_snapshot_tree_hashes(target_ok), _snapshot_tree_hashes(new_dist))
            self.assertEqual(list(target_ok.glob(".patch_backup_*")), [], "成功升级后不应残留备份目录")

            # 2) 篡改补丁 payload 哈希 -> 前置校验直接拦截且目标目录零改动
            tampered_patch_dir = root / "patch_tampered"
            shutil.copytree(patch_dir, tampered_patch_dir)
            (tampered_patch_dir / "payload" / "MikuDesktop.exe").write_bytes(b"EVIL-TAMPERED-BYTES")

            target_tampered = root / "target_tampered"
            shutil.copytree(old_dist, target_tampered)
            before_tampered = _snapshot_tree_hashes(target_tampered)
            res_bad = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(tampered_patch_dir / "apply_patch.ps1"),
                    "-TargetDir",
                    str(target_tampered),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(res_bad.returncode, 0, "篡改补丁哈希后 apply_patch.ps1 必须返回非 0 失败码")
            self.assertEqual(_snapshot_tree_hashes(target_tampered), before_tampered, "哈希校验失败后原目录应零损坏")

            # 3) 写入阶段中途失败（在写入第 1 个文件后，第 2 个目标文件设为同名目录引发 Copy-Item 异常）-> 自动回滚全部已写文件！
            target_rollback = root / "target_rollback"
            shutil.copytree(old_dist, target_rollback)
            # 先把第 2 个修改目标 assets/skin_manifest.json 换成不可直接覆写的同名目录，迫使写入第 1 个文件后中途报错
            (target_rollback / "assets" / "skin_manifest.json").unlink()
            (target_rollback / "assets" / "skin_manifest.json").mkdir()
            before_exe_sha = hashlib.sha256((target_rollback / "MikuDesktop.exe").read_bytes()).hexdigest()

            res_rb = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(patch_dir / "apply_patch.ps1"),
                    "-TargetDir",
                    str(target_rollback),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(res_rb.returncode, 0, "写入阶段异常必须返回非 0 并触发回滚")
            # 第 1 个被覆盖的 MikuDesktop.exe 必须回滚恢复原哈希，新建的 docs/release_notes.txt 不存在，旧文件未被删
            after_exe_sha = hashlib.sha256((target_rollback / "MikuDesktop.exe").read_bytes()).hexdigest()
            self.assertEqual(after_exe_sha, before_exe_sha, "回滚后 MikuDesktop.exe 未恢复原状")
            self.assertFalse((target_rollback / "docs" / "release_notes.txt").exists(), "回滚后新建文件未清理")
            self.assertTrue((target_rollback / "obsolete" / "old_helper.txt").is_file(), "回滚后旧文件不应丢失")
            self.assertEqual(list(target_rollback.glob(".patch_backup_*")), [], "回滚完成后备份目录应清理")

    def test_privacy_audit_blocks_dynamic_greetings_json(self):
        with tempfile.TemporaryDirectory(prefix="miku_priv_dyn_greet_") as td:
            dist = Path(td) / "MikuDesktop"
            dist.mkdir(parents=True)
            (dist / "dynamic_greetings.json").write_text('{"items": []}\n', encoding="utf-8")
            with patch.object(build_release, "DIST_APP_DIR", dist):
                with self.assertRaises(RuntimeError) as ctx:
                    build_release.run_privacy_audit()
            self.assertIn("dynamic_greetings.json", str(ctx.exception))

    def test_scoop_and_winget_manifests_schema_and_privacy_clean(self):
        patterns = [re.compile(p, re.IGNORECASE) for p in build_release.build_privacy_patterns()]

        from miku_core.app_meta import APP_SEMVER, APP_VERSION

        # 1) Scoop manifest
        scoop_path = ROOT / "packaging" / "scoop" / "mikudesktop.json"
        self.assertTrue(scoop_path.is_file(), f"缺少 Scoop 模板: {scoop_path}")
        scoop_text = scoop_path.read_text(encoding="utf-8")
        scoop = json.loads(scoop_text)
        self.assertEqual(scoop["version"], APP_SEMVER)
        self.assertEqual(scoop["extract_dir"], "MikuDesktop")
        self.assertEqual(scoop["persist"], "data")
        self.assertEqual(scoop["bin"], "MikuDesktop.exe")
        self.assertIn("64bit", scoop["architecture"])
        self.assertIn(f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip", scoop["architecture"]["64bit"]["url"])
        for rx in patterns:
            self.assertIsNone(rx.search(scoop_text), f"Scoop manifest 命中隐私正则: {rx.pattern}")

        # 2) Winget manifests (v1.6.0 三件套)
        winget_dir = ROOT / "packaging" / "winget"
        expected_winget = {
            "MikuDesktop.yaml": (APP_SEMVER, "ManifestType: version", "ManifestVersion: 1.6.0", "DefaultLocale: zh-CN"),
            "MikuDesktop.installer.yaml": (
                APP_SEMVER,
                "InstallerType: zip",
                "NestedInstallerType: portable",
                "MikuDesktop/MikuDesktop.exe",
                "ManifestType: installer",
                "ManifestVersion: 1.6.0",
            ),
            "MikuDesktop.locale.zh-CN.yaml": (
                APP_SEMVER,
                "PackageLocale: zh-CN",
                "ManifestType: defaultLocale",
                "ManifestVersion: 1.6.0",
                "72 句",
            ),
        }
        for fname, required_tokens in expected_winget.items():
            fpath = winget_dir / fname
            self.assertTrue(fpath.is_file(), f"缺少 Winget manifest: {fpath}")
            txt = fpath.read_text(encoding="utf-8")
            self.assertGreater(len(txt.strip()), 40)
            for tok in required_tokens:
                self.assertIn(tok, txt, f"{fname} 缺少必填字段: {tok}")
            for rx in patterns:
                self.assertIsNone(rx.search(txt), f"Winget manifest {fname} 命中隐私正则: {rx.pattern}")


if __name__ == "__main__":
    unittest.main()

"""Wave 5 收官打包、高保真资产瘦身（档位 B2）与 .webp 自动回退综合单测。"""
from __future__ import annotations

from html.parser import HTMLParser
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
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
import optimize_release_assets

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage, QImageReader, QMovie
    from PySide6.QtWidgets import QApplication
    import gift_art
    import hand_fan
    from motion import Pose
    import painted_idle_festival
    from rig import PuppetRenderer
    import shelter_arm
    from sticker_engine import StickerEngine


class _OrderedListInspector(HTMLParser):
    """统计每个 <ol> 下直接 <li> 数量及编号属性，检验是否存在有序列表退化或错乱编号。"""

    def __init__(self) -> None:
        super().__init__()
        self.ol_stack: list[int] = []
        self.list_stack: list[str] = []
        self.ol_direct_li_counts: list[int] = []
        self.ol_start_attrs: list[str | None] = []
        self.li_value_attrs: list[str] = []
        self.nested_ul_in_ol: int = 0
        self.nested_quote_in_ol: int = 0
        self.in_ol_depth: int = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        attr_map = dict(attrs)
        if tag == "ol":
            self.ol_stack.append(0)
            self.ol_start_attrs.append(attr_map.get("start"))
            self.list_stack.append("ol")
            self.in_ol_depth += 1
        elif tag == "ul":
            if self.in_ol_depth > 0:
                self.nested_ul_in_ol += 1
            self.list_stack.append("ul")
        elif tag == "blockquote":
            if self.in_ol_depth > 0:
                self.nested_quote_in_ol += 1
        elif tag == "li":
            if self.list_stack and self.list_stack[-1] == "ol" and self.ol_stack:
                self.ol_stack[-1] += 1
                if "value" in attr_map:
                    self.li_value_attrs.append(str(attr_map["value"]))

    def handle_endtag(self, tag: str) -> None:
        if tag == "ol" and self.ol_stack:
            self.ol_direct_li_counts.append(self.ol_stack.pop())
            if self.list_stack and self.list_stack[-1] == "ol":
                self.list_stack.pop()
            self.in_ol_depth = max(0, self.in_ol_depth - 1)
        elif tag == "ul" and self.list_stack and self.list_stack[-1] == "ul":
            self.list_stack.pop()


class Wave5BuildHelpersTests(unittest.TestCase):
    def test_markdown_to_pretty_html_preserves_ordered_list_numbering(self):
        manual_md = (ROOT / "docs" / "安装与使用说明书.md").read_text(encoding="utf-8")
        html_out = build_release.markdown_to_pretty_html(manual_md)

        from miku_core.app_meta import APP_VERSION

        self.assertIn(f"MikuDesktop {APP_VERSION}", html_out)
        self.assertIn(f"<title>MikuDesktop {APP_VERSION} 使用说明书</title>", html_out)
        self.assertNotIn("MikuDesktop v0.1", html_out)
        self.assertNotIn("MikuDesktop v4.2", html_out)
        self.assertNotIn("v4.1", html_out)
        self.assertIn(f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip", html_out)
        self.assertIn("SHA256SUMS.txt", html_out)

        # 确认不含版本迭代汇报卡片与研发黑话
        for forbidden_jargon in (
            "release-card",
            "新版升级亮点",
            "ruff",
            "basedpyright",
            "ctypes",
            "明制冬装全场景零穿帮",
            "冻结版 <1s",
            "冻结版 &lt;1s",
            "首帧冷启动",
            "四层开源语义排版",
            "零债清仓",
            "双引擎记忆联想",
            "物理零调用",
            "GetWindowTextW",
            "GetLastInputInfo",
            "Media Foundation",
            "waveOut",
            "waveIn",
            "ElidedComboBox",
            "skin_manifest.json",
            "6 通道正交微表情",
            "四时段非滤镜感昼夜光影",
            "4K 源片超采样",
            "WASAPI Loopback",
            "DPAPI",
        ):
            self.assertNotIn(forbidden_jargon, html_out, f"HTML 说明书不应包含汇报卡片或研发黑话: {forbidden_jargon}")

        # 校验用户向核心说明完整
        for user_core in (
            "离线语音",
            "150 张表情包",
            "陪伴设置",
            "初音语音",
            "127.0.0.1:9880",
            "127.0.0.1:9882",
            "Miku 翻唱歌单",
            "Ctrl+Alt+M",
            "Ctrl+Alt+P",
        ):
            self.assertIn(user_core, html_out, f"用户向说明书缺少核心说明: {user_core}")

        inspector = _OrderedListInspector()
        inspector.feed(html_out)

        # 新说明书含 3 个有序列表章节（一:3项, 三:3项, 五FAQ:5项），绝不能退化为单条 <ol> 或跳号
        self.assertEqual(len(inspector.ol_direct_li_counts), 3)
        self.assertTrue(
            all(cnt >= 2 for cnt in inspector.ol_direct_li_counts),
            f"存在退化为单条 1. 的有序列表: {inspector.ol_direct_li_counts}",
        )
        self.assertTrue(
            all(s is None for s in inspector.ol_start_attrs),
            f"存在非 1 起始的断裂有序列表: {inspector.ol_start_attrs}",
        )
        self.assertEqual(inspector.li_value_attrs, [], f"存在跳号错乱的 <li>: {inspector.li_value_attrs}")
        self.assertEqual(inspector.ol_direct_li_counts[0], 3, "第一节应保持 1-3 连续编号")
        self.assertEqual(inspector.ol_direct_li_counts[1], 3, "第三节应保持 1-3 连续编号")
        self.assertEqual(inspector.ol_direct_li_counts[2], 5, "第五节 FAQ 应保持 1-5 连续编号")
        self.assertGreaterEqual(inspector.nested_ul_in_ol, 1, "有序项内的缩进子列表应正确嵌套在 <li> 内")
        self.assertGreaterEqual(inspector.nested_quote_in_ol, 1, "有序项内的缩进引用块应正确嵌套在 <li> 内")

        # 校验说明书本身及生成的 HTML 零隐私路径泄露
        for pat in build_release.build_privacy_patterns():
            self.assertIsNone(re.search(pat, html_out, re.IGNORECASE), f"HTML 说明书命中隐私规则: {pat}")

    def test_is_orphan_asset_filters_all_orphans_without_false_positives(self):
        must_be_orphan = (
            "idle-painted/originals/neutral.png",
            "idle-painted/originals/catch_petal-prompt.txt",
            "idle-painted/skirt_turn/footwork/left.png",
            "idle-painted/skirt_turn/footwork/right.png",
            "swing/painted-keys-source.png",
            "swing/pout-keys-source.png",
            "swing/grasp.webp",
            "swing/plank.webp",
            "swing/sole.webp",
            "idle-painted/catch_petal/00.png",
            "idle-painted/skirt_turn/08.png",
            "idle-painted/tap_rhythm/contact-region.png",
            "idle-painted/tap_rhythm/contact-sleeve.png",
            "idle-painted/blow_pinwheel/anchors.json",
            "idle-painted/blow_pinwheel/rotor.json",
            "day-hug/hold.png",
            "day-hug/hold-mask.png",
            "day-hug/cradle-hand-left.png",
            "miku-atlas.png",
            "atlas.json",
            "miku-rig-sources.json",
            "taskbar-seat/lower-leg-source.png",
            "fan-cels/raise-2.png",
            "fan-cels/raise-3.png",
            "README.txt",
            "MODE-ART.txt",
            "swing/SOURCE.txt",
            "festival-costumes/SOURCE.txt",
        )
        for rel in must_be_orphan:
            with self.subTest(orphan=rel):
                self.assertTrue(build_release.is_orphan_asset(rel), f"漏滤孤儿资产: {rel}")

        must_be_kept = (
            "rig.json",
            "miku-rig-atlas.png",
            "miku-rig-body.png",
            "miku.ico",
            "sleep-eyelids.png",
            "sleep-sleeves.png",
            "sleep-bed.png",
            "sleeve-underpainting.png",
            "day-fufu.png",
            "day-fufu-layers.png",
            "hug-folded-sleeve.png",
            "hug-left-hand.png",
            "hug-right-hand.png",
            "idle-painted/catch_petal/petal.png",
            "idle-painted/blow_pinwheel/rotor.png",
            "idle-painted/catch_petal/drawings.zip",
            "idle-painted/catch_petal/registration.json",
            "day-hug/idle-rest.zip",
            "day-hug/exposures.json",
            "day-hug/registration.json",
            "day-hug/left-sleeve.rgba.z",
            "swing/swing-cels.zip",
            "festival-decor/OFL.txt",
            "solar-inscription/OFL.txt",
            "festival-decor/festival-brush.ttf",
            "solar-inscription/term-brush.ttf",
            "fan-cels/rig.json",
            "fan-cels/raise-1.png",
            "umbrella-cels/rig.json",
            "umbrella-cels/rest.png",
            "festival-costumes/christmas.webp",
            "festival-costumes/painted-idle/christmas-rest.webp",
            "festival-costumes/painted-idle/cels/blow_pinwheel/christmas.zip",
            "festival-costumes/masks/fan-cels/raise-1.png",
            "festival-costumes/masks/day-hug/idle-rest.zip",
            "skins/pajama/actions/dj/clip.zip",
            "skins/pajama/base/idle_open.webp",
            "skins/pajama/rig/rig.json",
            "taskbar-seat/entry-left.png",
            "taskbar-seat/dangling.webp",
            "term-art/lichun.webp",
            "focus-study/desk.webp",
            "focus-study/page-turn.zip",
            "christmas-stocking/stocking.webp",
            "lunar-festivals.json",
            "solar-terms-utc.json",
            "spring-hum.wav",
            "voice_pack/greeting_morning_01.mp3",
            "voice_pack/manifest.json",
        )
        for rel in must_be_kept:
            with self.subTest(kept=rel):
                self.assertFalse(build_release.is_orphan_asset(rel), f"误杀有效运行资产: {rel}")

        # 针对真实 assets/ 统计验证过滤体量符合预期
        orphan_bytes = 0
        orphan_count = 0
        for fp in (ROOT / "assets").rglob("*"):
            if fp.is_file():
                rel = fp.relative_to(ROOT / "assets").as_posix()
                if build_release.is_orphan_asset(rel):
                    orphan_count += 1
                    orphan_bytes += fp.stat().st_size
        self.assertGreaterEqual(orphan_count, 100)
        self.assertGreater(orphan_bytes, 60 * 1024 * 1024)

    def test_build_privacy_patterns_includes_current_user_and_root(self):
        pats = build_release.build_privacy_patterns()
        rxs = [re.compile(p, re.IGNORECASE) for p in pats]

        cur_user = (os.environ.get("USERNAME") or "").strip()
        if len(cur_user) >= 2:
            sample_user_path = f"C:\\Users\\{cur_user}\\Desktop\\secret.txt"
            self.assertTrue(any(rx.search(sample_user_path) for rx in rxs))

        self.assertTrue(any(rx.search(str(ROOT)) for rx in rxs))
        self.assertTrue(any(rx.search(ROOT.as_posix()) for rx in rxs))
        self.assertTrue(any(rx.search("sk-AbCdEf1234567890GhIjKlMnOp") for rx in rxs))

        custom = [
            re.compile(p, re.IGNORECASE)
            for p in build_release.build_privacy_patterns(username="AliceDev", root=Path(r"D:\Private\MikuDesk"))
        ]
        self.assertTrue(any(rx.search(r"C:\Users\AliceDev\AppData") for rx in custom))
        self.assertTrue(any(rx.search(r"D:\Private\MikuDesk\main.py") for rx in custom))
        self.assertTrue(any(rx.search("D:/Private/MikuDesk/main.py") for rx in custom))

    def test_build_release_configs_dll_pruning_and_sha256sums(self):
        from miku_core.app_meta import APP_VERSION

        self.assertEqual(build_release.VERSION, APP_VERSION)
        self.assertEqual(build_release.OUT_ZIP.name, f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip")
        self.assertIn(".mp3", build_release.STORE_EXTS)
        self.assertFalse(build_release.is_orphan_asset("voice_pack/greeting_morning_01.mp3"))
        self.assertFalse(build_release.is_orphan_asset("skin_manifest.json"))
        self.assertNotIn("QQSessionVolume.cs", build_release.RUNTIME_TOOLS)
        self.assertEqual(len(build_release.RUNTIME_TOOLS), 4)
        mods = build_release.collect_project_modules()
        self.assertIn("offline_companion", mods)
        self.assertIn("ui_sfx", mods)
        for v3x_mod in (
            "lip_sync",
            "native_audio",
            "speech_pipeline",
            "asr_engine",
            "audio_beat_meter",
            "window_sitting",
            "pet_physics",
            "system_sensors",
            "weekly_letter",
            "weekly_letter_ui",
            "focus_todo",
            "focus_heatmap",
            "context_awareness",
            "skin_manifest",
            "codex",
            "codex_ui",
            "chat_composer_widgets",
            "chat_panel_settings_ui",
            "chat_panel_settings_logic",
            "voice_text_and_pack",
            "voice_tts_http",
            "voice_local_supervisor",
            "api_protocol",
            "api_http_sse",
            "sing_cover_capture",
            "sing_cover_store",
            "sing_cover_engine",
            "sing_cover_ui",
        ):
            self.assertIn(v3x_mod, mods, f"collect_project_modules 缺少 v3.0/v3.1 新增模块: {v3x_mod}")
        for baked in build_release.OFFLINE_BAKE_MODULES:
            self.assertNotIn(baked, mods)
            self.assertIn(baked, build_release.EXCLUDED_MODULES)

        with tempfile.TemporaryDirectory(prefix="miku_prune_test_") as td:
            dist = Path(td) / "MikuDesktop"
            internal = dist / "_internal"
            for rel in build_release.REDUNDANT_INTERNAL_FILES:
                f = internal / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"X" * 1024)
            keep_qwebp = internal / "PySide6/plugins/imageformats/qwebp.dll"
            keep_qwebp.parent.mkdir(parents=True, exist_ok=True)
            keep_qwebp.write_bytes(b"WEBP")

            count, freed = build_release.prune_internal_dlls(dist)
            self.assertEqual(count, len(build_release.REDUNDANT_INTERNAL_FILES))
            self.assertEqual(freed, len(build_release.REDUNDANT_INTERNAL_FILES) * 1024)
            self.assertTrue(keep_qwebp.is_file())

            fake_exe = dist / "MikuDesktop.exe"
            fake_exe.write_bytes(b"MZ-fake-exe")
            fake_zip = Path(td) / "MikuDesktop_Windows_Portable_v3.0.zip"
            fake_zip.write_bytes(b"PK-fake-zip")
            sums = build_release.write_sha256sums(fake_zip, fake_exe, Path(td) / "SHA256SUMS.txt")
            lines = sums.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0].endswith("  MikuDesktop_Windows_Portable_v3.0.zip"))
            self.assertTrue(lines[1].endswith("  MikuDesktop/MikuDesktop.exe"))
            for line in lines:
                self.assertRegex(line.split()[0], r"^[0-9a-f]{64}$")

            # 源仓无语音包时不误报；源仓有语音包时严格校验发布目录 manifest.json 存在
            empty_src = Path(td) / "empty_src"
            empty_src.mkdir(parents=True, exist_ok=True)
            self.assertFalse(build_release._verify_voice_pack_in_dist(dist, src_root=empty_src))

            with_vp_src = Path(td) / "with_vp_src"
            (with_vp_src / "assets" / "voice_pack").mkdir(parents=True, exist_ok=True)
            (with_vp_src / "assets" / "voice_pack" / "manifest.json").write_text('{"items":[]}', encoding="utf-8")
            with self.assertRaises(AssertionError):
                build_release._verify_voice_pack_in_dist(dist, src_root=with_vp_src)
            (dist / "assets" / "voice_pack").mkdir(parents=True, exist_ok=True)
            (dist / "assets" / "voice_pack" / "manifest.json").write_text('{"items":[]}', encoding="utf-8")
            self.assertTrue(build_release._verify_voice_pack_in_dist(dist, src_root=with_vp_src))

    def test_resolve_project_python_and_site_packages_fallback_without_venv(self):
        with tempfile.TemporaryDirectory(prefix="miku_no_venv_") as td:
            empty_root = Path(td)
            # 1) 无 .venv 时优雅回退至当前 sys.executable
            self.assertEqual(build_release.resolve_project_python(empty_root), Path(sys.executable))

            # 2) 无 .venv/Lib/site-packages 时优先通过 PySide6 动态探测（若已安装）
            resolved_site = build_release.resolve_project_site_packages(empty_root)
            self.assertTrue(resolved_site.is_dir())
            if HAS_QT:
                import PySide6

                self.assertEqual(resolved_site.resolve(), Path(PySide6.__file__).resolve().parent.parent)

            # 3) 当 PySide6 不可导入时，优雅回退至 sysconfig.get_path("purelib")
            with patch.dict(sys.modules, {"PySide6": None}):
                fallback_site = build_release.resolve_project_site_packages(empty_root)
                expected_purelib = Path(sysconfig.get_path("purelib"))
                self.assertEqual(fallback_site.resolve(), expected_purelib.resolve())

            # 4) 当 .venv 存在时优先使用项目 .venv
            fake_py = empty_root / ".venv" / "Scripts" / "python.exe"
            fake_site = empty_root / ".venv" / "Lib" / "site-packages"
            fake_py.parent.mkdir(parents=True, exist_ok=True)
            fake_py.write_bytes(b"MZ")
            fake_site.mkdir(parents=True, exist_ok=True)
            self.assertEqual(build_release.resolve_project_python(empty_root), fake_py)
            self.assertEqual(build_release.resolve_project_site_packages(empty_root), fake_site)

    def test_ensure_pyinstaller_venv_rebuilds_broken_launcher(self):
        with tempfile.TemporaryDirectory(prefix="miku_broken_venv_") as td:
            tmp_build = Path(td) / "build"
            tmp_pyi_venv = tmp_build / "pyi_venv"
            broken_py = tmp_pyi_venv / "Scripts" / "python.exe"
            stale_marker = tmp_pyi_venv / "stale_marker.txt"
            broken_py.parent.mkdir(parents=True, exist_ok=True)
            broken_py.write_bytes(b"not-a-valid-pe-executable")
            stale_marker.write_text("old", encoding="utf-8")

            created_cmds: list[list[str]] = []

            def _fake_check_call(cmd, *args, **kwargs):
                created_cmds.append(list(cmd))
                # 模拟重建后的 pyi_venv 目录结构
                broken_py.parent.mkdir(parents=True, exist_ok=True)
                broken_py.write_bytes(b"rebuilt")
                (tmp_pyi_venv / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)
                return 0

            def _fake_run(cmd, *args, **kwargs):
                if len(cmd) >= 3 and cmd[2] == "import PyInstaller, PySide6":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="6.11.0\n", stderr="")

            with (
                patch.object(build_release, "BUILD_DIR", tmp_build),
                patch.object(build_release, "PYI_VENV", tmp_pyi_venv),
                patch.object(build_release, "_is_python_usable", return_value=False),
                patch.object(build_release, "resolve_project_python", return_value=Path(sys.executable)),
                patch.object(build_release, "_sync_pyi_venv_pth"),
                patch.object(build_release.subprocess, "check_call", side_effect=_fake_check_call),
                patch.object(build_release.subprocess, "run", side_effect=_fake_run),
            ):
                res = build_release.ensure_pyinstaller_venv()

            self.assertEqual(res, broken_py)
            self.assertFalse(stale_marker.exists(), "失效旧 pyi_venv 应已被删除重建")
            self.assertEqual(len(created_cmds), 1)
            self.assertEqual(created_cmds[0], [str(Path(sys.executable)), "-m", "venv", str(tmp_pyi_venv)])

    def test_smoke_pajama_clip_prefers_clip_v2_and_falls_back_to_clip_zip(self):
        with tempfile.TemporaryDirectory(prefix="miku_clip_resolve_") as td:
            dist = Path(td)
            dj_dir = dist / "assets" / "skins" / "pajama" / "actions" / "dj"
            dj_dir.mkdir(parents=True, exist_ok=True)
            clip_v1 = dj_dir / "clip.zip"
            clip_v1.write_bytes(b"v1")
            self.assertEqual(build_release._resolve_smoke_pajama_clip(dist, "dj"), clip_v1)

            clip_v2 = dj_dir / "clip_v2.zip"
            clip_v2.write_bytes(b"v2")
            self.assertEqual(build_release._resolve_smoke_pajama_clip(dist, "dj"), clip_v2)

    def test_create_release_zip_is_deterministic_sorted_and_fixed_timestamp(self):
        with tempfile.TemporaryDirectory(prefix="miku_det_zip_") as td:
            root_tmp = Path(td)
            dir_a = root_tmp / "dist_a"
            dir_b = root_tmp / "dist_b"

            spec_a = [
                ("z_dir/b.txt", b"hello-b", 1577836800),
                ("a_dir/img.webp", b"RIFF0000WEBPdata", 1609459200),
                ("a_dir/a.json", b'{"ok": true}\n', 1640995200),
                ("MikuDesktop.exe", b"MZ-dummy-exe", 1672531200),
                ("m_dir/pack.zip", b"PK\x05\x06" + b"\x00" * 18, 1704067200),
            ]
            # 另一份刻意以完全相反顺序与不同 mtime 写入
            spec_b = [
                (rel, data, mtime + 86400 * 365)
                for rel, data, mtime in reversed(spec_a)
            ]

            for base, items in ((dir_a, spec_a), (dir_b, spec_b)):
                for rel, data, mtime in items:
                    fp = base / rel
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_bytes(data)
                    os.utime(fp, (mtime, mtime))

            zip_a = root_tmp / "out_a.zip"
            zip_b = root_tmp / "out_b.zip"
            build_release.create_release_zip(dir_a, zip_a, root_tmp / "SHA_A.txt")
            build_release.create_release_zip(dir_b, zip_b, root_tmp / "SHA_B.txt")

            self.assertEqual(zip_a.read_bytes(), zip_b.read_bytes(), "确定性 ZIP 应产出字节级完全一致的归档")
            self.assertEqual(build_release._sha256_file(zip_a), build_release._sha256_file(zip_b))

            with zipfile.ZipFile(zip_a, "r") as zf:
                infos = zf.infolist()
                names = [i.filename for i in infos]
                self.assertEqual(
                    names,
                    [
                        "MikuDesktop/MikuDesktop.exe",
                        "MikuDesktop/a_dir/a.json",
                        "MikuDesktop/a_dir/img.webp",
                        "MikuDesktop/m_dir/pack.zip",
                        "MikuDesktop/z_dir/b.txt",
                    ],
                )
                by_name = {i.filename: i for i in infos}
                for info in infos:
                    self.assertEqual(info.date_time, (2026, 1, 1, 0, 0, 0))
                self.assertEqual(by_name["MikuDesktop/a_dir/img.webp"].compress_type, zipfile.ZIP_STORED)
                self.assertEqual(by_name["MikuDesktop/m_dir/pack.zip"].compress_type, zipfile.ZIP_STORED)
                self.assertEqual(by_name["MikuDesktop/a_dir/a.json"].compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(by_name["MikuDesktop/z_dir/b.txt"].compress_type, zipfile.ZIP_DEFLATED)

    def test_atomic_write_retries_windows_permission_error(self):
        with tempfile.TemporaryDirectory(prefix="miku_retry_test_") as td:
            target = Path(td) / "rules.json"
            real_replace = os.replace
            calls = {"n": 0}

            def _flaky_replace(src, dst):
                calls["n"] += 1
                if calls["n"] <= 3:
                    raise PermissionError("simulated AV lock")
                return real_replace(src, dst)

            with (
                patch.object(optimize_release_assets.os, "replace", side_effect=_flaky_replace),
                patch.object(optimize_release_assets.time, "sleep"),
            ):
                optimize_release_assets._atomic_write_bytes(target, b'{"ok": 1}')

            self.assertEqual(calls["n"], 4)
            self.assertEqual(target.read_bytes(), b'{"ok": 1}')

            # 连续 5 次都 PermissionError 时向上抛出，且清理残留临时文件
            with (
                patch.object(optimize_release_assets.os, "replace", side_effect=PermissionError("always locked")),
                patch.object(optimize_release_assets.time, "sleep"),
            ):
                with self.assertRaises(PermissionError):
                    optimize_release_assets._atomic_write_bytes(target, b'{"ok": 2}')

            self.assertEqual(list(Path(td).glob(".*.tmp.*")), [])

    def test_sticker_failure_preserves_original_sources_and_rules_json(self):
        with tempfile.TemporaryDirectory(prefix="miku_sticker_safe_") as td:
            root_tmp = Path(td)
            dist = root_tmp / "dist"
            cache = root_tmp / "cache"
            sdir = dist / "表情包"
            sdir.mkdir(parents=True, exist_ok=True)
            src_ok = sdir / "开心.png"
            src_bad = sdir / "坏图.gif"
            src_ok.write_bytes(b"PNG-OK-CONTENT")
            src_bad.write_bytes(b"GIF-CORRUPTED")
            orig_rules = json.dumps(
                {
                    "enabled": True,
                    "files": {
                        "开心.png": {"keywords": ["开心"]},
                        "坏图.gif": {"keywords": ["坏图"]},
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
            rules_path = sdir / "规则.json"
            rules_path.write_text(orig_rules, encoding="utf-8")

            # 场景 1：中途某张表情包转码抛异常 -> 前面已落盘 .webp 的源 .png 绝不被提前删，规则.json 保持原状
            def _partial_fail_run_task(task: dict) -> dict:
                src_p = Path(task["src_path"])
                dst_p = Path(task["dst_path"])
                if src_p.name == "坏图.gif":
                    raise RuntimeError("mock decode error")
                dst_p.write_bytes(b"RIFF0000WEBP")
                return {
                    "category": task["category"],
                    "rel": task["rel"],
                    "before_bytes": task["before_bytes"],
                    "after_bytes": dst_p.stat().st_size,
                    "cache_hit": False,
                }

            with patch.object(optimize_release_assets, "_run_task", side_effect=_partial_fail_run_task):
                with self.assertRaises(RuntimeError):
                    optimize_release_assets._execute_in_process(dist, cache, workers=1, verbose=False)

            self.assertTrue(src_ok.is_file(), "中途异常时严禁提前删除已转完的旧 .png 源文件")
            self.assertTrue(src_bad.is_file(), "失败的旧 .gif 源文件应保留")
            self.assertEqual(rules_path.read_text(encoding="utf-8"), orig_rules, "中途异常时 规则.json 不应被改动")

            # 场景 2：全部 .webp 落盘后若 规则.json 更新失败 -> 全部旧 .png/.gif 源文件仍完好保留
            def _all_ok_run_task(task: dict) -> dict:
                dst_p = Path(task["dst_path"])
                dst_p.write_bytes(b"RIFF0000WEBP")
                return {
                    "category": task["category"],
                    "rel": task["rel"],
                    "before_bytes": task["before_bytes"],
                    "after_bytes": dst_p.stat().st_size,
                    "cache_hit": False,
                }

            with (
                patch.object(optimize_release_assets, "_run_task", side_effect=_all_ok_run_task),
                patch.object(optimize_release_assets, "sync_sticker_rules", side_effect=OSError("rules write failed")),
            ):
                with self.assertRaises(OSError):
                    optimize_release_assets._execute_in_process(dist, cache, workers=1, verbose=False)

            self.assertTrue(src_ok.is_file(), "规则.json 更新失败时严禁删除旧 .png 源文件")
            self.assertTrue(src_bad.is_file(), "规则.json 更新失败时严禁删除旧 .gif 源文件")


@unittest.skipUnless(HAS_QT, "Requires PySide6")
class Wave5AssetOptimizerAndFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _populate_mini_dist(self, dist: Path) -> dict[str, bytes]:
        """构造迷你模拟发布目录（仅拷贝极少量真实切片），完全不触碰原仓库资产。"""
        originals: dict[str, bytes] = {}
        assets = dist / "assets"
        assets.mkdir(parents=True, exist_ok=True)

        # A. 迷你睡衣 clip.zip（取真实 dj/clip.zip 的 meta.json + 前 2 帧）
        src_dj = ROOT / "assets/skins/pajama/actions/dj/clip.zip"
        dst_dj = assets / "skins/pajama/actions/dj/clip.zip"
        dst_dj.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src_dj, "r") as zin, zipfile.ZipFile(dst_dj, "w", compression=zipfile.ZIP_STORED) as zout:
            for name in ("meta.json", "0000.webp", "0001.webp"):
                zout.writestr(name, zin.read(name), compress_type=zipfile.ZIP_STORED)

        # B. 迷你节日 painted-idle/cels/blow_pinwheel/christmas.zip（取含 PNG 擦除蒙版的真实 key-0.webp 与 key-1.webp）
        src_fest = ROOT / "assets/festival-costumes/painted-idle/cels/blow_pinwheel/christmas.zip"
        dst_fest = assets / "festival-costumes/painted-idle/cels/blow_pinwheel/christmas.zip"
        dst_fest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src_fest, "r") as zin, zipfile.ZipFile(dst_fest, "w", compression=zipfile.ZIP_STORED) as zout:
            zout.comment = zin.comment
            for name in ("key-0.webp", "key-1.webp"):
                raw = zin.read(name)
                originals[f"festival:{name}"] = raw
                zout.writestr(name, raw, compress_type=zipfile.ZIP_STORED)

        # C. 迷你 表情包/（含多帧 GIF、静图 PNG 以及同名碰撞「笑出声.gif + 笑出声.png」+ 规则.json）
        sticker_src = next((p for p in build_release.STICKER_SRC_CANDIDATES if p.is_dir()), None)
        dst_stickers = dist / "表情包"
        dst_stickers.mkdir(parents=True, exist_ok=True)
        if sticker_src is not None and (sticker_src / "笑出声.gif").is_file() and (sticker_src / "笑出声.png").is_file():
            shutil.copy2(sticker_src / "笑出声.gif", dst_stickers / "笑出声.gif")
            shutil.copy2(sticker_src / "笑出声.png", dst_stickers / "笑出声.png")
            sample_png = next(p for p in sorted(sticker_src.glob("*.png")) if p.name != "笑出声.png")
            shutil.copy2(sample_png, dst_stickers / sample_png.name)
            rules = {
                "enabled": True,
                "default_probability": 100,
                "default_cooldown_minutes": 15,
                "min_interval_seconds": 0,
                "max_candidates": 40,
                "files": {
                    "笑出声.png": {"keywords": ["哈哈", "好笑"], "description": "静态开怀大笑"},
                    "笑出声.gif": {"keywords": ["哈哈哈", "笑死"], "description": "动态开怀大笑"},
                    sample_png.name: {"keywords": ["测试表情"], "description": "静态测试图"},
                },
            }
            (dst_stickers / "规则.json").write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")

        # D. 迷你 idle-painted drawings.zip & swing-cels.zip（保留 registration.json）
        src_idle = ROOT / "assets/idle-painted/catch_petal/drawings.zip"
        dst_idle = assets / "idle-painted/catch_petal/drawings.zip"
        dst_idle.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src_idle, "r") as zin, zipfile.ZipFile(dst_idle, "w", compression=zipfile.ZIP_STORED) as zout:
            zout.writestr("key-0.webp", zin.read("key-0.webp"), compress_type=zipfile.ZIP_STORED)

        src_swing = ROOT / "assets/swing/swing-cels.zip"
        dst_swing = assets / "swing/swing-cels.zip"
        dst_swing.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src_swing, "r") as zin, zipfile.ZipFile(dst_swing, "w", compression=zipfile.ZIP_STORED) as zout:
            zout.writestr("registration.json", zin.read("registration.json"), compress_type=zipfile.ZIP_STORED)
            zout.writestr("body/000.webp", zin.read("body/000.webp"), compress_type=zipfile.ZIP_STORED)

        # E. 迷你 day-hug zip & festival-costumes/*.webp
        src_hug = ROOT / "assets/day-hug/idle-rest.zip"
        dst_hug = assets / "day-hug/idle-rest.zip"
        dst_hug.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src_hug, "r") as zin, zipfile.ZipFile(dst_hug, "w", compression=zipfile.ZIP_STORED) as zout:
            zout.writestr("00.webp", zin.read("00.webp"), compress_type=zipfile.ZIP_STORED)

        dst_fc = assets / "festival-costumes/christmas.webp"
        dst_fc.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "assets/festival-costumes/christmas.webp", dst_fc)

        # F. 4 处散落 PNG 及其辅助清单/蒙版，便于完整端到端验证 .png -> .webp 自动回退
        for rel in (
            "rig.json",
            "miku-rig-atlas.png",
            "miku-rig-body.png",
            "sleeve-underpainting.png",
            "sleep-eyelids.png",
            "fan-cels/rig.json",
            "fan-cels/raise-1.png",
            "umbrella-cels/rig.json",
            "umbrella-cels/rest.png",
            "festival-costumes/masks/fan-cels/raise-1.png",
            "festival-costumes/masks/umbrella-cels/rest.png",
        ):
            src = ROOT / "assets" / rel
            dst = assets / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        for gname in ("gift_leek.png", "gift_tangyuan.png", "tangyuan-spoon.png"):
            dst = dist / "gift_assets" / gname
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "gift_assets" / gname, dst)

        return originals

    def test_refuses_to_optimize_repo_root(self):
        with tempfile.TemporaryDirectory(prefix="miku_guard_") as td:
            with self.assertRaises(ValueError):
                optimize_release_assets.optimize_release_dir(ROOT, Path(td), verbose=False)

    def test_optimize_clip_v2_non_square_writes_exact_dimensions(self):
        self.assertEqual(optimize_release_assets.PIPELINE_VERSION, "b2-v2")
        with tempfile.TemporaryDirectory(prefix="miku_clip_v2_wide_") as td:
            root_tmp = Path(td)
            dist = root_tmp / "dist"
            cache = root_tmp / "cache"
            clip_v2 = dist / "assets" / "skins" / "pajama" / "actions" / "wide_demo" / "clip_v2.zip"
            clip_v2.parent.mkdir(parents=True, exist_ok=True)

            # 生成一张 1024x512 非正方形测试帧（预期缩放到 768x384）
            img = QImage(1024, 512, QImage.Format_ARGB32)
            img.fill(QColor(57, 197, 187, 255))
            qbuf = QBuffer()
            qbuf.open(QIODevice.WriteOnly)
            self.assertTrue(img.save(qbuf, "WEBP", 95))
            frame_bytes = bytes(qbuf.data())
            qbuf.close()

            meta_src = {"fps": 24.0, "frames": 1, "width": 1024, "height": 512, "size": 1024}
            manifest_src = {"width": 1024, "height": 512, "size": [1024, 512]}
            with zipfile.ZipFile(clip_v2, "w", compression=zipfile.ZIP_STORED) as zout:
                # 刻意将 meta.json / manifest.json 置于 .webp 帧之前，验证延迟精确回写
                zout.writestr("meta.json", json.dumps(meta_src).encode("utf-8"))
                zout.writestr("manifest.json", json.dumps(manifest_src).encode("utf-8"))
                zout.writestr("0000.webp", frame_bytes)

            report = optimize_release_assets.optimize_release_dir(dist, cache, workers=1, verbose=False)
            self.assertEqual(report["pipeline_version"], "b2-v2")
            self.assertEqual(report["categories"]["A_pajama_clips"]["count"], 1)

            with zipfile.ZipFile(clip_v2, "r") as zf:
                out_frame = QImage.fromData(zf.read("0000.webp"), "WEBP")
                self.assertFalse(out_frame.isNull())
                self.assertEqual(out_frame.size().toTuple(), (768, 384))

                meta_out = json.loads(zf.read("meta.json").decode("utf-8"))
                self.assertEqual(meta_out["width"], 768)
                self.assertEqual(meta_out["height"], 384)
                self.assertEqual(meta_out["size"], 768)

                manifest_out = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertEqual(manifest_out["width"], 768)
                self.assertEqual(manifest_out["height"], 384)
                self.assertEqual(manifest_out["size"], [768, 384])

    def test_end_to_end_b2_optimization_bit_exact_masks_cache_and_webp_fallbacks(self):
        with tempfile.TemporaryDirectory(prefix="miku_wave5_opt_") as td:
            root_tmp = Path(td)
            dist1 = root_tmp / "dist1"
            dist2 = root_tmp / "dist2"
            cache_dir = root_tmp / "cache"

            originals = self._populate_mini_dist(dist1)
            # 拷贝完全相同的 mtime/size 用于二次增量缓存命中验收
            shutil.copytree(dist1, dist2, copy_function=shutil.copy2)

            report1 = optimize_release_assets.optimize_release_dir(dist1, cache_dir, workers=2, verbose=False)
            self.assertGreater(report1["task_count"], 10)
            self.assertEqual(report1["cache_hits"], 0)
            self.assertGreater(report1["saved_bytes"], 0)

            # A. 睡衣 768px + meta.json 同步
            with zipfile.ZipFile(dist1 / "assets/skins/pajama/actions/dj/clip.zip", "r") as zf:
                meta = json.loads(zf.read("meta.json").decode("utf-8"))
                self.assertEqual(meta["size"], 768)
                frame0 = QImage.fromData(zf.read("0000.webp"), "WEBP")
                self.assertFalse(frame0.isNull())
                self.assertEqual(frame0.size().toTuple(), (768, 768))

            # B. 节日 zip 8 字节头 + 无损 VP8L 擦除蒙版经 _decode_mask 比特级无损解码
            with zipfile.ZipFile(
                dist1 / "assets/festival-costumes/painted-idle/cels/blow_pinwheel/christmas.zip", "r"
            ) as zf:
                for key_name in ("key-0.webp", "key-1.webp"):
                    orig_raw = originals[f"festival:{key_name}"]
                    opt_raw = zf.read(key_name)
                    ox1, oy1, clen1 = struct.unpack_from("<HHI", orig_raw, 0)
                    ox2, oy2, clen2 = struct.unpack_from("<HHI", opt_raw, 0)
                    self.assertEqual((ox1, oy1), (ox2, oy2))
                    orig_mask_raw = orig_raw[8 + clen1 :]
                    opt_mask_raw = opt_raw[8 + clen2 :]
                    if orig_mask_raw:
                        self.assertEqual(opt_mask_raw[:4], b"RIFF")
                        self.assertEqual(opt_mask_raw[8:16], b"WEBPVP8L")
                        m_orig = painted_idle_festival._decode_mask(orig_mask_raw)
                        m_opt = painted_idle_festival._decode_mask(opt_mask_raw)
                        self.assertEqual(m_orig.size(), m_opt.size())
                        self.assertEqual(bytes(m_orig.constBits()), bytes(m_opt.constBits()), f"{key_name} 蒙版非比特级无损")
                    decoded = painted_idle_festival._decode_patch_bytes(opt_raw, key_name)
                    self.assertIsNotNone(decoded)

            # C. 表情包：GIF -> <=256px AnimWebP，PNG -> WebP，同名碰撞全保留，规则.json 同步且 previous_names 可解析
            sdir = dist1 / "表情包"
            if (sdir / "规则.json").is_file():
                self.assertEqual(list(sdir.glob("*.gif")), [])
                self.assertEqual(list(sdir.glob("*.png")), [])
                self.assertTrue((sdir / "笑出声.webp").is_file())
                self.assertTrue((sdir / "笑出声_动图.webp").is_file())

                anim_reader = QImageReader(str(sdir / "笑出声_动图.webp"))
                self.assertTrue(anim_reader.canRead())
                self.assertTrue(anim_reader.supportsAnimation())
                self.assertGreater(anim_reader.imageCount(), 1)
                self.assertLessEqual(max(anim_reader.size().toTuple()), 320)
                del anim_reader
                movie = QMovie(str(sdir / "笑出声_动图.webp"))
                self.assertTrue(movie.isValid())
                movie.stop()
                movie.setFileName("")
                del movie

                rules = json.loads((sdir / "规则.json").read_text(encoding="utf-8"))
                self.assertIn("笑出声.webp", rules["files"])
                self.assertIn("笑出声_动图.webp", rules["files"])
                self.assertIn("笑出声.png", rules["files"]["笑出声.webp"]["previous_names"])
                self.assertIn("笑出声.gif", rules["files"]["笑出声_动图.webp"]["previous_names"])

                engine = StickerEngine()
                offer = engine.search_candidates(sdir, "哈哈哈太逗了笑死我了", limit=10)
                self.assertTrue(bool(offer))
                resolved_old = offer.resolve("笑出声.gif")
                self.assertIsNotNone(resolved_old)
                self.assertEqual(resolved_old.name, "笑出声_动图.webp")

            # D & E. swing-cels.zip 保留 registration.json，day-hug 与 festival-costumes/*.webp 正常解码
            with zipfile.ZipFile(dist1 / "assets/swing/swing-cels.zip", "r") as zf:
                self.assertIn("registration.json", zf.namelist())
                self.assertFalse(QImage.fromData(zf.read("body/000.webp"), "WEBP").isNull())
            with zipfile.ZipFile(dist1 / "assets/day-hug/idle-rest.zip", "r") as zf:
                self.assertFalse(QImage.fromData(zf.read("00.webp"), "WEBP").isNull())
            self.assertFalse(QImage(str(dist1 / "assets/festival-costumes/christmas.webp")).isNull())

            # F. 4 个散落 PNG 加载器在仅剩 .webp（无 .png）时的无缝回退验收
            assets1 = dist1 / "assets"
            for gone in (
                assets1 / "miku-rig-atlas.png",
                assets1 / "miku-rig-body.png",
                assets1 / "sleeve-underpainting.png",
                assets1 / "fan-cels/raise-1.png",
                assets1 / "umbrella-cels/rest.png",
                dist1 / "gift_assets/gift_leek.png",
                dist1 / "gift_assets/gift_tangyuan.png",
                dist1 / "gift_assets/tangyuan-spoon.png",
            ):
                self.assertFalse(gone.exists(), f"应已删除原 PNG: {gone}")
                self.assertTrue(gone.with_suffix(".webp").is_file(), f"应生成同名 WebP: {gone.with_suffix('.webp')}")

            # 1) gift_art.py 回退读取（含元宵瓷勺）
            with patch("app_paths.app_root", return_value=dist1):
                leek = gift_art.Gift("gift_leek")
                self.assertEqual(leek.image.size().toTuple(), (512, 512))
                tangyuan = gift_art.Gift("gift_tangyuan")
                self.assertEqual(tangyuan.image.size().toTuple(), (512, 512))
                self.assertEqual(len(tangyuan.spoons), 2)

            # 2) rig.py 回退读取 miku-rig-atlas.webp / miku-rig-body.webp 并正常渲染
            puppet = PuppetRenderer(assets1)
            rendered = puppet.render(256, Pose())
            self.assertFalse(rendered.isNull())
            self.assertEqual(rendered.width(), 256)

            # 3) shelter_arm.py 回退读取 sleeve-underpainting.webp 与 umbrella-cels/rest.webp（含节日染色蒙版不失效！）
            under = shelter_arm._underpainting(assets1)
            self.assertEqual(under.size(), shelter_arm._SLEEVE_TILE.size())
            u_paint = shelter_arm._Paintings(assets1 / "umbrella-cels", festival_key="christmas")
            u_img = u_paint.master(assets1 / "umbrella-cels/rest.png")
            self.assertFalse(u_img.isNull())
            u_paint.close()

            # 4) hand_fan.py + shelter_arm.py 回退读取 fan-cels/raise-1.webp（含节日染色蒙版不失效！）
            resolved_fan = hand_fan.resolve_fan_image_path(assets1, "raise-1.png")
            self.assertEqual(resolved_fan.suffix.lower(), ".webp")
            f_paint = shelter_arm._Paintings(assets1 / "fan-cels", festival_key="christmas")
            f_img = f_paint.master(assets1 / "fan-cels/raise-1.png")
            self.assertFalse(f_img.isNull())
            f_paint.close()

            # 二次构建：100% 命中增量缓存
            report2 = optimize_release_assets.optimize_release_dir(dist2, cache_dir, workers=2, verbose=False)
            self.assertEqual(report2["task_count"], report1["task_count"])
            self.assertEqual(report2["cache_hits"], report2["task_count"])
            if (dist2 / "表情包" / "规则.json").is_file():
                rules2 = json.loads((dist2 / "表情包" / "规则.json").read_text(encoding="utf-8"))
                self.assertIn("笑出声_动图.webp", rules2["files"])


if __name__ == "__main__":
    unittest.main()

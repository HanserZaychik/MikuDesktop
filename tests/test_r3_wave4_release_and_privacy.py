"""R3 Wave 4B：v3.1 发布管线瘦身修复、内置清楷字体保护、隐私审计补盲与文档同步单测。"""
from __future__ import annotations

from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_release


PAJAMA_STREAM_ACTIONS = (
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


V30_NEW_RUNTIME_MODULES = (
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
)


V31_NEW_RUNTIME_MODULES = (
    "skin_manifest",
    "chat_composer_widgets",
    "chat_panel_settings_ui",
    "chat_panel_settings_logic",
    "voice_text_and_pack",
    "voice_tts_http",
    "voice_local_supervisor",
    "api_protocol",
    "api_http_sse",
    "codex",
    "codex_ui",
    "sing_cover_capture",
    "sing_cover_store",
    "sing_cover_engine",
    "sing_cover_ui",
)


class R3Wave4ReleaseAndPrivacyTests(unittest.TestCase):
    def test_v30_version_docs_and_privacy_cleanliness(self):
        from miku_core.app_meta import APP_VERSION

        self.assertEqual(build_release.VERSION, APP_VERSION)
        self.assertEqual(build_release.OUT_ZIP.name, f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip")

        manual_md = (ROOT / "docs" / "安装与使用说明书.md").read_text(encoding="utf-8")
        readme_md = (ROOT / "README.md").read_text(encoding="utf-8")
        bridge_py = (ROOT / "bridge.py").read_text(encoding="utf-8")
        html_out = build_release.markdown_to_pretty_html(manual_md)

        compact_groups = ("外观显示", "对话人设", "音乐白噪", "作息按键", "初音语音")
        version_highlights = (
            APP_VERSION,
            f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
        )
        required_highlights = (
            # v3.1 核心升级亮点
            "28 秒长循环",
            "多轨自由调音台",
            "暖炉噼啪",
            "夏夜微虫",
            "随机氛围",
            "四时段非滤镜感昼夜光影",
            "6 通道正交微表情",
            "花间图鉴",
            "skin_manifest.json",
            "ElidedComboBox",
            # v3.0 8 项核心升级亮点（完整延续）
            "Media Foundation",
            "waveOut",
            "waveIn",
            "30fps 真实声波口型同步",
            "流式分句连播",
            "按住说话（PTT）",
            "Alt+V",
            "Barge-in",
            "/audio/transcriptions",
            "WASAPI Loopback",
            "窗口标题栏",
            "不设闲时自主跳上",
            "零窗口标题采集",
            "抛物线惯性落地微回弹",
            "多显示器跨屏顺滑漫步",
            "电量低于 15%",
            "CPU 持续高负载",
            "花间周记",
            "#1E6B58",
            "朱红邮戳",
            "5 阶黛竹青月度专注热力图",
            "场景知觉",
            "GetWindowTextW",
            "键鼠节奏伴读",
            "GetLastInputInfo()",
            # 既有 v2.7 核心体验与 v4.0 四层语义字体升级完整保留
            "LXGW Neo XiHei",
            "Inter-TabularNums",
            "霞鹜文楷 Lite Regular",
            "黛竹青",
            "玄冬楷书",
            "淡金双框",
            "宣纸圆角投影右键菜单",
            "防滚轮误改",
            "动态落地接触投影",
            "暖金",
            "轻声清唱",
            "全场景口型同步",
            "自动绕过系统代理",
        )

        for doc_name, text in (
            ("docs/安装与使用说明书.md", manual_md),
            ("README.md", readme_md),
            ("HTML说明书", html_out),
        ):
            for item in version_highlights:
                self.assertIn(item, text, f"{doc_name} 缺少 v3.3 版本标识: {item}")

        for doc_name, text in (
            ("docs/安装与使用说明书.md", manual_md),
            ("README.md", readme_md),
            ("HTML说明书", html_out),
        ):
            for grp in compact_groups:
                self.assertIn(grp, text, f"{doc_name} 缺少设置紧凑分组名: {grp}")
            for pat in build_release.build_privacy_patterns():
                self.assertIsNone(
                    re.search(pat, text, re.IGNORECASE),
                    f"{doc_name} 命中隐私红线规则: {pat}",
                )

        # README.md 保留完整技术与版本特性校验；用户向说明书已解绑研发黑话
        for item in required_highlights:
            self.assertIn(item, readme_md, f"README.md 缺少 v3.0/延续亮点内容: {item}")

        # bridge.py 随便携包分发，亦必须 100% 通过隐私红线正则零误报
        for pat in build_release.build_privacy_patterns():
            self.assertIsNone(
                re.search(pat, bridge_py, re.IGNORECASE),
                f"bridge.py 命中隐私红线规则: {pat}",
            )

        # 说明书与 README 内不再残留旧的 4 个非紧凑分组名
        for old_grp in ("外观与显示", "AI 对话与人设", "音乐与白噪音", "作息与快捷键"):
            self.assertNotIn(old_grp, manual_md, f"说明书残留旧分组名: {old_grp}")
            self.assertNotIn(old_grp, html_out, f"HTML说明书残留旧分组名: {old_grp}")
            self.assertNotIn(old_grp, readme_md, f"README 残留旧分组名: {old_grp}")

    def test_collect_project_modules_covers_all_v30_runtime_modules(self):
        mods = build_release.collect_project_modules()
        for mod in (*V30_NEW_RUNTIME_MODULES, *V31_NEW_RUNTIME_MODULES):
            self.assertIn(mod, mods, f"collect_project_modules 漏收 v3.0/v3.1 运行时模块: {mod}")
        for baked in build_release.OFFLINE_BAKE_MODULES:
            self.assertNotIn(baked, mods, f"collect_project_modules 不应包含离线烘焙模块: {baked}")

    def test_prune_internal_dlls_removes_both_qt6svg_paths(self):
        self.assertIn(Path("Qt6Svg.dll"), build_release.REDUNDANT_INTERNAL_FILES)
        self.assertIn(Path("PySide6/Qt6Svg.dll"), build_release.REDUNDANT_INTERNAL_FILES)

        with tempfile.TemporaryDirectory(prefix="miku_qt6svg_prune_") as td:
            dist = Path(td) / "MikuDesktop"
            internal = dist / "_internal"
            top_svg = internal / "Qt6Svg.dll"
            nested_svg = internal / "PySide6" / "Qt6Svg.dll"
            keep_webp = internal / "PySide6" / "plugins" / "imageformats" / "qwebp.dll"

            top_svg.parent.mkdir(parents=True, exist_ok=True)
            nested_svg.parent.mkdir(parents=True, exist_ok=True)
            keep_webp.parent.mkdir(parents=True, exist_ok=True)

            top_svg.write_bytes(b"S" * 617000)
            nested_svg.write_bytes(b"N" * 123456)
            keep_webp.write_bytes(b"W" * 4096)

            removed_n, removed_bytes = build_release.prune_internal_dlls(dist)
            self.assertEqual(removed_n, 2)
            self.assertEqual(removed_bytes, 617000 + 123456)
            self.assertFalse(top_svg.exists(), "_internal/Qt6Svg.dll 应被删除")
            self.assertFalse(nested_svg.exists(), "_internal/PySide6/Qt6Svg.dll 应被删除")
            self.assertTrue(keep_webp.is_file(), "有效插件 qwebp.dll 不得误删")

    def test_is_orphan_asset_filters_pajama_loose_frames_and_protects_fonts_and_core_assets(self):
        # 1) 睡衣 9 套流式动作目录下废弃散帧 .webp 必须全部过滤（带/不带 assets/ 前缀）
        for act in PAJAMA_STREAM_ACTIONS:
            for sample in (
                f"skins/pajama/actions/{act}/00.webp",
                f"assets/skins/pajama/actions/{act}/08.webp",
                f"skins/pajama/actions/{act}/frame_extra.WEBP",
            ):
                with self.subTest(orphan_pajama=sample):
                    self.assertTrue(build_release.is_orphan_asset(sample), f"漏滤睡衣废弃散帧: {sample}")

            # 对应动作目录下的 clip.zip / clip_v2.zip 绝不过滤
            for keep_clip in (
                f"skins/pajama/actions/{act}/clip.zip",
                f"skins/pajama/actions/{act}/clip_v2.zip",
                f"assets/skins/pajama/actions/{act}/clip.zip",
            ):
                with self.subTest(keep_clip=keep_clip):
                    self.assertFalse(build_release.is_orphan_asset(keep_clip), f"误杀睡衣流式压缩包: {keep_clip}")

        # 2) 内置四款开源字体、OFL.txt、睡衣 base/ 与 rig/、spring-hum.wav 与 voice_pack/ 100% 放行
        must_keep = (
            "assets/fonts/LXGWNeoXiHei.ttf",
            "assets/fonts/Inter-TabularNums.ttf",
            "assets/fonts/LXGWWenKaiLite-Regular.ttf",
            "assets/fonts/XuandongKaishu.ttf",
            "assets/fonts/OFL.txt",
            "fonts/LXGWNeoXiHei.ttf",
            "fonts/Inter-TabularNums.ttf",
            "fonts/LXGWWenKaiLite-Regular.ttf",
            "fonts/XuandongKaishu.ttf",
            "fonts/OFL.txt",
            "skins/pajama/base/idle_open.webp",
            "skins/pajama/base/idle_blink.webp",
            "skins/pajama/rig/rig.json",
            "skins/pajama/rig/head_open.webp",
            "spring-hum.wav",
            "assets/spring-hum.wav",
            "voice_pack/manifest.json",
            "voice_pack/greeting_morning_01.mp3",
            "assets/voice_pack/manifest.json",
        )
        for rel in must_keep:
            with self.subTest(must_keep=rel):
                self.assertFalse(build_release.is_orphan_asset(rel), f"误杀核心资产: {rel}")

        # 3) 对真实仓库目录 assets/skins/pajama 与 assets/fonts 执行实证核验
        pajama_actions_dir = ROOT / "assets" / "skins" / "pajama" / "actions"
        loose_count = 0
        loose_bytes = 0
        kept_clips = 0
        for fp in pajama_actions_dir.rglob("*"):
            if not fp.is_file():
                continue
            rel = fp.relative_to(ROOT / "assets").as_posix()
            if fp.suffix.lower() == ".webp":
                self.assertTrue(build_release.is_orphan_asset(rel), f"真实废弃散帧未过滤: {rel}")
                loose_count += 1
                loose_bytes += fp.stat().st_size
            elif fp.name in ("clip.zip", "clip_v2.zip"):
                self.assertFalse(build_release.is_orphan_asset(rel), f"真实 clip.zip 被误杀: {rel}")
                kept_clips += 1
        self.assertGreaterEqual(loose_count, 50)
        self.assertGreater(loose_bytes, 1 * 1024 * 1024)
        self.assertGreaterEqual(kept_clips, 9)

        for sub in ("base", "rig"):
            for fp in (ROOT / "assets" / "skins" / "pajama" / sub).rglob("*"):
                if fp.is_file():
                    rel = fp.relative_to(ROOT / "assets").as_posix()
                    self.assertFalse(build_release.is_orphan_asset(rel), f"误杀睡衣 {sub}/ 资产: {rel}")

        for fp in (ROOT / "assets" / "fonts").rglob("*"):
            if fp.is_file():
                rel = fp.relative_to(ROOT / "assets").as_posix()
                self.assertFalse(build_release.is_orphan_asset(rel), f"误杀字体目录资产: {rel}")

    def test_verify_builtin_fonts_in_dist(self):
        # 源仓自身必须完整包含 4 个内置开源字体与协议文件
        self.assertEqual(len(build_release.BUILTIN_FONT_FILES), 5)
        self.assertIn("assets/fonts/LXGWWenKaiLite-Regular.ttf", build_release.BUILTIN_FONT_FILES)
        build_release._verify_builtin_fonts_in_dist(ROOT)

        with tempfile.TemporaryDirectory(prefix="miku_fonts_verify_") as td:
            dist = Path(td)
            # 缺失时断言失败
            with self.assertRaises(AssertionError):
                build_release._verify_builtin_fonts_in_dist(dist)

            for rel in build_release.BUILTIN_FONT_FILES:
                fp = dist / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(b"FONT-DATA")
            build_release._verify_builtin_fonts_in_dist(dist)

            # 任一文件为空（0 字节）时断言失败
            empty_target = dist / "assets/fonts/XuandongKaishu.ttf"
            empty_target.write_bytes(b"")
            with self.assertRaises(AssertionError):
                build_release._verify_builtin_fonts_in_dist(dist)

    def _make_clean_dist(self, base: Path) -> Path:
        dist = base / "MikuDesktop"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "readme_clean.txt").write_text("MikuDesktop v3.0 clean release\n", encoding="utf-8")
        # _internal 内的 .zip 与二进制不受文本内容扫描误伤
        internal = dist / "_internal"
        internal.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(internal / "base_library.zip", "w") as zf:
            zf.writestr("dummy.txt", "internal-only")
        # 正常资产 zip（无敏感文本）
        assets_dir = dist / "assets" / "skins" / "pajama" / "actions" / "dj"
        assets_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(assets_dir / "clip.zip", "w") as zf:
            zf.writestr("meta.json", '{"fps": 24, "size": 768}')
        return dist

    def test_run_privacy_audit_blocks_secrets_forbidden_files_exts_and_zip_leaks(self):
        # 构造非真实测试令牌，避免误触静态安全扫描
        fake_sk_proj = "sk-proj-" + "AbCdEf0123456789_-" * 2
        fake_sk_or = "sk-or-v1-" + "9a8b7c6d5e4f3a2b1c0d"
        fake_aiza = "AIza" + "XyZ0123456789_-" * 2 + "12345"
        fake_dpapi = "dpapi:" + "QWERTYUIOP123456+/=="

        # 0) 干净目录应通过审计
        with tempfile.TemporaryDirectory(prefix="miku_privacy_ok_") as td:
            dist = self._make_clean_dist(Path(td))
            with patch.object(build_release, "DIST_APP_DIR", dist):
                build_release.run_privacy_audit()

        # 1) 新增密钥与自用工作区路径正则：sk-proj- / sk-or-v1- / AIza / dpapi: / F:/Miku_bot / Antigravity_Workspace / Miku_Sing_Lab
        for label, secret in (
            ("sk-proj", fake_sk_proj),
            ("sk-or-v1", fake_sk_or),
            ("AIza", fake_aiza),
            ("dpapi", fake_dpapi),
            ("slash-bot", "F:/" + "Miku_bot"),
            ("workspace", "Antigravity" + "_Workspace"),
            ("sing-lab", "Miku_Sing" + "_Lab"),
        ):
            with self.subTest(secret_kind=label):
                with tempfile.TemporaryDirectory(prefix=f"miku_priv_{label}_") as td:
                    dist = self._make_clean_dist(Path(td))
                    (dist / "leak.txt").write_text(f"token={secret}\n", encoding="utf-8")
                    with patch.object(build_release, "DIST_APP_DIR", dist):
                        with self.assertRaises(RuntimeError):
                            build_release.run_privacy_audit()

        # 2) 新增敏感文件、敏感后缀与目录名拦截（含本机 TTS / ASR / 翻唱 / WAL / 备份等运行产物）
        forbidden_files = (
            "local_tts_dir.txt",
            "local_tts_server.log",
            "local_tts_server.log.1",
            "local_asr_dir.txt",
            "local_asr_server.log",
            "local_asr_server.log.1",
            "local_sing_dir.txt",
            "local_sing_server.log",
            "local_sing_server.log.1",
            "daily_lot.json",
            "festival_visits.json",
            "companion_state.json",
            "weather-cache.json",
            "desktop_history.json",
            "covers.json",
            "desktop_memory.sqlite3-wal",
            "desktop_memory.sqlite3-shm",
            "settings.json.corrupt.bak",
            ".env",
        )
        for fname in forbidden_files:
            with self.subTest(forbidden_file=fname):
                with tempfile.TemporaryDirectory(prefix="miku_priv_fname_") as td:
                    dist = self._make_clean_dist(Path(td))
                    (dist / fname).write_text("clean content\n", encoding="utf-8")
                    with patch.object(build_release, "DIST_APP_DIR", dist):
                        with self.assertRaises(RuntimeError):
                            build_release.run_privacy_audit()

        for dname in (
            "tts_cache",
            "asr_cache",
            "sing_covers",
            "sing_capture_tmp",
            "ambient_cache",
            ".longloop_v2",
            "sfx_cache",
            "chat_stickers",
            "sticker_cache",
        ):
            with self.subTest(forbidden_dir=dname):
                with tempfile.TemporaryDirectory(prefix="miku_priv_dir_") as td:
                    dist = self._make_clean_dist(Path(td))
                    (dist / dname).mkdir()
                    with patch.object(build_release, "DIST_APP_DIR", dist):
                        with self.assertRaises(RuntimeError):
                            build_release.run_privacy_audit()

        # 3) 新增扫描扩展名：.vbs / .env / .ini / .cfg / .toml
        for fname, secret in (
            ("launcher.vbs", fake_sk_proj),
            ("sample.env", fake_aiza),
            ("app.ini", fake_dpapi),
            ("voice.cfg", fake_sk_proj),
            ("config.toml", fake_aiza),
        ):
            with self.subTest(ext_scan=fname):
                with tempfile.TemporaryDirectory(prefix="miku_priv_ext_") as td:
                    dist = self._make_clean_dist(Path(td))
                    (dist / fname).write_text(f"val = '{secret}'\n", encoding="utf-8")
                    with patch.object(build_release, "DIST_APP_DIR", dist):
                        with self.assertRaises(RuntimeError):
                            build_release.run_privacy_audit()

        # 4) 非 _internal/ 下的 .zip 归档内部文本成员泄密拦截
        for member_name, secret in (
            ("nested/meta.json", fake_sk_proj),
            ("notes.txt", fake_aiza),
            ("cfg/app.ini", fake_dpapi),
            ("scripts/run.ps1", fake_sk_proj),
            ("doc.md", fake_aiza),
            ("extra.cfg", fake_dpapi),
            ("helper.py", fake_sk_proj),
        ):
            with self.subTest(zip_member=member_name):
                with tempfile.TemporaryDirectory(prefix="miku_priv_zip_") as td:
                    dist = self._make_clean_dist(Path(td))
                    bad_zip = dist / "assets" / "bundle.zip"
                    bad_zip.parent.mkdir(parents=True, exist_ok=True)
                    with zipfile.ZipFile(bad_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        zf.writestr(member_name, f"leaked={secret}\n")
                    with patch.object(build_release, "DIST_APP_DIR", dist):
                        with self.assertRaises(RuntimeError) as ctx:
                            build_release.run_privacy_audit()
                    self.assertIn(member_name, str(ctx.exception))

        # 5) _internal/ 内的 .zip 归档不被当作外部文本包扫描
        with self.subTest(internal_zip_skipped=True):
            with tempfile.TemporaryDirectory(prefix="miku_priv_internal_zip_") as td:
                dist = self._make_clean_dist(Path(td))
                with zipfile.ZipFile(dist / "_internal" / "pkg.zip", "w") as zf:
                    zf.writestr("meta.json", f'{{"k": "{fake_sk_proj}"}}')
                with patch.object(build_release, "DIST_APP_DIR", dist):
                    build_release.run_privacy_audit()


if __name__ == "__main__":
    unittest.main()

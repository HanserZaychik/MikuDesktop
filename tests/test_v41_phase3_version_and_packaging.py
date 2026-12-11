# -*- coding: utf-8 -*-
"""MikuDesktop v4.1 Phase 3-C 综合单元测试：
1. miku_core/app_meta.py (v4.1 / 4.1.0)、miku_core/version_check.py 与 tools/sync_packaging_manifests.py 零 PySide6 隔离；
2. 轻量无感版本检测引擎（SemVer 数值比较、HTTPS/防 SSRF 校验、离线/冒烟零发包、双源解析、128KB 有界读取、
   5s 超时钳制、受控同域重定向、零遥测请求头、7 天周检节流与忽略版本）；
3. settings_store.py 更新检测默认项（update_check_auto=False 开箱零静默外联）、边界归一化与顶层零重导入；
4. miku_ui/maintenance_dialogs.py PatchUpdaterDialog 顶部版本检测卡片（向后兼容签名、后台线程不阻塞 UI、
   440px 零水平/垂直溢出、零尾部省略号、前往发布页与忽略版本闭环）；
5. tools/sync_packaging_manifests.py 默认发布态输出不污染模板、--in-place --repo 严格正则校验、
   落盘前隐私复扫阻断与 build_release.py --sync-manifests 接入；
6. 仓库 packaging/ 模板与 README.md / docs/安装与使用说明书.md v4.1 同步、0 禁用词与 0 隐私泄露。
"""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
for _p in (str(ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_release
from miku_core.app_meta import APP_SEMVER, APP_VERSION
from miku_core.version_check import (
    AUTO_CHECK_INTERVAL_SECONDS,
    MAX_RESPONSE_BYTES,
    VersionCheckResult,
    _SameHostHttpsRedirectHandler,
    fetch_latest_release,
    is_newer_version,
    is_version_ignored,
    parse_semver,
    should_auto_check_update,
    validate_update_url,
)
from settings_store import DEFAULTS, Store
import sync_packaging_manifests as spm

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton, QWidget
    from miku_ui.maintenance_dialogs import PatchUpdaterDialog


class _FakeHttpResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(body)
        self.headers = dict(headers or {})
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def close(self) -> None:
        self.closed = True


class Phase3CVersionMetaAndIsolationTests(unittest.TestCase):
    def test_app_meta_and_build_release_synced_to_v41_and_zero_qt_isolation(self):
        self.assertRegex(APP_VERSION, r"^v\d+\.\d+(?:\.\d+)?$")
        self.assertRegex(APP_SEMVER, r"^\d+\.\d+\.\d+$")
        self.assertEqual(build_release.VERSION, APP_VERSION)
        self.assertEqual(build_release.OUT_ZIP.name, f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip")
        self.assertEqual(build_release.CORE_ZIP.name, f"MikuDesktop_Core_{APP_VERSION}.zip")
        self.assertEqual(build_release.PATCH_ZIP.name, f"MikuDesktop_Patch_to_{APP_VERSION}.zip")

        mods = build_release.collect_project_modules()
        self.assertIn("miku_core.version_check", mods)

        for rel in ("miku_core/app_meta.py", "miku_core/version_check.py", "tools/sync_packaging_manifests.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], ("PySide6", "PyQt6", "PyQt5"))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], ("PySide6", "PyQt6", "PyQt5"))

        probe = (
            "import sys\n"
            "import miku_core.app_meta\n"
            "import miku_core.version_check\n"
            "import tools.sync_packaging_manifests\n"
            "assert 'PySide6' not in sys.modules, 'PySide6 leaked!'\n"
            "print('ZERO_QT_OK')\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "ZERO_QT_OK")


class Phase3CVersionCheckEngineTests(unittest.TestCase):
    def test_semver_parsing_and_numeric_comparison(self):
        self.assertEqual(parse_semver("4.1.0"), (4, 1, 0))
        self.assertEqual(parse_semver("v4.2"), (4, 2, 0))
        self.assertEqual(parse_semver("V4.10.3"), (4, 10, 3))
        self.assertEqual(parse_semver("4.2.0-beta.1"), (4, 2, 0))
        self.assertEqual(parse_semver("4"), (4, 0, 0))
        self.assertEqual(parse_semver(""), (0, 0, 0))
        self.assertEqual(parse_semver("not-a-ver"), (0, 0, 0))

        # 严格数值比较，非字典序（"4.10.0" > "4.2.0"）
        self.assertTrue(is_newer_version("4.10.0", "4.2.0"))
        self.assertFalse(is_newer_version("4.2.0", "4.10.0"))
        self.assertTrue(is_newer_version("v4.2", "4.1.0"))
        self.assertFalse(is_newer_version("v4.1", "4.1.0"))
        self.assertFalse(is_newer_version("4.0.9", "4.1.0"))
        self.assertFalse(is_newer_version("invalid", "4.1.0"))

    def test_validate_update_url_enforces_https_and_blocks_ssrf(self):
        valid_urls = (
            "https://api.github.com/repos/demo-org/MikuDesktop/releases/latest",
            "https://releases.example.com/mikudesktop/latest.json",
            "https://cdn.example.org:8443/v4/latest.json",
        )
        for u in valid_urls:
            ok, err = validate_update_url(u)
            self.assertTrue(ok, f"合法 HTTPS URL 被误拒: {u} ({err})")

        rejected_urls = (
            "",
            "http://example.com/latest.json",
            "file:///C:/Windows/win.ini",
            "ftp://example.com/latest.json",
            "javascript:alert(1)",
            "https://localhost/latest.json",
            "https://LOCALHOST./latest.json",
            "https://sub.localhost/latest.json",
            "https://printer.local/latest.json",
            "https://127.0.0.1/latest.json",
            "https://127.1.2.3:8443/latest.json",
            "https://[::1]/latest.json",
            "https://[::ffff:127.0.0.1]/latest.json",
            "https://10.0.0.1/latest.json",
            "https://172.16.0.5/latest.json",
            "https://192.168.1.10/latest.json",
            "https://169.254.169.254/latest/meta-data",
            "https://0.0.0.0/latest.json",
            "https://[fe80::1]/latest.json",
            "https://[fc00::1]/latest.json",
            "https://2130706433/latest.json",
            "https://0x7f.0.0.1/latest.json",
            "https://0177.0.0.1/latest.json",
            "https://intranet/latest.json",
            "https://user:pass@example.com/latest.json",
            "https://example.com/bad\nheader",
        )
        for u in rejected_urls:
            ok, _err = validate_update_url(u)
            self.assertFalse(ok, f"危险或不合法 URL 未被拦截: {u!r}")

    def test_fetch_latest_release_offline_smoke_unconfigured_and_ssrf_make_zero_network_calls(self):
        called = {"count": 0}

        def _forbid_opener(_req, timeout=None):
            called["count"] += 1
            raise AssertionError("严禁发起网络请求")

        r_off = fetch_latest_release(repo="demo/MikuDesktop", offline=True, opener=_forbid_opener)
        self.assertFalse(r_off.ok)
        self.assertEqual(r_off.source, "offline")

        r_smoke = fetch_latest_release(
            feed_url="https://example.com/latest.json", smoke_test=True, opener=_forbid_opener
        )
        self.assertFalse(r_smoke.ok)
        self.assertEqual(r_smoke.source, "offline")

        r_unconf = fetch_latest_release(opener=_forbid_opener)
        self.assertFalse(r_unconf.ok)
        self.assertEqual(r_unconf.source, "unconfigured")

        r_http = fetch_latest_release(feed_url="http://example.com/latest.json", opener=_forbid_opener)
        self.assertFalse(r_http.ok)
        self.assertIn("https://", r_http.error)

        r_loopback = fetch_latest_release(feed_url="https://127.0.0.1/latest.json", opener=_forbid_opener)
        self.assertFalse(r_loopback.ok)

        r_bad_repo = fetch_latest_release(repo=r"C:\local\MikuDesktop", opener=_forbid_opener)
        self.assertFalse(r_bad_repo.ok)

        self.assertEqual(called["count"], 0)

    def test_fetch_feed_priority_github_assets_headers_timeout_and_bounded_read(self):
        seen_reqs: list[tuple[urllib.request.Request, float | None]] = []

        # 1. feed_url 优先于 repo，零遥测最小请求头，过滤非法非 HTTPS 返回链接
        feed_body = json.dumps(
            {
                "version": "v4.2",
                "semver": "4.2.0",
                "release_url": "https://example.com/releases/v4.2",
                "patch_url": "http://insecure.example.com/patch.zip",
                "notes_short": "新增轻量主题与性能优化",
            }
        ).encode("utf-8")

        def _feed_opener(req: urllib.request.Request, timeout: float | None = None):
            seen_reqs.append((req, timeout))
            return _FakeHttpResponse(feed_body)

        res_feed = fetch_latest_release(
            repo="demo-org/MikuDesktop",
            feed_url="https://updates.example.com/latest.json",
            current_version="4.1.0",
            timeout=30.0,
            opener=_feed_opener,
        )
        self.assertTrue(res_feed.ok, res_feed.error)
        self.assertTrue(res_feed.has_update)
        self.assertEqual(res_feed.source, "feed")
        self.assertEqual(res_feed.latest_version, "v4.2")
        self.assertEqual(res_feed.release_url, "https://example.com/releases/v4.2")
        self.assertEqual(res_feed.patch_url, "", "非 HTTPS patch_url 必须被过滤置空")
        self.assertIn("轻量主题", res_feed.notes_short)

        req0, timeout0 = seen_reqs[0]
        self.assertEqual(req0.full_url, "https://updates.example.com/latest.json")
        self.assertLessEqual(float(timeout0 or 0), 5.0)
        hdrs = {k.lower(): v for k, v in req0.header_items()}
        self.assertEqual(hdrs.get("user-agent"), f"MikuDesktop/{APP_SEMVER}")
        self.assertEqual(hdrs.get("accept"), "application/vnd.github+json")
        self.assertEqual(set(hdrs.keys()), {"user-agent", "accept"})

        # 2. GitHub Releases API 自动匹配 MikuDesktop_Patch_to_*.zip 与便携包
        gh_body = json.dumps(
            {
                "tag_name": "v4.10.0",
                "html_url": "https://github.com/demo-org/MikuDesktop/releases/tag/v4.10.0",
                "body": "## 亮点\n- 修复若干体验细节\n- 提升稳定度",
                "assets": [
                    {
                        "name": "MikuDesktop_Patch_to_v4.10.0.zip",
                        "browser_download_url": "https://github.com/demo-org/MikuDesktop/releases/download/v4.10.0/MikuDesktop_Patch_to_v4.10.0.zip",
                    },
                    {
                        "name": "MikuDesktop_Windows_Portable_v4.10.0.zip",
                        "browser_download_url": "https://github.com/demo-org/MikuDesktop/releases/download/v4.10.0/MikuDesktop_Windows_Portable_v4.10.0.zip",
                    },
                ],
            }
        ).encode("utf-8")

        gh_reqs: list[str] = []

        class _MockOpenerObj:
            def open(self, req: urllib.request.Request, timeout: float | None = None):
                gh_reqs.append(req.full_url)
                return _FakeHttpResponse(gh_body)

        res_gh = fetch_latest_release(repo="demo-org/MikuDesktop", current_version="4.2.0", opener=_MockOpenerObj())
        self.assertTrue(res_gh.ok, res_gh.error)
        self.assertTrue(res_gh.has_update)
        self.assertEqual(res_gh.source, "github")
        self.assertEqual(gh_reqs, ["https://api.github.com/repos/demo-org/MikuDesktop/releases/latest"])
        self.assertTrue(res_gh.patch_url.endswith("MikuDesktop_Patch_to_v4.10.0.zip"))
        self.assertTrue(res_gh.portable_url.endswith("MikuDesktop_Windows_Portable_v4.10.0.zip"))

        # 3. 响应体超过 128KB 被 read_bounded 安全拦截
        oversized = b'{"version": "' + (b"9" * (MAX_RESPONSE_BYTES + 1024)) + b'"}'
        res_big = fetch_latest_release(
            feed_url="https://updates.example.com/big.json",
            opener=lambda _req, timeout=None: _FakeHttpResponse(oversized),
        )
        self.assertFalse(res_big.ok)
        self.assertIn("安全上限", res_big.error)

    def test_redirect_handler_allows_same_host_https_and_blocks_cross_host_or_http(self):
        handler = _SameHostHttpsRedirectHandler()
        orig_req = urllib.request.Request("https://updates.example.com/v1/latest.json")
        fp = io.BytesIO(b"")

        # 同域 HTTPS 允许
        next_req = handler.redirect_request(
            orig_req, fp, 302, "Found", {}, "https://updates.example.com/v2/latest.json"
        )
        self.assertIsNotNone(next_req)
        assert next_req is not None
        self.assertEqual(next_req.full_url, "https://updates.example.com/v2/latest.json")

        # 跨站重定向必须拒绝
        with self.assertRaises(urllib.error.HTTPError):
            _SameHostHttpsRedirectHandler().redirect_request(
                orig_req, fp, 302, "Found", {}, "https://evil.example.net/latest.json"
            )

        # HTTP 降级与回环重定向必须拒绝
        for bad_target in ("http://updates.example.com/latest.json", "https://127.0.0.1/latest.json"):
            with self.assertRaises(urllib.error.HTTPError):
                _SameHostHttpsRedirectHandler().redirect_request(orig_req, fp, 302, "Found", {}, bad_target)

    def test_auto_check_weekly_throttle_and_ignored_version(self):
        base_now = 1_800_000_000.0
        # 默认关闭 -> 永不自动检测
        self.assertFalse(should_auto_check_update(dict(DEFAULTS), now_ts=base_now))
        # 开启但未配置源 -> False
        self.assertFalse(should_auto_check_update({"update_check_auto": True}, now_ts=base_now))
        # 开启但源非法 -> False
        self.assertFalse(
            should_auto_check_update(
                {"update_check_auto": True, "update_feed_url": "http://127.0.0.1/latest.json"},
                now_ts=base_now,
            )
        )

        valid_cfg = {
            "update_check_auto": True,
            "update_repo": "demo-org/MikuDesktop",
            "update_check_last_at": 0,
        }
        self.assertTrue(should_auto_check_update(valid_cfg, now_ts=base_now))
        self.assertFalse(should_auto_check_update(valid_cfg, now_ts=base_now, offline=True))
        self.assertFalse(should_auto_check_update(valid_cfg, now_ts=base_now, smoke_test=True))

        # 距离上次检测不足 7 天 -> False；满 7 天 -> True
        valid_cfg["update_check_last_at"] = int(base_now) - (AUTO_CHECK_INTERVAL_SECONDS - 1)
        self.assertFalse(should_auto_check_update(valid_cfg, now_ts=base_now))
        valid_cfg["update_check_last_at"] = int(base_now) - AUTO_CHECK_INTERVAL_SECONDS
        self.assertTrue(should_auto_check_update(valid_cfg, now_ts=base_now))

        # 忽略版本按语义版本等价匹配
        self.assertTrue(is_version_ignored({"update_ignored_version": "v4.2"}, "4.2.0"))
        self.assertTrue(is_version_ignored({"update_ignored_version": "4.2.0"}, "v4.2"))
        self.assertFalse(is_version_ignored({"update_ignored_version": "4.2.0"}, "4.2.1"))
        self.assertFalse(is_version_ignored({"update_ignored_version": ""}, "4.2.0"))


class Phase3CSettingsStoreTests(unittest.TestCase):
    def test_update_check_defaults_normalization_and_cold_import_purity(self):
        self.assertFalse(DEFAULTS["update_check_auto"])
        self.assertEqual(DEFAULTS["update_check_last_at"], 0)
        self.assertEqual(DEFAULTS["update_ignored_version"], "")
        self.assertEqual(DEFAULTS["update_repo"], "")
        self.assertEqual(DEFAULTS["update_feed_url"], "")

        with tempfile.TemporaryDirectory(prefix="miku_v41_store_") as td:
            store = Store(Path(td))
            self.assertFalse(store.settings["update_check_auto"])
            self.assertEqual(store.settings["update_check_last_at"], 0)
            self.assertEqual(store.settings["update_ignored_version"], "")
            self.assertEqual(store.settings["update_repo"], "")
            self.assertEqual(store.settings["update_feed_url"], "")

            # 合法值持久化往返
            store.update(
                {
                    "update_check_auto": True,
                    "update_check_last_at": 1765000000,
                    "update_ignored_version": " v4.2 ",
                    "update_repo": " demo-org/MikuDesktop ",
                    "update_feed_url": " https://example.com/latest.json ",
                },
                save=True,
            )
            reloaded = Store(Path(td))
            self.assertTrue(reloaded.settings["update_check_auto"])
            self.assertEqual(reloaded.settings["update_check_last_at"], 1765000000)
            self.assertEqual(reloaded.settings["update_ignored_version"], "v4.2")
            self.assertEqual(reloaded.settings["update_repo"], "demo-org/MikuDesktop")
            self.assertEqual(reloaded.settings["update_feed_url"], "https://example.com/latest.json")

            # 非法类型安全归一化回退
            reloaded.update(
                {
                    "update_check_auto": "yes",
                    "update_check_last_at": True,
                    "update_ignored_version": 123,
                    "update_repo": None,
                    "update_feed_url": ["bad"],
                }
            )
            self.assertFalse(reloaded.settings["update_check_auto"])
            self.assertEqual(reloaded.settings["update_check_last_at"], 0)
            self.assertEqual(reloaded.settings["update_ignored_version"], "")
            self.assertEqual(reloaded.settings["update_repo"], "")
            self.assertEqual(reloaded.settings["update_feed_url"], "")

            reloaded.update({"update_check_last_at": -999})
            self.assertEqual(reloaded.settings["update_check_last_at"], 0)

        # 严守 settings_store.py 顶层零重型导入红线
        tree = ast.parse((ROOT / "settings_store.py").read_text(encoding="utf-8"))
        top_mods: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        for heavy in ("ctypes", "json", "urllib", "re", "skin_manifest", "PySide6", "miku_core"):
            self.assertNotIn(heavy, top_mods, f"settings_store.py 顶层违规导入: {heavy}")


@unittest.skipUnless(HAS_QT, "Requires PySide6")
class Phase3CPatchUpdaterDialogUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _pump_until(self, predicate, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.app.processEvents()
        self.assertTrue(predicate(), "等待异步 UI 回调超时")

    def _assert_compact_layout_440px(self, dialog: QWidget, max_width: int = 440) -> None:
        min_hint = dialog.minimumSizeHint()
        self.assertLessEqual(min_hint.width(), max_width, f"minimumSizeHint 宽度超出 {max_width}px: {min_hint.width()}")
        target_h = dialog.heightForWidth(max_width) if dialog.hasHeightForWidth() else dialog.sizeHint().height()
        dialog.resize(max_width, max(target_h, dialog.sizeHint().height()))
        dialog.show()
        self.app.processEvents()
        self.assertLessEqual(dialog.minimumWidth(), max_width)
        self.assertLessEqual(dialog.width(), max_width)
        for child in dialog.findChildren(QWidget):
            if not child.isVisible():
                continue
            br = child.mapTo(dialog, child.rect().bottomRight())
            self.assertLessEqual(
                br.x(),
                dialog.width(),
                f"控件 {child.objectName() or type(child).__name__} 水平溢出 ({br.x()} > {dialog.width()})",
            )
            self.assertLessEqual(
                br.y(),
                dialog.height(),
                f"控件 {child.objectName() or type(child).__name__} 垂直溢出 ({br.y()} > {dialog.height()})",
            )
            if isinstance(child, (QPushButton, QCheckBox)):
                self.assertFalse(child.text().rstrip().endswith("…"), f"控件含尾部省略号: {child.text()!r}")
                self.assertLessEqual(
                    child.sizeHint().width(),
                    child.width() + 2,
                    f"控件文案可能水平裁切: {child.text()!r} (sizeHint={child.sizeHint().width()} > {child.width()})",
                )

    def test_patch_updater_dialog_async_check_toggle_ignore_and_440px_zero_overflow(self):
        src = (ROOT / "miku_ui" / "maintenance_dialogs.py").read_text(encoding="utf-8")
        self.assertNotIn("…", src)
        self.assertIsNone(re.search(r"font-size\s*:\s*\d+(?:\.\d+)?pt\b", src, re.IGNORECASE))

        with tempfile.TemporaryDirectory(prefix="miku_v41_dlg_") as td:
            root = Path(td)
            app_dir = root / "app"
            data_dir = root / "data"
            app_dir.mkdir()
            data_dir.mkdir()

            # 1. 向后兼容旧签名 + 默认不勾选每周静默检测
            dlg_compat = PatchUpdaterDialog(app_dir, data_dir, parent=None, on_ready_to_quit=None)
            self.addCleanup(dlg_compat.close)
            self.assertFalse(dlg_compat.auto_check_checkbox.isChecked())
            self._assert_compact_layout_440px(dlg_compat, 440)

            # 2. 注入 settings / on_settings_changed / 后台线程校验 / 发现新版本 / 忽略 / 前往发布页
            settings_bag = {
                "update_check_auto": False,
                "update_repo": "demo-org/MikuDesktop",
                "update_feed_url": "",
                "update_ignored_version": "",
            }
            changed_events: list[dict] = []
            opened_urls: list[str] = []
            worker_threads: list[int] = []
            main_tid = threading.get_ident()

            def _fake_fetcher(**kwargs):
                worker_threads.append(threading.get_ident())
                return VersionCheckResult(
                    ok=True,
                    has_update=True,
                    current_version=APP_SEMVER,
                    latest_version="v4.2",
                    release_url="https://github.com/demo-org/MikuDesktop/releases/tag/v4.2",
                    notes_short="新增多项体验打磨",
                    checked_at=1765001234.0,
                    source="github",
                )

            dlg = PatchUpdaterDialog(
                app_dir,
                data_dir,
                is_frozen=True,
                settings=settings_bag,
                on_settings_changed=lambda upd: changed_events.append(upd),
                version_fetcher=_fake_fetcher,
                url_opener=lambda u: (opened_urls.append(u) or True),
            )
            self.addCleanup(dlg.close)
            self._assert_compact_layout_440px(dlg, 440)

            # 切换每周静默检查复选框 -> 触发写回回调
            dlg.auto_check_checkbox.setChecked(True)
            self.assertTrue(settings_bag["update_check_auto"])
            self.assertIn({"update_check_auto": True}, changed_events)

            # 点击检查新版本 -> 严格在后台子线程执行，通过信号切回主线程刷新 UI
            dlg.check_update_button.click()
            self._pump_until(lambda: dlg.last_version_check is not None and dlg.check_update_button.isEnabled())
            self.assertEqual(len(worker_threads), 1)
            self.assertNotEqual(worker_threads[0], main_tid, "版本检测必须在后台线程运行，不得阻塞主线程")
            self.assertIn("发现新版本 v4.2", dlg.update_result_label.text())
            self.assertTrue(dlg.update_actions_bar.isVisible())
            self.assertTrue(dlg.open_release_button.isVisible())
            self.assertTrue(dlg.ignore_version_button.isVisible())
            self._assert_compact_layout_440px(dlg, 440)

            # 点击前往发布页 & 忽略此版本
            dlg.open_release_button.click()
            self.assertEqual(opened_urls, ["https://github.com/demo-org/MikuDesktop/releases/tag/v4.2"])

            dlg.ignore_version_button.click()
            self.assertEqual(settings_bag["update_ignored_version"], "v4.2")
            self.assertIn({"update_ignored_version": "v4.2"}, changed_events)
            self.assertFalse(dlg.ignore_version_button.isVisible())

            # 3. 已是最新版场景
            dlg_latest = PatchUpdaterDialog(
                app_dir,
                data_dir,
                is_frozen=True,
                settings={"update_check_auto": False},
                version_fetcher=lambda **_kw: VersionCheckResult(
                    ok=True,
                    has_update=False,
                    current_version=APP_SEMVER,
                    latest_version=APP_VERSION,
                    checked_at=1765001235.0,
                    source="github",
                ),
            )
            self.addCleanup(dlg_latest.close)
            dlg_latest.start_version_check()
            self._pump_until(lambda: dlg_latest.last_version_check is not None)
            self.assertEqual(dlg_latest.update_result_label.text(), f"当前已是最新版 {APP_VERSION}")
            self.assertFalse(dlg_latest.update_actions_bar.isVisible())


class Phase3CPackagingSyncTests(unittest.TestCase):
    def _copy_templates_and_make_sums(self, root: Path, *, sha_hex: str) -> tuple[Path, Path]:
        tpl_dir = root / "packaging"
        shutil.copytree(ROOT / "packaging", tpl_dir)
        sums_path = root / "SHA256SUMS.txt"
        sums_path.write_text(
            f"{sha_hex}  MikuDesktop_Windows_Portable_{APP_VERSION}.zip\n"
            f"{'b' * 64}  MikuDesktop/MikuDesktop.exe\n",
            encoding="utf-8",
        )
        return tpl_dir, sums_path

    def test_sync_default_outputs_release_packaging_without_polluting_templates(self):
        sample_sha = "a1b2c3d4e5f60718293a4b5c6d7e8f90" * 2
        with tempfile.TemporaryDirectory(prefix="miku_v41_sync_default_") as td:
            tmp = Path(td)
            tpl_dir, sums_path = self._copy_templates_and_make_sums(tmp, sha_hex=sample_sha)
            before_scoop = (tpl_dir / "scoop" / "mikudesktop.json").read_text(encoding="utf-8")
            before_winget = (tpl_dir / "winget" / "MikuDesktop.installer.yaml").read_text(encoding="utf-8")
            out_dir = tmp / "release" / "packaging"

            report = spm.sync_packaging_manifests(
                sha256sums_path=sums_path,
                templates_dir=tpl_dir,
                out_dir=out_dir,
                repo="miku-community/MikuDesktop",
                in_place=False,
            )
            self.assertTrue(report["ok"])
            self.assertFalse(report["in_place"])
            self.assertEqual(report["sha256_lower"], sample_sha.lower())
            self.assertEqual(report["sha256_upper"], sample_sha.upper())

            # 原始仓库模板 100% 未被污染
            self.assertEqual((tpl_dir / "scoop" / "mikudesktop.json").read_text(encoding="utf-8"), before_scoop)
            self.assertEqual((tpl_dir / "winget" / "MikuDesktop.installer.yaml").read_text(encoding="utf-8"), before_winget)

            # 发布态成品：Scoop 小写 64 位 SHA-256、Winget 大写 64 位 InstallerSha256
            scoop_out = json.loads((out_dir / "scoop" / "mikudesktop.json").read_text(encoding="utf-8"))
            self.assertEqual(scoop_out["version"], APP_SEMVER)
            self.assertEqual(scoop_out["homepage"], "https://github.com/miku-community/MikuDesktop")
            self.assertEqual(
                scoop_out["architecture"]["64bit"]["url"],
                f"https://github.com/miku-community/MikuDesktop/releases/download/{APP_VERSION}/MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
            )
            self.assertEqual(scoop_out["architecture"]["64bit"]["hash"], sample_sha.lower())

            wg_ver = (out_dir / "winget" / "MikuDesktop.yaml").read_text(encoding="utf-8")
            wg_inst = (out_dir / "winget" / "MikuDesktop.installer.yaml").read_text(encoding="utf-8")
            wg_loc = (out_dir / "winget" / "MikuDesktop.locale.zh-CN.yaml").read_text(encoding="utf-8")
            self.assertIn(f"PackageVersion: {APP_SEMVER}", wg_ver)
            self.assertIn(f"InstallerSha256: {sample_sha.upper()}", wg_inst)
            self.assertIn(
                f"InstallerUrl: https://github.com/miku-community/MikuDesktop/releases/download/{APP_VERSION}/MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
                wg_inst,
            )
            self.assertIn("PublisherUrl: https://github.com/miku-community/MikuDesktop", wg_loc)
            self.assertIn("PackageUrl: https://github.com/miku-community/MikuDesktop", wg_loc)

    def test_sync_in_place_repo_validation_privacy_block_and_cli(self):
        sample_sha = "0123456789abcdef" * 4
        with tempfile.TemporaryDirectory(prefix="miku_v41_sync_inplace_") as td:
            tmp = Path(td)
            tpl_dir, sums_path = self._copy_templates_and_make_sums(tmp, sha_hex=sample_sha)

            # 1. --in-place 缺 --repo 必须报错
            with self.assertRaises(ValueError):
                spm.sync_packaging_manifests(sha256sums_path=sums_path, templates_dir=tpl_dir, in_place=True)

            # 2. 非法 repo（含本地路径、越界段、URL）必须拒绝
            for bad_repo in (r"C:\MikuDesktop", "F:/Miku_bot", "../evil/repo", "https://github.com/a/b", "onlyowner"):
                with self.assertRaises(ValueError, msg=f"非法 repo 未拦截: {bad_repo}"):
                    spm.validate_repo_slug(bad_repo)

            # 3. 合法 --in-place --repo 原地更新
            res_ip = spm.sync_packaging_manifests(
                sha256sums_path=sums_path,
                templates_dir=tpl_dir,
                repo="my-org/MikuDesktop",
                in_place=True,
            )
            self.assertTrue(res_ip["in_place"])
            scoop_ip = json.loads((tpl_dir / "scoop" / "mikudesktop.json").read_text(encoding="utf-8"))
            self.assertEqual(scoop_ip["architecture"]["64bit"]["hash"], sample_sha.lower())
            self.assertIn("my-org/MikuDesktop", scoop_ip["homepage"])

            # 4. 隐私泄露在写出前被阻断，输出目录零写入
            dirty_tpl = tmp / "dirty_packaging"
            shutil.copytree(ROOT / "packaging", dirty_tpl)
            dirty_loc = dirty_tpl / "winget" / "MikuDesktop.locale.zh-CN.yaml"
            dirty_loc.write_text(
                dirty_loc.read_text(encoding="utf-8") + "\n# leak sk-proj-AbCdEf0123456789_-AbCdEf012345\n",
                encoding="utf-8",
            )
            blocked_out = tmp / "blocked_out"
            with self.assertRaises(RuntimeError):
                spm.sync_packaging_manifests(
                    sha256sums_path=sums_path,
                    templates_dir=dirty_tpl,
                    out_dir=blocked_out,
                    repo="my-org/MikuDesktop",
                    in_place=False,
                )
            self.assertFalse(blocked_out.exists(), "隐私审计拦截后不得写出任何清单文件")

            # 5. CLI 端到端测试
            cli_out = tmp / "cli_out"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "tools" / "sync_packaging_manifests.py"),
                    "--sha256sums",
                    str(sums_path),
                    "--templates-dir",
                    str(ROOT / "packaging"),
                    "--out-dir",
                    str(cli_out),
                    "--repo",
                    "demo-org/MikuDesktop",
                    "--json",
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cli_payload = json.loads(proc.stdout)
            self.assertTrue(cli_payload["ok"])
            self.assertEqual(len(cli_payload["files"]), 5)
            self.assertTrue(cli_payload["latest_json"].endswith("latest.json"))

    def test_build_release_cli_sync_manifests_hook(self):
        with tempfile.TemporaryDirectory(prefix="miku_v41_build_hook_") as td:
            tmp = Path(td)
            fake_release = tmp / "release"
            fake_dist = fake_release / "MikuDesktop"
            fake_dist.mkdir(parents=True)
            fake_exe = fake_dist / "MikuDesktop.exe"
            fake_exe.write_bytes(b"MZ-V41")
            fake_zip = fake_release / f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip"
            fake_zip.write_bytes(b"PK-V41-PORTABLE")
            fake_sums = fake_release / "SHA256SUMS.txt"

            with (
                patch.object(build_release, "RELEASE_ROOT", fake_release),
                patch.object(build_release, "DIST_APP_DIR", fake_dist),
                patch.object(build_release, "OUT_ZIP", fake_zip),
                patch.object(build_release, "SHA256SUMS_PATH", fake_sums),
                patch.object(build_release, "ensure_pyinstaller_venv", return_value=Path(sys.executable)),
                patch.object(build_release, "run_pyinstaller"),
                patch.object(build_release, "copy_runtime_assets"),
                patch.object(build_release, "write_portable_helpers_and_manual"),
                patch.object(build_release, "run_privacy_audit"),
                patch.object(build_release, "run_exe_smoke_test"),
                patch.object(build_release, "create_release_zip", return_value=fake_zip),
                patch.object(build_release, "generate_file_manifest"),
            ):
                build_release.main(
                    ["--skip-optimize", "--sync-manifests", "--release-repo", "miku-community/MikuDesktop"]
                )

            synced_scoop = fake_release / "packaging" / "scoop" / "mikudesktop.json"
            synced_winget = fake_release / "packaging" / "winget" / "MikuDesktop.installer.yaml"
            self.assertTrue(synced_scoop.is_file())
            self.assertTrue(synced_winget.is_file())
            expected_sha = build_release._sha256_file(fake_zip)
            self.assertEqual(
                json.loads(synced_scoop.read_text(encoding="utf-8"))["architecture"]["64bit"]["hash"],
                expected_sha.lower(),
            )
            self.assertIn(f"InstallerSha256: {expected_sha.upper()}", synced_winget.read_text(encoding="utf-8"))


class Phase3CRepoManifestsAndDocsTests(unittest.TestCase):
    def test_repo_packaging_templates_and_docs_synced_to_v41_with_zero_forbidden_copy_or_privacy_leaks(self):
        patterns = [re.compile(p, re.IGNORECASE) for p in build_release.build_privacy_patterns()]
        forbidden_words = ("雪未来", "公式服", "霞鹜文楷 Lite Light")

        # 1. Scoop 模板
        scoop_text = (ROOT / "packaging" / "scoop" / "mikudesktop.json").read_text(encoding="utf-8")
        scoop = json.loads(scoop_text)
        self.assertEqual(scoop["version"], APP_SEMVER)
        self.assertEqual(scoop["persist"], "data")
        self.assertEqual(scoop["homepage"], "https://github.com/HanserZaychik/MikuDesktop")
        self.assertEqual(
            scoop["architecture"]["64bit"]["url"],
            f"https://github.com/HanserZaychik/MikuDesktop/releases/download/{APP_VERSION}/MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
        )
        self.assertEqual(scoop["architecture"]["64bit"]["hash"], "REPLACE_WITH_SHA256_FROM_SHA256SUMS_TXT")

        # 2. Winget 模板三件套
        winget_dir = ROOT / "packaging" / "winget"
        winget_texts: dict[str, str] = {}
        for fname, reqs in (
            ("MikuDesktop.yaml", (f"PackageVersion: {APP_SEMVER}", "ManifestType: version", "ManifestVersion: 1.6.0")),
            (
                "MikuDesktop.installer.yaml",
                (
                    f"PackageVersion: {APP_SEMVER}",
                    f"https://github.com/HanserZaychik/MikuDesktop/releases/download/{APP_VERSION}/MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
                    "InstallerSha256: 0000000000000000000000000000000000000000000000000000000000000000",
                ),
            ),
            (
                "MikuDesktop.locale.zh-CN.yaml",
                (
                    f"PackageVersion: {APP_SEMVER}",
                    "PublisherUrl: https://github.com/HanserZaychik/MikuDesktop",
                    "PackageUrl: https://github.com/HanserZaychik/MikuDesktop",
                    "霞鹜文楷 Lite Regular",
                    "72 句",
                    APP_VERSION,
                ),
            ),
        ):
            txt = (winget_dir / fname).read_text(encoding="utf-8")
            winget_texts[fname] = txt
            for tok in reqs:
                self.assertIn(tok, txt, f"{fname} 缺少 {tok}")

        # 3. README.md、安装与使用说明书.md 及离线 HTML 说明书
        readme_md = (ROOT / "README.md").read_text(encoding="utf-8")
        manual_md = (ROOT / "docs" / "安装与使用说明书.md").read_text(encoding="utf-8")
        html_out = build_release.markdown_to_pretty_html(manual_md)

        for must_have in (
            APP_VERSION,
            f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
            f"MikuDesktop_Core_{APP_VERSION}.zip",
            "明制冬装全场景零穿帮",
            "睡衣夜读书桌",
            "窝枕小憩",
            "左侧暖台灯",
            "<1s",
            "ruff",
            "basedpyright",
            "12 句",
            "双引擎记忆联想",
            "轻量无感版本检测",
            "LXGW Neo XiHei",
            "Inter-TabularNums",
            "霞鹜文楷 Lite Regular",
            "玄冬楷书",
            "72 句",
        ):
            self.assertIn(must_have, readme_md, f"README.md 缺少 v4.1 核心文案: {must_have}")

        manual_forbidden_jargon = (
            "release-card",
            "ruff",
            "basedpyright",
            "ctypes",
            "明制冬装全场景零穿帮",
            "冻结版 <1s",
            "冻结版 &lt;1s",
            "四层开源语义排版",
            "零债清仓",
            "双引擎记忆联想",
            "GetWindowTextW",
        )
        for doc_name, txt in (("docs/安装与使用说明书.md", manual_md), ("HTML说明书", html_out)):
            for must_have in (
                APP_VERSION,
                f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
            ):
                self.assertIn(must_have, txt, f"{doc_name} 缺少版本或便携包标识: {must_have}")
            for jargon in manual_forbidden_jargon:
                self.assertNotIn(jargon, txt, f"{doc_name} 不应包含研发黑话或汇报卡片字样: {jargon}")

        for label, txt in (
            ("packaging/scoop/mikudesktop.json", scoop_text),
            *((f"packaging/winget/{k}", v) for k, v in winget_texts.items()),
            ("README.md", readme_md),
            ("docs/安装与使用说明书.md", manual_md),
            ("HTML说明书", html_out),
        ):
            for word in forbidden_words:
                self.assertNotIn(word, txt, f"{label} 包含禁用字样: {word}")
            for rx in patterns:
                self.assertIsNone(rx.search(txt), f"{label} 命中隐私规则: {rx.pattern}")


class PublicSafeBuildModeTests(unittest.TestCase):
    def test_is_public_safe_excluded_asset_exact_boundaries(self):
        excluded_cases = (
            "voice_pack",
            "voice_pack/manifest.json",
            "voice_pack/greeting_morning_01.mp3",
            "assets/voice_pack/manifest.json",
            "assets\\voice_pack\\line.mp3",
            "spring-hum.wav",
            "assets/spring-hum.wav",
            "SPRING-HUM.WAV",
            "skins/pajama",
            "skins/pajama/base/idle_open.webp",
            "skins/pajama/rig/rig.json",
            "skins/pajama/reader_pajama.webp",
            "skins/pajama/sleep_nap.webp",
            "skins/pajama/actions/dj/clip_v2.zip",
            "assets/skins/pajama/actions/dj/clip.zip",
        )
        for rel in excluded_cases:
            with self.subTest(excluded=rel):
                self.assertTrue(build_release.is_public_safe_excluded_asset(rel), f"漏判公开版排除资产: {rel}")

        kept_cases = (
            "",
            "assets/",
            "skin_manifest.json",
            "fonts/OFL.txt",
            "fonts/LXGWNeoXiHei.ttf",
            "ambient/rain.wav",
            "skins/winter_hanfu/base/idle.webp",
            "skins/pajama_extra/demo.webp",
            "voice_pack_custom/a.mp3",
            "head_closed_sleep.webp",
        )
        for rel in kept_cases:
            with self.subTest(kept=rel):
                self.assertFalse(build_release.is_public_safe_excluded_asset(rel), f"误判公开版保留资产: {rel}")

    def test_copy_assets_filtered_public_safe_preserves_sources_and_prunes_target(self):
        with tempfile.TemporaryDirectory(prefix="miku_pub_assets_") as td:
            tmp = Path(td)
            src = tmp / "src_assets"
            dst_pub = tmp / "dst_pub"
            dst_full = tmp / "dst_full"

            sample_files = {
                "voice_pack/manifest.json": b'{"items": []}',
                "voice_pack/hello.mp3": b"ID3-MP3-DATA",
                "spring-hum.wav": b"RIFF-WAVE-DATA",
                "skins/pajama/base/idle_open.webp": b"WEBP-PAJAMA",
                "skins/pajama/actions/dj/clip_v2.zip": b"PK-PAJAMA-CLIP",
                "skins/winter_hanfu/base/idle.webp": b"WEBP-WINTER",
                "fonts/OFL.txt": b"SIL OFL 1.1",
                "skin_manifest.json": b'{"version": "2.1"}',
                "ambient/rain.wav": b"RIFF-RAIN",
            }
            for rel, data in sample_files.items():
                fp = src / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(data)

            skipped_n, skipped_bytes = build_release._copy_assets_filtered(src, dst_pub, public_safe=True)
            self.assertEqual(skipped_n, 5)
            self.assertGreater(skipped_bytes, 0)

            # 源仓文件 100% 完好未删
            for rel in sample_files:
                self.assertTrue((src / rel).is_file(), f"源文件不应被删除: {rel}")

            # 公开版目标目录不含 voice_pack、spring-hum.wav、skins/pajama
            self.assertFalse((dst_pub / "voice_pack").exists())
            self.assertFalse((dst_pub / "spring-hum.wav").exists())
            self.assertFalse((dst_pub / "skins" / "pajama").exists())
            # 公开版保留核心资产
            self.assertTrue((dst_pub / "skins" / "winter_hanfu" / "base" / "idle.webp").is_file())
            self.assertTrue((dst_pub / "fonts" / "OFL.txt").is_file())
            self.assertTrue((dst_pub / "skin_manifest.json").is_file())
            self.assertTrue((dst_pub / "ambient" / "rain.wav").is_file())

            # 默认普通模式完全不变
            build_release._copy_assets_filtered(src, dst_full, public_safe=False)
            self.assertTrue((dst_full / "voice_pack" / "manifest.json").is_file())
            self.assertTrue((dst_full / "spring-hum.wav").is_file())
            self.assertTrue((dst_full / "skins" / "pajama" / "actions" / "dj" / "clip_v2.zip").is_file())

    def test_verify_voice_pack_and_public_safe_manual_and_addon_guard(self):
        with tempfile.TemporaryDirectory(prefix="miku_pub_helpers_") as td:
            tmp = Path(td)
            fake_root = tmp / "repo"
            dist = tmp / "dist"
            (fake_root / "docs").mkdir(parents=True)
            shutil.copy2(ROOT / "docs" / "安装与使用说明书.md", fake_root / "docs" / "安装与使用说明书.md")
            (fake_root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
            (fake_root / "THIRD_PARTY_LICENSES.txt").write_text("SIL OFL 1.1\n", encoding="utf-8")

            # 1. _verify_voice_pack_in_dist 在 public_safe=True 时反向断言 voice_pack 不存在
            dist.mkdir(parents=True)
            self.assertFalse(build_release._verify_voice_pack_in_dist(dist, src_root=fake_root, public_safe=True))
            (dist / "assets" / "voice_pack").mkdir(parents=True)
            with self.assertRaises(AssertionError):
                build_release._verify_voice_pack_in_dist(dist, src_root=fake_root, public_safe=True)
            shutil.rmtree(dist / "assets" / "voice_pack")

            # 2. write_portable_helpers_and_manual(public_safe=True) 复制合规文件并精准适配说明书
            build_release._release_packaging.write_portable_helpers_and_manual(
                dist,
                fake_root,
                version=APP_VERSION,
                public_safe=True,
            )
            self.assertTrue((dist / "LICENSE").is_file())
            self.assertTrue((dist / "THIRD_PARTY_LICENSES.txt").is_file())
            self.assertTrue((dist / "docs" / "THIRD_PARTY_LICENSES.txt").is_file())

            pub_md = (dist / "docs" / "安装与使用说明书.md").read_text(encoding="utf-8")
            pub_html = (dist / "安装与使用说明书.html").read_text(encoding="utf-8")
            for text in (pub_md, pub_html):
                self.assertIn("内置 150 张初音表情包，语音支持自由接入本机或在线 TTS 接口", text)
                self.assertIn("公开版不含离线语音包，不配置语音也能正常使用全部文字陪伴、表情包与桌宠互动；如需开口朗读或翻唱，可按需接入：", text)
                self.assertNotIn("72 句", text)
                self.assertNotIn("居家睡衣", text)
                self.assertNotIn("软件自带离线初音语音，完全不需要配置下面这些也能正常使用。", text)

            # 3. create_addon_zips 空睡衣扩展包自动跳过不写出
            fest_file = dist / "assets" / "festival-costumes" / "painted-idle" / "christmas-rest.webp"
            fest_file.parent.mkdir(parents=True, exist_ok=True)
            fest_file.write_bytes(b"RIFF-FEST")
            out_dir = tmp / "out"
            addons = build_release.create_addon_zips(dist, out_dir, version=APP_VERSION)
            self.assertNotIn("pajama_clips", addons)
            self.assertIn("festival_idle", addons)
            self.assertFalse((out_dir / f"MikuDesktop_Addon_PajamaClips_{APP_VERSION}.zip").exists())
            self.assertTrue(addons["festival_idle"].is_file())

    def test_run_exe_smoke_test_public_safe_assertions(self):
        with tempfile.TemporaryDirectory(prefix="miku_pub_smoke_") as td:
            dist = Path(td) / "MikuDesktop"
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "MikuDesktop.exe").write_bytes(b"MZ")
            for rel in (
                "_internal/PySide6/plugins/imageformats/qgif.dll",
                "_internal/PySide6/plugins/imageformats/qwebp.dll",
                "assets/skin_manifest.json",
                "assets/skins/winter_hanfu/base/idle.webp",
                "LICENSE",
                "THIRD_PARTY_LICENSES.txt",
                *build_release.BUILTIN_FONT_FILES,
            ):
                fp = dist / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(b"OK-DATA")
            sticker_dir = dist / "表情包"
            sticker_dir.mkdir(parents=True, exist_ok=True)
            (sticker_dir / "规则.json").write_text('{"files": {}}', encoding="utf-8")
            for idx in range(150):
                (sticker_dir / f"s_{idx:03d}.webp").write_bytes(b"RIFF0000WEBP")

            fake_ok = subprocess.CompletedProcess(["MikuDesktop.exe"], 0, stdout="", stderr="")
            with patch.object(build_release.subprocess, "run", return_value=fake_ok) as mock_run:
                build_release.run_exe_smoke_test(optimized=False, edition="full", dist_app_dir=dist, public_safe=True)
                self.assertEqual(mock_run.call_count, 1)
                cmd = mock_run.call_args[0][0]
                self.assertIn("--smoke-test", cmd)
                self.assertIn("--offline", cmd)

            # public_safe + core 模式不要求睡衣 base/rig
            with patch.object(build_release.subprocess, "run", return_value=fake_ok) as mock_run:
                build_release.run_exe_smoke_test(optimized=False, edition="core", dist_app_dir=dist, public_safe=True)
                self.assertEqual(mock_run.call_count, 1)

            # 残留 spring-hum.wav 时必须拦截
            (dist / "assets" / "spring-hum.wav").write_bytes(b"WAV")
            with patch.object(build_release.subprocess, "run", return_value=fake_ok):
                with self.assertRaises(AssertionError):
                    build_release.run_exe_smoke_test(optimized=False, edition="full", dist_app_dir=dist, public_safe=True)
            (dist / "assets" / "spring-hum.wav").unlink()

            # 残留 skins/pajama 时必须拦截
            pajama_file = dist / "assets" / "skins" / "pajama" / "base" / "idle_open.webp"
            pajama_file.parent.mkdir(parents=True, exist_ok=True)
            pajama_file.write_bytes(b"WEBP")
            with patch.object(build_release.subprocess, "run", return_value=fake_ok):
                with self.assertRaises(AssertionError):
                    build_release.run_exe_smoke_test(optimized=False, edition="full", dist_app_dir=dist, public_safe=True)
            shutil.rmtree(dist / "assets" / "skins" / "pajama")

            # 表情包不足 150 张时必须拦截
            (sticker_dir / "s_000.webp").unlink()
            with patch.object(build_release.subprocess, "run", return_value=fake_ok):
                with self.assertRaises(AssertionError):
                    build_release.run_exe_smoke_test(optimized=False, edition="full", dist_app_dir=dist, public_safe=True)
            (sticker_dir / "s_000.webp").write_bytes(b"RIFF0000WEBP")

            # 缺少 LICENSE 时必须拦截
            (dist / "LICENSE").unlink()
            with patch.object(build_release.subprocess, "run", return_value=fake_ok):
                with self.assertRaises(AssertionError):
                    build_release.run_exe_smoke_test(optimized=False, edition="full", dist_app_dir=dist, public_safe=True)

    def test_build_release_cli_public_safe_isolated_output_and_all_edition_skips_empty_pajama(self):
        with tempfile.TemporaryDirectory(prefix="miku_pub_cli_") as td:
            tmp = Path(td)
            fake_release = tmp / "release"
            fake_release.mkdir(parents=True)
            # 模拟既有自用包与历史包，--public-safe 绝不得覆盖或删除
            legacy_zip = fake_release / f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip"
            legacy_zip.write_bytes(b"PRIVATE-PERSONAL-BUILD")
            legacy_dist = fake_release / "MikuDesktop"
            legacy_dist.mkdir(parents=True)
            (legacy_dist / "personal_marker.txt").write_text("keep-me", encoding="utf-8")

            def _fake_pyi(_py, *, release_root=None, dist_app_dir=None):
                assert release_root == fake_release / "github_public"
                assert dist_app_dir == fake_release / "github_public" / "MikuDesktop"
                dist_app_dir.mkdir(parents=True, exist_ok=True)
                (dist_app_dir / "MikuDesktop.exe").write_bytes(b"MZ-PUBLIC")

            def _fake_copy(dist_app_dir=None, *, public_safe=False):
                assert public_safe is True
                assert dist_app_dir == fake_release / "github_public" / "MikuDesktop"
                fest = dist_app_dir / "assets" / "festival-costumes" / "painted-idle" / "demo.webp"
                fest.parent.mkdir(parents=True, exist_ok=True)
                fest.write_bytes(b"RIFF-FEST")
                (dist_app_dir / "LICENSE").write_text("MIT", encoding="utf-8")

            with (
                patch.object(build_release, "RELEASE_ROOT", fake_release),
                patch.object(build_release, "DIST_APP_DIR", legacy_dist),
                patch.object(build_release, "OUT_ZIP", legacy_zip),
                patch.object(build_release, "SHA256SUMS_PATH", fake_release / "SHA256SUMS.txt"),
                patch.object(build_release, "ensure_pyinstaller_venv", return_value=Path(sys.executable)),
                patch.object(build_release, "run_pyinstaller", side_effect=_fake_pyi),
                patch.object(build_release, "copy_runtime_assets", side_effect=_fake_copy),
                patch.object(build_release, "write_portable_helpers_and_manual"),
                patch.object(build_release, "run_privacy_audit"),
                patch.object(build_release, "run_exe_smoke_test"),
            ):
                build_release.main(["--public-safe", "--skip-optimize", "--edition", "all"])

            # 既有自用包与目录完好无损
            self.assertEqual(legacy_zip.read_bytes(), b"PRIVATE-PERSONAL-BUILD")
            self.assertTrue((legacy_dist / "personal_marker.txt").is_file())
            self.assertFalse((fake_release / "SHA256SUMS.txt").exists())

            # 全部公开版产物严格隔离于 release/github_public/
            pub_root = fake_release / "github_public"
            pub_zip = pub_root / f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip"
            pub_core = pub_root / f"MikuDesktop_Core_{APP_VERSION}.zip"
            pub_fest = pub_root / f"MikuDesktop_Addon_FestivalIdle_{APP_VERSION}.zip"
            pub_pajama = pub_root / f"MikuDesktop_Addon_PajamaClips_{APP_VERSION}.zip"
            pub_sums = pub_root / "SHA256SUMS.txt"
            pub_latest = pub_root / "latest.json"
            pub_scoop = pub_root / "packaging" / "scoop" / "mikudesktop.json"

            self.assertTrue(pub_zip.is_file())
            self.assertTrue(pub_core.is_file())
            self.assertTrue(pub_fest.is_file())
            self.assertFalse(pub_pajama.exists(), "公开版不应写出空的 Addon_PajamaClips 压缩包")
            self.assertTrue(pub_sums.is_file())
            self.assertTrue(pub_latest.is_file())
            self.assertTrue(pub_scoop.is_file())

            sums_txt = pub_sums.read_text(encoding="utf-8")
            self.assertIn(pub_zip.name, sums_txt)
            self.assertIn(pub_core.name, sums_txt)
            self.assertIn(pub_fest.name, sums_txt)
            self.assertNotIn("Addon_PajamaClips", sums_txt)

            latest_data = json.loads(pub_latest.read_text(encoding="utf-8"))
            self.assertEqual(
                latest_data["portable_url"],
                f"https://github.com/HanserZaychik/MikuDesktop/releases/download/{APP_VERSION}/{pub_zip.name}",
            )
            self.assertEqual(latest_data["portable_sha256"], build_release._sha256_file(pub_zip))


if __name__ == "__main__":
    unittest.main()

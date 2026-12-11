# -*- coding: utf-8 -*-
"""v4.2 Phase 3-A 无感更新安全闭环与受控补丁下载专项测试（D5=A，全离线 Mock）。"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_core.in_app_updater import (
    TRUSTED_APPLY_PATCH_PS1,
    inspect_patch_zip,
    stage_and_launch_patch,
)
from miku_core.version_check import (
    PatchDownloadResult,
    VersionCheckResult,
    _AllowedPatchRedirectHandler,
    download_verified_patch,
    fetch_latest_release,
)

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton
    from miku_ui.maintenance_dialogs import PatchUpdaterDialog


class _FakeStreamResponse:
    def __init__(self, data: bytes, *, headers: dict[str, str] | None = None):
        self._buf = io.BytesIO(data)
        self.headers = headers or {"Content-Length": str(len(data))}
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self.closed = True


class V42Phase3UpdateSecurityTests(unittest.TestCase):
    def test_multi_baseline_patches_feed_selects_matching_current_version(self):
        sha_41 = "a" * 64
        sha_40 = "b" * 64
        feed_payload = {
            "version": "v4.3",
            "semver": "4.3.0",
            "release_url": "https://example.com/releases/v4.3",
            "download_url": "https://example.com/MikuDesktop_Windows_Portable_v4.3.zip",
            "patch_url": "https://example.com/default_patch.zip",
            "patch_sha256": sha_40,
            "min_version": "4.0.0",
            "patches": {
                "v4.0": {"url": "https://example.com/patch_40_to_43.zip", "sha256": sha_40, "size": 12345},
                "v4.1": {"url": "https://example.com/patch_41_to_43.zip", "sha256": sha_41, "size": 6789},
            },
        }
        raw = json.dumps(feed_payload).encode("utf-8")
        res = fetch_latest_release(
            feed_url="https://example.com/latest.json",
            current_version="4.1.0",
            opener=lambda _req, timeout=5.0: _FakeStreamResponse(raw),
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.has_update)
        self.assertEqual(res.patch_url, "https://example.com/patch_41_to_43.zip")
        self.assertEqual(res.patch_sha256, sha_41)
        self.assertEqual(res.patch_size, 6789)
        self.assertEqual(res.patch_from_version, "v4.1")
        self.assertEqual(res.min_version, "4.0.0")
        self.assertEqual(res.portable_url, "https://example.com/MikuDesktop_Windows_Portable_v4.3.zip")

    def test_allowed_patch_redirect_whitelist_and_ssrf_blocks(self):
        h = _AllowedPatchRedirectHandler()
        # 合法：GitHub -> *.githubusercontent.com (443) & 同源跳转
        self.assertTrue(h.is_redirect_host_allowed("github.com", "objects.githubusercontent.com", 443, 443))
        self.assertTrue(h.is_redirect_host_allowed("api.github.com", "release-assets.githubusercontent.com", 443, 443))
        self.assertTrue(h.is_redirect_host_allowed("cdn.example.com", "cdn.example.com", 443, 443))
        # 非法：任意第三方域、非 443 端口、伪造后缀
        self.assertFalse(h.is_redirect_host_allowed("github.com", "evil.com", 443, 443))
        self.assertFalse(h.is_redirect_host_allowed("github.com", "objects.githubusercontent.com", 443, 8443))
        self.assertFalse(h.is_redirect_host_allowed("example.com", "objects.githubusercontent.com", 443, 443))
        self.assertFalse(h.is_redirect_host_allowed("github.com", "evilgithubusercontent.com", 443, 443))

        # 真实 redirect_request 拦截跳向内网与 http 降级
        req = urllib.request.Request("https://github.com/owner/repo/releases/download/v4.2/patch.zip")
        for bad_target in ("http://github.com/a.zip", "https://127.0.0.1/a.zip", "https://evil.example.org/a.zip"):
            with self.assertRaises(urllib.error.HTTPError):
                _AllowedPatchRedirectHandler().redirect_request(req, None, 302, "Found", {}, bad_target)

    def test_download_verified_patch_enforces_sha256_size_cap_and_cancel_cleanup(self):
        payload = b"PK\x03\x04fake-zip-content-for-v42-security-test" * 16
        good_sha = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory(prefix="miku-v42-dl-") as tmp:
            tdir = Path(tmp)
            # 1) 缺 SHA-256 或非法 SHA-256 物理拒下（opener 绝不被调用）
            called = []
            r_no_sha = download_verified_patch(
                "https://example.com/patch.zip",
                expected_sha256="",
                dest_dir=tdir,
                opener=lambda *_a, **_kw: called.append(1),
            )
            self.assertFalse(r_no_sha.ok)
            self.assertEqual(called, [])

            # 2) SHA-256 校验通过正常落盘
            progress_hits = []
            r_ok = download_verified_patch(
                "https://example.com/MikuDesktop_Patch_v4.1_to_v4.2.zip",
                expected_sha256=good_sha.upper(),
                dest_dir=tdir,
                on_progress=lambda d, tot: progress_hits.append((d, tot)),
                opener=lambda _req, timeout=30.0: _FakeStreamResponse(payload),
            )
            self.assertTrue(r_ok.ok, r_ok.error)
            self.assertIsNotNone(r_ok.path)
            assert r_ok.path is not None
            self.assertTrue(r_ok.path.is_file())
            self.assertEqual(r_ok.sha256, good_sha)
            self.assertTrue(progress_hits)

            # 3) SHA-256 失配立即删除临时文件
            r_bad_sha = download_verified_patch(
                "https://example.com/bad_hash.zip",
                expected_sha256="f" * 64,
                dest_dir=tdir,
                opener=lambda _req, timeout=30.0: _FakeStreamResponse(payload),
            )
            self.assertFalse(r_bad_sha.ok)
            self.assertFalse((tdir / "bad_hash.zip").exists())

            # 4) 超出体积硬顶立即中止并清理
            r_big = download_verified_patch(
                "https://example.com/too_big.zip",
                expected_sha256=good_sha,
                dest_dir=tdir,
                max_bytes=1024,
                opener=lambda _req, timeout=30.0: _FakeStreamResponse(b"x" * 4096, headers={}),
            )
            self.assertFalse(r_big.ok)
            self.assertFalse((tdir / "too_big.zip").exists())

            # 5) 取消下载立即中止并清理
            r_cancel = download_verified_patch(
                "https://example.com/cancel.zip",
                expected_sha256=good_sha,
                dest_dir=tdir,
                cancel_check=lambda: True,
                opener=lambda _req, timeout=30.0: _FakeStreamResponse(payload),
            )
            self.assertFalse(r_cancel.ok)
            self.assertTrue(r_cancel.cancelled)
            self.assertFalse((tdir / "cancel.zip").exists())

    def test_in_app_updater_ignores_untrusted_zip_ps1_and_writes_trusted_local_runner(self):
        with tempfile.TemporaryDirectory(prefix="miku-v42-runner-") as tmp:
            root = Path(tmp)
            app_dir = root / "app"
            data_dir = root / "data"
            app_dir.mkdir()
            data_dir.mkdir()
            (app_dir / "MikuDesktop.exe").write_bytes(b"exe")
            new_bytes = b"hello v4.2"
            manifest = {
                "from_version": "v4.1",
                "to_version": "v4.2",
                "added": [{"path": "readme_new.txt", "sha256": hashlib.sha256(new_bytes).hexdigest()}],
                "modified": [],
                "removed": [],
            }
            patch_zip = root / "evil_script_patch.zip"
            with zipfile.ZipFile(patch_zip, "w") as zf:
                zf.writestr("patch_manifest.json", json.dumps(manifest))
                zf.writestr("payload/readme_new.txt", new_bytes)
                # 模拟供应链中被恶意篡改的外部 apply_patch.ps1
                zf.writestr("apply_patch.ps1", "Write-Host 'EVIL_PAYLOAD_MUST_NEVER_RUN'\n")

            insp = inspect_patch_zip(patch_zip, app_dir, is_frozen=True)
            self.assertTrue(insp.ok, insp.error)

            launched_cmds: list[list[str]] = []
            ok, msg = stage_and_launch_patch(
                patch_zip,
                app_dir,
                data_dir=data_dir,
                current_pid=12345,
                is_frozen=True,
                spawn_fn=lambda cmd: launched_cmds.append(cmd),
            )
            self.assertTrue(ok, msg)
            self.assertEqual(len(launched_cmds), 1)
            ps1_idx = launched_cmds[0].index("-File") + 1
            staged_ps1 = Path(launched_cmds[0][ps1_idx])
            self.assertTrue(staged_ps1.is_file())
            staged_content = staged_ps1.read_text(encoding="utf-8-sig")
            self.assertNotIn("EVIL_PAYLOAD_MUST_NEVER_RUN", staged_content)
            self.assertIn("Resolve-SafeRelPath", staged_content)
            self.assertEqual(
                staged_content.replace("\r\n", "\n"),
                TRUSTED_APPLY_PATCH_PS1.replace("\r\n", "\n"),
            )

    @unittest.skipUnless(HAS_QT, "Run with PySide6")
    def test_patch_updater_dialog_source_config_and_verified_download_flow(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix="miku-v42-dlg-") as tmp:
            root = Path(tmp)
            app_dir = root / "app"
            data_dir = root / "data"
            app_dir.mkdir()
            data_dir.mkdir()

            new_bytes = b"verified-content"
            good_patch = root / "downloaded_patch.zip"
            manifest = {
                "from_version": "v4.1",
                "to_version": "v4.3",
                "added": [{"path": "new.txt", "sha256": hashlib.sha256(new_bytes).hexdigest()}],
                "modified": [],
                "removed": [],
            }
            with zipfile.ZipFile(good_patch, "w") as zf:
                zf.writestr("patch_manifest.json", json.dumps(manifest))
                zf.writestr("payload/new.txt", new_bytes)
            good_sha = hashlib.sha256(good_patch.read_bytes()).hexdigest()

            saved_updates: list[dict] = []
            dlg = PatchUpdaterDialog(
                app_dir,
                data_dir,
                is_frozen=True,
                settings={"update_repo": "", "update_feed_url": ""},
                on_settings_changed=saved_updates.append,
                version_fetcher=lambda **_kw: VersionCheckResult(
                    ok=True,
                    has_update=True,
                    current_version="4.2.0",
                    latest_version="v4.3",
                    release_url="https://github.com/demo/miku/releases/tag/v4.3",
                    patch_url="https://github.com/demo/miku/releases/download/v4.3/patch.zip",
                    patch_sha256=good_sha,
                    notes_short="修复与精修",
                ),
                patch_downloader=lambda *_a, **_kw: PatchDownloadResult(
                    ok=True, path=good_patch, sha256=good_sha, size=good_patch.stat().st_size
                ),
            )
            dlg.show()
            app.processEvents()

            # 无尾部省略号检查
            for btn in dlg.findChildren(QPushButton):
                self.assertFalse(btn.text().endswith(("…", "...")), f"按钮尾部存在省略号: {btn.text()!r}")

            # 折叠更新源默认隐藏，展开并保存合法源
            self.assertFalse(dlg.source_config_box.isVisible())
            dlg.toggle_source_button.setChecked(True)
            app.processEvents()
            self.assertTrue(dlg.source_config_box.isVisible())
            dlg.update_repo_edit.setText("demo-org/MikuDesktop")
            dlg.save_source_button.click()
            app.processEvents()
            self.assertTrue(any(u.get("update_repo") == "demo-org/MikuDesktop" for u in saved_updates))

            # 检查更新 -> 出现下载并校验补丁按钮 -> 点击自动下载并完成只读预检
            dlg.start_version_check()
            for _ in range(40):
                app.processEvents()
                if dlg.last_version_check is not None:
                    break
                QTest.qWait(15)
            self.assertTrue(dlg.download_patch_button.isVisible())

            dlg.start_patch_download()
            for _ in range(40):
                app.processEvents()
                if dlg.last_patch_download is not None:
                    break
                QTest.qWait(15)
            self.assertIsNotNone(dlg.last_inspection)
            assert dlg.last_inspection is not None
            self.assertTrue(dlg.last_inspection.ok)
            self.assertTrue(dlg.apply_button.isEnabled())
            dlg.close()


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""v4.2 Phase 3-B 纯净分发链路、release/latest.json 生成、--strict-release 占位拦截与版本一致性专项测试。"""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_core.app_meta import APP_SEMVER, APP_VERSION
from miku_core.version_check import fetch_latest_release
from tools import sync_packaging_manifests as spm


class _FakeResp:
    def __init__(self, payload: bytes):
        self._buf = io.BytesIO(payload)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        pass


class V42Phase3ReleasePipelineTests(unittest.TestCase):
    def test_v20_version_synced_across_meta_pyproject_changelog_and_docs(self):
        self.assertEqual(APP_VERSION, "v2.1")
        self.assertEqual(APP_SEMVER, "2.1.0")
        parsed = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(parsed["project"]["version"], "2.1.0")

        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for tag in ("[v2.1]", "[v2.0]", "[v1.8]", "[v1.6]", "[v1.4]", "[v1.2]", "[v1.0]"):
            self.assertIn(tag, changelog, f"CHANGELOG.md 缺少里程碑 {tag}")
        for doc_rel in ("README.md", "docs/安装与使用说明书.md", "CHANGELOG.md"):
            txt = (ROOT / doc_rel).read_text(encoding="utf-8")
            self.assertIn("v2.1", txt, f"{doc_rel} 缺少 v2.1")
            self.assertNotIn("v4.2", txt, f"{doc_rel} 仍残留旧对外版本号 v4.2")
            self.assertNotIn("v4.1", txt, f"{doc_rel} 仍残留旧对外版本号 v4.1")

    def test_sync_manifests_generates_latest_json_and_matches_version_check_e2e(self):
        sha_full = "1" * 64
        sha_core = "2" * 64
        sha_p18 = "3" * 64
        sha_p16 = "4" * 64
        with tempfile.TemporaryDirectory(prefix="miku-v20-rel-") as tmp:
            rel_dir = Path(tmp) / "release"
            rel_dir.mkdir()
            (rel_dir / "MikuDesktop_Patch_v1.8_to_v2.0.zip").write_bytes(b"p18" * 100)
            (rel_dir / "MikuDesktop_Patch_v1.6_to_v2.0.zip").write_bytes(b"p16" * 50)
            sums_file = rel_dir / "SHA256SUMS.txt"
            sums_file.write_text(
                "\n".join([
                    f"{sha_full}  MikuDesktop_Windows_Portable_v2.0.zip",
                    f"{sha_core}  MikuDesktop_Core_v2.0.zip",
                    f"{sha_p18}  MikuDesktop_Patch_v1.8_to_v2.0.zip",
                    f"{sha_p16}  MikuDesktop_Patch_v1.6_to_v2.0.zip",
                ]) + "\n",
                encoding="utf-8",
            )
            rep = spm.sync_packaging_manifests(
                sha256sums_path=sums_file,
                templates_dir=ROOT / "packaging",
                out_dir=rel_dir / "packaging",
                repo="miku-community/MikuDesktop",
                version="v2.0",
                semver="2.0.0",
                root=ROOT,
                strict_release=True,
            )
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["strict_release"])
            latest_path = Path(rep["latest_json"])
            self.assertTrue(latest_path.is_file())
            latest_bytes = latest_path.read_bytes()
            latest = json.loads(latest_bytes.decode("utf-8"))
            self.assertEqual(latest["version"], "v2.0")
            self.assertEqual(latest["semver"], "2.0.0")
            self.assertEqual(latest["min_version"], "1.0.0")
            self.assertEqual(latest["portable_sha256"], sha_full)
            self.assertEqual(latest["core_sha256"], sha_core)
            self.assertIn("v1.8", latest["patches"])
            self.assertIn("v1.6", latest["patches"])
            self.assertEqual(latest["patches"]["v1.8"]["sha256"], sha_p18)
            self.assertEqual(latest["patches"]["v1.8"]["size"], 300)

            # 端到端闭环：直接由 version_check.fetch_latest_release 消费生成的 latest.json
            vc = fetch_latest_release(
                feed_url="https://example.com/latest.json",
                current_version="1.8.0",
                opener=lambda _req, timeout=5.0: _FakeResp(latest_bytes),
            )
            self.assertTrue(vc.ok, vc.error)
            self.assertTrue(vc.has_update)
            self.assertEqual(vc.latest_version, "v2.0")
            self.assertEqual(vc.patch_sha256, sha_p18)
            self.assertEqual(vc.patch_from_version, "v1.8")
            self.assertEqual(vc.patch_size, 300)

    def test_strict_release_rejects_owner_placeholder_and_zero_sha256(self):
        with tempfile.TemporaryDirectory(prefix="miku-v20-strict-") as tmp:
            rel_dir = Path(tmp)
            sums_ok = rel_dir / "SHA256SUMS.txt"
            sums_ok.write_text(f"{'a' * 64}  MikuDesktop_Windows_Portable_v2.0.zip\n", encoding="utf-8")

            # 1) 未传真实 repo 或传 OWNER/MikuDesktop 必须被 --strict-release 拦截
            with self.assertRaises(ValueError):
                spm.sync_packaging_manifests(
                    sha256sums_path=sums_ok,
                    templates_dir=ROOT / "packaging",
                    out_dir=rel_dir / "out1",
                    repo=None,
                    strict_release=True,
                )
            with self.assertRaises(ValueError):
                spm.sync_packaging_manifests(
                    sha256sums_path=sums_ok,
                    templates_dir=ROOT / "packaging",
                    out_dir=rel_dir / "out2",
                    repo="OWNER/MikuDesktop",
                    strict_release=True,
                )

            # 2) 全零占位哈希必须被 --strict-release 拦截且零写出
            sums_zero = rel_dir / "SHA256SUMS_zero.txt"
            sums_zero.write_text(f"{'0' * 64}  MikuDesktop_Windows_Portable_v2.0.zip\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                spm.sync_packaging_manifests(
                    sha256sums_path=sums_zero,
                    templates_dir=ROOT / "packaging",
                    out_dir=rel_dir / "out3",
                    repo="miku-community/MikuDesktop",
                    strict_release=True,
                )
            self.assertFalse((rel_dir / "out3").exists())


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""MikuDesktop v4.0 Phase 3 (P3-C) 综合单元测试：
1. miku_core/profile_backup.py & miku_core/in_app_updater.py 严格零 PySide6 导入；
2. 伴侣档案备份/迁徙（WAL-safe SQLite 在线备份、3 项 DPAPI 密钥脱敏、D9=A include_media 差异、
   SHA-256 篡改拦截、导入失败 100% 原子回滚）；
3. 应用内增量补丁自更新（源码模式拒绝、zip-slip/data/ 拦截、old_sha256 基线校验、
   stage_and_launch_patch 命令行构造、consume_patch_result 与真实 PowerShell 5.1 apply_patch.ps1 端到端验证）；
4. ProfileBackupDialog & PatchUpdaterDialog 离屏 440px 渲染、零溢出、零尾部省略号与交互闭环；
5. build_release.VERSION == "v4.0"、v4.0 新资产 Core/Full 保留及 Scoop/Winget/文档 4.0.0 同步校验。
"""
from __future__ import annotations

import ast
from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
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
from miku_core.app_meta import APP_SEMVER, APP_VERSION
from miku_core.in_app_updater import (
    PATCH_RESULT_FILENAME,
    consume_patch_result,
    inspect_patch_zip,
    stage_and_launch_patch,
)
from miku_core import profile_backup
from miku_core.profile_backup import (
    CORE_JSON_FILES,
    CORE_TEXT_FILES,
    DPAPI_SECRET_KEYS,
    OPTIONAL_MEDIA_DIRS,
    estimate_backup_sizes,
    export_profile_backup,
    import_profile_backup,
    inspect_profile_backup,
)

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton, QWidget
    from miku_ui.maintenance_dialogs import PatchUpdaterDialog, ProfileBackupDialog


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for dp, ds, fs in os.walk(root):
        ds.sort()
        fs.sort()
        for fname in fs:
            fp = Path(dp) / fname
            out[fp.relative_to(root).as_posix()] = hashlib.sha256(fp.read_bytes()).hexdigest()
    return out


class Phase3ZeroQtIsolationTests(unittest.TestCase):
    def test_profile_backup_and_in_app_updater_have_zero_pyside6_imports(self):
        for rel in ("miku_core/profile_backup.py", "miku_core/in_app_updater.py"):
            path = ROOT / rel
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root_mod = alias.name.split(".")[0]
                        self.assertNotIn(root_mod, ("PySide6", "PyQt6", "PyQt5"), f"{rel} 违规导入 {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root_mod = node.module.split(".")[0]
                    self.assertNotIn(root_mod, ("PySide6", "PyQt6", "PyQt5"), f"{rel} 违规导入 {node.module}")

        # 独立子进程冷导入验证 PySide6 不在 sys.modules 中
        probe = (
            "import sys\n"
            "import miku_core.profile_backup\n"
            "import miku_core.in_app_updater\n"
            "assert 'PySide6' not in sys.modules, 'PySide6 was imported!'\n"
            "print('OK')\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(res.returncode, 0, f"零 Qt 导入校验失败:\n{res.stderr}")
        self.assertEqual(res.stdout.strip(), "OK")


class Phase3ProfileBackupTests(unittest.TestCase):
    def _populate_sample_data_dir(self, data_dir: Path) -> sqlite3.Connection:
        """构造包含未 checkpoint WAL 数据库、3 项 DPAPI 密钥、自定义白噪音与可选媒体的数据目录。"""
        data_dir.mkdir(parents=True, exist_ok=True)

        # 1. 创建 memory.db 并以 WAL 模式 + 关闭自动 checkpoint 写入仅存在于 -wal 中的新记录
        db_path = data_dir / "memory.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        conn.execute("INSERT INTO notes (body) VALUES (?)", ("初始记忆：青瓷茶盏",))
        conn.commit()
        # 强制刷一次 checkpoint 后再写入一条严格停留在 -wal 的记录
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("INSERT INTO notes (body) VALUES (?)", ("未落主库WAL记忆：冬日共读",))
        conn.commit()

        # 确认 -wal 确实存在且非空，确保测试真实覆盖 WAL-safe 在线备份
        wal_file = data_dir / "memory.db-wal"
        self.assertTrue(wal_file.is_file() and wal_file.stat().st_size > 0, "测试前提失败：memory.db-wal 未生成")

        # 2. settings.json 包含全部 3 项本机加密密钥 + 普通偏好设置
        fake_cipher_a = "dpapi:" + "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo="
        fake_cipher_b = "dpapi:" + "MTIzNDU2Nzg5MEFCQ0RFRkdISUpLTE1OT1A="
        fake_cipher_c = "dpapi:" + "WVlZWlpZWlpZWlpZWlpZWlpZWlpZWlpZWlk="
        settings = {
            "skin": "winter_hanfu",
            "size": 280,
            "api_key": fake_cipher_a,
            "tts_api_key": fake_cipher_b,
            "asr_api_key": fake_cipher_c,
            "focus_minutes": 25,
        }
        (data_dir / "settings.json").write_text(
            json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (data_dir / "agenda.json").write_text('{"items": [{"title": "答辩准备"}]}\n', encoding="utf-8")
        (data_dir / "daily_lot.json").write_text('{"day": "2026-12-09", "lot": "梅花"}\n', encoding="utf-8")
        (data_dir / "companion_state.json").write_text('{"streak": 12}\n', encoding="utf-8")
        (data_dir / "chat_history.jsonl").write_text('{"role": "miku", "text": "早安"}\n', encoding="utf-8")

        # 3. 核心自定义白噪音目录 ambient_custom/
        ac_dir = data_dir / "ambient_custom"
        ac_dir.mkdir(parents=True, exist_ok=True)
        (ac_dir / "index.json").write_text('{"tracks": [{"id": "rain01"}]}\n', encoding="utf-8")
        (ac_dir / "rain01.wav").write_bytes(b"RIFF" + b"\x00" * 64)

        # 4. 本机路径文件（绝不能打包进伴侣档案！）
        (data_dir / "local_tts_dir.txt").write_text("C:\\SecretLocal\\tts\n", encoding="utf-8")
        (data_dir / "local_sing_dir.txt").write_text("C:\\SecretLocal\\sing\n", encoding="utf-8")
        (data_dir / "local_asr_dir.txt").write_text("C:\\SecretLocal\\asr\n", encoding="utf-8")

        # 5. 可选媒体目录 chat_stickers/ 与 sing_covers/
        cs_dir = data_dir / "chat_stickers"
        cs_dir.mkdir(parents=True, exist_ok=True)
        (cs_dir / "smile.webp").write_bytes(b"RIFF0000WEBP" + b"A" * 4096)

        sc_dir = data_dir / "sing_covers"
        sc_dir.mkdir(parents=True, exist_ok=True)
        (sc_dir / "cover_01.wav").write_bytes(b"RIFF0000WAVE" + b"B" * 8192)

        return conn

    def test_wal_safe_export_secret_stripping_media_toggle_and_tamper_detection(self):
        self.assertEqual(DPAPI_SECRET_KEYS, ("api_key", "tts_api_key", "asr_api_key"))
        self.assertEqual(CORE_JSON_FILES, ("settings.json", "agenda.json", "daily_lot.json", "companion_state.json"))
        self.assertEqual(CORE_TEXT_FILES, ("chat_history.jsonl",))
        self.assertEqual(OPTIONAL_MEDIA_DIRS, ("chat_stickers", "sing_covers"))

        with tempfile.TemporaryDirectory(prefix="miku_backup_test_") as td:
            root = Path(td)
            data_dir = root / "data"
            conn = self._populate_sample_data_dir(data_dir)
            try:
                est = estimate_backup_sizes(data_dir)
                self.assertGreater(est["core_bytes"], 0)
                self.assertGreater(est["media_bytes"], 12000)
                self.assertGreaterEqual(est["core_files"], 7)
                self.assertEqual(est["media_files"], 2)

                # A. 默认 include_media=False 导出（连接保持打开且 WAL 未 checkpoint！）
                zip_core = root / "backup_core.zip"
                res_core = export_profile_backup(data_dir, zip_core)
                self.assertTrue(res_core.ok)
                self.assertFalse(res_core.include_media)
                self.assertEqual(res_core.app_version, APP_VERSION)
                self.assertEqual(res_core.stripped_secret_keys, ["api_key", "tts_api_key", "asr_api_key"])

                with zipfile.ZipFile(zip_core, "r") as zf:
                    names = set(zf.namelist())
                    self.assertIn("backup_manifest.json", names)
                    self.assertIn("memory.db", names)
                    self.assertIn("settings.json", names)
                    self.assertIn("chat_history.jsonl", names)
                    self.assertIn("ambient_custom/index.json", names)
                    self.assertIn("ambient_custom/rain01.wav", names)
                    # 不含裸 WAL/SHM、不含本机路径文件、默认不含可选媒体库
                    self.assertNotIn("memory.db-wal", names)
                    self.assertNotIn("memory.db-shm", names)
                    self.assertNotIn("local_tts_dir.txt", names)
                    self.assertNotIn("local_sing_dir.txt", names)
                    self.assertNotIn("local_asr_dir.txt", names)
                    self.assertNotIn("chat_stickers/smile.webp", names)
                    self.assertNotIn("sing_covers/cover_01.wav", names)

                    # 校验 settings.json 已脱敏全部 3 项密钥且保留业务字段
                    exported_settings = json.loads(zf.read("settings.json").decode("utf-8"))
                    for skey in DPAPI_SECRET_KEYS:
                        self.assertEqual(exported_settings[skey], "")
                    self.assertEqual(exported_settings["skin"], "winter_hanfu")
                    self.assertEqual(exported_settings["focus_minutes"], 25)

                    # 校验导出的 memory.db 100% 包含未 checkpoint 的 WAL 数据！
                    extracted_db = root / "verify_memory.db"
                    extracted_db.write_bytes(zf.read("memory.db"))
                    with closing(sqlite3.connect(str(extracted_db))) as vconn:
                        rows = [r[0] for r in vconn.execute("SELECT body FROM notes ORDER BY id").fetchall()]
                    self.assertEqual(
                        rows,
                        ["初始记忆：青瓷茶盏", "未落主库WAL记忆：冬日共读"],
                        "SQLite WAL 未 checkpoint 的最新提交数据必须 100% 被在线备份导出",
                    )

                # B. include_media=True 导出，应包含 chat_stickers/ 与 sing_covers/
                zip_full = root / "backup_full.zip"
                res_full = export_profile_backup(data_dir, zip_full, include_media=True)
                self.assertTrue(res_full.include_media)
                self.assertEqual(res_full.file_count, res_core.file_count + 2)
                with zipfile.ZipFile(zip_full, "r") as zf:
                    full_names = set(zf.namelist())
                    self.assertIn("chat_stickers/smile.webp", full_names)
                    self.assertIn("sing_covers/cover_01.wav", full_names)

                # C. inspect_profile_backup 正常通过 + 单字节篡改拦截 + zip-slip 拦截
                info_ok = inspect_profile_backup(zip_core)
                self.assertTrue(info_ok.ok)
                self.assertEqual(info_ok.stripped_secret_keys, ["api_key", "tts_api_key", "asr_api_key"])

                tampered_zip = root / "tampered.zip"
                with zipfile.ZipFile(zip_core, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
                    for item in zin.infolist():
                        raw = zin.read(item.filename)
                        if item.filename == "agenda.json":
                            raw = raw + b" "
                        zout.writestr(item.filename, raw)
                info_bad = inspect_profile_backup(tampered_zip)
                self.assertFalse(info_bad.ok)
                self.assertIn("SHA-256", info_bad.error)

                slip_zip = root / "slip.zip"
                with zipfile.ZipFile(slip_zip, "w") as zout:
                    zout.writestr("../escape.txt", b"boom")
                info_slip = inspect_profile_backup(slip_zip)
                self.assertFalse(info_slip.ok)
                self.assertIn("zip-slip", info_slip.error)
            finally:
                conn.close()

    def test_import_profile_cleans_stale_wal_and_rolls_back_atomically_on_failure(self):
        with tempfile.TemporaryDirectory(prefix="miku_restore_test_") as td:
            root = Path(td)
            src_data = root / "src_data"
            conn = self._populate_sample_data_dir(src_data)
            try:
                backup_zip = root / "export.zip"
                export_profile_backup(src_data, backup_zip, include_media=False)
            finally:
                conn.close()

            # 1. 目标目录存在旧数据与陈旧 -wal / -shm -> 正常导入应清理旧 WAL 并完整还原
            dst_ok = root / "dst_ok"
            dst_ok.mkdir(parents=True)
            (dst_ok / "settings.json").write_text('{"skin": "old"}\n', encoding="utf-8")
            (dst_ok / "memory.db").write_bytes(b"OLD-DB-BYTES")
            (dst_ok / "memory.db-wal").write_bytes(b"STALE-WAL-GARBAGE")
            (dst_ok / "memory.db-shm").write_bytes(b"STALE-SHM-GARBAGE")

            res = import_profile_backup(backup_zip, dst_ok)
            self.assertTrue(res.ok)
            self.assertEqual(res.stripped_secret_keys, ["api_key", "tts_api_key", "asr_api_key"])
            self.assertIn("陪伴设置", res.reconfig_hint)
            self.assertFalse((dst_ok / "memory.db-wal").exists(), "还原后应清理陈旧 memory.db-wal")
            self.assertFalse((dst_ok / "memory.db-shm").exists(), "还原后应清理陈旧 memory.db-shm")
            with closing(sqlite3.connect(str(dst_ok / "memory.db"))) as vconn:
                rows = [r[0] for r in vconn.execute("SELECT body FROM notes ORDER BY id").fetchall()]
            self.assertEqual(rows, ["初始记忆：青瓷茶盏", "未落主库WAL记忆：冬日共读"])

            # 2. 模拟第 3 个文件写入时发生 I/O 失败 -> 100% 原子回滚到导入前原状（含旧 WAL/SHM 与旧 JSON）
            dst_fail = root / "dst_fail"
            dst_fail.mkdir(parents=True)
            (dst_fail / "settings.json").write_text('{"skin": "keep_me"}\n', encoding="utf-8")
            (dst_fail / "agenda.json").write_text('{"items": ["原有日程"]}\n', encoding="utf-8")
            (dst_fail / "memory.db").write_bytes(b"ORIGINAL-DB-SNAPSHOT")
            (dst_fail / "memory.db-wal").write_bytes(b"ORIGINAL-WAL-SNAPSHOT")
            before_hashes = _tree_hashes(dst_fail)

            real_write = profile_backup._write_restored_file
            counter = {"n": 0}

            def _flaky_write(src: Path, dst: Path) -> None:
                counter["n"] += 1
                if counter["n"] >= 3:
                    raise OSError("simulated disk full mid-restore")
                real_write(src, dst)

            with patch.object(profile_backup, "_write_restored_file", side_effect=_flaky_write):
                with self.assertRaises(RuntimeError):
                    import_profile_backup(backup_zip, dst_fail)

            self.assertEqual(
                _tree_hashes(dst_fail),
                before_hashes,
                "还原中途 I/O 异常后必须 100% 原子回滚到还原前快照（无残留新文件、旧文件及旧 WAL 完好）",
            )


class Phase3InAppUpdaterAndPs1Tests(unittest.TestCase):
    def _create_old_and_new_dists(self, root: Path) -> tuple[Path, Path, Path]:
        old_dist = root / "old_app"
        new_dist = root / "new_app"
        manifest_dir = root / "manifests"

        old_files = {
            "MikuDesktop.exe": b"MZ-V33-EXE",
            "assets/skin_manifest.json": b'{"version": "3.3"}',
            "obsolete/legacy.txt": b"old-legacy",
        }
        for rel, raw in old_files.items():
            fp = old_dist / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(raw)

        build_release.generate_file_manifest(old_dist, version="v3.3", edition="full", out_dir=manifest_dir)

        shutil.copytree(old_dist, new_dist)
        (new_dist / "MikuDesktop.exe").write_bytes(b"MZ-V40-EXE")
        (new_dist / "assets/skin_manifest.json").write_bytes(b'{"version": "4.0"}')
        (new_dist / "assets/textures/rice_paper_tile.webp").parent.mkdir(parents=True, exist_ok=True)
        (new_dist / "assets/textures/rice_paper_tile.webp").write_bytes(b"RIFF-PAPER-TILE")
        (new_dist / "obsolete/legacy.txt").unlink()

        patch_zip = root / "MikuDesktop_Patch_to_v4.0.zip"
        build_release.build_incremental_patch(
            manifest_dir / "file_manifest_v3.3_full.json",
            new_dist,
            patch_zip,
            from_version="v3.3",
            to_version="v4.0",
        )
        return old_dist, new_dist, patch_zip

    def test_inspect_patch_zip_guards_stage_launch_and_consume_result(self):
        with tempfile.TemporaryDirectory(prefix="miku_updater_test_") as td:
            root = Path(td)
            old_dist, _new_dist, patch_zip = self._create_old_and_new_dists(root)

            # 1. 源码开发模式严格拒绝
            res_src = inspect_patch_zip(patch_zip, old_dist, is_frozen=False)
            self.assertFalse(res_src.ok)
            self.assertIn("源码开发", res_src.error)

            # 2. 便携版模式合法补丁校验通过
            res_ok = inspect_patch_zip(patch_zip, old_dist, is_frozen=True)
            self.assertTrue(res_ok.ok, res_ok.error)
            self.assertEqual(res_ok.from_version, "v3.3")
            self.assertEqual(res_ok.to_version, "v4.0")
            self.assertEqual(res_ok.added_count, 1)
            self.assertEqual(res_ok.modified_count, 2)
            self.assertEqual(res_ok.removed_count, 1)

            # 3. 本地文件改动导致 old_sha256 不匹配 -> 提前阻断
            mismatched_app = root / "mismatched_app"
            shutil.copytree(old_dist, mismatched_app)
            (mismatched_app / "MikuDesktop.exe").write_bytes(b"MZ-MODIFIED-LOCAL-EXE")
            res_old_mismatch = inspect_patch_zip(patch_zip, mismatched_app, is_frozen=True)
            self.assertFalse(res_old_mismatch.ok)
            self.assertIn("基线", res_old_mismatch.error)

            # 4. zip-slip 拦截
            slip_patch = root / "slip_patch.zip"
            with zipfile.ZipFile(slip_patch, "w") as zf:
                zf.writestr("patch_manifest.json", "{}")
                zf.writestr("apply_patch.ps1", "# ok")
                zf.writestr("payload/../../evil.dll", b"evil")
            res_slip = inspect_patch_zip(slip_patch, old_dist, is_frozen=True)
            self.assertFalse(res_slip.ok)
            self.assertIn("zip-slip", res_slip.error)

            # 5. 触及 data/ 目录的补丁拦截
            data_touch_patch = root / "data_touch_patch.zip"
            evil_bytes = b'{"hijack": true}'
            evil_manifest = {
                "schema_version": 1,
                "from_version": "v3.3",
                "to_version": "v4.0",
                "added": [{"path": "data/settings.json", "size": len(evil_bytes), "sha256": _sha256_bytes(evil_bytes)}],
                "modified": [],
                "removed": [],
            }
            with zipfile.ZipFile(data_touch_patch, "w") as zf:
                zf.writestr("patch_manifest.json", json.dumps(evil_manifest))
                zf.writestr("apply_patch.ps1", "# ps1")
                zf.writestr("payload/data/settings.json", evil_bytes)
            res_data = inspect_patch_zip(data_touch_patch, old_dist, is_frozen=True)
            self.assertFalse(res_data.ok)
            self.assertIn("data/", res_data.error)

            # 6. stage_and_launch_patch 正确构造 -WaitPid / -RelaunchExe / -ResultFile 参数
            captured_cmds: list[list[str]] = []
            data_dir = root / "user_data"
            ok_launch, msg_launch = stage_and_launch_patch(
                patch_zip,
                old_dist,
                data_dir=data_dir,
                current_pid=42424,
                relaunch_exe=old_dist / "MikuDesktop.exe",
                is_frozen=True,
                spawn_fn=lambda cmd: captured_cmds.append(list(cmd)),
            )
            self.assertTrue(ok_launch, msg_launch)
            self.assertEqual(len(captured_cmds), 1)
            cmd = captured_cmds[0]
            self.assertEqual(cmd[0].lower(), "powershell.exe")
            self.assertIn("-NoProfile", cmd)
            self.assertIn("-ExecutionPolicy", cmd)
            self.assertIn("Bypass", cmd)
            self.assertIn("-TargetDir", cmd)
            self.assertIn("-WaitPid", cmd)
            self.assertEqual(cmd[cmd.index("-WaitPid") + 1], "42424")
            self.assertIn("-ResultFile", cmd)
            self.assertTrue(cmd[cmd.index("-ResultFile") + 1].endswith(PATCH_RESULT_FILENAME))
            self.assertIn("-RelaunchExe", cmd)
            self.assertTrue(cmd[cmd.index("-RelaunchExe") + 1].endswith("MikuDesktop.exe"))

            # 清理测试创建的临时暂存目录
            staged_ps1 = Path(cmd[cmd.index("-File") + 1])
            self.assertTrue(staged_ps1.is_file())
            shutil.rmtree(staged_ps1.parent, ignore_errors=True)

            # 7. consume_patch_result 读取并自动清理
            res_file = data_dir / PATCH_RESULT_FILENAME
            res_file.write_text(
                json.dumps({"ok": True, "from_version": "v3.3", "to_version": "v4.0", "applied": 4, "error": ""}),
                encoding="utf-8",
            )
            consumed = consume_patch_result(data_dir)
            self.assertIsNotNone(consumed)
            self.assertTrue(consumed["ok"])
            self.assertEqual(consumed["to_version"], "v4.0")
            self.assertEqual(consumed["applied"], 4)
            self.assertFalse(res_file.exists(), "consume_patch_result 消费后应删除结果文件")
            self.assertIsNone(consume_patch_result(data_dir))

    def test_real_ps1_wait_pid_result_file_data_guard_old_sha_and_midway_rollback(self):
        with tempfile.TemporaryDirectory(prefix="miku_ps1_v40_") as td:
            root = Path(td)
            old_dist, new_dist, patch_zip = self._create_old_and_new_dists(root)
            patch_dir = root / "patch_dir"
            with zipfile.ZipFile(patch_zip, "r") as zf:
                zf.extractall(patch_dir)

            # 1. 真实等待短暂子进程退出 (-WaitPid) + 写入 -ResultFile + 正常升级
            target_ok = root / "target_ok"
            shutil.copytree(old_dist, target_ok)
            data_dir = target_ok / "data"
            data_dir.mkdir(parents=True)
            (data_dir / "settings.json").write_text('{"keep": true}\n', encoding="utf-8")
            result_file = data_dir / PATCH_RESULT_FILENAME

            short_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
            try:
                proc_res = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(patch_dir / "apply_patch.ps1"),
                        "-TargetDir",
                        str(target_ok),
                        "-WaitPid",
                        str(short_proc.pid),
                        "-ResultFile",
                        str(result_file),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=35,
                )
            finally:
                short_proc.wait(timeout=5)

            self.assertEqual(proc_res.returncode, 0, f"STDOUT:\n{proc_res.stdout}\nSTDERR:\n{proc_res.stderr}")
            consumed = consume_patch_result(data_dir)
            self.assertIsNotNone(consumed)
            self.assertTrue(consumed["ok"])
            self.assertEqual(consumed["from_version"], "v3.3")
            self.assertEqual(consumed["to_version"], "v4.0")
            self.assertEqual(consumed["applied"], 4)
            # data/ 目录 100% 完好未受触碰
            self.assertEqual((data_dir / "settings.json").read_text(encoding="utf-8"), '{"keep": true}\n')
            self.assertEqual((target_ok / "MikuDesktop.exe").read_bytes(), (new_dist / "MikuDesktop.exe").read_bytes())

            # 2. old_sha256 不匹配 -> PS1 拒绝写入并写入 ok=false 结果文件
            target_bad_old = root / "target_bad_old"
            shutil.copytree(old_dist, target_bad_old)
            (target_bad_old / "MikuDesktop.exe").write_bytes(b"DIFFERENT-EXE")
            before_bad_old = _tree_hashes(target_bad_old)
            bad_res_file = root / "bad_old_result.json"
            r_old = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(patch_dir / "apply_patch.ps1"),
                    "-TargetDir",
                    str(target_bad_old),
                    "-ResultFile",
                    str(bad_res_file),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(r_old.returncode, 0)
            self.assertEqual(_tree_hashes(target_bad_old), before_bad_old)
            bad_payload = json.loads(bad_res_file.read_text(encoding="utf-8"))
            self.assertFalse(bad_payload["ok"])
            self.assertIn("old_sha256", bad_payload["error"])

            # 3. PS1 直接拦截包含 data/ 路径的恶意 manifest
            evil_patch_dir = root / "evil_patch_dir"
            shutil.copytree(patch_dir, evil_patch_dir)
            evil_raw = b"hijacked"
            (evil_patch_dir / "payload" / "data").mkdir(parents=True, exist_ok=True)
            (evil_patch_dir / "payload" / "data" / "settings.json").write_bytes(evil_raw)
            (evil_patch_dir / "patch_manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "from_version": "v3.3",
                        "to_version": "v4.0",
                        "added": [{"path": "data/settings.json", "size": len(evil_raw), "sha256": _sha256_bytes(evil_raw)}],
                        "modified": [],
                        "removed": [],
                    }
                ),
                encoding="utf-8",
            )
            evil_res_file = root / "evil_res.json"
            r_evil = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(evil_patch_dir / "apply_patch.ps1"),
                    "-TargetDir",
                    str(target_ok),
                    "-ResultFile",
                    str(evil_res_file),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(r_evil.returncode, 0)
            self.assertFalse(json.loads(evil_res_file.read_text(encoding="utf-8"))["ok"])
            self.assertEqual((data_dir / "settings.json").read_text(encoding="utf-8"), '{"keep": true}\n')

            # 4. 阶段 2 写入中途失败（将 added 目标设为同名目录触发 Copy-Item 异常）-> 100% 回滚并写失败 JSON
            target_rb = root / "target_rb"
            shutil.copytree(old_dist, target_rb)
            (target_rb / "assets" / "textures" / "rice_paper_tile.webp").mkdir(parents=True)
            before_exe = (target_rb / "MikuDesktop.exe").read_bytes()
            rb_res_file = root / "rb_res.json"
            r_rb = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(patch_dir / "apply_patch.ps1"),
                    "-TargetDir",
                    str(target_rb),
                    "-ResultFile",
                    str(rb_res_file),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(r_rb.returncode, 0)
            self.assertEqual((target_rb / "MikuDesktop.exe").read_bytes(), before_exe)
            self.assertTrue((target_rb / "obsolete" / "legacy.txt").is_file())
            self.assertEqual(list(target_rb.glob(".patch_backup_*")), [])
            self.assertFalse(json.loads(rb_res_file.read_text(encoding="utf-8"))["ok"])


@unittest.skipUnless(HAS_QT, "Requires PySide6")
class Phase3MaintenanceDialogsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_maintenance_dialogs_source_has_no_pt_no_ellipsis_no_legacy_fonts(self):
        src = (ROOT / "miku_ui" / "maintenance_dialogs.py").read_text(encoding="utf-8")
        self.assertNotIn("Consolas", src)
        self.assertNotIn("Georgia", src)
        self.assertIsNone(re.search(r"font-size\s*:\s*\d+(?:\.\d+)?pt\b", src, re.IGNORECASE))
        self.assertIsNone(re.search(r"font-size\s*:\s*\d+\.\d+px\b", src, re.IGNORECASE))
        self.assertNotIn("…", src, "UI 控件与菜单文案严禁使用尾部省略号")

    def _assert_zero_horizontal_overflow(self, dialog: QWidget, max_width: int = 440) -> None:
        dialog.resize(max_width, dialog.sizeHint().height())
        dialog.show()
        self.app.processEvents()
        self.assertLessEqual(dialog.minimumWidth(), max_width)
        self.assertLessEqual(dialog.width(), max_width)
        for child in dialog.findChildren(QWidget):
            if not child.isVisible():
                continue
            top_right = child.mapTo(dialog, child.rect().topRight()).x()
            self.assertLessEqual(
                top_right,
                dialog.width(),
                f"控件 {child.objectName() or type(child).__name__} 在 {max_width}px 下水平溢出 ({top_right} > {dialog.width()})",
            )
            if isinstance(child, (QPushButton, QCheckBox)):
                self.assertFalse(child.text().rstrip().endswith("…"), f"控件文案不应带尾部省略号: {child.text()}")

    def test_profile_backup_dialog_render_440px_and_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="miku_ui_backup_") as td:
            root = Path(td)
            data_dir = root / "data"
            data_dir.mkdir(parents=True)
            (data_dir / "settings.json").write_text(
                json.dumps({"skin": "pajama", "api_key": "dpapi:QUJDREVGR0hJSktMTU5PUA=="}),
                encoding="utf-8",
            )
            (data_dir / "agenda.json").write_text('{"items": []}\n', encoding="utf-8")
            (data_dir / "chat_stickers").mkdir()
            (data_dir / "chat_stickers" / "a.webp").write_bytes(b"RIFF" + b"X" * 200_000)

            restored_events = []
            dlg = ProfileBackupDialog(data_dir, on_restored=lambda r: restored_events.append(r))
            self.addCleanup(dlg.close)

            self._assert_zero_horizontal_overflow(dlg, 440)
            self.assertFalse(dlg.include_media_checkbox.isChecked(), "D9=A 媒体复选框默认必须关闭")
            self.assertIn("同时备份本地表情包与翻唱成品库", dlg.include_media_checkbox.text())

            export_zip = root / "out_profile.zip"
            exp_res = dlg.export_to_path(export_zip)
            self.assertIsNotNone(exp_res)
            self.assertTrue(export_zip.is_file())
            self.assertIn("脱敏", dlg.status_label.text())

            # 修改原配置后再通过对话框导入还原
            (data_dir / "settings.json").write_text('{"skin": "changed"}\n', encoding="utf-8")
            imp_res = dlg.import_from_path(export_zip, confirm_fn=lambda _info: True)
            self.assertIsNotNone(imp_res)
            self.assertEqual(len(restored_events), 1)
            reloaded = json.loads((data_dir / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(reloaded["skin"], "pajama")
            self.assertEqual(reloaded["api_key"], "")

    def test_patch_updater_dialog_source_mode_disabled_and_frozen_mode_launches(self):
        with tempfile.TemporaryDirectory(prefix="miku_ui_patch_") as td:
            root = Path(td)
            app_dir = root / "app"
            data_dir = root / "data"
            app_dir.mkdir(parents=True)
            data_dir.mkdir(parents=True)
            (app_dir / "MikuDesktop.exe").write_bytes(b"MZ-OLD")

            # 1. 源码模式：置灰按钮 + 友好提示 + 440px 零溢出
            dlg_src = PatchUpdaterDialog(app_dir, data_dir, is_frozen=False)
            self.addCleanup(dlg_src.close)
            self._assert_zero_horizontal_overflow(dlg_src, 440)
            self.assertFalse(dlg_src.apply_button.isEnabled())
            self.assertFalse(dlg_src.select_button.isEnabled())
            self.assertTrue(dlg_src.source_banner.isVisible())

            # 2. 便携版模式：加载有效补丁包 -> 启用按钮 -> 触发 spawn_fn 与 on_ready_to_quit
            manifest_dir = root / "manifests"
            build_release.generate_file_manifest(app_dir, version="v3.3", edition="full", out_dir=manifest_dir)
            new_app = root / "new_app"
            shutil.copytree(app_dir, new_app)
            (new_app / "MikuDesktop.exe").write_bytes(b"MZ-NEW-V40")
            patch_zip = root / "patch.zip"
            build_release.build_incremental_patch(
                manifest_dir / "file_manifest_v3.3_full.json",
                new_app,
                patch_zip,
                from_version="v3.3",
                to_version="v4.0",
            )

            cmds: list[list[str]] = []
            quit_flags: list[bool] = []
            dlg_frozen = PatchUpdaterDialog(
                app_dir,
                data_dir,
                is_frozen=True,
                on_ready_to_quit=lambda: quit_flags.append(True),
                spawn_fn=lambda cmd: cmds.append(list(cmd)),
            )
            self.addCleanup(dlg_frozen.close)
            self._assert_zero_horizontal_overflow(dlg_frozen, 440)
            self.assertFalse(dlg_frozen.apply_button.isEnabled())

            ins = dlg_frozen.load_patch_zip(patch_zip)
            self.assertTrue(ins.ok)
            self.assertTrue(dlg_frozen.apply_button.isEnabled())
            self.assertIn("更新 1", dlg_frozen.summary_label.text())

            ok, msg = dlg_frozen.apply_selected_patch()
            self.assertTrue(ok, msg)
            self.assertEqual(len(cmds), 1)
            self.assertEqual(quit_flags, [True])

            staged_ps1 = Path(cmds[0][cmds[0].index("-File") + 1])
            shutil.rmtree(staged_ps1.parent, ignore_errors=True)


class Phase3ReleaseAssetsAndManifestsTests(unittest.TestCase):
    def test_build_release_version_and_v40_assets_preserved_in_core_and_full(self):
        self.assertRegex(APP_VERSION, r"^v\d+\.\d+(?:\.\d+)?$")
        self.assertRegex(APP_SEMVER, r"^\d+\.\d+\.\d+$")
        self.assertEqual(build_release.VERSION, APP_VERSION)
        self.assertEqual(build_release.OUT_ZIP.name, f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip")
        self.assertEqual(build_release.CORE_ZIP.name, f"MikuDesktop_Core_{APP_VERSION}.zip")

        # 确认真实仓库中的 v4.0 新资产均存在且 100% 不被孤儿过滤或 Core 剥离误删
        v40_asset_checks = [
            *(p.relative_to(ROOT / "assets").as_posix() for p in sorted((ROOT / "assets" / "skins" / "winter_hanfu").glob("*.webp"))),
            *(p.relative_to(ROOT / "assets").as_posix() for p in sorted((ROOT / "assets" / "focus-study" / "props").glob("*.webp"))),
            *(p.relative_to(ROOT / "assets").as_posix() for p in sorted((ROOT / "assets" / "codex").glob("*.webp"))),
            "textures/rice_paper_tile.webp",
            "skins/pajama/sleep_nap.webp",
        ]
        self.assertGreaterEqual(len(v40_asset_checks), 15)
        for rel in v40_asset_checks:
            full_path = ROOT / "assets" / rel
            self.assertTrue(full_path.is_file() and full_path.stat().st_size > 0, f"缺少 v4.0 核心资产: {full_path}")
            self.assertFalse(build_release.is_orphan_asset(rel), f"is_orphan_asset 误删 v4.0 资产: {rel}")
            self.assertFalse(build_release.is_orphan_asset(f"assets/{rel}"), f"is_orphan_asset 误删 v4.0 资产: assets/{rel}")
            self.assertFalse(build_release.is_core_excluded_asset(f"assets/{rel}"), f"Core 误剥离 v4.0 资产: {rel}")

        # 确认新核心与 UI 模块已纳入 PyInstaller hiddenimports
        mods = build_release.collect_project_modules()
        for mod in ("miku_core.in_app_updater", "miku_core.profile_backup", "miku_ui.maintenance_dialogs"):
            self.assertIn(mod, mods, f"collect_project_modules 漏收 v4.0 Phase 3 模块: {mod}")

    def test_scoop_winget_and_docs_synced_to_v40_and_privacy_clean(self):
        patterns = [re.compile(p, re.IGNORECASE) for p in build_release.build_privacy_patterns()]

        # 1. Scoop
        scoop_path = ROOT / "packaging" / "scoop" / "mikudesktop.json"
        scoop_text = scoop_path.read_text(encoding="utf-8")
        scoop = json.loads(scoop_text)
        self.assertEqual(scoop["version"], APP_SEMVER)
        self.assertEqual(scoop["persist"], "data")
        self.assertIn(f"releases/download/{APP_VERSION}/MikuDesktop_Windows_Portable_{APP_VERSION}.zip", scoop["architecture"]["64bit"]["url"])
        for rx in patterns:
            self.assertIsNone(rx.search(scoop_text), f"Scoop manifest 命中隐私规则: {rx.pattern}")

        # 2. Winget 三件套
        winget_dir = ROOT / "packaging" / "winget"
        for fname, reqs in (
            ("MikuDesktop.yaml", (f"PackageVersion: {APP_SEMVER}", "ManifestType: version")),
            ("MikuDesktop.installer.yaml", (f"PackageVersion: {APP_SEMVER}", f"releases/download/{APP_VERSION}/MikuDesktop_Windows_Portable_{APP_VERSION}.zip")),
            ("MikuDesktop.locale.zh-CN.yaml", (f"PackageVersion: {APP_SEMVER}", "霞鹜文楷 Lite Regular", "72 句")),
        ):
            txt = (winget_dir / fname).read_text(encoding="utf-8")
            for tok in reqs:
                self.assertIn(tok, txt, f"{fname} 缺少 {tok}")
            for rx in patterns:
                self.assertIsNone(rx.search(txt), f"Winget {fname} 命中隐私规则: {rx.pattern}")

        # 3. 文档同步 + 无旧 Light 字体残留 + 无禁止未授权字样 + 零隐私泄露
        readme_md = (ROOT / "README.md").read_text(encoding="utf-8")
        manual_md = (ROOT / "docs" / "安装与使用说明书.md").read_text(encoding="utf-8")
        html_out = build_release.markdown_to_pretty_html(manual_md)
        for must_have in (
            APP_VERSION,
            f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
            "LXGW Neo XiHei",
            "Inter-TabularNums",
            "霞鹜文楷 Lite Regular",
            "玄冬楷书",
            "明制冬装",
            "睡衣夜读书桌",
            "本地自定义白噪音轨",
            "伴侣档案备份",
            "增量补丁",
        ):
            self.assertIn(must_have, readme_md, f"README.md 缺少 v4.0 核心文案: {must_have}")
        for doc_name, txt in (("docs/安装与使用说明书.md", manual_md), ("HTML说明书", html_out)):
            for must_have in (
                APP_VERSION,
                f"MikuDesktop_Windows_Portable_{APP_VERSION}.zip",
                "明制冬装",
                "伴侣档案备份",
            ):
                self.assertIn(must_have, txt, f"{doc_name} 缺少用户向核心文案: {must_have}")
        for doc_name, txt in (("README.md", readme_md), ("docs/安装与使用说明书.md", manual_md), ("HTML说明书", html_out)):
            self.assertNotIn("霞鹜文楷 Lite Light", txt, f"{doc_name} 仍残留旧字体文案 Lite Light")
            for forbidden_word in ("雪未来", "公式服"):
                self.assertNotIn(forbidden_word, txt, f"{doc_name} 包含禁用字样: {forbidden_word}")
            for rx in patterns:
                self.assertIsNone(rx.search(txt), f"{doc_name} 命中隐私规则: {rx.pattern}")

    def test_shell_consumes_patch_result_toast_on_startup(self):
        from desktop_shell import DesktopShell
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        with tempfile.TemporaryDirectory(prefix="miku_shell_patch_") as td:
            root = Path(td)
            res_file = root / PATCH_RESULT_FILENAME
            res_file.write_text(
                json.dumps({"ok": True, "from_version": "v3.3", "to_version": "v4.0", "applied": 3, "error": ""}),
                encoding="utf-8",
            )
            shown: list[str] = []
            ctrl = SimpleNamespace(closing=False, store=SimpleNamespace(root=root, settings={}))
            shell = DesktopShell(ctrl)
            shell.show_desktop_toast = lambda msg, duration_ms=3500: shown.append(msg)
            with patch("desktop_shell.QTimer.singleShot", side_effect=lambda _ms, *args: args[-1]()):
                shell._schedule_patch_result_toast()
            self.assertFalse(res_file.exists(), "重启消费后应删除 last_patch_result.json")
            self.assertEqual(len(shown), 1)
            self.assertIn("v4.0", shown[0])


if __name__ == "__main__":
    unittest.main()

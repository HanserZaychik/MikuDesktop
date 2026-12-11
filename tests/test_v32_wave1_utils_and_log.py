# -*- coding: utf-8 -*-
"""MikuDesktop v3.2 Wave 1 (W1-B) 专项单元测试：
- miku_core.local_service_utils / runtime_log / diag_bundle 严格零 PySide6 顶层导入与冷启动洁净度
- UNC / Windows 保留设备名 / 回环校验 / 禁 3xx 重定向 / 有界读取 / 日志轮转 / 干净环境 / JobObject
- 各业务模块 monkeypatch 穿透锚点保活
- runtime.log 滚动、只读回退 / NullHandler 静默降级、RedactingFilter 全套密钥与路径脱敏、节流日志
- 脱敏诊断 ZIP 生成、数据库健康只读计数、绝对零聊天原文泄露与 build_release.build_privacy_patterns() 全量反扫
- 设置页 Tab 3 按钮与右键/托盘「窗口与预览」菜单双入口 + 450x580 零水平溢出 + 490x690 Tab 2 零垂直溢出
"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import urllib.error
import urllib.request
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chat_history import ChatHistory
from desktop_memory import DesktopMemory
import api_http_sse
import miku_core.diag_bundle as diag_bundle
import miku_core.local_service_utils as lsu
import miku_core.runtime_log as runtime_log
import voice_local_supervisor
import voice_tts_http
import weekly_letter

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    import asr_engine
    import main
    import sing_cover_engine
    import voice_engine


def _top_level_imports(rel_path: str) -> set[str]:
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return mods


def _all_imports(rel_path: str) -> set[str]:
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return mods


def _load_build_release_privacy_patterns(*, username: str | None = None, root: Path | None = None) -> tuple[str, ...]:
    spec = importlib.util.spec_from_file_location("build_release_for_diag_scan", str(ROOT / "tools" / "build_release.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.build_privacy_patterns(username=username, root=root)


class ZeroQtPurityAndColdBootTests(unittest.TestCase):
    """验证三个核心基础设施模块严格 0 PySide6 顶层导入与冷启动不引入新重型依赖。"""

    def test_zero_pyside6_ast_and_subprocess_runtime(self):
        # local_service_utils 全文件 0 Qt；runtime_log 与 diag_bundle 顶层 0 Qt
        lsu_all = _all_imports("miku_core/local_service_utils.py")
        self.assertEqual({m for m in lsu_all if m.lower().startswith(("pyside", "pyqt"))}, set())

        for rel in ("miku_core/runtime_log.py", "miku_core/diag_bundle.py"):
            top = _top_level_imports(rel)
            qt_top = {m for m in top if m.lower().startswith(("pyside", "pyqt"))}
            self.assertEqual(qt_top, set(), f"{rel} 顶层禁止导入 Qt: {qt_top}")

        # 独立子进程实际导入并执行核心 API，确认运行时 0 PySide6
        probe = (
            "import json, sys, tempfile\n"
            "from pathlib import Path\n"
            "import miku_core.local_service_utils as lsu\n"
            "import miku_core.runtime_log as rl\n"
            "import miku_core.diag_bundle as db\n"
            "with tempfile.TemporaryDirectory() as td:\n"
            "    p = Path(td)\n"
            "    rl.install_runtime_logging(p, install_qt=False)\n"
            "    rl.log_exception_throttled('probe', 'k1', RuntimeError('ok'))\n"
            "    db.export_diagnostic_bundle(p / 'diag.zip', p, settings_dict={'api_key': 'sk-test1234567890'})\n"
            "    rl.shutdown_runtime_logging()\n"
            "qt = [m for m in sys.modules if m.startswith('PySide6') or m.startswith('PyQt')]\n"
            "print(json.dumps({'qt': qt}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["qt"], [], f"非 UI 调用不得拉入 PySide6: {payload['qt']}")

    def test_cold_boot_import_main_stays_clean(self):
        probe = (
            "import json, os, sys\n"
            "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
            "import main\n"
            "targets = ('miku_core.runtime_log', 'miku_core.diag_bundle', 'miku_core.local_service_utils')\n"
            "loaded = [m for m in targets if m in sys.modules]\n"
            "print(json.dumps({'loaded': loaded}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["loaded"], [], f"import main 冷启动不应拉入 miku_core 模块: {payload['loaded']}")


class LocalServiceUtilsTests(unittest.TestCase):
    """覆盖 local_service_utils 全部安全防护、去重符号同源与 monkeypatch 穿透。"""

    def test_is_unsafe_local_path_strict_union(self):
        # 空串受 allow_empty 控制
        self.assertTrue(lsu.is_unsafe_local_path("", allow_empty=False))
        self.assertTrue(lsu.is_unsafe_local_path(None, allow_empty=False))
        self.assertFalse(lsu.is_unsafe_local_path("", allow_empty=True))
        self.assertFalse(lsu.is_unsafe_local_path(None, allow_empty=True))

        # UNC / 设备路径 / 混合斜杠 / 空字节 / Windows 保留设备名全拦截
        dangerous = (
            r"\\evil-server\share\tts",
            "//evil-server/share/tts",
            r"\/mixed\share",
            r"/\mixed/share",
            r"\\?\C:\local_tts",
            r"\\.\pipe\miku",
            "C:\\good\\bad\x00name",
            "CON",
            "con.txt",
            "PRN",
            "AUX.wav",
            "NUL",
            "NUL.wav",
            r"C:\data\COM1",
            r"C:\data\com9.log",
            r"C:\data\LPT1",
            r"C:\data\lpt9.dat",
            r"C:\data\NUL \x.wav",
        )
        for bad in dangerous:
            with self.subTest(path=bad):
                self.assertTrue(lsu.is_unsafe_local_path(bad, allow_empty=True), f"必须拦截: {bad!r}")
                self.assertTrue(lsu.is_unsafe_local_path(bad, allow_empty=False), f"必须拦截: {bad!r}")

        # 合法本地路径放行
        for good in (r"C:\MikuDesktop\local_tts", r"D:\audio\console_song.wav", r"E:\data\com10.wav", "normal.wav"):
            with self.subTest(path=good):
                self.assertFalse(lsu.is_unsafe_local_path(good, allow_empty=False))

    def test_loopback_validation_and_host_port_parsing(self):
        for good in (
            "http://127.0.0.1:9880",
            "http://localhost:9881/v1/audio/transcriptions",
            "http://[::1]:9882",
            "http://127.0.0.2:8080/health",
            "127.0.0.1:9880",
            "localhost:9880",
        ):
            self.assertIsNotNone(lsu.parse_loopback_host_port(good), f"应识别合法回环: {good}")

        self.assertEqual(lsu.parse_loopback_host_port("http://localhost:9880"), ("127.0.0.1", 9880))
        self.assertEqual(lsu.parse_loopback_host_port("http://[::1]:9882"), ("::1", 9882))
        self.assertTrue(lsu.is_raw_loopback_host("127.0.0.1:9880"))
        self.assertTrue(lsu.is_raw_loopback_host("[::1]:9880"))
        self.assertFalse(lsu.is_raw_loopback_host("127.0.0.1@evil.com"))

        for bad in (
            "",
            "http://127.0.0.1@evil.com:9880",
            "http://user:pass@127.0.0.1:9880",
            "http://192.168.1.10:9880",
            "http://ollama.local:11434",
            "https://example.com/health",
            "ftp://127.0.0.1:21",
            "http://127.0.0.1:99999",
            "javascript:alert(1)",
        ):
            with self.subTest(url=bad):
                self.assertIsNone(lsu.parse_loopback_host_port(bad), f"应拒绝非回环或非法地址: {bad!r}")

    def test_no_redirect_handler_unified_and_never_reads_body(self):
        self.assertIs(voice_tts_http._NoRedirectHandler, lsu.NoRedirectHandler)
        self.assertIs(weekly_letter._NoRedirectHandler, lsu.NoRedirectHandler)
        self.assertIs(api_http_sse._NoRedirectHandler, lsu.NoRedirectHandler)
        if HAS_QT:
            self.assertIs(asr_engine._NoRedirectHandler, lsu.NoRedirectHandler)

        class _BoomFP:
            def read(self, *_a, **_kw):
                raise AssertionError("禁止读取 3xx 重定向体")

            def close(self):
                pass

        req = urllib.request.Request("https://api.example.com/v1")
        h = lsu.NoRedirectHandler()
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            h.http_error_302(req, _BoomFP(), 302, "Found", {"location": "http://evil.example/steal"})
        self.assertEqual(ctx.exception.code, 302)
        ctx.exception.close()

    def test_module_urlopen_local_aware_monkeypatch_penetration(self):
        # 1) weekly_letter: patch urllib.request.urlopen 穿透 _open_http_local_aware
        req_ext = urllib.request.Request("https://api.example.com/v1/chat/completions")
        with patch.object(urllib.request, "urlopen", return_value="wl_ok") as mock_open:
            got = weekly_letter._open_http_local_aware(req_ext, endpoint=req_ext.full_url, timeout=2.0)
        self.assertEqual(got, "wl_ok")
        mock_open.assert_called_once()

        # 2) weekly_letter: 回环 patch build_opener 穿透
        fake_opener = MagicMock()
        fake_opener.open.return_value = "wl_local_ok"
        req_loc = urllib.request.Request("http://127.0.0.1:11434/v1/chat/completions")
        with patch.object(urllib.request, "build_opener", return_value=fake_opener) as mock_bo:
            got_loc = weekly_letter._open_http_local_aware(req_loc, endpoint=req_loc.full_url, timeout=2.0)
        self.assertEqual(got_loc, "wl_local_ok")
        mock_bo.assert_called_once()
        self.assertIsInstance(mock_bo.call_args.args[0], urllib.request.ProxyHandler)

        if HAS_QT:
            # 3) voice_engine._ORIG_URLOPEN + voice_engine.urllib.request.urlopen 穿透 voice_tts_http
            with patch.object(urllib.request, "build_opener") as mock_b2:
                with patch.object(voice_engine, "_ORIG_URLOPEN", urllib.request.urlopen), \
                     patch.object(voice_engine.urllib.request, "urlopen", return_value="ve_ok") as mock_ve:
                    self.assertEqual(voice_tts_http._urlopen_local_aware(req_loc, timeout=1.0), "ve_ok")
                mock_ve.assert_called_once()
                mock_b2.assert_not_called()

            # 4) asr_engine & sing_cover_engine 各自拥有独立薄委托 _urlopen_local_aware
            with patch.object(urllib.request, "urlopen", return_value="asr_ok") as mock_asr:
                self.assertEqual(asr_engine._urlopen_local_aware(req_loc, timeout=1.0), "asr_ok")
            mock_asr.assert_called_once()

            with patch.object(urllib.request, "urlopen", return_value="sing_ok") as mock_sing:
                self.assertEqual(sing_cover_engine._urlopen_local_aware(req_loc, timeout=1.0), "sing_ok")
            mock_sing.assert_called_once()

    def test_read_bounded_content_length_chunked_zero_arg_and_mock(self):
        # 1) Content-Length 预检直接拦截，不触发 read()
        class _HeaderOverflowResp:
            headers = {"Content-Length": "999999"}

            def read(self, *_a):
                raise AssertionError("Content-Length 预检拦截后不应调用 read()")

        with self.assertRaisesRegex(RuntimeError, "上限"):
            lsu.read_bounded(_HeaderOverflowResp(), 1024, label="测试响应")

        # 2) 分块流正常读取与超限自定义异常
        stream_ok = SimpleNamespace(headers={}, read=io.BytesIO(b"hello world").read)
        self.assertEqual(lsu.read_bounded(stream_ok, 100), b"hello world")

        stream_big = SimpleNamespace(headers={}, read=io.BytesIO(b"A" * 200).read)
        with self.assertRaises(ValueError):
            lsu.read_bounded(stream_big, 64, err_cls=ValueError)

        stream_trunc = SimpleNamespace(headers={}, read=io.BytesIO(b"B" * 200).read)
        self.assertEqual(lsu.read_bounded(stream_trunc, 64, raise_on_overflow=False), b"B" * 64)

        # 3) 兼容无参 read() 的测试替身
        class _ZeroArgResp:
            def __init__(self, payload: bytes):
                self._p = payload

            def read(self):
                return self._p

        self.assertEqual(lsu.read_bounded(_ZeroArgResp(b"abc"), 10), b"abc")
        with self.assertRaises(RuntimeError):
            lsu.read_bounded(_ZeroArgResp(b"0123456789X"), 10)
        self.assertEqual(lsu.read_bounded(_ZeroArgResp(b"0123456789X"), 10, raise_on_overflow=False), b"0123456789")

        # 4) 兼容 unittest.mock.Mock(read.return_value=...) 不死循环
        m = Mock()
        m.read.return_value = b'{"ok":true}'
        self.assertEqual(lsu.read_bounded(m, 4096), b'{"ok":true}')

    def test_rotate_local_log_clean_env_and_win_job_object(self):
        with tempfile.TemporaryDirectory(prefix="miku-v32-rot-") as tmp:
            log_file = Path(tmp) / "svc.log"
            log_file.write_bytes(b"a" * 64)
            self.assertFalse(lsu.rotate_local_log(log_file, max_bytes=128))
            self.assertTrue(lsu.rotate_local_log(log_file, max_bytes=32, backups=2))
            self.assertFalse(log_file.exists())
            self.assertEqual((Path(tmp) / "svc.log.1").read_bytes(), b"a" * 64)

            # 第二次轮转：.1 -> .2，新文件 -> .1
            log_file.write_bytes(b"b" * 64)
            self.assertTrue(lsu.rotate_local_log(log_file, max_bytes=32, backups=2))
            self.assertEqual((Path(tmp) / "svc.log.1").read_bytes(), b"b" * 64)
            self.assertEqual((Path(tmp) / "svc.log.2").read_bytes(), b"a" * 64)

        with patch.dict(
            os.environ,
            {"PYTHONHOME": "/bad", "PYTHONPATH": "/bad", "_MEIPASS2": "/bad", "_PYI_ARCHIVE_FILE": "/bad"},
        ):
            env = lsu.build_clean_subprocess_env({"MIKU_EXTRA": "yes"})
            for removed in ("PYTHONHOME", "PYTHONPATH", "_MEIPASS2", "_PYI_ARCHIVE_FILE"):
                self.assertNotIn(removed, env)
            self.assertEqual(env["PYTHONUTF8"], "1")
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
            self.assertEqual(env["MIKU_EXTRA"], "yes")

        # WinJobObject 共享同源且生命周期安全
        self.assertIs(voice_local_supervisor._WinJobObject, lsu.WinJobObject)
        if HAS_QT:
            self.assertIs(asr_engine._WinJobObject, lsu.WinJobObject)
            self.assertIs(sing_cover_engine._WinJobObject, lsu.WinJobObject)
        job = lsu.WinJobObject()
        self.assertFalse(job.assign_process(None))
        self.assertFalse(job.assign_process(SimpleNamespace(_handle=0)))
        job.close()
        self.assertFalse(job.active)


class RuntimeLoggingTests(unittest.TestCase):
    """覆盖 runtime.log 脱敏、滚动、只读回退 / NullHandler 降级与节流机制。"""

    def tearDown(self):
        runtime_log.shutdown_runtime_logging()
        with runtime_log._THROTTLE_LOCK:
            runtime_log._THROTTLE_STATE.clear()

    def test_sanitize_log_text_and_redacting_filter_cover_all_secrets_and_paths(self):
        fake_user = "TestSecretUser99"
        with patch.dict(
            os.environ,
            {"USERNAME": fake_user, "USERPROFILE": rf"C:\Users\{fake_user}", "HOME": rf"C:\Users\{fake_user}"},
        ):
            sample = (
                "err sk-1234567890abcdef 和 sk-proj-ABCDEFGH1234567890123456 "
                "以及 AIzaSyD1234567890abcdefghijklmnopqrstuvwxyz "
                "和 dpapi:AQAAANCMnd8BFdERjHoAwECl123456 "
                "Header Bearer secret_bearer_tok99 "
                "X-Miku-Token: sing_tok_xyz123 "
                "query api_key=my_secret_key_777 "
                rf"paths: C:\Users\{fake_user}\Desktop\doc.txt "
                r"F:\Miku_bot\secret.py "
                r"E:\Antigravity_Workspace\Miku_Sing_Lab\local_sing_server.py "
                f"{ROOT / 'voice_tts_http.py'} "
                f"user={fake_user} backend=miku_bot"
            )
            cleaned = runtime_log.sanitize_log_text(sample)
            for forbidden in (
                "sk-1234567890abcdef",
                "sk-proj-ABCDEFGH1234567890123456",
                "AIzaSyD1234567890abcdefghijklmnopqrstuvwxyz",
                "AQAAANCMnd8BFdERjHoAwECl123456",
                "secret_bearer_tok99",
                "sing_tok_xyz123",
                "my_secret_key_777",
                fake_user,
                r"F:\Miku_bot",
                "Antigravity_Workspace",
                "Miku_Sing_Lab",
                str(ROOT),
            ):
                self.assertNotIn(forbidden, cleaned, f"脱敏遗漏: {forbidden!r} -> {cleaned!r}")
            # 合法枚举值 miku_bot 不应被误替换
            self.assertIn("backend=miku_bot", cleaned)

            # build_privacy_patterns 全量反扫 0 命中
            for pat in _load_build_release_privacy_patterns(username=fake_user, root=ROOT):
                self.assertIsNone(re.search(pat, cleaned, re.I), f"命中隐私红线 {pat!r}: {cleaned!r}")

    def test_rotating_file_handler_redacts_exc_info_and_rotates(self):
        with tempfile.TemporaryDirectory(prefix="miku-v32-rlog-") as tmp:
            data_dir = Path(tmp)
            active = runtime_log.install_runtime_logging(data_dir, install_qt=False, max_bytes=1200, backup_count=2)
            self.assertEqual(active, data_dir / "runtime.log")
            # delay=True：未写入前不提前建空文件
            self.assertFalse((data_dir / "runtime.log").exists())

            lg = runtime_log.get_logger("unit_test")
            try:
                raise RuntimeError("boom with sk-secret1234567890abcd and Bearer tok_xyz_999")
            except RuntimeError:
                lg.exception("failed at %s", r"F:\Miku_bot\cfg.json")

            for i in range(18):
                lg.warning("padding line %02d %s", i, "x" * 120)

            runtime_log.shutdown_runtime_logging()
            log_text = (data_dir / "runtime.log").read_text(encoding="utf-8")
            backup1 = data_dir / "runtime.log.1"
            self.assertTrue(backup1.is_file(), "日志超限后应滚动生成 runtime.log.1")
            combined = log_text + "\n" + backup1.read_text(encoding="utf-8")
            for leaked in ("sk-secret1234567890abcd", "tok_xyz_999", r"F:\Miku_bot", str(ROOT)):
                self.assertNotIn(leaked, combined)

    def test_readonly_fallback_and_null_handler_degrade(self):
        with tempfile.TemporaryDirectory(prefix="miku-v32-fb-") as tmp:
            root = Path(tmp)
            primary_dir = root / "ro_data"
            fake_localappdata = root / "local_app"
            expected_fb = fake_localappdata / "MikuDesktop" / "data" / "runtime.log"

            # 1) 主目录不可写 -> 回退 %LOCALAPPDATA%\MikuDesktop\data\runtime.log
            def _probe_only_fb(p: Path) -> bool:
                return p == expected_fb

            with patch.dict(os.environ, {"LOCALAPPDATA": str(fake_localappdata)}), \
                 patch.object(runtime_log, "_probe_log_target_writable", side_effect=_probe_only_fb):
                chosen = runtime_log.install_runtime_logging(primary_dir, install_qt=False)
            self.assertEqual(chosen, expected_fb)
            runtime_log.shutdown_runtime_logging()

            # 2) 主目录与回退目录均不可写 -> 静默降级 NullHandler，绝不抛异常
            with patch.object(runtime_log, "_probe_log_target_writable", return_value=False):
                chosen_none = runtime_log.install_runtime_logging(primary_dir, install_qt=False)
            self.assertIsNone(chosen_none)
            root_logger = logging.getLogger(runtime_log.ROOT_LOGGER_NAME)
            self.assertTrue(any(isinstance(h, logging.NullHandler) for h in root_logger.handlers))
            # 降级状态下写日志安全不崩溃
            runtime_log.log_exception_throttled("unit_null", "k1", RuntimeError("safe"))

    def test_log_exception_throttled_suppresses_burst_and_reports_count(self):
        with tempfile.TemporaryDirectory(prefix="miku-v32-thr-") as tmp:
            data_dir = Path(tmp)
            runtime_log.install_runtime_logging(data_dir, install_qt=False)

            clock = [100.0]
            with patch.object(runtime_log.time, "monotonic", side_effect=lambda: clock[0]):
                self.assertTrue(runtime_log.log_exception_throttled("mod_a", "net", RuntimeError("e1"), interval=30.0))
                clock[0] = 105.0
                self.assertFalse(runtime_log.log_exception_throttled("mod_a", "net", RuntimeError("e2"), interval=30.0))
                clock[0] = 110.0
                self.assertFalse(runtime_log.log_exception_throttled("mod_a", "net", RuntimeError("e3"), interval=30.0))
                clock[0] = 135.0
                self.assertTrue(runtime_log.log_exception_throttled("mod_a", "net", RuntimeError("e4"), interval=30.0))

            runtime_log.shutdown_runtime_logging()
            content = (data_dir / "runtime.log").read_text(encoding="utf-8")
            self.assertIn("suppressed=2", content)
            self.assertEqual(len(content.strip().splitlines()), 2)


class DiagnosticBundleTests(unittest.TestCase):
    """覆盖一键脱敏诊断 ZIP 生成、数据库健康计数与 build_privacy_patterns() 零泄露反扫。"""

    def tearDown(self):
        runtime_log.shutdown_runtime_logging()

    def test_export_diagnostic_bundle_structure_db_health_and_privacy_scan(self):
        with tempfile.TemporaryDirectory(prefix="miku-v32-diag-") as tmp:
            tmp_root = Path(tmp)
            data_dir = tmp_root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            out_zip = tmp_root / "out" / "miku_diag.zip"

            secret_chat_line = "绝密私聊内容_MY_PRIVATE_DIARY_9527_绝不可出现在诊断包中"
            secret_memory_line = "我最喜欢的私密暗号是星海蓝鲸7788"
            fake_user = "DiagSecretUser42"

            # 1) 写入真实 SQLite 记忆库与聊天归档库
            mem = DesktopMemory(data_dir, "")
            mem.add(secret_memory_line)
            hist = ChatHistory(data_dir)
            hist.append({"role": "user", "time": "2026-12-08T10:00:00", "text": secret_chat_line})
            hist.append({"role": "assistant", "time": "2026-12-08T10:00:05", "text": "收到啦，Master♪"})

            # 2) 写入超过 512KB 且含敏感内容的 runtime.log 与 startup-error.log
            noisy_prefix = ("LINE " + "A" * 200 + "\n") * 3000  # > 600KB
            tail_secret = (
                f"2026-12-08 10:00:01 [ERROR] miku.test: sk-abcdef1234567890123456 "
                f"AIzaSyD1234567890abcdefghijklmnopqrstuvwxyz123 "
                f"dpapi:AQAAANCMnd8BFdERjHoAwECl1234567890 "
                f"C:\\Users\\{fake_user}\\secret.txt F:\\Miku_bot\\run.py "
                f"E:\\Antigravity_Workspace\\Miku_Sing_Lab\\a.py {ROOT / 'main.py'}\n"
            )
            (data_dir / "runtime.log").write_text(noisy_prefix + tail_secret, encoding="utf-8")
            (data_dir / "startup-error.log").write_text(
                f'Traceback:\n  File "{ROOT / "main.py"}", line 10\nRuntimeError: Bearer tok_startup_999\n',
                encoding="utf-8",
            )

            settings_dict = {
                "skin": "pajama",
                "active_mode": "focus",
                "chat_backend": "api",
                "api_base_url": "https://user:pass@api.deepseek.com/v1?api_key=sk-urlsecret9999999999",
                "api_key": "sk-proj-RealSecretKey1234567890123456",
                "tts_api_key": "dpapi:AQAAANCMnd8BFdERjHoAwECl999999999",
                "asr_api_key": "",
                "api_system_prompt": "你是只属于我的私密助手，暗号 889900",
                "weather_place": "杭州西湖区 30.25,120.16",
                "bot_root": r"F:\Miku_bot",
                "qq_music_path": rf"C:\Users\{fake_user}\AppData\QQMusic.exe",
                "sticker_dir": "",
                "tts_local_service_dir": r"E:\Antigravity_Workspace\local_tts",
                "asr_local_service_dir": "",
                "sing_local_service_dir": r"E:\Antigravity_Workspace\Miku_Sing_Lab",
                "tts_mode": "local",
                "tts_local_url": "http://127.0.0.1:9880",
                "asr_mode": "off",
                "asr_local_url": "http://127.0.0.1:9881/v1/audio/transcriptions",
                "sing_local_enabled": True,
                "sing_local_url": "https://evil.example.com:9882",
            }

            with patch.dict(
                os.environ,
                {"USERNAME": fake_user, "USERPROFILE": rf"C:\Users\{fake_user}", "HOME": rf"C:\Users\{fake_user}"},
            ), patch.object(diag_bundle, "_probe_loopback_tcp", return_value=False) as mock_probe:
                result_path = diag_bundle.export_diagnostic_bundle(
                    out_zip,
                    data_dir,
                    settings_dict=settings_dict,
                    app_version="v3.2-test",
                    extra_status={"active_mode": "focus", "skin": "pajama"},
                )

            self.assertEqual(result_path, out_zip)
            self.assertTrue(out_zip.is_file())
            # 仅对回环服务探测，非回环 sing_local_url 不得触发 TCP 连接
            self.assertEqual(mock_probe.call_count, 2)

            privacy_patterns = _load_build_release_privacy_patterns(username=fake_user, root=ROOT)
            hostname = socket.gethostname()

            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(
                    names,
                    {
                        "env_summary.json",
                        "settings_sanitized.json",
                        "runtime_log_tail.txt",
                        "startup_error_log.txt",
                        "db_health.json",
                        "local_services_status.json",
                    },
                )

                # 1) 全包零隐私泄露反扫（含 build_privacy_patterns、私聊原文、记忆原文、人设原文、地点、主机名）
                for name in names:
                    body = zf.read(name).decode("utf-8", errors="replace")
                    for pat in privacy_patterns:
                        self.assertIsNone(
                            re.search(pat, body, re.I),
                            f"诊断包 {name} 命中隐私红线 {pat!r}",
                        )
                    for secret in (
                        secret_chat_line,
                        secret_memory_line,
                        "星海蓝鲸7788",
                        "私密助手",
                        "杭州西湖区",
                        "sk-proj-RealSecretKey1234567890123456",
                        "sk-urlsecret9999999999",
                        "tok_startup_999",
                        fake_user,
                    ):
                        self.assertNotIn(secret, body, f"诊断包 {name} 泄露敏感串: {secret!r}")

                # 2) env_summary.json 内容核验
                env_data = json.loads(zf.read("env_summary.json").decode("utf-8"))
                self.assertEqual(env_data["app_version"], "v3.2-test")
                self.assertEqual(env_data["skin"], "pajama")
                self.assertEqual(env_data["active_mode"], "focus")
                self.assertIn("python_version", env_data)
                self.assertIn("frozen", env_data)
                if len(hostname) >= 3:
                    self.assertNotIn(hostname, json.dumps(env_data))

                # 3) settings_sanitized.json 分类脱敏核验
                cfg = json.loads(zf.read("settings_sanitized.json").decode("utf-8"))
                self.assertEqual(cfg["api_key"], f"<SET:len={len(settings_dict['api_key'])}>")
                self.assertEqual(cfg["tts_api_key"], f"<SET:len={len(settings_dict['tts_api_key'])}>")
                self.assertEqual(cfg["asr_api_key"], "")
                self.assertEqual(cfg["bot_root"], "<SET_CUSTOM>")
                self.assertEqual(cfg["qq_music_path"], "<SET_CUSTOM>")
                self.assertEqual(cfg["sticker_dir"], "")
                self.assertEqual(cfg["tts_local_service_dir"], "<SET_CUSTOM>")
                self.assertEqual(cfg["sing_local_service_dir"], "<SET_CUSTOM>")
                self.assertEqual(cfg["api_system_prompt"], f"<SET:chars={len(settings_dict['api_system_prompt'])}>")
                self.assertEqual(cfg["weather_place"], "<REDACTED_LOCATION>")
                self.assertEqual(cfg["api_base_url"], "https://api.deepseek.com/v1")

                # 4) runtime_log_tail.txt 严格 <= 512KB（略含头部截断标记）
                tail_bytes = zf.read("runtime_log_tail.txt")
                self.assertLessEqual(len(tail_bytes), diag_bundle.MAX_LOG_TAIL_BYTES + 128)
                self.assertIn("[truncated to last 512 KB]", tail_bytes.decode("utf-8"))

                # 5) db_health.json 只读结构与计数核验
                db_health = json.loads(zf.read("db_health.json").decode("utf-8"))
                mem_h = db_health["desktop_memory.sqlite3"]
                arc_h = db_health["conversation_archive.sqlite3"]
                self.assertTrue(mem_h["exists"])
                self.assertEqual(mem_h["integrity_check"], "ok")
                self.assertGreater(mem_h["size_bytes"], 0)
                self.assertTrue(isinstance(mem_h["tables"], dict) and len(mem_h["tables"]) >= 1)
                self.assertTrue(arc_h["exists"])
                self.assertEqual(arc_h["integrity_check"], "ok")
                self.assertEqual(arc_h["tables"].get("messages"), 2)

                # 6) local_services_status.json 回环摘要核验
                svcs = json.loads(zf.read("local_services_status.json").decode("utf-8"))["services"]
                self.assertTrue(svcs["local_tts"]["loopback"])
                self.assertEqual(svcs["local_tts"]["port"], 9880)
                self.assertTrue(svcs["local_tts"]["service_dir_configured"])
                self.assertFalse(svcs["local_sing"]["loopback"])
                self.assertEqual(svcs["local_sing"]["host"], "<NON_LOOPBACK>")
                self.assertIsNone(svcs["local_sing"]["port"])


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class SettingsAndShellDiagEntryUiTests(unittest.TestCase):
    """验证设置页 Tab 3 与右键/托盘子菜单双入口，以及 450x580 与 490x690 零溢出红线。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v32-ui-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp) / "data",
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 12, 8, 15, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_settings_tab3_and_window_menu_diag_entries_and_zero_overflow(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()

        # 1) 设置页 Tab 3 存在 export_diag_button 且为 clearChip，底部 3 按钮栏未改动
        self.assertTrue(hasattr(p, "export_diag_button"))
        self.assertEqual(p.export_diag_button.objectName(), "clearChip")
        self.assertEqual(p.export_diag_button.text(), "导出诊断包")
        self.assertTrue(hasattr(p, "export_diag_status"))
        self.assertEqual(
            (p.preview_button.text(), p.reconnect_button.text(), p.save_button.text()),
            ("动作预览", "检查连接", "保存设置"),
        )
        # 按钮位于 Tab 3（作息按键）中
        tab3_scroll = p.settings_tabs.widget(3)
        self.assertTrue(tab3_scroll.isAncestorOf(p.export_diag_button))

        # 2) 450x580 下全部 5 个页签零水平溢出 + 490x690 下 Tab 2 零垂直溢出
        for width, height in ((450, 580), (490, 690)):
            p.resize(width, height)
            for idx in range(p.settings_tabs.count()):
                p.settings_tabs.setCurrentIndex(idx)
                self.app.processEvents()
                scroll = p.settings_tabs.widget(idx)
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(),
                    0,
                    f"{width}x{height} Tab {idx} 出现水平滚动条溢出",
                )

        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(
            p.settings_tabs.widget(2).verticalScrollBar().maximum(),
            0,
            "490x690 下 Tab 2「音乐白噪」严禁出现垂直滚动条",
        )

        # 3) 点击 Tab 3 按钮触发交互式导出并更新状态文案
        fake_out = Path(self.temp) / "MikuDesktop_diag_test.zip"
        with patch.object(diag_bundle, "export_diagnostic_bundle_interactive", return_value=fake_out) as mock_exp:
            p.export_diag_button.click()
            mock_exp.assert_called_once()
        self.assertIn("MikuDesktop_diag_test.zip", p.export_diag_status.text())

        # 4) 右键/托盘菜单「窗口与预览」子菜单末尾存在「导出诊断包…」并正确触发
        self.assertTrue(hasattr(c, "export_diag_action"))
        win_actions = c.window_menu.actions()
        self.assertIs(win_actions[-1], c.export_diag_action)
        self.assertEqual(c.export_diag_action.text(), "导出诊断包")
        with patch.object(diag_bundle, "export_diagnostic_bundle_interactive", return_value=fake_out) as mock_exp2:
            c.export_diag_action.trigger()
            mock_exp2.assert_called_once()


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""MikuDesktop v3.3 Wave 6B 单元测试：A5 真机 60 秒黑盒冒烟验收脚本（tools/real_env_smoke.py）。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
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
import real_env_smoke


EXPECTED_CHECK_NAMES = (
    "cold_start_and_hidpi_geometry",
    "ambient_prebaked_and_waveout_audio",
    "missing_addon_graceful_degrade",
    "diagnostic_bundle_privacy_rescan",
    "single_instance_and_clean_exit",
    "sing_lab_e2e",
)


class RealEnvSmokeCliAndPrivacyTests(unittest.TestCase):
    """覆盖参数解析、默认非 offscreen 平台策略、源码零隐私硬编码与 JSON/退出码逻辑。"""

    def test_parse_args_defaults_and_non_offscreen_policy(self):
        args = real_env_smoke.parse_args([])
        self.assertFalse(args.offscreen)
        self.assertFalse(args.no_audio_hw)
        self.assertFalse(args.sing_e2e)
        self.assertIsNone(args.exe)
        self.assertIsNone(args.report_json)
        self.assertEqual(args.timeout, 45.0)
        self.assertEqual(real_env_smoke.resolve_run_mode(args), "python")

        exe_args = real_env_smoke.parse_args(["--exe", "release/MikuDesktop/MikuDesktop.exe"])
        self.assertEqual(real_env_smoke.resolve_run_mode(exe_args), "exe")
        self.assertFalse(exe_args.offscreen)

        both_args = real_env_smoke.parse_args(
            [
                "--python",
                "--exe",
                "release/MikuDesktop/MikuDesktop.exe",
                "--offscreen",
                "--no-audio-hw",
                "--sing-e2e",
                "--report-json",
                "smoke.json",
                "--timeout",
                "30",
            ]
        )
        self.assertEqual(real_env_smoke.resolve_run_mode(both_args), "both")
        self.assertTrue(both_args.offscreen)
        self.assertTrue(both_args.no_audio_hw)
        self.assertTrue(both_args.sing_e2e)
        self.assertEqual(both_args.report_json, Path("smoke.json"))
        self.assertEqual(both_args.timeout, 30.0)

        # 默认非 offscreen 严禁强设 QT_QPA_PLATFORM=offscreen，且应清掉残留的 offscreen
        env_real = real_env_smoke.build_subprocess_env(
            offscreen=False,
            base_env={"QT_QPA_PLATFORM": "offscreen", "SYSTEMROOT": "C:\\Windows"},
        )
        self.assertNotIn("QT_QPA_PLATFORM", env_real)

        # 显式传入 --offscreen 时才注入 QT_QPA_PLATFORM=offscreen
        env_headless = real_env_smoke.build_subprocess_env(offscreen=True, base_env={})
        self.assertEqual(env_headless.get("QT_QPA_PLATFORM"), "offscreen")

    def test_smoke_script_source_has_zero_personal_paths_or_secret_literals(self):
        for target_path in (TOOLS_DIR / "real_env_smoke.py", Path(__file__).resolve()):
            script_text = target_path.read_text(encoding="utf-8")
            for pat in build_release.build_privacy_patterns(root=ROOT):
                self.assertIsNone(
                    re.search(pat, script_text, flags=re.IGNORECASE),
                    f"{target_path.name} 命中隐私红线正则: {pat}",
                )
        # 脚本源码不得直接拼接真实 data/ 目录，必须全程使用 TemporaryDirectory 隔离
        smoke_src = (TOOLS_DIR / "real_env_smoke.py").read_text(encoding="utf-8")
        self.assertIn("miku_real_smoke_", smoke_src)

    def test_main_exit_code_and_json_report_on_failure(self):
        fake_report = {
            "ok": False,
            "mode": "python",
            "platform": "offscreen",
            "offscreen": True,
            "total_elapsed_ms": 123.4,
            "checks": [
                {
                    "name": "cold_start_and_hidpi_geometry",
                    "status": "FAIL",
                    "elapsed_ms": 123.4,
                    "detail": "模拟失败项",
                    "metrics": {},
                }
            ],
        }
        with tempfile.TemporaryDirectory(prefix="miku_test_smoke_rep_") as td:
            out_json = Path(td) / "report.json"
            with patch.object(real_env_smoke, "run_all_checks", return_value=fake_report):
                rc = real_env_smoke.main(["--python", "--offscreen", "--report-json", str(out_json)])
            self.assertEqual(rc, 1)
            self.assertTrue(out_json.is_file())
            loaded = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertFalse(loaded["ok"])
            self.assertEqual(loaded["checks"][0]["status"], "FAIL")
            table = real_env_smoke.format_summary_table(loaded)
            self.assertIn("验收存在失败项", table)
            self.assertIn("[FAIL]", table)


class RealEnvSmokeCheckFunctionsTests(unittest.TestCase):
    """针对各项检查函数的精细单测（含放过泄露必抓、脱敏包放行、音频与单实例、翻唱 E2E）。"""

    def test_ambient_prebaked_decode_no_hw_and_silent_waveout_interrupt(self):
        # 1) --no-audio-hw 路径：验证 5 轨预烘焙解码 + 无声卡/坏设备降级
        res_nohw = real_env_smoke.check_ambient_prebaked_and_waveout_audio(no_audio_hw=True)
        self.assertEqual(res_nohw.status, "PASS", msg=res_nohw.detail)
        self.assertEqual(res_nohw.metrics["waveout_hw_status"], "skipped_by_flag")
        self.assertTrue(res_nohw.metrics["degrade_ok"])
        self.assertEqual(len(res_nohw.metrics["track_decode_ms"]), 5)
        self.assertLess(res_nohw.metrics["max_decode_ms"], 60.0)
        for track, byte_len in res_nohw.metrics["track_pcm_bytes"].items():
            self.assertGreater(byte_len, 0, f"{track} PCM 字节数应大于 0")

        # 2) Windows 真机静音并发 waveOut 3 轮打断路径（全零样本，零听觉干扰）
        if os.name == "nt":
            res_hw = real_env_smoke.check_ambient_prebaked_and_waveout_audio(no_audio_hw=False)
            self.assertEqual(res_hw.status, "PASS", msg=res_hw.detail)
            self.assertEqual(res_hw.metrics["waveout_hw_status"], "passed")
            self.assertEqual(res_hw.metrics["waveout_interrupt_rounds"], 3)

    def test_diagnostic_bundle_privacy_rescan_catches_leaks_and_passes_clean_bundle(self):
        tokens = real_env_smoke._build_synthetic_privacy_tokens(ROOT)

        # 1) 构造故意放过泄露的坏 ZIP：必须精准抓出全部泄露类型
        with tempfile.TemporaryDirectory(prefix="miku_test_leaky_zip_") as td:
            leaky_zip = Path(td) / "leaky.zip"
            with zipfile.ZipFile(leaky_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("desktop_memory.sqlite3", b"SQLite format 3\x00" + tokens["memory_canary"].encode("utf-8"))
                zf.writestr("local_sing_dir.txt", tokens["fake_user_path"].encode("utf-8"))
                zf.writestr("dynamic_greetings.json", b'{"g": "hi"}')
                zf.writestr(
                    "runtime_log_tail.txt",
                    (
                        f"key={tokens['fake_sk']}\n"
                        f"enc={tokens['fake_dpapi']}\n"
                        f"user={tokens['fake_user_path']}\n"
                        f"repo={tokens['repo_abs']}\n"
                    ).encode("utf-8"),
                )
            findings = real_env_smoke.scan_diagnostic_zip_for_leaks(
                leaky_zip,
                forbidden_literals=(
                    tokens["fake_sk"],
                    tokens["fake_dpapi"],
                    tokens["fake_user_path"],
                    tokens["memory_canary"],
                ),
                username=tokens["username"],
                repo_root=ROOT,
            )
            joined = "\n".join(findings)
            self.assertIn("desktop_memory.sqlite3", joined)
            self.assertIn("local_sing_dir.txt", joined)
            self.assertIn("dynamic_greetings.json", joined)
            self.assertIn("sk-", joined)
            self.assertIn("dpapi", joined)
            self.assertIn("Users\\<username>", joined)
            self.assertIn("未脱敏源码绝对路径", joined)

        # 2) 真实脱敏导出包必须 100% 放行、0 泄露
        res_clean = real_env_smoke.check_diagnostic_bundle_privacy_rescan(repo_root=ROOT)
        self.assertEqual(res_clean.status, "PASS", msg=res_clean.detail)
        self.assertEqual(res_clean.metrics.get("leak_count"), 0)
        for bad_name in ("desktop_memory.sqlite3", "conversation_archive.sqlite3", "local_sing_dir.txt", "dynamic_greetings.json"):
            self.assertNotIn(bad_name, res_clean.metrics.get("zip_members", []))

    def test_single_instance_lock_and_clean_exit(self):
        res = real_env_smoke.check_single_instance_and_clean_exit(
            python_bin=Path(sys.executable),
            offscreen=True,
            repo_root=ROOT,
        )
        self.assertEqual(res.status, "PASS", msg=res.detail)
        self.assertTrue(res.metrics.get("first_acquired"))
        self.assertTrue(res.metrics.get("second_detected_running"))
        self.assertTrue(res.metrics.get("wake_handler_triggered"))
        self.assertTrue(res.metrics.get("reacquired_after_close"))
        self.assertEqual(res.metrics.get("residual_pids"), [])

    def test_missing_addon_graceful_degrade_offscreen(self):
        res = real_env_smoke.check_missing_addon_graceful_degrade(
            python_bin=Path(sys.executable),
            offscreen=True,
            repo_root=ROOT,
        )
        self.assertEqual(res.status, "PASS", msg=res.detail)
        self.assertFalse(res.metrics.get("painted_idle_exists"))
        self.assertTrue(res.metrics.get("pajama_idle_ok"))
        self.assertTrue(res.metrics.get("pajama_singing_ok"))
        self.assertEqual(len(res.metrics.get("festival_dress_cel_ok", [])), 6)

    def test_sing_lab_e2e_skipped_and_mock_loopback_health(self):
        # 1) 未启用 -> SKIPPED
        r_off = real_env_smoke.check_sing_lab_e2e(enabled=False)
        self.assertEqual(r_off.status, "SKIPPED")

        # 2) 启用但未给目录与环境变量 -> SKIPPED
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(real_env_smoke.SING_DIR_ENV_VAR, None)
            r_nodir = real_env_smoke.check_sing_lab_e2e(enabled=True, sing_dir="")
        self.assertEqual(r_nodir.status, "SKIPPED")

        # 3) 启用 + 显式不存在目录 -> FAIL
        r_missing = real_env_smoke.check_sing_lab_e2e(
            enabled=True,
            sing_dir=str(Path(tempfile.gettempdir()) / "nonexistent_miku_sing_dir_998877"),
        )
        self.assertEqual(r_missing.status, "FAIL")

        # 4) 启用 + 本地回环模拟 /health -> 生成 6s 合成 WAV 并 PASS
        class _HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    body = json.dumps({"ok": True, "status": "ready", "device": "cpu-smoke", "engine": "svc"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, _fmt, *_args):
                return

        server = HTTPServer(("127.0.0.1", 0), _HealthHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="miku_test_sing_dir_") as td:
                r_ok = real_env_smoke.check_sing_lab_e2e(
                    enabled=True,
                    sing_dir=td,
                    sing_url=f"http://127.0.0.1:{port}",
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

        self.assertEqual(r_ok.status, "PASS", msg=r_ok.detail)
        self.assertEqual(r_ok.metrics.get("synth_wav_duration_sec"), 6.0)
        self.assertTrue(r_ok.metrics.get("health_ok"))


class RealEnvSmokeCliEndToEndTests(unittest.TestCase):
    """端到端 CLI 执行测试：--python --offscreen --no-audio-hw 产出合法 JSON 报告并全绿。"""

    def test_cli_python_offscreen_no_audio_hw_e2e_produces_valid_json_report(self):
        with tempfile.TemporaryDirectory(prefix="miku_test_smoke_e2e_") as td:
            report_path = Path(td) / "real_smoke_report.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(TOOLS_DIR / "real_env_smoke.py"),
                    "--python",
                    "--python-bin",
                    sys.executable,
                    "--offscreen",
                    "--no-audio-hw",
                    "--report-json",
                    str(report_path),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            self.assertTrue(report_path.is_file(), f"未生成 JSON 报告: stdout={proc.stdout}\nstderr={proc.stderr}")
            report = json.loads(report_path.read_text(encoding="utf-8"))

            self.assertEqual(proc.returncode, 0, msg=f"CLI 退出码非 0:\n{proc.stdout}\n{proc.stderr}")
            self.assertTrue(report["ok"], msg=json.dumps(report, ensure_ascii=False, indent=2))
            self.assertEqual(report["mode"], "python")
            self.assertEqual(report["platform"], "offscreen")
            self.assertTrue(report["offscreen"])
            self.assertGreater(report["total_elapsed_ms"], 0.0)
            self.assertLess(report["total_elapsed_ms"], 60000.0)

            checks_by_name = {c["name"]: c for c in report["checks"]}
            self.assertEqual(tuple(c["name"] for c in report["checks"]), EXPECTED_CHECK_NAMES)
            for name in EXPECTED_CHECK_NAMES:
                entry = checks_by_name[name]
                self.assertIn("status", entry)
                self.assertIn("elapsed_ms", entry)
                self.assertIn("detail", entry)
                self.assertIn("metrics", entry)
                if name == "sing_lab_e2e":
                    self.assertEqual(entry["status"], "SKIPPED")
                else:
                    self.assertEqual(entry["status"], "PASS", msg=f"{name} 失败: {entry}")


if __name__ == "__main__":
    unittest.main()

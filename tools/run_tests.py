"""MikuDesktop 纯标准库多进程分片并行测试执行器。

特性：
  - 基于 concurrent.futures.ProcessPoolExecutor 按测试文件分片并行执行 unittest；
  - 采用常驻 worker 进程池复用 Python/PySide6 运行时（消除 80+ 次重复冷启动），
    每个 worker 拥有独立隔离临时目录、环境变量快照恢复与 Qt 顶层窗口清理；
  - 采用 LPT（最长耗时优先）降序调度：优先使用本地历史耗时缓存，冷启动按内置权重与文件体积降序；
  - 自动注入 QT_QPA_PLATFORM=offscreen、-B 无 .pyc；
  - 汇总总用例数、跳过数、失败/错误详情、Top 10 最慢测试文件榜单与总墙钟耗时。
"""
from __future__ import annotations

import argparse
import atexit
from concurrent.futures import ProcessPoolExecutor, as_completed
import contextlib
import fnmatch
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
import unittest


ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tests"
TIMING_CACHE_PATH = Path(tempfile.gettempdir()) / "miku_desktop_test_timings.json"

# --fast 模式跳过的耗时重型像素视觉回归 / 大集成测试文件，实现数秒内快速反馈
FAST_SKIP_FILES = frozenset({
    "test_ui.py",
    "test_wave3_ai_and_stickers.py",
    "test_activity_modes.py",
    "test_pajama_skin.py",
    "test_seasonal.py",
    "test_preview.py",
    "test_motion.py",
    "test_screen_edge.py",
    "test_touch_ui.py",
    "test_improvements_and_features.py",
    "test_festival_ui.py",
    "test_painted_idle_festival.py",
    "test_chat_delivery.py",
    "test_edge_autonomy.py",
    "test_sleep_schedule_ui.py",
    "test_rig.py",
    "test_day_fufu_art.py",
    "test_touch_rig.py",
    "test_touch_motion.py",
    "test_touch_preview.py",
    "test_wave1_main_lifecycle.py",
    "test_wave2_physics_and_render.py",
    "test_wave2_pajama_stream.py",
})

# 冷启动（无历史耗时缓存）时的 LPT 初始权重（秒），确保重文件 t=0 优先调度消除长尾
COLD_WEIGHT_HINTS = {
    "test_r2_wave4_perf_and_boot.py": 11.4,
    "test_ui.py": 11.0,
    "test_pajama_skin.py": 10.5,
    "test_motion.py": 9.5,
    "test_preview.py": 9.2,
    "test_wave5_build_and_release.py": 8.7,
    "test_screen_edge.py": 8.2,
    "test_r2_wave2_ai_and_offline.py": 7.6,
    "test_activity_modes.py": 7.2,
    "test_festival_ui.py": 6.6,
    "test_touch_ui.py": 6.4,
    "test_edge_autonomy.py": 6.0,
    "test_painted_idle_festival.py": 5.8,
    "test_improvements_and_features.py": 5.5,
    "test_rig.py": 5.4,
    "test_sleep_schedule_ui.py": 5.2,
    "test_wave4_architecture_and_fps.py": 5.0,
    "test_archive_search.py": 4.8,
    "test_r2_wave2_ux_and_vision.py": 4.6,
    "test_r2_wave3_rituals_and_polish.py": 4.6,
    "test_chat_delivery.py": 4.5,
    "test_r2_wave1_concurrency.py": 4.3,
    "test_day_fufu_art.py": 4.1,
    "test_wave3_music_and_ambient.py": 4.0,
    "test_idle_choreography.py": 3.9,
    "test_wave4_ux_and_onboarding.py": 3.7,
    "test_wave1_main_lifecycle.py": 3.5,
    "test_wave2_pajama_stream.py": 3.5,
    "test_touch_motion.py": 3.5,
    "test_touch_rig.py": 3.5,
    "test_r2_wave1_ui_fixes.py": 3.5,
    "test_idle_events.py": 3.3,
    "test_wave3_ai_and_stickers.py": 3.2,
    "test_bridge.py": 3.1,
    "test_r2_wave1_state_and_storage.py": 3.0,
}

# 需要完全干净 Python 进程（如冷导入检查 / 全局模块隔离）的文件走独立子进程
ISOLATED_SUBPROCESS_FILES: frozenset[str] = frozenset({
    "test_wave4_architecture_and_fps.py",
})

_RESULT_MARKER = "__MIKU_TEST_JSON__:"
_WORKER_TEMP: tempfile.TemporaryDirectory | None = None
_WORKER_ROOT: Path | None = None
_WORKER_TESTS_DIR: Path | None = None

_CHILD_SNIPPET = r"""
import io, json, os, sys, time, traceback, unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
test_path = Path(sys.argv[1]).resolve()
root_dir = Path(sys.argv[2]).resolve()
tests_dir = test_path.parent

for p in (str(tests_dir), str(root_dir)):
    if p not in sys.path:
        sys.path.insert(0, p)

t0 = time.perf_counter()
loader = unittest.TestLoader()
stream = io.StringIO()
try:
    suite = loader.discover(start_dir=str(tests_dir), pattern=test_path.name)
    runner = unittest.TextTestRunner(stream=stream, verbosity=1)
    result = runner.run(suite)
    elapsed = time.perf_counter() - t0
    payload = {
        "file": test_path.name,
        "tests": result.testsRun,
        "skipped": len(result.skipped),
        "failures": [{"test": str(t), "trace": tb} for t, tb in result.failures],
        "errors": [{"test": str(t), "trace": tb} for t, tb in result.errors],
        "elapsed": elapsed,
        "ok": result.wasSuccessful(),
    }
except BaseException:
    payload = {
        "file": test_path.name,
        "tests": 0,
        "skipped": 0,
        "failures": [],
        "errors": [{"test": test_path.name, "trace": traceback.format_exc()}],
        "elapsed": time.perf_counter() - t0,
        "ok": False,
    }

print("__MIKU_TEST_JSON__:" + json.dumps(payload, ensure_ascii=False))
sys.exit(0 if payload["ok"] else 1)
"""


def _load_timing_cache(path: Path) -> dict[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_timing_cache(path: Path, timings: dict[str, float]) -> None:
    try:
        existing = _load_timing_cache(path)
        existing.update(timings)
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _cleanup_worker_temp() -> None:
    global _WORKER_TEMP
    if _WORKER_TEMP is not None:
        try:
            _WORKER_TEMP.cleanup()
        except OSError:
            pass
        _WORKER_TEMP = None


def _worker_init(root_str: str, tests_dir_str: str) -> None:
    """初始化常驻进程池 worker：注入无头 Qt、禁写 .pyc 与进程级隔离临时目录。"""
    global _WORKER_TEMP, _WORKER_ROOT, _WORKER_TESTS_DIR
    sys.dont_write_bytecode = True
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONUTF8"] = "1"

    _WORKER_ROOT = Path(root_str)
    _WORKER_TESTS_DIR = Path(tests_dir_str)
    _WORKER_TEMP = tempfile.TemporaryDirectory(prefix=f"miku-worker-{os.getpid()}-")
    atexit.register(_cleanup_worker_temp)

    iso_tmp = _WORKER_TEMP.name
    os.environ["TEMP"] = iso_tmp
    os.environ["TMP"] = iso_tmp
    os.environ["TMPDIR"] = iso_tmp
    os.environ["XDG_CACHE_HOME"] = iso_tmp
    tempfile.tempdir = iso_tmp

    os.chdir(root_str)
    for p in (tests_dir_str, root_str):
        if p not in sys.path:
            sys.path.insert(0, p)

    # 在常驻 worker 中预热并固定 chat_panel（保护 Qt RCC 资源缓冲不被 patch.dict(sys.modules) 驱逐引发访问冲突）
    # 与 qq_music_monitor（避免 TrackInfo.sampled_at 在 mock 时钟上下文中首次导入时固化假时钟）
    for mod_name in ("chat_panel", "qq_music_monitor"):
        try:
            __import__(mod_name)
        except Exception:
            pass


def _cleanup_qt_after_file() -> None:
    """在复用 worker 运行完单个测试文件后清理残留顶层 Qt 窗口，防止状态与焦点串扰。"""
    qt_widgets = sys.modules.get("PySide6.QtWidgets")
    if qt_widgets is None:
        return
    app = qt_widgets.QApplication.instance()
    if app is None:
        return
    app.setQuitOnLastWindowClosed(False)
    for widget in list(app.topLevelWidgets()):
        try:
            widget.hide()
            widget.close()
            widget.deleteLater()
        except RuntimeError:
            pass
    app.processEvents()
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None:
        app.sendPostedEvents(None, qt_core.QEvent.DeferredDelete)
        app.processEvents()


def _run_in_subprocess(test_file: Path, root_str: str, timeout_sec: int) -> dict:
    """在完全独立子进程中执行单个测试文件（供隔离模式或特殊文件使用）。"""
    wall_t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"miku-sub-{test_file.stem}-") as iso_tmp:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUTF8"] = "1"
        env["TEMP"] = iso_tmp
        env["TMP"] = iso_tmp
        env["TMPDIR"] = iso_tmp
        env["XDG_CACHE_HOME"] = iso_tmp
        extra_py = os.pathsep.join((root_str, str(test_file.parent)))
        env["PYTHONPATH"] = f"{extra_py}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else extra_py

        cmd = [sys.executable, "-B", "-c", _CHILD_SNIPPET, str(test_file), root_str]
        try:
            proc = subprocess.run(
                cmd,
                cwd=root_str,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            wall = time.perf_counter() - wall_t0
            return {
                "file": test_file.name,
                "tests": 0,
                "skipped": 0,
                "failures": [],
                "errors": [{"test": test_file.name, "trace": f"测试文件超时（>{timeout_sec}s）"}],
                "elapsed": wall,
                "wall": wall,
                "ok": False,
            }

    wall = time.perf_counter() - wall_t0
    payload = None
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(_RESULT_MARKER):
            try:
                payload = json.loads(line[len(_RESULT_MARKER):])
                break
            except ValueError:
                pass
    if payload is None:
        detail = (proc.stderr or proc.stdout or f"子进程异常退出，returncode={proc.returncode}").strip()
        return {
            "file": test_file.name,
            "tests": 0,
            "skipped": 0,
            "failures": [],
            "errors": [{"test": test_file.name, "trace": detail}],
            "elapsed": wall,
            "wall": wall,
            "ok": False,
        }
    payload["wall"] = wall
    if proc.returncode != 0 and payload.get("ok"):
        payload["ok"] = False
        payload.setdefault("errors", []).append({
            "test": test_file.name,
            "trace": f"子进程非零退出码 {proc.returncode}\n{proc.stderr.strip()}",
        })
    return payload


def _run_test_file_worker(task: tuple[str, str, int, bool]) -> dict:
    """进程池 worker 入口：复用常驻 Python/PySide6 运行时执行单文件 unittest，并为每文件提供独立临时目录。"""
    test_file_str, root_str, timeout_sec, force_subprocess = task
    test_file = Path(test_file_str)
    if force_subprocess or test_file.name in ISOLATED_SUBPROCESS_FILES:
        return _run_in_subprocess(test_file, root_str, timeout_sec)

    if _WORKER_ROOT is None:
        _worker_init(root_str, str(test_file.parent))

    wall_t0 = time.perf_counter()
    env_backup = os.environ.copy()
    cwd_backup = os.getcwd()
    prev_tempdir = tempfile.tempdir

    with tempfile.TemporaryDirectory(prefix=f"miku-f-{test_file.stem}-", dir=prev_tempdir) as file_tmp:
        os.environ["TEMP"] = file_tmp
        os.environ["TMP"] = file_tmp
        os.environ["TMPDIR"] = file_tmp
        tempfile.tempdir = file_tmp
        stream = io.StringIO()
        captured_out = io.StringIO()
        captured_err = io.StringIO()
        try:
            with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
                loader = unittest.TestLoader()
                try:
                    suite = loader.loadTestsFromName(test_file.stem)
                except Exception:
                    suite = loader.discover(start_dir=str(test_file.parent), pattern=test_file.name)
                runner = unittest.TextTestRunner(stream=stream, verbosity=1)
                result = runner.run(suite)
            elapsed = time.perf_counter() - wall_t0
            payload = {
                "file": test_file.name,
                "tests": result.testsRun,
                "skipped": len(result.skipped),
                "failures": [{"test": str(t), "trace": tb} for t, tb in result.failures],
                "errors": [{"test": str(t), "trace": tb} for t, tb in result.errors],
                "elapsed": elapsed,
                "wall": elapsed,
                "ok": result.wasSuccessful(),
            }
        except BaseException:
            elapsed = time.perf_counter() - wall_t0
            payload = {
                "file": test_file.name,
                "tests": 0,
                "skipped": 0,
                "failures": [],
                "errors": [{"test": test_file.name, "trace": traceback.format_exc()}],
                "elapsed": elapsed,
                "wall": elapsed,
                "ok": False,
            }
        finally:
            _cleanup_qt_after_file()
            os.chdir(cwd_backup)
            tempfile.tempdir = prev_tempdir
            # 恢复环境变量快照，避免单个测试污染后续测试
            os.environ.clear()
            os.environ.update(env_backup)

    payload["wall"] = time.perf_counter() - wall_t0
    return payload


def discover_test_files(
    tests_dir: Path,
    pattern: str = "test_*.py",
    *,
    fast: bool = False,
    excludes: tuple[str, ...] = (),
) -> tuple[list[Path], list[str]]:
    patterns = [p.strip() for p in pattern.split(",") if p.strip()] or ["test_*.py"]
    exclude_set = set(excludes)
    selected: list[Path] = []
    skipped_fast: list[str] = []

    for path in sorted(tests_dir.iterdir()):
        if not path.is_file() or not path.name.endswith(".py"):
            continue
        if not any(fnmatch.fnmatch(path.name, pat) for pat in patterns):
            continue
        if path.name in exclude_set:
            continue
        if fast and path.name in FAST_SKIP_FILES:
            skipped_fast.append(path.name)
            continue
        selected.append(path)
    return selected, skipped_fast


def sort_lpt(files: list[Path], timings: dict[str, float]) -> list[Path]:
    """按 LPT（最长耗时优先）降序排列，防止重文件落到调度尾部形成长尾。"""
    def weight(path: Path) -> tuple[float, int, str]:
        if path.name in timings:
            return (timings[path.name], path.stat().st_size, path.name)
        hint = COLD_WEIGHT_HINTS.get(path.name, 0.0)
        size = path.stat().st_size
        return (hint if hint > 0 else size / 4096.0, size, path.name)

    return sorted(files, key=weight, reverse=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_workers = min(8, max(4, (os.cpu_count() or 4) // 2))
    parser = argparse.ArgumentParser(
        description="MikuDesktop 多进程分片并行测试执行器（纯标准库，支持 LPT 调度与隔离临时目录）",
    )
    parser.add_argument(
        "--workers", "-j",
        type=int,
        default=default_workers,
        help=f"并行进程数（默认 {default_workers}）",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="快速模式：跳过重型像素视觉回归测试文件，数秒内快速反馈",
    )
    parser.add_argument(
        "--pattern", "-p",
        default="test_*.py",
        help="测试文件匹配通配符，多个模式可用逗号分隔（默认 test_*.py）",
    )
    parser.add_argument(
        "--exclude", "-x",
        action="append",
        default=[],
        help="排除指定测试文件名（可重复指定）",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="逐文件输出执行结果与耗时",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="单测试文件超时秒数（仅子进程隔离模式生效，默认 120）",
    )
    parser.add_argument(
        "--subprocess",
        action="store_true",
        help="强制每个测试文件单独起隔离子进程（更慢但完全隔离 sys.modules）",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="忽略且不更新历史耗时 LPT 缓存",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    sys.dont_write_bytecode = True
    args = parse_args(argv)
    workers = max(1, int(args.workers))
    files, skipped_fast = discover_test_files(
        TESTS_DIR,
        pattern=args.pattern,
        fast=args.fast,
        excludes=tuple(args.exclude),
    )
    if not files:
        print(f"[run_tests] 未找到匹配 '{args.pattern}' 的测试文件。")
        return 1

    timings = {} if args.no_cache else _load_timing_cache(TIMING_CACHE_PATH)
    ordered = sort_lpt(files, timings)
    actual_workers = min(workers, len(ordered))

    mode_label = "快速模式 (--fast)" if args.fast else "全量模式"
    print(
        f"[run_tests] {mode_label} | 文件数: {len(ordered)} | 并发进程: {actual_workers}"
        + (f" | --fast 跳过重文件: {len(skipped_fast)}" if skipped_fast else ""),
        flush=True,
    )

    t_start = time.perf_counter()
    results: list[dict] = []
    tasks = [(str(path), str(ROOT), int(args.timeout), bool(args.subprocess)) for path in ordered]

    if actual_workers == 1:
        _worker_init(str(ROOT), str(TESTS_DIR))
        for task in tasks:
            res = _run_test_file_worker(task)
            results.append(res)
            if args.verbose or not res["ok"]:
                status = "OK" if res["ok"] else "FAIL"
                print(
                    f"  [{status:4s}] {res['wall']:6.2f}s  ({res['tests']:3d} tests"
                    f"{', ' + str(res['skipped']) + ' skip' if res['skipped'] else ''})  {res['file']}",
                    flush=True,
                )
    else:
        with ProcessPoolExecutor(
            max_workers=actual_workers,
            initializer=_worker_init,
            initargs=(str(ROOT), str(TESTS_DIR)),
        ) as pool:
            future_map = {pool.submit(_run_test_file_worker, task): task[0] for task in tasks}
            for fut in as_completed(future_map):
                res = fut.result()
                results.append(res)
                if args.verbose or not res["ok"]:
                    status = "OK" if res["ok"] else "FAIL"
                    print(
                        f"  [{status:4s}] {res['wall']:6.2f}s  ({res['tests']:3d} tests"
                        f"{', ' + str(res['skipped']) + ' skip' if res['skipped'] else ''})  {res['file']}",
                        flush=True,
                    )

    wall_total = time.perf_counter() - t_start

    total_tests = sum(r["tests"] for r in results)
    total_skipped = sum(r["skipped"] for r in results)
    total_failures = sum(len(r["failures"]) for r in results)
    total_errors = sum(len(r["errors"]) for r in results)
    cpu_sum = sum(r["wall"] for r in results)
    failed_files = [r for r in results if not r["ok"]]

    if not args.no_cache:
        ok_timings = {r["file"]: round(r["wall"], 3) for r in results if r["ok"]}
        if ok_timings:
            _save_timing_cache(TIMING_CACHE_PATH, ok_timings)

    if failed_files:
        print("\n" + "=" * 72)
        print("失败 / 错误详情：")
        print("=" * 72)
        for r in sorted(failed_files, key=lambda x: x["file"]):
            for kind, items in (("FAIL", r["failures"]), ("ERROR", r["errors"])):
                for item in items:
                    print(f"\n[{kind}] {r['file']} :: {item['test']}")
                    print(item["trace"].rstrip())

    print("\n" + "-" * 72)
    print("Top 10 最慢测试文件：")
    for rank, r in enumerate(sorted(results, key=lambda x: x["wall"], reverse=True)[:10], start=1):
        flag = "OK" if r["ok"] else "FAIL"
        print(
            f"  {rank:2d}. {r['wall']:6.2f}s  (内测 {r['elapsed']:5.2f}s | {r['tests']:3d} tests | {flag})  {r['file']}"
        )

    speedup = cpu_sum / wall_total if wall_total > 0 else 1.0
    verdict = "PASS" if not failed_files else "FAILED"
    print("-" * 72)
    print(
        f"[{verdict}] 文件: {len(results)} | 用例: {total_tests} | "
        f"跳过: {total_skipped} | 失败: {total_failures} | 错误: {total_errors}"
    )
    print(
        f"总墙钟耗时: {wall_total:.2f}s | 子任务累计耗时: {cpu_sum:.2f}s | 并行加速比: {speedup:.2f}x"
    )
    return 0 if not failed_files else 1


if __name__ == "__main__":
    raise SystemExit(main())

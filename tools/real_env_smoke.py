# -*- coding: utf-8 -*-
"""MikuDesktop 真机 60 秒黑盒冒烟验收脚本（A5）。

设计铁律：
1. 默认走真实 Windows 桌面图形平台（非 offscreen），仅当显式传入 ``--offscreen`` 时才设置
   ``QT_QPA_PLATFORM=offscreen``；
2. 全部验收项均在 ``tempfile.TemporaryDirectory(prefix="miku_real_smoke_")`` 隔离目录运行，
   绝不读取或写入工作区真实 ``data/`` 目录，也不修改仓库任何文件；
3. 零个人路径/密钥硬编码，可安全纳入源码与发布隐私审计；
4. 输出清晰中文汇总表与可选结构化 JSON 报告（``--report-json``）。
"""
from __future__ import annotations

import argparse
from array import array
from contextlib import closing
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any
import wave
import zipfile


REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SMOKE_JSON_PREFIX = "MIKU_SMOKE_JSON:"
AMBIENT_TRACK_NAMES = ("rain", "wind", "study", "fireplace", "night")
FESTIVAL_KEYS = (
    "new_year",
    "lantern_festival",
    "dragon_boat",
    "mid_autumn",
    "halloween",
    "christmas",
)
DEFAULT_SING_URL = "http://127.0.0.1:9882"
SING_DIR_ENV_VAR = "_".join(("MIKU", "SING", "LAB", "DIR"))
DEFAULT_SUBPROCESS_TIMEOUT = 45.0
COLD_IMPORT_TARGET_MS = 500.0
COLD_IMPORT_FAIL_MS = 3000.0
AMBIENT_DECODE_TARGET_MS = 30.0
AMBIENT_DECODE_FAIL_MS = 60.0

FORBIDDEN_DIAG_EXTS = (".sqlite3", ".sqlite", ".db")
FORBIDDEN_DIAG_BASENAMES = frozenset(
    {
        "local_sing_dir.txt",
        "dynamic_greetings.json",
        "settings.json",
        "desktop_memory.sqlite3",
        "conversation_archive.sqlite3",
    }
)


@dataclass
class CheckResult:
    """单项验收结果结构。"""

    name: str
    status: str  # "PASS" | "FAIL" | "SKIPPED"
    elapsed_ms: float
    detail: str
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_python_executable(repo_root: Path | None = None) -> Path:
    """优先解析仓库内 .venv Python，否则回退当前 sys.executable。"""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return venv_py
    venv_posix = root / ".venv" / "bin" / "python"
    if venv_posix.is_file():
        return venv_posix
    return Path(sys.executable)


def build_subprocess_env(*, offscreen: bool = False, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """构造子进程环境变量。

    重要红线：默认（offscreen=False）绝不注入 QT_QPA_PLATFORM=offscreen，若父环境残留
    offscreen 则主动清除以确保走真实 Windows 桌面平台；仅在显式 ``--offscreen`` 时开启。
    """
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if offscreen:
        env["QT_QPA_PLATFORM"] = "offscreen"
    else:
        if str(env.get("QT_QPA_PLATFORM", "")).strip().lower() == "offscreen":
            env.pop("QT_QPA_PLATFORM", None)
    return env


def _parse_smoke_json_stdout(stdout: str) -> dict[str, Any] | None:
    """从子进程标准输出尾部解析带哨兵前缀或纯 JSON 负载。"""
    for line in reversed((stdout or "").splitlines()):
        text = line.strip()
        if not text:
            continue
        if text.startswith(SMOKE_JSON_PREFIX):
            raw = text[len(SMOKE_JSON_PREFIX) :].strip()
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return None


def _is_process_alive_windows(pid: int) -> bool:
    """检查指定 PID 在 Windows 下是否仍然存活（纯 ctypes，只读）。"""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return int(exit_code.value) == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _find_child_pids_windows(parent_pid: int) -> list[int]:
    """枚举当前仍存活且父 PID 等于 parent_pid 的子进程列表（只读 Toolhelp32 快照）。"""
    if os.name != "nt" or parent_pid <= 0:
        return []
    TH32CS_SNAPPROCESS = 0x00000002
    MAX_PATH = 260

    class _PE32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    invalid = ctypes.c_void_p(-1).value
    if not snap or snap == invalid or snap == -1:
        return []
    children: list[int] = []
    entry = _PE32W()
    entry.dwSize = ctypes.sizeof(_PE32W)
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if int(entry.th32ParentProcessID) == int(parent_pid) and int(entry.th32ProcessID) != int(parent_pid):
                children.append(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return children


def _wait_pids_exited(pids: list[int], timeout_sec: float = 2.5) -> list[int]:
    """在宽限窗口内等待全部指定 PID（及其子进程）彻底退出，返回残留 PID 列表。"""
    deadline = time.monotonic() + max(0.2, float(timeout_sec))
    watched = [int(p) for p in pids if int(p) > 0]
    while True:
        alive: list[int] = []
        for pid in watched:
            if _is_process_alive_windows(pid):
                alive.append(pid)
            for child in _find_child_pids_windows(pid):
                if child not in alive and _is_process_alive_windows(child):
                    alive.append(child)
        if not alive or time.monotonic() >= deadline:
            return alive
        time.sleep(0.05)


def _resolve_assets_root(exe_path: Path | None = None, repo_root: Path | None = None) -> Path:
    """优先解析 EXE 邻近 assets 目录（含 _internal/assets），否则回退仓库 assets 目录。"""
    if exe_path is not None:
        exe_dir = Path(exe_path).resolve().parent
        for cand in (exe_dir / "assets", exe_dir / "_internal" / "assets"):
            if cand.is_dir():
                return cand
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    return root / "assets"


# =============================================================================
# 1. 冷启动与真实多屏/HiDPI 几何红线检查
# =============================================================================

_PYTHON_COLD_UI_PROBE = r"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

repo_root = Path(sys.argv[1]).resolve()
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

t_imp0 = time.perf_counter()
import main
cold_import_ms = round((time.perf_counter() - t_imp0) * 1000.0, 2)

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QApplication, QScrollArea

from codex import VOLUMES, VOLUME_ENCOUNTER, VOLUME_GLIMMER, VOLUME_LOT, VOLUME_TERM
from codex_ui import CodexDialog
from desktop_memory import DesktopMemory
from memory_journal import JournalPage

app = QApplication(sys.argv[:1])
app.setApplicationName("MikuDesktopSmoke")
app.setQuitOnLastWindowClosed(False)
app.setStyle("Fusion")
app.setStyleSheet(main.STYLE)
app.setFont(QFont("Microsoft YaHei UI", 10))

platform_name = str(app.platformName() or "")
primary = app.primaryScreen()
dpr = float(primary.devicePixelRatio()) if primary is not None else 1.0
avail = primary.availableGeometry() if primary is not None else None
avail_rect = [avail.x(), avail.y(), avail.width(), avail.height()] if avail is not None else [0, 0, 1920, 1080]
screen_count = len(app.screens())

def pump(rounds=4):
    for _ in range(rounds):
        app.processEvents()
        time.sleep(0.01)

issues = []
metrics = {
    "cold_import_ms": cold_import_ms,
    "cold_import_under_500ms": cold_import_ms < 500.0,
    "qt_platform": platform_name,
    "device_pixel_ratio": dpr,
    "available_geometry": avail_rect,
    "screen_count": screen_count,
}

with tempfile.TemporaryDirectory(prefix="miku_real_smoke_ui_") as td:
    data_dir = Path(td)
    t_ctrl0 = time.perf_counter()
    args = SimpleNamespace(
        data_dir=data_dir,
        offline=True,
        smoke_test=True,
        show_panel=False,
    )
    controller = main.Controller(app, args)
    metrics["controller_init_ms"] = round((time.perf_counter() - t_ctrl0) * 1000.0, 2)
    controller.tick_timer.stop()
    controller.pet.timer.stop()

    journal_page = None
    codex_dlg = None
    try:
        # 1) 设置页「常用精简」视图与 Tab 0-4 在 450x580 零水平溢出
        p = controller.panel
        p.tabs.setCurrentIndex(1)
        p.resize(450, 580)
        p.show()
        pump()

        p.set_settings_view_mode("simple", persist=False)
        pump()
        simple_hmax = int(p.simple_settings_view.scroll_area.horizontalScrollBar().maximum())
        metrics["settings_simple_450x580_hmax"] = simple_hmax
        if simple_hmax > 0:
            issues.append(f"设置页常用精简 450x580 水平溢出 hmax={simple_hmax}")

        # 展开 TTS/ASR API 表单态核验全部 5 页签零水平溢出
        tts_api_idx = p.tts_mode.findData("api")
        if tts_api_idx >= 0:
            p.tts_mode.setCurrentIndex(tts_api_idx)
        asr_api_idx = p.asr_mode.findData("api")
        if asr_api_idx >= 0:
            p.asr_mode.setCurrentIndex(asr_api_idx)
        tab_hmax = {}
        tab_count = p.settings_tabs.count()
        for idx in range(tab_count):
            p.settings_tabs.setCurrentIndex(idx)
            pump()
            scroll = p.settings_tabs.widget(idx)
            if isinstance(scroll, QScrollArea):
                hmax = int(scroll.horizontalScrollBar().maximum())
                tab_hmax[str(idx)] = hmax
                if hmax > 0:
                    issues.append(f"设置页 Tab {idx} 在 450x580 水平溢出 hmax={hmax}")
            else:
                issues.append(f"设置页 Tab {idx} 非 QScrollArea")
        metrics["settings_tabs_450x580_hmax"] = tab_hmax

        # 2) 设置页 Tab 2 在 490x690 零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        pump()
        tab2_scroll = p.settings_tabs.widget(2)
        tab2_vmax = int(tab2_scroll.verticalScrollBar().maximum()) if isinstance(tab2_scroll, QScrollArea) else -1
        metrics["settings_tab2_490x690_vmax"] = tab2_vmax
        if tab2_vmax != 0:
            issues.append(f"设置页 Tab 2 在 490x690 垂直溢出 vmax={tab2_vmax}")
        p.hide()

        # 3) 记忆手账页在 440x470 零水平溢出
        mem = DesktopMemory(data_dir, "")
        mem.remember("真机验收手账样本：窗外微风拂过青绿叶梢。", controller.local_now())
        journal_page = JournalPage(controller.journal_tracker)
        journal_page.resize(440, 470)
        journal_page.show()
        pump(6)
        j_hmax = int(journal_page.scroll_area.horizontalScrollBar().maximum())
        metrics["journal_440x470_hmax"] = j_hmax
        if j_hmax > 0:
            issues.append(f"记忆手账 440x470 水平溢出 hmax={j_hmax}")
        codex_r = journal_page.codex_button.mapTo(journal_page, QPoint(journal_page.codex_button.width(), 0)).x()
        letter_l = journal_page.weekly_letter_button.mapTo(journal_page, QPoint(0, 0)).x()
        letter_r = journal_page.weekly_letter_button.mapTo(journal_page, QPoint(journal_page.weekly_letter_button.width(), 0)).x()
        add_r = journal_page.add_button.mapTo(journal_page, QPoint(journal_page.add_button.width(), 0)).x()
        metrics["journal_440x470_edges"] = {
            "width": journal_page.width(),
            "codex_right": codex_r,
            "letter_left": letter_l,
            "letter_right": letter_r,
            "add_right": add_r,
        }
        if codex_r > letter_l:
            issues.append(f"记忆手账 440x470 封面按钮重叠 codex_r={codex_r} > letter_l={letter_l}")
        if letter_r > journal_page.width():
            issues.append(f"记忆手账 440x470 周记按钮右溢出 letter_r={letter_r} > w={journal_page.width()}")
        if add_r > journal_page.width():
            issues.append(f"记忆手账 440x470 记一笔按钮右溢出 add_r={add_r} > w={journal_page.width()}")
        journal_page.hide()

        # 4) 花间图鉴 4 卷（花笺 / 节气 / 礼遇 / 微光）在 540x620 零截断零水平溢出
        codex_dlg = CodexDialog(data_dir, memory=mem, auto_backfill=False, local_now=controller.local_now)
        codex_dlg.present()
        codex_dlg.resize(540, 620)
        pump(6)
        expected_prefixes = {
            VOLUME_LOT: "花笺 (",
            VOLUME_TERM: "节气 (",
            VOLUME_ENCOUNTER: "礼遇 (",
            VOLUME_GLIMMER: "微光 (",
        }
        codex_hmax = {}
        for vol in VOLUMES:
            codex_dlg.switch_volume(vol)
            pump()
            hmax = int(codex_dlg.scroll_area.horizontalScrollBar().maximum())
            codex_hmax[vol] = hmax
            if hmax > 0:
                issues.append(f"花间图鉴 {vol} 卷在 540x620 水平溢出 hmax={hmax}")
            prev_right = -1
            y_centers = set()
            for v_key in VOLUMES:
                btn = codex_dlg.volume_buttons[v_key]
                txt = btn.text()
                if not txt.startswith(expected_prefixes[v_key]):
                    issues.append(f"花间图鉴按钮文案异常: {v_key} -> {txt!r}")
                fm = QFontMetrics(btn.font())
                text_w = fm.horizontalAdvance(txt)
                if btn.width() < text_w + 12:
                    issues.append(f"花间图鉴按钮 {txt!r} 宽度 {btn.width()} 小于文本宽+12 ({text_w + 12})")
                geo = btn.geometry()
                if geo.left() <= prev_right:
                    issues.append(f"花间图鉴书签按钮水平重叠: {v_key}")
                if geo.right() > codex_dlg.width() - 8:
                    issues.append(f"花间图鉴书签按钮右溢出: {v_key} right={geo.right()} > {codex_dlg.width() - 8}")
                prev_right = geo.right()
                y_centers.add(geo.center().y())
            if len(y_centers) != 1:
                issues.append(f"花间图鉴 4 卷胶囊未共处同一行: y_centers={sorted(y_centers)}")
            # 抽查图鉴卡片无两两重叠
            rects = [t.geometry() for t in codex_dlg.tiles]
            for i in range(len(rects)):
                for j in range(i + 1, len(rects)):
                    if rects[i].intersects(rects[j]):
                        issues.append(f"花间图鉴 {vol} 卷卡片 {i} 与 {j} 重叠")
                        break
        metrics["codex_540x620_hmax"] = codex_hmax
        codex_dlg.close()
    finally:
        if codex_dlg is not None:
            codex_dlg.hide()
            codex_dlg.deleteLater()
        if journal_page is not None:
            journal_page.hide()
            journal_page.deleteLater()
        controller.shutdown()
        for w in (
            controller.pet.bubble,
            controller.pet,
            controller.panel,
            controller.menu,
            controller.action_picker,
            controller.motion_preview,
            controller.focus_dialog,
            getattr(controller, "focus_ambient_popover", None),
        ):
            if w is not None:
                w.hide()
                w.deleteLater()
        controller.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()

payload = {"ok": len(issues) == 0, "issues": issues, "metrics": metrics}
print("MIKU_SMOKE_JSON:" + json.dumps(payload, ensure_ascii=False), flush=True)
sys.exit(0 if not issues else 2)
"""


def _parse_first_frame_metric(
    stdout: str,
    *,
    parsed_json: dict[str, Any] | None = None,
    summary_path: Path | None = None,
) -> float | None:
    """按 JSON 负载 -> [METRIC] 文本行 -> smoke_summary.json 优先级提取 first_frame_ms。"""
    if isinstance(parsed_json, dict) and parsed_json.get("first_frame_ms") is not None:
        try:
            return round(float(parsed_json["first_frame_ms"]), 2)
        except (TypeError, ValueError):
            pass
    m = re.search(r"\[METRIC\]\s*first_frame_ms\s*=\s*([0-9]+(?:\.[0-9]+)?)", stdout or "")
    if m is not None:
        try:
            return round(float(m.group(1)), 2)
        except ValueError:
            pass
    if summary_path is not None and summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(summary, dict) and summary.get("first_frame_ms") is not None:
                return round(float(summary["first_frame_ms"]), 2)
        except (OSError, ValueError, TypeError):
            pass
    return None


def _run_first_frame_bench_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    spawned_pids: list[int] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """运行 --bench-first-frame 子进程，返回结构化首帧指标与可选错误描述。"""
    t_wall0 = time.perf_counter()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if spawned_pids is not None:
            spawned_pids.append(int(proc.pid))
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return {}, f"首帧基准子进程超时（>{timeout:.0f}s）"
    except OSError as exc:
        return {}, f"无法启动首帧基准子进程: {type(exc).__name__}: {exc}"

    wall_ms = round((time.perf_counter() - t_wall0) * 1000.0, 2)
    parsed = _parse_smoke_json_stdout(stdout)
    ff_ms = _parse_first_frame_metric(stdout, parsed_json=parsed)
    info: dict[str, Any] = {
        "wall_ms": wall_ms,
        "returncode": int(proc.returncode),
        "first_frame_ms": ff_ms,
    }
    if isinstance(parsed, dict):
        if "panel_materialized" in parsed:
            info["panel_materialized"] = bool(parsed["panel_materialized"])
        if "ui_theme_deferred" in parsed:
            info["ui_theme_deferred"] = bool(parsed["ui_theme_deferred"])
        if "first_frame_rendered" in parsed:
            info["first_frame_rendered"] = bool(parsed["first_frame_rendered"])
    if proc.returncode != 0:
        return info, f"--bench-first-frame 非零退出 rc={proc.returncode}: {stderr.strip()[:200]}"
    if ff_ms is None:
        return info, f"--bench-first-frame 未产出 first_frame_ms 指标: {stdout.strip()[:180]}"
    return info, None


def check_cold_start_and_hidpi_geometry(
    *,
    mode: str = "python",
    python_bin: Path | None = None,
    exe_path: Path | None = None,
    offscreen: bool = False,
    timeout: float = DEFAULT_SUBPROCESS_TIMEOUT,
    repo_root: Path | None = None,
    spawned_pids: list[int] | None = None,
) -> CheckResult:
    """检查冷启动耗时、真实多屏/HiDPI 几何零溢出红线，及可选冻结 EXE 启动与截图产出。"""
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    env = build_subprocess_env(offscreen=offscreen)
    issues: list[str] = []
    metrics: dict[str, Any] = {"mode": mode, "offscreen": bool(offscreen)}

    # A) 源码 Python 模式（含 both）
    if mode in ("python", "both"):
        py_exe = Path(python_bin) if python_bin is not None else default_python_executable(root)
        try:
            proc = subprocess.Popen(
                [str(py_exe), "-B", "-c", _PYTHON_COLD_UI_PROBE, str(root)],
                cwd=str(root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if spawned_pids is not None:
                spawned_pids.append(int(proc.pid))
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                issues.append(f"Python 冷启动与 HiDPI 子进程超时（>{timeout:.0f}s）")
                stdout, stderr = "", ""
        except OSError as exc:
            issues.append(f"无法启动 Python 子进程: {type(exc).__name__}: {exc}")
            proc = None
            stdout, stderr = "", ""

        if proc is not None and not issues:
            parsed = _parse_smoke_json_stdout(stdout)
            if parsed is None:
                issues.append(
                    f"Python 探针未产出 JSON 报告 (rc={proc.returncode}, stderr={stderr.strip()[:240]})"
                )
            else:
                sub_metrics = parsed.get("metrics") or {}
                metrics.update(sub_metrics)
                cold_ms = float(sub_metrics.get("cold_import_ms", 0.0) or 0.0)
                if cold_ms > COLD_IMPORT_FAIL_MS:
                    issues.append(f"import main 冷导入耗时异常偏高: {cold_ms:.1f}ms > {COLD_IMPORT_FAIL_MS:.0f}ms")
                sub_issues = list(parsed.get("issues") or [])
                issues.extend(sub_issues)
                if proc.returncode != 0 and not sub_issues:
                    issues.append(f"Python 探针异常退出 rc={proc.returncode}: {stderr.strip()[:200]}")

        # A2) 源码纯净首帧冷启动基准（--bench-first-frame，不含 700ms 截图等待与面板构建）
        with tempfile.TemporaryDirectory(prefix="miku_real_smoke_bench_py_") as td_bench:
            bench_info, bench_err = _run_first_frame_bench_subprocess(
                [
                    str(py_exe),
                    "-B",
                    str(root / "main.py"),
                    "--bench-first-frame",
                    "--offline",
                    "--data-dir",
                    str(Path(td_bench)),
                ],
                cwd=root,
                env=env,
                timeout=timeout,
                spawned_pids=spawned_pids,
            )
            if bench_info.get("wall_ms") is not None:
                metrics["python_first_frame_wall_ms"] = bench_info["wall_ms"]
            if bench_info.get("first_frame_ms") is not None:
                metrics["python_first_frame_ms"] = bench_info["first_frame_ms"]
                metrics["first_frame_ms"] = bench_info["first_frame_ms"]
            if "panel_materialized" in bench_info:
                metrics["bench_panel_materialized"] = bench_info["panel_materialized"]
            if "ui_theme_deferred" in bench_info:
                metrics["bench_ui_theme_deferred"] = bench_info["ui_theme_deferred"]
            if bench_err:
                issues.append(f"Python {bench_err}")

    # B) 冻结 EXE 模式（含 both）
    if mode in ("exe", "both"):
        if exe_path is None or not Path(exe_path).is_file():
            issues.append(f"指定的 EXE 不存在: {exe_path}")
        else:
            exe_file = Path(exe_path).resolve()
            with tempfile.TemporaryDirectory(prefix="miku_real_smoke_exe_") as td:
                tmp_data = Path(td)
                exe_t0 = time.perf_counter()
                try:
                    proc = subprocess.Popen(
                        [
                            str(exe_file),
                            "--smoke-test",
                            "--offline",
                            "--data-dir",
                            str(tmp_data),
                        ],
                        cwd=str(exe_file.parent),
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                    if spawned_pids is not None:
                        spawned_pids.append(int(proc.pid))
                    try:
                        stdout, stderr = proc.communicate(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate()
                        issues.append(f"冻结 EXE 启动冒烟超时（>{timeout:.0f}s）")
                        stdout, stderr = "", ""
                except OSError as exc:
                    issues.append(f"无法启动冻结 EXE: {type(exc).__name__}: {exc}")
                    proc = None
                    stdout, stderr = "", ""

                exe_elapsed_ms = round((time.perf_counter() - exe_t0) * 1000.0, 2)
                metrics["exe_cold_start_ms"] = exe_elapsed_ms
                metrics["exe_smoke_total_ms"] = exe_elapsed_ms
                if proc is not None and not any("超时" in x for x in issues):
                    metrics["exe_returncode"] = int(proc.returncode)
                    if proc.returncode != 0:
                        issues.append(f"冻结 EXE 非零退出 rc={proc.returncode}: {stderr.strip()[:200]}")
                    parsed_exe = _parse_smoke_json_stdout(stdout)
                    has_ok_json = (
                        isinstance(parsed_exe, dict) and parsed_exe.get("ok") is True
                    ) or ('{"ok": true' in stdout)
                    metrics["exe_stdout_ok"] = bool(has_ok_json)
                    if not has_ok_json:
                        issues.append(f"冻结 EXE STDOUT 缺少 {{\"ok\": true}} 标记: {stdout.strip()[:180]}")
                    preview_dir = tmp_data / "preview"
                    smoke_ff = _parse_first_frame_metric(
                        stdout,
                        parsed_json=parsed_exe,
                        summary_path=preview_dir / "smoke_summary.json",
                    )
                    if smoke_ff is not None:
                        metrics["exe_smoke_first_frame_ms"] = smoke_ff
                    pngs = sorted(preview_dir.glob("*.png")) if preview_dir.is_dir() else []
                    non_empty_pngs = [p.name for p in pngs if p.stat().st_size > 0]
                    metrics["exe_preview_pngs"] = non_empty_pngs
                    if not non_empty_pngs:
                        issues.append("冻结 EXE 未在隔离目录生成任何非空 preview/*.png 截图")

            # B2) 冻结 EXE 纯净首帧冷启动基准（--bench-first-frame）
            with tempfile.TemporaryDirectory(prefix="miku_real_smoke_bench_exe_") as td_exe_bench:
                exe_bench, exe_bench_err = _run_first_frame_bench_subprocess(
                    [
                        str(exe_file),
                        "--bench-first-frame",
                        "--offline",
                        "--data-dir",
                        str(Path(td_exe_bench)),
                    ],
                    cwd=exe_file.parent,
                    env=env,
                    timeout=timeout,
                    spawned_pids=spawned_pids,
                )
                if exe_bench.get("wall_ms") is not None:
                    metrics["exe_first_frame_wall_ms"] = exe_bench["wall_ms"]
                if exe_bench.get("first_frame_ms") is not None:
                    metrics["exe_first_frame_ms"] = exe_bench["first_frame_ms"]
                    metrics["first_frame_ms"] = exe_bench["first_frame_ms"]
                if "panel_materialized" in exe_bench:
                    metrics["exe_bench_panel_materialized"] = exe_bench["panel_materialized"]
                if "ui_theme_deferred" in exe_bench:
                    metrics["exe_bench_ui_theme_deferred"] = exe_bench["ui_theme_deferred"]
                if exe_bench_err:
                    issues.append(f"冻结 EXE {exe_bench_err}")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if issues:
        return CheckResult(
            name="cold_start_and_hidpi_geometry",
            status="FAIL",
            elapsed_ms=elapsed_ms,
            detail="; ".join(issues),
            metrics=metrics,
        )

    parts = []
    if "cold_import_ms" in metrics:
        tag = "<500ms" if metrics.get("cold_import_under_500ms") else ">=500ms(宽容)"
        ff_part = (
            f", first_frame={metrics['python_first_frame_ms']:.1f}ms"
            if metrics.get("python_first_frame_ms") is not None
            else ""
        )
        parts.append(
            f"import main={metrics['cold_import_ms']:.1f}ms({tag}){ff_part}, "
            f"platform={metrics.get('qt_platform')}, dpr={metrics.get('device_pixel_ratio')}, "
            "4大红线窗口零溢出"
        )
    if "exe_cold_start_ms" in metrics:
        exe_ff_part = (
            f"EXE首帧={metrics['exe_first_frame_ms']:.1f}ms"
            f"(壁钟={metrics.get('exe_first_frame_wall_ms', 0.0):.1f}ms), "
            if metrics.get("exe_first_frame_ms") is not None
            else ""
        )
        parts.append(
            f"{exe_ff_part}EXE冒烟={metrics['exe_cold_start_ms']:.1f}ms, "
            f"截图={len(metrics.get('exe_preview_pngs', []))}张"
        )
    return CheckResult(
        name="cold_start_and_hidpi_geometry",
        status="PASS",
        elapsed_ms=elapsed_ms,
        detail=" | ".join(parts) or "冷启动与几何校验通过",
        metrics=metrics,
    )


# =============================================================================
# 2. 5 轨预烘焙白噪音解码 + 真实 waveOut 并发打断与无声卡降级
# =============================================================================


def _write_silent_wav(path: Path, *, duration_ms: int = 50, sample_rate: int = 16000) -> bytes:
    """生成全零静音 16-bit 单声道 WAV（完全不打扰用户听觉），返回原始 PCM 字节。"""
    n_samples = max(160, int(sample_rate * duration_ms / 1000.0))
    pcm = bytes(n_samples * 2)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return pcm


def check_ambient_prebaked_and_waveout_audio(
    *,
    no_audio_hw: bool = False,
    exe_path: Path | None = None,
    repo_root: Path | None = None,
) -> CheckResult:
    """验证 5 轨预烘焙白噪音解码性能、无声卡/非法设备降级，及真机静音并发 waveOut 打断。"""
    t0 = time.perf_counter()
    import ambient_sound
    import native
    import native_audio
    from miku_audio.audio_decoder import PcmClip
    from miku_audio.wave_player import NativeAudioPlayer

    track_names = tuple(getattr(ambient_sound, "AMBIENT_TRACKS", AMBIENT_TRACK_NAMES))
    assets_root = _resolve_assets_root(exe_path=exe_path, repo_root=repo_root)
    ambient_dir = assets_root / "ambient"
    issues: list[str] = []
    track_ms: dict[str, float] = {}
    track_bytes: dict[str, int] = {}

    # 1) 5 轨预烘焙 IMA-ADPCM WAV 存在性与解码性能
    for track in track_names:
        wav_path = ambient_dir / f"{track}.wav"
        if not wav_path.is_file() or wav_path.stat().st_size <= 0:
            issues.append(f"预烘焙白噪音缺失或为空: {wav_path.name}")
            continue
        dt0 = time.perf_counter()
        clip = native_audio.decode_audio_to_pcm(wav_path, extract_envelope=False)
        dec_ms = round((time.perf_counter() - dt0) * 1000.0, 2)
        track_ms[track] = dec_ms
        if clip is None or not clip.pcm or clip.sample_rate <= 0 or clip.channels <= 0:
            issues.append(f"白噪音解码失败或 PCM 为空: {track}.wav")
        else:
            track_bytes[track] = len(clip.pcm)

    max_ms = max(track_ms.values()) if track_ms else 0.0
    avg_ms = round(sum(track_ms.values()) / len(track_ms), 2) if track_ms else 0.0
    under_30ms = max_ms < AMBIENT_DECODE_TARGET_MS
    if track_ms and max_ms >= AMBIENT_DECODE_FAIL_MS:
        issues.append(f"预烘焙单轨最大解码耗时超限: {max_ms:.2f}ms >= {AMBIENT_DECODE_FAIL_MS:.0f}ms")

    # 2) 无效波形 + 无声卡 / 坏设备降级测试（零未捕获异常、零死锁）
    degrade_ok = True
    try:
        with tempfile.TemporaryDirectory(prefix="miku_real_smoke_audio_") as td:
            tmp_dir = Path(td)
            bad_wav = tmp_dir / "corrupt.wav"
            bad_wav.write_bytes(b"RIFF\x10\x00\x00\x00WAVEfmt \x00\x00BROKEN_DATA")
            if native_audio.decode_audio_to_pcm(bad_wav, extract_envelope=False) is not None:
                issues.append("损坏 WAV 未安全返回 None")
                degrade_ok = False
            if native_audio.decode_audio_to_pcm(b"INVALID_AUDIO_BYTES", extract_envelope=False) is not None:
                issues.append("非法字节流解码未安全返回 None")
                degrade_ok = False
            if native_audio.decode_audio_to_pcm(tmp_dir / "missing.wav", extract_envelope=False) is not None:
                issues.append("不存在文件路径解码未安全返回 None")
                degrade_ok = False

            silent_wav_1 = tmp_dir / "silent_50ms_a.wav"
            silent_wav_2 = tmp_dir / "silent_50ms_b.wav"
            silent_pcm_1 = _write_silent_wav(silent_wav_1, duration_ms=50, sample_rate=16000)
            silent_pcm_2 = _write_silent_wav(silent_wav_2, duration_ms=50, sample_rate=16000)
            silent_clip_1 = PcmClip(pcm=silent_pcm_1, sample_rate=16000, channels=1, sampwidth=2, duration=0.05)
            silent_clip_2 = PcmClip(pcm=silent_pcm_2, sample_rate=16000, channels=1, sampwidth=2, duration=0.05)

            # 2a) 禁用后端（模拟无声卡/非 Windows 路径）
            nohw_player = NativeAudioPlayer(name="smoke_nohw", enabled=False)
            try:
                assert nohw_player.play_async(silent_wav_1, volume=0) is False
                assert nohw_player.play(silent_wav_1, volume=0) is False
                gen = nohw_player.begin_stream(volume=0)
                assert nohw_player.enqueue_pcm(silent_clip_1, volume=0, gen=gen) is False
                nohw_player.set_volume(20)
                nohw_player.stop()
            finally:
                nohw_player.close()

            # 2b) 模拟真实 worker 线程上 waveOutOpen 返回坏设备错误码（MMSYSERR_BADDEVICEID=2）
            if os.name == "nt":
                bad_dev_player = NativeAudioPlayer(name="smoke_baddev", enabled=True)
                try:
                    if bad_dev_player._apis is not None:
                        real_winmm, real_k32 = bad_dev_player._apis

                        class _FailingWinMM:
                            def __getattr__(self, item):
                                if item == "waveOutOpen":
                                    return lambda *a, **kw: 2  # MMSYSERR_BADDEVICEID
                                return getattr(real_winmm, item)

                        bad_dev_player._apis = (_FailingWinMM(), real_k32)
                        ok_bad = bad_dev_player.play(silent_wav_1, volume=0)
                        if ok_bad:
                            issues.append("坏设备模拟 waveOutOpen=2 意外返回播放成功")
                            degrade_ok = False
                        bad_dev_player.stop()
                finally:
                    t_close0 = time.perf_counter()
                    bad_dev_player.close()
                    if time.perf_counter() - t_close0 > 2.0:
                        issues.append("坏设备降级播放器 close() 超过 2 秒疑似卡顿")
                        degrade_ok = False

            # 3) 真实声卡 waveOut 静音 50ms 并发高频打断（3 轮 play -> stop -> play）
            waveout_hw_status = "skipped_by_flag"
            waveout_rounds_done = 0
            if not no_audio_hw:
                if os.name != "nt":
                    waveout_hw_status = "skipped_non_windows"
                else:
                    vp = native.VoicePlayer("miku_real_smoke_")
                    try:
                        for round_idx in range(3):
                            vp.play_async(silent_wav_1, volume=0)
                            time.sleep(0.012)
                            vp.stop()
                            vp.play_async(silent_wav_2, volume=0)
                            time.sleep(0.012)
                            gen = vp.begin_stream(volume=0)
                            vp.enqueue_pcm(silent_clip_1, volume=0, gen=gen)
                            vp.enqueue_pcm(silent_clip_2, volume=0, gen=gen)
                            time.sleep(0.012)
                            vp.stop()
                            waveout_rounds_done = round_idx + 1
                        waveout_hw_status = "passed"
                    finally:
                        t_vp_close = time.perf_counter()
                        vp.close()
                        close_ms = round((time.perf_counter() - t_vp_close) * 1000.0, 2)
                        if close_ms > 2000.0:
                            issues.append(f"真机 VoicePlayer.close() 超时 ({close_ms:.1f}ms)")
    except Exception as exc:
        issues.append(f"音频验收出现未捕获异常: {type(exc).__name__}: {exc}")
        degrade_ok = False
        waveout_hw_status = "error"
        waveout_rounds_done = 0

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    metrics = {
        "track_decode_ms": track_ms,
        "track_pcm_bytes": track_bytes,
        "max_decode_ms": max_ms,
        "avg_decode_ms": avg_ms,
        "under_30ms": under_30ms,
        "degrade_ok": degrade_ok,
        "waveout_hw_status": waveout_hw_status,
        "waveout_interrupt_rounds": waveout_rounds_done,
    }
    if issues:
        return CheckResult(
            name="ambient_prebaked_and_waveout_audio",
            status="FAIL",
            elapsed_ms=elapsed_ms,
            detail="; ".join(issues),
            metrics=metrics,
        )

    under30_txt = "<30ms" if under_30ms else "30-60ms"
    hw_txt = (
        f"真机waveOut静音3轮打断通过"
        if waveout_hw_status == "passed"
        else f"硬件发声({waveout_hw_status})"
    )
    return CheckResult(
        name="ambient_prebaked_and_waveout_audio",
        status="PASS",
        elapsed_ms=elapsed_ms,
        detail=(
            f"5轨预烘焙解码 max={max_ms:.2f}ms/avg={avg_ms:.2f}ms ({under30_txt}), "
            f"无声卡/坏设备降级正常, {hw_txt}"
        ),
        metrics=metrics,
    )


# =============================================================================
# 3. Core 精简版缺失双扩展包优雅降级检查
# =============================================================================


def _build_shadow_core_assets(source_assets: Path, shadow_assets: Path) -> dict[str, Any]:
    """在隔离临时目录构造精简影子资产视图：刻意缺失 pajama/*/clip*.zip 与 painted-idle/。"""
    shadow_assets.mkdir(parents=True, exist_ok=True)

    # 1) 顶层必需的骨骼与清单文件（兼容源码 .png 与优化发布包 .webp 双后缀）
    for stem in (
        "skin_manifest.json",
        "rig.json",
        "miku-rig-atlas.png",
        "miku-rig-atlas.webp",
        "miku-rig-body.png",
        "miku-rig-body.webp",
        "sleep-eyelids.png",
        "sleep-eyelids.webp",
        "sleep-sleeves.png",
        "sleep-sleeves.webp",
        "sleeve-underpainting.png",
        "sleeve-underpainting.webp",
    ):
        src = source_assets / stem
        if src.is_file():
            shutil.copy2(src, shadow_assets / stem)

    # 2) 睡衣基础帧与骨骼部件（刻意不复制任何 actions/*/clip*.zip）
    pajama_src = source_assets / "skins" / "pajama"
    pajama_dst = shadow_assets / "skins" / "pajama"
    for sub in ("base", "rig"):
        if (pajama_src / sub).is_dir():
            shutil.copytree(pajama_src / sub, pajama_dst / sub, dirs_exist_ok=True)
    # 仅创建动作子目录并复制静态手绘回退帧，彻底排除全部 clip*.zip
    actions_src = pajama_src / "actions"
    actions_dst = pajama_dst / "actions"
    excluded_clips = 0
    if actions_src.is_dir():
        for act_dir in sorted(actions_src.iterdir()):
            if not act_dir.is_dir():
                continue
            dst_act = actions_dst / act_dir.name
            dst_act.mkdir(parents=True, exist_ok=True)
            for item in act_dir.iterdir():
                if not item.is_file():
                    continue
                low = item.name.lower()
                if low.startswith("clip") and low.endswith(".zip"):
                    excluded_clips += 1
                    continue
                shutil.copy2(item, dst_act / item.name)

    # 3) 节日立绘：仅复制 6 套站立裙装 .webp，刻意完全省略 festival-costumes/painted-idle/
    fest_src = source_assets / "festival-costumes"
    fest_dst = shadow_assets / "festival-costumes"
    fest_dst.mkdir(parents=True, exist_ok=True)
    for key in FESTIVAL_KEYS:
        garment = fest_src / f"{key}.webp"
        if garment.is_file():
            shutil.copy2(garment, fest_dst / garment.name)

    # 4) 极轻量 idle-painted/catch_petal/drawings.zip（仅抽 2 帧，避免复制 28MB 原包）
    idle_src = source_assets / "idle-painted" / "catch_petal"
    idle_dst = shadow_assets / "idle-painted" / "catch_petal"
    idle_dst.mkdir(parents=True, exist_ok=True)
    reg_src = idle_src / "registration.json"
    if reg_src.is_file():
        shutil.copy2(reg_src, idle_dst / "registration.json")
    src_zip = idle_src / "drawings.zip"
    dst_zip = idle_dst / "drawings.zip"
    extracted_frames = 0
    if src_zip.is_file():
        with zipfile.ZipFile(src_zip, "r") as zin, zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_STORED) as zout:
            names = set(zin.namelist())
            for member in ("key-0.webp", "0-1/01.webp"):
                if member in names:
                    zout.writestr(member, zin.read(member))
                    extracted_frames += 1

    return {
        "excluded_pajama_clips": excluded_clips,
        "painted_idle_exists": (fest_dst / "painted-idle").exists(),
        "shadow_idle_frames": extracted_frames,
    }


_MISSING_ADDON_PROBE = r"""
import json
from pathlib import Path
import sys
import tempfile
import zipfile

repo_root = Path(sys.argv[1]).resolve()
shadow_assets = Path(sys.argv[2]).resolve()
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import festival_costume
from motion import MotionEngine
import painted_idle
import painted_idle_festival
from pajama_skin import PAJAMA_ACTIONS, PajamaSkinRenderer
from rig import PuppetRenderer

FESTIVAL_KEYS = (
    "new_year",
    "lantern_festival",
    "dragon_boat",
    "mid_autumn",
    "halloween",
    "christmas",
)

app = QApplication(sys.argv[:1])
issues = []
metrics = {
    "pajama_clips_present": [],
    "pajama_idle_ok": False,
    "pajama_singing_ok": False,
    "festival_costume_rig_ok": [],
    "festival_dress_cel_ok": [],
    "festival_dress_cel_errors": {},
}

# 若影子 drawings.zip 未包含真实帧，兜底合成 2 张 512x512 WebP 保证测试可运行
shadow_action = shadow_assets / "idle-painted" / "catch_petal"
shadow_zip = shadow_action / "drawings.zip"
need_synth = True
if shadow_zip.is_file():
    try:
        with zipfile.ZipFile(shadow_zip, "r") as zf:
            need_synth = not ({"key-0.webp", "0-1/01.webp"} <= set(zf.namelist()))
    except zipfile.BadZipFile:
        need_synth = True
if need_synth:
    shadow_action.mkdir(parents=True, exist_ok=True)
    dummy = QImage(512, 512, QImage.Format_ARGB32_Premultiplied)
    dummy.fill(QColor(180, 220, 210, 255))
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    dummy.save(buf, "WEBP")
    webp_bytes = bytes(buf.data())
    buf.close()
    with zipfile.ZipFile(shadow_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("key-0.webp", webp_bytes)
        zf.writestr("0-1/01.webp", webp_bytes)

# 1) PajamaSkinRenderer 缺失所有 clip*.zip 降级验证
pajama = None
try:
    pajama = PajamaSkinRenderer(shadow_assets)
    present_clips = [k for k in PAJAMA_ACTIONS if pajama.has_video_clip(k)]
    metrics["pajama_clips_present"] = present_clips
    if present_clips:
        issues.append(f"影子资产仍检测到睡衣 clip: {present_clips}")

    pose = MotionEngine().update(0.0)
    idle_img = pajama.render_daily(260, pose, dpr=1.0, state="idle")
    idle_ok = isinstance(idle_img, QImage) and not idle_img.isNull() and idle_img.width() > 0 and idle_img.height() > 0
    metrics["pajama_idle_ok"] = idle_ok
    if not idle_ok:
        issues.append("PajamaSkinRenderer 缺 clip 时基础待机渲染返回空图")

    sing_img = pajama.render_singing(
        260,
        0.6,
        dpr=1.0,
        sound_level=0.65,
        beat_pulse=0.5,
        action_key="mv_singing",
    )
    sing_ok = isinstance(sing_img, QImage) and not sing_img.isNull() and sing_img.width() > 0 and sing_img.height() > 0
    metrics["pajama_singing_ok"] = sing_ok
    if not sing_ok:
        issues.append("PajamaSkinRenderer 缺 clip 时唱歌帧渲染返回空图")
except Exception as exc:
    issues.append(f"PajamaSkinRenderer 降级异常: {type(exc).__name__}: {exc}")
finally:
    if pajama is not None:
        pajama.close_clips()

# 2) festival_costume + painted_idle_festival 在缺失 painted-idle 时遍历 6 大节日零异常优雅回退
try:
    base_rig = PuppetRenderer(shadow_assets)
    base_art = painted_idle._cel(shadow_action, 0, 0, 0)
    trans_art = painted_idle._cel(shadow_action, 0, 1, 1)

    for key in FESTIVAL_KEYS:
        try:
            dressed_rig = festival_costume.costume_rig(base_rig, key)
            if dressed_rig is None or dressed_rig.parts["body"].isNull():
                issues.append(f"festival_costume.costume_rig({key}) 返回空躯干")
            else:
                metrics["festival_costume_rig_ok"].append(key)
        except Exception as exc:
            issues.append(f"festival_costume.costume_rig({key}) 异常: {type(exc).__name__}: {exc}")

        # 同时核验静息帧 (0,0,0) 与过渡帧 (0,1,1)
        key_errs = []
        for a, b, i, art, tag in (
            (0, 0, 0, base_art, "rest"),
            (0, 1, 1, trans_art, "cel"),
        ):
            try:
                out_img = painted_idle_festival.dress_cel(shadow_action, a, b, i, art, key)
                if not isinstance(out_img, QImage) or out_img.isNull():
                    key_errs.append(f"{tag}:空QImage")
            except Exception as exc:
                key_errs.append(f"{tag}:{type(exc).__name__}({exc})")
        if key_errs:
            metrics["festival_dress_cel_errors"][key] = "; ".join(key_errs)
            issues.append(f"painted_idle_festival.dress_cel({key}) 缺 painted-idle 未优雅回退: {'; '.join(key_errs)}")
        else:
            metrics["festival_dress_cel_ok"].append(key)
except Exception as exc:
    issues.append(f"节日降级验收初始化异常: {type(exc).__name__}: {exc}")
finally:
    painted_idle.close_archives()
    painted_idle_festival.close_archives()

payload = {"ok": len(issues) == 0, "issues": issues, "metrics": metrics}
print("MIKU_SMOKE_JSON:" + json.dumps(payload, ensure_ascii=False), flush=True)
sys.exit(0 if not issues else 2)
"""


def check_missing_addon_graceful_degrade(
    *,
    python_bin: Path | None = None,
    exe_path: Path | None = None,
    offscreen: bool = False,
    timeout: float = DEFAULT_SUBPROCESS_TIMEOUT,
    repo_root: Path | None = None,
    spawned_pids: list[int] | None = None,
) -> CheckResult:
    """构建隔离影子资产视图（缺失睡衣 clip*.zip 与节日 painted-idle/）验证优雅降级。"""
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    py_exe = Path(python_bin) if python_bin is not None else default_python_executable(root)
    src_assets = _resolve_assets_root(exe_path=exe_path, repo_root=root)
    env = build_subprocess_env(offscreen=offscreen)

    issues: list[str] = []
    metrics: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="miku_real_smoke_addon_") as td:
        shadow_assets = Path(td) / "assets"
        shadow_info = _build_shadow_core_assets(src_assets, shadow_assets)
        metrics.update(shadow_info)
        if shadow_info.get("painted_idle_exists"):
            issues.append("影子资产意外包含 painted-idle 目录")

        if not issues:
            try:
                proc = subprocess.Popen(
                    [str(py_exe), "-B", "-c", _MISSING_ADDON_PROBE, str(root), str(shadow_assets)],
                    cwd=str(root),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if spawned_pids is not None:
                    spawned_pids.append(int(proc.pid))
                try:
                    stdout, stderr = proc.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    issues.append(f"缺失扩展包降级子进程超时（>{timeout:.0f}s）")
                    stdout, stderr = "", ""
            except OSError as exc:
                issues.append(f"无法启动降级校验子进程: {type(exc).__name__}: {exc}")
                proc = None
                stdout, stderr = "", ""

            if proc is not None and not issues:
                parsed = _parse_smoke_json_stdout(stdout)
                if parsed is None:
                    issues.append(
                        f"缺失扩展包探针未返回 JSON (rc={proc.returncode}, stderr={stderr.strip()[:220]})"
                    )
                else:
                    metrics.update(parsed.get("metrics") or {})
                    sub_issues = list(parsed.get("issues") or [])
                    issues.extend(sub_issues)
                    if proc.returncode != 0 and not sub_issues:
                        issues.append(f"缺失扩展包探针异常退出 rc={proc.returncode}")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if issues:
        # 缩短错误汇总，避免 6 节日重复长串刷屏但保留完整 metrics
        brief = "; ".join(issues[:3])
        if len(issues) > 3:
            brief += f"（另 {len(issues) - 3} 项见 metrics）"
        return CheckResult(
            name="missing_addon_graceful_degrade",
            status="FAIL",
            elapsed_ms=elapsed_ms,
            detail=brief,
            metrics=metrics,
        )

    return CheckResult(
        name="missing_addon_graceful_degrade",
        status="PASS",
        elapsed_ms=elapsed_ms,
        detail=(
            f"睡衣缺{metrics.get('excluded_pajama_clips', 0)}套clip待机/唱歌渲染正常, "
            f"6大节日缺painted-idle优雅回退全部通过"
        ),
        metrics=metrics,
    )


# =============================================================================
# 4. 一键诊断包脱敏零泄露复扫
# =============================================================================


def _build_synthetic_privacy_tokens(repo_root: Path | None = None) -> dict[str, str]:
    """动态构造合成高危测试串（避免源码中出现原始密钥/个人路径字面量）。"""
    root = (Path(repo_root) if repo_root is not None else REPO_ROOT).resolve()
    username = (os.environ.get("USERNAME") or os.environ.get("USER") or "SmokeUser").strip() or "SmokeUser"
    fake_sk = "".join(("sk-", "smoketest", "fakekey", "1234567890abcdef"))
    fake_dpapi = "".join(("dpapi:", "FAKEBASE64", "PAYLOAD1234567890"))
    fake_user_path = f"C:\\Users\\{username}\\Secret\\file.txt"
    return {
        "username": username,
        "fake_sk": fake_sk,
        "fake_dpapi": fake_dpapi,
        "fake_user_path": fake_user_path,
        "repo_abs": str(root),
        "repo_posix": root.as_posix(),
        "memory_canary": "SMOKE_PRIVATE_MEMORY_CANARY_998877",
        "chat_canary": "SMOKE_PRIVATE_CHAT_CANARY_665544",
        "greeting_canary": "SMOKE_PRIVATE_GREETING_CANARY_332211",
        "prompt_canary": "SMOKE_PRIVATE_SYSTEM_PROMPT_CANARY_445566",
    }


def scan_diagnostic_zip_for_leaks(
    zip_path: Path | str,
    *,
    forbidden_literals: tuple[str, ...] = (),
    username: str = "",
    repo_root: Path | None = None,
) -> list[str]:
    """解压并逐字节扫描诊断 ZIP 全部文件名与正文，返回命中的泄露清单（空列表表示零泄露）。"""
    findings: list[str] = []
    zp = Path(zip_path)
    if not zp.is_file():
        return [f"诊断包不存在: {zp}"]

    # 动态构造检测正则（同样避免在源码出现匹配隐私审计的真实长度样例）
    re_sk = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{12,}")
    re_dpapi = re.compile(r"(?i)(?<![A-Za-z0-9_])dpapi:[A-Za-z0-9+/=]{8,}")
    re_user_path = (
        re.compile(rf"(?i)Users[\\/]+{re.escape(username)}(?:[\\/]|$|\b)")
        if len(username) >= 2
        else None
    )
    repo_variants: list[str] = []
    if repo_root is not None:
        resolved = Path(repo_root).resolve()
        for v in (str(resolved), resolved.as_posix()):
            cleaned = v.rstrip("\\/")
            if len(cleaned) >= 4 and cleaned not in repo_variants:
                repo_variants.append(cleaned)

    with zipfile.ZipFile(zp, "r") as zf:
        names = zf.namelist()
        if not names:
            findings.append("诊断包为空 ZIP")
        for member in names:
            norm = member.replace("\\", "/")
            base = norm.rsplit("/", 1)[-1].lower()
            if base in FORBIDDEN_DIAG_BASENAMES or any(base.endswith(ext) for ext in FORBIDDEN_DIAG_EXTS):
                findings.append(f"诊断包混入禁止文件: {member}")

            raw = zf.read(member)
            text = raw.decode("utf-8", errors="replace")

            if re_sk.search(text):
                findings.append(f"{member} 泄露疑似 sk- 密钥")
            if re_dpapi.search(text):
                findings.append(f"{member} 泄露 dpapi 密文载荷")
            if re_user_path is not None and re_user_path.search(text):
                findings.append(f"{member} 泄露本机用户路径 Users\\<username>")
            for rv in repo_variants:
                if rv.lower() in text.lower():
                    findings.append(f"{member} 泄露未脱敏源码绝对路径")
                    break
            for lit in forbidden_literals:
                if not lit:
                    continue
                if lit.lower() in text.lower() or lit.encode("utf-8") in raw:
                    findings.append(f"{member} 泄露敏感明文特征({lit[:10]}...)")

    return findings


def check_diagnostic_bundle_privacy_rescan(*, repo_root: Path | None = None) -> CheckResult:
    """在隔离临时目录种入高危模拟隐私后导出诊断包，解压逐字节复扫验证零泄露。"""
    t0 = time.perf_counter()
    from miku_core.diag_bundle import export_diagnostic_bundle

    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    tokens = _build_synthetic_privacy_tokens(root)
    issues: list[str] = []
    metrics: dict[str, Any] = {}

    try:
        with tempfile.TemporaryDirectory(prefix="miku_real_smoke_diag_") as td:
            base = Path(td)
            data_dir = base / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            out_zip = base / "diag_smoke.zip"

            # 1) 种入含高危模拟隐私的 settings.json
            fake_settings = {
                "api_key": tokens["fake_sk"],
                "tts_api_key": tokens["fake_dpapi"],
                "bot_root": tokens["fake_user_path"],
                "sing_local_service_dir": tokens["fake_user_path"],
                "custom_note": f"note={tokens['fake_user_path']} token={tokens['fake_sk']}",
                "weather_place": "测试隐私地点_不应导出",
                "api_system_prompt": tokens["prompt_canary"],
            }
            (data_dir / "settings.json").write_text(
                json.dumps(fake_settings, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            # 2) 种入含密钥、用户路径、源码绝对路径的 runtime.log
            (data_dir / "runtime.log").write_text(
                "\n".join(
                    [
                        f"2026-12-08 INFO init repo={tokens['repo_abs']} posix={tokens['repo_posix']}",
                        f"2026-12-08 WARN auth key={tokens['fake_sk']} dpapi={tokens['fake_dpapi']}",
                        f"2026-12-08 ERROR open failed: {tokens['fake_user_path']}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # 3) 种入真实 SQLite 敏感库与禁止导出的私人文件
            for db_name, canary in (
                ("desktop_memory.sqlite3", tokens["memory_canary"]),
                ("conversation_archive.sqlite3", tokens["chat_canary"]),
            ):
                with closing(sqlite3.connect(data_dir / db_name)) as conn, conn:
                    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
                    conn.execute("INSERT INTO notes(body) VALUES (?)", (canary,))
            (data_dir / "dynamic_greetings.json").write_text(
                json.dumps({"greeting": tokens["greeting_canary"]}, ensure_ascii=False),
                encoding="utf-8",
            )
            (data_dir / "local_sing_dir.txt").write_text(tokens["fake_user_path"], encoding="utf-8")

            # 4) 调用真实导出接口并逐字节复扫
            exported = export_diagnostic_bundle(out_zip, data_dir, app_version="v3.3-smoke")
            metrics["zip_bytes"] = exported.stat().st_size
            with zipfile.ZipFile(exported, "r") as zf:
                metrics["zip_members"] = sorted(zf.namelist())

            findings = scan_diagnostic_zip_for_leaks(
                exported,
                forbidden_literals=(
                    tokens["fake_sk"],
                    tokens["fake_dpapi"],
                    tokens["fake_user_path"],
                    tokens["memory_canary"],
                    tokens["chat_canary"],
                    tokens["greeting_canary"],
                    tokens["prompt_canary"],
                ),
                username=tokens["username"],
                repo_root=root,
            )
            metrics["leak_count"] = len(findings)
            issues.extend(findings)
    except Exception as exc:
        issues.append(f"诊断包导出/复扫异常: {type(exc).__name__}: {exc}")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if issues:
        return CheckResult(
            name="diagnostic_bundle_privacy_rescan",
            status="FAIL",
            elapsed_ms=elapsed_ms,
            detail="; ".join(issues),
            metrics=metrics,
        )
    return CheckResult(
        name="diagnostic_bundle_privacy_rescan",
        status="PASS",
        elapsed_ms=elapsed_ms,
        detail=f"导出 {len(metrics.get('zip_members', []))} 个脱敏文件 ({metrics.get('zip_bytes', 0)}B), 逐字节复扫 0 泄露",
        metrics=metrics,
    )


# =============================================================================
# 5. 单实例锁释放与 0 残留子进程验收
# =============================================================================

_SINGLE_INSTANCE_PROBE = r"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

repo_root = Path(sys.argv[1]).resolve()
exe_arg = sys.argv[2] if len(sys.argv) > 2 else ""
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication

from desktop_shell import acquire_single_instance, bind_single_instance_handler, instance_socket_name

app = QApplication(sys.argv[:1])
issues = []
metrics = {
    "first_acquired": False,
    "second_detected_running": False,
    "wake_handler_triggered": False,
    "reacquired_after_close": False,
    "exe_second_instance_checked": False,
}

with tempfile.TemporaryDirectory(prefix="miku_real_smoke_lock_") as td:
    lock_dir = Path(td)
    sock_name = instance_socket_name(lock_dir)
    metrics["socket_name"] = sock_name

    # 1) 首次获取锁
    s1, already1 = acquire_single_instance(app, lock_dir, smoke_test=False)
    metrics["first_acquired"] = bool(s1 is not None and not already1 and s1.isListening())
    if not metrics["first_acquired"]:
        issues.append("首次 acquire_single_instance 失败")

    wakes = []
    if s1 is not None:
        dummy_ctrl = SimpleNamespace(closing=False, open_panel=lambda: wakes.append(time.monotonic()))
        bind_single_instance_handler(s1, dummy_ctrl)

        # 2) 第二连接探测与唤醒
        s2, already2 = acquire_single_instance(app, lock_dir, smoke_test=False)
        metrics["second_detected_running"] = bool(s2 is None and already2)
        if not metrics["second_detected_running"]:
            issues.append("第二实例未能探测到已运行实例")

        deadline = time.monotonic() + 0.8
        while not wakes and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        metrics["wake_handler_triggered"] = len(wakes) >= 1
        if not metrics["wake_handler_triggered"]:
            issues.append("第二实例连接后未触发首实例唤醒回调")

        # 2b) 若提供冻结 EXE，真实验证冻结 EXE 第二实例探测锁后唤醒并立刻退出 0
        if exe_arg and Path(exe_arg).is_file():
            wakes_before = len(wakes)
            exe_proc = subprocess.Popen(
                [exe_arg, "--offline", "--data-dir", str(lock_dir)],
                cwd=str(Path(exe_arg).resolve().parent),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            metrics["exe_second_pid"] = int(exe_proc.pid)
            exe_deadline = time.monotonic() + 12.0
            while exe_proc.poll() is None and time.monotonic() < exe_deadline:
                app.processEvents()
                time.sleep(0.02)
            if exe_proc.poll() is None:
                exe_proc.kill()
                exe_proc.wait()
                issues.append("冻结 EXE 第二实例未在单实例锁下快速退出")
            else:
                app.processEvents()
                metrics["exe_second_instance_checked"] = True
                metrics["exe_second_rc"] = int(exe_proc.returncode)
                if exe_proc.returncode != 0:
                    issues.append(f"冻结 EXE 第二实例退出码非 0: {exe_proc.returncode}")
                if len(wakes) <= wakes_before:
                    issues.append("冻结 EXE 第二实例未唤醒首实例监听端")

        # 3) 关闭并释放锁后立即重新获取成功
        s1.close()
        app.processEvents()
        s3, already3 = acquire_single_instance(app, lock_dir, smoke_test=False)
        metrics["reacquired_after_close"] = bool(s3 is not None and not already3 and s3.isListening())
        if not metrics["reacquired_after_close"]:
            issues.append("释放单实例锁后重新 acquire_single_instance 失败")
        if s3 is not None:
            s3.close()
        QLocalServer.removeServer(sock_name)
        app.processEvents()

payload = {"ok": len(issues) == 0, "issues": issues, "metrics": metrics}
print("MIKU_SMOKE_JSON:" + json.dumps(payload, ensure_ascii=False), flush=True)
sys.exit(0 if not issues else 2)
"""


def check_single_instance_and_clean_exit(
    *,
    python_bin: Path | None = None,
    exe_path: Path | None = None,
    offscreen: bool = False,
    timeout: float = DEFAULT_SUBPROCESS_TIMEOUT,
    repo_root: Path | None = None,
    spawned_pids: list[int] | None = None,
) -> CheckResult:
    """验证单实例锁探测/唤醒/释放重获取闭环，以及已启动测试进程树 0 残留。"""
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    py_exe = Path(python_bin) if python_bin is not None else default_python_executable(root)
    env = build_subprocess_env(offscreen=offscreen)
    issues: list[str] = []
    metrics: dict[str, Any] = {}
    tracked_pids = list(spawned_pids) if spawned_pids else []

    exe_arg = str(Path(exe_path).resolve()) if (exe_path is not None and Path(exe_path).is_file()) else ""
    try:
        proc = subprocess.Popen(
            [str(py_exe), "-B", "-c", _SINGLE_INSTANCE_PROBE, str(root), exe_arg],
            cwd=str(root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        tracked_pids.append(int(proc.pid))
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            issues.append(f"单实例锁验收子进程超时（>{timeout:.0f}s）")
            stdout, stderr = "", ""
    except OSError as exc:
        issues.append(f"无法启动单实例验收子进程: {type(exc).__name__}: {exc}")
        proc = None
        stdout, stderr = "", ""

    if proc is not None and not issues:
        parsed = _parse_smoke_json_stdout(stdout)
        if parsed is None:
            issues.append(f"单实例探针未产出 JSON (rc={proc.returncode}, stderr={stderr.strip()[:200]})")
        else:
            sub_metrics = parsed.get("metrics") or {}
            metrics.update(sub_metrics)
            if sub_metrics.get("exe_second_pid"):
                tracked_pids.append(int(sub_metrics["exe_second_pid"]))
            sub_issues = list(parsed.get("issues") or [])
            issues.extend(sub_issues)
            if proc.returncode != 0 and not sub_issues:
                issues.append(f"单实例探针异常退出 rc={proc.returncode}")

    # 校验本次测试拉起的全部子进程（含冻结 EXE）100% 退出 0 残留
    residual = _wait_pids_exited(tracked_pids, timeout_sec=2.5)
    metrics["checked_pid_count"] = len(tracked_pids)
    metrics["residual_pids"] = residual
    if residual:
        issues.append(f"检测到残留测试子进程 PID={residual}")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if issues:
        return CheckResult(
            name="single_instance_and_clean_exit",
            status="FAIL",
            elapsed_ms=elapsed_ms,
            detail="; ".join(issues),
            metrics=metrics,
        )
    extra = "（含冻结EXE第二实例握手）" if metrics.get("exe_second_instance_checked") else ""
    return CheckResult(
        name="single_instance_and_clean_exit",
        status="PASS",
        elapsed_ms=elapsed_ms,
        detail=f"单实例获取/唤醒/释放重获取通过{extra}, 0 残留子进程",
        metrics=metrics,
    )


# =============================================================================
# 6. 可选 --sing-e2e 6 秒合成正弦波 WAV 翻唱服务健康链路检查
# =============================================================================


def _generate_sine_wav(
    path: Path,
    *,
    duration_sec: float = 6.0,
    freq_hz: float = 440.0,
    sample_rate: int = 16000,
    amplitude: float = 0.25,
) -> int:
    """生成纯合成正弦波 16-bit 单声道 WAV，返回总样本数。"""
    n_samples = int(round(duration_sec * sample_rate))
    scale = int(32767 * max(0.0, min(0.95, amplitude)))
    two_pi_f = 2.0 * math.pi * freq_hz / float(sample_rate)
    samples = array("h", (int(scale * math.sin(two_pi_f * i)) for i in range(n_samples)))
    if sys.byteorder != "little":
        samples.byteswap()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return n_samples


def check_sing_lab_e2e(
    *,
    enabled: bool = False,
    sing_dir: str | Path | None = None,
    sing_url: str = DEFAULT_SING_URL,
) -> CheckResult:
    """可选本机翻唱服务 /health + 6 秒合成 WAV 链路连通校验；未启用或未提供目录标 SKIPPED。"""
    t0 = time.perf_counter()
    if not enabled:
        return CheckResult(
            name="sing_lab_e2e",
            status="SKIPPED",
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            detail="未传入 --sing-e2e，已跳过本机翻唱链路检查",
            metrics={"enabled": False},
        )

    explicit_dir = str(sing_dir or "").strip()
    env_dir = str(os.environ.get(SING_DIR_ENV_VAR) or "").strip()
    chosen_raw = explicit_dir or env_dir
    if not chosen_raw:
        return CheckResult(
            name="sing_lab_e2e",
            status="SKIPPED",
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            detail=f"未通过 --sing-dir 或环境变量 {SING_DIR_ENV_VAR} 提供服务目录，已跳过",
            metrics={"enabled": True, "dir_provided": False},
        )

    chosen_dir = Path(chosen_raw)
    if not chosen_dir.is_dir():
        status = "FAIL" if explicit_dir else "SKIPPED"
        return CheckResult(
            name="sing_lab_e2e",
            status=status,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            detail="指定的本机翻唱服务目录不存在",
            metrics={"enabled": True, "dir_exists": False},
        )

    import native_audio
    from sing_cover_capture import is_supported_plain_audio
    from sing_cover_engine import check_local_sing_health

    issues: list[str] = []
    metrics: dict[str, Any] = {"enabled": True, "dir_exists": True, "sing_url": sing_url}

    try:
        with tempfile.TemporaryDirectory(prefix="miku_real_smoke_sing_") as td:
            wav_path = Path(td) / "smoke_440hz_6s.wav"
            n_samples = _generate_sine_wav(wav_path, duration_sec=6.0, freq_hz=440.0, sample_rate=16000)
            metrics["synth_wav_samples"] = n_samples
            metrics["synth_wav_bytes"] = wav_path.stat().st_size
            metrics["plain_audio_supported"] = bool(is_supported_plain_audio(wav_path))
            clip = native_audio.decode_audio_to_pcm(wav_path, extract_envelope=False)
            metrics["synth_wav_duration_sec"] = round(clip.duration, 2) if clip is not None else 0.0
            if clip is None or abs(clip.duration - 6.0) > 0.05:
                issues.append("6 秒合成 WAV 自校验失败")

            healthy, summary, payload = check_local_sing_health(sing_url, timeout=3.0)
            metrics["health_ok"] = bool(healthy)
            metrics["health_summary"] = summary
            metrics["health_keys"] = sorted(payload.keys()) if isinstance(payload, dict) else []
            if not healthy:
                issues.append(f"/health 不可达或未就绪: {summary}")
    except Exception as exc:
        issues.append(f"翻唱链路检查异常: {type(exc).__name__}: {exc}")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if issues:
        return CheckResult(
            name="sing_lab_e2e",
            status="FAIL",
            elapsed_ms=elapsed_ms,
            detail="; ".join(issues),
            metrics=metrics,
        )
    return CheckResult(
        name="sing_lab_e2e",
        status="PASS",
        elapsed_ms=elapsed_ms,
        detail=f"6s 440Hz 合成 WAV 就绪, /health 连通: {metrics.get('health_summary', 'OK')}",
        metrics=metrics,
    )


# =============================================================================
# CLI 解析、主调度与报告输出
# =============================================================================


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MikuDesktop 真机 60 秒黑盒冒烟验收脚本（默认真实 Windows 图形平台）"
    )
    parser.add_argument(
        "--python",
        action="store_true",
        help="以 Python 环境验收源码工作区（未指定 --exe 时为默认模式）",
    )
    parser.add_argument(
        "--python-bin",
        type=Path,
        default=None,
        help="指定验收使用的 Python 解释器路径（默认优先仓库 .venv，其次 sys.executable）",
    )
    parser.add_argument(
        "--exe",
        type=Path,
        default=None,
        help="验收打包后的 MikuDesktop.exe（额外执行真实冻结 EXE 启动、单实例与干净退出检查）",
    )
    parser.add_argument(
        "--no-audio-hw",
        action="store_true",
        help="跳过真实声卡 waveOut 硬件发声测试（仍执行预烘焙解码与无声卡降级验收）",
    )
    parser.add_argument(
        "--sing-e2e",
        action="store_true",
        help="启用可选本机翻唱服务 /health + 6s 合成 WAV 连通校验",
    )
    parser.add_argument(
        "--sing-dir",
        type=str,
        default="",
        help=f"本机翻唱服务目录（省略时读取环境变量 {SING_DIR_ENV_VAR}；未提供则 SKIPPED）",
    )
    parser.add_argument(
        "--sing-url",
        type=str,
        default=DEFAULT_SING_URL,
        help="本机翻唱服务回环地址（默认 http://127.0.0.1:9882）",
    )
    parser.add_argument(
        "--offscreen",
        action="store_true",
        help="仅用于无头 CI：显式设置 QT_QPA_PLATFORM=offscreen（默认关闭，走真实桌面平台）",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="将完整结构化 JSON 验收报告写入指定文件路径",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_SUBPROCESS_TIMEOUT,
        help="单个子进程最大超时秒数（默认 45 秒）",
    )
    return parser.parse_args(argv)


def resolve_run_mode(args: argparse.Namespace) -> str:
    if args.exe is not None and args.python:
        return "both"
    if args.exe is not None:
        return "exe"
    return "python"


def run_all_checks(args: argparse.Namespace, *, repo_root: Path | None = None) -> dict[str, Any]:
    """顺序执行 6 大黑盒验收项并组装结构化报告字典。"""
    t_total0 = time.perf_counter()
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    mode = resolve_run_mode(args)
    py_bin = args.python_bin if args.python_bin is not None else default_python_executable(root)
    spawned_pids: list[int] = []

    checks: list[CheckResult] = [
        check_cold_start_and_hidpi_geometry(
            mode=mode,
            python_bin=py_bin,
            exe_path=args.exe,
            offscreen=bool(args.offscreen),
            timeout=float(args.timeout),
            repo_root=root,
            spawned_pids=spawned_pids,
        ),
        check_ambient_prebaked_and_waveout_audio(
            no_audio_hw=bool(args.no_audio_hw),
            exe_path=args.exe,
            repo_root=root,
        ),
        check_missing_addon_graceful_degrade(
            python_bin=py_bin,
            exe_path=args.exe,
            offscreen=bool(args.offscreen),
            timeout=float(args.timeout),
            repo_root=root,
            spawned_pids=spawned_pids,
        ),
        check_diagnostic_bundle_privacy_rescan(repo_root=root),
        check_single_instance_and_clean_exit(
            python_bin=py_bin,
            exe_path=args.exe,
            offscreen=bool(args.offscreen),
            timeout=float(args.timeout),
            repo_root=root,
            spawned_pids=spawned_pids,
        ),
        check_sing_lab_e2e(
            enabled=bool(args.sing_e2e),
            sing_dir=args.sing_dir,
            sing_url=args.sing_url,
        ),
    ]

    total_elapsed_ms = round((time.perf_counter() - t_total0) * 1000.0, 2)
    detected_qt_platform = (
        checks[0].metrics.get("qt_platform")
        or ("offscreen" if args.offscreen else ("windows" if os.name == "nt" else sys.platform))
    )
    ok = all(item.status != "FAIL" for item in checks)
    return {
        "ok": ok,
        "mode": mode,
        "platform": str(detected_qt_platform),
        "offscreen": bool(args.offscreen),
        "total_elapsed_ms": total_elapsed_ms,
        "checks": [item.to_dict() for item in checks],
    }


def format_summary_table(report: dict[str, Any]) -> str:
    """渲染清晰的中文终端验收汇总表。"""
    lines = [
        "=" * 88,
        (
            f"MikuDesktop 真机黑盒冒烟验收报告  "
            f"[模式: {report['mode']} | 平台: {report['platform']} | 总耗时: {report['total_elapsed_ms']:.1f} ms]"
        ),
        "=" * 88,
        f"{'状态':<10} {'检查项':<36} {'耗时(ms)':>10}  说明",
        "-" * 88,
    ]
    for item in report.get("checks", []):
        badge = f"[{item['status']}]"
        lines.append(
            f"{badge:<10} {item['name']:<36} {float(item['elapsed_ms']):>10.1f}  {item['detail']}"
        )
    lines.append("-" * 88)
    passed = sum(1 for c in report.get("checks", []) if c["status"] == "PASS")
    failed = sum(1 for c in report.get("checks", []) if c["status"] == "FAIL")
    skipped = sum(1 for c in report.get("checks", []) if c["status"] == "SKIPPED")
    verdict = "验收通过 (OK)" if report.get("ok") else "验收存在失败项 (FAILED)"
    lines.append(
        f"汇总结论：{verdict}  | PASS={passed}, FAIL={failed}, SKIPPED={skipped} | 总耗时={report['total_elapsed_ms']:.1f} ms"
    )
    lines.append("=" * 88)
    return "\n".join(lines)


def write_report_json(report: dict[str, Any], path: Path | str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    # 确保 Windows 终端 UTF-8 中文输出不乱码
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass

    args = parse_args(argv)
    report = run_all_checks(args)
    if args.report_json is not None:
        write_report_json(report, args.report_json)
    print(format_summary_table(report), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

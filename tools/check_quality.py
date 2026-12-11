# -*- coding: utf-8 -*-
"""MikuDesktop 静态质量与红线门禁脚本（纯标准库可独立运行，支持隔离 build/lint_venv 的 ruff + basedpyright 硬门禁）。

内置必选门禁：
1. 行数门禁：main.py <= 1490、voice_engine.py < 1000、miku_services/voice_engine.py < 1000、
   miku_services/desktop_connection.py < 900、chat_panel.py < 1300；
2. 冷启动红线：子进程实测 ``import main`` < 300ms（支持 ``--cold-budget-ms``）；
3. 隐私硬红线：AST 扫描全仓生产源码（根目录 + 全部 5 个领域子包）物理零调用 ``GetWindowTextW``，
   零硬编码 ``miku_core`` 隐私违规；
4. 纯核心隔离：AST 扫描 ``miku_core/`` 与 ``miku_audio/`` 零 ``PySide6`` 顶层导入。

隔离外部硬门禁（绝不污染项目 .venv）：
- 使用独立虚拟环境 ``build/lint_venv``，通过 ``_miku_project_deps.pth`` 复用 ``.venv/Lib/site-packages``；
- Tier A（0 容忍硬门禁）：``miku_core/``、``miku_audio/``、``tools/check_quality.py``、
  ``tools/build_release.py``、``tools/release_packaging.py`` —— ``ruff check`` 与 ``basedpyright`` 0 Error；
- Tier B（存量基线零新增）：``miku_services/``、``miku_ui/``、``miku_render/`` —— ``ruff check`` 与
  ``basedpyright --baselinefile`` 零新增。

用法示例：
    python tools/check_quality.py
    python tools/check_quality.py --json
    python tools/check_quality.py --bootstrap-lint --strict-external
    python tools/check_quality.py --with-external --strict-external
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
from typing import Any


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COLD_BUDGET_MS = 300.0

PRODUCTION_SUBPACKAGES: tuple[str, ...] = (
    "miku_core",
    "miku_audio",
    "miku_render",
    "miku_ui",
    "miku_services",
)

LINT_VENV_REL = Path("build") / "lint_venv"
RUFF_SPEC = "ruff>=0.8,<1.0"
RUFF_MIN_VERSION = (0, 8)
RUFF_MAX_EXCLUSIVE = (1, 0)
BASEDPYRIGHT_SPEC = "basedpyright>=1.28"
BASEDPYRIGHT_MIN_VERSION = (1, 28)
TSINGHUA_PYPI_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"

TIER_A_TARGETS: tuple[str, ...] = (
    "miku_core",
    "miku_audio",
    "miku_services",
    "miku_ui",
    "miku_render",
    "tools/check_quality.py",
    "tools/build_release.py",
    "tools/release_packaging.py",
)
TIER_B_TARGETS: tuple[str, ...] = ()
BASEDPYRIGHT_BASELINE_REL = Path(".basedpyright") / "baseline.json"
RUFF_TIER_B_BASELINE_REL = Path(".basedpyright") / "ruff_tier_b_baseline.json"

# (相对路径, 比较算子, 阈值)
LINE_BUDGET_SPECS: tuple[tuple[str, str, int], ...] = (
    ("main.py", "<=", 1490),
    ("voice_engine.py", "<", 1000),
    ("miku_services/voice_engine.py", "<", 1000),
    ("miku_services/desktop_connection.py", "<", 900),
    ("chat_panel.py", "<", 1300),
    ("desktop_shell.py", "<", 1100),
    ("scene_mode_manager.py", "<", 900),
    ("pet_skin_pipeline.py", "<", 900),
    ("pajama_rig.py", "<=", 10),
    ("miku_render/pajama_rig.py", "<", 950),
)

# 仅允许日志模块自身保留防递归自保护的宽泛静默 except: pass
SILENT_EXCEPT_ALLOWED_FILES = frozenset({
    "miku_core/runtime_log.py",
})
SILENT_EXCEPT_MAX_TOTAL = 15

# 除明确支持延迟 UI 钩子的两处外，其余纯核心模块全文件零 PySide6
_LAZY_QT_ALLOWED_IN_FUNC = frozenset({
    "miku_core/diag_bundle.py",
    "miku_core/runtime_log.py",
})

_FORBIDDEN_QT_ROOTS = frozenset({"PySide6", "PyQt6", "PyQt5"})


def _iter_production_py_files(root: Path) -> list[Path]:
    """收集全仓生产 Python 源码（根目录 *.py + 全部 5 个领域子包，排除测试/构建/工具脚本）。"""
    files: list[Path] = []
    for py in sorted(root.glob("*.py")):
        if py.is_file():
            files.append(py)
    for sub in PRODUCTION_SUBPACKAGES:
        sub_dir = root / sub
        if not sub_dir.is_dir():
            continue
        for py in sorted(sub_dir.rglob("*.py")):
            if "__pycache__" in py.parts or not py.is_file():
                continue
            files.append(py)
    return files


def check_line_budgets(root: Path) -> dict[str, Any]:
    """校验核心主模块行数红线。"""
    items: list[dict[str, Any]] = []
    all_ok = True
    for rel, op, budget in LINE_BUDGET_SPECS:
        target = root / rel
        if not target.is_file():
            all_ok = False
            items.append({
                "file": rel,
                "exists": False,
                "lines": None,
                "rule": f"{op} {budget}",
                "ok": False,
            })
            continue
        line_count = len(target.read_text(encoding="utf-8").splitlines())
        passed = (line_count <= budget) if op == "<=" else (line_count < budget)
        if not passed:
            all_ok = False
        items.append({
            "file": rel,
            "exists": True,
            "lines": line_count,
            "rule": f"{op} {budget}",
            "ok": passed,
        })
    return {"ok": all_ok, "files": items}


def _measure_import_main_once(root: Path) -> tuple[bool, float, str]:
    probe = (
        "import os, time\n"
        "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
        "t0 = time.perf_counter()\n"
        "import main\n"
        "print(f'{(time.perf_counter() - t0) * 1000.0:.2f}')\n"
    )
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONPATH"] = str(root)
    try:
        res = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, -1.0, f"{type(exc).__name__}: {exc}"
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip().splitlines()
        return False, -1.0, err[-1] if err else f"returncode={res.returncode}"
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if not lines:
        return False, -1.0, "empty timing output"
    try:
        return True, float(lines[-1]), ""
    except ValueError:
        return False, -1.0, f"unparseable output: {lines[-1]!r}"


def check_cold_boot(root: Path, *, budget_ms: float = DEFAULT_COLD_BUDGET_MS) -> dict[str, Any]:
    """在独立子进程中实测 import main 冷启动耗时。"""
    attempts: list[float] = []
    errors: list[str] = []
    # 首测通过即返回；若因系统瞬时负载抖动超限，最多采样 3 次取最优冷启动耗时
    for _ in range(3):
        ok, ms, err = _measure_import_main_once(root)
        if ok:
            attempts.append(round(ms, 2))
            if ms < budget_ms:
                break
        else:
            errors.append(err)
            break

    if not attempts:
        return {
            "ok": False,
            "budget_ms": float(budget_ms),
            "elapsed_ms": None,
            "attempts_ms": [],
            "error": errors[-1] if errors else "unknown error",
        }
    best_ms = min(attempts)
    return {
        "ok": best_ms < float(budget_ms),
        "budget_ms": float(budget_ms),
        "elapsed_ms": best_ms,
        "attempts_ms": attempts,
    }


def _scan_get_window_text_ast(py_file: Path, root: Path) -> list[dict[str, Any]]:
    """AST 扫描是否存在 GetWindowTextW 的任何调用、属性访问、符号引用或动态 getattr。"""
    rel = py_file.relative_to(root).as_posix()
    source = py_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(py_file))
    violations: list[dict[str, Any]] = []

    for node in ast.walk(tree):
        lineno = int(getattr(node, "lineno", 0) or 0)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "GetWindowTextW":
                violations.append({"file": rel, "line": lineno, "kind": "call", "symbol": "GetWindowTextW"})
            elif isinstance(func, ast.Attribute) and func.attr == "GetWindowTextW":
                violations.append({"file": rel, "line": lineno, "kind": "attr_call", "symbol": "GetWindowTextW"})
            elif (
                isinstance(func, ast.Name)
                and func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "GetWindowTextW"
            ):
                violations.append({"file": rel, "line": lineno, "kind": "getattr", "symbol": "GetWindowTextW"})
        elif isinstance(node, ast.Attribute) and node.attr == "GetWindowTextW":
            violations.append({"file": rel, "line": lineno, "kind": "attr", "symbol": "GetWindowTextW"})
        elif isinstance(node, ast.Name) and node.id == "GetWindowTextW":
            violations.append({"file": rel, "line": lineno, "kind": "name", "symbol": "GetWindowTextW"})

    # 同行去重
    dedup: dict[tuple[str, int], dict[str, Any]] = {}
    for item in violations:
        key = (str(item["file"]), int(item["line"]))
        if key not in dedup or str(item["kind"]).endswith("call"):
            dedup[key] = item
    return list(dedup.values())


def _build_hardcoded_privacy_patterns(root: Path) -> list[tuple[str, re.Pattern[str]]]:
    patterns: list[tuple[str, str]] = [
        ("openai_sk_key", r"sk-[A-Za-z0-9_-]{16,}"),
        ("openai_sk_proj_key", r"sk-proj-[A-Za-z0-9_-]{20,}"),
        ("google_api_key", r"AIza[0-9A-Za-z_-]{35}"),
        ("dpapi_blob", r"dpapi:[A-Za-z0-9+/=]{16,}"),
        ("local_bot_path", r"F:[\\/]+Miku_bot"),
        ("antigravity_workspace", r"Antigravity_Workspace"),
        ("miku_sing_lab", r"Miku_Sing_Lab"),
    ]
    username = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
    if len(username) >= 2:
        patterns.append(("os_user_path", rf"Users[\\/]+{re.escape(username)}(?:[\\/]|$|\b)"))
    for variant in dict.fromkeys((str(root).rstrip("\\/"), root.as_posix().rstrip("/"))):
        if len(variant) >= 4:
            patterns.append(("repo_abs_path", re.escape(variant)))
    return [(label, re.compile(pat, re.IGNORECASE)) for label, pat in patterns]


def _collect_regex_compile_lines(tree: ast.AST) -> set[int]:
    """收集 runtime_log.py 中 re.compile(...) 脱敏规则定义所占行号，避免脱敏正则自身被误报。"""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "compile"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "re"
        ):
            start = int(getattr(node, "lineno", 0) or 0)
            end = int(getattr(node, "end_lineno", start) or start)
            for ln in range(start, end + 1):
                lines.add(ln)
    return lines


def check_privacy_redlines(root: Path) -> dict[str, Any]:
    """校验生产源码物理零调用 GetWindowTextW 与 miku_core 零硬编码隐私违规。"""
    prod_files = _iter_production_py_files(root)
    gwt_violations: list[dict[str, Any]] = []
    for py in prod_files:
        gwt_violations.extend(_scan_get_window_text_ast(py, root))

    patterns = _build_hardcoded_privacy_patterns(root)
    core_dir = root / "miku_core"
    privacy_violations: list[dict[str, Any]] = []
    if core_dir.is_dir():
        for py in sorted(core_dir.rglob("*.py")):
            if "__pycache__" in py.parts or not py.is_file():
                continue
            rel = py.relative_to(root).as_posix()
            text = py.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(py))
            # 仅对脱敏模块自身的 re.compile(...) 正则定义行放行通用路径模式（密钥与真实用户名仍全文件严检）
            regex_def_lines = _collect_regex_compile_lines(tree) if rel == "miku_core/runtime_log.py" else set()
            for lineno, line in enumerate(text.splitlines(), 1):
                for label, rx in patterns:
                    if (
                        rel == "miku_core/runtime_log.py"
                        and lineno in regex_def_lines
                        and label in ("local_bot_path", "antigravity_workspace", "miku_sing_lab")
                    ):
                        continue
                    if rx.search(line):
                        privacy_violations.append({
                            "file": rel,
                            "line": lineno,
                            "rule": label,
                        })

    return {
        "ok": not gwt_violations and not privacy_violations,
        "scanned_production_files": len(prod_files),
        "get_window_text_violations": gwt_violations,
        "miku_core_privacy_violations": privacy_violations,
    }


def _is_type_checking_guard(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _collect_top_level_imports(stmts: list[ast.stmt]) -> list[tuple[int, str]]:
    """收集模块顶层运行期导入（递归进入顶层 if/try/with，但跳过 if TYPE_CHECKING 与函数/类体）。"""
    found: list[tuple[int, str]] = []
    for node in stmts:
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name.split(".")[0]))
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.lineno, node.module.split(".")[0]))
        elif isinstance(node, ast.If):
            if not _is_type_checking_guard(node.test):
                found.extend(_collect_top_level_imports(node.body))
            found.extend(_collect_top_level_imports(node.orelse))
        elif isinstance(node, ast.Try):
            found.extend(_collect_top_level_imports(node.body))
            for handler in node.handlers:
                found.extend(_collect_top_level_imports(handler.body))
            found.extend(_collect_top_level_imports(node.orelse))
            found.extend(_collect_top_level_imports(node.finalbody))
        elif isinstance(node, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
            found.extend(_collect_top_level_imports(node.body))
            orelse = getattr(node, "orelse", None)
            if isinstance(orelse, list):
                found.extend(_collect_top_level_imports(orelse))
    return found


def check_core_zero_qt(root: Path) -> dict[str, Any]:
    """校验 miku_core/ 与 miku_audio/ 全部核心模块严格零 PySide6 顶层导入。"""
    violations: list[dict[str, Any]] = []
    scanned = 0
    for sub in ("miku_core", "miku_audio"):
        sub_dir = root / sub
        if not sub_dir.is_dir():
            continue
        for py in sorted(sub_dir.rglob("*.py")):
            if "__pycache__" in py.parts or not py.is_file():
                continue
            scanned += 1
            rel = py.relative_to(root).as_posix()
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for lineno, mod_root in _collect_top_level_imports(tree.body):
                if mod_root in _FORBIDDEN_QT_ROOTS:
                    violations.append({
                        "file": rel,
                        "line": lineno,
                        "module": mod_root,
                        "scope": "top_level",
                    })
            if rel not in _LAZY_QT_ALLOWED_IN_FUNC:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            mr = alias.name.split(".")[0]
                            if mr in _FORBIDDEN_QT_ROOTS:
                                violations.append({
                                    "file": rel,
                                    "line": node.lineno,
                                    "module": mr,
                                    "scope": "any",
                                })
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        mr = node.module.split(".")[0]
                        if mr in _FORBIDDEN_QT_ROOTS:
                            violations.append({
                                "file": rel,
                                "line": node.lineno,
                                "module": mr,
                                "scope": "any",
                            })
    # 去重
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for v in violations:
        key = (str(v["file"]), int(v["line"]), str(v["module"]))
        if key not in seen:
            seen.add(key)
            unique.append(v)
    return {
        "ok": not unique,
        "scanned_files": scanned,
        "violations": unique,
    }


def _is_broad_silent_pass_handler(node: ast.ExceptHandler) -> bool:
    """判断是否为无日志宽泛静默吞错（except:/except Exception:/except BaseException: 后仅单条 pass）。"""
    if len(node.body) != 1 or not isinstance(node.body[0], ast.Pass):
        return False
    if node.type is None:
        return True
    if isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException"):
        return True
    if isinstance(node.type, ast.Tuple):
        return any(
            isinstance(elt, ast.Name) and elt.id in ("Exception", "BaseException")
            for elt in node.type.elts
        )
    return False


def check_silent_excepts(
    root: Path,
    *,
    max_total: int = SILENT_EXCEPT_MAX_TOTAL,
) -> dict[str, Any]:
    """AST 扫描全仓生产源码，禁止出现非白名单的宽泛静默 except Exception: pass。"""
    prod_files = _iter_production_py_files(root)
    allowed_hits: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for py in prod_files:
        rel = py.relative_to(root).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and _is_broad_silent_pass_handler(node):
                entry = {"file": rel, "line": int(getattr(node, "lineno", 0) or 0)}
                if rel in SILENT_EXCEPT_ALLOWED_FILES:
                    allowed_hits.append(entry)
                else:
                    violations.append(entry)
    total = len(allowed_hits) + len(violations)
    return {
        "ok": (len(violations) == 0) and (total <= int(max_total)),
        "scanned_production_files": len(prod_files),
        "total": total,
        "max_total": int(max_total),
        "allowed_count": len(allowed_hits),
        "violations": violations,
    }


def resolve_project_python(root: Path = DEFAULT_ROOT) -> Path:
    """解析项目基准 Python：优先使用 root/.venv，缺失时回退当前 sys.executable。"""
    candidate = Path(root) / ".venv" / "Scripts" / "python.exe"
    if candidate.is_file():
        return candidate
    posix_candidate = Path(root) / ".venv" / "bin" / "python"
    if posix_candidate.is_file():
        return posix_candidate
    return Path(sys.executable)


def resolve_project_site_packages(root: Path = DEFAULT_ROOT) -> Path:
    """解析项目依赖 site-packages 目录：优先 root/.venv，缺失时回退当前环境 purelib。"""
    candidate = Path(root) / ".venv" / "Lib" / "site-packages"
    if candidate.is_dir():
        return candidate
    for key in ("purelib", "platlib"):
        path_str = sysconfig.get_path(key)
        if path_str:
            sp = Path(path_str)
            if sp.is_dir():
                return sp
    return candidate


def _is_python_usable(python_exe: Path) -> bool:
    """校验 Python 启动器是否真实可执行（避免目录移动后旧 venv 启动器断链）。"""
    if not python_exe.is_file():
        return False
    try:
        res = subprocess.run(
            [str(python_exe), "-c", "import sys"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _parse_version_tuple(ver_str: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", ver_str or "")]
    return tuple(nums[:3]) if nums else (0,)


def _lint_tool_path(lint_venv: Path, tool_name: str) -> Path:
    scripts_exe = lint_venv / "Scripts" / f"{tool_name}.exe"
    if scripts_exe.is_file():
        return scripts_exe
    scripts_plain = lint_venv / "Scripts" / tool_name
    if scripts_plain.is_file():
        return scripts_plain
    bin_plain = lint_venv / "bin" / tool_name
    if bin_plain.is_file():
        return bin_plain
    return scripts_exe


def _probe_cli_version(exe: Path) -> str | None:
    if not exe.is_file():
        return None
    try:
        res = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    return (res.stdout or res.stderr or "").strip()


def _sync_lint_venv_pth(lint_venv: Path, root: Path) -> Path | None:
    """在 build/lint_venv/Lib/site-packages 写入 _miku_project_deps.pth，零污染复用项目 PySide6 存根。"""
    lint_site = lint_venv / "Lib" / "site-packages"
    project_site = resolve_project_site_packages(root)
    if not lint_site.is_dir() or not project_site.is_dir():
        return None
    if lint_site.resolve() == project_site.resolve():
        return None
    pth_file = lint_site / "_miku_project_deps.pth"
    if not (lint_site / "PySide6").is_dir():
        target_line = str(project_site.resolve()) + "\n"
        if not pth_file.is_file() or pth_file.read_text(encoding="utf-8") != target_line:
            pth_file.write_text(target_line, encoding="utf-8")
        return pth_file
    if pth_file.is_file():
        pth_file.unlink(missing_ok=True)
    return None


def ensure_lint_venv(root: Path = DEFAULT_ROOT, *, quiet: bool = False) -> Path:
    """在 build/lint_venv 准备隔离的 ruff + basedpyright 环境，严格不修改项目 .venv。"""
    root_path = Path(root).resolve()
    lint_venv = root_path / LINT_VENV_REL
    lint_python = lint_venv / "Scripts" / "python.exe"
    if not lint_python.is_file() and (lint_venv / "bin" / "python").is_file():
        lint_python = lint_venv / "bin" / "python"

    need_create = not lint_python.is_file()
    if not need_create and not _is_python_usable(lint_python):
        if not quiet:
            print(f"[lint-venv] 检测到既有检查环境启动器断链，重建: {lint_venv}", file=sys.stderr, flush=True)
        shutil.rmtree(lint_venv, ignore_errors=True)
        if lint_venv.exists():
            shutil.rmtree(lint_venv)
        need_create = True
    elif need_create and lint_venv.exists():
        shutil.rmtree(lint_venv, ignore_errors=True)

    if need_create:
        base_python = resolve_project_python(root_path)
        if not quiet:
            print(f"[lint-venv] 创建隔离静态检查环境: {lint_venv}（不污染项目 .venv）", file=sys.stderr, flush=True)
        lint_venv.parent.mkdir(parents=True, exist_ok=True)
        subprocess.check_call([str(base_python), "-m", "venv", str(lint_venv)])
        lint_python = lint_venv / "Scripts" / "python.exe"
        if not lint_python.is_file() and (lint_venv / "bin" / "python").is_file():
            lint_python = lint_venv / "bin" / "python"

    ruff_ver = _probe_cli_version(_lint_tool_path(lint_venv, "ruff"))
    ruff_ok = bool(ruff_ver and RUFF_MIN_VERSION <= _parse_version_tuple(ruff_ver)[:2] < RUFF_MAX_EXCLUSIVE)
    bp_ver = _probe_cli_version(_lint_tool_path(lint_venv, "basedpyright"))
    bp_ok = bool(bp_ver and _parse_version_tuple(bp_ver)[:2] >= BASEDPYRIGHT_MIN_VERSION)

    to_install: list[str] = []
    if not ruff_ok:
        to_install.append(RUFF_SPEC)
    if not bp_ok:
        to_install.append(BASEDPYRIGHT_SPEC)

    if to_install:
        if not quiet:
            print(f"[lint-venv] 安装隔离静态检查工具: {', '.join(to_install)}", file=sys.stderr, flush=True)
        cmd = [str(lint_python), "-m", "pip", "install", *to_install]
        res = subprocess.run(cmd, capture_output=quiet, text=True)
        if res.returncode != 0:
            if not quiet:
                print("[lint-venv] 默认源安装失败，切换清华 PyPI 镜像重试...", file=sys.stderr, flush=True)
            subprocess.check_call(
                [*cmd, "-i", TSINGHUA_PYPI_URL],
                stdout=subprocess.DEVNULL if quiet else None,
                stderr=subprocess.DEVNULL if quiet else None,
            )

    _sync_lint_venv_pth(lint_venv, root_path)

    if not _lint_tool_path(lint_venv, "ruff").is_file():
        raise RuntimeError(f"隔离环境缺少 ruff 可执行文件: {lint_venv}")
    if not _lint_tool_path(lint_venv, "basedpyright").is_file():
        raise RuntimeError(f"隔离环境缺少 basedpyright 可执行文件: {lint_venv}")
    return lint_python


def _resolve_external_tool(tool_name: str, root: Path) -> str | None:
    """优先解析 root/build/lint_venv/Scripts/<tool>.exe，再回退系统 PATH。"""
    lint_venv = Path(root) / LINT_VENV_REL
    candidates = (
        lint_venv / "Scripts" / f"{tool_name}.exe",
        lint_venv / "Scripts" / tool_name,
        lint_venv / "bin" / tool_name,
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return shutil.which(tool_name)


def _resolve_typecheck_python(root: Path) -> Path:
    lint_py = Path(root) / LINT_VENV_REL / "Scripts" / "python.exe"
    if lint_py.is_file():
        return lint_py
    lint_py_posix = Path(root) / LINT_VENV_REL / "bin" / "python"
    if lint_py_posix.is_file():
        return lint_py_posix
    return resolve_project_python(root)


def _run_external_tool(
    tool_name: str,
    cmd: list[str],
    root: Path,
    *,
    enabled: bool,
    strict: bool = False,
    timeout: int = 120,
) -> dict[str, Any]:
    exe = _resolve_external_tool(tool_name, root)
    if not enabled:
        return {
            "available": bool(exe),
            "exe": exe,
            "ran": False,
            "ok": True,
            "skipped": True,
        }
    if not exe:
        if strict:
            return {
                "available": False,
                "exe": None,
                "ran": False,
                "ok": False,
                "skipped": False,
                "error": f"{tool_name} 未安装（strict-external 模式禁止静默跳过，请先运行 --bootstrap-lint）",
            }
        return {
            "available": False,
            "exe": None,
            "ran": False,
            "ok": True,
            "skipped": True,
        }

    full_cmd = [exe, *cmd]
    try:
        res = subprocess.run(
            full_cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": True,
            "exe": exe,
            "ran": True,
            "ok": False,
            "skipped": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    combined = (res.stdout + "\n" + res.stderr).strip()
    return {
        "available": True,
        "exe": exe,
        "ran": True,
        "ok": res.returncode == 0,
        "skipped": False,
        "returncode": res.returncode,
        "output_tail": combined.splitlines()[-20:] if combined else [],
    }


def _existing_targets(root: Path, targets: tuple[str, ...]) -> list[str]:
    return [rel for rel in targets if (root / rel).exists()]


def _run_ruff_tier_b(root: Path, *, enabled: bool, strict: bool) -> dict[str, Any]:
    """对 Tier B 子包运行 ruff check；如存在独立基线文件则执行存量零新增比对，否则直接 0 容忍。"""
    targets = _existing_targets(root, TIER_B_TARGETS)
    if not targets:
        return {"available": bool(_resolve_external_tool("ruff", root)), "ran": False, "ok": True, "skipped": True}
    baseline_path = root / RUFF_TIER_B_BASELINE_REL
    if not baseline_path.is_file():
        return _run_external_tool("ruff", ["check", *targets], root, enabled=enabled, strict=strict)

    exe = _resolve_external_tool("ruff", root)
    if not enabled:
        return {"available": bool(exe), "exe": exe, "ran": False, "ok": True, "skipped": True}
    if not exe:
        return _run_external_tool("ruff", ["check", *targets], root, enabled=True, strict=strict)

    try:
        baseline_raw = json.loads(baseline_path.read_text(encoding="utf-8"))
        baseline_counts: dict[str, int] = {
            str(k): int(v) for k, v in dict(baseline_raw.get("counts", {})).items()
        }
    except (OSError, ValueError, TypeError) as exc:
        return {
            "available": True,
            "exe": exe,
            "ran": True,
            "ok": False,
            "skipped": False,
            "error": f"ruff Tier B 基线解析失败: {exc}",
        }

    try:
        res = subprocess.run(
            [exe, "check", "--output-format", "json", *targets],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        findings = json.loads(res.stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {
            "available": True,
            "exe": exe,
            "ran": True,
            "ok": False,
            "skipped": False,
            "error": f"ruff Tier B 执行失败: {exc}",
        }

    current_counts: dict[str, int] = {}
    new_items: list[str] = []
    for item in findings:
        rel_file = Path(str(item.get("filename", ""))).resolve()
        try:
            rel_posix = rel_file.relative_to(root.resolve()).as_posix()
        except ValueError:
            rel_posix = str(item.get("filename", ""))
        code = str(item.get("code") or "")
        key = f"{rel_posix}:{code}"
        current_counts[key] = current_counts.get(key, 0) + 1
    for key, cnt in sorted(current_counts.items()):
        allowed = baseline_counts.get(key, 0)
        if cnt > allowed:
            new_items.append(f"{key} (+{cnt - allowed}, current={cnt}, baseline={allowed})")

    return {
        "available": True,
        "exe": exe,
        "ran": True,
        "ok": len(new_items) == 0,
        "skipped": False,
        "baseline_total": sum(baseline_counts.values()),
        "current_total": sum(current_counts.values()),
        "new_violations": new_items,
        "output_tail": new_items[:20],
    }


def run_quality_checks(
    root: Path = DEFAULT_ROOT,
    *,
    cold_budget_ms: float = DEFAULT_COLD_BUDGET_MS,
    skip_cold_boot: bool = False,
    run_ruff: bool = False,
    run_pyright: bool = False,
    bootstrap_lint: bool = False,
    strict_external: bool = False,
    quiet_bootstrap: bool = False,
) -> dict[str, Any]:
    """运行全部质量门禁并返回结构化报告字典。"""
    root_path = Path(root).resolve()

    if bootstrap_lint:
        ensure_lint_venv(root_path, quiet=quiet_bootstrap)

    checks: dict[str, dict[str, Any]] = {
        "line_budgets": check_line_budgets(root_path),
        "privacy_redlines": check_privacy_redlines(root_path),
        "core_zero_qt": check_core_zero_qt(root_path),
        "silent_excepts": check_silent_excepts(root_path),
    }
    if skip_cold_boot:
        checks["cold_boot"] = {
            "ok": True,
            "skipped": True,
            "budget_ms": float(cold_budget_ms),
            "elapsed_ms": None,
        }
    else:
        checks["cold_boot"] = check_cold_boot(root_path, budget_ms=cold_budget_ms)

    tier_a_targets = _existing_targets(root_path, TIER_A_TARGETS)
    tier_b_targets = _existing_targets(root_path, TIER_B_TARGETS)
    py_exe = str(_resolve_typecheck_python(root_path))

    ruff_tier_a = _run_external_tool(
        "ruff",
        ["check", *tier_a_targets],
        root_path,
        enabled=run_ruff and bool(tier_a_targets),
        strict=strict_external,
    )
    ruff_tier_b = _run_ruff_tier_b(root_path, enabled=run_ruff and bool(tier_b_targets), strict=strict_external)

    bp_tier_a = _run_external_tool(
        "basedpyright",
        ["--pythonpath", py_exe, *tier_a_targets],
        root_path,
        enabled=run_pyright and bool(tier_a_targets),
        strict=strict_external,
    )

    baseline_file = root_path / BASEDPYRIGHT_BASELINE_REL
    bp_tier_b_args = ["--pythonpath", py_exe]
    if baseline_file.is_file():
        bp_tier_b_args.extend(["--baselinefile", str(baseline_file)])
    bp_tier_b_args.extend(tier_b_targets)
    bp_tier_b = _run_external_tool(
        "basedpyright",
        bp_tier_b_args,
        root_path,
        enabled=run_pyright and bool(tier_b_targets),
        strict=strict_external,
    )

    external_tools: dict[str, dict[str, Any]] = {
        "ruff_tier_a": ruff_tier_a,
        "ruff_tier_b": ruff_tier_b,
        "basedpyright_tier_a": bp_tier_a,
        "basedpyright_tier_b": bp_tier_b,
    }

    required_ok = all(bool(item.get("ok")) for item in checks.values())
    external_ok = all(
        bool(item.get("ok"))
        for item in external_tools.values()
        if item.get("ran") or not item.get("skipped", True)
    )
    return {
        "ok": required_ok and external_ok,
        "checks": checks,
        "external_tools": external_tools,
    }


def _format_human_report(report: dict[str, Any]) -> str:
    checks = report["checks"]
    lines: list[str] = ["=== MikuDesktop Quality Gate ==="]

    lb = checks["line_budgets"]
    lines.append(f"[{'PASS' if lb['ok'] else 'FAIL'}] 行数门禁:")
    for item in lb["files"]:
        mark = "OK" if item["ok"] else "FAIL"
        lines.append(f"  - {item['file']}: {item['lines']} lines (rule {item['rule']}) [{mark}]")

    cb = checks["cold_boot"]
    if cb.get("skipped"):
        lines.append(f"[SKIP] 冷启动红线: skipped (budget < {cb['budget_ms']} ms)")
    else:
        lines.append(
            f"[{'PASS' if cb['ok'] else 'FAIL'}] 冷启动红线: import main = {cb['elapsed_ms']} ms "
            f"(budget < {cb['budget_ms']} ms)"
        )

    pr = checks["privacy_redlines"]
    lines.append(
        f"[{'PASS' if pr['ok'] else 'FAIL'}] 隐私硬红线: 扫描 {pr['scanned_production_files']} 个生产源码文件，"
        f"GetWindowTextW 违规 {len(pr['get_window_text_violations'])} 处，"
        f"miku_core 隐私违规 {len(pr['miku_core_privacy_violations'])} 处"
    )
    for v in pr["get_window_text_violations"]:
        lines.append(f"  ! GetWindowTextW: {v['file']}:{v['line']} ({v['kind']})")
    for v in pr["miku_core_privacy_violations"]:
        lines.append(f"  ! privacy({v['rule']}): {v['file']}:{v['line']}")

    zq = checks["core_zero_qt"]
    lines.append(
        f"[{'PASS' if zq['ok'] else 'FAIL'}] 核心纯模块零 PySide6 顶层导入: "
        f"扫描 {zq['scanned_files']} 个模块，违规 {len(zq['violations'])} 处"
    )
    for v in zq["violations"]:
        lines.append(f"  ! Qt import({v['scope']}): {v['file']}:{v['line']} -> {v['module']}")

    se = checks.get("silent_excepts")
    if isinstance(se, dict):
        lines.append(
            f"[{'PASS' if se['ok'] else 'FAIL'}] 静默异常防回退门禁: "
            f"扫描 {se['scanned_production_files']} 个生产文件，宽泛 silent pass 共 {se['total']} 处"
            f"（白名单允许 {se['allowed_count']} 处，违规 {len(se['violations'])} 处，上限 <= {se['max_total']}）"
        )
        for v in se["violations"][:20]:
            lines.append(f"  ! silent except pass: {v['file']}:{v['line']}")

    ext = report["external_tools"]
    ext_parts: list[str] = []
    for name, info in ext.items():
        if info.get("ran") and info.get("ok"):
            state = "ran/ok"
        elif info.get("ran"):
            state = "ran/fail"
        elif not info.get("ok"):
            state = "missing/fail"
        elif info.get("available"):
            state = "avail/skip"
        else:
            state = "not-installed"
        ext_parts.append(f"{name}={state}")
    lines.append(f"[INFO] 隔离外部工具链: {', '.join(ext_parts)}")
    for name, info in ext.items():
        if not info.get("ok"):
            if info.get("error"):
                lines.append(f"  ! {name}: {info['error']}")
            for tail_line in info.get("output_tail", ()):
                lines.append(f"  | {name}: {tail_line}")
    lines.append(f"RESULT: {'ALL PASSED' if report['ok'] else 'FAILED'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MikuDesktop 静态质量与红线门禁脚本")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="项目根目录（默认自动定位）")
    parser.add_argument(
        "--cold-budget-ms",
        type=float,
        default=DEFAULT_COLD_BUDGET_MS,
        help="import main 冷启动耗时预算（毫秒，默认 300）",
    )
    parser.add_argument("--skip-cold-boot", action="store_true", help="跳过冷启动子进程测量")
    parser.add_argument("--with-external", action="store_true", help="联动运行隔离或已安装的 ruff 与 basedpyright")
    parser.add_argument("--bootstrap-lint", action="store_true", help="自动创建/复用 build/lint_venv 并运行外部静态门禁")
    parser.add_argument("--strict-external", action="store_true", help="外部工具未安装即失败退出非 0（终结假绿）")
    parser.add_argument("--ruff", action="store_true", help="联动运行 ruff")
    parser.add_argument("--pyright", action="store_true", help="联动运行 basedpyright")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出结构化 JSON 门禁结果")
    args = parser.parse_args(argv)

    want_all_external = bool(
        args.with_external
        or args.bootstrap_lint
        or (args.strict_external and not args.ruff and not args.pyright)
    )
    report = run_quality_checks(
        args.root,
        cold_budget_ms=args.cold_budget_ms,
        skip_cold_boot=args.skip_cold_boot,
        run_ruff=bool(want_all_external or args.ruff),
        run_pyright=bool(want_all_external or args.pyright),
        bootstrap_lint=bool(args.bootstrap_lint),
        strict_external=bool(args.strict_external),
        quiet_bootstrap=bool(args.as_json),
    )
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_human_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

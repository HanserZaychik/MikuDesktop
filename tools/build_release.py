# -*- coding: utf-8 -*-
"""
MikuDesktop 免装 Python 绿色便携版自动化构建、高保真瘦身、分层打包、增量补丁、清单同步与隐私审计工具

功能：
  1. 在独立构建虚拟环境（build/pyi_venv）中锁定安装 pyinstaller>=6.10,<7.0，
     通过 .pth 无缝复用项目 .venv（或系统/Conda 等当前 Python 环境）依赖，
     并在旧 pyi_venv 启动器断链时自动重建；
  2. 精准打包 MikuDesktop.exe（onedir 无黑框 GUI + --noupx + miku.ico），剥离无用重型 Qt 模块与离线烘焙模块，
     自动补齐 WebP/GIF/TLS 插件并剔除 13 个冗余 DLL（含 _internal/Qt6Svg.dll，合计约 22.8 MB）；
  3. 拷贝纯净运行时资产（精准剔除开发孤儿源图与睡衣 9 套流式动作废弃散帧，严格保护 assets/fonts/ 四款开源字体、
     assets/voice_pack/ 72 句离线初音语音包、assets/ambient/ 预烘焙白噪音与 assets/skin_manifest.json）、
     表情包、4 个音乐联动工具与 bridge.py，并将开源声明与 Markdown 说明书归整至 docs/；
  4. 调用 optimize_release_assets.py 执行档位 B2 高保真增量瘦身（支持 --skip-optimize 调试开关）；
  5. 生成纯净无乱码的一键快捷方式/自启脚本，以及修复列表编号后的精美离线 HTML 说明书（委托 tools/release_packaging.py）；
  6. 执行动态隐私安全审计（委托 tools/release_privacy.py）；
  7. 执行 MikuDesktop.exe --smoke-test --offline 真机冒烟启动验收（兼容 full 与 core 精简版零崩溃降级验收）；
  8. 支持 --edition full|core|addons|all 分层确定性打包、file_manifest 生成、--patch-from 原子校验增量补丁包构建及统一 release/SHA256SUMS.txt。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_core.app_meta import APP_SEMVER, APP_VERSION

BUILD_DIR = ROOT / "build"
RELEASE_ROOT = ROOT / "release"
PUBLIC_RELEASE_SUBDIR = "github_public"
DEFAULT_PUBLIC_REPO = "HanserZaychik/MikuDesktop"
DIST_APP_DIR = RELEASE_ROOT / "MikuDesktop"
VERSION = APP_VERSION
OUT_ZIP = RELEASE_ROOT / f"MikuDesktop_Windows_Portable_{VERSION}.zip"
CORE_ZIP = RELEASE_ROOT / f"MikuDesktop_Core_{VERSION}.zip"
ADDON_PAJAMA_ZIP = RELEASE_ROOT / f"MikuDesktop_Addon_PajamaClips_{VERSION}.zip"
ADDON_FESTIVAL_ZIP = RELEASE_ROOT / f"MikuDesktop_Addon_FestivalIdle_{VERSION}.zip"
PATCH_ZIP = RELEASE_ROOT / f"MikuDesktop_Patch_to_{VERSION}.zip"
SHA256SUMS_PATH = RELEASE_ROOT / "SHA256SUMS.txt"
ASSET_OPT_CACHE = BUILD_DIR / "asset_opt_cache"
VENV_SITE = ROOT / ".venv" / "Lib" / "site-packages"
VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PYI_VENV = BUILD_DIR / "pyi_venv"
PYINSTALLER_SPEC = "pyinstaller>=6.10,<7.0"
PYI_MIN_VERSION = (6, 10)
PYI_MAX_EXCLUSIVE = (7, 0)

if __package__:
    from . import release_packaging as _release_packaging
    from . import release_privacy as _release_privacy
    from . import sync_packaging_manifests as _sync_packaging_manifests
else:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    import release_packaging as _release_packaging
    import release_privacy as _release_privacy
    import sync_packaging_manifests as _sync_packaging_manifests

DETERMINISTIC_ZIP_DATETIME = _release_packaging.DETERMINISTIC_ZIP_DATETIME
STORE_EXTS = _release_packaging.STORE_EXTS
_build_apply_patch_ps1 = _release_packaging._build_apply_patch_ps1
_collect_dist_entries = _release_packaging._collect_dist_entries
_inline_md = _release_packaging._inline_md
_leading_spaces = _release_packaging._leading_spaces
_next_non_empty = _release_packaging._next_non_empty
_sha256_file = _release_packaging._sha256_file
_strip_core_addons_in_place = _release_packaging._strip_core_addons_in_place
_write_deterministic_zip = _release_packaging._write_deterministic_zip
adapt_manual_for_public_safe = _release_packaging.adapt_manual_for_public_safe
is_core_excluded_asset = _release_packaging.is_core_excluded_asset
is_festival_idle_addon_asset = _release_packaging.is_festival_idle_addon_asset
is_pajama_clips_addon_asset = _release_packaging.is_pajama_clips_addon_asset
_UNSET = object()

STICKER_SRC_CANDIDATES = (
    ROOT / "表情包",
    ROOT.parent / "Miku_bot" / "表情包",
)

# 仅复制 4 个音乐联动必需的运行时工具文件（已移除废弃的 QQSessionVolume.cs，绝不打入录制/构图开发脚本）
RUNTIME_TOOLS = (
    "watch_qq_music.ps1",
    "control_qq_music.ps1",
    "open_qq_playlist.ps1",
    "QQPlaylistControls.cs",
)

# 运行时白名单领域子包（随包递归纳入 PyInstaller hiddenimports，保持空导入以守住冷启动红线）
RUNTIME_PACKAGES = (
    "miku_core",
    "miku_audio",
    "miku_render",
    "miku_ui",
    "miku_services",
)

# 确认运行时 0 引用的离线资产烘焙模块（仅离线构建/构图单测使用）
OFFLINE_BAKE_MODULES = (
    "skirt_turn_art",
    "skirt_step",
    "skirt_step_cloth",
    "skirt_lining",
)

# 剥离本项目完全不使用的重型 Qt、离线烘焙模块与开发库，大幅缩减绿色包体积
EXCLUDED_MODULES = (
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtSql",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtUiTools",
    "PySide6.QtXml",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtDBus",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "numpy",
    "PIL",
    "scipy",
    "tools.bake",
    *OFFLINE_BAKE_MODULES,
)

# PyInstaller 输出目录 _internal/ 下实证无运行时依赖的 13 个冗余 DLL（含 PyInstaller 6.x 顶层 Qt6Svg.dll，合计约 22.8 MB）
REDUNDANT_INTERNAL_FILES = (
    Path("PySide6/opengl32sw.dll"),
    Path("PySide6/Qt6Svg.dll"),
    Path("Qt6Svg.dll"),
    Path("PySide6/plugins/platforms/qdirect2d.dll"),
    Path("PySide6/plugins/platforms/qminimal.dll"),
    Path("PySide6/plugins/imageformats/qsvg.dll"),
    Path("PySide6/plugins/imageformats/qtiff.dll"),
    Path("PySide6/plugins/imageformats/qicns.dll"),
    Path("PySide6/plugins/imageformats/qtga.dll"),
    Path("PySide6/plugins/imageformats/qwbmp.dll"),
    Path("PySide6/plugins/iconengines/qsvgicon.dll"),
    Path("PySide6/plugins/generic/qtuiotouchplugin.dll"),
    Path("PySide6/plugins/networkinformation/qnetworklistmanager.dll"),
)

# 睡衣 9 套流式动作目录（运行时统一消费 clip_v2.zip / clip.zip，目录内废弃散帧 .webp 需剔除）
_PAJAMA_STREAM_ACTIONS = frozenset(
    {
        "baseball",
        "boxing",
        "dj",
        "eating",
        "gaming",
        "maracas",
        "pet_cat",
        "singing",
        "tambourine",
    }
)

# 发布包必须完整存在的内置四款开源字体及开源协议文件
BUILTIN_FONT_FILES = (
    "assets/fonts/LXGWNeoXiHei.ttf",
    "assets/fonts/Inter-TabularNums.ttf",
    "assets/fonts/LXGWWenKaiLite-Regular.ttf",
    "assets/fonts/XuandongKaishu.ttf",
    "assets/fonts/OFL.txt",
)

# 精确孤儿匹配辅助常量
_ORPHAN_EXACT_ASSETS = frozenset(
    {
        "miku-atlas.png",
        "atlas.json",
        "miku-rig-sources.json",
        "taskbar-seat/lower-leg-source.png",
        "fan-cels/raise-2.png",
        "fan-cels/raise-3.png",
        "swing/grasp.webp",
        "swing/plank.webp",
        "swing/sole.webp",
    }
)
_IDLE_KEY_PNG_RE = re.compile(r"^0[0-8]\.png$")

SKIP_FILE_SUFFIXES = (".bak", ".tmp", ".log", ".pyc", ".pyo")
SKIP_FILENAMES = (".ds_store", "thumbs.db", "desktop.ini")


def build_privacy_patterns(
    *,
    username: str | None = None,
    root: Path | None = None,
) -> tuple[str, ...]:
    """动态构建隐私红线正则列表（委托 tools/release_privacy.py，自动跟踪本模块 ROOT）。"""
    return _release_privacy.build_privacy_patterns(
        username=username,
        root=ROOT if root is None else root,
    )


PRIVACY_FORBIDDEN_PATTERNS = build_privacy_patterns()


def is_public_safe_excluded_asset(rel_posix: str) -> bool:
    """判断相对 assets/ 路径（兼容带 assets/ 前缀与反斜杠）是否属于公开安全版裁剪集合。

    公开安全版动态裁剪（绝不删除源仓文件）：
      - voice_pack 与 voice_pack/...（72 句 AI 合成离线语音与 manifest.json）
      - spring-hum.wav
      - skins/pajama 与 skins/pajama/...（居家睡衣全部资产与 JSON）
    """
    p = str(rel_posix).replace("\\", "/").strip("/")
    if not p:
        return False
    low = p.lower()
    if low.startswith("assets/"):
        low = low[len("assets/") :]
    if not low:
        return False
    if low == "voice_pack" or low.startswith("voice_pack/"):
        return True
    if low == "spring-hum.wav":
        return True
    if low == "skins/pajama" or low.startswith("skins/pajama/"):
        return True
    return False


def is_orphan_asset(rel_posix: str) -> bool:
    """判断 assets/ 下相对路径（POSIX 格式）是否为已实证 0 引用的开发原稿/孤儿资产。"""
    p = rel_posix.replace("\\", "/").strip("/")
    if p.startswith("assets/"):
        p = p[len("assets/") :]
    if not p:
        return False

    # 内置开源字体及开源协议文件为运行时核心资产，绝不过滤
    if p.startswith("fonts/") and (p.lower().endswith(".ttf") or p.lower() == "fonts/ofl.txt"):
        return False

    # 暂未启用的实验性冬装秋千资产强制与便携包隔离（保留在本地 art-source/winter_hanfu_swing/ 供后续打磨）
    if p in ("skins/winter_hanfu/swing-cels.zip", "skins/winter_hanfu/swing_seat_body.webp"):
        return True

    # v4.0/v4.1 明制冬装、书桌摆件、图鉴水彩徽章、宣纸纹理、纯净睡眠头与睡衣夜读/小憩核心资产，绝不过滤
    if (
        p.startswith(("skins/winter_hanfu/", "focus-study/props/", "codex/", "textures/"))
        or p in ("head_closed_sleep.webp", "skins/pajama/reader_pajama.webp", "skins/pajama/sleep_nap.webp")
    ):
        return False

    # 离线初音陪伴语音包、预烘焙白噪音与升级版哼唱音频全部为运行时核心资产，绝不过滤
    if (
        p == "spring-hum.wav"
        or (p.startswith("voice_pack/") and (p.lower().endswith(".mp3") or p == "voice_pack/manifest.json"))
        or (p.startswith("ambient/") and p.lower().endswith(".wav"))
    ):
        return False

    parts = p.split("/")
    name = parts[-1]
    low_name = name.lower()

    # 1. 开发原稿整目录
    if p.startswith("idle-painted/originals/"):
        return True
    if p.startswith("idle-painted/skirt_turn/footwork/"):
        return True

    # 2. 精确孤儿清单
    if p in _ORPHAN_EXACT_ASSETS:
        return True

    # 3. 秋千源图 (*-source.png)
    if len(parts) == 2 and parts[0] == "swing" and low_name.endswith("-source.png"):
        return True

    # 4. 手绘日常未打包关键帧 PNG / contact-* / 构图锚点 JSON（保留 drawings.zip、registration.json、petal.png、rotor.png）
    if len(parts) == 3 and parts[0] == "idle-painted":
        if _IDLE_KEY_PNG_RE.fullmatch(low_name):
            return True
        if low_name.startswith("contact-") and low_name.endswith(".png"):
            return True
        if low_name in ("anchors.json", "rotor.json"):
            return True

    # 5. 日间抱抱开发原稿 PNG（运行时仅使用 *.zip、exposures.json、registration.json、left-sleeve.rgba.z）
    if len(parts) == 2 and parts[0] == "day-hug" and low_name.endswith(".png"):
        return True

    # 6. 除字体开源协议 OFL.txt 外的全部开发说明 .txt
    if low_name.endswith(".txt") and low_name != "ofl.txt":
        return True

    # 7. 睡衣 9 套流式动作目录下的废弃散帧 .webp（仅保留 clip.zip / clip_v2.zip；100% 保留 base/、rig/ 与 sleep_nap.webp）
    if (
        len(parts) == 5
        and parts[0] == "skins"
        and parts[1] == "pajama"
        and parts[2] == "actions"
        and parts[3] in _PAJAMA_STREAM_ACTIONS
        and low_name.endswith(".webp")
    ):
        return True

    return False


def resolve_project_python(root: Path | None = None) -> Path:
    """解析项目构建基准 Python：优先使用 ROOT/.venv，缺失时回退到当前 sys.executable。"""
    candidate = (Path(root) / ".venv" / "Scripts" / "python.exe") if root is not None else VENV_PYTHON
    if candidate.is_file():
        return candidate
    return Path(sys.executable)


def resolve_project_site_packages(root: Path | None = None) -> Path:
    """解析项目依赖 site-packages 目录：优先 ROOT/.venv，缺失时动态探测 PySide6 或 sysconfig purelib。"""
    candidate = (Path(root) / ".venv" / "Lib" / "site-packages") if root is not None else VENV_SITE
    if candidate.is_dir():
        return candidate

    try:
        import PySide6  # type: ignore

        pyside_file = getattr(PySide6, "__file__", None)
        if pyside_file:
            sp = Path(pyside_file).resolve().parent.parent
            if sp.is_dir():
                return sp
    except Exception:
        pass

    for key in ("purelib", "platlib"):
        path_str = sysconfig.get_path(key)
        if path_str:
            sp = Path(path_str)
            if sp.is_dir():
                return sp

    purelib = sysconfig.get_path("purelib")
    return Path(purelib) if purelib else candidate


def _is_python_usable(python_exe: Path) -> bool:
    """校验 Python 启动器是否真实可执行（避免仓库路径移动后旧 venv 启动器断链报错）。"""
    if not python_exe.is_file():
        return False
    try:
        r = subprocess.run(
            [str(python_exe), "-c", "import sys"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _parse_version_tuple(ver_str: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", ver_str or "")]
    return tuple(nums[:3]) if nums else (0,)


def _check_pyinstaller_version(pyi_python: Path) -> str | None:
    try:
        r = subprocess.run(
            [str(pyi_python), "-c", "import PyInstaller; print(PyInstaller.__version__)"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return (r.stdout or "").strip()


def _sync_pyi_venv_pth() -> None:
    """在 build/pyi_venv/Lib/site-packages 写入 .pth 衔接项目依赖目录，彻底消除 --paths 弃用警告。"""
    pyi_site = PYI_VENV / "Lib" / "site-packages"
    project_site = resolve_project_site_packages()
    if not pyi_site.is_dir() or not project_site.is_dir():
        return
    if pyi_site.resolve() == project_site.resolve():
        return
    pth_file = pyi_site / "_miku_project_deps.pth"
    # 若 pyi_venv 自身未独立安装 PySide6，则通过 .pth 引入项目环境的 site-packages
    if not (pyi_site / "PySide6").is_dir():
        target_line = str(project_site.resolve()) + "\n"
        if not pth_file.is_file() or pth_file.read_text(encoding="utf-8") != target_line:
            pth_file.write_text(target_line, encoding="utf-8")
    elif pth_file.is_file():
        pth_file.unlink(missing_ok=True)


def ensure_pyinstaller_venv() -> Path:
    """在 build/pyi_venv 准备独立的 PyInstaller 6.x 环境，完全不修改项目 .venv。"""
    pyi_python = PYI_VENV / "Scripts" / "python.exe"
    need_create = not pyi_python.is_file()
    if not need_create and not _is_python_usable(pyi_python):
        print(f"[1/8] 检测到既有构建环境启动器已断链，自动删除重建: {PYI_VENV}", flush=True)
        shutil.rmtree(PYI_VENV, ignore_errors=True)
        if PYI_VENV.exists():
            shutil.rmtree(PYI_VENV)
        need_create = True
    elif need_create and PYI_VENV.exists():
        shutil.rmtree(PYI_VENV, ignore_errors=True)

    if need_create:
        base_python = resolve_project_python()
        print(f"[1/8] 创建独立构建环境: {PYI_VENV}（基准 Python: {base_python}）", flush=True)
        BUILD_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.check_call([str(base_python), "-m", "venv", str(PYI_VENV)])

    ver_str = _check_pyinstaller_version(pyi_python)
    ver_ok = False
    if ver_str:
        vt = _parse_version_tuple(ver_str)
        ver_ok = PYI_MIN_VERSION <= vt[:2] < PYI_MAX_EXCLUSIVE

    if not ver_ok:
        print(f"[1/8] 正在独立构建环境中安装 {PYINSTALLER_SPEC}（不污染项目 .venv）...", flush=True)
        cmd = [str(pyi_python), "-m", "pip", "install", PYINSTALLER_SPEC]
        r = subprocess.run(cmd)
        if r.returncode != 0:
            subprocess.check_call(cmd + ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"])
        ver_str = _check_pyinstaller_version(pyi_python) or "unknown"
    else:
        print(f"[1/8] 复用已有独立构建环境中的 PyInstaller {ver_str}（已锁定 <7.0）", flush=True)

    _sync_pyi_venv_pth()
    verify = subprocess.run([str(pyi_python), "-c", "import PyInstaller, PySide6"], capture_output=True, text=True)
    if verify.returncode != 0:
        raise RuntimeError(f"独立构建环境无法导入 PySide6/PyInstaller:\n{verify.stderr}")
    return pyi_python


def collect_project_modules() -> list[str]:
    """收集根目录与运行时白名单子包全部 .py 模块名作为 hiddenimports，排除入口脚本与离线烘焙模块。"""
    excluded = {"main", "bridge", *OFFLINE_BAKE_MODULES}
    mods: list[str] = []
    seen: set[str] = set()
    for p in sorted(ROOT.glob("*.py")):
        if p.stem in excluded:
            continue
        mods.append(p.stem)
        seen.add(p.stem)
    for pkg_name in RUNTIME_PACKAGES:
        pkg_dir = ROOT / pkg_name
        if not pkg_dir.is_dir():
            continue
        for py_file in sorted(pkg_dir.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            rel_parts = py_file.relative_to(ROOT).with_suffix("").parts
            if rel_parts[-1] == "__init__":
                mod_name = ".".join(rel_parts[:-1])
            else:
                mod_name = ".".join(rel_parts)
            if mod_name and mod_name not in seen:
                mods.append(mod_name)
                seen.add(mod_name)
    return mods


def prune_internal_dlls(dist_app_dir: Path) -> tuple[int, int]:
    """剔除 _internal/ 下实证无运行时依赖的冗余 Qt DLL，返回 (删除数量, 释放字节数)。"""
    internal = Path(dist_app_dir) / "_internal"
    removed_count = 0
    removed_bytes = 0
    for rel in REDUNDANT_INTERNAL_FILES:
        target = internal / rel
        if target.is_file():
            sz = target.stat().st_size
            target.unlink()
            removed_count += 1
            removed_bytes += sz
    return removed_count, removed_bytes


def run_pyinstaller(
    pyi_python: Path,
    *,
    release_root: Path | None = None,
    dist_app_dir: Path | None = None,
) -> None:
    if dist_app_dir is not None:
        target_dist = Path(dist_app_dir)
        target_release_root = Path(release_root) if release_root is not None else target_dist.parent
    elif release_root is not None:
        target_release_root = Path(release_root)
        target_dist = target_release_root / "MikuDesktop"
    else:
        target_release_root = RELEASE_ROOT
        target_dist = DIST_APP_DIR

    print("[2/8] 运行 PyInstaller 构建 MikuDesktop.exe（onedir 精简模式 + --noupx）...", flush=True)
    if target_dist.exists():
        shutil.rmtree(target_dist)
    target_release_root.mkdir(parents=True, exist_ok=True)
    workpath = BUILD_DIR / "pyi_work"
    specpath = BUILD_DIR / "pyi_spec"
    workpath.mkdir(parents=True, exist_ok=True)
    specpath.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(pyi_python),
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noupx",
        "--onedir",
        "--windowed",
        "--name",
        "MikuDesktop",
        "--icon",
        str(ROOT / "assets" / "miku.ico"),
        "--distpath",
        str(target_release_root),
        "--workpath",
        str(workpath),
        "--specpath",
        str(specpath),
        "--paths",
        str(ROOT),
    ]
    for mod in collect_project_modules():
        cmd += ["--hidden-import", mod]
    for ex in EXCLUDED_MODULES:
        cmd += ["--exclude-module", ex]
    cmd.append(str(ROOT / "main.py"))

    # 不注入 PYTHONPATH，彻底避免外部 site-packages 与 PyInstaller 7.0 弃用警告
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    subprocess.check_call(cmd, cwd=str(ROOT), env=env)
    assert (target_dist / "MikuDesktop.exe").is_file(), "MikuDesktop.exe 未生成！"

    # 校验并补齐 GIF/WebP 图片解码插件与 HTTPS TLS 插件
    src_plugins = resolve_project_site_packages() / "PySide6" / "plugins"
    dst_plugins = target_dist / "_internal" / "PySide6" / "plugins"
    for rel in (
        Path("imageformats") / "qgif.dll",
        Path("imageformats") / "qwebp.dll",
        Path("imageformats") / "qico.dll",
        Path("imageformats") / "qjpeg.dll",
        Path("platforms") / "qwindows.dll",
        Path("platforms") / "qoffscreen.dll",
        Path("styles") / "qmodernwindowsstyle.dll",
    ):
        s_file = src_plugins / rel
        d_file = dst_plugins / rel
        if s_file.is_file() and not d_file.is_file():
            d_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s_file, d_file)
            print(f"  + 补齐 Qt 插件: {rel}", flush=True)

    # 同步整个 tls/ 目录（Open-Meteo HTTPS 实时天气必需）
    src_tls = src_plugins / "tls"
    dst_tls = dst_plugins / "tls"
    if src_tls.is_dir() and not dst_tls.is_dir():
        shutil.copytree(src_tls, dst_tls)
        print("  + 补齐 Qt TLS 插件目录", flush=True)

    # 删除不需要的翻译/多余重型插件目录（若有残留）
    for extra in ("translations", "qml", "designer", "multimedia", "sqldrivers", "webview"):
        cand = target_dist / "_internal" / "PySide6" / extra
        if cand.is_dir():
            shutil.rmtree(cand, ignore_errors=True)
        cand2 = dst_plugins / extra
        if cand2.is_dir():
            shutil.rmtree(cand2, ignore_errors=True)

    # 清理 13 个冗余 DLL（含顶层 Qt6Svg.dll，约 22.8 MB）
    pruned_n, pruned_bytes = prune_internal_dlls(target_dist)
    print(f"  - 已剔除 _internal 冗余 DLL {pruned_n} 个（释放 {pruned_bytes / (1024 * 1024):.2f} MB）", flush=True)


def _ignore_copy(_src: str, names: list[str]) -> set[str]:
    ignored = set()
    for n in names:
        low = n.lower()
        if low in SKIP_FILENAMES or any(low.endswith(suf) for suf in SKIP_FILE_SUFFIXES):
            ignored.add(n)
    return ignored


def _copy_assets_filtered(
    src_assets: Path,
    dst_assets: Path,
    public_safe: bool = False,
) -> tuple[int, int]:
    """复制 assets/ 目录并精准跳过全部孤儿开发源图（public_safe=True 时额外动态裁剪公开版排除资产），返回 (跳过文件数, 跳过总字节数)。"""
    skipped_count = 0
    skipped_bytes = 0
    public_skipped_count = 0
    public_skipped_bytes = 0
    if dst_assets.exists():
        shutil.rmtree(dst_assets)

    def _ignore_assets(cur_dir: str, names: list[str]) -> set[str]:
        nonlocal skipped_count, skipped_bytes, public_skipped_count, public_skipped_bytes
        cur = Path(cur_dir)
        ignored = _ignore_copy(cur_dir, names)
        for name in names:
            if name in ignored:
                continue
            full = cur / name
            rel_posix = full.relative_to(src_assets).as_posix()
            if public_safe and is_public_safe_excluded_asset(rel_posix):
                if full.is_dir():
                    for f in full.rglob("*"):
                        if f.is_file():
                            sz = f.stat().st_size
                            skipped_count += 1
                            skipped_bytes += sz
                            public_skipped_count += 1
                            public_skipped_bytes += sz
                else:
                    sz = full.stat().st_size
                    skipped_count += 1
                    skipped_bytes += sz
                    public_skipped_count += 1
                    public_skipped_bytes += sz
                ignored.add(name)
                continue
            if full.is_dir():
                if rel_posix in ("idle-painted/originals", "idle-painted/skirt_turn/footwork"):
                    for f in full.rglob("*"):
                        if f.is_file():
                            skipped_count += 1
                            skipped_bytes += f.stat().st_size
                    ignored.add(name)
            elif is_orphan_asset(rel_posix):
                skipped_count += 1
                skipped_bytes += full.stat().st_size
                ignored.add(name)
        return ignored

    shutil.copytree(src_assets, dst_assets, ignore=_ignore_assets)
    if public_safe:
        print(
            f"  - [--public-safe] 动态裁剪公开版排除资产 {public_skipped_count} 个"
            f"（跳过 voice_pack/、spring-hum.wav、skins/pajama/，释放 {public_skipped_bytes / (1024 * 1024):.2f} MB；源仓文件完好保留）",
            flush=True,
        )
    return skipped_count, skipped_bytes


def copy_runtime_assets(
    dist_app_dir: Path | None = None,
    *,
    public_safe: bool = False,
) -> None:
    target_dir = Path(DIST_APP_DIR if dist_app_dir is None else dist_app_dir)
    mode_hint = "（公开安全版动态裁剪模式）" if public_safe else "（自动过滤孤儿开发源图）"
    print(f"[3/8] 复制纯净运行时资产{mode_hint}与音乐联动脚本...", flush=True)
    skipped_n, skipped_bytes = _copy_assets_filtered(
        ROOT / "assets",
        target_dir / "assets",
        public_safe=public_safe,
    )
    print(
        f"  + 已复制 assets/（共跳过 {skipped_n} 个，省去 {skipped_bytes / (1024 * 1024):.2f} MB）",
        flush=True,
    )

    dst_gifts = target_dir / "gift_assets"
    if dst_gifts.exists():
        shutil.rmtree(dst_gifts)
    shutil.copytree(ROOT / "gift_assets", dst_gifts, ignore=_ignore_copy)
    print("  + 已复制 gift_assets/", flush=True)

    dst_tools = target_dir / "tools"
    dst_tools.mkdir(parents=True, exist_ok=True)
    for name in RUNTIME_TOOLS:
        shutil.copy2(ROOT / "tools" / name, dst_tools / name)
    print(f"  + 已复制 {len(RUNTIME_TOOLS)} 个音乐联动工具至 tools/", flush=True)

    # 复制全套初音未来聊天表情包至程序根目录「表情包/」
    sticker_src = next((p for p in STICKER_SRC_CANDIDATES if p.is_dir()), None)
    if sticker_src is None:
        raise FileNotFoundError("未找到表情包源目录，请检查 表情包/ 是否存在。")
    dst_stickers = target_dir / "表情包"
    if dst_stickers.exists():
        shutil.rmtree(dst_stickers)
    shutil.copytree(sticker_src, dst_stickers, ignore=_ignore_copy)
    sticker_files = [
        p
        for p in dst_stickers.iterdir()
        if p.is_file() and p.suffix.lower() in (".png", ".gif", ".webp", ".jpg", ".jpeg")
    ]
    print(f"  + 已复制初音未来聊天表情包至 表情包/（共 {len(sticker_files)} 张图片/动图 + 规则.json）", flush=True)

    # desktop_connection.py 直接查找 ROOT / "bridge.py"，保留在根目录避免可选 Miku_bot 接入断链
    shutil.copy2(ROOT / "bridge.py", target_dir / "bridge.py")

    # 将开源声明归整至 docs/，同时随附 LICENSE 与 THIRD_PARTY_LICENSES.txt（根目录 + docs/ 双归档）
    docs_dir = target_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    if (ROOT / "OPEN-SOURCE-REFERENCES.txt").is_file():
        shutil.copy2(ROOT / "OPEN-SOURCE-REFERENCES.txt", docs_dir / "OPEN-SOURCE-REFERENCES.txt")
    if (ROOT / "LICENSE").is_file():
        shutil.copy2(ROOT / "LICENSE", target_dir / "LICENSE")
    if (ROOT / "THIRD_PARTY_LICENSES.txt").is_file():
        shutil.copy2(ROOT / "THIRD_PARTY_LICENSES.txt", target_dir / "THIRD_PARTY_LICENSES.txt")
        shutil.copy2(ROOT / "THIRD_PARTY_LICENSES.txt", docs_dir / "THIRD_PARTY_LICENSES.txt")

    if public_safe:
        for req_rel in ("LICENSE", "THIRD_PARTY_LICENSES.txt", "assets/fonts/OFL.txt"):
            req_fp = target_dir / req_rel
            assert req_fp.is_file() and req_fp.stat().st_size > 0, (
                f"[--public-safe] 公开版缺少或损坏必需合规文件: {req_fp}"
            )


def optimize_assets(*, workers: int | None = None, dist_app_dir: Path | None = None) -> dict:
    print("[4/8] 执行发布期高保真增量资产瘦身（档位 B2）...", flush=True)
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from optimize_release_assets import optimize_release_dir

    target_dir = Path(DIST_APP_DIR if dist_app_dir is None else dist_app_dir)
    return optimize_release_dir(target_dir, ASSET_OPT_CACHE, workers=workers, verbose=True)


def write_portable_helpers_and_manual(
    dist_app_dir: Path | None = None,
    *,
    public_safe: bool = False,
) -> None:
    target_dir = Path(DIST_APP_DIR if dist_app_dir is None else dist_app_dir)
    _release_packaging.write_portable_helpers_and_manual(
        target_dir,
        ROOT,
        version=VERSION,
        public_safe=public_safe,
    )


def markdown_to_pretty_html(md_text: str) -> str:
    return _release_packaging.markdown_to_pretty_html(md_text, version=VERSION)


def run_privacy_audit(dist_app_dir: Path | None = None) -> None:
    target_dir = Path(DIST_APP_DIR if dist_app_dir is None else dist_app_dir)
    _release_privacy.run_privacy_audit(
        target_dir,
        root=ROOT,
        patterns=build_privacy_patterns(),
    )


def _resolve_smoke_pajama_clip(dist_app_dir: Path, action_folder: str = "dj") -> Path:
    """优先定位睡衣动作目录下的 clip_v2.zip，若不存在则回退至 clip.zip。"""
    action_dir = Path(dist_app_dir) / "assets" / "skins" / "pajama" / "actions" / action_folder
    clip_v2 = action_dir / "clip_v2.zip"
    if clip_v2.is_file():
        return clip_v2
    return action_dir / "clip.zip"


def _verify_voice_pack_in_dist(
    dist_app_dir: Path,
    *,
    src_root: Path | None = None,
    public_safe: bool = False,
) -> bool:
    """当源仓存在离线语音包清单时，校验发布目录中 assets/voice_pack/manifest.json 完整存在；
    当 public_safe=True 时反向断言发布目录不包含 assets/voice_pack/。"""
    target_dir = Path(dist_app_dir)
    if public_safe:
        vp_dir = target_dir / "assets" / "voice_pack"
        assert not vp_dir.exists(), f"[--public-safe] 公开版发布目录不应包含离线语音包目录: {vp_dir}"
        return False
    eff_root = ROOT if src_root is None else Path(src_root)
    src_manifest = eff_root / "assets" / "voice_pack" / "manifest.json"
    if not src_manifest.is_file():
        return False
    dst_manifest = target_dir / "assets" / "voice_pack" / "manifest.json"
    assert dst_manifest.is_file() and dst_manifest.stat().st_size > 0, (
        f"缺少或损坏离线初音语音包清单: {dst_manifest}"
    )
    return True


def _verify_builtin_fonts_in_dist(dist_app_dir: Path) -> None:
    """校验发布目录内置开源字体及开源协议文件均存在且非空。"""
    base = Path(dist_app_dir)
    for rel in BUILTIN_FONT_FILES:
        fp = base / rel
        assert fp.is_file() and fp.stat().st_size > 0, f"缺少或损坏内置字体资产: {fp}"


def run_exe_smoke_test(
    *,
    optimized: bool = True,
    edition: str = "full",
    dist_app_dir: Path | None = None,
    public_safe: bool = False,
) -> None:
    target_dir = Path(DIST_APP_DIR if dist_app_dir is None else dist_app_dir)
    edition_norm = str(edition or "full").strip().lower()
    mode_suffix = ", public_safe=True" if public_safe else ""
    print(
        f"[7/8] 运行打包成品 MikuDesktop.exe 独立冒烟与资产完整性验收（edition={edition_norm}{mode_suffix}）...",
        flush=True,
    )
    exe = target_dir / "MikuDesktop.exe"
    qgif = target_dir / "_internal" / "PySide6" / "plugins" / "imageformats" / "qgif.dll"
    qwebp = target_dir / "_internal" / "PySide6" / "plugins" / "imageformats" / "qwebp.dll"
    assert qgif.is_file(), f"缺少 GIF 动图插件: {qgif}"
    assert qwebp.is_file(), f"缺少 WebP 图片插件: {qwebp}"

    rules_path = target_dir / "表情包" / "规则.json"
    assert rules_path.is_file(), "缺少内置表情包规则文件"

    _verify_builtin_fonts_in_dist(target_dir)
    _verify_voice_pack_in_dist(target_dir, src_root=ROOT, public_safe=public_safe)
    skin_manifest_file = target_dir / "assets" / "skin_manifest.json"
    assert skin_manifest_file.is_file() and skin_manifest_file.stat().st_size > 0, (
        f"缺少或损坏声明式皮肤清单: {skin_manifest_file}"
    )

    if public_safe:
        for forbidden_rel in ("assets/voice_pack", "assets/spring-hum.wav", "assets/skins/pajama"):
            forbidden_path = target_dir / forbidden_rel
            assert not forbidden_path.exists(), (
                f"[--public-safe] 公开版发布目录残留应裁剪资产: {forbidden_path}"
            )
        for required_file in (
            "LICENSE",
            "THIRD_PARTY_LICENSES.txt",
            "assets/fonts/OFL.txt",
            "assets/skin_manifest.json",
        ):
            req_fp = target_dir / required_file
            assert req_fp.is_file() and req_fp.stat().st_size > 0, (
                f"[--public-safe] 公开版缺少或损坏必需合规/核心文件: {req_fp}"
            )
        winter_dir = target_dir / "assets" / "skins" / "winter_hanfu"
        assert winter_dir.is_dir() and any(p.is_file() for p in winter_dir.rglob("*")), (
            f"[--public-safe] 公开版缺少明制冬装资产目录: {winter_dir}"
        )
        sticker_dir = target_dir / "表情包"
        sticker_imgs = [
            p
            for p in sticker_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in (".png", ".gif", ".webp", ".jpg", ".jpeg")
            and p.stat().st_size > 0
        ]
        assert len(sticker_imgs) >= 150, (
            f"[--public-safe] 公开版表情包数量不足 150 张: {len(sticker_imgs)}"
        )
        print(
            f"  [PASS] [--public-safe] 公开版反向裁剪与合规资产校验通过（含 {len(sticker_imgs)} 张表情包）",
            flush=True,
        )

    if edition_norm == "core":
        leftover_addons: list[str] = []
        assets_dir = target_dir / "assets"
        if assets_dir.is_dir():
            for fp in assets_dir.rglob("*"):
                if fp.is_file():
                    rel = fp.relative_to(target_dir).as_posix()
                    if is_core_excluded_asset(rel):
                        leftover_addons.append(rel)
        assert not leftover_addons, f"Core 精简版残留扩展包资产: {leftover_addons[:5]}"
        if not public_safe:
            pajama_base = target_dir / "assets" / "skins" / "pajama" / "base"
            pajama_rig = target_dir / "assets" / "skins" / "pajama" / "rig" / "rig.json"
            assert pajama_base.is_dir() and any(pajama_base.iterdir()), "Core 版缺少睡衣 base/ 基础立绘"
            assert pajama_rig.is_file(), "Core 版缺少睡衣 rig/rig.json"
        print("  [PASS] Core 精简版扩展包剥离与核心资产完整性校验通过", flush=True)
    elif not public_safe:
        dj_clip = _resolve_smoke_pajama_clip(target_dir, "dj")
        assert dj_clip.is_file() and dj_clip.stat().st_size > 0, "缺少或损坏睡衣 clip_v2.zip / clip.zip 资产"
        with zipfile.ZipFile(dj_clip, "r") as zf:
            assert "meta.json" in zf.namelist(), f"睡衣 {dj_clip.name} 缺少 meta.json"
            meta = json.loads(zf.read("meta.json").decode("utf-8"))
            if optimized:
                for dim_key in ("size", "width", "height"):
                    dim = meta.get(dim_key)
                    if isinstance(dim, (int, float)):
                        assert int(dim) <= 768, f"优化后睡衣 meta.json {dim_key} 尺寸未同步为 <=768: {meta}"

    if optimized:
        sticker_dir = target_dir / "表情包"
        webps = [p for p in sticker_dir.glob("*.webp") if p.stat().st_size > 0]
        assert len(webps) >= 100, f"优化后表情包 .webp 数量异常: {len(webps)}"
        anim_count = 0
        for wp in webps:
            head = wp.read_bytes()[:64]
            if head.startswith(b"RIFF") and b"WEBP" in head[:16] and b"ANIM" in head:
                anim_count += 1
        assert anim_count >= 1, "未检测到 Animated WebP 动图表情包！"
        rules = json.loads(rules_path.read_text(encoding="utf-8-sig"))
        files_map = rules.get("files", {}) if isinstance(rules, dict) else {}
        missing = [fname for fname in files_map if not (sticker_dir / fname).is_file()]
        assert not missing, f"表情包 规则.json 存在失效文件引用: {missing[:5]}"
        print(
            f"  [PASS] 表情包资产完整性验收通过（共 {len(webps)} 张 WebP，其中 {anim_count} 张动图）",
            flush=True,
        )

    with tempfile.TemporaryDirectory(prefix="miku_exe_smoke_") as tmp_data:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        t0 = time.perf_counter()
        r = subprocess.run(
            [str(exe), "--smoke-test", "--offline", "--data-dir", tmp_data],
            cwd=str(target_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        elapsed = time.perf_counter() - t0
        if r.returncode != 0:
            raise RuntimeError(
                f"MikuDesktop.exe 冒烟测试失败 rc={r.returncode} (edition={edition_norm}, 耗时 {elapsed:.2f}s)\n"
                f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
            )
    print(
        f"  [PASS] MikuDesktop.exe ({edition_norm}) 离屏全新环境启动 & 退出码 0 验收通过（实测耗时 {elapsed:.2f}s）！",
        flush=True,
    )


def write_sha256sums(
    zip_path: Path | None = _UNSET,  # type: ignore[assignment]
    exe_path: Path | None = None,
    out_path: Path | None = None,
    extra_files: tuple[Path | tuple[Path, str], ...] | list = (),
) -> Path:
    """生成 release/SHA256SUMS.txt（委托 tools/release_packaging.py，动态绑定本模块路径常量）。"""
    eff_zip = OUT_ZIP if zip_path is _UNSET else zip_path
    eff_exe = (DIST_APP_DIR / "MikuDesktop.exe") if exe_path is None else exe_path
    eff_out = SHA256SUMS_PATH if out_path is None else out_path
    return _release_packaging.write_sha256sums(eff_zip, eff_exe, eff_out, extra_files=extra_files)


def generate_file_manifest(
    dist_dir: Path,
    *,
    version: str | None = None,
    edition: str = "full",
    out_dir: Path | None = None,
    exclude_fn=None,
) -> dict:
    return _release_packaging.generate_file_manifest(
        dist_dir,
        version=VERSION if version is None else version,
        edition=edition,
        out_dir=RELEASE_ROOT if out_dir is None else out_dir,
        exclude_fn=exclude_fn,
    )


def build_incremental_patch(
    old_manifest_path: Path,
    new_dist_dir: Path,
    out_zip: Path,
    *,
    from_version: str = "",
    to_version: str | None = None,
) -> dict:
    return _release_packaging.build_incremental_patch(
        old_manifest_path,
        new_dist_dir,
        out_zip,
        from_version=from_version,
        to_version=VERSION if to_version is None else to_version,
    )


def create_release_zip(
    dist_app_dir: Path | None = None,
    out_zip: Path | None = None,
    sha256sums_path: Path | None = None,
    *,
    write_sums: bool = True,
) -> Path:
    return _release_packaging.create_release_zip(
        DIST_APP_DIR if dist_app_dir is None else dist_app_dir,
        OUT_ZIP if out_zip is None else out_zip,
        SHA256SUMS_PATH if sha256sums_path is None else sha256sums_path,
        write_sums=write_sums,
    )


def create_core_zip(
    dist_app_dir: Path | None = None,
    out_zip: Path | None = None,
) -> Path:
    return _release_packaging.create_core_zip(
        DIST_APP_DIR if dist_app_dir is None else dist_app_dir,
        CORE_ZIP if out_zip is None else out_zip,
    )


def create_addon_zips(
    dist_app_dir: Path | None = None,
    out_dir: Path | None = None,
    *,
    version: str | None = None,
) -> dict[str, Path]:
    return _release_packaging.create_addon_zips(
        DIST_APP_DIR if dist_app_dir is None else dist_app_dir,
        RELEASE_ROOT if out_dir is None else out_dir,
        version=VERSION if version is None else version,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=f"MikuDesktop {VERSION} 免装 Python 绿色便携版自动化构建工具")
    parser.add_argument("--skip-optimize", action="store_true", help="跳过发布期 B2 高保真资产瘦身（便于快速调试构建）")
    parser.add_argument("--workers", type=int, default=None, help="资产优化并行进程数（默认按 CPU 核数自动选择）")
    parser.add_argument(
        "--edition",
        choices=("full", "core", "addons", "all"),
        default="full",
        help="打包形态：full（默认完整便携版）、core（精简核心版）、addons（仅两块可选扩展包）、all（单次构建输出全套 4 包）",
    )
    parser.add_argument(
        "--patch-from",
        type=Path,
        default=None,
        help="基于旧版 file_manifest.json 生成增量补丁包 release/MikuDesktop_Patch_to_<VERSION>.zip",
    )
    parser.add_argument(
        "--sync-manifests",
        action="store_true",
        help="构建并生成 SHA256SUMS.txt 后，自动同步输出 release/packaging/ 下的 Scoop/Winget 清单",
    )
    parser.add_argument(
        "--release-repo",
        type=str,
        default="",
        help="配合 --sync-manifests 使用：指定公开 GitHub 仓库（owner/repo），留空保留模板占位",
    )
    parser.add_argument(
        "--strict-release",
        action="store_true",
        help="配合 --sync-manifests 使用：拦截 OWNER/MikuDesktop 与全零哈希等任何未替换占位符",
    )
    parser.add_argument(
        "--public-safe",
        action="store_true",
        help="公开安全构建模式：动态裁剪 voice_pack/、spring-hum.wav 与 skins/pajama/（不删源仓文件），"
        "隔离输出至 release/github_public/ 并自动随附合规文件与同步清单",
    )
    args = parser.parse_args(argv)

    public_safe = bool(args.public_safe)
    eff_release_root = (RELEASE_ROOT / PUBLIC_RELEASE_SUBDIR) if public_safe else RELEASE_ROOT
    eff_dist_dir = (eff_release_root / "MikuDesktop") if public_safe else DIST_APP_DIR
    eff_out_zip = (eff_release_root / f"MikuDesktop_Windows_Portable_{VERSION}.zip") if public_safe else OUT_ZIP
    eff_core_zip = (eff_release_root / f"MikuDesktop_Core_{VERSION}.zip") if public_safe else CORE_ZIP
    eff_patch_zip = (eff_release_root / f"MikuDesktop_Patch_to_{VERSION}.zip") if public_safe else PATCH_ZIP
    eff_sha256sums = (eff_release_root / "SHA256SUMS.txt") if public_safe else SHA256SUMS_PATH

    t_all = time.time()
    mode_label = " [PUBLIC-SAFE 公开安全模式]" if public_safe else ""
    print(
        f"=== MikuDesktop {VERSION} 免装 Python 绿色便携版自动化构建启动{mode_label}（edition={args.edition}） ===",
        flush=True,
    )
    pyi_python = ensure_pyinstaller_venv()
    if public_safe:
        run_pyinstaller(pyi_python, release_root=eff_release_root, dist_app_dir=eff_dist_dir)
        copy_runtime_assets(eff_dist_dir, public_safe=True)
    else:
        run_pyinstaller(pyi_python)
        copy_runtime_assets()

    if args.skip_optimize:
        print("[4/8] 已启用 --skip-optimize，跳过发布期资产瘦身。", flush=True)
    elif public_safe:
        optimize_assets(workers=args.workers, dist_app_dir=eff_dist_dir)
    else:
        optimize_assets(workers=args.workers)

    if public_safe:
        write_portable_helpers_and_manual(eff_dist_dir, public_safe=True)
        run_privacy_audit(eff_dist_dir)
    else:
        write_portable_helpers_and_manual()
        run_privacy_audit()

    produced_zips: list[Path] = []
    primary_zip: Path | None = None

    if args.edition == "core":
        stripped = _strip_core_addons_in_place(eff_dist_dir)
        print(f"  - Core 模式已剥离扩展包文件 {stripped} 个", flush=True)
        if public_safe:
            run_exe_smoke_test(
                optimized=not args.skip_optimize,
                edition="core",
                dist_app_dir=eff_dist_dir,
                public_safe=True,
            )
        else:
            run_exe_smoke_test(optimized=not args.skip_optimize, edition="core")
        primary_zip = create_core_zip(eff_dist_dir, eff_core_zip)
        produced_zips.append(primary_zip)
        if public_safe:
            generate_file_manifest(eff_dist_dir, version=VERSION, edition="core", out_dir=eff_release_root)
        else:
            generate_file_manifest(eff_dist_dir, version=VERSION, edition="core")
    elif args.edition == "addons":
        if public_safe:
            run_exe_smoke_test(
                optimized=not args.skip_optimize,
                edition="full",
                dist_app_dir=eff_dist_dir,
                public_safe=True,
            )
        else:
            run_exe_smoke_test(optimized=not args.skip_optimize, edition="full")
        addons = create_addon_zips(eff_dist_dir, eff_release_root, version=VERSION)
        for addon_key in ("pajama_clips", "festival_idle"):
            addon_zip = addons.get(addon_key)
            if addon_zip is not None:
                produced_zips.append(addon_zip)
    elif args.edition == "all":
        if public_safe:
            run_exe_smoke_test(
                optimized=not args.skip_optimize,
                edition="full",
                dist_app_dir=eff_dist_dir,
                public_safe=True,
            )
        else:
            run_exe_smoke_test(optimized=not args.skip_optimize, edition="full")
        primary_zip = create_release_zip(eff_dist_dir, eff_out_zip, write_sums=False)
        core_zip = create_core_zip(eff_dist_dir, eff_core_zip)
        addons = create_addon_zips(eff_dist_dir, eff_release_root, version=VERSION)
        produced_zips.extend([primary_zip, core_zip])
        for addon_key in ("pajama_clips", "festival_idle"):
            addon_zip = addons.get(addon_key)
            if addon_zip is not None:
                produced_zips.append(addon_zip)
        if public_safe:
            generate_file_manifest(eff_dist_dir, version=VERSION, edition="full", out_dir=eff_release_root)
            generate_file_manifest(
                eff_dist_dir,
                version=VERSION,
                edition="core",
                out_dir=eff_release_root,
                exclude_fn=is_core_excluded_asset,
            )
        else:
            generate_file_manifest(eff_dist_dir, version=VERSION, edition="full")
            generate_file_manifest(
                eff_dist_dir,
                version=VERSION,
                edition="core",
                exclude_fn=is_core_excluded_asset,
            )
    else:
        if public_safe:
            run_exe_smoke_test(
                optimized=not args.skip_optimize,
                edition="full",
                dist_app_dir=eff_dist_dir,
                public_safe=True,
            )
        else:
            run_exe_smoke_test(optimized=not args.skip_optimize, edition="full")
        primary_zip = create_release_zip(eff_dist_dir, eff_out_zip, write_sums=False)
        produced_zips.append(primary_zip)
        if public_safe:
            generate_file_manifest(eff_dist_dir, version=VERSION, edition="full", out_dir=eff_release_root)
        else:
            generate_file_manifest(eff_dist_dir, version=VERSION, edition="full")

    if args.patch_from is not None:
        patch_info = build_incremental_patch(args.patch_from, eff_dist_dir, eff_patch_zip, to_version=VERSION)
        produced_zips.append(eff_patch_zip)
        print(
            f"  [PASS] 增量补丁包生成完成: {eff_patch_zip} "
            f"(+{patch_info['counts']['added']} / ~{patch_info['counts']['modified']} / -{patch_info['counts']['removed']}, "
            f"{patch_info['zip_bytes'] / (1024 * 1024):.2f} MB)",
            flush=True,
        )

    extra_files = [p for p in produced_zips if p != primary_zip]
    sums_file = write_sha256sums(
        zip_path=primary_zip,
        exe_path=eff_dist_dir / "MikuDesktop.exe",
        out_path=eff_sha256sums,
        extra_files=extra_files,
    )
    print(f"  [PASS] 已生成统一 SHA-256 校验清单: {sums_file}", flush=True)

    should_sync_manifests = bool(args.sync_manifests) or (public_safe and args.edition in ("full", "all"))
    if should_sync_manifests:
        sync_repo = (args.release_repo or "").strip() or (DEFAULT_PUBLIC_REPO if public_safe else None)
        sync_report = _sync_packaging_manifests.sync_packaging_manifests(
            sha256sums_path=sums_file,
            templates_dir=ROOT / "packaging",
            out_dir=eff_release_root / "packaging",
            repo=sync_repo,
            in_place=False,
            version=VERSION,
            semver=APP_SEMVER,
            root=ROOT,
            strict_release=bool(args.strict_release),
        )
        print(
            f"  [PASS] 已同步发布态 Scoop/Winget 清单与 latest.json 至: {sync_report['out_dir']} "
            f"(repo={sync_report['repo']}, {len(sync_report['files'])} files, latest={sync_report.get('latest_json') or 'skip'})",
            flush=True,
        )
    print(f"\n=== 全部构建与验收大功告成！总耗时 {time.time() - t_all:.1f}s ===", flush=True)
    print(f"便携解压即用目录: {eff_dist_dir}", flush=True)
    for zp in produced_zips:
        print(f"分发产物压缩包:   {zp}", flush=True)
    print(f"SHA-256 校验文件: {eff_sha256sums}", flush=True)


if __name__ == "__main__":
    main()

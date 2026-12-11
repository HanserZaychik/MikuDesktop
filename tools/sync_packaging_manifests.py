# -*- coding: utf-8 -*-
"""Scoop 与 Winget 发布清单自动化回填工具（纯标准库，零 PySide6 依赖）。

功能：
1. 读取 ``miku_core/app_meta.py`` 中的 ``APP_VERSION`` / ``APP_SEMVER`` 与 ``release/SHA256SUMS.txt``；
2. 默认模式输出发布态成品到 ``release/packaging/scoop/mikudesktop.json``（小写 64 位 SHA-256）与
   ``release/packaging/winget/MikuDesktop.{yaml,installer.yaml,locale.zh-CN.yaml}``（大写 64 位 ``InstallerSha256``），
   严格不污染仓库模板 ``packaging/``；
3. 支持显式 ``--in-place --repo owner/repo`` 原地回填（严格正则校验 ``^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$``，
   拒收本地路径与路径穿越）；
4. 写出任何文件前先调用 ``tools.release_privacy.build_privacy_patterns()`` 对全部渲染文本逐字节复扫，
   确保 0 隐私路径、0 密钥泄露后才落盘。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miku_core.app_meta import APP_SEMVER, APP_VERSION

if __package__:
    from . import release_privacy as _release_privacy
else:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    import release_privacy as _release_privacy

DEFAULT_SHA256SUMS = ROOT / "release" / "SHA256SUMS.txt"
DEFAULT_TEMPLATES_DIR = ROOT / "packaging"
DEFAULT_OUT_DIR = ROOT / "release" / "packaging"
DEFAULT_TEMPLATE_REPO = "OWNER/MikuDesktop"

REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
SHA256_UPPER_RE = re.compile(r"^[0-9A-F]{64}$")
ZERO_SHA256_LOWER = "0" * 64
PATCH_FROM_TO_RE = re.compile(r"^MikuDesktop_Patch_(?:(?P<from>v\d+\.\d+(?:\.\d+)?)_)?to_(?P<to>v\d+\.\d+(?:\.\d+)?)\.zip$", re.IGNORECASE)
_STRICT_FORBIDDEN_PLACEHOLDERS = (
    DEFAULT_TEMPLATE_REPO,
    "REPLACE_WITH_SHA256",
    ZERO_SHA256_LOWER,
)

WINGET_FILENAMES = (
    "MikuDesktop.yaml",
    "MikuDesktop.installer.yaml",
    "MikuDesktop.locale.zh-CN.yaml",
)


def validate_repo_slug(repo: str) -> str:
    """严格校验 GitHub 仓库标识（``owner/repo``），拦截本地路径、协议前缀与越界段。"""
    if not isinstance(repo, str):
        raise ValueError("repo 必须为字符串。")
    cleaned = repo.strip()
    if not cleaned:
        raise ValueError("repo 不能为空。")
    if ":" in cleaned or "\\" in cleaned or ".." in cleaned or "://" in cleaned:
        raise ValueError(f"非法的仓库标识（禁止本地路径或路径穿越）：{repo!r}")
    if not REPO_SLUG_RE.fullmatch(cleaned):
        raise ValueError(f"仓库标识必须匹配 ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$：{repo!r}")
    owner, name = cleaned.split("/", 1)
    if owner in (".", "..") or name in (".", "..") or owner.startswith(".") or name.startswith("."):
        raise ValueError(f"仓库所有者或仓库名无效：{repo!r}")
    return cleaned


def parse_sha256sums(sums_path: Path | str) -> dict[str, str]:
    """解析 ``SHA256SUMS.txt`` 为 ``{归档相对名: 小写64位SHA256}`` 映射。"""
    target = Path(sums_path)
    if not target.is_file():
        raise FileNotFoundError(f"未找到 SHA256SUMS.txt：{target}")
    entries: dict[str, str] = {}
    for raw_line in target.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = SHA256_LINE_RE.match(line)
        if match is None:
            continue
        digest = match.group(1).lower()
        name = match.group(2).strip().replace("\\", "/")
        if name:
            entries[name] = digest
    if not entries:
        raise ValueError(f"SHA256SUMS.txt 中未解析到任何有效 SHA-256 记录：{target}")
    return entries


def resolve_portable_zip_sha256(sums: dict[str, str], *, version: str) -> tuple[str, str]:
    """从 SHA256 映射中定位便携版主压缩包对应的 64 位小写哈希。"""
    expected_name = f"MikuDesktop_Windows_Portable_{version}.zip"
    if expected_name in sums:
        digest = sums[expected_name].lower()
    else:
        digest = ""
        for key, value in sums.items():
            if Path(key).name == expected_name:
                digest = value.lower()
                break
    if not SHA256_LOWER_RE.fullmatch(digest):
        raise ValueError(f"SHA256SUMS.txt 缺少目标便携包校验记录：{expected_name}")
    return expected_name, digest


def render_scoop_manifest(
    template_text: str,
    *,
    version: str,
    semver: str,
    repo: str,
    zip_name: str,
    sha256_lower: str,
) -> str:
    """渲染发布态 Scoop 清单 JSON（严格小写 64 位 SHA-256）。"""
    if not SHA256_LOWER_RE.fullmatch(sha256_lower):
        raise ValueError(f"Scoop hash 必须为 64 位小写 SHA-256：{sha256_lower!r}")
    data = json.loads(template_text)
    if not isinstance(data, dict):
        raise ValueError("Scoop 模板顶层必须为 JSON 对象。")

    repo_url = f"https://github.com/{repo}"
    download_url = f"{repo_url}/releases/download/{version}/{zip_name}"

    data["version"] = semver
    data["homepage"] = repo_url
    arch = data.setdefault("architecture", {})
    if not isinstance(arch, dict):
        raise ValueError("Scoop 模板 architecture 字段无效。")
    x64 = arch.setdefault("64bit", {})
    if not isinstance(x64, dict):
        raise ValueError("Scoop 模板 architecture.64bit 字段无效。")
    x64["url"] = download_url
    x64["hash"] = sha256_lower

    notes = data.get("notes")
    if isinstance(notes, list):
        data["notes"] = [
            re.sub(r"MikuDesktop_Core_v\d+\.\d+(?:\.\d+)?\.zip", f"MikuDesktop_Core_{version}.zip", str(item))
            for item in notes
        ]

    return json.dumps(data, ensure_ascii=False, indent=4) + "\n"


def _replace_yaml_field(text: str, field_name: str, new_value: str) -> str:
    pattern = re.compile(rf"^({re.escape(field_name)}:\s*).*$", re.MULTILINE)
    if pattern.search(text) is None:
        raise ValueError(f"Winget 模板缺少字段 {field_name}:")
    return pattern.sub(rf"\g<1>{new_value}", text, count=1)


def render_winget_manifests(
    templates: dict[str, str],
    *,
    version: str,
    semver: str,
    repo: str,
    zip_name: str,
    sha256_upper: str,
) -> dict[str, str]:
    """渲染发布态 Winget 三件套 YAML（严格大写 64 位 ``InstallerSha256``）。"""
    if not SHA256_UPPER_RE.fullmatch(sha256_upper):
        raise ValueError(f"Winget InstallerSha256 必须为 64 位大写 SHA-256：{sha256_upper!r}")

    repo_url = f"https://github.com/{repo}"
    download_url = f"{repo_url}/releases/download/{version}/{zip_name}"
    header_re = re.compile(r"^# Created for MikuDesktop .* portable release$", re.MULTILINE)
    rendered: dict[str, str] = {}

    for fname in WINGET_FILENAMES:
        if fname not in templates:
            raise FileNotFoundError(f"缺少 Winget 模板：{fname}")
        content = templates[fname]
        content = header_re.sub(f"# Created for MikuDesktop {version} portable release", content, count=1)
        content = _replace_yaml_field(content, "PackageVersion", semver)

        if fname == "MikuDesktop.installer.yaml":
            content = re.sub(
                r"^(\s*InstallerUrl:\s*).*$",
                rf"\g<1>{download_url}",
                content,
                count=1,
                flags=re.MULTILINE,
            )
            content = re.sub(
                r"^(\s*)#\s*发布前替换为.*$",
                r"\g<1># SHA-256 已由 tools/sync_packaging_manifests.py 从 SHA256SUMS.txt 自动回填",
                content,
                count=1,
                flags=re.MULTILINE,
            )
            content = re.sub(
                r"^(\s*InstallerSha256:\s*).*$",
                rf"\g<1>{sha256_upper}",
                content,
                count=1,
                flags=re.MULTILINE,
            )
        elif fname == "MikuDesktop.locale.zh-CN.yaml":
            content = _replace_yaml_field(content, "PublisherUrl", repo_url)
            content = _replace_yaml_field(content, "PackageUrl", repo_url)

        if not content.endswith("\n"):
            content += "\n"
        rendered[fname] = content

    return rendered


def render_latest_feed_json(
    sums: dict[str, str],
    *,
    version: str,
    semver: str,
    repo: str,
    release_dir: Path | None = None,
    notes: str = "",
) -> str:
    """基于 SHA256SUMS.txt 生成兼容 version_check.py 的静态更新源 latest.json。"""
    zip_name, portable_sha = resolve_portable_zip_sha256(sums, version=version)
    repo_url = f"https://github.com/{repo}"
    dl_base = f"{repo_url}/releases/download/{version}"
    portable_url = f"{dl_base}/{zip_name}"

    core_name = f"MikuDesktop_Core_{version}.zip"
    core_sha = ""
    for key, digest in sums.items():
        if Path(key).name == core_name and SHA256_LOWER_RE.fullmatch(digest.lower()):
            core_sha = digest.lower()
            break

    patches: dict[str, dict[str, Any]] = {}
    default_patch_url = ""
    default_patch_sha = ""
    default_patch_size = 0
    default_patch_from = ""

    for key, digest in sorted(sums.items()):
        fname = Path(key).name
        m = PATCH_FROM_TO_RE.fullmatch(fname)
        if m is None:
            continue
        sha_clean = digest.lower()
        if not SHA256_LOWER_RE.fullmatch(sha_clean):
            continue
        from_ver = (m.group("from") or "").strip()
        p_url = f"{dl_base}/{fname}"
        p_size = 0
        if release_dir is not None:
            cand = Path(release_dir) / fname
            if cand.is_file():
                p_size = cand.stat().st_size
        if from_ver:
            patches[from_ver] = {
                "url": p_url,
                "sha256": sha_clean,
                "size": p_size,
                "filename": fname,
            }
        default_patch_url = p_url
        default_patch_sha = sha_clean
        default_patch_size = p_size
        default_patch_from = from_ver

    payload: dict[str, Any] = {
        "version": version,
        "semver": semver,
        "release_url": f"{repo_url}/releases/tag/{version}",
        "download_url": portable_url,
        "portable_url": portable_url,
        "portable_sha256": portable_sha,
        "min_version": "1.0.0",
        "notes_short": notes.strip() or f"MikuDesktop {version} 绿色便携版",
    }
    if core_sha:
        payload["core_zip"] = core_name
        payload["core_url"] = f"{dl_base}/{core_name}"
        payload["core_sha256"] = core_sha
    if default_patch_url and default_patch_sha:
        payload["patch_url"] = default_patch_url
        payload["patch_sha256"] = default_patch_sha
        payload["patch_size"] = default_patch_size
        if default_patch_from:
            payload["patch_from_version"] = default_patch_from
    if patches:
        payload["patches"] = patches
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def audit_rendered_manifests(
    rendered_files: dict[Path, str],
    *,
    root: Path = ROOT,
    strict_release: bool = False,
) -> None:
    """落盘前逐字节执行动态隐私审计、格式校验与可选严格占位门禁，命中红线立即中止且零写入。"""
    patterns = [re.compile(pat, re.IGNORECASE) for pat in _release_privacy.build_privacy_patterns(root=root)]
    for dest_path, content in rendered_files.items():
        for rx in patterns:
            match = rx.search(content)
            if match is not None:
                raise RuntimeError(
                    f"隐私审计失败：拟写出的清单 {dest_path.name} 命中敏感内容 {match.group(0)!r}"
                )
        if strict_release:
            for placeholder in _STRICT_FORBIDDEN_PLACEHOLDERS:
                if placeholder.lower() in content.lower():
                    raise RuntimeError(
                        f"严格发布门禁失败：{dest_path.name} 仍残留未替换占位符 {placeholder!r}"
                    )
        if dest_path.name == "mikudesktop.json":
            parsed = json.loads(content)
            scoop_hash = str(parsed.get("architecture", {}).get("64bit", {}).get("hash", ""))
            if not SHA256_LOWER_RE.fullmatch(scoop_hash) or (strict_release and scoop_hash == ZERO_SHA256_LOWER):
                raise RuntimeError(f"Scoop 清单哈希校验失败：{scoop_hash!r}")
        elif dest_path.name == "MikuDesktop.installer.yaml":
            sha_match = re.search(r"^\s*InstallerSha256:\s*(\S+)\s*$", content, re.MULTILINE)
            if (
                sha_match is None
                or not SHA256_UPPER_RE.fullmatch(sha_match.group(1))
                or (strict_release and sha_match.group(1).lower() == ZERO_SHA256_LOWER)
            ):
                raise RuntimeError("Winget installer 清单 InstallerSha256 格式校验失败。")
        elif dest_path.name == "latest.json":
            parsed_latest = json.loads(content)
            p_sha = str(parsed_latest.get("portable_sha256") or "")
            if not SHA256_LOWER_RE.fullmatch(p_sha) or (strict_release and p_sha == ZERO_SHA256_LOWER):
                raise RuntimeError(f"latest.json 便携包哈希校验失败：{p_sha!r}")


def sync_packaging_manifests(
    *,
    sha256sums_path: Path | str = DEFAULT_SHA256SUMS,
    templates_dir: Path | str = DEFAULT_TEMPLATES_DIR,
    out_dir: Path | str | None = None,
    repo: str | None = None,
    in_place: bool = False,
    version: str = APP_VERSION,
    semver: str = APP_SEMVER,
    root: Path | None = None,
    strict_release: bool = False,
    latest_json_path: Path | str | None = None,
    write_latest_json: bool = True,
) -> dict[str, Any]:
    """根据 ``SHA256SUMS.txt`` 自动渲染并审计输出 Scoop / Winget 发行清单与静态 ``latest.json``。"""
    eff_root = ROOT if root is None else Path(root)
    tpl_root = Path(templates_dir)
    repo_raw = (repo or "").strip() if repo is not None else ""
    if strict_release:
        if not repo_raw or repo_raw.lower() == DEFAULT_TEMPLATE_REPO.lower():
            raise ValueError("--strict-release 模式必须显式提供真实公开 --repo owner/repo（严禁 OWNER/MikuDesktop 占位符）。")
    if in_place:
        if not repo_raw:
            raise ValueError("--in-place 模式必须显式提供 --repo owner/repo 参数。")
        eff_repo = validate_repo_slug(repo_raw)
        target_root = tpl_root
    else:
        eff_repo = validate_repo_slug(repo_raw) if repo_raw else DEFAULT_TEMPLATE_REPO
        target_root = Path(out_dir) if out_dir is not None else (eff_root / "release" / "packaging")

    sums_file = Path(sha256sums_path)
    sums = parse_sha256sums(sums_file)
    zip_name, sha256_lower = resolve_portable_zip_sha256(sums, version=version)
    if strict_release and sha256_lower == ZERO_SHA256_LOWER:
        raise ValueError("--strict-release 拦截：便携包 SHA-256 不允许为全零占位哈希。")
    sha256_upper = sha256_lower.upper()

    scoop_tpl_path = tpl_root / "scoop" / "mikudesktop.json"
    if not scoop_tpl_path.is_file():
        raise FileNotFoundError(f"缺少 Scoop 模板：{scoop_tpl_path}")
    scoop_tpl = scoop_tpl_path.read_text(encoding="utf-8-sig")

    winget_tpls: dict[str, str] = {}
    for fname in WINGET_FILENAMES:
        fp = tpl_root / "winget" / fname
        if not fp.is_file():
            raise FileNotFoundError(f"缺少 Winget 模板：{fp}")
        winget_tpls[fname] = fp.read_text(encoding="utf-8-sig")

    scoop_out = render_scoop_manifest(
        scoop_tpl,
        version=version,
        semver=semver,
        repo=eff_repo,
        zip_name=zip_name,
        sha256_lower=sha256_lower,
    )
    winget_outs = render_winget_manifests(
        winget_tpls,
        version=version,
        semver=semver,
        repo=eff_repo,
        zip_name=zip_name,
        sha256_upper=sha256_upper,
    )

    rendered_map: dict[Path, str] = {
        target_root / "scoop" / "mikudesktop.json": scoop_out,
    }
    for fname, content in winget_outs.items():
        rendered_map[target_root / "winget" / fname] = content

    eff_latest_path: Path | None = None
    if write_latest_json and not in_place:
        eff_latest_path = (
            Path(latest_json_path)
            if latest_json_path is not None
            else (sums_file.resolve().parent / "latest.json")
        )
        rendered_map[eff_latest_path] = render_latest_feed_json(
            sums,
            version=version,
            semver=semver,
            repo=eff_repo,
            release_dir=sums_file.resolve().parent,
        )

    # 写出前全量隐私扫描、格式校验与严格占位拦截，确保零泄露后落盘
    audit_rendered_manifests(rendered_map, root=eff_root, strict_release=strict_release)

    written: list[str] = []
    for dest_path, content in rendered_map.items():
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_text(content, encoding="utf-8", newline="\n")
        written.append(str(dest_path))

    return {
        "ok": True,
        "version": version,
        "semver": semver,
        "repo": eff_repo,
        "in_place": in_place,
        "strict_release": strict_release,
        "zip_name": zip_name,
        "sha256_lower": sha256_lower,
        "sha256_upper": sha256_upper,
        "out_dir": str(target_root),
        "latest_json": str(eff_latest_path) if eff_latest_path is not None else "",
        "files": written,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从 release/SHA256SUMS.txt 自动回填 Scoop 与 Winget 发行清单（默认输出到 release/packaging/）"
    )
    parser.add_argument(
        "--sha256sums",
        type=Path,
        default=DEFAULT_SHA256SUMS,
        help="SHA256SUMS.txt 路径（默认 release/SHA256SUMS.txt）",
    )
    parser.add_argument(
        "--templates-dir",
        type=Path,
        default=DEFAULT_TEMPLATES_DIR,
        help="仓库模板目录（默认 packaging/）",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="默认模式输出目录（默认 release/packaging/，使用 --in-place 时忽略）",
    )
    parser.add_argument(
        "--repo",
        type=str,
        default=None,
        help="公开 GitHub 仓库标识（owner/repo），--in-place 模式下必填",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="显式原地回填仓库模板目录（必须同时指定 --repo owner/repo）",
    )
    parser.add_argument(
        "--strict-release",
        action="store_true",
        help="严格发布门禁：禁止 OWNER/MikuDesktop 与全零哈希占位符",
    )
    parser.add_argument(
        "--latest-out",
        type=Path,
        default=None,
        help="静态更新源 latest.json 输出路径（默认与 SHA256SUMS.txt 同目录）",
    )
    parser.add_argument("--version", type=str, default=APP_VERSION, help=f"发行版标签（默认 {APP_VERSION}）")
    parser.add_argument("--semver", type=str, default=APP_SEMVER, help=f"语义化版本号（默认 {APP_SEMVER}）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出同步结果")
    args = parser.parse_args(argv)

    result = sync_packaging_manifests(
        sha256sums_path=args.sha256sums,
        templates_dir=args.templates_dir,
        out_dir=args.out_dir,
        repo=args.repo,
        in_place=args.in_place,
        version=args.version,
        semver=args.semver,
        strict_release=args.strict_release,
        latest_json_path=args.latest_out,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        mode = "in-place" if result["in_place"] else "release-out"
        print(
            f"[PASS] Scoop/Winget 清单同步完成（mode={mode}, version={result['version']}, "
            f"repo={result['repo']}, out={result['out_dir']}）"
        )
        for path_str in result["files"]:
            print(f"  - {path_str}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

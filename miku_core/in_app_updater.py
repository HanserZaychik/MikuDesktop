# -*- coding: utf-8 -*-
"""应用内增量补丁安全自更新引擎（纯标准库，严格零 PySide6 依赖）。

设计边界：
- 源码开发模式下严格拒绝执行补丁，防止误覆写开发仓库；
- 前置全量校验 ZIP 合法性、zip-slip、禁止触碰 `data/` 目录、负载文件 SHA-256 及本地 `old_sha256` 基线；
- 暂存至独立临时目录后拉起 Windows PowerShell 5.1 外部更新脚本（支持 `-WaitPid` / `-RelaunchExe` / `-ResultFile`）；
- 重启后通过 `consume_patch_result` 读取并清理结果文件，向用户展示轻提示。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from miku_core.app_meta import APP_VERSION

PATCH_RESULT_FILENAME = "last_patch_result.json"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_PREFIX_RE = re.compile(r"^[a-zA-Z]:")

_SOURCE_MODE_ERROR = (
    "当前为源码开发运行模式，应用内补丁更新仅适用于便携版 EXE，请使用 git 更新源码。"
)

# D5=A：本机内置受信任的 Windows PowerShell 5.1 原子补丁应用脚本，绝不盲信并执行下载 ZIP 中的外部 .ps1
TRUSTED_APPLY_PATCH_PS1 = r'''param(
    [Parameter(Mandatory=$true)]
    [string]$TargetDir,
    [int]$WaitPid = 0,
    [string]$RelaunchExe = "",
    [string]$ResultFile = ""
)
$ErrorActionPreference = 'Stop'

$fromVersion = ""
$toVersion = ""

function Write-PatchResult([bool]$Ok, [string]$FromVer, [string]$ToVer, [int]$AppliedCount, [string]$ErrorMsg) {
    if ([string]::IsNullOrWhiteSpace($ResultFile)) { return }
    try {
        $resDir = Split-Path -Parent $ResultFile
        if (-not [string]::IsNullOrWhiteSpace($resDir) -and -not (Test-Path -LiteralPath $resDir -PathType Container)) {
            New-Item -ItemType Directory -Path $resDir -Force | Out-Null
        }
        $obj = [ordered]@{ ok = $Ok; from_version = $FromVer; to_version = $ToVer; applied = $AppliedCount; error = $ErrorMsg }
        $jsonText = $obj | ConvertTo-Json -Compress
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($ResultFile, $jsonText, $utf8NoBom)
    } catch {
        Write-Host "[警告] 写入更新结果文件失败：$($_.Exception.Message)" -ForegroundColor Yellow
    }
}

function Fail-Patch([string]$Message) {
    Write-Host "[错误] $Message" -ForegroundColor Red
    Write-PatchResult $false $fromVersion $toVersion 0 $Message
    exit 1
}

function Get-Sha256Lower([string]$FilePath) {
    return (Get-FileHash -LiteralPath $FilePath -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Resolve-SafeRelPath([string]$BaseDir, [string]$RelPosix) {
    if ([string]::IsNullOrWhiteSpace($RelPosix)) { throw "补丁清单包含空路径。" }
    if ($RelPosix.IndexOf([char]0) -ge 0) { throw "检测到非法空字节路径：$RelPosix" }
    $slashNorm = $RelPosix.Replace('\', '/').Trim()
    if ($slashNorm.StartsWith('/') -or [System.IO.Path]::IsPathRooted($RelPosix) -or ($slashNorm -match '^[A-Za-z]:') -or ($slashNorm.IndexOf(':') -ge 0)) {
        throw "检测到非法绝对路径或盘符路径：$RelPosix"
    }
    $cleanParts = New-Object System.Collections.Generic.List[string]
    foreach ($seg in $slashNorm.Split('/')) {
        if ([string]::IsNullOrEmpty($seg) -or $seg -eq '.') { continue }
        if ($seg -eq '..') { throw "检测到非法越界路径：$RelPosix" }
        $cleanParts.Add($seg)
    }
    if ($cleanParts.Count -eq 0) { throw "补丁清单包含无效路径：$RelPosix" }
    if ($cleanParts[0].ToLowerInvariant() -eq 'data') { throw "安全拦截：严禁补丁触碰用户个人数据目录 data/ ($RelPosix)" }
    $normRel = [string]::Join('\', $cleanParts.ToArray())
    $baseFull = [System.IO.Path]::GetFullPath($BaseDir).TrimEnd('\') + '\'
    $combined = [System.IO.Path]::GetFullPath((Join-Path $BaseDir $normRel))
    if (-not $combined.StartsWith($baseFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "检测到越界目标路径：$RelPosix"
    }
    return $combined
}

if ($WaitPid -gt 0) {
    $deadline = [DateTime]::UtcNow.AddSeconds(25)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($null -eq (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 200
    }
    if ($null -ne (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue)) {
        Fail-Patch "等待主进程退出超时（PID=$WaitPid，已等待 25 秒），已取消补丁写入。"
    }
    Start-Sleep -Milliseconds 200
}

if (-not (Test-Path -LiteralPath $TargetDir -PathType Container)) { Fail-Patch "目标目录不存在：$TargetDir" }

$targetRoot = (Resolve-Path -LiteralPath $TargetDir).Path
$patchRoot = $PSScriptRoot
$manifestPath = Join-Path $patchRoot 'patch_manifest.json'
$payloadRoot = Join-Path $patchRoot 'payload'
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { Fail-Patch "缺少补丁清单：$manifestPath" }

try {
    $manifest = [System.IO.File]::ReadAllText($manifestPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
    if ($null -ne $manifest.from_version) { $fromVersion = [string]$manifest.from_version }
    if ($null -ne $manifest.to_version) { $toVersion = [string]$manifest.to_version }
} catch {
    Fail-Patch "无法解析补丁清单：$($_.Exception.Message)"
}

$added = @(if ($null -ne $manifest.added) { $manifest.added })
$modified = @(if ($null -ne $manifest.modified) { $manifest.modified })
$removed = @(if ($null -ne $manifest.removed) { $manifest.removed })
$writeItems = New-Object System.Collections.Generic.List[object]
$removeItems = New-Object System.Collections.Generic.List[object]

try {
    foreach ($item in $added) {
        if ($null -eq $item) { continue }
        $rel = [string]$item.path
        $expected = ([string]$item.sha256).ToLowerInvariant()
        $srcPath = Resolve-SafeRelPath $payloadRoot $rel
        $dstPath = Resolve-SafeRelPath $targetRoot $rel
        if (-not (Test-Path -LiteralPath $srcPath -PathType Leaf)) { throw "补丁缺少负载文件：$rel" }
        $actual = Get-Sha256Lower $srcPath
        if ($actual -ne $expected) { throw "补丁文件 SHA-256 校验失败：$rel" }
        $writeItems.Add([PSCustomObject]@{ Rel = $rel; Src = $srcPath; Dst = $dstPath; ExpectedSha = $expected })
    }
    foreach ($item in $modified) {
        if ($null -eq $item) { continue }
        $rel = [string]$item.path
        $expected = ([string]$item.sha256).ToLowerInvariant()
        $srcPath = Resolve-SafeRelPath $payloadRoot $rel
        $dstPath = Resolve-SafeRelPath $targetRoot $rel
        if (-not (Test-Path -LiteralPath $srcPath -PathType Leaf)) { throw "补丁缺少负载文件：$rel" }
        $actual = Get-Sha256Lower $srcPath
        if ($actual -ne $expected) { throw "补丁文件 SHA-256 校验失败：$rel" }
        $hasOldSha = ($item.PSObject.Properties.Name -contains 'old_sha256') -and (-not [string]::IsNullOrWhiteSpace([string]$item.old_sha256))
        if ($hasOldSha) {
            $expectedOldSha = ([string]$item.old_sha256).Trim().ToLowerInvariant()
            if (-not (Test-Path -LiteralPath $dstPath -PathType Leaf)) { throw "目标文件不存在，基线 old_sha256 校验失败：$rel" }
            if ((Get-Sha256Lower $dstPath) -ne $expectedOldSha) { throw "目标文件基线 old_sha256 不匹配：$rel" }
        }
        $writeItems.Add([PSCustomObject]@{ Rel = $rel; Src = $srcPath; Dst = $dstPath; ExpectedSha = $expected })
    }
    foreach ($item in $removed) {
        if ($null -eq $item) { continue }
        $rel = [string]$item.path
        $removeItems.Add([PSCustomObject]@{ Rel = $rel; Dst = (Resolve-SafeRelPath $targetRoot $rel) })
    }
} catch {
    Fail-Patch $_.Exception.Message
}

$ts = (Get-Date -Format 'yyyyMMdd_HHmmss_') + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$backupRoot = Join-Path $targetRoot ('.patch_backup_' + $ts)
$backedUp = New-Object System.Collections.Generic.List[object]
$created = New-Object System.Collections.Generic.List[string]
$backedSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

try {
    New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null
    foreach ($w in $writeItems) {
        if ((Test-Path -LiteralPath $w.Dst -PathType Leaf) -and $backedSet.Add($w.Dst)) {
            $bakPath = Resolve-SafeRelPath $backupRoot $w.Rel
            $bakDir = Split-Path -Parent $bakPath
            if (-not (Test-Path -LiteralPath $bakDir -PathType Container)) { New-Item -ItemType Directory -Path $bakDir -Force | Out-Null }
            Copy-Item -LiteralPath $w.Dst -Destination $bakPath -Force
            $backedUp.Add([PSCustomObject]@{ Dst = $w.Dst; Bak = $bakPath })
        }
    }
    foreach ($r in $removeItems) {
        if ((Test-Path -LiteralPath $r.Dst -PathType Leaf) -and $backedSet.Add($r.Dst)) {
            $bakPath = Resolve-SafeRelPath $backupRoot $r.Rel
            $bakDir = Split-Path -Parent $bakPath
            if (-not (Test-Path -LiteralPath $bakDir -PathType Container)) { New-Item -ItemType Directory -Path $bakDir -Force | Out-Null }
            Copy-Item -LiteralPath $r.Dst -Destination $bakPath -Force
            $backedUp.Add([PSCustomObject]@{ Dst = $r.Dst; Bak = $bakPath })
        }
    }
    foreach ($w in $writeItems) {
        $existed = Test-Path -LiteralPath $w.Dst -PathType Leaf
        $dstDir = Split-Path -Parent $w.Dst
        if (-not (Test-Path -LiteralPath $dstDir -PathType Container)) { New-Item -ItemType Directory -Path $dstDir -Force | Out-Null }
        if (-not $existed) { $created.Add($w.Dst) }
        Copy-Item -LiteralPath $w.Src -Destination $w.Dst -Force
        if ((Get-Sha256Lower $w.Dst) -ne $w.ExpectedSha) { throw "写入后 SHA-256 校验不一致：$($w.Rel)" }
    }
    foreach ($r in $removeItems) {
        if (Test-Path -LiteralPath $r.Dst -PathType Leaf) { Remove-Item -LiteralPath $r.Dst -Force }
    }
    if (Test-Path -LiteralPath $backupRoot) { Remove-Item -LiteralPath $backupRoot -Recurse -Force }
    $appliedCount = $added.Count + $modified.Count + $removed.Count
    Write-PatchResult $true $fromVersion $toVersion $appliedCount ""
    if (-not [string]::IsNullOrWhiteSpace($RelaunchExe) -and (Test-Path -LiteralPath $RelaunchExe -PathType Leaf)) {
        try { Start-Process -FilePath $RelaunchExe -WorkingDirectory $targetRoot } catch {}
    }
    exit 0
} catch {
    $errMsg = $_.Exception.Message
    $rollbackOk = $true
    foreach ($newFile in $created) {
        try { if (Test-Path -LiteralPath $newFile -PathType Leaf) { Remove-Item -LiteralPath $newFile -Force } } catch { $rollbackOk = $false }
    }
    foreach ($b in $backedUp) {
        try {
            $dstDir = Split-Path -Parent $b.Dst
            if (-not (Test-Path -LiteralPath $dstDir -PathType Container)) { New-Item -ItemType Directory -Path $dstDir -Force | Out-Null }
            Copy-Item -LiteralPath $b.Bak -Destination $b.Dst -Force
        } catch { $rollbackOk = $false }
    }
    if ($rollbackOk -and (Test-Path -LiteralPath $backupRoot)) { Remove-Item -LiteralPath $backupRoot -Recurse -Force -ErrorAction SilentlyContinue }
    Write-PatchResult $false $fromVersion $toVersion 0 $errMsg
    exit 1
}
'''


@dataclass
class PatchInspectionResult:
    """增量补丁包前置只读校验结果。"""

    ok: bool
    error: str = ""
    from_version: str = ""
    to_version: str = ""
    added_count: int = 0
    modified_count: int = 0
    removed_count: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def total_changes(self) -> int:
        return self.added_count + self.modified_count + self.removed_count


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_zip_member(zf: zipfile.ZipFile, member_name: str) -> str:
    h = hashlib.sha256()
    with zf.open(member_name, "r") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_rel_posix_path(raw: str, *, forbid_data_dir: bool = True) -> tuple[bool, str, str]:
    """校验并归一化补丁相对路径（POSIX 格式），拦截越界、盘符绝对路径与 data/ 触碰。"""
    if not isinstance(raw, str) or not raw.strip():
        return False, "", "补丁清单包含空路径。"
    if "\x00" in raw:
        return False, "", f"检测到非法空字节路径：{raw!r}"
    text = raw.replace("\\", "/").strip()
    if text.startswith("/") or _DRIVE_PREFIX_RE.match(text) or ":" in text:
        return False, "", f"检测到非法绝对路径或盘符路径：{raw}"

    parts: list[str] = []
    for seg in text.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return False, "", f"检测到非法越界路径（zip-slip）：{raw}"
        parts.append(seg)
    if not parts:
        return False, "", f"检测到无效路径：{raw}"

    if forbid_data_dir and parts[0].lower() == "data":
        return False, "", f"安全拦截：禁止补丁触碰用户个人数据目录 data/（{raw}）"

    return True, "/".join(parts), ""


def _resolve_under_base(base_dir: Path, norm_rel: str) -> Path | None:
    """确认拼接后的目标绝对路径严格落在 base_dir 子树内。"""
    base_resolved = base_dir.resolve()
    target = (base_resolved / Path(*norm_rel.split("/"))).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError:
        return None
    return target


def _validate_zip_members(zf: zipfile.ZipFile) -> tuple[bool, str, dict[str, str]]:
    """逐项核验 ZIP 归档成员名安全性，拦截 zip-slip、绝对路径与指向 data/ 的条目。"""
    members: dict[str, str] = {}
    for info in zf.infolist():
        raw_name = info.filename
        if "\x00" in raw_name:
            return False, f"补丁压缩包包含非法文件名：{raw_name!r}", {}
        clean_raw = raw_name.replace("\\", "/")
        if clean_raw.startswith("/") or _DRIVE_PREFIX_RE.match(clean_raw) or ":" in clean_raw:
            return False, f"补丁压缩包包含非法绝对路径：{raw_name}", {}
        segs = [s for s in clean_raw.split("/") if s not in ("", ".")]
        if any(s == ".." for s in segs):
            return False, f"补丁压缩包存在 zip-slip 越界条目：{raw_name}", {}
        if not segs:
            if info.is_dir():
                continue
            return False, f"补丁压缩包包含无效条目：{raw_name}", {}

        first_low = segs[0].lower()
        if first_low == "data" or (first_low == "payload" and len(segs) >= 2 and segs[1].lower() == "data"):
            return False, f"安全拦截：补丁包禁止包含 data/ 目录条目（{raw_name}）", {}

        if not info.is_dir():
            norm_key = "/".join(segs)
            members[norm_key] = raw_name
    return True, "", members


def inspect_patch_zip(
    zip_path: Path | str,
    app_dir: Path | str,
    *,
    is_frozen: bool = False,
    require_script: bool = False,
) -> PatchInspectionResult:
    """只读校验增量补丁 ZIP 包合法性、安全性与本地基线哈希一致性。"""
    if not is_frozen:
        return PatchInspectionResult(ok=False, error=_SOURCE_MODE_ERROR)

    zpath = Path(zip_path)
    target_dir = Path(app_dir)
    if not zpath.is_file():
        return PatchInspectionResult(ok=False, error=f"补丁文件不存在：{zpath}")
    if not target_dir.is_dir():
        return PatchInspectionResult(ok=False, error=f"应用目录不存在：{target_dir}")

    try:
        zf = zipfile.ZipFile(zpath, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        return PatchInspectionResult(ok=False, error=f"无法读取补丁压缩包：{exc}")

    with zf:
        ok_members, mem_err, members = _validate_zip_members(zf)
        if not ok_members:
            return PatchInspectionResult(ok=False, error=mem_err)

        if "patch_manifest.json" not in members:
            return PatchInspectionResult(ok=False, error="补丁包缺少必需的 patch_manifest.json 清单文件。")
        if require_script and "apply_patch.ps1" not in members:
            return PatchInspectionResult(ok=False, error="补丁包缺少必需的 apply_patch.ps1 更新脚本。")

        manifest_info = zf.getinfo(members["patch_manifest.json"])
        if manifest_info.file_size > MAX_MANIFEST_BYTES:
            return PatchInspectionResult(ok=False, error="patch_manifest.json 体积超出安全上限。")

        try:
            manifest_raw = zf.read(manifest_info).decode("utf-8-sig")
            manifest = json.loads(manifest_raw)
        except (OSError, UnicodeDecodeError, ValueError, zipfile.BadZipFile) as exc:
            return PatchInspectionResult(ok=False, error=f"patch_manifest.json 解析失败：{exc}")

        if not isinstance(manifest, dict):
            return PatchInspectionResult(ok=False, error="patch_manifest.json 顶层必须为 JSON 对象。")

        from_ver = str(manifest.get("from_version") or "").strip()
        to_ver = str(manifest.get("to_version") or "").strip()
        added = manifest.get("added", [])
        modified = manifest.get("modified", [])
        removed = manifest.get("removed", [])
        if not all(isinstance(lst, list) for lst in (added, modified, removed)):
            return PatchInspectionResult(
                ok=False,
                error="patch_manifest.json 中 added/modified/removed 字段格式无效。",
                from_version=from_ver,
                to_version=to_ver,
            )

        warnings: list[str] = []
        if from_ver and from_ver != APP_VERSION:
            warnings.append(f"补丁声明基准版本为 {from_ver}（当前应用版本 {APP_VERSION}），已启用文件哈希校验。")

        # 校验 added 与 modified 的路径安全、payload 完整性和 SHA-256
        for kind, items in (("added", added), ("modified", modified)):
            for entry in items:
                if not isinstance(entry, dict):
                    return PatchInspectionResult(
                        ok=False,
                        error=f"补丁清单 {kind} 包含无效条目。",
                        from_version=from_ver,
                        to_version=to_ver,
                    )
                ok_path, norm_rel, path_err = _validate_rel_posix_path(
                    str(entry.get("path") or ""), forbid_data_dir=True
                )
                if not ok_path:
                    return PatchInspectionResult(
                        ok=False,
                        error=path_err,
                        from_version=from_ver,
                        to_version=to_ver,
                    )
                expected_sha = str(entry.get("sha256") or "").strip().lower()
                if not _SHA256_RE.match(expected_sha):
                    return PatchInspectionResult(
                        ok=False,
                        error=f"补丁清单缺少合法 SHA-256 哈希：{norm_rel}",
                        from_version=from_ver,
                        to_version=to_ver,
                    )

                payload_key = f"payload/{norm_rel}"
                if payload_key not in members:
                    return PatchInspectionResult(
                        ok=False,
                        error=f"补丁包缺少负载文件：{norm_rel}",
                        from_version=from_ver,
                        to_version=to_ver,
                    )
                try:
                    actual_payload_sha = _sha256_zip_member(zf, members[payload_key])
                except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
                    return PatchInspectionResult(
                        ok=False,
                        error=f"读取补丁负载失败（{norm_rel}）：{exc}",
                        from_version=from_ver,
                        to_version=to_ver,
                    )
                if actual_payload_sha != expected_sha:
                    return PatchInspectionResult(
                        ok=False,
                        error=f"补丁负载 SHA-256 校验不通过，文件可能已损坏或被篡改：{norm_rel}",
                        from_version=from_ver,
                        to_version=to_ver,
                    )

                dst_path = _resolve_under_base(target_dir, norm_rel)
                if dst_path is None:
                    return PatchInspectionResult(
                        ok=False,
                        error=f"补丁目标路径越界：{norm_rel}",
                        from_version=from_ver,
                        to_version=to_ver,
                    )

                # modified 项若携带 old_sha256，严格预检本地磁盘基线哈希
                if kind == "modified":
                    old_sha = str(entry.get("old_sha256") or "").strip().lower()
                    if old_sha:
                        if not _SHA256_RE.match(old_sha):
                            return PatchInspectionResult(
                                ok=False,
                                error=f"补丁清单 old_sha256 格式无效：{norm_rel}",
                                from_version=from_ver,
                                to_version=to_ver,
                            )
                        if not dst_path.is_file():
                            return PatchInspectionResult(
                                ok=False,
                                error=f"本地缺少待更新基线文件，请确认补丁版本匹配：{norm_rel}",
                                from_version=from_ver,
                                to_version=to_ver,
                            )
                        try:
                            local_sha = _sha256_file(dst_path)
                        except OSError as exc:
                            return PatchInspectionResult(
                                ok=False,
                                error=f"无法读取本地文件以校验基线哈希（{norm_rel}）：{exc}",
                                from_version=from_ver,
                                to_version=to_ver,
                            )
                        if local_sha != old_sha:
                            return PatchInspectionResult(
                                ok=False,
                                error=f"本地文件哈希与补丁基线不匹配（版本不符或文件已被修改）：{norm_rel}",
                                from_version=from_ver,
                                to_version=to_ver,
                            )

        # 校验 removed 项的路径安全
        for entry in removed:
            if not isinstance(entry, dict):
                return PatchInspectionResult(
                    ok=False,
                    error="补丁清单 removed 包含无效条目。",
                    from_version=from_ver,
                    to_version=to_ver,
                )
            ok_path, norm_rel, path_err = _validate_rel_posix_path(
                str(entry.get("path") or ""), forbid_data_dir=True
            )
            if not ok_path:
                return PatchInspectionResult(
                    ok=False,
                    error=path_err,
                    from_version=from_ver,
                    to_version=to_ver,
                )
            dst_path = _resolve_under_base(target_dir, norm_rel)
            if dst_path is None:
                return PatchInspectionResult(
                    ok=False,
                    error=f"补丁移除目标路径越界：{norm_rel}",
                    from_version=from_ver,
                    to_version=to_ver,
                )
            if not dst_path.exists():
                warnings.append(f"待移除旧文件当前不存在（将自动跳过）：{norm_rel}")

        return PatchInspectionResult(
            ok=True,
            error="",
            from_version=from_ver,
            to_version=to_ver,
            added_count=len(added),
            modified_count=len(modified),
            removed_count=len(removed),
            warnings=warnings,
        )


def _safe_extract_patch_to_dir(zip_path: Path, stage_dir: Path) -> None:
    """将已通过校验的补丁包安全解压至暂存目录：刻意跳过外部 apply_patch.ps1，杜绝供应链脚本注入。"""
    stage_resolved = stage_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        ok_members, mem_err, members = _validate_zip_members(zf)
        if not ok_members:
            raise ValueError(mem_err)
        for norm_key, raw_name in members.items():
            # D5=A：仅解压 patch_manifest.json 与 payload/*，绝不解压并执行下载包内附带的外部 .ps1 脚本
            if norm_key.lower() == "apply_patch.ps1" or norm_key.lower().endswith(".ps1"):
                continue
            dst = (stage_resolved / Path(*norm_key.split("/"))).resolve()
            dst.relative_to(stage_resolved)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(raw_name, "r") as src_f, dst.open("wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)


def _write_trusted_apply_patch_ps1(stage_dir: Path) -> Path:
    """将本机内置受信任的 PowerShell 5.1 原子补丁脚本以 UTF-8 with BOM + CRLF 落盘至暂存目录。"""
    ps1_path = (stage_dir / "apply_patch.ps1").resolve()
    ps1_text = TRUSTED_APPLY_PATCH_PS1.replace("\r\n", "\n").replace("\n", "\r\n")
    ps1_path.write_bytes(ps1_text.encode("utf-8-sig"))
    return ps1_path


def _default_spawn_detached(cmd: list[str], *, cwd: Path) -> None:
    """默认以 Windows 独立后台进程方式拉起 PowerShell 更新脚本。"""
    kwargs: dict = {
        "cwd": str(cwd),
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        kwargs["creationflags"] = creationflags
    subprocess.Popen(cmd, **kwargs)


def stage_and_launch_patch(
    zip_path: Path | str,
    app_dir: Path | str,
    *,
    data_dir: Path | str,
    current_pid: int,
    relaunch_exe: Path | str | None = None,
    is_frozen: bool = False,
    spawn_fn=None,
) -> tuple[bool, str]:
    """完成补丁前置校验、解压暂存至独立临时目录并拉起外部 PowerShell 更新器。"""
    zpath = Path(zip_path)
    target_dir = Path(app_dir)
    data_root = Path(data_dir)

    inspection = inspect_patch_zip(zpath, target_dir, is_frozen=is_frozen)
    if not inspection.ok:
        return False, inspection.error

    stage_dir = Path(tempfile.mkdtemp(prefix="miku_patch_stage_"))
    try:
        _safe_extract_patch_to_dir(zpath, stage_dir)
        ps1_path = _write_trusted_apply_patch_ps1(stage_dir)

        data_root.mkdir(parents=True, exist_ok=True)
        result_file = (data_root / PATCH_RESULT_FILENAME).resolve()
        try:
            result_file.unlink(missing_ok=True)
        except OSError:
            pass

        eff_relaunch: Path | None
        if relaunch_exe is not None and str(relaunch_exe).strip():
            eff_relaunch = Path(relaunch_exe).resolve()
        else:
            default_exe = (target_dir / "MikuDesktop.exe").resolve()
            eff_relaunch = default_exe if default_exe.is_file() else None

        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(ps1_path.resolve()),
            "-TargetDir",
            str(target_dir.resolve()),
            "-WaitPid",
            str(max(0, int(current_pid))),
            "-ResultFile",
            str(result_file),
        ]
        if eff_relaunch is not None:
            cmd.extend(["-RelaunchExe", str(eff_relaunch)])

        if spawn_fn is not None:
            spawn_fn(cmd)
        else:
            _default_spawn_detached(cmd, cwd=stage_dir)
    except Exception as exc:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False, f"启动增量补丁更新器失败：{exc}"

    from_label = inspection.from_version or APP_VERSION
    to_label = inspection.to_version or "新版本"
    return (
        True,
        f"已就绪增量补丁（{from_label} → {to_label}，共 {inspection.total_changes} 项变更），即将退出并自动重启。",
    )


def consume_patch_result(data_dir: Path | str) -> dict | None:
    """读取并安全清理 `data_dir / last_patch_result.json`，供重启后展示更新轻提示。"""
    result_path = Path(data_dir) / PATCH_RESULT_FILENAME
    if not result_path.is_file():
        return None
    raw_obj = None
    try:
        text = result_path.read_text(encoding="utf-8-sig")
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            raw_obj = parsed
    except (OSError, UnicodeDecodeError, ValueError):
        raw_obj = None
    finally:
        try:
            result_path.unlink(missing_ok=True)
        except OSError:
            pass

    if raw_obj is None:
        return None
    return {
        "ok": bool(raw_obj.get("ok", False)),
        "from_version": str(raw_obj.get("from_version") or ""),
        "to_version": str(raw_obj.get("to_version") or ""),
        "applied": int(raw_obj.get("applied") or 0) if str(raw_obj.get("applied", "")).lstrip("-").isdigit() else 0,
        "error": str(raw_obj.get("error") or ""),
    }


__all__ = (
    "PATCH_RESULT_FILENAME",
    "TRUSTED_APPLY_PATCH_PS1",
    "PatchInspectionResult",
    "inspect_patch_zip",
    "stage_and_launch_patch",
    "consume_patch_result",
)

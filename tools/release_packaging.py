# -*- coding: utf-8 -*-
"""MikuDesktop 发布期分层 Zip、确定性归档、SHA-256 清单、增量补丁与离线说明书构建模块。"""
from __future__ import annotations

from collections.abc import Sequence
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import zipfile

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from miku_core.app_meta import APP_VERSION


DETERMINISTIC_ZIP_DATETIME = (2026, 1, 1, 0, 0, 0)
# 已经高度压缩的二进制媒体/归档采用 STORED 极大加速打包与解压
STORE_EXTS = {".zip", ".webp", ".png", ".jpg", ".jpeg", ".gif", ".mp3", ".mp4", ".7z", ".rar"}


def is_pajama_clips_addon_asset(rel_posix: str) -> bool:
    """判断相对路径是否属于睡衣 24fps 动作包 (Addon_PajamaClips)：assets/skins/pajama/actions/<action>/clip*.zip。"""
    raw = str(rel_posix).replace("\\", "/").strip("/")
    if not raw:
        return False
    p = raw[len("assets/") :] if raw.startswith("assets/") else raw
    parts = p.split("/")
    if len(parts) != 5:
        return False
    if parts[0] != "skins" or parts[1] != "pajama" or parts[2] != "actions" or not parts[3]:
        return False
    fname = parts[4].lower()
    return fname.startswith("clip") and fname.endswith(".zip")


def is_festival_idle_addon_asset(rel_posix: str) -> bool:
    """判断相对路径是否属于节日手绘小动作包 (Addon_FestivalIdle)：assets/festival-costumes/painted-idle/**。"""
    raw = str(rel_posix).replace("\\", "/").strip("/")
    if not raw:
        return False
    p = raw[len("assets/") :] if raw.startswith("assets/") else raw
    return p == "festival-costumes/painted-idle" or p.startswith("festival-costumes/painted-idle/")


def is_core_excluded_asset(rel_posix: str) -> bool:
    """判断文件在 Core 精简版中是否应剥离（归入可选 Addon 扩展包）。"""
    return is_pajama_clips_addon_asset(rel_posix) or is_festival_idle_addon_asset(rel_posix)


def _inline_md(text: str) -> str:
    esc = html.escape(text)
    # 先抽离行内代码，避免内部星号/括号被误替换
    code_slots: list[str] = []

    def _stash_code(m: re.Match) -> str:
        code_slots.append(f"<code>{m.group(1)}</code>")
        return f"\x00CODE{len(code_slots) - 1}\x00"

    esc = re.sub(r"`([^`]+)`", _stash_code, esc)
    esc = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', esc)
    esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
    for idx, snippet in enumerate(code_slots):
        esc = esc.replace(f"\x00CODE{idx}\x00", snippet)
    return esc


def _next_non_empty(lines: list[str], start: int) -> tuple[int, str] | None:
    for idx in range(start, len(lines)):
        if lines[idx].strip():
            return idx, lines[idx]
    return None


def _leading_spaces(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def markdown_to_pretty_html(md_text: str, *, version: str = APP_VERSION) -> str:
    """将安装说明书 Markdown 转换为离线单页 HTML，完整保留有序列表编号与嵌套子块。"""
    lines = md_text.splitlines()
    out: list[str] = []
    in_ul = False
    in_ol = False
    in_ol_li = False
    ol_expected = 1
    in_nested_ul = False
    in_nested_quote = False
    in_table = False
    in_quote = False
    in_code = False
    code_lines: list[str] = []

    def close_nested():
        nonlocal in_nested_ul, in_nested_quote
        if in_nested_ul:
            out.append("</ul>")
            in_nested_ul = False
        if in_nested_quote:
            out.append("</blockquote>")
            in_nested_quote = False

    def close_ol():
        nonlocal in_ol, in_ol_li, ol_expected
        close_nested()
        if in_ol_li:
            out.append("</li>")
            in_ol_li = False
        if in_ol:
            out.append("</ol>")
            in_ol = False
            ol_expected = 1

    def close_blocks():
        nonlocal in_ul, in_quote, in_table
        close_ol()
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_quote:
            out.append("</blockquote>")
            in_quote = False
        if in_table:
            out.append("</tbody></table>")
            in_table = False

    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        indent = _leading_spaces(raw)

        # 围栏代码块
        if s.startswith("```"):
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
                code_lines = []
                in_code = False
            else:
                if not in_ol_li:
                    close_blocks()
                else:
                    close_nested()
                in_code = True
                code_lines = []
            i += 1
            continue
        if in_code:
            code_lines.append(raw)
            i += 1
            continue

        # 空行处理：在有序列表内向前探测，避免缩进子块或列表项间隔空行打断 <ol> 导致全部变 1.
        if not s:
            if in_table:
                out.append("</tbody></table>")
                in_table = False
            if in_quote:
                out.append("</blockquote>")
                in_quote = False
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_ol:
                close_nested()
                nxt = _next_non_empty(lines, i + 1)
                keep_ol = False
                if nxt is not None:
                    _, nxt_raw = nxt
                    nxt_indent = _leading_spaces(nxt_raw)
                    nxt_s = nxt_raw.strip()
                    if nxt_indent >= 2:
                        keep_ol = True
                    elif nxt_indent < 2 and re.match(r"^\d+\.\s+", nxt_s):
                        keep_ol = True
                if not keep_ol:
                    close_ol()
            i += 1
            continue

        # 水平分隔线
        if s == "---":
            close_blocks()
            out.append("<hr/>")
            i += 1
            continue

        # 表格
        if s.startswith("|") and s.endswith("|"):
            if in_ol:
                close_ol()
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_quote:
                out.append("</blockquote>")
                in_quote = False
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not in_table:
                out.append(
                    "<table><thead><tr>"
                    + "".join(f"<th>{_inline_md(c)}</th>" for c in cells)
                    + "</tr></thead><tbody>"
                )
                in_table = True
                if i + 1 < len(lines) and re.match(r"^\|\s*[-:]+", lines[i + 1].strip()):
                    i += 1
            else:
                out.append("<tr>" + "".join(f"<td>{_inline_md(c)}</td>" for c in cells) + "</tr>")
            i += 1
            continue
        if in_table:
            out.append("</tbody></table>")
            in_table = False

        # 处于有序列表项内部且为缩进续行（缩进段落 / 缩进子列表 / 缩进引用块）
        if in_ol and in_ol_li and indent >= 2:
            if s.startswith("> "):
                if in_nested_ul:
                    out.append("</ul>")
                    in_nested_ul = False
                if not in_nested_quote:
                    out.append("<blockquote>")
                    in_nested_quote = True
                out.append(f"<p>{_inline_md(s[2:])}</p>")
            elif s.startswith("- "):
                if in_nested_quote:
                    out.append("</blockquote>")
                    in_nested_quote = False
                if not in_nested_ul:
                    out.append("<ul>")
                    in_nested_ul = True
                out.append(f"<li>{_inline_md(s[2:])}</li>")
            else:
                close_nested()
                out.append(f"<p>{_inline_md(s)}</p>")
            i += 1
            continue

        # 标题
        if s.startswith("# "):
            close_blocks()
            out.append(f"<h1>{_inline_md(s[2:])}</h1>")
        elif s.startswith("## "):
            close_blocks()
            out.append(f"<h2>{_inline_md(s[3:])}</h2>")
        elif s.startswith("### "):
            close_blocks()
            out.append(f"<h3>{_inline_md(s[4:])}</h3>")
        # 顶级引用块
        elif s.startswith("> "):
            close_ol()
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_quote:
                out.append("<blockquote>")
                in_quote = True
            out.append(f"<p>{_inline_md(s[2:])}</p>")
        # 顶级有序列表项
        elif re.match(r"^(\d+)\.\s+", s) and indent < 2:
            m = re.match(r"^(\d+)\.\s+(.*)$", s)
            assert m is not None
            num = int(m.group(1))
            item_text = m.group(2)
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_quote:
                out.append("</blockquote>")
                in_quote = False
            if not in_ol:
                ol_tag = f'<ol start="{num}">' if num != 1 else "<ol>"
                out.append(ol_tag)
                in_ol = True
                ol_expected = num
            else:
                close_nested()
                if in_ol_li:
                    out.append("</li>")
                    in_ol_li = False
            if num != ol_expected:
                out.append(f'<li value="{num}"><p>{_inline_md(item_text)}</p>')
                ol_expected = num + 1
            else:
                out.append(f"<li><p>{_inline_md(item_text)}</p>")
                ol_expected += 1
            in_ol_li = True
        # 顶级无序列表项
        elif s.startswith("- "):
            close_ol()
            if in_quote:
                out.append("</blockquote>")
                in_quote = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline_md(s[2:])}</li>")
        else:
            close_blocks()
            out.append(f"<p>{_inline_md(s)}</p>")
        i += 1

    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
    close_blocks()

    body = "\n".join(out)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>MikuDesktop {version} 使用说明书</title>
<style>
  :root {{
    --bg: #f3f9f6;
    --card: #ffffff;
    --ink: #1e3b35;
    --muted: #5b7871;
    --accent: #318a76;
    --accent-soft: #e6f5f0;
    --border: #d7e8e1;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 36px 20px 64px;
    background: linear-gradient(180deg, #eef7f3 0%, #f8f6fc 100%);
    color: var(--ink);
    font-family: "Microsoft YaHei UI", "Segoe UI", system-ui, sans-serif;
    line-height: 1.75;
  }}
  .wrap {{
    max-width: 880px; margin: 0 auto;
    background: var(--card); border: 1px solid var(--border);
    border-radius: 22px; padding: 42px 48px;
    box-shadow: 0 18px 46px rgba(32, 74, 65, 0.08);
  }}
  h1 {{ margin: 0 0 18px; font-size: 28px; color: #194d42; letter-spacing: 0.4px; }}
  h2 {{
    margin: 34px 0 14px; padding-left: 12px;
    border-left: 4px solid var(--accent);
    font-size: 20px; color: #1f5c4f;
  }}
  h3 {{ margin: 22px 0 10px; font-size: 16px; color: #2b6a5d; }}
  p {{ margin: 8px 0; }}
  ul, ol {{ margin: 8px 0 14px; padding-left: 24px; }}
  li {{ margin: 8px 0; }}
  li > p:first-child {{ margin-top: 0; }}
  li > ul {{ margin: 6px 0 8px; }}
  li > blockquote {{ margin: 8px 0; }}
  a {{ color: var(--accent); text-decoration: none; border-bottom: 1px dashed #8bcab9; }}
  a:hover {{ color: #1f6556; border-bottom-style: solid; }}
  code {{
    background: var(--accent-soft); color: #175c4d;
    padding: 2px 7px; border-radius: 6px;
    font-family: Consolas, "Courier New", monospace; font-size: 0.92em;
  }}
  pre {{
    background: #f2f8f5; border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 16px; overflow-x: auto;
  }}
  pre code {{ background: transparent; padding: 0; }}
  blockquote {{
    margin: 14px 0; padding: 12px 18px;
    background: #f5fbf8; border-left: 4px solid #72c4b0;
    border-radius: 0 12px 12px 0; color: var(--muted);
  }}
  blockquote p {{ margin: 4px 0; }}
  table {{
    width: 100%; border-collapse: collapse; margin: 16px 0;
    font-size: 14px; overflow: hidden; border-radius: 12px;
    border: 1px solid var(--border);
  }}
  th, td {{ padding: 11px 14px; border-bottom: 1px solid #e7f0ec; text-align: left; }}
  th {{ background: #eef7f3; color: #1e574b; font-weight: 700; }}
  tr:last-child td {{ border-bottom: 0; }}
  hr {{ border: 0; border-top: 1px solid #e4efe9; margin: 26px 0; }}
</style>
</head>
<body>
<div class="wrap">
{body}
</div>
</body>
</html>
"""


_PUBLIC_SAFE_MANUAL_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (
        "内置 72 句初音离线语音与 150 张初音表情包",
        "内置 150 张初音表情包，语音支持自由接入本机或在线 TTS 接口",
    ),
    (
        "晚间 20:00 后换上居家睡衣，零点自动休息",
        "零点自动休息",
    ),
    (
        "72 句初音离线语音和 150 张表情包",
        "150 张表情包",
    ),
    (
        "软件自带离线初音语音，完全不需要配置下面这些也能正常使用。",
        "公开版不含离线语音包，不配置语音也能正常使用全部文字陪伴、表情包与桌宠互动；如需开口朗读或翻唱，可按需接入：",
    ),
)


def adapt_manual_for_public_safe(md_text: str) -> str:
    """将安装使用说明书 Markdown 中的内置离线语音与居家睡衣描述精准适配为公开安全版表述。"""
    adapted = md_text
    for old, new in _PUBLIC_SAFE_MANUAL_REPLACEMENTS:
        adapted = adapted.replace(old, new)
    return adapted


def write_portable_helpers_and_manual(
    dist_app_dir: Path,
    root: Path,
    *,
    version: str = APP_VERSION,
    public_safe: bool = False,
) -> None:
    """生成纯净无乱码的一键快捷方式/自启脚本，以及归整后的双格式安装使用说明书。"""
    mode_tag = "（公开安全版）" if public_safe else ""
    print(
        f"[5/8] 生成快捷方式/自启工具与双格式安装使用说明书{mode_tag}（HTML 置顶 + MD 归入 docs/）...",
        flush=True,
    )
    target_dir = Path(dist_app_dir)
    root_path = Path(root)
    tools_dir = target_dir / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    docs_dir = target_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    # 若仓库根目录存在开源协议与第三方合规声明，自动随附到发行目录根目录及 docs/
    src_license = root_path / "LICENSE"
    if src_license.is_file():
        shutil.copy2(src_license, target_dir / "LICENSE")
    src_third_party = root_path / "THIRD_PARTY_LICENSES.txt"
    if src_third_party.is_file():
        shutil.copy2(src_third_party, target_dir / "THIRD_PARTY_LICENSES.txt")
        shutil.copy2(src_third_party, docs_dir / "THIRD_PARTY_LICENSES.txt")

    # PowerShell 统一快捷方式与开机自启管理工具（UTF-8 with BOM，零中文乱码）
    ps1_content = r'''param(
    [Parameter(Mandatory=$true)]
    [ValidateSet("DesktopShortcut", "EnableAutoStart", "DisableAutoStart")]
    [string]$Action
)
$ErrorActionPreference = 'Stop'
$appRoot = Split-Path -Parent $PSScriptRoot
$exePath = Join-Path $appRoot 'MikuDesktop.exe'
$icoPath = Join-Path $appRoot 'assets\miku.ico'
$runKey  = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$runName = 'Miku Desktop'

if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    Write-Host "[错误] 未找到主程序：$exePath" -ForegroundColor Red
    exit 1
}

if ($Action -eq 'DesktopShortcut') {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $lnkPath = Join-Path $desktop 'Miku Desktop.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($lnkPath)
    $sc.TargetPath = $exePath
    $sc.WorkingDirectory = $appRoot
    if (Test-Path -LiteralPath $icoPath) { $sc.IconLocation = $icoPath }
    $sc.Description = 'MikuDesktop 初音未来桌面伴侣'
    $sc.Save()
    Write-Host "[成功] 已在桌面创建快捷方式：$lnkPath" -ForegroundColor Green
}
elseif ($Action -eq 'EnableAutoStart') {
    $cmd = '"' + $exePath + '"'
    New-ItemProperty -LiteralPath $runKey -Name $runName -PropertyType String -Value $cmd -Force | Out-Null
    Write-Host "[成功] 已开启 Windows 登录自启（指向 $exePath）。" -ForegroundColor Green
}
elseif ($Action -eq 'DisableAutoStart') {
    $props = Get-ItemProperty -LiteralPath $runKey -ErrorAction SilentlyContinue
    if ($null -ne $props -and ($props.PSObject.Properties.Name -contains $runName)) {
        Remove-ItemProperty -LiteralPath $runKey -Name $runName -Force
        Write-Host "[成功] 已取消 Windows 开机自启。" -ForegroundColor Green
    } else {
        Write-Host "[提示] 当前未设置开机自启，无需取消。" -ForegroundColor Yellow
    }
}
'''
    (tools_dir / "manage_shortcut.ps1").write_text(ps1_content, encoding="utf-8-sig", newline="\r\n")

    # 三个纯 ASCII 安全编码的中文名 .bat（调用 PowerShell 执行，绝不乱码）
    bat_templates = {
        "创建桌面快捷方式.bat": "DesktopShortcut",
        "设置开机自启.bat": "EnableAutoStart",
        "取消开机自启.bat": "DisableAutoStart",
    }
    for bat_name, action in bat_templates.items():
        bat = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "cd /d \"%~dp0\"\r\n"
            f"powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%~dp0tools\\manage_shortcut.ps1\" -Action {action}\r\n"
            "echo.\r\n"
            "pause\r\n"
        )
        (target_dir / bat_name).write_bytes(bat.encode("ascii"))

    # Markdown 说明书归入 docs/，根目录保留双击浏览器直接阅览的高颜值离线 HTML 说明书
    md_src = root_path / "docs" / "安装与使用说明书.md"
    md_text = md_src.read_text(encoding="utf-8")
    if public_safe:
        md_text = adapt_manual_for_public_safe(md_text)
    (docs_dir / "安装与使用说明书.md").write_text(md_text, encoding="utf-8")
    html_text = markdown_to_pretty_html(md_text, version=version)
    (target_dir / "安装与使用说明书.html").write_text(html_text, encoding="utf-8")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_deterministic_zip(
    out_zip: Path,
    file_entries: list[tuple[Path, str]],
    *,
    memory_entries: Sequence[tuple[str, bytes]] = (),
    store_exts: set[str] | frozenset[str] = STORE_EXTS,
    date_time: tuple[int, int, int, int, int, int] = DETERMINISTIC_ZIP_DATETIME,
) -> int:
    """以确定性时间戳、排序与智能压缩（STORE_EXTS）写入 ZIP，并在写完后执行 testzip() 校验。"""
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()

    all_entries: list[tuple[str, Path | None, bytes | None]] = []
    for fp, arcname in file_entries:
        all_entries.append((arcname, fp, None))
    for arcname, raw in memory_entries:
        all_entries.append((arcname, None, raw))
    all_entries.sort(key=lambda item: item[0])

    with zipfile.ZipFile(
        out_zip,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
        allowZip64=True,
    ) as zf:
        for arcname, fp, raw in all_entries:
            suf = Path(arcname).suffix.lower()
            comp = zipfile.ZIP_STORED if suf in store_exts else zipfile.ZIP_DEFLATED
            info = zipfile.ZipInfo(arcname, date_time=date_time)
            info.compress_type = comp
            info.create_system = 0
            info.external_attr = 0o100644 << 16
            if fp is not None:
                fsize = fp.stat().st_size
                with fp.open("rb") as src_f, zf.open(
                    info,
                    "w",
                    force_zip64=fsize >= zipfile.ZIP64_LIMIT,
                ) as dst_f:
                    shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)
            else:
                assert raw is not None
                with zf.open(info, "w", force_zip64=len(raw) >= zipfile.ZIP64_LIMIT) as dst_f:
                    dst_f.write(raw)

    with zipfile.ZipFile(out_zip, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"ZIP 完整性校验失败，损坏条目: {bad}")
    return len(all_entries)


def write_sha256sums(
    zip_path: Path | None,
    exe_path: Path | None,
    out_path: Path,
    extra_files: tuple[Path | tuple[Path, str], ...] | list = (),
) -> Path:
    """生成 release/SHA256SUMS.txt，覆盖压缩包、主程序及可选 Core/Addon/Patch 产物。"""
    entries: list[tuple[Path, str]] = []
    if zip_path is not None:
        zp = Path(zip_path)
        entries.append((zp, zp.name))
    if exe_path is not None:
        ep = Path(exe_path)
        entries.append((ep, f"MikuDesktop/{ep.name}"))
    for item in extra_files or ():
        if isinstance(item, tuple):
            p, label = Path(item[0]), str(item[1])
        else:
            p = Path(item)
            label = p.name
        entries.append((p, label))

    lines: list[str] = []
    seen_labels: set[str] = set()
    for target, label in entries:
        if label in seen_labels:
            continue
        if target.is_file():
            lines.append(f"{_sha256_file(target)}  {label}")
            seen_labels.add(label)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8", newline="\n")
    return out_path


def generate_file_manifest(
    dist_dir: Path,
    *,
    version: str,
    edition: str = "full",
    out_dir: Path,
    exclude_fn=None,
) -> dict:
    """扫描发布目录全部文件并按 POSIX 相对路径排序写出 SHA-256 文件清单。"""
    src_dir = Path(dist_dir)
    files: dict[str, dict[str, int | str]] = {}
    total_bytes = 0
    collected: list[tuple[str, Path]] = []
    for dp, ds, fs in os.walk(src_dir):
        ds.sort()
        fs.sort()
        for f in fs:
            fp = Path(dp) / f
            rel = fp.relative_to(src_dir).as_posix()
            if exclude_fn is not None and exclude_fn(rel):
                continue
            collected.append((rel, fp))
    collected.sort(key=lambda item: item[0])

    for rel, fp in collected:
        sz = fp.stat().st_size
        total_bytes += sz
        files[rel] = {
            "size": sz,
            "sha256": _sha256_file(fp),
        }

    manifest = {
        "schema_version": 1,
        "version": version,
        "edition": edition,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "files": files,
    }
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    payload_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    edition_path = target_dir / f"file_manifest_{version}_{edition}.json"
    edition_path.write_text(payload_text, encoding="utf-8", newline="\n")
    if edition == "full":
        compat_path = target_dir / f"file_manifest_{version}.json"
        compat_path.write_text(payload_text, encoding="utf-8", newline="\n")
    return manifest


def _build_apply_patch_ps1() -> str:
    """生成 Windows PowerShell 5.1 严格兼容的工业级原子校验、进程等待、重启与失败自动回滚补丁脚本。"""
    return r'''param(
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
    if ([string]::IsNullOrWhiteSpace($ResultFile)) {
        return
    }
    try {
        $resDir = Split-Path -Parent $ResultFile
        if (-not [string]::IsNullOrWhiteSpace($resDir) -and -not (Test-Path -LiteralPath $resDir -PathType Container)) {
            New-Item -ItemType Directory -Path $resDir -Force | Out-Null
        }
        $obj = [ordered]@{
            ok = $Ok
            from_version = $FromVer
            to_version = $ToVer
            applied = $AppliedCount
            error = $ErrorMsg
        }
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
    if ([string]::IsNullOrWhiteSpace($RelPosix)) {
        throw "补丁清单包含空路径。"
    }
    if ($RelPosix.IndexOf([char]0) -ge 0) {
        throw "检测到非法空字节路径：$RelPosix"
    }
    $slashNorm = $RelPosix.Replace('\', '/').Trim()
    if ($slashNorm.StartsWith('/') -or [System.IO.Path]::IsPathRooted($RelPosix) -or ($slashNorm -match '^[A-Za-z]:') -or ($slashNorm.IndexOf(':') -ge 0)) {
        throw "检测到非法绝对路径或盘符路径：$RelPosix"
    }
    $rawParts = $slashNorm.Split('/')
    $cleanParts = New-Object System.Collections.Generic.List[string]
    foreach ($seg in $rawParts) {
        if ([string]::IsNullOrEmpty($seg) -or $seg -eq '.') {
            continue
        }
        if ($seg -eq '..') {
            throw "检测到非法越界路径：$RelPosix"
        }
        $cleanParts.Add($seg)
    }
    if ($cleanParts.Count -eq 0) {
        throw "补丁清单包含无效路径：$RelPosix"
    }
    if ($cleanParts[0].ToLowerInvariant() -eq 'data') {
        throw "安全拦截：严禁补丁触碰用户个人数据目录 data/ ($RelPosix)"
    }
    $normRel = [string]::Join('\', $cleanParts.ToArray())
    $baseFull = [System.IO.Path]::GetFullPath($BaseDir).TrimEnd('\') + '\'
    $combined = [System.IO.Path]::GetFullPath((Join-Path $BaseDir $normRel))
    if (-not $combined.StartsWith($baseFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "检测到越界目标路径：$RelPosix"
    }
    return $combined
}

# 可选：等待目标主进程安全退出（最长 25 秒），避免文件占用冲突
if ($WaitPid -gt 0) {
    $deadline = [DateTime]::UtcNow.AddSeconds(25)
    while ([DateTime]::UtcNow -lt $deadline) {
        $proc = Get-Process -Id $WaitPid -ErrorAction SilentlyContinue
        if ($null -eq $proc) {
            break
        }
        Start-Sleep -Milliseconds 200
    }
    $stillRunning = Get-Process -Id $WaitPid -ErrorAction SilentlyContinue
    if ($null -ne $stillRunning) {
        Fail-Patch "等待主进程退出超时（PID=$WaitPid，已等待 25 秒），已取消补丁写入。"
    }
    Start-Sleep -Milliseconds 200
}

if (-not (Test-Path -LiteralPath $TargetDir -PathType Container)) {
    Fail-Patch "目标目录不存在：$TargetDir"
}

$targetRoot = (Resolve-Path -LiteralPath $TargetDir).Path
$patchRoot = $PSScriptRoot
$manifestPath = Join-Path $patchRoot 'patch_manifest.json'
$payloadRoot = Join-Path $patchRoot 'payload'

if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    Fail-Patch "缺少补丁清单：$manifestPath"
}

try {
    $manifestJson = [System.IO.File]::ReadAllText($manifestPath, [System.Text.Encoding]::UTF8)
    $manifest = $manifestJson | ConvertFrom-Json
    if ($null -ne $manifest.from_version) { $fromVersion = [string]$manifest.from_version }
    if ($null -ne $manifest.to_version) { $toVersion = [string]$manifest.to_version }
} catch {
    Fail-Patch "无法解析补丁清单：$($_.Exception.Message)"
}

$added = @(if ($null -ne $manifest.added) { $manifest.added })
$modified = @(if ($null -ne $manifest.modified) { $manifest.modified })
$removed = @(if ($null -ne $manifest.removed) { $manifest.removed })

# 阶段 1：前置完整性、路径护栏与 modified 基线 old_sha256 校验（任一项不通过立即中止，目标目录零修改）
$writeItems = New-Object System.Collections.Generic.List[object]
$removeItems = New-Object System.Collections.Generic.List[object]

try {
    foreach ($item in $added) {
        if ($null -eq $item) { continue }
        $rel = [string]$item.path
        $expected = ([string]$item.sha256).ToLowerInvariant()
        $srcPath = Resolve-SafeRelPath $payloadRoot $rel
        $dstPath = Resolve-SafeRelPath $targetRoot $rel
        if (-not (Test-Path -LiteralPath $srcPath -PathType Leaf)) {
            throw "补丁缺少负载文件：$rel"
        }
        $actual = Get-Sha256Lower $srcPath
        if ($actual -ne $expected) {
            throw "补丁文件 SHA-256 校验失败：$rel (期望 $expected，实际 $actual)"
        }
        $writeItems.Add([PSCustomObject]@{
            Rel = $rel
            Src = $srcPath
            Dst = $dstPath
            ExpectedSha = $expected
        })
    }

    foreach ($item in $modified) {
        if ($null -eq $item) { continue }
        $rel = [string]$item.path
        $expected = ([string]$item.sha256).ToLowerInvariant()
        $srcPath = Resolve-SafeRelPath $payloadRoot $rel
        $dstPath = Resolve-SafeRelPath $targetRoot $rel
        if (-not (Test-Path -LiteralPath $srcPath -PathType Leaf)) {
            throw "补丁缺少负载文件：$rel"
        }
        $actual = Get-Sha256Lower $srcPath
        if ($actual -ne $expected) {
            throw "补丁文件 SHA-256 校验失败：$rel (期望 $expected，实际 $actual)"
        }
        $hasOldSha = ($item.PSObject.Properties.Name -contains 'old_sha256') -and (-not [string]::IsNullOrWhiteSpace([string]$item.old_sha256))
        if ($hasOldSha) {
            $expectedOldSha = ([string]$item.old_sha256).Trim().ToLowerInvariant()
            if (-not (Test-Path -LiteralPath $dstPath -PathType Leaf)) {
                throw "目标文件不存在或类型异常，基线 old_sha256 校验失败：$rel"
            }
            $currentSha = Get-Sha256Lower $dstPath
            if ($currentSha -ne $expectedOldSha) {
                throw "目标文件基线 old_sha256 不匹配（版本不符或文件已改动）：$rel (期望 $expectedOldSha，实际 $currentSha)"
            }
        }
        $writeItems.Add([PSCustomObject]@{
            Rel = $rel
            Src = $srcPath
            Dst = $dstPath
            ExpectedSha = $expected
        })
    }

    foreach ($item in $removed) {
        if ($null -eq $item) { continue }
        $rel = [string]$item.path
        $dstPath = Resolve-SafeRelPath $targetRoot $rel
        $removeItems.Add([PSCustomObject]@{
            Rel = $rel
            Dst = $dstPath
        })
    }
} catch {
    Fail-Patch $_.Exception.Message
}

# 阶段 2：备份将被覆盖/删除的文件至 .patch_backup_<ts>，原子应用并在任一步失败时 100% 自动回滚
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
            if (-not (Test-Path -LiteralPath $bakDir -PathType Container)) {
                New-Item -ItemType Directory -Path $bakDir -Force | Out-Null
            }
            Copy-Item -LiteralPath $w.Dst -Destination $bakPath -Force
            $backedUp.Add([PSCustomObject]@{ Dst = $w.Dst; Bak = $bakPath })
        }
    }
    foreach ($r in $removeItems) {
        if ((Test-Path -LiteralPath $r.Dst -PathType Leaf) -and $backedSet.Add($r.Dst)) {
            $bakPath = Resolve-SafeRelPath $backupRoot $r.Rel
            $bakDir = Split-Path -Parent $bakPath
            if (-not (Test-Path -LiteralPath $bakDir -PathType Container)) {
                New-Item -ItemType Directory -Path $bakDir -Force | Out-Null
            }
            Copy-Item -LiteralPath $r.Dst -Destination $bakPath -Force
            $backedUp.Add([PSCustomObject]@{ Dst = $r.Dst; Bak = $bakPath })
        }
    }

    foreach ($w in $writeItems) {
        $existed = Test-Path -LiteralPath $w.Dst -PathType Leaf
        $dstDir = Split-Path -Parent $w.Dst
        if (-not (Test-Path -LiteralPath $dstDir -PathType Container)) {
            New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
        }
        if (-not $existed) {
            $created.Add($w.Dst)
        }
        Copy-Item -LiteralPath $w.Src -Destination $w.Dst -Force
        $writtenSha = Get-Sha256Lower $w.Dst
        if ($writtenSha -ne $w.ExpectedSha) {
            throw "写入后 SHA-256 校验不一致：$($w.Rel)"
        }
    }

    foreach ($r in $removeItems) {
        if (Test-Path -LiteralPath $r.Dst -PathType Leaf) {
            Remove-Item -LiteralPath $r.Dst -Force
        }
    }

    if (Test-Path -LiteralPath $backupRoot) {
        Remove-Item -LiteralPath $backupRoot -Recurse -Force
    }

    $appliedCount = $added.Count + $modified.Count + $removed.Count
    Write-PatchResult $true $fromVersion $toVersion $appliedCount ""
    Write-Host ("[成功] 补丁应用完成（新增 {0}，更新 {1}，移除 {2}）。" -f $added.Count, $modified.Count, $removed.Count) -ForegroundColor Green

    if (-not [string]::IsNullOrWhiteSpace($RelaunchExe) -and (Test-Path -LiteralPath $RelaunchExe -PathType Leaf)) {
        try {
            Start-Process -FilePath $RelaunchExe -WorkingDirectory $targetRoot
        } catch {
            Write-Host "[警告] 自动拉起新版程序失败：$($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    exit 0
}
catch {
    $errMsg = $_.Exception.Message
    Write-Host "[错误] 补丁应用失败，正在自动回滚：$errMsg" -ForegroundColor Red
    $rollbackOk = $true
    foreach ($newFile in $created) {
        try {
            if (Test-Path -LiteralPath $newFile -PathType Leaf) {
                Remove-Item -LiteralPath $newFile -Force
            }
        } catch {
            $rollbackOk = $false
        }
    }
    foreach ($b in $backedUp) {
        try {
            $dstDir = Split-Path -Parent $b.Dst
            if (-not (Test-Path -LiteralPath $dstDir -PathType Container)) {
                New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
            }
            Copy-Item -LiteralPath $b.Bak -Destination $b.Dst -Force
        } catch {
            $rollbackOk = $false
        }
    }
    if ($rollbackOk -and (Test-Path -LiteralPath $backupRoot)) {
        Remove-Item -LiteralPath $backupRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
    Write-PatchResult $false $fromVersion $toVersion 0 $errMsg
    Write-Host "[回滚] 原目录状态已完整恢复。" -ForegroundColor Yellow
    exit 1
}
'''


def build_incremental_patch(
    old_manifest_path: Path,
    new_dist_dir: Path,
    out_zip: Path,
    *,
    from_version: str = "",
    to_version: str = APP_VERSION,
) -> dict:
    """对比旧文件清单与新发布目录，构建带 patch_manifest.json 与原子校验脚本 apply_patch.ps1 的增量补丁包。"""
    old_raw = json.loads(Path(old_manifest_path).read_text(encoding="utf-8-sig"))
    old_files_raw = old_raw.get("files", old_raw) if isinstance(old_raw, dict) else {}
    old_files: dict[str, dict[str, int | str]] = {
        str(k).replace("\\", "/").strip("/"): v
        for k, v in old_files_raw.items()
        if isinstance(v, dict) and "sha256" in v
    }
    eff_from = from_version or (str(old_raw.get("version", "")) if isinstance(old_raw, dict) else "")

    new_dir = Path(new_dist_dir)
    new_files: dict[str, dict[str, int | str]] = {}
    new_paths: dict[str, Path] = {}
    for dp, ds, fs in os.walk(new_dir):
        ds.sort()
        fs.sort()
        for f in fs:
            fp = Path(dp) / f
            rel = fp.relative_to(new_dir).as_posix()
            first_seg = rel.split("/", 1)[0].lower()
            if first_seg == "data":
                raise ValueError(f"安全拦截：发布目录禁止向增量补丁打包 data/ 个人数据文件：{rel}")
            new_paths[rel] = fp
            new_files[rel] = {
                "size": fp.stat().st_size,
                "sha256": _sha256_file(fp),
            }

    added: list[dict] = []
    modified: list[dict] = []
    removed: list[dict] = []
    payload_entries: list[tuple[Path, str]] = []

    for rel in sorted(new_files):
        info = new_files[rel]
        if rel not in old_files:
            added.append({"path": rel, "size": info["size"], "sha256": info["sha256"]})
            payload_entries.append((new_paths[rel], f"payload/{rel}"))
        elif str(old_files[rel]["sha256"]).lower() != str(info["sha256"]).lower():
            modified.append(
                {
                    "path": rel,
                    "size": info["size"],
                    "sha256": info["sha256"],
                    "old_sha256": str(old_files[rel]["sha256"]).lower(),
                    "old_size": old_files[rel].get("size"),
                }
            )
            payload_entries.append((new_paths[rel], f"payload/{rel}"))

    for rel in sorted(old_files):
        if rel not in new_files:
            removed.append(
                {
                    "path": rel,
                    "old_sha256": str(old_files[rel]["sha256"]).lower(),
                    "old_size": old_files[rel].get("size"),
                }
            )

    patch_manifest = {
        "schema_version": 1,
        "from_version": eff_from,
        "to_version": to_version,
        "payload_root": "payload",
        "added": added,
        "modified": modified,
        "removed": removed,
        "counts": {
            "added": len(added),
            "modified": len(modified),
            "removed": len(removed),
        },
    }
    manifest_bytes = (json.dumps(patch_manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    ps1_text = _build_apply_patch_ps1().replace("\r\n", "\n").replace("\n", "\r\n")
    ps1_bytes = ps1_text.encode("utf-8-sig")

    zip_target = Path(out_zip)
    _write_deterministic_zip(
        zip_target,
        payload_entries,
        memory_entries=[
            ("patch_manifest.json", manifest_bytes),
            ("apply_patch.ps1", ps1_bytes),
        ],
    )
    return {
        **patch_manifest,
        "out_zip": str(zip_target),
        "zip_bytes": zip_target.stat().st_size,
    }


def _collect_dist_entries(src_dir: Path, *, prefix: str = "MikuDesktop", predicate=None) -> list[tuple[Path, str]]:
    entries: list[tuple[Path, str]] = []
    for dp, ds, fs in os.walk(src_dir):
        ds.sort()
        fs.sort()
        for f in fs:
            fp = Path(dp) / f
            rel = fp.relative_to(src_dir).as_posix()
            if predicate is not None and not predicate(rel):
                continue
            arcname = f"{prefix}/{rel}" if prefix else rel
            entries.append((fp, arcname))
    return entries


def create_release_zip(
    dist_app_dir: Path,
    out_zip: Path,
    sha256sums_path: Path | None = None,
    *,
    write_sums: bool = True,
) -> Path:
    src_dir = Path(dist_app_dir)
    zip_target = Path(out_zip)

    print(f"[8/8] 正在智能打包完整分发压缩包: {zip_target}", flush=True)
    t0 = time.time()
    entries = _collect_dist_entries(src_dir, prefix="MikuDesktop")
    file_count = _write_deterministic_zip(zip_target, entries)
    sz_mb = zip_target.stat().st_size / (1024 * 1024)
    print(
        f"  [PASS] 完整压缩包生成并校验通过！共 {file_count} 个文件，体积 {sz_mb:.2f} MB，耗时 {time.time() - t0:.1f}s",
        flush=True,
    )
    if write_sums and sha256sums_path is not None:
        sums_file = write_sha256sums(zip_target, src_dir / "MikuDesktop.exe", Path(sha256sums_path))
        print(f"  [PASS] 已生成 SHA-256 校验清单: {sums_file}", flush=True)
    return zip_target


def create_core_zip(dist_app_dir: Path, out_zip: Path) -> Path:
    """打包 Core 精简版（剥离 Addon_PajamaClips 与 Addon_FestivalIdle，保留其余全部运行时核心资产）。"""
    src_dir = Path(dist_app_dir)
    zip_target = Path(out_zip)
    print(f"[8/8] 正在打包 Core 精简便携版: {zip_target}", flush=True)
    t0 = time.time()
    entries = _collect_dist_entries(
        src_dir,
        prefix="MikuDesktop",
        predicate=lambda rel: not is_core_excluded_asset(rel),
    )
    file_count = _write_deterministic_zip(zip_target, entries)
    sz_mb = zip_target.stat().st_size / (1024 * 1024)
    print(
        f"  [PASS] Core 精简包校验通过！共 {file_count} 个文件，体积 {sz_mb:.2f} MB，耗时 {time.time() - t0:.1f}s",
        flush=True,
    )
    return zip_target


def create_addon_zips(
    dist_app_dir: Path,
    out_dir: Path,
    *,
    version: str = APP_VERSION,
) -> dict[str, Path]:
    """导出独立扩展包（解压覆盖至 Core 目录即可无损升级为 Full；空扩展包自动跳过不写出）。"""
    src_dir = Path(dist_app_dir)
    target_dir = Path(out_dir)
    pajama_zip = target_dir / f"MikuDesktop_Addon_PajamaClips_{version}.zip"
    festival_zip = target_dir / f"MikuDesktop_Addon_FestivalIdle_{version}.zip"

    pajama_entries = _collect_dist_entries(src_dir, prefix="", predicate=is_pajama_clips_addon_asset)
    festival_entries = _collect_dist_entries(src_dir, prefix="", predicate=is_festival_idle_addon_asset)

    t0 = time.time()
    produced: dict[str, Path] = {}
    summary_parts: list[str] = []

    if pajama_entries:
        n_pajama = _write_deterministic_zip(pajama_zip, pajama_entries)
        produced["pajama_clips"] = pajama_zip
        summary_parts.append(f"PajamaClips({n_pajama} 文件, {pajama_zip.stat().st_size / (1024 * 1024):.2f} MB)")
    else:
        if pajama_zip.exists():
            pajama_zip.unlink()
        summary_parts.append("PajamaClips(无匹配资产，已跳过)")

    if festival_entries:
        n_fest = _write_deterministic_zip(festival_zip, festival_entries)
        produced["festival_idle"] = festival_zip
        summary_parts.append(f"FestivalIdle({n_fest} 文件, {festival_zip.stat().st_size / (1024 * 1024):.2f} MB)")
    else:
        if festival_zip.exists():
            festival_zip.unlink()
        summary_parts.append("FestivalIdle(无匹配资产，已跳过)")

    print(
        f"  [PASS] 扩展包导出通过！{' / '.join(summary_parts)}，耗时 {time.time() - t0:.1f}s",
        flush=True,
    )
    return produced


def _strip_core_addons_in_place(dist_app_dir: Path) -> int:
    """原地移除 Core 精简版不需要的两块扩展包资产文件及由此产生的空目录。"""
    removed = 0
    for fp in list(Path(dist_app_dir).rglob("*")):
        if fp.is_file():
            rel = fp.relative_to(dist_app_dir).as_posix()
            if is_core_excluded_asset(rel):
                fp.unlink()
                removed += 1
    painted_idle_dir = Path(dist_app_dir) / "assets" / "festival-costumes" / "painted-idle"
    if painted_idle_dir.is_dir():
        shutil.rmtree(painted_idle_dir, ignore_errors=True)
    return removed

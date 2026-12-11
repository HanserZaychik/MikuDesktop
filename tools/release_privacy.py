# -*- coding: utf-8 -*-
"""MikuDesktop 发布期动态隐私与安全审计规则及目录/归档扫描模块。"""
from __future__ import annotations

import os
from pathlib import Path
import re
import zipfile


DEFAULT_ROOT = Path(__file__).resolve().parents[1]

PRIVACY_FORBIDDEN_NAMES = frozenset(
    {
        "data",
        "settings.json",
        "conversation.json",
        "conversation_archive.sqlite3",
        "desktop_memory.sqlite3",
        "agenda.json",
        "local_tts_dir.txt",
        "local_tts_server.log",
        "local_tts_server.log.1",
        "tts_cache",
        "local_asr_dir.txt",
        "local_asr_server.log",
        "local_asr_server.log.1",
        "asr_cache",
        "local_sing_dir.txt",
        "local_sing_server.log",
        "local_sing_server.log.1",
        "sing_covers",
        "sing_capture_tmp",
        "ambient_cache",
        ".longloop_v2",
        "daily_lot.json",
        "dynamic_greetings.json",
        "festival_visits.json",
        "companion_state.json",
        "weather-cache.json",
        "desktop_history.json",
        "sfx_cache",
        "chat_stickers",
        "sticker_cache",
        "covers.json",
        "runtime.log",
        "runtime.log.1",
        "runtime.log.2",
        "startup-error.log",
        ".env",
    }
)

PRIVACY_FORBIDDEN_SUFFIXES = (".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".bak")

PRIVACY_TEXT_EXTS = frozenset(
    {
        ".py",
        ".ps1",
        ".cs",
        ".bat",
        ".cmd",
        ".txt",
        ".md",
        ".html",
        ".json",
        ".vbs",
        ".env",
        ".ini",
        ".cfg",
        ".toml",
    }
)

PRIVACY_ZIP_TEXT_EXTS = frozenset({".json", ".txt", ".md", ".ini", ".cfg", ".py", ".ps1"})
PRIVACY_ZIP_MAX_MEMBER_BYTES = 2 * 1024 * 1024


def build_privacy_patterns(
    *,
    username: str | None = None,
    root: Path | None = None,
) -> tuple[str, ...]:
    """动态构建隐私红线正则列表：自动包含当前本机 USERNAME、仓库根路径及通用密钥模式。"""
    patterns: list[str] = [
        r"F:[\\/]+Miku_bot",
        r"sk-[A-Za-z0-9_-]{16,}",
        r"sk-proj-[A-Za-z0-9_-]{20,}",
        r"AIza[0-9A-Za-z_-]{35}",
        r"dpapi:[A-Za-z0-9+/=]{16,}",
        r"Antigravity_Workspace",
        r"Miku_Sing_Lab",
    ]

    user = (os.environ.get("USERNAME", "") if username is None else str(username)).strip()
    if len(user) >= 2:
        patterns.append(rf"Users[\\/]+{re.escape(user)}(?:[\\/]|$|\b)")

    repo_root = Path(DEFAULT_ROOT if root is None else root)
    for variant in (str(repo_root), repo_root.as_posix()):
        cleaned = variant.rstrip("\\/")
        if cleaned:
            patterns.append(re.escape(cleaned))

    # 保持顺序去重
    return tuple(dict.fromkeys(patterns))


PRIVACY_FORBIDDEN_PATTERNS = build_privacy_patterns()


def run_privacy_audit(
    dist_app_dir: Path,
    *,
    root: Path | None = None,
    patterns: tuple[str, ...] | list[str] | None = None,
) -> dict[str, int]:
    """执行发布目录自动化动态隐私与安全审计，拦截敏感目录/文件/路径/密钥及非 _internal ZIP 内文本泄漏。"""
    print("[6/8] 执行发布目录自动化动态隐私与安全审计...", flush=True)
    target_dir = Path(dist_app_dir)

    for dp, ds, fs in os.walk(target_dir):
        for d in ds:
            if d.lower() in PRIVACY_FORBIDDEN_NAMES:
                raise RuntimeError(f"隐私审计失败：发现敏感目录 {Path(dp) / d}")
        for f in fs:
            low_f = f.lower()
            if (
                low_f in PRIVACY_FORBIDDEN_NAMES
                or low_f.endswith(PRIVACY_FORBIDDEN_SUFFIXES)
                or (low_f.startswith("diag_") and low_f.endswith(".zip"))
            ):
                raise RuntimeError(f"隐私审计失败：发现敏感文件 {Path(dp) / f}")

    active_patterns = tuple(patterns) if patterns is not None else build_privacy_patterns(root=root)
    compiled = [re.compile(p, re.IGNORECASE) for p in active_patterns]
    scanned = 0
    scanned_zip_members = 0
    for dp, _, fs in os.walk(target_dir):
        rel_parts = Path(dp).relative_to(target_dir).parts
        if "_internal" in rel_parts:
            continue
        for f in fs:
            p = Path(dp) / f
            suf = p.suffix.lower()
            if suf in PRIVACY_TEXT_EXTS:
                scanned += 1
                txt = p.read_text(encoding="utf-8", errors="ignore")
                for rx in compiled:
                    m = rx.search(txt)
                    if m:
                        raise RuntimeError(f"隐私审计失败：{p} 命中敏感内容 {m.group(0)!r}")
            elif suf == ".zip":
                try:
                    with zipfile.ZipFile(p, "r") as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            member_suf = Path(info.filename).suffix.lower()
                            if (
                                member_suf not in PRIVACY_ZIP_TEXT_EXTS
                                or info.file_size >= PRIVACY_ZIP_MAX_MEMBER_BYTES
                            ):
                                continue
                            scanned_zip_members += 1
                            txt = zf.read(info).decode("utf-8", errors="ignore")
                            for rx in compiled:
                                m = rx.search(txt)
                                if m:
                                    raise RuntimeError(
                                        f"隐私审计失败：归档 {p} 内成员 {info.filename} 命中敏感内容 {m.group(0)!r}"
                                    )
                except zipfile.BadZipFile as exc:
                    raise RuntimeError(f"隐私审计失败：无法解析归档 {p}: {exc}") from exc
    print(
        f"  [PASS] 动态隐私审计全绿（扫描 {scanned} 个文本/脚本/配置 + {scanned_zip_members} 个归档文本成员，"
        f"{len(compiled)} 条规则，0 个人路径、0 密钥、0 隐私库）",
        flush=True,
    )
    return {
        "scanned_files": scanned,
        "scanned_zip_members": scanned_zip_members,
        "rule_count": len(compiled),
    }

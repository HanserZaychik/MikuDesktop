# -*- coding: utf-8 -*-
"""一键个人伴侣档案备份与跨机迁徙引擎（纯标准库，严格零 PySide6 依赖，D9=A）。

核心保障：
- SQLite WAL 安全在线备份：强制通过 `sqlite3.Connection.backup()` 导出一致快照，绝不直接拷贝可能含未 checkpoint WAL 的裸数据库；
- DPAPI 本机密钥自动脱敏：导出 `settings.json` 时剥离 `api_key`、`tts_api_key`、`asr_api_key` 并记录至 manifest，且过滤本机目录提示文件；
- D9=A 默认轻量核心档案：`include_media=False` 仅包含核心伴侣档案与自定义白噪音轨，勾选后可选附带 `chat_stickers/` 与 `sing_covers/`；
- 导入强一致与失败原子回滚：全量 SHA-256 校验通过才落地，清理陈旧 `-wal`/`-shm`，中途任何异常 100% 回滚到导入前快照。
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
import zipfile

from miku_core.app_meta import APP_VERSION

DPAPI_SECRET_KEYS = ("api_key", "tts_api_key", "asr_api_key")
CORE_JSON_FILES = ("settings.json", "agenda.json", "daily_lot.json", "companion_state.json")
CORE_TEXT_FILES = ("chat_history.jsonl",)
OPTIONAL_MEDIA_DIRS = ("chat_stickers", "sing_covers")

# 同步涵盖设计契约与实际运行期伴侣档案存储
CORE_SQLITE_FILES = ("memory.db", "desktop_memory.sqlite3", "conversation_archive.sqlite3")
EXTRA_CORE_JSON_FILES = ("conversation.json", "desktop_history.json", "festival_visits.json", "covers.json")
CORE_DIRS = ("ambient_custom",)

# 严禁随伴侣档案误泄的本机路径/缓存/日志文件名
_FORBIDDEN_MACHINE_FILES = frozenset(
    {
        "local_tts_dir.txt",
        "local_asr_dir.txt",
        "local_sing_dir.txt",
        "runtime.log",
        "startup-error.log",
        "weather-cache.json",
        "last_patch_result.json",
    }
)
_SKIP_SUFFIXES = (".tmp", ".bak", ".log", "-wal", "-shm", "-journal")
_SECRET_KEY_LABELS: dict[str, str] = {
    "api_key": "对话 API Key",
    "tts_api_key": "语音合成（TTS）API Key",
    "asr_api_key": "语音识别（ASR）API Key",
}
_SCHEMA_VERSION = 1
_MANIFEST_NAME = "backup_manifest.json"
_MAX_MANIFEST_BYTES = 8 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_PREFIX_RE = re.compile(r"^[a-zA-Z]:")
_REPLACE_BACKOFFS = (0.02, 0.05, 0.1, 0.2)
_STORE_EXTS = frozenset({".webp", ".png", ".jpg", ".jpeg", ".gif", ".mp3", ".mp4", ".ogg", ".flac", ".m4a", ".zip"})


@dataclass
class ProfileExportResult:
    """伴侣档案导出结果。"""

    ok: bool
    dest_zip: Path
    app_version: str
    include_media: bool
    file_count: int
    total_bytes: int
    zip_bytes: int
    stripped_secret_keys: list[str] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)


@dataclass
class ProfileBackupInfo:
    """伴侣档案压缩包只读预检结果。"""

    ok: bool
    error: str = ""
    schema_version: int = 0
    app_version: str = ""
    created_at: str = ""
    include_media: bool = False
    stripped_secret_keys: list[str] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)
    file_count: int = 0
    total_bytes: int = 0


@dataclass
class ProfileRestoreResult:
    """伴侣档案还原结果。"""

    ok: bool
    restored_files: list[str] = field(default_factory=list)
    stripped_secret_keys: list[str] = field(default_factory=list)
    app_version: str = ""
    include_media: bool = False
    reconfig_hint: str = ""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_and_size_zip_member(zf: zipfile.ZipFile, member_name: str) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with zf.open(member_name, "r") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def _is_skippable_name(name: str) -> bool:
    low = name.lower()
    if low in _FORBIDDEN_MACHINE_FILES:
        return True
    if any(low.endswith(suf) for suf in _SKIP_SUFFIXES):
        return True
    if low.startswith(".") and low.endswith(".tmp"):
        return True
    return False


def _validate_archive_rel_path(raw: str) -> tuple[bool, str, str]:
    """校验归档相对路径无 zip-slip、无盘符绝对路径且不触及禁止文件。"""
    if not isinstance(raw, str) or not raw.strip():
        return False, "", "备份清单包含空文件路径。"
    if "\x00" in raw:
        return False, "", f"备份清单包含非法空字节路径：{raw!r}"
    text = raw.replace("\\", "/").strip()
    if text.startswith("/") or _DRIVE_PREFIX_RE.match(text) or ":" in text:
        return False, "", f"检测到非法绝对路径：{raw}"

    parts: list[str] = []
    for seg in text.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return False, "", f"检测到非法越界路径（zip-slip）：{raw}"
        parts.append(seg)
    if not parts:
        return False, "", f"无效路径：{raw}"

    norm = "/".join(parts)
    if parts[-1].lower() in _FORBIDDEN_MACHINE_FILES:
        return False, "", f"安全拦截：不允许导入本机路径或日志文件（{norm}）"
    if any(parts[-1].lower().endswith(suf) for suf in ("-wal", "-shm", "-journal")):
        return False, "", f"安全拦截：不允许直接导入 SQLite 事务副文件（{norm}）"

    allowed_root_files = set(CORE_SQLITE_FILES) | set(CORE_JSON_FILES) | set(EXTRA_CORE_JSON_FILES) | set(CORE_TEXT_FILES)
    allowed_dirs = set(CORE_DIRS) | set(OPTIONAL_MEDIA_DIRS)
    if len(parts) == 1:
        if parts[0] not in allowed_root_files:
            return False, "", f"备份清单包含未授权根目录文件：{norm}"
    else:
        if parts[0] not in allowed_dirs:
            return False, "", f"备份清单包含未授权子目录：{norm}"

    return True, norm, ""


def _iter_dir_files(base_dir: Path, subdir_name: str) -> list[tuple[str, Path]]:
    sub = base_dir / subdir_name
    if not sub.is_dir():
        return []
    items: list[tuple[str, Path]] = []
    for dp, ds, fs in os.walk(sub):
        ds.sort()
        fs.sort()
        for fname in fs:
            if _is_skippable_name(fname):
                continue
            fp = Path(dp) / fname
            if fp.is_file():
                rel = fp.relative_to(base_dir).as_posix()
                items.append((rel, fp))
    items.sort(key=lambda pair: pair[0])
    return items


def _all_core_flat_files() -> tuple[str, ...]:
    return (*CORE_JSON_FILES, *EXTRA_CORE_JSON_FILES, *CORE_TEXT_FILES)


def estimate_backup_sizes(data_dir: Path | str) -> dict[str, int]:
    """估算核心伴侣档案与可选媒体库（表情包/翻唱）的体积与文件数，供 UI 实时展示。"""
    root = Path(data_dir)
    core_bytes = 0
    core_files = 0
    media_bytes = 0
    media_files = 0

    if not root.is_dir():
        return {
            "core_bytes": 0,
            "media_bytes": 0,
            "core_files": 0,
            "media_files": 0,
        }

    for db_name in CORE_SQLITE_FILES:
        db_path = root / db_name
        if db_path.is_file():
            core_files += 1
            try:
                core_bytes += db_path.stat().st_size
            except OSError:
                pass
            wal_path = root / f"{db_name}-wal"
            if wal_path.is_file():
                try:
                    core_bytes += wal_path.stat().st_size
                except OSError:
                    pass

    for fname in _all_core_flat_files():
        fp = root / fname
        if fp.is_file():
            core_files += 1
            try:
                core_bytes += fp.stat().st_size
            except OSError:
                pass

    for dname in CORE_DIRS:
        for _rel, fp in _iter_dir_files(root, dname):
            core_files += 1
            try:
                core_bytes += fp.stat().st_size
            except OSError:
                pass

    for dname in OPTIONAL_MEDIA_DIRS:
        for _rel, fp in _iter_dir_files(root, dname):
            media_files += 1
            try:
                media_bytes += fp.stat().st_size
            except OSError:
                pass

    return {
        "core_bytes": int(core_bytes),
        "media_bytes": int(media_bytes),
        "core_files": int(core_files),
        "media_files": int(media_files),
    }


def _backup_sqlite_wal_safe(src_db: Path, dst_db: Path) -> None:
    """使用 sqlite3.Connection.backup() 在线备份数据库，确保未 checkpoint 的 WAL 数据 100% 完整落盘。"""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    if dst_db.exists():
        dst_db.unlink()
    with closing(sqlite3.connect(str(src_db), timeout=5.0)) as src_conn:
        try:
            src_conn.execute("PRAGMA busy_timeout=5000")
        except sqlite3.Error:
            pass
        with closing(sqlite3.connect(str(dst_db), timeout=5.0)) as dst_conn:
            src_conn.backup(dst_conn)
            dst_conn.commit()


def _sanitize_settings_for_backup(settings_path: Path, dst_path: Path) -> list[str]:
    """读取 settings.json，剥离全部 DPAPI 本机加密密钥并写出脱敏副本，返回被剥离的非空键名列表。"""
    raw_text = settings_path.read_text(encoding="utf-8-sig")
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        raise ValueError("settings.json 顶层结构异常，无法执行安全脱敏导出。")

    stripped: list[str] = []
    sanitized = dict(data)
    for key in DPAPI_SECRET_KEYS:
        val = sanitized.get(key)
        if isinstance(val, str) and val.strip():
            stripped.append(key)
            sanitized[key] = ""
        elif val is not None and str(val).strip():
            stripped.append(key)
            sanitized[key] = ""
        elif key in sanitized:
            sanitized[key] = ""

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    out_text = json.dumps(sanitized, ensure_ascii=False, indent=2) + "\n"
    dst_path.write_text(out_text, encoding="utf-8", newline="\n")
    return stripped


def _atomic_replace_file(src: Path, dst: Path) -> None:
    for attempt in range(len(_REPLACE_BACKOFFS) + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= len(_REPLACE_BACKOFFS):
                raise
            time.sleep(_REPLACE_BACKOFFS[attempt])


def export_profile_backup(
    data_dir: Path | str,
    dest_zip: Path | str,
    *,
    include_media: bool = False,
    app_version: str | None = None,
) -> ProfileExportResult:
    """导出个人伴侣档案 ZIP（SQLite WAL-safe 备份 + DPAPI 密钥脱敏 + SHA-256 清单 + 原子落盘）。"""
    root = Path(data_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"数据目录不存在：{root}")

    out_zip = Path(dest_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    eff_version = str(app_version or APP_VERSION)
    stripped_secret_keys: list[str] = []

    with tempfile.TemporaryDirectory(prefix="miku_profile_export_") as tmp_dir_str:
        stage = Path(tmp_dir_str)
        entries: list[tuple[str, Path]] = []

        # 1. SQLite 核心库（强制在线 backup 保障 WAL 一致性）
        for db_name in CORE_SQLITE_FILES:
            src_db = root / db_name
            if src_db.is_file():
                staged_db = stage / db_name
                _backup_sqlite_wal_safe(src_db, staged_db)
                entries.append((db_name, staged_db))

        # 2. settings.json（自动剥离 3 项本机 DPAPI 加密密钥）
        settings_src = root / "settings.json"
        if settings_src.is_file():
            staged_settings = stage / "settings.json"
            stripped_secret_keys = _sanitize_settings_for_backup(settings_src, staged_settings)
            entries.append(("settings.json", staged_settings))

        # 3. 其余核心伴侣 JSON 与文本档案
        for fname in _all_core_flat_files():
            if fname == "settings.json":
                continue
            fp = root / fname
            if fp.is_file() and not _is_skippable_name(fname):
                entries.append((fname, fp))

        # 4. 核心子目录（如自定义白噪音 ambient_custom/）
        for dname in CORE_DIRS:
            entries.extend(_iter_dir_files(root, dname))

        # 5. D9=A 可选大体积媒体库（默认 False，显式开启才打包）
        if include_media:
            for dname in OPTIONAL_MEDIA_DIRS:
                entries.extend(_iter_dir_files(root, dname))

        # 去重并按 POSIX 路径排序
        dedup: dict[str, Path] = {}
        for rel, fp in entries:
            dedup[rel] = fp
        ordered = sorted(dedup.items(), key=lambda item: item[0])

        manifest_files: list[dict] = []
        total_bytes = 0
        for rel, fp in ordered:
            sz = int(fp.stat().st_size)
            sha = _sha256_file(fp)
            total_bytes += sz
            manifest_files.append({"path": rel, "size": sz, "sha256": sha})

        manifest = {
            "schema_version": _SCHEMA_VERSION,
            "app_version": eff_version,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "include_media": bool(include_media),
            "stripped_secret_keys": list(stripped_secret_keys),
            "files": manifest_files,
        }
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

        tmp_zip = out_zip.parent / f".{out_zip.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        replaced = False
        try:
            with zipfile.ZipFile(
                tmp_zip,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
                allowZip64=True,
            ) as zf:
                zf.writestr(_MANIFEST_NAME, manifest_bytes, compress_type=zipfile.ZIP_DEFLATED)
                for rel, fp in ordered:
                    comp = zipfile.ZIP_STORED if fp.suffix.lower() in _STORE_EXTS else zipfile.ZIP_DEFLATED
                    zf.write(fp, arcname=rel, compress_type=comp)

            with zipfile.ZipFile(tmp_zip, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise RuntimeError(f"导出备份压缩包完整性校验失败，损坏条目：{bad}")

            _atomic_replace_file(tmp_zip, out_zip)
            replaced = True
        finally:
            if not replaced:
                try:
                    tmp_zip.unlink(missing_ok=True)
                except OSError:
                    pass

    return ProfileExportResult(
        ok=True,
        dest_zip=out_zip,
        app_version=eff_version,
        include_media=bool(include_media),
        file_count=len(manifest_files),
        total_bytes=total_bytes,
        zip_bytes=int(out_zip.stat().st_size),
        stripped_secret_keys=stripped_secret_keys,
        files=manifest_files,
    )


def inspect_profile_backup(zip_path: Path | str) -> ProfileBackupInfo:
    """只读校验伴侣档案 ZIP 的结构安全性、zip-slip 与全部文件的 SHA-256 完整性。"""
    zpath = Path(zip_path)
    if not zpath.is_file():
        return ProfileBackupInfo(ok=False, error=f"备份文件不存在：{zpath}")

    try:
        zf = zipfile.ZipFile(zpath, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        return ProfileBackupInfo(ok=False, error=f"无法打开备份压缩包：{exc}")

    with zf:
        members: dict[str, str] = {}
        for info in zf.infolist():
            raw_name = info.filename
            if "\x00" in raw_name:
                return ProfileBackupInfo(ok=False, error=f"备份包包含非法文件名：{raw_name!r}")
            clean = raw_name.replace("\\", "/")
            if clean.startswith("/") or _DRIVE_PREFIX_RE.match(clean) or ":" in clean:
                return ProfileBackupInfo(ok=False, error=f"备份包包含非法绝对路径：{raw_name}")
            segs = [s for s in clean.split("/") if s not in ("", ".")]
            if any(s == ".." for s in segs):
                return ProfileBackupInfo(ok=False, error=f"备份包存在 zip-slip 越界路径：{raw_name}")
            if not info.is_dir():
                if not segs:
                    return ProfileBackupInfo(ok=False, error=f"备份包包含无效条目：{raw_name}")
                members["/".join(segs)] = raw_name

        if _MANIFEST_NAME not in members:
            return ProfileBackupInfo(ok=False, error="备份包缺少 backup_manifest.json 清单文件。")

        m_info = zf.getinfo(members[_MANIFEST_NAME])
        if m_info.file_size > _MAX_MANIFEST_BYTES:
            return ProfileBackupInfo(ok=False, error="backup_manifest.json 体积异常过大。")

        try:
            manifest = json.loads(zf.read(m_info).decode("utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError, zipfile.BadZipFile) as exc:
            return ProfileBackupInfo(ok=False, error=f"backup_manifest.json 解析失败：{exc}")

        if not isinstance(manifest, dict):
            return ProfileBackupInfo(ok=False, error="backup_manifest.json 顶层必须为 JSON 对象。")

        schema_ver = manifest.get("schema_version")
        if schema_ver != _SCHEMA_VERSION:
            return ProfileBackupInfo(ok=False, error=f"不支持的备份清单版本：{schema_ver!r}")

        files_raw = manifest.get("files")
        if not isinstance(files_raw, list):
            return ProfileBackupInfo(ok=False, error="backup_manifest.json 缺少有效的 files 列表。")

        app_ver = str(manifest.get("app_version") or "").strip()
        created_at = str(manifest.get("created_at") or "").strip()
        include_media = bool(manifest.get("include_media", False))
        stripped_raw = manifest.get("stripped_secret_keys", [])
        stripped_keys = [str(k) for k in stripped_raw] if isinstance(stripped_raw, list) else []

        verified_files: list[dict] = []
        seen_paths: set[str] = set()
        total_bytes = 0

        for entry in files_raw:
            if not isinstance(entry, dict):
                return ProfileBackupInfo(ok=False, error="备份清单 files 包含无效条目。")
            ok_rel, norm_rel, rel_err = _validate_archive_rel_path(str(entry.get("path") or ""))
            if not ok_rel:
                return ProfileBackupInfo(ok=False, error=rel_err)
            if norm_rel in seen_paths:
                return ProfileBackupInfo(ok=False, error=f"备份清单存在重复路径：{norm_rel}")
            seen_paths.add(norm_rel)

            expected_sha = str(entry.get("sha256") or "").strip().lower()
            if not _SHA256_RE.match(expected_sha):
                return ProfileBackupInfo(ok=False, error=f"备份清单 SHA-256 格式无效：{norm_rel}")
            expected_size = entry.get("size")
            if not isinstance(expected_size, int) or expected_size < 0:
                return ProfileBackupInfo(ok=False, error=f"备份清单文件体积字段无效：{norm_rel}")

            if norm_rel not in members:
                return ProfileBackupInfo(ok=False, error=f"备份压缩包缺少清单声明的文件：{norm_rel}")

            try:
                actual_sha, actual_size = _sha256_and_size_zip_member(zf, members[norm_rel])
            except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
                return ProfileBackupInfo(ok=False, error=f"读取备份文件失败（{norm_rel}）：{exc}")

            if actual_size != expected_size or actual_sha != expected_sha:
                return ProfileBackupInfo(
                    ok=False,
                    error=f"备份文件完整性校验失败（SHA-256 不匹配，可能已损坏或被篡改）：{norm_rel}",
                )

            total_bytes += actual_size
            verified_files.append({"path": norm_rel, "size": actual_size, "sha256": actual_sha})

        return ProfileBackupInfo(
            ok=True,
            error="",
            schema_version=_SCHEMA_VERSION,
            app_version=app_ver,
            created_at=created_at,
            include_media=include_media,
            stripped_secret_keys=stripped_keys,
            files=verified_files,
            file_count=len(verified_files),
            total_bytes=total_bytes,
        )


def _write_restored_file(src: Path, dst: Path) -> None:
    """将已校验的暂存文件写入目标档案路径（独立函数便于单测注入 I/O 故障验证回滚）。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _format_reconfig_hint(stripped_secret_keys: list[str]) -> str:
    if not stripped_secret_keys:
        return "档案已完整还原，未涉及需要重新填写的加密 API 密钥。"
    labels = [_SECRET_KEY_LABELS.get(k, k) for k in stripped_secret_keys]
    joined = "、".join(labels)
    return f"出于跨机安全保护，原备份已自动脱敏本机加密密钥，请前往「陪伴设置」重新填写：{joined}。"


def _make_sibling_temp_dir(data_dir: Path, prefix: str) -> Path:
    parent = data_dir.parent if data_dir.parent.is_dir() else data_dir
    try:
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
    except OSError:
        return Path(tempfile.mkdtemp(prefix=prefix))


def import_profile_backup(zip_path: Path | str, data_dir: Path | str) -> ProfileRestoreResult:
    """校验并原子还原个人伴侣档案；清理陈旧 WAL/SHM，中途任何失败 100% 回滚到还原前快照。"""
    zpath = Path(zip_path)
    target_root = Path(data_dir)

    info = inspect_profile_backup(zpath)
    if not info.ok:
        raise ValueError(info.error)

    target_root.mkdir(parents=True, exist_ok=True)
    stage_dir = _make_sibling_temp_dir(target_root, ".miku_restore_stage_")
    snapshot_dir = _make_sibling_temp_dir(target_root, ".miku_restore_snapshot_")

    backed_up_rels: list[str] = []
    backed_up_set: set[str] = set()
    created_paths: list[Path] = []
    restored_rels: list[str] = []

    def _snapshot_if_exists(rel_posix: str) -> None:
        if rel_posix in backed_up_set:
            return
        src = target_root / Path(*rel_posix.split("/"))
        if src.is_file():
            bak = snapshot_dir / Path(*rel_posix.split("/"))
            bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, bak)
            backed_up_set.add(rel_posix)
            backed_up_rels.append(rel_posix)

    try:
        # 1. 解压并二次校验 SHA-256 至临时暂存区（此时尚未触碰 data_dir）
        staged_pairs: list[tuple[str, Path]] = []
        with zipfile.ZipFile(zpath, "r") as zf:
            members_map: dict[str, str] = {}
            for zinfo in zf.infolist():
                if not zinfo.is_dir():
                    norm_key = "/".join(s for s in zinfo.filename.replace("\\", "/").split("/") if s not in ("", "."))
                    members_map[norm_key] = zinfo.filename

            for item in info.files:
                rel = item["path"]
                expected_sha = item["sha256"]
                raw_member = members_map[rel]
                staged_file = stage_dir / Path(*rel.split("/"))
                staged_file.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(raw_member, "r") as src_f, staged_file.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)
                if _sha256_file(staged_file) != expected_sha:
                    raise ValueError(f"暂存校验失败，文件哈希不一致：{rel}")
                staged_pairs.append((rel, staged_file))

        # 2. 为现有 data_dir 拍下完整回滚快照（包含受影响的普通文件与全部 SQLite 主库及 -wal/-shm/-journal）
        sqlite_targets: list[str] = []
        for rel, _staged in staged_pairs:
            _snapshot_if_exists(rel)
            if rel in CORE_SQLITE_FILES:
                sqlite_targets.append(rel)
                for suf in ("-wal", "-shm", "-journal"):
                    _snapshot_if_exists(f"{rel}{suf}")

        # 3. 清理旧 SQLite WAL/SHM/JOURNAL 防止陈旧事务日志污染还原后的数据库
        for db_rel in sqlite_targets:
            for suf in ("-wal", "-shm", "-journal"):
                sidecar = target_root / f"{db_rel}{suf}"
                if sidecar.is_file():
                    sidecar.unlink()

        # 4. 逐项写入还原文件
        for rel, staged_file in staged_pairs:
            dst = target_root / Path(*rel.split("/"))
            existed_before = rel in backed_up_set
            if not existed_before:
                created_paths.append(dst)
            _write_restored_file(staged_file, dst)
            restored_rels.append(rel)

        return ProfileRestoreResult(
            ok=True,
            restored_files=restored_rels,
            stripped_secret_keys=list(info.stripped_secret_keys),
            app_version=info.app_version,
            include_media=info.include_media,
            reconfig_hint=_format_reconfig_hint(info.stripped_secret_keys),
        )
    except Exception as exc:
        # 100% 原子回滚：移除本次新建文件，恢复全部快照文件（含旧 SQLite WAL/SHM）
        for new_path in reversed(created_paths):
            try:
                if new_path.is_file():
                    new_path.unlink()
            except OSError:
                pass
            # 若产生了空目录则向上清理（绝不删除 target_root 本身）
            cur = new_path.parent
            while cur != target_root and target_root in cur.parents:
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent

        for rel in backed_up_rels:
            bak = snapshot_dir / Path(*rel.split("/"))
            dst = target_root / Path(*rel.split("/"))
            if bak.is_file():
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bak, dst)
                except OSError:
                    pass

        raise RuntimeError(f"伴侣档案还原失败，已自动回滚至还原前状态：{exc}") from exc
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
        shutil.rmtree(snapshot_dir, ignore_errors=True)


__all__ = (
    "DPAPI_SECRET_KEYS",
    "CORE_JSON_FILES",
    "CORE_TEXT_FILES",
    "OPTIONAL_MEDIA_DIRS",
    "CORE_SQLITE_FILES",
    "EXTRA_CORE_JSON_FILES",
    "CORE_DIRS",
    "ProfileExportResult",
    "ProfileBackupInfo",
    "ProfileRestoreResult",
    "estimate_backup_sizes",
    "export_profile_backup",
    "inspect_profile_backup",
    "import_profile_backup",
)

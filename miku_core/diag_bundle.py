# -*- coding: utf-8 -*-
"""一键导出脱敏诊断包（纯标准库，严格零 PySide6 顶层导入）。

输出 ZIP 仅包含以下严格脱敏文件：
1. env_summary.json         — 版本、frozen、OS、Python/PySide6 版本、当前皮肤/模式（零用户名/路径/主机名）
2. settings_sanitized.json  — 密钥→"<SET:len=N>"/""，路径→"<SET_CUSTOM>"/""，人设→长度摘要，地点→脱敏
3. runtime_log_tail.txt     — runtime.log 最近 <= 512KB，二次清洗
4. startup_error_log.txt    — 如存在，最近 <= 512KB，二次清洗
5. db_health.json           — SQLite 体积、表行数与 PRAGMA integrity_check（绝不导出任何聊天或记忆正文）
6. local_services_status.json — 本机回环服务端口连通状态摘要（零路径）
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import socket
import sqlite3
import sys
import tempfile
import urllib.parse
import uuid
import zipfile

from miku_core.app_meta import APP_VERSION
from miku_core.local_service_utils import parse_loopback_host_port
from miku_core.runtime_log import get_active_log_path, log_exception_throttled, sanitize_log_text


DEFAULT_APP_VERSION = APP_VERSION
MAX_LOG_TAIL_BYTES = 512 * 1024

_SECRET_SETTING_KEYS = frozenset({
    "api_key",
    "tts_api_key",
    "asr_api_key",
})
_PATH_SETTING_KEYS = frozenset({
    "bot_root",
    "qq_music_path",
    "sticker_dir",
    "tts_local_service_dir",
    "asr_local_service_dir",
    "sing_local_service_dir",
})
_URL_SETTING_KEYS = frozenset({
    "api_base_url",
    "tts_local_url",
    "tts_api_url",
    "asr_api_url",
    "asr_local_url",
    "sing_local_url",
})


def _sanitize_url_for_diag(raw: str) -> str:
    """保留协议、主机与端口摘要，剥离 userinfo 与查询参数并做二次脱敏。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlparse(text if "://" in text else f"https://{text}")
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port
        path = parsed.path or ""
        if scheme in ("http", "https") and host:
            host_fmt = f"[{host}]" if ":" in host else host
            netloc = f"{host_fmt}:{port}" if port else host_fmt
            return sanitize_log_text(f"{scheme}://{netloc}{path}")
    except ValueError:
        pass
    return sanitize_log_text(text)


def _sanitize_generic_value(val):
    if isinstance(val, str):
        return sanitize_log_text(val)
    if isinstance(val, list):
        return [_sanitize_generic_value(x) for x in val]
    if isinstance(val, tuple):
        return [_sanitize_generic_value(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _sanitize_generic_value(v) for k, v in val.items()}
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    return sanitize_log_text(str(val))


def sanitize_settings_for_diag(settings_dict: dict | None) -> dict:
    """对配置字典执行严格白名单式分类脱敏，不泄露任何密钥、路径、人设原文或地理位置。"""
    src = settings_dict if isinstance(settings_dict, dict) else {}
    out: dict = {}
    for raw_key, val in src.items():
        key = str(raw_key)
        low = key.lower()

        if key in _SECRET_SETTING_KEYS or any(tok in low for tok in ("api_key", "secret", "token", "password")):
            sval = str(val or "").strip()
            out[key] = f"<SET:len={len(sval)}>" if sval else ""
            continue

        if key in _PATH_SETTING_KEYS or low.endswith(("_dir", "_path", "_root")):
            sval = str(val or "").strip()
            out[key] = "<SET_CUSTOM>" if sval else ""
            continue

        if key == "api_system_prompt":
            sval = str(val or "")
            out[key] = f"<SET:chars={len(sval)}>" if sval.strip() else ""
            continue

        if key == "weather_place":
            sval = str(val or "").strip()
            out[key] = "<REDACTED_LOCATION>" if sval else ""
            continue

        if key in _URL_SETTING_KEYS or low.endswith("_url"):
            out[key] = _sanitize_url_for_diag(str(val or ""))
            continue

        out[key] = _sanitize_generic_value(val)
    return out


def _load_settings_fallback(data_dir: Path, settings_dict: dict | None) -> dict:
    if isinstance(settings_dict, dict):
        return dict(settings_dict)
    settings_path = Path(data_dir) / "settings.json"
    if settings_path.is_file():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                return loaded
        except (OSError, ValueError, TypeError):
            pass
    return {}


def _read_tail_sanitized(path: Path, max_bytes: int = MAX_LOG_TAIL_BYTES) -> str:
    """从文件尾部读取至多 max_bytes 字节并二次清洗。"""
    try:
        size = path.stat().st_size
        truncated = size > max_bytes
        with open(path, "rb") as fh:
            if truncated:
                fh.seek(max(0, size - max_bytes))
            raw = fh.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        if truncated:
            # 丢弃可能截断的首半行以保持可读性
            nl = text.find("\n")
            if 0 <= nl < 256:
                text = text[nl + 1 :]
            text = f"[truncated to last {max_bytes // 1024} KB]\n" + text
        return sanitize_log_text(text)
    except OSError as exc:
        return f"[unable to read log: {sanitize_log_text(type(exc).__name__)}]\n"


def _inspect_sqlite_health(db_path: Path) -> dict:
    """只读检查 SQLite 文件大小、表行数与 integrity_check，绝不读取或导出任何行内容。"""
    info: dict = {
        "exists": False,
        "size_bytes": 0,
        "wal_size_bytes": 0,
        "integrity_check": "missing",
        "tables": {},
    }
    if not db_path.is_file():
        return info

    info["exists"] = True
    try:
        info["size_bytes"] = int(db_path.stat().st_size)
    except OSError:
        info["size_bytes"] = -1

    wal_path = db_path.with_name(db_path.name + "-wal")
    if wal_path.is_file():
        try:
            info["wal_size_bytes"] = int(wal_path.stat().st_size)
        except OSError:
            info["wal_size_bytes"] = -1

    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as conn:
            try:
                conn.execute("PRAGMA busy_timeout=2000")
            except sqlite3.Error:
                pass

            try:
                row = conn.execute("PRAGMA integrity_check(1)").fetchone()
                raw_check = str(row[0]) if row and row[0] is not None else "unknown"
                info["integrity_check"] = "ok" if raw_check.lower() == "ok" else sanitize_log_text(raw_check)[:200]
            except sqlite3.Error as exc:
                info["integrity_check"] = f"error:{type(exc).__name__}"

            tables: dict[str, int] = {}
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            for (tname,) in rows:
                safe_ident = str(tname).replace('"', '""')
                try:
                    cnt_row = conn.execute(f'SELECT COUNT(*) FROM "{safe_ident}"').fetchone()
                    tables[str(tname)] = int(cnt_row[0]) if cnt_row else 0
                except sqlite3.Error:
                    tables[str(tname)] = -1
            info["tables"] = tables
    except (sqlite3.Error, OSError, ValueError) as exc:
        info["integrity_check"] = f"open_error:{type(exc).__name__}"

    return info


def _probe_loopback_tcp(host: str, port: int, *, timeout: float = 0.08) -> bool:
    """短超时 TCP 回环端口探测（仅连 127.0.0.1 / ::1，绝不发外网请求）。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _collect_local_services_status(settings: dict, extra_status: dict | None = None) -> dict:
    specs = (
        ("local_tts", "tts_mode", "tts_local_url", "tts_local_service_dir", "http://127.0.0.1:9880"),
        ("local_asr", "asr_mode", "asr_local_url", "asr_local_service_dir", "http://127.0.0.1:9881/v1/audio/transcriptions"),
        ("local_sing", "sing_local_enabled", "sing_local_url", "sing_local_service_dir", "http://127.0.0.1:9882"),
    )
    services: dict[str, dict] = {}
    for svc_key, mode_key, url_key, dir_key, default_url in specs:
        raw_url = str(settings.get(url_key) or default_url).strip() or default_url
        hp = parse_loopback_host_port(raw_url)
        mode_val = settings.get(mode_key)
        if isinstance(mode_val, bool):
            enabled = mode_val
            mode_str = "enabled" if mode_val else "disabled"
        else:
            mode_str = str(mode_val or "off").strip().lower()
            enabled = mode_str == "local"

        entry: dict = {
            "mode": mode_str,
            "enabled": enabled,
            "loopback": hp is not None,
            "host": hp[0] if hp is not None else "<NON_LOOPBACK>",
            "port": hp[1] if hp is not None else None,
            "reachable": _probe_loopback_tcp(hp[0], hp[1]) if hp is not None else False,
            "service_dir_configured": bool(str(settings.get(dir_key) or "").strip()),
        }
        services[svc_key] = entry

    result: dict = {"services": services}
    if isinstance(extra_status, dict):
        extra_svcs = extra_status.get("local_services")
        if isinstance(extra_svcs, dict):
            result["runtime_extra"] = _sanitize_generic_value(extra_svcs)
    return result


def _collect_env_summary(settings: dict, *, app_version: str = "", extra_status: dict | None = None) -> dict:
    pyside_mod = sys.modules.get("PySide6")
    pyside_ver = str(getattr(pyside_mod, "__version__", "") or "") if pyside_mod is not None else ""
    extra = extra_status if isinstance(extra_status, dict) else {}

    skin_val = extra.get("skin") or settings.get("skin") or "auto"
    mode_val = extra.get("active_mode") or settings.get("active_mode") or "normal"

    summary = {
        "app_version": sanitize_log_text(app_version or DEFAULT_APP_VERSION),
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "frozen": bool(getattr(sys, "frozen", False)),
        "os": platform.system(),
        "os_release": platform.release(),
        "os_version": sanitize_log_text(platform.version()),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "pyside6_version": pyside_ver,
        "skin": sanitize_log_text(str(skin_val)),
        "active_mode": sanitize_log_text(str(mode_val)),
    }
    safe_extra = {
        str(k): _sanitize_generic_value(v)
        for k, v in extra.items()
        if str(k) not in ("skin", "active_mode", "local_services")
    }
    if safe_extra:
        summary["extra"] = safe_extra
    return summary


def _find_startup_error_log(data_dir: Path) -> Path | None:
    candidates = (
        Path(data_dir) / "startup-error.log",
        Path(tempfile.gettempdir()) / "MikuDesktop-startup-error.log",
    )
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _find_runtime_log(data_dir: Path) -> Path | None:
    primary = Path(data_dir) / "runtime.log"
    if primary.is_file():
        return primary
    active = get_active_log_path()
    if active is not None and active.is_file():
        return active
    return None


def export_diagnostic_bundle(
    output_zip: Path | str,
    data_dir: Path | str,
    *,
    settings_dict: dict | None = None,
    app_version: str = "",
    extra_status: dict | None = None,
) -> Path:
    """生成严格脱敏诊断 ZIP 包并原子替换落盘，返回最终 ZIP 路径。"""
    out_path = Path(output_zip)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    root_dir = Path(data_dir)

    raw_settings = _load_settings_fallback(root_dir, settings_dict)
    env_summary = _collect_env_summary(raw_settings, app_version=app_version, extra_status=extra_status)
    settings_sanitized = sanitize_settings_for_diag(raw_settings)

    runtime_log_path = _find_runtime_log(root_dir)
    runtime_log_tail = (
        _read_tail_sanitized(runtime_log_path, MAX_LOG_TAIL_BYTES)
        if runtime_log_path is not None
        else "(no runtime.log found)\n"
    )

    startup_log_path = _find_startup_error_log(root_dir)
    startup_log_text = (
        _read_tail_sanitized(startup_log_path, MAX_LOG_TAIL_BYTES)
        if startup_log_path is not None
        else None
    )

    db_health = {
        "desktop_memory.sqlite3": _inspect_sqlite_health(root_dir / "desktop_memory.sqlite3"),
        "conversation_archive.sqlite3": _inspect_sqlite_health(root_dir / "conversation_archive.sqlite3"),
    }
    local_services = _collect_local_services_status(raw_settings, extra_status=extra_status)

    def _dump_json(obj) -> str:
        raw_text = json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        return sanitize_log_text(raw_text)

    tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    replaced = False
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("env_summary.json", _dump_json(env_summary).encode("utf-8"))
            zf.writestr("settings_sanitized.json", _dump_json(settings_sanitized).encode("utf-8"))
            zf.writestr("runtime_log_tail.txt", runtime_log_tail.encode("utf-8"))
            if startup_log_text is not None:
                zf.writestr("startup_error_log.txt", startup_log_text.encode("utf-8"))
            zf.writestr("db_health.json", _dump_json(db_health).encode("utf-8"))
            zf.writestr("local_services_status.json", _dump_json(local_services).encode("utf-8"))
        os.replace(tmp_path, out_path)
        replaced = True
    finally:
        if not replaced:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return out_path


def export_diagnostic_bundle_interactive(
    parent,
    data_dir: Path | str,
    *,
    settings_dict: dict | None = None,
    app_version: str = "",
    extra_status: dict | None = None,
) -> Path | None:
    """弹出系统保存对话框并导出脱敏诊断包（延迟导入 PySide6，供设置页按钮与菜单共用）。"""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    default_name = f"MikuDesktop_diag_{stamp}.zip"
    desktop_dir = Path.home() / "Desktop"
    base_dir = desktop_dir if desktop_dir.is_dir() else Path.home()
    suggested = str(base_dir / default_name)

    selected, _ = QFileDialog.getSaveFileName(
        parent,
        "导出诊断包（已自动脱敏）",
        suggested,
        "ZIP 诊断包 (*.zip)",
    )
    if not selected:
        return None

    target = Path(selected)
    if target.suffix.lower() != ".zip":
        target = target.with_suffix(".zip")

    try:
        out_path = export_diagnostic_bundle(
            target,
            data_dir,
            settings_dict=settings_dict,
            app_version=app_version,
            extra_status=extra_status,
        )
    except Exception as exc:
        log_exception_throttled("diag_bundle", "export_failed", exc, context="导出诊断包失败")
        QMessageBox.warning(
            parent,
            "导出诊断包失败",
            f"无法写入诊断包文件：{sanitize_log_text(str(exc))[:160]}",
        )
        return None

    QMessageBox.information(
        parent,
        "诊断包已导出",
        (
            f"已成功导出脱敏诊断包：\n{out_path.name}\n\n"
            "包内已自动移除 API 密钥、本地目录、用户名与聊天/记忆正文，可放心用于问题排查。"
        ),
    )
    return out_path

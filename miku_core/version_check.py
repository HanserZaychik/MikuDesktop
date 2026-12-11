# -*- coding: utf-8 -*-
"""轻量无感版本检测核心引擎（D9=A，纯标准库，严格零 PySide6 依赖）。

设计边界与安全隐私守卫：
- 仅允许 `https://` 公开更新源；严格拦截 `http://`、`file://`、`localhost`、`127.*`、`::1`、
  私网/链路本地/保留 IP 及跨站重定向（防 SSRF）；
- `offline=True` 或 `smoke_test=True` 时物理零发包直接返回温和离线提示；
- 零遥测最小请求头（仅 `User-Agent: MikuDesktop/{APP_SEMVER}` 与 `Accept: application/vnd.github+json`），
  绝不携带 Cookie、设备 ID、系统信息或本机路径；
- 复用 `miku_core.local_service_utils.read_bounded(..., max_bytes=128 * 1024)` 与显式 `<= 5.0s` 超时保护；
- 支持双源：优先自定义静态 JSON `feed_url`，其次 GitHub Releases API `repo`。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from miku_core.app_meta import APP_SEMVER
from miku_core.local_service_utils import read_bounded
from miku_core.runtime_log import log_exception_throttled

AUTO_CHECK_INTERVAL_SECONDS = 7 * 86400
MAX_RESPONSE_BYTES = 128 * 1024
MAX_PATCH_DOWNLOAD_BYTES = 150 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 5.0
PATCH_DOWNLOAD_TIMEOUT_SECONDS = 30.0
MAX_REDIRECTS = 3
MAX_URL_LENGTH = 2048
MAX_NOTES_SHORT_CHARS = 240
_PATCH_CHUNK_BYTES = 64 * 1024

_SEMVER_RE = re.compile(r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:$|[\.\-\+\s])")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_OBFUSCATED_IPV4_SEG_RE = re.compile(r"^(?:0x[0-9a-f]+|\d+)$", re.IGNORECASE)
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_FORBIDDEN_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_GITHUB_SOURCE_HOSTS = frozenset({"github.com", "api.github.com"})


@dataclass
class VersionCheckResult:
    """单次版本检测的结构化结果。"""

    ok: bool
    has_update: bool = False
    current_version: str = APP_SEMVER
    latest_version: str = ""
    release_url: str = ""
    patch_url: str = ""
    notes_short: str = ""
    error: str = ""
    checked_at: float = 0.0
    source: str = ""
    portable_url: str = ""
    patch_sha256: str = ""
    patch_size: int = 0
    patch_from_version: str = ""
    min_version: str = ""
    patches: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class PatchDownloadResult:
    """受控 HTTPS 补丁下载与整包 SHA-256 校验结果。"""

    ok: bool
    path: Path | None = None
    sha256: str = ""
    size: int = 0
    cancelled: bool = False
    error: str = ""


def _safe_sha256_or_empty(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().lower()
    return cleaned if _SHA256_HEX_RE.fullmatch(cleaned) else ""


def _safe_nonneg_int(raw: Any) -> int:
    if isinstance(raw, bool):
        return 0
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 0
    return val if val > 0 else 0


def parse_semver(ver: str) -> tuple[int, int, int]:
    """解析语义化版本号为 ``(major, minor, patch)`` 整数三元组；无效输入返回 ``(0, 0, 0)``。"""
    if not isinstance(ver, str):
        return (0, 0, 0)
    text = ver.strip()
    if not text:
        return (0, 0, 0)
    match = _SEMVER_RE.match(text)
    if match is None:
        return (0, 0, 0)
    major = int(match.group(1))
    minor = int(match.group(2)) if match.group(2) is not None else 0
    patch = int(match.group(3)) if match.group(3) is not None else 0
    return (major, minor, patch)


def is_newer_version(remote: str, current: str = APP_SEMVER) -> bool:
    """按语义化数字三元组严格比较远端版本是否高于当前版本（绝不用字符串字典序）。"""
    remote_tuple = parse_semver(remote)
    if remote_tuple == (0, 0, 0):
        return False
    current_tuple = parse_semver(current)
    return remote_tuple > current_tuple


def validate_github_repo(repo: str) -> tuple[bool, str]:
    """校验 GitHub 仓库标识是否符合 ``owner/repo`` 格式并排除路径穿越或本机路径。"""
    if not isinstance(repo, str):
        return False, "仓库标识必须为字符串。"
    text = repo.strip()
    if not text:
        return False, "仓库标识为空。"
    if ":" in text or "\\" in text or ".." in text:
        return False, "仓库标识包含非法路径字符。"
    if not _REPO_RE.fullmatch(text):
        return False, "GitHub 仓库格式无效，应为 owner/repo。"
    owner, name = text.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        return False, "GitHub 仓库名称无效。"
    if owner.startswith(".") or name.startswith("."):
        return False, "GitHub 仓库名称不能以点开头。"
    return True, ""


def _is_non_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_non_public_ip(ip_obj.ipv4_mapped)
    return False


def validate_update_url(url: str) -> tuple[bool, str]:
    """严格校验更新源 / 发布页 URL：仅允许公开 ``https://`` 地址，拦截私网、回环与非 HTTPS 协议。"""
    if not isinstance(url, str):
        return False, "更新地址必须为字符串。"
    text = url.strip()
    if not text:
        return False, "更新地址为空。"
    if len(text) > MAX_URL_LENGTH:
        return False, "更新地址长度超出安全上限。"
    if _CONTROL_OR_SPACE_RE.search(text):
        return False, "更新地址包含非法空白或控制字符。"

    try:
        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return False, "更新地址格式解析失败。"

    if parsed.scheme.lower() != "https":
        return False, "出于安全限制，仅允许 https:// 协议的更新地址。"
    if parsed.username is not None or parsed.password is not None:
        return False, "更新地址禁止携带凭据信息。"

    try:
        port = parsed.port
    except ValueError:
        return False, "更新地址端口无效。"
    if port is not None and not (1 <= port <= 65535):
        return False, "更新地址端口超出有效范围。"

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "更新地址缺少有效主机名。"
    if host == "localhost" or host.endswith(_FORBIDDEN_HOST_SUFFIXES):
        return False, "出于安全限制，禁止访问本机或内网域名。"

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_non_public_ip(ip_obj):
            return False, "出于安全限制，禁止访问回环、私网或保留 IP 地址。"
        return True, ""

    # 域名必须包含至少两个标签，且拦截十进制/十六进制/八进制混淆 IPv4 字面量
    labels = host.split(".")
    if len(labels) < 2:
        return False, "出于安全限制，更新地址必须使用完整的公网域名。"
    if all(_OBFUSCATED_IPV4_SEG_RE.fullmatch(seg) for seg in labels):
        return False, "出于安全限制，禁止使用混淆 IP 地址。"
    if not all(_DNS_LABEL_RE.fullmatch(seg) for seg in labels):
        return False, "更新地址主机名包含非法字符。"

    return True, ""


def _build_request_headers() -> dict[str, str]:
    """构造零遥测最小 HTTP 请求头（绝不附带 Cookie、设备 ID、系统版本或本机路径）。"""
    return {
        "User-Agent": f"MikuDesktop/{APP_SEMVER}",
        "Accept": "application/vnd.github+json",
    }


def _sanitize_notes_short(raw: Any) -> str:
    """将远端更新摘要清洗为紧凑短文案（去除多余空行与 Markdown 标记并截断）。"""
    if not isinstance(raw, str):
        return ""
    lines: list[str] = []
    for raw_line in raw.splitlines():
        cleaned = raw_line.strip().lstrip("#").strip()
        if not cleaned:
            continue
        lines.append(cleaned)
        if len(" ".join(lines)) >= MAX_NOTES_SHORT_CHARS:
            break
    summary = " ".join(lines).strip()
    if len(summary) > MAX_NOTES_SHORT_CHARS:
        summary = summary[: MAX_NOTES_SHORT_CHARS - 3].rstrip() + "..."
    return summary


def _safe_https_or_empty(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    candidate = raw.strip()
    if not candidate:
        return ""
    ok, _ = validate_update_url(candidate)
    return candidate if ok else ""


class _SameHostHttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """受控防重定向处理器：仅允许同主机同端口的公开 ``https://`` 重定向，拒绝跨站与降级跳转。"""

    def __init__(self, *, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self._max_redirects = max(0, int(max_redirects))
        self._redirect_count = 0

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        self._redirect_count += 1
        if self._redirect_count > self._max_redirects:
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                "重定向次数超出安全上限",
                headers,
                fp,
            )

        target_url = urllib.parse.urljoin(req.full_url, str(newurl or "").strip())
        ok_url, reason = validate_update_url(target_url)
        if not ok_url:
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                f"已拒绝不安全重定向：{reason}",
                headers,
                fp,
            )

        orig_parsed = urllib.parse.urlparse(req.full_url)
        dest_parsed = urllib.parse.urlparse(target_url)
        orig_host = (orig_parsed.hostname or "").strip().lower().rstrip(".")
        dest_host = (dest_parsed.hostname or "").strip().lower().rstrip(".")
        orig_port = orig_parsed.port or 443
        dest_port = dest_parsed.port or 443
        if not orig_host or orig_host != dest_host or orig_port != dest_port:
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                "已出于安全限制拒绝跨站 HTTP 重定向",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, target_url)


class _AllowedPatchRedirectHandler(urllib.request.HTTPRedirectHandler):
    """受控补丁下载重定向处理器：仅放行同源 HTTPS 或 GitHub -> *.githubusercontent.com（443）。"""

    def __init__(self, *, max_redirects: int = 5) -> None:
        super().__init__()
        self._max_redirects = max(0, int(max_redirects))
        self._redirect_count = 0

    @staticmethod
    def is_redirect_host_allowed(orig_host: str, dest_host: str, orig_port: int, dest_port: int) -> bool:
        oh = orig_host.strip().lower().rstrip(".")
        dh = dest_host.strip().lower().rstrip(".")
        if not oh or not dh:
            return False
        if oh == dh and orig_port == dest_port:
            return True
        if oh in _GITHUB_SOURCE_HOSTS and dest_port == 443 and dh.endswith(".githubusercontent.com"):
            # 确保为真实二级子域（如 objects.githubusercontent.com / release-assets.githubusercontent.com）
            prefix = dh[: -len(".githubusercontent.com")]
            return bool(prefix) and all(_DNS_LABEL_RE.fullmatch(lbl) for lbl in prefix.split("."))
        return False

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        self._redirect_count += 1
        if self._redirect_count > self._max_redirects:
            raise urllib.error.HTTPError(req.full_url, code, "补丁下载重定向次数超出安全上限", headers, fp)

        target_url = urllib.parse.urljoin(req.full_url, str(newurl or "").strip())
        ok_url, reason = validate_update_url(target_url)
        if not ok_url:
            raise urllib.error.HTTPError(req.full_url, code, f"已拒绝不安全补丁重定向：{reason}", headers, fp)

        orig_p = urllib.parse.urlparse(req.full_url)
        dest_p = urllib.parse.urlparse(target_url)
        if not self.is_redirect_host_allowed(
            orig_p.hostname or "",
            dest_p.hostname or "",
            orig_p.port or 443,
            dest_p.port or 443,
        ):
            raise urllib.error.HTTPError(req.full_url, code, "已出于安全限制拒绝非白名单跨域补丁重定向", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, target_url)


def _open_request(req: urllib.request.Request, *, timeout: float, opener: Any = None) -> Any:
    if opener is not None:
        open_fn = getattr(opener, "open", None)
        if callable(open_fn):
            return open_fn(req, timeout=timeout)
        if callable(opener):
            return opener(req, timeout=timeout)
        raise TypeError("opener 必须提供 open() 方法或可调用。")
    default_opener = urllib.request.build_opener(_SameHostHttpsRedirectHandler())
    return default_opener.open(req, timeout=timeout)


def _parse_patches_map(raw: Any) -> dict[str, dict[str, Any]]:
    """清洗静态 feed 中的多基线 patches 映射（仅保留合法 HTTPS 链接与 64 位 SHA-256）。"""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    for raw_key, item in raw.items():
        from_ver = str(raw_key or "").strip()
        if not from_ver or not isinstance(item, dict):
            continue
        p_url = _safe_https_or_empty(item.get("url") or item.get("patch_url"))
        p_sha = _safe_sha256_or_empty(item.get("sha256") or item.get("patch_sha256"))
        if not p_url:
            continue
        cleaned[from_ver] = {
            "url": p_url,
            "sha256": p_sha,
            "size": _safe_nonneg_int(item.get("size") or item.get("patch_size")),
            "filename": str(item.get("filename") or "").strip(),
        }
    return cleaned


def _parse_feed_payload(data: dict[str, Any], *, current_version: str, checked_at: float) -> VersionCheckResult:
    semver_raw = str(data.get("semver") or "").strip()
    version_raw = str(data.get("version") or data.get("tag_name") or "").strip()
    compare_ver = semver_raw if parse_semver(semver_raw) != (0, 0, 0) else version_raw
    latest_ver = version_raw or semver_raw
    if parse_semver(compare_ver) == (0, 0, 0):
        return VersionCheckResult(
            ok=False,
            current_version=current_version,
            error="更新源返回的版本号格式无效。",
            checked_at=checked_at,
            source="feed",
        )

    release_url = _safe_https_or_empty(data.get("release_url") or data.get("html_url"))
    patch_url = _safe_https_or_empty(data.get("patch_url"))
    patch_sha256 = _safe_sha256_or_empty(data.get("patch_sha256"))
    patch_size = _safe_nonneg_int(data.get("patch_size"))
    patch_from_version = str(data.get("patch_from_version") or "").strip()
    min_version = str(data.get("min_version") or "").strip()
    portable_url = _safe_https_or_empty(data.get("portable_url") or data.get("download_url"))
    notes_short = _sanitize_notes_short(data.get("notes_short") or data.get("notes") or "")

    patches = _parse_patches_map(data.get("patches"))
    cur_sv = parse_semver(current_version)
    if patches and cur_sv != (0, 0, 0):
        for from_key, meta in patches.items():
            if parse_semver(from_key) == cur_sv:
                patch_url = str(meta.get("url") or "")
                patch_sha256 = str(meta.get("sha256") or "")
                patch_size = _safe_nonneg_int(meta.get("size"))
                patch_from_version = from_key
                break

    return VersionCheckResult(
        ok=True,
        has_update=is_newer_version(compare_ver, current_version),
        current_version=current_version,
        latest_version=latest_ver,
        release_url=release_url,
        patch_url=patch_url,
        notes_short=notes_short,
        error="",
        checked_at=checked_at,
        source="feed",
        portable_url=portable_url,
        patch_sha256=patch_sha256,
        patch_size=patch_size,
        patch_from_version=patch_from_version,
        min_version=min_version,
        patches=patches,
    )


def _parse_github_payload(
    data: dict[str, Any],
    *,
    repo: str,
    current_version: str,
    checked_at: float,
) -> VersionCheckResult:
    if data.get("draft") is True:
        return VersionCheckResult(
            ok=False,
            current_version=current_version,
            error="当前发布仓库尚无已正式发布的版本。",
            checked_at=checked_at,
            source="github",
        )

    tag_name = str(data.get("tag_name") or data.get("name") or "").strip()
    if parse_semver(tag_name) == (0, 0, 0):
        return VersionCheckResult(
            ok=False,
            current_version=current_version,
            error="远端发布标签不包含有效版本号。",
            checked_at=checked_at,
            source="github",
        )

    patch_url = ""
    portable_url = ""
    core_url = ""
    raw_assets = data.get("assets")
    if isinstance(raw_assets, list):
        for asset in raw_assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip()
            low = name.lower()
            dl_url = _safe_https_or_empty(asset.get("browser_download_url"))
            if not dl_url:
                continue
            if not patch_url and low.startswith("mikudesktop_patch_to_") and low.endswith(".zip"):
                patch_url = dl_url
            elif not portable_url and low.startswith("mikudesktop_windows_portable_") and low.endswith(".zip"):
                portable_url = dl_url
            elif not core_url and low.startswith("mikudesktop_core_") and low.endswith(".zip"):
                core_url = dl_url

    if not portable_url:
        portable_url = core_url

    release_url = _safe_https_or_empty(data.get("html_url")) or portable_url or f"https://github.com/{repo}/releases"
    notes_short = _sanitize_notes_short(data.get("body") or "")
    return VersionCheckResult(
        ok=True,
        has_update=is_newer_version(tag_name, current_version),
        current_version=current_version,
        latest_version=tag_name,
        release_url=release_url,
        patch_url=patch_url,
        notes_short=notes_short,
        error="",
        checked_at=checked_at,
        source="github",
        portable_url=portable_url,
    )


def fetch_latest_release(
    *,
    repo: str = "",
    feed_url: str = "",
    current_version: str = APP_SEMVER,
    offline: bool = False,
    smoke_test: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    opener: Any = None,
) -> VersionCheckResult:
    """拉取最新发行版元信息（优先 ``feed_url``，其次 ``repo``；离线/冒烟零发包）。"""
    checked_at = time.time()
    cur_ver = str(current_version or APP_SEMVER).strip() or APP_SEMVER

    if offline or smoke_test:
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error="当前处于离线或冒烟运行模式，已跳过在线版本检测，可直接导入本地增量补丁包。",
            checked_at=checked_at,
            source="offline",
        )

    try:
        timeout_val = float(timeout)
        if not math.isfinite(timeout_val):
            raise ValueError
        eff_timeout = max(0.5, min(MAX_TIMEOUT_SECONDS, timeout_val))
    except (TypeError, ValueError):
        eff_timeout = DEFAULT_TIMEOUT_SECONDS

    feed_clean = str(feed_url or "").strip()
    repo_clean = str(repo or "").strip()

    if feed_clean:
        ok_url, reason = validate_update_url(feed_clean)
        if not ok_url:
            return VersionCheckResult(
                ok=False,
                has_update=False,
                current_version=cur_ver,
                error=f"更新源地址未通过安全校验：{reason}",
                checked_at=checked_at,
                source="feed",
            )
        target_url = feed_clean
        source = "feed"
    elif repo_clean:
        ok_repo, reason = validate_github_repo(repo_clean)
        if not ok_repo:
            return VersionCheckResult(
                ok=False,
                has_update=False,
                current_version=cur_ver,
                error=reason,
                checked_at=checked_at,
                source="github",
            )
        target_url = f"https://api.github.com/repos/{repo_clean}/releases/latest"
        source = "github"
    else:
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error="尚未配置在线版本检测源，可直接导入本地增量补丁包，或在配置中填写更新源后再试。",
            checked_at=checked_at,
            source="unconfigured",
        )

    req = urllib.request.Request(target_url, headers=_build_request_headers(), method="GET")
    try:
        resp = _open_request(req, timeout=eff_timeout, opener=opener)
        try:
            raw_bytes = read_bounded(
                resp,
                MAX_RESPONSE_BYTES,
                raise_on_overflow=True,
                err_cls=RuntimeError,
                label="版本信息响应",
            )
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:
                    log_exception_throttled(
                        "version_check",
                        "resp_close",
                        exc,
                        context="关闭版本检测 HTTP 响应失败",
                        interval=60.0,
                    )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            err_msg = "发布源暂未找到可用版本（HTTP 404）。"
        elif exc.code in (403, 429):
            err_msg = f"版本检测请求受限或触发速率上限（HTTP {exc.code}），请稍后再试。"
        elif 300 <= exc.code < 400:
            err_msg = f"已安全拦截异常重定向（HTTP {exc.code}）。"
        else:
            err_msg = f"版本检测服务端返回异常（HTTP {exc.code}）。"
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error=err_msg,
            checked_at=checked_at,
            source=source,
        )
    except urllib.error.URLError:
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error="无法连接在线版本检测源，请检查网络后重试，或直接导入本地增量补丁包。",
            checked_at=checked_at,
            source=source,
        )
    except (TimeoutError, OSError):
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error="版本检测连接超时，请稍后重试或直接导入本地增量补丁包。",
            checked_at=checked_at,
            source=source,
        )
    except RuntimeError as exc:
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error=str(exc),
            checked_at=checked_at,
            source=source,
        )

    try:
        payload = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error="版本检测响应内容不是有效的 JSON。",
            checked_at=checked_at,
            source=source,
        )

    if not isinstance(payload, dict):
        return VersionCheckResult(
            ok=False,
            has_update=False,
            current_version=cur_ver,
            error="版本检测响应数据结构无效。",
            checked_at=checked_at,
            source=source,
        )

    if source == "feed":
        return _parse_feed_payload(payload, current_version=cur_ver, checked_at=checked_at)
    return _parse_github_payload(payload, repo=repo_clean, current_version=cur_ver, checked_at=checked_at)


def has_valid_update_source(settings: dict[str, Any] | None) -> bool:
    """判断配置中是否提供了合法的公开更新源（优先校验 ``update_feed_url``，否则校验 ``update_repo``）。"""
    if not isinstance(settings, dict):
        return False
    feed_url = str(settings.get("update_feed_url") or "").strip()
    if feed_url:
        return validate_update_url(feed_url)[0]
    repo = str(settings.get("update_repo") or "").strip()
    if repo:
        return validate_github_repo(repo)[0]
    return False


def should_auto_check_update(
    settings: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
    offline: bool = False,
    smoke_test: bool = False,
) -> bool:
    """判断是否应执行每周一次的静默版本检测（默认关闭、开箱零外联）。"""
    if offline or smoke_test:
        return False
    if not isinstance(settings, dict):
        return False
    if settings.get("update_check_auto", False) is not True:
        return False
    if not has_valid_update_source(settings):
        return False

    cur_now = time.time() if now_ts is None else float(now_ts)
    if not math.isfinite(cur_now):
        return False

    raw_last = settings.get("update_check_last_at", 0)
    if isinstance(raw_last, bool):
        last_at = 0.0
    else:
        try:
            last_at = float(raw_last)
            if not math.isfinite(last_at) or last_at < 0:
                last_at = 0.0
        except (TypeError, ValueError):
            last_at = 0.0

    if last_at <= 0.0:
        return True
    return (cur_now - last_at) >= AUTO_CHECK_INTERVAL_SECONDS


def is_version_ignored(settings: dict[str, Any] | None, version: str) -> bool:
    """判断远端版本号是否已被用户显式标记忽略（自动统一 ``v4.2`` 与 ``4.2.0``）。"""
    if not isinstance(settings, dict):
        return False
    ignored_raw = str(settings.get("update_ignored_version") or "").strip()
    target_raw = str(version or "").strip()
    if not ignored_raw or not target_raw:
        return False
    ignored_sv = parse_semver(ignored_raw)
    target_sv = parse_semver(target_raw)
    if ignored_sv != (0, 0, 0) and target_sv != (0, 0, 0):
        return ignored_sv == target_sv
    return ignored_raw.lower() == target_raw.lower()


def _cleanup_partial_file(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log_exception_throttled("version_check", "cleanup_patch_dl", exc, context="清理未完成补丁文件失败", interval=60.0)


def download_verified_patch(
    url: str,
    *,
    expected_sha256: str,
    dest_dir: Path | str | None = None,
    filename: str = "",
    max_bytes: int = MAX_PATCH_DOWNLOAD_BYTES,
    timeout: float = PATCH_DOWNLOAD_TIMEOUT_SECONDS,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    opener: Any = None,
) -> PatchDownloadResult:
    """流式受控下载增量补丁 ZIP 并强制核验整包 SHA-256（无合法预期哈希、超限或失配即删除并拒用）。"""
    ok_url, reason = validate_update_url(url)
    if not ok_url:
        return PatchDownloadResult(ok=False, error=f"补丁下载地址未通过安全校验：{reason}")

    expected_clean = _safe_sha256_or_empty(expected_sha256)
    if not expected_clean:
        return PatchDownloadResult(
            ok=False,
            error="安全拦截：发布源未提供合法的 64 位补丁 SHA-256 校验值，已拒绝自动下载。",
        )

    limit_bytes = max(1024, min(MAX_PATCH_DOWNLOAD_BYTES, int(max_bytes)))
    try:
        timeout_val = float(timeout)
        eff_timeout = max(2.0, min(60.0, timeout_val)) if math.isfinite(timeout_val) else PATCH_DOWNLOAD_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        eff_timeout = PATCH_DOWNLOAD_TIMEOUT_SECONDS

    if cancel_check is not None and cancel_check():
        return PatchDownloadResult(ok=False, cancelled=True, error="已取消补丁下载。")

    if dest_dir is not None:
        target_dir = Path(dest_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = Path(tempfile.mkdtemp(prefix="miku_patch_dl_"))

    raw_name = Path(str(filename or "").strip()).name
    if not raw_name or not raw_name.lower().endswith(".zip"):
        parsed_name = Path(urllib.parse.urlparse(url).path).name
        raw_name = parsed_name if parsed_name.lower().endswith(".zip") else "MikuDesktop_Patch.zip"
    safe_name = re.sub(r"[^A-Za-z0-9_.\-]", "_", raw_name)
    if not safe_name.lower().endswith(".zip"):
        safe_name = "MikuDesktop_Patch.zip"
    dst_path = target_dir / safe_name

    headers = {
        "User-Agent": f"MikuDesktop/{APP_SEMVER}",
        "Accept": "application/octet-stream",
    }
    req = urllib.request.Request(url.strip(), headers=headers, method="GET")
    hasher = hashlib.sha256()
    downloaded = 0
    total_expected = 0

    try:
        if opener is not None:
            resp = _open_request(req, timeout=eff_timeout, opener=opener)
        else:
            dl_opener = urllib.request.build_opener(_AllowedPatchRedirectHandler())
            resp = dl_opener.open(req, timeout=eff_timeout)
        try:
            resp_headers = getattr(resp, "headers", None)
            if resp_headers is not None:
                cl_raw = resp_headers.get("Content-Length") if hasattr(resp_headers, "get") else None
                total_expected = _safe_nonneg_int(cl_raw)
                if total_expected > limit_bytes:
                    return PatchDownloadResult(
                        ok=False,
                        error=f"补丁体积（{total_expected / (1024 * 1024):.1f} MB）超出安全上限（{limit_bytes // (1024 * 1024)} MB）。",
                    )

            with dst_path.open("wb") as fh:
                while True:
                    if cancel_check is not None and cancel_check():
                        fh.close()
                        _cleanup_partial_file(dst_path)
                        return PatchDownloadResult(ok=False, cancelled=True, error="已取消补丁下载。")
                    chunk = resp.read(_PATCH_CHUNK_BYTES)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > limit_bytes:
                        fh.close()
                        _cleanup_partial_file(dst_path)
                        return PatchDownloadResult(
                            ok=False,
                            error=f"补丁下载体积超出安全上限（{limit_bytes // (1024 * 1024)} MB），已中止并清理。",
                        )
                    fh.write(chunk)
                    hasher.update(chunk)
                    if callable(on_progress):
                        on_progress(downloaded, total_expected)
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:
                    log_exception_throttled("version_check", "dl_resp_close", exc, context="关闭补丁下载响应失败", interval=60.0)
    except urllib.error.HTTPError as exc:
        _cleanup_partial_file(dst_path)
        return PatchDownloadResult(ok=False, error=f"补丁下载失败（HTTP {exc.code}：{exc.reason}）。")
    except urllib.error.URLError:
        _cleanup_partial_file(dst_path)
        return PatchDownloadResult(ok=False, error="无法连接补丁下载地址，请检查网络或前往发布页手动下载。")
    except (TimeoutError, OSError) as exc:
        _cleanup_partial_file(dst_path)
        return PatchDownloadResult(ok=False, error=f"补丁下载中断：{exc}")

    if downloaded <= 0:
        _cleanup_partial_file(dst_path)
        return PatchDownloadResult(ok=False, error="下载到的补丁包为空文件，已清理。")

    actual_sha = hasher.hexdigest().lower()
    if actual_sha != expected_clean:
        _cleanup_partial_file(dst_path)
        return PatchDownloadResult(
            ok=False,
            sha256=actual_sha,
            size=downloaded,
            error="安全拦截：下载补丁整包 SHA-256 校验不匹配，已立即删除临时文件。",
        )

    return PatchDownloadResult(
        ok=True,
        path=dst_path,
        sha256=actual_sha,
        size=downloaded,
        cancelled=False,
        error="",
    )


__all__ = (
    "AUTO_CHECK_INTERVAL_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_PATCH_DOWNLOAD_BYTES",
    "MAX_RESPONSE_BYTES",
    "PATCH_DOWNLOAD_TIMEOUT_SECONDS",
    "PatchDownloadResult",
    "VersionCheckResult",
    "download_verified_patch",
    "parse_semver",
    "is_newer_version",
    "validate_github_repo",
    "validate_update_url",
    "fetch_latest_release",
    "has_valid_update_source",
    "should_auto_check_update",
    "is_version_ignored",
)

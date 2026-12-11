# -*- coding: utf-8 -*-
"""可选在线 /v1/embeddings 轻量语义召回引擎（纯标准库，严格零 PySide6 / 零 numpy）。

设计要点：
- 严格默认关闭：未显式启用、无有效凭据或非 api 后端时 0 网络请求；
- 向量 L2 归一化后以标准库 ``array('f').tobytes()`` 持久化到 SQLite ``memory_embeddings`` 表；
- 纯 Python ``sum(map(operator.mul, q_vec, v_vec))`` 计算余弦点积，500 条 512 维毫秒级完成；
- 全部网络请求经 ``miku_core.local_service_utils``（禁 3xx 重定向、回环免代理、有界读取、timeout <= 2.5s）；
- 会话级失败熔断：遇到超时或 HTTP 400/404/405/501 自动熔断 ``(base_url, model)``，后续请求零等待静默降级。
"""
from __future__ import annotations

from array import array
from contextlib import closing
import hashlib
import json
import math
import operator
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from miku_core.local_service_utils import (
    is_local_url,
    is_loopback_url,
    read_bounded,
    urlopen_local_aware,
)
from miku_core.runtime_log import log_exception_throttled

DEFAULT_EMBEDDING_TIMEOUT = 2.0
MAX_EMBEDDING_TIMEOUT = 2.5
MAX_EMBEDDING_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_EMBEDDING_INPUT_CHARS = 1500
TRIP_HTTP_CODES = frozenset({400, 404, 405, 501})

_ORIG_URLOPEN = urllib.request.urlopen
_EXPLICIT_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_FORBIDDEN_COMPACT_SCHEME_RE = re.compile(
    r"^(?:file|ftp|ftps|javascript|data|mailto|gopher|ws|wss|ssh|telnet|about):",
    re.I,
)

_CIRCUIT_LOCK = threading.Lock()
_BROKEN_ENDPOINTS: set[tuple[str, str]] = set()


def ensure_embeddings_table(conn: sqlite3.Connection) -> None:
    """幂等创建 memory_embeddings 表，兼容既有数据库。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_embeddings (
            card_id TEXT PRIMARY KEY,
            model TEXT NOT NULL DEFAULT '',
            dim INTEGER NOT NULL DEFAULT 0,
            content_hash TEXT NOT NULL DEFAULT '',
            vec BLOB NOT NULL,
            updated REAL NOT NULL DEFAULT 0
        )
        """
    )


def content_hash(text: str) -> str:
    """生成稳定的内容摘要，用于判定缓存向量是否需要增量刷新。"""
    return hashlib.sha256(str(text or "").strip().encode("utf-8")).hexdigest()[:24]


def _has_forbidden_scheme(raw_url: str) -> bool:
    url = (raw_url or "").strip()
    if not url:
        return False
    if "://" in url:
        scheme = url.split("://", 1)[0].strip().lower()
        return scheme not in ("http", "https")
    if _FORBIDDEN_COMPACT_SCHEME_RE.match(url):
        return True
    matched = _EXPLICIT_SCHEME_RE.match(url)
    if matched:
        rest = url[matched.end() :]
        if rest and not rest[0].isdigit():
            return True
    return False


def resolve_embeddings_url(base_url: str) -> str:
    """从通用 OpenAI 兼容 API 地址推导 /embeddings 端点，仅允许 http/https。"""
    url = str(base_url or "").strip().rstrip("/")
    if not url or _has_forbidden_scheme(url):
        return ""
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return ""
    lower = url.lower()
    if lower.endswith("/embeddings"):
        return url
    for suffix in ("/chat/completions", "/models"):
        if lower.endswith(suffix):
            return url[: -len(suffix)] + "/embeddings"
    path = (parsed.path or "").rstrip("/")
    if not path:
        return url + "/v1/embeddings"
    return url + "/embeddings"


def resolve_embedding_model(base_url: str, configured_model: str = "") -> str:
    """优先采用用户自定义 embedding 模型，否则按服务商地址推导合理默认值。"""
    explicit = str(configured_model or "").strip()
    if explicit:
        return explicit
    endpoint = resolve_embeddings_url(base_url)
    host = ""
    port = None
    if endpoint:
        try:
            parsed = urllib.parse.urlparse(endpoint)
            host = (parsed.hostname or "").lower()
            port = parsed.port
        except ValueError:
            host = ""
    if "siliconflow" in host:
        return "BAAI/bge-m3"
    if "dashscope" in host or "aliyuncs" in host:
        return "text-embedding-v3"
    if "bigmodel" in host or "zhipu" in host:
        return "embedding-3"
    if "volces" in host or host.startswith("ark."):
        return "doubao-embedding-text-240715"
    if port == 11434 or "ollama" in host:
        return "nomic-embed-text"
    return "text-embedding-3-small"


def _circuit_key(base_url: str, model: str) -> tuple[str, str]:
    endpoint = resolve_embeddings_url(base_url) or str(base_url or "").strip().rstrip("/")
    mdl = resolve_embedding_model(base_url, model)
    return endpoint.lower(), mdl.lower()


def is_circuit_open(base_url: str, model: str = "") -> bool:
    """查询指定 (base_url, model) 在本会话内是否已触发失败熔断。"""
    key = _circuit_key(base_url, model)
    with _CIRCUIT_LOCK:
        return key in _BROKEN_ENDPOINTS


def trip_circuit(base_url: str, model: str = "") -> None:
    """记录会话级熔断标记，后续请求零等待静默降级至离线召回。"""
    key = _circuit_key(base_url, model)
    if not key[0]:
        return
    with _CIRCUIT_LOCK:
        _BROKEN_ENDPOINTS.add(key)


def reset_circuit_breaker() -> None:
    """清空会话级熔断状态（主要用于测试或用户重新配置后复位）。"""
    with _CIRCUIT_LOCK:
        _BROKEN_ENDPOINTS.clear()


def normalize_vector(values) -> array | None:
    """校验浮点序列并进行 L2 归一化，返回紧凑的 array('f')；非法或零向量返回 None。"""
    if values is None:
        return None
    try:
        if isinstance(values, array) and values.typecode == "f":
            raw = values
        else:
            raw = array("f", (float(x) for x in values))
    except (TypeError, ValueError, OverflowError):
        return None
    if not raw:
        return None
    for val in raw:
        if not math.isfinite(val):
            return None
    norm_sq = sum(map(operator.mul, raw, raw))
    if not math.isfinite(norm_sq) or norm_sq <= 1e-12:
        return None
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return array("f", (val * inv_norm for val in raw))


def vector_to_blob(values) -> tuple[bytes, int] | None:
    """将浮点向量 L2 归一化并序列化为 SQLite BLOB 字节串与维度。"""
    vec = normalize_vector(values)
    if vec is None:
        return None
    return vec.tobytes(), len(vec)


def blob_to_vector(blob, dim: int = 0) -> array | None:
    """从 SQLite BLOB 零拷贝思路反序列化 float32 向量，维度不符返回 None。"""
    if not isinstance(blob, (bytes, bytearray, memoryview)) or not blob:
        return None
    if len(blob) % 4 != 0:
        return None
    arr = array("f")
    try:
        arr.frombytes(blob)
    except (ValueError, TypeError):
        return None
    if not arr:
        return None
    if dim > 0 and len(arr) != int(dim):
        return None
    return arr


def dot_product(vec_a, vec_b) -> float:
    """纯 Python C 内建循环向量点积（对 L2 归一化向量即余弦相似度）。"""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    return float(sum(map(operator.mul, vec_a, vec_b)))


def score_blob_vectors(
    query_vec,
    blob_rows,
    *,
    min_score: float = 0.0,
    top_k: int | None = None,
) -> list[tuple[str, float]]:
    """对一组 ``(card_id, dim, blob)`` 执行纯 Python 向量检索，返回降序 ``[(card_id, score), ...]``。"""
    q_arr = query_vec if isinstance(query_vec, array) and query_vec.typecode == "f" else normalize_vector(query_vec)
    if q_arr is None:
        return []
    q_dim = len(q_arr)
    q_bytes_len = q_dim * 4
    threshold = float(min_score)
    scored: list[tuple[str, float]] = []
    mul = operator.mul
    for card_id, dim, blob in blob_rows:
        if not blob or (dim and int(dim) != q_dim) or len(blob) != q_bytes_len:
            continue
        vec = array("f")
        try:
            vec.frombytes(blob)
        except (ValueError, TypeError):
            continue
        sim = float(sum(map(mul, q_arr, vec)))
        if math.isfinite(sim) and sim >= threshold:
            scored.append((str(card_id), sim))
    scored.sort(key=lambda item: item[1], reverse=True)
    if top_k is not None and top_k >= 0:
        return scored[: int(top_k)]
    return scored


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return True
        if "timed out" in str(reason or "").lower():
            return True
    return "timed out" in str(exc).lower()


def _validate_request_security(endpoint: str, api_key: str) -> bool:
    """校验安全红线：禁止 DPAPI 未解密密文，禁止非回环明文 HTTP 携带 API Key，非本地必须有 Key。"""
    if not endpoint:
        return False
    key = str(api_key or "").strip()
    if key.startswith("dpapi:"):
        return False
    try:
        scheme = urllib.parse.urlparse(endpoint).scheme.lower()
    except ValueError:
        return False
    if scheme not in ("http", "https"):
        return False
    loopback = is_loopback_url(endpoint)
    local = is_local_url(endpoint)
    if scheme == "http" and not loopback and key:
        return False
    if not key and not local:
        return False
    return True


def fetch_embeddings(
    texts: list[str] | tuple[str, ...],
    *,
    base_url: str,
    api_key: str = "",
    model: str = "",
    timeout: float = DEFAULT_EMBEDDING_TIMEOUT,
) -> list[array] | None:
    """调用 OpenAI 兼容 /v1/embeddings 接口并归一化向量；任何异常静默返回 None，遇熔断码自动熔断。"""
    cleaned = [str(t or "").strip()[:MAX_EMBEDDING_INPUT_CHARS] for t in (texts or ())]
    if not cleaned or any(not item for item in cleaned):
        return None
    endpoint = resolve_embeddings_url(base_url)
    if not _validate_request_security(endpoint, api_key):
        return None
    resolved_model = resolve_embedding_model(base_url, model)
    if not resolved_model or is_circuit_open(endpoint, resolved_model):
        return None

    eff_timeout = min(MAX_EMBEDDING_TIMEOUT, max(0.2, float(timeout or DEFAULT_EMBEDDING_TIMEOUT)))
    payload = {
        "model": resolved_model,
        "input": cleaned if len(cleaned) > 1 else cleaned[0],
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "MikuDesktop/3.3",
    }
    key = str(api_key or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"

    try:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        resp = urlopen_local_aware(
            req,
            timeout=eff_timeout,
            urllib_mod=urllib.request,
            orig_urlopen=_ORIG_URLOPEN,
            allow_dot_local=True,
        )
        try:
            raw = read_bounded(
                resp,
                MAX_EMBEDDING_RESPONSE_BYTES,
                raise_on_overflow=True,
                label="向量响应",
            )
        finally:
            try:
                resp.close()
            except Exception as exc:
                log_exception_throttled(
                    "memory_embeddings",
                    "resp_close",
                    exc,
                    context="关闭向量检索 HTTP 响应失败",
                    interval=60.0,
                )
    except urllib.error.HTTPError as exc:
        if getattr(exc, "code", None) in TRIP_HTTP_CODES:
            trip_circuit(endpoint, resolved_model)
        try:
            exc.close()
        except Exception as close_exc:
            log_exception_throttled(
                "memory_embeddings",
                "http_err_close",
                close_exc,
                context="关闭向量检索 HTTPError 响应失败",
                interval=60.0,
            )
        return None
    except Exception as exc:
        if _is_timeout_error(exc):
            trip_circuit(endpoint, resolved_model)
        return None

    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return None
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(cleaned):
        return None

    ordered: list[array | None] = [None] * len(cleaned)
    for pos, item in enumerate(items):
        if not isinstance(item, dict):
            return None
        idx = item.get("index", pos)
        if not isinstance(idx, int) or not (0 <= idx < len(cleaned)):
            idx = pos
        vec = normalize_vector(item.get("embedding"))
        if vec is None:
            return None
        ordered[idx] = vec
    if any(v is None for v in ordered):
        return None
    return [v for v in ordered if v is not None]


def is_embedding_config_active(config: dict | None) -> bool:
    """严格判定是否允许发起在线 embedding 请求（默认关闭、仅 api 后端且具备合法配置）。"""
    if not isinstance(config, dict):
        return False
    if not bool(config.get("enabled", False)):
        return False
    backend = str(config.get("backend") or "api").strip().lower()
    if backend != "api":
        return False
    base_url = str(config.get("base_url") or "").strip()
    api_key = str(config.get("api_key") or "").strip()
    endpoint = resolve_embeddings_url(base_url)
    if not _validate_request_security(endpoint, api_key):
        return False
    model = resolve_embedding_model(base_url, str(config.get("model") or ""))
    if not model or is_circuit_open(endpoint, model):
        return False
    return True


def search_semantic_memories(
    conn: sqlite3.Connection,
    space: str,
    owner: str,
    query: str,
    config: dict | None,
    *,
    limit: int = 8,
    max_backfill: int = 12,
    min_score: float = 0.25,
) -> dict[str, float]:
    """按需增量补齐缓存并执行轻量向量召回；关闭、无凭据、熔断或异常时零干扰返回空字典。"""
    clean_q = str(query or "").strip()
    if not clean_q or not is_embedding_config_active(config):
        return {}
    assert isinstance(config, dict)
    base_url = str(config.get("base_url") or "").strip()
    api_key = str(config.get("api_key") or "").strip()
    configured_model = str(config.get("model") or "").strip()
    timeout = float(config.get("timeout") or DEFAULT_EMBEDDING_TIMEOUT)
    resolved_model = resolve_embedding_model(base_url, configured_model)

    # 阶段 1：纯只读 SELECT 快照拉取待补全卡片与已有向量缓存，
    # 严禁在同步 HTTP 请求前执行 DDL 或开启 SQLite 写事务，避免阻塞并发写连接。
    caller_in_tx = bool(conn.in_transaction)
    has_emb_table = False
    try:
        with closing(
            conn.execute(
                "SELECT id, title, content FROM memory_cards "
                "WHERE space=? AND owner=? AND status='active' "
                "ORDER BY pinned DESC, updated DESC, id ASC LIMIT 600",
                (space, str(owner)),
            )
        ) as cur:
            card_rows = cur.fetchall()
        if not card_rows:
            return {}

        with closing(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_embeddings' LIMIT 1"
            )
        ) as cur:
            has_emb_table = cur.fetchone() is not None

        card_ids = [str(r[0]) for r in card_rows if r[0]]
        cached: dict[str, tuple[int, str, bytes]] = {}
        if has_emb_table and card_ids:
            placeholders = ",".join("?" for _ in card_ids)
            with closing(
                conn.execute(
                    f"SELECT card_id, dim, content_hash, vec FROM memory_embeddings "
                    f"WHERE model=? AND card_id IN ({placeholders})",
                    [resolved_model, *card_ids],
                )
            ) as cur:
                for row in cur.fetchall():
                    if row[0] and row[3]:
                        cached[str(row[0])] = (int(row[1] or 0), str(row[2] or ""), bytes(row[3]))
    except sqlite3.Error:
        return {}
    finally:
        # 若调用前无事务但方言设置（如 PEP 249 autocommit=False）因 SELECT 开启了读快照，
        # 在进入同步 HTTP 前立即释放快照，确保网络等待期间零锁持有。
        if not caller_in_tx and conn.in_transaction:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass

    missing: list[tuple[str, str, str]] = []
    valid_blobs: list[tuple[str, int, bytes]] = []
    for r in card_rows:
        cid = str(r[0] or "")
        if not cid:
            continue
        text = f"{str(r[1] or '').strip()} {str(r[2] or '').strip()}".strip()
        if not text:
            continue
        digest = content_hash(text)
        hit = cached.get(cid)
        if hit is not None and hit[1] == digest and hit[2]:
            valid_blobs.append((cid, hit[0], hit[2]))
        elif len(missing) < max(0, int(max_backfill)):
            missing.append((cid, digest, text))

    # 阶段 2：在无任何 SQLite 写锁的状态下执行单次批量 HTTP 请求
    batch_inputs = [clean_q, *(item[2] for item in missing)]
    vectors = fetch_embeddings(
        batch_inputs,
        base_url=base_url,
        api_key=api_key,
        model=resolved_model,
        timeout=timeout,
    )
    if not vectors or len(vectors) != len(batch_inputs):
        return {}

    query_vec = vectors[0]
    now_ts = time.time()
    new_rows: list[tuple[str, str, int, str, bytes, float]] = []
    for (cid, digest, _text), vec in zip(missing, vectors[1:], strict=True):
        blob = vec.tobytes()
        dim = len(vec)
        valid_blobs.append((cid, dim, blob))
        new_rows.append((cid, resolved_model, dim, digest, blob, now_ts))

    # 阶段 3：使用极短独立事务批量回写缓存并立即提交释放写锁
    if new_rows:
        insert_sql = (
            "INSERT OR REPLACE INTO memory_embeddings"
            "(card_id, model, dim, content_hash, vec, updated) "
            "VALUES (?, ?, ?, ?, ?, ?)"
        )
        try:
            if conn.in_transaction:
                if not has_emb_table:
                    ensure_embeddings_table(conn)
                conn.executemany(insert_sql, new_rows)
            elif conn.isolation_level is None:
                if not has_emb_table:
                    ensure_embeddings_table(conn)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.executemany(insert_sql, new_rows)
                    conn.execute("COMMIT")
                except sqlite3.Error:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
            else:
                if not has_emb_table:
                    ensure_embeddings_table(conn)
                with conn:
                    conn.executemany(insert_sql, new_rows)
        except sqlite3.Error:
            pass

    ranked = score_blob_vectors(query_vec, valid_blobs, min_score=min_score, top_k=max(1, int(limit)))
    return {cid: round(sim, 4) for cid, sim in ranked}

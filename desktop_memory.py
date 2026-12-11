"""Source-grounded, local desktop memories with built-in SQLite+FTS5 engine and optional Miku_bot MemoryIndex."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from functools import lru_cache
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import threading
import uuid

from chat_history import message_local_time
from local_memory_index import (
    ARCHIVED_SCORE_MULTIPLIER,
    LocalMemoryIndex,
    _coerce_base_date,
    extract_due_day,
)
from miku_core.memory_embeddings import (
    ensure_embeddings_table,
    is_embedding_config_active,
    search_semantic_memories,
)
from miku_core.memory_extractor import (
    LABELS,
    _BLOCKQUOTE_LINE_RE,
    _FENCED_CODE_RE,
    _FOLLOWUP_PREFIX_RE,
    _NEWS,
    _PAST_DONE_RE,
    _PLAN,
    _POLLUTION_RE,
    _PREF,
    _QUESTION,
    _REMEMBER,
    _REPORTED_RE,
    _SHORT_DAY_STATUS_RE,
    _SHORT_WEEK_STATUS_RE,
    _TRACEBACK_BLOCK_RE,
    _UPCOMING_EVENT_RE,
    _build_followup_prompt,
    _extract_due_day,
    _is_polluted,
    _sanitize_text,
    extract_followup_topic,
    extract_notes,
    extract_structured_clues,
    infer_memory_expiry,
    merge_structured_clues,
    plan_turn_memory_writes,
    query_monthly_companion_imprint,
    query_recent_memory_topics,
)
from miku_core.memory_journal import (
    JOURNAL_TABLES as _JOURNAL_TABLES,
    MEMORY_ERRORS,
    OWNER,
    SPACE,
    add_todo_row,
    coerce_day_str,
    coerce_meta_dict,
    configure_sqlite as _configure_sqlite,
    ensure_journal_schema,
    extract_flower_from_card,
    journal_tables_present,
    load_codex_records_rows,
    norm_db_path as _norm_db_path,
    normalize_letter_row,
    query_codex_backfill_sources,
    query_day_todos_summary,
    query_period_summary,
    query_top_song_for_day,
    read_daily_lot_flowers,
    record_activity_rows,
    record_codex_unlock_row,
    record_focus_row,
    save_letter_row,
)

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set[tuple[str, str]] = set()


def _is_remote_or_device_path(raw: str) -> bool:
    """拦截 UNC 网络共享（\\\\server\\share、//server/share）及 Windows 设备/扩展前缀（\\\\?\\、\\\\.\\）。"""
    text = str(raw or "").strip()
    return bool(text) and text.startswith(("\\\\", "//", "\\/", "/\\"))


@lru_cache(maxsize=8)
def _index_class(bot_root):
    raw = str(bot_root).strip() if bot_root is not None else ""
    if not raw or _is_remote_or_device_path(raw):
        return LocalMemoryIndex
    try:
        root_path = Path(raw).resolve()
        if _is_remote_or_device_path(str(root_path)):
            return LocalMemoryIndex
        path = (root_path / "miku_bot" / "core" / "memory.py").resolve()
        if _is_remote_or_device_path(str(path)) or not path.is_file():
            return LocalMemoryIndex
        spec = importlib.util.spec_from_file_location("_desktop_bot_memory", path)
        if spec is None or spec.loader is None:
            return LocalMemoryIndex
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls = getattr(module, "MemoryIndex", None)
        return cls if cls is not None else LocalMemoryIndex
    except Exception:
        return LocalMemoryIndex


class DesktopMemory:
    def __init__(self, root, bot_root=""):
        self.root = Path(root)
        raw = str(bot_root).strip() if bot_root is not None else ""
        if raw and not _is_remote_or_device_path(raw):
            resolved = str(Path(raw).resolve())
            self.bot_root = "" if _is_remote_or_device_path(resolved) else resolved
        else:
            self.bot_root = ""
        self.path = self.root / "desktop_memory.sqlite3"

    @staticmethod
    def _journal_tables_present(db: sqlite3.Connection) -> bool:
        return journal_tables_present(db)

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        """幂等创建或升级全部手账、按日听歌、图鉴、记忆代谢与向量缓存表，严格向后兼容既有历史数据库。"""
        ensure_journal_schema(db)

    def ensure(self) -> None:
        """幂等初始化并增量迁移全部手账、按日听歌、图鉴、时间代谢与轻量向量表。"""
        with self.open() as (db, _):
            self._ensure_schema(db)

    @contextmanager
    def open(self):
        cls = _index_class(self.bot_root)
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            _configure_sqlite(db)
            try:
                index = cls(db, SPACE)
            except (ImportError, AttributeError, TypeError):
                index = LocalMemoryIndex(db, SPACE)
            schema_key = (_norm_db_path(self.path), type(index).__name__)
            with _SCHEMA_LOCK:
                ready = schema_key in _SCHEMA_READY
            if not ready or not self._journal_tables_present(db):
                with _SCHEMA_LOCK:
                    if schema_key not in _SCHEMA_READY or not self._journal_tables_present(db):
                        self._ensure_schema(db)
                        _SCHEMA_READY.add(schema_key)
            with db:
                yield db, index

    @staticmethod
    def _should_anchor_promise(kind: str, content: str) -> bool:
        if kind == "promise":
            return True
        if kind in ("news", "note") and not _PAST_DONE_RE.search(content) and _UPCOMING_EVENT_RE.search(content):
            return True
        return False

    @staticmethod
    def _sync_card_tags(index, card_id: str, content: str, kind: str = "", extra=None) -> None:
        setter = getattr(index, "set_card_tags", None)
        if not callable(setter) or not card_id:
            return
        merged = merge_structured_clues(extract_structured_clues(content, kind=kind), extra)
        setter(card_id, merged["tags"], entity=merged["entity"], clues=merged["clues"])

    @classmethod
    def _write_user(cls, index, text, stamp=None, origin="桌面聊天", *, db=None, anchor_promises=True, llm_memories=None):
        conn = db if db is not None else getattr(index, "conn", None)
        created_items: list[tuple[str, str]] = []
        planned = plan_turn_memory_writes(list(extract_notes(text)), text, llm_memories=llm_memories)
        for kind, part, extra in planned:
            digest = hashlib.sha256(part.rstrip("。！!").strip().encode()).hexdigest()
            source_key = "user/" + digest
            existed = None
            if conn is not None:
                try:
                    existed = conn.execute(
                        "SELECT id FROM memory_cards WHERE space=? AND owner=? AND source=? LIMIT 1",
                        (SPACE, OWNER, source_key),
                    ).fetchone()
                except sqlite3.Error:
                    existed = None
            created_ts = stamp.timestamp() if isinstance(stamp, datetime) else (
                datetime(stamp.year, stamp.month, stamp.day).timestamp() if isinstance(stamp, date) else 0
            )
            card_id = index.put(
                OWNER, kind=kind, title=LABELS.get(kind, "手记"), content=part,
                source=source_key, evidence=origin, created=created_ts,
            )
            if not card_id:
                continue
            saved = index.get(OWNER, card_id)
            if not saved or saved.get("status") != "active":
                continue
            cls._sync_card_tags(index, card_id, part, kind=kind, extra=extra)
            if existed is None:
                created_items.append((card_id, part))
            if conn is not None:
                expires_day, followup_day = infer_memory_expiry(kind, part, stamp, pinned=bool(saved.get("pinned")))
                if expires_day or followup_day:
                    try:
                        conn.execute(
                            "INSERT OR IGNORE INTO journal_memory_meta"
                            "(card_id, expires_day, archived, archived_at, followup_day, followup_asked) "
                            "VALUES (?, ?, 0, '', ?, 0)",
                            (card_id, expires_day, followup_day),
                        )
                    except sqlite3.Error:
                        pass
            if anchor_promises and conn is not None and cls._should_anchor_promise(kind, part):
                due_day = _extract_due_day(part, stamp)
                if due_day:
                    try:
                        conn.execute(
                            "INSERT OR REPLACE INTO journal_promises(card_id, due_day, content) VALUES (?, ?, ?)",
                            (card_id, due_day, part),
                        )
                    except sqlite3.Error:
                        pass
        return created_items

    def _batch(self, seq, limit=160):
        archive = self.root / "conversation_archive.sqlite3"
        if archive.exists():
            with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as src:
                _configure_sqlite(src, readonly=True)
                return [
                    (i, json.loads(raw))
                    for i, raw in src.execute(
                        "SELECT seq,record FROM messages WHERE seq>? ORDER BY seq LIMIT ?", (seq, limit)
                    )
                ]
        legacy = self.root / "conversation.json"
        if not legacy.exists():
            return []
        rows = json.loads(legacy.read_text("utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError("旧聊天归档格式无效。")
        rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get("text"), str)]
        return list(enumerate(rows[seq : seq + limit], seq + 1))

    def sync(self):
        """Monotonic cursor, cards and historical attendance commit in one small batch."""
        with self.open() as (db, index):
            while True:
                db.execute("BEGIN IMMEDIATE")
                last = db.execute("SELECT seq FROM journal_progress WHERE id=1").fetchone()
                rows = self._batch(last[0] if last else 0)
                if not rows:
                    if not db.execute("SELECT 1 FROM journal_progress WHERE id=2").fetchone():
                        path = self.root / "desktop_history.json"
                        if path.is_file() and path.stat().st_size <= 256000:
                            history = json.loads(path.read_text("utf-8-sig"))
                            for row in history.get("messages", []) if isinstance(history, dict) else ():
                                if isinstance(row, dict) and row.get("role") == "user":
                                    self._write_user(
                                        index, row.get("content"), origin="早期桌面聊天", db=db, anchor_promises=False
                                    )
                        db.execute("INSERT OR IGNORE INTO journal_progress VALUES (2,0)")
                    return
                for seq, row in rows:
                    stamp = message_local_time(row.get("time"))
                    if stamp:
                        db.execute("INSERT OR IGNORE INTO journal_days VALUES (?)", (stamp.date().isoformat(),))
                    if row.get("role") == "user" and row.get("source", "chat") == "chat":
                        self._write_user(
                            index,
                            row.get("text"),
                            stamp,
                            f"桌面聊天 · 第 {seq} 条",
                            db=db,
                            anchor_promises=bool(stamp),
                        )
                db.execute("INSERT OR REPLACE INTO journal_progress VALUES (1,?)", (rows[-1][0],))
                db.commit()

    def remember(self, text, stamp=None, *, llm_memories=None):
        with self.open() as (db, index):
            self._write_user(index, text, stamp, db=db, anchor_promises=True, llm_memories=llm_memories)

    def capture_turn(self, text, stamp=None, *, origin="桌面聊天", llm_memories=None) -> list[tuple[str, str]]:
        """双引擎落盘单轮用户记忆（离线正则+概念簇标签 + 可选在线 <miku_memory> 合并），返回新增 [(card_id, content)]。"""
        if not isinstance(text, str) or not text.strip():
            return []
        if not llm_memories and not any(True for _ in extract_notes(text)):
            return []
        when = stamp if stamp is not None else datetime.now()
        try:
            with self.open() as (db, index):
                return self._write_user(
                    index, text, when, origin=origin, db=db, anchor_promises=True, llm_memories=llm_memories
                )
        except MEMORY_ERRORS:
            return []

    def remember_user_with_ids(self, text, stamp=None, origin="桌面聊天", *, llm_memories=None) -> list[tuple[str, str]]:
        """提取并写入用户新记忆，仅返回本次新写入的 [(card_id, content), ...] 供轻提示与一键撤回。"""
        return self.capture_turn(text, stamp=stamp, origin=origin, llm_memories=llm_memories)

    def delete(self, card_id) -> bool:
        """按卡片 ID 一键删除（撤回）记忆并同步清理到期约定、代谢元数据与向量缓存。"""
        cid = str(card_id or "").strip()
        if not cid or not self.path.exists():
            return False
        try:
            with self.open() as (db, index):
                db.execute("BEGIN IMMEDIATE")
                current = index.get(OWNER, cid)
                if not current or current.get("status") == "deleted":
                    db.execute("DELETE FROM journal_promises WHERE card_id=?", (cid,))
                    db.execute("DELETE FROM journal_memory_meta WHERE card_id=?", (cid,))
                    db.execute("DELETE FROM memory_embeddings WHERE card_id=?", (cid,))
                    return False
                index.delete(OWNER, cid)
                db.execute("DELETE FROM journal_promises WHERE card_id=?", (cid,))
                db.execute("DELETE FROM journal_memory_meta WHERE card_id=?", (cid,))
                db.execute("DELETE FROM memory_embeddings WHERE card_id=?", (cid,))
                return True
        except MEMORY_ERRORS:
            return False

    def metabolize(self, now=None) -> int:
        """执行记忆时间代谢：将已过期且非置顶且已过追问窗口（或无追问）的记忆自动归档。"""
        if not self.path.exists():
            return 0
        today = _coerce_base_date(now)
        today_iso = today.isoformat()
        stale_followup_cutoff = (today - timedelta(days=3)).isoformat()
        now_dt = now if isinstance(now, datetime) else datetime(today.year, today.month, today.day)
        now_iso = now_dt.isoformat(timespec="seconds") if now is not None else datetime.now().isoformat(timespec="seconds")
        try:
            with self.open() as (db, _):
                cur = db.execute(
                    "UPDATE journal_memory_meta "
                    "SET archived = 1, archived_at = CASE WHEN archived_at = '' THEN ? ELSE archived_at END "
                    "WHERE archived = 0 "
                    "AND card_id IN ("
                    "    SELECT id FROM memory_cards "
                    "    WHERE space=? AND owner=? AND status='active' AND pinned=0"
                    ") "
                    "AND ("
                    "    (expires_day != '' AND expires_day < ? AND (followup_day = '' OR followup_asked = 1)) "
                    "    OR (followup_day != '' AND followup_day < ?)"
                    ")",
                    (now_iso, SPACE, OWNER, today_iso, stale_followup_cutoff),
                )
                return int(cur.rowcount or 0)
        except MEMORY_ERRORS:
            return 0

    def pending_followup(self, now=None) -> dict | None:
        """在 [followup_day, followup_day + 3] 四天宽容窗口内查找最多 1 条待温柔追问事件；超期静默归档不翻旧账。"""
        if not self.path.exists():
            return None
        today = _coerce_base_date(now)
        today_iso = today.isoformat()
        stale_followup_cutoff = (today - timedelta(days=3)).isoformat()
        now_dt = now if isinstance(now, datetime) else datetime(today.year, today.month, today.day)
        now_iso = now_dt.isoformat(timespec="seconds") if now is not None else datetime.now().isoformat(timespec="seconds")
        try:
            with self.open() as (db, _):
                db.execute(
                    "UPDATE journal_memory_meta "
                    "SET archived = 1, archived_at = CASE WHEN archived_at = '' THEN ? ELSE archived_at END "
                    "WHERE archived = 0 AND followup_asked = 0 "
                    "AND followup_day != '' AND followup_day < ? "
                    "AND card_id IN ("
                    "    SELECT id FROM memory_cards "
                    "    WHERE space=? AND owner=? AND status='active' AND pinned=0"
                    ")",
                    (now_iso, stale_followup_cutoff, SPACE, OWNER),
                )
                row = db.execute(
                    "SELECT m.id, m.content, meta.expires_day, meta.followup_day "
                    "FROM journal_memory_meta meta "
                    "JOIN memory_cards m ON m.id = meta.card_id "
                    "WHERE m.space=? AND m.owner=? AND m.status='active' AND m.pinned=0 "
                    "AND meta.archived=0 AND meta.followup_asked=0 "
                    "AND meta.followup_day BETWEEN ? AND ? "
                    "ORDER BY meta.followup_day DESC, m.created DESC, m.id ASC LIMIT 1",
                    (SPACE, OWNER, stale_followup_cutoff, today_iso),
                ).fetchone()
                if row is None:
                    return None
                card_id = str(row[0] or "")
                content = str(row[1] or "").strip()
                due_day = str(row[2] or "").strip() or (today - timedelta(days=1)).isoformat()
                followup_day = str(row[3] or "").strip()
                try:
                    days_since = max(1, (today - date.fromisoformat(due_day[:10])).days)
                except ValueError:
                    days_since = 1
                topic = extract_followup_topic(content)
                return {
                    "card_id": card_id,
                    "content": content,
                    "topic": topic,
                    "due_day": due_day,
                    "followup_day": followup_day,
                    "days_since": days_since,
                    "prompt": _build_followup_prompt(
                        content, days_since=days_since, variant_seed=f"{card_id}:{today_iso}"
                    ),
                }
        except MEMORY_ERRORS:
            return None

    def mark_followup_asked(self, card_id: str, now=None) -> bool:
        """标记指定记忆已完成次日温柔追问，并自动置入往期回望（archived=1）。"""
        cid = str(card_id or "").strip()
        if not cid or not self.path.exists():
            return False
        today = _coerce_base_date(now)
        now_dt = now if isinstance(now, datetime) else datetime(today.year, today.month, today.day)
        now_iso = now_dt.isoformat(timespec="seconds") if now is not None else datetime.now().isoformat(timespec="seconds")
        try:
            with self.open() as (db, _):
                exists = db.execute(
                    "SELECT 1 FROM memory_cards WHERE id=? AND space=? AND owner=? AND status='active' LIMIT 1",
                    (cid, SPACE, OWNER),
                ).fetchone()
                if exists is None:
                    return False
                db.execute(
                    "INSERT INTO journal_memory_meta"
                    "(card_id, expires_day, archived, archived_at, followup_day, followup_asked) "
                    "VALUES (?, '', 1, ?, '', 1) "
                    "ON CONFLICT(card_id) DO UPDATE SET "
                    "followup_asked = 1, archived = 1, "
                    "archived_at = CASE WHEN archived_at = '' THEN excluded.archived_at ELSE archived_at END",
                    (cid, now_iso),
                )
                return True
        except MEMORY_ERRORS:
            return False

    def restore_memory(self, card_id: str) -> bool:
        """从「往期回望」一键恢复为活跃记忆，并清空自动过期与追问标记。"""
        cid = str(card_id or "").strip()
        if not cid or not self.path.exists():
            return False
        try:
            with self.open() as (db, _):
                exists = db.execute(
                    "SELECT 1 FROM memory_cards WHERE id=? AND space=? AND owner=? AND status='active' LIMIT 1",
                    (cid, SPACE, OWNER),
                ).fetchone()
                if exists is None:
                    return False
                db.execute(
                    "INSERT INTO journal_memory_meta"
                    "(card_id, expires_day, archived, archived_at, followup_day, followup_asked) "
                    "VALUES (?, '', 0, '', '', 0) "
                    "ON CONFLICT(card_id) DO UPDATE SET "
                    "expires_day = '', archived = 0, archived_at = '', followup_day = '', followup_asked = 0",
                    (cid,),
                )
                return True
        except MEMORY_ERRORS:
            return False

    def due_promises(self, today=None, *, window_days=0) -> list[dict]:
        """返回当日（及未来 window_days 天内）到期且未归档、未过期的活跃约定列表。"""
        if not self.path.exists():
            return []
        try:
            if today is None:
                ref_day = datetime.now().date()
            elif isinstance(today, datetime):
                ref_day = today.date()
            elif isinstance(today, date):
                ref_day = today
            elif isinstance(today, str) and today.strip():
                ref_day = date.fromisoformat(today.strip()[:10])
            else:
                ref_day = datetime.now().date()
            win = max(0, int(window_days))
            start_day = ref_day.isoformat()
            end_day = (ref_day + timedelta(days=win)).isoformat()
            with self.open() as (db, _):
                rows = db.execute(
                    "SELECT p.card_id, p.content, p.due_day "
                    "FROM journal_promises p "
                    "JOIN memory_cards m ON m.id = p.card_id "
                    "LEFT JOIN journal_memory_meta meta ON meta.card_id = p.card_id "
                    "WHERE m.space=? AND m.owner=? AND m.status='active' "
                    "AND COALESCE(meta.archived, 0) = 0 "
                    "AND (COALESCE(meta.expires_day, '') = '' OR meta.expires_day >= ?) "
                    "AND p.due_day BETWEEN ? AND ? "
                    "ORDER BY p.due_day ASC, p.card_id ASC",
                    (SPACE, OWNER, start_day, start_day, end_day),
                ).fetchall()
            return [{"id": str(r[0]), "content": str(r[1]), "due_day": str(r[2])} for r in rows]
        except (*MEMORY_ERRORS, TypeError, OverflowError):
            return []

    def companion_days_count(self) -> int:
        """返回 journal_days 累计陪伴天数，无库或异常时安全返回 0。"""
        if not self.path.exists():
            return 0
        try:
            with self.open() as (db, _):
                row = db.execute("SELECT COUNT(*) FROM journal_days").fetchone()
                return int(row[0] or 0) if row else 0
        except MEMORY_ERRORS:
            return 0

    def top_song_title(self) -> str:
        """返回 journal_songs 中累计听歌最久的曲名，无记录或异常时返回空串。"""
        if not self.path.exists():
            return ""
        try:
            with self.open() as (db, _):
                row = db.execute(
                    "SELECT title FROM journal_songs WHERE seconds > 0 ORDER BY seconds DESC, title ASC LIMIT 1"
                ).fetchone()
                return str(row[0]) if row and row[0] else ""
        except MEMORY_ERRORS:
            return ""

    def top_song_for_day(self, day) -> tuple[str, float] | None:
        """按指定自然日查询当日听歌最久单曲 ``(title, seconds)``，绝不混入历史总累计第一曲。"""
        if not self.path.exists():
            return None
        try:
            day_iso = coerce_day_str(day)
            with self.open() as (db, _):
                return query_top_song_for_day(db, day_iso)
        except MEMORY_ERRORS:
            return None

    def recent_memory_topics(self, limit: int = 8) -> list[str]:
        """返回去重高频主题短标签列表（不含隐私原文）。"""
        if not self.path.exists():
            return []
        try:
            with self.open() as (db, _):
                return query_recent_memory_topics(db, SPACE, OWNER, limit=limit)
        except MEMORY_ERRORS:
            return []

    def monthly_companion_imprint(self, year: int, month: int) -> dict:
        """统计指定自然月的温和月度印记（相伴天数、专注总时长、最常伴读时段、当月最常听曲目，零 KPI 焦虑）。"""
        yr, mo = int(year), max(1, min(12, int(month)))
        empty = {
            "month_key": f"{yr:04d}-{mo:02d}", "year": yr, "month": mo,
            "companion_days": 0, "focus_sessions": 0, "focus_minutes": 0,
            "favorite_focus_period": "", "top_song": "",
        }
        if not self.path.exists():
            return empty
        try:
            with self.open() as (db, _):
                return query_monthly_companion_imprint(db, yr, mo)
        except MEMORY_ERRORS:
            return empty

    def add_todo(self, text: str, day=None) -> dict:
        """向今日（或指定自然日）的 `journal_todos` 新增专注小目标。"""
        day_iso = coerce_day_str(day if day is not None else datetime.now().date())
        with self.open() as (db, _):
            return add_todo_row(db, day_iso, text)

    def day_todos_summary(self, day=None) -> tuple[int, int, list[str]]:
        """返回指定自然日待办统计 ``(已完成数, 总数, 已完成标题列表)``。"""
        if not self.path.exists():
            return 0, 0, []
        try:
            day_iso = coerce_day_str(day if day is not None else datetime.now().date())
            with self.open() as (db, _):
                return query_day_todos_summary(db, day_iso)
        except MEMORY_ERRORS:
            return 0, 0, []

    @staticmethod
    def _query_hints(query):
        return [
            name
            for name, words in (
                ("喜好", ("最爱", "爱吃", "爱喝", "爱听", "喜欢", "偏好", "偏爱")),
                ("约定", ("说好", "约好", "约了", "约过", "计划", "约定")),
                ("近况", ("我最近", "我的近况")),
            )
            if any(w in query for w in words)
        ]

    @staticmethod
    def _load_archived_flags(db: sqlite3.Connection, card_ids) -> dict[str, int]:
        ids = [str(cid) for cid in card_ids if cid]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        try:
            rows = db.execute(
                f"SELECT card_id, archived FROM journal_memory_meta WHERE card_id IN ({placeholders})",
                ids,
            ).fetchall()
        except sqlite3.Error:
            return {}
        return {str(r[0]): int(bool(r[1])) for r in rows if r[0]}

    def _merge_semantic_hits(
        self,
        db: sqlite3.Connection,
        hits: list[dict],
        query: str,
        embedding_config: dict | None,
        *,
        limit: int,
    ) -> list[dict]:
        """可选融合 /v1/embeddings 轻量向量召回结果，并对已归档记忆统一执行 0.25x 强降权。"""
        clean_q = str(query or "").strip()
        sem_scores: dict[str, float] = {}
        if clean_q and is_embedding_config_active(embedding_config):
            sem_scores = search_semantic_memories(
                db,
                SPACE,
                OWNER,
                clean_q,
                embedding_config,
                limit=max(6, int(limit) + 2),
                min_score=0.25,
            )

        by_id: dict[str, dict] = {}
        for row in hits:
            cid = str(row.get("id") or "")
            if cid and cid not in by_id:
                by_id[cid] = dict(row)

        extra_ids = [cid for cid, sim in sem_scores.items() if cid not in by_id and sim >= 0.35]
        if extra_ids:
            placeholders = ",".join("?" for _ in extra_ids)
            try:
                for row in db.execute(
                    f"SELECT * FROM memory_cards WHERE space=? AND owner=? AND status='active' "
                    f"AND id IN ({placeholders})",
                    [SPACE, OWNER, *extra_ids],
                ).fetchall():
                    item = dict(row)
                    item["score"] = 0.0
                    by_id[item["id"]] = item
            except sqlite3.Error:
                pass

        if not by_id:
            return []
        arch_flags = self._load_archived_flags(db, by_id.keys())
        merged: list[dict] = []
        for cid, item in by_id.items():
            pre_marked = "archived" in item
            is_arch = bool(item.get("archived")) if pre_marked else bool(arch_flags.get(cid, 0))
            item["archived"] = 1 if is_arch else 0
            base_score = float(item.get("score") or 0.0)
            sem = sem_scores.get(cid, 0.0)
            if not pre_marked and is_arch:
                base_score *= ARCHIVED_SCORE_MULTIPLIER
            if sem > 0.0:
                if is_arch and base_score <= 0.0 and sem < 0.62:
                    continue
                boost = 0.9 * sem * (ARCHIVED_SCORE_MULTIPLIER if is_arch else 1.0)
                base_score += boost
            item["score"] = round(base_score, 4)
            merged.append(item)

        if sem_scores or any(item["archived"] for item in merged):
            merged.sort(key=lambda r: (float(r.get("score") or 0.0), float(r.get("created") or 0.0)), reverse=True)
        return merged

    def recall(self, query, *, exclude="", embedding_config=None):
        self.sync()
        clean_q = str(query or "").strip()
        with self.open() as (db, index):
            hints = self._query_hints(clean_q)
            words = " ".join([clean_q[:1000], *hints]).strip()
            hits = index.search(OWNER, words, pinned=False, limit=4, max_chars=1600) if words else []
            hits = self._merge_semantic_hits(db, hits, clean_q, embedding_config, limit=4)
            found = {row["id"] for row in hits}
            pin_rows = [r for r in index.search(OWNER, "", limit=2, max_chars=800) if r["id"] not in found]
            pin_arch = self._load_archived_flags(db, [r["id"] for r in pin_rows])
            for row in pin_rows:
                if not pin_arch.get(row["id"], 0):
                    row = dict(row)
                    row["archived"] = 0
                    hits.append(row)
                    found.add(row["id"])
            if any(w in clean_q for w in ("还记得我什么", "关于我的记忆", "记得哪些", "记得些什么", "对我的印象")):
                listed = [row for row in index.list(OWNER, active_only=True, limit=8) if row["id"] not in found]
                list_arch = self._load_archived_flags(db, [r["id"] for r in listed])
                added = 0
                for row in listed:
                    if not list_arch.get(row["id"], 0):
                        row = dict(row)
                        row["archived"] = 0
                        hits.append(row)
                        found.add(row["id"])
                        added += 1
                        if added >= 4:
                            break
        result = []
        for row in hits:
            if exclude and row["content"] in exclude:
                continue
            day = datetime.fromtimestamp(row["created"]).date().isoformat() if row["created"] else None
            text = row["content"][:450]
            if row.get("archived"):
                text = f"[往期回望] {text}"
            result.append({"日期": day, "记忆": text, "分类": LABELS.get(row["kind"], "手记")})
        return result[:4]

    def _has_any_source(self):
        return any(
            (self.root / name).exists()
            for name in ("desktop_memory.sqlite3", "conversation_archive.sqlite3", "conversation.json", "desktop_history.json")
        )

    def recall_for_prompt(self, query="", limit=6, *, exclude="", embedding_config=None) -> list[str]:
        """汇总与当前话题相关的长期记忆条目（供 AI 对话提示词安全注入，无记录时返回空列表）。"""
        max_items = int(limit)
        if max_items <= 0 or not self._has_any_source():
            return []
        clean_q = str(query or "").strip()
        try:
            self.sync()
            with self.open() as (db, index):
                hits = []
                seen = set()
                if clean_q:
                    hints = self._query_hints(clean_q)
                    words = " ".join([clean_q[:1000], *hints])
                    raw_hits = index.search(OWNER, words, pinned=False, limit=max_items, max_chars=2400)
                    for row in self._merge_semantic_hits(db, raw_hits, clean_q, embedding_config, limit=max_items):
                        if row["id"] not in seen:
                            seen.add(row["id"])
                            hits.append(row)
                pin_budget = min(max(2, max_items // 2), max_items)
                pin_rows = index.search(OWNER, "", pinned=True, limit=pin_budget, max_chars=1200)
                pin_arch = self._load_archived_flags(db, [r["id"] for r in pin_rows])
                for row in pin_rows:
                    if row["id"] not in seen and not pin_arch.get(row["id"], 0):
                        seen.add(row["id"])
                        row = dict(row)
                        row["archived"] = 0
                        hits.append(row)
                broad = (not clean_q) or any(
                    w in clean_q for w in ("还记得我什么", "关于我的记忆", "记得哪些", "记得些什么", "对我的印象")
                )
                if broad and len(hits) < max_items:
                    listed = index.list(OWNER, active_only=True, limit=max_items * 2)
                    list_arch = self._load_archived_flags(db, [r["id"] for r in listed])
                    for row in listed:
                        if row["id"] not in seen and not list_arch.get(row["id"], 0):
                            seen.add(row["id"])
                            row = dict(row)
                            row["archived"] = 0
                            hits.append(row)
                            if len(hits) >= max_items:
                                break
        except MEMORY_ERRORS:
            return []
        lines: list[str] = []
        for row in hits:
            content = str(row.get("content") or "").strip()
            if not content or (exclude and content in exclude):
                continue
            label = LABELS.get(row.get("kind"), "手记")
            created = row.get("created") or 0
            day = datetime.fromtimestamp(created).date().isoformat() if created else ""
            if row.get("archived"):
                prefix = f"[往期回望 · {label} · {day}]" if day else f"[往期回望 · {label}]"
            else:
                prefix = f"[{label} · {day}]" if day else f"[{label}]"
            lines.append(f"{prefix} {content[:450]}")
            if len(lines) >= max_items:
                break
        return lines

    def record_activity(self, day, songs):
        with self.open() as (db, _):
            record_activity_rows(db, day, songs)

    def record_focus(self, day, minutes, label="", *, completed_at=None):
        """记录一轮已完成的番茄钟专注（附本地 ISO 完成时间戳），同时计入当日陪伴天数。"""
        with self.open() as (db, _):
            record_focus_row(db, day, minutes, label, completed_at=completed_at)

    def focus_stats(self):
        """返回 (累计完成轮数, 累计专注分钟数)。"""
        with self.open() as (db, _):
            row = db.execute("SELECT COUNT(*), COALESCE(SUM(minutes), 0) FROM journal_focus").fetchone()
            return int(row[0] or 0), int(row[1] or 0)

    def page(self, keyword="", offset=0, size=30, *, scope="active"):
        scope_norm = str(scope or "active").strip().lower()
        if scope_norm == "archived":
            scope_clause = "AND COALESCE(meta.archived, 0) = 1"
        elif scope_norm == "all":
            scope_clause = ""
        else:
            scope_clause = "AND COALESCE(meta.archived, 0) = 0"
        with self.open() as (db, _):
            first, days = db.execute("SELECT min(day),count(*) FROM journal_days").fetchone()
            song = db.execute("SELECT title,seconds FROM journal_songs ORDER BY seconds DESC,title LIMIT 1").fetchone()
            rows = db.execute(
                f"""
                SELECT m.*,
                       COALESCE(meta.expires_day, '') AS expires_day,
                       COALESCE(meta.archived, 0) AS archived,
                       COALESCE(meta.archived_at, '') AS archived_at,
                       COALESCE(meta.followup_day, '') AS followup_day,
                       COALESCE(meta.followup_asked, 0) AS followup_asked
                FROM memory_cards m
                LEFT JOIN journal_memory_meta meta ON meta.card_id = m.id
                WHERE m.space=? AND m.owner=? AND m.status='active'
                  {scope_clause}
                  AND (instr(lower(m.content),lower(?)) OR instr(lower(m.title),lower(?)) OR ?='')
                ORDER BY COALESCE(meta.archived, 0) ASC, m.pinned DESC, m.updated DESC, m.id
                LIMIT ? OFFSET ?""",
                (SPACE, OWNER, keyword, keyword, keyword, size + 1, offset),
            ).fetchall()
            return (first, days, tuple(song) if song else None), [dict(r) for r in rows[:size]], len(rows) > size

    def add(self, text):
        text = text.strip()
        if not text or len(text) > 2000:
            raise ValueError("每条手记请填写 1 至 2000 字。")
        with self.open() as (db, index):
            if text.startswith("【每日花笺 · "):
                existing = db.execute(
                    "SELECT id FROM memory_cards WHERE space=? AND owner=? AND status='active' AND content=? LIMIT 1",
                    (SPACE, OWNER, text),
                ).fetchone()
                if existing:
                    return existing["id"]
            card_id = index.put(
                OWNER,
                kind="note",
                title="手记",
                content=text,
                source="manual/" + uuid.uuid4().hex,
                evidence="手动写入",
            )
            if card_id:
                self._sync_card_tags(index, card_id, text, kind="note")
            return card_id

    def remember_lot(self, day, text):
        """将每日花笺真实落盘到记忆手账，同一天幂等不重复写入；若原记录被删除则自动换唯一来源重新落盘。"""
        clean = str(text or "").strip()
        if not clean or len(clean) > 2000:
            raise ValueError("每条手记请填写 1 至 2000 字。")
        day_key = str(day or "").strip() or datetime.now().date().isoformat()
        with self.open() as (db, index):
            active = db.execute(
                "SELECT id FROM memory_cards WHERE space=? AND owner=? AND status='active' "
                "AND (source=? OR source LIKE ?) LIMIT 1",
                (SPACE, OWNER, f"daily_lot/{day_key}", f"daily_lot/{day_key}#%"),
            ).fetchone()
            if active:
                return active["id"]
            ident = index.put(
                OWNER,
                kind="note",
                title="每日花笺",
                content=clean,
                source=f"daily_lot/{day_key}",
                evidence="每日花笺",
            )
            saved = index.get(OWNER, ident) if ident else None
            if not saved or saved.get("status") != "active":
                ident = index.put(
                    OWNER,
                    kind="note",
                    title="每日花笺",
                    content=clean,
                    source=f"daily_lot/{day_key}#{uuid.uuid4().hex[:8]}",
                    evidence="每日花笺",
                )
                saved = index.get(OWNER, ident) if ident else None
            if not saved or saved.get("status") != "active":
                raise OSError("每日花笺未能写入记忆手账。")
            return ident

    def change(self, row, *, content=None, pinned=None, delete=False):
        with self.open() as (db, index):
            db.execute("BEGIN IMMEDIATE")
            if delete:
                current = index.get(OWNER, row["id"])
                if not current or current["version"] != row["version"] or current["status"] == "deleted":
                    raise ValueError("这条记忆刚刚有变化，请刷新后再删除。")
                index.delete(OWNER, row["id"])
                db.execute("DELETE FROM journal_promises WHERE card_id=?", (row["id"],))
                db.execute("DELETE FROM journal_memory_meta WHERE card_id=?", (row["id"],))
                db.execute("DELETE FROM memory_embeddings WHERE card_id=?", (row["id"],))
            else:
                index.edit(OWNER, row["id"], version=row["version"], content=content, pinned=pinned)
                if pinned:
                    db.execute(
                        "INSERT INTO journal_memory_meta"
                        "(card_id, expires_day, archived, archived_at, followup_day, followup_asked) "
                        "VALUES (?, '', 0, '', '', 0) "
                        "ON CONFLICT(card_id) DO UPDATE SET "
                        "expires_day = '', archived = 0, archived_at = '', followup_day = '', followup_asked = 0",
                        (row["id"],),
                    )
                if content is not None:
                    self._sync_card_tags(index, row["id"], content, kind=str(row.get("kind") or "note"))
                    db.execute("DELETE FROM memory_embeddings WHERE card_id=?", (row["id"],))
                    existing = db.execute(
                        "SELECT due_day FROM journal_promises WHERE card_id=?", (row["id"],)
                    ).fetchone()
                    if existing is not None:
                        updated_due = _extract_due_day(content, row.get("created") or None) or existing[0]
                        db.execute(
                            "UPDATE journal_promises SET content=?, due_day=? WHERE card_id=?",
                            (content, updated_due, row["id"]),
                        )

    @staticmethod
    def _coerce_day_str(value) -> str:
        return coerce_day_str(value)

    @staticmethod
    def _normalize_letter_row(row) -> dict:
        return normalize_letter_row(row)

    def save_letter(
        self,
        period_kind: str,
        period_key: str,
        title: str,
        body: str,
        *,
        summary=None,
        source_mode: str = "offline",
        starred: bool | None = None,
        now: datetime | None = None,
    ) -> dict:
        """写入或更新一封周期宣纸小信；更新时默认保留既有收藏标记。"""
        with self.open() as (db, _):
            return save_letter_row(
                db,
                period_kind,
                period_key,
                title,
                body,
                summary=summary,
                source_mode=source_mode,
                starred=starred,
                now=now,
            )

    def get_letter(self, period_kind: str, period_key: str) -> dict | None:
        """按周期类型与周期键读取单封宣纸小信，不存在返回 None。"""
        if not self.path.exists():
            return None
        raw_kind = str(period_kind or "").strip().lower()
        kind = "annual" if raw_kind in ("annual", "year") else ("month" if raw_kind == "month" else "week")
        key = str(period_key or "").strip()
        if not key:
            return None
        try:
            with self.open() as (db, _):
                row = db.execute(
                    "SELECT * FROM journal_letters WHERE period_kind=? AND period_key=?",
                    (kind, key),
                ).fetchone()
                return normalize_letter_row(row) if row is not None else None
        except MEMORY_ERRORS:
            return None

    def list_letters(self, period_kind: str | None = None, *, starred_only: bool = False) -> list[dict]:
        """列出已存宣纸小信（收藏置顶、最新周期在前），支持按周期类型与仅看收藏筛选。"""
        if not self.path.exists():
            return []
        conds: list[str] = []
        args: list = []
        if period_kind is not None:
            raw_kind = str(period_kind).strip().lower()
            kind = "annual" if raw_kind in ("annual", "year") else ("month" if raw_kind == "month" else "week")
            conds.append("period_kind=?")
            args.append(kind)
        if starred_only:
            conds.append("starred=1")
        where = f" WHERE {' AND '.join(conds)}" if conds else ""
        sql = (
            f"SELECT * FROM journal_letters{where} "
            "ORDER BY starred DESC, period_key DESC, updated_at DESC, id DESC"
        )
        try:
            with self.open() as (db, _):
                rows = db.execute(sql, args).fetchall()
                return [normalize_letter_row(r) for r in rows]
        except MEMORY_ERRORS:
            return []

    def set_letter_starred(self, letter_id: int, starred: bool) -> bool:
        """切换指定宣纸小信的收藏状态。"""
        if not self.path.exists():
            return False
        try:
            lid = int(letter_id)
        except (TypeError, ValueError):
            return False
        stamp = datetime.now().isoformat(timespec="seconds")
        try:
            with self.open() as (db, _):
                cur = db.execute(
                    "UPDATE journal_letters SET starred=?, updated_at=? WHERE id=?",
                    (int(bool(starred)), stamp, lid),
                )
                return cur.rowcount > 0
        except MEMORY_ERRORS:
            return False

    @staticmethod
    def _extract_flower_from_card(source: str, content: str) -> tuple[str, str]:
        return extract_flower_from_card(source, content)

    def _read_daily_lot_flowers(self, start_iso: str, end_iso: str) -> list[tuple[str, str]]:
        return read_daily_lot_flowers(self.root, start_iso, end_iso)

    def period_summary(self, start_day, end_day) -> dict:
        """一次性高效聚合指定闭区间内的陪伴天数、常听单曲 Top 3、专注、完成待办、重要日程、花笺与手记文本。"""
        return query_period_summary(self.root, self.path, self.open, start_day, end_day)

    @staticmethod
    def _coerce_meta_dict(meta) -> dict:
        return coerce_meta_dict(meta)

    def record_codex_unlock(
        self,
        volume: str,
        entry_key: str,
        *,
        day,
        event_key: str,
        meta=None,
    ) -> bool:
        """单事务幂等记录一次图鉴点亮事件：仅在新 event_key 插入成功时更新汇总计数与首/末遇日。"""
        try:
            with self.open() as (db, _):
                return record_codex_unlock_row(db, volume, entry_key, day=day, event_key=event_key, meta=meta)
        except MEMORY_ERRORS:
            return False

    def load_codex_records(self) -> dict[tuple[str, str], dict]:
        """读取已点亮图鉴汇总字典 {(volume, entry_key): {'first_day', 'last_day', 'count', 'meta'}}。"""
        if not self.path.exists():
            return {}
        try:
            with self.open() as (db, _):
                return load_codex_records_rows(db)
        except MEMORY_ERRORS:
            return {}

    def codex_backfill_sources(self) -> dict:
        """只读查询本库内用于图鉴历史回填的既有数据，绝不修改既有表，100% 向后兼容。"""
        return query_codex_backfill_sources(self.path)

"""Transactional desktop transcript and a backwards-compatible recent JSON file."""
from contextlib import closing, contextmanager
from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3


RECENT_LIMIT = 30


def _configure_sqlite(conn: sqlite3.Connection, *, readonly: bool = False) -> None:
    """启用 SQLite WAL/NORMAL 与忙等待，只读盘或环境不支持时静默容错。"""
    pragmas = (
        ("PRAGMA busy_timeout=5000",)
        if readonly
        else ("PRAGMA journal_mode=WAL", "PRAGMA synchronous=NORMAL", "PRAGMA busy_timeout=5000")
    )
    for stmt in pragmas:
        try:
            conn.execute(stmt)
        except sqlite3.Error:
            pass


def keyword_pattern(keyword):
    """Use the same literal match and character ranges for search and highlighting."""
    keyword = keyword.strip()
    return re.compile(re.escape(keyword), re.IGNORECASE) if keyword else None


def message_local_time(stamp):
    """Read a stored ISO timestamp in the same local time used by the desktop."""
    if not isinstance(stamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(stamp)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed
    except (ValueError, OSError, OverflowError):
        return None


def _date_bound(value):
    if value is None or type(value) is date:
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ValueError("搜索日期无效。")


def _record_day(record):
    stamp = message_local_time(record.get("time"))
    return stamp.date().isoformat() if stamp is not None else None


def _can_sql_lower_prefilter(keyword):
    """确认关键词大小写折叠不会出现长度/字符分裂（如德语 ß），确保 SQL 预筛零漏检。"""
    stripped = keyword.strip()
    if not stripped:
        return False
    folded = stripped.lower()
    return len(folded) == len(stripped) and stripped.upper().lower() == folded


class ChatHistory:
    def __init__(self, root):
        self.root = Path(root)
        self.recent_path = self.root / "conversation.json"
        self.archive_path = self.root / "conversation_archive.sqlite3"
        self.records = []
        self.archive_count = 0
        self.warning = ""
        self._legacy_rows = ()
        if self.archive_path.exists():
            try:
                with closing(self._connect()) as db:
                    if self._has_schema(db):
                        self._ensure_index_best_effort(db)
                        self.records, self.archive_count = self._snapshot(db)
                        self._legacy_rows = None
                        self._repair_recent(db)
                        return
            except (sqlite3.Error, OSError, ValueError):
                self.warning = "聊天归档暂时无法读取。请检查归档文件或文件夹权限。"
        try:
            legacy = self._legacy_records()
        except (OSError, ValueError, RecursionError):
            self.warning = "聊天记录暂时无法读取。请检查本地聊天记录文件。"
            return
        self.records = legacy[-RECENT_LIMIT:]
        self._legacy_rows = tuple(legacy)
        self.archive_count = max(0, len(legacy) - RECENT_LIMIT)
        if self.archive_count and not self.warning:
            try:
                self._commit(None)
            except OSError:
                self.warning = "旧聊天记录已保留，暂时无法归档。请检查文件夹权限。"

    def _connect(self):
        conn = sqlite3.connect(self.archive_path, timeout=5)
        _configure_sqlite(conn)
        return conn

    @staticmethod
    def _create_index_schema(db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS messages_index ("
            "seq INTEGER PRIMARY KEY, day TEXT, text_lower TEXT NOT NULL)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_messages_day_seq ON messages_index(day, seq DESC)")

    @classmethod
    def _sync_index_in_tx(cls, db):
        cls._create_index_schema(db)
        last_idx = db.execute("SELECT COALESCE(MAX(seq), 0) FROM messages_index").fetchone()[0]
        last_msg = db.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0]
        if last_idx >= last_msg:
            return
        pending = []
        for seq, raw in db.execute("SELECT seq, record FROM messages WHERE seq > ? ORDER BY seq", (last_idx,)):
            row = json.loads(raw)
            pending.append((seq, _record_day(row), row.get("text", "").lower()))
        if pending:
            db.executemany(
                "INSERT OR REPLACE INTO messages_index(seq, day, text_lower) VALUES (?, ?, ?)",
                pending,
            )

    def _ensure_index_best_effort(self, db):
        try:
            db.execute("BEGIN IMMEDIATE")
            self._sync_index_in_tx(db)
            db.commit()
        except (sqlite3.Error, OSError, ValueError):
            try:
                db.rollback()
            except sqlite3.Error:
                pass

    def _legacy_records(self):
        try:
            raw = self.recent_path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return []
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("invalid transcript")
        return [row for row in rows if isinstance(row, dict) and isinstance(row.get("text"), str)]

    @staticmethod
    def _has_schema(db):
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if tables and "messages" not in tables:
            raise sqlite3.DatabaseError("unrecognized transcript database")
        return "messages" in tables

    @staticmethod
    def _indexed_page(db, offset, limit):
        rows = db.execute("SELECT seq, record FROM messages ORDER BY seq DESC LIMIT ? OFFSET ?", (limit, offset))
        return [(seq, json.loads(record)) for seq, record in rows][::-1]

    def _snapshot(self, db):
        count, = db.execute("SELECT count(*) FROM messages").fetchone()
        recent = [record for _, record in self._indexed_page(db, 0, RECENT_LIMIT)]
        return recent, max(0, count - RECENT_LIMIT)

    def _write_recent(self):
        from settings_store import atomic_write_text
        payload = json.dumps(self.records, ensure_ascii=False, indent=2)
        atomic_write_text(self.recent_path, payload, encoding="utf-8", errors="backslashreplace")

    def _repair_recent(self, db):
        # A power loss between SQLite's commit and JSON's atomic replace leaves
        # the database complete. Publish its newest cut, even with two writers.
        try:
            db.execute("BEGIN IMMEDIATE")
            self.records, self.archive_count = self._snapshot(db)
            try:
                current = json.loads(self.recent_path.read_text(encoding="utf-8-sig"))
            except (FileNotFoundError, ValueError, RecursionError):
                current = None
            if current != self.records:
                self._write_recent()
            self.warning = ""
        except (OSError, sqlite3.Error):
            self.warning = "聊天记录已保存。最近消息的 JSON 副本将在下次写入或启动时重新同步。"
        finally:
            db.rollback()

    def _commit(self, new_record):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                if not self._has_schema(db):
                    # Import before rotating the legacy file or inserting a new
                    # message. A retry sees either this entire table or none.
                    legacy = self._legacy_records()
                    db.execute("CREATE TABLE messages (seq INTEGER PRIMARY KEY, record TEXT NOT NULL)")
                    db.executemany("INSERT INTO messages(record) VALUES (?)",
                                   ((json.dumps(row, ensure_ascii=True),) for row in legacy))
                self._sync_index_in_tx(db)
                if new_record is not None:
                    cur = db.execute("INSERT INTO messages(record) VALUES (?)", (json.dumps(new_record, ensure_ascii=True),))
                    db.execute(
                        "INSERT OR REPLACE INTO messages_index(seq, day, text_lower) VALUES (?, ?, ?)",
                        (cur.lastrowid, _record_day(new_record), new_record["text"].lower()),
                    )
                records, count = self._snapshot(db)
                db.commit()
                self.records, self.archive_count = records, count
                self._legacy_rows = None
                self._repair_recent(db)
        except (sqlite3.Error, OSError, ValueError, RecursionError) as exc:
            self.warning = "聊天记录尚未保存。请检查聊天记录文件及文件夹权限后重试。"
            raise OSError(self.warning) from exc

    def append(self, record):
        if not isinstance(record, dict) or not isinstance(record.get("text"), str):
            raise ValueError("消息内容必须是文字。")
        self._commit(record)

    @contextmanager
    def _query_source(self):
        # A search that starts while the first append migrates the JSON file
        # keeps the original sequence numbers and the original list of rows.
        legacy = self._legacy_rows
        if legacy is not None:
            yield None, legacy
            return
        try:
            uri = self.archive_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                _configure_sqlite(db, readonly=True)
                # Read both sides of a context window from the same snapshot.
                db.execute("BEGIN")
                yield db, None
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise OSError("聊天记录暂时无法读取。请检查本地聊天记录文件。") from exc

    @staticmethod
    def _has_synced_index(db):
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages_index'"
        ).fetchone()
        if not exists:
            return False
        max_msg = db.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0]
        max_idx = db.execute("SELECT COALESCE(MAX(seq), 0) FROM messages_index").fetchone()[0]
        return max_idx == max_msg

    def search_messages(self, keyword, before=None, limit=RECENT_LIMIT, *, start_date=None, end_date=None,
                        cancelled=None):
        """Find text and/or inclusive local-date matches, newest sequence first."""
        if limit < 0:
            raise ValueError("无效的搜索条数。")
        start_date, end_date = _date_bound(start_date), _date_bound(end_date)
        if start_date and end_date and start_date > end_date:
            raise ValueError("开始日期不能晚于结束日期。")
        has_dates = start_date is not None or end_date is not None
        pattern = keyword_pattern(keyword)
        if not limit or (not pattern and not has_dates):
            return []
        with self._query_source() as (db, legacy):
            if db is None:
                end = len(legacy) if before is None else min(len(legacy), before - 1)
                rows = ((idx + 1, legacy[idx]) for idx in reversed(range(end)))
            elif self._has_synced_index(db):
                # 利用 messages_index 在 SQL 层完成日期范围索引筛选和文本预过滤，
                # 仅对命中候选行做 json.loads 与精确正则校验。
                clauses = []
                params = []
                if before is not None:
                    clauses.append("idx.seq < ?")
                    params.append(before)
                if start_date is not None:
                    clauses.append("idx.day >= ?")
                    params.append(start_date.isoformat())
                if end_date is not None:
                    clauses.append("idx.day <= ?")
                    params.append(end_date.isoformat())
                if has_dates:
                    clauses.append("idx.day IS NOT NULL")
                if pattern is not None and _can_sql_lower_prefilter(keyword):
                    clauses.append("instr(idx.text_lower, ?) > 0")
                    params.append(keyword.strip().lower())
                where = " WHERE " + " AND ".join(clauses) if clauses else ""
                sql = (
                    "SELECT m.seq, m.record FROM messages_index idx "
                    "JOIN messages m ON m.seq = idx.seq"
                    f"{where} ORDER BY idx.seq DESC"
                )
                cursor = db.execute(sql, params)
                rows = ((seq, json.loads(raw)) for seq, raw in cursor)
            else:
                if before is None:
                    cursor = db.execute("SELECT seq, record FROM messages ORDER BY seq DESC")
                else:
                    cursor = db.execute("SELECT seq, record FROM messages WHERE seq < ? ORDER BY seq DESC",
                                        (before,))
                # The stored JSON can contain escaped Chinese, emoji or literal
                # HTML. Match the decoded body, streaming only until this page fills.
                rows = ((seq, json.loads(raw)) for seq, raw in cursor)
            matches = []
            for seq, record in rows:
                if cancelled is not None and cancelled():
                    break
                if pattern and not pattern.search(record["text"]):
                    continue
                if has_dates:
                    stamp = message_local_time(record.get("time"))
                    if stamp is None:
                        continue
                    day = stamp.date()
                    if (start_date and day < start_date) or (end_date and day > end_date):
                        continue
                matches.append((seq, record))
                if len(matches) == limit:
                    break
            return matches

    @staticmethod
    def _adjacent(db, legacy, seq, direction, limit):
        if db is None:
            if direction == "older":
                end = min(len(legacy), max(0, seq - 1))
                start = max(0, end - limit)
            else:
                start = max(0, seq)
                end = start + limit
            return list(enumerate(legacy[start:end], start=start + 1))
        if direction == "older":
            cursor = db.execute("SELECT seq, record FROM messages WHERE seq < ? ORDER BY seq DESC LIMIT ?",
                                (seq, limit))
            return [(i, json.loads(raw)) for i, raw in cursor][::-1]
        cursor = db.execute("SELECT seq, record FROM messages WHERE seq > ? ORDER BY seq LIMIT ?",
                            (seq, limit))
        return [(i, json.loads(raw)) for i, raw in cursor]

    def adjacent_messages(self, seq, direction, limit=10):
        """Read neighbors beyond an existing context edge, always in chronological order."""
        if direction not in ("older", "newer") or limit < 0:
            raise ValueError("无效的聊天记录范围。")
        with self._query_source() as (db, legacy):
            return self._adjacent(db, legacy, seq, direction, limit)

    def context_messages(self, seq, radius=5):
        """Locate the exact occurrence, even when the same sentence was sent twice."""
        if radius < 0:
            raise ValueError("无效的上下文条数。")
        with self._query_source() as (db, legacy):
            if db is None:
                if not 1 <= seq <= len(legacy):
                    return []
                anchor = legacy[seq - 1]
            else:
                row = db.execute("SELECT record FROM messages WHERE seq = ?", (seq,)).fetchone()
                if row is None:
                    return []
                anchor = json.loads(row[0])
            older = self._adjacent(db, legacy, seq, "older", radius)
            newer = self._adjacent(db, legacy, seq, "newer", radius)
            return older + [(seq, anchor)] + newer

    def indexed_archive_page(self, offset=0, limit=RECENT_LIMIT):
        """Read archived messages oldest-first with their persistent sequence numbers."""
        if offset < 0 or limit < 0:
            raise ValueError("无效的聊天归档页码。")
        with self._query_source() as (db, legacy):
            if db is None:
                end = max(0, len(legacy) - RECENT_LIMIT - offset)
                start = max(0, end - limit)
                return list(enumerate(legacy[start:end], start=start + 1))
            return self._indexed_page(db, RECENT_LIMIT + offset, limit)

    def archive_page(self, offset=0, limit=RECENT_LIMIT):
        """Offset zero opens the most recent archive page. Each page reads oldest first."""
        return [record for _, record in self.indexed_archive_page(offset, limit)]

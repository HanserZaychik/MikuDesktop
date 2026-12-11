"""纯标准库 SQLite 手账、按日听歌统计、专注待办、周期聚合、宣纸小信与花间图鉴读写引擎（零 PySide6）。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import sqlite3

from miku_core.memory_embeddings import ensure_embeddings_table
from miku_core.music_title import clean_music_title

SPACE = "desktop_private"
OWNER = "local"
MEMORY_ERRORS = (ImportError, OSError, sqlite3.Error, ValueError)
MAX_DAILY_TODOS = 5
MAX_TODO_LEN = 48

JOURNAL_TABLES = (
    "journal_progress",
    "journal_days",
    "journal_songs",
    "journal_songs_daily",
    "journal_focus",
    "journal_promises",
    "journal_letters",
    "journal_todos",
    "journal_codex",
    "journal_codex_events",
    "journal_memory_meta",
    "memory_embeddings",
)


def configure_sqlite(conn: sqlite3.Connection, *, readonly: bool = False) -> None:
    """启用 WAL、NORMAL 同步与 5 秒忙等待，并在只读盘等异常时静默容错。"""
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


def norm_db_path(path: Path) -> str:
    try:
        raw = str(Path(path).resolve())
    except OSError:
        raw = str(path)
    return raw.lower() if os.name == "nt" else raw


def coerce_day_str(value) -> str:
    """将日期对象或 ISO 字符串安全规整为 YYYY-MM-DD。"""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value or "").strip()
    if len(raw) >= 10:
        try:
            return date.fromisoformat(raw[:10]).isoformat()
        except ValueError:
            pass
    raise ValueError(f"无效日期格式：{value!r}")


def journal_tables_present(db: sqlite3.Connection) -> bool:
    placeholders = ",".join("?" for _ in JOURNAL_TABLES)
    try:
        count = db.execute(
            f"SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
            JOURNAL_TABLES,
        ).fetchone()[0]
        if count != len(JOURNAL_TABLES):
            return False
        cols = {str(r[1]) for r in db.execute("PRAGMA table_info(journal_focus)").fetchall()}
        return "completed_at" in cols
    except sqlite3.Error:
        return False


def ensure_journal_schema(db: sqlite3.Connection) -> None:
    """幂等创建或升级全部手账、按日听歌、图鉴、记忆代谢与向量缓存表，严格向后兼容既有历史数据库。"""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS journal_progress (id INTEGER PRIMARY KEY, seq INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS journal_days (day TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS journal_songs (title TEXT PRIMARY KEY, seconds REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS journal_songs_daily (
            day TEXT NOT NULL,
            title TEXT NOT NULL,
            seconds REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (day, title)
        );
        CREATE INDEX IF NOT EXISTS journal_songs_daily_day ON journal_songs_daily(day);
        CREATE TABLE IF NOT EXISTS journal_focus (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            completed_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS journal_promises (
            card_id TEXT PRIMARY KEY,
            due_day TEXT NOT NULL,
            content TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS journal_promises_due ON journal_promises(due_day);
        CREATE TABLE IF NOT EXISTS journal_letters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period_kind TEXT NOT NULL,
            period_key TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            summary_json TEXT NOT NULL DEFAULT '{}',
            source_mode TEXT NOT NULL DEFAULT 'offline',
            starred INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(period_kind, period_key)
        );
        CREATE TABLE IF NOT EXISTS journal_todos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day TEXT NOT NULL,
            text TEXT NOT NULL,
            done INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS journal_todos_day ON journal_todos(day);
        CREATE TABLE IF NOT EXISTS journal_codex (
            volume TEXT NOT NULL,
            entry_key TEXT NOT NULL,
            first_day TEXT NOT NULL,
            last_day TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 1,
            meta_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (volume, entry_key)
        );
        CREATE TABLE IF NOT EXISTS journal_codex_events (
            volume TEXT NOT NULL,
            entry_key TEXT NOT NULL,
            event_key TEXT NOT NULL,
            day TEXT NOT NULL,
            PRIMARY KEY (volume, entry_key, event_key)
        );
        CREATE INDEX IF NOT EXISTS journal_codex_events_day ON journal_codex_events(day);
        CREATE TABLE IF NOT EXISTS journal_memory_meta (
            card_id TEXT PRIMARY KEY,
            expires_day TEXT NOT NULL DEFAULT '',
            archived INTEGER NOT NULL DEFAULT 0,
            archived_at TEXT NOT NULL DEFAULT '',
            followup_day TEXT NOT NULL DEFAULT '',
            followup_asked INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS journal_memory_meta_archived
            ON journal_memory_meta(archived, expires_day);
        CREATE INDEX IF NOT EXISTS journal_memory_meta_followup
            ON journal_memory_meta(followup_asked, followup_day);
    """)
    # 幂等增量迁移：为旧版 journal_focus 补齐 completed_at 列
    focus_cols = {str(r[1]) for r in db.execute("PRAGMA table_info(journal_focus)").fetchall()}
    if "completed_at" not in focus_cols:
        db.execute("ALTER TABLE journal_focus ADD COLUMN completed_at TEXT NOT NULL DEFAULT ''")
    ensure_embeddings_table(db)


def record_activity_rows(db: sqlite3.Connection, day, songs: dict) -> None:
    """记录当日陪伴天数，并按清洗后曲名聚合写入总累计 `journal_songs` 与按日 `journal_songs_daily`。"""
    day_iso = coerce_day_str(day)
    db.execute("INSERT OR IGNORE INTO journal_days VALUES (?)", (day_iso,))
    aggregated: dict[str, float] = {}
    for raw_title, sec in (songs or {}).items():
        if not raw_title:
            continue
        sec_f = float(sec)
        if sec_f <= 0.0:
            continue
        cleaned = clean_music_title(str(raw_title))
        if not cleaned:
            continue
        aggregated[cleaned] = aggregated.get(cleaned, 0.0) + sec_f
    valid_songs = list(aggregated.items())
    if valid_songs:
        db.executemany(
            "INSERT INTO journal_songs VALUES (?, ?) ON CONFLICT(title) "
            "DO UPDATE SET seconds = seconds + excluded.seconds",
            valid_songs,
        )
        db.executemany(
            "INSERT INTO journal_songs_daily(day, title, seconds) VALUES (?, ?, ?) "
            "ON CONFLICT(day, title) DO UPDATE SET seconds = seconds + excluded.seconds",
            ((day_iso, title, sec) for title, sec in valid_songs),
        )


def query_top_song_for_day(db: sqlite3.Connection, day_iso: str) -> tuple[str, float] | None:
    """按自然日精确查询当日听歌最久单曲（按清洗后曲名聚合），绝不混入历史总累计榜。"""
    rows = db.execute(
        "SELECT title, seconds FROM journal_songs_daily WHERE day = ? AND seconds > 0",
        (day_iso,),
    ).fetchall()
    totals: dict[str, float] = {}
    for raw_title, raw_sec in rows:
        if not raw_title:
            continue
        cleaned = clean_music_title(str(raw_title))
        if not cleaned:
            continue
        totals[cleaned] = totals.get(cleaned, 0.0) + float(raw_sec or 0.0)
    if not totals:
        return None
    best_title, best_sec = min(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    return best_title, best_sec


def add_todo_row(db: sqlite3.Connection, day_iso: str, text: str) -> dict:
    """向 `journal_todos` 新增一条专注待办（与 FocusTodoStore 共享 5 项上限与 48 字清洗规则）。"""
    clean = " ".join(str(text or "").split())[:MAX_TODO_LEN].strip()
    if not clean:
        raise ValueError("待办内容不能为空。")
    count_row = db.execute(
        "SELECT COUNT(*) FROM journal_todos WHERE day = ?",
        (day_iso,),
    ).fetchone()
    current_count = int(count_row[0] or 0) if count_row else 0
    if current_count >= MAX_DAILY_TODOS:
        raise ValueError("今日待办最多保留 5 项，先专注完成眼前的吧♪")
    cur = db.execute(
        "INSERT INTO journal_todos(day, text, done, completed_at) VALUES (?, ?, 0, '')",
        (day_iso, clean),
    )
    return {
        "id": int(cur.lastrowid or 0),
        "day": day_iso,
        "text": clean,
        "done": False,
        "completed_at": "",
    }


def query_day_todos_summary(db: sqlite3.Connection, day_iso: str) -> tuple[int, int, list[str]]:
    """返回指定日期的 (已完成数, 总数, 已完成标题列表)。"""
    rows = db.execute(
        "SELECT text, done FROM journal_todos WHERE day = ? ORDER BY id ASC",
        (day_iso,),
    ).fetchall()
    done_titles = [str(r[0]).strip() for r in rows if r[1] and r[0] and str(r[0]).strip()]
    return len(done_titles), len(rows), done_titles


def record_focus_row(db: sqlite3.Connection, day, minutes: int, label: str = "", *, completed_at=None) -> None:
    mins = int(minutes)
    if mins <= 0:
        return
    clean_label = " ".join(str(label or "").split())[:60]
    if isinstance(completed_at, datetime):
        done_iso = completed_at.isoformat(timespec="seconds")
    elif isinstance(completed_at, str) and completed_at.strip():
        done_iso = completed_at.strip()[:32]
    else:
        done_iso = datetime.now().isoformat(timespec="seconds")
    day_iso = coerce_day_str(day)
    db.execute("INSERT OR IGNORE INTO journal_days VALUES (?)", (day_iso,))
    db.execute(
        "INSERT INTO journal_focus(day, minutes, label, completed_at) VALUES (?, ?, ?, ?)",
        (day_iso, mins, clean_label, done_iso),
    )


def normalize_letter_row(row) -> dict:
    raw = dict(row)
    summary_raw = str(raw.get("summary_json") or "{}")
    try:
        summary_obj = json.loads(summary_raw)
        if not isinstance(summary_obj, dict):
            summary_obj = {}
    except (ValueError, TypeError):
        summary_obj = {}
    return {
        "id": int(raw["id"]),
        "period_kind": str(raw["period_kind"]),
        "period_key": str(raw["period_key"]),
        "title": str(raw["title"]),
        "body": str(raw["body"]),
        "summary_json": summary_raw,
        "summary": summary_obj,
        "source_mode": str(raw.get("source_mode") or "offline"),
        "starred": bool(raw.get("starred", 0)),
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
    }


def save_letter_row(
    db: sqlite3.Connection,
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
    raw_kind = str(period_kind or "").strip().lower()
    kind = "annual" if raw_kind in ("annual", "year") else ("month" if raw_kind == "month" else "week")
    key = str(period_key or "").strip()
    clean_title = str(title or "").strip()
    clean_body = str(body or "").strip()
    if not key or not clean_title or not clean_body:
        raise ValueError("周记周期、标题与正文均不能为空。")
    mode = "ai" if str(source_mode or "").strip().lower() == "ai" else "offline"
    if summary is None:
        summary_json = "{}"
    elif isinstance(summary, str):
        try:
            parsed = json.loads(summary)
            summary_json = json.dumps(parsed if isinstance(parsed, dict) else {}, ensure_ascii=False)
        except (ValueError, TypeError):
            summary_json = "{}"
    elif isinstance(summary, dict):
        summary_json = json.dumps(summary, ensure_ascii=False)
    else:
        summary_json = "{}"
    stamp = (now if isinstance(now, datetime) else datetime.now()).isoformat(timespec="seconds")

    existing = db.execute(
        "SELECT id, starred, created_at FROM journal_letters WHERE period_kind=? AND period_key=?",
        (kind, key),
    ).fetchone()
    if existing is not None:
        star_val = int(existing["starred"]) if starred is None else int(bool(starred))
        db.execute(
            "UPDATE journal_letters "
            "SET title=?, body=?, summary_json=?, source_mode=?, starred=?, updated_at=? "
            "WHERE id=?",
            (clean_title, clean_body, summary_json, mode, star_val, stamp, int(existing["id"])),
        )
        row = db.execute("SELECT * FROM journal_letters WHERE id=?", (int(existing["id"]),)).fetchone()
    else:
        star_val = int(bool(starred)) if starred is not None else 0
        cur = db.execute(
            "INSERT INTO journal_letters "
            "(period_kind, period_key, title, body, summary_json, source_mode, starred, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, key, clean_title, clean_body, summary_json, mode, star_val, stamp, stamp),
        )
        row = db.execute("SELECT * FROM journal_letters WHERE id=?", (int(cur.lastrowid or 0),)).fetchone()
    return normalize_letter_row(row)


def extract_flower_from_card(source: str, content: str) -> tuple[str, str]:
    """从记忆手账中的每日花笺卡片解析 (日期 YYYY-MM-DD, 花名)。"""
    day_str = ""
    m_src = re.match(r"^daily_lot/(\d{4}-\d{2}-\d{2})", str(source or ""))
    if m_src:
        day_str = m_src.group(1)
    m_head = re.search(
        r"【每日花笺\s*·\s*(\d{4}-\d{2}-\d{2})[^】]*】\s*([^\s（(：:·]{1,10})",
        str(content or ""),
    )
    flower = ""
    if m_head:
        if not day_str:
            day_str = m_head.group(1)
        flower = m_head.group(2).strip()
    return day_str, flower


def read_daily_lot_flowers(root: Path, start_iso: str, end_iso: str) -> list[tuple[str, str]]:
    """从同目录 daily_lot.json 读取区间内抽过的花笺列表 [(day, flower), ...]。"""
    lot_file = Path(root) / "daily_lot.json"
    if not lot_file.is_file():
        return []
    try:
        raw = json.loads(lot_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return []
    days_map = raw.get("days") if isinstance(raw, dict) else None
    if not isinstance(days_map, dict):
        return []
    items: list[tuple[str, str]] = []
    for day_key in sorted(days_map):
        if not (start_iso <= str(day_key) <= end_iso):
            continue
        entry = days_map.get(day_key)
        if isinstance(entry, dict):
            flower = str(entry.get("flower") or "").strip()
            if flower:
                items.append((str(day_key), flower))
    return items


def read_period_agenda_events(root: Path, start_iso: str, end_iso: str) -> list[str]:
    """只读读取同目录 agenda.json 中落于闭区间 [start_iso, end_iso] 内的重要日程标题列表。"""
    agenda_file = Path(root) / "agenda.json"
    if not agenda_file.is_file():
        return []
    try:
        raw = json.loads(agenda_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return []
    events = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(events, list):
        return []
    matched: list[tuple[str, str]] = []
    for item in events:
        if not isinstance(item, dict):
            continue
        when_raw = str(item.get("when") or "").strip()
        text = " ".join(str(item.get("text") or "").split()).strip()
        if len(when_raw) < 10 or not text:
            continue
        day_part = when_raw[:10]
        if start_iso <= day_part <= end_iso:
            matched.append((when_raw, text))
    matched.sort(key=lambda pair: pair[0])
    seen: list[str] = []
    for _, text in matched:
        if text not in seen:
            seen.append(text)
    return seen[:8]


def query_period_summary(
    root: Path,
    db_path: Path,
    open_ctx,
    start_day,
    end_day,
) -> dict:
    """聚合指定闭区间内的陪伴天数、常听单曲 Top 3、专注、完成待办、重要日程、花笺与手记文本。"""
    start_iso = coerce_day_str(start_day)
    end_iso = coerce_day_str(end_day)
    if start_iso > end_iso:
        start_iso, end_iso = end_iso, start_iso
    start_dt = date.fromisoformat(start_iso)
    end_dt = date.fromisoformat(end_iso)
    start_ts = datetime(start_dt.year, start_dt.month, start_dt.day, 0, 0, 0).timestamp()
    end_ts = datetime(end_dt.year, end_dt.month, end_dt.day, 23, 59, 59, 999000).timestamp()

    lot_pairs: list[tuple[str, str]] = read_daily_lot_flowers(root, start_iso, end_iso)
    agenda_events: list[str] = read_period_agenda_events(root, start_iso, end_iso)
    if not db_path.exists():
        flowers = list(dict.fromkeys(fl for _, fl in lot_pairs if fl))
        return {
            "start_day": start_iso,
            "end_day": end_iso,
            "companion_days": 0,
            "active_days": [],
            "top_songs": [],
            "focus_sessions": 0,
            "focus_minutes": 0,
            "focus_labels": [],
            "todos_done_count": 0,
            "todos_done_titles": [],
            "agenda_events": agenda_events,
            "flowers": flowers,
            "memory_texts": [],
        }

    with open_ctx() as (db, _):
        day_rows = db.execute(
            "SELECT day FROM journal_days WHERE day BETWEEN ? AND ? ORDER BY day ASC",
            (start_iso, end_iso),
        ).fetchall()
        active_days = [str(r[0]) for r in day_rows if r[0]]

        daily_song_rows = db.execute(
            "SELECT title, SUM(seconds) AS total_sec FROM journal_songs_daily "
            "WHERE day BETWEEN ? AND ? AND seconds > 0 "
            "GROUP BY title",
            (start_iso, end_iso),
        ).fetchall()
        song_totals: dict[str, float] = {}
        source_song_rows = (
            daily_song_rows
            if daily_song_rows
            else db.execute(
                "SELECT title, seconds FROM journal_songs WHERE seconds > 0"
            ).fetchall()
        )
        for raw_t, raw_sec in source_song_rows:
            if not raw_t:
                continue
            cleaned = clean_music_title(str(raw_t))
            if not cleaned:
                continue
            song_totals[cleaned] = song_totals.get(cleaned, 0.0) + float(raw_sec or 0.0)
        top_songs = sorted(song_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:3]

        focus_row = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(minutes), 0) FROM journal_focus WHERE day BETWEEN ? AND ?",
            (start_iso, end_iso),
        ).fetchone()
        focus_sessions = int(focus_row[0] or 0) if focus_row else 0
        focus_minutes = int(focus_row[1] or 0) if focus_row else 0

        focus_label_rows = db.execute(
            "SELECT label FROM journal_focus WHERE day BETWEEN ? AND ? AND label != '' "
            "ORDER BY id DESC LIMIT 20",
            (start_iso, end_iso),
        ).fetchall()
        focus_labels = [str(r[0]).strip() for r in focus_label_rows if r[0] and str(r[0]).strip()]

        todo_rows = db.execute(
            "SELECT text FROM journal_todos "
            "WHERE done = 1 AND ("
            "  (day BETWEEN ? AND ?) "
            "  OR (completed_at != '' AND substr(completed_at, 1, 10) BETWEEN ? AND ?)"
            ") ORDER BY id DESC",
            (start_iso, end_iso, start_iso, end_iso),
        ).fetchall()
        todos_done_titles = [str(r[0]).strip() for r in todo_rows if r[0] and str(r[0]).strip()]

        card_rows = db.execute(
            "SELECT title, content, source, created, updated FROM memory_cards "
            "WHERE space=? AND owner=? AND status='active' "
            "ORDER BY created DESC, updated DESC, id DESC",
            (SPACE, OWNER),
        ).fetchall()

    flower_by_day_seen: set[tuple[str, str]] = set(lot_pairs)
    all_flower_pairs: list[tuple[str, str]] = list(lot_pairs)
    memory_texts: list[str] = []

    for r in card_rows:
        title = str(r["title"] or "")
        content = str(r["content"] or "").strip()
        source = str(r["source"] or "")
        created = float(r["created"] or 0.0)
        updated = float(r["updated"] or 0.0)
        if not content:
            continue

        is_lot = source.startswith("daily_lot/") or title == "每日花笺" or content.startswith("【每日花笺 · ")
        if is_lot:
            lot_day, flower = extract_flower_from_card(source, content)
            if not lot_day:
                ref_ts = created if created > 0 else updated
                if ref_ts > 0:
                    try:
                        lot_day = datetime.fromtimestamp(ref_ts).date().isoformat()
                    except (OSError, OverflowError, ValueError):
                        lot_day = ""
            if lot_day and start_iso <= lot_day <= end_iso and flower:
                pair = (lot_day, flower)
                if pair not in flower_by_day_seen:
                    flower_by_day_seen.add(pair)
                    all_flower_pairs.append(pair)
            continue

        ref_ts = created if created > 0 else updated
        if start_ts <= ref_ts <= end_ts:
            memory_texts.append(content)

    all_flower_pairs.sort(key=lambda item: item[0])
    flowers = list(dict.fromkeys(fl for _, fl in all_flower_pairs if fl))

    return {
        "start_day": start_iso,
        "end_day": end_iso,
        "companion_days": len(active_days),
        "active_days": active_days,
        "top_songs": top_songs,
        "focus_sessions": focus_sessions,
        "focus_minutes": focus_minutes,
        "focus_labels": focus_labels,
        "todos_done_count": len(todos_done_titles),
        "todos_done_titles": todos_done_titles,
        "agenda_events": agenda_events,
        "flowers": flowers,
        "memory_texts": memory_texts,
    }


def coerce_meta_dict(meta) -> dict:
    if isinstance(meta, dict):
        return dict(meta)
    if isinstance(meta, str) and meta.strip():
        try:
            parsed = json.loads(meta)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
    return {}


def record_codex_unlock_row(
    db: sqlite3.Connection,
    volume: str,
    entry_key: str,
    *,
    day,
    event_key: str,
    meta=None,
) -> bool:
    vol = str(volume or "").strip()
    key = str(entry_key or "").strip()
    ev_key = str(event_key or "").strip()
    if not vol or not key or not ev_key:
        return False
    try:
        day_iso = coerce_day_str(day)
    except ValueError:
        day_iso = datetime.now().date().isoformat()
    meta_dict = coerce_meta_dict(meta)
    cur = db.execute(
        "INSERT OR IGNORE INTO journal_codex_events(volume, entry_key, event_key, day) "
        "VALUES (?, ?, ?, ?)",
        (vol, key, ev_key, day_iso),
    )
    if cur.rowcount != 1:
        return False
    if meta_dict:
        prev_row = db.execute(
            "SELECT meta_json FROM journal_codex WHERE volume=? AND entry_key=?",
            (vol, key),
        ).fetchone()
        merged = coerce_meta_dict(prev_row[0] if prev_row else None)
        merged.update(meta_dict)
        meta_json = json.dumps(merged, ensure_ascii=False)
    else:
        meta_json = "{}"
    db.execute(
        "INSERT INTO journal_codex(volume, entry_key, first_day, last_day, count, meta_json) "
        "VALUES (?, ?, ?, ?, 1, ?) "
        "ON CONFLICT(volume, entry_key) DO UPDATE SET "
        "first_day = CASE WHEN excluded.first_day < first_day THEN excluded.first_day ELSE first_day END, "
        "last_day = CASE WHEN excluded.last_day > last_day THEN excluded.last_day ELSE last_day END, "
        "count = count + 1, "
        "meta_json = CASE WHEN excluded.meta_json != '{}' THEN excluded.meta_json ELSE meta_json END",
        (vol, key, day_iso, day_iso, meta_json),
    )
    return True


def load_codex_records_rows(db: sqlite3.Connection) -> dict[tuple[str, str], dict]:
    rows = db.execute(
        "SELECT volume, entry_key, first_day, last_day, count, meta_json FROM journal_codex"
    ).fetchall()
    out: dict[tuple[str, str], dict] = {}
    for row in rows:
        vol = str(row[0] or "")
        key = str(row[1] or "")
        if not vol or not key:
            continue
        out[(vol, key)] = {
            "first_day": str(row[2] or ""),
            "last_day": str(row[3] or ""),
            "count": max(1, int(row[4] or 1)),
            "meta": coerce_meta_dict(row[5]),
        }
    return out


def query_codex_backfill_sources(db_path: Path) -> dict:
    """只读查询本库内用于图鉴历史回填的既有数据，绝不修改既有表，100% 向后兼容。"""
    empty = {"days": [], "focus_rows": [], "cards": [], "songs": [], "todos": [], "letters": []}
    if not db_path.exists():
        return empty

    def _connect_ro():
        try:
            return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        except (OSError, sqlite3.Error, ValueError):
            return sqlite3.connect(db_path, timeout=5)

    try:
        with closing(_connect_ro()) as db:
            configure_sqlite(db, readonly=True)
            tables = {
                str(r[0])
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            days: list[str] = []
            if "journal_days" in tables:
                days = [
                    str(r[0])
                    for r in db.execute("SELECT day FROM journal_days ORDER BY day ASC").fetchall()
                    if r[0]
                ]
            focus_rows: list[dict] = []
            if "journal_focus" in tables:
                focus_cols = {
                    str(r[1]) for r in db.execute("PRAGMA table_info(journal_focus)").fetchall()
                }
                has_completed = "completed_at" in focus_cols
                focus_sql = (
                    "SELECT id, day, minutes, label, completed_at FROM journal_focus ORDER BY day ASC, id ASC"
                    if has_completed
                    else "SELECT id, day, minutes, label FROM journal_focus ORDER BY day ASC, id ASC"
                )
                for r in db.execute(focus_sql).fetchall():
                    focus_rows.append(
                        {
                            "id": int(r[0]),
                            "day": str(r[1] or ""),
                            "minutes": int(r[2] or 0),
                            "label": str(r[3] or ""),
                            "completed_at": str(r[4] or "") if has_completed else "",
                        }
                    )
            cards: list[dict] = []
            if "memory_cards" in tables:
                for r in db.execute(
                    "SELECT id, kind, title, content, source, evidence, created, updated "
                    "FROM memory_cards "
                    "WHERE space=? AND owner=? AND status='active' "
                    "ORDER BY created ASC, id ASC",
                    (SPACE, OWNER),
                ).fetchall():
                    cards.append(
                        {
                            "id": str(r[0] or ""),
                            "kind": str(r[1] or ""),
                            "title": str(r[2] or ""),
                            "content": str(r[3] or ""),
                            "source": str(r[4] or ""),
                            "evidence": str(r[5] or ""),
                            "created": float(r[6] or 0.0),
                            "updated": float(r[7] or 0.0),
                        }
                    )
            songs: list[dict] = []
            if "journal_songs" in tables:
                for r in db.execute(
                    "SELECT title, seconds FROM journal_songs ORDER BY seconds DESC, title ASC"
                ).fetchall():
                    songs.append({"title": str(r[0] or ""), "seconds": float(r[1] or 0.0)})
            todos: list[dict] = []
            if "journal_todos" in tables:
                for r in db.execute(
                    "SELECT id, day, text, done, completed_at FROM journal_todos ORDER BY day ASC, id ASC"
                ).fetchall():
                    todos.append(
                        {
                            "id": int(r[0]),
                            "day": str(r[1] or ""),
                            "text": str(r[2] or ""),
                            "done": bool(r[3]),
                            "completed_at": str(r[4] or ""),
                        }
                    )
            letters: list[dict] = []
            if "journal_letters" in tables:
                for r in db.execute(
                    "SELECT id, period_kind, period_key, title, body, source_mode, starred, created_at, updated_at "
                    "FROM journal_letters ORDER BY created_at ASC, id ASC"
                ).fetchall():
                    letters.append(
                        {
                            "id": int(r[0]),
                            "period_kind": str(r[1] or ""),
                            "period_key": str(r[2] or ""),
                            "title": str(r[3] or ""),
                            "body": str(r[4] or ""),
                            "source_mode": str(r[5] or "offline"),
                            "starred": bool(r[6]),
                            "created_at": str(r[7] or ""),
                            "updated_at": str(r[8] or ""),
                        }
                    )
            return {
                "days": days,
                "focus_rows": focus_rows,
                "cards": cards,
                "songs": songs,
                "todos": todos,
                "letters": letters,
            }
    except MEMORY_ERRORS:
        return empty


__all__ = (
    "SPACE",
    "OWNER",
    "MEMORY_ERRORS",
    "JOURNAL_TABLES",
    "MAX_DAILY_TODOS",
    "MAX_TODO_LEN",
    "configure_sqlite",
    "norm_db_path",
    "coerce_day_str",
    "journal_tables_present",
    "ensure_journal_schema",
    "record_activity_rows",
    "query_top_song_for_day",
    "add_todo_row",
    "query_day_todos_summary",
    "record_focus_row",
    "normalize_letter_row",
    "save_letter_row",
    "extract_flower_from_card",
    "read_daily_lot_flowers",
    "read_period_agenda_events",
    "query_period_summary",
    "coerce_meta_dict",
    "record_codex_unlock_row",
    "load_codex_records_rows",
    "query_codex_backfill_sources",
)

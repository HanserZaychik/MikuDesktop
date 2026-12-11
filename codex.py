"""花间图鉴（时光收集册）核心引擎：纯标准库、零 PySide6、4 卷共 80 枚与 100% 幂等 SQLite 历史回填。

卷册结构（共 80 枚，全正向收集、零焦虑）：
- 卷一 · 花笺卷（lot，24 枚）：读取 daily_lot.LOT_POOL 四季 24 支花笺；
- 卷二 · 节气卷（term，24 枚）：读取 solar_terms.TERM_NAMES（立春起 24 节气）与对应物候意象；
- 卷三 · 岁时礼遇（encounter，16 枚，4×4 无孤卡）：岁时六节（6）+ 投喂心意（4）+ 陪伴里程碑（4）+ 专注伴读双印（2）；
- 卷四 · 日常微光卷（glimmer，16 枚，4×4 无孤卡）：连伴长暖（3）+ 听歌余韵（3）+ 翻唱新声（3）+ 书桌专注养成（3）+ 深夜孤灯/待办/青鸟来信/上上吉光（4）。
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
import uuid

import daily_lot
from desktop_memory import DesktopMemory, MEMORY_ERRORS
from miku_core.codex_catalog import (
    CodexEntry as CodexEntry,
    ENCOUNTER_ENTRIES as ENCOUNTER_ENTRIES,
    FESTIVAL_KEYS as FESTIVAL_KEYS,
    FOCUS_DESK_TIER_THRESHOLDS as FOCUS_DESK_TIER_THRESHOLDS,
    GIFT_KEYS as GIFT_KEYS,
    GLIMMER_ENTRIES as GLIMMER_ENTRIES,
    MILESTONE_THRESHOLDS as MILESTONE_THRESHOLDS,
    SPECIAL_STAMP_VOLUME as SPECIAL_STAMP_VOLUME,
    TERM_MOTIFS as TERM_MOTIFS,
    VINYL_MASTER_MINUTES as VINYL_MASTER_MINUTES,
    VOLUMES as VOLUMES,
    VOLUME_ENCOUNTER as VOLUME_ENCOUNTER,
    VOLUME_GLIMMER as VOLUME_GLIMMER,
    VOLUME_LOT as VOLUME_LOT,
    VOLUME_TAB_LABELS as VOLUME_TAB_LABELS,
    VOLUME_TERM as VOLUME_TERM,
    VOLUME_TITLES as VOLUME_TITLES,
    _SEASON_CN as _SEASON_CN,
    _TERM_ORDER as _TERM_ORDER,
    _build_encounter_entries as _build_encounter_entries,
    _build_glimmer_entries as _build_glimmer_entries,
    _build_term_entries as _build_term_entries,
    desk_tier_for_focus_minutes as desk_tier_for_focus_minutes,
    is_vinyl_mastered as is_vinyl_mastered,
)
from solar_terms import TERM_NAMES, seasonal_effect


def _lot_clue(lot: daily_lot.FlowerLot) -> str:
    season_clues = {
        "spring": "在春日风候里轻摇每日花笺，便有机会与这枝春花相遇。",
        "summer": "在盛夏晴雨与微风间轻摇每日花笺，静候这抹夏意落笺。",
        "autumn": "在秋风清露时节轻摇每日花笺，便有机会拾得这枝秋芳。",
        "winter": "在冬日案前暖灯下轻摇每日花笺，静待这缕岁寒暗香。",
    }
    base = season_clues.get(lot.season, "随四时风候轻摇每日花笺，静候有缘相逢。")
    tags = set(lot.weather_tags)
    if tags & {"snow", "winter"}:
        return base[:-1] + "，若逢雪意微寒，缘分更近。"
    if tags & {"rain", "drizzle", "downpour", "thunder"}:
        return base[:-1] + "，雨落窗檐时更易相逢。"
    if tags & {"wind", "fog"}:
        return base[:-1] + "，微风轻雾里常藏花信。"
    return base


def _build_lot_entries() -> tuple[CodexEntry, ...]:
    pool = getattr(daily_lot, "LOTS", None) or daily_lot.LOT_POOL
    entries: list[CodexEntry] = []
    for lot in pool:
        entries.append(
            CodexEntry(
                volume=VOLUME_LOT,
                key=lot.id,
                title=lot.flower,
                subtitle=f"花语 · {lot.language}",
                badge=lot.rank,
                clue=_lot_clue(lot),
                lore=f"{lot.poem}\n宜：{lot.yi}　｜　忌：{lot.ji}",
                accent=lot.accent,
                icon_kind="flower",
                icon_key=lot.id,
                season=lot.season,
                sealed_title="？？花笺",
                seal=lot.seal,
                extra=(("花语", lot.language), ("宜", lot.yi), ("忌", lot.ji)),
            )
        )
    return tuple(entries)


LOT_ENTRIES: tuple[CodexEntry, ...] = _build_lot_entries()
TERM_ENTRIES: tuple[CodexEntry, ...] = _build_term_entries(TERM_NAMES)

CATALOG_BY_VOLUME: dict[str, tuple[CodexEntry, ...]] = {
    VOLUME_LOT: LOT_ENTRIES,
    VOLUME_TERM: TERM_ENTRIES,
    VOLUME_ENCOUNTER: ENCOUNTER_ENTRIES,
    VOLUME_GLIMMER: GLIMMER_ENTRIES,
}

ALL_ENTRIES: tuple[CodexEntry, ...] = LOT_ENTRIES + TERM_ENTRIES + ENCOUNTER_ENTRIES + GLIMMER_ENTRIES
ENTRY_INDEX: dict[tuple[str, str], CodexEntry] = {
    (entry.volume, entry.key): entry for entry in ALL_ENTRIES
}

_LOT_BY_ID: dict[str, str] = {entry.key: entry.key for entry in LOT_ENTRIES}
_LOT_BY_FLOWER: dict[str, str] = {entry.title: entry.key for entry in LOT_ENTRIES}
_BEST_LOT_IDS: frozenset[str] = frozenset(entry.key for entry in LOT_ENTRIES if entry.badge == "上上签")
_GLIMMER_KEYS: frozenset[str] = frozenset(entry.key for entry in GLIMMER_ENTRIES)
_TERM_BY_NAME: dict[str, str] = {cn: key for key, cn in TERM_NAMES.items()}

_LOT_CARD_RE = re.compile(
    r"【每日花笺\s*·\s*(\d{4}-\d{2}-\d{2})(?:\s*·\s*([^】\s]{1,8}))?[^】]*】\s*([^\s（(：:·]{1,10})"
)
_ISO_DAY_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _coerce_day_iso(value, *, fallback: date | None = None) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value or "").strip()
    m = _ISO_DAY_RE.search(raw)
    if m:
        try:
            return date.fromisoformat(m.group(1)).isoformat()
        except ValueError:
            pass
    return (fallback or datetime.now().date()).isoformat()


def _coerce_wall(value) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, 12, 0, 0)
    raw = str(value or "").strip()
    if raw:
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            m = _ISO_DAY_RE.search(raw)
            if m:
                try:
                    d = date.fromisoformat(m.group(1))
                    return datetime(d.year, d.month, d.day, 12, 0, 0)
                except ValueError:
                    pass
    return datetime.now()


def _term_year_for_wall(term_key: str, wall: datetime) -> int:
    # 冬至在 12 月下旬，若在次年 1 月初的 7 天窗内遇到冬至，仍归属上一年冬至，避免跨年重复计次。
    if term_key == "winter" and wall.month == 1:
        return wall.year - 1
    return wall.year


def _resolve_lot_key(lot_id: str = "", flower: str = "") -> str:
    lid = str(lot_id or "").strip()
    if lid in _LOT_BY_ID:
        return lid
    fl = str(flower or "").strip()
    if fl in _LOT_BY_FLOWER:
        return _LOT_BY_FLOWER[fl]
    for name, key in _LOT_BY_FLOWER.items():
        if name and name in fl:
            return key
    return ""


def _resolve_term_key(raw_term: str) -> str:
    token = str(raw_term or "").strip()
    if not token:
        return ""
    if token in TERM_NAMES:
        return token
    return _TERM_BY_NAME.get(token, "")


def _read_json_any(path: Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return None


def _read_json_dict(path: Path) -> dict:
    data = _read_json_any(path)
    return data if isinstance(data, dict) else {}


def _is_night_watch_hour(hour: int) -> bool:
    return hour >= 23 or hour < 5


def _parse_datetime_with_time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)) and value > 0:
        try:
            return datetime.fromtimestamp(float(value))
        except (OSError, OverflowError, ValueError):
            return None
    raw = str(value or "").strip()
    if not raw or ":" not in raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _read_ro_missing_glimmer_sources(memory: DesktopMemory, sources: dict) -> tuple[list, list, list]:
    """优先使用 sources.get('songs'/'todos'/'letters')；若旧版接口未返回对应键则只读查表兼容。"""
    has_songs = "songs" in sources
    has_todos = "todos" in sources
    has_letters = "letters" in sources
    songs = list(sources.get("songs") or ()) if has_songs else []
    todos = list(sources.get("todos") or ()) if has_todos else []
    letters = list(sources.get("letters") or ()) if has_letters else []
    if has_songs and has_todos and has_letters:
        return songs, todos, letters
    db_path = getattr(memory, "path", None)
    if not db_path or not Path(db_path).is_file():
        return songs, todos, letters

    def _connect_ro():
        p = Path(db_path)
        try:
            return sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        except (OSError, sqlite3.Error, ValueError):
            return sqlite3.connect(p, timeout=5)

    try:
        with closing(_connect_ro()) as db:
            tables = {
                str(r[0])
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if not has_songs and "journal_songs" in tables:
                songs = [
                    {"title": str(r[0] or ""), "seconds": float(r[1] or 0.0)}
                    for r in db.execute(
                        "SELECT title, seconds FROM journal_songs WHERE seconds > 0 ORDER BY title ASC"
                    ).fetchall()
                    if r[0]
                ]
            if not has_todos and "journal_todos" in tables:
                todos = [
                    {
                        "id": int(r[0]),
                        "day": str(r[1] or ""),
                        "text": str(r[2] or ""),
                        "done": bool(r[3]),
                        "completed_at": str(r[4] or ""),
                    }
                    for r in db.execute(
                        "SELECT id, day, text, done, completed_at FROM journal_todos ORDER BY day ASC, id ASC"
                    ).fetchall()
                ]
            if not has_letters and "journal_letters" in tables:
                letters = [
                    {
                        "id": int(r[0]),
                        "period_kind": str(r[1] or ""),
                        "period_key": str(r[2] or ""),
                        "created_at": str(r[3] or ""),
                        "updated_at": str(r[4] or ""),
                    }
                    for r in db.execute(
                        "SELECT id, period_kind, period_key, created_at, updated_at "
                        "FROM journal_letters ORDER BY created_at ASC, id ASC"
                    ).fetchall()
                ]
    except MEMORY_ERRORS:
        pass
    return songs, todos, letters


def _compute_streak_hit_days(day_isos: list[str], targets: tuple[int, ...] = (3, 7)) -> tuple[list[date], dict[int, str]]:
    parsed: list[date] = []
    seen: set[date] = set()
    for raw in day_isos:
        m = _ISO_DAY_RE.search(str(raw or ""))
        if not m:
            continue
        try:
            d = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if d not in seen:
            seen.add(d)
            parsed.append(d)
    parsed.sort()
    hits: dict[int, str] = {}
    cur_streak = 0
    prev_day: date | None = None
    for d in parsed:
        if prev_day is not None and d == prev_day + timedelta(days=1):
            cur_streak += 1
        else:
            cur_streak = 1
        prev_day = d
        for t in targets:
            if t not in hits and cur_streak >= t:
                hits[t] = d.isoformat()
    return parsed, hits


def _extract_song_titles(songs) -> list[str]:
    titles: list[str] = []
    seen: set[str] = set()
    for item in songs or ():
        title = ""
        seconds = 1.0
        if isinstance(item, dict):
            title = str(item.get("title") or item.get("name") or "").strip()
            if "seconds" in item:
                try:
                    seconds = float(item.get("seconds") or 0.0)
                except (TypeError, ValueError):
                    seconds = 0.0
        elif isinstance(item, (list, tuple)):
            if len(item) >= 1:
                title = str(item[0] or "").strip()
            if len(item) >= 2:
                try:
                    seconds = float(item[1] or 0.0)
                except (TypeError, ValueError):
                    seconds = 0.0
        elif isinstance(item, str):
            title = item.strip()
        if title and seconds > 0 and title not in seen:
            seen.add(title)
            titles.append(title)
    return titles


def _extract_done_todos(todos) -> list[dict]:
    done_list: list[dict] = []
    for item in todos or ():
        if isinstance(item, dict):
            if "done" in item and not bool(item.get("done")):
                continue
            done_list.append(item)
        elif isinstance(item, (list, tuple)) and item:
            if len(item) >= 4 and not bool(item[3]):
                continue
            done_list.append(
                {
                    "day": str(item[1] if len(item) >= 2 else ""),
                    "completed_at": str(item[4] if len(item) >= 5 else ""),
                }
            )
        elif isinstance(item, str) and item.strip():
            done_list.append({"text": item.strip(), "day": "", "completed_at": ""})
    return done_list


def _extract_cover_tracks(root: Path, sources: dict) -> list[dict]:
    raw_tracks = sources.get("covers")
    if raw_tracks is None:
        raw_obj = _read_json_any(root / "sing_covers" / "covers.json")
        if isinstance(raw_obj, dict):
            raw_tracks = raw_obj.get("tracks")
        elif isinstance(raw_obj, list):
            raw_tracks = raw_obj
        else:
            raw_tracks = ()
    tracks: list[dict] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_tracks or ()):
        if isinstance(item, dict):
            tid = str(item.get("id") or item.get("title") or "").strip()
            if not tid:
                continue
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            tracks.append(
                {
                    "id": tid,
                    "created_at": str(item.get("created_at") or item.get("day") or ""),
                }
            )
        elif isinstance(item, str) and item.strip():
            tid = item.strip()
            if tid not in seen_ids:
                seen_ids.add(tid)
                tracks.append({"id": tid, "created_at": ""})
        else:
            _ = idx
    tracks.sort(key=lambda t: (t.get("created_at") or "9999-99-99", t["id"]))
    return tracks


def record_glimmer_unlock(
    memory: DesktopMemory,
    entry_key: str,
    *,
    day=None,
    now=None,
    meta: dict | None = None,
    existing_records: dict | None = None,
) -> bool:
    """100% 幂等点亮一枚日常微光成就；已解锁条目绝不覆写 first_day 或 unlocked_at。"""
    clean = str(entry_key or "").strip()
    if clean not in _GLIMMER_KEYS or (VOLUME_GLIMMER, clean) not in ENTRY_INDEX:
        return False
    existing = existing_records if existing_records is not None else memory.load_codex_records()
    if (VOLUME_GLIMMER, clean) in existing:
        return False
    wall = _coerce_wall(now)
    day_iso = _coerce_day_iso(day if day is not None else wall, fallback=wall.date())
    payload_meta = {"unlocked_at": wall.isoformat(timespec="seconds")}
    if isinstance(meta, dict):
        for k, v in meta.items():
            if k != "unlocked_at":
                payload_meta[k] = v
    ok = memory.record_codex_unlock(
        VOLUME_GLIMMER,
        clean,
        day=day_iso,
        event_key=f"glimmer:{clean}",
        meta=payload_meta,
    )
    if ok and existing_records is not None:
        existing_records[(VOLUME_GLIMMER, clean)] = {
            "first_day": day_iso,
            "last_day": day_iso,
            "count": 1,
            "meta": payload_meta,
        }
    return ok


def record_glimmer_night_watch(
    memory: DesktopMemory,
    *,
    now=None,
    source: str = "focus",
) -> bool:
    """23:00–04:59 深夜守夜伴读/夜间待办实时点亮「深夜孤灯」。"""
    wall = _coerce_wall(now)
    if not _is_night_watch_hour(wall.hour):
        return False
    return record_glimmer_unlock(
        memory,
        "glimmer_focus_night",
        day=wall.date().isoformat(),
        now=wall,
        meta={"source": str(source or "focus"), "hour": int(wall.hour)},
    )


# ---- 实时点亮接口 ----

def record_lot_draw(memory: DesktopMemory, record_or_lot_id, *, day=None) -> bool:
    """实时点亮一支花笺（按 lot:{day} 去重，与历史回填 100% 幂等对齐）。"""
    if isinstance(record_or_lot_id, dict):
        lot_obj = record_or_lot_id.get("lot")
        lot_id = getattr(lot_obj, "id", "") or record_or_lot_id.get("lot_id", "")
        flower = getattr(lot_obj, "flower", "") or record_or_lot_id.get("flower", "")
        day_val = day if day is not None else record_or_lot_id.get("day")
    else:
        lot_id = getattr(record_or_lot_id, "id", "") or str(record_or_lot_id or "")
        flower = getattr(record_or_lot_id, "flower", "")
        day_val = day
    lot_key = _resolve_lot_key(lot_id, flower)
    if not lot_key:
        return False
    day_iso = _coerce_day_iso(day_val)
    entry = ENTRY_INDEX[(VOLUME_LOT, lot_key)]
    return memory.record_codex_unlock(
        VOLUME_LOT,
        lot_key,
        day=day_iso,
        event_key=f"lot:{day_iso}",
        meta={"flower": entry.title, "rank": entry.badge},
    )


def record_solar_term_seen(
    memory: DesktopMemory,
    term_key: str,
    *,
    now=None,
    preview: bool = False,
) -> bool:
    """实时点亮节气卷：仅真实自然交节当天或交节 7 天内同屏展示才点亮，设置页预览绝不污染。"""
    if preview:
        return False
    resolved = _resolve_term_key(term_key)
    if not resolved or (VOLUME_TERM, resolved) not in ENTRY_INDEX:
        return False
    wall = _coerce_wall(now)
    # 强校验自然交节 7 天窗（仅向前查找已交节的节气，杜绝手工预览或未来节气误点亮）
    live_key = seasonal_effect(wall, within_days=7)
    if live_key != resolved:
        return False
    year = _term_year_for_wall(resolved, wall)
    day_iso = wall.date().isoformat()
    return memory.record_codex_unlock(
        VOLUME_TERM,
        resolved,
        day=day_iso,
        event_key=f"term:{year}:{resolved}",
        meta={"term": TERM_NAMES[resolved], "year": year},
    )


def record_festival_visit(
    memory: DesktopMemory,
    fest_key: str,
    *,
    day=None,
    preview: bool = False,
) -> bool:
    """实时点亮岁时六节之一（按自然年去重，设置页预览绝不点亮）。"""
    if preview:
        return False
    clean = str(fest_key or "").strip()
    entry_key = f"festival:{clean}"
    if clean not in FESTIVAL_KEYS or (VOLUME_ENCOUNTER, entry_key) not in ENTRY_INDEX:
        return False
    day_iso = _coerce_day_iso(day)
    year = int(day_iso[:4])
    return memory.record_codex_unlock(
        VOLUME_ENCOUNTER,
        entry_key,
        day=day_iso,
        event_key=f"fest:{year}:{clean}",
        meta={"festival": clean, "year": year},
    )


def record_gift_given(
    memory: DesktopMemory,
    gift_key: str,
    *,
    day=None,
    event_key: str | None = None,
) -> bool:
    """实时点亮日常投喂心意（含汉服三礼与居家睡衣专属大米饭 gift_rice），支持累计计数。"""
    clean = str(gift_key or "").strip()
    entry_key = f"gift:{clean}"
    if clean not in GIFT_KEYS or (VOLUME_ENCOUNTER, entry_key) not in ENTRY_INDEX:
        return False
    day_iso = _coerce_day_iso(day)
    ev = str(event_key or "").strip() or f"gift:{day_iso}:{uuid.uuid4().hex[:12]}"
    return memory.record_codex_unlock(
        VOLUME_ENCOUNTER,
        entry_key,
        day=day_iso,
        event_key=ev,
        meta={"gift": clean},
    )


def record_companion_milestones(
    memory: DesktopMemory,
    companion_days: int,
    *,
    day=None,
    celebrated=(),
    ordered_days: list[str] | None = None,
) -> int:
    """按累计陪伴天数及已庆祝里程碑列表，100% 幂等点亮 7 / 30 / 100 / 365 日里程碑。"""
    try:
        total_days = max(0, int(companion_days or 0))
    except (TypeError, ValueError):
        total_days = 0
    cel_set: set[int] = set()
    for val in celebrated or ():
        try:
            cel_set.add(int(val))
        except (TypeError, ValueError):
            pass
    fallback_iso = _coerce_day_iso(day)
    added = 0
    for threshold in MILESTONE_THRESHOLDS:
        if total_days >= threshold or threshold in cel_set:
            if ordered_days and len(ordered_days) >= threshold:
                hit_day = _coerce_day_iso(ordered_days[threshold - 1])
            else:
                hit_day = fallback_iso
            if memory.record_codex_unlock(
                VOLUME_ENCOUNTER,
                f"milestone:{threshold}",
                day=hit_day,
                event_key=f"milestone:{threshold}",
                meta={"days": threshold},
            ):
                added += 1
    return added


def record_focus_milestone(
    memory: DesktopMemory,
    *,
    day=None,
    rounds: int | None = None,
    focus_days: list[str] | None = None,
) -> int:
    """按专注完成轮次 100% 幂等点亮「案头初灯（首轮）」与「十卷青灯（满 10 轮）」。"""
    fallback_iso = _coerce_day_iso(day)
    days_seq: list[str] = list(focus_days) if focus_days is not None else []
    if rounds is None:
        try:
            sources = memory.codex_backfill_sources()
            rows = sources.get("focus_rows", [])
            days_seq = [str(r.get("day") or fallback_iso) for r in rows]
            total_rounds = len(rows)
        except MEMORY_ERRORS:
            total_rounds = 0
    else:
        total_rounds = max(0, int(rounds))

    added = 0
    if total_rounds >= 1:
        first_day = _coerce_day_iso(days_seq[0], fallback=date.fromisoformat(fallback_iso)) if days_seq else fallback_iso
        if memory.record_codex_unlock(
            VOLUME_ENCOUNTER,
            "focus:first",
            day=first_day,
            event_key="focus:first",
            meta={"rounds": 1},
        ):
            added += 1
    if total_rounds >= 10:
        tenth_day = _coerce_day_iso(days_seq[9], fallback=date.fromisoformat(fallback_iso)) if len(days_seq) >= 10 else fallback_iso
        if memory.record_codex_unlock(
            VOLUME_ENCOUNTER,
            "focus:10",
            day=tenth_day,
            event_key="focus:10",
            meta={"rounds": 10},
        ):
            added += 1
    return added


# ---- 100% 幂等 SQLite 历史回填引擎 ----

def sync_codex_backfill(
    data_dir: str | Path,
    memory: DesktopMemory,
    *,
    now=None,
) -> dict:
    """扫描历史本地文件与手账库，100% 幂等回填 4 卷已遇图鉴；重复运行任意次数均绝不翻倍计数或覆写已解锁时间。"""
    root = Path(data_dir)
    wall = _coerce_wall(now)
    today_iso = wall.date().isoformat()
    added_counts = {
        VOLUME_LOT: 0,
        VOLUME_TERM: 0,
        VOLUME_ENCOUNTER: 0,
        VOLUME_GLIMMER: 0,
    }
    existing_records = memory.load_codex_records()

    # 1) 只读读取 SQLite 既有源（绝不改动原表；优雅兼容 songs/todos/letters 扩展键）
    sources = memory.codex_backfill_sources()
    journal_days: list[str] = list(sources.get("days") or ())
    focus_rows: list[dict] = list(sources.get("focus_rows") or ())
    cards: list[dict] = list(sources.get("cards") or ())
    songs_raw, todos_raw, letters_raw = _read_ro_missing_glimmer_sources(memory, sources)

    best_lot_days: list[str] = []

    # 2) 回填 daily_lot.json（花笺 + 若含真实交节当天节气标记则同步验证回填节气卷 + 上上签线索）
    lot_json = _read_json_dict(root / "daily_lot.json")
    days_map = lot_json.get("days")
    if isinstance(days_map, dict):
        for day_key in sorted(days_map):
            raw = days_map.get(day_key)
            if not isinstance(raw, dict):
                continue
            day_iso = _coerce_day_iso(day_key, fallback=wall.date())
            lot_key = _resolve_lot_key(raw.get("lot_id", ""), raw.get("flower", ""))
            rank_str = str(raw.get("rank") or "").strip()
            if rank_str == "上上签" or (lot_key and lot_key in _BEST_LOT_IDS):
                best_lot_days.append(day_iso)
            if lot_key:
                entry = ENTRY_INDEX[(VOLUME_LOT, lot_key)]
                if memory.record_codex_unlock(
                    VOLUME_LOT,
                    lot_key,
                    day=day_iso,
                    event_key=f"lot:{day_iso}",
                    meta={"flower": entry.title, "source": "daily_lot.json"},
                ):
                    added_counts[VOLUME_LOT] += 1
            term_raw = str(raw.get("term") or "").strip()
            if term_raw:
                term_key = _resolve_term_key(term_raw)
                if term_key and record_solar_term_seen(memory, term_key, now=day_iso, preview=False):
                    added_counts[VOLUME_TERM] += 1

    # 3) 回填 memory_cards 中的历史花笺手记（与 daily_lot.json 共用 lot:{day} 事件键，100% 去重）
    night_watch_days: list[str] = []
    for card in cards:
        source = str(card.get("source") or "")
        title = str(card.get("title") or "")
        content = str(card.get("content") or "")
        card_id = str(card.get("id") or "")
        is_lot = source.startswith("daily_lot/") or title == "每日花笺" or "【每日花笺" in content
        if is_lot:
            m_src = re.match(r"^daily_lot/(\d{4}-\d{2}-\d{2})", source)
            day_str = m_src.group(1) if m_src else ""
            m_head = _LOT_CARD_RE.search(content)
            flower_str = ""
            term_str = ""
            if m_head:
                if not day_str:
                    day_str = m_head.group(1)
                term_str = (m_head.group(2) or "").strip()
                flower_str = (m_head.group(3) or "").strip()
            if not day_str:
                ref_ts = float(card.get("created") or 0.0) or float(card.get("updated") or 0.0)
                if ref_ts > 0:
                    try:
                        day_str = datetime.fromtimestamp(ref_ts).date().isoformat()
                    except (OSError, OverflowError, ValueError):
                        day_str = ""
            lot_key = _resolve_lot_key("", flower_str or content)
            day_iso = _coerce_day_iso(day_str, fallback=wall.date()) if day_str else today_iso
            if "上上签" in content or (lot_key and lot_key in _BEST_LOT_IDS):
                best_lot_days.append(day_iso)
            if lot_key:
                ev_key = f"lot:{day_iso}" if day_str else f"lot:card:{card_id or lot_key}"
                entry = ENTRY_INDEX[(VOLUME_LOT, lot_key)]
                if memory.record_codex_unlock(
                    VOLUME_LOT,
                    lot_key,
                    day=day_iso,
                    event_key=ev_key,
                    meta={"flower": entry.title, "source": "memory_cards"},
                ):
                    added_counts[VOLUME_LOT] += 1
            if term_str and day_str:
                term_key = _resolve_term_key(term_str)
                if term_key and record_solar_term_seen(memory, term_key, now=day_str, preview=False):
                    added_counts[VOLUME_TERM] += 1
            continue

        if source.startswith(("focus/", "todo/")):
            dt_card = _parse_datetime_with_time(card.get("created") or card.get("updated"))
            if dt_card is not None and _is_night_watch_hour(dt_card.hour):
                night_watch_days.append(dt_card.date().isoformat())

        # 若历史显式写入了 gift/{gift_key} 来源卡片，幂等补齐投喂记录
        if source.startswith("gift/"):
            g_key = source.split("/", 1)[1].split("#", 1)[0].strip()
            if g_key in GIFT_KEYS:
                ref_ts = float(card.get("created") or 0.0) or float(card.get("updated") or 0.0)
                g_day = (
                    datetime.fromtimestamp(ref_ts).date().isoformat()
                    if ref_ts > 0
                    else today_iso
                )
                if record_gift_given(
                    memory,
                    g_key,
                    day=g_day,
                    event_key=f"gift:card:{card_id or source}",
                ):
                    added_counts[VOLUME_ENCOUNTER] += 1

    # 4) 回填 festival_visits.json（岁时六节，按自然年去重）
    fest_json = _read_json_dict(root / "festival_visits.json")
    fest_pairs: list[tuple[str, str]] = []
    if isinstance(fest_json.get("halloween"), str) and fest_json["halloween"].strip():
        fest_pairs.append(("halloween", fest_json["halloween"].strip()))
    for ck in ("stocking", "thanked"):
        val = fest_json.get(ck)
        if isinstance(val, str) and val.strip():
            fest_pairs.append(("christmas", val.strip()))
    for fk in FESTIVAL_KEYS:
        if fk == "halloween":
            continue
        val = fest_json.get(fk)
        if isinstance(val, str) and val.strip():
            fest_pairs.append((fk, val.strip()))
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    fest_pairs.append((fk, item.strip()))
    visited_map = fest_json.get("visited")
    if isinstance(visited_map, dict):
        for fk, val in visited_map.items():
            if fk not in FESTIVAL_KEYS:
                continue
            if isinstance(val, str) and val.strip():
                fest_pairs.append((fk, val.strip()))
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        fest_pairs.append((fk, item.strip()))

    for fk, raw_day in fest_pairs:
        m = _ISO_DAY_RE.search(raw_day)
        if not m:
            continue
        if record_festival_visit(memory, fk, day=m.group(1), preview=False):
            added_counts[VOLUME_ENCOUNTER] += 1

    # 5) 回填 companion_state.json + journal_days（陪伴里程碑 7 / 30 / 100 / 365）
    comp_json = _read_json_dict(root / "companion_state.json")
    celebrated = comp_json.get("celebrated_milestones")
    if not isinstance(celebrated, (list, tuple)):
        celebrated = ()
    comp_fallback_day = _coerce_day_iso(
        comp_json.get("last_greeting_at") or (journal_days[-1] if journal_days else today_iso),
        fallback=wall.date(),
    )
    added_counts[VOLUME_ENCOUNTER] += record_companion_milestones(
        memory,
        len(journal_days),
        day=comp_fallback_day,
        celebrated=celebrated,
        ordered_days=journal_days,
    )

    # 6) 回填 journal_focus（专注伴读双印：首轮 & 满 10 轮）
    focus_days = [str(r.get("day") or today_iso) for r in focus_rows]
    added_counts[VOLUME_ENCOUNTER] += record_focus_milestone(
        memory,
        day=today_iso,
        rounds=len(focus_rows),
        focus_days=focus_days,
    )

    # 7) 回填卷四「日常微光卷」（16 枚，全部严格幂等且绝不覆写已解锁条目的 unlocked_at）
    def _unlock_glimmer(entry_key: str, *, day_val=None, meta: dict | None = None) -> None:
        if record_glimmer_unlock(
            memory,
            entry_key,
            day=day_val if day_val else today_iso,
            now=wall,
            meta=meta,
            existing_records=existing_records,
        ):
            added_counts[VOLUME_GLIMMER] += 1

    # 7a) 连伴与累计活跃天数（三日初暖 / 七日成诗 / 月满长伴）
    sorted_active_dates, streak_hits = _compute_streak_hit_days(journal_days, targets=(3, 7))
    if 3 in streak_hits:
        _unlock_glimmer("glimmer_streak_3", day_val=streak_hits[3], meta={"streak": 3})
    if 7 in streak_hits:
        _unlock_glimmer("glimmer_streak_7", day_val=streak_hits[7], meta={"streak": 7})
    if len(sorted_active_dates) >= 21:
        _unlock_glimmer("glimmer_days_21", day_val=sorted_active_dates[20].isoformat(), meta={"days": 21})

    # 7b) 听歌独立曲目数（十曲知音 / 五十余韵 / 百曲长歌）
    song_titles = _extract_song_titles(songs_raw)
    song_count = len(song_titles)
    song_day = sorted_active_dates[-1].isoformat() if sorted_active_dates else today_iso
    for threshold, gkey in ((10, "glimmer_music_10"), (50, "glimmer_music_50"), (100, "glimmer_music_100")):
        if song_count >= threshold:
            _unlock_glimmer(gkey, day_val=song_day, meta={"songs": threshold})

    # 7c) 学会翻唱曲目数（初试新声 / 五音相和 / 十曲安可）
    cover_tracks = _extract_cover_tracks(root, sources)
    cover_count = len(cover_tracks)
    for threshold, gkey in ((1, "glimmer_cover_1"), (5, "glimmer_cover_5"), (10, "glimmer_cover_10")):
        if cover_count >= threshold:
            hit_raw = cover_tracks[threshold - 1].get("created_at") or today_iso
            _unlock_glimmer(gkey, day_val=_coerce_day_iso(hit_raw, fallback=wall.date()), meta={"covers": threshold})

    # 7d) 累计专注时长（盏茶静心 5h / 笔底生花 15h / 青翠常在 30h）与深夜孤灯线索
    cum_minutes = 0
    focus_threshold_days: dict[int, str] = {}
    for row in focus_rows:
        if not isinstance(row, dict):
            continue
        try:
            mins = max(0, int(row.get("minutes") or 0))
        except (TypeError, ValueError):
            mins = 0
        row_day = _coerce_day_iso(row.get("day") or today_iso, fallback=wall.date())
        if mins > 0:
            cum_minutes += mins
            for threshold in (300, 900, 1800):
                if threshold not in focus_threshold_days and cum_minutes >= threshold:
                    focus_threshold_days[threshold] = row_day
        for ts_field in ("completed_at", "created_at", "timestamp", "time", "day"):
            dt_focus = _parse_datetime_with_time(row.get(ts_field))
            if dt_focus is not None and _is_night_watch_hour(dt_focus.hour):
                night_watch_days.append(dt_focus.date().isoformat())
                break
        else:
            label_str = str(row.get("label") or "")
            if any(tok in label_str for tok in ("深夜", "凌晨")):
                night_watch_days.append(row_day)

    for threshold, gkey in (
        (300, "glimmer_focus_5h"),
        (900, "glimmer_focus_15h"),
        (1800, "glimmer_focus_30h"),
    ):
        if threshold in focus_threshold_days:
            _unlock_glimmer(gkey, day_val=focus_threshold_days[threshold], meta={"focus_minutes": threshold})

    # 7e) 累计完成待办（十件小事）与夜间待办守夜线索（深夜孤灯）
    done_todos = _extract_done_todos(todos_raw)
    for todo in done_todos:
        dt_todo = _parse_datetime_with_time(todo.get("completed_at"))
        if dt_todo is not None and _is_night_watch_hour(dt_todo.hour):
            night_watch_days.append(dt_todo.date().isoformat())
    if len(done_todos) >= 10:
        tenth = done_todos[9]
        tenth_day = _coerce_day_iso(
            tenth.get("completed_at") or tenth.get("day") or today_iso,
            fallback=wall.date(),
        )
        _unlock_glimmer("glimmer_todo_10", day_val=tenth_day, meta={"todos": 10})

    if night_watch_days:
        night_watch_days.sort()
        _unlock_glimmer("glimmer_focus_night", day_val=night_watch_days[0], meta={"source": "night_watch"})

    # 7f) 青鸟来信（收到首封花间周记/月记）
    valid_letters = [lt for lt in (letters_raw or ()) if isinstance(lt, dict) or lt]
    if valid_letters:
        letter_days: list[str] = []
        for lt in valid_letters:
            if isinstance(lt, dict):
                raw_lt_day = lt.get("created_at") or lt.get("updated_at") or lt.get("period_key") or ""
                m_day = _ISO_DAY_RE.search(str(raw_lt_day))
                if m_day:
                    letter_days.append(m_day.group(1))
        first_letter_day = min(letter_days) if letter_days else today_iso
        _unlock_glimmer("glimmer_letter_first", day_val=first_letter_day, meta={"letters": len(valid_letters)})

    # 7g) 上上吉光（抽中过稀有上上签）
    if best_lot_days:
        best_lot_days.sort()
        _unlock_glimmer("glimmer_lot_best", day_val=best_lot_days[0], meta={"rank": "上上签"})

    total_added = sum(added_counts.values())
    return {
        "added_total": total_added,
        "added_by_volume": added_counts,
    }


backfill_from_local_data = sync_codex_backfill


def record_special_day_stamp(
    memory: DesktopMemory,
    key: str,
    title: str,
    *,
    day=None,
    meta: dict | None = None,
) -> bool:
    """100% 幂等记录岁时/纪念日小印戳（如 3.9 Miku Day），独立存档绝不污染 4 卷 80 枚计数。"""
    clean_key = str(key or "").strip()
    clean_title = str(title or "").strip()
    if not clean_key or not clean_title:
        return False
    day_iso = _coerce_day_iso(day)
    payload_meta = {"key": clean_key, "title": clean_title}
    if isinstance(meta, dict):
        for k, v in meta.items():
            if k not in ("key", "title"):
                payload_meta[k] = v
    return memory.record_codex_unlock(
        SPECIAL_STAMP_VOLUME,
        clean_key,
        day=day_iso,
        event_key=f"special_stamp:{clean_key}:{day_iso}",
        meta=payload_meta,
    )


def get_codex_snapshot(memory: DesktopMemory, *, volume: str | None = None) -> dict:
    """生成完整的 4 卷 80 枚图鉴只读快照，含书桌满阶状态与独立纪念日戳列表。"""
    records = memory.load_codex_records()
    target_vols = (volume,) if volume in CATALOG_BY_VOLUME else VOLUMES
    volumes_out: dict[str, dict] = {}
    total_entries = 0
    total_unlocked = 0

    for vol in VOLUMES:
        entries = CATALOG_BY_VOLUME[vol]
        items: list[dict] = []
        vol_unlocked = 0
        for entry in entries:
            rec = records.get((vol, entry.key))
            unlocked = rec is not None
            if unlocked:
                vol_unlocked += 1
            items.append(
                {
                    "entry": entry,
                    "unlocked": unlocked,
                    "first_day": rec["first_day"] if rec else "",
                    "last_day": rec["last_day"] if rec else "",
                    "count": rec["count"] if rec else 0,
                    "meta": rec["meta"] if rec else {},
                }
            )
        total_entries += len(entries)
        total_unlocked += vol_unlocked
        if vol in target_vols:
            volumes_out[vol] = {
                "volume": vol,
                "title": VOLUME_TITLES[vol],
                "total": len(entries),
                "unlocked": vol_unlocked,
                "items": items,
            }

    focus_minutes = 0
    focus_stats_fn = getattr(memory, "focus_stats", None)
    db_path = getattr(memory, "path", None)
    if callable(focus_stats_fn) and (db_path is None or Path(db_path).exists()):
        try:
            stats = focus_stats_fn()
            if isinstance(stats, (tuple, list)) and len(stats) >= 2:
                focus_minutes = max(0, int(stats[1] or 0))
        except MEMORY_ERRORS:
            focus_minutes = 0
    focus_desk_tier = desk_tier_for_focus_minutes(focus_minutes)
    vinyl_mastered = is_vinyl_mastered(focus_minutes)

    special_day_stamps: list[dict] = []
    for (vol, stamp_key), rec in records.items():
        if vol not in (SPECIAL_STAMP_VOLUME, "special_day_stamps"):
            continue
        rec_meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
        stamp_title = str(rec_meta.get("title") or stamp_key).strip()
        special_day_stamps.append(
            {
                "key": stamp_key,
                "title": stamp_title,
                "first_day": str(rec.get("first_day") or ""),
                "last_day": str(rec.get("last_day") or ""),
                "count": max(1, int(rec.get("count") or 1)),
                "meta": dict(rec_meta),
            }
        )
    special_day_stamps.sort(key=lambda item: (item["first_day"], item["key"]))

    return {
        "total": total_entries,
        "unlocked": total_unlocked,
        "volumes": volumes_out,
        "records": records,
        "focus_minutes": focus_minutes,
        "focus_desk_tier": focus_desk_tier,
        "vinyl_mastered": vinyl_mastered,
        "special_day_stamps": special_day_stamps,
    }


class CodexService:
    """封装数据目录与 DesktopMemory 工厂的图鉴服务门面。"""

    def __init__(self, data_dir: str | Path, memory_factory=None):
        self.data_dir = Path(data_dir)
        self._memory_factory = memory_factory or (lambda: DesktopMemory(self.data_dir))

    def _memory(self) -> DesktopMemory:
        return self._memory_factory()

    def sync_backfill(self, *, now=None) -> dict:
        return sync_codex_backfill(self.data_dir, self._memory(), now=now)

    def record_lot_draw(self, record_or_lot_id, *, day=None) -> bool:
        return record_lot_draw(self._memory(), record_or_lot_id, day=day)

    def record_solar_term_seen(self, term_key: str, *, now=None, preview: bool = False) -> bool:
        return record_solar_term_seen(self._memory(), term_key, now=now, preview=preview)

    def record_festival_visit(self, fest_key: str, *, day=None, preview: bool = False) -> bool:
        return record_festival_visit(self._memory(), fest_key, day=day, preview=preview)

    def record_gift_given(self, gift_key: str, *, day=None, event_key: str | None = None) -> bool:
        return record_gift_given(self._memory(), gift_key, day=day, event_key=event_key)

    def record_focus_milestone(self, *, day=None, rounds: int | None = None) -> int:
        return record_focus_milestone(self._memory(), day=day, rounds=rounds)

    def record_companion_milestones(self, companion_days: int, *, day=None, celebrated=()) -> int:
        return record_companion_milestones(self._memory(), companion_days, day=day, celebrated=celebrated)

    def record_glimmer_unlock(self, entry_key: str, *, day=None, now=None, meta: dict | None = None) -> bool:
        return record_glimmer_unlock(self._memory(), entry_key, day=day, now=now, meta=meta)

    def record_glimmer_night_watch(self, *, now=None, source: str = "focus") -> bool:
        return record_glimmer_night_watch(self._memory(), now=now, source=source)

    def record_special_day_stamp(
        self,
        key: str,
        title: str,
        *,
        day=None,
        meta: dict | None = None,
    ) -> bool:
        return record_special_day_stamp(self._memory(), key, title, day=day, meta=meta)

    def snapshot(self, *, volume: str | None = None) -> dict:
        return get_codex_snapshot(self._memory(), volume=volume)

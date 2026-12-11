"""Build bounded, text-only excerpts of explicitly selected desktop messages."""
from chat_history import keyword_pattern, message_local_time


CONTEXT_RADIUS = 2
TARGET_TEXT_LIMIT = 1600
NEIGHBOR_TEXT_LIMIT = 400


def _valid_seq(seq):
    return type(seq) is int and 0 < seq <= (1 << 63) - 1


def _excerpt(text, limit, keyword=""):
    if len(text) <= limit:
        return text
    pattern = keyword_pattern(keyword) if keyword else None
    match = pattern.search(text) if pattern else None
    if match is None or match.end() <= limit - 1:
        return text[:limit - 1] + "…"
    # Keep a match deep in a long message visible in the editable excerpt.
    before = min(limit // 3, max(0, limit - 2 - len(match.group())))
    start = max(1, min(match.start() - before, len(text) - limit + 1))
    if len(text) - start <= limit - 1:
        return "…" + text[start:]
    return "…" + text[start:start + limit - 2] + "…"


def build_archive_quote(rows, target, keyword=""):
    """Quote one occurrence and at most two chronological neighbours per side."""
    if not _valid_seq(target):
        return None
    unique = {}
    for seq, record in rows:
        if not _valid_seq(seq) or seq in unique or not isinstance(record, dict):
            continue
        role = record.get("role")
        text = record.get("text")
        if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip():
            continue
        stamp = message_local_time(record.get("time"))
        limit = TARGET_TEXT_LIMIT if seq == target else NEIGHBOR_TEXT_LIMIT
        unique[seq] = {"seq": seq, "role": role, "time": stamp.isoformat(timespec="seconds") if stamp else "",
                       "text": _excerpt(text.strip(), limit, keyword if seq == target else "")}
    if target not in unique:
        return None
    order = sorted(unique)
    index = order.index(target)
    selected = order[max(0, index - CONTEXT_RADIUS):index + CONTEXT_RADIUS + 1]
    return {"target": target, "messages": [unique[seq] for seq in selected]}


def normalize_archive_quote(value):
    """Validate an edited/serialized excerpt and strip unrelated transcript fields."""
    if not isinstance(value, dict):
        return None
    messages = value.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= CONTEXT_RADIUS * 2 + 1:
        return None
    rows = ((row.get("seq"), row) for row in messages if isinstance(row, dict))
    return build_archive_quote(rows, value.get("target"))


def quote_summary(value):
    quote = normalize_archive_quote(value)
    if not quote:
        return ""
    message = next(row for row in quote["messages"] if row["seq"] == quote["target"])
    day = message["time"][:10]
    who = "你" if message["role"] == "user" else "Miku"
    text = _excerpt(" ".join(message["text"].split()), 80)
    return f"引用 {day + ' · ' if day else ''}{who}：{text}"

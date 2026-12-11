"""Local wall-clock reminders for one desktop companion."""
import json
import math
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from pathlib import Path
from uuid import uuid4

from miku_core.special_days import SPECIAL_DAYS, special_day_for_date
from settings_store import atomic_write_text


MIKU_BIRTHDAY = (8, 31)
ANNUAL_SPECIAL_DAYS: dict[str, tuple[int, int]] = {
    spec.key: (spec.month, spec.day) for spec in SPECIAL_DAYS
}


@dataclass(frozen=True)
class AgendaEvent:
    id: str
    when: datetime
    text: str
    acknowledged: bool = False

    @property
    def key(self):
        # An old reminder button must not confirm a newly rescheduled event.
        return f"event:{self.id}:{self.when.isoformat(timespec='minutes')}"


@dataclass(frozen=True)
class Reminder:
    key: str
    kind: str
    text: str
    when: datetime


@dataclass(frozen=True)
class _State:
    events: tuple[AgendaEvent, ...] = ()
    birthday: tuple[int, int] | None = None
    celebrated: frozenset[str] = frozenset()


def _minute(when):
    if not isinstance(when, datetime) or when.tzinfo is not None:
        raise ValueError("请选择本地日期和时间。")
    return when.replace(second=0, microsecond=0)


def _event_text(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("请填写日程内容。")
    return text.strip()


def _birthday(month, day):
    try:
        if type(month) is not int or type(day) is not int or not 1 <= month <= 12 or not 1 <= day <= 31:
            raise ValueError
        date(2000, month, day)  # leap year, so February 29 is valid
    except ValueError:
        raise ValueError("请选择有效的生日月日。") from None
    return month, day


def _anniversary(year, birthday):
    month, day = birthday
    return date(year, month, min(day, monthrange(year, month)[1]))


def _decode(data):
    if not isinstance(data, dict) or data["version"] != 1:
        raise ValueError("unknown agenda format")
    events = []
    ids = set()
    if not isinstance(data["events"], list):
        raise ValueError("invalid events")
    for item in data["events"]:
        ident = item["id"]
        if not isinstance(ident, str) or not ident or ident in ids or type(item["acknowledged"]) is not bool:
            raise ValueError("invalid event")
        when = _minute(datetime.fromisoformat(item["when"]))
        events.append(AgendaEvent(ident, when, _event_text(item["text"]), item["acknowledged"]))
        ids.add(ident)
    birthday = data["birthday"]
    if birthday is not None:
        birthday = _birthday(*birthday)
    history = data["celebrated"]
    if not isinstance(history, list) or not all(isinstance(key, str) for key in history):
        raise ValueError("invalid birthday history")
    return _State(tuple(events), birthday, frozenset(history))


class Agenda:
    """Retains reminders until the user acknowledges them, including after a restart."""

    def __init__(self, root: Path):
        self.path = Path(root) / "agenda.json"
        self._state = _State()
        self.load_error = None
        try:
            self._state = _decode(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            # Starting the pet still works; leave the original on disk for recovery.
            self.load_error = "无法读取本地日程 agenda.json。请检查文件后重新打开桌宠。"

    @property
    def events(self):
        return sorted(self._state.events, key=lambda item: item.when)

    @property
    def birthday(self):
        return self._state.birthday

    def _save(self, state):
        if self.load_error:
            raise OSError(self.load_error)
        data = {
            "version": 1,
            "events": [{"id": event.id, "when": event.when.isoformat(timespec="minutes"),
                        "text": event.text, "acknowledged": event.acknowledged} for event in state.events],
            "birthday": state.birthday,
            "celebrated": sorted(state.celebrated),
        }
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        atomic_write_text(self.path, payload, encoding="utf-8")
        self._state = state

    def add(self, when, text):
        event = AgendaEvent(uuid4().hex, _minute(when), _event_text(text))
        self._save(replace(self._state, events=(*self._state.events, event)))
        return event

    def update(self, event_id, when, text):
        for i, old in enumerate(self._state.events):
            if old.id == event_id:
                when = _minute(when)
                updated = AgendaEvent(old.id, when, _event_text(text), old.acknowledged and when == old.when)
                if old != updated:
                    events = list(self._state.events)
                    events[i] = updated
                    self._save(replace(self._state, events=tuple(events)))
                return updated
        raise ValueError("这条日程已不存在。")

    def remove(self, event_id):
        remaining = tuple(e for e in self._state.events if e.id != event_id)
        if len(remaining) == len(self._state.events):
            return False
        self._save(replace(self._state, events=remaining))
        return True

    def set_birthday(self, month, day):
        birthday = _birthday(month, day)
        if self.birthday != birthday:
            self._save(replace(self._state, birthday=birthday))

    def clear_birthday(self):
        if self.birthday is not None:
            self._save(replace(self._state, birthday=None))

    def desktop_facts(self, now, horizon_minutes, *, assets_dir=None):
        today = now.date()
        active_special = special_day_for_date(today, assets_dir=assets_dir)
        facts = {
            "miku_birthday_today": today == _anniversary(today.year, MIKU_BIRTHDAY),
            "special_day_today": active_special.key if active_special is not None else "",
        }
        if self.load_error:
            return facts
        if self.birthday is not None:
            facts["user_birthday_today"] = today == _anniversary(today.year, self.birthday)
        minute = _minute(now)
        upcoming = (event.when for event in self._state.events
                    if not event.acknowledged and event.when >= minute)
        nearest = min(upcoming, default=None)
        minutes = max(0, math.ceil((nearest-now).total_seconds()/60)) if nearest else None
        facts["next_event_minutes"] = minutes if minutes is not None and minutes <= horizon_minutes else None
        return facts

    def due(self, now):
        if self.load_error:
            return []
        today = now.date()
        reminders = []
        for kind, birthday, message in (("user_birthday", self.birthday, "生日快乐！今天是你的生日♪"),
                                         ("miku_birthday", MIKU_BIRTHDAY, "今天是 Miku 的生日，一起庆祝吧♪")):
            if birthday is not None and today == _anniversary(today.year, birthday):
                key = f"{kind}:{today.isoformat()}"
                if key not in self._state.celebrated:
                    reminders.append(Reminder(key, kind, message, datetime.combine(today, time.min)))
        reminders.extend(Reminder(e.key, "event", e.text, e.when) for e in self._state.events
                         if not e.acknowledged and e.when <= now)
        return sorted(reminders, key=lambda reminder: reminder.when)

    def is_birthday_active(self, key: str) -> bool:
        """检查生日提醒 key 是否依然有效且尚未被确认（用于跨零点时保留展示中的生日弹窗）。"""
        if self.load_error or not isinstance(key, str):
            return False
        kind, _, stamp = key.partition(":")
        birthday = {"user_birthday": self.birthday, "miku_birthday": MIKU_BIRTHDAY}.get(kind)
        if birthday is None or key in self._state.celebrated:
            return False
        try:
            occurrence = date.fromisoformat(stamp)
        except ValueError:
            return False
        return occurrence.isoformat() == stamp and _anniversary(occurrence.year, birthday) == occurrence

    def acknowledge(self, key):
        if key.startswith("event:"):
            for i, event in enumerate(self._state.events):
                if event.key == key and not event.acknowledged:
                    events = list(self._state.events)
                    events[i] = replace(event, acknowledged=True)
                    self._save(replace(self._state, events=tuple(events)))
                    return True
            return False
        kind, _, stamp = key.partition(":")
        birthday = {"user_birthday": self.birthday, "miku_birthday": MIKU_BIRTHDAY}.get(kind)
        if birthday is None or key in self._state.celebrated:
            return False
        try:
            occurrence = date.fromisoformat(stamp)
        except ValueError:
            return False
        if occurrence.isoformat() != stamp or _anniversary(occurrence.year, birthday) != occurrence:
            return False
        self._save(replace(self._state, celebrated=self._state.celebrated | {key}))
        return True

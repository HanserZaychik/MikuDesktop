"""Coordinate the local agenda editor and one outstanding reminder at a time."""
from calendar import monthrange
from datetime import timedelta

from agenda import Agenda, MIKU_BIRTHDAY, Reminder
from miku_core.dnd_policy import (
    build_dnd_snapshot,
    is_agenda_silent_only,
    is_agenda_suppressed,
)

AGENDA_WINDOW_TITLE = "Miku · 日程与生日"


class AgendaWindows:
    def __init__(self, root, clock, pet):
        self.agenda = Agenda(root)
        self.clock = clock
        self.pet = pet
        self.editor = None
        self.popup = None
        self.preview = None
        self.notice = None
        self.last_minute = None
        self.suppressed = False
        self._snoozed = {}
        self._snoozed_notices = {}

    def windows(self):
        return tuple(w for w in (self.editor, self.popup, self.preview) if w is not None and w.isVisible())

    def open_editor(self, icon):
        if self.editor is None:
            from agenda_editor import AgendaEditor
            self.editor = AgendaEditor(self.agenda, self.clock)
            self.editor.setWindowTitle(AGENDA_WINDOW_TITLE)
            self.editor.setWindowIcon(icon)
            self.editor.changed.connect(self.refresh_due)
            self.editor.preview_requested.connect(self.show_preview)
        else:
            self.editor.setWindowTitle(AGENDA_WINDOW_TITLE)
        self.editor.refresh()
        self.editor.show()
        if self.editor.isMinimized():
            self.editor.showNormal()
        self.editor.raise_()
        self.editor.activateWindow()

    def today_events(self, day=None, *, include_acknowledged: bool = False) -> list[dict]:
        """返回当日（默认当前墙钟日期）的本地日程列表，供专注弹窗与今日陪伴小结复用。"""
        if getattr(self.agenda, "load_error", None):
            return []
        target_day = day if day is not None else self.clock().date()
        items: list[dict] = []
        for event in self.agenda.events:
            if event.when.date() != target_day:
                continue
            if not include_acknowledged and event.acknowledged:
                continue
            text = " ".join(str(event.text or "").split()).strip()
            if not text:
                continue
            items.append({
                "id": event.id,
                "time": event.when.strftime("%H:%M"),
                "when": event.when.strftime("%Y-%m-%d %H:%M"),
                "text": text,
                "acknowledged": bool(event.acknowledged),
            })
        return items

    def _controller(self):
        return getattr(self.pet, "controller", None) if self.pet is not None else None

    def refresh_due(self):
        self.last_minute = None
        self.poll(self.suppressed)

    def poll(self, suppressed):
        ctrl = self._controller()
        snap = build_dnd_snapshot(ctrl) if ctrl is not None else None
        effective_suppressed = bool(suppressed) or (snap is not None and is_agenda_suppressed(snap))
        silent_only = bool(snap is not None and is_agenda_silent_only(snap))
        self.suppressed = effective_suppressed
        if effective_suppressed:
            self.last_minute = None
            if self.popup is not None:
                self.popup.hide()
            self.close_preview()
            return
        minute = self.clock().replace(second=0, microsecond=0)
        if self.last_minute == minute:
            return
        self.last_minute = minute
        # 清理已经到期的内存暂缓记录，并保留跨零点仍待确认的生日暂缓条目。
        resumed_birthdays = []
        for key, resume_at in list(self._snoozed.items()):
            if resume_at <= minute:
                del self._snoozed[key]
                carried = self._snoozed_notices.pop(key, None)
                if carried is not None and self.agenda.is_birthday_active(key):
                    resumed_birthdays.append(carried)
        due = self.agenda.due(minute)
        due_keys = {item.key for item in due}
        for carried in resumed_birthdays:
            if carried.key not in due_keys:
                due.append(carried)
                due_keys.add(carried.key)
        active_due = [item for item in due if item.key not in self._snoozed]
        if self.popup is not None:
            keep_open = (
                self.notice in active_due
                or (
                    self.notice is not None
                    and self.notice.kind in ("user_birthday", "miku_birthday")
                    and self.notice.key not in self._snoozed
                    and self.agenda.is_birthday_active(self.notice.key)
                )
            )
            if keep_open:
                if not self.popup.isVisible():
                    if silent_only:
                        self.popup._bell_played = True
                        self.popup.setProperty("miku_silent_focus", True)
                    self.popup.show_for_pet(self.pet)
                return
            self.close_popup()
        if active_due:
            from agenda_reminder import ReminderPopup
            self.close_preview()
            self.notice = active_due[0]
            rig = getattr(self.pet, "base_renderer", None)
            popup = self.popup = ReminderPopup(self.notice, rig=rig)
            if silent_only:
                popup._bell_played = True
                popup.setProperty("miku_silent_focus", True)
            popup.acknowledged.connect(lambda: self.confirm(popup))
            popup.snooze_requested.connect(lambda _key, mins, p=popup: self.snooze(p, mins))
            popup.show_for_pet(self.pet)

    def snooze(self, popup, minutes=5):
        """将当前提醒在内存中暂缓指定分钟数（默认 5 分钟）后重新弹出。"""
        if popup is not self.popup or self.notice is None:
            return
        delay = max(1, int(minutes))
        base = self.clock().replace(second=0, microsecond=0)
        self._snoozed[self.notice.key] = base + timedelta(minutes=delay)
        if self.notice.kind in ("user_birthday", "miku_birthday"):
            self._snoozed_notices[self.notice.key] = self.notice
        self.close_popup()
        self.refresh_due()

    def confirm(self, popup):
        if popup is not self.popup:
            return
        key = self.notice.key
        try:
            self.agenda.acknowledge(key)
        except OSError:
            popup.show_error("暂时无法保存确认记录。请检查日程文件是否可写，再点一次「知道啦」。")
            return
        self._snoozed.pop(key, None)
        self._snoozed_notices.pop(key, None)
        self.close_popup()
        if self.editor is not None:
            self.editor.refresh()
        self.refresh_due()

    def close_popup(self):
        if self.popup is not None:
            self.popup.hide()
            self.popup.deleteLater()
            self.popup = None
            self.notice = None

    def close_preview(self):
        if self.preview is not None:
            self.preview.hide()
            self.preview.deleteLater()
            self.preview = None

    def show_preview(self, kind):
        from agenda_reminder import ReminderPopup
        samples = {"event": "去窗边看看今天的晚霞", "user_birthday": "生日快乐！今天的蛋糕是为你准备的♪",
                   "miku_birthday": "今天是我的生日！这首歌唱给陪着我的你♪"}
        if kind not in samples:
            return
        self.close_preview()
        when = self.clock()
        birthday = {"miku_birthday": MIKU_BIRTHDAY, "user_birthday": self.agenda.birthday}.get(kind)
        if birthday is not None:
            month, day = birthday
            when = when.replace(month=month, day=min(day, monthrange(when.year, month)[1]))
        rig = getattr(self.pet, "base_renderer", None)
        preview = self.preview = ReminderPopup(Reminder("preview", kind, samples[kind], when), rig=rig)
        preview.acknowledged.connect(lambda: self.close_preview() if self.preview is preview else None)
        preview.snooze_requested.connect(lambda _k, _m, p=preview: self.close_preview() if self.preview is p else None)
        preview.show_for_pet(self.editor if self.popup is not None and self.editor is not None else self.pet)

    def shutdown(self):
        self.close_preview()
        self.close_popup()
        if self.editor is not None:
            self.editor.hide()
            self.editor.deleteLater()
            self.editor = None

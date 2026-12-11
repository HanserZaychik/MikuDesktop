"""Coordinate calendar-day gifts with the pet's existing actions and sleep cycle."""
from datetime import date
import json
import time

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QToolTip

from christmas_stocking import paint_stocking, stocking_hit
from comfort import FESTIVAL_GIFTS, GIFT_NAMES
from festival_calendar import festival_on
from halloween_interaction import HalloweenVisit


MENU_LABELS = {
    **{festival: GIFT_NAMES[gift] for festival, gift in FESTIVAL_GIFTS.items()},
    "halloween": GIFT_NAMES["gift_halloween_candy"],
    "christmas": "圣诞礼物",
}
GIFT_REPLIES = {
    "new_year": "给我的压岁钱？那我收好啦。新年快乐！",
    "lantern_festival": "这碗元宵好香呀。我尝一颗，剩下的一起吃，好不好？",
    "dragon_boat": "粽叶好香呀……你也来尝一口？",
    "mid_autumn": "月饼掰开正好两半。喏，这半给你！",
}


class FestivalInteractions:
    def __init__(self, controller):
        self.c = controller
        self.pet = controller.pet
        self.day = None
        self.key = ""
        self.special_day_key = ""
        self.action = None
        self.inserted_at = None
        self.thanks_retry = 0.
        self.record = {}
        try:
            saved = json.loads((controller.store.root / "festival_visits.json").read_text("utf-8"))
            if isinstance(saved, dict):
                self.record = {k: saved[k] for k in ("halloween", "stocking", "thanked")
                               if isinstance(saved.get(k), str)}
        except (OSError, ValueError):
            pass
        self.halloween = HalloweenVisit(self.pet, eligible=self.can_play_halloween,
            give_candy=self.give_halloween_candy,
            avoid=(self.pet.bubble, controller.mini_player, controller.term_inscription))
        self.halloween.invited.connect(lambda: self.pet.perform_action("curious"))
        self.halloween.resolved.connect(self.halloween_resolved)
        controller.menu.aboutToShow.connect(self.refresh_menu)
        controller.gift_menu.aboutToShow.connect(self.refresh_menu)

    def save(self, **change):
        record = {**self.record, **change}
        try:
            self.c.store.write("festival_visits.json", record)
        except OSError:
            self.c.panel.status.setText("节日记录暂时无法保存。请稍后再试。")
            return False
        self.record = record
        return True

    def resolve_special_day(self, wall=None, *, assets_dir=None) -> str:
        """探测指定自然日是否存在已就绪的年度纪念日（缺素材时静默返回空串）。"""
        from festival_calendar import special_day_on

        target_wall = self.c.local_now() if wall is None else wall
        if assets_dir is None:
            pet_pipe = getattr(self.pet, "skin_pipeline", None)
            assets_dir = getattr(pet_pipe, "assets_dir", None)
        return special_day_on(target_wall, assets_dir=assets_dir)

    def sync_special_day(self, wall=None, *, assets_dir=None) -> str:
        """同步缓存当前自然日激活的纪念日键（无就绪素材时保持空串且零界面占位）。"""
        self.special_day_key = self.resolve_special_day(wall, assets_dir=assets_dir)
        return self.special_day_key

    def is_special_day_active(self, key: str = "") -> bool:
        """查询当前是否存在已激活纪念日（指定 key 时精确匹配）。"""
        if not self.special_day_key:
            return False
        return (self.special_day_key == key) if key else True

    def set_day(self, day, key):
        if day == self.day:
            return
        self.halloween.cancel()
        self.day, self.key, self.inserted_at = day, key, None
        self.special_day_key = self.resolve_special_day(day)
        if self.action is not None:
            self.c.gift_menu.removeAction(self.action)
            self.action.deleteLater()
            self.action = None
        if key:
            self.action = QAction(MENU_LABELS[key], self.c.gift_menu)
            self.action.triggered.connect(lambda checked=False: self.activate(day, key))
            self.c.gift_menu.addAction(self.action)
        self.update_action()
        self.pet.update()

    def refresh_menu(self):
        self.c.sync_festival()
        self.update_action()

    def present(self):
        return (self.pet.isVisible() and not self.c.closing and not self.c.manual_hidden
                and not self.c.speech_suppressed)

    def hands_free(self):
        return (self.present() and self.c.active_mode == "normal" and not self.pet.dragging
                and self.pet.comfort.kind not in GIFT_NAMES)

    def can_play_halloween(self):
        return (self.key == "halloween" and self.day == self.c.local_now().date()
                and self.hands_free() and not self.c.paused)

    def _record_codex_festival(self, key: str, day):
        """仅在真实岁时节日互动时实时点亮花间图鉴对应节日，绝不修改 festival_visits.json。"""
        recorder = getattr(getattr(self.c, "shell", None), "record_codex_festival", None)
        if callable(recorder) and key:
            recorder(key, day=day, preview=False)

    def give_halloween_candy(self):
        if self.can_play_halloween() and self.pet.receive_comfort("gift_halloween_candy"):
            self._record_codex_festival("halloween", self.day)
            return True
        return False

    def stocking_visible(self):
        return self.key == "christmas" and self.c.active_mode == "sleep" and not self.c.transition_kind

    def stocking_filled(self):
        return self.day is not None and self.record.get("stocking") == self.day.isoformat()

    def update_action(self):
        ordinary = self.hands_free()
        for action in self.c.ordinary_gift_actions:
            action.setEnabled(ordinary)
        bedside = self.stocking_visible() and self.present()
        self.c.gift_menu.setEnabled(ordinary or bedside)
        if self.action is not None:
            enabled = ordinary
            if self.key == "christmas":
                enabled = bedside and not self.stocking_filled()
            elif self.key == "halloween":
                enabled = self.can_play_halloween()
            self.action.setEnabled(enabled)

    def activate(self, day, key):
        # A menu may still be open at midnight, or its signal may be queued.
        if self.c.local_now().date() != day or key != self.key or key != festival_on(day):
            self.refresh_menu()
            return False
        if key == "christmas":
            return self.fill_stocking()
        if key == "halloween":
            return self.halloween.offer_candy(day.isoformat())
        if self.hands_free() and self.pet.receive_comfort(FESTIVAL_GIFTS[key]):
            self._record_codex_festival(key, day)
            if not self.c.delivery.active and not self.c.bridge.busy:
                self.pet.bubble.say(GIFT_REPLIES[key], 5, animate_mouth=False)
            self.update_action()
            return True
        return False

    def halloween_resolved(self, day, outcome):
        if self.key == "halloween" and day == self.c.local_now().date().isoformat():
            self.save(halloween=day)
            self._record_codex_festival("halloween", day)
            if outcome in ("declined", "timeout"):
                self.pet.perform_action("hop")
                self.c.desktop_state.note("halloween_prank", time.monotonic())

    def draw_stocking(self, painter):
        if self.stocking_visible():
            now = time.monotonic()
            age = None if self.inserted_at is None or self.c.paused else now - self.inserted_at
            paint_stocking(painter, self.pet.width(), self.c.activity_elapsed(now),
                           filled=self.stocking_filled(), gift_age=age)

    def at_stocking(self, point):
        return self.stocking_visible() and stocking_hit(self.pet.width(), point)

    def fill_stocking(self):
        if (not self.stocking_visible() or not self.present() or self.stocking_filled()
                or self.c.local_now().date() != self.day):
            return False
        if not self.save(stocking=self.day.isoformat()):
            QToolTip.showText(self.pet.frameGeometry().center(), "礼物还在你手里，稍后再试试。", self.pet)
            return False
        self._record_codex_festival("christmas", self.day)
        now = time.monotonic()
        self.inserted_at = now
        scheduler = getattr(self.pet, "frame_scheduler", None)
        if scheduler is not None:
            scheduler.boost(getattr(self.pet, "timer", None), now)
        self.pet.update()
        self.update_action()
        return True

    def tick(self, wall):
        day = self.day.isoformat() if self.key == "halloween" else ""
        if day:
            auto = (self.c.store.settings["proactive"] and not self.c.engine.is_quiet_hour(wall.hour)
                    and not self.c.panel.isVisible() and not self.c.menu.isVisible()
                    and not self.pet.bubble.isVisible() and not self.c.bridge.busy
                    and not self.c.delivery.active and self.c.agenda_windows.popup is None
                    and self.c.last_idle < 600)
            self.halloween.tick(day, available=self.can_play_halloween(), automatic=auto,
                                completed=self.record.get("halloween") == day)
        self.update_action()
        gift_day = self.record.get("stocking")
        if (not gift_day or gift_day == self.record.get("thanked") or not self.hands_free()
                or self.c.paused or self.pet.bubble.isVisible() or self.c.bridge.busy
                or self.c.delivery.active or self.c.panel.isVisible()
                or time.monotonic() < self.thanks_retry):
            return
        try:
            age = (wall.date() - date.fromisoformat(gift_day)).days
        except ValueError:
            return
        if 0 <= age <= 1:
            self.thanks_retry = time.monotonic() + 30.
            if self.save(thanked=gift_day):
                self._record_codex_festival("christmas", gift_day)
                self.pet.bubble.say("早呀！袜子鼓鼓的……原来是你放的礼物。谢谢你！", 8)
                self.c.desktop_state.note("stocking_gift", time.monotonic())

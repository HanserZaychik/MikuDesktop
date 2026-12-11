# -*- coding: utf-8 -*-
"""专注番茄钟、白噪音混音浮层/预设与专注完成待办回流协调 Mixin。"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QSystemTrayIcon

from ambient_sound import AMBIENT_LABELS, normalize_ambient_mix, normalize_ambient_presets
from miku_core.dnd_policy import is_audio_suppressed, is_focus_notice_suppressed
from miku_core.runtime_log import log_exception_throttled
from settings_store import AMBIENT_MODES
from skin_manifest import pet_skin_key

if TYPE_CHECKING:
    from collections.abc import Callable

    from miku_core.dnd_policy import DndSnapshot


class SceneFocusAmbientMixin:
    """封装番茄钟状态联动、白噪音多轨混音/浮层预设与专注待办回流逻辑。"""

    if TYPE_CHECKING:
        controller: Any
        focus_ambient_popover: Any
        _last_nonzero_ambient_mode: str
        _custom_ambient_store: Any
        _rotate_random_next_sync: bool

        def _settings(self) -> dict[str, Any]: ...
        def _store(self) -> Any: ...
        def _pet(self) -> Any: ...
        def _panel(self) -> Any: ...
        def _shell(self) -> Any: ...
        def _ambient_sound(self) -> Any: ...
        def _agenda_windows(self) -> Any: ...
        def _focus_mini_bar(self) -> Any: ...
        def _focus_popover(self) -> Any: ...
        def _is_closing(self) -> bool: ...
        def _dnd_snapshot(self, *, now_mono: float | None = None) -> DndSnapshot: ...
        def _is_interaction_blocked(self) -> bool: ...
        @staticmethod
        def _pet_bubble(pet: Any) -> Any: ...
        def _play_ui_sfx(self, kind: str) -> bool: ...
        def _voice_event_fn(self) -> Callable[..., Any] | None: ...
        def _set_panel_status(self, text: str) -> None: ...
        def _show_desktop_toast(self, text: str, *, duration_ms: int = 3600) -> None: ...
        def _dispatch_sync_focus_ambient(self) -> None: ...
        def _save_settings(self) -> None: ...
        def _refresh_panel_journal(self, panel: Any = None, *, require_visible: bool = False) -> None: ...

    def sync_focus_mini_bar(self) -> None:
        c = self.controller
        if c.focus_mini_bar is None:
            return
        show = (
            not c.closing
            and c.active_mode == "focus"
            and c.pet.isVisible()
            and not c.manual_hidden
            and not c.speech_suppressed
        )
        if show:
            if not c.focus_mini_bar.isVisible():
                c.focus_mini_bar.present()
            else:
                c.focus_mini_bar.refresh()
        elif c.focus_mini_bar.isVisible():
            c.focus_mini_bar.hide()
            self.hide_focus_ambient_popover()

    def hide_focus_ambient_popover(self) -> None:
        pop = self._focus_popover()
        if pop is not None and pop.isVisible():
            pop.hide()

    def _get_custom_ambient_store(self) -> Any:
        store = self._store()
        root = getattr(store, "root", None) if store is not None else None
        if root is None:
            return None
        from miku_audio.custom_ambient import CustomAmbientStore

        cached = self._custom_ambient_store
        if cached is not None and cached.data_dir == root:
            return cached
        cached = CustomAmbientStore(root)
        self._custom_ambient_store = cached
        return cached

    def _merged_ambient_mix(self) -> dict[str, int]:
        settings = self._settings()
        base = normalize_ambient_mix(settings.get("focus_ambient_mix"))
        custom_store = self._get_custom_ambient_store()
        if custom_store is not None and custom_store.has_index():
            for ck, cv in custom_store.mix_weights().items():
                base[ck] = cv
        return base

    def _collect_today_agenda_items(
        self,
        *,
        day: Any = None,
        include_acknowledged: bool = False,
    ) -> list[dict[str, Any]]:
        agenda_win = self._agenda_windows()
        if agenda_win is None:
            return []
        target_day = self.controller.local_now().date() if day is None else day
        today_fn = getattr(agenda_win, "today_events", None)
        if callable(today_fn):
            try:
                raw_items: Any = (
                    today_fn(day=target_day, include_acknowledged=True)
                    if include_acknowledged
                    else today_fn(day=target_day)
                )
                return list(raw_items)
            except Exception as exc:
                log_exception_throttled(
                    "scene",
                    "collect_today_agenda",
                    exc,
                    context="agenda_windows.today_events()",
                )
                return []
        agenda = getattr(agenda_win, "agenda", None)
        if agenda is None or agenda.load_error:
            return []
        items: list[dict[str, Any]] = []
        for ev in agenda.events:
            if not include_acknowledged and ev.acknowledged:
                continue
            if ev.when.date() == target_day and ev.text.strip():
                item: dict[str, Any] = {
                    "time": ev.when.strftime("%H:%M"),
                    "text": " ".join(ev.text.split()).strip(),
                }
                if not include_acknowledged:
                    item["id"] = ev.id
                items.append(item)
        return items

    def _sync_focus_ambient_popover(self) -> None:
        pop = self._focus_popover()
        if pop is None:
            return
        settings = self._settings()
        mode = str(settings.get("focus_ambient", "off") or "off")
        vol = int(settings.get("focus_ambient_volume", 35))
        mix = settings.get("focus_ambient_mix")
        presets = settings.get("focus_ambient_presets")
        theme_key = pet_skin_key(self._pet())
        custom_tracks: list[tuple[str, int]] = []
        custom_store = self._get_custom_ambient_store()
        if custom_store is not None and custom_store.has_index():
            custom_tracks = [
                (item["name"], int(item.get("volume", 0)))
                for item in custom_store.list_tracks()
                if int(item.get("volume", 0)) > 0
            ]
        try:
            pop.sync_state(
                mode,
                vol,
                mix=mix,
                presets=presets,
                theme_key=theme_key,
                custom_tracks=custom_tracks,
            )
        except TypeError:
            pop.sync_state(mode, vol, mix=mix, presets=presets, theme_key=theme_key)

    def _on_popover_toggle_mute(self) -> None:
        c = self.controller
        settings = self._settings()
        cur_mode = str(settings.get("focus_ambient", "off") or "off")
        cur_vol = int(settings.get("focus_ambient_volume", 35))
        if cur_mode != "off" and cur_vol > 0:
            self._last_nonzero_ambient_mode = cur_mode
            c.set_focus_ambient("off", cur_vol)
        else:
            restore_mode = (
                self._last_nonzero_ambient_mode
                if self._last_nonzero_ambient_mode in AMBIENT_MODES
                and self._last_nonzero_ambient_mode != "off"
                else "mixer"
            )
            c.set_focus_ambient(restore_mode, cur_vol if cur_vol > 0 else 35)
        self._sync_focus_ambient_popover()

    def _on_popover_preset_selected(self, _index: int, mix: dict[str, Any]) -> None:
        c = self.controller
        settings = self._settings()
        cur_vol = int(settings.get("focus_ambient_volume", 35))
        self.set_focus_ambient_mix(mix)
        c.set_focus_ambient("mixer", cur_vol if cur_vol > 0 else 35)
        self._sync_focus_dialog_mix(
            c.focus_dialog,
            c.store.settings.get("focus_ambient_mix"),
            c.store.settings.get("focus_ambient_presets"),
        )
        self._sync_focus_ambient_popover()

    def _on_popover_volume_changed(self, volume: int) -> None:
        c = self.controller
        vol = max(0, min(100, int(volume)))
        mode = str(c.store.settings.get("focus_ambient", "off") or "off")
        c.set_focus_ambient(mode, vol)
        self._sync_focus_ambient_popover()

    def _on_popover_open_mixer(self) -> None:
        c = self.controller
        self.hide_focus_ambient_popover()
        opener = getattr(c, "focus", None)
        if callable(opener):
            opener()
        else:
            self.open_focus_dialog()
        dlg = c.focus_dialog
        if dlg is not None:
            dlg.set_mixer_expanded(True)

    def toggle_focus_ambient_popover(self) -> Any:
        """切换专注悬浮条旁的无焦点白噪音速调微面板（重复点击自动收起）。"""
        c = self.controller
        if self._is_closing():
            return None
        pop = self._focus_popover()
        if pop is not None and pop.isVisible():
            pop.hide()
            return pop
        if pop is None:
            from miku_ui.focus_ambient_popover import FocusAmbientPopover

            pop = FocusAmbientPopover(theme_key=pet_skin_key(self._pet()))
            pop.toggle_mute_requested.connect(self._on_popover_toggle_mute)
            pop.preset_selected.connect(self._on_popover_preset_selected)
            pop.volume_changed.connect(self._on_popover_volume_changed)
            pop.open_mixer_requested.connect(self._on_popover_open_mixer)
            self.focus_ambient_popover = pop
            c.focus_ambient_popover = pop
        bar = self._focus_mini_bar()
        if bar is not None:
            bar._ambient_popover = pop
        self._sync_focus_ambient_popover()
        anchor = bar.ambient_button if bar is not None else None
        pop.present_near(anchor or bar)
        return pop

    def _sync_focus_mini_bar_ambient(self, mode: str, *, active: bool | None = None) -> None:
        bar = self._focus_mini_bar()
        if bar is None:
            return
        summary = ""
        amb = self._ambient_sound()
        if active is None or active:
            summary_fn = getattr(amb, "active_tracks_summary", None) if amb is not None else None
            if callable(summary_fn):
                summary = str(summary_fn() or "")
        try:
            bar.set_ambient_mode(mode, summary=summary)
        except TypeError:
            bar.set_ambient_mode(mode)

    def sync_focus_ambient(self) -> None:
        """同步专注白噪音：支持全屏保活、多轨混音配比与随机氛围跨轮次柔和轮换。"""
        c = self.controller
        snap = self._dnd_snapshot()
        keep_in_fullscreen = bool(c.store.settings.get("ambient_keep_in_fullscreen", True))
        blocked_by_lock = bool(c.locked_suppressed)
        blocked_by_dnd = bool(
            snap.meeting_dnd_active
            or snap.temp_dnd_active
            or snap.system_quiet_active
            or (snap.other_monitor_quiet_active and not keep_in_fullscreen)
        )
        blocked_by_fullscreen = bool(c.speech_suppressed and not keep_in_fullscreen)
        visible_ok = c.pet.isVisible() or (keep_in_fullscreen and c.speech_suppressed and not blocked_by_lock)
        playing = (
            not c.closing
            and c.active_mode == "focus"
            and c.pomodoro.phase == "focus"
            and c.pomodoro.running
            and not c.pomodoro.waiting
            and not c.manual_hidden
            and not blocked_by_lock
            and not blocked_by_dnd
            and not blocked_by_fullscreen
            and visible_ok
        )
        mode = c.store.settings.get("focus_ambient", "off")
        vol = c.store.settings.get("focus_ambient_volume", 35)
        mix = self._merged_ambient_mix()
        was_playing_random = getattr(c.ambient_sound, "playing_kind", "") == "random"
        try:
            c.ambient_sound.sync(
                playing,
                mode,
                vol,
                c.ambience.effect(),
                mix=mix,
            )
        except TypeError as exc:
            if "mix" not in str(exc):
                raise
            c.ambient_sound.sync(
                playing,
                mode,
                vol,
                c.ambience.effect(),
            )
        if self._rotate_random_next_sync and playing:
            self._rotate_random_next_sync = False
            if mode == "random" and was_playing_random:
                rotate_fn = getattr(c.ambient_sound, "rotate_random", None)
                if callable(rotate_fn):
                    rotate_fn(crossfade=True)
        self._sync_focus_mini_bar_ambient(mode, active=playing)

    def _on_custom_ambient_changed(self) -> None:
        amb = self._ambient_sound()
        if amb is not None:
            amb.reload_custom_tracks()
        self._dispatch_sync_focus_ambient()
        self._sync_focus_ambient_popover()

    @staticmethod
    def _sync_focus_dialog_mix(dialog: Any, mix: Any, presets: Any) -> None:
        if dialog is not None:
            dialog.set_ambient_mix(mix, presets)

    @staticmethod
    def _reload_focus_todo_section(dialog: Any, day: Any = None) -> None:
        if dialog is None:
            return
        todo_sec = dialog.todo_section
        if todo_sec is not None:
            if day is None:
                todo_sec.reload_day()
            else:
                todo_sec.reload_day(day)

    def open_focus_dialog(self) -> None:
        c = self.controller
        if c.closing:
            return
        today_agenda = self._collect_today_agenda_items()
        custom_store = self._get_custom_ambient_store()
        if c.focus_dialog is None:
            from focus_timer import FocusDialog
            from focus_todo import FocusTodoStore

            c.focus_dialog = FocusDialog(
                c.pomodoro,
                ambient_mode=c.store.settings.get("focus_ambient", "off"),
                ambient_volume=c.store.settings.get("focus_ambient_volume", 35),
                ambient_mix=self._merged_ambient_mix(),
                ambient_presets=c.store.settings.get("focus_ambient_presets"),
                todo_store=FocusTodoStore(c.store.root),
                day_provider=lambda: c.local_now().date(),
                today_agenda=today_agenda,
                custom_ambient_manager=custom_store,
            )
            c.focus_dialog.ambient_changed.connect(c.set_focus_ambient)
            c.focus_dialog.ambient_mix_changed.connect(self.set_focus_ambient_mix)
            c.focus_dialog.ambient_presets_changed.connect(self.set_focus_ambient_presets)
            if hasattr(c.focus_dialog, "custom_ambient_changed"):
                c.focus_dialog.custom_ambient_changed.connect(self._on_custom_ambient_changed)
            c.focus_dialog.todo_completed.connect(self.on_focus_todo_completed)
        else:
            c.focus_dialog.sync_ambient_controls(
                c.store.settings.get("focus_ambient", "off"),
                c.store.settings.get("focus_ambient_volume", 35),
            )
            self._sync_focus_dialog_mix(
                c.focus_dialog,
                self._merged_ambient_mix(),
                c.store.settings.get("focus_ambient_presets"),
            )
            c.focus_dialog.set_today_agenda(today_agenda)
            c.focus_dialog.set_custom_ambient_manager(custom_store)
            self._reload_focus_todo_section(c.focus_dialog)
        c.focus_dialog.present()

    def on_focus_todo_completed(self, text: str) -> None:
        """专注待办勾选完成时播放微音效、触发桌宠欢呼/专注桌面提示并联动刷新手账热力图。"""
        c = self.controller
        if self._is_closing():
            return
        clean = " ".join(str(text or "").split()).strip()
        short = (clean[:16] + "…") if len(clean) > 16 else (clean or "小目标")

        self._play_ui_sfx("gift_ding")
        self._set_panel_status(f"完成今日小目标：「{short}」♪")

        pet = self._pet()
        if pet is not None and not self._is_interaction_blocked() and bool(pet.isVisible()):
            if c.active_mode == "normal":
                pet.perform_action("hop", manual=True)
                bubble = self._pet_bubble(pet)
                if bubble is not None:
                    bubble.say(f"太棒啦！「{short}」搞定咯，拍手欢呼~♪", 4.5)
            elif c.active_mode == "focus":
                sched = pet.frame_scheduler
                timer = pet.timer
                if sched is not None and timer is not None:
                    sched.boost(timer)
                pet.update()
                self._show_desktop_toast(f"完成了「{short}」♪ 进展很稳呢！", duration_ms=3600)

        self._refresh_panel_journal(require_visible=True)

    @staticmethod
    def _set_panel_spin_silent(panel: Any, attr: str, value: int) -> None:
        widget = getattr(panel, attr, None)
        if widget is None:
            return
        widget.blockSignals(True)
        try:
            widget.setValue(value)
        finally:
            widget.blockSignals(False)

    def _sync_panel_focus_durations(
        self,
        focus_minutes: int,
        short_break_minutes: int,
        long_break_minutes: int,
    ) -> None:
        panel = self._panel()
        if panel is None:
            return
        self._set_panel_spin_silent(panel, "focus_minutes", int(focus_minutes))
        self._set_panel_spin_silent(panel, "short_break_minutes", int(short_break_minutes))
        self._set_panel_spin_silent(panel, "long_break_minutes", int(long_break_minutes))

    def _sync_panel_focus_ambient(self, mode: str, volume: int) -> None:
        panel = self._panel()
        if panel is None:
            return
        combo = getattr(panel, "focus_ambient", None)
        if combo is not None:
            idx = combo.findData(mode)
            if idx >= 0 and combo.currentIndex() != idx:
                combo.blockSignals(True)
                try:
                    combo.setCurrentIndex(idx)
                finally:
                    combo.blockSignals(False)
        self._set_panel_spin_silent(panel, "focus_ambient_volume", int(volume))
        self._set_panel_spin_silent(panel, "focus_ambient_volume_slider", int(volume))

    def save_focus_settings(
        self,
        focus_minutes: int,
        short_break_minutes: int,
        long_break_minutes: int,
    ) -> None:
        c = self.controller
        s = c.store.settings
        updated = {
            "focus_minutes": focus_minutes,
            "short_break_minutes": short_break_minutes,
            "long_break_minutes": long_break_minutes,
        }
        if any(s.get(k) != v for k, v in updated.items()):
            s.update(updated)
            c.save_settings_safe()
        self._sync_panel_focus_durations(focus_minutes, short_break_minutes, long_break_minutes)

    def set_focus_ambient(self, mode: str, volume: int) -> None:
        c = self.controller
        if mode not in AMBIENT_MODES:
            return
        vol = max(0, min(100, int(volume)))
        c.store.settings["focus_ambient"] = mode
        c.store.settings["focus_ambient_volume"] = vol
        c.save_settings_safe()
        self._sync_panel_focus_ambient(mode, vol)
        if c.focus_dialog is not None:
            c.focus_dialog.sync_ambient_controls(mode, vol)
        c.sync_focus_ambient()
        self._sync_focus_mini_bar_ambient(mode)
        self._sync_focus_ambient_popover()

    def set_focus_ambient_mix(self, mix: Any) -> None:
        """保存多轨白噪音配比（含自定义本地轨权重持久化）并热同步当前专注播放。"""
        c = self.controller
        normalized = normalize_ambient_mix(mix)
        c.store.settings["focus_ambient_mix"] = normalized
        if isinstance(mix, dict):
            custom_store = self._get_custom_ambient_store()
            if custom_store is not None and custom_store.has_index():
                custom_store.set_mix_weights(mix)
        self._save_settings()
        self._dispatch_sync_focus_ambient()
        self._sync_focus_ambient_popover()

    def set_focus_ambient_presets(self, presets: Any) -> None:
        """持久化保存用户调整后的多轨白噪音配方列表。"""
        c = self.controller
        normalized = normalize_ambient_presets(presets)
        c.store.settings["focus_ambient_presets"] = normalized
        self._save_settings()

    def cycle_focus_ambient(self) -> None:
        c = self.controller
        current = c.store.settings.get("focus_ambient", "off")
        idx = AMBIENT_MODES.index(current) if current in AMBIENT_MODES else 0
        next_mode = AMBIENT_MODES[(idx + 1) % len(AMBIENT_MODES)]
        vol = c.store.settings.get("focus_ambient_volume", 35)
        c.set_focus_ambient(next_mode, vol if vol > 0 else 35)
        c.panel.status.setText(f"专注白噪音已切换为：{AMBIENT_LABELS[next_mode]}。")

    def record_focus_completion(self, minutes: int, label: str) -> None:
        c = self.controller
        now = time.monotonic()
        wall = c.local_now()
        today = wall.date()
        done_todos = 0
        try:
            from focus_todo import FocusTodoStore

            done_todos, _ = FocusTodoStore(c.store.root).today_summary(today)
        except Exception as exc:
            log_exception_throttled(
                "scene",
                "focus_todo_summary",
                exc,
                context="FocusTodoStore.today_summary()",
            )
            done_todos = 0
        note = f"刚完成了 {minutes} 分钟专注读书" + (f"（{label}）" if label else "")
        if done_todos > 0:
            note += f"，今日已完成 {done_todos} 项小目标"
        c.recent_focus_at = now
        c.recent_focus_note = note
        c.desktop_state.note("focus_done", now)
        try:
            c.journal_tracker.record_focus(today, minutes, label, completed_at=wall)
        except TypeError:
            c.journal_tracker.record_focus(today, minutes, label)
        shell = self._shell()
        record_codex_focus = getattr(shell, "record_codex_focus", None) if shell is not None else None
        if callable(record_codex_focus):
            try:
                record_codex_focus(day=today, now=wall)
            except TypeError:
                record_codex_focus(day=today)

    def focus_changed(self) -> None:
        c = self.controller
        state = c.pomodoro.phase, c.pomodoro.paused, c.pomodoro.waiting
        if c.closing or state == c._focus_state:
            return
        previous_mode = c.active_mode
        old_phase = c._focus_state[0]
        if state[0] == "focus" and old_phase != "focus":
            # 显式开启的新一轮专注可临时借用睡眠场景，不改写已持久化的入睡或晨起决策。
            c.focus_over_sleep = previous_mode == "sleep" and not c.transition_kind
            c.switch_from_focus_to_song = False
            self._rotate_random_next_sync = True
        elif c.focus_over_sleep and (state[0] != "focus" or c.pomodoro.waiting):
            c.focus_notice_in_sleep = c.pomodoro.waiting
            c.focus_over_sleep = False
        c._focus_state = state
        if not c.pomodoro.waiting:
            c.focus_notice = ""
            c.focus_notice_in_sleep = False
        if previous_mode != c.active_mode:
            c.reset_scene(previous_mode, False)
        elif c.active_mode == "focus":
            c.pet.rendered = QImage()
            c.pet.update()
            c.sync_activity()

    def focus_elapsed(self, phase: str) -> None:
        c = self.controller
        c.focus_notice = (
            "这轮专注结束了，起来活动一下吧。"
            if phase == "focus"
            else "休息结束啦，准备好就开始下一轮。"
        )
        c.show_focus_notice()

    def show_focus_notice(self) -> None:
        c = self.controller
        snap = self._dnd_snapshot()
        if (
            c.focus_notice
            and not c.closing
            and (c.active_mode == "focus" or c.focus_notice_in_sleep)
            and not is_focus_notice_suppressed(snap)
        ):
            was_sleep_notice = c.focus_notice_in_sleep and c.active_mode == "sleep"
            notice_text = c.focus_notice
            is_focus_done = "专注" in notice_text
            c.tray.showMessage("Miku · 番茄钟", notice_text, QSystemTrayIcon.MessageIcon.Information, 8000)
            c.panel.status.setText(notice_text)
            audio_ok = not is_audio_suppressed(snap)
            sfx_played = self._play_ui_sfx("pomodoro_chime") if audio_ok else False
            if audio_ok and not was_sleep_notice:
                play_ev = self._voice_event_fn()
                if play_ev is not None:
                    voice_cat = "pomodoro_focus_done" if is_focus_done else "pomodoro_break_done"
                    if sfx_played:

                        def _deliver_focus_voice() -> None:
                            if not self._is_closing():
                                play_ev(voice_cat, allow_in_focus=True)

                        try:
                            timer_owner: Any = c
                            if isinstance(timer_owner, QObject):
                                QTimer.singleShot(140, timer_owner, _deliver_focus_voice)
                            else:
                                QTimer.singleShot(140, _deliver_focus_voice)
                        except TypeError:
                            QTimer.singleShot(140, _deliver_focus_voice)
                    else:
                        play_ev(voice_cat, allow_in_focus=True)
            c.focus_notice = ""
            c.focus_notice_in_sleep = False
            if was_sleep_notice and c.pomodoro.waiting:
                # 睡前借床完成的番茄钟在通知已送达后收尾归零，避免次日 08:00 起床时被误劫持进专注模式。
                c.pomodoro.stop()
            elif not c.paused and c.pet.isVisible():
                encourage = (
                    "辛苦啦，Master！这轮专注完成了，起来伸个懒腰吧♪"
                    if is_focus_done
                    else "休息充电完毕～准备好就开始下一轮吧♪"
                )
                if c.active_mode == "normal":
                    c.pet.perform_action("stretch" if is_focus_done else "hop", manual=True)
                    c.pet.bubble.say(encourage, 6)
                else:
                    c.pet.frame_scheduler.boost(c.pet.timer)
                    c.pet.update()
                    self._show_desktop_toast(encourage, duration_ms=5000)

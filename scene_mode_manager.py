"""模式切换（normal/sing/sleep/focus）、睡眠调度决策、午夜番茄钟收口与专注白噪音全屏解耦协调。"""
from __future__ import annotations

from datetime import datetime
import time
from typing import TYPE_CHECKING

import app_paths
from miku_core.contracts import controller_settings
from miku_core.controller_state import init_controller_runtime_state
from miku_core.dnd_policy import (
    DndSnapshot,
    build_dnd_snapshot,
    format_temp_dnd_label,
    is_agenda_suppressed,
    is_audio_suppressed,
    is_bubble_suppressed,
)
from miku_core.runtime_log import log_exception_throttled
from miku_ui.scene_chat_actions import SceneChatActionsMixin
from miku_ui.scene_focus_ambient import SceneFocusAmbientMixin
import native
from settings_store import MODES
from skin_manifest import get_skin_spec, pet_skin_key
from sleep_schedule import SleepDecision, in_sleep_hours, reconcile_sleep
from sleep_transition import BEDTIME_SECONDS, WAKE_SECONDS

if TYPE_CHECKING:
    from miku_core.contracts import ControllerProtocol


_CONTROLLER_DEFAULT_FIELDS: tuple[tuple[str, object], ...] = (
    ("temp_dnd_until", 0.0),
    ("temp_dnd_active", False),
    ("other_monitor_fullscreen", False),
    ("system_quiet_active", False),
    ("closing", False),
    ("locked_suppressed", False),
    ("transition_kind", None),
    ("voice_until", 0.0),
    ("focus_dialog", None),
    ("_last_chat_payload", None),
    ("store", None),
    ("pet", None),
    ("music", None),
    ("shell", None),
    ("ambient_sound", None),
    ("agenda_windows", None),
    ("singing_audio", None),
    ("focus_mini_bar", None),
    ("assets_dir", None),
    ("bridge", None),
    ("local_now", None),
)


class SceneModeManager(SceneFocusAmbientMixin, SceneChatActionsMixin):
    """集中管理陪伴场景切换、自动入睡/起床过渡、专注番茄钟与白噪音全屏解耦策略。"""

    def __init__(self, controller: ControllerProtocol):
        self.controller: ControllerProtocol = controller
        try:
            init_controller_runtime_state(controller)
        except (AttributeError, TypeError):
            pass
        self._singing_audio_active = False
        self._singing_audio_vol = -1
        self._singing_audio_missing = False
        self._singing_audio_checked_obj = None
        self._rotate_random_next_sync = False
        self._birthday_voice_day = ""
        self._special_day_voice_days: dict[str, str] = {}
        self.focus_ambient_popover = None
        self._last_nonzero_ambient_mode = "mixer"
        self._custom_ambient_store = None
        self._temp_dnd_was_active = False
        self._temp_dnd_selected_minutes: float | None = None
        self._last_temp_dnd_label = ""
        cls_mro = type(controller).__mro__
        for attr, default in _CONTROLLER_DEFAULT_FIELDS:
            if any(isinstance(base.__dict__.get(attr), property) for base in cls_mro):
                continue
            if not hasattr(controller, attr):
                try:
                    setattr(controller, attr, default)
                except (AttributeError, TypeError):
                    pass

    # ---- 控制器协议与单点安全访问器 ----

    def _settings(self) -> dict:
        return controller_settings(self.controller)

    def _store(self):
        return self.controller.store

    def _pet(self):
        return self.controller.pet

    def _panel(self):
        return getattr(self.controller, "panel", None)

    def _music(self):
        return self.controller.music

    def _shell(self):
        return self.controller.shell

    def _ambient_sound(self):
        return self.controller.ambient_sound

    def _agenda_windows(self):
        return self.controller.agenda_windows

    def _singing_audio(self):
        return self.controller.singing_audio

    def _focus_mini_bar(self):
        return self.controller.focus_mini_bar

    def _focus_popover(self):
        return self.focus_ambient_popover or self.controller.focus_ambient_popover

    def _assets_dir(self):
        return self.controller.assets_dir

    def _bridge(self):
        return self.controller.bridge

    def _is_closing(self) -> bool:
        return bool(self.controller.closing)

    def _is_meeting_dnd(self) -> bool:
        return bool(self.controller.meeting_dnd_active)

    def _dnd_snapshot(self, *, now_mono: float | None = None) -> DndSnapshot:
        return build_dnd_snapshot(self.controller, now_mono=now_mono)

    def _is_interaction_blocked(self) -> bool:
        return is_bubble_suppressed(self._dnd_snapshot())

    def _local_now(self) -> datetime:
        local_now_fn = self.controller.local_now
        if callable(local_now_fn):
            try:
                wall = local_now_fn()
                if wall is not None:
                    return wall
            except Exception as exc:
                log_exception_throttled("scene", "local_now", exc, context="controller.local_now()")
        return datetime.now()

    @staticmethod
    def _pet_bubble(pet):
        return getattr(pet, "bubble", None) if pet is not None else None

    @staticmethod
    def _is_local_cover_playing(music) -> bool:
        is_playing = getattr(music, "is_local_cover_playing", None)
        return bool(callable(is_playing) and is_playing())

    def _play_ui_sfx(self, kind: str) -> bool:
        play_sfx = getattr(self.controller, "play_ui_sfx", None)
        return bool(play_sfx(kind)) if callable(play_sfx) else False

    def _voice_event_fn(self):
        play_ev = getattr(self.controller, "play_voice_event", None)
        return play_ev if callable(play_ev) else None

    def _panel_status(self):
        panel = self._panel()
        return getattr(panel, "status", None) if panel is not None else None

    def _set_panel_status(self, text: str) -> None:
        status = self._panel_status()
        if status is not None:
            status.setText(text)

    def _show_desktop_toast(self, text: str, *, duration_ms: int = 3600) -> None:
        shell = self._shell()
        toast_fn = getattr(shell, "show_desktop_toast", None) if shell is not None else None
        if callable(toast_fn):
            toast_fn(text, duration_ms=duration_ms)

    def _hide_desktop_toast(self) -> None:
        shell = self._shell()
        hide_toast = getattr(shell, "hide_desktop_toast", None) if shell is not None else None
        if callable(hide_toast):
            hide_toast()

    def _dispatch_sync_focus_ambient(self) -> None:
        sync_fn = getattr(self.controller, "sync_focus_ambient", None)
        if callable(sync_fn):
            sync_fn()
        else:
            self.sync_focus_ambient()

    def _dispatch_sync_singing_audio(self) -> None:
        sync_sing = getattr(self.controller, "sync_singing_audio", None)
        if callable(sync_sing):
            sync_sing()
        else:
            self.sync_singing_audio()

    def _dispatch_update_mode_controls(self) -> None:
        upd = getattr(self.controller, "update_mode_controls", None)
        if callable(upd):
            upd()

    def _poll_agenda_windows(self, suppressed: bool) -> None:
        agenda_win = self._agenda_windows()
        if agenda_win is not None:
            agenda_win.poll(suppressed)

    def _save_settings(self) -> None:
        saver = getattr(self.controller, "save_settings_safe", None)
        if callable(saver):
            saver()
            return
        store = self._store()
        save_fn = getattr(store, "save_settings", None) if store is not None else None
        if callable(save_fn):
            save_fn()

    def _refresh_panel_journal(self, panel=None, *, require_visible: bool = False) -> None:
        target_panel = self._panel() if panel is None else panel
        if target_panel is None:
            return
        journal = getattr(target_panel, "journal", None)
        if journal is None:
            return
        if require_visible:
            tabs = target_panel.tabs
            if not bool(target_panel.isVisible()) or (tabs is not None and tabs.currentWidget() is not journal):
                return
        journal.refresh()

    # ---- 核心模式属性、睡眠调度与清唱/可见性协调 ----

    @property
    def active_mode(self) -> str:
        c = self.controller
        # 入睡与起床过渡期间统一使用独占睡眠控制，即使晨起目标态已持久化为 normal。
        companion = c.store.settings["active_mode"]
        if c.transition_kind or (companion == "sleep" and not c.focus_over_sleep):
            return "sleep"
        return "focus" if c._focus_state[0] != "idle" else companion

    @property
    def animation_paused(self) -> bool:
        c = self.controller
        return c.pomodoro.paused if self.active_mode == "focus" else c.paused

    @property
    def chat_available(self) -> bool:
        return self.active_mode in ("normal", "sing")

    def sleep_decision(self, wall):
        settings = self.controller.store.settings
        return reconcile_sleep(
            wall,
            settings["active_mode"],
            settings["sleep_date"],
            override_date=settings["sleep_override_date"],
        )

    def save_sleep_decision(self, decision):
        c = self.controller
        values = {
            "active_mode": decision.mode,
            "sleep_date": decision.sleep_date,
            "sleep_override_date": decision.override_date,
        }
        if any(c.store.settings[k] != v for k, v in values.items()):
            c.store.settings.update(values)
            c.save_settings_safe()

    def check_sleep_schedule(self, now: float):
        c = self.controller
        wall = c.local_now()
        since_check = (wall - c.last_sleep_check).total_seconds()
        c.last_sleep_check = wall
        decision = c.sleep_decision(wall)
        visible = c.pet.isVisible() and not c.paused
        until_midnight = 60.0 - wall.second - wall.microsecond / 1e6 if (wall.hour, wall.minute) == (23, 59) else None
        prelude = until_midnight is not None and until_midnight <= BEDTIME_SECONDS
        if decision.transition:
            kind = decision.transition
            if kind == "bedtime" and (c.transition_kind == "bedtime" or not 0.0 <= since_check <= 3.0):
                kind = None
            c.change_scene(decision, kind if visible else None)
        elif c.focus_over_sleep and decision.sleep_date != c.store.settings["sleep_date"]:
            # 专注期间底层小睡恰好跨越到定时入睡日期。
            c.change_scene(decision)
        else:
            c.save_sleep_decision(decision)
            if c.transition_kind:
                if (
                    not visible
                    or c.transition_kind == "bedtime"
                    and decision.mode != "sleep"
                    and not prelude
                ):
                    c.finish_sleep_transition()
                elif c.transition_kind == "wake" and now - c.transition_start >= WAKE_SECONDS:
                    c.finish_sleep_transition()
                elif (
                    c.transition_kind == "bedtime"
                    and decision.mode == "sleep"
                    and now - c.transition_start >= BEDTIME_SECONDS
                ):
                    c.finish_sleep_transition()
            elif visible and prelude and decision.mode != "sleep":
                c.change_scene(decision, "bedtime", BEDTIME_SECONDS - until_midnight)

    def advance_sleep_transition(self, now: float):
        c = self.controller
        duration = BEDTIME_SECONDS if c.transition_kind == "bedtime" else WAKE_SECONDS
        if now - c.transition_start >= duration:
            c.check_sleep_schedule(now)

    def finish_sleep_transition(self):
        c = self.controller
        was_wake = c.transition_kind == "wake"
        if was_wake:
            c.desktop_state.note("wake", time.monotonic())
        c.transition_kind = None
        if was_wake and c.pomodoro.phase != "idle" and c.pomodoro.waiting and not c.focus_notice:
            # 清理前夜已提醒完毕的残留等待态番茄钟，避免次日 08:00 醒来被误劫持进专注模式。
            c.pomodoro.stop()
        c.pet.reset_for_mode()
        c.activity_played = 0.0
        c.update_mode_controls()
        c.sync_activity()

    def activity_elapsed(self, now=None) -> float:
        c = self.controller
        if c.activity_started is None:
            return c.activity_played
        return c.activity_played + max(0.0, (time.monotonic() if now is None else now) - c.activity_started)

    def _pause_local_cover_if_playing(self) -> None:
        """全屏避让、锁屏、静音安静陪伴或隐藏桌宠时，暂停正在播放的本地翻唱以防漏音。"""
        music = self._music()
        if music is None:
            return
        is_loading = bool(getattr(music, "_cover_loading", False))
        if self._is_local_cover_playing(music) or is_loading:
            stopper = getattr(music, "stop_local_cover", None)
            if callable(stopper):
                try:
                    stopper(keep_paused=True)
                except TypeError:
                    stopper()

    def suspend_activity(self):
        c = self.controller
        if c.activity_started is not None:
            c.activity_played = self.activity_elapsed()
            c.activity_started = None
        self.stop_singing_audio()
        self._pause_local_cover_if_playing()

    def stop_singing_audio(self):
        """立即停止唱歌清唱循环并重置本地状态标记。"""
        audio = self._singing_audio()
        output = getattr(audio, "output", None) if audio is not None else None
        if audio is not None and (
            self._singing_audio_active
            or bool(output is not None and output.buffer)
        ):
            try:
                audio.stop()
            except Exception as exc:
                log_exception_throttled("scene", "stop_singing_audio", exc, context="singing_audio.stop()")
        self._singing_audio_active = False
        self._singing_audio_vol = -1

    def sync_singing_audio(self) -> bool:
        """唱歌模式无外部音乐播放且无语音播报时，以轻柔音量循环清唱 spring-hum.wav；否则立即让位停播。"""
        c = self.controller
        if c.active_mode != "sing":
            self._singing_audio_missing = False
        raw_vol = c.store.settings.get("volume", 65)
        try:
            base_vol = max(0, min(100, int(raw_vol)))
        except (TypeError, ValueError):
            base_vol = 65
        hum_vol = max(0, min(48, round(base_vol * 0.55))) if base_vol > 0 else 0
        music = self._music()
        monitor = music.monitor if music is not None else None
        monitor_state = monitor.state if monitor is not None else "absent"
        sync = music.sync if music is not None else None
        paused_standby = bool(sync.paused_standby) if sync is not None else False
        external_music_following = bool(getattr(sync, "singing", False)) if sync is not None else False
        voice_until = float(c.voice_until or 0.0)
        local_cover_playing = bool(
            music is not None
            and (
                (callable(getattr(music, "is_local_cover_active", None)) and music.is_local_cover_active())
                or self._is_local_cover_playing(music)
                or (callable(getattr(music, "has_paused_local_cover", None)) and music.has_paused_local_cover())
            )
        )
        should_hum = (
            not c.closing
            and not c.transition_kind
            and c.active_mode == "sing"
            and not c.animation_paused
            and not is_audio_suppressed(self._dnd_snapshot())
            and c.pet.isVisible()
            and hum_vol > 0
            and monitor_state not in ("playing", "changing", "opened")
            and not paused_standby
            and not external_music_following
            and not local_cover_playing
            and time.monotonic() >= voice_until
        )
        if not should_hum:
            self.stop_singing_audio()
            return False

        audio = self._singing_audio()
        if audio is None:
            if not native.IS_WINDOWS:
                return False
            from sing_audio import SingingAudio

            assets_dir = self._assets_dir() or (app_paths.app_root() / "assets")
            audio = SingingAudio(assets_dir)
            c.singing_audio = audio

        if audio is not self._singing_audio_checked_obj:
            self._singing_audio_checked_obj = audio
            self._singing_audio_missing = False
        if self._singing_audio_missing:
            return False

        if not self._singing_audio_active:
            is_bday, _ = self._is_miku_birthday_today()
            has_song_fn = getattr(audio, "has_song", None)
            if callable(has_song_fn):
                try:
                    available = bool(has_song_fn(is_birthday=is_bday))
                except TypeError:
                    available = bool(has_song_fn())
                if not available:
                    self._singing_audio_missing = True
                    self._singing_audio_active = False
                    self._singing_audio_vol = -1
                    return False
            try:
                started = bool(audio.start(hum_vol, c.activity_elapsed(), is_birthday=is_bday))
            except TypeError:
                try:
                    started = bool(audio.start(hum_vol, c.activity_elapsed()))
                except Exception as exc:
                    log_exception_throttled("scene", "start_singing_audio", exc, context="singing_audio.start()")
                    started = False
            except Exception as exc:
                log_exception_throttled("scene", "start_singing_audio", exc, context="singing_audio.start()")
                started = False
            self._singing_audio_active = started
            self._singing_audio_vol = hum_vol if started else -1
            return started

        if hum_vol != self._singing_audio_vol:
            try:
                ok = bool(audio.set_volume(hum_vol))
            except Exception as exc:
                log_exception_throttled("scene", "singing_audio_volume", exc, context="singing_audio.set_volume()")
                ok = False
            if ok:
                self._singing_audio_vol = hum_vol
            else:
                self._singing_audio_active = False
                self._singing_audio_vol = -1
        return self._singing_audio_active

    def set_meeting_dnd_active(self, active: bool, *, kind: str = "") -> bool:
        """独立正交切换会议/录屏自动免打扰状态：不隐藏 Miku、不改原音量配置，退出后 100% 无损恢复。"""
        c = self.controller
        target = bool(active)
        prev = self._is_meeting_dnd()
        c.meeting_dnd_active = target
        c.meeting_dnd_kind = str(kind or "") if target else ""
        if prev == target:
            return False
        if target:
            self._silence_active_outputs(hide_agenda=True)
        self._dispatch_sync_focus_ambient()
        self._dispatch_sync_singing_audio()
        self._dispatch_update_mode_controls()
        return True

    def sync_activity(self):
        c = self.controller
        c.sync_mini_player()
        c.sync_focus_mini_bar()
        c.sync_focus_ambient()
        if c.festival_play.halloween.phase != "idle" and not c.festival_play.can_play_halloween():
            c.festival_play.halloween.cancel()
        if c.closing or c.transition_kind or c.active_mode == "normal":
            self.stop_singing_audio()
            if not c.closing and not c.transition_kind and c.active_mode == "normal":
                self.maybe_play_special_day_greeting(allow_in_sing=False)
            return
        if c.animation_paused or c.manual_hidden or c.speech_suppressed or not c.pet.isVisible():
            c.suspend_activity()
            return
        if c.activity_started is None:
            # 外部播放器仍自主管理队列与音频（即使桌宠处于隐藏状态）。
            c.pet.prepare_activity()
            c.activity_started = time.monotonic()
        self.sync_singing_audio()

    def update_visibility(self):
        c = self.controller
        if c.closing:
            return
        self.check_temp_dnd_expiry()
        fullscreen = bool(c._is_fullscreen_blocked())
        locked = bool(native.desktop_locked())
        prev_other_quiet = bool(c.other_monitor_fullscreen)
        other_monitor_quiet = False
        system_quiet = False
        settings = self._settings()
        if (
            not fullscreen
            and not locked
            and bool(settings.get("respect_fullscreen", True))
            and bool(settings.get("fullscreen_other_monitor_quiet", True))
        ):
            shell = self._shell()
            fs_state_fn = getattr(shell, "fullscreen_state", None) if shell is not None else None
            if callable(fs_state_fn):
                fs_state = fs_state_fn()
                system_quiet = bool(fs_state.system_quiet) if fs_state is not None else False
                other_monitor_quiet = bool(fs_state.should_quiet_only) if fs_state is not None else False
        c.other_monitor_fullscreen = other_monitor_quiet
        c.system_quiet_active = system_quiet

        c.fullscreen_suppressed = fullscreen
        c.locked_suppressed = locked
        c.speech_suppressed = bool(fullscreen or locked)
        c.pet.ambient_suppressed = c.speech_suppressed
        visible = not (c.manual_hidden or c.speech_suppressed)
        c.pet.setVisible(visible)
        if visible:
            c.ensure_pet_above_taskbar(check_fullscreen=False)
        if c.speech_suppressed:
            self._pause_local_cover_if_playing()
            self.hide_focus_ambient_popover()
            if c.focus_dialog is not None:
                c.focus_dialog.hide()
        elif other_monitor_quiet and not prev_other_quiet:
            self._silence_active_outputs(hide_agenda=True)
        if prev_other_quiet != other_monitor_quiet:
            self._dispatch_update_mode_controls()
        c.sync_focus_ambient()
        self.sync_singing_audio()

    def update_mode_controls(self):
        c = self.controller
        normal = c.active_mode == "normal"
        c.sync_qq_observer()
        c.festival_play.update_action()
        c.mode_actions[c.active_mode].setChecked(True)
        for item in (c.preview_action, c.picker_action, c.panel.preview_button):
            item.setEnabled(normal)
        for item in (c.chat_action, c.panel.reconnect_button, c.panel.input):
            item.setEnabled(c.chat_available)
        if not c.chat_available and c.panel.tabs.currentIndex() == 0:
            c.panel.hide()
        c.panel.tabs.setTabEnabled(0, c.chat_available)
        c.panel.busy(c.bridge.busy)
        label = "专注读书" if c.active_mode == "focus" else MODES[c.active_mode]
        label = {"bedtime": "困了，揉揉眼睛", "wake": "醒了，伸个懒腰"}.get(c.transition_kind, label)
        if c.pet.work_mode:
            label += " · 穿透"
        snap = self._dnd_snapshot()
        if snap.meeting_dnd_active:
            label += " · 会议/录屏自动免打扰中"
        if snap.temp_dnd_active:
            label += f" · {format_temp_dnd_label(snap.temp_dnd_remaining_sec)}"
        elif snap.other_monitor_quiet_active:
            label += " · 全屏/专注静默中"
        c.tray.setToolTip("Miku · " + label + "\n右键切换陪伴模式")
        self._sync_temp_dnd_menu_ui()
        if c.transition_kind:
            c.panel.status.setText("Miku " + label + "。")
        elif c.store.settings["sleep_date"] and c.active_mode == "sleep":
            c.panel.status.setText("Miku 睡着了，早上 08:00 起床。")
        elif c.active_mode == "sing":
            if c.pet.is_pajama and c.pet.pajama_renderer is not None:
                act = c.pet.pajama_renderer.current_music_action()
                spec = get_skin_spec(pet_skin_key(c.pet))
                act_spec = spec.actions.get(act) if act else None
                act_text = act_spec.label if act_spec is not None else "拿麦唱歌"
                c.panel.status.setText(f"♪ 正在{act_text} · 可以边听边聊")
            else:
                c.panel.status.setText("♪ 正在唱歌 · 可以边听边聊")
        elif c.active_mode == "focus":
            c.panel.status.setText("Miku 在书桌旁陪你。右键打开番茄钟可以查看剩余时间。")
        elif not normal:
            c.panel.status.setText("Miku 睡着了，醒来再聊。")
        elif c.panel.status.text().startswith("Miku 醒了"):
            c.panel.status.setText("已恢复日常陪伴。")

    def set_mode(self, mode):
        c = self.controller
        if mode == "focus":
            c.mode_actions[c.active_mode].setChecked(True)
            c.focus()
            return
        if c.closing or not isinstance(mode, str) or mode not in MODES:
            return
        if c.active_mode == "focus" and mode != "sing":
            if mode == "normal":
                c.dismiss_qq_music()
            c.select_companion_mode(mode)
            c.pomodoro.stop()
            return
        if c.active_mode == "focus" and c.store.settings["active_mode"] == "sing":
            c.pomodoro.stop()
            return
        c.mini_pause_until = 0.0
        c.sync_mini_player()
        if mode == "sing":
            c.music.request_sing()
            return
        c.dismiss_qq_music()
        if mode in ("normal", "sleep") and c.pomodoro.phase != "idle":
            # 显式手动切回日常或睡眠时，同步清理后台残留番茄钟，避免切回日常时被误劫持进专注模式。
            c.pomodoro.stop()
        if mode == c.active_mode and not c.transition_kind:
            return
        c.select_companion_mode(mode)

    def select_companion_mode(self, mode: str):
        c = self.controller
        wall = c.local_now()
        date = wall.date().isoformat() if in_sleep_hours(wall) else None
        decision = SleepDecision(
            mode,
            date if mode == "sleep" else None,
            override_date=date if mode != "sleep" else None,
        )
        c.change_scene(decision)

    def change_scene(self, decision, transition=None, elapsed: float = 0.0):
        c = self.controller
        previous_mode = c.active_mode
        was_asleep = c.store.settings["active_mode"] == "sleep"
        if transition == "bedtime" or decision.mode == "sleep":
            c.mini_pause_until = 0.0
            c.dismiss_qq_music()
        if decision.mode != "sleep" or decision.sleep_date != c.store.settings["sleep_date"]:
            c.focus_over_sleep = False
        c.save_sleep_decision(decision)
        c.transition_kind = transition
        c.transition_start = time.monotonic() - elapsed
        if previous_mode == c.active_mode == "focus":
            return
        c.reset_scene(previous_mode, was_asleep)

    def reset_scene(self, previous_mode: str, was_asleep: bool):
        c = self.controller
        if previous_mode != c.active_mode:
            self._singing_audio_missing = False
        c.suspend_activity()
        c.mode_epoch += 1
        keep_chat = previous_mode in ("normal", "sing") and c.chat_available
        if not keep_chat or getattr(c.delivery, "source", None) != "chat":
            c.delivery.cancel()
        if not keep_chat or c.bridge.busy and c.bridge.pending["kind"] not in ("chat", "status", "probe"):
            c.discarded_request = c.bridge.sequence
            if c.bridge.busy:
                c.panel.finish_quoted_turn(c.discarded_request, failed=True)
                c._clear_stream_preview()
                c.bridge.cancel()
        if was_asleep and c.chat_available:
            c.desktop_state.note("wake", time.monotonic())
        c.last_event = None
        c.interrupt_action_feedback()
        for window in (c.action_picker, c.motion_preview):
            if window is not None:
                window.hide()
        c.stop_voice()
        c.pet.reset_for_mode()
        c.activity_played = 0.0
        c.update_mode_controls()
        c.sync_term_inscription()
        if c.active_mode == "normal":
            c.panel.status.setText("已恢复日常陪伴。")
        else:
            c.update_visibility()
        if c.active_mode == "sing" and previous_mode != "sing":
            self.maybe_play_special_day_greeting(allow_in_sing=True)
        c.sync_activity()

    def set_hidden(self, hidden: bool):
        c = self.controller
        c.manual_hidden = hidden
        if hasattr(c, "hide_action") and c.hide_action is not None:
            c.hide_action.setText("显示 Miku" if hidden else "暂时隐藏")
        c.pet.setVisible(not (hidden or c.speech_suppressed))
        if hidden:
            c.pet.bubble.hide()
            self.hide_focus_ambient_popover()
            self._hide_desktop_toast()
            c.stop_voice()
            self._pause_local_cover_if_playing()
            if c.focus_dialog is not None:
                c.focus_dialog.hide()
        self._poll_agenda_windows(is_agenda_suppressed(self._dnd_snapshot()))
        c.sync_activity()

    def toggle_pause(self):
        c = self.controller
        if c.closing:
            return
        c.pet_interaction()
        c.paused = not c.paused
        c.pause_action.setChecked(c.paused)
        c.pet.set_pose("sleepy" if c.paused else "happy", 4)
        if c.paused:
            c.pet.bubble.hide()
            c.stop_voice()
            self._pause_local_cover_if_playing()
        self._poll_agenda_windows(is_agenda_suppressed(self._dnd_snapshot()))
        c.sync_activity()

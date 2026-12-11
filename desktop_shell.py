"""应用壳层、数据目录回退、单实例锁、屏幕安全读取、系统托盘与任务栏层级协调。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QApplication

from comfort import GIFT_NAMES
import companion
from miku_core.contracts import controller_settings
from miku_core.dnd_policy import (
    build_dnd_snapshot,
    is_audio_suppressed,
    is_bubble_suppressed,
)
from miku_core.runtime_log import log_exception_throttled
from miku_ui.paper_menu import (
    _PaperMenu as _PaperMenuBase,
    build_context_menu,
    sync_gift_menu_for_skin as _sync_gift_menu_for_skin,
    sync_sing_cover_menu_visibility as _sync_sing_cover_menu_visibility,
    sync_temp_dnd_menu as _sync_temp_dnd_menu,
)
from miku_ui.shell_tray import (
    FALLBACK_SCREEN_RECT,
    _CodexReloadRelay,
    _MemoryToastRelay,
    _TermCodexWatcher,
    _WorkModeToast,
    acquire_single_instance,
    apply_controller_hotkeys,
    bind_single_instance_handler,
    capture_shell_chat_memory,
    close_shell_overlays,
    collect_own_window_handles,
    collect_topmost_overlay_handles,
    create_system_tray,
    disconnect_controller_screens,
    draw_celebration_petals as _draw_celebration_petals,
    draw_work_mode_badge as _draw_work_mode_badge,
    ensure_shell_asr_manager,
    export_shell_diagnostic_bundle,
    instance_socket_name,
    maybe_refresh_dynamic_greetings_async,
    on_shell_asr_transcribed,
    open_shell_action_picker,
    open_shell_codex,
    open_shell_daily_lot,
    open_shell_motion_preview,
    open_shell_weekly_letter,
    primary_screen_area,
    resolve_data_dir,
    safe_screen_area,
    submit_v33_startup_memory_tasks,
    unwatch_controller_screen,
    watch_controller_screen,
    write_startup_error_log,
)
import native
import screen_edge
from solar_terms import TERM_NAMES, seasonal_effect

if TYPE_CHECKING:
    from typing import Any
    from miku_core.contracts import ControllerProtocol, PanelProtocol


class _PaperMenu(_PaperMenuBase):
    """宣纸青绿圆角右键菜单（继承 miku_ui.paper_menu._PaperMenu，保持原模块符号与 px 字体契约）。"""

    def _shortcut_font(self):
        return super()._shortcut_font()


_GIFT_FALLBACK_LINES = {
    "草莓糖": "甜甜的草莓糖～谢谢你呀♪",
    "抹茶大福": "软糯糯的抹茶大福！好幸福呀。",
    "小葱玩偶": "哇，是小葱玩偶！我要好好抱着它。",
    "大米饭": "哇，热乎乎的大米饭！谢谢你，我开动啦。",
}


class DesktopShell:
    """集中管理右键菜单、系统托盘、全局热键、屏幕变更监听、全屏探测、微音效与桌宠仪式感浮层。"""

    def __init__(self, controller: ControllerProtocol):
        self.controller: ControllerProtocol = controller
        self.work_mode_toast: _WorkModeToast | None = None
        self._last_gift_bubble_at = float("-inf")
        relay_parent = controller if isinstance(controller, QObject) else None
        self._memory_toast_relay = _MemoryToastRelay(relay_parent)
        self._memory_toast_relay.recorded.connect(self._deliver_memory_toast)
        self._codex_reload_relay = _CodexReloadRelay(relay_parent)
        self._codex_reload_relay.reload_requested.connect(self._deliver_codex_reload, Qt.QueuedConnection)
        self.asr_manager = None
        self._connected_asr_manager = None
        self._ptt_cancelled = False
        self.weekly_letter_dialog = None
        self.codex_dialog = None
        from miku_core.controller_state import init_controller_runtime_state
        from miku_core.addressing import set_current_user_address
        init_controller_runtime_state(controller)
        _st = controller_settings(controller)
        if _st:
            set_current_user_address(_st.get("user_address_name", "你"))
        self._recorded_term_keys: set[tuple[int, str]] = set()
        self._term_codex_watcher: _TermCodexWatcher | None = None
        self._codex_voice_lock = threading.Lock()
        self._pending_codex_unlock_voice = False

    def _is_closing(self) -> bool:
        return bool(self.controller.closing)

    def _is_offline(self) -> bool:
        return bool(getattr(self.controller.args, "offline", False))

    def _panel(self) -> PanelProtocol | None:
        return getattr(self.controller, "panel", None)

    def _is_suppressed(self) -> bool:
        return is_audio_suppressed(build_dnd_snapshot(self.controller))

    def _journal_worker(self) -> Any:
        tracker = getattr(self.controller, "journal_tracker", None)
        if tracker is None or tracker.stopped:
            return None
        return tracker.worker

    def _term_inscription(self) -> Any:
        return getattr(self.controller, "term_inscription", None)

    def _deliver_memory_toast(self, card_id: str, content: str):
        if self._is_closing():
            return
        panel = self._panel()
        if panel is not None:
            panel.show_memory_toast(card_id, content)

    def _deliver_codex_reload(self):
        c = self.controller
        if self._is_closing():
            return
        with self._codex_voice_lock:
            should_announce = self._pending_codex_unlock_voice
            self._pending_codex_unlock_voice = False
        if should_announce:
            vm = getattr(c, "voice_manager", None)
            bridge = getattr(c, "bridge", None)
            delivery = getattr(c, "delivery", None)
            chat_busy = (
                bool(bridge is not None and bridge.busy)
                or bool(delivery is not None and delivery.active)
                or bool(vm is not None and callable(getattr(vm, "_is_chat_speech_active", None)) and vm._is_chat_speech_active())
            )
            if not chat_busy:
                self._schedule_voice_event("codex_unlock", unsolicited=True)
        dlg = self.codex_dialog or c.codex_dialog
        if dlg is None:
            return
        try:
            if dlg.isVisible():
                dlg.reload(run_backfill=False)
        except RuntimeError:
            pass

    def create_ui_sfx(self):
        """惰性且容错地创建治愈微音效播放器（ui_sfx.py 未就绪或音频异常时静默返回 None）。"""
        try:
            from ui_sfx import UiSfxPlayer
        except ImportError:
            return None
        try:
            return UiSfxPlayer(self.controller.store.root)
        except Exception as exc:
            log_exception_throttled("desktop_shell", "create_ui_sfx", exc, context="初始化微音效播放器失败")
            return None

    def play_ui_sfx(self, kind: str) -> bool:
        """安全播放治愈微音效，尊重 ui_sfx 开关与全屏/手动隐藏静音边界。"""
        c = self.controller
        if self._is_closing() or not kind:
            return False
        settings = controller_settings(c)
        if not settings.get("ui_sfx", True):
            return False
        if self._is_suppressed():
            return False
        player = getattr(c, "ui_sfx", None)
        if player is None:
            player = self.create_ui_sfx()
            c.ui_sfx = player
        if player is None:
            return False
        play_fn = player.play
        if not callable(play_fn):
            return False
        try:
            res = play_fn(kind, enabled=True, volume=55)
            return True if res is None else bool(res)
        except TypeError:
            try:
                res = play_fn(kind)
                return True if res is None else bool(res)
            except Exception as exc:
                log_exception_throttled("desktop_shell", "play_ui_sfx_fallback", exc, context="播放微音效回退调用失败")
                return False
        except Exception as exc:
            log_exception_throttled("desktop_shell", "play_ui_sfx", exc, context="播放微音效异常")
            return False

    def show_desktop_toast(self, text: str, *, duration_ms: int = 3500):
        """在桌宠附近展示轻量非抢焦点透明胶囊提示条。"""
        c = self.controller
        if self._is_closing() or self._is_suppressed():
            return None
        if self.work_mode_toast is None:
            self.work_mode_toast = _WorkModeToast()
            c.work_mode_toast = self.work_mode_toast
        self.work_mode_toast.show_message(text, getattr(c, "pet", None), duration_ms=duration_ms)
        return self.work_mode_toast

    def hide_desktop_toast(self):
        if self.work_mode_toast is not None:
            self.work_mode_toast.timer.stop()
            self.work_mode_toast.hide()

    def close_overlays(self):
        close_shell_overlays(self)

    # ---- 按住说话（PTT）与解耦 ASR 语音输入协调 ----

    def ensure_asr_manager(self):
        return ensure_shell_asr_manager(self)

    def _set_panel_ptt_state(self, state: str):
        panel = self._panel()
        if panel is not None:
            panel.set_ptt_state(state)

    def _set_panel_ptt_level(self, level: float):
        panel = self._panel()
        if panel is not None:
            panel.set_ptt_level(level)

    def _set_panel_status(self, text: str):
        panel = self._panel()
        if panel is not None and panel.status is not None:
            panel.status.setText(text)

    def start_ptt(self) -> bool:
        if self._is_closing():
            return False
        self._ptt_cancelled = False
        return bool(self.ensure_asr_manager().start_ptt())

    def stop_ptt(self, cancel: bool = False) -> bool:
        self._ptt_cancelled = bool(cancel)
        mgr = self.controller.asr_manager or self.asr_manager
        if mgr is None:
            self._set_panel_ptt_state("idle")
            self.hide_desktop_toast()
            return False
        return bool(mgr.stop_ptt(cancel=bool(cancel)))

    def cancel_ptt(self) -> bool:
        return self.stop_ptt(cancel=True)

    def test_asr_connection_async(self, settings_override=None, callback=None):
        return self.ensure_asr_manager().test_connection_async(settings_override=settings_override, callback=callback)

    def _on_asr_recording_started(self):
        if self._is_closing():
            return
        tip = "正在听你说… 松开发送 / Esc 取消"
        self._set_panel_ptt_state("recording")
        self._set_panel_status(tip)
        self.show_desktop_toast(tip, duration_ms=31000)

    def _on_asr_recording_level(self, level: float):
        if not self._is_closing():
            self._set_panel_ptt_level(float(level))

    def _on_asr_recording_stopped(self, submitted: bool):
        if self._is_closing():
            return
        if submitted:
            self._set_panel_ptt_state("transcribing")
            self._set_panel_status("正在识别刚才的话…")
            self.show_desktop_toast("正在识别刚才的话…", duration_ms=10000)
        else:
            self._set_panel_ptt_state("idle")
            self.hide_desktop_toast()
            if self._ptt_cancelled:
                self._set_panel_status("已取消语音输入。")
            else:
                panel = self._panel()
                status = panel.status if panel is not None else None
                cur = status.text() if status is not None else ""
                if "正在听你说" in cur:
                    self._set_panel_status("未检测到有效语音，已安静跳过。")
        self._ptt_cancelled = False

    def _on_asr_transcribed(self, text: str):
        on_shell_asr_transcribed(self, text)

    def _on_asr_failed(self, message: str):
        if self._is_closing():
            return
        self._set_panel_ptt_state("idle")
        msg = str(message or "语音识别暂时不可用。").strip()
        self._set_panel_status(msg)
        panel = self._panel()
        if panel is None or not panel.isVisible():
            self.show_desktop_toast(msg, duration_ms=3500)
        else:
            self.hide_desktop_toast()

    def _schedule_voice_event(self, category: str, *, delay_ms: int = 0, unsolicited: bool = False):
        c = self.controller
        play_ev = getattr(c, "play_voice_event", None)
        if not callable(play_ev):
            return

        def _invoke(fn):
            if not unsolicited:
                fn(category)
                return
            try:
                fn(category, unsolicited=True)
            except TypeError:
                fn(category)

        if delay_ms <= 0 or QApplication.instance() is None:
            _invoke(play_ev)
            return

        def _fire():
            if not self._is_closing():
                fn = getattr(c, "play_voice_event", None)
                if callable(fn):
                    _invoke(fn)

        try:
            QTimer.singleShot(int(delay_ms), c, _fire)
        except TypeError:
            QTimer.singleShot(int(delay_ms), _fire)

    def sync_gift_menu_for_skin(self):
        _sync_gift_menu_for_skin(self)

    def give_ordinary_gift(self, kind: str) -> bool:
        """日常投喂：触发桌宠接礼动画、轻叮微音效，以及带 8 秒冷却的温柔短气泡。"""
        c = self.controller
        if not c.pet.receive_comfort(kind):
            return False
        self.record_codex_gift(kind, announce_voice=False)
        sfx_played = bool(c.play_ui_sfx("gift_ding"))
        self._schedule_voice_event(kind, delay_ms=140 if sfx_played else 0)
        now = time.monotonic()
        cooled = not (0.0 <= now - self._last_gift_bubble_at < 8.0)
        can_say = (
            cooled
            and not c.closing
            and c.active_mode == "normal"
            and not is_bubble_suppressed(build_dnd_snapshot(c))
            and not c.delivery.active
            and not c.bridge.busy
        )
        if can_say:
            gift_name = GIFT_NAMES.get(kind, str(kind))
            try:
                line = str(companion.gift_reaction_line(gift_name) or "").strip()
            except Exception as exc:
                log_exception_throttled("desktop_shell", "gift_reaction_line", exc, context="生成礼物回应台词失败")
                line = ""
            if not line:
                line = _GIFT_FALLBACK_LINES.get(gift_name, f"谢谢你送我的{gift_name}，好开心呀♪")
            c.pet.bubble.say(line, 5, animate_mouth=False)
            self._last_gift_bubble_at = now
        return True

    def build_menu_and_tray(self, app_icon):
        """构建 4 分组宣纸圆角右键菜单（含「花间时光」二级菜单）与系统托盘，完整保留既有公开 Action 引用。"""
        c = self.controller
        menu = build_context_menu(self, menu_cls=_PaperMenu)
        term_ins = self._term_inscription()
        if term_ins is not None and self._term_codex_watcher is None:
            self._term_codex_watcher = _TermCodexWatcher(self, term_ins)
            term_ins.installEventFilter(self._term_codex_watcher)
        tray = create_system_tray(c, menu, app_icon)
        self.init_v33_state()
        return menu, tray

    def apply_hotkeys(self):
        return apply_controller_hotkeys(self)

    def watch_screen(self, screen):
        watch_controller_screen(self.controller, screen)

    def unwatch_screen(self, screen=None):
        unwatch_controller_screen(self.controller, screen)

    def disconnect_screens(self):
        disconnect_controller_screens(self.controller)

    def sync_temp_dnd_menu(self) -> None:
        _sync_temp_dnd_menu(self)

    def set_temp_dnd(self, minutes: float | None) -> bool:
        c = self.controller
        scene_mgr = getattr(c, "scene_manager", None)
        if scene_mgr is not None:
            return bool(scene_mgr.set_temp_dnd(minutes))
        if minutes is None or float(minutes) <= 0.0:
            c.temp_dnd_until = 0.0
            c.temp_dnd_active = False
            self.sync_temp_dnd_menu()
            return False
        c.temp_dnd_until = time.monotonic() + float(minutes) * 60.0
        c.temp_dnd_active = True
        self.sync_temp_dnd_menu()
        return True

    def fullscreen_state(self) -> native.FullscreenState:
        c = self.controller
        if not c.store.settings["respect_fullscreen"]:
            return native.FullscreenState()
        same_monitor = bool(c.store.settings.get("fullscreen_same_monitor", True))
        return native.fullscreen_state_for_widget(
            c.pet,
            c.own_window_handles(),
            same_monitor_only=same_monitor,
            include_system_state=True,
        )

    def is_fullscreen_blocked(self) -> bool:
        c = self.controller
        if not c.store.settings["respect_fullscreen"]:
            return False
        same_monitor = bool(c.store.settings.get("fullscreen_same_monitor", True))
        try:
            return bool(native.fullscreen_foreground(
                c.own_window_handles(),
                pet_handle=int(c.pet.winId()),
                same_monitor_only=same_monitor,
            ))
        except TypeError:
            return bool(native.fullscreen_foreground(c.own_window_handles()))

    def own_window_handles(self) -> tuple[int, ...]:
        return collect_own_window_handles(self)

    def topmost_overlay_handles(self) -> tuple[int, ...]:
        return collect_topmost_overlay_handles(self)

    def ensure_pet_above_taskbar(self, *, check_fullscreen: bool = True) -> bool:
        c = self.controller
        if c.closing or c.manual_hidden or c.speech_suppressed or not c.pet.isVisible() or c.menu.isVisible():
            return False
        if check_fullscreen and c._is_fullscreen_blocked():
            return False
        on_taskbar = c.pet.edge is not None and c.pet.edge.kind == "sit"
        return bool(native.raise_above_taskbar(
            int(c.pet.winId()),
            c._topmost_overlay_handles(),
            require_overlap=not on_taskbar,
        ))

    def schedule_taskbar_zorder_check(self):
        c = self.controller
        if c.closing or not hasattr(c, "_zorder_timer"):
            return
        c.ensure_pet_above_taskbar()
        c._zorder_delays = [80, 160]
        if not c._zorder_timer.isActive():
            c._zorder_timer.start(c._zorder_delays.pop(0))

    def recheck_above_taskbar(self):
        c = self.controller
        if c.closing:
            return
        c.ensure_pet_above_taskbar()
        if c._zorder_delays:
            c._zorder_timer.start(c._zorder_delays.pop(0))

    def recheck_auto_hide_taskbar(self, now: float):
        term_ins = self._term_inscription()
        if term_ins is not None and term_ins.isVisible() and term_ins.key:
            self.record_solar_term_if_live(term_ins.key)
        pet = self.controller.pet
        edge = pet.edge
        if edge is not None and edge.kind in ("sit", "swing") and now - edge.since > screen_edge.SETTLE_SECONDS:
            screen = pet.screen() or QApplication.primaryScreen()
            if screen is None:
                pet.keep_on_screen()
            else:
                area, geo = screen.availableGeometry(), screen.geometry()
                if (
                    edge.kind == "sit" and area.bottom() >= geo.bottom() - 2
                    or edge.kind == "swing" and area.top() <= geo.top() + 2
                ):
                    pet.keep_on_screen()

    def should_schedule_onboarding(self) -> bool:
        c = self.controller
        if c.args.smoke_test or self._is_offline():
            return False
        if c.store.established:
            return False
        return not c.store.settings.get("onboarding_done", False)

    def maybe_open_onboarding(self):
        c = self.controller
        if c.closing or not self.should_schedule_onboarding():
            return None
        try:
            import onboarding_dialog
        except ImportError:
            return None
        if not onboarding_dialog.should_show_onboarding(c.store, c.args):
            return None
        existing = getattr(c, "onboarding_dialog", None)
        if existing is not None:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return existing
        dialog = onboarding_dialog.OnboardingDialog(c)
        c.onboarding_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def schedule_onboarding_if_needed(self):
        if self.should_schedule_onboarding():
            try:
                QTimer.singleShot(800, self.controller, self.controller.maybe_open_onboarding)
            except TypeError:
                QTimer.singleShot(800, self.controller.maybe_open_onboarding)

    def toggle_work_mode(self):
        c = self.controller
        if c.closing:
            return
        enabled = not c.pet.work_mode
        c.pet.set_work_mode(enabled)
        c.work_action.setChecked(enabled)
        c.update_mode_controls()
        if enabled:
            hk = str(c.store.settings.get("work_hotkey", "") or "").strip()
            tip = (
                f"已开启工作穿透模式：鼠标靠近会自动淡化。从托盘或按 {hk} 可退出。"
                if hk
                else "已开启工作穿透模式：鼠标靠近会自动淡化，可从托盘菜单取消。"
            )
            c.panel.status.setText(tip)
            toast_text = (
                f"已进入工作穿透模式 · 按 {hk} 恢复互动"
                if hk
                else "已进入工作穿透模式 · 可从托盘菜单恢复互动"
            )
            self.show_desktop_toast(toast_text, duration_ms=3500)
        else:
            self.hide_desktop_toast()
            c.panel.status.setText("已退出工作穿透模式，恢复正常互动。")

    def draw_work_mode_badge(self, painter: QPainter, pet):
        _draw_work_mode_badge(self.controller, painter, pet)

    def draw_celebration_petals(self, painter: QPainter, pet):
        _draw_celebration_petals(painter, pet)

    @staticmethod
    def _is_best_daily_lot(record: dict, lot) -> bool:
        """判定花笺是否命中稀有上上签/大吉（兼容无天时字段的普通上上签单测）。"""
        rank = str(lot.rank or "").strip()
        if any(tok in rank for tok in ("大吉", "极吉", "特吉", "稀有")):
            return True
        if isinstance(record, dict) and (record.get("is_best") or record.get("rare")):
            return True
        if getattr(lot, "rare", False):
            return True
        if rank == "上上签" and isinstance(record, dict):
            if str(record.get("term") or "").strip():
                return True
            weather = str(record.get("weather") or "").strip()
            tags = getattr(lot, "weather_tags", ()) or ()
            if weather and weather in tags:
                return True
        return False

    def on_daily_lot_drawn(self, record: dict):
        c = self.controller
        c.desktop_state.note("daily_lot", time.monotonic())
        self.record_codex_lot(record, announce_voice=False)
        lot = record["lot"]
        is_best = self._is_best_daily_lot(record, lot)
        is_great = is_best or str(lot.rank or "") == "上上签"
        sfx_played = bool(c.play_ui_sfx("lot_great")) if is_great else False
        if (
            c.active_mode == "normal"
            and not is_bubble_suppressed(build_dnd_snapshot(c))
        ):
            if is_great:
                try:
                    line = str(companion.lot_great_line(lot.flower) or "").strip()
                except Exception as exc:
                    log_exception_throttled("desktop_shell", "lot_great_line", exc, context="生成上上签回应台词失败")
                    line = ""
                if not line:
                    line = f"哇！抽到了「{lot.flower} · 上上签」——{lot.language}，今天一定顺顺利利♪"
                c.pet.perform_action("hop", manual=True, interrupt=True)
                c.pet.start_petal_celebration(4.0, accent=lot.accent or "#d88a96")
                c.pet.bubble.say(line, 6)
            else:
                c.pet.perform_action("hop", manual=True)
                c.pet.bubble.say(f"今日花笺是「{lot.flower} · {lot.rank}」：{lot.language}♪", 6)
            lot_voice_cat = "daily_lot_best" if is_best else ("daily_lot_great" if is_great else "daily_lot_normal")
            self._schedule_voice_event(
                lot_voice_cat,
                delay_ms=140 if sfx_played else 0,
            )

    def startup_context(self, wall) -> dict:
        c = self.controller
        companion_days = 0
        due_promises = ()
        db_file = Path(c.store.root) / "desktop_memory.sqlite3"
        if db_file.is_file():
            try:
                from desktop_memory import DesktopMemory
                mem = DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))
                companion_days = max(0, int(mem.companion_days_count() or 0))
                try:
                    items = mem.due_promises(today=wall.date())
                except TypeError:
                    items = mem.due_promises()
                if items:
                    due_promises = tuple(items)
            except Exception as exc:
                log_exception_throttled("desktop_shell", "startup_context", exc, context="读取开机关怀记忆失败")
        weather = ""
        solar_term = ""
        ambience = getattr(c, "ambience", None)
        if ambience is not None:
            weather = str(ambience.current_weather() or "")
            raw_term = str(ambience.today_term or "")
            solar_term = TERM_NAMES.get(raw_term, raw_term)
        return {
            "companion_days": companion_days,
            "due_promises": due_promises,
            "weather": weather,
            "solar_term": solar_term,
            "dynamic_greetings": self._load_cached_dynamic_greetings(wall),
        }

    def _load_cached_dynamic_greetings(self, wall=None) -> dict:
        c = self.controller
        try:
            cache_path = Path(c.store.root) / "dynamic_greetings.json"
            if not cache_path.is_file():
                return {}
            from miku_core.dynamic_greetings import load_cached_greetings
            return load_cached_greetings(c.store.root, now=wall or self._safe_local_now()) or {}
        except Exception as exc:
            log_exception_throttled("desktop_shell", "load_dynamic_greetings", exc, context="读取动态问候缓存失败")
            return {}

    def init_v33_state(self):
        c = self.controller
        c.meeting_dnd_active = False
        c.meeting_dnd_kind = ""
        for _attr, _default in (
            ("temp_dnd_until", 0.0), ("temp_dnd_active", False),
            ("other_monitor_fullscreen", False), ("system_quiet_active", False),
        ):
            if not hasattr(c, _attr):
                setattr(c, _attr, _default)
        c.focus_ambient_popover = None
        c.focus_desk_tier = 0
        c._pending_followup_card_id = ""
        wall = self._safe_local_now()
        cached_dyn = self._load_cached_dynamic_greetings(wall)
        engine = getattr(c, "engine", None)
        if cached_dyn and engine is not None:
            engine.set_dynamic_greetings(cached_dyn)
        if (Path(c.store.root) / "desktop_memory.sqlite3").is_file():
            self._submit_v33_startup_memory_tasks(wall)
        smoke_test = bool(c.args.smoke_test)
        if not smoke_test and (Path(c.store.root) / "last_patch_result.json").is_file():
            self._schedule_patch_result_toast()
        if not smoke_test and not self._is_offline():
            def _fire_dyn_refresh():
                if not self._is_closing():
                    self._maybe_refresh_dynamic_greetings_async()

            def _fire_update_check():
                if not self._is_closing():
                    self._maybe_check_update_async()

            try:
                QTimer.singleShot(20000, c, _fire_dyn_refresh)
                QTimer.singleShot(30000, c, _fire_update_check)
            except TypeError:
                QTimer.singleShot(20000, _fire_dyn_refresh)
                QTimer.singleShot(30000, _fire_update_check)

    def _submit_v33_startup_memory_tasks(self, wall):
        submit_v33_startup_memory_tasks(self, wall)

    def _schedule_patch_result_toast(self):
        c = self.controller
        try:
            from miku_core.in_app_updater import consume_patch_result
            res = consume_patch_result(c.store.root)
        except Exception as exc:
            log_exception_throttled("desktop_shell", "consume_patch_result", exc, context="读取增量补丁结果失败")
            return
        if not res:
            return
        if res.get("ok"):
            to_ver = res.get("to_version") or "新版本"
            msg = f"MikuDesktop 已平滑更新至 {to_ver}♪"
        else:
            err = res.get("error") or "已回滚至原版本"
            msg = f"增量补丁未生效（已自动回滚）：{err}"

        def _show():
            if not self._is_closing():
                self.show_desktop_toast(msg, duration_ms=4800)

        try:
            QTimer.singleShot(1800, c, _show)
        except TypeError:
            QTimer.singleShot(1800, _show)

    def refresh_focus_desk_tier(self, *, sync: bool = False) -> int:
        c = self.controller
        if self._is_closing():
            return int(c.focus_desk_tier or 0)

        def _read_tier() -> int:
            try:
                from codex import desk_tier_for_focus_minutes
                _rounds, total_mins = self._codex_memory().focus_stats()
                tier = desk_tier_for_focus_minutes(total_mins)
                c.focus_desk_tier = tier
                return tier
            except Exception as exc:
                log_exception_throttled("desktop_shell", "focus_desk_tier", exc, context="刷新专注书桌档位失败")
                return int(c.focus_desk_tier or 0)

        if sync:
            return _read_tier()
        worker = self._journal_worker()
        if worker is not None:
            try:
                worker.submit(_read_tier)
                return int(c.focus_desk_tier or 0)
            except RuntimeError:
                pass
        return _read_tier()

    def mark_followup_consumed(self) -> bool:
        c = self.controller
        card_id = str(c._pending_followup_card_id or "").strip()
        if not card_id:
            return False
        c._pending_followup_card_id = ""
        wall = self._safe_local_now()

        def _mark():
            try:
                return bool(self._codex_memory().mark_followup_asked(card_id, now=wall))
            except Exception as exc:
                log_exception_throttled("desktop_shell", "mark_followup_asked", exc, context="标记跟进记忆已问候失败")
                return False

        worker = self._journal_worker()
        if worker is not None:
            try:
                worker.submit(_mark)
                return True
            except RuntimeError:
                pass
        return _mark()

    def _maybe_refresh_dynamic_greetings_async(self):
        maybe_refresh_dynamic_greetings_async(self)

    def _maybe_check_update_async(self) -> None:
        c = self.controller
        if self._is_closing():
            return
        offline = self._is_offline()
        smoke_test = bool(c.args.smoke_test)
        settings = dict(controller_settings(c))
        try:
            from miku_core.version_check import (
                fetch_latest_release,
                is_version_ignored,
                should_auto_check_update,
            )
        except ImportError:
            return
        if not should_auto_check_update(settings, offline=offline, smoke_test=smoke_test):
            return

        def _bg() -> None:
            if self._is_closing():
                return
            res = fetch_latest_release(
                repo=str(settings.get("update_repo") or ""),
                feed_url=str(settings.get("update_feed_url") or ""),
                offline=offline,
                smoke_test=smoke_test,
            )
            if not res.ok or self._is_closing():
                return

            def _apply_on_main() -> None:
                if self._is_closing():
                    return
                st = controller_settings(c)
                st["update_check_last_at"] = int(res.checked_at or time.time())
                c.save_settings_safe()
                if res.has_update and not is_version_ignored(st, res.latest_version):
                    self.show_desktop_toast(
                        f"发现 MikuDesktop 新版本 {res.latest_version}，可在设置或菜单中查看更新♪",
                        duration_ms=4800,
                    )

            try:
                QTimer.singleShot(0, c, _apply_on_main)
            except TypeError:
                QTimer.singleShot(0, _apply_on_main)

        import threading
        threading.Thread(target=_bg, name="MikuUpdateCheck", daemon=True).start()

    def capture_chat_memory(self, text: str, *, sync: bool = False, llm_memories=None) -> list[tuple[str, str]]:
        return capture_shell_chat_memory(self, text, sync=sync, llm_memories=llm_memories)

    def dismiss_interaction_tips(self):
        c = self.controller
        if not self._is_closing() and not c.store.settings.get("interaction_tips_dismissed", False):
            c.store.settings["interaction_tips_dismissed"] = True
            c.save_settings_safe()

    def open_daily_lot(self):
        open_shell_daily_lot(self)

    def _codex_memory(self):
        from desktop_memory import DesktopMemory
        c = self.controller
        return DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))

    def _schedule_codex_reload(self):
        if not self._is_closing():
            try:
                self._codex_reload_relay.reload_requested.emit()
            except RuntimeError:
                pass

    def _submit_codex_write(self, op, *, sync: bool = False, announce_voice: bool = True):
        if self._is_closing():
            return False

        def _run(*, direct_voice: bool = False):
            try:
                mem = self._codex_memory()
                before_keys = set(mem.load_codex_records().keys()) if announce_voice else None
                changed = op(mem)
                newly_unlocked = False
                if changed and announce_voice:
                    if before_keys is not None:
                        newly_unlocked = bool(set(mem.load_codex_records().keys()) - before_keys)
                    else:
                        newly_unlocked = True
            except Exception as exc:
                log_exception_throttled("desktop_shell", "codex_write", type(exc).__name__, context="写入花间图鉴失败")
                return False
            if changed:
                if newly_unlocked:
                    if direct_voice:
                        self._schedule_voice_event("codex_unlock")
                    else:
                        with self._codex_voice_lock:
                            self._pending_codex_unlock_voice = True
                self._schedule_codex_reload()
            return bool(changed)

        if sync:
            return _run(direct_voice=True)
        worker = self._journal_worker()
        if worker is not None:
            try:
                worker.submit(_run)
                return True
            except RuntimeError:
                pass
        return _run(direct_voice=True)

    def _safe_local_now(self) -> datetime:
        fn = getattr(self.controller, "local_now", None)
        if callable(fn):
            try:
                return fn()
            except Exception as exc:
                log_exception_throttled("desktop_shell", "local_now", exc, context="获取本地时间回调失败")
        return datetime.now()

    def record_codex_lot(self, record: dict, *, sync: bool = False, announce_voice: bool = True) -> bool:
        if not isinstance(record, dict):
            return False
        from codex import record_lot_draw
        day_val = record.get("day") or self._safe_local_now().date()
        return self._submit_codex_write(
            lambda mem: record_lot_draw(mem, record, day=day_val),
            sync=sync,
            announce_voice=announce_voice,
        )

    def record_codex_gift(self, gift_key: str, *, sync: bool = False, announce_voice: bool = True) -> bool:
        if not gift_key:
            return False
        from codex import record_gift_given
        day_val = self._safe_local_now().date()
        return self._submit_codex_write(
            lambda mem: record_gift_given(mem, gift_key, day=day_val),
            sync=sync,
            announce_voice=announce_voice,
        )

    def record_codex_festival(
        self, fest_key: str, *, day=None, preview: bool = False, sync: bool = False, announce_voice: bool = True,
    ) -> bool:
        if preview or not fest_key:
            return False
        from codex import record_festival_visit
        day_val = day if day is not None else self._safe_local_now().date()
        return self._submit_codex_write(
            lambda mem: record_festival_visit(mem, fest_key, day=day_val, preview=False),
            sync=sync,
            announce_voice=announce_voice,
        )

    def record_codex_focus(self, *, day=None, now=None, sync: bool = False, announce_voice: bool = True) -> bool:
        from codex import record_focus_milestone, record_glimmer_night_watch
        wall = now if now is not None else self._safe_local_now()
        day_val = day if day is not None else wall.date()

        def _op(mem):
            changed = record_focus_milestone(mem, day=day_val) > 0
            if record_glimmer_night_watch(mem, now=wall, source="focus"):
                changed = True
            return changed

        ok = self._submit_codex_write(_op, sync=sync, announce_voice=announce_voice)
        self.refresh_focus_desk_tier(sync=sync)
        return ok

    def record_solar_term_if_live(
        self,
        term_key: str = "",
        *,
        preview: bool = False,
        wall=None,
        sync: bool = False,
        announce_voice: bool = True,
    ) -> bool:
        c = self.controller
        if preview or self._is_closing() or not c.store.settings.get("seasonal", True):
            return False
        key = str(term_key or "").strip()
        if not key:
            ti = self._term_inscription()
            if ti is None or not ti.isVisible():
                return False
            key = str(ti.key or "").strip()
        if key not in TERM_NAMES:
            return False
        now_dt = wall if wall is not None else self._safe_local_now()
        if seasonal_effect(now_dt, within_days=7) != key:
            return False
        term_year = now_dt.year - 1 if (key == "winter" and now_dt.month == 1) else now_dt.year
        cache_key = (term_year, key)
        if cache_key in self._recorded_term_keys:
            return False
        self._recorded_term_keys.add(cache_key)
        from codex import record_solar_term_seen
        return self._submit_codex_write(
            lambda mem: record_solar_term_seen(mem, key, now=now_dt, preview=False),
            sync=sync,
            announce_voice=announce_voice,
        )

    def open_codex(self, *, volume: str | None = None):
        return open_shell_codex(self, volume=volume)

    def open_weekly_letter(self, period_kind="week"):
        dlg = open_shell_weekly_letter(self, period_kind=period_kind)
        if dlg is not None and not self._is_closing():
            self._schedule_voice_event("weekly_letter")
        return dlg

    def export_diagnostic_bundle(self):
        return export_shell_diagnostic_bundle(self)

    def open_profile_backup(self):
        c = self.controller
        if self._is_closing():
            return None
        from miku_ui.maintenance_dialogs import ProfileBackupDialog
        panel = self._panel()
        parent = panel if (panel is not None and panel.isVisible()) else None
        dlg = ProfileBackupDialog(
            c.store.root,
            parent=parent,
            on_restored=lambda _res: (c.store.load(), panel.sync_from_settings()) if panel is not None else None,
        )
        dlg.exec()
        return dlg

    def open_patch_updater(self):
        c = self.controller
        if self._is_closing():
            return None
        from app_paths import app_root
        from miku_ui.maintenance_dialogs import PatchUpdaterDialog
        panel = self._panel()
        parent = panel if (panel is not None and panel.isVisible()) else None

        def _on_settings_changed(updates: dict) -> None:
            if isinstance(updates, dict) and updates:
                controller_settings(c).update(updates)
                c.save_settings_safe()

        dlg = PatchUpdaterDialog(
            app_root(),
            c.store.root,
            parent=parent,
            on_ready_to_quit=c.quit,
            settings=controller_settings(c),
            on_settings_changed=_on_settings_changed,
            offline=self._is_offline(),
            smoke_test=bool(c.args.smoke_test),
        )
        dlg.exec()
        return dlg

    def open_motion_preview(self, assets_dir: Path):
        open_shell_motion_preview(self, assets_dir)

    def open_action_picker(self):
        open_shell_action_picker(self)

    def sync_sing_cover_menu_visibility(self):
        _sync_sing_cover_menu_visibility(self)

    def open_cover_library(self):
        c = self.controller
        if c.closing:
            return None
        music = getattr(c, "music", None)
        return music.open_cover_library_dialog() if music is not None else None

    def open_learn_cover(self):
        c = self.controller
        if c.closing:
            return None
        music = getattr(c, "music", None)
        return music.open_learn_cover_dialog() if music is not None else None


__all__ = (
    "DesktopShell",
    "FALLBACK_SCREEN_RECT",
    "acquire_single_instance",
    "bind_single_instance_handler",
    "instance_socket_name",
    "primary_screen_area",
    "resolve_data_dir",
    "safe_screen_area",
    "write_startup_error_log",
    "_PaperMenu",
    "_WorkModeToast",
    "_MemoryToastRelay",
    "_CodexReloadRelay",
    "_TermCodexWatcher",
    "_GIFT_FALLBACK_LINES",
)

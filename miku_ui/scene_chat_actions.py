# -*- coding: utf-8 -*-
"""聊天轻指令执行、对话取消/重答、今日小结、临时免打扰、纪念日问候与小动作反馈 Mixin。"""
from __future__ import annotations

from datetime import datetime
import math
import time
from typing import TYPE_CHECKING, Any

from agenda import MIKU_BIRTHDAY
from ambient_sound import AMBIENT_LABELS
from companion import ACTION_LABELS
from miku_core.dnd_policy import (
    format_temp_dnd_label,
    is_agenda_suppressed,
    is_bubble_suppressed,
    temp_dnd_remaining_seconds,
)
from miku_core.runtime_log import log_exception_throttled
from motion import MotionEngine
import native
from settings_store import AMBIENT_MODES, SKINS
from skin_manifest import (
    available_skins_dict,
    get_skin_spec,
    is_skin_available,
    load_skin_manifest,
    normalize_skin_pref,
    pet_skin_key,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from miku_core.dnd_policy import DndSnapshot


class SceneChatActionsMixin:
    """封装临时免打扰、纪念日语音问候、聊天轻指令执行、今日小结与小动作反馈状态机。"""

    if TYPE_CHECKING:
        controller: Any
        _birthday_voice_day: str
        _special_day_voice_days: dict[str, str]
        _temp_dnd_was_active: bool
        _temp_dnd_selected_minutes: float | None
        _last_temp_dnd_label: str

        def _pet(self) -> Any: ...
        def _shell(self) -> Any: ...
        def _assets_dir(self) -> Any: ...
        def _bridge(self) -> Any: ...
        def _is_closing(self) -> bool: ...
        def _dnd_snapshot(self, *, now_mono: float | None = None) -> DndSnapshot: ...
        def _is_interaction_blocked(self) -> bool: ...
        def _local_now(self) -> datetime: ...
        @staticmethod
        def _pet_bubble(pet: Any) -> Any: ...
        def _voice_event_fn(self) -> Callable[..., Any] | None: ...
        def _panel_status(self) -> Any: ...
        def _set_panel_status(self, text: str) -> None: ...
        def _hide_desktop_toast(self) -> None: ...
        def _dispatch_sync_focus_ambient(self) -> None: ...
        def _dispatch_sync_singing_audio(self) -> None: ...
        def _dispatch_update_mode_controls(self) -> None: ...
        def _poll_agenda_windows(self, suppressed: bool) -> None: ...
        def _refresh_panel_journal(self, panel: Any = None, *, require_visible: bool = False) -> None: ...
        def _pause_local_cover_if_playing(self) -> None: ...
        def stop_singing_audio(self) -> None: ...
        def _collect_today_agenda_items(
            self,
            *,
            day: Any = None,
            include_acknowledged: bool = False,
        ) -> list[dict[str, Any]]: ...
        @staticmethod
        def _reload_focus_todo_section(dialog: Any, day: Any = None) -> None: ...

    def _sync_temp_dnd_menu_ui(self) -> None:
        shell = self._shell()
        sync_fn = getattr(shell, "sync_temp_dnd_menu", None) if shell is not None else None
        if callable(sync_fn):
            sync_fn()

    def _silence_active_outputs(self, *, hide_agenda: bool = True) -> None:
        """进入免打扰或异屏静默态时立即收声藏泡，不隐藏桌宠且绝不修改用户音量设置。"""
        c = self.controller
        stop_voice = getattr(c, "stop_voice", None)
        if callable(stop_voice):
            stop_voice()
        self.stop_singing_audio()
        self._pause_local_cover_if_playing()
        pet = self._pet()
        if pet is not None and hasattr(pet, "cpu_fan_until"):
            try:
                pet.cpu_fan_until = 0.0
            except Exception as exc:
                log_exception_throttled(
                    "scene",
                    "silence_cpu_fan",
                    exc,
                    context="reset pet.cpu_fan_until",
                )
        bubble = self._pet_bubble(pet)
        if bubble is not None:
            bubble.hide()
        self._hide_desktop_toast()
        bridge = self._bridge()
        if bridge is not None and bridge.busy and (bridge.pending or {}).get("kind") == "proactive":
            bridge.cancel()
        if hide_agenda:
            self._poll_agenda_windows(True)

    def temp_dnd_remaining_seconds(self, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else float(now)
        return temp_dnd_remaining_seconds(self.controller.temp_dnd_until, ts)

    def is_temp_dnd_active(self, now: float | None = None) -> bool:
        return self.temp_dnd_remaining_seconds(now=now) > 0.0

    def set_temp_dnd(self, minutes: float | None, *, now: float | None = None) -> bool:
        """开启或取消定时免打扰（单调时钟计时，不隐藏 Miku、不改原音量，到点自动恢复）。"""
        c = self.controller
        ts = time.monotonic() if now is None else float(now)
        was_active = self.is_temp_dnd_active(now=ts) or self._temp_dnd_was_active
        valid_minutes = False
        dur_minutes = 0.0
        if minutes is not None and not isinstance(minutes, bool):
            try:
                dur_minutes = float(minutes)
                valid_minutes = math.isfinite(dur_minutes) and dur_minutes > 0.0
            except (TypeError, ValueError):
                valid_minutes = False

        if not valid_minutes:
            c.temp_dnd_until = 0.0
            c.temp_dnd_active = False
            self._temp_dnd_was_active = False
            self._temp_dnd_selected_minutes = None
            self._last_temp_dnd_label = ""
            if was_active and not self._is_closing():
                self._set_panel_status("已取消临时免打扰，恢复正常陪伴。")
            self._dispatch_sync_focus_ambient()
            self._dispatch_sync_singing_audio()
            self._poll_agenda_windows(is_agenda_suppressed(self._dnd_snapshot(now_mono=ts)))
            self._dispatch_update_mode_controls()
            self._sync_temp_dnd_menu_ui()
            return False

        remaining_sec = dur_minutes * 60.0
        c.temp_dnd_until = ts + remaining_sec
        c.temp_dnd_active = True
        self._temp_dnd_was_active = True
        self._temp_dnd_selected_minutes = dur_minutes
        label = format_temp_dnd_label(remaining_sec)
        self._last_temp_dnd_label = label
        self._silence_active_outputs(hide_agenda=True)
        self._dispatch_sync_focus_ambient()
        self._dispatch_sync_singing_audio()
        if not self._is_closing():
            self._set_panel_status(f"已开启{label}，到点会自动恢复。")
        self._dispatch_update_mode_controls()
        self._sync_temp_dnd_menu_ui()
        return True

    def check_temp_dnd_expiry(self, now: float | None = None) -> bool:
        """检查定时免打扰是否已到期；到期时自动清零状态、无损恢复白噪音/唱歌并刷新菜单。"""
        c = self.controller
        ts = time.monotonic() if now is None else float(now)
        until = c.temp_dnd_until
        rem = temp_dnd_remaining_seconds(until, ts)
        if rem > 0.0:
            c.temp_dnd_active = True
            self._temp_dnd_was_active = True
            cur_label = format_temp_dnd_label(rem)
            if cur_label != self._last_temp_dnd_label:
                self._last_temp_dnd_label = cur_label
                self._dispatch_update_mode_controls()
                self._sync_temp_dnd_menu_ui()
            return False

        had_active = bool(
            self._temp_dnd_was_active
            or c.temp_dnd_active
            or (isinstance(until, (int, float)) and not isinstance(until, bool) and until > 0.0)
        )
        if not had_active:
            return False

        c.temp_dnd_until = 0.0
        c.temp_dnd_active = False
        self._temp_dnd_was_active = False
        self._temp_dnd_selected_minutes = None
        self._last_temp_dnd_label = ""
        self._dispatch_sync_focus_ambient()
        self._dispatch_sync_singing_audio()
        self._dispatch_update_mode_controls()
        self._sync_temp_dnd_menu_ui()
        status = self._panel_status()
        if status is not None and "临时免打扰" in str(status.text() or ""):
            status.setText("临时免打扰已到期，已恢复陪伴。")
        return True

    def _is_miku_birthday_today(self) -> tuple[bool, str]:
        """复用 agenda.MIKU_BIRTHDAY 判断本地墙钟是否为 8 月 31 日 Miku 生日。"""
        wall = self._local_now()
        try:
            return (int(wall.month), int(wall.day)) == MIKU_BIRTHDAY, wall.date().isoformat()
        except (AttributeError, TypeError, ValueError):
            return False, ""

    def _active_special_day_today(self, *, assets_dir: Any = None) -> tuple[Any, str]:
        """解析本地墙钟当日已就绪的纪念日规格与 ISO 日期（缺素材返回 None）。"""
        from miku_core.special_days import special_day_for_date

        wall = self._local_now()
        if assets_dir is None:
            pet = self._pet()
            pipe = getattr(pet, "skin_pipeline", None) if pet is not None else None
            assets_dir = (pipe.assets_dir if pipe is not None else None) or self._assets_dir()
        try:
            today_iso = wall.date().isoformat()
        except (AttributeError, TypeError, ValueError):
            return None, ""
        return special_day_for_date(wall, assets_dir=assets_dir), today_iso

    def maybe_play_special_day_greeting(
        self,
        *,
        allow_in_sing: bool = False,
        assets_dir: Any = None,
    ) -> bool:
        """纪念日当日首次开机或进入唱歌时播放对应离线纪念语音（按纪念日与自然日去重，缺素材/缺语音静默跳过）。"""
        c = self.controller
        if self._is_closing() or c.transition_kind or self._is_interaction_blocked():
            return False
        pet = self._pet()
        if pet is None or not pet.isVisible():
            return False
        mode = c.active_mode
        if mode not in ("normal", "sing"):
            return False
        if mode == "sing" and not allow_in_sing:
            return False
        spec, today_iso = self._active_special_day_today(assets_dir=assets_dir)
        if spec is None or not today_iso or not spec.greeting_category:
            return False
        if spec.key == "miku_birthday" and self._birthday_voice_day == today_iso:
            return False
        if self._special_day_voice_days.get(spec.key) == today_iso:
            return False
        play_ev = self._voice_event_fn()
        if play_ev is None:
            return False
        try:
            played = bool(play_ev(spec.greeting_category, allow_in_sing=allow_in_sing))
        except TypeError:
            played = bool(play_ev(spec.greeting_category))
        if played:
            self._special_day_voice_days[spec.key] = today_iso
            if spec.key == "miku_birthday":
                self._birthday_voice_day = today_iso
        return played

    def maybe_play_birthday_greeting(self, *, allow_in_sing: bool = False) -> bool:
        """8 月 31 日首次开机或进入唱歌时播放一次 birthday_greeting 离线语音（按自然日去重）。"""
        is_bday, _ = self._is_miku_birthday_today()
        if not is_bday:
            return False
        return self.maybe_play_special_day_greeting(allow_in_sing=allow_in_sing)

    def execute_chat_action(self, proposal: Any) -> bool:
        """执行用户在聊天轻指令卡片中亲自确认的本地操作（日程/专注/待办/换装/白噪音/花笺/手账）。"""
        c = self.controller
        if not isinstance(proposal, dict):
            return False
        kind = proposal.get("type") or (proposal.get("action") if proposal.get("action") == "todo_add" else None)
        if kind == "agenda_add":
            try:
                when = datetime.strptime(proposal["when"], "%Y-%m-%d %H:%M")
                c.agenda_windows.agenda.add(when, proposal["text"])
                c.agenda_windows.refresh_due()
                if c.agenda_windows.editor is not None:
                    c.agenda_windows.editor.refresh()
                c.panel.status.setText(f"已为你记下日程：{proposal['when']} · {proposal['text']}")
                if c.active_mode == "normal" and not is_bubble_suppressed(self._dnd_snapshot()):
                    c.pet.bubble.say("记好啦，到点我会摇铃提醒你♪", 5)
                return True
            except (KeyError, ValueError, OSError):
                c.panel.status.setText("日程添加失败，请在「日程与生日」窗口检查或手动填写。")
                return False
        if kind == "focus_start":
            minutes = int(proposal.get("minutes", 25))
            label = str(proposal.get("label") or "")
            if c.pomodoro.phase != "idle" and not c.pomodoro.waiting:
                c.panel.status.setText("当前已经在进行专注计时，请先完成或结束本轮。")
                c.focus()
                return False
            if c.pomodoro.phase == "idle":
                c.pomodoro.configure(
                    focus_minutes=minutes,
                    short_break_minutes=c.pomodoro.short_break_minutes,
                    long_break_minutes=c.pomodoro.long_break_minutes,
                    task_label=label,
                )
                c.pomodoro.start()
            elif c.pomodoro.next_phase == "focus":
                c.pomodoro.start(focus_minutes=minutes, task_label=label)
            else:
                c.pomodoro.stop()
                c.pomodoro.configure(
                    focus_minutes=minutes,
                    short_break_minutes=c.pomodoro.short_break_minutes,
                    long_break_minutes=c.pomodoro.long_break_minutes,
                    task_label=label,
                )
                c.pomodoro.start()
            if c.focus_dialog is not None:
                c.focus_dialog.task_input.setText(label)
                c.focus_dialog.focus_minutes.setValue(minutes)
            c.panel.status.setText(f"已开启 {minutes} 分钟专注读书" + (f" · {label}" if label else "") + "。")
            return True
        if kind == "change_skin":
            raw_skin = str(proposal.get("skin") or "").strip().lower()
            if not raw_skin:
                return False
            pet = self._pet()
            pipe = getattr(pet, "skin_pipeline", None) if pet is not None else None
            assets_dir = self._assets_dir() or (pipe.assets_dir if pipe is not None else None)
            manifest = load_skin_manifest(assets_dir)
            auto_key = manifest.auto_mode.key
            skin = normalize_skin_pref(raw_skin, assets_root=assets_dir)
            if skin == auto_key and raw_skin != auto_key:
                return False
            if skin not in SKINS and skin != auto_key and skin not in manifest.skins:
                return False
            if skin != auto_key and not is_skin_available(skin, assets_dir, manifest=manifest):
                c.panel.status.setText("当前版本未附带该装扮素材，已保持当前装扮。")
                return False
            try:
                actual = c.set_skin(skin, save=True, announce=True)
            except TypeError:
                actual = c.set_skin(skin)
            if hasattr(c.panel, "sync_from_settings"):
                c.panel.sync_from_settings()
            avail_skins = available_skins_dict(assets_dir, manifest=manifest)
            final_skin = actual if isinstance(actual, str) and actual in SKINS else c.store.settings.get("skin", skin)
            label = avail_skins.get(final_skin) or SKINS.get(final_skin, final_skin)
            c.panel.status.setText(f"已为你换上：{label}。")
            return True
        if kind == "play_ambient":
            mode = str(proposal.get("mode") or "").strip()
            if mode not in AMBIENT_MODES:
                return False
            raw_vol = proposal.get("volume", c.store.settings.get("focus_ambient_volume", 35))
            try:
                vol = max(0, min(100, int(raw_vol)))
            except (TypeError, ValueError):
                vol = 35
            if mode != "off" and vol == 0:
                vol = 35
            c.set_focus_ambient(mode, vol)
            c.panel.status.setText(f"专注白噪音已切换为：{AMBIENT_LABELS.get(mode, mode)}。")
            return True
        if kind == "draw_lot":
            if hasattr(c, "open_daily_lot"):
                c.open_daily_lot()
                c.panel.status.setText("已为你打开今日花笺♪")
                return True
            return False
        if kind == "journal_add":
            text = str(proposal.get("text") or "").strip()
            if not text or len(text) > 2000:
                c.panel.status.setText("手账内容需在 1 至 2000 字之间。")
                return False
            try:
                from desktop_memory import DesktopMemory, MEMORY_ERRORS

                mem = DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))
                mem.add(text)
            except MEMORY_ERRORS:
                c.panel.status.setText("写入记忆手账失败，请稍后在「记忆手账」页手动记录。")
                return False
            self._refresh_panel_journal(c.panel)
            c.panel.status.setText("已为你记入记忆手账♪")
            if c.active_mode == "normal" and not is_bubble_suppressed(self._dnd_snapshot()):
                c.pet.bubble.say("已经帮你记进记忆手账啦♪", 5)
            return True
        if kind == "todo_add":
            from chat_actions import execute_todo_add
            from focus_todo import FocusTodoStore

            today = c.local_now().date()
            todo_store = FocusTodoStore(c.store.root)
            ok, feedback = execute_todo_add(proposal, todo_store=todo_store, day=today)
            c.panel.status.setText(feedback)
            if not ok:
                return False
            self._reload_focus_todo_section(c.focus_dialog, today)
            self._refresh_panel_journal(c.panel)
            if c.active_mode == "normal" and not is_bubble_suppressed(self._dnd_snapshot()):
                c.pet.bubble.say(feedback, 5)
            return True
        return False

    def cancel_chat(self) -> bool:
        """立刻取消当前在途生成或分句交付，清理预览并恢复发送状态。"""
        c = self.controller
        pending_kind = (c.bridge.pending or {}).get("kind") if c.bridge.busy else None
        if c.bridge.busy and pending_kind == "chat":
            req_id = c.bridge.sequence
            c.discarded_request = max(c.discarded_request, req_id)
            c.delivery.cancel()
            c._clear_stream_preview()
            c.stop_voice()
            c.bridge.cancel()
            c.panel.finish_quoted_turn(req_id, failed=True)
            c.panel.busy(False)
            c.panel.status.setText("已停下生成，随时可以继续聊。")
            c.pet.set_pose("idle", 2, gesture=False)
            return True
        if c.delivery.active:
            c.delivery.cancel()
            c._clear_stream_preview()
            c.stop_voice()
            c.panel.status.setText("已停下播报，随时可以继续聊。")
            return True
        return False

    def regenerate_last_reply(self) -> bool:
        """基于上一轮用户输入重新生成回复，不重复写入用户消息。"""
        c = self.controller
        if not c.chat_available or c.bridge.busy:
            return False
        payload = c._last_chat_payload
        if payload is None:
            for row in reversed(c.store.records):
                if isinstance(row, dict) and row.get("role") == "user" and str(row.get("text") or "").strip():
                    payload = {
                        "text": str(row["text"]),
                        "archive_quote": row.get("archive_quote"),
                        "images": [],
                    }
                    break
        if not payload or not str(payload.get("text") or "").strip():
            c.panel.status.setText("还没有可以重新生成的上一轮对话哦。")
            return False
        ok = c.chat(
            payload["text"],
            archive_quote=payload.get("archive_quote"),
            already_saved=True,
            images=payload.get("images") or None,
        )
        if ok:
            c.panel.status.setText("正在请 Miku 换一种说法…")
        return bool(ok)

    def summarize_today(self) -> str:
        """本地离线汇总今日番茄钟专注、今日待办、今日日程、按日听歌、今日花笺与聊天消息数，并支持一键记手账。"""
        c = self.controller
        wall = c.local_now()
        today_iso = wall.date().isoformat()
        focus_rounds = 0
        focus_minutes = 0
        top_song: tuple[str, float] | None = None
        todos_done = 0
        todos_total = 0
        todos_done_titles: list[str] = []
        try:
            from desktop_memory import DesktopMemory

            mem = DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))
            with mem.open() as (db, _):
                row = db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(minutes), 0) FROM journal_focus WHERE day = ?",
                    (today_iso,),
                ).fetchone()
                if row:
                    focus_rounds, focus_minutes = int(row[0] or 0), int(row[1] or 0)
            top_song = mem.top_song_for_day(today_iso)
            todos_done, todos_total, todos_done_titles = mem.day_todos_summary(today_iso)
        except Exception as exc:
            log_exception_throttled(
                "scene",
                "summarize_today_memory",
                exc,
                context="DesktopMemory summary query",
            )

        qq_track = c.qq_monitor.track if c.qq_monitor is not None else None
        if top_song is None and qq_track is not None and qq_track.title:
            top_song = (str(qq_track.title), 0.0)

        today_agenda = self._collect_today_agenda_items(day=wall.date(), include_acknowledged=True)

        lot_rec = c.lot_store.today_record(wall) if hasattr(c, "lot_store") else None
        today_msgs = 0
        for rec in c.store.records:
            if not isinstance(rec, dict) or rec.get("source") == "summary":
                continue
            stamp = str(rec.get("time") or "")
            if not stamp or stamp.startswith(today_iso):
                today_msgs += 1

        lines = [f"这是今天（{today_iso}）的陪伴小结～"]
        if focus_rounds > 0:
            hours, rem = divmod(focus_minutes, 60)
            span = (
                f"{hours} 小时 {rem} 分钟"
                if hours and rem
                else f"{hours} 小时"
                if hours
                else f"{focus_minutes} 分钟"
            )
            lines.append(f"• 专注读书：完成了 {focus_rounds} 轮，一共 {span}")
        else:
            lines.append("• 专注读书：今天还没开启番茄钟，随时可以陪你开始")
        if todos_done > 0:
            sample = "、".join(f"「{t}」" for t in todos_done_titles[:2])
            tail = f"（{sample}）" if sample else ""
            lines.append(f"• 今日小目标：完成了 {todos_done}/{todos_total} 项{tail}")
        elif todos_total > 0:
            lines.append(f"• 今日小目标：列了 {todos_total} 项待办，按自己的节奏慢慢推进就好")
        if today_agenda:
            ag_names = "、".join(
                f"{item['time']} {item['text']}" if item.get("time") else str(item.get("text", ""))
                for item in today_agenda[:2]
            )
            extra = f" 等 {len(today_agenda)} 项" if len(today_agenda) > 2 else ""
            lines.append(f"• 今日日程：{ag_names}{extra}")
        if top_song:
            song_title, song_sec = top_song
            if song_sec >= 60:
                lines.append(f"• 最常一起听：《{song_title}》（约 {max(1, round(song_sec / 60))} 分钟）")
            else:
                lines.append(f"• 最近一起听：《{song_title}》")
        else:
            lines.append("• 音乐时刻：等我们一起挑一首喜欢的歌")
        if lot_rec and lot_rec.get("lot") is not None:
            lot = lot_rec["lot"]
            lines.append(f"• 今日花笺：{lot.flower}（{lot.rank}）——{lot.language}")
        else:
            lines.append("• 今日花笺：今天还没抽签，可以点「今日花笺」看看")
        lines.append(f"• 今日闲聊：我们一起留下了 {today_msgs} 条消息♪")
        summary = "\n".join(lines)

        c.save_chat_message("assistant", summary, source="summary")
        c.panel.redraw()
        if hasattr(c.panel, "offer_summary_journal"):
            c.panel.offer_summary_journal(f"【今日小结 · {today_iso}】\n" + "\n".join(lines[1:]))
        c.panel.status.setText("已生成今日陪伴小结，点右下角「记入手账」可一键收藏♪")
        if c.active_mode == "normal" and not is_bubble_suppressed(self._dnd_snapshot()):
            c.pet.set_pose("happy", 3, gesture=False)
            c.pet.bubble.say("今天的陪伴小结整理好啦，辛苦了♪", 5)
        return summary

    def action_status(self, text: str) -> None:
        c = self.controller
        c.action_feedback_timer.stop()
        c.panel.status.setText(text)
        if c.action_picker is not None:
            c.action_picker.status.setText(text)

    @staticmethod
    def _lookup_skin_action(pet: Any, action: str) -> Any:
        spec = get_skin_spec(pet_skin_key(pet))
        found = spec.actions.get(action)
        if found is not None:
            return found
        return get_skin_spec("pajama").actions.get(action)

    def interrupt_action_feedback(self) -> None:
        c = self.controller
        if c.feedback_action is None:
            return
        act_spec = self._lookup_skin_action(c.pet, c.feedback_action)
        label = ACTION_LABELS.get(c.feedback_action) or (act_spec.label if act_spec is not None else "动作")
        c.feedback_action = None
        c.action_feedback_timer.stop()
        labels = [c.panel.status]
        if c.action_picker is not None:
            labels.append(c.action_picker.status)
        for target in labels:
            if target.text() in ("正在播放：" + label, "已暂停：" + label + "。显示 Miku 后继续。"):
                target.setText("已结束：" + label)

    def finish_action_feedback(self) -> None:
        c = self.controller
        if c.closing or c.feedback_action is None:
            return
        act_spec = self._lookup_skin_action(c.pet, c.feedback_action)
        label = ACTION_LABELS.get(c.feedback_action) or (act_spec.label if act_spec is not None else "动作")
        playing = "正在播放：" + label
        paused = "已暂停：" + label + "。显示 Miku 后继续。"
        completed = "已完成：" + label + "。可以再选一个动作。"
        if act_spec is not None:
            unfinished = c.pet.pajama_action == c.feedback_action
        else:
            duration = MotionEngine.ACTION_DURATIONS.get(c.feedback_action, 0.4) + 0.7
            elapsed = c.pet.motion.time - c.feedback_started_at
            unfinished = elapsed < duration or c.pet.pending_action == c.feedback_action
        if unfinished:
            message = playing if c.pet.isVisible() and c.pet.timer.isActive() else paused
            c.action_feedback_timer.start(500)
        else:
            message = completed
            c.feedback_action = None
        targets = [c.panel.status]
        if c.action_picker is not None:
            targets.append(c.action_picker.status)
        for target in targets:
            if target.text() in (playing, paused):
                target.setText(message)

    def play_pet_action(self, action: str) -> bool:
        c = self.controller
        spec = get_skin_spec(pet_skin_key(c.pet))
        pajama_actions = get_skin_spec("pajama").actions
        act_spec = spec.actions.get(action)
        is_mv = act_spec is not None or action in pajama_actions
        if c.active_mode != "normal" or (not is_mv and action not in ACTION_LABELS):
            return False
        if is_mv and (not c.pet.is_pajama or act_spec is None):
            return False
        c.pet_interaction()
        blocked = native.desktop_locked() or c._is_fullscreen_blocked()
        c.speech_suppressed = c.pet.ambient_suppressed = bool(blocked)
        if blocked:
            c.action_status("当前处于全屏或锁屏隐藏状态，返回桌面后即可播放动作。")
            return False
        c.set_hidden(False)
        c.pet.cancel_head_taps()
        c.pet.keep_on_screen()
        if c.pet.perform_action(action, manual=True, interrupt=True):
            c.pet.touch_mood.reset()
            label = act_spec.label if is_mv and act_spec is not None else ACTION_LABELS[action]
            c.action_status("正在播放：" + label)
            c.feedback_action = action
            c.feedback_started_at = c.pet.motion.time
            span = (
                act_spec.duration
                if is_mv and act_spec is not None
                else (MotionEngine.ACTION_DURATIONS.get(action, 0.4) + 0.7)
            )
            c.action_feedback_timer.start(round(1000 * span))
            if not is_bubble_suppressed(self._dnd_snapshot()):
                c.pet.bubble.say("♪ " + label, 2, animate_mouth=False)
            return True
        c.action_status("请先松开拖动，再选择小动作。")
        return False

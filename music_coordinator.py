"""收拢全平台 SMTC / QQ 音乐状态监测、单进程播放控制、歌单点唱与迷你播放器联动逻辑。"""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QSystemTrayIcon, QWidget

from audio_beat_meter import SongIntensityTracker
from miku_core.contracts import controller_settings
from miku_core.music_title import clean_music_title
from miku_core.runtime_log import log_exception_throttled
from miku_core.special_days import special_day_for_date
from miku_core.vocaloid_eggs import VocaloidEggRecognizer
from mini_player import MiniPlayer
from qq_music_controls import QQMusicControls
from qq_music_monitor import QQMusicMonitor, normalize_music_source
from qq_music_sync import QQMusicSync
from qq_playlist import QQPlaylistLauncher
from settings_store import MODES
from skin_manifest import skin_ui_theme_key
from sleep_schedule import in_sleep_hours

if TYPE_CHECKING:
    from miku_core.contracts import ControllerProtocol


class MusicCoordinator(QObject):
    """集中管理音乐联动状态机与迷你播放器，减轻 main.Controller 负担。"""

    _local_cover_finished = Signal(int)
    _local_cover_decoded = Signal(int, object, object, object)

    DEFAULT_PAUSE_GRACE_SECONDS = QQMusicSync.PAUSE_STANDBY_SECONDS
    ALL_MODE_NO_QQ_TIP = (
        "一键点唱仅支持打开 QQ 音乐自建歌单；使用网易云、酷狗、Spotify 或 Apple Music 等主流音乐播放器直接放歌，"
        "Miku 就会自动跟唱联动哦♪"
    )
    _SECURITY_ERROR_HINTS = ("安全限制", "UNC", "非法控制字符", "不能以 '-'")
    _MISSING_QQ_HINTS = (
        "未找到 QQ 音乐",
        "未在本机找到",
        "not_installed",
        "找不到 QQ 音乐",
        "启动 QQ 音乐歌单助手失败",
    )

    def __init__(
        self,
        controller: ControllerProtocol,
        *,
        monitor_cls=QQMusicMonitor,
        controls_cls=QQMusicControls,
        playlist_cls=QQPlaylistLauncher,
        pause_grace_seconds=None,
    ):
        super().__init__(controller if isinstance(controller, QObject) else None)
        self.controller: ControllerProtocol = controller
        settings = controller_settings(controller)
        resolved_grace = self._resolve_pause_grace(controller, settings, pause_grace_seconds)
        self.sync = QQMusicSync(pause_grace_seconds=resolved_grace)
        self.monitor = monitor_cls(self)
        self.controls = controls_cls(self)
        self.playlist = playlist_cls(self)
        # 将播放控制绑定到常驻监测器的单一双向会话，彻底消除第二个 PowerShell 进程。
        if hasattr(self.controls, "bind_monitor") and hasattr(self.monitor, "send_control_command"):
            self.controls.bind_monitor(self.monitor)
        self.music_source = "all"
        self.music_browser_smtc = False
        self.mini_player = None
        self.set_music_source(settings.get("music_source", "all"))
        self.set_allow_browser(settings.get("music_browser_smtc", False))

        self.observing = False
        self.mini_pause_until = 0.0
        self.mini_refresh_at = 0.0
        self.switch_from_focus_to_song = False
        # 居家睡衣切歌随机切换状态（仅自动或手动切歌时触发，暂停/恢复同首歌保持原动作）
        self._last_track_title = ""
        self._saw_changing = False
        self._manual_skip_at = -1e9
        self._manual_skip_consumed = True
        self._last_standby_state = False
        self._favorite_egg_day = ""
        self._favorite_song_cache = None
        self._last_favorite_bubble = None
        self._last_vocaloid_bubble = None
        # B8-2 统一三档曲风追踪器（外部 WASAPI 与本地翻唱共享）与 B11-2 经典 Vocaloid 曲名彩蛋
        self.intensity_tracker = SongIntensityTracker()
        self.vocaloid_eggs = VocaloidEggRecognizer()

        # 本机初音 SVC 翻唱联动状态（严格惰性初始化：sing_local_enabled=False 时零开销）
        self.cover_manager = None
        self._cover_player = None
        self._cover_track = None
        self._cover_paused_track = None
        self._cover_clip = None
        self._cover_playing = False
        self._cover_loading = False
        self._cover_play_gen = 0
        self._cover_started_at = 0.0
        self._cover_beat_timeline = ()
        self._cover_beat_fps = 30
        self._cover_library_dialog = None
        self._cover_learn_dialog = None

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.poll)

        self.monitor.playback_changed.connect(self.on_playback_changed)
        self.monitor.track_changed.connect(self.on_track_changed)
        self.playlist.finished.connect(self.on_playlist_finished)
        self._local_cover_finished.connect(self._on_local_cover_finished)
        self._local_cover_decoded.connect(self._on_local_cover_decoded)

    @staticmethod
    def _is_smoke_test(controller) -> bool:
        args = getattr(controller, "args", None)
        return bool(getattr(args, "smoke_test", False)) if args is not None else False

    def _is_closing(self) -> bool:
        return bool(self.controller.closing)

    def _active_mode(self) -> str:
        return str(getattr(self.controller, "active_mode", "normal"))

    def _panel(self):
        return getattr(self.controller, "panel", None)

    def _set_panel_status(self, text: str) -> None:
        panel = self._panel()
        if panel is not None and panel.status is not None and hasattr(panel.status, "setText"):
            panel.status.setText(text)

    def _pet(self):
        return getattr(self.controller, "pet", None)

    def _pet_bubble(self, pet=None):
        target = self._pet() if pet is None else pet
        return target.bubble if target is not None else None

    def _store_root(self):
        store = getattr(self.controller, "store", None)
        return getattr(store, "root", None) if store is not None else None

    def _monitor_state(self, default: str = "absent") -> str:
        return str(self.monitor.state if self.monitor is not None else default)

    def _monitor_track(self):
        return self.monitor.track if self.monitor is not None else None

    @staticmethod
    def _track_id(track) -> str:
        return str(getattr(track, "id", "") or "").strip() if track is not None else ""

    @staticmethod
    def _track_title(track) -> str:
        if track is None:
            return ""
        raw = str(getattr(track, "title", "") or "")
        artist = str(getattr(track, "artist", "") or "")
        source_app = str(getattr(track, "source_app", "") or "")
        return clean_music_title(raw, artist=artist, source_app=source_app)

    @staticmethod
    def _track_artist(track) -> str:
        return " ".join(str(getattr(track, "artist", "") or "").split()) if track is not None else ""

    @staticmethod
    def _track_source_app(track) -> str:
        return (getattr(track, "source_app", "") or "").strip() if track is not None else ""

    def _stop_singing_audio(self) -> None:
        scene_mgr = getattr(self.controller, "scene_manager", None)
        if scene_mgr is not None:
            scene_mgr.stop_singing_audio()

    def _dispatch_sync_singing_audio(self) -> None:
        sync_singing = getattr(self.controller, "sync_singing_audio", None)
        if callable(sync_singing):
            sync_singing()

    def _switch_companion_mode(self, mode: str) -> None:
        c = self.controller
        select_fn = getattr(c, "select_companion_mode", None)
        if callable(select_fn):
            select_fn(mode)
            return
        set_fn = getattr(c, "set_mode", None)
        if callable(set_fn):
            set_fn(mode)

    def _egg_preconditions_met(self, *, require_playing_state: bool = True) -> bool:
        c = self.controller
        if self._is_closing():
            return False
        if getattr(c, "manual_hidden", False) or getattr(c, "speech_suppressed", False) or getattr(c, "paused", False):
            return False
        if self._active_mode() not in ("normal", "sing"):
            return False
        if require_playing_state and self._monitor_state("unknown") != "playing":
            return False
        return True

    @classmethod
    def _resolve_pause_grace(cls, controller, settings, explicit):
        if explicit is not None:
            return max(QQMusicSync.PAUSE_SECONDS, float(explicit))
        configured = settings.get("pause_grace_seconds") if isinstance(settings, dict) else None
        if isinstance(configured, (int, float)) and not isinstance(configured, bool) and math.isfinite(configured):
            return max(QQMusicSync.PAUSE_SECONDS, float(configured))
        is_smoke = cls._is_smoke_test(controller)
        return QQMusicSync.PAUSE_SECONDS if is_smoke else cls.DEFAULT_PAUSE_GRACE_SECONDS

    def set_music_source(self, mode):
        """设置音乐联动来源：'all'（全平台 SMTC）或 'qq'（仅 QQ 音乐），并同步至监测器与控制器。"""
        normalized = normalize_music_source(mode)
        self.music_source = normalized
        if hasattr(self.monitor, "set_music_source"):
            self.monitor.set_music_source(normalized)
        if hasattr(self.controls, "set_music_source"):
            self.controls.set_music_source(normalized)
        if self.mini_player is not None and hasattr(self.mini_player, "set_source_label"):
            self.mini_player.set_source_label(self._track_source_app(self._monitor_track()), normalized)
        return normalized

    def set_allow_browser(self, enabled) -> bool:
        """热更新是否启用受控浏览器网页 SMTC 联动（随 settings['music_browser_smtc'] 同步）。"""
        flag = bool(enabled)
        self.music_browser_smtc = flag
        if hasattr(self.monitor, "set_allow_browser"):
            self.monitor.set_allow_browser(flag)
        return flag

    def attach_pet(self, pet):
        """在 Pet 窗口创建后挂载头顶小播放器并连接控制信号。"""
        self.mini_player = MiniPlayer(pet)
        self.mini_player.set_theme(skin_ui_theme_key(pet))
        self.mini_player.set_source_label(self._track_source_app(self.monitor.track), self.music_source)
        self.mini_player.set_track(self.monitor.track)
        self.mini_player.set_playback_state(self.monitor.state)
        self.monitor.track_changed.connect(self.mini_player.set_track)
        self.mini_player.command_requested.connect(self.on_mini_command)
        self.mini_player.volume_requested.connect(self._on_mini_volume_requested)
        if hasattr(self.mini_player, "learn_cover_requested"):
            self.mini_player.learn_cover_requested.connect(self.open_learn_cover_dialog)
        if hasattr(self.mini_player, "cover_library_requested"):
            self.mini_player.cover_library_requested.connect(self.open_cover_library_dialog)
        self.controls.capabilities_changed.connect(self.mini_player.set_controls)
        self.controls.volume_changed.connect(self.mini_player.set_volume)
        self.controls.failed.connect(self.mini_player.show_error)
        self.sync_sing_cover_settings()
        return self.mini_player

    # ---- 本机初音 SVC 翻唱联动（默认关闭、严格惰性加载） ----

    def _settings_dict(self) -> dict:
        return controller_settings(self.controller)

    def is_sing_cover_enabled(self) -> bool:
        return bool(self._settings_dict().get("sing_local_enabled", False))

    def ensure_cover_manager(self):
        if self.cover_manager is not None:
            return self.cover_manager
        from sing_cover_engine import DEFAULT_LOCAL_SING_URL, SingCoverManager

        settings = self._settings_dict()
        store_root = self._store_root()
        self.cover_manager = SingCoverManager(
            data_dir=store_root,
            base_url=str(settings.get("sing_local_url") or DEFAULT_LOCAL_SING_URL),
            service_dir=str(settings.get("sing_local_service_dir") or ""),
            enabled=self.is_sing_cover_enabled(),
            parent=self,
        )
        self.cover_manager.job_finished.connect(self._on_cover_job_finished)
        self.cover_manager.job_failed.connect(self._on_cover_job_failed)
        if hasattr(self.cover_manager, "job_cancelled"):
            self.cover_manager.job_cancelled.connect(self._on_cover_job_cancelled)
        if hasattr(self.cover_manager, "remix_finished"):
            self.cover_manager.remix_finished.connect(self._on_cover_remix_finished)
        if self.mini_player is not None and hasattr(self.mini_player, "bind_cover_manager"):
            self.mini_player.bind_cover_manager(self.cover_manager)
        return self.cover_manager

    def sync_sing_cover_settings(self) -> bool:
        """同步本机初音翻唱设置：关闭时零露出且立即停播/收起托管服务，开启时惰性初始化。"""
        settings = self._settings_dict()
        enabled = bool(settings.get("sing_local_enabled", False))
        if self.mini_player is not None and hasattr(self.mini_player, "set_sing_cover_enabled"):
            self.mini_player.set_sing_cover_enabled(enabled)
        if enabled:
            mgr = self.ensure_cover_manager()
            mgr.configure(
                enabled=True,
                base_url=str(settings.get("sing_local_url") or "http://127.0.0.1:9882"),
                service_dir=str(settings.get("sing_local_service_dir") or ""),
            )
            return True
        if self.is_local_cover_active():
            self.stop_local_cover()
        if self.cover_manager is not None:
            self.cover_manager.configure(enabled=False)
        return False

    def test_sing_cover_connection_async(self, base_url: str, service_dir: str, callback) -> None:
        mgr = self.ensure_cover_manager()
        mgr.check_health_async(
            base_url=base_url,
            service_dir=service_dir,
            auto_spawn=bool(str(service_dir or "").strip()),
            callback=callback,
        )

    def _play_music_voice_event(
        self,
        category: str,
        *,
        allow_in_sing: bool = True,
        text: str | None = None,
        emotion: str | None = None,
    ) -> bool:
        """向控制器 play_voice_event 安全透传动态事件文本与情绪，自动兼容旧签名 stub/mock。"""
        play_ev = getattr(self.controller, "play_voice_event", None)
        if not callable(play_ev):
            return False
        kwargs: dict = {"allow_in_sing": allow_in_sing}
        if isinstance(text, str) and text.strip():
            kwargs["text"] = text.strip()
        if isinstance(emotion, str) and emotion.strip():
            kwargs["emotion"] = emotion.strip()
        try:
            return bool(play_ev(category, **kwargs))
        except TypeError:
            try:
                return bool(play_ev(category, allow_in_sing=allow_in_sing))
            except TypeError:
                try:
                    return bool(play_ev(category))
                except TypeError:
                    return False

    def _on_cover_job_finished(self, track) -> None:
        title = self._track_title(track) or "新歌"
        display_title = title if len(title) <= 28 else title[:27].rstrip() + "…"
        msg = f"刚才那首《{display_title}》我练会啦，点歌单就可以让我唱给你听哦♪"
        self._show_egg_bubble(msg)
        self._play_music_voice_event("sing_cover_ready", allow_in_sing=True, text=msg, emotion="happy")
        self._set_panel_status(msg)

    def _on_cover_job_failed(self, error: str) -> None:
        self._set_panel_status(f"翻唱练歌未完成：{error}")

    def _on_cover_job_cancelled(self, message: str) -> None:
        self._set_panel_status(str(message or "已取消当前翻唱练歌任务。"))

    def _on_cover_remix_finished(self, track) -> None:
        """若当前正在播放同一首本地翻唱，实时混音生效后自动重载最新 _mix<rev>.wav。"""
        tid = self._track_id(track)
        if tid and self._cover_playing and self._track_id(self._cover_track) == tid:
            self.play_local_cover(track)

    def _submit_cover_payload(self, payload: dict) -> None:
        if not isinstance(payload, dict):
            return
        mgr = self.ensure_cover_manager()
        raw_pitch = payload.get("pitch_shift", 0)
        if isinstance(raw_pitch, str) and raw_pitch.strip().lower() == "auto":
            pitch_arg = "auto"
        else:
            try:
                pitch_arg = int(raw_pitch or 0)
            except (TypeError, ValueError):
                pitch_arg = 0
        from_capture = bool(payload.get("from_capture", False))
        clean_artist = " ".join(str(payload.get("artist") or "").split())
        clean_title = clean_music_title(str(payload.get("title") or ""), artist=clean_artist)
        ok, err = mgr.submit_cover_async(
            payload.get("audio_path", ""),
            title=clean_title,
            artist=clean_artist,
            pitch_shift=pitch_arg,
            from_capture=from_capture,
        )
        if ok:
            paused_external = False
            if from_capture and self._monitor_state() == "playing":
                try:
                    paused_external = bool(self.controls.request("pause"))
                except Exception:
                    paused_external = False
                if paused_external:
                    self.mini_pause_until = time.monotonic() + 12.0

            def _speak_cover_start() -> None:
                if not self._is_closing():
                    self._play_music_voice_event("sing_cover_start", allow_in_sing=True)

            if paused_external:
                # 边听边学录完提交后先暂停外部播放器，错峰 220ms 再播报提示语音防音乐盖过人声
                QTimer.singleShot(220, _speak_cover_start)
            else:
                _speak_cover_start()
        if ok:
            self._set_panel_status(f"已交给 Miku 练歌《{clean_title or '新歌'}》，练会后会轻轻提醒你♪")
        else:
            self._set_panel_status(err or "提交练歌任务失败")

    def _on_learn_dialog_closed(self, dlg) -> None:
        if self._cover_learn_dialog is dlg:
            self._cover_learn_dialog = None
        try:
            dlg.deleteLater()
        except Exception as exc:
            log_exception_throttled("music_coordinator", "learn_dlg_delete", exc, context="释放学歌弹窗失败")

    def _on_cover_track_deleting(self, track_id: str) -> None:
        """删除曲目文件前先停播同 ID 本地翻唱并清空暂停态，释放音频文件句柄。"""
        tid = str(track_id or "").strip()
        if not tid:
            return
        cur_id = self._track_id(self._cover_track) or None
        paused_id = self._track_id(self._cover_paused_track) or None
        if tid in (cur_id, paused_id):
            self.stop_local_cover(keep_paused=False)
            self.sync_mini_player()
            self._dispatch_sync_singing_audio()

    def open_learn_cover_dialog(self, *, retrain_track=None, parent=None):
        """打开「边听边学 / 移调提交」弹窗，自动带入当前 SMTC 曲名或重练曲目信息。"""
        from sing_cover_ui import LearnCoverDialog

        # 关闭并销毁先前遗留的弹窗与录音采集器，绝不泄漏旧弹窗和 WASAPI 句柄
        prev_dlg = self._cover_learn_dialog
        if prev_dlg is not None:
            self._cover_learn_dialog = None
            try:
                prev_dlg.reject()
            except Exception:
                try:
                    prev_dlg.close()
                except Exception as exc:
                    log_exception_throttled("music_coordinator", "prev_learn_dlg_close", exc, context="关闭旧学歌弹窗失败")
            try:
                prev_dlg.deleteLater()
            except Exception as exc:
                log_exception_throttled("music_coordinator", "prev_learn_dlg_delete", exc, context="释放旧学歌弹窗失败")

        mgr = self.ensure_cover_manager()
        if retrain_track is not None:
            init_title = self._track_title(retrain_track)
            init_artist = self._track_artist(retrain_track)
            init_source = str(retrain_track.source_path or "")
            init_pitch = int(retrain_track.pitch_shift or 0)
            rec_pitch = retrain_track.recommended_pitch
            rec_hint = str(retrain_track.pitch_hint or "")
        else:
            mon_track = self._monitor_track()
            init_title = self._track_title(mon_track)
            init_artist = self._track_artist(mon_track)
            init_source = ""
            init_pitch = "auto"
            rec_pitch = None
            rec_hint = ""
        dlg_parent = parent or self._panel()
        try:
            dlg = LearnCoverDialog(
                capture_dir=mgr.capture_dir,
                initial_title=init_title,
                initial_artist=init_artist,
                initial_source_path=init_source,
                initial_pitch=init_pitch,
                cover_manager=mgr,
                recommended_pitch=rec_pitch,
                pitch_hint=rec_hint,
                parent=dlg_parent,
            )
        except TypeError:
            dlg = LearnCoverDialog(
                capture_dir=mgr.capture_dir,
                initial_title=init_title,
                initial_artist=init_artist,
                initial_source_path=init_source,
                initial_pitch=0 if init_pitch == "auto" else init_pitch,
                parent=dlg_parent,
            )
        dlg.cover_submitted.connect(self._submit_cover_payload)
        dlg.finished.connect(lambda _res, d=dlg: self._on_learn_dialog_closed(d))
        self._cover_learn_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def open_cover_library_dialog(self, *, parent=None):
        """打开宣纸青绿《Miku 翻唱歌单》管理与点播弹窗。"""
        from sing_cover_ui import CoverLibraryDialog

        mgr = self.ensure_cover_manager()
        if self._cover_library_dialog is None:
            dlg = CoverLibraryDialog(
                mgr,
                parent=parent or self._panel(),
            )
            dlg.play_requested.connect(self.play_local_cover)
            dlg.learn_new_requested.connect(self.open_learn_cover_dialog)
            dlg.retrain_requested.connect(lambda tr: self.open_learn_cover_dialog(retrain_track=tr))
            if hasattr(dlg, "track_deleting"):
                dlg.track_deleting.connect(self._on_cover_track_deleting)
            self._cover_library_dialog = dlg
        else:
            self._cover_library_dialog.refresh()
        self._cover_library_dialog.show()
        self._cover_library_dialog.raise_()
        self._cover_library_dialog.activateWindow()
        return self._cover_library_dialog

    @staticmethod
    def _compute_beat_timeline(
        pcm_bytes: bytes,
        sample_rate: int,
        channels: int,
        *,
        fps: int = 30,
    ) -> tuple[tuple[float, float], ...]:
        """复用 audio_beat_meter.BeatAnalyzer 离线轻量计算 30fps (sound_level, beat_pulse) 节拍序列。"""
        if not pcm_bytes or sample_rate <= 0 or channels <= 0 or fps <= 0:
            return ()
        from audio_beat_meter import BeatAnalyzer

        analyzer = BeatAnalyzer(sample_rate=sample_rate)
        frame_bytes = channels * 2
        total_frames = len(pcm_bytes) // frame_bytes
        if total_frames <= 0:
            return ()
        frames_per_step = max(1, int(round(sample_rate / float(fps))))
        step_bytes = frames_per_step * frame_bytes
        timeline: list[tuple[float, float]] = []
        mv = memoryview(pcm_bytes)
        pos = 0
        aligned_end = total_frames * frame_bytes
        while pos < aligned_end:
            end = min(aligned_end, pos + step_bytes)
            lvl, pulse = analyzer.push_pcm_int16(mv[pos:end], channels=channels)
            timeline.append((round(max(0.0, min(1.0, float(lvl))), 4), round(max(0.0, min(1.0, float(pulse))), 4)))
            pos = end
        return tuple(timeline)

    def _ensure_cover_player(self):
        if self._cover_player is None:
            from native_audio import NativeAudioPlayer

            self._cover_player = NativeAudioPlayer(name="MikuSingCover")
        return self._cover_player

    def _emit_cover_finished(self, gen: int) -> None:
        try:
            self._local_cover_finished.emit(int(gen))
        except RuntimeError:
            pass

    def _on_local_cover_finished(self, gen: int) -> None:
        if int(gen) != int(self._cover_play_gen):
            return
        finished_title = self._track_title(self._cover_track)
        self.stop_local_cover()
        if self._is_closing():
            return
        self._stop_singing_audio()
        # 翻唱自然唱完且无外部音乐播放时，优雅退出唱歌模式回归日常，绝不紧接着触发内置 spring-hum 哼唱
        if self._active_mode() == "sing" and self._monitor_state() != "playing":
            self._switch_companion_mode("normal")
        self.sync_mini_player()
        if finished_title:
            self._set_panel_status(f"♪ 《{finished_title}》唱完啦～")

    def has_paused_local_cover(self) -> bool:
        """当前是否存在处于暂停保留态的本地翻唱曲目。"""
        return self._cover_paused_track is not None

    def is_local_cover_active(self) -> bool:
        """本地翻唱处于播放、异步解码加载或暂停态任一状态即为真。"""
        return bool(self.is_local_cover_playing() or self.has_paused_local_cover() or self._cover_loading)

    def sync_cover_volume(self, volume: int) -> None:
        """供全局语音音量滑块同步调整正在播放的本地翻唱播放器与小播放器音量。"""
        try:
            vol = max(0, min(100, int(volume)))
        except (TypeError, ValueError):
            return
        if self._cover_player is not None:
            try:
                self._cover_player.set_volume(vol)
            except Exception as exc:
                log_exception_throttled("music_coordinator", "cover_set_volume", exc, context="调整翻唱音量失败")
        if self.mini_player is not None and self.is_local_cover_active():
            self.mini_player.set_volume(vol)

    def is_local_cover_playing(self) -> bool:
        if not self._cover_playing or self._cover_track is None or self._cover_clip is None:
            return False
        player = self._cover_player
        if player is not None and player.is_playing():
            return True
        # 无音频硬件（如 offscreen 单测）下按墙钟时长自动判定自然结束
        elapsed = time.monotonic() - self._cover_started_at
        if elapsed >= float(self._cover_clip.duration) + 0.12:
            self.stop_local_cover()
            return False
        return True

    def _local_cover_position(self, now: float | None = None) -> float | None:
        if not self._cover_playing or self._cover_clip is None:
            return None
        player = self._cover_player
        if player is not None and player.is_playing():
            hw_pos = player.playback_position_seconds()
            if hw_pos is not None:
                return max(0.0, float(hw_pos))
        ts = time.monotonic() if now is None else float(now)
        return max(0.0, ts - self._cover_started_at)

    def local_cover_audio_sample(self, now: float | None = None) -> tuple[float | None, float]:
        """与 pet_skin_pipeline._sample_sing_audio 对齐的本地翻唱采样契约，融合口型包络并保留鼓点脉冲。"""
        if not self.is_local_cover_playing() or self._cover_clip is None:
            return None, 0.0
        pos = self._local_cover_position(now)
        if pos is None or pos >= float(self._cover_clip.duration) + 0.08:
            return None, 0.0
        mouth = max(0.0, min(1.0, float(self.local_cover_mouth_level(now))))
        timeline = self._cover_beat_timeline
        if not timeline:
            return mouth, 0.0
        fpos = pos * float(self._cover_beat_fps)
        idx = int(fpos)
        if idx >= len(timeline):
            idx = len(timeline) - 1
        lvl0, pulse0 = timeline[idx]
        if idx + 1 < len(timeline):
            frac = fpos - idx
            lvl1, pulse1 = timeline[idx + 1]
            lvl = lvl0 + (lvl1 - lvl0) * frac
            pulse = pulse0 + (pulse1 - pulse0) * frac
        else:
            lvl, pulse = lvl0, pulse0
        # 融合翻唱真声波口型包络与节拍响度：让人声开口包络真正驱动口型，同时保留 BeatAnalyzer 鼓点脉冲
        lvl_f = max(0.0, min(1.0, float(lvl)))
        fused_level = max(mouth, mouth * 0.65 + lvl_f * 0.35) if mouth > 0.01 else (lvl_f * 0.35)
        return max(0.0, min(1.0, fused_level)), max(0.0, min(1.0, float(pulse)))

    def local_cover_mouth_level(self, now: float | None = None) -> float:
        """返回本地翻唱当前 30fps 真声波口型开合度 [0.0, 1.0]；未播返回 0.0。"""
        if not self.is_local_cover_playing() or self._cover_clip is None:
            return 0.0
        player = self._cover_player
        if player is not None and player.is_playing():
            hw_mouth = player.current_mouth_level()
            if hw_mouth is not None:
                return max(0.0, min(1.0, float(hw_mouth)))
        pos = self._local_cover_position(now)
        if pos is None or not self._cover_clip.envelope:
            return 0.0
        from lip_sync import RMS_FPS, sample_envelope

        return float(sample_envelope(self._cover_clip.envelope, pos, fps=RMS_FPS))

    def local_cover_mouth_shape(self, now: float | None = None) -> tuple[float, float]:
        """返回本地翻唱当前 30fps 准元音口型 (open_level, width_scale)；未播返回 (0.0, 1.0)。"""
        if not self.is_local_cover_playing() or self._cover_clip is None:
            return (0.0, 1.0)
        player = self._cover_player
        if player is not None and player.is_playing():
            shape_fn = getattr(player, "current_mouth_shape", None)
            if callable(shape_fn):
                raw_open, raw_width = shape_fn()
                open_v = max(0.0, min(1.0, float(raw_open)))
                width_v = max(0.76, min(1.18, float(raw_width))) if open_v >= 0.04 else 1.0
                return (open_v, width_v)
        pos = self._local_cover_position(now)
        if pos is None or not self._cover_clip.envelope:
            return (0.0, 1.0)
        from lip_sync import RMS_FPS, sample_envelope, sample_width_envelope

        open_v = float(sample_envelope(self._cover_clip.envelope, pos, fps=RMS_FPS))
        if open_v < 0.04 or not self._cover_clip.width_envelope:
            return (open_v, 1.0)
        width_v = float(sample_width_envelope(self._cover_clip.width_envelope, pos, fps=RMS_FPS))
        return (open_v, width_v)

    def current_mouth_shape(self, now: float | None = None) -> tuple[float, float]:
        """与音频播放器对齐的当前口型查询别名，转发至 local_cover_mouth_shape。"""
        return self.local_cover_mouth_shape(now)

    def _start_decoded_cover(self, play_gen: int, resolved, clip, timeline) -> None:
        mgr = self.ensure_cover_manager()
        self._stop_singing_audio()

        settings = self._settings_dict()
        vol = max(0, min(100, int(settings.get("volume", 65) or 65)))
        self._cover_loading = False
        self._cover_track = resolved
        self._cover_paused_track = None
        self._cover_clip = clip
        self._cover_beat_timeline = timeline
        self._cover_started_at = time.monotonic()
        self._cover_playing = True
        self.intensity_tracker.reset()

        player = self._ensure_cover_player()
        stream_gen = player.begin_stream(volume=vol)
        player.enqueue_pcm(
            clip,
            volume=vol,
            gen=stream_gen,
            on_finished=lambda g=play_gen: self._emit_cover_finished(g),
        )

        mgr.store.record_play(resolved.id)
        mgr.library_changed.emit()

        if self.mini_player is not None:
            if hasattr(self.mini_player, "set_local_cover_active"):
                self.mini_player.set_local_cover_active(
                    resolved.title,
                    True,
                    duration=clip.duration,
                    position=0.0,
                )
            self.mini_player.set_volume(vol)
        self.sync_mini_player()

        self._set_panel_status(f"♪ Miku 正在为你唱《{resolved.title}》…")
        self.maybe_announce_vocaloid_track(
            self._track_title(resolved),
            artist=self._track_artist(resolved),
            source="local_cover",
        )

    def _on_local_cover_decoded(self, gen: int, resolved, clip, timeline) -> None:
        if int(gen) != int(self._cover_play_gen) or self._is_closing():
            return
        self._cover_loading = False
        if self._active_mode() != "sing":
            self.stop_local_cover()
            return
        if clip is None or clip.duration <= 0.0:
            self.stop_local_cover()
            self._set_panel_status(f"无法解码翻唱音频《{self._track_title(resolved)}》，请检查文件是否完整。")
            return
        self._start_decoded_cover(int(gen), resolved, clip, timeline)

    def play_local_cover(self, track, *, async_decode: bool | None = None) -> bool:
        """播放指定已学会的本地初音翻唱曲目，支持后台线程无阻塞解码并同步驱动口型与鼓点。"""
        c = self.controller
        if self._is_closing():
            return False
        mgr = self.ensure_cover_manager()
        resolved = mgr.store.get_track(track) if isinstance(track, str) else track
        if resolved is None or not resolved.audio_path:
            return False
        if not Path(str(resolved.audio_path)).is_file():
            return False

        # 若当前正处于专注读书（番茄钟未结束），先优雅退出专注再切入唱歌模式，防被 sync_mini_player 秒掐
        pomo = getattr(c, "pomodoro", None)
        in_focus = (
            self._active_mode() == "focus"
            or (pomo is not None and pomo.phase != "idle")
        )
        if in_focus:
            if pomo is not None:
                self.stop_local_cover()
                self._switch_companion_mode("sing")
                pomo.stop()
            if self._active_mode() == "focus":
                self._set_panel_status("当前正在专注读书，请先结束番茄钟后再播放翻唱哦♪")
                return False

        use_async = (
            not self._is_smoke_test(c)
            if async_decode is None
            else bool(async_decode)
        )

        # 停止旧翻唱，切入唱歌模式后立刻停掉内置清唱循环，防止双轨叠加
        self.stop_local_cover()
        if self._active_mode() != "sing":
            self._switch_companion_mode("sing")
        self._stop_singing_audio()

        self._cover_play_gen += 1
        play_gen = self._cover_play_gen
        beat_fps = self._cover_beat_fps
        audio_path = str(resolved.audio_path)

        if not use_async:
            from native_audio import decode_audio_to_pcm

            clip = decode_audio_to_pcm(audio_path, extract_envelope=True)
            if clip is None or clip.duration <= 0.0:
                return False
            timeline = self._compute_beat_timeline(clip.pcm, clip.sample_rate, clip.channels, fps=beat_fps)
            self._start_decoded_cover(play_gen, resolved, clip, timeline)
            return True

        self._cover_loading = True
        self._cover_track = resolved
        self._cover_paused_track = None
        if self.mini_player is not None and hasattr(self.mini_player, "set_local_cover_active"):
            self.mini_player.set_local_cover_active(
                resolved.title,
                True,
                duration=resolved.duration_sec or None,
                position=0.0,
            )
        self.sync_mini_player()
        self._set_panel_status(f"♪ 正在准备翻唱《{resolved.title}》…")

        def _decode_worker() -> None:
            clip = None
            timeline: tuple[tuple[float, float], ...] = ()
            try:
                from native_audio import decode_audio_to_pcm

                clip = decode_audio_to_pcm(audio_path, extract_envelope=True)
                if clip is not None and clip.duration > 0.0:
                    timeline = self._compute_beat_timeline(
                        clip.pcm,
                        clip.sample_rate,
                        clip.channels,
                        fps=beat_fps,
                    )
            except Exception:
                clip = None
                timeline = ()
            try:
                self._local_cover_decoded.emit(play_gen, resolved, clip, timeline)
            except RuntimeError:
                pass

        threading.Thread(
            target=_decode_worker,
            name=f"MikuCoverDecode-{play_gen}",
            daemon=True,
        ).start()
        return True

    def stop_local_cover(self, *, keep_paused: bool = False) -> None:
        """立即停止本地翻唱播放并复位迷你播放器与采样状态。"""
        self._cover_play_gen += 1
        if self._cover_player is not None:
            try:
                self._cover_player.stop()
            except Exception as exc:
                log_exception_throttled("music_coordinator", "cover_stop", exc, context="停止翻唱播放失败")
        prev_track = self._cover_track or self._cover_paused_track
        self._cover_loading = False
        self._cover_playing = False
        self._cover_track = None
        self._cover_clip = None
        self._cover_beat_timeline = ()
        self._cover_paused_track = prev_track if keep_paused else None
        self.intensity_tracker.reset()
        if self.mini_player is not None and hasattr(self.mini_player, "set_local_cover_active"):
            if keep_paused and prev_track is not None:
                self.mini_player.set_local_cover_active(
                    prev_track.title,
                    False,
                    duration=prev_track.duration_sec or None,
                    position=0.0,
                )
            else:
                self.mini_player.set_local_cover_active(None, False)

    def play_local_cover_by_query(self, query: str):
        """供聊天点唱调用：若启用本地翻唱且歌单命中曲目则优先播放，否则返回 None 无缝回落原唱歌流程。"""
        if not self.is_sing_cover_enabled():
            return None
        clean = str(query or "").strip()
        if not clean:
            return None
        mgr = self.ensure_cover_manager()
        matched = mgr.store.find_by_query(clean)
        if matched is None:
            return None
        if self.play_local_cover(matched):
            return matched
        return None

    def _cycle_local_cover(self, step: int) -> bool:
        mgr = self.ensure_cover_manager()
        tracks = mgr.store.list_tracks(favorites_first=True)
        if not tracks:
            return False
        cur = self._cover_track or self._cover_paused_track
        cur_idx = 0
        if cur is not None:
            for idx, tr in enumerate(tracks):
                if tr.id == cur.id:
                    cur_idx = idx
                    break
        nxt = tracks[(cur_idx + step) % len(tracks)]
        self.reroll_pajama_music_action()
        return self.play_local_cover(nxt)

    def _on_mini_volume_requested(self, vol: int) -> None:
        if self.is_local_cover_active():
            self.sync_cover_volume(vol)
            return
        self.controls.set_volume(vol)

    def sync_player_theme(self):
        """将头顶小播放器外观与当前服装主题保持同步。"""
        if self.mini_player is None:
            return
        self.mini_player.set_theme(skin_ui_theme_key(self._pet()))

    def reroll_pajama_music_action(self):
        """切歌时触发居家睡衣在「拿麦唱歌」与「打 DJ 搓盘」之间随机切换动作。"""
        pet = self._pet()
        if pet is None or not pet.is_pajama or pet.pajama_renderer is None:
            return None
        chosen = pet.pajama_renderer.pick_music_action()
        if self.controller.active_mode == "sing":
            self.controller.update_mode_controls()
            pet.update()
        return chosen

    def _local_now(self) -> datetime:
        local_now_fn = getattr(self.controller, "local_now", None)
        return local_now_fn() if callable(local_now_fn) else datetime.now()

    def _today_iso(self) -> str:
        return self._local_now().date().isoformat()

    def _query_top_journal_song(self) -> str:
        """优雅容错查询记忆手账 journal_songs 中的 Top-1 常听单曲；无数据库文件时零写入返回空串。"""
        root = self._store_root()
        if not root:
            return ""
        settings = self._settings_dict()
        try:
            from desktop_memory import DesktopMemory
            mem = DesktopMemory(root, settings.get("bot_root", ""))
            db_path = mem.path
            if db_path is None or not db_path.is_file():
                return ""
            stat = db_path.stat()
            cache_key = (str(db_path), stat.st_mtime_ns, stat.st_size)
            if self._favorite_song_cache is not None and self._favorite_song_cache[0] == cache_key:
                return self._favorite_song_cache[1]
            with mem.open() as (db, _):
                rows = db.execute(
                    "SELECT title, seconds FROM journal_songs WHERE seconds > 0"
                ).fetchall()
            totals: dict[str, float] = {}
            for raw_t, raw_sec in rows:
                if not raw_t:
                    continue
                cleaned = clean_music_title(str(raw_t))
                if not cleaned:
                    continue
                totals[cleaned] = totals.get(cleaned, 0.0) + float(raw_sec or 0.0)
            top_title = min(totals.items(), key=lambda kv: (-kv[1], kv[0]))[0] if totals else ""
            self._favorite_song_cache = (cache_key, top_title)
            return top_title
        except Exception:
            return ""

    @staticmethod
    def _present_sing_bubble(bubble, text: str, seconds: int = 6) -> bool:
        """在唱歌模式下温柔展示简短彩蛋气泡（不张嘴且自动避让小播放器）。"""
        try:
            if hasattr(bubble, "_clear_movie"):
                bubble._clear_movie()
            if hasattr(bubble, "_apply_edge_margins"):
                bubble._apply_edge_margins("bottom")
            label = getattr(bubble, "label", None)
            if label is None:
                return False
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            label.setMinimumSize(0, 0)
            label.setMaximumSize(270, 16777215)
            label.setText(text)
            if hasattr(bubble, "_refit_text_geometry"):
                bubble._refit_text_geometry(text)
            else:
                owner = getattr(bubble, "owner", None)
                area_w = owner.area().width() if (owner is not None and hasattr(owner, "area")) else 320
                width = min(305, max(1, area_w - 16))
                bubble.setMinimumSize(0, 0)
                bubble.setMaximumSize(16777215, 16777215)
                bubble.setFixedWidth(width)
                if bubble.layout() is not None:
                    bubble.layout().activate()
                    height = bubble.layout().heightForWidth(width)
                    if height <= 0:
                        height = bubble.sizeHint().height()
                else:
                    height = bubble.sizeHint().height()
                bubble.resize(width, max(1, height))
            if hasattr(bubble, "reposition"):
                bubble.reposition()
            bubble.show()
            bubble.raise_()
            timer = getattr(bubble, "timer", None)
            if timer is not None:
                timer.start(int(1000 * seconds))
            return True
        except Exception:
            return False

    def _show_egg_bubble(self, text: str) -> bool:
        pet = self._pet()
        bubble = self._pet_bubble(pet)
        if bubble is None:
            return False
        if hasattr(pet, "isVisible") and callable(pet.isVisible) and not pet.isVisible():
            return False
        invoked = False
        if callable(bubble.say):
            try:
                bubble.say(text, 6, animate_mouth=False)
            except TypeError:
                bubble.say(text, 6)
            invoked = True
        if self._active_mode() == "sing" and isinstance(bubble, QWidget) and not bubble.isVisible():
            return self._present_sing_bubble(bubble, text, seconds=6)
        return invoked

    def maybe_announce_favorite_track(self, track) -> bool:
        """今天首次播放用户记忆手账 Top-1 常听单曲时，触发一次温柔彩蛋气泡（每天最多一次防刷屏）。"""
        if not self._egg_preconditions_met(require_playing_state=True):
            return False
        title = self._track_title(track)
        if not title:
            return False
        today = self._today_iso()
        if self._favorite_egg_day == today:
            return False
        top_title = self._query_top_journal_song()
        if not top_title or top_title.casefold() != title.casefold():
            return False
        display_title = title if len(title) <= 28 else title[:27].rstrip() + "…"
        text = f"呀，又是你最常循环的这首《{display_title}》呢♪"
        if not self._show_egg_bubble(text):
            return False
        self._favorite_egg_day = today
        self._last_favorite_bubble = (title, text, time.monotonic())
        return True

    def maybe_announce_vocaloid_track(
        self,
        title: str,
        *,
        artist: str = "",
        source: str = "external",
    ) -> bool:
        """命中 30 首经典 Vocaloid 曲目时轻柔弹出粉丝向气泡（严守三重冷却，绝不打断对话或已有提示）。"""
        c = self.controller
        if not self._egg_preconditions_met(require_playing_state=(source == "external")):
            return False

        clean_artist = " ".join(str(artist or "").split())
        clean_title = clean_music_title(str(title or ""), artist=clean_artist)
        if not clean_title:
            return False

        now = time.monotonic()
        # 绝不打断正在进行的对话、分句播报、活跃语音或已展示的气泡提示
        bridge = getattr(c, "bridge", None)
        if bridge is not None and bridge.busy:
            return False
        delivery = getattr(c, "delivery", None)
        if delivery is not None and delivery.active:
            return False
        conv_busy = getattr(c, "conversation_busy", None)
        if callable(conv_busy):
            try:
                if conv_busy(now):
                    return False
            except Exception as exc:
                log_exception_throttled("music_coordinator", "conv_busy_check", exc, context="检测对话忙碌状态失败")
        if float(getattr(c, "voice_until", 0.0) or 0.0) > now:
            return False

        pet = self._pet()
        if pet is None:
            return False
        if hasattr(pet, "isVisible") and callable(pet.isVisible) and not pet.isVisible():
            return False
        if float(pet.talk_until or 0.0) > now:
            return False
        bubble = self._pet_bubble(pet)
        if bubble is None:
            return False
        if hasattr(bubble, "isVisible") and callable(bubble.isVisible) and bubble.isVisible():
            return False

        wall = self._local_now()
        today = wall.date().isoformat()
        assets_dir = getattr(pet, "assets_dir", None)
        spec = special_day_for_date(wall, assets_dir=assets_dir)
        special_day_key = spec.key if spec is not None else ""
        hit = self.vocaloid_eggs.match(
            clean_title,
            artist=clean_artist,
            source=source,
            now=now,
            day_iso=today,
            consume=False,
            special_day_key=special_day_key,
        )
        if hit is None:
            return False
        if not self._show_egg_bubble(hit.line):
            return False
        self.vocaloid_eggs.record_trigger(hit.song.song_id, now=now, day_iso=today)
        self._last_vocaloid_bubble = (clean_title, hit.line, now)
        # 仅在外部放歌且本地翻唱未播放时触发彩蛋动态语音，绝不因播放语音反手掐断正在唱的本地翻唱
        if source != "local_cover" and not self.is_local_cover_active():
            self._play_music_voice_event("vocaloid_egg", allow_in_sing=True, text=hit.line, emotion="happy")
        return True

    def on_track_changed(self, track):
        now = time.monotonic()
        title = self._track_title(track)
        source_app = self._track_source_app(track)
        try:
            self.controller.desktop_state.observe_music(self.monitor.state, title, now, source_app=source_app)
        except TypeError:
            self.controller.desktop_state.observe_music(self.monitor.state, title, now)
        if self.mini_player is not None and hasattr(self.mini_player, "set_source_label"):
            self.mini_player.set_source_label(source_app, self.music_source)
        if not title:
            return
        prev = self._last_track_title
        self._last_track_title = title
        should_switch_voice = False
        if prev and title != prev:
            self._saw_changing = False
            self.intensity_tracker.reset()
            if not self._manual_skip_consumed and (now - self._manual_skip_at) <= 3.5:
                self._manual_skip_consumed = True
            elif self.monitor.state in ("playing", "changing") or self.controller.active_mode == "sing":
                self.reroll_pajama_music_action()
                should_switch_voice = True
        fav_shown = self.maybe_announce_favorite_track(track)
        egg_shown = False
        if not fav_shown:
            artist = self._track_artist(track)
            egg_shown = self.maybe_announce_vocaloid_track(title, artist=artist, source="external")
        if should_switch_voice and not egg_shown:
            display_title = title if len(title) <= 28 else title[:27].rstrip() + "…"
            self._play_music_voice_event(
                "music_switch",
                allow_in_sing=True,
                text=f"切到这首《{display_title}》啦，一起听吧。",
                emotion="happy",
            )

    def can_follow(self):
        c = self.controller
        if c.store.settings["active_mode"] == "sleep" or c.transition_kind:
            return False
        wall = c.local_now()
        return not in_sleep_hours(wall) or c.store.settings["sleep_override_date"] == wall.date().isoformat()

    def sync_observer(self):
        c = self.controller
        settings = self._settings_dict()
        configured_source = normalize_music_source(settings.get("music_source", "all"))
        if configured_source != self.music_source:
            self.set_music_source(configured_source)
        configured_browser = bool(settings.get("music_browser_smtc", False))
        if configured_browser != self.music_browser_smtc:
            self.set_allow_browser(configured_browser)
        wanted = (
            not c.closing
            and not c.args.smoke_test
            and (
                c.store.settings["active_mode"] != "sleep" and not c.transition_kind
                or self.sync.pending is not None
            )
        )
        if wanted != self.observing:
            self.observing = wanted
            if wanted:
                self.monitor.start()
            else:
                self.monitor.stop()

    def arm_timer(self):
        self.sync_observer()
        deadline = self.sync.next_deadline
        if deadline is None:
            self.timer.stop()
        else:
            self.timer.start(max(1, math.ceil(1000 * (deadline - time.monotonic()))))

    @classmethod
    def _is_missing_qq_error(cls, reason: str) -> bool:
        text = str(reason or "").strip()
        if any(token in text for token in cls._SECURITY_ERROR_HINTS):
            return False
        if not text:
            return True
        return any(token in text for token in cls._MISSING_QQ_HINTS)

    def _format_sing_failure(self, reason: str) -> str:
        text = str(reason or "").strip()
        if self.music_source == "all" and self._is_missing_qq_error(text):
            return self.ALL_MODE_NO_QQ_TIP
        return text or "没能在 QQ 音乐中播放 Miku 歌单。"

    def request_sing(self):
        c = self.controller
        c.mode_actions[c.active_mode].setChecked(True)
        self.switch_from_focus_to_song = c.active_mode == "focus"
        if self.sync.pending is not None:
            return
        self.sync.request(time.monotonic())
        settings = self._settings_dict()
        qq_path = settings.get("qq_music_path", "")
        playlist_name = (settings.get("qq_playlist_name") or "").strip() or "Miku"
        c.mode_actions["sing"].setText(f"唱歌（正在打开 {playlist_name} 歌单…）")
        c.panel.status.setText(f"正在 QQ 音乐里打开「{playlist_name}」歌单…")
        self.arm_timer()
        try:
            started = self.playlist.start(qq_music_path=qq_path, playlist_name=playlist_name)
        except TypeError:
            started = self.playlist.start()
        if not started:
            raw_reason = getattr(self.playlist, "last_error", "")
            reason = (
                self.ALL_MODE_NO_QQ_TIP
                if self.music_source == "all" and self._is_missing_qq_error(raw_reason)
                else (raw_reason or "QQ 音乐歌单暂时无法打开，请稍后再试。")
            )
            self.on_playlist_finished(False, reason)

    def dismiss(self):
        c = self.controller
        self.stop_local_cover()
        if self.sync.pending is not None:
            self.playlist.cancel()
            c.panel.status.setText("已取消这次点唱。")
        self.sync.dismiss(time.monotonic())
        c.mode_actions["sing"].setText(MODES["sing"])
        self.arm_timer()

    def on_playback_changed(self, status):
        c = self.controller
        if c.closing:
            return
        now = time.monotonic()
        if status == "playing" and self.is_local_cover_active():
            # 外部音乐播放器开始放歌时，本地翻唱自动让位
            self.stop_local_cover()
        self.on_track_changed(self.monitor.track)
        if status == "changing":
            self._saw_changing = True
        elif status == "playing" and self._saw_changing:
            self._saw_changing = False
            # 无曲名元数据场景下的切歌兜底：若刚经历 changing->playing 且当前曲名为空且未被手动切歌吸收，则触发一次随机
            cur_title = self._track_title(self.monitor.track)
            if not cur_title:
                if not self._manual_skip_consumed and (now - self._manual_skip_at) <= 3.5:
                    self._manual_skip_consumed = True
                else:
                    self.reroll_pajama_music_action()
        elif status in ("absent", "stopped"):
            self._saw_changing = False
            self._last_track_title = ""
            self.intensity_tracker.reset()
            pet = self._pet()
            if pet is not None and pet.pajama_renderer is not None:
                pet.pajama_renderer.reset_music_action()
        if self.mini_player is not None:
            self.mini_player.set_playback_state(status)
        if status in ("playing", "absent", "stopped", "unknown"):
            self.mini_pause_until = 0.0
        self.mini_refresh_at = 0.0
        self.apply_action(self.sync.observe(status, now, allow_follow=self.can_follow()))
        self.sync_mini_player()
        if not self.is_local_cover_active():
            self._dispatch_sync_singing_audio()

    def on_mini_command(self, action):
        c = self.controller
        if c.closing or self.mini_player is None or not self.mini_player.isVisible():
            return
        if self.is_local_cover_active():
            if action == "pause":
                self.stop_local_cover(keep_paused=True)
                return
            if action == "play" and self._cover_paused_track is not None:
                self.play_local_cover(self._cover_paused_track)
                return
            if action == "next":
                self._cycle_local_cover(1)
                return
            if action == "previous":
                self._cycle_local_cover(-1)
                return
        if self.controls.request(action):
            if action in ("pause", "play"):
                self.mini_pause_until = time.monotonic() + 12.0
            elif action in ("previous", "next"):
                self._manual_skip_at = time.monotonic()
                self._manual_skip_consumed = False
                self.reroll_pajama_music_action()
                self._play_music_voice_event(
                    "music_switch",
                    allow_in_sing=True,
                    text="换下一首听听吧。",
                    emotion="happy",
                )

    def sync_mini_player(self):
        c = self.controller
        if c.active_mode != "sing" and self.is_local_cover_active():
            self.stop_local_cover()
        if self.mini_player is None:
            return
        source_app = self._track_source_app(self._monitor_track())
        if hasattr(self.mini_player, "set_source_label"):
            self.mini_player.set_source_label(source_app, self.music_source)
        now = time.monotonic()
        show = (
            c.active_mode == "sing"
            or (c.active_mode == "normal" and now < self.mini_pause_until)
        )
        if c.closing or not show or not c.pet.isVisible() or c.manual_hidden or c.speech_suppressed:
            if self.mini_player.isVisible():
                self.mini_player.hide()
                c.pet.place_bubble()
            return
        opening = not self.mini_player.isVisible()
        if opening:
            self.mini_player.present()
            c.pet.place_bubble()
        if opening or now >= self.mini_refresh_at:
            waiting_for_resume = (
                self.monitor.state == "paused"
                and (now < self.mini_pause_until or self.sync.paused_standby)
                and "play" not in self.controls.capabilities
            )
            self.mini_refresh_at = now + (1.5 if waiting_for_resume else 15.0)
            self.controls.refresh()

    def on_playlist_finished(self, ok, message):
        c = self.controller
        if c.closing:
            return
        action = self.sync.playlist_result(
            self.sync.pending, ok, time.monotonic(), allow_follow=self.can_follow()
        )
        if ok and self.sync.pending is not None:
            c.mode_actions["sing"].setText("唱歌（等待 QQ 音乐播放…）")
            c.panel.status.setText("已选择 Miku 歌单，等 QQ 音乐开始播放。")
        self.apply_action(action, message)

    def poll(self):
        if not self.controller.closing:
            self.apply_action(self.sync.poll(time.monotonic(), allow_follow=self.can_follow()))

    def apply_action(self, action, detail=""):
        c = self.controller
        if self.sync.pending is None:
            c.mode_actions["sing"].setText(MODES["sing"])
        if action in ("manual_sing", "follow_sing") and c.store.settings["active_mode"] != "sing":
            c.select_companion_mode("sing")
            if action == "manual_sing" and self.switch_from_focus_to_song and c.active_mode == "focus":
                c.pomodoro.stop()
            self.sync_mini_player()
            # 若刚在进入唱歌前 1.5s 内命中今日 Top-1 或经典 V 家单曲彩蛋且气泡被 reset_scene 清空，在唱歌态就位后补显一次。
            if c.active_mode == "sing":
                for recent_egg in (self._last_favorite_bubble, self._last_vocaloid_bubble):
                    if recent_egg is None:
                        continue
                    egg_title, egg_text, egg_at = recent_egg
                    cur_title = self._track_title(self._monitor_track())
                    bubble = self._pet_bubble()
                    if (
                        cur_title
                        and cur_title.casefold() == egg_title.casefold()
                        and (time.monotonic() - egg_at) <= 1.5
                        and isinstance(bubble, QWidget)
                        and not bubble.isVisible()
                    ):
                        self._show_egg_bubble(egg_text)
                        break
        elif action == "normal" and c.store.settings["active_mode"] == "sing":
            if not self.is_local_cover_active():
                self.stop_local_cover()
                c.select_companion_mode("normal")
        elif action in ("failed", "timeout"):
            if action == "timeout":
                self.playlist.cancel()
                detail = "还没有确认 Miku 歌单开始播放。请检查 QQ 音乐的播放状态和系统媒体传输控制设置。"
            message = self._format_sing_failure(detail) if action == "failed" else detail
            c.panel.status.setText(message)
            if not c.panel.isVisible():
                tray_title = "Miku · QQ 音乐" if self.music_source == "qq" else "Miku · 音乐联动"
                c.tray.showMessage(tray_title, message, QSystemTrayIcon.Information, 5000)
        standby = self.sync.paused_standby
        if standby != self._last_standby_state:
            self._last_standby_state = standby
            self.sync_mini_player()
            self._dispatch_sync_singing_audio()
            if c.active_mode == "sing":
                if standby:
                    self._set_panel_status("♪ 播放已暂停，待机等候继续…")
                elif self._panel() is not None and callable(getattr(c, "update_mode_controls", None)):
                    c.update_mode_controls()
        self.arm_timer()

    def shutdown(self):
        self.stop_local_cover()
        if self._cover_player is not None:
            try:
                self._cover_player.close()
            except Exception as exc:
                log_exception_throttled("music_coordinator", "cover_player_close", exc, context="关闭翻唱播放器失败")
            self._cover_player = None
        learn_dlg, lib_dlg = self._cover_learn_dialog, self._cover_library_dialog
        self._cover_learn_dialog = None
        self._cover_library_dialog = None
        for dlg in (learn_dlg, lib_dlg):
            if dlg is not None:
                try:
                    dlg.close()
                except Exception as exc:
                    log_exception_throttled("music_coordinator", "cover_dlg_close", exc, context="关闭翻唱窗口失败")
        if self.cover_manager is not None:
            try:
                self.cover_manager.close()
            except Exception as exc:
                log_exception_throttled("music_coordinator", "cover_manager_close", exc, context="关闭翻唱管理器失败")
        if self.mini_player is not None:
            self.mini_player.hide()
        self.controls.close()
        self.timer.stop()
        self.playlist.close()
        self.monitor.stop()

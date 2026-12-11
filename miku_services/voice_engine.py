"""统一语音引擎门面：重导出语音包/HTTP/本机子进程托管层，并提供核心调度器 VoiceManager。"""
from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import subprocess as subprocess
import tempfile
import threading
import time
from typing import Any, Callable
import urllib as urllib
import uuid

from PySide6.QtCore import QObject, QTimer, Signal

import app_paths
from miku_core.contracts import controller_settings
from miku_core.runtime_log import log_exception_throttled
from miku_services import voice_local_supervisor as _local_sup
from miku_services.event_tts_cache import (
    DEFAULT_API_EVENT_SLA_MS as DEFAULT_API_EVENT_SLA_MS, DEFAULT_LOCAL_EVENT_SLA_MS as DEFAULT_LOCAL_EVENT_SLA_MS, DEFAULT_NO_FALLBACK_EVENT_SLA_MS as DEFAULT_NO_FALLBACK_EVENT_SLA_MS,
    EventTtsCache as EventTtsCache, build_event_tts_cache_key as build_event_tts_cache_key, compute_scaled_event_volume as compute_scaled_event_volume,
    dispatch_dynamic_event_tts as dispatch_dynamic_event_tts, is_valid_audio_bytes as is_valid_audio_bytes, resolve_event_sla_ms as resolve_event_sla_ms, should_use_dynamic_event_tts as should_use_dynamic_event_tts,
)
from miku_services.voice_tts_scheduler import (
    LocalTtsScheduler as LocalTtsScheduler, LocalTtsWarmupController as LocalTtsWarmupController, P0_CHAT as P0_CHAT, P1_EVENT as P1_EVENT, P2_WARMUP as P2_WARMUP,
)
from miku_services.voice_local_supervisor import (
    _CREATE_NO_WINDOW as _CREATE_NO_WINDOW, _LOCAL_LOG_MAX_BYTES as _LOCAL_LOG_MAX_BYTES, _SPAWN_BACKOFF_STEPS as _SPAWN_BACKOFF_STEPS, _WinJobObject as _WinJobObject,
    _build_clean_subprocess_env as _build_clean_subprocess_env, _resolve_local_tts_launch as _resolve_local_tts_launch, _rotate_local_log as _rotate_local_log, cleanup_exited_proc_locked as cleanup_exited_proc_locked,
    ensure_local_service_ready as ensure_local_service_ready, record_spawn_failure_locked as record_spawn_failure_locked, reset_spawn_backoff_locked as reset_spawn_backoff_locked, spawn_local_service_if_needed as spawn_local_service_if_needed,
    stop_owned_local_service as stop_owned_local_service, sync_local_service as sync_local_service, terminate_owned_proc_locked as terminate_owned_proc_locked,
)
from miku_services.voice_text_and_pack import (
    DEFAULT_FISH_TTS_MODEL as DEFAULT_FISH_TTS_MODEL, DEFAULT_FISH_TTS_URL as DEFAULT_FISH_TTS_URL, DEFAULT_LOCAL_TTS_URL as DEFAULT_LOCAL_TTS_URL, DEFAULT_OPENAI_TTS_MODEL as DEFAULT_OPENAI_TTS_MODEL, DEFAULT_OPENAI_TTS_VOICE as DEFAULT_OPENAI_TTS_VOICE,
    EMOTION_MOOD_PRIORITY as EMOTION_MOOD_PRIORITY, EMOTION_SPEED_FACTOR as EMOTION_SPEED_FACTOR, EVENT_CATEGORY_ALIASES as EVENT_CATEGORY_ALIASES, EVENT_CATEGORY_FALLBACKS as EVENT_CATEGORY_FALLBACKS, EVENT_COOLDOWNS as EVENT_COOLDOWNS,
    EVENT_EMOTION_PROSODY as EVENT_EMOTION_PROSODY, EVENT_HIGH_PRIORITY_CATEGORIES as EVENT_HIGH_PRIORITY_CATEGORIES, EVENT_VOLUME_SCALE as EVENT_VOLUME_SCALE, LOCAL_MOODS as LOCAL_MOODS, PREVIEW_SAMPLE_TEXT as PREVIEW_SAMPLE_TEXT,
    TTS_API_PROVIDERS as TTS_API_PROVIDERS, TTS_MODES as TTS_MODES, VOICE_EVENT_COOLDOWNS as VOICE_EVENT_COOLDOWNS, VoicePackCatalog as VoicePackCatalog, _GENTLE_EVENTS as _GENTLE_EVENTS,
    _GENTLE_WORDS as _GENTLE_WORDS, _LIVELY_EVENTS as _LIVELY_EVENTS, _LIVELY_WORDS as _LIVELY_WORDS, _MAX_CACHE_FILES as _MAX_CACHE_FILES, _PREVIEW_PREFERRED_CATEGORIES as _PREVIEW_PREFERRED_CATEGORIES,
    _RE_BEARER_TOKEN as _RE_BEARER_TOKEN, _RE_CQ_CODE as _RE_CQ_CODE, _RE_HAS_SPEECH_CHAR as _RE_HAS_SPEECH_CHAR, _RE_MD_LINK as _RE_MD_LINK, _RE_MD_MARKERS as _RE_MD_MARKERS,
    _RE_MULTI_SPACE as _RE_MULTI_SPACE, _RE_MUSIC_NOTES as _RE_MUSIC_NOTES, _RE_URL as _RE_URL, _SENTENCE_ENDINGS as _SENTENCE_ENDINGS, _detect_audio_ext as _detect_audio_ext,
    _sanitize_error as _sanitize_error, build_event_tts_plan as build_event_tts_plan, build_tts_config_snapshot as build_tts_config_snapshot, can_controller_play_voice as can_controller_play_voice, dispatch_controller_play as dispatch_controller_play,
    enqueue_controller_voice_stream as enqueue_controller_voice_stream, estimate_audio_duration as estimate_audio_duration, extract_available_moods as extract_available_moods, greeting_category_for_hour as greeting_category_for_hour, infer_mood_for_text as infer_mood_for_text,
    play_controller_voice as play_controller_voice, player_supports_async as player_supports_async, prepare_tts_text as prepare_tts_text, prune_tts_cache as prune_tts_cache, resolve_event_prosody as resolve_event_prosody,
    resolve_local_tts_mood as resolve_local_tts_mood, resolve_tts_speed as resolve_tts_speed,
)
from miku_services.voice_tts_http import (
    _HEALTH_SIGNATURE_KEYS as _HEALTH_SIGNATURE_KEYS, _KNOWN_LOCAL_MOODS as _KNOWN_LOCAL_MOODS, _ORIG_URLOPEN as _ORIG_URLOPEN, _is_loopback_url as _is_loopback_url, _parse_loopback_host_port as _parse_loopback_host_port,
    _try_shutdown_loopback_tts as _try_shutdown_loopback_tts, _urlopen_local_aware as _urlopen_local_aware, build_api_tts_call_args as build_api_tts_call_args, check_local_tts_health as check_local_tts_health, derive_chat_api_tts_url as derive_chat_api_tts_url,
    get_cached_local_moods as get_cached_local_moods, invoke_local_tts_compat as invoke_local_tts_compat, normalize_api_tts_url as normalize_api_tts_url, normalize_local_tts_url as normalize_local_tts_url, resolve_effective_tts_api_config as resolve_effective_tts_api_config,
    resolve_preview_tts_params as resolve_preview_tts_params, run_local_health_worker as run_local_health_worker, run_preview_tts_worker as run_preview_tts_worker, synthesize_api_tts as synthesize_api_tts, synthesize_local_tts as synthesize_local_tts,
)


class VoiceManager(QObject):
    """统一协调离线事件语音包与实时 TTS 异步合成，遵守全局静音/勿扰/冷却与打断门控。"""

    _NO_TURN = object()
    _tts_ready = Signal(int, str, bool)
    _stream_audio_ready = Signal(int, int, str, str)
    _voice_play_done = Signal(int, bool, float, bool)
    _event_tts_ready = Signal(int, str)
    _event_tts_failed = Signal(int)
    test_finished = Signal(bool, str)

    GLOBAL_DEBOUNCE_SEC = 1.0
    DEFAULT_EVENT_SLA_MS = 450.0
    DEFAULT_LOCAL_EVENT_SLA_MS = DEFAULT_LOCAL_EVENT_SLA_MS
    DEFAULT_API_EVENT_SLA_MS = DEFAULT_API_EVENT_SLA_MS
    DEFAULT_NO_FALLBACK_EVENT_SLA_MS = DEFAULT_NO_FALLBACK_EVENT_SLA_MS
    _HIGH_PRIORITY_CATEGORIES = EVENT_HIGH_PRIORITY_CATEGORIES
    _COOLDOWNS = dict(EVENT_COOLDOWNS)
    _CATEGORY_VOLUME_SCALE = dict(EVENT_VOLUME_SCALE)
    _CATEGORY_ALIASES = dict(EVENT_CATEGORY_ALIASES)
    _CATEGORY_FALLBACKS = dict(EVENT_CATEGORY_FALLBACKS)

    def __init__(
        self,
        controller,
        assets_dir: Path | str | None = None,
        *,
        cache_dir: Path | str | None = None,
        event_cache_dir: Path | str | None = None,
        event_sla_ms: float | None = None,
    ):
        super().__init__(controller if isinstance(controller, QObject) else None)
        self.controller: Any = controller
        assets_root = Path(assets_dir) if assets_dir is not None else (app_paths.app_root() / "assets")
        self._app_dir = assets_root.resolve().parent if assets_dir is not None else app_paths.app_root()
        self.pack_dir = assets_root / "voice_pack"
        self.catalog = VoicePackCatalog(self.pack_dir)
        store_root = self._data_dir()
        self.cache_dir = Path(cache_dir) if cache_dir is not None else ((store_root / "tts_cache") if store_root is not None else (Path(tempfile.gettempdir()) / "miku_tts_cache"))
        ev_cache_root = Path(event_cache_dir) if event_cache_dir is not None else ((store_root / "event_tts_cache") if store_root is not None else (self.cache_dir / "event_tts_cache"))
        self.event_tts_cache = EventTtsCache(ev_cache_root)
        self._event_sla_override: float | None = max(10.0, float(event_sla_ms)) if event_sla_ms is not None else None
        self._event_sla_ms = self._event_sla_override if self._event_sla_override is not None else self.DEFAULT_EVENT_SLA_MS
        self._event_sla_sentinel = self._event_sla_ms
        self._local_scheduler = LocalTtsScheduler(max_workers=1)
        self._warmup_controller = LocalTtsWarmupController(self)

        self._lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._tts_gen = 0
        self._test_token = 0
        self._cache_seq = 0
        self._event_tts_seq = 0
        self._closed = False
        self._pending_meta: dict[int, dict] = {}
        self._pending_event: dict | None = None
        self._voice_play_meta: dict[int, tuple[float, Callable[[], float]]] = {}
        self._last_global_play_at = -1e9
        self._last_category_play_at: dict[str, float] = {}
        self._local_service_lock = threading.Lock()
        self._service_gen = 0
        self._local_proc = None
        self._local_proc_url = ""
        self._local_proc_log = None
        self._local_job = None
        self._spawn_fail_count = 0
        self._spawn_backoff_until = 0.0
        self._created_at = time.monotonic()
        self._local_available_moods: tuple[str, ...] = ()
        self._pending_emotion: str | None = None
        self._stream_splitter = None
        self._stream_session = None
        self._stream_turn_id = self._NO_TURN
        self._stream_turn_gen = 0
        self._stream_tts_gen = 0
        self._stream_player_gen: int | None = None
        self._stream_source = "chat"
        self._stream_handled_turns: deque = deque(maxlen=16)
        self._interrupting = False
        self._last_speech_kind = ""

        self._event_sla_timer = QTimer(self)
        self._event_sla_timer.setSingleShot(True)
        self._event_sla_timer.timeout.connect(self._on_event_sla_timeout)
        self._tts_ready.connect(self._on_tts_ready)
        self._stream_audio_ready.connect(self._on_stream_audio_ready)
        self._voice_play_done.connect(self._on_voice_play_done)
        self._event_tts_ready.connect(self._on_event_tts_ready)
        self._event_tts_failed.connect(self._fallback_pending_event)

    def _is_closing(self) -> bool:
        return bool(getattr(self.controller, "closing", False))

    def _controller_player(self):
        return getattr(self.controller, "player", None)

    def _is_smoke_test(self) -> bool:
        args = getattr(self.controller, "args", None)
        return bool(args.smoke_test) if args is not None and hasattr(args, "smoke_test") else False

    def _data_dir(self) -> Path | None:
        store = getattr(self.controller, "store", None)
        root = getattr(store, "root", None)
        return Path(root) if root is not None else None

    def _local_log_path(self) -> Path:
        root = self._data_dir()
        return (root / "local_tts_server.log") if root is not None else (self.cache_dir / "local_tts_server.log")

    def _register_voice_play_meta(self, token: int, est: float, clock) -> None:
        with self._lock:
            self._voice_play_meta.clear()
            self._voice_play_meta[int(token)] = (float(est), clock)

    def _emit_voice_play_done(self, token: int, ok: bool, duration: float, silent_fail: bool) -> None:
        with self._lock:
            if self._closed:
                return
        try:
            self._voice_play_done.emit(int(token), bool(ok), float(duration), bool(silent_fail))
        except RuntimeError:
            pass

    def _on_voice_play_done(self, token: int, ok: bool, duration: float, silent_fail: bool) -> None:
        with self._lock:
            meta = self._voice_play_meta.pop(int(token), None)
            if self._closed:
                return
        c = self.controller
        if self._is_closing() or int(token) != int(getattr(c, "_voice_play_token", 0)):
            return
        est, clock = meta if meta is not None else (2.5, time.monotonic)
        if ok:
            real_dur = float(duration or 0.0)
            c.voice_until = clock() + (real_dur if real_dur > 0 else est)
        else:
            c.voice_until = 0.0
            if not silent_fail and hasattr(c, "panel") and getattr(c.panel, "status", None) is not None:
                c.panel.status.setText("文字已收到；Windows 暂时无法播放这条语音。")

    # ---- 本机离线 TTS 子进程托管薄代理（核心逻辑见 voice_local_supervisor.py） ----

    def _cleanup_exited_proc_locked(self) -> None:
        _local_sup.cleanup_exited_proc_locked(self)

    def _spawn_local_service_if_needed(self, **kwargs) -> tuple[bool, str]:
        return _local_sup.spawn_local_service_if_needed(self, **kwargs)

    def _record_local_health_data(self, data) -> tuple[str, ...]:
        moods = extract_available_moods(data)
        with self._lock:
            self._local_available_moods = moods
        return moods

    def _get_local_available_moods(self, local_url: str) -> tuple[str, ...]:
        with self._lock:
            cached = self._local_available_moods
        return cached if cached else get_cached_local_moods(local_url, since=self._created_at)

    def set_pending_emotion(self, emotion: str | None) -> None:
        with self._lock:
            self._pending_emotion = emotion

    def ensure_local_service_ready(self, **kwargs) -> tuple[bool, str]:
        """确保本机离线初音 TTS 服务已启动并响应 /health；若已配置服务目录则自动静默拉起并等待就绪。"""
        ok, msg = _local_sup.ensure_local_service_ready(self, **kwargs)
        if ok:
            url = kwargs.get("base_url") or str(self._settings().get("tts_local_url") or DEFAULT_LOCAL_TTS_URL)
            moods = get_cached_local_moods(url, since=self._created_at)
            if moods:
                with self._lock:
                    self._local_available_moods = moods
        return ok, msg

    def _terminate_owned_proc_locked(self) -> None:
        _local_sup.terminate_owned_proc_locked(self)

    def stop_owned_local_service(self, *, expected_gen: int | None = None) -> None:
        """仅停止由本桌宠自动拉起的本机 TTS 子进程以释放显存，不影响用户外部手动打开的窗口。"""
        _local_sup.stop_owned_local_service(self, expected_gen=expected_gen)

    def sync_local_service(self, *, auto_start: bool = True) -> bool:
        """根据当前 tts_mode 自动启停本机离线 TTS 服务：切入 local 静默拉起并安排低优预热，切离停服释显存。"""
        started = _local_sup.sync_local_service(self, auto_start=auto_start)
        if auto_start and str(self._settings().get("tts_mode", "off") or "off").strip().lower() == "local":
            self.schedule_local_warmup()
        else:
            self.stop_local_warmup()
        return started

    def schedule_local_warmup(self, **kwargs) -> bool:
        return self._warmup_controller.schedule(**kwargs)

    def stop_local_warmup(self, *, wait: bool = False) -> None:
        self._warmup_controller.stop(wait=wait)

    # ---- 配置快照、代数令牌与临时缓存 ----

    def _settings(self) -> dict:
        return controller_settings(self.controller)

    def _current_hour(self) -> int:
        local_now = getattr(self.controller, "local_now", None)
        if callable(local_now):
            try:
                now_val: Any = local_now()
                return int(now_val.hour)
            except Exception as exc:
                log_exception_throttled("voice_engine", "local_now", exc, context="读取控制器本地小时失败", interval=60.0)
        return datetime.now().hour

    def _tts_config_snapshot(self, settings: dict, *, tts_mode: str, source: str, hour: int | None = None, emotion: str | None = None) -> dict:
        eff_hour = self._current_hour() if hour is None else int(hour)
        snap = build_tts_config_snapshot(settings, tts_mode=tts_mode, source=source, eff_hour=eff_hour, emotion=emotion)
        if tts_mode == "api" and bool(settings.get("tts_reuse_chat_api", False)):
            resolved = resolve_effective_tts_api_config(settings)
            snap["api_provider"] = resolved["api_provider"]
            snap["api_url"] = resolved["api_url"]
            snap["api_key"] = resolved["api_key"]
            snap["api_model"] = resolved["api_model"]
            snap["api_voice"] = resolved["api_voice"]
            snap["reuse_chat_api"] = True
        return snap

    def _reset_stream_state_locked(self):
        self._stream_turn_id = self._NO_TURN
        self._stream_turn_gen = 0
        self._stream_player_gen = None
        return self._stream_session, self._stream_splitter

    def _next_gen(self, *, meta: dict | None = None, cancel_stream: bool = True) -> int:
        session = None
        splitter = None
        with self._lock:
            self._tts_gen += 1
            gen = self._tts_gen
            self._pending_meta.clear()
            if meta is not None:
                self._pending_meta[gen] = dict(meta)
            if cancel_stream:
                session, splitter = self._reset_stream_state_locked()
        if splitter is not None:
            splitter.reset()
        if session is not None:
            session.interrupt("superseded", notify=False)
        return gen

    def _is_stale(self, gen: int) -> bool:
        with self._lock:
            return self._closed or gen != self._tts_gen

    def _emit_tts_ready(self, gen: int, audio_path: str, is_preview: bool) -> None:
        if self._is_stale(gen):
            return
        try:
            self._tts_ready.emit(gen, audio_path, is_preview)
        except RuntimeError:
            pass

    def _next_test_token(self) -> int:
        with self._lock:
            self._test_token += 1
            return self._test_token

    def _is_test_token_stale(self, token: int) -> bool:
        with self._lock:
            return self._closed or token != self._test_token

    def _emit_test_finished(self, ok: bool, message: str, *, token: int | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            if token is not None and token != self._test_token:
                return
        try:
            self.test_finished.emit(bool(ok), str(message))
        except RuntimeError:
            pass

    def _write_cache_file(self, audio_bytes: bytes, ext: str) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        suffix = ext if ext.startswith(".") else f".{ext}"
        with self._lock:
            self._cache_seq += 1
            seq = self._cache_seq
        target = self.cache_dir / f"tts_{seq:06d}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}{suffix}"
        target.write_bytes(audio_bytes)
        self._prune_cache()
        return target

    def _prune_cache(self) -> None:
        with self._cache_lock:
            prune_tts_cache(self.cache_dir, max_files=_MAX_CACHE_FILES)

    def _dispatch_play(self, path: str, **kwargs) -> bool:
        return dispatch_controller_play(self.controller, path, **kwargs)

    def _can_auto_launch_local(self, base_url: str, service_dir: str) -> bool:
        return (
            _parse_loopback_host_port(base_url) is not None
            and _resolve_local_tts_launch(service_dir, app_dir=self._app_dir, data_dir=self._data_dir()) is not None
        )

    # ---- 播放门控与离线事件语音包 ----

    def can_play_voice(
        self, *, allow_in_focus: bool = False, allow_in_sing: bool = False,
        unsolicited: bool = False, force_preview: bool = False,
    ) -> bool:
        """检查当前静音、勿扰、暂停、隐藏与活动模式状态是否允许播报语音。"""
        with self._lock:
            closed = self._closed
        return can_controller_play_voice(
            self.controller, self._settings(), closed=closed, allow_in_focus=allow_in_focus,
            allow_in_sing=allow_in_sing, unsolicited=unsolicited, force_preview=force_preview,
        )

    def _canonical_event_category(self, category: str) -> str:
        cat = str(category or "").strip()
        return self._CATEGORY_ALIASES.get(cat, cat)

    def _resolve_event_clip(self, category: str) -> dict | None:
        """解析事件语音片段：优先命中原始分类，缺失时按回退链匹配提醒/温柔兜底片段。"""
        cat = self._canonical_event_category(category)
        if self.catalog.has_clips(cat):
            return self.catalog.pick(cat)
        fallbacks = self._CATEGORY_FALLBACKS.get(cat)
        if not fallbacks:
            return None
        for fb in fallbacks:
            if self.catalog.has_clips(fb):
                return self.catalog.pick(fb)
        return self.catalog.pick_any()

    def _has_event_clip(self, category: str) -> bool:
        cat = self._canonical_event_category(category)
        if self.catalog.has_clips(cat):
            return True
        fallbacks = self._CATEGORY_FALLBACKS.get(cat)
        if not fallbacks:
            return False
        return any(self.catalog.has_clips(fb) for fb in fallbacks) or self.catalog.has_clips()

    def has_realtime_tts(self, *, source: str = "chat") -> bool:
        """检查当前配置与状态是否会对聊天或主动搭话触发实时动态 TTS。"""
        tts_mode = str(self._settings().get("tts_mode", "off") or "off").strip().lower()
        if tts_mode not in ("local", "api"):
            return False
        return self.can_play_voice(allow_in_focus=False, unsolicited=(source == "proactive"), force_preview=False)

    @staticmethod
    def will_speak_text(text: str) -> bool:
        """判断给定文本经清洗后是否包含可交由实时 TTS 朗读的有效语句。"""
        return bool(prepare_tts_text(text))

    def _stop_event_sla_timer(self) -> None:
        try:
            if self._event_sla_timer.isActive():
                self._event_sla_timer.stop()
        except RuntimeError:
            pass

    def _cancel_pending_event(self) -> int:
        """递增事件最新胜出序号并停止在途 SLA 定时器，防刷屏与防旧事件回流。"""
        with self._lock:
            self._event_tts_seq += 1
            seq = self._event_tts_seq
            self._pending_event = None
        self._stop_event_sla_timer()
        return seq

    def _is_chat_speech_active(self) -> bool:
        """检测是否正在进行聊天长回复合成、流式播报或播放，用于禁止动态事件打断聊天。"""
        with self._lock:
            if self._stream_turn_id is not self._NO_TURN and self._stream_source == "chat":
                return True
            meta = self._pending_meta.get(self._tts_gen)
            if isinstance(meta, dict) and meta.get("is_chat"):
                return True
            last_kind = self._last_speech_kind
        if last_kind == "chat":
            if float(getattr(self.controller, "voice_until", 0.0) or 0.0) > time.monotonic():
                return True
            player = self._controller_player()
            is_playing = getattr(player, "is_playing", None) if player is not None else None
            if callable(is_playing):
                try:
                    if is_playing() is True:
                        return True
                except Exception as exc:
                    log_exception_throttled("voice_engine", "player_is_playing", exc, context="查询播放器活跃状态失败", interval=60.0)
        return False

    def _finish_event_play(self, path: str, pending: dict) -> None:
        self._stop_event_sla_timer()
        if not path or self._is_chat_speech_active() or not self.can_play_voice(**pending["gate_kwargs"]):
            return
        self._next_gen()
        if self._dispatch_play(path, **pending["play_kwargs"]):
            with self._lock:
                self._last_speech_kind = "event"

    def _on_event_tts_ready(self, seq: int, audio_path: str) -> None:
        with self._lock:
            pending = self._pending_event
            if self._closed or pending is None or pending["seq"] != seq or pending["resolved"]:
                return
            pending["resolved"] = True
            self._pending_event = None
        self._finish_event_play(audio_path, pending)

    def _fallback_pending_event(self, seq: int | None = None) -> None:
        with self._lock:
            pending = self._pending_event
            if self._closed or pending is None or pending["resolved"]:
                return
            if seq is not None and pending["seq"] != seq:
                return
            pending["resolved"] = True
            self._pending_event = None
        self._finish_event_play(pending.get("fallback_path") or "", pending)

    def _on_event_sla_timeout(self) -> None:
        self._fallback_pending_event(None)

    def _emit_event_signal(self, seq: int, path: str | None) -> None:
        with self._lock:
            if self._closed or self._event_tts_seq != seq:
                return
        try:
            if path:
                self._event_tts_ready.emit(seq, path)
            else:
                self._event_tts_failed.emit(seq)
        except RuntimeError:
            pass

    def play_event(
        self, category: str, *, allow_in_focus: bool = False, allow_in_sing: bool = False,
        unsolicited: bool = False, force: bool = False, now: float | None = None,
        text: str | None = None, emotion: str | None = None, allow_tts: bool = True,
    ) -> bool:
        """播放事件语音：解绑离线包与动态事件 TTS，Tier 1 零延迟手感+P2 补录，Tier 2 自适应宽限 SLA。"""
        settings = self._settings()
        offline_enabled = bool(force or settings.get("voice_pack_enabled", True))
        gate_kw = {"allow_in_focus": allow_in_focus, "allow_in_sing": allow_in_sing, "unsolicited": unsolicited, "force_preview": force}
        if not self.can_play_voice(**gate_kw):
            return False
        if not force and unsolicited and self._is_chat_speech_active():
            return False
        category = self._canonical_event_category(category)
        want_dynamic, tts_mode, clean_text = should_use_dynamic_event_tts(settings, text=text, allow_tts=allow_tts)
        if not offline_enabled and not want_dynamic:
            return False
        if not want_dynamic and not self._has_event_clip(category):
            return False

        ts = time.monotonic() if now is None else float(now)
        if not force:
            if ts - self._last_category_play_at.get(category, -1e9) < self._COOLDOWNS.get(category, 3.0):
                return False
            if category not in self._HIGH_PRIORITY_CATEGORIES and ts - self._last_global_play_at < self.GLOBAL_DEBOUNCE_SEC:
                return False

        scaled_vol = compute_scaled_event_volume(settings, category, self._CATEGORY_VOLUME_SCALE)
        play_kw = {"allow_in_focus": allow_in_focus, "allow_in_sing": allow_in_sing, "force_preview": force, "volume": scaled_vol}

        if want_dynamic:
            dyn_res = dispatch_dynamic_event_tts(
                self, settings=settings, category=category, clean_text=clean_text, tts_mode=tts_mode,
                emotion=emotion, ts=ts, play_kw=play_kw, gate_kw=gate_kw, offline_enabled=offline_enabled,
            )
            if dyn_res is not None:
                return dyn_res
        if not offline_enabled:
            return False
        entry = self._resolve_event_clip(category)
        if entry is None:
            return False
        self._cancel_pending_event()
        self._next_gen()
        ok = self._dispatch_play(str(entry["abs_path"]), **play_kw)
        if ok:
            with self._lock:
                self._last_speech_kind = "event"
            self._last_global_play_at = ts
            self._last_category_play_at[category] = ts
        return ok

    def preview_voice_pack(self) -> tuple[bool, str]:
        """用于设置面板「试听一句语音包」。"""
        with self._lock:
            if self._closed:
                return False, "当前无法试听语音"
        if self._is_closing():
            return False, "当前无法试听语音"
        settings = self._settings()
        try:
            volume = int(settings.get("volume", 65))
        except (TypeError, ValueError):
            volume = 65
        if volume <= 0:
            return False, "请先把语音音量调到大于 0%"
        entry = self.catalog.pick_any()
        if entry is None:
            return False, "未找到内置语音包文件"

        self._next_gen()
        ok = self._dispatch_play(str(entry["abs_path"]), allow_in_focus=True, force_preview=True)
        if not ok:
            return False, "Windows 暂时无法播放这条语音"
        sample_text = (entry.get("text") or entry.get("id") or "语音片段").strip()
        return True, f"正在试听：{sample_text[:24]}…"

    # ---- 实时 TTS 合成、健康检查与试听 ----

    def _synthesize_tts_audio(self, clean: str, cfg: dict, *, stop_check) -> tuple[bytes, str] | None:
        """统一执行单句/整段实时 TTS 合成（本机自动拉起与动态音色协商 + 外部 API 语速联动）。"""
        tts_mode = str(cfg.get("tts_mode", "local") or "local").strip().lower()
        emotion = cfg.get("emotion")
        if tts_mode == "local":
            local_url = str(cfg.get("local_url", DEFAULT_LOCAL_TTS_URL) or DEFAULT_LOCAL_TTS_URL)
            local_service_dir = str(cfg.get("local_service_dir", "") or "")
            mood_cfg = str(cfg.get("local_mood_cfg", "auto") or "auto").strip().lower()
            eff_hour = int(cfg.get("eff_hour", self._current_hour()))
            source = str(cfg.get("source", "chat") or "chat")
            avail = self._get_local_available_moods(local_url)
            mood = resolve_local_tts_mood(mood_cfg, text=clean, emotion=emotion, hour=eff_hour, event=source, available_moods=avail)
            speed_ov = cfg.get("event_speed_override")
            speed = float(speed_ov) if speed_ov is not None else resolve_tts_speed(cfg.get("local_speed", 0.98), emotion=emotion)
            try:
                return invoke_local_tts_compat(synthesize_local_tts, local_url, clean, mood=mood, speed=speed, allowed_moods=avail)
            except RuntimeError:
                if self._can_auto_launch_local(local_url, local_service_dir):
                    ready, _ = self.ensure_local_service_ready(
                        base_url=local_url, service_dir=local_service_dir, wait_timeout=22.0, stop_check=stop_check,
                    )
                    if not ready or stop_check():
                        return None
                    avail = self._get_local_available_moods(local_url)
                    mood = resolve_local_tts_mood(mood_cfg, text=clean, emotion=emotion, hour=eff_hour, event=source, available_moods=avail)
                    return invoke_local_tts_compat(synthesize_local_tts, local_url, clean, mood=mood, speed=speed, allowed_moods=avail)
                return None

        prov, api_kwargs = build_api_tts_call_args(cfg, clean, emotion=emotion)
        speed_ov = cfg.get("event_speed_override")
        if speed_ov is not None and abs(float(speed_ov) - 1.0) >= 0.01:
            api_kwargs["speed"] = float(speed_ov)
        return synthesize_api_tts(prov, **api_kwargs)

    def speak_text(self, text: str, *, source: str = "chat", hour: int | None = None, emotion: str | None = None) -> bool:
        return self.speak_chat_reply(text, source=source, hour=hour, emotion=emotion)

    def speak_chat_reply(self, text: str, *, source: str = "chat", hour: int | None = None, emotion: str | None = None) -> bool:
        """对聊天或主动搭话回复异步发起实时 TTS 合成并在主线程播放；失败静默降级。"""
        with self._lock:
            eff_emotion = emotion if emotion is not None else self._pending_emotion
            self._pending_emotion = None
        settings = self._settings()
        tts_mode = str(settings.get("tts_mode", "off") or "off").strip().lower()
        if tts_mode not in ("local", "api"):
            return False
        unsolicited = source == "proactive"
        if not self.can_play_voice(allow_in_focus=False, unsolicited=unsolicited, force_preview=False):
            return False
        clean = prepare_tts_text(text)
        if not clean:
            return False

        self._cancel_pending_event()
        cfg = self._tts_config_snapshot(settings, tts_mode=tts_mode, source=source, hour=hour, emotion=eff_emotion)
        gen = self._next_gen(meta={"unsolicited": unsolicited, "allow_in_focus": False, "is_preview": False, "volume": None, "is_chat": (source == "chat")})

        def _worker():
            try:
                if self._is_stale(gen):
                    return
                res = self._synthesize_tts_audio(clean, cfg, stop_check=lambda: self._is_stale(gen))
                if res is None or self._is_stale(gen):
                    return
                audio_bytes, ext = res
                audio_path = self._write_cache_file(audio_bytes, ext)
                if self._is_stale(gen):
                    return
                self._emit_tts_ready(gen, str(audio_path), False)
            except Exception:
                # 实时对话 TTS 任何网络/超时/配置异常均静默吞掉，绝不打断或弹窗干扰用户
                return

        if tts_mode == "local":
            self._local_scheduler.submit(_worker, priority=P0_CHAT, is_stale=lambda: self._is_stale(gen), label=f"chat:{gen}")
        else:
            threading.Thread(target=_worker, name=f"MikuTTS-{gen}", daemon=True).start()
        return True

    def test_local_health_async(self, base_url: str, *, service_dir: str = "") -> None:
        """后台检测本机离线 TTS 服务状态（若配置了服务目录且未启动则自动静默拉起）并通过 test_finished 信号回调。"""
        with self._lock:
            if self._closed:
                return
        token = self._next_test_token()
        sdir = (service_dir or str(self._settings().get("tts_local_service_dir") or "")).strip()
        threading.Thread(
            target=run_local_health_worker,
            kwargs={"manager": self, "base_url": base_url, "service_dir": sdir, "token": token, "health_fn": check_local_tts_health},
            name=f"MikuTTSHealth-{token}", daemon=True,
        ).start()

    def preview_realtime_tts_async(
        self, *, mode: str, local_url: str = "", local_service_dir: str = "", local_mood: str = "auto",
        local_speed: float = 0.98, api_provider: str = "fish", api_url: str = "", api_key: str = "",
        api_model: str = "", api_voice: str = "", reuse_chat_api: bool | None = None,
        chat_api_base_url: str = "", chat_api_key: str = "", text: str = PREVIEW_SAMPLE_TEXT, volume: int | None = None,
    ) -> None:
        """后台合成一句实时 TTS 试听音频并在主线程播放，通过 test_finished 汇报结果。"""
        with self._lock:
            if self._closed:
                return
        token = self._next_test_token()
        if self._is_closing():
            self._emit_test_finished(False, "当前无法试听语音", token=token)
            return
        params, err = resolve_preview_tts_params(
            self._settings(), mode=mode, local_url=local_url, local_service_dir=local_service_dir,
            local_mood=local_mood, local_speed=local_speed, api_provider=api_provider, api_url=api_url,
            api_key=api_key, api_model=api_model, api_voice=api_voice, reuse_chat_api=reuse_chat_api,
            chat_api_base_url=chat_api_base_url, chat_api_key=chat_api_key, text=text, volume=volume,
        )
        if params is None:
            self._emit_test_finished(False, err, token=token)
            return
        gen = self._next_gen(meta={"unsolicited": False, "allow_in_focus": True, "is_preview": True, "volume": params["volume"]})
        kw = {"manager": self, "gen": gen, "token": token, "params": params, "synth_local_fn": synthesize_local_tts, "synth_api_fn": synthesize_api_tts}
        if params["mode"] == "local":
            self._local_scheduler.submit(
                lambda: run_preview_tts_worker(**kw),
                priority=P0_CHAT,
                is_stale=lambda: self._is_stale(gen) or self._is_test_token_stale(token),
                label=f"preview:{gen}",
            )
        else:
            threading.Thread(target=run_preview_tts_worker, kwargs=kw, name=f"MikuTTSPreview-{gen}", daemon=True).start()

    def _on_tts_ready(self, gen: int, audio_path: str, is_preview: bool) -> None:
        with self._lock:
            if self._closed or gen != self._tts_gen:
                self._pending_meta.pop(gen, None)
                return
            meta = self._pending_meta.pop(gen, {})

        if is_preview:
            if self._is_closing():
                return
            vol = meta.get("volume")
            if vol is not None:
                if int(vol) <= 0:
                    return
            elif not self.can_play_voice(force_preview=True):
                return
            self._dispatch_play(audio_path, allow_in_focus=True, force_preview=True, volume=vol)
            return

        if not self.can_play_voice(
            allow_in_focus=bool(meta.get("allow_in_focus", False)),
            unsolicited=bool(meta.get("unsolicited", False)),
            force_preview=False,
        ):
            return
        if self._dispatch_play(audio_path, allow_in_focus=bool(meta.get("allow_in_focus", False)), force_preview=False):
            with self._lock:
                self._last_speech_kind = "chat" if meta.get("is_chat") else "proactive"

    # ---- 流式分句连播与 Barge-in 打断 ----

    def _ensure_stream_pipeline(self):
        with self._lock:
            if self._stream_splitter is not None and self._stream_session is not None:
                return self._stream_splitter, self._stream_session
        from speech_pipeline import SentenceStreamSplitter, StreamingTtsSession

        with self._lock:
            if self._stream_splitter is None:
                self._stream_splitter = SentenceStreamSplitter()
            if self._stream_session is None:
                self._stream_session = StreamingTtsSession(
                    synthesize_fn=self._synthesize_stream_sentence,
                    on_sentence_audio=self._emit_stream_audio_ready,
                    on_interrupt=self._stop_player_only,
                    mode_provider=lambda: str(self._settings().get("tts_mode", "off") or "off").strip().lower(),
                    local_max_workers=1,
                    api_max_workers=2,
                )
            return self._stream_splitter, self._stream_session

    def _stop_player_only(self, _reason: str = "") -> None:
        player = self._controller_player()
        if player is not None and callable(getattr(player, "stop", None)):
            try:
                player.stop()
            except Exception as exc:
                log_exception_throttled("voice_engine", "stop_player", exc, context="停止语音播放器失败", interval=60.0)
        if hasattr(self.controller, "voice_until"):
            self.controller.voice_until = 0.0

    def _emit_stream_audio_ready(self, turn_gen: int, seq: int, audio_path: str, text: str) -> None:
        with self._lock:
            if self._closed or turn_gen != self._stream_turn_gen or self._stream_tts_gen != self._tts_gen:
                return
        try:
            self._stream_audio_ready.emit(int(turn_gen), int(seq), str(audio_path), str(text))
        except RuntimeError:
            pass

    def _synthesize_stream_sentence(self, sentence: str, ctx: dict) -> str | None:
        raw_meta = ctx.get("meta") if isinstance(ctx, dict) else None
        meta: dict = raw_meta if isinstance(raw_meta, dict) else {}
        turn_gen = int(ctx.get("turn_gen", 0)) if isinstance(ctx, dict) else 0
        tts_gen = int(meta.get("tts_gen", 0))
        session = self._stream_session

        def _is_cancelled() -> bool:
            return self._is_stale(tts_gen) or (session is not None and not session.is_gen_active(turn_gen))

        if _is_cancelled():
            return None
        clean = (sentence or "").strip()
        if not clean:
            return None
        try:
            mode = str(meta.get("tts_mode", "local") or "local").strip().lower()
            if mode == "local":
                res = self._local_scheduler.run_blocking(
                    lambda: self._synthesize_tts_audio(clean, meta, stop_check=_is_cancelled),
                    priority=P0_CHAT, is_stale=_is_cancelled, label=f"stream:{turn_gen}",
                )
            else:
                res = self._synthesize_tts_audio(clean, meta, stop_check=_is_cancelled)
            if res is None or _is_cancelled():
                return None
            audio_bytes, ext = res
            audio_path = self._write_cache_file(audio_bytes, ext)
            if _is_cancelled():
                return None
            return str(audio_path)
        except Exception:
            return None

    def _on_stream_audio_ready(self, turn_gen: int, _seq: int, audio_path: str, _text: str) -> None:
        with self._lock:
            if self._closed or turn_gen != self._stream_turn_gen or self._stream_tts_gen != self._tts_gen:
                return
            source = self._stream_source
            player_gen = self._stream_player_gen

        if not self.can_play_voice(
            allow_in_focus=False,
            unsolicited=(source == "proactive"),
            force_preview=False,
        ):
            return

        enqueue_fn = getattr(self.controller, "enqueue_voice_stream", None)
        if callable(enqueue_fn):
            try:
                res = enqueue_fn(audio_path, stream_gen=player_gen, volume=None)
            except TypeError:
                res = enqueue_fn(audio_path)
            if res:
                with self._lock:
                    self._last_speech_kind = "chat" if source == "chat" else "proactive"
                    if isinstance(res, int) and not isinstance(res, bool) and res > 0 and turn_gen == self._stream_turn_gen and self._stream_tts_gen == self._tts_gen:
                        self._stream_player_gen = res
            return

        if self._dispatch_play(audio_path, allow_in_focus=False, force_preview=False):
            with self._lock:
                self._last_speech_kind = "chat" if source == "chat" else "proactive"

    def has_stream_turn(self, turn_id) -> bool:
        """判断指定 turn_id 是否已由流式分句 TTS 接管（含进行中与刚收尾回合），避免落盘后再整段重播。"""
        with self._lock:
            if self._stream_turn_id is not self._NO_TURN and self._stream_turn_id == turn_id:
                return True
            if turn_id is not None and turn_id in self._stream_handled_turns:
                return True
            return False

    def begin_stream_speech(self, turn_id, *, source: str = "chat", hour: int | None = None, emotion: str | None = None) -> bool:
        """开启一轮流式分句连播 TTS 会话；未开启实时 TTS 或门控不允许时返回 False。"""
        if not self.has_realtime_tts(source=source):
            return False
        settings = self._settings()
        tts_mode = str(settings.get("tts_mode", "off") or "off").strip().lower()
        if tts_mode not in ("local", "api"):
            return False

        splitter, session = self._ensure_stream_pipeline()
        splitter.reset()
        self._cancel_pending_event()
        tts_gen = self._next_gen(cancel_stream=False)
        meta = self._tts_config_snapshot(settings, tts_mode=tts_mode, source=source, hour=hour, emotion=emotion)
        meta["tts_gen"] = tts_gen
        turn_gen = session.start_turn(turn_id, source=source, mode=tts_mode, meta=meta)
        if turn_gen <= 0:
            return False

        with self._lock:
            if self._closed or self._tts_gen != tts_gen:
                return False
            self._stream_turn_id = turn_id
            self._stream_turn_gen = turn_gen
            self._stream_tts_gen = tts_gen
            self._stream_player_gen = None
            self._stream_source = str(source or "chat")
        return True

    def feed_stream_delta(self, turn_id, full_visible_text: str, *, phase: str = "answer", source: str = "chat", emotion: str | None = None) -> int:
        """实时喂入流式正文增量并切句入队合成；思考态（phase=='thinking'）或未开实时 TTS 一律返回 0。"""
        if str(phase or "answer").strip().lower() == "thinking" or not isinstance(full_visible_text, str) or not full_visible_text.strip():
            return 0
        if not self.has_realtime_tts(source=source):
            return 0

        with self._lock:
            if self._closed or (turn_id is not None and turn_id in self._stream_handled_turns and self._stream_turn_id != turn_id):
                return 0
            need_begin = not (self._stream_turn_id is not self._NO_TURN and self._stream_turn_id == turn_id and self._stream_turn_gen > 0 and self._stream_tts_gen == self._tts_gen)

        if need_begin and not self.begin_stream_speech(turn_id, source=source, emotion=emotion):
            return 0

        with self._lock:
            if self._closed or self._stream_turn_id != turn_id or self._stream_turn_gen <= 0 or self._stream_tts_gen != self._tts_gen:
                return 0
            turn_gen, splitter, session = self._stream_turn_gen, self._stream_splitter, self._stream_session

        if splitter is None or session is None:
            return 0
        if emotion:
            session.update_turn_meta(turn_gen, emotion=emotion)
        sentences = splitter.feed(full_visible_text)
        return session.push_sentences(turn_gen, sentences) if sentences else 0

    def finish_stream_speech(self, turn_id, final_text: str = "", *, source: str = "chat", emotion: str | None = None) -> int:
        """冲刷流式回复的最后一段尾句并标记本回合已由流式接管，防止落盘后整段重播。"""
        with self._lock:
            if self._closed or not (self._stream_turn_id is not self._NO_TURN and self._stream_turn_id == turn_id and self._stream_turn_gen > 0 and self._stream_tts_gen == self._tts_gen):
                return 0
            turn_gen = self._stream_turn_gen
            eff_source = self._stream_source or source
            splitter, session = self._stream_splitter, self._stream_session
            self._stream_turn_id = self._NO_TURN
            if turn_id is not None and turn_id not in self._stream_handled_turns:
                self._stream_handled_turns.append(turn_id)

        if splitter is None or session is None:
            return 0
        if emotion:
            session.update_turn_meta(turn_gen, emotion=emotion)
        tail = splitter.flush(final_text if final_text else None)
        return session.push_sentences(turn_gen, tail) if (tail and self.has_realtime_tts(source=eff_source)) else 0

    def interrupt_speech(self, reason: str = "") -> None:
        """毫秒级 Barge-in 随时打断：清空流式合成队列、递增请求代数并立刻停止播放器。"""
        with self._lock:
            if self._interrupting:
                return
            self._interrupting = True
            self._tts_gen += 1
            self._event_tts_seq += 1
            self._pending_meta.clear()
            self._pending_event = None
            session, splitter = self._reset_stream_state_locked()
        try:
            self._stop_event_sla_timer()
            if splitter is not None:
                splitter.reset()
            if session is not None:
                session.interrupt(reason, notify=False)
            stop_fn = getattr(self.controller, "stop_voice", None)
            if callable(stop_fn):
                stop_fn()
            else:
                self._stop_player_only(reason)
        finally:
            with self._lock:
                self._interrupting = False

    def stop(self) -> None:
        """作废所有在途异步 TTS 请求与流式分句队列。"""
        self._cancel_pending_event()
        with self._lock:
            self._tts_gen += 1
            self._pending_meta.clear()
            session, splitter = self._reset_stream_state_locked()
        if splitter is not None:
            splitter.reset()
        if session is not None:
            session.interrupt("stop", notify=False)

    def close(self) -> None:
        """停止在途任务、预热与单飞调度器、关闭流式 TTS 调度器并优雅停服本机 TTS 子进程。"""
        self._cancel_pending_event()
        with self._lock:
            self._closed = True
            self._tts_gen += 1
            self._test_token += 1
            self._pending_meta.clear()
            self._voice_play_meta.clear()
            session, _splitter = self._reset_stream_state_locked()
            self._stream_session = None
        self._warmup_controller.stop()
        self._local_scheduler.shutdown(wait=False)
        if session is not None:
            session.close()
        self.stop_owned_local_service()

    shutdown = close

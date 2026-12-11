"""专注模式本地白噪音异步合成与播放（纯标准库生成 28s 无缝长循环 WAV + 多轨混音 + 随机氛围淡入淡出）。"""
from __future__ import annotations

import math
from pathlib import Path
import random
import threading
import time

from miku_audio.ambient_synth import (
    AMBIENT_LABELS as AMBIENT_LABELS,
    PREBAKED_LOOP_SAMPLES as PREBAKED_LOOP_SAMPLES,
    TRACK_LABELS as TRACK_LABELS,
    _BUILD_LOCK as _BUILD_LOCK,
    _DEFAULT_FADE_STEPS as _DEFAULT_FADE_STEPS,
    _DEFAULT_FADE_STEP_DELAY as _DEFAULT_FADE_STEP_DELAY,
    _DEFAULT_RANDOM_ROTATE_SECONDS as _DEFAULT_RANDOM_ROTATE_SECONDS,
    _IN_FLIGHT as _IN_FLIGHT,
    _LOOP_SECONDS as _LOOP_SECONDS,
    _ORIG_SYNTHESIZE_SAMPLES as _ORIG_SYNTHESIZE_SAMPLES,
    _PREBAKED_BLOCK_ALIGN as _PREBAKED_BLOCK_ALIGN,
    _PREBAKED_NUM_BLOCKS as _PREBAKED_NUM_BLOCKS,
    _PREBAKED_SAMPLES_PER_BLOCK as _PREBAKED_SAMPLES_PER_BLOCK,
    _RANDOM_COMBOS as _RANDOM_COMBOS,
    _REPLACE_BACKOFFS as _REPLACE_BACKOFFS,
    _SAMPLE_RATE as _SAMPLE_RATE,
    _TRACK_SHORT_LABELS as _TRACK_SHORT_LABELS,
    _VALID_KINDS as _VALID_KINDS,
    _XFADE_SECONDS as _XFADE_SECONDS,
    _ambient_wav_path as _ambient_wav_path,
    _call_synthesize as _call_synthesize,
    _is_legacy_6s_wav as _is_legacy_6s_wav,
    _is_prebaked_wav_ready as _is_prebaked_wav_ready,
    _is_wav_ready as _is_wav_ready,
    _is_wav_usable as _is_wav_usable,
    _prebaked_wav_path as _prebaked_wav_path,
    _synthesize_samples as _synthesize_samples,
    default_prebaked_ambient_dir as default_prebaked_ambient_dir,
    ensure_ambient_wav as ensure_ambient_wav,
    get_prebaked_ambient_wav as get_prebaked_ambient_wav,
)
from miku_audio.custom_ambient import (
    CustomAmbientStore,
    MAX_CUSTOM_AMBIENT_TRACKS,
    is_custom_track_key,
)
from miku_core.runtime_log import log_exception_throttled
import native
from settings_store import (
    AMBIENT_TRACKS,
    DEFAULT_AMBIENT_MIX,
    DEFAULT_AMBIENT_PRESETS as DEFAULT_AMBIENT_PRESETS,
    normalize_ambient_mix,
    normalize_ambient_presets as normalize_ambient_presets,
)


def normalize_ambient_mix_with_custom(raw, valid_custom_keys=None) -> dict[str, int]:
    """归一化 5 条内置轨 + 最多 4 条自定义本地白噪音轨（custom:<id>）权重（0..100）。"""
    if not isinstance(raw, dict):
        return dict(DEFAULT_AMBIENT_MIX)
    has_builtin = any(k in raw for k in AMBIENT_TRACKS)
    custom_items: list[tuple[str, int]] = []
    allowed_set = set(valid_custom_keys) if valid_custom_keys is not None else None
    for k, val in raw.items():
        if not is_custom_track_key(k):
            continue
        if allowed_set is not None and k not in allowed_set:
            continue
        if len(custom_items) >= MAX_CUSTOM_AMBIENT_TRACKS:
            break
        try:
            if isinstance(val, bool):
                raise TypeError
            num = int(round(float(val)))
            if not math.isfinite(num):
                raise ValueError
            custom_items.append((k, max(0, min(100, num))))
        except (TypeError, ValueError, OverflowError):
            custom_items.append((k, 0))
    if not has_builtin and not custom_items:
        return dict(DEFAULT_AMBIENT_MIX)
    result = normalize_ambient_mix(raw) if has_builtin else {k: 0 for k in AMBIENT_TRACKS}
    for ck, cv in custom_items:
        result[ck] = cv
    return result


def resolve_ambient_kind(setting, weather_effect=""):
    """将用户白噪音设置（含跟随天气与 custom:<id> 自定义轨）解析为实际单轨音效键名；random/mixer/off 返回空串。"""
    if setting in _VALID_KINDS or is_custom_track_key(setting):
        return setting
    if setting == "auto_weather":
        if weather_effect in ("drizzle", "rain", "downpour", "thunder", "hail", "snow", "winter"):
            return "rain"
        if weather_effect == "wind" or str(weather_effect).startswith("breeze_"):
            return "wind"
        return "study"
    return ""


class _TrackSlot:
    """多轨/随机模式下的独立轨道播放器槽位。"""

    __slots__ = ("kind", "player", "target_vol", "current_vol", "playing", "pending", "gen", "cancel")

    def __init__(self, kind: str, player=None):
        self.kind = kind
        self.player = player
        self.target_vol = 0
        self.current_vol = 0
        self.playing = False
        self.pending = False
        self.gen = 0
        self.cancel: threading.Event | None = None


class AmbientSoundController:
    """管理专注模式下的本地白噪音后台异步合成、单轨/多轨混音与随机氛围交叉淡入淡出。"""

    def __init__(
        self,
        data_dir,
        *,
        prebaked_dir: Path | str | None = None,
        random_rotate_seconds: float = _DEFAULT_RANDOM_ROTATE_SECONDS,
        fade_steps: int = _DEFAULT_FADE_STEPS,
        fade_step_delay: float = _DEFAULT_FADE_STEP_DELAY,
        rng: random.Random | None = None,
        clock=None,
    ):
        self.data_dir = Path(data_dir)
        self._prebaked_dir_explicit = prebaked_dir is not None
        self._prebaked_dir: Path | None = Path(prebaked_dir) if prebaked_dir is not None else None
        self.player = None
        self.playing_kind = ""
        self.target_kind = ""
        self.volume = 35
        self.random_rotate_seconds = max(0.01, float(random_rotate_seconds))
        self._fade_steps = max(1, int(fade_steps))
        self._fade_step_delay = max(0.0, float(fade_step_delay))
        self._rng = rng if rng is not None else random.Random()
        self._clock = clock if clock is not None else time.monotonic

        self._lock = threading.RLock()
        self._request_gen = 0
        self._pending_kind = ""
        self._closed = False
        self._workers: set[threading.Thread] = set()
        self._active_cancels: set[threading.Event] = set()

        # 多轨槽位池与混音/随机状态
        self._slots: dict[str, _TrackSlot] = {}
        self._mix_weights: dict[str, int] = dict(DEFAULT_AMBIENT_MIX)
        self._active_weights: dict[str, int] = {}
        self._random_combo: dict[str, int] = {}
        self._last_random_combo: tuple[str, ...] = ()
        self._random_started_at: float = 0.0
        self._fade_cancel: threading.Event | None = None
        self._custom_store: CustomAmbientStore | None = None

    @property
    def active(self) -> bool:
        """当前是否存在正在播放的白噪音音轨。"""
        return bool(self.playing_kind)

    @staticmethod
    def _is_single_track_kind(kind: str) -> bool:
        return kind in _VALID_KINDS or is_custom_track_key(kind)

    def _get_custom_store(self) -> CustomAmbientStore:
        if self._custom_store is None:
            self._custom_store = CustomAmbientStore(self.data_dir)
        return self._custom_store

    def reload_custom_tracks(self) -> None:
        """在自定义音轨被删除后清理悬空槽位与权重，保证不留野播放。"""
        store = self._get_custom_store()
        valid_keys = {item["key"] for item in store.list_tracks()}
        players_to_stop: list = []
        cancels: list[threading.Event] = []
        with self._lock:
            for key in list(self._mix_weights):
                if is_custom_track_key(key) and key not in valid_keys:
                    self._mix_weights.pop(key, None)
            for key in list(self._active_weights):
                if is_custom_track_key(key) and key not in valid_keys:
                    self._active_weights.pop(key, None)
            for key in list(self._slots):
                if is_custom_track_key(key) and key not in valid_keys:
                    slot = self._slots.pop(key)
                    slot.gen += 1
                    slot.target_vol = 0
                    slot.current_vol = 0
                    slot.pending = False
                    if slot.cancel is not None:
                        cancels.append(slot.cancel)
                        slot.cancel = None
                    if slot.playing and slot.player is not None:
                        players_to_stop.append(slot.player)
                    slot.playing = False
            if is_custom_track_key(self.target_kind) and self.target_kind not in valid_keys:
                self.target_kind = ""
                self.playing_kind = ""
                if self.player is not None:
                    players_to_stop.append(self.player)
            self._refresh_multi_playing_kind_locked()
        for ev in cancels:
            ev.set()
        for pl in players_to_stop:
            try:
                pl.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "stop_multi_slots", exc, context="停止多轨白噪音播放器失败")

    def _should_use_prebaked(self) -> bool:
        """生产默认路径优先使用预烘焙资产；若单测覆写了 _synthesize_samples 且未显式指定 prebaked_dir，则走合成回退。"""
        if self._prebaked_dir_explicit:
            return True
        return _synthesize_samples is _ORIG_SYNTHESIZE_SAMPLES

    def _resolve_ready_wav(self, kind: str) -> Path | None:
        """零阻塞定位当前轨道的立即可播 WAV（自定义轨直取已转码 IMA-ADPCM；内置轨优先预烘焙，其次本地缓存）。"""
        if is_custom_track_key(kind):
            return self._get_custom_store().track_wav_path(kind)
        if self._should_use_prebaked():
            prebaked = get_prebaked_ambient_wav(kind, prebaked_dir=self._prebaked_dir)
            if prebaked is not None:
                return prebaked
        cached = _ambient_wav_path(self.data_dir, kind)
        return cached if _is_wav_usable(cached) else None

    def _ensure_track_wav(self, kind: str, cancel_event: threading.Event | None = None) -> Path | None:
        """自定义轨直接返回已转码 WAV；内置轨优先预烘焙，缺失时回退异步合成。"""
        if is_custom_track_key(kind):
            return self._get_custom_store().track_wav_path(kind)
        if self._should_use_prebaked():
            return ensure_ambient_wav(
                self.data_dir,
                kind,
                cancel_event=cancel_event,
                prebaked_dir=self._prebaked_dir,
                prefer_prebaked=True,
            )
        return ensure_ambient_wav(self.data_dir, kind, cancel_event=cancel_event)

    def _ensure_player_locked(self):
        if self.player is None:
            self.player = native.VoicePlayer(alias_prefix="miku_ambient_")
        return self.player

    def _ensure_slot_locked(self, kind: str) -> _TrackSlot:
        slot = self._slots.get(kind)
        if slot is None:
            slot = _TrackSlot(kind)
            self._slots[kind] = slot
        if slot.player is None:
            slot.player = native.VoicePlayer(alias_prefix=f"miku_ambient_{kind}_")
        return slot

    def _collect_slot_stops_locked(self, exclude: set[str] | None = None) -> tuple[list, list[threading.Event]]:
        """在锁内重置需要停止的多轨槽位，返回待锁外 stop 的播放器与待触发的 cancel 事件。"""
        players_to_stop = []
        cancels: list[threading.Event] = []
        for kind, slot in self._slots.items():
            if exclude is not None and kind in exclude:
                continue
            slot.gen += 1
            slot.target_vol = 0
            slot.current_vol = 0
            slot.pending = False
            if slot.cancel is not None:
                cancels.append(slot.cancel)
                slot.cancel = None
            if slot.playing and slot.player is not None:
                players_to_stop.append(slot.player)
            slot.playing = False
        return players_to_stop, cancels

    def _start_playback(self, kind, path, gen):
        """单轨起播（保留原局部变量 player.stop() 竞态回滚保护，100% 兼容既有单测）。"""
        with self._lock:
            if self._closed or gen != self._request_gen or self.target_kind != kind:
                return False
            vol = self.volume
            player = self._ensure_player_locked()
            self._pending_kind = ""
        if hasattr(player, "play_async"):
            def _on_result(ok, _dur):
                if not ok:
                    with self._lock:
                        if not self._closed and gen == self._request_gen and self.playing_kind == kind:
                            self.playing_kind = ""

            started = bool(player.play_async(path, vol, repeat=True, on_result=_on_result))
        else:
            started = bool(player.play(path, vol, repeat=True))
        need_rollback = False
        with self._lock:
            if self._closed or gen != self._request_gen or self.target_kind != kind:
                need_rollback = started
            else:
                self.playing_kind = kind if started else ""
                return started
        if need_rollback:
            try:
                player.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "rollback_single_stop", exc, context="回滚单轨白噪音播放器失败")
        return False

    def _prepare_and_play(self, gen, kind, cancel_event: threading.Event | None = None):
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            path = self._ensure_track_wav(kind, cancel_event=cancel_event)
        except Exception:
            path = None
        if cancel_event is not None and cancel_event.is_set():
            return
        with self._lock:
            stale = self._closed or gen != self._request_gen or self.target_kind != kind
            if stale:
                if self._pending_kind == kind and gen == self._request_gen:
                    self._pending_kind = ""
                return
            if path is None:
                self._pending_kind = ""
                self.playing_kind = ""
                return
        self._start_playback(kind, path, gen)

    def _start_slot_playback(
        self,
        mode: str,
        kind: str,
        path: Path,
        mode_gen: int,
        slot_gen: int,
        initial_vol: int | None = None,
        fade_cancel: threading.Event | None = None,
    ) -> bool:
        """多轨/随机单槽位起播，锁外调用播放器并具备完整竞态回滚保护。"""
        with self._lock:
            slot = self._slots.get(kind)
            if (
                self._closed
                or mode_gen != self._request_gen
                or self.target_kind != mode
                or slot is None
                or slot.gen != slot_gen
                or (fade_cancel is not None and (fade_cancel.is_set() or self._fade_cancel is not fade_cancel))
            ):
                return False
            slot = self._ensure_slot_locked(kind)
            player = slot.player
            vol = slot.target_vol if initial_vol is None else max(0, min(100, int(initial_vol)))
            slot.pending = False
            slot.cancel = None

        if hasattr(player, "play_async"):
            def _on_result(ok, _dur):
                if not ok:
                    with self._lock:
                        cur = self._slots.get(kind)
                        if cur is not None and cur.gen == slot_gen:
                            cur.playing = False
                            cur.current_vol = 0
                            self._refresh_multi_playing_kind_locked()

            started = bool(player.play_async(path, vol, repeat=True, on_result=_on_result))
        else:
            started = bool(player.play(path, vol, repeat=True))

        need_rollback = False
        with self._lock:
            cur = self._slots.get(kind)
            stale = (
                self._closed
                or mode_gen != self._request_gen
                or self.target_kind != mode
                or cur is None
                or cur.gen != slot_gen
                or (fade_cancel is not None and (fade_cancel.is_set() or self._fade_cancel is not fade_cancel))
            )
            if stale:
                need_rollback = started
            else:
                cur.playing = started
                cur.current_vol = vol if started else 0
                if started and initial_vol is None and cur.target_vol != vol:
                    # 锁外起播期间若用户热调了音量，立即对齐一次
                    latest_vol = cur.target_vol
                    cur.current_vol = latest_vol
                else:
                    latest_vol = None
                self._refresh_multi_playing_kind_locked()
        if need_rollback:
            try:
                player.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "rollback_slot_stop", exc, context="回滚多轨槽位白噪音播放器失败")
            return False
        if latest_vol is not None:
            try:
                player.set_volume(latest_vol)
            except Exception as exc:
                log_exception_throttled("ambient_sound", "slot_sync_volume", exc, context="同步多轨槽位音量失败")
        return started

    def _refresh_multi_playing_kind_locked(self) -> None:
        if self.target_kind in ("mixer", "random"):
            any_playing = any(s.playing for s in self._slots.values())
            self.playing_kind = self.target_kind if any_playing else ""

    def _spawn_slot_synth(self, mode: str, kind: str, mode_gen: int, slot_gen: int) -> None:
        cancel_event = threading.Event()

        def _runner():
            try:
                if cancel_event.is_set():
                    return
                try:
                    path = self._ensure_track_wav(kind, cancel_event=cancel_event)
                except Exception:
                    path = None
                if cancel_event.is_set():
                    return
                with self._lock:
                    slot = self._slots.get(kind)
                    if (
                        self._closed
                        or mode_gen != self._request_gen
                        or self.target_kind != mode
                        or slot is None
                        or slot.gen != slot_gen
                    ):
                        return
                    if path is None:
                        slot.pending = False
                        slot.cancel = None
                        self._refresh_multi_playing_kind_locked()
                        return
                self._start_slot_playback(mode, kind, path, mode_gen, slot_gen)
            finally:
                with self._lock:
                    slot = self._slots.get(kind)
                    if slot is not None and slot.cancel is cancel_event:
                        slot.cancel = None
                    self._workers.discard(threading.current_thread())
                    self._active_cancels.discard(cancel_event)

        worker = threading.Thread(target=_runner, name=f"MikuAmbientSynth-{kind}", daemon=True)
        with self._lock:
            slot = self._slots.get(kind)
            if (
                self._closed
                or mode_gen != self._request_gen
                or self.target_kind != mode
                or slot is None
                or slot.gen != slot_gen
            ):
                return
            slot.cancel = cancel_event
            self._active_cancels.add(cancel_event)
            self._workers.add(worker)
        worker.start()

    def _ordered_weight_keys(self, weights: dict[str, int]) -> list[str]:
        keys = list(AMBIENT_TRACKS)
        custom_keys = sorted(k for k in weights if is_custom_track_key(k))
        keys.extend(custom_keys[:MAX_CUSTOM_AMBIENT_TRACKS])
        return keys

    def _compute_targets(self, weights: dict[str, int], master_vol: int) -> dict[str, int]:
        targets: dict[str, int] = {}
        for k in self._ordered_weight_keys(weights):
            pct = int(weights.get(k, 0))
            if pct <= 0:
                continue
            if is_custom_track_key(k) and self._get_custom_store().track_wav_path(k) is None:
                continue
            eff = round(master_vol * pct / 100)
            if eff > 0:
                targets[k] = min(100, eff)
        return targets

    def _apply_multi_tracks(self, mode: str, weights: dict[str, int], vol: int, *, reset_gen: bool) -> bool:
        """应用多轨/随机轨道目标音量，按需并行异步合成、热调音量或停止停用轨道。"""
        targets = self._compute_targets(weights, vol)
        if not targets:
            self.stop()
            return False

        to_stop_players: list = []
        to_cancel: list[threading.Event] = []
        vol_updates: list[tuple[object, int]] = []
        immediate_starts: list[tuple[str, Path, int, int]] = []
        async_starts: list[tuple[str, int, int]] = []

        with self._lock:
            if self._closed:
                return False
            self.volume = vol
            self._active_weights = {k: int(weights[k]) for k in targets}
            if not native.IS_WINDOWS:
                self.target_kind = mode
                self.playing_kind = mode
                self._pending_kind = ""
                return True

            if reset_gen or self.target_kind != mode:
                self._request_gen += 1
                if self._fade_cancel is not None:
                    to_cancel.append(self._fade_cancel)
                    self._fade_cancel = None
                if self._is_single_track_kind(self.playing_kind) and self.player is not None:
                    to_stop_players.append(self.player)
                # 取消单轨残留合成任务
                if self._pending_kind:
                    to_cancel.extend(list(self._active_cancels))
                    self._pending_kind = ""
            mode_gen = self._request_gen
            self.target_kind = mode

            # 停掉不再活跃的槽位
            drop_players, drop_cancels = self._collect_slot_stops_locked(exclude=set(targets))
            to_stop_players.extend(drop_players)
            to_cancel.extend(drop_cancels)

            for kind, t_vol in targets.items():
                slot = self._slots.get(kind)
                if slot is None:
                    slot = _TrackSlot(kind)
                    self._slots[kind] = slot
                slot.target_vol = t_vol
                if slot.playing and slot.player is not None:
                    if slot.current_vol != t_vol:
                        slot.current_vol = t_vol
                        vol_updates.append((slot.player, t_vol))
                elif slot.pending:
                    # 该轨已在后台合成中，仅热更新目标音量即可
                    continue
                else:
                    slot.gen += 1
                    sgen = slot.gen
                    ready = self._resolve_ready_wav(kind)
                    if ready is not None:
                        slot.pending = False
                        immediate_starts.append((kind, ready, mode_gen, sgen))
                    else:
                        slot.pending = True
                        async_starts.append((kind, mode_gen, sgen))

            self._refresh_multi_playing_kind_locked()

        for ev in to_cancel:
            ev.set()
        for pl in to_stop_players:
            try:
                pl.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "apply_multi_stop", exc, context="应用多轨配置时停止旧轨失败")
        for pl, new_v in vol_updates:
            try:
                pl.set_volume(new_v)
            except Exception as exc:
                log_exception_throttled("ambient_sound", "apply_multi_volume", exc, context="应用多轨配置时更新音量失败")
        for kind, path, mgen, sgen in immediate_starts:
            self._start_slot_playback(mode, kind, path, mgen, sgen)
        for kind, mgen, sgen in async_starts:
            self._spawn_slot_synth(mode, kind, mgen, sgen)
        return True

    def _pick_next_random_combo_locked(self) -> dict[str, int]:
        candidates = [
            combo for combo in _RANDOM_COMBOS
            if tuple(sorted(combo)) != self._last_random_combo
        ]
        if not candidates:
            candidates = list(_RANDOM_COMBOS)
        chosen = dict(self._rng.choice(candidates))
        self._last_random_combo = tuple(sorted(chosen))
        self._random_combo = chosen
        self._random_started_at = self._clock()
        return chosen

    def _run_random_crossfade(
        self,
        mode_gen: int,
        old_levels: dict[str, int],
        new_combo: dict[str, int],
        fade_cancel: threading.Event,
    ) -> None:
        """后台轻量步进交叉淡入淡出：旧轨柔和淡出、新轨柔和淡入，随时响应取消零阻塞。"""
        try:
            # 1. 并行或顺序确保新组合 WAV 已就绪
            ready_paths: dict[str, Path] = {}
            for kind in AMBIENT_TRACKS:
                if kind not in new_combo:
                    continue
                if fade_cancel.is_set():
                    return
                try:
                    p = self._ensure_track_wav(kind, cancel_event=fade_cancel)
                except Exception:
                    p = None
                if fade_cancel.is_set():
                    return
                if p is not None:
                    ready_paths[kind] = p
            if not ready_paths:
                return

            # 2. 启动所有新增轨（初始音量 0 静音起播，随后平滑推高）
            entering = [k for k in ready_paths if k not in old_levels]
            staying = [k for k in ready_paths if k in old_levels]
            departing = [k for k in old_levels if k not in ready_paths]

            for kind in entering:
                if fade_cancel.is_set():
                    return
                with self._lock:
                    if (
                        self._closed
                        or mode_gen != self._request_gen
                        or self.target_kind != "random"
                        or fade_cancel.is_set()
                        or self._fade_cancel is not fade_cancel
                    ):
                        return
                    slot = self._slots.get(kind)
                    if slot is None:
                        slot = _TrackSlot(kind)
                        self._slots[kind] = slot
                    slot.gen += 1
                    sgen = slot.gen
                    slot.target_vol = round(self.volume * new_combo[kind] / 100)
                self._start_slot_playback(
                    "random",
                    kind,
                    ready_paths[kind],
                    mode_gen,
                    sgen,
                    initial_vol=0,
                    fade_cancel=fade_cancel,
                )

            # 3. 12 步等功率余弦交叉淡入淡出
            steps = self._fade_steps
            delay = self._fade_step_delay
            half_pi = 0.5 * math.pi
            for step in range(1, steps + 1):
                if delay > 0.0 and fade_cancel.wait(timeout=delay):
                    return
                if fade_cancel.is_set():
                    return
                progress = step / float(steps)
                in_gain = math.sin(half_pi * progress)
                out_gain = math.cos(half_pi * progress)
                updates: list[tuple[object, int]] = []
                with self._lock:
                    if (
                        self._closed
                        or mode_gen != self._request_gen
                        or self.target_kind != "random"
                        or fade_cancel.is_set()
                        or self._fade_cancel is not fade_cancel
                    ):
                        return
                    master_vol = self.volume
                    for kind in departing:
                        slot = self._slots.get(kind)
                        if slot is not None and slot.playing and slot.player is not None:
                            v = max(0, min(100, round(old_levels[kind] * out_gain)))
                            slot.current_vol = v
                            updates.append((slot.player, v))
                    for kind in entering:
                        slot = self._slots.get(kind)
                        if slot is not None and slot.playing and slot.player is not None:
                            target_v = max(0, min(100, round(master_vol * new_combo[kind] / 100)))
                            v = max(0, min(100, round(target_v * in_gain)))
                            slot.target_vol = target_v
                            slot.current_vol = v
                            updates.append((slot.player, v))
                    for kind in staying:
                        slot = self._slots.get(kind)
                        if slot is not None and slot.playing and slot.player is not None:
                            target_v = max(0, min(100, round(master_vol * new_combo[kind] / 100)))
                            start_v = old_levels[kind]
                            v = max(0, min(100, round(start_v + (target_v - start_v) * progress)))
                            slot.target_vol = target_v
                            slot.current_vol = v
                            updates.append((slot.player, v))
                for pl, v in updates:
                    try:
                        pl.set_volume(v)
                    except Exception as exc:
                        log_exception_throttled("ambient_sound", "fade_step_volume", exc, context="白噪音淡入淡出步进音量失败")

            # 4. 淡出完成：停止退场轨并精确对齐新轨音量
            stops: list = []
            finals: list[tuple[object, int]] = []
            with self._lock:
                if (
                    self._closed
                    or mode_gen != self._request_gen
                    or self.target_kind != "random"
                    or fade_cancel.is_set()
                    or self._fade_cancel is not fade_cancel
                ):
                    return
                master_vol = self.volume
                for kind in departing:
                    slot = self._slots.get(kind)
                    if slot is not None:
                        slot.gen += 1
                        slot.target_vol = 0
                        slot.current_vol = 0
                        slot.pending = False
                        if slot.playing and slot.player is not None:
                            stops.append(slot.player)
                        slot.playing = False
                for kind in ready_paths:
                    slot = self._slots.get(kind)
                    if slot is not None and slot.playing and slot.player is not None:
                        target_v = max(0, min(100, round(master_vol * new_combo[kind] / 100)))
                        slot.target_vol = target_v
                        slot.current_vol = target_v
                        finals.append((slot.player, target_v))
                self._refresh_multi_playing_kind_locked()
            for pl in stops:
                try:
                    pl.stop()
                except Exception as exc:
                    log_exception_throttled("ambient_sound", "fade_finish_stop", exc, context="白噪音淡出完成停止退场轨失败")
            for pl, v in finals:
                try:
                    pl.set_volume(v)
                except Exception as exc:
                    log_exception_throttled("ambient_sound", "fade_finish_volume", exc, context="白噪音淡入完成对齐终态音量失败")
        finally:
            with self._lock:
                if self._fade_cancel is fade_cancel:
                    self._fade_cancel = None
                self._workers.discard(threading.current_thread())
                self._active_cancels.discard(fade_cancel)

    def rotate_random(self, *, crossfade: bool = True) -> bool:
        """在随机氛围模式下抽取与当前不同的新音景组合，并以交叉淡入淡出平滑过渡。"""
        old_fade_cancel: threading.Event | None = None
        with self._lock:
            if self._closed or self.target_kind != "random" or self.volume <= 0:
                return False
            new_combo = self._pick_next_random_combo_locked()
            self._active_weights = dict(new_combo)
            vol = self.volume
            if not native.IS_WINDOWS:
                self.playing_kind = "random"
                return True

            old_fade_cancel = self._fade_cancel
            self._fade_cancel = None
            old_levels = {
                k: max(1, slot.current_vol if slot.current_vol > 0 else slot.target_vol)
                for k, slot in self._slots.items()
                if slot.playing and slot.player is not None
            }
            mode_gen = self._request_gen

        if old_fade_cancel is not None:
            old_fade_cancel.set()

        if not crossfade or not old_levels:
            return self._apply_multi_tracks("random", new_combo, vol, reset_gen=False)

        fade_cancel = threading.Event()
        worker = threading.Thread(
            target=self._run_random_crossfade,
            args=(mode_gen, old_levels, dict(new_combo), fade_cancel),
            name="MikuAmbientCrossfade",
            daemon=True,
        )
        with self._lock:
            if self._closed or mode_gen != self._request_gen or self.target_kind != "random":
                return False
            self._fade_cancel = fade_cancel
            self._active_cancels.add(fade_cancel)
            self._workers.add(worker)
        worker.start()
        return True

    def current_random_tracks(self) -> tuple[str, ...]:
        """返回当前随机氛围抽中的轨道键名元组（按标准轨序）。"""
        with self._lock:
            return tuple(k for k in AMBIENT_TRACKS if self._random_combo.get(k, 0) > 0)

    def active_tracks_summary(self) -> str:
        """返回当前正在发声的白噪音摘要文案（供专注迷你条与提示使用，含已激活的自定义本地音轨）。"""
        with self._lock:
            kind = self.playing_kind or self.target_kind
            if not kind:
                return ""
            if kind in _VALID_KINDS:
                return AMBIENT_LABELS.get(kind, "")
            if is_custom_track_key(kind):
                return self._get_custom_store().track_label(kind) or "自定义白噪音"
            if kind == "mixer":
                parts = [
                    f"{_TRACK_SHORT_LABELS[k]} {self._active_weights[k]}%"
                    for k in AMBIENT_TRACKS
                    if self._active_weights.get(k, 0) > 0
                ]
                for ck in sorted(k for k in self._active_weights if is_custom_track_key(k)):
                    pct = self._active_weights.get(ck, 0)
                    if pct > 0:
                        label = self._get_custom_store().track_label(ck) or "自选"
                        parts.append(f"{label} {pct}%")
                return " · ".join(parts)
            if kind == "random":
                names = [
                    AMBIENT_LABELS[k]
                    for k in AMBIENT_TRACKS
                    if self._random_combo.get(k, 0) > 0
                ]
                return ("随机 · " + " + ".join(names)) if names else AMBIENT_LABELS["random"]
            return ""

    def set_volume(self, volume):
        """热同步白噪音总音量；单轨、多轨混音（含自定义轨）与随机氛围均立即生效，所有播放器 I/O 均在锁外执行。"""
        vol = max(0, min(100, int(volume)))
        need_stop = False
        single_player = None
        slot_updates: list[tuple[object, int]] = []
        slot_stops: list = []
        reapply_multi: tuple[str, dict[str, int]] | None = None
        with self._lock:
            if self._closed:
                return False
            self.volume = vol
            if vol <= 0:
                need_stop = True
            elif self._is_single_track_kind(self.playing_kind) and self.player is not None:
                single_player = self.player
            elif self.target_kind in ("mixer", "random"):
                weights = self._mix_weights if self.target_kind == "mixer" else self._random_combo
                all_keys = self._ordered_weight_keys(weights)
                if not native.IS_WINDOWS:
                    self._active_weights = {
                        k: int(weights[k])
                        for k in all_keys
                        if round(vol * int(weights.get(k, 0)) / 100) > 0
                    }
                    self.playing_kind = self.target_kind if self._active_weights else ""
                    return bool(self._active_weights)
                # 若总音量提高使原本被四舍五入为 0 的轨道变为 > 0，走统一多轨刷新
                need_reapply = False
                for k in all_keys:
                    pct = int(weights.get(k, 0))
                    eff = round(vol * pct / 100) if pct > 0 else 0
                    slot = self._slots.get(k)
                    if eff > 0 and (slot is None or (not slot.playing and not slot.pending)):
                        if is_custom_track_key(k) and self._get_custom_store().track_wav_path(k) is None:
                            continue
                        need_reapply = True
                        break
                if need_reapply and self._fade_cancel is None:
                    reapply_multi = (self.target_kind, dict(weights))
                else:
                    for k, slot in self._slots.items():
                        pct = int(weights.get(k, 0))
                        eff = min(100, round(vol * pct / 100)) if pct > 0 else 0
                        slot.target_vol = eff
                        if slot.playing and slot.player is not None:
                            if eff <= 0:
                                slot.playing = False
                                slot.current_vol = 0
                                slot_stops.append(slot.player)
                            elif self._fade_cancel is None and slot.current_vol != eff:
                                slot.current_vol = eff
                                slot_updates.append((slot.player, eff))
                    self._active_weights = {
                        k: int(weights[k])
                        for k in all_keys
                        if round(vol * int(weights.get(k, 0)) / 100) > 0
                    }
                    self._refresh_multi_playing_kind_locked()
        if need_stop:
            self.stop()
            return False
        if reapply_multi is not None:
            return self._apply_multi_tracks(reapply_multi[0], reapply_multi[1], vol, reset_gen=False)
        if single_player is not None:
            single_player.set_volume(vol)
        for pl in slot_stops:
            try:
                pl.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "set_volume_slot_stop", exc, context="主音量归零停止槽位播放器失败")
        for pl, new_v in slot_updates:
            try:
                pl.set_volume(new_v)
            except Exception as exc:
                log_exception_throttled("ambient_sound", "set_volume_slot_update", exc, context="主音量更新槽位音量失败")
        return True

    def sync(self, active, setting, volume, weather_effect="", *, mix=None):
        """根据是否处于专注中、模式、总音量、天气与多轨配比同步播放，所有播放器 I/O 在锁外执行，零阻塞 GUI 主线程。"""
        deferred_action: tuple | None = None
        need_volume_sync = False
        player = None
        stale_cancels: list[threading.Event] = []
        prev_players: list = []
        ready_path: Path | None = None
        kind = ""
        gen = 0
        vol = max(0, min(100, int(volume)))

        with self._lock:
            if self._closed:
                return False
            if not active or vol <= 0 or setting == "off":
                deferred_action = ("stop",)
            elif setting == "mixer":
                # 多轨调音台模式（平滑融合内置 5 轨与已导入自定义本地轨）
                norm_mix = normalize_ambient_mix_with_custom(mix if mix is not None else self._mix_weights)
                self._mix_weights = norm_mix
                need_reset = self.target_kind != "mixer"
                deferred_action = ("multi", "mixer", norm_mix, vol, need_reset)
            elif setting == "random":
                # 随机氛围模式（支持超时自动柔和交叉淡入淡出轮换）
                if self.target_kind == "random" and self._random_combo:
                    self.volume = vol
                    if self._clock() - self._random_started_at >= self.random_rotate_seconds:
                        deferred_action = ("rotate",)
                    elif self._fade_cancel is not None:
                        return True
                    else:
                        deferred_action = ("multi", "random", dict(self._random_combo), vol, False)
                else:
                    combo = self._pick_next_random_combo_locked()
                    deferred_action = ("multi", "random", dict(combo), vol, True)
            else:
                # 单轨模式（rain / wind / study / fireplace / night / auto_weather）
                kind = resolve_ambient_kind(setting, weather_effect)
                if not kind:
                    deferred_action = ("stop",)
                else:
                    self.volume = vol
                    self._active_weights = {kind: 100}
                    if not native.IS_WINDOWS:
                        self.target_kind = kind
                        self.playing_kind = kind
                        self._pending_kind = ""
                        return True

                    if kind == self.playing_kind and kind == self.target_kind and self.player is not None:
                        player = self.player
                        need_volume_sync = True
                        gen = self._request_gen
                    elif kind == self.target_kind and self._pending_kind == kind:
                        # 同一单轨音效已在后台合成中，直接热更新音量并复用既有后台任务。
                        return True
                    else:
                        self._request_gen += 1
                        gen = self._request_gen
                        stale_cancels = list(self._active_cancels)
                        if self._fade_cancel is not None:
                            stale_cancels.append(self._fade_cancel)
                            self._fade_cancel = None
                        if self._is_single_track_kind(self.playing_kind) and self.playing_kind != kind and self.player is not None:
                            prev_players.append(self.player)
                        slot_stops, slot_cancels = self._collect_slot_stops_locked()
                        prev_players.extend(slot_stops)
                        stale_cancels.extend(slot_cancels)
                        self.target_kind = kind
                        self.playing_kind = ""
                        ready = self._resolve_ready_wav(kind)
                        if ready is not None:
                            self._pending_kind = ""
                            ready_path = ready
                        else:
                            self._pending_kind = kind
                            ready_path = None

        if deferred_action is not None:
            op = deferred_action[0]
            if op == "stop":
                self.stop()
                return False
            if op == "rotate":
                return self.rotate_random(crossfade=True)
            if op == "multi":
                _, mode_name, weights, m_vol, need_reset = deferred_action
                return self._apply_multi_tracks(mode_name, weights, m_vol, reset_gen=need_reset)

        if need_volume_sync:
            player.set_volume(vol)
            return True
        for ev in stale_cancels:
            ev.set()
        for pl in prev_players:
            try:
                pl.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "sync_prev_stop", exc, context="切换白噪音时停止旧播放器失败")
        if ready_path is not None:
            return self._start_playback(kind, ready_path, gen)

        cancel_event = threading.Event()

        def _runner():
            try:
                self._prepare_and_play(gen, kind, cancel_event)
            finally:
                with self._lock:
                    self._workers.discard(threading.current_thread())
                    self._active_cancels.discard(cancel_event)

        worker = threading.Thread(target=_runner, name=f"MikuAmbientSynth-{kind}", daemon=True)
        with self._lock:
            if self._closed or gen != self._request_gen or self.target_kind != kind:
                return False
            self._active_cancels.add(cancel_event)
            self._workers.add(worker)
        worker.start()
        return True

    def wait_idle(self, timeout=5.0):
        """等待所有在途后台合成及淡入淡出线程完成（主要供单元测试使用）。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                workers = list(self._workers)
            alive = [w for w in workers if w.is_alive()]
            if not alive:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            alive[0].join(timeout=min(0.1, remaining))

    def stop(self):
        with self._lock:
            self._request_gen += 1
            self.target_kind = ""
            self.playing_kind = ""
            self._pending_kind = ""
            self._active_weights = {}
            self._random_combo = {}
            cancels = list(self._active_cancels)
            if self._fade_cancel is not None:
                cancels.append(self._fade_cancel)
                self._fade_cancel = None
            players = []
            if self.player is not None:
                players.append(self.player)
            slot_stops, slot_cancels = self._collect_slot_stops_locked()
            players.extend(slot_stops)
            cancels.extend(slot_cancels)
        for ev in cancels:
            ev.set()
        for pl in players:
            try:
                pl.stop()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "stop_all_players", exc, context="停止白噪音播放器失败")

    def close(self):
        with self._lock:
            self._closed = True
            self._request_gen += 1
            self.target_kind = ""
            self.playing_kind = ""
            self._pending_kind = ""
            self._active_weights = {}
            self._random_combo = {}
            cancels = list(self._active_cancels)
            if self._fade_cancel is not None:
                cancels.append(self._fade_cancel)
                self._fade_cancel = None
            players = []
            if self.player is not None:
                players.append(self.player)
                self.player = None
            for slot in self._slots.values():
                slot.gen += 1
                slot.playing = False
                slot.pending = False
                if slot.cancel is not None:
                    cancels.append(slot.cancel)
                    slot.cancel = None
                if slot.player is not None:
                    players.append(slot.player)
                    slot.player = None
            self._slots.clear()
        for ev in cancels:
            ev.set()
        for pl in players:
            try:
                pl.close()
            except Exception as exc:
                log_exception_throttled("ambient_sound", "close_all_players", exc, context="关闭白噪音播放器失败")
        self.wait_idle(timeout=0.5)

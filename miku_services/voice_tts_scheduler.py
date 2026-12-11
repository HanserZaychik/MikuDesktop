# -*- coding: utf-8 -*-
"""本机离线 TTS 全局优先级单飞调度器与启动后低优静默预热（纯标准库，零 PySide6 依赖）。

优先级层级（数值越小优先级越高）：
- ``P0_CHAT = 0``：流式/非流式聊天朗读与设置页试听；
- ``P1_EVENT = 1``：Tier 2 动态互动事件合成；
- ``P2_WARMUP = 2``：启动后低优静默预热与 Tier 1 瞬时交互后台缓存补录。

默认单并发（``max_workers=1``），彻底消灭多路 ``/tts`` 并发冲击单卡 GPT-SoVITS 导致的显存踩踏与延迟雪崩。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import sys
import threading
import time
from typing import Any, Callable

from miku_core.runtime_log import log_exception_throttled


P0_CHAT: int = 0
P1_EVENT: int = 1
P2_WARMUP: int = 2

WARMUP_DEFAULT_DELAY_SEC: float = 30.0
WARMUP_ITEM_INTERVAL_SEC: float = 1.5
WARMUP_MAX_ITEMS_PER_SESSION: int = 16

_GREETING_WARMUP_LINES: dict[str, tuple[str, ...]] = {
    "greeting_morning": (
        "早安呀！新的一天开始啦，今天也要元气满满地一起加油哦！",
        "早上好呀！外面的阳光一定很舒服，我会一直在桌面陪着你的。",
        "早安，睡得好吗？深呼吸一下，准备开启美好的一天吧！",
    ),
    "greeting_afternoon": (
        "午安呀，忙了一上午辛苦啦，记得好好吃午饭休息一下哦。",
        "下午好！要是有点犯困的话，就看看我提提神吧！",
        "嘿嘿，下午茶时间到啦，别光顾着看屏幕，伸个懒腰吧！",
    ),
    "greeting_evening": (
        "晚上好呀！今天也辛苦啦，接下来的时间就轻松一点吧。",
        "欢迎回来！我一直在桌面晃着脚丫等你呢，今晚想听点歌吗？",
        "傍晚的风一定很温柔吧，今天发生什么好玩的事了吗？",
    ),
    "greeting_night": (
        "已经很晚啦，今天辛苦了。先什么都别想，早点休息吧，晚安呀。",
        "夜深了哦，星星都出来眨眼睛啦，快钻进暖和的被窝里做个好梦吧。",
        "还在忙吗？别熬太晚了呀，我会安安静静亮着小灯陪着你的。",
    ),
}
_GREETING_ORDER: tuple[str, ...] = (
    "greeting_morning",
    "greeting_afternoon",
    "greeting_evening",
    "greeting_night",
)


@dataclass
class _ScheduledTask:
    priority: int
    seq: int
    fn: Callable[[], Any]
    is_stale: Callable[[], bool] | None = None
    on_done: Callable[[Any, BaseException | None], None] | None = None
    done_event: threading.Event | None = None
    label: str = ""
    result: Any = None
    error: BaseException | None = None
    skipped: bool = False
    started: bool = False
    cancelled: bool = field(default=False)


class LocalTtsScheduler:
    """线程安全的全局本机 TTS 优先级单飞调度器（P0 > P1 > P2，默认单并发 max_workers=1）。"""

    def __init__(self, *, max_workers: int = 1, name_prefix: str = "MikuLocalTTS"):
        self.max_workers = max(1, int(max_workers))
        self._name_prefix = str(name_prefix or "MikuLocalTTS")
        self._cond = threading.Condition()
        self._heap: list[tuple[int, int, _ScheduledTask]] = []
        self._seq = 0
        self._closed = False
        self._workers: list[threading.Thread] = []
        self._queued_high_prio = 0
        self._active_high_prio = 0
        self._active_count = 0

    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closed

    def pending_count(self) -> int:
        with self._cond:
            return len(self._heap)

    def has_higher_priority_pending(self) -> bool:
        """是否存在排队中或执行中的 P0/P1 任务，用于 P2 预热自动让路。"""
        with self._cond:
            return (self._queued_high_prio + self._active_high_prio) > 0

    def active_worker_threads(self) -> tuple[threading.Thread, ...]:
        with self._cond:
            return tuple(t for t in self._workers if t.is_alive())

    @staticmethod
    def _check_stale(is_stale: Callable[[], bool] | None) -> bool:
        if is_stale is None:
            return False
        try:
            return bool(is_stale())
        except Exception:
            return True

    def _ensure_workers_locked(self) -> None:
        self._workers = [t for t in self._workers if t.is_alive()]
        while len(self._workers) < self.max_workers:
            idx = len(self._workers) + 1
            t = threading.Thread(
                target=self._worker_loop,
                name=f"{self._name_prefix}-W{idx}",
                daemon=True,
            )
            self._workers.append(t)
            t.start()

    def submit(
        self,
        fn: Callable[[], Any],
        *,
        priority: int = P1_EVENT,
        is_stale: Callable[[], bool] | None = None,
        on_done: Callable[[Any, BaseException | None], None] | None = None,
        label: str = "",
    ) -> bool:
        """向本机单飞队列投递异步合成任务；若调度器已关闭或任务入队前已过期则返回 False。"""
        if self._check_stale(is_stale):
            return False
        prio = int(priority)
        with self._cond:
            if self._closed:
                return False
            self._seq += 1
            task = _ScheduledTask(
                priority=prio,
                seq=self._seq,
                fn=fn,
                is_stale=is_stale,
                on_done=on_done,
                label=label,
            )
            heapq.heappush(self._heap, (prio, task.seq, task))
            if prio < P2_WARMUP:
                self._queued_high_prio += 1
            self._ensure_workers_locked()
            self._cond.notify()
        return True

    def run_blocking(
        self,
        fn: Callable[[], Any],
        *,
        priority: int = P0_CHAT,
        is_stale: Callable[[], bool] | None = None,
        poll_interval: float = 0.05,
        label: str = "",
    ) -> Any:
        """同步提交任务到本机单飞通道并等待完成；等待期间若已过期/关闭立即返回 None。"""
        if self._check_stale(is_stale):
            return None
        prio = int(priority)
        done_evt = threading.Event()
        with self._cond:
            if self._closed:
                return None
            self._seq += 1
            task = _ScheduledTask(
                priority=prio,
                seq=self._seq,
                fn=fn,
                is_stale=is_stale,
                done_event=done_evt,
                label=label,
            )
            heapq.heappush(self._heap, (prio, task.seq, task))
            if prio < P2_WARMUP:
                self._queued_high_prio += 1
            self._ensure_workers_locked()
            self._cond.notify()

        step = max(0.01, float(poll_interval))
        while not done_evt.wait(timeout=step):
            with self._cond:
                closed = self._closed
                started = task.started
            if closed:
                task.cancelled = True
                return None
            if self._check_stale(is_stale):
                task.cancelled = True
                if not started:
                    return None
                # 已进入执行但调用方已作废，直接放弃结果避免阻塞打断响应
                return None

        if task.skipped or task.cancelled:
            return None
        if task.error is not None:
            raise task.error
        return task.result

    def _worker_loop(self) -> None:
        while True:
            task: _ScheduledTask | None = None
            with self._cond:
                while not self._closed and not self._heap:
                    self._cond.wait(timeout=0.5)
                if self._closed:
                    return
                _prio, _seq, task = heapq.heappop(self._heap)
                if task.priority < P2_WARMUP:
                    self._queued_high_prio = max(0, self._queued_high_prio - 1)
                if task.cancelled or self._check_stale(task.is_stale):
                    task.skipped = True
                    if task.done_event is not None:
                        task.done_event.set()
                    continue
                task.started = True
                self._active_count += 1
                if task.priority < P2_WARMUP:
                    self._active_high_prio += 1

            try:
                task.result = task.fn()
            except BaseException as exc:  # noqa: BLE001
                task.error = exc
            finally:
                with self._cond:
                    self._active_count = max(0, self._active_count - 1)
                    if task.priority < P2_WARMUP:
                        self._active_high_prio = max(0, self._active_high_prio - 1)
                if task.done_event is not None:
                    task.done_event.set()
                if task.on_done is not None:
                    try:
                        task.on_done(task.result, task.error)
                    except Exception as cb_exc:
                        log_exception_throttled(
                            "voice_tts_scheduler",
                            "task_on_done",
                            cb_exc,
                            context="本机 TTS 单飞调度完成回调异常",
                            interval=60.0,
                        )

    def shutdown(self, *, wait: bool = False, timeout: float = 1.5) -> None:
        """优雅关闭调度器：作废全部未出队任务并唤醒所有等待线程，确保零残留线程。"""
        dropped: list[_ScheduledTask] = []
        with self._cond:
            if not self._closed:
                self._closed = True
            while self._heap:
                _prio, _seq, task = heapq.heappop(self._heap)
                task.skipped = True
                task.cancelled = True
                dropped.append(task)
            self._queued_high_prio = 0
            workers = list(self._workers)
            self._cond.notify_all()

        for task in dropped:
            if task.done_event is not None:
                task.done_event.set()

        if wait and workers:
            deadline = time.monotonic() + max(0.0, float(timeout))
            for t in workers:
                if not t.is_alive() or t is threading.current_thread():
                    continue
                remain = deadline - time.monotonic()
                if remain <= 0.0:
                    break
                t.join(timeout=remain)

    close = shutdown


def build_warmup_candidates(
    hour: int,
    *,
    max_items: int = WARMUP_MAX_ITEMS_PER_SESSION,
) -> list[tuple[str, str, str | None]]:
    """构造启动低优预热候选列表：优先覆盖当日时段基础问候 + 高频 Vocaloid 彩蛋经典台词。"""
    from miku_services.voice_text_and_pack import greeting_category_for_hour

    cap = max(1, int(max_items))
    items: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str]] = set()

    def _add(cat: str, text: str, emo: str | None = None) -> None:
        clean = str(text or "").strip()
        if not clean or len(items) >= cap:
            return
        key = (cat, clean)
        if key in seen:
            return
        seen.add(key)
        items.append((cat, clean, emo))

    cur_cat = greeting_category_for_hour(hour)
    for line in _GREETING_WARMUP_LINES.get(cur_cat, ()):
        _add(cur_cat, line, None)

    try:
        cur_idx = _GREETING_ORDER.index(cur_cat)
    except ValueError:
        cur_idx = 0
    next_cat = _GREETING_ORDER[(cur_idx + 1) % len(_GREETING_ORDER)]
    for line in _GREETING_WARMUP_LINES.get(next_cat, ())[:2]:
        _add(next_cat, line, None)

    try:
        from miku_core.addressing import apply_user_address
        from miku_core.vocaloid_eggs import VOCALOID_CLASSICS

        for song in VOCALOID_CLASSICS:
            if len(items) >= cap:
                break
            if song.lines:
                _add("vocaloid_egg", apply_user_address(song.lines[0]), "happy")
    except Exception as exc:
        log_exception_throttled(
            "voice_tts_scheduler",
            "warmup_vocaloid_eggs",
            exc,
            context="构建 Vocaloid 彩蛋预热候选失败",
            interval=60.0,
        )

    return items[:cap]


def _resolve_health_checker():
    ve_mod = sys.modules.get("voice_engine") or sys.modules.get("miku_services.voice_engine")
    if ve_mod is not None and callable(getattr(ve_mod, "check_local_tts_health", None)):
        return ve_mod.check_local_tts_health
    from miku_services.voice_tts_http import check_local_tts_health
    return check_local_tts_health


def should_start_local_warmup(manager, settings: dict) -> bool:
    """校验当前运行环境与配置是否允许启动本机 TTS 低优预热。"""
    with manager._lock:
        if manager._closed:
            return False
    ctrl = getattr(manager, "controller", None)
    if getattr(ctrl, "closing", False):
        return False
    args = getattr(ctrl, "args", None)
    if bool(getattr(args, "smoke_test", False)) or bool(getattr(args, "offline", False)):
        return False
    if str(settings.get("tts_mode", "off") or "off").strip().lower() != "local":
        return False
    if not bool(settings.get("tts_event_dynamic_local", True)):
        return False
    if not bool(settings.get("tts_event_warmup_enabled", True)):
        return False
    return True


class LocalTtsWarmupController:
    """启动后延迟低优静默预热调度器：健康就绪后慢速投递 P2_WARMUP，P0/P1 到达自动让路。"""

    def __init__(
        self,
        manager,
        *,
        delay_sec: float = WARMUP_DEFAULT_DELAY_SEC,
        item_interval_sec: float = WARMUP_ITEM_INTERVAL_SEC,
        max_items: int = WARMUP_MAX_ITEMS_PER_SESSION,
    ):
        self._manager = manager
        self.delay_sec = max(0.0, float(delay_sec))
        self.item_interval_sec = max(0.0, float(item_interval_sec))
        self.max_items = max(1, int(max_items))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._completed_once = False
        self.warmed_count = 0

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def schedule(
        self,
        *,
        delay_sec: float | None = None,
        item_interval_sec: float | None = None,
        max_items: int | None = None,
        candidates=None,
    ) -> bool:
        """安排一次启动后低优预热（会话内幂等，满足门控才拉起后台轻量守候线程）。"""
        settings = self._manager._settings()
        if not should_start_local_warmup(self._manager, settings):
            return False
        eff_delay = self.delay_sec if delay_sec is None else max(0.0, float(delay_sec))
        eff_interval = self.item_interval_sec if item_interval_sec is None else max(0.0, float(item_interval_sec))
        eff_max = self.max_items if max_items is None else max(1, int(max_items))
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            if self._completed_once and candidates is None:
                return False
            self._stop_event.clear()
            t = threading.Thread(
                target=self._run_loop,
                args=(eff_delay, eff_interval, eff_max, candidates),
                name="MikuLocalTTSWarmup",
                daemon=True,
            )
            self._thread = t
            t.start()
        return True

    def stop(self, *, wait: bool = False, timeout: float = 1.0) -> None:
        """立刻中止预热等待与后续投递，绝不阻塞退出。"""
        with self._lock:
            self._stop_event.set()
            t = self._thread
        if wait and t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.0, float(timeout)))

    def _should_abort(self) -> bool:
        if self._stop_event.is_set():
            return True
        return not should_start_local_warmup(self._manager, self._manager._settings())

    def _scheduler(self):
        return getattr(self._manager, "_local_scheduler", None)

    def _wait_for_idle_slot(self) -> bool:
        """若存在 P0/P1 任务或聊天播报进行中，主动让路直至本机单飞通道空闲。"""
        sched = self._scheduler()
        while not self._should_abort():
            busy_sched = sched is not None and sched.has_higher_priority_pending()
            busy_chat = False
            try:
                busy_chat = bool(self._manager._is_chat_speech_active())
            except Exception:
                busy_chat = False
            if not busy_sched and not busy_chat:
                return True
            if self._stop_event.wait(timeout=0.1):
                return False
        return False

    def _run_loop(self, delay_sec: float, item_interval_sec: float, max_items: int, explicit_candidates) -> None:
        from miku_services.voice_text_and_pack import DEFAULT_LOCAL_TTS_URL, build_event_tts_plan, prepare_tts_text

        try:
            if delay_sec > 0.0 and self._stop_event.wait(timeout=delay_sec):
                return
            if self._should_abort():
                return

            settings = self._manager._settings()
            local_url = str(settings.get("tts_local_url") or DEFAULT_LOCAL_TTS_URL)
            health_fn = _resolve_health_checker()
            try:
                ok, _msg, data = health_fn(local_url, timeout=1.5)
            except Exception:
                return
            if not ok or self._should_abort():
                return
            if isinstance(data, dict) and data:
                try:
                    self._manager._record_local_health_data(data)
                except Exception as exc:
                    log_exception_throttled(
                        "voice_tts_scheduler",
                        "warmup_record_health",
                        exc,
                        context="预热阶段记录本机 TTS 健康快照失败",
                        interval=60.0,
                    )

            if explicit_candidates is not None:
                cand_list = list(explicit_candidates)
            else:
                cand_list = build_warmup_candidates(self._manager._current_hour(), max_items=max_items)

            sched = self._scheduler()
            if sched is None:
                return

            synthesized = 0
            for item in cand_list:
                if synthesized >= max_items or self._should_abort():
                    break
                if not self._wait_for_idle_slot():
                    break
                if len(item) >= 3:
                    cat, raw_text, emo = item[0], item[1], item[2]
                else:
                    cat, raw_text, emo = item[0], item[1], None
                clean_text = prepare_tts_text(raw_text)
                if not clean_text:
                    continue

                latest_settings = self._manager._settings()
                if not should_start_local_warmup(self._manager, latest_settings):
                    break
                cur_url = str(latest_settings.get("tts_local_url") or DEFAULT_LOCAL_TTS_URL)
                avail = self._manager._get_local_available_moods(cur_url)
                plan = build_event_tts_plan(
                    latest_settings,
                    category=cat,
                    clean_text=clean_text,
                    tts_mode="local",
                    eff_hour=self._manager._current_hour(),
                    emotion=emo,
                    available_moods=avail,
                )
                cache_key = self._manager.event_tts_cache.make_key(
                    plan["tts_mode"],
                    plan["endpoint_key"],
                    plan["voice_key"],
                    plan["emotion"],
                    plan["speed"],
                    clean_text,
                )
                if not cache_key or self._manager.event_tts_cache.get(cache_key) is not None:
                    continue

                item_done = threading.Event()
                saved_box = [False]

                def _is_stale(ck=cache_key) -> bool:
                    return self._should_abort() or (self._manager.event_tts_cache.get(ck) is not None)

                def _do_warm(txt=clean_text, cfg=plan["cfg"], ck=cache_key) -> None:
                    if _is_stale():
                        return
                    res = self._manager._synthesize_tts_audio(txt, cfg, stop_check=self._should_abort)
                    if res is not None:
                        path = self._manager.event_tts_cache.put(ck, res[0], res[1])
                        if path is not None:
                            saved_box[0] = True

                def _on_done(_res, _err, ev=item_done) -> None:
                    ev.set()

                if not sched.submit(_do_warm, priority=P2_WARMUP, is_stale=_is_stale, on_done=_on_done, label=f"warmup:{cat}"):
                    continue

                while not item_done.wait(timeout=0.1):
                    if self._stop_event.is_set() or sched.closed:
                        return

                if saved_box[0]:
                    synthesized += 1
                    with self._lock:
                        self.warmed_count += 1
                if synthesized < max_items and item_interval_sec > 0.0:
                    if self._stop_event.wait(timeout=item_interval_sec):
                        return

            with self._lock:
                self._completed_once = True
        except Exception:
            return

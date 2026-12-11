# -*- coding: utf-8 -*-
"""内容寻址动态事件 TTS 持久化缓存与云端每日配额保护（纯标准库，零 PySide6 依赖）。

每日云端配额（``tts_event_api_daily_limit``）语义：
- ``limit > 0``：每个自然日（``YYYY-MM-DD``）最多允许发起 ``limit`` 次新的云端 API 动态事件合成；
  达到上限后停止发起新云端请求，但已落盘的缓存条目仍可 0ms 瞬播且不扣配额；
- ``limit <= 0``：仅使用本地已缓存音频，禁止发起新的云端 API 动态事件合成（防偷跑额度）。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import uuid

from miku_core.runtime_log import log_exception_throttled
from miku_services.voice_text_and_pack import _detect_audio_ext, prepare_tts_text


_AUDIO_EXTS: tuple[str, ...] = (".wav", ".mp3", ".ogg", ".flac")
_SAFE_KEY_RE = re.compile(r"^[a-f0-9]{16,128}$", re.IGNORECASE)
_MIN_AUDIO_BYTES = 8
_QUOTA_FILENAME = "api_daily_quota.json"

DEFAULT_LOCAL_EVENT_SLA_MS: float = 2200.0
DEFAULT_API_EVENT_SLA_MS: float = 1800.0
DEFAULT_NO_FALLBACK_EVENT_SLA_MS: float = 3500.0
_RELAXED_SLA_CATEGORIES = frozenset(("vocaloid_egg", "egg"))


def is_valid_audio_bytes(data: bytes | bytearray | memoryview | None) -> bool:
    """校验音频字节非空且具备安全可播的常见音频文件头（WAV/MP3/OGG/FLAC/MP4）。"""
    if not data:
        return False
    raw = bytes(data) if not isinstance(data, bytes) else data
    if len(raw) < _MIN_AUDIO_BYTES:
        return False
    if raw.startswith(b"RIFF"):
        return True
    if raw.startswith(b"ID3"):
        return True
    if raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0:
        return True
    if raw.startswith((b"OggS", b"fLaC")):
        return True
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        return True
    return False


def _is_valid_audio_file(path: Path) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or st.st_size < _MIN_AUDIO_BYTES:
        return False
    try:
        with path.open("rb") as fp:
            head = fp.read(32)
    except OSError:
        return False
    return is_valid_audio_bytes(head)


def build_event_tts_cache_key(
    tts_mode: str,
    endpoint_key: str,
    voice_key: str,
    emotion: str,
    speed: float,
    text: str,
) -> str:
    """按统一规范生成内容寻址 SHA-256 键。文本清洗后为空返回空串。"""
    norm_text = prepare_tts_text(text)
    if not norm_text:
        return ""
    mode_s = str(tts_mode or "").strip().lower()
    ep_s = str(endpoint_key or "").strip().lower()
    voice_s = str(voice_key or "").strip().lower()
    emo_s = str(emotion or "neutral").strip().lower() or "neutral"
    try:
        spd = float(speed)
        if not math.isfinite(spd):
            spd = 1.0
    except (TypeError, ValueError):
        spd = 1.0
    raw = f"{mode_s}|{ep_s}|{voice_s}|{emo_s}|{spd:.2f}|{norm_text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_ext(ext: str, audio_bytes: bytes) -> str:
    cand = str(ext or "").strip().lower()
    if cand and not cand.startswith("."):
        cand = f".{cand}"
    if cand in _AUDIO_EXTS:
        return cand
    return _detect_audio_ext(audio_bytes)


class EventTtsCache:
    """内容寻址事件 TTS 持久化缓存：原子落盘、音频头校验、条数/总字节双上限 LRU 淘汰与每日云端配额。"""

    def __init__(
        self,
        cache_dir: Path | str,
        max_entries: int = 250,
        max_bytes: int = 80 * 1024 * 1024,
        *,
        date_provider=None,
    ):
        self.cache_dir = Path(cache_dir)
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1, int(max_bytes))
        self._date_provider = date_provider
        self._lock = threading.RLock()
        self._lru_seq = 0
        self._lru_rank: dict[str, int] = {}
        self._quota_loaded = False
        self._quota_day = ""
        self._quota_count = 0

    @staticmethod
    def make_key(
        tts_mode: str,
        endpoint_key: str,
        voice_key: str,
        emotion: str,
        speed: float,
        text: str,
    ) -> str:
        return build_event_tts_cache_key(tts_mode, endpoint_key, voice_key, emotion, speed, text)

    def _today_iso(self, explicit: str | None = None) -> str:
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        if callable(self._date_provider):
            try:
                val = self._date_provider()
                if isinstance(val, datetime):
                    return val.date().isoformat()
                if isinstance(val, str) and val.strip():
                    return val.strip()
            except Exception as exc:
                log_exception_throttled(
                    "event_tts_cache",
                    "date_provider",
                    exc,
                    context="事件 TTS 缓存日期提供器回调失败，回退系统日期",
                    interval=60.0,
                )
        return datetime.now().date().isoformat()

    def _bump_lru_locked(self, path: Path) -> None:
        self._lru_seq += 1
        self._lru_rank[path.name] = self._lru_seq
        try:
            os.utime(path, None)
        except OSError:
            pass

    def get(self, key: str) -> Path | None:
        """查询已缓存音频；校验音频头有效并刷新 mtime/LRU 元数据，损坏条目自动清理。"""
        clean_key = str(key or "").strip().lower()
        if not _SAFE_KEY_RE.match(clean_key):
            return None
        with self._lock:
            for ext in _AUDIO_EXTS:
                cand = self.cache_dir / f"{clean_key}{ext}"
                if not cand.exists():
                    continue
                if _is_valid_audio_file(cand):
                    self._bump_lru_locked(cand)
                    return cand
                try:
                    cand.unlink(missing_ok=True)
                except OSError:
                    pass
                self._lru_rank.pop(cand.name, None)
            return None

    def put(self, key: str, audio_bytes: bytes, ext: str = "") -> Path | None:
        """校验音频头后原子落盘（.tmp -> os.replace），并执行条数/总字节双上限 LRU 淘汰。"""
        clean_key = str(key or "").strip().lower()
        if not _SAFE_KEY_RE.match(clean_key) or not is_valid_audio_bytes(audio_bytes):
            return None
        data = bytes(audio_bytes)
        suffix = _normalize_ext(ext, data)
        with self._lock:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                return None
            target = self.cache_dir / f"{clean_key}{suffix}"
            tmp_path = self.cache_dir / f".{clean_key}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                tmp_path.write_bytes(data)
                os.replace(tmp_path, target)
            except OSError:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return None

            # 清理同键但不同后缀的历史残留，避免双份占位
            for other_ext in _AUDIO_EXTS:
                if other_ext == suffix:
                    continue
                stale = self.cache_dir / f"{clean_key}{other_ext}"
                if stale.exists():
                    try:
                        stale.unlink(missing_ok=True)
                    except OSError:
                        pass
                    self._lru_rank.pop(stale.name, None)

            self._bump_lru_locked(target)
            self._prune_locked(protected_name=target.name)
            return target

    def prune(self) -> int:
        """按条数与总字节双上限淘汰最旧音频条目，返回实际删除条数。"""
        with self._lock:
            return self._prune_locked(protected_name=None)

    def _prune_locked(self, *, protected_name: str | None) -> int:
        try:
            entries = list(self.cache_dir.iterdir())
        except OSError:
            return 0
        items: list[tuple[int, int, str, int, Path]] = []
        total_bytes = 0
        for p in entries:
            if p.name.startswith(".") or p.suffix.lower() not in _AUDIO_EXTS:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            total_bytes += st.st_size
            rank = self._lru_rank.get(p.name, 0)
            items.append((rank, st.st_mtime_ns, p.name, st.st_size, p))

        count = len(items)
        if count <= self.max_entries and total_bytes <= self.max_bytes:
            return 0

        # 优先淘汰未命中/最旧项（无内存 LRU 序号者按 mtime_ns 升序排在最前）
        items.sort(key=lambda row: (0 if row[0] == 0 else 1, row[1] if row[0] == 0 else row[0], row[1], row[2]))
        removed = 0
        for _rank, _mtime, name, size, path in items:
            if count <= self.max_entries and total_bytes <= self.max_bytes:
                break
            if protected_name and name == protected_name:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
            self._lru_rank.pop(name, None)
            count -= 1
            total_bytes -= size
            removed += 1
        return removed

    # ---- 云端 API 每日动态事件合成软上限计数器 ----

    def _quota_file(self) -> Path:
        return self.cache_dir / _QUOTA_FILENAME

    def _ensure_quota_loaded_locked(self, day_iso: str) -> None:
        if not self._quota_loaded:
            self._quota_loaded = True
            qpath = self._quota_file()
            if qpath.is_file():
                try:
                    raw = json.loads(qpath.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        disk_day = str(raw.get("day") or "").strip()
                        disk_cnt = int(raw.get("count", 0) or 0)
                        if disk_day and disk_cnt >= 0:
                            self._quota_day = disk_day
                            self._quota_count = disk_cnt
                except (OSError, ValueError, TypeError):
                    pass
        if self._quota_day != day_iso:
            self._quota_day = day_iso
            self._quota_count = 0

    def _save_quota_locked(self) -> None:
        qpath = self._quota_file()
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_dir / f".quota.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
            payload = json.dumps({"day": self._quota_day, "count": self._quota_count}, ensure_ascii=False)
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, qpath)
        except OSError:
            pass

    def api_daily_count(self, *, day_iso: str | None = None) -> int:
        day = self._today_iso(day_iso)
        with self._lock:
            self._ensure_quota_loaded_locked(day)
            return self._quota_count

    def can_spend_api_quota(self, daily_limit: int, *, day_iso: str | None = None) -> bool:
        """检查当日是否仍有云端动态事件合成配额；``daily_limit <= 0`` 表示仅使用缓存。"""
        try:
            limit = int(daily_limit)
        except (TypeError, ValueError):
            limit = 30
        if limit <= 0:
            return False
        day = self._today_iso(day_iso)
        with self._lock:
            self._ensure_quota_loaded_locked(day)
            return self._quota_count < limit

    def consume_api_quota(self, daily_limit: int, *, day_iso: str | None = None) -> bool:
        """原子检查并扣减 1 次当日云端动态事件合成配额，超限或 limit<=0 返回 False。"""
        try:
            limit = int(daily_limit)
        except (TypeError, ValueError):
            limit = 30
        if limit <= 0:
            return False
        day = self._today_iso(day_iso)
        with self._lock:
            self._ensure_quota_loaded_locked(day)
            if self._quota_count >= limit:
                return False
            self._quota_count += 1
            self._save_quota_locked()
            return True


def should_use_dynamic_event_tts(settings: dict, *, text: str | None, allow_tts: bool) -> tuple[bool, str, str]:
    """判定事件是否启用动态 TTS，返回 ``(want_dynamic, tts_mode, clean_text)``。"""
    clean_text = prepare_tts_text(text) if (allow_tts and isinstance(text, str) and text.strip()) else ""
    tts_mode = str(settings.get("tts_mode", "off") or "off").strip().lower()
    if not clean_text:
        return False, tts_mode, ""
    if tts_mode == "local" and bool(settings.get("tts_event_dynamic_local", True)):
        return True, tts_mode, clean_text
    if tts_mode == "api" and bool(settings.get("tts_event_dynamic_api", False)):
        return True, tts_mode, clean_text
    return False, tts_mode, clean_text


def compute_scaled_event_volume(settings: dict, category: str, scale_map: dict[str, float]) -> int | None:
    """按事件分类音量倍率计算目标音量；未配置倍率返回 None 沿用全局音量。"""
    scale = scale_map.get(category)
    if scale is None:
        return None
    try:
        base_vol = int(settings.get("volume", 65))
    except (TypeError, ValueError):
        base_vol = 65
    return max(1, min(100, round(base_vol * scale))) if base_vol > 0 else None


def _coerce_sla_ms(raw, default: float) -> float:
    if isinstance(raw, bool):
        return float(default)
    try:
        val = float(raw)
        if not math.isfinite(val):
            return float(default)
    except (TypeError, ValueError):
        return float(default)
    return max(50.0, min(15000.0, val))


def resolve_event_sla_ms(
    manager,
    settings: dict,
    *,
    tts_mode: str,
    category: str,
    has_fallback: bool,
) -> float:
    """解析动态事件等待宽限 SLA（毫秒）：优先尊重显式参数/覆写，否则按后端与离线兜底自适应。"""
    override = getattr(manager, "_event_sla_override", None)
    cur_sla = getattr(manager, "_event_sla_ms", None)
    sentinel = getattr(manager, "_event_sla_sentinel", None)
    if override is not None:
        return max(10.0, float(cur_sla if cur_sla is not None else override))
    if cur_sla is not None and sentinel is not None and abs(float(cur_sla) - float(sentinel)) > 1e-6:
        return max(10.0, float(cur_sla))
    mode = str(tts_mode or "").strip().lower()
    if mode == "api":
        base = _coerce_sla_ms(settings.get("tts_event_api_sla_ms", DEFAULT_API_EVENT_SLA_MS), DEFAULT_API_EVENT_SLA_MS)
    else:
        base = _coerce_sla_ms(settings.get("tts_event_local_sla_ms", DEFAULT_LOCAL_EVENT_SLA_MS), DEFAULT_LOCAL_EVENT_SLA_MS)
    if (not has_fallback) or (category in _RELAXED_SLA_CATEGORIES):
        return max(base, DEFAULT_NO_FALLBACK_EVENT_SLA_MS)
    return base


def _run_tier1_background_record(manager, *, clean_text: str, cache_key: str, cfg: dict) -> None:
    """Tier 1 瞬时交互后台 P2 静默补录：写入 EventTtsCache 供下次 0ms 命中，绝不二次插播。"""
    try:
        with manager._lock:
            if manager._closed:
                return
        if manager.event_tts_cache.get(cache_key) is not None:
            return
        res = manager._synthesize_tts_audio(clean_text, cfg, stop_check=lambda: manager._closed)
        if res is not None:
            manager.event_tts_cache.put(cache_key, res[0], res[1])
    except Exception:
        return


def run_event_tts_worker(manager, *, ev_seq: int, clean_text: str, cache_key: str, cfg: dict) -> None:
    """后台执行动态事件 TTS 合成：超时回退后仍静默写盘预热缓存，同时严防迟到音频串播。"""
    try:
        with manager._lock:
            if manager._closed or manager._event_tts_seq != ev_seq:
                return
        res = manager._synthesize_tts_audio(clean_text, cfg, stop_check=lambda: manager._closed)
        if res is None:
            manager._emit_event_signal(ev_seq, None)
            return
        saved = manager.event_tts_cache.put(cache_key, res[0], res[1])
        manager._emit_event_signal(ev_seq, str(saved) if saved is not None else None)
    except Exception:
        manager._emit_event_signal(ev_seq, None)


def dispatch_dynamic_event_tts(
    manager,
    *,
    settings: dict,
    category: str,
    clean_text: str,
    tts_mode: str,
    emotion: str | None,
    ts: float,
    play_kw: dict,
    gate_kw: dict,
    offline_enabled: bool = True,
) -> bool | None:
    """执行动态事件双层 TTS 分支：返回 True/False 表示已处理，返回 None 表示配额受限需交回调用方回退。"""
    from miku_services.voice_tts_scheduler import P1_EVENT, P2_WARMUP
    from miku_services.voice_text_and_pack import DEFAULT_LOCAL_TTS_URL, build_event_tts_plan, is_tier1_instant_event

    if manager._is_chat_speech_active():
        return False
    avail = (
        manager._get_local_available_moods(str(settings.get("tts_local_url") or DEFAULT_LOCAL_TTS_URL))
        if tts_mode == "local"
        else ()
    )
    plan = build_event_tts_plan(
        settings,
        category=category,
        clean_text=clean_text,
        tts_mode=tts_mode,
        eff_hour=manager._current_hour(),
        emotion=emotion,
        available_moods=avail,
    )
    cache_key = manager.event_tts_cache.make_key(
        plan["tts_mode"], plan["endpoint_key"], plan["voice_key"], plan["emotion"], plan["speed"], clean_text,
    )
    if not cache_key:
        return None
    cached_path = manager.event_tts_cache.get(cache_key)
    if cached_path is not None:
        manager._cancel_pending_event()
        manager._next_gen()
        ok = manager._dispatch_play(str(cached_path), **play_kw)
        if ok:
            with manager._lock:
                manager._last_speech_kind = "event"
            manager._last_global_play_at = ts
            manager._last_category_play_at[category] = ts
        return ok

    # Tier 1 瞬时交互类（摸头 / 投喂）：本机模式若离线包可用，0ms 立刻播离线包 + 低优 P2 后台静默补录
    if tts_mode == "local" and offline_enabled and is_tier1_instant_event(category):
        fb_entry = manager._resolve_event_clip(category)
        if fb_entry is not None:
            manager._cancel_pending_event()
            manager._next_gen()
            ok = manager._dispatch_play(str(fb_entry["abs_path"]), **play_kw)
            if ok:
                with manager._lock:
                    manager._last_speech_kind = "event"
                manager._last_global_play_at = ts
                manager._last_category_play_at[category] = ts
                sched = getattr(manager, "_local_scheduler", None)
                if sched is not None:
                    sched.submit(
                        lambda: _run_tier1_background_record(
                            manager, clean_text=clean_text, cache_key=cache_key, cfg=plan["cfg"],
                        ),
                        priority=P2_WARMUP,
                        is_stale=lambda: manager._closed or (manager.event_tts_cache.get(cache_key) is not None),
                        label=f"tier1:{category}",
                    )
                else:
                    threading.Thread(
                        target=_run_tier1_background_record,
                        kwargs={"manager": manager, "clean_text": clean_text, "cache_key": cache_key, "cfg": plan["cfg"]},
                        name=f"MikuTier1Warm-{category}",
                        daemon=True,
                    ).start()
            return ok

    if tts_mode == "api" and not manager.event_tts_cache.consume_api_quota(settings.get("tts_event_api_daily_limit", 30)):
        return None

    ev_seq = manager._cancel_pending_event()
    fb_entry = manager._resolve_event_clip(category) if offline_enabled else None
    fb_path = str(fb_entry["abs_path"]) if fb_entry is not None else ""
    sla_ms = resolve_event_sla_ms(
        manager,
        settings,
        tts_mode=tts_mode,
        category=category,
        has_fallback=bool(fb_path),
    )
    with manager._lock:
        manager._pending_event = {
            "seq": ev_seq,
            "fallback_path": fb_path,
            "play_kwargs": play_kw,
            "gate_kwargs": gate_kw,
            "resolved": False,
        }
    manager._last_global_play_at = ts
    manager._last_category_play_at[category] = ts
    manager._event_sla_timer.start(int(round(sla_ms)))
    if tts_mode == "local":
        sched = getattr(manager, "_local_scheduler", None)
        if sched is not None:
            def _is_ev_stale() -> bool:
                with manager._lock:
                    return manager._closed or manager._event_tts_seq != ev_seq

            sched.submit(
                lambda: run_event_tts_worker(
                    manager, ev_seq=ev_seq, clean_text=clean_text, cache_key=cache_key, cfg=plan["cfg"],
                ),
                priority=P1_EVENT,
                is_stale=_is_ev_stale,
                label=f"event:{category}:{ev_seq}",
            )
            return True
    threading.Thread(
        target=run_event_tts_worker,
        kwargs={"manager": manager, "ev_seq": ev_seq, "clean_text": clean_text, "cache_key": cache_key, "cfg": plan["cfg"]},
        name=f"MikuEventTTS-{ev_seq}",
        daemon=True,
    ).start()
    return True

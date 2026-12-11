"""居家睡衣动作帧包异步加载器、动作表/标签/帧索引、手绘序列编舞与进退场交叉淡化算法。"""
from __future__ import annotations

from collections import OrderedDict
import json
import math
from pathlib import Path
import random
import threading
from typing import TYPE_CHECKING, Any
from zipfile import BadZipFile, ZipFile, is_zipfile

from PySide6.QtCore import QBuffer, QByteArray, QPointF, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter

from render_effects import apply_directional_rim_light, capture_contact_shadows, draw_contact_shadow
from skin_manifest import build_skins_dict, get_skin_spec

if TYPE_CHECKING:
    from collections.abc import Callable
    from PySide6.QtCore import QRectF
    from miku_render.pajama_rig import PajamaPuppetRig


_PAJAMA_SPEC = get_skin_spec("pajama")
_PAJAMA_ASSET_SUBPATH = Path(_PAJAMA_SPEC.asset_root or "skins/pajama")

SKINS = build_skins_dict()

# QQ 音乐播放联动仅在「拿麦唱歌」与「打 DJ 搓盘」之间随机切换（同首歌内稳定保持，切歌时触发重抽）。
PAJAMA_MUSIC_ACTIONS = tuple(_PAJAMA_SPEC.music_actions) or ("mv_singing", "mv_dj")

# 纯数据驱动配置：由 assets/skin_manifest.json 统一声明，后续重绘精修立绘或补齐动作零改代码即可生效。
PAJAMA_ACTIONS = {
    key: {
        "label": act.label,
        "folder": act.folder,
        "fps": act.fps,
        "duration": act.duration,
        "weight": act.weight,
    }
    for key, act in _PAJAMA_SPEC.actions.items()
}

PAJAMA_ACTION_LABELS = {key: spec["label"] for key, spec in PAJAMA_ACTIONS.items()}

_BASE_NAMES = tuple(_PAJAMA_SPEC.required_base_frames) or ("idle_open", "idle_blink", "idle_talk", "idle_happy")
_MAX_ACTION_FRAMES = 16
_ENTER_SPAN = 0.24
_EXIT_SPAN = 0.26
_CLIP_CROSSFADE_SPAN = 0.18
_CLIP_PREWARM_WINDOW = 0.055
_CLIP_EXIT_PHASE_SPEED = 0.35
_LARGE_LAYOUT_DIFF_ACTIONS = frozenset(("mv_gaming", "mv_dj", "mv_pet_cat", "mv_eating"))
_SING_SWITCH_CROSSFADE_SPAN = 0.22
_SING_CHORUS_SUSTAIN_SEC = 1.60
_SING_BALLAD_SUSTAIN_SEC = 1.20
_SING_TIER_SPEED = {
    "ballad": 0.80,
    "groovy": 1.00,
    "chorus": 1.18,
}
_PIVOT_Y = 492.0
_SOFT_STRIPS = 28

_CLIP_ZIP_LRU_MAX = 2
_CLIP_FRAME_LRU_MAX = 6
_CLIP_PREFETCH_AHEAD = 4
_CLIP_COMPACT_FRAME_LRU_MAX = 4
_CLIP_COMPACT_PREFETCH_AHEAD = 2
_CLIP_MIN_PX = 256
_CLIP_MAX_PX = 1024
_CLIP_AUTO_MAX_PX = 512
_CLIP_BUCKET_STEP = 64

# 睡衣 9 套 24fps clip.zip 多维归一校准表 (dx, dy, scale)，由 skin_manifest.json 统一派生
_CLIP_CALIBRATION: dict[str, tuple[float, float, float]] = {
    key: act.calibration
    for key, act in _PAJAMA_SPEC.actions.items()
}

# 帧率无关指数衰减时间常数 tau（当 dt = 1/60 时，1 - exp(-dt/tau) 精确还原原逐帧系数 0.16 / 0.20 / 0.14）
_EMA_TAU_GAZE = -(1.0 / 60.0) / math.log(1.0 - 0.16)
_EMA_TAU_TOUCH = -(1.0 / 60.0) / math.log(1.0 - 0.20)
_EMA_TAU_SOUND = -(1.0 / 60.0) / math.log(1.0 - 0.14)

# 高密度完整手绘逐帧动作（>=6 帧，仅 Core 精简版无 clip.zip 时回退）：非均匀关键帧停留节奏（起势/顶峰略展、过渡略收紧）
_HANDDRAWN_SCHEDULES = {
    "mv_singing": (0.24, 0.15, 0.18, 0.26, 0.17, 0.21, 0.26, 0.14, 0.15),
    "mv_eating": (0.28, 0.18, 0.18, 0.30, 0.23, 0.33, 0.30, 0.40, 0.22),
    "mv_pet_cat": (0.30, 0.23, 0.24, 0.25, 0.36, 0.20, 0.20, 0.22, 0.25, 0.19),
    "mv_tambourine": (0.20, 0.14, 0.24, 0.14, 0.16, 0.21, 0.24, 0.15, 0.16),
    "mv_maracas": (0.20, 0.16, 0.16, 0.22, 0.14, 0.22, 0.24, 0.15, 0.15),
    "mv_baseball": (0.24, 0.18, 0.28, 0.12, 0.15, 0.20, 0.40, 0.18, 0.19),
}
_HANDDRAWN_BREATH_AMP_Y = 0.008
_HANDDRAWN_BREATH_AMP_X = 0.003


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _ema_alpha(dt: float, tau: float) -> float:
    """帧率无关指数平滑系数：在 30/60/120fps 下保持一致的物理收敛时间常数。"""
    if dt <= 0.0:
        return 0.0
    return 1.0 - math.exp(-dt / max(1e-6, tau))


def _bucket_target_px(target_px: float | int) -> int:
    """将目标物理像素按 64px 档位向上分桶并钳位在 [256, 1024]，避免窗口微调造成缓存抖动。"""
    clamped = min(_CLIP_MAX_PX, max(_CLIP_MIN_PX, int(round(float(target_px)))))
    bucket = ((clamped + _CLIP_BUCKET_STEP - 1) // _CLIP_BUCKET_STEP) * _CLIP_BUCKET_STEP
    return min(_CLIP_MAX_PX, max(_CLIP_MIN_PX, bucket))


def _clip_target_px(size: float, dpr: float, *, max_px: int | None = _CLIP_AUTO_MAX_PX) -> int:
    raw = float(size) * max(1.0, float(dpr))
    if max_px is not None:
        raw = min(raw, float(max(_CLIP_MIN_PX, int(max_px))))
    return _bucket_target_px(raw)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _ease_out_back(t: float, overshoot: float = 1.35) -> float:
    x = _clamp(t, 0.0, 1.0) - 1.0
    return 1.0 + (overshoot + 1.0) * x * x * x + overshoot * x * x


def _load_frame(path: Path):
    for ext in (".webp", ".png"):
        candidate = path.with_suffix(ext)
        if candidate.is_file():
            img = QImage(str(candidate))
            if not img.isNull():
                return img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return None


def is_pajama_skin_available(assets_root: Path) -> bool:
    base_dir = Path(assets_root) / _PAJAMA_ASSET_SUBPATH / "base"
    return all(_load_frame(base_dir / name) is not None for name in _BASE_NAMES)


def choose_pajama_action(available_keys, *, hour=12, recent=(), rng=None):
    """按时段轻量加权并避免连续重复（饭点提升干饭概率，晚间偏爱打游戏/打 DJ）。"""
    keys = [k for k in available_keys if k in PAJAMA_ACTIONS]
    if not keys:
        return None
    pool = [k for k in keys if k not in recent] or keys
    weights = []
    for k in pool:
        w = float(PAJAMA_ACTIONS[k]["weight"])
        if k == "mv_eating" and (11 <= hour <= 13 or 17 <= hour <= 19):
            w *= 2.4
        elif k in ("mv_gaming", "mv_dj", "mv_pet_cat") and (hour >= 20 or hour < 2):
            w *= 1.5
        elif k in ("mv_baseball", "mv_boxing", "mv_tambourine", "mv_maracas") and (9 <= hour <= 17):
            w *= 1.25
        weights.append(w)
    picker = rng or random
    return picker.choices(pool, weights=weights, k=1)[0]


class PajamaClipsMixin:
    """承接 24fps clip*.zip 异步流式加载、坏帧负缓存、手绘序列编舞与进退场交叉淡化。"""

    if TYPE_CHECKING:
        skin_dir: Path
        rig: PajamaPuppetRig | None
        _rim_buffers: dict[Any, Any]
        last_image: QImage

        def _begin_canvas(self, size: float, dpr: float) -> QImage: ...
        def _draw_canvas(self, size: Any, dpr: Any, source: Any, **kwargs: Any) -> QImage: ...
        def _render_rig_with_lighting(
            self,
            size: Any,
            dpr: Any,
            render_fn: Callable[[], QImage],
            lighting_profile: Any,
            *,
            offset_x: float = 0.0,
            pose: Any = None,
        ) -> QImage: ...
        @staticmethod
        def _face_guard_rect(size: float, offset_x: float = 0.0, pose: Any = None) -> QRectF: ...
        def _choose_base_frame(self, pose: Any, speaking: Any, state: Any) -> QImage: ...
        def _idle_params(
            self,
            pose: Any,
            *,
            phase: float,
            velocity: float,
            tx: float,
            dt: float | None = None,
        ) -> dict[str, Any]: ...

    def _init_clip_loader_state(self) -> None:
        self._action_cache = {}
        self._clip_lock = threading.RLock()
        self._clip_cache = OrderedDict()
        self._clip_zip_locks = {}
        self._clip_missing = set()
        self._clip_bad_frames: set[tuple[str, int]] = set()
        self._clip_frames = OrderedDict()
        self._clip_frame_lru_limit = _CLIP_FRAME_LRU_MAX
        self._last_clip_key = None
        self._last_clip_frame = QImage()
        self._last_canvas_key = None
        self._last_canvas_image = QImage()
        self._inflight = {}
        self._prefetch_cond = threading.Condition(self._clip_lock)
        self._prefetch_queue = []
        self._prefetch_gen = 0
        self._prefetch_stop: threading.Event | None = None
        self._prefetch_thread = None

    @staticmethod
    def _safe_close_zip(zf, zlock) -> None:
        if zf is None:
            return
        if zlock is not None:
            with zlock:
                try:
                    zf.close()
                except OSError:
                    pass
        else:
            try:
                zf.close()
            except OSError:
                pass

    @staticmethod
    def _decode_clip_image(data: bytes, bucket_px: int | None) -> QImage:
        # 使用 QImageReader 替代 QImage.fromData：PySide6 下 QImageReader.read() 释放 Python GIL；
        # 配合 setScaledSize() 在 libwebp 解码期原生降采样，避免先解 1024px 整图再二次 CPU 缩放。
        # 严禁在后台线程触碰 QPixmap，仅产 QImage。
        ba = QByteArray(data)
        buf = QBuffer()
        buf.setData(ba)
        if not buf.open(QBuffer.OpenModeFlag.ReadOnly):
            return QImage()
        try:
            reader = QImageReader(buf, b"webp")
            if bucket_px is not None:
                src_size = reader.size()
                if src_size.isValid() and (src_size.width() > bucket_px or src_size.height() > bucket_px):
                    scaled_size = src_size.scaled(bucket_px, bucket_px, Qt.AspectRatioMode.KeepAspectRatio)
                    if scaled_size.isValid():
                        reader.setScaledSize(scaled_size)
            img = reader.read()
        finally:
            buf.close()
        if img.isNull():
            return QImage()
        if bucket_px is not None and (img.width() > bucket_px or img.height() > bucket_px):
            img = img.scaled(bucket_px, bucket_px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if img.format() != QImage.Format.Format_ARGB32_Premultiplied:
            img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        return img

    def _open_clip(self, action_key: str):
        if action_key not in PAJAMA_ACTIONS:
            return None
        evicted = []
        with self._clip_lock:
            if action_key in self._clip_missing:
                return None
            cached = self._clip_cache.get(action_key)
            if cached is not None:
                self._clip_cache.move_to_end(action_key)
                return cached
        folder = self.skin_dir / "actions" / PAJAMA_ACTIONS[action_key]["folder"]
        zip_path = folder / "clip_v2.zip"
        if not zip_path.exists():
            zip_path = folder / "clip.zip"
        if not zip_path.exists():
            with self._clip_lock:
                self._clip_missing.add(action_key)
            return None
        try:
            # 直接打开磁盘无压缩 ZIP_STORED 包按偏移随机读，消除整包同步读入与高 RAM 占用
            zf = ZipFile(zip_path, "r")
            meta = json.loads(zf.read("meta.json").decode("utf-8"))
            count = int(meta.get("frames", 0))
            fps = float(meta.get("fps", 24.0))
            if count < 12 or fps <= 0:
                zf.close()
                with self._clip_lock:
                    self._clip_missing.add(action_key)
                return None
            entry = (zf, count, fps)
            zlock = threading.Lock()
            with self._clip_lock:
                existing = self._clip_cache.get(action_key)
                if existing is not None:
                    self._clip_cache.move_to_end(action_key)
                    evicted.append((zf, None))
                    entry = existing
                else:
                    self._clip_cache[action_key] = entry
                    self._clip_zip_locks[action_key] = zlock
                    while len(self._clip_cache) > _CLIP_ZIP_LRU_MAX:
                        ev_key, ev_entry = self._clip_cache.popitem(last=False)
                        ev_lock = self._clip_zip_locks.pop(ev_key, None)
                        evicted.append((ev_entry[0], ev_lock))
        except (OSError, KeyError, ValueError, BadZipFile):
            with self._clip_lock:
                self._clip_missing.add(action_key)
            return None
        for ev_zf, ev_lock in evicted:
            self._safe_close_zip(ev_zf, ev_lock)
        return entry

    def _read_zip_member(self, action_key: str, member: str, *, allow_reopen: bool) -> bytes | None:
        """线程安全地从已打开磁盘 ZipFile 随机读取单帧 WebP 字节（锁仅保护读取，不阻塞解码）。"""
        for _ in range(2 if allow_reopen else 1):
            with self._clip_lock:
                entry = self._clip_cache.get(action_key)
                zlock = self._clip_zip_locks.get(action_key)
            if entry is None or zlock is None:
                if not allow_reopen:
                    return None
                entry = self._open_clip(action_key)
                if entry is None:
                    return None
                with self._clip_lock:
                    entry = self._clip_cache.get(action_key)
                    zlock = self._clip_zip_locks.get(action_key)
                if entry is None or zlock is None:
                    return None
            zf = entry[0]
            with zlock:
                if zf.fp is None:
                    if not allow_reopen:
                        return None
                    continue
                try:
                    return zf.read(member)
                except (OSError, KeyError, ValueError, BadZipFile):
                    return None
        return None

    def _ensure_prefetch_thread_locked(self) -> None:
        if (
            self._prefetch_thread is not None
            and self._prefetch_thread.is_alive()
            and self._prefetch_stop is not None
            and not self._prefetch_stop.is_set()
        ):
            return
        stop_event = threading.Event()
        self._prefetch_stop = stop_event
        t = threading.Thread(
            target=self._prefetch_worker,
            args=(stop_event,),
            name="PajamaClipPrefetch",
            daemon=True,
        )
        self._prefetch_thread = t
        t.start()

    def _schedule_prefetch_locked(
        self,
        action_key: str,
        idx: int,
        count: int,
        loop: bool,
        bucket_px: int | None,
        *,
        include_current: bool = False,
        prefetch_ahead: int | None = None,
    ) -> None:
        if count <= 0:
            return
        ahead = _CLIP_PREFETCH_AHEAD if prefetch_ahead is None else max(0, int(prefetch_ahead))
        gen = self._prefetch_gen
        tasks = []
        seen = set() if include_current else {idx}
        start_step = 0 if include_current else 1
        for step in range(start_step, ahead + 1):
            if loop:
                nxt = (idx + step) % count
            else:
                nxt = min(count - 1, idx + step)
            if nxt in seen:
                continue
            seen.add(nxt)
            if (action_key, nxt) in self._clip_bad_frames:
                continue
            fkey = (action_key, nxt, bucket_px)
            if fkey not in self._clip_frames and fkey not in self._inflight:
                tasks.append((gen, action_key, nxt, bucket_px))
        if not tasks:
            return
        self._prefetch_queue = tasks
        self._ensure_prefetch_thread_locked()
        self._prefetch_cond.notify()

    def _is_clip_frame_cached(
        self,
        action_key: str,
        elapsed: float,
        *,
        speed: float = 1.0,
        loop: bool = True,
        target_px: int | None = None,
    ) -> bool:
        """O(1) 探测指定动作相位帧是否已在内存 LRU 中就绪，用于冷启异步预热窗口决策。"""
        with self._clip_lock:
            entry = self._clip_cache.get(action_key)
            if entry is None:
                return False
            _, count, fps = entry
            if count <= 0 or fps <= 0.0:
                return False
            raw_idx = int(max(0.0, elapsed) * fps * max(0.25, speed))
            idx = (raw_idx % count) if loop else min(raw_idx, count - 1)
            bucket_px = None if target_px is None else _bucket_target_px(target_px)
            key = (action_key, idx, bucket_px)
            if key == self._last_clip_key and not self._last_clip_frame.isNull():
                return True
            cached = self._clip_frames.get(key)
            return cached is not None and not cached.isNull()

    def prefetch_clip(
        self,
        action_key: str,
        elapsed: float = 0.0,
        *,
        speed: float = 1.0,
        loop: bool = True,
        target_px: int | None = None,
        prefetch_ahead: int | None = None,
        lru_max: int | None = None,
    ) -> bool:
        """非阻塞触发后台预读当前帧及未来数帧（用于动作进场蓄力窗口零等待预热）。"""
        entry = self._open_clip(action_key)
        if entry is None:
            return False
        _, count, fps = entry
        raw_idx = int(max(0.0, elapsed) * fps * max(0.25, speed))
        idx = (raw_idx % count) if loop else min(raw_idx, count - 1)
        bucket_px = None if target_px is None else _bucket_target_px(target_px)
        with self._clip_lock:
            if lru_max is not None:
                self._clip_frame_lru_limit = max(1, int(lru_max))
            self._schedule_prefetch_locked(
                action_key, idx, count, loop, bucket_px,
                include_current=True, prefetch_ahead=prefetch_ahead,
            )
        return True

    def _put_clip_frame_locked(self, key: tuple, img: QImage, expected_gen: int) -> None:
        if img.isNull() or expected_gen != self._prefetch_gen:
            return
        self._clip_frames[key] = img
        self._clip_frames.move_to_end(key)
        limit = max(1, int(self._clip_frame_lru_limit))
        while len(self._clip_frames) > limit:
            self._clip_frames.popitem(last=False)

    def _prefetch_worker(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            with self._prefetch_cond:
                while not stop_event.is_set() and not self._prefetch_queue:
                    self._prefetch_cond.wait(timeout=0.5)
                if stop_event.is_set():
                    return
                task_gen, action_key, f_idx, bucket_px = self._prefetch_queue.pop(0)
                if task_gen != self._prefetch_gen:
                    continue
                if action_key not in self._clip_cache:
                    continue
                bad_key = (action_key, f_idx)
                fkey = (action_key, f_idx, bucket_px)
                if bad_key in self._clip_bad_frames or fkey in self._clip_frames or fkey in self._inflight:
                    continue
                ev = threading.Event()
                self._inflight[fkey] = ev

            img = QImage()
            decode_failed = False
            try:
                if not stop_event.is_set():
                    data = self._read_zip_member(action_key, f"{f_idx:04d}.webp", allow_reopen=False)
                    if data is not None:
                        img = self._decode_clip_image(data, bucket_px)
                        if img.isNull():
                            decode_failed = True
                    else:
                        with self._clip_lock:
                            if task_gen == self._prefetch_gen and action_key in self._clip_cache:
                                decode_failed = True
            except Exception:
                img = QImage()
                decode_failed = True
            finally:
                with self._clip_lock:
                    if not stop_event.is_set():
                        if not img.isNull():
                            self._put_clip_frame_locked(fkey, img, task_gen)
                        elif decode_failed and task_gen == self._prefetch_gen:
                            self._clip_bad_frames.add(bad_key)
                    if self._inflight.get(fkey) is ev:
                        self._inflight.pop(fkey, None)
                    ev.set()

    def has_video_clip(self, action_key: str) -> bool:
        """判断某动作是否已配备有效的原生 24fps 透明流式动画包 (clip_v2.zip / clip.zip)。"""
        if action_key not in PAJAMA_ACTIONS:
            return False
        with self._clip_lock:
            if action_key in self._clip_missing:
                return False
            if action_key in self._clip_cache:
                return True
        folder = self.skin_dir / "actions" / PAJAMA_ACTIONS[action_key]["folder"]
        for fname in ("clip_v2.zip", "clip.zip"):
            zp = folder / fname
            try:
                if zp.is_file() and zp.stat().st_size > 0 and is_zipfile(zp):
                    return True
            except OSError:
                continue
        return False

    def video_clip_info(self, action_key: str):
        entry = self._open_clip(action_key)
        if entry is None:
            return None
        _, count, fps = entry
        return {"frames": count, "fps": fps, "duration": count / fps}

    def video_clip_frame(
        self,
        action_key: str,
        elapsed: float,
        *,
        speed: float = 1.0,
        loop: bool = True,
        target_px: int | None = None,
        prefetch_ahead: int | None = None,
        lru_max: int | None = None,
    ) -> QImage:
        """按需从磁盘 clip.zip 流式解码、目标物理尺寸分桶降采样并后台预读（24fps 零畸变、低内存）。"""
        entry = self._open_clip(action_key)
        if entry is None:
            return QImage()
        _, count, fps = entry
        raw_idx = int(max(0.0, elapsed) * fps * max(0.25, speed))
        idx = (raw_idx % count) if loop else min(raw_idx, count - 1)
        bucket_px = None if target_px is None else _bucket_target_px(target_px)
        key = (action_key, idx, bucket_px)

        if key == self._last_clip_key and not self._last_clip_frame.isNull():
            return self._last_clip_frame

        wait_ev = None
        own_ev = None
        cur_gen = 0
        bad_key = (action_key, idx)
        with self._clip_lock:
            self._clip_frame_lru_limit = _CLIP_FRAME_LRU_MAX if lru_max is None else max(1, int(lru_max))
            while len(self._clip_frames) > self._clip_frame_lru_limit:
                self._clip_frames.popitem(last=False)
            cached = self._clip_frames.get(key)
            if cached is not None:
                self._clip_frames.move_to_end(key)
                self._last_clip_key = key
                self._last_clip_frame = cached
                self._schedule_prefetch_locked(
                    action_key, idx, count, loop, bucket_px, prefetch_ahead=prefetch_ahead,
                )
                return cached
            if bad_key in self._clip_bad_frames:
                self._schedule_prefetch_locked(
                    action_key, idx, count, loop, bucket_px, prefetch_ahead=prefetch_ahead,
                )
                return QImage()
            wait_ev = self._inflight.get(key)
            if wait_ev is None:
                own_ev = threading.Event()
                self._inflight[key] = own_ev
                cur_gen = self._prefetch_gen
                self._schedule_prefetch_locked(
                    action_key, idx, count, loop, bucket_px, prefetch_ahead=prefetch_ahead,
                )

        if wait_ev is not None:
            wait_ev.wait(timeout=0.05)
            with self._clip_lock:
                cached = self._clip_frames.get(key)
                if cached is not None:
                    self._clip_frames.move_to_end(key)
                    self._last_clip_key = key
                    self._last_clip_frame = cached
                    self._schedule_prefetch_locked(
                        action_key, idx, count, loop, bucket_px, prefetch_ahead=prefetch_ahead,
                    )
                    return cached
                if bad_key in self._clip_bad_frames:
                    self._schedule_prefetch_locked(
                        action_key, idx, count, loop, bucket_px, prefetch_ahead=prefetch_ahead,
                    )
                    return QImage()
                own_ev = threading.Event()
                self._inflight[key] = own_ev
                cur_gen = self._prefetch_gen

        img = QImage()
        try:
            data = self._read_zip_member(action_key, f"{idx:04d}.webp", allow_reopen=True)
            if data:
                img = self._decode_clip_image(data, bucket_px)
        finally:
            with self._clip_lock:
                if not img.isNull():
                    self._put_clip_frame_locked(key, img, cur_gen)
                    self._last_clip_key = key
                    self._last_clip_frame = img
                elif cur_gen == self._prefetch_gen and action_key in self._clip_cache:
                    self._clip_bad_frames.add(bad_key)
                if self._inflight.get(key) is own_ev:
                    self._inflight.pop(key, None)
                if own_ev is not None:
                    own_ev.set()
        return img

    def close_clips(self):
        """停止后台预读线程并释放所有流式动画包 ZipFile 句柄、LRU 帧缓存与画布缓存（支持无缝重开）。"""
        with self._prefetch_cond:
            self._prefetch_gen += 1
            self._prefetch_queue.clear()
            old_stop = self._prefetch_stop
            self._prefetch_stop = None
            if old_stop is not None:
                old_stop.set()
            thread = self._prefetch_thread
            self._prefetch_thread = None
            self._prefetch_cond.notify_all()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)

        to_close = []
        with self._clip_lock:
            for action_key, entry in list(self._clip_cache.items()):
                zlock = self._clip_zip_locks.pop(action_key, None)
                if entry is not None:
                    to_close.append((entry[0], zlock))
            self._clip_cache.clear()
            self._clip_zip_locks.clear()
            self._clip_missing.clear()
            self._clip_bad_frames.clear()
            self._clip_frames.clear()
            for ev in self._inflight.values():
                ev.set()
            self._inflight.clear()
            self._last_clip_key = None
            self._last_clip_frame = QImage()
            self._last_canvas_key = None
            self._last_canvas_image = QImage()

        for zf, zlock in to_close:
            self._safe_close_zip(zf, zlock)

        self._sing_clip_action = None
        self._sing_clip_phase = 0.0
        self._sing_clip_last_t = -1.0
        self._sing_active_tier = "groovy"
        self._sing_tier_speed = 1.0
        self._sing_visual_action = None
        self._sing_tier_dwell_kind = "groovy"
        self._sing_tier_dwell_sec = 0.0
        self._sing_blend_from = None
        self._sing_blend_from_phase = 0.0
        self._sing_blend_elapsed = 0.0
        self._smooth_sound_last_t = -1.0
        self._rim_buffers.clear()

    def action_frames(self, action_key):
        if action_key not in PAJAMA_ACTIONS:
            return ()
        cached = self._action_cache.get(action_key)
        if cached is not None:
            return cached
        folder = self.skin_dir / "actions" / PAJAMA_ACTIONS[action_key]["folder"]
        frames = []
        for idx in range(_MAX_ACTION_FRAMES):
            img = _load_frame(folder / f"{idx:02d}")
            if img is None:
                if frames:
                    break
                continue
            frames.append(img)
        result = tuple(frames)
        self._action_cache[action_key] = result
        return result

    @staticmethod
    def _silhouette_blend_weights(weight_b: float, *, asymmetric: bool = False) -> tuple[float, float]:
        """计算互斥独有区 (only_a, only_b) 的混合权重；大构图差动作启用非对称 S 曲线减少长时双重曝光重影。"""
        wb = _clamp(float(weight_b), 0.0, 1.0)
        if not asymmetric:
            return 1.0 - wb, wb
        wa_only = 1.0 - _smoothstep(0.0, 0.68, wb)
        wb_only = _smoothstep(0.32, 1.0, wb)
        return wa_only, wb_only

    @staticmethod
    def _clip_render_params(action_key: str, *, tx: float = 0.0) -> dict:
        """按 _CLIP_CALIBRATION 生成居中齐平的 clip.zip 绘制参数与接地投影配置。"""
        dx, dy, sc = _CLIP_CALIBRATION.get(action_key, (0.0, 0.0, 1.0))
        return {
            "tx": tx + dx,
            "ty": dy,
            "sx": sc,
            "sy": sc,
            "angle": 0.0,
            "bend": 0.0,
            "pivot": (256.0, _PIVOT_Y),
            "shadow": True,
            "shadow_cx": 256.0 + tx,
            "shadow_cy": 486.0,
            "shadow_rx": 110.0 if action_key == "mv_gaming" else 104.0,
            "shadow_ry": 16.5,
            "shadow_opacity": 0.90,
            "shadow_elevation": 0.0,
        }

    def _draw_clip_cached(self, size, dpr, clip_frame, clip_p, *, lighting_profile=None):
        """在 60fps 重复展示同一 24fps 帧时直接复用最近画布，实现零重解、零重缩放、零重绘。"""
        clip_key = self._last_clip_key
        light_key = lighting_profile.cache_key() if lighting_profile is not None else None
        if clip_key is not None and clip_frame is self._last_clip_frame:
            canvas_key = (
                clip_key,
                round(float(size), 2),
                round(float(dpr), 4),
                round(float(clip_p.get("tx", 0.0)), 2),
                round(float(clip_p.get("ty", 0.0)), 2),
                round(float(clip_p.get("sx", 1.0)), 4),
                round(float(clip_p.get("sy", 1.0)), 4),
                round(float(clip_p.get("angle", 0.0)), 3),
                round(float(clip_p.get("bend", 0.0)), 3),
                bool(clip_p.get("shadow", True)),
                round(float(clip_p.get("shadow_cx", 256.0)), 2),
                round(float(clip_p.get("shadow_elevation", 0.0)), 3),
                light_key,
            )
            if canvas_key == self._last_canvas_key and not self._last_canvas_image.isNull():
                self.last_image = self._last_canvas_image
                return self._last_canvas_image
            img = self._draw_canvas(size, dpr, clip_frame, **clip_p, lighting_profile=lighting_profile)
            self._last_canvas_key = canvas_key
            self._last_canvas_image = img
            return img
        return self._draw_canvas(size, dpr, clip_frame, **clip_p, lighting_profile=lighting_profile)

    def _compose_gaming(self, frames, elapsed: float):
        """打游戏 8 秒多幕剧情编舞：臀部绝对贴地，专注操作与情绪递进自然不抽风。"""
        cycle = elapsed % 8.0
        n = len(frames)
        breath = math.sin(elapsed * 2.3)
        chest = 0.008 * breath

        if n >= 6:
            if cycle < 2.50:
                step = int(cycle / 0.42) % 2
                frame = frames[0 if step == 0 else 1]
                sway = math.sin(cycle * 2.6)
                bend = 3.8 * sway
                sx, sy = 1.0 - 0.004 * breath, 1.0 + 0.008 * breath
                angle = 0.65 * sway
            elif cycle < 4.40:
                local = cycle - 2.50
                step = int(local / 0.28) % 2
                frame = frames[2 if step == 0 else 3]
                sway = math.sin(local * 4.4)
                bend = 5.2 * sway
                sx, sy = 1.012, 0.986 + 0.005 * math.sin(local * 5.0)
                angle = 0.9 * sway
            elif cycle < 5.65:
                local = cycle - 4.40
                frame = frames[4]
                pop = math.sin(local * math.pi * 3.2)
                bend = 6.2 * pop
                sx = 1.0 - 0.010 * abs(pop)
                sy = 1.0 + 0.016 * abs(pop)
                angle = 1.3 * pop
            else:
                local = cycle - 5.65
                frame = frames[5]
                sway = math.sin(local * 2.8)
                bend = 4.6 * sway
                sx = 1.0 - 0.005 * breath
                sy = 1.008 + 0.009 * math.sin(local * 2.8 * 2.0)
                angle = 1.0 * sway
        else:
            if cycle < 2.2:
                frame = frames[0]
            elif cycle < 4.4:
                frame = frames[min(1, n - 1)]
            elif cycle < 5.8:
                frame = frames[min(2, n - 1)]
            else:
                frame = frames[min(3, n - 1)]
            sway = math.sin(elapsed * 2.5)
            bend = 4.2 * sway
            sx, sy = 1.0 - 0.004 * breath, 1.0 + 0.008 * breath
            angle = 0.8 * sway

        return frame, {
            "ty": 0.0,
            "sx": sx,
            "sy": sy,
            "angle": angle,
            "bend": bend,
            "chest_swell": chest,
            "pivot": (256.0, 488.0),
        }

    def _compose_boxing(self, frames, elapsed: float):
        """打拳击 2.36 秒高协调打击编舞：预备蓄力 → 半拳过渡 → 冲击定格缓震 → 抱拳双拍呼吸。"""
        n = len(frames)
        if n >= 6:
            cycle = elapsed % 2.36
            if cycle < 0.36:
                t = cycle / 0.36
                bob = math.sin(t * math.pi)
                frame = frames[0]
                sx, sy = 1.0 + 0.012 * bob, 1.0 - 0.018 * bob
                bend = 2.4 * math.sin(elapsed * 3.8)
                angle = 0.5 * math.sin(elapsed * 3.8)
            elif cycle < 0.48:
                t = _smoothstep(0.36, 0.48, cycle)
                frame = frames[3]
                sx, sy = 1.0 + 0.022 * t, 1.0 - 0.032 * t
                bend = 4.5 * t
                angle = 1.1 * t
            elif cycle < 0.56:
                t = (cycle - 0.48) / 0.08
                frame = frames[1]
                sx, sy = 1.015 - 0.010 * t, 0.985 + 0.020 * t
                bend = -5.5 * t
                angle = -1.2 * t
            elif cycle < 0.84:
                local = cycle - 0.56
                impact = math.exp(-local * 11.0) * math.cos(local * 18.0)
                frame = frames[2]
                sx = 1.0 + 0.018 * impact
                sy = 1.0 - 0.014 * impact
                bend = -7.5 - 3.5 * impact
                angle = -1.8 - 0.8 * impact
            elif cycle < 0.92:
                t = (cycle - 0.84) / 0.08
                frame = frames[1]
                sx, sy = 1.0, 1.0
                bend = -5.0 * (1.0 - t)
                angle = -1.1 * (1.0 - t)
            elif cycle < 1.48:
                local = cycle - 0.92
                wave = math.sin(local / 0.56 * math.pi * 2.0)
                frame = frames[3] if 0.18 <= local <= 0.36 else frames[0]
                sx = 1.0 + 0.012 * abs(wave)
                sy = 1.0 - 0.018 * abs(wave)
                bend = 2.6 * math.sin(local / 0.56 * math.pi)
                angle = 0.6 * math.sin(local / 0.56 * math.pi)
            elif cycle < 1.60:
                t = _smoothstep(1.48, 1.60, cycle)
                frame = frames[3]
                sx, sy = 1.0 + 0.022 * t, 1.0 - 0.032 * t
                bend = -4.5 * t
                angle = -1.1 * t
            elif cycle < 1.68:
                t = (cycle - 1.60) / 0.08
                frame = frames[4]
                sx, sy = 1.015 - 0.010 * t, 0.985 + 0.020 * t
                bend = 5.5 * t
                angle = 1.2 * t
            elif cycle < 1.96:
                local = cycle - 1.68
                impact = math.exp(-local * 11.0) * math.cos(local * 18.0)
                frame = frames[5]
                sx = 1.0 + 0.018 * impact
                sy = 1.0 - 0.014 * impact
                bend = 7.5 + 3.5 * impact
                angle = 1.8 + 0.8 * impact
            elif cycle < 2.04:
                t = (cycle - 1.96) / 0.08
                frame = frames[4]
                sx, sy = 1.0, 1.0
                bend = 5.0 * (1.0 - t)
                angle = 1.1 * (1.0 - t)
            else:
                t = (cycle - 2.04) / 0.32
                bob = math.sin(t * math.pi)
                frame = frames[0]
                sx, sy = 1.0 + 0.010 * bob, 1.0 - 0.015 * bob
                bend = 0.0
                angle = 0.0
        else:
            cycle = elapsed % 2.32
            if cycle < 0.34:
                t = cycle / 0.34
                bob = math.sin(t * math.pi)
                frame = frames[0]
                sx, sy = 1.0 + 0.012 * bob, 1.0 - 0.016 * bob
                bend = 2.2 * math.sin(elapsed * 3.8)
                angle = 0.5 * math.sin(elapsed * 3.8)
            elif cycle < 0.50:
                t = _smoothstep(0.34, 0.50, cycle)
                frame = frames[min(2, n - 1)]
                sx, sy = 1.0 + 0.024 * t, 1.0 - 0.034 * t
                bend = 4.6 * t
                angle = 1.1 * t
            elif cycle < 0.86:
                local = cycle - 0.50
                impact = math.exp(-local * 10.5) * math.cos(local * 17.0)
                frame = frames[min(1, n - 1)]
                sx = 1.0 + 0.018 * impact
                sy = 1.0 - 0.014 * impact
                bend = -7.2 - 3.6 * impact
                angle = -1.7 - 0.8 * impact
            elif cycle < 1.38:
                local = cycle - 0.86
                wave = math.sin(local / 0.52 * math.pi * 2.0)
                frame = frames[min(2, n - 1)] if 0.17 <= local <= 0.35 else frames[0]
                sx = 1.0 + 0.012 * abs(wave)
                sy = 1.0 - 0.016 * abs(wave)
                bend = 2.4 * math.sin(local / 0.52 * math.pi)
                angle = 0.6 * math.sin(local / 0.52 * math.pi)
            elif cycle < 1.54:
                t = _smoothstep(1.38, 1.54, cycle)
                frame = frames[min(2, n - 1)]
                sx, sy = 1.0 + 0.024 * t, 1.0 - 0.034 * t
                bend = -4.6 * t
                angle = -1.1 * t
            elif cycle < 1.90:
                local = cycle - 1.54
                impact = math.exp(-local * 10.5) * math.cos(local * 17.0)
                frame = frames[min(3, n - 1)]
                sx = 1.0 + 0.018 * impact
                sy = 1.0 - 0.014 * impact
                bend = 7.2 + 3.6 * impact
                angle = 1.7 + 0.8 * impact
            else:
                t = (cycle - 1.90) / 0.42
                bob = math.sin(t * math.pi)
                frame = frames[0]
                sx, sy = 1.0 + 0.010 * bob, 1.0 - 0.014 * bob
                bend = 0.0
                angle = 0.0

        return frame, {
            "ty": 0.0,
            "sx": sx,
            "sy": sy,
            "angle": angle,
            "bend": bend,
            "chest_swell": 0.008 * math.sin(elapsed * 5.2),
            "pivot": (256.0, _PIVOT_Y),
        }

    def _has_handdrawn_sequence(self, action_key: str) -> bool:
        """判断该动作是否已配备高密度完整一体手绘逐帧原画（>= 6 帧，彻底免去代码拼臂穿模）。"""
        return action_key in _HANDDRAWN_SCHEDULES and len(self.action_frames(action_key)) >= 6

    def _compose_handdrawn_loop(self, action_key: str, frames, elapsed: float, *, speed: float = 1.0):
        """按非均匀手绘原画节奏表播放 Core 回退逐帧动画：仅叠加脚底锚定 ±0.8% 刚体呼吸，零旋转/零切条/零 cross-fade。"""
        n = len(frames)
        eff_t = max(0.0, elapsed) * max(0.2, speed)
        schedule = _HANDDRAWN_SCHEDULES.get(action_key)
        if schedule and len(schedule) == n:
            total = sum(schedule)
            pos = eff_t % max(0.1, total)
            acc = 0.0
            idx = n - 1
            for i, dur in enumerate(schedule):
                acc += dur
                if pos < acc:
                    idx = i
                    break
        else:
            fps = PAJAMA_ACTIONS.get(action_key, {}).get("fps", 5.5)
            idx = int(eff_t * fps) % n
        breath = math.sin(eff_t * 2.45)
        return frames[idx], {
            "ty": 0.0,
            "sx": 1.0 - _HANDDRAWN_BREATH_AMP_X * breath,
            "sy": 1.0 + _HANDDRAWN_BREATH_AMP_Y * breath,
            "angle": 0.0,
            "bend": 0.0,
            "head_shift": 0.0,
            "chest_swell": 0.0,
            "pivot": (256.0, _PIVOT_Y),
        }

    def _compose_generic_action(self, action_key: str, frames, elapsed: float):
        """拿麦唱歌、干饭时间、摇铃鼓、摇双沙锤、挥棒球棍、撸黑猫与打 DJ 的动作编舞。"""
        n = len(frames)
        if action_key in _HANDDRAWN_SCHEDULES and n >= 6:
            return self._compose_handdrawn_loop(action_key, frames, elapsed)
        if action_key == "mv_eating":
            cycle = elapsed % 4.4
            if n >= 4:
                if cycle < 0.80:
                    idx = 0
                    sway = math.sin(cycle * 3.0)
                    sx, sy = 1.0 - 0.005 * sway, 1.0 + 0.008 * sway
                elif cycle < 1.45:
                    idx = 1
                    t = (cycle - 0.80) / 0.65
                    chew = math.sin(t * math.pi)
                    sway = 0.4 * chew
                    sx, sy = 1.0 - 0.008 * chew, 1.0 + 0.016 * chew
                elif cycle < 2.40:
                    idx = 2
                    chew = math.sin((cycle - 1.45) * math.pi * 4.2)
                    sway = 0.85 * math.sin((cycle - 1.45) * math.pi * 2.1)
                    sx, sy = 1.0 + 0.012 * abs(chew), 1.0 - 0.014 * abs(chew)
                elif cycle < 3.05:
                    idx = 1
                    t = (cycle - 2.40) / 0.65
                    chew = math.sin(t * math.pi)
                    sway = -0.4 * chew
                    sx, sy = 1.0 - 0.008 * chew, 1.0 + 0.016 * chew
                else:
                    idx = 3
                    local = cycle - 3.05
                    sway = math.sin(local * 3.2)
                    sx, sy = 1.0 - 0.006 * math.sin(local * 3.2), 1.0 + 0.012 * abs(sway)
            else:
                idx = int(elapsed * PAJAMA_ACTIONS[action_key]["fps"]) % n
                sway = math.sin(elapsed * 3.0)
                sx, sy = 1.0, 1.0 + 0.008 * math.sin(elapsed * 3.0)
            return frames[idx], {
                "ty": 0.0,
                "sx": sx,
                "sy": sy,
                "angle": 1.1 * sway,
                "bend": 4.2 * sway,
                "chest_swell": 0.009 * math.sin(elapsed * 3.4),
                "pivot": (256.0, _PIVOT_Y),
            }

        if action_key == "mv_singing":
            cycle = elapsed % 4.8
            if n >= 4:
                if cycle < 1.00:
                    idx, amp = 0, 0.7
                elif cycle < 2.15:
                    idx, amp = 1, 1.0
                elif cycle < 3.35:
                    idx, amp = 2, 0.65
                else:
                    idx, amp = 3, 1.15
            else:
                idx, amp = int(elapsed * 4.0) % n, 1.0
            beat = elapsed * math.pi * 2.1
            sway = math.sin(beat)
            bounce = abs(math.sin(beat))
            return frames[idx], {
                "ty": -2.2 * amp * bounce,
                "sx": 1.0 + 0.010 * amp * (1.0 - bounce),
                "sy": 1.0 - 0.015 * amp * (1.0 - bounce),
                "angle": 1.8 * amp * sway,
                "bend": 6.2 * amp * sway,
                "head_shift": 2.4 * amp * math.sin(beat - 0.4),
                "chest_swell": 0.010 * math.sin(beat * 2.0),
                "pivot": (256.0, _PIVOT_Y),
            }

        cycle = elapsed % 3.6
        if n >= 4:
            if cycle < 0.85:
                idx, dir_bias = 0, 0.0
            elif cycle < 1.75:
                idx, dir_bias = 1, -3.5
            elif cycle < 2.65:
                idx, dir_bias = 2, 2.5
            else:
                idx, dir_bias = 3, 3.5
        else:
            idx, dir_bias = int(elapsed * 4.8) % n, 0.0
        beat = elapsed * math.pi * 2.6
        sway = math.sin(beat)
        groove = abs(math.sin(beat))
        return frames[idx], {
            "ty": 0.0,
            "sx": 1.0 + 0.012 * (1.0 - groove),
            "sy": 1.0 - 0.018 * (1.0 - groove),
            "angle": 1.9 * sway,
            "bend": 6.5 * sway + dir_bias,
            "head_shift": 2.5 * math.sin(beat - 0.35),
            "chest_swell": 0.010 * math.sin(beat * 2.0),
            "pivot": (256.0, _PIVOT_Y),
        }

    def _compose_action(self, action_key: str, frames, elapsed: float):
        if action_key == "mv_gaming":
            return self._compose_gaming(frames, elapsed)
        if action_key == "mv_boxing":
            return self._compose_boxing(frames, elapsed)
        return self._compose_generic_action(action_key, frames, elapsed)

    def _scale_daily_frame(
        self, size, dpr, pose, *, sx: float, sy: float, speaking=False, state="idle", offset_x=0.0, lighting_profile=None,
    ):
        """对真实日常骨骼帧按精确脚底锚点施加轻微进退场弹性缩放；静止态直出 0 二次重采样。"""
        rig = self.rig
        if rig is None:
            raise RuntimeError("_scale_daily_frame requires an initialized PajamaPuppetRig")
        daily_img = self._render_rig_with_lighting(
            size,
            dpr,
            lambda: rig.render_daily(size, pose, dpr=dpr, speaking=speaking, state=state, offset_x=offset_x),
            lighting_profile,
            offset_x=offset_x,
            pose=pose,
        )
        if abs(sx - 1.0) < 1e-3 and abs(sy - 1.0) < 1e-3:
            self.last_image = daily_img
            return daily_img
        out = self._begin_canvas(size, dpr)
        py = 5.0 + _PIVOT_Y * (size / 512.0)
        px = size * 0.5
        with QPainter(out) as painter:
            painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(px, py)
            painter.scale(sx, sy)
            painter.translate(-px, -py)
            painter.drawImage(QPointF(0.0, 0.0), daily_img)
        self.last_image = out
        return out

    def _compose_two_char_layers_single_shadow(
        self,
        size: float,
        dpr: float,
        layer_a: QImage,
        layer_b: QImage,
        weight_b: float,
        *,
        shadow_cx: float = 256.0,
        shadow_cy: float = 486.0,
        shadow_rx: float = 104.0,
        shadow_ry: float = 16.5,
        shadow_opacity: float = 0.91,
        shadow_elevation: float = 0.0,
        offset_x: float = 0.0,
        lighting_profile=None,
        asymmetric_silhouette: bool = False,
        pose=None,
    ) -> QImage:
        """以三片互斥 Porter-Duff 精确线性交叉淡化两层无影角色（重叠实心区保持 100% 不透明无鬼影），底层严格只绘制 1 次接地影。"""
        wb = _clamp(float(weight_b), 0.0, 1.0)
        wa = 1.0 - wb
        char_img = self._begin_canvas(size, dpr)
        if wa <= 0.001:
            if not layer_b.isNull():
                char_img = layer_b.copy()
        elif wb <= 0.001:
            if not layer_a.isNull():
                char_img = layer_a.copy()
        else:
            wa_only, wb_only = self._silhouette_blend_weights(wb, asymmetric=asymmetric_silhouette)
            overlap = layer_a.copy()
            overlap.setDevicePixelRatio(layer_a.devicePixelRatio() or float(dpr))
            with QPainter(overlap) as op:
                op.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
                op.setOpacity(wb)
                op.drawImage(QPointF(0.0, 0.0), layer_b)
                op.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                op.setOpacity(1.0)
                op.drawImage(QPointF(0.0, 0.0), layer_b)
            only_a = layer_a.copy()
            with QPainter(only_a) as pa:
                pa.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
                pa.drawImage(QPointF(0.0, 0.0), layer_b)
            only_b = layer_b.copy()
            with QPainter(only_b) as pb:
                pb.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
                pb.drawImage(QPointF(0.0, 0.0), layer_a)
            with QPainter(char_img) as cp:
                cp.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
                cp.setOpacity(1.0)
                cp.drawImage(QPointF(0.0, 0.0), overlap)
                if wa_only > 0.001:
                    cp.setOpacity(wa_only)
                    cp.drawImage(QPointF(0.0, 0.0), only_a)
                if wb_only > 0.001:
                    cp.setOpacity(wb_only)
                    cp.drawImage(QPointF(0.0, 0.0), only_b)

        use_rim = (
            lighting_profile is not None
            and lighting_profile.enabled
            and float(lighting_profile.rim_opacity or 0.0) > 0.005
        )
        if use_rim:
            char_img = apply_directional_rim_light(
                char_img,
                lighting_profile,
                face_guard_rect=self._face_guard_rect(size, offset_x, pose=pose),
                work_buffers=self._rim_buffers,
            )

        out = self._begin_canvas(size, dpr)
        scale = float(size) / 512.0
        with QPainter(out) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(0.0, 5.0)
            p.scale(scale, scale)
            draw_contact_shadow(
                p,
                shadow_cx,
                shadow_cy,
                shadow_rx,
                shadow_ry,
                opacity=shadow_opacity,
                elevation=shadow_elevation,
                lighting_profile=lighting_profile,
                max_bottom_y=505.0,
            )
            p.resetTransform()
            p.drawImage(QPointF(0.0, 0.0), char_img)
        self.last_image = out
        return out

    def _render_clip_crossfade(
        self,
        size,
        dpr,
        pose,
        clip_frame: QImage,
        clip_p: dict,
        clip_mix: float,
        *,
        speaking=False,
        state="idle",
        phase=0.0,
        velocity=0.0,
        tx=0.0,
        offset_x=0.0,
        dt=None,
        lighting_profile=None,
        max_phys_width: int | None = None,
        action_key: str | None = None,
    ) -> QImage:
        """0.18s Smoothstep 双层交叉淡化：平滑混合睡衣骨骼层与 24fps 视频帧层，且底层接地影仅绘制 1 次。"""
        mix = _clamp(float(clip_mix), 0.0, 1.0)
        rig = self.rig
        if mix <= 0.002:
            if rig is not None:
                return self._render_rig_with_lighting(
                    size,
                    dpr,
                    lambda: rig.render_daily(
                        size, pose, dpr=dpr, speaking=speaking, state=state,
                        offset_x=offset_x, max_phys_width=max_phys_width,
                    ),
                    lighting_profile,
                    offset_x=offset_x,
                    pose=pose,
                )
            base_frame = self._choose_base_frame(pose, speaking, state)
            idle_p = self._idle_params(pose, phase=phase, velocity=velocity, tx=tx, dt=dt)
            return self._draw_canvas(size, dpr, base_frame, **idle_p, lighting_profile=lighting_profile)
        if mix >= 0.998:
            return self._draw_clip_cached(size, dpr, clip_frame, clip_p, lighting_profile=lighting_profile)

        if rig is not None:
            with capture_contact_shadows():
                rig_char = rig.render_daily(
                    size, pose, dpr=dpr, speaking=speaking, state=state,
                    offset_x=offset_x, max_phys_width=max_phys_width,
                )
        else:
            base_frame = self._choose_base_frame(pose, speaking, state)
            idle_p = self._idle_params(pose, phase=phase, velocity=velocity, tx=tx, dt=dt)
            idle_p["shadow"] = False
            rig_char = self._draw_canvas(size, dpr, base_frame, **idle_p, lighting_profile=None)

        clip_char_p = dict(clip_p)
        clip_char_p["shadow"] = False
        clip_char = self._draw_canvas(size, dpr, clip_frame, **clip_char_p, lighting_profile=None)

        raw_bob = float(pose.bob or 0.0)
        carry_mix = float(pose.carry_mix or 0.0)
        rig_elev = max(carry_mix, max(0.0, -raw_bob / 18.0))
        clip_elev = float(clip_p.get("shadow_elevation", 0.0) or 0.0)
        sh_cx = (256.0 + tx) * (1.0 - mix) + float(clip_p.get("shadow_cx", 256.0 + tx)) * mix
        sh_cy = 486.0 * (1.0 - mix) + float(clip_p.get("shadow_cy", 486.0)) * mix
        sh_rx = 102.0 * (1.0 - mix) + float(clip_p.get("shadow_rx", 104.0)) * mix
        sh_ry = 16.5 * (1.0 - mix) + float(clip_p.get("shadow_ry", 16.5)) * mix
        sh_op = 0.92 * (1.0 - mix) + float(clip_p.get("shadow_opacity", 0.90)) * mix
        sh_el = rig_elev * (1.0 - mix) + clip_elev * mix
        return self._compose_two_char_layers_single_shadow(
            size,
            dpr,
            rig_char,
            clip_char,
            mix,
            shadow_cx=sh_cx,
            shadow_cy=sh_cy,
            shadow_rx=sh_rx,
            shadow_ry=sh_ry,
            shadow_opacity=sh_op,
            shadow_elevation=sh_el,
            offset_x=offset_x,
            lighting_profile=lighting_profile,
            asymmetric_silhouette=(action_key in _LARGE_LAYOUT_DIFF_ACTIONS),
            pose=pose,
        )

    def _render_clip_exit_to_daily(
        self, size, dpr, pose, clip_frame, clip_p, progress: float, *,
        speaking=False, state="idle", phase=0.0, velocity=0.0, tx=0.0, offset_x=0.0, dt=None,
        lighting_profile=None, max_phys_width: int | None = None, action_key: str | None = None,
    ):
        """24fps 流式动作包退场过渡：以 smoothstep 平滑交叉淡化回真实日常骨骼帧，单层接地影绝不叠黑。"""
        p = _clamp(float(progress), 0.0, 1.0)
        clip_mix = 1.0 - _smoothstep(0.0, 1.0, p)
        return self._render_clip_crossfade(
            size,
            dpr,
            pose,
            clip_frame,
            clip_p,
            clip_mix,
            speaking=speaking,
            state=state,
            phase=phase,
            velocity=velocity,
            tx=tx,
            offset_x=offset_x,
            dt=dt,
            lighting_profile=lighting_profile,
            max_phys_width=max_phys_width,
            action_key=action_key,
        )

    def _render_exit_blend(
        self, size, dpr, act_frame, act_p, base_frame, idle_p, progress: float, *, gentle: bool = False, lighting_profile=None,
    ):
        """退场 Squash-Pop：当前姿态微压蓄力 → 谷底实体切回站姿 → 弹性舒展站稳（零鬼影）。"""
        p = _clamp(progress, 0.0, 1.0)
        split = 0.42
        sq_y = 0.042 if gentle else 0.095
        sq_x = 0.030 if gentle else 0.070
        if p < split:
            q = _smoothstep(0.0, 1.0, p / split)
            p_act = dict(act_p)
            p_act["sy"] *= (1.0 - sq_y * q)
            p_act["sx"] *= (1.0 + sq_x * q)
            return self._draw_canvas(size, dpr, act_frame, **p_act, lighting_profile=lighting_profile)
        q = (p - split) / (1.0 - split)
        spring = _ease_out_back(q, 1.12 if gentle else 1.25)
        p_idle = dict(idle_p)
        p_idle["sy"] *= ((1.0 - sq_y) + sq_y * spring)
        p_idle["sx"] *= ((1.0 + sq_x) - sq_x * spring)
        return self._draw_canvas(size, dpr, base_frame, **p_idle, lighting_profile=lighting_profile)

    def _render_daily_rig_action_fallback(
        self,
        size,
        dpr,
        pose,
        *,
        active_action,
        action_elapsed,
        action_remaining,
        exit_action,
        exit_progress,
        exit_elapsed,
        offset_x,
        lighting_profile,
    ) -> QImage | None:
        """无 clip.zip 时的分层连续骨骼动作分发（先匹配拳击/游戏/DJ，再按需匹配其余 6 套回退骨骼）。"""
        rig = self.rig
        if rig is None:
            return None
        primary_rigs = (
            ("mv_boxing", rig.has_boxing_rig, rig.render_boxing, 0.34),
            ("mv_gaming", rig.has_gaming_rig, rig.render_gaming, 0.36),
            ("mv_dj", rig.has_dj_rig, rig.render_dj, 0.30),
        )
        for act_key, has_fn, ren_fn, exit_span in primary_rigs:
            if active_action == act_key and has_fn():
                return self._render_rig_with_lighting(
                    size,
                    dpr,
                    lambda fn=ren_fn: fn(
                        size, pose, max(0.0, action_elapsed), dpr=dpr,
                        remaining=action_remaining, offset_x=offset_x,
                    ),
                    lighting_profile,
                    offset_x=offset_x,
                )
            if (
                active_action is None
                and exit_action == act_key
                and 0.0 <= exit_progress < 1.0
                and has_fn()
            ):
                rem = max(0.0, (1.0 - exit_progress) * exit_span)
                return self._render_rig_with_lighting(
                    size,
                    dpr,
                    lambda fn=ren_fn, r=rem: fn(
                        size, pose, max(0.0, exit_elapsed), dpr=dpr,
                        remaining=r, offset_x=offset_x,
                    ),
                    lighting_profile,
                    offset_x=offset_x,
                )

        if active_action in PAJAMA_ACTIONS or (
            active_action is None and exit_action in PAJAMA_ACTIONS and 0.0 <= exit_progress < 1.0
        ):
            fallback_rigs = (
                ("mv_singing", rig.has_singing_rig, rig.render_singing),
                ("mv_eating", rig.has_eating_rig, rig.render_eating),
                ("mv_tambourine", rig.has_tambourine_rig, rig.render_tambourine),
                ("mv_maracas", rig.has_maracas_rig, rig.render_maracas),
                ("mv_baseball", rig.has_baseball_rig, rig.render_baseball),
                ("mv_pet_cat", rig.has_pet_cat_rig, rig.render_pet_cat),
            )
            for act_key, has_fn, ren_fn in fallback_rigs:
                if active_action == act_key:
                    if not self._has_handdrawn_sequence(act_key) and has_fn():
                        return self._render_rig_with_lighting(
                            size,
                            dpr,
                            lambda fn=ren_fn: fn(
                                size, pose, max(0.0, action_elapsed), dpr=dpr,
                                remaining=action_remaining, offset_x=offset_x,
                            ),
                            lighting_profile,
                            offset_x=offset_x,
                        )
                    break
                if active_action is None and exit_action == act_key and 0.0 <= exit_progress < 1.0:
                    if not self._has_handdrawn_sequence(act_key) and has_fn():
                        rem = max(0.0, (1.0 - exit_progress) * 0.30)
                        return self._render_rig_with_lighting(
                            size,
                            dpr,
                            lambda fn=ren_fn, r=rem: fn(
                                size, pose, max(0.0, exit_elapsed), dpr=dpr,
                                remaining=r, offset_x=offset_x,
                            ),
                            lighting_profile,
                            offset_x=offset_x,
                        )
                    break
        return None

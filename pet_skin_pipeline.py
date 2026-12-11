"""桌宠皮肤解析、居家睡衣渲染/动作/送礼管线、节日服装切换与全量渲染缓存统一回收。"""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
import sys
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap, QRadialGradient

from agenda import MIKU_BIRTHDAY as MIKU_BIRTHDAY
from comfort import GIFT_NAMES
from companion import ACTION_LABELS as ACTION_LABELS, IDLE_CHOREOGRAPHY
from miku_core.contracts import controller_settings
from miku_core.runtime_log import log_exception_throttled
from miku_render.pet_activity_frame import PetActivityFrameMixin
from miku_render.pet_skin_helpers import (
    DEFAULT_DPR_THRESHOLD_WIDTH as DEFAULT_DPR_THRESHOLD_WIDTH,
    DEFAULT_MAX_PHYS_WIDTH as DEFAULT_MAX_PHYS_WIDTH,
    SKIN_SWITCH_GLOW_SECONDS as SKIN_SWITCH_GLOW_SECONDS,
    _VISEME_SMOOTH_TAU_SEC as _VISEME_SMOOTH_TAU_SEC,
    _call_optional,
    _call_with_optional_kwargs as _call_with_optional_kwargs,
    _clear_pet_comfort_cache,
    _controller_assets_dir as _controller_assets_dir,
    _has_real_callable as _has_real_callable,
    _pet_base_renderer,
    _pet_controller,
    _pet_pajama_renderer,
    _pet_skin_base_renderer,
    _set_pose_viseme as _set_pose_viseme,
    action_picker_payload_for_skin as action_picker_payload_for_skin,
    apply_resolved_skin as apply_resolved_skin,
    effective_render_dpr as effective_render_dpr,
    is_motion_action_allowed_for_pet as is_motion_action_allowed_for_pet,
    release_skin_resources as release_skin_resources,
    set_controller_skin as set_controller_skin,
    sync_action_picker_for_skin as sync_action_picker_for_skin,
    sync_motion_preview_renderer as sync_motion_preview_renderer,
    sync_skin_schedule as sync_skin_schedule,
)
from render_effects import (
    DaylightProfile as DaylightProfile,
    daylight_profile_for_time as daylight_profile_for_time,
)
import screen_edge
from settings_store import SKINS as SKINS
from shelter_arm import (
    release_weather_art as release_weather_art,
    render_sheltered as render_sheltered,
)
from skin_manifest import (
    get_skin_spec,
    is_skin_available,
    load_skin_manifest,
    normalize_skin_pref,
    pet_capabilities,
    pet_skin_key,
    resolve_skin_for_hour as resolve_skin_for_hour,
)

if TYPE_CHECKING:
    from typing import Any
    from miku_core.contracts import ControllerProtocol, PetProtocol
    from motion import Pose


class PetSkinPipeline(PetActivityFrameMixin):
    """承接 Pet 的皮肤热切换、睡衣动作与送礼衔接、命中检测、节日服装与帧渲染分发。"""

    def __init__(self, pet: PetProtocol, *, assets_dir: Path):
        self.pet: PetProtocol = pet
        self.assets_dir = Path(assets_dir)
        self._beat_meter = None
        self._sing_intensity_tracker = None
        self._chorus_fx_state = None
        self._viseme_width = 1.0
        self._viseme_last_t: float | None = None
        self._viseme_audio_live = False
        self._pajama_focus_stage = None
        self._pajama_sleep_transition = None
        self._pajama_nap_stage = None
        self._skin_glow_started: float | None = None
        self._skin_glow_duration: float = SKIN_SWITCH_GLOW_SECONDS
        self._skin_glow_target: str = "kimono"
        self._variant_rigs: dict[tuple[str, int], object] = {}

    def _controller(self) -> ControllerProtocol | None:
        return _pet_controller(self.pet)

    def _settings(self) -> dict[str, Any]:
        return controller_settings(self._controller())

    def _music(self) -> Any:
        c = self._controller()
        return getattr(c, "music", None) if c is not None else None

    def _motion(self) -> Any:
        return getattr(self.pet, "motion", None)

    def _pose(self) -> Pose | None:
        return getattr(self.pet, "pose", None)

    def _is_pajama(self) -> bool:
        return bool(getattr(self.pet, "is_pajama", False))

    def _local_now(self) -> datetime:
        c = self._controller()
        if c is not None and hasattr(c, "local_now") and callable(c.local_now):
            try:
                now_wall = c.local_now()
                if now_wall is not None:
                    return now_wall
            except Exception as exc:
                log_exception_throttled("skin_pipeline", "local_now", exc)
        return datetime.now()

    def _frame_scheduler(self) -> Any:
        return getattr(self.pet, "frame_scheduler", None)

    def _note_scheduler_activity(self, now: float) -> None:
        _call_optional(self._frame_scheduler(), "note_activity", now)

    def _boost_scheduler(self, now: float) -> None:
        pet = self.pet
        scheduler = self._frame_scheduler()
        if scheduler is None:
            return
        timer = pet.timer if hasattr(pet, "timer") else None
        if timer is not None and _call_optional(scheduler, "boost", timer, now):
            return
        _call_optional(scheduler, "note_activity", now)

    def trigger_skin_glow(
        self,
        target_skin: str,
        *,
        now: float | None = None,
        duration: float = SKIN_SWITCH_GLOW_SECONDS,
    ) -> None:
        """触发 0.35s 轻柔月华/青绿换肤柔光过渡，消除手动或到点换装时的硬跳帧。"""
        ts = time.monotonic() if now is None else float(now)
        self._skin_glow_started = ts
        self._skin_glow_duration = max(0.05, float(duration))
        self._skin_glow_target = str(target_skin or "kimono")
        self._boost_scheduler(ts)

    def skin_glow_progress(self, now: float) -> float | None:
        """返回换肤柔光当前进度 [0, 1)；未激活或已结束时返回 None。"""
        started = self._skin_glow_started
        if started is None:
            return None
        elapsed = float(now) - started
        if elapsed < 0.0:
            return None
        dur = max(0.05, float(self._skin_glow_duration))
        if elapsed >= dur:
            self._skin_glow_started = None
            return None
        return elapsed / dur

    def apply_skin_switch_glow(self, frame: QImage, now: float) -> QImage:
        """在 0.35s 换肤窗口内沿角色不透明轮廓叠加轻柔月华/青绿微光（零背景渗漏、窗口外零拷贝）。"""
        if frame is None or frame.isNull():
            return frame
        u = self.skin_glow_progress(now)
        if u is None:
            return frame
        env = math.sin(math.pi * u) ** 1.15
        if env <= 0.005:
            return frame

        dpr = float(frame.devicePixelRatio() or 1.0)
        logical_w = frame.width() / max(1e-6, dpr)
        logical_h = frame.height() / max(1e-6, dpr)
        out = frame.copy()
        if out.format() != QImage.Format_ARGB32_Premultiplied:
            out = out.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        out.setDevicePixelRatio(dpr)

        if self._skin_glow_target == "pajama":
            c_core = QColor(208, 226, 255, round(155 * env))
            c_mid = QColor(186, 238, 244, round(92 * env))
        elif self._skin_glow_target == "winter_hanfu":
            c_core = QColor(214, 238, 248, round(155 * env))
            c_mid = QColor(169, 197, 209, round(92 * env))
        else:
            c_core = QColor(178, 246, 232, round(155 * env))
            c_mid = QColor(140, 230, 214, round(92 * env))
        c_edge = QColor(c_mid.red(), c_mid.green(), c_mid.blue(), round(34 * env))

        with QPainter(out) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            # 严格 SourceAtop：仅作用于原帧已有不透明/半透明像素，保证透明背景 0px 渗漏
            p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            grad = QRadialGradient(QPointF(logical_w * 0.5, logical_h * 0.44), max(logical_w, logical_h) * 0.56)
            grad.setColorAt(0.0, c_core)
            grad.setColorAt(0.55, c_mid)
            grad.setColorAt(1.0, c_edge)
            p.setPen(Qt.NoPen)
            p.fillRect(QRectF(0.0, 0.0, logical_w, logical_h), grad)
        return out

    def _get_pajama_rig(self):
        if not self._is_pajama():
            return None
        pr = _pet_pajama_renderer(self.pet)
        return pr.rig if pr is not None and hasattr(pr, "rig") else None

    def _pajama_sleep_style(self) -> str:
        raw = self._settings().get("pajama_sleep_style", "q_nap")
        if isinstance(raw, str) and raw.strip().lower() == "illustration_bed":
            return "illustration_bed"
        return "q_nap"

    def _prepare_pajama_focus(self):
        rig = self._get_pajama_rig()
        if rig is None:
            return None
        if self._pajama_focus_stage is None or self._pajama_focus_stage.pajama_rig is not rig:
            from miku_render.pajama_focus import PajamaFocusPerformance

            self._pajama_focus_stage = PajamaFocusPerformance(self.assets_dir, pajama_rig=rig)
        return self._pajama_focus_stage

    def _prepare_pajama_sleep_transition(self):
        rig = self._get_pajama_rig()
        if rig is None:
            return None
        if (
            self._pajama_sleep_transition is None
            or self._pajama_sleep_transition.pajama_rig is not rig
        ):
            from miku_render.pajama_sleep import PajamaSleepTransition

            self._pajama_sleep_transition = PajamaSleepTransition(rig)
        return self._pajama_sleep_transition

    def _prepare_sleep_stage(self):
        pet = self.pet
        if self._is_pajama() and self._pajama_sleep_style() != "illustration_bed":
            from miku_render.pajama_sleep import PajamaNapPerformance

            if PajamaNapPerformance.is_available(self.assets_dir):
                if (
                    self._pajama_nap_stage is None
                    or self._pajama_nap_stage.assets_dir != self.assets_dir
                ):
                    try:
                        self._pajama_nap_stage = PajamaNapPerformance(self.assets_dir)
                    except (OSError, ValueError):
                        self._pajama_nap_stage = None
                if self._pajama_nap_stage is not None:
                    return self._pajama_nap_stage
        return pet.prepare_activity()

    @staticmethod
    def effective_render_dpr(
        logical_width: int,
        window_dpr: float,
        *,
        max_phys_width: int = DEFAULT_MAX_PHYS_WIDTH,
        threshold_width: int = DEFAULT_DPR_THRESHOLD_WIDTH,
    ) -> float:
        """实例代理入口，供 Pet.paintEvent 统一计算有效离屏渲染 DPR。"""
        return effective_render_dpr(
            logical_width,
            window_dpr,
            max_phys_width=max_phys_width,
            threshold_width=threshold_width,
        )

    def sync_audio_mouth_shape(self, now: float) -> tuple[float, float]:
        """从语音播放器或本地翻唱读取 (open_level, width_scale) 并平滑同步至 pet.pose.mouth_width。"""
        pet = self.pet
        c = self._controller()
        player = getattr(c, "player", None) if c is not None else None
        music = self._music()

        shape: tuple[float, float] | None = None
        from_cover = False
        if _has_real_callable(player, "current_mouth_shape"):
            playing = True
            if _has_real_callable(player, "is_playing"):
                try:
                    playing = bool(player.is_playing())
                except Exception:
                    playing = False
            if playing:
                try:
                    raw = player.current_mouth_shape()
                    if isinstance(raw, (tuple, list)) and len(raw) >= 2:
                        op_v = float(raw[0])
                        wd_v = float(raw[1])
                        if math.isfinite(op_v) and math.isfinite(wd_v):
                            shape = (
                                max(0.0, min(1.0, op_v)),
                                max(0.76, min(1.18, wd_v)) if op_v >= 0.04 else 1.0,
                            )
                except Exception:
                    shape = None

        if shape is None and music is not None and _has_real_callable(music, "local_cover_mouth_shape"):
            cover_playing = True
            if _has_real_callable(music, "is_local_cover_playing"):
                try:
                    cover_playing = bool(music.is_local_cover_playing())
                except Exception:
                    cover_playing = False
            if cover_playing:
                try:
                    raw = music.local_cover_mouth_shape(now)
                except TypeError:
                    raw = music.local_cover_mouth_shape()
                except Exception:
                    raw = None
                if isinstance(raw, (tuple, list)) and len(raw) >= 2:
                    op_v = float(raw[0])
                    wd_v = float(raw[1])
                    if math.isfinite(op_v) and math.isfinite(wd_v):
                        shape = (
                            max(0.0, min(1.0, op_v)),
                            max(0.76, min(1.18, wd_v)) if op_v >= 0.04 else 1.0,
                        )
                        from_cover = True

        pose = self._pose()
        if shape is None:
            if self._viseme_audio_live:
                self._viseme_audio_live = False
                self._viseme_width = 1.0
                self._viseme_last_t = float(now)
                if pose is not None and abs(float(pose.mouth_width or 1.0) - 1.0) > 1e-4:
                    _set_pose_viseme(pet, mouth_width=1.0)
            cur_open = float(pose.mouth_open or 0.0) if pose is not None else 0.0
            cur_width = float(pose.mouth_width or 1.0) if pose is not None else 1.0
            return (cur_open, cur_width)

        open_v, target_w = shape
        ts = float(now)
        if open_v < 0.04:
            smoothed_w = 1.0
        else:
            prev_t = self._viseme_last_t
            if not self._viseme_audio_live or prev_t is None or ts < prev_t:
                smoothed_w = target_w
            else:
                dt = min(0.25, max(0.0, ts - prev_t))
                if dt > 0.0:
                    alpha = 1.0 - math.exp(-dt / _VISEME_SMOOTH_TAU_SEC)
                    smoothed_w = self._viseme_width + (target_w - self._viseme_width) * alpha
                else:
                    smoothed_w = self._viseme_width
            smoothed_w = max(0.76, min(1.18, smoothed_w))

        self._viseme_width = smoothed_w
        self._viseme_last_t = ts
        self._viseme_audio_live = True

        # 同步至 MotionEngine 的 _mouth_width 弹簧（若存在），确保下一次 motion.update 无回弹
        motion = self._motion()
        mw_spring = motion._mouth_width if motion is not None and hasattr(motion, "_mouth_width") else None
        if mw_spring is not None and hasattr(mw_spring, "x"):
            mw_spring.x = smoothed_w
            if hasattr(mw_spring, "v"):
                mw_spring.v = 0.0

        already_audio = bool(pose.mouth_from_audio) if pose is not None else False
        if already_audio and not from_cover:
            _set_pose_viseme(pet, mouth_width=smoothed_w)
        else:
            _set_pose_viseme(pet, mouth_width=smoothed_w, mouth_open=open_v, mouth_from_audio=True)
        return (open_v, smoothed_w)

    @property
    def ai_emotion_active(self) -> bool:
        """返回当前桌宠 AI 情绪微表情通道是否处于活跃或淡出期（供帧率与渲染提示使用）。"""
        motion = self._motion()
        return bool(getattr(motion, "ai_emotion_active", False))

    def _sync_ai_emotion_frame(
        self,
        now: float,
        *,
        speaking: bool,
        pose: Any = None,
        notify_scheduler: bool = False,
    ) -> bool:
        """同步 AI 微表情续命与过渡期高帧率唤醒；返回 True 表示应关闭量化缓存。"""
        motion = self._motion()
        if motion is None or not self.ai_emotion_active:
            return False
        cur_pose = self._pose() if pose is None else pose
        pose_mouth = float(cur_pose.mouth_open or 0.0) if cur_pose is not None else 0.0
        if speaking or pose_mouth > 0.05:
            _call_optional(motion, "keep_ai_emotion_alive")
        if bool(getattr(motion, "ai_emotion_transitioning", False)):
            if notify_scheduler:
                self._note_scheduler_activity(now)
            return True
        return False

    def set_ai_emotion(
        self,
        emotion: str | None,
        *,
        duration: float = 4.5,
        intensity: float = 1.0,
    ) -> str:
        """委托 MotionEngine 设置 8 态 AI 微表情，并立即唤醒高帧率刷新与重绘（不增加 main.py 行数）。"""
        pet = self.pet
        motion = self._motion()
        if motion is not None and hasattr(motion, "set_ai_emotion") and callable(motion.set_ai_emotion):
            resolved = motion.set_ai_emotion(emotion, duration=duration, intensity=intensity)
        else:
            resolved = "neutral"
        self._boost_scheduler(time.monotonic())
        _call_optional(pet, "_refresh_frame_rate")
        _call_optional(pet, "update")
        return resolved

    def _shared_intensity_tracker(self):
        music = self._music()
        return getattr(music, "intensity_tracker", None) if music is not None else None

    def _get_sing_intensity_tracker(self):
        """优先复用 MusicCoordinator 统一曲风追踪器；在轻量测试桩下回退管道私有追踪器。"""
        shared = self._shared_intensity_tracker()
        if shared is not None and _has_real_callable(shared, "update"):
            return shared
        if self._sing_intensity_tracker is None:
            from audio_beat_meter import SongIntensityTracker

            self._sing_intensity_tracker = SongIntensityTracker()
        return self._sing_intensity_tracker

    def _get_chorus_fx_state(self):
        if self._chorus_fx_state is None:
            from miku_render.vocaloid_fx import ChorusStageFxState

            self._chorus_fx_state = ChorusStageFxState()
        return self._chorus_fx_state

    def _build_variant_rig(self, target: str, spec):
        """基于 pet.base_renderer 构造并缓存 puppet_variant 骨骼；资产损坏或失败时返回 None。"""
        base = _pet_base_renderer(self.pet)
        if base is None:
            return None
        cache_key = (target, id(base))
        cached = self._variant_rigs.get(cache_key)
        if cached is not None:
            return cached
        from festival_costume import variant_rig

        asset_sub = spec.asset_root or f"skins/{target}"
        overrides = dict(spec.optional_files or {})
        req_files = spec.required_files or ()
        if req_files and "body" not in overrides:
            overrides["body"] = req_files[0]
        dye_hex = str(spec.fabric_dye_hex or "")
        built = variant_rig(
            base,
            target,
            asset_dir=self.assets_dir / asset_sub,
            overrides=overrides,
            fabric_dye_hex=dye_hex,
        )
        if built is base:
            return None
        self._variant_rigs[cache_key] = built
        return built

    def set_skin(self, skin_key: str) -> str:
        """按皮肤清单热切换皮肤（含 puppet_variant 换季骨骼），缺失素材时安全回退默认皮肤。"""
        pet = self.pet
        manifest = load_skin_manifest(self.assets_dir)
        requested = normalize_skin_pref(skin_key, assets_root=self.assets_dir)
        target = manifest.default_skin if requested == manifest.auto_mode.key else requested
        spec = get_skin_spec(target, assets_root=self.assets_dir)
        base_renderer = _pet_base_renderer(pet)
        new_skin_base = None
        if spec.renderer_kind == "clip_skin" and target == "pajama":
            if pet.pajama_renderer is None:
                from pajama_skin import PajamaSkinRenderer, is_pajama_skin_available

                main_mod = sys.modules.get("main")
                checker = (
                    main_mod.__dict__.get("is_pajama_skin_available", is_pajama_skin_available)
                    if main_mod is not None
                    else is_pajama_skin_available
                )
                if not checker(self.assets_dir):
                    target = manifest.default_skin
                    spec = get_skin_spec(target, assets_root=self.assets_dir)
                else:
                    pet.pajama_renderer = PajamaSkinRenderer(self.assets_dir)
        elif spec.renderer_kind == "puppet_variant":
            if not is_skin_available(target, self.assets_dir, manifest=manifest):
                target = manifest.default_skin
                spec = get_skin_spec(target, assets_root=self.assets_dir)
            elif base_renderer is not None:
                built = self._build_variant_rig(target, spec)
                if built is None:
                    target = manifest.default_skin
                    spec = get_skin_spec(target, assets_root=self.assets_dir)
                else:
                    new_skin_base = built

        if spec.renderer_kind == "puppet_rig":
            new_skin_base = base_renderer

        needs_variant_bind = (
            spec.renderer_kind == "puppet_variant"
            and new_skin_base is not None
            and _pet_skin_base_renderer(pet) is not new_skin_base
        )
        if target == pet.skin_key and not needs_variant_bind:
            return target
        pet.skin_key = target
        caps = spec.capabilities
        if spec.renderer_kind in ("puppet_rig", "puppet_variant") and new_skin_base is not None:
            pet.skin_base_renderer = new_skin_base
            active_festival = str(pet.festival or "") if hasattr(pet, "festival") else ""
            if active_festival and caps.supports_festival_costume:
                from festival_costume import costume_rig

                base_for_festival = base_renderer or new_skin_base
                pet.renderer = costume_rig(base_for_festival, active_festival)
            else:
                pet.renderer = new_skin_base
            _call_optional(pet.renderer, "clear_buffers")
            _clear_pet_comfort_cache(pet)
            if hasattr(pet, "activity_renderer"):
                pet.activity_renderer = None
            _call_optional(pet, "_close_swing_stage")
            if hasattr(pet, "sleep_gestures"):
                pet.sleep_gestures = None
            if hasattr(pet, "peek_cache"):
                pet.peek_cache = screen_edge.PeekCache()
        pet.stop_pajama_action(immediate=True)
        supports_swing = bool(caps.supports_edge_swing)
        cur_edge = pet.edge if hasattr(pet, "edge") else None
        cur_glide = pet.edge_glide if hasattr(pet, "edge_glide") else None
        on_swing = (
            (cur_edge is not None and cur_edge.kind == "swing")
            or (cur_glide is not None and cur_glide.edge_kind == "swing")
        )
        if not caps.supports_edge_dock:
            pet.leave_edge()
        elif not supports_swing and on_swing:
            pet.leave_edge()
        if not caps.supports_fufu:
            pet.interrupt_fufu(immediate=True)
        if not caps.supports_idle_choreography:
            pet.interrupt_idle_choreography(immediate=True, force=True)
            if hasattr(pet.controller, "feedback_action") and pet.controller.feedback_action in IDLE_CHOREOGRAPHY:
                pet.controller.interrupt_action_feedback()
        if not caps.supports_weather_props:
            pet.controller.ambience.umbrella = 0.0
        if not caps.supports_hand_fan:
            pet.hand_fan.reset()
        release_skin_resources(pet, release_all=False, close_pajama=(spec.renderer_kind != "clip_skin"))
        self.trigger_skin_glow(target)
        pet.rendered = QImage()
        pet.update()
        return target

    def start_pajama_action(self, action_key: str, *, manual: bool = False, duration=None) -> bool:
        pet = self.pet
        if not pet.is_pajama:
            return False
        spec = get_skin_spec(pet_skin_key(pet, assets_root=self.assets_dir), assets_root=self.assets_dir)
        action_spec = spec.actions.get(action_key)
        if action_spec is None:
            return False
        if not pet.pajama_renderer.has_action(action_key):
            return False
        now = time.monotonic()
        if duration is not None:
            span = float(duration)
        else:
            clip_info = pet.pajama_renderer.video_clip_info(action_key)
            span = (
                float(clip_info["duration"])
                if clip_info is not None
                else float(action_spec.duration)
            )
        pet.pajama_action = action_key
        pet.pajama_action_started = now
        pet.pajama_action_until = now + span
        pet.pajama_action_manual = bool(manual)
        pet.pajama_exit_action = None
        pet.pajama_exit_started = 0.0
        pet.pajama_exit_elapsed = 0.0
        pet.pajama_recent.append(action_key)
        pet.target_x = None
        pet.velocity = 0.0
        pet.state = "idle"
        pet.rendered = QImage()
        pet.frame_scheduler.boost(pet.timer, now)
        pet.update()
        return True

    def stop_pajama_action(self, *, immediate: bool = False):
        pet = self.pet
        if pet.pajama_action is not None:
            now = time.monotonic()
            remaining = pet.pajama_action_until - now
            if not immediate and pet.is_pajama and not pet.dragging and remaining > 0.13:
                pet.pajama_exit_action = pet.pajama_action
                pet.pajama_exit_started = now
                pet.pajama_exit_elapsed = max(0.0, now - pet.pajama_action_started)
                pet.frame_scheduler.boost(pet.timer, now)
            else:
                pet.pajama_exit_action = None
                pet.pajama_exit_started = 0.0
                pet.pajama_exit_elapsed = 0.0
            pet.pajama_action = None
            pet.pajama_action_manual = False
            pet.pajama_action_until = 0.0
            pet.rendered = QImage()
            pet.update()
        elif immediate and pet.pajama_exit_action is not None:
            pet.pajama_exit_action = None
            pet.pajama_exit_started = 0.0
            pet.pajama_exit_elapsed = 0.0

    def receive_pajama_comfort(self, kind: str, now: float) -> bool:
        """按皮肤清单 gift_reaction 衔接送礼与安抚反馈：食物类切入干饭动作，非食物类与安抚切回轻动作。"""
        pet = self.pet
        pet.stop_pajama_action(immediate=True)
        pet.comfort.begin(kind, now, wait_for_hands=False)
        pet.pending_action = "none"
        pet.pending_action_manual = False
        pet.pending_action_strength = 1.0
        spec = get_skin_spec(pet_skin_key(pet, assets_root=self.assets_dir), assets_root=self.assets_dir)
        reaction = spec.gift_reaction or {}
        eat_action = reaction.get("eat_action")
        non_eat_gifts = tuple(reaction.get("non_eat_gifts") or ())
        if kind in GIFT_NAMES:
            if (
                reaction.get("mode") == "clip_action"
                and isinstance(eat_action, str)
                and eat_action
                and kind not in non_eat_gifts
                and pet.pajama_renderer is not None
                and pet.pajama_renderer.has_action(eat_action)
            ):
                pet.start_pajama_action(eat_action, manual=True, duration=pet.comfort.duration)
            else:
                pet.pending_action = "bow" if kind == "gift_red_envelope" else "hop"
                pet.pending_action_manual = True
                pet.pending_action_strength = 1.5
        else:
            pet.pending_action = "nod"
            pet.pending_action_manual = True
            pet.pending_action_strength = 1.0
        pet.target_x = None
        pet.velocity = 0.0
        pet.action_busy_until = pet.until = now + pet.comfort.duration
        pet.state = "happy"
        pet.controller.desktop_state.note(kind, now)
        pet.frame_scheduler.boost(pet.timer, now)
        pet.update()
        return True

    def hit_test(self, x: float, y: float) -> bool:
        pet = self.pet
        if pet.is_pajama and pet.controller.active_mode in ("normal", "sing"):
            return pet.pajama_renderer.hit_test(pet.rendered, x, y)
        return pet.renderer.hit_test(pet.rendered, x, y)

    def head_hit(self, x: float, y: float) -> bool:
        pet = self.pet
        if pet.is_pajama:
            return pet.pajama_renderer.head_hit(pet.width(), pet.pose, x, y, offset_x=pet.world_x - pet.x())
        return pet.renderer.head_hit(pet.width(), pet.pose, x, y, offset_x=pet.world_x - pet.x())

    def avatar_pixmap(self) -> QPixmap:
        """从当前皮肤资产裁剪轻量头像，聊天面板随装扮皮肤同步变化。"""
        pet = self.pet
        if pet.is_pajama:
            return pet.pajama_renderer.avatar_pixmap()
        base_rig = _pet_skin_base_renderer(pet) or pet.base_renderer
        head = base_rig.parts.get("head_open") if base_rig is not None else None
        if head is not None and not head.isNull():
            acc = base_rig.parts.get("head_accessory")
            if acc is not None and not acc.isNull():
                composed = head.copy()
                with QPainter(composed) as p:
                    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                    p.drawImage(composed.rect(), acc)
                return QPixmap.fromImage(composed)
            return QPixmap.fromImage(head)
        return QIcon(str(self.assets_dir / "miku.ico")).pixmap(96, 96)

    def app_icon(self) -> QIcon:
        ico = QIcon(str(self.assets_dir / "miku.ico"))
        if not ico.isNull():
            return ico
        return QIcon(self.pet.avatar_pixmap())

    def action_allowed(self, action: str) -> bool:
        """判断指定常规动作是否符合当前皮肤的能力开关约束。"""
        return is_motion_action_allowed_for_pet(self.pet, action, assets_root=self.assets_dir)

    def sync_motion_preview(self) -> None:
        """若动作预览窗已打开，将当前皮肤骨骼基座同步至预览舞台。"""
        sync_motion_preview_renderer(self._controller())

    def set_festival(self, key: str, *, costume_rig_fn=None):
        pet = self.pet
        if key == pet.festival:
            return
        caps = pet_capabilities(pet, assets_root=self.assets_dir)
        skin_base = _pet_skin_base_renderer(pet) or pet.base_renderer
        if key and caps.supports_festival_costume:
            if costume_rig_fn is None:
                from festival_costume import costume_rig as costume_rig_fn
            base_for_festival = _pet_base_renderer(pet) or skin_base
            renderer = costume_rig_fn(base_for_festival, key)
        else:
            renderer = skin_base
        release_skin_resources(pet, release_all=False, close_pajama=False)
        _call_optional(renderer, "clear_buffers")
        pet.renderer = renderer
        pet.festival = key
        pet.comfort.clear_costume_cache()
        pet.activity_renderer = None
        pet._close_swing_stage()
        pet.sleep_gestures = None
        pet.peek_cache = screen_edge.PeekCache()
        pet.rendered = QImage()
        pet.update()

    def prepare_activity(self):
        pet = self.pet
        if pet.activity_renderer is None:
            from activity_art import ActivityRenderer

            pet.activity_renderer = ActivityRenderer(self.assets_dir, puppet=pet.renderer)
        return pet.activity_renderer.prepare(pet.controller.active_mode)

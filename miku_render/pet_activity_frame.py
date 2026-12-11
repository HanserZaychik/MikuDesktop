# -*- coding: utf-8 -*-
"""桌宠活动帧/日常帧渲染分发、唱歌音频动力学采样与昼夜光影/生日应援叠加混入。"""
from __future__ import annotations

from datetime import datetime
import math
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage, QPainter

from agenda import MIKU_BIRTHDAY
from miku_core.contracts import controller_settings
from miku_core.runtime_log import log_exception_throttled
from miku_render.pet_skin_helpers import (
    DEFAULT_DPR_THRESHOLD_WIDTH,
    DEFAULT_MAX_PHYS_WIDTH,
    _call_with_optional_kwargs,
    _ctrl_active_mode,
    _ctrl_closing,
    _ctrl_qq_monitor,
    _has_real_callable,
    _pet_is_visible,
    _pipeline_symbol,
    _wall_month,
    effective_render_dpr,
)
from render_effects import DaylightProfile, daylight_profile_for_time
from shelter_arm import release_weather_art, render_sheltered
from skin_manifest import pet_capabilities, pet_skin_key

if TYPE_CHECKING:
    from pathlib import Path
    from motion import Pose


class PetActivityFrameMixin:
    """承载 PetSkinPipeline 的帧渲染调度、唱歌音频动力学与光影/节日叠层能力。"""

    if TYPE_CHECKING:
        pet: Any
        assets_dir: Path
        _beat_meter: Any
        _sing_intensity_tracker: Any
        _chorus_fx_state: Any

        def _controller(self) -> Any: ...
        def _settings(self) -> dict[str, Any]: ...
        def _music(self) -> Any: ...
        def _motion(self) -> Any: ...
        def _pose(self) -> Pose | None: ...
        def _is_pajama(self) -> bool: ...
        def _local_now(self) -> datetime: ...
        def _get_pajama_rig(self) -> Any: ...
        def _prepare_pajama_focus(self) -> Any: ...
        def _prepare_pajama_sleep_transition(self) -> Any: ...
        def _prepare_sleep_stage(self) -> Any: ...
        def _get_sing_intensity_tracker(self) -> Any: ...
        def _get_chorus_fx_state(self) -> Any: ...
        def _shared_intensity_tracker(self) -> Any: ...
        def _sync_ai_emotion_frame(
            self,
            now: float,
            *,
            speaking: bool,
            pose: Any = None,
            notify_scheduler: bool = False,
        ) -> bool: ...
        def skin_glow_progress(self, now: float) -> float | None: ...
        def apply_skin_switch_glow(self, frame: QImage, now: float) -> QImage: ...
        def sync_audio_mouth_shape(self, now: float) -> tuple[float, float]: ...

    def _reset_sing_dynamics(self) -> None:
        if self._sing_intensity_tracker is not None:
            self._sing_intensity_tracker.reset()
        if self._chorus_fx_state is not None:
            self._chorus_fx_state.reset()
        c = self._controller()
        if c is not None and _ctrl_active_mode(c) != "sing":
            shared = self._shared_intensity_tracker()
            if shared is not None and _has_real_callable(shared, "reset"):
                shared.reset()

    def _active_special_day_fx(self) -> str:
        """探测当日是否存在已就绪纪念日视觉特效键（缺素材时静默返回空串）。"""
        from miku_core.special_days import special_day_for_date

        spec = special_day_for_date(self._local_now(), assets_dir=self.assets_dir)
        return spec.fx_key if spec is not None else ""

    def _is_miku_birthday_today(self) -> bool:
        now_wall = self._local_now()
        miku_bday = _pipeline_symbol("MIKU_BIRTHDAY", MIKU_BIRTHDAY)
        try:
            return (int(now_wall.month), int(now_wall.day)) == miku_bday
        except (AttributeError, TypeError, ValueError):
            return False

    def stop_beat_meter(self) -> bool:
        """按需立即停止 WASAPI Loopback 节拍采集器并释放 COM 资源。"""
        meter = self._beat_meter
        if meter is None:
            return False
        was_running = bool(getattr(meter, "running", False) or getattr(meter, "available", False))
        if hasattr(meter, "stop") and callable(meter.stop):
            try:
                meter.stop()
            except Exception as exc:
                log_exception_throttled("skin_pipeline", "stop_beat_meter", exc)
        return was_running

    def _resolve_lighting_profile(self, *, lamp_active: bool = False) -> DaylightProfile | None:
        """按当前设置与本地墙钟解析四时段非滤镜感昼夜光影配置（10 分钟分桶平滑插值）。"""
        enabled = bool(self._settings().get("daylight_lighting", True))
        resolver = _pipeline_symbol("daylight_profile_for_time", daylight_profile_for_time)
        return resolver(self._local_now(), enabled=enabled, lamp_active=lamp_active)

    def _sample_sing_audio(self, now: float) -> tuple[float | None, float]:
        """唱歌模式音频动力学采样：优先消费本地翻唱音频包络，否则按需启停 WASAPI Loopback。"""
        pet = self.pet
        c = self._controller()
        music = self._music()
        cover_sampler: Any = (
            music.local_cover_audio_sample
            if music is not None and hasattr(music, "local_cover_audio_sample")
            else None
        )
        if callable(cover_sampler):
            sampler_fn: Any = cover_sampler
            try:
                c_level, c_beat = sampler_fn(now)
            except TypeError:
                c_level, c_beat = sampler_fn()
            except Exception:
                c_level, c_beat = None, 0.0
            if c_level is not None:
                self.stop_beat_meter()
                lv = float(c_level)
                bt = float(c_beat or 0.0)
                return (
                    max(0.0, min(1.0, lv)) if math.isfinite(lv) else 0.0,
                    max(0.0, min(1.0, bt)) if math.isfinite(bt) else 0.0,
                )
        qq_monitor = _ctrl_qq_monitor(c)
        qq_level = qq_monitor.sound_level(now) if qq_monitor is not None else None
        qq_state = qq_monitor.state if qq_monitor is not None else "absent"
        beat_enabled = bool(self._settings().get("music_beat_reactive", True))
        visible = _pet_is_visible(pet, default=True)
        should_capture = (
            beat_enabled
            and qq_state == "playing"
            and not _ctrl_closing(c)
            and not bool(getattr(c, "animation_paused", False))
            and visible
        )
        if not should_capture:
            self.stop_beat_meter()
            return qq_level, 0.0

        meter = self._beat_meter
        if meter is None:
            try:
                from audio_beat_meter import WasapiLoopbackBeatMeter

                meter = WasapiLoopbackBeatMeter()
                self._beat_meter = meter
            except Exception:
                return qq_level, 0.0

        try:
            if not meter.running:
                meter.start()
            loop_level, beat_pulse = meter.sample(now)
        except Exception:
            return qq_level, 0.0

        if loop_level is None:
            return qq_level, 0.0
        bp = max(0.0, min(1.0, float(beat_pulse or 0.0)))
        if qq_level is not None:
            if qq_level <= 0.01:
                return qq_level, 0.0
            return qq_level, bp
        return max(0.0, min(1.0, float(loop_level))), bp

    def _render_sleep_transition_frame(self, kind: str, now: float) -> QImage:
        """渲染入睡/起床过渡动画帧（区分睡衣月帘过渡与汉服透明度切镜）。"""
        pet: Any = self.pet
        age = max(0.0, now - pet.controller.transition_start)
        dpr = pet.devicePixelRatioF()
        if self._is_pajama() and self._get_pajama_rig() is not None:
            from miku_render.pajama_sleep import (
                PAJAMA_BEDTIME_SECONDS,
                PAJAMA_SLEEP_CURTAIN_SECONDS,
                draw_moon_curtain_blend,
            )

            bed_profile = self._resolve_lighting_profile(lamp_active=False)
            if kind == "bedtime" and age >= PAJAMA_BEDTIME_SECONDS:
                bed_stage = self._prepare_sleep_stage()
                sleep_elapsed = max(0.0, age - PAJAMA_BEDTIME_SECONDS)
                try:
                    frame = bed_stage.render(pet.width(), sleep_elapsed, dpr, lighting_profile=bed_profile)
                except TypeError:
                    frame = bed_stage.render(pet.width(), sleep_elapsed, dpr)
                return self.apply_skin_switch_glow(frame, now)

            trans = self._prepare_pajama_sleep_transition()
            assert trans is not None
            cut = PAJAMA_SLEEP_CURTAIN_SECONDS
            phase = age / cut if kind == "wake" else 1.0 + (age - PAJAMA_BEDTIME_SECONDS) / cut
            if 0.0 <= phase <= 1.0:
                bed_stage = self._prepare_sleep_stage()
                try:
                    bed_img = bed_stage.render(pet.width(), 0.0, dpr, lighting_profile=bed_profile)
                except TypeError:
                    bed_img = bed_stage.render(pet.width(), 0.0, dpr)
                gest_img = trans.render(kind, pet.width(), age, dpr, lighting_profile=bed_profile)
                if kind == "wake":
                    frame = draw_moon_curtain_blend(bed_img, gest_img, phase, dpr=dpr)
                else:
                    frame = draw_moon_curtain_blend(gest_img, bed_img, phase, dpr=dpr)
                return self.apply_skin_switch_glow(frame, now)
            frame = trans.render(kind, pet.width(), age, dpr, lighting_profile=bed_profile)
            return self.apply_skin_switch_glow(frame, now)

        from sleep_transition import BEDTIME_SECONDS, SleepTransition

        if pet.sleep_gestures is None:
            pet.sleep_gestures = SleepTransition(pet.renderer)
        # Cut between the bed and the standing figure through transparency,
        # keeping a single face visible as the two silhouettes change.
        cut = 0.36
        phase = age / cut if kind == "wake" else 1.0 + (age - BEDTIME_SECONDS) / cut
        if 0.0 <= phase <= 1.0:
            use_bed = phase < 0.5 if kind == "wake" else phase >= 0.5
            opacity = abs(2.0 * phase - 1.0)
            opacity = opacity * opacity * (3.0 - 2.0 * opacity)
            if use_bed:
                bed_profile = self._resolve_lighting_profile(lamp_active=False)
                bed_stage = pet.prepare_activity()
                try:
                    source = bed_stage.render(pet.width(), 0.0, dpr, lighting_profile=bed_profile)
                except TypeError:
                    source = bed_stage.render(pet.width(), 0.0, dpr)
            else:
                source = pet.sleep_gestures.render(kind, pet.width(), age, dpr)
            result = QImage(source.size(), QImage.Format.Format_ARGB32_Premultiplied)
            result.setDevicePixelRatio(dpr)
            result.fill(Qt.GlobalColor.transparent)
            painter = QPainter(result)
            painter.setOpacity(opacity)
            painter.drawImage(QPointF(0, 0), source)
            painter.end()
            return self.apply_skin_switch_glow(result, now)
        return self.apply_skin_switch_glow(pet.sleep_gestures.render(kind, pet.width(), age, dpr), now)

    def _render_focus_frame(self, now: float, elapsed: float, quant_px: float) -> QImage:
        """渲染专注书桌帧（透传书桌养成档位、季节、白噪音、口型、6 通道微表情与敲击反馈）。"""
        pet: Any = self.pet
        pajama_focus = self._prepare_pajama_focus()
        stage = pajama_focus if pajama_focus is not None else pet.prepare_activity()
        _, synced_width = self.sync_audio_mouth_shape(now)
        pet.focus_lamp = pet.controller.local_now().hour >= 19
        lighting_profile = self._resolve_lighting_profile(lamp_active=pet.focus_lamp)
        speaking = now < pet.controller.voice_until or (now < pet.talk_until and pet.bubble.isVisible())
        on_break = pet.controller.pomodoro.phase != "focus" or pet.controller.pomodoro.waiting
        focus_kwargs: dict[str, Any] = dict(
            dpr=pet.devicePixelRatioF(),
            lamp_on=pet.focus_lamp,
            on_break=on_break,
            speaking=speaking,
            lighting_profile=lighting_profile,
        )
        # 仅读取控制器预缓存的书桌养成档位，严禁在渲染帧查询 SQLite
        try:
            desk_tier = max(0, min(4, int(getattr(pet.controller, "focus_desk_tier", 0) or 0)))
        except (TypeError, ValueError):
            desk_tier = 0
        if desk_tier > 0:
            focus_kwargs["desk_tier"] = desk_tier
        wall_focus = pet.controller.local_now()
        _m = int(_wall_month(wall_focus, 1) or 1)
        focus_kwargs["season"] = (
            "spring" if 3 <= _m <= 5 else "summer" if 6 <= _m <= 8 else "autumn" if 9 <= _m <= 11 else "winter"
        )
        _settings_focus = controller_settings(pet.controller)
        _hidden_props = _settings_focus.get("focus_desk_props_hidden")
        if _hidden_props:
            focus_kwargs["hidden_props"] = tuple(_hidden_props)
        _amb = getattr(pet.controller, "ambient_sound", None)
        _amb_active = bool(
            _amb is not None
            and (
                getattr(_amb, "active", False)
                or bool(getattr(_amb, "playing_kind", ""))
                or str(_settings_focus.get("focus_ambient", "off") or "off") != "off"
            )
        )
        _qq_mon = _ctrl_qq_monitor(pet.controller)
        _music_on = _amb_active or (_qq_mon is not None and _qq_mon.state == "playing")
        if _music_on:
            focus_kwargs["music_active"] = True
        pose = self._pose()
        if pose is not None and pose.mouth_from_audio:
            focus_kwargs["mouth_open"] = float(pose.mouth_open)
            mw_val = float(pose.mouth_width or synced_width)
            if math.isfinite(mw_val):
                focus_kwargs["mouth_width"] = max(0.76, min(1.18, mw_val))
        if self._sync_ai_emotion_frame(now, speaking=speaking, pose=pose):
            quant_px = 0.0
        if pose is not None:
            emo_map = {
                "blush": float(pose.emotion_blush or 0.0),
                "smile": float(pose.emotion_smile or 0.0),
                "brow": float(pose.emotion_brow or 0.0),
                "eye_soft": float(pose.emotion_eye_soft or 0.0),
                "pout": float(pose.emotion_pout or 0.0),
                "surprise": float(pose.emotion_surprise or 0.0),
            }
            if any(abs(v) > 0.005 for v in emo_map.values()):
                focus_kwargs["emotion_channels"] = emo_map
        if not on_break and bool(_settings_focus.get("focus_typing_companion", True)):
            tracker = pet.controller.focus_companion if hasattr(pet.controller, "focus_companion") else None
            if tracker is not None and hasattr(tracker, "active_cue") and callable(tracker.active_cue):
                cue = tracker.active_cue(now)
                if cue is not None:
                    focus_kwargs["companion_cue"] = cue
        if quant_px > 0.0:
            focus_kwargs["quant_px"] = quant_px
        frame = _call_with_optional_kwargs(
            stage.render,
            pet.width(),
            elapsed,
            optional_order=(
                "hidden_props",
                "season",
                "music_active",
                "emotion_channels",
                "mouth_width",
                "desk_tier",
                "lighting_profile",
                "companion_cue",
                "quant_px",
                "mouth_open",
                "speaking",
            ),
            **focus_kwargs,
        )
        return self.apply_skin_switch_glow(frame, now)

    def _render_sing_frame(self, now: float, elapsed: float) -> QImage:
        """渲染唱歌舞台帧（音频采样、三档曲风、副歌/纪念日/汉服轻音符叠层）。"""
        pet: Any = self.pet
        stage = None if pet.is_pajama else pet.prepare_activity()
        level, beat_pulse = self._sample_sing_audio(now)
        # 本地翻唱播音期间提取真实音轨准元音口型宽窄，透传至汉服唱歌舞台
        cover_mouth_width: float | None = None
        music = self._music()
        if music is not None and _has_real_callable(music, "local_cover_mouth_shape"):
            cover_playing = True
            if _has_real_callable(music, "is_local_cover_playing"):
                try:
                    cover_playing = bool(music.is_local_cover_playing())
                except Exception:
                    cover_playing = False
            if cover_playing:
                _, synced_w = self.sync_audio_mouth_shape(now)
                if math.isfinite(synced_w):
                    cover_mouth_width = max(0.76, min(1.18, float(synced_w)))
        tracker = self._get_sing_intensity_tracker()
        tier, intensity = tracker.update(level, beat_pulse, now=now)
        motion_gain = tracker.motion_gain if hasattr(tracker, "motion_gain") else 1.0
        lighting_profile = self._resolve_lighting_profile(lamp_active=False)
        stage_fx_enabled = bool(self._settings().get("sing_stage_fx", True))
        chorus_mix = self._get_chorus_fx_state().step(
            enabled=stage_fx_enabled,
            tier=tier,
            intensity=intensity,
            now=now,
        )
        special_day_fx = self._active_special_day_fx()
        birthday_today = (special_day_fx == "birthday") or self._is_miku_birthday_today()
        skin_key_fn = _pipeline_symbol("pet_skin_key", pet_skin_key)
        skin_key = "pajama" if pet.is_pajama else skin_key_fn(pet, assets_root=self.assets_dir)
        if pet.is_pajama:
            frame = _call_with_optional_kwargs(
                pet.pajama_renderer.render_singing,
                pet.width(),
                elapsed,
                optional_order=("intensity_tier", "intensity", "lighting_profile", "beat_pulse", "sound_level"),
                dpr=pet.devicePixelRatioF(),
                sound_level=level,
                beat_pulse=beat_pulse,
                lighting_profile=lighting_profile,
                intensity_tier=tier,
                intensity=intensity,
            )
        elif level is not None or beat_pulse > 0.0:
            assert stage is not None
            sing_kwargs: dict[str, Any] = dict(
                dpr=pet.devicePixelRatioF(),
                sound_level=level,
                beat_pulse=beat_pulse,
                lighting_profile=lighting_profile,
                intensity_tier=tier,
                intensity=intensity,
                motion_gain=motion_gain,
            )
            if cover_mouth_width is not None:
                sing_kwargs["mouth_width"] = cover_mouth_width
            frame = _call_with_optional_kwargs(
                stage.render,
                pet.width(),
                elapsed,
                optional_order=(
                    "mouth_width",
                    "motion_gain",
                    "intensity_tier",
                    "intensity",
                    "lighting_profile",
                    "beat_pulse",
                    "sound_level",
                ),
                **sing_kwargs,
            )
        else:
            assert stage is not None
            sing_kwargs = dict(
                dpr=pet.devicePixelRatioF(),
                lighting_profile=lighting_profile,
                intensity_tier=tier,
                intensity=intensity,
                motion_gain=motion_gain,
            )
            if cover_mouth_width is not None:
                sing_kwargs["mouth_width"] = cover_mouth_width
            frame = _call_with_optional_kwargs(
                stage.render,
                pet.width(),
                elapsed,
                optional_order=("mouth_width", "motion_gain", "intensity_tier", "intensity", "lighting_profile"),
                **sing_kwargs,
            )
        want_hanfu_ambient = (
            stage_fx_enabled
            and (not pet.is_pajama)
            and skin_key in ("kimono", "winter_hanfu")
        )
        if birthday_today or special_day_fx or want_hanfu_ambient or (stage_fx_enabled and chorus_mix > 0.004):
            from miku_render.vocaloid_fx import apply_vocaloid_overlays

            frame = apply_vocaloid_overlays(
                frame,
                phase=elapsed,
                birthday=birthday_today,
                special_day_fx=special_day_fx,
                chorus_mix=chorus_mix,
                beat_pulse=beat_pulse,
                stage_fx_enabled=stage_fx_enabled,
                tier=tier,
                intensity=intensity,
                skin_key=skin_key,
                ambient_notes=want_hanfu_ambient,
                sound_level=level,
            )
        return self.apply_skin_switch_glow(frame, now)

    def _render_sleep_frame(self, now: float, elapsed: float, quant_px: float) -> QImage:
        """渲染睡眠/小憩场景帧。"""
        pet: Any = self.pet
        stage = self._prepare_sleep_stage()
        lighting_profile = self._resolve_lighting_profile(lamp_active=False)
        if quant_px > 0.0:
            try:
                frame = stage.render(
                    pet.width(),
                    elapsed,
                    dpr=pet.devicePixelRatioF(),
                    quant_px=quant_px,
                    lighting_profile=lighting_profile,
                )
            except TypeError:
                try:
                    frame = stage.render(pet.width(), elapsed, dpr=pet.devicePixelRatioF(), quant_px=quant_px)
                except TypeError:
                    frame = stage.render(pet.width(), elapsed, dpr=pet.devicePixelRatioF())
            return self.apply_skin_switch_glow(frame, now)
        try:
            frame = stage.render(
                pet.width(),
                elapsed,
                dpr=pet.devicePixelRatioF(),
                lighting_profile=lighting_profile,
            )
        except TypeError:
            frame = stage.render(pet.width(), elapsed, dpr=pet.devicePixelRatioF())
        return self.apply_skin_switch_glow(frame, now)

    def activity_frame(self, now: float, *, quant_px: float = 0.0) -> QImage:
        pet: Any = self.pet
        if self.skin_glow_progress(now) is not None:
            quant_px = 0.0
        kind = pet.controller.transition_kind
        if kind:
            return self._render_sleep_transition_frame(kind, now)
        elapsed = pet.controller.activity_elapsed(now)
        active_mode = pet.controller.active_mode
        if active_mode != "sing":
            self.stop_beat_meter()
            self._reset_sing_dynamics()
        if active_mode == "focus":
            return self._render_focus_frame(now, elapsed, quant_px)
        if active_mode == "sing":
            return self._render_sing_frame(now, elapsed)
        if active_mode == "sleep":
            return self._render_sleep_frame(now, elapsed, quant_px)
        stage = pet.prepare_activity()
        return self.apply_skin_switch_glow(stage.render(pet.width(), elapsed, dpr=pet.devicePixelRatioF()), now)

    def _maybe_apply_birthday_overlay(self, frame: QImage, *, skin_key: str) -> QImage:
        """在 8 月 31 日生日或已就绪纪念日叠加克制应援微光；平时或未就绪时零拷贝原样返回。"""
        special_fx = self._active_special_day_fx()
        is_bday = (special_fx == "birthday") or self._is_miku_birthday_today()
        if not is_bday and not special_fx:
            return frame
        from miku_render.vocaloid_fx import apply_vocaloid_overlays

        return apply_vocaloid_overlays(
            frame,
            phase=float(getattr(self.pet, "phase", 0.0) or 0.0),
            birthday=is_bday,
            special_day_fx=special_fx,
            chorus_mix=0.0,
            stage_fx_enabled=False,
            skin_key=skin_key,
        )

    def daily_frame(self, now: float, *, quant_px: float = 0.0) -> QImage:
        pet: Any = self.pet
        if self.skin_glow_progress(now) is not None:
            quant_px = 0.0
        self.stop_beat_meter()
        self._reset_sing_dynamics()
        self.sync_audio_mouth_shape(now)
        speaking = now < pet.controller.voice_until or (now < pet.talk_until and pet.bubble.isVisible())
        if self._sync_ai_emotion_frame(now, speaking=speaking, notify_scheduler=True):
            quant_px = 0.0
        lighting_profile = self._resolve_lighting_profile(lamp_active=False)
        logical_w = pet.width()
        win_dpr = pet.devicePixelRatioF()
        max_pw = DEFAULT_MAX_PHYS_WIDTH if logical_w > DEFAULT_DPR_THRESHOLD_WIDTH else None
        eff_dpr = _pipeline_symbol("effective_render_dpr", effective_render_dpr)(logical_w, win_dpr)
        if pet.is_pajama:
            action_elapsed = max(0.0, now - pet.pajama_action_started) if pet.pajama_action else 0.0
            action_remaining = (pet.pajama_action_until - now) if pet.pajama_action else None
            exit_progress = (
                min(1.0, max(0.0, (now - pet.pajama_exit_started) / 0.30))
                if pet.pajama_exit_action
                else 0.0
            )
            daily_kwargs: dict[str, Any] = dict(
                dpr=win_dpr,
                speaking=speaking,
                state=pet.state,
                phase=pet.phase,
                active_action=pet.pajama_action,
                action_elapsed=action_elapsed,
                action_remaining=action_remaining,
                exit_action=pet.pajama_exit_action,
                exit_progress=exit_progress,
                exit_elapsed=pet.pajama_exit_elapsed,
                dragging=pet.dragging,
                carry_x=pet.carry_velocity.x(),
                velocity=pet.velocity,
                offset_x=pet.world_x - pet.x(),
                lighting_profile=lighting_profile,
            )
            if max_pw is not None:
                daily_kwargs["max_phys_width"] = max_pw
            frame = _call_with_optional_kwargs(
                pet.pajama_renderer.render_daily,
                logical_w,
                pet.pose,
                optional_order=("max_phys_width", "lighting_profile"),
                **daily_kwargs,
            )
            frame = self._maybe_apply_birthday_overlay(frame, skin_key="pajama")
            return self.apply_skin_switch_glow(frame, now)
        renderer = pet.comfort.renderer(pet.renderer)
        opening = pet.controller.ambience.umbrella if pet.weather_visible() else 0.0
        caps_fn = _pipeline_symbol("pet_capabilities", pet_capabilities)
        if pet.hand_fan.lift and pet.weather_visible() and caps_fn(pet, assets_root=self.assets_dir).supports_hand_fan:
            from hand_fan import render_fanning

            frame = _call_with_optional_kwargs(
                render_fanning,
                renderer,
                logical_w,
                pet.pose,
                pet.hand_fan,
                eff_dpr,
                optional_order=("lighting_profile",),
                speaking=speaking,
                offset_x=pet.world_x - pet.x(),
                lighting_profile=lighting_profile,
            )
            frame = self._maybe_apply_birthday_overlay(frame, skin_key="kimono")
            return self.apply_skin_switch_glow(frame, now)
        if opening <= 0.0:
            _pipeline_symbol("release_weather_art", release_weather_art)(renderer)
            render_kwargs: dict[str, Any] = {"lighting_profile": lighting_profile}
            if quant_px > 0.0:
                render_kwargs["quant_px"] = quant_px
            if max_pw is not None:
                render_kwargs["max_phys_width"] = max_pw
            frame = _call_with_optional_kwargs(
                renderer.render,
                logical_w,
                pet.pose,
                win_dpr,
                speaking,
                pet.world_x - pet.x(),
                optional_order=("max_phys_width", "lighting_profile", "quant_px"),
                **render_kwargs,
            )
            frame = self._maybe_apply_birthday_overlay(frame, skin_key="kimono")
            return self.apply_skin_switch_glow(frame, now)
        shelter_fn = _pipeline_symbol("render_sheltered", render_sheltered)
        frame = _call_with_optional_kwargs(
            shelter_fn,
            renderer,
            logical_w,
            pet.pose,
            opening,
            eff_dpr,
            optional_order=("lighting_profile",),
            speaking=speaking,
            offset_x=0.0 if opening else pet.world_x - pet.x(),
            lighting_profile=lighting_profile,
        )
        frame = self._maybe_apply_birthday_overlay(frame, skin_key="kimono")
        return self.apply_skin_switch_glow(frame, now)

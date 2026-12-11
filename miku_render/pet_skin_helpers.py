# -*- coding: utf-8 -*-
"""桌宠皮肤管线无状态辅助函数、资源统一回收与控制器换肤协调逻辑。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import dataclasses
import math
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Any

from companion import ACTION_LABELS, IDLE_CHOREOGRAPHY
from settings_store import SKINS
from shelter_arm import release_weather_art
from skin_manifest import (
    auto_mode_announce_hint,
    get_skin_spec,
    is_skin_available,
    load_skin_manifest,
    normalize_skin_pref,
    pet_capabilities,
    pet_skin_key,
    resolve_skin_for_hour,
)

if TYPE_CHECKING:
    from miku_core.contracts import ControllerProtocol


DEFAULT_MAX_PHYS_WIDTH = 512
DEFAULT_DPR_THRESHOLD_WIDTH = 340
_VISEME_SMOOTH_TAU_SEC = 0.040
SKIN_SWITCH_GLOW_SECONDS = 0.35


def _pipeline_symbol(name: str, default: Any) -> Any:
    """优先解析 ``pet_skin_pipeline`` 模块当前绑定符号，保证单测 ``patch`` 穿透。"""
    mod = sys.modules.get("pet_skin_pipeline")
    if mod is None:
        return default
    return mod.__dict__.get(name, default)


def _call_optional(obj: Any, name: str, *args: Any, **kwargs: Any) -> bool:
    """安全调用对象上的可选方法；对象为空或方法不存在时静默返回 False。"""
    if obj is None:
        return False
    fn = getattr(obj, name, None)
    if callable(fn):
        fn(*args, **kwargs)
        return True
    return False


def _pet_controller(pet: Any) -> Any:
    return getattr(pet, "controller", None)


def _pet_pipeline(pet: Any) -> Any:
    return getattr(pet, "skin_pipeline", None)


def _pet_pajama_renderer(pet: Any) -> Any:
    return getattr(pet, "pajama_renderer", None)


def _pet_base_renderer(pet: Any) -> Any:
    return getattr(pet, "base_renderer", None)


def _pet_skin_base_renderer(pet: Any) -> Any:
    return getattr(pet, "skin_base_renderer", None)


def _pet_is_visible(pet: Any, *, default: bool = False) -> bool:
    fn = getattr(pet, "isVisible", None)
    return bool(fn()) if callable(fn) else default


def _ctrl_pet(controller: Any) -> Any:
    return getattr(controller, "pet", None)


def _ctrl_active_mode(controller: Any) -> str:
    return str(getattr(controller, "active_mode", "normal")) if controller is not None else "normal"


def _ctrl_closing(controller: Any) -> bool:
    return bool(getattr(controller, "closing", False)) if controller is not None else False


def _ctrl_qq_monitor(controller: Any) -> Any:
    return getattr(controller, "qq_monitor", None) if controller is not None else None


def _wall_month(wall: Any, default: int | None = None) -> int | None:
    if wall is not None and hasattr(wall, "month"):
        return wall.month
    return default


def _clear_pet_comfort_cache(pet: Any) -> bool:
    if pet is None or not hasattr(pet, "comfort"):
        return False
    return _call_optional(pet.comfort, "clear_costume_cache")


def effective_render_dpr(
    logical_width: int,
    window_dpr: float,
    *,
    max_phys_width: int = DEFAULT_MAX_PHYS_WIDTH,
    threshold_width: int = DEFAULT_DPR_THRESHOLD_WIDTH,
) -> float:
    """大尺寸（> threshold_width）高 DPI 下将离屏缓冲物理宽封顶至 max_phys_width。"""
    try:
        dpr = float(window_dpr)
    except (TypeError, ValueError):
        dpr = 1.0
    if not math.isfinite(dpr) or dpr <= 0.0:
        dpr = 1.0
    width = max(1, int(logical_width))
    cap = max(64, int(max_phys_width))
    thresh = max(0, int(threshold_width))
    if width > thresh and width * dpr > cap:
        return max(1.0, min(dpr, cap / float(width)))
    return dpr


def _has_real_callable(obj: Any, name: str) -> bool:
    """安全探测真实方法，排除裸 unittest.mock.Mock 的任意属性自动生成。"""
    if obj is None:
        return False
    if callable(getattr(type(obj), name, None)):
        return True
    try:
        inst_dict = vars(obj)
    except TypeError:
        return False
    if callable(inst_dict.get(name)):
        return True
    mock_methods = inst_dict.get("_mock_methods")
    if mock_methods is not None and name in mock_methods:
        return True
    mock_children = inst_dict.get("_mock_children")
    if isinstance(mock_children, dict) and name in mock_children:
        child = mock_children[name]
        if getattr(child, "side_effect", None) is not None:
            return True
        try:
            child_dict = vars(child)
        except TypeError:
            return False
        rv = child_dict.get("_mock_return_value")
        if rv is not None and repr(rv) != "sentinel.DEFAULT":
            return True
    return False


def _set_pose_viseme(
    pet: Any,
    *,
    mouth_width: float,
    mouth_open: float | None = None,
    mouth_from_audio: bool | None = None,
) -> None:
    """将平滑后的准元音口型写回 ``pet.pose``（兼容不可变 dataclass 与可变桩对象）。"""
    pose: Any = getattr(pet, "pose", None)
    if pose is None:
        return
    if dataclasses.is_dataclass(pose):
        if isinstance(pose, type):
            return
        field_names = {field.name for field in dataclasses.fields(pose)}
        updates: dict[str, Any] = {}
        if "mouth_width" in field_names:
            updates["mouth_width"] = mouth_width
        if mouth_open is not None and "mouth_open" in field_names:
            updates["mouth_open"] = mouth_open
        if mouth_from_audio is not None and "mouth_from_audio" in field_names:
            updates["mouth_from_audio"] = bool(mouth_from_audio)
        if updates:
            pet.pose = dataclasses.replace(pose, **updates)
        return
    mutable_pose: Any = pose
    if hasattr(mutable_pose, "mouth_width"):
        mutable_pose.mouth_width = mouth_width
    if mouth_open is not None and hasattr(mutable_pose, "mouth_open"):
        mutable_pose.mouth_open = mouth_open
    if mouth_from_audio is not None and hasattr(mutable_pose, "mouth_from_audio"):
        mutable_pose.mouth_from_audio = bool(mouth_from_audio)


def _call_with_optional_kwargs(
    fn: Callable[..., Any],
    *args: Any,
    optional_order: Sequence[str] = (),
    **kwargs: Any,
) -> Any:
    """按优先级依次调用渲染函数，兼容不接受新增可选关键字参数的旧测试替身。"""
    cur = dict(kwargs)
    try:
        return fn(*args, **cur)
    except TypeError:
        for key in optional_order:
            if key in cur:
                cur.pop(key, None)
                try:
                    return fn(*args, **cur)
                except TypeError:
                    continue
        return fn(*args)


def release_skin_resources(
    pet: Any,
    *,
    release_all: bool = False,
    close_pajama: bool | None = None,
) -> dict[str, Any]:
    """统一资源回收入口：按需关闭睡衣视频流并清理天气/抱抱/节日贴图缓存与渲染缓冲池。"""
    summary: dict[str, Any] = {
        "pajama_clips": False,
        "beat_meter": False,
        "shelter_arm": False,
        "painted_day_hug": False,
        "painted_idle": False,
        "painted_idle_festival": False,
        "rig_buffers": 0,
        "swing_stage": False,
    }
    if pet is None:
        return summary

    controller = _pet_controller(pet)
    active_mode = _ctrl_active_mode(controller)
    closing = _ctrl_closing(controller)
    visible = _pet_is_visible(pet, default=False)

    get_spec = _pipeline_symbol("get_skin_spec", get_skin_spec)
    skin_key_fn = _pipeline_symbol("pet_skin_key", pet_skin_key)
    should_close_pajama = (
        close_pajama
        if close_pajama is not None
        else (
            release_all
            or closing
            or get_spec(skin_key_fn(pet)).renderer_kind != "clip_skin"
            or not visible
            or active_mode not in ("normal", "sing")
        )
    )

    pajama_renderer = _pet_pajama_renderer(pet)
    if should_close_pajama and _call_optional(pajama_renderer, "close_clips"):
        summary["pajama_clips"] = True

    pipeline = _pet_pipeline(pet)
    if release_all or closing or not visible or active_mode != "sing":
        if pipeline is not None and pipeline.stop_beat_meter():
            summary["beat_meter"] = True

    renderer = pet.renderer if hasattr(pet, "renderer") else None
    if renderer is not None:
        _pipeline_symbol("release_weather_art", release_weather_art)(renderer)
    shelter_mod = sys.modules.get("shelter_arm")
    if shelter_mod is not None:
        shelter_mod.clear_cache(None if release_all else renderer)
        summary["shelter_arm"] = True

    day_hug_mod = sys.modules.get("painted_day_hug")
    if day_hug_mod is not None:
        day_hug_mod.clear_cache()
        summary["painted_day_hug"] = True

    idle_mod = sys.modules.get("painted_idle")
    if idle_mod is not None:
        idle_mod.close_archives()
        summary["painted_idle"] = True

    festival_mod = sys.modules.get("painted_idle_festival")
    if festival_mod is not None:
        festival_mod.clear_cache()
        summary["painted_idle_festival"] = True

    seen_rigs: set[int] = set()
    for rig_obj in (renderer, _pet_skin_base_renderer(pet), _pet_base_renderer(pet)):
        if rig_obj is None or id(rig_obj) in seen_rigs:
            continue
        seen_rigs.add(id(rig_obj))
        if _call_optional(rig_obj, "clear_buffers"):
            summary["rig_buffers"] += 1

    activity_renderer = pet.activity_renderer if hasattr(pet, "activity_renderer") else None
    if activity_renderer is not None and hasattr(activity_renderer, "_performances"):
        for stage in activity_renderer._performances.values():
            _call_optional(stage, "clear_buffers")

    if pipeline is not None:
        pj_focus = pipeline._pajama_focus_stage
        if pj_focus is not None and (release_all or closing or not visible or active_mode != "focus"):
            pj_focus.clear_buffers()
        pj_nap = pipeline._pajama_nap_stage
        if pj_nap is not None and (release_all or closing or not visible or active_mode != "sleep"):
            pj_nap.clear_buffers()
        pj_trans = pipeline._pajama_sleep_transition
        transition_kind = (
            controller.transition_kind
            if controller is not None and hasattr(controller, "transition_kind")
            else None
        )
        if pj_trans is not None and (release_all or closing or not visible or not transition_kind):
            pj_trans.clear_buffers()

    if (release_all or not visible or closing) and _call_optional(pet, "_close_swing_stage"):
        summary["swing_stage"] = True

    if release_all:
        if pipeline is not None and hasattr(pipeline, "_variant_rigs"):
            pipeline._variant_rigs.clear()
        props_mod = sys.modules.get("miku_render.focus_desk_props")
        if props_mod is not None:
            props_mod.clear_cache()
        _clear_pet_comfort_cache(pet)

    return summary


def is_motion_action_allowed_for_pet(
    pet: Any,
    action: str,
    *,
    assets_root: Path | str | None = None,
) -> bool:
    """按当前皮肤能力开关判断指定 motion_engine 动作（含四幕闲时编舞与抱抱 fufu）是否允许执行。"""
    caps = _pipeline_symbol("pet_capabilities", pet_capabilities)(pet, assets_root=assets_root)
    if action == "hug_fufu" and not caps.supports_fufu:
        return False
    if action in IDLE_CHOREOGRAPHY and not caps.supports_idle_choreography:
        return False
    return True


def sync_motion_preview_renderer(controller: Any) -> None:
    """将当前皮肤基座（如明制冬装/花间汉服）同步至动作预览窗口。"""
    if controller is None:
        return
    preview = controller.motion_preview if hasattr(controller, "motion_preview") else None
    pet = _ctrl_pet(controller)
    if preview is None or pet is None:
        return
    skin_base = _pet_skin_base_renderer(pet) or _pet_base_renderer(pet)
    if skin_base is None:
        return
    if not _call_optional(preview, "set_renderer", skin_base):
        stage = preview.stage if hasattr(preview, "stage") else None
        _call_optional(stage, "set_base_renderer", skin_base)


def action_picker_payload_for_skin(controller: Any) -> tuple[dict[str, str], bool, str | None]:
    """按皮肤清单 action_picker 配置返回当前皮肤动作字典、是否显示预览按钮以及提示语。"""
    pet = controller.pet
    assets_dir = _controller_assets_dir(controller)
    get_spec = _pipeline_symbol("get_skin_spec", get_skin_spec)
    skin_key_fn = _pipeline_symbol("pet_skin_key", pet_skin_key)
    spec = get_spec(skin_key_fn(pet, assets_root=assets_dir), assets_root=assets_dir)
    picker_cfg = spec.action_picker or {}
    source = picker_cfg.get("source", "motion_engine")
    show_preview = bool(picker_cfg.get("show_preview", source == "motion_engine"))
    hint = picker_cfg.get("hint")
    if source == "skin_actions":
        renderer = _pet_pajama_renderer(pet)
        if renderer is not None and hasattr(renderer, "available_actions") and callable(renderer.available_actions):
            avail_fn: Any = renderer.available_actions
            ready = {
                k: spec.actions[k].label
                for k in avail_fn()
                if k in spec.actions
            }
        else:
            ready = {k: act.label for k, act in spec.actions.items()}
        return ready, show_preview, hint
    caps = spec.capabilities
    filtered = {
        k: v
        for k, v in ACTION_LABELS.items()
        if (caps.supports_fufu or k != "hug_fufu")
        and (caps.supports_idle_choreography or k not in IDLE_CHOREOGRAPHY)
    }
    return filtered, show_preview, hint


def sync_action_picker_for_skin(controller: Any) -> None:
    """依据当前皮肤刷新「来个小动作」点播弹窗内容；动作签名未变时跳过重复重建。"""
    picker = controller.action_picker
    if picker is None:
        return
    payload_fn = _pipeline_symbol("action_picker_payload_for_skin", action_picker_payload_for_skin)
    actions, show_preview, hint = payload_fn(controller)
    sig = (tuple(actions.items()), bool(show_preview), hint)
    if hasattr(picker, "_miku_actions_sig") and picker._miku_actions_sig == sig:
        return
    picker.set_actions(actions, show_preview=show_preview, hint=hint)
    picker._miku_actions_sig = sig


def _resolve_available_skin_for_hour(
    hour: int,
    skin_pref: str,
    *,
    month: int | None,
    assets_dir: Path | None,
    manifest: Any,
) -> str:
    """带 only_available=True 调用时段/换季解析，兼容未接受新关键字参数的测试桩。"""
    resolver = _pipeline_symbol("resolve_skin_for_hour", resolve_skin_for_hour)
    return str(
        _call_with_optional_kwargs(
            resolver,
            hour,
            skin_pref,
            optional_order=("only_available",),
            month=month,
            assets_dir=assets_dir,
            manifest=manifest,
            only_available=True,
        )
    )


def apply_resolved_skin(controller: ControllerProtocol, target_skin: str) -> str:
    """将实际穿着皮肤同步到桌宠、头像、小播放器主题与动作点播面板。"""
    ctrl: Any = controller
    assets_dir = _controller_assets_dir(ctrl)
    resolved_target = target_skin
    manifest = _pipeline_symbol("load_skin_manifest", load_skin_manifest)(assets_dir)
    avail_fn = _pipeline_symbol("is_skin_available", is_skin_available)
    if target_skin == manifest.auto_mode.key or (
        target_skin != manifest.default_skin
        and not avail_fn(target_skin, assets_dir, manifest=manifest)
    ):
        local_now_fn = getattr(ctrl, "local_now", None)
        now_wall = local_now_fn() if callable(local_now_fn) else None
        hour = int(getattr(now_wall, "hour", 12)) if now_wall is not None else 12
        resolved_target = _resolve_available_skin_for_hour(
            hour,
            manifest.auto_mode.key,
            month=_wall_month(now_wall, None),
            assets_dir=assets_dir,
            manifest=manifest,
        )
    prev_skin = ctrl.pet.skin_key
    actual = ctrl.pet.set_skin(resolved_target)
    if actual != prev_skin:
        pipeline = _pet_pipeline(ctrl.pet)
        if pipeline is not None and (
            pipeline._skin_glow_started is None
            or pipeline._skin_glow_target != actual
        ):
            pipeline.trigger_skin_glow(actual)
    if hasattr(ctrl, "music"):
        ctrl.music.sync_player_theme()
    if hasattr(ctrl, "focus_mini_bar"):
        _call_optional(ctrl.focus_mini_bar, "set_theme", actual)
    ctrl.panel.set_avatar_pixmap(ctrl.pet.avatar_pixmap())
    if ctrl.action_picker is not None:
        ctrl._sync_action_picker()
    _pipeline_symbol("sync_motion_preview_renderer", sync_motion_preview_renderer)(ctrl)
    if hasattr(ctrl, "shell"):
        _call_optional(ctrl.shell, "sync_gift_menu_for_skin")
    if actual != prev_skin and ctrl.active_mode == "sing":
        ctrl.update_mode_controls()
        ctrl.pet.update()
    return actual


def _controller_assets_dir(controller: ControllerProtocol | Any) -> Path | None:
    ctrl_assets = getattr(controller, "assets_dir", None)
    if ctrl_assets is not None:
        return Path(ctrl_assets)
    pet = _ctrl_pet(controller)
    pipeline = _pet_pipeline(pet) if pet is not None else None
    if pipeline is not None and pipeline.assets_dir is not None:
        return Path(pipeline.assets_dir)
    return None


def sync_skin_schedule(controller: ControllerProtocol, wall: Any = None) -> str:
    """按时段与换季月份自动换装（11–2 月白天明制冬装、20:00–24:00 居家睡衣、3–10 月白天花间汉服）。"""
    ctrl: Any = controller
    assets_dir = _controller_assets_dir(ctrl)
    manifest = _pipeline_symbol("load_skin_manifest", load_skin_manifest)(assets_dir)
    auto_key = manifest.auto_mode.key
    pref = _pipeline_symbol("normalize_skin_pref", normalize_skin_pref)(
        ctrl.store.settings.get("skin", auto_key),
        assets_root=assets_dir,
    )
    now_wall = ctrl.local_now() if wall is None else wall
    if pref != auto_key:
        avail_fn = _pipeline_symbol("is_skin_available", is_skin_available)
        if pref != manifest.default_skin and not avail_fn(pref, assets_dir, manifest=manifest):
            desired = _resolve_available_skin_for_hour(
                now_wall.hour,
                auto_key,
                month=_wall_month(now_wall, None),
                assets_dir=assets_dir,
                manifest=manifest,
            )
            actual = ctrl._apply_resolved_skin(desired) if desired != ctrl.pet.skin_key else ctrl.pet.skin_key
            ctrl.store.settings["skin"] = actual
            if hasattr(ctrl, "skin_actions") and actual in ctrl.skin_actions:
                ctrl.skin_actions[actual].setChecked(True)
            return actual
        return ctrl.pet.skin_key
    desired = _resolve_available_skin_for_hour(
        now_wall.hour,
        auto_key,
        month=_wall_month(now_wall, None),
        assets_dir=assets_dir,
        manifest=manifest,
    )
    if desired != ctrl.pet.skin_key:
        return ctrl._apply_resolved_skin(desired)
    return ctrl.pet.skin_key


def set_controller_skin(
    controller: ControllerProtocol,
    skin_key: str,
    *,
    save: bool = True,
    announce: bool = True,
) -> str:
    """按皮肤清单切换装扮偏好，并同步菜单、下拉框与全部联动视图。"""
    ctrl: Any = controller
    assets_dir = _controller_assets_dir(ctrl)
    manifest = _pipeline_symbol("load_skin_manifest", load_skin_manifest)(assets_dir)
    auto_mode = manifest.auto_mode
    pref = _pipeline_symbol("normalize_skin_pref", normalize_skin_pref)(skin_key, assets_root=assets_dir)
    now_wall = ctrl.local_now()
    avail_fn = _pipeline_symbol("is_skin_available", is_skin_available)
    pref_unavailable = (
        pref != auto_mode.key
        and pref != manifest.default_skin
        and not avail_fn(pref, assets_dir, manifest=manifest)
    )
    resolved = _resolve_available_skin_for_hour(
        now_wall.hour,
        auto_mode.key if pref_unavailable else pref,
        month=_wall_month(now_wall, None),
        assets_dir=assets_dir,
        manifest=manifest,
    )
    actual = ctrl._apply_resolved_skin(resolved)
    if not save and not announce:
        # 冷启动首次装载默认/换季装扮不应叠加 0.35s 换肤闪光过渡
        pet = _ctrl_pet(ctrl)
        pipeline = _pet_pipeline(pet) if pet is not None else None
        if pipeline is not None and hasattr(pipeline, "_skin_glow_started"):
            pipeline._skin_glow_started = None
    fallback_missing = pref != auto_mode.key and actual != pref
    stored_pref = actual if fallback_missing else pref
    ctrl.store.settings["skin"] = stored_pref
    if save:
        ctrl.save_settings_safe()
    if hasattr(ctrl, "skin_actions") and stored_pref in ctrl.skin_actions:
        ctrl.skin_actions[stored_pref].setChecked(True)
    if hasattr(ctrl.panel, "skin_choice"):
        combo = ctrl.panel.skin_choice
        idx = combo.findData(stored_pref)
        if idx >= 0 and combo.currentIndex() != idx:
            prev = combo.blockSignals(True)
            try:
                combo.setCurrentIndex(idx)
            finally:
                combo.blockSignals(prev)
    if announce:
        get_spec = _pipeline_symbol("get_skin_spec", get_skin_spec)
        if fallback_missing:
            req_spec = get_spec(pref, assets_root=assets_dir)
            act_spec = get_spec(actual, assets_root=assets_dir)
            ctrl.panel.status.setText(
                f"未找到{req_spec.short_label}皮肤素材，已保持{act_spec.short_label}。"
            )
        elif stored_pref == auto_mode.key:
            hint_fn = _pipeline_symbol("auto_mode_announce_hint", auto_mode_announce_hint)
            hint = hint_fn(assets_dir, manifest=manifest)
            cur_label = SKINS.get(actual, get_spec(actual, assets_root=assets_dir).display_name)
            ctrl.panel.status.setText(
                f"已开启{auto_mode.short_label}（{hint}，当前：{cur_label}）♪"
            )
        else:
            cur_label = SKINS.get(actual, get_spec(actual, assets_root=assets_dir).display_name)
            ctrl.panel.status.setText(f"已切换装扮皮肤：{cur_label}♪")
    return actual

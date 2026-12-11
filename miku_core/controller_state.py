# -*- coding: utf-8 -*-
"""控制器运行期动态状态契约与默认初始化（纯标准库，严格零 PySide6 依赖）。

集中显式声明原先散落于 DesktopShell、ContextAwareness、SystemSensors、
SceneModeManager、MusicCoordinator 与 app_bootstrap 的 17 个非菜单运行期字段，
便于静态类型检查与单测 stub 构建，消除属性漏挂引发的 AttributeError。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from typing import TypedDict

    class SettingsDict(TypedDict, total=False):
        """持久化 settings.json 常用键值静态类型契约。"""

        skin: str
        size: int
        mode: str
        always_on_top: bool
        voice_enabled: bool
        voice_volume: int
        voice_provider: str
        ambient_mode: str
        ambient_volume: int
        ambient_mix: dict[str, int]
        ambient_presets: list[dict[str, Any]]
        focus_minutes: int
        short_break_minutes: int
        long_break_minutes: int
        focus_ambient: str
        focus_ambient_volume: int
        music_source: str
        sing_local_enabled: bool
        sing_local_url: str
        sing_local_dir: str
        sing_local_token: str
        daylight_lighting: bool
        ui_sfx_enabled: bool
        meeting_dnd_enabled: bool
        seasonal_auto: bool
        winter_hanfu_auto: bool
        user_addressing: str
        user_name: str
        position: list[int]


@dataclass(slots=True)
class ControllerRuntimeState:
    """控制器非菜单运行期状态字段清单（共 17 项）。"""

    meeting_dnd_active: bool = False
    meeting_dnd_kind: str = ""
    meeting_dnd_monitor: object = None
    focus_ambient_popover: object = None
    focus_desk_tier: int = 0
    _pending_followup_card_id: str = ""
    asr_manager: object = None
    codex_dialog: object = None
    weekly_letter_dialog: object = None
    _companion_in_focus: bool = False
    _sensor_polled_once: bool = False
    mini_pause_until: float = 0.0
    mini_refresh_at: float = 0.0
    switch_from_focus_to_song: bool = False
    qq_observing: bool = False
    data_dir_fallback: bool = False
    tray: object = None

    def to_dict(self) -> dict[str, object]:
        """导出字段字典快照（供测试与诊断使用）。"""
        return asdict(self)


CONTROLLER_RUNTIME_STATE_FIELDS: tuple[str, ...] = tuple(
    field.name for field in fields(ControllerRuntimeState)
)


def init_controller_runtime_state(
    controller: object,
    state: ControllerRuntimeState | None = None,
) -> ControllerRuntimeState:
    """幂等初始化控制器上的全部运行期状态字段，绝不覆写已存在的非空值或类级 property。"""
    defaults = state if state is not None else ControllerRuntimeState()
    cls = type(controller)
    for field_info in fields(defaults):
        name = field_info.name
        default_val = getattr(defaults, name)
        if isinstance(getattr(cls, name, None), property):
            continue
        if hasattr(controller, name):
            existing = getattr(controller, name)
            if existing is not None:
                continue
            if default_val is None:
                continue
        setattr(controller, name, default_val)
    return defaults


def make_stub_controller_state(**overrides: object) -> SimpleNamespace:
    """构造预填充全部 17 个运行期默认字段的测试替身对象，并应用 overrides 覆盖项。"""
    data = ControllerRuntimeState().to_dict()
    data.update(overrides)
    return SimpleNamespace(**data)


def controller_settings(controller: object) -> dict[str, Any]:
    """安全提取控制器的 ``store.settings`` 字典；缺失 store 或 settings 时返回空字典。"""
    if controller is None:
        return {}
    store = getattr(controller, "store", None)
    if store is None:
        return {}
    settings = getattr(store, "settings", None)
    return settings if isinstance(settings, dict) else {}


__all__ = (
    "CONTROLLER_RUNTIME_STATE_FIELDS",
    "ControllerRuntimeState",
    "SettingsDict",
    "controller_settings",
    "init_controller_runtime_state",
    "make_stub_controller_state",
)

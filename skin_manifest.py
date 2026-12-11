"""声明式皮肤清单加载与能力查询模块（纯标准库，零 PySide6 / pajama_skin 依赖）。

所有皮肤元数据、时段换装规则、能力开关、礼物目录、动作点播与 UI 主题键均由
``assets/skin_manifest.json`` 统一声明；当外部清单缺失或损坏时自动回退至内置同步兜底表。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import sys


MANIFEST_FILENAME = "skin_manifest.json"

_CAPABILITY_KEYS = (
    "supports_edge_dock",
    "supports_edge_swing",
    "supports_window_sitting",
    "supports_weather_props",
    "supports_hand_fan",
    "supports_fufu",
    "supports_idle_choreography",
    "supports_festival_costume",
    "supports_dirty_pose_skip",
)

# 与 assets/skin_manifest.json 严格同步的内置兜底表：即使外部 JSON 缺失或损坏也能 100% 正常工作。
_FALLBACK_MANIFEST_DATA: dict[str, object] = {
    "schema_version": 2,
    "default_skin": "kimono",
    "auto_mode": {
        "key": "auto",
        "label": "按时段自动（冬装/睡衣）",
        "short_label": "按时段自动换装",
        "announce_hint": "11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣",
    },
    "skins": [
        {
            "key": "kimono",
            "display_name": "花间汉服",
            "short_label": "花间汉服",
            "aliases": ["hanfu"],
            "renderer_kind": "puppet_rig",
            "asset_root": None,
            "required_base_frames": [],
            "ui_theme_key": "kimono",
            "schedule_hours": None,
            "schedule_priority": 0,
            "capabilities": {
                "supports_edge_dock": True,
                "supports_edge_swing": True,
                "supports_window_sitting": True,
                "supports_weather_props": True,
                "supports_hand_fan": True,
                "supports_fufu": True,
                "supports_idle_choreography": True,
                "supports_festival_costume": True,
                "supports_dirty_pose_skip": True,
            },
            "gift_catalog": {
                "gift_candy": "草莓糖",
                "gift_daifuku": "抹茶大福",
                "gift_leek": "小葱玩偶",
            },
            "gift_reaction": {
                "mode": "comfort_pose",
                "eat_action": None,
                "non_eat_gifts": ["gift_leek", "gift_red_envelope"],
            },
            "action_picker": {
                "source": "motion_engine",
                "show_preview": True,
                "hint": None,
            },
            "chat_switch_gesture": "hop",
            "music_actions": [],
            "actions": {},
        },
        {
            "key": "winter_hanfu",
            "display_name": "明制冬装",
            "short_label": "明制冬装",
            "aliases": ["winter", "winter_ming"],
            "renderer_kind": "puppet_variant",
            "asset_root": "skins/winter_hanfu",
            "required_base_frames": [],
            "required_files": ["body.webp"],
            "optional_files": {
                "head_open": "head_open.webp",
                "left_hair": "left_hair.webp",
                "right_hair": "right_hair.webp",
                "left_foot": "left_foot.webp",
                "right_foot": "right_foot.webp",
                "bare_body": "bare_body.webp",
                "bare_body_right": "bare_body_right.webp",
                "hug_folded_sleeve": "hug_folded_sleeve.webp",
                "sleep_sleeves": "sleep_sleeves.webp",
                "head_accessory": "head_accessory.webp",
                "reader_image": "reader_winter.webp",
            },
            "fabric_dye_hex": "#a9c5d1",
            "ui_theme_key": "kimono",
            "schedule_hours": None,
            "schedule_months": [11, 12, 1, 2],
            "schedule_priority": 5,
            "capabilities": {
                "supports_edge_dock": True,
                "supports_edge_swing": False,
                "supports_window_sitting": True,
                "supports_weather_props": True,
                "supports_hand_fan": False,
                "supports_fufu": False,
                "supports_idle_choreography": False,
                "supports_festival_costume": True,
                "supports_dirty_pose_skip": True,
            },
            "gift_catalog": {
                "gift_candy": "草莓糖",
                "gift_daifuku": "抹茶大福",
                "gift_leek": "小葱玩偶",
            },
            "gift_reaction": {
                "mode": "comfort_pose",
                "eat_action": None,
                "non_eat_gifts": ["gift_leek", "gift_red_envelope"],
            },
            "action_picker": {
                "source": "motion_engine",
                "show_preview": True,
                "hint": None,
            },
            "chat_switch_gesture": "hop",
            "music_actions": [],
            "actions": {},
        },
        {
            "key": "pajama",
            "display_name": "居家睡衣（MV 联动）",
            "short_label": "居家睡衣",
            "aliases": [],
            "renderer_kind": "clip_skin",
            "asset_root": "skins/pajama",
            "required_base_frames": ["idle_open", "idle_blink", "idle_talk", "idle_happy"],
            "ui_theme_key": "pajama",
            "schedule_hours": [20, 24],
            "schedule_priority": 10,
            "capabilities": {
                "supports_edge_dock": True,
                "supports_edge_swing": False,
                "supports_window_sitting": True,
                "supports_weather_props": False,
                "supports_hand_fan": False,
                "supports_fufu": False,
                "supports_idle_choreography": False,
                "supports_festival_costume": False,
                "supports_dirty_pose_skip": False,
            },
            "gift_catalog": {
                "gift_rice": "大米饭",
            },
            "gift_reaction": {
                "mode": "clip_action",
                "eat_action": "mv_eating",
                "non_eat_gifts": ["gift_leek", "gift_red_envelope"],
            },
            "action_picker": {
                "source": "skin_actions",
                "show_preview": False,
                "hint": "居家睡衣 MV 联动专属动作，点选后桌宠立即循环演绎（支持自动轮换）。",
            },
            "chat_switch_gesture": None,
            "music_actions": ["mv_singing", "mv_dj"],
            "actions": {
                "mv_gaming": {
                    "label": "打游戏",
                    "folder": "gaming",
                    "fps": 3.2,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [-3.5, -1.0, 1.0],
                },
                "mv_boxing": {
                    "label": "打拳击",
                    "folder": "boxing",
                    "fps": 4.8,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [6.0, 1.0, 1.0],
                },
                "mv_singing": {
                    "label": "拿麦唱歌",
                    "folder": "singing",
                    "fps": 4.2,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [-1.5, 0.0, 1.0],
                },
                "mv_eating": {
                    "label": "干饭时间",
                    "folder": "eating",
                    "fps": 3.4,
                    "duration": 8.0,
                    "weight": 3,
                    "calibration": [-2.5, -2.0, 0.98],
                },
                "mv_dj": {
                    "label": "打 DJ 搓盘",
                    "folder": "dj",
                    "fps": 5.2,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [-2.0, -1.0, 1.02],
                },
                "mv_tambourine": {
                    "label": "摇铃鼓",
                    "folder": "tambourine",
                    "fps": 5.0,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [4.0, 0.0, 1.0],
                },
                "mv_maracas": {
                    "label": "摇双沙锤",
                    "folder": "maracas",
                    "fps": 5.2,
                    "duration": 9.0,
                    "weight": 4,
                    "calibration": [-3.0, 1.0, 1.0],
                },
                "mv_baseball": {
                    "label": "挥棒球棍",
                    "folder": "baseball",
                    "fps": 5.0,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [3.5, 1.0, 1.0],
                },
                "mv_pet_cat": {
                    "label": "怀抱撸黑猫",
                    "folder": "pet_cat",
                    "fps": 4.0,
                    "duration": 8.0,
                    "weight": 4,
                    "calibration": [11.0, -11.2, 0.97],
                },
            },
        },
    ],
}


@dataclass(frozen=True)
class SkinAutoMode:
    """按时段自动换装模式的展示文案与键名配置。"""

    key: str = "auto"
    label: str = "按时段自动（冬装/睡衣）"
    short_label: str = "按时段自动换装"
    announce_hint: str = "11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣"


@dataclass(frozen=True)
class SkinCapabilities:
    """单套皮肤支持的交互、边缘停靠、天气道具与渲染优化能力集合。"""

    supports_edge_dock: bool = True
    supports_edge_swing: bool = True
    supports_window_sitting: bool = True
    supports_weather_props: bool = True
    supports_hand_fan: bool = True
    supports_fufu: bool = True
    supports_idle_choreography: bool = True
    supports_festival_costume: bool = True
    supports_dirty_pose_skip: bool = True


@dataclass(frozen=True)
class SkinActionSpec:
    """单套皮肤声明的专属动作规格（含流式帧率、默认时长、抽选权重与校准偏移）。"""

    key: str
    label: str
    folder: str
    fps: float = 4.0
    duration: float = 8.0
    weight: int = 4
    calibration: tuple[float, float, float] = (0.0, 0.0, 1.0)


@dataclass(frozen=True)
class SkinSpec:
    """单套皮肤的完整声明式规格。"""

    key: str
    display_name: str
    short_label: str
    aliases: tuple[str, ...] = ()
    renderer_kind: str = "puppet_rig"
    asset_root: str | None = None
    required_base_frames: tuple[str, ...] = ()
    required_files: tuple[str, ...] = ()
    optional_files: dict[str, str] = field(default_factory=dict)
    fabric_dye_hex: str = ""
    ui_theme_key: str = "kimono"
    schedule_hours: tuple[int, int] | None = None
    schedule_months: tuple[int, ...] | None = None
    schedule_priority: int = 0
    capabilities: SkinCapabilities = field(default_factory=SkinCapabilities)
    gift_catalog: dict[str, str] = field(default_factory=dict)
    gift_reaction: dict[str, object] | None = None
    action_picker: dict[str, object] = field(default_factory=dict)
    chat_switch_gesture: str | None = None
    music_actions: tuple[str, ...] = ()
    actions: dict[str, SkinActionSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class SkinManifest:
    """全量皮肤清单根对象。"""

    schema_version: int
    default_skin: str
    auto_mode: SkinAutoMode
    skins: dict[str, SkinSpec]
    aliases: dict[str, str]
    source_path: Path | None = None


_DEFAULT_MANIFEST: SkinManifest | None = None
_MANIFEST_CACHE: dict[tuple[str, tuple[int, int] | None], SkinManifest] = {}


def _default_assets_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "assets"
    return Path(__file__).resolve().parent / "assets"


def _normalize_assets_root(assets_root: Path | str | None) -> Path:
    root = _default_assets_root() if assets_root is None else Path(assets_root)
    try:
        return root.resolve()
    except OSError:
        return root


def _parse_schedule_hours(raw: object) -> tuple[int, int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    start, end = raw
    if isinstance(start, bool) or isinstance(end, bool):
        return None
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    if not (0 <= start <= 24 and 0 <= end <= 24):
        return None
    return (start, end)


def _parse_schedule_months(raw: object) -> tuple[int, ...] | None:
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    months: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            continue
        if 1 <= item <= 12 and item not in months:
            months.append(item)
    return tuple(months) if months else None


def _parse_calibration(raw: object) -> tuple[float, float, float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return (0.0, 0.0, 1.0)
    try:
        dx, dy, sc = float(raw[0]), float(raw[1]), float(raw[2])
    except (TypeError, ValueError):
        return (0.0, 0.0, 1.0)
    return (dx, dy, sc)


def _parse_capabilities(raw: object, *, renderer_kind: str) -> SkinCapabilities:
    default_flag = renderer_kind in ("puppet_rig", "puppet_variant")
    data = raw if isinstance(raw, dict) else {}
    kwargs = {}
    for cap_key in _CAPABILITY_KEYS:
        val = data.get(cap_key, default_flag)
        kwargs[cap_key] = bool(val) if isinstance(val, bool) else default_flag
    return SkinCapabilities(**kwargs)


def _parse_actions(raw: object) -> dict[str, SkinActionSpec]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, SkinActionSpec] = {}
    for act_key, item in raw.items():
        if not isinstance(act_key, str) or not act_key.strip() or not isinstance(item, dict):
            continue
        label = str(item.get("label") or act_key).strip()
        folder = str(item.get("folder") or act_key).strip()
        try:
            fps = float(item.get("fps", 4.0))
        except (TypeError, ValueError):
            fps = 4.0
        try:
            duration = float(item.get("duration", 8.0))
        except (TypeError, ValueError):
            duration = 8.0
        raw_weight = item.get("weight", 4)
        try:
            weight = int(raw_weight) if not isinstance(raw_weight, bool) else 4
        except (TypeError, ValueError):
            weight = 4
        calibration = _parse_calibration(item.get("calibration"))
        result[act_key] = SkinActionSpec(
            key=act_key,
            label=label,
            folder=folder,
            fps=fps,
            duration=duration,
            weight=weight,
            calibration=calibration,
        )
    return result


def _parse_gift_reaction(raw: object) -> dict[str, object] | None:
    if not isinstance(raw, dict):
        return None
    mode = str(raw.get("mode") or "").strip() or "comfort_pose"
    eat_raw = raw.get("eat_action")
    eat_action = str(eat_raw).strip() if isinstance(eat_raw, str) and eat_raw.strip() else None
    non_eat_raw = raw.get("non_eat_gifts")
    non_eat = (
        tuple(str(x).strip() for x in non_eat_raw if isinstance(x, str) and x.strip())
        if isinstance(non_eat_raw, (list, tuple))
        else ()
    )
    return {
        "mode": mode,
        "eat_action": eat_action,
        "non_eat_gifts": non_eat,
    }


def _parse_action_picker(raw: object, *, renderer_kind: str, has_actions: bool) -> dict[str, object]:
    data = raw if isinstance(raw, dict) else {}
    default_source = "skin_actions" if has_actions else "motion_engine"
    source = str(data.get("source") or default_source).strip() or default_source
    raw_preview = data.get("show_preview")
    show_preview = bool(raw_preview) if isinstance(raw_preview, bool) else (source == "motion_engine")
    raw_hint = data.get("hint")
    hint = str(raw_hint) if isinstance(raw_hint, str) and raw_hint else None
    return {
        "source": source,
        "show_preview": show_preview,
        "hint": hint,
    }


def _parse_manifest_data(data: dict[str, object], *, source_path: Path | None) -> SkinManifest:
    fallback_auto = _FALLBACK_MANIFEST_DATA["auto_mode"]
    raw_auto = data.get("auto_mode") if isinstance(data.get("auto_mode"), dict) else {}
    auto_mode = SkinAutoMode(
        key=str(raw_auto.get("key") or fallback_auto["key"]).strip().lower() or "auto",
        label=str(raw_auto.get("label") or fallback_auto["label"]),
        short_label=str(raw_auto.get("short_label") or fallback_auto["short_label"]),
        announce_hint=str(raw_auto.get("announce_hint") or fallback_auto["announce_hint"]),
    )

    raw_skins = data.get("skins")
    if not isinstance(raw_skins, list) or not raw_skins:
        raise ValueError("skin_manifest 缺少有效的 skins 列表")

    skins: dict[str, SkinSpec] = {}
    aliases: dict[str, str] = {}
    for entry in raw_skins:
        if not isinstance(entry, dict):
            continue
        raw_key = entry.get("key")
        if not isinstance(raw_key, str) or not raw_key.strip():
            continue
        key = raw_key.strip().lower()
        display_name = str(entry.get("display_name") or key).strip()
        short_label = str(entry.get("short_label") or display_name).strip()
        raw_aliases = entry.get("aliases")
        alias_tuple = (
            tuple(
                a.strip().lower()
                for a in raw_aliases
                if isinstance(a, str) and a.strip()
            )
            if isinstance(raw_aliases, (list, tuple))
            else ()
        )
        renderer_kind = str(entry.get("renderer_kind") or "puppet_rig").strip() or "puppet_rig"
        raw_asset_root = entry.get("asset_root")
        asset_root = str(raw_asset_root).strip() if isinstance(raw_asset_root, str) and raw_asset_root.strip() else None
        raw_frames = entry.get("required_base_frames")
        required_base_frames = (
            tuple(f.strip() for f in raw_frames if isinstance(f, str) and f.strip())
            if isinstance(raw_frames, (list, tuple))
            else ()
        )
        raw_req_files = entry.get("required_files")
        required_files = (
            tuple(f.strip() for f in raw_req_files if isinstance(f, str) and f.strip())
            if isinstance(raw_req_files, (list, tuple))
            else ()
        )
        raw_opt_files = entry.get("optional_files")
        optional_files = (
            {
                str(ok).strip(): str(ov).strip()
                for ok, ov in raw_opt_files.items()
                if isinstance(ok, str) and ok.strip() and isinstance(ov, str) and ov.strip()
            }
            if isinstance(raw_opt_files, dict)
            else {}
        )
        raw_dye = entry.get("fabric_dye_hex")
        fabric_dye_hex = raw_dye.strip() if isinstance(raw_dye, str) and raw_dye.strip() else ""
        raw_theme = entry.get("ui_theme_key")
        ui_theme_key = (
            raw_theme.strip().lower()
            if isinstance(raw_theme, str) and raw_theme.strip()
            else (key if key in ("kimono", "pajama") else "kimono")
        )
        schedule_hours = _parse_schedule_hours(entry.get("schedule_hours"))
        schedule_months = _parse_schedule_months(entry.get("schedule_months"))
        raw_priority = entry.get("schedule_priority", 0)
        try:
            schedule_priority = int(raw_priority) if not isinstance(raw_priority, bool) else 0
        except (TypeError, ValueError):
            schedule_priority = 0

        capabilities = _parse_capabilities(entry.get("capabilities"), renderer_kind=renderer_kind)
        raw_gifts = entry.get("gift_catalog")
        gift_catalog = (
            {
                str(gk).strip(): str(gv).strip()
                for gk, gv in raw_gifts.items()
                if isinstance(gk, str) and gk.strip() and isinstance(gv, str) and gv.strip()
            }
            if isinstance(raw_gifts, dict)
            else {}
        )
        gift_reaction = _parse_gift_reaction(entry.get("gift_reaction"))
        actions = _parse_actions(entry.get("actions"))
        action_picker = _parse_action_picker(
            entry.get("action_picker"),
            renderer_kind=renderer_kind,
            has_actions=bool(actions),
        )
        raw_gesture = entry.get("chat_switch_gesture")
        chat_switch_gesture = (
            raw_gesture.strip()
            if isinstance(raw_gesture, str) and raw_gesture.strip()
            else None
        )
        raw_music = entry.get("music_actions")
        music_actions = (
            tuple(m.strip() for m in raw_music if isinstance(m, str) and m.strip())
            if isinstance(raw_music, (list, tuple))
            else ()
        )

        spec = SkinSpec(
            key=key,
            display_name=display_name,
            short_label=short_label,
            aliases=alias_tuple,
            renderer_kind=renderer_kind,
            asset_root=asset_root,
            required_base_frames=required_base_frames,
            required_files=required_files,
            optional_files=optional_files,
            fabric_dye_hex=fabric_dye_hex,
            ui_theme_key=ui_theme_key,
            schedule_hours=schedule_hours,
            schedule_months=schedule_months,
            schedule_priority=schedule_priority,
            capabilities=capabilities,
            gift_catalog=gift_catalog,
            gift_reaction=gift_reaction,
            action_picker=action_picker,
            chat_switch_gesture=chat_switch_gesture,
            music_actions=music_actions,
            actions=actions,
        )
        skins[key] = spec
        for alias in alias_tuple:
            if alias and alias not in skins and alias != auto_mode.key:
                aliases[alias] = key

    if not skins:
        raise ValueError("skin_manifest 未解析出任何皮肤")

    raw_default = data.get("default_skin")
    default_skin = raw_default.strip().lower() if isinstance(raw_default, str) and raw_default.strip() else ""
    default_skin = aliases.get(default_skin, default_skin)
    if default_skin not in skins:
        default_skin = next(iter(skins))

    raw_schema = data.get("schema_version", 1)
    try:
        schema_version = int(raw_schema) if not isinstance(raw_schema, bool) else 1
    except (TypeError, ValueError):
        schema_version = 1

    return SkinManifest(
        schema_version=schema_version,
        default_skin=default_skin,
        auto_mode=auto_mode,
        skins=skins,
        aliases=aliases,
        source_path=source_path,
    )


def clear_skin_manifest_cache() -> None:
    """清空皮肤清单内存缓存（主要用于单元测试或热更新验证）。"""
    global _DEFAULT_MANIFEST
    _DEFAULT_MANIFEST = None
    _MANIFEST_CACHE.clear()


def load_skin_manifest(assets_root: Path | str | None = None) -> SkinManifest:
    """读取并缓存皮肤清单；文件缺失或损坏时自动回退至内置同步清单。"""
    global _DEFAULT_MANIFEST
    if assets_root is None and _DEFAULT_MANIFEST is not None:
        return _DEFAULT_MANIFEST

    root = _normalize_assets_root(assets_root)
    manifest_path = root / MANIFEST_FILENAME
    file_sig: tuple[int, int] | None = None
    try:
        st = manifest_path.stat()
        file_sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        file_sig = None

    cache_key = (str(root), file_sig)
    cached = _MANIFEST_CACHE.get(cache_key)
    if cached is not None:
        if assets_root is None:
            _DEFAULT_MANIFEST = cached
        return cached

    manifest: SkinManifest | None = None
    if file_sig is not None:
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                manifest = _parse_manifest_data(raw, source_path=manifest_path)
        except (OSError, ValueError, TypeError):
            manifest = None

    if manifest is None:
        manifest = _parse_manifest_data(_FALLBACK_MANIFEST_DATA, source_path=None)

    _MANIFEST_CACHE[cache_key] = manifest
    if assets_root is None:
        _DEFAULT_MANIFEST = manifest
    return manifest


def get_skin_spec(skin_key: str, *, assets_root: Path | str | None = None) -> SkinSpec:
    """按皮肤键（支持别名）查询 SkinSpec；未命中时优雅回退至清单默认皮肤。"""
    manifest = load_skin_manifest(assets_root)
    if isinstance(skin_key, str):
        direct = manifest.skins.get(skin_key)
        if direct is not None:
            return direct
        cleaned = skin_key.strip().lower()
        resolved = manifest.aliases.get(cleaned, cleaned)
        spec = manifest.skins.get(resolved)
        if spec is not None:
            return spec
    return manifest.skins[manifest.default_skin]


def get_skin_capabilities(skin_key: str, *, assets_root: Path | str | None = None) -> SkinCapabilities:
    """查询指定皮肤的能力开关集合。"""
    return get_skin_spec(skin_key, assets_root=assets_root).capabilities


def pet_skin_key(pet, *, assets_root: Path | str | None = None) -> str:
    """从真实 Pet 或轻量 SimpleNamespace 测试桩统一解析当前生效皮肤键。"""
    manifest = load_skin_manifest(assets_root)
    default_key = manifest.default_skin
    if pet is None:
        return default_key

    raw_key = getattr(pet, "skin_key", None)
    has_is_pajama = hasattr(pet, "is_pajama")
    is_pajama_flag = bool(getattr(pet, "is_pajama", False)) if has_is_pajama else None

    if isinstance(raw_key, str) and raw_key.strip():
        cleaned = raw_key.strip().lower()
        resolved = manifest.aliases.get(cleaned, cleaned)
        if resolved == "pajama":
            if (
                has_is_pajama
                and not is_pajama_flag
                and hasattr(pet, "pajama_renderer")
                and getattr(pet, "pajama_renderer", None) is None
            ):
                return default_key
            return "pajama"
        if resolved == default_key and is_pajama_flag:
            return "pajama"
        return resolved

    if is_pajama_flag:
        return "pajama"
    return default_key


def pet_capabilities(pet, *, assets_root: Path | str | None = None) -> SkinCapabilities:
    """查询桌宠当前穿着皮肤对应的能力开关集合。"""
    return get_skin_capabilities(pet_skin_key(pet, assets_root=assets_root), assets_root=assets_root)


def normalize_skin_pref(raw: object, *, assets_root: Path | str | None = None) -> str:
    """归一化装扮偏好：支持别名映射（如 hanfu -> kimono），非法值统一回退 auto。"""
    manifest = load_skin_manifest(assets_root)
    auto_key = manifest.auto_mode.key
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned == auto_key:
            return auto_key
        resolved = manifest.aliases.get(cleaned, cleaned)
        if resolved in manifest.skins:
            return resolved
    return auto_key


def _file_non_empty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def is_skin_available(
    skin_key: str,
    assets_dir: Path | str | None = None,
    *,
    manifest: SkinManifest | None = None,
) -> bool:
    """检查指定皮肤所需的核心资产文件是否齐全且非空，缺素材时静默返回 False。"""
    if not isinstance(skin_key, str) or not skin_key.strip():
        return False
    root = _normalize_assets_root(assets_dir)
    m = manifest if manifest is not None else load_skin_manifest(root)
    cleaned = skin_key.strip().lower()
    resolved = m.aliases.get(cleaned, cleaned)
    spec = m.skins.get(resolved)
    if spec is None:
        return False
    if spec.renderer_kind == "puppet_rig":
        return True
    if not spec.asset_root:
        return False
    skin_dir = root / spec.asset_root
    if spec.renderer_kind == "puppet_variant":
        req_files = spec.required_files or ("body.webp",)
        return all(_file_non_empty(skin_dir / rel) for rel in req_files)
    if spec.renderer_kind == "clip_skin":
        if spec.required_files and not all(_file_non_empty(skin_dir / rel) for rel in spec.required_files):
            return False
        if spec.required_base_frames:
            base_dir = skin_dir / "base"
            for name in spec.required_base_frames:
                candidates = (
                    (base_dir / name, skin_dir / name)
                    if "." in name
                    else (
                        base_dir / f"{name}.webp",
                        base_dir / f"{name}.png",
                        skin_dir / f"{name}.webp",
                        skin_dir / f"{name}.png",
                    )
                )
                if not any(_file_non_empty(c) for c in candidates):
                    return False
        return True
    return True


def build_skins_dict(
    *,
    assets_root: Path | str | None = None,
    only_available: bool = False,
) -> dict[str, str]:
    """构建下拉框/菜单/配置校验通用的 SKINS 映射（auto 在首位，其后按清单顺序展开）。"""
    manifest = load_skin_manifest(assets_root)
    result = {manifest.auto_mode.key: manifest.auto_mode.label}
    for key, spec in manifest.skins.items():
        if only_available and not is_skin_available(key, assets_root, manifest=manifest):
            continue
        result[key] = spec.display_name
    return result


def available_skins_dict(
    assets_root: Path | str | None = None,
    manifest: SkinManifest | None = None,
) -> dict[str, str]:
    """构建仅包含当前真实可用皮肤的展示映射，并按可用装扮动态适配 auto 模式标签。"""
    m = manifest if manifest is not None else load_skin_manifest(assets_root)
    avail_specs = [
        (key, spec)
        for key, spec in m.skins.items()
        if is_skin_available(key, assets_root, manifest=m)
    ]
    avail_keys = {key for key, _ in avail_specs}
    has_pajama = "pajama" in avail_keys
    has_winter = "winter_hanfu" in avail_keys
    result: dict[str, str] = {}
    if has_pajama:
        result[m.auto_mode.key] = m.auto_mode.label
    elif has_winter:
        result[m.auto_mode.key] = "按季节自动（冬装/汉服）"
    elif len(avail_specs) > 1:
        result[m.auto_mode.key] = m.auto_mode.label
    for key, spec in avail_specs:
        result[key] = spec.display_name
    return result


def auto_mode_announce_hint(
    assets_root: Path | str | None = None,
    manifest: SkinManifest | None = None,
) -> str:
    """按皮肤资产实际可用性返回自动换装状态提示语。"""
    m = manifest if manifest is not None else load_skin_manifest(assets_root)
    if is_skin_available("pajama", assets_root, manifest=m):
        return m.auto_mode.announce_hint
    return "11–2 月明制冬装、3–10 月花间汉服"


def skin_choice_tooltip(
    assets_root: Path | str | None = None,
    manifest: SkinManifest | None = None,
) -> str:
    """按睡衣等皮肤资产实际可用性返回装扮皮肤下拉框悬浮提示。"""
    m = manifest if manifest is not None else load_skin_manifest(assets_root)
    if is_skin_available("pajama", assets_root, manifest=m):
        return "按时段自动：11–2 月白天明制冬装、3–10 月白天花间汉服、20:00–24:00 居家睡衣；也可手动指定装扮。"
    return "按季节自动：11–2 月明制冬装、3–10 月花间汉服；也可手动指定装扮。"


def _hour_in_schedule(hour: int, hours: tuple[int, int]) -> bool:
    start, end = hours
    if start == end:
        return False
    h = int(hour) % 24
    if start < end:
        return start <= h < end
    # 跨午夜区间，例如 [22, 6] 表示 22:00–24:00 与 00:00–06:00
    return h >= start or h < end


def resolve_skin_for_hour(
    hour: int,
    skin_pref: object = "auto",
    *,
    assets_root: Path | str | None = None,
    assets_dir: Path | str | None = None,
    manifest: SkinManifest | None = None,
    month: int | None = None,
    only_available: bool = False,
) -> str:
    """根据本地小时、可选月份与装扮偏好解析实际皮肤键（支持普通/跨午夜时段、换季月份与优先级）。"""
    effective_assets = assets_dir if assets_dir is not None else assets_root
    m = manifest if manifest is not None else load_skin_manifest(effective_assets)
    auto_key = m.auto_mode.key
    pref = auto_key
    if isinstance(skin_pref, str):
        cleaned = skin_pref.strip().lower()
        if cleaned == auto_key:
            pref = auto_key
        else:
            resolved_pref = m.aliases.get(cleaned, cleaned)
            if resolved_pref in m.skins:
                pref = resolved_pref
    if pref != auto_key:
        return pref

    norm_month: int | None = None
    if month is not None and not isinstance(month, bool):
        try:
            mv = int(month)
            if 1 <= mv <= 12:
                norm_month = mv
        except (TypeError, ValueError):
            norm_month = None

    matched: list[SkinSpec] = []
    for spec in m.skins.values():
        has_hours = spec.schedule_hours is not None
        has_months = spec.schedule_months is not None
        if not has_hours and not has_months:
            continue
        if has_hours and not _hour_in_schedule(hour, spec.schedule_hours):
            continue
        if has_months:
            if norm_month is None or norm_month not in spec.schedule_months:
                continue
        if spec.renderer_kind == "puppet_variant" and not is_skin_available(
            spec.key, effective_assets, manifest=m
        ):
            continue
        if (
            spec.renderer_kind == "clip_skin"
            and (only_available or assets_dir is not None)
            and not is_skin_available(spec.key, effective_assets, manifest=m)
        ):
            continue
        matched.append(spec)
    if matched:
        winner = max(matched, key=lambda s: s.schedule_priority)
        return winner.key
    return m.default_skin


def skin_gift_catalog(skin_key: str, *, assets_root: Path | str | None = None) -> dict[str, str]:
    """返回指定皮肤的常规投喂礼物目录副本。"""
    return dict(get_skin_spec(skin_key, assets_root=assets_root).gift_catalog)


def all_skin_gifts(*, assets_root: Path | str | None = None) -> dict[str, str]:
    """汇总清单中所有皮肤声明的常规礼物名称映射。"""
    manifest = load_skin_manifest(assets_root)
    merged: dict[str, str] = {}
    for spec in manifest.skins.values():
        merged.update(spec.gift_catalog)
    return merged


def is_gift_allowed_for_skin(
    skin_key: str,
    gift_kind: str,
    *,
    assets_root: Path | str | None = None,
) -> bool:
    """判断指定礼物是否允许在当前皮肤下投喂（其他皮肤专属常规礼物拒绝，节日/全局礼物放行）。"""
    if not isinstance(gift_kind, str) or not gift_kind:
        return False
    manifest = load_skin_manifest(assets_root)
    spec = get_skin_spec(skin_key, assets_root=assets_root)
    if gift_kind in spec.gift_catalog:
        return True
    for other in manifest.skins.values():
        if other.key != spec.key and gift_kind in other.gift_catalog:
            return False
    return True


def skin_ui_theme_key(pet_or_key, *, assets_root: Path | str | None = None) -> str:
    """解析桌宠对象或皮肤键对应的 UI 悬浮窗主题键（兼容 SimpleNamespace 测试桩）。"""
    if pet_or_key is None:
        manifest = load_skin_manifest(assets_root)
        return manifest.skins[manifest.default_skin].ui_theme_key
    if isinstance(pet_or_key, str):
        return get_skin_spec(pet_or_key, assets_root=assets_root).ui_theme_key
    key = pet_skin_key(pet_or_key, assets_root=assets_root)
    return get_skin_spec(key, assets_root=assets_root).ui_theme_key

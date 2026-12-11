# -*- coding: utf-8 -*-
"""数据驱动的年度专属纪念日注册表与资产就绪探针（纯标准库，零 PySide6 依赖）。

所有纪念日（如 8 月 31 日初音未来生日、3 月 9 日 39 Day）均通过声明式元数据注册；
声明了 ``requires_assets`` 的纪念日在素材尚未就绪前自动判定为未激活，确保全链路 100% 静默零占位，
待素材补齐放入对应资产目录后即可零改代码自动生效。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
import sys


@dataclass(frozen=True)
class SpecialDaySpec:
    """单个年度纪念日的声明式规格。"""

    key: str
    month: int
    day: int
    title: str
    label: str
    greeting_category: str = ""
    fx_key: str = ""
    requires_assets: tuple[str, ...] = ()
    default_enabled: bool = True


SPECIAL_DAYS: tuple[SpecialDaySpec, ...] = (
    SpecialDaySpec(
        key="miku_birthday",
        month=8,
        day=31,
        title="初音未来生日",
        label="初音未来生日",
        greeting_category="birthday_greeting",
        fx_key="birthday",
        requires_assets=(),
        default_enabled=True,
    ),
    SpecialDaySpec(
        key="miku_39_day",
        month=3,
        day=9,
        title="39 Day",
        label="39 Day（Miku 感谢日）",
        greeting_category="miku_39_day_greeting",
        fx_key="miku_39_day",
        requires_assets=("special-days/39_day/manifest.json",),
        default_enabled=True,
    ),
)

SPECIAL_DAYS_BY_KEY: dict[str, SpecialDaySpec] = {spec.key: spec for spec in SPECIAL_DAYS}


def _default_assets_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "assets"
    return Path(__file__).resolve().parents[1] / "assets"


def _resolve_assets_root(assets_dir: Path | str | None) -> Path:
    return _default_assets_dir() if assets_dir is None else Path(assets_dir)


def get_special_day_spec(key: str) -> SpecialDaySpec | None:
    """按纪念日键查询已注册规格；未命中返回 None。"""
    if not isinstance(key, str):
        return None
    return SPECIAL_DAYS_BY_KEY.get(key.strip().lower())


def is_special_day_ready(
    spec: SpecialDaySpec | str,
    assets_dir: Path | str | None = None,
) -> bool:
    """校验纪念日是否已启用且全部声明的必需资产文件均存在且非空。"""
    resolved = get_special_day_spec(spec) if isinstance(spec, str) else spec
    if resolved is None or not isinstance(resolved, SpecialDaySpec):
        return False
    if not resolved.default_enabled:
        return False
    if not resolved.requires_assets:
        return True
    root = _resolve_assets_root(assets_dir)
    for rel in resolved.requires_assets:
        if not isinstance(rel, str) or not rel.strip():
            continue
        target = root / rel
        try:
            if not target.is_file() or target.stat().st_size <= 0:
                return False
        except OSError:
            return False
    return True


def list_active_special_days(*, assets_dir: Path | str | None = None) -> tuple[SpecialDaySpec, ...]:
    """返回当前资产环境下全部已就绪激活的纪念日规格元组。"""
    return tuple(spec for spec in SPECIAL_DAYS if is_special_day_ready(spec, assets_dir=assets_dir))


def special_day_for_date(
    wall: date | datetime | None,
    *,
    assets_dir: Path | str | None = None,
) -> SpecialDaySpec | None:
    """按本地日期与资产就绪状态返回当日激活的纪念日规格；无匹配或未就绪时返回 None。"""
    if wall is None:
        return None
    try:
        day_obj = wall.date() if isinstance(wall, datetime) else wall
        month, day = int(day_obj.month), int(day_obj.day)
    except (AttributeError, TypeError, ValueError):
        return None
    for spec in SPECIAL_DAYS:
        if spec.month == month and spec.day == day and is_special_day_ready(spec, assets_dir=assets_dir):
            return spec
    return None


__all__ = (
    "SPECIAL_DAYS",
    "SPECIAL_DAYS_BY_KEY",
    "SpecialDaySpec",
    "get_special_day_spec",
    "is_special_day_ready",
    "list_active_special_days",
    "special_day_for_date",
)

"""桌宠边缘停靠检测、边缘平滑滑行、任务栏/窗口标题栏坐姿与顶边秋千几何管理。"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import random

from PySide6.QtCore import QPoint, QPointF, QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from desktop_shell import primary_screen_area, safe_screen_area
from edge_autonomy import EdgeGlide, glide_duration, safe_return_position
from miku_core.contracts import controller_settings
from miku_core.runtime_log import log_exception_throttled
import native
import screen_edge
from seasonal import SHELTER_WEATHER
from seasonal_art import shelter_transform
from shelter_arm import release_weather_art
from skin_manifest import pet_capabilities
import window_sitting


@dataclass
class ParabolicEdgeGlide(EdgeGlide):
    """带柔和抛物线微抬弧度的边缘跳回/落位滑行，完全兼容 EdgeGlide 接口。"""

    arc_height: float = 0.0
    manual_land: bool = False

    def at(self, now):
        base = super().at(now)
        if self.arc_height <= 0.0:
            return base
        p = self.progress(now)
        lift = 4.0 * p * (1.0 - p) * self.arc_height
        return QPoint(base.x(), round(base.y() - lift))

    def velocity(self, now):
        base = super().velocity(now)
        if self.arc_height <= 0.0 or self.duration <= 1e-6:
            return base
        p = self.progress(now)
        dv_y = -4.0 * (1.0 - 2.0 * p) * self.arc_height / self.duration
        vy = max(-240.0, min(240.0, base.y() + dv_y))
        return QPointF(base.x(), vy)


def _parabolic_arc_height(origin: QPoint, target: QPoint) -> float:
    distance = math.hypot(target.x() - origin.x(), target.y() - origin.y())
    return min(56.0, max(24.0, distance * 0.14))


class PetEdgeManager:
    """集中管理 Pet 的屏幕边界约束、边缘停靠（坐任务栏/坐窗口/顶边秋千/侧边探头）与滑行过渡。"""

    WINDOW_SYNC_INTERVAL = 0.04
    WINDOW_OCCLUDE_INTERVAL = 0.16
    WINDOW_ZORDER_INTERVAL = 0.25
    WINDOW_SIT_VOICE_COOLDOWN = 10.0

    def __init__(self, pet, *, assets_dir: Path):
        self.pet = pet
        self.assets_dir = Path(assets_dir)
        self._window_watcher: window_sitting.WindowSitWatcher | None = None
        self._window_dirty = False
        self._window_zorder_dirty = False
        self._window_last_check = 0.0
        self._window_last_occlude_check = 0.0
        self._window_last_zorder_check = 0.0
        self._last_window_sit_voice_at = float("-inf")
        try:
            pet.destroyed.connect(self._stop_window_watcher)
        except Exception as exc:
            log_exception_throttled("pet_edge_state", "connect_destroyed", exc, context="绑定桌宠销毁信号清理监听失败")

    @staticmethod
    def _is_window_sit(edge) -> bool:
        return edge is not None and edge.kind == "sit" and bool(getattr(edge, "target_hwnd", 0))

    def _stop_pajama_if_active(self) -> None:
        pet = self.pet
        if pet.is_pajama:
            pet.stop_pajama_action(immediate=True)

    def _resolve_lighting_profile(self):
        pipeline = self.pet.skin_pipeline
        if pipeline is not None:
            try:
                return pipeline._resolve_lighting_profile(lamp_active=False)
            except Exception:
                return None
        return None

    def _peek_inset(self) -> float:
        return (
            screen_edge.PAJAMA_PEEK_INSET
            if self.pet.is_pajama
            else screen_edge.KIMONO_PEEK_INSET
        )

    def _maybe_play_window_sit_voice(self, now: float) -> None:
        c = self.pet.controller
        if c is None:
            return
        if now < self._last_window_sit_voice_at or (now - self._last_window_sit_voice_at) >= self.WINDOW_SIT_VOICE_COOLDOWN:
            self._last_window_sit_voice_at = now
            c.play_voice_event("window_sit")

    def _window_sitting_enabled(self) -> bool:
        return bool(controller_settings(self.pet.controller).get("window_sitting", True))

    def _own_window_handles(self) -> tuple[int, ...]:
        handles: list[int] = []
        controller = self.pet.controller
        own_fn = getattr(controller, "_own_handles", None) if controller is not None else None
        if not callable(own_fn) and controller is not None and controller.shell is not None:
            own_fn = getattr(controller.shell, "own_handles", None)
        if callable(own_fn):
            try:
                handles.extend(int(h) for h in own_fn() if h)
            except Exception as exc:
                log_exception_throttled("pet_edge_state", "own_handles", exc, context="收集桌宠自身窗口句柄失败")
        try:
            pet_hwnd = int(self.pet.winId())
            if pet_hwnd and pet_hwnd not in handles:
                handles.append(pet_hwnd)
        except (RuntimeError, ValueError, TypeError, AttributeError):
            pass
        return tuple(handles)

    def _topmost_overlay_handles(self) -> tuple[int, ...]:
        controller = self.pet.controller
        fn = getattr(controller, "_topmost_overlay_handles", None) if controller is not None else None
        if not callable(fn) and controller is not None and controller.shell is not None:
            fn = controller.shell.topmost_overlay_handles
        if callable(fn):
            try:
                return tuple(int(h) for h in fn() if h)
            except Exception:
                return ()
        return ()

    def _raise_pet_above_host_window(self, host_hwnd: int, *, force: bool = False) -> bool:
        pet = self.pet
        c = pet.controller
        if (
            not host_hwnd
            or c is None
            or c.closing
            or c.manual_hidden
            or c.speech_suppressed
            or not pet.isVisible()
            or (c.menu is not None and c.menu.isVisible())
        ):
            return False
        try:
            pet_hwnd = int(pet.winId())
        except Exception:
            return False
        return bool(
            native.raise_above_window(
                pet_hwnd,
                int(host_hwnd),
                self._topmost_overlay_handles(),
                force=force,
            )
        )

    def _on_window_sit_event(self, event_id: int = 0, _hwnd: int = 0):
        pet = self.pet
        c = pet.controller
        if c is None or c.closing or not self._is_window_sit(pet.edge):
            self._stop_window_watcher()
            return
        self._window_dirty = True
        if event_id in (window_sitting.EVENT_SYSTEM_FOREGROUND, window_sitting.EVENT_SYSTEM_MOVESIZEEND):
            self._window_zorder_dirty = True
        scheduler = pet.frame_scheduler
        if scheduler is not None:
            scheduler.note_activity()
            if pet.timer is not None and pet.isVisible():
                scheduler.boost(pet.timer)

    def _start_window_watcher(self, hwnd: int):
        target = int(hwnd or 0)
        if target == 0:
            self._stop_window_watcher()
            return
        if self._window_watcher is None:
            self._window_watcher = window_sitting.WindowSitWatcher(self._on_window_sit_event, target_hwnd=target)
        else:
            self._window_watcher.set_target(target)
        self._window_watcher.start(target)

    def _stop_window_watcher(self):
        watcher, self._window_watcher = self._window_watcher, None
        self._window_dirty = False
        self._window_zorder_dirty = False
        if watcher is not None:
            try:
                watcher.stop()
            except Exception as exc:
                log_exception_throttled("pet_edge_state", "stop_window_watcher", exc, context="停止标题栏窗口监听失败")

    @staticmethod
    def _screen_by_name(screens, screen_name: str, fallback_point: QPoint | None = None):
        if screen_name:
            target = screen_name.casefold()
            for screen in screens:
                if str(screen.name() or "").casefold() == target:
                    return screen
        if fallback_point is not None:
            hit = QApplication.screenAt(fallback_point)
            if hit is not None:
                return hit
        return QApplication.primaryScreen()

    def close_swing_stage(self):
        pet = self.pet
        stage, pet.swing_stage = pet.swing_stage, None
        if stage is not None and hasattr(stage, "close"):
            stage.close()

    def area(self) -> QRect:
        return safe_screen_area(self.pet)

    def saved_position(self) -> list[int]:
        """返回适合持久化到 settings.json 的安全落位，避免边缘探头/秋千/临时窗口坐姿或滑行途中重启后悬空。"""
        pet = self.pet
        if (pet.edge is not None or pet.edge_glide is not None) and pet.last_standing_pos is not None:
            return [int(pet.last_standing_pos.x()), int(pet.last_standing_pos.y())]
        area = pet.area()
        if self._is_window_sit(pet.edge):
            home = safe_return_position(
                area,
                pet.edge.return_pos,
                pet.width(),
                pet.height(),
                edge_kind="sit",
            )
            return [int(home.x()), int(home.y())]
        x = max(area.left(), min(pet.x(), area.right() - pet.width() + 1))
        y = max(area.top(), min(pet.y(), area.bottom() - pet.height() + 1))
        if pet.edge is not None and pet.edge.kind == "swing":
            y = area.bottom() - pet.height() + 1
        return [int(x), int(y)]

    def reset_position(self):
        pet = self.pet
        self._stop_window_watcher()
        pet.peek_out = None
        pet.edge = None
        pet.edge_glide = None
        self.close_swing_stage() if not hasattr(pet, "_close_swing_stage") else pet._close_swing_stage()
        pet.rendered = QImage()
        area = primary_screen_area()
        saved = pet.controller.store.settings.get("position")
        if isinstance(saved, list) and len(saved) == 2:
            pet.move(int(saved[0]), int(saved[1]))
        else:
            pet.move(area.right() - pet.width() - 70, area.bottom() - pet.height() + 1)
        pet.keep_on_screen(reset_motion=True)
        pet.last_standing_pos = QPoint(pet.pos())

    def keep_on_screen(self, reset_motion: bool = False):
        pet = self.pet
        if pet.edge is not None:
            screens = QApplication.screens()
            if self._is_window_sit(pet.edge):
                edge = pet.edge
                if self._window_sitting_enabled():
                    queried = window_sitting.query_window_sit_rect(edge.target_hwnd, screens)
                    if queried is not None:
                        win_rect, screen_name = queried
                        screen = self._screen_by_name(screens, screen_name, win_rect.center())
                        if screen is not None:
                            computed = window_sitting.compute_window_sit_position(
                                win_rect, edge.window_offset_x, pet.width(), screen.geometry(),
                            )
                            if computed is not None:
                                sit_pos, clamped_offset = computed
                                spot = window_sitting.sit_spot_rect(win_rect, sit_pos, pet.width())
                                occluded = window_sitting.is_sit_spot_occluded(
                                    edge.target_hwnd,
                                    spot,
                                    screens,
                                    own_pid=os.getpid(),
                                    excluded_hwnds=self._own_window_handles(),
                                )
                                if not occluded:
                                    edge.screen_name = screen_name
                                    edge.window_rect = QRect(win_rect)
                                    edge.window_offset_x = clamped_offset
                                    edge.target = sit_pos
                                    edge.origin = QPoint(sit_pos)
                                    pet.move(sit_pos)
                                    pet.world_x = float(pet.x())
                                    return
                # 窗口失效或设置关闭：清理监听并优雅释放回桌面安全站立位
                self._stop_window_watcher()
                home = safe_return_position(
                    pet.area(),
                    edge.return_pos or pet.last_standing_pos,
                    pet.width(),
                    pet.height(),
                    edge_kind="sit",
                )
                pet.edge = None
                pet._close_swing_stage()
                pet.rendered = QImage()
                pet.move(home)
                pet.update()
            else:
                screen = next((s for s in screens if s.name() == pet.edge.screen_name), None)
                if screen is not None:
                    kind = pet.edge.kind
                    geo, available = screen.geometry(), screen.availableGeometry()
                    bar = screen_edge.taskbar_rect(screen) if kind in ("sit", "swing") else QRect()
                    target = screen_edge.dock_target(kind, geo, available, pet.pos(), pet.width(), bar)
                    if kind == "swing":
                        area = screen_edge.swing_area(geo, available, bar)
                        valid = (
                            pet_capabilities(pet).supports_edge_swing
                            and area.width() >= pet.width()
                            and area.height() >= pet.height()
                            and screen_edge.exposed_top(screen, screens, target.x() + pet.width() // 2)
                        )
                    elif kind == "sit":
                        valid = not bar.isEmpty() and bar.bottom() >= geo.bottom() - 2
                    else:
                        valid = screen_edge.exposed_side(screen, screens, kind, pet.geometry().center().y())
                    if valid:
                        pet.edge.target = target
                        pet.move(pet.edge.target)
                        pet.world_x = float(pet.x())
                        pet.edge.origin = QPoint(pet.edge.target)
                        return
                pet.edge = None
                pet._close_swing_stage()
                pet.rendered = QImage()
                pet.update()
        area = pet.area()
        x = max(area.left(), min(pet.x(), area.right() - pet.width() + 1))
        y = max(area.top(), min(pet.y(), area.bottom() - pet.height() + 1))
        corrected = x != pet.x() or y != pet.y()
        if corrected:
            pet.move(x, y)
        pet.last_standing_pos = QPoint(pet.pos())
        if corrected or reset_motion:
            pet.world_x = float(pet.x())
            pet.velocity = 0.0
            pet.target_x = None
        elif pet.target_x is not None:
            pet.target_x = max(float(area.left()), min(pet.target_x, float(area.right() - pet.width() + 1)))

    def _try_dock_on_window(self, pointer: QPoint, now: float, screens) -> bool:
        """在未命中屏幕边缘/任务栏时尝试拖拽吸附至活动窗口标题栏（绝不由闲时自主调度调用）。"""
        pet = self.pet
        if not self._window_sitting_enabled() or not pet_capabilities(pet).supports_window_sitting:
            return False
        target = window_sitting.find_sit_target_at(
            pointer,
            pet.pos(),
            pet.width(),
            screens,
            own_pid=os.getpid(),
            excluded_hwnds=self._own_window_handles(),
        )
        if target is None:
            return False
        target_screen = self._screen_by_name(screens, target.screen_name, pointer)
        if target_screen is None:
            return False
        raw_offset_x = pet.pos().x() - target.rect.left()
        computed = window_sitting.compute_window_sit_position(
            target.rect, raw_offset_x, pet.width(), target_screen.geometry(),
        )
        if computed is None:
            return False
        sit_pos, offset_x = computed
        self._stop_pajama_if_active()
        pet.edge_glide = None
        home = QPoint(pet.last_standing_pos) if pet.last_standing_pos is not None else QPoint(pet.pos())
        pet.edge = screen_edge.EdgeDock(
            "sit",
            target.screen_name or target_screen.name(),
            QPoint(pet.pos()),
            sit_pos,
            now,
            auto=False,
            return_pos=home,
            stay_seconds=None,
            target_hwnd=target.hwnd,
            window_offset_x=offset_x,
            window_rect=QRect(target.rect),
        )
        pet.rendered = QImage()
        pet.peek_out = None
        pet.controller.ambience.umbrella_pose(pet.atmosphere, 0.0, False)
        pet.hand_fan.reset()
        release_weather_art(pet.renderer)
        pet.target_x, pet.velocity = None, 0.0
        pet.raise_()
        self._raise_pet_above_host_window(target.hwnd, force=True)
        self._start_window_watcher(target.hwnd)
        self._window_dirty = False
        self._window_zorder_dirty = False
        self._window_last_check = now
        self._window_last_occlude_check = now
        self._window_last_zorder_check = now
        pet.frame_scheduler.boost(pet.timer, now)
        self._maybe_play_window_sit_voice(now)
        return True

    def dock_at_release(self, pointer, now: float) -> bool:
        pet = self.pet
        if pet.controller.active_mode != "normal":
            return False
        caps = pet_capabilities(pet)
        if not caps.supports_edge_dock and not caps.supports_window_sitting:
            return False
        screen = QApplication.screenAt(pointer)
        if not screen:
            return False
        screens = QApplication.screens()
        bar = QRect()
        pointer_only = False
        kind = None
        if caps.supports_edge_dock:
            bar = screen_edge.taskbar_rect(screen)
            pointer_only = pet.drag_from_side_or_swing or pet.peek_out is not None
            kind = screen_edge.release_zone(
                screen, screens, pointer, pet.pos(), pet.width(), bar,
                pointer_only=pointer_only,
            )
            if kind == "swing" and not caps.supports_edge_swing:
                kind = None
        if kind is None:
            if not caps.supports_window_sitting:
                return False
            return self._try_dock_on_window(pointer, now, screens)
        self._stop_window_watcher()
        self._stop_pajama_if_active()
        origin = pet.pos()
        if kind == "swing":
            area = screen_edge.swing_area(screen.geometry(), screen.availableGeometry(), bar)
            x = screen_edge.swing_contact_x(
                screen.geometry(), area, pointer, origin, pet.width(), pointer_only=pointer_only,
            )
            if x is None:
                return False
            origin = QPoint(x - pet.width() // 2, origin.y())
        target = screen_edge.dock_target(
            kind, screen.geometry(), screen.availableGeometry(), origin, pet.width(), bar,
        )
        if kind == "swing":
            pet.move(target)
            pet.world_x = float(target.x())
        pet.edge_glide = None
        home = QPoint(pet.last_standing_pos) if pet.last_standing_pos is not None else QPoint(origin)
        stay = pet.controller.edge_schedule.stay_duration(kind, auto=False)
        pet.edge = screen_edge.EdgeDock(
            kind, screen.name(), pet.pos(), target, now,
            auto=False, return_pos=home, stay_seconds=stay,
        )
        pet.rendered = QImage()
        pet.peek_out = None
        pet.controller.ambience.umbrella_pose(pet.atmosphere, 0.0, False)
        pet.hand_fan.reset()
        release_weather_art(pet.renderer)
        if kind in ("left", "right"):
            pet.peek_cache = screen_edge.PeekCache()
            pet.frame_scheduler.boost(pet.timer, now)
        pet.target_x, pet.velocity = None, 0.0
        pet.raise_()
        if kind == "sit":
            pet.controller.schedule_taskbar_zorder_check()
        return True

    def begin_auto_edge(self, kind: str, target: QPoint, screen_name: str, now: float) -> bool:
        """以平滑滑行方式自主前往坐任务栏、顶边荡秋千或侧边探头。"""
        pet = self.pet
        caps = pet_capabilities(pet)
        if (
            pet.controller.active_mode != "normal"
            or not caps.supports_edge_dock
            or (kind == "swing" and not caps.supports_edge_swing)
            or pet.edge is not None
            or pet.edge_glide is not None
        ):
            return False
        self._stop_pajama_if_active()
        home = QPoint(pet.last_standing_pos) if pet.last_standing_pos is not None else QPoint(pet.pos())
        stay = pet.controller.edge_schedule.stay_duration(kind, auto=True)
        pet.target_x, pet.velocity = None, 0.0
        pet.peek_out = None
        pet.controller.ambience.umbrella_pose(pet.atmosphere, 0.0, False)
        pet.hand_fan.reset()
        release_weather_art(pet.renderer)
        origin = QPoint(pet.pos())
        duration = glide_duration(origin, target)
        pet.edge_glide = EdgeGlide(
            "approach", kind, screen_name, origin, QPoint(target), now, duration,
            return_pos=home, stay_seconds=stay,
        )
        pet.state = "happy"
        pet.until = max(pet.until, now + duration)
        pet.controller.edge_schedule.remember(kind)
        pet.controller.edge_schedule.started(now)
        pet.frame_scheduler.boost(pet.timer, now)
        return True

    def begin_edge_return(self, now: float, *, arc_height: float | None = None) -> bool:
        """从侧边探头、窗口坐姿、自动坐任务栏或自动荡秋千平滑自动回位到桌面站立位。"""
        pet = self.pet
        if pet.edge is None:
            return False
        edge = pet.edge
        from_window = self._is_window_sit(edge)
        self._stop_window_watcher()
        area = self.area()
        home = safe_return_position(
            area, edge.return_pos or pet.last_standing_pos, pet.width(), pet.height(), edge_kind=edge.kind,
        )
        origin = QPoint(pet.pos())
        if edge.kind in ("left", "right"):
            pet.peek_out = screen_edge.PeekUnfold(
                edge.kind, QPointF(256.0, 170.0), edge.painted_age, now, play=edge.play,
            )
            pet.peek_cache = screen_edge.PeekCache()
        pet.edge = None
        self.close_swing_stage()
        pet.rendered = QImage()
        duration = glide_duration(origin, home, minimum=0.55, maximum=0.95)
        lift = _parabolic_arc_height(origin, home) if (arc_height is None and from_window) else float(arc_height or 0.0)
        if lift > 0.0:
            pet.edge_glide = ParabolicEdgeGlide(
                "return", edge.kind, edge.screen_name, origin, home, now, duration,
                return_pos=home, arc_height=lift,
            )
        else:
            pet.edge_glide = EdgeGlide(
                "return", edge.kind, edge.screen_name, origin, home, now, duration, return_pos=home,
            )
        pet.target_x, pet.velocity = None, 0.0
        pet.state = "idle"
        pet.frame_scheduler.boost(pet.timer, now)
        return True

    def _release_window_sit(self, now: float) -> bool:
        """宿主窗口失效或被遮挡时触发轻盈抛物线跳回：同屏任务栏可见优先跳落任务栏，否则落回安全站立位。"""
        pet = self.pet
        edge = pet.edge
        if edge is None:
            self._stop_window_watcher()
            return False
        screens = QApplication.screens()
        origin = QPoint(pet.pos())
        screen = self._screen_by_name(screens, edge.screen_name, origin)
        can_land_taskbar = (
            screen is not None
            and pet.controller.active_mode == "normal"
            and pet_capabilities(pet).supports_edge_dock
            and not (pet.atmosphere in SHELTER_WEATHER and pet_capabilities(pet).supports_weather_props)
            and not pet.controller.paused
            and not pet.ambient_suppressed
            and not pet.controller.manual_hidden
            and not pet.controller.panel.isVisible()
            and not pet.bubble.isVisible()
            and not pet.controller.conversation_busy(now)
        )
        if can_land_taskbar:
            geo, available = screen.geometry(), screen.availableGeometry()
            bar = screen_edge.taskbar_rect(screen)
            if not bar.isEmpty() and bar.bottom() >= geo.bottom() - 2:
                self._stop_window_watcher()
                taskbar_target = screen_edge.dock_target("sit", geo, available, origin, pet.width(), bar)
                home = safe_return_position(
                    self.area(),
                    edge.return_pos or pet.last_standing_pos,
                    pet.width(),
                    pet.height(),
                    edge_kind="sit",
                )
                pet.edge = None
                self.close_swing_stage()
                pet.rendered = QImage()
                duration = glide_duration(origin, taskbar_target, minimum=0.45, maximum=0.85)
                pet.edge_glide = ParabolicEdgeGlide(
                    "approach",
                    "sit",
                    screen.name(),
                    origin,
                    taskbar_target,
                    now,
                    duration,
                    return_pos=home,
                    stay_seconds=None,
                    arc_height=_parabolic_arc_height(origin, taskbar_target),
                    manual_land=True,
                )
                pet.target_x, pet.velocity = None, 0.0
                pet.state = "idle"
                pet.frame_scheduler.boost(pet.timer, now)
                return True
        return self.begin_edge_return(now)

    def finish_edge_glide(self, now: float):
        pet = self.pet
        glide, pet.edge_glide = pet.edge_glide, None
        if glide is None:
            return
        pet.carry_velocity = QPointF()
        pet.move(glide.target)
        pet.world_x = float(pet.x())
        if glide.mode == "approach":
            screens = QApplication.screens()
            screen = next((s for s in screens if s.name() == glide.screen_name), None)
            caps = pet_capabilities(pet)
            if (
                screen is None
                or pet.controller.active_mode != "normal"
                or not caps.supports_edge_dock
                or (glide.edge_kind == "swing" and not caps.supports_edge_swing)
            ):
                self.keep_on_screen(reset_motion=True)
                return
            self._stop_pajama_if_active()
            auto_dock = not (isinstance(glide, ParabolicEdgeGlide) and glide.manual_land)
            pet.edge = screen_edge.EdgeDock(
                glide.edge_kind, glide.screen_name, QPoint(glide.target), QPoint(glide.target), now,
                auto=auto_dock, return_pos=glide.return_pos, stay_seconds=glide.stay_seconds,
            )
            pet.rendered = QImage()
            pet.state = "idle"
            if glide.edge_kind in ("left", "right"):
                pet.peek_cache = screen_edge.PeekCache()
            pet.raise_()
            if glide.edge_kind == "sit":
                pet.controller.schedule_taskbar_zorder_check()
            self.keep_on_screen()
            return
        pet.peek_out = None
        pet.last_standing_pos = QPoint(pet.pos())
        self.keep_on_screen(reset_motion=True)
        pet.state = "idle"
        pet.next_move = now + random.uniform(20, 40)
        pet.controller.edge_schedule.started(now)

    def cancel_edge_glide(self, *, snap_home: bool = False):
        pet = self.pet
        glide, pet.edge_glide = pet.edge_glide, None
        if glide is None:
            return
        pet.carry_velocity = QPointF()
        if snap_home:
            area = self.area()
            target = (
                glide.target
                if glide.mode == "return"
                else safe_return_position(
                    area, glide.return_pos or pet.last_standing_pos,
                    pet.width(), pet.height(), edge_kind=glide.edge_kind,
                )
            )
            pet.move(target)
            pet.world_x = float(pet.x())
            pet.peek_out = None
            self.keep_on_screen(reset_motion=True)

    def leave_edge(self, *, restore_standing: bool = True):
        pet = self.pet
        self._stop_window_watcher()
        pet.peek_out = None
        if pet.edge_glide is not None:
            self.cancel_edge_glide(snap_home=restore_standing)
        if pet.edge is not None:
            edge = pet.edge
            was_window_sit = self._is_window_sit(edge)
            pet.edge = None
            self.close_swing_stage()
            pet.rendered = QImage()
            if restore_standing:
                if edge.kind in ("swing", "left", "right") or was_window_sit:
                    area = self.area()
                    home = safe_return_position(
                        area,
                        edge.return_pos or pet.last_standing_pos,
                        pet.width(),
                        pet.height(),
                        edge_kind=edge.kind,
                    )
                    if edge.kind == "swing" and home.y() <= area.top() + 8:
                        home = QPoint(home.x(), max(area.top(), area.bottom() - pet.height() + 1))
                    pet.move(home)
                self.keep_on_screen(reset_motion=True)
            pet.update()

    def weather_visible(self) -> bool:
        pet = self.pet
        return (
            pet.controller.active_mode == "normal"
            and pet_capabilities(pet).supports_weather_props
            and pet.edge is None
            and pet.edge_glide is None
            and pet.peek_out is None
            and not pet.controller.paused
            and not pet.ambient_suppressed
        )

    def weather_contact(self, point):
        pet = self.pet
        opening = pet.controller.ambience.umbrella
        if opening and self.weather_visible():
            inverse, _ = shelter_transform(pet.width(), opening).inverted()
            return inverse.map(QPointF(point))
        return QPointF(point)

    def edge_contact(self, point):
        pet = self.pet
        if pet.peek_out is not None:
            _, transform = pet.peek_out.frame(pet.peek_out.painted_age)
            inverse, _ = transform.inverted()
            return screen_edge.local_point(pet.width(), inverse.map(screen_edge.rig_point(pet.width(), point)))
        if pet.edge is None:
            return pet.weather_contact(point)
        return screen_edge.standing_point(
            pet.edge.kind, pet.edge.painted_age, pet.width(), point, pet.edge.play,
            peek_inset=self._peek_inset(),
        )

    def bubble_head_anchor(self) -> QPoint:
        pet = self.pet
        if pet.peek_out is not None:
            return screen_edge.head_anchor(
                pet.peek_out.kind, pet.peek_out.painted_age, pet.width(), pet.peek_out,
                peek_inset=self._peek_inset(),
            )
        if pet.edge is None:
            return QPoint(pet.width() // 2, 15)
        return screen_edge.head_anchor(
            pet.edge.kind, pet.edge.painted_age, pet.width(),
            play=pet.edge.play, peek_inset=self._peek_inset(),
        )

    def draw_edge(self, now: float) -> QImage:
        pet = self.pet
        speaking = now < pet.controller.voice_until or (now < pet.talk_until and pet.bubble.isVisible())
        use_pajama = bool(pet.is_pajama and pet.pajama_renderer is not None)
        if pet.peek_out is not None:
            phase = pet.peek_out
            phase.painted_age = max(0.0, now - phase.since)
            if use_pajama:
                max_pw = 512 if pet.width() > 340 else None
                return pet.pajama_renderer.render_edge(
                    pet.width(), pet.pose, pet.devicePixelRatioF(),
                    phase.kind, phase.painted_age, speaking,
                    play=phase.play, unfolding=phase,
                    lighting_profile=self._resolve_lighting_profile(),
                    max_phys_width=max_pw,
                )
            return screen_edge.render_edge(
                pet.renderer, pet.width(), pet.pose, pet.devicePixelRatioF(),
                phase.kind, phase.painted_age, speaking,
                cache=pet.peek_cache, unfolding=phase,
                lighting_profile=self._resolve_lighting_profile(),
            )
        if pet.edge.kind == "swing":
            if not pet_capabilities(pet).supports_edge_swing:
                self.leave_edge(restore_standing=True)
                return pet.daily_frame(now)
            if pet.swing_stage is None:
                from swing_art import SwingPerformance
                pet.swing_stage = SwingPerformance(self.assets_dir, puppet=pet.renderer)
            return pet.swing_stage.render(
                pet.width(), pet.edge.painted_age, pet.devicePixelRatioF(),
                pose=pet.pose, speaking=speaking,
            )
        pet.edge.painted_age = max(0.0, now - pet.edge.since)
        if use_pajama:
            max_pw = 512 if pet.width() > 340 else None
            return pet.pajama_renderer.render_edge(
                pet.width(), pet.pose, pet.devicePixelRatioF(),
                pet.edge.kind, pet.edge.painted_age, speaking,
                play=pet.edge.play,
                lighting_profile=self._resolve_lighting_profile(),
                max_phys_width=max_pw,
            )
        return screen_edge.render_edge(
            pet.renderer, pet.width(), pet.pose, pet.devicePixelRatioF(),
            pet.edge.kind, pet.edge.painted_age, speaking, cache=pet.peek_cache, play=pet.edge.play,
            lighting_profile=self._resolve_lighting_profile(),
        )

    def _sync_window_sit_frame(self, edge, now: float, age: float) -> bool:
        """同步窗口坐姿目标矩形、遮挡状态与无焦点置顶；失效时触发抛物线跳回并返回 False。"""
        pet = self.pet
        if not self._window_sitting_enabled():
            self._release_window_sit(now)
            return False

        elapsed_sync = now - self._window_last_check
        need_sync = self._window_dirty or elapsed_sync < 0.0 or elapsed_sync >= self.WINDOW_SYNC_INTERVAL
        elapsed_occ = now - self._window_last_occlude_check
        need_occlude = (
            self._window_dirty
            or self._window_zorder_dirty
            or elapsed_occ < 0.0
            or elapsed_occ >= self.WINDOW_OCCLUDE_INTERVAL
        )
        elapsed_z = now - self._window_last_zorder_check
        need_zorder = self._window_zorder_dirty or elapsed_z < 0.0 or elapsed_z >= self.WINDOW_ZORDER_INTERVAL

        if need_sync or need_occlude:
            self._window_dirty = False
            self._window_last_check = now
            screens = QApplication.screens()
            queried = window_sitting.query_window_sit_rect(edge.target_hwnd, screens)
            if queried is None:
                self._release_window_sit(now)
                return False
            win_rect, screen_name = queried
            screen = self._screen_by_name(screens, screen_name, win_rect.center())
            if screen is None:
                self._release_window_sit(now)
                return False
            computed = window_sitting.compute_window_sit_position(
                win_rect, edge.window_offset_x, pet.width(), screen.geometry(),
            )
            if computed is None:
                self._release_window_sit(now)
                return False
            sit_pos, clamped_offset = computed
            if need_occlude:
                self._window_last_occlude_check = now
                spot = window_sitting.sit_spot_rect(win_rect, sit_pos, pet.width())
                if window_sitting.is_sit_spot_occluded(
                    edge.target_hwnd,
                    spot,
                    screens,
                    own_pid=os.getpid(),
                    excluded_hwnds=self._own_window_handles(),
                ):
                    self._release_window_sit(now)
                    return False
            moved = edge.window_rect is None or edge.window_rect != win_rect or edge.target != sit_pos
            edge.screen_name = screen_name or screen.name()
            edge.window_rect = QRect(win_rect)
            edge.window_offset_x = clamped_offset
            edge.target = sit_pos
            if age >= screen_edge.SETTLE_SECONDS:
                edge.origin = QPoint(sit_pos)
            if moved:
                pet.frame_scheduler.note_activity(now)

        if need_zorder:
            self._window_zorder_dirty = False
            self._window_last_zorder_check = now
            self._raise_pet_above_host_window(edge.target_hwnd, force=False)
        return True

    def step_edge_dock(self, now: float, dt: float) -> bool:
        """推进边缘停靠姿态一帧；若仍停靠并已处理本帧则返回 True，若转入滑行回位则返回 False。"""
        pet = self.pet
        edge = pet.edge
        if edge is None:
            return False
        if edge.kind == "swing" and not pet_capabilities(pet).supports_edge_swing:
            self.leave_edge(restore_standing=True)
            return False
        if pet.is_pajama and (
            pet.pajama_action is not None
            or pet.pajama_exit_action is not None
        ):
            self._stop_pajama_if_active()
        age = max(0.0, now - edge.since)
        if self._is_window_sit(edge):
            if not self._sync_window_sit_frame(edge, now, age):
                return False
        if edge.kind == "swing" and pet.isVisible() and not pet.controller.paused:
            edge.painted_age += dt
        if now > pet.until:
            pet.state = "idle"
        irritation = pet.touch_mood.level(now)
        gaze = pet.pointer_gaze(now)
        at_rest = (
            pet.controller.store.settings["idle_gestures"]
            and not pet.controller.paused
            and not pet.ambient_suppressed
            and pet.press is None
            and irritation < 0.02
            and not pet.comfort.kind
            and now >= pet.action_busy_until
        )
        can_count_stay = (
            edge.stay_seconds is not None
            and age >= screen_edge.PEEK_SECONDS
            and pet.isVisible()
            and not pet.controller.paused
            and not pet.ambient_suppressed
            and not pet.controller.manual_hidden
            and pet.press is None
            and not pet.dragging
            and irritation < 0.02
            and not pet.comfort.kind
            and now >= pet.action_busy_until
            and not pet.bubble.isVisible()
            and not pet.controller.panel.isVisible()
            and not pet.controller.menu.isVisible()
            and not pet.controller.conversation_busy(now)
            and pet.controller.agenda_windows.popup is None
            and pet.controller.festival_play.halloween.phase == "idle"
        )
        if can_count_stay:
            edge.rest_elapsed += dt
            if edge.rest_elapsed >= edge.stay_seconds and pet.begin_edge_return(now):
                return False
        playing = screen_edge.play_pulse(age) if at_rest and edge.kind != "swing" else 0.0
        edge.play += (playing - edge.play) * min(1.0, dt * 9.0)
        flowers = edge.kind == "sit" and pet.atmosphere in screen_edge.SEATED_FLOWERS
        if flowers and at_rest and now >= pet.look_until:
            gaze = screen_edge.flower_gaze(pet.controller.ambience.scene_phase(pet.atmosphere, pet.phase))
        previous_pose = pet.pose
        pet.update_gestures(dt, now, gaze, irritation, flowers and pet.atmosphere.startswith("breeze_"))
        pet.finish_action_tick()
        if self._is_window_sit(edge) and age >= screen_edge.SETTLE_SECONDS:
            cur = pet.pos()
            dx = edge.target.x() - cur.x()
            dy = edge.target.y() - cur.y()
            if abs(dx) <= 2 and abs(dy) <= 2:
                position = QPoint(edge.target)
            else:
                alpha = min(1.0, max(0.5, dt * 30.0))
                position = QPoint(cur.x() + round(dx * alpha), cur.y() + round(dy * alpha))
                pet.frame_scheduler.note_activity(now)
        else:
            position = edge.at(now)
        if pet.pos() != position:
            pet.move(position)
        pet.world_x = float(pet.x())
        if pet.isVisible():
            pet.rendered = pet.draw_edge(now)
            pet.place_bubble()
            pet.update()
        target_interval = pet.frame_scheduler.decide_edge_interval(
            pet, edge, now, previous_pose=previous_pose, irritation=irritation, flowers=flowers,
        )
        pet.frame_scheduler.apply(pet.timer, target_interval)
        return True

    def step_edge_glide(self, now: float, dt: float) -> bool:
        """推进边缘滑行过渡一帧；若本帧已由滑行分支消费则返回 True。"""
        pet = self.pet
        glide = pet.edge_glide
        if glide is None:
            return False
        caps = pet_capabilities(pet)
        sheltering_now = pet.atmosphere in SHELTER_WEATHER and caps.supports_weather_props
        unsupported_swing = glide.edge_kind == "swing" and not caps.supports_edge_swing
        abort_approach = (
            glide.mode == "approach"
            and (
                sheltering_now
                or unsupported_swing
                or not caps.supports_edge_dock
                or pet.controller.paused
                or pet.ambient_suppressed
                or pet.controller.manual_hidden
                or pet.controller.panel.isVisible()
                or pet.bubble.isVisible()
                or pet.controller.conversation_busy(now)
            )
        )
        if pet.press is not None or pet.dragging or abort_approach:
            pet.cancel_edge_glide(snap_home=abort_approach)
            return False
        position = glide.at(now)
        if pet.pos() != position:
            pet.move(position)
        pet.world_x = float(pet.x())
        pet.carry_velocity = glide.velocity(now)
        pet.velocity = 0.0
        if pet.peek_out is not None and now - pet.peek_out.since >= screen_edge.UNFOLD_SECONDS:
            pet.peek_out = None
        gaze = pet.pointer_gaze(now)
        pet.update_gestures(dt, now, gaze, pet.touch_mood.level(now), False)
        pet.finish_action_tick()
        if glide.finished(now):
            pet._finish_edge_glide(now)
        if pet.isVisible():
            if pet.edge is not None or pet.peek_out is not None:
                pet.rendered = pet.draw_edge(now)
            else:
                pet.rendered = pet.daily_frame(now)
            pet.place_bubble()
            pet.update()
        pet.frame_scheduler.boost(pet.timer, now)
        return True

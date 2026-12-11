"""系统托盘、单实例与数据路径助手、屏幕安全读取、桌面轻提示条与浮层绘制工具。"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import inspect
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, SupportsInt, cast

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QSystemTrayIcon, QWidget

import app_paths
from miku_core.contracts import controller_settings
from miku_core.runtime_log import log_exception_throttled
from miku_ui.lazy_panel import (
    attach_panel_shell_bindings,
    ensure_app_ui_theme_for_controller,
    panel_window_icon,
    peek_panel,
)
from skin_manifest import pet_skin_key
from solar_terms import TERM_NAMES

FALLBACK_SCREEN_RECT = QRect(0, 0, 1920, 1080)


def _is_closing(controller) -> bool:
    return bool(getattr(controller, "closing", False))


def _controller_pet(controller):
    return getattr(controller, "pet", None)


def _controller_scene_manager(controller):
    return getattr(controller, "scene_manager", None)


def _controller_engine(controller):
    return getattr(controller, "engine", None)


def _controller_local_now(controller):
    return getattr(controller, "local_now", None)


def _pet_work_mode(pet) -> bool:
    return bool(getattr(pet, "work_mode", False))


def _is_widget_visible(widget) -> bool:
    if widget is None:
        return False
    vis_fn = getattr(widget, "isVisible", None)
    return bool(vis_fn()) if callable(vis_fn) else False


def _active_ambient_popover(controller):
    pop = getattr(controller, "focus_ambient_popover", None)
    if pop is not None:
        return pop
    scene_mgr = _controller_scene_manager(controller)
    return getattr(scene_mgr, "focus_ambient_popover", None) if scene_mgr is not None else None


def _active_journal_worker(controller):
    tracker = getattr(controller, "journal_tracker", None)
    if tracker is None or getattr(tracker, "stopped", False):
        return None
    return getattr(tracker, "worker", None)


def _shell_or_ctrl_attr(shell, attr: str):
    direct = getattr(shell, attr, None)
    if direct is not None:
        return direct
    return getattr(shell.controller, attr, None)


def _set_panel_input_text(panel, text: str) -> None:
    if panel is not None and hasattr(panel, "input"):
        setter = getattr(panel.input, "setText", None)
        if callable(setter):
            setter(text)


def _connect_if_signal(sig, slot, *, log_key: str = "", log_context: str = "") -> None:
    if sig is None:
        return
    conn = getattr(sig, "connect", None)
    if not callable(conn):
        return
    if not log_key:
        conn(slot)
        return
    try:
        conn(slot)
    except Exception as exc:
        log_exception_throttled("desktop_shell", log_key, exc, context=log_context, interval=60.0)


def resolve_data_dir(preferred: Path) -> tuple[Path, bool]:
    """解析可写数据目录：优先调用 app_paths.resolve_data_dir，不可写时回退用户可写目录。"""
    if callable(app_paths.resolve_data_dir):
        typed_resolver = cast(Callable[[Path], tuple[Path, bool]], app_paths.resolve_data_dir)
        return typed_resolver(preferred)
    path = Path(preferred)
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".miku_write_test_{os.getpid()}"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return path, False
    except OSError:
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "MikuDesktop" / "data"
        base.mkdir(parents=True, exist_ok=True)
        return base, True


def write_startup_error_log(preferred_root: Path, text: str):
    """安全写入启动崩溃日志：优先 app_paths.write_startup_error_log，目标只读时自动回退临时目录。"""
    if callable(app_paths.write_startup_error_log):
        return app_paths.write_startup_error_log(preferred_root, text)
    candidates = (
        Path(preferred_root) / "data" / "startup-error.log",
        Path(tempfile.gettempdir()) / "MikuDesktop-startup-error.log",
    )
    for target in candidates:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            return target
        except OSError:
            continue
    return None


def instance_socket_name(data_dir: Path) -> str:
    """按归一化后的 data_dir 生成单实例本地套接字锁名，避免不同数据目录互相阻塞。"""
    try:
        key = str(Path(data_dir).resolve())
    except OSError:
        key = str(Path(data_dir))
    if os.name == "nt":
        key = key.lower()
    return "MikuDesktop-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def safe_screen_area(widget) -> QRect:
    """安全读取控件所在屏幕的可用工作区，多屏拔插或无屏环境下回退至默认 1080p 矩形。"""
    screen = QApplication.screenAt(widget.geometry().center()) or QApplication.primaryScreen()
    if screen is None:
        return QRect(FALLBACK_SCREEN_RECT)
    return screen.availableGeometry()


def primary_screen_area() -> QRect:
    """安全读取主屏幕可用工作区，无可用屏幕时返回回退矩形。"""
    primary = QApplication.primaryScreen()
    return primary.availableGeometry() if primary is not None else QRect(FALLBACK_SCREEN_RECT)


def acquire_single_instance(app, data_dir: Path, *, smoke_test: bool = False) -> tuple[QLocalServer | None, bool]:
    """每个数据目录维持单一陪伴实例；若已有实例运行则唤醒其面板并返回 (None, True)。"""
    server = QLocalServer(app)
    socket_name = instance_socket_name(data_dir)
    if not smoke_test:
        client = QLocalSocket()
        client.connectToServer(socket_name)
        if client.waitForConnected(350):
            client.write(b"show")
            client.waitForBytesWritten(350)
            return None, True
        QLocalServer.removeServer(socket_name)
        server.listen(socket_name)
    return server, False


def bind_single_instance_handler(server: QLocalServer, controller):
    """绑定第二实例唤醒请求到当前控制器的面板展示入口。"""
    def _new_connection():
        client = server.nextPendingConnection()
        if client:
            client.close()
            client.deleteLater()
        if not controller.closing:
            controller.open_panel()

    server.newConnection.connect(_new_connection)
    return _new_connection


class _WorkModeToast(QWidget):
    """桌面轻量非抢焦点透明胶囊提示条（用于工作穿透提示与专注完成鼓励）。"""

    def __init__(self, parent=None):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if hasattr(Qt.WindowType, "WindowTransparentForInput"):
            flags |= Qt.WindowType.WindowTransparentForInput
        super().__init__(parent, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("workModeToast")

        row = QHBoxLayout(self)
        row.setContentsMargins(15, 9, 15, 11)
        row.setSpacing(6)
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setStyleSheet("color: #235347; background: transparent; font-size: 12px; font-weight: 600;")
        row.addWidget(self.label)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)

    def show_message(self, text: str, anchor_widget=None, *, duration_ms: int = 3500):
        clean = str(text or "").strip()
        if not clean:
            return
        self.label.setText(clean)
        self.label.adjustSize()
        self.adjustSize()
        area = safe_screen_area(anchor_widget) if anchor_widget is not None else primary_screen_area()
        safe = area.adjusted(10, 10, -10, -10)
        w, h = self.width(), self.height()
        if anchor_widget is not None and anchor_widget.isVisible():
            pet_rect = anchor_widget.frameGeometry()
            x = pet_rect.center().x() - w // 2
            y = pet_rect.top() - h - 8
            if y < safe.top():
                y = pet_rect.bottom() + 8
        else:
            x = safe.right() - w - 12
            y = safe.bottom() - h - 18
        x = max(safe.left(), min(x, safe.right() - w + 1))
        y = max(safe.top(), min(y, safe.bottom() - h + 1))
        self.move(x, y)
        self.show()
        self.raise_()
        self.timer.start(max(400, int(duration_ms)))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(3.0, 2.0, self.width() - 6.0, self.height() - 6.0)
        radius = min(14.0, rect.height() / 2.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(36, 68, 58, 22))
        p.drawRoundedRect(rect.adjusted(-1.0, 1.5, 1.0, 2.5), radius + 1.0, radius + 1.0)
        p.setPen(QPen(QColor("#a8cbb9"), 1.0))
        p.setBrush(QColor(246, 252, 249, 238))
        p.drawRoundedRect(rect, radius, radius)
        p.end()


class _MemoryToastRelay(QObject):
    """将后台线程提取到的新记忆安全转发回 Qt 主线程展示 5 秒可撤回轻提示条。"""

    recorded = Signal(str, str)


class _CodexReloadRelay(QObject):
    """将后台线程完成的图鉴写入安全转发回 Qt 主线程刷新弹窗，杜绝后台线程触碰 QWidget。"""

    reload_requested = Signal()


class _TermCodexWatcher(QObject):
    """监听真实桌面节气题字牌展示事件，同步点亮节气卷（绝不触碰设置页预览）。"""

    def __init__(self, shell, parent=None):
        super().__init__(parent)
        self._shell = shell

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Show:
            key = str(getattr(watched, "key", "") or "")
            if key:
                self._shell.record_solar_term_if_live(key)
        return super().eventFilter(watched, event)


def sync_tray_dnd_menu(controller) -> None:
    """在系统托盘/右键菜单展开前检查定时免打扰是否到期并刷新倒计时菜单项。"""
    if controller is None or _is_closing(controller):
        return
    scene_mgr = _controller_scene_manager(controller)
    checker = getattr(scene_mgr, "check_temp_dnd_expiry", None) if scene_mgr is not None else None
    if callable(checker):
        checker()
    from miku_ui.paper_menu import sync_temp_dnd_menu
    sync_temp_dnd_menu(controller)


def create_system_tray(controller, menu, app_icon) -> QSystemTrayIcon:
    """创建并挂载系统托盘图标与菜单；支持惰性面板（已物化时立即绑定，未物化时留待首次物化补绑）。"""
    controller._app_icon = app_icon
    panel = peek_panel(controller)
    if panel is not None:
        attach_panel_shell_bindings(controller, panel)
    if menu is not None and hasattr(menu, "aboutToShow"):
        menu.aboutToShow.connect(lambda c=controller: ensure_app_ui_theme_for_controller(c))
        menu.aboutToShow.connect(lambda c=controller: sync_tray_dnd_menu(c))

    tray = QSystemTrayIcon(app_icon, controller)
    tray.setToolTip("Miku · 花间小憩\n双击聊天 · 右键设置")
    if menu is not None:
        tray.setContextMenu(menu)
    tray.activated.connect(
        lambda why: controller.open_chat() if why == QSystemTrayIcon.ActivationReason.DoubleClick else None
    )
    tray.show()
    controller.tray = tray
    return tray


def apply_controller_hotkeys(shell):
    """按当前设置重新注册全局快捷键，并刷新菜单标签、冲突提示与语音音量。"""
    c = shell.controller
    chat_spec = c.store.settings.get("chat_hotkey", "Ctrl+Alt+M")
    work_spec = c.store.settings.get("work_hotkey", "Ctrl+Alt+P")
    ptt_spec = c.store.settings.get("ptt_hotkey", "Alt+V")
    statuses = c.hotkey.reconfigure({
        "chat": (chat_spec, c.toggle_chat),
        "work": (work_spec, c.toggle_work_mode),
        "ptt": (
            ptt_spec,
            shell.start_ptt,
            lambda: shell.stop_ptt(cancel=False),
            lambda: shell.stop_ptt(cancel=True),
        ),
    })
    c.chat_action.setText(f"和她聊天\t{chat_spec}" if chat_spec else "和她聊天")
    c.work_action.setText(f"工作穿透模式\t{work_spec}" if work_spec else "工作穿透模式")
    pet = _controller_pet(c)
    if pet is not None and _pet_work_mode(pet):
        pet.update()
    chat_ok, chat_msg = statuses.get("chat", (True, ""))
    work_ok, work_msg = statuses.get("work", (True, ""))
    ptt_ok, ptt_msg = statuses.get("ptt", (True, ""))
    summary = f"聊天：{chat_msg}\n穿透：{work_msg}\n语音：{ptt_msg}"
    target_panel = peek_panel(c) or getattr(c, "_panel_sink", None)
    hk_info = getattr(target_panel, "hotkey_info", None) if target_panel is not None else None
    if hk_info is not None:
        hk_info.setText(summary)
        if not chat_ok or not work_ok or not ptt_ok:
            hk_info.setStyleSheet("color: #a24342; font-size: 12px;")
        else:
            hk_info.setStyleSheet("")
    current_vol = c.store.settings.get("volume", 65)
    if current_vol != getattr(c, "_last_voice_volume", current_vol):
        c.sync_voice_volume(current_vol)
    return statuses


def watch_controller_screen(controller, screen) -> None:
    """订阅新增/现有屏幕几何变化，避免拔插显示器后桌宠越界。"""
    if controller.closing or screen is None:
        return
    if not hasattr(controller, "_watched_screens"):
        controller._watched_screens = []
    if screen not in controller._watched_screens:
        controller._watched_screens.append(screen)
        screen.availableGeometryChanged.connect(controller.screen_geometry_changed)
        screen.geometryChanged.connect(controller.screen_geometry_changed)
    controller.screen_geometry_changed()


def unwatch_controller_screen(controller, screen=None) -> None:
    """显示器移除时清理 _watched_screens 失效引用，避免列表持续累积并重新约束桌宠位置。"""
    if screen is not None and hasattr(controller, "_watched_screens"):
        try:
            screen.availableGeometryChanged.disconnect(controller.screen_geometry_changed)
        except (RuntimeError, TypeError):
            pass
        try:
            screen.geometryChanged.disconnect(controller.screen_geometry_changed)
        except (RuntimeError, TypeError):
            pass
        controller._watched_screens = [s for s in controller._watched_screens if s is not screen]
    controller.screen_geometry_changed()


def disconnect_controller_screens(controller) -> None:
    """退出时安全解绑屏幕与应用信号，防止野回调。"""
    for signal, slot in (
        (controller.app.aboutToQuit, controller.shutdown),
        (controller.app.screenAdded, controller.watch_screen),
        (controller.app.screenRemoved, getattr(controller, "unwatch_screen", controller.screen_geometry_changed)),
    ):
        try:
            signal.disconnect(slot)
        except (RuntimeError, TypeError):
            pass
    for screen in getattr(controller, "_watched_screens", ()):
        try:
            screen.availableGeometryChanged.disconnect(controller.screen_geometry_changed)
        except (RuntimeError, TypeError):
            pass
        try:
            screen.geometryChanged.disconnect(controller.screen_geometry_changed)
        except (RuntimeError, TypeError):
            pass
    if hasattr(controller, "_watched_screens"):
        controller._watched_screens.clear()


def _native_window_handle_if_ready(window) -> int | None:
    """仅对可见或已创建原生句柄（WA_WState_Created）的窗口读取 winId，避免对隐藏窗强刷 HWND。"""
    if window is None:
        return None
    is_visible_fn = getattr(window, "isVisible", None)
    test_attr_fn = getattr(window, "testAttribute", None)
    if callable(is_visible_fn) and callable(test_attr_fn):
        if not is_visible_fn() and not test_attr_fn(Qt.WidgetAttribute.WA_WState_Created):
            return None
    win_id_fn = getattr(window, "winId", None)
    if not callable(win_id_fn):
        return None
    return int(cast(SupportsInt, win_id_fn()))


def collect_own_window_handles(shell) -> tuple[int, ...]:
    """收集应用所有已就绪原生句柄的活跃窗口，用于全屏检测自排除（不强刷隐藏窗 winId 且不触发懒面板物化）。"""
    c = shell.controller
    windows = [c.pet, c.pet.bubble, c.menu]
    panel = peek_panel(c)
    if panel is not None:
        windows.insert(0, panel)
        archive_dlg = getattr(panel, "archive_dialog", None)
        if archive_dlg is not None and archive_dlg.isVisible():
            windows.append(archive_dlg)
        season_demo = getattr(panel, "season_demo", None)
        if season_demo is not None and season_demo.isVisible():
            windows.append(season_demo)
    if c.mini_player.isVisible():
        windows.append(c.mini_player)
    if c.focus_mini_bar is not None and c.focus_mini_bar.isVisible():
        windows.append(c.focus_mini_bar)
    amb_pop = _active_ambient_popover(c)
    if amb_pop is not None and amb_pop.isVisible():
        windows.append(amb_pop)
    if c.term_inscription.isVisible():
        windows.append(c.term_inscription)
    if c.festival_scene.isVisible():
        windows.append(c.festival_scene)
    windows.extend(c.festival_play.halloween.windows())
    windows.extend(c.agenda_windows.windows())
    if c.motion_preview is not None:
        windows.append(c.motion_preview)
    if c.action_picker is not None:
        windows.append(c.action_picker)
    if c.focus_dialog is not None and c.focus_dialog.isVisible():
        windows.append(c.focus_dialog)
    if c.daily_lot_dialog is not None and c.daily_lot_dialog.isVisible():
        windows.append(c.daily_lot_dialog)
    letter_dlg = _shell_or_ctrl_attr(shell, "weekly_letter_dialog")
    if letter_dlg is not None and letter_dlg.isVisible():
        windows.append(letter_dlg)
    codex_dlg = _shell_or_ctrl_attr(shell, "codex_dialog")
    if codex_dlg is not None and codex_dlg.isVisible():
        windows.append(codex_dlg)
    onboarding = getattr(c, "onboarding_dialog", None)
    if onboarding is not None and onboarding.isVisible():
        windows.append(onboarding)
    music = getattr(c, "music", None)
    if music is not None:
        for dlg_attr in ("_cover_library_dialog", "_cover_learn_dialog"):
            cover_dlg = getattr(music, dlg_attr, None)
            if cover_dlg is not None and cover_dlg.isVisible():
                windows.append(cover_dlg)
    if shell.work_mode_toast is not None and shell.work_mode_toast.isVisible():
        windows.append(shell.work_mode_toast)
    handles: list[int] = []
    for window in windows:
        hwnd = _native_window_handle_if_ready(window)
        if hwnd is not None:
            handles.append(hwnd)
    return tuple(handles)


def collect_topmost_overlay_handles(shell) -> tuple[int, ...]:
    """按从下到上顺序收集当前可见的置顶陪伴浮层句柄，确保重排桌宠时不反盖气泡或播放器。"""
    c = shell.controller
    amb_pop = _active_ambient_popover(c)
    windows = [
        c.festival_scene,
        c.term_inscription,
        c.mini_player,
        c.focus_mini_bar,
        amb_pop,
        c.pet.bubble,
        shell.work_mode_toast,
    ]
    windows.extend(c.festival_play.halloween.windows())
    windows.extend(c.agenda_windows.windows())
    handles = []
    for win in windows:
        if win is not None and win.isVisible():
            hwnd = _native_window_handle_if_ready(win)
            if hwnd is not None:
                handles.append(hwnd)
    return tuple(handles)


def draw_work_mode_badge(controller, painter: QPainter, pet) -> None:
    """工作穿透态在桌宠底部脚边边缘绘制极淡半透明微标，不遮挡人物主体。"""
    if not _pet_work_mode(pet):
        return
    w, h = pet.width(), pet.height()
    if w < 60 or h < 40:
        return
    hk = str(controller.store.settings.get("work_hotkey", "") or "").strip()
    raw_text = f"穿透中 · {hk}" if hk else "穿透中"
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(10)
    font.setWeight(QFont.Weight.DemiBold)
    fm = QFontMetrics(font)
    max_pill_w = max(44, w - 12)
    text = fm.elidedText(raw_text, Qt.TextElideMode.ElideRight, max(24, max_pill_w - 14))
    pill_w = min(max_pill_w, fm.horizontalAdvance(text) + 14)
    pill_h = 16.0
    rect = QRectF((w - pill_w) / 2.0, h - pill_h - 1.0, float(pill_w), pill_h)
    painter.save()
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    painter.setPen(QPen(QColor(136, 180, 162, 132), 0.9))
    painter.setBrush(QColor(246, 252, 249, 178))
    painter.drawRoundedRect(rect, pill_h / 2.0, pill_h / 2.0)
    painter.setFont(font)
    painter.setPen(QColor(42, 95, 82, 208))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
    painter.restore()


def draw_celebration_petals(painter: QPainter, pet) -> None:
    """抽到上上签时在桌宠周围绘制约 4 秒轻柔花瓣飘落与微光点缀。"""
    until = getattr(pet, "celebration_until", 0.0)
    if not until:
        return
    now = time.monotonic()
    if now >= until:
        pet.celebration_until = 0.0
        return
    started = getattr(pet, "celebration_started", now)
    total = max(0.2, until - started)
    elapsed = max(0.0, now - started)
    progress = min(1.0, elapsed / total)
    fade_in = 0.35 + 0.65 * min(1.0, progress / 0.12)
    fade_out = min(1.0, max(0.0, (1.0 - progress) / 0.28))
    envelope = fade_in * fade_out
    if envelope <= 0.01:
        return

    w, h = float(pet.width()), float(pet.height())
    base = QColor(getattr(pet, "celebration_accent", "#d88a96") or "#d88a96")
    if not base.isValid():
        base = QColor("#d88a96")
    palette = (base, QColor("#f4b5c4"), QColor("#f7d98c"), QColor("#bfe3d2"))

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    for i in range(14):
        lane = (i * 0.61803398875) % 1.0
        speed = 0.24 + (i % 5) * 0.045
        y_frac = ((elapsed * speed + (i * 0.17)) % 1.18) - 0.10
        if y_frac < -0.05 or y_frac > 1.05:
            continue
        sway = math.sin(elapsed * (2.2 + (i % 3) * 0.6) + i * 1.3) * (w * 0.055)
        x = w * (0.10 + 0.80 * lane) + sway
        y = h * y_frac
        angle = math.degrees(elapsed * (1.8 if i % 2 == 0 else -1.5) + i * 0.9)
        rx = 3.2 + (i % 3) * 1.1
        ry = 1.9 + (i % 2) * 0.8
        color = QColor(palette[i % len(palette)])
        color.setAlpha(max(12, min(215, int(195 * envelope))))
        painter.save()
        painter.translate(x, y)
        painter.rotate(angle)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(0.0, 0.0), rx, ry)
        painter.restore()
    for j in range(4):
        pulse = 0.45 + 0.55 * math.sin(elapsed * 5.2 + j * 1.7)
        sx = w * (0.20 + 0.20 * j) + math.cos(elapsed * 1.4 + j) * 6.0
        sy = h * (0.14 + 0.12 * (j % 2)) + math.sin(elapsed * 1.8 + j) * 5.0
        r = 2.6 + 1.4 * pulse
        star_color = QColor("#fff1b3")
        star_color.setAlpha(max(12, min(230, int(215 * envelope * pulse))))
        painter.setBrush(star_color)
        path = QPainterPath()
        path.moveTo(sx, sy - r)
        path.quadTo(sx, sy, sx + r, sy)
        path.quadTo(sx, sy, sx, sy + r)
        path.quadTo(sx, sy, sx - r, sy)
        path.quadTo(sx, sy, sx, sy - r)
        painter.drawPath(path)
    painter.restore()


def close_shell_overlays(shell) -> None:
    """统一关闭并清理 ASR、桌宠提示条、周记、图鉴与专注白噪音浮层。"""
    mgr = _shell_or_ctrl_attr(shell, "asr_manager")
    if mgr is not None:
        closer = getattr(mgr, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception as exc:
                log_exception_throttled("desktop_shell", "close_asr", exc, context="关闭 ASR 管理器异常")
        shell.asr_manager = None
        shell._connected_asr_manager = None
        if hasattr(shell.controller, "asr_manager"):
            shell.controller.asr_manager = None
    if shell.work_mode_toast is not None:
        shell.work_mode_toast.timer.stop()
        shell.work_mode_toast.hide()
        shell.work_mode_toast.deleteLater()
        shell.work_mode_toast = None
        shell.controller.work_mode_toast = None
    letter_dlg = _shell_or_ctrl_attr(shell, "weekly_letter_dialog")
    if letter_dlg is not None:
        stopper = getattr(letter_dlg, "shutdown", None)
        if callable(stopper):
            try:
                stopper()
            except Exception as exc:
                log_exception_throttled(
                    "desktop_shell",
                    "close_weekly_letter_shutdown",
                    exc,
                    context="关闭每周来信弹窗后台任务失败",
                    interval=60.0,
                )
        try:
            letter_dlg.hide()
            letter_dlg.deleteLater()
        except Exception as exc:
            log_exception_throttled(
                "desktop_shell",
                "close_weekly_letter_widget",
                exc,
                context="销毁每周来信弹窗失败",
                interval=60.0,
            )
        shell.weekly_letter_dialog = None
        if hasattr(shell.controller, "weekly_letter_dialog"):
            shell.controller.weekly_letter_dialog = None
    codex_dlg = _shell_or_ctrl_attr(shell, "codex_dialog")
    if codex_dlg is not None:
        try:
            codex_dlg.hide()
            codex_dlg.deleteLater()
        except Exception as exc:
            log_exception_throttled(
                "desktop_shell",
                "close_codex_widget",
                exc,
                context="销毁陪伴图鉴弹窗失败",
                interval=60.0,
            )
        shell.codex_dialog = None
        if hasattr(shell.controller, "codex_dialog"):
            shell.controller.codex_dialog = None
    scene_mgr = _controller_scene_manager(shell.controller)
    amb_pop = _active_ambient_popover(shell.controller)
    if amb_pop is not None:
        try:
            amb_pop.hide()
            amb_pop.deleteLater()
        except Exception as exc:
            log_exception_throttled(
                "desktop_shell",
                "close_ambient_popover",
                exc,
                context="销毁专注环境音浮层失败",
                interval=60.0,
            )
        if hasattr(shell.controller, "focus_ambient_popover"):
            shell.controller.focus_ambient_popover = None
        if scene_mgr is not None and hasattr(scene_mgr, "focus_ambient_popover"):
            scene_mgr.focus_ambient_popover = None


def ensure_shell_asr_manager(shell):
    """惰性创建并绑定 AsrManager（同时兼容外部或测试预先注入的 controller.asr_manager）。"""
    c = shell.controller
    mgr = _shell_or_ctrl_attr(shell, "asr_manager")
    if mgr is None:
        from miku_services.asr_engine import AsrManager
        mgr = AsrManager(c)
    shell.asr_manager = mgr
    c.asr_manager = mgr
    if shell._connected_asr_manager is not mgr:
        for sig_name, slot in (
            ("recording_started", shell._on_asr_recording_started),
            ("recording_level", shell._on_asr_recording_level),
            ("recording_stopped", shell._on_asr_recording_stopped),
            ("transcribed", shell._on_asr_transcribed),
            ("failed", shell._on_asr_failed),
        ):
            _connect_if_signal(
                getattr(mgr, sig_name, None),
                slot,
                log_key=f"connect_asr_{sig_name}",
                log_context=f"连接 ASR 信号 {sig_name} 失败",
            )
        shell._connected_asr_manager = mgr
    return mgr


def on_shell_asr_transcribed(shell, text: str) -> None:
    c = shell.controller
    if _is_closing(c):
        return
    shell._set_panel_ptt_state("idle")
    shell.hide_desktop_toast()
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        shell._set_panel_status("没有识别到有效文字，可以靠近麦克风再试一次。")
        return
    panel = getattr(c, "panel", None)
    if not getattr(c, "chat_available", True):
        _set_panel_input_text(panel, clean)
        msg = "当前陪伴模式暂不可聊天，已将识别文字暂存于输入框。"
        shell._set_panel_status(msg)
        if not _is_widget_visible(panel):
            shell.show_desktop_toast(msg, duration_ms=3200)
        return
    bridge = getattr(c, "bridge", None)
    pending = getattr(bridge, "pending", None) or {}
    if getattr(bridge, "busy", False) and pending.get("kind") not in ("proactive", "voice"):
        _set_panel_input_text(panel, clean)
        shell._set_panel_status("Miku 正在回复上一条，识别文字已填入输入框。")
        return
    if panel is not None and hasattr(panel, "input") and callable(getattr(panel, "send", None)):
        panel.input.setText(clean)
        panel.send()
        return
    chat_fn = getattr(c, "send_chat", None) or getattr(c, "chat", None)
    if callable(chat_fn):
        chat_fn(clean)


def submit_v33_startup_memory_tasks(shell, wall) -> None:
    c = shell.controller
    worker = _active_journal_worker(c)

    def _work():
        if _is_closing(c):
            return
        try:
            from codex import desk_tier_for_focus_minutes
            mem = shell._codex_memory()
            _rounds, total_mins = mem.focus_stats()
            c.focus_desk_tier = desk_tier_for_focus_minutes(total_mins)
            mem.metabolize(now=wall)
            engine = _controller_engine(c)
            followup = mem.pending_followup(now=wall)
            if isinstance(followup, dict) and followup.get("prompt") and followup.get("card_id"):
                c._pending_followup_card_id = str(followup["card_id"])
                setter = getattr(engine, "set_followup_line", None) if engine is not None else None
                if callable(setter):
                    setter(str(followup["prompt"]))
            top_song = mem.top_song_title()
            if top_song:
                song_setter = getattr(engine, "set_top_song", None) if engine is not None else None
                if callable(song_setter):
                    song_setter(top_song)
        except Exception as exc:
            log_exception_throttled(
                "desktop_shell", "v33_startup_memory", type(exc).__name__, context="启动记忆代谢或书桌档位读取异常"
            )

    if worker is not None:
        try:
            worker.submit(_work)
            return
        except RuntimeError:
            pass
    _work()


def maybe_refresh_dynamic_greetings_async(shell) -> None:
    c = shell.controller
    if _is_closing(c) or getattr(c.args, "offline", False):
        return
    settings = dict(controller_settings(c))
    wall = shell._safe_local_now()
    try:
        from miku_core.dynamic_greetings import refresh_dynamic_greetings, should_refresh_greetings
    except ImportError:
        return
    allowed, _reason = should_refresh_greetings(c.store.root, settings, offline=False, now=wall)
    if not allowed:
        return
    ambience = getattr(c, "ambience", None)
    raw_term = str(getattr(ambience, "today_term", "") or "") if ambience is not None else ""
    solar_term = TERM_NAMES.get(raw_term, raw_term)
    data_dir = Path(c.store.root)

    def _bg():
        if _is_closing(c):
            return
        focus_mins = 0
        songs = ()
        top_song = ""
        memory_topics: tuple[str, ...] = ()
        try:
            mem = shell._codex_memory()
            _rounds, focus_mins = mem.focus_stats()
            sources = mem.codex_backfill_sources()
            songs = tuple(sources.get("songs") or ())[:12]
            top_song = mem.top_song_title()
            memory_topics = tuple(mem.recent_memory_topics(limit=8))
        except Exception as exc:
            log_exception_throttled(
                "desktop_shell",
                "dynamic_greetings_mem_ctx",
                exc,
                context="收集动态问候记忆上下文失败，使用空摘要降级",
                interval=60.0,
            )
        items = refresh_dynamic_greetings(
            data_dir,
            settings,
            offline=False,
            now=wall,
            solar_term=solar_term,
            focus_minutes=focus_mins,
            songs=songs,
            top_song=top_song,
            memory_topics=memory_topics,
        )
        if items and not _is_closing(c):
            engine = _controller_engine(c)
            setter = getattr(engine, "set_dynamic_greetings", None) if engine is not None else None
            if callable(setter):
                setter(items)

    threading.Thread(target=_bg, name="MikuDynamicGreetings", daemon=True).start()


def capture_shell_chat_memory(
    shell,
    text: str,
    *,
    sync: bool = False,
    llm_memories=None,
    result: dict | None = None,
) -> list[tuple[str, str]]:
    """轻量提取聊天中的喜好/约定/近况并写入手账；仅对新记入卡片触发 5 秒可撤回轻提示条。"""
    c = shell.controller
    clean = str(text or "").strip()
    if not clean or _is_closing(c):
        return []
    try:
        from desktop_memory import DesktopMemory, LABELS, MEMORY_ERRORS, OWNER, extract_notes
    except ImportError:
        return []
    memories = llm_memories if llm_memories is not None else (result.get("memories") if isinstance(result, dict) else None)
    notes = list(extract_notes(clean))
    if not notes and not memories:
        return []
    stamp = c.local_now()
    root = c.store.root
    bot_root = c.store.settings.get("bot_root", "")

    def _persist() -> list[tuple[str, str]]:
        try:
            mem = DesktopMemory(root, bot_root)
            capture_fn = getattr(mem, "capture_turn", None)
            if callable(capture_fn):
                raw_items = capture_fn(clean, stamp=stamp, origin="桌面聊天", llm_memories=memories)
                if isinstance(raw_items, (list, tuple)):
                    return [(str(cid), str(body)) for cid, body in raw_items if cid and body]
                return []
            with_ids = getattr(mem, "remember_user_with_ids", None)
            if callable(with_ids):
                raw_items = with_ids(clean, stamp=stamp, origin="桌面聊天")
                if isinstance(raw_items, (list, tuple)):
                    return [(str(cid), str(body)) for cid, body in raw_items if cid and body]
                return []
            created: list[tuple[str, str]] = []
            with mem.open() as (_db, index):
                for kind, part in notes:
                    digest = hashlib.sha256(part.rstrip("。！!").strip().encode()).hexdigest()
                    source_key = "user/" + digest
                    before_ids = {
                        r["id"]
                        for r in index.list(OWNER, active_only=False, limit=500)
                        if r.get("source") == source_key
                    }
                    ident = index.put(
                        OWNER,
                        kind=kind,
                        title=LABELS.get(kind, "手记"),
                        content=part,
                        source=source_key,
                        evidence="桌面聊天",
                        created=stamp.timestamp(),
                    )
                    if ident and ident not in before_ids:
                        row = index.get(OWNER, ident)
                        if row and row.get("status") == "active":
                            created.append((str(ident), str(part)))
            return created
        except MEMORY_ERRORS as exc:
            log_exception_throttled("desktop_shell", "capture_memory_db", type(exc).__name__, context="写入聊天记忆数据库异常")
            return []
        except Exception as exc:
            log_exception_throttled("desktop_shell", "capture_memory_exc", type(exc).__name__, context="提取聊天记忆异常")
            return []

    if sync:
        saved = _persist()
        if saved:
            shell._deliver_memory_toast(*saved[-1])
        return saved

    worker = _active_journal_worker(c)
    if worker is not None:
        def _bg():
            saved = _persist()
            if saved and not _is_closing(c):
                try:
                    shell._memory_toast_relay.recorded.emit(*saved[-1])
                except RuntimeError:
                    pass

        try:
            worker.submit(_bg)
            return []
        except RuntimeError:
            pass
    saved = _persist()
    if saved:
        shell._deliver_memory_toast(*saved[-1])
    return saved


def open_shell_daily_lot(shell) -> None:
    c = shell.controller
    if c.closing:
        return
    if c.daily_lot_dialog is None:
        from daily_lot_ui import DailyLotDialog
        from desktop_memory import DesktopMemory

        def _save_lot_to_journal(text):
            dlg = c.daily_lot_dialog
            rec = getattr(dlg, "current_record", None)
            day_key = (
                rec["day"]
                if isinstance(rec, dict) and rec.get("day")
                else c.local_now().date().isoformat()
            )
            DesktopMemory(c.store.root, c.store.settings.get("bot_root", "")).remember_lot(day_key, text)
            return True

        c.daily_lot_dialog = DailyLotDialog(
            c.store.root,
            c.local_now,
            c.ambience.current_weather,
            journal_saver=_save_lot_to_journal,
        )
        c.daily_lot_dialog.setWindowIcon(panel_window_icon(c))
        c.daily_lot_dialog.lot_drawn.connect(c.on_daily_lot_drawn)
        if hasattr(c.daily_lot_dialog, "shake_started"):
            c.daily_lot_dialog.shake_started.connect(lambda: c.play_ui_sfx("lot_shake"))
        c.daily_lot_dialog.save_to_journal_requested.connect(
            lambda text: c.on_daily_lot_journal(text, already_saved=True)
        )
        if hasattr(c.daily_lot_dialog, "codex_requested"):
            c.daily_lot_dialog.codex_requested.connect(lambda: shell.open_codex(volume="lot"))
    c.daily_lot_dialog.present()


def open_shell_codex(shell, *, volume: str | None = None):
    c = shell.controller
    if _is_closing(c):
        return None
    dlg = _shell_or_ctrl_attr(shell, "codex_dialog")
    memory = shell._codex_memory()
    if dlg is None:
        from codex_ui import CodexDialog

        dlg = CodexDialog(
            c.store.root,
            memory=memory,
            local_now=_controller_local_now(c),
            auto_backfill=True,
            initial_volume=volume or "lot",
        )
        dlg.setWindowIcon(panel_window_icon(c))
        if hasattr(dlg, "annual_letter_requested"):
            _connect_if_signal(dlg.annual_letter_requested, lambda: shell.open_weekly_letter("annual"))
        shell.codex_dialog = dlg
        c.codex_dialog = dlg
    dlg.present(volume=volume)
    return dlg


def open_shell_weekly_letter(shell, period_kind="week"):
    c = shell.controller
    if _is_closing(c):
        return None
    kind = period_kind if period_kind in ("week", "month", "annual") else "week"
    dlg = _shell_or_ctrl_attr(shell, "weekly_letter_dialog")
    if dlg is None:
        from desktop_memory import DesktopMemory
        from weekly_letter_ui import WeeklyLetterDialog

        memory = DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))
        dlg = WeeklyLetterDialog(
            memory,
            settings_getter=lambda: dict(controller_settings(c)),
            local_now=_controller_local_now(c),
        )
        dlg.setWindowIcon(panel_window_icon(c))
        _connect_if_signal(getattr(dlg, "annual_letter_requested", None), lambda: shell.open_weekly_letter("annual"))
        shell.weekly_letter_dialog = dlg
        c.weekly_letter_dialog = dlg
    dlg.present(kind)
    return dlg


def export_shell_diagnostic_bundle(shell):
    c = shell.controller
    if _is_closing(c):
        return None
    from miku_core.diag_bundle import export_diagnostic_bundle_interactive

    store = getattr(c, "store", None)
    data_dir = getattr(store, "root", None)
    if data_dir is None:
        return None
    settings_dict = dict(controller_settings(c))
    panel = peek_panel(c)
    parent_widget = panel if _is_widget_visible(panel) else None
    extra_status = {
        "active_mode": str(getattr(c, "active_mode", "") or ""),
        "skin": pet_skin_key(_controller_pet(c)),
    }
    return export_diagnostic_bundle_interactive(
        parent_widget,
        data_dir,
        settings_dict=settings_dict,
        extra_status=extra_status,
    )


def open_shell_motion_preview(shell, assets_dir: Path) -> None:
    c = shell.controller
    if c.closing or c.active_mode != "normal":
        return
    if c.motion_preview is None:
        from motion_preview import MotionPreview
        c.motion_preview = MotionPreview(assets_dir)
        c.motion_preview.setWindowIcon(panel_window_icon(c))
        c.motion_preview.stage.set_festival(c.pet.festival)
    screen = c.pet.screen() or QApplication.primaryScreen()
    if screen is not None:
        c.motion_preview.present(screen)
    else:
        c.motion_preview.showNormal()
        c.motion_preview.raise_()
        c.motion_preview.activateWindow()


def open_shell_action_picker(shell) -> None:
    c = shell.controller
    if c.closing or c.active_mode != "normal":
        return
    if c.action_picker is None:
        from companion import ACTION_LABELS
        from motion_preview import ActionPicker
        from pet_skin_pipeline import action_picker_payload_for_skin

        actions, show_preview, hint = action_picker_payload_for_skin(c)
        sig = (tuple(actions.items()), bool(show_preview), hint)
        init_params = inspect.signature(ActionPicker.__init__).parameters
        init_kwargs = {}
        for key_name in ("actions", "actions_dict", "initial_actions"):
            if key_name in init_params:
                init_kwargs[key_name] = actions
                break
        picker: Any
        if init_kwargs:
            if "show_preview" in init_params:
                init_kwargs["show_preview"] = show_preview
            if "hint" in init_params:
                init_kwargs["hint"] = hint
            picker = ActionPicker(**init_kwargs)
            picker._miku_actions_sig = sig
        else:
            picker = ActionPicker()
            picker._miku_actions_sig = (tuple(ACTION_LABELS.items()), True, None)
        c.action_picker = picker
        c.action_picker.setWindowIcon(panel_window_icon(c))
        c.action_picker.action_requested.connect(c.play_pet_action)
        c.action_picker.preview_requested.connect(c.open_motion_preview)
        if hasattr(c.action_picker, "tips_dismissed"):
            c.action_picker.tips_dismissed.connect(shell.dismiss_interaction_tips)
    if hasattr(c.action_picker, "set_tips_dismissed"):
        c.action_picker.set_tips_dismissed(bool(c.store.settings.get("interaction_tips_dismissed", False)))
    c._sync_action_picker()
    screen = c.pet.screen() or QApplication.primaryScreen()
    if screen is not None:
        c.action_picker.present(screen)
    else:
        c.action_picker.showNormal()
        c.action_picker.raise_()
        c.action_picker.activateWindow()


__all__ = (
    "FALLBACK_SCREEN_RECT",
    "resolve_data_dir",
    "write_startup_error_log",
    "instance_socket_name",
    "safe_screen_area",
    "primary_screen_area",
    "acquire_single_instance",
    "bind_single_instance_handler",
    "_WorkModeToast",
    "_MemoryToastRelay",
    "_CodexReloadRelay",
    "_TermCodexWatcher",
    "create_system_tray",
    "sync_tray_dnd_menu",
    "apply_controller_hotkeys",
    "watch_controller_screen",
    "unwatch_controller_screen",
    "disconnect_controller_screens",
    "collect_own_window_handles",
    "collect_topmost_overlay_handles",
    "draw_work_mode_badge",
    "draw_celebration_petals",
    "close_shell_overlays",
    "ensure_shell_asr_manager",
    "on_shell_asr_transcribed",
    "submit_v33_startup_memory_tasks",
    "maybe_refresh_dynamic_greetings_async",
    "capture_shell_chat_memory",
    "open_shell_daily_lot",
    "open_shell_codex",
    "open_shell_weekly_letter",
    "export_shell_diagnostic_bundle",
    "open_shell_motion_preview",
    "open_shell_action_picker",
)

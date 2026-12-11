# -*- coding: utf-8 -*-
"""惰性主面板（Panel）生命周期协调、末态缓存槽、安全回放与首帧绘制埋点探针。

设计目标：
1. 冷启动静默模式（非 --show-panel）下，Controller.__init__ 与后台非交互同步绝不导入
   chat_panel 或分配 Panel 控件树；
2. 任意外部代码或单测直接访问 ``controller.panel`` 时，透明同步确保字体/QSS 已安装，
   即时物化真实 ``Panel`` 实例并将冷启动期间缓存的全部末态 100% 无损回放；
3. 将全部辅助代码集中于本模块，严守 ``main.py <= 1490`` 行红线。
"""
from __future__ import annotations

from contextlib import contextmanager
import time

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QWidget

from miku_core.runtime_log import log_exception_throttled


def _controller_pet(controller):
    return getattr(controller, "pet", None)


def _panel_sink(controller):
    return getattr(controller, "_panel_sink", None)


def _panel_defer_depth(controller) -> int:
    return int(getattr(controller, "_panel_defer_depth", 0))


def _resolve_controller_app_icon(controller):
    cached = getattr(controller, "_app_icon", None)
    if cached is not None:
        return cached
    pet = _controller_pet(controller)
    icon_fn = getattr(pet, "app_icon", None) if pet is not None else None
    if callable(icon_fn):
        icon = icon_fn()
        if icon is not None:
            controller._app_icon = icon
            return icon
    return None


class _DeferredTextSlot:
    """模拟 QLabel/status/chat_hint/hotkey_info 的最小文本与样式缓存槽。"""

    def __init__(self, initial: str = ""):
        self._text: str = initial
        self._style: str = ""
        self.dirty: bool = False
        self.style_dirty: bool = False

    def text(self) -> str:
        return self._text

    def setText(self, value) -> None:
        self._text = "" if value is None else str(value)
        self.dirty = True

    def styleSheet(self) -> str:
        return self._style

    def setStyleSheet(self, css: str) -> None:
        self._style = "" if css is None else str(css)
        self.style_dirty = True


class _DeferredToggleSlot:
    """模拟按钮/输入框的 enable 状态缓存槽。"""

    def __init__(self):
        self.enabled: bool | None = None

    def setEnabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)


class _DeferredTabsSlot:
    """模拟顶层 QTabWidget 在未物化面板期间的只读查询与 Tab 启用态缓存。"""

    def __init__(self):
        self.tab_enabled: dict[int, bool] = {}

    def currentIndex(self) -> int:
        return 0

    def currentWidget(self):
        return None

    def setTabEnabled(self, index: int, enabled: bool) -> None:
        self.tab_enabled[int(index)] = bool(enabled)


class _DeferredSignalSlot:
    """模拟未物化面板上的信号连接占位（真实连接由 attach_panel_shell_bindings 完成）。"""

    def connect(self, *_args, **_kwargs) -> None:
        return None


class DeferredPanelSink:
    """极轻量纯 Python 面板末态缓存代理（零 Qt Widget 分配）。

    仅在 ``defer_panel_access(controller)`` 上下文内且真实 ``Panel`` 尚未物化时由
    ``Controller.panel`` 返回，用于无痛吸收内部启动/后台同步的状态写入，并在首次物化
    真实 ``Panel`` 时由 ``replay_to()`` 一次性回放。
    """

    def __init__(self, controller=None):
        self._controller = controller
        self.status = _DeferredTextSlot("正在准备和 Miku 的连接…")
        self.chat_hint = _DeferredTextSlot("")
        self.hotkey_info = _DeferredTextSlot("")
        self.preview_button = _DeferredToggleSlot()
        self.reconnect_button = _DeferredToggleSlot()
        self.input = _DeferredToggleSlot()
        self.tabs = _DeferredTabsSlot()
        self.season_demo = None
        self.archive_dialog = None
        self.customContextMenuRequested = _DeferredSignalSlot()

        self._avatar_pixmap = None
        self._has_avatar: bool = False
        self._busy_value: bool | None = None
        self._ai_setup_prompt: bool | None = None
        self._window_icon: QIcon | None = None

    def isVisible(self) -> bool:
        return False

    def hide(self) -> None:
        return None

    def redraw(self, *, force_full: bool = False) -> None:
        return None

    def clear_stream_preview(self) -> None:
        return None

    def has_active_stream_preview(self) -> bool:
        return False

    def update_stream_preview(self, *_args, **_kwargs) -> None:
        return None

    def finish_quoted_turn(self, *_args, **_kwargs) -> None:
        return None

    def track_quoted_turn(self, *_args, **_kwargs) -> None:
        return None

    def set_avatar_pixmap(self, pixmap) -> None:
        self._avatar_pixmap = pixmap
        self._has_avatar = True

    def busy(self, flag: bool) -> None:
        self._busy_value = bool(flag)

    def set_ai_setup_prompt(self, visible: bool) -> None:
        self._ai_setup_prompt = bool(visible)

    def setContextMenuPolicy(self, *_args, **_kwargs) -> None:
        return None

    def setWindowIcon(self, icon) -> None:
        self._window_icon = icon

    def windowIcon(self) -> QIcon:
        if self._window_icon is not None:
            return self._window_icon
        return panel_window_icon(self._controller)

    def replay_to(self, panel, controller) -> None:
        """将冷启动与后台静默期间记录的全部末态一次性同步到刚物化的真实 Panel。"""
        attach_panel_shell_bindings(controller, panel)

        # 1. 头像：优先回放显式缓存，否则从当前桌宠皮肤即时提取
        if self._has_avatar and self._avatar_pixmap is not None:
            panel.set_avatar_pixmap(self._avatar_pixmap)
        else:
            pet = _controller_pet(controller)
            avatar_fn = getattr(pet, "avatar_pixmap", None) if pet is not None else None
            if callable(avatar_fn):
                panel.set_avatar_pixmap(avatar_fn())

        # 2. 快捷键状态摘要与冲突红色高亮
        if hasattr(panel, "hotkey_info") and panel.hotkey_info is not None:
            if self.hotkey_info.dirty:
                panel.hotkey_info.setText(self.hotkey_info.text())
            if self.hotkey_info.style_dirty:
                panel.hotkey_info.setStyleSheet(self.hotkey_info.styleSheet())

        # 3. 陪伴模式控件启用态与忙态
        active_mode = getattr(controller, "active_mode", "normal")
        chat_avail = bool(getattr(controller, "chat_available", True))
        normal = active_mode == "normal"
        if hasattr(panel, "preview_button") and panel.preview_button is not None:
            panel.preview_button.setEnabled(normal if self.preview_button.enabled is None else self.preview_button.enabled)
        if hasattr(panel, "reconnect_button") and panel.reconnect_button is not None:
            panel.reconnect_button.setEnabled(
                chat_avail if self.reconnect_button.enabled is None else self.reconnect_button.enabled
            )
        if hasattr(panel, "input") and panel.input is not None:
            panel.input.setEnabled(chat_avail if self.input.enabled is None else self.input.enabled)
        if hasattr(panel, "tabs") and panel.tabs is not None:
            panel.tabs.setTabEnabled(0, self.tabs.tab_enabled.get(0, chat_avail))
            for idx, en in self.tabs.tab_enabled.items():
                if idx != 0:
                    panel.tabs.setTabEnabled(idx, en)

        bridge = getattr(controller, "bridge", None)
        cur_busy = bool(getattr(bridge, "busy", False)) if bridge is not None else bool(self._busy_value)
        if hasattr(panel, "busy") and callable(panel.busy):
            panel.busy(cur_busy)

        # 4. 离线配置引导、聊天提示栏与主状态栏末态
        if self._ai_setup_prompt is not None and hasattr(panel, "set_ai_setup_prompt") and callable(panel.set_ai_setup_prompt):
            panel.set_ai_setup_prompt(self._ai_setup_prompt)
        if self.chat_hint.dirty and hasattr(panel, "chat_hint"):
            panel.chat_hint.setText(self.chat_hint.text())
        if self.status.dirty and hasattr(panel, "status"):
            panel.status.setText(self.status.text())


def init_lazy_panel(controller) -> DeferredPanelSink:
    """在 Controller.__init__ 开头初始化懒面板状态槽。"""
    sink = DeferredPanelSink(controller)
    controller._panel = None
    controller._panel_sink = sink
    controller._panel_defer_depth = 0
    if not hasattr(controller, "_app_icon"):
        controller._app_icon = None
    return sink


def peek_panel(controller):
    """只读探测已物化的 Panel（或测试直接注入的对象），绝不触发懒物化。"""
    if controller is None:
        return None
    inst_dict = getattr(controller, "__dict__", None)
    if isinstance(inst_dict, dict):
        if "_panel" in inst_dict:
            return inst_dict["_panel"]
        if "panel" in inst_dict:
            return inst_dict["panel"]
    if isinstance(getattr(type(controller), "panel", None), property):
        return None
    return getattr(controller, "panel", None)


def is_panel_visible(controller) -> bool:
    """判断主面板当前是否可见；未物化面板必然不可见，不触发构造。"""
    panel = peek_panel(controller)
    if panel is None:
        return False
    if isinstance(panel, QWidget):
        return panel.isVisible()
    vis_fn = getattr(panel, "isVisible", None)
    return bool(vis_fn()) if callable(vis_fn) else False


def panel_window_icon(controller) -> QIcon:
    """获取主窗口图标而不强制物化懒面板。"""
    if controller is None:
        return QIcon()
    panel = peek_panel(controller)
    if panel is not None:
        if isinstance(panel, QWidget):
            icon = panel.windowIcon()
            if isinstance(icon, QIcon):
                return icon
        elif hasattr(panel, "windowIcon") and callable(panel.windowIcon):
            icon = panel.windowIcon()
            if isinstance(icon, QIcon):
                return icon
    icon = _resolve_controller_app_icon(controller)
    return icon if isinstance(icon, QIcon) else QIcon()


def attach_panel_shell_bindings(controller, panel) -> None:
    """幂等为已物化的 Panel 挂载右键菜单策略与窗口图标（与 create_system_tray 契约一致）。"""
    if panel is None or getattr(panel, "_miku_shell_bindings_ready", False):
        return
    if hasattr(panel, "setContextMenuPolicy") and callable(panel.setContextMenuPolicy):
        panel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    if hasattr(panel, "customContextMenuRequested") and panel.customContextMenuRequested is not None:
        ctx_sig = panel.customContextMenuRequested
        if hasattr(ctx_sig, "connect") and callable(ctx_sig.connect):
            ctx_sig.connect(
                lambda point, c=controller, p=panel: c.menu.popup(p.mapToGlobal(point))
                if getattr(c, "menu", None) is not None
                else None
            )
    app_icon = _resolve_controller_app_icon(controller)
    if app_icon is not None and hasattr(panel, "setWindowIcon") and callable(panel.setWindowIcon):
        panel.setWindowIcon(app_icon)
    try:
        panel._miku_shell_bindings_ready = True
    except Exception as exc:
        log_exception_throttled(
            "lazy_panel",
            "mark_shell_bindings",
            exc,
            context="标记面板外壳绑定完成状态失败",
            interval=60.0,
        )


def ensure_app_ui_theme_for_controller(controller) -> None:
    """若启动阶段延迟了字体与 QSS 挂载，则在首次打开面板前同步补齐。"""
    app = getattr(controller, "app", None)
    ensure_fn = getattr(app, "_miku_ensure_ui_theme", None) if app is not None else None
    if callable(ensure_fn):
        ensure_fn()


def ensure_controller_panel(controller, panel_cls):
    """首次物化真实 Panel：先确保字体/QSS 已就绪，再实例化并回放全部缓存末态。"""
    existing = peek_panel(controller)
    if existing is not None:
        return existing
    ensure_app_ui_theme_for_controller(controller)
    panel = panel_cls(controller)
    controller._panel = panel
    sink = _panel_sink(controller)
    if isinstance(sink, DeferredPanelSink):
        sink.replay_to(panel, controller)
    else:
        attach_panel_shell_bindings(controller, panel)
    return panel


def resolve_deferred_panel(controller, sym_loader):
    """Controller.panel 属性的惰性解析入口。"""
    existing = getattr(controller, "__dict__", {}).get("_panel")
    if existing is not None:
        return existing
    if _panel_defer_depth(controller) > 0:
        sink = _panel_sink(controller)
        if sink is None:
            sink = init_lazy_panel(controller)
        return sink
    if getattr(controller, "closing", False):
        return None
    ensure_fn = getattr(controller, "_ensure_panel", None)
    if callable(ensure_fn):
        return ensure_fn()
    return ensure_controller_panel(controller, sym_loader("Panel"))


@contextmanager
def defer_panel_access(controller):
    """在内部同步或后台回调期间保护未物化 Panel 不被意外实例化。"""
    depth = _panel_defer_depth(controller)
    controller._panel_defer_depth = depth + 1
    try:
        yield
    finally:
        controller._panel_defer_depth = max(0, _panel_defer_depth(controller) - 1)


def call_with_deferred_panel(controller, fn, *args, **kwargs):
    """在 defer_panel_access 保护下调用目标函数，供 main.py 单行薄代理复用。"""
    with defer_panel_access(controller):
        return fn(*args, **kwargs)


def on_bridge_busy_changed(controller, busy: bool) -> None:
    """将 Bridge.busy_changed 转发至已物化 Panel 或暂存到 DeferredPanelSink。"""
    panel = peek_panel(controller)
    if panel is not None:
        if hasattr(panel, "busy") and callable(panel.busy):
            panel.busy(busy)
        return
    sink = _panel_sink(controller)
    if sink is not None:
        sink.busy(busy)


def _wrap_method_deferred(controller, obj, attr: str, *, reconnect_signals=()) -> None:
    """将对象上的指定回调方法包装在 defer_panel_access 中，并同步重连已绑定的 Qt 信号。"""
    if obj is None:
        return
    orig = getattr(obj, attr, None)
    if not callable(orig) or getattr(orig, "_miku_deferred_wrapped", False):
        return

    def _wrapped(*args, **kwargs):
        with defer_panel_access(controller):
            return orig(*args, **kwargs)

    _wrapped._miku_deferred_wrapped = True
    setattr(obj, attr, _wrapped)
    for sig in reconnect_signals:
        if sig is None:
            continue
        try:
            sig.disconnect(orig)
            sig.connect(_wrapped)
        except Exception as exc:
            log_exception_throttled(
                "lazy_panel",
                "reconnect_deferred_signal",
                exc,
                context="重连惰性面板保护信号失败",
                interval=60.0,
            )


def wrap_delivery_deferred(controller, delivery) -> None:
    """包装 ReplyDelivery._next，确保异步分段播报在面板未打开时不强行物化 Panel。"""
    timer = getattr(delivery, "timer", None)
    sig = timer.timeout if (timer is not None and hasattr(timer, "timeout")) else None
    _wrap_method_deferred(controller, delivery, "_next", reconnect_signals=(sig,))


def wrap_background_callbacks(controller) -> None:
    """统一为后台调度、场景同步、热键、音乐联动与异步交付回调套上惰性面板保护。"""
    wrap_delivery_deferred(controller, getattr(controller, "delivery", None))

    for sub_name, methods in (
        ("shell", ("apply_hotkeys", "toggle_work_mode")),
        (
            "scene_manager",
            (
                "update_mode_controls",
                "reset_scene",
                "set_mode",
                "save_focus_settings",
                "set_focus_ambient",
                "cycle_focus_ambient",
                "focus_changed",
                "focus_elapsed",
                "show_focus_notice",
                "action_status",
                "interrupt_action_feedback",
                "finish_action_feedback",
                "play_pet_action",
            ),
        ),
        (
            "autonomy",
            (
                "unsolicited_allowed",
                "conversation_busy",
                "idle_stage_available",
                "ready_for_idle_art",
                "choreography_available",
                "poll_fufu",
                "poll_idle_choreography",
                "poll_edge_autonomy",
                "tick_proactive",
            ),
        ),
    ):
        sub_obj = getattr(controller, sub_name, None)
        for name in methods:
            _wrap_method_deferred(controller, sub_obj, name)

    music = getattr(controller, "music", None)
    if music is not None:
        for attr_name, method_name, sig_name in (
            ("timer", "poll", "timeout"),
            ("monitor", "on_playback_changed", "changed"),
            ("playlist", "_playlist_done", "finished"),
        ):
            sub_obj = getattr(music, attr_name, None)
            sig = getattr(sub_obj, sig_name, None) if sub_obj is not None else None
            _wrap_method_deferred(controller, music, method_name, reconnect_signals=(sig,))
        for name in ("request_sing", "dismiss"):
            _wrap_method_deferred(controller, music, name)


class _FirstFramePaintProbe(QObject):
    """一次性监听桌宠窗口首次 QEvent.Paint，精准记录从 run_app 进入至首帧绘制完成的毫秒耗时。"""

    def __init__(self, pet, start_perf: float, on_ready, qtimer_cls):
        super().__init__(pet)
        self._pet = pet
        self._start_perf = float(start_perf)
        self._on_ready = on_ready
        self._qtimer_cls = qtimer_cls
        self._paint_scheduled = False
        self._done = False
        self.first_frame_ms: float | None = None

    def _finish(self) -> None:
        if self._done:
            return
        self._done = True
        self.first_frame_ms = round((time.perf_counter() - self._start_perf) * 1000.0, 2)
        try:
            self._pet.removeEventFilter(self)
        except Exception as exc:
            log_exception_throttled(
                "lazy_panel",
                "remove_paint_probe",
                exc,
                context="卸载首帧绘制探针事件过滤器失败",
                interval=60.0,
            )
        if callable(self._on_ready):
            self._on_ready(self.first_frame_ms)

    def eventFilter(self, watched, event):
        if not self._done and watched is self._pet and event.type() == QEvent.Type.Paint:
            if not self._paint_scheduled:
                self._paint_scheduled = True
                # Paint 事件返回后当前事件循环下一次零延迟回调即紧接首帧 paintEvent 完成
                self._qtimer_cls.singleShot(0, self._finish)
        return super().eventFilter(watched, event)

    def ensure_painted_and_finish(self) -> None:
        """用于 --bench-first-frame 或保底路径：若尚未触发首帧绘制，强制完成一次真实光栅化绘制。"""
        if self._done:
            return
        if self._pet is not None and self._pet.isVisible():
            rendered = getattr(self._pet, "rendered", None)
            if rendered is None or (callable(getattr(rendered, "isNull", None)) and rendered.isNull()):
                self._pet.repaint()
        self._finish()


def attach_first_frame_probe(controller, start_perf: float, on_ready, qtimer_cls):
    """将一次性首帧绘制探针安装到 controller.pet 并返回探针实例。"""
    pet = _controller_pet(controller)
    probe = _FirstFramePaintProbe(pet, start_perf, on_ready, qtimer_cls)
    if pet is not None:
        pet.installEventFilter(probe)
    controller._first_frame_probe = probe
    return probe


__all__ = (
    "DeferredPanelSink",
    "attach_first_frame_probe",
    "attach_panel_shell_bindings",
    "call_with_deferred_panel",
    "defer_panel_access",
    "ensure_app_ui_theme_for_controller",
    "ensure_controller_panel",
    "init_lazy_panel",
    "is_panel_visible",
    "on_bridge_busy_changed",
    "panel_window_icon",
    "peek_panel",
    "resolve_deferred_panel",
    "wrap_background_callbacks",
    "wrap_delivery_deferred",
)

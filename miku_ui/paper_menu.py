"""宣纸青绿圆角右键菜单（_PaperMenu）与 4 分组菜单结构构建（含「花间时光」二级子菜单）。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QMenu

from behavior import behavior_settings
from miku_core.contracts import controller_settings
from miku_core.dnd_policy import build_dnd_snapshot, format_temp_dnd_label
from miku_ui.lazy_panel import peek_panel
from settings_store import MODES
from skin_manifest import available_skins_dict, pet_skin_key, skin_gift_catalog

_PACE_MENU_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("lively", "动作：活泼", "活泼"),
    ("balanced", "动作：适中", "适中"),
    ("calm", "动作：悠闲", "悠闲"),
    ("still", "动作：几乎不动", "几乎不动"),
)
_PACE_TOAST_LABELS: dict[str, str] = {key: short for key, _label, short in _PACE_MENU_ITEMS}

_PROACTIVE_RHYTHM_ITEMS: tuple[tuple[tuple[str, int, int], str, str], ...] = (
    (("preset", 8, 15), "搭话：常来陪我（8–15 分）", "常来陪我（8–15 分）"),
    (("preset", 18, 35), "搭话：刚刚好（18–35 分）", "刚刚好（18–35 分）"),
    (("preset", 40, 70), "搭话：安静一些（40–70 分）", "安静一些（40–70 分）"),
    (("preset", 90, 150), "搭话：极简少打扰（90–150 分）", "极简少打扰（90–150 分）"),
    (("off", 0, 0), "搭话：关闭主动搭话", "已关闭主动搭话"),
)
_PROACTIVE_TOAST_LABELS: dict[tuple[str, int, int], str] = {
    data: short for data, _label, short in _PROACTIVE_RHYTHM_ITEMS
}


class _PaperMenu(QMenu):
    """宣纸青绿圆角双层外投影右键菜单：全透明画布零黑角、\\t 快捷键右对齐、退出项淡朱砂警示。"""

    _SHADOW_LEFT = 8
    _SHADOW_TOP = 6
    _SHADOW_RIGHT = 8
    _SHADOW_BOTTOM = 10
    _CARD_RADIUS = 12.0
    _ITEM_RADIUS = 7.0
    _STYLE = """
        QMenu#mikuPaperMenu {
            background: transparent;
            border: none;
            padding: 12px 13px 16px 13px;
        }
        QMenu#mikuPaperMenu::item {
            background: transparent;
            color: transparent;
            padding: 5px 24px 5px 28px;
            margin: 1px 0px;
            min-height: 17px;
        }
        QMenu#mikuPaperMenu::separator {
            height: 1px;
            margin: 4px 12px;
            background: transparent;
        }
    """

    def __init__(self, title: str = "", parent=None):
        super().__init__(title, parent)
        self.setObjectName("mikuPaperMenu")
        self.setWindowFlags(
            self.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet(self._STYLE)

    def addMenu(self, *args):
        if len(args) == 1 and isinstance(args[0], str):
            sub = type(self)(args[0], self)
            super().addMenu(sub)
            return sub
        if len(args) == 2 and isinstance(args[1], str):
            sub = type(self)(args[1], self)
            sub.setIcon(args[0])
            super().addMenu(sub)
            return sub
        return super().addMenu(*args)

    @staticmethod
    def _split_action_text(raw: str) -> tuple[str, str]:
        text = str(raw or "")
        if "\t" in text:
            left, right = text.split("\t", 1)
            return left.replace("&&", "&"), right.strip()
        return text.replace("&&", "&"), ""

    def _shortcut_font(self) -> QFont:
        from miku_fonts import TYPE_SCALE, ui_sans_font

        px = self.font().pixelSize()
        base_px = px if px > 0 else TYPE_SCALE["body"]
        return ui_sans_font(max(TYPE_SCALE["micro"], base_px - 1))

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        fm = QFontMetrics(self.font())
        sfm = QFontMetrics(self._shortcut_font())
        needed_w = 148
        for action in self.actions():
            if not action.isVisible() or action.isSeparator():
                continue
            left, shortcut = self._split_action_text(action.text())
            w = 26 + 28 + fm.horizontalAdvance(left) + 22
            if shortcut:
                w += 24 + sfm.horizontalAdvance(shortcut)
            elif action.menu() is not None:
                w += 18
            if w > needed_w:
                needed_w = w
        return QSize(max(base.width(), needed_w), base.height())

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)

        card_rect = QRectF(
            float(self._SHADOW_LEFT),
            float(self._SHADOW_TOP),
            float(max(1, self.width() - self._SHADOW_LEFT - self._SHADOW_RIGHT)),
            float(max(1, self.height() - self._SHADOW_TOP - self._SHADOW_BOTTOM)),
        )

        # 三层渐进柔和青黛外投影，完整落于透明画布内，浅/深双底零黑角零裁切
        p.setPen(Qt.PenStyle.NoPen)
        for dx, dy_top, dy_bot, alpha, radius in (
            (3.2, 1.0, 5.2, 12, self._CARD_RADIUS + 3.0),
            (1.6, 0.5, 2.8, 20, self._CARD_RADIUS + 1.5),
            (0.6, 0.4, 1.4, 18, self._CARD_RADIUS + 0.5),
        ):
            p.setBrush(QColor(24, 58, 49, alpha))
            p.drawRoundedRect(card_rect.adjusted(-dx, dy_top, dx, dy_bot), radius, radius)

        # 宣纸主卡片 + 1px 青绿细边
        p.setPen(QPen(QColor("#C6DDD2"), 1.0))
        p.setBrush(QColor("#FCFDFB"))
        p.drawRoundedRect(card_rect.adjusted(0.5, 0.5, -0.5, -0.5), self._CARD_RADIUS, self._CARD_RADIUS)

        active = self.activeAction()
        main_font = self.font()
        shortcut_font = self._shortcut_font()
        sfm = QFontMetrics(shortcut_font)

        for action in self.actions():
            if not action.isVisible():
                continue
            rect = self.actionGeometry(action)
            if not rect.isValid() or rect.isEmpty():
                continue
            if action.isSeparator():
                y = float(rect.center().y()) + 0.5
                p.setPen(QPen(QColor("#E1EDE6"), 1.0))
                p.drawLine(QPointF(card_rect.left() + 12.0, y), QPointF(card_rect.right() - 12.0, y))
                continue

            enabled = action.isEnabled()
            hovered = enabled and (action is active)
            danger = bool(action.property("miku_danger"))
            item_rect = QRectF(
                card_rect.left() + 5.0,
                float(rect.top()) + 1.0,
                card_rect.width() - 10.0,
                max(1.0, float(rect.height()) - 2.0),
            )

            if hovered:
                if danger:
                    p.setPen(QPen(QColor("#EFC8BF"), 1.0))
                    p.setBrush(QColor("#FBECE9"))
                else:
                    p.setPen(QPen(QColor("#CBE3D8"), 1.0))
                    p.setBrush(QColor("#E4F3EC"))
                p.drawRoundedRect(
                    item_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                    self._ITEM_RADIUS,
                    self._ITEM_RADIUS,
                )

            # 左侧精巧青竹勾选态徽标
            if action.isCheckable() and action.isChecked():
                cx = item_rect.left() + 13.5
                cy = item_rect.center().y()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#D5EFE3") if enabled else QColor("#EAF0ED"))
                p.drawEllipse(QPointF(cx, cy), 6.8, 6.8)
                check_pen = QPen(
                    QColor("#287461") if enabled else QColor("#9CB1A9"),
                    1.7,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                p.setPen(check_pen)
                p.drawPolyline([
                    QPointF(cx - 3.1, cy + 0.2),
                    QPointF(cx - 0.8, cy + 2.5),
                    QPointF(cx + 3.4, cy - 2.4),
                ])

            left_text, shortcut_text = self._split_action_text(action.text())
            right_margin = 12.0
            if shortcut_text:
                right_margin += float(sfm.horizontalAdvance(shortcut_text)) + 16.0
            elif action.menu() is not None:
                right_margin += 16.0

            if not enabled:
                text_color = QColor("#9BB0A8")
            elif danger:
                text_color = QColor("#993228") if hovered else QColor("#A0443A")
            elif hovered:
                text_color = QColor("#1A4B3E")
            else:
                text_color = QColor("#23473E")

            text_rect = QRectF(
                item_rect.left() + 26.0,
                item_rect.top(),
                max(10.0, item_rect.width() - 26.0 - right_margin),
                item_rect.height(),
            )
            p.setFont(main_font)
            p.setPen(text_color)
            p.drawText(
                text_rect,
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft) | int(Qt.TextFlag.TextSingleLine),
                left_text,
            )

            if shortcut_text:
                if not enabled:
                    sc_color = QColor("#AEBEB8")
                elif hovered:
                    sc_color = QColor("#3B6F61")
                else:
                    sc_color = QColor("#749288")
                sc_rect = QRectF(
                    item_rect.left() + 26.0,
                    item_rect.top(),
                    max(10.0, item_rect.width() - 37.0),
                    item_rect.height(),
                )
                p.setFont(shortcut_font)
                p.setPen(sc_color)
                p.drawText(
                    sc_rect,
                    int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight) | int(Qt.TextFlag.TextSingleLine),
                    shortcut_text,
                )
            elif action.menu() is not None:
                ax = item_rect.right() - 12.0
                ay = item_rect.center().y()
                arrow_color = (
                    QColor("#A7BBB4")
                    if not enabled
                    else (QColor("#256656") if hovered else QColor("#608E80"))
                )
                p.setPen(
                    QPen(
                        arrow_color,
                        1.6,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    )
                )
                p.drawPolyline([
                    QPointF(ax - 2.2, ay - 3.8),
                    QPointF(ax + 2.0, ay),
                    QPointF(ax - 2.2, ay + 3.8),
                ])

        p.end()


def _controller_assets_dir(controller) -> Path | None:
    ctrl_assets = getattr(controller, "assets_dir", None)
    if ctrl_assets is not None:
        return Path(ctrl_assets)
    pet = getattr(controller, "pet", None)
    pipeline = getattr(pet, "skin_pipeline", None) if pet is not None else None
    pipe_assets = getattr(pipeline, "assets_dir", None) if pipeline is not None else None
    return Path(pipe_assets) if pipe_assets is not None else None


def sync_gift_menu_for_skin(shell) -> None:
    """依据当前皮肤清单同步「递给 Miku」常规选项（汉服三项、睡衣仅大米饭，未来皮肤声明即可生效）。"""
    c = shell.controller
    gift_menu = getattr(c, "gift_menu", None)
    if gift_menu is None:
        return
    assets_dir = _controller_assets_dir(c)
    skin_key = pet_skin_key(getattr(c, "pet", None), assets_root=assets_dir)
    catalog = skin_gift_catalog(skin_key, assets_root=assets_dir)
    sig = (skin_key, tuple(catalog.items()))
    old_actions = list(getattr(c, "ordinary_gift_actions", ()) or ())
    menu_actions = gift_menu.actions()
    if (
        getattr(shell, "_gift_menu_skin_sig", None) == sig
        and old_actions
        and all(act in menu_actions for act in old_actions)
    ):
        return
    prev_enabled = old_actions[0].isEnabled() if old_actions else True
    for act in old_actions:
        gift_menu.removeAction(act)
        act.deleteLater()
    festival_play = getattr(c, "festival_play", None)
    festival_act = getattr(festival_play, "action", None) if festival_play is not None else None
    if festival_act is not None and festival_act not in gift_menu.actions():
        festival_act = None
    new_actions = []
    for kind, label in catalog.items():
        act = QAction(label, gift_menu)
        act.setEnabled(prev_enabled)
        act.triggered.connect(lambda checked=False, item=kind: shell.give_ordinary_gift(item))
        if festival_act is not None:
            gift_menu.insertAction(festival_act, act)
        else:
            gift_menu.addAction(act)
        new_actions.append(act)
    c.ordinary_gift_actions = new_actions
    shell._gift_menu_skin_sig = sig
    if festival_play is not None and callable(getattr(festival_play, "update_action", None)):
        festival_play.update_action()


def sync_sing_cover_menu_visibility(shell) -> None:
    """按 sing_local_enabled 动态挂接/隐藏右键与陪伴模式中的翻唱快捷入口（未开启时保持便携版零露出）。"""
    c = shell.controller
    enabled = bool(controller_settings(c).get("sing_local_enabled", False))

    menu = c.menu if hasattr(c, "menu") else None
    lib_act = c.cover_library_action if hasattr(c, "cover_library_action") else None
    g1_sep = c._group1_sep if hasattr(c, "_group1_sep") else None
    if menu is not None and lib_act is not None:
        in_menu = lib_act in menu.actions()
        if enabled and not in_menu:
            if g1_sep is not None and g1_sep in menu.actions():
                menu.insertAction(g1_sep, lib_act)
            else:
                menu.addAction(lib_act)
        elif not enabled and in_menu:
            menu.removeAction(lib_act)

    mode_menu = c.mode_menu if hasattr(c, "mode_menu") else None
    learn_act = c.cover_learn_action if hasattr(c, "cover_learn_action") else None
    if mode_menu is not None and learn_act is not None:
        mode_sep = c._mode_cover_sep if hasattr(c, "_mode_cover_sep") else None
        in_mode = learn_act in mode_menu.actions()
        if enabled and not in_mode:
            if mode_sep is None:
                mode_sep = mode_menu.addSeparator()
                c._mode_cover_sep = mode_sep
            elif mode_sep not in mode_menu.actions():
                mode_menu.addAction(mode_sep)
            mode_menu.addAction(learn_act)
        elif not enabled and in_mode:
            mode_menu.removeAction(learn_act)
            if mode_sep is not None and mode_sep in mode_menu.actions():
                mode_menu.removeAction(mode_sep)


def sync_temp_dnd_menu(shell_or_controller) -> None:
    """同步右键/托盘「临时免打扰」子菜单标题（实时倒计时）、档位勾选与取消项状态。"""
    c = shell_or_controller.controller if hasattr(shell_or_controller, "controller") else shell_or_controller
    if c is None:
        return
    dnd_menu = c.temp_dnd_menu if hasattr(c, "temp_dnd_menu") else None
    if dnd_menu is None:
        return
    snap = build_dnd_snapshot(c)
    actions = (c.temp_dnd_actions or {}) if hasattr(c, "temp_dnd_actions") else {}
    cancel_act = c.temp_dnd_cancel_action if hasattr(c, "temp_dnd_cancel_action") else None
    scene_mgr = c.scene_manager if hasattr(c, "scene_manager") else None
    selected = scene_mgr._temp_dnd_selected_minutes if (scene_mgr is not None and hasattr(scene_mgr, "_temp_dnd_selected_minutes")) else None
    if snap.temp_dnd_active:
        dnd_menu.setTitle(format_temp_dnd_label(snap.temp_dnd_remaining_sec))
        if cancel_act is not None:
            cancel_act.setEnabled(True)
        for mins, act in actions.items():
            act.setChecked(selected is not None and abs(float(mins) - float(selected)) < 0.5)
    else:
        dnd_menu.setTitle("临时免打扰")
        if cancel_act is not None:
            cancel_act.setEnabled(False)
        for act in actions.values():
            act.setChecked(False)


def _normalize_rhythm_data(raw) -> tuple[str, int, int] | None:
    """兼容 Qt QVariant 返回 list/tuple，归一化为 ('preset', low, high) 或 ('off', 0, 0)。"""
    if isinstance(raw, str):
        if raw.strip().lower() == "off":
            return ("off", 0, 0)
        return None
    if isinstance(raw, (tuple, list)) and len(raw) >= 1:
        kind = str(raw[0] or "").strip().lower()
        if kind == "off":
            return ("off", 0, 0)
        if kind == "preset" and len(raw) >= 3:
            try:
                low = max(1, min(180, int(raw[1])))
                high = max(low, min(240, int(raw[2])))
                return ("preset", low, high)
            except (TypeError, ValueError):
                return None
    return None


def sync_rhythm_menu(shell_or_controller) -> None:
    """同步右键「陪伴模式 → 互动节奏」子菜单中动作活跃度与主动搭话预设的勾选状态。"""
    c = shell_or_controller.controller if hasattr(shell_or_controller, "controller") else shell_or_controller
    if c is None:
        return
    settings = controller_settings(c)

    pace_actions = getattr(c, "pace_actions", None)
    if isinstance(pace_actions, dict) and pace_actions:
        cur_pace = str(settings.get("autonomy_pace", "balanced") or "balanced").strip().lower()
        if cur_pace not in _PACE_TOAST_LABELS:
            cur_pace = "balanced"
        for key, act in pace_actions.items():
            act.setChecked(key == cur_pace)

    proactive_actions = getattr(c, "proactive_rhythm_actions", None)
    proactive_group = getattr(c, "proactive_rhythm_group", None)
    if isinstance(proactive_actions, dict) and proactive_actions:
        proactive_on = bool(settings.get("proactive", True))
        proactive_chat_on = bool(settings.get("proactive_chat", True))
        target_key: tuple[str, int, int] | None
        if not proactive_on or not proactive_chat_on:
            target_key = ("off", 0, 0)
        else:
            try:
                low = int(settings.get("interval_min", 18))
                high = int(settings.get("interval_max", 35))
            except (TypeError, ValueError):
                low, high = 18, 35
            cand = ("preset", low, high)
            target_key = cand if cand in proactive_actions else None

        if target_key is None:
            if proactive_group is not None:
                proactive_group.setExclusive(False)
            for act in proactive_actions.values():
                act.setChecked(False)
            if proactive_group is not None:
                proactive_group.setExclusive(True)
        else:
            for key, act in proactive_actions.items():
                act.setChecked(key == target_key)


def _apply_rhythm_runtime_sync(shell, c, toast_text: str) -> None:
    """将右键菜单变更落盘、热同步行为引擎/自主节奏调度器、刷新已构建设置页并弹出轻提示。"""
    settings = controller_settings(c)
    saver = getattr(c, "save_settings_safe", None)
    if callable(saver):
        saver()
    else:
        store = getattr(c, "store", None)
        save_fn = getattr(store, "save_settings", None) if store is not None else None
        if callable(save_fn):
            save_fn()

    engine = getattr(c, "engine", None)
    if engine is not None and callable(getattr(engine, "set_settings", None)):
        engine.set_settings(behavior_settings(settings))

    import autonomy_scheduler
    sync_pace_fn = getattr(autonomy_scheduler, "sync_autonomy_pace", None)
    if callable(sync_pace_fn):
        sync_pace_fn(c)

    panel = peek_panel(c)
    if panel is not None and callable(getattr(panel, "sync_from_settings", None)):
        panel.sync_from_settings()

    sync_rhythm_menu(shell if shell is not None else c)

    toast_host = shell if shell is not None else getattr(c, "shell", None)
    toast_fn = getattr(toast_host, "show_desktop_toast", None) if toast_host is not None else None
    if callable(toast_fn) and toast_text:
        toast_fn(toast_text, duration_ms=2600)


def apply_autonomy_pace_from_menu(shell, pace: str) -> None:
    """右键快捷切换动作活跃度（lively / balanced / calm / still）并即时热生效。"""
    c = shell.controller if hasattr(shell, "controller") else shell
    if c is None or getattr(c, "closing", False):
        return
    clean_pace = str(pace or "balanced").strip().lower()
    if clean_pace not in _PACE_TOAST_LABELS:
        clean_pace = "balanced"
    settings = controller_settings(c)
    settings["autonomy_pace"] = clean_pace
    short = _PACE_TOAST_LABELS[clean_pace]
    _apply_rhythm_runtime_sync(shell, c, f"互动节奏：动作已设为{short}")


def apply_proactive_rhythm_from_menu(shell, data) -> None:
    """右键快捷切换主动搭话预设档位或关闭主动搭话，并即时热生效。"""
    c = shell.controller if hasattr(shell, "controller") else shell
    if c is None or getattr(c, "closing", False):
        return
    normalized = _normalize_rhythm_data(data)
    if normalized is None:
        return
    settings = controller_settings(c)
    kind, low, high = normalized
    if kind == "off":
        settings["proactive"] = False
        toast_text = "互动节奏：已关闭主动搭话"
    else:
        settings["proactive"] = True
        settings["proactive_chat"] = True
        settings["interval_min"] = low
        settings["interval_max"] = high
        short = _PROACTIVE_TOAST_LABELS.get(normalized, f"{low}–{high} 分")
        toast_text = f"互动节奏：搭话已设为{short}"
    _apply_rhythm_runtime_sync(shell, c, toast_text)


def build_context_menu(shell, *, menu_cls=_PaperMenu) -> _PaperMenu:
    """构建 4 分组宣纸圆角右键菜单，新建「花间时光」子菜单收纳花笺/周记/图鉴/日程，完整保留既有 Action 引用。"""
    c = shell.controller
    menu = menu_cls()
    c.menu = menu

    # 组 1（高频互动）
    c.chat_action = menu.addAction("和她聊天\tCtrl+Alt+M", c.open_chat)
    c.gift_menu = menu.addMenu("递给 Miku")
    c.ordinary_gift_actions = []
    shell._gift_menu_skin_sig = None
    c.gift_menu.aboutToShow.connect(shell.sync_gift_menu_for_skin)
    shell.sync_gift_menu_for_skin()
    c.picker_action = menu.addAction("来个小动作", c.open_action_picker)

    # 本机初音翻唱右键快捷入口（默认关闭零露出；仅 sing_local_enabled=True 时动态插入）
    c.cover_library_action = QAction("Miku 翻唱歌单", menu)
    c.cover_library_action.triggered.connect(lambda _checked=False: shell.open_cover_library())
    c.cover_learn_action = QAction("边听边学新歌", c.mode_menu if hasattr(c, "mode_menu") else menu)
    c.cover_learn_action.triggered.connect(lambda _checked=False: shell.open_learn_cover())

    c._group1_sep = menu.addSeparator()

    # 组 2（陪伴模式与专注）
    c.mode_menu = menu.addMenu("陪伴模式")
    c.mode_group = QActionGroup(c.mode_menu)
    c.mode_group.setExclusive(True)
    c.mode_actions = {}
    for key in ("normal", "sing"):
        action = c.mode_menu.addAction(MODES[key])
        action.setCheckable(True)
        action.setData(key)
        c.mode_group.addAction(action)
        c.mode_actions[key] = action
    c.focus_action = c.mode_menu.addAction("专注读书 · 番茄钟")
    c.focus_action.setCheckable(True)
    c.focus_action.setData("focus")
    c.mode_group.addAction(c.focus_action)
    c.mode_actions["focus"] = c.focus_action
    sleep_action = c.mode_menu.addAction(MODES["sleep"])
    sleep_action.setCheckable(True)
    sleep_action.setData("sleep")
    c.mode_group.addAction(sleep_action)
    c.mode_actions["sleep"] = sleep_action
    c.mode_group.triggered.connect(lambda action: c.set_mode(action.data()))

    c._mode_rhythm_sep = c.mode_menu.addSeparator()
    c.rhythm_menu = c.mode_menu.addMenu("互动节奏")
    c.pace_group = QActionGroup(c.rhythm_menu)
    c.pace_group.setExclusive(True)
    c.pace_actions = {}
    for pace_key, pace_label, _short in _PACE_MENU_ITEMS:
        pace_act = c.rhythm_menu.addAction(pace_label)
        pace_act.setCheckable(True)
        pace_act.setData(pace_key)
        c.pace_group.addAction(pace_act)
        c.pace_actions[pace_key] = pace_act
    c.pace_group.triggered.connect(lambda action: apply_autonomy_pace_from_menu(shell, str(action.data() or "balanced")))

    c.rhythm_menu.addSeparator()
    c.proactive_rhythm_group = QActionGroup(c.rhythm_menu)
    c.proactive_rhythm_group.setExclusive(True)
    c.proactive_rhythm_actions = {}
    for rhythm_data, rhythm_label, _short in _PROACTIVE_RHYTHM_ITEMS:
        rhythm_act = c.rhythm_menu.addAction(rhythm_label)
        rhythm_act.setCheckable(True)
        rhythm_act.setData(rhythm_data)
        c.proactive_rhythm_group.addAction(rhythm_act)
        c.proactive_rhythm_actions[rhythm_data] = rhythm_act
    c.proactive_rhythm_group.triggered.connect(lambda action: apply_proactive_rhythm_from_menu(shell, action.data()))

    def _refresh_rhythm_menu() -> None:
        sync_rhythm_menu(shell)

    menu.aboutToShow.connect(_refresh_rhythm_menu)
    c.mode_menu.aboutToShow.connect(_refresh_rhythm_menu)
    c.rhythm_menu.aboutToShow.connect(_refresh_rhythm_menu)
    sync_rhythm_menu(shell)

    c._mode_cover_sep = None
    c.cover_learn_action.setParent(c.mode_menu)
    menu.aboutToShow.connect(shell.sync_sing_cover_menu_visibility)
    c.mode_menu.aboutToShow.connect(shell.sync_sing_cover_menu_visibility)
    shell.sync_sing_cover_menu_visibility()

    c.skin_menu = menu.addMenu("装扮皮肤")
    c.skin_group = QActionGroup(c.skin_menu)
    c.skin_group.setExclusive(True)
    c.skin_actions = {}
    for key, label in available_skins_dict(_controller_assets_dir(c)).items():
        action = c.skin_menu.addAction(label)
        action.setCheckable(True)
        action.setData(key)
        c.skin_group.addAction(action)
        c.skin_actions[key] = action
    c.skin_group.triggered.connect(lambda action: c.set_skin(action.data()))

    c.work_action = menu.addAction("工作穿透模式\tCtrl+Alt+P", c.toggle_work_mode)
    c.work_action.setCheckable(True)
    c.work_mode_action = c.work_action

    menu.addSeparator()

    # 组 3（花间时光 + 设置 + 窗口工具）
    c.moments_menu = menu.addMenu("花间时光")
    c.daily_lot_action = c.moments_menu.addAction("每日花笺", c.open_daily_lot)
    c.weekly_letter_action = c.moments_menu.addAction(
        "花间周记",
        lambda _checked=False: shell.open_weekly_letter("week"),
    )
    c.codex_action = c.moments_menu.addAction(
        "花间图鉴",
        lambda _checked=False: shell.open_codex(),
    )
    c.agenda_action = c.moments_menu.addAction("日程与生日", c.open_agenda)

    c.settings_action = menu.addAction("陪伴设置", c.open_settings)
    c.window_menu = menu.addMenu("窗口与预览")
    c.preview_action = c.window_menu.addAction("动作预览", c.open_motion_preview)
    c.reset_pet_action = c.window_menu.addAction("回到右下角", c.reset_pet)
    c.pause_action = c.window_menu.addAction("安静陪伴", c.toggle_pause)
    c.pause_action.setCheckable(True)
    c.temp_dnd_menu = c.window_menu.addMenu("临时免打扰")
    c.temp_dnd_actions = {}
    for minutes, label in (
        (30, "30 分钟"),
        (60, "1 小时"),
        (120, "2 小时"),
    ):
        act = c.temp_dnd_menu.addAction(
            label,
            lambda _checked=False, mins=minutes: shell.set_temp_dnd(mins),
        )
        act.setCheckable(True)
        act.setData(minutes)
        c.temp_dnd_actions[minutes] = act
    c.temp_dnd_menu.addSeparator()
    c.temp_dnd_cancel_action = c.temp_dnd_menu.addAction(
        "取消免打扰",
        lambda _checked=False: shell.set_temp_dnd(None),
    )
    c.temp_dnd_cancel_action.setEnabled(False)
    menu.aboutToShow.connect(shell.sync_temp_dnd_menu)
    c.window_menu.aboutToShow.connect(shell.sync_temp_dnd_menu)
    c.temp_dnd_menu.aboutToShow.connect(shell.sync_temp_dnd_menu)
    shell.sync_temp_dnd_menu()
    c.hide_action = c.window_menu.addAction("暂时隐藏", lambda: c.set_hidden(not c.manual_hidden))
    c.window_menu.addSeparator()
    c.profile_backup_action = c.window_menu.addAction(
        "伴侣档案备份",
        lambda _checked=False: shell.open_profile_backup(),
    )
    c.patch_update_action = c.window_menu.addAction(
        "增量补丁更新",
        lambda _checked=False: shell.open_patch_updater(),
    )
    c.export_diag_action = c.window_menu.addAction(
        "导出诊断包",
        lambda _checked=False: shell.export_diagnostic_bundle(),
    )

    menu.addSeparator()

    # 组 4（退出 · 独立淡朱砂警示悬浮）
    c.quit_action = menu.addAction("退出 Miku", c.quit)
    c.quit_action.setProperty("miku_danger", True)

    return menu


__all__ = (
    "_PaperMenu",
    "apply_autonomy_pace_from_menu",
    "apply_proactive_rhythm_from_menu",
    "build_context_menu",
    "sync_gift_menu_for_skin",
    "sync_rhythm_menu",
    "sync_sing_cover_menu_visibility",
    "sync_temp_dnd_menu",
)

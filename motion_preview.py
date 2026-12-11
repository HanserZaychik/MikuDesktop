"""Local, interactive preview of the very same puppet used on the desktop."""
from copy import copy
from pathlib import Path
import math
import time
import weakref

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from behavior import TouchMood
from motion import MotionEngine
from rig import PuppetRenderer
from festival_costume import costume_rig
from companion import ACTION_LABELS


def _clone_preview_renderer(renderer):
    """浅拷贝骨骼复用贴图部件，同时隔离预览帧缓存避免与桌面主立绘互相冲刷。"""
    if not isinstance(renderer, PuppetRenderer):
        return renderer
    cloned = copy(renderer)
    cloned._scratch_pool = {}
    cloned._rim_buffers = {}
    cloned._last_render_sig = None
    cloned.last_image = QImage()
    cloned._head_key = None
    return cloned


def present_window(window, screen=None):
    screen = screen or window.screen() or QApplication.primaryScreen()
    area = screen.availableGeometry()
    if window.isMinimized():
        window.showNormal()
    else:
        window.show()
    frame = window.frameGeometry()
    if not area.contains(frame):
        window.move(max(area.left(), min(frame.x(), area.right()-frame.width()+1)),
                    max(area.top(), min(frame.y(), area.bottom()-frame.height()+1)))
    window.raise_()
    window.activateWindow()


class ActionPicker(QWidget):
    action_requested = Signal(str)
    preview_requested = Signal()
    tips_dismissed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("panel")
        self.setWindowTitle("Miku · 来个小动作")
        self.setMinimumSize(460, 340)
        self.resize(500, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(8)
        title = QLabel("让她来表演")
        title.setObjectName("title")
        layout.addWidget(title)
        self.hint = QLabel("点选动作，桌面上的 Miku 就会开始表演。")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        # 温柔彩蛋轻提示卡（关闭按钮使用 QToolButton 以免混入动作 QPushButton 集合）
        self.tips_card = QFrame(self)
        self.tips_card.setObjectName("easterTipCard")
        self.tips_card.setStyleSheet(
            "QFrame#easterTipCard { background: #eef7f2; border: 1px solid #cce2d6; border-radius: 10px; }"
            "QLabel#easterTipText { color: #366659; font-size: 12px; background: transparent; }"
            "QToolButton#easterTipClose { background: transparent; border: 0; border-radius: 10px; "
            "color: #6a8d82; font-size: 14px; font-weight: bold; padding: 0; }"
            "QToolButton#easterTipClose:hover { background: #dcece3; color: #28564a; }"
        )
        tips_row = QHBoxLayout(self.tips_card)
        tips_row.setContentsMargins(10, 7, 8, 7)
        tips_row.setSpacing(6)
        self.tips_label = QLabel(
            "小秘密：轻摸她的头、连摸三下看她气鼓鼓再慢慢顺毛，或把她拖到顶边荡秋千、贴侧边探头♪",
            self.tips_card,
        )
        self.tips_label.setObjectName("easterTipText")
        self.tips_label.setWordWrap(True)
        self.tips_close_button = QToolButton(self.tips_card)
        self.tips_close_button.setObjectName("easterTipClose")
        self.tips_close_button.setText("×")
        self.tips_close_button.setFixedSize(22, 22)
        self.tips_close_button.setToolTip("不再显示这条小秘密提示")
        self.tips_close_button.setCursor(Qt.PointingHandCursor)
        self.tips_close_button.clicked.connect(self.dismiss_tips)
        tips_row.addWidget(self.tips_label, 1)
        tips_row.addWidget(self.tips_close_button, 0, Qt.AlignTop)
        layout.addWidget(self.tips_card)

        self.grid = QGridLayout()
        self.grid.setSpacing(8)
        self._action_buttons = []
        layout.addLayout(self.grid)
        self.status = QLabel("选一个动作就开始。")
        self.status.setWordWrap(True)
        self.status.setObjectName("status")
        layout.addWidget(self.status)
        self.preview_button = QPushButton("打开动作预览")
        self.preview_button.clicked.connect(lambda checked=False: self.preview_requested.emit())
        layout.addWidget(self.preview_button)
        self.set_actions(ACTION_LABELS, show_preview=True)

    def set_tips_dismissed(self, dismissed: bool):
        """按持久化偏好切换互动彩蛋轻提示卡显示状态，并重新匹配窗口高度。"""
        self.tips_card.setVisible(not bool(dismissed))
        self.layout().activate()
        hint_size = self.sizeHint()
        self.setMinimumSize(max(460, min(500, hint_size.width())), hint_size.height())
        if self.height() < hint_size.height():
            self.resize(max(self.width(), 500, hint_size.width()), hint_size.height())

    def dismiss_tips(self):
        """永久关闭互动彩蛋轻提示卡并通知宿主持久化。"""
        if not self.tips_card.isHidden():
            self.set_tips_dismissed(True)
        self.tips_dismissed.emit()

    def set_actions(self, actions_dict, *, show_preview=True, hint=None):
        """按当前装扮皮肤动态切换可点播的动作按钮列表。"""
        while self._action_buttons:
            btn = self._action_buttons.pop()
            self.grid.removeWidget(btn)
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
        if hint is not None:
            self.hint.setText(hint)
        else:
            self.hint.setText("点选动作，桌面上的 Miku 就会开始表演。")
        count = len(actions_dict)
        if count == 9:
            cols = 3
        elif count > 6:
            cols = 4
        else:
            cols = max(1, min(3, count))
        for col in range(4):
            self.grid.setColumnStretch(col, 1 if col < cols else 0)
        for index, (action, label) in enumerate(actions_dict.items()):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, value=action: self.action_requested.emit(value))
            self.grid.addWidget(button, index // cols, index % cols)
            self._action_buttons.append(button)
        self.preview_button.setVisible(bool(show_preview))
        self.layout().activate()
        hint_size = self.sizeHint()
        min_h = max(360 if len(actions_dict) > 12 else 280, hint_size.height())
        self.setMinimumSize(max(460, min(500, hint_size.width())), hint_size.height())
        self.resize(max(self.width(), 500, hint_size.width()), min_h)

    def set_renderer(self, renderer):
        """同步桌面当前皮肤骨骼基座至预览舞台。"""
        self.stage.set_base_renderer(renderer)

    def present(self, screen=None):
        present_window(self, screen)

    def closeEvent(self, event):
        event.ignore()
        self.hide()


class PreviewStage(QWidget):
    action_changed = Signal(str)
    CARRY_DURATION = 15.4
    CARRY_CUES = (
        (0.0, True, 0.0, 0.0, "刚拎起来 · 眯眼撒娇"),
        (.8, True, 110.0, 0.0, "轻拎向右 · 发梢跟随"),
        (2.2, True, -110.0, 0.0, "换个方向 · 身体回摆"),
        (3.6, True, 0.0, 0.0, "悬在半空 · 有点想下来了"),
        (7.6, True, 0.0, 65.0, "慢慢放下"),
        (8.1, False, 0.0, 0.0, "松手 · 轻轻落稳"),
        (9.3, False, 0.0, 0.0, "站稳了 · 还嘟着嘴"),
        (14.9, False, 0.0, 0.0, "脸颊放松了"),
    )
    TOUCH_DURATION = 25.6
    TOUCH_CUES = (
        (0.0, "pat", "轻摸一下"),
        (.85, "pat", "再摸一下"),
        (1.7, "pat", "第三下 · 轻轻蹙眉"),
        (2.55, "pat", "拢住袖子 · 鼓腮别过脸"),
        (3.1, "", "还在生气 · 瞥你一眼"),
        (4.4, "", "停手 · 脸颊慢慢放松"),
        (10.2, "lift", "刚拎起来 · 眯眼撒娇"),
        (13.7, "", "一直拎着 · 想下来了"),
        (14.4, "", "拎久了 · 蹬一下脚"),
        (17.8, "", "鼓着腮等你放手"),
        (18.1, "release", "落稳了 · 还嘟着嘴"),
        (24.4, "", "慢慢平静下来"),
    )
    FLOW_DURATION = 21.0
    FLOW_CUES = (
        (0.0, "greet", False, "抬手 · 轻轻招呼"),
        (3.0, "none", True, "起步 · 重心跟随"),
        (6.5, "greet", False, "收步 · 接上招手"),
        (7.6, "nod", False, "招手接点头"),
        (9.4, "stretch", False, "伸展 · 袖口跟随"),
        (10.4, "curious", False, "伸展接张望"),
        (13.6, "none", True, "再次起步 · 自然转身"),
        (16.6, "hop", False, "停下 · 开心小跳"),
        (18.5, "none", False, "站稳 · 发梢慢慢落下"),
    )

    def __init__(self, assets, parent=None, *, renderer=None):
        super().__init__(parent)
        self.setMinimumHeight(340)
        self._source_renderer_ref = None
        self._source_variant_key = ""
        if renderer is not None:
            self._track_source_renderer(renderer)
            self.base_renderer = _clone_preview_renderer(renderer)
        else:
            self.base_renderer = PuppetRenderer(Path(assets))
        self.renderer = self.base_renderer
        self.festival = ""
        self.motion = MotionEngine()
        self.mode = "idle"
        self.action = "none"
        self.next_action_at = 0.0
        self.showcase_index = 0
        self.flow_time = 0.0
        self.flow_cue = -1
        self.carry_time = 0.0
        self.carry_cue = -1
        self.demo_carry_x = self.demo_carry_y = 0.0
        self.touch_mood = TouchMood()
        self.touch_time = 0.0
        self.touch_cue = -1
        self.label_action = False
        self.velocity = 0.0
        self.direction = 1
        self.position = self._centered_x()
        self.last_time = time.monotonic()
        self.pose = self.motion.update(0)
        self.image = None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.advance)
        self.setMouseTracking(True)
        self.gaze = (0, 0)

    def _draw_size(self) -> float:
        return float(min(350, max(1, self.height() - 20)))

    def _centered_x(self, draw_size: float | None = None) -> float:
        size = self._draw_size() if draw_size is None else float(draw_size)
        return max(0.0, (self.width() - size) * 0.5)

    def _is_locomotion_mode(self) -> bool:
        return self.mode in ("walk", "flow")

    def _track_source_renderer(self, renderer):
        try:
            self._source_renderer_ref = weakref.ref(renderer)
        except TypeError:
            self._source_renderer_ref = None
        self._source_variant_key = str(getattr(renderer, "skin_variant_key", "") or "")

    def set_base_renderer(self, renderer):
        """同步外部当前皮肤基座（如明制冬装/花间汉服）至预览舞台，并保留节日装状态。"""
        if renderer is None:
            return
        variant_key = str(getattr(renderer, "skin_variant_key", "") or "")
        prev_src = self._source_renderer_ref() if self._source_renderer_ref is not None else None
        if prev_src is renderer and variant_key == self._source_variant_key:
            return
        self._track_source_renderer(renderer)
        self.base_renderer = _clone_preview_renderer(renderer)
        self.renderer = costume_rig(self.base_renderer, self.festival) if self.festival else self.base_renderer
        self.image = None
        self.update()

    def set_festival(self, key):
        if self.festival != key:
            self.renderer = costume_rig(self.base_renderer, key) if key else self.base_renderer
            self.festival = key
            self.image = None
            self.update()

    def set_mode(self, mode):
        self.mode = mode
        if mode == "showcase":
            self.next_action_at = 0.0
            self.showcase_index = 0
        elif mode == "flow":
            self.flow_time = 0.0
            self.flow_cue = -1
        elif mode in ("carry", "touch"):
            self.carry_time = 0.0
            self.carry_cue = -1
            self.demo_carry_x = self.demo_carry_y = 0.0
            self.touch_time = 0.0
            self.touch_cue = -1
            self.touch_mood.reset()
            self.action = "none"
            self.velocity = 0.0
            self.gaze = (0, 0)
        if not self._is_locomotion_mode():
            self.velocity = 0.0
            self.position = self._centered_x()
        else:
            size = self._draw_size()
            left = min(20.0, max(0.0, (self.width() - size) * 0.5))
            right = max(left, self.width() - size - 20.0)
            if mode == "flow":
                self.velocity = 0.0
                self.direction = 1
                self.position = self._centered_x(size)
            self.position = max(left, min(right, self.position))

    def trigger(self, action, label=None):
        if action in ACTION_LABELS:
            self.motion.update(0, action="none")
            self.action = action
            self.next_action_at = time.monotonic()+MotionEngine.ACTION_DURATIONS.get(action, .4)+1.0
            self.label_action = True
            self.action_changed.emit(label or ACTION_LABELS[action])

    def advance_touch(self, dt):
        t = self.touch_time
        cue = max(i for i, item in enumerate(self.TOUCH_CUES) if t >= item[0])
        if cue != self.touch_cue:
            if cue == 0:
                self.touch_mood.reset()
            _, event, label = self.TOUCH_CUES[cue]
            if event == "pat":
                self.touch_mood.pat(t)
            elif event == "lift":
                self.touch_mood.begin_drag(t)
            elif event == "release":
                self.touch_mood.end_drag(t)
            if event == "pat" and self.touch_mood.level(t) == 0:
                self.trigger("headpat", label)
            else:
                self.action_changed.emit(label)
            self.touch_cue = cue
        self.touch_time = (t + dt) % self.TOUCH_DURATION
        return self.touch_mood.held_since is not None, self.touch_mood.level(t)

    def advance(self):
        now = time.monotonic()
        dt = min(.05, max(0, now-self.last_time))
        self.last_time = now
        if self.mode == "showcase" and now >= self.next_action_at and getattr(self.pose, "action_mix", 0) < .01:
            catalog = list(ACTION_LABELS)
            self.trigger(catalog[self.showcase_index % len(catalog)])
            self.showcase_index += 1
        size = self._draw_size()
        walking = self.mode == "walk"
        carrying = False
        irritation = 0.0
        carry_x = carry_y = 0.0
        if self.mode == "touch":
            carrying, irritation = self.advance_touch(dt)
        if self.mode == "carry":
            cue = max(i for i, item in enumerate(self.CARRY_CUES) if self.carry_time >= item[0])
            _, carrying, target_x, target_y, label = self.CARRY_CUES[cue]
            if self.carry_time < .3:
                target_y = -80.0*(1-self.carry_time/.3)
            # Match the desktop's pointer-velocity filtering. Only the pose
            # receives these inputs; the preview stays in one place to compare.
            blend = min(1.0, dt*14.0)
            self.demo_carry_x += (target_x-self.demo_carry_x)*blend
            self.demo_carry_y += (target_y-self.demo_carry_y)*blend
            if carrying:
                carry_x, carry_y = self.demo_carry_x, self.demo_carry_y
            if cue != self.carry_cue:
                if cue == 0:
                    self.touch_mood.reset()
                if carrying and self.touch_mood.held_since is None:
                    self.touch_mood.begin_drag(self.carry_time)
                elif not carrying and self.touch_mood.held_since is not None:
                    self.touch_mood.end_drag(self.carry_time)
                self.action_changed.emit(label)
                self.carry_cue = cue
            irritation = self.touch_mood.level(self.carry_time)
            self.carry_time = (self.carry_time+dt) % self.CARRY_DURATION
        if self.mode == "flow":
            cue = max(i for i, item in enumerate(self.FLOW_CUES) if self.flow_time >= item[0])
            _, action, walking, label = self.FLOW_CUES[cue]
            if cue != self.flow_cue:
                if action != "none":
                    self.trigger(action)
                self.action_changed.emit(label)
                self.flow_cue = cue
            self.flow_time = (self.flow_time+dt) % self.FLOW_DURATION
        if not self._is_locomotion_mode():
            # 静态展示模式始终随画布宽度动态水平居中，避免偏左
            self.velocity = 0.0
            self.position = self._centered_x(size)
            traveled_speed = 0.0
        else:
            # Match the walking input to real travel, including a resized narrow
            # stage. The feet must not keep walking when the image cannot move.
            left = min(20.0, max(0.0, (self.width()-size)/2))
            right = max(left, self.width()-size-20.0)
            self.position = max(left, min(right, self.position))
            if right-left < 1:
                self.velocity = 0.0
                walking = False
            if self.direction > 0 and self.position >= right-.2:
                self.direction = -1
            elif self.direction < 0 and self.position <= left+.2:
                self.direction = 1
            distance = right-self.position if self.direction > 0 else self.position-left
            desired = self.direction*min(32.0, math.sqrt(160*max(0, distance))) if walking else 0
            self.velocity += max(-80*dt, min(80*dt, desired-self.velocity))
            previous_position = self.position
            self.position = max(left, min(right, self.position+self.velocity*dt))
            traveled_speed = (self.position-previous_position)/dt if dt > 0 else 0.0
        expression = "sleepy" if self.mode == "sleepy" else "idle"
        self.pose = self.motion.update(dt, locomotion_speed=traveled_speed/(size/300), gaze=self.gaze,
            expression=expression, action=self.action, action_strength=2.0, dragging=carrying, irritation=irritation,
            carry_speed=carry_x/(size/300), carry_speed_y=carry_y/(size/300))
        self.action = "none"
        if self.mode not in ("showcase", "flow", "carry", "touch") and self.label_action and now >= self.next_action_at and getattr(self.pose, "action_mix", 0) < .01:
            self.label_action = False
            self.action_changed.emit({"walk": "散步", "sleepy": "打盹"}.get(self.mode, "自然待机"))
        self.image = self.renderer.render(size, self.pose, self.devicePixelRatioF())
        if self.motion.fufu_active and self.isVisible():
            self.repaint()
        else:
            self.update()
        interval = 33 if size*self.devicePixelRatioF() > 650 else 16
        if interval != self.timer.interval():
            self.timer.setInterval(interval)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = self._draw_size()
        if not self._is_locomotion_mode():
            self.position = self._centered_x(size)
        else:
            left = min(20.0, max(0.0, (self.width() - size) * 0.5))
            right = max(left, self.width() - size - 20.0)
            self.position = max(left, min(right, self.position))

    def showEvent(self, event):
        if not self._is_locomotion_mode():
            self.position = self._centered_x()
        self.last_time = time.monotonic()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def mouseMoveEvent(self, event):
        x, y = event.position().x(), event.position().y()
        size = min(350, self.height()-20)
        head_x = self.position+size*.5
        head_y = self.height()-size+size*.31
        self.gaze = (max(-1, min(1, (x-head_x)/(size*.72))),
                     max(-1, min(1, (y-head_y)/(size*.63))))

    def leaveEvent(self, event):
        self.gaze = (0, 0)
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        gradient = QLinearGradient(0, 0, 0, self.height())
        gradient.setColorAt(0, QColor("#f0f7f0"))
        gradient.setColorAt(1, QColor("#e0eee5"))
        painter.setBrush(gradient)
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(QRectF(self.rect()), 18, 18)
        if self.image is not None:
            draw_x = self._centered_x() if not self._is_locomotion_mode() else self.position
            painter.drawImage(QPointF(draw_x, self.height()-self.image.height()/self.image.devicePixelRatio()), self.image)


class MotionPreview(QWidget):
    def __init__(self, assets, renderer=None):
        super().__init__()
        self.setObjectName("panel")
        self.setWindowTitle("Miku · 动作预览")
        self.resize(640, 720)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        title = QLabel("微风里的陪伴")
        title.setObjectName("title")
        layout.addWidget(title)
        hint = QLabel("选一个小动作单独播放，也可以观看摸头和拖动时的连续反应。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.stage = PreviewStage(assets, self, renderer=renderer)
        layout.addWidget(self.stage, 1)
        controls = QHBoxLayout()
        self.mode = QComboBox()
        for label, value in (("自然待机", "idle"), ("散步与转身", "walk"), ("安静打盹", "sleepy"), ("依次展示全部动作", "showcase"), ("走路与动作衔接", "flow"), ("拎起与放下", "carry"), ("连续摸头与久拎", "touch")):
            self.mode.addItem(label, value)
        self.mode.currentIndexChanged.connect(lambda _: self.stage.set_mode(self.mode.currentData()))
        controls.addWidget(self.mode)
        self.current_action = QLabel(f"共 {len(ACTION_LABELS)} 个小动作")
        self.current_action.setObjectName("hint")
        self.stage.action_changed.connect(lambda label: self.current_action.setText("正在："+label))
        controls.addWidget(self.current_action)
        layout.addLayout(controls)
        actions = QGridLayout()
        for index, (action, label) in enumerate(ACTION_LABELS.items()):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, value=action: self.play_action(value))
            actions.addWidget(button, index//4, index%4)
        layout.addLayout(actions)
        demonstrations = QHBoxLayout()
        for label, mode in (("拎起与放下", "carry"), ("连续摸头与久拎", "touch")):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, value=mode: self.play_demo(value))
            demonstrations.addWidget(button)
        layout.addLayout(demonstrations)
        self.mode.setCurrentIndex(3)

    def set_renderer(self, renderer):
        """同步桌面当前皮肤骨骼基座至预览舞台。"""
        self.stage.set_base_renderer(renderer)

    def present(self, screen=None):
        """Restore an existing preview and keep it reachable after monitor changes."""
        present_window(self, screen)
        # showEvent may already have fired while minimized on some platforms.
        self.stage.last_time = time.monotonic()
        self.stage.timer.start()

    def play_action(self, action):
        self.mode.setCurrentIndex(0)
        self.stage.trigger(action)

    def play_demo(self, mode):
        if self.mode.currentData() == mode:
            self.stage.set_mode(mode)
        else:
            self.mode.setCurrentIndex(self.mode.findData(mode))

    def closeEvent(self, event):
        event.ignore()
        self.hide()

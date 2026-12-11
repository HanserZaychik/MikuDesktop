"""A short, independent rehearsal of the pet's clothing and surroundings."""
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QDialog

from festival_calendar import FESTIVAL_NAMES
from festival_costume import costume_rig
from festival_scene import festival_preview_rect, paint_festival_preview
from hand_fan import FanMotion, render_fanning
from motion import MotionEngine
from rig import PuppetRenderer
from seasonal import SHELTER_WEATHER, UMBRELLA_CLOSE_SECONDS, umbrella_progress
from seasonal_art import paint_weather_frame, shelter_pose
from shelter_arm import release_weather_art, render_sheltered
from solar_inscription import inscription_size, paint_preview_inscription
from solar_terms import TERM_NAMES


class SeasonPreview(QDialog):
    ACTOR_WIDTH = 300

    def __init__(self, assets, parent):
        super().__init__(parent, Qt.Tool | Qt.WindowCloseButtonHint)
        self.margin_left = 0
        self.margin_top = 0
        self.setFixedSize(self.ACTOR_WIDTH, self.ACTOR_WIDTH+14)
        self.base_renderer = PuppetRenderer(assets)
        self.renderer = self.base_renderer
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.kind = ""
        self.hand_fan = FanMotion()

    def present(self, kind, title):
        if self.kind != kind:
            release_weather_art(self.renderer)
            self.renderer = costume_rig(self.base_renderer, kind) if kind in FESTIVAL_NAMES else self.base_renderer
        self.kind = kind
        if kind in FESTIVAL_NAMES:
            bounds = festival_preview_rect(self.ACTOR_WIDTH)
            self.margin_left, self.margin_top = -bounds.x(), -bounds.y()
            self.setFixedSize(bounds.size())
        else:
            self.margin_left = inscription_size(self.ACTOR_WIDTH).width()+4 if kind in TERM_NAMES else 0
            self.margin_top = 0
            self.setFixedSize(self.ACTOR_WIDTH+self.margin_left, self.ACTOR_WIDTH+14)
        self.timer.setInterval(16 if kind == "heat" else 33)
        self.setWindowTitle(title)
        self.motion = MotionEngine()
        self.pose = self.motion.pose
        self.start = self.previous = time.monotonic()
        self.elapsed = self.opening = 0.
        self.hand_fan.reset()
        self.showNormal()
        self.raise_()
        self.timer.start()
        self.update()

    def advance(self):
        now = time.monotonic()
        dt = min(.08, max(0., now - self.previous))
        self.previous = now
        self.elapsed = now - self.start
        if self.elapsed >= 12.:
            self.close()
            return
        lowering = self.elapsed - (12.-UMBRELLA_CLOSE_SECONDS-.25)
        if self.kind in SHELTER_WEATHER:
            self.opening = (umbrella_progress(1., False, lowering) if lowering > 0.
                            else umbrella_progress(0., True, self.elapsed))
        elif self.kind == "heat":
            self.hand_fan.preview_at(self.elapsed, 12.)
        breeze = self.kind == "wind" or self.kind.startswith("breeze_")
        self.pose = shelter_pose(self.motion.update(dt, breeze=breeze), self.opening)
        self.update()

    def paintEvent(self, event):
        size = self.ACTOR_WIDTH
        if self.hand_fan.lift:
            actor = render_fanning(self.renderer,size,self.pose,self.hand_fan,self.devicePixelRatioF())
        else:
            actor = render_sheltered(self.renderer,size,self.pose,self.opening,self.devicePixelRatioF())
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#f4f4ed"))
            p.translate(self.margin_left, self.margin_top)
            if self.kind in FESTIVAL_NAMES:
                paint_festival_preview(p, size, self.kind, self.elapsed)
                p.drawImage(0, 0, actor)
                return
            paint_weather_frame(p, size, self.kind, self.elapsed, self.pose, self.opening, actor)
            if self.margin_left:
                paint_preview_inscription(p, size, self.kind, reserved_left=self.margin_left)

    def hideEvent(self, event):
        self.timer.stop()
        release_weather_art(self.renderer)
        self.renderer = self.base_renderer
        self.kind = ""
        super().hideEvent(event)

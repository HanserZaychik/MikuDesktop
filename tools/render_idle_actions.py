"""Export all four ordinary daytime performances through the desktop playback path."""
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QLinearGradient, QPainter
from PySide6.QtWidgets import QApplication
from companion import ACTION_LABELS
from idle_choreography import DURATIONS, SCENES
from motion import MotionEngine
from rig import PuppetRenderer


FPS = 30
# Times are measured from action onset. The closeups use 512px rig space.
SCENES_TO_SHOW = (
    ("catch_petal", "#f7e9e4", 2.74, QRectF(188, 95, 268, 263)),
    ("tap_rhythm", "#eff0e4", 1.80, QRectF(91, 186, 323, 291)),
    ("skirt_turn", "#e4eee7", 1.94, QRectF(145, 338, 235, 163)),
    ("blow_pinwheel", "#e3eeee", 3.35, QRectF(166, 111, 242, 247)),
)


def wash(painter, rect, tint):
    color = QLinearGradient(rect.topLeft(), rect.bottomRight())
    color.setColorAt(0., QColor("#faf8f3"))
    color.setColorAt(1., QColor(tint))
    painter.fillRect(rect, color)


def label(painter, rect, name, font_size):
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(font_size)
    font.setWeight(QFont.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor("#38554e"))
    painter.drawText(rect, Qt.AlignCenter, ACTION_LABELS[name])


def export_skirt_clip(movie, target):
    first = 0
    for name, *_ in SCENES_TO_SHOW:
        count = round((DURATIONS[name]+1.1)*FPS)
        if name == "skirt_turn":
            break
        first += count
    trim = f"trim=start_frame={first}:end_frame={first+count},setpts=PTS-STARTPTS"
    subprocess.run(["ffmpeg","-v","error","-y","-i",str(movie),"-an","-vf",trim,
                    "-c:v","libx264","-crf","14","-preset","fast","-pix_fmt","yuv420p",
                    "-movflags","+faststart",str(target)],check=True)


def export(target):
    app = QApplication.instance() or QApplication([])
    fonts = Path(os.environ["SystemRoot"])/"Fonts"
    for filename in ("msyh.ttc", "msyhbd.ttc"):
        if QFontDatabase.addApplicationFont(str(fonts/filename)) < 0:
            raise RuntimeError(f"Could not load Chinese preview labels from {filename}")
    rig = PuppetRenderer(ROOT/"assets")
    w, h = 972, 608
    sheet = QImage(620, 660, QImage.Format_ARGB32_Premultiplied)
    sheet.fill(QColor("#f8f7f2"))
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        movie = Path(tmp)/"idle-actions.mp4"
        still = Path(tmp)/"idle-actions-preview.png"
        frames = 0
        encoder = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo",
            "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-", "-an",
            "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(movie)], stdin=subprocess.PIPE)
        try:
            for index, (name, tint, mark, detail) in enumerate(SCENES_TO_SHOW):
                engine = MotionEngine(random.Random(39))
                captured = False
                for tick in range(round((DURATIONS[name]+1.1)*FPS)):
                    pose = engine.update(1/FPS, action=name if tick==8 else "none", action_strength=1.)
                    figure = rig.render(512, pose, 1.5)
                    figure.setDevicePixelRatio(1.)
                    frame = QImage(w, h, QImage.Format_RGBA8888)
                    with QPainter(frame) as p:
                        p.setRenderHints(QPainter.SmoothPixmapTransform|QPainter.TextAntialiasing)
                        wash(p, QRectF(0,0,w,h), tint)
                        p.drawImage(QRectF(15,12,512,526), figure)
                        zoom = min(416/detail.width(), 490/detail.height())
                        close = QRectF(755-detail.width()*zoom/2, 265-detail.height()*zoom/2,
                                       detail.width()*zoom, detail.height()*zoom)
                        source = QRectF(detail.x()*1.5, (detail.y()+5)*1.5,
                                        detail.width()*1.5, detail.height()*1.5)
                        p.drawImage(close, figure, source)
                        label(p, QRectF(0, 547, w, 43), name, 26)
                    encoder.stdin.write(frame.constBits())
                    frames += 1
                    if not captured and pose.idle_scene==SCENES[name] and pose.idle_elapsed>=mark:
                        native = rig.render(270, pose)
                        x, y = (index%2)*310, (index//2)*330
                        with QPainter(sheet) as p:
                            p.setRenderHint(QPainter.TextAntialiasing)
                            wash(p, QRectF(x+4, y+4, 302, 322), tint)
                            p.drawImage(QPointF(x+20, y+7), native)
                            label(p, QRectF(x+4, y+284, 302, 34), name, 20)
                        captured = True
                if not captured:
                    raise RuntimeError(f"Missing sampled action {name}")
        finally:
            encoder.stdin.close()
            if encoder.wait():
                raise RuntimeError("Could not encode the idle preview")
        if not sheet.save(str(still)):
            raise RuntimeError("Could not write the idle preview sheet")
        clip = Path(tmp)/"skirt-step.mp4"
        export_skirt_clip(movie,clip)
        movie.replace(target/movie.name)
        clip.replace(target/clip.name)
        still.replace(target/still.name)
    print(f"{frames} frames, {FPS} fps, {w}x{h}; four native 270px samples")


if __name__ == "__main__":
    export(ROOT)

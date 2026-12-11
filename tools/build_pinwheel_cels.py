"""Author the pinwheel exposure book from the original layered Miku and pencil cels.

Run with the desktop's Python (PySide6) using tools/build_pinwheel_cels.py.
No cross-dissolves, optical flow or cross-drawing warps are used. Festival
exporters may pass costume_rig(...) to PinwheelDrawings and call render_pair.
"""
from __future__ import annotations

import argparse
from dataclasses import astuple, dataclass
import json
import os
from pathlib import Path
import sys
from zipfile import ZIP_STORED, ZipFile

from PySide6.QtCore import QBuffer, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QTransform

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from idle_choreography import Scene
from idle_exposures import STEPS, pairs_for
from motion import Pose
from rig import PuppetRenderer
from shelter_arm import _Costume, _drawings

SIZE = 512
FMT = QImage.Format_ARGB32_Premultiplied
ASSETS = ROOT / "assets"


@dataclass(frozen=True)
class Beat:
    reach: float
    head_angle: float
    head_x: float
    head_y: float
    gaze: float
    lips: float
    vowel_width: float
    arm_angle: float
    hub_x: float
    hub_y: float


# Rest, pick the paper wheel from her sleeve, inhale, blow, watch it coast.
# Replaying 2 -> 3 is a second breath, with the same toy and closed grip.
BEATS = (
    Beat(0., 0., 0., 0., 0., 0., .90, 0., 315.4, 254.),
    Beat(.51, 1.5, .5, .5, .50, .08, .89, 3.4, 318.1, 219.),
    Beat(1., 2.4, 1.4, -.35, .83, .26, .67, 14., 327.2, 204.8),
    Beat(1., 6.5, 2.6, 1.45, .91, .52, .35, 11., 324.9, 204.0),
    Beat(1., 1.2, .3, -.45, .65, .0, .89, 20., 331.5, 206.7),
)


def interpolate(a, b, t):
    return Beat(*(x + (y - x) * t for x, y in zip(astuple(BEATS[a]), astuple(BEATS[b]))))


def arm_matrix(angle):
    matrix = QTransform()
    matrix.translate(310.2, 248.1)
    matrix.rotate(angle)
    matrix.translate(-310.2, -248.1)
    return matrix


def blank():
    image = QImage(SIZE, SIZE, FMT)
    image.fill(Qt.transparent)
    return image


def xy(point):
    return [round(point.x(), 2), round(point.y(), 2)]


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class PinwheelDrawings:
    def __init__(self, rig):
        self.rig = rig
        self.sleeve_rig = _Costume(rig)
        self.arm_cels = _drawings(rig.directory)
        self.source = rig.directory / "umbrella-cels"
        self.rest = blank()
        with QPainter(self.rest) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            rig.paint(p, Pose())
        self.bare = blank()
        with QPainter(self.bare) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            pose = Pose()
            rig._foot(p, "left", pose)
            rig._foot(p, "right", pose)
            rig._hair(p, "left_hair", pose.hair_left, pose)
            rig._hair(p, "right_hair", pose.hair_right, pose)
            self.sleeve_rig.rig._body(p, pose)

    @staticmethod
    def face(beat):
        return Pose(head_angle=beat.head_angle, head_x=beat.head_x, head_y=beat.head_y,
                    gaze_x=beat.gaze, gaze_y=.08*beat.gaze, mouth_open=beat.lips,
                    sung_vowel_width=beat.vowel_width)

    def sleeve(self, beat):
        return min(self.arm_cels, key=lambda cel: abs(cel.phase - beat.reach))

    @staticmethod
    def shaft(p, tip, base, visibility):
        # The short bamboo handle is painted under the fingers in the sleeve
        # exposure. Only extend its upper end. The pin at the other end is
        # drawn by the player so the piece of paper can spin independently.
        if visibility < .001:
            return
        p.save()
        p.setOpacity(visibility)
        for color, width in (("#837b5d", 3.1), ("#e0d2ac", 1.8)):
            p.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(tip, base)
        p.restore()

    @staticmethod
    def breath_strokes(p, mouth, strength):
        # Two short, tapered pencil marks in the gap between her lips and the
        # folded paper. They follow the exhale without crossing either drawing.
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(mouth + QPointF(8. + 3.*strength, .4))
        p.scale(.55+.45*strength, .78+.22*strength)
        p.setOpacity(.78*strength)
        wind = QPainterPath(QPointF(0., .3))
        wind.cubicTo(5., -2.6, 10., -1.1, 16.5, -1.4)
        wind.moveTo(8., 3.2)
        wind.quadTo(12., 4.4, 15.4, 3.4)
        for color, width in (("#fff9e6", 2.8), ("#8ba8a2", 1.15)):
            p.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(wind)
        p.restore()

    def render_pair(self, a, b, t):
        beat = interpolate(a, b, t)
        if beat.reach < .0001:
            return self.rest.copy()
        cel = self.sleeve(beat)
        arm = arm_matrix(beat.arm_angle)
        image = self.bare.copy()
        with QPainter(image) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.save()
            p.setWorldTransform(arm, True)
            self.sleeve_rig.draw(p, cel, self.source)
            p.restore()
            pose = self.face(beat)
            self.rig._head(p, pose, False)
            breath = max(0., (beat.lips-.29)/(.52-.29))
            if breath:
                self.breath_strokes(p, self.rig._head_transform(pose).map(QPointF(258., 200.)),
                                    breath)
            # Draw the upper stem in front of the hanging turquoise side lock.
            # Both endpoints are interpolated in the same coordinate system as
            # the player's independently spinning rotor, including interruptions.
            bottom = cel.shaft_top + QPointF(0., 1.3) if cel.shaft_top else QPointF(315.4, 260.)
            shown = (1.-t if a else 0.) + (t if b else 0.)
            self.shaft(p, QPointF(beat.hub_x, beat.hub_y), arm.map(bottom), shown)
        return image

    def anchors(self, key):
        beat = BEATS[key]
        head = self.rig._head_transform(self.face(beat))
        arm = arm_matrix(beat.arm_angle)
        cel = self.sleeve(beat)
        manifest = json.loads((self.source / "rig.json").read_text(encoding="utf-8"))
        palm = next(row["palm"] for row in manifest["frames"] if row["file"] == cel.file)
        return dict(eye=xy(head.map(QPointF(256., 171.))), left_eye=xy(head.map(QPointF(226., 171.))),
                    right_eye=xy(head.map(QPointF(287., 171.))), chin=xy(head.map(QPointF(257., 219.))),
                    hairline=xy(head.map(QPointF(256., 58.))), left_shoulder=[183., 245.],
                    right_shoulder=[310.2, 248.1], left_hand=[138., 293.],
                    right_hand=xy(arm.map(QPointF(*palm))), left_foot=[233., 449.],
                    right_foot=[277., 449.], hub=[beat.hub_x, beat.hub_y])


def webp(image):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    if not image.save(buf, "WEBP", 94):
        raise RuntimeError("Qt WebP encoder unavailable")
    return bytes(buf.data())


def write_book(drawings, output, action=None):
    stage = output.with_suffix(".building")
    with ZipFile(stage, "w", compression=ZIP_STORED) as book:
        for key in range(len(BEATS)):
            image = drawings.render_pair(key, key, 0.)
            book.writestr(f"key-{key}.webp", webp(image))
            if key and action is not None:
                image.save(str(action / f"{key-1:02}.png"))
        for a,b in pairs_for(Scene.PINWHEEL):
            for i in range(1, STEPS):
                book.writestr(f"{a}-{b}/{i:02}.webp", webp(drawings.render_pair(a,b,i/STEPS)))
    stage.replace(output)


def build(directory, festival, output, action_folder=None):
    rig = PuppetRenderer(directory)
    if festival:
        from festival_costume import costume_rig
        rig = costume_rig(rig, festival)
        if not output:
            raise ValueError("Supply --output to export the festival book")
    drawings = PinwheelDrawings(rig)
    action = action_folder or directory / "idle-painted" / "blow_pinwheel"
    write_book(drawings, output or action / "drawings.zip", None if festival else action)
    if festival:
        return
    write_registration(directory, action, drawings)


def write_registration(directory, action, drawings):
    points = [drawings.anchors(i) for i in range(len(BEATS))]
    write_json(action / "anchors.json", {f"{i-1:02}": points[i] for i in range(1,len(points))})
    rotor = {"pivot": [96, 96], "draw_size": 78}
    write_json(action / "rotor.json", rotor)
    write_json(action / "registration.json",
               {"points": [{"eye": row["eye"], "hub": row["hub"]} for row in points], "rotor": rotor})
    # Center the actual brass rivet, which sits slightly off the source canvas center.
    source = QImage(str(directory / "idle-painted" / "originals" / "pinwheel-floral-rotor.png"))
    if source.size().toTuple() != (1254,1254):
        raise ValueError("Unexpected pinwheel illustration size")
    wheel = source.copy(623-610, 616-610, 1220, 1220).scaled(
        192, 192, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    if not wheel.save(str(action / "rotor.png")):
        raise OSError("Could not write pinwheel rotor")


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QGuiApplication([])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ASSETS)
    parser.add_argument("--festival")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    build(args.directory, args.festival, args.output)

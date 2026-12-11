"""The painted silk hand fan. One exposure contains the hand, cuff and fan."""
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import math

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainterPath, QPolygonF

from shelter_arm import _area_divisor, _paintings_for, _resolve_image_path, release_weather_art, render_painted_sleeve


def resolve_fan_image_path(directory, filename):
    """解析团扇帧图路径：原 PNG 缺失时自动回退同名 WebP。"""
    return _resolve_image_path(directory / "fan-cels" / filename)


@dataclass
class FanMotion:
    lift: float = 0.
    stroke_time: float = 0.

    RAISE = .92
    LOWER = .76
    TOWARD = .48
    AWAY = .64
    # A short breath at the open position. The neighbouring paintings already
    # ease all the way down to zero angular speed on both sides of this rest.
    REST = .065

    def reset(self):
        self.lift = self.stroke_time = 0.

    @property
    def swing(self):
        t = self.stroke_time
        fraction = t / self.TOWARD if t < self.TOWARD else max(0., 1. - (t-self.TOWARD)/self.AWAY)
        return .5 - .5*math.cos(math.pi*fraction)

    def advance(self, seconds, fanning, hands_free=True):
        if not hands_free:
            self.reset()
            return
        dt = max(0., seconds)
        if fanning:
            raising = min(dt, (1.-self.lift)*self.RAISE)
            self.lift = min(1., self.lift+raising/self.RAISE)
            self.stroke_time = (self.stroke_time+dt-raising) % (self.TOWARD+self.AWAY+self.REST)
            return
        # Finish the current sweep before stowing. The returning sleeve
        # trails the wrist and has different drawings from the forward beat.
        if self.stroke_time > 0.:
            end = self.TOWARD + self.AWAY
            returning = min(dt, max(0., end-self.stroke_time))
            self.stroke_time += returning
            if self.stroke_time < end:
                return
            self.stroke_time = 0.
            dt -= returning
        self.lift = max(0., self.lift-dt/self.LOWER)

    def preview_at(self, elapsed, duration):
        # The rehearsal can be sought in either direction without skipping
        # drawings, even when the Qt event loop misses a timer tick.
        stop = duration - self.LOWER - self.TOWARD - self.AWAY - .25
        self.reset()
        self.advance(min(elapsed,stop),True)
        if elapsed > stop:
            self.advance(elapsed-stop,False)


@dataclass(frozen=True)
class FanCel:
    file: str
    phase: float
    rect: QRectF
    front: QPainterPath | None
    source: QRectF | None = None


@lru_cache(maxsize=4)
def _exposures(directory):
    manifest = directory / "fan-cels" / "rig.json"
    sheet = json.loads(manifest.read_text(encoding="utf-8-sig"))
    sequences = []
    for name in ("raise","stroke","return"):
        if name == "return" and name not in sheet:
            sequences.append(())
            continue
        sequence = []
        for row in sheet[name]:
            polygon = row.get("front_polygon")
            front = None
            if polygon:
                front = QPainterPath()
                front.addPolygon(QPolygonF([QPointF(*point) for point in polygon]))
                front.closeSubpath()
            source = QRectF(*row["source"]) if "source" in row else None
            sequence.append(FanCel(row["file"],float(row["phase"]),QRectF(*row["rect"]),front,source))
        sequence = tuple(sequence)
        if (len(sequence) < 2 or sequence[0].phase < 0. or sequence[-1].phase != 1.
                or (name != "raise" and sequence[0].phase != 0.)
                or any(cel.rect.isEmpty() for cel in sequence)
                or any(a.phase >= b.phase for a,b in zip(sequence,sequence[1:]))):
            raise ValueError(f"Invalid {name} sequence in {manifest}")
        sequences.append(sequence)
    return tuple(sequences)


def fan_cel(motion, directory):
    if motion.lift <= 0.:
        return None
    raising, stroke, returning = _exposures(directory)
    if motion.lift < 1.:
        if motion.lift < raising[0].phase*.5:
            return None
        cel = min(raising,key=lambda item:abs(item.phase-motion.lift))
        return cel if cel.phase > 0. else None
    if returning and motion.stroke_time > motion.TOWARD:
        return min(returning,key=lambda item:abs(item.phase-(1.-motion.swing)))
    return min(stroke,key=lambda item:abs(item.phase-motion.swing))


@lru_cache(maxsize=4)
def _upcoming(directory):
    raising,forward,back = _exposures(directory)
    lookup = {}
    for mode,sequence,following in [('raise',raising,forward),('lower',raising[::-1],()),
                                    ('forward',forward,back),('back',back,forward)]:
        runs = []
        for cel in (*sequence,*following):
            if not runs or runs[-1].file != cel.file:
                runs.append(cel)
        lookup[mode,None] = runs[:3]
        for i,cel in enumerate(runs):
            lookup.setdefault((mode,cel.file),runs[i+1:i+4])
    return lookup


_reader = ThreadPoolExecutor(max_workers=1,thread_name_prefix='fan-atlas')


def _read_ahead(rig,motion,cel,size,dpr):
    if motion.lift <= 0.:
        return
    paintings = _paintings_for(rig, rig.directory / 'fan-cels')
    last_lift, paintings.last_lift = paintings.last_lift, motion.lift
    if motion.lift < 1.:
        mode = 'lower' if motion.lift < last_lift else 'raise'
    else:
        mode = 'back' if motion.stroke_time > motion.TOWARD else 'forward'
    key = (mode,cel.file if cel else None)
    request = (key,size,dpr)
    if request == paintings.read_request:
        return
    pending = paintings.read_job
    if pending is not None and not pending.done():
        return
    # QImage decoding and area filtering may run off the GUI thread. Only one
    # read can be pending per renderer, including while scrubbing the preview.
    directory = rig.directory
    following = _upcoming(directory).get(key,())
    def load():
        for drawing in following:
            if paintings.released.is_set():
                break
            path = directory/'fan-cels'/drawing.file
            if not _resolve_image_path(path).is_file():
                continue
            image = paintings.master(path)
            source = drawing.source if drawing.source is not None else image.rect()
            scale = size*dpr/512.
            ratio = min(source.width()/max(1.,drawing.rect.width()*scale),
                        source.height()/max(1.,drawing.rect.height()*scale))
            divisor = _area_divisor(ratio)
            if divisor > 1 and not paintings.released.is_set():
                paintings.reduced(path,divisor)
    paintings.read_request = request
    paintings.read_job = _reader.submit(load)


def render_fanning(rig, size, pose, motion, dpr=1., speaking=False, offset_x=0., lighting_profile=None):
    if motion.lift <= 0.:
        release_weather_art(rig)
    cel = fan_cel(motion,rig.directory)
    _read_ahead(rig,motion,cel,size,dpr)
    if cel is None:
        if lighting_profile is None:
            return rig.render(size,pose,dpr,speaking,offset_x)
        try:
            return rig.render(size,pose,dpr,speaking,offset_x,lighting_profile=lighting_profile)
        except TypeError:
            return rig.render(size,pose,dpr,speaking,offset_x)
    return render_painted_sleeve(rig,size,pose,cel,rig.directory / "fan-cels",dpr,speaking,offset_x,
                                 front=cel.front,lighting_profile=lighting_profile)

"""Local singing playback and the score shared with the face animation."""
from bisect import bisect_right
import math
from pathlib import Path

from song_buffer import SongBuffer


BEAT_SECONDS = 60 / 104
LOOP_SECONDS = 32 * BEAT_SECONDS
SONG_FILENAME = "spring-hum.wav"
BIRTHDAY_SONG_FILENAME = "birthday-hum.wav"
# Onset and duration in beats, MIDI pitch, then the vowel of the sung syllable.
MELODY = (
    (.50, .66, 66, "u"), (1.25, .66, 69, "o"), (2, 1.32, 74, "a"), (3.50, .40, 73, "i"),
    (4, 1.34, 71, "e"), (5.50, .43, 69, "u"), (6, 1.34, 66, "o"),
    (8, .66, 67, "u"), (8.75, .96, 71, "e"), (9.875, .49, 74, "o"),
    (10.5, .87, 76, "a"), (11.50, .39, 74, "e"),
    (12, .83, 73, "e"), (13, .52, 71, "i"), (13.75, 1.53, 69, "o"),
    (16.375, .64, 69, "u"), (17.125, .64, 74, "o"), (17.875, 1.30, 78, "a"),
    (19.375, .44, 76, "e"), (20, 1.00, 74, "a"), (21.125, .70, 73, "i"),
    (22, 1.32, 71, "o"), (24, .65, 67, "u"), (24.75, .66, 71, "i"),
    (25.5, .87, 74, "a"), (26.5, .87, 73, "e"), (27.50, .46, 69, "o"),
    (28.125, .76, 66, "u"), (29, 1.76, 62, "o"),
)
_ONSETS = tuple(n[0] for n in MELODY)
_OPEN = {"u": .53, "o": .76, "a": 1., "i": .45, "e": .72}
_WIDTH = {"u": .61, "o": .76, "a": 1., "i": 1.11, "e": 1.06}


def singing_viseme(elapsed):
    """Mouth height, beat pulse and lip width from the recorded syllable."""
    beat = (elapsed % LOOP_SECONDS) / BEAT_SECONDS
    pulse = (.5 + .5 * math.cos(math.tau * beat)) ** 3
    index = bisect_right(_ONSETS, beat) - 1
    if index < 0:
        return 0., pulse, 1.
    onset, length, _, vowel = MELODY[index]
    age = (beat - onset) * BEAT_SECONDS
    left = (onset + length - beat) * BEAT_SECONDS
    if left <= 0:
        return 0., pulse, 1.
    attack = min(1., age / .085)
    release = min(1., left / .105)
    opening = math.sin(attack * math.pi/2) ** 2 * math.sin(release * math.pi/2) ** 2
    return (_OPEN[vowel] * opening * (.98 + .02 * math.cos(age * 27)),
            pulse, 1. + (_WIDTH[vowel]-1.)*opening)


def singing_cues(elapsed):
    """Visible opening and beat for callers that only need the amplitude."""
    opening, pulse, _ = singing_viseme(elapsed)
    return opening, pulse


def resolve_song_path(assets_dir, *, is_birthday: bool = False) -> Path:
    """解析内置清唱音频路径：8.31 生日优先尝试软可选 birthday-hum.wav，缺失时无缝回落 spring-hum.wav。"""
    base = Path(assets_dir).resolve()
    if is_birthday:
        birthday_path = base / BIRTHDAY_SONG_FILENAME
        if birthday_path.is_file():
            return birthday_path
    return base / SONG_FILENAME


class SingingAudio:
    """A private looping song buffer independent of the speech player."""
    def __init__(self, assets_dir):
        self.assets_dir = Path(assets_dir).resolve()
        self.path = self.assets_dir / SONG_FILENAME
        self._active_path = self.path
        self.output = SongBuffer()

    def resolve_path(self, *, is_birthday: bool = False) -> Path:
        return resolve_song_path(self.assets_dir, is_birthday=is_birthday)

    def has_song(self, *, is_birthday: bool = False) -> bool:
        """检查当前可用的清唱音频文件是否存在，供调用方缓存缺失态避免反复轮询磁盘。"""
        target = self.resolve_path(is_birthday=is_birthday)
        if target.is_file():
            return True
        if is_birthday and target != self.path and self.path.is_file():
            return True
        return False

    def start(self, volume, elapsed=0.0, *, is_birthday: bool = False):
        target = self.resolve_path(is_birthday=is_birthday)
        self._active_path = target
        if not target.is_file():
            if is_birthday and target != self.path and self.path.is_file():
                self._active_path = self.path
                return self.output.open(self.path, volume, elapsed % LOOP_SECONDS)
            self.output.close()
            return False
        ok = self.output.open(target, volume, elapsed % LOOP_SECONDS)
        if not ok and is_birthday and target != self.path and self.path.is_file():
            # 生日可选曲损坏或不可读时同样零报错回落默认 spring-hum.wav
            self._active_path = self.path
            ok = self.output.open(self.path, volume, elapsed % LOOP_SECONDS)
        return ok

    def set_volume(self, volume):
        try:
            return self.output.set_volume(volume)
        except OSError:
            self.stop()
            return False

    def stop(self):
        self.output.close()

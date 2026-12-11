"""A private looping PCM buffer on the Windows default output device."""
import ctypes as C
from ctypes import wintypes as W
import math
import os
import wave


class _Format(C.Structure):
    _pack_ = 1
    _fields_ = [("tag", W.WORD), ("channels", W.WORD), ("rate", W.DWORD),
                ("bytes_per_second", W.DWORD), ("align", W.WORD),
                ("bits", W.WORD), ("extra", W.WORD)]


class _BufferDesc(C.Structure):
    _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("length", W.DWORD),
                ("reserved", W.DWORD), ("format", C.POINTER(_Format)),
                ("algorithm", C.c_byte * 16)]


PTR = C.c_void_p
U32 = C.c_uint32


def _call(obj, slot, parameters=(), arguments=()):
    # IDirectSound / IDirectSoundBuffer vtable slots are defined in dsound.h.
    table = C.cast(obj, C.POINTER(C.POINTER(PTR))).contents
    method = C.WINFUNCTYPE(C.c_long, PTR, *parameters)(table[slot])
    return method(obj, *arguments)


def _check(result):
    if result < 0:
        raise OSError(f"DirectSound HRESULT 0x{result & 0xffffffff:08x}")


class SongBuffer:
    def __init__(self):
        self.device = PTR()
        self.buffer = PTR()
        self.bytes_per_second = 0

    def open(self, path, volume, elapsed):
        self.close()
        if os.name != "nt":
            return False
        try:
            with wave.open(str(path), "rb") as wav:
                channels, width, rate, frames = wav.getparams()[:4]
                align = channels * width
                pcm = wav.readframes(frames)
            if not frames or len(pcm) != frames * align:
                return False
            self.bytes_per_second = rate * align
            fmt = _Format(1, channels, rate, self.bytes_per_second, align, 8*width, 0)
            self._load(fmt, pcm)
            position = (int(elapsed * rate) % frames) * align
            _check(_call(self.buffer, 13, (U32,), (position,)))  # SetCurrentPosition
            self.set_volume(volume)
            _check(_call(self.buffer, 12, (U32, U32, U32), (0, 0, 1)))  # Play, DSBPLAY_LOOPING
            return True
        except (OSError, EOFError, wave.Error, ValueError):
            self.close()
            return False

    def _load(self, fmt, pcm):
        sound = C.WinDLL("dsound")
        create = sound.DirectSoundCreate8
        create.argtypes = (PTR, C.POINTER(PTR), PTR)
        create.restype = C.c_long
        _check(create(None, C.byref(self.device), None))
        desktop = C.WinDLL("user32").GetDesktopWindow
        desktop.restype = PTR
        _check(_call(self.device, 6, (PTR, U32), (desktop(), 1)))  # DSSCL_NORMAL
        flags = 0x80 | 0x8000 | 0x10000  # CTRLVOLUME, GLOBALFOCUS, GETCURRENTPOSITION2
        desc = _BufferDesc(C.sizeof(_BufferDesc), flags, len(pcm), 0, C.pointer(fmt))
        _check(_call(self.device, 3, (PTR, PTR, PTR), (C.byref(desc), C.byref(self.buffer), None)))
        first, second = PTR(), PTR()
        size1, size2 = U32(), U32()
        _check(_call(self.buffer, 11, (U32, U32, PTR, PTR, PTR, PTR, U32),
                     (0, len(pcm), C.byref(first), C.byref(size1), C.byref(second), C.byref(size2), 0)))
        try:
            if size1.value + size2.value != len(pcm):
                raise OSError("Incomplete DirectSound buffer")
            C.memmove(first, pcm, size1.value)
            if size2.value:
                C.memmove(second, pcm[size1.value:], size2.value)
        finally:
            _check(_call(self.buffer, 19, (PTR, U32, PTR, U32), (first, size1, second, size2)))

    def set_volume(self, volume):
        if not self.buffer:
            return False
        ratio = max(0., min(1., volume / 100))
        gain = max(-10000, round(2000 * math.log10(ratio))) if ratio else -10000
        _check(_call(self.buffer, 15, (C.c_long,), (gain,)))
        return True

    def position(self):
        if not self.buffer:
            return None
        cursor = U32()
        _check(_call(self.buffer, 4, (PTR, PTR), (C.byref(cursor), None)))
        return cursor.value / self.bytes_per_second

    def close(self):
        if self.buffer:
            _call(self.buffer, 18)  # Stop
            _call(self.buffer, 2)   # Release
            self.buffer = PTR()
        if self.device:
            _call(self.device, 2)
            self.device = PTR()

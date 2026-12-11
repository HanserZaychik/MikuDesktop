"""Rebuild Spring Hum. Authoring requires NumPy and SciPy; playback needs neither."""
from pathlib import Path
import sys
import wave

import numpy as np
from scipy import signal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sing_audio import BEAT_SECONDS, LOOP_SECONDS, MELODY, SONG_FILENAME

SR = 32000
FORMANTS = {
    "u": (390, 1050, 2900), "o": (525, 1080, 2890), "a": (810, 1550, 3030),
    "e": (545, 2170, 3070), "i": (340, 2500, 3320),
}
CHORDS = ((50, 57, 62, 66, 69), (47, 54, 59, 62, 66), (43, 55, 59, 62, 66),
          (45, 52, 57, 61, 67), (42, 54, 57, 62, 69), (47, 54, 59, 62, 66),
          (52, 55, 59, 62, 66), (50, 57, 62, 66, 71))


def frequency(midi):
    return 440. * 2**((midi - 69) / 12)


def add(track, when, sample):
    start = round(when * SR)
    n = min(len(track) - start, len(sample))
    track[start:start+n] += sample[:n]


def noise_band(rng, n, low, high):
    sos = signal.butter(2, [low, high], btype="bandpass", fs=SR, output="sos")
    return signal.sosfilt(sos, rng.normal(size=n))


def syllable(index, length, pitch, vowel, rng):
    """An articulated voiced source, with a liquid/nasal onset and moving formants."""
    t = np.arange(round(length * SR)) / SR
    edge = np.minimum(1., np.minimum(t/.046, (length-t)/.085)).clip(0)
    env = np.sin(edge * np.pi / 2)**2 * (.91 + .09 * np.sin(np.pi*t/length))
    # Subtle portamento, uneven vibrato growth and a small release inflection.
    delayed = np.clip((t-.115)/.25, 0., 1.)
    cents = (-30*np.exp(-t/.048) + delayed*(11 + 11*t/length)
             * np.sin(2*np.pi*(4.95 + .3*np.sin(index))*t + .55)
             + 2.2*np.sin(2*np.pi*1.85*t) - 9*np.exp(-(length-t)/.047))
    f0 = frequency(pitch) * 2**(cents/1200)
    phase = 2*np.pi*np.cumsum(f0) / SR
    transition = 1-np.exp(-(t/(.047 + .012 * (index % 3)))**2)
    start_formants = (295, 1260, 2560) if index % 4 == 0 else (400, 1720, 2730)
    centers = [s + (f-s)*transition + 11*np.sin(3.3*t + k)
               for k, (s, f) in enumerate(zip(start_formants, FORMANTS[vowel]))]
    voice = np.zeros_like(t)
    for h in range(1, min(38, int(12500 / frequency(pitch))) + 1):
        freq = h*f0
        weight = np.full_like(t, .105)
        for fc, width, amp in zip(centers, (122, 173, 225), (1.05, .82, .44)):
            weight += amp / (1 + ((freq - fc)/width)**2)
        weight *= h**-.88 * np.exp(-freq / 6900)
        voice += weight * np.sin(h*phase - .74 * np.log(h))
    noise = noise_band(rng, len(t), 1500, 7800)
    airy = noise * (.019 + .032*np.exp(-t/.06)) * (.83+.17*np.cos(phase))
    voice /= max(.07, np.sqrt(np.mean(voice**2)))
    return (.185*voice + airy) * env * (1 + .042*np.sin(index*2.32))


def pluck(midi, duration, bell=False):
    t = np.arange(round(duration*SR)) / SR
    f = frequency(midi)
    partials = (1, 2.006, 4.008, 5.02) if bell else (1, 2.001, 3.004, 4.008)
    result = np.zeros_like(t)
    for i, ratio in enumerate(partials):
        result += (.34**i * np.exp(-t*(2.55+i*1.67)/duration)
                   * np.sin(2*np.pi*ratio*f*t))
    attack = np.minimum(1, t/(.012 if bell else .023))
    release = np.minimum(1, (duration-t)/.085)
    return result * attack * release


def render():
    rng = np.random.default_rng(39)
    n = round(LOOP_SECONDS * SR)
    voice = np.zeros(n)
    for k, (onset, beats, pitch, vowel) in enumerate(MELODY):
        add(voice, onset * BEAT_SECONDS, syllable(k, beats*BEAT_SECONDS, pitch, vowel, rng))
    for onset in (7.58, 15.55, 23.60):
        t = np.arange(round(.165*SR)) / SR
        breath = np.sin(t/.165*np.pi)**2 * noise_band(rng, len(t), 1050, 5650)
        add(voice, onset*BEAT_SECONDS, .014*breath)

    dry = np.column_stack((voice, voice))
    for bar, chord in enumerate(CHORDS):
        for beat, key, gain, pan in ((0, 0, .11, -.18), (.5, 1, .045, -.46),
                                     (1, 2, .043, -.25), (1.5, 3, .031, .36),
                                     (2, 1, .064, -.13), (2.75, 4, .045, .48),
                                     (3.5, 3, .036, .29)):
            if bar == 7 and beat >= 2:
                continue
            note = 61 if bar == 6 and beat == 3.5 else chord[key]
            sample = pluck(note, 1.28 if key == 0 else .83) * gain
            when = (4*bar+beat)*BEAT_SECONDS
            add(dry[:, 0], when, sample*(1-pan))
            add(dry[:, 1], when, sample*(1+pan))
        if bar in (0, 2, 4, 7):
            when = (4*bar + (1.5 if bar == 7 else .5))*BEAT_SECONDS
            chime = pluck(chord[3]+12, 1.05, bell=True) * .022
            add(dry[:, 0], when, .65*chime)
            add(dry[:, 1], when, chime)

    # Short, dark stereo room, with a clear dry lead and no long tail at the seam.
    mix = dry.copy()
    for channel in (0, 1):
        t = np.arange(round(.66*SR))/SR
        tail = rng.normal(size=len(t)) * np.exp(-8.5*t) * .0019
        tail[:round(.019*SR)] = 0
        for delay, gain in ((.033, .10), (.058, .054), (.106, .030)):
            tail[round((delay + .004*channel)*SR)] += gain
        wet = signal.fftconvolve(dry[:, channel], tail)[:n]
        mix[:,channel] += signal.sosfilt(signal.butter(2, 4600, fs=SR, output="sos"), wet)
    mix *= .78 / np.max(np.abs(mix))
    mix[-round(.045*SR):] *= np.linspace(1, 0, round(.045*SR))[:,None]
    pcm = np.round(mix * 32767).astype("<i2")
    with wave.open(str(ROOT / "assets" / SONG_FILENAME), "wb") as output:
        output.setparams((2, 2, SR, n, "NONE", "PCM"))
        output.writeframes(pcm.tobytes())


if __name__ == "__main__":
    render()

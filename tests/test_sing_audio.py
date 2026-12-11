"""The final recording, animation score and Windows playback lifecycle."""
from array import array
import math
import os
from pathlib import Path
import tempfile
import time
import unittest
import wave

from sing_audio import BEAT_SECONDS, LOOP_SECONDS, MELODY, SONG_FILENAME, SingingAudio, singing_cues


ASSETS = Path(__file__).resolve().parents[1] / "assets"


class SongTests(unittest.TestCase):
    def test_recording_matches_note_pitches_and_playable_length(self):
        with wave.open(str(ASSETS / SONG_FILENAME)) as song:
            channels, width, rate, frames = song.getparams()[:4]
            self.assertEqual((channels, width), (2, 2))
            self.assertAlmostEqual(frames/rate, LOOP_SECONDS, places=4)
            samples = array("h", song.readframes(frames))
        self.assertGreater(max(samples), 12000)
        self.assertLess(max(map(abs, samples)), 32000)
        self.assertLess(max(abs(samples[c] - samples[-2+c]) for c in (0, 1)), 40)
        mono = samples[::2]
        for onset, length, pitch, _ in MELODY:
            with self.subTest(onset=onset, pitch=pitch):
                start = round((onset + .32*length) * BEAT_SECONDS * rate)
                n = round(min(.13, .39*length*BEAT_SECONDS) * rate)
                lag = round(rate / (440*2**((pitch-69)/12)))
                window, delayed = mono[start:start+n], mono[start+lag:start+lag+n]
                energy = sum(v*v for v in window)
                self.assertGreater(math.sqrt(energy/n), 900)
                correlation = sum(a*b for a, b in zip(window, delayed))
                self.assertGreater(correlation / math.sqrt(energy * sum(b*b for b in delayed)), .67)

    def test_lips_follow_vowels_and_close_during_phrase_breaths(self):
        for onset, length, _, vowel in MELODY:
            now = (onset + .5*length)*BEAT_SECONDS
            mouth, pulse = singing_cues(now)
            self.assertGreater(mouth, .39)
            self.assertLessEqual(mouth, 1.)
            if vowel == "i":
                self.assertLess(mouth, .5)
            if vowel == "a":
                self.assertGreater(mouth, .9)
            again = singing_cues(now + LOOP_SECONDS)
            self.assertAlmostEqual(mouth, again[0])
            self.assertAlmostEqual(pulse, again[1])
        for beat in (0., 7.6, 15.6, 23.55, 31.5):
            self.assertEqual(singing_cues(beat*BEAT_SECONDS)[0], 0.)
        self.assertAlmostEqual(singing_cues(0)[1], 1.)
        self.assertAlmostEqual(singing_cues(.5*BEAT_SECONDS)[1], 0.)

    def test_missing_or_damaged_song_leaves_output_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            player = SingingAudio(directory)
            self.assertFalse(player.start(0))
            (Path(directory) / SONG_FILENAME).write_bytes(b"bad PCM")
            self.assertFalse(player.start(0))
            self.assertIsNone(player.output.position())
            self.assertFalse(player.set_volume(80))
            player.stop()

    @unittest.skipUnless(os.name == "nt" and os.environ.get("MIKU_TEST_SOUND_DEVICE") == "1",
                         "opt-in muted integration test needs a Windows output device")
    def test_default_device_really_loops_resumes_and_releases_its_buffer(self):
        player = SingingAudio(ASSETS)
        self.addCleanup(player.stop)
        self.assertTrue(player.start(0, LOOP_SECONDS-.50))
        first = player.output.position()
        time.sleep(.18)
        self.assertGreater(player.output.position(), first)
        time.sleep(.53)
        self.assertLess(player.output.position(), 1.0)
        player.stop()
        self.assertIsNone(player.output.position())
        self.assertFalse(player.output.device)
        self.assertTrue(player.start(0, 3.75))
        time.sleep(.24)
        self.assertTrue(3.80 < player.output.position() < 4.70)
        self.assertTrue(player.set_volume(0))
        player.stop()
        player.stop()
        self.assertFalse(player.output.buffer)
        self.assertFalse(player.output.device)

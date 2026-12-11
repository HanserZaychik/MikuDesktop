"""QQ state and timeline delivery, recovery, and optional read-only device check."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QEventLoop, QProcess, QTimer
from PySide6.QtWidgets import QApplication
from qq_music_monitor import QQMusicMonitor, TrackInfo


class QQMusicMonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.monitor = QQMusicMonitor()
        self.addCleanup(self.monitor.stop)

    def test_duplicate_samples_and_heartbeat_do_not_restart_the_song(self):
        mon = self.monitor
        events = []
        mon.playback_changed.connect(events.append)
        # Exercise the real child stdout parser including a partial line.
        script = ("import sys,time; print('playing',flush=True); print('playing',flush=True); "
                  "print('Unexpected diagnostics',flush=True); print('pau',end='',flush=True); "
                  "time.sleep(.05); print('sed',flush=True)")
        mon._wanted = True
        mon._process.start(sys.executable, ["-B", "-c", script])
        self.assertTrue(mon._process.waitForFinished(4000))
        self.assertEqual(events, ["playing", "paused", "unknown"])
        self.assertTrue(mon._retry.isActive())
        self.assertFalse(mon._watchdog.isActive())

    def test_explicit_stop_cancels_recovery_and_resets_snapshot(self):
        mon = self.monitor
        mon._wanted = True
        mon._set_state("playing")
        mon._disconnected()
        mon.stop()
        self.assertEqual(mon.state, "unknown")
        self.assertFalse(mon._retry.isActive())
        self.assertFalse(mon._watchdog.isActive())
        self.assertEqual(mon._process.state(), QProcess.NotRunning)

    def test_position_uses_sample_clock_and_clamps_to_known_duration(self):
        track = TrackInfo("test", 20., 28., 1.5, 50.)
        self.assertEqual([track.position_at(t) for t in (47., 51., 500.)], [20., 21.5, 28.])
        self.assertIsNone(TrackInfo().position_at(10.))
        self.assertEqual(TrackInfo("test", 4., None, 0., 8.).position_at(987.), 4.)

    def test_unicode_tracks_seek_and_pause_without_restarting_playback(self):
        mon = self.monitor
        changes = []
        mon.playback_changed.connect(changes.append)

        def report(title, position, duration=None, **extra):
            values = dict(state="playing", title=title, position=position, duration=duration)
            values.update(extra)
            self.assertTrue(mon._accept_line(json.dumps(values, ensure_ascii=False).encode("utf8")))

        with patch("qq_music_monitor.time.monotonic", return_value=100.) as clock:
            report("未来の歌 🎵", 11.25, 223.)
            self.assertEqual(mon.track.title, "未来の歌 🎵")
            self.assertAlmostEqual(mon.track.position_at(102.), 13.25)
            clock.return_value = 103.
            report("未来の歌 🎵", 7., 223.)  # Seek back in the same song.
            self.assertEqual(mon.track.position_at(103.), 7.)
            report("次の曲", None)  # The new range has not arrived.
            self.assertEqual(mon.track.title, "次の曲")
            self.assertIsNone(mon.track.position_at(110.))
            report("次の曲", 46., 168., rate=1.2)
            clock.return_value = 108.
            self.assertTrue(mon._accept_line(b"paused"))
            self.assertEqual(mon.track.position_at(150.), 52.)
            report("次の曲", 51., 168., state="paused", rate=1.0)
            self.assertEqual(mon.track.position_at(200.), 51.)
            mon._disconnected()
            self.assertEqual(mon.track.title, "")
            self.assertIsNone(mon.track.position)
            self.assertEqual(changes, ["playing", "paused", "unknown"])

    def test_invalid_heartbeats_and_bad_ranges(self):
        mon = self.monitor
        for line in (b"\xff", b"broken", b"{", b'{"title":"no state"}', b'{"state":[]}',
                     b'{"state":"playing","title":12}'):
            self.assertFalse(mon._accept_line(line))
        self.assertTrue(mon._accept_line(b'{"state":"playing","title":"ok","duration":0,"position":NaN}'))
        self.assertIsNone(mon.track.duration)
        self.assertIsNone(mon.track.position)

    def test_session_peaks_follow_audio_without_playback_or_track_events(self):
        mon = self.monitor
        events = []
        mon.playback_changed.connect(events.append)
        mon.track_changed.connect(events.append)
        mon._set_state("playing")
        with patch("qq_music_monitor.time.monotonic") as clock, patch("qq_music_monitor.time.time") as wall:
            def peak(t, units):
                clock.return_value = t
                wall.return_value = 1700000000. + t
                return mon._accept_line(f"peak {units} {1700000000000+round(t*1000)}".encode())
            self.assertIsNone(mon.sound_level(0.))
            self.assertTrue(peak(10., 1000))
            self.assertGreater(mon.sound_level(10.10), .90)
            self.assertTrue(peak(10.10, 0))
            self.assertGreater(mon.sound_level(10.12), .70)
            self.assertLess(mon.sound_level(10.54), .025)
            self.assertIsNone(mon.sound_level(11.))
            for line in (b"peak 20 1000", b"peak -1 1700000010100", b"peak nan 1700000010100",
                         b"peak 1001 1700000010100", b"peak 10", b"peak 1 2 3"):
                self.assertFalse(mon._accept_line(line))
            self.assertEqual(events, ["playing"])
            mon._set_state("paused")
            self.assertEqual(mon.sound_level(11.), 0.)
            self.assertFalse(peak(11., 800))
            mon._set_state("playing")
            self.assertIsNone(mon.sound_level(11.))
            self.assertTrue(peak(11., 0))
            self.assertEqual(mon.sound_level(11.16), 0.)
            mon._disconnected()
            self.assertIsNone(mon.sound_level(11.))
        self.assertTrue(mon._accept_line(b"absent"))
        self.assertEqual(mon.track.title, "")

    def test_queued_sample_accounts_for_time_in_pipe(self):
        with patch("qq_music_monitor.time.monotonic", return_value=20.), patch("qq_music_monitor.time.time", return_value=1770000000.75):
            self.assertTrue(self.monitor._accept_line(b'{"state":"playing","title":"A","position":3,"observed_ms":1770000000500}'))
        self.assertAlmostEqual(self.monitor.track.position_at(20.), 3.25)

    def test_unchanged_publisher_anchor_does_not_include_time_spent_paused(self):
        mon = self.monitor
        with patch("qq_music_monitor.time.monotonic") as clock, patch("qq_music_monitor.time.time") as wall:
            def report(t, state):
                clock.return_value = t
                wall.return_value = 1700000000. + t
                mon._accept_line(state.encode())
                mon._accept_line(json.dumps(dict(state=state, title="A", position=7., duration=180.,
                    timeline_ms=1700000000000, observed_ms=int(wall.return_value*1000))).encode())
            report(2, "playing")
            self.assertEqual(mon.track.position_at(2.), 9.)
            report(5, "paused")
            self.assertEqual(mon.track.position_at(60.), 12.)
            report(60, "playing")
            self.assertEqual(mon.track.position_at(61.), 13.)

    def test_new_title_waits_for_its_own_timeline_and_slow_metadata_retries(self):
        mon = self.monitor
        with patch("qq_music_monitor.time.monotonic") as clock, patch("qq_music_monitor.time.time") as wall:
            def report(t, title, pos, duration, anchor):
                clock.return_value = t
                wall.return_value = 1700000000. + t
                mon._accept_line(json.dumps(dict(state="playing", title=title, position=pos, duration=duration,
                    timeline_ms=1700000000000+anchor, observed_ms=int(wall.return_value*1000))).encode())
            report(1, "A", 20., 80., 1000)
            report(2, None, 21., 80., 2000)
            self.assertEqual(mon.track.title, "A")
            report(3, "B", 20., 80., 1000)  # A's last confirmed sample was reused with B's metadata.
            self.assertEqual(mon.track.title,"B")
            self.assertIsNone(mon.track.position)
            self.assertIsNone(mon.track.duration)
            report(4, "B", 20., 80., 1000)
            self.assertIsNone(mon.track.position)
            report(5, "B", 1., 119., 5000)
            self.assertEqual(mon.track.position_at(5.), 1.)
            report(10, None, 6., 119., 10000)
            self.assertEqual(mon.track.title, "")

    @unittest.skipUnless(os.name == "nt" and os.getenv("MIKU_TEST_QQ_SESSION") == "1",
                         "Opt in to read the Windows media-session state")
    def test_live_windows_helper_publishes_a_scoped_state(self):
        mon = self.monitor
        loop = QEventLoop()
        mon.playback_changed.connect(lambda value: loop.quit() if value != "unknown" else None)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(13000)
        mon.start()
        loop.exec()
        self.assertIn(mon.state, ("playing", "paused", "opened", "changing", "stopped", "absent"))
        self.assertEqual(mon._process.state(), QProcess.Running)


if __name__ == "__main__":
    unittest.main()

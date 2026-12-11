"""Local Qt signal sources for tests. No helper process or real player is opened."""
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, Signal
from qq_music_monitor import TrackInfo


class FakeMonitor(QObject):
    playback_changed = Signal(str)
    track_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.state = "unknown"
        self.track = TrackInfo()
        self.peak = None
        self.start = Mock()
        self.stop = Mock()

    def report(self, state):
        self.state = state
        self.playback_changed.emit(state)

    def sound_level(self, now=None):
        return self.peak

    def report_track(self, track):
        self.track = track
        self.track_changed.emit(track)


class FakeControls(QObject):
    capabilities_changed = Signal(object)
    volume_changed = Signal(object)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.capabilities = set()
        self.volume = None
        self.request = Mock(return_value=True)
        self.refresh = Mock()
        self.set_volume = Mock()
        self.close = Mock()


class FakeLauncher(QObject):
    finished = Signal(bool, str)

    def __init__(self):
        super().__init__()
        self.start = Mock(return_value=True)
        self.cancel = Mock()
        self.close = Mock()


def install_qq_fixtures(case, main):
    monitor, launcher = FakeMonitor(), FakeLauncher()
    case.enterContext(patch.object(main, "QQMusicMonitor", return_value=monitor))
    case.enterContext(patch.object(main, "QQPlaylistLauncher", return_value=launcher))
    case.enterContext(patch.object(main, "QQMusicControls", return_value=FakeControls()))
    return monitor, launcher

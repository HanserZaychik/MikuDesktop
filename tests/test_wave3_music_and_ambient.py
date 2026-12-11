"""Wave 3C 回归测试：全平台 SMTC 单进程零 csc.exe、歌单安全边界与白噪音异步合成。"""
import array
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QProcess
from PySide6.QtWidgets import QApplication

import ambient_sound
from ambient_sound import AmbientSoundController, ensure_ambient_wav
from music_coordinator import MusicCoordinator
import native
import qq_music_controls as controls_mod
from qq_music_controls import QQMusicControls
from qq_music_monitor import QQMusicMonitor, TrackInfo, process_names_from_app_id
from qq_playlist import QQPlaylistLauncher, sanitize_playlist_name, validate_qq_music_path


# 模拟合并后的单一 watch_qq_music.ps1 双向子进程（stdout 状态/track/ctrl + stdin 命令）。
FAKE_UNIFIED_WATCHER = r"""
import json, sys, threading, time

log_path = sys.argv[1]
source_mode = sys.argv[2]
running = True

def emit(line):
    sys.stdout.write(line + "\n")
    sys.stdout.flush()

def log(entry):
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(entry + "\n")

emit("playing")
emit(json.dumps({
    "state": "playing",
    "title": "World is Mine",
    "position": 12.0,
    "duration": 240.0,
    "rate": 1.0,
    "source_app": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
}))

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    log(line)
    if line == "quit":
        break
    if line.startswith("source "):
        source_mode = line.split()[1]
        continue
    if line.startswith("cmd "):
        _, seq_str, action = line.split(" ", 2)
        seq = int(seq_str)
        if action == "previous":
            reply = {"seq": seq, "ok": False, "capabilities": ["play", "pause", "next"], "source_app": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"}
        else:
            reply = {"seq": seq, "ok": True, "capabilities": ["play", "pause", "previous", "next"], "source_app": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"}
        emit("ctrl " + json.dumps(reply))
"""


class PowerShellZeroCscAndSmtcTests(unittest.TestCase):
    """静态审查零 csc.exe 与全平台 SMTC 会话过滤规则测试。"""

    def test_monitor_and_control_scripts_have_zero_csharp_compilation(self):
        for rel in ("tools/watch_qq_music.ps1", "tools/control_qq_music.ps1"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            # 严禁 Add-Type -TypeDefinition / -Path 或引用 .cs 文件触发 csc.exe
            self.assertNotRegex(text, r"(?i)Add-Type\s+[^\r\n]*-TypeDefinition", msg=f"{rel} 存在运行时 C# 编译")
            self.assertNotRegex(text, r"(?i)Add-Type\s+[^\r\n]*-Path", msg=f"{rel} 存在 -Path 动态编译")
            self.assertNotIn("QQSessionVolume.cs", text, msg=f"{rel} 不应再依赖 C# 源文件编译")

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell 5.1 AST / SMTC 校验")
    def test_powershell_scripts_parse_cleanly_without_syntax_errors(self):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        ps = r"""
$ErrorActionPreference = 'Stop'
foreach ($f in @('watch_qq_music.ps1', 'control_qq_music.ps1', 'open_qq_playlist.ps1')) {
    $tokens = $null
    $errors = $null
    $null = [Management.Automation.Language.Parser]::ParseFile($f, [ref]$tokens, [ref]$errors)
    if ($errors.Count -gt 0) {
        throw ("Parse error in {0}: {1}" -f $f, ($errors[0].Message))
    }
}
"""
        proc = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps],
            cwd=str(ROOT / "tools"),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell SMTC 匹配测试")
    def test_smtc_selection_all_mode_vs_qq_mode(self):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        ps = r"""
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile('watch_qq_music.ps1', [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'parse' }
foreach ($fnName in @('Test-QQMusicAppId', 'Test-IgnoredMediaAppId', 'Get-MediaAppPriority', 'Select-MusicSession')) {
    $fn = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $fnName }, $true)
    if ($null -eq $fn) { throw "missing $fnName" }
    . ([scriptblock]::Create($fn.Extent.Text))
}

function New-FakeSession([string]$AppId, [string]$Status) {
    $info = [PSCustomObject]@{ PlaybackStatus = $Status }
    $obj = [PSCustomObject]@{ SourceAppUserModelId = $AppId; _info = $info }
    $obj | Add-Member ScriptMethod GetPlaybackInfo { return $this._info }
    return $obj
}

# 1. all 模式仅识别主流专用音乐播放器（网易云 / Spotify / 酷狗 / Apple Music / QQ 音乐等），
#    并严格屏蔽系统闹钟、空会话、网页浏览器（Chrome/Edge/Firefox）与视频播放器（PotPlayer/VLC/mpv/B站/抖音）
$cases = @(
    @{ app = 'C:\Program Files\Netease\CloudMusic\cloudmusic.exe'; expect = 'playing' },
    @{ app = 'SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify'; expect = 'playing' },
    @{ app = 'C:\KuGou\KGMusic\KuGou.exe'; expect = 'playing' },
    @{ app = 'AppleInc.AppleMusicWin_nzyj5cx40ttqa!App'; expect = 'playing' },
    @{ app = 'C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe'; expect = 'playing' }
)
foreach ($c in $cases) {
    $list = @(
        (New-FakeSession 'Microsoft.WindowsAlarms_8wekyb3d8bbwe!App' 'Playing'),
        (New-FakeSession '' 'Playing'),
        (New-FakeSession 'Chrome' 'Playing'),
        (New-FakeSession 'MSEdge' 'Playing'),
        (New-FakeSession 'PotPlayerMini64.exe' 'Playing'),
        (New-FakeSession 'bilibili.exe' 'Playing'),
        (New-FakeSession $c.app 'Playing')
    )
    $res = Select-MusicSession $list 'all' ''
    if ($res.state -ne $c.expect -or $res.source_app -ne $c.app) {
        throw "all mode failed for $($c.app): got state=$($res.state) app=$($res.source_app)"
    }
}

# 2. all 模式下：网页浏览器、视频播放器与未知杂项必须全部屏蔽返回 absent
$blockedOnly = @(
    (New-FakeSession 'Chrome' 'Playing'),
    (New-FakeSession 'MSEdge' 'Playing'),
    (New-FakeSession 'Mozilla.Firefox_n80bbvh6b1yt2!App' 'Playing'),
    (New-FakeSession 'PotPlayerMini64.exe' 'Playing'),
    (New-FakeSession 'vlc.exe' 'Playing'),
    (New-FakeSession 'mpv.exe' 'Playing'),
    (New-FakeSession 'bilibili.exe' 'Playing'),
    (New-FakeSession 'douyin.exe' 'Playing'),
    (New-FakeSession 'Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic' 'Playing'),
    (New-FakeSession 'UnknownRandomApp.exe' 'Playing')
)
$resBlocked = Select-MusicSession $blockedOnly 'all' ''
if ($resBlocked.state -ne 'absent') {
    throw "all mode leaked browser/video app: state=$($resBlocked.state) app=$($resBlocked.source_app)"
}

# 3. all 模式下：无 Playing 时优先维持上次活跃的音乐播放器（避免跳去其他空闲音乐播放器）
$pausedList = @(
    (New-FakeSession 'C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe' 'Paused'),
    (New-FakeSession 'SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify' 'Paused')
)
$kept = Select-MusicSession $pausedList 'all' 'SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify'
if ($kept.source_app -notmatch 'Spotify' -or $kept.state -ne 'paused') {
    throw "all mode failed to keep preferred paused music player: $($kept.source_app)"
}

# 4. qq 模式下严格过滤，仅 QQMusic 通过，不误匹配网易云/Spotify/Chrome/QQMusicMonitor
$nonQQ = @(
    (New-FakeSession 'C:\Program Files\Netease\CloudMusic\cloudmusic.exe' 'Playing'),
    (New-FakeSession 'SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify' 'Playing'),
    (New-FakeSession 'Chrome' 'Playing'),
    (New-FakeSession 'C:\Tools\QQMusicMonitor.exe' 'Playing')
)
$resQQNone = Select-MusicSession $nonQQ 'qq' ''
if ($resQQNone.state -ne 'absent') {
    throw "qq mode leaked non-QQ session: $($resQQNone.source_app)"
}

$withQQ = $nonQQ + @((New-FakeSession 'C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe' 'Playing'))
$resQQHit = Select-MusicSession $withQQ 'qq' ''
if ($resQQHit.state -ne 'playing' -or $resQQHit.source_app -notmatch 'QQMusic\.exe$') {
    throw "qq mode missed QQMusic: $($resQQHit.state) $($resQQHit.source_app)"
}
"""
        proc = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps],
            cwd=str(ROOT / "tools"),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))

    def test_process_names_from_app_id_mapping(self):
        self.assertEqual(process_names_from_app_id("SpotifyAB.SpotifyMusic!Spotify", "qq"), {"qqmusic"})
        self.assertIn("cloudmusic", process_names_from_app_id(r"C:\Netease\cloudmusic.exe", "all"))
        self.assertIn("spotify", process_names_from_app_id("SpotifyAB.SpotifyMusic_abc!Spotify", "all"))
        self.assertIn("kugou", process_names_from_app_id(r"C:\KuGou\KuGou.exe", "all"))
        # 浏览器与视频播放器严格被白名单排除
        self.assertEqual(process_names_from_app_id("Chrome", "all"), set())
        self.assertEqual(process_names_from_app_id("MSEdge", "all"), set())
        self.assertEqual(process_names_from_app_id("PotPlayerMini64.exe", "all"), set())
        self.assertEqual(process_names_from_app_id("bilibili.exe", "all"), set())
        self.assertEqual(process_names_from_app_id("", "all"), set())


class UnifiedChannelAndCoordinatorTests(unittest.TestCase):
    """单进程复用通道（零第二 PowerShell）、TrackInfo 兼容与 MusicCoordinator 来源切换测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def until(self, check, timeout=4.0):
        deadline = time.monotonic() + timeout
        while not check() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(check())

    def tearDown(self):
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def test_controls_reuses_monitor_single_process_without_second_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "watcher_stdin.log"
            monitor = QQMusicMonitor(source_mode="all")
            self.addCleanup(monitor.stop)
            controls = QQMusicControls(monitor=monitor)
            self.addCleanup(controls.close)

            failures = []
            volumes = []
            controls.failed.connect(failures.append)
            controls.volume_changed.connect(volumes.append)

            vol_calls = []

            def fake_volume(source_app, source_mode, requested=-1):
                vol_calls.append((source_app, source_mode, requested))
                return 64 if requested < 0 else requested

            with patch.object(controls_mod, "_helper_command") as spawn_second, \
                    patch.object(controls_mod, "_query_session_volume", side_effect=fake_volume):
                monitor._wanted = True
                monitor._process.start(
                    sys.executable, ["-u", "-B", "-c", FAKE_UNIFIED_WATCHER, str(log_file), "all"]
                )
                self.until(lambda: monitor.state == "playing" and monitor.track.title == "World is Mine")
                self.assertIn("Spotify", monitor.track.source_app)

                # 1. refresh / pause / previous 全部走单一 monitor 进程，绝不调用 _helper_command
                controls.refresh()
                self.until(lambda: controls._in_flight is None and "pause" in controls.capabilities)
                self.assertEqual(controls.volume, 64)
                self.assertIsNone(controls._process)
                spawn_second.assert_not_called()

                self.assertTrue(controls.request("pause"))
                self.assertTrue(controls.request("previous"))
                self.until(lambda: controls._in_flight is None and len(failures) == 1)
                spawn_second.assert_not_called()

                # 2. 音量滑块防抖只写最后一次，且同样不启动第二进程
                self.assertTrue(controls.set_volume(30))
                self.assertTrue(controls.set_volume(55))
                self.assertTrue(controls.set_volume(72))
                self.until(lambda: controls.volume == 72 and controls._in_flight is None)
                write_calls = [req for _, _, req in vol_calls if req >= 0]
                self.assertEqual(write_calls, [72])
                spawn_second.assert_not_called()

                # 3. 运行期热切换音乐来源通过同一进程 stdin 下发，不重启进程
                monitor.set_music_source("qq")
                self.until(lambda: log_file.exists() and "source qq" in log_file.read_text(encoding="utf-8"))
                recorded = log_file.read_text(encoding="utf-8").splitlines()
                self.assertTrue(any(line.startswith("cmd ") and line.endswith(" refresh") for line in recorded))
                self.assertTrue(any(line.startswith("cmd ") and line.endswith(" pause") for line in recorded))
                self.assertIn("source qq", recorded)

    def test_music_coordinator_binds_monitor_and_reads_music_source_setting(self):
        fake_controller = SimpleNamespace(
            store=SimpleNamespace(settings={"music_source": "qq", "active_mode": "normal", "sleep_override_date": None}),
            closing=False,
            args=SimpleNamespace(smoke_test=True),
            transition_kind=None,
            desktop_state=SimpleNamespace(observe_music=Mock()),
            active_mode="normal",
        )
        coord = MusicCoordinator(fake_controller)

        def _cleanup_coord():
            coord.shutdown()
            coord.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(_cleanup_coord)
        self.assertIs(coord.controls._monitor, coord.monitor)
        self.assertEqual(coord.music_source, "qq")
        self.assertEqual(coord.monitor.source_mode, "qq")
        self.assertEqual(coord.controls.source_mode, "qq")

        # 动态切换为全平台模式并同步至 monitor 与 controls
        self.assertEqual(coord.set_music_source("all"), "all")
        self.assertEqual(coord.monitor.source_mode, "all")
        self.assertEqual(coord.controls.source_mode, "all")
        # 未知配置回退 'all'
        self.assertEqual(coord.set_music_source("invalid_mode"), "all")

    def test_track_info_keeps_positional_compatibility_with_optional_source_app(self):
        legacy = TrackInfo("歌名", 10.0, 200.0, 1.0, 50.0)
        self.assertEqual(legacy.source_app, "")
        with_app = TrackInfo("歌名", 10.0, 200.0, 1.0, 50.0, "Chrome")
        self.assertEqual(with_app.source_app, "Chrome")


class PlaylistSecurityTests(unittest.TestCase):
    """qq_playlist.py 与 tools/open_qq_playlist.ps1 参数开关劫持与 UNC 路径安全测试。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def tearDown(self):
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def test_rejects_unc_and_invalid_paths(self):
        bad_paths = [
            r"\\attacker\share\QQMusic.exe",
            r"//attacker/share/QQMusic.exe",
            r"\\?\UNC\attacker\share\QQMusic.exe",
            r"\\.\C:\QQMusic.exe",
            "file://attacker/share/QQMusic.exe",
            "-InspectOnly",
            "-QQMusicPath",
            "relative\\QQMusic.exe",
            r"C:\Windows\System32\calc.exe",
            r"C:\DefinitelyMissingDir_999\QQMusic.exe",
            "C:\\QQMusic.exe\n-InspectOnly",
        ]
        for bad in bad_paths:
            with self.subTest(path=bad):
                ok, norm, err = validate_qq_music_path(bad)
                self.assertFalse(ok, msg=f"应拦截非法路径: {bad}")
                self.assertEqual(norm, "")
                self.assertTrue(err)

    def test_launcher_blocks_unc_and_prevents_dash_prefix_switch_hijacking(self):
        launcher = QQPlaylistLauncher()

        def _cleanup_launcher():
            launcher.close()
            launcher.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(_cleanup_launcher)
        with patch.object(QProcess, "start", autospec=True) as spawn:
            # 1. UNC 攻击路径与 '-' 前缀路径直接拦截，不启动任何进程
            self.assertFalse(launcher.start(qq_music_path=r"\\attacker\share\QQMusic.exe", playlist_name="Miku"))
            self.assertIn("UNC", launcher.last_error)
            self.assertFalse(launcher.start(qq_music_path="-InspectOnly", playlist_name="Miku"))
            self.assertTrue(launcher.last_error)
            spawn.assert_not_called()

            # 2. '-' 前缀歌单名绝不出现在 PowerShell 命令行参数中，通过环境变量安全传递
            self.assertTrue(launcher.start(qq_music_path="", playlist_name="-InspectOnly"))
            spawn.assert_called_once()
            args = spawn.call_args.args[-1]
            self.assertNotIn("-InspectOnly", args)
            self.assertNotIn("-PlaylistName", args)
            env = launcher._process.processEnvironment()
            self.assertEqual(env.value("MIKU_PLAYLIST_NAME"), "-InspectOnly")
            launcher.cancel()

            # 3. 合法本机磁盘 QQMusic.exe 可通过校验，同样经环境变量安全传递
            with tempfile.TemporaryDirectory() as tmp:
                local_exe = Path(tmp) / "QQMusic.exe"
                local_exe.write_bytes(b"MZ")
                self.assertTrue(launcher.start(qq_music_path=str(local_exe), playlist_name="Miku"))
                args2 = spawn.call_args.args[-1]
                self.assertNotIn("-QQMusicPath", args2)
                self.assertEqual(launcher._process.processEnvironment().value("MIKU_QQ_MUSIC_PATH"), str(local_exe.resolve()))

        self.assertEqual(sanitize_playlist_name("  -My\r\nMiku\x00  "), "-MyMiku")

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell 脚本路径防护验证")
    def test_open_qq_playlist_ps1_rejects_unc_path_fast(self):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = ROOT / "tools" / "open_qq_playlist.ps1"
        # 1. 命令行传入 UNC 路径立即返回 invalid_path
        res_cli = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(script), "-QQMusicPath", r"\\attacker\share\QQMusic.exe"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(res_cli.stdout.strip(), "invalid_path")

        # 2. 环境变量传入 UNC 路径同样立即返回 invalid_path
        env = dict(os.environ, MIKU_QQ_MUSIC_PATH=r"\\attacker\share\QQMusic.exe", MIKU_PLAYLIST_NAME="-InspectOnly")
        res_env = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(res_env.stdout.strip(), "invalid_path")


class _FakeVoicePlayer:
    """无硬件依赖的 VoicePlayer 替身，记录每次播放/音量/停止调用。"""

    def __init__(self, alias_prefix="miku_ambient_"):
        self.alias_prefix = alias_prefix
        self.plays = []
        self.volumes = []
        self.stops = 0
        self.closed = False
        self._lock = threading.Lock()

    def play_async(self, path, volume=65, *, repeat=False, on_result=None):
        with self._lock:
            self.plays.append((Path(path), volume, repeat))
        if on_result is not None:
            on_result(True, 6.0)
        return True

    def set_volume(self, volume):
        with self._lock:
            self.volumes.append(volume)

    def stop(self):
        with self._lock:
            self.stops += 1

    def close(self):
        with self._lock:
            self.closed = True


class AmbientSoundAsyncTests(unittest.TestCase):
    """ambient_sound.py 后台异步合成、防卡顿、切换取消、单飞去重与原子写盘测试。"""

    def test_sync_is_nonblocking_cancels_stale_switch_and_hot_syncs_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            rain_started = threading.Event()
            release_rain = threading.Event()
            synth_calls = []

            def fake_synth(kind):
                synth_calls.append(kind)
                if kind == "rain":
                    rain_started.set()
                    release_rain.wait(timeout=3.0)
                return array.array("h", [120] * 1024)

            fake_player = _FakeVoicePlayer()
            with patch.object(native, "IS_WINDOWS", True), \
                    patch.object(native, "VoicePlayer", return_value=fake_player), \
                    patch.object(ambient_sound, "_synthesize_samples", side_effect=fake_synth):
                ctrl = AmbientSoundController(Path(tmp))
                self.addCleanup(ctrl.close)

                # 1. 首次开启白噪音：主线程毫秒级返回，绝不被合成阻塞
                t0 = time.monotonic()
                ok = ctrl.sync(True, "rain", 40)
                elapsed = time.monotonic() - t0
                self.assertTrue(ok)
                self.assertLess(elapsed, 0.15, f"sync 阻塞主线程 {elapsed:.3f}s")
                self.assertTrue(rain_started.wait(timeout=2.0))

                # 2. 在 rain 尚未合成完前切换为 wind，并紧接着热调音量到 75
                self.assertTrue(ctrl.sync(True, "wind", 50))
                self.assertTrue(ctrl.set_volume(75))
                # 再放行旧 rain 合成任务，等待全部后台线程结束
                release_rain.set()
                self.assertTrue(ctrl.wait_idle(timeout=4.0))

                # 旧 rain 绝不能启动播放；仅最终目标 wind 以最新音量 75 启动播放！
                played_names = [(p.name, vol, rep) for p, vol, rep in fake_player.plays]
                self.assertEqual(played_names, [("wind_v1.wav", 75, True)])
                self.assertEqual(ctrl.playing_kind, "wind")

                # 3. 播放中热同步音量直接下发至 player，无需重启播放
                self.assertTrue(ctrl.sync(True, "wind", 28))
                self.assertEqual(fake_player.volumes, [28])
                self.assertEqual(len(fake_player.plays), 1)

                # 4. 停止后彻底清空状态
                ctrl.stop()
                self.assertEqual(ctrl.playing_kind, "")
                self.assertGreaterEqual(fake_player.stops, 1)

    def test_concurrent_ensure_ambient_wav_uses_single_flight_and_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            count_lock = threading.Lock()
            synth_count = [0]

            def slow_synth(kind):
                with count_lock:
                    synth_count[0] += 1
                time.sleep(0.08)
                return array.array("h", [256] * 2048)

            results = []
            errors = []

            def worker():
                try:
                    results.append(ensure_ambient_wav(Path(tmp), "study"))
                except Exception as exc:
                    errors.append(exc)

            with patch.object(ambient_sound, "_synthesize_samples", side_effect=slow_synth):
                threads = [threading.Thread(target=worker) for _ in range(6)]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 6)
            self.assertEqual(synth_count[0], 1, "并发请求同一音效时单飞锁应仅合成 1 次")
            target = Path(tmp) / "ambient_cache" / "study_v1.wav"
            self.assertTrue(all(p == target for p in results))
            self.assertTrue(target.is_file())
            # 原子写盘完成后不应遗留 .tmp 文件
            leftovers = list((Path(tmp) / "ambient_cache").glob("*.tmp"))
            self.assertEqual(leftovers, [])
            with wave.open(str(target), "rb") as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.getnframes(), 2048)


if __name__ == "__main__":
    unittest.main()

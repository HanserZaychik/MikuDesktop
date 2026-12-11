"""Run the actual worker protocol with a fake player; host checks are read-only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
import qq_music_controls as controls


MOCK_PLAYER = """
import json, sys
path = sys.argv[1]
level = 82
for line in sys.stdin:
    cmd = line.strip()
    with open(path, "a") as f:
        f.write(cmd + "\\n")
    if cmd.startswith("volume "):
        level = int(cmd.split()[1])
    response = dict(ok=cmd != "previous", capabilities=["play","pause","previous","next","volume"], volume=level)
    print(json.dumps(response), flush=True)
"""


class QQControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = folder / "commands.txt"
        self.helper = self.enterContext(patch.object(controls, "_helper_command", return_value=(
            sys.executable, ["-u", "-c", MOCK_PLAYER, str(self.log)])))
        self.controller = controls.QQMusicControls()
        self.addCleanup(self.controller.close)
        self.failures = []
        self.controller.failed.connect(self.failures.append)

    def until(self, check):
        deadline = time.monotonic() + 4
        while not check() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(check())

    def commands(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_refresh_is_read_only_reuses_worker_and_reports_capabilities(self):
        self.assertFalse(self.controller.capabilities)
        self.assertIsNone(self.controller.volume)
        self.controller.refresh()
        self.controller.refresh()
        self.until(lambda: self.controller.volume == 82)
        self.assertEqual(self.controller.capabilities, {"previous", "next", "volume", "play", "pause"})
        self.controller.refresh()
        self.until(lambda: self.commands() == ["refresh", "refresh"])
        self.assertEqual(self.helper.call_count, 1)
        self.assertFalse(self.failures)

    def test_transport_order_and_worker_rejection_does_not_replay_command(self):
        for command in ("previous", "pause", "next", "play"):
            self.assertTrue(self.controller.request(command))
        self.until(lambda: self.controller._in_flight is None)
        self.assertEqual(self.commands(), ["previous", "pause", "next", "play"])
        self.assertEqual(len(self.failures), 1)
        self.assertFalse(self.controller.request("global_toggle"))
        self.controller.close()
        self.assertFalse(self.controller.request("next"))

    def test_drag_writes_only_latest_value_and_confirms_real_value(self):
        levels = []
        self.controller.volume_changed.connect(levels.append)
        for value in (50, 34, 18):
            self.assertTrue(self.controller.set_volume(value))
        self.assertFalse(self.controller.set_volume(-1))
        self.assertFalse(self.controller.set_volume(True))
        self.until(lambda: self.controller.volume == 18)
        self.assertEqual(levels, [18])
        self.assertEqual(self.commands(), ["volume 18"])

    def test_lost_reply_never_repeats_a_skip(self):
        self.helper.return_value = (sys.executable, ["-c", "import sys;sys.stdin.readline();sys.exit(3)"])
        self.controller.request("next")
        self.until(lambda: bool(self.failures))
        self.assertFalse(self.controller.capabilities)
        self.assertIsNone(self.controller._process)
        self.assertEqual(self.helper.call_count, 1)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell media transport")
class QQPowerShellTests(unittest.TestCase):
    def test_drives_only_the_requested_method_on_mock_session(self):
        shell, args = controls._helper_command()
        helper = Path(args[-1])
        # Load only the production dispatch function, using a test WinRT session.
        script = """
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile('control_qq_music.ps1', [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'parse' }
$function = $tree.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-QQTransport'}, $true)
. ([scriptblock]::Create($function.Extent.Text))
function Complete($op, [Type]$type) { return $op -ceq $script:expected }
$session = [PSCustomObject]@{}
$session | Add-Member ScriptMethod TryPlayAsync {'play'}
$session | Add-Member ScriptMethod TryPauseAsync {'pause'}
$session | Add-Member ScriptMethod TrySkipPreviousAsync {'previous'}
$session | Add-Member ScriptMethod TrySkipNextAsync {'next'}
foreach ($command in @('previous','next','play','pause')) {
    $script:expected = $command
    if (-not (Invoke-QQTransport $session $command)) { throw 'wrong method' }
}
if (Invoke-QQTransport $session 'toggle') { throw 'unexpected method' }
"""
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], cwd=helper.parent,
                                capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    @unittest.skipUnless(os.getenv("MIKU_TEST_QQ_SESSION") == "1", "opt in to inspect host QQ Music")
    def test_live_inspection_uses_application_volume_and_media_capabilities(self):
        shell, arguments = controls._helper_command()
        result = subprocess.run([shell, *arguments, "-Inspect"], capture_output=True, timeout=16, check=True)
        data = json.loads(result.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(set(data["capabilities"]) <= {"previous", "next", "volume", "play", "pause"})
        self.assertEqual(data["volume"] is not None, "volume" in data["capabilities"])

    @unittest.skipUnless(os.getenv("MIKU_TEST_QQ_SESSION") == "1", "opt in to inspect host QQ Music")
    def test_real_qt_channel_handles_a_second_read_without_restarting(self):
        app = QApplication.instance() or QApplication([])
        ctrl = controls.QQMusicControls()
        self.addCleanup(ctrl.close)
        ctrl.refresh()
        original = ctrl._process
        self.assertIsNotNone(original)
        for attempt in range(2):
            if attempt:
                ctrl.refresh()
            deadline = time.monotonic() + 8
            while ctrl._in_flight and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            self.assertIsNone(ctrl._in_flight)
            self.assertIs(ctrl._process, original)

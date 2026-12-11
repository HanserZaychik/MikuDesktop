"""QQ playlist actions are bounded, deduplicated and safe to cancel."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication
from qq_playlist import QQPlaylistLauncher


class QQPlaylistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.launcher = QQPlaylistLauncher()
        self.addCleanup(self.launcher.close)
        self.results = []
        self.launcher.finished.connect(lambda ok, message: self.results.append((ok, message)))

    def test_launch_is_deduplicated_and_only_current_process_can_report(self):
        with patch.object(QProcess, "start", autospec=True) as spawn:
            self.assertTrue(self.launcher.start())
            old = self.launcher._process
            self.assertFalse(self.launcher.start())
            self.launcher.cancel()
            self.assertTrue(self.launcher.start())
            new = self.launcher._process
            self.launcher._complete(old)
            self.assertIs(self.launcher._process, new)
            self.assertEqual(self.results, [])
            self.assertEqual(spawn.call_count, 2)
            self.launcher.close()
            self.assertFalse(self.launcher.start())

    def test_only_explicit_submission_is_reported_as_success(self):
        for token, ok in ((b"submitted\r\n", True), (b"covered", False),
                          (b"no_playlist", False), (b"ready", False), (b"", False)):
            child = Mock()
            child.readAllStandardOutput.return_value = token
            child.readAllStandardError.return_value = b""
            self.launcher._process = child
            self.launcher._complete(child)
            self.launcher._complete(child)
            self.assertEqual(self.results[-1][0], ok)
        self.assertEqual(len(self.results), 5)

    def test_timeout_reports_failure_once_and_ignores_late_ack(self):
        child = Mock()
        child.state.return_value = QProcess.Running
        self.launcher._process = child
        self.launcher._timed_out()
        self.launcher._complete(child)
        child.kill.assert_called_once()
        self.assertEqual(len(self.results), 1)
        self.assertFalse(self.results[0][0])

    def test_client_failure_keeps_stage_and_hresult_without_exposing_client_text(self):
        child = Mock()
        child.readAllStandardOutput.return_value = b"client_error:page.read:COMException:80010108:get_accState"
        child.readAllStandardError.return_value = b""
        self.launcher._process = child
        self.launcher._complete(child)
        ok, message = self.results[-1]
        self.assertFalse(ok)
        self.assertIn("page.read", message)
        self.assertIn("get_accState", message)
        self.assertIn("0x80010108", message)

    @unittest.skipUnless(os.name == "nt", "Windows MSAA provider")
    def test_virtualized_rail_and_playlist_ownership(self):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        app_dir = Path(__file__).resolve().parents[1]
        commands = """$ErrorActionPreference='Stop'
Add-Type -AssemblyName Accessibility
$source=[IO.File]::ReadAllText((Resolve-Path 'tools/QQPlaylistControls.cs').Path)
$checks=[IO.File]::ReadAllText((Resolve-Path 'tests/qq_playlist_navigation.cs').Path)
Add-Type -TypeDefinition ($source+[Environment]::NewLine+$checks) -ReferencedAssemblies 'System.dll','System.Core.dll','Accessibility.dll'
[PlaylistNavigationChecks]::Run()"""
        test = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", commands],
                              cwd=app_dir, capture_output=True, timeout=16)
        self.assertEqual(test.returncode, 0, test.stderr.decode(errors="replace"))

    @unittest.skipUnless(os.name == "nt" and os.getenv("MIKU_TEST_QQ_PLAYLIST") == "1",
                         "Opt in with the Miku playlist visible in the QQ Music client")
    def test_live_helper_identifies_the_real_playlist_without_clicking(self):
        helper = Path(__file__).resolve().parents[1] / "tools/open_qq_playlist.ps1"
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive",
                                 "-ExecutionPolicy", "RemoteSigned", "-File", str(helper), "-InspectOnly"],
                                capture_output=True, timeout=18, check=True)
        self.assertEqual(result.stdout.strip(), b"ready")


if __name__ == "__main__":
    unittest.main()

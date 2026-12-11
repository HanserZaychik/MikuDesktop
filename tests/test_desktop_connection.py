"""Run the Qt transport with a local worker; no bot or network is required."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import desktop_connection


class TransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.launcher = self.folder/".venv"/"Scripts"/"python.exe"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.touch()
        (self.folder/"miku_bot").mkdir()
        (self.folder/"bridge.py").write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    r=json.loads(line)\n"
            "    if r.get('text') == 'hold': r['kind']='voice_part'\n"
            "    r['ok']=True\n"
            "    print(json.dumps(r), flush=True)\n", encoding="utf-8")
        self.enterContext(patch.object(desktop_connection, "ROOT", self.folder))
        self.bridge = desktop_connection.Bridge(SimpleNamespace(root=self.folder, settings={"bot_root":str(self.folder)}))
        self.addCleanup(self.close_bridge)
        self.results = []
        self.bridge.result.connect(self.results.append)

    def close_bridge(self):
        self.bridge.stop()
        self.bridge.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def until(self, condition):
        deadline = time.monotonic()+5
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(condition())

    def test_cancel_then_retry_ignores_old_worker_and_reclaims_finished_children(self):
        shutil.copy2(sys.executable, self.launcher)
        config = Path(sys.prefix)/"pyvenv.cfg"
        if config.exists():
            shutil.copy2(config, self.launcher.parents[1]/config.name)
        self.enterContext(patch.object(QProcess, "waitForStarted", side_effect=AssertionError("blocked UI")))
        parts = []
        self.bridge.voice_part.connect(parts.append)
        self.bridge.send("chat", "hold")
        self.until(lambda: bool(parts))
        self.bridge.cancel()
        self.assertFalse(self.bridge.busy)
        self.bridge.send("probe")
        self.until(lambda: bool(self.results))
        self.assertEqual([(r["kind"], r["id"], r["ok"]) for r in self.results], [("probe", 2, True)])
        self.until(lambda: len(self.bridge.findChildren(QProcess)) == 1)
        self.bridge.send("status")
        self.until(lambda: len(self.results)==2)
        self.assertEqual(self.results[-1]["id"], 3)

    def test_failed_launch_reports_once_and_releases_worker(self):
        self.bridge.send("probe")
        self.until(lambda: bool(self.results))
        self.assertEqual(len(self.results), 1)
        self.assertFalse(self.results[0]["ok"])
        self.assertFalse(self.bridge.busy)
        self.assertIsNone(self.bridge.process)
        self.until(lambda: not self.bridge.findChildren(QProcess))

"""The scheduled task follows the copy of FrameMedic in use. Never touches the real Task Scheduler:
status() and install() are replaced with fakes."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("FRAMEMEDIC_HOME", tempfile.mkdtemp(prefix="fm-task-"))

from framemedic import scheduler  # noqa: E402

SCH = {"enabled": True, "start_at": "23:00", "end_at": "", "grace_minutes": 3, "run_when_logged_off": False}


class TestTaskTarget(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fm-task-copies-")
        self.mine = os.path.join(self.dir, "Installed", "FrameMedic.exe")
        self.old = os.path.join(self.dir, "Downloads", "FrameMedic.exe")
        patches = [mock.patch.object(scheduler, "launch_command", lambda: (self.mine, "run", os.path.dirname(self.mine))),
                   mock.patch.object(scheduler, "install", side_effect=lambda *a, **k: (True, "ok")),
                   mock.patch.object(scheduler, "_ps", side_effect=AssertionError("must not call Task Scheduler"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_other_copy_detection(self):
        self.assertIsNone(scheduler.runs_other_copy({"installed": True, "execute": self.mine}))
        self.assertIsNone(scheduler.runs_other_copy({"installed": True, "execute": f'"{self.mine.upper()}"'}))
        self.assertEqual(scheduler.runs_other_copy({"installed": True, "execute": self.old}), self.old)

    def test_needs_repair(self):
        self.assertTrue(scheduler.needs_repair(SCH, {"installed": False}))
        self.assertTrue(scheduler.needs_repair(SCH, {"installed": True, "execute": self.old}))
        self.assertFalse(scheduler.needs_repair(SCH, {"installed": True, "execute": self.mine}))
        self.assertFalse(scheduler.needs_repair({**SCH, "enabled": False}, {"installed": False}))

    def test_auto_repair_only_when_old_copy_is_gone_and_built(self):
        st = {"installed": True, "execute": self.old}
        with mock.patch.object(scheduler, "status", lambda: st):
            self.assertIsNone(scheduler.auto_repair(SCH))                   # running from source: never
            with mock.patch.object(sys, "frozen", True, create=True):
                msg = scheduler.auto_repair(SCH)                            # old copy doesn't exist
                self.assertIn("repointed", msg)
                scheduler.install.assert_called_once_with("23:00", "", False, 3)
                scheduler.install.reset_mock()
                os.makedirs(os.path.dirname(self.old))
                open(self.old, "wb").close()                                # both copies exist: leave it
                self.assertIsNone(scheduler.auto_repair(SCH))
                self.assertIsNone(scheduler.auto_repair({**SCH, "enabled": False}))
                scheduler.install.assert_not_called()


if __name__ == "__main__":
    unittest.main()

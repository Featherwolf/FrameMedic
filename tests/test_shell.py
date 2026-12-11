"""The test suite never opens an Explorer window: every open-folder call goes through gui.shell."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class TestTheTestsNeverOpenAWindow(unittest.TestCase):
    def test_open_and_show_do_nothing_under_the_tests(self):
        from framemedic.gui import shell
        with mock.patch.object(shell.os, "startfile", create=True) as start, \
                mock.patch.object(shell.subprocess, "Popen") as popen:
            shell.open_path(r"C:\x")
            shell.show_in_folder(r"C:\x\y.zip")
            start.assert_not_called()
            popen.assert_not_called()
            with mock.patch.dict(os.environ, {"FRAMEMEDIC_TEST_VAULT": ""}):
                shell.open_path(r"C:\x")
                shell.show_in_folder(r"C:\x\y.zip")
            start.assert_called_once()
            popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()

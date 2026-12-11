"""0.3.0-beta.15: portable copies update by hand (the owner's decision), and round 8's findings that this beta
introduced.

A portable copy never replaces its own exe: its update is downloaded, checked and saved to Downloads (never
over a file), automatic install only offers it, and the command line saves it too. Going back with the
installer is passed to Setup only for a confirmed, prepared step back. Exports leave out the deletion log.
Windows' "Non-Recoverable Error" counts as a failing disk."""
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import diagnostics, engine, paths, smart, updater  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r10-")
        self._verified = _testenv.checked_downloads()
        self._verified.start()

    def tearDown(self):
        self._verified.stop()
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestPortableCopiesUpdateByHand(_Home):
    def test_the_portable_self_swap_is_gone(self):
        for name in ("apply", "_apply", "_atomic_replace", "_hardlink", "_place_new", "_UpdateLock", "PublishError"):
            self.assertFalse(hasattr(updater, name), name)

    def test_automatic_install_only_offers_a_portable_update(self):
        s = {"updates": {"auto_install": True, "include_betas": False}}
        info = {"version": "99.0.0", "setup_url": "x"}
        what, _why = updater.auto_install_decision(s, info, scan_running=False, mode="exe", admin=False)
        self.assertEqual(what, "notify")
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Portable\FrameMedic-Portable.exe"):
            self.assertFalse(updater.needs_admin("exe"))

    def test_a_checked_download_is_saved_never_over_a_file(self):
        src = os.path.join(tempfile.mkdtemp(prefix="fm-b15r10-d-"), "dl.exe")
        with open(src, "wb") as f:
            f.write(b"the checked download")
        folder = tempfile.mkdtemp(prefix="fm-b15r10-dl-")
        with open(os.path.join(folder, "FrameMedic-99.0.0.exe"), "wb") as f:
            f.write(b"yours")
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_exe_kind", return_value="app"), \
                mock.patch.object(updater, "_installed_version", return_value="99.0.0"):
            dest = updater.save_verified_copy(src, "99.0.0", "app", folder=folder)
        self.assertEqual(os.path.basename(dest), "FrameMedic-99.0.0 (2).exe")
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"the checked download")
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_exe_kind", return_value="app"), \
                mock.patch.object(updater, "_installed_version", return_value="98.0.0"):
            with self.assertRaises(updater.UpdateError):             # not the version offered
                updater.save_verified_copy(src, "99.0.0", "app", folder=folder)
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_exe_kind", return_value="setup"), \
                mock.patch.object(updater, "_installed_version", return_value="99.0.0"):
            with self.assertRaises(updater.UpdateError):             # the installer isn't the app
                updater.save_verified_copy(src, "99.0.0", "app", folder=folder)
        self.assertEqual(sorted(os.listdir(folder)), ["FrameMedic-99.0.0 (2).exe", "FrameMedic-99.0.0.exe"])

    def test_the_window_saves_a_portable_update_and_changes_nothing_else(self):
        from framemedic.gui import dialog_update
        app = QApplication.instance() or QApplication([])
        _KEEP.append(app)
        info = {"version": "99.0.0", "tag": "v99.0.0", "notes": "", "page": "x", "size": 1}
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Portable\FrameMedic-Portable.exe"), \
                mock.patch.object(updater, "install_dir", return_value=None):
            d = dialog_update.UpdateDialog(None, info)
        _KEEP.append(d)
        d.kind = "exe"
        d.downloaded(os.path.join(tempfile.mkdtemp(), "dl.exe"))
        self.assertIn("Save to Downloads", [b.text() for b in d.findChildren(dialog_update.QPushButton)])
        import contextlib
        with mock.patch.object(updater, "held", return_value=contextlib.nullcontext(None)), \
                mock.patch.object(updater, "_installed_version", return_value="99.0.0"), \
                mock.patch.object(updater, "save_verified_copy", return_value=r"C:\Downloads\FrameMedic-99.0.0.exe") as save, \
                mock.patch.object(updater, "run_setup") as rs, mock.patch.object(dialog_update, "open_path"):
            d.install()
        save.assert_called_once()
        rs.assert_not_called()

    def test_the_command_line_saves_a_portable_update(self):
        from framemedic import cli
        args = mock.Mock(install=True, force=False)
        with mock.patch.object(updater, "latest", return_value={"version": "99.0.0", "page": "x"}), \
                mock.patch.object(updater, "current_exe", return_value=r"C:\Portable\FrameMedic-Portable.exe"), \
                mock.patch.object(updater, "install_dir", return_value=None), \
                mock.patch.object(updater, "download", return_value="dl.exe"), \
                mock.patch.object(updater, "save_verified_copy", return_value=r"C:\Downloads\FrameMedic-99.0.0.exe") as save:
            cli.cmd_update(args)
        save.assert_called_once_with("dl.exe", "99.0.0", "app")


class TestGoingBackOnlyWhenChosenAndPrepared(_Home):
    def test_a_newer_chosen_version_is_never_passed_as_going_back(self):
        from framemedic.gui import dialog_update
        app = QApplication.instance() or QApplication([])
        _KEEP.append(app)
        info = {"version": "99.0.0", "tag": "v99.0.0", "notes": "", "page": "x", "setup_url": "x", "size": 1}
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic.exe"):
            d = dialog_update.UpdateDialog(None, info, chosen=True)
        _KEEP.append(d)
        d.kind, d.new_exe = "setup", "setup.exe"
        import contextlib
        with mock.patch.object(updater, "held", return_value=contextlib.nullcontext(None)), \
                mock.patch.object(updater, "_installed_version", return_value="99.0.0"), \
                mock.patch.object(updater, "run_setup") as rs:
            d.install()
        self.assertFalse(rs.call_args.kwargs["allow_older"])


class TestExportsAndDrives(_Home):
    def test_exports_leave_out_the_deletion_log(self):
        os.makedirs(paths.log_dir(), exist_ok=True)
        with open(os.path.join(paths.log_dir(), "deletions.log"), "w", encoding="utf-8") as f:
            f.write("2026-01-01 00:00:00 deleted something an earlier version wrote\n")
        out = tempfile.mkdtemp(prefix="fm-b15r10-x-")
        for deid in (True, False):
            with zipfile.ZipFile(diagnostics.export(out, deidentified=deid)) as z:
                self.assertFalse([n for n in z.namelist() if "deletions" in n])

    def test_a_non_recoverable_error_is_failing(self):
        disks = [{"DeviceId": 1, "SerialNumber": "S1", "HealthStatus": "Unknown", "OperationalStatus": ["Non-Recoverable Error"]}]
        with mock.patch.object(smart, "_ps_json", side_effect=[disks, []]):
            self.assertEqual(smart._windows_disks()[0]["status"], "failing")

    def test_rollback_hands_its_fingerprint_to_the_move(self):
        src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "framemedic",
                                "engine.py"), encoding="utf-8").read()
        i = src.index("def _put_back(")
        self.assertIn("safe_move(q, orig, expect_qid=recorded)", src[i:src.index("\ndef ", i + 10)])
        self.assertFalse(hasattr(engine, "repair_notes"))


if __name__ == "__main__":
    unittest.main()

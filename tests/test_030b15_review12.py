"""0.3.0-beta.15, tenth review round (blockers are only what this beta introduced or made worse).

Radarr's arrival and the server-path mapping are as in 0.3.0-beta.14 again (plus stricter ID checks): no
separate file-record lookup, no path joining of this beta's own; a malformed drive attribute never hides a
valid failure counter, and a drive check that couldn't finish keeps earlier failures; Save to Downloads writes
and names its copy through one hold; a portable copy never goes back to a version that can't keep saved keys
apart."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import clients, smart, updater  # noqa: E402

_KEEP = []


class TestArrivalAndMappingAsInBeta14(unittest.TestCase):
    def test_radarr_asks_only_for_the_movie(self):
        arr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32, [("/movies", "D:\\Films")])
        asked = []
        movie = {"id": 1, "hasFile": True, "path": "/movies/A", "movieFile": {"id": 4, "relativePath": "\\Other.mkv"}}

        def call(method, path, *a, **k):
            asked.append(path)
            return movie
        with mock.patch.object(arr, "call", side_effect=call):
            got = arr.current_file(1, [1])
        self.assertEqual(asked, ["/movie/1"])                          # no separate file-record lookup
        self.assertNotEqual(got, "D:\\Films\\A\\Other.mkv")             # a backslash name isn't joined into the folder

    def test_a_drive_rooted_path_isnt_taken_for_a_share(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:8989", "k" * 32, [("\\\\host\\share", "D:\\Films")])
        self.assertNotEqual(arr.to_local("\\host\\share\\Show\\Other.mkv"), "D:\\Films\\Show\\Other.mkv")
        self.assertEqual(arr.to_local("\\\\host\\share\\Show\\a.mkv"), "D:\\Films\\Show\\a.mkv")


class TestDriveFailuresKept(unittest.TestCase):
    def test_a_malformed_attribute_never_hides_a_failure_counter(self):
        d = smart.classify_smartctl("/dev/sda", {"smart_status": {"passed": True}, "ata_smart_attributes": {"table": [
            {"id": 5, "raw": {"value": 101}}, {"id": [], "raw": {}}, {"id": 5, "raw": {"value": "x"}}]}})
        self.assertEqual(d["status"], "failing")

    def test_a_check_that_couldnt_finish_keeps_earlier_failures(self):
        prev = [{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "failing"}]
        new = [{"disk": "Disk 1", "model": "N", "serial": "S2", "status": "healthy"}]
        self.assertEqual([d["status"] for d in smart.keep_failures(prev, new, complete=False)], ["healthy", "failing"])
        self.assertEqual([d["status"] for d in smart.keep_failures(prev, new, complete=True)], ["healthy"])
        rechecked = new + [{"disk": "/dev/sda", "serial": "S1", "status": "healthy"}]
        self.assertEqual(len(smart.keep_failures(prev, rechecked, complete=True)), 2)     # re-checked: not carried
        self.assertEqual(len(smart.keep_failures(prev, rechecked, complete=False)), 3)    # an incomplete check never clears

    def test_the_scan_says_when_it_couldnt_finish(self):
        rep = {}
        with mock.patch.object(smart, "_windows_disks", return_value=[]), \
                mock.patch.object(smart, "_smartctl_disks", side_effect=OSError("smartctl went away")):
            smart.scan("C:\\smartctl.exe", rep)
        self.assertFalse(rep["complete"])


@unittest.skipUnless(os.name == "nt", "Windows holds")
class TestSaveThroughOneHold(unittest.TestCase):
    def test_the_copy_is_written_and_named_through_one_hold(self):
        from framemedic import winfile
        d = tempfile.mkdtemp(prefix="fm-b15r12-")
        src = os.path.join(d, "dl.exe")
        with open(src, "wb") as f:
            f.write(b"checked" * 100)
        out = os.path.join(d, "Downloads")
        os.makedirs(out)
        seen = {}
        real = winfile.Handle.rename

        def rename(handle, dest, replace=False):
            try:                                   # nobody else can write to the copy while it's held
                with open(handle.path, "ab"):
                    seen["writable"] = True
            except OSError:
                seen["writable"] = False
            return real(handle, dest, replace)
        with winfile.Handle(src, winfile.GENERIC_READ, winfile.SHARE_READ) as f, \
                mock.patch.object(winfile.Handle, "rename", rename):
            dest = updater._save_through_handle(f, out, "FrameMedic-9.9.9")
        self.assertFalse(seen["writable"])
        with open(dest, "rb") as fh:
            self.assertEqual(fh.read(), b"checked" * 100)
        self.assertEqual(os.listdir(out), ["FrameMedic-9.9.9.exe"])


class TestPortableNeverGoesBackTooFar(unittest.TestCase):
    def test_versions_that_cant_keep_keys_apart_arent_offered(self):
        from framemedic.gui.dialog_versions import VersionsDialog
        app = QApplication.instance() or QApplication([])
        _KEEP.append(app)
        with mock.patch("framemedic.updater.releases", return_value=[]):
            v = VersionsDialog(None, open_installer=lambda r: None)
        _KEEP.append(v)
        rels = [{"version": "0.2.0", "setup_url": "x"}, {"version": "0.3.0-beta.14", "setup_url": "x"}]
        with mock.patch("framemedic.updater.install_dir", return_value=None):        # a portable copy
            v._loaded(rels)
        self.assertEqual([v.list.item(i).data(0x0100)["version"] for i in range(v.list.count())], ["0.3.0-beta.14"])


if __name__ == "__main__":
    unittest.main()

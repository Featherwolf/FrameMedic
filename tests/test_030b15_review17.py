"""0.3.0-beta.15, fifteenth review round (blockers are only what this beta introduced or made worse).

Drive readings: what beta.14 did with a reading's details when saving it (sizes, hours, temperatures, text for
the database) is checked too, so a detail beta.14 couldn't save makes that disk unknown and the check unfinished.
Quarantine across drives: only the end of the list counts as a complete list of a file's extra data streams, and
the copy's streams are checked (list and contents) before the original is removed."""
import ctypes
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine, smart, winfile  # noqa: E402

SMART_FAILURE = [{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "failing", "source": "smartctl"}]
WINDOWS_FAILURE = [{"disk": "Disk 0", "model": "M", "serial": "S1", "status": "failing", "source": "Windows"}]


def kept(prev, got, complete):
    return sorted(d["status"] for d in smart.keep_failures(prev, got or [], complete))


def smartctl_read(report):
    def run_tool(args, *a, **k):
        if "--scan-open" in args:
            return 0, json.dumps({"devices": [{"name": "/dev/sda"}]}), "", False
        return 0, json.dumps(report), "", False
    rep = {"complete": True}
    with mock.patch.object(smart, "run_tool", side_effect=run_tool):
        got = smart._smartctl_disks("C:\\smartctl.exe", rep)
    return got, rep["complete"]


class TestDetailsBeta14CouldntSave(unittest.TestCase):
    def test_smartctl_details(self):
        for extra in ({"power_on_time": {"hours": "100"}}, {"user_capacity": {"bytes": "abc"}}, {"model_name": ["x"]}):
            got, complete = smartctl_read({"serial_number": "S1", "smart_status": {"passed": True}, **extra})
            self.assertFalse(complete, extra)
            self.assertIn("failing", kept(SMART_FAILURE, got, complete), extra)
        got, complete = smartctl_read({"serial_number": "S1", "smart_status": {"passed": True},
                                       "power_on_time": {"hours": 100}, "user_capacity": {"bytes": 1000}})
        self.assertTrue(complete)
        self.assertEqual(kept(SMART_FAILURE, got, complete), ["healthy"])

    def test_windows_hours(self):
        for hours, want_complete in (("1000", False), (1000, True)):
            rep = {"complete": True}
            with mock.patch.object(smart, "_ps_json", side_effect=[[{"DeviceId": "0", "SerialNumber": "S1", "HealthStatus": "Healthy"}],
                                                                   [{"DeviceId": "0", "PowerOnHours": hours}]]):
                got = smart._windows_disks(rep)
            self.assertEqual(rep["complete"], want_complete, hours)
            self.assertEqual("failing" in kept(WINDOWS_FAILURE, got, rep["complete"]), not want_complete)


@unittest.skipUnless(os.name == "nt", "NTFS data streams")
class TestStreamsAcrossDrives(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fm-b15r17-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_listing_error_isnt_the_end_of_the_list(self):
        src = os.path.join(self.dir, "b.mkv")
        open(src, "wb").write(b"y" * 5000)
        open(src + ":Zone.Identifier", "w").write("z")
        real = ctypes.WinDLL("kernel32", use_last_error=True)

        class Failing:
            def __getattr__(self, n):
                return getattr(real, n)

            @staticmethod
            def FindNextStreamW(h, p):
                ctypes.set_last_error(5)
                return False
        with mock.patch("ctypes.WinDLL", return_value=Failing()), self.assertRaises(OSError):
            winfile.named_streams(src)

    def test_a_move_across_drives_keeps_every_stream_and_stops_if_listing_fails(self):
        src = os.path.join(self.dir, "a.mkv")
        open(src, "wb").write(b"x" * 5000)
        open(src + ":Zone.Identifier", "w").write("[ZoneTransfer]\nZoneId=3\n")
        dst = os.path.join(self.dir, "q", "a.mkv")
        os.makedirs(os.path.dirname(dst))

        def other_drive(self, dest, replace=False):
            raise OSError(17, "not the same drive")
        with mock.patch.object(winfile.Handle, "rename", other_drive):
            with mock.patch.object(winfile, "named_streams", side_effect=OSError(5, "couldn't list")), \
                    self.assertRaises(OSError):
                engine.safe_move(src, dst)
            self.assertTrue(os.path.exists(src))                            # nothing removed
            self.assertFalse(os.path.exists(dst))
            engine.safe_move(src, dst)
        self.assertFalse(os.path.exists(src))
        self.assertEqual(winfile.named_streams(dst), [(":Zone.Identifier:$DATA", 26)])
        self.assertIn("ZoneId=3", open(dst + ":Zone.Identifier").read())


if __name__ == "__main__":
    unittest.main()

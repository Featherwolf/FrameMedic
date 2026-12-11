"""0.3.0-beta.15, sixteenth review round (blockers are only what this beta introduced or made worse).

Drive health: a device entry whose type isn't text, a value SQLite can't store (checked by SQLite itself), or
reliability counters beta.14 couldn't read (even with no disks listed) means the check didn't finish; a failure
SMART found is gone only if SMART ran and doesn't see the disk; a scan that can't be saved still reaches the
brake, and saving never fails on text a disk reports. Quarantine across drives uses Windows' own copy (hidden
and other attributes, extended attributes, every stream), holds the original's streams so nobody can change
them, and keeps both copies if the original changed."""
import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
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
OK = {"serial_number": "S1", "smart_status": {"passed": True}}


def smartctl_read(report, devs=None):
    def run_tool(args, *a, **k):
        if "--scan-open" in args:
            return 0, json.dumps({"devices": devs or [{"name": "/dev/sda"}]}), "", False
        return 0, json.dumps(report), "", False
    rep = {"complete": True}
    with mock.patch.object(smart, "run_tool", side_effect=run_tool):
        got = smart._smartctl_disks("C:\\smartctl.exe", rep)
    return got, rep["complete"]


def drive_table():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE drive_health(at REAL, disk TEXT, model TEXT, serial TEXT, status TEXT, detail TEXT)")
    return con


class TestDriveChecks(unittest.TestCase):
    def test_what_beta14_couldnt_read_or_save_means_not_finished(self):
        self.assertFalse(smartctl_read(OK, devs=[{"name": "/dev/sda", "type": 7}])[1])
        for model in (9223372036854775808, "bad\ud800"):
            got, complete = smartctl_read({**OK, "model_name": model})
            self.assertFalse(complete, model)
            self.assertEqual([d["status"] for d in got], ["unknown"])
        rep = {"complete": True}
        with mock.patch.object(smart, "_ps_json", side_effect=[[], [None]]):
            smart._windows_disks(rep)
        self.assertFalse(rep["complete"])

    def test_a_smart_failure_stays_when_smart_didnt_run(self):
        with mock.patch.object(smart, "_windows_disks", return_value=[{"disk": "Disk 1", "serial": "S2", "status": "healthy"}]):
            rep = {}
            new = smart.scan("", rep)
        got = smart.keep_failures(SMART_FAILURE, new, rep["complete"], rep["ran"])
        self.assertIn("failing", [d["status"] for d in got])
        gone = smart.keep_failures(SMART_FAILURE, new, True, {"Windows", "smartctl"})
        self.assertNotIn("failing", [d["status"] for d in gone])

    def test_a_scan_that_cant_be_saved_still_reaches_the_brake(self):
        fresh = [{"disk": "Disk 0", "serial": "S1", "status": "failing", "source": "Windows", "detail": "x"}]
        con = drive_table()
        with mock.patch.object(smart, "scan", side_effect=lambda s, rep: rep.update(complete=True, ran={"Windows"}) or list(fresh)), \
                mock.patch.object(smart, "_record_rows", side_effect=sqlite3.OperationalError("disk I/O error")):
            disks, complete = smart.check_and_record(con, "")
        self.assertEqual([d["status"] for d in disks], ["failing"])
        self.assertFalse(complete)

    def test_saving_never_fails_on_text_a_disk_reports(self):
        con = drive_table()
        rows = [{"disk": "Disk 0", "serial": "S1", "status": "failing", "source": "Windows", "detail": "x"},
                {"disk": "Disk 1\ud800", "model": "M\ud800", "serial": "S2", "status": "healthy", "source": "Windows", "detail": "ok"}]
        with mock.patch.object(smart, "scan", side_effect=lambda s, rep: rep.update(complete=True, ran={"Windows"}) or list(rows)):
            smart.check_and_record(con, "")
        self.assertIn("failing", [r["status"] for r in smart.latest(con)])


@unittest.skipUnless(os.name == "nt", "Windows file attributes and data streams")
class TestMovesAcrossDrives(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fm-b15r18-")
        self.src = os.path.join(self.dir, "a.mkv")
        open(self.src, "wb").write(b"x" * 100000)
        open(self.src + ":Zone.Identifier", "w").write("[ZoneTransfer]\nZoneId=3\n")
        self.dst = os.path.join(self.dir, "q", "a.mkv")
        os.makedirs(os.path.dirname(self.dst))

    def tearDown(self):
        subprocess.run(["attrib", "-h", "-r", "/s", os.path.join(self.dir, "*")], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def other_drive():
        def rename(self, dest, replace=False):
            raise OSError(17, "not the same drive")
        return mock.patch.object(winfile.Handle, "rename", rename)

    def test_attributes_and_streams_come_along(self):
        ctypes.WinDLL("kernel32").SetFileAttributesW(self.src, 0x2)      # hidden
        with self.other_drive():
            engine.safe_move(self.src, self.dst)
        self.assertFalse(os.path.exists(self.src))
        self.assertTrue(ctypes.WinDLL("kernel32").GetFileAttributesW(self.dst) & 0x2)
        self.assertEqual(winfile.named_streams(self.dst), [(":Zone.Identifier:$DATA", 26)])

    def test_nobody_can_change_a_stream_while_it_moves(self):
        tried = []
        real = winfile.copy_file

        def copy_then_write(s, t):
            try:
                open(self.src + ":Zone.Identifier", "r+b").close()
                tried.append("allowed")
            except OSError:
                tried.append("blocked")
            real(s, t)
        with self.other_drive(), mock.patch.object(winfile, "copy_file", copy_then_write):
            engine.safe_move(self.src, self.dst)
        self.assertEqual(tried, ["blocked"])

    def test_an_original_that_changed_is_kept_with_its_copy(self):
        real = winfile.Handle.identity
        calls = []

        def identity(handle):
            got = list(real(handle))
            calls.append(1)
            if len(calls) > 1:
                got[3] += 5_000_000_000                                  # written since it was copied
            return tuple(got)
        with self.other_drive(), mock.patch.object(winfile.Handle, "identity", identity), \
                self.assertRaises(engine.SourceNotRemoved) as cm:
            engine.safe_move(self.src, self.dst)
        self.assertFalse(cm.exception.identical)
        self.assertTrue(os.path.exists(self.src) and os.path.exists(self.dst))


if __name__ == "__main__":
    unittest.main()

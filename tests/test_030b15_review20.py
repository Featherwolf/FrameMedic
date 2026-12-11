"""0.3.0-beta.15, eighteenth review round (blockers are only what this beta introduced or made worse).

While smartctl can't run (not found, or a .cmd/.bat this beta no longer accepts), a failure SMART found at its
last check stays failing (Windows' view can't reassess it) and says to choose smartctl.exe; it clears once SMART
reads the disk again. The merged Windows/SMART detail is fixed text plus SMART's, so it saves wherever beta.14's
reading saved."""
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine, smart  # noqa: E402

WIN_S1_HEALTHY = [{"disk": "Disk 1", "model": "M", "serial": "S1", "status": "healthy", "detail": "no problems reported",
                   "source": "Windows"}]


class TestSmartFailureKeptWhileSmartCantRun(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE drive_health(at REAL, disk TEXT, model TEXT, serial TEXT, status TEXT, detail TEXT)")
        self.t = 1_000_000.0
        self.check("C:\\smartctl.exe", sc=[{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "failing",
                                            "detail": "500 reallocated sectors", "source": "smartctl", "size": 1000}])

    def check(self, smartctl, sc=None):
        self.t += 10
        with mock.patch.object(smart, "_windows_disks", return_value=list(WIN_S1_HEALTHY)), \
                mock.patch.object(smart, "_smartctl_disks", return_value=sc), \
                mock.patch.object(smart, "now", return_value=self.t):
            return smart.check_and_record(self.con, smartctl)

    def saved(self):
        return [(r["serial"], r["status"]) for r in smart.latest(self.con)]

    def test_kept_until_smart_reads_the_disk_again(self):
        self.assertEqual(self.saved(), [("S1", "failing")])
        for _ in range(2):                                              # smartctl refused or gone: kept, twice
            disks, saved = self.check("")
            self.assertTrue(saved)
            self.assertEqual(self.saved(), [("S1", "failing")])
            self.assertIn("choose smartctl.exe", disks[0]["detail"])
            self.assertEqual(disks[0]["detail"].count("SMART reported"), 1)
        ctx = mock.Mock(cfg={"smart": {"enabled": True, "pause_replacements_if_failing": True}}, fresh_disks=disks)
        self.assertTrue(engine._failing_drive(self.con, ctx))
        self.check("C:\\smartctl.exe", sc=[{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "healthy",
                                            "detail": "no problems reported", "source": "smartctl"}])
        self.assertEqual(self.saved(), [("S1", "healthy")])

    def test_a_windows_found_failure_isnt_kept_this_way(self):
        self.check("", sc=None)                                         # (replaces the saved SMART failure first)
        self.con.execute("DELETE FROM drive_health")
        self.t += 5
        with mock.patch.object(smart, "now", return_value=self.t):
            smart.record(self.con, [{"disk": "Disk 1", "model": "M", "serial": "S1", "status": "failing",
                                     "detail": "Windows reports the disk as unhealthy", "source": "Windows"}])
        self.check("")
        self.assertEqual(self.saved(), [("S1", "healthy")])            # as beta.14: Windows itself reassessed it


class TestMergedDetailSaves(unittest.TestCase):
    def test_windows_text_never_stops_the_save(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE drive_health(at REAL, disk TEXT, model TEXT, serial TEXT, status TEXT, detail TEXT)")
        with mock.patch.object(smart, "_windows_disks", return_value=[{"disk": "Disk 0", "model": "M", "serial": "S0", "status": "failing",
                                                                       "detail": "\ud800 uncorrected read errors", "source": "Windows"}]), \
                mock.patch.object(smart, "_smartctl_disks", return_value=[
                    {"disk": "/dev/sda", "model": "M", "serial": "S0", "status": "healthy", "detail": "no problems reported", "source": "smartctl"},
                    {"disk": "/dev/sdb", "model": "M", "serial": "S1", "status": "failing", "detail": "SMART FAILED", "source": "smartctl"}]):
            disks, saved = smart.check_and_record(con, "C:\\smartctl.exe")
        self.assertTrue(saved)
        self.assertEqual(sorted((r["serial"], r["status"]) for r in smart.latest(con)), [("S0", "failing"), ("S1", "failing")])


if __name__ == "__main__":
    unittest.main()

"""0.3.0-beta.15, eighteenth review round (blockers are only what this beta introduced or made worse).

A failure SMART found at its last check stays failing until SMART reads that disk again (smartctl not found, a
.cmd/.bat this beta no longer accepts, or a smartctl that can't read the disk this time): Windows' view can't
reassess it. Nothing read saves nothing, as in beta.14. The merged Windows/SMART detail is fixed text plus SMART's, so it saves wherever beta.14's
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

    def check(self, smartctl, sc=None, win=None):
        self.t += 10
        with mock.patch.object(smart, "_windows_disks", return_value=list(WIN_S1_HEALTHY if win is None else win)), \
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
            self.assertIn("smartctl.exe is chosen", disks[0]["detail"])
            self.assertEqual(disks[0]["detail"].count("SMART reported"), 1)
        ctx = mock.Mock(cfg={"smart": {"enabled": True, "pause_replacements_if_failing": True}}, fresh_disks=disks)
        self.assertTrue(engine._failing_drive(self.con, ctx))
        self.check("C:\\smartctl.exe", sc=[{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "healthy",
                                            "detail": "no problems reported", "source": "smartctl"}])
        self.assertEqual(self.saved(), [("S1", "healthy")])

    def test_kept_when_the_smartctl_found_cant_read_the_disk(self):
        """A refused .cmd/.bat falls back to an auto-found smartctl.exe that may not read the disk (no
        administrator rights): only a reading from SMART clears what SMART found."""
        disks, _ = self.check("C:\\Program Files\\smartmontools\\bin\\smartctl.exe", sc=None)
        self.assertEqual(self.saved(), [("S1", "failing")])
        self.assertIn("administrator", disks[0]["detail"])
        self.check("C:\\Program Files\\smartmontools\\bin\\smartctl.exe",
                   sc=[{"disk": "/dev/sdb", "model": "N", "serial": "S9", "status": "healthy", "detail": "fine",
                        "source": "smartctl"}])                         # SMART read a different disk
        self.assertIn(("S1", "failing"), self.saved())
        other_disk_only = [{"disk": "/dev/sdb", "model": "N", "serial": "S9", "status": "healthy", "detail": "fine",
                            "source": "smartctl"}]
        self.check("C:\\Program Files\\smartmontools\\bin\\smartctl.exe", sc=other_disk_only, win=[])
        unseen = [r["detail"] for r in smart.latest(self.con) if r["serial"] == "S1"][0]
        self.assertTrue(unseen.startswith("This disk wasn't found in this check. SMART reported"))
        self.check("C:\\Program Files\\smartmontools\\bin\\smartctl.exe", sc=other_disk_only, win=[])
        again = [r["detail"] for r in smart.latest(self.con) if r["serial"] == "S1"][0]
        self.assertEqual(again.count("wasn't found"), 1)
        self.assertEqual(again.count("SMART reported"), 1)
        self.assertIn("Settings > App > Tools", again)

    def test_kept_when_windows_says_failing_then_healthy(self):
        self.check("")
        self.t += 10
        with mock.patch.object(smart, "_windows_disks", return_value=[{**WIN_S1_HEALTHY[0], "status": "failing", "detail": "Unhealthy"}]), \
                mock.patch.object(smart, "_smartctl_disks", return_value=None), mock.patch.object(smart, "now", return_value=self.t):
            smart.check_and_record(self.con, "")
        self.assertEqual(self.saved(), [("S1", "failing")])
        self.check("")                                                  # Windows healthy again: still SMART's finding
        self.assertEqual(self.saved(), [("S1", "failing")])
        detail = smart.latest(self.con)[0]["detail"]
        self.assertEqual(detail.count("SMART reported"), 1)
        self.assertNotIn("Windows also", detail)

    def test_a_garbled_windows_counter_never_stops_the_kept_row_saving(self):
        self.t += 10
        with mock.patch.object(smart, "_windows_disks", return_value=[{**WIN_S1_HEALTHY[0], "power_on_hours": "1000", "size": "abc"}]), \
                mock.patch.object(smart, "_smartctl_disks", return_value=None), mock.patch.object(smart, "now", return_value=self.t):
            self.assertTrue(smart.check_and_record(self.con, "")[1])
        self.assertEqual(self.saved(), [("S1", "failing")])

    def test_nothing_read_saves_nothing(self):
        self.t += 10
        with mock.patch.object(smart, "_windows_disks", return_value=[]), \
                mock.patch.object(smart, "_smartctl_disks", return_value=None), \
                mock.patch.object(smart, "now", return_value=self.t):
            self.assertEqual(smart.check_and_record(self.con, "")[0], [])
        self.assertEqual(self.saved(), [("S1", "failing")])            # the last saved check stays, as in beta.14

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

"""0.3.0-beta.15, eighteenth review round: drive failures.

A failure SMART found at its last check stays failing until SMART reads that disk again (smartctl not found, a
.cmd/.bat this beta no longer accepts, or a smartctl that can't read the disk this time): Windows' view can't
reassess it. Nothing read saves nothing. Odd text from Windows never stops the readings being saved."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakepc import PC, Disk, DriveCase  # noqa: E402


class TestSmartFailureKeptWhileSmartCantRun(DriveCase):
    def setUp(self):
        super().setUp()
        self.d = Disk(1, "ZX10001A")
        self.d.raw[5] = 500
        self.pc = PC(self.d)
        self.check(admin=True)
        self.d.raw[5] = 0                                              # (which nobody can know until SMART reads it)

    def saved_rows(self):
        return [(r["serial"], r["status"]) for r in self.rows()]

    def test_kept_until_smart_reads_the_disk_again(self):
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])
        for _ in range(2):                                              # smartctl refused or gone: kept, twice
            fresh = self.check(smartctl="")
            self.assertTrue(self.saved)
            self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])
            self.assertEqual(fresh[0]["detail"].count("500 reallocated"), 1)
            self.assertEqual(fresh[0]["detail"].count("(read "), 1)
        self.assertTrue(self.paused(fresh))
        self.check(admin=True)
        self.assertEqual(self.saved_rows(), [("ZX10001A", "healthy")])

    def test_kept_when_the_smartctl_found_cant_read_the_disk(self):
        """A refused .cmd/.bat falls back to an auto-found smartctl.exe that may not read the disk (no
        administrator rights): only a reading from SMART clears what SMART found."""
        self.check()
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])
        self.pc.disks.append(Disk(2, "ZX10009Z"))
        self.d.answer = "timeout"
        self.check(admin=True)                                          # SMART read a different disk
        self.assertIn(("ZX10001A", "failing"), self.saved_rows())
        self.pc.disks.remove(self.d)
        for _ in range(2):
            self.check(admin=True)
            self.assertIn(("ZX10001A", "failing"), self.saved_rows())
            gone = self.row(self.d)
            self.assertEqual(gone["detail"].count("not connected"), 1)
            self.assertEqual(gone["detail"].count("500 reallocated"), 1)

    def test_kept_when_windows_says_failing_then_healthy(self):
        self.check()
        self.d.health = 2
        self.check()
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])
        self.assertIn("unhealthy", self.row(self.d)["detail"])
        self.d.health = 0
        self.check()                                                    # Windows healthy again: still SMART's finding
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])
        self.assertNotIn("Windows reports", self.row(self.d)["detail"])

    def test_a_garbled_windows_counter_never_stops_the_kept_row_saving(self):
        self.d.counters = {"hours": "1000", "temp": [], "errors": {}, "wear": "abc"}
        self.d.size = "abc"
        self.check(admin=True, smartctl="")
        self.assertTrue(self.saved)
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])

    def test_nothing_read_saves_nothing(self):
        at = self.rows()[0]["at"]
        self.pc.powershell, self.pc.lists = "empty", "fails"
        self.assertEqual(self.check(), [])
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])  # the last saved check stays
        self.assertEqual(self.rows()[0]["at"], at)

    def test_a_windows_found_failure_isnt_kept_this_way(self):
        self.con.execute("DELETE FROM drive_health")
        self.d.health = 2
        self.check()
        self.assertEqual(self.saved_rows(), [("ZX10001A", "failing")])
        self.d.health = 0
        self.check()
        self.assertEqual(self.saved_rows(), [("ZX10001A", "healthy")])  # Windows itself reassessed it


class TestOddTextSaves(DriveCase):
    def test_windows_text_never_stops_the_save(self):
        """Half a character (a lone surrogate) can't be written as UTF-8."""
        for kw in ({"model": "Odd \ud800 drive"}, {"serial": "ZX1\ud80001A"}, {"letters": "\ud800"},
                   {"dock": ("S\ud800", "\udfff" * 16)}):
            d, other = Disk(0, "ZX10001A", health=2), Disk(1, "ZX10002B", passed=False)
            wwid = d.wwid
            d.__dict__.update(kw)
            d.wwid = wwid
            self.pc = PC(d, other)
            self.con.execute("DELETE FROM drive_health")
            for admin in (True, False):
                self.check(admin=admin)
                self.assertTrue(self.saved, kw)
                self.assertEqual([r["status"] for r in self.rows()], ["failing", "failing"], kw)


if __name__ == "__main__":
    unittest.main()

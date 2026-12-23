"""0.3.0-beta.15, seventeenth review round: drive failures.

PowerShell from Windows' own folder, a hardware error Windows reports counts as failing (and malformed status text
never stops the check), Windows reporting a disk failing is kept when smartctl also reads it, and readings that
couldn't be saved still reach this run's pause for failing drives. (0.4.2 rewrote the drive check: test_042_drives.py
has the rest.)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakepc import PC, Disk, DriveCase  # noqa: E402

from framemedic import drives  # noqa: E402


class TestDriveFailures(DriveCase):
    def test_powershell_comes_from_windows_own_folder(self):
        self.pc = PC(Disk(1, "ZX10001A"))
        self.check()
        exe = self.pc.asked[0][0]
        self.assertTrue(os.path.isabs(exe))
        self.assertTrue(exe.lower().endswith("powershell.exe") or os.name != "nt")

    def test_a_hardware_error_counts_and_malformed_status_never_stops_the_check(self):
        d = Disk(1, "ZX10001A", ops=[2, 5])
        self.pc = PC(d, Disk(2, "ZX10002B"))
        self.check()
        self.assertEqual([r["status"] for r in self.rows()], ["failing", "healthy"])
        for odd in ({"odd": 1}, None, 5, [2, 5], "x", True):
            r = drives.judge_windows({"id": "2", "serial": "ZX10002B", "health": 0, "ops": odd})
            self.assertEqual((r["findings"], "health" in r["checked"], "hardware" in r["checked"]), ({}, True, False), odd)

    def test_windows_failing_is_kept_when_smartctl_reads_the_disk_too(self):
        for reallocated in (0, 8):                              # (SMART: fine, a warning)
            d = Disk(1, "ZX10001A", health=2)
            d.raw[5] = reallocated
            self.pc = PC(d)
            self.con.execute("DELETE FROM drive_health")
            self.check(admin=True)
            self.assertEqual([r["status"] for r in self.rows()], ["failing"])

    def test_readings_that_couldnt_be_saved_still_reach_the_brake(self):
        self.pc = PC(Disk(0, "ZX10001A", health=2))
        self.con.execute("CREATE TRIGGER no BEFORE INSERT ON drive_health BEGIN SELECT RAISE(ABORT, 'full'); END")
        self.con.commit()
        fresh = self.check()
        self.assertFalse(self.saved)
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.paused(fresh))
        self.con.execute("DROP TRIGGER no")
        self.con.commit()
        self.check()
        self.assertTrue(self.saved)
        self.assertEqual([r["status"] for r in self.rows()], ["failing"])
        self.assertTrue(self.paused())


if __name__ == "__main__":
    unittest.main()

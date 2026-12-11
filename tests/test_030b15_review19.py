"""0.3.0-beta.15, seventeenth review round (blockers are only what this beta introduced or made worse).

Drive health is 0.3.0-beta.14's code again, with only additions that can add a failure and never clear one:
PowerShell from Windows' own folder, a hardware error Windows reports counts as failing (and malformed status
text never stops the check), Windows reporting a disk failing is kept when smartctl also reads it, and readings
that couldn't be saved still reach this run's pause for failing drives."""
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine, smart  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def drive_table():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE drive_health(at REAL, disk TEXT, model TEXT, serial TEXT, status TEXT, detail TEXT)")
    return con


class TestBeta14DriveCheck(unittest.TestCase):
    def test_only_failure_adding_changes_from_beta14(self):
        """Every line beta.15 adds to beta.14's drive check is one of the additions named above."""
        old = subprocess.run(["git", "show", "v0.3.0-beta.14:src/framemedic/smart.py"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8")
        if old.returncode != 0:
            self.skipTest("no beta.14 tag here")
        old_lines = set(old.stdout.splitlines())
        new = open(os.path.join(ROOT, "src", "framemedic", "smart.py"), encoding="utf-8").read().splitlines()
        removed = [ln for ln in old.stdout.splitlines() if ln.strip() and ln not in set(new)]
        self.assertEqual(sorted(removed), sorted([
            "from .proc import run_tool",
            '    rc, out, err, to = run_tool(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],',
            '            out.append({**hit, "disk": w["disk"]})',
            'Each disk ends up as: healthy | warning | failing | unknown, with a short human detail line."""']))
        self.assertTrue(all(ln in old_lines or ln.strip() == "" or ln.startswith((" ", "#", "import re", "from .proc",
                                                                                   "def check_and_record", "This is",
                                                                                   "PowerShell is", "and when Windows",
                                                                                   "when Windows", "(not found",
                                                                                   "_KEPT = ", "def _keep_smart_failures",
                                                                                   "Each disk"))
                            for ln in new))

    def test_powershell_comes_from_windows_own_folder(self):
        with mock.patch.object(smart, "run_tool", return_value=(0, "[]", "", False)) as rt:
            smart._ps_json("Get-PhysicalDisk")
        self.assertTrue(os.path.isabs(rt.call_args[0][0][0]))
        self.assertTrue(rt.call_args[0][0][0].lower().endswith("powershell.exe") or os.name != "nt")

    def test_a_hardware_error_counts_and_malformed_status_never_stops_the_check(self):
        disks = [{"DeviceId": 1, "SerialNumber": "S1", "HealthStatus": "Healthy", "OperationalStatus": ["OK", "Predictive Failure"]},
                 {"DeviceId": 2, "SerialNumber": "S2", "HealthStatus": "Healthy", "OperationalStatus": {"odd": 1}}]
        with mock.patch.object(smart, "_ps_json", side_effect=[disks, []]):
            self.assertEqual([d["status"] for d in smart._windows_disks()], ["failing", "healthy"])

    def test_windows_failing_is_kept_when_smartctl_reads_the_disk_too(self):
        for sc_status in ("healthy", "warning"):
            with mock.patch.object(smart, "_windows_disks", return_value=[{"disk": "Disk 1", "serial": "S1", "status": "failing", "detail": "Unhealthy"}]), \
                    mock.patch.object(smart, "_smartctl_disks", return_value=[{"disk": "/dev/sda", "serial": "S1", "status": sc_status, "detail": "fine"}]):
                self.assertEqual([d["status"] for d in smart.scan("C:\\smartctl.exe")], ["failing"])

    def test_readings_that_couldnt_be_saved_still_reach_the_brake(self):
        fresh = [{"disk": "Disk 0", "model": "M", "serial": "S1", "status": "failing", "detail": "x", "source": "Windows"}]
        con = drive_table()
        with mock.patch.object(smart, "scan", return_value=fresh), \
                mock.patch.object(smart, "record", side_effect=sqlite3.OperationalError("disk I/O error")):
            disks, saved = smart.check_and_record(con, "")
        self.assertFalse(saved)
        ctx = mock.Mock(cfg={"smart": {"enabled": True, "pause_replacements_if_failing": True}}, fresh_disks=disks)
        self.assertTrue(engine._failing_drive(con, ctx))
        with mock.patch.object(smart, "scan", return_value=fresh):
            self.assertEqual(smart.check_and_record(con, "")[1], True)
        self.assertEqual([r["status"] for r in smart.latest(con)], ["failing"])


if __name__ == "__main__":
    unittest.main()

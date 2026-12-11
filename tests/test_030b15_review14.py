"""0.3.0-beta.15, twelfth review round (blockers are only what this beta introduced or made worse).

One rule for keeping drive failures: a drive check that couldn't read everything never clears one (a probe
that didn't start, a device entry without a name, a counter that couldn't be read, a disk SMART couldn't read);
after a complete check a failure clears only when exactly one reading of that disk came back, with a known
result, from each kind of check that found it."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import smart  # noqa: E402

SMART_FAILURE = [{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "failing", "source": "smartctl"}]
WINDOWS_FAILURE = [{"disk": "Disk 0", "model": "M", "serial": "S1", "status": "failing", "source": "Windows"}]


def statuses(prev, new, complete):
    return sorted(d["status"] for d in smart.keep_failures(prev, new, complete))


class TestAnIncompleteCheckNeverClears(unittest.TestCase):
    def test_an_unreadable_counter_isnt_a_healthy_reading(self):
        d = smart.classify_smartctl("/dev/sda", {"smart_status": {"passed": True}, "serial_number": "S1",
                                                  "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": "unavailable"}}]}})
        self.assertEqual(d["status"], "unknown")
        self.assertTrue(d["unreadable"])
        rep = {}

        def run_tool(args, *a, **k):
            if "--scan-open" in args:
                return 0, '{"devices": [{"name": "/dev/sda"}]}', "", False
            return 0, '{"serial_number": "S1", "smart_status": {"passed": true}, "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": "unavailable"}}]}}', "", False
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            smart._smartctl_disks("C:\\smartctl.exe", rep)
        self.assertFalse(rep["complete"])

    def test_a_device_entry_without_a_name_means_the_check_didnt_finish(self):
        def run_tool(args, *a, **k):
            if "--scan-open" in args:
                return 0, '{"devices": [{"type": "sat"}, {"name": "/dev/sdb"}]}', "", False
            return 0, '{"serial_number": "S2", "smart_status": {"passed": true}}', "", False
        rep = {"complete": True}
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            smart._smartctl_disks("C:\\smartctl.exe", rep)
        self.assertFalse(rep["complete"])

    def test_a_windows_failure_isnt_cleared_when_windows_couldnt_be_read(self):
        smart_ok = [{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "source": "smartctl"}]
        self.assertEqual(statuses(WINDOWS_FAILURE, smart_ok, complete=False), ["failing", "healthy"])
        self.assertEqual(statuses(WINDOWS_FAILURE, smart_ok, complete=True), ["failing", "healthy"])   # not Windows


class TestAfterACompleteCheck(unittest.TestCase):
    def test_two_readings_with_one_serial_dont_clear_a_failure(self):
        two = [{"disk": "/dev/sdb", "serial": "S1", "status": "healthy", "source": "smartctl"},
               {"disk": "/dev/sdc", "serial": "S1", "status": "healthy", "source": "smartctl"}]
        self.assertIn("failing", statuses(SMART_FAILURE, two, complete=True))

    def test_one_reading_from_the_check_that_found_it_clears_it(self):
        one = [{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "source": "smartctl"}]
        self.assertEqual(statuses(SMART_FAILURE, one, complete=True), ["healthy"])
        merged = [{"disk": "Disk 0", "serial": "S1", "status": "healthy", "source": "Windows+smartctl"}]
        self.assertEqual(statuses(WINDOWS_FAILURE, merged, complete=True), ["healthy"])

    def test_a_merged_reading_records_both_checks(self):
        with mock.patch.object(smart, "_windows_disks", return_value=[{"disk": "Disk 0", "serial": "S1", "status": "healthy"}]), \
                mock.patch.object(smart, "_smartctl_disks", return_value=[{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "source": "smartctl"}]):
            got = smart.scan("C:\\smartctl.exe", {})
        self.assertEqual(got[0]["source"], "Windows+smartctl")


if __name__ == "__main__":
    unittest.main()

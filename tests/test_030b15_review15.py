"""0.3.0-beta.15, thirteenth review round (blockers are only what this beta introduced or made worse).

Drive readings are as strict as beta.14 was: a health section that's present but not the right shape, an NVMe
warning that isn't a number, or an unreadable entry in Windows' disk list means that disk wasn't checked; every
SMART reading counts when looking for two disks with one serial (unknown ones too); and a merged reading keeps
each check's own verdict, so a Windows failure clears only on a known Windows verdict."""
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


def kept(prev, windows, smartctl):
    """Run a scan with the given readings and return the statuses after keep_failures."""
    with mock.patch.object(smart, "_windows_disks", return_value=windows), \
            mock.patch.object(smart, "_smartctl_disks", return_value=smartctl):
        rep = {}
        new = smart.scan("C:\\smartctl.exe", rep)
    return sorted(d["status"] for d in smart.keep_failures(prev, new, rep.get("complete", True)))


class TestStrictReadings(unittest.TestCase):
    def test_malformed_health_sections_are_unknown(self):
        for j in ({"ata_smart_attributes": None},
                  {"ata_smart_attributes": {"table": None}},
                  {"temperature": {"current": "unavailable"}},
                  {"smart_status": None}):
            d = smart.classify_smartctl("/dev/sda", {"smart_status": {"passed": True}, "serial_number": "S1", **j})
            self.assertEqual(d["status"], "unknown", j)

    def test_an_nvme_warning_that_isnt_a_number_is_failing(self):
        d = smart.classify_smartctl("/dev/nvme0", {"smart_status": {"passed": True}, "serial_number": "S1",
                                                   "nvme_smart_health_information_log": {"critical_warning": "unavailable"}})
        self.assertEqual(d["status"], "failing")

    def test_a_well_formed_report_is_still_healthy(self):
        d = smart.classify_smartctl("/dev/sda", {"smart_status": {"passed": True}, "serial_number": "S1",
                                                  "temperature": {"current": 35},
                                                  "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 0}}]}})
        self.assertEqual(d["status"], "healthy")

    def test_an_unreadable_windows_entry_means_the_check_didnt_finish(self):
        rep = {"complete": True}
        rows = [5, {"DeviceId": "1", "SerialNumber": "S2", "HealthStatus": "Healthy", "OperationalStatus": "OK"}]
        with mock.patch.object(smart, "_ps_json", side_effect=[rows, []]):
            got = smart._windows_disks(rep)
        self.assertEqual([w["status"] for w in got], ["healthy"])         # the readable disk is kept
        self.assertFalse(rep["complete"])


class TestEachCheckKeepsItsVerdict(unittest.TestCase):
    def test_a_windows_failure_needs_a_known_windows_verdict(self):
        self.assertIn("failing", kept(WINDOWS_FAILURE, [{"disk": "Disk 0", "serial": "S1", "status": "unknown"}],
                                      [{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "source": "smartctl"}]))
        self.assertEqual(kept(WINDOWS_FAILURE, [{"disk": "Disk 0", "serial": "S1", "status": "healthy"}],
                              [{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "source": "smartctl"}]), ["healthy"])

    def test_an_unknown_reading_still_counts_as_a_second_disk_with_that_serial(self):
        self.assertIn("failing", kept(SMART_FAILURE, [],
                                      [{"disk": "/dev/sda", "serial": "S1", "status": "unknown", "source": "smartctl"},
                                       {"disk": "/dev/sdb", "serial": "S1", "status": "healthy", "source": "smartctl"}]))


if __name__ == "__main__":
    unittest.main()

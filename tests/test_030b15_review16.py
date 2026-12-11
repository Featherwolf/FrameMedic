"""0.3.0-beta.15, fourteenth review round (blockers are only what this beta introduced or made worse).

Drive readings are never weaker than 0.3.0-beta.14's: that version's reading of the same report is worked out
alongside, a failure either one finds counts, and anything beta.14 couldn't read (it stopped the whole check, so
nothing earlier was cleared) makes the disk "unknown" and the check unfinished, so every earlier failure is kept."""
import json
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


def smartctl_read(reports):
    def run_tool(args, *a, **k):
        if "--scan-open" in args:
            return 0, json.dumps({"devices": [{"name": n} for n in reports]}), "", False
        return 0, json.dumps(reports[args[-1]]), "", False
    rep = {"complete": True}
    with mock.patch.object(smart, "run_tool", side_effect=run_tool):
        got = smart._smartctl_disks("C:\\smartctl.exe", rep) or []
    return got, rep["complete"]


def windows_read(rows, counters=()):
    rep = {"complete": True}
    with mock.patch.object(smart, "_ps_json", side_effect=[rows, list(counters)]):
        got = smart._windows_disks(rep)
    return got, rep["complete"]


def kept(prev, got, complete):
    return sorted(d["status"] for d in smart.keep_failures(prev, got, complete))


class TestNeverWeakerThanBeta14(unittest.TestCase):
    def test_a_null_endurance_counter_keeps_an_earlier_failure(self):
        for verdict in ({"smart_status": {"passed": True}}, {}):
            got, complete = smartctl_read({"/dev/sda": {"serial_number": "S1", **verdict,
                                                        "nvme_smart_health_information_log": {"critical_warning": 0, "percentage_used": None}}})
            self.assertFalse(complete)
            self.assertIn("failing", kept(SMART_FAILURE, got, complete))

    def test_a_counter_with_a_whole_number_float_id_is_still_found(self):
        got, _ = smartctl_read({"/dev/sda": {"serial_number": "S1", "smart_status": {"passed": True},
                                             "ata_smart_attributes": {"table": [{"id": 5.0, "raw": {"value": 150}}]}}})
        self.assertEqual([d["status"] for d in got], ["failing"])          # a first-time failure reaches the brake

    def test_a_serial_that_isnt_text_keeps_an_earlier_failure(self):
        got, complete = smartctl_read({"/dev/sda": {"serial_number": 1234, "smart_status": {"passed": True}}})
        self.assertFalse(complete)
        self.assertIn("failing", kept(SMART_FAILURE, got, complete))
        got, complete = windows_read([{"DeviceId": "0", "SerialNumber": 1234, "HealthStatus": "Unknown"},
                                      {"DeviceId": "1", "SerialNumber": "S2", "HealthStatus": "Healthy"}])
        self.assertFalse(complete)
        self.assertIn("failing", kept(WINDOWS_FAILURE, got, complete))
        self.assertIn("healthy", [d["status"] for d in got])                 # the other disk's reading is kept

    def test_well_formed_readings_still_clear_a_failure(self):
        got, complete = smartctl_read({"/dev/sda": {"serial_number": "S1", "model_name": "M", "smart_status": {"passed": True},
                                                    "temperature": {"current": 35}, "power_on_time": {"hours": 100},
                                                    "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 0}}]}}})
        self.assertTrue(complete)
        self.assertEqual(kept(SMART_FAILURE, got, complete), ["healthy"])
        got, complete = windows_read([{"DeviceId": "0", "SerialNumber": "S1", "HealthStatus": "Healthy", "FriendlyName": "M"}],
                                     [{"DeviceId": "0", "Temperature": 30}])
        self.assertTrue(complete)
        self.assertEqual(kept(WINDOWS_FAILURE, got, complete), ["healthy"])


if __name__ == "__main__":
    unittest.main()

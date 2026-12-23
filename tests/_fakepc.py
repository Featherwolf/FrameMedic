"""A made-up PC for the drive health tests: its disks, and what PowerShell and smartctl would answer about them.

Nothing here runs a program or reads a real disk. The answers have the shape smartctl 7.5 (--json) and Windows'
Storage module give; every model, serial and id is invented."""
import json
import os
import sys
import tempfile
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine, proc, smart, store  # noqa: E402

SMARTCTL = "C:\\Tools\\smartctl.exe"
DAY = 86400.0
TB = 10 ** 12
NAMES = {5: "Reallocated_Sector_Ct", 184: "End-to-End_Error", 187: "Reported_Uncorrect",
         197: "Current_Pending_Sector", 198: "Offline_Uncorrectable", 199: "UDMA_CRC_Error_Count"}
HEALTH = {0: "Healthy", 1: "Warning", 2: "Unhealthy", 5: "Unknown"}
OPS = {0: "Unknown", 2: "OK", 5: "Predictive Failure", 7: "Non-Recoverable Error", 13: "Lost Communication",
       53252: "Failed Media", 53269: "Removing From Pool", 53272: "Device Hardware Error"}


def test_entry(kind=2, result=0, hours=1000):
    """One line of a hard disk's self-test log (kind 1 short, 2 extended; result 0 passed, 7 read failure, 15
    still running)."""
    status = {"value": result << 4, "string": "x"}
    if result not in (1, 2, 3):
        status["passed"] = result in (0, 15)
    return {"type": {"value": kind, "string": "x"}, "status": status, "lifetime_hours": hours}


test_entry.__test__ = False


class Disk:
    """kind: hdd, ssd (both SATA) or nvme. dock: the serial and id Windows shows instead of the disk's own."""

    def __init__(self, number, serial, kind="hdd", size=16 * TB, model=None, **more):
        self.number, self.serial, self.kind, self.size = number, serial, kind, size
        self.model = model or {"hdd": "Example HD16", "ssd": "Example SSD1", "nvme": "Example NV1"}[kind]
        self.wwid = f"{zlib.crc32(serial.encode()):08x}"          # (the end of its own id)
        self.health, self.ops, self.bus = 0, [2], {"hdd": 11, "ssd": 11, "nvme": 17}[kind]
        self.dock = None                                          # (serial, UniqueId) an enclosure shows
        self.passed, self.substitute, self.checksum = True, False, None
        self.raw = {} if kind == "nvme" else {5: 0, 184: 0, 187: 0, 197: 0, 198: 0, 199: 0}
        self.names, self.strings, self.extra_attrs = {}, {}, []
        self.hours, self.temp, self.tests = 20000, 30, []
        self.critical = self.media = 0
        self.used, self.limit = 5, None
        self.counters = {}                                        # Windows' own (administrator only)
        self.letters = []
        self.answer = "ok"                                        # or denied, timeout, garbage, unsupported, wont start
        self.limited = False                                      # smartctl reads part of it without rights
        self.path = None                                          # smartctl's name for it, when not /dev/sdX
        self.windows = True                                       # Windows lists it (2: twice)
        self.patch = None                                         # last word on smartctl's answer: patch(j)
        self.__dict__.update(more)

    @property
    def name(self):
        return self.path or "/dev/sd" + chr(97 + self.number)

    @property
    def own_id(self):
        return ("0025381" if self.kind == "nvme" else "5000abc1") + self.wwid + ("0" if self.kind == "nvme" else "")

    def windows_view(self):
        serial, uid = self.dock or (
            ("_".join(self.own_id.upper()[i:i + 4] for i in range(0, 16, 4)) + ".", "eui." + self.own_id.upper())
            if self.kind == "nvme" else (self.serial, self.own_id.upper()))
        return {"id": str(self.number), "model": self.model, "serial": serial, "uid": uid, "health": self.health,
                "ops": ",".join(str(o) for o in self.ops), "bus": self.bus,
                "media": {"hdd": 3, "ssd": 4, "nvme": 4}[self.kind], "size": self.size}

    def smartctl_view(self):
        j = {"json_format_version": [1, 0],
             "smartctl": {"version": [7, 5], "exit_status": 0, "messages": [], "output": ["smartctl 7.5"]},
             "device": {"name": self.name, "type": "nvme" if self.kind == "nvme" else "sat",
                        "protocol": "NVMe" if self.kind == "nvme" else "ATA"},
             "model_name": self.model + "-FULL", "serial_number": self.serial, "user_capacity": {"bytes": self.size},
             "temperature": {"current": self.temp}, "power_on_time": {"hours": self.hours}}
        if self.limit:
            j["temperature"]["op_limit_max"] = self.limit
        if self.answer == "unsupported":
            return {k: j[k] for k in ("json_format_version", "smartctl", "device")}
        if self.passed is not None:
            j["smart_status"] = {"passed": self.passed}
        if self.substitute:
            j["smartctl"]["messages"].append({"string": "Warning: This result is based on an Attribute check.",
                                              "severity": "warning"})
        if self.checksum:                                         # (a log of several sectors ends in "(1/19)")
            what, _, part = self.checksum.partition(" (")
            j["smartctl"]["output"].append(f"Warning! SMART {what} Structure{' (' + part if part else ''} error: "
                                           "invalid SMART checksum.")
        if self.kind == "nvme":
            j["smart_status"] = {"passed": not self.critical, "nvme": {"value": self.critical}}
            j["nvme_namespaces"] = [{"id": 1, "eui64": {"oui": int(self.own_id[:6], 16),
                                                        "ext_id": int(self.own_id[6:], 16)}}]
            j["nvme_smart_health_information_log"] = {
                "critical_warning": self.critical, "temperature": self.temp, "available_spare": 100,
                "available_spare_threshold": 5, "percentage_used": self.used, "power_on_hours": self.hours,
                "media_errors": self.media}
            j["nvme_self_test_log"] = {"current_self_test_operation": {"value": 0, "string": "none"}}
            if self.tests:
                j["nvme_self_test_log"]["table"] = self.tests
        else:
            j["rotation_rate"] = 7200 if self.kind == "hdd" else 0
            j["wwn"] = {"naa": int(self.own_id[0], 16), "oui": int(self.own_id[1:7], 16), "id": int(self.own_id[7:], 16)}
            j["ata_smart_attributes"] = {"revision": 10, "table": [
                {"id": i, "name": self.names.get(i, NAMES[i]), "value": 100, "worst": 100, "thresh": 10 if i == 5 else 0,
                 "when_failed": "", "flags": {"value": 51, "prefailure": i == 5},
                 "raw": {"value": n, "string": self.strings.get(i, str(n))}}
                for i, n in self.raw.items()] + list(self.extra_attrs)}
            j["ata_smart_self_test_log"] = {"standard": {"revision": 1, "table": self.tests, "count": len(self.tests)}
                                            if self.tests else {"revision": 1, "count": 0}}
        if self.patch:
            j = self.patch(j) or j
        return j

    def limited_view(self):
        """What smartctl reads without administrator rights from a disk on Windows' own SATA driver: Windows' word as
        the verdict and the attributes, without their limits, the disk's kind, size and id, or its self-tests."""
        j = self.smartctl_view()
        for k in ("rotation_rate", "user_capacity", "wwn", "ata_smart_self_test_log"):
            j.pop(k, None)
        for a in j["ata_smart_attributes"]["table"]:
            a.pop("thresh", None)
            a["when_failed"] = ""
        return j


class PC:
    def __init__(self, *disks):
        self.disks, self.admin = list(disks), False
        self.powershell = "ok"      # or fails, silent, garbage, timeout, empty, wont start, no letters, no counters
        self.lists = "ok"                      # smartctl's own list: or fails, wont start, empty
        self.asked, self.during = [], None     # during(cmd): called before each answer

    def run_tool(self, cmd, timeout, **kw):
        self.asked.append(cmd)
        if self.during:
            self.during(cmd)
        if (kw.get("stop") or (lambda: False))():
            raise proc.Aborted()
        if "powershell" in cmd[0].lower():
            return self._powershell(cmd[-1])
        if "--scan-open" in cmd:
            return self._list()
        return self._smartctl(cmd[-1])

    def _powershell(self, script):
        listed = [d for d in self.disks for _ in range(int(d.windows))]
        if self.powershell == "wont start":
            raise OSError(1455, "The paging file is too small")
        if self.powershell == "fails":
            return 1, "", "Get-PhysicalDisk : failed", False
        if self.powershell == "silent":
            return 0, "", "", False
        if self.powershell == "garbage":
            return 0, "{\"ok\":tru", "", False
        if self.powershell == "timeout":
            return 1, "", "", True
        if self.powershell == "empty":
            listed = []
        if "function Say" in script:                            # a line for each part, the health first
            said = [{"disks": [d.windows_view() for d in listed]}]
            if self.powershell != "no letters":
                said.append({"letters": {str(d.number): "".join(d.letters) for d in listed if d.letters}})
            late = self.admin and self.powershell == "no counters"
            if self.admin and not late:
                said += [{"counters": str(d.number), **d.counters} for d in listed if d.counters]
            return int(late), "".join(json.dumps(x) + "\r\n" for x in said), "", late
        if self.powershell == "no counters" and "StorageReliabilityCounter" in script:
            return 1, "", "", True
        if "StorageReliabilityCounter" in script:               # (0.4.1 and before: two scripts)
            return 0, json.dumps([{"DeviceId": str(d.number), "Temperature": d.counters.get("temp"),
                                   "ReadErrorsUncorrected": d.counters.get("errors"), "Wear": d.counters.get("wear"),
                                   "PowerOnHours": d.counters.get("hours")}
                                  for d in listed if self.admin and d.counters]), "", False
        old = []
        for d in listed:
            v = d.windows_view()
            old.append({"DeviceId": v["id"], "FriendlyName": v["model"], "SerialNumber": v["serial"],
                        "HealthStatus": HEALTH.get(d.health), "Size": d.size,
                        "OperationalStatus": [OPS.get(o, "Unknown") for o in d.ops] if len(d.ops) > 1
                        else OPS.get(d.ops[0], "Unknown") if d.ops else None})
        return 0, json.dumps(old), "", False

    def _list(self):
        if self.lists == "wont start":
            raise OSError(1455, "The paging file is too small")
        if self.lists == "fails":
            return 1, "", "", True
        devs = []
        for d in self.disks if self.lists != "empty" else ():
            if d.path and not self.admin:
                continue                                        # (a RAID member: only an administrator sees it)
            dev = {"name": d.name, "info_name": d.name, "type": "nvme" if d.kind == "nvme" else "sat"}
            if not self.admin and d.kind != "nvme" and not d.limited:
                dev["open_error"] = f"\\\\.\\PhysicalDrive{d.number}: Open failed, Error=5"
            devs.append(dev)
        return 0, json.dumps({"smartctl": {"exit_status": 0}, "devices": devs}), "", False

    def _smartctl(self, name):
        d = next(d for d in self.disks if d.name == name)
        if d.answer == "timeout":
            return 1, "", "", True
        if d.answer == "wont start":
            raise OSError(1455, "The paging file is too small")
        if d.answer == "garbage":
            return 0, "{\"smartctl\":", "", False
        if d.answer == "denied" or (not self.admin and d.kind != "nvme" and not d.limited):
            return 2, json.dumps({"smartctl": {"exit_status": 2, "messages": [
                {"string": f"Smartctl open device: {name} failed: Permission denied", "severity": "error"}]}}), "", False
        j = d.limited_view() if d.limited and not self.admin else d.smartctl_view()
        return j["smartctl"].get("exit_status", 0), json.dumps(j), "", False


class DriveCase(unittest.TestCase):
    """Checks on a made-up PC, a day apart, saved in a real FrameMedic database."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fm-drives-")
        self.con = store.connect(os.path.join(self.dir, "t.sqlite"))
        self.addCleanup(self.con.close)
        self.t = 1_800_000_000.0
        self.pc = PC()
        for p in (mock.patch.object(smart, "run_tool", side_effect=lambda *a, **k: self.pc.run_tool(*a, **k)),
                  mock.patch.object(smart, "now", side_effect=lambda: self.t),
                  mock.patch.object(proc, "is_admin", side_effect=lambda: self.pc.admin, create=True)):
            p.start()
            self.addCleanup(p.stop)

    def check(self, admin=False, days=1.0, smartctl=SMARTCTL, con=None, **kw):
        """One drive check, `days` after the last; what it returned. As administrator when admin."""
        self.t += days * DAY
        self.pc.admin = admin
        self.fresh, self.saved = smart.check_and_record(con or self.con, smartctl, **kw)
        return self.fresh

    def rows(self, con=None):
        return smart.latest(con or self.con)

    def row(self, disk):
        """The saved row for a made-up disk (by the serial smartctl or Windows shows)."""
        serial = disk.serial if isinstance(disk, Disk) else disk
        shown = {serial} | ({disk.windows_view()["serial"].strip()} if isinstance(disk, Disk) else set())
        found = [r for r in self.rows() if (r["serial"] or "").strip() in shown]
        self.assertEqual(len(found), 1, [(r["disk"], r["serial"], r["status"]) for r in self.rows()])
        return found[0]

    def paused(self, fresh=None):
        """Do automatic replacements pause (from what's saved, and a run's own readings when given)?"""
        ctx = mock.Mock(cfg={"smart": {"enabled": True, "pause_replacements_if_failing": True}}, fresh_disks=fresh)
        return bool(engine._failing_drive(self.con, ctx))

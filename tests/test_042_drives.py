"""0.4.2: drive health. A failure goes away only when the same source reads the same value again from the same
drive; every drive is shown once, by what it is; and what's shown says how much was really checked."""
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakepc import DAY, PC, SMARTCTL, TB, Disk, DriveCase, test_entry as entry  # noqa: E402

from framemedic import drives, engine, notify, proc, smart, store  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestNothingHidesAFailure(DriveCase):
    def test_a_check_without_rights_keeps_what_smart_found(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d, Disk(6, "ZX10002B"))
        d.raw[197] = 640
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.raw[197] = 0                              # (nobody can know: SMART isn't readable without rights)
        for _ in range(3):
            self.check()
            self.assertEqual(self.row(d)["status"], "failing")
            self.assertTrue(self.paused())
        self.assertIn("640", self.row(d)["detail"])
        self.check(admin=True)                      # read again, and it's gone
        self.assertEqual(self.row(d)["status"], "healthy")
        self.assertFalse(self.paused())

    def test_a_warning_is_kept_the_same_way(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        d.raw[5] = 8
        self.check(admin=True)
        self.check()
        self.assertEqual(self.row(d)["status"], "warning")
        self.assertIn("8 reallocated", self.row(d)["detail"])

    def test_one_disk_that_cant_be_read_costs_no_other_reading(self):
        bad, good = Disk(0, "ZX10001A", answer="denied"), Disk(1, "ZX10002B")
        good.raw[5] = 500
        for answer in ("denied", "garbage", "timeout", "unsupported"):
            bad.answer = answer
            self.pc = PC(bad, good)
            self.check(admin=True)
            self.assertEqual(self.row(good)["status"], "failing", answer)

    def test_an_odd_answer_never_ends_the_check_or_hides_the_rest(self):
        """Any one field that isn't what it should be only leaves that value unread."""
        odd = (None, "x", [], {}, [None], -1, True, float("nan"), {"value": None})
        places = {
            "ata": (("ata_smart_attributes",), ("ata_smart_attributes", "table"), ("ata_smart_self_test_log",),
                    ("ata_smart_self_test_log", "standard"), ("temperature",), ("temperature", "current"),
                    ("power_on_time",), ("power_on_time", "hours"), ("user_capacity",), ("rotation_rate",),
                    ("wwn",), ("wwn", "id"), ("serial_number",), ("model_name",), ("smartctl", "messages"),
                    ("smartctl", "output"), ("smartctl", "exit_status"), ("device",)),
            "nvme": (("nvme_self_test_log",), ("nvme_self_test_log", "table"), ("nvme_namespaces",),
                     ("temperature",), ("power_on_time",), ("user_capacity",),
                     ("nvme_smart_health_information_log", "media_errors"),
                     ("nvme_smart_health_information_log", "percentage_used"))}
        n = 0
        for kind, spots in places.items():
            for spot in spots:
                for value in odd:
                    def patch(j, spot=spot, value=value):
                        at = j
                        for k in spot[:-1]:
                            at = at[k]
                        at[spot[-1]] = value
                    d = Disk(1, "ZX10001A", kind="nvme" if kind == "nvme" else "hdd", patch=patch)
                    other = Disk(2, "ZX10002B")
                    other.raw[5] = 500
                    if kind == "nvme":
                        d.critical = 4
                    else:
                        d.passed = False
                    self.pc = PC(d, other)
                    self.con.execute("DELETE FROM drive_health")
                    self.check(admin=True)
                    self.assertTrue(self.saved, (spot, value))
                    self.assertEqual(sorted(r["status"] for r in self.rows()).count("failing"), 2, (spot, value))
                    n += 1
        self.assertGreater(n, 200)

    def test_a_null_line_in_the_self_test_log(self):
        d = Disk(1, "ZX10001A", kind="nvme", critical=4, tests=[None, {"self_test_code": None}])
        self.pc = PC(d)
        self.check()
        self.assertTrue(self.paused())

    def test_what_windows_says_clears_only_what_windows_said(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(d)
        d.raw[5] = 500
        self.check(admin=True)
        d.health, d.raw[5] = 0, 0
        self.check()                                # Windows is fine again; SMART wasn't read
        self.assertIn("500 reallocated", self.row(d)["detail"])
        self.assertNotIn("unhealthy", self.row(d)["detail"])
        self.assertTrue(self.paused())

    def test_smart_clears_only_what_smart_said(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(d)
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "failing")
        self.pc.powershell = "fails"
        d.health = 0
        self.check(admin=True)                      # SMART reads it fine, Windows couldn't be asked
        self.assertTrue(self.paused())
        self.pc.powershell = "ok"
        self.check()
        self.assertFalse(self.paused())

    def test_windows_not_answering_clears_nothing_and_loses_no_disk(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(d, Disk(1, "ZX1NV001", kind="nvme"))
        self.check()
        d.health = 0
        for how in ("fails", "silent", "garbage", "timeout", "empty"):
            self.pc.powershell = how
            self.check()
            self.assertEqual(self.row(d)["status"], "failing", how)
            self.assertNotIn("not connected", self.row(d)["disk"], how)
            self.assertEqual(len(self.rows()), 2, how)

    def test_windows_health_counts_even_when_the_rest_never_comes(self):
        """A dying disk, or several that sleep, can keep the counters an administrator's check asks for waiting until
        time runs out. What Windows had said by then still counts."""
        for smartctl, answer in (("", "ok"), (SMARTCTL, "timeout"), (SMARTCTL, "ok")):
            self.con.execute("DELETE FROM drive_health")
            d = Disk(5, "ZX10001A", answer=answer, letters=["D"], counters={"temp": 30})
            self.pc = PC(Disk(0, "ZX10009Z"), d)
            self.check(admin=True, smartctl=smartctl)
            d.health, self.pc.powershell = 2, "no counters"
            for _ in range(2):
                self.check(admin=True, smartctl=smartctl)
                self.assertTrue(self.paused(), (smartctl, answer))
                self.assertEqual(self.row(d)["state"]["letters"], ["D"])

    def test_a_program_that_cant_start_costs_only_its_own_reading(self):
        first, second, third = Disk(1, "ZX10001A"), Disk(2, "ZX10002B"), Disk(3, "ZX10003C")
        first.raw[5] = third.raw[5] = 500
        second.answer = "wont start"
        self.pc = PC(first, second, third)
        self.check(admin=True)
        self.assertEqual([self.row(d)["status"] for d in (first, second, third)], ["failing", "healthy", "failing"])
        self.con.execute("DELETE FROM drive_health")
        self.pc.powershell, second.answer = "wont start", "ok"
        self.check(admin=True)
        self.assertEqual([self.row(d)["status"] for d in (first, second, third)], ["failing", "healthy", "failing"])

    def test_a_health_windows_doesnt_know_clears_nothing(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(d)
        self.check()
        for health in (5, None, 7, "?"):
            d.health = health
            self.check()
            self.assertTrue(self.paused(), health)
        d.health = 0
        self.check()
        self.assertFalse(self.paused())

    def test_two_windows_states_at_once(self):
        d = Disk(5, "ZX10001A", health=1, ops=[53269, 5])
        self.pc = PC(d)
        self.check()
        self.assertTrue(self.paused())
        self.assertIn("Predictive Failure", self.row(d)["detail"])
        d.ops = [0]                                 # a state it doesn't know says nothing about the old one
        self.check()
        self.assertTrue(self.paused())
        d.ops, d.health = [2], 0
        self.check()
        self.assertFalse(self.paused())

    def test_smartctls_own_guess_isnt_the_drives_verdict(self):
        """In an enclosure that can't pass the drive's verdict on, smartctl works one out from the attributes."""
        d = Disk(5, "ZX10001A", passed=False)
        self.pc = PC(d)
        self.check(admin=True)
        d.passed, d.substitute = True, True
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.substitute = False
        self.check(admin=True)
        self.assertFalse(self.paused())
        d.passed, d.substitute = False, True        # but its guess that a drive fails does count
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.assertNotIn("own health check", self.row(d)["detail"])
        d.passed = True                             # and only that guess can take back
        self.check()
        self.assertTrue(self.paused())
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_a_damaged_answer_clears_nothing(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        d.raw[5] = 900
        self.check(admin=True)
        d.raw[5], d.checksum = 0, "Attribute Data"
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.checksum, d.hours = None, 0               # hours can't go back: an answer of zeros
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.hours, d.patch = 20100, lambda j: j.pop("ata_smart_attributes") and None
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.patch = None
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_a_damaged_self_test_log_clears_nothing(self):
        d = Disk(5, "ZX10001A", tests=[entry(2, 7, 19990)])
        self.pc = PC(d)
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.tests = [entry(2, 0, 19999)]
        for damaged in ("Self-Test Log", "Extended Self-test Log", "Extended Self-test Log (1/19)"):
            d.checksum = damaged
            self.check(admin=True)
            self.assertTrue(self.paused(), damaged)
        d.checksum = "Selective Self-Test Log"      # (another log: it says nothing about failed tests)
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_a_usb_enclosures_own_ok_says_nothing_about_the_drive(self):
        def bridge(j):
            for k in ("ata_smart_attributes", "ata_smart_self_test_log", "wwn", "rotation_rate", "power_on_time"):
                j.pop(k)
            j.update(device={"name": "/dev/sdf", "type": "scsi", "protocol": "SCSI"}, temperature={"current": 0},
                     smart_status={"passed": True})
        d = Disk(5, "ZX10001A", passed=False, bus=7)
        self.pc = PC(d)
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.patch = bridge                            # moved to an enclosure that answers for itself
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.con.execute("DELETE FROM drive_health")
        self.check(admin=True)
        self.assertEqual((self.row(d)["kind"], drives.smart_read(self.row(d))), ("basic", "Can't be read"))

    def test_a_sata_disk_read_in_part_without_administrator_rights(self):
        """With some SATA drivers smartctl reads a little without the rights: what it finds counts, but a verdict or
        anything it can't see then stays as it was."""
        d = Disk(5, "ZX10001A", limited=True, passed=False)
        self.pc = PC(d)
        self.check(admin=True)
        d.passed = True
        self.check()
        self.assertTrue(self.paused())
        self.check(admin=True)
        self.assertFalse(self.paused())
        full = self.t
        d.raw[197] = 500                            # (Windows says it's a hard disk)
        self.check()
        self.assertTrue(self.paused())
        d.raw[197] = 0
        self.check()
        self.assertFalse(self.paused())
        self.assertEqual(self.row(d)["state"]["smart_at"], full)      # (no full reading since)
        ssd = Disk(5, "ZX10002B", kind="ssd", limited=True, temp=58)
        ssd.raw[198] = 128                          # (the same whoever asks)
        self.pc = PC(ssd)
        for admin in (False, True, False):
            self.check(admin=admin)
            self.assertEqual(self.row(ssd)["status"], "warning", admin)
            self.assertNotIn("hot", self.row(ssd)["detail"], admin)

    def test_an_answer_that_didnt_really_read_it_makes_no_failure_milder(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        for how in ({"checksum": "Attribute Data"}, {"patch": lambda j: j["smartctl"].update(exit_status=2)}):
            for i in (5, 197):
                with self.subTest(how=how, i=i):
                    d.raw.update({5: 0, 197: 0, i: 500})
                    self.check(admin=True)
                    self.assertTrue(self.paused())
                    d.raw[i] = 8
                    d.__dict__.update(how)
                    self.check(admin=True)
                    self.assertTrue(self.paused())
                    self.assertIn("500 ", self.row(d)["detail"])
                    d.checksum = d.patch = None
                    self.check(admin=True)                         # (now it's really 8)
                    self.assertFalse(self.paused())

    def test_a_disk_windows_lost_contact_with_isnt_read(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        for bad in ((2, [2]), (0, [53272]), (2, [53272])):
            for lost in ((5, [13]), (5, [12]), (1, [13]), (0, [2, 13])):
                with self.subTest(bad=bad, lost=lost):
                    d.health, d.ops = bad
                    self.check()
                    self.assertTrue(self.paused())
                    d.health, d.ops = lost
                    self.check()
                    self.assertTrue(self.paused())
                    d.health, d.ops = 0, [2]
                    self.check()
                    self.assertFalse(self.paused())
        d.ops = [13]
        self.check()
        self.assertEqual((self.row(d)["status"], drives.summary(self.row(d))), (
            "warning", "Windows reports a warning (Lost Communication)"))

    def test_zeros_clear_nothing_however_old_the_drive_is(self):
        new = Disk(1, "ZX1NV001", kind="nvme", critical=4, hours=20)
        d = Disk(5, "ZX10001A", passed=False)
        self.pc = PC(new, d)
        self.check(admin=True)
        new.critical, new.hours = 0, 0
        d.passed, d.hours = True, None                             # (an answer without the hours it always gave)
        self.check(admin=True)
        self.assertEqual((self.row(new)["status"], self.row(d)["status"]), ("failing", "failing"))
        new.hours, d.hours = 21, 20001
        self.check(admin=True)
        self.assertFalse(self.paused())
        d.hours, d.passed = None, False                            # (one that never gives them is believed)
        self.con.execute("DELETE FROM drive_health")
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.passed = True
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_an_nvme_log_of_zeros_clears_nothing(self):
        d = Disk(1, "ZX1NV001", kind="nvme", critical=4)
        self.pc = PC(d)
        self.check()
        d.critical, d.hours, d.used = 0, 0, 0
        self.check()
        self.assertTrue(self.paused())
        d.hours = 20050
        self.check()
        self.assertFalse(self.paused())

    def test_hours_that_start_again_are_believed_once_they_move(self):
        d = Disk(5, "ZX10001A", hours=60000)
        d.raw[5] = 500
        self.pc = PC(d)
        self.check(admin=True)
        d.raw[5] = 0
        for hours, want in ((30, True), (30, True), (54, False)):         # (a new counter, not an answer of zeros)
            d.hours = hours
            self.check(admin=True)
            self.assertEqual(self.paused(), want, hours)
        d.raw[5], d.hours = 500, 4 * 10 ** 9                              # nonsense isn't remembered as the highest
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.raw[5], d.hours = 0, 80
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_a_limit_that_cant_be_read_clears_nothing(self):
        d = Disk(5, "ZX10001A")
        helium = {"id": 22, "name": "Helium_Level", "value": 20, "worst": 20, "thresh": 25, "when_failed": "now",
                  "flags": {"prefailure": True}, "raw": {"value": 20, "string": "20"}}
        d.extra_attrs = [helium]
        self.pc = PC(d)
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.assertIn("Helium_Level", self.row(d)["detail"])
        d.extra_attrs = [{k: v for k, v in helium.items() if k not in ("thresh", "when_failed")}]
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.extra_attrs = [{**helium, "value": 100, "when_failed": ""}]
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_an_answer_that_doesnt_say_what_kind_of_drive_it_is(self):
        """Many unreadable sectors are a failure on a spinning disk only, and not every answer says that it's one."""
        d = Disk(5, "ZX10001A", patch=lambda j: {k: v for k, v in j.items() if k != "rotation_rate"})
        d.raw[197] = 640
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)                                     # (Windows said it, and it's remembered)
        self.assertTrue(self.paused())
        d.windows_view = lambda: {**Disk.windows_view(d), "media": 0}
        self.check()
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.pc.powershell = "timeout"
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.raw[197] = 99
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_sectors_count_even_when_smart_gives_no_verdict(self):
        d = Disk(5, "ZX10001A", passed=None)
        d.raw[197] = 500
        self.pc = PC(d)
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "failing")

    def test_no_history_of_checks_loses_a_failure(self):
        """Many made-up histories: disks come and go and change number, answers are denied, cut off, damaged or
        made up. A failure that was really read is never lost before it's really read as gone, and nothing
        pauses that never failed."""
        for seed in range(60):
            rnd = random.Random(seed)
            disks = [Disk(i, f"ZX2{seed:03d}{i}Q", kind="nvme" if i == 0 else "hdd") for i in range(4)]
            real = {d.serial: {"smart": False, "win": False} for d in disks}   # what was last genuinely read
            self.con.execute("DELETE FROM drive_health")
            for step in range(14):
                admin = rnd.random() < 0.35
                for d in disks:
                    bad = rnd.random() < 0.15
                    if d.kind == "nvme":
                        d.critical = 4 if bad else 0
                    else:
                        d.raw[5] = 500 if bad else 0
                    d.health = 2 if rnd.random() < 0.08 else 0
                    d.hours += 24
                    d.answer = rnd.choice(["ok"] * 6 + ["denied", "timeout", "garbage", "unsupported"])
                    d.checksum = "Attribute Data" if d.kind != "nvme" and rnd.random() < 0.15 else None
                there = [d for d in disks if rnd.random() < 0.85] or disks[:1]
                for number, d in enumerate(rnd.sample(there, len(there))):
                    d.number = number
                self.pc = PC(*there)
                self.pc.powershell = rnd.choice(["ok"] * 6 + ["fails", "garbage"])
                self.pc.lists = rnd.choice(["ok"] * 8 + ["fails"])
                self.check(admin=admin)
                for d in there:
                    was = real[d.serial]
                    if self.pc.powershell == "ok":
                        was["win"] = d.health == 2
                    if self.pc.lists == "ok" and d.answer == "ok" and (admin or d.kind == "nvme"):
                        bad = bool(d.critical) if d.kind == "nvme" else d.raw[5] > 100
                        was["smart"] = bad or (was["smart"] and bool(d.checksum))
                failing = {r["serial"] for r in self.rows() if r["status"] == "failing"}
                want = {s for s, w in real.items() if w["smart"] or w["win"]}
                shown = {d.windows_view()["serial"]: d.serial for d in disks}
                self.assertEqual({shown.get(s, s) for s in failing}, want, (seed, step))


class TestTheRightDisk(DriveCase):
    def test_a_drive_both_tools_see_is_listed_once(self):
        d = Disk(9, "ZX1NV001", kind="nvme")
        self.pc = PC(Disk(0, "ZX10001A"), d)
        for admin in (False, True):
            self.check(admin=admin)
            self.assertEqual([r["disk"] for r in sorted(self.rows(), key=lambda r: r["disk"])], ["Disk 0", "Disk 9"])
        self.assertEqual(self.row(d)["serial"], "ZX1NV001")          # the drive's own serial, not Windows' id for it

    def test_a_finding_follows_its_disk_when_windows_renumbers(self):
        a, b = Disk(1, "ZX10001A"), Disk(2, "ZX10002B")
        a.raw[5] = 500
        self.pc = PC(a, b)
        self.check(admin=True)
        a.number, b.number = 2, 1
        self.check()
        self.assertEqual((self.row(a)["disk"], self.row(a)["status"]), ("Disk 2", "failing"))
        self.assertEqual((self.row(b)["disk"], self.row(b)["status"]), ("Disk 1", "healthy"))

    def test_another_disk_in_the_same_dock_clears_nothing(self):
        dock = ("DOCK0001", "5000000000000001")
        x = Disk(5, "ZX10001A", dock=dock, bus=7, passed=False)
        y = Disk(5, "ZX10002B", dock=dock, bus=7)
        self.pc = PC(x)
        self.check(admin=True)
        self.assertEqual(len(self.rows()), 1)                        # (the dock's own serial is no second disk)
        self.pc = PC(y)
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.assertEqual(self.row(y)["status"], "healthy")
        self.assertEqual(self.row(x)["status"], "failing")
        self.pc = PC(x)
        self.check()
        self.assertTrue(self.paused())

    def test_another_model_in_the_same_dock_clears_nothing(self):
        """A dock can show a disk's model but its own serial and id."""
        dock = {"dock": ("DOCK0001", "5000ABC1DEADBEEF"), "bus": 7, "size": 4 * TB}
        a = Disk(5, "ZX10001A", model="Example A4", health=2, **dock)
        b = Disk(5, "ZX10002B", model="Example B4", **dock)
        self.pc = PC(a)
        self.check()
        self.pc = PC(b)
        self.check()
        self.assertTrue(self.paused())
        self.assertEqual(sorted((r["model"], r["status"]) for r in self.rows()),
                         [("Example A4", "failing"), ("Example B4", "healthy")])
        self.pc = PC(a)
        self.check()
        self.assertEqual([(r["model"], r["kind"]) for r in self.rows()], [("Example A4", "failing")])
        a.health = 0
        self.check()
        self.assertFalse(self.paused())
        a.raw[5] = 500                                             # (what SMART found stays with its own disk, too)
        self.check(admin=True)
        self.pc = PC(b)
        self.check()
        self.assertEqual([(r["disk"], r["model"], r["status"]) for r in self.rows()], [
            ("Disk 5 (not connected)", "Example A4-FULL", "failing"), ("Disk 5", "Example B4", "healthy")])
        self.assertTrue(smart.forget(self.con, self.rows()[0]))
        for admin in (False, True, False):                         # (and the other one doesn't bring it back)
            self.check(admin=admin)
            self.assertFalse(self.paused())

    def test_two_disks_with_the_same_ids_keep_their_own_findings(self):
        dock = ("DOCK0001", "5000ABC1DEADBEEF")
        a = Disk(5, "ZX10001A", dock=dock, bus=7)
        b = Disk(6, "ZX10002B", dock=dock, bus=7)
        a.raw[5], a.raw[197] = 900, 4000
        self.pc = PC(a, b)
        for admin in (True, False, True):
            self.check(admin=admin)
            self.assertEqual((self.row(a)["status"], self.row(b)["status"]), ("failing", "healthy"), admin)
        self.pc = PC(b)                                              # the failing one drops off the bus
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.assertEqual(self.row(b)["status"], "healthy")

    def test_twin_nvme_drives_with_the_same_id(self):
        a, b = Disk(1, "ZX1NV001", kind="nvme"), Disk(2, "ZX1NV002", kind="nvme")
        b.wwid = a.wwid
        a.critical = 4
        self.pc = PC(a, b)
        self.check()
        self.assertEqual((self.row(a)["status"], self.row(b)["status"]), ("failing", "healthy"))
        self.pc = PC(b)
        self.check()
        self.assertTrue(self.paused())

    def test_drives_that_share_a_worldwide_id_are_told_apart_by_serial(self):
        """Also when one didn't say its serial: then the one Windows shows counts."""
        a, b = Disk(1, "ZX10001A"), Disk(1, "ZX10002B")
        b.wwid = a.wwid
        a.passed = False
        a.patch = lambda j: j.pop("serial_number") and None
        self.pc = PC(Disk(0, "ZX10009Z"), a)
        self.check(admin=True)
        self.check(admin=True)
        self.assertEqual(len(self.rows()), 2)
        self.pc.disks[1] = b
        self.check(admin=True)
        self.assertTrue(self.paused())
        self.assertEqual((self.row(a)["kind"], self.row(b)["status"]), ("missing", "healthy"))

    def test_a_disk_reached_by_two_paths_is_one_disk(self):
        d, again = Disk(3, "ZX10001A"), Disk(30, "ZX10001A", path="/dev/csmi0,3", windows=False)
        again.raw[5] = 500                                           # (read a moment later)
        self.pc = PC(d, again)
        self.check(admin=True)
        self.assertEqual([r["disk"] for r in self.rows()], ["Disk 3"])
        self.assertTrue(self.paused())

    def test_a_second_path_is_the_drive_with_that_serial(self):
        """... and not another one that shares its worldwide id and didn't say who it is."""
        a, b = Disk(1, "ZX10001A"), Disk(2, "ZX10002B")
        again = Disk(30, "ZX10002B", path="/dev/csmi0,3", windows=False)
        a.wwid = b.wwid
        a.patch = lambda j: [j.pop(k) for k in ("serial_number", "wwn")] and None
        self.pc = PC(a, b, again)
        self.check(admin=True)
        self.assertEqual({r["disk"]: r["serial"] for r in self.rows()}, {"Disk 1": "ZX10001A", "Disk 2": "ZX10002B"})

    def test_a_disk_whose_first_path_gives_nothing_is_one_disk(self):
        for how in ("unsupported", "timeout", "garbage"):
            with self.subTest(how=how):
                self.con.execute("DELETE FROM drive_health")
                d, again = Disk(1, "ZX10001A"), Disk(1, "ZX10001A", path="/dev/csmi0,1", windows=False)
                self.pc = PC(d, again)
                d.answer = how
                self.check(admin=True)
                again.raw[5] = 500
                self.check(admin=True)
                self.assertEqual([(r["disk"], r["status"]) for r in self.rows()], [("Disk 1", "failing")])
                again.raw[5] = 0
                self.check(admin=True)
                self.assertEqual([(r["disk"], r["kind"]) for r in self.rows()], [("Disk 1", "ok")])

    def test_zeros_by_one_of_two_paths_clear_nothing(self):
        d, again = Disk(1, "ZX10001A"), Disk(1, "ZX10001A", path="/dev/csmi0,1", windows=False)
        d.raw[5] = again.raw[5] = 500
        self.pc = PC(d, again)
        self.check(admin=True)
        again.raw = {i: 0 for i in again.raw}
        again.hours = 0
        for hours, attrs in ((None, {}), (20001, {})):             # (the good path doesn't give the count this time)
            d.hours, d.raw = hours, attrs
            self.check(admin=True)
            self.assertTrue(self.paused(), hours)
        d.raw, d.hours = {5: 0}, 20002
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_a_disk_windows_lists_twice_is_one_disk(self):
        d = Disk(3, "ZX10001A", windows=2, health=2)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        for admin in (False, True, False, False):
            self.check(admin=admin)
            self.assertEqual([r["disk"] for r in self.rows()], ["Disk 3", "Disk 0"])
            self.assertTrue(self.paused())
        d.health = 0
        self.check()
        self.assertEqual(len(self.rows()), 2)
        self.assertFalse(self.paused())

    def test_raid_members_without_ids_are_told_apart_by_their_place(self):
        def nameless(j):
            for k in ("serial_number", "wwn"):
                j.pop(k)
        a, b = (Disk(40 + i, f"ZX1000{i}A", path=f"/dev/csmi0,{i}", windows=False, patch=nameless) for i in (0, 1))
        a.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), a, b)
        for admin in (True, True, False, True):
            self.check(admin=admin)
            self.assertEqual([(r["disk"], r["status"]) for r in self.rows()],
                             [("/dev/csmi0,0", "failing"), ("Disk 0", "healthy"), ("/dev/csmi0,1", "healthy")])

    def test_a_disk_without_any_id_stays_one_row(self):
        pool = Disk(7, "", kind="hdd", size=2 * TB, model="COVECUBE CoveFsDisk", bus=10, answer="unsupported",
                    dock=("", "{0c1d2e3f-0000-4000-8000-00aa00bb00cc}"), health=2)
        blank = Disk(8, "", model="Generic Reader", bus=7, dock=("", ""), answer="unsupported", size=0)
        self.pc = PC(Disk(0, "ZX10001A"), pool, blank)
        self.check()
        self.assertTrue(self.paused())                               # what Windows says of a pool counts too
        pool.health = 0
        for i in range(8):
            self.check(admin=i % 3 == 0)
        self.assertEqual(len(self.rows()), 3)
        self.assertFalse(self.paused())

    def test_a_disk_windows_gives_no_id_for_stays_one_row(self):
        """Its own ids are only known when SMART reads it, as an administrator."""
        d = Disk(5, "ZX10001A", dock=("", ""), health=2)
        d.raw[5] = 500
        for first in (True, False):
            self.con.execute("DELETE FROM drive_health")
            self.pc = PC(Disk(0, "ZX10009Z"), d)
            for admin in (first, False, True, False):
                self.check(admin=admin)
                self.assertEqual(len(self.rows()), 2, (first, admin))
                self.assertEqual(self.rows()[0]["kind"], "failing")

    def test_a_drive_that_shows_no_id_takes_over_no_failure(self):
        """It may be another one of the same model: the failing one keeps a row of its own, and can be forgotten."""
        def nameless(j):
            return {k: v for k, v in j.items() if k not in ("serial_number", "wwn")}
        cases = [({"raw": {5: 500}}, True, {"patch": nameless, "windows": False, "path": "/dev/csmi0,3"}),
                 ({"raw": {5: 500}}, True, {"patch": nameless, "dock": ("", "")}),
                 ({"passed": False}, True, {"patch": nameless, "dock": ("", "")}),
                 ({"raw": {5: 500}}, True, {"patch": nameless, "dock": ("", ""), "hours": 100}),
                 ({"health": 2}, False, {"dock": ("0123456789ABCDEF", ""), "bus": 7})]
        for bad, admin, other in cases:
            for number in (5, 6):                                  # (in the failing one's place, or not)
                with self.subTest(bad=bad, other=sorted(other), number=number):
                    self.con.execute("DELETE FROM drive_health")
                    a, b, c = Disk(5, "ZX10001A", **bad), Disk(number, "ZX10002B", **other), Disk(0, "ZX10009Z", size=TB)
                    self.pc = PC(c, a)
                    self.check(admin=admin)
                    self.pc = PC(c, b)
                    for _ in range(4):
                        b.hours += 24
                        self.check(admin=admin)
                        self.assertTrue(self.paused())
                        self.assertEqual(len(self.rows()), 3, [(r["disk"], r["detail"]) for r in self.rows()])
                    r = self.row(a)
                    self.assertTrue(r["disk"].endswith("(not connected)"), r["disk"])
                    self.assertTrue(smart.forget(self.con, r))
                    self.check(admin=admin)
                    self.assertFalse(self.paused())
                    self.assertEqual(len(self.rows()), 2)

    def test_a_failure_goes_to_no_other_drive_without_ids(self):
        """Nothing tells two drives of one model apart when neither shows a serial or an id, except their place."""
        def nameless(j):
            return {k: v for k, v in j.items() if k not in ("serial_number", "wwn")}
        docked = {"patch": nameless, "dock": ("0123456789ABCDEF", ""), "bus": 7}
        c = Disk(0, "ZX10009Z", size=TB)
        for bad, checks in (({"health": 2}, (False, False)), ({"raw": {5: 500}}, (True, True)),
                            ({"raw": {5: 500}}, (False, True))):
            with self.subTest(bad=bad, checks=checks):
                self.con.execute("DELETE FROM drive_health")
                a, b = Disk(5, "ZX10001A", **docked, **bad), Disk(6, "ZX10002B", **docked)
                self.pc = PC(c, a)
                self.check(admin=True)
                a.number, a.hours = 7, a.hours + 24                # (the same drive, still failing: it's followed)
                self.check(admin=True)
                self.assertEqual([r["disk"] for r in self.rows()], ["Disk 7", "Disk 0"])
                self.pc = PC(c, b)
                for admin in checks * 2:
                    b.hours += 24
                    self.check(admin=admin)
                    self.assertTrue(self.paused())
                    self.assertEqual([r["disk"] for r in self.rows()], ["Disk 7 (not connected)", "Disk 0", "Disk 6"])
                self.assertTrue(smart.forget(self.con, self.rows()[0]))
                self.check(admin=True)
                self.assertFalse(self.paused())
                self.assertEqual(len(self.rows()), 2)

    def test_a_failure_isnt_said_of_a_look_alike(self):
        """Two backup drives of one model take turns in a dock that shows no ids of its own. The failure of one was
        listed under the other's serial, and went when that one was read as fine."""
        dock = {"bus": 7, "dock": ("0123456789ABCDEF", "5000000000000001")}
        a, b = Disk(1, "ZX10001A", **dock), Disk(1, "ZX10002B", **dock)
        self.pc = PC(Disk(0, "ZX10009Z"), a)
        self.check(admin=True)
        b.health, b.ops = 1, [5]
        self.pc.disks[1] = b
        self.check()
        bad = [r for r in self.rows() if r["status"] == "failing"]
        self.assertEqual([r["serial"] for r in bad if "ZX10001A" in (r["serial"] or "")], [])
        self.assertEqual(len(bad), 1)
        self.pc.disks[1] = a
        self.check(admin=True)
        self.assertTrue(self.paused())
        gone = next(r for r in self.rows() if r["status"] == "failing")
        self.assertTrue(smart.can_forget(gone))

    def test_a_look_alike_in_a_dock_without_ids_ends_no_failure(self):
        """The failing one was in that dock last, or is known to have a double: then the dock doesn't say which it is."""
        dock = {"bus": 7, "dock": ("", "")}
        c = Disk(0, "ZX10009Z", size=TB)
        good, bad, empty = ("good", False), ("bad", False), ("", False)
        read = ("good", True)                                      # (as an administrator: SMART says which it is)
        for nights in ((bad, empty, read, good), (bad, empty, good), (read, bad, good), (bad, empty, good, empty, good),
                       (bad, bad, empty, empty, read, empty, good)):
            with self.subTest(nights=nights):
                self.con.execute("DELETE FROM drive_health")
                a, b = Disk(5, "ZX10001A", **dock), Disk(5, "ZX10002B", health=2, **dock)
                for which, admin in nights:
                    a.hours, b.hours = a.hours + 24, b.hours + 24
                    self.pc = PC(c, *{"good": [a], "bad": [b], "": []}[which])
                    self.check(admin=admin)
                self.assertTrue(self.paused())
                self.pc = PC(c, b)                                 # (back, and still failing: it's the same one)
                self.check()
                self.assertTrue(self.paused())
                b.health = 0                                       # (nothing says this is that one: it can be forgotten)
                self.check()
                for r in [r for r in self.rows() if r["status"] == "failing"]:
                    self.assertTrue(smart.can_forget(r) and smart.forget(self.con, r), r["disk"])
                self.check()
                self.assertFalse(self.paused(), [(r["disk"], r["detail"]) for r in self.rows()])

    def test_a_younger_drive_without_ids_is_another_one(self):
        def nameless(j):
            return {k: v for k, v in j.items() if k not in ("serial_number", "wwn")}
        a, b = (Disk(40, f"ZX1000{i}A", path="/dev/csmi0,3", windows=False, patch=nameless) for i in (0, 1))
        a.raw[5], b.hours = 500, 10
        self.pc = PC(Disk(0, "ZX10009Z"), a)
        self.check(admin=True)
        self.pc.disks[1] = b                                       # (the failing one was replaced)
        for _ in range(4):
            b.hours += 24
            self.check(admin=True)
            self.assertTrue(self.paused())
            self.assertEqual(len(self.rows()), 3)
        self.pc.disks[1] = a                                       # (and put back)
        for _ in range(4):
            a.hours += 24
            self.check(admin=True)
            self.assertTrue(self.paused())
            self.assertLessEqual(len(self.rows()), 3)
        a.raw[5] = 0
        self.check(admin=True)
        while self.paused():
            r = self.rows()[0]
            self.assertIn("(not connected)", r["disk"])
            self.assertTrue(smart.forget(self.con, r))
        self.check(admin=True)
        self.assertEqual(len(self.rows()), 2)

    def test_a_raid_member_isnt_missing_when_only_rights_are(self):
        d = Disk(40, "ZX10001A", path="/dev/csmi0,1", windows=False)
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        self.check()                                                 # smartctl only lists it for an administrator
        self.assertNotIn("not connected", self.row(d)["disk"])
        self.assertTrue(self.paused())


class TestRules(DriveCase):
    def judged(self, admin=True, **kw):
        kind = kw.pop("kind", "hdd")
        raw = kw.pop("raw", {})
        d = Disk(1, "ZX10001A", kind=kind, **kw)
        d.raw.update(raw)
        self.pc = PC(d)
        self.con.execute("DELETE FROM drive_health")
        self.check(admin=admin)
        r = self.row(d)
        return r["status"], r["detail"]

    def test_unreadable_sectors(self):
        self.assertEqual(self.judged(raw={197: 8})[0], "warning")
        self.assertEqual(self.judged(raw={197: 5000})[0], "failing")
        self.assertEqual(self.judged(raw={198: 5000})[0], "failing")
        self.assertEqual(self.judged(raw={197: 5000}, kind="ssd")[0], "warning")     # (another meaning on an SSD)

    def test_a_number_that_means_something_else_isnt_judged(self):
        self.assertEqual(self.judged(raw={198: 21450}, names={198: "Host_Reads_GiB"}, kind="ssd")[0], "healthy")
        self.assertEqual(self.judged(raw={197: 300}, names={197: "Not_In_Use"})[0], "healthy")
        self.assertEqual(self.judged(raw={184: 12}, names={184: "Factory_Bad_Block_Count"})[0], "healthy")

    def test_several_numbers_packed_in_one(self):
        self.assertEqual(self.judged(raw={5: 8589934592000}, strings={5: "0 (2000 0)"})[0], "healthy")
        self.assertEqual(self.judged(raw={5: 8589934592500}, strings={5: "500 (2000 0)"})[0], "failing")

    def test_several_numbers_packed_in_the_errors_it_reports(self):
        for n in (28 << 32, 7 << 16):
            self.assertEqual(self.judged(raw={187: n})[0], "healthy", n)
            self.assertEqual(self.judged(raw={184: n})[0], "healthy", n)
        self.assertIn("3 errors it couldn't correct", self.judged(raw={187: (7 << 16) + 3})[1])
        self.assertIn("300 errors", self.judged(raw={187: 300})[1])
        self.assertEqual(self.judged(raw={198: 14673819}, strings={198: "0/14673819"}, kind="ssd")[0], "healthy")

    def test_a_count_that_cant_be_right(self):
        """Some drives' counters go below zero and then show a huge number."""
        for n in (65535, 65533, 4294967295, 64153926505010, 2 ** 48 - 2):
            for i in (197, 198):
                status, detail = self.judged(raw={i: n})
                self.assertEqual(status, "warning", (i, n))
                self.assertIn("can't be right", detail)
        self.assertEqual(self.judged(raw={197: 65000})[0], "failing")
        self.assertEqual(self.judged(raw={197: 18171}, names={197: "Total_Pending_Sectors"})[0], "warning")

    def test_errors_the_drive_reports(self):
        for raw in ({187: 3}, {184: 1}):
            self.assertEqual(self.judged(raw=raw)[0], "warning", raw)
        self.assertEqual(self.judged(kind="nvme", media=2)[0], "warning")
        self.assertEqual(self.judged(kind="nvme", used=95)[0], "warning")

    def test_what_a_sas_disk_reports(self):
        def sas(grown=0, unread=0, passed=True):
            def patch(j):
                for k in ("ata_smart_attributes", "ata_smart_self_test_log", "wwn"):
                    j.pop(k)
                j.update(device={"name": "/dev/sdb", "type": "scsi", "protocol": "SCSI"}, scsi_grown_defect_list=grown,
                         logical_unit_id="0x5000abc1" + "1" * 8, smart_status={"passed": passed},
                         scsi_error_counter_log={"read": {"total_uncorrected_errors": unread},
                                                 "write": {"total_uncorrected_errors": 0}})
            return patch
        self.assertEqual(self.judged(patch=sas())[0], "healthy")
        self.assertEqual(self.judged(patch=sas(grown=4))[0], "warning")
        self.assertEqual(self.judged(patch=sas(unread=2))[0], "warning")
        self.assertEqual(self.judged(patch=sas(passed=False))[0], "failing")

    def test_an_attribute_below_its_limit(self):
        a = {"id": 10, "name": "Spin_Retry_Count", "value": 60, "worst": 60, "thresh": 97, "when_failed": "now",
             "flags": {"prefailure": True}, "raw": {"value": 9, "string": "9"}}
        self.assertEqual(self.judged(extra_attrs=[a])[0], "failing")
        self.assertEqual(self.judged(extra_attrs=[{**a, "flags": {"prefailure": False}}])[0], "warning")
        self.assertEqual(self.judged(extra_attrs=[{**a, "when_failed": "past"}])[0], "healthy")
        self.assertEqual(self.judged(extra_attrs=[{**a, "id": 246, "value": 255, "thresh": 255}])[0], "healthy")
        self.assertEqual(self.judged(extra_attrs=[{**a, "id": 190}])[0], "healthy")          # (a temperature)
        new = {**a, "id": 183, "value": 100, "worst": 100, "thresh": 100, "flags": {"prefailure": False}}
        self.assertEqual(self.judged(extra_attrs=[new])[0], "healthy")        # (a value that never moved, and its limit)
        self.assertEqual(self.judged(extra_attrs=[{**new, "value": 99, "worst": 99}])[0], "warning")
        self.assertEqual(self.judged(extra_attrs=[{**new, "flags": {"prefailure": True}}])[0], "failing")

    def test_too_hot_for_what_it_is(self):
        self.assertEqual(self.judged(temp=56)[0], "warning")
        self.assertEqual(self.judged(temp=60, kind="nvme")[0], "healthy")
        self.assertEqual(self.judged(temp=72, kind="nvme")[0], "warning")
        self.assertEqual(self.judged(temp=72, kind="nvme", limit=90)[0], "healthy")
        self.assertEqual(self.judged(temp=91, kind="nvme", limit=90)[0], "warning")
        self.assertEqual(self.judged(temp=72, kind="nvme", limit=27179)[0], "warning")       # (no real limit)
        d = Disk(1, "ZX10001A", temp=60)
        self.pc = PC(d)
        self.check(admin=True)
        self.check()                                                 # a temperature is only ever this moment's
        self.assertEqual(self.row(d)["status"], "healthy")

    def test_an_nvme_critical_warning_still_pauses_whatever_it_is(self):
        for bits, word in ((1, "spare"), (2, "temperature"), (4, "reliab"), (8, "read-only")):
            status, detail = self.judged(kind="nvme", critical=bits, admin=False)
            self.assertEqual(status, "failing", bits)
            self.assertIn(word, detail)

    def test_a_failed_self_test(self):
        d = Disk(1, "ZX10001A", hours=20000)
        self.pc = PC(d)

        def after(*tests, **kw):
            d.tests = list(tests)
            d.__dict__.update(kw)
            self.check(admin=True)
            return self.row(d)["status"]
        failed, passed, short = entry(2, 7, 19990), entry(2, 0, 20010), entry(1, 0, 20005)
        self.assertEqual(after(entry(1, 0, 100)), "healthy")
        self.assertEqual(after(failed, entry(2, 0, 10000)), "failing")
        self.assertTrue(self.paused())
        self.assertEqual(after(short, failed), "failing")                  # a short test covers little of the disk
        self.assertEqual(after(entry(2, 15, 20006), short, failed), "failing")            # one that's still running
        self.assertEqual(after(entry(2, 1, 20007), short, failed), "failing")             # one that was stopped
        self.assertEqual(after(), "failing")                               # the log was emptied: nobody repaired it
        self.assertEqual(after(passed, short, failed, hours=20020), "healthy")
        self.assertEqual(after(entry(2, 3, 20015), passed), "failing")     # "fatal or unknown error"
        self.assertEqual(after(entry(2, 0, 20019), hours=20020), "healthy")

    def test_an_old_failed_self_test_stops_pausing_but_is_still_shown(self):
        d = Disk(1, "ZX10001A", hours=20000, tests=[entry(2, 7, 19990)])
        self.pc = PC(d)
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.hours = 21500
        d.patch = lambda j: j.pop("ata_smart_attributes") and None       # nothing else could be read this time
        self.check(admin=True)
        self.assertTrue(self.paused())
        d.patch, d.raw[197] = None, 3
        self.check(admin=True)
        self.assertTrue(self.paused())                                    # still unreadable sectors
        d.raw[197] = 0
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "warning")
        d.hours, d.tests = 65536 + 200, [entry(2, 7, 100)]                # the log's hours start again at 65,536
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "failing")
        d.hours = 65536 + 3000
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "warning")

    def test_a_self_test_logged_ahead_of_the_drives_own_hours(self):
        for hours, at in ((666, 667), (630, 667), (20000, 20001)):        # (it failed just now, not long ago)
            self.assertEqual(self.judged(hours=hours, tests=[entry(2, 7, at)])[0], "failing", (hours, at))
        for hours, logged in ((70000, 70001 - 65536), (70000, 70000 - 65536), (65536, 1)):
            self.assertEqual(self.judged(hours=hours, tests=[entry(result=7, hours=logged)])[0], "failing", hours)

    def test_a_failed_nvme_self_test(self):
        def nvme(code, result, hours):
            return {"self_test_code": {"value": code}, "self_test_result": {"value": result}, "power_on_hours": hours}
        self.assertEqual(self.judged(kind="nvme", tests=[nvme(2, 7, 19990)])[0], "failing")
        self.assertEqual(self.judged(kind="nvme", tests=[nvme(1, 0, 19995), nvme(2, 6, 19990)])[0], "failing")
        self.assertEqual(self.judged(kind="nvme", tests=[nvme(2, 0, 19995), nvme(2, 6, 19990)])[0], "healthy")
        self.assertEqual(self.judged(kind="nvme", tests=[nvme(2, 1, 19995)])[0], "healthy")

    def test_cable_errors_only_matter_when_they_rise(self):
        d = Disk(1, "ZX10001A")
        self.pc = PC(d)
        d.raw[199] = 5
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "healthy")
        d.raw[199] = 812
        self.check(admin=True, days=40)
        self.assertEqual(self.row(d)["status"], "warning")
        self.assertIn("812", self.row(d)["detail"])
        for days in (0.001, 1, 20):                                       # not gone at the next look
            self.check(admin=True, days=days)
            self.assertEqual(self.row(d)["status"], "warning", days)
        self.check(admin=True, days=12)
        self.assertEqual(self.row(d)["status"], "healthy")

    def test_windows_own_counters_are_used_without_smart(self):
        d = Disk(1, "ZX10001A", counters={"temp": 40, "errors": 3, "wear": 0, "hours": 900})
        self.pc = PC(d)
        self.check(admin=True, smartctl="")
        self.assertEqual(self.row(d)["status"], "warning")
        self.assertIn("3 uncorrected", self.row(d)["detail"])
        d.counters = {"temp": 40, "errors": 0, "wear": 97, "hours": 900}
        self.check(admin=True, smartctl="")
        self.assertEqual(self.row(d)["status"], "warning")
        self.assertIn("97%", self.row(d)["detail"])
        self.check(admin=True)                                            # SMART read it: that's what counts
        self.assertEqual(self.row(d)["status"], "healthy")


class TestGoneForgottenSeen(DriveCase):
    def failing_disk(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        return d

    def test_a_failing_disk_thats_gone_pauses_until_its_forgotten(self):
        d = self.failing_disk()
        self.pc.disks.remove(d)
        for _ in range(3):
            self.check()
        r = self.row(d)
        self.assertEqual((r["status"], r["kind"]), ("failing", "missing"))
        self.assertIn("not connected", r["disk"])
        self.assertTrue(self.paused())
        self.assertTrue(smart.can_forget(r))
        self.assertTrue(smart.forget(self.con, r))
        self.assertFalse(self.paused())
        self.check()
        self.assertFalse(self.paused())
        self.assertEqual([r["serial"] for r in self.rows()], ["ZX10009Z"])
        self.pc.disks.append(d)                                           # and it's back: so is what it had
        self.check()
        self.assertTrue(self.paused())
        self.assertEqual(self.row(d)["status"], "failing")

    def test_a_new_disk_with_the_old_ones_number(self):
        old = self.failing_disk()
        self.pc.disks.remove(old)
        new = Disk(5, "ZX10003C")
        self.pc.disks.append(new)
        self.check(admin=True)
        self.assertEqual(self.row(new)["status"], "healthy")
        self.assertEqual(self.row(new)["disk"], "Disk 5")
        self.assertNotEqual(self.row(old)["disk"], "Disk 5")
        self.assertTrue(self.paused())

    def test_healthy_disks_that_come_and_go_leave_nothing_behind(self):
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(3, "ZX10004D"))
        self.check(admin=True)
        self.pc.disks.pop()
        self.check()
        self.assertEqual([r["serial"] for r in self.rows()], ["ZX10009Z"])

    def test_a_drive_that_was_away_keeps_when_smart_was_read(self):
        usb = Disk(3, "ZX10004D")
        self.pc = PC(Disk(0, "ZX10009Z"), usb)
        self.check(admin=True)
        read = self.t
        self.pc.disks.remove(usb)
        self.check()
        self.assertEqual(len(self.rows()), 1)
        self.pc.disks.append(usb)
        self.check()
        self.assertEqual((self.row(usb)["kind"], drives.smart_read(self.row(usb))), ("ok", drives.fmt_ts(read)))
        self.assertFalse(drives.needs_admin(self.row(usb)))
        self.pc.disks.remove(usb)
        self.check()
        self.check(days=40)
        saved = self.con.execute("SELECT serial FROM drive_health WHERE state IS NOT NULL").fetchall()
        self.assertEqual([r[0] for r in saved], ["ZX10009Z"])          # (then nothing's worth keeping any more)

    def test_a_warning_counts_again_when_the_drive_is_back(self):
        for forget in (True, False):
            self.con.execute("DELETE FROM drive_health")
            d = Disk(5, "ZX10001A")
            d.raw[197] = 12
            self.pc = PC(Disk(0, "ZX10009Z"), d)
            self.check(admin=True)
            self.pc.disks.remove(d)
            self.check()
            self.assertEqual(self.row(d)["kind"], "missing")
            if forget:
                self.assertTrue(smart.forget(self.con, self.row(d)))
                self.assertEqual(len(self.rows()), 1)
            for _ in range(35):
                self.check()
            self.assertEqual(len(self.rows()), 1)                      # (listed for a month, then only remembered)
            self.pc.disks.append(d)
            self.check()
            self.assertEqual(self.row(d)["status"], "warning", forget)
            self.assertIn("12 pending", self.row(d)["detail"])

    def test_a_disk_thats_there_cant_be_forgotten_after_an_ordinary_check(self):
        d = self.failing_disk()
        self.check()
        self.assertFalse(smart.can_forget(self.row(d)))
        self.assertFalse(smart.forget(self.con, self.row(d)))
        self.assertTrue(self.paused())
        d.answer = "timeout"                                              # it didn't answer: no sign it's fine
        self.check(admin=True)
        self.assertFalse(smart.can_forget(self.row(d)))

    def test_a_drive_that_didnt_answer_in_time_cant_be_forgotten(self):
        """Not every name smartctl gives a drive says which disk it is."""
        nv = Disk(1, "ZX1NV001", kind="nvme", critical=4, path="/dev/nvme0")
        self.pc = PC(Disk(0, "ZX10009Z"), nv)
        self.check(admin=True)
        for how in ("timeout", "garbage", "wont start"):
            nv.answer = how
            self.check(admin=True)
            self.assertEqual((self.row(nv)["status"], smart.can_forget(self.row(nv))), ("failing", False), how)
        self.pc.lists = "empty"                                    # (nor when smartctl finds no drive at all)
        nv.path = None
        self.check(admin=True)
        self.assertEqual((self.row(nv)["status"], smart.can_forget(self.row(nv))), ("failing", False))

    def test_a_drive_that_only_an_administrator_sees_now_isnt_missing(self):
        d = Disk(1, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        d.windows, d.path = False, "/dev/csmi0,1"                  # (its controller was switched to RAID)
        self.check(admin=True)
        self.check()
        self.assertEqual(drives.how_bad(self.row(d)), "was failing and wasn't seen by the last check")
        self.assertIn("If it's still in this PC", drives.what_ends_it(self.row(d)))

    def test_a_finding_smart_cant_read_any_more_can_be_forgotten(self):
        """Moved to an enclosure that passes no SMART on, say: asked as administrator, and there's no answer."""
        d = self.failing_disk()
        d.answer = "unsupported"
        self.check(admin=True)
        self.assertTrue(self.paused())
        r = self.row(d)
        self.assertTrue(smart.can_forget(r))
        self.assertTrue(smart.forget(self.con, r))
        self.assertFalse(self.paused())
        self.assertEqual(self.row(d)["kind"], "basic")                    # not "OK": SMART was never fine
        self.check()
        self.assertFalse(self.paused())
        d.answer = "ok"
        self.check(admin=True)
        self.assertTrue(self.paused())

    def test_a_finding_of_windows_can_be_forgotten_when_it_lists_the_drive_no_more(self):
        """Moved into a RAID array, say: smartctl still reads the drive, Windows doesn't show it."""
        d = Disk(3, "ZX10001A", health=1, ops=[5])
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        self.assertFalse(smart.can_forget(self.row(d)))
        d.windows, d.path, d.health, d.ops = False, "/dev/csmi0,1", 0, [2]
        self.check(admin=True)
        self.assertTrue(self.paused())                                 # (nothing but the user ends it now)
        self.assertTrue(smart.can_forget(self.row(d)))
        self.assertTrue(smart.forget(self.con, self.row(d)))
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_ive_seen_this_holds_until_the_number_rises(self):
        d = Disk(5, "ZX10001A")
        d.raw[197] = 16
        self.pc = PC(d)
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "warning")
        self.assertTrue(smart.seen(self.con, self.row(d)))
        self.assertEqual(self.row(d)["status"], "healthy")
        for n, want in ((16, "healthy"), (8, "healthy"), (17, "warning")):
            d.raw[197] = n
            self.check()
            self.check(admin=True)
            self.assertEqual(self.row(d)["status"], want, n)
        smart.seen(self.con, self.row(d))
        d.raw[197] = 0
        self.check(admin=True)
        d.raw[197] = 16                                                   # gone and back: a new problem
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "warning")

    def test_a_failing_finding_cant_be_waved_away(self):
        d = self.failing_disk()
        self.assertFalse(smart.seen(self.con, self.row(d)))
        self.assertTrue(self.paused())
        d.raw[5], d.raw[197] = 90, 50
        self.check(admin=True)
        self.assertTrue(smart.seen(self.con, self.row(d)))
        d.raw[197] = 101
        self.check(admin=True)
        self.assertTrue(self.paused())

    def test_a_click_on_a_list_thats_out_of_date_changes_nothing(self):
        d = self.failing_disk()
        self.pc.disks.remove(d)
        self.check()
        old = self.row(d)
        self.check()
        self.assertFalse(smart.forget(self.con, old))
        self.assertTrue(self.paused())


class TestWords(DriveCase):
    def test_every_finding_has_words_and_advice(self):
        """Whatever a drive reports, there's something to say about it, and what to do."""
        codes = {}
        spin = {"id": 10, "name": "Spin_Retry_Count", "value": 60, "worst": 60, "thresh": 97, "when_failed": "now",
                "flags": {"prefailure": True}, "raw": {"value": 9, "string": "9"}}
        for kw in ({"raw": {5: 900, 184: 1, 187: 2, 197: 500, 198: 3, 199: 4}, "passed": False, "temp": 70,
                    "extra_attrs": [spin, {**spin, "id": 11, "flags": {}}], "tests": [entry(2, 7, 19990)], "health": 2,
                    "ops": [2, 5]},
                   {"raw": {5: 1, 199: 9}, "tests": [entry(2, 7, 10)], "health": 1, "ops": [13]}, {"raw": {197: 1}},
                   {"kind": "nvme", "critical": 63, "media": 1, "used": 99, "temp": 80},
                   {"kind": "nvme", "critical": 2}, {"kind": "nvme", "critical": 64},
                   {"answer": "denied", "counters": {"temp": 60, "errors": 1, "wear": 99, "hours": 5}}):
            raw = kw.pop("raw", {})
            d = Disk(1, "ZX10001A", **kw)
            d.raw.update(raw)
            self.pc = PC(d)
            self.con.execute("DELETE FROM drive_health")
            for _ in range(2):
                self.check(admin=True)
                d.raw[199] = 99
                for key, f in self.row(d)["state"]["findings"].items():
                    codes[key.split(":")[1], f["level"]] = (drives.text(key, f), drives.advice(key, f))
        self.assertEqual({c for c, _level in codes}, {
            "verdict", "critical", "realloc", "pending", "offline", "uncorrect", "endtoend", "media", "crc", "selftest",
            "worn", "hot", "health", "hardware", "errors", "wear", "attr10", "attr11"})
        for both in ("realloc", "pending", "selftest", "health"):
            self.assertIn((both, "failing"), codes)
            self.assertIn((both, "warning"), codes)
        self.assertIn(("crc", "note"), codes)
        for code, (said, do) in codes.items():
            self.assertTrue(said and do.endswith("."), code)
            self.assertNotIn("None", said + do, code)
            self.assertNotIn("{", said + do, code)

    def test_what_a_drive_is_called(self):
        d = Disk(5, "ZX10001A", model="ATA Example HD16", letters="DE")
        pool = Disk(7, "", size=2 * TB, model="COVECUBE CoveFsDisk_____", bus=10, letters=["P"], answer="unsupported",
                    dock=("", "{0c1d2e3f-0000-4000-8000-00aa00bb00cc}"))
        self.pc = PC(Disk(0, "ZX10009Z", model=" "), d, pool)
        self.check()
        self.assertEqual([drives.title(r) for r in self.rows()],
                         ["Disk 0", "Disk 5 (D:, E:, Example HD16)", "Disk 7 (P:, COVECUBE CoveFsDisk)"])
        d.health = 2
        self.check()
        self.pc.disks.remove(d)
        self.check()
        self.assertEqual(drives.title(self.rows()[0]), "Example HD16 (serial ending 001A)")
        self.assertEqual([drives.label(r) for r in self.rows()],
                         ["Example HD16 (serial ending 001A)", "Disk 0", "Disk 7 \u00b7 COVECUBE CoveFsDisk"])
        self.assertEqual(drives.how_many(self.rows()), "2 drives and 1 pool")
        self.assertEqual(drives.title({"disk": "Disk 1", "model": "Disk X", "status": "failing"}), "Drive Disk X")

    def test_everything_known_about_a_drive_the_worst_first(self):
        d = Disk(5, "ZX10001A")
        d.raw.update({5: 8, 197: 500, 199: 2})
        self.pc = PC(d)
        self.check(admin=True)
        known = drives.findings(self.row(d))
        self.assertEqual([(said, lv) for said, _do, lv in known],
                         [("500 pending (unreadable) sectors", "failing"), ("8 reallocated sectors", "warning"),
                          ("2 cable (interface CRC) errors", "note")])
        d.raw[197] = 0
        self.check(admin=True)
        smart.seen(self.con, self.row(d))
        self.assertEqual([(said, lv) for said, _do, lv in drives.findings(self.row(d))],
                         [("8 reallocated sectors (you've seen this)", "note"), ("2 cable (interface CRC) errors", "note")])
        self.assertEqual(drives.summary(self.row(d)), "Nothing new. You've seen: 8 reallocated sectors")
        self.assertIn("you've seen: 8 reallocated sectors", self.row(d)["detail"])

    def test_a_warning_from_windows_youve_seen(self):
        d = Disk(5, "ZX10001A", health=1)
        self.pc = PC(d)
        self.check()
        self.assertTrue(smart.seen(self.con, self.row(d)))
        r = self.row(d)
        self.assertEqual((r["status"], r["kind"]), ("healthy", "basic"))
        self.assertEqual(drives.summary(r), "Nothing new. You've seen: Windows reports a warning")

    def test_the_list_says_how_much_was_checked(self):
        d, pool, odd = Disk(5, "ZX10001A"), Disk(7, "", size=2 * TB, model="COVECUBE CoveFsDisk", bus=10,
                                                 answer="unsupported", dock=("", "ab" * 16)), Disk(8, "ZX10008H", health=5)
        self.pc = PC(d, pool, odd)
        self.check()
        self.assertEqual({r["disk"]: drives.summary(r) for r in self.rows()},
                         {"Disk 5": "No problems in Windows' basic check", "Disk 7": "No problems",
                          "Disk 8": "Windows doesn't say how it is"})
        self.assertEqual({r["disk"]: drives.smart_read(r) for r in self.rows()},
                         {"Disk 5": "Never", "Disk 7": "-", "Disk 8": "Never"})
        pool.windows, d.answer = False, "unsupported"
        d.health = 2
        self.check(admin=True)
        self.assertEqual({r["disk"]: drives.smart_read(r) for r in self.rows()},
                         {"Disk 5": "Can't be read", "Disk 8": drives.fmt_ts(self.t)})
        self.assertEqual(drives.summary(self.row(d)), "Windows reports it's unhealthy")
        self.pc.disks.remove(d)
        self.check()
        self.assertRegex(drives.summary(self.row(d)), r"^Windows reports it's unhealthy \(read \d{4}-\d\d-\d\d\)$")

    def test_what_ends_a_pause(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        self.assertIn("replace it", drives.what_ends_it(self.row(d)))
        self.assertEqual(drives.what_ends_it(self.rows()[1]), "")
        self.check()                                              # (SMART's finding, not read in this check)
        self.assertEqual(drives.what_ends_it(self.row(d)), drives.REPLACE)         # (this count never goes down)
        d.raw[5], d.raw[197] = 0, 500
        self.check(admin=True)
        self.check()
        said = drives.what_ends_it(self.row(d))
        self.assertIn("as administrator", said)
        self.assertIn("quit FrameMedic", said)                    # (a second start only shows the window that's open)
        self.assertNotIn("Tools", said)
        self.assertIn("Settings > App > Tools", drives.what_ends_it(self.row(d), smartctl=False))
        d.answer = "unsupported"
        self.check(admin=True)
        self.assertIn("Forget this finding", drives.what_ends_it(self.row(d)))
        self.assertIn("Check now", drives.AS_ADMIN)
        d.answer, d.health = "ok", 2                              # Windows says so too: both must read as fine
        self.check(admin=True)
        self.check()
        said = drives.what_ends_it(self.row(d))
        self.assertIn("until Windows calls it healthy and a new SMART reading is fine: quit FrameMedic", said)
        self.assertIn("reading is fine: choose Check now.", drives.what_ends_it(self.row(d), admin=True))
        d.health = 0
        self.check()
        self.assertIn("Only a new SMART reading can clear this: choose Check now.",
                      drives.what_ends_it(self.row(d), admin=True))
        self.assertIn("choose smartctl.exe in Settings > App > Tools, choose Check now.".replace(", choose Check", ", choose Check"),
                      drives.what_ends_it(self.row(d), smartctl=False, admin=True))
        d.answer, d.health = "unsupported", 2                     # (then forgetting isn't enough)
        self.check(admin=True)
        said = drives.what_ends_it(self.row(d))
        self.assertIn("Forget this finding", said)
        self.assertNotIn("as administrator", said)
        self.assertIn("until Windows calls it healthy", said)
        self.pc.disks.remove(d)
        self.check()
        self.assertEqual(drives.what_ends_it(self.row(d)), "If it's gone for good, choose Forget this disk.")
        self.assertEqual({do for _said, do, _lv in drives.findings(self.row(d))}, {""})        # (nothing to copy)

    def test_what_ends_a_pause_fits_what_was_found(self):
        hot = Disk(0, "ZX10009Z", kind="nvme", critical=2)
        self.pc = PC(hot)
        self.check()
        self.assertIn("Improve its cooling", drives.what_ends_it(self.row(hot)))
        self.assertNotIn("replace", drives.what_ends_it(self.row(hot)))
        hot.critical = 6                                          # (too hot, and no longer reliable)
        self.check()
        self.assertEqual(drives.what_ends_it(self.row(hot)), drives.REPLACE)
        test = Disk(5, "ZX10001A", tests=[entry(result=7, hours=19900)])
        self.pc = PC(test)
        self.check(admin=True)
        said = drives.what_ends_it(self.row(test))
        self.assertTrue(said.startswith("Copy what's on it to another drive first."), said)
        self.assertIn("extended) self-test that passes ends this", said)
        self.assertIn("smartctl -t long", said)
        test.raw[5] = 500                                         # (a passed test wouldn't end this one)
        self.check(admin=True)
        self.assertEqual(drives.what_ends_it(self.row(test)), drives.REPLACE)

    def test_a_pool_cant_simply_be_replaced(self):
        pool = Disk(7, "", size=2 * TB, model="Microsoft Storage Space Device", bus=16, answer="unsupported", health=2,
                    dock=("", "{0c1d2e3f-0000-4000-8000-00aa00bb00cc}"))
        self.pc = PC(Disk(0, "ZX10009Z"), pool)
        self.check()
        r = self.rows()[0]
        self.assertEqual(r["status"], "failing")
        for said in (drives.what_ends_it(r), drives.findings(r)[0][1]):
            self.assertNotIn("replace it", said)
            self.assertIn("which of its drives", said)

    def test_a_drive_past_its_rated_life(self):
        for used, words in ((95, "Little of its rated life is left"), (130, "past its rated life")):
            nv = Disk(0, "ZX1NV001", kind="nvme", used=used)
            self.pc = PC(nv)
            self.con.execute("DELETE FROM drive_health")
            self.check()
            self.assertIn(words, drives.findings(self.row(nv))[0][1])

    def test_a_status_has_words_and_a_colour(self):
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(5, "ZX10001A", health=2), Disk(6, "ZX10002B", health=1))
        self.check()
        self.assertEqual([drives.look(r) for r in self.rows()],
                         [("Failing", "corrupt"), ("Keep an eye on it", "suspect"), ("Basic check only", "pending")])
        del self.pc.disks[1:]
        self.check()
        self.assertEqual(drives.look(self.rows()[0]), ("Failing, not connected", "corrupt"))      # (it still pauses)
        self.assertEqual(drives.counts(self.rows()), [("Failing, not connected", "corrupt", 1),
                                                      ("Not connected", "pending", 1), ("Basic check only", "pending", 1)])

    def test_a_drive_nobody_could_check_isnt_said_to_be_fine(self):
        self.pc = PC(Disk(0, "ZX10009Z", health=5))
        self.check()
        self.assertEqual((self.rows()[0]["kind"], drives.look(self.rows()[0])[0]), ("unknown", "Couldn't be checked"))
        self.assertNotIn("no problems", self.rows()[0]["detail"])


@unittest.skipUnless(os.name == "nt", "it runs in Windows' own PowerShell")
class TestTheRealScript(unittest.TestCase):
    """What Windows is asked, as it runs, with made-up disks in place of the real ones."""
    PRETEND = """
function Get-PhysicalDisk {
  foreach ($i in 1, 2, 3) {
    $p = @{}
    foreach ($x in @('HealthStatus', $(if ($i -eq 2) { 2 } else { 0 })), @('OperationalStatus', @(2, 53272)),
                   @('BusType', 11), @('MediaType', 3)) { $p[$x[0]] = [pscustomobject]@{ Value = $x[1] } }
    [pscustomobject]@{ DeviceId = "$i"; FriendlyName = "Example \u00fc\u65e5 $i"; SerialNumber = " ZX1000$i "
                       UniqueId = "5000ABC1$i"; Size = [uint64]16000900661248; CimInstanceProperties = $p }
  }
}
function Get-Partition {
  foreach ($x in @([char]'D', 1), @([char]'E', 1), @([char]0, 2)) {
    [pscustomobject]@{ DriveLetter = $x[0]; DiskNumber = $x[1] }
  }
  PARTITIONS
}
function Get-StorageReliabilityCounter { process {
  if ($_.DeviceId -eq '2') { COUNTERS }
  [pscustomobject]@{ Temperature = [byte]31; ReadErrorsUncorrected = [uint64]4; Wear = $null; PowerOnHours = 900 }
} }
"""

    def script(self, partitions="", counters="", before=""):
        return self.PRETEND.replace("PARTITIONS", partitions).replace("COUNTERS", counters) + before + smart._SCRIPT

    def test_everything_it_says_is_understood(self):
        with mock.patch.object(smart, "_SCRIPT", self.script()):
            plain, full = (smart._windows_disks(admin=a) for a in (False, True))
        for got in (plain, full):
            self.assertEqual([(d["number"], d["model"], d["serial"], d["win"]["uid"], d["health"], d["bus"], d["ssd"],
                               d["size"], d["letters"]) for d in got],
                             [(i, f"Example \u00fc\u65e5 {i}", f"ZX1000{i}", f"5000ABC1{i}", 2 if i == 2 else 0, 11, False,
                               16000900661248, ["D", "E"] if i == 1 else []) for i in (1, 2, 3)])
            self.assertEqual({d["findings"]["hardware"]["why"] for d in got}, {"Device Hardware Error"})
        self.assertEqual([(d["temp"], d["hours"]) for d in plain], [(None, None)] * 3)
        self.assertEqual([(d["temp"], d["hours"], d["findings"]["errors"]["n"]) for d in full], [(31, 900, 4)] * 3)

    def test_a_constrained_powershell_answers_too(self):
        """Company rules can limit PowerShell to its own commands (AppLocker, App Control)."""
        limit = "$ExecutionContext.SessionState.LanguageMode = 'ConstrainedLanguage'\n"
        with mock.patch.object(smart, "_SCRIPT", self.script(before=limit)):
            got = smart._windows_disks(admin=True)
        self.assertEqual([(d["health"], d["letters"], d["temp"]) for d in got],
                         [(0, ["D", "E"], 31), (2, [], 31), (0, [], 31)])

    def test_an_error_beside_the_list_costs_nothing(self):
        for words in ("Write-Error 'one gave no answer'", ""):
            before = f"$real = ${{function:Get-PhysicalDisk}}\nfunction Get-PhysicalDisk {{ [CmdletBinding()] param() {words}; & $real; {words} }}\n"
            with mock.patch.object(smart, "_SCRIPT", self.script(before=before)):
                got = smart._windows_disks()
            self.assertEqual([d["health"] for d in got or []], [0, 2, 0], words)

    def test_what_fails_costs_only_itself(self):
        with mock.patch.object(smart, "_SCRIPT", self.script("throw 'no'", "throw 'no'")):
            got = smart._windows_disks(admin=True)
        self.assertEqual([(d["health"], d["letters"], d["temp"]) for d in got], [(0, [], 31), (2, [], None), (0, [], 31)])

    def test_the_health_is_said_before_anything_that_can_hang(self):
        go = os.path.join(tempfile.mkdtemp(prefix="fm-drives-go-"), "go")
        wait = f"while (-not (Test-Path '{go}')) {{ Start-Sleep -Milliseconds 20 }}"
        for first, script in ((1, self.script(partitions=wait)), (3, self.script(counters=wait))):
            p = subprocess.Popen([proc.system_powershell(), "-NoProfile", "-NonInteractive", "-Command",
                                  script.replace("ADMIN", "$true")], stdout=subprocess.PIPE,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            late = threading.Timer(100, p.kill)                # (nothing came: end it, and the test)
            late.start()
            try:
                said = [json.loads(p.stdout.readline() or b"{}") for _ in range(first)]
                self.assertEqual([next(iter(x)) for x in said][:1], ["disks"])
                self.assertEqual([d["health"] for d in said[0]["disks"]], [0, 2, 0])
                self.assertIsNone(p.poll())
                with open(go, "w"):
                    pass
                rest = p.stdout.read().splitlines()
                self.assertEqual(len(said) + len(rest), 5)
            finally:
                late.cancel()
                p.kill()
                p.stdout.close()
                p.wait()
            os.remove(go)


class TestWhatsSaidAboutThePause(DriveCase):
    def test_it_names_the_disk_and_what_ends_it(self):
        d, e = Disk(5, "ZX10001A"), Disk(6, "ZX10002B")
        d.raw[5] = e.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d, e)
        self.check(admin=True)
        said = drives.why_paused(self.rows() + self.fresh)
        self.assertEqual(said, "Disk 5 is failing (see Drives); Disk 6 is failing (see Drives)")
        self.pc.disks.remove(d)
        self.check()
        said = drives.why_paused(self.rows())
        self.assertIn("Disk 6 is failing", said)
        self.assertIn("isn't connected any more (it was Disk 5)", said)
        self.assertIn("Forget this disk", said)
        for private in ("Example", "ZX1"):                       # (the activity log can be exported)
            self.assertNotIn(private, said)
        self.assertEqual(drives.why_paused([r for r in self.rows() if r["status"] != "failing"]), "")

    def test_a_scan_tells_your_phone_once_that_a_failing_disk_is_gone(self):
        told = []
        ctx = mock.Mock(settings={"notify": {"ntfy_on": True}}, fresh_disks=None)
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        with mock.patch.object(notify, "send", side_effect=lambda s, title, text: told.append(text) or ["ntfy: sent"]):
            for there in (True, True, False, False, False):
                self.pc.disks = [x for x in self.pc.disks if there or x is not d]
                ctx.fresh_disks = self.check(admin=there)
                engine.notify_run(self.con, ctx, {}, self.t)
        self.assertEqual(len(told), 3)
        self.assertIn("1 drive reports failing", told[0])
        self.assertIn("A failing drive isn't connected any more", told[2])
        self.assertNotIn("reports failing", told[2])
        self.assertIn("2 failing drives aren't connected any more. Replacements stay paused",
                      notify.run_message({}, 0, 0, {}, gone_drives=2, paused=True)[1])

    def test_your_phone_hears_of_it_whoever_noticed_and_only_whats_true(self):
        told = []
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        smart_cfg = {"enabled": True, "pause_replacements_if_failing": True}
        ctx = mock.Mock(settings={"notify": {"ntfy_on": True}}, fresh_disks=None, cfg={"smart": smart_cfg})
        answer = ["ntfy: sent"]
        with mock.patch.object(notify, "send", side_effect=lambda s, title, text: told.append(text) or answer):
            for pauses, mode, waits in ((True, "replace", True), (False, "replace", False), (True, "report", False)):
                self.con.execute("DELETE FROM drive_health")
                self.pc = PC(Disk(0, "ZX10009Z"), d)
                self.check(admin=True)
                self.pc.disks.remove(d)
                self.check()                                 # (Check now, before any scan)
                smart_cfg["pause_replacements_if_failing"] = pauses
                told.clear()
                for _ in range(3):
                    ctx.fresh_disks = self.check()
                    engine.notify_run(self.con, ctx, {"mode": mode}, self.t)
                self.assertEqual(len(told), 1, (pauses, mode))
                self.assertIn("isn't connected any more", told[0])
                self.assertEqual("stay paused" in told[0], waits, (pauses, mode))
        self.pc.disks.append(d)                              # it's back, and gone again: that's news
        self.check(admin=True)
        self.pc.disks.remove(d)
        told.clear()
        with mock.patch.object(notify, "send", side_effect=lambda s, title, text: told.append(text) or answer):
            for answer, want in ((["ntfy: not sent (no answer)"], 1), (["ntfy: sent"], 2), (["ntfy: sent"], 2)):
                ctx.fresh_disks = self.check()               # (one that didn't arrive is sent again)
                engine.notify_run(self.con, ctx, {"mode": "replace"}, self.t)
                self.assertEqual(len(told), want)


class TestThePauseItself(_Rules):
    def test_replacements_wait_and_the_note_says_why(self):
        self.confirm(CORRUPT)
        self.ctx.cfg["smart"]["enabled"] = True              # (the test set-up switches drive health off)
        self.ctx.fresh_disks = [{"disk": "Disk 5", "model": "Example HD16", "serial": "ZX10001A", "status": "failing"}]
        out = self.plan()
        self.assertEqual(out, [{"outcome": "braked", "note": "Replacements paused: Disk 5 is failing (see Drives)"}])
        self.assertEqual(self.arr.writes, [])


class TestSaving(DriveCase):
    def test_a_check_that_ends_later_keeps_what_another_found_meanwhile(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        self.check(admin=True)
        other = store.connect(os.path.join(self.dir, "t.sqlite"))
        self.addCleanup(other.close)
        inner = {"done": False}

        def during(cmd):                                       # while a scan reads, Check now runs as administrator
            if "--scan-open" in cmd and not inner["done"]:
                inner["done"] = True
                d.raw[5] = 500
                self.pc.admin = True
                smart.check_and_record(other, SMARTCTL)
                self.pc.admin = False
        self.pc.during = during
        self.check()
        self.assertTrue(inner["done"])
        self.assertTrue(self.paused())
        self.assertIn("500", self.row(d)["detail"])

    def test_a_check_that_ends_later_clears_nothing_read_after_its_own_reading(self):
        d, slow = Disk(5, "ZX10001A"), Disk(6, "ZX10002B")
        self.pc = PC(d, slow)
        self.check(admin=True)
        other = store.connect(os.path.join(self.dir, "t.sqlite"))
        self.addCleanup(other.close)
        inner = {"done": False}

        def during(cmd):                                       # the scan has read Disk 5 and now reads Disk 6
            if cmd[-1] == slow.name and not inner["done"]:
                inner["done"] = True
                d.raw[5], d.health = 500, 2                    # Disk 5 starts to fail, and Check now sees it
                self.t += 60
                smart.check_and_record(other, SMARTCTL)
                self.t += 60
        self.pc.during = during
        self.check(admin=True)
        self.assertTrue(inner["done"])
        for said in ("500 reallocated", "unhealthy"):
            self.assertIn(said, self.row(d)["detail"])
        d.raw[5], d.health = 0, 0
        self.check(admin=True, days=0.001)
        self.assertFalse(self.paused())

    def test_what_another_check_just_read_isnt_called_unreadable(self):
        d = Disk(3, "ZX10001A")
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check()
        other = store.connect(os.path.join(self.dir, "t.sqlite"))
        self.addCleanup(other.close)

        def meanwhile(cmd):
            """This check asked before the drive failed; the other one reads the failure and saves first."""
            if "--scan-open" in cmd and self.pc.during:
                self.pc.during = None
                d.health, d.ops = 1, [5]
                self.t += 5
                smart.check_and_record(other, SMARTCTL)
                self.t += 5
                d.health, d.ops = 0, [2]
        self.pc.during = meanwhile
        self.check()
        self.assertTrue(self.paused())
        self.assertFalse(smart.can_forget(self.row(d)))

    def test_only_a_check_of_every_drive_counts_as_one(self):
        """New files only asks the drives again once the last check is over a day old. One that was cut short, or couldn't
        ask some of them, isn't that check."""
        def ago():
            with mock.patch.object(engine, "now", side_effect=lambda: self.t):
                return engine._drives_checked_ago(self.con)
        nv, a, b = Disk(0, "ZX1NV001", kind="nvme"), Disk(1, "ZX10001A"), Disk(2, "ZX10002B")
        self.pc = PC(nv, a, b)
        for how in ("fails", "silent", "garbage", "timeout", "empty", "wont start"):
            self.pc.powershell = "ok"
            self.check()
            self.assertEqual(ago(), 0, how)
            self.pc.powershell = how
            self.check(days=1.1)
            self.assertTrue(self.saved and self.fresh, how)
            self.assertGreater(ago(), DAY, how)
        self.pc.powershell = "ok"
        self.check(admin=True)
        a.answer = "wont start"
        self.check(admin=True, days=1.1)
        self.assertGreater(ago(), DAY)
        a.answer, self.pc.lists = "timeout", "ok"              # (asked, and it didn't answer: that's an answer too)
        self.check(admin=True)
        self.assertEqual(ago(), 0)
        for lists in ("fails", "wont start"):
            self.pc.lists = lists
            self.check(admin=True, days=1.1)
            self.assertGreater(ago(), DAY, lists)
            self.pc.lists = "ok"
            self.check()
        for first in ("PhysicalDisk", "--scan-open", a.name, b.name):
            self.pc.during = None
            self.check(admin=True)
            stopped = {"on": False}

            def during(cmd):
                stopped["on"] = stopped["on"] or any(first in str(c) for c in cmd)
            self.pc.during = during
            self.check(admin=True, days=1.1, stop=lambda: stopped["on"])
            self.assertGreater(ago(), DAY, first)
        self.pc.during = None
        self.check(smartctl="")
        self.assertEqual(ago(), 0)
        smart.seen(self.con, self.rows()[0])                   # (a click isn't a check)
        self.assertEqual(ago(), 0)
        self.con.execute("DELETE FROM drive_health")
        self.assertEqual(ago(), float("inf"))

    def test_a_check_saved_with_a_wrong_clock_hides_nothing_later(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        for wrong in (400, -2000):
            d.raw[5] = 0
            self.check(admin=True, days=wrong)
            self.check(admin=True, days=-wrong)
            d.raw[5] = 500
            self.check(admin=True)
            self.assertTrue(self.paused(), wrong)
            self.check()
            self.assertTrue(self.paused(), wrong)
        with mock.patch.object(engine, "now", side_effect=lambda: self.t - 400 * DAY):
            self.assertGreater(engine._drives_checked_ago(self.con), DAY)     # "in a year" isn't "just checked"

    def test_a_saved_row_that_cant_be_read_costs_only_itself(self):
        d, e = Disk(5, "ZX10001A"), Disk(6, "ZX10002B")
        d.raw[5] = e.raw[5] = 500
        self.pc = PC(d, e)
        self.check(admin=True)
        for bad in ("{", "[]", "null", "{\"v\": 99}", "{\"v\": 1}", "{\"v\": 1, \"findings\": 3}",
                    "{\"v\": 1, \"findings\": {\"smartctl:realloc\": 3}}"):
            self.con.execute("UPDATE drive_health SET state=? WHERE serial='ZX10001A' AND state IS NOT NULL", (bad,))
            self.con.commit()
            self.assertTrue(self.paused(), bad)
            self.check()
            self.assertTrue(self.saved, bad)
            self.assertEqual((self.row(d)["status"], self.row(e)["status"]), ("failing", "failing"), bad)

    def test_a_damaged_row_never_ends_a_scan_or_hides_a_failure(self):
        d, e = Disk(5, "ZX10001A"), Disk(6, "ZX10002B")
        d.raw[5] = e.raw[5] = 500
        far, huge = 10 ** 12, 10 ** 400

        def change(s, how):
            if how == "no size":
                del s["size"]
            elif how == "finding":
                s["findings"]["smartctl:realloc"]["at"] = far
            elif how == "row":
                self.con.execute("UPDATE drive_health SET at=? WHERE serial='ZX10001A'", (far,))
            else:
                s[how[0]] = how[1]
        for how in ("no size", "finding", ("missing", far), ("smart_at", far), ("size", huge), ("number", huge),
                    ("hours", huge), ("model", None), ("model", "\ud800"), ("letters", [1, None]), "row"):
            self.con.execute("DELETE FROM drive_health")
            self.pc = PC(d, e)
            self.check(admin=True)
            self.pc.disks.remove(d)
            self.check()
            s = json.loads(self.con.execute("SELECT state FROM drive_health WHERE serial='ZX10001A' AND state IS NOT "
                                            "NULL").fetchone()[0])
            change(s, how)
            self.con.execute("UPDATE drive_health SET state=? WHERE serial='ZX10001A' AND state IS NOT NULL",
                             (json.dumps(s),))
            self.con.commit()
            for _ in range(2):
                rows = self.rows()
                self.assertIn("ZX10001A", [r["serial"] for r in rows if r["status"] == "failing"], how)
                self.assertTrue(drives.why_paused(rows))
                self.assertTrue(all(drives.title(r) and drives.summary(r) and drives.smart_read(r) for r in rows), how)
                self.check()
                self.assertTrue(self.saved, how)
                self.assertTrue(self.saved, how)

    def test_a_failing_row_without_words_still_pauses(self):
        for detail in ("", None, " ", "[smartctl]", " [Windows]", "[]", "\n", b"x"):
            for disk in ("Disk 5", "/dev/sdf"):
                self.con.execute("DELETE FROM drive_health")
                self.con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail) VALUES(?,?,?,?,?,?)",
                                 (self.t, disk, "Example HD16", "ZX10001A", "failing", detail))
                self.con.commit()
                self.assertTrue(self.paused(), (detail, disk))
                self.pc = PC(Disk(0, "ZX10009Z"))
                self.check()
                self.assertTrue(self.paused(), (detail, disk))

    def test_readings_that_cant_be_saved_still_pause_this_run(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        self.check(admin=True)
        d.raw[5] = 500
        self.con.execute("CREATE TRIGGER no BEFORE INSERT ON drive_health BEGIN SELECT RAISE(ABORT, 'full'); END")
        self.con.commit()
        fresh = self.check(admin=True)
        self.assertFalse(self.saved)
        self.assertFalse(self.paused())
        self.assertTrue(self.paused(fresh))
        self.assertFalse(self.con.in_transaction)
        self.assertEqual(len(self.rows()), 1)                              # nothing half saved

    def test_nothing_read_saves_nothing(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(d)
        self.check(admin=True)
        at = self.rows()[0]["at"]
        self.pc.powershell = self.pc.lists = "fails"
        self.assertEqual(self.check(), [])
        self.assertEqual(self.rows()[0]["at"], at)
        self.assertTrue(self.paused())

    def test_stop_ends_the_check_and_keeps_what_was_read(self):
        first, second, third = Disk(1, "ZX10001A"), Disk(2, "ZX10002B"), Disk(3, "ZX10003C")
        first.raw[5] = 500
        third.raw[5] = 500
        self.pc = PC(first, second, third)
        stopped = {"on": False}

        def during(cmd):
            stopped["on"] = stopped["on"] or cmd[-1] == second.name
        self.pc.during = during
        self.check(admin=True, stop=lambda: stopped["on"])
        self.assertNotIn(third.name, [c[-1] for c in self.pc.asked])
        self.assertTrue(self.paused())
        self.assertEqual(self.row(first)["status"], "failing")

    def test_reading_the_list_reads_only_the_newest_check(self):
        self.pc = PC(Disk(5, "ZX10001A"), Disk(6, "ZX10002B"))
        for _ in range(30):
            self.check()
        steps = []
        self.con.set_progress_handler(lambda: steps.append(1) or 0, 1)
        few = (self.rows(), len(steps))[1]
        self.con.set_progress_handler(None, 1)
        for _ in range(60):
            self.check()
        steps.clear()
        self.con.set_progress_handler(lambda: steps.append(1) or 0, 1)
        self.rows()
        self.con.set_progress_handler(None, 1)
        self.assertLessEqual(len(steps), few + 5)
        self.con.execute("BEGIN IMMEDIATE")                    # (and leaves no half-read list behind)
        self.con.rollback()

    def test_only_the_newest_check_carries_what_the_next_one_needs(self):
        self.pc = PC(Disk(5, "ZX10001A"), Disk(6, "ZX10002B"))
        for _ in range(4):
            self.check()
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM drive_health WHERE state IS NOT NULL").fetchone()[0], 2)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM drive_health").fetchone()[0], 8)
        self.check(days=500)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM drive_health").fetchone()[0], 2)


def released_smart():
    """The drive check of the last released version, or None where its tag isn't here."""
    for ref in ("v0.4.2-beta.3", "cbbd431"):
        try:
            r = subprocess.run(["git", "show", ref + ":src/framemedic/smart.py"], cwd=ROOT, capture_output=True,
                               text=True, encoding="utf-8")
        except OSError:                                        # (no git on this PC)
            return None
        if r.returncode == 0:
            m = types.ModuleType("framemedic._released_smart")
            m.__package__ = "framemedic"
            exec(compile(r.stdout, "released smart.py", "exec"), m.__dict__)
            return m
    return None


class TestOtherVersions(DriveCase):
    """Rows the released version wrote, going back to it, and copies of both taking turns."""

    def setUp(self):
        super().setUp()
        self.old = released_smart()
        if self.old is None:
            self.skipTest("no released version here")
        self.old.run_tool = lambda *a, **k: self.pc.run_tool(*a, **k)
        self.old.now = lambda: self.t

    def old_check(self, admin=False, days=1.0):
        self.t += days * DAY
        self.pc.admin = admin
        return self.old.check_and_record(self.con, SMARTCTL)

    def old_paused(self):
        return any(r["status"] == "failing" for r in self.old.latest(self.con))

    def test_after_the_update_a_failing_disk_is_found_again(self):
        d, nv = Disk(5, "ZX10001A"), Disk(1, "ZX1NV001", kind="nvme")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d, nv)
        self.old_check(admin=True)
        self.old_check()                                       # (it keeps the failure, with a sentence of its own)
        self.assertTrue(self.paused())                         # before this version's first check, too
        self.check()
        self.assertEqual(len(self.rows()), 3)
        r = self.row(d)
        self.assertEqual((r["status"], r["disk"], r["kind"]), ("failing", "Disk 5", "failing"))
        self.assertIn("500 reallocated", r["detail"])
        self.assertNotIn("SMART reported", r["detail"])
        self.assertFalse(smart.can_forget(r))
        d.raw[5] = 0
        self.check()
        self.assertTrue(self.paused())
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_an_nvme_drive_listed_twice_before_is_one_disk_and_clears(self):
        nv = Disk(1, "ZX1NV001", kind="nvme", critical=4)
        self.pc = PC(nv)
        self.old_check()
        self.assertEqual(len(self.old.latest(self.con)), 2)
        self.check()
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(self.paused())
        nv.critical = 0
        self.check()
        self.assertEqual(len(self.rows()), 1)
        self.assertFalse(self.paused())

    def test_a_kept_sas_failure_clears_by_what_sas_disks_report(self):
        d = Disk(5, "ZX10001A", passed=False)

        def sas(j):
            for k in ("ata_smart_attributes", "ata_smart_self_test_log", "wwn"):
                j.pop(k)
            j.update(device={"name": "/dev/sdf", "type": "scsi", "protocol": "SCSI"}, scsi_grown_defect_list=0)
        d.patch = sas
        self.pc = PC(d)
        self.old_check(admin=True)
        d.passed = True
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_what_windows_found_before_the_update(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(d)
        self.old_check()
        d.health = 5
        self.check()
        self.assertTrue(self.paused())
        d.health = 0
        self.check()
        self.assertFalse(self.paused())

    def test_what_only_windows_had_found_isnt_taken_for_smarts(self):
        for kept in (0, 1, 2):                                     # (how often it was kept since)
            with self.subTest(kept=kept):
                self.con.execute("DELETE FROM drive_health")
                d = Disk(5, "ZX10001A", health=2)
                self.pc = PC(Disk(0, "ZX10009Z"), d)
                self.old_check(admin=True)
                for _ in range(kept):
                    self.old_check()
                self.assertTrue(self.paused())
                self.check()
                self.assertTrue(self.paused())
                d.health = 0
                self.check()
                self.assertFalse(self.paused(), self.row(d)["detail"])

    def test_an_answer_that_says_nothing_clears_nothing_after_the_update(self):
        d, w = Disk(5, "ZX10001A"), Disk(6, "ZX10006F", ops=[5])
        d.raw[5] = 500
        self.pc = PC(d, w)
        self.old_check(admin=True)
        self.assertEqual([r["status"] for r in self.old.latest(self.con)], ["failing", "failing"])
        d.raw, d.hours = {i: 0 for i in d.raw}, 0                  # (an answer of zeros)
        w.ops = []                                                 # (Windows doesn't say what state it's in)
        self.check(admin=True)
        self.assertEqual([self.row(x)["status"] for x in (d, w)], ["failing", "failing"])
        d.hours, w.ops = 20001, [2]
        self.check(admin=True)
        self.assertFalse(self.paused())

    def test_an_old_cable_error_is_only_a_note_after_the_update(self):
        d = Disk(5, "ZX10001A")
        d.raw[199] = 1
        self.pc = PC(d)
        self.old_check(admin=True)
        self.assertEqual(self.old.latest(self.con)[0]["status"], "warning")
        self.assertEqual(self.row(d)["status"], "healthy")
        for admin in (False, True, False):
            self.check(admin=admin)
            self.assertEqual(self.row(d)["status"], "healthy", admin)
        self.con.execute("DELETE FROM drive_health")
        self.old_check(admin=True)
        d.raw[199] = 40                                        # it rose since: that's news
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "warning")

    def test_an_old_temperature_isnt_kept_but_what_else_was_found_is(self):
        d, e = Disk(5, "ZX10001A", temp=60), Disk(6, "ZX10002B", temp=60)
        e.raw[5], e.raw[199] = 8, 3
        self.pc = PC(d, e)
        self.old_check(admin=True)
        self.check()
        self.assertEqual(self.row(d)["status"], "healthy")
        self.assertEqual(self.row(e)["status"], "warning")
        self.assertIn("8 reallocated sectors (read ", self.row(e)["detail"])
        self.assertNotIn("hot", self.row(e)["detail"])

    def test_what_kind_of_drive_a_row_from_before_is_about(self):
        pool = Disk(7, "", size=2 * TB, model="COVECUBE CoveFsDisk_____", bus=10, answer="unsupported")
        hot = Disk(5, "ZX10001A", counters={"temp": 60})
        self.pc = PC(Disk(0, "ZX10009Z"), hot, pool)
        self.pc.admin = True
        self.t += DAY
        self.old.check_and_record(self.con, "")                # (without smartctl)
        self.assertEqual({r["disk"]: r["status"] for r in self.old.latest(self.con)},
                         {"Disk 0": "healthy", "Disk 5": "warning", "Disk 7": "healthy"})
        self.assertEqual([(r["disk"], r["kind"], bool(r["state"]["virtual"])) for r in self.rows()],
                         [("Disk 0", "basic", False), ("Disk 5", "basic", False), ("Disk 7", "ok", True)])

    def test_what_both_had_found_before_the_update(self):
        """The released version put both in one row: Windows' failure, and SMART's reading after it."""
        d = Disk(5, "ZX10001A", health=2)
        d.raw[5] = 8
        self.pc = PC(d)
        self.old_check(admin=True)
        self.check()
        self.assertEqual(self.row(d)["status"], "failing")
        self.assertIn("8 reallocated sectors", self.row(d)["detail"])
        d.health = 0
        self.check()
        self.assertEqual(self.row(d)["status"], "warning")
        self.assertFalse(self.paused())

    def test_healthy_rows_from_before_leave_nothing_behind(self):
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(4, "ZX10004D"))
        self.old_check()
        self.pc.disks.pop()
        self.check()
        self.assertEqual([r["serial"] for r in self.rows()], ["ZX10009Z"])

    def test_a_failing_disk_that_left_before_the_update_can_be_forgotten(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.old_check(admin=True)
        self.pc.disks.remove(d)
        self.check()
        self.assertTrue(self.paused())
        self.assertEqual(self.row(d)["kind"], "missing")
        self.check()
        self.assertTrue(smart.forget(self.con, self.row(d)))
        self.check()
        self.assertFalse(self.paused())
        self.pc.disks.append(d)
        self.check()
        self.assertTrue(self.paused())
        self.assertEqual(len(self.rows()), 2)

    def test_going_back_keeps_the_pause(self):
        for kind in ("hdd", "nvme"):
            self.con.execute("DELETE FROM drive_health")
            d = Disk(5, "ZX10001A", kind=kind)
            if kind == "nvme":
                d.critical = 4
            else:
                d.raw[5] = 500
            self.pc = PC(Disk(0, "ZX10009Z"), d)
            self.check(admin=True)
            self.assertTrue(self.old_paused(), kind)
            if kind == "hdd":
                self.old_check()
                self.assertTrue(self.old_paused(), kind)       # it still keeps what SMART found
            d.critical = 0
            d.raw = {k: 0 for k in d.raw}
            self.old_check(admin=True)
            self.assertFalse(self.old_paused(), kind)          # and still sees when SMART reads it fine

    def test_going_back_after_forgetting_a_disk(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        self.pc.disks.remove(d)
        self.check()
        smart.forget(self.con, self.row(d))
        self.assertFalse(self.old_paused())
        self.old_check()
        self.assertFalse(self.old_paused())

    def test_an_older_copy_taking_turns_wipes_nothing(self):
        d = Disk(5, "ZX10001A")
        d.raw[197] = 150                                       # failing here, only a warning there
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        for admin in (False, True, False):
            self.old_check(admin=admin)
            self.assertTrue(self.paused(), admin)
            self.check()
            self.assertTrue(self.paused(), admin)
        self.assertEqual(len(self.rows()), 2)

    def test_an_older_copy_taking_turns_adds_no_rows(self):
        gone, nv = Disk(5, "ZX10001A"), Disk(1, "ZX1NV001", kind="nvme", critical=4)
        docked = Disk(6, "ZX10002B", dock=("DOCK0001", "5000ABC1DEADBEEF"), bus=7)
        gone.raw[5] = docked.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), gone, docked, nv)
        self.check(admin=True)
        self.pc.disks.remove(gone)
        self.check()
        for admin in (False, True, False, False):
            self.old_check(admin=admin)
            self.assertEqual(len(self.rows()), 4, admin)
            self.check()
            self.assertEqual(len(self.rows()), 4, admin)
            self.assertTrue(self.paused())
        self.assertTrue(smart.forget(self.con, self.row(gone)))        # (once is enough)
        self.assertEqual(len(self.rows()), 3)
        self.old_check()
        self.check()
        self.assertEqual(len(self.rows()), 3)

    def test_a_drive_smartctl_named_before_the_update_can_be_forgotten(self):
        """The released version saved an NVMe drive by smartctl's name for it. When it has been replaced, nothing that an
        ordinary check asks can tell that it's gone."""
        for checks in (1, 2):                                          # (the second one said it wasn't found)
            for smartctl in (SMARTCTL, ""):
                self.con.execute("DELETE FROM drive_health")
                old, new = Disk(1, "ZX1NV001", kind="nvme", critical=4), Disk(1, "ZX1NV005", kind="nvme")
                self.pc = PC(Disk(0, "ZX10009Z"), old)
                self.old_check(admin=True)
                self.assertIn("/dev/sdb", [r["disk"] for r in self.old.latest(self.con)])
                self.pc.disks[1] = new
                for _ in range(checks - 1):
                    self.old_check(admin=True)
                self.assertTrue(self.paused())
                for _ in range(3):
                    self.check(smartctl=smartctl)
                    self.assertEqual(len(self.rows()), 3)
                    r = self.row("ZX1NV001")
                    self.assertEqual(r["status"], "failing")
                    self.assertNotIn("Disk 1", r["disk"] + drives.title(r) + drives.why_paused([r]))
                    self.assertTrue(smart.can_forget(r))
                    self.assertIn("Forget this disk", drives.what_ends_it(r))
                self.assertTrue(smart.forget(self.con, self.row("ZX1NV001")))
                self.assertFalse(self.paused())
                self.check(smartctl=smartctl)
                self.assertFalse(self.paused())
                self.pc.disks[1] = old                                 # (it was only taken out for a while)
                self.check()
                self.assertTrue(self.paused())
                self.assertEqual(len([r for r in self.rows() if r["status"] == "failing"]), 1)

    def test_a_docked_disk_from_before_isnt_listed_twice(self):
        d = Disk(5, "ZX10001A", dock=("DOCK0001", "5000ABC1DEADBEEF"), bus=7)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.old_check(admin=True)
        for admin in (False, False, True, False):
            self.check(admin=admin)
            self.assertEqual([r["disk"] for r in self.rows()], ["Disk 0", "Disk 5"], admin)

    def test_what_windows_had_counted_stays_until_its_counted_again(self):
        d = Disk(5, "ZX10001A", answer="unsupported", counters={"temp": 40, "errors": 3, "hours": 900})
        self.pc = PC(d)
        self.old_check(admin=True)
        self.assertEqual(self.old.latest(self.con)[0]["status"], "warning")
        for _ in range(2):                                             # (these counters are for administrators only)
            self.check()
            self.assertEqual(self.row(d)["status"], "warning")
            self.assertIn("3 uncorrected read errors", self.row(d)["detail"])
        d.counters["errors"] = 0
        self.check(admin=True)
        self.assertEqual(self.row(d)["status"], "healthy")

    def test_a_failure_an_older_copy_finds_stays_with_its_drive(self):
        """Neither drive shows an id: only their place tells them apart."""
        a, b = (Disk(5 + i, f"ZX1000{i}A", dock=("", ""), bus=7) for i in (0, 1))
        self.pc = PC(Disk(0, "ZX10009Z"), a, b)
        self.check()
        b.health = 2
        self.old_check()
        self.pc.disks.remove(b)
        for _ in range(2):
            self.check()
            self.assertTrue(self.paused())
            self.assertEqual([r["disk"] for r in self.rows()], ["Disk 6 (not connected)", "Disk 0", "Disk 5"])
        self.con.execute("DELETE FROM drive_health")
        b.health = 0
        self.pc = PC(Disk(0, "ZX10009Z"), a)
        self.check()
        a.health, a.number = 2, 6                                  # (it gets another number, and fails)
        self.old_check()
        a.health, a.number = 0, 5
        self.check()
        self.assertTrue(self.paused())

    def test_a_failure_an_older_copy_finds_counts_here(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        d.raw[5] = 500
        self.old_check(admin=True)
        self.assertTrue(self.paused())
        self.check()
        self.assertTrue(self.paused())
        self.assertEqual(len(self.rows()), 2)
        d.raw[5] = 0
        self.check(admin=True)
        self.assertFalse(self.paused())


class TestWhatsShown(DriveCase):
    def test_how_much_was_checked(self):
        d, nv = Disk(5, "ZX10001A"), Disk(1, "ZX1NV001", kind="nvme")
        pool = Disk(7, "", size=2 * TB, model="COVECUBE CoveFsDisk", bus=10, answer="unsupported",
                    dock=("", "{0c1d2e3f-0000-4000-8000-00aa00bb00cc}"))
        odd = Disk(8, "ZX10008H", health=5)
        self.pc = PC(d, nv, pool, odd)
        self.check()
        self.assertEqual([self.row(x)["kind"] for x in (d, nv, odd)], ["basic", "ok", "unknown"])
        self.assertEqual([r["kind"] for r in self.rows() if "COVECUBE" in r["model"]], ["ok"])
        self.assertEqual({r["status"] for r in self.rows()}, {"healthy", "unknown"})      # (the old words)
        self.check(admin=True)
        self.assertEqual(self.row(d)["kind"], "ok")
        self.check(days=20)
        self.assertEqual(self.row(d)["kind"], "ok")
        self.check(days=20)
        self.assertEqual(self.row(d)["kind"], "basic")                                    # too long ago to say

    def test_the_worst_first_then_by_number(self):
        disks = [Disk(n, f"ZX1000{n}") for n in (0, 2, 3, 10)]
        disks[2].raw[5] = 8
        disks[3].raw[5] = 500
        self.pc = PC(*disks)
        self.check(admin=True)
        self.assertEqual([r["disk"] for r in self.rows()], ["Disk 10", "Disk 3", "Disk 0", "Disk 2"])

    def test_an_old_reading_says_when_and_old_temperatures_arent_shown(self):
        d = Disk(5, "ZX10001A", temp=34)
        d.raw[5] = 8
        self.pc = PC(d)
        self.check(admin=True)
        self.assertIn("34 C", self.row(d)["detail"])
        self.assertNotIn("read ", self.row(d)["detail"])
        self.check()
        self.assertNotIn("34 C", self.row(d)["detail"])
        self.assertIn("read ", self.row(d)["detail"])

    def test_a_database_from_elsewhere_brings_no_drives(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 500
        self.pc = PC(d)
        self.check(admin=True)
        here = os.path.join(self.dir, "here.sqlite")
        con = store.connect(here)
        self.addCleanup(con.close)
        store.import_database(con, os.path.join(self.dir, "t.sqlite"))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM drive_health").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

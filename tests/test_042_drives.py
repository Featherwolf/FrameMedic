"""0.4.2: drive health. A failure goes away only when the same source reads the same value again from the same
drive; every drive is shown once, by what it is; and what's shown says how much was really checked."""
import json
import os
import random
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakepc import DAY, PC, SMARTCTL, TB, Disk, DriveCase, test_entry as entry  # noqa: E402

from framemedic import drives, engine, notify, smart, store  # noqa: E402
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
                shown = {d.windows_view(False)["serial"]: d.serial for d in disks}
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

    def test_a_disk_reached_by_two_paths_is_one_disk(self):
        d, again = Disk(3, "ZX10001A"), Disk(30, "ZX10001A", path="/dev/csmi0,3", windows=False)
        again.raw[5] = 500                                           # (read a moment later)
        self.pc = PC(d, again)
        self.check(admin=True)
        self.assertEqual([r["disk"] for r in self.rows()], ["Disk 3"])
        self.assertTrue(self.paused())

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

    def test_a_disk_thats_there_cant_be_forgotten_after_an_ordinary_check(self):
        d = self.failing_disk()
        self.check()
        self.assertFalse(smart.can_forget(self.row(d)))
        self.assertFalse(smart.forget(self.con, self.row(d)))
        self.assertTrue(self.paused())
        d.answer = "timeout"                                              # it didn't answer: no sign it's fine
        self.check(admin=True)
        self.assertFalse(smart.can_forget(self.row(d)))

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
        self.assertEqual(drives.summary(self.row(d)), "No problems")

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
        self.assertIn("as administrator", drives.what_ends_it(self.row(d)))
        self.assertNotIn("Tools", drives.what_ends_it(self.row(d)))
        self.assertIn("Settings > App > Tools", drives.what_ends_it(self.row(d), smartctl=False))
        d.answer = "unsupported"
        self.check(admin=True)
        self.assertIn("Forget this finding", drives.what_ends_it(self.row(d)))
        self.pc.disks.remove(d)
        self.check()
        self.assertEqual(drives.what_ends_it(self.row(d)), "If it's gone for good, choose Forget this disk.")
        self.assertEqual([do for _said, do, _lv in drives.findings(self.row(d))], [""])        # (nothing to copy)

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
        self.assertIn("extended) self-test that passes ends this", drives.what_ends_it(self.row(test)))
        test.raw[5] = 500                                         # (a passed test wouldn't end this one)
        self.check(admin=True)
        self.assertEqual(drives.what_ends_it(self.row(test)), drives.REPLACE)

    def test_a_status_has_words_and_a_colour(self):
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(5, "ZX10001A", health=2))
        self.check()
        self.assertEqual([drives.look(r) for r in self.rows()],
                         [("Failing", "corrupt"), ("Basic check only", "pending")])
        self.pc.disks.pop()
        self.check()
        self.assertEqual(drives.look(self.rows()[0]), ("Not connected", "corrupt"))        # (it still pauses)
        self.assertEqual(drives.counts(self.rows()), [("Not connected", "corrupt", 1), ("Basic check only", "pending", 1)])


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
        with mock.patch.object(notify, "send", side_effect=lambda s, title, text: told.append(text) or []):
            for there in (True, True, False, False, False):
                self.pc.disks = [x for x in self.pc.disks if there or x is not d]
                ctx.fresh_disks = self.check(admin=there)
                engine.notify_run(self.con, ctx, {}, self.t)
        self.assertEqual(len(told), 3)
        self.assertIn("1 drive reports failing", told[0])
        self.assertIn("isn't connected any more", told[2])
        self.assertNotIn("reports failing", told[2])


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

"""0.4.2: the scan panel's stage is the one the run is actually in, and quarantined originals are deleted on the
first Auto-replace scan after their quarantine period (or say why they're kept)."""
import json
import os
import shutil
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, engine, live, paths, proc, settings, smart, store  # noqa: E402
from framemedic.gui import page_replacements, run_panel  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402

DAY = 86400


class TestStagePlan(unittest.TestCase):
    def test_runs_that_only_check_new_files_have_no_separate_new_files_stage(self):
        self.assertEqual(live.plan(None, "report", scoped=True), ["prep", "quick", "deep", "sums", "finish"])
        self.assertEqual(live.plan(None, "replace", sums=False, scoped=True), ["prep", "quick", "deep", "replace"])
        self.assertEqual(live.plan(None, "report"), ["prep", "new", "quick", "deep", "sums", "finish"])


class TestCheckStage(_HomeCase):
    def _live(self, stages):
        return live.Live(run_id=1, by="window", kind="full", sample=None, mode="report", until=None, until_kind=None,
                         stages=stages, stats={}, beat=False)

    def test_new_files_checks_in_a_full_scan_say_which_check(self):
        lv = self._live(live.plan(None, "report"))
        for task, sub in (("probe", "quick checks"), ("deep", "deep checks"), ("hash", "checksums")):
            lv.check_stage(task, True)
            self.assertEqual((lv.d["stage"], lv.d["substage"]), ("new", sub))
        lv.check_stage("verify", False)
        self.assertEqual((lv.d["stage"], lv.d["substage"]), ("sums", ""))

    def test_a_scoped_run_shows_the_check_itself(self):
        lv = self._live(live.plan(None, "report", scoped=True))
        lv.check_stage("hash", True)
        self.assertEqual((lv.d["stage"], lv.d["substage"]), ("sums", ""))
        lv.check_stage("deep", True)
        self.assertEqual(lv.d["stage"], "deep")

    def test_the_panel_names_the_check_in_the_stage_strip_and_overall_line(self):
        t = time.time()
        snap = {"state": "running", "by": "window", "kind": "full", "mode": "report", "started": t - 60,
                "updated": t, "stages": live.plan(None, "report"), "stage": "new", "substage": "checksums",
                "step": {"label": "Checksums (new files)", "done": 1, "total": 4, "since": t - 30}, "counts": {}}
        v = run_panel.describe(snap, now=t)
        self.assertIn(("New and flagged files: checksums", "now"), v["stages"])
        self.assertIn(("Checksums", "todo"), v["stages"])
        self.assertIn("(New and flagged files: checksums)", v["overall_text"])


def _fake_fp(path, chunk=4 * 1024 * 1024, background=True):
    return {"hash": "ab" * 32, "zeros": [], "size": os.path.getsize(path)}


class TestStagesSeenInRealRuns(_HomeCase):
    """What the live file says while a run checks new files: never a stage the run isn't in."""

    def setUp(self):
        super().setUp()
        recent = time.time() - 2 * DAY                # new, and past the minimum age
        for p in self.files[:2]:
            os.utime(p, (recent, recent))
        checks.probe = fake_probe
        self._fp = checks.fingerprint
        checks.fingerprint = _fake_fp
        self.addCleanup(setattr, checks, "fingerprint", self._fp)
        self._deep = checks.deep_check
        checks.deep_check = lambda *a, **k: {"status": "ok", "detail": "", "errors": 0}   # (so checksums follow)
        self.addCleanup(setattr, checks, "deep_check", self._deep)
        self.seen = []
        real = live.Live.step

        def step(lv, label, *a, **k):
            self.seen.append((lv.d["stage"], lv.d.get("substage", ""), label))
            return real(lv, label, *a, **k)
        p = mock.patch.object(live.Live, "step", step)
        p.start()
        self.addCleanup(p.stop)

    def _run(self, only):
        s = settings.load()
        s["smart"]["enabled"] = False
        settings.save(s)
        with mock.patch.object(engine, "sync_plex", return_value=0), \
                mock.patch.object(engine, "sync_runtimes", return_value=0), \
                mock.patch.object(smart, "check_and_record", return_value=([], True)):
            return engine.run(engine.Context(settings.load()), respect_hours=False, only=only)

    def _check_steps(self):
        return [(st, sub, label) for st, sub, label in self.seen if label.startswith(("Quick", "Deep", "Checksums"))]

    def test_new_files_only(self):
        self._run("newfiles")
        steps = self._check_steps()
        self.assertIn("Checksums (new files)", [s[2] for s in steps])
        want = {"Quick check (new files)": "quick", "Deep check (new files)": "deep", "Checksums (new files)": "sums"}
        for st, sub, label in steps:
            self.assertEqual((st, sub), (want[label], ""), label)

    def test_full_scan(self):
        self._run("full")
        steps = self._check_steps()
        want = {"Quick check (new files)": ("new", "quick checks"), "Deep check (new files)": ("new", "deep checks"),
                "Checksums (new files)": ("new", "checksums"), "Quick check": ("quick", ""),
                "Deep check": ("deep", ""), "Checksums": ("sums", "")}
        self.assertIn("Checksums (new files)", [s[2] for s in steps])
        for st, sub, label in steps:
            self.assertEqual((st, sub), want[label], label)

    def test_new_downloads(self):
        ctx = engine.Context(settings.load())
        with mock.patch.object(engine, "sync_runtimes", return_value=0):
            engine.run_new_imports(ctx, self.files[:2])
        steps = self._check_steps()
        self.assertIn("Checksums (new files)", [s[2] for s in steps])
        for st, sub, label in steps:
            self.assertNotEqual(st, "new", label)
            self.assertEqual(sub, "", label)


class TestDeletionTiming(_Rules):
    """A quarantined original is deleted by the first Auto-replace scan once its quarantine period (counted from
    when the new copy passed its check) is over: not a minute before."""

    def _verified(self, days=5):
        self.ctx.cfg["replace"]["quarantine_days"] = days
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        self.arr.listed = new
        engine.follow_up_actions(self.con, self.ctx)                 # arrived
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (key_of(new), new, self.lib, 2000, time.time(),
                                                                 time.time() + 1))
        _testenv.mark_checked_here(self.con)
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)                 # its check counts: verified
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertEqual(a["status"], "verified")
        self.assertTrue(a["quarantine_qid"])
        return a

    def _verified_ago(self, secs):
        self.con.execute("UPDATE actions SET verified_at=?", (time.time() - secs,))
        self.con.commit()

    def _row(self):
        return self.con.execute("SELECT * FROM actions").fetchone()

    def test_kept_until_the_period_is_over_then_deleted(self):
        a = self._verified(days=5)
        self._verified_ago(5 * DAY - 120)                            # two minutes to go
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.assertIsNone(self._row()["wait_kind"])                  # (in its period: nothing to explain)
        self._verified_ago(5 * DAY + 60)                             # a minute past
        out = engine.follow_up_actions(self.con, self.ctx)
        self.assertEqual(out["purged"], 1)
        self.assertFalse(os.path.exists(a["quarantine_path"]))
        self.assertEqual(self._row()["status"], "purged")
        with open(os.path.join(paths.log_dir(), "deletions.log"), encoding="utf-8") as fh:
            self.assertIn("kept 5 days after that", fh.read())

    def test_the_period_is_the_setting(self):
        a = self._verified(days=14)
        self._verified_ago(6 * DAY)
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.ctx.cfg["replace"]["quarantine_days"] = 5               # shortened: due now
        engine.follow_up_actions(self.con, self.ctx)
        self.assertFalse(os.path.exists(a["quarantine_path"]))

    def test_never_by_report_only_or_new_downloads_runs(self):
        a = self._verified()
        self._verified_ago(30 * DAY)
        engine.follow_up_actions(self.con, self.ctx, purge=False, deletions_considered=False)   # Report only
        engine.follow_up_actions(self.con, self.ctx, purge=False)                              # new downloads
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_one_from_an_earlier_version_is_kept_and_says_why(self):
        a = self._verified()
        self.con.execute("UPDATE actions SET quarantine_qid=NULL")   # (moved before 0.2.0 recorded which file)
        self._verified_ago(30 * DAY)
        with self.assertLogs(engine.log, "INFO") as logs:
            engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        r = self._row()
        self.assertEqual((r["status"], r["wait_kind"], r["wait_reason"]), ("verified", "kept", engine.LEGACY_KEPT))
        self.assertTrue(any("Ready to delete" in m for m in logs.output))
        # Ready to delete still removes it
        res = engine.request_deletion(self.con, self.ctx, [r["id"]], seen={r["id"]: quick_id(r["quarantine_path"])})
        self.assertEqual(res["deleted"], 1)
        self.assertFalse(os.path.exists(a["quarantine_path"]))

    def test_one_that_cant_be_found_says_so(self):
        a = self._verified()
        self._verified_ago(30 * DAY)
        moved = a["quarantine_path"] + ".away"
        os.rename(a["quarantine_path"], moved)                       # (as if its drive were offline)
        engine.follow_up_actions(self.con, self.ctx)
        r = self._row()
        self.assertEqual((r["status"], r["wait_kind"]), ("verified", "kept"))
        self.assertIn("can't be found", r["wait_reason"])
        os.rename(moved, a["quarantine_path"])                       # back: deleted at the next scan
        engine.follow_up_actions(self.con, self.ctx)
        self.assertFalse(os.path.exists(a["quarantine_path"]))
        self.assertEqual(self._row()["status"], "purged")

    def _restore_during_a_scan(self, con, a):
        with mock.patch.object(engine, "RunLock", side_effect=engine.SetupError("a scan is going")), \
                self.assertRaisesRegex(ValueError, "once the run has finished"):
            engine.restore_action(con, self.ctx, a["id"])

    def test_one_you_asked_to_restore_is_kept(self):
        """That had to wait for the scan that was going, which would have deleted it."""
        a = self._verified()
        self._verified_ago(30 * DAY)
        self.con.execute("UPDATE actions SET wait_kind='confirm', wait_reason='x', wait_since=1")
        self._restore_during_a_scan(self.con, a)
        self.assertEqual(engine.follow_up_actions(self.con, self.ctx)["purged"], 0)
        self.assertIsNone(self._row()["wait_kind"])                  # (nothing waits for Sonarr/Radarr any more)
        self.assertEqual((self._row()["status"], os.path.exists(a["quarantine_path"])), ("verified", True))
        self.assertIn("you asked to restore it", engine.deletion_outlook(self._row(), self.ctx.cfg))
        with mock.patch.object(engine, "RunLock", side_effect=engine.SetupError("a scan is going")):
            engine.request_deletion(self.con, self.ctx, [a["id"]], risky_ok=[a["id"]])
        engine.withdraw_deletion(self.con, [a["id"]])                # Ready to delete, and then a no: still kept
        self.assertEqual(engine.follow_up_actions(self.con, self.ctx)["purged"], 0)
        self.assertEqual(engine.request_deletion(self.con, self.ctx, [a["id"]], risky_ok=[a["id"]])["deleted"], 1)

    def test_a_restore_at_the_last_moment(self):
        a = self._verified()
        self._verified_ago(30 * DAY)
        con, real = store.connect(), engine._quarantine_unchanged
        self.addCleanup(con.close)

        def unchanged(*x, **k):
            self._restore_during_a_scan(con, a)
            return real(*x, **k)
        with mock.patch.object(engine, "_quarantine_unchanged", unchanged):
            self.assertEqual(engine.follow_up_actions(self.con, self.ctx)["purged"], 0)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.ctx.arrs = {}
        engine.restore_action(self.con, self.ctx, a["id"])
        self.assertTrue(os.path.exists(a["path"]))



class _Followed(_Rules):
    """A replacement started by FrameMedic, then whatever file Sonarr/Radarr ends up with."""

    def setUp(self):
        super().setUp()
        self.ctx.cfg["replace"]["quarantine_days"] = 5
        self.confirm(CORRUPT)
        self.plan()
        self.a = self.con.execute("SELECT * FROM actions").fetchone()

    def _file(self, name, data=b"y" * 2000):
        p = os.path.join(os.path.dirname(self.a["path"]), name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def _checked_ok(self, p):
        """A deep check of `p` made here, after its arrival, that passed."""
        self.con.execute("DELETE FROM files WHERE pkey=?", (key_of(p),))
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (key_of(p), p, self.lib, os.path.getsize(p),
                                                                 os.path.getmtime(p), time.time() + 1))
        _testenv.mark_checked_here(self.con)
        self.con.commit()

    def _row(self):
        return self.con.execute("SELECT * FROM actions WHERE id=?", (self.a["id"],)).fetchone()

    def _follow(self, **kw):
        return engine.follow_up_actions(self.con, self.ctx, **kw)


class TestAReplacementYouPickedYourself(_Followed):
    def test_one_that_arrives_after_the_timeout_is_still_followed(self):
        self.con.execute("UPDATE actions SET created=0")              # long past the timeout
        self.con.commit()
        self._follow()
        self.assertEqual(self._row()["status"], "needs_attention")
        new = self._file("Show - picked.mkv")                       # you grab one yourself, days later
        self.arr.listed = new
        self._follow()
        r = self._row()
        self.assertEqual((r["status"], r["new_path"]), ("replaced", new))
        self.assertIn("after the timeout", r["note"])
        self._checked_ok(new)
        self._follow()
        self.assertEqual(self._row()["status"], "verified")

    def test_a_swap_before_its_check_is_followed(self):
        first = self._file("Show - first.mkv")
        self.arr.listed = first
        self._follow()
        self.assertEqual(self._row()["new_path"], first)
        os.remove(first)                                              # the wrong thing: you pick another
        second = self._file("Show - second.mkv")
        self.arr.listed = second
        self._follow()
        r = self._row()
        self.assertEqual((r["status"], r["new_path"]), ("replaced", second))
        self.assertIn("different file", r["note"])
        self._checked_ok(second)
        self._follow()
        self.assertEqual(self._row()["status"], "verified")

    def test_a_swap_after_a_failed_check_is_followed(self):
        first = self._file("Show - first.mkv")
        self.arr.listed = first
        self._follow()
        self.con.execute("UPDATE actions SET status='needs_attention' WHERE id=?", (self.a["id"],))   # failed too
        self.con.commit()
        second = self._file("Show - second.mkv")
        self.arr.listed = second
        self._follow()
        self.assertEqual((self._row()["status"], self._row()["new_path"]), ("replaced", second))

    def test_a_swap_after_it_passed_restarts_the_period_and_keeps_the_original(self):
        first = self._file("Show - first.mkv")
        self.arr.listed = first
        self._follow()
        self._checked_ok(first)
        self._follow()
        self.assertEqual(self._row()["status"], "verified")
        self.con.execute("UPDATE actions SET verified_at=?", (time.time() - 30 * DAY,))   # due long ago
        self.con.commit()
        second = self._file("Show - second.mkv", b"z" * 3000)        # you swapped it for another release
        self.arr.listed = second
        self._follow()
        r = self._row()
        self.assertEqual((r["status"], r["new_path"], r["verified_at"]), ("replaced", second, None))
        self.assertTrue(os.path.exists(self.a["quarantine_path"]))  # never deleted on the first file's check
        self._checked_ok(second)
        self._follow()
        r = self._row()
        self.assertEqual(r["status"], "verified")
        self.assertGreater(r["verified_at"], time.time() - 60)       # the period starts again
        self._follow()
        self.assertTrue(os.path.exists(self.a["quarantine_path"]))

    def test_the_same_file_in_other_letter_case_isnt_a_swap(self):
        first = self._file("Show - first.mkv")
        self.arr.listed = first
        self._follow()
        self.arr.listed = first.upper()
        self._follow()
        self.assertEqual(self._row()["new_path"], first)

    def test_a_file_outside_your_library_isnt_followed(self):
        first = self._file("Show - first.mkv")
        self.arr.listed = first
        self._follow()
        self.arr.listed = r"Z:\\elsewhere\\Show.mkv"
        self._follow()
        self.assertEqual(self._row()["new_path"], first)


class TestKeptReasons(_Followed):
    def _due(self):
        first = self._file("Show - first.mkv")
        self.arr.listed = first
        self._follow()
        self._checked_ok(first)
        self._follow()
        self.con.execute("UPDATE actions SET verified_at=?", (time.time() - 30 * DAY,))
        self.con.commit()

    def test_a_kept_reason_stays_with_its_time_over_several_scans(self):
        self._due()
        q = self.a["quarantine_path"]
        os.rename(q, q + ".away")
        seen = []
        for _ in range(3):
            self._follow()
            r = self._row()
            seen.append((r["wait_kind"], r["wait_since"]))
        self.assertEqual([k for k, _t in seen], ["kept"] * 3)
        self.assertEqual(len({t for _k, t in seen}), 1)               # its time isn't reset each scan
        os.rename(q + ".away", q)
        self._follow()
        self.assertEqual(self._row()["status"], "purged")

    def test_an_earlier_versions_original_still_follows_its_replacement(self):
        self._due()
        self.con.execute("UPDATE actions SET quarantine_qid=NULL")
        self.con.commit()
        os.remove(self._row()["new_path"])                            # the replacement is gone
        self.con.execute("DELETE FROM files WHERE pkey=?", (key_of(self._row()["new_path"]),))
        self.con.commit()
        self.arr.listed = None
        self._follow()
        r = self._row()
        self.assertEqual(r["status"], "needs_attention")
        self.assertTrue(os.path.exists(self.a["quarantine_path"]))


class TestDeletionOutlook(unittest.TestCase):
    CFG = {"mode": "replace", "replace": {"quarantine_days": 5}}

    def _a(self, **kw):
        a = {"status": "verified", "delete_requested": None, "imported": None, "item_ids": "[1]",
             "quarantine_qid": "q", "verified_at": 1000.0, "wait_kind": None, "wait_reason": None}
        a.update(kw)
        return a

    def _say(self, at, cfg=None, brake=False, **kw):
        return engine.deletion_outlook(self._a(**kw), cfg or self.CFG, at=at, brake=brake)

    def test_counts_down_then_is_due(self):
        self.assertTrue(self._say(1000 + 2 * DAY).startswith("In 3 days ("))
        self.assertTrue(self._say(1000 + 5 * DAY - 3 * 3600).startswith("In 3 hours ("))
        self.assertTrue(self._say(1000 + 5 * DAY - 600).startswith("In 10 minutes ("))
        self.assertTrue(self._say(1000 + 6 * DAY).startswith("Now: at the next Auto-replace scan"))

    def test_says_why_not(self):
        t = 1000 + 9 * DAY
        self.assertIn("Report only", self._say(t, cfg={"mode": "report", "replace": {"quarantine_days": 5}}))
        self.assertIn("safety brake", self._say(t, brake=True))
        self.assertIn("before 0.2.0", self._say(t, quarantine_qid=None))
        self.assertIn("several episodes", self._say(t, item_ids="[1, 2]"))
        self.assertIn("no Sonarr/Radarr", self._say(t, status="held"))
        self.assertIn("imported", self._say(t, imported=1))
        self.assertIn("Ready to delete", self._say(t, delete_requested=5.0))
        self.assertEqual(self._say(t, wait_kind="kept", wait_reason="Kept for now: x."), "Kept for now: x")
        self.assertIn("after its replacement downloads", self._say(t, status="pending", verified_at=None))
        self.assertIn("5 days after the new copy passes", self._say(t, status="replaced", verified_at=None))
        self.assertIn("attention", self._say(t, status="needs_attention"))

    def test_the_replacements_page_has_the_column(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        from framemedic.gui import page_replacements
        self.assertEqual(page_replacements.Q_COLS[4], "Deleted")
        self.assertTrue(QApplication)


class TestNewDownloadsNeverGoBack(TestStagesSeenInRealRuns):
    def test_an_old_known_file_in_a_new_downloads_run(self):
        self._run("full")                                             # everything checked: files[5] is old
        self.seen.clear()
        con = engine.store.connect()
        con.execute("UPDATE files SET probe_status=NULL, deep_status=NULL WHERE pkey=?", (key_of(self.files[5]),))
        con.commit()
        con.close()
        ctx = engine.Context(settings.load())
        recent = time.time() - 2 * DAY
        os.utime(self.files[0], (recent, recent - 5))                # (a new one too)
        with mock.patch.object(engine, "sync_runtimes", return_value=0):
            engine.run_new_imports(ctx, [self.files[0], self.files[5]])
        order = ["prep", "quick", "deep", "sums", "finish"]
        idx = [order.index(st) for st, _sub, _l in self._check_steps()]
        self.assertTrue(idx)
        self.assertEqual(idx, sorted(idx))



class TestReviewRound2(_Followed):
    def _verified(self, name="Show - first.mkv"):
        first = self._file(name)
        self.arr.listed = first
        self._follow()
        self._checked_ok(first)
        self._follow()
        self.assertEqual(self._row()["status"], "verified")
        return first

    def test_a_check_made_before_the_swap_doesnt_count(self):
        self._verified()
        second = self._file("Show - second.mkv", b"z" * 3000)
        self._checked_ok(second)                                     # checked before Sonarr/Radarr took it
        self.arr.listed = second
        self._follow()
        self._follow()
        self.assertEqual((self._row()["status"], self._row()["new_path"]), ("replaced", second))

    def test_the_note_says_it_once_however_often_its_swapped(self):
        first = self._verified()
        second = self._file("Show - second.mkv", b"z" * 3000)
        for p in (second, first, second):
            self.arr.listed = p
            self._follow()
        self.assertEqual(self._row()["note"].count(engine.SWAPPED_NOTE), 1)

    def test_an_original_from_before_0_2_isnt_sent_round_again(self):
        self._verified()
        self.con.execute("UPDATE actions SET quarantine_qid=NULL, verified_size=NULL, verified_at=?",
                         (time.time() - 30 * DAY,))                  # (as before 0.2.0 recorded these)
        self.con.commit()
        for _ in range(2):
            self._follow()
        r = self._row()
        self.assertEqual((r["status"], r["wait_reason"]), ("verified", engine.LEGACY_KEPT))
        self.assertTrue(os.path.exists(self.a["quarantine_path"]))

    def test_the_quarantined_original_is_never_taken_for_its_replacement(self):
        self.assertTrue(engine._in_quarantine(self.ctx, self._row(), self.a["quarantine_path"]))
        name = self.ctx.cfg["replace"]["quarantine_dirname"]
        self.assertTrue(engine._in_quarantine(self.ctx, self._row(), os.path.join(self.lib, name, "Show.mkv")))
        self.assertFalse(engine._in_quarantine(self.ctx, self._row(), os.path.join(self.lib, "Show", "x.mkv")))
        self.con.execute("UPDATE actions SET created=0")
        self.con.commit()
        self._follow()                                               # timed out
        self.arr.listed = self.a["quarantine_path"]
        self._follow()
        self.assertEqual(self._row()["status"], "needs_attention")


class _Down:
    """A Sonarr that doesn't answer."""
    name = "Sonarr"

    def __init__(self):
        self.calls = 0

    def current_file(self, parent_id, ids):
        self.calls += 1
        raise engine.ApiError("timed out")


class TestAServerThatsDownIsAskedOnce(_Rules):
    def test_once_per_follow_up(self):
        self.confirm(CORRUPT)
        self.plan(limit=3)
        n = self.con.execute("SELECT COUNT(*) FROM actions").fetchone()[0]
        self.assertGreaterEqual(n, 2)
        self.con.execute("UPDATE actions SET status='verified', new_path=path||'.new', verified_at=?",
                         (time.time(),))
        self.con.commit()
        down = _Down()
        self.ctx.arrs = {"c1": down}
        engine.follow_up_actions(self.con, self.ctx)
        self.assertEqual(down.calls, 1)


class TestOutlookRound2(TestDeletionOutlook):
    def test_more_reasons(self):
        t = 1000 + 9 * DAY
        self.assertIn("before 0.2.0", self._say(t, status="replaced", quarantine_qid=None))
        self.assertIn("timed out", self._say(t, status="needs_attention", stage="searched", new_path=None))
        self.assertIn("drive reports failing", engine.deletion_outlook(self._a(), self.CFG, at=t, failing=True))
        self.assertIn("last check", self._say(t))



class _NotFoundThenFine:
    """A Sonarr where one show was removed (404) and the others answer."""
    name = "Sonarr"

    def __init__(self, bad_parent):
        self.bad, self.calls = bad_parent, []

    def current_file(self, parent_id, ids):
        self.calls.append(parent_id)
        if parent_id == self.bad:
            raise engine.ApiError("not found", status=404)
        return None


class TestReviewRound3(_Rules):
    def test_a_removed_show_doesnt_stop_the_others_being_asked(self):
        self.confirm(CORRUPT)
        self.plan(limit=3)
        rows = self.con.execute("SELECT id, parent_id FROM actions ORDER BY id").fetchall()
        self.assertGreaterEqual(len(rows), 2)
        self.con.execute("UPDATE actions SET parent_id=id")
        self.con.commit()
        arr = _NotFoundThenFine(bad_parent=rows[0]["id"])
        self.ctx.arrs = {"c1": arr}
        engine.follow_up_actions(self.con, self.ctx)
        self.assertEqual(sorted(set(arr.calls)), sorted(r["id"] for r in rows))

    def test_a_quarantine_folder_named_like_a_library_doesnt_hide_it(self):
        a = self.con.execute("SELECT * FROM actions").fetchone() if self.con.execute(
            "SELECT COUNT(*) FROM actions").fetchone()[0] else {"quarantine_path": None}
        self.ctx.cfg["replace"]["quarantine_location"] = "folder"
        self.ctx.cfg["replace"]["quarantine_folder"] = self.lib.rstrip("\\/")[:-2]   # a prefix of the library
        inside = os.path.join(self.lib, "Show", "x.mkv")
        self.assertFalse(engine._in_quarantine(self.ctx, a, inside))
        self.ctx.cfg["replace"]["quarantine_folder"] = os.path.join(self.lib, "q")
        self.assertTrue(engine._in_quarantine(self.ctx, a, os.path.join(self.lib, "q", "x.mkv")))


class TestAFollowedCopyIsCheckedInTheSameScan(TestStagesSeenInRealRuns):
    """The new copy is an old, known file that passed a check before Sonarr/Radarr was seen to have it."""

    test_new_files_only = test_full_scan = test_new_downloads = None

    def setUp(self):
        super().setUp()
        s = settings.load()
        s["mode"] = "report"
        settings.save(s)
        self.old = self.files[-1]
        long_ago = time.time() - 60 * DAY
        os.utime(self.old, (long_ago, long_ago))
        self._run("full")                                   # every file has passed
        con = engine.store.connect()
        self.addCleanup(con.close)
        self.con = con
        con.execute("INSERT INTO actions(pkey, path, service, status, stage, new_path, created, updated) "
                    "VALUES('x','x','svc','replaced','searched',?,?,?)", (self.old, time.time(), time.time()))
        con.commit()
        self.a = con.execute("SELECT * FROM actions").fetchone()
        engine._arrive(con, self.a, self.old, engine.SWAPPED_NOTE)
        con.commit()

    def _f(self, p=None):
        return self.con.execute("SELECT * FROM files WHERE pkey=?", (key_of(p or self.old),)).fetchone()

    def _passes(self, only):
        before = self._f()["local_deep_seq"]
        self._run(only)
        r = self._f()
        self.assertEqual((r["queued"], r["verdict"], r["deep_status"]), (None, "ok", "ok"))
        self.assertGreater(r["local_deep_seq"], before)
        self.assertGreater(r["local_deep_seq"], self.con.execute("SELECT arrival_seq FROM actions").fetchone()[0])
        self.assertTrue(r["hash"])                          # and a checksum of its own
        engine.follow_up_actions(self.con, engine.Context(settings.load()), purge=False)
        # its check now counts: only Sonarr/Radarr (none in this test) is left to confirm it
        self.assertEqual(self.con.execute("SELECT wait_kind FROM actions").fetchone()[0], "confirm")

    def test_by_new_files_only(self):
        self._passes("newfiles")

    def test_by_a_full_scan_that_only_notices_it_after_starting(self):
        self.con.execute("UPDATE files SET queued=NULL")    # the follow-up in the scan queues it
        self.con.commit()
        self._passes("full")

    def test_new_files_only_still_leaves_other_rechecks(self):
        other = self.files[-2]
        os.utime(other, (time.time() - 60 * DAY,) * 2)
        self._run("full")
        for state in ("recheck", "rechecking"):             # (rechecking: left by an interrupted scan)
            engine.store.reset_checks(self.con, "pkey=?", (key_of(other),))
            self.con.execute("UPDATE files SET queued=? WHERE pkey=?", (state, key_of(other)))
            self.con.commit()
            self._run("newfiles")
            self.assertEqual((self._f(other)["queued"], self._f(other)["probe_status"]), (state, None))

    def test_a_sample_scan_never_wipes_its_results(self):
        with mock.patch.object(engine.random, "sample", return_value=[key_of(self.files[0])]), \
                mock.patch.object(smart, "check_and_record", return_value=([], True)):
            engine.run(engine.Context(settings.load()), respect_hours=False, only="newfiles", sample=1)
        self.assertEqual((self._f()["queued"], self._f()["verdict"]), ("recheck", "ok"))

    def test_one_still_being_written_waits(self):
        self.con.execute("UPDATE files SET changed_at=? WHERE pkey=?", (time.time(), key_of(self.old)))
        self.con.commit()
        self.assertEqual(engine.start_followed_rechecks(self.con, engine.Context(settings.load())), 0)
        self.assertEqual(self._f()["queued"], "recheck")


class TestNothingWaitsSilently(_Followed):
    """Every replacement that isn't getting on says why, asks for attention in the end, and is still followed."""

    def _later(self, hours):
        real = time.time
        p = mock.patch("time.time", lambda: real() + hours * 3600)
        p.start()
        self.addCleanup(p.stop)

    def _arrived(self, **result):
        """A new copy that arrived, then a deep check of it made here with this result."""
        p = self._file("Show - new.mkv")
        self.ctx.arrs["c1"].listed = p
        self._follow(purge=False)
        self._checked_ok(p)
        for k, v in result.items():
            self.con.execute(f"UPDATE files SET {k}=? WHERE pkey=?", (v, key_of(p)))
        _testenv.mark_checked_here(self.con)
        engine.store.refresh_verdict(self.con, key_of(p))
        self.con.commit()
        self._follow(purge=False)
        return p

    def _picks_up_a_good_one(self):
        good = self._file("Show - mine.mkv")
        self.ctx.arrs["c1"].listed = good
        self._follow(purge=False)
        self._checked_ok(good)
        self._follow(purge=False)
        self.assertEqual(self._row()["status"], "verified")

    def test_a_download_that_cant_be_noticed_says_why_then_times_out(self):
        arr, outside = self.ctx.arrs["c1"], os.path.join(self.home, "elsewhere.mkv")
        with open(outside, "wb") as fh:
            fh.write(b"y")

        def fails(e):
            def current_file(parent, ids):
                raise e
            return mock.Mock(spec=["current_file", "name"], current_file=current_file)
        for name, stand_in, says in (
                ("no connection", None, "connection is gone"),
                ("down", fails(engine.ApiError("no answer")), "couldn't be asked"),
                ("removed there", fails(engine.ApiError("not found", 404)), "doesn't have this item any more"),
                ("an odd answer", fails(KeyError("path")), "couldn't be asked"),
                ("not in the library", mock.Mock(spec=["current_file"], current_file=lambda *a: outside),
                 "can't find in your library folders")):
            with self.subTest(name):
                if stand_in:
                    stand_in.name = "Sonarr"
                self.ctx.arrs = {"c1": stand_in} if stand_in else {}
                self._follow()
                r = self._row()
                self.assertEqual((r["status"], r["wait_kind"]), ("pending", "download"))
                self.assertIn(says, r["wait_reason"])
                self.assertIn(says, page_replacements.note_text(r))
        self.ctx.arrs = {"c1": arr}
        self._follow()
        self.assertIsNone(self._row()["wait_reason"])         # (answers again: nothing to explain)
        self.ctx.arrs = {}
        self.con.execute("UPDATE actions SET created=created-?", (100 * 3600,))
        self._follow()                                        # (one look that failed, however old it is, isn't a timeout)
        self.assertEqual(self._row()["status"], "pending")
        self._later(97)
        self._follow()
        self.assertEqual(self._row()["status"], "needs_attention")
        self.assertIn("connection is gone", self._row()["note"])
        self.ctx.arrs = {"c1": arr}
        self._picks_up_a_good_one()

    def test_one_odd_answer_doesnt_stop_the_others(self):
        self.con.execute("INSERT INTO actions(pkey, path, service, item_key, parent_id, item_ids, status, stage, "
                         "created, updated) VALUES('z','z','c1','c1:9',9,NULL,'pending','searched',?,?)",
                         (time.time(), time.time()))
        self.con.execute("UPDATE actions SET id=0 WHERE pkey='z'")        # (asked first)
        self.con.commit()
        self.ctx.arrs["c1"].listed = self._file("Show - new.mkv")
        self._follow()
        self.assertEqual(self._row()["status"], "replaced")

    def test_a_copy_whose_check_wasnt_clean_asks_for_attention(self):
        for name, result, says in (("suspect", {"deep_status": "suspect", "deep_detail": "a few odd frames"},
                                    "a few odd frames"),
                                   ("short", {"meta_status": "suspect", "meta_detail": "12 min"}, "12 min"),
                                   ("ignored", {"user_override": "ignore"}, "you set the new copy to Ignore")):
            with self.subTest(name):
                self.con.execute("UPDATE actions SET status='pending', new_path=NULL")
                self._arrived(**result)
                r = self._row()
                self.assertEqual(r["status"], "needs_attention")
                self.assertIn(says, r["note"])
                self.assertTrue(os.path.exists(r["quarantine_path"]))
        self._picks_up_a_good_one()

    def test_a_copy_that_cant_be_checked_is_tried_again_then_asks(self):
        p = self._arrived(deep_status="error", deep_detail="couldn't read")
        r = self._row()
        self.assertEqual((r["status"], r["wait_kind"]), ("replaced", "check"))
        self.assertIn("couldn't read", r["wait_reason"])
        # while it's being checked again the reason and its time stay, so the time isn't started over every scan
        self.con.execute("UPDATE files SET probe_status=NULL, deep_status=NULL, verdict=NULL WHERE pkey=?", (key_of(p),))
        self._follow()
        self.assertEqual(self._row()["wait_since"], r["wait_since"])
        self.con.execute("UPDATE files SET probe_status='error', probe_detail='no' WHERE pkey=?", (key_of(p),))
        self.con.commit()
        self._later(97)
        self._follow()
        self.assertEqual(self._row()["status"], "needs_attention")

    def test_a_media_servers_flag_alone_isnt_final(self):
        p = self._arrived(plex_flag="can't read it")
        r = self._row()
        self.assertEqual((r["status"], r["wait_kind"]), ("replaced", "check"))
        self.assertIn("your media server", r["wait_reason"])
        self.con.execute("UPDATE files SET plex_flag=NULL")
        engine.store.refresh_verdict(self.con, key_of(p))
        self._follow(purge=False)
        self.assertEqual(self._row()["status"], "verified")

    def test_what_to_do_goes_once_its_resolved(self):
        self._arrived(deep_status="suspect", deep_detail="a few odd frames")
        self.assertIn("Replace on next run", page_replacements.note_text(self._row()))
        self._follow(purge=False)                              # (and stays while it's true)
        self.assertIn("Replace on next run", page_replacements.note_text(self._row()))
        self._picks_up_a_good_one()
        self.assertNotIn("Replace on next run", page_replacements.note_text(self._row()))

    def test_replace_on_next_run_works_on_any_copy_that_needs_attention(self):
        for name, result in (("couldn't be opened", {"probe_status": "error", "deep_status": None}),
                             ("in use", {"deep_status": "error"}), ("suspect", {"deep_status": "suspect"})):
            with self.subTest(name):
                self.con.execute("UPDATE actions SET status='needs_attention', new_path=NULL, strike=2")
                p = self._arrived(**result)
                if name == "in use":
                    self.con.execute("UPDATE files SET local_deep_qid=NULL WHERE pkey=?", (key_of(p),))
                self.con.execute("UPDATE files SET queued=NULL WHERE pkey=?", (key_of(p),))
                engine.store.set_override(self.con, key_of(p), "replace")
                self._follow(purge=False)
                self.assertIsNone(self.con.execute("SELECT queued FROM files WHERE pkey=?",
                                                   (key_of(p),)).fetchone()[0])

    def test_your_mark_goes_past_the_limit_on_automatic_tries(self):
        self.ctx.cfg["replace"]["max_strikes"] = 1
        p = self._file("Show - S01E01 b.mkv")
        arr = self.ctx.arrs["c1"]
        arr.match = lambda path: {"parent_id": 1, "file_id": 10, "item_ids": json.loads(self.a["item_ids"]),
                                  "monitored": True, "label": "b", "size": os.path.getsize(path)}
        self._checked_ok(p)
        self.con.execute("UPDATE files SET deep_status='corrupt', deep_detail='x', verdict='corrupt', mtime=1 "
                         "WHERE pkey=?", (key_of(p),))
        os.utime(p, (1, 1))
        _testenv.mark_checked_here(self.con)
        self.con.execute("DELETE FROM files WHERE pkey<>?", (key_of(p),))
        self.con.execute("UPDATE actions SET status='verified'")
        self.con.commit()
        self.assertIn("not trying again automatically", self.plan()[0]["note"])
        self.assertTrue(os.path.exists(p))
        self.con.execute("DELETE FROM actions WHERE id<>?", (self.a["id"],))
        engine.store.set_override(self.con, key_of(p), "replace")
        self.assertEqual(self.plan()[0]["outcome"], "replaced")

    def test_one_replaced_again_says_so(self):
        p = self._arrived(deep_status="suspect", deep_detail="odd")
        self.con.execute("INSERT INTO actions(pkey, path, status, stage, created, updated, quarantine_path) "
                         "VALUES(?,?,'pending','searched',1,1,'q')", (key_of(p), p))
        self._follow(purge=False)
        said = page_replacements.note_text(self._row())
        self.assertIn("replaced again (#2)", said)
        self.assertNotIn("Ready to delete", said)
        # only while that one is really being followed: else what to do about this copy is said
        for change in ("status='purged'", "status='held'", "status='needs_attention', stage='quarantining'",
                       "status='needs_attention', stage=NULL, quarantine_path=NULL"):
            with self.subTest(change):
                self.con.execute(f"UPDATE actions SET {change} WHERE id=2")
                self._follow(purge=False)
                self.assertIn("Ready to delete", page_replacements.note_text(self._row()))

    def test_one_found_broken_later_never_suggests_deleting_the_original(self):
        p = self._arrived(deep_status="error", deep_detail="couldn't read")
        self._later(97)
        self._follow(purge=False)
        self.assertEqual(self._row()["status"], "needs_attention")
        self.con.execute("UPDATE files SET deep_status='corrupt', deep_at=? WHERE pkey=?", (time.time(), key_of(p)))
        engine.store.refresh_verdict(self.con, key_of(p))
        self._follow(purge=False)
        said = page_replacements.note_text(self._row())
        self.assertIn("failed its check too", said)
        self.assertNotIn("Ready to delete", said)

    def test_a_move_that_left_both_copies_uses_your_mark_up(self):
        p = self.files[1]
        engine.store.set_override(self.con, key_of(p), "replace")
        self.con.execute("DELETE FROM files WHERE pkey<>?", (key_of(p),))
        self.con.commit()

        def both_kept(con, ctx, arr, f, *a, **k):
            con.execute("INSERT INTO actions(pkey, path, status, stage) VALUES(?,?,'needs_attention','quarantining')",
                        (f["pkey"], f["path"]))
            return {"outcome": "error", "note": "both copies kept"}
        with mock.patch.object(engine, "replace_one", side_effect=both_kept) as tried:
            for _ in range(3):
                self.plan()
        self.assertEqual(tried.call_count, 1)

    def test_a_marked_file_that_changes_just_before_its_move_keeps_its_mark(self):
        p = self.files[1]
        self.con.execute("DELETE FROM files WHERE pkey<>?", (key_of(p),))
        for earlier in (False, True):              # (also with an earlier try that left both copies)
            with self.subTest(earlier=earlier):
                if earlier:
                    self.con.execute("INSERT INTO actions(pkey, path, status, stage) VALUES(?,?,'needs_attention',"
                                     "'quarantining')", (key_of(p), p))
                engine.store.set_override(self.con, key_of(p), "replace")
                with mock.patch.object(engine, "_still_the_checked_file", return_value="it changed; nothing was done"):
                    self.assertEqual(self.plan()[0]["outcome"], "skipped")
                self.assertEqual(self.con.execute("SELECT user_override FROM files").fetchone()[0], "replace")
                self.assertTrue(os.path.exists(p))

    def test_one_interrupted_before_its_search_is_followed(self):
        for stage in ("deleted", "deleting"):
            with self.subTest(stage):
                self.con.execute("UPDATE actions SET status='needs_attention', stage=?, new_path=NULL", (stage,))
                self.con.commit()
                back = os.path.join(os.path.dirname(self.a["path"]), "same.mkv")
                shutil.copyfile(self.a["quarantine_path"], back)          # the original again: not a replacement
                self.ctx.arrs["c1"].listed = back
                self._follow(purge=False)
                self.assertEqual(self._row()["status"], "needs_attention")
                self._picks_up_a_good_one()
                self.assertEqual(self._row()["stage"], stage)             # (what Restore goes by)

    def test_a_copy_that_disappears_asks_and_is_followed_when_its_back(self):
        p = self._file("Show - new.mkv")
        self.ctx.arrs["c1"].listed = p
        self._follow()
        os.remove(p)
        self.ctx.arrs["c1"].listed = None
        self._follow()
        self.assertIn("can't be found", self._row()["wait_reason"])
        self._later(97)
        self._follow()
        self.assertEqual(self._row()["status"], "needs_attention")
        self.assertTrue(os.path.exists(self._row()["quarantine_path"]))
        self._picks_up_a_good_one()


class TestStoppingAProgram(unittest.TestCase):
    def test_it_ends_once_the_caller_says_so(self):
        t = time.monotonic()
        with self.assertRaises(proc.Aborted):
            proc.run_tool([sys.executable, "-c", "import time; time.sleep(30)"], 60, stop=lambda: time.monotonic() - t > 0.2)
        self.assertLess(time.monotonic() - t, 10)
        with self.assertRaises(proc.Aborted):                  # (or isn't started at all)
            proc.run_tool([sys.executable, "-c", "print(1)"], 60, stop=lambda: True)
        self.assertEqual(proc.run_tool([sys.executable, "-c", "print(1)"], 60, stop=lambda: False)[1].strip(), "1")


if __name__ == "__main__":
    unittest.main()

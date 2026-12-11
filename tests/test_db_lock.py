"""Opening FrameMedic while a run is saving: the window and background checks must never be kept waiting
(0.2.0 crashed with "database is locked" when the window opened during a long nightly run)."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import checks, engine, settings, store  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402


class TestOpenWhileSomethingSaves(unittest.TestCase):
    def test_opening_needs_no_write_lock_when_up_to_date(self):
        db = os.path.join(tempfile.mkdtemp(prefix="fm-lock-"), "library.db")
        writer = store.connect(db)                       # creates and upgrades
        writer.execute("BEGIN IMMEDIATE")                # a run in the middle of saving
        writer.execute("UPDATE runs SET mode=mode")
        t = time.monotonic()
        reader = store.connect(db)                       # the window opening
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual(reader.execute("SELECT COUNT(*) FROM files").fetchone()[0], 0)
        reader.close()
        writer.rollback()
        writer.close()

    def test_an_old_database_is_still_upgraded(self):
        db = os.path.join(tempfile.mkdtemp(prefix="fm-lock-"), "library.db")
        con = store.connect(db)
        con.execute("PRAGMA user_version=5")
        con.commit()
        con.close()
        con = store.connect(db)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
        con.close()


class TestARunNeverKeepsTheDatabase(_HomeCase):
    def test_the_database_is_free_between_results(self):
        def slow_deep(*a):
            time.sleep(0.4)
            return {"status": "ok", "detail": "fake", "errors": 0}
        checks.probe, checks.deep_check = fake_probe, slow_deep
        t = threading.Thread(target=lambda: engine.run(engine.Context(settings.load()), respect_hours=False))
        t.start()
        db = os.path.join(self.home, "state", "library.db")
        tries, waited = 0, []
        end = time.monotonic() + 4
        while t.is_alive() and time.monotonic() < end:
            if os.path.exists(db):
                c = sqlite3.connect(db, timeout=1.5)          # much less than a run used to hold it
                try:
                    c.execute("BEGIN IMMEDIATE")
                    c.rollback()
                except sqlite3.OperationalError as e:
                    waited.append(str(e))
                finally:
                    c.close()
                tries += 1
            time.sleep(0.2)
        t.join(60)
        self.assertGreater(tries, 3)
        self.assertEqual(waited, [])


class TestACutShortRunStillMeetsTheBrake(_HomeCase):
    def test_findings_of_an_interrupted_run_are_braked_before_replacing(self):
        con = store.connect()
        con.execute("INSERT INTO runs(started, mode, stats, status) VALUES(?,?,?,?)",
                    (time.time() - 60, "replace", '{"new_corrupt": ["a", "b", "c"]}', "interrupted"))
        con.commit()
        s = settings.load()
        s["replace"]["abort_if_new_corrupt_over"] = 1
        settings.save(s)
        ctx = engine.Context(settings.load())
        engine.release_brake() if engine.brake_message() else None
        self.assertEqual(engine.check_unbraked_runs(con, ctx), 3)
        self.assertTrue(engine.brake_message())
        engine.release_brake()
        self.assertEqual(engine.check_unbraked_runs(con, ctx), 0)          # counted once
        self.assertFalse(engine.brake_message())
        con.close()

    def test_new_findings_are_saved_with_the_runs_count(self):
        def bad_deep(*a):
            return {"status": "corrupt", "detail": "no frames decode at 0.0min", "errors": 30}
        checks.probe, checks.deep_check = fake_probe, bad_deep
        saves = []
        real = engine.RunRecord.save

        def watching(self, stats, force=False):
            if force:
                n = self.con.execute("SELECT COUNT(*) FROM files WHERE verdict='corrupt'").fetchone()[0]
                saves.append((len(stats.get("new_corrupt") or []), n))
            return real(self, stats, force)
        with mock.patch.object(engine.RunRecord, "save", watching):
            engine.run(engine.Context(settings.load()), respect_hours=False, report_only=True)
        # every forced save during checks carries exactly the corrupt verdicts the database holds by then
        during = [x for x in saves if x[0]]
        self.assertTrue(during)
        self.assertTrue(all(count == held for count, held in during), during)


class TestEveryRunsFindingsMeetTheBrake(_HomeCase):
    def _run_row(self, con, status, found, stats_extra=None):
        st = {"new_corrupt": list(found), **(stats_extra or {})}
        con.execute("INSERT INTO runs(started, ended, mode, stats, status) VALUES(?,?,?,?,?)",
                    (time.time() - 120, time.time() - 60, "report", json.dumps(st), status))
        con.commit()

    def _limit(self, n):
        s = settings.load()
        s["replace"]["abort_if_new_corrupt_over"] = n
        settings.save(s)

    def test_report_only_findings_are_counted_before_auto_replace_acts(self):
        con = store.connect()
        self._run_row(con, "completed", ["a", "b"])
        self._limit(1)
        if engine.brake_message():
            engine.release_brake()
        self.assertEqual(engine.check_unbraked_runs(con, engine.Context(settings.load())), 2)
        self.assertTrue(engine.brake_message())
        engine.release_brake()
        con.close()

    def test_an_empty_brake_file_is_still_on_and_writes_never_truncate(self):
        from framemedic import paths
        open(paths.brake_file(), "w").close()
        self.assertEqual(engine.brake_message(), engine.EMPTY_BRAKE)
        self.assertTrue(engine.release_brake(engine.EMPTY_BRAKE))
        engine.set_brake("first\n")
        engine.set_brake("second\n")
        self.assertEqual(engine.brake_message(), "second")
        self.assertFalse(os.path.exists(paths.brake_file() + ".new"))
        engine.release_brake()

    def test_a_verdict_saved_after_the_last_note_still_counts(self):
        con = store.connect()
        t0 = time.time() - 300
        con.execute("INSERT INTO runs(started, updated, mode, stats, status) VALUES(?,?,?,?,?)",
                    (t0, t0 + 10, "replace", '{"new_corrupt": []}', "interrupted"))
        con.execute("INSERT INTO runs(started, ended, mode, stats, status) VALUES(?,?,?,?,?)",
                    (t0 + 200, t0 + 250, "replace", '{"brake_checked": true}', "completed"))
        for k, at in (("x", t0 + 30), ("y", t0 + 60)):          # after its last note, before the next run
            con.execute("INSERT INTO files(pkey, path, verdict, hash_at) VALUES(?,?, 'corrupt', ?)", (k, k, at))
        con.commit()
        self._limit(1)
        if engine.brake_message():
            engine.release_brake()
        self.assertEqual(engine.check_unbraked_runs(con, engine.Context(settings.load())), 2)
        engine.release_brake()
        con.close()

    def test_a_cut_short_run_is_counted_from_the_database_too(self):
        con = store.connect()
        t0 = time.time() - 100
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at) VALUES('x','x','corrupt',?)", (t0 + 10,))
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at) VALUES('y','y','corrupt',?)", (t0 + 20,))
        con.execute("INSERT INTO runs(started, updated, mode, stats, status) VALUES(?,?,?,?,?)",
                    (t0, t0 + 30, "replace", '{"new_corrupt": []}', "interrupted"))
        con.commit()
        self._limit(1)
        if engine.brake_message():
            engine.release_brake()
        self.assertEqual(engine.check_unbraked_runs(con, engine.Context(settings.load())), 2)
        self.assertTrue(engine.brake_message())
        engine.release_brake()
        con.close()

    def test_an_error_mid_batch_saves_nothing_of_that_batch(self):
        calls = []

        def deep(*a):
            return {"status": "corrupt", "detail": "no frames decode at 0.0min", "errors": 30}
        checks.probe, checks.deep_check = fake_probe, deep
        ctx = engine.Context(settings.load())

        def boom(phase, done, total, current=""):
            calls.append(phase)
            if phase.startswith("Deep") and done >= 2:
                raise RuntimeError("the window went away")
        ctx.progress = boom
        with self.assertRaises(RuntimeError):
            engine.run(ctx, respect_hours=False, report_only=True)
        con = store.connect()
        held = con.execute("SELECT COUNT(*) FROM files WHERE verdict='corrupt'").fetchone()[0]
        counted = 0
        for (st,) in con.execute("SELECT stats FROM runs"):
            counted = max(counted, len(json.loads(st or "{}").get("new_corrupt") or []))
        con.close()
        self.assertLessEqual(held, counted)              # nothing saved that the run's count doesn't include

    def test_old_runs_are_marked_counted_on_upgrade(self):
        db = os.path.join(tempfile.mkdtemp(prefix="fm-v7-"), "library.db")
        con = store.connect(db)
        con.execute("INSERT INTO runs(started, mode, stats, status) VALUES(1, 'replace', '{\"new_corrupt\": [\"a\"]}', 'completed')")
        con.execute("INSERT INTO runs(started, mode, stats, status) VALUES(2, 'replace', '{\"new_corrupt\": [\"b\"]}', 'interrupted')")
        con.execute("INSERT INTO runs(started, mode, stats, status) VALUES(3, 'report', '{\"new_corrupt\": [\"c\"]}', 'stopped')")
        con.execute("PRAGMA user_version=6")
        con.commit()
        con.close()
        con = store.connect(db)
        marks = {r[0]: json.loads(r[1]).get("brake_checked") for r in con.execute("SELECT status, stats FROM runs")}
        self.assertEqual(marks, {"completed": True, "interrupted": None, "stopped": None})   # Report only: pending
        con.close()


class TestImportedVerdictsAreHistoryOnly(_HomeCase):
    def test_an_imported_ok_never_verifies_a_replacement(self):
        con = store.connect()
        arrived = time.time() - 600
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, created, updated, service) "
                    "VALUES('old','old.mkv','replaced','new.mkv',?,?,?, 'c1')", (arrived, arrived, arrived))
        con.commit()
        other = os.path.join(tempfile.mkdtemp(prefix="fm-import-"), "other.db")
        o = store.connect(other)
        o.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime) "
                  "VALUES(?, 'new.mkv', 'ok', ?, 'ok', 1, 1)", (store.key_of("new.mkv"), time.time()))
        o.commit()
        o.close()
        store.import_database(con, other)
        self.assertEqual(con.execute("SELECT imported FROM files WHERE path='new.mkv'").fetchone()[0], 1)
        with mock.patch.object(engine, "_still_its_file", return_value=True), \
                mock.patch.object(engine, "quick_id", return_value="q"):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions WHERE pkey='old'").fetchone()[0], "replaced")
        con.close()

    def test_imported_runs_are_never_counted_or_bounding(self):
        con = store.connect()
        t0 = time.time() - 500
        con.execute("INSERT INTO runs(started, updated, mode, stats, status) VALUES(?,?,?,?,?)",
                    (t0, t0 + 5, "replace", '{"new_corrupt": []}', "interrupted"))
        con.execute("INSERT INTO runs(started, mode, stats, status, imported) VALUES(?,?,?,?,1)",
                    (t0 + 20, "report", '{"new_corrupt": ["z1", "z2", "z3"]}', "completed"))
        con.execute("INSERT INTO files(pkey, path, verdict, verdict_at) VALUES('v','v','corrupt',?)", (t0 + 100,))
        con.execute("INSERT INTO files(pkey, path, verdict, verdict_at) VALUES('w','w','corrupt',?)", (t0 + 110,))
        con.commit()
        s = settings.load()
        s["replace"]["abort_if_new_corrupt_over"] = 1
        settings.save(s)
        if engine.brake_message():
            engine.release_brake()
        # the imported run's own findings don't count, and it doesn't cut the interrupted run's window short
        self.assertEqual(engine.check_unbraked_runs(con, engine.Context(settings.load())), 2)
        engine.release_brake()
        con.close()

    def test_beta7_marks_on_report_only_runs_are_removed(self):
        db = os.path.join(tempfile.mkdtemp(prefix="fm-v8-"), "library.db")
        con = store.connect(db)
        con.execute("INSERT INTO runs(started, mode, stats, status) VALUES(1, 'report', "
                    "'{\"new_corrupt\": [\"a\"], \"brake_checked\": true}', 'stopped')")
        con.execute("INSERT INTO runs(started, mode, stats, status) VALUES(2, 'replace', "
                    "'{\"new_corrupt\": [], \"brake_checked\": true}', 'completed')")
        con.execute("PRAGMA user_version=7")
        con.commit()
        con.close()
        con = store.connect(db)
        marks = {r[0]: json.loads(r[1]).get("brake_checked") for r in con.execute("SELECT mode, stats FROM runs")}
        self.assertEqual(marks, {"report": None, "replace": True})
        con.close()


class TestBrakeSwitchAndThresholds(_HomeCase):
    def _set(self, **kw):
        s = settings.load()
        s["replace"].update(kw)
        settings.save(s)
        return engine.Context(settings.load())

    def _clear(self):
        if engine.brake_message():
            engine.release_brake()

    def test_switched_off_sets_no_new_brake(self):
        self._clear()
        ctx = self._set(brake_enabled=False, abort_if_new_corrupt_over=1)
        self.assertFalse(engine.apply_brake(ctx, 50))
        con = store.connect()
        for i in range(5):
            con.execute("INSERT INTO files(pkey, path, verdict, deep_status, deep_detail) VALUES(?,?,'corrupt','corrupt',?)",
                        (f"k{i}", f"k{i}", "40 decode errors e.g. [hevc @ 0x1] same message"))
        con.commit()
        self.assertEqual(engine.signature_brake(con, ctx), "")
        self.assertFalse(engine.brake_message())
        ctx = self._set(brake_enabled=True)
        self.assertTrue(engine.signature_brake(con, ctx))                 # back on: it brakes again
        self._clear()
        con.close()

    def test_the_same_message_threshold_is_yours(self):
        self._clear()
        con = store.connect()
        for i in range(4):
            con.execute("INSERT INTO files(pkey, path, verdict, deep_status, deep_detail) VALUES(?,?,'corrupt','corrupt',?)",
                        (f"m{i}", f"m{i}", "40 decode errors e.g. [h264 @ 0x1] another message"))
        con.commit()
        self.assertEqual(engine.signature_brake(con, self._set(brake_same_message_files=5)), "")
        self.assertTrue(engine.signature_brake(con, self._set(brake_same_message_files=4)))
        self._clear()
        con.close()

    def test_dashboard_warns_while_it_is_off(self):
        from framemedic import advisor, reports
        s = settings.load()
        s["mode"] = "replace"
        s["replace"]["brake_enabled"] = False
        settings.save(s)
        ctx = engine.Context(settings.load())
        con = store.connect()
        found = advisor.findings(settings.load(), ctx, reports.summary(con, ctx), check_task=False)
        con.close()
        self.assertTrue(any("safety brake is off" in f.get("text", "") for f in found))


if __name__ == "__main__":
    unittest.main()

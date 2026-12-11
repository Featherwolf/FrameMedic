"""Opening FrameMedic while a run is saving: the window and background checks must never be kept waiting
(0.2.0 crashed with "database is locked" when the window opened during a long nightly run)."""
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
        self.assertEqual(engine.check_interrupted_runs(con, ctx), 3)
        self.assertTrue(engine.brake_message())
        engine.release_brake()
        self.assertEqual(engine.check_interrupted_runs(con, ctx), 0)          # counted once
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


if __name__ == "__main__":
    unittest.main()

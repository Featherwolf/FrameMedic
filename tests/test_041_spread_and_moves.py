"""0.4.1: checksum re-verification and re-checks of OK files are spread evenly over the days; a file found new or
changed at its path (copied or moved in, with an old modified time) counts as new; a file moved to another folder
is checked again."""
import os
import shutil
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, engine, paths, settings, store  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402

DAY = 86400.0


class TestLevelShare(unittest.TestCase):

    def test_nothing_before_half_the_period(self):
        t = 1_000_000_000.0
        items = [(i, t - 40 * DAY, 1.0) for i in range(90)]
        self.assertEqual(engine.level_share(items, 90 * DAY, t, 0), [])

    def test_an_even_share_when_nothing_is_close_to_due(self):
        t = 1_000_000_000.0
        items = [(i, t - (45 + i % 45) * DAY, 1.0) for i in range(900)]   # last done 45-89 days ago, evenly
        got = engine.level_share(items, 90 * DAY, t, 0)
        self.assertLessEqual(len(got), 25)                       # about 900 / 90 a day, plus what's nearly due
        self.assertGreaterEqual(len(got), 10)
        self.assertEqual(got[0], max(items, key=lambda x: t - x[1])[0])   # the oldest first

    def test_a_bunch_due_together_is_started_early(self):
        t = 1_000_000_000.0
        items = [(i, t - 60 * DAY, 1.0) for i in range(300)]     # all due in 30 days
        got = engine.level_share(items, 90 * DAY, t, 0)
        self.assertEqual(len(got), 10)                            # 300 over 30 days, not 300 in one night
        self.assertEqual(len(engine.level_share(items, 90 * DAY, t, 6)), 4)   # less what's done today

    def test_overdue_files_are_all_taken(self):
        t = 1_000_000_000.0
        items = [(i, t - 100 * DAY, 1.0) for i in range(50)] + [(i + 50, t - 50 * DAY, 1.0) for i in range(50)]
        got = engine.level_share(items, 90 * DAY, t, 0)
        self.assertTrue(set(range(50)) <= set(got))

    def test_by_size(self):
        t = 1_000_000_000.0
        items = [("big", t - 89 * DAY, 100.0), ("small", t - 50 * DAY, 1.0)]
        self.assertEqual(engine.level_share(items, 90 * DAY, t, 0), ["big"])


class TestInAScan(_HomeCase):

    def setUp(self):
        super().setUp()
        self.read = []
        self._fp = checks.fingerprint
        checks.fingerprint = lambda path, chunk=0, background=True: (
            self.read.append(path), {"hash": "ab" * 32, "zeros": [], "size": os.path.getsize(path)})[1]
        self.addCleanup(setattr, checks, "fingerprint", self._fp)
        checks.probe = fake_probe

    def _all_ok(self, con, hashed_days_ago=None, deep_days_ago=1):
        t = time.time()
        con.execute("UPDATE files SET probe_status='ok', probe_at=?, deep_status='ok', deep_at=?, duration=1200",
                    (t, t - deep_days_ago * DAY))
        if hashed_days_ago is not None:
            con.execute("UPDATE files SET hash=?, hash_status='ok', hash_at=?", ("ab" * 32, t - hashed_days_ago * DAY))
        for r in con.execute("SELECT pkey FROM files").fetchall():
            store.refresh_verdict(con, r[0])
        con.commit()

    def _scan(self, verify_days):
        s = settings.load()
        s["fingerprint"]["verify_days"] = verify_days
        settings.save(s)
        return engine.run(engine.Context(settings.load()), respect_hours=False, only="checksums")

    def test_checksums_due_together_are_spread_over_nights(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        self._all_ok(con, hashed_days_ago=60)                    # 12 files, all due in 30 days
        con.close()
        st = self._scan(90)
        self.assertEqual(len(self.read), 1, self.read)           # 12 / 30 days: one a night
        self.assertGreater(st["bytes_verified"], 0)
        self.read.clear()
        self._scan(90)
        self.assertEqual(self.read, [])                          # today's share is done

    def test_overdue_checksums_are_all_verified(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        self._all_ok(con, hashed_days_ago=100)
        con.close()
        self._scan(90)
        self.assertEqual(sorted(self.read), sorted(self.files))

    def test_ok_files_get_new_sample_points_a_share_at_a_time(self):
        deep = []
        self._deep = checks.deep_check
        checks.deep_check = lambda cfg, path, duration, info, is_new: (
            deep.append(path), {"status": "ok", "detail": "", "errors": 0})[1]
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        self._all_ok(con, deep_days_ago=300)                     # due in 65 days: an even share now
        con.close()
        s = settings.load()
        s["recheck"]["ok_days"] = 365
        settings.save(s)
        st = engine.run(engine.Context(settings.load()), respect_hours=False, only="deep")
        self.assertEqual(len(deep), 1, deep)
        self.assertEqual(st["ok_rechecked"], 1)
        self.assertEqual(settings.DEFAULTS["recheck"]["ok_days"], 365)


class TestNewOrChangedAtItsPath(_HomeCase):

    def setUp(self):
        super().setUp()
        self.probed = []
        checks.probe = lambda cfg, path: (self.probed.append(path), fake_probe(cfg, path))[1]

    def test_the_first_listing_makes_nothing_new(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE changed_at IS NOT NULL").fetchone()[0], 0)
        con.close()

    def test_a_file_copied_in_with_an_old_time_is_checked_as_new(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        other = os.path.join(self.lib, "Other Show", "Other - S01E01.mkv")
        os.makedirs(os.path.dirname(other))
        shutil.copy2(self.files[0], other)                       # (keeps the old modified time)
        old = time.time() - 30 * DAY
        os.utime(other, (old, old))
        engine.sync_inventory(con, engine.Context(settings.load()))
        con.execute("UPDATE files SET changed_at=? WHERE pkey=?", (time.time() - 2 * 3600, key_of(other)))
        con.commit()                                             # (found two hours ago: settled)
        con.close()
        engine.run(engine.Context(settings.load()), respect_hours=False, only="newfiles")
        self.assertEqual(self.probed, [other])

    def _checked_ok(self, con, paths, deep_at=1):
        for p in paths:
            con.execute("UPDATE files SET probe_status='ok', probe_at=1, deep_status='ok', deep_at=?, hash=?, "
                        "hash_status='ok', hash_at=5, local_deep_qid=?, local_deep_fid=? WHERE pkey=?",
                        (deep_at, "ab" * 32, quick_id(p), engine._file_id(p), key_of(p)))
            store.refresh_verdict(con, key_of(p))
        con.commit()

    def _toggle(self, on, days=30):
        s = settings.load()
        s["checks"]["recheck_moved"], s["checks"]["recheck_moved_days"] = on, days
        settings.save(s)

    def test_moved_files_keep_their_results_by_default(self):
        self.assertFalse(settings.DEFAULTS["checks"]["recheck_moved"])
        self.assertEqual(settings.DEFAULTS["checks"]["recheck_moved_days"], 30)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        a = self.files[0]
        self._checked_ok(con, [a])
        moved = os.path.join(self.lib, "Season 1", os.path.basename(a))
        os.makedirs(os.path.dirname(moved))
        os.rename(a, moved)
        st = engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual(st["moved"], 1, st)
        m = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(moved),)).fetchone()
        self.assertEqual((m["deep_status"], m["changed_at"]), ("ok", None))
        con.close()

    def _while_listing(self, do):
        """Run do(another connection) while the library is listed: what the window does meanwhile."""
        real = engine.walk_roots

        def walk(*a, **k):
            files = list(real(*a, **k))
            for i, f in enumerate(files):
                yield f
                if i == len(files) - 1:
                    other = sqlite3.connect(paths.db_file(), timeout=0)
                    try:
                        do(other)
                        other.commit()
                    finally:
                        other.close()
        p = mock.patch.object(engine, "walk_roots", walk)
        p.start()
        self.addCleanup(p.stop)

    def test_the_window_can_save_while_files_are_listed(self):
        """New and changed files used to be written as they were found, so whatever you clicked waited for the whole
        listing (minutes on a slow disk), and then gave up."""
        con = store.connect()
        self._while_listing(lambda other: other.execute("UPDATE files SET deep_detail='saved meanwhile'"))
        st = engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual((st["files"], st["new"]), (len(self.files), len(self.files)))
        with open(self.files[0], "ab") as f:
            f.write(b"more")
        st = engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual((st["new"], st["changed"]), (0, 1))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE deep_detail='saved meanwhile'").fetchone()[0],
                         len(self.files) - 1)
        con.close()

    def test_a_mark_never_goes_to_a_file_that_has_changed(self):
        """Also one made while the files are listed: the page still shows what was found on the file before."""
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        a, b = self.files[:2]
        con.execute("UPDATE files SET user_override='ignore', deep_status='ok', deep_at=1")
        con.commit()
        for p in (a, b):
            with open(p, "ab") as f:
                f.write(b"more")
        self._while_listing(lambda other: other.execute("UPDATE files SET user_override='replace' WHERE pkey=?",
                                                        (key_of(b),)))
        engine.sync_inventory(con, engine.Context(settings.load()))
        got = {r["pkey"]: (r["user_override"], r["deep_status"]) for r in con.execute("SELECT * FROM files")}
        self.assertEqual((got[key_of(a)], got[key_of(b)]), ((None, None), (None, None)))
        self.assertEqual(got[key_of(self.files[2])], ("ignore", "ok"))
        con.close()

    def test_a_mark_made_meanwhile_on_an_unchanged_file_stays(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        a, b = self.files[:2]
        with open(a, "ab") as f:
            f.write(b"more")
        self._while_listing(lambda other: other.execute("UPDATE files SET user_override='replace' WHERE pkey=?",
                                                        (key_of(b),)))
        engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual([r[0] for r in con.execute("SELECT pkey FROM files WHERE user_override='replace'")],
                         [key_of(b)])
        con.close()

    def test_a_moved_file_you_mark_meanwhile_is_checked_as_new(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        a = self.files[0]
        self._checked_ok(con, [a])
        moved = os.path.join(self.lib, "Season 1", os.path.basename(a))
        os.makedirs(os.path.dirname(moved))
        os.rename(a, moved)
        real = engine.quick_id

        def marked(path, *args, **kw):
            other = sqlite3.connect(paths.db_file(), timeout=0)
            other.execute("UPDATE files SET user_override='replace' WHERE pkey=?", (key_of(a),))
            other.commit()
            other.close()
            return real(path, *args, **kw)
        with mock.patch.object(engine, "quick_id", side_effect=marked):
            st = engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual((st["moved"], st["new"], st["gone"]), (0, 1, 1), st)
        m = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(moved),)).fetchone()
        self.assertEqual((m["deep_status"], m["user_override"]), (None, None))
        self.assertIsNone(con.execute("SELECT 1 FROM files WHERE pkey=?", (key_of(a),)).fetchone())
        con.close()

    def test_a_file_moved_to_another_folder_is_checked_again_in_its_turn(self):
        self._toggle(True)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        a, b, c = self.files[0], self.files[1], self.files[2]
        self._checked_ok(con, [a, b])
        self._checked_ok(con, [c], deep_at=time.time() - 3 * DAY)       # checked 3 days ago: within the window
        moved = os.path.join(self.lib, "Season 1", os.path.basename(a))
        moved_c = os.path.join(self.lib, "Season 1", os.path.basename(c))
        os.makedirs(os.path.dirname(moved))
        os.rename(a, moved)
        os.rename(c, moved_c)
        renamed = b.replace("S01E02", "S01E02 - Title")                   # same folder: results kept
        os.rename(b, renamed)
        st = engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual(st["moved"], 3, st)
        m = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(moved),)).fetchone()
        self.assertIsNone(m["deep_status"])                              # checked again
        self.assertIsNone(m["changed_at"])                               # but not as new: in its turn
        self.assertEqual((m["hash"], m["hash_at"]), ("ab" * 32, 0))      # its checksum stays the baseline
        for p in (renamed, moved_c):
            r = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(p),)).fetchone()
            self.assertEqual((r["deep_status"], r["changed_at"]), ("ok", None), p)
        con.close()
        engine.run(engine.Context(settings.load()), respect_hours=False, only="newfiles")
        self.assertEqual(self.probed, [])                                # not a new file
        engine.run(engine.Context(settings.load()), respect_hours=False, only="quick")
        self.assertIn(moved, self.probed)

    def test_a_broken_file_moved_to_another_folder_keeps_its_findings(self):
        self._toggle(True, 0)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        a = self.files[0]
        con.execute("UPDATE files SET probe_status='ok', probe_at=1, deep_status='corrupt', deep_at=1, "
                    "deep_detail='decode errors', local_deep_qid=?, local_deep_fid=? WHERE pkey=?",
                    (quick_id(a), engine._file_id(a), key_of(a)))
        store.refresh_verdict(con, key_of(a))
        con.commit()
        moved = os.path.join(self.lib, "Show (2019)", os.path.basename(a))
        os.makedirs(os.path.dirname(moved))
        os.rename(a, moved)
        st = engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertEqual(st["moved"], 1, st)
        m = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(moved),)).fetchone()
        self.assertEqual((m["verdict"], m["deep_status"], m["changed_at"]), ("corrupt", "corrupt", None))
        con.close()

    def test_a_file_found_changed_waits_its_settle_time(self):
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        con.close()
        other = os.path.join(self.lib, "Other Show", "Other - S01E01.mkv")
        os.makedirs(os.path.dirname(other))
        shutil.copy2(self.files[0], other)
        old = time.time() - 30 * DAY
        os.utime(other, (old, old))
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))     # found just now
        con.close()
        engine.run(engine.Context(settings.load()), respect_hours=False, only="newfiles")
        self.assertEqual(self.probed, [])                               # (it may still be copying)


class TestYearlyReChecksSwitchOnce(unittest.TestCase):

    def test_a_saved_zero_from_before_is_switched_once(self):
        import json
        import tempfile
        d = tempfile.mkdtemp(prefix="fm-set-")
        p = os.path.join(d, "settings.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"recheck": {"ok_days": 0, "suspect_days": 14}}, fh)
        s = settings.load(p)
        self.assertEqual(s["recheck"]["ok_days"], 365)
        s["recheck"]["ok_days"] = 0                     # chosen now: kept
        settings.save(s, p)
        self.assertEqual(settings.load(p)["recheck"]["ok_days"], 0)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"recheck": {"ok_days": 30}}, fh)
        self.assertEqual(settings.load(p)["recheck"]["ok_days"], 30)   # a number you set stays
        shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()

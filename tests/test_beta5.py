"""0.2.0-beta.5: the fifth review's fixes."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import engine, settings, store, updater  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestRestoreBeforeRecovery(_Rules):
    def test_an_unsettled_delete_restores_to_a_side_name(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.con.execute("UPDATE actions SET status='in_progress', stage='deleting'")      # crashed mid-delete
        self.con.commit()
        self.arr.rescan = lambda pid: None
        msg = engine.restore_action(self.con, self.ctx, a["id"])
        self.assertFalse(os.path.exists(a["path"]))
        self.assertIn(".restored", msg)


class TestFingerprints(_Rules):
    def _verified_long_ago(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime, 9))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        self.con.execute("UPDATE actions SET status='verified', new_path=?, verified_at=?, verified_size=?, "
                         "verified_mtime=?, verified_qid=?", (new, time.time() - 30 * 86400, st.st_size, st.st_mtime,
                                                              quick_id(new)))
        _testenv.prove_verified(self.con)   # verified the way this version does
        self.con.commit()
        self.arr.listed = new                          # Sonarr/Radarr confirm it's the item's file
        return self.con.execute("SELECT * FROM actions").fetchone(), new

    def test_a_same_size_same_time_different_replacement_doesnt_count(self):
        a, new = self._verified_long_ago()
        st = os.stat(new)
        with open(new, "wb") as fh:
            fh.write(b"z" * 2000)                      # another file, same size...
        os.utime(new, (st.st_atime, st.st_mtime))      # ...and the same time
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_a_swapped_quarantine_file_isnt_deleted(self):
        a, new = self._verified_long_ago()
        with open(a["quarantine_path"], "wb") as fh:   # something else now sits at that path
            fh.write(b"someone else's file")
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")

    def test_the_right_files_are_still_deleted(self):
        a, new = self._verified_long_ago()
        engine.follow_up_actions(self.con, self.ctx)
        self.assertFalse(os.path.exists(a["quarantine_path"]))


class TestSameRun(_Rules):
    def test_a_new_copy_awaiting_its_check_is_never_picked(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        other = [f for f in self.files if os.path.exists(f)][0]
        self.con.execute("UPDATE actions SET status='replaced', new_path=?", (other,))
        self.con.commit()
        out = self.plan(limit=50)
        self.assertFalse(any(key_of(o["path"]) == key_of(other) for o in out))


class TestDailyCapRecord(_Rules):
    def test_rolled_back_attempts_still_count_and_your_marks_dont(self):
        s = settings.load()
        s["replace"]["max_per_day"] = 1
        settings.save(s)
        self.ctx = engine.Context(settings.load())
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        self.arr.delete_file = lambda fid: (_ for _ in ()).throw(engine.ApiError("refused", 409))
        self.plan()                                    # one automatic attempt, rolled back
        out = self.plan()
        self.assertIn("daily limit", out[0]["note"])
        self.con.execute("UPDATE files SET user_override='replace' WHERE pkey=?", (key_of(self.files[5]),))
        self.con.commit()
        out = self.plan()
        self.assertNotEqual(out[0].get("note", "").find("daily limit"), 0)


class TestExactDownload(_Rules):
    def test_the_download_is_identified_before_the_move(self):
        self.confirm(CORRUPT)
        seen = []
        self.arr.find_grab = lambda path, pid, ids, file_id=None: seen.append(os.path.exists(path)) or \
            {"id": 7, "sourceTitle": "x"}
        self.arr.mark_failed = lambda grab: self.arr.writes.append(("blocklist", grab["id"])) or "blocklisted"
        self.con.execute("INSERT INTO actions(pkey, path, item_key, status, created, updated) "
                         "VALUES('x', 'x', 'c1:100', 'verified', 0, 0)")    # an earlier try: strike 2
        _testenv.prove_verified(self.con)   # verified the way this version does
        self.con.commit()
        self.plan(limit=50)
        self.assertEqual(seen[:1], [True])                         # looked up while the file was in place
        self.assertIn(("blocklist", 7), self.arr.writes)


class TestImportsAreHistory(unittest.TestCase):
    def test_pending_deletions_dont_come_along(self):
        d = tempfile.mkdtemp(prefix="fm-imp-")
        old = os.path.join(d, "old.db")
        con = store.connect(old)
        con.execute("INSERT INTO actions(pkey, path, status, quarantine_path, delete_requested, delete_risk_ok, "
                    "created, updated) VALUES('a', 'a', 'pending', 'q', 1, 1, 0, 0)")
        con.commit()
        con.close()
        new = store.connect(os.path.join(d, "new.db"))
        store.import_database(new, old)
        self.assertEqual(tuple(new.execute("SELECT delete_requested, delete_risk_ok FROM actions").fetchone()), (None, None))
        new.close()


class TestOwnTemporaryNamesOnly(_Rules):
    def test_unrelated_partial_files_are_left_alone(self):
        q = os.path.join(tempfile.mkdtemp(), "movie.mkv")
        for n in ("movie.mkv.partial", "movie.mkv.123.partial", "movie.mkv.notes.partial"):
            open(os.path.join(os.path.dirname(q), n), "w").close()
        orig = self.files[0]
        engine._put_back(self.con, {"quarantine_path": q, "path": orig, "id": 0, "stage": "quarantining"}, "x",
                         self.ctx.cfg)
        left = sorted(os.listdir(os.path.dirname(q)))
        self.assertEqual(left, ["movie.mkv.notes.partial"])


class TestUpdateCleanup(unittest.TestCase):
    def test_only_framemedic_downloads(self):
        home = tempfile.mkdtemp(prefix="fm-upd-")
        u = os.path.join(home, "updates")
        os.makedirs(os.path.join(u, "update-abc"))
        os.makedirs(os.path.join(u, "update-mine"))
        for p in ("FrameMedic-0.2.0.exe", "holiday.jpg", os.path.join("update-abc", "notes.txt"),
                  os.path.join("update-mine", "FrameMedic-Setup-0.2.0.exe")):
            open(os.path.join(u, p), "w").close()
        old = time.time() - 7200                         # left alone for two hours
        for dd in ("update-abc", "update-mine"):
            os.utime(os.path.join(u, dd), (old, old))
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}), mock.patch.object(updater, "current_exe",
                                                                                       return_value=None):
            updater.cleanup_after_update()
        self.assertEqual(sorted(os.listdir(u)), ["holiday.jpg", "update-abc"])


class TestMultiEpisodeWarning(_Rules):
    def test_superseded_multi_episode_originals_always_warn(self):
        self.con.execute("INSERT INTO actions(pkey, path, item_key, item_ids, status, quarantine_path, created, updated) "
                         "VALUES('m', 'm', 'c1:1,2', '[1, 2]', 'superseded', 'q', 0, 0)")
        self.con.commit()
        a = self.con.execute("SELECT * FROM actions WHERE pkey='m'").fetchone()
        self.assertIn("several episodes", engine.deletion_risk(self.con, a))


if __name__ == "__main__":
    unittest.main()

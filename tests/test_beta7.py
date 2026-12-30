"""0.2.0-beta.7: the release blockers from the final review."""
import os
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

from framemedic import engine, paths, store  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestImportsAreDisplayOnly(unittest.TestCase):
    def test_imported_rows_keep_their_stage_and_lose_their_power(self):
        d = tempfile.mkdtemp(prefix="fm-imp3-")
        old = os.path.join(d, "old.db")
        con = store.connect(old)
        con.execute("INSERT INTO actions(pkey, path, item_key, status, stage, quarantine_path, verified_at, auto_attempt, "
                    "created, updated) VALUES('a', 'a', 'c1:1', 'purged', 'searched', 'q', 5, 5, 0, 0)")
        con.execute("INSERT INTO actions(pkey, path, item_key, status, stage, quarantine_path, created, updated) "
                    "VALUES('b', 'b', 'c1:2', 'in_progress', 'deleting', 'q2', 0, 0)")
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, user_override) VALUES('f', 'f', 'r', 1, 1, 'replace')")
        con.commit()
        con.close()
        new = store.connect(os.path.join(d, "new.db"))
        store.import_database(new, old)
        rows = {r["pkey"]: r for r in new.execute("SELECT * FROM actions").fetchall()}
        self.assertTrue(rows["a"]["item_key"].startswith("imported:"))     # never evidence for live items
        self.assertIsNone(rows["a"]["auto_attempt"])
        self.assertEqual((rows["b"]["status"], rows["b"]["stage"]), ("needs_attention", "deleting"))
        self.assertIsNone(new.execute("SELECT user_override FROM files WHERE pkey='f'").fetchone()[0])
        new.close()


class TestConfirmedByArr(_Rules):
    def _arrived(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime,
                                                                time.time() + 5))
        self.con.execute("UPDATE actions SET status='needs_attention', stage='searched', new_path=?, arrived_at=?",
                         (new, time.time()))
        self.con.commit()
        return a, new

    def test_no_promotion_unless_sonarr_says_its_the_items_file(self):
        a, new = self._arrived()
        self.arr.listed = os.path.join(self.lib, "Show", "something else.mkv")
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")
        self.ctx.arrs = {}                                   # no connection at all
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")


class TestDeletionIdentity(_Rules):
    def test_ready_to_delete_uses_the_file_seen_at_the_click(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        seen = {a["id"]: quick_id(a["quarantine_path"])}
        with open(a["quarantine_path"], "wb") as fh:         # changes while the dialogs are open
            fh.write(b"a different file")
        res = engine.request_deletion(self.con, self.ctx, [a["id"]], risky_ok=[a["id"]], seen=seen)
        self.assertEqual(res["kept"], [a["id"]])
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_rollback_keeps_a_different_file_with_the_same_size_and_time(self):
        q = os.path.join(tempfile.mkdtemp(), "x.mkv")
        orig = self.files[0]
        with open(q, "wb") as fh:
            fh.write(b"z" * os.path.getsize(orig))            # same size...
        st = os.stat(orig)
        os.utime(q, (st.st_atime, st.st_mtime))               # ...same time, different content
        r = engine._put_back(self.con, {"quarantine_path": q, "path": orig, "id": 0, "stage": "quarantining"}, "x",
                         self.ctx.cfg)
        self.assertTrue(os.path.exists(q))
        self.assertEqual(r, "kept")


class TestBrakeYouReviewed(unittest.TestCase):
    def test_a_newer_brake_stays_on(self):
        home = tempfile.mkdtemp(prefix="fm-brk-")
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}):
            with open(paths.brake_file(), "w", encoding="utf-8") as fh:
                fh.write("old brake\nsignature: a\n")
            shown = engine.brake_text()
            with open(paths.brake_file(), "w", encoding="utf-8") as fh:   # a scan sets a newer one meanwhile
                fh.write("new brake\nsignature: b\n")
            self.assertFalse(engine.release_brake(reviewed=shown))
            self.assertTrue(os.path.exists(paths.brake_file()))
            self.assertTrue(engine.release_brake(reviewed=engine.brake_text()))


if __name__ == "__main__":
    unittest.main()

"""0.2.0-beta.6: the last round of fixes before testing."""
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

from framemedic import engine, settings, store, updater  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestRepairV3(unittest.TestCase):
    def test_every_count_based_verdict_is_checked_again(self):
        d = tempfile.mkdtemp(prefix="fm-db3-")
        db = os.path.join(d, "library.db")
        con = store.connect(db)
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_detail, verdict) "
                    "VALUES('new.mkv', 'new.mkv', 'r', 1, 1, 'ok', 'corrupt', '126 decode errors e.g. [hevc] PPS changed', "
                    "'corrupt')")
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_detail, verdict) "
                    "VALUES('real.mkv', 'real.mkv', 'r', 1, 1, 'ok', 'corrupt', 'no frames decode at 3.0min', 'corrupt')")
        con.execute("INSERT INTO actions(pkey, path, status, stage, new_path, created, updated) "
                    "VALUES('old.mkv', 'old.mkv', 'superseded', 'searched', 'new.mkv', 0, 0)")
        con.execute("PRAGMA user_version=2")
        con.commit()
        con.close()
        con = store.connect(db)
        self.assertIsNone(con.execute("SELECT deep_status FROM files WHERE pkey='new.mkv'").fetchone()[0])
        self.assertEqual(con.execute("SELECT verdict FROM files WHERE pkey='real.mkv'").fetchone()[0], "corrupt")
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        con.close()


class TestPausedItemsComplete(_Rules):
    def test_a_paused_item_whose_new_copy_passes_completes(self):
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
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC, after it arrived
        self.con.commit()
        self.arr.listed = new                          # Sonarr/Radarr confirm it's the item's file
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "verified")


class TestNoFingerprintNoAutomaticDeletion(_Rules):
    def test_older_entries_wait_for_you_and_ready_to_delete_uses_the_clicked_file(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',9,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        self.con.execute("UPDATE actions SET status='verified', new_path=?, verified_at=?, verified_size=?, "
                         "verified_mtime=?, verified_qid=?, quarantine_qid=NULL",
                         (new, time.time() - 60 * 86400, st.st_size, st.st_mtime, quick_id(new)))
        _testenv.prove_verified(self.con)   # verified the way this version does
        self.con.commit()
        self.arr.listed = new
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))        # no fingerprint: not deleted automatically
        res = engine.request_deletion(self.con, self.ctx, [a["id"]])
        self.assertEqual(res["deleted"], 1)                          # but yours to delete
        self.assertFalse(os.path.exists(a["quarantine_path"]))

    def test_a_file_swapped_after_your_click_is_kept(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        with engine.RunLock(wait=1):
            engine.request_deletion(self.con, self.ctx, [a["id"]], risky_ok=[a["id"]])
        with open(a["quarantine_path"], "wb") as fh:
            fh.write(b"something else entirely")
        with engine.RunLock(wait=1):
            res = engine.delete_requested(self.con, self.ctx)
        self.assertEqual(res["kept"], [a["id"]])
        self.assertTrue(os.path.exists(a["quarantine_path"]))


class TestImportsAreInert(unittest.TestCase):
    def test_imported_replacements_need_review(self):
        d = tempfile.mkdtemp(prefix="fm-imp2-")
        old = os.path.join(d, "old.db")
        con = store.connect(old)
        for st in ("in_progress", "verified", "purged"):
            con.execute("INSERT INTO actions(pkey, path, status, stage, quarantine_path, created, updated) "
                        "VALUES(?, ?, ?, 'quarantining', 'q', 0, 0)", (st, st, st))
        con.commit()
        con.close()
        new = store.connect(os.path.join(d, "new.db"))
        store.import_database(new, old)
        rows = dict(new.execute("SELECT pkey, status FROM actions").fetchall())
        self.assertEqual(rows, {"in_progress": "needs_attention", "verified": "needs_attention", "purged": "purged"})
        new.close()


class TestGitHubOnly(unittest.TestCase):
    def test_saved_update_details_cant_point_elsewhere(self):
        info = {"version": "9.9.9", "exe_url": "https://evil.example/FrameMedic.exe",
                "sha_url": "https://evil.example/FrameMedic.exe.sha256", "size": 1}
        with self.assertRaises(updater.UpdateError):
            updater.download(info, opener=lambda u: (_ for _ in ()).throw(AssertionError("must not fetch")))
        with self.assertRaises(updater.UpdateError):
            updater._get("https://evil.example/x")


class TestQuarantineCandidates(_Rules):
    def test_a_file_inside_a_quarantine_folder_is_never_picked(self):
        self.confirm(CORRUPT)
        with mock.patch.object(settings, "in_quarantine", lambda s, p: True):
            out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertEqual(self.arr.writes, [])


if __name__ == "__main__":
    unittest.main()

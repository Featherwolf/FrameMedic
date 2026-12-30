"""0.3.0-beta.15, the fourth review's part A follow-ups (no release blockers).

A later check of the same, unchanged replacement keeps its verification (the quarantine period doesn't start
again); a malformed answer from Sonarr/Radarr about a file record or the download queue is "couldn't
confirm", never a crash; when neither the original nor its copy in quarantine can be seen, nothing is decided
(never "rolled back"); and a "replace" mark withdrawn, or a verdict cleared, meanwhile stops the move."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, engine, store  # noqa: E402
from framemedic.util import key_of  # noqa: E402


class _Db(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r6-")
        self.con = store.connect()

    def tearDown(self):
        self.con.close()
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestALaterCheckKeepsTheVerification(_Db):
    def _setup(self, verdict="ok", seq=7, bound=True):
        new = r"D:\TV\Show\Show - S01E01 new.mkv"
        proof = store.check_proof(seq, "QID", "ok")
        self.con.execute("INSERT INTO files(pkey, path, verdict, deep_status, local_deep_qid, local_deep_seq, "
                         "local_deep_proof) VALUES(?,?,?,?,?,?,?)", (key_of(new), new, verdict, "ok", "QID", seq, proof))
        cur = self.con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated, verified_qid, "
                               "arrival_seq, verified_seq, verified_proof) VALUES(?,?,?,?,?,?,?,?,?,?)",
                               ("k", r"D:\TV\Show\Show - S01E01.mkv", "verified", new, 1, 1, "QID", 3, 5, "x"))
        aid = cur.lastrowid
        # recorded by this version when it verified the replacement with check 5
        self.con.execute("UPDATE actions SET verified_proof=? WHERE id=?",
                         (store.verification_proof(aid, 3, 5, "QID") if bound else "a proof an older version left", aid))
        self.con.commit()
        return self.con.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()

    def test_a_later_check_of_this_version_is_bound_to(self):
        a = self._setup()
        self.assertTrue(engine._rebind_later_check(self.con, a))
        got = self.con.execute("SELECT verified_seq, verified_proof FROM actions WHERE id=?", (a["id"],)).fetchone()
        self.assertEqual(tuple(got), (7, store.verification_proof(a["id"], 3, 7, "QID")))

    def test_only_a_verification_this_version_recorded(self):
        self.assertFalse(engine._rebind_later_check(self.con, self._setup(bound=False)))

    def test_only_a_good_check_after_the_arrival(self):
        self.assertFalse(engine._rebind_later_check(self.con, self._setup(verdict="corrupt")))

    def test_not_a_check_from_before_the_arrival(self):
        self.assertFalse(engine._rebind_later_check(self.con, self._setup(seq=2)))


class TestMalformedAnswers(unittest.TestCase):
    def test_a_file_record_that_isnt_a_record_is_couldnt_confirm(self):
        arr = mock.Mock(spec=["file_record", "name", "kind"])
        arr.name, arr.kind = "Sonarr", "sonarr"
        arr.file_record.return_value = ["not", "a", "record"]
        why = engine._arr_changed(arr, {"file_id": 3, "parent_id": 1, "item_ids": [5]},
                                  {"path": r"D:\x.mkv", "size": 5})
        self.assertIn("couldn't confirm", why)

    def test_a_queue_answer_that_isnt_a_page_is_an_api_error(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:8989", "k" * 32)
        with mock.patch.object(arr, "call", return_value=["not a page"]):
            with self.assertRaises(clients.ApiError):
                arr.queued_ids()


class TestNothingDecidedWhenNeitherCopyIsVisible(_Db):
    def _action(self, orig, q, stage="quarantined"):
        cur = self.con.execute("INSERT INTO actions(pkey, path, quarantine_path, status, created, updated, stage) "
                               "VALUES(?,?,?,?,?,?,?)", ("k", orig, q, "in_progress", 1, 1, stage))
        return self.con.execute("SELECT * FROM actions WHERE id=?", (cur.lastrowid,)).fetchone()

    def _status(self, a):
        return self.con.execute("SELECT status FROM actions WHERE id=?", (a["id"],)).fetchone()[0]

    def test_a_quarantine_drive_out_of_reach_decides_nothing(self):
        gone = tempfile.mkdtemp(prefix="fm-b15r6-g-")
        free = next((d for d in "QRSTUVWXYZ" if not os.path.exists(d + ":\\")), None)
        if not free:
            self.skipTest("no unused drive letter")
        for orig in (os.path.join(gone, "orig.mkv"), __file__):          # original missing, or a file there
            a = self._action(orig, free + r":\FrameMedic-quarantine\orig.mkv")
            self.assertEqual(engine._put_back(self.con, a, "rolled back", {"general": {"roots": {}}}), "unknown")
            self.assertEqual(self._status(a), "in_progress")

    def test_neither_copy_on_reachable_drives_is_never_rolled_back(self):
        gone = tempfile.mkdtemp(prefix="fm-b15r6-g-")
        a = self._action(os.path.join(gone, "orig.mkv"), os.path.join(gone, "q", "orig.mkv"))
        self.assertEqual(engine._put_back(self.con, a, "x", {"general": {"roots": {}}}), "kept")
        self.assertEqual(self._status(a), "needs_attention")

    def test_nothing_moved_yet_and_the_original_gone_is_settled(self):
        gone = tempfile.mkdtemp(prefix="fm-b15r6-g-")
        a = self._action(os.path.join(gone, "orig.mkv"), os.path.join(gone, "q", "orig.mkv"), stage="start")
        self.assertEqual(engine._put_back(self.con, a, "x", {"general": {"roots": {}}}), "rolled_back")


class TestStillWantedRightBeforeTheMove(_Db):
    def _file(self, override, verdict):
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b15r6-f-"), "a.mkv")
        with open(p, "wb") as fh:
            fh.write(b"x" * 100)
        st = os.stat(p)
        self.con.execute("INSERT INTO files(pkey, path, size, mtime, user_override, verdict) VALUES(?,?,?,?,?,?)",
                         (key_of(p), p, st.st_size, st.st_mtime, override, verdict))
        self.con.commit()
        return {"pkey": key_of(p), "path": p, "size": st.st_size, "mtime": st.st_mtime, "user_override": "replace"}

    def test_a_withdrawn_replace_mark_stops_the_move(self):
        f = self._file(None, "corrupt")
        self.assertTrue(engine._still_the_checked_file(self.con, f, engine.quick_id(f["path"])))

    def test_a_cleared_verdict_stops_the_move(self):
        f = self._file("replace", None)
        self.assertTrue(engine._still_the_checked_file(self.con, f, engine.quick_id(f["path"])))

    def test_still_marked_and_corrupt_goes_ahead(self):
        f = self._file("replace", "corrupt")
        self.assertIsNone(engine._still_the_checked_file(self.con, f, engine.quick_id(f["path"])))


if __name__ == "__main__":
    unittest.main()

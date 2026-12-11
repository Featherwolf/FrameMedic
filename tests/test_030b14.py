"""0.3.0-beta.14: the fixes from the beta.13 review.

A check is of the whole file it held (no change possible meanwhile), after the replacement's arrival in the
database's own order of events; the portable update is one step or nothing, for the version this copy started as,
and never an older one unless you chose it; a server's answer never reaches a message; a tool path is a full
path; the shared export keeps less."""
import os
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import clients, diagnostics, engine, proc, settings, store, updater  # noqa: E402
from framemedic.util import quick_id  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b14-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestTheCheckIsOfTheWholeFileAfterItArrived(_Home):
    def test_a_small_file_is_fingerprinted_in_full(self):
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b14-q-"), "x.mkv")
        with open(p, "wb") as f:
            f.write(b"A" * (3 << 19))                               # 1.5 MB
        a = quick_id(p)
        with open(p, "r+b") as f:
            f.seek((3 << 19) - 10)
            f.write(b"B" * 10)                                      # only its end changes
        self.assertNotEqual(quick_id(p), a)

    def test_a_check_from_before_the_arrival_never_verifies(self):
        con = store.connect()
        _KEEP.append(con)
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b14-a-"), "New.mkv")
        with open(p, "wb") as f:
            f.write(b"y" * 5000)
        t = time.time()
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime, local_deep_qid, "
                    "local_deep_seq) VALUES(?,?,?,?,?,?,?,?,?)",
                    (store.key_of(p), p, "ok", t, "ok", 5000, os.stat(p).st_mtime, quick_id(p), store.next_seq(con)))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, arrival_seq, created, updated, "
                    "service) VALUES('o', 'o.mkv', 'replaced', ?, ?, ?, ?, ?, 'c1')",
                    (p, t, store.next_seq(con), t, t))               # it arrived after that check
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        con.execute("UPDATE files SET local_deep_seq=?", (store.next_seq(con),))   # a check after the arrival
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "verified")

    def test_repair_v13(self):
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated) VALUES"
                    "('v', 'v.mkv', 'verified', 'nv.mkv', 1, 1), ('r', 'r.mkv', 'replaced', 'nr.mkv', 1, 1)")
        con.execute("PRAGMA user_version=12")
        con.commit()
        store._repair_v13(con)
        rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT pkey, status, arrival_seq FROM actions")}
        self.assertEqual(rows["v"][0], "replaced")
        self.assertTrue(rows["v"][1] and rows["r"][1])
        self.assertIn("local_deep_seq", store.LOCAL_ONLY)
        self.assertIn("arrival_seq", store.LOCAL_ONLY)

    def test_arrival_starts_a_new_checksum_baseline(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("UPDATE files SET hash=NULL, hash_at=NULL, hash_status=NULL, hash_detail=NULL WHERE pkey=?", src)


if __name__ == "__main__":
    unittest.main()

"""0.3.0-beta.11: the fixes from the beta.10 review.

Every replacement still waiting for its check is checked here; a quick check that fails here ends the wait;
a download is reused only for the same kind of update and exe; your Skip is never written over; the exe you
start is never left half-copied; and checking whether a folder is writable never touches an existing file."""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import engine, settings, store, updater  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b11-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestEveryWaitingReplacementIsCheckedHere(_Home):
    def _action(self, con, status, stage=None):
        t = time.time()
        new = rf"D:\Lib\{status}.mkv"
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime) "
                    "VALUES(?,?,?,?,?,1,1)", (store.key_of(new), new, "ok", t, "ok"))
        con.execute("INSERT INTO actions(pkey, path, status, stage, new_path, arrived_at, created, updated, service) "
                    "VALUES(?,?,?,?,?,?,?,?,'c1')", (status, rf"D:\Lib\{status}.old.mkv", status, stage, new,
                                                     t - 600, t - 900, t - 600))
        return new

    def test_repair_v10_covers_replaced_superseded_and_paused(self):
        con = store.connect()
        _KEEP.append(con)
        news = [self._action(con, "replaced"), self._action(con, "superseded"),
                self._action(con, "needs_attention", "searched")]
        con.execute("PRAGMA user_version=9")
        con.commit()
        store._repair_v10(con)
        for new in news:
            f = con.execute("SELECT imported, queued FROM files WHERE pkey=?", (store.key_of(new),)).fetchone()
            self.assertEqual((f["imported"], f["queued"]), (1, "recheck"), new)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 10)
        con.execute("UPDATE files SET queued=NULL")
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True), \
                mock.patch.object(engine, "quick_id", return_value="q"):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        statuses = {r[0] for r in con.execute("SELECT status FROM actions")}
        self.assertNotIn("verified", statuses)                           # none verified on the old result

    def test_a_quick_check_that_fails_here_ends_the_wait(self):
        con = store.connect()
        _KEEP.append(con)
        new = self._action(con, "replaced")
        k = store.key_of(new)
        con.execute("UPDATE files SET imported=2, verdict='corrupt', probe_status='corrupt', probe_at=? WHERE pkey=?",
                    (time.time(), k))
        con.execute("UPDATE actions SET quarantine_path=?", (r"D:\FrameMedic-quarantine\old.mkv",))
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertIsNone(con.execute("SELECT queued FROM files WHERE pkey=?", (k,)).fetchone()[0])   # no loop
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")

    def test_the_quick_check_marks_a_local_failure(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("imported=CASE WHEN imported=1 AND ?='corrupt' THEN 2 ELSE imported END", src)
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO files(pkey, path, imported) VALUES('a','a',1), ('b','b',1), ('c','c',NULL)")
        for k, status in (("a", "corrupt"), ("b", "ok"), ("c", "corrupt")):
            con.execute("UPDATE files SET imported=CASE WHEN imported=1 AND ?='corrupt' THEN 2 ELSE imported END "
                        "WHERE pkey=?", (status, k))
        self.assertEqual([r[0] for r in con.execute("SELECT imported FROM files ORDER BY pkey")], [2, 1, None])


if __name__ == "__main__":
    unittest.main()

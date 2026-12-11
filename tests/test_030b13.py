"""0.3.0-beta.13: the fixes from the beta.12 review.

A deep check counts only for the exact file it read; a portable update replaces the exe in one step (never
leaving the launch path empty) and never puts an older offer over a newer exe; sign-in values in server answers
never reach the logs or an export; a tool is never taken from the current folder, and the export runs none."""
import os
import sys
import tempfile
import threading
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
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b13-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestACheckCountsOnlyForTheFileItRead(_Home):
    def test_another_file_with_the_same_size_and_time_is_never_verified(self):
        con = store.connect()
        _KEEP.append(con)
        folder = tempfile.mkdtemp(prefix="fm-b13-f-")
        new = os.path.join(folder, "New.mkv")
        with open(new, "wb") as f:
            f.write(b"A" * 4096)                                   # copy A passes its deep check
        qid_a = quick_id(new)
        t = time.time()
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime, local_deep_at, "
                    "local_deep_qid) VALUES(?,?,?,?,?,?,?,?,?)",
                    (store.key_of(new), new, "ok", t, "ok", 4096, os.stat(new).st_mtime, t, qid_a))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, created, updated, service) "
                    "VALUES('old', 'D:\\\\Lib\\\\Old.mkv', 'replaced', ?, ?, ?, ?, 'c1')", (new, t - 60, t - 120, t - 60))
        con.commit()
        st = os.stat(new)
        with open(new, "wb") as f:
            f.write(b"B" * 4096)                                   # copy B: same size, same time, never checked
        os.utime(new, (st.st_atime, st.st_mtime))
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        a = {"new_path": new, "verified_size": 4096, "verified_mtime": st.st_mtime, "verified_qid": qid_a}
        self.assertFalse(engine._replacement_still_fine(con, a)[0])   # and an original is never removed on it

    def test_the_check_keeps_the_fingerprint_only_if_the_file_didnt_change(self):
        folder = tempfile.mkdtemp(prefix="fm-b13-d-")
        p = os.path.join(folder, "x.mkv")
        with open(p, "wb") as f:
            f.write(b"A" * 4096)
        with mock.patch.object(engine.checks, "deep_check", return_value={"status": "ok", "detail": ""}):
            self.assertEqual(engine._deep_check_of_this_file({}, p, 0, {}, False)["qid"], quick_id(p))

        def changes(*a):
            with open(p, "wb") as f:
                f.write(b"B" * 4096)
            return {"status": "ok", "detail": ""}
        with mock.patch.object(engine.checks, "deep_check", side_effect=changes):
            self.assertIsNone(engine._deep_check_of_this_file({}, p, 0, {}, False)["qid"])

    def test_repair_v12_reopens_verified_replacements(self):
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated) "
                    "VALUES('o', 'o.mkv', 'verified', 'n.mkv', 1, 1)")
        con.execute("PRAGMA user_version=11")
        con.commit()
        store._repair_v12(con)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        self.assertIn("local_deep_qid", store.LOCAL_ONLY)


if __name__ == "__main__":
    unittest.main()

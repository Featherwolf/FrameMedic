"""0.3.0-beta.15, part A of its third review (an independent Claude reviewer, as Codex's filter stopped that part).

Only the file the fresh check read is ever moved: a good copy put at the path during the check is left alone,
by the hold path (no Sonarr/Radarr) and by replacement alike; a re-check asked for while Sonarr/Radarr is
being asked stops the move; a hold finished after an interruption can be restored; and a malformed record
from Sonarr/Radarr is an API error that skips the item, never one that stops the run."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, clients, engine, settings  # noqa: E402
from framemedic.util import key_of  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


def _swap_in_good_copy(path):
    """Put a different file of the same size and time at `path` (a good copy, or a rewrite in place)."""
    st = os.stat(path)
    with open(path, "wb") as fh:
        fh.write(b"G" * st.st_size)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


class _DuringTheCheck(_Rules):
    def confirm_and_swap(self):
        """The fresh check finds the damage, and meanwhile a good copy takes the file's place."""
        checks.probe = lambda cfg, p: {"status": "ok", "detail": "", "duration": 1200.0, "info": {}}

        def deep(cfg, p, *a):
            _swap_in_good_copy(p)
            return CORRUPT
        checks.deep_check = deep

    def _disconnect(self):
        s = settings.load()
        s["connections"][0]["connected"] = False
        s["replace"]["without_arr"] = "quarantine"
        settings.save(s)
        self.ctx = engine.Context(settings.load())


class TestOnlyTheCheckedFileMoves(_DuringTheCheck):
    def test_hold_leaves_a_file_that_took_its_place(self):
        self._disconnect()
        self.confirm_and_swap()
        out = self.plan(limit=1)
        self.assertEqual(out[0]["outcome"], "skipped", out)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        with open(out[0]["path"], "rb") as fh:
            self.assertTrue(fh.read().startswith(b"G"))            # the good copy is still in the library

    def test_replacement_leaves_a_file_that_took_its_place(self):
        self.confirm_and_swap()
        out = self.plan(limit=1)
        self.assertEqual(out[0]["outcome"], "skipped", out)
        self.assertEqual(self.arr.writes, [])                    # Sonarr/Radarr wasn't touched
        self.assertTrue(all(os.path.exists(f) for f in self.files))

    def test_hold_still_works_when_nothing_changed(self):
        self._disconnect()
        self.confirm(CORRUPT)
        self.assertEqual(self.plan(limit=1)[0]["outcome"], "held")


class TestStillWantedRightBeforeTheMove(_Rules):
    def _row(self, i=2):
        return dict(self.con.execute("SELECT * FROM files WHERE pkey=?", (key_of(self.files[i]),)).fetchone())

    def test_a_recheck_asked_for_during_the_lookup_stops_the_replacement(self):
        f = self._row()
        m = {"parent_id": 1, "item_ids": [5], "file_id": 3, "label": "Show S01E03"}

        def lookup(*a):
            self.con.execute("UPDATE files SET queued='recheck' WHERE pkey=?", (f["pkey"],))
            self.con.commit()
            return {"id": 1}
        self.arr.find_grab = lookup
        res = engine.replace_one(self.con, self.ctx, self.arr, f, m, "c1", "bad", "c1:5", 1, "2026-01-01")
        self.assertNotEqual(res.get("outcome"), "replaced", res)
        self.assertTrue(os.path.exists(f["path"]))
        self.assertEqual(self.arr.writes, [])

    def test_a_file_marked_to_keep_isnt_held(self):
        f = self._row()
        self.con.execute("UPDATE files SET user_override='ignore' WHERE pkey=?", (f["pkey"],))
        self.con.commit()
        res = engine.hold_one(self.con, self.ctx, f, "bad", "2026-01-01")
        self.assertEqual(res["outcome"], "skipped")
        self.assertTrue(os.path.exists(f["path"]))

    def test_an_interrupted_hold_can_be_restored(self):
        f = self._row(1)
        q = engine.quarantine_path_for(self.ctx.cfg, f["path"], "2026-12-10")
        aid = engine._record(self.con, f, None, "", "bad", q, "in_progress", 1, "", f"hold:{f['pkey']}",
                             stage="quarantining")
        self.con.execute("UPDATE actions SET quarantine_qid=? WHERE id=?", (engine.quick_id(f["path"]), aid))
        engine.mark_quarantine_dir(self.ctx.cfg, q)
        os.rename(f["path"], q)                               # the move happened, then the power went
        engine.recover_interrupted_replacements(self.con, self.ctx)
        a = self.con.execute("SELECT status, quarantine_qid FROM actions WHERE id=?", (aid,)).fetchone()
        self.assertEqual(a["status"], "held")
        self.assertTrue(a["quarantine_qid"])
        self.assertIn("Restored", engine.restore_action(self.con, self.ctx, aid))
        self.assertTrue(os.path.exists(f["path"]))


class TestMalformedRecords(unittest.TestCase):
    def test_a_record_missing_a_field_is_an_api_error(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:8989", "k" * 32)
        with mock.patch.object(arr, "series", return_value=[{"title": "no path here"}]):
            with self.assertRaises(clients.ApiError):
                arr.match(r"D:\TV\Show\Show - S01E01.mkv")
        movies = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        with mock.patch.object(movies, "call", return_value={"id": 5, "hasFile": True, "movieFile": {}}):
            with self.assertRaises(clients.ApiError):           # an answer that can't be read: never a crash
                movies.current_file(5, [5])


if __name__ == "__main__":
    unittest.main()

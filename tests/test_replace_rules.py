"""What has to be true before FrameMedic moves or deletes anything."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import checks, engine, paths, settings, store  # noqa: E402
from framemedic.util import key_of  # noqa: E402
from test_resume import _HomeCase  # noqa: E402

CORRUPT = {"status": "corrupt", "detail": "decode errors", "errors": 9}


class Arr:
    """A Sonarr stand-in that records every write."""

    def __init__(self, files, size=None, ambiguous=False):
        self.files, self.size, self.ambiguous = files, size, ambiguous
        self.writes, self.name, self.kind, self.listed = [], "Sonarr", "sonarr", None

    def match(self, path):
        if self.ambiguous:
            return {"ambiguous": True, "label": "Show"}
        return {"parent_id": 1, "file_id": 10 + self.files.index(path), "item_ids": [100 + self.files.index(path)],
                "monitored": True, "label": os.path.basename(path),
                "size": self.size if self.size is not None else os.path.getsize(path)}

    def queued_ids(self):
        return set()

    def delete_file(self, fid):
        self.writes.append(("delete", fid))

    def ensure_monitored(self, ids):
        self.writes.append(("monitor", ids))

    def search(self, ids):
        self.writes.append(("search", ids))

    def blocklist_release_of(self, *a):
        self.writes.append(("blocklist",))
        return "blocklisted"

    def current_file(self, parent_id, ids):
        return self.listed


def _rename_retrying(a, b):
    """Rename a test folder FrameMedic has just written to: Windows (its file scanner) can hold a just-written
    folder for a moment, which is no part of what's being tested."""
    for i in range(20):
        try:
            return os.rename(a, b)
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.1)


class _Rules(_HomeCase):
    def setUp(self):
        super().setUp()
        self.ctx = engine.Context(settings.load())
        self.con = store.connect()
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET probe_status='ok', probe_at=?, deep_status='corrupt', deep_at=?, "
                         "deep_detail='decode errors'", (time.time(), time.time()))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        for r in self.con.execute("SELECT * FROM files").fetchall():
            store.refresh_verdict(self.con, r["pkey"])
        self.con.commit()
        self.arr = Arr(self.files)
        self.ctx.arrs = {"c1": self.arr}

    def plan(self, limit=1):
        return engine.plan_replacements(self.con, self.ctx, act=True, limit=limit)

    def confirm(self, result):
        checks.probe = lambda cfg, p: {"status": "ok", "detail": "", "duration": 1200.0, "info": {}}
        checks.deep_check = lambda *a: result


class TestBeforeMoving(_Rules):
    def test_confirmed_damage_is_quarantined_then_deleted_in_arr(self):
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        moved = [f for f in self.files if not os.path.exists(f)]
        self.assertEqual(len(moved), 1)
        q = self.con.execute("SELECT quarantine_path FROM actions").fetchone()[0]
        self.assertTrue(q.startswith(self.qroot) and os.path.exists(q))   # moved, not deleted
        # the download it came from is blocklisted once its record is deleted (0.4.0: from the first replacement)
        self.assertEqual([w[0] for w in self.arr.writes], ["delete", "blocklist", "monitor", "search"])

    def test_fresh_check_that_passes_leaves_the_file_alone(self):
        self.confirm({"status": "ok", "detail": "", "errors": 0})
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertTrue(all(os.path.exists(f) for f in self.files))
        self.assertEqual(self.arr.writes, [])
        self.assertEqual(self.con.execute("SELECT queued FROM files WHERE pkey=?",
                                          (key_of(out[0]["path"]),)).fetchone()[0], "recheck")

    def test_a_read_failure_is_not_confirmation(self):
        self.confirm({"status": "error", "detail": "couldn't read the file", "errors": 0})
        self.assertEqual(self.plan()[0]["outcome"], "skipped")
        self.assertEqual(self.arr.writes, [])

    def test_queued_recheck_wins(self):
        self.con.execute("UPDATE files SET queued='recheck'")
        self.con.commit()
        self.confirm(CORRUPT)
        self.assertEqual(self.plan(), [])
        self.assertEqual(self.arr.writes, [])

    def test_changed_file_is_not_touched(self):
        self.confirm(CORRUPT)
        for f in self.files:
            with open(f, "ab") as fh:
                fh.write(b"more")
        self.assertEqual(self.plan()[0]["outcome"], "skipped")
        self.assertEqual(self.arr.writes, [])

    def test_size_mismatch_and_ambiguity_are_refused(self):
        self.confirm(CORRUPT)
        self.arr.size = 1
        self.assertEqual(self.plan()[0]["outcome"], "needs_attention")
        self.arr.size, self.arr.ambiguous = None, True
        self.assertEqual(self.plan()[0]["outcome"], "needs_attention")
        self.assertEqual(self.arr.writes, [])
        self.assertTrue(all(os.path.exists(f) for f in self.files))

    def test_safety_brake_stops_everything(self):
        self.confirm(CORRUPT)
        with open(paths.brake_file(), "w") as fh:
            fh.write("test")
        self.assertEqual(self.plan()[0]["outcome"], "braked")
        self.assertEqual(self.arr.writes, [])


class TestWithoutArr(_Rules):
    def _disconnect(self, how):
        s = settings.load()
        s["connections"][0]["connected"] = False
        s["replace"]["without_arr"] = how
        settings.save(s)
        self.ctx = engine.Context(settings.load())
        self.assertEqual(self.ctx.arrs, {})

    def test_report_only_touches_nothing(self):
        self._disconnect("report")
        self.confirm(CORRUPT)
        out = self.plan(limit=50)
        self.assertTrue(out and all(o["outcome"] == "reported" for o in out))
        self.assertTrue(all(os.path.exists(f) for f in self.files))

    def test_hold_moves_to_quarantine_and_never_deletes(self):
        self._disconnect("quarantine")
        self.confirm(CORRUPT)
        out = self.plan(limit=1)
        self.assertEqual(out[0]["outcome"], "held")
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertEqual(a["status"], "held")
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.con.execute("UPDATE actions SET created=0, updated=0")
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)              # long past retention
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        msg = engine.restore_action(self.con, self.ctx, a["id"])
        self.assertIn("Restored", msg)
        self.assertTrue(os.path.exists(a["path"]))


class TestDeletion(_Rules):
    def _replaced(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        self.arr.listed = new
        engine.follow_up_actions(self.con, self.ctx)                # arrived
        return a, new

    def test_only_after_the_new_copy_passed_a_deep_check_of_that_exact_file(self):
        a, new = self._replaced()
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        # an "ok" from a check of another file that was at this path doesn't count
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',1,'ok')", (key_of(new), new, self.lib, 2000, time.time()))
        _testenv.mark_checked_here(self.con, qid="another file")
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        self.con.execute("UPDATE files SET deep_at=? WHERE pkey=?", (time.time() + 1, key_of(new)))
        _testenv.mark_checked_here(self.con)                 # a deep check of this file, made on this PC
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)
        row = self.con.execute("SELECT status, verified_at FROM actions").fetchone()
        self.assertEqual(row[0], "verified")
        self.assertTrue(os.path.exists(a["quarantine_path"]))       # retention starts now
        # retention counted from verification, not from when the replacement started
        self.con.execute("UPDATE actions SET created=0")
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.con.execute("UPDATE actions SET verified_at=?", (time.time() - 15 * 86400,))
        self.con.commit()
        with open(paths.brake_file(), "w") as fh:                   # never while the brake is on
            fh.write("test")
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        os.remove(paths.brake_file())
        engine.follow_up_actions(self.con, self.ctx)
        self.assertFalse(os.path.exists(a["quarantine_path"]))
        with open(os.path.join(paths.log_dir(), "deletions.log"), encoding="utf-8") as fh:
            line = fh.read()
        self.assertIn("DELETED", line)
        self.assertIn(a["quarantine_path"], line)
        self.assertIn(new, line)


class TestOfflineFolder(_HomeCase):
    def test_offline_folder_is_skipped_and_its_files_kept(self):
        ctx = engine.Context(settings.load())
        con = store.connect()
        engine.sync_inventory(con, ctx)
        n = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        s = settings.load()
        s["folders"] = [{"path": os.path.join(tempfile.gettempdir(), "fm-does-not-exist-xyz"), "enabled": True}]
        settings.save(s)
        ctx = engine.Context(settings.load())
        st = engine.sync_inventory(con, ctx)
        self.assertEqual(len(st["offline"]), 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files").fetchone()[0], n)
        # the library itself going offline: its files are kept, not treated as deleted
        _rename_retrying(self.lib, self.lib + "-away")
        try:
            s["folders"] = [{"path": tempfile.mkdtemp(prefix="fm-other-"), "enabled": True}]
            with open(os.path.join(s["folders"][0]["path"], "a.mkv"), "wb") as fh:
                fh.write(b"z" * 100)
            settings.save(s)
            st = engine.sync_inventory(con, engine.Context(settings.load()))
            self.assertIn(os.path.normpath(self.lib), [os.path.normpath(p) for p in st["offline"]])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE root=?",
                                         (os.path.normpath(self.lib),)).fetchone()[0], n)
        finally:
            _rename_retrying(self.lib + "-away", self.lib)


if __name__ == "__main__":
    unittest.main()

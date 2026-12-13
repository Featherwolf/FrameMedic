"""0.2.0-beta.3: brakes against repeated false positives and the third review's fixes."""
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

from framemedic import checks, engine, paths, proc, settings, store  # noqa: E402
from framemedic.util import key_of  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402

BY_COUNT = {"status": "corrupt", "detail": "40 decode errors e.g. [hevc @ 0x1f2e] Invalid NAL unit size (123 > 45)",
            "errors": 40, "basis": "errors"}


class TestPauseAfterAFailedReplacement(_Rules):
    def _arrived_and_bad(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"]                                       # Sonarr imported the new copy at the same path
        with open(new, "wb") as fh:
            fh.write(b"n" * 3000)
        self.arr.listed = new
        engine.follow_up_actions(self.con, self.ctx)        # arrived
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET probe_status='ok', probe_at=?, deep_status='corrupt', deep_at=?, "
                         "deep_detail='decode errors' WHERE pkey=?", (time.time() + 5, time.time() + 5, key_of(new)))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        store.refresh_verdict(self.con, key_of(new))
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)
        return self.con.execute("SELECT * FROM actions").fetchone(), new

    def test_paused_and_both_copies_kept(self):
        a, new = self._arrived_and_bad()
        self.assertEqual(a["status"], "needs_attention")
        self.assertTrue(os.path.exists(a["quarantine_path"]) and os.path.exists(new))
        self.arr.writes.clear()
        self.ctx.cfg["arr"]["blocklist_first"] = False     # (so any blocklisting here would be a retry of this one)
        out = self.plan(limit=50)
        mine = [o for o in out if key_of(o["path"]) == key_of(new)]
        self.assertTrue(all(o["outcome"] == "skipped" for o in mine))      # left alone (or not even a candidate)
        self.assertNotIn("blocklist", [w[0] for w in self.arr.writes])


class TestSameKindOfErrorBrake(_Rules):
    def setUp(self):
        super().setUp()
        self.con.execute("UPDATE files SET deep_detail=?", (BY_COUNT["detail"],))
        self.con.commit()
        self.confirm(CORRUPT)

    def test_three_files_with_the_same_message_brake_everything(self):
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "braked")
        self.assertEqual(self.arr.writes, [])
        self.assertTrue(all(os.path.exists(f) for f in self.files))

    def test_releasing_accepts_that_kind_of_message(self):
        self.plan()
        self.assertTrue(engine.release_brake())
        out = self.plan()
        self.assertNotEqual(out[0]["outcome"], "braked")


class TestIndependentConfirmation(_Rules):
    def test_a_count_only_verdict_needs_a_plain_cpu_decode_to_agree(self):
        checks.probe = lambda cfg, p: {"status": "ok", "detail": "", "duration": 1200.0, "info": {"video_index": 0}}
        checks.deep_check = lambda *a: dict(BY_COUNT)
        self.con.execute("UPDATE files SET deep_detail='x'")       # no signature brake here
        self.con.commit()
        with mock.patch.object(checks, "confirm_errors", return_value=0):
            out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertIn("plain CPU decode", out[0]["note"])
        self.assertEqual(self.arr.writes, [])
        self.con.execute("UPDATE files SET queued=NULL")
        self.con.commit()
        with mock.patch.object(checks, "confirm_errors", return_value=30):
            out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced")


class TestBeforeTheDelete(_Rules):
    def test_a_file_appearing_at_the_original_path_stops_the_delete(self):
        self.confirm(CORRUPT)
        real = self.arr.file_record if hasattr(self.arr, "file_record") else None

        def record(fid):
            for f in self.files:                                # a new import lands right now
                if not os.path.exists(f):
                    with open(f, "wb") as fh:
                        fh.write(b"new")
            return None if real is None else real(fid)
        self.arr.queued_ids = lambda: record(0) or set()
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertNotIn("delete", [w[0] for w in self.arr.writes])
        a = self.con.execute("SELECT status, quarantine_path FROM actions").fetchone()
        self.assertEqual(a[0], "needs_attention")
        self.assertTrue(os.path.exists(a[1]))

    def test_quarantine_destination_is_never_shared(self):
        p = os.path.join(tempfile.mkdtemp(), "x.mkv")
        self.assertEqual(engine.unique_path(p), p)
        open(p, "w").close()
        self.assertTrue(engine.unique_path(p).endswith("x (2).mkv"))


class TestReportOnlyTracking(_Rules):
    def test_arrivals_and_checks_are_followed_but_nothing_deleted(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        self.arr.listed = new
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime,
                                                                time.time() + 5))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        self.con.execute("UPDATE actions SET created=0")
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        row = self.con.execute("SELECT status, verified_size FROM actions").fetchone()
        self.assertEqual((row[0], row[1]), ("verified", 2000))
        self.con.execute("UPDATE actions SET verified_at=?", (time.time() - 60 * 86400,))
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        self.assertTrue(os.path.exists(a["quarantine_path"]))       # Report only never deletes


class TestVerifiedFileIdentity(_Rules):
    def test_a_different_file_at_the_same_path_restarts_the_clock(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime, 1))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        self.con.execute("UPDATE actions SET status='verified', new_path=?, verified_at=?, verified_size=?, "
                         "verified_mtime=?", (new, time.time() - 60 * 86400, 1500, st.st_mtime))   # B was 1500 bytes
        _testenv.prove_verified(self.con)   # verified the way this version does
        self.con.commit()
        self.arr.listed = new                          # Sonarr/Radarr confirm the path is the item's file
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "replaced")


class TestOwnershipAndFolders(unittest.TestCase):
    def test_outside_every_folder_is_not_scan_only(self):
        s = settings.load(os.path.join(tempfile.mkdtemp(), "settings.json"))
        lib = tempfile.mkdtemp(prefix="fm-o-")
        s["folders"] = [{"path": lib, "enabled": True}]
        self.assertEqual(settings.owner_of(s, os.path.join(lib, "a.mkv")), "")
        self.assertIsNone(settings.owner_of(s, os.path.join(tempfile.mkdtemp(), "b.mkv")))

    def test_quarantine_folders_cant_be_libraries(self):
        s = settings.load(os.path.join(tempfile.mkdtemp(), "settings.json"))
        q = os.path.join(tempfile.mkdtemp(), "FrameMedic-quarantine")
        os.makedirs(q)
        self.assertIn("quarantine", settings.folder_overlap(s, q))
        s["replace"].update(quarantine_location="folder", quarantine_folder=q)
        self.assertIn("quarantine", settings.folder_overlap(s, os.path.join(q, "sub")))


class TestReadsThatFail(unittest.TestCase):
    def test_a_packet_read_that_failed_part_way_proves_nothing(self):
        cfg = {"general": {"ffprobe": "ffprobe"}}
        with mock.patch.object(checks, "run_tool", return_value=(1, "0,12.0\n1,12.5\n", "I/O error", False)):
            self.assertIsNone(checks._last_packets(cfg, "x.mkv", 3600.0))

    def test_no_setup_running_normally(self):
        self.assertFalse(proc.setup_running())


if __name__ == "__main__":
    unittest.main()

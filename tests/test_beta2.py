"""0.2.0-beta.2: the fixes from the second adversarial review. Everything here stays inside temporary
folders and touches no real service, vault or scheduled task."""
import errno
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import checks, clients, engine, paths, settings, store, whatsnew, winfile  # noqa: E402
from framemedic.util import key_of  # noqa: E402
from test_replace_rules import CORRUPT, Arr, _Rules  # noqa: E402
from test_resume import _HomeCase  # noqa: E402

_real_rename = os.rename


def cross_drive_rename(src, dst):
    """os.rename as if src and dst were on different drives (only for the library -> quarantine move)."""
    if not src.endswith(".partial") and ".partial" not in dst:
        raise OSError(errno.EXDEV, "not the same device")
    return _real_rename(src, dst)


def _not_same_drive(self, dest, replace=False):
    raise OSError(17, "not the same device")       # ERROR_NOT_SAME_DEVICE, as Windows answers across drives


def across_drives():
    """A move as if the library and quarantine were on different drives (Windows tries a same-drive rename
    through the held file first; the copy across drives follows)."""
    return mock.patch.object(winfile.Handle, "rename", _not_same_drive)


class TestSafeMove(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="fm-move-")
        self.src = os.path.join(self.d, "lib", "a.mkv")
        os.makedirs(os.path.dirname(self.src))
        with open(self.src, "wb") as fh:
            fh.write(b"v" * 5000)
        self.dst = os.path.join(self.d, "q", "a.mkv")

    def test_cross_drive_move(self):
        with across_drives():
            engine.safe_move(self.src, self.dst)
        self.assertFalse(os.path.exists(self.src))
        self.assertEqual(os.path.getsize(self.dst), 5000)
        self.assertFalse(os.path.exists(self.dst + ".partial"))

    # On Windows the original is held from the start of a move across drives (nobody else can change it), copied
    # through that hold and deleted through it: these stand in for the copy and the delete at those steps.
    def _chunks_then(self, after):
        real = winfile.copy_file                     # the copy (Windows' own, through the hold), then `after`

        def copy_file(src, dst):
            real(src, dst)
            after()
        return mock.patch.object(winfile, "copy_file", copy_file)

    def test_disk_full_leaves_the_original_and_no_partial(self):
        def full():
            raise OSError(errno.ENOSPC, "No space left on device")
        with across_drives(), self._chunks_then(full):
            with self.assertRaises(OSError):
                engine.safe_move(self.src, self.dst)
        self.assertTrue(os.path.exists(self.src))
        self.assertFalse([n for n in os.listdir(os.path.dirname(self.dst)) if n.endswith(".partial")])
        self.assertFalse(os.path.exists(self.dst))

    def test_never_overwrites_a_file_that_appears_meanwhile(self):
        def someone_writes():
            with open(self.dst, "wb") as fh:
                fh.write(b"someone else's")
        with across_drives(), self._chunks_then(someone_writes):
            with self.assertRaises(OSError):
                engine.safe_move(self.src, self.dst)
        self.assertEqual(open(self.dst, "rb").read(), b"someone else's")
        self.assertTrue(os.path.exists(self.src))
        self.assertFalse([n for n in os.listdir(os.path.dirname(self.dst)) if n.endswith(".partial")])

    def test_original_that_cant_be_removed(self):
        with across_drives(), \
                mock.patch.object(winfile.Handle, "delete", side_effect=PermissionError(errno.EACCES, "in use")):
            with self.assertRaises(engine.SourceNotRemoved) as cm:
                engine.safe_move(self.src, self.dst)
        self.assertTrue(cm.exception.identical)
        self.assertTrue(os.path.exists(self.src) and os.path.exists(self.dst))

    def test_nobody_can_change_the_original_while_its_copied(self):
        blocked = []

        def new_import():                             # a new download trying to land at the same path
            try:
                with open(self.src, "wb") as fh:
                    fh.write(b"new episode")
            except PermissionError:
                blocked.append(True)
        with across_drives(), self._chunks_then(new_import):
            engine.safe_move(self.src, self.dst)
        self.assertEqual(blocked, [True])
        self.assertEqual(open(self.dst, "rb").read(), b"v" * 5000)      # exactly what was there, moved whole


class TestMovesInReplacements(_Rules):
    def test_locked_original_leaves_nothing_behind(self):
        self.confirm(CORRUPT)
        target = self.files[0]
        with across_drives(), \
                mock.patch.object(winfile.Handle, "delete", side_effect=PermissionError(errno.EACCES, "in use")):
            out = self.plan()
        self.assertEqual(out[0]["outcome"], "error")
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertEqual(a["status"], "rolled_back")
        self.assertFalse(os.path.exists(a["quarantine_path"]))      # the duplicate copy is gone
        self.assertTrue(os.path.exists(target))
        self.assertEqual(self.arr.writes, [])

    def test_interrupted_hold_is_finished_not_lost(self):
        f = dict(self.con.execute("SELECT * FROM files WHERE pkey=?", (key_of(self.files[1]),)).fetchone())
        q = engine.quarantine_path_for(self.ctx.cfg, f["path"], "2026-12-10")
        aid = engine._record(self.con, f, None, "", "bad", q, "in_progress", 1, "", f"hold:{f['pkey']}",
                             stage="quarantining")
        self.con.execute("UPDATE actions SET quarantine_qid=? WHERE id=?", (engine.quick_id(f["path"]), aid))
        engine.mark_quarantine_dir(self.ctx.cfg, q)
        os.rename(f["path"], q)                               # the move happened, then the power went
        engine.recover_interrupted_replacements(self.con, self.ctx)
        self.assertEqual(self.con.execute("SELECT status FROM actions WHERE id=?", (aid,)).fetchone()[0], "held")
        self.assertTrue(os.path.exists(q))

    def test_queue_and_record_checked_again_right_before_deleting(self):
        started = []
        checks.probe = lambda cfg, p: {"status": "ok", "detail": "", "duration": 1200.0, "info": {}}

        def deep(*a):
            started.append(1)                                 # a download for it starts during the fresh check
            return CORRUPT
        checks.deep_check = deep
        self.arr.queued_ids = lambda: set(range(100, 112)) if started else set()
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertNotIn("delete", [w[0] for w in self.arr.writes])
        self.assertTrue(os.path.exists(self.files[0]))

    def test_record_that_changed_is_not_deleted(self):
        self.confirm(CORRUPT)
        self.arr.file_record = lambda fid: {"path": r"Z:\other.mkv", "size": 1, "id": fid, "seriesId": 1}
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertNotIn("delete", [w[0] for w in self.arr.writes])
        self.assertTrue(os.path.exists(self.files[0]))

    def test_gateway_timeout_is_checked_not_rolled_back(self):
        self.confirm(CORRUPT)

        def delete(fid):
            self.arr.writes.append(("delete", fid))
            raise clients.ApiError("HTTP 504", 504)           # a proxy gave up, but the delete went through
        self.arr.delete_file = delete
        self.arr.file_record = lambda fid: None if ("delete", fid) in self.arr.writes else \
            {"path": self.files[0], "size": os.path.getsize(self.files[0]) if os.path.exists(self.files[0]) else 1000,
             "id": fid, "seriesId": 1}
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced")
        self.assertIn(("search", [100]), self.arr.writes)

    def test_queued_during_the_fresh_check_wins(self):
        def deep(*a):
            self.con.execute("UPDATE files SET queued='recheck'")  # you pressed "check again" meanwhile
            self.con.commit()
            return CORRUPT
        checks.probe = lambda cfg, p: {"status": "ok", "detail": "", "duration": 1200.0, "info": {}}
        checks.deep_check = deep
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped")
        self.assertEqual(self.arr.writes, [])
        self.assertTrue(all(os.path.exists(f) for f in self.files))

    def test_every_attempt_counts_against_the_limit(self):
        self.confirm(CORRUPT)
        self.arr.delete_file = lambda fid: (_ for _ in ()).throw(clients.ApiError("refused", 409))
        out = self.plan(limit=2)
        self.assertEqual(sum(1 for o in out if o.get("attempted")), 2)
        self.assertEqual(sum(1 for o in out if o["outcome"] == "deferred"), 10)


class TestPurgeNeedsAGoodReplacementNow(_Rules):
    def _verified_long_ago(self):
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
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        from framemedic.util import quick_id
        self.con.execute("UPDATE actions SET status='verified', new_path=?, verified_at=?, verified_size=?, "
                         "verified_mtime=?, verified_qid=?", (new, time.time() - 30 * 86400, st.st_size, st.st_mtime,
                                                              quick_id(new)))
        _testenv.prove_verified(self.con)   # verified the way this version does
        self.con.commit()
        self.arr.listed = new                          # Sonarr/Radarr confirm it's the item's file
        return a, new

    def test_replacement_gone(self):
        a, new = self._verified_long_ago()
        os.remove(new)
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.assertEqual(self.con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")

    def test_replacement_changed_or_bad(self):
        a, new = self._verified_long_ago()
        self.con.execute("UPDATE files SET verdict='corrupt' WHERE pkey=?", (key_of(new),))
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.con.execute("UPDATE files SET verdict='ok' WHERE pkey=?", (key_of(new),))
        self.con.commit()
        with open(new, "ab") as fh:
            fh.write(b"more")
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_still_fine_is_deleted_and_logged(self):
        a, new = self._verified_long_ago()
        engine.follow_up_actions(self.con, self.ctx)
        self.assertFalse(os.path.exists(a["quarantine_path"]))

    def test_superseded_needs_a_later_good_replacement(self):
        a, new = self._verified_long_ago()
        # an earlier cycle's verified action doesn't count for a later bad replacement
        self.con.execute("UPDATE actions SET status='superseded', item_key='c1:1'")
        self.con.execute("INSERT INTO actions(pkey, path, item_key, status, verified_at, new_path, created, updated) "
                         "VALUES('x', 'x', 'c1:1', 'purged', ?, ?, 0, 0)", (time.time() - 40 * 86400, new))
        self.con.execute("UPDATE actions SET id=0 WHERE status='purged'")   # older than the superseded one
        self.con.commit()
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))


class TestFolderOwnership(_HomeCase):
    def test_scan_only_folder_inside_a_connected_one_is_never_sent_to_arr(self):
        s = settings.load()
        inner = os.path.join(self.lib, "Show")
        s["folders"] = [{"path": inner, "enabled": True}]
        settings.save(s)
        s = settings.load()
        self.assertEqual(settings.owner_of(s, self.files[0]), "")
        self.assertEqual(settings.owner_of(s, os.path.join(self.lib, "other.mkv")), "c1")
        con = store.connect()
        engine.sync_inventory(con, engine.Context(s))
        roots = {r[0] for r in con.execute("SELECT DISTINCT root FROM files")}
        self.assertEqual(roots, {os.path.normpath(inner)})        # the innermost folder owns the files

    def test_overlapping_folder_is_refused(self):
        s = settings.load()
        self.assertTrue(settings.folder_overlap(s, os.path.join(self.lib, "Show")))
        self.assertTrue(settings.folder_overlap(s, os.path.dirname(self.lib)))
        self.assertIsNone(settings.folder_overlap(s, tempfile.mkdtemp(prefix="fm-elsewhere-")))

    def test_marked_quarantine_folders_are_never_scanned(self):
        q = os.path.join(self.lib, "old quarantine", "2026-01-01")
        os.makedirs(q)
        with open(os.path.join(q, engine.QUARANTINE_MARK), "w") as fh:
            fh.write("x")
        with open(os.path.join(q, "held.mkv"), "wb") as fh:
            fh.write(b"z" * 100)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        self.assertFalse(con.execute("SELECT 1 FROM files WHERE path LIKE '%held.mkv'").fetchone())

    def test_unreadable_subfolder_doesnt_forget_its_files(self):
        con = store.connect()
        ctx = engine.Context(settings.load())
        engine.sync_inventory(con, ctx)
        n = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        real_scandir = os.scandir

        def denied(p):
            if os.path.normcase(os.path.normpath(str(p))).endswith(os.sep + "show"):
                raise PermissionError(errno.EACCES, "denied")
            return real_scandir(p)
        with mock.patch.object(engine.os, "scandir", denied):
            st = engine.sync_inventory(con, ctx)
        self.assertEqual(st["unreadable_folders"], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files").fetchone()[0], n)


class TestPrune(unittest.TestCase):
    def test_only_marked_dated_folders_in_a_chosen_folder(self):
        q = tempfile.mkdtemp(prefix="fm-chosen-")
        mine = os.path.join(q, "2026-12-01", "D", "x")
        theirs = os.path.join(q, "2026-11-30")
        os.makedirs(mine)
        os.makedirs(theirs)
        with open(os.path.join(q, "2026-12-01", engine.QUARANTINE_MARK), "w") as fh:
            fh.write("x")
        cfg = {"general": {"roots": {}}, "replace": {"quarantine_dirname": "FrameMedic-quarantine",
                                                     "quarantine_location": "folder", "quarantine_folder": q}}
        engine.prune_quarantine_dirs(cfg)
        self.assertFalse(os.path.exists(os.path.join(q, "2026-12-01")))
        self.assertTrue(os.path.exists(theirs))


class TestRepairAfterUpgrade(unittest.TestCase):
    def test_old_runtime_verdicts_and_stranded_checksums(self):
        d = tempfile.mkdtemp(prefix="fm-db-")
        db = os.path.join(d, "library.db")
        con = store.connect(db)
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, meta_status, verdict, "
                    "hash, hash_status) VALUES('a', 'a', 'r', 1, 1, 'ok', 'ok', 'corrupt', 'corrupt', NULL, NULL)")
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, verdict, hash, "
                    "hash_status, hash_at) VALUES('b', 'b', 'r', 1, 1, 'ok', 'ok', 'ok', 'abc', NULL, 5)")
        con.execute("PRAGMA user_version=0")
        con.commit()
        con.close()
        con = store.connect(db)
        self.assertEqual(con.execute("SELECT verdict FROM files WHERE pkey='a'").fetchone()[0], "suspect")
        self.assertEqual(tuple(con.execute("SELECT hash_status, hash_at FROM files WHERE pkey='b'").fetchone()), ("ok", 0))
        self.assertGreaterEqual(con.execute("PRAGMA user_version").fetchone()[0], 1)
        con.close()


class TestChecks(unittest.TestCase):
    def test_gpu_failure_with_some_frames_is_redone_on_cpu(self):
        calls = []

        def tool(cmd, *a, **k):
            calls.append(cmd)
            if "-hwaccel" in cmd:
                return 1, "frame=40\n", "something the GPU didn't like", False
            return 0, "frame=144\n", "", False
        cfg = {"general": {"ffmpeg": "ffmpeg"}, "content": {}, "thresholds": {"ignore_patterns": [],
               "audio_errors_forgiven_per_segment": 2, "min_frame_ratio": 0.5},
               "checks": {"hwaccel": "d3d11va", "hwaccel_device": "", "decode_threads": 2, "segment_timeout": 60}}
        with mock.patch.object(checks, "run_tool", tool):
            r = checks.decode_segment(cfg, "x.mkv", 10, 6, 0)
        self.assertEqual(r["frames"], 144)
        self.assertNotIn("-hwaccel", calls[-1])

    def test_file_locked_during_the_retries_is_an_error(self):
        ctx = engine.Context(settings.load(os.path.join(tempfile.mkdtemp(), "settings.json")))
        cfg = ctx.cfg

        def dec(cfg_, path, start, length, vidx, primed=False, primer_frames=0, hw=True, **kw):
            if primed:
                return {"start": start, "frames": 0, "errors": 0, "sample": [], "rc": 1, "timeout": False,
                        "detect": None, "access": "locked by another program"}
            return {"start": start, "frames": 0, "errors": 0, "sample": [], "rc": 0, "timeout": False, "detect": None}
        with mock.patch.object(checks, "decode_segment", dec):
            r = checks.deep_check(cfg, "x.mkv", 1200.0, {"video_index": 0, "fps": 24.0,
                                                         "video": ["h264 1280x720"]}, False)
        self.assertEqual(r["status"], "error")


class TestWhatsNewForBetas(unittest.TestCase):
    LOG = "## 0.2.0\n\n- Safer.\n\n## 0.1.17\n\n- Rows.\n"

    def test_beta_to_beta_and_beta_to_final(self):
        self.assertEqual([v for v, _ in whatsnew.notes_since("0.2.0-beta.1", "0.2.0-beta.2", self.LOG)], ["0.2.0"])
        self.assertEqual([v for v, _ in whatsnew.notes_since("0.2.0-beta.2", "0.2.0", self.LOG)], ["0.2.0"])
        self.assertEqual(whatsnew.notes_since("0.2.0", "0.2.0", self.LOG), [])


class TestUninstallCleanup(unittest.TestCase):
    def test_only_framemedics_own_files(self):
        home = tempfile.mkdtemp(prefix="fm-uninst-")
        for rel, data in (("settings.json", "{}"), ("state/library.db", "x"), ("state/my notes.txt", "keep"),
                          ("logs/framemedic.log", "x"), ("reports/2026-12-10_0100.html", "x"),
                          ("Photos/holiday.jpg", "keep")):
            p = os.path.join(home, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(data)
        from framemedic import cli, credstore, scheduler
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}), \
                mock.patch.object(scheduler, "status", return_value={"installed": False}), \
                mock.patch.object(credstore, "delete_secret") as ds:     # never the real vault
            cli.cmd_uninstall_cleanup(types.SimpleNamespace(all=True))
        self.assertTrue(ds.called)
        self.assertFalse(os.path.exists(os.path.join(home, "state", "library.db")))
        self.assertFalse(os.path.exists(os.path.join(home, "settings.json")))
        self.assertTrue(os.path.exists(os.path.join(home, "state", "my notes.txt")))
        self.assertTrue(os.path.exists(os.path.join(home, "Photos", "holiday.jpg")))


class TestRedaction(unittest.TestCase):
    def test_key_cut_at_the_boundary_is_still_hidden(self):
        import io
        import urllib.error
        key = "K" * 32
        body = ("x" * 290 + key).encode()                # the key straddles the 300-character cut
        err = urllib.error.HTTPError("http://nas/api", 500, "no", {}, io.BytesIO(body))
        with mock.patch.object(clients._opener, "open", side_effect=err):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "http://nas/api", headers={"X-Api-Key": key})
        self.assertNotIn("KKKKKKKK", str(cm.exception))


class TestSonarrSameFolder(unittest.TestCase):
    def test_two_series_in_one_folder_is_ambiguous(self):
        a = clients.Arr("sonarr", "http://nas:8989", "key")
        a._series = [{"id": 1, "title": "A", "path": r"D:\TV\Show"}, {"id": 2, "title": "B", "path": r"D:\TV\Show"}]
        self.assertTrue(a.match(r"D:\TV\Show\Season 1\x.mkv").get("ambiguous"))


if __name__ == "__main__":
    unittest.main()


class TestRemuxFalseAlarm(unittest.TestCase):
    """A 4K remux's subtitle tracks each give a two-line *warning*; the second line was counted as an error."""
    ERR = ("[matroska,webm @ 0000] [warning] Could not find codec parameters for stream 7 (Subtitle: "
           "hdmv_pgs_subtitle (pgssub)): unspecified size\n"
           "Consider increasing the value for the 'analyzeduration' (0) and 'probesize' (5000000) options\n"
           "[hevc @ 0000] [info] something\n"
           "[hevc @ 0000] [error] Invalid NAL unit size\n"
           "continuation of that error\n")

    def test_continuation_lines_take_the_level_of_their_message(self):
        lines = checks.error_lines(self.ERR)
        self.assertEqual(len(lines), 2)
        self.assertTrue(any("Invalid NAL unit size" in ln for ln in lines))
        self.assertFalse(any("analyzeduration" in ln for ln in lines))

    def test_plain_error_output_still_counts(self):
        self.assertEqual(len(checks.error_lines("Invalid NAL unit size\nError while decoding\n")), 2)

    def test_repair_rechecks_files_judged_by_the_false_alarm(self):
        d = tempfile.mkdtemp(prefix="fm-db2-")
        db = os.path.join(d, "library.db")
        con = store.connect(db)
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_detail, deep_at, "
                    "verdict) VALUES('new.mkv', 'new.mkv', 'r', 1, 1, 'ok', 'corrupt', '165 decode errors e.g. "
                    "Consider increasing the value for the ''analyzeduration''', 5, 'corrupt')")
        _testenv.mark_checked_here(con)                 # a deep check made on this PC
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_detail, verdict) "
                    "VALUES('real.mkv', 'real.mkv', 'r', 1, 1, 'ok', 'corrupt', 'no frames decode at 3.0min', "
                    "'corrupt')")
        con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated) "
                    "VALUES('old.mkv', 'old.mkv', 'superseded', 'new.mkv', 0, 0)")
        con.execute("PRAGMA user_version=1")
        con.commit()
        con.close()
        con = store.connect(db)
        self.assertEqual(con.execute("SELECT verdict, deep_status FROM files WHERE pkey='new.mkv'").fetchone()[1], None)
        self.assertEqual(con.execute("SELECT verdict FROM files WHERE pkey='real.mkv'").fetchone()[0], "corrupt")
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        con.close()


class TestAudioShorterThanVideo(unittest.TestCase):
    def _probe(self, audio_s):
        import json as _json
        data = {"format": {"format_name": "matroska", "duration": "2700.0"},
                "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,
                             "avg_frame_rate": "24/1", "tags": {"DURATION": "00:45:00.000000000"}},
                            {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2,
                             "tags": {"DURATION": audio_s}}]}
        cfg = {"general": {"ffprobe": "ffprobe"}, "thresholds": {"min_duration_seconds": 10, "require_audio": False},
               "checks": {"zero_blocks_sampled": 0}}
        with mock.patch.object(checks, "run_tool", return_value=(0, _json.dumps(data), "", False)):
            return checks.probe(cfg, "x.mkv")

    def test_audio_that_stops_early_is_suspect(self):
        r = self._probe("00:20:00.000000000")
        self.assertEqual(r["status"], "suspect")
        self.assertIn("audio stops at 20.0 min of 45.0 min", r["detail"])

    def test_audio_a_few_seconds_short_is_fine(self):
        self.assertEqual(self._probe("00:44:57.000000000")["status"], "ok")


class TestReadyToDelete(_Rules):
    def _quarantined(self, n=2):
        self.confirm(CORRUPT)
        self.plan(limit=n)
        return self.con.execute("SELECT * FROM actions ORDER BY id").fetchall()

    def test_deleted_now_logged_and_listed_as_done(self):
        acts = self._quarantined()
        res = engine.request_deletion(self.con, self.ctx, [acts[0]["id"]], risky_ok=[acts[0]["id"]])
        self.assertEqual(res["deleted"], 1)
        self.assertFalse(os.path.exists(acts[0]["quarantine_path"]))
        self.assertTrue(os.path.exists(acts[1]["quarantine_path"]))             # only what you ticked
        self.assertEqual(self.con.execute("SELECT status FROM actions WHERE id=?", (acts[0]["id"],)).fetchone()[0], "purged")
        with open(os.path.join(paths.log_dir(), "deletions.log"), encoding="utf-8") as fh:
            self.assertIn("Ready to delete", fh.read())

    def test_while_a_run_is_going_it_waits_for_the_run(self):
        acts = self._quarantined(1)
        with engine.RunLock(wait=1):
            res = engine.request_deletion(self.con, self.ctx, [acts[0]["id"]], risky_ok=[acts[0]["id"]])
        self.assertEqual((res["deleted"], res["waiting"]), (0, 1))
        self.assertTrue(os.path.exists(acts[0]["quarantine_path"]))
        with engine.RunLock(wait=1):
            engine.delete_requested(self.con, self.ctx)                     # what the run does at its start/end
        self.assertFalse(os.path.exists(acts[0]["quarantine_path"]))

    def test_restore_cancels_the_request(self):
        acts = self._quarantined(1)
        self.con.execute("UPDATE actions SET delete_requested=1")
        self.con.commit()
        self.arr.rescan = lambda pid: None
        engine.restore_action(self.con, self.ctx, acts[0]["id"])
        engine.delete_requested(self.con, self.ctx)
        self.assertTrue(os.path.exists(acts[0]["path"]) or os.path.exists(acts[0]["path"].replace(".mkv", ".restored.mkv")))

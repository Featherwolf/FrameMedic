"""0.4.2: only the file you chose is acted on, a file that can't be read is never judged damaged, and a file you
restore from quarantine isn't replaced again unless you ask."""
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from PySide6.QtCore import QItemSelectionModel, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import advisor, checks, engine, proc, reports, settings, store  # noqa: E402
from framemedic.gui import page_files  # noqa: E402
from framemedic.util import key_of, now, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402

app = QApplication.instance() or QApplication([])
MB = 1 << 20


class TestSortingKeepsTheSelectedFiles(_Rules):
    def setUp(self):
        super().setUp()
        for i, f in enumerate(self.files):              # sizes in another order than the names and dates
            self.con.execute("UPDATE files SET size=?, mtime=? WHERE pkey=?",
                             ((i * 7) % len(self.files) * 1000 + 1, 1000.0 + i, key_of(f)))
        self.con.commit()
        self.page = page_files.FilesPage(lambda: self.con, lambda: self.ctx)
        self.page.reload()

    def highlight(self, *rows):
        sm = self.page.view.selectionModel()
        sm.clearSelection()
        for r in rows:
            sm.select(self.page.model.index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def test_every_sort_keeps_the_same_file_highlighted(self):
        self.assertGreater(len(self.page.model.rows), 2)
        self.highlight(0)
        chosen = [r["pkey"] for r in self.page.selected()]
        self.assertEqual(len(chosen), 1)
        for col in range(1, len(page_files.COLS)):
            for order in (Qt.AscendingOrder, Qt.DescendingOrder):
                self.page.view.sortByColumn(col, order)
                self.assertEqual([r["pkey"] for r in self.page.selected()], chosen, (col, order))

    def test_several_highlighted_files_and_the_current_one_are_kept(self):
        self.highlight(0, 2)
        self.page.view.selectionModel().setCurrentIndex(self.page.model.index(2, 4), QItemSelectionModel.NoUpdate)
        chosen = {r["pkey"] for r in self.page.selected()}
        current = self.page.model.rows[2]["pkey"]
        self.page.view.sortByColumn(5, Qt.AscendingOrder)
        self.page.view.sortByColumn(4, Qt.DescendingOrder)
        self.assertEqual({r["pkey"] for r in self.page.selected()}, chosen)
        cur = self.page.view.currentIndex()
        self.assertEqual((self.page.model.rows[cur.row()]["pkey"], cur.column()), (current, 4))

    def test_replace_on_next_run_marks_the_file_that_was_chosen(self):
        self.highlight(0)
        chosen = self.page.selected()[0]["pkey"]
        self.page.view.sortByColumn(5, Qt.AscendingOrder)
        with mock.patch.object(page_files, "confirm", return_value=True):
            self.page.mark("replace")
        self.assertEqual([r[0] for r in self.con.execute("SELECT pkey FROM files WHERE user_override='replace'")],
                         [chosen])

    def test_a_file_that_changed_since_the_list_was_loaded_is_not_marked(self):
        """A scan can list a new file at the same path while the page still shows what was found on the old one."""
        for value in ("replace", "ignore"):
            self.page.reload()
            self.highlight(0, 1)
            old, same = self.page.selected()
            self.con.execute("UPDATE files SET size=size+1, deep_status='ok' WHERE pkey=?", (old["pkey"],))
            self.con.commit()
            with mock.patch.object(page_files, "confirm", return_value=True):
                self.page.mark(value)
            self.assertEqual([r[0] for r in self.con.execute("SELECT pkey FROM files WHERE user_override=?", (value,))],
                             [same["pkey"]])
            self.assertIn("1 file(s)", self.page.note.text())
            self.assertIn("1 changed since this list was loaded", self.page.note.text())
            self.assertEqual({r["pkey"]: r["size"] for r in self.page.model.rows}[old["pkey"]], old["size"] + 1)
            self.con.execute("UPDATE files SET user_override=NULL")
            self.con.commit()


class _LockedFile:
    """A real file of which 4 KB near the end can't be read (another program holds that part locked)."""

    def __init__(self, folder, name="film.mkv", size=10 * MB, locked=True):
        self.path = os.path.join(folder, name)
        with open(self.path, "wb") as f:
            f.write(b"\x5a" * size)
        self.fh = None
        if locked:
            import msvcrt
            self.fh = open(self.path, "r+b")
            self.fh.seek(9 * MB)
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 4096)
            self.fh.seek(9 * MB)

    def close(self):
        if self.fh:
            import msvcrt
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 4096)
            self.fh.close()
            self.fh = None


INFO = {"video_index": 0, "fps": 24.0, "video": ["h264 1280x720"], "audio": ["aac 2ch"], "container": "matroska,webm"}


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestAFileThatCantBeReadIsNotDamaged(unittest.TestCase):
    """ffmpeg reports many drive and network errors only as "Invalid argument", as it does some damage."""

    def setUp(self):
        self.cfg = engine.Context(settings.load()).cfg
        self.dir = tempfile.mkdtemp()

    def file(self, locked):
        f = _LockedFile(self.dir, locked=locked)
        self.addCleanup(f.close)
        return f.path

    def deep(self, path, seg):
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        base = {"start": 0.0, "frames": 0, "errors": 0, "video": 0, "audio": 0, "resync": 0, "sample": [], "rc": 1,
                "timeout": False, "flooded": False, "primed": False, "setup_missing": False, "setup_lines": 0,
                "open": "", "detect": None}

        def decode(cfg, p, start, length, vidx, **kw):
            return {**base, "start": start, **seg}
        with mock.patch.object(checks, "open_report", return_value=opened), \
                mock.patch.object(checks, "decode_segment", decode), \
                mock.patch.object(checks, "_stands_still", return_value=False), \
                mock.patch.object(checks, "_last_packets", return_value={0: 1200.0}):
            return checks.deep_check(self.cfg, path, 1200.0, dict(INFO), True)

    def test_no_frames(self):
        seg = {"sample": ["[in#0] Error during demuxing: Invalid argument"]}
        self.assertEqual(self.deep(self.file(False), seg)["status"], "corrupt")
        r = self.deep(self.file(True), seg)
        self.assertEqual(r["status"], "error")
        self.assertIn("couldn't read the file", r["detail"])
        self.assertIn("will try again", r["detail"])

    def test_error_messages_alone(self):
        seg = {"frames": 144, "errors": 9, "video": 9, "sample": ["Invalid argument"], "rc": 0}
        r = self.deep(self.file(False), seg)
        self.assertEqual((r["status"], r.get("basis")), ("corrupt", "errors"))
        self.assertEqual(self.deep(self.file(True), seg)["status"], "error")

    def test_a_clean_file_is_not_read_through(self):
        with mock.patch.object(checks, "read_fault", side_effect=AssertionError("read for nothing")):
            self.assertEqual(self.deep(self.file(False), {"frames": 144, "rc": 0})["status"], "ok")

    def test_quick_check(self):
        bad = (1, "", "film.mkv: Invalid argument", False)
        with mock.patch.object(checks, "run_tool", return_value=bad):
            self.assertEqual(checks.probe(self.cfg, self.file(False))["status"], "corrupt")
            r = checks.probe(self.cfg, self.file(True))
        self.assertEqual(r["status"], "error")
        self.assertIn("will try again", r["detail"])

    def test_quick_check_with_a_missing_stream(self):
        out = '{"format": {"format_name": "matroska,webm", "duration": "1200", "size": "6291456"}, "streams": []}'
        with mock.patch.object(checks, "run_tool", return_value=(0, out, "", False)), \
                mock.patch.object(checks, "zero_blocks_sampled", return_value={"sampled": 16, "zero": 0}):
            self.assertEqual(checks.probe(self.cfg, self.file(False))["detail"], "no video stream")
            self.assertEqual(checks.probe(self.cfg, self.file(True))["status"], "error")

    def test_a_read_error_while_sampling_is_an_error_too(self):
        out = '{"format": {"format_name": "matroska,webm", "duration": "1200", "size": "6291456"}, "streams": []}'
        with mock.patch.object(checks, "run_tool", return_value=(0, out, "", False)), \
                mock.patch.object(checks, "zero_blocks_sampled", side_effect=OSError(22, "Invalid argument")):
            self.assertEqual(checks.probe(self.cfg, self.file(False))["status"], "error")

    def test_zero_blocks_need_no_second_read(self):
        out = '{"format": {"format_name": "matroska,webm", "duration": "1200", "size": "6291456"}, "streams": []}'
        with mock.patch.object(checks, "run_tool", return_value=(0, out, "", False)), \
                mock.patch.object(checks, "zero_blocks_sampled", return_value={"sampled": 16, "zero": 3}), \
                mock.patch.object(checks, "read_fault", side_effect=AssertionError("read twice")):
            r = checks.probe(self.cfg, self.file(False))
        self.assertEqual(r["status"], "corrupt")
        self.assertNotIn("read_directly", r)

    def test_a_tool_that_cant_start_isnt_blamed_on_the_file(self):
        with mock.patch.object(checks, "run_tool", side_effect=FileNotFoundError(2, "not found")):
            with self.assertRaises(OSError):
                checks.probe(self.cfg, self.file(False))

    def test_a_file_in_use_gets_the_same_message(self):
        with mock.patch.object(checks, "run_tool", return_value=(1, "", "film.mkv: Permission denied", False)):
            r = checks.probe(self.cfg, self.file(False))
            self.assertEqual(r["status"], "error")
            self.assertIn("isn't damage", r["detail"])
            self.assertTrue(checks.END_UNREAD.endswith(checks.TRY_AGAIN))
            once = engine.check_one(types.SimpleNamespace(cfg=self.cfg, tools={"ffmpeg": "x", "ffprobe": "x"}),
                                    self.file(False))
        self.assertNotIn("will try again", once["probe"]["detail"])       # (that check is made once)

    def test_what_it_says(self):
        r = checks._damage(self.file(True), dict(CORRUPT))
        self.assertIn("near 8 MB", r["detail"])
        self.assertIn("isn't damage", r["detail"])
        gone = checks._damage(os.path.join(self.dir, "gone.mkv"), dict(CORRUPT))
        self.assertNotIn("MB", gone["detail"])

    def test_a_file_that_went_away_and_stopping_a_scan(self):
        self.assertTrue(checks.read_fault(os.path.join(self.dir, "gone.mkv")))
        p = self.file(False)
        self.assertIsNone(checks.read_fault(p))
        proc.ABORT.set()
        self.addCleanup(proc.ABORT.clear)
        with self.assertRaises(proc.Aborted):
            checks.read_fault(p)


class TestNothingMovesOnAReadError(_Rules):
    def test_the_fresh_check_refuses(self):
        real = checks.deep_check, checks.probe
        self.addCleanup(lambda: (setattr(checks, "deep_check", real[0]), setattr(checks, "probe", real[1])))
        checks.probe = lambda cfg, p: {"status": "ok", "detail": "", "duration": 1200.0, "info": dict(INFO)}
        with mock.patch.object(checks, "read_fault", return_value="Invalid argument at 1.0 MB"):
            checks.deep_check = lambda cfg, p, *a: checks._damage(p, dict(CORRUPT))
            out = self.plan()
        self.assertEqual(out[0]["outcome"], "skipped", out[0])
        self.nothing_moved()

    def nothing_moved(self):
        self.assertTrue(all(os.path.exists(f) for f in self.files))
        self.assertEqual(self.arr.writes, [])

    def budget(self):
        stop = threading.Event()
        return stop, types.SimpleNamespace(expired=stop.is_set, reason="user")

    def test_stop_now_ends_the_fresh_check(self):
        stop, budget = self.budget()
        self.confirm(CORRUPT)

        def slow(*a):
            stop.set()
            self.ctx.stop_now.set()
            if proc.ABORT.wait(20):
                raise proc.Aborted()
            return dict(CORRUPT)
        checks.deep_check = slow
        out = engine.plan_replacements(self.con, self.ctx, act=True, limit=1, budget=budget)
        self.assertEqual({o["outcome"] for o in out}, {"deferred"}, out)
        self.assertFalse(proc.ABORT.is_set())
        self.nothing_moved()

    def test_a_stop_during_the_fresh_check_leaves_the_file(self):
        stop, budget = self.budget()
        self.confirm(CORRUPT)
        checks.deep_check = lambda *a: (stop.set(), dict(CORRUPT))[1]
        out = engine.plan_replacements(self.con, self.ctx, act=True, limit=1, budget=budget)
        self.assertEqual({o["outcome"] for o in out}, {"deferred"}, out)
        self.assertFalse(proc.ABORT.is_set())
        self.nothing_moved()

    def test_a_stop_whose_grace_time_is_over_ends_the_fresh_check(self):
        stop, budget = self.budget()
        self.confirm(CORRUPT)
        self.ctx.cfg["schedule"]["grace_minutes"] = 0

        def slow(*a):
            stop.set()
            if proc.ABORT.wait(20):
                raise proc.Aborted()
            return dict(CORRUPT)
        checks.deep_check = slow
        out = engine.plan_replacements(self.con, self.ctx, act=True, limit=1, budget=budget)
        self.assertEqual({o["outcome"] for o in out}, {"deferred"}, out)
        self.nothing_moved()

    def test_a_stop_while_sonarr_is_asked_leaves_the_file(self):
        """Also one you marked, which has no fresh check: nothing was done yet, and the mark is kept."""
        stop, budget = self.budget()
        self.confirm(CORRUPT)
        store.set_override(self.con, key_of(self.files[0]), "replace")
        self.arr.find_grab = lambda *a: (stop.set(), "no download found")[1]
        out = engine.plan_replacements(self.con, self.ctx, act=True, limit=1, budget=budget)
        self.assertEqual({o["outcome"] for o in out}, {"deferred"}, out)
        self.nothing_moved()
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT user_override FROM files WHERE pkey=?",
                                          (key_of(self.files[0]),)).fetchone()[0], "replace")

    def test_a_tool_that_cant_start_leaves_the_file(self):
        checks.probe = mock.Mock(side_effect=FileNotFoundError(2, "not found"))
        self.assertEqual(self.plan()[0]["outcome"], "skipped")
        self.nothing_moved()


class TestCheckNow(_Rules):
    def result(self, res):
        page = page_files.FilesPage(lambda: self.con, lambda: self.ctx)
        shown = []
        dlg = types.SimpleNamespace(show=lambda: None, set_text=shown.append, setWindowTitle=lambda t: None)
        with mock.patch.object(page_files, "TextDialog", return_value=dlg), \
                mock.patch.object(engine, "run_active", return_value=False), \
                mock.patch("framemedic.gui.worker.run_job", lambda w, fn, key, on_done, on_fail: on_done(res)):
            page.check_now(self.files[0])
        return shown[-1]

    def test_a_file_that_couldnt_be_read_isnt_ok(self):
        err = {"status": "error", "detail": "couldn't read the file (Invalid argument)"}
        for res in ({"probe": err}, {"probe": {"status": "suspect", "detail": ""}, "deep": err}):
            text = self.result(res)
            self.assertIn("Result: COULDN'T BE CHECKED", text)
        self.assertIn("Result: OK", self.result({"probe": {"status": "ok"}, "deep": {"status": "ok"}}))
        self.assertIn("Result: CORRUPT", self.result({"probe": {"status": "ok"}, "deep": dict(CORRUPT)}))


class TestRestoredFilesStay(_Rules):
    def setUp(self):
        super().setUp()
        self.ctx.arrs["c1"].rescan = lambda parent_id: None
        self.confirm(CORRUPT)

    def replace_and_restore(self):
        out = self.plan()
        self.assertIn(out[0]["outcome"], ("replaced", "held"), out[0])
        self.assertFalse(os.path.exists(out[0]["path"]))
        engine.restore_action(self.con, self.ctx,
                              self.con.execute("SELECT id FROM actions WHERE pkey=? AND status != 'restored'",
                                               (key_of(out[0]["path"]),)).fetchone()[0])
        return out[0]["path"]

    def found_corrupt_again(self, path):
        """The next listing and check of the restored file, long enough ago to be replaced."""
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET probe_status='ok', probe_at=?, deep_status='corrupt', deep_at=?, "
                         "deep_detail='decode errors', changed_at=NULL WHERE pkey=?", (now(), now(), key_of(path)))
        self.con.execute("DELETE FROM files WHERE pkey != ?", (key_of(path),))
        store.refresh_verdict(self.con, key_of(path))
        self.con.commit()

    def test_not_replaced_again_until_you_mark_it(self):
        path = self.replace_and_restore()
        self.found_corrupt_again(path)
        self.arr.writes.clear()
        for act in (True, False):
            out = engine.plan_replacements(self.con, self.ctx, act=act, limit=5)
            self.assertEqual([o["outcome"] for o in out], ["skipped"], out)
            self.assertIn("restored", out[0]["note"])
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.arr.writes, [])
        store.set_override(self.con, key_of(path), "replace")
        self.assertEqual(self.plan()[0]["outcome"], "replaced")

    def test_a_renamed_restored_file_is_still_left_alone(self):
        path = self.replace_and_restore()
        new = path[:-4] + ".renamed.mkv"
        os.rename(path, new)
        self.files[self.files.index(path)] = new
        self.found_corrupt_again(new)
        self.assertEqual([o["outcome"] for o in self.plan(5)], ["skipped"])
        self.assertTrue(os.path.exists(new))

    def test_another_file_at_that_path_is_replaced_as_usual(self):
        path = self.replace_and_restore()
        old = time.time() - 60 * 86400
        with open(path, "wb") as f:
            f.write(os.urandom(5000))
        os.utime(path, (old, old))
        self.found_corrupt_again(path)
        self.assertEqual(self.plan(5)[0]["outcome"], "replaced")

    def test_an_imported_restore_protects_nothing(self):
        path = self.files[0]
        self.con.execute("INSERT INTO actions(pkey,path,status,quarantine_qid,imported,created,updated) "
                         "VALUES(?,?,'restored',?,1,1,1)", (key_of(path), path, quick_id(path)))
        self.found_corrupt_again(path)
        self.assertEqual(self.plan(5)[0]["outcome"], "replaced")

    def test_restoring_withdraws_an_older_replace_mark(self):
        """After a delete Sonarr/Radarr never confirmed, the file's row (and your mark) is still there."""
        path = self.files[0]
        store.set_override(self.con, key_of(path), "replace")
        self.con.execute("DELETE FROM files WHERE pkey != ?", (key_of(path),))
        self.con.commit()
        self.arr.delete_file = mock.Mock(side_effect=engine.ApiError("timed out"))
        with mock.patch.object(engine, "_record_still_there", return_value=True):
            self.plan(5)
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertEqual(a["status"], "needs_attention")
        engine.restore_action(self.con, self.ctx, a["id"])
        self.assertEqual([r[0] for r in self.con.execute("SELECT user_override FROM files")], [None])

    def test_a_mark_on_another_file_now_there_is_kept(self):
        path = self.files[0]
        self.con.execute("DELETE FROM files WHERE pkey != ?", (key_of(path),))
        self.con.commit()
        self.assertIn(self.plan()[0]["outcome"], ("replaced", "held"))
        with open(path, "wb") as f:
            f.write(b"another copy")
        engine.sync_inventory(self.con, self.ctx)
        store.set_override(self.con, key_of(path), "replace")
        engine.restore_action(self.con, self.ctx, self.con.execute("SELECT id FROM actions").fetchone()[0])
        self.assertEqual(self.con.execute("SELECT user_override FROM files WHERE pkey=?",
                                          (key_of(path),)).fetchone()[0], "replace")

    def test_left_alone_when_its_fingerprint_cant_be_read_for_a_moment(self):
        path = self.replace_and_restore()
        self.found_corrupt_again(path)
        real, calls = engine.quick_id, []

        def once(p):
            calls.append(p)
            return None if len(calls) == 1 else real(p)
        with mock.patch.object(engine, "quick_id", once):
            self.assertEqual([o["outcome"] for o in self.plan(5)], ["skipped"])
        self.assertTrue(os.path.exists(path))

    def test_restoring_says_so(self):
        out = self.plan()
        msg = engine.restore_action(self.con, self.ctx, self.con.execute("SELECT id FROM actions").fetchone()[0])
        self.assertIn(out[0]["path"], msg)
        self.assertIn("left alone unless you mark it", msg)

    def restored_rows(self, files, detail="9 decode errors e.g. Invalid argument"):
        """Files restored before and found corrupt again by a check of their own."""
        for f in files:
            self.con.execute("INSERT INTO actions(pkey,path,status,quarantine_qid,created,updated) "
                             "VALUES(?,?,'restored',?,?,1)", (key_of(f), f, quick_id(f), now()))
            self.con.execute("UPDATE files SET local_deep_qid=? WHERE pkey=?", (quick_id(f), key_of(f)))
        self.con.execute("UPDATE files SET verdict='corrupt', probe_status='ok', deep_status='corrupt', deep_detail=?",
                         (detail,))
        self.con.commit()

    def only(self, n):
        keep = self.files[:n]
        self.con.execute(f"DELETE FROM files WHERE pkey NOT IN ({','.join('?' * n)})", [key_of(f) for f in keep])
        self.con.commit()
        return keep

    def test_restored_files_alone_dont_set_off_the_brake(self):
        self.restored_rows(self.only(3))
        self.assertEqual(engine.signature_brake(self.con, self.ctx), "")
        # one that would be replaced: the restored ones still count as a sign that the message is at fault
        self.con.execute("DELETE FROM actions WHERE id=(SELECT MAX(id) FROM actions)")
        self.con.commit()
        self.assertIn("3 files", engine.signature_brake(self.con, self.ctx))

    def check(self, quick=False):
        """A real pass of the checks, which find every file damaged (in the quick check, or only in the deep one)."""
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET changed_at=NULL")
        self.con.commit()
        self.confirm(CORRUPT)
        if quick:
            checks.probe = lambda cfg, p: {"status": "corrupt", "detail": "no video stream"}
        engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, respect_hours=False))

    def shown(self):
        """What Files says, by file name, and what the next scan would do."""
        page = page_files.FilesPage(lambda: self.con, lambda: self.ctx)
        page.reload()
        said = {os.path.basename(r["path"]): page_files.scheduled_text(r) for r in page.model.rows}
        out = engine.plan_replacements(self.con, self.ctx, act=False, limit=50)
        return said, {os.path.basename(o["path"]): "restored" in (o.get("note") or "") for o in out}

    def one_file(self):
        for f in self.files[1:]:
            os.remove(f)
        self.con.execute("DELETE FROM files WHERE pkey != ?", (key_of(self.files[0]),))
        self.con.commit()
        path = self.replace_and_restore()
        self.assertEqual(path, self.files[0])
        return path

    def test_the_app_says_which_files_were_restored(self):
        for quick in (False, True):
            with self.subTest(quick=quick):
                if not quick:
                    path = self.one_file()
                else:
                    store.reset_checks(self.con, "1=1", ())
                self.check(quick)
                said, left_alone = self.shown()
                name = os.path.basename(path)
                self.assertEqual((said, left_alone), ({name: "Restored by you"}, {name: True}))
                s = reports.summary(self.con)
                self.assertEqual((s["corrupt_restored"], reports.corrupt_note(s)), (1, "restored by you"))
        self.assertIn("Replace on next run", page_files.SCHEDULED_TIP["Restored by you"])
        store.set_override(self.con, key_of(path), "replace")
        self.assertEqual(reports.summary(self.con)["corrupt_restored"], 0)
        self.assertEqual(self.shown()[0], {name: "Replace queued"})

    def test_another_file_at_a_restored_path_isnt_called_restored(self):
        path = self.one_file()
        self.check()
        old = time.time() - 90 * 86400                      # (older than the replacement, as some set file dates)
        with open(path, "wb") as f:
            f.write(os.urandom(5000))
        os.utime(path, (old, old))
        self.check(quick=True)
        name = os.path.basename(path)
        self.assertEqual(self.shown(), ({name: ""}, {name: False}))
        self.assertEqual(reports.summary(self.con)["corrupt_restored"], 0)

    def test_restored_beside_a_new_copy_the_right_one_is_called_restored(self):
        path = self.files[0]
        for f in self.files[1:]:
            os.remove(f)
        self.con.execute("DELETE FROM files WHERE pkey != ?", (key_of(path),))
        self.con.commit()
        self.plan()
        old = time.time() - 90 * 86400
        with open(path, "wb") as f:
            f.write(os.urandom(5000))
        os.utime(path, (old, old))
        engine.restore_action(self.con, self.ctx, self.con.execute("SELECT id FROM actions").fetchone()[0])
        beside = path[:-4] + ".restored.mkv"
        self.files.append(beside)
        self.check(quick=True)
        a, b = os.path.basename(path), os.path.basename(beside)
        self.assertEqual(self.shown(), ({a: "", b: "Restored by you"}, {a: False, b: True}))

    def test_files_restored_by_an_earlier_version_are_labelled_by_the_next_scan(self):
        path = self.one_file()
        self.found_corrupt_again(path)                      # (a result from before: nothing noted with it)
        name = os.path.basename(path)
        self.assertEqual(self.shown()[1], {name: True})
        self.assertEqual(self.shown()[0], {name: "Restored by you"})

    def test_damage_only_a_checksum_finds(self):
        path = self.one_file()
        name = os.path.basename(path)
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET changed_at=NULL")
        self.con.commit()
        self.confirm({"status": "ok", "detail": "", "errors": 0})
        zeros = {"hash": "x", "zeros": [(0, 5 * MB)], "size": os.path.getsize(path)}
        with mock.patch.object(checks, "fingerprint", lambda p, background=True: dict(zeros)), \
                mock.patch.object(checks, "picture_broken_at", return_value=True):
            engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, respect_hours=False))
        self.assertEqual(tuple(self.con.execute("SELECT verdict, hash_status FROM files").fetchone()),
                         ("corrupt", "corrupt"))
        self.assertEqual(self.shown()[0], {name: "Restored by you"})

    def test_a_clean_checksum_leaves_the_note(self):
        path = self.one_file()
        self.check()
        name = os.path.basename(path)
        self.con.execute("UPDATE files SET hash='x', hash_status='ok', hash_at=1")
        self.con.commit()
        same = {"hash": "x", "zeros": [], "size": os.path.getsize(path)}
        with mock.patch.object(checks, "fingerprint", lambda p, background=True: dict(same)):
            engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, respect_hours=False))
        self.assertGreater(self.con.execute("SELECT hash_at FROM files").fetchone()[0], 1)      # (it was verified)
        self.assertEqual(self.shown()[0], {name: "Restored by you"})

    def test_a_long_list_doesnt_keep_an_earlier_restore_unlabelled(self):
        """More damaged files than one scan replaces, the restored one last."""
        keep = self.only(3)
        self.restored_rows(keep[:1])
        for i, f in enumerate(keep):
            self.con.execute("UPDATE files SET mtime=?, changed_at=NULL WHERE pkey=?",
                             (os.path.getmtime(f) + 0.1 * i, key_of(f)))
        self.con.commit()
        out = engine.plan_replacements(self.con, self.ctx, act=False, limit=1)
        self.assertEqual({o["path"]: o["outcome"] for o in out}[keep[0]], "deferred", out)
        self.assertEqual(self.shown()[0][os.path.basename(keep[0])], "Restored by you")

    def test_an_earlier_restore_renamed_since(self):
        path = self.one_file()
        new = path[:-4] + ".renamed.mkv"
        os.rename(path, new)
        self.files[self.files.index(path)] = new
        self.found_corrupt_again(new)                       # (no fingerprint kept with that result)
        self.assertEqual(self.shown()[1], {os.path.basename(new): True})
        self.assertEqual(self.shown()[0], {os.path.basename(new): "Restored by you"})

    def test_noting_earlier_restores_holds_nothing_up(self):
        """The window can write while a file is read, and a stop ends it."""
        self.restored_rows(self.only(3))
        real, reads, other = engine.quick_id, [], store.connect()
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout=200")

        def read(p):
            reads.append(p)
            other.execute("UPDATE files SET last_seen=? WHERE pkey=?", (len(reads), key_of(p)))
            other.commit()
            return real(p)
        with mock.patch.object(engine, "quick_id", read):
            engine.plan_replacements(self.con, self.ctx, act=False, limit=1)
            self.assertGreaterEqual(len(reads), 3)
            self.con.execute("UPDATE files SET restored_check=NULL")
            self.con.commit()
            reads.clear()
            engine.plan_replacements(self.con, self.ctx, act=True, limit=1,
                                     budget=types.SimpleNamespace(expired=lambda: True, reason="user"))
        self.assertEqual(reads, [])

    def test_a_later_check_or_another_database_ends_the_note(self):
        path = self.one_file()
        self.check()
        self.assertEqual(reports.summary(self.con)["corrupt_restored"], 1)
        self.con.execute("UPDATE files SET probe_at=?", (now() + 5,))
        self.assertEqual(reports.summary(self.con)["corrupt_restored"], 0)
        engine.plan_replacements(self.con, self.ctx, act=False, limit=1)       # (the next scan compares it again)
        self.assertEqual(reports.summary(self.con)["corrupt_restored"], 1)
        self.assertIn("restored_check", store.LOCAL_ONLY)
        self.assertTrue(os.path.exists(path))

    def test_the_brake_goes_by_the_exact_file(self):
        """A result without a fingerprint could be any file: it counts as one that would be replaced."""
        keep = self.only(3)
        self.restored_rows(keep)
        self.con.execute("UPDATE files SET local_deep_qid=NULL WHERE pkey=?", (key_of(keep[0]),))
        self.con.commit()
        self.assertIn("3 files", engine.signature_brake(self.con, self.ctx))

    def test_the_report_only_tip_counts_what_can_be_replaced(self):
        s = settings.load()
        s["mode"] = "report"
        s["connections"] = s.get("connections") or [{"id": "c1", "name": "Sonarr", "kind": "sonarr", "url": "x"}]

        def tip(**kw):
            found = advisor.findings(s, self.ctx, {"counts": {"corrupt": 6}, "runs": [], "drives": [], **kw},
                                     check_task=False)
            return next((f["text"] for f in found if "Switch Mode to Auto-replace" in f["text"]), "")
        self.assertIn("6 corrupt files are", tip())
        self.assertIn("3 corrupt files are", tip(corrupt_restored=1, corrupt_unlinked=2))
        self.assertEqual(tip(corrupt_restored=4, corrupt_unlinked=2), "")
        self.assertEqual(tip(corrupt_unknown=1), "")

    def test_the_corrupt_note(self):
        note = lambda n, u, r: reports.corrupt_note({"counts": {"corrupt": n}, "corrupt_unlinked": u,  # noqa: E731
                                                     "corrupt_restored": r})
        self.assertEqual(note(6, 2, 1), "3 can be replaced, 2 reported only, 1 restored by you")
        self.assertEqual(note(1, 0, 1), "restored by you")
        self.assertEqual(note(3, 2, 1), "2 reported only, 1 restored by you")

    def test_held_files_too(self):
        """Folders without Sonarr/Radarr, with "quarantine it" chosen."""
        self.ctx.cfg["replace"]["without_arr"] = "quarantine"
        with mock.patch.object(settings, "connected", return_value=False):
            path = self.replace_and_restore()
            self.found_corrupt_again(path)
            self.assertEqual([o["outcome"] for o in self.plan(5)], ["skipped"])
        self.assertTrue(os.path.exists(path))


class TestRestoreSaysSo(unittest.TestCase):
    def test_the_confirmation_mentions_it(self):
        from framemedic.gui import page_replacements
        page = types.SimpleNamespace(_q_ids=lambda: [1])
        with mock.patch.object(page_replacements, "confirm", return_value=False) as c:
            page_replacements.ReplacementsPage.restore(page)
        self.assertIn("left alone unless you mark them", c.call_args[0][2])


if __name__ == "__main__":
    unittest.main()

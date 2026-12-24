"""Active hours, stopping cleanly and resuming.

    python -m unittest discover -s tests
"""
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import active_hours, checks, engine, proc, settings, store  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402

D = dt.datetime


class TestActiveHours(unittest.TestCase):
    def test_window_crossing_midnight(self):
        s, e = "22:00", "06:00"
        self.assertTrue(active_hours.in_window(D(2026, 1, 1, 23, 0), s, e))
        self.assertTrue(active_hours.in_window(D(2026, 1, 2, 0, 30), s, e))
        self.assertTrue(active_hours.in_window(D(2026, 1, 2, 5, 59), s, e))
        self.assertFalse(active_hours.in_window(D(2026, 1, 2, 6, 0), s, e))
        self.assertFalse(active_hours.in_window(D(2026, 1, 2, 12, 0), s, e))
        self.assertTrue(active_hours.in_window(D(2026, 1, 2, 22, 0), s, e))
        # the window that started at 23:00 on Jan 1 ends at 06:00 on Jan 2
        self.assertEqual(active_hours.window_end(D(2026, 1, 1, 23, 0), s, e), D(2026, 1, 2, 6, 0))
        self.assertEqual(active_hours.window_end(D(2026, 1, 2, 2, 0), s, e), D(2026, 1, 2, 6, 0))
        self.assertEqual(active_hours.window_minutes(s, e), 480)

    def test_same_day_window(self):
        s, e = "01:00", "07:00"
        self.assertTrue(active_hours.in_window(D(2026, 1, 1, 1, 0), s, e))
        self.assertFalse(active_hours.in_window(D(2026, 1, 1, 0, 59), s, e))
        self.assertFalse(active_hours.in_window(D(2026, 1, 1, 7, 0), s, e))
        self.assertEqual(active_hours.window_end(D(2026, 1, 1, 3, 0), s, e), D(2026, 1, 1, 7, 0))

    def test_no_end_time(self):
        for end in ("", None, "01:00"):          # equal to start counts as "no end"
            self.assertTrue(active_hours.in_window(D(2026, 1, 1, 14, 0), "01:00", end))
            self.assertIsNone(active_hours.window_end(D(2026, 1, 1, 14, 0), "01:00", end))
            self.assertIsNone(active_hours.window_minutes("01:00", end))

    def test_next_start(self):
        self.assertEqual(active_hours.next_start(D(2026, 1, 1, 6, 0), "22:00"), D(2026, 1, 1, 22, 0))
        self.assertEqual(active_hours.next_start(D(2026, 1, 1, 23, 0), "22:00"), D(2026, 1, 2, 22, 0))
        self.assertEqual(active_hours.next_start(D(2026, 1, 1, 22, 0), "22:00"), D(2026, 1, 2, 22, 0))

    def test_settings_migration(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "s.json")
        with open(p, "w") as f:
            json.dump({"schedule": {"start_at": "23:00", "stop_at": "05:00", "max_runtime_minutes": 300}}, f)
        s = settings.load(p)
        self.assertEqual((s["schedule"]["start_at"], s["schedule"]["end_at"]), ("23:00", "05:00"))
        self.assertNotIn("max_runtime_minutes", s["schedule"])


class TestAbort(unittest.TestCase):
    def tearDown(self):
        proc.ABORT.clear()

    def test_abort_kills_running_tool(self):
        threading.Timer(0.5, proc.ABORT.set).start()
        t = time.monotonic()
        with self.assertRaises(proc.Aborted):
            proc.run_tool([sys.executable, "-c", "import time; time.sleep(30)"], 60)
        self.assertLess(time.monotonic() - t, 10)

    def test_non_abortable_tools_ignore_abort(self):
        proc.ABORT.set()
        rc, out, err, to = proc.run_tool([sys.executable, "-c", "print('hi')"], 300, abortable=False)
        self.assertEqual(out.strip(), "hi")


class FakeArr:
    """fail_delete: the server refuses (HTTP 409). lost_answer: it deletes but the answer never arrives.
    listed: what current_file() reports afterwards (a local path, None, or "error" when it can't answer)."""

    def __init__(self, fail_delete=False, lost_answer=False, listed=None):
        self.calls, self.fail_delete, self.lost_answer, self.listed = [], fail_delete, lost_answer, listed
        self.name, self.kind = "Fake", "sonarr"

    def ensure_monitored(self, ids):
        self.calls.append(("monitor", ids))

    def search(self, ids):
        self.calls.append(("search", ids))

    def delete_file(self, file_id):
        if self.fail_delete:
            raise ApiError("refused", 409)
        self.calls.append(("delete", file_id))
        if self.lost_answer:
            raise ApiError("timed out")

    def current_file(self, parent_id, item_ids):
        if self.listed == "error":
            raise ApiError("unreachable")
        return self.listed


class _HomeCase(unittest.TestCase):
    """Each test gets its own data folder and library."""

    def setUp(self):
        self._old_home = os.environ.get("FRAMEMEDIC_HOME")
        self.home = tempfile.mkdtemp(prefix="fm-home-")
        os.environ["FRAMEMEDIC_HOME"] = self.home
        self.lib = tempfile.mkdtemp(prefix="fm-lib-")
        old = time.time() - 30 * 86400
        self.files = []
        for i in range(12):
            p = os.path.join(self.lib, "Show", f"Show - S01E{i + 1:02d}.mkv")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(b"x" * (1000 + i))
            os.utime(p, (old, old))
            self.files.append(p)
        s = settings.load(os.path.join(self.home, "settings.json"))
        conn = settings.new_connection("sonarr")
        conn["id"] = "c1"
        conn["libraries"] = [{"path": self.lib, "local": "", "enabled": True}]
        s["connections"] = [conn]
        s["tools"] = {"ffmpeg": sys.executable, "ffprobe": sys.executable, "smartctl": ""}
        s["smart"]["enabled"] = False
        s["schedule"].update(workers=2, grace_minutes=0.03, start_at="01:00", end_at="07:00")
        self.qroot = tempfile.mkdtemp(prefix="fm-quarantine-")
        s["replace"].update(quarantine_location="folder", quarantine_folder=self.qroot)
        settings.save(s)
        self.s = s
        self._probe, self._deep = checks.probe, checks.deep_check

    def tearDown(self):
        checks.probe, checks.deep_check = self._probe, self._deep
        engine.active_hours.window_end = active_hours.window_end
        engine.active_hours.in_window = active_hours.in_window
        proc.ABORT.clear()
        if self._old_home is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old_home


def fake_probe(cfg, path):
    time.sleep(0.05)
    return {"status": "ok", "detail": "", "duration": 1200.0,
            "info": {"video": ["h264 1920x1080"], "video_index": 0, "fps": 24}}


class TestStopAndResume(_HomeCase):
    def test_paused_run_resumes_without_rechecking(self):
        deep_calls, later = [], [0]

        def slow_deep(cfg, path, duration, info, is_new):
            deep_calls.append(path)
            # the 3rd and later files take long: they're still running when active hours end
            if len(deep_calls) > 2:
                later[0] = 3600
                proc.run_tool([sys.executable, "-c", "import time; time.sleep(20)"], 60)
            return {"status": "ok", "detail": "fake", "errors": 0}

        checks.probe, checks.deep_check = fake_probe, slow_deep
        # active hours end in half an hour, and it's an hour later once the 3rd file is being checked
        end, now = D.now() + dt.timedelta(minutes=30), engine.now
        engine.active_hours.window_end = lambda *a, **k: end
        engine.active_hours.in_window = lambda *a, **k: True
        with mock.patch.object(engine, "now", lambda: now() + later[0]):
            st1 = engine.run(engine.Context(settings.load()), respect_hours=True)
        self.assertEqual(st1["status"], "paused")
        self.assertIsNotNone(st1["resume_at"])
        self.assertGreaterEqual(st1["abandoned"], 1)
        self.assertLess(st1["deep_checked"], 12)

        con = store.connect()
        rows = con.execute("SELECT path, deep_status FROM files").fetchall()
        done1 = {r["path"] for r in rows if r["deep_status"] is not None}
        # nothing half-checked: a file is either fully checked (ok) or not checked at all
        self.assertEqual({r["deep_status"] for r in rows} - {None}, {"ok"})
        self.assertEqual(len(done1), st1["deep_checked"])
        run_row = con.execute("SELECT status, resume_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(run_row["status"], "paused")
        con.close()

        # next window: fast checks, no end
        engine.active_hours.window_end = active_hours.window_end
        deep_calls.clear()
        checks.deep_check = lambda cfg, path, duration, info, is_new: (deep_calls.append(path) or
                                                                       {"status": "ok", "detail": "fake", "errors": 0})
        st2 = engine.run(engine.Context(settings.load()), respect_hours=False)
        self.assertEqual(st2["status"], "completed")
        self.assertEqual(st1["probed"] + st2["probed"], 12)
        self.assertEqual(st1["deep_checked"] + st2["deep_checked"], 12)
        self.assertFalse(done1 & set(deep_calls), "a file finished in the first run was checked again")

    def test_outside_hours_does_nothing(self):
        checks.probe = fake_probe
        engine.active_hours.in_window = lambda *a, **k: False
        st = engine.run(engine.Context(settings.load()), respect_hours=True)
        self.assertEqual(st["status"], "outside_hours")
        con = store.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files").fetchone()[0], 0)

    def test_user_stop_keeps_progress(self):
        checks.probe = fake_probe
        checks.deep_check = lambda *a: {"status": "ok", "detail": "", "errors": 0}
        ctx = engine.Context(settings.load())
        orig = ctx.progress

        def progress(phase, done, total, cur=""):
            if phase.startswith("Quick check") and done >= 3:
                ctx.cancel.set()
            orig(phase, done, total, cur)

        ctx.progress = progress
        st = engine.run(ctx, respect_hours=False)
        self.assertEqual(st["status"], "stopped")
        self.assertLess(st["probed"], 12)


class TestCrashRecovery(_HomeCase):
    def test_interrupted_run_is_marked(self):
        con = store.connect()
        con.execute("INSERT INTO runs(started,mode,stats,status,updated) VALUES(?,?,?,?,?)",
                    (time.time() - 600, "report", "{}", "running", time.time() - 300))
        con.commit()
        self.assertEqual(engine.mark_interrupted_runs(con), 1)
        self.assertEqual(con.execute("SELECT status FROM runs").fetchone()[0], "interrupted")

    def _action(self, con, stage, path, qpath):
        return engine._record(con, {"pkey": path.lower(), "path": path}, {"parent_id": 7, "item_ids": [70, 71],
                              "file_id": 9, "label": "Show S01E01"}, "c1", "truncated", qpath, "in_progress", 1, "",
                              "c1:70,71", stage=stage)

    def test_rollback_before_delete(self):
        con = store.connect()
        orig = self.files[0]
        q = os.path.join(self.lib, "FrameMedic-quarantine", "Show - S01E01.mkv")
        os.makedirs(os.path.dirname(q), exist_ok=True)
        qid = engine.quick_id(orig)
        os.rename(orig, q)                         # crash happened right after the move
        aid = self._action(con, "quarantined", orig, q)
        con.execute("UPDATE actions SET quarantine_qid=? WHERE id=?", (qid, aid))   # journaled before the move
        ctx = engine.Context(settings.load())
        engine.recover_interrupted_replacements(con, ctx)
        self.assertTrue(os.path.exists(orig) and not os.path.exists(q))
        self.assertEqual(con.execute("SELECT status FROM actions WHERE id=?", (aid,)).fetchone()[0], "rolled_back")

    def test_finish_after_delete(self):
        con = store.connect()
        aid = self._action(con, "deleted", self.files[1], self.files[1] + ".q")
        ctx = engine.Context(settings.load())
        fake = FakeArr()
        ctx.arrs = {"c1": fake}
        engine.recover_interrupted_replacements(con, ctx)
        self.assertIn(("search", [70, 71]), fake.calls)
        self.assertIn(("monitor", [70, 71]), fake.calls)
        row = con.execute("SELECT status, stage FROM actions WHERE id=?", (aid,)).fetchone()
        self.assertEqual((row[0], row[1]), ("pending", "searched"))

    def _replace(self, con, arr, i=2):
        f = {"pkey": self.files[i].lower(), "path": self.files[i]}
        m = {"parent_id": 1, "item_ids": [5], "file_id": 3, "label": "Show S01E03"}
        ctx = engine.Context(settings.load())
        return engine.replace_one(con, ctx, arr, f, m, "c1", "bad", "c1:5", 0, "2026-01-01")

    def _assert_nothing_outside(self, root):
        for d, _sub, files in os.walk(root):
            for name in files:
                self.assertTrue(os.path.join(d, name).startswith(self.qroot) or os.path.join(d, name).startswith(self.lib))

    def test_refused_delete_puts_file_back(self):
        con = store.connect()
        res = self._replace(con, FakeArr(fail_delete=True))
        self.assertEqual(res["outcome"], "error")
        self.assertTrue(os.path.exists(self.files[2]))
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "rolled_back")
        self.assertFalse(os.path.exists(os.path.join(os.path.splitdrive(self.lib)[0] + os.sep, "FrameMedic-quarantine",
                                                     "2026-01-01", self.lib.lstrip("\\/")[3:])))

    def test_lost_answer_but_deleted_finishes_the_replacement(self):
        con = store.connect()
        arr = FakeArr(lost_answer=True, listed=None)               # it did delete: nothing listed now
        res = self._replace(con, arr)
        self.assertEqual(res["outcome"], "replaced")
        self.assertIn(("search", [5]), arr.calls)
        self.assertFalse(os.path.exists(self.files[2]))
        q = con.execute("SELECT quarantine_path FROM actions").fetchone()[0]
        self.assertTrue(q.startswith(self.qroot) and os.path.exists(q))

    def test_lost_answer_still_listed_keeps_it_in_quarantine(self):
        # the delete may still be on its way: nothing is put back where Sonarr/Radarr might delete it
        con = store.connect()
        res = self._replace(con, FakeArr(lost_answer=True, listed=self.files[2]))
        self.assertEqual(res["outcome"], "error")
        row = con.execute("SELECT status, quarantine_path FROM actions").fetchone()
        self.assertEqual(row[0], "needs_attention")
        self.assertTrue(os.path.exists(row[1]))
        self.assertFalse(os.path.exists(self.files[2]))

    def test_lost_answer_unknown_keeps_file_in_quarantine(self):
        con = store.connect()
        res = self._replace(con, FakeArr(lost_answer=True, listed="error"))
        self.assertEqual(res["outcome"], "error")
        row = con.execute("SELECT status, quarantine_path FROM actions").fetchone()
        self.assertEqual(row[0], "needs_attention")
        self.assertTrue(os.path.exists(row[1]))                  # kept, visible and restorable

    def test_recovery_after_crash_mid_delete_asks_first(self):
        con = store.connect()
        orig = self.files[3]
        q = os.path.join(self.qroot, "x", "Show - S01E04.mkv")
        os.makedirs(os.path.dirname(q), exist_ok=True)
        os.rename(orig, q)
        aid = self._action(con, "deleting", orig, q)
        ctx = engine.Context(settings.load())
        ctx.arrs = {"c1": FakeArr(listed="error")}
        engine.recover_interrupted_replacements(con, ctx)
        self.assertEqual(con.execute("SELECT status FROM actions WHERE id=?", (aid,)).fetchone()[0], "needs_attention")
        self.assertTrue(os.path.exists(q))
        ctx.arrs = {"c1": FakeArr(listed=orig)}       # still listed: the delete may still come, so it stays put
        con.execute("UPDATE actions SET status='in_progress' WHERE id=?", (aid,))
        engine.recover_interrupted_replacements(con, ctx)
        self.assertEqual(con.execute("SELECT status FROM actions WHERE id=?", (aid,)).fetchone()[0], "needs_attention")
        self.assertTrue(os.path.exists(q))
        self.assertFalse(os.path.exists(orig))

    def test_put_back_never_overwrites_a_new_file(self):
        con = store.connect()
        orig = self.files[4]
        q = os.path.join(self.qroot, "y", "Show - S01E05.mkv")
        os.makedirs(os.path.dirname(q), exist_ok=True)
        os.rename(orig, q)
        with open(orig, "wb") as fh:                              # a new copy arrived meanwhile
            fh.write(b"new")
        aid = self._action(con, "quarantined", orig, q)
        engine.recover_interrupted_replacements(con, engine.Context(settings.load()))
        self.assertEqual(con.execute("SELECT status FROM actions WHERE id=?", (aid,)).fetchone()[0], "needs_attention")
        self.assertTrue(os.path.exists(q))
        self.assertEqual(open(orig, "rb").read(), b"new")


if __name__ == "__main__":
    unittest.main()

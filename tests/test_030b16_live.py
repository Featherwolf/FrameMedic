"""beta.16: the run going on now, on the Dashboard (this window's scan and the nightly run alike), Stop for any
run from the sidebar, the Dashboard and the tray, and Update offering to stop a scan that's in its way."""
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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import checks, engine, live, paths, proc, settings  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
except ImportError:
    QApplication = None

_KEEP = []


def _snap(**kw):
    now = kw.pop("now", time.time())
    d = {"v": 1, "state": "running", "pid": os.getpid(), "run_id": 1, "started": now - 3600, "updated": now,
         "by": "task", "kind": "full", "sample": None, "mode": "replace", "until": None, "until_kind": None,
         "stages": ["prep", "new", "quick", "deep", "sums", "replace"], "stage": "deep",
         "step": {"label": "Deep check", "detail": "", "done": 50, "total": 1000, "since": now - 100},
         "active": [{"path": os.path.join("C:\\", "TV", "Show - S01E02.mkv"), "since": now - 130}],
         "note": "", "stopping": False, "status": "", "counts": {"probed": 15, "deep": 228, "hashed": 1,
                                                                    "verified": 0, "new_corrupt": 0,
                                                                    "new_suspect": 1, "replaced": 0}}
    d.update(kw)
    return d


class TestLiveFile(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-live-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def _live(self, **kw):
        args = dict(run_id=1, by="window", kind="full", sample=None, mode="report", until=None, until_kind=None,
                    stages=live.plan(None, "report"), stats={"probed": 3, "new_corrupt": ["a"]}, beat=False)
        args.update(kw)
        return live.Live(**args)

    def test_stages_follow_the_checks_a_run_does(self):
        self.assertEqual(live.plan(None, "replace"), ["prep", "new", "quick", "deep", "sums", "replace"])
        self.assertEqual(live.plan({"probe"}, "report"), ["prep", "new", "quick", "finish"])
        self.assertEqual(live.plan({"deep"}, "report"), ["prep", "new", "deep", "finish"])
        self.assertEqual(live.plan({"hash", "verify"}, "replace"), ["prep", "new", "sums", "replace"])
        self.assertEqual(live.plan(None, "report", sums=False), ["prep", "new", "quick", "deep", "finish"])

    def test_written_at_once_then_spaced_out_and_read_back(self):
        lv = self._live()
        d = live.read()
        self.assertEqual((d["state"], d["by"], d["stage"], d["pid"]), ("running", "window", "prep", os.getpid()))
        self.assertEqual(d["counts"]["probed"], 3)
        self.assertEqual(d["counts"]["new_corrupt"], 1)
        lv.stats["probed"] = 9
        lv.tick(1)                                     # within a second of the last write: not written yet
        self.assertEqual(live.read()["counts"]["probed"], 3)
        lv.stage("deep")                               # a change of stage always is
        d = live.read()
        self.assertEqual((d["stage"], d["counts"]["probed"]), ("deep", 9))
        lv.stage("nonsense")                           # not one of this run's stages: ignored
        self.assertEqual(live.read()["stage"], "deep")
        self.assertNotIn("_phase", live.read())
        lv.finish("completed")
        self.assertIsNone(live.read())                 # gone when the run ends
        self.assertFalse(os.path.exists(live.path() + ".tmp"))
        lv.tick(5)                                     # nothing after the end
        self.assertIsNone(live.read())

    def test_a_write_that_fails_never_reaches_the_run(self):
        with mock.patch.object(live.os, "replace", side_effect=PermissionError("in use")), \
                mock.patch.object(live.time, "sleep"):
            lv = self._live()
            self.assertFalse(lv.write(force=True))
        with mock.patch("builtins.open", side_effect=OSError("disk full")):
            self.assertFalse(lv.write(force=True))
            lv.step("Deep check", 0, 5)                # no exception either
        self.assertIsNone(live.read())                 # nothing was ever written

    def test_unreadable_or_foreign_file_reads_as_none(self):
        with open(live.path(), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertIsNone(live.read())
        with open(live.path(), "w", encoding="utf-8") as f:
            json.dump({"v": 99, "state": "running"}, f)
        self.assertIsNone(live.read())

    def test_paused_note_clears_when_checks_finish_again(self):
        lv = self._live()
        lv.progress("paused", 0, 0, "Paused while Plex is transcoding")
        self.assertEqual(live.read()["note"], "Paused while Plex is transcoding")
        lv._last = 0
        lv.progress("Deep check", 4, 10, "x.mkv")
        d = live.read()
        self.assertEqual((d["note"], d["step"]["done"]), ("", 4))
        lv.progress("stopping", 0, 0, "Finishing 2 check(s) in progress")
        lv.progress("paused", 0, 0, "Paused")          # stopping wins over a pause
        d = live.read()
        self.assertTrue(d["stopping"])
        self.assertFalse(d["stop_now"])
        self.assertEqual(d["note"], "Finishing 2 check(s) in progress")
        lv.stopping("Abandoning 2 check(s) in progress", now=True)
        self.assertTrue(live.read()["stop_now"])
        lv.checks_over()                               # what the stop waited for is done: no stale note
        d = live.read()
        self.assertEqual((d["note"], d["active"], d["stopping"]), ("", [], True))

    def test_a_stop_noticed_before_any_check_shows_and_keeps_its_reason(self):
        lv = self._live()
        lv.stop_seen("hours")
        d = live.read()
        self.assertEqual((d["stopping"], d["stop_reason"]), (True, "hours"))
        lv.stop_seen("user")                           # the first reason stays
        lv.stopping("Finishing 1 check(s) in progress")
        lv.checks_over()
        self.assertEqual(live.read()["stop_reason"], "hours")    # through the stopping notes

    def test_replacements_count_as_they_are_made(self):
        lv = self._live()
        lv.replaced_one()
        lv.replaced_one()
        lv.write(force=True)
        self.assertEqual(live.read()["counts"]["replaced"], 2)

    def test_nothing_is_written_after_the_end(self):
        lv = self._live()
        lv.finish("completed")
        self.assertFalse(lv.write(force=True))         # e.g. a heartbeat that was waiting
        self.assertIsNone(live.read())

    def test_report_only_wrap_up_isnt_called_replacements(self):
        lv = self._live()
        lv.stage("finish")
        lv.progress("replace", 0, 0, "Planning replacements")
        self.assertEqual(live.read()["step"]["label"], "Wrapping up")

    def test_failed_writes_are_spaced_out_too(self):
        calls = []

        def refuse(*a):
            calls.append(1)
            raise PermissionError("in use")
        lv = self._live()
        with mock.patch.object(live.os, "replace", side_effect=refuse), mock.patch.object(live.time, "sleep"):
            lv._last = 0
            for i in range(200):
                lv.tick(i)
                lv.heartbeat()
        self.assertLessEqual(len(calls), 4)            # one attempt (and its one retry), not 200

    def test_a_leftover_temp_file_is_never_written_through(self):
        outside = os.path.join(tempfile.mkdtemp(prefix="fm-outside-"), "keep.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("keep")
        lv = self._live()
        try:
            os.link(outside, live.path() + ".tmp")     # a hard link planted at the temporary name
        except OSError:
            self.skipTest("hard links not available here")
        lv.write(force=True)
        with open(outside, encoding="utf-8") as f:
            self.assertEqual(f.read(), "keep")
        self.assertEqual(live.read()["state"], "running")

    def test_heartbeat_keeps_it_fresh_while_the_run_reports_nothing(self):
        lv = self._live(beat=True)
        lv.MIN_GAP, lv.HEARTBEAT = 0.1, 0.3
        first = live.read()["updated"]
        until = time.time() + 5
        while time.time() < until and live.read()["updated"] == first:
            time.sleep(0.1)
        self.assertGreater(live.read()["updated"], first)
        lv.finish("completed")
        time.sleep(0.5)
        self.assertIsNone(live.read())                 # the heartbeat stopped with the run

    def test_null_stands_in_silently(self):
        live.NULL.stage("deep")
        live.NULL.active([("x", 1.0)])
        self.assertTrue(live.NULL.finished)


class TestRunWritesIt(_HomeCase):
    def test_a_run_shows_its_stages_files_and_counts_and_ends_finished(self):
        seen = {}

        def deep(cfg, path, duration, info, is_new):
            if not seen:
                until = time.time() + 6
                while time.time() < until:             # the run's loop records the files being checked
                    d = live.read() or {}
                    # the check reads the held file by Windows' own path for it, which can be spelled differently
                    # (a short 8.3 folder name, as on the build machine): compare the files, not the spelling
                    if any(os.path.exists(a["path"]) and os.path.samefile(a["path"], path)
                           for a in d.get("active") or []):
                        seen.update(d)
                        break
                    time.sleep(0.1)
            return {"status": "ok", "detail": "fake", "errors": 0}
        checks.probe, checks.deep_check = fake_probe, deep
        st = engine.run(engine.Context(settings.load()), respect_hours=False)
        self.assertEqual(st["status"], "completed")
        self.assertTrue(seen, "the file being checked never showed")
        self.assertEqual((seen["state"], seen["stage"], seen["by"]), ("running", "deep", "command"))
        self.assertEqual(seen["step"]["total"], 12)
        self.assertEqual(seen["counts"]["probed"], 12)          # the quick checks before it are counted
        self.assertIn("quick", seen["stages"])
        self.assertIsNone(live.read())                 # removed when the run ended

    def test_started_by_is_carried_and_progress_still_reaches_the_window(self):
        checks.probe = fake_probe
        ctx = engine.Context(settings.load())
        ctx.started_by = "window"
        got = []
        ctx.progress = lambda ph, d, t, cur="": got.append(ph)
        before = ctx.progress
        engine.run(ctx, respect_hours=False, quick_only=True)
        self.assertIn("Quick check", got)
        self.assertIs(ctx.progress, before)            # put back afterwards
        self.assertIsNone(getattr(ctx, "live", None))

    def test_who_and_what_are_recorded(self):
        checks.probe = fake_probe
        seen = {}

        def look(*a):
            seen.update(live.read() or {})
            return fake_probe(*a)
        checks.probe = look
        ctx = engine.Context(settings.load())
        ctx.started_by = "window"
        engine.run(ctx, respect_hours=False, quick_only=True)
        self.assertEqual((seen["by"], seen["kind"], seen["pid"]), ("window", "quick", os.getpid()))

    def test_outside_active_hours_leaves_no_run_showing(self):
        with mock.patch.object(engine.active_hours, "in_window", lambda *a, **k: False):   # put back after
            engine.run(engine.Context(settings.load()), respect_hours=True)
        self.assertIsNone(live.read())

    def test_stop_now_from_another_process_abandons_checks_in_progress(self):
        s = settings.load()
        s["schedule"]["grace_minutes"] = 10            # without "now", the checks in progress would be waited for
        settings.save(s)

        def slow_deep(cfg, path, duration, info, is_new):
            proc.run_tool([sys.executable, "-c", "import time; time.sleep(20)"], 60)
            return {"status": "corrupt", "detail": "would be wrong", "errors": 99}
        checks.probe, checks.deep_check = fake_probe, slow_deep

        def ask():
            until = time.time() + 15
            while time.time() < until and not (live.read() or {}).get("active"):
                time.sleep(0.1)
            engine.request_stop()
            time.sleep(2.5)
            self.assertTrue(engine.request_stop(now_too=True))
        threading.Thread(target=ask, daemon=True).start()
        t = time.monotonic()
        st = engine.run(engine.Context(settings.load()), respect_hours=False)
        self.assertLess(time.monotonic() - t, 15)
        self.assertEqual(st["status"], "stopped")
        self.assertGreaterEqual(st["abandoned"], 1)
        self.assertEqual(st["deep_checked"], 0)
        self.assertEqual(st["new_corrupt"], [])
        from framemedic import store
        con = store.connect()
        rows = con.execute("SELECT deep_status, verdict FROM files").fetchall()
        con.close()
        self.assertTrue(all(r["deep_status"] is None for r in rows))     # abandoned: never recorded
        self.assertFalse(any(r["verdict"] == "corrupt" for r in rows))
        self.assertFalse(engine.stop_requested())      # cleared at the end

    def test_a_garbled_stop_request_is_just_a_stop(self):
        with open(paths.stop_request_file(), "wb") as f:
            f.write(b"\xff\xfe\x00garbled")
        self.assertTrue(engine.stop_requested())
        self.assertFalse(engine.stop_now_requested())  # never an error
        engine.clear_stop_request()

    def test_stop_requests_say_whether_they_mean_now(self):
        self.assertFalse(engine.stop_now_requested())
        engine.request_stop()
        self.assertTrue(engine.stop_requested())
        self.assertFalse(engine.stop_now_requested())
        engine.request_stop(now_too=True)
        self.assertTrue(engine.stop_now_requested())
        engine.clear_stop_request()
        self.assertFalse(engine.stop_requested())


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestDescribe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_step_overall_activity_and_counts(self):
        from framemedic.gui.run_panel import describe
        now = time.time()
        v = describe(_snap(now=now), now)
        self.assertEqual(v["title"], "Scheduled scan")
        self.assertIn("Full scan", v["sub"])
        self.assertIn("Auto-replace", v["sub"])
        self.assertIn("Running 1 h 00 min", v["right"])
        self.assertIn("runs until it's finished", v["right"])
        self.assertEqual([s for _n, s in v["stages"]], ["done", "done", "done", "now", "todo", "todo"])
        self.assertIn("Deep check: 50 of 1,000 (5.0%)", v["step_text"])
        self.assertIn("30.0 files a minute", v["step_text"])
        self.assertIn("about 31 min left", v["step_text"])
        self.assertAlmostEqual(v["step_frac"], 0.05)
        self.assertIn("Stage 4 of 6 (Deep checks)", v["overall_text"])
        self.assertAlmostEqual(v["overall_frac"], (3 + 0.05) / 6)
        self.assertIn("Now checking: Show - S01E02.mkv (2 min)", v["activity"])
        self.assertIn("Show - S01E02.mkv", v["activity_tip"])
        self.assertIn("228 deep checks", v["counts"])
        self.assertIn("1 checksum ", v["counts"] + " ")
        self.assertIn("1 new suspect", v["counts"])
        self.assertIn("0 replaced", v["counts"])
        self.assertFalse(v["stale"])

    def test_end_of_active_hours_bounds_the_estimate(self):
        from framemedic.gui.run_panel import describe
        now = time.time()
        v = describe(_snap(now=now, until=now + 600, until_kind="hours"), now)
        self.assertIn("about 300 more before it stops", v["step_text"])
        self.assertNotIn("left", v["step_text"])          # not "about N min left": it stops first
        self.assertIn("(end of active hours)", v["right"])
        self.assertAlmostEqual(v["overall_frac"], 3600 / 4200, places=3)
        self.assertIn("of active hours", v["overall_text"])

    def test_no_measure_yet_stale_stopping_and_no_details(self):
        from framemedic.gui.run_panel import describe, short_text
        now = time.time()
        v = describe(_snap(now=now, step={"label": "Listing files", "detail": "Listing library files (1,234)",
                                          "done": 1234, "total": 0, "since": now - 5}, active=[]), now)
        self.assertEqual(v["step_text"], "Listing library files (1,234)")
        self.assertIsNone(v["step_frac"])
        v = describe(_snap(now=now, updated=now - 600), now)
        self.assertTrue(v["stale"])
        self.assertIn("no update from the scan since", v["activity"])
        self.assertIn("Stopping after the 1 check in progress", describe(_snap(now=now), now, 1)["activity"])
        self.assertIn("Stopping now", describe(_snap(now=now), now, 2)["activity"])
        self.assertIn("Stopping now", describe(_snap(now=now, stopping=True, stop_now=True), now, 0)["activity"])
        v = describe(_snap(now=now, stopping=True, active=[], stop_reason="hours"), now, 1)
        self.assertEqual(v["activity"], "Active hours have ended. Stopping: finishing up (progress is saved)")
        self.assertNotIn("files a minute", v["step_text"])          # no pace or estimate while stopping
        self.assertNotIn("left", v["step_text"])
        v = describe(_snap(now=now, until=now - 60, until_kind="hours"), now)    # past the end
        self.assertNotIn("more before it stops", v["step_text"])
        self.assertAlmostEqual(v["overall_frac"], 1.0)
        self.assertIn("59 min of 59 min", v["overall_text"])                    # never more than allowed
        v = describe(None, now)
        self.assertEqual(v["title"], "Scan in progress")
        self.assertIn("another version", v["sub"])
        v = describe(None, now, mine=True)
        self.assertEqual((v["title"], v["sub"]), ("Manual scan", "Starting..."))
        self.assertEqual(short_text(_snap(now=now)), "Deep check 50/1,000")
        self.assertEqual(short_text(_snap(now=now), compact=True), "Deep check 5.0%")
        self.assertEqual(short_text(_snap(now=now, stopping=True)), "Stopping")
        self.assertEqual(short_text(None), "Scan in progress")

    def test_times_say_which_day(self):
        import datetime as dt
        from framemedic.gui.run_panel import _clock
        noon = dt.datetime.combine(dt.date.today(), dt.time(12, 0))
        self.assertEqual(_clock(noon.timestamp()), "12:00")
        self.assertEqual(_clock((noon - dt.timedelta(days=1)).timestamp()), "12:00 yesterday")
        self.assertEqual(_clock((noon + dt.timedelta(days=1)).timestamp()), "12:00 tomorrow")

    def test_runs_are_called_scheduled_or_manual(self):
        from framemedic.gui.run_panel import describe, title_of, who_of
        now = time.time()
        self.assertEqual(describe(_snap(now=now, by="task"), now)["title"], "Scheduled scan")
        self.assertEqual(describe(_snap(now=now, by="window"), now)["title"], "Manual scan")
        self.assertEqual(describe(_snap(now=now, by="command"), now)["title"], "Manual scan")
        self.assertEqual((title_of({"by": "task"}), who_of({"by": "task"})), ("Scheduled scan", "the scheduled scan"))
        self.assertEqual((title_of({"by": "window"}), who_of({"by": "command"})), ("Manual scan", "the manual scan"))

    def test_garbled_values_never_break_it(self):
        from framemedic.gui.run_panel import describe
        bad = _snap(started="x", until="y", stages=["zzz"], stage=None, active=[{"path": 3}, "x"],
                    step={"label": None, "done": "?", "total": -5, "since": None}, counts={"probed": "x"})
        v = describe(bad)
        self.assertEqual(v["stages"], [])
        self.assertIsNone(v["step_frac"])

    def test_panel_shows_and_hides(self):
        from framemedic.gui.run_panel import RunPanel
        p = RunPanel()
        _KEEP.append(p)
        p.show_run(_snap(), True)
        self.assertFalse(p.isHidden())
        self.assertEqual(p.stop.text(), "Stop")
        self.assertIn("Deep checks", p.stages.text())
        p.show_run(_snap(), True, stop_state=2)
        self.assertFalse(p.stop.isEnabled())
        p.show_run(None, False)
        self.assertTrue(p.isHidden())


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestWindowStopsAnyRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FRAMEMEDIC_HOME", "FRAMEMEDIC_DEMO")}
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-window-")
        os.environ["FRAMEMEDIC_DEMO"] = "1"       # no network checks, no real scheduled task
        self._avail = QSystemTrayIcon.isSystemTrayAvailable
        QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: True)
        from framemedic.gui import app as gapp
        self.gapp = gapp
        self._patched = {n: getattr(gapp.MainWindow, n) for n in ("first_run_hint", "background_update_check")}
        gapp.MainWindow.first_run_hint = lambda self: None
        gapp.MainWindow.background_update_check = lambda self, at_start=False: None

    def tearDown(self):
        QSystemTrayIcon.isSystemTrayAvailable = self._avail
        for n, f in self._patched.items():
            setattr(self.gapp.MainWindow, n, f)
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _window(self):
        w = self.gapp.MainWindow()
        w.run_timer.stop()
        return w

    def _done(self, w):
        self.gapp.shutdown_window(w)
        _KEEP.append(w)

    def test_nightly_run_shows_and_stops_from_sidebar_and_tray(self):
        w = self._window()
        lv = live.Live(run_id=1, by="task", kind="full", sample=None, mode="replace", until=None, until_kind=None,
                       stages=live.plan(None, "replace"), stats={}, beat=False)
        lv.d["pid"] = os.getppid()                     # written by another process (the nightly task)
        lv.stage("deep")
        lv.step("Deep check", 5, 12)
        panel = w.pages["dashboard"].run_panel
        with mock.patch.object(engine, "run_active", return_value=True), \
                mock.patch("framemedic.proc.pid_alive", return_value=True):
            w.poll_run()
            self.assertFalse(panel.isHidden())
            self.assertEqual(panel.title.text(), "Scheduled scan")
            self.assertFalse(w.stop_btn.isHidden())
            self.assertFalse(w.run_btn.isEnabled())
            self.assertEqual(w.tray_run.text(), "Stop the scheduled scan (progress is saved)")
            self.assertTrue(w.tray_status.isVisible())
            self.assertIn("Deep check 5/12", w.tray_status.text())
            self.assertIn("Deep check 42%", w.side_status.lines())
            w.stop_any()                               # the sidebar's Stop
            self.assertTrue(engine.stop_requested())
            self.assertFalse(engine.stop_now_requested())
            self.assertEqual(w.stop_btn.text(), "Stop now")
            self.assertEqual(panel.stop.text(), "Stop now")
            self.assertEqual(w.tray_run.text(), "Stop now (abandon the checks in progress)")
            w._tray_run_or_stop()                      # the tray's Stop now
            self.assertTrue(engine.stop_now_requested())
            self.assertFalse(w.stop_btn.isEnabled())
            w.stop_any()                               # nothing more to ask
            self.assertTrue(engine.stop_now_requested())
        lv.finish("stopped")
        engine.clear_stop_request()
        with mock.patch.object(engine, "run_active", return_value=False):
            w.poll_run()
            self.assertTrue(panel.isHidden())
            self.assertTrue(w.stop_btn.isHidden())
            self.assertTrue(w.run_btn.isEnabled())
            self.assertEqual(w._stop_state, 0)
            self.assertEqual(w.tray_run.text(), "Run now")
            self.assertFalse(w.tray_status.isVisible())
        self._done(w)

    def test_a_crashed_runs_file_doesnt_show(self):
        w = self._window()
        lv = live.Live(run_id=1, by="task", kind="full", sample=None, mode="report", until=None, until_kind=None,
                       stages=live.plan(None, "report"), stats={}, beat=False)   # left "running": crashed
        w.poll_run()
        self.assertTrue(w.pages["dashboard"].run_panel.isHidden())     # no run holds the lock
        self.assertTrue(w.stop_btn.isHidden())
        lv.d["pid"] = 999999999                        # its process is gone
        lv.write(force=True)
        panel = w.pages["dashboard"].run_panel
        with mock.patch.object(engine, "run_active", return_value=True):     # another run (no file of its own)
            w.poll_run()
            self.assertTrue(panel.isHidden())          # not on the first look: it may be ending at once
            w.poll_run()
            self.assertFalse(panel.isHidden())
            self.assertEqual(panel.title.text(), "Scan in progress")      # the leftover's details aren't used
            self.assertNotIn("Nightly", panel.sub.full)
        self._done(w)

    def test_a_later_process_with_the_same_id_isnt_the_run(self):
        w = self._window()
        lv = live.Live(run_id=1, by="task", kind="full", sample=None, mode="report", until=None, until_kind=None,
                       stages=live.plan(None, "report"), stats={}, beat=False)
        lv.d["pid"] = os.getppid()
        lv.write(force=True)
        started = lv.d["started"]
        with mock.patch.object(engine, "run_active", return_value=True), \
                mock.patch("framemedic.proc.pid_alive", return_value=True):
            with mock.patch("framemedic.proc.process_started", return_value=started + 3600):   # given the ID later
                self.assertIsNone(w.run_state()[2])
            with mock.patch("framemedic.proc.process_started", return_value=started - 10):     # the run's own
                self.assertIsNotNone(w.run_state()[2])
                with mock.patch.object(live, "read", return_value=None):
                    self.assertIsNotNone(w.run_state()[2])      # one failed read: the last look's details
                    self.assertIsNone(w.run_state()[2])         # not twice
        self._done(w)

    def test_the_windows_own_lock_isnt_a_run(self):
        w = self._window()
        lock = engine.RunLock()
        lock.__enter__()                               # a restore, Ready to delete or an install, here
        try:
            for _ in range(3):
                w.poll_run()
            self.assertTrue(w.pages["dashboard"].run_panel.isHidden())
            self.assertTrue(w.stop_btn.isHidden())
        finally:
            lock.__exit__(None, None, None)
        self._done(w)

    def test_a_click_never_goes_further_than_its_label(self):
        w = self._window()
        with mock.patch.object(engine, "run_active", return_value=True):
            engine.request_stop()                      # the run started stopping since the button was drawn
            self.assertTrue(w.stop_any(shown=(0, False)))     # it said "Stop": nothing more is asked
            self.assertFalse(engine.stop_now_requested())
            self.assertTrue(w.stop_any(shown=(1, False)))     # it said "Stop now"
            self.assertTrue(engine.stop_now_requested())
            engine.clear_stop_request()
            self.assertFalse(w.stop_any(shown=(0, True)))     # it showed this window's scan, which has ended
            self.assertFalse(engine.stop_requested())         # so the other run isn't stopped
        self._done(w)

    def test_stop_state_follows_the_run_not_memory(self):
        w = self._window()
        with mock.patch.object(engine, "run_active", return_value=True):
            self.assertEqual(w.stop_level(False, True, None), 0)
            engine.request_stop()
            self.assertEqual(w.stop_level(False, True, None), 1)
            engine.request_stop(now_too=True)
            self.assertEqual(w.stop_level(False, True, None), 2)
            engine.clear_stop_request()                # a new run: no request, nothing remembered
            self.assertEqual(w.stop_level(False, True, None), 0)
            self.assertEqual(w.stop_level(False, True, {"stopping": True}), 1)    # e.g. the nightly tray's Stop
            self.assertEqual(w.stop_level(False, True, {"stopping": True, "stop_now": True}), 2)
        self._done(w)

    def test_tray_does_what_its_menu_said(self):
        w = self._window()
        w.poll_run()
        self.assertEqual(w.tray_run.text(), "Run now")
        with mock.patch.object(engine, "run_active", return_value=True), \
                mock.patch.object(w, "start_scan") as start:
            w._tray_run_or_stop()                      # a run started since the menu said Run now
            start.assert_called_once()                 # (start_scan refuses: it checks for a run itself)
            self.assertFalse(engine.stop_requested())  # never a stop the menu didn't offer
        w._tray_action = ("stop", 0, False)            # the menu said Stop; the run has ended since
        with mock.patch.object(w, "start_scan") as start:
            w._tray_run_or_stop()
            start.assert_not_called()                  # never a run the menu didn't offer
        self.assertFalse(engine.stop_requested())
        self._done(w)

    def test_a_finished_scan_doesnt_hold_up_updates(self):
        w = self._window()
        w.worker = mock.Mock(isRunning=mock.Mock(return_value=False))    # the last scan's worker stays here
        self.assertFalse(w._scan_running())
        w.worker.isRunning.return_value = True
        self.assertTrue(w._scan_running())
        w.worker = None
        with mock.patch.object(engine, "run_active", return_value=True):
            self.assertTrue(w._scan_running())         # the nightly run counts
        self._done(w)


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestUpdateStopsTheScanFirst(unittest.TestCase):
    INFO = {"version": "9.9.9", "notes": "", "page": "https://github.com/Featherwolf/FrameMedic/releases",
            "setup_url": None, "size": 1, "prerelease": False}

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-update-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def _dialog(self, running, stops, kind="setup"):
        from framemedic.gui.dialog_update import UpdateDialog
        d = UpdateDialog(None, dict(self.INFO), scan_running=lambda: running["on"],
                         stop_scan=lambda: stops.append(1) or True)
        _KEEP.append(d)
        d.kind = kind                                  # an installed copy (setup), unless the test says otherwise
        d._install_locked = mock.Mock()
        return d

    def _buttons(self, d):
        return [d.buttons.itemAt(i).widget().text() for i in range(1, d.buttons.count())
                if d.buttons.itemAt(i).widget()]

    def test_offers_to_stop_the_scan_then_installs_once_it_has(self):
        running, stops = {"on": True}, []
        d = self._dialog(running, stops)
        d.install()
        self.assertEqual(d.title.text(), "A scan is running")
        self.assertIn("Stop the scan and install", self._buttons(d))
        d._stop_then_install()
        self.assertEqual(stops, [1])
        self.assertEqual(d.title.text(), "Stopping the scan")
        d.install()                                    # a second press while waiting does nothing
        d._stop_then_install()                         # nor a second wait
        self.assertEqual(stops, [1])
        d._wait_tick()
        d._install_locked.assert_not_called()          # still running
        self.assertEqual(stops, [1, 1])                # asked again: a run that started meanwhile is stopped too
        running["on"] = False
        d._wait_tick()
        d._install_locked.assert_called_once()
        self.assertIsNone(d._wait_timer)

    def test_the_nightly_runs_lock_counts_even_if_the_window_missed_it(self):
        running, stops = {"on": False}, []
        d = self._dialog(running, stops)
        lock = engine.RunLock()
        lock.__enter__()                               # a run in another process holds it
        try:
            d.install()
        finally:
            lock.__exit__(None, None, None)
        d._install_locked.assert_not_called()
        self.assertEqual(d.title.text(), "A scan is running")

    def test_closing_the_dialog_never_installs_later(self):
        running, stops = {"on": True}, []
        d = self._dialog(running, stops)
        d.install()
        d._stop_then_install()
        d.reject()
        self.assertIsNone(d._wait_timer)
        running["on"] = False
        d._install_locked.assert_not_called()

    def test_dont_install_closes_the_dialog_and_ends_the_wait(self):
        running, stops = {"on": True}, []
        d = self._dialog(running, stops)
        d.install()
        d._stop_then_install()
        btn = [d.buttons.itemAt(i).widget() for i in range(1, d.buttons.count())
               if d.buttons.itemAt(i).widget() and d.buttons.itemAt(i).widget().text() == "Don't install"][0]
        btn.click()
        self.assertIsNone(d._wait_timer)
        self.assertEqual(d.result(), 0)                # rejected: closed
        running["on"] = False
        d._wait_tick()
        d._install_locked.assert_not_called()

    def test_when_the_scan_cant_be_asked_it_says_so(self):
        from framemedic.gui.dialog_update import UpdateDialog
        d = UpdateDialog(None, dict(self.INFO), scan_running=lambda: True, stop_scan=lambda: False)
        _KEEP.append(d)
        d.kind = "setup"
        d._install_locked = mock.Mock()
        d.install()
        d._stop_then_install()
        self.assertIsNone(d._wait_timer)
        self.assertIn("Couldn't ask the scan to stop", d.text.text())
        d._install_locked.assert_not_called()

    def test_a_failed_ask_while_waiting_says_so(self):
        running, answers = {"on": True}, [True, False]
        from framemedic.gui.dialog_update import UpdateDialog
        d = UpdateDialog(None, dict(self.INFO), scan_running=lambda: running["on"],
                         stop_scan=lambda: answers.pop(0))
        _KEEP.append(d)
        d.kind = "setup"
        d._install_locked = mock.Mock()
        d.install()
        d._stop_then_install()                         # asked
        d._wait_tick()                                 # a new run that couldn't be asked
        self.assertIsNone(d._wait_timer)
        self.assertIn("Couldn't ask the scan to stop", d.text.text())
        d._install_locked.assert_not_called()

    def test_a_portable_copy_saves_without_stopping_anything(self):
        running, stops = {"on": True}, []
        d = self._dialog(running, stops, kind="exe")
        d.install()
        d._install_locked.assert_called_once()         # only saves the checked download
        self.assertEqual(stops, [])

    def test_without_a_way_to_stop_it_says_so(self):
        from framemedic.gui.dialog_update import UpdateDialog
        d = UpdateDialog(None, dict(self.INFO), scan_running=lambda: True)
        _KEEP.append(d)
        d.kind = "setup"
        d.install()
        self.assertEqual(self._buttons(d), ["Close"])
        self.assertIn("Stop it, then install", d.text.text())


class TestCommandLineRun(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-cli-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def _started_by(self, argv):
        from framemedic import cli
        a = cli.build_parser().parse_args(argv)
        ctx = mock.Mock()
        result = {"status": "completed", "minutes": 0, "probed": 0, "deep_checked": 0, "new_corrupt": [],
                  "new_suspect": [], "report": ""}
        with mock.patch("framemedic.proc.hold_app_mutex"), mock.patch("framemedic.proc.lower_own_priority"), \
                mock.patch.object(cli, "_ctx", return_value=ctx), \
                mock.patch.object(engine, "run", return_value=result), mock.patch("builtins.print"):
            cli.cmd_run(a)
        return ctx.started_by

    def test_what_the_scheduled_task_starts_is_the_nightly_run(self):
        from framemedic import cli
        if not hasattr(cli, "build_parser"):
            self.skipTest("parser not exposed")
        self.assertEqual(self._started_by(["run", "--no-tray"]), "task")
        for extra in (["--ignore-hours"], ["--quick"], ["--only", "deep"], ["--sample", "5"], ["--report-only"],
                      ["--minutes", "10"]):
            self.assertEqual(self._started_by(["run", "--no-tray"] + extra), "command", extra)

    def test_uninstall_cleanup_knows_the_progress_file(self):
        from framemedic import cli
        with open(cli.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"progress.json", "progress.json.tmp"', src)



@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestStopBeforeTheScanHasStarted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_stop_pressed_early_reaches_the_run(self):
        from framemedic.gui.worker import ScanWorker
        w = ScanWorker()
        _KEEP.append(w)
        self.assertEqual(w.stop_level(), 0)
        w.cancel()                                     # before the run has its context
        self.assertEqual(w.stop_level(), 1)
        seen = {}

        def fake_run(ctx, **kw):
            seen["cancel"], seen["now"] = ctx.cancel.is_set(), ctx.stop_now.is_set()
            return {"status": "stopped"}
        with mock.patch.object(engine, "Context", return_value=mock.Mock(cancel=threading.Event(),
                                                                         stop_now=threading.Event())), \
                mock.patch.object(engine, "run", side_effect=fake_run):
            w.run()                                    # (on this thread: no Qt thread needed for the check)
        self.assertEqual(seen, {"cancel": True, "now": False})
        w.stop_now()
        self.assertEqual(w.stop_level(), 2)
        self.assertTrue(w.ctx.stop_now.is_set())


if __name__ == "__main__":
    unittest.main()

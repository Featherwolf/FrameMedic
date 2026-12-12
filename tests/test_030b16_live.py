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
                    stages=live.plan(None, "report"), stats={"probed": 3, "new_corrupt": ["a"]})
        args.update(kw)
        return live.Live(**args)

    def test_stages_follow_the_checks_a_run_does(self):
        self.assertEqual(live.plan(None, "replace"), ["prep", "new", "quick", "deep", "sums", "replace"])
        self.assertEqual(live.plan({"probe"}, "report"), ["prep", "new", "quick", "finish"])
        self.assertEqual(live.plan({"deep"}, "report"), ["prep", "new", "deep", "finish"])
        self.assertEqual(live.plan({"hash", "verify"}, "replace"), ["prep", "new", "sums", "replace"])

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
        lv.finish("completed")
        d = live.read()
        self.assertEqual((d["state"], d["status"], d["active"]), ("finished", "completed", []))
        self.assertNotIn("_phase", d)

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
        self.assertEqual(d["note"], "Finishing 2 check(s) in progress")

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
                    if any(a["path"] == path for a in d.get("active") or []):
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
        d = live.read()
        self.assertEqual((d["state"], d["status"]), ("finished", "completed"))
        self.assertEqual((d["counts"]["probed"], d["counts"]["deep"]), (12, 12))
        self.assertEqual(d["stage"], d["stages"][-1])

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
        d = live.read()
        self.assertEqual((d["by"], d["kind"]), ("window", "quick"))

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
            return {"status": "ok", "detail": "fake", "errors": 0}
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
        self.assertFalse(engine.stop_requested())      # cleared at the end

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
        self.assertEqual(v["title"], "Nightly run")
        self.assertIn("Full run", v["sub"])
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
        self.assertEqual(v["step_text"], "Listing files: Listing library files (1,234)")
        self.assertIsNone(v["step_frac"])
        v = describe(_snap(now=now, updated=now - 600), now)
        self.assertTrue(v["stale"])
        self.assertIn("no news from the run since", v["activity"])
        self.assertIn("Stopping after the checks in progress", describe(_snap(now=now), now, 1)["activity"])
        self.assertIn("Stopping now", describe(_snap(now=now), now, 2)["activity"])
        v = describe(None, now)
        self.assertEqual(v["title"], "Run in progress")
        self.assertEqual(short_text(_snap(now=now)), "Deep check 50/1,000")
        self.assertEqual(short_text(_snap(now=now), compact=True), "Deep check 5.0%")
        self.assertEqual(short_text(_snap(now=now, stopping=True)), "Stopping")
        self.assertEqual(short_text(None), "Run in progress")

    def test_times_say_which_day(self):
        import datetime as dt
        from framemedic.gui.run_panel import _clock
        noon = dt.datetime.combine(dt.date.today(), dt.time(12, 0))
        self.assertEqual(_clock(noon.timestamp()), "12:00")
        self.assertEqual(_clock((noon - dt.timedelta(days=1)).timestamp()), "12:00 yesterday")
        self.assertEqual(_clock((noon + dt.timedelta(days=1)).timestamp()), "12:00 tomorrow")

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
                       stages=live.plan(None, "replace"), stats={})
        lv.stage("deep")
        lv.step("Deep check", 5, 12)
        panel = w.pages["dashboard"].run_panel
        with mock.patch.object(engine, "run_active", return_value=True):
            w.poll_run()
            self.assertFalse(panel.isHidden())
            self.assertEqual(panel.title.text(), "Nightly run")
            self.assertFalse(w.stop_btn.isHidden())
            self.assertFalse(w.run_btn.isEnabled())
            self.assertEqual(w.tray_run.text(), "Stop the nightly run (progress is saved)")
            self.assertTrue(w.tray_status.isVisible())
            self.assertIn("Deep check 5/12", w.tray_status.text())
            self.assertIn("Deep check 42%", w.side_status.lines())
            w.stop_any()                               # the sidebar's Stop
            self.assertTrue(engine.stop_requested())
            self.assertFalse(engine.stop_now_requested())
            self.assertEqual(w.stop_btn.text(), "Stop now")
            self.assertEqual(panel.stop.text(), "Stop now")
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
        live.Live(run_id=1, by="task", kind="full", sample=None, mode="report", until=None, until_kind=None,
                  stages=live.plan(None, "report"), stats={})          # left "running", but no run holds the lock
        w.poll_run()
        self.assertTrue(w.pages["dashboard"].run_panel.isHidden())
        self.assertTrue(w.stop_btn.isHidden())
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

    def _dialog(self, running, stops):
        from framemedic.gui.dialog_update import UpdateDialog
        d = UpdateDialog(None, dict(self.INFO), scan_running=lambda: running["on"], stop_scan=lambda: stops.append(1))
        _KEEP.append(d)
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
        d._wait_tick()
        d._install_locked.assert_not_called()          # still running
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

    def test_without_a_way_to_stop_it_says_so(self):
        from framemedic.gui.dialog_update import UpdateDialog
        d = UpdateDialog(None, dict(self.INFO), scan_running=lambda: True)
        _KEEP.append(d)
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
        src = open(cli.__file__, encoding="utf-8").read()
        self.assertIn('"progress.json", "progress.json.tmp"', src)


if __name__ == "__main__":
    unittest.main()

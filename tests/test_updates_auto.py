"""Update checks at start-up and every N hours, and installing updates automatically only when it's safe."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import settings, updater  # noqa: E402


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-upd-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestWhenToCheck(unittest.TestCase):
    def test_start_up_checks_unless_one_ran_within_the_hour(self):
        now = 1_000_000.0
        self.assertTrue(updater.check_due(True, 24, last_check=0, now_ts=now))
        self.assertTrue(updater.check_due(True, 24, last_check=now - 2 * 3600, now_ts=now))
        self.assertFalse(updater.check_due(True, 24, last_check=now - 30 * 60, now_ts=now))

    def test_then_every_n_hours(self):
        now = 1_000_000.0
        self.assertFalse(updater.check_due(False, 24, last_check=now - 23 * 3600, now_ts=now))
        self.assertTrue(updater.check_due(False, 24, last_check=now - 25 * 3600, now_ts=now))
        self.assertTrue(updater.check_due(False, 6, last_check=now - 7 * 3600, now_ts=now))
        self.assertTrue(updater.check_due(False, 0, last_check=now - 3601, now_ts=now))       # at least hourly
        self.assertFalse(updater.check_due(False, "x", last_check=now - 3601, now_ts=now))    # bad value: 24 h

    def test_defaults(self):
        up = settings.DEFAULTS["updates"]
        self.assertEqual((up["check_on_start"], up["check_every_hours"], up["auto_install"]), (True, 24, False))


class TestWhetherToInstallByItself(_Home):
    def _s(self, auto=True, betas=False):
        return {"updates": {"auto_install": auto, "include_betas": betas}}

    def _info(self, v="99.0.0", pre=False, setup=True):
        return {"version": v, "prerelease": pre, "setup_url": "x" if setup else ""}

    def decide(self, s=None, info=None, **kw):
        args = dict(scan_running=False, mode="setup", admin=False, declined="")
        args.update(kw)
        return updater.auto_install_decision(s or self._s(), info if info is not None else self._info(), **args)[0]

    def test_installs_only_when_everything_allows_it(self):
        self.assertEqual(self.decide(), "install")
        self.assertEqual(self.decide(mode="exe", info=self._info(setup=False)), "notify")   # a portable copy: by hand
        self.assertEqual(self.decide(s=self._s(auto=False)), "none")             # off by default
        self.assertEqual(self.decide(info={}), "none")
        self.assertEqual(self.decide(scan_running=True), "wait")                # never during a scan
        self.assertEqual(self.decide(admin=True), "notify")                     # never an unattended admin prompt
        self.assertEqual(self.decide(declined="99.0.0"), "none")                # you said Not now
        self.assertEqual(self.decide(mode=""), "none")                          # running from source
        self.assertEqual(self.decide(info=self._info(setup=False)), "notify")   # installed copy, no installer
        self.assertEqual(self.decide(info=self._info(pre=True)), "none")        # betas off
        self.assertEqual(self.decide(s=self._s(betas=True), info=self._info(pre=True)), "install")
        self.assertEqual(self.decide(info=self._info(v="0.0.1")), "none")       # never older
        self.assertEqual(self.decide(info=self._info(v="0.3.0-beta.4")), "none")   # superseded

    def test_a_failed_automatic_install_waits_a_day(self):
        updater.record_auto_failure("99.0.0", "disk full")
        self.assertEqual(self.decide(), "notify")
        self.assertTrue(updater.auto_failed_recently("99.0.0"))
        self.assertFalse(updater.auto_failed_recently("99.0.0", now_ts=time.time() + 25 * 3600))
        self.assertFalse(updater.auto_failed_recently("99.0.1"))

    def test_a_skipped_version_is_never_installed(self):
        updater.skip_version("99.0.0")
        self.assertEqual(self.decide(), "none")

    def test_superseded_betas_are_never_offered(self):
        updater._save_state(latest={"version": "0.3.0-beta.4", "prerelease": True})
        s = settings.load()
        s["updates"]["include_betas"] = True
        settings.save(s)
        self.assertIsNone(updater.pending_update())


try:
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
except ImportError:
    QApplication = None
_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestTheWindowChecksAndInstalls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FRAMEMEDIC_HOME", "FRAMEMEDIC_DEMO")}
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-upd-win-")
        os.environ["FRAMEMEDIC_DEMO"] = "1"
        from framemedic.gui import app as gapp
        self.gapp = gapp
        self._hint = gapp.MainWindow.first_run_hint
        gapp.MainWindow.first_run_hint = lambda self: None
        self._quit = QApplication.quit
        QApplication.quit = staticmethod(lambda: None)

    def tearDown(self):
        QApplication.quit = self._quit
        self.gapp.MainWindow.first_run_hint = self._hint
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _window(self):
        w = self.gapp.MainWindow()
        _KEEP.append(w)
        return w

    def test_a_check_runs_every_quarter_hour_tick_when_due(self):
        w = self._window()
        self.assertTrue(w.update_timer.isActive())
        self.assertEqual(w.update_timer.interval(), 15 * 60 * 1000)
        found = {"version": "99.0.0", "prerelease": False, "setup_url": "x"}

        def sync_job(owner, fn, *a, on_done=None, **k):
            r = fn()
            if on_done:
                on_done(r)
        with mock.patch.object(updater, "check_due", return_value=True), \
                mock.patch.object(updater, "latest", return_value=found) as latest, \
                mock.patch.object(updater, "pending_update", return_value=found), \
                mock.patch("framemedic.gui.worker.run_job", sync_job), \
                mock.patch.object(w, "_maybe_auto_install") as auto:
            w.background_update_check(at_start=True)
        latest.assert_called_once()
        auto.assert_called_once()
        self.assertEqual(w._update_info, found)
        self.gapp.shutdown_window(w)

    def test_automatic_install_waits_for_a_scan_and_honours_not_now(self):
        w = self._window()
        s = settings.load()
        s["updates"]["auto_install"] = True
        settings.save(s)
        found = {"version": "99.0.0", "prerelease": False, "setup_url": "x"}
        with mock.patch.object(updater, "pending_update", return_value=found), \
                mock.patch.object(updater, "install_mode", return_value="setup"), \
                mock.patch.object(updater, "needs_admin", return_value=False), \
                mock.patch.object(w, "_scan_running", return_value=True), \
                mock.patch("framemedic.gui.worker.run_job") as rj:
            w._maybe_auto_install()
        rj.assert_not_called()                                           # a scan is running: wait
        path = os.path.join(os.environ["FRAMEMEDIC_HOME"], "new.exe")
        open(path, "wb").close()
        with mock.patch.object(updater, "run_setup") as setup, mock.patch.object(w, "quit_app") as quit_:
            w._auto_ready(found, "setup", path)
            box = w._auto_box
            self.assertIsNotNone(box)
            later = [b for b in box.buttons() if b.text() == "Not now"][0]
            later.click()
        setup.assert_not_called()
        quit_.assert_not_called()
        self.assertEqual(w._auto_declined, "99.0.0")
        with mock.patch.object(updater, "pending_update", return_value=found), \
                mock.patch.object(updater, "install_mode", return_value="setup"), \
                mock.patch.object(updater, "needs_admin", return_value=False), \
                mock.patch.object(w, "_scan_running", return_value=False), \
                mock.patch("framemedic.gui.worker.run_job") as rj:
            w._maybe_auto_install()
        rj.assert_not_called()                                           # not again this session
        self.gapp.shutdown_window(w)

    def test_install_now_installs_unless_a_scan_started(self):
        w = self._window()
        found = {"version": "99.0.0"}
        s = settings.load()
        s["updates"]["auto_install"] = True
        settings.save(s)
        decided = mock.patch.multiple(updater, pending_update=mock.DEFAULT, install_mode=mock.DEFAULT,
                                      needs_admin=mock.DEFAULT)
        m = decided.start()
        self.addCleanup(decided.stop)
        found["setup_url"] = "x"
        m["pending_update"].return_value, m["install_mode"].return_value = found, "setup"
        m["needs_admin"].return_value = False
        path = os.path.join(os.environ["FRAMEMEDIC_HOME"], "FrameMedic-Setup.exe")
        open(path, "wb").close()
        w._auto_path = ("99.0.0", "setup", r"C:\\Apps\\FrameMedic\\FrameMedic.exe", path, "x")
        with mock.patch.object(updater, "run_setup") as setup, mock.patch.object(w, "quit_app") as quit_, \
                mock.patch.object(updater, "current_exe", return_value=r"C:\\Apps\\FrameMedic\\FrameMedic.exe"), \
                mock.patch.object(w, "_scan_running", return_value=True):
            w._auto_install(found, "setup", path)
        setup.assert_not_called()                                        # a scan started meanwhile: later
        with mock.patch.object(updater, "run_setup") as setup, mock.patch.object(w, "quit_app") as quit_, \
                mock.patch.object(updater, "current_exe", return_value=r"C:\\Apps\\FrameMedic\\FrameMedic.exe"), \
                mock.patch.object(w, "_scan_running", return_value=False):
            w._auto_install(found, "setup", path)
        setup.assert_called_once()
        quit_.assert_called_once()
        self.gapp.shutdown_window(w)


if __name__ == "__main__":
    unittest.main()

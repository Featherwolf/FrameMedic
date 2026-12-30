"""0.3.1: nothing in the sidebar is cut off: long lines shorten (or the scan's own lines wrap), bubbles wrap to
the room there is, the page list is never squeezed, and the status block scrolls when open groups don't fit."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
except ImportError:
    QApplication = None


_KEEP = []

LONG_ROWS = [("header", "Scan"), ("item", "Next scan tomorrow 01:00 (Deep checks, then checksums)", "unknown", "t", 0),
             ("header", "Connections")]
for _i, _n in enumerate(["Sonarr", "Radarr", "Sonarr 4K Anime Library", "Radarr UHD Remux Collection",
                         "Plex Media Server", "Jellyfin", "Emby", "Local folders"]):
    LONG_ROWS.append(("item", _n, ["ok", "warn", "bad", "unknown"][_i % 4], _n, 0))
    LONG_ROWS.append(("item", rf"\\NAS-SERVER-01\media\television\series-{_i}", "ok", "p", 1))
LONG_ROWS.append(("header", "Drives"))
for _i in range(11):
    LONG_ROWS.append(("item", f"Disk {_i}: Seagate IronWolf Pro 18TB ST18000NE000", ["ok", "warn"][_i % 2], "d", 0))


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestNothingInTheSidebarIsCutOff(unittest.TestCase):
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
        from framemedic.gui import app as gapp, theme
        self.gapp = gapp
        theme.apply(self.app)
        self._patched = {n: getattr(gapp.MainWindow, n) for n in ("first_run_hint", "background_update_check")}
        gapp.MainWindow.first_run_hint = lambda self: None
        gapp.MainWindow.background_update_check = lambda self, at_start=False: None
        self._quit = QApplication.quit
        QApplication.quit = staticmethod(lambda: None)

    def tearDown(self):
        QApplication.quit = self._quit
        QSystemTrayIcon.isSystemTrayAvailable = self._avail
        for n, f in self._patched.items():
            setattr(self.gapp.MainWindow, n, f)
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _window(self, height):
        w = self.gapp.MainWindow()
        self.addCleanup(self._done, w)
        w.resize(1280, height)
        w.show()
        self._settle()
        return w

    def _done(self, w):
        w.quit_app(force=True)
        self.gapp.shutdown_window(w)
        _KEEP.append(w)            # deleted with the application at exit, not by Python's garbage collector

    def _settle(self):
        for _ in range(30):
            self.app.processEvents()

    def _show(self, w, rows, opened):
        sb = w.side_status
        show = type(sb).set_rows              # only these: the window's own rows come whenever its background check is done
        sb.set_rows = lambda own, force=False: None
        sb.open = set(opened)
        show(sb, rows, force=True)
        self._settle()
        return sb

    def assertNothingCutOff(self, w):
        from framemedic.gui import sidebar
        nav = w.nav
        self.assertEqual(nav.verticalScrollBar().maximum(), 0)           # every page shows, whole
        last = nav.visualItemRect(nav.item(nav.count() - 1))
        self.assertLessEqual(last.bottom(), nav.viewport().height())
        sb = w.side_status
        right = sb.contentsRect().right() + 1
        for lb in sb.findChildren(sidebar.QLabel):
            if lb.objectName() != "sideLine" or not lb.isVisibleTo(sb):
                continue
            if isinstance(lb, sidebar.ElidedLabel):
                self.assertLessEqual(lb.fontMetrics().horizontalAdvance(lb.text()), lb.contentsRect().width(),
                                     lb.full_text())
                self.assertIn(lb.full_text(), [r[1] for r in sb._rows])
            else:
                self.assertTrue(lb.wordWrap(), lb.text())
            self.assertLessEqual(lb.mapTo(sb, QPoint(lb.width(), 0)).x(), right, lb.text())
        for b in sb.findChildren(sidebar.Bubble):
            if b.isVisibleTo(sb):
                self.assertLessEqual(b.mapTo(sb, QPoint(b.width(), 0)).x(), right)

    def test_long_names_many_drives_and_a_short_window(self):
        for height in (640, 900):
            w = self._window(height)
            for opened in (set(), {"Connections", "Drives"}):
                with self.subTest(height=height, opened=sorted(opened)):
                    sb = self._show(w, LONG_ROWS, opened)
                    self.assertNothingCutOff(w)
                    self.assertGreater(sb.per_row(), 1)
                    self.assertEqual(sb.lines(), [r[1] for r in LONG_ROWS])      # nothing lost, only shortened
            w.close()

    def test_the_window_keeps_its_size_when_stop_appears(self):
        w = self._window(640)
        self._show(w, LONG_ROWS, set())
        before = w.minimumSizeHint().height()
        w.stop_btn.show()
        self._settle()
        self.assertLessEqual(w.minimumSizeHint().height(), before)
        self.assertNothingCutOff(w)
        w.stop_btn.hide()

    def test_long_text_on_a_page_wraps_so_the_window_fits_a_small_screen(self):
        from PySide6.QtWidgets import QLabel
        w = self._window(700)
        for key, page in w.pages.items():
            w.go_to(key)
            self._settle()
            for lb in page.findChildren(QLabel):
                if len(lb.text()) > 90:
                    self.assertTrue(lb.wordWrap(), f"{key}: {lb.text()}")

    def test_the_real_scheduled_task_is_never_asked_in_demo_mode(self):
        from unittest import mock
        from framemedic import advisor, scheduler
        advisor._task_cache.update(at=0, value=None)
        with mock.patch.object(scheduler, "status", side_effect=AssertionError("asked the real task")):
            self.assertTrue(advisor._task_status()["installed"])
        advisor._task_cache.update(at=0, value=None)

    def test_no_background_job_starts_once_the_window_is_shut_down(self):
        from framemedic.gui.worker import run_job
        w = self._window(700)
        self.gapp.shutdown_window(w)
        self.assertIsNone(run_job(w, lambda: None))                       # (a thread running at exit aborts)
        self.assertIsNone(run_job(w.pages["files"], lambda: None))
        from PySide6.QtCore import QThread
        w.refresh_findings()                                              # (what a queued signal could start)
        self.assertFalse(any(t.isRunning() for t in w.findChildren(QThread)))

    def test_replacements_downloading_are_listed(self):
        w = self._window(700)
        for i in range(5):
            w.con.execute("INSERT INTO actions(pkey, label, status, created, updated) VALUES(?, ?, 'pending', 1, 1)",
                          (f"k{i}", f"Harbor Lights S01E0{i + 1}"))
        w.con.commit()
        ids = [r[0] for r in w.con.execute("SELECT id FROM actions ORDER BY id")]
        from unittest import mock
        with mock.patch.object(w, "refresh_queue", lambda: None):          # (the window's own refresh waits)
            w.queue_progress = {ids[0]: "downloading 42%, about 12 min left",
                                ids[1]: "import blocked (see Sonarr's queue)", ids[2]: "queued", ids[3]: "queued",
                                ids[4]: "queued"}
            w.update_glance()
            self._settle()
        lines = w.side_status.lines()
        self.assertIn("Replacements", lines)
        self.assertIn("Harbor Lights S01E01: downloading 42%, about 12 min left", lines)
        self.assertIn("and 2 more (see Replacements)", lines)
        self.assertNothingCutOff(w)

    def test_an_automatic_check_never_pops_up_an_error(self):
        from unittest import mock
        w = self._window(700)
        w.worker = mock.Mock(fail_page=None)
        w.worker.paths = ["x.mkv"]
        w.worker.isRunning.return_value = False
        with mock.patch.object(self.gapp, "error") as err, mock.patch.object(self.gapp, "error_with_action") as ewa:
            w.on_fail("Another scan is already running.")
        err.assert_not_called()
        ewa.assert_not_called()
        self.assertIn("didn't go ahead", w.phase.text())
        w.worker = None

    def test_only_your_own_stop_pauses_the_checks_of_new_downloads(self):
        import time as _t
        from unittest import mock
        w = self._window(700)
        for cancel, no_pause, paused in ((True, False, True), (False, False, False), (True, True, False)):
            w._imports_paused_until = 0
            w.worker = mock.Mock()
            w.worker.paths, w.worker._cancel_asked = ["x.mkv"], cancel
            w._no_short_pause = no_pause
            self.assertTrue(w._short_run_ended(True))
            self.assertEqual(w._imports_paused_until > _t.monotonic(), paused, (cancel, no_pause))
        w.worker = None

    def test_no_check_starts_while_quitting_or_paused(self):
        from unittest import mock
        w = self._window(700)
        with mock.patch.object(w, "start_scan") as start:
            w._quitting = True
            w._check_new_imports(["x.mkv"])
            w._quitting = False
        start.assert_not_called()
        import time as _t
        from framemedic.gui import worker as worker_mod
        w._demo, w._imports_paused_until = False, _t.monotonic() + 3600
        with mock.patch.object(worker_mod, "run_job") as job:
            w.poll_new_imports()
        job.assert_not_called()
        w._demo = True

    def test_quitting_during_an_automatic_check_asks_nothing(self):
        from unittest import mock
        w = self._window(700)
        w.worker = mock.Mock()
        w.worker.paths = ["x.mkv"]
        w.worker.isRunning.return_value = True
        w.worker.wait.return_value = True
        with mock.patch.object(self.gapp, "confirm") as ask:
            w.quit_app()
        ask.assert_not_called()
        w.worker.stop_now.assert_called()
        w.worker = None

    def test_a_line_is_plain_text_never_html(self):
        from PySide6.QtCore import Qt
        from framemedic.gui import sidebar
        from unittest import mock
        w = self._window(700)
        title = "<b>Show</b><br><br><br><br>x"        # (markup that loads nothing: tests never reach the network)
        with mock.patch.object(w, "update_glance", lambda *a, **k: None):    # (the window's own refresh waits)
            sb = self._show(w, [("header", "Replacements"), ("item", title, "busy", title, 0),
                                ("header", "Scan"), ("item", title, "unknown", title, 0)], set())
        labels = [lb for lb in sb.findChildren(sidebar.QLabel) if lb.objectName() == "sideLine"
                  and lb.isVisibleTo(sb)]                # (earlier rows wait hidden for deletion)
        self.assertEqual(len(labels), 2, [lb.text() for lb in labels])
        for lb in labels:
            self.assertEqual(lb.textFormat(), Qt.PlainText)
            self.assertTrue(lb.toolTip().startswith("<p>&lt;b&gt;"), lb.toolTip())
            self.assertLess(lb.height(), 80)                     # one or two plain lines, never an image

    def test_an_everyday_sidebar_needs_no_scrolling(self):
        w = self._window(900)
        rows = [("header", "Scan"), ("item", "Automatic scans off", "unknown", "t", 0), ("header", "Connections"),
                ("item", "Sonarr", "ok", "s", 0), ("item", r"D:\TV", "ok", "p", 1), ("item", "Radarr", "ok", "r", 0),
                ("header", "Drives")] + [("item", f"Disk {i}", "ok", "d", 0) for i in range(4)]
        self._show(w, rows, {"Connections"})
        scroll = w.side_status.parentWidget().parentWidget()                   # (its scroll area)
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        self.assertNothingCutOff(w)


if __name__ == "__main__":
    unittest.main()

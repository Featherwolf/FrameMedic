"""Closing the window hides it to the notification area (by default); Quit really quits; tips dismiss."""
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
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
except ImportError:
    QApplication = None


_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestWindowClose(unittest.TestCase):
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
        self.quits = []
        self._quit = QApplication.quit
        QApplication.quit = staticmethod(lambda: self.quits.append(1))

    def _done(self, w):
        """Wait for the window's background helpers and delete it now, while the application exists."""
        self.gapp.shutdown_window(w)
        _KEEP.append(w)            # deleted with the application at exit, not by Python's garbage collector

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

    def test_close_hides_to_tray_then_quit_quits(self):
        from framemedic import settings
        w = self.gapp.MainWindow()
        w.show()
        self.assertIsNotNone(w.tray)
        w.close()
        self.assertFalse(w.isVisible())
        self.assertEqual(self.quits, [])                          # still running, in the tray
        self.assertTrue(settings.load()["ui"].get("tray_hint_shown"))
        w.show_window()
        self.assertTrue(w.isVisible())
        w.quit_app()
        self.assertEqual(self.quits, [1])
        self._done(w)

    def test_close_quits_when_tray_is_switched_off(self):
        from framemedic import settings
        s = settings.load()
        s["ui"]["close_to_tray"] = False
        settings.save(s)
        w = self.gapp.MainWindow()
        w.show()
        w.close()
        self.assertEqual(self.quits, [1])
        self._done(w)

    def test_dismissed_tip_is_saved(self):
        from framemedic import settings
        w = self.gapp.MainWindow()
        w.dismiss_tip("plex_off")
        self.assertIn("plex_off", settings.load()["ui"]["dismissed_tips"])
        w.quit_app(force=True)
        self._done(w)


    def test_appearance_switches_straight_away(self):
        from framemedic.gui import theme
        w = self.gapp.MainWindow()
        combo = w.pages["settings"].widgets[("ui", "theme")]
        combo.setCurrentIndex(combo.findData("dark"))
        self.assertEqual(theme.current["page"], theme.DARK["page"])
        combo.setCurrentIndex(combo.findData("light"))
        self.assertEqual(theme.current["page"], theme.LIGHT["page"])
        from framemedic import settings
        self.assertEqual(settings.load()["ui"]["theme"], "light")
        w.quit_app(force=True)
        self._done(w)


    def test_sidebar_status_is_grouped_one_per_row(self):
        from framemedic import settings
        s = settings.load()
        rad = settings.new_connection("radarr")
        rad.update(name="Radarr", libraries=[{"path": r"D:\Movies", "local": "", "enabled": True}])
        son = settings.new_connection("sonarr")
        son.update(name="Sonarr", libraries=[{"path": r"D:\TV", "local": "", "enabled": True},
                                             {"path": r"E:\Kids", "local": "", "enabled": True}])
        s["connections"] = [rad, son]                       # stored Radarr first: shown Sonarr first
        settings.save(s)
        w = self.gapp.MainWindow()
        self.addCleanup(self._done, w)                  # even if an assertion fails
        w.update_glance()
        lines = w.side_status.lines()
        self.assertEqual(lines[0], "Scan")
        i = lines.index("Connections")
        self.assertEqual(lines[i + 1:i + 6], ["Sonarr", r"D:\TV", r"E:\Kids", "Radarr", r"D:\Movies"])
        self.assertEqual(lines[i + 6], "Drives")
        # collapsed: one bubble per connection (grey until checked); the caret opens the full list
        lv = w.side_status.bubble_levels("Connections")
        self.assertEqual(len(lv), 2)
        self.assertTrue(set(lv) <= {"ok", "warn", "bad", "unknown"})
        from framemedic.gui import sidebar
        self.assertFalse(any(isinstance(x, sidebar.QLabel) and x.objectName() == "sideLine" and x.text() == "Sonarr"
                             for x in w.side_status.findChildren(sidebar.QLabel) if x.isVisibleTo(w.side_status)))
        w.side_status.toggle("Connections")
        names = [x.text() for x in w.side_status.findChildren(sidebar.QLabel) if x.objectName() == "sideLine"
                 and not x.isHidden()]
        self.assertIn("Sonarr", names)
        self.assertIn("Connections", sidebar.load_open())          # remembered
        w.side_status.toggle("Connections")
        w.quit_app(force=True)

    def test_deep_check_order_in_settings(self):
        from framemedic import settings
        from framemedic.engine import RISK_DEFAULT_ORDER
        w = self.gapp.MainWindow()
        self.addCleanup(self._done, w)
        page = w.pages["settings"]
        page.reload()
        lw = page.widgets[("checks", "deep_order")]
        self.assertEqual([lw.item(i).data(0x0100) for i in range(lw.count())], RISK_DEFAULT_ORDER)
        it = lw.takeItem(2)                          # move "shorter than its expected runtime" to the top
        lw.insertItem(0, it)
        settings.save(page.collect())                # what Save writes (without its "Saved." message box)
        self.assertEqual(settings.load()["checks"]["deep_order"][0], "runtime")
        page.reload()
        self.assertEqual(lw.item(0).data(0x0100), "runtime")
        w.quit_app(force=True)

    def test_sidebar_bubble_for_a_connection_and_its_folders(self):
        from framemedic.gui import sidebar
        self.assertEqual(sidebar.summary_level("bad", ["ok"]), "bad")
        self.assertEqual(sidebar.summary_level("ok", ["ok", "bad"]), "warn")     # works, but a folder doesn't
        self.assertEqual(sidebar.summary_level("ok", ["ok", "unknown"]), "unknown")
        self.assertEqual(sidebar.summary_level("ok", ["ok"]), "ok")


if __name__ == "__main__":
    unittest.main()

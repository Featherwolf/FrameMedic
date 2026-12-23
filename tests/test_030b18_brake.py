"""beta.18: the safety brake's notice is short and tidy (old brakes too), with a Brake settings button; runs are
called scheduled or manual scans."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import engine, settings  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication, QPushButton, QSystemTrayIcon
except ImportError:
    QApplication = None

_KEEP = []

SIG = "[matroska,webm @ #] element at # ending at # exceeds containing master element ending at #"
# a brake as beta.17 and earlier wrote it (the user's own, word for word)
OLD_SIG_BRAKE = ("2026-12-12 11:40 Safety brake: 5 files are flagged only for the same kind of error message "
                 f"(\"{SIG}\"). That's more likely a checking problem than damage, so nothing is replaced until "
                 f"you've looked at a few of them and released the brake.\nsignature: {SIG}\n")
OLD_COUNT_BRAKE = ("2026-12-11 09:32 Safety brake: 49 new corrupt files in one run (limit 25). Automatic replacement "
                   "is paused until you check the drives and release the brake.\n")


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-brake-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestBrakeView(_Home):
    def test_an_old_same_error_brake_reads_short(self):
        v = engine.brake_view(OLD_SIG_BRAKE)
        self.assertEqual(v["when"], "2026-12-12 11:40")
        self.assertEqual(v["kind"], "same")
        self.assertEqual(v["why"], "5 files are flagged only for the same kind of error (a damaged batch, or a "
                                   "checking problem)")
        self.assertEqual(v["todo"], "Look at a few of them, then release the brake.")
        self.assertEqual(v["error"], SIG)
        self.assertNotIn("signature", v["why"] + v["todo"])
        self.assertNotIn("Safety brake", v["why"])

    def test_an_old_count_brake_reads_short(self):
        v = engine.brake_view(OLD_COUNT_BRAKE)
        self.assertEqual((v["when"], v["error"]), ("2026-12-11 09:32", ""))
        self.assertEqual((v["kind"], v["why"]), ("count", "a run found 49 new corrupt files (the limit is 25)"))
        self.assertEqual(v["todo"], "Check your drives, then release the brake.")

    def test_new_brakes_are_short_keep_their_format_and_read_the_same(self):
        s = settings.load()
        ctx = mock.Mock(cfg={"replace": {**s["replace"], "brake_enabled": True, "abort_if_new_corrupt_over": 25}})
        self.assertTrue(engine.apply_brake(ctx, 49))
        text = engine.brake_text()
        self.assertRegex(text, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} Safety brake: 49 new corrupt files")
        self.assertLess(len(text), 130)
        v = engine.brake_view(text)
        self.assertEqual(v["why"], "a run found 49 new corrupt files (the limit is 25)")
        self.assertTrue(engine.release_brake(reviewed=text))

    def test_a_new_same_error_brake_is_still_released_and_accepted(self):
        # the brake as signature_brake writes it, from files flagged only for the same kind of error
        con = mock.Mock()
        detail = "12 decode errors e.g. [matroska,webm @ 0x1] Element at 0x2 ending at 0x3 exceeds containing master element ending at 0x4"
        con.execute.return_value.fetchall.return_value = [{"pkey": str(i), "deep_detail": detail, "restored": 0}
                                                          for i in range(5)]
        s = settings.load()
        ctx = mock.Mock(cfg={"replace": {**s["replace"], "brake_enabled": True, "brake_same_message_files": 3}})
        self.assertTrue(engine.signature_brake(con, ctx))
        text = engine.brake_text()
        self.assertIn("signature: " + SIG, text)
        self.assertNotIn("more likely a checking problem", text)
        v = engine.brake_view(engine.brake_text())
        self.assertEqual((v["error"], v["kind"]), (SIG, "same"))
        self.assertTrue(engine.release_brake(reviewed=engine.brake_text()))
        self.assertIn(SIG, engine.brake_acknowledged())            # that kind won't brake again

    def test_text_it_doesnt_know_is_shown_as_it_is(self):
        v = engine.brake_view("a brake")
        self.assertEqual((v["why"], v["todo"], v["when"], v["kind"]), ("a brake", "", "", "other"))
        for empty in ("", engine.EMPTY_BRAKE):          # said once, not "Safety brake ... Safety brake"
            self.assertTrue(engine.brake_view(empty)["why"].startswith("Its details weren't saved"))

    def test_command_line_says_it_in_one_line(self):
        self.assertEqual(engine.brake_summary(OLD_COUNT_BRAKE),
                         "A run found 49 new corrupt files (the limit is 25). Check your drives, then release the brake.")

    def test_a_signature_never_ends_in_a_space(self):
        detail = "12 decode errors e.g. " + "x" * 159 + " tail"          # cut at 160: would end in a space
        sig = engine.signature(detail)
        self.assertEqual(sig, sig.rstrip())
        self.assertEqual(len(sig), 159)


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestBrakeNotice(_Home):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_notice_text(self):
        from framemedic.gui.page_dashboard import brake_banner_text
        today = OLD_SIG_BRAKE.replace("2026-12-12 11:40", f"{dt.datetime.now():%Y-%m-%d} 11:40")
        t = brake_banner_text(today)
        self.assertTrue(t.startswith("<b>Safety brake on since 11:40:</b> replacements and automatic deletions are "
                                     "paused because 5 files are flagged only for the same kind of error"))
        self.assertIn(". Look at a few of them, then release the brake.", t)
        self.assertIn("Kind of error: <i>[matroska,webm @ #] element at #", t)
        self.assertEqual(t.split("<br>")[0].count(". "), 1)      # two sentences
        self.assertNotIn("signature:", t)
        self.assertNotIn("Safety brake:", t)
        self.assertEqual(t.count("Safety brake"), 1)
        old = f"{dt.date.today() - dt.timedelta(days=5):%Y-%m-%d}"
        t = brake_banner_text(OLD_COUNT_BRAKE.replace("2026-12-11", old))     # an older date: shown with its date
        self.assertIn(f"since {old} 09:32", t)
        y = f"{dt.date.today() - dt.timedelta(days=1):%Y-%m-%d}"
        self.assertIn("since yesterday 09:32", brake_banner_text(OLD_COUNT_BRAKE.replace("2026-12-11", y)))
        self.assertNotIn("Error message", t)
        self.assertIn("&lt;b&gt;", brake_banner_text("<b>not markup</b>"))     # text is never read as markup

    def _window(self):
        self._env = {k: os.environ.get(k) for k in ("FRAMEMEDIC_DEMO",)}
        os.environ["FRAMEMEDIC_DEMO"] = "1"
        from framemedic.gui import app as gapp
        self.gapp = gapp
        with mock.patch.object(gapp.MainWindow, "first_run_hint", lambda self: None), \
                mock.patch.object(gapp.MainWindow, "background_update_check", lambda self, at_start=False: None), \
                mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False)):
            w = gapp.MainWindow()
        w.run_timer.stop()
        return w

    def _done(self, w):
        self.gapp.shutdown_window(w)
        _KEEP.append(w)
        if self._env["FRAMEMEDIC_DEMO"] is None:
            os.environ.pop("FRAMEMEDIC_DEMO", None)
        else:
            os.environ["FRAMEMEDIC_DEMO"] = self._env["FRAMEMEDIC_DEMO"]

    def test_brake_settings_button_opens_the_brake_section(self):
        engine.set_brake(OLD_SIG_BRAKE)
        w = self._window()
        try:
            w.go_to("dashboard")
            w.refresh_current()
            d = w.pages["dashboard"]
            buttons = [b for b in d.findChildren(QPushButton) if b.text() in ("Release brake", "Brake settings")
                       and b.isVisibleTo(d)]                    # (an earlier notice waits, hidden, to be deleted)
            self.assertEqual(sorted(b.text() for b in buttons), ["Brake settings", "Release brake"])
            sp = w.pages["settings"]
            with mock.patch.object(sp, "focus_section") as focus, \
                    mock.patch.object(self.gapp.QTimer, "singleShot", lambda ms, fn: fn()):
                next(b for b in buttons if b.text() == "Brake settings").click()
                focus.assert_called_once_with("Safety brake")
            self.assertIs(w.stack.currentWidget(), sp)
            sp.focus_section("Safety brake")
            self.assertEqual(sp.tabs.tabText(sp.tabs.currentIndex()), "Replacement")
            sp.focus_section("No such section")                  # nothing happens, nothing breaks
        finally:
            engine.release_brake()
            self._done(w)


if __name__ == "__main__":
    unittest.main()

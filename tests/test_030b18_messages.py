"""beta.18: error and warning messages say what's true, read plainly, and their buttons go where the cause is set."""
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import advisor, engine, reports, settings, store  # noqa: E402
from test_resume import _HomeCase  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
except ImportError:
    QApplication = None

_KEEP = []
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "framemedic")


def _source(*parts):
    with open(os.path.join(SRC, *parts), encoding="utf-8") as f:
        return f.read()


class TestSetupCheck(_HomeCase):
    def _found(self, s, summary=None, **kw):
        ctx = engine.Context(s)
        summary = summary if summary is not None else reports.summary(store.connect(), ctx)
        return advisor.findings(s, ctx, summary, **kw)

    def test_unreachable_folders_read_plainly(self):
        s = settings.load()
        s["connections"][0]["libraries"] = [{"path": r"Z:\nowhere\one", "local": "", "enabled": True}]
        text = next(f["text"] for f in self._found(s, check_task=False) if "reached" in f["text"])
        self.assertIn(": its library folder can't be reached from this PC (Z:\\nowhere\\one)", text)
        s["connections"][0]["libraries"].append({"path": r"Z:\nowhere\two", "local": "", "enabled": True})
        text = next(f["text"] for f in self._found(s, check_task=False) if "reached" in f["text"])
        self.assertIn(": 2 of its library folders can't be reached", text)
        self.assertNotIn("library 2 library", text)

    def test_a_missing_task_offers_to_set_it_up(self):
        s = settings.load()
        s["schedule"]["enabled"] = True
        with mock.patch.object(advisor, "_task_status", return_value={"installed": False}):
            f = next(f for f in self._found(s, check_task=True) if "scheduled task is missing" in f["text"])
        self.assertEqual(f["page"], "fix:task-create")

    def test_a_failing_drive_says_whether_replacements_really_pause(self):
        s = settings.load()
        drive = {"status": "failing", "model": "Disk X", "disk": "Disk 1", "detail": "SMART FAILED"}
        summary = {"counts": {}, "runs": [], "drives": [drive]}
        s["smart"]["enabled"] = True                    # (the test library switches drive checks off)

        def text():
            return next(f["text"] for f in self._found(s, summary, check_task=False) if "failing" in f["text"])
        self.assertIn("replacements and automatic deletions are paused", text())
        s["smart"]["pause_replacements_if_failing"] = False
        self.assertIn("replacements carry on (pausing them is switched off", text())
        s["smart"]["enabled"] = False
        self.assertIn("replacements carry on (drive checks are switched off", text())

    def test_report_mode_tip_reads_as_text(self):
        s = settings.load()
        s["mode"] = "report"
        for n, want in ((3, "3 corrupt files are waiting. Switch Mode to Auto-replace to have them replaced."),
                        (1, "1 corrupt file is waiting. Switch Mode to Auto-replace to have it replaced.")):
            texts = [f["text"] for f in self._found(s, {"counts": {"corrupt": n}, "runs": [], "drives": []},
                                                    check_task=False)]
            self.assertIn(want, texts)
            self.assertFalse(any("{" in t or "}" in t for t in texts))     # no code left in any finding

    def test_drive_notices_leave_out_the_raw_readings(self):
        s = settings.load()
        s["smart"]["enabled"] = True
        drives = [{"status": "warning", "model": "Disk W", "disk": "Disk 2",
                   "detail": "8 reallocated sectors [14.6 TB, 38 C, 22,871 h on; smartctl]"},
                  {"status": "failing", "model": "Disk F", "disk": "Disk 3", "detail": "SMART FAILED [4 TB; smartctl]"}]
        texts = [f["text"] for f in self._found(s, {"counts": {}, "runs": [], "drives": drives}, check_task=False)
                 if "Disk " in f["text"]]
        self.assertIn("Drive Disk W needs watching: 8 reallocated sectors. Back up what's on it.", texts)
        self.assertTrue(any(t.startswith("Drive Disk F reports it's failing (SMART FAILED). Back it up;") for t in texts))
        self.assertFalse(any("[" in t for t in texts))

    def test_findings_name_the_settings_section_where_the_cause_is_set(self):
        s = settings.load()
        s["checks"]["hwaccel"] = ""
        s["fingerprint"]["enabled"] = False
        s["replace"]["brake_enabled"] = False
        s["schedule"].update(enabled=False)
        pages = {f["text"][:30]: f["page"] for f in self._found(s, check_task=False)}
        self.assertTrue(any(p == "settings:Speed and load" for p in pages.values()))       # GPU
        self.assertTrue(any(p == "settings:Silent corruption (checksums)" for p in pages.values()))
        self.assertTrue(any(p == "settings:Safety brake" for p in pages.values()))
        self.assertTrue(any(p == "settings:FrameMedic active hours" for p in pages.values()))
        self.assertNotIn("settings", pages.values())      # never just "Settings" at whatever tab was open


class TestToolNotices(unittest.TestCase):
    def test_smartctl_matters_only_while_drive_checks_are_on(self):
        tools = {"ffmpeg": "f", "ffprobe": "p", "smartctl": ""}
        probs = engine.tool_problems(tools)
        self.assertEqual([(p["tool"], p["level"]) for p in probs], [("smartmontools", "warn")])
        self.assertIn("basic disk health", probs[0]["why"])
        self.assertEqual(engine.tool_problems(tools, drive_checks=False), [])
        probs = engine.tool_problems({"ffmpeg": "", "ffprobe": "", "smartctl": "s"})
        self.assertEqual([(p["tool"], p["level"]) for p in probs], [("FFmpeg", "err")])

    def test_a_scan_that_cant_start_says_where_to_fix_it(self):
        s = settings.load(os.path.join(tempfile.mkdtemp(prefix="fm-msg-"), "s.json"))
        ctx = mock.Mock(tools={"ffmpeg": "", "ffprobe": ""}, cfg={"general": {"roots": {}}})
        with self.assertRaises(engine.SetupError) as e:
            engine.Context.validate(ctx)
        self.assertEqual(e.exception.page, "settings:tools")
        ctx.tools = {"ffmpeg": "f", "ffprobe": "p"}
        with self.assertRaises(engine.SetupError) as e:
            engine.Context.validate(ctx)
        self.assertEqual(e.exception.page, "connections")
        self.assertIsNone(engine.SetupError("x").page)
        del s

    def test_no_message_points_at_a_settings_page_that_doesnt_exist(self):
        for name in ("engine.py", "advisor.py", "cli.py"):
            self.assertNotIn("Settings > Libraries", _source(name), name)
        self.assertNotIn("check its path in Settings", _source("engine.py"))


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestButtonsGoToTheCause(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FRAMEMEDIC_HOME", "FRAMEMEDIC_DEMO")}
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-msg-")
        os.environ["FRAMEMEDIC_DEMO"] = "1"

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _window(self):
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

    def test_every_settings_link_in_a_message_is_a_real_section(self):
        targets = set()
        for name in (("advisor.py",), ("gui", "page_dashboard.py")):
            targets |= set(re.findall(r'"settings:([^"]+)"', _source(*name)))
        targets = {t for t in targets if t != "tools" and "<" not in t}     # (not the docstring's placeholder)
        self.assertTrue({"Safety brake", "Drive health", "Mode", "FrameMedic active hours", "Speed and load",
                         "Silent corruption (checksums)"} <= targets)
        w = self._window()
        try:
            sp = w.pages["settings"]
            for t in sorted(targets):
                self.assertTrue(sp.focus_section(t), t)
                self.assertTrue(sp.tabs.currentWidget().isAncestorOf(sp.sections[t]), t)
            self.assertFalse(sp.focus_section("No such section"))
        finally:
            self._done(w)

    def test_page_buttons(self):
        from framemedic.gui.page_dashboard import DashboardPage
        self.assertEqual(DashboardPage.page_button("settings:Mode"), "Open Settings")
        self.assertEqual(DashboardPage.page_button("settings:tools"), "Open Tools")
        self.assertEqual(DashboardPage.page_button("fix:task"), "Point it here")
        self.assertEqual(DashboardPage.page_button("fix:task-create"), "Set it up")
        self.assertEqual(DashboardPage.page_button(None), "")

    def test_brake_show_the_files_finds_them(self):
        from framemedic.gui.page_dashboard import brake_files_target
        sig = "[matroska,webm @ #] element at # ending at # exceeds containing master element ending at #"
        t = brake_files_target(f"2026-12-12 11:40 Safety brake: 5 files flagged only for the same error message: x\n"
                               f"signature: {sig}\n")
        self.assertEqual(t, "files:search:exceeds containing master element ending at")
        self.assertEqual(brake_files_target("2026-12-11 09:32 Safety brake: 49 new corrupt files in one run "
                                            "(more than 25). Check your drives.\n"), "files:corrupt")

    def test_files_views_from_notices(self):
        w = self._window()
        try:
            con = store.connect()
            con.execute("INSERT INTO files(pkey, path, verdict, hash_status, hash_detail, deep_detail, mtime) "
                        "VALUES ('a', 'C:\\x\\a.mkv', 'suspect', 'suspect', 'checksum changed (...): silent corruption "
                        "(bitrot)', NULL, 1), ('b', 'C:\\x\\b.mkv', 'corrupt', NULL, NULL, "
                        "'3 decode errors e.g. [matroska,webm @ 0x1] Element at 0x2 ending at 0x3 exceeds containing "
                        "master element ending at 0x4', 2), ('c', 'C:\\x\\c.mkv', 'ok', NULL, NULL, NULL, 3)")
            con.commit()
            con.close()
            fp = w.pages["files"]
            w.go_to("files:bitrot")
            self.assertIs(w.stack.currentWidget(), fp)
            self.assertEqual([r["path"] for r in fp.model.rows], ["C:\\x\\a.mkv"])     # found by its checksum note
            w.go_to("files:search:exceeds containing master element ending at")
            self.assertEqual([r["path"] for r in fp.model.rows], ["C:\\x\\b.mkv"])
            w.go_to("files:corrupt")
            self.assertEqual((fp.filter.currentText(), fp.search.text()), ("Corrupt", ""))
            loads = []
            real = fp.reload
            fp.reload = lambda: (loads.append(1), real())[1]
            w.go_to("dashboard")
            loads.clear()
            w.go_to("files:bitrot")                    # from another page: loaded once
            self.assertEqual(len(loads), 1)
            loads.clear()
            w.go_to("files:corrupt")                   # already open: loaded once
            self.assertEqual(len(loads), 1)
            self.assertEqual(fp.filter.currentText(), "Corrupt")
        finally:
            self._done(w)

    def test_release_brake_releases_only_the_brake_that_was_shown(self):
        w = self._window()
        try:
            engine.set_brake("2026-12-12 11:40 Safety brake: 49 new corrupt files in one run (more than 25). "
                             "Check your drives, then release the brake.\n")
            w.go_to("dashboard")
            w.refresh_current()                        # the notice shows brake A
            newer = ("2026-12-12 11:41 Safety brake: 5 files flagged only for the same error message: a damaged "
                     "batch or a checking problem. Look at a few of them, then release the brake.\n"
                     "signature: newer kind\n")
            engine.set_brake(newer)                    # brake B comes on before you click
            with mock.patch.object(self.gapp, "confirm", return_value=True), mock.patch.object(self.gapp, "info"):
                w.release_brake()
            self.assertEqual(engine.brake_text(), newer)              # still on: you hadn't seen it
            self.assertNotIn("newer kind", engine.brake_acknowledged())
            w.refresh_current()                        # now it's shown: released
            with mock.patch.object(self.gapp, "confirm", return_value=True), mock.patch.object(self.gapp, "info"):
                w.release_brake()
            self.assertEqual(engine.brake_message(), "")
            self.assertIn("newer kind", engine.brake_acknowledged())
        finally:
            engine.release_brake()
            self._done(w)

    def test_the_brake_tooltip_is_never_markup(self):
        from framemedic.gui.page_dashboard import brake_banner_tip
        tip = brake_banner_tip("2026-12-12 11:40 Safety brake: 5 files flagged only for the same error message.\n"
                               "signature: <a href='x'>click</a> & more\n")
        self.assertIn("&lt;a href=&#x27;x&#x27;&gt;click&lt;/a&gt; &amp; more", tip)
        self.assertTrue(tip.startswith("<p>"))

    def test_a_scan_that_cant_start_offers_to_go_there(self):
        w = self._window()
        try:
            w.worker = mock.Mock(fail_page="settings:tools", isRunning=mock.Mock(return_value=False))
            with mock.patch.object(self.gapp, "error_with_action", return_value=True) as ask, \
                    mock.patch.object(w, "go_to") as go:
                w.on_fail("ffmpeg and ffprobe weren't found.")
            self.assertEqual(ask.call_args[0][3], "Open Tools")
            go.assert_called_once_with("settings:tools")
            w.hide()                                   # closed to the notification area, started from the tray
            w.worker = mock.Mock(fail_page="connections", isRunning=mock.Mock(return_value=False))
            with mock.patch.object(self.gapp, "error_with_action", return_value=True), \
                    mock.patch.object(w, "show_window") as shown, mock.patch.object(w, "go_to"):
                w.on_fail("No library folders yet.")
            shown.assert_called_once()                 # the page it opens is on screen
            w.worker = mock.Mock(fail_page=None, isRunning=mock.Mock(return_value=False))
            with mock.patch.object(self.gapp, "error") as err, mock.patch.object(w, "go_to") as go:
                w.on_fail("something else")
            err.assert_called_once()
            go.assert_not_called()
        finally:
            self._done(w)


if __name__ == "__main__":
    unittest.main()

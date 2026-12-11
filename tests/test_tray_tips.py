"""Dismissible tips, the tips switch, stop requests from another process, and the tray's run text."""
import os
import tempfile
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from framemedic import advisor, checks, engine, proc, reports, settings, store  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402


class TestTips(_HomeCase):
    def _tips(self, s):
        summary = reports.summary(store.connect(), engine.Context(s))
        return [f for f in advisor.findings(s, engine.Context(s), summary, check_task=False)]

    def test_tips_have_ids_and_dismissed_ones_stay_away(self):
        s = settings.load()
        tips = [f for f in self._tips(s) if f["level"] == "tip"]
        ids = {f["id"] for f in tips}
        self.assertTrue({"schedule_off", "plex_off"} <= ids)
        s["ui"]["dismissed_tips"] = ["plex_off"]
        settings.save(s)
        ids = {f.get("id") for f in self._tips(settings.load()) if f["level"] == "tip"}
        self.assertNotIn("plex_off", ids)
        self.assertIn("schedule_off", ids)

    def test_tips_switched_off_keeps_problems(self):
        s = settings.load()
        s["ui"]["show_tips"] = False
        found = self._tips(s)
        self.assertFalse([f for f in found if f["level"] == "tip"])
        self.assertTrue([f for f in found if f["level"] == "problem"])      # the test connection has no key


class TestStopRequest(_HomeCase):
    def test_request_stops_a_run_in_another_process(self):
        ctx = engine.Context(settings.load())
        b = engine.Budget(ctx, respect_hours=False)
        self.assertFalse(b.expired())
        engine.request_stop()
        self.assertTrue(b.expired())
        self.assertTrue(ctx.cancel.is_set())
        self.assertEqual(b.reason, "user")
        engine.clear_stop_request()
        self.assertFalse(engine.stop_requested())

    def test_stale_request_doesnt_stop_the_next_run(self):
        engine.request_stop()
        checks.probe = fake_probe
        checks.deep_check = lambda *a: {"status": "ok", "detail": "fake", "errors": 0}
        st = engine.run(engine.Context(settings.load()), respect_hours=False, quick_only=True)
        self.assertEqual(st["probed"], 12)
        self.assertFalse(engine.stop_requested())


class TestTrayHelpers(unittest.TestCase):
    def setUp(self):                                     # its own data folder: never the window you have open
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-tray-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_desktop_and_window_checks_answer(self):
        self.assertIsInstance(proc.interactive_desktop(), bool)
        self.assertIsInstance(proc.gui_running(), bool)

    def test_one_window_per_data_folder(self):
        first = proc.claim_window()
        self.assertIsNotNone(first)
        self.assertFalse(first.show_requested())
        self.assertIsNone(proc.claim_window())           # a second launch hands over...
        self.assertTrue(first.show_requested())          # ...and the open window is asked to come forward
        self.assertFalse(first.show_requested())

    def test_run_text(self):
        try:
            from framemedic.gui.tray_run import describe
        except ImportError:
            self.skipTest("PySide6 not installed")
        self.assertEqual(describe("Deep check", 120, 8000), "Deep check: 120 of 8,000")
        self.assertEqual(describe("inventory", 0, 0, ""), "Listing files")
        self.assertEqual(describe("paused", 0, 0, "Paused while Plex is transcoding"),
                         "Paused while Plex is transcoding")

    def test_cli_accepts_no_tray(self):
        from framemedic import cli
        a = cli.build_parser().parse_args(["run", "--no-tray", "--quick"]) if hasattr(cli, "build_parser") else None
        if a is None:
            self.skipTest("parser not exposed")
        self.assertTrue(a.no_tray)


if __name__ == "__main__":
    unittest.main()

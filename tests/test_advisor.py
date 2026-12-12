"""Setup check and average scan time."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import advisor, checks, credstore, engine, reports, settings, store  # noqa: E402

from test_resume import _HomeCase, fake_probe  # noqa: E402


class TestEstimate(unittest.TestCase):
    def test_nights(self):
        s = settings.load(os.devnull + ".json")
        s["schedule"].update(workers=2, start_at="01:00", end_at="07:00")      # 6 h window
        summary = {"timing": {"deep": 10.0}, "backlog": {"deep_left": 4320 * 10}}
        # 2 workers * 6 h * 3600 s / 10 s = 4320 files per night
        self.assertAlmostEqual(advisor.estimate_nights(summary, s), 10.0)
        s["schedule"]["end_at"] = ""                                             # no end: 24 h per day
        self.assertAlmostEqual(advisor.estimate_nights(summary, s), 2.5)
        self.assertIsNone(advisor.estimate_nights({"timing": {}, "backlog": {"deep_left": 5}}, s))


class TestFindings(_HomeCase):
    def levels(self, found, word):
        return [f["level"] for f in found if word.lower() in f["text"].lower()]

    def test_problems_and_tips(self):
        s = settings.load()
        ctx = engine.Context(s)
        summary = reports.summary(store.connect(), ctx)
        found = advisor.findings(s, ctx, summary, check_task=False)
        self.assertIn("problem", self.levels(found, "no API key"))        # the test connection has no key
        self.assertIn("tip", self.levels(found, "Automatic scans are off"))
        self.assertIn("tip", self.levels(found, "Connect Plex"))
        # an unreachable library folder
        s["connections"][0]["libraries"].append({"path": r"Z:\nowhere\at-all", "local": "", "enabled": True})
        found = advisor.findings(s, engine.Context(s), summary, check_task=False)
        self.assertIn("problem", self.levels(found, "can't be reached from this PC"))
        # problems are listed before tips
        self.assertEqual(found[0]["level"], "problem")

    def test_key_saved_and_corrupt_waiting(self):
        # a saved key, without touching the real Windows Credential Manager
        from unittest import mock
        patcher = mock.patch.object(credstore, "connection_key_for",
                                    lambda cid, url: ("k", "ok") if cid == "c1" else ("", "missing"))
        patcher.start()
        try:
            s = settings.load()
            ctx = engine.Context(s)
            summary = {"counts": {"corrupt": 3}, "runs": [], "drives": [
                {"status": "failing", "model": "Disk X", "disk": "Disk 1", "detail": "SMART FAILED"}]}
            found = advisor.findings(s, ctx, summary, check_task=False)
            self.assertFalse(self.levels(found, "no API key"))
            self.assertIn("tip", self.levels(found, "3 corrupt files are waiting"))
            self.assertIn("problem", self.levels(found, "reports it's failing"))
        finally:
            patcher.stop()


class TestTiming(_HomeCase):
    def test_average_scan_time_is_measured(self):
        checks.probe = fake_probe

        def deep(*a):
            time.sleep(0.05)
            return {"status": "ok", "detail": "", "errors": 0}

        checks.deep_check = deep
        engine.run(engine.Context(settings.load()), respect_hours=False)
        t = reports.summary(store.connect())["timing"]
        self.assertGreater(t["deep"], 0.04)
        self.assertGreater(t["probe"], 0.04)
        self.assertIsNotNone(t["hash"])


if __name__ == "__main__":
    unittest.main()

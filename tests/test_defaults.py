"""Out of the box, FrameMedic only reads: a new user can run it as is and nothing in the library changes."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import checks, engine, settings, store  # noqa: E402
from test_replace_rules import Arr  # noqa: E402
from test_resume import _HomeCase  # noqa: E402


class TestDefaults(unittest.TestCase):
    def test_default_settings_are_report_only(self):
        home = tempfile.mkdtemp(prefix="fm-fresh-")
        s = settings.load(os.path.join(home, "settings.json"))     # nothing saved yet: the defaults
        self.assertEqual(s["mode"], "report")
        self.assertFalse(s["schedule"]["enabled"])
        self.assertEqual(s["replace"]["without_arr"], "report")
        self.assertFalse(s["updates"]["include_betas"])
        self.assertEqual(s["connections"], [])
        self.assertEqual(s["folders"], [])


class TestFirstRunTouchesNothing(_HomeCase):
    def test_full_run_on_a_broken_library_changes_nothing(self):
        s = settings.load()
        s["mode"] = settings.DEFAULTS["mode"]                     # exactly as installed
        settings.save(s)
        before = {p: (os.path.getsize(p), os.path.getmtime(p)) for p in self.files}
        checks.probe = lambda cfg, p: {"status": "corrupt", "detail": "unreadable", "duration": None, "info": {}}
        checks.deep_check = lambda *a: {"status": "corrupt", "detail": "decode errors", "errors": 99}
        ctx = engine.Context(settings.load())
        arr = Arr(self.files)
        ctx.arrs = {"c1": arr}
        st = engine.run(ctx, respect_hours=False)
        self.assertEqual(st["mode"], "report")
        con = store.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE verdict='corrupt'").fetchone()[0], 12)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(arr.writes, [])
        self.assertEqual({p: (os.path.getsize(p), os.path.getmtime(p)) for p in self.files}, before)
        self.assertEqual(os.listdir(self.qroot), [])


if __name__ == "__main__":
    unittest.main()

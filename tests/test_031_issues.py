"""0.3.1: the open GitHub issues from 0.2.0's final review (#1-#4)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import advisor, engine, settings, store  # noqa: E402
from test_resume import _HomeCase  # noqa: E402


class TestQuarantineInsideALibrary(_HomeCase):
    """#2: a library folder that holds the chosen quarantine folder is scanned, without the quarantine folder."""

    def _choose_quarantine(self, q):
        s = settings.load()
        s["replace"].update(quarantine_location="folder", quarantine_folder=q)
        settings.save(s)
        return s

    def _held(self, q):
        os.makedirs(q, exist_ok=True)
        p = os.path.join(q, "held.mkv")
        with open(p, "wb") as fh:
            fh.write(b"z" * 100)
        return p

    def test_the_library_is_scanned_but_not_its_quarantine_folder(self):
        q = os.path.join(self.lib, "Quarantine")
        self._held(q)
        self._choose_quarantine(q)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        paths = {r[0] for r in con.execute("SELECT path FROM files")}
        self.assertEqual(len(paths), len(self.files))                      # every library file
        self.assertFalse(any(p.lower().endswith("held.mkv") for p in paths))   # never what's quarantined
        con.close()

    def test_a_library_that_is_the_quarantine_folder_is_still_skipped(self):
        s = self._choose_quarantine(self.lib)
        self.assertTrue(settings.folder_overlap(s, self.lib))
        self.assertFalse(settings.holds_quarantine(s, self.lib))
        con = store.connect()
        with self.assertRaises(engine.SetupError):           # its only library: nothing left to scan
            engine.sync_inventory(con, engine.Context(settings.load()))
        con.close()

    def test_a_library_inside_a_quarantine_folder_is_still_skipped(self):
        outer = tempfile.mkdtemp(prefix="fm-q-")
        with open(os.path.join(outer, engine.QUARANTINE_MARK), "w") as fh:
            fh.write("x")
        inner = os.path.join(outer, "lib")
        os.makedirs(inner)
        s = settings.load()
        s["replace"].update(quarantine_location="folder", quarantine_folder=os.path.join(inner, "q"))
        self.assertTrue(settings.holds_quarantine(s, inner))
        self.assertIn("quarantine", settings.library_problem(s, inner) or "")    # still inside a quarantine folder

    def test_a_file_in_that_quarantine_folder_is_never_planned_for_replacement(self):
        q = os.path.join(self.lib, "Quarantine")
        held = self._held(q)
        s = self._choose_quarantine(q)
        self.assertTrue(settings.in_quarantine(s, held))

    def test_the_setup_check_says_so_and_points_at_the_quarantine_setting(self):
        q = os.path.join(self.lib, "Quarantine")
        os.makedirs(q)
        s = self._choose_quarantine(q)
        ctx = engine.Context(s)
        found = advisor.findings(s, ctx, {"counts": {}, "runs": [], "drives": []}, check_task=False)
        f = next(f for f in found if "quarantine folder is inside" in f["text"])
        self.assertEqual((f["level"], f["page"]), ("problem", "settings:Quarantine"))
        self.assertIn(self.lib, f["text"])
        self.assertEqual(settings.libraries_holding_quarantine(s), [self.lib])
        s["replace"]["quarantine_folder"] = tempfile.mkdtemp(prefix="fm-q-")   # moved outside: nothing to say
        self.assertEqual(settings.libraries_holding_quarantine(s), [])


if __name__ == "__main__":
    unittest.main()

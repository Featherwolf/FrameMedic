"""Queued re-checks, run types, and nothing being scheduled twice."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import checks, engine, settings, store  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402

_KEEP = []


def _fake_checks(calls=None):
    def probe(cfg, path):
        if calls is not None:
            calls.append(("probe", path))
        return fake_probe(cfg, path)

    def deep(*a):
        if calls is not None:
            calls.append(("deep", a[1]))
        return {"status": "ok", "detail": "fake", "errors": 0}
    checks.probe = probe
    checks.deep_check = deep


class TestQueuedRecheck(_HomeCase):
    def test_queue_twice_counts_once_and_runs_first(self):
        _fake_checks()
        engine.run(engine.Context(settings.load()), respect_hours=False)          # everything checked once
        con = store.connect()
        keys = [r[0] for r in con.execute("SELECT pkey FROM files ORDER BY path")]
        self.assertEqual(store.queue_recheck(con, keys[:3]), (3, 0))
        self.assertEqual(store.queue_recheck(con, keys[:4]), (1, 3))             # asking again adds nothing
        self.assertEqual(store.cancel_queued(con, [keys[3]]), 1)
        con.close()
        calls = []
        _fake_checks(calls)
        engine.run(engine.Context(settings.load()), respect_hours=False)
        probed = [c[1] for c in calls if c[0] == "probe"]
        self.assertEqual(len(probed), 3)                                        # only the queued files
        con = store.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE queued IS NOT NULL").fetchone()[0], 0)
        con.close()


class TestRunTypes(_HomeCase):
    def test_only_runs_its_own_checks(self):
        calls = []
        _fake_checks(calls)
        st = engine.run(engine.Context(settings.load()), respect_hours=False, only="deep")
        self.assertEqual(calls, [])                       # nothing quick-checked yet, so no deep checks either
        self.assertEqual(st.get("only"), "deep")
        engine.run(engine.Context(settings.load()), respect_hours=False, only="quick")
        self.assertTrue(calls)
        self.assertTrue(all(c[0] == "probe" for c in calls))
        calls.clear()
        engine.run(engine.Context(settings.load()), respect_hours=False, only="deep")
        self.assertTrue(calls)
        self.assertTrue(all(c[0] == "deep" for c in calls))
        calls.clear()
        engine.run(engine.Context(settings.load()), respect_hours=False, only="checksums")
        self.assertEqual(calls, [])                       # checksums only: no decoding
        con = store.connect()
        self.assertGreater(con.execute("SELECT COUNT(*) FROM files WHERE hash IS NOT NULL").fetchone()[0], 0)
        con.close()


try:
    from PySide6.QtWidgets import QApplication, QPushButton
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestNoDuplicateJobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_same_key_runs_once_and_locks_its_button(self):
        from PySide6.QtCore import QObject
        from framemedic.gui.worker import run_job
        owner, btn, gate = QObject(), QPushButton("Go"), threading.Event()
        _KEEP.extend([owner, btn])
        j1 = run_job(owner, gate.wait, key="k", busy=btn)
        self.assertIsNotNone(j1)
        self.assertFalse(btn.isEnabled())
        self.assertIsNone(run_job(owner, gate.wait, key="k", busy=btn))         # refused while the first runs
        gate.set()
        j1.wait(5000)
        for _ in range(20):
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(btn.isEnabled())
        j2 = run_job(owner, lambda: 1, key="k")
        self.assertIsNotNone(j2)                                                  # free again afterwards
        j2.wait(5000)


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestFilesActions(_HomeCase):
    def test_buttons_only_offer_what_changes_something(self):
        _KEEP.append(QApplication.instance() or QApplication([]))     # keep the app alive: Python must not free it
        _fake_checks()
        engine.run(engine.Context(settings.load()), respect_hours=False)
        con = store.connect()
        from framemedic.gui.page_files import FilesPage
        page = FilesPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        page.filter.setCurrentIndex(page.filter.count() - 1)                         # Everything
        page.reload()
        page.model.set_all(True)
        self.assertTrue(page.btns["recheck"].isEnabled())
        page.recheck()
        self.assertIn("12 file(s) queued", page.note.text())
        page.model.set_all(True)
        self.assertFalse(page.btns["recheck"].isEnabled())                       # all queued: nothing to add
        page.recheck()
        self.assertIn("Nothing new to queue", page.note.text())
        self.assertIn("12 already queued", page.note.text())
        from framemedic.gui.page_files import scheduled_text
        self.assertEqual(scheduled_text(page.model.rows[0]), "Check queued")


if __name__ == "__main__":
    unittest.main()

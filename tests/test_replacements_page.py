"""The Replacements page's Refresh: reloads both lists, keeps what you selected, says when it updated."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None

_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestReplacementsRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-repl-")

    def tearDown(self):
        if self._old is not None:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_refresh_reloads_and_keeps_selection(self):
        from framemedic import engine, settings, store
        from framemedic.gui.page_replacements import ReplacementsPage
        con = store.connect()
        _KEEP.append(con)
        add = lambda label, status: con.execute(
            "INSERT INTO actions(pkey, path, label, status, created) VALUES(?,?,?,?,?)",
            (label.lower(), rf"D:\\Lib\\{label}.mkv", label, status, time.time()))
        add("Alpha", "pending")
        add("Beta", "pending")
        con.commit()
        page = ReplacementsPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        page.reload()
        self.assertEqual(page.acts.rowCount(), 2)
        self.assertIn("Updated", page.updated.text())
        page.acts.selectionModel().select(page.acts.model().index(1, 0),
                                          QItemSelectionModel.Select | QItemSelectionModel.Rows)
        picked = page.acts.item(1, 1).text()
        add("Gamma", "pending")                 # something changed underneath (e.g. the nightly run)
        con.commit()
        page.refresh_btn.click()
        self.assertEqual(page.acts.rowCount(), 3)
        rows = page.acts.selectionModel().selectedRows()
        self.assertEqual([page.acts.item(r.row(), 1).text() for r in rows], [picked])

    def test_completed_filter_covers_verified_and_cleared(self):
        from framemedic.gui.page_replacements import FILTERS
        completed = dict(FILTERS)["Completed"]
        self.assertEqual(set(completed), {"verified", "purged", "resolved"})


if __name__ == "__main__":
    unittest.main()

"""0.4.2: only the file you chose is acted on, a file that can't be read is never judged damaged, and a file you
restore from quarantine isn't replaced again unless you ask."""
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from PySide6.QtCore import QItemSelectionModel, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import checks, engine, proc, settings, store  # noqa: E402
from framemedic.gui import page_files  # noqa: E402
from framemedic.util import key_of, now, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402

app = QApplication.instance() or QApplication([])
MB = 1 << 20


class TestSortingKeepsTheSelectedFiles(_Rules):
    def setUp(self):
        super().setUp()
        for i, f in enumerate(self.files):              # sizes in another order than the names and dates
            self.con.execute("UPDATE files SET size=?, mtime=? WHERE pkey=?",
                             ((i * 7) % len(self.files) * 1000 + 1, 1000.0 + i, key_of(f)))
        self.con.commit()
        self.page = page_files.FilesPage(lambda: self.con, lambda: self.ctx)
        self.page.reload()

    def highlight(self, *rows):
        sm = self.page.view.selectionModel()
        sm.clearSelection()
        for r in rows:
            sm.select(self.page.model.index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def test_every_sort_keeps_the_same_file_highlighted(self):
        self.assertGreater(len(self.page.model.rows), 2)
        self.highlight(0)
        chosen = [r["pkey"] for r in self.page.selected()]
        self.assertEqual(len(chosen), 1)
        for col in range(1, len(page_files.COLS)):
            for order in (Qt.AscendingOrder, Qt.DescendingOrder):
                self.page.view.sortByColumn(col, order)
                self.assertEqual([r["pkey"] for r in self.page.selected()], chosen, (col, order))

    def test_several_highlighted_files_and_the_current_one_are_kept(self):
        self.highlight(0, 2)
        self.page.view.selectionModel().setCurrentIndex(self.page.model.index(2, 4), QItemSelectionModel.NoUpdate)
        chosen = {r["pkey"] for r in self.page.selected()}
        current = self.page.model.rows[2]["pkey"]
        self.page.view.sortByColumn(5, Qt.AscendingOrder)
        self.page.view.sortByColumn(4, Qt.DescendingOrder)
        self.assertEqual({r["pkey"] for r in self.page.selected()}, chosen)
        cur = self.page.view.currentIndex()
        self.assertEqual((self.page.model.rows[cur.row()]["pkey"], cur.column()), (current, 4))

    def test_replace_on_next_run_marks_the_file_that_was_chosen(self):
        self.highlight(0)
        chosen = self.page.selected()[0]["pkey"]
        self.page.view.sortByColumn(5, Qt.AscendingOrder)
        with mock.patch.object(page_files, "confirm", return_value=True):
            self.page.mark("replace")
        self.assertEqual([r[0] for r in self.con.execute("SELECT pkey FROM files WHERE user_override='replace'")],
                         [chosen])


if __name__ == "__main__":
    unittest.main()

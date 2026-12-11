"""Column widths: dragged widths are saved per table and restored; reset goes back to fitting."""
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
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem
except ImportError:          # GUI libraries not installed: nothing to test here
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestColumnWidths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-tables-")
        from framemedic.gui import tables
        self.tables = tables

    def tearDown(self):
        if self._old is not None:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def _table(self):
        t = QTableWidget(2, 3)
        t.setHorizontalHeaderLabels(["A", "Something long", "C"])
        t.setItem(0, 0, QTableWidgetItem("x" * 30))
        t.resize(700, 200)
        t.show()
        return t

    def test_drag_is_saved_and_restored(self):
        t = self._table()
        cw = self.tables.setup_table(t, "unit")
        self.assertTrue(t.showGrid())
        vp = t.horizontalHeader().viewport()
        QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, QPoint(5, 5))
        t.setColumnWidth(0, 333)                     # as if the user dragged the divider
        QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, QPoint(5, 5))
        QTest.qWait(600)
        self.assertEqual(self.tables.saved_widths("unit")[0], 333)

        t2 = self._table()
        self.tables.setup_table(t2, "unit")
        self.assertEqual(t2.columnWidth(0), 333)
        t2._column_widths.fit()                      # user's widths win over automatic fits
        self.assertEqual(t2.columnWidth(0), 333)

        t2._column_widths._reset()
        self.assertIsNone(self.tables.saved_widths("unit"))
        self.assertNotEqual(t2.columnWidth(0), 333)

    def test_programmatic_resizes_are_not_saved(self):
        t = self._table()
        cw = self.tables.setup_table(t, "unit2")
        cw.fit()
        t.setColumnWidth(1, 250)
        QTest.qWait(600)
        self.assertIsNone(self.tables.saved_widths("unit2"))

    def test_fit_is_capped(self):
        t = self._table()
        t.setItem(1, 0, QTableWidgetItem("y" * 400))
        cw = self.tables.setup_table(t, "unit3")
        cw.fit()
        self.assertLessEqual(t.columnWidth(0), self.tables.MAX_AUTO_WIDTH)


if __name__ == "__main__":
    unittest.main()

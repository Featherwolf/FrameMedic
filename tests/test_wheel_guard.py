"""Fields ignore the mouse wheel until clicked into; the page scrolls instead."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QScrollArea, QSpinBox, QVBoxLayout, QWidget
except ImportError:
    QApplication = None

_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestWheelGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from framemedic.gui.widgets import install_wheel_guard
        install_wheel_guard(cls.app)

    def _wheel(self, w, steps=-1):
        pos = QPointF(w.width() / 2, w.height() / 2)
        ev = QWheelEvent(pos, w.mapToGlobal(pos), QPoint(0, 0), QPoint(0, 120 * steps), Qt.NoButton,
                         Qt.NoModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(w, ev)
        for _ in range(3):
            self.app.processEvents()
        return ev.isAccepted()

    def test_unfocused_fields_ignore_the_wheel_and_the_page_scrolls(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        other = QLineEdit()             # takes the window's first focus, as the sidebar does in the app
        lay.addWidget(other)
        spin, combo = QSpinBox(), QComboBox()
        spin.setRange(0, 100)
        spin.setValue(50)
        combo.addItems(["a", "b", "c"])
        lay.addWidget(spin)
        lay.addWidget(combo)
        lay.addSpacing(3000)
        sa = QScrollArea()
        sa.setWidget(page)
        sa.resize(300, 200)
        sa.show()
        _KEEP.append(sa)
        for _ in range(5):
            self.app.processEvents()
        other.setFocus()
        self.app.processEvents()
        self.assertFalse(spin.hasFocus())
        self.assertEqual(spin.focusPolicy(), Qt.StrongFocus)     # the wheel can't give them focus any more
        # not accepted = handed on to the page (Qt passes a real wheel event up to the scroll area; it
        # doesn't do that for test events sent like this, so the scrolling itself isn't checked here)
        self.assertFalse(self._wheel(spin))
        self.assertFalse(self._wheel(combo))
        self.assertEqual(spin.value(), 50)
        self.assertEqual(combo.currentIndex(), 0)
        spin.setFocus()                                           # focus alone isn't enough...
        self.app.processEvents()
        self._wheel(spin)
        self.assertEqual(spin.value(), 50)
        from PySide6.QtTest import QTest
        QTest.mouseClick(spin.lineEdit(), Qt.LeftButton)          # ...a click is
        self.assertTrue(spin.property("fm_wheel_armed"))
        self._wheel(spin)
        self.assertNotEqual(spin.value(), 50)

if __name__ == "__main__":
    unittest.main()

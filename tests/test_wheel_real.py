"""The wheel guard with real Windows mouse messages (what a mouse actually sends), not synthetic Qt events.

The window is placed off-screen and the messages are posted straight to it, so nothing shows on the desktop
and the mouse pointer doesn't move. Runs only on Windows with the normal Qt platform (not offscreen)."""
import ctypes
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

REAL = os.name == "nt" and os.environ.get("QT_QPA_PLATFORM", "windows") == "windows"
try:
    from PySide6.QtCore import QPoint, QTimer
    from PySide6.QtWidgets import (QApplication, QComboBox, QLineEdit, QScrollArea, QSpinBox, QTabBar,
                                   QVBoxLayout, QWidget)
except ImportError:
    REAL = False

WM_MOUSEWHEEL, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x020A, 0x0201, 0x0202, 0x0001
_KEEP = []


def _lparam(x, y):
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


@unittest.skipUnless(REAL, "needs Windows and a real Qt platform")
class TestRealWheel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from framemedic.gui.widgets import install_wheel_guard
        install_wheel_guard(cls.app)

    def setUp(self):
        self.page = QWidget()
        lay = QVBoxLayout(self.page)
        self.other = QLineEdit()
        self.tabs = QTabBar()
        for n in ("One", "Two", "Three"):
            self.tabs.addTab(n)
        self.spin, self.combo = QSpinBox(), QComboBox()
        self.spin.setRange(0, 100)
        self.spin.setValue(50)
        self.combo.addItems(["a", "b", "c", "d"])
        for w in (self.other, self.tabs, self.spin, self.combo):
            lay.addWidget(w)
        lay.addSpacing(4000)
        self.sa = QScrollArea()
        self.sa.setWidget(self.page)
        self.sa.setWidgetResizable(True)
        self.sa.resize(320, 260)
        self.sa.move(-4000, -4000)            # off-screen: nothing shows on the desktop
        self.sa.show()
        _KEEP.append(self.sa)
        self.pump(300)
        self.other.setFocus()
        self.pump(100)

    def pump(self, ms):
        done = []
        QTimer.singleShot(ms, lambda: done.append(1))
        while not done:
            self.app.processEvents()

    def _post(self, w, msg, wparam, global_pos=False):
        c = w.rect().center()
        p = w.mapToGlobal(c) if global_pos else w.mapTo(self.sa.window(), c)
        hwnd = int(self.sa.window().winId())
        ctypes.windll.user32.PostMessageW(hwnd, msg, wparam, _lparam(p.x(), p.y()))
        self.pump(250)

    def wheel(self, w, steps=-1):
        delta = (120 * steps) & 0xFFFF
        self._post(w, WM_MOUSEWHEEL, delta << 16, global_pos=True)      # wheel messages use screen coordinates

    def click(self, w):
        self._post(w, WM_LBUTTONDOWN, MK_LBUTTON)
        self._post(w, WM_LBUTTONUP, 0)

    def test_fields_ignore_the_wheel_until_clicked_and_the_page_scrolls(self):
        self.wheel(self.spin)
        self.wheel(self.combo)
        self.wheel(self.tabs)
        self.assertEqual(self.spin.value(), 50)
        self.assertEqual(self.combo.currentIndex(), 0)
        self.assertEqual(self.tabs.currentIndex(), 0)
        self.assertGreater(self.sa.verticalScrollBar().value(), 0, "the page should scroll instead")

    def test_focus_without_a_click_is_not_enough(self):
        self.spin.setFocus()                  # e.g. reached with Tab
        self.pump(100)
        self.wheel(self.spin)
        self.assertEqual(self.spin.value(), 50)

    def test_after_a_click_the_wheel_changes_the_field(self):
        self.click(self.spin)
        self.assertTrue(self.spin.property("fm_wheel_armed"))
        self.wheel(self.spin, steps=1)
        self.assertNotEqual(self.spin.value(), 50)
        self.other.setFocus()                 # leaving the field disarms it again
        self.pump(100)
        v = self.spin.value()
        self.wheel(self.spin)
        self.assertEqual(self.spin.value(), v)


@unittest.skipUnless(REAL, "needs Windows and a real Qt platform")
class TestRealWheelSettings(TestRealWheel):
    """The actual Settings page: switching tabs focuses the tab's first field, which must not take the wheel."""

    def setUp(self):
        import tempfile
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-wheel-")
        os.environ["FRAMEMEDIC_DEMO"] = "1"
        from framemedic.gui.page_settings import SettingsPage
        self.page = SettingsPage()
        self.page.reload()
        self.sa = self.page                   # _post() uses self.sa.window()
        self.page.resize(1000, 600)
        self.page.move(-4000, -4000)
        self.page.show()
        _KEEP.append(self.page)
        self.pump(400)

    def test_fields_ignore_the_wheel_until_clicked_and_the_page_scrolls(self):
        bar = self.page.tabs.tabBar()
        r = bar.tabRect(1)                    # "Checks"
        p = bar.mapTo(self.page.window(), r.center())
        hwnd = int(self.page.window().winId())
        for msg, wp in ((WM_LBUTTONDOWN, MK_LBUTTON), (WM_LBUTTONUP, 0)):
            ctypes.windll.user32.PostMessageW(hwnd, msg, wp, _lparam(p.x(), p.y()))
            self.pump(200)
        self.assertEqual(self.page.tabs.currentIndex(), 1)
        spin = self.page.widgets[("checks", "deep_segments")]
        before = spin.value()
        self.wheel(spin)                      # down twice: the value must stay, the page must move
        self.wheel(spin)
        self.assertEqual(spin.value(), before)
        scroll = self.page.tabs.currentWidget().verticalScrollBar()
        self.assertGreater(scroll.value(), 0, "the tab's page should scroll instead")

    def test_focus_without_a_click_is_not_enough(self):
        self.page.tabs.setCurrentIndex(1)
        spin = self.page.widgets[("checks", "deep_segments")]
        spin.setFocus()
        self.pump(100)
        before = spin.value()
        self.wheel(spin, steps=1)
        self.assertEqual(spin.value(), before)

    def test_after_a_click_the_wheel_changes_the_field(self):
        self.page.tabs.setCurrentIndex(1)
        self.pump(100)
        spin = self.page.widgets[("checks", "deep_segments")]
        before = spin.value()
        self.click(spin)
        self.wheel(spin, steps=1)
        self.assertNotEqual(spin.value(), before)


if __name__ == "__main__":
    unittest.main()

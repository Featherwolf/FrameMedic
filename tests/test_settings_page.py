"""The Settings page shows every setting and saves exactly what it loaded (layout changes must not lose any)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestSettingsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._old = {k: os.environ.get(k) for k in ("FRAMEMEDIC_HOME", "FRAMEMEDIC_DEMO")}
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-settings-")
        os.environ["FRAMEMEDIC_DEMO"] = "1"            # no real scheduled-task lookups

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_every_setting_round_trips(self):
        from framemedic import settings as settings_mod
        from framemedic.gui import page_settings
        page = page_settings.SettingsPage()
        spec_keys = {(sec, key) for fields in page_settings.SPEC.values() for sec, key, *_ in fields}
        spec_keys.add(("checks", "deep_order"))          # the reorderable list on the Checks tab
        self.assertEqual(set(page.widgets), spec_keys)
        self.assertEqual(page.tabs.count(), 5)
        page.reload()
        before = settings_mod.load()
        after = page.collect()
        for sec, key in spec_keys:
            self.assertEqual(after[sec][key], before[sec][key], f"{sec}.{key}")
        self.assertEqual(after["schedule"], before["schedule"])
        self.assertEqual(after["mode"], before["mode"])
        self._done(page)

    def test_tools_link_opens_tools_tab(self):
        from framemedic.gui import page_settings
        page = page_settings.SettingsPage()
        page.focus_tools()
        self.assertEqual(page.tabs.tabText(page.tabs.currentIndex()), "Tools")
        self._done(page)

    @staticmethod
    def _done(page):
        """Let background helpers finish; keep the page until exit (deleting Qt widgets by hand from Python
        leaves dangling wrappers that can crash the process later)."""
        from PySide6.QtCore import QThread
        for t in page.findChildren(QThread):
            t.wait(15000)
        _KEEP.append(page)


if __name__ == "__main__":
    unittest.main()

"""0.3.0-beta.10: the fixes from the beta.9 review.

A new key never keeps a folder carrying the old one; replacements verified before beta.9 are checked again;
imported problems are checked here before they can start a replacement; portable updates never remove or
replace a file that isn't the updater's own; an automatic install is decided again at the moment it would
happen; and an install for all users is always left to you."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import credstore, engine, settings, store, updater  # noqa: E402

OLD = "oldkey1234567890abcdefghijklmnop"
NEW = "newkey0987654321zyxwvutsrqponmlk"
URL = "http://192.0.2.10:7878"
_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b10-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


def _sync_job(owner, fn, *a, on_done=None, **k):
    r = fn(*a)
    if on_done:
        on_done(r)


class TestANewKeyNeverKeepsTheOldOnesFolders(_Home):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_test_and_save_drop_folders_carrying_the_saved_key(self):
        from framemedic.gui import page_connections as pc
        s = settings.load()
        c = settings.new_connection("radarr")
        c["url"] = URL
        s["connections"] = [c]
        settings.save(s)
        credstore.set_connection_key(c["id"], OLD, URL)
        d = pc.ConnectionDialog(dict(c))
        _KEEP.append(d)
        d.key.setText(NEW)
        roots = [{"path": f"/movies/{OLD[3:17]}"}, {"path": "/movies"}]
        with mock.patch.object(pc.Arr, "status", return_value={"appName": "Radarr", "version": "5.0"}), \
                mock.patch.object(pc.Arr, "root_folders", return_value=roots), \
                mock.patch.object(pc.Arr, "media_management", return_value={}), \
                mock.patch.object(pc, "run_job", _sync_job):
            d.test()
        self.assertEqual([lib["path"] for lib in d.conn["libraries"]], ["/movies"])   # the old key's folder: gone
        # on Save, every folder kept is checked against both keys before the key changes
        d.conn["libraries"].append({"path": f"/films/{NEW[5:19]}", "local": "", "enabled": True})
        d._fill_libs()
        self.assertEqual(d.libs.rowCount(), 2)
        with mock.patch.object(pc, "confirm", return_value=True), mock.patch.object(pc, "error"):
            d.save()
        self.assertEqual([lib["path"] for lib in d.conn["libraries"]], ["/movies"])
        self.assertEqual(credstore.connection_key(c["id"]), NEW)


if __name__ == "__main__":
    unittest.main()

"""The 0.2.0 windows: setup wizard, What's new, installing another version, Connections without
Sonarr/Radarr, the deletion log. Each is built and driven offscreen with test data."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None

_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestNewWindows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls):
        # background helpers (tool checks, the release list) must finish before Qt goes away
        from PySide6.QtCore import QThread
        for w in _KEEP:
            if hasattr(w, "findChildren"):
                for t in w.findChildren(QThread):
                    t.wait(30000)
        cls.app.processEvents()

    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-dlg-")

    def tearDown(self):
        if self._old is not None:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_wizard_walks_through_and_keeps_report_only(self):
        from framemedic import settings
        from framemedic.gui import wizard
        s = settings.load()
        self.assertTrue(wizard.needed(s))
        lib = tempfile.mkdtemp(prefix="fm-lib-")
        s["folders"] = [{"path": lib, "enabled": True}]
        settings.save(s)
        w = wizard.SetupWizard()
        _KEEP.append(w)
        w.show()
        seen = [w.currentId()]
        while w.currentId() != wizard.P_FINISH and len(seen) < 12:
            w.next()
            self.app.processEvents()
            seen.append(w.currentId())
        self.assertIn(wizard.P_NOARR, seen)             # the folder has no Sonarr/Radarr
        self.assertFalse(w.page(wizard.P_MODE).replace.isEnabled())
        out = w.collect()
        self.assertEqual(out["mode"], "report")
        self.assertEqual(out["replace"]["without_arr"], "report")
        self.assertTrue(out["ui"]["setup_done"])
        self.assertFalse(wizard.needed(out))
        w.close()

    def test_wizard_defaults_and_hold_for_folder_only(self):
        from framemedic import settings
        from framemedic.gui import wizard
        s = settings.load()
        s["folders"] = [{"path": tempfile.mkdtemp(prefix="fm-lib-"), "enabled": True}]
        settings.save(s)
        w = wizard.SetupWizard()
        _KEEP.append(w)
        w.show()
        while w.currentId() != wizard.P_NOARR:
            w.next()
            self.app.processEvents()
        w.page(wizard.P_NOARR).hold.setChecked(True)
        w.next()
        self.app.processEvents()
        self.assertEqual(w.currentId(), wizard.P_MODE)
        self.assertTrue(w.page(wizard.P_MODE).replace.isEnabled())     # holding needs Auto-replace on
        self.assertTrue(w.page(wizard.P_MODE).report.isChecked())      # but it's never preset
        while w.currentId() != wizard.P_SCHED:
            w.next()
            self.app.processEvents()
        self.assertFalse(w.page(wizard.P_SCHED).on.isChecked())        # automatic runs: your choice
        w.close()

    def test_going_back_switches_to_report_only(self):
        from framemedic import settings, updater
        from framemedic.gui.dialog_update import UpdateDialog
        s = settings.load()
        s["mode"] = "replace"
        settings.save(s)
        info = {"version": "0.0.1", "tag": "v0.0.1", "notes": "", "page": "x", "setup_url": "x", "size": 1}
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic.exe"):
            d = UpdateDialog(None, info, chosen=True)
        _KEEP.append(d)
        d.kind, d.new_exe = "setup", "setup.exe"
        from framemedic.gui import dialog_update
        import contextlib
        with mock.patch.object(updater, "run_setup") as rs, \
                mock.patch.object(updater, "held", return_value=contextlib.nullcontext(None)), \
                mock.patch.object(updater, "_installed_version", return_value="0.0.1"), \
                mock.patch.object(dialog_update, "separate_data_folder", return_value=False):
            d.install()
        self.assertTrue(rs.called)
        self.assertEqual(settings.load()["mode"], "report")

    def test_a_separate_data_folder_never_goes_back_before_030(self):
        from framemedic import settings, updater
        from framemedic.gui import dialog_update
        info = {"version": "0.2.0", "tag": "v0.2.0", "notes": "", "page": "x", "setup_url": "x", "size": 1}
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic.exe"):
            d = dialog_update.UpdateDialog(None, info, chosen=True)
        _KEEP.append(d)
        d.kind, d.new_exe = "setup", "setup.exe"
        with mock.patch.object(updater, "run_setup") as rs, mock.patch.object(d, "_error") as err:
            d.install()
        self.assertFalse(rs.called)
        self.assertTrue(err.called)

    def test_whats_new_and_versions(self):
        from framemedic import __version__
        from framemedic.gui.dialog_versions import VersionsDialog, WhatsNewDialog
        d = WhatsNewDialog(None, last_seen=None)
        _KEEP.append(d)
        picked = []
        with mock.patch("framemedic.updater.releases", return_value=[]):
            v = VersionsDialog(None, open_installer=picked.append)
        _KEEP.append(v)
        rels = [{"version": "9.0.0", "notes": "new", "published": "2030-01-01", "setup_url": "x", "prerelease": False},
                {"version": __version__, "notes": "this one", "setup_url": "x"},
                {"version": "0.0.1", "notes": "old", "setup_url": "x", "prerelease": False}]
        with mock.patch("framemedic.updater.install_dir", return_value="C:\\Apps\\FrameMedic"):   # an installation
            v._loaded(rels)
        self.assertEqual(v.list.count(), 3)
        v.list.setCurrentRow(1)
        self.assertFalse(v.install_btn.isEnabled())        # already installed
        v.list.setCurrentRow(2)
        self.assertTrue(v.install_btn.isEnabled())
        with mock.patch("framemedic.gui.dialog_versions.confirm", return_value=True):
            v.install()
        self.assertEqual(picked[0]["version"], "0.0.1")

    def test_connections_page_without_arr(self):
        from framemedic import settings
        from framemedic.gui.page_connections import ConnectionDialog, ConnectionsPage
        s = settings.load()
        c = settings.new_connection("radarr")
        c["connected"] = False
        c["libraries"] = [{"path": tempfile.mkdtemp(), "local": "", "enabled": True}]
        s["connections"] = [c]
        settings.save(s)
        p = ConnectionsPage()
        _KEEP.append(p)
        p.reload()
        self.assertFalse(p.noarr.isHidden())
        p.noarr_hold.setChecked(True)
        self.assertEqual(settings.load()["replace"]["without_arr"], "quarantine")
        d = ConnectionDialog(c)
        _KEEP.append(d)
        self.assertFalse(d.url.isEnabled())
        d.connected.setChecked(True)
        self.assertTrue(d.url.isEnabled())

    def test_quarantine_tick_boxes_and_ready_to_delete(self):
        import time as _t
        from framemedic import engine, settings, store
        from framemedic.gui import page_replacements
        con = store.connect()
        _KEEP.append(con)
        qdir = tempfile.mkdtemp(prefix="fm-q-")
        for i in range(3):
            q = os.path.join(qdir, f"f{i}.mkv")
            with open(q, "wb") as fh:
                fh.write(b"x" * 100)
            con.execute("INSERT INTO actions(pkey, path, label, status, quarantine_path, created, updated) "
                        "VALUES(?,?,?,?,?,?,?)", (f"f{i}", rf"D:\\Lib\\f{i}.mkv", f"File {i}",
                                                  "verified" if i else "pending", q, _t.time(), _t.time()))
        con.commit()
        page = page_replacements.ReplacementsPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        page.reload()
        self.assertFalse(page.delete_btn.isEnabled())
        page.q_all.setChecked(True)
        page._q_select_all(True)
        self.assertEqual(len(page.ticked), 3)
        page._q_select_all(False)
        page.q.item(0, 0).setCheckState(Qt.Checked)            # tick one row
        self.assertEqual(len(page.ticked), 1)
        self.assertTrue(page.delete_btn.isEnabled())
        page.reload()                                           # ticks survive a refresh
        self.assertEqual(len(page.ticked), 1)
        asked = []
        with mock.patch("framemedic.gui.page_replacements.confirm", lambda *a: asked.append(a[2]) or True), \
                mock.patch("framemedic.gui.page_replacements.choose", lambda *a: 0), \
                mock.patch("framemedic.gui.page_replacements.info"):
            page.ready_to_delete()
        self.assertIn("can't be undone", asked[0])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM actions WHERE status='purged'").fetchone()[0], 1)
        self.assertEqual(page.q.rowCount(), 2)

    def test_cancel_in_the_second_question_deletes_nothing(self):
        import time as _t
        from framemedic import engine, settings, store
        from framemedic.gui import page_replacements
        con = store.connect()
        _KEEP.append(con)
        q = os.path.join(tempfile.mkdtemp(prefix="fm-q2-"), "f.mkv")
        with open(q, "wb") as fh:
            fh.write(b"x" * 100)
        con.execute("INSERT INTO actions(pkey, path, label, status, quarantine_path, created, updated) "
                    "VALUES('f', 'f', 'F', 'pending', ?, ?, ?)", (q, _t.time(), _t.time()))
        con.commit()
        page = page_replacements.ReplacementsPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        page.reload()
        page._q_select_all(True)
        with mock.patch("framemedic.gui.page_replacements.confirm", lambda *a: True), \
                mock.patch("framemedic.gui.page_replacements.choose", lambda *a: None), \
                mock.patch("framemedic.gui.page_replacements.info"):
            page.ready_to_delete()
        self.assertTrue(os.path.exists(q))
        self.assertIsNone(con.execute("SELECT delete_requested FROM actions").fetchone()[0])

    def test_deletion_log_opens(self):
        from framemedic import engine, paths, settings, store
        from framemedic.gui import page_replacements
        engine.log_deletion(r"Q:\x.mkv", "test")
        con = store.connect()
        _KEEP.append(con)
        page = page_replacements.ReplacementsPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        shown = []

        class FakeText:
            def __init__(self, parent, title, text):
                shown.append(text)

            def exec(self):
                return 0
        with mock.patch("framemedic.gui.page_files.TextDialog", FakeText):
            page.open_deletions()
        self.assertIn("DELETED", shown[0])
        self.assertTrue(os.path.exists(os.path.join(paths.log_dir(), "deletions.log")))


if __name__ == "__main__":
    unittest.main()

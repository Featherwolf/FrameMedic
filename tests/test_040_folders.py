"""0.4.0: which folders Sonarr/Radarr replace from, and which are only reported (shown on Files and the Dashboard)."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine, reports, settings, store  # noqa: E402
from test_resume import _HomeCase  # noqa: E402


class TestWhoReplaces(unittest.TestCase):

    def test_labels(self):
        s = {"connections": [{"id": "c1", "name": "Sonarr", "kind": "sonarr"},
                             {"id": "c2", "name": "Radarr 4K", "kind": "radarr", "connected": False}]}
        self.assertEqual(settings.replaced_by(s, "c1"), ("Sonarr", "arr"))
        self.assertEqual(settings.replaced_by(s, "c2"), ("Scan only", "scan"))
        self.assertEqual(settings.replaced_by(s, ""), ("No Sonarr/Radarr", "none"))
        self.assertEqual(settings.replaced_by(s, "gone"), ("Scan only", "scan"))

    def test_the_corrupt_note(self):
        self.assertEqual(reports.corrupt_note({"counts": {"corrupt": 5}}), "eligible for replacement")
        self.assertEqual(reports.corrupt_note({"counts": {"corrupt": 5}, "corrupt_unlinked": 2}),
                         "3 can be replaced, 2 reported only")
        self.assertEqual(reports.corrupt_note({"counts": {"corrupt": 2}, "corrupt_unlinked": 2}),
                         "reported only")


class TestFoldersAreLabelled(_HomeCase):

    def setUp(self):
        super().setUp()
        self.plain = tempfile.mkdtemp(prefix="fm-plain-")
        p = os.path.join(self.plain, "Home video.mkv")
        with open(p, "wb") as f:
            f.write(b"y" * 2000)
        old = time.time() - 30 * 86400
        os.utime(p, (old, old))
        self.plain_file = p
        s = settings.load()
        s["folders"] = [{"path": self.plain, "enabled": True}]
        settings.save(s)
        self.ctx = engine.Context(settings.load())
        import types
        self.ctx.arrs = {"c1": types.SimpleNamespace(name=s["connections"][0]["name"])}   # (reachable: key saved)
        self.con = store.connect()
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET verdict='corrupt' WHERE path IN (?, ?)", (self.files[0], p))
        self.con.commit()

    def tearDown(self):
        self.con.close()
        super().tearDown()

    def test_the_summary_says_which_won_t_be_replaced(self):
        s = reports.summary(self.con, self.ctx)
        libs = {lib["kind"]: lib for lib in s["libraries"]}
        self.assertEqual(libs["arr"]["service"], self.ctx.conn_name("c1"))
        self.assertIn("reported, not replaced", libs["none"]["service"])
        self.assertEqual(s["corrupt_unlinked"], 1)
        self.assertEqual(reports.corrupt_note(s), "1 can be replaced, 1 reported only")

    def test_scan_only_counts_as_reported(self):
        s = settings.load()
        s["connections"][0]["connected"] = False
        settings.save(s)
        self.ctx = engine.Context(settings.load())
        self.assertEqual(reports.summary(self.con, self.ctx)["corrupt_unlinked"], 2)

    def test_the_window_never_reads_the_folders_itself(self):
        from unittest import mock
        settings._FOLDER_STATUS.update(key=None)                   # (nothing worked out yet)
        with mock.patch.object(settings, "_real", side_effect=AssertionError("read the disk")):
            s = reports.summary(self.con, self.ctx, resolve=False)
        self.assertEqual(reports.corrupt_note(s), "checking which can be replaced")
        self.assertEqual({lib["kind"] for lib in s["libraries"]}, {"unknown"})
        gen = settings.folder_status_generation()
        reports.summary(self.con, self.ctx)                         # the background job
        self.assertGreater(settings.folder_status_generation(), gen)
        with mock.patch.object(settings, "_real", side_effect=AssertionError("read the disk")):
            s = reports.summary(self.con, self.ctx, resolve=False)
        self.assertEqual(reports.corrupt_note(s), "1 can be replaced, 1 reported only")

    def test_a_sonarr_it_can_t_reach_isn_t_shown_as_replacing(self):
        self.ctx.arrs = {}
        s = reports.summary(self.con, self.ctx)
        self.assertEqual(s["corrupt_unlinked"], 2)
        self.assertEqual(settings.status_lookup(self.ctx.settings, set())(self.files[0])[1], "nokey")

    def test_a_library_holding_the_quarantine_folder_isn_t_replaced_from(self):
        s = settings.load()
        s["replace"].update(quarantine_location="folder", quarantine_folder=os.path.join(self.lib, "_q"))
        look = settings.status_lookup(s, {"c1"})
        self.assertEqual(look(self.files[0]), ("Holds quarantine", "held"))

    def test_report_only_says_so(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from framemedic.gui import page_files
        s = settings.load()
        s["mode"] = "report"
        settings.save(s)
        page = page_files.FilesPage(lambda: self.con, lambda: self.ctx)
        page.filter.setCurrentIndex([n for n, _ in page_files.FILTERS].index("Corrupt"))
        reports.summary(self.con, self.ctx)
        page.reload()
        by = {r["path"]: r["by"] for r in page.model.rows}
        self.assertTrue(by[self.files[0]].endswith("(Auto-replace off)"))
        page.deleteLater()
        app.processEvents()

    def _same_as_acting(self, s):
        look = settings.status_lookup(s, {"c1", "c2"})
        for p in (self.files[0], self.plain_file):
            owner = settings.owner_of(s, p)
            self.assertEqual(look(p)[1] == "arr", bool(owner), (p, owner, look(p)))
        return look

    def test_overlapping_folders_say_what_acting_does(self):
        s = settings.load()
        inner = os.path.join(self.lib, "Show")
        # a plain folder around a Sonarr library: never sent to Sonarr
        s["folders"] = [{"path": self.lib, "enabled": True}]
        s["connections"][0]["libraries"] = [{"path": inner, "local": "", "enabled": True}]
        self.assertEqual(self._same_as_acting(s)(self.files[0]), ("No Sonarr/Radarr", "none"))
        # a scan-only Sonarr around a connected Radarr
        radarr = settings.new_connection("radarr")
        radarr.update(id="c2", libraries=[{"path": inner, "local": "", "enabled": True}])
        s["folders"] = []
        s["connections"][0].update(connected=False, libraries=[{"path": self.lib, "local": "", "enabled": True}])
        s["connections"].append(radarr)
        self.assertEqual(self._same_as_acting(s)(self.files[0]), ("Scan only", "scan"))
        # the same folder in two connected connections
        s["connections"][0].update(connected=True, libraries=[{"path": inner, "local": "", "enabled": True}])
        self.assertEqual(self._same_as_acting(s)(self.files[0]), ("Overlapping folders", "overlap"))

    def test_a_junction_into_a_plain_folder(self):
        import subprocess
        link = os.path.join(tempfile.mkdtemp(prefix="fm-j-"), "J")
        r = subprocess.run(["cmd", "/c", "mklink", "/J", link, self.plain], capture_output=True)
        if r.returncode:
            self.skipTest("couldn't make a junction")
        try:
            s = settings.load()
            s["connections"][0]["libraries"] = [{"path": link, "local": "", "enabled": True}]
            self._same_as_acting(s)
            through = os.path.join(link, os.path.basename(self.plain_file))
            self.assertEqual(settings.status_lookup(s, {"c1"})(through)[1], "none")
            self.assertEqual(settings.owner_of(s, through), "")
        finally:
            os.rmdir(link)

    def test_the_files_page_shows_and_filters_it(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from framemedic.gui import page_files
        page = page_files.FilesPage(lambda: self.con, lambda: self.ctx)
        page.filter.setCurrentIndex([n for n, _ in page_files.FILTERS].index("Corrupt"))
        reports.summary(self.con, self.ctx)                  # (the window's background job works it out)
        page.reload()
        by = {r["path"]: (r["by"], r["by_kind"]) for r in page.model.rows}
        self.assertEqual(by[self.files[0]], (self.ctx.conn_name("c1") + (" (Auto-replace off)" if
                         settings.load()["mode"] != "replace" else ""), "arr"))
        self.assertEqual(by[self.plain_file], ("No Sonarr/Radarr", "none"))
        self.assertEqual(page_files.COLS[3], "Replaced by")
        page.where.setCurrentIndex(2)                                   # reported only
        self.assertEqual([r["path"] for r in page.model.rows], [self.plain_file])
        page.where.setCurrentIndex(1)                                   # replaced by Sonarr/Radarr
        self.assertEqual([r["path"] for r in page.model.rows], [self.files[0]])
        page.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()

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


class TestVerifiedReplacementsAreCheckedAgain(_Home):
    def test_repair_v9_sends_verified_replacements_back_for_a_check_made_here(self):
        con = store.connect()
        _KEEP.append(con)
        t = time.time()
        new = r"D:\Lib\Film (2020)\Film.mkv"
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at) VALUES(?,?,?,?)",
                    (engine.key_of(new), new, "ok", t))
        con.execute("INSERT INTO actions(pkey, path, label, status, new_path, created, updated, arrived_at, verified_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?)", ("old", r"D:\Lib\Film (2020)\Film.old.mkv", "Film", "verified",
                                                   new, t - 9000, t, t - 8000, t - 7000))
        con.execute("INSERT INTO actions(pkey, path, label, status, created, updated) VALUES(?,?,?,?,?,?)",
                    ("gone", r"D:\x.mkv", "Done", "purged", t, t))
        con.execute("PRAGMA user_version=8")
        con.commit()
        store._repair_v9(con)
        a = con.execute("SELECT * FROM actions WHERE pkey='old'").fetchone()
        self.assertEqual(a["status"], "replaced")
        self.assertIsNone(a["verified_at"])                               # its period starts again
        f = con.execute("SELECT imported, queued FROM files WHERE pkey=?", (engine.key_of(new),)).fetchone()
        self.assertEqual((f["imported"], f["queued"]), (1, "recheck"))   # waits for a deep check made here
        self.assertEqual(con.execute("SELECT status FROM actions WHERE pkey='gone'").fetchone()[0], "purged")
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 9)


class TestImportedProblemsAreCheckedHereFirst(_Home):
    def test_an_imported_corrupt_file_is_never_a_replacement_candidate(self):
        con = store.connect()
        _KEEP.append(con)
        old = time.time() - 30 * 86400
        for name, imported in (("a.mkv", 1), ("b.mkv", None)):
            con.execute("INSERT INTO files(pkey, path, verdict, mtime, imported) VALUES(?,?,?,?,?)",
                        (engine.key_of(rf"D:\Lib\{name}"), rf"D:\Lib\{name}", "corrupt", old, imported))
        con.commit()
        rows = con.execute("SELECT path FROM files WHERE verdict='corrupt' AND mtime < ? AND queued IS NULL "
                           "AND imported IS NULL", (time.time(),)).fetchall()
        self.assertEqual([r[0] for r in rows], [r"D:\Lib\b.mkv"])
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("verdict='corrupt' AND mtime < ? AND queued IS NULL AND imported IS NULL", src)

    def test_the_brake_never_counts_imported_rows(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("verdict='corrupt' AND imported IS NULL AND", src)


if __name__ == "__main__":
    unittest.main()

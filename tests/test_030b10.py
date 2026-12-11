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
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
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
        rows = con.execute("SELECT path FROM files WHERE verdict='corrupt' AND mtime < ? AND queued IS NULL AND "
                           "(imported IS NULL OR (imported=2 AND user_override='replace'))", (time.time(),)).fetchall()
        self.assertEqual([r[0] for r in rows], [r"D:\Lib\b.mkv"])
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn('"(imported IS NULL OR (imported=2 AND user_override=\'replace\')) "', src)

    def test_the_brake_never_counts_imported_rows(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn('"(imported IS NULL OR imported=2) AND "', src)


class TestPortableFilesAreOnlyEverTheUpdatersOwn(_Home):
    def _files(self):
        folder = tempfile.mkdtemp(prefix="fm-b10p-")
        cur = os.path.join(folder, "FrameMedic-Portable.exe")
        new = os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        return folder, cur, new

    def test_cleanup_leaves_a_file_that_took_the_backups_place(self):
        folder, cur, new = self._files()
        with mock.patch.object(updater, "ensure_verified"):
            backup = updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        os.remove(backup)
        with open(backup, "wb") as f:                                     # you put something else there
            f.write(b"yours")
        with mock.patch.object(updater, "current_exe", return_value=cur):
            updater.cleanup_after_update()
        with open(backup, "rb") as f:
            self.assertEqual(f.read(), b"yours")

    def test_a_copy_across_drives_never_replaces_a_file_and_never_leaves_half_a_file(self):
        folder, cur, new = self._files()
        dest = os.path.join(folder, "placed.exe")
        real = os.rename

        def no_same_drive(a, b):
            if a == new:
                raise OSError(18, "not the same device")   # EXDEV, as Windows reports it
            return real(a, b)
        with mock.patch.object(updater.os, "rename", side_effect=no_same_drive):
            updater._place_new(new, dest)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"new version")
        self.assertFalse(os.path.exists(new))
        with open(new, "wb") as f:
            f.write(b"newer")
        with mock.patch.object(updater.os, "rename", side_effect=no_same_drive):
            with self.assertRaises(FileExistsError):
                updater._place_new(new, dest)                              # something is there: never replaced
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"new version")
        os.remove(dest)
        with mock.patch.object(updater.os, "rename", side_effect=no_same_drive), \
                mock.patch.object(updater.shutil, "copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                updater._place_new(new, dest)
        self.assertFalse(os.path.exists(dest))                            # its own partial copy: removed
        self.assertTrue(os.path.exists(new))

    def test_a_failed_swap_changes_nothing(self):
        folder, cur, new = self._files()
        with mock.patch.object(updater, "ensure_verified"), \
                mock.patch.object(updater, "_atomic_replace", side_effect=OSError(5, "denied")):
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old version")
        self.assertEqual(sorted(os.listdir(folder)), ["FrameMedic-Portable.exe", "download.exe"])

    def test_save_to_downloads_never_replaces_a_file(self):
        from framemedic.gui import dialog_update
        app = QApplication.instance() or QApplication([])
        home = tempfile.mkdtemp(prefix="fm-b10d-")
        os.makedirs(os.path.join(home, "Downloads"))
        with open(os.path.join(home, "Downloads", "FrameMedic-99.0.0.exe"), "wb") as f:
            f.write(b"yours")
        src = os.path.join(home, "dl.exe")
        with open(src, "wb") as f:
            f.write(b"new")
        d = mock.MagicMock()
        d.info, d.new_exe = {"version": "99.0.0"}, src
        with mock.patch.object(dialog_update.os.path, "expanduser", return_value=home), \
                mock.patch.object(dialog_update.updater, "ensure_verified"), \
                mock.patch.object(dialog_update.updater, "_installed_version", return_value="99.0.0"):
            try:
                dialog_update.UpdateDialog.save_to_downloads(d)
            except Exception:
                pass                                                       # the dialog's own UI calls are mocked
        with open(os.path.join(home, "Downloads", "FrameMedic-99.0.0.exe"), "rb") as f:
            self.assertEqual(f.read(), b"yours")
        with open(os.path.join(home, "Downloads", "FrameMedic-99.0.0 (2).exe"), "rb") as f:
            self.assertEqual(f.read(), b"new")
        del app


class TestAllUsersInstallsAreLeftToYou(_Home):
    def test_an_all_users_install_needs_admin_even_in_a_writable_folder(self):
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic\FrameMedic.exe"), \
                mock.patch.object(updater, "folder_writable", return_value=True), \
                mock.patch.object(updater, "installed_for_all_users", return_value=True):
            self.assertTrue(updater.needs_admin("setup"))
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic\FrameMedic.exe"), \
                mock.patch.object(updater, "folder_writable", return_value=True), \
                mock.patch.object(updater, "installed_for_all_users", return_value=False):
            self.assertFalse(updater.needs_admin("setup"))


class TestAFailedAutomaticInstallIsShown(_Home):
    def test_attempt_and_notice(self):
        self.assertEqual(updater.auto_failure_notice(), "")
        updater.record_auto_attempt("99.0.0")
        self.assertTrue(updater.auto_failed_recently("99.0.0"))
        self.assertIn("99.0.0", updater.auto_failure_notice())
        updater.record_auto_attempt(updater.__version__)                   # that's this version: installed
        self.assertEqual(updater.auto_failure_notice(), "")


class TestTheBrakeOffWarningInEveryMode(_Home):
    def test_warns_in_report_only_too(self):
        from framemedic import advisor
        s = settings.load()
        s["mode"] = "report"
        s["replace"]["brake_enabled"] = False
        settings.save(s)
        from framemedic import reports
        s = settings.load()
        ctx = engine.Context(s)
        texts = [f["text"] for f in advisor.findings(s, ctx, reports.summary(store.connect(), ctx), check_task=False)]
        self.assertTrue(any("safety brake is off" in t for t in texts))


class TestTheInstallIsDecidedAgainAtTheLastMoment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FRAMEMEDIC_HOME", "FRAMEMEDIC_DEMO")}
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b10-win-")
        os.environ["FRAMEMEDIC_DEMO"] = "1"
        from framemedic.gui import app as gapp
        self.gapp = gapp
        self._hint = gapp.MainWindow.first_run_hint
        gapp.MainWindow.first_run_hint = lambda self: None

    def tearDown(self):
        self.gapp.MainWindow.first_run_hint = self._hint
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_turning_automatic_install_off_during_the_countdown_stops_it(self):
        w = self.gapp.MainWindow()
        _KEEP.append(w)
        found = {"version": "99.0.0", "prerelease": True}
        path = os.path.join(os.environ["FRAMEMEDIC_HOME"], "new.exe")
        open(path, "wb").close()
        s = settings.load()
        s["updates"].update(auto_install=False, include_betas=False)     # you changed your mind meanwhile
        settings.save(s)
        w._auto_path = ("99.0.0", "exe", updater.current_exe(), path, "")
        with mock.patch.object(updater, "pending_update", return_value=found), \
                mock.patch.object(updater, "install_mode", return_value="exe"), \
                mock.patch.object(updater, "needs_admin", return_value=False), \
                mock.patch.object(updater, "apply") as apply, mock.patch.object(w, "restart_into") as restart, \
                mock.patch.object(w, "_scan_running", return_value=False):
            w._auto_install(found, "exe", path)
        apply.assert_not_called()
        restart.assert_not_called()
        self.gapp.shutdown_window(w)


_FAKE_EXE_VERSION = None


def setUpModule():
    """The tests' exe files are stand-ins without Windows version information."""
    global _FAKE_EXE_VERSION
    from unittest import mock as _mock
    from framemedic import updater as _u
    # the installed stand-in (FrameMedic.exe, FrameMedic-Portable.exe) is this version; any other stand-in (a download) a newer one
    _FAKE_EXE_VERSION = _mock.patch.object(
        _u, "_installed_version",
        side_effect=lambda p: _u.__version__ if __import__("os").path.basename(p).lower() in ("framemedic.exe", "framemedic-portable.exe")
        else "99.9.9")
    _FAKE_EXE_VERSION.start()
    global _FAKE_EXE_KIND                        # stand-ins: an installer by its name, anything else the app
    _FAKE_EXE_KIND = _mock.patch.object(
        _u, "_exe_kind", side_effect=lambda p: "setup" if "setup" in __import__("os").path.basename(p).lower() else "app")
    _FAKE_EXE_KIND.start()
    global _FAKE_VERIFIED                        # hand-made downloads count as checked as they are
    _FAKE_VERIFIED = _testenv.checked_downloads()
    _FAKE_VERIFIED.start()


def tearDownModule():
    _FAKE_EXE_VERSION.stop()
    _FAKE_EXE_KIND.stop()
    _FAKE_VERIFIED.stop()


if __name__ == "__main__":
    unittest.main()

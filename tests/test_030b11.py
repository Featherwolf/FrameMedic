"""0.3.0-beta.11: the fixes from the beta.10 review.

Every replacement still waiting for its check is checked here; a quick check that fails here ends the wait;
a download is reused only for the same kind of update and exe; your Skip is never written over; the exe you
start is never left half-copied; and checking whether a folder is writable never touches an existing file."""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import engine, settings, store, updater  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b11-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestEveryWaitingReplacementIsCheckedHere(_Home):
    def _action(self, con, status, stage=None):
        t = time.time()
        new = rf"D:\Lib\{status}.mkv"
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime) "
                    "VALUES(?,?,?,?,?,1,1)", (store.key_of(new), new, "ok", t, "ok"))
        con.execute("INSERT INTO actions(pkey, path, status, stage, new_path, arrived_at, arrival_seq, created, "
                    "updated, service) VALUES(?,?,?,?,?,?,?,?,?,'c1')",
                    (status, rf"D:\Lib\{status}.old.mkv", status, stage, new, t - 600, store.next_seq(con), t - 900,
                     t - 600))
        return new

    def test_repair_v10_covers_replaced_superseded_and_paused(self):
        con = store.connect()
        _KEEP.append(con)
        news = [self._action(con, "replaced"), self._action(con, "superseded"),
                self._action(con, "needs_attention", "searched")]
        con.execute("PRAGMA user_version=9")
        con.commit()
        store._repair_v10(con)
        for new in news:
            f = con.execute("SELECT imported, queued FROM files WHERE pkey=?", (store.key_of(new),)).fetchone()
            self.assertEqual((f["imported"], f["queued"]), (1, "recheck"), new)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 10)
        con.execute("UPDATE files SET queued=NULL")
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True), \
                mock.patch.object(engine, "quick_id", return_value="q"):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        statuses = {r[0] for r in con.execute("SELECT status FROM actions")}
        self.assertNotIn("verified", statuses)                           # none verified on the old result

    def test_a_quick_check_that_fails_here_ends_the_wait(self):
        con = store.connect()
        _KEEP.append(con)
        new = self._action(con, "replaced")
        k = store.key_of(new)
        con.execute("UPDATE files SET imported=2, verdict='corrupt', probe_status='corrupt', probe_at=? WHERE pkey=?",
                    (time.time(), k))
        con.execute("UPDATE actions SET quarantine_path=?", (r"D:\FrameMedic-quarantine\old.mkv",))
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertIsNone(con.execute("SELECT queued FROM files WHERE pkey=?", (k,)).fetchone()[0])   # no loop
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")

    def test_the_quick_check_marks_a_local_failure(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("imported=CASE WHEN imported=1 AND ?='corrupt' THEN 2 ELSE imported END", src)
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO files(pkey, path, imported) VALUES('a','a',1), ('b','b',1), ('c','c',NULL)")
        for k, status in (("a", "corrupt"), ("b", "ok"), ("c", "corrupt")):
            con.execute("UPDATE files SET imported=CASE WHEN imported=1 AND ?='corrupt' THEN 2 ELSE imported END "
                        "WHERE pkey=?", (status, k))
        self.assertEqual([r[0] for r in con.execute("SELECT imported FROM files ORDER BY pkey")], [2, 1, None])


class TestTheExeYouStartIsNeverHalfCopied(_Home):
    def test_an_interrupted_copy_across_drives_leaves_the_exe_as_it_was(self):
        folder = tempfile.mkdtemp(prefix="fm-b11x-")
        cur = os.path.join(folder, "FrameMedic-Portable.exe")
        new = os.path.join(tempfile.mkdtemp(prefix="fm-b11d-"), "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        real = os.rename

        def other_drive(a, b):
            if a == new:
                raise OSError(18, "not the same device")      # EXDEV, as Windows reports it
            return real(a, b)
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater.os, "rename", other_drive), \
                mock.patch.object(updater.shutil, "copyfileobj", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old version")                    # untouched
        self.assertEqual(os.listdir(folder), ["FrameMedic-Portable.exe"])  # no partial file, no backup
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater.os, "rename", other_drive):
            updater.apply(new, cur, expected_sha=updater._sha256_of(cur))                                        # and when the copy completes
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"new version")


class TestTheWritabilityCheckNeverTouchesAFile(_Home):
    def test_an_existing_file_with_the_old_probe_name_is_left_alone(self):
        folder = tempfile.mkdtemp(prefix="fm-b11w-")
        yours = os.path.join(folder, f".fm-write-test-{os.getpid()}")
        with open(yours, "wb") as f:
            f.write(b"yours")
        self.assertTrue(updater.folder_writable(folder))
        with open(yours, "rb") as f:
            self.assertEqual(f.read(), b"yours")
        self.assertEqual(os.listdir(folder), [os.path.basename(yours)])   # its own probe file is gone
        self.assertFalse(updater.folder_writable(os.path.join(folder, "missing")))


class TestYourSkipIsNeverWrittenOver(_Home):
    def test_a_check_saving_at_the_same_time_keeps_the_skip(self):
        started = threading.Event()

        def slow_check(st):
            started.set()
            time.sleep(0.3)                                    # Skip is pressed while the check saves
            st.update(last_check=time.time(), latest={"version": "99.0.0"})
        t = threading.Thread(target=updater._update_state, args=(slow_check,))
        t.start()
        started.wait(2)
        updater.skip_version("99.0.0")
        t.join()
        st = updater.load_state()
        self.assertEqual(st.get("skipped"), "99.0.0")
        self.assertEqual(st["latest"]["version"], "99.0.0")

    def test_a_skip_that_cant_be_saved_says_so(self):
        with mock.patch.object(updater.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                updater.skip_version("99.0.0")
        self.assertNotEqual(updater.load_state().get("skipped"), "99.0.0")
        updater._save_state(last_check=1.0)                    # other saves never raise
        self.assertEqual(updater.load_state()["last_check"], 1.0)


class TestTheInstallationIsTheRegisteredExe(_Home):
    def _registry(self, folder):
        key = mock.MagicMock()
        key.__enter__.return_value = key
        return mock.patch("winreg.OpenKey", return_value=key), \
            mock.patch("winreg.QueryValueEx", return_value=(folder, 1))

    @unittest.skipUnless(os.name == "nt", "Windows registry")
    def test_a_portable_copy_beside_an_installation_is_portable(self):
        folder = r"C:\Apps\FrameMedic"
        a, b = self._registry(folder)
        with a, b, mock.patch.object(updater, "current_exe", return_value=os.path.join(folder, "FrameMedic.exe")):
            self.assertEqual(updater.install_mode(), "setup")
            self.assertTrue(updater.installed_for_all_users())
        a, b = self._registry(folder)
        with a, b, mock.patch.object(updater, "current_exe",
                                     return_value=os.path.join(folder, "FrameMedic-Portable.exe")):
            self.assertEqual(updater.install_mode(), "exe")
            self.assertFalse(updater.installed_for_all_users())


class TestADownloadIsOnlyReusedForTheSameUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FRAMEMEDIC_HOME", "FRAMEMEDIC_DEMO")}
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b11-win-")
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

    def test_a_setup_download_is_never_used_for_a_portable_swap(self):
        w = self.gapp.MainWindow()
        _KEEP.append(w)
        s = settings.load()
        s["updates"]["auto_install"] = True
        settings.save(s)
        found = {"version": "99.0.0", "prerelease": False, "setup_url": "x"}
        setup = os.path.join(os.environ["FRAMEMEDIC_HOME"], "FrameMedic-Setup.exe")
        open(setup, "wb").close()
        exe = r"C:\Apps\FrameMedic\FrameMedic.exe"
        w._auto_path = ("99.0.0", "setup", exe, setup, "x")     # staged while it was an installation
        with mock.patch.object(updater, "pending_update", return_value=found), \
                mock.patch.object(updater, "install_mode", return_value="exe"), \
                mock.patch.object(updater, "needs_admin", return_value=False), \
                mock.patch.object(updater, "current_exe", return_value=exe), \
                mock.patch.object(w, "_scan_running", return_value=False), \
                mock.patch.object(w, "_auto_ready") as ready, \
                mock.patch("framemedic.gui.worker.run_job") as rj:
            w._maybe_auto_install()
        ready.assert_not_called()                              # the Setup download isn't reused
        rj.assert_called_once()                                # the portable one is downloaded instead
        with mock.patch.object(updater, "pending_update", return_value=found), \
                mock.patch.object(updater, "install_mode", return_value="exe"), \
                mock.patch.object(updater, "needs_admin", return_value=False), \
                mock.patch.object(updater, "current_exe", return_value=exe), \
                mock.patch.object(w, "_scan_running", return_value=False), \
                mock.patch.object(updater, "apply") as apply, mock.patch.object(w, "restart_into"):
            w._auto_path = ("99.0.0", "setup", exe, setup, "x")
            w._auto_install(found, "exe", setup)               # a countdown started for the old download
        apply.assert_not_called()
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

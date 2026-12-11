"""0.3.0-beta.12: the fixes from the beta.11 review.

Only a deep check this PC recorded after a replacement arrived verifies it (never one from an import); the update
state is never written without its lock; a portable update is one at a time, records its backup before anything
moves and re-checks the exe; and the command line never goes back to an older version."""
import os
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

from framemedic import engine, settings, store, updater  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b12-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


def _follow(con):
    with mock.patch.object(engine, "_still_its_file", return_value=True), \
            mock.patch.object(engine, "quick_id", return_value="q"):
        engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)


class TestOnlyACheckMadeHereVerifies(_Home):
    def _replaced(self, con, deep_at, local=None, arrived=None):
        t = time.time()
        new = r"D:\Lib\New.mkv"
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime, local_deep_at, "
                    "local_deep_qid) VALUES(?,?,?,?,?,1,1,?,?)",
                    (store.key_of(new), new, "ok", deep_at, "ok", local, "q" if local else None))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, created, updated, service) "
                    "VALUES('old', 'D:\\Lib\\Old.mkv', 'replaced', ?, ?, ?, ?, 'c1')",
                    (new, arrived or t - 600, t - 900, t - 600))
        if local:                                        # a check made here after the arrival, in event order
            con.execute("UPDATE actions SET arrival_seq=1")
            con.execute("UPDATE files SET local_deep_seq=2, local_deep_proof=?", (store.check_proof(2, "q", "ok"),))
        con.commit()
        return new

    def test_a_legacy_result_ahead_of_the_clock_never_verifies(self):
        con = store.connect()
        _KEEP.append(con)
        self._replaced(con, deep_at=time.time() + 86400)       # an imported result, dated in the future
        _follow(con)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")

    def test_a_check_made_here_after_arrival_verifies(self):
        con = store.connect()
        _KEEP.append(con)
        self._replaced(con, deep_at=time.time(), local=time.time())
        _follow(con)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "verified")

    def test_repair_v11_reopens_every_verified_replacement(self):
        con = store.connect()
        _KEEP.append(con)
        new = self._replaced(con, deep_at=time.time())
        con.execute("UPDATE actions SET status='verified', verified_at=?", (time.time() - 30 * 86400,))
        con.execute("PRAGMA user_version=10")
        con.commit()
        store._repair_v11(con)
        a = con.execute("SELECT status, verified_at FROM actions").fetchone()
        self.assertEqual((a["status"], a["verified_at"]), ("replaced", None))
        self.assertEqual(con.execute("SELECT queued FROM files WHERE pkey=?", (store.key_of(new),)).fetchone()[0],
                         "recheck")
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 11)

    def test_an_import_never_copies_a_check_made_on_another_pc(self):
        con = store.connect()
        _KEEP.append(con)
        other = os.path.join(tempfile.mkdtemp(prefix="fm-b12-imp-"), "other.db")
        o = store.connect(other)
        o.execute("INSERT INTO files(pkey, path, verdict, deep_at, local_deep_at) VALUES('n', 'n.mkv', 'ok', ?, ?)",
                  (time.time(), time.time()))
        o.commit()
        o.close()
        store.import_database(con, other)
        r = con.execute("SELECT local_deep_at, imported FROM files WHERE pkey='n'").fetchone()
        self.assertIsNone(r["local_deep_at"])
        self.assertEqual(r["imported"], 1)

    def test_a_verified_replacement_without_a_check_here_goes_back_to_waiting(self):
        con = store.connect()
        _KEEP.append(con)
        folder = tempfile.mkdtemp(prefix="fm-b12-v-")
        new = os.path.join(folder, "New.mkv")
        with open(new, "wb") as f:
            f.write(b"y" * 100)
        st = os.stat(new)
        a = {"new_path": new, "arrived_at": time.time() - 100, "created": time.time() - 200,
             "verified_size": st.st_size, "verified_mtime": st.st_mtime, "verified_qid": "q"}
        con.execute("INSERT INTO files(pkey, path, verdict, size, mtime, local_deep_at) VALUES(?,?,?,?,?,?)",
                    (store.key_of(new), new, "ok", st.st_size, st.st_mtime, time.time() - 500))
        con.commit()
        with mock.patch.object(engine, "quick_id", return_value="q"):
            self.assertEqual(engine._replacement_still_fine(con, a), (False, engine.NOT_CHECKED_HERE))
            con.execute("UPDATE files SET local_deep_at=?, local_deep_qid='q'", (time.time(),))
            self.assertEqual(engine._replacement_still_fine(con, a), (True, ""))

    def test_replace_on_next_run_works_for_a_file_that_failed_here(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("(imported IS NULL OR (imported=2 AND user_override='replace'))", src)


class TestNoLockNoWrite(_Home):
    def test_a_lock_that_cant_be_taken_stops_the_write(self):
        updater._save_state(skipped="1.0.0")
        with mock.patch.object(updater._StateFileLock, "__enter__", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                updater.skip_version("99.0.0")
            self.assertFalse(updater._update_state(lambda st: st.update(latest={"version": "98"})))
            with self.assertRaises(OSError):
                updater.record_auto_attempt("99.0.0")
        st = updater.load_state()
        self.assertEqual(st.get("skipped"), "1.0.0")
        self.assertNotIn("latest", st)
        self.assertNotIn("auto_failed", st)


class TestOnePortableUpdateAtATime(_Home):
    def _files(self):
        folder = tempfile.mkdtemp(prefix="fm-b12p-")
        cur = os.path.join(folder, "FrameMedic-Portable.exe")
        new = os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        return folder, cur, new

    def test_no_record_no_swap(self):
        folder, cur, new = self._files()
        real = updater._update_state

        def no_save(change, strict=False):
            if strict:
                raise OSError("disk full")
            return real(change, strict)
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_update_state", no_save):
            with self.assertRaises(OSError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old version")
        self.assertEqual(sorted(os.listdir(folder)), ["FrameMedic-Portable.exe", "download.exe"])   # download kept

    def test_another_update_that_finished_first_is_never_moved_aside(self):
        folder, cur, new = self._files()
        real_place = updater._place_new

        def meanwhile(src, dest, **k):
            real_place(src, dest)
            with open(cur, "wb") as f:                          # another update put its own exe in place
                f.write(b"the other update")
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_place_new", meanwhile):
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"the other update")
        self.assertEqual(sorted(os.listdir(folder)), ["FrameMedic-Portable.exe", "download.exe"])

    def test_only_one_update_at_a_time(self):
        folder, cur, new = self._files()
        held, release = __import__("threading").Event(), __import__("threading").Event()

        def other_update():
            with updater._UpdateLock(cur):
                held.set()
                release.wait(5)
        t = __import__("threading").Thread(target=other_update)
        t.start()
        held.wait(5)
        try:
            with mock.patch.object(updater, "ensure_verified"):
                with self.assertRaises(updater.UpdateError):
                    updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        finally:
            release.set()
            t.join()
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old version")


class TestTheCommandLineNeverGoesBack(_Home):
    def test_an_older_release_is_refused(self):
        from framemedic import cli
        older = {"version": "0.2.0", "page": "https://example.invalid", "exe_url": "x", "setup_url": "y"}
        a = mock.Mock(install=True, force=True)
        with mock.patch.object(updater, "latest", return_value=older), \
                mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic-Portable.exe"), \
                mock.patch.object(updater, "apply") as apply, mock.patch.object(updater, "run_setup") as setup, \
                mock.patch.object(updater, "download") as download:
            with self.assertRaises(SystemExit):
                cli.cmd_update(a)
        apply.assert_not_called()
        setup.assert_not_called()
        download.assert_not_called()

    def test_a_portable_update_holds_the_scan_lock(self):
        from framemedic import cli
        newer = {"version": "99.0.0", "page": "https://example.invalid", "exe_url": "x", "setup_url": ""}
        a = mock.Mock(install=True, force=False)
        held = {}

        def apply(path, exe, **k):
            held["lock"] = engine.run_active()
        with mock.patch.object(updater, "latest", return_value=newer), \
                mock.patch.object(updater, "current_exe", return_value=r"C:\Apps\FrameMedic-Portable.exe"), \
                mock.patch.object(updater, "install_dir", return_value=None), \
                mock.patch.object(updater, "download", return_value="new.exe"), \
                mock.patch.object(updater, "apply", apply), mock.patch("builtins.print"):
            cli.cmd_update(a)
        self.assertTrue(held.get("lock"))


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

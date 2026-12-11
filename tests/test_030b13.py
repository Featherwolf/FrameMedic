"""0.3.0-beta.13: the fixes from the beta.12 review.

A deep check counts only for the exact file it read; a portable update replaces the exe in one step (never
leaving the launch path empty) and never puts an older offer over a newer exe; sign-in values in server answers
never reach the logs or an export; a tool is never taken from the current folder, and the export runs none."""
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import clients, diagnostics, engine, proc, settings, store, updater  # noqa: E402
from framemedic.util import quick_id  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b13-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestACheckCountsOnlyForTheFileItRead(_Home):
    def test_another_file_with_the_same_size_and_time_is_never_verified(self):
        con = store.connect()
        _KEEP.append(con)
        folder = tempfile.mkdtemp(prefix="fm-b13-f-")
        new = os.path.join(folder, "New.mkv")
        with open(new, "wb") as f:
            f.write(b"A" * 4096)                                   # copy A passes its deep check
        qid_a = quick_id(new)
        t = time.time()
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime, local_deep_at, "
                    "local_deep_qid) VALUES(?,?,?,?,?,?,?,?,?)",
                    (store.key_of(new), new, "ok", t, "ok", 4096, os.stat(new).st_mtime, t, qid_a))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, created, updated, service) "
                    "VALUES('old', 'D:\\\\Lib\\\\Old.mkv', 'replaced', ?, ?, ?, ?, 'c1')", (new, t - 60, t - 120, t - 60))
        con.commit()
        st = os.stat(new)
        with open(new, "wb") as f:
            f.write(b"B" * 4096)                                   # copy B: same size, same time, never checked
        os.utime(new, (st.st_atime, st.st_mtime))
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        a = {"new_path": new, "verified_size": 4096, "verified_mtime": st.st_mtime, "verified_qid": qid_a}
        self.assertFalse(engine._replacement_still_fine(con, a)[0])   # and an original is never removed on it

    def test_the_check_keeps_the_fingerprint_only_if_the_file_didnt_change(self):
        folder = tempfile.mkdtemp(prefix="fm-b13-d-")
        p = os.path.join(folder, "x.mkv")
        with open(p, "wb") as f:
            f.write(b"A" * 4096)
        with mock.patch.object(engine.checks, "deep_check", return_value={"status": "ok", "detail": ""}):
            self.assertEqual(engine._deep_check_of_this_file({}, p, 0, {}, False)["qid"], quick_id(p))

        def changes(*a):
            with open(p, "wb") as f:                           # held: nothing can write to it during the check
                f.write(b"B" * 4096)
            return {"status": "ok", "detail": ""}
        if os.name == "nt":
            with mock.patch.object(engine.checks, "deep_check", side_effect=changes):
                with self.assertRaises(PermissionError):
                    engine._deep_check_of_this_file({}, p, 0, {}, False)
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"A" * 4096)
        with mock.patch.object(engine, "_hold_unchanged", return_value=None), \
                mock.patch.object(engine.checks, "deep_check", return_value={"status": "ok", "detail": ""}):
            self.assertIsNone(engine._deep_check_of_this_file({}, p, 0, {}, False)["qid"])   # not held: no identity

    def test_repair_v12_reopens_verified_replacements(self):
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated) "
                    "VALUES('o', 'o.mkv', 'verified', 'n.mkv', 1, 1)")
        con.execute("PRAGMA user_version=11")
        con.commit()
        store._repair_v12(con)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        self.assertIn("local_deep_qid", store.LOCAL_ONLY)


class TestThePortableSwap(_Home):
    def _files(self):
        folder = tempfile.mkdtemp(prefix="fm-b13p-")
        cur = os.path.join(folder, "FrameMedic-Portable.exe")
        new = os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        return folder, cur, new

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_one_step_swap_keeps_the_old_version_and_never_empties_the_launch_path(self):
        folder, cur, new = self._files()
        seen = []
        real = updater._atomic_replace

        def watch(src, dest, **kw):
            seen.append(os.path.exists(dest))                     # the exe is still there right before
            real(src, dest)
            seen.append(os.path.exists(dest))
        real_rename = os.rename

        def rename(a, b):                                          # staging may rename the download; the exe never
            if cur in (a, b):
                raise AssertionError("the exe was renamed: a gap with no exe")
            return real_rename(a, b)
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_atomic_replace", watch), \
                mock.patch.object(updater.os, "rename", side_effect=rename):
            old = updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        self.assertEqual(seen, [True, True])
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"new version")
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"old version")

    def test_an_older_offer_never_replaces_a_newer_exe(self):
        folder, cur, new = self._files()
        started = updater._sha256_of(cur)                          # this copy started as "old version"
        with open(cur, "wb") as f:
            f.write(b"a newer version another update installed")
        with mock.patch.object(updater, "ensure_verified"):
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=started)
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"a newer version another update installed")
        self.assertEqual(sorted(os.listdir(folder)), ["FrameMedic-Portable.exe", "download.exe"])

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_the_lock_is_per_exe_across_threads(self):
        folder, cur, new = self._files()
        held, release = threading.Event(), threading.Event()

        def other():
            with updater._UpdateLock(cur):
                held.set()
                release.wait(5)
        t = threading.Thread(target=other)
        t.start()
        held.wait(5)
        try:
            with self.assertRaises(updater.UpdateError):
                with updater._UpdateLock(cur):
                    pass
            with updater._UpdateLock(os.path.join(folder, "another.exe")):
                pass                                               # another exe: its own lock
        finally:
            release.set()
            t.join()


class TestSignInValuesNeverReachAnExport(_Home):
    def test_answers_and_both_exports(self):
        text = ("GET /api -> HTTP 502: upstream said Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig; "
                "see http://admin:hunter22@gateway.example:8080/x?access_token=abcdef123456")
        out = clients.scrub_credentials(text)
        for leak in ("eyJhbGciOiJIUzI1NiJ9", "hunter22", "admin:", "abcdef123456"):
            self.assertNotIn(leak, out)
        from framemedic import paths
        os.makedirs(paths.log_dir(), exist_ok=True)
        with open(os.path.join(paths.log_dir(), "framemedic.log"), "w", encoding="utf-8") as f:
            f.write("2026-12-11 10:00:00 WARNING plex: " + text + "\n")
        s = settings.load()
        s["plex"]["url"] = "http://admin:hunter22@plex.example:32400"
        settings.save(s)
        out_dir = tempfile.mkdtemp(prefix="fm-b13-exp-")
        for deid in (True, False):
            p = diagnostics.export(out_dir, deidentified=deid)
            with zipfile.ZipFile(p) as z:
                body = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
            for leak in ("eyJhbGciOiJIUzI1NiJ9", "hunter22", "abcdef123456"):
                self.assertNotIn(leak, body, f"deidentified={deid}")

    def test_the_export_runs_no_tool(self):
        out_dir = tempfile.mkdtemp(prefix="fm-b13-exp2-")
        with mock.patch.object(proc, "tool_version", side_effect=AssertionError("ran a tool")):
            diagnostics.export(out_dir)


class TestToolsNeverComeFromTheCurrentFolder(_Home):
    def test_an_ffmpeg_in_the_current_folder_is_ignored(self):
        here = tempfile.mkdtemp(prefix="fm-b13-cwd-")
        with open(os.path.join(here, "ffmpeg.exe"), "wb") as f:
            f.write(b"not ffmpeg")
        old = os.getcwd()
        os.chdir(here)
        try:
            with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", here])}), \
                    mock.patch.object(proc, "_candidates", return_value=[]):
                self.assertEqual(proc.auto_find("ffmpeg"), "")
        finally:
            os.chdir(old)


class TestMoreIsDeidentified(unittest.TestCase):
    def test_forward_slash_paths_unc_servers_and_addresses_before_a_full_stop(self):
        d = diagnostics.Deidentifier(["D:/PrivateCollection/PrivateShow"])
        out = d.line("saved D:/PrivateCollection/PrivateShow and \\\\homeserver offline; reached 10.1.2.3.")
        for leak in ("PrivateCollection", "PrivateShow", "homeserver", "10.1.2.3"):
            self.assertNotIn(leak, out)


class TestTheTestsOnlyRemoveTheirOwnFolder(unittest.TestCase):
    def test_only_a_recorded_folder_of_a_run_that_has_certainly_ended(self):
        import json
        import subprocess
        base = tempfile.mkdtemp(prefix="fm-b13-sweep-")
        unrelated = os.path.join(base, "fm-tests-fixtures")              # someone else's, same prefix
        wrong = os.path.join(base, "fm-tests-wrong")                     # recorded, but not our token
        ended = os.path.join(base, "fm-tests-ended")                     # ours, its run has ended
        running = os.path.join(base, "fm-tests-running")                 # ours, its run is still going
        doubt = os.path.join(base, "fm-tests-doubt")                     # ours, Windows won't say (access denied)
        for d, tok in ((unrelated, None), (wrong, "other"), (ended, "t1"), (running, "t2"), (doubt, "t3")):
            os.makedirs(d)
            if tok:
                with open(os.path.join(d, _testenv._MARKER), "w", encoding="utf-8") as f:
                    f.write(tok)
        done = subprocess.Popen([sys.executable, "-c", "pass"])
        done.wait()
        for root, pid, tok in ((wrong, done.pid, "t0"), (ended, done.pid, "t1"), (running, os.getpid(), "t2"),
                               (doubt, 4, "t3")):                        # 4: System, which a user can't open
            with open(_testenv._record_path(base, tok + os.path.basename(root)), "w", encoding="utf-8") as f:
                json.dump({"root": root, "pid": pid, "token": tok}, f)
        _testenv.sweep(base)
        self.assertTrue(os.path.isdir(unrelated))
        self.assertTrue(os.path.isdir(wrong))
        self.assertFalse(os.path.isdir(ended))
        self.assertTrue(os.path.isdir(running))
        self.assertTrue(os.path.isdir(doubt))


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

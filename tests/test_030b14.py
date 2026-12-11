"""0.3.0-beta.14: the fixes from the beta.13 review.

A check is of the whole file it held (no change possible meanwhile), after the replacement's arrival in the
database's own order of events; the portable update is one step or nothing, for the version this copy started as,
and never an older one unless you chose it; a server's answer never reaches a message; a tool path is a full
path; the shared export keeps less."""
import os
import sys
import tempfile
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
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b14-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestTheCheckIsOfTheWholeFileAfterItArrived(_Home):
    def test_a_small_file_is_fingerprinted_in_full(self):
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b14-q-"), "x.mkv")
        with open(p, "wb") as f:
            f.write(b"A" * (3 << 19))                               # 1.5 MB
        a = quick_id(p)
        with open(p, "r+b") as f:
            f.seek((3 << 19) - 10)
            f.write(b"B" * 10)                                      # only its end changes
        self.assertNotEqual(quick_id(p), a)

    def test_a_check_from_before_the_arrival_never_verifies(self):
        con = store.connect()
        _KEEP.append(con)
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b14-a-"), "New.mkv")
        with open(p, "wb") as f:
            f.write(b"y" * 5000)
        t = time.time()
        con.execute("INSERT INTO files(pkey, path, verdict, deep_at, deep_status, size, mtime, local_deep_qid, "
                    "local_deep_seq) VALUES(?,?,?,?,?,?,?,?,?)",
                    (store.key_of(p), p, "ok", t, "ok", 5000, os.stat(p).st_mtime, quick_id(p), store.next_seq(con)))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, arrival_seq, created, updated, "
                    "service) VALUES('o', 'o.mkv', 'replaced', ?, ?, ?, ?, ?, 'c1')",
                    (p, t, store.next_seq(con), t, t))               # it arrived after that check
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        seq = store.next_seq(con)
        con.execute("UPDATE files SET local_deep_seq=?, local_deep_proof=?",          # a check after the arrival
                    (seq, store.check_proof(seq, quick_id(p), "ok")))
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "verified")

    def test_repair_v13(self):
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated) VALUES"
                    "('v', 'v.mkv', 'verified', 'nv.mkv', 1, 1), ('r', 'r.mkv', 'replaced', 'nr.mkv', 1, 1)")
        con.execute("PRAGMA user_version=12")
        con.commit()
        store._repair_v13(con)
        rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT pkey, status, arrival_seq FROM actions")}
        self.assertEqual(rows["v"][0], "replaced")
        self.assertTrue(rows["v"][1] and rows["r"][1])
        self.assertIn("local_deep_seq", store.LOCAL_ONLY)
        self.assertIn("arrival_seq", store.LOCAL_ONLY)

    def test_arrival_starts_a_new_checksum_baseline(self):
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn("UPDATE files SET hash=NULL, hash_at=NULL, hash_status=NULL, hash_detail=NULL WHERE pkey=?", src)


class TestOneStepOrNothing(_Home):
    def _files(self, folder_name="FrameMedic"):
        folder = os.path.join(tempfile.mkdtemp(prefix="fm-b14p-"), folder_name)
        os.makedirs(folder)
        cur = os.path.join(folder, "FrameMedic.exe")
        new = os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        return folder, cur, new

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_a_folder_name_outside_the_bmp_and_a_look_alike_sibling(self):
        folder, cur, new = self._files("Apps \U0001F4C1 media")
        sibling = os.path.join(folder, "FrameMedic.ex")
        with open(sibling, "wb") as f:
            f.write(b"sibling")
        with mock.patch.object(updater, "ensure_verified"):
            old = updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"new version")
        with open(sibling, "rb") as f:
            self.assertEqual(f.read(), b"sibling")
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"old version")

    def test_no_starting_exe_no_update(self):
        folder, cur, new = self._files()
        with mock.patch.object(updater, "ensure_verified"):
            for expected in (None, ""):
                with self.assertRaises(updater.UpdateError):
                    updater.apply(new, cur, expected_sha=expected)
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old version")

    def test_an_older_version_only_when_chosen(self):
        folder, cur, new = self._files()
        older = mock.patch.object(updater, "_installed_version",
                                  side_effect=lambda p: "0.0.1" if p == new else updater.__version__)
        with mock.patch.object(updater, "ensure_verified"), older:
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur), new_version="0.0.1")
            updater.apply(new, cur, expected_sha=updater._sha256_of(cur), new_version="0.0.1", allow_older=True)
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"new version")

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_the_lock_is_the_same_for_every_spelling_of_the_location(self):
        folder, cur, new = self._files()
        other = os.path.join(os.path.dirname(folder), ".", os.path.basename(folder).upper(), "FRAMEMEDIC.EXE")
        self.assertEqual(updater._target_key(cur), updater._target_key(other))
        self.assertNotEqual(updater._target_key(cur), updater._target_key(os.path.join(folder, "Other.exe")))

    def test_started_first_thing(self):
        from framemedic.gui import app
        import framemedic.cli as cli
        src = open(app.__file__, encoding="utf-8").read()
        main = src[src.index("def main() -> int:"):]
        self.assertLess(main.index("started_sha()"), main.index("QApplication"))
        csrc = open(cli.__file__, encoding="utf-8").read()
        self.assertIn('if a.cmd == "update":', csrc[csrc.index("def main("):])


class TestAServersAnswerNeverReachesAMessage(_Home):
    def test_http_errors_carry_only_the_status(self):
        import io
        import urllib.error
        body = io.BytesIO(b'{"message": "WWW-Authenticate: Negotiate YIIGhgYJKoZIhvcSAQICAQBuggZ1MIIGcaADAgEFoQ"}')
        err = urllib.error.HTTPError("http://h/api", 401, "Unauthorized", {}, body)
        with mock.patch.object(clients._opener, "open", side_effect=err):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "http://h/api/v3/series", {"X-Api-Key": "k" * 32})
        self.assertEqual(str(cm.exception), "GET request -> HTTP 401 Unauthorized")

    def test_other_authorization_schemes(self):
        out = clients.scrub_credentials("proxy said Authorization: Negotiate YIIGhgYJKoZIhvcSAQICAQBuggZ1 then ok")
        self.assertNotIn("YIIGhgYJKoZIhvcSAQICAQBuggZ1", out)

    def test_release_titles_are_never_kept(self):
        arr = clients.Arr("sonarr", "http://h:8989", "k" * 32)
        with mock.patch.object(arr, "call"):
            msg = arr.mark_failed({"id": 7, "sourceTitle": "Show.S01E01.kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk"})
        self.assertNotIn("Show", msg)
        self.assertNotIn("kkkk", msg)

    def test_the_summary_shows_only_known_values(self):
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO files(pkey, path, verdict) VALUES('a', 'a.mkv', 'Bearer eyJhbGciOiJIUzI1NiJ9xyz')")
        con.execute("INSERT INTO files(pkey, path, verdict) VALUES('b', 'b.mkv', 'ok')")
        con.commit()
        con.close()
        out = tempfile.mkdtemp(prefix="fm-b14-x-")
        for deid in (True, False):
            p = diagnostics.export(out, deidentified=deid)
            with zipfile.ZipFile(p) as z:
                summary = z.read("summary.txt").decode("utf-8")
            self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", summary)
            self.assertIn("other: 1", summary)


class TestToolPathsAreFullPaths(_Home):
    def test_a_relative_location_is_never_used(self):
        here = tempfile.mkdtemp(prefix="fm-b14-t-")
        os.makedirs(os.path.join(here, "bin"))
        with open(os.path.join(here, "bin", "ffmpeg.exe" if os.name == "nt" else "ffmpeg"), "wb") as f:
            f.write(b"x")
        old = os.getcwd()
        os.chdir(here)
        try:
            self.assertEqual(proc.resolve_configured("ffmpeg", r".\bin"), "")
            rep = proc.tool_report({"ffmpeg": r".\bin"}, check_versions=False)
            self.assertIn("isn't a full path", rep["ffmpeg"]["custom_problem"])
        finally:
            os.chdir(old)

    def test_the_command_line_saves_a_full_path(self):
        from framemedic import cli
        here = tempfile.mkdtemp(prefix="fm-b14-t2-")
        os.makedirs(os.path.join(here, "bin"))
        with open(os.path.join(here, "bin", "ffmpeg.exe" if os.name == "nt" else "ffmpeg"), "wb") as f:
            f.write(b"x")
        old = os.getcwd()
        os.chdir(here)
        try:
            with mock.patch("builtins.print"), mock.patch.object(proc, "tool_report", return_value={}):
                try:
                    cli.cmd_tools(mock.Mock(set=[r"ffmpeg=.\bin"], clear=[]))
                except SystemExit:
                    pass
        finally:
            os.chdir(old)
        saved = settings.load()["tools"]["ffmpeg"]
        self.assertTrue(os.path.isabs(saved), saved)


class TestTheSharedKindKeepsLess(_Home):
    def test_no_deletion_log_ports_or_exact_times_and_more_names(self):
        from framemedic import paths
        os.makedirs(paths.log_dir(), exist_ok=True)
        with open(os.path.join(paths.log_dir(), "deletions.log"), "w", encoding="utf-8") as f:
            f.write("DELETED x\n")
        out = tempfile.mkdtemp(prefix="fm-b14-e-")
        p = diagnostics.export(out)
        with zipfile.ZipFile(p) as z:
            self.assertNotIn("logs/deletions.log", z.namelist())
        p = diagnostics.export(out, deidentified=False)
        with zipfile.ZipFile(p) as z:
            self.assertIn("logs/deletions.log", z.namelist())
        d = diagnostics.Deidentifier(names=["4K"])
        line = d.line('see //nas/Media/x.mkv and "\\\\nas2" at http://h:8989; '
                      r"E:\Dl\Show.mkv.Secret Name.mkv: bad; library 4K is offline")
        for leak in ("nas/", "nas2", ":8989", "Secret Name", " 4K "):
            self.assertNotIn(leak, line)
        self.assertIn(": bad", line)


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

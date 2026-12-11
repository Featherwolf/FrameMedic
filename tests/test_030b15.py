"""0.3.0-beta.15: the fixes from the beta.14 review.

A verification only this version records is needed before an original is deleted; the replacement is held during
the last checks and the deletion; the decoder reads exactly the held file; an update reads the installed build's
own version under a lock every session shares; a server's IDs and titles never shape a message; tools are only
ever started from a full path."""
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

from framemedic import clients, engine, proc, settings, store, updater  # noqa: E402
from framemedic.util import quick_id  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestOnlyThisVersionsVerificationAllowsADeletion(_Home):
    def _verified(self, proof: bool):
        con = store.connect()
        _KEEP.append(con)
        folder = tempfile.mkdtemp(prefix="fm-b15-v-")
        new, q = os.path.join(folder, "New.mkv"), os.path.join(folder, "q.mkv")
        for p in (new, q):
            with open(p, "wb") as f:
                f.write(os.urandom(4096))
        st = os.stat(new)
        arrival, seq = store.next_seq(con), store.next_seq(con)
        con.execute("INSERT INTO files(pkey, path, verdict, deep_status, size, mtime, local_deep_qid, local_deep_seq, "
                    "local_deep_proof) VALUES(?,?,?,?,?,?,?,?,?)",
                    (store.key_of(new), new, "ok", "ok", st.st_size, st.st_mtime, quick_id(new), seq,
                     store.check_proof(seq, quick_id(new), "ok")))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, quarantine_path, quarantine_qid, arrival_seq, "
                    "verified_at, verified_size, verified_mtime, verified_qid, created, updated, service) "
                    "VALUES('o', 'o.mkv', 'verified', ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 'c1')",
                    (new, q, quick_id(q), arrival, time.time() - 60 * 86400, st.st_size, st.st_mtime, quick_id(new)))
        if proof:
            aid = con.execute("SELECT id FROM actions").fetchone()[0]
            con.execute("UPDATE actions SET verified_proof=?",
                        (store.verification_proof(aid, arrival, seq, quick_id(new)),))
        con.commit()
        return con, q

    def _purge(self, con):
        with mock.patch.object(engine, "_still_its_file", return_value=True), \
                mock.patch.object(engine, "brake_message", return_value=""), \
                mock.patch.object(engine, "signature_brake", return_value=False):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=True)

    def test_an_older_versions_verification_never_deletes(self):
        con, q = self._verified(proof=False)            # verified by beta.13 after going back
        self._purge(con)
        self.assertTrue(os.path.exists(q))
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")   # checked again

    def test_this_versions_verification_does(self):
        con, q = self._verified(proof=True)
        self._purge(con)
        self.assertFalse(os.path.exists(q))

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_the_replacement_is_held_through_the_deletion(self):
        con, q = self._verified(proof=True)
        new = con.execute("SELECT new_path FROM actions").fetchone()[0]
        tried = {}
        real = engine._quarantine_unchanged

        def meanwhile(c, a, clicked=False):
            try:
                os.replace(q, new)                      # something tries to put another file in its place
                tried["replaced"] = True
            except PermissionError:
                tried["replaced"] = False
            return real(c, a, clicked)
        with mock.patch.object(engine, "_quarantine_unchanged", side_effect=meanwhile):
            self._purge(con)
        self.assertFalse(tried["replaced"])

    def test_a_replacement_that_cant_be_held_keeps_the_original(self):
        con, q = self._verified(proof=True)
        with mock.patch.object(engine, "_hold_unchanged", return_value=None):
            if os.name == "nt":
                self._purge(con)
                self.assertTrue(os.path.exists(q))


class TestTheDecoderReadsTheHeldFile(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_the_held_files_own_path(self):
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b15-h-"), "x.mkv")
        with open(p, "wb") as f:
            f.write(b"A" * 100)
        h = engine._hold_unchanged(p)
        try:
            self.assertEqual(os.path.normcase(os.path.realpath(engine._held_path(h, p))),
                             os.path.normcase(os.path.realpath(p)))
        finally:
            engine._release(h)

    def test_no_identity_when_the_exact_file_cant_be_named(self):
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b15-h2-"), "x.mkv")
        with open(p, "wb") as f:
            f.write(b"A" * 100)
        with mock.patch.object(engine, "_held_path", return_value=None), \
                mock.patch.object(engine.checks, "deep_check", return_value={"status": "ok", "detail": ""}):
            self.assertIsNone(engine._deep_check_of_this_file({}, p, 0, {}, False)["qid"])


class TestTheInstalledBuildDecides(_Home):
    def _files(self):
        folder = tempfile.mkdtemp(prefix="fm-b15p-")
        cur, new = os.path.join(folder, "FrameMedic.exe"), os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        return cur, new

    def test_an_unreadable_or_different_installed_version_refuses(self):
        cur, new = self._files()
        self.assertEqual(updater._installed_version(cur), "")          # not a Windows program
        with mock.patch.object(updater, "ensure_verified"):
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
            with mock.patch.object(updater, "_installed_version", return_value="99.0.0"):
                with self.assertRaises(updater.UpdateError):           # another update installed 99.0.0 meanwhile
                    updater.apply(new, cur, expected_sha=updater._sha256_of(cur), new_version="98.0.0")
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old version")

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_reads_a_real_programs_version(self):
        self.assertTrue(updater._installed_version(sys.executable))

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_no_shared_lock_no_update(self):
        cur, new = self._files()
        k32, W = updater._kernel32()
        fake = mock.Mock(wraps=k32)
        fake.CreateMutexW = mock.Mock(return_value=None)
        with mock.patch.object(updater, "_kernel32", return_value=(fake, W)):
            with self.assertRaises(updater.UpdateError):
                with updater._UpdateLock(cur):
                    pass

    def test_the_manual_updater_shows_the_updaters_errors(self):
        from framemedic.gui import dialog_update
        src = open(dialog_update.__file__, encoding="utf-8").read()
        self.assertIn("except (OSError, updater.UpdateError) as e:", src)


class TestServerValuesNeverShapeAMessage(_Home):
    def test_ids_and_titles(self):
        arr = clients.Arr("radarr", "http://h:7878", "k" * 32)
        with mock.patch.object(arr, "call") as call:
            for bad in ("k" * 32, "12/../x", None, True, -1):
                with self.assertRaises(clients.ApiError):
                    arr.mark_failed({"id": bad})
        call.assert_not_called()
        self.assertEqual(arr._safe_title("Film\nkkkkkkkkkkkkkkkkkkkk"), "(title withheld)")
        self.assertEqual(arr._safe_title("A Film"), "A Film")

    def test_the_request_is_named_by_its_fixed_words(self):
        import io
        import urllib.error
        err = urllib.error.HTTPError("x", 404, "Not Found", {}, io.BytesIO(b""))
        with mock.patch.object(clients._opener, "open", side_effect=err):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("POST", "http://h/api/v3/history/failed/" + "k" * 32, {"X-Api-Key": "k" * 32})
        self.assertEqual(str(cm.exception), "POST /api/v3/history/failed/{id} -> HTTP 404 Not Found")
        with mock.patch.object(clients._opener, "open", side_effect=err):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "http://h/api/v3/history/failed/abcdefghijklmnopqrstuvwxyzabcdef", {})
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", str(cm.exception))     # long: an ID, whatever it holds


class TestToolsOnlyFromFullPaths(unittest.TestCase):
    def test_no_relative_candidates_and_no_relative_launch(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": ""}):
            self.assertTrue(all(os.path.isabs(c) for c in proc._candidates("ffmpeg.exe")))
        with self.assertRaises(FileNotFoundError):
            proc.run_tool(["ffmpeg.exe", "-version"], timeout=5)



class TestRoundFifteen(_Home):
    """The second review of this beta: a check needs its own proof; deletion needs a hold at the confirmed path;
    the download's own version; Sonarr/Radarr values checked where they arrive; PowerShell by full path."""

    def test_a_check_without_its_own_proof_never_verifies(self):
        con = store.connect()
        _KEEP.append(con)
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b15c-"), "New.mkv")
        with open(p, "wb") as f:
            f.write(b"y" * 5000)
        arrival = store.next_seq(con)
        seq = store.next_seq(con)
        con.execute("INSERT INTO files(pkey, path, verdict, deep_status, size, mtime, local_deep_qid, local_deep_seq) "
                    "VALUES(?,?,?,?,?,?,?,?)", (store.key_of(p), p, "ok", "ok", 5000, os.stat(p).st_mtime,
                                                quick_id(p), seq))            # what beta.14's check left: no proof
        con.execute("INSERT INTO actions(pkey, path, status, new_path, arrived_at, arrival_seq, created, updated, "
                    "service) VALUES('o', 'o.mkv', 'replaced', ?, 1, ?, 1, 1, 'c1')", (p, arrival))
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "replaced")
        con.execute("UPDATE files SET local_deep_proof=?", (store.check_proof(seq, quick_id(p), "ok"),))
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "verified")

    def test_an_arrival_from_an_earlier_version_gets_one_now(self):
        con = store.connect()
        _KEEP.append(con)
        con.execute("INSERT INTO files(pkey, path, verdict) VALUES(?, 'n.mkv', 'ok')", (store.key_of("n.mkv"),))
        con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated, service) "
                    "VALUES('o', 'o.mkv', 'replaced', 'n.mkv', 1, 1, 'c1')")
        con.commit()
        with mock.patch.object(engine, "_still_its_file", return_value=True):
            engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)
        self.assertTrue(con.execute("SELECT arrival_seq FROM actions").fetchone()[0])
        self.assertEqual(con.execute("SELECT queued FROM files").fetchone()[0], "recheck")

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_no_hold_or_another_file_at_the_path_keeps_the_original(self):
        t = TestOnlyThisVersionsVerificationAllowsADeletion()
        for patcher in (mock.patch.object(engine, "_hold_unchanged", return_value=None),
                        mock.patch.object(engine, "_same_file", return_value=False)):
            con, q = t._verified(proof=True)
            with patcher:
                t._purge(con)
            self.assertTrue(os.path.exists(q))

    def test_the_downloads_own_version(self):
        folder = tempfile.mkdtemp(prefix="fm-b15d-")
        cur, new = os.path.join(folder, "FrameMedic.exe"), os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old"), (new, b"new")):
            with open(p, "wb") as f:
                f.write(data)
        for candidate, offered in (("98.0.0", "99.0.0"), ("0.0.1", None), ("", "99.0.0")):
            ver = mock.patch.object(updater, "_installed_version",
                                    side_effect=lambda p, c=candidate: c if p == new else updater.__version__)
            with mock.patch.object(updater, "ensure_verified"), ver:
                with self.assertRaises(updater.UpdateError):
                    updater.apply(new, cur, expected_sha=updater._sha256_of(cur), new_version=offered)
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_sonarr_radarr_values(self):
        arr = clients.Arr("radarr", "http://h:7878", "1234567890" * 3 + "12")
        with self.assertRaises(clients.ApiError):
            arr._checked_match({"parent_id": "1234567890" * 3, "file_id": 2, "item_ids": [1]})
        m = arr._checked_match({"parent_id": 1, "file_id": 2, "item_ids": [1], "label": "A Film (2001)",
                                "size": 5, "remote_path": "/movies/" + "1234567890" * 3})
        self.assertIsNone(m["remote_path"])
        self.assertEqual(clients._year(12345678901234), "?")
        self.assertEqual(clients._year(2001), "2001")
        src = open(engine.__file__, encoding="utf-8").read()
        self.assertIn('"ids": {k: m.get(k) for k in ("parent_id", "file_id", "item_ids")}', src)

    def test_powershell_by_full_path(self):
        from framemedic import scheduler, smart
        if os.name == "nt":
            self.assertTrue(os.path.isabs(proc.system_powershell()))
        for mod in (scheduler, smart):
            src = open(mod.__file__, encoding="utf-8").read()
            self.assertIn("run_tool([system_powershell(), ", src)
            self.assertNotIn('run_tool(["powershell"', src)

    def test_the_release_build_checks_its_tag(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        wf = open(os.path.join(root, ".github", "workflows", "release.yml"), encoding="utf-8").read()
        self.assertIn("doesn't match the code's version", wf)

    def test_a_download_across_drives_stays_until_the_swap_succeeds(self):
        folder = tempfile.mkdtemp(prefix="fm-b15x-")
        src, dest = os.path.join(tempfile.mkdtemp(prefix="fm-b15y-"), "dl.exe"), os.path.join(folder, "s.exe")
        with open(src, "wb") as f:
            f.write(b"new")
        real = os.rename

        def other_drive(a, b):
            if a == src:
                raise OSError(18, "not the same device")
            return real(a, b)
        with mock.patch.object(updater.os, "rename", side_effect=other_drive):
            updater._place_new(src, dest, keep_src=True)
        self.assertTrue(os.path.exists(src) and os.path.exists(dest))


if __name__ == "__main__":
    unittest.main()

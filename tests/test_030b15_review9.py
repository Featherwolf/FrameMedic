"""0.3.0-beta.15, seventh review round (Codex parts A, B and C).

Radarr's file record names the path itself; server paths with . or .. are never mapped; every move goes
through one hold checked against what was checked or listed, refuses links and keeps a file's extra data
streams; the last checks come after the journal's "deleting", and a queue answer must be a real page; every
episode on a file is checked before it's deleted; downloads are held through their checks and use; a drive's
hardware error counts as failing and stops automatic deletion; going back changes nothing if the download
fails its checks; server text is screened against every part of saved and current addresses; release names
with a user:password@ aren't shown; old arrival paths and notes are repaired."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, engine, settings, smart, store, updater, winfile  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _file(name="f.mkv", data=b"x" * 3000, d=None):
    d = d or tempfile.mkdtemp(prefix="fm-b15r9-")
    p = os.path.join(d, name)
    with open(p, "wb") as fh:
        fh.write(data)
    return p


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r9-h-")
        self.con = store.connect()

    def tearDown(self):
        self.con.close()
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestSonarrRadarrNameTheFileItself(unittest.TestCase):
    def test_radarrs_record_path_and_the_movie_must_agree(self):
        arr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        movie = {"id": 1, "hasFile": True, "path": r"D:\Films\A", "movieFile": {"id": 4, "path": r"D:\Films\Other.mkv"}}
        replies = {"/movie/1": movie, "/moviefile/4": {"id": 4, "movieId": 1, "relativePath": "actual.mkv"}}
        with mock.patch.object(arr, "call", side_effect=lambda m, p, *a, **k: replies.get(p)):
            self.assertIsNone(arr.current_file(1, [1]))             # the two answers name different files
        movie["movieFile"] = {"id": 4}
        with mock.patch.object(arr, "call", side_effect=lambda m, p, *a, **k: replies.get(p)):
            self.assertEqual(key_of(arr.current_file(1, [1])), key_of(r"D:\Films\A\actual.mkv"))

    def test_a_server_path_with_dots_is_never_mapped(self):
        arr = clients.Arr("radarr", "http://h:7878", "k" * 32, [("X:\\Movies", "D:\\Films")])
        self.assertEqual(arr.to_local("X:\\.\\Movies\\Unrelated.mkv"), "")
        self.assertEqual(arr.to_local("X:\\Movies\\..\\x.mkv"), "")
        self.assertEqual(arr.to_local("X:\\Movies\\es\\a.mkv"), "D:\\Films\\es\\a.mkv")

    def test_every_episode_on_the_file_is_checked_before_deleting(self):
        arr = mock.Mock(spec=["file_record", "name", "kind", "call", "to_local"])
        arr.name, arr.kind = "Sonarr", "sonarr"
        arr.to_local.side_effect = lambda p: p
        arr.file_record.return_value = {"id": 3, "seriesId": 1, "path": r"D:\TV\x.mkv", "size": 5}
        replies = {"/episode": [{"id": 9, "episodeFileId": 3}, {"id": 10, "episodeFileId": 3}],
                   "/episode/9": {"id": 9, "seriesId": 1, "episodeFileId": 3}}
        arr.call.side_effect = lambda m, p, *a, **k: replies[p]
        why = engine._arr_changed(arr, {"file_id": 3, "parent_id": 1, "item_ids": [9]}, {"path": r"D:\TV\x.mkv", "size": 5})
        self.assertIn("changed", why)                               # a second episode joined the file

    def test_a_queue_answer_must_be_a_page(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:8989", "k" * 32)
        with mock.patch.object(arr, "call", return_value={}):
            with self.assertRaises(clients.ApiError):
                arr.queued_ids()


@unittest.skipUnless(os.name == "nt", "Windows holds")
class TestMovesThroughOneHold(unittest.TestCase):
    def test_a_file_that_isnt_the_checked_one_isnt_moved(self):
        src = _file()
        dst = os.path.join(tempfile.mkdtemp(prefix="fm-b15r9-q-"), "q.mkv")
        with self.assertRaises(OSError):
            engine.safe_move(src, dst, expect_qid="not this file")
        self.assertTrue(os.path.exists(src) and not os.path.exists(dst))
        engine.safe_move(src, dst, expect_qid=quick_id(src))
        self.assertTrue(os.path.exists(dst) and not os.path.exists(src))

    def test_junk_must_be_the_file_listed(self):
        p = _file("a.part")
        st = os.stat(p)
        dst = os.path.join(tempfile.mkdtemp(prefix="fm-b15r9-j-"), "a.part")
        with self.assertRaises(OSError):
            engine.safe_move(p, dst, expect=(st.st_size, st.st_mtime, "another file ID"))
        self.assertTrue(os.path.exists(p))

    def test_a_link_is_never_moved_or_followed(self):
        target = _file()
        link = os.path.join(tempfile.mkdtemp(prefix="fm-b15r9-l-"), "link.mkv")
        try:
            os.symlink(target, link)
        except OSError:
            self.skipTest("this account can't make links")
        with self.assertRaises(OSError):
            engine.safe_move(link, os.path.join(tempfile.mkdtemp(), "q.mkv"))
        self.assertTrue(os.path.exists(target))
        self.assertFalse(winfile.delete_if_same(link, tuple(os.stat(target))[1:2] and
                                                (os.stat(target).st_dev, os.stat(target).st_ino, os.stat(target).st_size)))
        self.assertTrue(os.path.exists(target))

    def test_a_move_across_drives_keeps_extra_data_streams(self):
        src = _file()
        with open(src + ":Zone.Identifier", "w") as fh:
            fh.write("[ZoneTransfer]\nZoneId=3\n")
        dst = os.path.join(tempfile.mkdtemp(prefix="fm-b15r9-x-"), "q.mkv")

        def not_same_drive(self, dest, replace=False):
            raise OSError(17, "not the same device")
        with mock.patch.object(winfile.Handle, "rename", not_same_drive):
            engine.safe_move(src, dst)
        self.assertFalse(os.path.exists(src))
        with open(dst + ":Zone.Identifier") as fh:
            self.assertIn("ZoneId=3", fh.read())


class TestLastChecks(unittest.TestCase):
    def test_an_original_path_is_free_only_when_certainly_empty(self):
        d = tempfile.mkdtemp(prefix="fm-b15r9-p-")
        self.assertEqual(engine._path_not_free(os.path.join(d, "none.mkv")), "")
        self.assertIn("appeared", engine._path_not_free(_file(d=d)))
        with mock.patch.object(engine.os, "stat", side_effect=PermissionError(13, "denied")):
            self.assertIn("couldn't be checked", engine._path_not_free(os.path.join(d, "x.mkv")))

    def test_deleting_is_journaled_before_the_last_checks(self):
        src = open(os.path.join(ROOT, "src", "framemedic", "engine.py"), encoding="utf-8").read()
        i = src.index("def replace_one(")
        self.assertLess(src.index('set_stage("deleting")', i), src.index("_path_not_free(f[\"path\"])", i))
        self.assertLess(src.index("_path_not_free(f[\"path\"])", i), src.index("arr.delete_file(m[\"file_id\"])", i))


class TestDownloadsHeldThroughUse(_Home):
    def test_a_download_changed_after_its_check_isnt_used(self):
        setup = _file("FrameMedic-Setup.exe", b"the checked installer")
        with mock.patch.object(updater, "_verified", {setup: hashlib.sha256(b"something else").hexdigest()}), \
                mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_exe_kind", return_value="setup"):
            with self.assertRaises(updater.UpdateError):
                with updater.held(setup, "setup"):
                    pass

    def test_the_portable_swap_uses_the_published_digest(self):
        new, cur = _file("download.exe", b"new"), _file("FrameMedic.exe", b"old")
        with mock.patch.object(updater, "_verified", {}):              # never checked at download
            with self.assertRaises(updater.UpdateError):
                updater._apply(new, cur, updater._sha256_of(cur))
        with open(cur, "rb") as fh:
            self.assertEqual(fh.read(), b"old")

    def test_going_back_changes_nothing_when_the_download_fails_its_checks(self):
        from framemedic.gui import dialog_update  # noqa: F401  (Qt app comes from the test environment)
        s = settings.load()
        s["mode"] = "replace"
        settings.save(s)
        src = open(os.path.join(ROOT, "src", "framemedic", "gui", "dialog_update.py"), encoding="utf-8").read()
        i = src.index("    def _install_locked(self):")
        self.assertLess(src.index("updater.held(self.new_exe", i), src.index("clear_old_names", i))
        self.assertIn("undo()", src[i:])


class TestDriveFailures(_Home):
    def test_a_hardware_error_is_failing_and_unknown_health_isnt_healthy(self):
        disks = [{"DeviceId": 1, "SerialNumber": "S1", "HealthStatus": "Unknown", "OperationalStatus": "Device Hardware Error"},
                 {"DeviceId": 2, "SerialNumber": "S2", "HealthStatus": "Unknown"}]
        with mock.patch.object(smart, "_ps_json", side_effect=[disks, []]):
            self.assertEqual([d["status"] for d in smart._windows_disks()], ["failing", "unknown"])

    def test_no_automatic_deletion_while_a_drive_reports_failing(self):
        ctx = mock.Mock(cfg={"smart": {"enabled": True, "pause_replacements_if_failing": True}},
                        fresh_disks=[{"status": "failing", "disk": "Disk 1", "model": "M"}])
        self.assertTrue(engine._failing_drive(self.con, ctx))
        src = open(os.path.join(ROOT, "src", "framemedic", "engine.py"), encoding="utf-8").read()
        i = src.index("def follow_up_actions(")
        self.assertLess(src.index("_failing_drive(con, ctx)", i), src.index("cutoff = now() - 86400", i))


class TestSetupOwnership(unittest.TestCase):
    def test_setup_replaces_restarts_or_runs_only_the_exe_it_installed(self):
        iss = open(os.path.join(ROOT, "installer", "FrameMedic.iss"), encoding="utf-8").read()
        self.assertIn("function ExeIsOurs(Exe: String): Boolean;", iss)
        i = iss.index("function PrepareToInstall")
        self.assertLess(iss.index("if not ExeIsOurs(Dest) then", i), iss.index("{param:ALLOWOLDER|0}", i))
        self.assertIn("if ExeIsOurs(ExpandConstant('{app}\\FrameMedic.exe')) then", iss)
        self.assertIn("RegWriteStringValue(HKA, '{#AppKey}', 'ExeSha256'", iss)


class TestWhatsWrittenOut(_Home):
    def test_every_part_of_an_address_counts(self):
        self.assertIn("documentaries", clients.url_secrets("https://proxy.example/documentaries/"))
        self.assertNotIn("sonarr", clients.url_secrets("https://proxy.example/sonarr/"))
        arr = clients.Arr("sonarr", "https://proxy.example/documentaries", "k" * 32)
        with mock.patch.object(arr, "call", return_value=[{"path": r"V:\documentaries"}, {"path": r"V:\TV"}]):
            self.assertEqual(arr.root_folders(), [{"path": r"V:\TV"}])

    def test_plexs_version_is_screened(self):
        plex = clients.Plex("http://127.0.0.1:32400", "t")
        with mock.patch.object(plex, "get", return_value={"version": "1.40.0-abcdef12"}), \
                mock.patch.object(clients, "shares_saved_key", return_value=True):
            self.assertEqual(plex.identity()["version"], "")

    def test_a_release_name_with_a_user_and_password_isnt_shown(self):
        self.assertEqual(clients.release_title("Show.S01E01 user:DemoCredential@proxy.invalid"), "")
        self.assertEqual(clients.release_title(12), "")

    def test_old_arrival_paths_are_repaired(self):
        canon = r"D:\TV\Show\Show - S01E01.mkv"
        self.con.execute("INSERT INTO files(pkey, path) VALUES(?,?)", (key_of(canon), canon))
        self.con.execute("INSERT INTO actions(pkey, path, new_path, status, created, updated) VALUES(?,?,?,?,?,?)",
                         ("a", r"D:\old1.mkv", r"D:\TV\Show\tok3n\..\Show - S01E01.mkv".replace("\\Show\\tok3n", "\\tok3n"),
                          "replaced", 1, 1))
        self.con.execute("INSERT INTO actions(pkey, path, new_path, status, created, updated) VALUES(?,?,?,?,?,?)",
                         ("b", r"D:\old2.mkv", r"D:\TV\x\..\nowhere.mkv", "verified", 1, 1))
        self.con.execute("PRAGMA user_version=15")
        self.con.commit()
        self.con.close()
        self.con = store.connect()
        rows = {r["pkey"]: r for r in self.con.execute("SELECT pkey, new_path, status FROM actions")}
        self.assertNotIn("..", rows["a"]["new_path"] or "")
        self.assertIsNone(rows["b"]["new_path"])
        self.assertEqual(rows["b"]["status"], "pending")

    def test_old_notes_beside_quarantined_files_get_your_own_names(self):
        q = _file("orig.mkv")
        note = json.dumps({"original_path": r"D:\TV\Show - S01E01.mkv", "label": "a server's title"}, indent=2).encode()
        with open(q + ".json", "wb") as fh:
            fh.write(note)
        self.con.execute("INSERT INTO actions(pkey, path, quarantine_path, note_hash, status, created, updated) "
                         "VALUES(?,?,?,?,?,?,?)", ("k", r"D:\TV\Show - S01E01.mkv", q,
                                                   hashlib.sha256(note).hexdigest(), "held", 1, 1))
        self.con.commit()
        self.assertEqual(engine.repair_notes(self.con), 1)
        with open(q + ".json", "rb") as fh:
            data = fh.read()
        self.assertEqual(json.loads(data)["label"], "Show - S01E01")
        self.assertEqual(self.con.execute("SELECT note_hash FROM actions").fetchone()[0], hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    unittest.main()

"""0.3.0-beta.15, after its second review (in three parts: file safety; updates and programs; what's written out).

Reads bound to the held file; a replacement moves only the file that was checked; restore and junk move only what
was chosen; Ready to delete asks Sonarr/Radarr again; IDs must belong together; a drive failure is never hidden;
installer updates checked like portable ones; release versions and file names; Explorer by full path; no key in
an ID or an error; exports remove every cookie, need the saved keys, leave out older lines and never replace a file."""
import datetime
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

from framemedic import clients, diagnostics, engine, settings, smart, store, updater  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402

_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r2-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestFileSafety(_Rules):
    def test_reads_are_bound_to_the_held_file(self):
        with mock.patch.object(engine, "_held_path", return_value="X:\\a.mkv"), \
                mock.patch.object(engine, "_final_path_known", return_value=False), \
                mock.patch.object(engine, "_same_file", return_value=False):
            self.assertIsNone(engine._bound_path(object(), "X:\\a.mkv"))
        with mock.patch.object(engine, "_hold_unchanged", return_value=1), mock.patch.object(engine, "_release"), \
                mock.patch.object(engine, "_bound_path", return_value=self.files[0]), \
                mock.patch.object(engine, "_final_path_known", return_value=False), \
                mock.patch.object(engine, "_same_file", side_effect=[False]), \
                mock.patch.object(engine.checks, "deep_check", return_value={"status": "ok", "detail": ""}):
            self.assertIsNone(engine._deep_check_of_this_file({}, self.files[0], 0, {}, False)["qid"])

    def test_the_move_is_of_the_file_that_was_checked(self):
        self.confirm(CORRUPT)
        f = self.con.execute("SELECT * FROM files WHERE pkey=?", (key_of(self.files[0]),)).fetchone()
        m = self.arr.match(self.files[0])

        def meanwhile(*a):                                   # a good file takes its place during the lookup
            with open(self.files[0], "r+b") as fh:
                fh.write(b"GOODGOOD")
            return "legacy"
        self.arr.find_grab = meanwhile
        out = engine.replace_one(self.con, self.ctx, self.arr, f, m, "c1", "x", "c1:100", 1, "2026-12-11")
        self.assertEqual(out["outcome"], "skipped")
        self.assertTrue(out.get("not_attempted"))                       # no record, no attempt counted
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertTrue(os.path.exists(self.files[0]))
        self.assertEqual([w for w in self.arr.writes if w[0] == "delete"], [])

    def test_restore_moves_only_the_file_put_in_quarantine(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        with open(a["quarantine_path"], "wb") as fh:
            fh.write(b"someone else's file")
        with self.assertRaises(ValueError):
            engine.restore_action(self.con, self.ctx, a["id"])
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_junk_moves_only_the_listed_plain_file(self):
        d = tempfile.mkdtemp(prefix="fm-b15r2-j-")
        p = os.path.join(d, "x.nfo")
        os.makedirs(p)                                       # a folder took the listed file's name
        with self.assertRaises(OSError):
            engine.quarantine_junk(self.ctx.cfg, p, (5, 1.0))
        q = os.path.join(d, "y.nfo")
        with open(q, "wb") as fh:
            fh.write(b"12345678")
        with self.assertRaises(OSError):
            engine.quarantine_junk(self.ctx.cfg, q, (5, os.stat(q).st_mtime))   # not the size that was listed
        self.assertTrue(os.path.exists(q))

    def test_ready_to_delete_asks_sonarr_radarr_again(self):
        a = {"item_ids": "[1]", "item_key": "c1:1", "stage": "", "imported": None, "status": "verified",
             "new_path": self.files[1], "service": "c1"}
        with mock.patch.object(engine, "_replacement_still_fine", return_value=(True, "")), \
                mock.patch.object(engine, "_still_its_file", return_value=False):
            self.assertEqual(engine.deletion_risk(self.con, a), "")
            self.assertIn("couldn't confirm", engine.deletion_risk(self.con, a, self.ctx))


class TestIdsBelongTogether(unittest.TestCase):
    def test_sonarr_episodes_and_files_of_another_series_are_refused(self):
        arr = clients.Arr("sonarr", "http://h:8989", "k" * 32)

        def call(method, path, *a, **k):
            if path.startswith("/episode/"):
                return {"id": int(path.rsplit("/", 1)[1]), "seriesId": 2, "hasFile": True, "episodeFileId": 7}
            return {"id": 7, "seriesId": 1, "path": r"D:\TV\x.mkv"}
        arr.call = call
        self.assertIsNone(arr.current_file(1, [5]))          # the episode belongs to series 2
        with self.assertRaises(clients.ApiError):
            arr._checked_match({"parent_id": 1, "file_id": 2, "item_ids": [2 ** 40]})
        keyish = clients.Arr("radarr", "http://h:7878", "1234567812345678")
        with self.assertRaises(clients.ApiError):
            keyish._checked_match({"parent_id": 12345678, "file_id": 2, "item_ids": [1]})


class TestADriveFailureIsNeverHidden(unittest.TestCase):
    def test_either_sources_failure_counts(self):
        win = [{"disk": "Disk 1", "serial": "S1", "status": "failing", "detail": "Unhealthy"}]
        sc = [{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "detail": "fine"}]
        with mock.patch.object(smart, "_windows_disks", return_value=win), \
                mock.patch.object(smart, "_smartctl_disks", return_value=sc):
            self.assertEqual(smart.scan("C:\\smartctl.exe")[0]["status"], "failing")
        with mock.patch.object(smart, "_windows_disks", return_value=win), \
                mock.patch.object(smart, "_smartctl_disks", side_effect=FileNotFoundError("gone")):
            self.assertEqual(smart.scan("C:\\smartctl.exe")[0]["status"], "failing")


class TestUpdates(_Home):
    def test_installer_updates_are_checked_like_portable_ones(self):
        setup = os.path.join(tempfile.mkdtemp(prefix="fm-b15r2-s-"), "FrameMedic-Setup.exe")
        open(setup, "wb").close()
        with mock.patch.object(updater, "ensure_verified"), \
                mock.patch.object(updater, "current_exe", return_value="C:\\Apps\\FrameMedic.exe"), \
                mock.patch.object(updater, "_exe_kind", return_value="setup"), \
                mock.patch.object(updater.subprocess, "Popen") as popen:
            for installed, candidate, kw in (("9.9.9", "99.0.0", {}),                     # another update ran
                                             (updater.__version__, "99.0.1", {"new_version": "99.0.0"}),
                                             (updater.__version__, updater.__version__, {}),
                                             (updater.__version__, "0.0.1", {})):
                ver = mock.patch.object(updater, "_installed_version",
                                        side_effect=lambda p, i=installed, c=candidate: c if p == setup else i)
                with ver, self.assertRaises(updater.UpdateError):
                    updater.run_setup(setup, **kw)
            with mock.patch.object(updater, "_installed_version",
                                   side_effect=lambda p: updater.__version__):
                updater.run_setup(setup, allow_same=True)              # moving from portable to installed
        popen.assert_called_once()

    def test_a_release_version_is_a_version(self):
        base = {"assets": [{"name": n, "browser_download_url": updater.asset_url("v0.3.0-beta.16", n)}
                           for n in (updater.PORTABLE_NAME, updater.PORTABLE_NAME + ".sha256")]}
        for bad in ("v1.2.3\\..\\..\\x", "v1.2", "1.2.3; rm", "v1.2.3-beta.1/x"):
            with self.assertRaises(updater.UpdateError):
                updater.parse_release({**base, "tag_name": bad})
        self.assertEqual(updater.parse_release({**base, "tag_name": "v0.3.0-beta.16"})["version"], "0.3.0-beta.16")

    def test_save_to_downloads_only_for_a_checked_copy_and_explorer_by_full_path(self):
        from framemedic.gui import dialog_update, shell
        src = open(dialog_update.__file__, encoding="utf-8").read()
        self.assertIn("isinstance(e, updater.PublishError)", src)
        self.assertIn("updater.held(self.new_exe", src[src.index("def save_to_downloads"):])
        if os.name == "nt":
            self.assertTrue(os.path.isabs(shell._explorer()))


class TestWhatIsWrittenOut(_Home):
    def test_a_malformed_answer_is_never_quoted(self):
        import http.client
        with mock.patch.object(clients._opener, "open",
                               side_effect=http.client.BadStatusLine("X-Plex-Token: abcdefghij0123456789")):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "http://h/library/sections", {})
        self.assertNotIn("abcdefghij", str(cm.exception))
        self.assertIsNone(engine._number("kkkkkkkkkkkkkkkk"))
        self.assertEqual(engine._number(45), 45.0)

    def test_every_cookie_value(self):
        out = clients.scrub_credentials("Cookie: session=abc123secret; other=def456secret")
        self.assertNotIn("abc123secret", out)
        self.assertNotIn("def456secret", out)

    def test_exports_need_the_saved_keys_and_leave_out_older_versions_logs(self):
        from framemedic import paths
        os.makedirs(paths.log_dir(), exist_ok=True)
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(os.path.join(paths.log_dir(), "framemedic.log"), "w", encoding="utf-8") as f:
            f.write(f"{now} INFO a line an earlier version wrote\n")       # its own file: never exported
        with open(os.path.join(paths.log_dir(), "activity.log"), "w", encoding="utf-8") as f:
            f.write(f"{now} INFO a line from this version\n")
        out = tempfile.mkdtemp(prefix="fm-b15r2-e-")
        with mock.patch("framemedic.credstore.every_key_strict", side_effect=OSError("vault unavailable")):
            s = settings.load()
            s["plex"]["enabled"] = True
            settings.save(s)
            with self.assertRaises(diagnostics.ExportError):
                diagnostics.export(out)
        self.assertEqual(os.listdir(out), [])                       # nothing written, nothing left behind
        p = diagnostics.export(out)
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            log = z.read("logs/activity.log").decode("utf-8")
        self.assertIn("a line from this version", log)
        self.assertNotIn("logs/framemedic.log", names)

    def test_the_export_never_replaces_a_file(self):
        out = tempfile.mkdtemp(prefix="fm-b15r2-n-")
        target = os.path.join(out, "FrameMedic-logs-x-deidentified.zip")
        with mock.patch.object(diagnostics, "free_path", return_value=target):
            real_rename = os.rename

            def someone_else_first(a, b):
                if b == target and not os.path.exists(target):
                    with open(target, "wb") as f:            # another file takes the name just before
                        f.write(b"theirs")
                return real_rename(a, b)
            with mock.patch.object(diagnostics.os, "rename", side_effect=someone_else_first):
                p = diagnostics.export(out)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"theirs")
        self.assertTrue(p.endswith("(2).zip"))
        self.assertEqual(sorted(os.listdir(out)), sorted(["FrameMedic-logs-x-deidentified.zip", os.path.basename(p)]))



_FAKE_VERIFIED = None


def setUpModule():
    """Hand-made download stand-ins count as checked as they are."""
    global _FAKE_VERIFIED
    _FAKE_VERIFIED = _testenv.checked_downloads()
    _FAKE_VERIFIED.start()


def tearDownModule():
    _FAKE_VERIFIED.stop()


if __name__ == "__main__":
    unittest.main()

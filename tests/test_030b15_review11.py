"""0.3.0-beta.15, ninth review round (blockers are only what this beta introduced or made worse).

Every path Radarr's two answers give for a file must agree; a Linux server's path is mapped by its own rules (a
backslash is part of a name there); an arrival keeps the path as Sonarr/Radarr named it and is confirmed by that
exact path; a malformed optional drive field never hides a failure counter; Save to Downloads writes a file of
its own and never deletes another; saving an older portable version changes nothing here; Setup never starts a
FrameMedic it refused to replace; the export's settings list is screened for keys; a stored arrival path is
screened against short sign-in values too."""
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from PySide6.QtWidgets import QApplication  # noqa: E402

from framemedic import clients, credstore, diagnostics, engine, settings, smart, updater  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_KEEP = []


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r11-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestRadarrAnswersMustAgree(unittest.TestCase):
    def _arr(self, movie, rec):
        arr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        replies = {"/movie/1": movie, "/moviefile/4": rec}
        return arr, mock.patch.object(arr, "call", side_effect=lambda m, p, *a, **k: replies.get(p))

    def test_a_record_path_and_its_own_relative_path_must_agree(self):
        movie = {"id": 1, "hasFile": True, "path": "/movies/A", "movieFile": {"id": 4}}
        arr, p = self._arr(movie, {"id": 4, "movieId": 1, "relativePath": "Actual.mkv", "path": "/movies/B/Other.mkv"})
        with p:
            self.assertIsNone(arr.current_file(1, [1]))
        arr, p = self._arr(movie, {"id": 4, "movieId": 1, "relativePath": "Actual.mkv", "path": "/movies/A/Actual.mkv"})
        with p:
            self.assertEqual(arr.current_file(1, [1]), "/movies/A/Actual.mkv")


class TestLinuxPathsByTheirOwnRules(unittest.TestCase):
    def test_a_backslash_is_part_of_a_linux_name(self):
        arr = clients.Arr("radarr", "http://h:7878", "k" * 32, [("/movies", "D:\\Films")])
        self.assertEqual(arr.to_local("/\\movies/Other.mkv"), "")             # not the mapped folder
        self.assertEqual(arr.to_local("/movies/A/a.mkv"), "D:\\Films\\A\\a.mkv")
        self.assertNotEqual(arr.to_local("/Movies/a.mkv"), "D:\\Films\\a.mkv")  # another folder on Linux


class TestArrivalsAsNamed(_Home):
    def test_confirmation_needs_exactly_the_same_path(self):
        arr = mock.Mock(spec=["current_file"])
        arr.current_file.return_value = r"D:\TV\Show\other.mkv"
        ctx = mock.Mock(arrs={"c1": arr})
        a = {"service": "c1", "parent_id": 1, "item_ids": "[5]"}
        self.assertFalse(engine._still_its_file(ctx, a, r"D:\TV\Show\Other.mkv"))   # another spelling
        self.assertTrue(engine._still_its_file(ctx, a, r"D:\TV\Show\other.mkv"))

    def test_the_arrival_isnt_swapped_for_an_inventory_spelling(self):
        src = open(os.path.join(ROOT, "src", "framemedic", "engine.py"), encoding="utf-8").read()
        i = src.index("def follow_up_actions(")
        j = src.index("replacement arrived", i)
        self.assertNotIn("SELECT path FROM files WHERE pkey", src[i:j])

    def test_a_stored_arrival_path_is_screened_against_short_sign_in_values(self):
        s = settings.load()
        c = settings.new_connection("radarr", "Radarr", "https://proxy.example/q7K2x/radarr")
        s["connections"] = [c]
        settings.save(s)
        self.assertTrue(engine._shares_key(r"V:\Demo\q7K2x.mkv"))
        self.assertFalse(engine._shares_key(r"V:\Demo\Film.mkv"))


class TestDriveFailureCountersFirst(unittest.TestCase):
    def test_a_malformed_temperature_never_hides_reallocated_sectors(self):
        d = smart.classify_smartctl("/dev/sda", {"smart_status": {"passed": True}, "temperature": "hot",
                                                  "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 101}}]}})
        self.assertEqual(d["status"], "failing")


class TestSaveToDownloads(_Home):
    def test_a_failed_save_never_deletes_another_file(self):
        folder = tempfile.mkdtemp(prefix="fm-b15r11-dl-")
        src = os.path.join(tempfile.mkdtemp(prefix="fm-b15r11-s-"), "dl.exe")
        with open(src, "wb") as f:
            f.write(b"checked")

        def fail_publish(a, b):
            with open(b, "wb") as fh:          # someone puts a file at the final name, then the rename fails
                fh.write(b"theirs")
            raise OSError(5, "denied")
        with _testenv.checked_downloads(), mock.patch.object(updater, "ensure_verified"), \
                mock.patch.object(updater, "_exe_kind", return_value="app"), \
                mock.patch.object(updater, "_installed_version", return_value="99.0.0"), \
                mock.patch.object(updater.os, "rename", side_effect=fail_publish):
            with self.assertRaises(OSError):
                updater.save_verified_copy(src, "99.0.0", "app", folder=folder)
        self.assertEqual(os.listdir(folder), ["FrameMedic-99.0.0.exe"])     # theirs kept; ours removed
        with open(os.path.join(folder, "FrameMedic-99.0.0.exe"), "rb") as f:
            self.assertEqual(f.read(), b"theirs")

    def test_saving_an_older_portable_version_changes_nothing_here(self):
        from framemedic.gui import dialog_update
        app = QApplication.instance() or QApplication([])
        _KEEP.append(app)
        s = settings.load()
        s["mode"] = "replace"
        settings.save(s)
        info = {"version": "0.0.1", "tag": "v0.0.1", "notes": "", "page": "x", "size": 1}
        with mock.patch.object(updater, "current_exe", return_value=r"C:\Portable\FrameMedic-Portable.exe"), \
                mock.patch.object(updater, "install_dir", return_value=None):
            d = dialog_update.UpdateDialog(None, info, chosen=True)
        _KEEP.append(d)
        d.kind, d.new_exe = "exe", "dl.exe"
        import contextlib
        with mock.patch.object(updater, "held", return_value=contextlib.nullcontext(None)), \
                mock.patch.object(updater, "_installed_version", return_value="0.0.1"), \
                mock.patch.object(updater, "save_verified_copy", return_value=r"C:\Downloads\FrameMedic-0.0.1.exe"), \
                mock.patch.object(credstore, "clear_old_names") as clear, mock.patch.object(dialog_update, "open_path"):
            d.install()
        clear.assert_not_called()
        self.assertEqual(settings.load()["mode"], "replace")
        self.assertNotEqual(updater.load_state().get("skipped"), updater.__version__)


class TestSetupNeverStartsWhatItRefused(unittest.TestCase):
    def test_no_launch_on_refusal(self):
        iss = open(os.path.join(ROOT, "installer", "FrameMedic.iss"), encoding="utf-8").read()
        i = iss.index("function PrepareToInstall")
        j = iss.index("\nend;", iss.index("if Refuse then", i))
        self.assertNotIn("Exec", iss[i:j])


class TestExportSettingsScreened(_Home):
    def test_a_saved_key_in_a_settings_value_isnt_exported(self):
        s = settings.load()
        s["jellyfin"]["enabled"] = True
        s["checks"]["extensions"] = [".mkv", ".demo8key"]
        settings.save(s)
        credstore.set_media_key("jellyfin", "demo8key", s["jellyfin"]["url"]) if hasattr(credstore, "set_media_key") \
            else self.skipTest("no media key setter")
        out = tempfile.mkdtemp(prefix="fm-b15r11-x-")
        for deid in (True, False):
            with zipfile.ZipFile(diagnostics.export(out, deidentified=deid)) as z:
                self.assertNotIn("demo8key", z.read("settings.json").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()

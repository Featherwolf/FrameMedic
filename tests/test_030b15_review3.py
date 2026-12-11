"""0.3.0-beta.15, after its third review (parts B and C by Codex; part A by an independent Claude reviewer).

Release pages and beta status from the validated version; links opened only to this project's pages; a portable
swap only of the file that was checked; each drive probe keeps what it found; the installer's full version in its
text field and the finished files checked in the release build; titles and numbers from Sonarr/Radarr screened;
tracker sites kept as their site only and never exported; exports read only this version's log and need a
readable vault; export staging removes only its own file."""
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

from framemedic import clients, credstore, diagnostics, engine, settings, smart, updater  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r3-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestPartB(_Home):
    def test_release_page_and_beta_status_come_from_the_version(self):
        base = {"assets": [{"name": n, "browser_download_url": updater.asset_url("v0.3.0-beta.16", n)}
                           for n in (updater.PORTABLE_NAME, updater.PORTABLE_NAME + ".sha256")],
                "html_url": "file:///C:/Windows/System32/calc.exe", "prerelease": False}
        info = updater.parse_release({**base, "tag_name": "v0.3.0-beta.16"})
        self.assertTrue(info["page"].startswith(f"https://github.com/{updater.UPDATE_REPO}/releases/tag/"))
        self.assertTrue(info["prerelease"])                       # a beta, even if the release says otherwise
        self.assertFalse(updater.safe_link("file:///C:/Windows/System32/calc.exe"))
        self.assertFalse(updater.safe_link("https://example.com/x"))
        self.assertTrue(updater.safe_link(f"https://github.com/{updater.UPDATE_REPO}/releases"))
        for f in ("dialog_update.py", "dialog_versions.py"):
            src = open(os.path.join(ROOT, "src", "framemedic", "gui", f), encoding="utf-8").read()
            self.assertNotIn("setOpenExternalLinks(True)", src)

    def test_the_swap_is_only_of_the_file_that_was_checked(self):
        folder = tempfile.mkdtemp(prefix="fm-b15r3-p-")
        cur, new, newer = (os.path.join(folder, n) for n in ("FrameMedic.exe", "download.exe", "newer.exe"))
        for p, data in ((cur, b"old version"), (new, b"new version"), (newer, b"a newer version")):
            with open(p, "wb") as f:
                f.write(data)
        real = updater._hardlink

        def meanwhile(a, b):
            ok = real(a, b)
            os.replace(newer, cur)                                 # someone puts a newer copy at the path
            return ok
        ver = mock.patch.object(updater, "_installed_version",
                                side_effect=lambda p: updater.__version__ if p == cur else "99.9.9")
        with mock.patch.object(updater, "ensure_verified"), ver, mock.patch.object(updater, "_hardlink", meanwhile), \
                mock.patch.object(updater, "_exe_kind", return_value="app"):
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"a newer version")       # left as it is
        self.assertTrue(os.path.exists(new))                       # the download is kept

    def test_each_drive_probe_keeps_what_it_found(self):
        calls = []

        def run_tool(args, *a, **k):
            calls.append(args)
            if "--scan-open" in args:
                return 0, '{"devices": [{"name": "/dev/sda"}, {"name": "/dev/sdb"}]}', "", False
            if args[-1] == "/dev/sda":
                return 0, ('{"serial_number": "S1", "smart_status": {"passed": false}, "model_name": "D1"}'), "", False
            raise PermissionError("access denied")
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            got = smart._smartctl_disks("C:\\smartctl.exe")
        self.assertEqual([d["serial"] for d in got], ["S1"])        # the first disk's result is kept
        with mock.patch.object(smart, "_ps_json", side_effect=[[{"DeviceId": 1, "SerialNumber": "S9",
                                                                  "HealthStatus": "Unhealthy"}],
                                                                TimeoutError("counters timed out")]):
            self.assertEqual(smart._windows_disks()[0]["status"], "failing")

    def test_installer_version_field_and_release_build_checks(self):
        iss = open(os.path.join(ROOT, "installer", "FrameMedic.iss"), encoding="utf-8").read()
        self.assertIn("VersionInfoProductTextVersion={#AppVersion}", iss)
        self.assertNotIn("VersionInfoProductVersion=", iss)
        wf = open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8").read()
        self.assertIn("The finished files carry the tag's version", wf)
        self.assertLess(wf.index("The finished files carry the tag's version"), wf.index("- name: Checksums"))

    def test_force_reinstalls_the_same_version_and_the_manual_swap_holds_the_scan_lock(self):
        cli_src = open(os.path.join(ROOT, "src", "framemedic", "cli.py"), encoding="utf-8").read()
        self.assertEqual(cli_src.count("allow_same=bool(a.force)"), 2)
        dlg = open(os.path.join(ROOT, "src", "framemedic", "gui", "dialog_update.py"), encoding="utf-8").read()
        self.assertIn("lock = engine.RunLock()", dlg)


class TestPartC(_Home):
    def test_titles_and_numbers(self):
        arr = clients.Arr("radarr", "http://h:7878", "k" * 32)
        for bad in ("A Film https://plex.example/?X-Plex-Token=abcdefabcdef", "x" * 30, None, 12):
            self.assertEqual(arr._safe_title(bad), "(title withheld)")
        self.assertEqual(arr._safe_title("A Film: Part Two"), "A Film: Part Two")
        self.assertIsNone(engine._number(12345678901234567890123456789012))
        self.assertEqual(engine._number(95), 95.0)
        out = clients.scrub_credentials("Cookie: ***; b=secretvalue")
        self.assertNotIn("secretvalue", out)

    def test_tracker_sites_are_kept_as_their_site_and_never_exported(self):
        s = settings.load()
        s["report"]["my_sites"] = ["indexer.example/api?t=rss&r=APIKEY123&i=42", "https://tracker.example/x?passkey=9"]
        settings.save(s)
        self.assertEqual(settings.load()["report"]["my_sites"], ["https://indexer.example", "https://tracker.example"])
        out = tempfile.mkdtemp(prefix="fm-b15r3-x-")
        for deid in (True, False):
            with zipfile.ZipFile(diagnostics.export(out, deidentified=deid)) as z:
                body = z.read("settings.json").decode("utf-8")
            self.assertIn('"my_sites": 2', body)
            self.assertNotIn("indexer", body)

    def test_a_vault_that_cant_be_read_stops_the_export(self):
        fake = mock.Mock()
        fake.CredReadW.return_value = 0
        with mock.patch.object(credstore, "_memory_only", return_value=False), \
                mock.patch.object(credstore, "_adv", fake), mock.patch("ctypes.get_last_error", return_value=5):
            with self.assertRaises(credstore.VaultError):
                credstore.every_key_strict("plex")
            self.assertEqual(credstore.get_secret("plex"), "")         # the ordinary read still just finds none
        with mock.patch.object(credstore, "_memory_only", return_value=False), \
                mock.patch.object(credstore, "_adv", fake), mock.patch("ctypes.get_last_error", return_value=1168):
            self.assertEqual(credstore.every_key_strict("plex"), [])  # simply no entry: fine
        s = settings.load()
        s["plex"]["enabled"] = True
        settings.save(s)
        with mock.patch.object(credstore, "every_key_strict", side_effect=credstore.VaultError("denied")):
            with self.assertRaises(diagnostics.ExportError):
                diagnostics.export(tempfile.mkdtemp(prefix="fm-b15r3-v-"))

    def test_staging_removes_only_its_own_file(self):
        out = tempfile.mkdtemp(prefix="fm-b15r3-s-")
        theirs = os.path.join(out, "keep.txt")
        with open(theirs, "w") as f:
            f.write("yours")
        with mock.patch.object(diagnostics.zipfile.ZipFile, "writestr", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                diagnostics.export(out)
        self.assertEqual(os.listdir(out), ["keep.txt"])          # nothing of its own left, nothing else removed

    def test_the_export_kind_is_fixed_when_export_is_pressed(self):
        src = open(os.path.join(ROOT, "src", "framemedic", "gui", "dialog_export.py"), encoding="utf-8").read()
        self.assertIn("deidentified = self.deid.isChecked()", src)
        self.assertIn("diagnostics.export(deidentified=deidentified)", src)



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

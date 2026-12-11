"""0.3.0-beta.15, fourth review round (parts B and C by Codex; part A by an independent Claude reviewer).

Setup itself refuses to put an older FrameMedic over a newer one (checked in the folder it installs to, right
before it writes) unless going back was chosen in the app; each release file is downloaded only from its own
name, so the installer can never be installed as the portable app; the app and its installer are told apart
by their own version information; every drive failure reaches the brake; titles from Sonarr/Radarr are never
stored; requests are named from a fixed list of words; exports carry a short list of settings; the saved keys
are read once, strictly; and only the activity log's last 30 days are exported."""
import datetime
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, diagnostics, paths, settings, smart, store, updater  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r5-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestSetupNeverDowngradesByAccident(unittest.TestCase):
    def test_setup_checks_the_destination_before_writing(self):
        iss = _read("installer", "FrameMedic.iss")
        self.assertIn("function PrepareToInstall", iss)
        self.assertIn("GetPackedVersion(Dest, Installed)", iss)
        self.assertIn("ComparePackedVersion(Installed, Ours) > 0", iss)
        self.assertIn("{param:ALLOWOLDER|0}", iss)
        self.assertIn("SetupMutex=", iss)

    def test_going_back_is_passed_to_setup_only_when_chosen(self):
        setup = os.path.join(tempfile.mkdtemp(prefix="fm-b15r5-s-"), "FrameMedic-Setup.exe")
        open(setup, "wb").close()
        for older, want in ((True, True), (False, False)):
            with mock.patch.object(updater, "ensure_verified"), \
                    mock.patch.object(updater, "_exe_kind", return_value="setup"), \
                    mock.patch.object(updater, "current_exe", return_value=None), \
                    mock.patch.object(updater.subprocess, "Popen") as popen:
                updater.run_setup(setup, allow_older=older)
            self.assertEqual("/ALLOWOLDER=1" in popen.call_args[0][0], want)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_windows_version_numbers_order_betas_and_releases(self):
        src = _read("build.ps1")
        fn = src[src.index("function Get-NumericVersion"):src.index("function Build-Installer")]
        script = fn + "; foreach ($v in '0.3.0-beta.15','0.3.0','0.3.1-beta.1') { (Get-NumericVersion $v) -join '.' }"
        out = subprocess.run([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                           "WindowsPowerShell", "v1.0", "powershell.exe"),
                              "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=60).stdout.split()
        self.assertEqual(out, ["0.3.0.15", "0.3.0.9999", "0.3.1.1"])


class TestEachFileFromItsOwnName(_Home):
    def _rel(self, tag, portable_points_to=None):
        names = [updater.PORTABLE_NAME, updater.PORTABLE_NAME + ".sha256", updater.SETUP_NAME,
                 updater.SETUP_NAME + ".sha256"]
        assets = [{"name": n, "browser_download_url": updater.asset_url(tag, n)} for n in names]
        if portable_points_to:
            assets[0]["browser_download_url"] = updater.asset_url(tag, portable_points_to)
            assets[1]["browser_download_url"] = updater.asset_url(tag, portable_points_to + ".sha256")
        return {"tag_name": tag, "assets": assets}

    def test_the_installer_can_never_be_offered_as_the_portable_app(self):
        self.assertTrue(updater.parse_release(self._rel("v0.3.0-beta.16")))
        with self.assertRaises(updater.UpdateError):
            updater.parse_release(self._rel("v0.3.0-beta.16", portable_points_to=updater.SETUP_NAME))
        info = updater.parse_release(self._rel("v0.3.0-beta.16"))
        info["exe_url"], info["sha_url"] = info["setup_url"], info["setup_sha_url"]   # an offer saved earlier
        with self.assertRaises(updater.UpdateError):
            updater.download(info, opener=lambda u: (_ for _ in ()).throw(AssertionError("downloaded")))

    def test_the_app_and_its_installer_are_told_apart(self):
        exe = os.path.join(tempfile.mkdtemp(prefix="fm-b15r5-k-"), "download.exe")
        open(exe, "wb").close()
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_exe_kind", return_value="setup"):
            with self.assertRaises(updater.UpdateError):
                updater.apply(exe, exe, expected_sha="x")
        with mock.patch.object(updater, "ensure_verified"), mock.patch.object(updater, "_exe_kind", return_value="app"), \
                mock.patch.object(updater, "current_exe", return_value=None):
            with self.assertRaises(updater.UpdateError):
                updater.run_setup(exe)
        self.assertEqual(updater._exe_kind(exe), "")              # a file without version information is neither

    def test_force_reinstalls_the_same_version_on_the_portable_path(self):
        sentinel = RuntimeError("got past the version guard")
        with mock.patch.object(updater, "ensure_verified", side_effect=sentinel):
            with self.assertRaises(RuntimeError):
                updater.apply("x.exe", "y.exe", expected_sha="x", new_version=updater.__version__, allow_same=True)
            with self.assertRaises(updater.UpdateError):
                updater.apply("x.exe", "y.exe", expected_sha="x", new_version=updater.__version__)

    def test_a_saved_beta_offer_needs_betas_on(self):
        info = updater.parse_release(self._rel("v99.0.0-beta.1"))
        info["prerelease"] = False                                # as an earlier version saved it
        updater._save_state(latest=info)
        s = settings.load()
        s["updates"]["include_betas"] = False
        settings.save(s)
        self.assertIsNone(updater.pending_update())
        s["updates"]["auto_install"] = True
        what, _why = updater.auto_install_decision(s, info, scan_running=False, mode="report", admin=True)
        self.assertNotEqual(what, "install")

    def test_the_update_dialog_takes_the_scan_lock_before_changing_anything(self):
        src = _read("src", "framemedic", "gui", "dialog_update.py")
        i = src.index("    def install(self):")
        self.assertLess(src.index("lock.__enter__()", i), src.index("def _install_locked", i))
        self.assertLess(src.index("def _install_locked", i), src.index("clear_old_names", i))

    def test_the_release_build_checks_what_setup_installs(self):
        wf = _read(".github", "workflows", "release.yml")
        self.assertIn(".VersionInfo.ProductVersion)\".Trim()", wf)
        self.assertIn("Setup installs a different FrameMedic.exe", wf)


class TestDriveFailuresReachTheBrake(unittest.TestCase):
    def _scan(self, win, sc):
        with mock.patch.object(smart, "_windows_disks", return_value=win), \
                mock.patch.object(smart, "_smartctl_disks", return_value=sc):
            return smart.scan("C:\\smartctl.exe")

    def test_a_failure_without_a_serial_or_with_a_shared_one_is_kept(self):
        win = [{"disk": "0", "serial": "S1", "status": "ok", "detail": ""}]
        got = self._scan(win, [{"disk": "/dev/sdb", "serial": "", "status": "failing", "detail": "bad"}])
        self.assertIn("failing", [d["status"] for d in got])
        got = self._scan(win, [{"disk": "a", "serial": "S1", "status": "failing", "detail": ""},
                               {"disk": "b", "serial": "S1", "status": "ok", "detail": ""}])
        self.assertIn("failing", [d["status"] for d in got])

    def test_a_malformed_report_loses_only_its_own_disk(self):
        def run_tool(args, *a, **k):
            if "--scan-open" in args:
                return 0, '{"devices": [{"name": "/dev/sda"}, {"name": "/dev/sdb"}]}', "", False
            if args[-1] == "/dev/sda":
                return 0, '{"serial_number": "S1", "smart_status": {"passed": false}, "model_name": "D1"}', "", False
            return 0, '{"smartctl": {"messages": "not a list"}}', "", False
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            got = smart._smartctl_disks("C:\\smartctl.exe")
        self.assertEqual([(d["serial"], d["status"]) for d in got if d["status"] != "unknown"], [("S1", "failing")])


class TestWhatsWrittenOut(_Home):
    def test_a_replacement_label_is_your_own_file_name(self):
        arr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        token = "ab12CD34ef56GH78ij90"                            # another service's sign-in value as a "title"
        with mock.patch.object(arr, "_match", return_value={"parent_id": 1, "label": token, "size": 5}):
            m = arr.match(r"D:\Films\A Film (2020)\A Film (2020).mkv")
        self.assertEqual(m["label"], "A Film (2020)")
        with mock.patch.object(arr, "_match", return_value={"ambiguous": True, "label": token}):
            self.assertEqual(arr.match(r"D:\Films\A Film (2020)\x.mkv")["label"], "A Film (2020)")

    def test_labels_saved_earlier_are_replaced(self):
        con = store.connect()
        con.execute("INSERT INTO actions(pkey, path, label, status, created, updated) VALUES(?,?,?,?,?,?)",
                    ("k", r"D:\TV\Show\Show - S01E01.mkv", "a title from a server", "held", 1, 1))
        con.execute("PRAGMA user_version=13")
        con.commit()
        con.close()
        con = store.connect()
        self.assertEqual(con.execute("SELECT label FROM actions").fetchone()[0], "Show - S01E01")
        con.close()

    def test_requests_are_named_only_from_fixed_words(self):
        err = urllib.error.HTTPError("x", 500, "err", {}, None)
        with mock.patch.object(clients._opener, "open", side_effect=err):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "https://h.example/proxyAbCdEf/api/v3/episode/Gh12Ij/x", {"X-Api-Key": "k" * 32})
        msg = str(cm.exception)
        self.assertNotIn("proxyAbCdEf", msg)
        self.assertNotIn("Gh12Ij", msg)
        self.assertEqual(msg, "GET request -> HTTP 500 Internal Server Error")
        self.assertEqual(clients.op_of("/episode/Gh12Ij"), "episode")     # the caller's own word, nothing else

    def test_a_plex_library_id_must_be_a_number(self):
        plex = clients.Plex("http://127.0.0.1:32400", "t")
        asked = []

        def get(path, *a, **k):
            asked.append(path)
            return {"Directory": [{"key": "SeCrEt", "type": "movie", "Location": [{"path": r"D:\Films"}]}]}
        with mock.patch.object(plex, "get", side_effect=get):
            plex.media_problems([r"D:\Films"])
        self.assertEqual(asked, ["/library/sections"])

    def test_exports_carry_only_a_short_list_of_settings(self):
        s = settings.load()
        c = settings.new_connection("sonarr", "Bob's Sonarr", "https://proxy.example/?accessKey=SeCrEtAcCeSs")
        c["libraries"] = [{"path": r"D:\Private Shows", "local": "", "enabled": True}]
        s["connections"] = [c]
        s["jellyfin"]["paths"] = [{"remote": "/tok3nV4lueXyZ", "local": r"D:\Films"}]
        s["folders"] = [{"path": r"D:\Home Videos", "enabled": True}]
        settings.save(s)
        out = tempfile.mkdtemp(prefix="fm-b15r5-x-")
        for deid in (True, False):
            with zipfile.ZipFile(diagnostics.export(out, deidentified=deid)) as z:
                body = z.read("settings.json").decode("utf-8")
            for secret in ("SeCrEtAcCeSs", "tok3nV4lueXyZ", "Private Shows", "Home Videos", "Bob", c["id"]):
                self.assertNotIn(secret, body)
            j = json.loads(body)
            self.assertEqual(j["connections"][0]["url"], "set")
            self.assertEqual(j["connections"][0]["libraries"], 1)

    def test_only_the_last_30_days_of_the_activity_log(self):
        os.makedirs(paths.log_dir(), exist_ok=True)
        old = (datetime.datetime.now() - datetime.timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S")
        new = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(os.path.join(paths.log_dir(), "activity.log"), "w", encoding="utf-8") as f:
            f.write(f"{old} INFO an old entry\n  and its second line\n{new} INFO a recent entry\n")
        with zipfile.ZipFile(diagnostics.export(tempfile.mkdtemp(prefix="fm-b15r5-l-"))) as z:
            log = z.read("logs/activity.log").decode("utf-8")
        self.assertNotIn("old entry", log)
        self.assertNotIn("second line", log)
        self.assertIn("a recent entry", log)

    def test_a_failure_right_after_creating_the_zip_leaves_nothing(self):
        out = tempfile.mkdtemp(prefix="fm-b15r5-z-")
        with mock.patch.object(diagnostics.zipfile, "ZipFile", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                diagnostics.export(out)
        self.assertEqual(os.listdir(out), [])

    def test_tracker_sites_are_saved_as_their_site(self):
        s = settings.load()
        s["report"]["my_sites"] = ["tracker.example/rss?passkey=0123456789abcdef"]
        settings.save(s)
        with open(paths.settings_file(), encoding="utf-8") as f:
            self.assertNotIn("passkey", f.read())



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

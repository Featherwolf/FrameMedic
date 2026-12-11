"""Export logs: de-identified by default, keys always removed, never over a file."""
import json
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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import diagnostics, settings, store  # noqa: E402
from framemedic.diagnostics import Deidentifier  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
LIB = r"M:\TV Shows\Secret Show (2019)\Season 1\Secret Show - S01E02 - Pilot.mkv"


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-exp-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestDeidentifier(unittest.TestCase):
    def d(self, **kw):
        base = dict(known_paths=[LIB, r"N:\Films\Private Film (2001)\Private Film.mkv", "/tv/Secret Show (2019)"],
                    names=["Secret Show - S01E02", "My Sonarr Box"], hosts=["nas.home.example"],
                    sites=["tracker.example"], secrets=[KEY], user="jdoe", computer="DESKTOP-JD")
        base.update(kw)
        return Deidentifier(**base)

    def test_a_known_path_keeps_the_message(self):
        d = self.d()
        out = d.line(f"CORRUPT [deep] {LIB}: 165 decode errors")
        self.assertNotIn("Secret", out)
        self.assertNotIn("Pilot", out)
        self.assertIn(r"M:\TV Shows\<folder 1>\Season 1\<file 1>.mkv: 165 decode errors", out)
        self.assertEqual(d.line(LIB), d.line(LIB))                         # the same placeholder every time

    def test_an_unknown_path_is_replaced_to_its_end(self):
        d = self.d()
        out = d.line(r"moved D:\Downloads\Someone Else (2020)\Someone.Else.2020.1080p.mkv -> Q:\x\y.mkv; ok")
        self.assertNotIn("Someone", out)
        self.assertIn(r"D:\Downloads\<folder", out)
        self.assertIn(".mkv -> Q:\\", out)                                 # the message between paths stays
        self.assertTrue(out.endswith("; ok"))
        out = d.line(r"can't read E:\Weird Folder\no extension here")
        self.assertNotIn("Weird", out)
        self.assertNotIn("extension", out)

    def test_unc_posix_urls_ips_emails_and_names(self):
        d = self.d()
        out = d.line(r"share \\nas.home.example\Media\Private Film (2001)\x.mkv unreachable")
        self.assertNotIn("nas.home", out)
        self.assertNotIn("Private", out)
        self.assertIn("unreachable", out)
        out = d.line("Sonarr says /tv/Secret Show (2019)/Season 1/a.mkv: not found")
        self.assertNotIn("Secret", out)
        self.assertIn(": not found", out)
        out = d.line(f"GET http://nas.home.example:8989/api/v3/series?apikey={KEY} failed; 172.16.5.20 and "
                     "fe80::1ff:fe23:4567:890a; mail jdoe@example.com at 10:11:27")
        for leak in ("nas.home", KEY, "172.16", "fe80", "jdoe@", "/api/v3"):
            self.assertNotIn(leak, out)
        self.assertNotIn(":8989", out)                                    # nor the port
        self.assertIn("10:11:27", out)                                      # a time is not an address
        out = d.line("My Sonarr Box: report it on tracker.example; user jdoe on DESKTOP-JD; Sonarr ok")
        for leak in ("My Sonarr Box", "tracker.example", "jdoe", "DESKTOP-JD"):
            self.assertNotIn(leak, out)
        self.assertIn("Sonarr ok", out)                                     # app names stay

    def test_a_known_file_name_without_its_folder(self):
        d = self.d()
        out = d.line("Input #0, matroska,webm, from 'Secret Show - S01E02 - Pilot.mkv': bad")
        self.assertNotIn("Secret", out)
        self.assertIn("from '<file 1>.mkv': bad", out)
        self.assertEqual(d.line(LIB).count("<file 1>"), 1)                 # the same placeholder as in its path

    def test_keys_are_removed_in_both_kinds(self):
        d = self.d()
        for text in (f"key {KEY} here", f"X-Api-Key: abc123secretvalue", "token=Zz9yXx8wWv7 more",
                     "passkey=p4ssk3yv4lu3&x=1"):
            for out in (d.line(text), d.secrets_only(text)):
                self.assertNotIn(KEY, out)
                self.assertNotIn("abc123secretvalue", out)
                self.assertNotIn("Zz9yXx8wWv7", out)
                self.assertNotIn("p4ssk3yv4lu3", out)
        self.assertIn(LIB, d.secrets_only(f"{LIB}: ok"))                   # complete keeps the names

    def test_generic_and_tool_names_stay(self):
        d = self.d()
        out = d.line(r"ffmpeg: C:\Users\jdoe\bin\ffmpeg.exe; M:\TV Shows\Specials\x.mkv; Season 02")
        self.assertIn(r"C:\Users\<user>\bin\ffmpeg.exe", out)
        self.assertIn(r"M:\TV Shows\Specials", out)
        self.assertIn("Season 02", out)

    def test_settings_values(self):
        d = self.d()
        v = d.value({"url": "http://nas.home.example:7878", "api_key": "s3cr3t-value",
                     "libraries": [{"path": r"N:\Films"}], "n": 3})
        self.assertEqual(v["api_key"], "***")
        self.assertNotIn("nas.home", v["url"])
        self.assertEqual(v["libraries"][0]["path"], r"N:\Films")
        self.assertEqual(v["n"], 3)


class TestExport(_Home):
    def _setup(self):
        s = settings.load()
        c = settings.new_connection("sonarr")
        c.update(name="My Sonarr Box", url="http://nas.home.example:8989",
                 libraries=[{"path": r"M:\TV Shows", "local": "", "enabled": True}])
        s["connections"] = [c]
        settings.save(s)
        from framemedic import credstore
        credstore.set_connection_key(c["id"], KEY, c["url"])
        con = store.connect()
        con.execute("INSERT INTO files(pkey, path, verdict) VALUES(?,?,?)", (store.key_of(LIB), LIB, "corrupt"))
        con.commit()
        con.close()
        from framemedic import paths
        os.makedirs(paths.log_dir(), exist_ok=True)
        os.makedirs(paths.sub("state"), exist_ok=True)
        with open(os.path.join(paths.sub("state"), "logs_clean_since"), "w", encoding="utf-8") as f:
            f.write("0")                                         # these test log lines count as this version's
        with open(os.path.join(paths.log_dir(), "framemedic.log"), "w", encoding="utf-8") as f:
            f.write(f"2026-12-11 10:00:00 WARNING CORRUPT [deep] {LIB}: no frames\n"
                    f"2026-12-11 10:00:01 INFO asked http://nas.home.example:8989/api?apikey={KEY}\n")

    def _read(self, path):
        with zipfile.ZipFile(path) as z:
            return {n: z.read(n).decode("utf-8") for n in z.namelist()}

    def test_deidentified_zip(self):
        self._setup()
        out = tempfile.mkdtemp(prefix="fm-exp-out-")
        with mock.patch("framemedic.proc.tool_report", return_value={}):
            p = diagnostics.export(out)
        self.assertTrue(p.endswith("-deidentified.zip"))
        files = self._read(p)
        self.assertEqual(set(files), {"README.txt", "summary.txt", "settings.json", "logs/framemedic.log"})
        everything = "\n".join(files.values())
        for leak in ("Secret Show", "Pilot", "nas.home", "My Sonarr Box", KEY):
            self.assertNotIn(leak, everything)
        self.assertIn("no frames", files["logs/framemedic.log"])
        self.assertIn("corrupt: 1", files["summary.txt"])
        json.loads(files["settings.json"])

    def test_complete_zip_keeps_names_but_never_keys(self):
        self._setup()
        out = tempfile.mkdtemp(prefix="fm-exp-out-")
        with mock.patch("framemedic.proc.tool_report", return_value={}):
            p = diagnostics.export(out, deidentified=False)
        files = self._read(p)
        everything = "\n".join(files.values())
        self.assertIn("Secret Show", everything)
        self.assertNotIn(KEY, everything)

    def test_never_over_a_file(self):
        self._setup()
        out = tempfile.mkdtemp(prefix="fm-exp-out-")
        with mock.patch("framemedic.proc.tool_report", return_value={}), \
                mock.patch.object(diagnostics, "free_path",
                                  return_value=os.path.join(out, "FrameMedic-logs-x-deidentified.zip")):
            with open(os.path.join(out, "FrameMedic-logs-x-deidentified.zip"), "wb") as f:
                f.write(b"yours")
            p = diagnostics.export(out)
        self.assertTrue(p.endswith("FrameMedic-logs-x-deidentified (2).zip"))
        with open(os.path.join(out, "FrameMedic-logs-x-deidentified.zip"), "rb") as f:
            self.assertEqual(f.read(), b"yours")

    def test_command_line(self):
        self._setup()
        out = tempfile.mkdtemp(prefix="fm-exp-out-")
        from framemedic import cli
        with mock.patch("framemedic.proc.tool_report", return_value={}), mock.patch("builtins.print"):
            rc = cli.main(["export-logs", "--out", out])
        self.assertEqual(rc or 0, 0)
        self.assertEqual(len([n for n in os.listdir(out) if n.endswith("-deidentified.zip")]), 1)


class TestDialog(_Home):
    def test_export_from_the_activity_log(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from framemedic.gui import dialog_export
        d = dialog_export.ExportLogsDialog()
        self.assertTrue(d.deid.isChecked())                                # de-identified unless you choose
        d.full.setChecked(True)
        got = {}

        def sync_job(owner, fn, *a, on_done=None, **k):
            r = fn()
            if on_done:
                on_done(r)
            return object()                                  # a job (None would mean one is already running)
        with mock.patch("framemedic.gui.worker.run_job", sync_job), \
                mock.patch.object(dialog_export.ExportLogsDialog, "_saved", lambda self, p: got.setdefault("p", p)), \
                mock.patch.object(diagnostics, "export", side_effect=lambda deidentified: f"x-{deidentified}.zip"):
            d.export()
        self.assertEqual(got["p"], "x-False.zip")
        del app


if __name__ == "__main__":
    unittest.main()

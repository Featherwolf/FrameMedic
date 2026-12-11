"""Unit tests for the parts that don't need ffmpeg, a network or a GUI.

    python -m unittest discover -s tests
"""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="mh-test-")

from framemedic import checks, clients, credstore, reports, settings, store  # noqa: E402


class TestChecks(unittest.TestCase):
    def test_fps(self):
        self.assertAlmostEqual(checks.parse_fps({"avg_frame_rate": "24000/1001"}), 23.976, places=2)
        self.assertIsNone(checks.parse_fps({"avg_frame_rate": "0/0", "r_frame_rate": "0/0"}))
        self.assertEqual(checks.parse_fps({"avg_frame_rate": "90000/1", "r_frame_rate": "25/1"}), 25.0)

    def test_stream_duration(self):
        self.assertEqual(checks.stream_duration({"duration": "12.5"}), 12.5)
        self.assertAlmostEqual(checks.stream_duration({"tags": {"DURATION": "00:54:58.240000000"}}), 3298.24, places=2)
        self.assertIsNone(checks.stream_duration({"duration": "N/A"}))

    def test_ffconcat_escape(self):
        self.assertEqual(checks.ffconcat_escape(r"D:\TV\Bob's Show\a b.mkv"), r"D:/TV/Bob\'s\ Show/a\ b.mkv")

    def test_count_errors(self):
        cfg = {"thresholds": {"ignore_patterns": ["Last message repeated"], "audio_errors_forgiven_per_segment": 2}}
        err = "\n".join(["[eac3 @ 0x1] exponent -1 is out-of-range", "[eac3 @ 0x1] error decoding the audio block",
                         "    Last message repeated 3 times", "[h264 @ 0x2] error while decoding MB 1 2",
                         "[eac3 @ 0x1] a third audio error"])
        kept = checks.count_errors(err, cfg)
        self.assertEqual(len(kept), 2)
        self.assertTrue(kept[0].startswith("[h264"))


class TestVerdict(unittest.TestCase):
    def v(self, **kw):
        base = {"user_override": None, "probe_status": None, "deep_status": None, "plex_flag": None}
        base.update(kw)
        return store.compute_verdict(base)

    def test_verdicts(self):
        self.assertIsNone(self.v())
        self.assertEqual(self.v(probe_status="ok"), "pending")
        self.assertEqual(self.v(probe_status="ok", deep_status="ok"), "ok")
        self.assertEqual(self.v(probe_status="corrupt"), "corrupt")
        self.assertEqual(self.v(probe_status="ok", deep_status="suspect"), "suspect")
        self.assertEqual(self.v(probe_status="ok", deep_status="ok", plex_flag="no duration"), "suspect")
        self.assertEqual(self.v(probe_status="corrupt", user_override="ignore"), "ignored")
        self.assertEqual(self.v(probe_status="ok", deep_status="ok", user_override="replace"), "corrupt")


class TestSettings(unittest.TestCase):
    def test_merge_and_roots(self):
        s = settings.load(os.path.join(os.environ["FRAMEMEDIC_HOME"], "nope.json"))
        self.assertEqual(s["mode"], "report")
        c = settings.new_connection("sonarr", url="http://example:8989")
        c["libraries"] = [{"path": "/tv", "local": r"\\nas\tv", "enabled": True},
                          {"path": r"D:\Kids", "local": "", "enabled": True},
                          {"path": r"D:\Off", "local": "", "enabled": False}]
        s["connections"] = [c]
        roots = settings.library_roots(s)
        self.assertEqual(set(roots), {os.path.normpath(r"\\nas\tv"), os.path.normpath(r"D:\Kids")})
        self.assertEqual(settings.path_maps(c), [("/tv", r"\\nas\tv")])

    def test_roundtrip(self):
        p = os.path.join(os.environ["FRAMEMEDIC_HOME"], "s.json")
        s = settings.load(p)
        s["replace"]["max_per_run"] = 9
        settings.save(s, p)
        self.assertEqual(settings.load(p)["replace"]["max_per_run"], 9)
        self.assertEqual(settings.load(p)["checks"]["deep_segments"], 5)


class TestClients(unittest.TestCase):
    def test_path_mapping(self):
        a = clients.Arr("sonarr", "http://x", "k", [("/data/tv", r"T:\TV")])
        self.assertEqual(a.to_local("/data/tv/Show/S01/e1.mkv"), os.path.join("T:\\TV", "Show", "S01", "e1.mkv"))
        self.assertEqual(a.to_local(r"C:\other\file.mkv"), r"C:\other\file.mkv")

    def test_kometa_reader(self):
        text = ("plex:   # comment\n  url: http://plex.example:32400\n  token: PLEXTOKEN\n\n"
                "sonarr:\n  url: http://sonarr.example:8989\n  token: 'SONARRKEY'\n  add_missing: false\n"
                "radarr:\n  url: http://radarr.example:7878\n")
        self.assertEqual(clients.read_kometa_section(text, "plex"), {"url": "http://plex.example:32400", "token": "PLEXTOKEN"})
        self.assertEqual(clients.read_kometa_section(text, "sonarr")["token"], "SONARRKEY")
        self.assertNotIn("token", clients.read_kometa_section(text, "radarr"))


@unittest.skipUnless(os.environ.get("FRAMEMEDIC_TEST_VAULT") == "1",
                     "writes to the real Windows Credential Manager: set FRAMEMEDIC_TEST_VAULT=1 (CI does)")
class TestCredstore(unittest.TestCase):
    def test_roundtrip(self):
        name = "unittest:roundtrip"
        try:
            credstore.set_secret(name, "s3cr\u00e9t-value")
            self.assertEqual(credstore.get_secret(name), "s3cr\u00e9t-value")
        finally:
            credstore.delete_secret(name)
        self.assertEqual(credstore.get_secret(name), "")
        self.assertEqual(credstore.mask("abcdef123456"), "\u2022" * 8 + "3456")


class TestReports(unittest.TestCase):
    def setUp(self):
        self.con = store.connect(os.path.join(os.environ["FRAMEMEDIC_HOME"], "t.db"))
        self.con.execute("DELETE FROM files")
        for i, (v, ps, ds) in enumerate((("ok", "ok", "ok"), ("corrupt", "corrupt", None), ("suspect", "ok", "suspect"))):
            self.con.execute("INSERT INTO files(pkey,path,root,size,mtime,probe_status,probe_detail,deep_status,"
                             "deep_detail,verdict) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (f"k{i}", rf"D:\Lib\f{i}.mkv", r"D:\Lib", 100, 1.0, ps, "bad" if ps == "corrupt" else "",
                              ds, "odd" if ds == "suspect" else "", v))
        self.con.commit()

    def test_summary_and_csv(self):
        s = reports.summary(self.con)
        self.assertEqual(s["files"], 3)
        self.assertEqual(s["counts"]["corrupt"], 1)
        out = os.path.join(os.environ["FRAMEMEDIC_HOME"], "f.csv")
        self.assertEqual(reports.export_csv(self.con, out, "flagged"), 2)

    def test_html(self):
        html = reports.build_html(self.con)
        self.assertIn("<svg", html)
        self.assertIn("Corrupt", html)


if __name__ == "__main__":
    unittest.main()

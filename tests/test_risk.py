"""Risk-ranked deep checks and quick-check-only runs."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("FRAMEMEDIC_HOME", tempfile.mkdtemp(prefix="fm-test-"))

from framemedic import checks, engine, reports, settings, store  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_resume import _HomeCase, fake_probe  # noqa: E402

L = os.path.join("D:", os.sep, "Lib")


def _row(con, rel, mtime=1.0, size=1_000_000, duration=1200.0, probe="ok", verdict="pending", plex=None,
         meta=None, info=None):
    p = os.path.join(L, rel)
    con.execute("INSERT INTO files(pkey,path,root,size,mtime,probe_status,duration,info,verdict,plex_flag,meta_status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (p.lower(), p, L, size, mtime, probe, duration, json.dumps(info or {}), verdict, plex, meta))
    return p.lower()


class TestRiskOrder(unittest.TestCase):
    def setUp(self):
        self.con = store.connect(os.path.join(tempfile.mkdtemp(prefix="fm-risk-"), "r.db"))

    def tearDown(self):
        self.con.close()

    def test_order_and_reasons(self):
        c = self.con
        clean_new = _row(c, r"Other\Season 1\a.mkv", mtime=900)
        clean_old = _row(c, r"Other\Season 1\b.mkv", mtime=100)
        plex = _row(c, r"Other\Season 1\c.mkv", plex="no streams")
        odd = _row(c, r"Other\Season 1\d.mkv", probe="suspect")
        short = _row(c, r"Other\Season 1\e.mkv", meta="suspect")
        _row(c, r"Show\Season 1\bad.mkv", probe="corrupt", verdict="corrupt")
        neighbour = _row(c, r"Show\Season 1\ok.mkv")
        same_show = _row(c, r"Show\Season 2\ok.mkv")
        warned = _row(c, r"Third\Season 1\w.mkv", info={"probe_warnings": ["x"]})
        c.commit()
        keys = [clean_old, warned, same_show, clean_new, neighbour, short, odd, plex]
        order = engine.risk_order(c, keys)
        self.assertEqual(order, [plex, odd, short, neighbour, warned, same_show, clean_new, clean_old])
        sc = engine.risk_scores(c, keys)
        self.assertEqual(sc[clean_new], (0, []))
        self.assertIn("corrupt_neighbour", sc[neighbour][1])
        self.assertIn("corrupt_in_show", sc[same_show][1])

    def test_the_order_is_strict_and_yours(self):
        c = self.con
        both_low = _row(c, r"Other\Season 1\x.mkv", meta="suspect", info={"probe_warnings": ["x"]})
        plex = _row(c, r"Other\Season 1\y.mkv", plex="no streams")
        c.commit()
        # default: the media-server sign outranks two lower signs together
        self.assertEqual(engine.risk_order(c, [both_low, plex]), [plex, both_low])
        # your order: short runtime first
        mine = ["runtime", "plex"]
        self.assertEqual(engine.risk_order(c, [plex, both_low], order=mine), [both_low, plex])
        self.assertEqual(engine.deep_order(mine)[:2], mine)
        self.assertEqual(sorted(engine.deep_order(mine)), sorted(engine.RISK_DEFAULT_ORDER))
        self.assertEqual(engine.deep_order(["nonsense", "plex", "plex"])[0], "plex")
        self.assertEqual(engine.deep_order(None), engine.RISK_DEFAULT_ORDER)
        w = engine.risk_weights(mine)
        self.assertGreater(w["requested"], sum(v for k, v in w.items() if k != "requested"))

    def test_movies_dont_taint_the_whole_library(self):
        c = self.con
        _row(c, r"Broken (2001)\Broken (2001).mkv", probe="corrupt", verdict="corrupt")
        fine = _row(c, r"Fine (2002)\Fine (2002).mkv")
        c.commit()
        self.assertEqual(engine.risk_scores(c, [fine])[fine], (0, []))

    def test_low_bitrate_outlier(self):
        c = self.con
        normal = [_row(c, rf"Show\Season 3\e{i}.mkv", size=900_000_000) for i in range(4)]
        tiny = _row(c, r"Show\Season 3\e9.mkv", size=150_000_000)
        c.commit()
        sc = engine.risk_scores(c, normal + [tiny])
        self.assertIn("low_bitrate", sc[tiny][1])
        self.assertTrue(all(sc[k][0] == 0 for k in normal))

    def test_summary_counts_risky_files_waiting(self):
        c = self.con
        _row(c, r"X\Season 1\a.mkv")
        _row(c, r"X\Season 1\b.mkv", probe="suspect")
        c.commit()
        self.assertEqual(reports.summary(c)["backlog"]["risky_next"], 1)


class TestQuickOnly(_HomeCase):
    def test_quick_only_probes_everything_and_stops(self):
        deep_calls = []
        checks.probe = fake_probe
        checks.deep_check = lambda *a: deep_calls.append(a) or {"status": "ok", "detail": "fake", "errors": 0}
        st = engine.run(engine.Context(settings.load()), respect_hours=False, quick_only=True)
        self.assertEqual(st.get("probed"), 12)
        self.assertTrue(st.get("quick_only"))
        self.assertEqual(deep_calls, [])
        con = store.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE probe_status IS NULL").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE deep_status IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE hash IS NOT NULL").fetchone()[0], 0)
        con.close()


if __name__ == "__main__":
    unittest.main()

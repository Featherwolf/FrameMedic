"""0.4.0 #12 Tdarr (no network: every request is a fake). Shapes checked against Tdarr 2.81's own files."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, clients, engine, settings, store  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from framemedic.util import key_of  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402

NODES = {"nodeA": {"nodeName": "numb-nandu", "nodePaused": False,
                   "workers": {"w1": {"file": "/media/tv/Show/S01E01.mkv", "idle": False, "workerType": "transcodecpu"},
                               "w2": {"file": "", "idle": True},
                               "w3": {"file": "/elsewhere/x.mkv", "idle": False}}},
         "nodeB": {"workers": "odd"}}


class TestTheClient(unittest.TestCase):

    def test_what_its_workers_have_open(self):
        t = clients.Tdarr("http://tdarr.invalid:8265", "", [("/media/tv", "T:\\TV Shows")])
        with mock.patch.object(clients, "http_json", return_value=NODES) as h:
            busy = t.busy_files()
        self.assertEqual(busy, {key_of("T:\\TV Shows\\Show\\S01E01.mkv"): "T:\\TV Shows\\Show\\S01E01.mkv"})
        method, url, headers = h.call_args[0][:3]
        self.assertEqual((method, url, headers), ("GET", "http://tdarr.invalid:8265/api/v2/get-nodes", {}))
        for odd in (None, [], {"n": None}, {"n": {"workers": [1, 2]}}):
            with mock.patch.object(clients, "http_json", return_value=odd):
                self.assertEqual(t.busy_files(), {})

    def test_paths_as_tdarr_on_windows_writes_them(self):
        t = clients.Tdarr("http://tdarr.invalid:8265")
        self.assertEqual(t.to_local("V:/TV Shows/Show/a.mkv"), "V:\\TV Shows\\Show\\a.mkv")
        self.assertEqual(t.to_server("V:\\TV Shows\\Show\\a.mkv"), "V:/TV Shows/Show/a.mkv")
        self.assertIsNone(t.to_local("relative/a.mkv"))
        m = clients.Tdarr("http://tdarr.invalid", "", [("/media", "M:\\"), ("/media/tv", "T:\\TV"),
                                                       ("/Data/Films", "F:\\Films")])
        self.assertEqual(m.to_local("/media/tv/a.mkv"), "T:\\TV\\a.mkv")              # (the longest first)
        self.assertEqual(m.to_local("/media//tv/Show/a.mkv"), "T:\\TV\\Show\\a.mkv")
        self.assertIsNone(m.to_local("/data/films/c.mkv"))                            # (Linux: case matters)
        self.assertEqual(m.to_server("T:\\TV\\Show\\a.mkv"), "/media/tv/Show/a.mkv")
        w = clients.Tdarr("http://tdarr.invalid", "", [("V:\\TV", "W:\\TV")])             # (written Windows-style)
        self.assertEqual(w.to_server("W:\\TV\\Show\\a.mkv"), "V:/TV/Show/a.mkv")
        two = clients.Tdarr("http://tdarr.invalid", "", [("/media/tv", "V:\\TV"), ("/media/movies", "M:\\Movies")])
        self.assertEqual(two.to_local("/media/tv/../movies/x.mkv"), "M:\\Movies\\x.mkv")
        self.assertEqual(clients.Tdarr("http://tdarr.invalid").to_local("V:/TV/../x.mkv"), "V:\\x.mkv")

    def test_its_key_only_in_a_header_and_only_when_set(self):
        with mock.patch.object(clients, "http_json", return_value={}) as h:
            clients.Tdarr("http://tdarr.invalid:8265", "tapi_" + "k" * 20).test()
        self.assertEqual(h.call_args[0][2], {"x-api-key": "tapi_" + "k" * 20})

    def test_the_flow_behind_a_transcoded_file(self):
        t = clients.Tdarr("http://tdarr.invalid:8265")
        docs = {("FileJSONDB", "M:/Movies/M.mkv"): {"TranscodeDecisionMaker": "Transcode success", "DB": "lib1",
                                                      "lastTranscodeDate": 1788000000000},
                ("LibrarySettingsJSONDB", "lib1"): {"flowId": "f1"},
                ("FlowsJSONDB", "f1"): {"name": "Basic HEVC Video Flow"}}

        def fake(method, url, headers, body=None, **k):
            d = body["data"]
            self.assertEqual((method, url, d["mode"]), ("POST", "http://tdarr.invalid:8265/api/v2/cruddb", "getById"))
            return docs.get((d["collection"], d["docID"]))
        with mock.patch.object(clients, "http_json", side_effect=fake):
            note = t.flow_note("M:\\Movies\\M.mkv")
            self.assertTrue(note.startswith("Tdarr transcoded it with the flow Basic HEVC Video Flow on 2026-"), note)
            docs[("FlowsJSONDB", "f1")] = {"name": "<b>x</b>"}            # (not plainly a name: not shown)
            self.assertTrue(t.flow_note("M:\\Movies\\M.mkv").startswith("Tdarr transcoded it on "))
            self.assertIsNone(t.flow_note("M:\\Movies\\M.mkv", 1788000000 + 3 * 86400))   # (changed since)
            self.assertIsNotNone(t.flow_note("M:\\Movies\\M.mkv", 1788000000 + 60))
            docs[("FileJSONDB", "M:/Movies/M.mkv")]["TranscodeDecisionMaker"] = "Not required"
            self.assertIsNone(t.flow_note("M:\\Movies\\M.mkv"))
            self.assertIsNone(t.flow_note("M:\\Movies\\other.mkv"))

    def test_errors_never_carry_the_key(self):
        t = clients.Tdarr("http://tdarr.invalid:8265", "tapi_" + "s" * 20)
        with mock.patch.object(clients, "http_json", side_effect=ApiError("GET tdarr -> tapi_" + "s" * 20, 500)):
            with self.assertRaises(ApiError) as e:
                t.busy_files()
        self.assertNotIn("s" * 20, str(e.exception))


class FakeTdarr:
    def __init__(self, busy=(), fail=False):
        self.busy, self.fail, self.calls = list(busy), fail, 0

    def busy_files(self):
        self.calls += 1
        if self.fail:
            raise ApiError("GET tdarr -> no answer (timed out)")
        return {key_of(p): p for p in self.busy}


class TestInAScan(_HomeCase):

    def test_a_file_tdarr_has_open_isn_t_checked(self):
        seen = []
        checks.probe = lambda cfg, path: (seen.append(path), fake_probe(cfg, path))[1]
        checks.deep_check = lambda *a: {"status": "ok", "detail": "", "errors": 0}
        ctx = engine.Context(settings.load())
        ctx.tdarr = FakeTdarr([self.files[0]])
        st = engine.run(ctx, respect_hours=False)
        self.assertNotIn(self.files[0], seen)
        self.assertEqual(len(seen), 11)
        self.assertGreaterEqual(st.get("tdarr_busy", 0), 1)
        con = store.connect()
        self.assertIsNone(con.execute("SELECT probe_status FROM files WHERE pkey=?", (key_of(self.files[0]),))
                          .fetchone()[0])                       # (left for when Tdarr is done)
        con.close()

    def test_a_tdarr_that_doesn_t_answer_is_asked_again_later(self):
        ctx = engine.Context(settings.load())
        ctx.tdarr = FakeTdarr(fail=True)
        self.assertEqual(engine.tdarr_busy(ctx), {})
        self.assertEqual(engine.tdarr_busy(ctx), {})
        self.assertEqual(ctx.tdarr.calls, 1)

    def test_once_tdarr_lets_go_the_file_is_checked(self):
        ctx = engine.Context(settings.load())
        ctx.tdarr = FakeTdarr([self.files[1]])
        self.assertNotIn(self.files[1], engine.poll_new_imports(ctx))        # it's working on it
        ctx.tdarr.busy = []
        ctx._tdarr_busy["at"] = 0                                 # (a minute later)
        self.assertIn(self.files[1], engine.poll_new_imports(ctx))           # let go of (and long settled)

    def test_a_tdarr_that_stops_answering_lets_nothing_go(self):
        ctx = engine.Context(settings.load())
        ctx.tdarr = FakeTdarr([self.files[2]])
        engine.poll_new_imports(ctx)
        ctx.tdarr.fail = True
        ctx._tdarr_busy["at"] = 0
        self.assertNotIn(self.files[2], engine.poll_new_imports(ctx))
        self.assertNotIn(self.files[2], engine._load_imports()["pending"])

    def test_the_flow_is_noted_with_the_broken_file(self):
        ctx = engine.Context(settings.load())
        con = store.connect()
        engine.sync_inventory(con, ctx)

        class Notes:
            def flow_note(self, p, mtime=None):
                return "Tdarr transcoded it with the flow Basic HEVC Video Flow on 2026-08-29" if p == self_p else None
        self_p = self.files[3]
        ctx.tdarr = Notes()
        self.assertEqual(engine.note_tdarr_flows(con, ctx, [self.files[3], self.files[4]]), 1)
        self.assertIn("Basic HEVC", con.execute("SELECT tdarr_note FROM files WHERE pkey=?",
                                                (key_of(self.files[3]),)).fetchone()[0])
        self.assertIn("tdarr_note", store.LOCAL_ONLY)
        con.close()

    def test_only_library_files_and_a_believable_number(self):
        ctx = engine.Context(settings.load())
        ctx.tdarr = FakeTdarr([self.files[0], "Q:\\Elsewhere\\x.mkv"])
        self.assertEqual(list(engine.tdarr_busy(ctx).values()), [self.files[0]])
        ctx = engine.Context(settings.load())
        ctx.tdarr = FakeTdarr([os.path.join(os.path.dirname(self.files[0]), f"e{i}.mkv") for i in range(501)])
        self.assertEqual(engine.tdarr_busy(ctx), {})

    def test_a_changed_file_loses_its_note(self):
        ctx = engine.Context(settings.load())
        con = store.connect()
        engine.sync_inventory(con, ctx)
        con.execute("UPDATE files SET tdarr_note='Tdarr transcoded it' WHERE pkey=?", (key_of(self.files[5]),))
        con.commit()
        with open(self.files[5], "ab") as f:
            f.write(b"more")
        engine.sync_inventory(con, ctx)
        self.assertIsNone(con.execute("SELECT tdarr_note FROM files WHERE pkey=?",
                                      (key_of(self.files[5]),)).fetchone()[0])
        con.close()

    def test_off_by_default(self):
        self.assertFalse(settings.DEFAULTS["tdarr"]["enabled"])
        self.assertIsNone(engine.Context(settings.load()).tdarr)


from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestNotReplacedWhileTdarrHasIt(_Rules):

    def test_a_broken_file_tdarr_has_open_waits(self):
        self.ctx.tdarr = FakeTdarr([self.files[0]])
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual((out[0]["outcome"], out[0]["note"]), ("skipped", "Tdarr is working on it; replaced once it's done"))
        self.assertNotIn(("delete", 10), self.arr.writes)                 # (its record untouched; the next one is)
        self.assertTrue(os.path.exists(self.files[0]))


if __name__ == "__main__":
    unittest.main()

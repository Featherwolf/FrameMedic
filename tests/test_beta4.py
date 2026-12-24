"""0.2.0-beta.4: deletion safeguards and the fourth review's fixes."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import checks, clients, engine, paths, settings  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestDeletionRisk(_Rules):
    def test_risky_items_need_their_own_consent_and_are_rechecked_at_deletion(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertIn("no replacement", engine.deletion_risk(self.con, a))
        with engine.RunLock(wait=1):                       # a run is going: the request waits
            engine.request_deletion(self.con, self.ctx, [a["id"]])          # not confirmed as risky
        with engine.RunLock(wait=1):
            res = engine.delete_requested(self.con, self.ctx)
        self.assertEqual(res["kept"], [a["id"]])                            # asked again instead
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_a_vanished_replacement_makes_it_risky_again(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',?,'ok')", (new.lower(), new, self.lib, st.st_size, st.st_mtime, 9))
        _testenv.mark_checked_here(self.con)                 # a deep check made on this PC
        from framemedic.util import quick_id
        self.con.execute("UPDATE actions SET status='verified', new_path=?, verified_at=1, verified_size=?, "
                         "verified_mtime=?, verified_qid=?", (new, st.st_size, st.st_mtime, quick_id(new)))
        _testenv.prove_verified(self.con)   # verified the way this version does
        self.con.commit()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertEqual(engine.deletion_risk(self.con, a), "")
        os.remove(new)
        self.assertIn("gone", engine.deletion_risk(self.con, a))


class TestMultiEpisode(unittest.TestCase):
    def test_arrived_only_when_every_episode_has_a_file(self):
        arr = clients.Arr("sonarr", "http://nas:8989", "k")
        eps = {1: {"id": 1, "seriesId": 1, "hasFile": True, "episodeFileId": 7}, 2: {"id": 2, "seriesId": 1, "hasFile": False}}

        def call(method, path, *a, **k):
            if path.startswith("/episode/"):
                return eps[int(path.rsplit("/", 1)[1])]
            return {"id": int(path.rsplit("/", 1)[1]), "seriesId": 1, "path": r"D:\TV\x.mkv"}
        arr.call = call
        self.assertIsNone(arr.current_file(1, [1, 2]))
        eps[2] = {"id": 2, "seriesId": 1, "hasFile": True, "episodeFileId": 8}
        self.assertEqual(arr.current_file(1, [1, 2]), r"D:\TV\x.mkv")


class TestUnsettledDelete(_Rules):
    def test_restore_uses_a_side_name(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.con.execute("UPDATE actions SET status='needs_attention', stage='deleting'")
        self.con.commit()
        self.arr.rescan = lambda pid: None
        msg = engine.restore_action(self.con, self.ctx, a["id"])
        self.assertFalse(os.path.exists(a["path"]))                     # not where a delete could reach it
        self.assertIn(".restored", msg)


class TestDailyCap(_Rules):
    def test_automatic_replacements_per_day(self):
        s = settings.load()
        s["replace"]["max_per_day"] = 2
        settings.save(s)
        self.ctx = engine.Context(settings.load())
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        self.plan(limit=5)
        out = self.plan(limit=5)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 2)
        self.assertTrue(all(o["outcome"] == "deferred" for o in out))
        self.assertIn("daily limit", out[0]["note"])


class TestConfirmation(unittest.TestCase):
    def test_a_read_failure_is_dont_know(self):
        cfg = {"general": {"ffmpeg": "ffmpeg"}, "checks": {"segment_seconds": 6, "decode_threads": 2, "segment_timeout": 60},
               "thresholds": {"ignore_patterns": [], "audio_errors_forgiven_per_segment": 2, "deep_errors_suspect": 5}}
        with mock.patch.object(checks, "run_tool", return_value=(1, "", "Permission denied", False)):
            self.assertIsNone(checks.confirm_errors(cfg, "x.mkv", 1200.0, 0))
        with mock.patch.object(checks, "run_tool", return_value=(0, "", "", False)) as rt:
            self.assertEqual(checks.confirm_errors(cfg, "x.mkv", 3.0, 0), 0)
        self.assertEqual(rt.call_count, 1)                    # a short file isn't decoded four times at one spot


class TestBrakeAcceptance(unittest.TestCase):
    def test_accepted_kinds_expire(self):
        home = tempfile.mkdtemp(prefix="fm-ack-")
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}):
            with open(os.path.join(paths.sub("state"), "brake-accepted.json"), "w", encoding="utf-8") as fh:
                json.dump({"old kind": time.time() - 40 * 86400, "new kind": time.time()}, fh)
            self.assertEqual(engine.brake_acknowledged(), ["new kind"])


class TestFolders(unittest.TestCase):
    def test_inside_a_quarantine_folder_cant_be_a_library(self):
        s = settings.load(os.path.join(tempfile.mkdtemp(), "settings.json"))
        q = os.path.join(tempfile.mkdtemp(), "FrameMedic-quarantine", "2026-12-10", "D")
        os.makedirs(q)
        self.assertIn("quarantine", settings.folder_overlap(s, q))


if __name__ == "__main__":
    unittest.main()

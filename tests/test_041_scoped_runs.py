"""0.4.1: each kind of run does only the work before (and after) its checks that it needs. New files only: no drive
check, no media-server flags, no re-check requests, and only new files (or ones marked Replace on next run) are
replaced."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, drives as drive_rules, engine, settings, smart, store  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402


def _fake_fp(path, chunk=4 * 1024 * 1024, background=True):
    return {"hash": "ab" * 32, "zeros": [], "size": os.path.getsize(path)}


class TestWhatEachRunDoesFirst(_HomeCase):

    def setUp(self):
        super().setUp()
        recent = time.time() - 2 * 86400              # new (within 7 days), past the 60-minute minimum age
        for p in self.files[:2]:
            os.utime(p, (recent, recent))
        self.probed = []
        checks.probe = lambda cfg, path: (self.probed.append(path), fake_probe(cfg, path))[1]
        self._fp = checks.fingerprint
        checks.fingerprint = _fake_fp
        self.addCleanup(setattr, checks, "fingerprint", self._fp)

    def _run(self, only, smart_on=False, mode=None):
        s = settings.load()
        s["smart"]["enabled"] = smart_on
        if mode:
            s["mode"] = mode
        settings.save(s)
        with mock.patch.object(engine, "sync_plex", return_value=0) as plex, \
                mock.patch.object(engine, "sync_runtimes", return_value=0) as rt, \
                mock.patch.object(smart, "check_and_record", return_value=([], True)) as drives:
            st = engine.run(engine.Context(settings.load()), respect_hours=False, only=only)
        return st, plex, rt, drives

    def test_new_files_only_skips_the_whole_library_tasks(self):
        st, plex, rt, drives = self._run("newfiles", smart_on=True)
        plex.assert_not_called()
        drives.assert_not_called()
        self.assertEqual(rt.call_count, 1)
        self.assertIsNotNone(rt.call_args.kwargs.get("since"))       # (only the new files' runtimes)
        self.assertEqual(sorted(self.probed), sorted(self.files[:2]))
        self.assertEqual(st["only"], "newfiles")

    def test_new_files_only_leaves_flagged_and_re_check_files_for_a_full_scan(self):
        self._run("full")                                            # everything checked once
        self.probed.clear()
        con = store.connect()
        flagged, asked = store.key_of(self.files[5]), store.key_of(self.files[6])
        con.execute("UPDATE files SET probe_status=NULL WHERE pkey=?", (flagged,))   # (as Plex-flagged files are)
        con.execute("UPDATE files SET plex_flag='Plex could not read it' WHERE pkey=?", (flagged,))
        con.execute("UPDATE files SET queued='recheck' WHERE pkey=?", (asked,))
        con.commit()
        con.close()
        self._run("newfiles")
        self.assertEqual(self.probed, [])            # (the new files were checked already; nothing else is new)
        con = store.connect()
        self.assertEqual(con.execute("SELECT queued FROM files WHERE pkey=?", (asked,)).fetchone()[0], "recheck")
        con.close()
        self.probed.clear()
        self._run("full")                                            # the next full scan takes them
        self.assertEqual(sorted(self.probed), sorted(self.files[5:7]))
        con = store.connect()
        self.assertIsNone(con.execute("SELECT queued FROM files WHERE pkey=?", (asked,)).fetchone()[0])
        con.close()

    def test_new_files_only_checks_drives_before_replacing_only_when_the_last_check_is_old(self):
        st, plex, rt, drives = self._run("newfiles", smart_on=True, mode="replace")
        drives.assert_called_once()                                  # (never checked)
        con = store.connect()
        hour_ago = time.time() - 3600
        con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail,state) VALUES(?,?,?,?,?,?,?)",
                    (hour_ago, "0", "m", "s", "ok", "fine", json.dumps({**drive_rules.blank(), "asked": hour_ago})))
        con.commit()
        con.close()
        st, plex, rt, drives = self._run("newfiles", smart_on=True, mode="replace")
        drives.assert_not_called()                                   # (checked an hour ago)
        st, plex, rt, drives = self._run("newfiles", smart_on=True, mode="report")
        drives.assert_not_called()                                   # (nothing is replaced)

    def test_a_full_scan_still_does_everything(self):
        st, plex, rt, drives = self._run("full", smart_on=True)
        plex.assert_called_once()
        drives.assert_called_once()
        self.assertIsNone(rt.call_args.kwargs.get("since"))

    def test_checksums_only_doesnt_ask_media_servers_or_sonarr_radarr(self):
        st, plex, rt, drives = self._run("checksums")
        plex.assert_not_called()
        rt.assert_not_called()

    def test_deep_checks_only_still_use_media_server_flags(self):
        st, plex, rt, drives = self._run("deep")
        plex.assert_called_once()
        rt.assert_not_called()                     # (no quick checks: no lengths to compare)

    def test_runtimes_since_only_touch_new_rows(self):
        ctx = engine.Context(settings.load())
        con = store.connect()
        engine.sync_inventory(con, ctx)

        class Sonarr:
            kind, name = "sonarr", "S"

            def series(self_inner):
                return [{"path": os.path.join(self.lib, "Show"), "runtime": 22}]

            def to_local(self_inner, p):
                return p
        ctx.arrs = {"c1": Sonarr()}
        n = engine.sync_runtimes(con, ctx, since=time.time() - 7 * 86400)
        self.assertEqual(n, 2)
        got = {r[0] for r in con.execute("SELECT path FROM files WHERE expected_minutes IS NOT NULL")}
        self.assertEqual(got, set(self.files[:2]))
        con.close()


class TestNewFilesOnlyReplacesNewFiles(_HomeCase):

    def test_only_new_or_marked_files_are_candidates(self):
        from test_replace_rules import Arr
        recent = time.time() - 2 * 86400
        os.utime(self.files[0], (recent, recent))
        s = settings.load()
        s["replace"]["min_age_hours"] = 1
        settings.save(s)
        ctx = engine.Context(settings.load())
        con = store.connect()
        engine.sync_inventory(con, ctx)
        con.execute("UPDATE files SET probe_status='ok', probe_at=1, deep_status='corrupt', deep_at=1, "
                    "deep_detail='decode errors' WHERE pkey IN (?,?,?)",
                    tuple(store.key_of(p) for p in self.files[:3]))
        con.execute("UPDATE files SET user_override='replace' WHERE pkey=?", (store.key_of(self.files[2]),))
        _testenv.mark_checked_here(con)
        for r in con.execute("SELECT pkey FROM files").fetchall():
            store.refresh_verdict(con, r[0])
        con.commit()
        ctx.arrs = {"c1": Arr(self.files)}
        everything = {o.get("path") for o in engine.plan_replacements(con, ctx, act=False)}
        self.assertTrue(set(self.files[:3]) <= everything, everything)
        new_only = {o.get("path") for o in engine.plan_replacements(con, ctx, act=False,
                                                                     new_since=time.time() - 7 * 86400)}
        self.assertEqual(new_only & set(self.files[:3]), {self.files[0], self.files[2]})   # not the old one
        with mock.patch.object(engine, "_save_health_waits") as saved:
            engine.plan_replacements(con, ctx, act=True, limit=0, new_since=time.time() - 7 * 86400)
            saved.assert_not_called()                # (the Dashboard keeps the full scan's waits)
            engine.plan_replacements(con, ctx, act=True, limit=0)
            saved.assert_called_once()
        con.close()


if __name__ == "__main__":
    unittest.main()

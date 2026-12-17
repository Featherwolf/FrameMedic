"""0.4.0-beta.7: checksums at normal disk priority during active hours, a cheaper zero-block count, checksums
waiting for Plex like deep checks, and a "New files only" scan."""
import datetime as dt
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, engine, settings  # noqa: E402
from test_resume import _HomeCase, fake_probe  # noqa: E402


class TestFingerprint(unittest.TestCase):

    def _file(self):
        import tempfile
        p = os.path.join(tempfile.mkdtemp(prefix="fm-fp-"), "x.mkv")
        with open(p, "wb") as f:
            f.write(os.urandom(1024 * 1024) + bytes(3 * 1024 * 1024) + os.urandom(5000))
        return p

    def test_zero_blocks_are_still_counted(self):
        r = checks.fingerprint(self._file())
        self.assertEqual((r["zero_mib"], r["size"]), (3, 4 * 1024 * 1024 + 5000))

    def test_background_priority_only_when_asked(self):
        p = self._file()
        with mock.patch.object(checks, "_thread_background") as bg:
            a = checks.fingerprint(p, background=False)
        bg.assert_not_called()
        with mock.patch.object(checks, "_thread_background") as bg:
            b = checks.fingerprint(p)
        self.assertEqual([c.args for c in bg.call_args_list], [(True,), (False,)])
        self.assertEqual(a, b)


def fake_fp(seen):
    def fp(path, chunk=4 * 1024 * 1024, background=True):
        seen.append((path, background))
        return {"hash": "ab" * 32, "zero_mib": 0, "size": os.path.getsize(path)}
    return fp


class TestInAScan(_HomeCase):

    def setUp(self):
        super().setUp()
        checks.probe = fake_probe
        checks.deep_check = lambda *a: {"status": "ok", "detail": "", "errors": 0}
        self._fp = checks.fingerprint

    def tearDown(self):
        checks.fingerprint = self._fp
        super().tearDown()

    def test_normal_priority_in_active_hours_background_outside(self):
        for inside in (True, False):
            seen = []
            checks.fingerprint = fake_fp(seen)
            with mock.patch.object(engine.active_hours, "in_window", lambda *a, **k: inside):
                engine.run(engine.Context(settings.load()), respect_hours=False)
            self.assertTrue(seen)
            self.assertEqual({bg for _p, bg in seen}, {not inside})
            from framemedic import store
            con = store.connect()
            con.execute("UPDATE files SET hash=NULL, hash_status=NULL")       # (for the second round)
            con.commit()
            con.close()

    def test_checksums_wait_for_plex_like_deep_checks(self):
        checks.fingerprint = fake_fp([])
        engine.run(engine.Context(settings.load()), respect_hours=False)          # (checked: ready for checksums)
        from framemedic import store
        con = store.connect()
        con.execute("UPDATE files SET hash=NULL, hash_status=NULL")
        con.commit()
        con.close()
        seen, asked = [], []
        checks.fingerprint = fake_fp(seen)
        real = engine.Budget.wait_if_plex_busy

        def watch(budget):
            asked.append(True)
            return real(budget)
        with mock.patch.object(engine.Budget, "wait_if_plex_busy", watch):
            engine.run(engine.Context(settings.load()), respect_hours=False, only="checksums")
        self.assertTrue(seen)
        self.assertGreaterEqual(len(asked), len(seen))

    def test_new_files_only(self):
        recent = time.time() - 2 * 86400              # new (within 7 days), past the 60-minute minimum age
        for p in self.files[:2]:
            os.utime(p, (recent, recent))
        probed = []
        checks.probe = lambda cfg, path: (probed.append(path), fake_probe(cfg, path))[1]
        checks.fingerprint = fake_fp([])
        st = engine.run(engine.Context(settings.load()), respect_hours=False, only="newfiles")
        self.assertEqual(sorted(probed), sorted(self.files[:2]))
        self.assertEqual(st["only"], "newfiles")
        self.assertEqual(engine.RUN_KINDS["newfiles"], None)


if __name__ == "__main__":
    unittest.main()

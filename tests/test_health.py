"""Connection health checks. The network and Credential Manager are mocked."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("FRAMEMEDIC_HOME", tempfile.mkdtemp(prefix="fm-health-"))

from framemedic import health  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402

CONN = {"id": "r1", "kind": "radarr", "name": "Radarr", "url": "http://host:7878", "enabled": True}


class FakeArr:
    result = {"appName": "Radarr", "version": "7.0"}
    error = None

    def __init__(self, *a, **k):
        pass

    def status(self, timeout=60):
        if FakeArr.error:
            raise ApiError(FakeArr.error)
        return FakeArr.result


class TestHealth(unittest.TestCase):
    def setUp(self):
        self._old = os.environ["FRAMEMEDIC_HOME"]
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-health-")
        FakeArr.result, FakeArr.error = {"appName": "Radarr", "version": "7.0"}, None
        for p in (mock.patch.object(health, "Arr", FakeArr),
                  mock.patch.object(health.credstore, "connection_key_for",
                                    lambda cid, url: ("k", "ok") if cid != "nokey" else ("", "missing")),
                  mock.patch.object(health.credstore, "plex_token_for", lambda url: ("", "missing"))):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_ok(self):
        r = health.check_connection(CONN)
        self.assertTrue(r["ok"])
        self.assertEqual(r["version"], "7.0")

    def test_refused_key_and_down_and_wrong_app(self):
        FakeArr.error = "GET /api/v3/system/status -> HTTP 401: Unauthorized"
        r = health.check_connection(CONN)
        self.assertFalse(r["ok"])
        self.assertIn("refused the API key", r["problem"])
        FakeArr.error = "GET /api/v3/system/status -> [WinError 10061] actively refused"
        r = health.check_connection(CONN)
        self.assertIn("nothing answered", r["problem"])
        self.assertIn("running", r["advice"])
        FakeArr.error, FakeArr.result = None, {"appName": "Sonarr"}
        self.assertIn("isn't Radarr", health.check_connection(CONN)["problem"])
        self.assertIn("no API key", health.check_connection({**CONN, "id": "nokey"})["problem"])

    def test_check_all_saves_and_failing_ignores_removed_or_disabled(self):
        FakeArr.error = "GET / -> timed out"
        s = {"connections": [CONN, {**CONN, "id": "off", "enabled": False}], "plex": {"enabled": True, "url": "u"}}
        res = health.check_all(s)
        self.assertEqual(set(res), {"r1", "plex"})
        self.assertEqual(health.load()["r1"]["ok"], False)
        self.assertEqual({r["id"] for r in health.failing(s)}, {"r1", "plex"})
        self.assertEqual({r["id"] for r in health.failing(s, arr_only=True)}, {"r1"})
        self.assertEqual(health.failing({"connections": [], "plex": {}}), [])      # connection removed since
        self.assertIn("Can't reach Radarr", health.message(res["r1"]))


if __name__ == "__main__":
    unittest.main()

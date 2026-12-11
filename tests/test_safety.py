"""v0.2.0 safety rules: API keys never leave their server, read failures are not corruption, runtime is
advisory, offline folders don't stop a run, quoting, versions and uninstall."""
import io
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, clients, scheduler, store, updater  # noqa: E402


class TestApiRedirects(unittest.TestCase):
    def _redirect(self, frm, to):
        h = clients._SameOriginRedirects()
        req = urllib.request.Request(frm, headers={"X-Api-Key": "secret-key-123"})
        return h.redirect_request(req, io.BytesIO(), 302, "Found", {}, to)

    def test_same_origin_redirect_is_followed(self):
        self.assertIsNotNone(self._redirect("http://nas:8989/api/v3/series", "http://nas:8989/api/v3/series/"))

    def test_key_never_follows_to_another_host(self):
        with self.assertRaises(clients.ApiError):
            self._redirect("http://nas:8989/api/v3/series", "http://evil.example/api")

    def test_no_downgrade_or_port_change(self):
        with self.assertRaises(clients.ApiError):
            self._redirect("https://nas:8989/api", "http://nas:8989/api")
        with self.assertRaises(clients.ApiError):
            self._redirect("http://nas:8989/api", "http://nas:9999/api")

    def test_errors_never_contain_the_key(self):
        err = urllib.error.HTTPError("http://nas/api", 401, "no", {}, io.BytesIO(b"bad key secret-key-123"))
        with mock.patch.object(clients._opener, "open", side_effect=err):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "http://nas/api", headers={"X-Api-Key": "secret-key-123"})
        self.assertNotIn("secret-key-123", str(cm.exception))
        self.assertEqual(cm.exception.status, 401)

    def test_no_answer_has_no_status(self):
        with mock.patch.object(clients._opener, "open", side_effect=urllib.error.URLError("timed out")):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("DELETE", "http://nas/api/v3/episodefile/3", headers={})
        self.assertIsNone(cm.exception.status)      # it may or may not have deleted


class TestUpdaterRedirects(unittest.TestCase):
    def test_only_github_hosts(self):
        h = updater._GitHubOnly()
        req = urllib.request.Request("https://github.com/x/y/releases/download/v1/FrameMedic.exe")
        self.assertIsNotNone(h.redirect_request(req, io.BytesIO(), 302, "Found", {},
                                                "https://objects.githubusercontent.com/abc"))
        for bad in ("https://evil.example/FrameMedic.exe", "http://objects.githubusercontent.com/abc"):
            with self.assertRaises(updater.UpdateError):
                h.redirect_request(req, io.BytesIO(), 302, "Found", {}, bad)

    def test_beta_versions(self):
        self.assertTrue(updater.is_newer("0.2.0", "0.2.0-beta.3"))
        self.assertTrue(updater.is_newer("0.2.0-beta.2", "0.2.0-beta.1"))
        self.assertTrue(updater.is_newer("0.2.0-beta.1", "0.1.17"))
        self.assertFalse(updater.is_newer("0.2.0-beta.1", "0.2.0"))


class TestQuoting(unittest.TestCase):
    def test_curly_quotes_are_doubled(self):
        for ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
            q = scheduler._q(f"C:\\Kid{ch}s Shows")
            self.assertEqual(q, f"'C:\\Kid{ch}{ch}s Shows'")


class TestReadFailuresAreNotCorruption(unittest.TestCase):
    def test_locked_file_is_an_error_not_corrupt(self):
        cfg = {"general": {"ffprobe": sys.executable}, "thresholds": {}}
        with mock.patch.object(checks, "run_tool", return_value=(1, "", "Permission denied", False)), \
                mock.patch.object(checks, "readable", return_value="Permission denied"):
            r = checks.probe(cfg, "C:\\x.mkv")
        self.assertEqual(r["status"], "error")

    def test_runtime_alone_never_makes_a_file_corrupt(self):
        base = {"probe_status": "ok", "deep_status": "ok", "hash_status": None, "user_override": None, "plex_flag": 0}
        self.assertEqual(store.compute_verdict({**base, "meta_status": "corrupt"}), "suspect")
        self.assertEqual(store.compute_verdict({**base, "deep_status": "corrupt", "meta_status": None}), "corrupt")


if __name__ == "__main__":
    unittest.main()

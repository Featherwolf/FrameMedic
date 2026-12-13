"""0.4.0 #13: Plex/Jellyfin/Emby rescan just the folder a file moved out of or back into (no network: fakes)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, engine, settings  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestPlex(unittest.TestCase):

    def _plex(self, sections):
        p = clients.Plex("http://plex.invalid:32400", "t" * 20)
        p.get = lambda path, *a, **k: {"Directory": sections}
        return p

    def test_the_library_holding_the_folder_rescans_that_folder(self):
        p = self._plex([{"key": "1", "type": "movie", "Location": [{"path": "D:\\Media\\Movies"}]},
                        {"key": "2", "type": "show", "Location": [{"path": "D:\\Media\\TV"}]}])
        with mock.patch.object(clients, "http_json") as h:
            self.assertTrue(p.refresh_folder("D:\\Media\\TV\\Show A\\Season 1"))
        method, url, headers = h.call_args[0][:3]
        self.assertEqual(method, "GET")
        self.assertTrue(url.startswith("http://plex.invalid:32400/library/sections/2/refresh?path="))
        self.assertIn("Show+A", url)
        self.assertEqual(headers, {"X-Plex-Token": "t" * 20})

    def test_nothing_when_no_library_holds_it(self):
        p = self._plex([{"key": "1", "type": "movie", "Location": [{"path": "D:\\Media\\Movies"}]},
                        {"key": "x/../9", "type": "show", "Location": [{"path": "D:\\Media\\TV"}]},     # (not a number)
                        {"key": "3", "type": "artist", "Location": [{"path": "D:\\Media"}]}])
        with mock.patch.object(clients, "http_json") as h:
            self.assertFalse(p.refresh_folder("D:\\Media\\TV\\Show A"))
            self.assertFalse(p.refresh_folder("D:\\Media\\MoviesX\\M"))
        h.assert_not_called()


class TestJellyfinEmby(unittest.TestCase):

    def _mb(self, kind="jellyfin", folders=("/data/TV Shows",)):
        m = clients.MediaBrowser(kind, "http://jf.invalid:8096", "k" * 32, [("/data/TV Shows", "D:\\Media\\TV")])
        m.library_folders = lambda timeout=120: list(folders)
        return m

    def test_the_server_s_own_path_is_sent(self):
        m = self._mb()
        with mock.patch.object(clients, "http_json") as h:
            self.assertTrue(m.refresh_folder("D:\\Media\\TV\\Show A\\Season 1"))
        method, url, _headers, body = h.call_args[0][:4]
        self.assertEqual((method, url), ("POST", "http://jf.invalid:8096/Library/Media/Updated"))
        self.assertEqual(body, {"Updates": [{"Path": "/data/TV Shows/Show A/Season 1", "UpdateType": "Modified"}]})

    def test_a_drive_root_maps_too(self):
        m = clients.MediaBrowser("jellyfin", "http://jf.invalid:8096", "k" * 32, [("/films", "E:\\")])
        self.assertEqual(m.to_server("E:\\Movie (2020)"), "/films/Movie (2020)")

    def test_emby_uses_its_prefix(self):
        m = self._mb("emby")
        with mock.patch.object(clients, "http_json") as h:
            m.refresh_folder("D:\\Media\\TV\\Show A")
        self.assertEqual(h.call_args[0][1], "http://jf.invalid:8096/emby/Library/Media/Updated")

    def test_only_inside_its_own_library_folders(self):
        m = self._mb(folders=("/data/Movies",))
        with mock.patch.object(clients, "http_json") as h:
            self.assertFalse(m.refresh_folder("D:\\Media\\TV\\Show A"))
            self.assertFalse(self._mb().refresh_folder("Q:\\Elsewhere"))
        h.assert_not_called()

    def test_errors_never_carry_the_key(self):
        m = self._mb()
        with mock.patch.object(clients, "http_json", side_effect=ApiError("POST library -> " + "k" * 32, 500)):
            with self.assertRaises(ApiError) as e:
                m.refresh_folder("D:\\Media\\TV\\Show A")
        self.assertNotIn("k" * 32, str(e.exception))


class Server:
    def __init__(self, fail=False):
        self.folders, self.fail = [], fail

    def refresh_folder(self, folder):
        if self.fail:
            raise ApiError("POST library -> no answer (timed out)")
        self.folders.append(folder)
        return True


class TestAfterAMove(_Rules):

    def test_a_replacement_tells_every_server_and_a_failure_changes_nothing(self):
        ok, down = Server(), Server(fail=True)
        self.ctx.media_servers = [("jellyfin", down), ("plex", ok)]
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        self.assertEqual(ok.folders, [os.path.dirname(self.files[0])])

    def test_a_server_that_didn_t_answer_is_left_alone_a_while(self):
        down = Server(fail=True)
        calls = []
        down.refresh_folder = lambda folder: calls.append(folder) or (_ for _ in ()).throw(ApiError("no answer"))
        self.ctx.media_servers = [("jellyfin", down)]
        engine.refresh_media(self.ctx, self.files[0])
        engine.refresh_media(self.ctx, self.files[1])
        self.assertEqual(len(calls), 1)

    def test_off_tells_nobody(self):
        self.assertTrue(settings.DEFAULTS["replace"]["refresh_media_servers"])
        s = Server()
        self.ctx.media_servers = [("plex", s)]
        self.ctx.settings["replace"]["refresh_media_servers"] = False
        self.assertEqual(engine.refresh_media(self.ctx, self.files[0]), 0)
        self.assertEqual(s.folders, [])


if __name__ == "__main__":
    unittest.main()

"""Jellyfin and Emby (0.3.0): read-only, like Plex. No real server or network: the HTTP layer is replaced."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("FRAMEMEDIC_HOME", tempfile.mkdtemp(prefix="fm-test-"))

from framemedic import clients, engine, health, settings, store  # noqa: E402
from framemedic.util import key_of  # noqa: E402

OLD = "2025-01-01T00:00:00.0000000Z"
# Jellyfin's real format: seven decimals and a Z
NEW = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "1Z"


def _item(path, created=OLD, ticks=36_000_000_000, streams=(("Video", "hevc"), ("Audio", "eac3")), **kw):
    return {"Name": os.path.basename(path), "Path": path, "DateCreated": created, "LocationType": "FileSystem",
            "MediaSources": [{"Path": path, "RunTimeTicks": ticks,
                              "MediaStreams": [{"Type": t, "Codec": c} for t, c in streams]}], **kw}


class FakeServer:
    """Answers like a Jellyfin/Emby server would, and records what was asked (URL and headers)."""

    def __init__(self, items=(), sessions=(), folders=None):
        self.items, self.sessions = list(items), list(sessions)
        self.folders = folders or [{"Name": "TV", "CollectionType": "tvshows", "Locations": ["/media/tv"]},
                                   {"Name": "Music", "CollectionType": "music", "Locations": ["/media/music"]}]
        self.calls = []

    def __call__(self, method, url, headers, body=None, timeout=60, op="request"):
        self.calls.append((method, url, dict(headers)))
        assert method == "GET", "FrameMedic only ever reads from a media server"
        path = url.split("?")[0]
        if path.endswith("/System/Info"):
            return {"Version": "10.10.3", "ServerName": "Home"}
        if path.endswith("/Users"):
            return [{"Id": "u1", "Policy": {"IsAdministrator": False}}, {"Id": "u2", "Policy": {"IsAdministrator": True}}]
        if path.endswith("/Library/VirtualFolders"):
            return self.folders
        if path.endswith("/Sessions"):
            return self.sessions
        if path.endswith("/Items"):
            q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
            start, limit = int(q["StartIndex"]), int(q["Limit"])
            return {"Items": self.items[start:start + limit], "TotalRecordCount": len(self.items)}
        raise AssertionError(url)


class TestClient(unittest.TestCase):
    def test_headers_and_paths(self):
        srv = FakeServer()
        with mock.patch.object(clients, "http_json", srv):
            clients.MediaBrowser("jellyfin", "http://jf:8096/", "SECRETKEY").identity()
            clients.MediaBrowser("emby", "http://emby:8096", "EMBYKEY").identity()
        (_, u1, h1), (_, u2, h2) = srv.calls
        self.assertEqual(u1, "http://jf:8096/System/Info")
        self.assertIn('Token="SECRETKEY"', h1["Authorization"])
        self.assertNotIn("SECRETKEY", u1)                       # keys only ever in headers
        self.assertEqual(u2, "http://emby:8096/emby/System/Info")
        self.assertEqual(h2["X-Emby-Token"], "EMBYKEY")

    def test_unreadable_files_are_found_and_mapped_to_this_pc(self):
        items = [_item("/media/tv/Show/Season 1/ok.mkv"),
                 _item("/media/tv/Show/Season 1/nostreams.mkv", streams=()),
                 _item("/media/tv/Show/Season 1/novideo.mkv", streams=(("Audio", "aac"),)),
                 _item("/media/tv/Show/Season 1/noduration.mkv", ticks=None),
                 _item("/media/tv/Show/Season 1/justadded.mkv", created=NEW, streams=()),     # not read yet
                 _item("/media/tv/Show/Season 1/missing.mkv", streams=(), LocationType="Virtual"),
                 _item("/media/other/elsewhere.mkv", streams=())]                           # not a library here
        srv = FakeServer(items)
        local = os.path.join("D:" + os.sep, "TV")
        with mock.patch.object(clients, "http_json", srv):
            c = clients.MediaBrowser("jellyfin", "http://jf:8096", "k", [("/media/tv", local)])
            out = c.media_problems([local])
        base = os.path.join(local, "Show", "Season 1")
        self.assertEqual(out, {key_of(os.path.join(base, "nostreams.mkv")): "Jellyfin shows no streams",
                               key_of(os.path.join(base, "novideo.mkv")): "Jellyfin shows no video",
                               key_of(os.path.join(base, "noduration.mkv")): "Jellyfin shows no duration"})
        items_call = next(u for _m, u, _h in srv.calls if "/Items" in u)
        self.assertIn("userId=u2", items_call)                  # an administrator sees every library

    def test_emby_uses_the_user_items_path(self):
        srv = FakeServer([_item(r"D:\TV\a.mkv", streams=())])
        with mock.patch.object(clients, "http_json", srv):
            out = clients.MediaBrowser("emby", "http://e:8096", "k").media_problems([r"D:\TV"])
        self.assertTrue(any("/emby/Users/u2/Items" in u for _m, u, _h in srv.calls))
        self.assertEqual(list(out.values()), ["Emby shows no streams"])

    def test_paging(self):
        items = [_item(f"/media/tv/S/e{i}.mkv", streams=()) for i in range(1203)]
        srv = FakeServer(items)
        with mock.patch.object(clients, "http_json", srv):
            out = clients.MediaBrowser("jellyfin", "http://j", "k", [("/media/tv", r"D:\TV")]).media_problems([r"D:\TV"])
        self.assertEqual(len(out), 1203)

    def test_transcoding_and_folders(self):
        sessions = [{"NowPlayingItem": {"Id": "1"}, "TranscodingInfo": {"IsVideoDirect": False}},
                    {"NowPlayingItem": {"Id": "2"}},                       # direct play
                    {"TranscodingInfo": {}}]                               # nothing playing
        srv = FakeServer(sessions=sessions)
        with mock.patch.object(clients, "http_json", srv):
            c = clients.MediaBrowser("jellyfin", "http://j", "k")
            self.assertEqual(c.transcoding(), 1)
            self.assertEqual(c.library_folders(), ["/media/tv"])           # music libraries are left out

    def test_server_times(self):
        t = clients.parse_server_time("2026-12-11T04:03:50.4935332Z")
        self.assertEqual((t.year, t.hour, t.second, t.microsecond), (2026, 4, 50, 493533))
        self.assertEqual(clients.parse_server_time("2026-12-11T05:03:50+01:00").hour, 4)
        self.assertEqual(clients.parse_server_time("2026-12-11T04:03:50").hour, 4)
        self.assertIsNone(clients.parse_server_time("yesterday"))

    def test_a_key_inside_jellyfins_header_is_redacted(self):
        h = {"Authorization": 'MediaBrowser Client="FrameMedic", Token="TOPSECRETKEY"'}
        self.assertNotIn("TOPSECRETKEY", clients._redact("bad token TOPSECRETKEY here", h))


class TestEngineAndHealth(unittest.TestCase):
    def test_flags_from_every_server_and_kept_when_one_fails(self):
        con = store.connect(os.path.join(tempfile.mkdtemp(prefix="fm-ms-"), "l.db"))
        for name in ("a.mkv", "b.mkv"):
            p = os.path.join(r"D:\TV", name)
            con.execute("INSERT INTO files(pkey,path,root,size,mtime,probe_status) VALUES(?,?,?,?,?,'ok')",
                        (key_of(p), p, r"D:\TV", 1, 1))
        con.commit()

        class Srv:
            def __init__(self, name, found=None, fail=False):
                self.name, self.found, self.fail = name, found or {}, fail

            def media_problems(self, roots, stop=None):
                if self.fail:
                    raise clients.ApiError("down")
                return self.found
        ctx = mock.Mock()
        ctx.settings = settings.load(os.path.join(tempfile.mkdtemp(), "n.json"))
        ctx.cfg = {"general": {"roots": {r"D:\TV": ""}}}
        a, b = key_of(r"D:\TV\a.mkv"), key_of(r"D:\TV\b.mkv")
        ctx.media_servers = [("jellyfin", Srv("Jellyfin", {a: "Jellyfin shows no video"})),
                             ("emby", Srv("Emby", {b: "Emby shows no streams"}))]
        self.assertEqual(engine.sync_plex(con, ctx), 2)
        flags = dict(con.execute("SELECT pkey, plex_flag FROM files"))
        self.assertEqual(flags[a], "Jellyfin shows no video")
        self.assertEqual(con.execute("SELECT verdict FROM files WHERE pkey=?", (a,)).fetchone()[0], "suspect")
        # next time Emby can't be asked: its earlier flag stays rather than being cleared
        ctx.media_servers = [("jellyfin", Srv("Jellyfin", {})), ("emby", Srv("Emby", fail=True))]
        engine.sync_plex(con, ctx)
        flags = dict(con.execute("SELECT pkey, plex_flag FROM files"))
        self.assertEqual(flags[b], "Emby shows no streams")
        con.close()

    def test_health_check(self):
        with mock.patch.object(health.credstore, "media_key_for", return_value=("k", "ok")), \
                mock.patch.object(clients, "http_json", FakeServer()):
            r = health.check_media_server("jellyfin", {"url": "http://j"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["version"], "10.10.3")
        with mock.patch.object(health.credstore, "media_key_for", return_value=("", "missing")):
            r = health.check_media_server("emby", {"url": "http://e"})
        self.assertFalse(r["ok"])
        self.assertIn("API key", r["problem"])

    def test_settings_maps(self):
        s = settings.load(os.path.join(tempfile.mkdtemp(), "n.json"))
        s["jellyfin"]["paths"] = [{"server": "/media/tv", "local": r"D:\TV"}, {"server": "/x", "local": ""}, "junk"]
        self.assertEqual(settings.media_maps(s, "jellyfin"), [("/media/tv", r"D:\TV")])
        s["emby"]["enabled"] = True
        self.assertEqual(settings.media_servers_on(s), ["emby"])


if __name__ == "__main__":
    unittest.main()

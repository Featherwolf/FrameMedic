"""0.3.0-beta.2: the review's findings. Keys are only ever sent to the address they were saved for and never
leak through a server's reply; the release link and name are safe to open and copy; malformed or endless
Jellyfin/Emby replies can't stall a run; new files really go first."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import clients, credstore, engine, health, settings, store  # noqa: E402

KEY = "Zx9Kq2Lm8Np4Rt6Vw1Yb3Cd5"


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-030b2-")
        credstore._memory.clear()

    def tearDown(self):
        credstore._memory.clear()
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old


class TestKeysStayWithTheirAddress(_Home):
    def test_saved_key_is_only_for_its_address(self):
        credstore.set_media_key("jellyfin", KEY, "http://192.0.2.10:8096/")
        self.assertEqual(credstore.media_key_for("jellyfin", "http://192.0.2.10:8096"), (KEY, "ok"))
        self.assertEqual(credstore.media_key_for("jellyfin", "HTTP://192.0.2.10:8096/web"), (KEY, "ok"))
        for other in ("http://evil.example:8096", "https://192.0.2.10:8096", "http://192.0.2.10:8097", "", "nonsense"):
            self.assertEqual(credstore.media_key_for("jellyfin", other), ("", "moved"), other)
        self.assertEqual(credstore.media_key_for("emby", "http://192.0.2.10:8096"), ("", "missing"))

    def test_keys_saved_before_030_wait_for_you_to_confirm_their_address(self):
        s = settings.load()
        s["plex"].update(url="http://192.0.2.20:32400", enabled=True)
        settings.save(s)
        credstore.set_secret("plex", KEY)              # saved by an older version: no address recorded
        for url in ("http://evil.example:32400", "http://192.0.2.20:32400"):
            self.assertEqual(credstore.plex_token_for(url), ("", "unconfirmed"))
        old = credstore.unconfirmed(settings.load())
        self.assertEqual([(n, origin) for n, _, _, origin, _ in old], [("plex", "http://192.0.2.20:32400")])
        credstore.set_secret("plex", KEY + "x")        # changed after you looked: the confirmation doesn't apply
        with self.assertRaises(ValueError):
            credstore.confirm("plex", "http://192.0.2.20:32400", old[0][4])
        credstore.set_secret("plex", KEY)
        credstore.confirm("plex", "http://192.0.2.20:32400", credstore.unconfirmed(settings.load())[0][4])
        self.assertEqual(credstore.plex_token_for("http://192.0.2.20:32400"), (KEY, "ok"))
        self.assertEqual(credstore.get_secret("plex"), "")             # gone from where older versions look
        self.assertEqual(credstore.unconfirmed(settings.load()), [])

    def test_looking_a_key_up_never_writes(self):
        credstore.set_secret("emby", KEY)
        credstore.set_secret("jellyfin", '{"fm": 2, "origin": "http://192.0.2.21:8096", "key": "%s"}' % KEY)
        with mock.patch.object(credstore, "set_secret", side_effect=AssertionError("wrote")), \
                mock.patch.object(credstore, "delete_old", side_effect=AssertionError("deleted")):
            self.assertEqual(credstore.media_key_for("emby", "http://192.0.2.21:8096"), ("", "unconfirmed"))
            self.assertEqual(credstore.media_key_for("jellyfin", "http://192.0.2.21:8096"), ("", "unconfirmed"))

    def test_beta3_records_need_confirming_too(self):
        credstore.set_secret("jellyfin", '{"fm": 2, "origin": "http://192.0.2.22:8096", "key": "%s"}' % KEY)
        credstore.migrate_saved_keys(settings.load())
        self.assertEqual(credstore.media_key_for("jellyfin", "http://192.0.2.22:8096"), ("", "unconfirmed"))
        self.assertEqual(credstore.media_key("jellyfin"), KEY)                    # shown as saved, not as JSON

    def test_records_written_by_earlier_betas_need_confirming(self):
        s = settings.load()
        s["jellyfin"].update(enabled=True, url="http://192.0.2.26:8096")
        settings.save(s)
        credstore.set_secret("v2:jellyfin", '{"fm": 2, "origin": "http://192.0.2.26:8096", "key": "%s"}' % KEY)
        self.assertEqual(credstore.media_key_for("jellyfin", "http://192.0.2.26:8096"), ("", "unconfirmed"))
        old = credstore.unconfirmed(settings.load())
        self.assertEqual([n for n, *_ in old], ["jellyfin"])
        credstore.confirm("jellyfin", "http://192.0.2.26:8096", old[0][4])
        self.assertEqual(credstore.media_key_for("jellyfin", "http://192.0.2.26:8096"), (KEY, "ok"))

    def test_going_back_before_030_removes_every_key_it_could_read(self):
        credstore.set_secret("conn:gone-from-settings", KEY)          # a connection a restore could bring back
        credstore.set_secret("plex", KEY)
        credstore.set_media_key("emby", KEY, "http://192.0.2.27:8096")
        self.assertEqual(sorted(credstore.old_names()), ["conn:gone-from-settings", "plex"])
        self.assertEqual(credstore.clear_old_names(), [])
        self.assertEqual(credstore.old_names(), [])
        self.assertEqual(credstore.media_key_for("emby", "http://192.0.2.27:8096"), (KEY, "ok"))   # kept for 0.3

    def test_saved_folders_sharing_the_key_are_dropped_at_start_up(self):
        s = settings.load()
        conn = settings.new_connection("radarr", url="http://192.0.2.28:7878")
        conn["libraries"] = [{"path": f"/data/{KEY[4:16]}", "local": "", "enabled": True},
                             {"path": "/data/movies", "local": r"D:\Movies", "enabled": True}]
        s["connections"].append(conn)
        settings.save(s)
        credstore.set_connection_key(conn["id"], KEY, conn["url"])
        credstore.start_up(settings)
        libs = settings.load()["connections"][-1]["libraries"]
        self.assertEqual([lib["path"] for lib in libs], ["/data/movies"])

    def test_going_back_stops_if_the_keys_cant_be_listed(self):
        with mock.patch.object(credstore, "_memory_only", return_value=False), \
                mock.patch.object(credstore, "_adv", create=True) as adv, \
                mock.patch.object(credstore.ctypes, "get_last_error", return_value=5, create=True):
            adv.CredEnumerateW.return_value = 0
            with self.assertRaises(OSError):
                credstore.clear_old_names()

    def test_folders_sharing_the_key_never_leave_settings_load(self):
        s = settings.load()
        conn = settings.new_connection("sonarr", url="http://192.0.2.29:8989")
        conn["libraries"] = [{"path": f"/tv/{KEY[3:15]}", "local": "", "enabled": True},
                             {"path": "/tv", "local": r"D:\TV", "enabled": True}]
        s["connections"].append(conn)
        settings.save(s)
        credstore.set_connection_key(conn["id"], KEY, conn["url"])
        libs = settings.load()["connections"][-1]["libraries"]          # left out when read...
        self.assertEqual([lib["path"] for lib in libs], ["/tv"])
        self.assertIn(r"D:\TV", settings.library_roots(settings.load()))
        raw = settings.load(filtered=False)["connections"][-1]["libraries"]
        self.assertEqual(len(raw), 2)                                     # ...still in the file...
        credstore.start_up(settings)
        raw = settings.load(filtered=False)["connections"][-1]["libraries"]
        self.assertEqual([lib["path"] for lib in raw], ["/tv"])         # ...and gone for good at start-up

    def test_a_replaced_key_takes_its_folders_with_it(self):
        s = settings.load()
        conn = settings.new_connection("radarr", url="http://192.0.2.31:7878")
        conn["libraries"] = [{"path": f"/m/{KEY[1:13]}", "local": "", "enabled": True},
                             {"path": "/m", "local": r"D:\M", "enabled": True}]
        s["connections"].append(conn)
        settings.save(s)
        credstore.set_connection_key(conn["id"], KEY, conn["url"])
        credstore.set_connection_key(conn["id"], "Brand-New-Key-0000000000000", conn["url"])   # rotated
        raw = settings.load(filtered=False)["connections"][-1]["libraries"]
        self.assertEqual([lib["path"] for lib in raw], ["/m"])

    def test_beta6_site_approvals_are_never_used(self):
        s = settings.load()
        s["report"]["my_sites"] = ["https://mine.example"]
        settings.save(s)
        import json as _j
        from framemedic import paths
        with open(paths.settings_file(), encoding="utf-8") as f:
            d = _j.load(f)
        d["report"]["sites"] = ["https://approved-from-history.example/"]
        with open(paths.settings_file(), "w", encoding="utf-8") as f:
            _j.dump(d, f)
        r = settings.load()["report"]
        self.assertNotIn("sites", r)
        self.assertEqual(r["my_sites"], ["https://mine.example"])

    def test_startup_finishes_an_earlier_clean_up(self):
        credstore.set_media_key("emby", KEY, "http://192.0.2.24:8096")
        credstore.set_secret("emby", KEY)                    # a copy left where older versions look
        credstore.migrate_saved_keys(settings.load())
        self.assertEqual(credstore.get_secret("emby"), "")
        self.assertEqual(credstore.media_key_for("emby", "http://192.0.2.24:8096"), (KEY, "ok"))

    def test_only_keys_in_use_are_offered_for_confirming(self):
        s = settings.load()
        conn = settings.new_connection("sonarr", url="http://192.0.2.25:8989")
        conn["enabled"] = False
        s["connections"].append(conn)
        settings.save(s)
        credstore.set_secret(f"conn:{conn['id']}", KEY)
        self.assertEqual(credstore.unconfirmed(settings.load()), [])

    def test_an_older_version_never_reads_a_new_record(self):
        credstore.set_connection_key("c1", KEY, "http://192.0.2.23:8989")
        self.assertEqual(credstore.get_secret("conn:c1"), "")          # what versions before 0.3.0 read
        credstore.set_secret("conn:c3", KEY)                            # an old key, then entered again
        credstore.set_connection_key("c3", KEY, "http://192.0.2.23:8989")
        self.assertEqual(credstore.get_secret("conn:c3"), "")

    def test_key_and_address_are_one_record(self):
        credstore.set_connection_key("c1", KEY, "http://192.0.2.30:8989")
        raw = credstore.get_secret("v2:conn:c1")
        self.assertEqual(json.loads(raw), {"fm": 3, "origin": "http://192.0.2.30:8989", "key": KEY})
        self.assertEqual(credstore.connection_key("c1"), KEY)               # shown as saved (masked)
        credstore.delete_secret("conn:c1")
        self.assertEqual(credstore.connection_key_for("c1", "http://192.0.2.30:8989"), ("", "missing"))
        with self.assertRaises(ValueError):                                 # no address: nothing saved
            credstore.set_connection_key("c2", KEY, "")
        self.assertEqual(credstore.get_secret("v2:conn:c2"), "")

    def test_addresses_that_never_match(self):
        for bad in ("http://user:pw@192.0.2.1:8989", "http://192.0.2.1:0", "ftp://192.0.2.1", "192.0.2.1:8989"):
            self.assertEqual(credstore.origin_of(bad), "", bad)
        self.assertEqual(credstore.origin_of("HTTP://[::1]:8096/x"), "http://[::1]:8096")
        self.assertEqual(credstore.origin_of("https://Host.Example"), "https://host.example:443")

    def test_startup_never_confirms_a_bare_key(self):
        from framemedic import paths
        with open(os.path.join(paths.sub("state"), "key_origins.json"), "w", encoding="utf-8") as f:
            json.dump({"emby": "http://192.0.2.61:8096"}, f)            # beta.2's record: not trusted either
        credstore.set_secret("emby", KEY)
        credstore.migrate_saved_keys(settings.load())
        self.assertEqual(credstore.media_key_for("emby", "http://192.0.2.61:8096"), ("", "unconfirmed"))

    def test_a_run_never_sends_a_key_to_a_changed_address(self):
        s = settings.load()
        conn = settings.new_connection("sonarr", url="http://192.0.2.40:8989")
        s["connections"].append(conn)
        s["jellyfin"].update(enabled=True, url="http://192.0.2.41:8096")
        settings.save(s)
        credstore.set_connection_key(conn["id"], KEY, conn["url"])
        credstore.set_media_key("jellyfin", KEY, s["jellyfin"]["url"])
        ctx = engine.Context(settings.load())
        self.assertIn(conn["id"], ctx.arrs)
        self.assertEqual([k for k, _ in ctx.media_servers], ["jellyfin"])
        s = settings.load()
        s["connections"][0]["url"] = "http://evil.example:8989"
        s["jellyfin"]["url"] = "http://evil.example:8096"
        settings.save(s)
        ctx = engine.Context(settings.load())
        self.assertEqual(ctx.arrs, {})
        self.assertEqual(ctx.media_servers, [])
        r = health.check_media_server("jellyfin", s["jellyfin"])
        self.assertFalse(r["ok"])
        self.assertIn("address changed", r["problem"])

    def test_separate_data_folders_never_share_keys(self):
        a = credstore._target("plex")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-030b2-other-")
        self.assertNotEqual(a, credstore._target("plex"))
        os.environ.pop("FRAMEMEDIC_HOME")
        self.assertEqual(credstore._target("plex"), "FrameMedic:plex")


class TestRepliesNeverLeakTheKey(unittest.TestCase):
    def test_redirect_error_names_no_address(self):
        import urllib.request
        req = urllib.request.Request("http://192.0.2.70:8096/System/Info", headers={"X-Emby-Token": KEY})
        with self.assertRaises(clients.ApiError) as cm:            # no network: the handler alone
            clients._SameOriginRedirects().redirect_request(req, None, 302, "Found", {},
                                                            f"http://{KEY.lower()}.example/System/Info")
        self.assertNotIn(KEY.lower(), str(cm.exception).lower())
        self.assertIn("redirected", str(cm.exception))
        with mock.patch.object(clients._opener, "open", side_effect=clients.ApiError(f"x {KEY.upper()} y")):
            with self.assertRaises(clients.ApiError) as cm:
                clients.http_json("GET", "http://192.0.2.70:8096/x", {"X-Emby-Token": KEY})
        self.assertNotIn(KEY.lower(), str(cm.exception).lower())

    def test_fields_are_checked_before_shortening(self):
        long_key = "1234567890abcdefABCDEF1234567890"
        self.assertEqual(clients.safe_field(long_key[:30], long_key), "")          # a prefix of the key
        self.assertEqual(clients.safe_field("10.11.0", long_key, clients.VERSION_RE, 40), "10.11.0")
        self.assertEqual(clients.safe_field("Sonarr", long_key), "Sonarr")
        self.assertEqual(clients.safe_field("<a href=x>Sonarr</a>", long_key), "")
        self.assertEqual(clients.safe_field(True, long_key), "")

    def test_paths_with_a_run_of_the_key_are_dropped(self):
        self.assertEqual(clients.safe_path(f"/data/{KEY[3:12]}/tv", KEY), "")
        self.assertEqual(clients.safe_path("/data/tv", KEY), "/data/tv")
        self.assertEqual(clients.safe_path("/data/" + "x" * 500, KEY), "")

    def test_saved_health_results_belong_to_this_version_and_address(self):
        before = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-030b4-")
        try:
            from framemedic import paths
            old = {"c1": {"id": "c1", "name": "Sonarr", "ok": False, "problem": f"that address is {KEY}",
                          "advice": "", "url_id": health.url_id("http://192.0.2.72:8989")}}
            with open(health._state_path(), "w", encoding="utf-8") as f:
                json.dump(old, f)                                        # saved by an earlier version
            self.assertEqual(health.load(), {})
            health.save({"c1": {**old["c1"], "problem": "nothing answered"}})
            s = {"connections": [{"id": "c1", "kind": "sonarr", "enabled": True, "connected": True,
                                  "url": "http://192.0.2.99:8989", "libraries": []}]}
            self.assertEqual(health.failing(s), [])                      # checked another address: not shown
            s["connections"][0]["url"] = "http://192.0.2.72:8989"
            self.assertEqual(len(health.failing(s)), 1)
        finally:
            if before is None:
                os.environ.pop("FRAMEMEDIC_HOME", None)
            else:
                os.environ["FRAMEMEDIC_HOME"] = before

    def test_arr_health_never_echoes_a_key(self):
        conn = {"id": "c9", "kind": "sonarr", "name": "Sonarr", "url": "http://192.0.2.71:8989"}
        for st in ({"appName": KEY, "version": "4.0.1"}, {"appName": "Sonarr", "version": KEY},
                   {"appName": f"Radarr {KEY}", "version": "1"}):
            with mock.patch.object(health.credstore, "connection_key_for", return_value=(KEY, "ok")), \
                    mock.patch.object(health.Arr, "status", return_value=st):
                r = health.check_connection(conn)
            self.assertNotIn(KEY.lower(), json.dumps(r).lower(), st)

    def test_identity_fields_are_validated(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", KEY)
        with mock.patch.object(c, "get", return_value={"Version": KEY, "ServerName": f"srv {KEY.lower()}"}):
            self.assertEqual(c.identity(), {"version": "", "name": ""})
        with mock.patch.object(c, "get", return_value={"Version": "10.11.0", "ServerName": "Den"}):
            self.assertEqual(c.identity(), {"version": "10.11.0", "name": "Den"})
        with mock.patch.object(c, "get", return_value=["not", "a", "dict"]):
            self.assertEqual(c.identity(), {"version": "", "name": ""})

    def test_errors_are_scrubbed(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", KEY)
        with mock.patch.object(clients, "http_json", side_effect=clients.ApiError(f"boom {KEY.upper()} boom")):
            with self.assertRaises(clients.ApiError) as cm:
                c.get("/x")
        self.assertNotIn(KEY.lower(), str(cm.exception).lower())
        with mock.patch.object(clients, "http_json", side_effect=ValueError(f"bad json near {KEY}")):
            with self.assertRaises(clients.ApiError) as cm:
                c.get("/x")
        self.assertNotIn(KEY, str(cm.exception))


class TestReleaseSiteAndName(unittest.TestCase):
    def test_only_the_site_is_kept(self):
        pk = "0123456789abcdef0123456789abcdef"
        for url, site in ((f"https://tracker.example/{pk}/12345", "https://tracker.example/"),
                          (f"https://tracker.example/rss/download/{pk}/1?passkey={pk}", "https://tracker.example/"),
                          ("https://Tracker.Example:8443/details.php?id=7#c", "https://tracker.example:8443/"),
                          ("https://nzb.example/geekseek.php?guid=" + pk, "https://nzb.example/")):
            self.assertEqual(clients.release_site(url), site, url)

    def test_refused(self):
        pk = "0123456789abcdef0123456789abcdef"
        for url in ("http://172.16.0.5:9696/1/details?id=3", "http://localhost/details/1", "http://prowlarr/details/1",
                    "https://a1b2c3d4e5.tracker.example/",
                    "http://10.0.0.2/details/1", "https://u:p@x.example/details/1", "http://localhost./details/1",
                    "http://nas.local./details/1", f"https://{pk}.tracker.example/", "https://a1b2c3d4e5f6a7b8c9.x.example/",
                    "ftp://x.example/", "javascript:alert(1)", "https://x.example:0/", "", None):
            self.assertIsNone(clients.release_site(url), url)

    def test_the_site_comes_from_your_list(self):
        self.assertEqual(clients.configured_site("https://www.indexer.example/", ["indexer.example"]),
                         "https://indexer.example/")
        self.assertIsNone(clients.configured_site("https://evil.example/", ["https://indexer.example"]))
        self.assertIsNone(clients.configured_site("https://notindexer.example/", ["indexer.example"]))
        self.assertIsNone(clients.configured_site(None, ["indexer.example"]))

    def test_release_name(self):
        pk = "0123456789abcdef0123456789abcdef"
        self.assertEqual(clients.release_title("Show.S01E01.1080p.WEB.h264-GRP"), "Show.S01E01.1080p.WEB.h264-GRP")
        for bad in ("https://x.example/dl?apikey=1", "name?r=abc", "a\nb", "x" * 400, None, "", "www.site.example", pk,
                    "Film 2020 " + pk[:24]):
            self.assertEqual(clients.release_title(bad), "", bad)

    def test_nothing_sharing_the_arr_key_is_offered(self):
        arr = clients.Arr("radarr", "http://127.0.0.1:1", KEY, [("/movies", r"D:\Movies")], "Radarr", "c1")
        hist = [{"eventType": "grabbed", "downloadId": "D", "sourceTitle": f"Film.2020.{KEY[:10]}.1080p-GRP",
                 "data": {"indexer": f"Idx{KEY[2:12]}", "nzbInfoUrl": f"https://idx.example/details/{KEY[:12]}"}},
                {"eventType": "downloadFolderImported", "downloadId": "D",
                 "data": {"importedPath": "/movies/Film (2020)/Film.mkv"}}]
        with mock.patch.object(arr, "call", return_value=hist):
            r = arr.release_of(r"D:\Movies\Film (2020)\Film.mkv", 5, [5])
        self.assertEqual(r, {"title": "", "indexer": "", "site": "https://idx.example/"})   # the path is dropped

    def test_a_download_link_gives_only_its_site(self):
        arr = clients.Arr("radarr", "http://127.0.0.1:1", "k", [("/movies", r"D:\Movies")], "Radarr", "c1")
        hist = [{"eventType": "grabbed", "downloadId": "D", "sourceTitle": "https://jackett.example/dl/x?jackett_apikey=1",
                 "data": {"indexer": "Idx", "nzbInfoUrl": "https://prowlarr.example/1/download?apikey=Z&link=y"}},
                {"eventType": "downloadFolderImported", "downloadId": "D",
                 "data": {"importedPath": "/movies/Film (2020)/Film.mkv"}}]
        with mock.patch.object(arr, "call", return_value=hist):
            r = arr.release_of(r"D:\Movies\Film (2020)\Film.mkv", 5, [5])
        self.assertEqual((r["title"], r["site"]), ("", "https://prowlarr.example/"))


class TestBadServerReplies(unittest.TestCase):
    def test_times(self):
        for bad in (12345, None, "", "garbage", "0001-01-01T00:00:00+01:00", "9" * 60):
            self.assertIsNone(clients.parse_server_time(bad), bad)

    def test_malformed_items_are_skipped_and_paging_ends(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", "k", [("/tv", r"D:\TV")])
        calls = []

        def fake_get(path, timeout=120, **p):
            if path == "/Users":
                return [{"Id": "abc123", "Policy": {"IsAdministrator": True}}]
            calls.append(p.get("StartIndex"))
            n = len(calls)
            items = [{"Path": "/tv/S/a.mkv", "DateCreated": 12345},              # numeric time: just unknown
                     "not an item", {"MediaSources": "nope", "Path": 7},
                     {"Path": f"/tv/S/{n}.mkv", "MediaSources": [{"Path": f"/tv/S/{n}.mkv"}]}]
            return {"Items": items, "TotalRecordCount": 10 ** 9 + n * 1000}   # a count that keeps growing
        with mock.patch.object(c, "get", side_effect=fake_get), mock.patch.object(c, "MAX_PAGES", 5):
            with self.assertRaises(clients.ApiError):       # never-ending: "couldn't read it all", flags kept
                c.media_problems([r"D:\TV"], min_age_hours=0)
        self.assertEqual(len(calls), 5)                                          # bounded
        page = {"Items": [{"Path": "/tv/S/a.mkv", "DateCreated": 12345}, "not an item"], "TotalRecordCount": 2}
        with mock.patch.object(c, "get", side_effect=lambda path, **k: fake_get(path) if path == "/Users" else page):
            out = c.media_problems([r"D:\TV"], min_age_hours=0)
        self.assertTrue(any("a.mkv" in k for k in out))
        self.assertTrue(all("shows no" in v for v in out.values()))
        self.assertFalse(c.last_complete)

    def test_an_unreadable_or_endless_reply_is_not_a_complete_answer(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", "k", [("/tv", r"D:\TV")])
        users = [{"Id": "abc", "Policy": {"IsAdministrator": True}}]
        with mock.patch.object(c, "get", side_effect=lambda path, **k: users if path == "/Users" else ["x"]):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"])
        page = {"Items": [{"Path": "/tv/S/a.mkv"}], "TotalRecordCount": 10 ** 6}
        with mock.patch.object(c, "get", side_effect=lambda path, **k: users if path == "/Users" else page), \
                mock.patch.object(c, "MAX_PAGES", 3):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"])
        bad = {"Items": ["not an item", {"Path": "/tv/S/b.mkv", "DateCreated": "x"}], "TotalRecordCount": 2}
        with mock.patch.object(c, "get", side_effect=lambda path, **k: users if path == "/Users" else bad):
            c.media_problems([r"D:\TV"], min_age_hours=0)
        self.assertFalse(c.last_complete)

    def test_a_short_or_odd_count_is_not_a_complete_answer(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", "k", [("/tv", r"D:\TV")])
        users = [{"Id": "abc", "Policy": {"IsAdministrator": True}}]
        for page in ({"Items": [], "TotalRecordCount": 5}, {"Items": [], "TotalRecordCount": "lots"},
                     {"Items": [], "TotalRecordCount": None}, {"Items": [], "TotalRecordCount": -1}):
            with mock.patch.object(c, "get", side_effect=lambda path, page=page, **k: users if path == "/Users" else page):
                with self.assertRaises(clients.ApiError, msg=page):
                    c.media_problems([r"D:\TV"])
        with mock.patch.object(c, "get", side_effect=AssertionError("asked the server")):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"], stop=lambda: True)    # stopped before anything was asked

    def test_stop_ends_the_read(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", "k")
        with mock.patch.object(c, "get", return_value=[]):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"], stop=lambda: True)

    def test_arr_paths_sharing_the_key_are_dropped(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:1", KEY, [("/tv", r"D:\TV")], "Sonarr", "c1")
        self.assertEqual(arr.to_local(f"/tv/Show/{KEY[2:14]}.mkv"), "")
        self.assertEqual(arr.to_local("/tv/Show/a.mkv"), os.path.join(r"D:\TV", "Show", "a.mkv"))

    def test_a_user_id_like_the_key_is_refused(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", KEY)
        with mock.patch.object(c, "get", return_value=[{"Id": KEY[:20], "Policy": {"IsAdministrator": True}}]):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"])

    def test_stop_after_the_last_page_keeps_earlier_flags(self):
        c = clients.MediaBrowser("jellyfin", "http://127.0.0.1:1", "k", [("/tv", r"D:\TV")])
        users = [{"Id": "abc", "Policy": {"IsAdministrator": True}}]
        page = {"Items": [{"Path": "/tv/S/a.mkv"}], "TotalRecordCount": 1}
        asked = []
        with mock.patch.object(c, "get", side_effect=lambda path, **k: users if path == "/Users" else page):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"], stop=lambda: asked.append(1) or len(asked) > 2)

    def test_odd_emby_user_id_is_refused(self):
        c = clients.MediaBrowser("emby", "http://127.0.0.1:1", "k")
        with mock.patch.object(c, "get", return_value=[{"Id": "../System/Configuration?x=", "Policy": {}}]):
            with self.assertRaises(clients.ApiError):
                c.media_problems([r"D:\TV"])


class TestKometaImport(_Home):
    def test_a_token_without_its_address_is_not_imported(self):
        from framemedic.gui import page_connections as pc
        cfg = os.path.join(os.environ["FRAMEMEDIC_HOME"], "config.yml")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write("plex:\n  token: " + KEY + "\n")
        pc.import_kometa_file(cfg)
        self.assertEqual(credstore.plex_token(), "")
        self.assertFalse(settings.load()["plex"]["enabled"])
        with open(cfg, "w", encoding="utf-8") as f:
            f.write("plex:\n  url: http://192.0.2.80:32400\n  token: " + KEY + "\n")
        pc.import_kometa_file(cfg)
        self.assertEqual(credstore.plex_token_for("http://192.0.2.80:32400"), (KEY, "ok"))


class TestSupersededBetas(unittest.TestCase):
    def test_left_out_of_the_version_list(self):
        from framemedic import updater

        def rel(tag):
            return {"tag_name": tag, "draft": False, "prerelease": "-" in tag, "html_url": "https://x.example/",
                    "body": "", "assets": [{"name": "FrameMedic.exe", "size": 1,
                                            "browser_download_url": f"https://github.com/Featherwolf/FrameMedic/releases/download/{tag}/FrameMedic.exe"},
                                           {"name": "FrameMedic.exe.sha256", "size": 1,
                                            "browser_download_url": f"https://github.com/Featherwolf/FrameMedic/releases/download/{tag}/FrameMedic.exe.sha256"}]}
        tags = ["v0.3.0-beta.5", "v0.3.0-beta.4", "v0.3.0-beta.1", "v0.2.0"]
        try:
            got = [r["version"] for r in updater.releases(fetch=lambda: [rel(t) for t in tags])]
        except Exception as e:                       # the release format changed: say so rather than pass
            self.fail(f"couldn't build sample releases: {e}")
        self.assertNotIn("0.3.0-beta.4", got)
        self.assertNotIn("0.3.0-beta.1", got)
        self.assertIn("0.3.0-beta.5", got)


class TestPortableName(unittest.TestCase):
    def _rel(self, names):
        base = "https://github.com/Featherwolf/FrameMedic/releases/download/v0.3.0/"
        return {"tag_name": "v0.3.0", "prerelease": False, "html_url": "https://x.example/", "body": "",
                "assets": [{"name": n, "size": 1, "browser_download_url": base + n} for n in names]}

    def test_prefers_the_portable_name_and_falls_back(self):
        from framemedic import updater
        both = updater.parse_release(self._rel(["FrameMedic-Portable.exe", "FrameMedic-Portable.exe.sha256",
                                                 "FrameMedic.exe", "FrameMedic.exe.sha256"]))
        self.assertTrue(both["exe_url"].endswith("/FrameMedic-Portable.exe"))
        old = updater.parse_release(self._rel(["FrameMedic.exe", "FrameMedic.exe.sha256"]))
        self.assertTrue(old["exe_url"].endswith("/FrameMedic.exe"))
        with self.assertRaises(updater.UpdateError):
            updater.parse_release(self._rel(["FrameMedic-Setup.exe"]))


class TestPortableBackups(_Home):
    def test_an_existing_file_is_never_deleted_and_only_our_backups_are_tidied(self):
        from framemedic import updater
        folder = tempfile.mkdtemp(prefix="fm-portable-")
        cur = os.path.join(folder, "FrameMedic-Portable.exe")
        keep = os.path.join(folder, "FrameMedic-Portable.old.exe")       # a copy you kept
        new = os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (keep, b"yours"), (new, b"new version")):
            with open(p, "wb") as f:
                f.write(data)
        with mock.patch.object(updater, "ensure_verified"):
            backup = updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        self.assertNotEqual(backup, keep)
        with open(keep, "rb") as f:
            self.assertEqual(f.read(), b"yours")
        with open(cur, "rb") as f:
            self.assertEqual(f.read(), b"new version")
        with mock.patch.object(updater, "current_exe", return_value=cur):
            updater.cleanup_after_update()
        self.assertFalse(os.path.exists(backup))                          # ours: tidied
        self.assertTrue(os.path.exists(keep))                             # yours: left alone


class TestPortableUpdateSafety(_Home):
    def test_where_the_one_step_swap_isnt_possible_nothing_changes(self):
        from framemedic import updater
        folder = tempfile.mkdtemp(prefix="fm-swap-")
        cur = os.path.join(folder, "FrameMedic-Portable.exe")
        new = os.path.join(folder, "download.exe")
        for p_, data in ((cur, b"old version"), (new, b"new version")):
            with open(p_, "wb") as f:
                f.write(data)
        for no in ("_hardlink", "_atomic_replace"):
            with mock.patch.object(updater, "ensure_verified"), \
                    mock.patch.object(updater, "_hardlink", return_value=False) if no == "_hardlink" else \
                    mock.patch.object(updater, "_atomic_replace", side_effect=OSError(1, "not supported")):
                with self.assertRaises(updater.UpdateError):
                    updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
            with open(cur, "rb") as f:
                self.assertEqual(f.read(), b"old version")                     # the exe is as it was
            self.assertEqual(sorted(os.listdir(folder)), ["FrameMedic-Portable.exe", "download.exe"])   # download kept

    def test_a_file_named_like_an_old_backup_is_never_swept(self):
        from framemedic import updater
        folder = tempfile.mkdtemp(prefix="fm-sweep-")
        yours = os.path.join(folder, "FrameMedic.old.exe")
        open(yours, "wb").close()
        with mock.patch.object(updater, "current_exe", return_value=os.path.join(folder, "FrameMedic.exe")):
            updater.cleanup_after_update()
        self.assertTrue(os.path.exists(yours))


class TestKometaFoldersAreChecked(_Home):
    def test_kometa_folders_sharing_the_key_are_not_saved(self):
        from framemedic.gui import page_connections as pc
        cfg = os.path.join(os.environ["FRAMEMEDIC_HOME"], "config.yml")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(f"sonarr:\n  url: http://192.0.2.90:8989\n  token: {KEY}\n")
        roots = [{"path": f"/tv/{KEY[2:14]}"}, {"path": "/tv"}]
        with mock.patch.object(pc.Arr, "root_folders", return_value=roots):
            pc.import_kometa_file(cfg)
        libs = settings.load(filtered=False)["connections"][-1]["libraries"]
        self.assertEqual([lib["path"] for lib in libs], ["/tv"])



class TestNewFilesFirst(_Home):
    def test_asked_then_new_then_old_flagged(self):
        con = store.connect()
        now = time.time()
        rows = [("old-flagged", now - 90 * 86400, None), ("new-plain", now - 3600, None),
                ("asked", now - 200 * 86400, "rechecking"), ("old-plain", now - 100 * 86400, None)]
        for k, mt, q in rows:
            con.execute("INSERT INTO files(pkey, path, mtime, queued) VALUES(?,?,?,?)", (k, k, mt, q))
        con.commit()
        ordered = ["old-flagged", "new-plain", "asked", "old-plain"]       # as the warning signs ranked them
        got = engine.asked_then_new_first(con, ordered, now - 7 * 86400)
        self.assertEqual(got, ["asked", "new-plain", "old-flagged", "old-plain"])
        con.close()


try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestConnectionsPage(_Home):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_card_keeps_unsaved_edits_and_never_sends_a_saved_key_elsewhere(self):
        from framemedic.gui import page_connections as pc
        s = settings.load()
        s["jellyfin"].update(enabled=True, url="http://192.0.2.50:8096")
        settings.save(s)
        credstore.set_media_key("jellyfin", KEY, "http://192.0.2.50:8096")
        card = pc.MediaServerCard("jellyfin")
        _KEEP.append(card)
        card.reload(settings.load())
        card.url.setText("http://evil.example:8096")
        card._edited()
        card.reload(settings.load())                                     # a health refresh
        self.assertEqual(card.url.text(), "http://evil.example:8096")    # the edit survives
        with mock.patch.object(pc, "MediaBrowser") as mb, mock.patch.object(pc, "run_job") as rj:
            card.test()
            card.read_folders()
        mb.assert_not_called()
        rj.assert_not_called()
        self.assertIn("address changed", card.status.text())

    def test_read_folders_never_probes_server_paths(self):
        from framemedic.gui import page_connections as pc
        s = settings.load()
        s["folders"] = [{"path": r"D:\Media\TV", "enabled": True}]
        s["jellyfin"].update(enabled=True, url="http://192.0.2.51:8096")
        settings.save(s)
        credstore.set_media_key("jellyfin", KEY, "http://192.0.2.51:8096")
        card = pc.MediaServerCard("jellyfin")
        _KEEP.append(card)
        card.reload(settings.load())
        fake = mock.Mock()
        fake.library_folders.return_value = [r"D:\Media\TV", "/data/tv", r"\\offline-nas\share\movies"]

        def sync_job(owner, fn, *a, on_done=None, **k):
            on_done(fn())
        server = set(fake.library_folders.return_value)

        def trap(real):
            def probe(p):
                if p in server:
                    raise AssertionError(f"probed a server path: {p}")
                return real(p)
            return probe
        with mock.patch.object(pc, "MediaBrowser", return_value=fake), mock.patch.object(pc, "run_job", sync_job), \
                mock.patch("os.path.isdir", side_effect=trap(os.path.isdir)), \
                mock.patch("os.path.exists", side_effect=trap(os.path.exists)):
            card.read_folders()
        self.assertEqual([p["server"] for p in card.pairs()], [r"D:\Media\TV", "/data/tv", r"\\offline-nas\share\movies"])
        self.assertEqual(card.pairs()[0]["local"], "")                  # already a library here
        self.assertEqual(card.pairs()[1]["local"], os.path.normpath(r"D:\Media\TV"))   # same folder name


_FAKE_EXE_VERSION = None


def setUpModule():
    """The tests' exe files are stand-ins without Windows version information."""
    global _FAKE_EXE_VERSION
    from unittest import mock as _mock
    from framemedic import updater as _u
    # the installed stand-in (FrameMedic.exe, FrameMedic-Portable.exe) is this version; any other stand-in (a download) a newer one
    _FAKE_EXE_VERSION = _mock.patch.object(
        _u, "_installed_version",
        side_effect=lambda p: _u.__version__ if __import__("os").path.basename(p).lower() in ("framemedic.exe", "framemedic-portable.exe")
        else "99.9.9")
    _FAKE_EXE_VERSION.start()
    global _FAKE_EXE_KIND                        # stand-ins: an installer by its name, anything else the app
    _FAKE_EXE_KIND = _mock.patch.object(
        _u, "_exe_kind", side_effect=lambda p: "setup" if "setup" in __import__("os").path.basename(p).lower() else "app")
    _FAKE_EXE_KIND.start()
    global _FAKE_VERIFIED                        # hand-made downloads count as checked as they are
    _FAKE_VERIFIED = _testenv.checked_downloads()
    _FAKE_VERIFIED.start()


def tearDownModule():
    _FAKE_EXE_VERSION.stop()
    _FAKE_EXE_KIND.stop()
    _FAKE_VERIFIED.stop()


if __name__ == "__main__":
    unittest.main()

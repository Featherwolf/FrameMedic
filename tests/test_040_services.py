"""0.4.0 #11 SABnzbd and #14 Bazarr (no network: every request is a fake)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, credstore, engine, settings  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from test_replace_rules import CORRUPT, Arr, _Rules  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
NZO = "SABnzbd_nzo_ab12cd34"


def slot(status="Completed", **stages):
    return {"history": {"slots": [{"nzo_id": NZO, "status": status, "fail_message": "",
                                   "stage_log": [{"name": n, "actions": a} for n, a in stages.items()]}]}}


class TestSabnzbd(unittest.TestCase):

    def _sab(self, reply):
        sab = clients.Sabnzbd("http://sab.invalid:8080", KEY)
        self.h = mock.patch.object(clients, "http_json", return_value=reply)
        self.addCleanup(self.h.stop)
        self.call = self.h.start()
        return sab

    def test_a_repaired_download(self):
        sab = self._sab(slot(Download=["Downloaded in 3 minutes<br/>12 articles were missing"],
                             Repair=["[Show] Verified in 4 seconds, repair is required", "[Show] Repaired in 9 seconds"]))
        self.assertEqual(sab.download_report(NZO), {"failed": False, "repaired": True, "missing": 12})
        method, url = self.call.call_args[0][:2]
        self.assertEqual(method, "GET")
        self.assertTrue(url.startswith("http://sab.invalid:8080/api?"))
        for part in ("mode=history", f"nzo_ids={NZO}", "output=json", f"apikey={KEY}"):
            self.assertIn(part, url)

    def test_a_clean_and_a_failed_download(self):
        self.assertEqual(self._sab(slot(Repair=["[Show] Quick Check OK"])).download_report(NZO),
                         {"failed": False, "repaired": False, "missing": 0})
        self.h.stop()
        self.assertTrue(self._sab(slot("Failed")).download_report(NZO)["failed"])

    def test_not_in_its_history_or_not_its_id(self):
        self.assertIsNone(self._sab({"history": {"slots": []}}).download_report(NZO))
        self.assertIn("archive=1", self.call.call_args[0][1])          # (looked for in the archive too)
        for bad in (None, "", "abc", "SABnzbd_nzo_x/../y", "SABnzbd_nzo_" + "a" * 81):
            self.assertIsNone(clients.Sabnzbd("http://sab.invalid", KEY).download_report(bad))

    def test_a_wrong_key_says_so_without_the_key(self):
        sab = self._sab({"status": False, "error": "API Key Incorrect"})
        with self.assertRaisesRegex(ApiError, "full API key"):
            sab.test()
        self.h.stop()
        with mock.patch.object(clients, "http_json", side_effect=ApiError(f"GET history -> {KEY}", 500)):
            with self.assertRaises(ApiError) as e:
                sab.test()
        self.assertNotIn(KEY, str(e.exception))


class TestNoKeyInAnAddressError(unittest.TestCase):

    def test_an_address_without_http_never_shows_the_key(self):
        for url in ("nas/sabnzbd", "sab.example.invalid", ""):
            with self.assertRaises(ApiError) as e:
                clients.Sabnzbd(url, KEY).test()
            self.assertNotIn(KEY, str(e.exception))
            self.assertIn("not a usable address", str(e.exception))


class TestBazarr(unittest.TestCase):

    def test_series_and_movies(self):
        bz = clients.Bazarr("http://bazarr.invalid:6767/", KEY)
        with mock.patch.object(clients, "http_json", return_value=None) as h:
            bz.search("sonarr", 12)
            bz.search("radarr", 34)
        (m1, u1, h1), (m2, u2, _h2) = [c[0][:3] for c in h.call_args_list]
        self.assertEqual((m1, u1), ("PATCH", "http://bazarr.invalid:6767/api/series?seriesid=12&action=search-missing"))
        self.assertEqual((m2, u2), ("PATCH", "http://bazarr.invalid:6767/api/movies?radarrid=34&action=search-missing"))
        self.assertEqual(h1, {"X-API-KEY": KEY})
        with mock.patch.object(clients, "http_json", return_value={"data": {"bazarr_version": "1.6.3"}}):
            self.assertTrue(bz.test())
        for odd in (None, {}, [], {"data": {}}):
            with mock.patch.object(clients, "http_json", return_value=odd):
                self.assertFalse(bz.test())
        for kind, i in (("sonarr", 0), ("sonarr", "12"), ("lidarr", 1)):
            with self.assertRaises(ApiError):
                bz.search(kind, i)


class GrabArr(Arr):
    def find_grab(self, path, parent_id, item_ids, file_id=None):
        return {"downloadId": NZO, "eventType": "grabbed"}


class FakeSab:
    def __init__(self, report=None, fail=False):
        self.report, self.fail, self.asked = report, fail, []

    def download_report(self, nzo):
        self.asked.append(nzo)
        if self.fail:
            raise ApiError("GET history -> no answer (timed out)")
        return self.report


class TestInTheEngine(_Rules):

    def test_the_replacement_s_note_says_what_sabnzbd_saw(self):
        self.arr = GrabArr(self.files)
        self.ctx.arrs = {"c1": self.arr}
        self.ctx.sab = FakeSab({"failed": False, "repaired": True, "missing": 3})
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        self.assertIn("SABnzbd had to repair its download; 3 article(s) were missing", out[0]["note"])
        self.assertEqual(self.ctx.sab.asked, [NZO])

    def test_sabnzbd_not_answering_changes_nothing(self):
        self.ctx.sab = FakeSab(fail=True)
        self.assertIsNone(engine.download_note(self.ctx, {"downloadId": NZO}))
        self.ctx.sab = FakeSab({"failed": True, "repaired": False, "missing": 0})
        self.assertEqual(engine.download_note(self.ctx, {"downloadId": NZO}), "SABnzbd marked its download failed")
        self.assertIsNone(engine.download_note(self.ctx, "legacy"))

    def test_bazarr_only_with_one_sonarr(self):
        asked = []

        class FakeBazarr:
            def search(self, kind, item):
                asked.append((kind, item))
        self.ctx.bazarr = FakeBazarr()
        a = {"id": 1, "service": "c1", "parent_id": 7}
        self.assertTrue(engine.bazarr_search(self.ctx, a))
        self.assertEqual(asked, [("sonarr", 7)])
        two = settings.new_connection("sonarr")
        two["id"] = "c9"
        self.ctx.settings["connections"].append(two)
        self.assertFalse(engine.bazarr_search(self.ctx, a))
        self.assertEqual(len(asked), 1)

    def test_bazarr_is_asked_with_nothing_held_open(self):
        seen = []
        con = self.con

        class Watch:
            def search(self, kind, item):
                seen.append(con.in_transaction)
        self.ctx.bazarr = Watch()
        con.execute("UPDATE files SET queued=NULL")          # (a write in progress, as when verifying)
        self.assertTrue(con.in_transaction)
        engine.after_verified(con, self.ctx, {"id": 1, "service": "c1", "parent_id": 7})
        self.assertEqual(seen, [False])

    def test_bazarr_not_answering_changes_nothing(self):
        class Down:
            def search(self, kind, item):
                raise ApiError("PATCH series -> HTTP 500 Internal Server Error", 500)
        self.ctx.bazarr = Down()
        self.assertFalse(engine.bazarr_search(self.ctx, {"id": 1, "service": "c1", "parent_id": 7}))

    def test_a_url_base_never_hides_ordinary_names(self):
        s = settings.load()
        s["sabnzbd"].update(enabled=True, url="http://nas.invalid:8080/sab")
        s["bazarr"].update(enabled=True, url="http://nas.invalid:6767/bazarr")
        settings.save(s)
        self.assertFalse(clients.shares_saved_key("D:\\TV\\Chilling Adventures of Sabrina\\S01E01.mkv", strict=True))
        self.assertFalse(engine._shares_key("D:\\TV\\bazarr-like show\\x.mkv"))

    def test_the_note_without_blocklisting(self):
        self.ctx.settings["arr"]["blocklist_first"] = False
        self.ctx.cfg.setdefault("arr", {})["blocklist_first"] = False
        self.arr = GrabArr(self.files)
        self.ctx.arrs = {"c1": self.arr}
        self.ctx.sab = FakeSab({"failed": False, "repaired": True, "missing": 0})
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertIn("SABnzbd had to repair its download", out[0]["note"])
        self.assertNotIn(("blocklist",), self.arr.writes)            # (nothing blocklisted on this path)

    def test_their_keys_are_screened_and_stripped_like_others(self):
        s = settings.load()
        names = [n for n, _l, _u in credstore.key_names(s)]
        self.assertIn("sabnzbd", names)
        self.assertIn("bazarr", names)
        self.assertFalse(settings.DEFAULTS["sabnzbd"]["enabled"])
        self.assertFalse(settings.DEFAULTS["bazarr"]["enabled"])


if __name__ == "__main__":
    unittest.main()

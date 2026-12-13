"""0.4.0 #8: the framemedic-corrupt tag in Sonarr/Radarr (no network: every server is a fake)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, engine, settings  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from test_replace_rules import Arr, _Rules  # noqa: E402


class FakeServer:
    """Sonarr/Radarr's tag and editor endpoints, recording every write."""

    def __init__(self, kind="sonarr", tags=None, items=None):
        self.kind, self.tags = kind, list(tags or [])
        self.items = items if items is not None else [{"id": i, "tags": []} for i in (1, 2, 3)]
        self.writes = []

    def call(self, method, path, body=None, _timeout=60, **params):
        if (method, path) == ("GET", "/tag"):
            return self.tags
        if (method, path) == ("POST", "/tag"):
            self.writes.append(("new tag", body["label"]))
            self.tags.append({"id": 7, "label": body["label"]})
            return {"id": 7, "label": body["label"]}
        if method == "GET" and path in ("/series", "/movie"):
            return self.items
        if method == "PUT" and path.endswith("/editor"):
            self.writes.append((path, body["applyTags"], body.get("seriesIds") or body.get("movieIds"), body["tags"]))
            return []
        raise AssertionError((method, path))


def client(server):
    a = clients.Arr(server.kind, f"http://{server.kind}.invalid:8989", "k" * 32)
    a.call = server.call
    return a


class TestTheTagInSonarrRadarr(unittest.TestCase):

    def test_added_where_missing_and_removed_from_the_rest(self):
        s = FakeServer(tags=[{"id": 7, "label": "framemedic-corrupt"}, {"id": 2, "label": "4k"}],
                       items=[{"id": 1, "tags": [7]}, {"id": 2, "tags": [2]}, {"id": 3, "tags": [7, 2]}])
        self.assertEqual(client(s).set_tag("framemedic-corrupt", {1, 2}), 2)
        self.assertEqual(s.writes, [("/series/editor", "remove", [3], [7]), ("/series/editor", "add", [2], [7])])

    def test_an_item_deleted_there_isn_t_sent(self):
        s = FakeServer(tags=[{"id": 7, "label": "framemedic-corrupt"}])
        client(s).set_tag("framemedic-corrupt", {1, 99})
        self.assertEqual(s.writes, [("/series/editor", "add", [1], [7])])

    def test_radarr_uses_its_movie_editor(self):
        s = FakeServer("radarr", tags=[{"id": 7, "label": "framemedic-corrupt"}])
        client(s).set_tag("framemedic-corrupt", {3})
        self.assertEqual(s.writes, [("/movie/editor", "add", [3], [7])])

    def test_the_tag_is_made_only_when_something_needs_it(self):
        s = FakeServer()
        self.assertEqual(client(s).set_tag("framemedic-corrupt", set()), 0)
        self.assertEqual(s.writes, [])
        client(s).set_tag("framemedic-corrupt", {1})
        self.assertEqual(s.writes, [("new tag", "framemedic-corrupt"), ("/series/editor", "add", [1], [7])])

    def test_nothing_is_written_when_it_s_already_right(self):
        s = FakeServer(tags=[{"id": 7, "label": "framemedic-corrupt"}], items=[{"id": 1, "tags": [7]}])
        self.assertEqual(client(s).set_tag("framemedic-corrupt", {1}), 0)
        self.assertEqual(s.writes, [])

    def test_only_adds_when_told_to_keep_the_others(self):
        s = FakeServer(tags=[{"id": 7, "label": "framemedic-corrupt"}], items=[{"id": 1, "tags": [7]}, {"id": 2}])
        client(s).set_tag("framemedic-corrupt", {2}, remove_others=False)
        self.assertEqual(s.writes, [("/series/editor", "add", [2], [7])])


class TagArr(Arr):
    """The rules' Sonarr stand-in, one series per file, recording the tags it's asked for."""

    def __init__(self, files, **kw):
        super().__init__(files, **kw)
        self.asked, self.fail_match = [], set()

    def match(self, path):
        if path in self.fail_match:
            raise ApiError("unreachable")
        m = super().match(path)
        m["parent_id"] = 1 + self.files.index(path)
        return m

    def set_tag(self, label, ids, remove_others=True, keep=()):
        self.asked.append((label, set(ids), remove_others))
        self.kept = set(keep)
        return len(ids)


class TestBrokenItemsAreTagged(_Rules):

    def setUp(self):
        super().setUp()
        self.arr = TagArr(self.files)
        self.ctx.arrs = {"c1": self.arr}
        self.ctx.cfg.setdefault("arr", {})["tag_broken"] = True
        self.con.execute("UPDATE files SET verdict='ok'")
        self.con.execute("UPDATE files SET verdict='corrupt' WHERE path=?", (self.files[1],))
        self.con.commit()

    def test_off_by_default(self):
        self.assertFalse(settings.DEFAULTS["arr"]["tag_broken"])
        self.ctx.cfg["arr"]["tag_broken"] = False
        self.assertEqual(engine.sync_broken_tags(self.con, self.ctx), 0)
        self.assertEqual(self.arr.asked, [])

    def test_the_broken_file_s_series_and_open_replacements(self):
        self.con.execute("INSERT INTO actions (pkey, path, status, service, parent_id, created) "
                         "VALUES ('k', 'x', 'pending', 'c1', 9, 0)")
        self.con.execute("INSERT INTO actions (pkey, path, status, service, parent_id, created) "
                         "VALUES ('k2', 'y', 'verified', 'c1', 8, 0)")       # done: no tag
        self.con.commit()
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(self.arr.asked, [("framemedic-corrupt", {2, 9}, True)])

    def test_when_a_file_can_t_be_matched_tags_are_only_added(self):
        self.arr.ambiguous = True
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(self.arr.asked, [("framemedic-corrupt", set(), False)])

    def test_a_connection_that_errors_is_left_alone(self):
        self.arr.fail_match = {self.files[1]}
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(self.arr.asked, [])

    def test_never_from_an_imported_database_s_results(self):
        self.con.execute("UPDATE files SET imported=1 WHERE path=?", (self.files[1],))
        self.con.commit()
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(self.arr.asked, [("framemedic-corrupt", set(), True)])

    def test_not_a_file_you_marked_fine(self):
        self.con.execute("UPDATE files SET user_override='ignore' WHERE path=?", (self.files[1],))
        self.con.commit()
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(self.arr.asked, [("framemedic-corrupt", set(), True)])

    def test_a_server_that_doesn_t_answer_is_asked_nothing_more(self):
        self.con.execute("UPDATE files SET verdict='corrupt'")
        self.con.commit()
        calls = []

        def down(path):
            calls.append(path)
            raise ApiError("unreachable")
        self.arr.match = down
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual((len(calls), self.arr.asked), (1, []))

    def test_one_server_under_two_addresses_keeps_both_tags(self):
        twin = TagArr(self.files)
        self.arr.url, twin.url = "http://sonarr.invalid:8989", "http://203.0.113.7:8989"
        self.ctx.arrs = {"c1": self.arr, "c2": twin}
        self.con.execute("INSERT INTO actions (pkey, path, status, service, parent_id, created) "
                         "VALUES ('k', 'x', 'pending', 'c2', 9, 0)")
        self.con.commit()
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual((self.arr.kept, twin.kept), ({2, 9}, {2, 9}))
        s = FakeServer(tags=[{"id": 7, "label": "framemedic-corrupt"}],
                       items=[{"id": 2, "tags": [7]}, {"id": 9, "tags": [7]}, {"id": 4, "tags": [7]}])
        client(s).set_tag("framemedic-corrupt", {2}, keep={2, 9})
        self.assertEqual(s.writes, [("/series/editor", "remove", [4], [7])])

    def test_a_finished_run_isn_t_made_to_look_paused(self):
        class Ends:
            reason = None

            def expired(self):
                self.reason = "hours"
                return False
        b = Ends()
        engine.sync_broken_tags(self.con, self.ctx, b)
        self.assertIsNone(b.reason)

    def test_out_of_time_sends_nothing(self):
        class Spent:
            reason = None

            def expired(self):
                return True
        self.assertEqual(engine.sync_broken_tags(self.con, self.ctx, Spent()), 0)
        self.assertEqual(self.arr.asked, [])

    def test_a_server_error_doesn_t_stop_the_others(self):
        class Down(TagArr):
            def set_tag(self, *a, **k):
                raise ApiError("unreachable")
        other = TagArr(self.files)
        self.ctx.arrs = {"c0": Down(self.files), "c1": self.arr, "c2": other}
        for i, a in enumerate(self.ctx.arrs.values()):
            a.url = f"http://server{i}.invalid"
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(len(self.arr.asked) + len(other.asked), 2)

    def test_one_server_added_twice_is_tagged_once(self):
        twin = TagArr(self.files)
        self.arr.url, twin.url = "http://sonarr.invalid:8989", "http://SONARR.invalid:8989/"
        self.ctx.arrs = {"c1": self.arr, "c2": twin}
        self.con.execute("INSERT INTO actions (pkey, path, status, service, parent_id, created) "
                         "VALUES ('k', 'x', 'pending', 'c2', 9, 0)")
        self.con.commit()
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual((self.arr.asked, twin.asked), ([("framemedic-corrupt", {2, 9}, True)], []))


class CfServer:
    """Sonarr/Radarr's custom format and quality profile endpoints, recording every write."""

    def __init__(self, cfs=None, profiles=None, no_formats=False):
        self.cfs = list(cfs or [])
        self.profiles = profiles if profiles is not None else [
            {"id": 1, "name": "HD-1080p", "minFormatScore": 0, "formatItems": [{"format": 3, "name": "x", "score": 5}]},
            {"id": 2, "name": "Ultra-HD", "formatItems": []}]
        self.no_formats, self.writes = no_formats, []

    def call(self, method, path, body=None, _timeout=60, **params):
        if (method, path) == ("GET", "/customformat"):
            if self.no_formats:
                raise ApiError("HTTP error", getattr(self, "status", 404))
            return self.cfs
        if (method, path) == ("POST", "/customformat"):
            self.writes.append(("format", body))
            self.cfs.append({**body, "id": 40})
            return {**body, "id": 40}
        if (method, path) == ("GET", "/qualityprofile"):
            return self.profiles
        if method == "PUT" and path.startswith("/qualityprofile/"):
            self.writes.append(("profile", int(path.rsplit("/", 1)[1]), body["formatItems"], body.get("name")))
            return body
        raise AssertionError((method, path))


class TestAvoidAReleaseGroup(unittest.TestCase):

    def _client(self, server, kind="sonarr"):
        a = clients.Arr(kind, "http://sonarr.invalid:8989", "k" * 32)
        a.call = server.call
        return a

    def test_only_plain_names_are_kept(self):
        for good in ("FLUX", "NTb", "d3g", "SPARKS", "Tigole (QxR)", "EVO-x"):
            self.assertEqual(clients.clean_name(good), good)
        for bad in ("", " ", "<b>x</b>", "a/b", "http://x", "x" * 31, "A" * 24, "-x", None, 7, "line\nbreak",
                    "203.0.113.20", "198.51.100.5 (Jackett)", "grp 203.0.113.5", "localhost"):
            self.assertIsNone(clients.clean_name(bad), bad)
        self.assertIsNone(clients.clean_name("kkkkkkkkkk", "k" * 32))                    # (part of the key)

    def test_it_first_only_says_what_it_would_change(self):
        s = CfServer()
        p = self._client(s).avoid_group("FLUX")
        self.assertEqual(s.writes, [])
        self.assertEqual((p["format"], p["pattern"], p["new"]), ("FrameMedic avoid FLUX", "^FLUX$", True))
        self.assertEqual(p["profiles"], [(1, "HD-1080p", 0), (2, "Ultra-HD", 0)])

    def test_then_exactly_that_change(self):
        s = CfServer()
        r = self._client(s).avoid_group("EVO-x", [1])                                     # only the profile shown
        self.assertEqual((r["added"], r["changed"], r["error"]), (True, 1, None))
        kind, cf = s.writes[0]
        self.assertEqual(kind, "format")
        self.assertEqual(cf["specifications"][0]["implementation"], "ReleaseGroupSpecification")
        self.assertEqual(cf["specifications"][0]["fields"], [{"name": "value", "value": "^EVO\\-x$"}])
        self.assertEqual(s.writes[1], ("profile", 1, [{"format": 3, "name": "x", "score": 5},
                                                     {"format": 40, "name": "FrameMedic avoid EVO-x",
                                                      "score": clients.AVOID_SCORE}], "HD-1080p"))
        self.assertEqual(len(s.writes), 2)

    def test_an_existing_format_is_reused_and_a_set_score_left_alone(self):
        s = CfServer(cfs=[{"id": 9, "name": "FrameMedic avoid FLUX"}],
                     profiles=[{"id": 1, "name": "A", "formatItems": [{"format": 9, "score": clients.AVOID_SCORE}]},
                               {"id": 2, "name": "B", "formatItems": [{"format": 9, "score": 0}]}])
        a = self._client(s)
        self.assertFalse(a.avoid_group("FLUX")["new"])
        a.avoid_group("FLUX", [1, 2])
        self.assertEqual(s.writes, [("profile", 2, [{"format": 9, "score": clients.AVOID_SCORE}], "B")])

    def test_a_failure_half_way_says_what_was_done(self):
        s = CfServer()
        real = s.call

        def call(method, path, body=None, **k):
            if path == "/qualityprofile/2":
                raise ApiError("PUT qualityprofile -> HTTP 400", 400)
            return real(method, path, body, **k)
        s.call = call
        r = self._client(s).avoid_group("FLUX", [1, 2])
        self.assertEqual((r["added"], r["changed"]), (True, 1))
        self.assertIn("HTTP 400", r["error"])

    def test_no_custom_formats_and_odd_names_are_refused(self):
        with self.assertRaisesRegex(ApiError, "Sonarr v4"):
            self._client(CfServer(no_formats=True)).avoid_group("FLUX")
        s = CfServer(no_formats=True)
        s.status = 401
        with self.assertRaises(ApiError) as e:
            self._client(s).avoid_group("FLUX")
        self.assertNotIn("Sonarr v4", str(e.exception))
        with self.assertRaises(ApiError):
            self._client(CfServer()).avoid_group("a/b")


class GroupArr(Arr):
    def match(self, path):
        m = super().match(path)
        m["release_group"] = "FLUX"
        return m


class TestReleaseGroupsAreCounted(_Rules):

    def test_a_replacement_records_its_group_and_they_re_counted(self):
        from test_replace_rules import CORRUPT
        self.ctx.arrs = {"c1": GroupArr(self.files)}
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        a = self.con.execute("SELECT release_group FROM actions WHERE id=?", (out[0]["action_id"],)).fetchone()
        self.assertEqual(a["release_group"], "FLUX")
        for status, group in (("verified", "flux"), ("restored", "FLUX"), ("verified", "NTb")):
            self.con.execute("INSERT INTO actions (pkey, path, status, service, release_group, created) "
                             "VALUES ('k', 'x', ?, 'c1', ?, 0)", (status, group))
        self.con.commit()
        g = engine.release_groups(self.con)
        self.assertEqual([(x["group"], x["count"]) for x in g], [("FLUX", 2), ("NTb", 1)])   # restored: not counted
        self.assertEqual(g[0]["services"], {"c1"})

    def test_the_dialog_lists_them(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from framemedic.gui.dialog_groups import ReleaseGroupsDialog
        self.con.execute("INSERT INTO actions (pkey, path, status, service, release_group, created) "
                         "VALUES ('k', 'x', 'verified', 'c1', 'FLUX', 0)")
        self.con.commit()
        d = ReleaseGroupsDialog(self.con, self.ctx)
        self.assertEqual(d.t.rowCount(), 1)
        self.assertFalse(d.avoid_btn.isEnabled())
        d.t.selectRow(0)
        self.assertTrue(d.avoid_btn.isEnabled())
        self.assertEqual(d._arrs(d._group()), [])          # (the stand-in can't change anything)
        d.deleteLater()
        app.processEvents()

    def test_it_can_t_be_closed_or_freed_while_it_works(self):
        import threading
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from unittest import mock
        from framemedic.gui import dialog_groups, page_replacements
        from framemedic.gui.worker import run_job
        page = page_replacements.ReplacementsPage(lambda: self.con, lambda: self.ctx)
        go = threading.Event()
        shown = []
        with mock.patch.object(dialog_groups.ReleaseGroupsDialog, "exec", lambda d: shown.append(d)):
            page.show_groups()
            first = shown[0]
            job = run_job(first, go.wait, 5, key="groups-apply")
            first.setVisible(True)
            first.reject()
            self.assertTrue(first.isVisible())                       # not closed while it makes changes
            page.show_groups()                                       # and not freed: its thread still runs
            app.processEvents()
            self.assertTrue(job.isRunning())
            first.objectName()                                       # (still alive)
            go.set()
            job.wait(5000)
            app.processEvents()
            page.show_groups()                                       # now the finished one can go
        first.reject()
        page.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()

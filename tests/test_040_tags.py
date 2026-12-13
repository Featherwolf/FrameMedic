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
        self.assertEqual(s.writes, [("/series/editor", "add", [2], [7]), ("/series/editor", "remove", [3], [7])])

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

    def set_tag(self, label, ids, remove_others=True):
        self.asked.append((label, set(ids), remove_others))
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
        self.arr.fail_match = {self.files[1]}
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(self.arr.asked, [("framemedic-corrupt", set(), False)])

    def test_a_server_error_doesn_t_stop_the_others(self):
        class Down(TagArr):
            def set_tag(self, *a, **k):
                raise ApiError("unreachable")
        other = TagArr(self.files)
        self.ctx.arrs = {"c0": Down(self.files), "c1": self.arr, "c2": other}
        engine.sync_broken_tags(self.con, self.ctx)
        self.assertEqual(len(self.arr.asked) + len(other.asked), 2)


if __name__ == "__main__":
    unittest.main()

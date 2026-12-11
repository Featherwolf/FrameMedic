"""Report broken download: a read-only lookup of where a replacement's new copy came from, and a release-page
link that is safe to open (never the download link, never an API key)."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framemedic import clients, engine

SECRET = "s3cr3tIndexerKey99"


class TestReleasePageUrl(unittest.TestCase):
    def test_keeps_a_plain_details_page(self):
        self.assertEqual(clients.release_page_url("https://indexer.example/details/abc123"),
                         "https://indexer.example/details/abc123")
        self.assertEqual(clients.release_page_url("https://tracker.example/torrents.php?id=42"),
                         "https://tracker.example/torrents.php?id=42")

    def test_refuses_key_like_values_and_credentials(self):
        # since beta.2 a link with anything but a plain id isn't "cleaned": it isn't offered at all
        for url in (f"https://indexer.example/details/abc?apikey={SECRET}&id=5",
                    f"https://indexer.example/details/abc?r={SECRET}&passkey={SECRET}&id=5",
                    f"https://user:{SECRET}@indexer.example/details/abc?id=5",
                    f"https://indexer.example/details/abc?id=5&token={SECRET}#c"):
            self.assertIsNone(clients.release_page_url(url), url)
        self.assertEqual(clients.release_page_url("https://indexer.example/details/abc?id=5#c"),
                         "https://indexer.example/details/abc?id=5")

    def test_refuses_download_and_api_links(self):
        for url in (f"https://indexer.example/api?t=get&id=1&apikey={SECRET}",
                    f"https://indexer.example/getnzb/abc.nzb?r={SECRET}",
                    "https://tracker.example/download/123.torrent",
                    "https://prowlarr.example/1/download?link=x",
                    "https://indexer.example/api/v1/details/abc",
                    "javascript:alert(1)", "file:///C:/x", "ftp://host/x", "", None, "not a url", "https://"):
            self.assertIsNone(clients.release_page_url(url), url)


def _history(new_remote, info_url):
    return [{"eventType": "grabbed", "downloadId": "D1", "sourceTitle": "Show.S01E01.1080p.WEB-GRP",
             "data": {"indexer": "SomeIndexer", "nzbInfoUrl": info_url,
                      "downloadUrl": f"https://indexer.example/api?t=get&id=1&apikey={SECRET}"}},
            {"eventType": "downloadFolderImported", "downloadId": "D1", "data": {"importedPath": new_remote}}]


class TestReleaseOf(unittest.TestCase):
    def setUp(self):
        self.arr = clients.Arr("sonarr", "http://127.0.0.1:1", "k", [("/tv", r"D:\TV")], "Sonarr", "c1")

    def test_finds_the_release_and_never_the_download_link(self):
        with mock.patch.object(self.arr, "call", return_value=_history(
                "/tv/Show/Season 01/Show - S01E01.mkv", "https://indexer.example/details/abc")):
            r = self.arr.release_of(r"D:\TV\Show\Season 01\Show - S01E01.mkv", 7, [70])
        self.assertEqual(r, {"title": "Show.S01E01.1080p.WEB-GRP", "indexer": "SomeIndexer",
                             "url": "https://indexer.example/details/abc"})
        self.assertNotIn(SECRET, json.dumps(r))

    def test_no_page_link_still_gives_the_release_name(self):
        with mock.patch.object(self.arr, "call", return_value=_history(
                "/tv/Show/Season 01/Show - S01E01.mkv", None)):
            r = self.arr.release_of(r"D:\TV\Show\Season 01\Show - S01E01.mkv", 7, [70])
        self.assertIsNone(r["url"])
        self.assertEqual(r["title"], "Show.S01E01.1080p.WEB-GRP")

    def test_no_history_is_a_plain_message(self):
        with mock.patch.object(self.arr, "call", return_value=[]):
            r = self.arr.release_of(r"D:\TV\Show\Season 01\Show - S01E01.mkv", 7, [70])
        self.assertIsInstance(r, str)
        self.assertIn("Sonarr", r)

    def test_engine_lookup_is_read_only_and_needs_a_connection(self):
        ctx = mock.Mock(arrs={})
        self.assertIn("isn't connected", engine.release_of_action(ctx, {"id": 1, "new_path": "x", "service": "c1"}))
        self.assertIn("no downloaded copy", engine.release_of_action(ctx, {"id": 1, "new_path": None}))
        arr = mock.Mock(spec=["release_of", "name"])
        arr.name = "Sonarr"
        arr.release_of.return_value = {"title": "T", "indexer": "I", "url": None}
        ctx = mock.Mock(arrs={"c1": arr})
        r = engine.release_of_action(ctx, {"id": 1, "new_path": r"D:\x.mkv", "service": "c1", "parent_id": 7,
                                           "item_ids": "[70]"})
        self.assertEqual(r["title"], "T")
        arr.release_of.assert_called_once_with(r"D:\x.mkv", 7, [70])
        self.assertEqual(arr.mock_calls, [mock.call.release_of(r"D:\x.mkv", 7, [70])])   # nothing else asked


try:
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
_KEEP = []


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestReportButton(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-report-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_enabled_only_for_one_downloaded_replacement(self):
        from framemedic import settings, store
        from framemedic.gui.page_replacements import ReplacementsPage
        con = store.connect()
        _KEEP.append(con)
        ins = "INSERT INTO actions(pkey, path, label, status, created, service, new_path) VALUES(?,?,?,?,?,?,?)"
        con.execute(ins, ("a", r"D:\L\A.mkv", "Has new copy", "needs_attention", time.time(), "c1", r"D:\L\A2.mkv"))
        con.execute(ins, ("b", r"D:\L\B.mkv", "No new copy", "pending", time.time(), "c1", None))
        con.execute(ins, ("c", r"D:\L\C.mkv", "Held", "held", time.time(), None, None))
        con.commit()
        page = ReplacementsPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        page.filter.setCurrentIndex(page.filter.count() - 1)      # Everything
        page.reload()
        self.assertFalse(page.report_btn.isEnabled())
        sm = page.acts.selectionModel()
        for r in range(page.acts.rowCount()):
            sm.clearSelection()
            sm.select(page.acts.model().index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
            self.assertEqual(page.report_btn.isEnabled(), page.acts.item(r, 1).text() == "Has new copy",
                             page.acts.item(r, 1).text())
        sm.select(page.acts.model().index(0, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        sm.select(page.acts.model().index(1, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        self.assertFalse(page.report_btn.isEnabled())         # one at a time

    def test_result_dialog_offers_the_page_and_never_a_key(self):
        from framemedic import settings, store
        from framemedic.gui import page_replacements as pr
        con = store.connect()
        _KEEP.append(con)
        page = pr.ReplacementsPage(lambda: con, lambda: engine.Context(settings.load()))
        _KEEP.append(page)
        seen = {}
        def fake_choose(parent, title, text, options, **kw):
            seen.update(text=text, options=options)
            return None
        opened = []
        with mock.patch.object(pr, "choose", fake_choose):
            page._show_release({"title": "Rel.Name-GRP", "indexer": "Idx", "url": "https://indexer.example/details/a"})
        self.assertEqual(seen["options"], ["Allow indexer.example and open", "Copy release name"])   # a new site
        with mock.patch.object(pr, "choose", lambda *a, **k: 0), \
                mock.patch("PySide6.QtGui.QDesktopServices.openUrl", side_effect=lambda u: opened.append(u.toString())):
            page._show_release({"title": "Rel.Name-GRP", "indexer": "Idx", "url": "https://indexer.example/details/a"})
        self.assertEqual(opened, ["https://indexer.example/details/a"])
        self.assertIn("indexer.example", settings.load()["report"]["sites"])                       # remembered
        with mock.patch.object(pr, "choose", fake_choose):
            page._show_release({"title": "Rel.Name-GRP", "indexer": "Idx", "url": "https://indexer.example/details/a"})
        self.assertEqual(seen["options"], ["Open release page", "Copy release name"])
        self.assertIn("indexer.example", seen["text"])                      # the site only
        self.assertNotIn("/details/a", seen["text"])
        with mock.patch.object(pr, "choose", fake_choose):
            page._show_release({"title": "Rel.Name-GRP", "indexer": "Idx", "url": None})
        self.assertEqual(seen["options"], ["Copy release name"])


if __name__ == "__main__":
    unittest.main()

"""0.4.0: optional Sonarr/Radarr integrations (no network: every server is a fake)."""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, engine, settings, store  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from test_replace_rules import CORRUPT, Arr, _Rules  # noqa: E402
from test_resume import _HomeCase  # noqa: E402


class MonitoredArr(Arr):
    """The rules' Sonarr stand-in, whose episodes weren't monitored, and that records monitoring changes."""

    def __init__(self, files, unmonitored=True, **kw):
        super().__init__(files, **kw)
        self.unmonitored, self.down = unmonitored, False

    def match(self, path):
        m = super().match(path)
        m["monitored"] = not self.unmonitored
        m["unmonitored_ids"] = list(m["item_ids"]) if self.unmonitored else []
        return m

    def set_monitored(self, ids, monitored):
        if self.down:
            raise ApiError("unreachable")
        self.writes.append(("monitored", list(ids), monitored))


class TestRestoreMonitoring(_Rules):
    """#5: an item FrameMedic monitored to search is unmonitored again once its replacement is done."""

    def setUp(self):
        super().setUp()
        self.arr = MonitoredArr(self.files)
        self.ctx.arrs = {"c1": self.arr}

    def _replace(self):
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        return self.con.execute("SELECT * FROM actions WHERE id=?", (out[0]["action_id"],)).fetchone()

    def test_put_back_once_the_new_copy_passed_its_check(self):
        a = self._replace()
        self.assertEqual(json.loads(a["restore_unmonitored"]), [100 + self.files.index(a["path"])])
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 0)          # not done yet: still searching
        self.assertNotIn("monitored", [w[0] for w in self.arr.writes])
        self.con.execute("UPDATE actions SET status='verified' WHERE id=?", (a["id"],))
        self.con.commit()
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 1)
        self.assertIn(("monitored", json.loads(a["restore_unmonitored"]), False), self.arr.writes)
        self.assertIsNone(self.con.execute("SELECT restore_unmonitored FROM actions WHERE id=?",
                                           (a["id"],)).fetchone()[0])
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 0)          # once only

    def test_and_when_you_restore_the_original(self):
        a = self._replace()
        self.con.execute("UPDATE actions SET status='restored' WHERE id=?", (a["id"],))
        self.con.commit()
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 1)

    def test_kept_for_the_next_pass_when_sonarr_can_t_be_reached(self):
        a = self._replace()
        self.con.execute("UPDATE actions SET status='verified' WHERE id=?", (a["id"],))
        self.con.commit()
        self.arr.down = True
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 0)
        self.assertIsNotNone(self.con.execute("SELECT restore_unmonitored FROM actions WHERE id=?",
                                              (a["id"],)).fetchone()[0])
        self.arr.down = False
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 1)

    def test_nothing_to_put_back_when_it_was_monitored(self):
        self.arr.unmonitored = False
        a = self._replace()
        self.assertIsNone(a["restore_unmonitored"])

    def test_off_in_settings(self):
        s = settings.load()
        s["arr"]["restore_monitoring"] = False
        settings.save(s)
        self.ctx = engine.Context(settings.load())
        self.ctx.arrs = {"c1": self.arr}
        a = self._replace()
        self.assertIsNone(a["restore_unmonitored"])

    def test_a_repeat_attempt_carries_the_first_attempt_s_list(self):
        a = self._replace()
        first = a["restore_unmonitored"]
        m = {"item_ids": json.loads(first), "unmonitored_ids": []}         # FrameMedic monitored them by now
        cur = self.con.execute("INSERT INTO actions(pkey, item_key, status, created, updated) VALUES('k2', ?, "
                               "'in_progress', 1, 1)", (a["item_key"],))
        engine._note_unmonitored(self.con, self.ctx, cur.lastrowid, a["item_key"], m)
        rows = dict(self.con.execute("SELECT id, restore_unmonitored FROM actions").fetchall())
        self.assertEqual((rows[a["id"]], rows[cur.lastrowid]), (None, first))

    def test_another_database_s_rows_are_never_acted_on(self):
        a = self._replace()
        self.con.execute("UPDATE actions SET status='verified', imported=1 WHERE id=?", (a["id"],))
        self.con.commit()
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 0)
        self.assertIn("restore_unmonitored", store.LOCAL_ONLY)


class GrabArr(MonitoredArr):
    """Knows the download each file came from (or not), and records marking it failed."""

    def __init__(self, files, grab=True, **kw):
        super().__init__(files, unmonitored=False, **kw)
        self.grab = grab

    def find_grab(self, path, parent_id, item_ids):
        if self.grab:
            return {"id": 900 + self.files.index(path), "eventType": "grabbed"}
        return "could not find the download history for this file, so nothing was blocklisted"

    def mark_failed(self, grab):
        self.writes.append(("failed", grab["id"]))
        return "blocklisted the release it came from"


class TestBlocklistTheFirstBadDownload(_Rules):
    """#1: the download a broken file came from is blocklisted from the first replacement (an option)."""

    def _go(self, grab=True, on=True):
        self.arr = GrabArr(self.files, grab=grab)
        self.ctx.arrs = {"c1": self.arr}
        self.ctx.cfg["arr"]["blocklist_first"] = on
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        return out[0]

    def test_marked_failed_before_its_record_is_deleted(self):
        o = self._go()
        kinds = [w[0] for w in self.arr.writes]
        self.assertEqual(kinds[:2], ["failed", "delete"])
        self.assertIn("blocklisted the release it came from", o["note"])

    def test_not_when_it_s_off(self):
        self._go(on=False)
        self.assertNotIn("failed", [w[0] for w in self.arr.writes])

    def test_replaced_anyway_when_its_download_isn_t_in_the_history(self):
        o = self._go(grab=False)
        self.assertNotIn("failed", [w[0] for w in self.arr.writes])
        self.assertIn("nothing was blocklisted", o["note"])
        self.assertIn("search", [w[0] for w in self.arr.writes])


class SickArr(GrabArr):
    def __init__(self, files, health=None, readable=True, **kw):
        super().__init__(files, **kw)
        self.health, self.readable = health, readable

    def health_problem(self):
        if not self.readable:
            raise ApiError("its health checks couldn't be read")
        return self.health


class TestWaitWhileSonarrCantDownload(_Rules):
    """#4: no replacement while Sonarr/Radarr's own health checks say it can't fetch a new copy."""

    def _go(self, health, readable=True, on=True):
        self.arr = SickArr(self.files, health=health, readable=readable)
        self.ctx.arrs = {"c1": self.arr}
        self.ctx.cfg["arr"]["health_gate"] = on
        self.confirm(CORRUPT)
        return self.plan()

    def test_waits_and_says_why_on_the_dashboard(self):
        out = self._go("all its indexers are unavailable")
        self.assertEqual(out[0]["outcome"], "deferred", out[0])
        self.assertIn("Sonarr reports all its indexers are unavailable", out[0]["note"])
        self.assertEqual(self.arr.writes, [])                                   # nothing moved, nothing asked
        self.assertTrue(all(os.path.exists(f) for f in self.files))
        waits = engine.health_waits()
        self.assertEqual([(w["name"], w["why"]) for w in waits], [("Sonarr", "all its indexers are unavailable")])
        s = settings.load()
        s["mode"] = "replace"
        from unittest import mock
        from framemedic import advisor
        with mock.patch.dict(os.environ):                       # (put back exactly as it was afterwards)
            os.environ.pop("FRAMEMEDIC_DEMO", None)
            found = advisor.findings(s, self.ctx, {"counts": {}, "files": 0}, check_task=False, held_libs=[])
        self.assertTrue(any("Sonarr reported all its indexers are unavailable at the last scan" in f["text"]
                            for f in found), [f["text"] for f in found])

    def test_the_next_run_starts_afresh(self):
        self._go("all its indexers are unavailable")
        self.assertTrue(engine.health_waits())
        out = self._go(None)
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        self.assertEqual(engine.health_waits(), [])

    def test_off_in_settings(self):
        out = self._go("all its indexers are unavailable", on=False)
        self.assertEqual(out[0]["outcome"], "replaced", out[0])

    def test_unreadable_health_checks_don_t_hold_it_back(self):
        out = self._go(None, readable=False)
        self.assertEqual(out[0]["outcome"], "replaced", out[0])


class TestTheClientReadsItsHealthChecks(unittest.TestCase):
    def _arr(self, reply):
        a = clients.Arr("sonarr", "http://sonarr.invalid:8989", "k" * 32)
        asked = []

        def call(method, p, body=None, _timeout=60, **params):
            asked.append(p)
            return reply
        a.call = call
        return a, asked

    def test_only_what_stops_a_new_copy(self):
        for reply, want in (
                ([], None),
                ([{"source": "IndexerStatusCheck", "type": "warning", "message": "some down"}], None),
                ([{"source": "IndexerStatusCheck", "type": "error", "message": "x"}], "all its indexers are unavailable"),
                ([{"source": "IndexerSearchCheck", "type": "warning", "message": "x"}], "no indexer can search"),
                ([{"source": "DownloadClientCheck", "type": "error", "message": "http://user:pw@host"}],
                 "it can't reach its download client"),
                ([{"source": "UpdateCheck", "type": "error", "message": "x"}], None)):
            a, _ = self._arr(reply)
            self.assertEqual(a.health_problem(), want, reply)

    def test_asked_once_per_scan_and_an_odd_answer_is_an_error(self):
        a, asked = self._arr([])
        a.health_problem()
        a.health_problem()
        self.assertEqual(asked, ["/health"])
        a, _ = self._arr({"not": "a list"})
        with self.assertRaises(ApiError):
            a.health_problem()


class TestDownloadProgress(unittest.TestCase):
    """#2: how each replacement's download is getting on, from the download queue (read only)."""

    def _arr(self, records):
        a = clients.Arr("sonarr", "http://sonarr.invalid:8989", "k" * 32)
        a.call = lambda method, p, body=None, _timeout=60, **params: {"records": records,
                                                                        "totalRecords": len(records)}
        return a

    def test_numbers_and_state_words_only(self):
        a = self._arr([{"episodeId": 7, "size": 1000, "sizeleft": 250, "timeleft": "00:12:30", "status": "downloading",
                        "title": "Some.Release-GRP", "statusMessages": [{"messages": ["http://user:pw@x"]}]},
                       {"episodeId": 8, "trackedDownloadState": "importBlocked", "status": "completed"},
                       {"episodeId": "x", "size": 1}])
        q = a.queue_progress()
        self.assertEqual(q, {7: {"state": "downloading", "percent": 75, "left": 750},
                             8: {"state": "import blocked", "percent": None, "left": None}})
        self.assertNotIn("Release", repr(q))
        self.assertNotIn("user", repr(q))

    def test_read_afresh_each_time(self):
        a = self._arr([])
        a.queue_progress()
        a.call = lambda *x, **k: {"records": [{"episodeId": 9, "status": "paused"}], "totalRecords": 1}
        self.assertEqual(a.queue_progress()[9]["state"], "paused")

    def test_states_and_times(self):
        st = clients.queue_state
        self.assertEqual(st({"status": "queued"}), "queued")
        self.assertEqual(st({"status": "warning"}), "downloading, with a warning")
        self.assertEqual(st({"status": "failed"}), "download failed")
        self.assertEqual(st({"status": "downloadClientUnavailable"}), "download client unavailable")
        self.assertEqual(st({"trackedDownloadState": "importPending"}), "waiting to import")
        d = clients._duration_s
        self.assertEqual((d("01:02:03"), d("1.00:00:05"), d("nonsense"), d(None)), (3723, 86405, None, None))

    def test_lines(self):
        t = engine.progress_text
        self.assertEqual(t({"state": "downloading", "percent": 42, "left": 720}, "Sonarr"),
                         "downloading 42%, about 12 min left")
        self.assertEqual(t({"state": "downloading", "percent": 5, "left": 7500}, "Sonarr"),
                         "downloading 5%, about 2 h 5 min left")
        self.assertEqual(t({"state": "import blocked"}, "Sonarr"), "import blocked (see Sonarr's queue)")
        self.assertEqual(t({"state": "queued"}, "Radarr"), "queued")


class QueueArr(GrabArr):
    def __init__(self, files, queue=None, readable=True, **kw):
        super().__init__(files, **kw)
        self.queue, self.readable = queue or {}, readable

    def queue_progress(self):
        if not self.readable:
            raise ApiError("couldn't be read")
        return self.queue


class TestProgressOfOpenReplacements(_Rules):
    def _pending(self):
        self.arr = QueueArr(self.files)
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        a = self.con.execute("SELECT * FROM actions WHERE id=?", (out[0]["action_id"],)).fetchone()
        return a, json.loads(a["item_ids"])[0]

    def test_each_waiting_replacement_gets_a_line(self):
        a, item = self._pending()
        self.assertEqual(engine.replacement_progress(self.con, self.ctx), {a["id"]: "nothing downloading yet"})
        self.arr.queue = {item: {"state": "downloading", "percent": 10, "left": 60}}
        self.assertEqual(engine.replacement_progress(self.con, self.ctx),
                         {a["id"]: "downloading 10%, about 1 min left"})
        self.arr.readable = False
        self.assertEqual(engine.replacement_progress(self.con, self.ctx), {})
        self.ctx.cfg["arr"]["queue_progress"] = False
        self.arr.readable = True
        self.assertEqual(engine.replacement_progress(self.con, self.ctx), {})

    def test_the_replacements_page_updates_in_place(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from framemedic.gui.page_replacements import ReplacementsPage
        a, _item = self._pending()
        page = ReplacementsPage(lambda: self.con, lambda: self.ctx)
        page.reload()
        rows = page.acts.rowCount()
        first = page.acts.item(0, 2)
        page.set_progress({a["id"]: "downloading 50%"})
        self.assertEqual(page.acts.rowCount(), rows)
        self.assertIs(page.acts.item(0, 2), first)                      # the same cell, changed in place
        self.assertIn("downloading 50%", first.text())
        qcells = [page.q.item(r, 3).text() for r in range(page.q.rowCount())]
        self.assertIn("downloading 50%", qcells)
        page.deleteLater()
        app.processEvents()


class ImportsArr:
    name, kind = "Sonarr", "sonarr"

    def __init__(self):
        self.found, self.asked = [], []

    def imports_since(self, since):
        self.asked.append(since)
        return list(self.found), "2026-12-12T10:00:00Z"


class TestNewDownloadsCheckedSoon(_HomeCase):
    """#3: files Sonarr/Radarr imported are checked soon after, while FrameMedic is open."""

    def setUp(self):
        super().setUp()
        self.ctx = engine.Context(settings.load())
        self.arr = ImportsArr()
        self.ctx.arrs = {"c1": self.arr}

    def test_the_first_look_only_notes_the_time(self):
        self.arr.found = list(self.files)
        self.assertEqual(engine.poll_new_imports(self.ctx), [])
        self.assertEqual(self.arr.asked, [])                       # past history is never replayed
        self.assertEqual(sorted(engine.poll_new_imports(self.ctx)), sorted(self.files))
        self.assertEqual(len(self.arr.asked), 1)
        self.assertEqual(engine.poll_new_imports(self.ctx), [])      # each one once

    def test_a_fresh_file_waits_until_it_has_settled(self):
        engine.poll_new_imports(self.ctx)
        fresh = self.files[0]
        os.utime(fresh, None)                                        # changed just now
        self.arr.found = [fresh]
        self.assertEqual(engine.poll_new_imports(self.ctx), [])
        self.arr.found = []
        old = time.time() - 7200
        os.utime(fresh, (old, old))
        self.assertEqual(engine.poll_new_imports(self.ctx), [fresh])

    def test_only_library_files_never_quarantine_or_gone_ones(self):
        engine.poll_new_imports(self.ctx)
        outside = os.path.join(tempfile.mkdtemp(prefix="fm-out-"), "x.mkv")
        with open(outside, "wb") as fh:
            fh.write(b"x")
        os.utime(outside, (1, 1))
        self.arr.found = [outside, os.path.join(self.lib, "gone.mkv")]
        self.assertEqual(engine.poll_new_imports(self.ctx), [])

    def test_a_short_run_checks_just_those_files_and_replaces_nothing(self):
        from framemedic import checks
        from test_resume import fake_probe
        checks.probe = fake_probe
        checks.deep_check = lambda *a, **k: {"status": "ok", "detail": "fake", "errors": 0}
        st = engine.run_new_imports(self.ctx, [self.files[0], self.files[1]])
        self.assertEqual((st["status"], st["probed"], st["deep_checked"]), ("completed", 2, 2), st)
        con = store.connect()
        checked = {r[0] for r in con.execute("SELECT path FROM files WHERE deep_status IS NOT NULL")}
        self.assertEqual(checked, {self.files[0], self.files[1]})
        self.assertEqual(con.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        con.close()

    def test_the_client_keeps_only_paths(self):
        a = clients.Arr("sonarr", "http://sonarr.invalid:8989", "k" * 32)
        p = os.path.join(self.lib, "Show", "Show - S01E01.mkv")
        a.call = lambda method, path, body=None, _timeout=60, **params: [
            {"eventType": "grabbed", "date": "2026-12-12T09:00:00Z", "data": {"importedPath": "nope"}},
            {"eventType": "downloadFolderImported", "date": "2026-12-12T09:30:00Z", "sourceTitle": "Release-GRP",
             "data": {"importedPath": p}},
            {"eventType": "downloadFolderImported", "date": "2026-12-12T09:40:00Z", "data": {"importedPath": "relative.mkv"}}]
        found, last = a.imports_since("2026-12-12T08:00:00Z")
        self.assertEqual((found, last), ([p], "2026-12-12T09:40:00Z"))


class TestTheClientSaysWhichItemsWerentMonitored(unittest.TestCase):
    def _sonarr(self, eps):
        a = clients.Arr("sonarr", "http://sonarr.invalid:8989", "k" * 32)
        path = os.path.join(os.sep, "tv", "Show", "Show - S01E01E02.mkv")

        def call(method, p, body=None, _timeout=60, **params):
            if p == "/series":
                return [{"id": 1, "path": os.path.join(os.sep, "tv", "Show"), "title": "Show"}]
            if p == "/episodefile":
                return [{"id": 5, "seriesId": 1, "path": path, "size": 10}]
            if p == "/episode":
                return eps
            raise AssertionError(p)
        a.call = call
        return a, path

    def test_only_the_unmonitored_episodes_of_that_file(self):
        a, path = self._sonarr([{"id": 7, "seriesId": 1, "episodeFileId": 5, "monitored": False, "seasonNumber": 1,
                                 "episodeNumber": 1},
                                {"id": 8, "seriesId": 1, "episodeFileId": 5, "monitored": True, "seasonNumber": 1,
                                 "episodeNumber": 2}])
        m = a.match(path)
        self.assertEqual((m["item_ids"], m["unmonitored_ids"]), ([7, 8], [7]))

    def test_set_monitored_sends_the_choice(self):
        a = clients.Arr("radarr", "http://radarr.invalid:7878", "k" * 32)
        sent = []
        a.call = lambda method, p, body=None, **kw: sent.append((method, p, body))
        a.set_monitored([3], False)
        a.ensure_monitored([3])
        self.assertEqual(sent, [("PUT", "/movie/editor", {"movieIds": [3], "monitored": False}),
                                ("PUT", "/movie/editor", {"movieIds": [3], "monitored": True})])


if __name__ == "__main__":
    unittest.main()

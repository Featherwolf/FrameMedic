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

    def find_grab(self, path, parent_id, item_ids, file_id=None):
        if self.grab:                                  # (imported now: after the test files were last written)
            return {"id": 900 + self.files.index(path), "eventType": "grabbed",
                    "_imported": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "_imported_size": os.path.getsize(path)}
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

    def test_marked_failed_once_its_record_is_deleted(self):
        o = self._go()
        kinds = [w[0] for w in self.arr.writes]
        self.assertEqual(kinds[:2], ["delete", "failed"])
        self.assertIn("blocklisted the release it came from", o["note"])

    def test_not_when_the_delete_is_refused(self):
        from framemedic.clients import ApiError as E
        self.arr = GrabArr(self.files)
        self.ctx.arrs = {"c1": self.arr}

        def refuse(fid):
            raise E("refused", 409)
        self.arr.delete_file = refuse
        self.confirm(CORRUPT)
        self.plan()
        self.assertNotIn("failed", [w[0] for w in self.arr.writes])

    def test_not_a_file_changed_after_it_was_imported(self):
        self.arr = GrabArr(self.files)
        self.arr.find_grab = lambda path, pid, ids, file_id=None: {"id": 5, "_imported": "2020-01-01T00:00:00Z",
                                                                    "_imported_size": os.path.getsize(path)}
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        self.assertNotIn("failed", [w[0] for w in self.arr.writes])
        self.assertIn("changed after Sonarr/Radarr imported it", out[0]["note"])
        self.arr.writes.clear()                              # (a repeat is still blocklisted: the second try)

    def test_a_first_try_needs_evidence_the_file_is_as_imported(self):
        why = engine._not_as_imported
        imp = "2026-01-01T00:00:00Z"
        t = engine._import_time(imp)
        ok = {"mtime": t - 3600, "size": 100, "hash_status": "ok", "hash_detail": None}
        g = {"_imported": imp, "_imported_size": 100}
        self.assertIsNone(why(ok, g))
        self.assertIn("didn't record the size", why(ok, {"_imported": imp}))      # (a reset date proves nothing)
        self.assertIn("isn't known", why(ok, {**g, "_imported": None}))
        self.assertIn("isn't known", why(ok, {**g, "_imported": "9999-12-31T23:59:59Z"}))
        self.assertIn("isn't known", why({**ok, "mtime": 0}, g))
        self.assertIn("changed after", why({**ok, "mtime": t + 180}, g))        # (2 minutes allowed)
        self.assertIsNone(why({**ok, "mtime": t + 60}, g))
        self.assertIn("silent corruption", why({**ok, "hash_status": "suspect",
                                                "hash_detail": "content changed (bitrot?)"}, g))
        self.assertIn("isn't the size", why(ok, {**g, "_imported_size": 99}))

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
                ([{"source": "IndexerSearchCheck", "type": "warning", "message": "x"}], None),   # (maybe interactive)
                ([{"source": "DownloadClientCheck", "type": "error", "message": "http://user:pw@host"}],
                 "it can't reach a download client"),
                ([{"source": "UpdateCheck", "type": "error", "message": "x"}], None)):
            a, _ = self._arr(reply)
            self.assertEqual(a.health_problem(), want, reply)

    def test_asked_once_per_scan_and_an_odd_answer_is_an_error(self):
        a, asked = self._arr([])
        a.health_problem()
        a.health_problem()
        self.assertEqual(asked, ["/health"])
        a, asked = self._arr({"not": "a list"})
        for _ in range(3):                                   # (an unreadable answer isn't asked for again)
            with self.assertRaises(ApiError):
                a.health_problem()
        self.assertEqual(asked, ["/health"])

    def test_an_unreadable_series_history_blocklists_nothing(self):
        a, _ = self._arr({"not": "a list"})
        with self.assertRaises(ApiError):
            a.grab_has_other_items({"downloadId": "X"}, 1, [7])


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
        self.assertEqual(engine.replacement_progress(self.con, self.ctx),
                         {a["id"]: "not in Sonarr's download queue"})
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

    def test_a_path_outside_every_library_is_never_opened(self):
        from unittest import mock
        engine.poll_new_imports(self.ctx)
        share = "\\\\host.invalid\\share\\x.mkv"                 # \\host.invalid\share\x.mkv
        self.arr.found = [share, os.path.join(self.lib, "..", "elsewhere", "y.mkv")]
        seen = []
        real_stat, real_rp = os.stat, os.path.realpath

        def outside(p):                     # (never handed to the real call: that could reach the network)
            seen.append(str(p))
            return "host.invalid" in str(p) or "elsewhere" in str(p)

        def spy_stat(p, *a, **k):
            if outside(p):
                raise OSError("not opened in tests")
            return real_stat(p, *a, **k)

        def spy_rp(p, *a, **k):
            return str(p) if outside(p) else real_rp(p, *a, **k)
        with mock.patch.object(os, "stat", spy_stat), mock.patch.object(os.path, "realpath", spy_rp):
            self.assertEqual(engine.poll_new_imports(self.ctx), [])
            self.assertEqual(engine.sync_paths(store.connect(), self.ctx, [share]), [])
        self.assertFalse([x for x in seen if "host.invalid" in x or "elsewhere" in x], seen)
        self.assertNotIn(share, engine._load_imports()["pending"])        # never even kept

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


class TestReviewRound1(_Rules):
    """0.4.0-beta.1, round 1: what the reviewers found."""

    def test_the_newest_import_at_the_path_and_its_own_file(self):
        a = clients.Arr("sonarr", "http://sonarr.invalid:8989", "k" * 32)
        p = self.files[0]
        hist = [{"eventType": "downloadFolderImported", "date": "2026-12-01T10:00:00Z", "downloadId": "OLD",
                 "data": {"importedPath": p}},
                {"eventType": "downloadFolderImported", "date": "2026-12-05T10:00:00Z", "downloadId": "NEW",
                 "data": {"importedPath": p}},
                {"eventType": "grabbed", "downloadId": "OLD", "id": 1, "date": "2026-12-01T09:00:00Z"},
                {"eventType": "grabbed", "downloadId": "NEW", "id": 2, "date": "2026-12-05T09:00:00Z"}]
        a.call = lambda *x, **k: hist
        self.assertEqual(a.find_grab(p, 1, [7])["id"], 2)                    # whatever order the reply is in
        hist.reverse()
        self.assertEqual(a.find_grab(p, 1, [7])["id"], 2)
        imports = {h["downloadId"]: h for h in hist if h["eventType"] == "downloadFolderImported"}
        imports["NEW"]["data"]["fileId"] = 55
        imports["OLD"]["data"]["fileId"] = 44
        self.assertEqual(a.find_grab(p, 1, [7], file_id=44)["id"], 1)        # the import that made this file
        self.assertIsInstance(a.find_grab(p, 1, [7], file_id=99), str)         # none: nothing blocklisted

    def test_a_pack_isn_t_blocklisted_on_a_first_try(self):
        self.arr = GrabArr(self.files)
        self.arr.grab_has_other_items = lambda grab, parent, items: True
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out[0])
        self.assertNotIn("failed", [w[0] for w in self.arr.writes])
        self.assertIn("came in a pack", out[0]["note"])

    def test_a_scan_takes_the_lock_from_a_short_run(self):
        import threading
        from unittest import mock
        short = engine.RunLock()
        short.__enter__()
        engine.clear_stop_request()

        def short_run_stops():
            for _ in range(200):
                if engine.stop_now_requested():
                    break
                time.sleep(0.05)
            short.__exit__(None, None, None)
        t = threading.Thread(target=short_run_stops)
        t.start()
        try:
            with mock.patch.object(engine, "_short_run_going", return_value=True):
                with engine.RunLock(wait=0.5, yield_short=True):
                    pass                                          # (got it: the short run gave way)
        finally:
            t.join(15)
            engine.clear_stop_request()
        with self.assertRaises(engine.SetupError):                # without that, a held lock still refuses
            other = engine.RunLock()
            other.__enter__()
            try:
                engine.RunLock(wait=0.3).__enter__()
            finally:
                other.__exit__(None, None, None)

    def test_monitoring_isn_t_put_back_once_you_turn_it_off(self):
        self.arr = MonitoredArr(self.files)
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        out = self.plan()
        aid = out[0]["action_id"]
        self.con.execute("UPDATE actions SET status='verified' WHERE id=?", (aid,))
        self.con.commit()
        self.ctx.cfg["arr"]["restore_monitoring"] = False
        self.assertEqual(engine.restore_monitoring(self.con, self.ctx), 0)
        self.assertNotIn("monitored", [w[0] for w in self.arr.writes])
        self.assertIsNone(self.con.execute("SELECT restore_unmonitored FROM actions WHERE id=?", (aid,)).fetchone()[0])

    def test_the_waits_are_reset_even_when_the_brake_stops_planning(self):
        engine._save_health_waits({"c1": {"name": "Sonarr", "why": "all its indexers are unavailable",
                                          "count": 1, "at": time.time()}})
        engine.set_brake("test brake\n")
        try:
            engine.plan_replacements(self.con, self.ctx, True)
        finally:
            engine.release_brake(reviewed=engine.brake_text())
        self.assertEqual(engine.health_waits(), [])

    def test_the_notice_only_while_it_s_current(self):
        from unittest import mock
        from framemedic import advisor
        s = settings.load()
        s["mode"] = "replace"
        for at, gate, shown in ((time.time(), True, True), (time.time() - 3 * 86400, True, False),
                                (time.time(), False, False)):
            engine._save_health_waits({"c1": {"name": "Sonarr", "why": "all its indexers are unavailable",
                                              "count": 2, "at": at}})
            s["arr"]["health_gate"] = gate
            with mock.patch.dict(os.environ):
                os.environ.pop("FRAMEMEDIC_DEMO", None)
                found = advisor.findings(s, self.ctx, {"counts": {}, "files": 0}, check_task=False, held_libs=[])
            self.assertEqual(any("reported all its indexers" in f["text"] for f in found), shown, (at, gate))

    def test_a_file_waiting_in_both_passes_counts_once(self):
        self.arr = SickArr(self.files, health="all its indexers are unavailable")
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        self.ctx.health_run, self.ctx.health_waiting, self.ctx.health_keys = True, {}, {}
        first = self.plan(limit=50)
        self.plan(limit=50)                                        # (a scan plans twice)
        waits = engine.health_waits()
        self.assertEqual(waits[0]["count"], len([o for o in first if o["outcome"] == "deferred"]))

    def test_the_queue_s_own_tracking_comes_first(self):
        st = clients.queue_state
        self.assertEqual(st({"status": "completed", "trackedDownloadState": "importing"}), "importing")
        self.assertEqual(st({"status": "completed", "trackedDownloadState": "failedPending"}), "download failed")
        self.assertEqual(st({"status": "Completed"}), "waiting to import")
        self.assertEqual(st({"status": "Paused"}), "paused")

    def test_a_short_run_s_follow_up_stops_between_items(self):
        self.arr = QueueArr(self.files)
        self.ctx.arrs = {"c1": self.arr}
        self.confirm(CORRUPT)
        self.plan(limit=3)
        asked = []
        self.arr.current_file = lambda *a: asked.append(a) or None
        engine.follow_up_actions(self.con, self.ctx, purge=False, should_stop=lambda: True)
        self.assertEqual(asked, [])

    def test_a_scan_outside_its_hours_leaves_a_short_run_alone(self):
        from unittest import mock
        s = settings.load()
        s["schedule"].update(start_at="03:00", end_at="03:01")
        settings.save(s)
        ctx = engine.Context(settings.load())
        with mock.patch.object(engine, "_short_run_going", return_value=True), \
                mock.patch.object(engine.active_hours, "in_window", return_value=False), \
                mock.patch.object(engine, "request_stop") as stop:
            st = engine.run(ctx, respect_hours=True)
        self.assertEqual(st["status"], "outside_hours")
        stop.assert_not_called()

    def test_a_short_run_isn_t_the_last_scan(self):
        from framemedic import reports
        engine.RunRecord(self.con, "report").finish({"status": "completed"}, "completed", "", None)
        engine.RunRecord(self.con, "report", kind="new").finish({"status": "completed"}, "completed", "", None)
        self.assertEqual(len(reports.summary(self.con)["runs"]), 1)


class TestReviewRound1Polling(_HomeCase):
    def test_at_most_25_at_a_time_and_the_next_look_starts_after(self):
        ctx = engine.Context(settings.load())
        arr = ImportsArr()
        ctx.arrs = {"c1": arr}
        engine.poll_new_imports(ctx)
        many = []
        for i in range(30):
            p = os.path.join(self.lib, "Show", f"New - S02E{i + 1:02d}.mkv")
            with open(p, "wb") as fh:
                fh.write(b"x" * 10)
            os.utime(p, (1, 1))
            many.append(p)
        arr.found = many
        first = engine.poll_new_imports(ctx)
        self.assertEqual(len(first), 25)
        arr.found = []
        self.assertEqual(sorted(first + engine.poll_new_imports(ctx)), sorted(many))     # the rest next time
        self.assertEqual(engine._load_imports()["since"]["c1"], "2026-12-12T10:00:01Z")
        self.assertEqual(engine._just_after("2026-12-12T09:40:00.1234567Z"), "2026-12-12T09:40:01Z")

    def test_a_quiet_connection_isn_t_a_first_look(self):
        ctx = engine.Context(settings.load())
        arr = ImportsArr()
        ctx.arrs = {"c1": arr}
        engine.poll_new_imports(ctx)                               # the first look
        st = engine._load_imports()
        st["since"]["c1"] = "2026-01-01T00:00:00Z"                   # no records for months: the start stayed
        engine._save_imports(st)
        engine.poll_new_imports(ctx)
        self.assertEqual(arr.asked, ["2026-01-01T00:00:00Z"])         # still asked from there (it looked recently)
        st = engine._load_imports()
        st["looked"]["c1"] = time.time() - 3 * 86400                  # FrameMedic wasn't open for three days
        engine._save_imports(st)
        engine.poll_new_imports(ctx)
        self.assertEqual(len(arr.asked), 1)                           # a first look again: only the time noted

    def test_a_title_is_never_html(self):
        a = clients.Arr("sonarr", "http://sonarr.invalid:8989", "k" * 32)
        self.assertEqual(a._safe_title('<img src="//host.invalid/s/a.png">'), "(title withheld)")
        self.assertEqual(a._safe_title("Show > Part 2"), "(title withheld)")
        self.assertEqual(a._safe_title("Harbor Lights"), "Harbor Lights")

    def test_odd_history_dates_never_stop_the_looks(self):
        import datetime as dt
        ja = engine._just_after
        self.assertEqual(ja("2026-12-12T09:40:00+05:00"), "2026-12-12T04:40:01Z")       # an offset, read as such
        self.assertIsNone(ja("9999-12-31T23:59:59Z"))                                  # (overflow: ignored)
        self.assertIsNone(ja("not a date"))
        far = ja("2031-01-01T00:00:00Z")
        soon = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1, minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertLess(far, soon)                                                     # never past a day from now

    def test_only_video_files_are_kept(self):
        ctx = engine.Context(settings.load())
        arr = ImportsArr()
        ctx.arrs = {"c1": arr}
        engine.poll_new_imports(ctx)
        nfo = os.path.join(self.lib, "Show", "Show - S01E01.nfo")
        with open(nfo, "w") as fh:
            fh.write("x")
        os.utime(nfo, (1, 1))
        arr.found = [nfo]
        self.assertEqual(engine.poll_new_imports(ctx), [])
        self.assertNotIn(nfo, engine._load_imports()["pending"])

    def test_uninstall_removes_the_new_state_files(self):
        import types
        from unittest import mock
        from framemedic import cli, credstore, paths, scheduler
        for n in ("new_imports.json", "new_imports.json.tmp", "arr_health.json", "arr_health.json.tmp"):
            with open(os.path.join(paths.sub("state"), n), "w") as fh:
                fh.write("{}")
        with mock.patch.object(scheduler, "status", return_value={"installed": False}), \
                mock.patch.object(credstore, "delete_secret"):
            cli.cmd_uninstall_cleanup(types.SimpleNamespace(all=True))
        left = os.listdir(paths.sub("state")) if os.path.isdir(os.path.join(paths.home(), "state")) else []
        self.assertFalse([n for n in left if n.startswith(("new_imports", "arr_health"))], left)


class TestRenamedFilesKeepTheirResults(_HomeCase):
    """#10: a file renamed or moved keeps its check results, proven by its content."""

    def _checked(self, con, path):
        from framemedic.util import key_of, quick_id
        con.execute("UPDATE files SET probe_status='ok', probe_at=1, deep_status='ok', deep_at=1, local_deep_qid=?, "
                    "local_deep_fid=? WHERE pkey=?", (quick_id(path), engine._file_id(path), key_of(path)))
        store.refresh_verdict(con, key_of(path))
        con.commit()

    def _sync(self, con):
        return engine.sync_inventory(con, engine.Context(settings.load()))

    def test_a_renamed_file_keeps_its_results(self):
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        old = self.files[0]
        self._checked(con, old)
        new = os.path.join(self.lib, "Show", "Show - S01E01 - Pilot.mkv")
        os.rename(old, new)
        st = self._sync(con)
        self.assertEqual((st["moved"], st["new"], st["gone"]), (1, 0, 0), st)
        r = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(new),)).fetchone()
        self.assertEqual((r["deep_status"], r["verdict"], r["path"]), ("ok", "ok", new))
        self.assertIsNone(con.execute("SELECT 1 FROM files WHERE pkey=?", (key_of(old),)).fetchone())
        con.close()

    def test_not_without_a_fingerprint_or_for_a_copy_or_under_replacement(self):
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        a, b, c = self.files[0], self.files[1], self.files[2]
        self._checked(con, b)
        self._checked(con, c)
        con.execute("INSERT INTO actions(pkey, status, created, updated) VALUES(?, 'pending', 1, 1)", (key_of(c),))
        con.commit()
        for p in (a, b, c):                                       # (a was never deep-checked here)
            os.rename(p, p.replace("S01E", "Renamed S01E"))
        st = self._sync(con)
        self.assertEqual(st["moved"], 1, st)                      # only b: a has no fingerprint, c is busy
        nb = b.replace("S01E", "Renamed S01E")
        self.assertEqual(con.execute("SELECT deep_status FROM files WHERE pkey=?", (key_of(nb),)).fetchone()[0], "ok")
        for p in (a, c):
            n = p.replace("S01E", "Renamed S01E")
            self.assertIsNone(con.execute("SELECT deep_status FROM files WHERE pkey=?", (key_of(n),)).fetchone()[0])
        con.close()

    def _marked(self, con, path):
        """A file the quick check finds fault with, marked as fine."""
        from framemedic.util import key_of
        con.execute("UPDATE files SET probe_status='corrupt', probe_at=1, probe_detail='no video stream' WHERE pkey=?",
                    (key_of(path),))
        self.assertEqual(store.set_override(con, key_of(path), "ignore"), "ignored")

    def _row(self, con, path):
        from framemedic.util import key_of
        return con.execute("SELECT verdict, user_override FROM files WHERE pkey=?", (key_of(path),)).fetchone()

    def test_a_file_marked_as_fine_keeps_its_mark(self):
        """A deep check notes which file it read, but one the quick check finds fault with never gets one: renamed, it
        lost your mark, and Auto-replace could replace it."""
        con = store.connect()
        self._sync(con)
        a = self.files[0]
        self._marked(con, a)
        self._sync(con)                               # (any scan notes which file that is)
        for new in (a[:-4] + " - Pilot.mkv", os.path.join(self.lib, "Pilot.mkv")):
            os.rename(a, new)
            self.assertEqual(self._sync(con)["moved"], 1)
            self.assertEqual(tuple(self._row(con, new)), ("ignored", "ignore"))
            a = new
        data, t = open(a, "rb").read(), os.stat(a).st_mtime
        os.remove(a)                                  # another copy of it is another file
        new = a[:-4] + " - Copy.mkv"
        with open(new, "wb") as fh:
            fh.write(data)
        os.utime(new, (t, t))
        self.assertEqual(self._sync(con)["moved"], 0)
        self.assertEqual(tuple(self._row(con, new)), (None, None))
        con.close()

    def test_a_whole_library_renamed_at_once(self):
        """More than 500 files and a fifth of them gone at once are kept, in case a folder is only missing. Those that are
        there under a new name aren't missing."""
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        a, b = self.files[0], self.files[1]
        self._marked(con, a)
        self._checked(con, b)
        self._sync(con)
        con.executemany("INSERT INTO files(pkey, path, root, size, mtime, first_seen, last_seen) VALUES(?,?,?,1,1,1,1)",
                        [(key_of(p), p, self.lib) for p in (os.path.join(self.lib, "Away", f"{n}.mkv")
                                                            for n in range(600))])
        con.commit()
        new = [p[:-4] + " - Pilot.mkv" for p in (a, b)]
        for old, p in zip((a, b), new):
            os.rename(old, p)
        st = self._sync(con)
        self.assertEqual((st["moved"], st["gone"]), (2, 0), st)       # (the other 600 are kept)
        self.assertEqual([tuple(self._row(con, p)) for p in new], [("ignored", "ignore"), ("ok", None)])
        self.assertIsNone(self._row(con, a))
        con.execute("DELETE FROM files WHERE path LIKE '%Away%' AND rowid % 2")
        con.commit()
        self.assertEqual(self._sync(con)["gone"], 300)
        con.close()

    def test_a_file_listed_under_two_earlier_names(self):
        """0.4.1 kept the entries of a whole library renamed at once, and listed its files again. At the next new name the
        one you marked as fine counts, or else the latest."""
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        a = self.files[0]
        self._marked(con, a)
        self._sync(con)
        row = dict(con.execute("SELECT * FROM files WHERE path=?", (a,)).fetchone())
        old = os.path.join(self.lib, "Earlier.mkv")
        t, both = row["last_seen"], [key_of(old), row["pkey"]]
        for marked, before, after, counts in (
                ("ignore", {"last_seen": t - 100}, {"last_seen": t}, 1), ("ignore", {"last_seen": t + 100}, {"last_seen": t}, 1),
                (None, {"last_seen": t - 100}, {"last_seen": t}, 1), (None, {"last_seen": t}, {"last_seen": t - 100}, 0),
                (None, {"last_seen": t}, {"last_seen": t - 100, "deep_at": t + 50}, 1),
                (None, {"last_seen": t}, {"last_seen": t}, None)):                               # (as old: neither, surely)
            for n, (path, more) in enumerate(((old, {"user_override": None, **before}),
                                              (a, {"user_override": marked, **after}))):
                new = {**row, "probe_at": None, "deep_at": None, "path": path, "pkey": both[n], **more}
                con.execute(f"INSERT OR REPLACE INTO files({','.join(new)}) VALUES({','.join('?' * len(new))})",
                            tuple(new.values()))
            con.commit()
            pairs = engine._moved_files(con, [("new", a, self.lib, row["size"], row["mtime"])], both)
            self.assertEqual(list(pairs), [] if counts is None else [both[counts]], (marked, before, after))
        con.close()

    def test_a_mark_stays_when_the_time_differs_by_a_moment(self):
        con = store.connect()
        self._sync(con)
        a = self.files[0]
        self._marked(con, a)
        t = os.stat(a).st_mtime
        os.utime(a, (t + 0.4, t + 0.4))               # (within the second a listing allows: not a changed file)
        self._sync(con)
        new = a[:-4] + " - Pilot.mkv"
        os.rename(a, new)
        self.assertEqual(self._sync(con)["moved"], 1)
        self.assertEqual(tuple(self._row(con, new)), ("ignored", "ignore"))
        con.close()

    def test_a_marked_file_on_a_drive_thats_offline_isnt_asked_for(self):
        from unittest import mock
        con = store.connect()
        self._sync(con)
        self._marked(con, self.files[0])
        con.execute("UPDATE files SET path='Z:' || substr(path, 3), pkey='z:' || substr(pkey, 3), root='Z:\\TV' "
                    "WHERE user_override='ignore'")
        con.commit()
        s = settings.load()
        s["folders"].append({"path": "Z:\\TV", "enabled": True})
        settings.save(s)
        real, asked = os.stat, []
        with mock.patch.object(engine.os, "stat", side_effect=lambda p, *a, **k: asked.append(str(p)) or real(p, *a, **k)):
            self._sync(con)
        self.assertEqual([p for p in asked if p.lower().endswith(".mkv") and p.lower().startswith("z:")], [])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE user_override='ignore'").fetchone()[0], 1)
        con.close()

    def test_the_mark_is_of_the_file_thats_there_now(self):
        con = store.connect()
        self._sync(con)
        a, b = self.files[0], self.files[1]
        self._checked(con, a)
        self._marked(con, a)
        self._sync(con)
        os.replace(b, a)                              # another file comes in its place, and is marked as well
        self._sync(con)
        self.assertEqual(tuple(self._row(con, a)), (None, None))
        self._marked(con, a)
        self._sync(con)
        new = a[:-4] + " - Pilot.mkv"
        os.rename(a, new)
        self._sync(con)
        self.assertEqual(tuple(self._row(con, new)), ("ignored", "ignore"))
        store.set_override(con, engine.key_of(new), None)      # the mark cleared: nothing of it is left
        os.rename(new, a)
        self._sync(con)
        self.assertEqual(tuple(self._row(con, a)), (None, None))
        con.close()

    def test_a_new_download_of_the_same_release_is_never_taken_for_it(self):
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        a = self.files[0]
        self._checked(con, a)
        con.execute("UPDATE files SET deep_status='corrupt', deep_detail='decode errors' WHERE pkey=?", (key_of(a),))
        store.refresh_verdict(con, key_of(a))
        con.commit()
        data = open(a, "rb").read()                   # same size, ends and even time ("Change File Date")
        t = os.stat(a).st_mtime
        os.remove(a)
        new = os.path.join(self.lib, "Show", "Show - S01E01 - New Title.mkv")
        with open(new, "wb") as fh:
            fh.write(data)
        os.utime(new, (t, t))                         # (only its file ID tells it's another file)
        st = self._sync(con)
        self.assertEqual(st["moved"], 0, st)
        self.assertIsNone(con.execute("SELECT verdict FROM files WHERE pkey=?", (key_of(new),)).fetchone()[0])
        con.close()

    def test_a_replace_on_next_run_mark_is_never_carried(self):
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        a = self.files[0]
        self._checked(con, a)
        con.execute("UPDATE files SET user_override='replace' WHERE pkey=?", (key_of(a),))
        con.commit()
        os.rename(a, a + ".renamed.mkv")
        self.assertEqual(self._sync(con)["moved"], 0)
        con.close()

    def test_two_copies_of_one_file_are_never_guessed(self):
        from framemedic.util import key_of
        con = store.connect()
        self._sync(con)
        a = self.files[0]
        self._checked(con, a)
        data = open(a, "rb").read()
        t = os.stat(a).st_mtime
        os.remove(a)
        for n in ("Copy 1.mkv", "Copy 2.mkv"):
            with open(os.path.join(self.lib, "Show", n), "wb") as fh:
                fh.write(data)
            os.utime(os.path.join(self.lib, "Show", n), (t, t))       # (even with the same time: two copies)
        st = self._sync(con)
        self.assertEqual(st["moved"], 0, st)
        con.close()

    def test_off_in_settings(self):
        con = store.connect()
        self._sync(con)
        self._checked(con, self.files[0])
        s = settings.load()
        s["checks"]["follow_renames"] = False
        settings.save(s)
        os.rename(self.files[0], self.files[0] + ".renamed.mkv")
        self.assertEqual(self._sync(con)["moved"], 0)
        con.close()


class TestOpenInSonarrRadarr(_Rules):
    """#9: the item's page in Sonarr/Radarr, from your own server address and a page name only."""

    def _client(self, reply, kind="sonarr", url="http://sonarr.invalid:8989"):
        a = clients.Arr(kind, url, "k" * 32)
        a.call = lambda method, p, body=None, _timeout=60, **params: reply
        return a

    def test_only_a_plain_page_name_on_your_own_address(self):
        self.assertEqual(self._client({"id": 4, "titleSlug": "harbor-lights"}).web_page(4),
                         "http://sonarr.invalid:8989/series/harbor-lights")
        self.assertEqual(self._client({"id": 9, "titleSlug": "the-clockmaker-2004"}, "radarr",
                                      "http://radarr.invalid:7878").web_page(9),
                         "http://radarr.invalid:7878/movie/the-clockmaker-2004")
        for bad in ("../admin", "Harbor", "a/b", "javascript:x", "", None, "x" * 200):
            self.assertIsNone(self._client({"id": 4, "titleSlug": bad}).web_page(4), bad)
        self.assertIsNone(self._client({"id": 5, "titleSlug": "harbor-lights"}).web_page(4))     # another item
        self.assertIsNone(self._client({"id": 4, "titleSlug": "x"}, url="file://host/share").web_page(4))
        self.assertIsNone(self._client({"id": 4, "titleSlug": "show-" + "k" * 32}).web_page(4))   # (the key)

    def test_the_lookup_says_why_it_can_t(self):
        class PageArr(Arr):
            def web_page(self, parent_id):
                return f"http://sonarr.invalid:8989/series/show-{parent_id}"
        self.ctx.arrs = {"c1": PageArr(self.files)}
        self.assertEqual(engine.arr_page(self.ctx, path=self.files[0]),
                         ("Sonarr", "http://sonarr.invalid:8989/series/show-1"))
        self.assertEqual(engine.arr_page(self.ctx, service="c1", parent_id=7)[1],
                         "http://sonarr.invalid:8989/series/show-7")
        outside = os.path.join(tempfile.mkdtemp(prefix="fm-out-"), "x.mkv")
        self.assertIn("isn't in any of your library folders", engine.arr_page(self.ctx, path=outside))
        self.ctx.arrs = {}
        self.assertIn("can't be used", engine.arr_page(self.ctx, path=self.files[0]))

    def test_the_replacements_button_needs_one_sonarr_radarr_item(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from framemedic.gui.page_replacements import ReplacementsPage
        page = ReplacementsPage(lambda: self.con, lambda: self.ctx)
        page.act_rows = {"1": {"id": 1, "service": "c1", "parent_id": 3, "imported": None},
                         "2": {"id": 2, "service": "c1", "parent_id": 3, "imported": 1},
                         "3": {"id": 3, "service": None, "parent_id": None, "imported": None}}
        for ids, ok in (({"1"}, True), ({"2"}, False), ({"3"}, False), ({"1", "3"}, False)):
            page._selected_ids = staticmethod(lambda t, ids=ids: ids)
            self.assertEqual(page._arr_target() is not None, ok, ids)
        page.deleteLater()
        app.processEvents()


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

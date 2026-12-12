"""0.3.1: the open GitHub issues from 0.2.0's final review (#1-#4)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import advisor, engine, settings, store  # noqa: E402
from test_resume import _HomeCase  # noqa: E402


class TestQuarantineInsideALibrary(_HomeCase):
    """#2: a library folder that holds the chosen quarantine folder is scanned, without the quarantine folder."""

    def _choose_quarantine(self, q):
        s = settings.load()
        s["replace"].update(quarantine_location="folder", quarantine_folder=q)
        settings.save(s)
        return s

    def _held(self, q):
        os.makedirs(q, exist_ok=True)
        p = os.path.join(q, "held.mkv")
        with open(p, "wb") as fh:
            fh.write(b"z" * 100)
        return p

    def test_the_library_is_scanned_but_not_its_quarantine_folder(self):
        q = os.path.join(self.lib, "Quarantine")
        self._held(q)
        self._choose_quarantine(q)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        paths = {r[0] for r in con.execute("SELECT path FROM files")}
        self.assertEqual(len(paths), len(self.files))                      # every library file
        self.assertFalse(any(p.lower().endswith("held.mkv") for p in paths))   # never what's quarantined
        con.close()

    @unittest.skipUnless(os.name == "nt", "junctions are Windows'")
    def test_its_quarantine_folder_is_never_scanned_however_it_is_written(self):
        import _winapi
        q = os.path.join(self.lib, "Quarantine")
        self._held(q)                                    # (not marked yet: never used)
        link = os.path.join(tempfile.mkdtemp(prefix="fm-j-"), "lib")
        _winapi.CreateJunction(self.lib, link)
        self.addCleanup(os.rmdir, link)                  # the junction only, never what it points at
        self._choose_quarantine(os.path.join(link, "Quarantine"))      # chosen through the junction
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        paths = {r[0] for r in con.execute("SELECT path FROM files")}
        self.assertEqual(len(paths), len(self.files))
        self.assertFalse(any(p.lower().endswith("held.mkv") for p in paths))
        con.close()

    @unittest.skipUnless(os.name == "nt", "junctions are Windows'")
    def test_nor_through_a_junction_inside_the_library(self):
        import _winapi
        sub = os.path.join(self.lib, "Sub")
        q = os.path.join(sub, "Quar")
        self._held(q)                                    # (not marked yet)
        self._choose_quarantine(q)
        for name, target in (("J", sub), ("JQ", q)):     # to a folder above it, and straight to it
            link = os.path.join(self.lib, name)
            _winapi.CreateJunction(target, link)
            self.addCleanup(os.rmdir, link)
        con = store.connect()
        engine.sync_inventory(con, engine.Context(settings.load()))
        paths = {r[0] for r in con.execute("SELECT path FROM files")}
        self.assertFalse(any(p.lower().endswith("held.mkv") for p in paths), paths)
        con.close()

    def test_nothing_in_it_is_replaced_until_the_quarantine_folder_is_moved(self):
        from test_replace_rules import Arr
        q = os.path.join(self.lib, "Quarantine")
        os.makedirs(q)
        self._choose_quarantine(q)
        ctx = engine.Context(settings.load())
        con = store.connect()
        engine.sync_inventory(con, ctx)
        con.execute("UPDATE files SET probe_status='ok', probe_at=1, deep_status='corrupt', deep_at=1, "
                    "deep_detail='decode errors'")
        _testenv.mark_checked_here(con)
        for r in con.execute("SELECT * FROM files").fetchall():
            store.refresh_verdict(con, r["pkey"])
        con.commit()
        arr = Arr(self.files)
        ctx.arrs = {"c1": arr}
        out = engine.plan_replacements(con, ctx, act=True, limit=1)
        self.assertTrue(out and all(o["outcome"] == "skipped" and "holds the quarantine folder" in o["note"]
                                    for o in out), out)
        self.assertEqual(arr.writes, [])
        self.assertTrue(all(os.path.exists(f) for f in self.files))       # nothing moved
        con.close()

    def test_a_library_that_is_the_quarantine_folder_is_still_skipped(self):
        s = self._choose_quarantine(self.lib)
        self.assertTrue(settings.folder_overlap(s, self.lib))
        self.assertFalse(settings.holds_quarantine(s, self.lib))
        con = store.connect()
        with self.assertRaises(engine.SetupError):           # its only library: nothing left to scan
            engine.sync_inventory(con, engine.Context(settings.load()))
        con.close()

    def test_a_library_inside_a_quarantine_folder_is_still_skipped(self):
        outer = tempfile.mkdtemp(prefix="fm-q-")
        with open(os.path.join(outer, engine.QUARANTINE_MARK), "w") as fh:
            fh.write("x")
        inner = os.path.join(outer, "lib")
        os.makedirs(inner)
        s = settings.load()
        s["replace"].update(quarantine_location="folder", quarantine_folder=os.path.join(inner, "q"))
        self.assertTrue(settings.holds_quarantine(s, inner))
        self.assertIn("quarantine", settings.library_problem(s, inner) or "")    # still inside a quarantine folder

    def test_a_file_in_that_quarantine_folder_is_never_planned_for_replacement(self):
        q = os.path.join(self.lib, "Quarantine")
        held = self._held(q)
        s = self._choose_quarantine(q)
        self.assertTrue(settings.in_quarantine(s, held))

    def test_the_setup_check_says_so_and_points_at_the_quarantine_setting(self):
        q = os.path.join(self.lib, "Quarantine")
        os.makedirs(q)
        s = self._choose_quarantine(q)
        ctx = engine.Context(s)
        found = advisor.findings(s, ctx, {"counts": {}, "runs": [], "drives": []}, check_task=False)
        f = next(f for f in found if "quarantine folder is inside" in f["text"])
        self.assertEqual((f["level"], f["page"]), ("problem", "settings:Quarantine"))
        self.assertIn(self.lib, f["text"])
        self.assertEqual(settings.libraries_holding_quarantine(s), [self.lib])
        s["replace"]["quarantine_folder"] = tempfile.mkdtemp(prefix="fm-q-")   # moved outside: nothing to say
        self.assertEqual(settings.libraries_holding_quarantine(s), [])


class _Arr:
    name, kind = "Sonarr", "sonarr"

    def __init__(self, listed):
        self.listed = listed

    def current_file(self, parent_id, item_ids):
        if self.listed == "error":
            raise RuntimeError("unreachable: http://user:secret@host")      # never shown
        return self.listed


class TestWhyItWaits(_HomeCase):
    """#4 (Sonarr/Radarr can't confirm a replacement) and #1 (why a quarantined original is kept)."""

    def _action(self, con, **kw):
        row = {"pkey": "k", "path": os.path.join(self.lib, "a.mkv"), "service": "c1", "parent_id": 1,
               "item_ids": "[1]", "item_key": "c1:1:1", "status": "replaced", "created": 1.0, "updated": 1.0}
        row.update(kw)
        cols = ",".join(row)
        cur = con.execute(f"INSERT INTO actions({cols}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
        con.commit()
        return cur.lastrowid

    def test_each_reason_sonarr_can_t_confirm(self):
        from unittest import mock
        a = {"service": "c1", "parent_id": 1, "item_ids": "[1]"}
        p = os.path.join(self.lib, "new.mkv")
        for listed, want in ((p, None), (None, "Sonarr reports no file for this item"),
                             (os.path.join(self.lib, "other.mkv"), "Sonarr reports a different file for this item"),
                             ("error", "Sonarr couldn't be asked to confirm the replacement")):
            ctx = mock.Mock(arrs={"c1": _Arr(listed)})
            self.assertEqual(engine._confirm_its_file(ctx, a, p), want)
            self.assertEqual(engine._still_its_file(ctx, a, p), want is None)
        ctx = mock.Mock(arrs={})
        self.assertIn("connection can't be used", engine._confirm_its_file(ctx, a, p))

    def _row(self, con, aid):
        return con.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()

    def test_a_reason_keeps_its_time_while_its_kind_stays_the_same(self):
        con = store.connect()
        aid = self._action(con)
        engine._set_wait(con, self._row(con, aid), "confirm", "Waiting: x.")
        self.assertFalse(con.in_transaction)                     # written and committed: nothing held
        first = self._row(con, aid)["wait_since"]
        with mock.patch.object(engine, "now", return_value=first + 100):
            engine._set_wait(con, self._row(con, aid), "confirm", "Waiting: x.")
            self.assertFalse(con.in_transaction)                 # unchanged: nothing written
            engine._set_wait(con, self._row(con, aid), "confirm", "Waiting: y.")   # other wording, same kind
            self.assertEqual(self._row(con, aid)["wait_since"], first)
            engine._set_wait(con, self._row(con, aid), "kept", "Kept: z.")
            self.assertEqual(self._row(con, aid)["wait_since"], first + 100)
        engine._set_wait(con, self._row(con, aid), None)
        row = self._row(con, aid)
        self.assertEqual((row["wait_reason"], row["wait_kind"], row["wait_since"]), (None, None, None))
        engine._set_wait(con, row, None)
        self.assertFalse(con.in_transaction)                     # nothing to clear: nothing written
        con.close()

    def test_any_change_of_status_clears_it(self):
        from framemedic import reports
        con = store.connect()
        aid = self._action(con, status="verified")
        engine._set_wait(con, self._row(con, aid), "confirm", "Kept: x.")
        con.execute("UPDATE actions SET wait_since=1 WHERE id=?", (aid,))
        con.commit()
        self.assertEqual(con.execute(reports.CONFIRM_STUCK_SQL, (100,)).fetchone()[0], 1)
        con.execute("UPDATE actions SET status='verified', note='n' WHERE id=?", (aid,))   # the same status: kept
        self.assertEqual(self._row(con, aid)["wait_kind"], "confirm")
        con.execute("UPDATE actions SET status='restored' WHERE id=?", (aid,))
        con.commit()
        self.assertIsNone(self._row(con, aid)["wait_reason"])
        self.assertEqual(con.execute(reports.CONFIRM_STUCK_SQL, (100,)).fetchone()[0], 0)
        con.close()

    def test_a_reason_isn_t_kept_while_deletions_aren_t_considered(self):
        con = store.connect()
        aid = self._action(con, status="verified", quarantine_path=os.path.join(self.lib, "q.mkv"))
        sup = self._action(con, pkey="k0", status="superseded", quarantine_path=os.path.join(self.lib, "q0.mkv"))
        engine._set_wait(con, self._row(con, aid), "confirm", "Kept: x.")
        engine._set_wait(con, self._row(con, sup), "kept", "Kept: y.")
        engine.follow_up_actions(con, engine.Context(settings.load()), purge=False)      # an Auto-replace scan's
        self.assertEqual(self._row(con, aid)["wait_reason"], "Kept: x.")                 # second pass keeps them
        self.assertEqual(self._row(con, sup)["wait_reason"], "Kept: y.")
        engine.follow_up_actions(con, engine.Context(settings.load()), purge=False, deletions_considered=False)
        self.assertIsNone(self._row(con, aid)["wait_reason"])                            # Report only drops them
        self.assertIsNone(self._row(con, sup)["wait_reason"])
        self.assertFalse(con.in_transaction)
        # in its quarantine period (e.g. the period was raised): nothing to explain
        con.execute("UPDATE actions SET verified_at=? WHERE id=?", (engine.now(), aid))
        con.commit()
        engine._set_wait(con, self._row(con, aid), "confirm", "Kept: x.")
        engine.follow_up_actions(con, engine.Context(settings.load()))
        self.assertIsNone(self._row(con, aid)["wait_reason"])
        con.close()

    def test_never_onto_a_status_that_has_just_changed(self):
        con = store.connect()
        aid = self._action(con, status="verified")
        seen = self._row(con, aid)
        con.execute("UPDATE actions SET status='needs_attention' WHERE id=?", (aid,))    # (meanwhile, the window)
        con.commit()
        engine._set_wait(con, seen, "confirm", "Kept: x.")
        self.assertIsNone(self._row(con, aid)["wait_reason"])
        con.close()

    def test_an_auto_replace_scan_keeps_the_reasons_it_set(self):
        q = os.path.join(tempfile.mkdtemp(prefix="fm-q-"), "a.mkv")
        with open(q, "wb") as fh:
            fh.write(b"x")
        con = store.connect()
        multi = self._action(con, status="superseded", quarantine_path=q, item_ids="[1, 2]")
        ctx = engine.Context(settings.load())
        engine.follow_up_actions(con, ctx)                           # the scan's first pass
        engine.follow_up_actions(con, ctx, purge=False)              # and its second, before planning
        self.assertIn("several episodes", self._row(con, multi)["wait_reason"])
        con.close()

    def test_a_whole_auto_replace_scan_keeps_them(self):
        from framemedic import checks
        from test_resume import fake_probe
        q = os.path.join(tempfile.mkdtemp(prefix="fm-q-"), "a.mkv")
        with open(q, "wb") as fh:
            fh.write(b"x")
        s = settings.load()
        s["mode"] = "replace"
        settings.save(s)
        con = store.connect()
        multi = self._action(con, status="superseded", quarantine_path=q, item_ids="[1, 2]")
        con.close()
        checks.probe = fake_probe
        checks.deep_check = lambda *a, **k: {"status": "ok", "detail": "fake", "errors": 0}
        st = engine.run(engine.Context(settings.load()), respect_hours=False)
        self.assertEqual(st["status"], "completed", st)
        con = store.connect()
        self.assertIn("several episodes", self._row(con, multi)["wait_reason"] or "")
        self.assertTrue(os.path.exists(q))
        con.close()

    def test_ready_to_delete_asked_isn_t_counted(self):
        from framemedic import reports
        con = store.connect()
        aid = self._action(con, status="verified")
        engine._set_wait(con, self._row(con, aid), "confirm", "Kept: x.")
        con.execute("UPDATE actions SET wait_since=1, delete_requested=1 WHERE id=?", (aid,))
        con.commit()
        self.assertEqual(con.execute(reports.CONFIRM_STUCK_SQL, (100,)).fetchone()[0], 0)
        con.close()

    def test_one_replacement_is_counted_once(self):
        from framemedic import reports
        con = store.connect()
        old = self._action(con, status="superseded")
        new = self._action(con, pkey="k2", status="verified")
        for aid in (old, new):
            engine._set_wait(con, self._row(con, aid), "confirm", "Kept: x.")
        con.execute("UPDATE actions SET wait_since=1")
        con.commit()
        self.assertEqual(con.execute(reports.CONFIRM_STUCK_SQL, (100,)).fetchone()[0], 1)
        con.close()

    def test_the_notice_has_a_button_to_replacements(self):
        try:
            from framemedic.gui.page_dashboard import DashboardPage
        except ImportError:
            self.skipTest("PySide6 not installed")
        self.assertEqual(DashboardPage.page_button("replacements"), "Open Replacements")
        found = advisor.findings(settings.load(), engine.Context(settings.load()),
                                 {"confirm_stuck": 2, "counts": {}, "files": 0}, check_task=False, held_libs=[])
        self.assertIn("replacements", [f["page"] for f in found if "couldn't confirm 2" in f["text"]])

    def test_another_databases_reasons_never_count(self):
        from framemedic import reports
        con = store.connect()
        self._action(con, status="verified", imported=1, wait_kind="confirm", wait_reason="Kept: x.", wait_since=1)
        self.assertEqual(con.execute(reports.CONFIRM_STUCK_SQL, (100,)).fetchone()[0], 0)
        con.close()

    def test_a_kept_original_says_why(self):
        q = os.path.join(tempfile.mkdtemp(prefix="fm-q-"), "a.mkv")
        with open(q, "wb") as fh:
            fh.write(b"x")
        con = store.connect()
        aid = self._action(con, status="superseded", quarantine_path=q, new_path=None)
        engine.follow_up_actions(con, engine.Context(settings.load()))
        why = con.execute("SELECT wait_reason, wait_kind FROM actions WHERE id=?", (aid,)).fetchone()
        self.assertEqual(why["wait_kind"], "kept")
        self.assertEqual(why["wait_reason"], "Kept: no later replacement is confirmed good right now.")
        self.assertTrue(os.path.exists(q))                       # nothing deleted: display only
        later = self._action(con, pkey="k2", status="replaced", item_key="c1:1:1", created=2.0)
        self.assertGreater(later, aid)
        engine.follow_up_actions(con, engine.Context(settings.load()))
        why = con.execute("SELECT wait_reason FROM actions WHERE id=?", (aid,)).fetchone()[0]
        self.assertIn("Kept until a later replacement", why)
        con.execute("UPDATE actions SET status='verified', verified_at=? WHERE id=?", (engine.now(), later))
        con.commit()
        engine.follow_up_actions(con, engine.Context(settings.load()))
        self.assertEqual(self._row(con, aid)["wait_reason"], "Kept until the later replacement's quarantine period ends.")
        multi = self._action(con, pkey="k3", status="superseded", quarantine_path=q, item_key="c1:1:9",
                             item_ids="[9, 10]")
        engine.follow_up_actions(con, engine.Context(settings.load()))
        self.assertIn("several episodes", self._row(con, multi)["wait_reason"])
        self.assertTrue(os.path.exists(q))
        con.close()

    def test_imported_reasons_are_never_copied(self):
        self.assertTrue({"wait_reason", "wait_kind", "wait_since"} <= store.LOCAL_ONLY)


class TestImportedPause(unittest.TestCase):
    """#3: a file paused by imported history says so."""

    def test_files_and_replacements_say_why(self):
        try:
            from framemedic.gui.page_files import SCHEDULED_TIP, scheduled_text
            from framemedic.gui.page_replacements import IMPORTED_PAUSE, note_text
        except ImportError:
            self.skipTest("PySide6 not installed")
        self.assertEqual(scheduled_text({"action": "imported_pause"}), "Paused (imported history)")
        self.assertIn("Replace on next run", SCHEDULED_TIP["Paused (imported history)"])
        self.assertEqual(scheduled_text({"action": "imported_pause", "override": "replace"}), "Replace queued")
        self.assertEqual(note_text({"imported": 1, "status": "needs_attention", "note": "old"}), IMPORTED_PAUSE)
        self.assertEqual(note_text({"imported": None, "status": "replaced", "note": "n", "wait_reason": "Waiting: w."}),
                         "Waiting: w.")
        self.assertEqual(note_text({"imported": None, "status": "replaced", "note": "n", "wait_reason": None}), "n")
        self.assertEqual(note_text({"imported": 1, "status": "verified", "note": "n", "wait_reason": "x"}), "n")
        self.assertEqual(note_text({"imported": None, "status": "restored", "note": "n", "wait_reason": "x"}), "n")
        self.assertEqual(note_text({"imported": None, "status": "verified", "note": "n", "wait_reason": "x",
                                    "delete_requested": 1}), "n")                # Ready to delete asked
        from framemedic.gui.page_replacements import status_text
        waiting = {"imported": None, "status": "replaced", "wait_kind": "confirm", "wait_reason": "Passed its check, but x."}
        self.assertEqual(status_text(waiting), "Downloaded")
        self.assertEqual(status_text({**waiting, "wait_reason": None}), "Downloaded, waiting for its check")


if __name__ == "__main__":
    unittest.main()

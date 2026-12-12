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
        self.assertIn("isn't connected", engine._confirm_its_file(ctx, a, p))

    def test_a_reason_keeps_its_time_while_it_stays_the_same(self):
        con = store.connect()
        aid = self._action(con)
        engine._set_wait(con, aid, "confirm", "Waiting: x.")
        first = con.execute("SELECT wait_since FROM actions WHERE id=?", (aid,)).fetchone()[0]
        with mock.patch.object(engine, "now", return_value=first + 100):
            engine._set_wait(con, aid, "confirm", "Waiting: x.")
            self.assertEqual(con.execute("SELECT wait_since FROM actions WHERE id=?", (aid,)).fetchone()[0], first)
            engine._set_wait(con, aid, "confirm", "Waiting: y.")
            self.assertEqual(con.execute("SELECT wait_since FROM actions WHERE id=?", (aid,)).fetchone()[0], first + 100)
        engine._set_wait(con, aid, None)
        row = con.execute("SELECT wait_reason, wait_kind, wait_since FROM actions WHERE id=?", (aid,)).fetchone()
        self.assertEqual(tuple(row), (None, None, None))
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
        self.assertIn("no later verified replacement", why["wait_reason"])
        self.assertTrue(os.path.exists(q))                       # nothing deleted: display only
        later = self._action(con, pkey="k2", status="replaced", item_key="c1:1:1", created=2.0)
        self.assertGreater(later, aid)
        engine.follow_up_actions(con, engine.Context(settings.load()))
        why = con.execute("SELECT wait_reason FROM actions WHERE id=?", (aid,)).fetchone()[0]
        self.assertIn("Kept until a later replacement", why)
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


if __name__ == "__main__":
    unittest.main()
